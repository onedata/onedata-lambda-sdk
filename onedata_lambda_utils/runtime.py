"""
The lambda runtime contract: `run()` -- the single entry point the base image's
bootstrap calls (`from onedata_lambda_utils import run; run(handler, raw)`).

The logic is migrated from the v2 base `index.py` (which ran as a fresh process per
request); here it lives in the SDK and is driven in-process. The `@per_job` adapter that
produces a batch handler for `run()` lives in `perjob`.
"""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2022-2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import json
import os
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

import requests

from .job import Job, JobContext, JobException
from .logging import DEFAULT_LOG_LEVEL, Logger
from .oneclient import ENV_MOUNT_POINT
from .streaming import ResultStreamer, StreamFlusher
from .types import LogLevel


# --- Environment contract --------------------------------------------------------------
# Every environment variable this module reads, named in one place so the runtime's
# dependency on the environment is visible at a glance. Read via `_get_env` at call time
# (not import time) so tests and dev-mode can set them per run.
ENV_VERIFY_SSL = "VERIFY_SSL_CERTIFICATES"
ENV_DEBUG_MODE = "OPENFAAS_FUNCTION_DEBUG_MODE"
ENV_ONECLIENT_MOUNTED = "ONECLIENT_MOUNTED"
ENV_DEV_MODE = "ONEDATA_LAMBDA_DEV"
# The mount-point env name is owned by `oneclient` (one source of truth shared with the
# `mounted_file_path` helper handlers use), re-exported here for the mount-wait below.

# Local file the runtime's diagnostics (and any stray handler prints) are redirected to,
# so they never reach stdout/stderr (which OpenFaaS reads as the response).
LAMBDA_OUTPUT_LOG = "/tmp/lambda.out"

HEARTBEAT_TIMEOUT_SEC = 10
FIRST_HEARTBEAT_RETRIES = 10
FIRST_HEARTBEAT_RETRY_DELAY_SEC = 5

MOUNT_POINT_TIMEOUT_SEC = 120
MOUNT_POINT_POLL_INTERVAL_SEC = 0.5

#: A runtime diagnostic logger: `log(severity, message)` -> /tmp/lambda.out.
DiagLogger = Callable[[str, str], None]


class _FirstHeartbeatError(Exception):
    pass


class _OneclientMountError(Exception):
    pass


# TODO consider using AtmJobBatchRequest and AtmJobBatchResponse from _wire ??
def run(handler: Callable[..., Any], raw: str) -> dict[str, Any]:
    """
    Run a batch-level `handle(jobs, ctx)` handler against a raw OpenFaaS request and
    return the response envelope as a dict.

    Owns everything between the raw request and the handler:

    * parse the request into the per-batch `JobContext` and the `Job` list;
    * redirect stdout/stderr to /tmp/lambda.out so stray handler prints don't corrupt the
      response, and write the runtime's own lifecycle diagnostics there;
    * deliver the mandatory first heartbeat, then vend a throttled `heartbeat()` service;
    * wait for the Oneclient mount when the lambda uses one;
    * dispatch the handler and assemble the envelope.

    Never raises for an expected failure: a whole-batch handler error (or a malformed
    request) becomes a top-level `{"exception": ...}`; per-job failures are the
    `AtmException` entries the handler placed in its `{"resultsBatch": ...}`.
    """
    job_id = uuid.uuid4()
    debug_mode = _get_env(ENV_DEBUG_MODE) == "true"

    with _redirected_streams():

        def log(severity: str, message: str) -> None:
            _diag_log(job_id, severity, message)

        log("info", "Started request processing")
        if debug_mode:
            log("debug", "Lambda is running in debug mode")

        try:
            request = json.loads(raw)
            ctx_wire = request["ctx"]
            log_level = ctx_wire.get("logLevel", DEFAULT_LOG_LEVEL)
            if log_level == "debug":
                log("debug", f"Input: {request}")

            _await_oneclient_mount(log)

            send_heartbeat = _make_heartbeat_sender(ctx_wire, log)
            # The first heartbeat is mandatory and unconditional: it tells Oneprovider
            # the job batch actually started executing.
            log("info", "Sending first heartbeat")
            _deliver_first_heartbeat(send_heartbeat)

            def heartbeat() -> None:
                send_heartbeat()

            flusher = StreamFlusher(heartbeat=heartbeat)
            try:
                jobs, job_ctx = _build_jobs_and_context(request, heartbeat, flusher, log_level)
                log("info", "Calling handler callback")
                results = handler(jobs, job_ctx)
                response = {"resultsBatch": results}
                if log_level == "debug":
                    log("debug", f"Output: {response}")
                log("info", "Ended request processing")
                return response
            finally:
                # Drain buffered streams/logs before responding, even on error.
                flusher.stop()
        except _FirstHeartbeatError:
            log("error", "Request processing failed to deliver first heartbeat")
            return {"exception": "Failed to deliver first heartbeat"}
        except _OneclientMountError:
            log("error", "Request processing failed to mount Oneclient")
            return {"exception": "Failed to mount Oneclient"}
        except JobException as ex:
            # A known, whole-batch failure raised by a (batch-style) handler -- report
            # just the message, no traceback noise. Per-job failures never reach here:
            # `@per_job` turns them into AtmException entries inside the results batch.
            log("error", f"Request processing failed: {ex}")
            return {"exception": str(ex)}
        except Exception as ex:
            log("error", f"Request processing failed with unexpected exception: {ex}")
            return {"exception": traceback.format_exc()}


@contextmanager
def _redirected_streams() -> Iterator[None]:
    """
    Redirect fd 1/2 to /tmp/lambda.out for the duration of the call.

    OpenFaaS treats anything written to the function's stdout as (part of) the response,
    so accidental `print`s from a handler -- or a library it uses -- would corrupt it.
    We redirect at the file-descriptor level (not just `sys.stdout`) so writes from C
    extensions and subprocesses are captured too, and restore on the way out so the
    bootstrap can write the real response. The runtime's own diagnostics go to stderr,
    which is redirected here too, so they land in the same file.
    """
    if _is_dev_mode():
        # Keep stdout/stderr so handler output and diagnostics are visible locally.
        yield
        return

    sink = open(LAMBDA_OUTPUT_LOG, "a")
    saved_stdout_fd = os.dup(sys.stdout.fileno())
    saved_stderr_fd = os.dup(sys.stderr.fileno())
    try:
        os.dup2(sink.fileno(), sys.stdout.fileno())  # $ exec >&tmp_out_fd
        os.dup2(sink.fileno(), sys.stderr.fileno())  # $ exec 2>&tmp_out_fd
        yield
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(saved_stdout_fd, sys.stdout.fileno())
        os.dup2(saved_stderr_fd, sys.stderr.fileno())
        os.close(saved_stdout_fd)
        os.close(saved_stderr_fd)
        sink.close()


def _diag_log(job_id: uuid.UUID, severity: str, message: str) -> None:
    # The runtime's own lifecycle trace. In production stdout/stderr are redirected to
    # /tmp/lambda.out (see _redirected_streams), so this lands there; in dev mode it
    # stays on the console. Distinct from the audit-log stream a handler writes via
    # ctx.logger(name).
    timestamp = datetime.now().strftime("%m/%d/%Y, %H:%M:%S:%f")
    print(f"[{severity.upper()} {timestamp} {job_id}] {message}", file=sys.stderr)


def _make_heartbeat_sender(ctx_wire: dict[str, Any], log: DiagLogger) -> Callable[..., bool]:
    """
    Build a throttled heartbeat sender returning whether a recent heartbeat is in place.

    Throttled to one POST per `0.1 * timeoutSeconds` (a call within that window is a
    no-op reported as success, since a fresh heartbeat already exists). `force=True`
    bypasses the throttle (used for the mandatory first heartbeat).
    """
    if _is_dev_mode():

        def log_heartbeat(*, force: bool = False) -> bool:
            log("debug", f"Heartbeat (force={force}) [dev mode, not sent]")
            return True

        return log_heartbeat

    url = ctx_wire["heartbeatUrl"]
    throttle_period = 0.1 * ctx_wire["timeoutSeconds"]
    verify = _get_env(ENV_VERIFY_SSL) == "true"
    last_sent_at: float | None = None
    # Guards last_sent_at so parallel `@per_job` workers don't tear it. The POST runs
    # outside the lock (no serializing the network); the worst a race can do is send one
    # extra heartbeat, which is harmless.
    lock = threading.Lock()

    def send(*, force: bool = False) -> bool:
        nonlocal last_sent_at
        now = time.monotonic()
        with lock:
            recent = last_sent_at is not None and now - last_sent_at < throttle_period

        if not force and recent:
            return True

        try:
            response = requests.post(url, data={}, timeout=HEARTBEAT_TIMEOUT_SEC, verify=verify)
        except requests.RequestException as ex:
            log("warning", f"Failed to send heartbeat: {ex}")
            return False

        if response.ok:
            with lock:
                last_sent_at = now
            log("info", "Heartbeat sent")
            return True

        log(
            "warning",
            f"Failed to send heartbeat: response {response.status_code}: {response.content!r}",
        )
        return False

    return send


def _deliver_first_heartbeat(send_heartbeat: Callable[..., bool]) -> None:
    for _ in range(FIRST_HEARTBEAT_RETRIES):
        if send_heartbeat(force=True):
            return
        time.sleep(FIRST_HEARTBEAT_RETRY_DELAY_SEC)
    raise _FirstHeartbeatError


def _await_oneclient_mount(log: DiagLogger) -> None:
    if _is_dev_mode():
        log("debug", "Skipping Oneclient mount wait (dev mode)")
        return

    if _get_env(ENV_ONECLIENT_MOUNTED) != "true":
        log("info", "This lambda is not using Oneclient")
        return

    mount_point = _get_env(ENV_MOUNT_POINT)
    if not mount_point:
        log("error", "Oneclient declared mounted but no mount point given")
        raise _OneclientMountError

    log("info", f"This lambda is using Oneclient; mount point: {mount_point}")
    deadline = time.monotonic() + MOUNT_POINT_TIMEOUT_SEC
    while time.monotonic() < deadline:
        if any(os.listdir(mount_point)):
            log("info", "Oneclient mounted")
            return
        time.sleep(MOUNT_POINT_POLL_INTERVAL_SEC)

    log("error", "Did not manage to mount Oneclient")
    raise _OneclientMountError


def _build_jobs_and_context(
    request: dict[str, Any],
    heartbeat: Callable[[], None],
    flusher: StreamFlusher,
    log_level: LogLevel,
) -> tuple[list[Job[Any]], JobContext[Any]]:
    ctx_wire = request["ctx"]
    jobs = [_build_job(item) for item in request["argsBatch"]]

    # One streamer/logger instance per stream name, shared across the batch's jobs (they
    # append to the same /out/<name> through the shared flusher).
    streamers: dict[str, ResultStreamer[Any]] = {}

    def result_streamer_factory(name: str, *, buffered: bool = True) -> ResultStreamer[Any]:
        streamer = streamers.get(name)
        if streamer is None:
            streamer = ResultStreamer(
                result_name=name,
                buffered=buffered,
                flusher=flusher,
                heartbeat=heartbeat,
            )
            streamers[name] = streamer
        return streamer

    loggers: dict[str, Logger] = {}

    def logger_factory(name: str) -> Logger:
        # Logs are low-frequency and worth keeping even on a crash -> direct (unbuffered).
        logger = loggers.get(name)
        if logger is None:
            logger = Logger(
                result_name=name,
                buffered=False,
                flusher=flusher,
                heartbeat=heartbeat,
                log_level=log_level,
            )
            loggers[name] = logger
        return logger

    job_ctx: JobContext[Any] = JobContext(
        config=ctx_wire.get("config"),
        user_id=ctx_wire["userId"],
        space_id=ctx_wire["spaceId"],
        workflow_execution_id=ctx_wire["atmWorkflowExecutionId"],
        oneprovider_id=ctx_wire["oneproviderId"],
        oneprovider_domain=ctx_wire["oneproviderDomain"],
        onezone_domain=ctx_wire["onezoneDomain"],
        access_token=ctx_wire["accessToken"],
        timeout_seconds=ctx_wire["timeoutSeconds"],
        log_level=log_level,
        heartbeat=heartbeat,
        result_streamer_factory=result_streamer_factory,
        logger_factory=logger_factory,
        raw=ctx_wire,
    )
    return jobs, job_ctx


def _build_job(item: dict[str, Any]) -> Job[Any]:
    # trace_id comes from the wire: the framework assigns it per job in a `__meta`
    # envelope. We never fabricate it -- a missing __meta.traceId is a malformed request
    # (top-level exception), so contract drift surfaces instead of being masked. The
    # envelope is stripped so the handler sees only its declared arguments.
    try:
        trace_id = item["__meta"]["traceId"]
    except (KeyError, TypeError) as ex:
        raise RuntimeError(f"job args missing __meta.traceId: {ex}") from ex

    args = {key: value for key, value in item.items() if key != "__meta"}
    return Job(args=args, trace_id=trace_id)


def _get_env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def _is_dev_mode() -> bool:
    # Local dev / runtime-test mode (ONEDATA_LAMBDA_DEV=1): log heartbeats instead of
    # POSTing them, skip the stdout/stderr redirect, and skip the Oneclient mount-wait,
    # so the real runtime can be driven locally on a fixture. See the `testing` module.
    return _get_env(ENV_DEV_MODE) == "1"
