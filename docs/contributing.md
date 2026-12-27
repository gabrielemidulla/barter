# Contribute

[`AGENTS.md`](https://github.com/gabrielemidulla/barter/blob/main/AGENTS.md) says
how the code is written and where things go. You need
[uv](https://docs.astral.sh/uv/), and Docker for the tests that use a real
Postgres.

```bash
uv run pytest -n 4
```

```bash
uv run ruff check && uv run ruff format --check && uv run pyright && uv run lint-imports
```

## If you change what a model sees

That is the tools, or the text of a template. Let a real model try it. This
costs a few cents with a small model:

```bash
uv run barter simulate examples/simulations/assistants.yaml --output results
```

[Run a simulation](simulation.md) says which models you can use. Read the stories
too: a deal can end well although the agents had to guess. Models vary, so one
failed case is a reason to read its story, not yet a bug.

## If you change the production setup

This starts the setup for production twice. Then it loses the second copy, the
main machine, and finally both. It takes about six minutes and also runs on
GitHub:

```bash
docker build -t barter:rehearsal . && docker build -t barter-postgres:rehearsal infra/production/postgres
```

```bash
uv run pytest -m end_to_end -s
```

## If you change the documentation

This shows the website at http://localhost:8010, and again after every change:

```bash
uv run --group docs zensical serve
```

The pages are in `docs`. Code on them comes from files that the tests run: put
`--8<-- [start:name]` and `--8<-- [end:name]` around the part to show.

If you add a page, also add it to `docs/llms.txt`, which lists all of them for AI
agents.

## If you change a dashboard

Change it in Grafana, export it as JSON, and replace the file in
`infra/development/dashboards` or `infra/production/monitoring/dashboards`.

## If you change a signed format

Give it a new name, as AGENTS.md says, and write the examples again:

```bash
uv run python -m tests.vectors.generate
```

## Release a version

Set the version in `pyproject.toml`, `infra/production/example.env`,
`examples/ticket-shop/Dockerfile` and `docs/production.md`, run `uv lock`, merge
that, and push a tag. The rest happens on GitHub: the package
goes to PyPI, and both images to GitHub's registry.

```bash
git tag v0.1.0 && git push origin v0.1.0
```

## How many deals it can take

Log entries are written one at a time, so the speed of the database's disk sets
the limit. This measures it:

```bash
uv run python -m tests.benchmarks.log_rate
```
