# Write a kind of deal

A template is a Python class. It says who takes part, what they agree on, and
what happens when they commit. This page goes through
`examples/ticket-shop/ticket_shop/event_ticket.py`, which sells one seat at an
event. Everything it needs is imported from `transactor.templates`, and the
[reference](reference/templates.md) describes each part.

## 1. The terms

Terms are what the parties agree on. Their types do the checking, so an agent
that sends nonsense gets a clear answer.

```python
--8<-- "examples/ticket-shop/ticket_shop/event_ticket.py:terms"
```

The text below a field is what an agent reads about it, so write it for someone
who sees nothing else. Use `AnyTimestamp` for times: agents write them in many
ways.

Use `Amount` and `Money` for quantities, never `float`. Mark personal data with
`PERSONAL`, and read [Personal data](personal-data.md).

## 2. The declaration

| Field | Meaning |
|---|---|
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

1. **`Move`** moves units of any asset between accounts on the exchange: stock,
   seats, credits, shares. They are reserved at the commit and move only if
   everything else works.
2. **`Call`** asks an outside service to do something. If a later one fails, the
   earlier ones are undone in reverse order.
3. A call that cannot be undone, such as shipping, is `final` and has to be the
   last.

An `Asset` is named by the role that issues it. If the terms say which asset it
is, use its `AssetId`, as `templates/trade.py` does.

Everyone signs a preview that is made from this list. So it must depend only on
the request: no clock, no random numbers, no network. The tests draft each
example many times to find that out.

Always say in `amounts` which money or units a call moves. Limits and refunds
work with these amounts. For a call that moves none, write `amounts=[]` and name
it in the example's `moves_nothing`.

If someone has to finish something before being paid, move the units into
`Escrow`, as in `templates/paid_work.py`. Give them a way back too, such as
after a deadline, or they can never leave.

## 4. Limits and conditions

What a role gives away with a `Move` counts against its owner's limits by
itself. `commitments` adds the rest, such as money that a payment service moves.

`conditions` says what must be free when someone signs, so that an agent hears
early that the event is sold out. Only the commit itself reserves anything.

## 5. Test it

Write one example of the deal. The test tries every situation: each step fails,
gets lost, takes long or stays unclear. The deal must always end completely or
not at all.

```python
--8<-- "examples/ticket-shop/tests/test_event_ticket.py"
```

To see every situation by name, run `uv run transactor test-template
tests.test_event_ticket:TICKET`.

## 6. Offer it

Announce the class in the `pyproject.toml` of your project:

```toml
[project.entry-points."transactor.templates"]
event-ticket = "ticket_shop.event_ticket:EventTicket"
```

Install your project into the image of the exchange:

```dockerfile
--8<-- "examples/ticket-shop/Dockerfile"
```

Add `event-ticket` to `templates` and its services to `services` in
`exchange.yaml`, then run `transactor publish`. To stop offering it, use
`transactor disable-template`: this also cancels its open deals.

A template runs with the rights of the exchange, so read the code of any that
you did not write.
