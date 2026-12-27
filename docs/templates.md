# Write a deal

A template is one kind of deal, written as a Python class. It says who takes part,
what they agree on, and what happens when they commit.

This page builds one that sells a seat at an event. The complete file is
`examples/ticket-shop/ticket_shop/event_ticket.py`. Import everything from
`barter.templates`. The [reference](reference/templates.md) describes each part.

## 1. The terms

Terms are what the parties agree on. Their types do the checking, so an agent
that sends nonsense gets a clear answer.

```python
--8<-- "examples/ticket-shop/ticket_shop/event_ticket.py:terms"
```

- The text below a field is what an agent reads about it. Write it for someone who
  sees nothing else.
- Use `Amount` and `Money` for quantities, never `float`.
- Use `AnyTimestamp` for times, because agents write them in many ways.
- Mark personal data with `PERSONAL`. See [Personal data](personal-data.md).

## 2. The declaration

| Field | Meaning |
| --- | --- |
| `name`, `version` | Together they name this kind of deal forever. Published code can never change, so a change needs a new version. |
| `about` | Tells an agent what this deal is for, who starts it, and what surprises people. Agents choose by it. |
| `initiator`, `others` | The roles. The initiator proposes and commits, the others accept. |
| `services` | Every outside service that it may call. |
| `expires_after`, `expires_at_most` | How long an offer lives, and the longest an agent may ask for. |
| `public` | Everyone can see it, like a listing. |
| `reversed_by`, `refund_period` | Which template gives it back, and for how long. |
| `continues` | Set in the other template: `REVERSES` for a refund, `FOLLOWS` for a next step. |

## 3. The actions

```python
--8<-- "examples/ticket-shop/ticket_shop/event_ticket.py:actions"
```

`actions` returns what a commit does, in this order:

| Action | What it does |
| --- | --- |
| `Move` | Moves units of any asset between accounts on the exchange. They are reserved at the commit, and move only if everything else works. |
| `Call` | Asks an outside service to do something. If a later action fails, it is undone. |
| `Call` with `final=True` | Cannot be undone, such as shipping. It has to be the last. |

Three rules:

- **Use only the request.** No clock, no random numbers, no network. Everyone
  signs a preview made from this list, so it has to come out the same each time.
- **Name the amounts.** `amounts` says which money or units a call moves. Limits
  and refunds work with it. For a call that moves none, write `amounts=[]` and
  name it in the example's `moves_nothing`.
- **Give units in `Escrow` a way back.** Use it if someone has to finish something
  before being paid, as in `templates/paid_work.py`. Without a way back, such as a
  deadline, the units can never leave.

An `Asset` is named by the role that issues it. If the terms say which asset it
is, use its `AssetId`, as `templates/trade.py` does.

## 4. Limits and conditions

Two more methods are optional:

- `commitments` names money that a service moves, so that it counts against the
  owner's limits. A `Move` counts by itself.
- `conditions` says what must be free when someone signs. So an agent hears early
  that the event is sold out. Only the commit reserves anything.

The initiator chooses who has the other roles. If only some may have one, ask for a
badge with `conditions`, as the [software
release](software-release.md#who-may-review) does.

## 5. Test it

Write one example of the deal. The test tries every situation: each step fails,
gets lost, takes long or stays unclear. The deal must always end completely or
not at all.

```python
--8<-- "examples/ticket-shop/tests/test_event_ticket.py"
```

To see every situation by name, run `uv run barter test-template
tests.test_event_ticket:TICKET`.

## 6. Offer it

Announce the class in the `pyproject.toml` of your project:

```toml
[project.entry-points."barter.templates"]
event-ticket = "ticket_shop.event_ticket:EventTicket"
```

Install your project into the image of the exchange, as [Start a
project](start-a-project.md#run-your-exchange) shows. Add `event-ticket` to
`templates` and its services to `services` in `exchange.yaml`. Then record it:

```bash
barter publish
```

Published code never changes. To change a deal, give it a new `version`. To stop
offering one, use `barter disable-template`, which also cancels its open deals.

!!! warning
    A template runs with the rights of the exchange. Read the code of any that you
    did not write.
