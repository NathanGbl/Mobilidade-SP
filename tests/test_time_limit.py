"""Tests of the limit of 30 seconds for each attempt of a call to the API.

The clock is fake, and the body of each answer moves it. This needs the client to
measure with `time.monotonic`, called with the name of the module.
"""

import gzip
import logging
import time
import traceback
from collections.abc import Iterator

import httpx
import pytest

from mobilidade_sp.olho_vivo import OlhoVivoClient, TemporaryApiError
from mobilidade_sp.settings import Settings

FAKE_TOKEN = "fake-token-for-tests"
# JSON and the login accept spaces at the end. They make the bodies long enough to have
# at least one byte in each piece.
SPACES = b" " * 200
SNAPSHOT = b'{"hr": "14:05", "l": []}' + SPACES

# Seconds until the body starts, and seconds that the body takes.
Duration = tuple[int, int]
FAST = (0, 0)
TOO_SLOW = (0, 100)


class SlowApi:
    """Each call takes the next duration of its list. The last one repeats.

    No body is endless, so a client without the limit fails the test and does not hang.
    """

    def __init__(
        self,
        *,
        logins: list[Duration] | None = None,
        positions: list[Duration] | None = None,
        gzip_positions: bool = False,
    ) -> None:
        self.durations = {"login": logins or [FAST], "positions": positions or [FAST]}
        self.gzip_positions = gzip_positions
        self.clock = 1000.0
        self.events: list[str | float] = []
        self.attempt_seconds: list[float] = []
        self.bodies: list[SlowBody] = []
        self.started = 0.0

    def handle(self, request: httpx.Request) -> httpx.Response:
        call = "login" if request.method == "POST" else "positions"
        self.events.append(call)
        if len(self.events) > 50:
            pytest.fail("the client does not stop calling the API")
        durations = self.durations[call]
        before_body, in_body = durations.pop(0) if len(durations) > 1 else durations[0]
        self.started = self.clock
        self.clock += before_body

        content = b"true" + SPACES if call == "login" else SNAPSHOT
        headers = {}
        if call == "positions" and self.gzip_positions:
            headers["Content-Encoding"] = "gzip"
            # Level 0 does not make the body smaller, so each piece still has content.
            content = gzip.compress(content, compresslevel=0)
        self.bodies.append(SlowBody(self, content, in_body))
        return httpx.Response(200, stream=self.bodies[-1], headers=headers)

    def sleep(self, seconds: float) -> None:
        self.events.append(seconds)
        self.clock += seconds


class SlowBody(httpx.SyncByteStream):
    """Sends one byte per second. The last piece has the rest of the content."""

    def __init__(self, api: SlowApi, content: bytes, seconds: int) -> None:
        self.api = api
        self.content = content
        self.seconds = seconds
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        for second in range(1, self.seconds):
            self.api.clock += 1
            yield self.content[second - 1 : second]
        if self.seconds:
            self.api.clock += 1
        yield self.content[max(self.seconds - 1, 0) :]

    def close(self) -> None:
        self.closed = True
        self.api.attempt_seconds.append(self.api.clock - self.api.started)


def open_client(api: SlowApi, monkeypatch: pytest.MonkeyPatch) -> OlhoVivoClient:
    monkeypatch.setattr(time, "monotonic", lambda: api.clock)
    return OlhoVivoClient(
        Settings(token=FAKE_TOKEN, base_url="https://api.example.test"),
        transport=httpx.MockTransport(api.handle),
        sleep=api.sleep,
    )


FOUR_LOGINS = ["login", 1, "login", 2, "login", 4, "login"]
FOUR_POSITIONS = ["positions", 1, "positions", 2, "positions", 4, "positions"]


@pytest.mark.parametrize(
    ("api", "events"),
    [
        pytest.param(SlowApi(logins=[TOO_SLOW]), FOUR_LOGINS, id="login"),
        pytest.param(
            SlowApi(positions=[TOO_SLOW]), ["login", *FOUR_POSITIONS], id="positions"
        ),
        pytest.param(
            SlowApi(positions=[TOO_SLOW], gzip_positions=True),
            ["login", *FOUR_POSITIONS],
            id="gzip_positions",
        ),
    ],
)
def test_slow_body_is_ended_and_retried_up_to_four_attempts(
    api: SlowApi, events: list[str | float], monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        open_client(api, monkeypatch) as client,
        pytest.raises(TemporaryApiError, match="(?i)time limit"),
    ):
        client.fetch_positions()

    assert api.events == events
    # One piece arrives per second, so each attempt ends at the first one after 30 s.
    assert api.attempt_seconds[-4:] == [31, 31, 31, 31]
    # An open answer would keep its connection, and the collector runs for days.
    assert all(body.closed for body in api.bodies)


@pytest.mark.parametrize("call", ["login", "positions"])
@pytest.mark.parametrize(
    "duration",
    [
        pytest.param((0, 31), id="slow_body"),
        pytest.param((20, 11), id="slow_start_and_body"),
        pytest.param((31, 0), id="slow_start"),
    ],
)
def test_attempt_over_30_seconds_in_total_is_retried(
    call: str, duration: Duration, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second attempt takes 25 seconds: each attempt has its own limit.
    durations = [duration, (0, 25)]
    api = SlowApi(**{"logins" if call == "login" else "positions": durations})

    with open_client(api, monkeypatch) as client:
        assert client.fetch_positions() == SNAPSHOT

    expected = {
        "login": ["login", 1, "login", "positions"],
        "positions": ["login", "positions", 1, "positions"],
    }
    assert api.events == expected[call]


@pytest.mark.parametrize("gzip_positions", [False, True], ids=["plain", "gzip"])
@pytest.mark.parametrize("duration", [(0, 30), (20, 10), (30, 0)])
def test_attempt_of_exactly_30_seconds_is_accepted(
    duration: Duration, gzip_positions: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = SlowApi(
        logins=[duration], positions=[duration], gzip_positions=gzip_positions
    )

    with open_client(api, monkeypatch) as client:
        assert client.fetch_positions() == SNAPSHOT

    assert api.events == ["login", "positions"]


@pytest.mark.parametrize("call", ["login", "positions"])
def test_reason_says_time_limit_and_does_not_show_the_token(
    call: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api = SlowApi(**{"logins" if call == "login" else "positions": [TOO_SLOW]})

    with (
        open_client(api, monkeypatch) as client,
        pytest.raises(TemporaryApiError) as caught,
    ):
        client.fetch_positions()

    reasons = [r.reason for r in caplog.records if r.levelname == "WARNING"]
    assert len(reasons) == 3
    assert all("time limit" in reason.lower() for reason in reasons)
    assert FAKE_TOKEN not in str([vars(record) for record in caplog.records])
    assert FAKE_TOKEN not in caplog.text
    # format_exception also writes the errors that caused this one.
    assert FAKE_TOKEN not in "".join(traceback.format_exception(caught.value))
