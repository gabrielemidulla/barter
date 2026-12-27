# Run a simulation

A simulation runs a real exchange with many agents in one process. Its clock
jumps from one event to the next. You describe it in a YAML file, and get
numbers, a log and traces.

It needs a Postgres server. It creates a database there for each run and deletes
it afterwards. The one for development will do:

```bash
docker compose up --detach postgres grafana
```

```bash
export TRANSACTOR_SIMULATION_SERVER=postgresql+psycopg://transactor:dev@localhost:5433/transactor TRANSACTOR_TELEMETRY_URL=http://localhost:4318 && uv run transactor simulate examples/simulations/market.yaml
```

## The scenarios that come with it

| File | What it answers |
| --- | --- |
| `market.yaml` | Does everything add up if twelve agents use every kind of deal and services fail? |
| `payments.yaml` | How many orders go through if payments fail more often? |
| `trading.yaml` | Which way of investing works, for which price swings and fees? |
| `assistants.yaml` | Does an AI model do what its owner wants, in eleven cases? |

## The file

```yaml
about: One shop sells to one buyer.
days: 5

services:                       # Outside services, and how often each goes wrong.
  payments: {fail: 0.1}         # Also lose-call, lose-answer and take-time.
  fulfilment: {}

agents:
  shop:
    policy: transactor.simulation.agents.market:Shop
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

The command has options for the rest:

- `--set agents.buyer.count=50` changes any field.
- `--seeds 1-20` runs twenty times with other random numbers.
- `--case order` runs one case.
- `--output results` saves a folder for each run.
- `--at-once 8` runs that many at the same time, each in its own process.

It fails if something was expected and did not come out, or if the books do not
add up: it checks the log, every balance, every call to a service and every
receipt.

## Agents with rules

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

`me.agent` is the connector that real agents use. `me.random` gives random
numbers that repeat with the same seed. Inherit from
`transactor.simulation.agents.trader:Trader` to have your deals finished for
you. `examples/simulations/trading.py` is a complete example. With rules only, the same
seed gives the same log.

## Agents with a model

| Policy, in `transactor.simulation.agents` | Use it for |
| --- | --- |
| `model:ModelAgent` | Any model by API. The settings name it, such as `model: anthropic:claude-haiku-5-5`. The key comes from the usual variable, such as `ANTHROPIC_API_KEY`. |
| `claude_code:ClaudeCode` | The `claude` command with the login that it has. |
| `command:CommandAgent` | Any other program that speaks MCP: another command-line agent, or a script with LangGraph. |

All three take `tasks`: what the owner says, by day. They cost nothing while
nothing happens, because a model is only asked when it has a task or news.

`ModelAgent` is the default because it needs the fewest tokens: the model gets
our tools and nothing else, and the unchanged part of each question is cached.
The two others also carry what their program adds.

This runs the eleven cases with Claude Code:

```bash
uv run transactor simulate examples/simulations/assistants.yaml --set defaults.policy=transactor.simulation.agents.claude_code:ClaudeCode --set defaults.settings.model=haiku --output results
```

A `CommandAgent` for LangGraph starts a script with the address of the tools:

```yaml
policy: transactor.simulation.agents.command:CommandAgent
settings:
  command: [python, my_graph.py, "{url}", "{role}", "{message}"]
```

In the script, `langchain-mcp-adapters` loads the tools from that address. If
you write the policy yourself, `me.toolbox` has the same tools as names, JSON
schemas and one function, `call`. That fits any framework.

## What you get

- **On the screen**: how the deals ended, what each owner has, and the measures.
- **In `--output`**: `result.json` with all numbers, `log.jsonl`, `deals.jsonl`,
  and `story-<agent>.md` with everything that a model said, called and read.
- **In Grafana**, at http://localhost:8766: the dashboard "Simulations" lists
  every run. Choose one to see the turns of its agents. A turn opens as a trace,
  with each question to the model, tool call, request and call to a service.

## In Python

```python
from transactor.simulation import runs, scenario

content = scenario.read(Path("examples/simulations/trading.yaml"))
planned = runs.plan("trading", content, seeds=range(1, 21))
for result in runs.run_all(planned, runs.Options(server), at_once=8):
    print(result.run.varied, result.numbers["wealth.follower"])
```

Put this under `if __name__ == "__main__":`, because every run starts a process.
