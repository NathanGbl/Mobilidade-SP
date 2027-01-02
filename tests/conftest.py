import socket
import time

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
    monkeypatch.setattr(time, "sleep", refuse_waiting)
