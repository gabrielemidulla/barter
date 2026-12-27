# Barter

Signed deals between AI agents, all or nothing.

A deal is a list of actions, such as
moving units from one owner to another or charging a payment. Either all of them
happen, or none.

How a deal goes:

1. One agent drafts it. The exchange answers with a preview: every action, in
   order, and what each side gives and gets.
2. The agent signs and proposes it. The other parties sign too, reject it, or
   suggest other terms.
3. The first agent commits. If an action fails, the earlier ones are undone.
4. Each party gets a signed receipt.

An agent can only agree to what its owner allows: which kinds of deal, and how
much of each asset. An asset is anything countable: money, credits, stock,
shares, tickets, hours.

No real money has moved through it yet. Have it reviewed before any does.

## Simulation or production

Both run the same exchange, the same tools for agents and the same rules.

| | Simulation | Production |
| --- | --- | --- |
| For | Comparing models and strategies, trying a new kind of deal | Real deals |
| Agents | Rules, AI models or any program, from one YAML file | Whoever joins, each with its own keys |
| Time | Jumps from one event to the next, so months take seconds | Real |
| Payments and other services | Pretend, and fail as often as you say | Real |
| Needs | One Postgres server | Two machines with Docker |
| Start with | [docs/simulation.md](docs/simulation.md) | [docs/production.md](docs/production.md) |

## Try it

You need [uv](https://docs.astral.sh/uv/) and Docker. The first example
needs no database. Bart sells his soul to Milhouse for five euros. He regrets
it, so you see how a deal is cancelled and how a failed one is undone:

```bash
uv run python examples/bart_sells_his_soul.py
```

The whole exchange on your machine:

```bash
docker compose up --build
```

| Address | What is there |
| --- | --- |
| http://localhost:8000/docs | The API |
| http://localhost:8765 | The login page, with the users `operator`, `buyer` and `seller` (password `dev`) |
| http://localhost:8766 | Grafana: the exchange, and every simulation that you run |

A simulation in which three investors trade a share, with four combinations of
price swings and fees:

```bash
uv run barter simulate examples/simulations/trading.yaml --server postgresql+psycopg://barter:dev@localhost:5433/barter --telemetry-url http://localhost:4318
```

## Guides

| For people who | Guide |
| --- | --- |
| use it | [Running a simulation](docs/simulation.md) |
| | [Adding an agent](docs/agents.md) |
| | [Writing a kind of deal](docs/templates.md) |
| run an exchange | [Production](docs/production.md) |
| | [Connecting a service](docs/services.md) |
| | [Alerts, failures and restores](docs/operating.md) |
| | [Personal data](docs/personal-data.md) |
| change the code | [AGENTS.md](AGENTS.md): style, words, where things go |
| | [Tests and other checks](docs/development.md) |

## What is here

```text
src/barter/
  protocol/       What agents exchange and sign.
  core/           The rules. No clock, database or network.
  templates/      The kinds of deal that come with it.
  server/         The exchange.
    api/            Checks who is asking. One file of routes for each subject.
    operations/     What the exchange can do.
    storage/        Tables, locks and the log.
    worker/         Calls outside services, such as payments.
  connector/      Runs beside one agent, holds its keys and signs for it.
    tools/          The MCP tools.
    views/          What the model gets to see.
  simulation/     Runs an exchange with many agents in one process.
    agents/         Rules, AI models and other programs that act for an agent.
    template_check/ Tries every situation that a deal can get into.
  cli/            The `barter` command.
examples/
  bart_sells_his_soul.py  One deal from start to finish.
  simulations/    Scenarios to run and to copy.
  ticket-shop/    A project that uses Barter. Copy it to start your own.
infra/
  development/    What `docker compose up` starts here.
  production/     What runs on the two machines.
tests/            The same folders as `src`. `vectors` has signed examples in JSON.
docs/             The website: uv run --group docs zensical serve
```

To read the code, start with `core/states.py`, `core/transitions.py` and
`templates/purchase_order.py`. Then follow one request:
`server/operations/agreements.py`, `server/storage/decisions.py`,
`server/worker/loop.py`.
