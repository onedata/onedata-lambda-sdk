---
audience: integrator
source_modules:
  - lambda-base/templates/Dockerfile
  - lambda-base/build-lambda
  - lambda-base/index.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
source_commits:
  lambda-base: 428785a
  onedata-lambda-sdk: cf25bcd
---

# Single-lambda repo

This guide takes you from an empty directory to a built lambda image: one
handler, one repository, one Docker image. It is the simplest way to ship a
lambda and the foundation for the other authoring guides.

## What you'll learn

- How a single-lambda repository is laid out.
- How `pyproject.toml` declares the lambda contract — its dependencies and its
  one entry point.
- How to build the image from the canonical Dockerfile without writing Docker
  build logic.
- How to smoke-test the lambda locally, with no Docker and no provider.

> [!NOTE]
> **Prerequisites.**
> - **Knowledge:** the [handler model](writing-a-handler.md) (`Job`,
>   `JobContext`, the two shapes) and the [SDK overview](../_overview.md).
> - **Tools:** Python 3.12+, [`uv`](https://docs.astral.sh/uv/), and Docker ≥ 23
>   (BuildKit) for the image build. The `onedata/lambda-base-slim:v3` base image
>   (the [v3 generation](../_overview.md#lambda-generations-v2-and-v3)) must be
>   reachable when you build.

## Step 1 — Create the project layout

A single-lambda repo is a normal Python package with a `src/` layout, like the
[echo package](https://github.com/onedata/automation-examples/tree/develop/lambdas/echo)
(which is a member of the examples workspace):

```
my-lambda/
├── pyproject.toml
├── uv.lock
├── Dockerfile            # copied from lambda-base, not hand-written
└── src/my_lambda/
    ├── __init__.py
    └── handler.py
```

Replace *my-lambda* (the project name) and *my_lambda* (the import package)
with your own. The package name is yours; what the build cares about is the
entry point you declare next.

## Step 2 — Declare the contract in `pyproject.toml`

Three things are required: a package name, the `onedata-lambda-sdk`
dependency, and **exactly one** `onedata.lambda` entry point naming your handler.

```toml
[project]
name = "my-lambda"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = ["onedata-lambda-sdk>=1.0"]

[project.entry-points."onedata.lambda"]
handler = "my_lambda.handler:handle"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"
```

The entry point is how the base image finds your code — at runtime it loads the
single registered `onedata.lambda` and hands it to the SDK's `run()`. The
[echo package configuration](https://github.com/onedata/automation-examples/blob/develop/lambdas/echo/pyproject.toml)
declares the same entry point and build backend. The build
**fails** if zero or more than one entry point is declared, so this is a hard
part of the contract, not a convention.

## Step 3 — Write the handler

Put your `handle` function in `src/my_lambda/handler.py`. The
[Writing a handler](writing-a-handler.md) guide covers the function in full; the
smallest valid handler is:

```python
from onedata_lambda_sdk import Job, JobContext, per_job

@per_job(max_workers=1)
def handle(job: Job[dict], ctx: JobContext[dict]) -> dict:
    return {"result": job.args}
```

The function name (`handle`) must match the entry point you declared.

## Step 4 — Add the canonical Dockerfile

Copy the Dockerfile from the base image's templates — do not write your own:

```bash
cp /path/to/lambda-base/templates/Dockerfile .
```

It is a single `FROM` plus a `build-lambda` invocation:

```dockerfile
FROM onedata/lambda-base-slim:v3

ARG LAMBDA_PACKAGE=

USER root
RUN --mount=type=cache,target=/home/app/.cache/uv \
    --mount=type=bind,source=.,target=/build \
    build-lambda "$LAMBDA_PACKAGE"
USER app
```

> [!IMPORTANT]
> Do not edit the build section. All build logic — the `uv` flags, the
> privilege drop to the `app` user, the venv layout — lives in `build-lambda`
> inside the base image, so it evolves with a base-image bump rather than a
> change in your repo. Leave `LAMBDA_PACKAGE` empty: that is what marks this as a
> single-lambda repo (a [uv workspace](shared-code-uv-workspace.md) sets it).

> [!TIP]
> **Source:** the canonical `lambda-base/templates/Dockerfile` and the
> `lambda-base/build-lambda` script it calls.

## Step 5 — Lock dependencies

Resolve and pin the dependency tree. The build needs a `uv.lock` at the repo
root, and committing it makes the image reproducible:

```bash
uv lock
uv sync          # create the local .venv for development
```

You should now have a `uv.lock` and a `.venv/`. The lock is what
`build-lambda` installs from inside the image (`uv sync --frozen`), so the same
versions resolve on your host and in the container.

## Step 6 — Run it locally, without Docker

Before building an image, drive the real runtime against a fixture. The SDK runs
in dev mode (`ONEDATA_LAMBDA_DEV=1`): heartbeats are logged instead of POSTed,
output is not redirected, and the Oneclient mount-wait is skipped — so the whole
lifecycle is visible on your console.

```python
import tempfile

from onedata_lambda_sdk.testing import build_request, run_local
from my_lambda.handler import handle

result = run_local(handle, build_request([{"x": 1}, {"x": 2}]), out_dir=tempfile.mkdtemp())
print(result.envelope)     # {"resultsBatch": [...]}
```

`out_dir` must already exist — `run_local` reads the stream files back from it,
so pass a directory that is there (`tempfile.mkdtemp()` here; the pytest
`tmp_path` fixture in [Testing a lambda](testing-a-lambda.md)).
You should see a `resultsBatch` with one entry per input job. This exercises the
same `run()` the deployed image calls — request parsing, `JobContext`
construction, dispatch, and envelope assembly. For turning this into assertions,
see [Testing a lambda](testing-a-lambda.md).

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#run` — the
> entry point both the image and `run_local` drive. A complete, runnable
> `run_local.py` demo lives in the `lambda-test/` reference repo.

## Step 7 — Build the image

```bash
docker build -t my-lambda:dev .
```

`build-lambda` validates your single entry point, installs the locked
dependencies as the unprivileged `app` user, and produces a runnable image. A
successful build ends with the image tagged `my-lambda:dev`.

To smoke-test the container the way the provider invokes it, pipe a raw request
to its entry point in dev mode:

```bash
echo '{"ctx": {...}, "argsBatch": [...]}' \
  | docker run -i -e ONEDATA_LAMBDA_DEV=1 my-lambda:dev python3 index.py
```

## System packages (optional)

If your lambda needs OS packages (for example `libmagic1` for file-type
detection), declare them — do not add `apt` lines to the Dockerfile:

```toml
[tool.onedata.lambda]
system-packages = ["libmagic1"]
```

`build-lambda` installs them as root before dropping privileges, so the build
section of your Dockerfile stays untouched.

## What you've accomplished

You have a self-contained lambda repository that builds into a deployable image:

```
my-lambda/
├── pyproject.toml        # deps + the single onedata.lambda entry point
├── uv.lock               # pinned, reproducible dependency tree
├── Dockerfile            # the canonical template, unmodified
└── src/my_lambda/
    ├── __init__.py
    └── handler.py        # your handle() function
```

The image is ready to register as a lambda in Onedata (its schema —
`argumentSpecs`, `resultSpecs`, resource limits — is authored alongside the
workflow; see the automation platform docs in `onedata-dev-documentation`).
For GUI setup, see
[lambda configuration](https://onedata.org/docs/stable/user-guide/automation/#lambda-configuration).

## Next steps

- **Write real tests** — [Testing a lambda](testing-a-lambda.md).
- **Emit logs, stats, or streamed results** —
  [Streaming logs and stats](streaming-logs-and-stats.md).
- **Read and write Onedata files** — [File access](file-access.md).
- **Grow to several lambdas with shared code** —
  [Shared code in a uv workspace](shared-code-uv-workspace.md).
