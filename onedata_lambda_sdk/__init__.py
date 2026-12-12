"""The SDK for writing Onedata automation lambdas.

An `Atm` prefix marks a shape that crosses the wire to or from Oneprovider, such as
`AtmFile`. A name without it, such as `Job`, is the SDK's own.
"""

__author__ = "Rafał Widziszewski, Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2022-2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

from .job import Job, JobContext, JobException
from .oneclient import mount_point, mounted_file_path
from .perjob import DEFAULT_MAX_WORKERS, per_job
from .runtime import run
from .stats import TimeSeriesMeasurementBuilder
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
    # Runtime
    "run",
    "per_job",
    "DEFAULT_MAX_WORKERS",
    # Handler API
    "Job",
    "JobContext",
    "JobException",
    # Mounted Oneclient helpers
    "mount_point",
    "mounted_file_path",
    # Wire and contract field types (`Atm*`)
    "AtmException",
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
    # Builders
    "TimeSeriesMeasurementBuilder",
]
