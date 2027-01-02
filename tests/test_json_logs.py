import logging
import time
import traceback
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

FAKE_TOKEN = "fake-token-for-tests"

ReadLogs = Callable[[], list[dict[str, object]]]

logger = logging.getLogger("some.module")


@pytest.fixture
def machine_in_sao_paulo(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    with monkeypatch.context() as patch:
        patch.setenv("TZ", "BRT3")  # 3 hours behind UTC.
        time.tzset()
        yield
    time.tzset()


def test_record_has_time_level_logger_and_message(
    read_logs: ReadLogs, machine_in_sao_paulo: None
) -> None:
    created = datetime(2027, 1, 1, 2, 6, 5, tzinfo=UTC)
    logger.handle(
        logging.makeLogRecord(
            {
                "name": "some.module",
                "levelno": logging.WARNING,
                "levelname": "WARNING",
                "msg": "saved %d of %s",
                "args": (2, "three"),
                "created": created.timestamp(),
                "msecs": 0.0,
            }
        )
    )

    [line] = read_logs()
    timestamp = datetime.fromisoformat(line.pop("timestamp"))
    assert timestamp == created
    assert timestamp.utcoffset() == timedelta(0)
    assert line.pop("traceback", None) is None
    assert line == {
        "level": "WARNING",
        "logger": "some.module",
        "message": "saved 2 of three",
    }


def test_only_info_and_above_are_written(read_logs: ReadLogs) -> None:
    logger.debug("hidden")
    logger.info("one")
    logging.getLogger("other").warning("two")
    logging.getLogger().error("three")

    assert [line["message"] for line in read_logs()] == ["one", "two", "three"]


def test_message_with_line_breaks_and_quotes_stays_on_one_line(
    read_logs: ReadLogs,
) -> None:
    message = 'first "line"\nsecond\r\nPRAÇA \\ \x00'

    logger.info(message)

    assert [line["message"] for line in read_logs()] == [message]


def test_extra_fields_keep_their_names_and_types(read_logs: ReadLogs) -> None:
    extra = {"vehicles": 3, "ratio": 0.5, "empty": None, "ok": True, "text": "a\nb"}

    logger.info("saved", extra=extra)

    [line] = read_logs()
    assert {name: line[name] for name in extra} == extra


@pytest.mark.parametrize(
    ("value", "expected_part"),
    [
        pytest.param(datetime(2027, 1, 1, tzinfo=UTC), "2027-01-01", id="datetime"),
        pytest.param(Path("data/raw"), "data/raw", id="path"),
        pytest.param(ValueError("wrong"), "wrong", id="error"),
        pytest.param(float("nan"), "nan", id="not_a_number"),
        pytest.param(float("inf"), "inf", id="infinity"),
    ],
)
def test_extra_value_that_json_does_not_support_becomes_text(
    value: object, expected_part: str, read_logs: ReadLogs
) -> None:
    logger.info("saved", extra={"value": value})

    [line] = read_logs()
    assert isinstance(line["value"], str)
    assert expected_part in line["value"].lower()


@pytest.mark.parametrize(
    "value",
    [
        pytest.param([datetime(2027, 1, 1, tzinfo=UTC)], id="inside_a_list"),
        pytest.param({"at": datetime(2027, 1, 1, tzinfo=UTC)}, id="inside_a_dict"),
        pytest.param({(1, 2): "pair"}, id="dict_key"),
        pytest.param([float("nan")], id="not_a_number_inside_a_list"),
    ],
)
def test_record_is_valid_json_with_an_unsupported_value_inside_another(
    value: object, read_logs: ReadLogs
) -> None:
    logger.info("saved", extra={"value": value})

    # read_logs fails if the line is not valid JSON.
    assert [line["message"] for line in read_logs()] == ["saved"]


# Tracebacks


def fail_with_the_token_hidden_by_from_none() -> None:
    try:
        token = FAKE_TOKEN
        raise ConnectionError(f"failed at https://api.example.test/?token={token}")
    except ConnectionError:
        raise RuntimeError("login failed") from None


def fail_with_the_token_in_a_local_variable() -> None:
    token = FAKE_TOKEN
    raise RuntimeError(f"login failed, the token has {len(token)} characters")


def fail_with_a_cause_that_hides_the_token() -> None:
    try:
        fail_with_the_token_hidden_by_from_none()
    except RuntimeError as error:
        raise ValueError("collection failed") from error


@pytest.mark.parametrize(
    "fail",
    [
        fail_with_the_token_hidden_by_from_none,
        fail_with_the_token_in_a_local_variable,
        fail_with_a_cause_that_hides_the_token,
    ],
)
def test_traceback_is_in_the_standard_format_without_the_token(
    fail: Callable[[], None], read_logs: ReadLogs
) -> None:
    try:
        fail()
    except Exception as error:
        logger.exception("stopped")
        expected = "".join(traceback.format_exception(error))

    [line] = read_logs()
    assert line["level"] == "ERROR"
    assert line["message"] == "stopped"
    assert line["traceback"].strip() == expected.strip()
    assert FAKE_TOKEN not in str(line)
