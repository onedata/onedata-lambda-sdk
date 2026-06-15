"""Unit tests for result streaming: direct vs buffered, the flusher, thread-safety."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from onedata_lambda_utils import streaming
from onedata_lambda_utils.streaming import ResultStreamer, StreamFlusher


def _read(tmp_path: Path, name: str) -> list[Any]:
    path = tmp_path / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _idle_flusher(tmp_path: Path) -> StreamFlusher:
    # A flusher that satisfies the ResultStreamer constructor for direct-mode tests; it is
    # never enqueued to, so its background thread never starts.
    return StreamFlusher(heartbeat=lambda: None, out_dir=str(tmp_path))


# --- direct (unbuffered) ResultStreamer ----------------------------------------------


def test_direct_streamer_writes_json_lines(tmp_path: Path) -> None:
    streamer = ResultStreamer(
        result_name="out",
        buffered=False,
        flusher=_idle_flusher(tmp_path),
        heartbeat=lambda: None,
        out_dir=str(tmp_path),
    )
    streamer.stream_item({"a": 1})
    streamer.stream_items([{"b": 2}, {"c": 3}])

    assert _read(tmp_path, "out") == [{"a": 1}, {"b": 2}, {"c": 3}]


def test_direct_streamer_heartbeats_once_per_write(tmp_path: Path) -> None:
    beats: list[int] = []
    streamer = ResultStreamer(
        result_name="out",
        buffered=False,
        flusher=_idle_flusher(tmp_path),
        heartbeat=lambda: beats.append(1),
        out_dir=str(tmp_path),
    )
    streamer.stream_item(1)  # 1 write -> 1 heartbeat
    streamer.stream_items([2, 3])  # 1 write -> 1 heartbeat (not per item)

    assert len(beats) == 2


def test_empty_items_are_a_noop(tmp_path: Path) -> None:
    beats: list[int] = []
    streamer = ResultStreamer(
        result_name="out",
        buffered=False,
        flusher=_idle_flusher(tmp_path),
        heartbeat=lambda: beats.append(1),
        out_dir=str(tmp_path),
    )
    streamer.stream_items([])

    assert beats == []
    assert not (tmp_path / "out").exists()


# --- StreamFlusher (buffered path) ---------------------------------------------------


def test_flusher_thread_starts_lazily(tmp_path: Path) -> None:
    flusher = StreamFlusher(heartbeat=lambda: None, out_dir=str(tmp_path), interval=3600)
    assert flusher._thread is None  # idle lambdas pay nothing

    flusher.enqueue("s", {"x": 1})
    assert flusher._thread is not None

    flusher.stop()


def test_flush_writes_grouped_by_name_and_heartbeats_once(tmp_path: Path) -> None:
    beats: list[int] = []
    # Large interval so the background loop never fires; we drive _flush_once() ourselves.
    flusher = StreamFlusher(heartbeat=lambda: beats.append(1), out_dir=str(tmp_path), interval=3600)
    flusher.enqueue("a", 1)
    flusher.enqueue("b", 2)
    flusher.enqueue("a", 3)

    flusher._flush_once()

    assert _read(tmp_path, "a") == [1, 3]
    assert _read(tmp_path, "b") == [2]
    assert len(beats) == 1  # one heartbeat for the whole non-empty flush
    flusher.stop()


def test_enqueue_many_empty_is_a_noop(tmp_path: Path) -> None:
    flusher = StreamFlusher(heartbeat=lambda: None, out_dir=str(tmp_path), interval=3600)
    flusher.enqueue_many("s", [])

    assert flusher._thread is None  # an empty enqueue does not even start the thread


def test_stop_drains_remaining_items(tmp_path: Path) -> None:
    flusher = StreamFlusher(heartbeat=lambda: None, out_dir=str(tmp_path), interval=3600)
    flusher.enqueue("s", {"x": 1})

    flusher.stop()  # joins the thread, then drains

    assert _read(tmp_path, "s") == [{"x": 1}]


def test_stop_on_idle_flusher_is_a_noop(tmp_path: Path) -> None:
    beats: list[int] = []
    flusher = StreamFlusher(heartbeat=lambda: beats.append(1), out_dir=str(tmp_path))

    flusher.stop()  # never enqueued -> no thread, empty buffer

    assert beats == []
    assert list(tmp_path.iterdir()) == []


def test_buffered_streamer_defers_to_flush(tmp_path: Path) -> None:
    beats: list[int] = []
    flusher = StreamFlusher(heartbeat=lambda: beats.append(1), out_dir=str(tmp_path), interval=3600)
    streamer = ResultStreamer(
        result_name="s",
        buffered=True,
        flusher=flusher,
        heartbeat=lambda: None,
        out_dir=str(tmp_path),
    )
    streamer.stream_item({"x": 1})
    streamer.stream_item({"x": 2})

    assert _read(tmp_path, "s") == []  # nothing written until a flush
    assert beats == []  # buffered mode does not heartbeat per write

    flusher._flush_once()

    assert _read(tmp_path, "s") == [{"x": 1}, {"x": 2}]
    assert len(beats) == 1
    flusher.stop()


def test_concurrent_enqueue_loses_nothing(tmp_path: Path) -> None:
    flusher = StreamFlusher(heartbeat=lambda: None, out_dir=str(tmp_path), interval=0.01)
    n_threads, per_thread = 8, 250

    def worker(worker_id: int) -> None:
        for i in range(per_thread):
            flusher.enqueue("s", {"t": worker_id, "i": i})

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    flusher.stop()  # drain whatever the background loop did not yet flush

    assert len(_read(tmp_path, "s")) == n_threads * per_thread


# --- default output directory --------------------------------------------------------


def test_defaults_to_module_out_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # With out_dir=None the flusher/streamer fall back to the module-level OUT_DIR.
    monkeypatch.setattr(streaming, "OUT_DIR", str(tmp_path))
    flusher = StreamFlusher(heartbeat=lambda: None)
    streamer = ResultStreamer(
        result_name="s", buffered=False, flusher=flusher, heartbeat=lambda: None
    )

    assert flusher._out_dir == str(tmp_path)
    assert streamer._out_dir == str(tmp_path)
