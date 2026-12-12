# Contributing to onedata-lambda-sdk

How to change the SDK. To write a lambda with it, start from the
[README](README.md).

## Setup

Clone the repo, or your fork of it when you plan a pull request (see
[Submitting a change](#submitting-a-change)). You need
[uv](https://docs.astral.sh/uv/). It fetches a Python that fits, 3.12 or
newer, when you have none.

```bash
make sync     # create the .venv from the lock file
make check    # lint (ruff, mypy) and the tests
```

A fresh clone passes `make check`. `make format` applies the autofixes, then
the formatter. `make test` runs the tests alone. `make help` lists every
target.

How the runtime works inside is in
[Runtime and lifecycle](docs/internals/runtime-and-lifecycle.md). Read it
before you change `run()`.

## The contract with the base image

The [base image](https://github.com/onedata/lambda-base) calls `run(handler, raw)` and writes what it returns as the
response. That call and the variable `ONEDATA_LAMBDA_DEV` are the SDK's side of
the contract that the image's tag `v3` stands for. The image also relies on two
names. `build-lambda` requires the distribution `onedata-lambda-sdk`. The
bootstrap imports the module `onedata_lambda_sdk`. A change that breaks any of
these needs a new tag of the base image; see
[What a change reaches](https://github.com/onedata/lambda-base/blob/develop/CONTRIBUTING.md#what-a-change-reaches).
Everything else changes without a new tag.

## The contract with Oneprovider

The SDK's version pins its contract with Oneprovider: the shape of the
request and the response, the heartbeat protocol, and the format of the
streams. A change to the contract bumps the SDK's version and updates the
Oneprovider row of the README's [Compatibility](README.md#compatibility).

## Trying a change in a lambda

For most changes `make check` is enough. The tests that go through `run()` drive
the runtime in its dev mode. Dev mode doesn't redirect the output, wait for a
Oneclient mount, or send a heartbeat. White-box tests in `tests/test_runtime.py`
cover those three, with dev mode off. No test runs `run()` with dev mode off.
How `run()` puts the three together shows in a deployment, with a real mount and
real heartbeats. Build a lambda against a wheel of your checkout, as
[Using a vendored SDK wheel](docs/guides/local-sdk-vendored-wheel.md) describes, and run it there.

## Docs

The docs are in `docs/`:

- **[`_overview.md`](docs/_overview.md)** — the entry point
- **`guides/`** — one guide per task
- **`internals/`** — how the SDK works inside

Each doc names its reader in the `audience` field at its top:
`integrator` for a lambda author, `maintainer` for whoever changes the SDK.

A change to what the SDK does for a handler changes the doc that states it, in
the same pull request. A doc lists the modules it describes under
`source_modules`. A search then finds the docs of a module:

```bash
grep -rl "onedata_lambda_sdk/streaming.py" docs/
```

A doc's `source_commits` names the commits that the doc was last checked
against. Bump it only when you re-read the whole doc against the code of your
change.

## Submitting a change

The SDK is developed in Onedata's internal repository. GitHub mirrors it. A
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
