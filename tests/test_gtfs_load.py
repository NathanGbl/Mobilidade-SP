"""Tests of `load_version`: one ZIP with the schedule becomes one version in Parquet."""

import io
import random
import re
import zipfile
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from gtfs_zip import (
    MINIMAL,
    MINIMAL_ROWS,
    files_in,
    gtfs,
    info_names_the_day,
    zip_files,
)

from mobilidade_sp.gtfs_load import GtfsError, GtfsResult, load_version

DAY = date(2027, 1, 2)
# Two versions of the schedule.
A = gtfs(routes="route_id\nA\n")
B = gtfs(routes="route_id\nB\n")

ReadLogs = Callable[[], list[dict[str, object]]]


def load(tmp_path: Path, content: bytes, day: date = DAY) -> GtfsResult:
    """Load a ZIP with this content, as with --file."""
    original = tmp_path / "downloads" / "schedule.zip"
    original.parent.mkdir(exist_ok=True)
    original.write_bytes(content)
    return load_version(tmp_path / "raw", tmp_path / "parquet", day, original)


def convert_again(tmp_path: Path, day: date = DAY) -> GtfsResult:
    """Convert the stored ZIP, as without --file."""
    return load_version(tmp_path / "raw", tmp_path / "parquet", day)


def raw_file(tmp_path: Path, day: date = DAY) -> Path:
    return tmp_path / "raw" / "gtfs" / f"valid_from={day}" / "gtfs.zip"


def table_file(tmp_path: Path, table: str, day: date = DAY) -> Path:
    folder = tmp_path / "parquet" / "gtfs" / table / f"valid_from={day}"
    return folder / f"{table}.parquet"


def read(tmp_path: Path, table: str, day: date = DAY) -> pa.Table:
    # ParquetFile does not add a column for the folder valid_from=...
    with pq.ParquetFile(table_file(tmp_path, table, day)) as file:
        return file.read()


def rows(tmp_path: Path, table: str, day: date = DAY) -> list[tuple[str | None, ...]]:
    """The rows, in the order of the file."""
    content = read(tmp_path, table, day)
    return list(zip(*(column.to_pylist() for column in content.columns), strict=True))


def stored(tmp_path: Path) -> dict[str, dict[str, tuple[bytes, int]]]:
    """Every raw and Parquet file."""
    return {name: files_in(tmp_path / name) for name in ("raw", "parquet")}


def refuse(tmp_path: Path, content: bytes, day: date = DAY) -> str:
    """Check that the ZIP is refused and that no file changes. Returns the message."""
    before = stored(tmp_path)
    with pytest.raises(GtfsError) as error:
        load(tmp_path, content, day)
    assert stored(tmp_path) == before
    return str(error.value)


def has_word(word: str, text: str) -> bool:
    return re.search(rf"\b{re.escape(word)}\b", text) is not None


# The files


def test_new_version_is_stored_and_every_table_is_converted(tmp_path: Path) -> None:
    content = gtfs(routes="route_id,route_short_name\nR2,2000-10\nR1,1000-10\n")

    result = load(tmp_path, content)

    assert list(files_in(tmp_path / "raw")) == ["gtfs/valid_from=2027-01-02/gtfs.zip"]
    assert raw_file(tmp_path).read_bytes() == content
    assert set(files_in(tmp_path / "parquet")) == {
        "gtfs/routes/valid_from=2027-01-02/routes.parquet",
        "gtfs/trips/valid_from=2027-01-02/trips.parquet",
        "gtfs/stops/valid_from=2027-01-02/stops.parquet",
        "gtfs/stop_times/valid_from=2027-01-02/stop_times.parquet",
        "gtfs/calendar/valid_from=2027-01-02/calendar.parquet",
    }
    assert read(tmp_path, "routes").column_names == ["route_id", "route_short_name"]
    assert rows(tmp_path, "routes") == [("R2", "2000-10"), ("R1", "1000-10")]
    assert rows(tmp_path, "stop_times") == [("T1", "05:00:00", "S1", "1")]
    assert result.valid_from == DAY
    assert result.already_stored is False
    assert dict(result.rows_by_table) == {**MINIMAL_ROWS, "routes": 2}


def test_every_column_is_compressed_with_zstd(tmp_path: Path) -> None:
    load(tmp_path, gtfs())

    used = set()
    for table in MINIMAL:
        with pq.ParquetFile(table_file(tmp_path, table)) as file:
            group = file.metadata.row_group(0)
            used |= {group.column(i).compression for i in range(group.num_columns)}
    assert used == {"ZSTD"}


def test_original_file_is_not_changed(tmp_path: Path) -> None:
    content = gtfs()
    load(tmp_path, content)
    before = files_in(tmp_path / "downloads")
    assert before["schedule.zip"][0] == content

    original = tmp_path / "downloads" / "schedule.zip"
    load_version(tmp_path / "raw", tmp_path / "parquet", DAY, original)

    assert files_in(tmp_path / "downloads") == before


def test_change_in_the_original_after_the_load_does_not_change_the_version(
    tmp_path: Path,
) -> None:
    load(tmp_path, A)

    # Writes in the same file, so a link to it would also change.
    (tmp_path / "downloads" / "schedule.zip").write_bytes(B)

    assert raw_file(tmp_path).read_bytes() == A


def test_result_cannot_be_changed(tmp_path: Path) -> None:
    result = load(tmp_path, gtfs())

    with pytest.raises(AttributeError):
        result.already_stored = True  # type: ignore[misc]


# Rules for versions


def test_new_version_does_not_change_any_file_of_an_older_one(tmp_path: Path) -> None:
    load(tmp_path, A, date(2027, 1, 2))
    before = stored(tmp_path)

    load(tmp_path, B, date(2027, 2, 1))

    after = stored(tmp_path)
    for folder in ("raw", "parquet"):
        assert before[folder].items() <= after[folder].items()
    assert rows(tmp_path, "routes", date(2027, 1, 2)) == [("A",)]
    assert rows(tmp_path, "routes", date(2027, 2, 1)) == [("B",)]


def test_same_file_twice_on_the_same_date_gives_the_same_rows_and_no_new_version(
    tmp_path: Path,
) -> None:
    first = load(tmp_path, gtfs())
    raw_before = files_in(tmp_path / "raw")
    rows_before = {table: rows(tmp_path, table) for table in MINIMAL}
    parquet_before = set(files_in(tmp_path / "parquet"))

    second = load(tmp_path, gtfs())

    # The time of the last change is also the same: the ZIP was not copied again.
    assert files_in(tmp_path / "raw") == raw_before
    assert set(files_in(tmp_path / "parquet")) == parquet_before
    assert {table: rows(tmp_path, table) for table in MINIMAL} == rows_before
    assert (first.already_stored, second.already_stored) == (False, True)
    assert second.valid_from == DAY
    assert dict(second.rows_by_table) == MINIMAL_ROWS


def test_same_file_on_the_same_date_is_converted_again(tmp_path: Path) -> None:
    load(tmp_path, A)
    table_file(tmp_path, "routes").unlink()

    load(tmp_path, A)

    assert rows(tmp_path, "routes") == [("A",)]


def test_other_bytes_on_a_date_that_exists_are_refused(tmp_path: Path) -> None:
    load(tmp_path, A)

    message = refuse(tmp_path, B)

    assert "2027-01-02" in message


def test_same_tables_in_a_zip_with_other_bytes_are_other_content(
    tmp_path: Path,
) -> None:
    files = {f"{table}.txt": text for table, text in MINIMAL.items()}
    load(tmp_path, zip_files(files, zipfile.ZIP_DEFLATED))

    refuse(tmp_path, zip_files(files, zipfile.ZIP_STORED))


def test_same_bytes_as_the_closest_earlier_version_write_nothing(
    tmp_path: Path,
) -> None:
    load(tmp_path, A, date(2026, 12, 30))
    before = stored(tmp_path)

    for later in (date(2027, 1, 2), date(2027, 3, 1)):
        result = load(tmp_path, A, later)

        assert stored(tmp_path) == before
        assert result.valid_from == date(2026, 12, 30)
        assert result.already_stored is True
        assert dict(result.rows_by_table) == {}


def test_same_bytes_as_an_earlier_version_are_found_before_a_later_version(
    tmp_path: Path,
) -> None:
    load(tmp_path, A, date(2027, 1, 2))
    load(tmp_path, B, date(2027, 3, 1))
    before = stored(tmp_path)

    result = load(tmp_path, A, date(2027, 2, 1))

    assert stored(tmp_path) == before
    assert result.valid_from == date(2027, 1, 2)


def test_content_that_returns_after_another_version_is_a_new_version(
    tmp_path: Path,
) -> None:
    load(tmp_path, A, date(2027, 1, 2))
    load(tmp_path, B, date(2027, 2, 1))

    result = load(tmp_path, A, date(2027, 3, 1))

    assert (result.valid_from, result.already_stored) == (date(2027, 3, 1), False)
    assert raw_file(tmp_path, date(2027, 3, 1)).read_bytes() == A
    days = [date(2027, 1, 2), date(2027, 2, 1), date(2027, 3, 1)]
    assert [rows(tmp_path, "routes", day) for day in days] == [
        [("A",)],
        [("B",)],
        [("A",)],
    ]


@pytest.mark.parametrize(
    "content", [pytest.param(A, id="same_bytes"), pytest.param(B, id="other_bytes")]
)
def test_date_before_an_existing_version_is_a_new_version(
    content: bytes, tmp_path: Path
) -> None:
    # Only an earlier version can make the load unnecessary, not a later one.
    load(tmp_path, A, date(2027, 2, 1))
    before = stored(tmp_path)

    result = load(tmp_path, content, date(2027, 1, 31))

    assert (result.valid_from, result.already_stored) == (date(2027, 1, 31), False)
    assert raw_file(tmp_path, date(2027, 1, 31)).read_bytes() == content
    assert table_file(tmp_path, "routes", date(2027, 1, 31)).is_file()
    after = stored(tmp_path)
    for folder in ("raw", "parquet"):
        assert before[folder].items() <= after[folder].items()


def test_stored_version_is_converted_again_without_the_file(tmp_path: Path) -> None:
    load(tmp_path, A, date(2027, 1, 2))
    load(tmp_path, B, date(2027, 2, 1))
    raw_before = files_in(tmp_path / "raw")
    for table in MINIMAL:
        table_file(tmp_path, table, date(2027, 1, 2)).unlink()

    result = convert_again(tmp_path, date(2027, 1, 2))

    assert files_in(tmp_path / "raw") == raw_before
    assert rows(tmp_path, "routes", date(2027, 1, 2)) == [("A",)]
    assert (result.valid_from, result.already_stored) == (date(2027, 1, 2), True)
    assert dict(result.rows_by_table) == MINIMAL_ROWS


def test_date_with_no_stored_version_is_refused_without_the_file(
    tmp_path: Path,
) -> None:
    # An earlier version is valid on this day, but it is not stored on this date.
    load(tmp_path, A, date(2027, 1, 2))
    before = stored(tmp_path)

    with pytest.raises(GtfsError, match="2027-01-03"):
        convert_again(tmp_path, date(2027, 1, 3))

    assert stored(tmp_path) == before


def test_stored_zip_that_was_damaged_is_refused_and_the_tables_stay(
    tmp_path: Path,
) -> None:
    load(tmp_path, gtfs())
    raw_file(tmp_path).write_bytes(gtfs()[:200])
    before = stored(tmp_path)

    with pytest.raises(GtfsError):
        convert_again(tmp_path)

    assert stored(tmp_path) == before


# Rules for content: which files become tables


def test_only_files_in_the_root_with_a_table_name_become_tables(tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {f"{t}.txt": text for t, text in MINIMAL.items()}
    # These are ignored, so their content does not matter.
    ignored = [
        "extra/routes.txt",
        "extra/agency.txt",
        "Agency.txt",
        "agency2.txt",
        "fare-rules.txt",
        "read me.txt",
        "notes.csv",
        "shapes.txt.bak",
        "levels.TXT",
    ]
    files |= dict.fromkeys(ignored, b"\xff not a table")
    files["extra/"] = b""
    files["my_own_table.txt"] = "a\n1\n"

    result = load(tmp_path, zip_files(files))

    assert dict(result.rows_by_table) == {**MINIMAL_ROWS, "my_own_table": 1}
    tables = {name.split("/")[1] for name in files_in(tmp_path / "parquet")}
    assert tables == {*MINIMAL, "my_own_table"}
    assert rows(tmp_path, "routes") == [("R1", "1000-10")]


@pytest.mark.parametrize("table", list(MINIMAL))
def test_zip_without_a_required_table_is_refused(table: str, tmp_path: Path) -> None:
    message = refuse(tmp_path, gtfs(**{table: None}))

    assert has_word(table, message)


@pytest.mark.parametrize("table", list(MINIMAL))
def test_required_table_with_only_a_header_is_refused(
    table: str, tmp_path: Path
) -> None:
    header = MINIMAL[table].splitlines()[0] + "\n"

    message = refuse(tmp_path, gtfs(**{table: header}))

    assert has_word(table, message)


def test_required_tables_inside_a_folder_do_not_count(tmp_path: Path) -> None:
    files = {f"gtfs/{table}.txt": text for table, text in MINIMAL.items()}

    refuse(tmp_path, zip_files(files))


def test_other_table_with_zero_rows_is_converted_with_text_columns(
    tmp_path: Path,
) -> None:
    result = load(tmp_path, gtfs(frequencies="trip_id,headway_secs\n"))

    assert dict(result.rows_by_table) == {**MINIMAL_ROWS, "frequencies": 0}
    assert rows(tmp_path, "frequencies") == []
    schema = read(tmp_path, "frequencies").schema
    assert schema.names == ["trip_id", "headway_secs"]
    assert all(is_text(field.type) for field in schema)


# Rules for content: columns and values


def is_text(kind: pa.DataType) -> bool:
    return pa.types.is_string(kind) or pa.types.is_large_string(kind)


def test_every_column_is_text_and_can_be_null(tmp_path: Path) -> None:
    # A number, a date, a true or false value, and a column with no value at all.
    text = "shape_id,day,active,nothing\n1,2027-01-02,true,\n2,2027-01-03,false,\n"

    load(tmp_path, gtfs(shapes=text))

    for table in (*MINIMAL, "shapes"):
        for field in read(tmp_path, table).schema:
            assert is_text(field.type), (table, field)
            assert field.nullable, (table, field)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("0123", id="zero_at_the_start"),
        pytest.param("25:10:00", id="time_after_midnight"),
        pytest.param("  two spaces  ", id="spaces_around"),
        pytest.param("  ", id="only_spaces"),
        pytest.param("-23.550000", id="zeros_at_the_end"),
        pytest.param("NULL", id="word_null"),
        pytest.param("NaN", id="word_nan"),
        pytest.param("N/A", id="word_not_available"),
        pytest.param("True", id="word_true"),
        pytest.param("one\u2028two\x85three\x0bfour", id="other_line_separators"),
        # The limit counts characters. In UTF-8 this value has two bytes for each one.
        pytest.param("é" * 131_072, id="longest_value"),
        pytest.param("Praça da Sé", id="accents"),
    ],
)
def test_value_is_not_changed(value: str, tmp_path: Path) -> None:
    load(tmp_path, gtfs(stops=f"stop_id,stop_name,zone_id\nS1,{value},Z\n"))

    assert rows(tmp_path, "stops") == [("S1", value, "Z")]


def test_empty_value_becomes_null_with_or_without_quotes(tmp_path: Path) -> None:
    load(tmp_path, gtfs(stops='stop_id,stop_name,zone_id\nS1,,""\n,Second,\n'))

    assert rows(tmp_path, "stops") == [("S1", None, None), (None, "Second", None)]


def test_only_a_line_with_no_characters_is_not_a_row(tmp_path: Path) -> None:
    # With one column, a line with an empty value in quotes or with spaces is a row.
    load(tmp_path, gtfs(stops='stop_id\nS1\n\n""\n  \nS2\n'))

    assert rows(tmp_path, "stops") == [("S1",), (None,), ("  ",), ("S2",)]


def test_columns_keep_the_order_of_the_file_and_lose_the_spaces_around_the_names(
    tmp_path: Path,
) -> None:
    load(tmp_path, gtfs(stops='zone_id , stop_name,"stop_id", a b\nZ,First,S1,x\n'))

    names = read(tmp_path, "stops").column_names
    assert names == ["zone_id", "stop_name", "stop_id", "a b"]


def test_rows_keep_the_order_of_the_file_and_repeated_rows_stay(tmp_path: Path) -> None:
    load(tmp_path, gtfs(stops="stop_id\nS3\nS1\nS2\nS1\n"))

    assert rows(tmp_path, "stops") == [("S3",), ("S1",), ("S2",), ("S1",)]


def test_table_with_many_rows_has_all_of_them_in_order(tmp_path: Path) -> None:
    # Enough rows to fail if the code works in parts and loses the end of one.
    numbers = [str(number) for number in range(250_001)]

    result = load(tmp_path, gtfs(stops="\n".join(["stop_id", *numbers])))

    assert result.rows_by_table["stops"] == 250_001
    assert read(tmp_path, "stops").column("stop_id").to_pylist() == numbers


def test_quotes_can_have_commas_line_breaks_and_quotes_inside(tmp_path: Path) -> None:
    text = (
        "stop_id,stop_name,stop_desc\n"
        'S1,"Av. A, 10","line 1\nline 2"\n'
        'S2,"the ""old"" stop","line 1\r\n\r\nline 3"\n'
    )

    result = load(tmp_path, gtfs(stops=text))

    assert rows(tmp_path, "stops") == [
        ("S1", "Av. A, 10", "line 1\nline 2"),
        ("S2", 'the "old" stop', "line 1\r\n\r\nline 3"),
    ]
    assert result.rows_by_table["stops"] == 2


def test_every_row_can_have_quotes_around_and_inside_its_values(tmp_path: Path) -> None:
    load(tmp_path, gtfs(stops='"id","name"\n"S1","a ""b"""\n"S2","c ""d"""\n'))

    assert rows(tmp_path, "stops") == [("S1", 'a "b"'), ("S2", 'c "d"')]


def test_utf8_with_bom_gives_the_same_table_as_without(tmp_path: Path) -> None:
    text = "stop_id,stop_name\nS1,Praça da Sé\n"

    load(tmp_path, gtfs(stops=b"\xef\xbb\xbf" + text.encode()))

    assert read(tmp_path, "stops").column_names == ["stop_id", "stop_name"]
    assert rows(tmp_path, "stops") == [("S1", "Praça da Sé")]


def test_bom_before_a_name_in_quotes_is_removed(tmp_path: Path) -> None:
    load(tmp_path, gtfs(stops=b'\xef\xbb\xbf"stop_id","stop_name"\n"S1","First"\n'))

    assert read(tmp_path, "stops").column_names == ["stop_id", "stop_name"]
    assert rows(tmp_path, "stops") == [("S1", "First")]


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("stop_id,zone_id\r\nS1,Z\r\nS2,Z\r\n", id="windows_line_ends"),
        pytest.param("stop_id,zone_id\nS1,Z\nS2,Z", id="no_line_end_at_the_end"),
        pytest.param("\nstop_id,zone_id\n\nS1,Z\n\n\nS2,Z\n\n", id="empty_lines"),
        pytest.param("stop_id,zone_id\r\n\r\nS1,Z\r\nS2,Z\r\n\r\n", id="empty_windows"),
    ],
)
def test_line_ends_and_empty_lines_do_not_change_the_rows(
    text: str, tmp_path: Path
) -> None:
    result = load(tmp_path, gtfs(stops=text))

    assert read(tmp_path, "stops").column_names == ["stop_id", "zone_id"]
    assert rows(tmp_path, "stops") == [("S1", "Z"), ("S2", "Z")]
    assert result.rows_by_table["stops"] == 2


# Rules for content: what is refused


def with_changed_byte() -> bytes:
    """A ZIP where the text of one table is not the one that was compressed."""
    files = {f"{table}.txt": text for table, text in MINIMAL.items()}
    content = zip_files(files, zipfile.ZIP_STORED)
    assert content.count(b"First stop") == 1
    return content.replace(b"First stop", b"Worst stop")


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"", id="empty_file"),
        pytest.param(b"<html>Please log in</html>", id="page_of_a_site"),
        pytest.param(gtfs()[:-30], id="end_is_missing"),
        pytest.param(with_changed_byte(), id="changed_byte"),
    ],
)
def test_file_that_is_not_a_zip_or_is_damaged_is_refused(
    content: bytes, tmp_path: Path
) -> None:
    refuse(tmp_path, content)


# `stops` is required and `shapes` is not: a mistake in any table refuses the ZIP.
@pytest.mark.parametrize("table", ["stops", "shapes"])
@pytest.mark.parametrize(
    "text",
    [
        pytest.param("id,name\n1,Sé\n".encode("latin-1"), id="latin_1"),
        pytest.param("id,name\n1,Sé\n".encode("utf-16"), id="utf_16"),
        pytest.param(b"id,name\n" + b"1,a\n" * 50_000 + b"2,\xff\n", id="last_line"),
        pytest.param(b"", id="empty_file"),
        pytest.param(b"\n\n", id="only_empty_lines"),
        pytest.param(b"\xef\xbb\xbf", id="only_a_bom"),
        pytest.param(b"id,,name\n1,2,3\n", id="empty_name"),
        pytest.param(b"id,  ,name\n1,2,3\n", id="name_with_only_spaces"),
        pytest.param(b"id,name,\n1,2,3\n", id="comma_at_the_end_of_the_header"),
        pytest.param(b"id,name,id\n1,2,3\n", id="repeated_name"),
        pytest.param(b"id,name, id\n1,2,3\n", id="repeated_name_with_a_space"),
    ],
)
def test_table_with_bad_text_or_header_is_refused_with_its_name(
    text: bytes, table: str, tmp_path: Path
) -> None:
    message = refuse(tmp_path, gtfs(**{table: text}))

    assert has_word(table, message)


def test_text_that_is_not_utf8_is_refused_with_table_and_line(tmp_path: Path) -> None:
    text = b"id,name\n" + b"a,b\n" * 15 + b"x,\xff\n" + b"a,b\n" * 5

    message = refuse(tmp_path, gtfs(stops=text))

    assert has_word("stops", message)
    assert has_word("17", message)


@pytest.mark.parametrize("table", ["stops", "shapes"])
@pytest.mark.parametrize(
    "bad_row",
    [
        pytest.param("x", id="fewer_values"),
        pytest.param("x,y,z", id="more_values"),
        pytest.param("x,y,", id="comma_at_the_end"),
    ],
)
def test_row_with_another_number_of_values_is_refused_with_table_and_line(
    bad_row: str, table: str, tmp_path: Path
) -> None:
    # The header is line 1, so the bad row is line 17.
    text = "id,name\n" + "a,b\n" * 15 + bad_row + "\n" + "a,b\n" * 5

    message = refuse(tmp_path, gtfs(**{table: text}))

    assert has_word(table, message)
    assert has_word("17", message)


def test_empty_lines_count_for_the_line_in_the_message(tmp_path: Path) -> None:
    # The person looks for the line in the file, where the empty lines exist.
    text = "id,name\n" + "\n" * 10 + "a,b\n" * 5 + "x\n"

    message = refuse(tmp_path, gtfs(stops=text))

    assert has_word("17", message)


def test_line_in_the_message_is_the_last_one_of_a_row_with_line_breaks(
    tmp_path: Path,
) -> None:
    # The good row is in lines 2 to 11, and the bad one in lines 12 to 17.
    good = '"' + "a\n" * 9 + 'a",b\n'
    bad = '"' + "a\n" * 5 + 'a"\n'

    message = refuse(tmp_path, gtfs(stops="id,name\n" + good + bad + "c,d\n"))

    assert has_word("17", message)


@pytest.mark.parametrize("table", ["stops", "shapes"])
@pytest.mark.parametrize(
    "bad_row",
    [
        pytest.param('x,"never closes', id="never_closes"),
        pytest.param('x,"closed" and more', id="text_after_the_quote"),
        pytest.param('x,5" pipe', id="quote_in_a_value_without_quotes"),
        pytest.param('x, "after a space"', id="space_before_the_quote"),
        pytest.param('"good, ""value""",5" pipe', id="good_and_bad_quotes"),
    ],
)
def test_quotes_that_break_the_csv_rules_are_refused_with_table_and_line(
    bad_row: str, table: str, tmp_path: Path
) -> None:
    text = "id,name\n" + "a,b\n" * 15 + bad_row

    message = refuse(tmp_path, gtfs(**{table: text}))

    assert has_word(table, message)
    assert has_word("17", message)


def test_quote_that_never_closes_does_not_hide_the_next_rows(tmp_path: Path) -> None:
    text = 'id\n"a\n' + "b\n" * 100

    message = refuse(tmp_path, gtfs(stops=text))

    assert has_word("stops", message)


def test_value_longer_than_the_limit_is_refused_with_table_and_line(
    tmp_path: Path,
) -> None:
    text = "id,name\n" + "a,b\n" * 15 + "x," + "y" * 131_073 + "\n"

    message = refuse(tmp_path, gtfs(stops=text))

    assert has_word("stops", message)
    assert has_word("17", message)


def test_lines_that_end_only_with_cr_are_refused(tmp_path: Path) -> None:
    # Very old files end their lines like this. It must not become one long row.
    message = refuse(tmp_path, gtfs(stops="stop_id,zone_id\rS1,Z\rS2,Z\r"))

    assert has_word("stops", message)


@pytest.mark.parametrize("table", ["stops", "shapes"])
def test_two_files_for_one_table_are_refused(table: str, tmp_path: Path) -> None:
    files = {f"{name}.txt": text for name, text in MINIMAL.items()}
    files |= {f"{table}.txt": "id\n1\n", "x" * len(table) + ".txt": "id\n2\n"}
    # Renamed in the bytes, because a dictionary cannot have the same name twice.
    content = zip_files(files).replace(b"x" * len(table), table.encode())

    message = refuse(tmp_path, content)

    assert has_word(table, message)


def with_password(name: str, files: dict[str, str | bytes]) -> bytes:
    """A ZIP where this file says that it is encrypted."""
    content = bytearray(zip_files(files))
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        header = archive.getinfo(name).header_offset
    entry = content.rindex(name.encode()) - 46
    assert content[header : header + 4] == b"PK\x03\x04"
    assert content[entry : entry + 4] == b"PK\x01\x02"
    # The first bit of the flags, in the header of the file and in the list of files.
    content[header + 6] |= 1
    content[entry + 8] |= 1
    return bytes(content)


@pytest.mark.parametrize("table", ["stops", "shapes"])
def test_table_with_a_password_is_refused(table: str, tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {f"{t}.txt": text for t, text in MINIMAL.items()}
    files.setdefault("shapes.txt", "shape_id\nP1\n")

    message = refuse(tmp_path, with_password(f"{table}.txt", files))

    assert has_word(table, message)


def test_damage_or_password_in_an_ignored_file_does_not_matter(tmp_path: Path) -> None:
    files: dict[str, str | bytes] = {f"{t}.txt": text for t, text in MINIMAL.items()}
    damaged = zip_files(files | {"notes.pdf": "good text"}, zipfile.ZIP_STORED)
    damaged = damaged.replace(b"good text", b"evil text")
    protected = with_password("notes.pdf", files | {"notes.pdf": "secret"})

    first = load(tmp_path, damaged, date(2027, 1, 2))
    second = load(tmp_path, protected, date(2027, 2, 1))

    assert dict(first.rows_by_table) == MINIMAL_ROWS
    assert dict(second.rows_by_table) == MINIMAL_ROWS


def test_refused_zip_does_not_change_older_versions(tmp_path: Path) -> None:
    load(tmp_path, A, date(2027, 1, 2))

    # `refuse` compares every file before and after.
    refuse(tmp_path, gtfs(stops="stop_id\nS1,too many\n"), date(2027, 2, 1))


def test_good_zip_is_accepted_on_the_date_of_a_refused_one(tmp_path: Path) -> None:
    refuse(tmp_path, gtfs(stops=None))

    result = load(tmp_path, A)

    assert result.already_stored is False
    assert rows(tmp_path, "routes") == [("A",)]


# A write that fails


@pytest.mark.parametrize("with_file", [True, False])
@pytest.mark.parametrize("blocked", list(MINIMAL))
def test_version_is_completed_after_a_failed_write(
    blocked: str, with_file: bool, tmp_path: Path
) -> None:
    load(tmp_path, A, date(2026, 12, 1))
    before = stored(tmp_path)
    # A folder with a file inside is where the table must be, so the write fails.
    obstacle = table_file(tmp_path, blocked) / "obstacle"
    obstacle.parent.mkdir(parents=True)
    obstacle.touch()
    with pytest.raises((OSError, GtfsError)):
        load(tmp_path, B)
    assert raw_file(tmp_path).read_bytes() == B
    obstacle.unlink()
    obstacle.parent.rmdir()

    result = load(tmp_path, B) if with_file else convert_again(tmp_path)

    assert (result.valid_from, result.already_stored) == (DAY, True)
    assert dict(result.rows_by_table) == MINIMAL_ROWS
    assert rows(tmp_path, "routes") == [("B",)]
    assert all(table_file(tmp_path, table).is_file() for table in MINIMAL)
    after = stored(tmp_path)
    for folder in ("raw", "parquet"):
        assert before[folder].items() <= after[folder].items()


def test_same_bytes_on_a_later_date_name_the_version_to_complete(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    obstacle = table_file(tmp_path, "stops") / "obstacle"
    obstacle.parent.mkdir(parents=True)
    obstacle.touch()
    with pytest.raises((OSError, GtfsError)):
        load(tmp_path, A)
    obstacle.unlink()
    obstacle.parent.rmdir()
    before, logs_before = stored(tmp_path), len(read_logs())

    result = load(tmp_path, A, date(2027, 2, 1))

    assert stored(tmp_path) == before
    assert (result.valid_from, dict(result.rows_by_table)) == (DAY, {})
    new = read_logs()[logs_before:]
    assert info_names_the_day("2027-01-02", new)


# Logs


def test_each_conversion_creates_one_info_record_with_the_numbers(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    load(tmp_path, gtfs(shapes="shape_id\nP1\nP2\n"))
    convert_again(tmp_path)

    records = [log for log in read_logs() if "rows_by_table" in log]
    assert [log["level"] for log in records] == ["INFO", "INFO"]
    assert [log["valid_from"] for log in records] == ["2027-01-02", "2027-01-02"]
    assert [log["already_stored"] for log in records] == [False, True]
    expected = {**MINIMAL_ROWS, "shapes": 2}
    assert [log["rows_by_table"] for log in records] == [expected, expected]


def test_info_record_says_which_version_already_has_the_content(
    tmp_path: Path, read_logs: ReadLogs
) -> None:
    load(tmp_path, A, date(2027, 1, 2))
    logs_before = len(read_logs())

    load(tmp_path, A, date(2027, 2, 1))

    new = read_logs()[logs_before:]
    assert info_names_the_day("2027-01-02", new)


# Comparison with a reading that does not use the code of this issue

# One value, with or without quotes, and what comes after it.
VALUE = re.compile(r'(?:"((?:[^"]|"")*)"|([^,"\r\n]*))(,|\r\n|\n|\Z)')


def read_separately(path: Path, table: str) -> list[tuple[str | None, ...]]:
    """The lines of a table, with the header, without the csv module or pyarrow."""
    with zipfile.ZipFile(path) as archive:
        text = archive.read(f"{table}.txt").decode("utf-8-sig")
    lines, line, position = [], [], 0
    while position < len(text):
        match = VALUE.match(text, position)
        assert match is not None, text[position : position + 50]
        quoted, plain, end = match.groups()
        line.append(
            (quoted.replace('""', '"') if quoted is not None else plain) or None
        )
        position = match.end()
        if end != ",":
            if line != [None]:
                lines.append(tuple(line))
            line = []
    return lines


def realistic_gtfs() -> bytes:
    """20 lines with 200 trips of 30 stops, in the style of a real schedule."""
    numbers = random.Random(6)
    names = ["Praça da Sé", "Av. Paulista, 900", 'Terminal "Novo"', "Rua  Dois ", ""]

    def cell(value: object) -> str:
        text = str(value)
        special = any(character in text for character in ',"\n')
        return '"' + text.replace('"', '""') + '"' if special else text

    def table(header: str, lines: list[tuple[object, ...]]) -> bytes:
        text = [header, *(",".join(cell(value) for value in line) for line in lines)]
        return ("\r\n".join(text) + "\r\n").encode()

    stops = [
        (f"{i:06}", numbers.choice(names), f"{-23.5 - i / 10_000:.6f}", "-46.600000")
        for i in range(500)
    ]
    trips = [(f"{i % 20:04}-10", "USD", f"T{i}", i % 2) for i in range(200)]
    numbers.shuffle(trips)
    times = []
    for trip in trips:
        start = numbers.randrange(4 * 60, 25 * 60)
        for sequence, stop in enumerate(numbers.sample(stops, 30), start=1):
            clock = f"{(start + sequence) // 60:02}:{(start + sequence) % 60:02}:00"
            times.append((trip[2], clock, clock, stop[0], sequence))
    return zip_files(
        {
            "agency.txt": table("agency_id,agency_name", [(1, "Invented, S.A.")]),
            "routes.txt": b"\xef\xbb\xbf"
            + table(
                "route_id,route_long_name,route_color",
                [(f"{i:04}-10", numbers.choice(names), "") for i in range(20)],
            ),
            "trips.txt": table("route_id,service_id,trip_id,direction_id", trips),
            "stops.txt": table("stop_id,stop_name,stop_lat,stop_lon", stops),
            "stop_times.txt": table(
                "trip_id,arrival_time,departure_time,stop_id,stop_sequence", times
            ),
            "calendar.txt": table("service_id,monday,sunday", [("USD", 1, 1)]),
            "frequencies.txt": table("trip_id,start_time,end_time,headway_secs", []),
        }
    )


def test_tables_match_a_separate_reading_of_a_realistic_zip(tmp_path: Path) -> None:
    result = load(tmp_path, realistic_gtfs())

    # Known from the way the example is built.
    counts = {
        "agency": 1,
        "routes": 20,
        "trips": 200,
        "stops": 500,
        "stop_times": 6000,
        "calendar": 1,
        "frequencies": 0,
    }
    assert dict(result.rows_by_table) == counts
    for table, count in counts.items():
        header, *expected = read_separately(
            tmp_path / "downloads" / "schedule.zip", table
        )
        assert len(expected) == count
        assert tuple(read(tmp_path, table).column_names) == header
        assert rows(tmp_path, table) == expected
