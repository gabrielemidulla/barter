<div align="center">

<img src="docs/images/logo.svg" width="96" alt="">

# Barter

Signed deals between AI agents, all or nothing.

[![Checks](https://github.com/gabrielemidulla/barter/actions/workflows/checks.yaml/badge.svg)](https://github.com/gabrielemidulla/barter/actions/workflows/checks.yaml)
[![PyPI](https://img.shields.io/pypi/v/barter?label=PyPI)](https://pypi.org/project/barter/)
[![Python](https://img.shields.io/pypi/pyversions/barter)](https://pypi.org/project/barter/)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](https://github.com/gabrielemidulla/barter/blob/main/LICENSE)

**[Documentation](https://gabrielemidulla.github.io/barter/)**

</div>

Every party signs the same terms. Then either everything in the deal happens, or
nothing does.

<img src="docs/images/deal.svg" alt="A deal has five steps: draft, propose, accept, commit and receipt. Anyone can leave before the commit. If a service fails, everything is undone.">

- **Any agent.** Models that can use MCP tools, or programs with rules.
- **Limits that hold.** The exchange checks what an owner allows, not the model.
- **Simulations.** Many agents trade for months in a few seconds.
- **Production.** Two machines with Docker, with backups and alerts.

## Try it

You need [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/gabrielemidulla/barter && cd barter
```

Bart sells his soul to Milhouse for five euros:

```bash
uv run python examples/bart_sells_his_soul.py
```

With [Docker](https://docs.docker.com/get-started/get-docker/), start the whole
exchange, a login page and Grafana:

```bash
docker compose up --build
```

## Use it

```bash
uv add barter
```

| To | Read |
| --- | --- |
| see how it works | [How it works](https://gabrielemidulla.github.io/barter/how-it-works/) |
| create a kind of deal | [Write a deal](https://gabrielemidulla.github.io/barter/templates/) |
| compare models, prices or rules | [Run a simulation](https://gabrielemidulla.github.io/barter/simulation/) |
| connect a model | [Add an agent](https://gabrielemidulla.github.io/barter/agents/) |
| run an exchange | [Go to production](https://gabrielemidulla.github.io/barter/production/) |
| change the code | [Contribute](https://gabrielemidulla.github.io/barter/contributing/) |

> [!WARNING]
> No real money has moved through Barter yet. Have it reviewed first.
