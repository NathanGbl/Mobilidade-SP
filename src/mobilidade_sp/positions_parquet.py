"""Converts the raw snapshots of each hour into one Parquet file without repeats."""

import argparse
import gzip
import json
import logging
import math
import os
import sys
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from mobilidade_sp.json_logs import configure_logging
from mobilidade_sp.raw_storage import (
    SNAPSHOT_NAME_FORMAT,
    format_utc,
    positions_folder,
    to_utc,
    write_complete_file,
)
from mobilidade_sp.settings import parquet_data_folder, raw_data_folder

# Not __name__: it is "__main__" when this file runs as a program.
logger = logging.getLogger("mobilidade_sp.positions_parquet")

PARQUET_FILE_NAME = "posicoes.parquet"

# Written by hand because pyarrow guesses the types from the values. In an hour with
# zero rows, or with a column that is always null, it would guess another type.
SCHEMA = pa.schema(
    [
        pa.field("vehicle_id", pa.int64(), nullable=False),
        pa.field("captured_at", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("line_id", pa.int64(), nullable=False),
        pa.field("line_code", pa.string()),
        pa.field("direction", pa.int32()),
        pa.field("destination_sign", pa.string()),
        pa.field("origin_sign", pa.string()),
        pa.field("accessible", pa.bool_()),
        pa.field("latitude", pa.float64()),
        pa.field("longitude", pa.float64()),
        pa.field("api_reference_time", pa.string()),
        pa.field("planned_at", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("source_file", pa.string(), nullable=False),
    ]
)

# What a damaged file can raise: the disk or gzip (the first three), JSON or a wrong
# shape (ValueError), and JSON with too many levels (RecursionError).
UNREADABLE_SNAPSHOT_ERRORS = (
    OSError,
    EOFError,
    zlib.error,
    ValueError,
    RecursionError,
)

# The names of the columns with their values.
Row = dict[str, object]


@dataclass(frozen=True)
class HourResult:
    """What happened in one hour. `path` is null if no file was written."""

    path: Path | None
    snapshots_read: int
    snapshots_failed: int
    rows_read: int
    rows_invalid: int
    rows_repeated: int
    rows_written: int


# One hour: read the files, apply the rules and write the file


def convert_hour(raw_root: Path, parquet_root: Path, hour: datetime) -> HourResult:
    """Write the Parquet file of one hour again, from all its raw snapshots."""
    hour = _start_of_hour_in_utc(hour)
    snapshot_paths = find_snapshots(raw_root, hour)

    snapshots_failed = 0
    rows: list[Row | None] = []
    for planned_at, path in snapshot_paths:
        source_file = path.relative_to(raw_root).as_posix()
        try:
            snapshot = parse_snapshot(gzip.decompress(path.read_bytes()))
        except UNREADABLE_SNAPSHOT_ERRORS as error:
            snapshots_failed += 1
            logger.error(
                "Snapshot %s cannot be read: %s",
                source_file,
                error,
                extra={"source_file": source_file, "error_type": type(error).__name__},
            )
            continue
        # Outside the try: an error here is a bug, not a damaged file.
        rows.extend(snapshot_to_rows(snapshot, planned_at, source_file))

    valid_rows = [row for row in rows if row is not None]
    unique_rows = remove_repeated(valid_rows)
    snapshots_read = len(snapshot_paths) - snapshots_failed

    parquet_path = None
    # If nothing could be read, an older file is better than an empty one.
    if snapshots_read > 0:
        parquet_path = positions_folder(parquet_root, hour) / PARQUET_FILE_NAME
        write_complete_file(parquet_path, rows_to_parquet(unique_rows))

    result = HourResult(
        path=parquet_path,
        snapshots_read=snapshots_read,
        snapshots_failed=snapshots_failed,
        rows_read=len(rows),
        rows_invalid=len(rows) - len(valid_rows),
        rows_repeated=len(valid_rows) - len(unique_rows),
        rows_written=len(unique_rows),
    )
    if snapshot_paths:
        _log_result(hour, result)
    return result


def _start_of_hour_in_utc(hour: datetime) -> datetime:
    hour = to_utc(hour)
    if (hour.minute, hour.second, hour.microsecond) != (0, 0, 0):
        raise ValueError(f"{hour} is not the start of an hour")
    return hour


def _log_result(hour: datetime, result: HourResult) -> None:
    hour_field = {"hour": format_utc(hour)}
    if result.rows_invalid > 0:
        logger.warning(
            "Invalid positions were left out",
            extra=hour_field | {"rows_invalid": result.rows_invalid},
        )
    logger.info("Hour processed", extra=hour_field | asdict(result))


# The raw files


def find_snapshots(raw_root: Path, hour: datetime) -> list[tuple[datetime, Path]]:
    """Return the planned time and the path of each snapshot, in order of time."""
    try:
        # Not glob(): it hides a folder without permission, and the hour would look
        # empty.
        paths = list(positions_folder(raw_root, hour).iterdir())
    except FileNotFoundError:
        return []
    snapshots = []
    for path in paths:
        planned_at = planned_time_of(path.name)
        if planned_at is not None and hour <= planned_at < hour + timedelta(hours=1):
            snapshots.append((planned_at, path))
    return sorted(snapshots)


def planned_time_of(file_name: str) -> datetime | None:
    """Return the time in the name of a snapshot, or None for any other file."""
    try:
        planned_at = datetime.strptime(file_name, SNAPSHOT_NAME_FORMAT).replace(
            tzinfo=UTC
        )
    except ValueError:
        return None
    # strptime also accepts numbers without their zeros, such as 2027011T20600Z. The
    # collector never writes them.
    if planned_at.strftime(SNAPSHOT_NAME_FORMAT) != file_name:
        return None
    return planned_at


def parse_snapshot(body: bytes) -> dict[str, object]:
    """Read the JSON. Raise ValueError without the lines and their vehicles."""
    snapshot = json.loads(body)
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("l"), list):
        raise ValueError("the snapshot has no list of lines")
    for line in snapshot["l"]:
        if not isinstance(line, dict) or not isinstance(line.get("vs"), list):
            raise ValueError("a line has no list of vehicles")
    return snapshot


# From one snapshot to rows


def snapshot_to_rows(
    snapshot: dict[str, object], planned_at: datetime, source_file: str
) -> Iterator[Row | None]:
    """Give one row for each position, or None for an invalid one."""
    # These values are the same in every row of the snapshot.
    snapshot_columns = {
        "api_reference_time": as_text(snapshot.get("hr")),
        "planned_at": planned_at,
        "source_file": source_file,
    }
    for line in snapshot["l"]:
        line_columns = {
            "line_id": as_id(line.get("cl")),
            "line_code": as_text(line.get("c")),
            "direction": as_int32(line.get("sl")),
            "destination_sign": as_text(line.get("lt0")),
            "origin_sign": as_text(line.get("lt1")),
        }
        for position in line["vs"]:
            yield position_to_row(position, line_columns | snapshot_columns)


def position_to_row(position: object, other_columns: Row) -> Row | None:
    """Return None if the position is not an object or has no valid key."""
    if not isinstance(position, dict):
        return None
    row = other_columns | {
        "vehicle_id": as_id(position.get("p")),
        "captured_at": as_utc_time(position.get("ta")),
        "accessible": as_boolean(position.get("a")),
        "latitude": as_float(position.get("py")),
        "longitude": as_float(position.get("px")),
    }
    return None if None in key_of(row) else row


def key_of(row: Row) -> tuple[object, ...]:
    """The fields that identify a position, in the order that sorts the file."""
    return (row["line_id"], row["vehicle_id"], row["captured_at"])


# The value of one column. A value that does not fit the type becomes None


def as_id(value: object) -> int | None:
    """Accept a number or a text with only digits, if it fits in int64."""
    # isdigit() alone accepts other symbols, such as ², that int() refuses.
    if isinstance(value, str) and value.isascii() and value.isdigit():
        try:
            value = int(value)
        except ValueError:
            # Python refuses to convert a text with thousands of digits.
            return None
    return _integer_with_bits(value, 64)


def as_int32(value: object) -> int | None:
    return _integer_with_bits(value, 32)


def _integer_with_bits(value: object, bits: int) -> int | None:
    # In Python, True is also an int.
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    limit = 2 ** (bits - 1)
    return value if -limit <= value < limit else None


def as_utc_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return to_utc(datetime.fromisoformat(value))
    except (ValueError, OverflowError):
        # Not a time, a time without a zone, or one outside the years 1 to 9999 in UTC.
        return None


def as_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        # JSON can have half of a character, such as "\ud800". It cannot be written in a
        # file, and one of them would stop the whole hour.
        value.encode()
    except UnicodeEncodeError:
        return None
    return value


def as_boolean(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


def as_float(value: object) -> float | None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    # Python reads NaN and Infinity from JSON, but they are not coordinates.
    return number if math.isfinite(number) else None


# From rows to the file


def remove_repeated(rows: Iterable[Row]) -> list[Row]:
    """Keep the first row of each key, and sort by the key."""
    first_rows: dict[tuple[object, ...], Row] = {}
    for row in rows:
        # The rows arrive in order of planned time, so the first one is the earliest.
        first_rows.setdefault(key_of(row), row)
    return [first_rows[key] for key in sorted(first_rows)]


def rows_to_parquet(rows: list[Row]) -> bytes:
    """Return the content of the file. One hour is small, so it fits in memory."""
    table = pa.Table.from_pylist(rows, schema=SCHEMA)
    buffer = pa.BufferOutputStream()
    pq.write_table(table, buffer, compression="zstd")
    return buffer.getvalue().to_pybytes()


# The command


def convert_days(
    raw_root: Path, parquet_root: Path, first_day: date, last_day: date
) -> bool:
    """Convert every hour of the interval. Return False if something failed."""
    everything_was_read = True
    midnight = datetime.combine(first_day, time(), UTC)
    number_of_days = (last_day - first_day).days + 1
    for hours_later in range(number_of_days * 24):
        hour = midnight + timedelta(hours=hours_later)
        try:
            result = convert_hour(raw_root, parquet_root, hour)
        except Exception:
            # Any error, and not only a full disk: each hour is independent, so one that
            # fails must not stop the others. The traceback shows if it is a bug.
            logger.exception("Hour not processed", extra={"hour": format_utc(hour)})
            everything_was_read = False
        else:
            if result.snapshots_failed > 0:
                everything_was_read = False
    return everything_was_read


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    """Read the dates. End the program with exit code 2 if they are wrong."""
    parser = argparse.ArgumentParser(
        prog="python -m mobilidade_sp.positions_parquet", description=__doc__
    )
    parser.add_argument(
        "--date",
        type=_parse_date,
        required=True,
        help="UTC date of the raw files, such as 2027-01-01",
    )
    parser.add_argument(
        "--end-date",
        type=_parse_date,
        help="last UTC date, included. Without it, only --date is processed",
    )
    options = parser.parse_args(arguments)
    if options.end_date is None:
        options.end_date = options.date
    if options.end_date < options.date:
        parser.error("--end-date is before --date")
    return options


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a date such as 2027-01-01"
        ) from None


def main() -> None:
    options = parse_arguments(sys.argv[1:])
    configure_logging(sys.stdout)
    raw_root = raw_data_folder(os.environ)
    if not raw_root.is_dir():
        # Without this, a wrong folder would look like days without snapshots.
        logger.error("The raw folder %s does not exist", raw_root)
        sys.exit(1)
    parquet_root = parquet_data_folder(os.environ)
    if not convert_days(raw_root, parquet_root, options.date, options.end_date):
        sys.exit(1)


if __name__ == "__main__":
    main()
