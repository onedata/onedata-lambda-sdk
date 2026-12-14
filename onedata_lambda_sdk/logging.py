"""Audit logging for lambdas: `Logger`, which writes entries with a severity to a stream.

It drops the entries below the batch's log level.
"""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2023-2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

from collections.abc import Callable, Iterable
from typing import Any, Final

from .streaming import ResultStreamer, StreamFlusher
from .types import AtmObject


# Severity -> numeric level. Higher number == more verbose; a logger keeps entries
# whose level is at or below its threshold (i.e. of equal-or-higher importance).
LOG_LEVELS: Final[dict[str, int]] = {
    "debug": 7,
    "info": 6,
    "notice": 5,
    "warning": 4,
    "error": 3,
    "critical": 2,
    "alert": 1,
    "emergency": 0,
}

DEFAULT_LOG_LEVEL: Final[str] = "info"

# The key under which `Logger.log` puts content that isn't an object. The audit logs of a
# task and of a workflow accept only an object as an entry's content, and Oneprovider's own
# entries carry their text under this key.
DESCRIPTION_KEY: Final[str] = "description"


def normalize_severity(severity: str) -> str:
    return severity if severity in LOG_LEVELS else DEFAULT_LOG_LEVEL


class Logger(ResultStreamer[AtmObject]):
    """A severity-filtered result streamer for `{severity, content}` log entries."""

    def __init__(
        self,
        *,
        result_name: str,
        buffered: bool,
        flusher: StreamFlusher,
        heartbeat: Callable[[], None],
        out_dir: str | None = None,
        log_level: str = DEFAULT_LOG_LEVEL,
    ) -> None:
        super().__init__(
            result_name=result_name,
            buffered=buffered,
            flusher=flusher,
            heartbeat=heartbeat,
            out_dir=out_dir,
        )
        self._threshold = LOG_LEVELS[normalize_severity(log_level)]

    def stream_items(self, items: Iterable[AtmObject]) -> None:
        materialized = list(items)
        kept = [
            item for item in materialized if LOG_LEVELS[self._severity_of(item)] <= self._threshold
        ]
        if kept:
            super().stream_items(kept)
        elif materialized:
            # A dropped entry writes nothing, but the handler is still at work. Without this
            # heartbeat, the log level would decide whether a long job's batch times out.
            self._heartbeat()

    @staticmethod
    def _severity_of(item: AtmObject) -> str:
        try:
            return normalize_severity(item["severity"])
        except (KeyError, TypeError):
            return DEFAULT_LOG_LEVEL

    def log(self, severity: str, content: Any) -> None:
        """
        Append one `{severity, content}` entry.

        Content that isn't a dict, such as a string, is wrapped as `{"description": content}`:
        Oneprovider rejects an entry whose content isn't an object when it goes to the audit
        log of a task or of a workflow, and the rejection stops the task.
        """
        if not isinstance(content, dict):
            content = {DESCRIPTION_KEY: content}
        self.stream_item({"severity": severity, "content": content})

    def debug(self, content: Any) -> None:
        self.log("debug", content)

    def info(self, content: Any) -> None:
        self.log("info", content)

    def notice(self, content: Any) -> None:
        self.log("notice", content)

    def warning(self, content: Any) -> None:
        self.log("warning", content)

    def error(self, content: Any) -> None:
        self.log("error", content)

    def critical(self, content: Any) -> None:
        self.log("critical", content)

    def alert(self, content: Any) -> None:
        self.log("alert", content)

    def emergency(self, content: Any) -> None:
        self.log("emergency", content)
