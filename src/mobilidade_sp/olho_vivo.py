"""Client for Olho Vivo, the SPTrans API with the position of the buses."""

import json
import logging
import os
import sys
import time
from collections.abc import Callable
from contextvars import ContextVar
from types import TracebackType
from typing import Self

import httpx

from mobilidade_sp.settings import ConfigurationError, Settings, load_settings

logger = logging.getLogger(__name__)

# The version is not a setting: the paths, the fields and the login that this client
# expects belong to it.
API_VERSION = "v2.1"
LOGIN_PATH = f"/{API_VERSION}/Login/Autenticar"
POSITIONS_PATH = f"/{API_VERSION}/Posicao"

# Limit of each wait for data. Each byte that arrives starts a new wait.
TIMEOUT_SECONDS = 10
# Limit of a whole attempt. Without it, a server that sends one byte per second would
# hold the program forever.
ATTEMPT_LIMIT_SECONDS = 30
# One wait between two attempts, so three waits mean at most four attempts.
RETRY_WAITS_SECONDS = (1, 2, 4)
MAX_ATTEMPTS = len(RETRY_WAITS_SECONDS) + 1

# All the loggers of httpx and of httpcore, the library that httpx uses to connect.
# Each name is listed because a filter on a logger does not apply to the ones below it.
HTTP_LIBRARY_LOGGERS = (
    "httpx",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)

# Each thread has its own value, so one login does not change what another thread logs.
_login_is_running: ContextVar[bool] = ContextVar("login_is_running", default=False)


def _is_outside_login(record: logging.LogRecord) -> bool:
    """Logging filter: refuse the records that this thread creates during a login.

    httpx logs the address of each call, and in the login the address has the token.
    httpcore logs the response headers, where a redirect can repeat that address.
    """
    return not _login_is_running.get()


# The filter is added once and stays, so there is no shared state to restore after a
# login. It works at any log level.
for _name in HTTP_LIBRARY_LOGGERS:
    logging.getLogger(_name).addFilter(_is_outside_login)


class OlhoVivoError(Exception):
    """Base of all the errors of this client."""


class AuthenticationError(OlhoVivoError):
    """The API refused the token or the session."""


class TemporaryApiError(OlhoVivoError):
    """A failure that can disappear if the call is repeated."""


class PermanentApiError(OlhoVivoError):
    """A failure that repeating the call does not fix."""


class OlhoVivoClient:
    """Keeps one session with the API. Use it in a `with` block."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = settings.token
        self._sleep = sleep
        self._has_session = False
        # httpx.Client keeps the session cookie from the login and sends it in the
        # next calls.
        self._http = httpx.Client(
            base_url=settings.base_url,
            transport=transport,
            timeout=TIMEOUT_SECONDS,
            # Following a redirect of the login could send the token to another server.
            follow_redirects=False,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        error_traceback: TracebackType | None,
    ) -> None:
        self._http.close()

    def authenticate(self) -> None:
        """Log in, or raise an error."""
        self._has_session = False
        response = self._with_retries(self._try_login)
        # The API answers a bad token with status 200 and the body "false", so the
        # status alone does not prove that the login worked.
        if response.status_code == 401 or response.content.strip() != b"true":
            raise AuthenticationError("the API refused the login, check the token")
        self._has_session = True

    def fetch_positions(self) -> bytes:
        """Return the body of GET /Posicao, byte for byte as the API produced it.

        If the API compresses the answer to send it, these are the bytes after
        decompression.
        """
        if not self._has_session:
            self.authenticate()
        response = self._with_retries(self._try_positions)

        if response.status_code == 401:
            # This is not a retry of a temporary failure, so it has no wait and no
            # WARNING.
            logger.info("The session expired, logging in again")
            self.authenticate()
            response = self._with_retries(self._try_positions)

        if response.status_code == 401:
            raise AuthenticationError(
                "the API refused the session right after a new login"
            )
        return response.content

    def _with_retries(
        self, attempt_call: Callable[[], httpx.Response]
    ) -> httpx.Response:
        for attempt, wait_seconds in enumerate(RETRY_WAITS_SECONDS, start=1):
            try:
                return attempt_call()
            except TemporaryApiError as error:
                logger.warning(
                    "%s (attempt %d of %d), trying again in %d s",
                    error,
                    attempt,
                    MAX_ATTEMPTS,
                    wait_seconds,
                    extra={
                        "attempt": attempt,
                        "wait_seconds": wait_seconds,
                        "reason": str(error),
                    },
                )
            self._sleep(wait_seconds)
        # The last attempt is outside the loop: if it fails, the error goes to the
        # caller.
        return attempt_call()

    def _try_login(self) -> httpx.Response:
        before_login = _login_is_running.set(True)
        try:
            return self._send("POST", LOGIN_PATH, params={"token": self._token})
        finally:
            # Not set(False): if this login ran inside another one, the outer login
            # still needs the protection.
            _login_is_running.reset(before_login)

    def _try_positions(self) -> httpx.Response:
        response = self._send("GET", POSITIONS_PATH)
        if response.status_code == 200 and not _has_list_of_lines(response.content):
            raise TemporaryApiError(f"GET {POSITIONS_PATH} failed with an invalid body")
        return response

    def _send(
        self, method: str, path: str, params: dict[str, str] | None = None
    ) -> httpx.Response:
        """Make one attempt. The response that it returns has status 200 or 401."""
        try:
            response = self._request_with_time_limit(method, path, params)
        except httpx.RequestError as error:
            # The text of an httpx error can have the full address, with the token.
            # Only its type is used, and "from None" keeps it out of the traceback.
            raise TemporaryApiError(
                f"{method} {path} failed with {type(error).__name__}"
            ) from None

        status = response.status_code
        if status == 429 or response.is_server_error:
            raise TemporaryApiError(f"{method} {path} failed with status {status}")
        if status not in (200, 401):
            raise PermanentApiError(f"{method} {path} failed with status {status}")
        return response

    def _request_with_time_limit(
        self, method: str, path: str, params: dict[str, str] | None
    ) -> httpx.Response:
        deadline = time.monotonic() + ATTEMPT_LIMIT_SECONDS
        pieces = []
        # The `with` block closes the answer, also when the limit ends it.
        with self._http.stream(method, path, params=params) as response:
            # The pieces as they arrive, still compressed. response.iter_bytes() would
            # decompress them first, and it gives nothing, so nothing is checked, until
            # there is enough data to decompress.
            for piece in response.stream:
                if time.monotonic() > deadline:
                    raise TemporaryApiError(
                        f"{method} {path} failed with the time limit of "
                        f"{ATTEMPT_LIMIT_SECONDS} s"
                    )
                pieces.append(piece)
        # A response built from the complete body decompresses it, as httpx does in a
        # normal call.
        return httpx.Response(
            response.status_code,
            headers=response.headers,
            content=b"".join(pieces),
            request=response.request,
        )


def _has_list_of_lines(body: bytes) -> bool:
    try:
        snapshot = json.loads(body)
    except (ValueError, RecursionError):
        # ValueError: not JSON, or not valid text. RecursionError: too many levels of
        # nesting for the parser, which no real snapshot has.
        return False
    # An empty list is valid: it can mean that no bus is being tracked.
    return isinstance(snapshot, dict) and isinstance(snapshot.get("l"), list)


def _describe(body: bytes) -> str:
    snapshot = json.loads(body)
    lines = snapshot["l"]
    vehicles = sum(len(line["vs"]) for line in lines)
    return (
        f"Reference time: {snapshot['hr']}\n"
        f"Lines: {len(lines)}\n"
        f"Vehicles: {vehicles}\n"
        f"Body size: {len(body)} bytes"
    )


def main() -> None:
    """Manual check: make one real call and print a summary. It saves nothing."""
    try:
        with OlhoVivoClient(load_settings(os.environ)) as client:
            body = client.fetch_positions()
    except (ConfigurationError, OlhoVivoError) as error:
        # With a text, sys.exit prints it to stderr and ends with exit code 1.
        sys.exit(f"{type(error).__name__}: {error}")

    try:
        summary = _describe(body)
    except (KeyError, TypeError):
        # The client only checks that "l" is a list. The summary needs more fields.
        sys.exit('Unexpected body: "hr" or the "vs" of a line is missing or wrong')
    print(summary)


if __name__ == "__main__":
    main()
