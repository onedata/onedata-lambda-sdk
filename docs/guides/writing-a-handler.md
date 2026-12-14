---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/perjob.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - onedata-lambda-sdk/onedata_lambda_sdk/types.py
  - onedata-lambda-sdk/onedata_lambda_sdk/streaming.py
  - onedata-lambda-sdk/onedata_lambda_sdk/logging.py
  - op-worker/src/modules/automation/task/handlers/atm_task_execution_job_handler.erl
  - op-worker/src/modules/automation/workflow/lane/atm_lane_execution_status.erl
  - ctool/src/automation/workflow_schema/atm_lane_schema.erl
source_commits:
  onedata-lambda-sdk: 3567b72
  op-worker: fec9793f15
  ctool: 66abeef0
---

# Writing a handler

A handler is the one function of a lambda: it takes jobs and returns their
results. It leaves you six decisions: its shape, the types of its data, how a
job fails, what to check once for the whole batch, when to send a heartbeat,
and how many jobs run at once.

## When to use this

You have a lambda that builds and runs, from
[Single-lambda repo](single-lambda-repo.md), and now write what its handler
does. The snippets below show parts of a handler: names such as `process`
stand for your own code. To try one, give the `run_local.py` of that guide's
[step 5](single-lambda-repo.md#5-run-the-handler-without-docker) a request
that fits it, such as
`build_request([{"file": {"fileId": "f1"}}], config={"algorithm": "md5"})`.

## Choose a shape: per-job or batch

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#per_job`</sub>

```python
from onedata_lambda_sdk import Job, JobContext, per_job

# Per-job: you handle one job and return its result.
@per_job
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    ...

# Batch: you get every job of the batch and return one entry per job.
def handle(jobs: list[Job[JobArgs]], ctx: JobContext[TaskConfig]) -> list[JobResult]:
    ...
```

| Aspect | `@per_job` | Batch |
|---|---|---|
| The loop over the jobs | the SDK's | yours |
| The order of the results | kept by the SDK | yours to keep: one entry per job, in the jobs' order |
| A job that raises | gets an exception of its own; the other jobs keep their results | takes the batch's results with it, unless you catch it; see [Failures](#failures) |
| Heartbeats | one asked for after each job | yours to call; see [Keep a long job alive](#keep-a-long-job-alive) |
| Jobs at once | `max_workers`; see [Run jobs in parallel](#run-jobs-in-parallel) | yours to build |
| A check of the whole batch | `precondition`; see [Validate once with a precondition](#validate-once-with-a-precondition) | the first lines of the handler |

`JobArgs`, `TaskConfig`, and `JobResult` are your own types, from the next
section.

Write the per-job shape. Reach for the batch shape only when the work is
batch-level by nature: one setup shared by the jobs, or one bulk call that
covers them all.

The entry point in `pyproject.toml` names the function as you defined it, with
`@per_job` on it or without.

## Type the arguments, the configuration, and the results

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext`</sub>

`Job[A]` and `JobContext[C]` take your own types. Declare them as `TypedDict`s
next to the handler, so that the editor and `mypy` check the handler against
them:

```python
from typing import TypedDict

from onedata_lambda_sdk import AtmFile, AtmObject

class JobArgs(TypedDict):       # one field per entry of argumentSpecs
    file: AtmFile

class TaskConfig(TypedDict):    # one field per entry of configParameterSpecs
    algorithm: str

class JobResult(TypedDict):     # one field per result relayed as returnValue
    result: AtmObject
```

Each field stands for a named entry of the lambda's schema. The types above
are cut down from the checksum lambda's.
[Its schema](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/calculate-checksum-mounted.json)
holds the entries:

| Python field | Schema entry | In the handler |
|---|---|---|
| `JobArgs.file` | `argumentSpecs`: name `file`, data type `file`, with `fileId` among the requested attributes | `job.args["file"]["fileId"]` |
| `TaskConfig.algorithm` | `configParameterSpecs`: name `algorithm`, data type `string` | `ctx.config["algorithm"]` |
| `JobResult.result` | `resultSpecs`: name `result`, data type `object`, relayed as `returnValue` | `return {"result": {...}}` |

The class names are yours; the field names are the schema's. The data type
that the schema gives an entry decides the Python type of its value:

| Schema data type | Python type |
|---|---|
| `string` | `str` |
| `number` | `int` or `float` |
| `boolean` | `bool` |
| `object` | `AtmObject`, a `dict[str, Any]` |
| `array` | `list` of the item's type |
| `file` | `AtmFile` |
| `dataset` | `AtmDataset` |
| `group` | `AtmGroup` |
| `range` | `AtmRange` |
| `timeSeriesMeasurement` | `AtmTimeSeriesMeasurement` |

The `Atm*` types are `TypedDict`s of the SDK; their fields are in
[`types.py`](https://github.com/onedata/onedata-lambda-sdk/blob/develop/onedata_lambda_sdk/types.py).

An argument that the schema marks optional and gives no default, and that the
task leaves without a value, is missing from `job.args`: declare its field
`NotRequired`, and read it with `job.args.get(...)`.

A `TypedDict` or `Literal` annotation doesn't create schema entries, supply
defaults, or validate values at runtime. Required values, defaults, and
allowed values are declared in the schema. Nothing compares the schema with
these types. The [overview](../_overview.md#what-you-write) says what a
mismatch does.

## Failures

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#_run_one`,
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#run`</sub>

A handler fails a job by raising. Raise `JobException` for a failure you
expect, such as a file of the wrong kind or a call that was refused: it's
reported as its message. Any other exception counts as a bug and is reported
with its traceback.

```python
import os

from onedata_lambda_sdk import JobException, mounted_file_path

@per_job
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    path = mounted_file_path(job.args["file"]["fileId"])
    if not os.path.isfile(path):
        raise JobException(f"Not a regular file: {job.args['file']['fileId']}")
    return {"result": checksum(path, ctx.config["algorithm"])}
```

In the batch shape you place the failure of a job yourself, as an
`AtmException` at the job's position:

```python
from onedata_lambda_sdk import AtmException, Job, JobContext

def handle(
    jobs: list[Job[JobArgs]], ctx: JobContext[TaskConfig]
) -> list[JobResult | AtmException | None]:
    results: list[JobResult | AtmException | None] = []
    for job in jobs:
        try:
            results.append({"result": process(job.args["file"]["fileId"])})
        except OSError as ex:
            results.append(AtmException(exception=str(ex)))
    return results
```

An entry of the list is a result dict, an `AtmException`, or `None` for a job
without results to return. `None` fits a lambda whose every result is streamed.
A `@per_job` handler returns `None` in the same case.

What Oneprovider gets depends on where it went wrong:

| What goes wrong | Shape | Oneprovider gets |
|---|---|---|
| a job raises | `@per_job` | an exception for that job, results for the rest |
| the [`precondition`](#validate-once-with-a-precondition) raises | `@per_job` | one exception for the whole batch |
| the handler raises | batch | one exception for the whole batch |
| a [buffered stream](streaming-logs-and-stats.md#buffered-or-unbuffered) finds no directory `/out` | either | one exception for the whole batch, with its message |
| an item streamed to a buffered stream can't be written for another reason, such as being a value that JSON can't hold | either | one exception for the whole batch, with a traceback |
| a result that JSON can't hold, `NaN` and the infinities included | either | one exception for the whole batch, with a traceback |
| the request can't be parsed | either | one exception for the whole batch, with a traceback |
| the Oneclient mount doesn't appear, or the first heartbeat isn't delivered | either | one exception for the whole batch, with a fixed message |
| the handler returns a list of another length than `jobs` | batch | the list, which Oneprovider rejects: the whole batch fails |

> [!WARNING]
> **A handler has to be safe to run twice on the same input.** Oneprovider
> keeps the results of the jobs that succeeded, and still sets the whole
> batch of a failed job aside. When the lane run is retried, automatically
> while the lane's retries last or by hand, every job of that batch runs
> again.

Failed jobs also count toward the lane's instant-failure threshold. One
exception for the whole batch counts every job of the batch as failed. Once
the failed share of the jobs handed to the task is above the threshold,
Oneprovider stops the task and its lane run. The threshold is
`instantFailureExceptionThreshold` in the lane's schema, 0.1 by default. A run
stopped this way isn't retried automatically: only a user can repeat it. The
same holds for a run that a
[refused streamed item](streaming-logs-and-stats.md#declare-the-streams-in-the-schema)
stopped.

Oneprovider records a failed job in the task's audit log, as an entry of
severity `error` under the job's `trace_id`, when the log level of the
workflow execution lets errors through.

## Validate once with a precondition

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#per_job`</sub>

A check that concerns the whole batch, such as a configuration value, goes
into a `precondition`. It runs once, before any job:

```python
def check_config(ctx: JobContext[TaskConfig]) -> None:
    if ctx.config["algorithm"] not in SUPPORTED:
        raise JobException(f"Unsupported algorithm {ctx.config['algorithm']!r}")

@per_job(precondition=check_config)
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    ...
```

A `JobException` raised there fails the batch with one message. The same check
in the handler would repeat the failure in every job.

## Keep a long job alive

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_make_heartbeat_sender`,
`onedata-lambda-sdk/onedata_lambda_sdk/logging.py#Logger.stream_items`</sub>

Call `ctx.heartbeat()` yourself wherever the handler can work for nine tenths of
`ctx.timeout_seconds` without the SDK asking for a heartbeat. The limit is nine
tenths because asking for another heartbeat sends nothing for up to a tenth
of the timeout after a delivered one. For the same reason, calling
`ctx.heartbeat()` often costs nothing.

The SDK sends the first heartbeat, and asks for one:

- after each job of a `@per_job` handler
- when items are written to a stream
- when the handler logs, whatever the log level

From the first heartbeat on, Oneprovider fails a batch that sends none for
longer than `ctx.timeout_seconds`, 30 minutes unless the administrator of
Oneprovider changed it. It notices at a periodic check, every 30 minutes as
shipped. So a silent batch fails 30 to 60 minutes after its last heartbeat.

```python
def handle(jobs: list[Job[JobArgs]], ctx: JobContext[TaskConfig]) -> list[JobResult]:
    results: list[JobResult] = []
    for job in jobs:
        results.append({"result": process(job.args["file"]["fileId"])})
        ctx.heartbeat()
    return results
```

## Run jobs in parallel

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#DEFAULT_MAX_WORKERS`</sub>

`@per_job` runs the jobs one after another. With `max_workers` above 1, it runs
them on a thread pool. The context's services can be called from every
thread. The results keep the order of the jobs.

```python
from onedata_lambda_sdk import DEFAULT_MAX_WORKERS, per_job

@per_job(max_workers=DEFAULT_MAX_WORKERS)
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    ...
```

`DEFAULT_MAX_WORKERS` is 10: a suggested value that you pass yourself, not what
`@per_job` uses when you pass nothing. It's a fixed value, not derived from
`os.cpu_count()`: that function reports the host's cores, and ignores a CPU
limit that the lambda's resources may set on its pod. Peak memory also grows
with the worker count, because each job may hold a read buffer. Pass your own
number when the lambda's work calls for another, such as one that is light on
memory and waits on the network.

> [!WARNING]
> **Parallel jobs race on what they share.** A handler whose side effects
> depend on order, such as creating a directory tree or appending to one file,
> stays sequential.

## What you get

A handler that states its interface in types, fails one job without failing
the rest, stays alive through long work, and runs jobs in parallel where they
are independent.

Two whole handlers to read: the per-job
[checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py),
with a precondition and parallel jobs, and the batch-shaped
[echo lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/echo/src/echo/handler.py).

## Next steps

- [Testing a lambda](testing-a-lambda.md): tests for the handler, and for the
  failures above.
- [Streaming logs and stats](streaming-logs-and-stats.md): the logger and the
  result streams of the context.
- [File access](file-access.md): reading the files that the jobs name.
