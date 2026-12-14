"""
Contract tests for the runtime, driven end-to-end through the real `run()` via `run_local`
(dev mode, in-memory request, temp out_dir). Dev mode skips the low-level seams, so they
are tested white-box at the end of this file: the first heartbeat's retries, the
Oneclient mount-wait, the heartbeat sender with its throttle, and the stdout/stderr fd
redirect.
"""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import json
import os
import socket
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from onedata_lambda_sdk import JobException, per_job, runtime
from onedata_lambda_sdk.job import Job, JobContext
from onedata_lambda_sdk.oneclient import ENV_MOUNT_POINT
from onedata_lambda_sdk.runtime import (
    ENV_DEBUG_MODE,
    ENV_DEV_MODE,
    ENV_ONECLIENT_MOUNTED,
    ENV_VERIFY_SSL,
    FIRST_HEARTBEAT_RETRIES,
    HEARTBEAT_RETRY_DELAY_SEC,
    HEARTBEAT_TIMEOUT_SEC,
    _await_oneclient_mount,
    _build_job,
    _deliver_first_heartbeat,
    _FirstHeartbeatError,
    _make_heartbeat_sender,
    _OneclientMountError,
    _redirected_streams,
)
from onedata_lambda_sdk.testing import build_request, run_local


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
        {"severity": "info", "content": {"description": "processed"}},
        {"severity": "info", "content": {"description": "processed"}},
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


def test_batch_handler_calling_sys_exit_still_yields_an_envelope(tmp_path: Path) -> None:
    def handle(jobs: list[Job[Any]], ctx: JobContext[Any]) -> Any:
        sys.exit(3)

    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    assert "SystemExit: 3" in result.envelope["exception"]


def test_buffered_item_that_cannot_be_written_fails_the_batch(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        ctx.result_streamer("stats").stream_item({"x": {1}})  # a set is not JSON
        return job.args["x"]

    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    # The handler returned, but an item it streamed was lost: no success envelope.
    assert "is not JSON serializable" in result.envelope["exception"]


def test_handler_failure_survives_a_drain_that_fails_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def handle(jobs: list[Job[Any]], ctx: JobContext[Any]) -> Any:
        ctx.result_streamer("stats").stream_item({"x": 1})
        raise JobException("the handler's own failure")

    envelope = _run_without_out_dir(handle, tmp_path, monkeypatch)

    # The response reports the handler's failure; the drain's goes to the log.
    assert envelope == {"exception": "the handler's own failure"}
    log = capsys.readouterr().err
    assert "Writing the buffered streams failed too: can't write the stream 'stats'" in log


def test_unexpected_handler_failure_survives_a_drain_that_fails_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def handle(jobs: list[Job[Any]], ctx: JobContext[Any]) -> Any:
        ctx.result_streamer("stats").stream_item({"x": 1})
        raise RuntimeError("the handler's own failure")

    envelope = _run_without_out_dir(handle, tmp_path, monkeypatch)

    assert "RuntimeError: the handler's own failure" in envelope["exception"]


def _run_without_out_dir(
    handle: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    # No `/out`: what a lambda whose schema declares no `filePipe` result gets. Not
    # `run_local`, which reads the streams back from the directory.
    monkeypatch.setenv(ENV_DEV_MODE, "1")
    envelope = runtime.run(
        handle, json.dumps(build_request([{"x": 1}])), out_dir=str(tmp_path / "out")
    )
    sent: dict[str, Any] = json.loads(json.dumps(envelope))
    return sent


def test_reopening_a_stream_in_the_other_mode_fails_the_job(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        ctx.result_streamer("stats")
        ctx.result_streamer("stats", buffered=False)
        return None

    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    [entry] = result.envelope["resultsBatch"]
    assert "'stats' is already open as buffered" in entry["exception"]


def test_one_name_as_a_logger_and_a_result_stream_fails_the_job(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        ctx.logger("logs")
        ctx.result_streamer("logs")
        return None

    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    [entry] = result.envelope["resultsBatch"]
    assert "'logs' is already open as a logger" in entry["exception"]


def test_debug_mode_logs_no_success_for_a_batch_that_the_drain_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        ctx.result_streamer("stats").stream_item({"x": {1}})  # a set is not JSON
        return job.args["x"]

    monkeypatch.setenv(ENV_DEBUG_MODE, "true")
    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    # The handler returned and the drain then failed: the log reports what was sent.
    log = capsys.readouterr().err
    assert "exception" in result.envelope
    assert "Output:" not in log
    assert "Ended request processing" not in log
    assert "Request processing failed" in log


def test_result_that_json_cannot_hold_logs_no_success(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return {"y": float("nan")}

    result = run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    # The bootstrap would refuse the response: the log says so instead of a success.
    log = capsys.readouterr().err
    assert "Out of range float values are not JSON compliant" in result.envelope["exception"]
    assert "Ended request processing" not in log
    assert "Request processing failed with unexpected exception" in log


def test_debug_mode_follows_the_variable_oneprovider_sets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    monkeypatch.setenv("DEBUG_MODE", "true")
    run_local(handle, build_request([{"x": 1}]), out_dir=tmp_path)

    assert ENV_DEBUG_MODE == "DEBUG_MODE"
    assert "Lambda is running in debug mode" in capsys.readouterr().err


def test_debug_mode_logs_the_request_without_the_token_and_the_heartbeat_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"]

    monkeypatch.setenv(ENV_DEBUG_MODE, "true")
    request = build_request(
        [{"x": "an-argument"}],
        space_id="a-space",
        access_token="a-secret-token",
        heartbeat_url="https://oneprovider.test/a-secret-batch/heartbeat",
    )
    run_local(handle, request, out_dir=tmp_path)

    [input_line] = [line for line in capsys.readouterr().err.splitlines() if "Input:" in line]
    assert "a-space" in input_line
    assert "an-argument" in input_line
    assert "a-secret-token" not in input_line
    assert "a-secret-batch" not in input_line


def test_debug_mode_logs_a_malformed_request_as_such(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(ENV_DEBUG_MODE, "true")
    result = run_local(lambda jobs, ctx: [], json.dumps(["not", "a", "request"]), out_dir=tmp_path)

    assert "exception" in result.envelope
    assert "Input: <malformed request>" in capsys.readouterr().err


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

    assert result.streams["logs"] == [{"severity": "warning", "content": {"description": "warn"}}]


def test_accepts_json_string_request(tmp_path: Path) -> None:
    @per_job
    def handle(job: Job[Any], ctx: JobContext[Any]) -> Any:
        return job.args["x"] * 10

    raw = json.dumps(build_request([{"x": 2}]))
    result = run_local(handle, raw, out_dir=tmp_path)

    assert result.envelope == {"resultsBatch": [20]}


# --- the first heartbeat and the mount-wait (white-box) --------------------------------


def test_first_heartbeat_sleeps_only_between_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr(runtime.time, "sleep", sleeps.append)

    with pytest.raises(_FirstHeartbeatError):
        _deliver_first_heartbeat(lambda *, force: False)

    assert len(sleeps) == FIRST_HEARTBEAT_RETRIES - 1


def test_mount_wait_polls_through_a_mount_point_that_is_not_there_yet(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mount_point = tmp_path / "mnt"
    _use_mounted_oneclient(monkeypatch, mount_point)

    def mount(_seconds: float) -> None:
        mount_point.mkdir(exist_ok=True)
        (mount_point / "space").touch()

    monkeypatch.setattr(runtime.time, "sleep", mount)

    _await_oneclient_mount(lambda severity, message: None)  # returns once the space shows up


def test_mount_wait_gives_up_with_the_mount_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_mounted_oneclient(monkeypatch, tmp_path / "never-mounted")
    monkeypatch.setattr(runtime, "MOUNT_POINT_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(runtime, "MOUNT_POINT_POLL_INTERVAL_SEC", 0.01)
    logged: list[str] = []

    with pytest.raises(_OneclientMountError):
        _await_oneclient_mount(lambda severity, message: logged.append(message))

    assert "No such file or directory" in logged[-1]


@pytest.mark.parametrize(("value", "verified"), [(None, True), ("true", True), ("false", False)])
def test_heartbeat_verifies_tls_unless_told_not_to(
    monkeypatch: pytest.MonkeyPatch, value: str | None, verified: bool
) -> None:
    monkeypatch.delenv(ENV_DEV_MODE, raising=False)
    if value is None:
        monkeypatch.delenv(ENV_VERIFY_SSL, raising=False)
    else:
        monkeypatch.setenv(ENV_VERIFY_SSL, value)
    seen: list[bool] = []

    def post(url: str, *, data: Any, timeout: int, verify: bool) -> Any:
        seen.append(verify)
        return SimpleNamespace(ok=True)

    monkeypatch.setattr(runtime.requests, "post", post)
    ctx_wire = build_request([])["ctx"]

    send = _make_heartbeat_sender(ctx_wire, lambda severity, message: None)

    assert send(force=True) is True
    assert seen == [verified]


# --- the heartbeat sender and the redirect (white-box) ---------------------------------


class _Provider:
    """Stands in for Oneprovider's heartbeat endpoint and for the clock."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.posts = 0
        self.ok = True
        self.error: Exception | None = None  # raised by the POST in place of a response
        self.post_takes = 0.0  # how far the clock moves while a POST runs
        self.meanwhile: Callable[[], None] | None = None  # runs once, inside the next POST
        self.now = 1000.0
        monkeypatch.delenv(ENV_DEV_MODE, raising=False)
        monkeypatch.setattr(runtime.requests, "post", self._post)
        monkeypatch.setattr(runtime.time, "monotonic", lambda: self.now)

    def _post(self, url: str, **kwargs: Any) -> Any:
        self.posts += 1
        self.now += self.post_takes
        ok, error = self.ok, self.error  # this POST's outcome, whatever `meanwhile` changes
        if self.meanwhile is not None:
            meanwhile, self.meanwhile = self.meanwhile, None
            meanwhile()
        if error is not None:
            raise error
        return SimpleNamespace(ok=ok, status_code=200 if ok else 503, content=b"")

    def fail(self, how: str) -> None:
        if how == "status":
            self.ok = False
        else:
            self.error = runtime.requests.ConnectionError("refused")

    def recover(self) -> None:
        self.ok = True
        self.error = None

    def sender(self, timeout_seconds: int = 100) -> Any:  # the default: a window of 10 s
        ctx_wire = build_request([], timeout_seconds=timeout_seconds)["ctx"]
        return _make_heartbeat_sender(ctx_wire, lambda severity, message: None)


def test_heartbeat_within_the_window_of_a_delivered_one_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Provider(monkeypatch)
    send = provider.sender()

    assert send() is True
    provider.now += 9
    assert send() is True  # counts as delivered
    assert provider.posts == 1

    provider.now += 2
    assert send() is True
    assert provider.posts == 2


def test_forced_heartbeat_skips_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Provider(monkeypatch)
    send = provider.sender()

    send()
    send(force=True)

    assert provider.posts == 2


@pytest.mark.parametrize("how", ["status", "connection"])
def test_failed_heartbeat_opens_a_retry_window(monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    provider = _Provider(monkeypatch)
    send = provider.sender()

    provider.fail(how)
    assert send() is False
    provider.now += HEARTBEAT_RETRY_DELAY_SEC - 1
    assert send() is False  # within the retry window: nothing sent
    assert provider.posts == 1

    provider.now += 1
    assert send() is False  # tried again
    assert provider.posts == 2

    provider.recover()
    provider.now += HEARTBEAT_RETRY_DELAY_SEC
    assert send() is True
    assert provider.posts == 3


@pytest.mark.parametrize("how", ["status", "connection"])
def test_retry_window_starts_when_the_failed_post_returns(
    monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    provider = _Provider(monkeypatch)
    send = provider.sender()

    provider.fail(how)
    provider.post_takes = HEARTBEAT_TIMEOUT_SEC  # a POST that runs into its timeout
    send()

    assert send() is False  # right after the slow failure: nothing sent
    assert provider.posts == 1


def test_failure_beside_a_delivered_heartbeat_opens_no_retry_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _Provider(monkeypatch)
    send = provider.sender(timeout_seconds=20)  # a window of 2 s, shorter than the retry's

    def other_worker() -> None:  # its heartbeat gets through while the failing POST runs
        provider.recover()
        assert send() is True

    provider.fail("status")
    provider.meanwhile = other_worker
    assert send() is False
    provider.now += 2  # past the delivered heartbeat's window

    assert send() is True
    assert provider.posts == 3


def test_forced_heartbeat_skips_the_retry_window(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Provider(monkeypatch)
    send = provider.sender()

    provider.fail("status")
    send()
    provider.recover()

    assert send(force=True) is True
    assert provider.posts == 2


def test_delivered_heartbeat_closes_the_retry_window(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _Provider(monkeypatch)
    send = provider.sender(timeout_seconds=20)  # a window of 2 s, shorter than the retry's

    provider.fail("status")
    send()
    provider.recover()
    provider.now += 1
    send(force=True)  # delivered, as the first heartbeat's retries are
    provider.now += 2  # past the 2 s window, within the failure's retry window

    assert send() is True
    assert provider.posts == 3


def test_heartbeat_that_cannot_connect_logs_the_cause_without_the_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ENV_DEV_MODE, raising=False)
    with socket.socket() as probe:  # a port that nothing listens on once it closes
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"https://127.0.0.1:{port}/automation/workflow/executions/e/jobs/a-secret-batch/heartbeat"
    ctx_wire = build_request([], heartbeat_url=url)["ctx"]
    logged: list[str] = []

    send = _make_heartbeat_sender(ctx_wire, lambda severity, message: logged.append(message))

    assert send(force=True) is False
    [message] = logged
    assert "Failed to establish a new connection" in message
    assert "<heartbeat URL>" in message
    assert "a-secret-batch" not in message


def test_redirect_sends_both_descriptors_to_the_log_and_puts_them_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "lambda.out"
    monkeypatch.delenv(ENV_DEV_MODE, raising=False)
    monkeypatch.setattr(runtime, "LAMBDA_OUTPUT_LOG", str(log))
    stdout_fd, stderr_fd = sys.stdout.fileno(), sys.stderr.fileno()
    before = _files_behind(stdout_fd, stderr_fd)

    with _redirected_streams():
        os.write(stdout_fd, b"to stdout\n")  # the descriptor itself, as a C extension would
        os.write(stderr_fd, b"to stderr\n")

    assert log.read_text() == "to stdout\nto stderr\n"
    assert _files_behind(stdout_fd, stderr_fd) == before


def test_redirect_is_skipped_in_dev_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "lambda.out"
    monkeypatch.setenv(ENV_DEV_MODE, "1")
    monkeypatch.setattr(runtime, "LAMBDA_OUTPUT_LOG", str(log))
    stdout_fd, stderr_fd = sys.stdout.fileno(), sys.stderr.fileno()
    before = _files_behind(stdout_fd, stderr_fd)

    with _redirected_streams():
        assert _files_behind(stdout_fd, stderr_fd) == before

    assert not log.exists()


def _files_behind(*descriptors: int) -> list[tuple[int, int]]:
    """The file each descriptor points at, as (device, inode)."""
    return [(os.fstat(fd).st_dev, os.fstat(fd).st_ino) for fd in descriptors]


def _use_mounted_oneclient(monkeypatch: pytest.MonkeyPatch, mount_point: Path) -> None:
    monkeypatch.delenv(ENV_DEV_MODE, raising=False)
    monkeypatch.setenv(ENV_ONECLIENT_MOUNTED, "true")
    monkeypatch.setenv(ENV_MOUNT_POINT, str(mount_point))


# --- _build_job (white-box) ----------------------------------------------------------


def test_build_job_strips_meta_and_sets_trace_id() -> None:
    job = _build_job({"x": 1, "y": 2, "__meta": {"traceId": "t-9"}})

    assert job.args == {"x": 1, "y": 2}
    assert job.trace_id == "t-9"


def test_build_job_missing_meta_raises() -> None:
    with pytest.raises(RuntimeError, match="traceId"):
        _build_job({"x": 1})
