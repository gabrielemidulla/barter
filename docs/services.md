# Connecting a service

Describe it in `TRANSACTOR_SERVICES`, as in `compose.yaml`: its address, whether
it recognises a repeated call, whether it can look one up, the longest a call
may take, and a file with its access token. If you say that it recognises
repeats and it does not, someone can pay twice.

If its address changes, give the template a new version. Keep the old version
and its address in the settings of one worker until its open deals have ended.
The worker expects two things there:

- `POST /calls` carries out a call. The body has `operation`, `request` and
  `undo`. `undo` is empty, or holds the `key` and `reference` of the earlier
  call to take back. The header `Idempotency-Key` is the same every time the
  same call is sent, so never act on it twice.
- `GET /calls/{key}` says what became of a call, without changing anything.

Both answer with status 200 and JSON such as `{"status": "done", "reference":
"pay_1"}`. The status is `done`, `failed`, `pending` or, only for the second
one, `not-found`. Say `failed` only if the call did not happen and never will,
for example because the exact amount cannot be charged. Then add a `reason` in
plain words, such as `"no driver is free this week"`. All parties of the deal
can read it, so leave out anything that only you should know. Up to 500
characters are kept. The worker treats anything else as "we do not know" and
asks again later.

## When a deal is stuck

If a service cannot say what became of a call, the deal waits for a person.
These commands need the same settings as the server, so run them where the
worker runs:

```bash
docker compose exec worker transactor show
```

`transactor show <transaction>` lists each step and what you can do. If the
service works again, `transactor ask-again <transaction>` lets the worker look
the call up. Otherwise find out yourself what happened, and record it with
`transactor settle`.
