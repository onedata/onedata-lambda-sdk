---
audience: maintainer
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - onedata-lambda-sdk/onedata_lambda_sdk/streaming.py
  - onedata-lambda-sdk/onedata_lambda_sdk/_wire.py
  - onedata-lambda-sdk/onedata_lambda_sdk/perjob.py
source_commits:
  onedata-lambda-sdk: cf25bcd
---

# Runtime and lifecycle

`run(handler, raw)` is the SDK's single entry point — the function the base
image's `index.py` calls once per request. It owns everything between the raw
OpenFaaS request and the handler: parsing, output capture, heartbeats, the
mount-wait, dispatch, and envelope assembly. The key design move in
[v3](../_overview.md#lambda-generations-v2-and-v3) is that this logic lives in
the SDK rather than the base image, so it versions with the wire contract and
can be driven in-process by tests (see
[Testing a lambda](../guides/testing-a-lambda.md)).

```mermaid
flowchart TD
    Start([run handler, raw]) --> Redirect[1 · enter _redirected_streams]
    Redirect --> Mount[2 · await Oneclient mount]
    Mount --> Parse[3 · parse raw JSON]
    Parse --> HB[4 · throttled heartbeat sender]
    HB --> First[5 · mandatory first heartbeat]
    First --> Flusher[6 · start StreamFlusher]
    Flusher --> Build[7 · build Jobs + JobContext]
    Build --> Call["8 · call handler(jobs, ctx)"]
    Call --> Assemble[9 · assemble resultsBatch]
    Assemble --> Stop[10 · finally · flusher.stop drain — always runs]
    Stop --> Restore[11 · restore fds]
    Restore --> OK([✅ resultsBatch envelope])

    Parse -.->|malformed| Exc
    Mount -.->|_OneclientMountError| Exc
    First -.->|_FirstHeartbeatError| Exc
    Call -.->|"JobException / any Exception"| Exc
    Exc([❌ top-level exception envelope])

    classDef ours fill:#4ECDC4,stroke:#0B7285,color:#000
    classDef yours fill:#FFE4B5,stroke:#E8890C,color:#000
    classDef error fill:#E63946,stroke:#9D0208,color:#fff
    classDef success fill:#95D5B2,stroke:#2D6A4F,color:#000
    class Redirect,Mount,Parse,HB,First,Flusher,Build,Assemble,Stop,Restore ours
    class Call yours
    class Exc error
    class Start,OK success
```

The diagram above is in execution order. The sections below are grouped by
**concept** — envelope, redirection, heartbeats, the flusher, the mount-wait,
dev mode, errors — not by execution order, so the mount-wait (step 2 in the
diagram) is described well below the heartbeat: follow the diagram for sequence.
Each concern has a "why", because the behavior is the contract — getting it
subtly wrong (a dropped heartbeat, an uncaught exception) breaks a running
workflow, not just a test.

## The wire envelope

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/_wire.py#AtmJobBatchRequest`</sub>

The request is one JSON object: a `ctx` (shared across the batch — ids, tokens,
`heartbeatUrl`, `timeoutSeconds`, `logLevel`, and the user `config`) and an
`argsBatch` — a list of per-job args objects. Each args object carries a `__meta`
envelope holding the framework-assigned `traceId` alongside the lambda's own
argument keys.

`run()` treats the parsed JSON as a *shape assertion, not validation*:
`json.loads` returns `Any`, and a malformed request surfaces as the top-level
exception envelope rather than a type error. `_build_job` strips `__meta` off each
args object — the `traceId` becomes `Job.trace_id`, the rest becomes `Job.args` —
and a missing `__meta.traceId` is treated as a malformed request, so contract
drift fails loudly instead of being masked.

The response is the mirror shape: `{"resultsBatch": [...]}` whose length equals
`argsBatch`, each entry a result, `None`, or an `AtmException`. A failure that
cannot be attributed to one job is the alternative envelope, `{"exception": ...}`.

## Output redirection

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_redirected_streams`</sub>

OpenFaaS reads the function's stdout as the response, so a stray `print` — from
the handler or any library it calls — would corrupt it. `run()` redirects file
descriptors 1 and 2 to `LAMBDA_OUTPUT_LOG` (`/tmp/lambda.out`) for the duration
of the call, at the **fd level** (`os.dup2`) so writes from C extensions and
subprocesses are captured too, not just Python's `sys.stdout`.

The contextmanager restores the saved descriptors in a `finally`, and closes the
two `os.dup` copies it made — `run()` is called once per request in a
long-lived process, so leaking two fds per call would eventually hit the fd
limit. In [dev mode](#dev-mode) the redirect is skipped entirely so output stays
visible on the console.

## Heartbeats

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_make_heartbeat_sender`</sub>

A heartbeat tells Oneprovider the batch is still alive; without one within
`timeoutSeconds`, the job is reclaimed. Two pieces:

- **The mandatory first heartbeat** (`_deliver_first_heartbeat`) is sent before
  the handler runs, with up to `FIRST_HEARTBEAT_RETRIES` attempts — it confirms
  the batch actually started. If it never lands, `run()` returns a top-level
  exception rather than running the handler.
- **The throttled sender** sends at most one POST per `0.1 × timeoutSeconds`; a
  call inside that window is a no-op reported as success, since a fresh heartbeat
  already exists. `force=True` bypasses the throttle (used only for the first
  heartbeat).

`last_sent_at` is guarded by a lock so parallel `@per_job` workers don't tear it;
the POST itself runs outside the lock, so the worst a race causes is one extra
(harmless) heartbeat. The internal sender's signature (`*, force` → `bool`) is
narrowed to a plain `Callable[[], None]` before it reaches the handler-facing
services, so the throttle-bypass and the success flag never leak into the inward
contract.

## The streaming flusher lifecycle

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#StreamFlusher`</sub>

Buffered result streams (see [Streaming logs and stats](../guides/streaming-logs-and-stats.md))
share one `StreamFlusher` per run. It is a daemon thread, **lazily started on
first enqueue**, that drains its lock-guarded buffer every `FLUSH_INTERVAL_SEC`,
grouping items per stream name into one append to `/out/<name>`, and heartbeats
after each non-empty flush (so a streaming handler stays alive without calling
`heartbeat()` itself).

`run()` constructs the flusher and wraps the handler in `try/finally:
flusher.stop()`, so **buffered streams drain even when the handler raises**.
`stop()` sets the stop flag, joins the thread, and does a final drain; it is safe
to call when the flusher was never started (a handler that streamed nothing).
Loggers are wired as *unbuffered* — they bypass the flusher and write directly —
because log entries are low-frequency and worth keeping even on a mid-batch
crash.

```mermaid
flowchart TD
    Create["🧰 run() creates StreamFlusher<br/>(thread not started)"] --> FirstEnq{first buffered<br/>stream_item?}
    FirstEnq -->|"yes · lazy start"| Loop

    subgraph Thread["🔄 flusher daemon thread"]
        direction TB
        Loop[sleep FLUSH_INTERVAL_SEC] --> Drain[drain buffer, grouped per name]
        Drain --> Append["append newline-JSON → /out/&lt;name&gt;"]
        Append --> HBcheck{flushed anything?}
        HBcheck -->|yes| HB[💓 heartbeat]
        HB --> Loop
        HBcheck -->|no| Loop
    end

    Stop["run() finally · stop()<br/>set flag + join + final drain"]
    Loop -.->|"handler returns / raises"| Stop

    Unbuf["✍️ unbuffered streamer / logger"] -.->|"writes directly · bypasses thread"| Out["📄 /out/&lt;name&gt;"]
    Append --> Out

    classDef ours fill:#4ECDC4,stroke:#0B7285,color:#000
    classDef yours fill:#FFE4B5,stroke:#E8890C,color:#000
    classDef data fill:#E6E6FA,stroke:#5B4B8A,color:#000
    class Create,FirstEnq,Loop,Drain,Append,HBcheck,HB,Stop ours
    class Unbuf yours
    class Out data
```

## The Oneclient mount-wait

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_await_oneclient_mount`</sub>

When `ONECLIENT_MOUNTED=true`, `run()` waits before handing work to the handler:
it reads the mount point from `ONECLIENT_MOUNT_POINT` (the same variable the
`oneclient` helpers expose to handlers) and polls until the directory is
non-empty, up to `MOUNT_POINT_TIMEOUT_SEC` (120 s). A mount that never appears,
or a missing mount-point variable, raises `_OneclientMountError` → a top-level
exception. Lambdas that do not use a mount skip the wait entirely, as does dev
mode.

## Dev mode

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_is_dev_mode`</sub>

`ONEDATA_LAMBDA_DEV=1` switches three behaviors for running the real runtime off
a fixture: heartbeats are logged to stderr instead of POSTed, the stdout/stderr
redirect is skipped, and the mount-wait is skipped. This is what lets
`testing.run_local` (as used in the
[checksum runtime test](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/tests/test_runtime.py))
and a hand-written `run_local.py` drive `run()` in-process —
the same code path the image uses, minus the network and the mount.

## Errors become envelopes

`run()` never raises for an expected failure — every exit is a JSON envelope:

- A **malformed request** or a **whole-batch handler error** becomes a top-level
  `{"exception": ...}`. A `JobException` raised at batch level reports just its
  message; any other exception carries a full traceback.
- A **first-heartbeat failure** or a **mount failure** becomes a specific
  top-level exception with its own message.
- **Per-job failures never reach `run()`'s top level**: the `@per_job` adapter
  catches them in `_run_one` and places an `AtmException` at that job's index, so
  one bad job does not fail the batch.

> [!NOTE]
> This split — `JobException` → clean message, any other exception → traceback —
> is applied in two places: per job in `perjob._run_one`, and at batch level in
> `run()`. Keep them consistent when changing either.

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#_run_one`</sub>
