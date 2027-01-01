import traceback

import pytest

from mobilidade_sp.settings import ConfigurationError, Settings, load_settings

FAKE_TOKEN = "fake-token-for-tests"
BASE_URL = "https://api.example.test/v2.1"

TOKEN_VARIABLE = "OLHO_VIVO_ACCESS_TOKEN"
URL_VARIABLE = "OLHO_VIVO_BASE_URL"


def valid_environ() -> dict[str, str]:
    return {TOKEN_VARIABLE: FAKE_TOKEN, URL_VARIABLE: BASE_URL}


def test_settings_are_read_from_the_two_variables() -> None:
    settings = load_settings({**valid_environ(), "OTHER_VARIABLE": "ignored"})

    assert settings.token == FAKE_TOKEN
    assert settings.base_url == BASE_URL


def test_settings_come_only_from_the_given_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TOKEN_VARIABLE, FAKE_TOKEN)
    monkeypatch.setenv(URL_VARIABLE, BASE_URL)

    with pytest.raises(ConfigurationError):
        load_settings({})


@pytest.mark.parametrize("variable", [TOKEN_VARIABLE, URL_VARIABLE])
def test_missing_variable_is_named_in_the_error(variable: str) -> None:
    environ = valid_environ()
    del environ[variable]

    with pytest.raises(ConfigurationError, match=variable):
        load_settings(environ)


@pytest.mark.parametrize(
    "blank", ["", "   ", "\t\n"], ids=["empty", "spaces", "tab_and_newline"]
)
@pytest.mark.parametrize("variable", [TOKEN_VARIABLE, URL_VARIABLE])
def test_blank_variable_is_named_in_the_error(variable: str, blank: str) -> None:
    with pytest.raises(ConfigurationError, match=variable):
        load_settings({**valid_environ(), variable: blank})


@pytest.mark.parametrize(
    "base_url",
    [
        "http://api.example.test/v2.1",
        "api.example.test/v2.1",
        "ftp://api.example.test",
        "https:",
    ],
)
def test_base_url_without_https_is_refused(base_url: str) -> None:
    with pytest.raises(ConfigurationError, match=URL_VARIABLE):
        load_settings({**valid_environ(), URL_VARIABLE: base_url})


@pytest.mark.parametrize(
    "wrong_base_url",
    # The second case is someone pasting the token in the wrong line of .env.
    [None, FAKE_TOKEN, f"http://api.example.test/?token={FAKE_TOKEN}"],
    ids=["missing", "token_pasted_as_url", "token_inside_url"],
)
def test_configuration_error_never_shows_the_token(wrong_base_url: str | None) -> None:
    environ = valid_environ()
    if wrong_base_url is None:
        del environ[URL_VARIABLE]
    else:
        environ[URL_VARIABLE] = wrong_base_url

    with pytest.raises(ConfigurationError) as caught:
        load_settings(environ)

    assert FAKE_TOKEN not in repr(caught.value)
    assert FAKE_TOKEN not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("field", ["token", "base_url"])
def test_settings_cannot_be_changed(field: str) -> None:
    settings = Settings(token=FAKE_TOKEN, base_url=BASE_URL)

    with pytest.raises(AttributeError):
        setattr(settings, field, "https://changed.example.test")

    assert (settings.token, settings.base_url) == (FAKE_TOKEN, BASE_URL)


def test_settings_text_does_not_show_the_token() -> None:
    settings = Settings(token=FAKE_TOKEN, base_url=BASE_URL)

    assert FAKE_TOKEN not in repr(settings)
    assert FAKE_TOKEN not in str(settings)
