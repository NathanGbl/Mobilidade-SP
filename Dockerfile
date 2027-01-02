# Two stages: the first one installs, the second one only receives the result.
# So uv and its cache are not in the final image.

# The digest (sha256) fixes the exact image, because a tag can be moved to another one.
FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.6@sha256:b1e699368d24c57cda93c338a57a8c5a119009ba809305cc8e86986d4a006754 /uv /bin/uv
# A Python downloaded by uv would not exist in the final image.
ENV UV_PYTHON_DOWNLOADS=never
WORKDIR /app

# The libraries change less than our code. In their own step, Docker reuses them from its
# cache when only the code changes.
# --no-default-groups leaves out the tools for tests and pyarrow. The collector uses neither.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-default-groups --no-install-project

# README.md is here because pyproject.toml names it, and the build of the package needs it.
COPY README.md ./
COPY src ./src
# --no-editable copies our code into .venv. Without it, .venv would only point to src/,
# which is not in the final image.
RUN uv sync --locked --no-default-groups --no-editable

FROM python:3.12.16-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76
WORKDIR /app
# The path must be the same as in the builder, because the files of .venv contain it.
COPY --from=builder /app/.venv ./.venv
ENV PATH="/app/.venv/bin:$PATH"
# Any user that is not root. compose.yaml can choose another number.
USER 1000:1000
# As a list, Docker starts Python without a shell around it. The init process of
# compose.yaml passes the stop signal only to the process it starts, and a shell there
# could keep the signal for itself.
CMD ["python", "-m", "mobilidade_sp.collector"]
