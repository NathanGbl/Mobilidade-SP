# Review questions for Nathan

The reviewer's questions and open points, collected to be answered later. Answer in any order. The questions have no answers here on purpose.

## Issue 002: Olho Vivo client

Files: `src/mobilidade_sp/olho_vivo.py` and `tests/test_olho_vivo.py`.

1. **Empty list.** The API returns an empty list at 14:00 on a working day. What does the client do, and who in the project should notice that something is strange?
2. **Version turned off.** SPTrans turns off `v2.1` and opens a new version. Which error comes out on the next call, and after how many attempts? Why may changing only `API_VERSION` not be enough?
3. **Log protection.** How does the client keep the token out of the library logs during a login?

## Issue 003: collection loop

Files: `src/mobilidade_sp/collector.py`, `src/mobilidade_sp/raw_storage.py` and `src/mobilidade_sp/json_logs.py`.

### Questions

1. **Prediction.** The collector saves 02:04 and is then stopped. It starts again at 02:11, and the first call takes 5 minutes and works. Which snapshot files exist at 02:19? How many lines are in `gaps.jsonl`, and with which reasons and `missed_snapshots`? Use `_record_time_stopped` and `_skip_late_times` in `collector.py`.
2. **Decision.** In `raw_storage.py`, `save_snapshot` writes to a `.tmp` file and then renames it. Why not write directly to the final name? What would `last_planned_at` believe after a crash in the middle?
3. **Decision.** At the end of the loop in `Collector.run`, the code adds `INTERVAL` to the last planned time. Why does it not call `first_planned_time_after(self._now())` again? Describe one case where the result would be different.
4. **Failure.** The disk is full for 10 minutes, so neither the snapshot nor the gap can be written. Then there is space again, and the collector never stopped. Where can you still find the reason for the missing times? Will a later restart create a gap for them?
5. **Failure.** You start a second collector on the same folder by mistake. What happens when both reach 02:06? Which protection in `save_snapshot` is not enough in that case, and why?

### Open points to decide

1. **Important: the name of a file can be minutes away from the time of its data.** See `Collector.run` and `Collector._save`.
   - Hint: in a call for 02:04, three attempts reach the time limit and the fourth works at 02:06:09. Which name does the file get? When does the next snapshot start? If you open only the `.json.gz` file, how would you know this happened? Check which times the API body already has.
   - Why it matters: two files that look 2 minutes apart can hold positions taken seconds apart. Decide before the collector runs for weeks.
   - Look up: event time and processing time.
2. **Important: stopping can take many minutes when the API is slow.** See `StopRequest` and `Collector.run`, with `_with_retries` in `olho_vivo.py`.
   - Hint: count the attempts and waits in one `fetch_positions` when the session expires and everything is slow. What happens if `SIGTERM` arrives in the first second?
   - Why it matters: Docker waits 10 seconds by default and then kills the process. Issue 004 proposes a choice.
   - Look up: `docker stop` grace period, graceful shutdown.
3. **Optional: after the machine sleeps, one more snapshot can be lost.** See `StopRequest.wait` and `Collector._stopped_before`.
   - Hint: `wait` is asked for about 2 minutes, and after 5 seconds the laptop sleeps for one hour. When it wakes, what does the variable `seconds` still hold?
   - Look up: monotonic clock and wall clock, and what each one does during suspend.
4. **Optional: the cleanup after a failed write has no test.** See the `finally` block of `RawStorage.save_snapshot`.
   - Hint: the reviewer removed the cleanup, and all the tests still passed. Which existing test already creates the right situation but does not look at the whole folder?
   - Look up: mutation testing.

## Issue 004: container

Files: `Dockerfile`, `.dockerignore`, `compose.yaml` and `.github/workflows/ci.yml`.

### Questions

1. **Prediction.** You change one line in `collector.py` and run `docker compose up -d --build`. Which steps of the `Dockerfile` run again, and which come from the cache? What changes if you add a library to `pyproject.toml` instead?
2. **Decision.** The `Dockerfile` has two stages that start from the same Python image. Why not use only one? What would be in the final image that is not there now?
3. **Decision.** `.dockerignore` refuses everything and then accepts a short list. The more common way is to list what to refuse. Which mistake does each way allow when someone adds a new file with a secret?
4. **Failure.** You forget to create `.env` and run `docker compose up -d`. Then you create it, but leave the token empty, and run the command again. What happens each time? Which one makes Docker try again and again?
5. **Failure.** Someone deletes the whole `data/` folder and runs `docker compose up -d`. What happens, and which lines of `compose.yaml` decide it? Why is that better than the default of Docker?

### Open points to decide

1. **Important: a refused token is tried every 2 minutes.** See `restart:` in `compose.yaml` and decision 1 of the issue.
   - Hint: the token is refused at 02:00, 02:02 and 02:04, and Docker starts the program again in less than a second. Write the list of logins until 02:20. Is the limit of 3 still a limit?
   - Look up: Docker restart policies.
2. **Important: the container can be "Up" and save nothing.** See `compose.yaml`.
   - Hint: what does "Up" prove? Which failures look the same from outside?
   - Look up: Docker `HEALTHCHECK`. An alert is planned for Module 7.
3. **Optional: the CI does not test `compose.yaml`.**
   - Hint: imagine a wrong `target` in the volume, `restart` removed, and the `USER` line deleted from the `Dockerfile`. Which ones make the CI fail?
4. **Optional: the container receives every variable of `.env`.**
   - Hint: which secrets may enter this file in later modules?
   - Look up: principle of least privilege.

## Issue 005: positions in Parquet

Files: `src/mobilidade_sp/positions_parquet.py` and `write_complete_file` in `src/mobilidade_sp/raw_storage.py`.

### Questions

1. **Prediction.** An hour has 30 snapshots. One vehicle is in all of them, always on the same line, but it sent a new `ta` only 12 times. One of the other 18 times, its `p` was null. What does this vehicle add to `rows_read`, `rows_invalid`, `rows_repeated` and `rows_written` in `HourResult`? Can the answer change depending on which snapshot had the null?
2. **Prediction.** A vehicle sends a position at 02:57:50 and then loses its signal. The API repeats that position in the snapshots of 02:58, 03:00 and 03:02. How many rows exist in all the Parquet files, and in which folders? In Module 3, which columns will the silver layer use to keep only one, and will Spark need a shuffle for it?
3. **Decision.** The folder uses the planned time and not `captured_at`. Imagine the opposite choice. To process one raw hour again, which Parquet files would you need to open, and what would happen to the rows that came from other raw hours?
4. **Decision.** `SCHEMA` is written by hand, although `pyarrow` can find the types alone. Describe one hour where the automatic types would be different. What would you see later, when Spark reads many of these files together?
5. **Failure.** You convert seven days. The disk becomes full while hour 05 of the third day is being written. What is in the folder of that hour, what happens to the next hours, and what is the exit code? After you free some space, which command do you run, and why is it safe? Use `write_complete_file` and `convert_days`.

### Open points to decide

1. **Important: a reading problem can replace a good file with a much smaller one.** See `if snapshots_read > 0` in `convert_hour`.
   - Hint: an hour with 30 good snapshots gave 300 rows. With 29 of them unreadable, the new file had 10 rows. With all 30 unreadable, the older file stayed. Is "I cannot read it now" the same as "it is damaged"?
   - Look up: transient and permanent errors, write-audit-publish.
2. **Important, before the upload to Databricks: what happens to an hour that was already loaded and is converted again?**
   - Hint: the path is the same and the content is new. What does the loading tool do with a path that it already knows? If you force it, what happens to the old rows?
   - Look up: how `COPY INTO` and Auto Loader treat a changed file, `replaceWhere`, `MERGE`.
3. **Important: the output does not show that an hour is incomplete.** See `_log_result` and `convert_days`.
   - Hint: a full hour has 30 planned times. Run the command at 02:31 for the current day. How is the file of hour 02 different from a complete one? What does the command say about a day with no snapshots?
   - Look up: data completeness, late-arriving data.
4. **Important, with real data: do `destination_sign` and `origin_sign` say the truth?** See `lt0` and `lt1` in `snapshot_to_rows`.
   - Hint: find a `line_code` that appears with `direction` 1 and 2. Do the two signs change places? If not, can "destination" be true for both?
5. **Optional: strange values in the key.** See decisions 6 to 8 of the issue.

## Issue 006: GTFS versions

File: `src/mobilidade_sp/gtfs_load.py`.

### Questions

1. **Prediction.** `stop_times.txt` has one header, 250,000 rows and three lines with no characters. In `convert_table`, how many batches are written, and how many rows does the last one have? What number does `rows_by_table` show? If the very last row has one value too many, which files exist after the command ends?
2. **Prediction.** In Module 3 you join one day of positions with `trips`, and `trips` has three stored versions. You join only on the line, and forget `valid_from`. What happens to the number of rows, and would any error appear?
3. **Decision.** `find_same_version` compares the bytes of the two ZIPs, not the rows of the tables. Describe a case where SPTrans publishes the same schedule and the command still creates a new version. What would that do to the history of each line in Module 4? What would be harder if the code compared the rows?
4. **Decision.** The end of a version is not stored. Which files would need to change if it were stored, and which item of the definition of done would that break?
5. **Failure.** The disk becomes full after the ZIP and two tables are written. What does the next command answer if you run it with the same file and the same date? And with the same file and a later date? In the second case, does the message "Nothing to do" tell you that tables are missing?

### Open points to decide

1. **Important, before the second version: the order of the loads changes the history.** See `find_same_version`.
   - Hint: A and B are different schedules. Load A on 2 January, A on 1 February, then B on 15 January. Then do the same in order of date: A, B, A. Write the stored versions in each case. Which schedule is used for 10 February?
   - Look up: late-arriving data, backfill.
2. **Important, before the second version: a wrong date has no way out.** See the "Nothing to do" message in `load_version`.
   - Hint: the schedule starts on 10 January, but you typed 2 January. You load the same file again with the right date. What does the command answer, and which schedule do the positions of 5 January get? Is it the same if you typed a date that is too late?
   - Look up: correcting an immutable record, runbook.
3. **Important, before the silver layer: the Parquet files alone do not say which versions exist.** See `write_tables`.
   - Hint: the January version has `frequencies`, and the February one does not. Someone looks in `frequencies` for the version of 15 February. Which one do they get?
   - Look up: as-of join, and a table that lists the versions.
4. **Important, before the upload: a column name can pass here and fail in Spark.** See `read_header`.
   - Hint: think of `stop_id` with `Stop_ID`, `a b`, and a column named `valid_from`. First look at the real header names.
   - Look up: `spark.sql.caseSensitive`, Delta column mapping, `mergeSchema`.
5. **Important, before the silver layer: the day of a position may not be the day of its trip.**
   - Hint: a new version starts on 1 February. A bus is seen at 01:10 on that day, on a trip with the time `25:10:00`. On which day did the trip start, and which version has it?
   - Look up: service day in the GTFS specification.
