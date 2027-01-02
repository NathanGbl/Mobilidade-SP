# 005: Positions in Parquet

Module 2, issue 1. Status: **started on 2027-01-02 without a separate approval**, because Nathan asked to continue and review later. Built on top of issue 004.

## Goal

The raw snapshots become one table that is fast to read, with one row per position and no repeats. Any hour can be processed again without creating duplicates. This is the file that later goes to Databricks.

## Contract

### Command

`uv run python -m mobilidade_sp.positions_parquet --date 2027-01-01 [--end-date 2027-01-07]`

- Dates are UTC dates, the same as in the folders of the raw files. `--end-date` is included in the interval. Without it, only `--date` is processed.
- Reads from `RAW_DATA_DIR` (default `data/raw`) and writes in `PARQUET_DATA_DIR` (default `data/parquet`). It needs no token.
- Processes every hour that has raw snapshots, in order of time. An hour without them is skipped and nothing is written for it.
- Exit code 0 if everything was read. Exit code 1 if some snapshot or hour failed: the others are still processed. Exit code 2 for wrong arguments, such as an end before the start.
- Logs use the JSON format of issue 003.

### Function: `mobilidade_sp.positions_parquet`

`convert_hour(raw_root: Path, parquet_root: Path, hour: datetime) -> HourResult`

- `hour` has a time zone and is the start of an hour, or it raises `ValueError`.
- Returns an immutable `HourResult` with `path` (or null when the hour has no snapshots), `snapshots_read`, `snapshots_failed`, `rows_read`, `rows_invalid`, `rows_repeated` and `rows_written`. `rows_read = rows_invalid + rows_repeated + rows_written`.
- Each hour creates one `INFO` record with these numbers.

### File

`{root}/posicoes/date=2027-01-01/hour=02/posicoes.parquet`

- The hour is that of the **planned time** of the snapshot, as in the raw folder. `date` and `hour` are only in the path, not inside the file.
- Processing again replaces the file of that hour completely. The new file appears complete or not at all.
- Compression is `zstd`. Rows are sorted by `line_id`, `vehicle_id` and `captured_at`, so the same input gives the same content.

| Column | Type | From | Can be null |
| --- | --- | --- | --- |
| `vehicle_id` | int64 | `p`, a number or a text with only digits | no |
| `captured_at` | timestamp, microseconds, UTC | `ta` | no |
| `line_id` | int64 | `cl`, with the same rule as `p` | no |
| `line_code` | string | `c` | yes |
| `direction` | int32 | `sl` | yes |
| `destination_sign` | string | `lt0` | yes |
| `origin_sign` | string | `lt1` | yes |
| `accessible` | boolean | `a` | yes |
| `latitude` | float64 | `py` | yes |
| `longitude` | float64 | `px` | yes |
| `api_reference_time` | string | `hr` | yes |
| `planned_at` | timestamp, microseconds, UTC | name of the raw file | no |
| `source_file` | string | path of the raw file, relative to the raw folder, with `/` | no |

### Rules

- **Repeated position:** the same `vehicle_id`, `captured_at` and `line_id` in the same hour. The one with the earliest `planned_at` stays. Inside one snapshot, the first one in the file stays.
- **Invalid position:** one that is not an object, or without a valid value for `vehicle_id`, `captured_at` or `line_id`. A time without a zone is not valid, and one in another zone is converted to UTC. It is not written, and it is counted. Each hour with invalid positions creates one `WARNING`.
- A wrong type in any other column becomes null. The row stays.
- **Snapshot that cannot be read** (damaged gzip, invalid JSON, no list of lines, or a line without its list of vehicles): an `ERROR` with the file name, and the other snapshots of the hour are processed.
- A snapshot with no vehicles is valid. An hour with only empty snapshots gives a file with the columns and zero rows.
- If all the snapshots of an hour fail, no file is written, an older file of that hour stays, and `path` is null.
- `snapshots_read` does not count the failed ones. An hour without snapshots creates no `INFO` record.
- If the raw folder does not exist, the command ends with exit code 1 and an `ERROR`.
- If a snapshot is damaged after its hour was processed, processing again writes a file without its rows.
- Temporary files, files with a time of another hour and files with other names in the raw folder are ignored.
- The raw files are never changed.

### New dependency

`pyarrow`, the reference library for Parquet in Python. It writes the exact types above. DuckDB and Polars were the alternatives: DuckDB arrives in Module 4, where its SQL is needed.

The collector does not use `pyarrow`, so its container image must not contain it. After `uv sync --locked`, the command and the tests still work on the machine and in the CI.

## Grain and key

One row is one position of one vehicle on one line, as first seen in that hour. Key inside a file: `vehicle_id`, `captured_at`, `line_id`. The same position can still appear in two hours, when a vehicle stops sending near the change of hour. The silver layer (Module 3) removes those.

## Definition of done

- [ ] A test proves that processing the same hour twice does not change the rows.
- [ ] A new snapshot in an hour already processed appears after processing it again.
- [ ] One command processes an interval of days.
- [ ] The columns and types are exactly those of the table, also in an hour with zero rows.
- [ ] Repeated and invalid positions follow the rules, and the numbers of `HourResult` add up.
- [ ] A damaged snapshot does not stop the others, and the exit code is 1.
- [ ] A failure while writing leaves the older file untouched.
- [ ] The rows of the Parquet file match the positions of the raw files, in a comparison that does not use the code of this issue.
- [ ] The README explains the command and the columns, and shows how to compare the size of the JSON and Parquet files.
- [ ] The image of the collector does not contain `pyarrow`, and the collector still starts in it.
- [ ] The CI job `check` passes.

## Decisions to confirm

1. Repeated positions are removed inside each hour only. Across hours, it is a job for silver.
2. Positions without a vehicle, time or line are counted and left out. The quarantine comes in Module 7, and the raw file always keeps them.
3. Coordinates outside São Paulo stay. The silver layer refuses them.
4. Folders use the planned time, not `captured_at`. So one raw folder always gives one Parquet folder, and processing again is simple.

5. If some snapshots of an hour cannot be read, the new file replaces the older one without their rows, even if the problem is temporary. The exit code is 1, and processing again after the problem is solved brings the rows back.
6. A coordinate that is `NaN`, infinite or too large becomes null, and so does a text that cannot be written in UTF-8. An id such as `11000.0` is invalid. A negative number as an id is accepted.
7. A strange `captured_at`, such as a time in 1970 or 2099, stays. The silver layer refuses it.
8. Two positions with the same key and different coordinates count as repeated, and the first one stays.

## Out of scope

- GTFS (issue 006).
- The upload to Databricks and the bronze tables.
- Running it automatically (Module 5).
