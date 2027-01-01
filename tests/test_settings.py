import traceback

import pytest

from mobilidade_sp.settings import ConfigurationError, Settings, load_settings

FAKE_TOKEN = "fake-token-for-tests"
BASE_URL = "https://api.example.test"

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
        "http://api.example.test",
        "api.example.test",
        "ftp://api.example.test",
        "https:",
    ],
)
def test_base_url_without_https_is_refused(base_url: str) -> None:
    with pytest.raises(ConfigurationError, match=URL_VARIABLE):
        load_settings({**valid_environ(), URL_VARIABLE: base_url})


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.example.test",
        "https://api.example.test/",
        "https://api.example.test:8443",
        "https://api.example.test:8443/",
    ],
)
def test_base_url_can_have_a_port_and_one_final_slash(base_url: str) -> None:
    settings = load_settings({**valid_environ(), URL_VARIABLE: base_url})

    # The issue does not say if the final slash stays in the setting.
    assert settings.base_url.rstrip("/") == base_url.rstrip("/")


@pytest.mark.parametrize(
    "domain",
    ["api-v2.example.test", "127.0.0.1", "localhost:8443", "a" * 63 + ".test"],
    ids=["hyphen", "ipv4", "localhost_with_port", "part_with_63_characters"],
)
def test_base_url_with_a_possible_domain_is_accepted(domain: str) -> None:
    base_url = f"https://{domain}"

    settings = load_settings({**valid_environ(), URL_VARIABLE: base_url})

    assert settings.base_url == base_url


@pytest.mark.parametrize(
    "domain",
    [
        "1.2.3.999",
        "999.999.999.999",
        "1.2.3.999:8443",
        "a..test",
        ".example.test",
        "a" * 64 + ".test",
    ],
    ids=[
        "ipv4_with_999",
        "ipv4_with_only_999",
        "ipv4_with_999_and_port",
        "two_dots_together",
        "starts_with_a_dot",
        "part_with_64_characters",
    ],
)
def test_base_url_with_an_impossible_domain_is_refused_and_not_shown(
    domain: str,
) -> None:
    with pytest.raises(ConfigurationError, match=URL_VARIABLE) as caught:
        load_settings({**valid_environ(), URL_VARIABLE: f"https://{domain}"})

    assert domain not in repr(caught.value)
    assert domain not in "".join(traceback.format_exception(caught.value))


def test_long_token_pasted_as_the_domain_is_refused_and_not_shown() -> None:
    long_token = "f4ke" * 16  # 64 characters, one more than a domain part can have.

    with pytest.raises(ConfigurationError, match=URL_VARIABLE) as caught:
        load_settings(
            {TOKEN_VARIABLE: long_token, URL_VARIABLE: f"https://{long_token}"}
        )

    assert long_token not in repr(caught.value)
    assert long_token not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize(
    "after_the_domain",
    [
        "/v2.1",
        "/v2.1/",
        ":8443/v2.1",
        "/v2.1/Posicao",
        "//",
        "?version=2.1",
        "/?version=2.1",
        "?",
        "#v2.1",
        "/#v2.1",
        "#",
    ],
)
def test_base_url_with_anything_after_the_domain_is_refused(
    after_the_domain: str,
) -> None:
    base_url = f"https://api.example.test{after_the_domain}"

    with pytest.raises(ConfigurationError, match=URL_VARIABLE):
        load_settings({**valid_environ(), URL_VARIABLE: base_url})


@pytest.mark.parametrize(
    "wrong_base_url",
    # The second case is someone pasting the token in the wrong line of .env.
    [
        None,
        FAKE_TOKEN,
        f"http://api.example.test/?token={FAKE_TOKEN}",
        f"https://api.example.test/{FAKE_TOKEN}",
        f"https://api.example.test/v2.1/Login/Autenticar?token={FAKE_TOKEN}",
        f"https://api.example.test#{FAKE_TOKEN}",
        f"https://{FAKE_TOKEN}@api.example.test",
        f"https://user:{FAKE_TOKEN}@api.example.test",
    ],
    ids=[
        "missing",
        "token_pasted_as_url",
        "token_in_url_without_https",
        "token_in_path",
        "token_in_query",
        "token_in_fragment",
        "token_as_user",
        "token_as_password",
    ],
)
def test_configuration_error_never_shows_the_token(wrong_base_url: str | None) -> None:
    environ = valid_environ()
    if wrong_base_url is None:
        del environ[URL_VARIABLE]
    else:
        environ[URL_VARIABLE] = wrong_base_url

    with pytest.raises(ConfigurationError, match=URL_VARIABLE) as caught:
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
