# 002: Olho Vivo client

Module 1, issue 2 of 4. Status: **approved by Nathan on 2026-12-31**. Changed on his decisions during the review: the API version is a constant in the code, and the texts about the body, the login answer and invalid addresses are more precise.

## Goal

The platform can get the position of every bus from the Olho Vivo API, survive short API failures, and never expose the token. People who use the data see nothing new yet: saving the data comes in issue 003. What they gain is fewer collection gaps, because a short failure is retried instead of losing the snapshot.

## What we know about the API

| Call | Behavior | Source |
| --- | --- | --- |
| `POST /Login/Autenticar?token={token}` | the token goes in the URL | SPTrans documentation |
| Login with a good token | body `true`, and a session cookie for the next calls | body: SPTrans documentation; session: confirmed in a real run on 2026-12-31 |
| Login with a bad token | **status 200** and body `false` | tested on 2026-12-31 |
| `GET /Posicao` without login | status 401 | tested on 2026-12-31 |
| `GET /Posicao` after login | JSON with `hr` (reference time) and `l` (list of lines, each with its vehicles in `vs`) | SPTrans documentation |

## Contract

### Settings: `mobilidade_sp.settings`

| Name | Description |
| --- | --- |
| `Settings` | immutable, with `token: str` and `base_url: str`. Its `repr` does not show the token |
| `load_settings(environ: Mapping[str, str]) -> Settings` | reads `OLHO_VIVO_ACCESS_TOKEN` and `OLHO_VIVO_BASE_URL` |
| `ConfigurationError` | raised when a variable is missing or blank, when the base URL does not start with `https://`, or when it has anything after the domain and the optional port, such as `/v2.1`. Also raised when the domain cannot be a real address, such as `https://1.2.3.999`, `https://a..test` or a part between dots with more than 63 characters. A single final `/` is accepted. The message names the variable and never shows the token |

Known limit: an invalid domain that uses the `xn--` form, such as `https://xn--zz`, is not detected here and ends in an error of the HTTP library. The token is not shown.

`OLHO_VIVO_BASE_URL` holds only the address of the server: `https://api.olhovivo.sptrans.com.br`. `.env.example` shows this value.

### Client: `mobilidade_sp.olho_vivo`

`API_VERSION = "v2.1"` is a constant of this module. Every call goes to `{base_url}/{API_VERSION}/...`, for example `https://api.olhovivo.sptrans.com.br/v2.1/Posicao`. The version is in the code, and not in the settings, because the paths, the fields and the login that this client expects belong to that version.

```python
OlhoVivoClient(
    settings: Settings,
    *,
    transport: httpx.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
)
```

`transport` and `sleep` exist so that tests need no network and no real waiting. The client works in a `with` block, which closes its connections at the end.

| Method | Output |
| --- | --- |
| `authenticate() -> None` | logs in, or raises an error |
| `fetch_positions() -> bytes` | the body of `GET /Posicao`, **byte for byte as the API produced it**. If the API compresses the answer to send it, these are the bytes after decompression. Nothing else is changed. Logs in first if there is no session |

### Errors

All of them inherit from `OlhoVivoError`.

| Error | When | Retry? |
| --- | --- | --- |
| `AuthenticationError` | login returns anything with status 200 other than `true` (spaces and line breaks around it are ignored), login returns 401, or positions return 401 again right after a new login | no |
| `TemporaryApiError` | a temporary failure is still there after the last attempt | already retried |
| `PermanentApiError` | any other status that is not 200, such as 403 or 404 | no |

### Retry rules

They apply separately to each login call and each positions call.

- **Temporary failures:** timeout, connection error, status 429, any 5xx status, and a positions body with status 200 that is not valid (see below).
- **Attempts:** at most 4, with waits of 1, 2 and 4 seconds between them.
- **Timeout:** 10 seconds for each attempt to connect or to wait for data.
- **Expired session:** if positions return 401, log in again and repeat the call, only once for each `fetch_positions()`.
- **Valid body:** a JSON object whose `l` is a list. An empty list is valid, because it can mean that no bus is being tracked.

### Logs

The client uses the standard `logging` module. Each retry creates one `WARNING` record with the extra fields `attempt` (number of the attempt that failed), `wait_seconds` and `reason`.

The token never appears in a log record from any library, at any level, nor in an error message or its full traceback.

### Manual check

`uv run --env-file .env python -m mobilidade_sp.olho_vivo` makes one real call and prints the reference time, the number of lines, the number of vehicles and the body size in bytes. It saves nothing.

### New dependency

`httpx`, the HTTP library. It keeps the session cookie between calls and has a built-in way to simulate the API in tests. The known alternative is `requests`, which needs another library for that.

## Grain and key

This issue creates no table. One result of `fetch_positions()` is one snapshot: the last known position of all tracked vehicles at the moment of the call. Two snapshots can repeat the same vehicle position, and removing those repeats is a job for a later module.

## Definition of done

- [ ] `fetch_positions()` logs in, sends the session cookie and returns exactly the bytes that the API produced, after decompression if there is any.
- [ ] A login that returns status 200 with `false` raises `AuthenticationError` after one attempt.
- [ ] After a refused login, the same client logs in again on the next `fetch_positions()`.
- [ ] Each temporary failure in the list is retried, with waits of 1, 2 and 4 seconds, and raises `TemporaryApiError` after 4 attempts.
- [ ] If the API recovers before the last attempt, the data is returned with no error.
- [ ] 403 and 404 raise `PermanentApiError` after one attempt.
- [ ] An expired session leads to one new login and one repeated call. A second 401 raises `AuthenticationError`.
- [ ] An empty list of lines is accepted.
- [ ] Missing or blank settings, a base URL without `https://`, with a path such as `/v2.1` or with an impossible domain raise `ConfigurationError`.
- [ ] With only the domain in the base URL, the login and positions calls go to `/v2.1/Login/Autenticar` and `/v2.1/Posicao`.
- [ ] With all logs at `DEBUG`, the token does not appear in logs, error messages, tracebacks or the `repr` of the settings and the client.
- [ ] The tests use no network, no real token and no real waiting, and the CI job `check` passes.
- [ ] Nathan runs the manual check with his token and sees real numbers.

## Out of scope

- The 2-minute loop, saving files, UTC folders, gap records and the JSON log format (issue 003).
- Two rules that issue 003 must define: how to keep the token out of error details that go beyond the normal traceback, such as local variables and `__context__`, and what happens to the next snapshot when one call takes longer than 2 minutes.
- Docker (issue 004).
- Other API calls: lines, stops and arrival forecasts.
- Full validation of each field and quarantine (Module 7).
