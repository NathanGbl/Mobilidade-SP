"""Stores each version of the GTFS schedule once, and converts its tables to Parquet."""

import argparse
import csv
import io
import logging
import lzma
import os
import re
import struct
import sys
import zipfile
import zlib
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from datetime import date
from itertools import batched
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from mobilidade_sp.json_logs import configure_logging
from mobilidade_sp.raw_storage import write_complete_file
from mobilidade_sp.settings import parquet_data_folder, raw_data_folder

# Not __name__: it is "__main__" when this file runs as a program.
logger = logging.getLogger("mobilidade_sp.gtfs_load")

# The folder of the schedule, both for the raw files and for the Parquet files.
GTFS = "gtfs"
ZIP_FILE_NAME = "gtfs.zip"
VERSION_PREFIX = "valid_from="

REQUIRED_TABLES = ("routes", "trips", "stops", "stop_times", "calendar")
# A name with "/" does not match, so the files inside folders are ignored.
TABLE_FILE_NAME = re.compile(r"(?P<table>[a-z_]+)\.txt")

# How many rows exist as Python objects at the same time. They need much more memory
# than the compressed Parquet, and some tables have more than a million rows.
ROWS_PER_BATCH = 100_000

# A value with quotes around it, from the start of the row or from the comma before it.
# Inside, a quote is written twice.
QUOTED_VALUE = re.compile(r'(?:^|,)"(?:[^"]|"")*"')

# What zipfile raises for a damaged ZIP or for a compression that it does not know. The
# ZIP is already in memory, so an OSError here is not a problem of the disk.
UNREADABLE_ZIP_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    struct.error,
    EOFError,
    OSError,
    RuntimeError,
    ValueError,
)


class GtfsError(Exception):
    """The version is refused. The message says what is wrong."""


@dataclass(frozen=True)
class GtfsResult:
    """What happened in one load. `valid_from` is the version that has the content."""

    valid_from: date
    already_stored: bool
    rows_by_table: Mapping[str, int]


@dataclass(frozen=True)
class ParquetTable:
    """One table, ready to be written."""

    content: bytes
    number_of_rows: int


# One version: decide, check everything and only then write


def load_version(
    raw_root: Path, parquet_root: Path, valid_from: date, zip_path: Path | None = None
) -> GtfsResult:
    """Store the ZIP as the version of this date, if there is one, and convert it."""
    stored_path = stored_zip_path(raw_root, valid_from)
    already_stored = stored_path.exists()

    if zip_path is not None:
        zip_content = read_original(zip_path)
        same_version = find_same_version(raw_root, valid_from, zip_content)
        if same_version is not None and same_version != valid_from:
            logger.info(
                "Nothing to do: the version of %s already has this content",
                same_version,
                extra={"valid_from": str(same_version)},
            )
            return GtfsResult(same_version, already_stored=True, rows_by_table={})
    elif already_stored:
        zip_content = stored_path.read_bytes()
    else:
        raise GtfsError(f"No version is stored on {valid_from}: no {stored_path}")

    # Every table is checked and converted in memory, so a refusal leaves no file.
    tables = convert_zip(zip_content)
    # The ZIP goes first. If a later write fails, the version can be converted again.
    if not already_stored:
        write_complete_file(stored_path, zip_content)
    write_tables(parquet_root, valid_from, tables)

    rows_by_table = {name: table.number_of_rows for name, table in tables.items()}
    result = GtfsResult(valid_from, already_stored, rows_by_table)
    logger.info(
        "Version converted", extra=asdict(result) | {"valid_from": str(valid_from)}
    )
    return result


def read_original(zip_path: Path) -> bytes:
    try:
        return zip_path.read_bytes()
    except OSError as error:
        raise GtfsError(
            f"The file {zip_path} cannot be read: {error.strerror}"
        ) from error


def write_tables(
    parquet_root: Path, valid_from: date, tables: Mapping[str, ParquetTable]
) -> None:
    for name, table in tables.items():
        folder = parquet_root / GTFS / name / f"{VERSION_PREFIX}{valid_from}"
        write_complete_file(folder / f"{name}.parquet", table.content)


# The stored versions


def stored_zip_path(raw_root: Path, valid_from: date) -> Path:
    return raw_root / GTFS / f"{VERSION_PREFIX}{valid_from}" / ZIP_FILE_NAME


def find_same_version(
    raw_root: Path, valid_from: date, zip_content: bytes
) -> date | None:
    """Return the version that makes a new one unnecessary, or None.

    It is the version of this date or, without one, the closest earlier version. Raise
    GtfsError if this date already has other content.
    """
    until_this_date = [day for day in stored_versions(raw_root) if day <= valid_from]
    if not until_this_date:
        return None
    # Only the closest one. If an older schedule returns after a different one, it is a
    # new version, because the different one was valid between the two.
    closest = max(until_this_date)
    if stored_zip_path(raw_root, closest).read_bytes() == zip_content:
        return closest
    if closest == valid_from:
        raise GtfsError(f"Other content is already stored on {valid_from}")
    return None


def stored_versions(raw_root: Path) -> list[date]:
    try:
        # Not glob(): it hides a folder without permission, and the versions would look
        # as if they did not exist.
        folders = list((raw_root / GTFS).iterdir())
    except FileNotFoundError:
        return []
    days = [version_of(folder.name) for folder in folders]
    # A failed copy can leave a folder without the ZIP. It is not a version.
    return [
        day
        for day in days
        if day is not None and stored_zip_path(raw_root, day).exists()
    ]


def version_of(folder_name: str) -> date | None:
    """Return the date in the name of a folder, or None for any other folder."""
    try:
        day = date.fromisoformat(folder_name.removeprefix(VERSION_PREFIX))
    except ValueError:
        return None
    # fromisoformat also accepts other forms, such as 20270102. We never write them.
    return day if folder_name == f"{VERSION_PREFIX}{day}" else None


# From the ZIP to the tables


def convert_zip(zip_content: bytes) -> dict[str, ParquetTable]:
    """Convert every table. Raise GtfsError if anything in them is wrong."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_content))
    except UNREADABLE_ZIP_ERRORS as error:
        raise GtfsError(
            f"The file is not a ZIP or is damaged: {describe(error)}"
        ) from error

    tables = {}
    with archive:
        for name, member in find_tables(archive).items():
            try:
                table = convert_table(read_lines(archive, member))
            except GtfsError as error:
                # The functions below know the line, but not the name of the table.
                raise GtfsError(f"Table {name}: {error}") from error
            if name in REQUIRED_TABLES and table.number_of_rows == 0:
                raise GtfsError(f"Table {name}: it is required, but it has no rows")
            tables[name] = table
    return tables


def find_tables(archive: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """Return the file of each table, by the name of the table."""
    members = [
        (match["table"], member)
        for member in archive.infolist()
        if (match := TABLE_FILE_NAME.fullmatch(member.filename))
    ]
    count = Counter(name for name, _ in members)
    missing = [name for name in REQUIRED_TABLES if name not in count]
    if missing:
        raise GtfsError(
            f"Required tables not found in the root of the ZIP: {', '.join(missing)}"
        )
    # A ZIP can have two files with the same name.
    repeated = [name for name in count if count[name] > 1]
    if repeated:
        raise GtfsError(f"Tables with more than one file: {', '.join(repeated)}")
    return dict(members)


def read_lines(archive: zipfile.ZipFile, member: zipfile.ZipInfo) -> Iterator[str]:
    """Give each line as text, with its line break."""
    # The first bit of these flags means that the file is encrypted.
    if member.flag_bits & 0x1:
        raise GtfsError("it is protected by a password")
    try:
        with archive.open(member) as file:
            # We decode each line, and not the whole file, to know the line of an error.
            for number, line in enumerate(file, start=1):
                # Only the start of the file can have a BOM, which utf-8-sig removes.
                encoding = "utf-8-sig" if number == 1 else "utf-8"
                try:
                    text = line.decode(encoding)
                except UnicodeDecodeError as error:
                    raise GtfsError(f"line {number} is not UTF-8") from error
                yield text
    except UNREADABLE_ZIP_ERRORS as error:
        raise GtfsError(f"its file is damaged: {describe(error)}") from error


def describe(error: Exception) -> str:
    # Some errors of zipfile, such as EOFError, have no message.
    return str(error) or type(error).__name__


# From the lines to one table


def convert_table(lines: Iterable[str]) -> ParquetTable:
    """Check and convert the lines of one table, a batch of rows at a time."""
    numbered_rows = parse_csv(lines)
    names = read_header(numbered_rows)
    rows = check_rows(numbered_rows, len(names))

    # Text for every column: this layer keeps what was published, without guessing.
    schema = pa.schema([pa.field(name, pa.string()) for name in names])
    buffer = pa.BufferOutputStream()
    number_of_rows = 0
    with pq.ParquetWriter(buffer, schema, compression="zstd") as writer:
        for batch in batched(rows, ROWS_PER_BATCH):
            writer.write_batch(to_record_batch(batch, schema))
            number_of_rows += len(batch)
    return ParquetTable(buffer.getvalue().to_pybytes(), number_of_rows)


def parse_csv(lines: Iterable[str]) -> Iterator[tuple[int, list[str]]]:
    """Give the number of the last line and the values of each row."""
    # The text of the row that is being read. It has more than one line if a value has
    # line breaks.
    row_lines: list[str] = []

    def remember_lines() -> Iterator[str]:
        for line in lines:
            row_lines.append(line)
            yield line

    # Without strict, the reader accepts a quote that never closes.
    reader = csv.reader(remember_lines(), strict=True)
    try:
        for values in reader:
            if has_loose_quote(values, row_lines):
                raise GtfsError(
                    f"line {reader.line_num}: a value with a quote inside must have "
                    "quotes around it"
                )
            row_lines.clear()
            # The reader gives an empty list for a line with no characters.
            if values:
                yield reader.line_num, values
    except csv.Error as error:
        # A quote that never closes is only noticed many lines later.
        first_line = reader.line_num - len(row_lines) + 1
        raise GtfsError(
            f"line {reader.line_num}: {error}. The row starts on line {first_line}"
        ) from error


def has_loose_quote(values: list[str], row_lines: list[str]) -> bool:
    """Find a quote inside a value without quotes around it, such as 5" pipe.

    The CSV rules do not allow it, but the reader of Python accepts it, even with
    strict.
    """
    # Most rows end here. This is much faster than the search below.
    if not any('"' in value for value in values):
        return False
    return '"' in QUOTED_VALUE.sub("", "".join(row_lines))


def read_header(numbered_rows: Iterator[tuple[int, list[str]]]) -> list[str]:
    """Take the first row and return the names of the columns."""
    first_row = next(numbered_rows, None)
    if first_row is None:
        raise GtfsError("it has no header")
    line, values = first_row
    names = [value.strip() for value in values]
    if "" in names:
        raise GtfsError(f"line {line}: a column has no name")
    repeated = [name for name, count in Counter(names).items() if count > 1]
    if repeated:
        raise GtfsError(f"line {line}: repeated columns: {', '.join(repeated)}")
    return names


def check_rows(
    numbered_rows: Iterable[tuple[int, list[str]]], number_of_columns: int
) -> Iterator[list[str]]:
    """Give the values of each row. Raise GtfsError if there are too many or too few."""
    for line, values in numbered_rows:
        if len(values) != number_of_columns:
            raise GtfsError(
                f"line {line}: {len(values)} values, but the header has "
                f"{number_of_columns}"
            )
        yield values


def to_record_batch(rows: Iterable[list[str]], schema: pa.Schema) -> pa.RecordBatch:
    """Turn rows into columns, with null for each empty value."""
    columns = [
        pa.array([value or None for value in column], pa.string())
        for column in zip(*rows, strict=True)
    ]
    return pa.RecordBatch.from_arrays(columns, schema=schema)


# The command


def parse_arguments(arguments: list[str]) -> argparse.Namespace:
    """Read the arguments. End the program with exit code 2 if they are wrong."""
    parser = argparse.ArgumentParser(
        prog="python -m mobilidade_sp.gtfs_load", description=__doc__
    )
    parser.add_argument(
        "--date",
        type=_parse_date,
        required=True,
        help="first day when this version is valid, in São Paulo, such as 2027-01-02",
    )
    parser.add_argument(
        "--file",
        type=Path,
        help="ZIP to store. Without it, the stored ZIP of --date is converted again",
    )
    return parser.parse_args(arguments)


def _parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a date such as 2027-01-02"
        ) from None


def main() -> None:
    options = parse_arguments(sys.argv[1:])
    configure_logging(sys.stdout)
    raw_root = raw_data_folder(os.environ)
    parquet_root = parquet_data_folder(os.environ)
    date_field = {"valid_from": str(options.date)}
    try:
        load_version(raw_root, parquet_root, options.date, options.file)
    except GtfsError as error:
        logger.error("Version refused: %s", error, extra=date_field)
        sys.exit(1)
    except Exception as error:
        # Not a refusal: a full disk, for example. The traceback shows if it is a bug.
        logger.exception("Version not completed: %s", error, extra=date_field)
        sys.exit(1)


if __name__ == "__main__":
    main()
