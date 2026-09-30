# onedata-lambda-sdk

The Python SDK for writing **[Onedata Automation lambdas][automation-lambdas]** — the containerized
operations that run as job executors in [automation workflows][automation-workflows]. You write one
[handler function](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py) per lambda;
the SDK turns the raw OpenFaaS request into typed jobs, runs
your handler, streams its results, sends the mandatory first heartbeat and keeps
the batch alive while it streams, and shapes the response the provider expects.

```python
from onedata_lambda_sdk import Job, JobContext, per_job

@per_job(max_workers=10)
def handle(job: Job[dict], ctx: JobContext[dict]) -> dict:
    return {"result": process(job.args)}
```

## Documentation

The full authoring documentation lives in [`docs/`](docs/):

- **[SDK overview](docs/_overview.md)** — the three-layer model (base image →
  SDK → handler) and how a job batch flows.
- **Guides** — [writing a handler](docs/guides/writing-a-handler.md),
  [a single-lambda repo](docs/guides/single-lambda-repo.md),
  [several lambdas in a uv workspace](docs/guides/shared-code-uv-workspace.md),
  [developing against a vendored SDK wheel](docs/guides/local-sdk-vendored-wheel.md),
  [testing](docs/guides/testing-a-lambda.md),
  [streaming logs and stats](docs/guides/streaming-logs-and-stats.md), and
  [file access](docs/guides/file-access.md).
- **[Runtime internals](docs/internals/runtime-and-lifecycle.md)** — for SDK
  maintainers.

The platform-side contract this SDK implements — how Oneprovider invokes a
lambda, the I/O and relay methods, heartbeats — is in the internal developer
documentation under `docs/automation/internals/lambda/` in
`onedata-dev-documentation`.

## Installation

Requires Python 3.12 or newer.

```bash
pip install onedata-lambda-sdk
```

## Development

```bash
make sync     # create the .venv from the lockfile
make check    # lint (ruff format-check + ruff check + mypy) + tests
make test     # pytest with coverage
```

Run `make help` for the full target list.

## Compatibility

`onedata-lambda-sdk` targets the **v3 lambda model** (`run` / `@per_job` /
`Job` / `JobContext`) and requires Oneprovider `21.02.5` or newer. A v3 lambda
builds on the `onedata/lambda-base-slim:v3` base image — see
[Lambda generations](docs/_overview.md#lambda-generations-v2-and-v3).

[automation-lambdas]: https://onedata.org/docs/stable/user-guide/automation/#lambda
[automation-workflows]: https://onedata.org/docs/stable/user-guide/automation/#workflow
