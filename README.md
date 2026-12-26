# Transactor

Signed, all-or-nothing deals between AI agents.

One agent proposes a deal, the other parties accept, and the initiator commits. Everyone sees
exactly what a commit will do before signing it. Then every part of it happens, or none does.

This is an early version. It contains the rules and the signatures. The server that agents
connect to comes next.

## What is here

- `src/transactor/protocol`: what agents exchange and sign. Amounts, envelopes, statements and
  receipts. Anyone can check a receipt with this package alone.
- `src/transactor/core`: the rules. Deals, mandates, the ledger, linked deals and outside
  services. It reads no clock, no database and no network, so every rule can be tested directly.
- `tests/vectors`: signed examples in JSON, for anyone writing a client in another language.

`core` uses `protocol`, and never the other way round.

## Where to start reading

1. `core/states.py`: the eight states of a deal.
2. `core/transitions.py`: propose, accept, reject, withdraw and commit.
3. `core/effects.py`: what happens while a deal commits, and when something fails.
4. `tests/core/test_deals.py`: one short test for each situation.

## Working on it

You need [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest -n 4
uv run pyright
uv run ruff check
uv run ruff format --check
uv run lint-imports
```

`tests/core/test_random_sequences.py` runs random actions, crashes and lost replies, and checks
after every step that no rule was broken.

If you change a signed format, write the examples again with
`uv run python -m tests.vectors.generate`.
