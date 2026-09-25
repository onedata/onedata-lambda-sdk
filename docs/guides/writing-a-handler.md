---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/perjob.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - onedata-lambda-sdk/onedata_lambda_sdk/types.py
  - onedata-lambda-sdk/onedata_lambda_sdk/__init__.py
source_commits:
  onedata-lambda-sdk: cf25bcd
---

# Writing a handler

A lambda's handler is one Python function. You write the logic for processing
a job; the SDK turns the raw request into typed jobs, runs your function, and
shapes the response. This guide covers the function itself — its signature, how
to type its input and output, the services it is handed, and how failures are
reported.

## When to use this

Read this guide when you are:

- Writing the `handle` function for a new lambda.
- Deciding between per-job and batch processing.
- Working out how a failing job should be reported.
- Adding parallelism or one-time validation to a handler.

> [!NOTE]
> **Prerequisites.** You should understand what a lambda is and how a batch
> flows through the runtime — see the [SDK overview](../_overview.md). For
> turning a handler into a buildable, shippable image, see
> [Single-lambda repo](single-lambda-repo.md). This guide assumes basic Python
> typing (`TypedDict`, generics).

## The handler contract

A lambda exposes exactly one handler, registered as the `onedata.lambda` entry
point in its `pyproject.toml` (the [Single-lambda repo](single-lambda-repo.md)
guide covers that wiring). At runtime the base image loads that function and the
SDK's `run()` drives it — you never call `run()` yourself.

The handler signs against two SDK types: `Job`, a single unit of work, and
`JobContext`, the state shared across the whole batch.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/job.py#Job` and
> `onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext`

`Job[A]` carries two fields: `args` (this job's typed input) and `trace_id`
(its identifier across logs, assigned by the framework).
`JobContext[C]` carries the typed task `config`, read-only identity fields
(`space_id`, `user_id`, `access_token`, `oneprovider_domain`, …), and the
runtime services. Per-job state lives on the `Job`; the context is common to
every job in the batch, including when they run in parallel.

## Choose a shape: per-job or batch

The SDK accepts the handler in either of two shapes.

**Per-job** — you process one job and return its result; the SDK owns the loop.
This is the common case.

```python
from onedata_lambda_sdk import Job, JobContext, per_job

@per_job(max_workers=10)
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    ...
```

**Batch** — you receive the whole list of jobs and return a list of results the
same length. Reach for this only when the work is inherently batch-level (a
single setup shared across jobs, one bulk call covering all of them).

```python
from onedata_lambda_sdk import Job, JobContext

def handle(jobs: list[Job[JobArgs]], ctx: JobContext[TaskConfig]) -> list[JobResult]:
    ...
```

`@per_job` adapts your per-job function into the batch shape the runtime calls,
so both styles reach `run()` the same way — the entry point always points at the
final (decorated, in the per-job case) function.

```mermaid
flowchart TB
    Run["🧰 run() calls handler(jobs, ctx)"] --> Shape{handler style}

    Shape -->|"@per_job"| PJ
    subgraph PJ["per-job · SDK owns the loop"]
        direction TB
        Loop[🔄 for each job] --> Call["✍️ your handle(job, ctx)"]
        Call --> Catch{raised?}
        Catch -->|"no"| Collect[collect result, in order]
        Catch -->|"yes"| Wrap[❌ AtmException · this job only]
        Wrap --> Collect
        Collect --> Loop
    end

    Shape -->|"batch"| Batch["✍️ your handle(jobs, ctx)<br/>you loop and return the list"]

    PJ --> Resp["📦 resultsBatch"]
    Batch --> Resp

    classDef ours fill:#4ECDC4,stroke:#0B7285,color:#000
    classDef yours fill:#FFE4B5,stroke:#E8890C,color:#000
    classDef error fill:#E63946,stroke:#9D0208,color:#fff
    class Run,Loop,Collect,Resp ours
    class Call,Batch yours
    class Wrap error
```

*With `@per_job` the loop and the per-job `AtmException` wrapping are SDK code
(teal); you write only the per-item function (amber). Batch style hands you the
whole list and the loop is yours.*

What `@per_job` gives you that batch style does not:

- **The loop and result assembly** — results come back in input order, even
  under parallelism.
- **Per-job failure isolation** — see [Failures](#failures).
- **A heartbeat per completed job** — progress is signaled for you.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#per_job`

## Type your arguments, config, and results

The generics on `Job[A]` and `JobContext[C]` are yours to fill. Declare the
shapes with `TypedDict` so your editor and `mypy` check the handler against the
lambda's declared interface:

```python
from typing import TypedDict
from onedata_lambda_sdk import AtmFile

class JobArgs(TypedDict):       # fields correspond to argumentSpecs entries
    file: AtmFile

class TaskConfig(TypedDict):    # the lambda's configParameterSpecs
    algorithm: str

class JobResult(TypedDict):     # fields correspond to returned resultSpecs entries
    result: dict
```

Keep these types next to the handler as a record of its interface. The SDK's
`Atm*` types (`AtmFile`, `AtmException`, and the rest) describe the JSON values
passed between the lambda and Oneprovider.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/types.py#AtmFile` —
> and the other wire types exported from the package root.

### Match the interface to the lambda schema

The **lambda schema** is the definition of a lambda revision registered in an
Onedata automation inventory. It specifies the execution settings, configuration
parameters, arguments, and results. You configure it in the inventory's lambda
editor; it is also included in an exported lambda JSON file. `pyproject.toml`
defines the Python package and entry point, while the workflow schema defines
tasks, stores, and their connections.

The fields of your Python types must match the named entries in that lambda
definition. For the types above:

| Python field | Schema entry | How the handler uses it |
|--------------|--------------|-------------------------|
| `TaskConfig.algorithm` | `configParameterSpecs`: name `algorithm`, data type `string` | `ctx.config["algorithm"]` |
| `JobArgs.file` | `argumentSpecs`: name `file`, data type `file`, requested attribute `fileId` | `job.args["file"]["fileId"]` |
| `JobResult.result` | `resultSpecs`: name `result`, data type `object`, relay method `returnValue` | `return {"result": {...}}` |

Each field corresponds to a named schema entry; the Python class names are only
for your code. A `TypedDict` or `Literal` annotation does not create schema
entries, supply defaults, or validate values at runtime. Declare required values,
defaults, and allowed values in the schema, and use a
[precondition](#validate-once-with-a-precondition) for handler-side checks that
apply to the whole batch.

The SDK does not check that the Python types and schema agree. For streamed
results, see
[Match stream names to the schema](streaming-logs-and-stats.md#match-stream-names-to-the-schema).

For a complete example, compare the
[checksum handler](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py)
with its
[lambda schema dump](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/calculate-checksum-mounted.json).

## Reach for context services

A handler rarely needs more than its `args` and `config`, but when it does, the
`JobContext` vends the runtime services rather than expecting you to import or
construct them:

- `ctx.heartbeat()` — signal progress on a long-running job (throttled by the
  runtime, so calling it often is safe).
- `ctx.logger(name)` — open an audit-log stream filtered to the batch's log
  level.
- `ctx.result_streamer(name)` — open a stream for incremental results or
  time-series measurements.

The two stream services are covered in
[Streaming logs and stats](streaming-logs-and-stats.md); reading Onedata files
is covered in [File access](file-access.md). The point here: ask the context for
a service instead of reimplementing it.

## Failures

How a job fails determines how it is reported, and that is a deliberate part of
the contract.

- **Expected failure** — raise `JobException` with a human-readable message
  (bad config, a failed REST call, a missing prerequisite). The SDK reports just
  the message, no traceback.
- **Unexpected failure** — any other exception is treated as a bug and reported
  with a full traceback, so you can debug it.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobException`
> and `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#_run_one`

With `@per_job`, a raised exception fails **only that job** — the SDK turns it
into an `AtmException` entry at that job's position and the rest of the batch
still returns its results:

```python
@per_job(max_workers=10)
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    file_id = job.args["file"]["fileId"]
    if not is_supported(ctx.config["algorithm"]):
        raise JobException(f"Unsupported algorithm {ctx.config['algorithm']!r}")
    return {"result": process(file_id)}
```

In **batch** style there is no automatic isolation: you decide what each list
entry is. A successful entry is a result dict, `None` means "no result for this
job" (or a result delivered through a stream), and a per-job error is an
`AtmException` you place yourself. Your returned list **must** be the same length
as `jobs` — a mismatch is reported as a top-level batch failure.

```python
from onedata_lambda_sdk import AtmException, Job, JobContext

def handle(jobs: list[Job[JobArgs]], ctx: JobContext[TaskConfig]) -> list[JobResult | AtmException | None]:
    results: list[JobResult | AtmException | None] = []
    for job in jobs:
        try:
            results.append({"result": process(job.args["file"]["fileId"])})
        except Exception as ex:
            results.append(AtmException(exception=str(ex)))   # fail just this entry
    return results
```

`AtmException(exception=...)` is the same wire shape `@per_job` produces
automatically; in batch style you construct it yourself for the entries that fail.


> [!IMPORTANT]
> A failure the SDK cannot attribute to one job — a malformed request, a
> handler that raises outside the per-job loop — becomes a single top-level
> `{"exception": ...}` for the whole batch. Per-job `AtmException` entries and a
> top-level exception are different outcomes; the [overview](../_overview.md#what-the-framework-guarantees)
> summarizes which is which.

## Run jobs in parallel

`@per_job` is **sequential by default** (`max_workers=1`). Pass `max_workers > 1`
to run jobs on a thread pool — the context services are thread-safe, and results
are still assembled in input order:

```python
from onedata_lambda_sdk import DEFAULT_MAX_WORKERS, per_job

@per_job(max_workers=DEFAULT_MAX_WORKERS)
def handle(job, ctx):
    ...
```

Use `DEFAULT_MAX_WORKERS` for the SDK's standard degree of parallelism rather
than picking a number. It is a deliberate fixed value, **not** derived from
`os.cpu_count()`: that reports the host's cores and ignores the pod's cgroup CPU
limit, and peak memory grows with the worker count (each job may hold a read
buffer). Lambdas with a different profile pass their own `max_workers`.

> [!WARNING]
> Leave a handler with ordering-sensitive side effects (creating a directory
> tree, appending to a shared resource) at the default sequential setting —
> parallelizing it can race. Parallelism is for independent per-file work.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#DEFAULT_MAX_WORKERS`

## Validate once with a precondition

When a check applies to the whole batch — a config value, a one-time setup —
put it in a `precondition` instead of repeating it in every job:

```python
def _check_config(ctx: JobContext[TaskConfig]) -> None:
    assert_supported(ctx.config["algorithm"])  # raises JobException if not

@per_job(max_workers=DEFAULT_MAX_WORKERS, precondition=_check_config)
def handle(job, ctx):
    ...
```

The precondition runs **once before any job is dispatched**. Raising
`JobException` there fails the whole batch with one clean top-level exception —
the right outcome for a task-level error, rather than the same per-job failure
repeated across every result.

## Complete examples

The fragments above are intentionally partial. For full, buildable handlers in
both styles, read the worked examples:

> [!TIP]
> **Per-job, mounted file access:**
> `automation-examples/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py`
> **Batch (one sleep shared across the batch):**
> `automation-examples/lambdas/echo/src/echo/handler.py`

## What you get

A single function that the SDK can run: typed against the lambda's contract,
returning results in the shape the provider expects, failing cleanly per job or
per batch, and parallel when it helps. With the handler written, turn it into an
image with [Single-lambda repo](single-lambda-repo.md), and verify it without
Docker using [Testing a lambda](testing-a-lambda.md).
