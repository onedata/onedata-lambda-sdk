"""Unit tests for the `@per_job` adapter: ordering, parallelism, error mapping, precondition."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import sys
import time
from typing import Any

import pytest

from onedata_lambda_sdk import DEFAULT_MAX_WORKERS, JobException, per_job
from onedata_lambda_sdk.job import Job, JobContext
from onedata_lambda_sdk.testing import build_job_context, build_jobs


def test_bare_decorator_runs_each_job_in_order() -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return {"doubled": job.args["x"] * 2}

    rc = build_job_context()
    results = handle(build_jobs([{"x": 1}, {"x": 2}, {"x": 3}]), rc.context)

    assert results == [{"doubled": 2}, {"doubled": 4}, {"doubled": 6}]


def test_sequential_heartbeats_once_per_job() -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    rc = build_job_context()
    handle(build_jobs([{"x": 1}, {"x": 2}]), rc.context)

    assert rc.heartbeats == 2


def test_empty_batch_returns_empty() -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    rc = build_job_context()
    assert handle(build_jobs([]), rc.context) == []
    assert rc.heartbeats == 0


def test_parallel_preserves_input_order() -> None:
    @per_job(max_workers=4)
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        # Earlier-index jobs sleep longer, so they finish last -- yet results stay ordered.
        time.sleep((5 - job.args["x"]) * 0.01)
        return job.args["x"]

    rc = build_job_context()
    results = handle(build_jobs([{"x": 1}, {"x": 2}, {"x": 3}, {"x": 4}]), rc.context)

    assert results == [1, 2, 3, 4]
    assert rc.heartbeats == 4


def test_default_max_workers_runs_the_batch() -> None:
    @per_job(max_workers=DEFAULT_MAX_WORKERS)
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    rc = build_job_context()
    results = handle(build_jobs([{"x": i} for i in range(5)]), rc.context)

    assert results == [0, 1, 2, 3, 4]


def test_job_exception_becomes_message_only_atm_exception() -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        if job.args["x"] == 2:
            raise JobException("bad input")
        return job.args["x"]

    rc = build_job_context()
    results = handle(build_jobs([{"x": 1}, {"x": 2}, {"x": 3}]), rc.context)

    # One bad job fails only itself; siblings still produce results, order preserved.
    assert results[0] == 1
    assert results[2] == 3
    assert results[1] == {"exception": "bad input"}  # AtmException, message only


def test_unexpected_exception_becomes_traceback_atm_exception() -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        raise ValueError("boom")

    rc = build_job_context()
    results = handle(build_jobs([{"x": 1}]), rc.context)

    exc = results[0]["exception"]
    assert "Traceback" in exc
    assert "ValueError: boom" in exc


@pytest.mark.parametrize("max_workers", [1, 4])
def test_job_calling_sys_exit_fails_only_itself(max_workers: int) -> None:
    @per_job(max_workers=max_workers)
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        if job.args["x"] == 2:
            sys.exit(3)
        return job.args["x"]

    rc = build_job_context()
    results = handle(build_jobs([{"x": 1}, {"x": 2}, {"x": 3}]), rc.context)

    assert results[0] == 1
    assert results[2] == 3
    assert "SystemExit: 3" in results[1]["exception"]


def test_precondition_runs_once_before_any_job() -> None:
    calls: list[Any] = []

    def precondition(ctx: JobContext[Any]) -> None:
        calls.append("pre")

    @per_job(precondition=precondition)
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        calls.append(("job", job.args["x"]))
        return job.args["x"]

    rc = build_job_context()
    handle(build_jobs([{"x": 1}, {"x": 2}]), rc.context)

    assert calls == ["pre", ("job", 1), ("job", 2)]


def test_precondition_job_exception_propagates() -> None:
    def precondition(ctx: JobContext[Any]) -> None:
        raise JobException("bad config")

    @per_job(precondition=precondition)
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    rc = build_job_context()
    # Propagates out of the batch handler (run() turns it into a top-level exception).
    with pytest.raises(JobException, match="bad config"):
        handle(build_jobs([{"x": 1}]), rc.context)


def test_wraps_copies_name_and_doc_but_not_annotations() -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        """my docstring"""
        return None

    assert handle.__name__ == "handle"
    assert handle.__doc__ == "my docstring"
    # Annotations are the batch signature's, NOT copied from the per-job handler.
    assert "jobs" in handle.__annotations__
    assert "job" not in handle.__annotations__
