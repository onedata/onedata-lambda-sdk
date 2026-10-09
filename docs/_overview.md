---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/__init__.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/perjob.py
  - lambda-base/index.py
  - lambda-base/templates/Dockerfile
source_commits:
  onedata-lambda-sdk: cf25bcd
  lambda-base: 428785a
---

# Onedata Lambda SDK

`onedata-lambda-sdk` is the Python SDK for writing
**[Onedata Automation lambdas](https://onedata.org/docs/stable/user-guide/automation/#lambda)**
— the containerized operations that run as job executors inside
[automation workflows](https://onedata.org/docs/stable/user-guide/automation/#workflow).
You write one handler function per lambda; the SDK turns the
raw OpenFaaS request into typed jobs, runs your handler, streams its results,
sends the mandatory first heartbeat and keeps the batch alive while it streams,
and shapes the response the provider expects. Everything between the wire and
your function is the SDK's job. (A long handler that does *not* stream still
signals progress itself with `ctx.heartbeat()` — see
[Writing a handler](guides/writing-a-handler.md).)

## The three layers

A lambda image is built from three layers, split by how often each changes
and who owns it:

```mermaid
graph TB
    OP[🖥️ Oneprovider]

    subgraph Image["🐳 Lambda Docker Image"]
        Base["🐕 lambda-base<br/>watchdog + index.py bootstrap"]
        SDK["🧰 onedata-lambda-sdk SDK<br/>run() + ctx services"]
        Handler["✍️ Handler<br/>your handle() function"]
    end

    RS["📤 Result Streamer sidecar"]
    OC["📁 Oneclient sidecar"]

    OP -->|"HTTP job batch"| Base
    Base -->|"run(handler, raw)"| SDK
    SDK -->|"invokes"| Handler
    Handler -->|"uses"| SDK
    Handler -.->|"writes /out/ files"| RS
    Handler -.->|"reads/writes files"| OC

    classDef ours fill:#4ECDC4,stroke:#0B7285,color:#000
    classDef yours fill:#FFE4B5,stroke:#E8890C,color:#000
    classDef external fill:#A8DADC,stroke:#1864AB,color:#000
    class Base,SDK ours
    class Handler yours
    class OP,RS,OC external
    style Image fill:#EAFBF9,stroke:#0B7285,color:#000
```

- **Base image** (`lambda-base`) — the OS, Python, the OpenFaaS watchdog, and
  a thin, SDK-free bootstrap (`index.py`) that loads your handler and the SDK's
  runtime. It changes rarely and is shared by every lambda. You build on it with
  a one-line `FROM` and never edit its build logic.
- **SDK** (`onedata-lambda-sdk`, this repo) — the runtime contract
  (`run(handler, raw)`), the handler API (`Job`, `JobContext`), the
  context-vended services (heartbeat, logging, result streaming), the wire
  types, and the test helpers. **Required**: the base loads `run()` from the SDK
  and the build fails if you don't declare it.
- **Handler** — *your* code: a plain function registered as the single
  `onedata.lambda` entry point, as in the
  [demo lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/demo/src/demo/handler.py).
  The only layer you write.

> [!IMPORTANT]
> The boundary that matters is **handler vs. everything else**. The base image
> and the SDK are framework; your handler is the only code you own. Most of this
> doc set is about that one function and the services it is handed.

## Lambda generations: v2 and v3

Throughout these docs (and the repo) you will see **v2** and **v3**. They name
the **lambda generation** — the model a lambda is built against. A generation
pins two things together:

- **The handler shape** — v3 is `run` / `@per_job` / `Job` / `JobContext`
  (this doc set); v2 was a single `handle(request, heartbeat_callback)`.
- **The base image tag** — a v3 lambda builds on `onedata/lambda-base-slim:v3`.

**v3 is the current generation and the only one these docs cover.**
`onedata-lambda-sdk` is v3-only; v2 lambdas still run, but new lambdas are
written for v3. See [Compatibility](../README.md#compatibility) for the
Oneprovider line v3 targets.

> [!NOTE]
> The `v3` in a REST URL such as `/api/v3/oneprovider/data/...` is **unrelated** —
> that is the Oneprovider data-API version, not the lambda generation.

## Why the SDK owns the runtime

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#run`</sub>

In earlier lambda images the per-request orchestration — heartbeats, output
capture, mount-waiting — lived in the base image's entry point. In
[v3](#lambda-generations-v2-and-v3) it lives in the SDK's `run()`, and the base
image's `index.py` is a thin bootstrap that just calls it. Three consequences
worth knowing:

- **The runtime versions with the contract, not the image.** The wire shape,
  the heartbeat protocol, and the result-relay format are SDK concerns; pinning
  the SDK version pins all of them together. A base-image rebuild is no longer
  needed to evolve the contract.
- **Services are vended by the context, not imported.** Your handler receives a
  `JobContext` and asks it for what it needs — `ctx.logger(name)`,
  `ctx.result_streamer(name)`, `ctx.heartbeat()`. Because the runtime constructs
  these, they can hook into the shared streaming flusher and the heartbeat path,
  and they are swapped for in-memory fakes under test without touching your code.
- **Failures always become a well-formed response.** Even a broken handler
  import or a malformed request is caught and returned as a top-level
  `{"exception": ...}` envelope, so the provider never sees a naked crash.

## How a job batch flows

Oneprovider does not call your handler per job — it POSTs a whole **batch** of
jobs (one shared context plus a list of per-job arguments) and expects a batch
of results back. The lifecycle of one request:

```mermaid
flowchart TD
    OP[🖥️ Oneprovider] -->|"POST batch · ctx + argsBatch"| Base[🐕 index.py bootstrap]
    Base -->|"run(handler, raw)"| R1

    subgraph Runtime["🧰 SDK runtime · run()"]
        direction TB
        R1[1 · redirect stdout/stderr] --> R2[2 · await Oneclient mount]
        R2 --> R3[3 · parse request]
        R3 --> R4[4 · first heartbeat]
        R4 --> R5[5 · build Jobs + JobContext]
        R5 --> R6[6 · call handler — your code]
        R6 --> R7[7 · assemble resultsBatch]
    end

    R4 -.->|"heartbeats"| OP
    R6 -.->|"stream items"| Out[📤 /out streams · sidecar]
    R7 -->|"envelope"| Base
    Base -->|"stdout response"| OP

    classDef ours fill:#4ECDC4,stroke:#0B7285,color:#000
    classDef yours fill:#FFE4B5,stroke:#E8890C,color:#000
    classDef external fill:#A8DADC,stroke:#1864AB,color:#000
    class Base,R1,R2,R3,R4,R5,R7 ours
    class R6 yours
    class OP,Out external
    style Runtime fill:#EAFBF9,stroke:#0B7285,color:#000
```

1. The base bootstrap reads the request from stdin and calls
   `run(handler, raw)`.

   <sub>source: `lambda-base/index.py#main`</sub>

2. `run()` redirects the process's stdout/stderr to a file so a stray `print`
   cannot corrupt the response.
3. If the lambda uses a mounted Oneclient, it waits for the mount to become
   ready **before doing anything else** — even before parsing the request. This
   wait can take up to ~120 s, so it comes first; lambdas without a mount skip it.
4. It parses the request, then delivers the **mandatory first heartbeat** —
   telling Oneprovider the batch actually started — and vends a throttled
   `heartbeat()` for the rest of the run.
5. It builds the typed `Job` list and the shared `JobContext`, then calls your
   handler.

   <sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_build_jobs_and_context`</sub>

6. Your handler runs (this is the only step you write).
7. `run()` wraps the handler's return value in a `{"resultsBatch": [...]}`
   envelope, drains any buffered output streams, and returns it; the base writes
   it to stdout for the provider.

## What you write, and what you get

Your handler comes in two shapes, both covered in
[Writing a handler](guides/writing-a-handler.md):

```python
# Batch style — you get the whole batch and return a list the same length.
def handle(jobs: list[Job[Args]], ctx: JobContext[Config]) -> list[Result]:
    ...

# Per-job style — the SDK runs the loop; you handle one job at a time.
@per_job(max_workers=10)
def handle(job: Job[Args], ctx: JobContext[Config]) -> Result:
    ...
```

`Args`, `Config`, and `Result` are your own `TypedDict`s, declared next to the
handler — see
[Type your arguments, config, and results](guides/writing-a-handler.md#type-your-arguments-config-and-results).
`Job` carries that job's typed `args` and its `trace_id`; `JobContext` carries
the typed [task](https://onedata.org/docs/stable/user-guide/automation/#task)
`config`, the read-only identity fields (space, user, provider,
tokens), and the runtime **services**:

| Service | What it does | Guide |
|---------|--------------|-------|
| `ctx.heartbeat()` | Signal progress on a long job (throttled by the runtime) | [Writing a handler](guides/writing-a-handler.md) |
| `ctx.logger(name)` | Emit severity-filtered audit-log entries | [Streaming logs and stats](guides/streaming-logs-and-stats.md) |
| `ctx.result_streamer(name)` | Append results / time-series measurements to a stream | [Streaming logs and stats](guides/streaming-logs-and-stats.md) |

These are the things you would otherwise reimplement in every lambda — a
heartbeat loop, an output writer, a log formatter. Reach for the service instead
of hand-rolling it.

## What the framework guarantees

- **Per-job failure isolation** (with `@per_job`) — one job that raises becomes
  an `AtmException` entry for *that job only*; the rest of the batch still
  returns. See [Writing a handler](guides/writing-a-handler.md#failures).
- **Expected vs. unexpected errors** — raising `JobException` reports a clean
  message; any other exception is treated as a bug and reported with a full
  traceback.
- **Output integrity** — stdout/stderr are redirected during the run, so only
  the serialized response reaches the provider.
- **Liveness** — the first heartbeat is mandatory and automatic; the services
  heartbeat as they flush, so a streaming handler stays alive without extra code.
- **Result ordering** — results come back in input order even when jobs run in
  parallel.

What the SDK does **not** do: decide *how* you reach Onedata files (mounted vs.
REST — see [File access](guides/file-access.md)), or define the lambda schema.
You configure the schema in the
[GUI lambda editor](https://onedata.org/docs/stable/user-guide/automation/#lambda-configuration).
It defines the lambda's contract: argument, result, and configuration parameter
names, types, and constraints must agree with the handler's implementation.

## What's next

| Goal | Start with |
|------|------------|
| Write your first handler | [Writing a handler](guides/writing-a-handler.md) |
| Ship one lambda from a single repo | [Single-lambda repo](guides/single-lambda-repo.md) |
| Maintain several lambdas with shared code | [Shared code in a uv workspace](guides/shared-code-uv-workspace.md) |
| Build a lambda against a locally-changed SDK | [Using a vendored SDK wheel](guides/local-sdk-vendored-wheel.md) |
| Test a handler without Docker | [Testing a lambda](guides/testing-a-lambda.md) |
| Emit logs, statistics, or streamed results | [Streaming logs and stats](guides/streaming-logs-and-stats.md) |
| Read and write Onedata files | [File access](guides/file-access.md) |
| Understand the runtime internals | [Runtime and lifecycle](internals/runtime-and-lifecycle.md) |
