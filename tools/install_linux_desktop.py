#!/usr/bin/env python3
"""Install a per-user application-menu shortcut to this MyAI checkout."""

import os
from pathlib import Path
import sys


def main():
    if not sys.platform.startswith('linux'):
        raise ValueError('Dieser Eintrag ist nur für Linux vorgesehen.')
    root = Path(__file__).resolve().parent.parent
    launcher = root / 'start_myai.sh'
    if not launcher.is_file() or not os.access(launcher, os.X_OK):
        raise ValueError(f'Der ausführbare MyAI-Starter fehlt: {launcher}')
    raw_data_home = os.environ.get('XDG_DATA_HOME')
    data_home = Path(raw_data_home) if raw_data_home else Path.home() / '.local/share'
    if not data_home.is_absolute():
        raise ValueError('XDG_DATA_HOME muss ein absoluter Pfad sein.')
    install_entry(launcher, data_home / 'applications' / 'myai-local.desktop', 'MyAI')
    print('Der Eintrag verwendet diesen Arbeitsordner und benötigt die vorhandene .venv.')


def install_entry(launcher, destination, name):
    path = str(launcher)
    if any(c in path for c in '\n\r\x00'):
        raise ValueError('Der Starterpfad darf keine Zeilenumbrüche enthalten.')
    # Exec quoting is parsed after the desktop file's own string escaping.
    # Percent remains a field code inside quotes, so it is doubled as well.
    quoted = (
        path.replace('\\', '\\\\\\\\')
        .replace('"', '\\\\"')
        .replace('`', '\\\\`')
        .replace('$', '\\\\$')
        .replace('%', '%%')
    )
    content = (
        f'[Desktop Entry]\nType=Application\nName={name}\n'
        'Comment=Lokalen MyAI-Assistenten starten\n'
        f'Exec=/bin/sh "{quoted}"\nTerminal=true\nCategories=Utility;\n'
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open('x', encoding='utf-8', newline='\n') as entry:
            entry.write(content)
    except FileExistsError:
        if destination.is_symlink() or not destination.is_file() or destination.read_text(encoding='utf-8') != content:
            raise ValueError(f'Datei bereits vorhanden und nicht identisch: {destination}')
        print(f'MyAI ist bereits im Anwendungsmenü eingerichtet: {destination}')
        return
    print(f'MyAI-Eintrag angelegt: {destination}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, UnicodeError, ValueError) as exc:
        print(f'Einrichtung fehlgeschlagen: {exc}', file=sys.stderr)
        sys.exit(1)
