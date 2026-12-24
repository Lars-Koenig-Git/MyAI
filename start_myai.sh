#!/bin/sh
set -eu
MYAI_PROJECT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ ! -x "$MYAI_PROJECT_DIR/.venv/bin/python" ]; then
    printf '%s\n' 'Die MyAI-Pythonumgebung fehlt. Bitte zuerst die Einrichtung unter README.md → Starten durchführen.'
    exit 1
fi
exec "$MYAI_PROJECT_DIR/.venv/bin/python" "$MYAI_PROJECT_DIR/run_myai.py" --open-browser --password-dialog --protect-new-profile "$@"
