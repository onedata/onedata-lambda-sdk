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
  onedata-lambda-sdk: ee619fa
  openfaas-lambda-result-streamer: 10ec18e
  op-worker: fec9793f15
---

# Streaming logs and stats

A handler sends more than its return value: log entries, statistics, and
results that are many or come one by one. All of them leave through
**streams**, which reach Oneprovider while the handler still runs.

## When to use this

- An operator of the workflow should read what the lambda did, in an audit
  log.
- The lambda should feed live charts: files processed, bytes read.

## Prerequisites

A handler, as in [Writing a handler](writing-a-handler.md), and the right to
edit the lambda's schema: every stream needs an entry there.

## How streaming works

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#ResultStreamer`</sub>

The schema relays each result of a lambda in one of two ways: as
`returnValue`, in the handler's response, one value per job; or as `filePipe`,
through a stream, with no tie to a job. A stream is a file under `/out`, named
after the result. The SDK appends each item to it as one line of JSON, and the
Result Streamer sidecar, a container next to the lambda in its pod,
relays the lines. The diagram follows an item that arrives, from the handler's
call to Oneprovider, in the buffered mode and in the unbuffered one; what stops
an item on the way is in the sections below.

```mermaid
---
config:
  flowchart:
    wrappingWidth: 400
---
flowchart TD
    %% Layout: the heartbeat edge starts at the SDK's border, one edge for both
    %% ways of writing. The edge labels break by hand into lines under 200 px:
    %% mermaid 11 and newer wrap an edge label there, and wrappingWidth, which
    %% keeps a node's label on its lines, doesn't reach them; 10.9 doesn't wrap.
    Handler["handler<br/>your function"]
    subgraph Sdk["onedata-lambda-sdk"]
        Streamer["📡 ResultStreamer<br/>or a Logger"]
        Flusher["⚙️ StreamFlusher<br/>one thread for all buffered streams"]
    end
    File[("📄 /out/&lt;name&gt;<br/>one line of JSON per item")]
    Sidecar["📡 Result Streamer sidecar<br/>tails the file"]
    Provider["🏢 Oneprovider"]

    Handler -->|"stream_item(),<br/>or a logger's method"| Streamer
    Streamer -->|"buffered, the default:<br/>queues the item"| Flusher
    Flusher -->|"appends what is queued,<br/>about once a second"| File
    Streamer -->|"unbuffered, or a Logger:<br/>appends at once"| File
    File --> Sidecar
    Sidecar -->|"relays the items"| Provider
    Sdk -.->|"💓 every write asks<br/>for a heartbeat"| Provider

    classDef internal fill:#98f0ee,stroke:#076261,stroke-width:1.5px,color:#000000,font-weight:600
    classDef data fill:#ddc7ff,stroke:#5d3888,stroke-width:1.5px,color:#000000,font-weight:600
    classDef user fill:#fedfb9,stroke:#805307,stroke-width:1.5px,color:#000000,font-weight:600
    classDef external fill:#bfc5cb,stroke:#445160,stroke-width:1.5px,stroke-dasharray:5 3,color:#000000,font-weight:600
    classDef group fill:none,stroke:#848d97,stroke-width:1px
    class Streamer,Flusher internal
    class File data
    class Handler user
    class Sidecar,Provider external
    class Sdk group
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

For an item to arrive in a store, three things have to hold:

| An item needs | Without it |
|---|---|
| a `filePipe` result of its stream's name in the schema | it never reaches Oneprovider: the sidecar relays only the declared results. A lambda with no `filePipe` result at all gets no sidecar and no `/out`, and writing the item raises an error |
| a store that the task maps the result to | it's checked and then dropped |
| a fit with the data type of the result; for a measurement, a match with one of its measurement specifications by `tsName` | the whole lane run fails |

> [!WARNING]
> **A streamed item that Oneprovider rejects fails the whole lane run**, with
> no retry. An item isn't tied to a job, so it can't fail a job alone.

The statistics of the examples below need a result `stats` of data type
`timeSeriesMeasurement`, with a measurement specification for `filesProcessed`
(unit `none`) and one for `bytesProcessed` (unit `bytes`). The
[schema of the checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/calculate-checksum-mounted.json)
declares them.

In the workflow, the task maps a log result to the audit log of the task or of
the workflow, and a measurement result to the task's time-series store. For
statistics, configure that store in the workflow editor, map the `stats`
result to it, and set up the series, the aggregators, and the charts in the
GUI.

<!-- FLAG: VFS-13164 changes this: link the page of the public documentation
     on configuring statistics in the workflow editor, once the automation
     chapter is published. -->

## Stream results

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext.result_streamer`</sub>

Open a stream by its name and append to it:

```python
found = ctx.result_streamer("detectedFiles")
found.stream_item({"fileId": file_id, "format": file_format})
found.stream_items([item_a, item_b])
```

An item is any value that JSON can hold, which leaves out the `NaN` and the
infinities of a `float`. The jobs of a batch that open the same name get the
same streamer, and it can be used from the parallel jobs of a `@per_job`
handler.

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
- **Queued items are lost in two cases.** The process dies, such as a pod that
  is killed; or one of them can't be written, which takes the items queued for
  the same stream with it. An unbuffered stream guards against the first.
- **An item that can't be written is an error.** An unbuffered stream raises
  at the call, like any exception in the handler. A buffered one fails the
  whole batch when the handler ends, after the other streams were written.
- **A streamer keeps the mode of its first open.** Asking
  `ctx.result_streamer` for the same name in the other mode raises
  `ValueError`.
- **A name is a result stream or a log, not both.** Asking
  `ctx.result_streamer` for a name that `ctx.logger` opened, or the other way
  round, raises `ValueError`.
- **A streamed item isn't taken back** when its job fails afterwards.
- **Both modes keep the batch alive.** Every write asks for a heartbeat; see
  [Keep a long job alive](writing-a-handler.md#keep-a-long-job-alive).

Written isn't yet relayed: the sidecar sends the lines on in chunks, usually
a few seconds after they were written. It passes on about a thousand values a
second at most, so a faster stream falls behind, and it sends nothing while its
connection to Oneprovider is down.

## Emit log entries

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/logging.py#Logger`,
`op-worker/src/modules/automation/store/container/audit_log/atm_audit_log_store_container.erl#sanitize_append_request`</sub>

`ctx.logger(name)` opens a stream of log entries:

```python
log = ctx.logger(LOGS_STREAM)
log.info("Processing started")
log.warning("Skipping a file that isn't regular")
log.error("Failed to read the file")
```

Each call appends one entry. A dict is the entry's content as it is; anything
else, such as a string, is wrapped:
`{"severity": "info", "content": {"description": "…"}}`. The audit logs of a
task and of a workflow take only an object as an entry's content. For an audit
log that the workflow schema declares with another content type, such as a
string, build the entry yourself:
`log.stream_item({"severity": "info", "content": "…"})` writes it unchanged.
There is a method for each severity: `debug`, `info`, `notice`, `warning`,
`error`, `critical`, `alert` and `emergency`, and `log(severity, content)`
takes the severity as an argument. An entry below the log level of the workflow
execution, which is chosen when the execution is scheduled and arrives as
`ctx.log_level`, is dropped.

A logger is unbuffered: there are few entries, and they're worth keeping when
the process dies.

> [!NOTE]
> **There is no default log stream.** `"logs"` is a convention; the name is
> yours, and the schema declares it like any other stream, as a `filePipe`
> result of data type `object`.

## Record statistics

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/stats.py#TimeSeriesMeasurementBuilder`</sub>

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
> measurement and converts nothing: it's a note for whoever reads the code,
> and needn't match the spelling of the schema's unit.

A chart moves only when the handler streams, so a handler that works through a
file streams a measurement after each chunk:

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

Each `bytesProcessed` measurement holds the size of one chunk, so its series
wants the `sum` aggregator; a handler that streamed a running total would want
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
