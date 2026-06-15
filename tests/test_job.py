"""Tests for the handler API value types: Job immutability and the JobContext raw escape hatch."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import dataclasses

import pytest

from onedata_lambda_utils import Job
from onedata_lambda_utils.testing import build_job_context


def test_job_holds_args_and_trace_id() -> None:
    job = Job(args={"x": 1}, trace_id="t-1")

    assert job.args == {"x": 1}
    assert job.trace_id == "t-1"


def test_job_is_frozen() -> None:
    job = Job(args={"x": 1}, trace_id="t")

    with pytest.raises(dataclasses.FrozenInstanceError):
        job.trace_id = "other"


def test_job_context_raw_is_an_escape_hatch() -> None:
    rc = build_job_context(config={"k": "v"})

    assert rc.context.raw["config"] == {"k": "v"}
    assert rc.context.raw["logLevel"] == "info"
    assert rc.context.raw["userId"] == rc.context.user_id
