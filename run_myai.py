#!/usr/bin/env python3
"""Start local MyAI with explicitly authorised model requests."""

import argparse
from functools import partial
from getpass import GetPassWarning, getpass
import os
from pathlib import Path
import sys
import traceback
import warnings

try:
    from myai.app.configuration import ROOT, desktop_install_root, local_environment, product_version
    from myai.app.launcher import (
        check_start,
        instance_token,
        print_check,
        run_server,
        running_instance,
        running_version,
        signin_page,
        start_problem,
    )
    from myai.app.brain_database import CREATE_ENV, KEY_FILE
    from myai.app.backup_crypto import _password_bytes
    from myai.app.account_join_start import JoinRequest, join_before_start, move_profile_aside, recover_profile_move
    from myai.app.desktop_password import DesktopDialogUnavailable, ask_join, ask_password, notice
    from myai.app.profile_password import profile_password_opens
    from myai.app.profile_signin import new_account, start_key, start_ticket
    from myai.app.runtime_instance import ProfileLockError, foreground_start
    from myai.app import desktop_start, device_wipe, stay_signed_in
except Exception as error:
    if sys.stderr is not None:
        raise
    # Started without a terminal window: show what is wrong, except at the Windows sign-in.
    if '--background' not in sys.argv:
        from myai.app.message_box import show

        missing = getattr(error, 'name', None) or error
        show(
            f'MyAI ist nicht vollständig eingerichtet. Installiere MyAI noch einmal. Es fehlt: {missing}', problem=True
        )
    raise SystemExit(1) from error

SAVED_REFUSED = 'Dein gemerktes Passwort passt nicht mehr. Gib bitte dein jetziges MyAI-Passwort ein.'


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        desktop_start.show_problem(message)
        super().error(message)


def _terminal_password(*, create, account=False):
    if sys.stdin is None or not sys.stdin.isatty():
        raise ValueError('Das MyAI-Passwort bitte im Desktopdialog oder in einem Terminal eingeben.')
    with warnings.catch_warnings():
        warnings.simplefilter('error', GetPassWarning)
        username = input('MyAI-Benutzername: ') if account else None
        password = getpass('MyAI-Passwort: ')
        if create and password != getpass('MyAI-Passwort wiederholen: '):
            raise ValueError('Die MyAI-Passwörter stimmen nicht überein.')
    return new_account(username, password) if account else _password_bytes(password)


def _profile_password(*, create, dialog, account=False, message=None, other_account=True, stay=None):
    if dialog:
        try:
            return ask_password(create=create, account=account, message=message, other_account=other_account, stay=stay)
        except DesktopDialogUnavailable as exc:
            print(str(exc), file=sys.stderr)
    if message:
        print(message, file=sys.stderr)
    return _terminal_password(create=create, account=account)


def _saved_password(data_dir):
    """„Auf diesem PC angemeldet bleiben“: what opens this profile without asking, and why it does not any more."""
    from myai.app import profile_password

    saved = stay_signed_in.load(data_dir)
    if saved is None:
        return None, None
    # Without the key file no check is possible; a newer password from another device is asked for once.
    outcome = profile_password.prepare_unlock(data_dir, saved.password) if (data_dir / KEY_FILE).is_file() else None
    if outcome in ('ok', 'changed'):
        return saved, None
    stay_signed_in.forget(data_dir)
    newer = profile_password.newer_notice(data_dir) if outcome == 'ok-newer' else None
    return None, newer or SAVED_REFUSED


def _settle_password(data_dir, password, *, dialog, stay=None):
    """U7: before the server starts, the typed password must open this profile.

    Covers a password changed on another device, an unfinished change and a
    profile that still has an older password than the account. Returns the
    password to start with, or None to stop; asks again on a wrong one.
    """
    from myai.app import profile_password

    while True:
        outcome = profile_password.prepare_unlock(data_dir, password)
        if outcome in ('ok', 'ok-newer', 'changed'):
            return password
        if outcome == 'account-only':
            earlier = _profile_password(
                create=False, dialog=dialog, message=profile_password.ACCOUNT_ONLY, other_account=False
            )
            if not isinstance(earlier, bytes):
                return None
            try:
                profile_password.adopt_account_password(data_dir, earlier.decode('utf-8'), password)
                return password
            except (UnicodeError, ValueError, OSError):
                message = 'Das frühere Passwort stimmt nicht. Gib zuerst dein jetziges Passwort ein.'
        else:
            message = profile_password.message(outcome, data_dir)
        answer = _profile_password(create=False, dialog=dialog, message=message, stay=stay)
        if not isinstance(answer, bytes):
            return None
        password = answer.decode('utf-8')


def _instance_file(data_dir):
    """Next to the profile, written by the running MyAI (A4)."""
    return Path(data_dir).resolve().parent / 'myai-instance'


def _keep(data_dir, saved):
    """MyAI opened with this password: keep it for the next start."""
    try:
        stay_signed_in.save(data_dir, saved)
    except OSError as exc:
        print(f'Die Anmeldung ließ sich auf diesem PC nicht merken ({exc}).', flush=True)


def _open_running(args):
    """A4: MyAI already runs (for example in the background): open it instead of a second copy."""
    url = f'http://127.0.0.1:{args.port}'
    if args.open_browser:
        saved = stay_signed_in.load(args.data_dir)
        ticket = None
        if saved is not None:
            ticket = start_ticket(start_key(saved.key, instance_token(_instance_file(args.data_dir))))
        from myai.app.launcher import open_app_window

        if not open_app_window(signin_page(url, ticket)):
            print(f'Bitte im Browser öffnen: {url}', flush=True)
        desktop_start.close_starting()
        running, installed = running_version(args.port), product_version()
        if running and running != installed:
            desktop_start.show_info(
                f'MyAI läuft noch in der bisherigen Fassung {running}. Installiert ist schon {installed}.\n\n'
                'Beende MyAI einmal (links unten auf deinen Namen, dann „MyAI beenden“) und öffne es dann neu.'
            )
    print(f'MyAI läuft bereits: {url}', flush=True)
    return 0


def run():
    try:
        return main()
    except Exception:
        if not desktop_start.without_terminal:
            raise
        traceback.print_exc()
        desktop_start.show_problem('MyAI konnte nicht starten.')
        return 1


def main():
    parser = _Parser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    local_app_data = os.environ.get('LOCALAPPDATA') if os.name == 'nt' else None
    default_data = Path(local_app_data) / 'MyAI' / 'assistant' if local_app_data else ROOT / 'runtime-data/assistant'
    parser.add_argument("--data-dir", type=Path, default=default_data)
    parser.add_argument(
        "--check", action="store_true", help="Startvoraussetzungen prüfen; keine Daten anlegen oder App starten"
    )
    parser.add_argument("--json", action="store_true", help="Startprüfung als JSON ausgeben (mit --check)")
    parser.add_argument("--open-browser", action="store_true", help="Browser öffnen, sobald die lokale App bereit ist")
    parser.add_argument("--password-dialog", action="store_true", help="Das MyAI-Passwort auf dem Desktop eingeben")
    parser.add_argument(
        '--background',
        action='store_true',
        help='Ohne Fenster im Hintergrund laufen, damit Automationen und Abgleich weiterlaufen (Profil ohne Passwort)',
    )
    parser.add_argument(
        "--protect-new-profile", action="store_true", help="Neue Profile standardmäßig mit einem MyAI-Passwort schützen"
    )
    parser.add_argument(
        '--install-voice', action='store_true', help='Geprüfte lokale Sprachdateien für die Desktop-App einrichten'
    )
    parser.add_argument(
        '--voice-cache', type=Path, help='Geprüfte Sprachdateien aus einem absoluten Offline-Ordner lesen'
    )
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument(
        "--create-encrypted-database",
        action="store_true",
        help="In einem neuen Profil die Datenbank verschlüsseln (Entwicklungsfassung)",
    )
    profile.add_argument(
        "--copy-to-protected",
        type=Path,
        metavar="ZIELORDNER",
        help="Das bisherige Profil aus --data-dir in einen neuen geschützten Ordner kopieren",
    )
    profile.add_argument(
        '--background-once',
        action='store_true',
        help='Fälliges Briefing und erlaubte Mailregeln für ein vorhandenes Profil prüfen',
    )
    profile.add_argument(
        '--background-timer',
        choices=('enable', 'disable', 'status'),
        help='Zeitgeber für ein installiertes Desktop-Profil verwalten',
    )
    args = parser.parse_args()
    if args.voice_cache is not None and not args.install_voice:
        parser.error('--voice-cache benötigt --install-voice.')
    if args.install_voice:
        if (
            args.check
            or args.create_encrypted_database
            or args.copy_to_protected is not None
            or args.background_once
            or args.background_timer
        ):
            parser.error('--install-voice kann nicht mit einer Profilaktion oder Startprüfung kombiniert werden.')
        from myai.app.voice_assets_install import install

        try:
            install(args.voice_cache)
        except (OSError, ValueError, KeyError) as exc:
            parser.error(str(exc))
        return 0
    if not 1024 <= args.port <= 65535:
        parser.error("Port muss zwischen 1024 und 65535 liegen")
    if args.json and not args.check:
        parser.error("--json benötigt --check")
    if args.background_timer:
        if args.check:
            parser.error('--background-timer ist getrennt von der Startprüfung.')
        from subprocess import SubprocessError
        from myai.app.desktop_background import configure

        try:
            enabled = configure(desktop_install_root(), args.data_dir, args.background_timer)
        except (ValueError, OSError, SubprocessError) as exc:
            parser.error(str(exc))
        print('MyAI-Hintergrundzeitgeber ist ' + ('eingeschaltet.' if enabled else 'ausgeschaltet.'))
        return 0
    if args.background_once:
        root = desktop_install_root()
        installed = root is not None and args.data_dir.resolve() == (root / 'assistant').resolve()
        if args.check or (not installed and (args.open_browser or args.password_dialog or args.protect_new_profile)):
            parser.error('--background-once verwendet ein vorhandenes Profil ohne Browser oder Passwortdialog.')
        from myai.app.background_once import launch

        try:
            return launch(args.data_dir, args.port)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    background_log = None
    if args.background:
        # The launcher script adds its window options; the background start drops them.
        if args.check:
            parser.error('--background ist getrennt von der Startprüfung.')
        args.open_browser = args.password_dialog = args.protect_new_profile = False
        desktop_start.stay_quiet()
    if not args.check:

        def running():
            return running_instance(args.port, _instance_file(args.data_dir))

        if desktop_start.without_terminal:
            desktop_start.show_starting()
            turn = desktop_start.take_turn(args.data_dir, running)
            if turn == 'busy':
                parser.error(f'MyAI startet gerade schon. {desktop_start.PASSWORD_WAITS}')
        else:
            turn = 'running' if running() else 'start'
        if turn == 'running':
            return _open_running(args)
        if args.background or desktop_start.without_terminal:
            background_log = desktop_start.open_log(args.data_dir)
    if args.background:
        from myai.app.brain_database import DB_NAME
        from myai.app.configuration import ASSISTANT_MARKER

        if not ((args.data_dir / ASSISTANT_MARKER).is_file() and (args.data_dir / DB_NAME).is_file()):
            parser.error('Im Hintergrund startet nur ein eingerichtetes Profil. Bitte MyAI einmal normal öffnen.')
    if args.copy_to_protected is not None:
        if args.check:
            parser.error('--copy-to-protected erstellt eine Kopie und kann nicht mit --check kombiniert werden.')
        from myai.app.brain_migration import copy_profile

        os.umask(0o077)
        try:
            password = _profile_password(create=True, dialog=args.password_dialog)
            if password is None:
                return 0
            copy_profile(args.data_dir, args.copy_to_protected, password.decode('utf-8'))
        except (ValueError, OSError, RuntimeError, EOFError) as exc:
            parser.error(str(exc))
        except GetPassWarning:
            parser.error('Dieses Terminal kann das Passwort bei der Eingabe nicht verbergen.')
        except KeyboardInterrupt:
            return 1
        print(f'Geschützte Profilkopie erstellt. Öffne MyAI anschließend mit --data-dir "{args.copy_to_protected}".')
        return 0
    while True:
        code = _start(args, parser, background_log)
        if args.check or not device_wipe.pending(args.data_dir):
            return code
        # „Alle meine Daten auf diesem Gerät löschen“: MyAI stopped for it. The data goes now, then MyAI
        # starts as the first time (in the background it only deletes and ends).
        try:
            device_wipe.finish(args.data_dir)
        except (OSError, ProfileLockError) as exc:
            problem = f'Die Daten konnten noch nicht ganz gelöscht werden; der nächste Start macht weiter ({exc}).'
            print(problem)
            desktop_start.show_problem(problem)
            return 1
        if background_log is not None:
            background_log.seek(0)  # Windows does not delete an open log: empty it.
            background_log.truncate()
        print('Alle Daten dieses Geräts sind gelöscht.', flush=True)
        if args.background:
            return 0
        print('MyAI startet wie beim ersten Mal.', flush=True)


def _start(args, parser, background_log):
    """One start of the profile: unlock or set up, then run the server until it ends."""
    if not args.check:
        try:
            device_wipe.finish(args.data_dir)  # A deletion the person asked for and that did not end.
        except (OSError, ProfileLockError) as exc:
            parser.error(str(exc))
    if args.data_dir.is_dir():
        recover_profile_move(args.data_dir)  # U7: finish a replace that was interrupted.
    report = check_start(
        args.port,
        data_dir=args.data_dir,
        create_encrypted_database=args.create_encrypted_database,
        protect_new_profile=args.protect_new_profile,
    )
    if args.check or not report['ready']:
        print_check(report, as_json=args.json)
        if not args.check:
            desktop_start.show_problem(start_problem(report))
        return 0 if report['ready'] else 1
    os.umask(0o077)
    database_password = None
    create_profile = report['create_encrypted_database']
    saved, on_ready = None, None
    try:
        if create_profile:
            stay_signed_in.forget(args.data_dir)  # Left over from an earlier profile in this place.
        message = None
        if report['database_mode'] == 'encrypted' and not create_profile:
            saved, message = _saved_password(args.data_dir)
        if saved is not None:
            database_password = saved.password.encode('utf-8')
        elif report['database_mode'] == 'encrypted' and args.background:
            parser.error(
                'Ein Profil mit MyAI-Passwort startet nicht im Hintergrund. Bitte MyAI normal öffnen und entsperren.'
            )
        elif report['database_mode'] == 'encrypted':
            stay = stay_signed_in.Choice() if args.password_dialog and stay_signed_in.available() else None
            account = args.open_browser and not (args.data_dir / 'auth.json').exists()
            while True:
                database_password = _profile_password(
                    create=create_profile, dialog=args.password_dialog, account=account, message=message, stay=stay
                )
                if not isinstance(database_password, JoinRequest):
                    break
                request = database_password
                if request.replace and not profile_password_opens(args.data_dir, request.current or ''):
                    message = 'Das Passwort für dieses Gerät stimmt nicht. Ohne es wird nichts ersetzt.'
                    continue
                # U7: sign in with the account from another device instead of a new one.
                joined = join_before_start(partial(ask_join, stay=stay), replace=request.replace, notice=notice)
                if joined is None:
                    message = None
                    continue  # Back to the start dialog.
                if request.replace:
                    try:
                        joined.join['previous'] = str(move_profile_aside(args.data_dir))
                    except ValueError as exc:
                        message = str(exc)
                        continue
                    stay_signed_in.forget(args.data_dir)
                create_profile, database_password = True, joined
                break
            if database_password is None:
                return 0
            if isinstance(database_password, bytes) and not create_profile:
                settled = _settle_password(
                    args.data_dir, database_password.decode('utf-8'), dialog=args.password_dialog, stay=stay
                )
                if settled is None:
                    return 0
                database_password = settled.encode('utf-8')
            if stay is not None and stay.wanted:
                typed = database_password
                saved = stay_signed_in.new(typed.decode('utf-8') if isinstance(typed, bytes) else typed.password)
                on_ready = partial(_keep, args.data_dir, saved)
        env = local_environment(args.data_dir, args.port)
    except (ValueError, OSError, EOFError) as exc:
        parser.error(str(exc))
    except GetPassWarning:
        parser.error('Dieses Terminal kann das Passwort bei der Eingabe nicht verbergen.')
    except KeyboardInterrupt:
        return 1
    if create_profile:
        env[CREATE_ENV] = '1'
    if args.background:
        env['MYAI_BACKGROUND'] = '1'
    desktop_start.show_starting()
    print(f"MyAI: http://127.0.0.1:{args.port}", flush=True)
    print(
        "Schlüssel werden lokal verschlüsselt gespeichert. Senden verwendet deinen eingerichteten Anbieter.", flush=True
    )
    if database_password is not None:
        print('Geschütztes Profil mit verschlüsselter Datenbank und Anhängen.', flush=True)
    else:
        print("Gespräche, Notizen und Termine liegen lokal in SQLite, noch ohne Brain-Verschlüsselung.", flush=True)
    try:
        with foreground_start(env['MYAI_DEMO_DATA_DIR']):
            return run_server(
                env,
                args.port,
                open_browser=args.open_browser,
                database_password=database_password,
                background_log=background_log,
                instance_file=_instance_file(args.data_dir),
                saved_key=saved.key if saved is not None else None,
                on_ready=on_ready,
            )
    except ProfileLockError as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
