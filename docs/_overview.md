---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/__init__.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/perjob.py
  - onedata-lambda-sdk/onedata_lambda_sdk/streaming.py
  - onedata-lambda-sdk/onedata_lambda_sdk/logging.py
  - lambda-base/index.py
  - lambda-base/build-lambda
  - op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl
  - op-worker/src/modules/automation/task/handlers/atm_task_execution_job_handler.erl
  - op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_callback_handler.erl
  - op-worker/src/workflow_engine/execution_state/workflow_jobs.erl
  - nats-queue-worker/main.go
source_commits:
  onedata-lambda-sdk: 3567b72
  lambda-base: 12d0556
  op-worker: fec9793f15
  nats-queue-worker: 81edf8c
---

<!-- vale Google.Headings = NO -->
# Onedata Lambda SDK
<!-- vale Google.Headings = YES -->

`onedata-lambda-sdk` is the Python SDK for writing
[**Onedata automation lambdas**](https://onedata.org/docs/stable/glossary/#lambda-workflows).
A lambda processes the jobs of
[automation workflows](https://onedata.org/docs/stable/glossary/#workflow).
Oneprovider sends a lambda its jobs in **batches**, many jobs in one request.
You write one handler function, and a schema that says what the function takes
and gives back. Everything between the wire and your function is done for you.
The base image receives the request and finds your handler. The SDK turns the
request into typed jobs, calls the handler, streams what it emits, keeps the
batch alive, and shapes the response.

In Onedata's glossary, the lambda is the definition alone. These docs call
that definition the lambda's schema. In them, "lambda" also takes in the
handler that the schema describes, and the image that runs it.

To build a lambda right away, start with
[Single-lambda repo](guides/single-lambda-repo.md).

## The three layers

A lambda image is built from three layers, split by who owns each and how
often it changes. Two sidecars join the lambda's pod when its schema asks for
them: the Result Streamer for a streamed result, and Oneclient for mounted
files. The diagram leaves out the response and the heartbeats on their way
back; [How a job batch flows](#how-a-job-batch-flows) draws them.

```mermaid
---
config:
  layout: dagre
  look: classic
  flowchart:
    wrappingWidth: 400
---
flowchart TD
    %% Layout: the batch edge ends at the image's border, so that it doesn't cut
    %% through the title; it lands above the first node of the subgraph. No edge
    %% goes back up: one from the sidecar to Oneprovider, or the response's to
    %% OpenFaaS, would close a cycle, and mermaid 10.9 then draws Oneprovider at the
    %% bottom or the image beside OpenFaaS. wrappingWidth keeps a node's label on
    %% its lines in mermaid 11 and newer, which wrap a long label; 10.9 doesn't wrap.
    Provider["🏢 Oneprovider"]
    FaaS["☁️ OpenFaaS<br/>gateway, queue and queue worker"]
    subgraph Image["🐳 lambda image"]
        Base["lambda-base<br/>the index.py bootstrap"]
        SDK["🧩 onedata-lambda-sdk<br/>run() + the context's services"]
        Handler["🐳 handler<br/>your function"]
    end
    Streamer["📡 Result Streamer sidecar<br/>relays the files to Oneprovider"]
    Oneclient["💻 Oneclient sidecar"]

    Provider -->|"job batch"| FaaS
    FaaS -->|"job batch over HTTP"| Image
    Base -->|"run(handler, raw)"| SDK
    SDK -->|"handler(jobs, ctx)"| Handler
    Handler -->|"ctx.logger(name), ctx.result_streamer(name),<br/>ctx.heartbeat()"| SDK
    SDK -.->|"stream files under /out"| Streamer
    Handler -.->|"files under the mount"| Oneclient

    classDef internal fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef user fill:#fedfb9,stroke:#805307,stroke-width:1.5px,color:#000000,font-weight:600
    classDef external fill:#bfc5cb,stroke:#445160,stroke-width:1.5px,stroke-dasharray:5 3,color:#000000,font-weight:600
    classDef group fill:none,stroke:#848d97,stroke-width:1px
    class Base,SDK internal
    class Handler user
    class Provider,FaaS,Streamer,Oneclient external
    class Image group
```

- **Base image** (`lambda-base`) — the OS, Python, the build script, and a
  bootstrap (`index.py`) that finds your handler and hands the request to the
  SDK. It changes rarely. Every lambda shares it: you build on it with a
  `FROM` line and never edit its build logic.
- **SDK** (`onedata-lambda-sdk`) — the runtime (`run()`), the handler API
  (`Job`, `JobContext`), the services a handler asks its context for, the
  types of the data a lambda exchanges, and the test helpers. Its version pins
  the contract with Oneprovider: the shape of the request and the response,
  the heartbeat protocol, the format of the streams.
- **Handler** — your code: a function registered as the package's one
  `onedata.lambda` entry point, as in the
  [demo lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/demo/src/demo/handler.py).
  It's the only layer you write.

## What you write

Two things are yours: the handler and the lambda's schema. You configure the
schema in the lambda editor of the Onedata GUI.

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
call that covers every job.
[Writing a handler](guides/writing-a-handler.md#choose-a-shape-per-job-or-batch)
compares the two.

`JobArgs`, `TaskConfig`, and `JobResult` are your own `TypedDict`s. A `Job`
carries one job's `args` and its `trace_id`. The `JobContext` is shared by the
whole batch. It carries the `config` of the task, what identifies the workflow
execution and where it runs (the user, the space, the execution, Oneprovider,
and Onezone), an access token, and the services below. Each field is described
on the class, in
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
Kept as a file, the schema is JSON. The table names the schema's parts as the
JSON does. Each part has its counterpart in the handler:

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
> `TypedDict` is a hint for the type checker.

What a mismatch does, once a job meets it:

| The handler | Then |
|---|---|
| reads an argument that the schema doesn't declare | a `KeyError` in the handler |
| returns a dict that lacks a result the schema declares | the job fails |
| streams under a name that the schema doesn't declare as a `filePipe` result | the items never reach Oneprovider; see [Declare the streams in the schema](guides/streaming-logs-and-stats.md#declare-the-streams-in-the-schema) for when the write fails instead |

## How a job batch flows

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#run`</sub>

A request carries one shared context and a list of per-job arguments.
Oneprovider expects a list of results back, one per job.

The diagram follows one batch that succeeds. At the edge "a step fails",
the response carries an exception instead of results; see
[What the SDK guarantees](#what-the-sdk-guarantees).

```mermaid
---
config:
  layout: dagre
  look: classic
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
    %% "Bootstrap ---> Run" is one rank longer than it needs: at one rank, the edge
    %% into the frame shows little more than its arrowhead.
    %% The steps are declared in the subgraph and their edges below it, so that the
    %% heartbeat edge comes before "S4 --> S5" and runs down the left side.
    %% "S4 ~~~ Streamer" balances it on the right and keeps the main path in one
    %% column. The mount wait's edges come before "S1 --> S3", which puts the wait
    %% on the left; declared after it, the wait went right and "S1 --> S3" looped
    %% around the left side. "Run -.-> FaaS" leaves the frame for every step:
    %% mermaid 10.9 starts it at S1, the first step declared, and runs it down the
    %% frame's right side. A label longer than "a step fails" widened the diagram
    %% by 150 px, and S7 declared first widened it to 1500 px.
    %% wrappingWidth keeps a node's label on its lines in mermaid 11 and newer,
    %% which wrap a long label; 10.9 doesn't wrap.
    Request(["📥 POST from OpenFaaS's queue worker<br/>ctx + argsBatch"]) --> Bootstrap["index.py bootstrap"]
    Bootstrap ---> Run

    subgraph Run["the SDK's run(handler, raw)"]
        S1["1 · redirect stdout and stderr"]
        S2["⏳ 2 · wait for the Oneclient mount"]
        S3["📥 3 · parse the request"]
        S4["💓 4 · send the first heartbeat"]
        S5["5 · build the jobs and the context"]
        S6["🐳 6 · call the handler<br/>your code"]
        S7["📤 7 · drain the streams, assemble the response"]
    end

    S1 -.->|"if the lambda mounts Oneclient"| S2
    S2 -.-> S3
    S1 --> S3
    S3 --> S4
    S4 -.->|"💓 heartbeats, from here on"| Provider(["🏢 Oneprovider"])
    S4 --> S5 --> S6 --> S7
    S4 ~~~ Streamer
    S6 -.->|"items streamed via ctx,<br/>to files under /out"| Streamer["📡 Result Streamer sidecar"]
    S7 -->|"response, written to stdout by index.py"| FaaS["☁️ OpenFaaS<br/>queue worker"]
    Run -.->|"a step fails"| FaaS
    FaaS -->|"posts the response"| Provider
    Streamer -.->|"relays"| Provider

    classDef main fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef neutral fill:#ffffff,stroke:#59636e,stroke-width:1.5px,color:#000000,font-weight:600
    classDef port fill:#fff,stroke:#888,color:#333,stroke-dasharray:4 3
    classDef group fill:none,stroke:#848d97,stroke-width:1px
    class Bootstrap,S1,S3,S4,S5,S6,S7,FaaS main
    class S2,Streamer neutral
    class Request,Provider port
    class Run group
```

- **The mount wait (2) lasts only until the mount is ready.** It ends as soon
  as the mounted directory shows its content, and fails the batch after
  120 s. A lambda that doesn't mount Oneclient skips it.
- **Streams are drained (7) before the response leaves.** Items still queued are
  written first. One that can't be written fails the batch.

## What the SDK guarantees

For every handler:

- **Every exception becomes a well-formed response.** A malformed request, a
  handler that raises or calls `sys.exit()`, even a handler module that
  doesn't import (the base image's bootstrap catches that one): Oneprovider
  gets an exception to record. Only a process that is killed answers nothing:
  Oneprovider then gets an error status from OpenFaaS in place of a response,
  and fails the whole batch.
- **An expected failure reads cleanly.** A `JobException` is reported as its
  message. Any other exception counts as a bug and is reported with its
  traceback.
- **A `print` can't corrupt the response.** Whatever the lambda's process
  writes to stdout and stderr goes to a file inside the container,
  `/tmp/lambda.out`. The workflow doesn't show that file: to report something,
  a handler uses `ctx.logger`.
- **The batch stays alive while the handler streams or logs.** The SDK sends
  the first heartbeat. It asks for further ones as items are written to a
  stream and as the handler logs, whatever the log level. After a heartbeat is
  delivered, the SDK sends no other for up to a tenth of the timeout.

What `@per_job` adds:

- **A failed job doesn't take the other jobs' results with it.** A job that
  raises becomes an exception entry for that job alone. The results of the
  other jobs reach their stores.
- **Each completed job keeps the batch alive.** The SDK asks for a heartbeat
  after every job.
- **Results keep the order of the jobs**, also when `max_workers` runs the
  jobs in parallel.

> [!NOTE]
> **Oneprovider still fails a batch as a whole when one of its jobs fails.** All
> its items go to the lane run's exception store, none to the next parallel box.
> A retry of the lane run processes them again; see
> [Failures](guides/writing-a-handler.md#failures).

> [!WARNING]
> **A batch that goes silent fails.** From the first heartbeat on, Oneprovider
> fails a batch whose last heartbeat is older than `ctx.timeout_seconds`, at
> its next periodic check of timeouts. A handler that can work for nine
> tenths of that time without the SDK asking for a heartbeat calls
> `ctx.heartbeat()` itself; see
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
