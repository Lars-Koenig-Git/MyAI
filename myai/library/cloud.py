"""Cloud folders: files that lie only online (OneDrive, Dropbox … keep a placeholder until they are opened).

Looking at such a file must never download it: the scan compares only name, size and time for them and never
reads them. Reading one happens when the person opens it; without a connection MyAI says ``ONLY_ONLINE``.
"""

from __future__ import annotations

import os
import stat

ONLY_ONLINE = 'Diese Datei liegt gerade nur in der Cloud.'

# Windows file attributes of a placeholder: its data (or the file itself) comes from the cloud when it is read.
_RECALL = (
    0x00001000  # FILE_ATTRIBUTE_OFFLINE
    | 0x00040000  # FILE_ATTRIBUTE_RECALL_ON_OPEN
    | 0x00400000  # FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
)


def online_only(info):
    """Whether this ``os.stat`` result (or path) is a placeholder whose bytes lie only in the cloud."""
    if not isinstance(info, os.stat_result):
        try:
            info = os.stat(info, follow_symlinks=False)
        except OSError:
            return False
    if not stat.S_ISREG(info.st_mode):
        return False
    return bool(getattr(info, 'st_file_attributes', 0) & _RECALL)
