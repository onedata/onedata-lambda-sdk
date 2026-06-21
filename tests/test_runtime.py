"""
Contract tests for the runtime, driven end-to-end through the real `run()` via `run_local`
(dev mode, in-memory request, temp out_dir). The low-level seams -- real-POST heartbeat
retry/throttle, the Oneclient mount-wait, the stdout/stderr fd redirect -- are covered
separately and intentionally not exercised here.
"""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import json
from pathlib import Path
from typing import Any

import pytest

from onedata_lambda_utils import JobException, per_job
from onedata_lambda_utils.job import Job, JobContext
from onedata_lambda_utils.runtime import _build_job
from onedata_lambda_utils.testing import build_request, run_local


def test_happy_path_envelope_streams_and_logs(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        ctx.result_streamer("stats").stream_item({"x": job.args["x"]})
        ctx.logger("logs").info("processed")
        return {"y": job.args["x"] + 1}

    result = run_local(handle, build_request([{"x": 1}, {"x": 2}]), out_dir=tmp_path)

    assert result.envelope == {"resultsBatch": [{"y": 2}, {"y": 3}]}
    assert result.streams["stats"] == [{"x": 1}, {"x": 2}]
    assert result.streams["logs"] == [
        {"severity": "info", "content": "processed"},
        {"severity": "info", "content": "processed"},
    ]


def test_per_job_exception_lands_inside_results_batch(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        if job.args["x"] == 2:
            raise JobException("nope")
        return job.args["x"]

    result = run_local(handle, build_request([{"x": 1}, {"x": 2}]), out_dir=tmp_path)

    assert result.envelope == {"resultsBatch": [1, {"exception": "nope"}]}


def test_whole_batch_job_exception_is_top_level_envelope(tmp_path: Path) -> None:
    def precondition(ctx: JobContext[Any]) -> None:
        raise JobException("bad config")

    @per_job(precondition=precondition)
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    assert result.envelope == {"exception": "bad config"}


def test_unexpected_batch_exception_yields_traceback_envelope(tmp_path: Path) -> None:
    def handle(jobs: list[Job[Any]], ctx: JobContext[Any]) -> Any:
        raise ValueError("kaboom")

    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    exc = result.envelope["exception"]
    assert "Traceback" in exc
    assert "ValueError: kaboom" in exc


def test_missing_trace_id_is_top_level_exception(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    bad_request = {"ctx": build_request([])["ctx"], "argsBatch": [{"x": 1}]}  # no __meta
    result = run_local(handle, bad_request, out_dir=tmp_path)

    assert "traceId" in result.envelope["exception"]


def test_malformed_json_is_top_level_exception(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    result = run_local(handle, "{not valid json", out_dir=tmp_path)

    assert "exception" in result.envelope


def test_logs_filtered_by_level_through_real_logger(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        log = ctx.logger("logs")
        log.debug("dbg")
        log.warning("warn")
        return None

    result = run_local(handle, build_request([{"x": 1}], log_level="warning"), out_dir=tmp_path)

    assert result.streams["logs"] == [{"severity": "warning", "content": "warn"}]


def test_accepts_json_string_request(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"] * 10

    raw = json.dumps(build_request([{"x": 2}]))
    result = run_local(handle, raw, out_dir=tmp_path)

    assert result.envelope == {"resultsBatch": [20]}


# --- _build_job (white-box) ----------------------------------------------------------


def test_build_job_strips_meta_and_sets_trace_id() -> None:
    job = _build_job({"x": 1, "y": 2, "__meta": {"traceId": "t-9"}})

    assert job.args == {"x": 1, "y": 2}
    assert job.trace_id == "t-9"


def test_build_job_missing_meta_raises() -> None:
    with pytest.raises(RuntimeError, match="traceId"):
        _build_job({"x": 1})
