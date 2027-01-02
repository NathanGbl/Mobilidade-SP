"""Settings of the project, read from environment variables."""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import IPv4Address
from pathlib import Path

TOKEN_VARIABLE = "OLHO_VIVO_ACCESS_TOKEN"
BASE_URL_VARIABLE = "OLHO_VIVO_BASE_URL"
RAW_DATA_DIR_VARIABLE = "RAW_DATA_DIR"
DEFAULT_RAW_DATA_DIR = "data/raw"
PARQUET_DATA_DIR_VARIABLE = "PARQUET_DATA_DIR"
DEFAULT_PARQUET_DATA_DIR = "data/parquet"

# https://, the domain, an optional port and an optional final slash. https is required
# because the token travels in the login address, and a connection without encryption
# would show it to the network.
SERVER_ADDRESS = re.compile(r"https://(?P<domain>[A-Za-z0-9.-]+)(:[0-9]{1,5})?/?")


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
    address = SERVER_ADDRESS.fullmatch(base_url)
    if address is None or not _is_possible_domain(address["domain"]):
        # The message does not repeat the value: it can be a token pasted in the wrong
        # line of .env.
        raise ConfigurationError(
            f"{BASE_URL_VARIABLE} is not valid. It must start with https:// and have "
            "only a real domain, such as https://api.olhovivo.sptrans.com.br. Remove "
            "anything after the domain, such as /v2.1, because the code adds the API "
            "version"
        )
    return Settings(token=token, base_url=base_url)


def raw_data_folder(environ: Mapping[str, str]) -> Path:
    return _read_folder(environ, RAW_DATA_DIR_VARIABLE, DEFAULT_RAW_DATA_DIR)


def parquet_data_folder(environ: Mapping[str, str]) -> Path:
    return _read_folder(environ, PARQUET_DATA_DIR_VARIABLE, DEFAULT_PARQUET_DATA_DIR)


def _read_folder(environ: Mapping[str, str], name: str, default: str) -> Path:
    return Path(environ.get(name, "").strip() or default)


def _read_variable(environ: Mapping[str, str], name: str) -> str:
    # Copying a value often brings spaces with it, and they are never part of a token
    # or an address.
    value = environ.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"{name} is missing or blank")
    return value


def _is_possible_domain(domain: str) -> bool:
    has_only_numbers = domain.replace(".", "").isdigit()
    if has_only_numbers:
        return _is_ipv4_address(domain)
    # Rule of the internet domain names: each part between dots has 1 to 63 characters.
    return all(1 <= len(part) <= 63 for part in domain.split("."))


def _is_ipv4_address(text: str) -> bool:
    try:
        IPv4Address(text)
    except ValueError:
        return False
    return True
