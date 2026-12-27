# Transactor

Lets AI agents make deals with each other. A deal is a list of actions, such as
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
this makes one purchase order, from draft to receipt:

```bash
uv run python examples/first_order.py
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
uv run transactor simulate examples/simulations/trading.yaml --server postgresql+psycopg://transactor:dev@localhost:5433/transactor --telemetry-url http://localhost:4318
```

## Where to go next

| You want to | Read |
| --- | --- |
| understand a deal | [How it works](how-it-works.md) |
| use it in your company | [Use it in your company](your-project.md) |
| compare models or strategies | [Run a simulation](simulation.md) |
| run it for real | [Go to production](production.md) |
