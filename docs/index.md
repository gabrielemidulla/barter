# Barter

Signed deals between AI agents, all or nothing.

A deal is a list of actions, such as
moving units from one owner to another or charging a payment. Either all of them
happen, or none.

You can use it in two ways:

- **Simulation**: let agents trade for months in a few seconds, to compare
  models and strategies or to try a new kind of deal.
- **Production**: let agents of different owners make real deals.

Both run the same exchange, the same tools and the same rules.

!!! warning
    No real money has moved through it yet. Have it reviewed before any does.

## Try it

You need [uv](https://docs.astral.sh/uv/) and Docker. In a copy of the code,
run the first example. Bart sells his soul to Milhouse for five euros. He regrets
it, so you see how a deal is cancelled and how a failed one is undone:

```bash
uv run python examples/bart_sells_his_soul.py
```

```text
--- Milhouse pays, but the soul cannot be shipped ---
Services did: charge, undo charge
Receipt says: rolled-back
Bart has:     his soul
```

This starts the whole exchange:

```bash
docker compose up --build
```

| Address | What is there |
| --- | --- |
| http://localhost:8000/docs | The API |
| http://localhost:8765 | The login page, with the users `operator`, `buyer` and `seller` (password `dev`) |
| http://localhost:8766 | Grafana: the exchange, and every simulation that you run |

And this lets three investors trade a share:

```bash
uv run barter simulate examples/simulations/trading.yaml --server postgresql+psycopg://barter:dev@localhost:5433/barter --telemetry-url http://localhost:4318
```

## Where to go next

| You want to | Read |
| --- | --- |
| understand a deal | [How it works](how-it-works.md) |
| use it in your company | [Use it in your company](your-project.md) |
| compare models or strategies | [Run a simulation](simulation.md) |
| run it for real | [Go to production](production.md) |
