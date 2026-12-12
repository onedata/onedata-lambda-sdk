---
audience: integrator
source_modules:
  - automation-examples/pyproject.toml
  - automation-examples/packages/checksum/pyproject.toml
  - automation-examples/lambdas/calculate-checksum-mounted/pyproject.toml
  - lambda-base/templates/Dockerfile
  - lambda-base/build-lambda
source_commits:
  automation-examples: 5f8803c
  lambda-base: 12d0556
---

# Shared code in a uv workspace

Several lambdas in one repository, sharing code as packages of that
repository: one lock file, one Dockerfile, and an image per lambda that holds
only what the lambda needs. The repository is a
[uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/).

## When to use this

- A repository holds two lambdas or more.
- They share logic that you would otherwise copy, such as a checksum routine
  or a parser.

For one lambda, stay with [Single-lambda repo](single-lambda-repo.md): a
lambda moves into a workspace later without a change to its package.

## Prerequisites

A repository with one lambda, as [Single-lambda repo](single-lambda-repo.md) leaves it:
`pyproject.toml`, `uv.lock`, `Dockerfile`, `.dockerignore`, and `src/` in its
root, and `tests/` if you wrote tests as in
[Testing a lambda](testing-a-lambda.md).

## 1. Move the lambda under `lambdas/`

```text
my-lambdas/
├── pyproject.toml        # the workspace's root, from step 2
├── uv.lock               # one lock file for every member
├── Dockerfile            # the template, as it was
├── lambdas/              # one directory per lambda
│   └── my-lambda/
│       ├── pyproject.toml
│       ├── src/my_lambda/handler.py
│       └── tests/
└── packages/             # shared libraries, from step 3
    └── textstats/
        ├── pyproject.toml
        └── src/textstats/
```

Move the lambda's `pyproject.toml`, `src/`, and `tests/` into
`lambdas/my-lambda/`. The `Dockerfile`, the `.dockerignore`, and `uv.lock` stay
in the root: the image is built from there. The lock file becomes the
workspace's, and keeps the versions it pins.

A second lambda is a new directory under `lambdas/`, with the `pyproject.toml`
and the `src/` of steps 1 to 3 of [Single-lambda repo](single-lambda-repo.md),
and without a lock file or a Dockerfile of its own.

The
[examples repository](https://github.com/onedata/automation-examples/tree/develop)
has this layout.

## 2. Add the workspace's root

A new `pyproject.toml` in the root names the members. It has no `[project]`
table: the root isn't a package.

```toml
[tool.uv.workspace]
members = ["packages/*", "lambdas/*"]

[dependency-groups]
dev = ["pytest>=8"]

[tool.pytest.ini_options]
addopts = "--import-mode=importlib"
```

The root's tables change three things for the lambda:

- **Its development tools can go.** The root declares tools such as `pytest`
  once, for every member.
- **Its test files may share a name such as `test_handler.py` with another
  lambda's.** The
  [import mode `importlib`](https://docs.pytest.org/en/9.0.x/explanation/pythonpath.html#import-modes)
  tells them apart; the default one can't.
- **Its own pytest settings move to the root.** pytest reads [one table](https://docs.pytest.org/en/9.0.x/reference/customize.html#finding-the-rootdir): the
  root's for a run at the root. A run that names the lambda, or starts in its
  directory, reads the lambda's own table if the lambda keeps one, and then
  loses the root's import mode.

## 3. Add a shared package

<sub>source: `automation-examples/packages/checksum/pyproject.toml`</sub>

A shared package is an ordinary library without an entry point. In
`packages/textstats/pyproject.toml`:

```toml
[project]
name = "textstats"
version = "0.1.0"
requires-python = ">=3.12"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

Put its code in `packages/textstats/src/textstats/__init__.py`, and add an
empty `py.typed` next to it. Without that file, `mypy` run on a lambda alone
takes the package for untyped and reports `import-untyped`.

Then tell uv, in the root `pyproject.toml`, that the package comes from the
workspace and not from PyPI:

```toml
[tool.uv.sources]
textstats = { workspace = true }
```

## 4. Use the package from a lambda

The lambda names the package among its dependencies, in
`lambdas/my-lambda/pyproject.toml`:

```toml
dependencies = ["onedata-lambda-sdk>=1.0", "textstats"]
```

Its handler then imports from `textstats` as from any installed library.

## 5. Lock and install the workspace

```bash
uv lock
uv sync --all-packages
uv run pytest
```

`uv lock` brings the `uv.lock` in the root up to date with the workspace: one
lock file for every member, where the image build looks for it.
`uv sync --all-packages` installs every member into one `.venv/`, editable. A
change to a shared package then reaches the lambdas that use it at once.
`uv run pytest` runs the tests of every member.

> [!NOTE]
> **One lock file means one version of each dependency for all members.** Two
> lambdas that require versions of a package that exclude each other don't
> lock.

## 6. Build one lambda

<sub>source: `lambda-base/build-lambda#_uv_sync`</sub>

The Dockerfile is the one of a single-lambda repo. The build argument
`LAMBDA_PACKAGE` names the member to build, by the `name` of its project:

```bash
docker build --pull --build-arg LAMBDA_PACKAGE=my-lambda -t my-lambda:dev .
```

The image gets that lambda, its dependencies, and the shared packages it
names, and nothing of the other members. A lambda that doesn't depend on
`textstats` doesn't carry it.

Without the argument, the build fails with a message about a missing entry
point. It takes the root for the lambda, and finds no entry point there.

The request in [step 7 of Single-lambda repo](single-lambda-repo.md#7-build-the-image) shows that the image answers.

## What to share, and what to keep in the lambda

- **Share logic that means the same to every lambda.** An algorithm, a
  parser, a transport: the `checksum` package of the examples holds the
  hashing routine, the set of supported algorithms, and the check of the
  configured one.
- **Keep the contract in each lambda.** The `TypedDict`s of a lambda's
  arguments, configuration, and results mirror its schema. They stay next to
  the handler, also when two lambdas have nearly the same ones.

## What you get

One repository where lambdas share code without copies and without a release
to PyPI, lock against one set of versions, and each build into an image of
their own.

## Next steps

- [Testing a lambda](testing-a-lambda.md): tests for each member.
- [Writing a handler](writing-a-handler.md): the handler's contract.
