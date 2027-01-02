import gzip
import json
import signal
import subprocess
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from mobilidade_sp.raw_storage import Gap, RawStorage

SAO_PAULO = timezone(timedelta(hours=-3))

# Strange spacing, an accent and a final newline: parsing this JSON and writing it
# again would change the bytes.
BODY = '{"hr": "23:06",  "l":[{"lt0":"PRAÇA", "vs":[]}] }\n'.encode()


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def make_gap(first: datetime, last: datetime | None = None, missed: int = 1) -> Gap:
    return Gap(
        first_planned_at=first,
        last_planned_at=last or first,
        missed_snapshots=missed,
        reason="api_error",
        error_type="TemporaryApiError",
        recorded_at=utc("2027-01-03 12:00:05"),
    )


def files_in(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


# Snapshots


@pytest.mark.parametrize(
    ("planned_at", "expected"),
    [
        pytest.param(
            utc("2027-01-01 02:06"),
            "date=2027-01-01/hour=02/20270101T020600Z.json.gz",
            id="utc",
        ),
        pytest.param(
            utc("2026-12-31 23:58"),
            "date=2026-12-31/hour=23/20261231T235800Z.json.gz",
            id="last_planned_time_of_the_day",
        ),
        pytest.param(
            utc("2027-01-01 00:00"),
            "date=2027-01-01/hour=00/20270101T000000Z.json.gz",
            id="midnight",
        ),
        pytest.param(
            datetime(2026, 12, 31, 23, 6, tzinfo=SAO_PAULO),
            "date=2027-01-01/hour=02/20270101T020600Z.json.gz",
            id="sao_paulo_time_is_converted",
        ),
    ],
)
def test_snapshot_path_uses_the_planned_time_in_utc(
    planned_at: datetime, expected: str, tmp_path: Path
) -> None:
    path = RawStorage(tmp_path).save_snapshot(planned_at, BODY)

    assert path == tmp_path / "posicoes" / expected
    assert path.is_file()


@pytest.mark.parametrize("body", [BODY, b"", b"\x00\xff not json"])
def test_decompressed_snapshot_is_identical_to_the_body(
    body: bytes, tmp_path: Path
) -> None:
    path = RawStorage(tmp_path).save_snapshot(utc("2027-01-01 02:06"), body)

    assert gzip.decompress(path.read_bytes()) == body


def test_root_folder_is_created_when_it_does_not_exist(tmp_path: Path) -> None:
    path = RawStorage(tmp_path / "new" / "raw").save_snapshot(
        utc("2027-01-01 02:06"), BODY
    )

    assert path.is_file()


@pytest.mark.parametrize(
    "same_time",
    [
        pytest.param(utc("2027-01-01 02:06"), id="utc"),
        pytest.param(datetime(2026, 12, 31, 23, 6, tzinfo=SAO_PAULO), id="sao_paulo"),
    ],
)
def test_existing_snapshot_is_not_overwritten(
    same_time: datetime, tmp_path: Path
) -> None:
    storage = RawStorage(tmp_path)
    path = storage.save_snapshot(utc("2027-01-01 02:06"), BODY)
    before = path.read_bytes()

    with pytest.raises(FileExistsError):
        storage.save_snapshot(same_time, b"other body")

    assert path.read_bytes() == before


def test_snapshot_time_without_zone_is_refused(tmp_path: Path) -> None:
    without_zone = utc("2027-01-01 02:06").replace(tzinfo=None)

    with pytest.raises(ValueError):
        RawStorage(tmp_path).save_snapshot(without_zone, BODY)

    assert files_in(tmp_path) == []


# The system refuses files above 1000 bytes in this process, and the body needs more
# than that. So the write really fails in the middle, whatever way the code writes.
SAVE_WITH_A_FILE_SIZE_LIMIT = """
import random, resource, signal, sys
from datetime import UTC, datetime
from pathlib import Path
from mobilidade_sp.raw_storage import RawStorage

kill_process = sys.argv[2] == "crash"
signal.signal(signal.SIGXFSZ, signal.SIG_DFL if kill_process else signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
resource.setrlimit(resource.RLIMIT_FSIZE, (1000, 1000))
body = random.Random(0).randbytes(100_000)
try:
    RawStorage(Path(sys.argv[1])).save_snapshot(datetime(2027, 1, 1, tzinfo=UTC), body)
except OSError:
    sys.exit(7)
"""


@pytest.mark.parametrize(
    ("failure", "exit_code"),
    [("crash", -signal.SIGXFSZ), ("error", 7)],
)
def test_failure_in_the_middle_of_a_write_leaves_no_snapshot(
    failure: str, exit_code: int, tmp_path: Path
) -> None:
    storage = RawStorage(tmp_path)
    storage.save_snapshot(utc("2026-12-31 23:58"), BODY)

    result = subprocess.run(
        [sys.executable, "-B", "-c", SAVE_WITH_A_FILE_SIZE_LIMIT, tmp_path, failure],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == exit_code, result.stderr
    final = tmp_path / "posicoes/date=2027-01-01/hour=00/20270101T000000Z.json.gz"
    assert not final.exists()
    # What the crash left behind is not taken for a snapshot, and does not block the
    # next try.
    assert storage.last_planned_at() == utc("2026-12-31 23:58")
    storage.save_snapshot(utc("2027-01-01 00:00"), BODY)
    assert gzip.decompress(final.read_bytes()) == BODY


# Gaps


def test_gap_is_one_json_line_with_all_the_fields(tmp_path: Path) -> None:
    gap = Gap(
        first_planned_at=utc("2027-01-01 02:06"),
        last_planned_at=utc("2027-01-01 02:10"),
        missed_snapshots=3,
        reason="late",
        error_type=None,
        recorded_at=utc("2027-01-01 02:11:30"),
    )

    RawStorage(tmp_path).record_gap(gap)

    text = (tmp_path / "gaps/date=2027-01-01/gaps.jsonl").read_text("utf-8")
    assert text.endswith("\n")
    assert [json.loads(line) for line in text.splitlines()] == [
        {
            "first_planned_at": "2027-01-01T02:06:00Z",
            "last_planned_at": "2027-01-01T02:10:00Z",
            "missed_snapshots": 3,
            "reason": "late",
            "error_type": None,
            "recorded_at": "2027-01-01T02:11:30Z",
        }
    ]


def test_second_gap_of_the_day_is_added_after_the_first(tmp_path: Path) -> None:
    storage = RawStorage(tmp_path)

    storage.record_gap(make_gap(utc("2027-01-01 02:06")))
    storage.record_gap(make_gap(utc("2027-01-01 02:10")))

    lines = (tmp_path / "gaps/date=2027-01-01/gaps.jsonl").read_text().splitlines()
    assert [json.loads(line)["first_planned_at"] for line in lines] == [
        "2027-01-01T02:06:00Z",
        "2027-01-01T02:10:00Z",
    ]


def test_gap_across_midnight_is_in_the_date_of_its_first_time(tmp_path: Path) -> None:
    gap = make_gap(utc("2026-12-31 23:58"), utc("2027-01-01 00:02"), missed=3)

    RawStorage(tmp_path).record_gap(gap)

    assert files_in(tmp_path) == [tmp_path / "gaps/date=2026-12-31/gaps.jsonl"]


def test_gap_in_sao_paulo_time_is_converted_to_utc(tmp_path: Path) -> None:
    RawStorage(tmp_path).record_gap(
        make_gap(datetime(2026, 12, 31, 23, 6, tzinfo=SAO_PAULO))
    )

    line = json.loads((tmp_path / "gaps/date=2027-01-01/gaps.jsonl").read_text())
    assert line["first_planned_at"] == "2027-01-01T02:06:00Z"
    assert line["last_planned_at"] == "2027-01-01T02:06:00Z"


@pytest.mark.parametrize(
    "field", ["first_planned_at", "last_planned_at", "recorded_at"]
)
def test_gap_time_without_zone_is_refused(field: str, tmp_path: Path) -> None:
    times = dict.fromkeys(
        ["first_planned_at", "last_planned_at", "recorded_at"], utc("2027-01-01 02:06")
    )
    times[field] = times[field].replace(tzinfo=None)

    # The contract does not say if Gap or record_gap refuses it, so both are inside.
    with pytest.raises(ValueError):
        RawStorage(tmp_path).record_gap(
            Gap(**times, missed_snapshots=1, reason="late", error_type=None)
        )

    assert files_in(tmp_path) == []


def test_gap_cannot_be_changed() -> None:
    gap = make_gap(utc("2027-01-01 02:06"))

    with pytest.raises(AttributeError):
        gap.missed_snapshots = 2


# Last planned time


def test_last_planned_time_is_none_without_data(tmp_path: Path) -> None:
    assert RawStorage(tmp_path).last_planned_at() is None
    assert RawStorage(tmp_path / "does_not_exist").last_planned_at() is None


def test_last_planned_time_is_the_latest_snapshot(tmp_path: Path) -> None:
    storage = RawStorage(tmp_path)
    for text in ["2026-12-31 23:58", "2027-01-01 10:00", "2027-01-01 09:58"]:
        storage.save_snapshot(utc(text), BODY)

    # A new object, as after a restart.
    last = RawStorage(tmp_path).last_planned_at()

    assert last == utc("2027-01-01 10:00")
    assert last.utcoffset() == timedelta(0)


def test_last_planned_time_can_be_the_end_of_a_gap(tmp_path: Path) -> None:
    storage = RawStorage(tmp_path)
    storage.save_snapshot(utc("2026-12-31 23:56"), BODY)
    storage.record_gap(
        make_gap(utc("2026-12-31 23:58"), utc("2027-01-02 00:00"), missed=722)
    )

    last = RawStorage(tmp_path).last_planned_at()

    assert last == utc("2027-01-02 00:00")
    assert last.utcoffset() == timedelta(0)


def test_last_planned_time_can_be_a_snapshot_after_a_gap(tmp_path: Path) -> None:
    storage = RawStorage(tmp_path)
    storage.record_gap(make_gap(utc("2027-01-01 02:04")))
    storage.save_snapshot(utc("2027-01-01 02:06"), BODY)

    assert storage.last_planned_at() == utc("2027-01-01 02:06")


def cut_last_line(gap_file: Path, kept: int) -> None:
    """Keep only the first characters of the last line, as a crash would do."""
    *complete, last = gap_file.read_text().splitlines(keepends=True)
    gap_file.write_text("".join(complete) + last[:kept])


@pytest.mark.parametrize("kept", [1, 40, -2])  # -2 removes "}" and the line break.
def test_last_planned_time_ignores_a_cut_gap_line(kept: int, tmp_path: Path) -> None:
    storage = RawStorage(tmp_path)
    storage.record_gap(make_gap(utc("2027-01-01 02:06")))
    storage.record_gap(make_gap(utc("2027-01-01 02:10")))
    cut_last_line(tmp_path / "gaps/date=2027-01-01/gaps.jsonl", kept)

    assert RawStorage(tmp_path).last_planned_at() == utc("2027-01-01 02:06")


def test_last_planned_time_uses_the_day_before_if_the_only_line_is_cut(
    tmp_path: Path,
) -> None:
    storage = RawStorage(tmp_path)
    storage.record_gap(make_gap(utc("2026-12-31 23:58")))
    storage.record_gap(make_gap(utc("2027-01-01 00:00")))
    cut_last_line(tmp_path / "gaps/date=2027-01-01/gaps.jsonl", 40)

    assert RawStorage(tmp_path).last_planned_at() == utc("2026-12-31 23:58")


@pytest.mark.parametrize("kept", [1, 40, -1])  # -1 removes only the line break.
def test_gap_after_a_cut_line_is_on_its_own_line(kept: int, tmp_path: Path) -> None:
    gap_file = tmp_path / "gaps/date=2027-01-01/gaps.jsonl"
    storage = RawStorage(tmp_path)
    storage.record_gap(make_gap(utc("2027-01-01 02:06")))
    cut_last_line(gap_file, kept)

    storage.record_gap(make_gap(utc("2027-01-01 02:10")))

    last_line = json.loads(gap_file.read_text().splitlines()[-1])
    assert last_line["first_planned_at"] == "2027-01-01T02:10:00Z"
    assert RawStorage(tmp_path).last_planned_at() == utc("2027-01-01 02:10")
