"""Unit tests for the time-series measurement builder."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import time

import pytest

from onedata_lambda_utils import TimeSeriesMeasurementBuilder


class FilesProcessed(TimeSeriesMeasurementBuilder, ts_name="filesProcessed", unit=None):
    pass


class BytesProcessed(TimeSeriesMeasurementBuilder, ts_name="bytesProcessed", unit="bytes"):
    pass


def test_build_with_explicit_timestamp() -> None:
    assert FilesProcessed.build(value=34, timestamp=100) == {
        "tsName": "filesProcessed",
        "timestamp": 100,
        "value": 34,
    }


def test_build_defaults_timestamp_to_now(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "time", lambda: 1234.9)
    assert BytesProcessed.build(value=7) == {
        "tsName": "bytesProcessed",
        "timestamp": 1234,  # int(time.time()), truncated
        "value": 7,
    }


def test_subclass_metadata_is_per_class() -> None:
    assert FilesProcessed._ts_name == "filesProcessed"
    assert FilesProcessed._unit is None
    assert BytesProcessed._ts_name == "bytesProcessed"
    assert BytesProcessed._unit == "bytes"


def test_value_can_be_float() -> None:
    assert FilesProcessed.build(value=1.5, timestamp=0)["value"] == 1.5
