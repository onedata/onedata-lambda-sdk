---
audience: integrator
source_modules:
  - onedata-lambda-sdk/onedata_lambda_sdk/oneclient.py
  - onedata-lambda-sdk/onedata_lambda_sdk/job.py
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - automation-examples/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py
  - automation-examples/lambdas/calculate-checksum-rest/src/calculate_checksum_rest/handler.py
  - op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl
  - op-worker/src/modules/automation/task/job/atm_run_job_batch_ctx.erl
  - op-worker/src/modules/automation/workflow/atm_workflow_execution_handler.erl
  - op-worker/src/middleware/plugins/automation/atm_workflow_execution_middleware_plugin.erl
  - op-worker/src/modules/fslogic/operations/dataset_req.erl
  - ctool/src/auth/provider_offline_access.erl
source_commits:
  onedata-lambda-sdk: fafbea3
  automation-examples: 5f8803c
  op-worker: fec9793f15
  ctool: 66abeef0
---

# File access

A handler reaches the files of a space in one of two ways: under a mounted
Oneclient, as local files, or over Oneprovider's REST API, with the access
token of its context. The lambda's schema chooses the way. The handler is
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
`attributes` of that argument. `fileId` is requested the same way. Every
named attribute a file can carry is a field of `AtmFile` in
[`types.py`](https://github.com/onedata/onedata-lambda-sdk/blob/develop/onedata_lambda_sdk/types.py).
An extended attribute requested as `xattr.NAME` arrives under that key.
`AtmFile` doesn't type it.

## Choose mounted or REST

<sub>source:
`op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl#add_oneclient_annotations_if_required/2`,
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_await_oneclient_mount`</sub>

The switch is `mountOneclient` in the `dockerExecutionOptions` of the schema.
A mounted lambda can call the REST API as well: the token and the domain are
in every context.

| Aspect | Mounted | REST |
|---|---|---|
| Large content | preferred | slower |
| POSIX operations, such as `stat` or extended attributes | native | through HTTP calls |
| Start of a batch | waits for the mount while it isn't ready, for 120 s at most | no wait |
| Work on metadata alone | more than it needs | preferred |

## Whose rights the lambda has

<sub>source:
`op-worker/src/modules/automation/workflow/atm_workflow_execution_handler.erl#start/3`,
`#repeat/4`, `#resume/2`, `#force_continue/2`,
`op-worker/src/middleware/plugins/automation/atm_workflow_execution_middleware_plugin.erl#authorize/2`,
`ctool/src/auth/provider_offline_access.erl#build_token_caveats/3`,
`op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl#add_oneclient_annotations_if_required/2`,
`op-worker/src/modules/automation/task/job/atm_run_job_batch_ctx.erl#get_access_token/1`,
`op-worker/src/modules/fslogic/operations/dataset_req.erl#cancel_archive_recall/3`</sub>

The lambda acts as the user who scheduled the workflow execution, or who last
resumed it, repeated one of its lane runs, or forced it on. Another member of
the space may do any of those to an execution that isn't theirs, with the
privilege to manage the space's executions. `ctx.user_id` names the user.

The execution doesn't confine the token to its space: the lambda reaches every
file that the user can reach through this Oneprovider. The lambda's token keeps
the caveats of the user's own token that limit the data, the interface, and the
API. Beyond those, the token is valid at this Oneprovider alone.

With `readonly` on in the `dockerExecutionOptions`, the lambda can only read,
mounted or over REST: Oneprovider confines the mount's token and the
context's `access_token` to reading. Three changes still get through:

- the mode of a file that the user owns
- a file's registration over REST, when the user may register files in a
  space on an imported storage
- the cancellation of a recall over REST, when the user may recall archives
  in the space

## Read files under the mount

<sub>source:
`onedata-lambda-sdk/onedata_lambda_sdk/oneclient.py#mounted_file_path`</sub>

With `mountOneclient` on, a Oneclient sidecar mounts the space. The SDK waits
for the mount before it calls the handler. A file opens by its ID alone:

```python
from onedata_lambda_sdk import Job, JobContext, mounted_file_path, per_job

@per_job
def handle(job: Job[JobArgs], ctx: JobContext[TaskConfig]) -> JobResult:
    path = mounted_file_path(job.args["file"]["fileId"])
    with open(path, "rb") as file:
        data = file.read()
    ...
```

`mounted_file_path(file_id)` returns `<mount>/.__onedata__file_id__<id>`, a path
that Oneclient gives every file, wherever the file sits in the tree.
`mount_point()` returns the mount's root. With the default options, the root
holds one directory, the execution's space, named after the space. Use
`mount_point()` instead of a path written into the code: the schema sets where
the mount is (`oneclientMountPoint`).

POSIX operations work on these paths, extended attributes included:

```python
import xattr

xattr.xattr(path).set("checksum.sha256", value.encode())
```

`xattr` is a third-party package: add it with `uv add xattr`, run in the
lambda's directory.

Writing works on the mount too: the
[download lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/download-file-mounted/src/download_file_mounted/handler.py)
creates its files under the mount's root.

A file that can't be opened raises `OSError`. It's reported as a bug, with a
traceback, unless the handler turns it into a `JobException`.

The whole handler:
[the mounted checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-mounted/src/calculate_checksum_mounted/handler.py).

## Read files over REST

<sub>source: `onedata-lambda-sdk/onedata_lambda_sdk/job.py#JobContext`</sub>

With `mountOneclient` off, the handler calls Oneprovider's
[REST API](https://onedata.org/api/latest/oneprovider) with two fields of the
context, `oneprovider_domain` and `access_token`.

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
  fails with the request's message. Without it, the `requests` exception
  counts as a bug, reported with a traceback.
- **`requests`** is a third-party package: add it with `uv add requests`.

Setting metadata is a PUT request under the same base URL:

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

The whole handler, with the content read in chunks:
[the REST checksum lambda](https://github.com/onedata/automation-examples/blob/develop/lambdas/calculate-checksum-rest/src/calculate_checksum_rest/handler.py).

## What you get

A handler that reads files and sets their metadata, through local paths or
through REST calls.

## Next steps

- [Streaming logs and stats](streaming-logs-and-stats.md): report progress
  while a large file is read.
- [Testing a lambda](testing-a-lambda.md): test file access without a mount
  and without Oneprovider.
