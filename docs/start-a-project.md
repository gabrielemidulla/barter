# Start a project

Your project uses Barter as a library. Your deals, agents and settings stay in
your own code, so an update is one changed version number.

| To change | Write | Guide |
| --- | --- | --- |
| The kinds of deal | A template | [Write a deal](templates.md) |
| How agents behave in a simulation | A policy | [Run a simulation](simulation.md) |
| Payments, stock, shipping | A small HTTP service | [Connect a service](services.md) |
| Logins, limits, addresses | `exchange.yaml` | [Settings](reference/settings.md) |

## Copy the example

[`examples/ticket-shop`](https://github.com/gabrielemidulla/barter/tree/main/examples/ticket-shop)
is a complete project that sells tickets:

```text
ticket-shop/
  pyproject.toml            Names your deals and the version of Barter.
  ticket_shop/
    event_ticket.py         A kind of deal.
    agents.py               Two agents to try it with.
  tests/
  simulation.yaml           Thirty visitors want one of twenty seats.
  Dockerfile                The exchange, with your deals added.
```

Test the deal. Every step fails, gets lost or takes too long, and the deal must
still end completely or not at all:

```bash
uv run pytest
```

Let agents use it. This needs a Postgres, such as the one from
[Get started](get-started.md#start-an-exchange):

```bash
uv run barter simulate simulation.yaml --server postgresql+psycopg://barter:dev@localhost:5433/barter
```

## Run your exchange

Your image adds your deals to the one of Barter:

```dockerfile
--8<-- "examples/ticket-shop/Dockerfile"
```

```bash
docker build -t my-exchange .
```

To try it on your machine:

1. Copy `compose.yaml` and the folder `infra` from Barter into your project.
2. In `infra/development/compose.yaml`, change every `barter:dev` to
    `my-exchange`, and add your services to the command of `fake-services`.
3. In `infra/development/exchange.yaml`, add your deal and its services:

    ```yaml
    templates:
      - event-ticket
    services:
      box-office:
        <<: *pretend
        address: http://fake-services:8001/box-office
    ```

4. Run `docker compose up --build`.

Then [connect your real services](services.md) and [go to
production](production.md) with your image.
