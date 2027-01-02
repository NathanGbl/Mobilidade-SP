"""Tests of `python -m mobilidade_sp.positions_parquet` in real processes."""

import json
import random
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from conftest import parse_json_lines

from mobilidade_sp.raw_storage import RawStorage

MODULE = "mobilidade_sp.positions_parquet"
TIMEOUT_SECONDS = 60

# Runs the real command, but no file can have more bytes than the limit. A bigger one
# fails in the middle of the write, as with a full disk.
PROGRAM_WITH_FILE_LIMIT = f"""
import resource, runpy, sys
limit = int(sys.argv.pop(1))
resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
runpy.run_module("{MODULE}", run_name="__main__", alter_sys=True)
"""

# Runs the real command, but there is no memory to read a snapshot with vehicle 666.
# This needs the program to read the JSON with the `json` module.
PROGRAM_WITHOUT_MEMORY = f"""
import json, runpy
real_loads = json.loads

def loads(text, *args, **kwargs):
    if "666" in str(text):
        raise MemoryError
    return real_loads(text, *args, **kwargs)

json.loads = loads
runpy.run_module("{MODULE}", run_name="__main__", alter_sys=True)
"""


def snapshot(*vehicles: object) -> bytes:
    """An answer of the API with one line and these vehicle numbers."""
    positions = [
        {"p": p, "a": True, "ta": "2027-01-01T02:03:30Z", "py": -23.5, "px": -46.6}
        for p in vehicles
    ]
    bus_line = {"c": "8000-10", "cl": 1, "sl": 1, "lt0": "A", "lt1": "B"}
    return json.dumps({"hr": "23:04", "l": [bus_line | {"vs": positions}]}).encode()


def save(tmp_path: Path, planned_at: str, content: bytes) -> Path:
    """Save a raw snapshot. The time is in UTC, such as 2027-01-01T02:04."""
    moment = datetime.fromisoformat(f"{planned_at}:00+00:00")
    return RawStorage(tmp_path / "raw").save_snapshot(moment, content)


def run(
    tmp_path: Path, *arguments: str, program: tuple[str, ...] = ("-m", MODULE)
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *program, *arguments],
        # There is no token here: the command must not need one.
        env={
            "RAW_DATA_DIR": str(tmp_path / "raw"),
            "PARQUET_DATA_DIR": str(tmp_path / "parquet"),
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
    )


def logs_of(result: subprocess.CompletedProcess[str]) -> list[dict[str, object]]:
    return parse_json_lines(result.stdout + result.stderr)


def hour_file(tmp_path: Path, date: str, hour: str) -> Path:
    folder = tmp_path / "parquet" / "posicoes" / f"date={date}" / f"hour={hour}"
    return folder / "posicoes.parquet"


def parquet_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "parquet").rglob("*.parquet"))


def vehicles_in(path: Path) -> list[int]:
    with pq.ParquetFile(path) as file:
        return file.read(["vehicle_id"]).column("vehicle_id").to_pylist()


# Dates


def test_one_day_is_its_utc_hours_from_midnight_to_midnight(tmp_path: Path) -> None:
    save(tmp_path, "2026-12-31T23:58", snapshot(1))
    save(tmp_path, "2027-01-01T00:00", snapshot(2))
    save(tmp_path, "2027-01-01T23:58", snapshot(3))
    save(tmp_path, "2027-01-02T00:00", snapshot(4))

    result = run(tmp_path, "--date", "2027-01-01")

    assert result.returncode == 0, result.stdout + result.stderr
    first = hour_file(tmp_path, "2027-01-01", "00")
    last = hour_file(tmp_path, "2027-01-01", "23")
    assert parquet_files(tmp_path) == [first, last]
    assert (vehicles_in(first), vehicles_in(last)) == ([2], [3])


def test_one_command_processes_an_interval_with_its_last_day(tmp_path: Path) -> None:
    save(tmp_path, "2026-12-30T12:00", snapshot(1))
    save(tmp_path, "2026-12-31T12:00", snapshot(2))
    # There is nothing on 2027-01-01.
    save(tmp_path, "2027-01-02T12:00", snapshot(3))
    save(tmp_path, "2027-01-03T12:00", snapshot(4))

    result = run(tmp_path, "--date", "2026-12-31", "--end-date", "2027-01-02")

    assert result.returncode == 0, result.stdout + result.stderr
    assert parquet_files(tmp_path) == [
        hour_file(tmp_path, "2026-12-31", "12"),
        hour_file(tmp_path, "2027-01-02", "12"),
    ]


def test_end_date_equal_to_the_date_is_one_day(tmp_path: Path) -> None:
    save(tmp_path, "2027-01-01T12:00", snapshot(1))

    result = run(tmp_path, "--date", "2027-01-01", "--end-date", "2027-01-01")

    assert result.returncode == 0, result.stdout + result.stderr
    assert parquet_files(tmp_path) == [hour_file(tmp_path, "2027-01-01", "12")]


def test_hours_are_processed_in_order_of_time_with_one_info_record_each(
    tmp_path: Path,
) -> None:
    # The number of vehicles shows which hour each record is about.
    save(tmp_path, "2027-01-02T00:00", snapshot(1, 2, 3, 4))
    save(tmp_path, "2027-01-01T13:00", snapshot(1, 2, 3))
    save(tmp_path, "2027-01-01T02:00", snapshot(1, 2))
    save(tmp_path, "2027-01-01T01:00", snapshot(1))

    result = run(tmp_path, "--date", "2027-01-01", "--end-date", "2027-01-02")

    logs = logs_of(result)
    assert all({"timestamp", "level", "logger", "message"} <= set(log) for log in logs)
    hours = [log for log in logs if log["level"] == "INFO" and "rows_written" in log]
    assert [log["rows_written"] for log in hours] == [1, 2, 3, 4]


def test_day_without_snapshots_writes_nothing_and_ends_with_exit_code_0(
    tmp_path: Path,
) -> None:
    save(tmp_path, "2027-01-02T00:00", snapshot(1))

    result = run(tmp_path, "--date", "2027-01-01")

    assert result.returncode == 0, result.stdout + result.stderr
    logs_of(result)
    assert parquet_files(tmp_path) == []


def test_running_the_command_twice_gives_the_same_rows(tmp_path: Path) -> None:
    save(tmp_path, "2027-01-01T02:04", snapshot(2, 1))
    save(tmp_path, "2027-01-01T02:06", snapshot(1, 3))
    path = hour_file(tmp_path, "2027-01-01", "02")

    for _ in range(2):
        result = run(tmp_path, "--date", "2027-01-01")

        assert result.returncode == 0, result.stdout + result.stderr
        assert vehicles_in(path) == [1, 2, 3]
        assert parquet_files(tmp_path) == [path]


# Folders


def test_default_folders_are_data_raw_and_data_parquet(tmp_path: Path) -> None:
    moment = datetime.fromisoformat("2027-01-01T02:04:00+00:00")
    RawStorage(tmp_path / "data" / "raw").save_snapshot(moment, snapshot(1))

    result = subprocess.run(
        [sys.executable, "-m", MODULE, "--date", "2027-01-01"],
        env={},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    folder = tmp_path / "data/parquet/posicoes/date=2027-01-01/hour=02"
    assert vehicles_in(folder / "posicoes.parquet") == [1]


# Exit codes


def test_invalid_positions_do_not_change_the_exit_code(tmp_path: Path) -> None:
    save(tmp_path, "2027-01-01T02:04", snapshot(1, None))

    result = run(tmp_path, "--date", "2027-01-01")

    assert result.returncode == 0, result.stdout + result.stderr
    assert [log["level"] for log in logs_of(result)].count("WARNING") == 1


def test_damaged_snapshot_ends_with_exit_code_1_after_processing_the_others(
    tmp_path: Path,
) -> None:
    save(tmp_path, "2027-01-01T02:04", b"not json")
    save(tmp_path, "2027-01-01T02:06", snapshot(1))
    save(tmp_path, "2027-01-01T03:00", snapshot(2))

    result = run(tmp_path, "--date", "2027-01-01")

    assert vehicles_in(hour_file(tmp_path, "2027-01-01", "02")) == [1]
    assert vehicles_in(hour_file(tmp_path, "2027-01-01", "03")) == [2]
    assert result.returncode == 1
    [error] = [log for log in logs_of(result) if log["level"] == "ERROR"]
    assert "20270101T020400Z.json.gz" in str(error)


def test_hour_where_all_snapshots_fail_ends_with_exit_code_1_and_no_file(
    tmp_path: Path,
) -> None:
    save(tmp_path, "2027-01-01T02:04", b"not json")
    save(tmp_path, "2027-01-01T03:00", snapshot(2))

    result = run(tmp_path, "--date", "2027-01-01")

    assert parquet_files(tmp_path) == [hour_file(tmp_path, "2027-01-01", "03")]
    assert result.returncode == 1


def test_raw_folder_that_does_not_exist_ends_with_exit_code_1_and_an_error(
    tmp_path: Path,
) -> None:
    result = run(tmp_path, "--date", "2027-01-01")

    assert result.returncode == 1
    [error] = [log for log in logs_of(result) if log["level"] == "ERROR"]
    assert str(tmp_path / "raw") in str(error)
    assert parquet_files(tmp_path) == []


def test_hour_folder_that_cannot_be_listed_is_a_failure_and_not_an_empty_hour(
    tmp_path: Path,
) -> None:
    save(tmp_path, "2027-01-01T03:00", snapshot(2))
    # A file in the place of the folder fails for every user. A folder without
    # permission would not fail for root.
    (tmp_path / "raw/posicoes/date=2027-01-01/hour=02").write_bytes(b"")

    result = run(tmp_path, "--date", "2027-01-01")

    assert parquet_files(tmp_path) == [hour_file(tmp_path, "2027-01-01", "03")]
    assert result.returncode == 1
    assert "ERROR" in [log["level"] for log in logs_of(result)]


def test_failed_write_keeps_the_older_file_and_processes_the_other_hours(
    tmp_path: Path,
) -> None:
    save(tmp_path, "2027-01-01T02:04", snapshot(1))
    first_run = run(tmp_path, "--date", "2027-01-01")
    assert first_run.returncode == 0, first_run.stdout + first_run.stderr
    older = hour_file(tmp_path, "2027-01-01", "02")
    before = older.read_bytes()
    # Random numbers cannot be compressed much: this file needs more than 100 kB.
    many = random.Random(5).sample(range(10**15), 20_000)
    save(tmp_path, "2027-01-01T02:06", snapshot(*many))
    save(tmp_path, "2027-01-01T01:00", snapshot(*many))
    save(tmp_path, "2027-01-01T03:00", snapshot(3))

    limited = ("-c", PROGRAM_WITH_FILE_LIMIT, "50000")
    result = run(tmp_path, "--date", "2027-01-01", program=limited)

    later = hour_file(tmp_path, "2027-01-01", "03")
    # Hour 01 had no older file, so it must not have a file now.
    assert parquet_files(tmp_path) == [older, later]
    assert older.read_bytes() == before
    assert vehicles_in(later) == [3]
    assert result.returncode == 1
    assert "ERROR" in [log["level"] for log in logs_of(result)]


def test_hour_that_fails_with_an_unexpected_error_does_not_stop_the_others(
    tmp_path: Path,
) -> None:
    save(tmp_path, "2027-01-01T02:00", snapshot(666))
    save(tmp_path, "2027-01-01T03:00", snapshot(3))

    without_memory = ("-c", PROGRAM_WITHOUT_MEMORY)
    result = run(tmp_path, "--date", "2027-01-01", program=without_memory)

    assert parquet_files(tmp_path) == [hour_file(tmp_path, "2027-01-01", "03")]
    assert result.returncode == 1
    assert "ERROR" in [log["level"] for log in logs_of(result)]


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param([], id="no_date"),
        pytest.param(["--end-date", "2027-01-01"], id="only_end_date"),
        pytest.param(["--date", "yesterday"], id="not_a_date"),
        pytest.param(["--date", "2027-02-30"], id="impossible_date"),
        pytest.param(
            ["--date", "2027-01-01", "--end-date", "2027-13-01"],
            id="impossible_end_date",
        ),
        pytest.param(
            ["--date", "2027-01-01", "--end-date", "2026-12-31"],
            id="end_before_start",
        ),
        pytest.param(["--date", "2027-01-01", "--unknown"], id="unknown_argument"),
    ],
)
def test_wrong_arguments_end_with_exit_code_2_and_write_nothing(
    arguments: list[str], tmp_path: Path
) -> None:
    save(tmp_path, "2026-12-31T12:00", snapshot(1))
    save(tmp_path, "2027-01-01T12:00", snapshot(1))

    result = run(tmp_path, *arguments)

    assert result.returncode == 2, result.stdout + result.stderr
    assert parquet_files(tmp_path) == []
