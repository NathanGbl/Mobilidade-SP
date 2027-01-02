"""Tests of `python -m mobilidade_sp.collector` in real processes, with no network."""

import json
import signal
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Timer

import pytest
from conftest import parse_json_lines

from mobilidade_sp.raw_storage import RawStorage

FAKE_TOKEN = "fake-token-for-tests"
TIMEOUT_SECONDS = 60

# Nothing listens on this port of this machine. If a planned time arrives during a test
# with the real clock, the call fails here and never goes to the network.
SETTINGS = {
    "OLHO_VIVO_ACCESS_TOKEN": FAKE_TOKEN,
    "OLHO_VIVO_BASE_URL": "https://127.0.0.1:9",
}


@pytest.mark.parametrize("stop_signal", [signal.SIGTERM, signal.SIGINT])
def test_signal_during_the_wait_stops_the_real_program_with_exit_code_0(
    stop_signal: signal.Signals, tmp_path: Path
) -> None:
    # With an old snapshot, the program writes a gap when it starts. That record tells
    # the test that the program is running.
    RawStorage(tmp_path).save_snapshot(datetime(2027, 1, 1, tzinfo=UTC), b"{}")
    program = subprocess.Popen(
        [sys.executable, "-m", "mobilidade_sp.collector"],
        env={**SETTINGS, "RAW_DATA_DIR": str(tmp_path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    # Without this limit, a program that writes nothing would block the test.
    limit = Timer(TIMEOUT_SECONDS, program.kill)
    limit.start()
    try:
        output = ""
        while "collector_stopped" not in output:
            line = program.stdout.readline()
            assert line, f"the program ended before the gap record: {output}"
            output += line
        program.send_signal(stop_signal)
        output += program.stdout.read()
        code = program.wait(TIMEOUT_SECONDS)
    finally:
        limit.cancel()
        program.kill()
        program.wait()
        program.stdout.close()

    assert code == 0, output
    parse_json_lines(output)
    assert FAKE_TOKEN not in output


@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param({"OLHO_VIVO_ACCESS_TOKEN": ""}, id="no_token"),
        # A token pasted in the wrong line of .env.
        pytest.param({"OLHO_VIVO_BASE_URL": FAKE_TOKEN}, id="token_as_base_url"),
    ],
)
def test_wrong_settings_end_with_exit_code_1_and_an_error_record(
    wrong: dict[str, str], tmp_path: Path
) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "mobilidade_sp.collector"],
        env={**SETTINGS, "RAW_DATA_DIR": str(tmp_path), **wrong},
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    [variable] = wrong
    errors = [line for line in parse_json_lines(output) if line["level"] == "ERROR"]
    assert any(variable in str(line) for line in errors)
    assert FAKE_TOKEN not in output


# Runs the real command with a fake API and a fake clock. The clock starts at 02:03:00
# of 2027-01-01 UTC, and each wait moves it at once. This needs the program to read the
# time from `datetime` or `time.time`, and to wait with `threading.Event.wait`,
# `signal.sigtimedwait` or `time.sleep`.
#
# SIGTERM comes during one call of the API or, with "first wait", during the first wait.
PROGRAM_WITH_FAKES = """
import datetime, json, os, runpy, signal, sys, threading, time
import httpx

logins, stop_at = json.loads(sys.argv[1])
started = time.monotonic()
moved = 0.0
counts = {"login": 0, "positions": 0}

def current_time():
    return 1798768980 + time.monotonic() - started + moved

class FakeDatetime(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(current_time(), tz)

def move_clock(seconds):
    global moved
    moved += max(seconds, 0)

signal_sent = False

def send_sigterm():
    global signal_sent
    signal_sent = True
    os.kill(os.getpid(), signal.SIGTERM)

def stop_if_first_wait():
    if stop_at == "first wait" and not signal_sent:
        send_sigterm()

real_wait = threading.Event.wait
real_sigtimedwait = signal.sigtimedwait

def wait(event, timeout=None):
    if timeout is None:
        return real_wait(event)
    # The real wait also holds this lock for a moment, and a signal can come then.
    with event._cond:
        stop_if_first_wait()
    if signal_sent:
        # Another thread may set the event. This ends as soon as it does.
        return real_wait(event, 5)
    move_clock(timeout)
    return event.is_set()

def sigtimedwait(signals, timeout):
    stop_if_first_wait()
    received = real_sigtimedwait(signals, 0)
    if received is None:
        move_clock(timeout)
    return received

def sleep(seconds):
    stop_if_first_wait()
    move_clock(seconds)

def answer(transport, request):
    call = "login" if request.method == "POST" else "positions"
    counts[call] += 1
    if sum(counts.values()) > 50:
        print("the program does not stop", flush=True)
        os._exit(99)
    if call == "login":
        reply = logins.pop(0) if len(logins) > 1 else logins[0]
        if reply == "bug":
            raise LookupError("an unexpected error")
        if reply == "no connection":
            # The address of the login has the token.
            raise httpx.ConnectError(f"failed at {request.url}", request=request)
        return httpx.Response(200, text=reply)
    if counts["positions"] == stop_at:
        send_sigterm()
    return httpx.Response(200, text='{"hr": "23:04", "l": []}')

time.time = current_time
time.sleep = sleep
datetime.datetime = FakeDatetime
threading.Event.wait = wait
signal.sigtimedwait = sigtimedwait
httpx.HTTPTransport.handle_request = answer
sys.argv = ["collector"]
try:
    runpy.run_module("mobilidade_sp.collector", run_name="__main__", alter_sys=True)
finally:
    with open("counts.json", "w") as file:
        json.dump(counts, file)
"""


def run_with_fakes(
    folder: Path,
    *,
    logins: list[str],
    stop_at: int | str,
    variables: dict[str, str] | None = None,
) -> tuple[int, str, dict[str, int]]:
    """Returns the exit code, the output and the number of API calls."""
    plan = json.dumps([logins, stop_at])
    result = subprocess.run(
        [sys.executable, "-c", PROGRAM_WITH_FAKES, plan],
        env={**SETTINGS, **(variables or {})},
        cwd=folder,
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
    )
    output = result.stdout + result.stderr
    counts_file = folder / "counts.json"
    assert counts_file.exists(), output
    return result.returncode, output, json.loads(counts_file.read_text())


def snapshot_names(root: Path) -> list[str]:
    return sorted(path.name for path in (root / "posicoes").rglob("*.json.gz"))


def gap_reasons(root: Path) -> list[str]:
    [path] = (root / "gaps").rglob("gaps.jsonl")
    return [json.loads(line)["reason"] for line in path.read_text().splitlines()]


def test_sigterm_during_a_call_saves_the_snapshot_and_exits_with_0(
    tmp_path: Path,
) -> None:
    code, output, counts = run_with_fakes(tmp_path, logins=["true"], stop_at=2)

    assert code == 0, output
    # Without RAW_DATA_DIR, the files go to data/raw.
    assert snapshot_names(tmp_path / "data/raw") == [
        "20270101T020400Z.json.gz",
        "20270101T020600Z.json.gz",
    ]
    # One login for two snapshots: the program keeps the same client.
    assert counts == {"login": 1, "positions": 2}


def test_sigterm_at_any_moment_of_the_wait_stops_the_program(tmp_path: Path) -> None:
    # If the program calls Event.set in the signal handler, it can block forever: the
    # handler runs in the thread that waits, which can hold the lock that set needs.
    code, output, counts = run_with_fakes(
        tmp_path, logins=["true"], stop_at="first wait"
    )

    assert code == 0, output
    assert counts == {"login": 0, "positions": 0}


def test_raw_data_dir_changes_the_root_folder(tmp_path: Path) -> None:
    root = tmp_path / "other folder"

    code, output, _ = run_with_fakes(
        tmp_path,
        logins=["true"],
        stop_at=1,
        variables={"RAW_DATA_DIR": str(root)},
    )

    assert code == 0, output
    assert snapshot_names(root) == ["20270101T020400Z.json.gz"]
    assert not (tmp_path / "data").exists()


def test_token_refused_3_times_ends_with_exit_code_1(tmp_path: Path) -> None:
    code, output, counts = run_with_fakes(tmp_path, logins=["false"], stop_at=1)

    assert code == 1, output
    assert counts == {"login": 3, "positions": 0}
    assert set(gap_reasons(tmp_path / "data/raw")) == {"authentication_error"}
    assert "ERROR" in [line["level"] for line in parse_json_lines(output)]
    assert FAKE_TOKEN not in output


def test_token_refused_2_times_does_not_end_the_program(tmp_path: Path) -> None:
    code, output, _ = run_with_fakes(
        tmp_path, logins=["false", "false", "true"], stop_at=1
    )

    assert code == 0, output
    assert snapshot_names(tmp_path / "data/raw") == ["20270101T020800Z.json.gz"]


def test_unexpected_error_ends_with_exit_code_1_and_a_json_traceback(
    tmp_path: Path,
) -> None:
    code, output, counts = run_with_fakes(tmp_path, logins=["bug"], stop_at=1)

    assert code == 1, output
    assert counts == {"login": 1, "positions": 0}
    [error] = [line for line in parse_json_lines(output) if line["level"] == "ERROR"]
    assert "LookupError: an unexpected error" in error["traceback"]
    assert FAKE_TOKEN not in output


def test_output_of_a_failed_login_is_json_without_the_token(tmp_path: Path) -> None:
    # The first login fails in its four attempts.
    code, output, _ = run_with_fakes(
        tmp_path, logins=["no connection"] * 4 + ["true"], stop_at=1
    )

    assert code == 0, output
    assert gap_reasons(tmp_path / "data/raw") == ["api_error"]
    assert parse_json_lines(output) != []
    assert FAKE_TOKEN not in output
