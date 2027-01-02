"""Tests of the collection loop, with a fake clock that moves when `wait` is called."""

import gzip
import json
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from pathlib import Path

import pytest

from mobilidade_sp.collector import Collector
from mobilidade_sp.olho_vivo import (
    AuthenticationError,
    PermanentApiError,
    TemporaryApiError,
)
from mobilidade_sp.raw_storage import Gap, RawStorage

SAO_PAULO = timezone(timedelta(hours=-3))
INTERVAL = timedelta(minutes=2)

# Two lines: the first has 2 vehicles and the second has 1.
SNAPSHOT = (
    b'{"hr": "23:04",  "l": [{"c": "8000-10", "vs": [{"p": 1}, {"p": 2}]},'
    b' {"c": "9000-10", "vs": [{"p": 3}]}]}\n'
)

ReadLogs = Callable[[], list[dict[str, object]]]


def at(clock: str) -> datetime:
    """A time of 2027-01-01, in UTC."""
    return datetime.fromisoformat(f"2027-01-01T{clock}+00:00")


@dataclass
class Call:
    """One call of the API: what it gives and how long it takes."""

    result: bytes | Exception = SNAPSHOT
    seconds: float = 1
    clock_after: datetime | None = None  # Someone changed the clock during the call.


class World:
    """The clock, the API and the request to stop.

    Calls that are not in `calls` return SNAPSHOT after 1 second.
    """

    def __init__(
        self,
        start: datetime,
        *,
        stop_at: datetime,
        calls: list[Call] | None = None,
        asleep: tuple[datetime, datetime] | None = None,
        zone: tzinfo = UTC,
    ) -> None:
        self.time = start
        self.stop_at = stop_at
        self.calls = list(calls or [])
        self.asleep = asleep
        self.zone = zone
        self.fetched_at: list[datetime] = []
        self.steps = 0

    def _count_step(self) -> None:
        # pytest.fail is not an Exception, so the loop cannot hide it.
        self.steps += 1
        if self.steps > 5000:
            pytest.fail("the loop does not stop")

    def now(self) -> datetime:
        self._count_step()
        return self.time.astimezone(self.zone)

    def wait(self, seconds: float) -> bool:
        self._count_step()
        end = self.time + timedelta(seconds=max(seconds, 0))
        if self.asleep and self.time < self.asleep[0] <= end:
            end = max(end, self.asleep[1])
        # A request to stop ends the wait at once.
        self.time = max(self.time, min(end, self.stop_at))
        return self.time >= self.stop_at

    def fetch(self) -> bytes:
        self._count_step()
        self.fetched_at.append(self.time)
        call = self.calls.pop(0) if self.calls else Call()
        self.time = call.clock_after or self.time + timedelta(seconds=call.seconds)
        if isinstance(call.result, Exception):
            raise call.result
        return call.result


def collect(root: Path, world: World) -> None:
    Collector(world.fetch, RawStorage(root), now=world.now, wait=world.wait).run()


def saved_times(root: Path) -> list[datetime]:
    names = sorted(path.name for path in (root / "posicoes").rglob("*.json.gz"))
    return [
        datetime.strptime(name, "%Y%m%dT%H%M%SZ.json.gz").replace(tzinfo=UTC)
        for name in names
    ]


def read_gaps(root: Path) -> list[dict[str, object]]:
    """The gap lines, with the times as datetime."""
    gaps = []
    for path in sorted((root / "gaps").rglob("gaps.jsonl")):
        gaps += [with_times(json.loads(line)) for line in path.read_text().splitlines()]
    return gaps


def with_times(fields: dict[str, object]) -> dict[str, object]:
    return {
        name: datetime.fromisoformat(value) if name.endswith("_at") else value
        for name, value in fields.items()
    }


def missed_times(gaps: list[dict[str, object]]) -> list[datetime]:
    times = []
    for gap in gaps:
        count = (gap["last_planned_at"] - gap["first_planned_at"]) // INTERVAL + 1
        assert gap["missed_snapshots"] == count
        times += [gap["first_planned_at"] + i * INTERVAL for i in range(count)]
    return times


def summary(gap: dict[str, object]) -> tuple[object, ...]:
    return (
        gap["reason"],
        gap["first_planned_at"],
        gap["last_planned_at"],
        gap["missed_snapshots"],
        gap["error_type"],
    )


# Planned times


def test_each_planned_time_makes_one_file_with_the_bytes_of_the_api(
    tmp_path: Path,
) -> None:
    other = b'{"hr": "23:06", "l": []}'
    world = World(
        at("02:03:10.123456"), stop_at=at("02:07"), calls=[Call(), Call(other)]
    )

    collect(tmp_path, world)

    folder = tmp_path / "posicoes/date=2027-01-01/hour=02"
    files = {path.name: path.read_bytes() for path in folder.iterdir()}
    assert {name: gzip.decompress(data) for name, data in files.items()} == {
        "20270101T020400Z.json.gz": SNAPSHOT,
        "20270101T020600Z.json.gz": other,
    }
    assert read_gaps(tmp_path) == []


def test_snapshot_starts_at_its_planned_time(tmp_path: Path) -> None:
    world = World(at("02:03:10"), stop_at=at("02:07"))

    collect(tmp_path, world)

    assert world.fetched_at == [at("02:04"), at("02:06")]


def test_start_just_after_a_planned_time_waits_for_the_next(tmp_path: Path) -> None:
    # The tolerance of 10 seconds does not apply to a time before the program.
    world = World(at("02:04:05"), stop_at=at("02:07"))

    collect(tmp_path, world)

    assert saved_times(tmp_path) == [at("02:06")]
    assert read_gaps(tmp_path) == []


def test_start_exactly_on_a_planned_time_uses_the_next(tmp_path: Path) -> None:
    world = World(at("02:04"), stop_at=at("02:07"))

    collect(tmp_path, world)

    assert world.fetched_at == [at("02:06")]
    assert saved_times(tmp_path) == [at("02:06")]


def test_snapshot_does_not_start_early_if_the_clock_goes_back_during_the_wait(
    tmp_path: Path,
) -> None:
    world = World(at("02:03"), stop_at=at("02:05"))
    clock_changes = [at("02:01")]

    def wait(seconds: float) -> bool:
        stopped = world.wait(seconds)
        if clock_changes:
            world.time = clock_changes.pop()
        return stopped

    Collector(world.fetch, RawStorage(tmp_path), now=world.now, wait=wait).run()

    assert world.fetched_at == [at("02:04")]


def test_planned_times_cross_midnight_utc(tmp_path: Path) -> None:
    start = datetime(2026, 12, 31, 23, 57, tzinfo=UTC)

    collect(tmp_path, World(start, stop_at=at("00:01")))

    root = tmp_path / "posicoes"
    assert sorted(str(path.relative_to(root)) for path in root.rglob("*.gz")) == [
        "date=2026-12-31/hour=23/20261231T235800Z.json.gz",
        "date=2027-01-01/hour=00/20270101T000000Z.json.gz",
    ]


def test_clock_in_sao_paulo_time_gives_utc_folders(tmp_path: Path) -> None:
    # It is 23:05 of December 31 in São Paulo.
    world = World(at("02:05"), stop_at=at("02:07"), zone=SAO_PAULO)

    collect(tmp_path, world)

    path = "posicoes/date=2027-01-01/hour=02/20270101T020600Z.json.gz"
    assert (tmp_path / path).is_file()
    assert saved_times(tmp_path) == [at("02:06")]


def test_clock_that_goes_back_does_not_repeat_planned_times(tmp_path: Path) -> None:
    world = World(
        at("02:03"),
        stop_at=at("02:09"),
        calls=[Call(), Call(clock_after=at("01:50"))],
    )

    collect(tmp_path, world)

    assert saved_times(tmp_path) == [at("02:04"), at("02:06"), at("02:08")]
    assert read_gaps(tmp_path) == []


# Late


@pytest.mark.parametrize(
    ("awake_at", "saved", "late"),
    [
        pytest.param(at("02:04:10"), [at("02:04"), at("02:06")], [], id="10_seconds"),
        pytest.param(
            at("02:04:10.001"), [at("02:06")], [at("02:04")], id="more_than_10_seconds"
        ),
    ],
)
def test_snapshot_starts_at_most_10_seconds_late_after_the_machine_sleeps(
    awake_at: datetime, saved: list[datetime], late: list[datetime], tmp_path: Path
) -> None:
    world = World(at("02:03"), stop_at=at("02:07"), asleep=(at("02:03:30"), awake_at))

    collect(tmp_path, world)

    assert saved_times(tmp_path) == saved
    assert missed_times(read_gaps(tmp_path)) == late


@pytest.mark.parametrize(
    ("seconds", "saved", "late"),
    [
        pytest.param(130, [at("02:04"), at("02:06"), at("02:08")], [], id="10_seconds"),
        pytest.param(
            130.001,
            [at("02:04"), at("02:08")],
            [at("02:06")],
            id="more_than_10_seconds",
        ),
    ],
)
def test_snapshot_starts_at_most_10_seconds_late_after_a_slow_call(
    seconds: float, saved: list[datetime], late: list[datetime], tmp_path: Path
) -> None:
    world = World(at("02:03"), stop_at=at("02:09"), calls=[Call(seconds=seconds)])

    collect(tmp_path, world)

    assert saved_times(tmp_path) == saved
    assert missed_times(read_gaps(tmp_path)) == late


def test_call_over_several_planned_times_makes_one_late_gap(tmp_path: Path) -> None:
    # 02:04 takes 7 minutes and ends at 02:11.
    world = World(at("02:03"), stop_at=at("02:13"), calls=[Call(seconds=7 * 60)])

    collect(tmp_path, world)

    assert saved_times(tmp_path) == [at("02:04"), at("02:12")]
    assert world.fetched_at == [at("02:04"), at("02:12")]
    [gap] = read_gaps(tmp_path)
    assert summary(gap) == ("late", at("02:06"), at("02:10"), 3, None)
    assert at("02:11") <= gap["recorded_at"] <= at("02:13")


def test_slow_call_can_end_inside_the_tolerance_of_a_later_time(tmp_path: Path) -> None:
    # 02:04 ends at 02:10:05: too late for 02:06 and 02:08, in time for 02:10.
    world = World(at("02:03"), stop_at=at("02:11"), calls=[Call(seconds=365)])

    collect(tmp_path, world)

    assert saved_times(tmp_path) == [at("02:04"), at("02:10")]
    assert [summary(gap) for gap in read_gaps(tmp_path)] == [
        ("late", at("02:06"), at("02:08"), 2, None)
    ]


def test_slow_call_that_fails_makes_an_error_gap_and_a_late_gap(tmp_path: Path) -> None:
    slow_failure = Call(TemporaryApiError("timeout"), seconds=5 * 60)
    world = World(at("02:03"), stop_at=at("02:11"), calls=[slow_failure])

    collect(tmp_path, world)

    assert saved_times(tmp_path) == [at("02:10")]
    assert [summary(gap) for gap in read_gaps(tmp_path)] == [
        ("api_error", at("02:04"), at("02:04"), 1, "TemporaryApiError"),
        ("late", at("02:06"), at("02:08"), 2, None),
    ]


# Errors


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (TemporaryApiError("status 500"), "api_error"),
        (PermanentApiError("status 403"), "api_error"),
        (AuthenticationError("refused"), "authentication_error"),
    ],
)
def test_client_error_makes_a_gap_and_the_loop_continues(
    error: Exception, reason: str, tmp_path: Path
) -> None:
    world = World(at("02:03"), stop_at=at("02:07"), calls=[Call(error)])

    collect(tmp_path, world)

    [gap] = read_gaps(tmp_path)
    assert summary(gap) == (reason, at("02:04"), at("02:04"), 1, type(error).__name__)
    assert at("02:04") <= gap["recorded_at"] <= at("02:07")
    assert saved_times(tmp_path) == [at("02:06")]


def test_each_failed_snapshot_has_its_own_gap(tmp_path: Path) -> None:
    calls = [Call(TemporaryApiError("status 500")) for _ in range(3)]

    collect(tmp_path, World(at("02:03"), stop_at=at("02:09"), calls=calls))

    assert [summary(gap) for gap in read_gaps(tmp_path)] == [
        ("api_error", at(planned), at(planned), 1, "TemporaryApiError")
        for planned in ["02:04", "02:06", "02:08"]
    ]


@pytest.fixture
def first_save_fails(monkeypatch: pytest.MonkeyPatch) -> Callable[[Exception], None]:
    real_save = RawStorage.save_snapshot

    def prepare(error: Exception) -> None:
        errors = [error]

        def save(self: RawStorage, planned_at: datetime, body: bytes) -> Path:
            if errors:
                raise errors.pop()
            return real_save(self, planned_at, body)

        monkeypatch.setattr(RawStorage, "save_snapshot", save)

    return prepare


@pytest.mark.parametrize(
    "error", [OSError("no space left on device"), PermissionError("read-only folder")]
)
def test_storage_error_makes_a_gap_and_the_loop_continues(
    error: OSError, first_save_fails: Callable[[Exception], None], tmp_path: Path
) -> None:
    first_save_fails(error)

    collect(tmp_path, World(at("02:03"), stop_at=at("02:07")))

    assert [summary(gap) for gap in read_gaps(tmp_path)] == [
        ("storage_error", at("02:04"), at("02:04"), 1, type(error).__name__)
    ]
    assert saved_times(tmp_path) == [at("02:06")]


def test_unknown_error_of_the_call_ends_the_loop(tmp_path: Path) -> None:
    world = World(at("02:03"), stop_at=at("02:07"), calls=[Call(KeyError("a bug"))])

    with pytest.raises(KeyError, match="a bug"):
        collect(tmp_path, world)

    assert len(world.fetched_at) == 1


def test_unknown_error_of_the_storage_ends_the_loop(
    first_save_fails: Callable[[Exception], None], tmp_path: Path
) -> None:
    first_save_fails(TypeError("a bug"))
    world = World(at("02:03"), stop_at=at("02:07"))

    with pytest.raises(TypeError, match="a bug"):
        collect(tmp_path, world)

    assert len(world.fetched_at) == 1


# Refused token


def refused() -> Call:
    return Call(AuthenticationError("the API refused the login"))


def test_third_refused_token_in_a_row_raises_the_error(tmp_path: Path) -> None:
    world = World(
        at("02:03"), stop_at=at("02:20"), calls=[refused(), refused(), refused()]
    )

    with pytest.raises(AuthenticationError, match="the API refused the login"):
        collect(tmp_path, world)

    assert world.fetched_at == [at("02:04"), at("02:06"), at("02:08")]
    assert [summary(gap) for gap in read_gaps(tmp_path)] == [
        ("authentication_error", at(planned), at(planned), 1, "AuthenticationError")
        for planned in ["02:04", "02:06", "02:08"]
    ]


@pytest.mark.parametrize(
    "between",
    [
        pytest.param([Call()], id="snapshot"),
        pytest.param([Call(TemporaryApiError("status 500"))], id="temporary_error"),
        pytest.param([Call(PermanentApiError("status 403"))], id="permanent_error"),
    ],
)
def test_other_result_starts_the_count_of_refused_tokens_again(
    between: list[Call], tmp_path: Path
) -> None:
    calls = [refused(), refused(), *between, refused(), refused(), *between]
    world = World(at("02:03"), stop_at=at("02:17"), calls=calls)

    collect(tmp_path, world)

    # Six calls of the list, and 02:16 works.
    assert len(world.fetched_at) == 7
    assert saved_times(tmp_path)[-1] == at("02:16")


def test_storage_error_starts_the_count_of_refused_tokens_again(
    first_save_fails: Callable[[Exception], None], tmp_path: Path
) -> None:
    first_save_fails(OSError("no space left on device"))
    calls = [refused(), refused(), Call(), refused(), refused()]

    collect(tmp_path, World(at("02:03"), stop_at=at("02:15"), calls=calls))

    assert saved_times(tmp_path) == [at("02:14")]


def test_late_time_starts_the_count_of_refused_tokens_again(tmp_path: Path) -> None:
    # The second refusal ends at 02:09, so 02:08 is late and the refusals are not on
    # planned times in a row.
    slow_refusal = Call(AuthenticationError("refused"), seconds=3 * 60)
    calls = [refused(), slow_refusal, refused(), refused()]

    collect(tmp_path, World(at("02:03"), stop_at=at("02:15"), calls=calls))

    assert saved_times(tmp_path) == [at("02:14")]


# Stop


def test_stop_during_the_wait_makes_no_other_call(tmp_path: Path) -> None:
    world = World(at("02:03"), stop_at=at("02:05"))

    collect(tmp_path, world)

    assert world.fetched_at == [at("02:04")]
    assert world.time == at("02:05")


def test_stop_before_the_first_planned_time_saves_nothing(tmp_path: Path) -> None:
    world = World(at("02:03"), stop_at=at("02:03:30"))

    collect(tmp_path, world)

    assert world.fetched_at == []
    assert saved_times(tmp_path) == []


@pytest.mark.parametrize(
    "seconds",
    [
        pytest.param(60, id="before_the_next_planned_time"),
        # The call ends at 02:06:05, when 02:06 could still start.
        pytest.param(125, id="inside_the_tolerance_of_the_next"),
    ],
)
def test_stop_during_a_call_saves_it_and_makes_no_other(
    seconds: float, tmp_path: Path
) -> None:
    world = World(at("02:03"), stop_at=at("02:04:30"), calls=[Call(seconds=seconds)])

    collect(tmp_path, world)

    assert saved_times(tmp_path) == [at("02:04")]
    assert world.fetched_at == [at("02:04")]


# Restart


def test_time_without_collection_is_one_gap_written_at_the_start(
    tmp_path: Path,
) -> None:
    RawStorage(tmp_path).save_snapshot(at("02:04"), SNAPSHOT)
    world = World(at("02:11"), stop_at=at("02:15"))
    gaps_at_each_call = []

    def fetch() -> bytes:
        gaps_at_each_call.append(len(read_gaps(tmp_path)))
        return world.fetch()

    Collector(fetch, RawStorage(tmp_path), now=world.now, wait=world.wait).run()

    [gap] = read_gaps(tmp_path)
    assert summary(gap) == ("collector_stopped", at("02:06"), at("02:10"), 3, None)
    assert at("02:11") <= gap["recorded_at"] <= at("02:12")
    assert gaps_at_each_call == [1, 1]
    assert saved_times(tmp_path) == [at("02:04"), at("02:12"), at("02:14")]


def test_restart_after_one_missed_time_makes_a_gap_of_one(tmp_path: Path) -> None:
    RawStorage(tmp_path).save_snapshot(at("02:04"), SNAPSHOT)

    collect(tmp_path, World(at("02:07"), stop_at=at("02:09")))

    assert [summary(gap) for gap in read_gaps(tmp_path)] == [
        ("collector_stopped", at("02:06"), at("02:06"), 1, None)
    ]


def test_restart_after_days_makes_one_gap(tmp_path: Path) -> None:
    last = datetime(2026, 12, 29, 23, 58, tzinfo=UTC)
    RawStorage(tmp_path).save_snapshot(last, SNAPSHOT)

    collect(tmp_path, World(at("00:01"), stop_at=at("00:03")))

    # December 30 and 31 have 720 planned times each, and January 1 has 00:00.
    first = datetime(2026, 12, 30, tzinfo=UTC)
    assert [summary(gap) for gap in read_gaps(tmp_path)] == [
        ("collector_stopped", first, at("00:00"), 1441, None)
    ]


def test_restart_continues_after_the_end_of_the_last_gap(tmp_path: Path) -> None:
    RawStorage(tmp_path).record_gap(
        Gap(
            first_planned_at=at("02:04"),
            last_planned_at=at("02:08"),
            missed_snapshots=3,
            reason="late",
            error_type=None,
            recorded_at=at("02:09"),
        )
    )

    collect(tmp_path, World(at("02:13"), stop_at=at("02:15")))

    assert summary(read_gaps(tmp_path)[-1]) == (
        "collector_stopped",
        at("02:10"),
        at("02:12"),
        2,
        None,
    )


def test_restart_before_the_next_planned_time_makes_no_gap(tmp_path: Path) -> None:
    RawStorage(tmp_path).save_snapshot(at("02:04"), SNAPSHOT)

    collect(tmp_path, World(at("02:05"), stop_at=at("02:07")))

    assert read_gaps(tmp_path) == []
    assert saved_times(tmp_path) == [at("02:04"), at("02:06")]


def test_restart_with_the_clock_behind_the_last_snapshot(tmp_path: Path) -> None:
    path = RawStorage(tmp_path).save_snapshot(at("02:10"), b"older body")

    collect(tmp_path, World(at("02:05"), stop_at=at("02:13")))

    # Nothing was missed while the program was stopped, and no data is lost.
    reasons = [gap["reason"] for gap in read_gaps(tmp_path)]
    assert "collector_stopped" not in reasons
    assert gzip.decompress(path.read_bytes()) == b"older body"
    assert saved_times(tmp_path)[-1] == at("02:12")


def test_every_planned_time_is_in_one_snapshot_or_one_gap(tmp_path: Path) -> None:
    failure = Call(TemporaryApiError("status 500"))
    # A failure, a call over two planned times, and a stop during a call of 5 minutes.
    first_run = [Call(), failure, Call(seconds=5 * 60), Call(seconds=5 * 60)]
    collect(tmp_path, World(at("02:03"), stop_at=at("02:16"), calls=first_run))
    # A bug ends the second run, and the third starts soon after.
    with pytest.raises(RuntimeError):
        collect(
            tmp_path,
            World(
                at("02:31"), stop_at=at("02:59"), calls=[Call(), Call(RuntimeError())]
            ),
        )
    collect(tmp_path, World(at("02:37"), stop_at=at("02:41")))

    times = saved_times(tmp_path) + missed_times(read_gaps(tmp_path))
    expected = [at("02:04") + i * INTERVAL for i in range(19)]  # 02:04 to 02:40.
    assert Counter(times) == Counter(expected)


# Logs


def logs_with(logs: list[dict[str, object]], field: str) -> list[dict[str, object]]:
    return [with_times(line) for line in logs if field in line]


def test_each_snapshot_creates_one_info_record(
    read_logs: ReadLogs, tmp_path: Path
) -> None:
    collect(tmp_path, World(at("02:03"), stop_at=at("02:07")))

    records = logs_with(read_logs(), "vehicles")
    assert [record["planned_at"] for record in records] == [at("02:04"), at("02:06")]
    for record in records:
        name = f"{record['planned_at']:%Y%m%dT%H%M%SZ}.json.gz"
        [path] = tmp_path.rglob(name)
        assert record["level"] == "INFO"
        assert record["vehicles"] == 3
        assert record["body_bytes"] == len(SNAPSHOT)
        assert record["file_bytes"] == path.stat().st_size
        assert isinstance(record["duration_seconds"], int | float)
        assert record["duration_seconds"] >= 0


def test_duration_is_the_time_of_the_api_call_without_the_write(
    read_logs: ReadLogs, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(at("02:03"), stop_at=at("02:05:30"), calls=[Call(seconds=47)])
    real_save = RawStorage.save_snapshot

    def slow_save(self: RawStorage, planned_at: datetime, body: bytes) -> Path:
        world.time += timedelta(seconds=20)
        return real_save(self, planned_at, body)

    monkeypatch.setattr(RawStorage, "save_snapshot", slow_save)
    # The code can measure with any of these clocks. All of them follow the fake one.
    monkeypatch.setattr(time, "monotonic", lambda: world.time.timestamp())
    monkeypatch.setattr(time, "perf_counter", lambda: world.time.timestamp())

    collect(tmp_path, world)

    [record] = logs_with(read_logs(), "vehicles")
    assert record["duration_seconds"] == pytest.approx(47, abs=0.01)


def test_empty_list_of_lines_is_a_normal_snapshot_with_0_vehicles(
    read_logs: ReadLogs, tmp_path: Path
) -> None:
    body = b'{"hr": "03:10", "l": []}'

    collect(tmp_path, World(at("02:03"), stop_at=at("02:05"), calls=[Call(body)]))

    [path] = tmp_path.rglob("*.json.gz")
    assert gzip.decompress(path.read_bytes()) == body
    assert read_gaps(tmp_path) == []
    [record] = logs_with(read_logs(), "vehicles")
    assert (record["level"], record["vehicles"]) == ("INFO", 0)


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"<html>", id="not_json"),
        pytest.param(b"\xff", id="not_utf8"),
        pytest.param(b"[" * 200_000, id="too_many_levels"),
        pytest.param(b"[]", id="list_instead_of_object"),
        pytest.param(b'{"hr": "14:05"}', id="without_l"),
        pytest.param(b'{"l": null}', id="l_is_null"),
        pytest.param(b'{"l": {}}', id="l_is_an_object"),
        pytest.param(b'{"l": [1]}', id="line_is_a_number"),
        pytest.param(b'{"l": [{"c": "8000-10"}]}', id="line_without_vs"),
        pytest.param(b'{"l": [{"vs": null}]}', id="vs_is_null"),
        pytest.param(b'{"l": [{"vs": "abc"}]}', id="vs_is_text"),
    ],
)
def test_unexpected_body_is_saved_and_its_vehicles_are_null(
    body: bytes, read_logs: ReadLogs, tmp_path: Path
) -> None:
    collect(tmp_path, World(at("02:03"), stop_at=at("02:05"), calls=[Call(body)]))

    [path] = tmp_path.rglob("*.json.gz")
    assert gzip.decompress(path.read_bytes()) == body
    [record] = logs_with(read_logs(), "vehicles")
    assert (record["level"], record["vehicles"]) == ("INFO", None)


def test_each_gap_creates_one_record_with_its_fields(
    read_logs: ReadLogs,
    first_save_fails: Callable[[Exception], None],
    tmp_path: Path,
) -> None:
    RawStorage(tmp_path).record_gap(
        Gap(
            first_planned_at=at("01:58"),
            last_planned_at=at("01:58"),
            missed_snapshots=1,
            reason="late",
            error_type=None,
            recorded_at=at("01:59"),
        )
    )
    first_save_fails(OSError("no space left on device"))
    calls = [
        Call(TemporaryApiError("status 500")),  # 02:04
        refused(),  # 02:06
        Call(),  # 02:08, not saved
        Call(seconds=3 * 60),  # 02:10, and 02:12 is late
    ]

    collect(tmp_path, World(at("02:03"), stop_at=at("02:15"), calls=calls))

    records = logs_with(read_logs(), "first_planned_at")
    assert [(record["reason"], record["level"]) for record in records] == [
        ("collector_stopped", "WARNING"),
        ("api_error", "ERROR"),
        ("authentication_error", "ERROR"),
        ("storage_error", "ERROR"),
        ("late", "WARNING"),
    ]
    # The first line of the file was written by the test, not by the loop.
    written = read_gaps(tmp_path)[1:]
    assert [{name: record[name] for name in written[0]} for record in records] == (
        written
    )


@pytest.mark.parametrize(
    ("calls", "expected"),
    [
        pytest.param(
            [Call(TemporaryApiError("status 500"))],
            ("api_error", at("02:04"), at("02:04"), 1, "TemporaryApiError"),
            id="api_error",
        ),
        pytest.param(
            [Call(seconds=3 * 60)],
            ("late", at("02:06"), at("02:06"), 1, None),
            id="late",
        ),
    ],
)
def test_gap_that_cannot_be_written_is_an_error_record_and_the_loop_continues(
    calls: list[Call],
    expected: tuple[object, ...],
    read_logs: ReadLogs,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def refuse(self: RawStorage, gap: Gap) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(RawStorage, "record_gap", refuse)

    collect(tmp_path, World(at("02:03"), stop_at=at("02:09"), calls=calls))

    errors = [
        record
        for record in logs_with(read_logs(), "first_planned_at")
        if record["level"] == "ERROR"
    ]
    assert expected in [summary(record) for record in errors]
    assert all("recorded_at" in record for record in errors)
    assert saved_times(tmp_path)[-1] == at("02:08")
