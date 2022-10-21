#!/usr/bin/env python3

"""
A python library which contains typed classes which should be used 
as guidelines for users wanting to write lambdas which can be later used 
for creating tasks in atm workflows.

"""

__author__ = "Rafał Widziszewski"
__copyright__ = "Copyright (C) 2022 ACK CYFRONET AGH"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import sys
from typing import Any, Dict, Generic, Literal, List, Optional, TypeVar

if sys.version_info < (3, 11):
    from typing_extensions import NotRequired, TypeAlias, TypedDict
else:
    from typing import NotRequired, TypeAlias, TypedDict    


class JobBatchRequestCtx(TypedDict):
    heartbeatUrl: str
    oneproviderDomain: str
    accessToken: str
    timeoutSeconds: int


A = TypeVar("A", bound=TypedDict)


class JobBatchRequest(TypedDict, Generic[A]):
    ctx: JobBatchRequestCtx
    argsBatch: List[A]


FileType: TypeAlias = Literal["REG", "DIR", "SYMLNK"]
ProtectionFlag: TypeAlias = Literal["data_protection", "metadata_protection"]


class Dataset(TypedDict):
    state: Literal["attached", "detached"]
    datasetId: str
    parentId: Optional[str]
    rootFileId: str
    rootFileType: FileType
    rootFilePath: str
    rootFileDeleted: bool
    protectionFlags: List[ProtectionFlag]
    effectiveProtectionFlags: List[ProtectionFlag]
    creationTime: int
    archiveCount: int


class File(TypedDict):
    name: str
    type: FileType
    mode: int
    size: Optional[int]
    atime: int
    mtime: int
    ctime: int
    owner_id: str
    file_id: str
    parent_id: Optional[str]
    provider_id: str
    storage_user_id: str
    storage_group_id: str
    shares: List[str]
    hardlinks_count: int
    index: str


Object: TypeAlias = Dict[str, Any]


class Range(TypedDict):
    end: int
    start: NotRequired[int]
    step: NotRequired[int]


class TimeSeriesMeasurement(TypedDict):
    tsName: str
    timestamp: int
    value: float
