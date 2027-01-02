"""Tests of `python -m mobilidade_sp.gtfs_load` in real processes."""

import random
import subprocess
import sys
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from conftest import parse_json_lines
from gtfs_zip import MINIMAL, MINIMAL_ROWS, files_in, gtfs, info_names_the_day

MODULE = "mobilidade_sp.gtfs_load"
TIMEOUT_SECONDS = 60
A = gtfs(routes="route_id\nA\n")
B = gtfs(routes="route_id\nB\n")

# Runs the real command, but no file can have more bytes than the limit. A bigger one
# fails in the middle of the write, as with a full disk.
PROGRAM_WITH_FILE_LIMIT = f"""
import resource, runpy, sys
limit = int(sys.argv.pop(1))
resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
runpy.run_module("{MODULE}", run_name="__main__", alter_sys=True)
"""
LIMITED = ("-c", PROGRAM_WITH_FILE_LIMIT, "50000")


def big_gtfs() -> bytes:
    """A GTFS whose ZIP and whose table `stops` both need more than 100 kB."""
    # Random numbers cannot be compressed much.
    numbers = random.Random(6).sample(range(10**15), 20_000)
    return gtfs(stops="stop_id\n" + "".join(f"{number}\n" for number in numbers))


def run(
    tmp_path: Path,
    *arguments: str,
    program: tuple[str, ...] = ("-m", MODULE),
    default_folders: bool = False,
) -> subprocess.CompletedProcess[str]:
    folders = {
        "RAW_DATA_DIR": str(tmp_path / "raw"),
        "PARQUET_DATA_DIR": str(tmp_path / "parquet"),
    }
    return subprocess.run(
        [sys.executable, *program, *arguments],
        # There is no token here: the command must not need one.
        env={"PYTHONDONTWRITEBYTECODE": "1"} | ({} if default_folders else folders),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
    )


def load(
    tmp_path: Path, day: str, content: bytes, program: tuple[str, ...] = ("-m", MODULE)
) -> subprocess.CompletedProcess[str]:
    """Run the command with --file, for a ZIP with this content."""
    (tmp_path / "schedule.zip").write_bytes(content)
    return run(
        tmp_path,
        "--date",
        day,
        "--file",
        str(tmp_path / "schedule.zip"),
        program=program,
    )


def logs_of(result: subprocess.CompletedProcess[str]) -> list[dict[str, object]]:
    return parse_json_lines(result.stdout + result.stderr)


def assert_success(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, result.stdout + result.stderr


def error_of(result: subprocess.CompletedProcess[str]) -> str:
    """Check that the command failed with an ERROR. Returns the ERROR messages."""
    assert result.returncode == 1, result.stdout + result.stderr
    # Only the message: the time of a record could have the expected date or line.
    errors = [log["message"] for log in logs_of(result) if log["level"] == "ERROR"]
    assert errors
    return str(errors)


def stored(tmp_path: Path) -> dict[str, dict[str, tuple[bytes, int]]]:
    return {name: files_in(tmp_path / name) for name in ("raw", "parquet")}


def table_file(tmp_path: Path, table: str, day: str) -> Path:
    folder = tmp_path / "parquet" / "gtfs" / table / f"valid_from={day}"
    return folder / f"{table}.parquet"


def first_column(tmp_path: Path, table: str, day: str) -> list[str | None]:
    with pq.ParquetFile(table_file(tmp_path, table, day)) as file:
        return file.read().column(0).to_pylist()


# Success


def test_command_stores_and_converts_a_version_without_a_token(tmp_path: Path) -> None:
    result = load(tmp_path, "2027-01-02", A)

    assert_success(result)
    raw = tmp_path / "raw" / "gtfs" / "valid_from=2027-01-02" / "gtfs.zip"
    assert raw.read_bytes() == A
    assert first_column(tmp_path, "routes", "2027-01-02") == ["A"]
    [record] = [log for log in logs_of(result) if "rows_by_table" in log]
    assert record["level"] == "INFO"
    assert record["valid_from"] == "2027-01-02"
    assert record["already_stored"] is False
    assert record["rows_by_table"] == MINIMAL_ROWS


def test_default_folders_are_data_raw_and_data_parquet(tmp_path: Path) -> None:
    (tmp_path / "schedule.zip").write_bytes(A)

    arguments = ("--date", "2027-01-02", "--file", "schedule.zip")
    result = run(tmp_path, *arguments, default_folders=True)

    assert_success(result)
    version = "valid_from=2027-01-02"
    assert (tmp_path / "data/raw/gtfs" / version / "gtfs.zip").is_file()
    assert (
        tmp_path / "data/parquet/gtfs/routes" / version / "routes.parquet"
    ).is_file()


def test_date_alone_converts_the_stored_version_again(tmp_path: Path) -> None:
    assert_success(load(tmp_path, "2027-01-02", A))
    (tmp_path / "schedule.zip").unlink()
    table_file(tmp_path, "routes", "2027-01-02").unlink()

    result = run(tmp_path, "--date", "2027-01-02")

    assert_success(result)
    assert first_column(tmp_path, "routes", "2027-01-02") == ["A"]


def test_date_in_the_future_is_accepted(tmp_path: Path) -> None:
    assert_success(load(tmp_path, "2999-12-31", A))

    assert first_column(tmp_path, "routes", "2999-12-31") == ["A"]


def test_content_of_the_closest_earlier_version_ends_with_exit_code_0(
    tmp_path: Path,
) -> None:
    assert_success(load(tmp_path, "2027-01-02", A))
    before = stored(tmp_path)

    result = load(tmp_path, "2027-02-01", A)

    assert_success(result)
    assert stored(tmp_path) == before
    assert info_names_the_day("2027-01-02", logs_of(result))


# Failure


def test_other_content_on_the_same_date_ends_with_exit_code_1(tmp_path: Path) -> None:
    assert_success(load(tmp_path, "2027-01-02", A))
    before = stored(tmp_path)

    result = load(tmp_path, "2027-01-02", B)

    assert "2027-01-02" in error_of(result)
    assert stored(tmp_path) == before


def test_refused_zip_ends_with_exit_code_1_and_leaves_no_file(tmp_path: Path) -> None:
    text = "stop_id\n" + "S1\n" * 15 + "S1,too many\n"

    result = load(tmp_path, "2027-01-02", gtfs(stops=text))

    error = error_of(result)
    assert "stops" in error
    assert "17" in error
    assert stored(tmp_path) == {"raw": {}, "parquet": {}}


def test_date_alone_with_no_stored_version_ends_with_exit_code_1(
    tmp_path: Path,
) -> None:
    result = run(tmp_path, "--date", "2027-01-02")

    assert "2027-01-02" in error_of(result)
    assert stored(tmp_path) == {"raw": {}, "parquet": {}}


def test_file_that_does_not_exist_ends_with_exit_code_1(tmp_path: Path) -> None:
    result = run(tmp_path, "--date", "2027-01-02", "--file", "nothing_here.zip")

    assert "nothing_here.zip" in error_of(result)
    assert stored(tmp_path) == {"raw": {}, "parquet": {}}


@pytest.mark.parametrize(
    "arguments",
    [
        pytest.param([], id="no_arguments"),
        pytest.param(["--file", "schedule.zip"], id="no_date"),
        pytest.param(["--date", "tomorrow", "--file", "schedule.zip"], id="not_a_date"),
        pytest.param(
            ["--date", "2027-02-30", "--file", "schedule.zip"], id="impossible_date"
        ),
        pytest.param(["--date", "2027-01-02", "--file"], id="file_without_a_path"),
        pytest.param(
            ["--date", "2027-01-02", "--file", "schedule.zip", "--unknown"],
            id="unknown_argument",
        ),
    ],
)
def test_wrong_arguments_end_with_exit_code_2_and_write_nothing(
    arguments: list[str], tmp_path: Path
) -> None:
    (tmp_path / "schedule.zip").write_bytes(A)

    result = run(tmp_path, *arguments)

    assert result.returncode == 2, result.stdout + result.stderr
    assert stored(tmp_path) == {"raw": {}, "parquet": {}}


# A write that fails in the middle of a file


def test_zip_that_cannot_be_copied_completely_is_not_a_version(tmp_path: Path) -> None:
    assert_success(load(tmp_path, "2027-01-02", A))
    before = stored(tmp_path)

    failed = load(tmp_path, "2027-02-01", big_gtfs(), program=LIMITED)

    error_of(failed)
    raw = tmp_path / "raw" / "gtfs" / "valid_from=2027-02-01" / "gtfs.zip"
    assert not raw.exists()
    assert not list((tmp_path / "parquet").rglob("valid_from=2027-02-01/*.parquet"))
    # There is nothing to convert again, and the closest earlier version is still A.
    error_of(run(tmp_path, "--date", "2027-02-01"))
    assert_success(load(tmp_path, "2027-03-01", A))
    assert not (tmp_path / "raw/gtfs/valid_from=2027-03-01/gtfs.zip").exists()
    # The same command works when there is space again.
    assert_success(load(tmp_path, "2027-02-01", big_gtfs()))
    assert raw.read_bytes() == big_gtfs()
    assert len(first_column(tmp_path, "stops", "2027-02-01")) == 20_000
    after = stored(tmp_path)
    for folder in ("raw", "parquet"):
        assert before[folder].items() <= after[folder].items()


@pytest.mark.parametrize("with_file", [True, False])
def test_table_that_cannot_be_written_completely_does_not_appear(
    with_file: bool, tmp_path: Path
) -> None:
    day = "2027-01-02"
    assert_success(load(tmp_path, day, big_gtfs()))
    for table in MINIMAL:
        table_file(tmp_path, table, day).unlink()

    # The ZIP is already stored, so only the table `stops` is too big for the limit.
    error_of(run(tmp_path, "--date", day, program=LIMITED))

    assert not table_file(tmp_path, "stops", day).exists()
    again = (
        load(tmp_path, day, big_gtfs()) if with_file else run(tmp_path, "--date", day)
    )
    assert_success(again)
    assert all(table_file(tmp_path, table, day).is_file() for table in MINIMAL)
    assert len(first_column(tmp_path, "stops", day)) == 20_000


def test_failed_conversion_keeps_the_older_complete_table(tmp_path: Path) -> None:
    assert_success(load(tmp_path, "2027-01-02", big_gtfs()))
    table = table_file(tmp_path, "stops", "2027-01-02")
    before = table.read_bytes()

    error_of(run(tmp_path, "--date", "2027-01-02", program=LIMITED))

    assert table.read_bytes() == before
