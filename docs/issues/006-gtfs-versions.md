# 006: GTFS versions

Module 2, issue 2. Status: **started on 2027-01-02 without a separate approval**, because Nathan asked to continue and review later. Built on top of issue 005.

## Goal

The official schedule (GTFS: lines, trips, stops and times) is stored once for each version, next to the older versions. So a position of January can always be compared with the schedule that was valid in January.

## Contract

### Command

`uv run python -m mobilidade_sp.gtfs_load --date 2027-01-02 [--file /path/to/gtfs.zip]`

- `--date` is required. It is the first day when this version is valid, a calendar day in São Paulo. The person who downloads the file gives it. A date in the future is accepted.
- **With `--file`:** stores the ZIP as the version of that date, and then converts it. The original file is not changed.
- **Without `--file`:** converts the stored ZIP of that date again.
- The person downloads the ZIP from the developer area of SPTrans, with a login. The command never uses the network and needs no token.
- Raw files are in `RAW_DATA_DIR` and Parquet files in `PARQUET_DATA_DIR`, with the same defaults as in issue 005.
- Exit code 0 if the version is stored and converted, or if nothing had to change. Exit code 1 for any failure, with an `ERROR` that says what is wrong. Exit code 2 for wrong arguments.
- Logs use the JSON format of issue 003.

### Function: `mobilidade_sp.gtfs_load`

`load_version(raw_root: Path, parquet_root: Path, valid_from: date, zip_path: Path | None = None) -> GtfsResult`

- Returns an immutable `GtfsResult` with `valid_from` (of the version that holds this content), `already_stored` (true if the ZIP was not copied in this call) and `rows_by_table` (name of the table and number of rows; empty if nothing was converted).
- Raises `GtfsError`, with a clear message, for each refusal below.
- A conversion creates one `INFO` record with `valid_from`, `already_stored` and `rows_by_table`.

### Files

- Raw: `{raw_root}/gtfs/valid_from=2027-01-02/gtfs.zip`, with exactly the bytes of the original.
- Parquet: `{parquet_root}/gtfs/{table}/valid_from=2027-01-02/{table}.parquet`, for example `gtfs/routes/valid_from=2027-01-02/routes.parquet`. Compression is `zstd`.
- Every file appears complete or not at all.

### Rules for versions

| Situation, with `--file` | What happens |
| --- | --- |
| No version on that date | It is stored and converted |
| The same bytes are already stored on that date | The ZIP is not copied again. It is converted again |
| Other bytes are already stored on that date | Refused. Nothing changes |
| No version on that date, and the closest earlier version has the same bytes | Nothing is written. An `INFO` says which version already has this content. Exit code 0 |

Without `--file`, a date with no stored version is refused.

A version is valid until the day before the next `valid_from`. This end is not stored, because it changes when a new version arrives.

### Rules for content

- Each file in the root of the ZIP with a name made of lowercase letters and `_`, plus `.txt`, becomes one table. Other files are ignored.
- **Required tables:** `routes`, `trips`, `stops`, `stop_times` and `calendar`, with at least one row each. The others, such as `shapes` and `frequencies`, are converted if they exist, also with zero rows.
- **Every column is text, and can be null.** An empty value becomes null. The names and the order of the columns come from the file, without spaces around the names. Values are not changed: `"0123"` keeps its zero, `"25:10:00"` is a normal time in GTFS, and spaces stay. The rows keep the order of the file.
- The text is UTF-8, with or without BOM. Quotes follow the CSV rules, also with commas or line breaks inside. Lines with no characters are ignored.
- **Refused:** a file that is not a ZIP or is damaged, a missing or empty required table, a text that is not UTF-8, a table with no header, with an empty or repeated column name, a row with more or fewer values than the header, quotes that break the CSV rules or never close, or a value too long for the CSV reader of Python (131,072 characters). Two files with the same name for one table, or a table protected by a password, are also refused. Damage in an ignored file does not matter.
- The message names the table, and the line when there is one. Lines are counted as in the file, with the empty ones. If a value has line breaks, it is the last line of the row.
- A refusal about a date names the date, and one about a file that does not exist names the file.
- The whole content is checked before anything is written. A refused ZIP is not stored and creates no Parquet file.
- If a write fails in the middle, running the command again without `--file` or with the same file completes the version. Until then, loading the same bytes on a later date writes nothing, and the `INFO` names the date of the version to complete.

## Grain and key

One row is one line of the original file, in one version. The key is the key of that table in the GTFS specification plus `valid_from`, for example `route_id` and `valid_from` in `routes`. This issue does not check that keys are unique.

## Definition of done

- [ ] A new version does not change any file of an older one.
- [ ] Loading the same file twice on the same date gives the same rows and no new version.
- [ ] Other content on a date that already exists is refused, and nothing changes.
- [ ] `--date` alone converts a stored version again.
- [ ] Each rule for versions and for content has a test.
- [ ] The number of rows and the values match a separate reading of the ZIP.
- [ ] A refused ZIP leaves no new file.
- [ ] The image of the collector still has no `pyarrow`.
- [ ] The README explains how to download the file, the command, the folders and how to find the version of a given day.
- [ ] Nathan loads the real GTFS of SPTrans with the command and sends the `INFO` line.
- [ ] The CI job `check` passes.

## Decisions to confirm

1. **A person downloads the ZIP.** The site asks for a login. A direct address answered without one on 2027-01-02, but using it may go against the rules of the site. Automatic download waits for Nathan's decision.
2. **A person gives the validity date.** The specification has dates inside the files, but `feed_info` is optional and the dates of `calendar` describe the services, not the version. We have not seen the real file yet. After the first real load we can check if a date inside it is reliable.
3. **Every column is text.** This layer keeps what SPTrans published. The silver layer (Module 3) chooses the types.
4. A single bad row refuses the whole version, because part of a schedule would give wrong comparisons later.

## Known limits

Decide the first two before the second version is loaded.

- **The order of the loads matters.** Versions are compared only when they arrive. If an older version arrives late, the result can be different from loading them in order of date.
- **There is no command to correct a wrong date.** Loading the same file with a later date answers "Nothing to do", and the wrong date stays.
- **The Parquet files do not list the versions.** A table that is missing in a version has no folder for it, so a search in that table alone can find an older version. Only the raw folders have the full list.
- **Column names are kept as published.** Names that Spark or Delta refuse would only fail later.
- **A trip that passes midnight** belongs to the day when it started, which can have another version than the calendar day of the position.

## Out of scope

- Automatic download, and a check for new versions.
- Checks between tables, such as a trip with no route (Module 7).
- The upload to Databricks and the bronze tables.
- `dim_linha` and its history (Module 4).
