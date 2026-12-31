# Mobilidade-SP

A data platform that follows the buses of São Paulo and measures the quality of the
service: punctuality, speed by corridor and buses running bunched together.

The data comes from two SPTrans sources:

- **Olho Vivo API:** the position of the buses in real time.
- **GTFS:** the official schedule, with lines, stops and timetables.

**Status:** the project is at the start. The repository has the project structure and the
automatic checks. The collector for the Olho Vivo API is the next step.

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
