"""Tests of `convert_hour`: the raw snapshots of one hour become one Parquet file."""

import gzip
import json
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from mobilidade_sp.positions_parquet import HourResult, convert_hour
from mobilidade_sp.raw_storage import RawStorage

SAO_PAULO = timezone(timedelta(hours=-3))
HOUR = datetime(2027, 1, 1, 2, tzinfo=UTC)
HOUR_FILE = "posicoes/date=2027-01-01/hour=02/posicoes.parquet"
NUMBERS = (
    "snapshots_read",
    "snapshots_failed",
    "rows_read",
    "rows_invalid",
    "rows_repeated",
    "rows_written",
)
# A field with this value does not exist in the JSON.
MISSING = object()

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

ReadLogs = Callable[[], list[dict[str, object]]]


def at(clock: str) -> datetime:
    """A time of 2027-01-01, in UTC."""
    return datetime.fromisoformat(f"2027-01-01T{clock}+00:00")


def without_missing(fields: dict[str, object]) -> dict[str, object]:
    return {name: value for name, value in fields.items() if value is not MISSING}


def vehicle(p: object = 11000, ta: object = "2027-01-01T02:03:30Z", **other: object):
    """One position, as the API sends it."""
    fields = {"p": p, "a": True, "ta": ta, "py": -23.5, "px": -46.6}
    return without_missing(fields | other)


def line(*vehicles: object, **other: object) -> dict[str, object]:
    """One bus line with its positions, as the API sends it."""
    fields = {
        "c": "8000-10",
        "cl": 1234,
        "sl": 1,
        "lt0": "TERM. LAPA",
        "lt1": "PÇA. RAMOS",
        "qv": len(vehicles),
        "vs": list(vehicles),
    }
    return without_missing(fields | other)


def body(*lines: object, **other: object) -> bytes:
    return json.dumps(
        without_missing({"hr": "23:04", "l": list(lines)} | other)
    ).encode()


def save(tmp_path: Path, clock: str, content: bytes) -> Path:
    """Save a raw snapshot with the planned time `clock`."""
    return RawStorage(tmp_path / "raw").save_snapshot(at(clock), content)


def convert(tmp_path: Path, hour: datetime = HOUR) -> HourResult:
    result = convert_hour(tmp_path / "raw", tmp_path / "parquet", hour)
    # This must be true in every test.
    assert result.rows_read == (
        result.rows_invalid + result.rows_repeated + result.rows_written
    )
    return result


def numbers(result: HourResult) -> dict[str, int]:
    return {name: getattr(result, name) for name in NUMBERS}


def read_table(path: Path) -> pa.Table:
    # pq.read_table would add the date and the hour of the folders as columns.
    with pq.ParquetFile(path) as file:
        return file.read()


def read_rows(tmp_path: Path) -> list[dict[str, object]]:
    return read_table(tmp_path / "parquet" / HOUR_FILE).to_pylist()


def column(tmp_path: Path, name: str) -> list[object]:
    return [row[name] for row in read_rows(tmp_path)]


def files_in(folder: Path) -> list[Path]:
    return sorted(path for path in folder.rglob("*") if path.is_file())


# The file


def test_positions_of_two_snapshots_become_the_rows_calculated_by_hand(
    tmp_path: Path,
) -> None:
    first = body(
        line(vehicle("11000", "2027-01-01T02:03:30Z", py=-23.51, px=-46.61)),
        line(
            vehicle(22000, "2027-01-01T02:03:40Z", a=False, py=-23.52, px=-46.62),
            c="9000-10",
            cl=5678,
            sl=2,
            lt0="SANTANA",
            lt1="JABAQUARA",
        ),
        hr="23:04",
    )
    # 11000 did not send a new position. 22000 did.
    second = body(
        line(vehicle("11000", "2027-01-01T02:03:30Z", py=-23.51, px=-46.61)),
        line(
            vehicle(22000, "2027-01-01T02:05:40Z", a=False, py=-23.53, px=-46.63),
            c="9000-10",
            cl=5678,
            sl=2,
            lt0="SANTANA",
            lt1="JABAQUARA",
        ),
        hr="23:06",
    )
    save(tmp_path, "02:04", first)
    save(tmp_path, "02:06", second)

    result = convert(tmp_path)

    first_file = "posicoes/date=2027-01-01/hour=02/20270101T020400Z.json.gz"
    second_file = "posicoes/date=2027-01-01/hour=02/20270101T020600Z.json.gz"
    line_5678 = {
        "vehicle_id": 22000,
        "line_id": 5678,
        "line_code": "9000-10",
        "direction": 2,
        "destination_sign": "SANTANA",
        "origin_sign": "JABAQUARA",
        "accessible": False,
    }
    assert read_rows(tmp_path) == [
        {
            "vehicle_id": 11000,
            "captured_at": at("02:03:30"),
            "line_id": 1234,
            "line_code": "8000-10",
            "direction": 1,
            "destination_sign": "TERM. LAPA",
            "origin_sign": "PÇA. RAMOS",
            "accessible": True,
            "latitude": -23.51,
            "longitude": -46.61,
            "api_reference_time": "23:04",
            "planned_at": at("02:04"),
            "source_file": first_file,
        },
        {
            **line_5678,
            "captured_at": at("02:03:40"),
            "latitude": -23.52,
            "longitude": -46.62,
            "api_reference_time": "23:04",
            "planned_at": at("02:04"),
            "source_file": first_file,
        },
        {
            **line_5678,
            "captured_at": at("02:05:40"),
            "latitude": -23.53,
            "longitude": -46.63,
            "api_reference_time": "23:06",
            "planned_at": at("02:06"),
            "source_file": second_file,
        },
    ]
    assert result.path == tmp_path / "parquet" / HOUR_FILE
    assert numbers(result) == {
        "snapshots_read": 2,
        "snapshots_failed": 0,
        "rows_read": 4,
        "rows_invalid": 0,
        "rows_repeated": 1,
        "rows_written": 3,
    }


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(body(line(vehicle())), id="one_row"),
        pytest.param(body(), id="no_lines"),
        pytest.param(body(line()), id="line_without_vehicles"),
        # Without a good value, the type of these columns cannot be guessed.
        pytest.param(
            body(
                line(
                    vehicle(a=None, py=None, px=None),
                    c=None,
                    sl=None,
                    lt0=None,
                    lt1=None,
                ),
                hr=None,
            ),
            id="only_nulls",
        ),
    ],
)
def test_columns_types_and_nulls_allowed_are_those_of_the_contract(
    content: bytes, tmp_path: Path
) -> None:
    save(tmp_path, "02:04", content)

    convert(tmp_path)

    schema = read_table(tmp_path / "parquet" / HOUR_FILE).schema
    assert schema.names == SCHEMA.names
    assert [field.type for field in schema] == [field.type for field in SCHEMA]
    assert [field.nullable for field in schema] == [field.nullable for field in SCHEMA]


def test_every_column_is_compressed_with_zstd(tmp_path: Path) -> None:
    save(tmp_path, "02:04", body(line(vehicle())))

    convert(tmp_path)

    with pq.ParquetFile(tmp_path / "parquet" / HOUR_FILE) as file:
        row_group = file.metadata.row_group(0)
        used = {row_group.column(i).compression for i in range(row_group.num_columns)}
    assert used == {"ZSTD"}


def test_rows_are_sorted_by_line_then_vehicle_then_captured_time(
    tmp_path: Path,
) -> None:
    early, late = "2027-01-01T02:01:00Z", "2027-01-01T02:02:00Z"
    # Vehicles 9 and 10 would change places if they were sorted as text.
    save(
        tmp_path,
        "02:04",
        body(
            line(vehicle("10", late), vehicle("10", early), vehicle("9", late), cl=200),
            line(vehicle("50", early), cl=30),
        ),
    )

    convert(tmp_path)

    keys = [
        (row["line_id"], row["vehicle_id"], row["captured_at"])
        for row in read_rows(tmp_path)
    ]
    assert keys == [
        (30, 50, at("02:01")),
        (200, 9, at("02:02")),
        (200, 10, at("02:01")),
        (200, 10, at("02:02")),
    ]


def test_hour_with_only_empty_snapshots_gives_a_file_with_zero_rows(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    save(tmp_path, "02:04", body())
    save(tmp_path, "02:06", body(line()))

    result = convert(tmp_path)

    assert read_rows(tmp_path) == []
    assert result.path == tmp_path / "parquet" / HOUR_FILE
    assert numbers(result) == dict.fromkeys(NUMBERS, 0) | {"snapshots_read": 2}
    assert [log["level"] for log in read_logs()] == ["INFO"]


# The hour


@pytest.mark.parametrize(
    "hour",
    [
        pytest.param(datetime(2027, 1, 1, 2), id="no_time_zone"),  # noqa: DTZ001
        pytest.param(HOUR.replace(minute=2), id="minute"),
        pytest.param(HOUR.replace(second=1), id="second"),
        pytest.param(HOUR.replace(microsecond=1), id="microsecond"),
    ],
)
def test_hour_without_time_zone_or_not_at_its_start_is_refused(
    hour: datetime, tmp_path: Path
) -> None:
    save(tmp_path, "02:04", body(line(vehicle())))

    with pytest.raises(ValueError):
        convert_hour(tmp_path / "raw", tmp_path / "parquet", hour)

    assert files_in(tmp_path / "parquet") == []


def test_hour_in_sao_paulo_time_is_the_same_hour_in_utc(tmp_path: Path) -> None:
    save(tmp_path, "02:04", body(line(vehicle())))

    result = convert(tmp_path, datetime(2026, 12, 31, 23, tzinfo=SAO_PAULO))

    assert result.path == tmp_path / "parquet" / HOUR_FILE
    assert result.rows_written == 1


def test_only_the_snapshots_of_the_hour_are_used(tmp_path: Path) -> None:
    for clock, number in [("01:58", 1), ("02:00", 2), ("02:58", 3), ("03:00", 4)]:
        save(tmp_path, clock, body(line(vehicle(number))))

    convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [2, 3]
    assert files_in(tmp_path / "parquet") == [tmp_path / "parquet" / HOUR_FILE]


def test_position_captured_in_another_hour_stays_in_the_hour_of_the_planned_time(
    tmp_path: Path,
) -> None:
    save(tmp_path, "02:00", body(line(vehicle(ta="2027-01-01T01:59:50Z"))))

    convert(tmp_path)

    assert column(tmp_path, "captured_at") == [at("01:59:50")]


def test_hour_without_snapshots_writes_nothing_and_logs_nothing(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    save(tmp_path, "03:00", body(line(vehicle())))

    result = convert(tmp_path)

    assert result.path is None
    assert numbers(result) == dict.fromkeys(NUMBERS, 0)
    assert files_in(tmp_path / "parquet") == []
    assert read_logs() == []


def test_result_cannot_be_changed(tmp_path: Path) -> None:
    result = convert(tmp_path)

    with pytest.raises(AttributeError):
        result.rows_written = 5


# Processing again


def test_processing_the_same_hour_twice_does_not_change_the_rows(
    tmp_path: Path,
) -> None:
    save(tmp_path, "02:04", body(line(vehicle(2), vehicle(1))))
    save(tmp_path, "02:06", body(line(vehicle(1), vehicle(3), vehicle(None))))
    first_result = convert(tmp_path)
    first_rows = read_rows(tmp_path)

    second_result = convert(tmp_path)

    assert [row["vehicle_id"] for row in first_rows] == [1, 2, 3]
    assert read_rows(tmp_path) == first_rows
    assert second_result == first_result
    assert files_in(tmp_path / "parquet") == [tmp_path / "parquet" / HOUR_FILE]


def test_new_snapshot_appears_after_processing_the_hour_again(tmp_path: Path) -> None:
    save(tmp_path, "02:04", body(line(vehicle(1))))
    convert(tmp_path)
    save(tmp_path, "02:06", body(line(vehicle(1), vehicle(2))))

    convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [1, 2]


def test_older_file_is_replaced_and_not_joined_with_the_new_rows(
    tmp_path: Path,
) -> None:
    raw_file = save(tmp_path, "02:04", body(line(vehicle(1))))
    convert(tmp_path)
    raw_file.unlink()
    save(tmp_path, "02:06", body(line(vehicle(2))))

    convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [2]


# Repeated positions


def test_repeated_position_keeps_the_one_with_the_earliest_planned_time(
    tmp_path: Path,
) -> None:
    # Saved out of order, so that the order of creation does not help.
    for clock, latitude in [("02:08", -23.8), ("02:04", -23.4), ("02:06", -23.6)]:
        save(tmp_path, clock, body(line(vehicle(py=latitude))))

    result = convert(tmp_path)

    [row] = read_rows(tmp_path)
    assert (row["planned_at"], row["latitude"]) == (at("02:04"), -23.4)
    assert (result.rows_read, result.rows_repeated) == (3, 2)


def test_repeated_position_in_one_snapshot_keeps_the_first_in_the_file(
    tmp_path: Path,
) -> None:
    content = body(line(vehicle(py=-23.9), vehicle(py=-23.1)), line(vehicle(py=-23.95)))
    save(tmp_path, "02:04", content)

    result = convert(tmp_path)

    assert column(tmp_path, "latitude") == [-23.9]
    assert result.rows_repeated == 2


def test_vehicle_as_number_and_as_text_is_the_same_vehicle(tmp_path: Path) -> None:
    save(tmp_path, "02:04", body(line(vehicle(11000), vehicle("11000"))))

    result = convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [11000]
    assert result.rows_repeated == 1


def test_line_as_number_and_as_text_is_the_same_line(tmp_path: Path) -> None:
    save(tmp_path, "02:04", body(line(vehicle(), cl="1234"), line(vehicle(), cl=1234)))

    result = convert(tmp_path)

    assert column(tmp_path, "line_id") == [1234]
    assert result.rows_repeated == 1


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(line(vehicle(11001)), id="vehicle"),
        pytest.param(line(vehicle(ta="2027-01-01T02:03:31Z")), id="captured_time"),
        pytest.param(line(vehicle(), cl=1235), id="line"),
    ],
)
def test_position_with_one_different_part_of_the_key_is_not_repeated(
    other: dict[str, object], tmp_path: Path
) -> None:
    save(tmp_path, "02:04", body(line(vehicle()), other))

    result = convert(tmp_path)

    assert (result.rows_repeated, result.rows_written) == (0, 2)
    assert len(read_rows(tmp_path)) == 2


def test_same_position_in_two_hours_stays_in_both(tmp_path: Path) -> None:
    save(tmp_path, "02:58", body(line(vehicle())))
    save(tmp_path, "03:00", body(line(vehicle())))

    results = [convert(tmp_path), convert(tmp_path, at("03:00"))]

    assert [result.rows_written for result in results] == [1, 1]


# Invalid positions


@pytest.mark.parametrize(
    "invalid",
    [
        pytest.param(line(vehicle(p=MISSING)), id="vehicle_missing"),
        pytest.param(line(vehicle(p=None)), id="vehicle_null"),
        pytest.param(line(vehicle(p="")), id="vehicle_empty_text"),
        pytest.param(line(vehicle(p="11A00")), id="vehicle_with_letter"),
        pytest.param(line(vehicle(p="-11000")), id="vehicle_text_with_sign"),
        # Python says that this text has only digits, but int() refuses it.
        pytest.param(line(vehicle(p="11²")), id="vehicle_superscript"),
        pytest.param(line(vehicle(p=11000.5)), id="vehicle_fraction"),
        # In Python, True is also the number 1.
        pytest.param(line(vehicle(p=True)), id="vehicle_boolean"),
        pytest.param(line(vehicle(p=2**63)), id="vehicle_too_big_for_int64"),
        pytest.param(line(vehicle(p=str(2**63))), id="vehicle_text_too_big"),
        pytest.param(line(vehicle(ta=MISSING)), id="time_missing"),
        pytest.param(line(vehicle(ta=None)), id="time_null"),
        pytest.param(line(vehicle(ta="")), id="time_empty_text"),
        pytest.param(line(vehicle(ta="yesterday")), id="time_wrong_text"),
        pytest.param(line(vehicle(ta="2027-02-30T02:03:30Z")), id="time_impossible"),
        pytest.param(line(vehicle(ta=1798769010)), id="time_number"),
        pytest.param(line(vehicle(ta="2027-01-01T02:03:30")), id="time_without_zone"),
        pytest.param(line(None), id="position_null"),
        pytest.param(line("11000"), id="position_text"),
        pytest.param(line([11000]), id="position_list"),
        pytest.param(line(vehicle(), cl=MISSING), id="line_missing"),
        pytest.param(line(vehicle(), cl=None), id="line_null"),
        pytest.param(line(vehicle(), cl="ABC"), id="line_wrong_text"),
        pytest.param(line(vehicle(), cl=""), id="line_empty_text"),
        pytest.param(line(vehicle(), cl="12²"), id="line_superscript"),
        pytest.param(line(vehicle(), cl=True), id="line_boolean"),
        pytest.param(line(vehicle(), cl=2**63), id="line_too_big_for_int64"),
    ],
)
def test_position_without_a_valid_key_is_counted_and_not_written(
    invalid: dict[str, object], tmp_path: Path
) -> None:
    save(tmp_path, "02:04", body(invalid, line(vehicle(77))))

    result = convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [77]
    assert numbers(result) == {
        "snapshots_read": 1,
        "snapshots_failed": 0,
        "rows_read": 2,
        "rows_invalid": 1,
        "rows_repeated": 0,
        "rows_written": 1,
    }


def test_biggest_int64_is_a_valid_vehicle(tmp_path: Path) -> None:
    save(tmp_path, "02:04", body(line(vehicle(str(2**63 - 1)))))

    convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [2**63 - 1]


def test_same_invalid_position_twice_is_invalid_and_not_repeated(
    tmp_path: Path,
) -> None:
    save(tmp_path, "02:04", body(line(vehicle(None), vehicle(None))))

    result = convert(tmp_path)

    assert (result.rows_invalid, result.rows_repeated) == (2, 0)
    assert read_rows(tmp_path) == []


def test_hour_with_invalid_positions_creates_one_warning(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    save(tmp_path, "02:04", body(line(vehicle(None), vehicle(ta=None))))
    save(tmp_path, "02:06", body(line(vehicle(), cl=None), line(vehicle())))

    convert(tmp_path)

    assert [log["level"] for log in read_logs()].count("WARNING") == 1


def test_hour_with_repeated_but_no_invalid_positions_creates_no_warning(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    save(tmp_path, "02:04", body(line(vehicle(), vehicle())))

    convert(tmp_path)

    assert [log["level"] for log in read_logs()] == ["INFO"]


# The other columns


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("line_code", body(line(vehicle(), c=8000))),
        ("line_code", body(line(vehicle(), c=MISSING))),
        ("direction", body(line(vehicle(), sl="one"))),
        ("direction", body(line(vehicle(), sl=True))),
        ("direction", body(line(vehicle(), sl=1.5))),
        ("direction", body(line(vehicle(), sl=2**31))),
        ("direction", body(line(vehicle(), sl=MISSING))),
        ("destination_sign", body(line(vehicle(), lt0=["LAPA"]))),
        ("destination_sign", body(line(vehicle(), lt0=MISSING))),
        ("origin_sign", body(line(vehicle(), lt1={"name": "LAPA"}))),
        ("origin_sign", body(line(vehicle(), lt1=MISSING))),
        ("accessible", body(line(vehicle(a="true")))),
        ("accessible", body(line(vehicle(a=1)))),
        ("accessible", body(line(vehicle(a=MISSING)))),
        ("latitude", body(line(vehicle(py="north")))),
        ("latitude", body(line(vehicle(py=True)))),
        ("latitude", body(line(vehicle(py=MISSING)))),
        ("longitude", body(line(vehicle(px=[-46.6])))),
        ("longitude", body(line(vehicle(px=MISSING)))),
        ("api_reference_time", body(line(vehicle()), hr=2304)),
        ("api_reference_time", body(line(vehicle()), hr=MISSING)),
    ],
)
def test_wrong_type_or_missing_value_becomes_null_and_the_row_stays(
    name: str, content: bytes, tmp_path: Path
) -> None:
    save(tmp_path, "02:04", content)

    result = convert(tmp_path)

    [row] = read_rows(tmp_path)
    assert [key for key, value in row.items() if value is None] == [name]
    assert (result.rows_invalid, result.rows_written) == (0, 1)


def test_coordinate_without_a_fraction_is_still_a_number(tmp_path: Path) -> None:
    save(tmp_path, "02:04", body(line(vehicle(py=-23, px=-46))))

    convert(tmp_path)

    [row] = read_rows(tmp_path)
    assert (row["latitude"], row["longitude"]) == (-23.0, -46.0)


def test_coordinates_outside_sao_paulo_stay(tmp_path: Path) -> None:
    save(tmp_path, "02:04", body(line(vehicle(py=0.0, px=0.0))))

    convert(tmp_path)

    [row] = read_rows(tmp_path)
    assert (row["latitude"], row["longitude"]) == (0.0, 0.0)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("2027-01-01T02:03:30Z", at("02:03:30"), id="utc"),
        pytest.param(
            "2027-01-01T02:03:30.123456Z", at("02:03:30.123456"), id="microseconds"
        ),
        pytest.param("2026-12-31T23:03:30-03:00", at("02:03:30"), id="sao_paulo"),
    ],
)
def test_captured_time_is_the_same_moment_in_utc(
    text: str, expected: datetime, tmp_path: Path
) -> None:
    save(tmp_path, "02:04", body(line(vehicle(ta=text))))

    convert(tmp_path)

    assert column(tmp_path, "captured_at") == [expected]


# Snapshots that cannot be read


GOOD_GZIP = gzip.compress(body(line(vehicle(99))))
DAMAGED = [
    pytest.param(b"", id="empty_file"),
    pytest.param(b"this is not gzip", id="not_gzip"),
    pytest.param(GOOD_GZIP[:-20], id="gzip_cut_in_the_middle"),
    # The last 8 bytes of gzip have a number that checks the content.
    pytest.param(GOOD_GZIP[:-8] + b"\0" * 8, id="gzip_with_wrong_check"),
    pytest.param(GOOD_GZIP[:10] + b"\xff" * 40, id="gzip_with_damaged_data"),
    pytest.param(gzip.compress(b""), id="empty_body"),
    pytest.param(gzip.compress(b'{"hr": "23:04", "l": ['), id="invalid_json"),
    pytest.param(gzip.compress(b"[" * 100_000), id="too_many_levels"),
    pytest.param(gzip.compress(b'{"l": ["\xff"]}'), id="not_utf_8"),
    pytest.param(gzip.compress(b'{"hr": "23:04"}'), id="no_lines_field"),
    pytest.param(gzip.compress(b'{"l": null}'), id="lines_null"),
    pytest.param(gzip.compress(b'{"l": {"cl": 1}}'), id="lines_not_a_list"),
    pytest.param(gzip.compress(b"[]"), id="body_is_a_list"),
    pytest.param(gzip.compress(b"null"), id="body_is_null"),
    # The good line of these snapshots is not used either.
    pytest.param(gzip.compress(body(line(vehicle(99)), None)), id="line_is_null"),
    pytest.param(
        gzip.compress(body(line(vehicle(99)), line(vs=None))), id="vehicles_null"
    ),
    pytest.param(
        gzip.compress(body(line(vehicle(99)), line(vs=MISSING))), id="vehicles_missing"
    ),
    pytest.param(
        gzip.compress(body(line(vehicle(99)), line(vs={}))), id="vehicles_not_a_list"
    ),
]


@pytest.mark.parametrize("damaged", DAMAGED)
def test_damaged_snapshot_is_an_error_and_the_others_are_processed(
    damaged: bytes, tmp_path: Path, read_logs: ReadLogs
) -> None:
    save(tmp_path, "02:04", body(line(vehicle(1))))
    save(tmp_path, "02:06", b"").write_bytes(damaged)
    save(tmp_path, "02:08", body(line(vehicle(2))))

    result = convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [1, 2]
    assert (result.snapshots_read, result.snapshots_failed) == (2, 1)
    assert (result.rows_read, result.rows_written) == (2, 2)
    [error] = [log for log in read_logs() if log["level"] == "ERROR"]
    assert "20270101T020600Z.json.gz" in str(error)


def test_snapshot_that_the_disk_cannot_read_does_not_stop_the_others(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    save(tmp_path, "02:04", body(line(vehicle(1))))
    # Reading a folder as a file gives an OSError, like a problem of the disk.
    unreadable = save(tmp_path, "02:06", b"")
    unreadable.unlink()
    unreadable.mkdir()

    result = convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [1]
    assert (result.snapshots_read, result.snapshots_failed) == (1, 1)
    [error] = [log for log in read_logs() if log["level"] == "ERROR"]
    assert unreadable.name in str(error)


@pytest.mark.parametrize(
    "position",
    [
        pytest.param('{"p": 1, "ta": "T", "py": NaN, "px": Infinity}', id="nan"),
        pytest.param('{"p": 1, "ta": "T", "py": 1e999, "px": 1}', id="infinite"),
        pytest.param(f'{{"p": 1, "ta": "T", "py": 1{"0" * 400}}}', id="huge_number"),
        pytest.param(f'{{"p": 1, "ta": "T", "py": 1{"0" * 5000}}}', id="5000_digits"),
        pytest.param(f'{{"p": "1{"0" * 5000}", "ta": "T"}}', id="5000_digits_as_text"),
        pytest.param('{"p": 11000.0, "ta": "T"}', id="vehicle_with_zero_fraction"),
        pytest.param('{"p": -1, "ta": "T"}', id="negative_vehicle"),
        pytest.param('{"p": 1, "ta": "0001-01-01T00:00:00+14:00"}', id="year_zero"),
        pytest.param('{"p": "\\ud800", "ta": "\\ud800"}', id="half_character_in_key"),
    ],
)
def test_strange_value_does_not_stop_the_hour(position: str, tmp_path: Path) -> None:
    # The issue does not say what each value becomes, so this checks only the others.
    text = '{"hr": "23:04", "l": [{"cl": 1, "vs": [POSITION]}]}'
    position = position.replace('"T"', '"2027-01-01T02:03:30Z"')
    save(tmp_path, "02:04", text.replace("POSITION", position).encode())
    save(tmp_path, "02:06", body(line(vehicle(77))))

    convert(tmp_path)

    assert 77 in column(tmp_path, "vehicle_id")


def test_half_of_a_character_in_a_text_does_not_stop_the_hour(tmp_path: Path) -> None:
    # JSON can have it, but no file can: it does not exist in UTF-8.
    save(tmp_path, "02:04", body(line(vehicle(1), c="\ud800"), hr="\ud800"))
    save(tmp_path, "02:06", body(line(vehicle(77))))

    convert(tmp_path)

    assert 77 in column(tmp_path, "vehicle_id")


def test_hour_where_all_the_snapshots_fail_writes_no_file(tmp_path: Path) -> None:
    save(tmp_path, "02:04", b"not json")
    save(tmp_path, "02:06", b"{}")

    result = convert(tmp_path)

    assert files_in(tmp_path / "parquet") == []
    assert result.path is None
    assert numbers(result) == dict.fromkeys(NUMBERS, 0) | {"snapshots_failed": 2}


def test_hour_where_all_the_snapshots_fail_still_creates_one_info_record(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    save(tmp_path, "02:04", b"not json")
    save(tmp_path, "02:06", b"{}")

    convert(tmp_path)

    [info] = [log for log in read_logs() if log["level"] == "INFO"]
    expected = dict.fromkeys(NUMBERS, 0) | {"snapshots_failed": 2}
    assert {name: info.get(name) for name in NUMBERS} == expected


def test_older_file_stays_when_all_the_snapshots_fail(tmp_path: Path) -> None:
    raw_file = save(tmp_path, "02:04", body(line(vehicle(1))))
    convert(tmp_path)
    before = (tmp_path / "parquet" / HOUR_FILE).read_bytes()
    raw_file.write_bytes(b"damaged later")

    result = convert(tmp_path)

    assert result.path is None
    assert (tmp_path / "parquet" / HOUR_FILE).read_bytes() == before


# The raw folder


OTHER_NAMES = [
    "20270101T020600Z.json.gz.tmp",
    "20270101T020600Z.json",
    "copy-20270101T020600Z.json.gz",
    "20270101T020600Z (1).json.gz",
    "notes.json.gz",
    ".DS_Store",
    # The times of another hour and of another day.
    "20270101T030000Z.json.gz",
    "20261231T020600Z.json.gz",
    # Python also reads this one as 02:06:00, but the collector always writes the zeros.
    "20270101T2600Z.json.gz",
]


@pytest.mark.parametrize("name", OTHER_NAMES)
def test_file_with_another_name_is_ignored(
    name: str, tmp_path: Path, read_logs: ReadLogs
) -> None:
    snapshot = save(tmp_path, "02:04", body(line(vehicle(1))))
    snapshot.with_name(name).write_bytes(gzip.compress(body(line(vehicle(2)))))

    result = convert(tmp_path)

    assert column(tmp_path, "vehicle_id") == [1]
    assert (result.snapshots_read, result.snapshots_failed) == (1, 0)
    assert "ERROR" not in [log["level"] for log in read_logs()]


def test_hour_with_only_a_temporary_file_has_no_snapshots(tmp_path: Path) -> None:
    snapshot = save(tmp_path, "02:04", body(line(vehicle())))
    snapshot.rename(snapshot.with_name(snapshot.name + ".tmp"))

    result = convert(tmp_path)

    assert result.path is None
    assert numbers(result) == dict.fromkeys(NUMBERS, 0)
    assert files_in(tmp_path / "parquet") == []


def test_raw_files_are_never_changed(tmp_path: Path) -> None:
    good = save(tmp_path, "02:04", body(line(vehicle(), vehicle(), vehicle(None))))
    save(tmp_path, "02:06", b"not json")
    good.with_name("20270101T020800Z.json.gz.tmp").write_bytes(b"cut")

    def state() -> dict[Path, tuple[bytes, int]]:
        return {
            path: (path.read_bytes(), path.stat().st_mtime_ns)
            for path in files_in(tmp_path / "raw")
        }

    before = state()

    convert(tmp_path)

    assert len(before) == 3
    assert state() == before


# Logs


def test_hour_creates_one_info_record_with_the_numbers(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    save(tmp_path, "02:04", body(line(vehicle(1), vehicle(2), vehicle(None))))
    save(tmp_path, "02:06", body(line(vehicle(1), vehicle(2), vehicle(3))))
    save(tmp_path, "02:08", b"not json")

    result = convert(tmp_path)

    expected = {
        "snapshots_read": 2,
        "snapshots_failed": 1,
        "rows_read": 6,
        "rows_invalid": 1,
        "rows_repeated": 2,
        "rows_written": 3,
    }
    assert numbers(result) == expected
    [info] = [log for log in read_logs() if log["level"] == "INFO"]
    assert {name: info.get(name) for name in NUMBERS} == expected


# Comparison with a count that does not use the code of this issue


def invented_hour(tmp_path: Path) -> None:
    """Save 30 snapshots of 300 vehicles. Many do not move between two snapshots."""
    chance = random.Random(5)
    last_position: dict[int, dict[str, object]] = {}
    for minute in range(0, 60, 2):
        planned_at = HOUR + timedelta(minutes=minute)
        vehicles_by_line: dict[int, list[object]] = {cl: [] for cl in range(100, 120)}
        for number in range(300):
            if number not in last_position or chance.random() < 0.7:
                captured_at = planned_at - timedelta(seconds=chance.randint(5, 110))
                last_position[number] = vehicle(
                    # The API sends the number as text or as a number.
                    str(number) if number % 2 else number,
                    captured_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    a=chance.random() < 0.9,
                    py=round(-23.5 + chance.uniform(-0.2, 0.2), 6),
                    px=round(-46.6 + chance.uniform(-0.2, 0.2), 6),
                )
            if chance.random() < 0.95:  # Sometimes a vehicle is not in the answer.
                vehicles_by_line[100 + number % 20].append(last_position[number])
        vehicles_by_line[100].append(vehicle(None))
        lines = [
            line(*vehicles, cl=cl, c=f"{cl}-10", sl=1 + cl % 2)
            for cl, vehicles in vehicles_by_line.items()
        ]
        save(tmp_path, f"02:{minute:02}", body(*lines, hr=f"23:{minute:02}"))


def test_rows_match_the_raw_files_of_a_realistic_hour(tmp_path: Path) -> None:
    invented_hour(tmp_path)
    raw_files = files_in(tmp_path / "raw")

    result = convert(tmp_path)

    # Read the raw files again in a simple way. Their names are in order of time.
    expected: dict[tuple[object, ...], dict[str, object]] = {}
    total = invalid = 0
    for path in raw_files:
        answer = json.loads(gzip.decompress(path.read_bytes()))
        for bus_line in answer["l"]:
            for position in bus_line["vs"]:
                total += 1
                if position["p"] is None:
                    invalid += 1
                    continue
                captured_at = datetime.fromisoformat(position["ta"])
                key = (bus_line["cl"], int(position["p"]), captured_at)
                expected.setdefault(
                    key,
                    {
                        "vehicle_id": int(position["p"]),
                        "captured_at": captured_at,
                        "line_id": bus_line["cl"],
                        "line_code": bus_line["c"],
                        "direction": bus_line["sl"],
                        "destination_sign": bus_line["lt0"],
                        "origin_sign": bus_line["lt1"],
                        "accessible": position["a"],
                        "latitude": position["py"],
                        "longitude": position["px"],
                        "api_reference_time": answer["hr"],
                        "planned_at": datetime.strptime(
                            path.name, "%Y%m%dT%H%M%SZ.json.gz"
                        ).replace(tzinfo=UTC),
                        "source_file": path.relative_to(tmp_path / "raw").as_posix(),
                    },
                )
    repeated = total - invalid - len(expected)
    assert (len(raw_files), invalid) == (30, 30)
    assert repeated > 1000, "the example must have many repeated positions"

    assert read_rows(tmp_path) == [expected[key] for key in sorted(expected)]
    assert numbers(result) == {
        "snapshots_read": 30,
        "snapshots_failed": 0,
        "rows_read": total,
        "rows_invalid": invalid,
        "rows_repeated": repeated,
        "rows_written": len(expected),
    }
