"""Tests for the test helpers themselves: recording context and run_local plumbing."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import os
from pathlib import Path
from typing import Any

import pytest

from onedata_lambda_utils import per_job
from onedata_lambda_utils.job import Job, JobContext
from onedata_lambda_utils.runtime import ENV_DEV_MODE
from onedata_lambda_utils.testing import (
    build_job_context,
    build_jobs,
    build_request,
    run_local,
)


def test_build_jobs_assigns_sequential_trace_ids() -> None:
    jobs = build_jobs([{"x": 1}, {"x": 2}])

    assert [job.trace_id for job in jobs] == ["test-0", "test-1"]
    assert [job.args for job in jobs] == [{"x": 1}, {"x": 2}]


def test_recorded_context_captures_heartbeats_streams_logs() -> None:
    rc = build_job_context(config={"k": "v"})
    ctx = rc.context

    ctx.heartbeat()
    ctx.heartbeat()
    ctx.result_streamer("stats").stream_item({"a": 1})
    ctx.logger("logs").info("hi")

    assert rc.heartbeats == 2
    assert rc.streams["stats"] == [{"a": 1}]
    assert rc.logs["logs"] == [{"severity": "info", "content": "hi"}]
    assert ctx.config == {"k": "v"}


def test_recording_logger_captures_all_levels_unfiltered() -> None:
    # log_level would drop debug in production, but the recording logger keeps everything.
    rc = build_job_context(log_level="error")
    log = rc.context.logger("logs")

    log.debug("d")
    log.error("e")

    assert rc.logs["logs"] == [
        {"severity": "debug", "content": "d"},
        {"severity": "error", "content": "e"},
    ]


def test_recording_streamer_captures_batched_items() -> None:
    rc = build_job_context()

    rc.context.result_streamer("s").stream_items([{"a": 1}, {"a": 2}])

    assert rc.streams["s"] == [{"a": 1}, {"a": 2}]


def test_streamer_and_logger_are_shared_per_name() -> None:
    rc = build_job_context()

    assert rc.context.result_streamer("s") is rc.context.result_streamer("s")
    assert rc.context.logger("logs") is rc.context.logger("logs")


def test_build_request_injects_meta_trace_ids() -> None:
    request = build_request([{"x": 1}, {"x": 2}], config={"c": 1})

    assert request["argsBatch"] == [
        {"x": 1, "__meta": {"traceId": "test-0"}},
        {"x": 2, "__meta": {"traceId": "test-1"}},
    ]
    assert request["ctx"]["config"] == {"c": 1}
    assert request["ctx"]["logLevel"] == "info"


def test_run_local_unsets_dev_mode_when_absent_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv(ENV_DEV_MODE, raising=False)

    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    assert ENV_DEV_MODE not in os.environ


def test_run_local_restores_prior_dev_mode_value(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(ENV_DEV_MODE, "preexisting")

    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    assert os.environ[ENV_DEV_MODE] == "preexisting"


def test_run_local_ignores_non_files_in_out_dir(tmp_path: Path) -> None:
    (tmp_path / "subdir").mkdir()  # a directory in out_dir must be skipped by _read_streams

    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        ctx.result_streamer("s").stream_item({"x": 1})
        return None

    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    assert "subdir" not in result.streams
    assert result.streams["s"] == [{"x": 1}]
