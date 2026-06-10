"""
Utility library for writing Onedata Automation lambdas.

Public surface: the handler API (`AtmJob`, `AtmJobContext`), the Onedata field
types, and the time-series measurement builder. The contract runtime (`run`) and the
per-job adapter (`per_job`) are added as the rewrite progresses.
"""

from .job import AtmJob, AtmJobContext
from .perjob import per_job
from .runtime import run
from .stats import AtmTimeSeriesMeasurementBuilder
from .types import (
    AtmDataset,
    AtmException,
    AtmFile,
    AtmGroup,
    AtmObject,
    AtmRange,
    AtmTimeSeriesMeasurement,
    FileType,
    InheritancePath,
    LogLevel,
    ProtectionFlag,
)

__all__ = [
    # runtime
    "run",
    "per_job",
    # handler API
    "AtmJob",
    "AtmJobContext",
    "AtmException",
    # field types
    "AtmObject",
    "AtmDataset",
    "AtmFile",
    "AtmGroup",
    "AtmRange",
    "AtmTimeSeriesMeasurement",
    "FileType",
    "ProtectionFlag",
    "InheritancePath",
    "LogLevel",
    # builders
    "AtmTimeSeriesMeasurementBuilder",
]
