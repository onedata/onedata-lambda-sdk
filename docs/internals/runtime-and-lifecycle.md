---
audience: maintainer
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - onedata-lambda-sdk/onedata_lambda_sdk/streaming.py
  - onedata-lambda-sdk/onedata_lambda_sdk/_wire.py
  - onedata-lambda-sdk/onedata_lambda_sdk/perjob.py
  - lambda-base/index.py
  - lambda-base/slim/Dockerfile
  - op-worker/src/workflow_engine/execution_state/workflow_jobs.erl
source_commits:
  onedata-lambda-sdk: 49b1b0a
  lambda-base: 7b36529
  op-worker: fec9793f15
---

# Runtime and lifecycle

`run(handler, raw)` is the SDK's entry point: the bootstrap of the base image
calls it once for every request, in a process of its own. It owns everything
between the raw request and the handler: the capture of output, the wait for
the mount, parsing, heartbeats, dispatch, and the response. Because this logic
is in the SDK and not in the base image, it changes with the SDK's version,
and a test can run it in-process; see
[Testing a lambda](../guides/testing-a-lambda.md).

The diagram follows one request through `run()`, in the seven steps of the
[overview's diagram](../_overview.md#how-a-job-batch-flows); the sections
below name the steps by number. A failure in steps 2 to 4 leads straight to
the exception, and one in step 5 or 6 drains the streams first: the flusher
exists from step 5 on.

```mermaid
---
config:
  flowchart:
    rankSpacing: 30
    nodeSpacing: 30
    wrappingWidth: 400
---
flowchart TD
    %% Layout: the failures before the flusher exists (2 to 4) leave to the right,
    %% the later ones to the left, through the drain. The order of the edges decides
    %% the sides, so keep it. Each "~~~" edge gives a step a neighbour on its empty
    %% side, which keeps the seven steps in one column. "S7 -...->" puts the
    %% exception two ranks below the success, so that no failure edge crosses
    %% "S7 --> Ok". wrappingWidth keeps a node's label on its lines in mermaid 11
    %% and newer, which wrap at 200 px; 10.9 doesn't wrap.
    S1["1 · redirect stdout and stderr<br/>undone on every path"]
    S2["2 · wait for the Oneclient mount<br/>if the lambda mounts Oneclient"]
    S3["📥 3 · parse the request"]
    S4["💓 4 · send the first heartbeat"]
    S5["5 · build the jobs and the context"]
    S6["6 · call the handler<br/>the lambda's code"]
    S7["📤 7 · assemble the response, drain the streams"]
    Drain["drain the streams<br/>flusher.stop(), in a finally"]
    Ok(["✅ response with resultsBatch"])
    Exc(["❌ response with a top-level exception"])

    S2 ~~~ Drain
    S3 ~~~ Drain
    S4 ~~~ Drain
    S5 -.->|"a job without its trace ID"| Drain
    S6 -.->|"the handler raises"| Drain
    Drain -.-> Exc
    S7 -...->|"an item couldn't be written"| Exc
    S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7 --> Ok
    S7 ~~~ Exc
    S5 ~~~ S7
    S6 ~~~ Exc
    S4 -.->|"not delivered"| Exc
    S3 -.->|"not JSON"| Exc
    S2 -.->|"never mounted"| Exc

    classDef main fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef user fill:#fedfb9,stroke:#805307,stroke-width:1.5px,color:#000000,font-weight:600
    classDef neutral fill:#ffffff,stroke:#59636e,stroke-width:1.5px,color:#000000,font-weight:600
    classDef success fill:#d4f8da,stroke:#05602b,stroke-width:1.5px,color:#000000,font-weight:600
    classDef error fill:#ffaba4,stroke:#83312e,stroke-width:1.5px,color:#000000,font-weight:600
    class S1,S2,S3,S4,S5,S7 main
    class S6 user
    class Drain neutral
    class Ok success
    class Exc error
```

## From the watchdog to `run()`

<sub>source: `lambda-base/index.py#main`</sub>

The image runs the classic OpenFaaS watchdog, which starts `python3 index.py`
for each request, passes the request on stdin, and returns what the process
writes to stdout, with stderr combined into it, as the response. The bootstrap
reads stdin, loads the handler through the package's one `onedata.lambda` entry
point, imports the SDK, and calls `run(handler, raw)`.

Before it loads anything of the lambda, the bootstrap takes the process's
output over (`lambda-base/index.py#_take_over_output`): it keeps a copy of the
descriptor of stdout for the response, and sends descriptors 1 and 2 to
`/tmp/lambda.out` until the process ends. The response is then the one thing
written to the real stdout. The file gets the rest, also what's printed
outside `run()`: a warning at the import of the handler's module, the output
of a thread that the handler left running, a message Python writes on its way
out. The bootstrap sets stdout to line buffering, so that a `print` lands in
the file among the runtime's log lines, in the order things happened. In
[dev mode](#dev-mode-and-debug-mode) the bootstrap leaves the output on the
console.

The bootstrap answers for what fails outside `run()`. Before `run()`: an output
file that can't be opened, or a missing or a second entry point, with a
one-line exception, and anything else, such as a handler module that doesn't
import, with a traceback. After `run()`: a response
that JSON can't hold, with a traceback too. `NaN` and the infinities count as
such: the bootstrap serializes with `allow_nan=False`.

## The wire envelope (steps 3 and 5)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/_wire.py#AtmJobBatchRequest`</sub>

A request, with the context shared by the batch and one object of arguments
per job:

```json
{
  "ctx": {
    "userId": "…",
    "spaceId": "…",
    "atmWorkflowExecutionId": "…",
    "oneproviderId": "…",
    "oneproviderDomain": "…",
    "onezoneDomain": "…",
    "accessToken": "…",
    "heartbeatUrl": "…",
    "timeoutSeconds": 1800,
    "logLevel": "info",
    "config": {"algorithm": "md5"}
  },
  "argsBatch": [
    {"file": {"fileId": "…"}, "__meta": {"traceId": "…"}}
  ]
}
```

The two responses, of a batch that was processed and of one that failed as a
whole:

```json
{"resultsBatch": [{"result": {"checksum": "…"}}]}
```

```json
{"exception": "…"}
```

Nothing validates the request up front: a key that is missing surfaces where
it's first read, as the top-level exception. Two keys never do, `logLevel` and
`config`, which default to `info` and to nothing. `_build_job` takes `__meta`
off each object of arguments: the `traceId` becomes `Job.trace_id` and the
rest `Job.args`. A job without `__meta.traceId` fails the batch, so that a
change of the contract shows instead of being covered up.

`run()` passes the handler's list through as `resultsBatch`. Oneprovider
checks that it has one entry per job, each a result object, `null`, or an
exception.

## Output redirection (step 1)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_redirected_streams`</sub>

A `print` from the handler, or from a library it calls, would land in the
response. `run()` sends file descriptors 1 and 2 to `/tmp/lambda.out` for the
time of the call. It does so at the level of the descriptors (`os.dup2`), so
that C extensions and subprocesses are covered too, and not `sys.stdout`
alone. The runtime's own log lines go to stderr, and so to the same file.

The context manager puts the descriptors back in a `finally` and closes the
copies it made. In [dev mode](#dev-mode-and-debug-mode) it does nothing.

Under the image's bootstrap both descriptors are on that file before `run()`
starts, so there the redirect changes nothing. It's what keeps the output out
of the response under a caller that hasn't redirected.

## The Oneclient mount wait (step 2)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_await_oneclient_mount`</sub>

Oneprovider sets two variables from the lambda's schema: `ONECLIENT_MOUNTED` and
`ONECLIENT_MOUNT_POINT`, which the `oneclient` helpers read too. With the first
at `true`, `run()` polls the directory that the second names, every 0.5 s, until
it lists an entry. A directory that isn't there yet, or one that fails to list,
counts as not mounted yet. After 120 s without an entry, the request ends in the
top-level exception "Failed to mount Oneclient"; without the mount point's
variable, it ends the same way at once. A lambda without a mount skips the wait,
and so does dev mode.

The wait comes before the first heartbeat on purpose: until Oneclient is
mounted the lambda hasn't started processing, and the first heartbeat says
that it has.

## Heartbeats (step 4)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_make_heartbeat_sender`</sub>

A heartbeat tells Oneprovider that the batch is alive. From the first one on,
Oneprovider marks a batch as failed when its last heartbeat is older than
`timeoutSeconds`; it notices at its next periodic check, not when the time
runs out.

- **The first heartbeat is mandatory.** `_deliver_first_heartbeat` sends it
  before the handler runs, in up to 10 attempts that are 5 s apart: it tells
  Oneprovider that the batch started. If none gets through, the request ends
  in the top-level exception "Failed to deliver first heartbeat".
- **Later heartbeats are throttled.** Within a tenth of `timeoutSeconds` after
  a delivered heartbeat, a call sends nothing and counts as delivered.
- **A failed POST starts no such window.** Every later call tries again until
  one gets through, since a heartbeat that didn't arrive is the one worth
  repeating. With Oneprovider out of reach, each call then waits up to 10 s for
  its request.
- **The POST verifies Oneprovider's certificate** unless
  `VERIFY_SSL_CERTIFICATES` is `false`. Oneprovider sets the variable with the
  others, to `false` when its administrator turned the verification off.

A lock guards the time of the last delivered heartbeat, because the workers of
a parallel `@per_job` handler call the sender at once. The POST runs outside
the lock: the worst that a race does is one extra heartbeat from each caller.

The sender takes `force`, which skips the throttle, and returns whether a fresh
heartbeat exists. Only `_deliver_first_heartbeat` passes `force` and reads the
returned flag, to know whether to try again. What the handler and the stream
services get is narrowed to a call without arguments and without a result, so
that `force` and the flag never reach the handler-facing API.

## The handler call (step 6)

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#per_job`</sub>

`run()` knows one shape of handler: a function of the jobs and the context
that returns a list. `@per_job` makes that shape out of a function of one job.
The function it returns runs the `precondition` once, then the jobs, one after
another or on a thread pool of `max_workers` threads. It puts each result at
its job's position, whichever job finishes first, and asks for a heartbeat
after each job. `_run_one` turns what a job raises into an exception at that
position, which is why the response of a `@per_job` handler keeps the other
jobs' results when one job raises, and that of a batch handler that raises
keeps none. Oneprovider fails the batch either way; see
[What the SDK guarantees](../_overview.md#what-the-sdk-guarantees).

## The stream flusher (steps 5 to 7)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#StreamFlusher`</sub>

The buffered streams of a run share one `StreamFlusher`; see
[Streaming logs and stats](../guides/streaming-logs-and-stats.md) for what the
handler sees of it. The diagram follows the flusher through one run: what
`run()` does with it around the handler, and what its thread does in between.

```mermaid
---
config:
  flowchart:
    rankSpacing: 30
    nodeSpacing: 30
    wrappingWidth: 400
    subGraphTitleMargin:
      top: 0
      bottom: 8
---
flowchart TD
    %% Layout: the edge to the thread ends at the frame's border, so that it
    %% doesn't cut through the title. It is one rank longer than it needs, to
    %% arrive from straight above: mermaid 10.9 ends a slanted edge short of a
    %% frame that has a subGraphTitleMargin. "Append ---> Out" puts the files one
    %% rank lower, which leaves the rank above them to the unbuffered writers.
    %% wrappingWidth keeps a node's label on its lines in mermaid 11 and newer,
    %% which wrap at 200 px; 10.9 doesn't wrap.
    Create["run() creates the StreamFlusher<br/>no thread yet"]
    Handler["the handler runs<br/>the lambda's code"]
    subgraph Thread["the flusher's thread"]
        Wait["⏱️ wait 1 s<br/>FLUSH_INTERVAL_SEC"]
        Take["📬 take what is queued"]
        Append["append it, stream by stream"]
        Keep["keep the first failure<br/>for stop() to raise"]
        Beat["💓 ask for a heartbeat<br/>if a stream was written"]
    end
    Direct["unbuffered streamers, loggers<br/>in the caller's thread"]
    Out[("📄 /out/&lt;name&gt;")]
    Stop["run() calls stop(), in a finally<br/>ends the loop, joins the thread"]
    Last["one last flush<br/>of what is still queued"]
    Done(["✅ stop() returns"])
    Raise(["❌ stop() raises the failure"])

    Create --> Handler
    Handler --->|"its first buffered item<br/>starts the thread"| Thread
    Handler -->|"returns or raises"| Stop
    Beat -->|"until stop()"| Wait
    Wait --> Take --> Append
    Append -.->|"a stream's write fails"| Keep
    Keep -.-> Beat
    Append --> Beat
    Append ---> Out
    Direct -.->|"append at once"| Out
    Stop --> Last
    Last --> Done
    Last -.->|"a failure was kept"| Raise

    classDef main fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef user fill:#fedfb9,stroke:#805307,stroke-width:1.5px,color:#000000,font-weight:600
    classDef data fill:#ddc7ff,stroke:#5d3888,stroke-width:1.5px,color:#000000,font-weight:600
    classDef neutral fill:#ffffff,stroke:#59636e,stroke-width:1.5px,color:#000000,font-weight:600
    classDef success fill:#d4f8da,stroke:#05602b,stroke-width:1.5px,color:#000000,font-weight:600
    classDef error fill:#ffaba4,stroke:#83312e,stroke-width:1.5px,color:#000000,font-weight:600
    classDef group fill:none,stroke:#848d97,stroke-width:1px
    class Create,Stop,Last,Wait,Take,Append,Beat main
    class Handler user
    class Out data
    class Keep,Direct neutral
    class Done success
    class Raise error
    class Thread group
```

- **The thread starts on the first buffered item**, so a handler that streams
  nothing pays for no thread. `stop()` on a flusher that never started only
  finds an empty queue.
- **`stop()` runs in a `finally`**, so what's queued is written also when the
  handler raises.
- **A failed write doesn't end the thread.** The stream loses the items of
  that flush, the good ones with the bad one. The flusher keeps the first
  failure, writes the other streams, and goes on flushing; `stop()` raises the
  failure after the last flush. A run that lost items then ends in a top-level
  exception and not in a success.
- **A line is serialized before its file is opened.** An item that JSON can't
  hold fails the write with the file untouched, so no half line is left for
  the next item to land on. `NaN` and the infinities are such items
  (`allow_nan=False`): `json.dumps` would write them as lines that aren't
  JSON.
- **One instance per name.** The context's factories hold one instance per
  stream name, a streamer or a logger, behind one lock, because parallel jobs
  open names at once. A name that is open as the one and asked for as the
  other raises `ValueError`: two instances would write one file, each under a
  lock of its own. So does a name opened in one mode and asked for in the
  other: handing the open streamer back would give a caller who asked for
  direct writes a buffered stream.

## Errors become envelopes

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#run`</sub>

Whatever fails once the redirect is in place leaves `run()` as a response:

| Failure | Response |
|---|---|
| a job raises under `@per_job` | `resultsBatch`, with an exception at that job's position |
| the handler, or a `precondition`, raises `JobException` | a top-level exception with the message |
| the mount never appears, or the first heartbeat isn't delivered | a top-level exception with a fixed message |
| anything else: a request that doesn't parse, any other exception from the handler, an item that a buffered stream couldn't write | a top-level exception with the traceback |

- **An unbuffered stream that can't write raises in the handler**, so it
  takes the row of whatever the handler does with the exception.
- **`JobException` gives a message, anything else a traceback.** The split is
  made in two places, per job in `_run_one` of `perjob.py` and per batch in
  `run()`. They change together.
- **Both catch `BaseException`**, so that `sys.exit()` in a handler ends like
  any other exception: under `@per_job` it fails only its job. Without the
  catch the image would still answer, since the bootstrap catches
  `BaseException` around `run()`, but for the whole batch. `KeyboardInterrupt`
  passes: in a local run it stops the run.

## Dev mode and debug mode

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_is_dev_mode`</sub>

`ONEDATA_LAMBDA_DEV=1` runs `run()` without what needs a deployment: a
heartbeat is logged and not sent, the output isn't redirected, and the wait
for the mount is skipped. `testing.run_local` sets it, which is how a test
drives the code that the image runs. The image's bootstrap reads the same
variable, and with it leaves the output on the console.

`DEBUG_MODE=true`, which Oneprovider sets from its
`openfaas_function_debug_mode` option, makes the runtime log the whole
request and, once the handler has returned and the streams are drained, the
response.

> [!WARNING]
> **Debug mode writes the request's access token to `/tmp/lambda.out`**, as
> part of the logged request.
