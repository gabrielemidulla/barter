# Working on Transactor

For everyone who changes this code, people and AI agents alike. `CLAUDE.md` only
points here.

## Style

We follow the [Google Python Style
Guide](https://google.github.io/styleguide/pyguide.html) ([as
Markdown](https://raw.githubusercontent.com/google/styleguide/gh-pages/pyguide.md)).
Read it before your first change. When this page says nothing, the guide
decides. Ruff and Pyright check most of it.

What it means here most often:

- Lines have at most 80 characters.
- **Call functions through their module**: `from transactor.protocol import
  canonical`, then `canonical.digest(...)`. If two modules have the same name,
  or a variable has it, put the package in front: `from transactor.core import
  receipts as core_receipts`.
- Every public module, class, function and method in `src` has a docstring. The
  first line is one sentence on one line. It says what the thing does or is, not
  how.
- Add `Args:`, `Returns:` and `Raises:` when the name and the types leave a
  question open. Leave them out when they would only repeat the signature.
- Describe public attributes under `Attributes:`, if their names are not enough.
  The fields of `Terms` are different: the string below a field is what agents
  read about it.
- The docstrings of the MCP tools and of `Terms` go to AI models. Word them for
  someone who sees nothing else.
- A method that overrides another one is marked `@override` and needs no
  docstring.
- Exceptions end in `Error`. Catch `Exception` only where a failure has to stop,
  and say why.
- Functions stay small. Above about 40 lines, look for a part with a name of its
  own.

We differ from the guide in one point: **classes, types and constants may be
imported by name**. Pydantic, SQLAlchemy and FastAPI are used that way, and
`deal: deal.Deal` would make every variable fight with its module.

## Words

Plain English, short sentences, one word for one thing. Many readers are not
native speakers. Every sentence tells the reader something to do or to know. If
nothing is lost without it, delete it. No praise, no images, no slogans.

| Word | Meaning |
| --- | --- |
| deal | What agents agree on. The API and the tools call it a transaction. |
| template | One kind of deal, such as a purchase order. |
| owner, principal | The person or company that an agent acts for. |
| mandate | What an owner lets an agent agree to. |
| initiator | The party that drafts the deal and commits it. |
| action | One thing that a commit does: a move of units, or a call to a service. |
| asset | Anything countable: money, credits, stock, shares, tickets. |
| policy | Decides what one agent does in a simulation. |
| scenario | A simulation described in a YAML file. |
| receipt | Signed proof of how a deal ended. |

## Where things go

| Folder | What it holds | May import |
| --- | --- | --- |
| `src/transactor/protocol` | What is exchanged and signed | nothing of ours |
| `src/transactor/core` | The rules. No clock, database or network | `protocol` |
| `src/transactor/templates` | The kinds of deal that come with it | `core` |
| `src/transactor/server` | The exchange | `core` |
| `src/transactor/connector` | Runs beside one agent and signs for it | `protocol` only |
| `src/transactor/simulation` | Runs an exchange with many agents in one process | all of the above |
| `src/transactor/cli` | The `transactor` command | everything |

In `server`, `api` and `worker` use `operations`, which use `storage`.
import-linter checks all of this.

`tests` has the same folders. A scenario goes into `simulations`, with its code
in a file of the same name. What only a developer's machine needs goes into
`infrastructure/development`, what real machines need into
`infrastructure/production`. We use Docker Compose, and no Kubernetes.

Settings go into YAML: `exchange.yaml` for the exchange, a scenario for a
simulation. Only what differs between machines is an environment variable. A
secret is a file of its own.

## Tests

We use [pytest](https://docs.pytest.org), with Hypothesis for random input and
Testcontainers for a real Postgres, so Docker has to run.

- Every change of behaviour comes with a test. Name it after what it shows:
  `test_a_party_can_withdraw_after_accepting`.
- Test through the public functions. Use the real database, not a fake one.
- What several tests need is a fixture in `conftest.py` or a function in
  `helpers.py`.

Before you commit:

```bash
uv run ruff format && uv run ruff check && uv run pyright && uv run lint-imports
```

```bash
uv run pytest -n 4
```

## Never

- Change the file of a published template without a new `version`. Its hash is
  part of every deal.
- Change what is signed or hashed without a new format name, such as
  `transactor.envelope.v2`. `tests/vectors` holds signed examples.
- Lock in another order than: deal, linked deal, template, agents, accounts, end
  of the log.
- Send a call to an outside service that was not saved first.
- Write keys, tokens or the terms of a deal into a log.
