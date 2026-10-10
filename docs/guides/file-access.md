---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/oneclient.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - automation-examples/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py
  - automation-examples/lambdas/calculate-checksum-rest/src/calculate_checksum_rest/handler.py
  - op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl
  - op-worker/src/modules/automation/workflow/auth/atm_workflow_execution_auth.erl
  - ctool/src/auth/provider_offline_access.erl
source_commits:
  onedata-lambda-sdk: a1cea65
  automation-examples: 5db97ec
  op-worker: 0e0f7f6579
  ctool: c77f36bf97
---

# File access

A handler reaches the files of a space in one of two ways: under a mounted
Oneclient, as local files, or over Oneprovider's REST API, with the access
token of its context. The lambda's schema chooses the way, and the handler is
written for the one it gets.

## When to use this

- The handler reads the content of files, or reads and sets their metadata.
- You are choosing between a mounted lambda and a REST one.

## Prerequisites

A handler, as in [Writing a handler](writing-a-handler.md), and the right to
edit the lambda's schema.

## What a file argument holds

An argument of the data type `file` arrives as an `AtmFile`, a dict that
carries the attributes its entry in the schema requests, and no others. A
handler that reads `job.args["file"]["type"]` needs `type` among the
`attributes` of that argument; `fileId` is requested the same way. Every
attribute a file can carry is a field of `AtmFile` in
[`types.py`](https://github.com/onedata/onedata-lambda-sdk/blob/develop/onedata_lambda_sdk/types.py).

## Choose mounted or REST

The switch is `mountOneclient` in the `dockerExecutionOptions` of the schema.
A mounted lambda can call the REST API as well: the token and the domain are
in every context.

| | Mounted | REST |
|---|---|---|
| Large content | preferred | slower |
| POSIX operations, such as `stat` or extended attributes | native | through HTTP calls |
| Start of a batch | waits for the mount while it isn't ready, for 120 s at most | no wait |
| Work on metadata alone | more than it needs | preferred |

With `readonly` on in the same options, the lambda can only read, whichever way
it takes: Oneprovider confines the mount's token and the context's
`access_token` to reading.

Either way the lambda acts as the user who scheduled the workflow execution.
Its token isn't confined to the execution's space: the lambda reaches every
file that the user can reach through this Oneprovider. The token is valid at
this Oneprovider alone.

<sub>source:
`op-worker/src/modules/automation/workflow/auth/atm_workflow_execution_auth.erl`,
`ctool/src/auth/provider_offline_access.erl#build_token_caveats`</sub>

## Read files under the mount

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/oneclient.py#mounted_file_path`</sub>

With `mountOneclient` on, a Oneclient sidecar mounts the space, and the SDK
waits for the mount before it calls the handler. A file opens by its ID alone:

```python
from onedata_lambda_sdk import Job, JobContext, mounted_file_path, per_job

@per_job
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    path = mounted_file_path(job.args["file"]["fileId"])
    with open(path, "rb") as file:
        data = file.read()
    ...
```

`mounted_file_path(file_id)` returns `<mount>/.__onedata__file_id__<id>`, a
path that Oneclient gives every file, wherever the file sits in the tree.
`mount_point()` returns the mount's root; use it instead of a path written
into the code, because the schema sets where the mount is
(`oneclientMountPoint`).

POSIX operations work on these paths, extended attributes included:

```python
import xattr

xattr.xattr(path).set("checksum.sha256", value.encode())
```

`xattr` is a third-party package: add it with `uv add xattr`, run in the
lambda's directory.

Under the mount's root is a directory for each space, named after the space.
Writing works on the mount too: the
[download lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/download-file-mounted/src/download_file_mounted/handler.py)
creates its files under the mount's root.

A file that can't be opened raises `OSError`, which is reported as a bug, with
a traceback, unless the handler turns it into a `JobException`.

The whole handler:
[the mounted checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py).

## Read files over REST

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext`</sub>

With `mountOneclient` off, the handler calls Oneprovider's
[REST API](https://onedata.org/api/latest/oneprovider), by hand or through
Onedata's Python client for it. By hand, it takes two fields of the context,
`oneprovider_domain` and `access_token`:

```python
import os

import requests

from onedata_lambda_sdk import JobContext, JobException

def file_url(ctx: JobContext[TaskConfig], file_id: str, subpath: str) -> str:
    return f"https://{ctx.oneprovider_domain}/api/v3/oneprovider/data/{file_id}/{subpath}"

def verify_ssl() -> bool:
    return os.environ.get("VERIFY_SSL_CERTIFICATES") != "false"

def read_content(ctx: JobContext[TaskConfig], file_id: str) -> bytes:
    try:
        response = requests.get(
            file_url(ctx, file_id, "content"),
            headers={"x-auth-token": ctx.access_token},
            verify=verify_ssl(),
            timeout=120,
        )
        response.raise_for_status()
    except requests.RequestException as ex:
        raise JobException(f"REST request failed: {ex}") from ex
    return response.content
```

- **`VERIFY_SSL_CERTIFICATES`** is set by Oneprovider in the lambda's
  environment, to `"false"` when its administrator turned the verification
  of certificates off. Pass it on to `verify`, as above.
- **The `except` turns a failed request into a `JobException`.** The job then
  fails with the request's message; without it, the `requests` exception
  counts as a bug and is reported with a traceback.
- **`requests`** is a third-party package: add it with `uv add requests`.

> [!NOTE]
> The `v3` in the URL belongs to the path of Oneprovider's REST API. It's
> **unrelated** to the `v3` tag of the base image.

Setting metadata is a `PUT` under the same base URL:

```python
response = requests.put(
    file_url(ctx, file_id, "metadata/xattrs"),
    headers={"x-auth-token": ctx.access_token, "content-type": "application/json"},
    json={"checksum.sha256": value},
    verify=verify_ssl(),
    timeout=60,
)
response.raise_for_status()
```

It goes into a `try`, like the one in `read_content`.

The whole handler, which reads the content in chunks:
[the REST checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-rest/src/calculate_checksum_rest/handler.py).

The client,
[`onedatafilerestclient`](https://pypi.org/project/onedatafilerestclient/),
is added like any other dependency, and takes Onezone's domain and the token:

```python
from onedatafilerestclient import OnedataFileRESTClient

client = OnedataFileRESTClient(ctx.onezone_domain, ctx.access_token)
```

Its methods are in
[its README](https://github.com/onedata/onedatafilerestclient/blob/develop/README.md).

## What you get

A handler that reads files and sets their metadata, through local paths or
through REST calls.

## Next steps

- [Streaming logs and stats](streaming-logs-and-stats.md): report progress
  while a large file is read.
- [Testing a lambda](testing-a-lambda.md): test file access without a mount
  and without Oneprovider.
