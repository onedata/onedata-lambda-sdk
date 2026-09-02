# onedata-lambda-sdk

The Python SDK for writing **Onedata Automation lambdas** — the containerized
operations that run as job executors in automation workflows. You write one
handler function; the SDK turns the raw OpenFaaS request into typed jobs, runs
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

A given SDK release targets a specific lambda generation and a compatible
Oneprovider line (see
[Lambda generations](docs/_overview.md#lambda-generations-v2-and-v3) for what
v2 and v3 mean):

| onedata-lambda-sdk | Lambda model | Compatible Oneprovider |
|--------------------|--------------|------------------------|
| `1.x` | v3 — `run` / `@per_job` / `Job` / `JobContext` | `21.02.5`+ |
| `0.3.x` | v2 — `handle(request, heartbeat_callback)` | `21.02.5`+ |
| `0.2.x` | v2 | `21.02.3` – `21.02.4` |
| `0.1.x` | v2 | `21.02.1` – `21.02.2` |

> The `0.x` releases were published under the former distribution name
> `onedata-lambda-utils`; `1.x` onwards is `onedata-lambda-sdk`.

The `1.x` line is a breaking redesign of the `0.x` (v2) SDK: the handler
signature changed, and services (logging, result streaming) are now vended by the
`JobContext` rather than constructed directly. See
[Writing a handler](docs/guides/writing-a-handler.md).
