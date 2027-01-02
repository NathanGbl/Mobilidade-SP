# 001: Repository foundation

Module 1, issue 1 of 4. Status: **approved by Nathan on 2026-12-31**. qa mode 1 is skipped because this issue is configuration only.

## Goal

Every later change to the platform starts from a project that installs with one command and is checked automatically on every pull request (PR). People who use the data see nothing new yet. What they gain is that broken code is caught before it reaches the collector.

## Contract

| Item | Value |
| --- | --- |
| Python version | 3.12 |
| Dependency manager | `uv`, with `uv.lock` committed |
| Package | `mobilidade_sp`, in `src/mobilidade_sp/` |
| Project configuration | `pyproject.toml`, including the `ruff` and `pytest` settings |
| Tests folder | `tests/` |
| CI file | `.github/workflows/ci.yml` |
| CI triggers | every PR to `main`, and every push to `main` |
| CI job name | `check` (GitHub uses this name to make the check required) |
| Example settings | `.env.example` |

Commands that must work, on a developer machine and in CI:

| Command | Effect |
| --- | --- |
| `uv sync --locked` | installs the exact versions from `uv.lock` |
| `uv run ruff check .` | checks for code problems |
| `uv run ruff format --check .` | checks the formatting |
| `uv run pytest` | runs the tests |

`.env.example` lists these variables, with no real token:

| Variable | Meaning |
| --- | --- |
| `OLHO_VIVO_ACCESS_TOKEN` | access token from the SPTrans developer area |
| `OLHO_VIVO_BASE_URL` | `https://api.olhovivo.sptrans.com.br` (issue 002 removed `/v2.1` from this value) |

## Grain and key

Not applicable. This issue creates no data.

## Definition of done

- [ ] In a fresh clone, the four commands above finish with exit code 0.
- [ ] `import mobilidade_sp` works after `uv sync --locked`, and one test proves it.
- [ ] The CI job `check` runs the same four commands and does not need the API token.
- [ ] A lint error or a failing test makes its command exit with a non-zero code, so the CI job fails.
- [ ] `.env`, `.venv/`, `data/` and the Python caches are ignored by Git. `.env.example` is not ignored.
- [ ] No token appears in any commit of the branch.
- [ ] The README says what the project is, how to install it and how to run the checks.
- [ ] The coder's report explains each block of `pyproject.toml` and `ci.yml`, as the project rules ask for configuration files.

After the merge, by Nathan on GitHub:

- [ ] The check `check` is required before merging into `main`.

## Out of scope

- Calls to the Olho Vivo API (issue 002).
- Writing files and the collection loop (issue 003).
- Docker and `docker compose` (issue 004).
- `pre-commit` and `mypy`, which are optional in the plan.
