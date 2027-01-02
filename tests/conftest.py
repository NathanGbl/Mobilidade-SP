import io
import json
import logging
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def no_network_and_no_real_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any test that opens a connection or really waits."""

    def refuse_network(*args: object, **kwargs: object) -> None:
        pytest.fail("a test tried to use the network")

    def refuse_waiting(*args: object, **kwargs: object) -> None:
        pytest.fail("a test tried to really wait with time.sleep")

    monkeypatch.setattr(socket.socket, "connect", refuse_network)
    monkeypatch.setattr(socket, "getaddrinfo", refuse_network)
    # subprocess sleeps some milliseconds if a program closes its output just before it
    # ends. That is not a wait of the test, so subprocess keeps the real functions.
    real_time = SimpleNamespace(sleep=time.sleep, monotonic=time.monotonic)
    monkeypatch.setattr(subprocess, "time", real_time)
    monkeypatch.setattr(time, "sleep", refuse_waiting)


def parse_json_lines(text: str) -> list[dict[str, object]]:
    """Read one JSON object per line. Fails if a line is anything else."""

    def refuse(constant: str) -> None:
        # json.loads accepts NaN and Infinity, but they are not valid JSON.
        pytest.fail(f"{constant} is not valid JSON")

    lines = [json.loads(line, parse_constant=refuse) for line in text.splitlines()]
    assert all(isinstance(line, dict) for line in lines)
    return lines


@pytest.fixture
def read_logs() -> Iterator[Callable[[], list[dict[str, object]]]]:
    """Turn on the JSON logs for one test. Call the result to read them."""
    # Imported here, so the tests of the other modules do not depend on it.
    from mobilidade_sp.json_logs import configure_logging

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    # Without the handlers of pytest, configure_logging cannot close them.
    root.handlers[:] = []
    stream = io.StringIO()
    try:
        configure_logging(stream)
        yield lambda: parse_json_lines(stream.getvalue())
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)
