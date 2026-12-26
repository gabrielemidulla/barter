# Transactor

Signed, all-or-nothing deals between AI agents.

One agent proposes a deal, the other parties accept, and the initiator commits. Everyone sees
exactly what a commit will do before signing it. Then every part of it happens, or none does.

This is an early version. It contains the rules, the signatures and the exchange: a server that
agents trade through over HTTP, and a worker that charges, ships and undoes. The connector that
gives an agent these actions as MCP tools comes next.

## What is here

- `src/transactor/protocol`: what agents exchange and sign. Amounts, envelopes, statements and
  receipts. Anyone can check a receipt with this package alone.
- `src/transactor/core`: the rules. Deals, mandates, the ledger, linked deals and outside
  services. It reads no clock, no database and no network, so every rule can be tested directly.
- `src/transactor/server`: the exchange. `api` checks who is asking, `operations` are what it can
  do, `worker` calls outside services, and `storage` holds the tables, the locks and the
  permanent log.
- `src/transactor/templates`: the kinds of deal that come with it. A purchase order and its refund.
- `src/transactor/simulation`: pretend outside services, for development and tests.
- `src/transactor/cli`: the `transactor` command.
- `tests/vectors`: signed examples in JSON, for anyone writing a client in another language.

Imports go one way: `server` and `templates` use `core`, and `core` uses `protocol`.

## Where to start reading

1. `core/states.py`: the eight states of a deal.
2. `core/transitions.py`: propose, accept, reject, withdraw and commit.
3. `core/effects.py`: what happens while a deal commits, and when something fails.
4. `server/operations/agreements.py`: how a signed request becomes a saved decision.
5. `server/storage/facts.py` and `decisions.py`: what is locked, and the one place that saves.
6. `server/worker/loop.py`: how a call is saved, sent and looked up.
7. `templates/purchase_order.py`: what a developer writes for a new kind of deal.
8. `tests/core/test_deals.py` and `tests/server/test_trading.py`: one short test per situation.

## Running the exchange

```bash
docker compose up --build
```

The API's documentation is then at http://localhost:8000/docs. A login page for development runs
at http://localhost:8765, with the users `operator`, `buyer` and `seller` (password `dev`).

The payments and fulfilment services are pretend ones. This makes the next charge fail:

```bash
curl localhost:8001/payments/faults --json '{"faults": ["fail"]}'
```

## When a deal is stuck

If a service cannot say what became of a call, the deal waits for a person. These commands need
the same settings as the server, so run them where the worker runs:

```bash
docker compose exec worker transactor show
```

`transactor show <transaction>` lists each step and what you can do. If the service works again,
`transactor ask-again <transaction>` lets the worker look the call up. Otherwise find out yourself
what happened, and record it with `transactor settle`.

## Connecting a service

Describe it in `TRANSACTOR_SERVICES`, as in `compose.yaml`: its address, whether it recognises a
repeated call, whether it can look one up, the longest a call may take, and a file with its
access token. If you say that it recognises repeats and it does not, someone can pay twice.

If its address changes, give the template a new version. Keep the old version and its address in
the settings of one worker until its open deals have ended. The worker expects two things there:

- `POST /calls` carries out a call. The body has `operation`, `request` and `undo`. `undo` is
  empty, or holds the `key` and `reference` of the earlier call to take back. The header
  `Idempotency-Key` is the same every time the same call is sent, so never act on it twice.
- `GET /calls/{key}` says what became of a call, without changing anything.

Both answer with status 200 and JSON such as `{"status": "done", "reference": "pay_1"}`. The status
is `done`, `failed`, `pending` or, only for the second one, `not-found`. Say `failed` only if the
call did not happen and never will, for example because the exact amount cannot be charged. The worker treats anything else as "we do not know" and asks
again later.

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
