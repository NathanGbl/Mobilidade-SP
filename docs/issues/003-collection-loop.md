# 003: Collection loop

Module 1, issue 3 of 4. Status: **started on 2027-01-02 without a separate approval**, because Nathan asked to continue and review later. The section "Decisions to confirm" lists the choices he has not confirmed.

## Goal

The platform saves the position of every bus every 2 minutes, and each missing snapshot has a written reason. People who use the data later can tell "there were no buses" from "we were not collecting".

## Contract

### Planned times

- The interval is 2 minutes. Planned times are the even minutes of the UTC clock, with zero seconds: 02:04:00, 02:06:00.
- The first planned time is the first one after the program starts. A start exactly on a planned time uses the next one. Each planned time is later than the one before, even if the clock of the machine goes back.
- A snapshot starts at most 10 seconds after its planned time. If the loop arrives later than that, for example because the previous call took too long or the machine was asleep, the planned time is missed. The loop never starts it late.

### Raw files: `mobilidade_sp.raw_storage`

`RawStorage(root: Path)`

| Method | Behavior |
| --- | --- |
| `save_snapshot(planned_at: datetime, body: bytes) -> Path` | writes the body with gzip and returns the path of the file |
| `record_gap(gap: Gap) -> None` | adds one line to the gap file |
| `last_planned_at() -> datetime \| None` | the latest planned time with a snapshot or a gap. `None` if there is none |

- **Snapshot path:** `{root}/posicoes/date=2027-01-01/hour=02/20270101T020600Z.json.gz`. Date, hour and name come from the planned time, in UTC.
- Decompressing the file gives exactly the bytes of the API.
- The file appears complete or not at all: a crash in the middle never leaves a broken file with the final name. Temporary files left by a crash are ignored.
- An existing snapshot is never overwritten: `FileExistsError`.
- **Gap path:** `{root}/gaps/date=2027-01-01/gaps.jsonl`, one JSON object per line. The date is that of `first_planned_at`.
- `last_planned_at()` ignores a gap line cut by a crash.
- A `datetime` without a time zone is refused with `ValueError`. One in another time zone is converted to UTC.

`Gap` is an immutable object with these fields, which are also the fields of the JSON line:

| Field | Type | Meaning |
| --- | --- | --- |
| `first_planned_at` | UTC time, such as `2027-01-01T02:06:00Z` | first missed time |
| `last_planned_at` | UTC time | last missed time, equal to the first when only one was missed |
| `missed_snapshots` | integer | how many planned times were missed |
| `reason` | text | one of the values below |
| `error_type` | text or null | class of the error, such as `TemporaryApiError`. Null for `late` and `collector_stopped` |
| `recorded_at` | UTC time | when the line was written |

| `reason` | When |
| --- | --- |
| `api_error` | `TemporaryApiError` or `PermanentApiError` |
| `authentication_error` | `AuthenticationError` |
| `storage_error` | the snapshot could not be written (`OSError`) |
| `late` | the loop arrived more than 10 seconds after the planned time. Planned times missed in a row make one gap |
| `collector_stopped` | planned times between the last one in the storage and the first one of this run. Written once, when the program starts |

### Loop: `mobilidade_sp.collector`

```python
Collector(
    fetch: Callable[[], bytes],
    storage: RawStorage,
    *,
    now: Callable[[], datetime],
    wait: Callable[[float], bool],
)
```

- `now` returns the current time with a time zone. `wait(seconds)` waits and returns `True` if the program was asked to stop, like `threading.Event.wait`. Both exist so that tests need no real clock.
- `run() -> None` collects until it is asked to stop.
- After an API or storage error, it records the gap and continues at the next planned time. Each failed snapshot has its own gap. The third refused token has one too.
- After `AuthenticationError` on 3 planned times in a row, it raises that error. Any other result between them starts the count again.
- If a gap cannot be written, it logs an `ERROR` with the fields of the gap and continues.
- An error that is not in this list is a bug: it is not hidden and ends the program.

### Time limit of a call: `mobilidade_sp.olho_vivo`

- Each attempt, for login and for positions, lasts at most 30 seconds in total, from the start of the call to the last byte of the body. This is an addition to issue 002, where the 10 seconds limit only each wait for data, so a server that sends one byte per second could hold the collector forever.
- The limit is checked each time data arrives, so an attempt can end up to 10 seconds after it. It ends as a temporary failure and follows the same retry rules, and its `reason` says that the time limit was reached.

### Command

`uv run --env-file .env python -m mobilidade_sp.collector`

- Uses one `OlhoVivoClient` for the whole run.
- `RAW_DATA_DIR` is the root folder. The default is `data/raw`.
- `SIGTERM` and `SIGINT` (Ctrl+C) stop it with exit code 0. A snapshot that is running finishes first.
- Wrong settings, or a token refused 3 times, end it with exit code 1 and an `ERROR` log.

### Logs: `mobilidade_sp.json_logs`

`configure_logging(stream: TextIO) -> None` makes every log record one JSON object per line, at level `INFO` and above.

- Always present: `timestamp` (UTC), `level`, `logger` and `message`. The fields of `extra` are added with their own names. A value that JSON does not support becomes text.
- An error with a traceback has it in the field `traceback`, in the standard Python format.
- **The token never appears.** The formatter never writes local variables, nor the hidden error behind a `raise ... from None`. Code that raises an error must not put the token in its message: the formatter does not search for it.
- `duration_seconds` is the time of the API call, including its retries.
- Each saved snapshot creates one `INFO` record with `planned_at`, `vehicles`, `body_bytes`, `file_bytes` and `duration_seconds`. `vehicles` is null if the body has an unexpected shape, and the snapshot is saved anyway.
- Each gap creates one `ERROR` record with the fields of the gap. For `late` and `collector_stopped` the level is `WARNING`.

### Project

Add the `DTZ` rules to `ruff`. They refuse dates without a time zone.

## Grain and key

- **Snapshot file:** one answer of the API for one planned time. Key: the planned time in UTC.
- **Gap line:** one sequence of planned times missed for the same reason. Key: `first_planned_at`.

Each planned time since the first run is in a snapshot or in a gap, except when the gap itself could not be written. If the same planned time is in both, the snapshot wins: it can happen when the clock of the machine was wrong.

## Definition of done

- [ ] Each planned time makes one file in the right UTC folder, also at midnight UTC.
- [ ] Decompressed files are identical to the bytes of the API.
- [ ] A failure while writing leaves no file with the final name, and an existing file is not overwritten.
- [ ] Each reason in the table creates the right gap, and the loop continues.
- [ ] Three refused tokens in a row stop the program with exit code 1. Two do not.
- [ ] A call longer than 2 minutes creates a `late` gap, and the next snapshot starts at a normal planned time.
- [ ] An answer that arrives very slowly ends after the time limit, is retried, and never holds the collector forever.
- [ ] After a restart, the time without collection is one `collector_stopped` gap.
- [ ] An empty list of lines is saved as a normal snapshot with 0 vehicles.
- [ ] `SIGTERM` stops the real program with exit code 0.
- [ ] Every log line is valid JSON, and the token is in none of them, including errors with a traceback.
- [ ] The tests use no network, no real token and no real waiting, and the CI job `check` passes.
- [ ] The README explains how to run the collector and where the files are.
- [ ] Nathan runs the collector for some minutes with his token, and we measure the size of the compressed files.

## Decisions to confirm

1. Only a refused token stops the loop, after 3 planned times in a row.
2. A late planned time is skipped and recorded. It does not start late, except for a tolerance of 10 seconds.
3. An empty list is saved as normal data. Strange values are a job for Module 7.
4. Alerts are an `ERROR` log and an exit code for now. Real alerts come in Module 7.
5. Folders and file names use the planned time in UTC. The snapshot of 23:06 on December 31 in São Paulo is in the folder of January 1.

6. Each attempt of a call has a total limit of 30 seconds.
7. A snapshot wins over a gap with the same planned time.

## Known limits

- **Wrong clock.** The loop trusts the clock of the machine. If the clock goes back, the loop waits until it reaches the next planned time again, without a gap. If a file has a date in the future, `collector_stopped` gaps are not written until that date.
- **Slow headers.** The 30 seconds are checked while the body arrives. A server that sends its headers one byte at a time is not stopped.
- **Damaged folder.** A complete gap line without the expected fields, or a file with another name pattern in an hour folder, stops the program at the start with an `ERROR`, until a person fixes it.

## Out of scope

- Docker and automatic restart (issue 004).
- Parquet, removing repeats and the Databricks tables (Module 2).
- Two collectors writing in the same folder.
- Deleting or moving old files.
