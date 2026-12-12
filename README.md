# Onedata Lambda SDK

`onedata-lambda-sdk` is the Python SDK for writing
[Onedata automation lambdas](https://onedata.org/docs/stable/glossary/#lambda-workflows).
A lambda processes the jobs of
[automation workflows](https://onedata.org/docs/stable/glossary/#workflow).
You write one handler function per lambda. The SDK, with the base image it
runs on, does everything between Oneprovider's request and that function.

Onedata's glossary calls the lambda the definition alone, its schema. Here
"lambda" also takes in the handler and the image that runs it.

## Installation

A lambda is a [uv](https://docs.astral.sh/uv/) project that declares the SDK
as a dependency. Add it to your project. The command also locks it in `uv.lock`:

```bash
uv add onedata-lambda-sdk
```

The build of the lambda's image installs the SDK from that lock.

## Example

The handler of a lambda whose schema declares an argument `text` and a result
`length`:

```python
from onedata_lambda_sdk import Job, JobContext, per_job

@per_job
def handle(job: Job[dict], ctx: JobContext[dict]) -> dict:
    return {"length": len(job.args["text"])}
```

The lambda's package registers `handle` as its `onedata.lambda` entry point.

## Documentation

Start with
[Single-lambda repo](https://github.com/onedata/onedata-lambda-sdk/blob/develop/docs/guides/single-lambda-repo.md).
It takes you from an empty directory to a built lambda image. The
[overview](https://github.com/onedata/onedata-lambda-sdk/blob/develop/docs/_overview.md)
explains the model and lists the other guides by goal. Complete lambdas to
copy from, each with its schema and tests, are in
[automation-examples](https://github.com/onedata/automation-examples).

To change the SDK itself, see
[CONTRIBUTING](https://github.com/onedata/onedata-lambda-sdk/blob/develop/CONTRIBUTING.md).

## Compatibility

| The SDK works with | Version |
|---|---|
| Python | 3.12 or newer |
| Oneprovider | `25.0` or newer; an older release may work, without a guarantee |
| [base image](https://github.com/onedata/lambda-base) | `onedata/lambda-base-slim:v3` |

## License

MIT; see
[LICENSE.txt](https://github.com/onedata/onedata-lambda-sdk/blob/develop/LICENSE.txt).
