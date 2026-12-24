#!/usr/bin/env bash
# Prepare or repair a Linux MyAI release extracted into its permanent folder.
set -Eeuo pipefail

MYAI_ROOT=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
MYAI_VENV="$MYAI_ROOT/.venv"
MYAI_PYTHON="$MYAI_VENV/bin/python"

fail() {
    printf 'MyAI Linux-Einrichtung fehlgeschlagen: %s\n' "$*" >&2
    exit 1
}

run_step() {
    local label=$1
    shift
    printf '%s\n' "$label"
    if "$@"; then
        return 0
    else
        local result=$?
        fail "$label (Exitcode $result). Bitte Ausgabe prüfen und setup_myai_linux.sh erneut starten."
    fi
}

[[ $(uname -s) == Linux ]] || fail 'Dieses Setup ist für Linux bestimmt.'
[[ $(uname -m) == x86_64 ]] || fail 'Das geprüfte Linux-Paket benötigt x86_64.'

for MYAI_REQUIRED in \
    "$MYAI_ROOT/run_myai.py" \
    "$MYAI_ROOT/start_myai.sh" \
    "$MYAI_ROOT/requirements-demo.lock" \
    "$MYAI_ROOT/requirements-brain-db.lock" \
    "$MYAI_ROOT/tools/install_linux_desktop.py"; do
    [[ -f $MYAI_REQUIRED ]] || fail "Paketdatei fehlt: $MYAI_REQUIRED. Ist der vollständige MyAI-Ordner entpackt?"
done

[[ ! -L $MYAI_VENV ]] || fail "Die private Pythonumgebung darf kein Symlink sein: $MYAI_VENV"
if [[ -e $MYAI_VENV && ! -d $MYAI_VENV ]]; then
    fail "Der Pfad für die private Pythonumgebung ist kein Ordner: $MYAI_VENV"
fi

command -v python3.13 >/dev/null 2>&1 || fail 'Python 3.13 fehlt. Installiere Python 3.13 für Linux und starte dieses Setup erneut.'
python3.13 -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 13) else 1)' \
    || fail 'python3.13 verweist nicht auf Python 3.13.'

if [[ ! -x $MYAI_PYTHON ]]; then
    run_step 'Erzeuge die private MyAI-Pythonumgebung …' python3.13 -m venv "$MYAI_VENV"
fi
[[ -x $MYAI_PYTHON ]] || fail "Die private Pythonumgebung fehlt nach dem Anlegen: $MYAI_PYTHON"
"$MYAI_PYTHON" -c 'import sys; raise SystemExit(0 if sys.prefix != sys.base_prefix else 1)' \
    || fail "Der MyAI-Pythonpfad ist keine private virtuelle Umgebung: $MYAI_PYTHON"

run_step 'Installiere oder repariere die festgelegten Linux-Pakete, jede Datei gegen ihre festgelegte Prüfsumme …' \
    "$MYAI_PYTHON" -m pip --isolated install --disable-pip-version-check \
    --no-cache-dir --no-compile --only-binary=:all: --require-hashes \
    --index-url https://pypi.org/simple \
    -r "$MYAI_ROOT/requirements-demo.lock" \
    -r "$MYAI_ROOT/requirements-brain-db.lock"
run_step 'Prüfe die installierten Python-Abhängigkeiten …' "$MYAI_PYTHON" -m pip --isolated check

run_step 'Mache den MyAI-Starter ausführbar …' chmod u+x "$MYAI_ROOT/start_myai.sh"
run_step 'Registriere MyAI im Linux-Anwendungsmenü …' \
    "$MYAI_PYTHON" -B "$MYAI_ROOT/tools/install_linux_desktop.py"

printf '\nMyAI Linux ist eingerichtet. Starte MyAI über das Anwendungsmenü oder mit:\n  "%s"\n' \
    "$MYAI_ROOT/start_myai.sh"
printf 'Die Pythonumgebung liegt in .venv; persönliche Daten werden beim ersten Start angelegt.\n'
