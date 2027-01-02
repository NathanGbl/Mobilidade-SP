# Mobilidade-SP

A data platform that follows the buses of São Paulo and measures the quality of the
service: punctuality, speed by corridor and buses running bunched together.

The data comes from two SPTrans sources:

- **Olho Vivo API:** the position of the buses in real time.
- **GTFS:** the official schedule, with lines, stops and timetables.

**Status:** the project is at the start. The collector saves the position of every bus every
2 minutes in files on your machine, with Docker or with one command. Other commands turn these
files into Parquet tables, and store each version of the schedule.

## Install

You need Git and [uv](https://docs.astral.sh/uv/getting-started/installation/). The project
uses Python 3.12, and uv downloads it if your machine does not have it.

```bash
git clone https://github.com/NathanGbl/Mobilidade-SP.git
cd Mobilidade-SP
uv sync --locked
```

## Run the checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

The CI runs the same commands on every pull request to `main`, and also builds the Docker
image. Nothing there needs an API token.

## Settings

`.env.example` lists the environment variables of the project. Copy it to `.env` and fill in
your token from the SPTrans developer area. Git ignores `.env`, so the token stays on your
machine.

```bash
cp .env.example .env
```

## Check the connection with the API

This command makes one real call to the Olho Vivo API with the token in `.env`:

```bash
uv run --env-file .env python -m mobilidade_sp.olho_vivo
```

It prints the reference time, the number of lines, the number of vehicles and the size of the
body in bytes. It saves nothing. If something fails, it prints the reason and ends with exit
code 1. A short failure of the API is tried again, so the command can take some time to answer.

## Run the collector with Docker

This is the way to leave it running. You need [Docker](https://docs.docker.com/engine/install/)
with Compose, but not uv or Python. Get the code with `git clone` and create `.env` as in
[Settings](#settings).

The files in `data/` will belong to the user number 1000, the first user of most Linux machines.
If `id -u` or `id -g` prints another number, write it in `.env` as `COLLECTOR_UID` or
`COLLECTOR_GID` before you start. With the wrong number, the collector cannot write the files.

**Never use 0.** It is the number of `root`, and the collector would run as `root`. If you are
logged in as `root`, for example on a VM, `id -u` prints 0. Then leave the two variables out of
`.env`, and give the folder to the user 1000 before you start: `chown -R 1000:1000 data`.

| To | Run in the folder of the project |
| --- | --- |
| start | `docker compose up -d` |
| see if it is running | `docker compose ps` |
| follow the logs (Ctrl+C leaves the logs, not the collector) | `docker compose logs -f` |
| stop | `docker compose stop` |
| update the code | `git pull` and then `docker compose up -d --build` |
| use a new value of `.env` | `docker compose up -d` |

- **"Up" does not prove that data is being saved.** After the start, wait for the next even minute
  and look for `Snapshot saved` in the logs. An `ERROR` there says what is wrong.
- The files are in `data/raw`, as explained in [Where the files are](#where-the-files-are). They
  stay there when the container is removed.
- **Use only one collector per folder.** The container and the command of the next section both
  write in `data/raw`, so stop one before you start the other.
- After a crash the collector starts again alone. After a restart of the machine it does too, if
  Docker itself starts with the machine. After `docker compose stop` it stays stopped.
- Stopping can take up to 3 minutes, because a snapshot that is running finishes first. After
  that, Docker kills the collector, and the next start records the gap.
- If the API refuses the token, the collector ends and Docker starts it again, until you fix the
  token in `.env` and run `docker compose up -d`.
- If `data/` was deleted while the collector was running, the logs show `No such file or
  directory` and nothing is saved. Run `git checkout data` and then
  `docker compose up -d --force-recreate`, because the container still uses the deleted folder.
  The deleted files do not come back.

## Run the collector without Docker

```bash
uv run --env-file .env python -m mobilidade_sp.collector
```

It gets one snapshot at each even minute (02:04, 02:06) until you press Ctrl+C. A snapshot that
is running finishes first. The logs have one JSON object per line.

The exit code is 0 after Ctrl+C or `SIGTERM`. It is 1 if a setting is wrong, if the API refuses
the token 3 times in a row, or after an unexpected error. Run only one collector per folder.

### Where the files are

The files go to `data/raw`, which Git ignores. Set `RAW_DATA_DIR` in `.env` to use another
folder.

```text
data/raw/
├── posicoes/date=2027-01-01/hour=02/20270101T020600Z.json.gz
└── gaps/date=2027-01-01/gaps.jsonl
```

Dates and hours are in UTC, which is 3 hours ahead of São Paulo. The snapshot of 23:06 on
December 31 in São Paulo is the file above, in the folder of January 1.

To read one snapshot, with the path of a file that you have:

```bash
gunzip -c data/raw/posicoes/date=2027-01-01/hour=02/20270101T020600Z.json.gz | python3 -m json.tool | less
```

### Gaps

Each planned time without a snapshot is in a gap file, with one JSON object per line:

```bash
cat data/raw/gaps/date=2027-01-01/gaps.jsonl
```

| `reason` | Meaning |
| --- | --- |
| `api_error` | the API failed, also after the retries |
| `authentication_error` | the API refused the token |
| `storage_error` | the file could not be written, for example because the disk is full |
| `late` | the collector was more than 10 seconds late, for example after a slow call |
| `collector_stopped` | the collector was not running. Written when it starts again |

`first_planned_at` and `last_planned_at` are the limits of the gap, and `missed_snapshots` is
the number of planned times in it. If the gap file itself cannot be written, the gap is only
in the logs.

## Convert the positions to Parquet

```bash
uv run python -m mobilidade_sp.positions_parquet --date 2027-01-01
uv run python -m mobilidade_sp.positions_parquet --date 2027-01-01 --end-date 2027-01-07
```

The first command converts one day and the second one an interval, with its last day. The dates
are in UTC, as in the folders of the raw files. It needs no token and never changes the raw files.

It runs on your machine with uv, as in [Install](#install), also if the collector runs with Docker.
The image of the collector does not have `pyarrow`, the library that writes Parquet.

It reads `data/raw` and writes one file per hour in `data/parquet`, which Git ignores:

```text
data/parquet/posicoes/date=2027-01-01/hour=02/posicoes.parquet
```

- To use other folders, set `RAW_DATA_DIR` and `PARQUET_DATA_DIR` in `.env`, and add
  `--env-file .env` after `uv run`.
- Run it again at any time, for example after more snapshots arrive. Each file is replaced, so
  nothing is duplicated.
- The exit code is 0 if everything was read. It is 1 if a snapshot or an hour failed, and the logs
  say which one: the others are still converted. It is 2 if the dates are wrong.

### Columns

One row is one position of one vehicle on one line. A position that the API repeats in the same
hour appears once. The date and the hour of the folder are those of the planned time.

| Column | Type | Meaning |
| --- | --- | --- |
| `vehicle_id` | int64 | number of the vehicle |
| `captured_at` | timestamp, UTC | when the vehicle sent the position |
| `line_id` | int64 | number of the line in the API. Each direction has its own |
| `line_code` | string | code on the sign, such as `8000-10` |
| `direction` | int32 | 1 or 2, the direction of the line |
| `destination_sign` | string | destination on the sign, as the API sends it in `lt0` |
| `origin_sign` | string | origin on the sign, as the API sends it in `lt1` |
| `accessible` | boolean | the vehicle is accessible |
| `latitude`, `longitude` | float64 | the position. Values outside São Paulo are not removed |
| `api_reference_time` | string | time of the answer of the API, in São Paulo, such as `23:06` |
| `planned_at` | timestamp, UTC | planned time of the snapshot |
| `source_file` | string | raw file of the row, inside the raw folder |

`vehicle_id`, `captured_at`, `line_id`, `planned_at` and `source_file` always have a value.
Positions without a valid vehicle, time or line are left out. The logs count them in
`rows_invalid`.

To see the first rows of a file that you have:

```bash
uv run python -c "import sys, pyarrow.parquet as pq; print(*pq.ParquetFile(sys.argv[1]).read().slice(0, 3).to_pylist(), sep='\n')" \
  data/parquet/posicoes/date=2027-01-01/hour=02/posicoes.parquet
```

### Compare the sizes

These commands print the bytes of one day as JSON, as compressed JSON and as Parquet:

```bash
day=posicoes/date=2027-01-01
gunzip -c data/raw/$day/hour=*/*.json.gz | wc -c
cat data/raw/$day/hour=*/*.json.gz | wc -c
cat data/parquet/$day/hour=*/*.parquet | wc -c
```

Part of the difference is not compression: the Parquet files have no repeated positions.

## Load the schedule (GTFS)

SPTrans publishes a new schedule from time to time. This command stores each version next to the
older ones, so a position of January can be compared with the schedule of January.

1. Log in to the [developer area of SPTrans](https://www.sptrans.com.br/desenvolvedores/) and
   download the GTFS file, a ZIP. The command never downloads it for you.
2. Choose the first day when this version is valid, as a calendar day in São Paulo.
3. Run the command with that day and the path of the file:

```bash
uv run python -m mobilidade_sp.gtfs_load --date 2027-01-02 --file ~/Downloads/gtfs.zip
```

It copies the ZIP without changing it, and writes one Parquet file per table. As in
[Convert the positions to Parquet](#convert-the-positions-to-parquet), it runs with uv, needs no
token, and uses `RAW_DATA_DIR` and `PARQUET_DATA_DIR`:

```text
data/raw/gtfs/valid_from=2027-01-02/gtfs.zip
data/parquet/gtfs/routes/valid_from=2027-01-02/routes.parquet
data/parquet/gtfs/stop_times/valid_from=2027-01-02/stop_times.parquet
```

- **The same file again** creates no new version. With the same date, the tables are written
  again. With a later date, nothing is written if no other version started between the two dates,
  and the logs say which version has this content.
- **Another file on a date that already has one** is refused. A stored version never changes.
- **Without `--file`**, the stored ZIP of that date is converted again. Use this if a write failed
  in the middle, for example because the disk was full.
- **One mistake refuses the whole file**, such as a row with fewer values than the header. Nothing is
  written, and the logs name the table and the line.
- The exit code is 0 if the version is stored and converted, or if nothing had to change. It is 1
  if something failed, and the logs say what. It is 2 if the arguments are wrong.

Every column is text, as SPTrans published it, and an empty value is null. Times can pass midnight:
`25:10:00` is 01:10 of the next day.

### Find the version of a given day

A version is valid until the day before the next one starts. So the version of a day is the one with
the latest `valid_from` that is not after that day:

```bash
day=2027-01-15
(cd data/raw/gtfs && ls -d valid_from=*/gtfs.zip) | awk -v last="valid_from=$day/gtfs.zip" '$0 <= last' | tail -n 1
```

It prints nothing if the day is before the first version. This day is in São Paulo, but the folders
of the positions are in UTC: the positions of 00:00 to 02:59 UTC belong to the day before.
