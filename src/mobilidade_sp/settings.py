"""Settings of the project, read from environment variables."""

from collections.abc import Mapping
from dataclasses import dataclass, field

import httpx

TOKEN_VARIABLE = "OLHO_VIVO_ACCESS_TOKEN"
BASE_URL_VARIABLE = "OLHO_VIVO_BASE_URL"


class ConfigurationError(Exception):
    """A setting is missing or wrong."""


@dataclass(frozen=True)
class Settings:
    # repr=False keeps the token out of the text that print, logs and debuggers show.
    token: str = field(repr=False)
    base_url: str


def load_settings(environ: Mapping[str, str]) -> Settings:
    token = _read_variable(environ, TOKEN_VARIABLE)
    base_url = _read_variable(environ, BASE_URL_VARIABLE)
    if not _is_https_address(base_url):
        # The message does not repeat the value: it can be a token pasted in the wrong
        # line of .env.
        raise ConfigurationError(
            f"{BASE_URL_VARIABLE} must be a valid address that starts with https://"
        )
    return Settings(token=token, base_url=base_url)


def _read_variable(environ: Mapping[str, str], name: str) -> str:
    # Copying a value often brings spaces with it, and they are never part of a token
    # or an address.
    value = environ.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"{name} is missing or blank")
    return value


def _is_https_address(text: str) -> bool:
    try:
        host = httpx.URL(text).host
    except httpx.InvalidURL:
        return False
    # The token travels in the login address, so a connection without encryption
    # would show it to the network.
    return text.startswith("https://") and host != ""
