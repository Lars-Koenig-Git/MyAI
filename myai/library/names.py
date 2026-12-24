"""Names in the MyAI-Ordner: real names, safe on every system, and „kasse (2).csv“ for a taken one.

A file keeps the name the person gave it, by the rule of „Herunterladen“ (``android_downloads.file_name``,
the same as ``myaiDownload.js``). A folder (a project) loses what Windows forbids as a space: „Café/Bar“ →
„Café Bar“. Names Windows keeps for devices (CON, NUL, COM1 …) get a „_“. Names are compared without
upper and lower case, as Windows does.
"""

from __future__ import annotations

import re
import unicodedata

from myai.android_downloads import file_name

NAME_CHARS = 150
# Windows keeps these for devices, with any ending („con.txt“ too).
_DEVICES = re.compile(r'(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?')
_FORBIDDEN = re.compile(r'[\\/:*?"<>|]+')


def _device(name):
    """„CON.txt“ → „CON_.txt“: Windows would open a device instead of the file."""
    found = _DEVICES.fullmatch(name)
    return f'{found.group(1)}_{found.group(2) or ""}' if found else name


def file(raw):
    """The name of one file in the folder; never empty, never a path."""
    return _device(file_name(str(raw or '')))


def folder(raw):
    """The name of one folder (a project or a folder in it): „Café/Bar“ → „Café Bar“."""
    name = unicodedata.normalize('NFC', str(raw or ''))
    name = ''.join(' ' if unicodedata.category(char).startswith('C') else char for char in name)
    name = re.sub(' {2,}', ' ', _FORBIDDEN.sub(' ', name)).strip(' .')
    return _device(name[:NAME_CHARS].rstrip(' .')) or 'Ohne Namen'


def same(one, other):
    return one.casefold() == other.casefold()


def numbered(name, number):
    """„kasse.csv“, 2 → „kasse (2).csv“; the ending stays."""
    stem, dot, ending = name.rpartition('.')
    if not dot or not stem:
        return f'{name} ({number})'
    return f'{stem} ({number}).{ending}'


def free(name, taken):
    """``name`` or the first „name (n)“ not in ``taken`` (names compared without case)."""
    used = {item.casefold() for item in taken}
    candidate, number = name, 1
    while candidate.casefold() in used:
        number += 1
        candidate = numbered(name, number)
    return candidate


# Where a file belongs in the folder (the „Wunschpfad“). Parts are folder names, then the file name.
PROJECTS = 'Projekte'
CHATS = 'Chats'
FROM_CHATS = 'Aus Chats'


def in_project(project_name, display_name, folders=()):
    return (PROJECTS, folder(project_name), *(folder(part) for part in folders), file(display_name))


def from_project_chat(project_name, display_name):
    return (PROJECTS, folder(project_name), FROM_CHATS, file(display_name))


def from_chat(month, display_name):
    """``month`` as „2026-12“: attachments of chats without a project, by month."""
    return (CHATS, month, file(display_name))
