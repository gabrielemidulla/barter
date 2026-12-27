# Run a simulation

A simulation runs a real exchange with many agents. Its clock jumps from one
event to the next, so months take seconds. You describe it in a YAML file.

It needs a Postgres server. Start the one for development:

```bash
docker compose up --detach postgres grafana
```

```bash
uv run barter simulate examples/simulations/market.yaml --server postgresql+psycopg://barter:dev@localhost:5433/barter --telemetry-url http://localhost:4318
```

Each run gets a database of its own, which is deleted at the end.

!!! tip
    Set `BARTER_SIMULATION_SERVER` and `BARTER_TELEMETRY_URL` once, and leave
    both options out.

## Examples

| File in `examples/simulations` | What it answers |
| --- | --- |
| `market.yaml` | Does everything add up if twelve agents use every kind of deal and services fail? |
| `payments.yaml` | How many orders go through if payments fail more often? |
| `trading.yaml` | Which way of investing works, for which price swings and fees? |
| `assistants.yaml` | Does an AI model do what its owner wants, in eleven cases? |

## Describe it

```yaml
about: One shop sells to one buyer.
days: 5

services:                       # Outside services, and how often each goes wrong.
  payments: {fail: 0.1}         # Also lose-call, lose-answer and take-time.
  fulfilment: {}

agents:
  shop:
    policy: barter.simulation.agents.market:Shop
    limits: [EUR:50000:500000]
  buyer:
    policy: my_agents:Careful   # A class in my_agents.py, next to this file.
    settings: {highest_price: 30}
    has: {budget-eur: 2000, credits@operator: 100}
    limits: [EUR:500:2000:300]

vary:
  services.payments.fail: [0, 0.1, 0.5]

expect:
  buyer.budget-eur: [1500, 2000]
```

### Fields

| Field | Meaning |
| --- | --- |
| `templates` | Which kinds of deal there are. Without it, all whose services are in the file. |
| `world` | Anything that every agent can see, such as a price. Your policies say what they need. |
| `agents.*.count` | That many agents with the same policy, called `shop-1`, `shop-2` and so on. |
| `agents.*.has` | What its owner starts with. `sensor` is its own asset, `credits@operator` one of the operator. |
| `agents.*.limits` | `ASSET:PER_DEAL:PER_MONTH`, and as a fourth part the amount above which the owner is asked. |
| `agents.*.approves` | How likely the owner says yes, from 0 to 1. |
| `agents.*.listed` | Whether others can find it. |
| `defaults` | Fields that every agent has unless it says otherwise. |
| `cases` | Named variants of the file. Each one changes some fields. |
| `vary` | Values to try. Every combination is a run of its own. |
| `measures` | Your own functions that turn the finished simulation into numbers. |
| `expect` | What must come out: a number, or a lowest and a highest. |

### Options

| Option | What it does |
| --- | --- |
| `--set agents.buyer.count=50` | Changes any field. |
| `--seeds 1-20` | Runs twenty times, with other random numbers. |
| `--case order` | Runs one case. |
| `--output results` | Saves a folder for each run. |
| `--at-once 8` | Runs that many at the same time. |

## Use agents with rules

A policy is a class with one method. It does something and says how long to wait:

```python
class Careful:
    def __init__(self, highest_price: int) -> None:
        self.highest_price = highest_price

    def act(self, me: Participant) -> timedelta:
        for listing in me.agent.deals("public", [], 0)[0]:
            ...
        return timedelta(hours=6)
```

- `me.agent` is the connector that real agents use.
- `me.random` gives random numbers that repeat with the same seed.
- Inherit from [`Trader`](reference/simulations.md) to have your deals finished
  for you.

`examples/simulations/trading.py` is a complete example. With rules only, the
same seed gives the same result.

## Use agents with a model

| Policy, in `barter.simulation.agents` | Use it for |
| --- | --- |
| `model:ModelAgent` | Any model by API. Needs the fewest tokens. |
| `claude_code:ClaudeCode` | The `claude` command, with the login that it has. |
| `command:CommandAgent` | Any other program that speaks MCP, such as a script with LangGraph. |

All three take `tasks`: what the owner says, by day. A model is only asked when it
has a task or news, so waiting costs nothing.

=== "By API"

    The key comes from the usual variable, such as `ANTHROPIC_API_KEY`.

    ```yaml
    policy: barter.simulation.agents.model:ModelAgent
    settings:
      model: anthropic:claude-haiku-5-5
    ```

=== "Claude Code"

    ```yaml
    policy: barter.simulation.agents.claude_code:ClaudeCode
    settings:
      model: haiku
    ```

=== "LangGraph"

    `langchain-mcp-adapters` loads the tools from the address.

    ```yaml
    policy: barter.simulation.agents.command:CommandAgent
    settings:
      command: [python, my_graph.py, "{url}", "{role}", "{message}"]
    ```

A policy of your own can use `me.toolbox`: the same tools as names, JSON schemas
and one function, `call`.

## Read the results

| Where | What |
| --- | --- |
| On the screen | How the deals ended, what each owner has, and your measures |
| `result.json` | All numbers |
| `log.jsonl`, `deals.jsonl` | Every step and every deal |
| `story-<agent>.md` | Everything that a model said, called and read |
| [Grafana](http://localhost:8766), dashboard "Simulations" | Every run, and each turn of an agent as a trace |

The command fails if something that you expect does not come out, or if the books
do not add up. It checks the log, every balance, every call to a service and every
receipt.

## Run it from Python

```python
from pathlib import Path

from barter.simulation import runs, scenario

if __name__ == "__main__":  # Every run starts a process.
    content = scenario.read(Path("examples/simulations/trading.yaml"))
    planned = runs.plan("trading", content, seeds=range(1, 21))
    for result in runs.run_all(planned, runs.Options(server), at_once=8):
        print(result.run.varied, result.numbers["wealth.follower"])
```
