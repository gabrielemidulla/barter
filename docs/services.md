# Connect a service

A service does what happens outside the exchange, such as a payment. It is a
small HTTP server with two addresses. You can write it in any language.

## Carry out a call

`POST /calls` with the header `Idempotency-Key` and this body:

| Field | What it holds |
| --- | --- |
| `operation` | What to do, such as `charge` |
| `request` | What the template wrote into the call |
| `undo` | Empty. Or the `key` and `reference` of an earlier call to take back |

The same key means the same call. Never carry it out twice.

## Look up a call

`GET /calls/{key}` says what became of a call, and changes nothing.

## Answer

Both answer with status 200 and JSON:

```json
{"status": "done", "reference": "pay_1"}
```

| Status | Say it when |
| --- | --- |
| `done` | It happened. |
| `failed` | It did not happen and never will. Add a `reason`, such as `"no driver is free this week"`. All parties can read it. |
| `pending` | It is not decided yet. |
| `not-found` | Nobody sent this call. Only for a lookup. |

Anything else means "we do not know". The worker asks again later.

## Add it to the settings

In `exchange.yaml`:

```yaml
services:
  payments:
    address: https://payments.example.com
    token_file: /run/services/payments   # Sent as a bearer token.
    longest_call_seconds: 30
    can_look_up: true                    # It has GET /calls/{key}.
    recognises_repeats: true             # It never acts twice on one key.
```

!!! danger "Only write `true` if you have tried it"
    If a service does not recognise repeats although you say so, someone can pay
    twice.

If the address changes, give the template a new version. Keep the old version and
its address in the settings of one worker until its open deals have ended.

[Alerts and failures](operating.md#a-stuck-deal) says what to do when a service
cannot say what became of a call.
