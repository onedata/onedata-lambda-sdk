"""Unit tests for audit logging: severity filtering and entry shape."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import json
from collections.abc import Callable
from pathlib import Path

from onedata_lambda_sdk.logging import DEFAULT_LOG_LEVEL, Logger, normalize_severity
from onedata_lambda_sdk.streaming import StreamFlusher
from onedata_lambda_sdk.types import LogLevel


def _logger(
    tmp_path: Path,
    log_level: LogLevel,
    *,
    heartbeat: Callable[[], None] = lambda: None,
) -> Logger:
    # Direct (unbuffered) logger writing to a temp dir: filtering happens in stream_items,
    # then kept entries are written immediately, so we can read them back from the file.
    flusher = StreamFlusher(heartbeat=lambda: None, out_dir=str(tmp_path))
    return Logger(
        result_name="logs",
        buffered=False,
        flusher=flusher,
        heartbeat=heartbeat,
        out_dir=str(tmp_path),
        log_level=log_level,
    )


def _read(tmp_path: Path, name: str = "logs") -> list[dict]:
    path = tmp_path / name
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_normalize_severity() -> None:
    assert normalize_severity("warning") == "warning"
    assert normalize_severity("bogus") == DEFAULT_LOG_LEVEL


def test_keeps_entries_at_or_above_threshold(tmp_path: Path) -> None:
    log = _logger(tmp_path, "warning")
    log.debug("d")
    log.info("i")
    log.notice("n")
    log.warning("w")
    log.error("e")
    log.emergency("!")

    kept = [entry["severity"] for entry in _read(tmp_path)]
    assert kept == ["warning", "error", "emergency"]


def test_default_level_is_info(tmp_path: Path) -> None:
    log = _logger(tmp_path, DEFAULT_LOG_LEVEL)
    log.debug("dropped")
    log.info("kept")

    assert [entry["severity"] for entry in _read(tmp_path)] == ["info"]


def test_log_entry_shape(tmp_path: Path) -> None:
    log = _logger(tmp_path, "debug")  # most verbose threshold -> keep everything
    log.log("info", {"k": "v"})

    assert _read(tmp_path) == [{"severity": "info", "content": {"k": "v"}}]


def test_content_that_is_not_an_object_is_wrapped_as_a_description(tmp_path: Path) -> None:
    log = _logger(tmp_path, "debug")
    log.info("text")
    log.warning(["a", "b"])
    log.error(None)

    assert _read(tmp_path) == [
        {"severity": "info", "content": {"description": "text"}},
        {"severity": "warning", "content": {"description": ["a", "b"]}},
        {"severity": "error", "content": {"description": None}},
    ]


def test_unknown_severity_normalized_for_filtering_but_kept_verbatim(tmp_path: Path) -> None:
    # An unknown severity counts as DEFAULT_LOG_LEVEL (info) for the threshold check, but the
    # entry is stored with its original severity untouched.
    log = _logger(tmp_path, "info")
    log.log("bogus", "x")  # treated as info -> kept
    log.log("debug", "y")  # debug is more verbose than info -> dropped

    assert [entry["severity"] for entry in _read(tmp_path)] == ["bogus"]


def test_entry_without_severity_treated_as_default_level(tmp_path: Path) -> None:
    # A raw entry lacking "severity" falls back to DEFAULT_LOG_LEVEL (info) for filtering.
    log = _logger(tmp_path, "info")  # info threshold -> info-level entry kept verbatim
    log.stream_item({"content": "x"})
    assert _read(tmp_path) == [{"content": "x"}]


def test_entry_without_severity_dropped_below_default(tmp_path: Path) -> None:
    log = _logger(tmp_path, "error")  # threshold below info -> the info-level entry is dropped
    log.stream_item({"content": "x"})
    assert _read(tmp_path) == []


def test_all_severity_helpers(tmp_path: Path) -> None:
    log = _logger(tmp_path, "debug")  # most verbose threshold -> keep everything
    severities = ("debug", "info", "notice", "warning", "error", "critical", "alert", "emergency")
    for severity in severities:
        getattr(log, severity)(severity)

    assert [entry["severity"] for entry in _read(tmp_path)] == list(severities)


def test_direct_logger_heartbeats_on_kept_and_dropped_entries(tmp_path: Path) -> None:
    beats = 0

    def heartbeat() -> None:
        nonlocal beats
        beats += 1

    log = _logger(tmp_path, "info", heartbeat=heartbeat)
    log.info("kept")  # written -> heartbeat
    log.debug("dropped")  # filtered out -> no write, still a heartbeat

    assert beats == 2
    assert _read(tmp_path) == [{"severity": "info", "content": {"description": "kept"}}]


def test_logger_heartbeats_once_per_call(tmp_path: Path) -> None:
    beats = 0

    def heartbeat() -> None:
        nonlocal beats
        beats += 1

    log = _logger(tmp_path, "info", heartbeat=heartbeat)
    log.stream_items([{"severity": "debug", "content": "a"}, {"severity": "info", "content": "b"}])
    log.stream_items([])  # nothing to log -> no heartbeat

    assert beats == 1
