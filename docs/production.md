# Running it in production

You need two machines with Docker, a login provider, and storage for backups
that belongs to neither machine. The files are in `infrastructure/production/`.
The same `compose.yaml` runs on both machines.

| Machine | What runs there |
|---|---|
| First | Caddy for HTTPS, two APIs, two workers, the main database, backups, alerts, Grafana |
| Second | A live copy of the database, ready to take over |

**Why two machines?** Before the worker charges anyone, it waits until the
decision is saved on both. If one machine is lost at the worst moment, the other
still knows about the charge. So while the copy is missing, no service is
called. Agents can still agree on deals, and those that were committed go on
once the copy is back.

## 1. Prepare the first machine

Build both images on both machines, or pull them from a registry of your own:

```bash
docker build -t transactor:0.1.0 .
```

```bash
docker build -t transactor-postgres infrastructure/production/postgres
```

In `infrastructure/production/`, copy these two and fill them in:

- `exchange.example.yaml` to `exchange.yaml`: the settings of the exchange, the
  same on both machines.
- `example.env` to `.env`: what is different between the machines.

Neither holds a secret. Then create the secrets:

```bash
TRANSACTOR_IMAGE=transactor:0.1.0 infrastructure/production/create-secrets.sh
```

This never overwrites a secret that exists. Afterwards:

- Say in `secrets/pgbackrest` where backups go. **Keep a copy of
  `repo1-cipher-pass` and of `secrets/receipt_key` somewhere else**, for example
  in a password manager. Without the first, no backup can be read. Whoever has
  the second can write false receipts.
- Say in `secrets/alertmanager` who gets alerts. Also name a service **outside**
  both machines that expects the `Heartbeat` every minute. The alerts run on the
  main machine, so if that dies, only the missing heartbeat tells you that you
  have to fail over.
- Put the access token of each outside service into `secrets/services/<name>`,
  readable for all (`chmod 444`). The folder `secrets` itself is closed.

### The login provider

Any OpenID Connect provider works if it can do the following.
`infrastructure/development/realm.json` is a complete example for Keycloak, but
**do not use that file**: its passwords are public.

- It puts `transactor` into the `aud` of access tokens.
- It knows a client named `transactor` that may return to `https://<your
  domain>/confirm/login`, with PKCE. It accepts each login code only once.
- Agents can register themselves as clients that log in with a key
  (`private_key_jwt`). If you do not want that, register each one by hand with
  what `transactor login-key` prints.
- Access tokens are valid for a few minutes only. The exchange cannot take one
  back.

### The recovery list

`RECOVERY_LIST` is a folder for a second record of every revoked key and every
erased deal. If a backup has to be restored, this list makes sure that a stolen
key does not work again. It must be **on other storage than the database**, both
machines must reach it, and the user 10001 must be able to write there. It holds
no names and no content.

## 2. Start the database and its copy

Copy the folder `infrastructure/production` to the second machine, with its
secrets. There,
change the last part of `.env`, as `example.env` shows. The machines reach each
other over a private network. The connection is encrypted, but never open port
5432 to the internet.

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
unnoticed. That covers the files that define it, its terms and what they inherit
from. If it uses a file of your own besides these, raise the version when you
change that file. From here on, every command of the operator starts with
`docker compose run --rm operator`.

Before the first real deal:

1. Look at `docker compose ps`. Everything should be healthy.
2. Look for a backup: `docker compose exec backup pgbackrest info`.
3. **Practise a failover and a restore**, as in [operating.md](operating.md). Our
   own test does both: `uv run pytest -m end_to_end`.

## Updating

Build or pull the new image and change `TRANSACTOR_IMAGE` in `.env` on both
machines. Then, on the first one:

```bash
docker compose run --rm migrate
```

```bash
docker compose run --rm operator publish
```

```bash
docker compose up --detach
```

This updates the tables, records new templates, and replaces the containers. The
workers finish their current step first.

Never change the code of a published template. Give it a new version, and keep
the old one installed until its open deals have ended.

## Without these files

The exchange itself needs only Postgres 18 and the settings in
`server/settings.py`. `TRANSACTOR_SETTINGS_FILE` names the YAML file, and an
environment variable such as `TRANSACTOR_OPERATOR` wins over it. On another platform, or with a managed database, make sure
of the following:

- `TRANSACTOR_NEEDS_SECOND_COPY=true`, and Postgres waits for a copy that
  confirms each write (`synchronous_standby_names`). Set `synchronous_commit` to
  `local`, because the exchange itself says when to wait. Many managed databases
  replicate **below** Postgres, on the level of disks. Then this setting cannot
  see the copy. Only turn it off if your provider promises that a confirmed
  write survives the loss of a machine.
- The API and the worker use an account that is not the owner of the tables.
  `transactor migrate` limits it if `TRANSACTOR_API_ACCOUNT` names it.
- The database notices a restore by itself only if Postgres starts a new
  timeline. If you bring back a **snapshot of a disk**, run `transactor recover
  start` before anything else starts.
- Something collects standard output (logs), and the numbers and traces sent to
  `TRANSACTOR_TELEMETRY_URL`. `monitoring/alerts.yaml` says which numbers have
  to wake someone.

## How it is protected

- Containers cannot write to their own files, run as ordinary users and have no
  extra rights. Only Postgres starts as root, to hand its files over.
- The API can reach the database, the login provider and nothing else that
  matters: it has no tokens of outside services. Only the worker has these. Both
  can reach the internet, so limit outgoing traffic at your firewall to the
  login provider, your services and the backup storage.
- Base images are fixed by their digest, so they get security fixes only when
  you update the digest and build again. The workflow in `.github` looks for
  known problems every week.
- Whoever controls the first machine controls the exchange. They cannot sign for
  an agent, though: every deal in the log carries the signatures of its parties,
  and receipts are out of reach.
