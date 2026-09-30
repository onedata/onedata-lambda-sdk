---
audience: integrator
source_modules:
  - automation-examples/pyproject.toml
  - lambda-base/templates/Dockerfile
  - onedata-lambda-sdk/pyproject.toml
source_commits:
  automation-examples: 1a21949
  lambda-base: 428785a
  onedata-lambda-sdk: cf25bcd
---

# Using a vendored SDK wheel

You sometimes need to build a lambda against a *locally changed* SDK — for
example, to test an SDK fix in a real lambda before that fix is released. The way
to do it is to vendor the SDK as a wheel inside the lambda's build context.

## When to use this

- You are changing the SDK and want a lambda to build against your local copy.
- You are validating an SDK fix in a lambda before that fix ships to PyPI.
- You need the same SDK version to resolve **identically on your host and inside
  `docker build`** — which an editable path cannot guarantee (see below).

> [!NOTE]
> **Prerequisites.** A working lambda repo ([Single-lambda repo](single-lambda-repo.md))
> or workspace ([Shared code in a uv workspace](shared-code-uv-workspace.md)),
> `uv`, and a local checkout of `onedata-lambda-sdk` to build the wheel from.

## Why a wheel, and not a path

The obvious move — point `uv` at your local SDK checkout with
`{ path = "../onedata-lambda-sdk" }` — fails at image build time. The canonical
Dockerfile bind-mounts **only the build context** (`source=.` → `/build`), so
anything outside the lambda's own directory is invisible during `docker build`. A
sibling `../onedata-lambda-sdk` is outside that context.

```mermaid
graph TB
    subgraph Host["💻 Host filesystem"]
        SDK["🧰 onedata-lambda-sdk/<br/>(SDK checkout)"]

        subgraph Ctx["🐳 docker build context = my-lambda/ only"]
            Proj["📄 pyproject.toml<br/>[tool.uv.sources]"]
            Wheel["📦 vendor/...whl"]
        end
    end

    Proj -->|"path = vendor/...whl ✅ resolves"| Wheel
    Proj -.->|"path = ../onedata-lambda-sdk ❌ outside context"| SDK

    classDef ours fill:#4ECDC4,stroke:#0B7285,color:#000
    classDef data fill:#E6E6FA,stroke:#5B4B8A,color:#000
    class SDK ours
    class Proj,Wheel data
    style Ctx fill:#EAFBF9,stroke:#0B7285,color:#000,stroke-dasharray: 6 4
    style Host fill:#F8F9FA,stroke:#868E96,color:#000
```

A wheel placed under `vendor/` *inside* the lambda directory is part of the
context, so `uv sync` resolves it the same way on your host and in the image —
and it mirrors what the eventual PyPI install will do.

> [!TIP]
> **Source:** the bind-mount is in the
> [examples Dockerfile](https://github.com/onedata/automation-examples/blob/develop/Dockerfile),
> copied from `lambda-base/templates/Dockerfile` (the
> `--mount=type=bind,source=.,target=/build` line).

## Step 1 — Vendor the wheel

Build a wheel from your SDK checkout and drop it into the lambda's `vendor/`
directory:

```bash
cd /path/to/onedata-lambda-sdk
uv build --wheel                       # produces dist/onedata_lambda_sdk-1.0.0-py3-none-any.whl
mkdir -p /path/to/my-lambda/vendor
cp dist/onedata_lambda_sdk-*.whl /path/to/my-lambda/vendor/
```

Then point `[tool.uv.sources]` at the wheel, keeping the normal version
constraint in `dependencies`:

```toml
[project]
dependencies = ["onedata-lambda-sdk>=1.0"]

[tool.uv.sources]
onedata-lambda-sdk = { path = "vendor/onedata_lambda_sdk-1.0.0-py3-none-any.whl" }
```

The `>=1.0` constraint is what resolves from PyPI once you remove the source, so
leave it untouched — only the `[tool.uv.sources]` line is temporary.

```bash
uv lock && uv sync
```

You should see `uv` resolve `onedata-lambda-sdk` from the local wheel path.

## Step 2 — Refresh after changing the SDK

Each time you change the SDK, rebuild the wheel and relock. Doing it by hand is
three commands — most repos wrap them in a `make vendor-sdk` target:

```bash
rm -f vendor/onedata_lambda_sdk-*.whl
( cd /path/to/onedata-lambda-sdk && uv build --wheel )
cp /path/to/onedata-lambda-sdk/dist/onedata_lambda_sdk-*.whl vendor/
uv lock --refresh-package onedata-lambda-sdk
```

> [!WARNING]
> The `--refresh-package onedata-lambda-sdk` is **not optional** when the
> version number is unchanged. The lockfile records the wheel by path with a
> content hash; a plain `uv lock` keeps the cached hash, and the next `uv sync`
> then fails with a hash mismatch against your freshly rebuilt wheel.
> `--refresh-package` forces `uv` to re-hash it.

> [!TIP]
> **Source:** the `vendor-sdk` target in `lambda-test/Makefile` automates exactly
> these steps.

## The editable escape hatch

For fast local iteration *without Docker* — running tests or `run_local` against
the SDK as you edit it — you can temporarily swap the wheel for an editable path:

```toml
[tool.uv.sources]
onedata-lambda-sdk = { path = "../onedata-lambda-sdk", editable = true }
```

SDK edits then take effect with no rebuild. The trade-off is exactly the one from
"Why a wheel": `docker build` will fail because the path is outside the build
context. Switch back to the wheel before building an image.

> [!TIP]
> Use editable while iterating on SDK code with host-side tests; switch to the
> wheel whenever you need to build or smoke-test the actual image.

## In a uv workspace

A [workspace](shared-code-uv-workspace.md) vendors the SDK **once** at the root:
a single `vendor/…whl` and one `[tool.uv.sources]` entry in the root
`pyproject.toml`, shared by every member. Refresh is the same — rebuild the wheel
into the root `vendor/`, then `uv lock --refresh-package onedata-lambda-sdk`
at the root.

The [examples workspace configuration](https://github.com/onedata/automation-examples/blob/develop/pyproject.toml)
shows the root `[tool.uv.sources]` table where a workspace-wide SDK override
belongs.

## Switch back to the released SDK

Vendoring is temporary scaffolding — drop it once you no longer need the local
build (your fix has shipped, or you are done testing):

1. Delete the `[tool.uv.sources]` entry for `onedata-lambda-sdk`.
2. Delete the `vendor/` directory and the wheel.
3. Run `uv lock` — the existing `onedata-lambda-sdk>=1.0` constraint now
   resolves from PyPI, unchanged.

Nothing else moves: `dependencies` already named the package and version.

## Troubleshooting

- **`uv sync` fails with a hash mismatch after a refresh** — you reran `uv lock`
  without `--refresh-package onedata-lambda-sdk`. Rerun it with that flag, then
  `uv sync` again.
- **`docker build` cannot find the SDK** — you left an editable
  `{ path = "../onedata-lambda-sdk" }` source in place. Switch back to the
  vendored wheel and relock before building.
- **The lambda installs a stale SDK in the image** — the `vendor/` wheel was not
  rebuilt. Run the refresh in step 2 so the new wheel is in the build context.
