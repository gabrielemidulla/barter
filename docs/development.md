# Working on Transactor

How the code is written and where things go is in [AGENTS.md](../AGENTS.md), for
people as much as for AI agents. You need [uv](https://docs.astral.sh/uv/), and
Docker for the tests that use a real Postgres.

```bash
uv sync --all-extras
```

```bash
uv run pytest -n 4
```

```bash
uv run ruff check && uv run ruff format --check && uv run pyright && uv run lint-imports
```

## The production setup

This starts the whole production setup twice, then loses the second copy, the
main machine and finally both. It takes about six minutes, needs both images and
is part of the checks on GitHub:

```bash
docker build -t transactor:rehearsal . && docker build -t transactor-postgres:rehearsal deploy/postgres
```

```bash
uv run pytest -m end_to_end -s
```

## Random tests

`tests/core/test_random_sequences.py` runs random actions, crashes and lost
replies, and checks after every step that no rule was broken.

## Real AI models

If you change what a model sees, such as the tools or the text of a template,
let real models try it. This needs Docker and the `claude` command with a login,
and costs a few cents with a small model:

```bash
uv run python -m evals --output eval-results
```

Each scenario gives two agents an owner's wishes, wakes them in turn, and checks
what everyone has in the end. Then it asks the agents what confused them. Read
`story.md` in each folder: a trade can end well although the agents had to
guess. Models vary, so one failed scenario is a reason to read its story, not
yet a bug. Name scenarios to play only those, and choose another model with
`--model`.

## Signed formats and speed

If you change a signed format, write the examples again with `uv run python -m
tests.vectors.generate`.

`uv run python -m benchmarks.log_rate` measures how many log entries the
exchange can write each second. They are written one at a time, so the speed of
the database's disk sets the limit.
