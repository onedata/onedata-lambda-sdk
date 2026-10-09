---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/oneclient.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - automation-examples/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py
  - automation-examples/lambdas/calculate-checksum-rest/src/calculate_checksum_rest/handler.py
source_commits:
  onedata-lambda-sdk: cf25bcd
  automation-examples: 1a21949
---

# File access

A lambda reaches Onedata files in one of two ways: through a **mounted
Oneclient** (the space appears as a local filesystem) or through the
**Oneprovider REST API** (you call HTTP with the job's access token). Which one a
lambda uses is fixed by its schema; this guide shows how to write the handler for
each, and how to choose.

## When to use this

- Your handler reads file content or writes file metadata.
- You are deciding between a mounted and a REST lambda.
- You are porting a [v2](../_overview.md#lambda-generations-v2-and-v3) lambda and
  its file access broke (see the third-party-imports note below).

> [!NOTE]
> **Prerequisites.** The [handler model](writing-a-handler.md) — file access uses
> the job's `args` (an `AtmFile`) and the context's identity fields. The
> mount-vs-REST switch is `mountOneclient` in the schema's
> `dockerExecutionOptions`.

## Choosing mounted or REST

The choice is a property of the lambda, set in its schema — the handler is then
written for whichever it gets. Use this to decide:

| Criterion | Mounted | REST |
|-----------|---------|------|
| Large files | preferred | slower |
| POSIX operations (`xattr`, `stat`) | native | HTTP wrappers |
| Startup latency | up to ~120 s mount wait | instant |
| Metadata-only work | overkill | preferred |

In short: mounted for heavy content and filesystem semantics, REST for
metadata-light work and fast startup.

## Read through a mounted Oneclient

With `mountOneclient: true`, an Oneclient sidecar mounts the space and the SDK
gives you the path to any file by its id. The runtime waits for the mount to be
ready before your handler runs, so you can open files directly, as in the
[mounted checksum handler](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py):

```python
from onedata_lambda_sdk import Job, JobContext, per_job
from onedata_lambda_sdk.oneclient import mounted_file_path

@per_job(max_workers=5)
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    path = mounted_file_path(job.args["file"]["fileId"])
    with open(path, "rb") as f:
        data = f.read()
    ...
```

`mounted_file_path(file_id)` returns `<mount>/.__onedata__file_id__<id>` —
Oneclient exposes every file at this stable id-based path, so you open a file
knowing only its id, without resolving where it sits in the tree. Use
`mount_point()` if you need the mount root itself.

> [!TIP]
> **Source:** `onedata-lambda-sdk/onedata_lambda_sdk/oneclient.py#mounted_file_path`
> and `#mount_point`. Reading the mount point from this one helper keeps your
> lambda agreeing with the mount path the runtime waited on, rather than
> hardcoding `/mnt/onedata`.

Because it is a real filesystem, POSIX operations work directly — including
extended attributes for metadata:

```python
import xattr
xattr.xattr(path).set("checksum.sha256", value.encode())
```

> [!NOTE]
> `xattr` is a third-party package, not part of the standard library — so it must
> be listed in your `pyproject.toml` `dependencies`. The base image installs only
> what you declare; an undeclared import fails at runtime. This is the same rule —
> and the same common porting break — as for `requests` in the REST section below.

## Read through the REST API

With `mountOneclient: false`, there is no filesystem — you call the Oneprovider
data API using the context's `access_token` and `oneprovider_domain`, as in the
[REST checksum handler](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-rest/src/calculate_checksum_rest/handler.py):

```python
import requests

def _file_url(ctx, file_id, subpath):
    return f"https://{ctx.oneprovider_domain}/api/v3/oneprovider/data/{file_id}/{subpath}"

response = requests.get(
    _file_url(ctx, file_id, "content"),
    headers={"x-auth-token": ctx.access_token},
    stream=True,
    verify=_verify_ssl(),
    timeout=120,
)
response.raise_for_status()
for chunk in response.iter_content(chunk_size=10 * 1024**2):
    ...
```

Writing metadata is a `PUT` to the same base URL:

```python
requests.put(
    _file_url(ctx, file_id, "metadata/xattrs"),
    headers={"x-auth-token": ctx.access_token, "content-type": "application/json"},
    json={"checksum.sha256": value},
    verify=_verify_ssl(),
    timeout=60,
)
```

Honor the `VERIFY_SSL_CERTIFICATES` environment variable (verification is on
unless it is set to `"false"`), and read it at call time so tests can flip it:

```python
def _verify_ssl() -> bool:
    return os.environ.get("VERIFY_SSL_CERTIFICATES") != "false"
```

Without a local `stat`, you must request any file attributes you need (`type`,
`name`, …) through the lambda's `argumentSpecs`, then read them off the
`AtmFile` — for example `file["type"] != "REG"` to skip non-regular files.

> [!WARNING]
> **Declare every third-party import.** The
> [v2](../_overview.md#lambda-generations-v2-and-v3) base image shipped `requests`
> globally, so v2 REST lambdas often imported it without listing it. The v3 base
> installs only what your `pyproject.toml` `dependencies` declare — `requests`,
> `xattr`, and anything else outside the standard library. Add the import to
> `dependencies`, or it fails at runtime. This is the most common v2→v3 porting
> break.

> [!TIP]
> **Source:** `ctx.access_token`/`ctx.oneprovider_domain` come from
> `onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext`.

## What you get

A handler that reads content and writes metadata against Onedata — using the
mount helpers for filesystem access, or the provider REST API with the job's own
token — and that fails cleanly per job when a read fails (a transport error
raised as `JobException` becomes that job's `AtmException` entry).

## Next steps

- **Report progress while reading large files** —
  [Streaming logs and stats](streaming-logs-and-stats.md).
- **Test file access without a real mount or provider** —
  [Testing a lambda](testing-a-lambda.md) (point the mount at a temp dir, or mock
  the REST endpoint).
