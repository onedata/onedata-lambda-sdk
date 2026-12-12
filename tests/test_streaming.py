"""Unit tests for result streaming: direct vs buffered, the flusher, thread-safety."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from onedata_lambda_sdk import JobException, streaming
from onedata_lambda_sdk.streaming import ResultStreamer, StreamFlusher


def _read(tmp_path: Path, name: str) -> list[Any]:
    path = tmp_path / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the flusher thread did not get there in time"
        time.sleep(0.005)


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


def test_unserializable_item_leaves_no_torn_line(tmp_path: Path) -> None:
    streamer = ResultStreamer[Any](
        result_name="out",
        buffered=False,
        flusher=_idle_flusher(tmp_path),
        heartbeat=lambda: None,
        out_dir=str(tmp_path),
    )
    with pytest.raises(TypeError):
        streamer.stream_items([{"a": 1}, {"b": {2}}])  # a set is not JSON
    streamer.stream_item({"c": 3})

    # Nothing of the failed call reached the file, so the next item starts a clean line.
    assert _read(tmp_path, "out") == [{"c": 3}]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_value_that_json_has_no_number_for_is_refused(tmp_path: Path, value: float) -> None:
    streamer = ResultStreamer[Any](
        result_name="out",
        buffered=False,
        flusher=_idle_flusher(tmp_path),
        heartbeat=lambda: None,
        out_dir=str(tmp_path),
    )
    with pytest.raises(ValueError, match="not JSON compliant"):
        streamer.stream_item({"value": value})

    # `json.dumps` would write it as `NaN` or `Infinity`, a line that isn't JSON.
    assert not (tmp_path / "out").exists()


def test_missing_stream_directory_is_reported_in_words(tmp_path: Path) -> None:
    missing = tmp_path / "out"
    streamer = ResultStreamer[Any](
        result_name="stats",
        buffered=False,
        flusher=_idle_flusher(tmp_path),
        heartbeat=lambda: None,
        out_dir=str(missing),
    )

    with pytest.raises(JobException, match="the directory .*out doesn't exist") as raised:
        streamer.stream_item({"a": 1})

    assert "'stats'" in str(raised.value)
    assert "filePipe" in str(raised.value)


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


def test_failed_flush_spares_the_other_streams_and_the_thread(tmp_path: Path) -> None:
    beats: list[int] = []
    flusher = StreamFlusher(heartbeat=lambda: beats.append(1), out_dir=str(tmp_path), interval=0.01)
    flusher.enqueue("bad", {"x": {1}})  # a set is not JSON
    flusher.enqueue("good", 1)
    _wait_until(lambda: _read(tmp_path, "good") == [1])

    # The thread outlived the failure: a later item is flushed without a `stop`.
    flusher.enqueue("good", 2)
    _wait_until(lambda: _read(tmp_path, "good") == [1, 2])
    assert len(beats) == 2

    with pytest.raises(TypeError):
        flusher.stop()
    assert _read(tmp_path, "bad") == []


def test_flush_that_wrote_nothing_does_not_heartbeat(tmp_path: Path) -> None:
    beats: list[int] = []
    flusher = StreamFlusher(heartbeat=lambda: beats.append(1), out_dir=str(tmp_path), interval=3600)
    flusher.enqueue("bad", {1})

    flusher._flush_once()

    assert beats == []
    with pytest.raises(TypeError):
        flusher.stop()


def test_stop_raises_the_first_failure_after_draining(tmp_path: Path) -> None:
    flusher = StreamFlusher(heartbeat=lambda: None, out_dir=str(tmp_path), interval=3600)
    flusher.enqueue("bad", {1})
    flusher._flush_once()
    flusher.enqueue("good", 1)

    with pytest.raises(TypeError):
        flusher.stop()

    assert _read(tmp_path, "good") == [1]  # drained before the failure was raised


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
