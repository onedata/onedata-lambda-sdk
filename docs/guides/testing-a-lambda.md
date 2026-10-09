---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/testing.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
source_commits:
  onedata-lambda-sdk: cf25bcd
---

# Testing a lambda

The SDK ships test helpers so you can verify a handler with plain `pytest`
without Docker or a running provider. There are two layers: **unit** tests that
call your handler directly against an in-memory context, and **integration**
tests that drive the *real* runtime end-to-end. Most lambdas want both.

## When to use this

- You want fast feedback on handler logic while developing.
- You need to assert on side effects — heartbeats, log entries, streamed items.
- You want one end-to-end check that the lambda works through the real `run()`.
- You are setting up CI for a lambda.

> [!NOTE]
> **Prerequisites.** The [handler model](writing-a-handler.md), especially the
> [failure semantics](writing-a-handler.md#failures). Tools: `pytest`. Configure
> `addopts = "--import-mode=importlib"` in your pytest config — lambdas reuse
> test basenames (`test_handler.py`), which the default import mode collides on.

## The two layers

The helpers live in `onedata_lambda_sdk.testing` (a submodule, not exported
from the package root). Each layer targets a different seam:

| Layer | Helper | Exercises | Skips |
|-------|--------|-----------|-------|
| **Unit** | `build_job_context`, `build_jobs` | your handler logic, recorded side effects | wire parsing, the flusher, level filtering |
| **Integration** | `build_request`, `run_local` | the real `run()` end-to-end | Docker, Oneclient mount-wait, heartbeat HTTP delivery |

## Unit-test the handler

Build a synthetic context and jobs, call the handler, and assert on both its
return value and its recorded side effects, as in the
[checksum unit tests](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/tests/test_handler.py):

```python
from onedata_lambda_sdk.testing import build_job_context, build_jobs

def test_processes_each_job():
    rc = build_job_context(config={"algorithm": "sha256"})
    results = handle(build_jobs([{"x": 1}, {"x": 2}]), rc.context)

    assert results == [{"result": ...}, {"result": ...}]
    assert rc.streams["stats"] == [...]
    assert rc.logs["logs"] == [{"severity": "info", "content": "..."}]
```

`build_jobs` wraps a list of argument objects into `Job`s with synthetic trace
ids. `build_job_context` returns a `RecordedContext` whose services record into
memory; assert on:

- **`rc.context`** — the real `JobContext` to pass to your handler.
- **`rc.streams[name]`** — items sent to each result/measurement stream.
- **`rc.logs[name]`** — log entries emitted to each log stream.
- **`rc.heartbeats`** — count of `heartbeat()` calls.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/testing.py#build_job_context`,
> `#build_jobs`, and `#RecordedContext`.

This works for batch and `@per_job` handlers alike. A `@per_job` handler already
has the batch signature once decorated, so pass it the whole batch:
`handle(build_jobs([...]), rc.context)`. To exercise a single job in isolation,
call the *undecorated* per-job function (the one you wrote before `@per_job`
wrapped it) with one job and the context: `process_one(build_jobs([{...}])[0], rc.context)`.

> [!NOTE]
> `rc.heartbeats` counts `ctx.heartbeat()` calls, including the one `@per_job`
> issues per completed job — but **not** the heartbeats the real runtime emits
> when it flushes buffered streams (there is no real flusher under a unit test).
> Likewise, captured logs are **not** level-filtered: the recording logger keeps
> every entry regardless of `log_level`. To assert on flush-driven heartbeats or
> real level filtering, use an integration test.

## Test through the real runtime

`run_local` drives the actual `run(handler, raw)` in dev mode — heartbeats are
logged instead of POSTed, output is not redirected, and the Oneclient mount-wait
is skipped — with stream output pointed at a temp directory:

```python
from onedata_lambda_sdk.testing import build_request, run_local

def test_end_to_end(tmp_path):
    request = build_request([{"x": 1}, {"x": 2}], config={"algorithm": "sha256"})
    result = run_local(handle, request, out_dir=tmp_path)

    assert result.envelope == {"resultsBatch": [{"result": ...}, {"result": ...}]}
    assert result.streams["stats"] == [...]
```

`build_request` produces the raw wire request `run()` parses, injecting the
per-job `__meta.traceId` the framework adds on the wire. `run_local` returns a
`LocalRunResult` with:

- **`.envelope`** — the dict `run()` returned: `{"resultsBatch": [...]}` or
  `{"exception": ...}`.
- **`.streams[name]`** — the items each `/out/<name>` file actually received,
  parsed back from the newline-delimited JSON the flusher wrote.

This is the only layer that exercises wire parsing, `JobContext` construction,
the buffered flusher writing files, envelope assembly, and real log-level
filtering — the seam unit tests skip by design. The
[checksum runtime test](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/tests/test_runtime.py)
checks both the response envelope and the flushed statistics.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/testing.py#run_local`,
> `#build_request`, and `#LocalRunResult`. A non-asserting `run_local.py` demo
> (for eyeballing output) is different from a test — keep it out of your suite.

## Test the failure paths

The [failure model](writing-a-handler.md#failures) shows up differently across
the two layers, and that difference is worth a test each.

- **A per-job error** — with `@per_job`, a job that raises becomes an
  `AtmException` entry. In a unit test, that entry is in the returned list; in an
  integration test, it is in `result.envelope["resultsBatch"]` at the job's
  index.
- **A precondition error** — a `precondition` that raises `JobException` fails
  the whole batch. Called directly in a **unit** test, the decorated handler
  *raises* (assert with `pytest.raises(JobException)`); through **`run_local`**,
  that raise becomes a top-level `{"exception": ...}` envelope instead.

```python
import pytest
from onedata_lambda_sdk import JobException

def test_bad_config_fails_batch():
    rc = build_job_context(config={"algorithm": "nope"})
    with pytest.raises(JobException):
        handle(build_jobs([{"x": 1}]), rc.context)
```

## Test mounted file access without Oneclient

Point `ONECLIENT_MOUNT_POINT` at a temporary directory and create files at
`<mount>/.__onedata__file_id__<file_id>`. The `.__onedata__file_id__` prefix,
followed by the file's ID, is part of Oneclient's file lookup mechanism, not a
naming convention: Oneclient recognizes it and resolves the file by ID.
Creating regular files at these paths lets the handler use `mounted_file_path`
unchanged in a test.

For example, consider a lambda that reads a mounted file and returns its contents:

```python
from pathlib import Path

from onedata_lambda_sdk import Job, JobContext, mounted_file_path, per_job

@per_job
def handle(job: Job[dict], ctx: JobContext[dict]) -> dict:
    path = mounted_file_path(job.args["file"]["fileId"])
    return {"content": Path(path).read_text(encoding="utf-8")}
```

You can test this handler with a temporary file whose ID is `f1`:

```python
from pathlib import Path

import pytest
from onedata_lambda_sdk.testing import build_request, run_local

def test_mounted_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mount = tmp_path / "mount"
    mount.mkdir()
    monkeypatch.setenv("ONECLIENT_MOUNT_POINT", str(mount))

    (mount / ".__onedata__file_id__f1").write_text("hello", encoding="utf-8")
    request = build_request([{"file": {"fileId": "f1"}}])

    result = run_local(handle, request, out_dir=tmp_path)

    assert result.envelope == {"resultsBatch": [{"content": "hello"}]}
```

`run_local` skips waiting for a real mount, so the handler reads the temporary
file through `mounted_file_path`. This tests the handler and SDK together;
Oneclient and provider permissions are outside its scope. In your lambda's
tests, import your own handler and adapt the request and expected result to
its interface. The same temporary-directory setup works with `build_jobs` and
`build_job_context` for a unit test. For a complete checksum example, see the
[mounted lambda tests](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/tests/test_runtime.py).
If your handler writes extended attributes, mock the xattr call to keep the test
independent of host filesystem support, and assert the attribute name and value.

## Mock the provider for REST lambdas

Mock any external calls made by your handler; the helpers do not block network
access.

A lambda that calls the Oneprovider REST API needs a stand-in server. The
example suites use [`pytest-httpserver`](https://pytest-httpserver.readthedocs.io/)
with [`trustme`](https://trustme.readthedocs.io/) for a self-signed HTTPS
endpoint, and silence the resulting insecure-request warning in pytest config:

```toml
[tool.pytest.ini_options]
filterwarnings = ["ignore::urllib3.exceptions.InsecureRequestWarning"]
```

Point the handler at the mock server's URL (via the job args or config it reads)
and assert on both the handler's results and the requests the server received,
as in the
[REST checksum tests](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-rest/tests/test_handler.py)
and their
[TLS fixtures](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-rest/tests/conftest.py).

> [!TIP]
> **Source:** worked suites in `automation-examples` —
> [lambdas/calculate-checksum-mounted/tests/test_handler.py](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/tests/test_handler.py)
> (unit) and
> [lambdas/calculate-checksum-mounted/tests/test_runtime.py](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/tests/test_runtime.py)
> (integration); the REST mock fixtures live in
> [lambdas/calculate-checksum-rest/tests/conftest.py](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-rest/tests/conftest.py).

## What you get

A test suite that runs in milliseconds without Docker: unit tests pinning handler
logic and side effects, and integration tests proving the lambda works through
the same `run()` the deployed image calls. Both run under plain `pytest`, locally
and in CI.

## Next steps

- **Understand what the streams contain** —
  [Streaming logs and stats](streaming-logs-and-stats.md).
- **Build and ship the tested lambda** —
  [Single-lambda repo](single-lambda-repo.md).
