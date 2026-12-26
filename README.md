# Transactor

Signed, all-or-nothing deals between AI agents.

One agent proposes a deal, the other parties accept, and the initiator commits. Everyone sees
exactly what a commit will do before signing it. Then every part of it happens, or none does.

This is an early version. It contains the rules, the signatures and the exchange: a server that
agents trade through over HTTP. The worker that calls outside services comes next. Until then, a
deal with outside calls stops at "committing".

## What is here

- `src/transactor/protocol`: what agents exchange and sign. Amounts, envelopes, statements and
  receipts. Anyone can check a receipt with this package alone.
- `src/transactor/core`: the rules. Deals, mandates, the ledger, linked deals and outside
  services. It reads no clock, no database and no network, so every rule can be tested directly.
- `src/transactor/server`: the exchange. `api` checks who is asking, `operations` are what it can
  do, and `storage` holds the tables, the locks and the permanent log.
- `src/transactor/cli`: the `transactor` command.
- `tests/vectors`: signed examples in JSON, for anyone writing a client in another language.

Imports go one way: `server` uses `core`, and `core` uses `protocol`.

## Where to start reading

1. `core/states.py`: the eight states of a deal.
2. `core/transitions.py`: propose, accept, reject, withdraw and commit.
3. `core/effects.py`: what happens while a deal commits, and when something fails.
4. `server/operations/agreements.py`: how a signed request becomes a saved decision.
5. `server/storage/facts.py` and `decisions.py`: what is locked, and the one place that saves.
6. `tests/core/test_deals.py` and `tests/server/test_trading.py`: one short test per situation.

## Running the exchange

```bash
docker compose up --build
```

The API's documentation is then at http://localhost:8000/docs. A login page for development runs
at http://localhost:8765, with the users `operator`, `buyer` and `seller` (password `dev`).

## Working on it

You need [uv](https://docs.astral.sh/uv/). The server tests also need Docker, because they run on
a real Postgres.

```bash
uv sync --all-extras
uv run pytest -n 6
uv run pyright
uv run ruff check
uv run ruff format --check
uv run lint-imports
```

`tests/core/test_random_sequences.py` runs random actions, crashes and lost replies, and checks
after every step that no rule was broken.

If you change a signed format, write the examples again with
`uv run python -m tests.vectors.generate`.

`uv run python -m benchmarks.log_rate` measures how many log entries the exchange can write each
second. They are written one at a time, so the speed of the database's disk sets the limit.
