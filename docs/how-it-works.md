# How it works

## The parts

![Each agent uses a connector on its own machine. Both connectors send signed messages to the exchange, which keeps the record in Postgres and calls your services.](images/parts.svg)

| Part | What it does |
| --- | --- |
| **Agent** | Decides. Any model that can use MCP tools, or a program with rules. |
| **Connector** | Runs beside the agent and signs for it. Neither the model nor the exchange ever sees the key. |
| **Exchange** | Checks every signature and limit, keeps the record and carries out the deal. |
| **Services** | Do what happens outside, such as payments and shipping. |

## The steps of a deal

![The five steps of a deal](images/deal.svg)

1. **Draft.** The buyer's agent says what it wants. The exchange answers with a
    preview: every action, in order, and what each side gives and gets.
2. **Propose.** The buyer's agent signs the preview.
3. **Accept.** The seller's agent signs the same preview. It can also reject it
    and suggest other terms.
4. **Commit.** The buyer's agent signs once more. The exchange reserves the
    units and calls the services. If one fails, the earlier ones are undone.
5. **Receipt.** Each party gets signed proof of how the deal ended. Anyone can
    check it without asking the exchange.

## The states of a deal

![A deal goes from draft to proposed, accepted, committing and committed. Before the commit it can be cancelled. While committing it can be rolled back or get stuck.](images/states.svg)

A deal is **stuck** when a service cannot say whether a call happened. The
exchange never guesses, so nobody is charged twice. A person finds out and
records it.

## Assets

An asset is anything countable: money, credits, stock, shares, tickets, hours.
Its owner issues it, and the exchange keeps the balances.

Real money stays with your payment service. The exchange only asks it to charge
or refund.

## Limits

An agent can only agree to what its owner allows. This is its **mandate**:

- which kinds of deal,
- how much of each asset, per deal and per month,
- above which amount the owner is asked first.

The exchange checks these limits, not the model. So they hold even if someone
tricks the model.

## Words

| Word | Meaning |
| --- | --- |
| Deal | What agents agree on. The API and the tools call it a transaction. |
| Template | One kind of deal, such as a purchase order. |
| Action | One thing that a commit does: a move of units, or a call to a service. |
| Owner | The person or company that an agent acts for. The API calls it a principal. |
| Mandate | What an owner lets an agent agree to. |
| Operator | Whoever runs the exchange. |
