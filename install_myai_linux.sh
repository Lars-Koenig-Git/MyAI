#!/bin/sh
set -eu
MYAI_PACKAGE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
if ! command -v python3.13 >/dev/null 2>&1; then
    printf '%s\n' 'Bitte Python 3.13 für Linux x64 installieren.' >&2
    exit 1
fi
exec python3.13 -B "$MYAI_PACKAGE/tools/install_desktop_release.py" "$@"
