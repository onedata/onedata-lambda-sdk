---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/__init__.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/perjob.py
  - onedata-lambda-sdk/onedata_lambda_sdk/streaming.py
  - lambda-base/index.py
  - lambda-base/build-lambda
  - op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl
  - op-worker/src/modules/automation/task/handlers/atm_task_execution_job_handler.erl
  - op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_callback_handler.erl
  - op-worker/src/workflow_engine/execution_state/workflow_jobs.erl
  - nats-queue-worker/main.go
source_commits:
  onedata-lambda-sdk: ee619fa
  lambda-base: 7b36529
  op-worker: fec9793f15
  nats-queue-worker: 81edf8c
---

<!-- vale Google.Headings = NO -->
# Onedata Lambda SDK
<!-- vale Google.Headings = YES -->

`onedata-lambda-sdk` is the Python SDK for writing
[**Onedata automation lambdas**](https://onedata.org/docs/stable/glossary/#lambda-workflows),
which process jobs in
[automation workflows](https://onedata.org/docs/stable/glossary/#workflow).
Onedata's glossary calls the lambda the definition alone, what these docs call
the lambda's schema; here "lambda" also takes in the handler that the schema
describes and the image that runs it.
Oneprovider sends a lambda its jobs in **batches**, many jobs in one request.
You write one handler function, and a schema that says what the function takes
and gives back. Everything between the wire and your function is done for you:
the base image receives the request and finds your handler, and the SDK turns
the request into typed jobs, calls the handler, streams what it emits, keeps
the batch alive, and shapes the response.

To build a lambda right away, start with
[Single-lambda repo](guides/single-lambda-repo.md).

## The three layers

A lambda image is built from three layers, split by who owns each and how
often it changes. The diagram also shows the two sidecars: containers that
the sidecar injector of the OpenFaaS deployment adds to the lambda's pod when
the lambda's schema asks for them, the Result Streamer for a streamed result
and Oneclient for mounted files.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart TD
    %% Layout: the batch edge ends at the image's border, so that it doesn't cut
    %% through the title; it lands above the first node of the subgraph. No edge
    %% goes back up: one from the sidecar to Oneprovider, or the response's to
    %% OpenFaaS, would close a cycle, and mermaid 10.9 then draws Oneprovider at the
    %% bottom or the image beside OpenFaaS. wrappingWidth keeps a node's label on
    %% its lines in mermaid 11 and newer, which wrap at 200 px; 10.9 doesn't wrap.
    Provider["🏢 Oneprovider"]
    FaaS["☁️ OpenFaaS<br/>gateway, queue and queue worker"]
    subgraph Image["🐳 lambda image"]
        Base["lambda-base<br/>the index.py bootstrap"]
        Sdk["onedata-lambda-sdk<br/>run() + the context's services"]
        Handler["handler<br/>your function"]
    end
    Streamer["📡 Result Streamer sidecar<br/>relays the files to Oneprovider"]
    Oneclient["💻 Oneclient sidecar"]

    Provider -->|"job batch"| FaaS
    FaaS -->|"job batch over HTTP"| Image
    Base -->|"run(handler, raw)"| Sdk
    Sdk -->|"calls"| Handler
    Handler -->|"asks the context for services"| Sdk
    Sdk -.->|"writes the stream files under /out"| Streamer
    Handler -.->|"files under the mount"| Oneclient

    classDef internal fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef user fill:#fedfb9,stroke:#805307,stroke-width:1.5px,color:#000000,font-weight:600
    classDef external fill:#bfc5cb,stroke:#445160,stroke-width:1.5px,stroke-dasharray:5 3,color:#000000,font-weight:600
    classDef group fill:none,stroke:#848d97,stroke-width:1px
    class Base,Sdk internal
    class Handler user
    class Provider,FaaS,Streamer,Oneclient external
    class Image group
```

- **Base image** (`lambda-base`) — the OS, Python, the build script, and a
  bootstrap (`index.py`) that finds your handler and hands the request to the
  SDK. It changes rarely, and every lambda shares it: you build on it with a
  `FROM` line and never edit its build logic.
- **SDK** (`onedata-lambda-sdk`) — the runtime (`run()`), the handler API
  (`Job`, `JobContext`), the services a handler asks its context for, the
  types of the data a lambda exchanges, and the test helpers. The image build
  fails when the lambda doesn't declare it as a dependency. Its version pins
  the contract with Oneprovider: the shape of the request and the response,
  the heartbeat protocol, the format of the streams.
- **Handler** — your code: a function registered as the package's one
  `onedata.lambda` entry point, as in the
  [demo lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/demo/src/demo/handler.py).
  It's the only layer you write.

## What you write

Two things are yours: the handler, and the lambda's schema, which you
configure in the lambda editor of the Onedata GUI.

A handler comes in two shapes:

```python
# Per-job: the SDK runs the loop, and you handle one job at a time.
@per_job
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    ...

# Batch: you get the whole batch and return a list of the same length.
def handle(jobs: list[Job[JobArgs]], ctx: JobContext[TaskConfig]) -> list[JobResult]:
    ...
```

Write the per-job shape unless the work is batch-level by nature, such as one
call that covers every job;
[Writing a handler](guides/writing-a-handler.md#choose-a-shape-per-job-or-batch)
compares the two.

`JobArgs`, `TaskConfig` and `JobResult` are your own `TypedDict`s. A `Job`
carries one job's `args` and its `trace_id`. The `JobContext` is shared by the
whole batch: it carries the `config` of the task, what identifies the workflow
execution and where it runs (the user, the space, the execution, Oneprovider
and Onezone), an access token, and the services below. Each field is
described on the class, in
[`job.py`](https://github.com/onedata/onedata-lambda-sdk/blob/develop/onedata_lambda_sdk/job.py).

| Service | What it does | Guide |
|---|---|---|
| `ctx.logger(name)` | writes entries to an audit log, filtered by the log level of the workflow execution | [Streaming logs and stats](guides/streaming-logs-and-stats.md) |
| `ctx.result_streamer(name)` | appends results or time-series measurements to a stream | [Streaming logs and stats](guides/streaming-logs-and-stats.md) |
| `ctx.heartbeat()` | tells Oneprovider that the batch is alive | [Writing a handler](guides/writing-a-handler.md#keep-a-long-job-alive) |

Because the context hands the services out, a test replaces them with
recorders in memory and leaves the handler as it is; see
[Testing a lambda](guides/testing-a-lambda.md).

The schema says what Oneprovider sends to the lambda and what it expects back.
Kept as a file, it's JSON, and the table uses the names of its keys. Each
part has its counterpart in the handler:

| In the schema | In the handler | Guide |
|---|---|---|
| `argumentSpecs` | the keys of `job.args` | [Writing a handler](guides/writing-a-handler.md) |
| `configParameterSpecs` | the keys of `ctx.config` | [Writing a handler](guides/writing-a-handler.md) |
| a result relayed as `returnValue` | a key of the dict the handler returns for a job | [Writing a handler](guides/writing-a-handler.md) |
| a result relayed as `filePipe` | the name passed to `ctx.result_streamer` or `ctx.logger` | [Streaming logs and stats](guides/streaming-logs-and-stats.md) |
| `mountOneclient` | whether the handler reads files under a mounted path or over REST | [File access](guides/file-access.md) |

The schema and the handler must agree by name. For a whole pair, see the
[handler](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py)
of the checksum lambda and
[its schema](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/calculate-checksum-mounted.json).

> [!WARNING]
> **Nothing compares the handler with the schema** before a job runs: a
> `TypedDict` is a hint for the type checker. An argument the schema doesn't
> declare is a `KeyError` in the handler, and a declared result that the
> returned dict lacks fails the job. Items streamed under a name the schema
> doesn't declare never reach Oneprovider, and in a lambda whose schema
> declares no `filePipe` result at all, writing them raises an error.
<!-- FLAG: ATM-3 changes this: the missing /out is read from the injector's
chart, the base image and the SDK; one run on a deployment settles it. -->

## How a job batch flows

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#run`</sub>

A request carries one shared context and a list of per-job arguments, and
Oneprovider expects a list of results back, one per job. Oneprovider doesn't
call the lambda itself: it posts the request to OpenFaaS, whose queue worker
calls the lambda and posts the response back to Oneprovider. The diagram
follows one batch that succeeds; when a step fails, the response carries an
exception instead of results.

```mermaid
---
config:
  flowchart:
    rankSpacing: 30
    wrappingWidth: 400
    subGraphTitleMargin:
      top: 0
      bottom: 8
---
flowchart TD
    %% Layout: OpenFaaS and Oneprovider are drawn once each, at the bottom, where
    %% the response returns; as the request's source at the top, either would close
    %% a cycle, which mermaid 10.9 tangles, so the request starts at a port.
    %% The steps are declared in the subgraph and their edges below it, so that the
    %% heartbeat edge comes before "S4 --> S5" and runs down the left side.
    %% "S4 ~~~ Streamer" balances it on the right and keeps the steps in one column.
    %% wrappingWidth keeps a node's label on its lines in mermaid 11 and newer,
    %% which wrap at 200 px; 10.9 doesn't wrap.
    Request(["📥 POST from OpenFaaS's queue worker<br/>ctx + argsBatch"]) --> Bootstrap["index.py bootstrap"]
    Bootstrap ---> Run

    subgraph Run["the SDK's run(handler, raw)"]
        S1["1 · redirect stdout and stderr"]
        S2["2 · wait for the Oneclient mount<br/>if the lambda mounts Oneclient"]
        S3["📥 3 · parse the request"]
        S4["💓 4 · send the first heartbeat"]
        S5["5 · build the jobs and the context"]
        S6["6 · call the handler<br/>your code"]
        S7["📤 7 · assemble the response, drain the streams"]
    end

    S1 --> S2 --> S3 --> S4
    S4 -.->|"💓 heartbeats, from here on"| Provider["🏢 Oneprovider"]
    S4 --> S5 --> S6 --> S7
    S4 ~~~ Streamer
    S6 -.->|"items streamed via ctx,<br/>to files under /out"| Streamer["📡 Result Streamer sidecar"]
    S7 -->|"response, written to stdout by index.py"| FaaS["☁️ OpenFaaS<br/>queue worker"]
    FaaS -->|"posts the response"| Provider
    Streamer -.->|"relays"| Provider

    classDef main fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef user fill:#fedfb9,stroke:#805307,stroke-width:1.5px,color:#000000,font-weight:600
    classDef external fill:#bfc5cb,stroke:#445160,stroke-width:1.5px,stroke-dasharray:5 3,color:#000000,font-weight:600
    classDef port fill:#fff,stroke:#888,color:#333,stroke-dasharray:4 3
    classDef group fill:none,stroke:#848d97,stroke-width:1px
    class Bootstrap,S1,S2,S3,S4,S5,S7 main
    class S6 user
    class Provider,FaaS,Streamer external
    class Request port
    class Run group
```

- **The mount wait (2) lasts only until the mount is ready.** It ends as soon
  as the mounted directory shows its content, and fails the batch after
  120 s. A lambda that doesn't mount Oneclient skips it.
- **Streams are drained (7) before the response leaves.** Items still queued are
  written first, and one that can't be written fails the batch.

## What the SDK guarantees

For every handler:

- **Every exception becomes a well-formed response.** A malformed request, a
  handler that raises or calls `sys.exit()`, even a handler module that
  doesn't import (the base image's bootstrap catches that one): Oneprovider
  gets an exception to record. Only a process that is killed answers nothing:
  Oneprovider then gets an error status from OpenFaaS in place of a response,
  and fails the whole batch. A failed job shows in the task's audit log, under
  the job's `trace_id`, unless the log level of the workflow execution drops
  errors (`critical`, `alert` or `emergency`).
- **An expected failure reads cleanly.** A `JobException` is reported as its
  message. Any other exception counts as a bug and is reported with its
  traceback.
- **A `print` can't corrupt the response.** Whatever the lambda's process
  writes to stdout and stderr goes to a file inside the container
  (`/tmp/lambda.out`), which the workflow doesn't show: to report something,
  a handler uses `ctx.logger`.
- **The batch stays alive while the handler streams.** The SDK sends the first
  heartbeat, and further ones as items are written to a stream; after one gets
  through, it sends no other for a tenth of the timeout.

What `@per_job` adds:

- **A failed job doesn't take the other jobs' results with it.** A job that
  raises becomes an exception entry for that job alone, and the other jobs
  return their results, which reach their stores. Oneprovider's workflow
  engine still fails the batch as a whole: none of its items goes on to the
  next parallel box, and all of them go to the lane run's exception store,
  which a retry of the lane run processes again; see
  [failures](guides/writing-a-handler.md#failures).
- **Each completed job keeps the batch alive.** The SDK asks for a heartbeat
  after every job.
- **Results keep the order of the jobs**, also when `max_workers` runs the
  jobs in parallel.

> [!WARNING]
> **A batch that goes silent fails.** From the first heartbeat on, Oneprovider
> fails a batch whose last heartbeat is older than `ctx.timeout_seconds`, at
> its next periodic check of timeouts. A batch handler, or a job that works
> that long without streaming, calls `ctx.heartbeat()` itself;
> see
> [Keep a long job alive](guides/writing-a-handler.md#keep-a-long-job-alive).

## What's next

| Goal | Start with |
|---|---|
| Build your first lambda, from an empty directory to an image | [Single-lambda repo](guides/single-lambda-repo.md) |
| Learn the handler's contract: shapes, types, failures, parallelism | [Writing a handler](guides/writing-a-handler.md) |
| Emit logs, statistics, or streamed results | [Streaming logs and stats](guides/streaming-logs-and-stats.md) |
| Read Onedata files from a handler | [File access](guides/file-access.md) |
| Test a handler without Docker | [Testing a lambda](guides/testing-a-lambda.md) |
| Maintain several lambdas with shared code | [Shared code in a uv workspace](guides/shared-code-uv-workspace.md) |
| Change the SDK itself | [CONTRIBUTING](../CONTRIBUTING.md) |
