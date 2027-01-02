# Mobilidade-SP

A data platform that follows the buses of São Paulo and measures the quality of the
service: punctuality, speed by corridor and buses running bunched together.

The data comes from two SPTrans sources:

- **Olho Vivo API:** the position of the buses in real time.
- **GTFS:** the official schedule, with lines, stops and timetables.

**Status:** the project is at the start. The collector saves the position of every bus every
2 minutes in files on your machine, with Docker or with one command.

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

| To | Run in the folder of the project |
| --- | --- |
| start | `docker compose up -d` |
| see if it is running | `docker compose ps` |
| follow the logs (Ctrl+C leaves the logs, not the collector) | `docker compose logs -f` |
| stop | `docker compose stop` |
| update the code | `git pull` and then `docker compose up -d --build` |
| use a new value of `.env` | `docker compose up -d` |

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
