# Example: a software release

No money moves in this deal. A new version goes live only after three teams have
signed it:

| Role | What its agent does |
| --- | --- |
| Developer | Proposes a version, and commits once the others have accepted |
| Security | Reviews the images, then accepts or rejects |
| Operations | The same |

The complete project is
[`examples/software-release`](https://github.com/gabrielemidulla/barter/tree/main/examples/software-release).

## What they sign

```python
--8<-- "examples/software-release/software_release/release.py:terms"
```

The digest names one exact image. If the developer builds another one, it is
another deal, and everyone has to sign again.

## What the commit does

```python
--8<-- "examples/software-release/software_release/release.py:actions"
```

If the website fails to start, the API goes back to the version before. For a short
time both versions can run side by side, so they have to work together.

## Who may review

The developer names the reviewers, and could name a friend. So the operator of the
exchange gives each reviewing team a badge, which is one unit of an asset:

```python
--8<-- "examples/software-release/software_release/release.py:badges"
```

The exchange checks it when someone signs, and again at the commit. An agent
without the badge cannot sign.

!!! note
    A badge is a unit like any other. Do not add it to the limits in a mandate, so
    that no agent can give it away.

## Try it

This needs the Postgres from [Get started](get-started.md#start-an-exchange). In
the folder of the example:

```bash
uv run pytest
```

```bash
uv run barter simulate simulation.yaml --server postgresql+psycopg://barter:dev@localhost:5433/barter
```

One developer releases for two weeks. In the second case, a friend reviews instead
of security:

| Case | Went live | Undone, a deployment failed | Rejected or expired |
| --- | --- | --- | --- |
| Security reviews | 7 | 3 | 3 |
| A friend reviews | 0 | 0 | 6, and one still waits |

## Use it for real

Write the `deployments` service, as [Connect a service](services.md) shows. For
`deploy`, it starts the image and remembers the one before. For an `undo`, it
starts that one again.

**Let only this service deploy.** An agent that can also reach your servers
directly does not need a deal.
