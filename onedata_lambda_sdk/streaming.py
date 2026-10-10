"""
Streaming lambda results and measurements to `/out/<name>`.

Beyond the per-job results a handler returns, a lambda can append items incrementally to
named streams (audit logs, time-series measurements, large result sets); this module
owns that path. The runtime owns the flusher's lifecycle -- lazily started on first
buffered use and drained-and-stopped when the handler returns (see `runtime.run`).
Everything here is thread-safe.
"""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2022-2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import json
import os
import threading
from collections.abc import Callable, Container, Iterable
from typing import Any, Final

from .job import JobException


OUT_DIR: Final[str] = "/out"

# How often the background flusher drains buffered items.
FLUSH_INTERVAL_SEC: Final[float] = 1.0

# The two kinds of service that share the stream names, as an error names them
# (see `require_one_kind`).
KIND_RESULT_STREAM: Final[str] = "a result stream"
KIND_LOGGER: Final[str] = "a logger"


class StreamFlusher:
    """
    A single background thread batching writes for all buffered streams of one run.

    Producers `enqueue` `(stream_name, item)` pairs (cheap, lock-guarded). The
    thread wakes periodically, writes everything buffered grouped by stream, and -- only
    if it actually wrote something -- emits a heartbeat (itself throttled by the
    runtime). The thread starts lazily on first `enqueue` so idle lambdas pay nothing.

    A stream whose write fails loses the items of that flush. The other streams are still
    written and the thread carries on; `stop` raises the first such failure, so a run that
    lost items doesn't end as a success.
    """

    def __init__(
        self,
        *,
        heartbeat: Callable[[], None],
        out_dir: str | None = None,
        interval: float = FLUSH_INTERVAL_SEC,
    ) -> None:
        self._heartbeat = heartbeat
        self._out_dir = out_dir if out_dir is not None else OUT_DIR
        self._interval = interval
        self._buffer: list[tuple[str, Any]] = []
        self._buffer_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._failure: Exception | None = None

    def enqueue(self, name: str, item: Any) -> None:
        self.enqueue_many(name, [item])

    def enqueue_many(self, name: str, items: list[Any]) -> None:
        if not items:
            return

        self._ensure_started()
        with self._buffer_lock:
            self._buffer.extend((name, item) for item in items)

    def _ensure_started(self) -> None:
        if self._thread is not None:
            return

        with self._start_lock:
            if self._thread is None:
                thread = threading.Thread(target=self._loop, daemon=True)
                self._thread = thread
                thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._stop.wait(self._interval)
            self._flush_once()

    def _flush_once(self) -> None:
        with self._buffer_lock:
            if not self._buffer:
                return

            pending = self._buffer
            self._buffer = []

        by_name: dict[str, list[Any]] = {}
        for name, item in pending:
            by_name.setdefault(name, []).append(item)
        written = False
        for name, items in by_name.items():
            try:
                _append_to_stream(self._out_dir, name, items)
                written = True
            except Exception as error:
                # Kept for `stop` instead of raised here: raising would end the thread, and
                # with it every later flush and its heartbeat.
                if self._failure is None:
                    self._failure = error

        # Activity-gated: heartbeat only because we made observable progress.
        if written:
            self._heartbeat()

    def stop(self) -> None:
        """
        Stop the thread and drain remaining buffered items (no-op if unused), then raise
        the first write failure of the run, if there was one.
        """
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self._flush_once()
        if self._failure is not None:
            raise self._failure


class ResultStreamer[T]:
    """
    Streams items to `/out/<result_name>`. Two modes, neither needing a manual flush:

    * **buffered (default)** -- enqueues into the shared background flusher, which batches
      writes across all buffered streams and heartbeats after each non-empty flush. Best
      for high-frequency / multi-threaded producers.
    * **direct** (`buffered=False`) -- writes immediately and heartbeats (throttled) per
      write. Best for low-frequency output or callers doing their own batching.

    A stream keeps the mode it was opened in for the whole batch (see `require_mode`).

    Vended by `JobContext.result_streamer(name, *, buffered=...)`; the runtime injects
    the shared flusher and the heartbeat. Construct directly only in tests.
    """

    def __init__(
        self,
        *,
        result_name: str,
        buffered: bool,
        flusher: StreamFlusher,
        heartbeat: Callable[[], None],
        out_dir: str | None = None,
    ) -> None:
        self.result_name = result_name
        self.buffered = buffered
        self._flusher = flusher
        self._heartbeat = heartbeat
        self._out_dir = out_dir if out_dir is not None else OUT_DIR
        self._write_lock = threading.Lock()

    def stream_item(self, item: T) -> None:
        self.stream_items([item])

    def stream_items(self, items: Iterable[T]) -> None:
        materialized = list(items)
        if not materialized:
            return

        if self.buffered:
            # One lock acquisition for the whole batch, not one per item.
            self._flusher.enqueue_many(self.result_name, materialized)
        else:
            with self._write_lock:
                _append_to_stream(self._out_dir, self.result_name, materialized)

            # Direct mode: heartbeat per write (throttled by the runtime).
            self._heartbeat()


def require_mode(streamer: ResultStreamer[Any], *, buffered: bool) -> None:
    """
    Raise when an open stream is asked for in the other mode.

    A stream name has one streamer per batch. Handing it back whatever `buffered` says
    would give a caller who asked for direct writes a buffered stream, without a word.
    """
    if streamer.buffered != buffered:
        opened, requested = _mode_name(streamer.buffered), _mode_name(buffered)
        raise ValueError(
            f"result stream '{streamer.result_name}' is already open as {opened} "
            f"and can't be reopened as {requested}"
        )


def _mode_name(buffered: bool) -> str:
    return "buffered" if buffered else "unbuffered"


def require_one_kind(
    name: str, open_as_other: Container[str], *, other: str, requested: str
) -> None:
    """
    Raise when a stream name that is open as one kind of service is asked for as the other.

    A logger and a result streamer of one name would be two instances on one file: each
    with a write lock of its own, one writing at once and one through the flusher.
    """
    if name in open_as_other:
        raise ValueError(
            f"stream '{name}' is already open as {other} and can't be opened as {requested}"
        )


def _append_to_stream(out_dir: str, name: str, items: list[Any]) -> None:
    # Serialized before anything is written: an item that can't be serialized fails the
    # call with the file untouched, instead of leaving half a line for the next item to
    # land on. `allow_nan=False`: `NaN` and `Infinity` aren't JSON, and a line that isn't
    # JSON would fail far from here, when Oneprovider validates what the sidecar relayed.
    lines = [json.dumps(item, allow_nan=False) + "\n" for item in items]
    try:
        stream_file = open(os.path.join(out_dir, name), "a")  # noqa: SIM115 -- closed below
    except FileNotFoundError as error:
        # The directory is the lambda's to be given, not the SDK's to make: writing into
        # one made here would lose the items without a word. A `JobException`, so that
        # the report is this message and not a traceback into the SDK.
        raise JobException(
            f"can't write the stream '{name}': the directory {out_dir} doesn't exist. "
            f"Does the lambda's schema declare a result relayed as filePipe?"
        ) from error
    with stream_file:
        stream_file.writelines(lines)
