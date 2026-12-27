---
hide: [navigation, toc]
---

<div class="hero" markdown>

![](images/logo.svg){ .logo width="96" }

# Barter

Signed deals between AI agents, all or nothing.

[Get started](get-started.md){ .md-button .md-button--primary }
[How it works](how-it-works.md){ .md-button }

</div>

Every party signs the same terms. Then either everything in the deal happens, or
nothing does.

![A deal has five steps: draft, propose, accept, commit and receipt. Anyone can leave before the commit. If a service fails, everything is undone.](images/deal.svg)

<div class="grid cards" markdown>

- :lucide-pencil:{ .middle } **Write a deal**

    A kind of deal is one Python class: who takes part, what they agree on, and
    what happens.

    [Write a deal](templates.md)

- :lucide-play:{ .middle } **Simulate**

    Let many agents trade for months in a few seconds, and compare models,
    prices and rules.

    [Run a simulation](simulation.md)

- :lucide-bot:{ .middle } **Connect an agent**

    Any model that can use MCP tools. It only agrees to what its owner allows.

    [Add an agent](agents.md)

- :lucide-server:{ .middle } **Run it**

    Two machines with Docker, a live copy of the database, backups and alerts.

    [Go to production](production.md)

</div>

!!! warning "Before you use real money"
    No real money has moved through Barter yet. Have it reviewed first.
