import gzip
import inspect
import logging
import time
import traceback
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.parse import unquote

import httpcore
import httpx
import pytest

from mobilidade_sp import olho_vivo
from mobilidade_sp.olho_vivo import (
    AuthenticationError,
    OlhoVivoClient,
    OlhoVivoError,
    PermanentApiError,
    TemporaryApiError,
)
from mobilidade_sp.settings import Settings, load_settings

FAKE_TOKEN = "fake-token-for-tests"
BASE_URL = "https://api.example.test"

# Strange spacing, an accent and a final newline: parsing this JSON and writing it
# again would change the bytes.
SNAPSHOT = (
    '{"hr": "14:05",  "l":[{"c":"8000-10","lt0":"PRAÇA",'
    '"vs":[{"p":11111,"py":-23.550,"px":-46.630}]}] }\n'
).encode()

REAL_SLEEP = time.sleep  # Saved here because conftest.py replaces it during each test.

# What the API does with one call: an int is a status, bytes are a body with status 200,
# and an exception class is a failure before any response.
Reply = int | bytes | type[httpx.TransportError]

TEMPORARY_FAILURES = [
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.ConnectError,
    httpx.ReadError,
    httpx.RemoteProtocolError,  # The server closed the connection without answering.
    429,
    500,
    502,
    503,
    504,
    599,
]

INVALID_BODIES = [
    pytest.param(b"", id="empty"),
    pytest.param(b"<html>Service unavailable</html>", id="html"),
    pytest.param(SNAPSHOT[:40], id="cut_in_the_middle"),
    pytest.param(b'{"hr": "\xff", "l": []}', id="not_utf8"),
    pytest.param(b"[" * 200_000, id="too_many_levels"),
    pytest.param(b"null", id="null"),
    pytest.param(b"[]", id="list_instead_of_object"),
    pytest.param(b'{"hr": "14:05"}', id="without_l"),
    pytest.param(b'{"hr": "14:05", "l": null}', id="l_is_null"),
    pytest.param(b'{"hr": "14:05", "l": {}}', id="l_is_an_object"),
    pytest.param(b'{"hr": "14:05", "l": "abc"}', id="l_is_text"),
]


class FakeApi:
    """Answers each call with the next reply of its list. The last one repeats.

    `events` holds the calls and the waits in the order they happened.
    """

    def __init__(
        self, *, logins: list[Reply] | None = None, positions: list[Reply] | None = None
    ) -> None:
        self.replies = {
            "login": logins or [b"true"],
            "positions": positions or [SNAPSHOT],
        }
        self.events: list[str | float] = []
        self.requests: list[httpx.Request] = []
        self.sessions_created = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        call = {
            ("POST", "/v2.1/Login/Autenticar"): "login",
            ("GET", "/v2.1/Posicao"): "positions",
        }.get((request.method, request.url.path))
        if call is None:
            pytest.fail(f"the API has no {request.method} {request.url.path}")
        self.events.append(call)
        self.requests.append(request)
        if len(self.requests) > 50:
            pytest.fail("the client does not stop calling the API")

        replies = self.replies[call]
        reply = replies.pop(0) if len(replies) > 1 else replies[0]

        if isinstance(reply, int):
            # Some servers repeat the address in the error page, and the login address
            # has the token.
            return httpx.Response(
                reply,
                text=f"Error at {request.url}",
                headers={"Location": str(request.url)},
            )
        if isinstance(reply, bytes):
            headers = {}
            if call == "login" and reply == b"true":
                self.sessions_created += 1
                headers["Set-Cookie"] = (
                    f"session=number-{self.sessions_created}; path=/; HttpOnly"
                )
            return httpx.Response(200, content=reply, headers=headers)
        raise reply(f"failed at {request.url}", request=request)

    def cookies_sent_to_positions(self) -> list[str | None]:
        return [r.headers.get("cookie") for r in self.requests if r.method == "GET"]


def open_client(api: FakeApi, token: str = FAKE_TOKEN) -> OlhoVivoClient:
    return OlhoVivoClient(
        Settings(token=token, base_url=BASE_URL),
        transport=httpx.MockTransport(api.handle),
        sleep=api.events.append,
    )


# Addresses


# The version is literal text here, so changing the constant makes these tests fail.
@pytest.mark.parametrize(
    ("base_url", "server"),
    [
        ("https://api.example.test", "https://api.example.test"),
        ("https://api.example.test/", "https://api.example.test"),
        ("https://api.example.test:8443", "https://api.example.test:8443"),
        ("https://api.example.test:8443/", "https://api.example.test:8443"),
    ],
)
def test_calls_go_to_version_2_1_of_the_api(base_url: str, server: str) -> None:
    calls = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url}")
        body = b"true" if request.method == "POST" else SNAPSHOT
        return httpx.Response(200, content=body)

    settings = load_settings(
        {"OLHO_VIVO_ACCESS_TOKEN": FAKE_TOKEN, "OLHO_VIVO_BASE_URL": base_url}
    )
    with OlhoVivoClient(settings, transport=httpx.MockTransport(answer)) as client:
        client.fetch_positions()

    assert calls == [
        f"POST {server}/v2.1/Login/Autenticar?token=fake-token-for-tests",
        f"GET {server}/v2.1/Posicao",
    ]


def test_api_version_is_a_constant_of_the_module() -> None:
    assert olho_vivo.API_VERSION == "v2.1"


# Login and session


def test_positions_are_returned_byte_for_byte_after_login() -> None:
    api = FakeApi()

    with open_client(api) as client:
        body = client.fetch_positions()

    assert body == SNAPSHOT
    assert api.events == ["login", "positions"]


def test_session_cookie_from_login_is_sent_to_positions() -> None:
    api = FakeApi()

    with open_client(api) as client:
        client.fetch_positions()

    assert api.cookies_sent_to_positions() == ["session=number-1"]


@pytest.mark.parametrize("token", [FAKE_TOKEN, "fake+token/with=special&signs"])
def test_login_sends_the_exact_token_in_the_url(token: str) -> None:
    api = FakeApi()

    with open_client(api, token) as client:
        client.authenticate()

    assert api.events == ["login"]
    assert list(api.requests[0].url.params.multi_items()) == [("token", token)]


def test_session_is_reused_by_the_next_calls() -> None:
    api = FakeApi()

    with open_client(api) as client:
        client.authenticate()
        client.fetch_positions()
        client.fetch_positions()

    assert api.events == ["login", "positions", "positions"]


@pytest.mark.parametrize(
    "body",
    [
        b"false",
        b"false\n",
        b"",
        b"\n",
        b"null",
        b"1",
        b'"true"',
        b"true false",
        b'{"ok": true}',
        b"<html>true</html>",
    ],
)
def test_login_with_status_200_and_body_other_than_true_is_refused(body: bytes) -> None:
    api = FakeApi(logins=[body])

    with open_client(api) as client, pytest.raises(AuthenticationError):
        client.authenticate()

    assert api.events == ["login"]


@pytest.mark.parametrize("body", [b"true\n", b"\r\ntrue\r\n", b"  true  "])
def test_spaces_and_line_breaks_around_true_are_ignored(body: bytes) -> None:
    api = FakeApi(logins=[body])

    with open_client(api) as client:
        assert client.fetch_positions() == SNAPSHOT

    assert api.events == ["login", "positions"]


def test_login_with_status_401_is_refused_after_one_attempt() -> None:
    api = FakeApi(logins=[401])

    with open_client(api) as client, pytest.raises(AuthenticationError):
        client.authenticate()

    assert api.events == ["login"]


def test_positions_are_not_requested_when_login_is_refused() -> None:
    api = FakeApi(logins=[b"false"])

    with open_client(api) as client, pytest.raises(AuthenticationError):
        client.fetch_positions()

    assert api.events == ["login"]


@pytest.mark.parametrize("refusal", [b"false", 401])
def test_next_fetch_logs_in_again_after_a_refused_login(refusal: Reply) -> None:
    api = FakeApi(logins=[refusal, b"true"])

    with open_client(api) as client:
        with pytest.raises(AuthenticationError):
            client.fetch_positions()
        api.events.clear()
        body = client.fetch_positions()

    assert body == SNAPSHOT
    assert api.events == ["login", "positions"]


# Expired session


@pytest.mark.parametrize("refusal", [b"false", 401])
def test_next_fetch_starts_with_a_login_if_the_session_was_not_renewed(
    refusal: Reply,
) -> None:
    api = FakeApi(
        logins=[b"true", refusal, b"true"], positions=[SNAPSHOT, 401, SNAPSHOT]
    )

    with open_client(api) as client:
        client.fetch_positions()
        with pytest.raises(AuthenticationError):
            client.fetch_positions()
        api.events.clear()
        body = client.fetch_positions()

    assert body == SNAPSHOT
    assert api.events == ["login", "positions"]


def test_expired_session_leads_to_one_new_login_and_one_repeated_call() -> None:
    api = FakeApi(positions=[SNAPSHOT, 401, SNAPSHOT])

    with open_client(api) as client:
        client.fetch_positions()
        api.events.clear()
        body = client.fetch_positions()

    assert body == SNAPSHOT
    assert api.events == ["positions", "login", "positions"]
    assert api.cookies_sent_to_positions()[-1] == "session=number-2"


def test_second_401_after_a_new_login_raises_authentication_error() -> None:
    api = FakeApi(positions=[401])

    with open_client(api) as client, pytest.raises(AuthenticationError):
        client.fetch_positions()

    assert api.events == ["login", "positions", "login", "positions"]


def test_each_fetch_can_renew_the_session_once() -> None:
    api = FakeApi(positions=[401, SNAPSHOT, 401, SNAPSHOT])

    with open_client(api) as client:
        assert client.fetch_positions() == SNAPSHOT
        assert client.fetch_positions() == SNAPSHOT

    assert api.events == ["login", "positions", "login", "positions"] + [
        "positions",
        "login",
        "positions",
    ]


def test_refused_login_after_an_expired_session_raises_authentication_error() -> None:
    api = FakeApi(logins=[b"true", b"false"], positions=[401])

    with open_client(api) as client, pytest.raises(AuthenticationError):
        client.fetch_positions()

    assert api.events == ["login", "positions", "login"]


def test_temporary_failure_in_the_new_login_is_retried() -> None:
    api = FakeApi(logins=[b"true", 503, b"true"], positions=[401, SNAPSHOT])

    with open_client(api) as client:
        assert client.fetch_positions() == SNAPSHOT

    assert api.events == ["login", "positions", "login", 1, "login", "positions"]


# Temporary failures


@pytest.mark.parametrize("failure", TEMPORARY_FAILURES)
def test_login_gives_up_after_four_attempts(failure: Reply) -> None:
    api = FakeApi(logins=[failure])

    with open_client(api) as client, pytest.raises(TemporaryApiError):
        client.authenticate()

    assert api.events == ["login", 1, "login", 2, "login", 4, "login"]


@pytest.mark.parametrize("failure", [*TEMPORARY_FAILURES, *INVALID_BODIES])
def test_positions_give_up_after_four_attempts(failure: Reply) -> None:
    api = FakeApi(positions=[failure])

    with open_client(api) as client, pytest.raises(TemporaryApiError):
        client.fetch_positions()

    assert api.events == [
        "login",
        "positions",
        1,
        "positions",
        2,
        "positions",
        4,
        "positions",
    ]


@pytest.mark.parametrize(
    ("failures", "waits"),
    [
        ([500], [1]),
        ([500, httpx.ReadTimeout], [1, 2]),
        ([500, httpx.ReadTimeout, b"not json"], [1, 2, 4]),
    ],
    ids=["second_attempt", "third_attempt", "fourth_attempt"],
)
def test_positions_are_returned_when_the_api_recovers(
    failures: list[Reply], waits: list[float]
) -> None:
    api = FakeApi(positions=[*failures, SNAPSHOT])

    with open_client(api) as client:
        assert client.fetch_positions() == SNAPSHOT

    assert [event for event in api.events if not isinstance(event, str)] == waits
    assert api.events.count("positions") == len(failures) + 1


def test_login_and_positions_have_separate_attempts() -> None:
    api = FakeApi(logins=[500, 500, 500, b"true"], positions=[500, 500, 500, SNAPSHOT])

    with open_client(api) as client:
        assert client.fetch_positions() == SNAPSHOT

    assert api.events == ["login", 1, "login", 2, "login", 4, "login"] + [
        "positions",
        1,
        "positions",
        2,
        "positions",
        4,
        "positions",
    ]


def test_connection_lost_in_the_middle_of_the_body_is_retried() -> None:
    class BrokenBody(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            yield SNAPSHOT[:40]
            raise httpx.ReadError("connection lost")

    api = FakeApi()

    def handle(request: httpx.Request) -> httpx.Response:
        response = api.handle(request)
        if api.events.count("positions") == 1 and request.method == "GET":
            return httpx.Response(200, stream=BrokenBody())
        return response

    settings = Settings(token=FAKE_TOKEN, base_url=BASE_URL)
    transport = httpx.MockTransport(handle)
    with OlhoVivoClient(
        settings, transport=transport, sleep=api.events.append
    ) as client:
        assert client.fetch_positions() == SNAPSHOT

    assert api.events == ["login", "positions", 1, "positions"]


def open_client_with_gzip_positions(api: FakeApi, sent: bytes) -> OlhoVivoClient:
    """The API answers every positions call with `sent` and says that it is gzip."""

    def handle(request: httpx.Request) -> httpx.Response:
        response = api.handle(request)
        if request.method == "GET":
            headers = {"Content-Encoding": "gzip"}
            return httpx.Response(200, stream=httpx.ByteStream(sent), headers=headers)
        return response

    settings = Settings(token=FAKE_TOKEN, base_url=BASE_URL)
    transport = httpx.MockTransport(handle)
    return OlhoVivoClient(settings, transport=transport, sleep=api.events.append)


def test_compressed_positions_are_returned_decompressed() -> None:
    api = FakeApi()

    with open_client_with_gzip_positions(api, gzip.compress(SNAPSHOT)) as client:
        assert client.fetch_positions() == SNAPSHOT

    assert api.events == ["login", "positions"]


@pytest.mark.parametrize(
    "sent",
    [
        b"this is not gzip",
        gzip.compress(SNAPSHOT)[:60],
        # The last 8 bytes of gzip are a checksum and the size of the content.
        gzip.compress(SNAPSHOT)[:-8] + b"\x00" * 8,
    ],
    ids=["not_gzip", "cut_in_the_middle", "wrong_checksum"],
)
def test_damaged_compressed_positions_are_retried(sent: bytes) -> None:
    api = FakeApi()

    with (
        open_client_with_gzip_positions(api, sent) as client,
        pytest.raises(TemporaryApiError),
    ):
        client.fetch_positions()

    positions_calls = ["positions", 1, "positions", 2, "positions", 4, "positions"]
    assert api.events == ["login", *positions_calls]


def test_empty_list_of_lines_is_valid() -> None:
    body = b'{"hr": "03:10", "l": []}'
    api = FakeApi(positions=[body])

    with open_client(api) as client:
        assert client.fetch_positions() == body

    assert api.events == ["login", "positions"]


def test_each_attempt_has_a_timeout_of_ten_seconds() -> None:
    api = FakeApi(logins=[500, b"true"], positions=[500, SNAPSHOT])

    with open_client(api) as client:
        client.fetch_positions()

    # httpx gives each transport the limits of the request in this extension.
    limits = [request.extensions["timeout"] for request in api.requests]
    assert [(limit["connect"], limit["read"]) for limit in limits] == [(10, 10)] * 4


def test_waits_are_real_when_no_sleep_is_given() -> None:
    assert inspect.signature(OlhoVivoClient).parameters["sleep"].default is REAL_SLEEP


# Permanent failures


@pytest.mark.parametrize("status", [204, 302, 400, 403, 404, 499])
def test_permanent_failure_in_positions_is_not_retried(status: int) -> None:
    api = FakeApi(positions=[status])

    with open_client(api) as client, pytest.raises(PermanentApiError):
        client.fetch_positions()

    assert api.events == ["login", "positions"]


@pytest.mark.parametrize("status", [204, 302, 400, 403, 404, 499])
def test_permanent_failure_in_login_is_not_retried(status: int) -> None:
    api = FakeApi(logins=[status])

    with open_client(api) as client, pytest.raises(PermanentApiError):
        client.authenticate()

    assert api.events == ["login"]


@pytest.mark.parametrize(
    "error", [AuthenticationError, TemporaryApiError, PermanentApiError]
)
def test_every_error_can_be_caught_as_olho_vivo_error(error: type[Exception]) -> None:
    assert issubclass(error, OlhoVivoError)


# Closing


@pytest.mark.parametrize("block_fails", [False, True])
def test_connections_are_closed_at_the_end_of_the_block(block_fails: bool) -> None:
    class RecordingTransport(httpx.MockTransport):
        closed = False

        def close(self) -> None:
            self.closed = True

    transport = RecordingTransport(FakeApi().handle)
    settings = Settings(token=FAKE_TOKEN, base_url=BASE_URL)

    try:
        with OlhoVivoClient(settings, transport=transport) as client:
            client.fetch_positions()
            assert not transport.closed
            if block_fails:
                raise KeyError("error in the code that uses the client")
    except KeyError:
        assert block_fails

    assert transport.closed


# Retry logs


@pytest.mark.parametrize("call", ["login", "positions"])
def test_each_retry_creates_one_warning(
    call: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api = FakeApi(logins=[500]) if call == "login" else FakeApi(positions=[500])

    with open_client(api) as client, pytest.raises(TemporaryApiError):
        client.fetch_positions()

    # The fourth failure is not followed by a retry, so it is not in this list.
    retries = [record for record in caplog.records if hasattr(record, "attempt")]
    assert [(r.levelname, r.attempt, r.wait_seconds) for r in retries] == [
        ("WARNING", 1, 1),
        ("WARNING", 2, 2),
        ("WARNING", 3, 4),
    ]
    assert all(record.reason for record in retries)


def test_success_at_the_first_attempt_creates_no_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    with open_client(FakeApi()) as client:
        client.fetch_positions()

    assert [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ] == []


# The token never leaks


# In a URL these signs become %2B, %2F and %3D, so both forms of the token are tested.
SIGNS_TOKEN = "fake+token/for=tests"


def shows_token(text: str) -> bool:
    """Look for the token as it is and in the form it takes inside a URL."""
    return SIGNS_TOKEN in text or SIGNS_TOKEN in unquote(text)


class AllLogs(logging.Handler):
    """Keeps all that a record carries: message, arguments, extras and traceback."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.texts: list[str] = []
        self.states: dict[logging.Logger, tuple[int, bool]] = {}

    def emit(self, record: logging.LogRecord) -> None:
        fields = [f"{name}={value!s} {value!r}" for name, value in vars(record).items()]
        self.texts.append("\n".join([logging.Formatter().format(record), *fields]))

    def listen_to_every_logger(self) -> None:
        names = ["httpx", "httpcore.connection", "httpcore.http11", "httpcore.proxy"]
        known = [
            logging.getLogger(name)
            for name in [*names, *logging.root.manager.loggerDict]
        ]
        for logger in [logging.root, *known]:
            if logger not in self.states:
                self.states[logger] = (logger.level, logger.disabled)
                logger.addHandler(self)
            logger.setLevel(logging.DEBUG)

    def stop(self) -> None:
        # A logger that one test leaves disabled must not hide a leak from the next.
        for logger, (level, disabled) in self.states.items():
            logger.removeHandler(self)
            logger.setLevel(level)
            logger.disabled = disabled


@pytest.fixture
def all_logs() -> Iterator[AllLogs]:
    logs = AllLogs()
    logs.listen_to_every_logger()
    yield logs
    logs.stop()


FAILURES = [
    pytest.param({"logins": [b"false"]}, AuthenticationError, id="login_false"),
    pytest.param({"logins": [401]}, AuthenticationError, id="login_401"),
    pytest.param({"logins": [302]}, PermanentApiError, id="login_302"),
    pytest.param({"logins": [404]}, PermanentApiError, id="login_404"),
    pytest.param({"logins": [429]}, TemporaryApiError, id="login_429"),
    pytest.param({"logins": [500]}, TemporaryApiError, id="login_500"),
    pytest.param(
        {"logins": [httpx.ReadTimeout]}, TemporaryApiError, id="login_timeout"
    ),
    pytest.param(
        {"logins": [httpx.ConnectError]}, TemporaryApiError, id="login_connection"
    ),
    pytest.param({"positions": [401]}, AuthenticationError, id="positions_401"),
    pytest.param({"positions": [403]}, PermanentApiError, id="positions_403"),
    pytest.param({"positions": [500]}, TemporaryApiError, id="positions_500"),
    pytest.param(
        {"positions": [httpx.ReadTimeout]}, TemporaryApiError, id="positions_timeout"
    ),
    pytest.param(
        {"positions": [httpx.ConnectError]},
        TemporaryApiError,
        id="positions_connection",
    ),
    pytest.param(
        {"positions": [b"not json"]}, TemporaryApiError, id="positions_invalid_body"
    ),
    pytest.param(
        {"logins": [b"true", httpx.ConnectError], "positions": [401]},
        TemporaryApiError,
        id="new_login_connection",
    ),
]


@pytest.mark.parametrize(("replies", "error"), FAILURES)
def test_error_and_full_traceback_do_not_show_the_token(
    replies: dict[str, list[Reply]], error: type[OlhoVivoError]
) -> None:
    with (
        open_client(FakeApi(**replies), SIGNS_TOKEN) as client,
        pytest.raises(error) as caught,
    ):
        client.fetch_positions()

    assert not shows_token(str(caught.value))
    assert not shows_token(repr(caught.value))
    # format_exception also writes the errors that caused this one.
    assert not shows_token("".join(traceback.format_exception(caught.value)))


@pytest.mark.parametrize(("replies", "error"), FAILURES)
def test_logs_of_a_failure_do_not_show_the_token(
    replies: dict[str, list[Reply]], error: type[OlhoVivoError], all_logs: AllLogs
) -> None:
    with open_client(FakeApi(**replies), SIGNS_TOKEN) as client:
        # Again after creating the client, in case it made a library quieter.
        all_logs.listen_to_every_logger()
        with pytest.raises(error):
            client.fetch_positions()

    assert [text for text in all_logs.texts if shows_token(text)] == []


def test_logs_of_a_success_do_not_show_the_token(all_logs: AllLogs) -> None:
    with open_client(FakeApi(), SIGNS_TOKEN) as client:
        all_logs.listen_to_every_logger()
        client.fetch_positions()

    assert [text for text in all_logs.texts if shows_token(text)] == []


@pytest.mark.parametrize(
    ("status_line", "error"),
    [("200 OK", AuthenticationError), ("302 Found", PermanentApiError)],
    ids=["refused", "redirected"],
)
def test_connection_library_logs_do_not_show_the_token(
    status_line: str, error: type[OlhoVivoError], all_logs: AllLogs
) -> None:
    """httpcore is the library below httpx, and MockTransport does not use it.

    It logs the response headers, and a redirect repeats the login address there.
    """

    class HttpcoreTransport(httpx.BaseTransport):
        def __init__(self) -> None:
            answer = (
                f"HTTP/1.1 {status_line}\r\n"
                f"Location: https://other.example.test/?token={SIGNS_TOKEN}\r\n"
                "Content-Length: 5\r\n\r\nfalse"
            )
            self.pool = httpcore.ConnectionPool(
                network_backend=httpcore.MockBackend([answer.encode()])
            )

        def handle_request(self, request: httpx.Request) -> httpx.Response:
            response = self.pool.request(
                request.method,
                str(request.url),
                headers=request.headers.raw,
                extensions=request.extensions,
            )
            return httpx.Response(response.status, content=response.content)

    settings = Settings(token=SIGNS_TOKEN, base_url=BASE_URL)
    with OlhoVivoClient(settings, transport=HttpcoreTransport()) as client:
        all_logs.listen_to_every_logger()
        with pytest.raises(error):
            client.authenticate()

    assert [text for text in all_logs.texts if shows_token(text)] == []


def log_in_with_two_clients_at_the_same_time(first_to_finish: str) -> None:
    """Start login A, then login B, and only then let one of them finish.

    The events force this order. Their timeout only matters if something breaks.
    """
    started = {"A": Event(), "B": Event()}
    first_finished = Event()

    def log_in(name: str) -> None:
        def answer(request: httpx.Request) -> httpx.Response:
            started[name].set()
            assert started["B"].wait(timeout=10)
            if name != first_to_finish:
                assert first_finished.wait(timeout=10)
            return httpx.Response(200, content=b"true")

        settings = Settings(token=SIGNS_TOKEN, base_url=BASE_URL)
        transport = httpx.MockTransport(answer)
        with OlhoVivoClient(settings, transport=transport) as client:
            client.authenticate()
        if name == first_to_finish:
            first_finished.set()

    with ThreadPoolExecutor(max_workers=2) as threads:
        login_a = threads.submit(log_in, "A")
        assert started["A"].wait(timeout=10)
        login_b = threads.submit(log_in, "B")
        login_a.result(timeout=30)
        login_b.result(timeout=30)


@pytest.mark.parametrize("first_to_finish", ["A", "B"])
def test_logs_of_two_logins_at_the_same_time_do_not_show_the_token(
    first_to_finish: str, all_logs: AllLogs
) -> None:
    log_in_with_two_clients_at_the_same_time(first_to_finish)

    assert [text for text in all_logs.texts if shows_token(text)] == []


@pytest.mark.parametrize("first_to_finish", ["A", "B"])
def test_other_http_calls_are_still_logged_after_two_logins_at_the_same_time(
    first_to_finish: str, all_logs: AllLogs
) -> None:
    log_in_with_two_clients_at_the_same_time(first_to_finish)
    all_logs.texts.clear()

    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with httpx.Client(transport=transport) as other_client:
        other_client.get("https://other.example.test/page")

    assert any("https://other.example.test/page" in text for text in all_logs.texts)


def test_logs_of_a_login_inside_another_login_do_not_show_the_token(
    all_logs: AllLogs,
) -> None:
    def log_in_with_another_client(request: httpx.Request) -> httpx.Response:
        with open_client(FakeApi(), SIGNS_TOKEN) as inner_client:
            inner_client.authenticate()
        return httpx.Response(200, content=b"true")

    settings = Settings(token=SIGNS_TOKEN, base_url=BASE_URL)
    transport = httpx.MockTransport(log_in_with_another_client)
    with OlhoVivoClient(settings, transport=transport) as outer_client:
        outer_client.authenticate()

    assert [text for text in all_logs.texts if shows_token(text)] == []


def test_logs_while_a_login_body_is_read_do_not_show_the_token(
    all_logs: AllLogs,
) -> None:
    class BodyWithLogs(httpx.SyncByteStream):
        """While it is read, another login runs and the library logs the address."""

        def __init__(self, address: str) -> None:
            self.address = address

        def __iter__(self) -> Iterator[bytes]:
            yield b"tr"
            with open_client(FakeApi(), SIGNS_TOKEN) as inner_client:
                inner_client.authenticate()
            for name in ["httpx", "httpcore.http11"]:
                logging.getLogger(name).info("reading the body of %s", self.address)
            yield b"ue"

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=BodyWithLogs(str(request.url)))

    settings = Settings(token=SIGNS_TOKEN, base_url=BASE_URL)
    with OlhoVivoClient(settings, transport=httpx.MockTransport(answer)) as client:
        client.authenticate()

    assert [text for text in all_logs.texts if shows_token(text)] == []


@pytest.mark.parametrize("login", [b"true", b"false"], ids=["accepted", "refused"])
def test_other_http_calls_are_still_logged_after_one_login(
    login: bytes, all_logs: AllLogs
) -> None:
    with open_client(FakeApi(logins=[login]), SIGNS_TOKEN) as client:
        try:
            client.authenticate()
        except AuthenticationError:
            assert login == b"false"
    all_logs.texts.clear()

    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    with httpx.Client(transport=transport) as other_client:
        other_client.get("https://other.example.test/page")

    assert any("https://other.example.test/page" in text for text in all_logs.texts)


def test_client_text_does_not_show_the_token() -> None:
    with open_client(FakeApi(), SIGNS_TOKEN) as client:
        client.authenticate()

        assert not shows_token(repr(client))
        assert not shows_token(str(client))
