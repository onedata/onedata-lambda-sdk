<!-- vale Google.Headings = NO -->
# Contributing to onedata-lambda-sdk
<!-- vale Google.Headings = YES -->

How to change the SDK. To write a lambda with it, start from the
[README](README.md).

## Setup

Clone the repo, or your fork of it when you plan a pull request (see
[Submitting a change](#submitting-a-change)). You need
[uv](https://docs.astral.sh/uv/); it fetches a Python that fits, 3.12 or
newer, when you have none.

```bash
make sync     # create the .venv from the lock file
make check    # lint (ruff, mypy) and the tests
```

A fresh clone passes `make check`. `make format` applies the formatter and the
autofixes, `make test` runs the tests alone, and `make help` lists every
target.

How the runtime works inside is in
[Runtime and lifecycle](docs/internals/runtime-and-lifecycle.md); read it
before you change `run()`.

The [base image](https://github.com/onedata/lambda-base) calls
`run(handler, raw)` and writes what it returns as the response. That call,
with the variable `ONEDATA_LAMBDA_DEV`, is the SDK's side of the contract
that the image's tag `v3` stands for: everything else changes without a new
base image.

## Trying a change in a lambda

For most changes `make check` is enough. The tests drive the runtime in its
dev mode, which doesn't redirect the output, wait for a Oneclient mount, or
send a heartbeat. A change to one of those shows only in an image: build a
lambda against a wheel of your checkout, as
[Using a vendored SDK wheel](docs/guides/local-sdk-vendored-wheel.md)
describes.

## Docs

The docs are in `docs/`: [`_overview.md`](docs/_overview.md) is the entry
point, `guides/` holds one guide per task, and `internals/` says how the SDK
works inside. Each doc names its reader in the `audience` field at its top:
`integrator` for a lambda author, `maintainer` for whoever changes the SDK.

A change to what the SDK does for a handler changes the doc that states it, in
the same pull request. A doc lists the modules it describes under
`source_modules`, so a search finds the docs of a module. A doc's
`source_commits` names the commits that the doc was last checked against: bump
it only when you re-read the whole doc against the code of your change.

```bash
grep -rl "onedata_lambda_sdk/streaming.py" docs/
```

## Submitting a change

The SDK is developed in Onedata's internal repository, which GitHub mirrors. A
change from outside the team comes through GitHub:

1. Fork the [repo](https://github.com/onedata/onedata-lambda-sdk) and create a
   branch from `develop`.
2. Make your change, with the docs it touches, and run `make check`.
3. Open a pull request against `develop`.

A maintainer reviews the pull request and merges it on GitHub.

## Reporting issues

Open an [issue on GitHub](https://github.com/onedata/onedata-lambda-sdk/issues)
with what you were doing, what happened instead, the steps to reproduce it,
and the versions of the SDK and of Python.

## License

By contributing you agree that your contributions are licensed under the
[MIT license](LICENSE.txt).
