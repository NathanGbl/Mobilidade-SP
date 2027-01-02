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
