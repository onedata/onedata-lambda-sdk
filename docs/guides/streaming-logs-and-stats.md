---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/streaming.py
  - onedata-lambda-sdk/onedata_lambda_sdk/logging.py
  - onedata-lambda-sdk/onedata_lambda_sdk/stats.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - openfaas-lambda-result-streamer/internal/results/results.go
  - op-worker/src/modules/automation/task/handlers/atm_task_execution_stream_handler.erl
  - op-worker/src/modules/automation/store/container/audit_log/atm_audit_log_store_container.erl
  - op-worker/include/modules/automation/atm_execution.hrl
  - openfaas-lambda-result-streamer/internal/config/config.go
source_commits:
  onedata-lambda-sdk: 3567b72
  openfaas-lambda-result-streamer: 10ec18e
  op-worker: fec9793f15
---

# Streaming logs and stats

A handler sends more than its return value: log entries, statistics, and
results that are many or come one by one. All of them leave through
**streams**. A stream reaches Oneprovider while the handler still runs.

## When to use this

- An operator of the workflow should read what the lambda did, in an audit
  log.
- The lambda should feed live charts: files processed, bytes read.
- The lambda's results come one by one, or are many, and should reach their
  store while the handler still runs.

## Prerequisites

A handler, as in [Writing a handler](writing-a-handler.md), and the right to
edit the lambda's schema: every stream needs an entry there.

## How streaming works

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#ResultStreamer`</sub>

The schema relays each result of a lambda in one of two ways. As
`returnValue`, the result is in the handler's response, one value per job. As
`filePipe`, it goes through a stream, with no tie to a job.

The diagram follows an item that arrives, from the handler's call to
Oneprovider, in the buffered mode and in the unbuffered one. The Result
Streamer sidecar is a container next to the lambda in its pod. What stops an
item on the way is in
[Declare the streams in the schema](#declare-the-streams-in-the-schema),
[Buffered or unbuffered](#buffered-or-unbuffered), and
[Emit log entries](#emit-log-entries).

```mermaid
---
config:
  layout: dagre
  look: classic
  flowchart:
    wrappingWidth: 400
---
flowchart TD
    %% Layout: the heartbeat edge starts at the SDK's border, one edge for both
    %% ways of writing. The edge labels break by hand into lines under 200 px:
    %% mermaid 11 and newer wrap an edge label there, and wrappingWidth, which
    %% keeps a node's label on its lines, doesn't reach them; 10.9 doesn't wrap.
    Handler["🐳 handler<br/>your function"]
    subgraph SDK["onedata-lambda-sdk"]
        Streamer["📡 ResultStreamer<br/>or a Logger"]
        Flusher["⚙️ flusher thread<br/>StreamFlusher, one for all buffered streams"]
    end
    File[("📄 /out/#lt;name#gt;<br/>one line of JSON per item")]
    Sidecar["📡 Result Streamer sidecar<br/>tails the file"]
    Provider["🏢 Oneprovider"]

    Handler -->|"stream_item(),<br/>or a logger's method"| Streamer
    Streamer -->|"buffered, the default:<br/>queues the item"| Flusher
    Flusher -->|"appends what is queued,<br/>about once a second"| File
    Streamer -->|"unbuffered, or a Logger:<br/>appends at once"| File
    File --> Sidecar
    Sidecar -->|"relays the items"| Provider
    SDK -.->|"💓 asks for a heartbeat<br/>on every write"| Provider

    classDef internal fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef data fill:#ddc7ff,stroke:#5d3888,stroke-width:1.5px,color:#000000,font-weight:600
    classDef user fill:#fedfb9,stroke:#805307,stroke-width:1.5px,color:#000000,font-weight:600
    classDef external fill:#bfc5cb,stroke:#445160,stroke-width:1.5px,stroke-dasharray:5 3,color:#000000,font-weight:600
    classDef group fill:none,stroke:#848d97,stroke-width:1px
    class Streamer,Flusher internal
    class File data
    class Handler user
    class Sidecar,Provider external
    class SDK group
```

A handler sends three kinds of data this way, through two services of its
context:

| You send | Call | Written | The schema's result |
|---|---|---|---|
| results | `ctx.result_streamer(name)` | buffered, or at once with `buffered=False` | `filePipe`, with the data type of an item |
| measurements | `ctx.result_streamer(name)`, with a measurement builder | buffered, or at once with `buffered=False` | `filePipe`, data type `timeSeriesMeasurement` |
| log entries | `ctx.logger(name)` | at once | `filePipe`, data type `object` |

## Declare the streams in the schema

Every name that the handler passes to `ctx.result_streamer` or `ctx.logger` is
the name of a `filePipe` result in the schema's `resultSpecs`. Keep the names
as constants next to the handler, so that the code and the schema stay in
step:

```python
STATS_STREAM = "stats"        # a filePipe result named "stats"
LOGS_STREAM = "logs"          # a filePipe result named "logs"
```

A name is a result stream or a log, not both. Asking `ctx.result_streamer`
for a name that `ctx.logger` opened, or the other way round, raises
`ValueError`.

For an item to arrive in a store, three things have to hold:

| An item needs | Without it |
|---|---|
| a `filePipe` result of its stream's name in the schema | it never reaches Oneprovider: the sidecar relays only the declared results. A lambda with no `filePipe` result at all gets no sidecar and no `/out`. Writing an item then fails like any other item that can't be written; see [Buffered or unbuffered](#buffered-or-unbuffered) |
| a store that the task maps the result to | it's checked and then dropped |
| a fit with the data type of the result; for a measurement, a match with one of its measurement specifications by `tsName` | the whole lane run fails |

> [!WARNING]
> **A streamed item that Oneprovider rejects fails the whole lane run**, with
> no retry. An item isn't tied to a job, so it can't fail a job alone.

In the workflow, the task maps a log result to the audit log of the task or of
the workflow, and a measurement result to the task's time-series store.

## Stream results

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext.result_streamer`</sub>

Open a stream by its name and append to it:

```python
found = ctx.result_streamer("detectedFiles")
found.stream_item({"fileId": file_id, "format": file_format})
found.stream_items([item_a, item_b])
```

An item is any value that JSON can hold. JSON can't hold the `NaN` or the
infinities of a `float`. The jobs of a batch that open the same name get the
same streamer. The parallel jobs of a `@per_job` handler can all use it.

A streamed item isn't taken back when its job fails afterwards.

The handler still returns its `returnValue` results as usual; a job with none
to return gives `None`.

## Buffered or unbuffered

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#StreamFlusher`</sub>

`ctx.result_streamer(name, buffered=...)` chooses when an item is written:

| Mode | An item is | Use for |
|---|---|---|
| buffered, the default | queued, and written with the other queued items about once a second | many small items: measurements, progress |
| unbuffered | written before the call returns | few items that have to be on disk at once |

- **A handler that raises loses nothing.** The SDK writes what's still queued
  before it responds.
- **An item that can't be written is an error.** An unbuffered stream raises at
  the call, like any exception in the handler. A buffered one loses the items
  queued with that item for the same stream. It fails the whole batch when the
  handler ends, after the other streams were written.
- **Queued items are lost in two more cases.** A process that dies, such as in a
  pod that is killed, loses what's still queued; an unbuffered stream guards
  against it. A thread that the handler left running loses what it queues after
  the handler has returned. Nothing reports the loss.
- **A streamer keeps the mode of its first open.** Asking
  `ctx.result_streamer` for the same name in the other mode raises
  `ValueError`.
- **Both modes keep the batch alive.** Every write asks for a heartbeat; see
  [Keep a long job alive](writing-a-handler.md#keep-a-long-job-alive).

Written isn't yet relayed: the sidecar sends the lines on in chunks, usually a
few seconds after they were written. It passes on about a thousand values a
second at most, over all the streams of its pod. Streams that together write
faster fall behind. The sidecar sends nothing while its connection to
Oneprovider is down.

## Emit log entries

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/logging.py#Logger`,
`op-worker/src/modules/automation/store/container/audit_log/atm_audit_log_store_container.erl#sanitize_append_request`</sub>

`ctx.logger(name)` opens a stream of log entries. Each call of a logger's method
appends one entry:

```python
log = ctx.logger(LOGS_STREAM)

log.info("Processing started")
# {"severity": "info", "content": {"description": "Processing started"}}

log.warning({"fileId": file_id, "reason": "not a regular file"})
# {"severity": "warning", "content": {"fileId": "…", "reason": "not a regular file"}}
```

A dict is the entry's content as it is. Anything else, such as a string, goes
under `description`: the audit logs of a task and of a workflow take only an
object as an entry's content.

A store of type audit log that the workflow declares with another content type,
such as a string, takes entries of that type alone: any other entry fails the
lane run. Map a log result of its own to it, and write each entry unchanged with
`stream_item`:

```python
notes = ctx.logger("notes")  # a log result mapped to a store of strings
notes.stream_item({"severity": "error", "content": "Failed to read the file"})
# {"severity": "error", "content": "Failed to read the file"}
```

There is a method for each severity: `debug`, `info`, `notice`, `warning`,
`error`, `critical`, `alert`, and `emergency`. `log(severity, content)` takes
the severity as an argument. An entry below the log level of the workflow
execution is dropped. That level is chosen when the execution is scheduled,
and arrives as `ctx.log_level`.

The log level doesn't decide whether logging keeps the batch alive. A dropped
entry asks for a heartbeat, as a written one does; see
[Keep a long job alive](writing-a-handler.md#keep-a-long-job-alive).

A logger is unbuffered, because its entries are few and worth keeping when
the process dies.

> [!NOTE]
> **There is no default log stream.** `"logs"` is only a convention: the name
> is yours. The schema declares it like any other stream, as a `filePipe`
> result of data type `object`.

## Record statistics

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/stats.py#TimeSeriesMeasurementBuilder`</sub>

The statistics of the examples below need a result `stats` of data type
`timeSeriesMeasurement`, with a measurement specification for `filesProcessed`
(unit `none`) and one for `bytesProcessed` (unit `bytes`). The
[schema of the checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/calculate-checksum-mounted.json)
declares them.

In the workflow editor, configure the task's time-series store, map the
`stats` result to it, and set up the series, the aggregators, and the charts.

A measurement is built by a class that names its series. Subclass
`TimeSeriesMeasurementBuilder`, then build each data point and stream it:

```python
from onedata_lambda_sdk import TimeSeriesMeasurementBuilder

class FilesProcessed(TimeSeriesMeasurementBuilder, ts_name="filesProcessed", unit=None):
    pass

class BytesProcessed(TimeSeriesMeasurementBuilder, ts_name="bytesProcessed", unit="Bytes"):
    pass

stats = ctx.result_streamer(STATS_STREAM)
stats.stream_item(FilesProcessed.build(value=1))
stats.stream_item(BytesProcessed.build(value=len(chunk)))
```

`build(value, *, timestamp=None)` returns
`{"tsName": …, "timestamp": …, "value": …}`, stamped with the current time, or
with the timestamp you pass, in whole seconds.

> [!NOTE]
> **The builder's `unit` stays on the Python class.** It isn't part of the
> measurement and converts nothing. It's a note for whoever reads the code,
> and needn't match the spelling of the schema's unit.

A chart moves only when the handler streams. So a handler that works through
a file streams a measurement after each chunk:

```python
stats = ctx.result_streamer(STATS_STREAM)
try:
    for chunk in chunks:
        process_chunk(chunk)
        stats.stream_item(BytesProcessed.build(value=len(chunk)))
finally:
    stats.stream_item(FilesProcessed.build(value=1))
```

> [!NOTE]
> **`FilesProcessed` in the `finally` counts attempts**, failed ones included.
> Streamed after the loop, it would count the files that succeeded.

Each `bytesProcessed` measurement holds the size of one chunk. So its series
wants the `sum` aggregator. A handler that streamed a running total would want
`last`.

The [checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py) streams both measurements, the bytes from the callback of
its read loop.

## What you get

A handler that reports while it works: log entries that an operator reads in
an audit log, measurements that move charts, and results that leave item by
item.

## Next steps

- [Testing a lambda](testing-a-lambda.md): a test sees what each stream
  received.
- [Writing a handler](writing-a-handler.md#failures): what a failed write
  leads to.
