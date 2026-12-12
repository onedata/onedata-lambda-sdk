"""The paths of files under the Oneclient mount, for lambdas that read files through it.

The mount point is `ONECLIENT_MOUNT_POINT`, the variable that the runtime waits on.
"""

__author__ = "Bartosz Walkowicz"
__copyright__ = "Copyright (C) 2026 Onedata (onedata.org)"
__license__ = "This software is released under the MIT license cited in LICENSE.txt"

import os
from typing import Final


# Environment variable carrying the Oneclient mount point (set by the platform).
ENV_MOUNT_POINT: Final[str] = "ONECLIENT_MOUNT_POINT"

# Fallback used only for local dev / tests; in production the platform always sets the env.
DEFAULT_MOUNT_POINT: Final[str] = "/mnt/onedata"


def mount_point() -> str:
    """
    The Oneclient mount point, read from the environment at call time.

    Falls back to `DEFAULT_MOUNT_POINT` for local dev/tests; in production the platform
    always sets `ONECLIENT_MOUNT_POINT`. Read at call time (not import time) so tests can
    point the mount elsewhere via the environment.
    """
    return os.environ.get(ENV_MOUNT_POINT) or DEFAULT_MOUNT_POINT


def mounted_file_path(file_id: str) -> str:
    """
    Absolute path of a file, by its id, under the Oneclient mount.

    Oneclient exposes every file at a stable id-based path
    (`<mount>/.__onedata__file_id__<id>`), so a lambda can open a file knowing only its id,
    without resolving its logical location.
    """
    return f"{mount_point()}/.__onedata__file_id__{file_id}"
