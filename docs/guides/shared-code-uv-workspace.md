---
audience: integrator
source_modules:
  - automation-examples/pyproject.toml
  - automation-examples/packages/checksum/pyproject.toml
  - automation-examples/lambdas/calculate-checksum-mounted/pyproject.toml
  - lambda-base/templates/Dockerfile
  - lambda-base/build-lambda
source_commits:
  automation-examples: 1a21949
  lambda-base: 428785a
---

# Shared code in a uv workspace

When you maintain several lambdas that share logic — a checksum routine, a BagIt
parser, common helpers — copying that code into each lambda rots fast, and
publishing it to PyPI is overkill for repo-internal code. A
[uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/) solves
this: many lambdas and shared packages in one repository, one lockfile, one
Dockerfile, each lambda building into its own image with only the code it needs.

## When to use this

- You have **two or more lambdas** in one repository.
- They share non-trivial logic you would otherwise copy-paste.
- You want one dependency resolution (one `uv.lock`) across all of them.

> [!NOTE]
> **When to skip this.** For a single lambda, a workspace is needless overhead —
> use [Single-lambda repo](single-lambda-repo.md). You can also start single and
> introduce a workspace later; the per-lambda layout is unchanged.

> [!NOTE]
> **Prerequisites.** You should be comfortable building one lambda
> ([Single-lambda repo](single-lambda-repo.md)) and writing a handler
> ([Writing a handler](writing-a-handler.md)). Tools: Python 3.12+, `uv`,
> Docker ≥ 23.

## The layout

A workspace is a flat repository with two member directories and shared config
at the root, as in
[automation-examples](https://github.com/onedata/automation-examples/tree/develop):

```
automation-examples/
├── pyproject.toml        # the virtual workspace root (no [project] of its own)
├── uv.lock               # one lockfile for every member
├── Dockerfile            # one canonical template, shared by all lambdas
├── lambdas/              # deployable members — each is a single lambda
│   ├── calculate-checksum-mounted/
│   │   ├── pyproject.toml
│   │   └── src/calculate_checksum_mounted/handler.py
│   └── echo/
└── packages/            # shared library members — not deployed on their own
    └── checksum/
        ├── pyproject.toml
        └── src/checksum/
```

Each `lambdas/*` member is exactly the single-lambda package from the other
guide — same `src/` layout, same `onedata.lambda` entry point. `packages/*`
members are ordinary libraries with no entry point. The root `pyproject.toml`
and `uv.lock` **must** stay at the top: the Dockerfile uses the repo root as its
build context, so the lock has to live there.

> [!TIP]
> **Source:** the canonical workspace is `automation-examples` — root
> [automation-examples/pyproject.toml](https://github.com/onedata/automation-examples/blob/develop/pyproject.toml),
> a shared package
> [automation-examples/packages/checksum/pyproject.toml](https://github.com/onedata/automation-examples/blob/develop/packages/checksum/pyproject.toml),
> and a consuming lambda
> [automation-examples/lambdas/calculate-checksum-mounted/pyproject.toml](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/pyproject.toml).

## Step 1 — Set up the workspace root

The root `pyproject.toml` is a **virtual root**: it has no `[project]` section of
its own — it only ties the members together and holds shared dev config, as in
the [examples workspace configuration](https://github.com/onedata/automation-examples/blob/develop/pyproject.toml).

```toml
[tool.uv.workspace]
members = ["packages/*", "lambdas/*"]

[tool.uv.sources]
checksum = { workspace = true }   # resolve the shared package from the workspace

[dependency-groups]
dev = ["pytest>=8", "ruff>=0.15", "mypy>=2.1"]
```

The `members` globs enumerate the workspace; `[tool.uv.sources]` with
`workspace = true` tells `uv` to resolve a shared package from within the repo
rather than from PyPI. Dev tooling (ruff, mypy, pytest) is declared once at the
root and applies to every member.

> [!IMPORTANT]
> The workspace produces **one** `uv.lock` — a single resolved version per
> dependency across all members. If two lambdas pin incompatible versions of the
> same dependency, the resolve fails. That is deliberate: it keeps every image
> in the repo on a consistent dependency set.

## Step 2 — Add a shared package

A shared package is a normal library member, such as
[checksum](https://github.com/onedata/automation-examples/tree/develop/packages/checksum).
The only Onedata-specific concern
is shipping `py.typed` so consumers can type-check against it:

```toml
# packages/checksum/pyproject.toml
[project]
name = "checksum"
version = "1.0.0"
requires-python = ">=3.12"
dependencies = ["onedata-lambda-sdk>=1.0"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/checksum"]
```

> [!WARNING]
> Add an empty `src/checksum/py.typed` file. Without it, `mypy` treats the
> package as untyped and every consuming lambda fails type-checking with
> `import-untyped`.

## Step 3 — Consume it from a lambda

A lambda depends on a shared package by name, just like any dependency — the
root `[tool.uv.sources]` entry resolves it from the workspace:

```toml
# lambdas/calculate-checksum-mounted/pyproject.toml
[project]
name = "calculate-checksum-mounted"
version = "4.0.0"
requires-python = ">=3.12"
dependencies = [
    "onedata-lambda-sdk>=1.0",
    "xattr>=1.1",
    "checksum",                 # the shared workspace package
]

[project.entry-points."onedata.lambda"]
handler = "calculate_checksum_mounted.handler:handle"
```

The [mounted checksum handler](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py)
then imports from `checksum` like any installed library; its
[package configuration](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/pyproject.toml)
declares that dependency.

## Step 4 — Build one member

The Dockerfile is the same canonical template as for a single lambda; the
difference is the `LAMBDA_PACKAGE` build arg, which selects the member to build:

```bash
docker build --build-arg LAMBDA_PACKAGE=calculate-checksum-mounted \
  -t calculate-checksum-mounted:dev .
```

`build-lambda` resolves that member in the workspace and installs **only its
dependency subtree** — its own deps plus the shared packages it pulls in, each
installed non-editable. A lambda that does not depend on `checksum` never gets
it. (Leaving `LAMBDA_PACKAGE` empty is the single-lambda case from the other
guide.)

> [!TIP]
> **Source:** `lambda-base/templates/Dockerfile#LAMBDA_PACKAGE` and the
> `lambda-base/build-lambda` script that resolves the member.

## Step 5 — Work across members during development

For development you want every member in one environment, editable, so a change
in a shared package is visible to its consumers immediately:

```bash
uv sync --all-packages    # one .venv with every member installed editable
uv run pytest             # tests across all lambdas and packages
```

This is the inverse of the build: the image gets one scoped, non-editable
subtree; your dev `.venv` gets everything, editable. Both resolve from the same
`uv.lock`, so what you test is what you ship.

## What to share, and what to keep local

The hardest decision in a workspace is *what* goes into a shared package:

- **Share genuinely-reusable logic** — algorithms, parsers, transports with no
  per-lambda meaning. `checksum` shares the hashing routine and the supported-
  algorithm set, nothing more.
- **Keep the contract in each lambda** — the `TypedDict`s for a lambda's
  arguments, config, and results are its *interface* to the workflow author who
  wires it up in the GUI. Even when two lambdas have near-identical result
  shapes, keep those types in each handler where they are visible. Hoisting them
  into a shared package hides the contract and over-couples unrelated lambdas.

> [!TIP]
> A good shared package has no `onedata.lambda` entry point and no
> argument/result `TypedDict`s — only the logic. If you find yourself sharing
> contract types, that is a signal the extraction has gone too far.

## What you get

One repository where many lambdas coexist, share code without duplication or a
PyPI release, and resolve against a single lockfile — while each still builds
into a minimal, independent image carrying only what it needs.

## Next steps

- **Test members in isolation and end-to-end** —
  [Testing a lambda](testing-a-lambda.md).
- **Develop against a locally-changed SDK** —
  [Using a vendored SDK wheel](local-sdk-vendored-wheel.md).
- **Per-lambda handler patterns** — [Writing a handler](writing-a-handler.md).
