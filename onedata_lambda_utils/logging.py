"""This module provides utilities for streaming lambda logs."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2023 ACK CYFRONET AGH"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"


import os
from typing import Dict, Final, Iterable, TypeVar

from .streaming import AtmResultStreamer

LOG_LEVELS: Final[Dict[str, int]] = {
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


def normalize_severity(severity: str) -> str:
    return severity if severity in LOG_LEVELS else DEFAULT_LOG_LEVEL


def get_log_level() -> str:
    try:
        return normalize_severity(os.environ["ATM_LOG_LEVEL"])
    except:
        return DEFAULT_LOG_LEVEL


T = TypeVar("T")


class AtmLogger(AtmResultStreamer[T]):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)

    def stream_items(self, items: Iterable[T]) -> None:
        log_level_int = LOG_LEVELS[get_log_level()]

        super().stream_items(
            [
                item
                for item in items
                if LOG_LEVELS[self._get_item_severity(item)] <= log_level_int
            ]
        )

    @staticmethod
    def _get_item_severity(item: T) -> str:
        try:
            return normalize_severity(item["severity"])
        except:
            return DEFAULT_LOG_LEVEL
