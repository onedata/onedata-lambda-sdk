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
  onedata-lambda-sdk: 3567b72
  lambda-base: 12d0556
  op-worker: fec9793f15
---

# Runtime and lifecycle

`run(handler, raw)` is the SDK's entry point: the bootstrap of the base image
calls it once for every request, in a process of its own. It owns everything
between the raw request and the handler: the capture of output, the wait for the
mount, parsing, heartbeats, dispatch, and the response. This logic is in the
SDK, not in the base image. So it changes with the SDK's version. For the same
reason, a test can run it in-process; see
[Testing a lambda](../guides/testing-a-lambda.md).

The diagram follows one request through `run()`, in the seven steps of the
[overview's diagram](../_overview.md#how-a-job-batch-flows). The sections
below name the steps by number. The flusher exists from step 5 on. So a
failure from then on passes through the drain. Streams to drain exist only
once the handler opens them, in step 6. A failure's edge names one way its
step fails. [Errors become envelopes](#errors-become-envelopes) gives every
failure and its response.

```mermaid
---
config:
  layout: dagre
  look: classic
  flowchart:
    rankSpacing: 30
    nodeSpacing: 30
    wrappingWidth: 400
---
flowchart TD
    %% Layout: the failures before the flusher exists (2 to 4) leave to the right,
    %% the later ones to the left, through the drain. The order of the edges decides
    %% the sides, so keep it. The mount wait's edges come after "S1 --> S3", which
    %% puts the wait on the right; declared before it, the wait went into the column
    %% and "S1 --> S3" looped around the right, across "never mounted". Each "~~~"
    %% edge gives a step a neighbour on its empty side, which keeps steps 3 to 7 in
    %% one column. "S7 -...->" puts the exception two ranks below the success, so
    %% that no failure edge crosses "S7 --> Ok". wrappingWidth keeps a node's label
    %% on its lines in mermaid 11 and newer, which wrap it at 200 px, 12 at about
    %% 120 px; 10.9 doesn't wrap.
    S1["1 · redirect stdout and stderr<br/>undone on every path"]
    S2["⏳ 2 · wait for the Oneclient mount"]
    S3["📥 3 · parse the request"]
    S4["💓 4 · send the first heartbeat"]
    S5["5 · build the jobs and the context"]
    S6["🐳 6 · call the handler<br/>the lambda's code"]
    S7["📤 7 · drain the streams, assemble the response"]
    Drain["drain the streams<br/>a failed drain is only logged"]
    Ok(["✅ response with resultsBatch"])
    Exc(["❌ response with a top-level exception"])

    S3 ~~~ Drain
    S4 ~~~ Drain
    S5 -.->|"a job without its trace ID"| Drain
    S6 -.->|"the handler raises"| Drain
    Drain -.-> Exc
    S7 -...->|"an item couldn't be written,<br/>or a result isn't JSON"| Exc
    S1 --> S3 --> S4 --> S5 --> S6 --> S7 --> Ok
    S7 ~~~ Exc
    S5 ~~~ S7
    S6 ~~~ Exc
    S1 -.->|"if the lambda mounts Oneclient"| S2
    S2 -.-> S3
    S4 -.->|"not delivered"| Exc
    S3 -.->|"not JSON"| Exc
    S2 -.->|"never mounted"| Exc

    classDef main fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef neutral fill:#ffffff,stroke:#59636e,stroke-width:1.5px,color:#000000,font-weight:600
    classDef success fill:#d4f8da,stroke:#05602b,stroke-width:1.5px,color:#000000,font-weight:600
    classDef error fill:#ffaba4,stroke:#83312e,stroke-width:1.5px,color:#000000,font-weight:600
    class S1,S3,S4,S5,S6,S7 main
    class S2,Drain neutral
    class Ok success
    class Exc error
```

## From the watchdog to `run()`

<sub>source: `lambda-base/index.py#main`,
`lambda-base/index.py#_take_over_output`</sub>

The image runs the classic OpenFaaS watchdog. For each request, the watchdog
starts `python3 index.py` and passes the request on stdin. It returns what the
process writes to stdout, with stderr combined into it, as the response. The
bootstrap reads stdin, loads the handler through the package's one
`onedata.lambda` entry point, imports the SDK, and calls `run(handler, raw)`.

Before it loads anything of the lambda, the bootstrap takes the process's output
over. It keeps a copy of the descriptor of stdout for the response. It sends
descriptors 1 and 2 to `/tmp/lambda.out` until the process ends. The response is
then the one thing written to the real stdout. The file gets the rest, also
what's printed outside `run()`: a warning at the import of the handler's module,
the output of a thread that the handler left running, a message Python writes on
its way out. The bootstrap sets stdout to line buffering, so that a `print`
lands in the file among the runtime's log lines, in the order things happened.
In [dev mode](#dev-mode-and-debug-mode) the bootstrap leaves the output on the console.

The bootstrap answers for what fails outside `run()`, and logs none of it:
the response is all that shows.

| Failure | Response |
|---|---|
| before `run()`: an output file that can't be opened, a missing entry point, a second one | a one-line exception |
| before `run()`: anything else, such as a handler module that doesn't import | a traceback |
| after `run()` of an SDK older than 1.1: a response that JSON can't hold, `NaN` and the infinities included (`allow_nan=False`) | a traceback |

## The wire envelope (steps 3 and 5)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/_wire.py#AtmJobBatchRequest`,
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_build_job`,
`op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_callback_handler.erl#init/2`,
`op-worker/src/modules/automation/task/job/atm_run_job_batch_ctx.erl#get_access_token/1`</sub>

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

Two fields of `ctx` are credentials. So the runtime keeps them out of its log.
`accessToken` acts as the user. Whoever holds `heartbeatUrl` can post the
batch's heartbeats and results: its path holds the batch's ID. Oneprovider asks
for nothing else.

Nothing validates the request up front: a key that is missing surfaces where
it's first read, as the top-level exception. `logLevel` and `config` never
fail this way. They default to `info` and to `None`.

Each object of arguments loses its `__meta`. Its `traceId` becomes
`Job.trace_id`; the rest becomes `Job.args`. A job without `__meta.traceId`
fails the batch, so that a change of the contract shows instead of being covered
up.

`run()` passes the handler's list through as `resultsBatch`. Oneprovider
checks that it has one entry per job, each a result object, `null`, or an
exception.

## Output redirection (step 1)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_redirected_streams`</sub>

`run()` redirects the output too. Under the image's bootstrap, the redirect
changes nothing: that bootstrap puts both descriptors on `/tmp/lambda.out`
before `run()` starts. A lambda built on an earlier build of `v3` has a
bootstrap that doesn't redirect. There the redirect keeps a `print` from the
handler, or from a library it calls, out of the response.

`run()` sends file descriptors 1 and 2 to `/tmp/lambda.out` for the time of
the call. It does so at the level of the descriptors (`os.dup2`), not
of `sys.stdout` alone, so that C extensions and subprocesses are covered too.

The runtime's own log lines go to stderr, and so to the same file. Each line
opens with its severity, the time, and an ID drawn afresh for the request, not
the batch's ID:

```text
[ERROR 12/12/2026, 07:42:17:258596 f1229f74-c6bd-4ff5-8930-9923c3969d7d] Request processing failed: Unsupported algorithm 'nope'
```

The context manager puts the descriptors back in a `finally` and closes the
copies it made. In [dev mode](#dev-mode-and-debug-mode) it does nothing.

## The Oneclient mount wait (step 2)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_await_oneclient_mount`</sub>

Oneprovider sets two variables from the lambda's schema: `ONECLIENT_MOUNTED` and
`ONECLIENT_MOUNT_POINT`. The `oneclient` helpers read the second too. With the
first at `true`, `run()` polls the directory that the second names, every
0.5 s, until it lists an entry. A directory that isn't there yet, or one that
fails to list, counts as not mounted yet. A lambda without a mount skips the
wait. So does dev mode.

After 120 s without an entry, the request ends in the top-level exception
"Failed to mount Oneclient". The log holds `Did not manage to mount Oneclient`.
When the last poll couldn't list the mount point, the line ends with its error.
Without the mount point's variable, the request ends the same way at once, after
the line `Oneclient declared mounted but no mount point given`.

The wait comes before the first heartbeat on purpose. The first heartbeat says
that the lambda has started processing. Until Oneclient is mounted, the lambda
hasn't.

## Heartbeats (step 4)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_make_heartbeat_sender`</sub>

A heartbeat tells Oneprovider that the batch is alive. From the first one on,
Oneprovider marks a batch as failed when its last heartbeat is older than
`timeoutSeconds`. It notices at its next periodic check, not when the time
runs out.

After the first heartbeat, these ask the sender for one:

- `ctx.heartbeat()`, in the handler
- `@per_job`, after each job
- an unbuffered write
- the flusher, after a flush that wrote something
- a logger call with entries

A logger asks even when the log level drops its entries. Without that
heartbeat, the level would decide whether a long job keeps its batch alive.

- **The first heartbeat is mandatory.** It tells Oneprovider that the batch
  started. The runtime sends it before the handler runs, in up to 10 attempts
  that are 5 s apart. If none gets through, the request ends in the top-level
  exception "Failed to deliver first heartbeat".
- **Later heartbeats are throttled.** Within a tenth of `timeoutSeconds` from
  the start of the call that delivered the last heartbeat, a call of the
  sender sends nothing.
- **A POST blocks the calling thread.** It gives up after 10 s spent
  connecting to each of Oneprovider's addresses, or after 10 s without data.
- **A failed POST starts a pause of 5 s.** For 5 s after the POST returns, a
  call sends nothing. The first call after the pause tries again, since a
  heartbeat that wasn't delivered is the one worth repeating. Without the
  pause, each logger call, unbuffered write, and flush would wait for a POST
  of its own while Oneprovider is out of reach.
- **A failed POST logs a warning.** The line is `Failed to send heartbeat:` and
  the cause, or `Failed to send heartbeat due to:` with the response's code and
  content when Oneprovider answers with an error. The cause hides the heartbeat
  URL (a [credential](#the-wire-envelope-steps-3-and-5)) and the path in it
  behind `<heartbeat URL>`.
- **The POST verifies Oneprovider's certificate** unless
  `VERIFY_SSL_CERTIFICATES` is `false`. Oneprovider sets the variable with the
  others, to `false` when its administrator turned the verification off.

The pause after a failed POST has two costs:

- **A call in the pause sends nothing, even when Oneprovider answers again.**
  A handler that asks in the pause can lose its batch if it then works nine
  tenths of the timeout without asking again.
- **A silent Oneprovider still holds a thread that keeps asking.** Each POST
  waits out its 10 s before the pause starts. So the thread waits 10 s of
  every 15.

The flusher's thread and the workers of a parallel `@per_job` handler call the
sender concurrently. So a lock guards the times of the last delivered heartbeat
and of the last failed POST. The POST runs outside the lock, so that one
caller's POST doesn't hold up the others. A caller that finds no fresh
heartbeat while another caller's POST is under way sends one too. The extra
heartbeat is harmless.

A POST that fails within the throttle of another caller's heartbeat starts no
pause. But the throttle counts from the start of the call that delivered. So a
failed POST that returns right after a delivery slower than the throttle
starts the pause. The next heartbeat then waits up to 5 s, while the delivered
one keeps the batch alive. With a `timeoutSeconds` of 20, and so a throttle of
2 s:

| Time | What happens |
|---|---|
| 0 s | caller A starts a POST |
| 1 s | caller B finds no fresh heartbeat and starts a POST |
| 3 s | A's heartbeat is delivered, after its throttle ended at 2 s |
| 3.1 s | B's POST fails and starts the pause |
| 3.1 s to 8.1 s | calls send nothing |
| 8.1 s | the next call posts |

`force` makes the sender skip the throttle and the pause. Only
`_deliver_first_heartbeat` passes `force`. It reads the returned flag, whether
the POST delivered the heartbeat, to know whether to try again. What the
handler and the stream services get is narrowed to a call without arguments
and without a result, so that `force` and the flag never reach the
handler-facing API.

## The handler call (step 6)

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/perjob.py#per_job`</sub>

`run()` knows one shape of handler: a function of the jobs and the context that
returns a list. `@per_job` makes that shape out of a function of one job. The
function it returns runs the `precondition` once, then the jobs, one after
another or on a thread pool of `max_workers` threads. It puts each result at its
job's position, whichever job finishes first, and asks for a heartbeat after
each job. `_run_one` turns what a job raises into an exception at that position.
So the response of a `@per_job` handler keeps the other jobs' results when one
job raises. The response of a batch handler that raises keeps none. Oneprovider
fails the batch either way; see
[What the SDK guarantees](../_overview.md#what-the-sdk-guarantees).

## The stream flusher (steps 5 to 7)

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#StreamFlusher`</sub>

The buffered streams of a run share one `StreamFlusher`; see
[Streaming logs and stats](../guides/streaming-logs-and-stats.md) for what the handler sees of it. The diagram follows
the flusher through one run: what `run()` does with it around the handler, and
what its thread does in between. Beside the flusher, the unbuffered streamers
and the loggers append to files of their own under `/out`, from the caller's
thread.

```mermaid
---
config:
  layout: dagre
  look: classic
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
    %% which wrap it at 200 px, 12 at about 120 px; 10.9 doesn't wrap.
    Create["run() creates the StreamFlusher<br/>no thread yet"]
    Handler["🐳 the handler runs<br/>the lambda's code"]
    subgraph Thread["the flusher's thread"]
        Wait["⏱️ wait 1 s<br/>FLUSH_INTERVAL_SEC"]
        Take["📬 take what is queued"]
        Append["append it, stream by stream"]
        Keep["keep the first failure<br/>for stop() to raise"]
        Beat["💓 ask for a heartbeat<br/>if a stream was written"]
    end
    Direct["📡 unbuffered streamers, loggers<br/>in the caller's thread"]
    Out[("📄 /out/#lt;name#gt;")]
    Stop["⏹️ run() calls stop()<br/>ends the loop, joins the thread"]
    Last["one last flush<br/>of what is still queued"]
    Done(["✅ stop() returns"])
    Raise(["❌ stop() raises the failure<br/>only logged when the handler raised"])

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
    classDef data fill:#ddc7ff,stroke:#5d3888,stroke-width:1.5px,color:#000000,font-weight:600
    classDef neutral fill:#ffffff,stroke:#59636e,stroke-width:1.5px,color:#000000,font-weight:600
    classDef success fill:#d4f8da,stroke:#05602b,stroke-width:1.5px,color:#000000,font-weight:600
    classDef error fill:#ffaba4,stroke:#83312e,stroke-width:1.5px,color:#000000,font-weight:600
    classDef group fill:none,stroke:#848d97,stroke-width:1px
    class Create,Handler,Stop,Last,Wait,Take,Append,Beat main
    class Out data
    class Keep,Direct neutral
    class Done success
    class Raise error
    class Thread group
```

- **The thread starts on the first buffered item.** A handler that streams
  nothing has no thread. The flusher's `stop()` then only finds an empty queue.
- **The streams are drained also when the handler raises.** A failed drain then
  goes to the log. The response keeps the handler's failure; see
  [Errors become envelopes](#errors-become-envelopes).
- **A failed write doesn't end the thread.** The stream loses the items of that
  flush, the good ones with the bad one. The flusher keeps the first failure,
  writes the other streams, and goes on flushing. `stop()` raises the failure
  after the last flush. So a run that lost items ends in a top-level exception,
  even when its handler returned.

## Opening and writing a stream

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#_append_to_stream`,
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_build_jobs_and_context`</sub>

- **A line is serialized before its file is opened.** An item that JSON can't
  hold fails the write with the file untouched. So no half line is left for the
  next item to land on. `NaN` and the infinities are such items
  (`allow_nan=False`): `json.dumps` would write them as lines that aren't JSON.
- **One instance per name.** The context's factories hold one instance per
  stream name, a streamer or a logger, behind one lock, because parallel jobs
  open names at once. A name that is open as the one and asked for as the
  other raises `ValueError`: two instances would write one file, each under a
  lock of its own. So does a name opened in one mode and asked for in the
  other: handing the open streamer back would give a caller who asked for
  direct writes a buffered stream.

## Errors become envelopes

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#run`</sub>

Whatever fails once the redirect is in place leaves `run()` as a response.
The last log line of the request names the row:

| Failure | Response | Logged as |
|---|---|---|
| a job raises under `@per_job` | `resultsBatch`, with an exception at that job's position | nothing of its own: the request ends with `Ended request processing` |
| the handler, or a `precondition`, raises `JobException` | a top-level exception with the message | `Request processing failed:` and the message |
| a buffered stream finds no directory `/out` | a top-level exception with the message | `Request processing failed:` and the message |
| the mount never appears | a top-level exception with a fixed message | `Request processing failed to mount Oneclient` |
| the first heartbeat isn't delivered | a top-level exception with a fixed message | `Request processing failed to deliver first heartbeat` |
| a request that doesn't parse | a top-level exception with the traceback | `Request processing failed with unexpected exception:` and the exception |
| any other exception from the handler | a top-level exception with the traceback | `Request processing failed with unexpected exception:` and the exception |
| a result that JSON can't hold, `NaN` and the infinities included | a top-level exception with the traceback | `Request processing failed with unexpected exception:` and the exception |
| an item that a buffered stream couldn't write for another reason, such as a value that JSON can't hold | a top-level exception with the traceback | `Request processing failed with unexpected exception:` and the exception |
| anything else, such as a job without `__meta.traceId` or a key missing from the request | a top-level exception with the traceback | `Request processing failed with unexpected exception:` and the exception |

- **An unbuffered stream that can't write raises in the handler.** Its failure
  takes the row of whatever the handler does with the exception.
- **The handler's failure wins over a stream's.** When the handler raises
  and a buffered stream fails to write as well, the response takes the
  handler's row. The log adds the stream's failure, as
  `Writing the buffered streams failed too:` and the error.
- **`JobException` gives a message, anything else a traceback.** The split is
  made in two places, per job in `_run_one` of `perjob.py` and per batch in
  `run()`. They change together.
- **Both catch `BaseException`**, so that `sys.exit()` in a handler ends like
  any other exception: under `@per_job` it fails only its job. Without the
  catch, the bootstrap's own catch of `BaseException` around `run()` would
  still answer, but for the whole batch. `KeyboardInterrupt` passes: in a
  local run it stops the run.

## Dev mode and debug mode

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_is_dev_mode`,
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_loggable_request`</sub>

`ONEDATA_LAMBDA_DEV=1` runs `run()` outside a deployment. The runtime then logs
a heartbeat instead of sending it and skips the wait for the mount. Both need a
deployment. It also leaves the output where it is. `testing.run_local` sets the
variable. So a test drives the code that the image runs. The image's bootstrap
reads the same variable, and with it leaves the output on the console.

`DEBUG_MODE=true` makes the runtime log the request, as the line `Input:`. Once
the handler has returned, the streams are drained, and the response encodes as
JSON, the runtime logs the response too, as `Output:`. Oneprovider sets the
variable from its `openfaas_function_debug_mode` option.

The logged request holds `argsBatch` and the fields of `ctx` that
`_LOGGED_CTX_FIELDS` lists. `accessToken` and `heartbeatUrl` stay out, as
[credentials](#the-wire-envelope-steps-3-and-5). A field that Oneprovider
adds to `ctx` later stays out too, until someone lists it. A request that
isn't an object with an object `ctx` is logged as `<malformed request>`.
