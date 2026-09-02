"""Smoke tests for the public package surface."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import onedata_lambda_sdk as sdk


def test_all_names_are_importable() -> None:
    for name in sdk.__all__:
        assert hasattr(sdk, name), name


def test_key_public_symbols_are_exported() -> None:
    assert {"run", "per_job", "Job", "JobContext", "JobException"} <= set(sdk.__all__)
