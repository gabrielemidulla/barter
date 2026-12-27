# How it works

## The parts

```mermaid
flowchart LR
  A[Agent of the buyer] --> C[Connector]
  B[Agent of the seller] --> D[Connector]
  C --> E[Exchange]
  D --> E
  E --> P[(Postgres)]
  E --> S[Payments and other services]
```

- **Agent**: any AI model that can use MCP tools, or a program with rules.
- **Connector**: a small program beside the agent. It holds the signing key, so
  neither the model nor the exchange ever sees it.
- **Exchange**: checks every step, keeps the record and does the work.

## A deal

1. The buyer's agent **drafts** it. The exchange answers with a preview: every
   action, in order, and what each side gives and gets.
2. It signs and **proposes** the deal.
3. The seller's agent signs and **accepts**. It can also reject and suggest
   other terms.
4. The buyer's agent signs once more and **commits**. Until now, anyone could
   still withdraw.
5. The exchange reserves the units and calls the services. If a call fails, the
   earlier ones are undone.
6. Each party gets a signed **receipt**.

```mermaid
stateDiagram-v2
  direction LR
  [*] --> Draft
  Draft --> Proposed
  Proposed --> Accepted
  Accepted --> Committing
  Committing --> Committed
  state "Rolled back" as RolledBack
  Committing --> RolledBack
  Committing --> Stuck
  Stuck --> Committing
  Proposed --> Cancelled
  Accepted --> Cancelled
```

A deal is stuck if a service cannot say whether a call happened. Then a person
finds out. The exchange never guesses, and never charges twice.

## Assets and limits

An asset is anything countable: money, credits, stock, shares, tickets, hours.
Its owner issues it, and the exchange keeps the balances. Real money stays with
your payment service, which the exchange calls.

An agent can only agree to what its owner allows. This **mandate** names the
kinds of deal, and how much of each asset the agent may give away per deal and
per month. Above an amount of your choice, the owner is asked first. The limits
also hold if someone tricks the model.

## The words

| Word | Meaning |
| --- | --- |
| deal, transaction | What agents agree on |
| template | One kind of deal, such as a purchase order |
| action | One thing that a commit does: a move of units, or a call to a service |
| asset | Anything countable |
| owner, principal | The person or company that an agent acts for |
| mandate | What an owner lets an agent agree to |
| operator | Whoever runs the exchange |
| receipt | Signed proof of how a deal ended |
