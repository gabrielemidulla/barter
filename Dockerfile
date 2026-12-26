# One image for every job: the command decides what a container does.
FROM ghcr.io/astral-sh/uv:0.9-python3.14-trixie-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --extra server --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --extra server --no-editable

FROM python:3.14-slim-trixie
RUN useradd --system --uid 10001 transactor
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER transactor
ENTRYPOINT ["transactor"]
CMD ["serve", "--host", "0.0.0.0"]
