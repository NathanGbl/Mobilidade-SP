"""Files with the raw snapshots of the API, and with the reason of each missing one."""

import gzip
import json
import logging
import os
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

# The folder of the positions, both for the raw files and for the Parquet files.
POSITIONS = "posicoes"
SNAPSHOT_NAME_FORMAT = "%Y%m%dT%H%M%SZ.json.gz"

GapReason = Literal[
    "api_error",
    "authentication_error",
    "storage_error",
    "late",
    "collector_stopped",
]


@dataclass(frozen=True)
class Gap:
    """Planned times missed in a row for the same reason."""

    first_planned_at: datetime
    last_planned_at: datetime
    missed_snapshots: int
    reason: GapReason
    error_type: str | None
    recorded_at: datetime

    def to_fields(self) -> dict[str, object]:
        """The fields with the times as text, for the gap file and for the logs."""
        return asdict(self) | {
            "first_planned_at": format_utc(self.first_planned_at),
            "last_planned_at": format_utc(self.last_planned_at),
            "recorded_at": format_utc(self.recorded_at),
        }


class RawStorage:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._gaps = root / "gaps"

    def save_snapshot(self, planned_at: datetime, body: bytes) -> Path:
        """Write the body with gzip. Raise FileExistsError if the time has a file."""
        planned_at = to_utc(planned_at)
        folder = positions_folder(self._root, planned_at)
        path = folder / planned_at.strftime(SNAPSHOT_NAME_FORMAT)
        # write_complete_file() overwrites without asking. Checking first is enough
        # because only one collector writes in this folder.
        if path.exists():
            raise FileExistsError(f"the snapshot {path} already exists")

        write_complete_file(path, gzip.compress(body))
        return path

    def record_gap(self, gap: Gap) -> None:
        """Add one line to the gap file of the day of the first missed time."""
        line = json.dumps(gap.to_fields()).encode() + b"\n"
        first_planned_at = to_utc(gap.first_planned_at)
        path = self._gaps / f"date={first_planned_at:%Y-%m-%d}/gaps.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        if _last_line_is_cut(path):
            # Without this line break, the new gap would join the cut line, and both
            # would be lost.
            line = b"\n" + line
        _write_to_disk(path, "ab", line)

    def last_planned_at(self) -> datetime | None:
        """Return the latest planned time that has a snapshot or a gap."""
        times = list(self._gap_ends())
        last_snapshot = self._last_snapshot()
        if last_snapshot is not None:
            times.append(last_snapshot)
        return max(times, default=None)

    def _last_snapshot(self) -> datetime | None:
        # Newest day first, to not list the files of all the other days. A day can be
        # empty if the first write of that day failed.
        for day in sorted((self._root / POSITIONS).glob("date=*"), reverse=True):
            # This pattern does not match the temporary files, which end with .tmp.
            names = [path.name for path in day.glob("hour=*/*.json.gz")]
            if names:
                # The names start with the year and end with the second, so the order
                # of the text is the order of time.
                return datetime.strptime(max(names), SNAPSHOT_NAME_FORMAT).replace(
                    tzinfo=UTC
                )
        return None

    def _gap_ends(self) -> Iterator[datetime]:
        for path in self._gaps.glob("date=*/gaps.jsonl"):
            for line in path.read_text("utf-8").splitlines():
                try:
                    fields = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("Ignoring a gap line cut by a crash in %s", path)
                    continue
                yield datetime.fromisoformat(fields["last_planned_at"])


def positions_folder(root: Path, moment: datetime) -> Path:
    """Return the folder of the hour of `moment`, in UTC."""
    moment = to_utc(moment)
    return root / POSITIONS / f"date={moment:%Y-%m-%d}" / f"hour={moment:%H}"


def write_complete_file(path: Path, content: bytes) -> None:
    """Write a file that appears complete or not at all. Replace an older one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # A crash can interrupt a write, but not a rename. So the file only receives its
    # final name when it is complete.
    temporary = path.with_name(path.name + ".tmp")
    try:
        _write_to_disk(temporary, "wb", content)
        temporary.replace(path)
    finally:
        # After an error, such as a full disk, the incomplete file is only a waste of
        # space. After a success it no longer exists.
        temporary.unlink(missing_ok=True)


def format_utc(moment: datetime) -> str:
    """Write a time as in 2027-01-01T02:06:00Z."""
    return to_utc(moment).strftime("%Y-%m-%dT%H:%M:%SZ")


def to_utc(moment: datetime) -> datetime:
    """Convert to UTC. Raise ValueError if the time has no zone."""
    # astimezone() accepts a time without a zone and supposes that it is in the zone of
    # the machine. That would put files in the wrong folder without any error.
    if moment.utcoffset() is None:
        raise ValueError(f"the time {moment} has no time zone")
    return moment.astimezone(UTC)


def _last_line_is_cut(path: Path) -> bool:
    content = path.read_bytes() if path.exists() else b""
    return content != b"" and not content.endswith(b"\n")


def _write_to_disk(path: Path, mode: Literal["wb", "ab"], data: bytes) -> None:
    with path.open(mode) as file:
        file.write(data)
        # The system can keep the data in memory for some seconds. fsync waits for the
        # disk, so that a power cut does not leave an empty file with a final name.
        file.flush()
        os.fsync(file.fileno())
