"""The lambda runtime: `run()`, which the base image's bootstrap calls with each request.

It does everything between the raw request and the handler, and builds the response.
"""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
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
from typing import Any, Final
from urllib.parse import urlsplit

import requests

from ._wire import AtmJobArgs, AtmJobBatchRequest, AtmJobBatchRequestCtx, AtmJobBatchResponse
from .job import Job, JobContext, JobException
from .logging import DEFAULT_LOG_LEVEL, Logger
from .oneclient import ENV_MOUNT_POINT
from .streaming import (
    KIND_LOGGER,
    KIND_RESULT_STREAM,
    ResultStreamer,
    StreamFlusher,
    require_mode,
    require_one_kind,
)
from .types import AtmException


# --- Environment contract --------------------------------------------------------------
# Every environment variable this module reads, named in one place so the runtime's
# dependency on the environment is visible at a glance. Read via `_get_env` at call time
# (not import time) so tests and dev-mode can set them per run.
ENV_VERIFY_SSL: Final[str] = "VERIFY_SSL_CERTIFICATES"
# Set by Oneprovider from its `openfaas_function_debug_mode` setting.
ENV_DEBUG_MODE: Final[str] = "DEBUG_MODE"
ENV_ONECLIENT_MOUNTED: Final[str] = "ONECLIENT_MOUNTED"
ENV_DEV_MODE: Final[str] = "ONEDATA_LAMBDA_DEV"
# The mount-point env name is owned by `oneclient` (one source of truth shared with the
# `mounted_file_path` helper handlers use), re-exported here for the mount-wait below.

# Local file the runtime's diagnostics (and any stray handler prints) are redirected to,
# so they never reach stdout/stderr (which OpenFaaS reads as the response).
LAMBDA_OUTPUT_LOG: Final[str] = "/tmp/lambda.out"

HEARTBEAT_TIMEOUT_SEC: Final[int] = 10
FIRST_HEARTBEAT_RETRIES: Final[int] = 10
FIRST_HEARTBEAT_RETRY_DELAY_SEC: Final[int] = 5
# After a failed POST, the sender posts nothing for this long: without the pause, every
# log call, unbuffered write and flush would post again while Oneprovider is out of reach.
HEARTBEAT_RETRY_DELAY_SEC: Final[int] = 5

MOUNT_POINT_TIMEOUT_SEC: Final[int] = 120
MOUNT_POINT_POLL_INTERVAL_SEC: Final[float] = 0.5

# The fields of a request's `ctx` that debug mode logs. `accessToken` and `heartbeatUrl`
# stay out: whoever reads the log could act as the user with one, or post the batch's
# results with the other. A field is listed here, never excluded, so that a field that
# Oneprovider adds later stays out of the log until someone lists it.
_LOGGED_CTX_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "userId",
        "spaceId",
        "atmWorkflowExecutionId",
        "oneproviderDomain",
        "oneproviderId",
        "onezoneDomain",
        "timeoutSeconds",
        "logLevel",
        "config",
    }
)

#: A runtime diagnostic logger: `log(severity, message)` -> /tmp/lambda.out.
DiagLogger = Callable[[str, str], None]


class _FirstHeartbeatError(Exception):
    pass


class _OneclientMountError(Exception):
    pass


def run(
    handler: Callable[..., Any], raw: str, *, out_dir: str | None = None
) -> AtmJobBatchResponse[Any] | AtmException:
    """
    Run a batch-level `handle(jobs, ctx)` handler against a raw OpenFaaS request and
    return the response envelope as a dict.

    Owns everything between the raw request and the handler:

    * redirect stdout/stderr to LAMBDA_OUTPUT_LOG so stray handler prints don't corrupt the
      response, and write the runtime's own lifecycle diagnostics there;
    * wait for the Oneclient mount when the lambda uses one;
    * parse the request into the per-batch `JobContext` and the `Job` list;
    * deliver the mandatory first heartbeat, then vend a throttled `heartbeat()` service;
    * dispatch the handler and assemble the envelope.

    Never raises for an expected failure: a whole-batch handler error (or a malformed
    request) becomes a top-level `{"exception": ...}`; per-job failures are the
    `AtmException` entries the handler placed in its `{"resultsBatch": ...}`.

    `out_dir` overrides where result/log streams are written (default `/out`); production
    leaves it unset, tests inject a temp dir (see `testing.run_local`).
    """
    batch_id = uuid.uuid4()
    debug_mode = _get_env(ENV_DEBUG_MODE) == "true"

    with _redirected_streams():

        def log(severity: str, message: str) -> None:
            _diag_log(batch_id, severity, message)

        log("info", "Started request processing")
        if debug_mode:
            log("debug", "Lambda is running in debug mode")

        try:
            # Before the first heartbeat on purpose: until Oneclient is mounted the lambda
            # hasn't started processing, and the first heartbeat says that it has.
            _await_oneclient_mount(log)

            # Shape assertion, not validation: json.loads returns Any, and malformed input
            # surfaces as the top-level exception envelope below rather than a type error.
            request: AtmJobBatchRequest[Any] = json.loads(raw)
            if debug_mode:
                log("debug", f"Input: {_loggable_request(request)}")

            ctx_wire = request["ctx"]

            send_heartbeat = _make_heartbeat_sender(ctx_wire, log)
            # The first heartbeat is mandatory and unconditional: it tells Oneprovider
            # the job batch actually started executing.
            log("info", "Sending first heartbeat")
            _deliver_first_heartbeat(send_heartbeat)

            # Narrow the internal sender to the public heartbeat service: the inward API
            # (JobContext.heartbeat, the streamers, the flusher) is typed `Callable[[], None]`,
            # while `send_heartbeat` is `(*, force: bool) -> bool`. This adapter hides the
            # `force=` throttle-bypass (runtime-only, for the first heartbeat) and the success
            # bool, so neither leaks into the inward-facing contract.
            def heartbeat() -> None:
                send_heartbeat()

            flusher = StreamFlusher(heartbeat=heartbeat, out_dir=out_dir)
            try:
                jobs, job_ctx = _build_jobs_and_context(request, heartbeat, flusher, out_dir)

                log("info", "Calling handler callback")
                results = handler(jobs, job_ctx)
            except BaseException:
                # Drained before responding, even on error. The response reports the
                # handler's failure: a drain that fails too only adds its own to the log.
                _drain_after_failure(flusher, log)
                raise

            # Drain buffered streams/logs before responding.
            flusher.stop()

            # Logged after the drain and the encoding, either of which can still turn the
            # response into an exception: the log must not report a success that wasn't sent.
            response: AtmJobBatchResponse[Any] = {"resultsBatch": results}
            # Encoded as the bootstrap encodes it: a result that JSON can't hold (`NaN`,
            # the infinities) fails here, where the log can still say so.
            json.dumps(response, allow_nan=False)
            if debug_mode:
                log("debug", f"Output: {response}")
            log("info", "Ended request processing")

            return response
        except _OneclientMountError:
            log("error", "Request processing failed to mount Oneclient")
            return AtmException(exception="Failed to mount Oneclient")
        except _FirstHeartbeatError:
            log("error", "Request processing failed to deliver first heartbeat")
            return AtmException(exception="Failed to deliver first heartbeat")
        except JobException as ex:
            # A known, whole-batch failure raised by a (batch-style) handler -- report
            # just the message, no traceback noise. Per-job failures never reach here:
            # `@per_job` turns them into AtmException entries inside the results batch.
            log("error", f"Request processing failed: {ex}")
            return AtmException(exception=str(ex))
        except KeyboardInterrupt:
            # Ctrl-C in a local run stops the run: nothing waits for a response.
            raise
        except BaseException as ex:
            # `BaseException`, not `Exception`: a handler that calls `sys.exit()` would
            # otherwise end the process with nothing on stdout.
            log("error", f"Request processing failed with unexpected exception: {ex}")
            return AtmException(exception=traceback.format_exc())


@contextmanager
def _redirected_streams() -> Iterator[None]:
    """
    Redirect fd 1/2 to LAMBDA_OUTPUT_LOG for the duration of the call.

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

    sink = open(LAMBDA_OUTPUT_LOG, "a")  # noqa: SIM115 -- manual fd lifecycle (restored in finally)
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
        # `os.dup` above allocated two fresh descriptors; once dup2 has restored fd 1/2 to
        # point at them, the saved copies are redundant. Close them (and the sink) or each
        # call leaks two fds. The image starts a process per request, so nothing would
        # accumulate there, but run() doesn't rely on its caller for that. Closing the
        # copies does not disturb the just-restored fd 1/2 (independent descriptors).
        os.close(saved_stdout_fd)
        os.close(saved_stderr_fd)
        sink.close()


def _diag_log(job_id: uuid.UUID, severity: str, message: str) -> None:
    # The runtime's own lifecycle trace. In production stdout/stderr are redirected to
    # LAMBDA_OUTPUT_LOG (see _redirected_streams), so this lands there; in dev mode it
    # stays on the console. Distinct from the audit-log stream a handler writes via
    # ctx.logger(name).
    timestamp = datetime.now().strftime("%m/%d/%Y, %H:%M:%S:%f")
    print(f"[{severity.upper()} {timestamp} {job_id}] {message}", file=sys.stderr)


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
    last_error: OSError | None = None
    while time.monotonic() < deadline:
        try:
            entries = os.listdir(mount_point)
        except OSError as ex:
            # A mount point that isn't there yet, or a FUSE endpoint that isn't connected
            # yet, is not mounted *yet*: keep polling, as for an empty directory.
            last_error = ex
        else:
            if entries:
                log("info", f"Oneclient mounted: {entries}")
                return
            last_error = None
        time.sleep(MOUNT_POINT_POLL_INTERVAL_SEC)

    reason = f": {last_error}" if last_error is not None else ""
    log("error", f"Did not manage to mount Oneclient{reason}")
    raise _OneclientMountError


def _loggable_request(request: object) -> object:
    """Return the request as debug mode logs it: its args, and `ctx`'s listed fields."""
    if not isinstance(request, dict) or not isinstance(request.get("ctx"), dict):
        return "<malformed request>"

    ctx = {k: v for k, v in request["ctx"].items() if k in _LOGGED_CTX_FIELDS}
    return {"ctx": ctx, "argsBatch": request.get("argsBatch")}


def _make_heartbeat_sender(
    ctx_wire: AtmJobBatchRequestCtx[Any], log: DiagLogger
) -> Callable[..., bool]:
    """
    Build a throttled heartbeat sender returning whether the call delivered a heartbeat or
    found one within the throttle window.

    Throttled to one delivered POST per `0.1 * timeoutSeconds` (a call within that window
    is a no-op reported as success, since a fresh heartbeat already exists). A POST that
    fails opens a shorter window of `HEARTBEAT_RETRY_DELAY_SEC` from its return: a call
    within it is a no-op reported as failure, and the first call after it tries again.
    `force=True` bypasses both windows (used for the mandatory first heartbeat).
    """
    if _is_dev_mode():

        def log_heartbeat(*, force: bool = False) -> bool:
            log("debug", f"Heartbeat (force={force}) [dev mode, not sent]")
            return True

        return log_heartbeat

    url = ctx_wire["heartbeatUrl"]
    throttle_period = 0.1 * ctx_wire["timeoutSeconds"]
    # On unless Oneprovider turns it off: a container without the variable verifies.
    verify = _get_env(ENV_VERIFY_SSL) != "false"
    last_sent_at: float | None = None
    last_failed_at: float | None = None
    # Guards last_sent_at and last_failed_at so the threads that call the sender at once
    # (parallel `@per_job` workers, the flusher) don't tear them. The POST runs outside the
    # lock (no serializing the network); the worst a race can do is send an extra heartbeat
    # from each concurrent caller, which is harmless.
    lock = threading.Lock()

    def note_failure() -> None:
        # From the POST's return, not its start: a POST that timed out has spent at least
        # HEARTBEAT_TIMEOUT_SEC, longer than the pause. A heartbeat that another caller
        # delivered within the throttle window starts no pause: the batch is alive.
        nonlocal last_failed_at
        returned_at = time.monotonic()
        with lock:
            if last_sent_at is None or returned_at - last_sent_at >= throttle_period:
                last_failed_at = returned_at

    def send(*, force: bool = False) -> bool:
        nonlocal last_sent_at, last_failed_at
        now = time.monotonic()
        with lock:
            recent = last_sent_at is not None and now - last_sent_at < throttle_period
            retry_due = last_failed_at is None or now - last_failed_at >= HEARTBEAT_RETRY_DELAY_SEC

        if not force and recent:
            return True
        if not force and not retry_due:
            return False

        try:
            response = requests.post(url, data={}, timeout=HEARTBEAT_TIMEOUT_SEC, verify=verify)
        except requests.RequestException as ex:
            note_failure()
            log("warning", f"Failed to send heartbeat: {_hide_url(str(ex), url)}")
            return False

        if response.ok:
            with lock:
                last_sent_at = now
                last_failed_at = None
            log("info", "Heartbeat sent")
            return True

        note_failure()
        log(
            "warning",
            f"Failed to send heartbeat due to:\n"
            f"> response code: {response.status_code}\n"
            f"> response content: {response.content!r}",
        )
        return False

    return send


def _hide_url(message: str, url: str) -> str:
    """Return `message` with the heartbeat URL, and the path it holds, as a placeholder."""
    # The URL is a credential: its path holds the job batch's ID, and Oneprovider's
    # callbacks ask a caller for nothing else. urllib3's errors name the path alone. The
    # path in them may be requoted.
    path = urlsplit(url).path
    forms = {url, path, requests.utils.requote_uri(path)} - {"", "/"}
    for form in sorted(forms, key=len, reverse=True):
        message = message.replace(form, "<heartbeat URL>")
    return message


def _deliver_first_heartbeat(send_heartbeat: Callable[..., bool]) -> None:
    for attempt in range(FIRST_HEARTBEAT_RETRIES):
        if attempt > 0:
            time.sleep(FIRST_HEARTBEAT_RETRY_DELAY_SEC)
        if send_heartbeat(force=True):
            return
    raise _FirstHeartbeatError


def _build_jobs_and_context(
    request: AtmJobBatchRequest[Any],
    heartbeat: Callable[[], None],
    flusher: StreamFlusher,
    out_dir: str | None,
) -> tuple[list[Job[Any]], JobContext[Any]]:
    ctx_wire = request["ctx"]
    log_level = ctx_wire.get("logLevel", DEFAULT_LOG_LEVEL)
    jobs = [_build_job(item) for item in request["argsBatch"]]

    # One streamer/logger instance per stream name, shared across the batch's jobs (they
    # append to the same /out/<name> through the shared flusher). The lock keeps it at
    # one when parallel `@per_job` workers open a new name at once: two instances would
    # each bring a write lock of their own. For the same reason a name is a result
    # stream or a logger, never both.
    services_lock = threading.Lock()
    streamers: dict[str, ResultStreamer[Any]] = {}
    loggers: dict[str, Logger] = {}

    def result_streamer_factory(name: str, *, buffered: bool = True) -> ResultStreamer[Any]:
        with services_lock:
            require_one_kind(name, loggers, other=KIND_LOGGER, requested=KIND_RESULT_STREAM)
            streamer = streamers.get(name)
            if streamer is None:
                streamer = ResultStreamer(
                    result_name=name,
                    buffered=buffered,
                    flusher=flusher,
                    heartbeat=heartbeat,
                    out_dir=out_dir,
                )
                streamers[name] = streamer
        require_mode(streamer, buffered=buffered)
        return streamer

    def logger_factory(name: str) -> Logger:
        # Logs are low-frequency and worth keeping even on a crash -> direct (unbuffered).
        with services_lock:
            require_one_kind(name, streamers, other=KIND_RESULT_STREAM, requested=KIND_LOGGER)
            logger = loggers.get(name)
            if logger is None:
                logger = Logger(
                    result_name=name,
                    buffered=False,
                    flusher=flusher,
                    heartbeat=heartbeat,
                    log_level=log_level,
                    out_dir=out_dir,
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


def _build_job(item: AtmJobArgs) -> Job[Any]:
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


def _drain_after_failure(flusher: StreamFlusher, log: DiagLogger) -> None:
    """Drain the buffered streams after the handler failed, logging a write failure."""
    try:
        flusher.stop()
    except Exception as error:
        log("error", f"Writing the buffered streams failed too: {error}")


def _get_env(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def _is_dev_mode() -> bool:
    # Local dev / runtime-test mode (ONEDATA_LAMBDA_DEV=1): log heartbeats instead of
    # POSTing them, skip the stdout/stderr redirect, and skip the Oneclient mount-wait,
    # so the real runtime can be driven locally on a fixture. See the `testing` module.
    return _get_env(ENV_DEV_MODE) == "1"
