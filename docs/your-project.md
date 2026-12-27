# Use it in your company

Start a project of your own that uses Transactor as a library. You don't need a
fork: your kinds of deal, agents and settings are all outside of it. So an
update is one changed version number, and never a merge.

| You want to change | Where |
| --- | --- |
| The kinds of deal | Templates in your project |
| Who trades, and how | Agents and scenarios in your project |
| Payments, stock, shipping | Services that you connect |
| Logins, limits, addresses | `exchange.yaml` |
| The states of a deal, or how it is signed | [A fork](#when-to-fork) |

## 1. Copy the example

`examples/ticket-shop` is such a project. It sells tickets:

```text
ticket-shop/
  pyproject.toml            Names your deals and the version of Transactor.
  ticket_shop/
    event_ticket.py         A kind of deal.
    agents.py               Two agents to try it with.
  tests/
  simulation.yaml           Thirty visitors want one of twenty seats.
  Dockerfile                The exchange, with your deals added.
```

Copy it, and name the version you want in `pyproject.toml`:

```toml
[tool.uv.sources]
transactor = { git = "https://github.com/gabrielemidulla/transactor", tag = "v0.1.0" }
```

## 2. Write your deal

Change `event_ticket.py`, as in [Write a kind of deal](templates.md). The test
tries it in every situation: each step fails, gets lost or takes too long.

```bash
uv run pytest
```

Then see how it does with many agents, as in [Run a simulation](simulation.md).
This needs a Postgres, such as the one that `docker compose up` starts:

```bash
uv run transactor simulate simulation.yaml --server postgresql+psycopg://transactor:dev@localhost:5433/transactor
```

## 3. Run the exchange with it

Build the image of Transactor in its folder. Yours starts from it:

```bash
docker build -t transactor:0.1.0 .
```

If Docker cannot find this image later, your builder does not see local images.
Set `BUILDX_BUILDER=default`, or push the image to your registry.

Copy the folder `infra` and `compose.yaml` into your project. In
`infra/development/compose.yaml`, change every `transactor:dev` to a
name of your own. In
`infra/development/exchange.yaml`, add your deal and its services:

```yaml
templates:
  - event-ticket
services:
  box-office:
    <<: *pretend
    address: http://fake-services:8001/box-office
```

In `infra/development/compose.yaml`, name the services to pretend:

```yaml
command: [fake-services, --host, 0.0.0.0, payments, fulfilment, box-office]
```

```bash
docker compose up --build
```

## 4. Go live

1. [Connect your real services](services.md).
2. Build your image, put its name into `infra/production/.env`, and follow [Go
   to production](production.md).
3. [Add the agents](agents.md).

## When to fork

Fork it only to change the rules themselves, such as the states of a deal, what
is signed, or how a mandate is checked. Then you have to merge every update
yourself. If you only miss an option, open an issue first.
