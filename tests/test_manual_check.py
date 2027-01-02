"""Tests of `python -m mobilidade_sp.olho_vivo`, with a fake API and no network."""

import re
import runpy
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

FAKE_TOKEN = "fake-token-for-tests"

# Two lines: the first has 2 vehicles and the second has 1.
SNAPSHOT = (
    b'{"hr": "14:05", "l": [{"c": "8000-10", "vs": [{"p": 1}, {"p": 2}]},'
    b' {"c": "9000-10", "vs": [{"p": 3}]}]}'
)

RunCheck = Callable[..., tuple[int, str, str]]


@pytest.fixture
def run_check(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> RunCheck:
    """Run the command in an empty folder. Returns exit code, stdout and stderr."""

    def run(
        *,
        login: httpx.Response | None = None,
        positions: httpx.Response | None = None,
        failure: type[httpx.TransportError] | None = None,
    ) -> tuple[int, str, str]:
        def answer(transport: object, request: httpx.Request) -> httpx.Response:
            address = f"{request.url.host}{request.url.path}"
            if address not in (
                "api.example.test/v2.1/Login/Autenticar",
                "api.example.test/v2.1/Posicao",
            ):
                pytest.fail(f"the API has no address {address}")
            if failure:
                raise failure(f"failed at {request.url}", request=request)
            if request.method == "POST":
                return login or httpx.Response(200, content=b"true")
            return positions or httpx.Response(200, content=SNAPSHOT)

        # The command takes no fake transport, so the real one of httpx is replaced.
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", answer)
        monkeypatch.setattr(time, "sleep", lambda seconds: None)
        monkeypatch.setenv("OLHO_VIVO_ACCESS_TOKEN", FAKE_TOKEN)
        monkeypatch.setenv("OLHO_VIVO_BASE_URL", "https://api.example.test")
        monkeypatch.chdir(tmp_path)
        # Another test may have imported the module, and runpy warns about that.
        monkeypatch.delitem(sys.modules, "mobilidade_sp.olho_vivo", raising=False)

        code: object = None
        try:
            runpy.run_module("mobilidade_sp.olho_vivo", run_name="__main__")
        except SystemExit as stop:
            code = stop.code
        output = capsys.readouterr()
        if isinstance(code, str):
            # Python prints an exit text to stderr and uses exit code 1.
            return 1, output.out, output.err + code
        return int(code or 0), output.out, output.err

    return run


def test_manual_check_prints_the_time_lines_vehicles_and_size(
    run_check: RunCheck,
) -> None:
    code, out, _ = run_check()

    assert code == 0
    assert "14:05" in out
    numbers = re.findall(r"\d+", out.replace("14:05", ""))
    assert numbers == ["2", "3", str(len(SNAPSHOT))]


def test_manual_check_accepts_an_empty_list_of_lines(run_check: RunCheck) -> None:
    body = b'{"hr": "03:10", "l": []}'

    code, out, _ = run_check(positions=httpx.Response(200, content=body))

    assert code == 0
    assert re.findall(r"\d+", out.replace("03:10", "")) == ["0", "0", "24"]


def test_manual_check_saves_nothing(run_check: RunCheck, tmp_path: Path) -> None:
    run_check()

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "replies",
    [
        pytest.param(
            {"login": httpx.Response(200, content=b"false")}, id="login_refused"
        ),
        pytest.param({"positions": httpx.Response(403)}, id="permanent_failure"),
        pytest.param({"failure": httpx.ConnectError}, id="temporary_failure"),
        # The client accepts these bodies, but the summary needs the missing fields.
        pytest.param(
            {"positions": httpx.Response(200, content=b'{"l": []}')},
            id="body_without_hr",
        ),
        pytest.param(
            {"positions": httpx.Response(200, content=b'{"hr": "14:05", "l": [{}]}')},
            id="line_without_vs",
        ),
    ],
)
def test_manual_check_failure_prints_a_reason_without_the_token(
    replies: dict[str, object], run_check: RunCheck
) -> None:
    code, out, err = run_check(**replies)

    assert code == 1
    assert out == ""
    assert err.strip() != ""
    assert FAKE_TOKEN not in err


def test_manual_check_with_a_wrong_setting_ends_with_exit_code_1() -> None:
    # A real process, to see the real exit code. It stops before any connection,
    # because the base URL is not valid.
    result = subprocess.run(
        [sys.executable, "-m", "mobilidade_sp.olho_vivo"],
        env={"OLHO_VIVO_ACCESS_TOKEN": FAKE_TOKEN, "OLHO_VIVO_BASE_URL": FAKE_TOKEN},
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 1
    assert result.stdout == ""
    assert "OLHO_VIVO_BASE_URL" in result.stderr
    assert "Traceback" not in result.stderr
    assert FAKE_TOKEN not in result.stderr
