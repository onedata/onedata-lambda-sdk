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
from typing import Generic, Literal, List, TypeVar

if sys.version_info < (3, 11):
    from typing_extensions import TypedDict    
else:
    from typing import TypedDict    


class JobBatchRequestCtx(TypedDict):
    heartbeatUrl: str
    oneproviderDomain: str
    accessToken: str
    timeoutSeconds: int


A = TypeVar("A", bound=TypedDict)


class JobBatchRequest(TypedDict, Generic[A]):
    ctx: JobBatchRequestCtx
    argsBatch: List[A]


class Dataset(TypedDict):
    state: Literal["attached", "detached", "detached"]
    datasetId: str
    parentId: str
    rootFileId: str
    rootFileType: Literal["REG", "DIR", "SYMLINK"]
    rootFilePath: str
    rootFileDeleted: bool
    protectionFlags: Literal["data_protection", "metadata_protection"]
    effectiveProtectionFlags: Literal["data_protection", "metadata_protection"]
    creationTime: int
    archiveCount: int


class File(TypedDict):
    name: str
    type: Literal["REG", "DIR", "SYMLINK"]
    mode: int
    size: int
    atime: int
    mtime: int
    ctime: int
    owner_id: str
    file_id: str
    parent_id: str
    storage_user_id: str
    storage_group_id: str
    shares: List[str]
    hardlinks_count: int
    index: str
