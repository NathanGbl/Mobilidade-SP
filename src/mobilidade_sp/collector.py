"""Collector: saves the position of every bus every 2 minutes."""

import json
import logging
import os
import signal
import sys
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import FrameType

from mobilidade_sp.json_logs import configure_logging
from mobilidade_sp.olho_vivo import (
    AuthenticationError,
    OlhoVivoClient,
    PermanentApiError,
    TemporaryApiError,
)
from mobilidade_sp.raw_storage import Gap, GapReason, RawStorage, format_utc
from mobilidade_sp.settings import ConfigurationError, load_settings

# Not __name__: it is "__main__" when this file runs as a program.
logger = logging.getLogger("mobilidade_sp.collector")

# It must divide 60, so that the planned times are the same in every hour.
INTERVAL_MINUTES = 2
INTERVAL = timedelta(minutes=INTERVAL_MINUTES)
START_TOLERANCE = timedelta(seconds=10)
MAX_REFUSED_TOKENS_IN_A_ROW = 3

RAW_DATA_DIR_VARIABLE = "RAW_DATA_DIR"
DEFAULT_RAW_DATA_DIR = "data/raw"

# The longest time that the program takes to notice a signal while it waits.
MAX_SLEEP_SECONDS = 1


def first_planned_time_after(moment: datetime) -> datetime:
    """Return the next even minute of the UTC clock, never `moment` itself."""
    moment = moment.astimezone(UTC)
    even_minute = moment.minute - moment.minute % INTERVAL_MINUTES
    return moment.replace(minute=even_minute, second=0, microsecond=0) + INTERVAL


class Collector:
    """Makes one snapshot or one gap for each planned time."""

    def __init__(
        self,
        fetch: Callable[[], bytes],
        storage: RawStorage,
        *,
        now: Callable[[], datetime],
        wait: Callable[[float], bool],
    ) -> None:
        self._fetch = fetch
        self._storage = storage
        self._now = now
        self._wait = wait

    def run(self) -> None:
        """Collect until the program is asked to stop."""
        planned_at = first_planned_time_after(self._now())
        self._record_time_stopped(planned_at)
        refused_in_a_row = 0

        while not self._stopped_before(planned_at):
            next_on_time = self._skip_late_times(planned_at)
            if next_on_time != planned_at:
                planned_at = next_on_time
                refused_in_a_row = 0
                # The new time can be in the future, so go back to the wait.
                continue

            started = time.monotonic()
            try:
                body = self._fetch()
            except AuthenticationError as error:
                self._record_failure(planned_at, "authentication_error", error)
                refused_in_a_row += 1
                if refused_in_a_row == MAX_REFUSED_TOKENS_IN_A_ROW:
                    raise
            except (TemporaryApiError, PermanentApiError) as error:
                self._record_failure(planned_at, "api_error", error)
                refused_in_a_row = 0
            else:
                self._save(planned_at, body, time.monotonic() - started)
                refused_in_a_row = 0

            # Adding to the last planned time, instead of reading the clock again,
            # never repeats a time if the clock goes back.
            planned_at += INTERVAL

    def _stopped_before(self, planned_at: datetime) -> bool:
        """Wait for the planned time. Return True if asked to stop before it."""
        while True:
            seconds = (planned_at - self._now()).total_seconds()
            # With zero seconds this does not wait, but it still sees a request to stop
            # that came during the last call.
            if self._wait(max(seconds, 0)):
                return True
            # The clock can change during the wait, so it is read again.
            if self._now() >= planned_at:
                return False

    def _skip_late_times(self, planned_at: datetime) -> datetime:
        """Return the first planned time that can still start, and record the others."""
        now = self._now()
        next_on_time = planned_at
        while now > next_on_time + START_TOLERANCE:
            next_on_time += INTERVAL
        if next_on_time != planned_at:
            self._record_gap(planned_at, next_on_time - INTERVAL, "late")
        return next_on_time

    def _record_time_stopped(self, first_of_this_run: datetime) -> None:
        last_in_storage = self._storage.last_planned_at()
        if last_in_storage is None:
            return
        first_missed = last_in_storage + INTERVAL
        last_missed = first_of_this_run - INTERVAL
        if first_missed <= last_missed:
            self._record_gap(first_missed, last_missed, "collector_stopped")

    def _save(self, planned_at: datetime, body: bytes, duration_seconds: float) -> None:
        try:
            path = self._storage.save_snapshot(planned_at, body)
            file_bytes = path.stat().st_size
        except OSError as error:
            self._record_failure(planned_at, "storage_error", error)
            return
        # Counted only after the file is safe, because the count is just for the log.
        logger.info(
            "Snapshot saved",
            extra={
                "planned_at": format_utc(planned_at),
                "vehicles": _count_vehicles(body),
                "body_bytes": len(body),
                "file_bytes": file_bytes,
                "duration_seconds": round(duration_seconds, 3),
            },
        )

    def _record_failure(
        self, planned_at: datetime, reason: GapReason, error: Exception
    ) -> None:
        self._record_gap(planned_at, planned_at, reason, error)

    def _record_gap(
        self,
        first: datetime,
        last: datetime,
        reason: GapReason,
        error: Exception | None = None,
    ) -> None:
        gap = Gap(
            first_planned_at=first,
            last_planned_at=last,
            missed_snapshots=(last - first) // INTERVAL + 1,
            reason=reason,
            error_type=type(error).__name__ if error else None,
            recorded_at=self._now(),
        )
        # Logged before the file: if the disk fails, the reason is already in the logs.
        if error:
            logger.error("Snapshot missed: %s", error, extra=gap.to_fields())
        else:
            logger.warning("Snapshots missed: %s", reason, extra=gap.to_fields())
        try:
            self._storage.record_gap(gap)
        except OSError as storage_error:
            logger.error(
                "The gap could not be written in the gap file: %s",
                storage_error,
                extra=gap.to_fields(),
            )


def _count_vehicles(body: bytes) -> int | None:
    """Return None if the body does not have the expected shape."""
    try:
        lines = json.loads(body)["l"]
        vehicles_by_line = [line["vs"] for line in lines]
    except (ValueError, RecursionError, KeyError, TypeError):
        # The same errors as in olho_vivo.py: not JSON, too many levels, or a field
        # that is missing or has another type.
        return None
    # A text and a dictionary also have a length, but it is not a number of vehicles.
    if not all(isinstance(value, list) for value in [lines, *vehicles_by_line]):
        return None
    return sum(len(vehicles) for vehicles in vehicles_by_line)


class StopRequest:
    """Remembers that a signal asked the program to stop."""

    def __init__(self) -> None:
        self._received = False

    def handle_signal(self, signal_number: int, frame: FrameType | None) -> None:
        # Only a simple flag. The handler interrupts the main thread at any point, also
        # inside threading.Event.wait, which holds a lock that Event.set needs. Calling
        # set() here could block the program forever.
        self._received = True

    def wait(self, seconds: float) -> bool:
        """Wait, and return True if asked to stop, like threading.Event.wait."""
        # A signal does not end time.sleep, so the wait is made of short sleeps.
        while seconds > 0 and not self._received:
            sleep_seconds = min(seconds, MAX_SLEEP_SECONDS)
            time.sleep(sleep_seconds)
            seconds -= sleep_seconds
        return self._received


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _raw_data_folder(environ: Mapping[str, str]) -> Path:
    return Path(environ.get(RAW_DATA_DIR_VARIABLE, "").strip() or DEFAULT_RAW_DATA_DIR)


def main() -> None:
    """Collect until SIGTERM or SIGINT (Ctrl+C), and then end with exit code 0."""
    configure_logging(sys.stdout)
    stop_request = StopRequest()
    signal.signal(signal.SIGTERM, stop_request.handle_signal)
    signal.signal(signal.SIGINT, stop_request.handle_signal)

    try:
        settings = load_settings(os.environ)
        storage = RawStorage(_raw_data_folder(os.environ))
        with OlhoVivoClient(settings) as client:
            collector = Collector(
                client.fetch_positions, storage, now=_utc_now, wait=stop_request.wait
            )
            collector.run()
    except (ConfigurationError, AuthenticationError) as error:
        logger.error("The collector ends: %s", error)
        sys.exit(1)
    except Exception:
        # A bug. Python would also end the program, but its traceback is not JSON.
        logger.exception("The collector ends because of an unexpected error")
        sys.exit(1)


if __name__ == "__main__":
    main()
