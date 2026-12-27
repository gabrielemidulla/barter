# Settings

The exchange reads one YAML file. `BARTER_SETTINGS_FILE` says where it is. This is
the one to copy for production:

```yaml
--8<-- "infra/production/exchange.example.yaml"
```

## More settings

These have a default or come from the setup in `infra/production`:

| Setting | Default | Meaning |
| --- | --- | --- |
| `public_url` | none | Where people and agents reach the exchange. |
| `receipt_key_file` | none | The key that signs receipts. |
| `database_url` | none | Where Postgres is. |
| `database_password_file` | none | Its password, if it is not in the address. |
| `database_connections` | 20 | The most connections of one process. |
| `needs_second_copy` | `false` | Whether a service is only called after a second database has the decision. |
| `recovery_list` | none | A folder for revocations and erasures, on other storage than the database. |
| `telemetry_url` | none | An OpenTelemetry collector for numbers and traces. |
| `api_account` | none | The database account of the API and the worker. |
| `login_client` | `barter` | What the login provider calls the exchange. |
| `login_client_secret_file` | none | Its secret, if it has one. |
| `requests_per_second` | 20 | The most requests of one agent. |
| `largest_request` | 1,000,000 | The most bytes of one request. |
| `worker_threads` | 8 | How many deals one worker moves forward at once. |

An environment variable wins over the file. Its name is `BARTER_` and the setting
in capitals, such as `BARTER_PUBLIC_URL`.
