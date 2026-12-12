---
audience: maintainer
source_modules:
  - lambda-base/templates/Dockerfile
  - lambda-base/build-lambda
  - onedata-lambda-sdk/pyproject.toml
  - onedata-lambda-sdk/onedata_lambda_sdk/runtime.py
  - op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl
source_commits:
  lambda-base: 12d0556
  onedata-lambda-sdk: fafbea3
  op-worker: aae1b2f347
---

# Using a vendored SDK wheel

A lambda image built on an SDK that isn't released yet: the SDK goes into the
lambda's repository as a wheel, because the image build sees nothing outside
that repository.

## When to use this

Your change to the SDK has to be seen in a lambda's image: it touches what
the tests leave out, such as the output redirect or a real
heartbeat. For tests on the host alone, an
[editable path](#iterate-on-the-host-with-an-editable-path) is quicker.

## Prerequisites

- A checkout of `onedata-lambda-sdk` with your change.
- A lambda repository that builds, as
  [Single-lambda repo](single-lambda-repo.md) leaves it.
- uv and Docker.

## 1. Vendor the wheel

Build the wheel in the SDK's checkout and copy it into the lambda's
repository:

```bash
cd /path/to/onedata-lambda-sdk
rm -rf dist
uv build --wheel
mkdir -p /path/to/my-lambda/vendor
cp dist/onedata_lambda_sdk-*.whl /path/to/my-lambda/vendor/
```

`dist/` is emptied first, because `uv build` leaves the wheels of earlier
versions there. The copy would take them along.

Add `vendor/` to the lambda repository's `.gitignore`: the wheel is for local
development and is never committed. The image build still sees it, because
Docker takes what to leave out of the build context from `.dockerignore`, not
from `.gitignore`.

In the lambda's `pyproject.toml`, point uv at the file, whose name carries the
SDK's version, and leave `dependencies` as it is:

```toml
[tool.uv.sources]
onedata-lambda-sdk = { path = "vendor/onedata_lambda_sdk-1.1.0-py3-none-any.whl" }
```

```bash
uv lock
uv sync
```

`uv.lock` now names the wheel's path as the source of `onedata-lambda-sdk`.
The image builds with it, as in
[step 7 of Single-lambda repo](single-lambda-repo.md#7-build-the-image).

Leave these changes of `pyproject.toml` and `uv.lock` out of your commits, as
the wheel is. They name a file that git ignores: a fresh clone would fail
`uv sync`. [Step 4](#4-switch-back-to-the-released-sdk) reverts them.

## 2. Run the image in a deployment

<sub>source:
`op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl#log_function_registering/2`,
`op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl#abort/2`,
`op-worker/src/modules/automation/task/executor/platforms/openfaas/atm_openfaas_task_executor.erl#teardown/2`,
`onedata-lambda-sdk/onedata_lambda_sdk/runtime.py#_deliver_first_heartbeat`</sub>

Step 7 of Single-lambda repo runs the image in
[dev mode](../internals/runtime-and-lifecycle.md#dev-mode-and-debug-mode).
Dev mode skips the heartbeats and the wait for the mount: they need a
deployment. It also leaves the output where it is. To see your change at
work, push the image to a registry that a test deployment pulls from, such as
`docker.onedata.org`, the team's private one:

```bash
docker tag my-lambda:dev REGISTRY/my-lambda:dev
docker push REGISTRY/my-lambda:dev
```

Then add a revision of the lambda that names `REGISTRY/my-lambda:dev`, and
run it in a workflow of that deployment.

The runtime's log, with your handler's output, is in `/tmp/lambda.out` in the
function's container. `kubectl logs` shows only the lines of the watchdog that
starts the runtime. The task's audit log names the function, in its entry
"Registering docker '…' as function '…'". The function's deployment and its
container carry that name:

```bash
kubectl exec deploy/FUNCTION -c FUNCTION -- cat /tmp/lambda.out
```

Add `-n` with the namespace of the functions, where it isn't kubectl's default.

Oneprovider removes the function, and the log with it, when the lane run of
its task stops. By default it does so sooner, as soon as the task stops for a
reason other than a pause. Two options of `op_worker` keep the function and
add to its log. In a deployment made with onenv, they go into the
Oneprovider's overlay in the environment file:

```yaml
oneprovider-1:
  workerOverlayConfig: |-
    [{op_worker, [
      {atm_openfaas_function_removal_strategy, never},
      {openfaas_function_debug_mode, true}
    ]}].
```

| `atm_openfaas_function_removal_strategy` | The functions it removes |
|---|---|
| `always`, the default | all |
| `upon_success` | those of tasks that finished or were skipped |
| `never` | none |

`openfaas_function_debug_mode` makes the runtime log the request. It logs the
response too, unless the batch fails as a whole; see [debug mode](../internals/runtime-and-lifecycle.md#dev-mode-and-debug-mode).

Each delivered heartbeat logs `Heartbeat sent`. The first comes after
`Sending first heartbeat`. A first heartbeat that doesn't get through logs a
warning at each of its 10 attempts, 5 s apart, and then the request fails.
When each attempt fails at once, as on a certificate that fails verification,
the request fails after about 45 s; see
[heartbeats](../internals/runtime-and-lifecycle.md#heartbeats-step-4).

After [step 3](#3-refresh-the-wheel-after-a-change), rebuild the image and push
it under the same tag. The next execution runs it. Every lane run creates new
functions for its tasks. Their pods pull the tag again: OpenFaaS starts them
with the image pull policy `Always`. That's the default of the value
`openfaas.functions.imagePullPolicy` in Onedata's `oneprovider` chart.

## 3. Refresh the wheel after a change

After each change of the SDK, rebuild the wheel, replace the vendored one, and
lock again. In the lambda's repository:

```bash
rm -f vendor/onedata_lambda_sdk-*.whl
( cd /path/to/onedata-lambda-sdk && rm -rf dist && uv build --wheel )
cp /path/to/onedata-lambda-sdk/dist/onedata_lambda_sdk-*.whl vendor/
uv lock --refresh-package onedata-lambda-sdk
uv sync
```

When the change includes the SDK's version number, the wheel's name changes
with it: point `[tool.uv.sources]` at the new file before you lock.

`--refresh-package` makes uv hash the new wheel: while the version number is
the same, a plain `uv lock` keeps the hash of the old one.

## 4. Switch back to the released SDK

When the change is released, or the test is done:

1. Delete the `[tool.uv.sources]` entry of `onedata-lambda-sdk`.
2. Delete `vendor/`.
3. Run `uv lock`, then `uv sync`.

The dependency in `dependencies` then resolves from PyPI as before.

## Iterate on the host with an editable path

<sub>source: `lambda-base/templates/Dockerfile`</sub>

For host-side tests and `run_local`, an editable source saves the rebuild:
every edit of the SDK takes effect at once.

```toml
[tool.uv.sources]
onedata-lambda-sdk = { path = "../onedata-lambda-sdk", editable = true }
```

`docker build` fails with this source: the lambda's Dockerfile mounts only
the build context (the repository that holds the lambda). A sibling checkout
is outside it. Switch to the wheel before you build an image.

## In a uv workspace

A [workspace](shared-code-uv-workspace.md) vendors the wheel once: `vendor/`
and the `[tool.uv.sources]` entry are in the root, for every member. The
refresh is the same, run in the root.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `uv sync` fails with a hash mismatch after a refresh | lock with `--refresh-package onedata-lambda-sdk`, as in step 3, and sync again |
| `docker build` can't find the SDK | an editable source is still in place: switch to the vendored wheel and lock again |
| uv can't find the wheel under `vendor/` | the SDK's version changed and the wheel's name with it: point `[tool.uv.sources]` at the new file and lock again |
| the image runs the SDK without your change | the vendored wheel is the old one: refresh it, as in step 3, and rebuild the image |
