# Mobilidade-SP

A data platform that follows the buses of São Paulo and measures the quality of the
service: punctuality, speed by corridor and buses running bunched together.

The data comes from two SPTrans sources:

- **Olho Vivo API:** the position of the buses in real time.
- **GTFS:** the official schedule, with lines, stops and timetables.

**Status:** the project is at the start. The client for the Olho Vivo API can get the
position of every bus. The collector that calls it every 2 minutes and saves the data is the
next step.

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
