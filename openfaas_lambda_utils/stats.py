"""This module provides utilities for collecting time series statistics."""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2022 ACK CYFRONET AGH"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"


import dataclasses
import sys
import time
from typing import List, NamedTuple, Optional

from .types import AtmTimeSeriesMeasurement

if sys.version_info < (3, 11):
    from typing_extensions import Self, _AnnotatedAlias
else:
    from typing import Self, _AnnotatedAlias


@dataclasses.dataclass
class AtmStatsCounter:
    """Base class for time series statistics counters.
    
    To collect time series statistics derived classes must declare all measurements 
    as fields of type 'int' or 'float' annotated with 'AtmTimeSeriesMeasurementSpec' 
    metadata. 
    AtmTimeSeriesMeasurementSpec.name is optional and if not provided the name 
    of the field will be used when generating measurements. 
    
    Example usage:
    >>> import dataclasses
    >>> import pprint
    >>> from typing import Annotated
    >>>
    >>> from openfaas_lambda_utils.stats import AtmStatsCounter, AtmTimeSeriesMeasurementSpec
    >>>
    >>>
    >>> @dataclasses.dataclass
    >>> class StatsCounter(AtmStatsCounter):
    >>>    files_processed: Annotated[
    >>>        int, AtmTimeSeriesMeasurementSpec(name="filesProcessed", unit=None)
    >>>    ] = 0
    >>>    throughput: Annotated[
    >>>        int, AtmTimeSeriesMeasurementSpec(unit="Bytes per sec.")
    >>>    ] = 0
    >>>
    >>>
    >>> stats = StatsCounter(throughput=13)
    >>> stats.files_processed += 1
    >>> stats.update(StatsCounter(throughput=130, files_processed=3))
    >>> pprint.pprint(stats.as_measurements(timestamp=100))

        [{'timestamp': 100, 'tsName': 'filesProcessed', 'value': 4},
         {'timestamp': 100, 'tsName': 'throughput', 'value': 143}]
    """

    def update(self, other: Self) -> None:
        for field in dataclasses.fields(self):
            self_value = getattr(self, field.name)
            other_value = getattr(other, field.name)

            setattr(self, field.name, self_value + other_value)

    def reset(self) -> None:
        for field in dataclasses.fields(self):
            setattr(self, field.name, 0)

    def as_measurements(
        self, *, timestamp: Optional[int] = None
    ) -> List[AtmTimeSeriesMeasurement]:
        """Generates time series measurements ready to be sent/streamed to Oneprovider."""

        if timestamp is None:
            timestamp = int(time.time())

        measurements = []
        for field in dataclasses.fields(self):
            field_value = getattr(self, field.name)
            if field_value:
                measurement: AtmTimeSeriesMeasurement = {
                    "tsName": _infer_ts_name(field),
                    "timestamp": timestamp,
                    "value": field_value,
                }
                measurements.append(measurement)

        return measurements

    def __bool__(self) -> bool:
        return any(getattr(self, field.name) for field in dataclasses.fields(self))


class AtmTimeSeriesMeasurementSpec(NamedTuple):
    """Metadata describing exact time series measurement specification."""
    unit: Optional[str]
    name: Optional[str] = None


def _infer_ts_name(field: dataclasses.Field) -> str:
    ts_name = None

    if isinstance(field.type, _AnnotatedAlias):
        for metadata in field.type.__metadata__:
            if isinstance(metadata, AtmTimeSeriesMeasurementSpec):
                ts_name = metadata.name

    return ts_name if ts_name else field.name
