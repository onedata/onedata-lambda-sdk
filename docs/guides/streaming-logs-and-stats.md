---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/streaming.py
  - onedata-lambda-sdk/onedata_lambda_sdk/logging.py
  - onedata-lambda-sdk/onedata_lambda_sdk/stats.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
source_commits:
  onedata-lambda-sdk: cf25bcd
---

# Streaming logs and stats

A handler's return value is not the only way it sends data back. A lambda can
also append items incrementally to named **streams** — audit logs, time-series
measurements, large or progressive result sets. The SDK vends these stream
services on the `JobContext`; this guide covers all three and how they reach the
provider.

## When to use this

- You want to emit **audit-log** entries a workflow operator can read.
- You produce **statistics** — files processed, bytes read — for live charts.
- A result is **too large or too incremental** for the return value and is
  delivered through a stream instead.

> [!NOTE]
> **Prerequisites.** The [handler model](writing-a-handler.md), especially that
> services are vended by `ctx`. You also need the lambda's schema to declare the
> matching results — see [Match stream names to the schema](#match-stream-names-to-the-schema).

## How streaming works

A stream is a named file under `/out`. When your handler calls
`ctx.result_streamer("stats").stream_item(...)`, the SDK queues the item and
writes it to `/out/stats` during a buffer flush. With buffering disabled, it
writes immediately. Each item is one newline-delimited JSON object. A
result-streamer **sidecar** running alongside the lambda tails those files and relays each item to
Oneprovider against the lambda's declared results.

```mermaid
flowchart TB
    H["✍️ handler<br/>stream_item()"] --> RS["🧰 ResultStreamer"]
    RS -->|"buffered (default)"| FL["🔄 StreamFlusher<br/>one thread · batches per name"]
    RS -.->|"unbuffered · direct"| File
    FL -->|"append newline-JSON"| File["📄 /out/&lt;name&gt;"]
    File -->|"tailed by"| Side["📤 Result Streamer sidecar"]
    Side -->|"relays"| OP["🖥️ Oneprovider"]
    FL -.->|"heartbeat after non-empty flush"| OP

    classDef ours fill:#4ECDC4,stroke:#0B7285,color:#000
    classDef yours fill:#FFE4B5,stroke:#E8890C,color:#000
    classDef external fill:#A8DADC,stroke:#1864AB,color:#000
    classDef data fill:#E6E6FA,stroke:#5B4B8A,color:#000
    class RS,FL ours
    class H yours
    class Side,OP external
    class File data
```

The stream **name** is the contract: it must match a result of relay method
`filePipe` in the lambda's `resultSpecs`.

## Stream results

Open a stream by name and append to it. One streamer instance is shared across
all jobs in the batch that use the same name, and it is thread-safe — safe to use
from a parallel `@per_job` handler:

```python
stream = ctx.result_streamer("detectedFiles")
stream.stream_item({"fileId": file_id, "format": fmt})
stream.stream_items([item_a, item_b])          # batch append
```

Each item is serialized as one JSON line. Use a stream (rather than the return
value) when items are produced incrementally, when there are many of them, or
when the schema delivers that result through `filePipe`. The
[echo handler](https://github.com/onedata/automation-examples/blob/develop/lambdas/echo/src/echo/handler.py)
streams each result through `ctx.result_streamer(name).stream_item(value)` when
`ctx.config["streamResults"]` is enabled; otherwise it returns the result in the
response batch.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#ResultStreamer`
> and the context factory `onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext.result_streamer`.

## Buffered vs unbuffered

`ctx.result_streamer(name, *, buffered=True)` chooses how items reach the file:

| Mode | Behavior | Use for |
|------|----------|---------|
| **Buffered** (default) | Items go to a shared background flusher that batches writes (~1 s) and heartbeats after each non-empty flush | High-frequency items — measurements, per-chunk progress |
| **Unbuffered** | Each item is written immediately under a lock, with a heartbeat per write | Low-frequency items you must not lose if the handler crashes mid-batch |

Buffering trades a small delay for far fewer writes and automatic
liveness-on-progress. Reach for unbuffered only when immediate persistence
matters more than write volume.

> [!TIP]
> **Source:** the shared flusher is
> `onedata-lambda-sdk/onedata_lambda_sdk/streaming.py#StreamFlusher`; the
> runtime starts it lazily on first buffered use and drains it when the handler
> returns.

## Emit log entries

`ctx.logger(name)` opens a severity-tagged audit-log stream. It is a result
stream underneath, so it also maps to a `filePipe` result — but the SDK writes it
**unbuffered**, because logs are low-frequency and worth keeping even if the
handler crashes:

```python
log = ctx.logger("logs")
log.info("Processing started")
log.warning("Skipping non-regular file")
log.error("Failed to read file")
```

Each call writes a line `{"severity": "info", "content": "..."}`. The full set of
shortcuts is `debug`, `info`, `notice`, `warning`, `error`, `critical`, `alert`,
`emergency`, plus `log(severity, content)`. Entries below the batch's log level
(carried on `ctx.log_level`) are dropped — the threshold is fixed when the logger
is opened.

> [!IMPORTANT]
> There is no default log stream. The name you pass (`"logs"` is only a
> convention) must be one you declared in the schema, exactly like a result
> stream. Pick it explicitly.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/logging.py#Logger` and
> `onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext.logger`.

## Record statistics

Time-series measurements are typed by a small builder class. Subclass
`TimeSeriesMeasurementBuilder`, naming the series and its unit, then `build`
each data point and stream it through a result streamer:

```python
from onedata_lambda_sdk import TimeSeriesMeasurementBuilder

class FilesProcessed(TimeSeriesMeasurementBuilder, ts_name="filesProcessed", unit=None):
    pass

class BytesProcessed(TimeSeriesMeasurementBuilder, ts_name="bytesProcessed", unit="Bytes"):
    pass

stats = ctx.result_streamer("stats")
stats.stream_item(FilesProcessed.build(value=1))
stats.stream_item(BytesProcessed.build(value=len(chunk)))
```

`build(value, *, timestamp=None)` returns a measurement dict
(`{"tsName": ..., "timestamp": ..., "value": ...}`); the timestamp defaults to
now. Stream measurements through a streamer whose result is a `filePipe` result
of type `timeSeriesMeasurement`.

> [!NOTE]
> Note that the builder's `unit` argument is just metadata on the Python class.
> It is a hint about what the values represent (for example, bytes). It is not
> included in the emitted measurement and does not affect calculations or
> convert values. Declare the corresponding unit in the lambda schema too — see
> [Match stream names to the schema](#match-stream-names-to-the-schema).

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/stats.py#TimeSeriesMeasurementBuilder`.

### Progress updates while processing a file

Statistics can update only when the handler streams new measurements. When
processing a file, the handler can split the work into **chunks** — portions of
the file's bytes processed one at a time — and stream a measurement after each
one. Larger chunks that take longer to process leave longer gaps between
statistics updates.

Processing smaller chunks and streaming a measurement after each one can make
progress updates smoother. With a buffered stream, delivery to Oneprovider also
depends on the [flush interval](#buffered-vs-unbuffered).

The example below streams a byte measurement after each chunk and a file
measurement when the processing attempt ends. Here, `chunks` is an iterator of
byte chunks and `process_chunk` is the function that processes each chunk:

```python
stats = ctx.result_streamer("stats")
try:
    for chunk in chunks:
        process_chunk(chunk)
        stats.stream_item(BytesProcessed.build(value=len(chunk)))
finally:
    stats.stream_item(FilesProcessed.build(value=1))
```

> [!NOTE]
> Emitting `FilesProcessed` in `finally` counts processing attempts, including
> failures. Emitting it only after processing succeeds counts successful files.
> Inputs skipped before `try` are not counted.

The handler can still return its usual result; measurements
travel separately through `stats`. Adding statistics therefore does not require
adding a `stats` field to the handler's returned result type.

For a complete example, see the
[checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py)
and its `on_bytes` callback.

### How measurements are aggregated

In the example above, each byte measurement contains the size of the chunk just
processed. The workflow's time-series store combines measurements within time
windows whose width is defined by the metric's resolution. Onedata provides
the following aggregators, which determine the value recorded for each window:

| Aggregator | Value recorded for the window |
|------------|-------------------------------|
| `sum` | Sum of all measurement values. |
| `avg` | Arithmetic mean of the measurement values. |
| `min` | Smallest measurement value. |
| `max` | Largest measurement value. |
| `first` | Value of the first measurement. |
| `last` | Value of the last measurement. |

> [!NOTE]
> A metric's `resolution` sets its time-window width in seconds. Measurements
> are grouped by their `timestamp`, so a window can contain measurements from
> multiple jobs or batches. With `resolution = 0`, the window has no time limit:
> the aggregator combines all measurements received for that metric into one
> value.

## Match stream names to the schema

Every stream name your handler writes — results, logs, and stats alike — must
correspond to a named entry in `resultSpecs` in the
[lambda schema](writing-a-handler.md#match-the-interface-to-the-lambda-schema),
with relay method `filePipe`. The SDK does not validate this alignment; a mismatch means the
sidecar has nowhere to relay the items. Keep the stream-name constants next to
the handler so the code and the schema stay in step:

```python
STATS_STREAM = "stats"        # must equal a filePipe result named "stats"
LOG_STREAM = "logs"           # must equal a filePipe result named "logs"
```

For the statistics example, declare `stats` with data type
`timeSeriesMeasurement` and measurement specifications matching `filesProcessed`
and `bytesProcessed`. Set their units to `none` for the file count and `bytes`
for the byte count. See the complete
[checksum lambda schema](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/calculate-checksum-mounted.json).

After adding measurement streaming to the handler, configure the task's
time-series store in the workflow editor, map the `stats` result to it, and
set up the series, aggregators, and charts in the GUI. For setup instructions,
see [Configure statistics in the workflow editor](TODO-workflow-statistics-gui).

## What you get

A handler that reports more than a final result: structured logs an operator can
read, live statistics for charts, and incremental result streams — all written
through thread-safe, context-vended services, and all delivered through the
provider's `filePipe` relay.

## Next steps

- **Verify what the streams contain** —
  [Testing a lambda](testing-a-lambda.md) (`run_local` captures every
  `/out/<name>`).
- **The handler model behind `ctx`** — [Writing a handler](writing-a-handler.md).
