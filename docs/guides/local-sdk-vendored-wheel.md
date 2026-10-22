---
audience: maintainer
source_modules:
  - lambda-base/templates/Dockerfile
  - lambda-base/build-lambda
  - onedata-lambda-sdk/pyproject.toml
source_commits:
  lambda-base: 1585b2d
  onedata-lambda-sdk: 49b1b0a
---

# Using a vendored SDK wheel

A lambda image built on an SDK that isn't released yet: the SDK goes into the
lambda's repository as a wheel, because the image build sees nothing outside
that repository.

## When to use this

You changed the SDK, and the change has to be seen in a lambda's image: it
touches what the tests leave out, such as the output redirect or a real
heartbeat. For tests on the host alone, an
[editable path](#iterate-on-the-host-with-an-editable-path) is quicker.

## Prerequisites

- A checkout of `onedata-lambda-sdk` with your change.
- A lambda repository that builds, as
  [Single-lambda repo](single-lambda-repo.md) leaves it.
- uv and Docker.

## Why a wheel, and not a path

<sub>source: `lambda-base/templates/Dockerfile`</sub>

Pointing uv at the checkout, with `{ path = "../onedata-lambda-sdk" }`, works on
the host and fails in `docker build`. The lambda's Dockerfile mounts only the
build context, the repository that holds the lambda, and a sibling checkout is
outside it. A wheel under `vendor/` is inside, so the SDK resolves the same way
on the host and in the image.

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
versions there, and the copy would take them along.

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

`uv.lock` now names the wheel's path as the source of `onedata-lambda-sdk`,
and the image builds with it, as in
[step 7 of Single-lambda repo](single-lambda-repo.md#7-build-the-image).

Leave these changes of `pyproject.toml` and `uv.lock` out of your commits, as
the wheel is: they name a file that git ignores, so a fresh clone fails
`uv sync`. [Step 3](#3-switch-back-to-the-released-sdk) reverts them.

The run of that step is in dev mode, which turns off the redirect, the wait
for a mount and the heartbeat. To see a change of one of those at work, push
the image to `docker.onedata.org`, the team's private registry, and run the
lambda in a workflow of a test deployment:

```bash
docker tag my-lambda:dev docker.onedata.org/my-lambda:dev
docker push docker.onedata.org/my-lambda:dev
```

## 2. Refresh the wheel after a change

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

## 3. Switch back to the released SDK

When the change is released, or the test is done:

1. Delete the `[tool.uv.sources]` entry of `onedata-lambda-sdk`.
2. Delete `vendor/`.
3. Run `uv lock`, then `uv sync`.

The dependency in `dependencies` then resolves from PyPI as before.

## Iterate on the host with an editable path

For host-side tests and `run_local`, an editable source saves the rebuild:
every edit of the SDK takes effect at once.

```toml
[tool.uv.sources]
onedata-lambda-sdk = { path = "../onedata-lambda-sdk", editable = true }
```

`docker build` fails with this source, for the reason above. Switch to the
wheel before you build an image.

## In a uv workspace

A [workspace](shared-code-uv-workspace.md) vendors the wheel once: `vendor/`
and the `[tool.uv.sources]` entry are in the root, for every member. The
refresh is the same, run in the root.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `uv sync` fails with a hash mismatch after a refresh | lock with `--refresh-package onedata-lambda-sdk`, as in step 2, and sync again |
| `docker build` can't find the SDK | an editable source is still in place: switch to the vendored wheel and lock again |
| uv can't find the wheel under `vendor/` | the SDK's version changed and the wheel's name with it: point `[tool.uv.sources]` at the new file and lock again |
| the image runs the SDK without your change | the vendored wheel is the old one: refresh it, as in step 2, and rebuild the image |
