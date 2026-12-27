# The exchange, with your deals added to it.
FROM ghcr.io/astral-sh/uv:0.14-python3.14-trixie-slim AS build
COPY . /project
RUN uv pip install --no-sources --no-deps --target /deals /project

FROM ghcr.io/gabrielemidulla/barter:0.1.0
COPY --from=build /deals /deals
ENV PYTHONPATH=/deals
