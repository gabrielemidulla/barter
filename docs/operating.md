# Alerts and failures

Commands of the operator run on the first machine, in `infra/production`, and
start with `docker compose run --rm operator`. Below, only the rest is shown.

## What to do about each alert

| Alert | What it means | What to do |
| --- | --- | --- |
| `DealStuck` | A service could not say what became of a call. | [A stuck deal](#a-stuck-deal) |
| `SecondCopyMissing` | No service is called until the copy is back. Deals wait. | Look at Postgres on the second machine. If that machine is lost, [make a new copy](#a-new-second-copy). |
| `ExchangeClosed` | The database was restored or replaced. No deal can change. | [After a failover or a restore](#after-a-failover-or-a-restore) |
| `NothingMeasured` | No worker reports numbers. | `docker compose ps` and `docker compose logs worker` |
| `WorkWaits` | A call gets nowhere for over five minutes. | Look at the errors in the worker's log. It may lack a service or an old version of a kind of deal, or a service hangs. |
| `ServiceUnclear` | A service often gives no clear answer. | Ask whoever runs it. Nothing is lost: the worker asks again. |
| `RecoveryListBehind` | Revocations are not written to the second record. | Look at the folder `RECOVERY_LIST`: is it full or gone? |
| `ArchivingFails` | Changes do not reach the backup. **The database's disk fills up.** | `docker compose logs postgres`, then the storage and its password. |
| `DiskAlmostFull` | The disk of the main database is over 85% full. Once it is full, no deal can change. | Make room or a larger disk. `docker system df` shows what Docker uses. |
| `BackupOld` | There was no backup for more than a day. | `docker compose logs backup` |
| No `Heartbeat` | The main machine, or its alerts, are gone. The outside service tells you. | Look at the machine. If it is lost: [The main machine is lost](#the-main-machine-is-lost) |
| No answer from `/health` | Nobody can reach the exchange. The outside service tells you. | `docker compose ps`, then the logs of `caddy` and `api`, the certificate and the DNS record |
| `RequestsFail` | More than one in twenty requests fails. | `docker compose logs api` |

Grafana shows the numbers behind the alerts, and what happened to one deal: every
request and every call to a service. It is only open on the first machine
itself. Forward its port with `ssh -L 3000:localhost:3000 <machine>`, open
http://localhost:3000 and log in as `admin` with `secrets/grafana_password`.
Traces are kept for two weeks. They hold IDs, but nothing that a deal says.

Each line of the logs is JSON. Lines about a deal have its ID as `transaction`,
and lines that belong together have the same `trace`. They never contain what a
deal says.

## A stuck deal

```bash
docker compose run --rm operator show
```

This lists the deals that wait for you. `show <transaction>` shows each step and
the commands that fit. Either let the worker ask again, or find out yourself and
record it. What you record is in the receipt, with your reason, and every party
can read it. So only say what you know.

## The main machine is lost

First make sure that the old machine is really off, or cut it off from the
network. **If both databases take changes, their records split.** Without its
copy the old machine calls no service, but its API would still accept
signatures.

On the second machine, let the copy take over:

```bash
docker compose exec postgres gosu postgres pg_ctl promote
```

Change its `.env` to `COMPOSE_PROFILES=main`, then:

```bash
docker compose up --detach
```

Point the domain to this machine. Then [make a new second
copy](#a-new-second-copy) and go on with [the
recovery](#after-a-failover-or-a-restore).

### A new second copy

On the machine that will hold it, set `COMPOSE_PROFILES=copy`, `PRIVATE_ADDRESS`
to its own address and `COPY_OF` to the address of the main database. If the
machine was the main one before, its old database has to go. **Check twice that
you are on the right machine:**

```bash
docker compose down
```

```bash
docker volume rm barter_database
```

```bash
docker compose up --detach --wait
```

If a second machine will take days, you can go on without one: set
`NEEDS_SECOND_COPY=false` on the main machine and run `docker compose up
--detach`. `SecondCopyMissing` is then silent too. If that machine is then lost
too, a payment can have happened that nobody has a record of. Set it back as
soon as the copy runs.

## Both databases are lost

Restore the newest backup. It holds everything up to about a minute before the
loss.

1. On the first machine, stop everything with `docker compose down`. If any data
    is left there, keep a copy of the volume `barter_database`: it may be
    newer than the backup.
2. Restore. This **replaces** whatever is in the volume:

    ```bash
    docker compose run --rm postgres restore
    ```

3. Start again, then make a new second copy on the other machine:

    ```bash
    docker compose up --detach
    ```

To go back to an earlier moment, for example after a mistake, add `--type=time
"--target=2027-01-31 12:00:00+00" --target-action=promote` to `restore`.
Everything later is then lost in the same way, and comes back in the same way.

## After a failover or a restore

The exchange notices by itself that this is not the database it knew. It answers
questions, but refuses every change until you have done these three steps.

1. `recover start` repeats revocations and erasures that the database has lost,
    from the recovery list. Then the exchange asks every agent for what it has
    kept.
2. Wait. Connectors send their receipts within about half a minute, but only
    while they run. Tell the owners of important agents to start theirs. `recover
    status` puts back every deal that a receipt proves, asks the outside
    services, and shows what is left to look into.
3. `recover finish` does the same once more and opens the exchange.

After a failover this takes a minute, because the copy had every decision that a
service was called for. After a restore, take your time with step 2:

| `recover status` says | What happened | What to do |
| --- | --- | --- |
| There are not enough units | Someone's later stock or budget is lost. | Its owner issues it again, then run `status`. If nobody does, `finish --despite-problems` puts the deal back without moving units. |
| A template is not installed | The deal used a version that this image lacks. | Install that version and run `status`. Until then the exchange cannot open if the deal is still open here. |
| It was done, but nobody has handed in a receipt | A service was called for a deal whose commit is lost. | First wait for the parties' receipts. If none comes, undo it at the service. `finish --despite-problems` then cancels the deal. |
| Find out yourself | The service cannot look up calls, so every open deal that uses it is listed. | Ask whoever runs it, and undo what was done. `finish --despite-problems` cancels these deals. The parties can make new ones. |
| An agent handed it in | Only this agent says that the deal exists. | If it is odd, ask the other party. |

`finish --despite-problems` cancels every open deal in this list, so that
nothing can be charged twice. If something new arrives meanwhile, it refuses,
and you look again.

Receipts prove how deals ended. Nothing proves what no agent kept: mandates, new
agents, issued units and approvals of the last minute. Tell the owners which
minute is missing, so that they check these.

If an owner is new since the backup, the receipts bring back their ID and units,
but not their login. `add-principal --restored <principal> <login>` gives it back.
Then the owner adds new agents.

## Keys

**An agent's key is stolen.** Its owner runs `barter revoke`. This works at
once, and cancels the agent's open deals.

**The receipt key**, as a routine:

1. `docker run --rm --user "$(id -u)" -v "$PWD/secrets:/secrets" <image>
    create-key /secrets/receipt_key_new`, then `chmod 444
    secrets/receipt_key_new`.
2. Put the new file where the operator's container sees it, and let the old key
    sign it:

    ```bash
    docker compose run --rm -v "$PWD/secrets/receipt_key_new:/new:ro" operator replace-receipt-key /new
    ```

3. Replace `secrets/receipt_key` with the new file on both machines, make it
    readable (`chmod 444`), and run `docker compose up --detach --force-recreate
    api worker`.

Agents follow by themselves, because the old key signed the new one. Old
receipts stay valid.

**The receipt key is stolen.** Then this does not help, because the thief can
sign a new key as well. Replace it as above at once. Then tell every agent's
owner over another channel which key is right, and since when. The permanent log
shows which receipts are real. Agents that joined before go on trusting the old
key, so they should check a doubtful receipt with `barter verify
--exchange-key` and the new key, or join again.

**Passwords of the database** live in `secrets`. Change them with `ALTER ROLE`
and in the files on both machines, then restart.

## From time to time

- `check-log` verifies that nobody changed the permanent log.
- Practise a failover and a restore, twice a year at least.
- Look at `docker compose exec backup pgbackrest info`.
