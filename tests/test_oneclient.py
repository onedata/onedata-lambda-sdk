"""Unit tests for the mounted-Oneclient path helpers."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import pytest

from onedata_lambda_utils import mount_point, mounted_file_path
from onedata_lambda_utils.oneclient import DEFAULT_MOUNT_POINT, ENV_MOUNT_POINT


def test_mount_point_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_MOUNT_POINT, "/custom/mount")
    assert mount_point() == "/custom/mount"


def test_mount_point_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_MOUNT_POINT, raising=False)
    assert mount_point() == DEFAULT_MOUNT_POINT


def test_mount_point_empty_env_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    # `or` fallback: an empty string is treated as unset.
    monkeypatch.setenv(ENV_MOUNT_POINT, "")
    assert mount_point() == DEFAULT_MOUNT_POINT


def test_mounted_file_path_format(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_MOUNT_POINT, "/mnt/onedata")
    assert mounted_file_path("ABC123") == "/mnt/onedata/.__onedata__file_id__ABC123"


def test_mounted_file_path_respects_mount_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_MOUNT_POINT, "/elsewhere")
    assert mounted_file_path("f1") == "/elsewhere/.__onedata__file_id__f1"
