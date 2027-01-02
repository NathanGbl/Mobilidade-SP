"""Small GTFS files with invented data, for the tests of issue 006."""

import io
import zipfile
from pathlib import Path

# The smallest GTFS that the issue accepts: the five required tables, with one row each.
MINIMAL = {
    "routes": "route_id,route_short_name\nR1,1000-10\n",
    "trips": "route_id,service_id,trip_id\nR1,USD,T1\n",
    "stops": "stop_id,stop_name\nS1,First stop\n",
    "stop_times": "trip_id,arrival_time,stop_id,stop_sequence\nT1,05:00:00,S1,1\n",
    "calendar": "service_id,monday,start_date,end_date\nUSD,1,20270101,20271231\n",
}
MINIMAL_ROWS = dict.fromkeys(MINIMAL, 1)


def zip_files(
    files: dict[str, str | bytes], compression: int = zipfile.ZIP_DEFLATED
) -> bytes:
    """A ZIP with these files. The same files always give the same bytes."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, content in files.items():
            # A ZipInfo has a fixed date. A name alone would use the current time.
            archive.writestr(zipfile.ZipInfo(name), content, compression)
    return stream.getvalue()


def gtfs(**tables: str | bytes | None) -> bytes:
    """The minimal GTFS with these tables changed or added. None removes a table."""
    content = {**MINIMAL, **tables}
    return zip_files(
        {f"{t}.txt": text for t, text in content.items() if text is not None}
    )


def files_in(folder: Path) -> dict[str, tuple[bytes, int]]:
    """The content and the time of the last change of each file below the folder."""
    return {
        path.relative_to(folder).as_posix(): (
            path.read_bytes(),
            path.stat().st_mtime_ns,
        )
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def info_names_the_day(day: str, logs: list[dict[str, object]]) -> bool:
    """Look for a day in the INFO records, but not in the time of the record."""
    return any(
        day in str({name: value for name, value in log.items() if name != "timestamp"})
        for log in logs
        if log["level"] == "INFO"
    )
