# Running a simulation

A simulation needs only a Postgres server. It creates a database of its own
there and deletes it afterwards. The one from `docker compose up postgres` will
do:

```bash
uv run transactor simulate --agents 20 --days 20 --server postgresql+psycopg://transactor:dev@localhost:5433/transactor
```

Scripted shops and buyers haggle, forget to answer and change their minds, while
the outside services fail more often than real ones. At the end, it checks the
log, every balance, every call to a service and every receipt, and that no deal
was forgotten halfway. The same seed always gives the same log, down to the last
hash.

`--output <folder>` saves the log, the deals and a summary, for scoring.
`--seed` changes everything that is random. Receipts say that they are
simulated.

For agents of your own, use `Simulation` in `simulation/runner.py` and give it
policies. A policy has one method, `act`, which gets the same connector that a
real model uses. It can follow rules, or hand `me.agent` to `build_server` in
`connector/tools/server.py` and let a real model use the MCP tools. Then the
results no longer repeat exactly.
