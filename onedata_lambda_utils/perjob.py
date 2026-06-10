"""
The per-job handler adapter: `@per_job`.

Lets a handler be written in the natural per-job style -- `handle(job, ctx) -> result`
-- and adapts it into the batch-level handler `run()` calls, so the runtime stays
agnostic about the style used. Sibling of `runtime.run` (the batch entry point).
"""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2022-2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import functools
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from .job import AtmJob, AtmJobContext
from .types import AtmException

# A per-job handler: one job in, one result out.
PerJobHandler = Callable[[AtmJob[Any], AtmJobContext[Any]], Any]
# A batch-level handler (what the runtime calls).
BatchHandler = Callable[[list[AtmJob[Any]], AtmJobContext[Any]], list[Any]]


def per_job(handle: PerJobHandler | None = None, *, max_workers: int = 1) -> Any:
    """
    Adapt a per-job `handle(job, ctx) -> result` into the batch handler `run()` calls.

    The SDK owns the batch loop: it runs each job, turns a per-job exception into an
    `AtmException` entry (so one bad job fails only itself), assembles results in input
    order, and heartbeats as each job completes. Sequential by default; `max_workers > 1`
    runs jobs on a thread pool (the context services are thread-safe). Usable bare
    (`@per_job`) or parameterized (`@per_job(max_workers=4)`).
    """

    def decorate(handle_one: PerJobHandler) -> BatchHandler:
        # Copy name/qualname/doc/module so tracebacks and introspection point at the
        # user's handler -- but NOT __annotations__: run_batch has the batch signature
        # (jobs, ctx), which differs from handle_one's per-job (job, ctx).
        @functools.wraps(
            handle_one,
            assigned=("__module__", "__name__", "__qualname__", "__doc__"),
        )
        def run_batch(jobs: list[AtmJob[Any]], ctx: AtmJobContext[Any]) -> list[Any]:
            if max_workers <= 1:
                return _run_sequential(handle_one, jobs, ctx)
            return _run_parallel(handle_one, jobs, ctx, max_workers)

        return run_batch

    # Support both bare `@per_job` and parameterized `@per_job(max_workers=N)`.
    if handle is not None:
        return decorate(handle)

    return decorate


def _run_sequential(
    handle_one: PerJobHandler, jobs: list[AtmJob[Any]], ctx: AtmJobContext[Any]
) -> list[Any]:
    results = []
    for job in jobs:
        results.append(_run_one(handle_one, job, ctx))
        ctx.heartbeat()
    return results


def _run_parallel(
    handle_one: PerJobHandler,
    jobs: list[AtmJob[Any]],
    ctx: AtmJobContext[Any],
    max_workers: int,
) -> list[Any]:
    results: list[Any] = [None] * len(jobs)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_index = {
            executor.submit(_run_one, handle_one, job, ctx): index for index, job in enumerate(jobs)
        }
        for future in as_completed(future_to_index):
            index = future_to_index[future]
            results[index] = future.result()  # _run_one never raises
            ctx.heartbeat()
    return results


def _run_one(handle_one: PerJobHandler, job: AtmJob[Any], ctx: AtmJobContext[Any]) -> Any:
    try:
        return handle_one(job, ctx)
    except Exception:
        return AtmException(exception=traceback.format_exc())
