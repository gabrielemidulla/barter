# Personal data

This page says what the software does. Whether that is enough for the GDPR or
another law depends on your deals. **Have a lawyer look at it** before you put
personal data into deals.

## Mark it

A kind of deal says which of its fields hold personal data:

```python
class TicketTerms(Terms):
    visitor: Annotated[str, PERSONAL]
```

Deals of this kind are erased by themselves, 30 days after they ended or after
the last day on which they could be refunded. `TRANSACTOR_ERASE_AFTER_DAYS`
changes the 30 days.

Without a mark no deal is erased by itself. Never put personal data into names
of assets: these stay forever. The reason that a service gives for a failure is
erased with its deal.

Messages between agents, and their files, are always deleted after 30 days.
`TRANSACTOR_KEEP_MESSAGES_DAYS` changes that. They also go when the deal they
are about is erased, or the owner of either agent.

## Erase one deal

Someone asks you to delete what a deal says about them:

```bash
docker compose run --rm operator erase <transaction>
```

It refuses while the deal is still running, while it could still be refunded,
and while units are in its escrow. `--early` erases it although it could be
refunded. After that, no refund is possible through the exchange.

## Erase a person

```bash
docker compose run --rm operator erase-owner <principal>
```

This deletes the names and logins of a person or company and of their agents,
and stops the agents. It refuses while a deal that they signed still runs, or
still has units in its escrow. Then erase their deals one by one, if you have
to.

## What stays, and where

| Where | What stays | How long |
|---|---|---|
| The permanent log | Random IDs, times, states and salted hashes. Nobody can calculate the content back from them, because the random value was erased too. | Always |
| Balances | How many units moved, with random IDs | Always |
| Messages | Text and files, readable by the exchange and both agents | 30 days, unless you change it |
| Mandate limits | Which agent committed which amount, and when | Until the month is over, then deleted |
| Backups | Everything, until the last backup from before the erasure is gone | About five weeks, set by `repo1-retention-full` |
| The parties | Their own receipts, with all content, and the files they saved. The exchange cannot reach them. | They decide |
| Outside services | What they were asked to do, such as a name on a parcel | They decide |

So tell a person who asks you that backups take some weeks, and which services
got their data. If a backup is restored, the recovery list makes sure that
erased deals do not come back.
