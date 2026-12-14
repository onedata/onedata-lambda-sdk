---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/testing.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/perjob.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - onedata-lambda-sdk/onedata_lambda_sdk/streaming.py
  - onedata-lambda-sdk/onedata_lambda_sdk/logging.py
source_commits:
  onedata-lambda-sdk: 3567b72
---

# Testing a lambda

A handler is tested with plain `pytest`, without Docker and without Oneprovider.
The SDK's helpers give two kinds of test. A unit test calls the handler with a
context that records what the handler does. A test through the runtime sends a
request the way Oneprovider would.

## When to use this

- You want feedback on the handler's logic within seconds.
- A test should see the side effects: log entries, streamed items, heartbeats.
- One test should prove that the lambda answers a whole request.

## Prerequisites

A lambda project, as in [Single-lambda repo](single-lambda-repo.md), with
`pytest` among its development dependencies: `uv add --dev pytest`. The tests
go into `tests/`. `uv run pytest` runs them.

A repo with several lambdas needs one more setting for pytest; see
[step 2 of the workspace guide](shared-code-uv-workspace.md#2-add-the-workspaces-root).

## The two kinds of test

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/testing.py#run_local`</sub>

The helpers are in `onedata_lambda_sdk.testing`:

| Test | Helpers | Runs | Leaves out |
|---|---|---|---|
| unit | `build_jobs`, `build_job_context` | the handler, with services that record | the parsing of the request, the stream files, the filtering of log entries by level |
| through the runtime | `build_request`, `run_local` | all of that, in the SDK's `run()` | Docker, the redirect of output, the wait for a mount, the delivery of heartbeats |

The examples test this handler. It counts the characters of a text, logs the
text, and streams a measurement:

```python
from onedata_lambda_sdk import Job, JobContext, JobException, TimeSeriesMeasurementBuilder, per_job

class Characters(TimeSeriesMeasurementBuilder, ts_name="characters", unit=None):
    pass

def count(job: Job[dict], ctx: JobContext[dict]) -> dict:
    text = job.args["text"]
    if not text:
        raise JobException("Empty text")
    ctx.logger("logs").info(f"Counting {text!r}")
    ctx.result_streamer("stats").stream_item(Characters.build(value=len(text)))
    return {"length": len(text)}

handle = per_job(count)
```

`handle = per_job(count)` does what `@per_job` on the function would, and
leaves the function of one job under a name of its own, for a test to call.

## Unit-test the handler

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/testing.py#build_job_context`</sub>

```python
from onedata_lambda_sdk.testing import build_job_context, build_jobs

from my_lambda.handler import count, handle

def test_counts_characters() -> None:
    rc = build_job_context()
    results = handle(build_jobs([{"text": "abc"}, {"text": "Onedata"}]), rc.context)

    assert results == [{"length": 3}, {"length": 7}]
    assert [m["value"] for m in rc.streams["stats"]] == [3, 7]
    assert rc.logs["logs"][0] == {
        "severity": "info",
        "content": {"description": "Counting 'abc'"},
    }
    assert rc.heartbeats == 2

def test_one_job() -> None:
    rc = build_job_context()
    [job] = build_jobs([{"text": "abc"}])

    assert count(job, rc.context) == {"length": 3}
```

`build_jobs` wraps the arguments into jobs. `build_job_context` returns the
context to pass, as `rc.context`, next to what its services recorded:
`rc.streams` and `rc.logs` by stream name, and `rc.heartbeats`. A handler
under `@per_job` is called with the whole list of jobs, as the runtime calls
it.

The measurements are compared by their `value`, because a measurement's
`timestamp` is the moment it was built.

> [!NOTE]
> **`rc.heartbeats` counts only the calls of `ctx.heartbeat()`**, the one
> after each job of a `@per_job` handler included. The heartbeats that the
> real streams and loggers ask for aren't there: the recording ones ask for
> none.

`build_job_context` takes the fields of the context as keyword arguments, such
as `config` or `oneprovider_domain`, each with a default. Its signature in
[`testing.py`](https://github.com/onedata/onedata-lambda-sdk/blob/develop/onedata_lambda_sdk/testing.py) lists them.

## Test through the runtime

```python
from pathlib import Path

from onedata_lambda_sdk.testing import build_request, run_local

from my_lambda.handler import handle

def test_through_the_runtime(tmp_path: Path) -> None:
    request = build_request([{"text": "abc"}], log_level="warning")
    result = run_local(handle, request, out_dir=tmp_path)

    assert result.envelope == {"resultsBatch": [{"length": 3}]}
    assert [m["value"] for m in result.streams["stats"]] == [3]
    assert "logs" not in result.streams
```

`build_request` makes the request that Oneprovider would send, from the jobs'
arguments and the same fields of the context as `build_job_context` takes.
`run_local` passes it through `run()` in dev mode and returns the response as
`result.envelope`, and what each stream file received as `result.streams`.
The response has passed through JSON, as it does in the image: a tuple in a
result comes back as a list.

`out_dir` is where the stream files go: an empty directory of the test's own,
because `run_local` reads every file in it back as a stream.

The log entry is missing on purpose: the request sets the log level to
`warning`. Only this kind of test filters entries by level. The entries
that pass are in `result.streams` too, under the logger's name.

The
[runtime test of the checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/tests/test_runtime.py)
checks a response and its statistics this way.

## Test the failures

A failed job looks the same in both kinds of test. A failure of the whole
[batch](writing-a-handler.md#failures) doesn't:

| Failure | A unit test sees | `run_local` returns |
|---|---|---|
| a job raises `JobException` | `{"exception": "<message>"}` at the job's position in the returned list | the same entry, in `envelope["resultsBatch"]` |
| a job raises anything else | an entry whose `exception` holds a traceback | the same entry |
| the `precondition` raises `JobException` | the exception itself | `{"exception": "<message>"}` as the whole `envelope` |
| a result that JSON can't hold, such as `bytes` or a `NaN` | nothing: the returned list holds the object | `{"exception": "<traceback>"}` as the whole `envelope` |
| a streamed item that JSON can't hold | nothing: the recording stream keeps the object | `{"exception": "<traceback>"}` as the whole `envelope` |

```python
from onedata_lambda_sdk.testing import build_job_context, build_jobs

from my_lambda.handler import handle

def test_empty_text_fails_its_job() -> None:
    rc = build_job_context()
    results = handle(build_jobs([{"text": ""}, {"text": "abc"}]), rc.context)

    assert results == [{"exception": "Empty text"}, {"length": 3}]
```

For a handler with a `precondition`, such as the one in
[Writing a handler](writing-a-handler.md#validate-once-with-a-precondition),
with the same imports:

```python
import pytest

from onedata_lambda_sdk import JobException

def test_bad_config_fails_the_batch() -> None:
    rc = build_job_context(config={"algorithm": "nope"})
    with pytest.raises(JobException):
        handle(build_jobs([{"file": {"fileId": "f1"}}]), rc.context)
```

## Test mounted file access without Oneclient

Point `ONECLIENT_MOUNT_POINT` at a temporary directory, and create each file
at the path that `mounted_file_path` returns for its ID (see
[File access](file-access.md#read-files-under-the-mount)). The handler then
runs unchanged:

```python
from pathlib import Path

from onedata_lambda_sdk import Job, JobContext, mounted_file_path, per_job

@per_job
def handle(job: Job[dict], ctx: JobContext[dict]) -> dict:
    path = mounted_file_path(job.args["file"]["fileId"])
    return {"content": Path(path).read_text(encoding="utf-8")}
```

```python
from pathlib import Path

import pytest

from onedata_lambda_sdk.testing import build_request, run_local

from my_lambda.handler import handle

def test_mounted_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mount = tmp_path / "mount"
    mount.mkdir()
    monkeypatch.setenv("ONECLIENT_MOUNT_POINT", str(mount))
    (mount / ".__onedata__file_id__f1").write_text("hello", encoding="utf-8")
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    request = build_request([{"file": {"fileId": "f1"}}])
    result = run_local(handle, request, out_dir=out_dir)

    assert result.envelope == {"resultsBatch": [{"content": "hello"}]}
```

The same setup serves a unit test. What it leaves untested is Oneclient itself
and the permissions in Oneprovider.

A handler that sets extended attributes is tested with the `xattr` call
mocked, so that the test doesn't depend on the file system of the machine it
runs on. Assert on the name and the value that the mock received, as the
[tests of the image-annotating lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/annotate-image-mounted/tests/test_handler.py)
do.

## Mock Oneprovider for a REST lambda

A handler that calls the REST API is pointed at a server of the test's own.
The test takes three pieces: the test server with a certificate, a fixture
that turns the verification of that certificate off, and the server's address
in the context. Take a handler that returns a file's content, read with the
`read_content` of
[File access](file-access.md#read-files-over-rest):

```python
@per_job
def handle(job: Job[dict], ctx: JobContext[dict]) -> dict:
    return {"content": read_content(ctx, job.args["file"]["fileId"]).decode()}
```

The server is [`pytest-httpserver`](https://pytest-httpserver.readthedocs.io/).
[`trustme`](https://trustme.readthedocs.io/) makes its certificate, since the
handler speaks HTTPS:

```bash
uv add --dev pytest-httpserver trustme
```

A fixture in `tests/conftest.py` gives the server the certificate:

```python
import ssl

import pytest
import trustme

@pytest.fixture(scope="session")
def httpserver_ssl_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    trustme.CA().issue_cert("localhost").configure_cert(context)
    return context
```

The test passes the server's address as the context's `oneprovider_domain`.
`trustme` issues the certificate from a CA of its own. The handler doesn't
trust that CA. So the test also sets
`VERIFY_SSL_CERTIFICATES`, the variable that the handler reads, to `"false"`:

```python
import pytest
from pytest_httpserver import HTTPServer

from onedata_lambda_sdk.testing import build_job_context, build_jobs

from my_lambda.handler import handle

@pytest.fixture(autouse=True)
def _disable_ssl_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VERIFY_SSL_CERTIFICATES", "false")

def test_reads_content_over_rest(httpserver: HTTPServer) -> None:
    httpserver.expect_request("/api/v3/oneprovider/data/f1/content").respond_with_data(b"hello")
    rc = build_job_context(
        oneprovider_domain=f"{httpserver.host}:{httpserver.port}",
        access_token="test-token",
    )

    results = handle(build_jobs([{"file": {"fileId": "f1"}}]), rc.context)

    assert results == [{"content": "hello"}]
```

Unverified requests make `urllib3` warn. The pytest configuration silences
the warning:

```toml
[tool.pytest.ini_options]
filterwarnings = ["ignore::urllib3.exceptions.InsecureRequestWarning"]
```

The
[tests of the REST checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-rest/tests/test_handler.py)
also assert on the requests that the server received.

The helpers don't block the network: a call that the test doesn't mock goes
out.

## What you get

Tests that run in milliseconds: unit tests that pin the handler's logic and
its side effects, and tests through the runtime that send the lambda a whole
request.

## Next steps

- [Streaming logs and stats](streaming-logs-and-stats.md): what the streams
  that a test reads hold.
- [Writing a handler](writing-a-handler.md#failures): every failure and what
  it leads to.
