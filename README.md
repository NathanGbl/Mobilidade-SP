# Mobilidade-SP

A data platform that follows the buses of São Paulo and measures the quality of the
service: punctuality, speed by corridor and buses running bunched together.

The data comes from two SPTrans sources:

- **Olho Vivo API:** the position of the buses in real time.
- **GTFS:** the official schedule, with lines, stops and timetables.

**Status:** the project is at the start. The collector saves the position of every bus every
2 minutes in files on your machine. Running it in Docker is the next step.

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

The CI runs the same commands on every pull request to `main`. They do not need an API token.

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

## Run the collector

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
