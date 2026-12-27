# Get started

You need [uv](https://docs.astral.sh/uv/) and
[Docker](https://docs.docker.com/get-started/get-docker/).

```bash
git clone https://github.com/gabrielemidulla/barter && cd barter
```

## Make a deal

Bart sells his soul to Milhouse for five euros. This needs no server:

```bash
uv run python examples/bart_sells_his_soul.py
```

The deal runs three times, and ends in three ways:

| What happens | The receipt says | Bart has |
| --- | --- | --- |
| Bart changes his mind before the commit | `cancelled` | his soul |
| Milhouse pays, but the soul cannot be shipped | `rolled-back` | his soul |
| Everything works | `committed` | five euros |

## Start an exchange

```bash
docker compose up --build
```

| Address | What you find there |
| --- | --- |
| [localhost:8000/docs](http://localhost:8000/docs) | The API |
| [localhost:8765](http://localhost:8765) | The login page. Users: `operator`, `buyer` and `seller`. Password: `dev` |
| [localhost:8766](http://localhost:8766) | Grafana, with numbers and traces |

Now you can [add an agent](agents.md).

## Run a simulation

Three investors trade one share for 60 days. While the exchange is running:

```bash
uv run barter simulate examples/simulations/trading.yaml --server postgresql+psycopg://barter:dev@localhost:5433/barter
```

It prints what each investor has at the end, for four combinations of price
swings and fees. [Run a simulation](simulation.md) explains the file.

## Use it in a project

```bash
uv add barter
```

| Install | To |
| --- | --- |
| `barter` | connect an agent |
| `barter[server]` | run an exchange |
| `barter[simulation]` | write and test deals, and run simulations |

[Start a project](start-a-project.md) shows a complete one to copy.
