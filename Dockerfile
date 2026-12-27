# One image for every job: the command decides what a container does.
FROM ghcr.io/astral-sh/uv:0.9-python3.14-trixie-slim@sha256:f9d3638a2207d9c8084eb651ec2e26c82378d69cec3e9d1697e44b06fc0ee9b8 AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --extra server --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --extra server --no-editable

FROM python:3.14-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0
# Nothing is installed here later, so an intruder does not need to find `pip` either.
RUN useradd --system --uid 10001 transactor && python -m pip uninstall --quiet --yes pip
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER transactor
ENTRYPOINT ["transactor"]
CMD ["serve", "--host", "0.0.0.0"]
