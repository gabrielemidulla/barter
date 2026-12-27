# Go to production

You need:

- Two machines with Docker: 16 GB of memory for the first, 8 GB for the second.
- A login provider that speaks OpenID Connect.
- Storage for backups that belongs to neither machine.

![The first machine runs Caddy, two APIs, two workers and the main database. The second machine keeps a live copy. Backups go to other storage.](images/production.svg)

!!! info "Why two machines?"
    The worker only charges someone once the decision is saved on both. So if one
    machine is lost, the other still knows about the charge. While the copy is
    missing, no service is called, and deals wait.

## 1. Prepare the first machine

Copy the folder `infra/production` of the version you want to run. In it, copy
these two files and fill them in:

- `exchange.example.yaml` to `exchange.yaml`: the settings of the exchange, the
  same on both machines.
- `example.env` to `.env`: the images, and what differs between the machines.

Neither holds a secret. The settings are explained in
[Settings](reference/settings.md).

??? note "Build the images yourself"
    From the folder of Barter, on both machines. Name them in `.env`:

    ```bash
    docker build -t barter:0.1.1 .
    ```

    ```bash
    docker build -t barter-postgres:0.1.1 infra/production/postgres
    ```

Then create the secrets:

```bash
BARTER_IMAGE=ghcr.io/gabrielemidulla/barter:0.1.1 ./create-secrets.sh
```

This never overwrites a secret that exists. Afterwards:

- Say in `secrets/pgbackrest` where backups go. **Keep a copy of
  `repo1-cipher-pass` and of `secrets/receipt_key` somewhere else**, for example
  in a password manager. Without the first, no backup can be read. Whoever has
  the second can write false receipts.
- Say in `secrets/alertmanager` who gets alerts. Also name a service **outside**
  both machines that expects the `Heartbeat` every minute, and that opens
  `https://<your domain>/health` every minute. The alerts run on the main machine,
  so they cannot tell you that it is gone or that nobody can reach it.
- Put the access token of each outside service into `secrets/services/<name>`,
  readable for all (`chmod 444`). The folder `secrets` itself is closed.

### The login provider

Any OpenID Connect provider works if it can do the following.
`infra/development/realm.json` is a complete example for Keycloak, but
**do not use that file**: its passwords are public.

- It puts `barter` into the `aud` of access tokens.
- It knows a client named `barter` that may return to `https://<your
  domain>/confirm/login`, with PKCE. It accepts each login code only once.
- Agents can register themselves as clients that log in with a key
  (`private_key_jwt`). If you do not want that, register each one by hand with
  what `barter login-key` prints.
- Access tokens are valid for a few minutes only. The exchange cannot take one
  back.

### The recovery list

`RECOVERY_LIST` is a folder for a second record of every revoked key and every
erased deal. If a backup has to be restored, this list makes sure that a stolen
key does not work again. It must be **on other storage than the database**, both
machines must reach it, and the user 10001 must be able to write there. It holds
no names and no content.

## 2. Start the database and its copy

Copy the folder `infra/production` to the second machine, with its
secrets. There, change the last part of `.env`, as `example.env` shows.

The machines reach each other over a private network. Never open port 5432 to the
internet. If the network is a VPN, let Docker start after it, or Postgres has no
address to listen on.

On the first machine:

```bash
docker compose up --detach --wait postgres
```

On the second machine. It copies everything and then stays up to date:

```bash
docker compose up --detach --wait
```

## 3. Start the exchange

On the first machine, in this order:

```bash
docker compose up --detach --wait migrate api caddy
```

```bash
docker compose run --rm operator publish
```

```bash
docker compose run --rm operator add-principal --operator <your ID at the login provider>
```

```bash
docker compose up --detach
```

`publish` records the code of each kind of deal, so it can never change
unnoticed. That covers every file of your package that it imports. From here on,
every command of the operator starts with `docker compose run --rm operator`.

Before the first real deal:

1. Look at `docker compose ps`. Everything should be running.
2. Look for a backup: `docker compose exec backup pgbackrest info`.
3. **Practise a failover and a restore**, as in [Alerts and
    failures](operating.md).

## Update

Change the versions in `.env` on both machines. First the second machine:

```bash
docker compose up --detach --wait
```

Then the first one:

```bash
docker compose run --rm migrate
```

```bash
docker compose run --rm operator publish
```

```bash
docker compose up --detach
```

The workers finish their current step first.

- **After changing a file**, such as `exchange.yaml` or a secret, name the
  services that use it: `docker compose up --detach --force-recreate api worker`.
- **Never change the code of a published template.** Give it a new version, and
  keep the old one installed until its open deals have ended.
- **A new major version of Postgres**, such as 19, needs `pg_upgrade` or a new
  copy. Changing the image is not enough.

## Without these files

The exchange itself needs only Postgres 18 and its
[Settings](reference/settings.md). On another platform, or with a managed
database, make sure of the following:

- `BARTER_NEEDS_SECOND_COPY=true`, and Postgres waits for a copy that
  confirms each write (`synchronous_standby_names`). Set `synchronous_commit` to
  `local`, because the exchange itself says when to wait. Many managed databases
  replicate **below** Postgres, on the level of disks. Then this setting cannot
  see the copy. Only turn it off if your provider promises that a confirmed
  write survives the loss of a machine.
- The API and the worker use an account that is not the owner of the tables.
  `barter migrate` limits it if `BARTER_API_ACCOUNT` names it.
- The database notices a restore by itself only if Postgres starts a new
  timeline. If you bring back a **snapshot of a disk**, run `barter recover
  start` before anything else starts.
- Something collects standard output (logs), and the numbers and traces sent to
  `BARTER_TELEMETRY_URL`. `monitoring/alerts.yaml` says which numbers have
  to wake someone.

## How it is protected

- Containers cannot write to their own files, run as ordinary users and have no
  extra rights. Only Postgres starts as root, to hand its files over.
- Only the worker has the tokens of outside services. The API does not.
- The API and the worker can reach the internet and the monitoring. Limit
  outgoing traffic at your firewall to the login provider, your services and the
  backup storage.
- Every image is fixed by its digest. It gets security fixes only when you
  [update](#update).
- Whoever controls the first machine controls the exchange. They cannot sign for
  an agent, though: every deal in the log carries the signatures of its parties,
  and receipts are out of reach.
