---
audience: integrator
source_modules:
  - lambda-base/templates/Dockerfile
  - lambda-base/build-lambda
  - lambda-base/index.py
  - onedata-lambda-sdk/onedata_lambda_sdk/testing.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
source_commits:
  lambda-base: 7b36529
  onedata-lambda-sdk: 49b1b0a
---

# Single-lambda repo

From an empty directory to a built lambda image: one handler, one repository,
one Docker image. The lambda counts the characters of a text, which is enough
to see every part of the path work.

<!-- FLAG: VFS-13872 changes this: the base image on Docker Hub doesn't check
     that the handler loads until it is published again. -->

## When to use this

Start here with your first lambda, and stay with this layout while a repo
holds one lambda. Several lambdas that share code live in one repo as a
[uv workspace](shared-code-uv-workspace.md).

## Prerequisites

- Python 3.12 or newer, and [uv](https://docs.astral.sh/uv/).
- Docker 23 or newer, and access to Docker Hub for the base image,
  `onedata/lambda-base-slim:v3`. It is published for `linux/amd64`: on an ARM
  machine the build runs under Docker's emulation of that platform.
- For step 8 alone: a registry that your Onedata deployment pulls lambda
  images from, and the right to create a lambda in that deployment.

## 1. Lay out the project

```text
my-lambda/
├── pyproject.toml        # the dependencies and the lambda's one entry point
├── uv.lock               # the pinned dependency tree, from step 4
├── Dockerfile            # the template of the base image, from step 6
└── src/my_lambda/
    ├── __init__.py
    └── handler.py        # your handler
```

`my-lambda` is the project's name and `my_lambda` its import package: choose
your own, and keep the two alike. With the build backend of step 2 the
directory under `src/` is the project's name with `_` for `-`.

Create the directories and an empty `src/my_lambda/__init__.py`.

## 2. Declare the lambda in `pyproject.toml`

<sub>source: `lambda-base/build-lambda#main`</sub>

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

The image build requires three things of this file, and fails when any of them
is missing:

| The file has | Because |
|---|---|
| the `onedata-lambda-sdk` dependency | the base image hands every request to the SDK |
| one `onedata.lambda` entry point, no more | it's how the base image finds your handler |
| a `[build-system]` table | without one uv installs the dependencies and skips the project, so the entry point is never registered |

A `name` and a `version` are what uv asks of every project.

## 3. Write the handler

In `src/my_lambda/handler.py`:

```python
from onedata_lambda_sdk import Job, JobContext, per_job

@per_job
def handle(job: Job[dict], ctx: JobContext[dict]) -> dict:
    return {"length": len(job.args["text"])}
```

The module and the function are the ones the entry point names:
`my_lambda.handler:handle`. The handler takes an argument `text` and returns a
result `length`; the lambda's schema declares both under these names in
step 8.

## 4. Lock and install the dependencies

```bash
uv lock
uv sync
```

`uv lock` writes `uv.lock`, which the image build installs from: the image
gets the versions you tested with. `uv sync` creates `.venv/` for the next
step. Commit `uv.lock`, and run `uv lock` again whenever the dependencies in
`pyproject.toml` change: the image build stops on a lock that is behind them.

## 5. Run the handler without Docker

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/testing.py#run_local`</sub>

Save this as `run_local.py` in the repo's root:

```python
import tempfile

from onedata_lambda_sdk.testing import build_request, run_local

from my_lambda.handler import handle

request = build_request([{"text": "abc"}, {"text": "Onedata"}])
result = run_local(handle, request, out_dir=tempfile.mkdtemp())
print(result.envelope)
```

```bash
uv run python run_local.py
```

The last line of the output is the response, with one result per job:

```text
{'resultsBatch': [{'length': 3}, {'length': 7}]}
```

`build_request` makes the request that Oneprovider would send, and `run_local`
passes it through the same runtime that the image runs, in its dev mode: a
heartbeat is logged and not sent, and the runtime's own log lines, which
precede the response, stay on the console. `out_dir` is where a handler's
stream files go; this handler writes none.
[Testing a lambda](testing-a-lambda.md) turns such a run into tests.

## 6. Add the Dockerfile

<sub>source: `lambda-base/templates/Dockerfile`</sub>

Copy the
[template](https://github.com/onedata/lambda-base/blob/develop/templates/Dockerfile)
of the base image into the repo's root as `Dockerfile`, and change nothing in
it:

```dockerfile
# syntax=docker/dockerfile:1.7
FROM onedata/lambda-base-slim:v3

ARG LAMBDA_PACKAGE=

USER root
RUN --mount=type=cache,target=/home/app/.cache/uv \
    --mount=type=bind,source=.,target=/build \
    build-lambda "$LAMBDA_PACKAGE"
USER app
```

The whole build is the `build-lambda` script of the base image, so a newer
base image changes the build and your repo stays as it is. `LAMBDA_PACKAGE`
stays empty in a single-lambda repo.

Add a `.dockerignore` with the line `.venv/`, so the local environment isn't
sent to the build.

A lambda that needs OS packages declares them in `pyproject.toml`, and the
build installs them. They are Debian packages: the base image is built on
`python:3.12-slim`.

```toml
[tool.onedata.lambda]
system-packages = ["libmagic1"]
```

## 7. Build the image

<sub>source: `lambda-base/build-lambda#main`</sub>

```bash
docker build --pull -t my-lambda:dev .
```

`--pull` fetches the current base image: the tag `v3` moves, and without it
Docker builds on whatever copy the machine holds.

The build ends by loading the handler the way the image does on a request. A
handler that can't be loaded, for a missing `[build-system]` table or for an
import that fails, stops the build and not the first job. To find the step that
stopped a build, see the [README of the base image](https://github.com/onedata/lambda-base/blob/develop/README.md#what-the-build-does), which lists every step.

To see the image answer a request, write one to a file and pipe it in:

```bash
uv run python -c "
import json
from onedata_lambda_sdk.testing import build_request
print(json.dumps(build_request([{'text': 'abc'}])))" > request.json

docker run -i -e ONEDATA_LAMBDA_DEV=1 my-lambda:dev python3 index.py < request.json
```

The response is the last line of the output:

```text
{"resultsBatch": [{"length": 3}]}
```

`ONEDATA_LAMBDA_DEV=1` is the dev mode of step 5. Without it the runtime
tries for about 50 s to send its first heartbeat to Oneprovider, in silence,
and then fails the request.

## 8. Push the image and create the lambda

Tag the image for a registry that your Onedata deployment pulls lambda images
from, and push it:

```bash
docker tag my-lambda:dev REGISTRY/my-lambda:1
docker push REGISTRY/my-lambda:1
```

Then create the lambda in Onedata, with this in its schema:

| Entry of the schema | Value |
|---|---|
| the Docker image | the name you pushed |
| an argument | name `text`, data type `string` |
| a result | name `length`, data type `number`, relayed as `returnValue` |

The [schema of the echo lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/echo/echo.json) is a complete schema of this size, as the JSON
file that Onedata keeps. How each part of a schema meets the handler is in the
[overview](../_overview.md#what-you-write).

<!-- FLAG: VFS-13164 changes this: link the page of the public documentation
     that creates a lambda in the GUI and runs it, once the automation chapter
     is published. This repo covers the handler's code; the GUI steps aren't
     described here. -->

## What you get

A repository that builds into a lambda image with one command, a handler you
can run without Docker, and a build that fails early: on a missing
requirement, and on a handler that doesn't load.

## Next steps

- [Writing a handler](writing-a-handler.md): the handler's contract, with
  typed arguments, failures, and parallel jobs.
- [Testing a lambda](testing-a-lambda.md): unit tests, and tests through the
  runtime.
- [Streaming logs and stats](streaming-logs-and-stats.md): what a handler
  sends besides its results.
- [File access](file-access.md): reading Onedata files from a handler.
