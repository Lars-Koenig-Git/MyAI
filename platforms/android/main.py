"""Android entry point for the existing MyAI host and configured transports.

No account, provider, model or test transport is installed by this adapter.
Android owns this process. App data and host readiness live outside its code.
"""

import asyncio
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sys
import time


def write_private(path, value):
    """Publish complete readiness/state records without exposing partial JSON."""
    path = Path(path)
    temporary = path.with_suffix('.tmp')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def load_promised_connections(root):
    root = Path(root)
    contract_path = root / 'android_promised_connections.json'
    contract = None
    if contract_path.is_file():
        contract = json.loads(contract_path.read_text(encoding='ascii'))
        if not isinstance(contract, dict) or set(contract) != {
            'microsoft_calendar_client_id',
            'microsoft_mail_client_id',
            'google_calendar',
            'google_drive',
            'google_mail',
        }:
            raise ValueError('Invalid Android promised connections contract')
    connections = {}
    for feature in ('calendar', 'mail'):
        name = f'microsoft_{feature}_client_id'
        config = root / f'android_{name}'
        actual = config.read_text(encoding='ascii') if config.is_file() else None
        if contract is not None:
            promised = contract[name]
            if promised is not None and actual is None:
                raise ValueError(f'Promised Microsoft {feature} client ID is missing from the Android package')
            if promised is not None and not isinstance(promised, str):
                raise ValueError('Invalid Android promised connections contract')
            if actual != promised:
                raise ValueError(f'Android {feature} client ID differs from the promised connections')
        if actual is not None and not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', actual):
            raise ValueError(f'Invalid Microsoft {feature} client ID in the Android package')
        connections[name] = actual
    for feature in ('calendar', 'drive', 'mail'):
        name = f'google_{feature}'
        config = root / f'android_{name}'
        actual = config.read_text(encoding='ascii') if config.is_file() else None
        if actual not in (None, '1'):
            raise ValueError(f'Invalid Google {feature} marker in the Android package')
        enabled = actual == '1'
        if contract is not None and (type(contract[name]) is not bool or contract[name] != enabled):
            raise ValueError(f'Android Google {feature} differs from the promised connections')
        connections[name] = enabled
    return connections


def load_registration(root, connections):
    """{provider: 'eigene' | 'freigegeben' | 'pending' | None}: whose registration the build says its client IDs are.

    'pending' for a provider whose client IDs are built in without a declaration; the app hides that sign-in button.
    """
    built_in = {
        'google': any(connections[f'google_{feature}'] for feature in ('calendar', 'drive', 'mail')),
        'microsoft': any(connections[f'microsoft_{feature}_client_id'] for feature in ('calendar', 'mail')),
    }
    result = {}
    for provider, present in built_in.items():
        marker = Path(root) / f'android_registration_{provider}'
        value = marker.read_text(encoding='ascii') if marker.is_file() else None
        if value not in (None, 'eigene', 'freigegeben'):
            raise ValueError('Invalid registration marker in the Android package')
        result[provider] = 'pending' if value is None and present else value
    return result


def run(root, files, libraries=None, password_prompt=None, join_prompt=None, notice=None):
    root, files = Path(root).resolve(), Path(files).resolve()
    os.umask(0o077)
    dev = None
    if (root / 'android_dev_reload').is_file():
        # Debuggable test builds only: run the verified copy of the sources dev_sync.py pushed.
        from dev_reload import DevSource

        dev = DevSource(root, files)
        try:
            dev_root = dev.prepare()
        except Exception as exc:
            logging.warning('Development sources ignored (%s)', type(exc).__name__)
            dev_root = None
        if dev_root is None:
            dev = None
        else:
            root = dev_root
    sys.path.insert(0, str(root))
    from myai.app.configuration import local_environment
    from myai.app.brain_database import UnlockCancelled

    # Ready/status are inside the same validated app data boundary. Their names
    # are not in the existing explicit personal-backup allowlist.
    data = files / 'myai-data'
    local_environment(data, 0)
    host = data / '.host'
    host.mkdir(mode=0o700, exist_ok=True)
    host.chmod(0o700)
    ready, report = host / 'ready.json', host / 'status.json'
    ready.unlink(missing_ok=True)
    state = {'format': 'myai-android-host-v1', 'status': 'starting'}
    write_private(report, state)
    sock = None
    try:
        from shell_port import bind_stable

        sock, port = bind_stable(host / 'port.json')
        environment = local_environment(data, port)
        environment.pop('TZ', None)
        os.environ.update(environment)
        os.environ['MYAI_RUNTIME'] = 'android'
        connections = load_promised_connections(root)
        for feature in ('calendar', 'mail'):
            name = f'microsoft_{feature}_client_id'
            setting = f'MYAI_ANDROID_{name.upper()}'
            os.environ.pop(setting, None)
            if connections[name] is not None:
                os.environ[setting] = connections[name]
        for feature in ('calendar', 'drive', 'mail'):
            name = f'google_{feature}'
            setting = f'MYAI_ANDROID_{name.upper()}'
            os.environ.pop(setting, None)
            if connections[name]:
                os.environ[setting] = '1'
        for provider, registration in load_registration(root, connections).items():
            setting = f'MYAI_ANDROID_REGISTRATION_{provider.upper()}'
            os.environ.pop(setting, None)
            if registration:
                os.environ[setting] = registration
        google_calendar = connections['google_calendar']
        google_drive = connections['google_drive']
        google_mail = connections['google_mail']
        os.environ.pop('MYAI_ANDROID_LLAMA_LIB', None)
        os.environ.pop('MYAI_ANDROID_MODEL_DIR', None)
        if libraries is not None and (root / 'android_local_llama').is_file():
            model_library = Path(libraries).resolve() / 'libmyai_llama.so'
            if model_library.is_file():
                os.environ['MYAI_ANDROID_LLAMA_LIB'] = str(model_library)
                os.environ['MYAI_ANDROID_MODEL_DIR'] = str(data / 'models')
        os.environ.pop('MYAI_ANDROID_NATIVE_LIBS', None)
        os.environ.pop('MYAI_ANDROID_VOICE', None)
        if libraries is not None:
            os.environ['MYAI_ANDROID_NATIVE_LIBS'] = str(Path(libraries).resolve())
            from myai.app.voice_android import bind_thorsten, readiness

            if all(readiness()):
                try:
                    bind_thorsten()
                except Exception as exc:
                    logging.warning('Android speech adapter initialization failed (%s)', type(exc).__name__)
                    os.environ.pop('MYAI_ANDROID_NATIVE_LIBS', None)
                else:
                    os.environ['MYAI_ANDROID_VOICE'] = '1'
        # Bionic uses the Android system timezone when TZ is absent. Never use
        # the desktop development default for Android fallback dates/times.
        os.environ.pop('TZ', None)
        if hasattr(time, 'tzset'):
            time.tzset()
        # Android's process environment contains its interpreter/library paths;
        # preserve those while disabling inherited proxy and provider secrets.
        for name in list(os.environ):
            if name.lower() in {'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'} or name.endswith(
                ('_API_KEY', '_ACCESS_TOKEN')
            ):
                del os.environ[name]
        if (root / 'android_protected_profile.json').is_file():
            if password_prompt is None:
                raise RuntimeError('Der native Android-Passwortdialog fehlt.')
            from myai.app.brain_database import use_android_prompt

            def prompt(create, error):
                state['status'] = 'locked'
                write_private(report, state)
                result = password_prompt(create, error)
                state['status'] = 'starting'
                write_private(report, state)
                return result

            def ask_join(device, message):
                state['status'] = 'locked'
                write_private(report, state)
                result = join_prompt(device, message)
                state['status'] = 'starting'
                write_private(report, state)
                return result

            use_android_prompt(prompt, ask_join if join_prompt is not None else None, notice)
        import uvicorn
        from myai.app.profile_signin import TICKET_ENV

        signin_ticket = secrets.token_urlsafe(32)
        os.environ[TICKET_ENV] = signin_ticket
        from myai.app.server import create_app

        app = create_app()
        from shell_capability import guard

        if dev is not None:
            from dev_reload import wrap as dev_wrap

        capability = secrets.token_urlsafe(32)
        server = uvicorn.Server(
            uvicorn.Config(
                guard(app if dev is None else dev_wrap(app, dev), capability, google_drive=google_drive),
                host='127.0.0.1',
                port=port,
                log_level='warning',
                access_log=False,
                loop='asyncio',
                lifespan='on',
            )
        )

        async def serve():
            task = asyncio.create_task(server.serve(sockets=[sock]))
            try:
                for _ in range(600):
                    if task.done():
                        await task
                        raise RuntimeError('Server ended during startup')
                    if server.started:
                        state.update(status='serving', port=port)
                        write_private(report, state)
                        ready_data = {'port': port, 'capability': capability}
                        if getattr(app.state, 'redeem_profile_signin', None) is not None:
                            ready_data['signin_ticket'] = signin_ticket
                        for name in ('microsoft_calendar_client_id', 'microsoft_mail_client_id'):
                            if connections[name] is not None:
                                ready_data[name] = connections[name]
                        if google_calendar:
                            ready_data['google_calendar_client'] = True
                        if google_drive:
                            ready_data['google_drive_backup'] = True
                        if google_mail:
                            ready_data['google_mail_client'] = True
                        write_private(ready, ready_data)
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise TimeoutError('Local server startup timed out')
                await task
            finally:
                server.should_exit = True
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        asyncio.run(serve())
        state['status'] = 'stopped'
    except UnlockCancelled:
        state.update(status='cancelled', message='MyAI wurde nicht entsperrt.')
    except Exception as exc:
        # Exception text may contain request details; never put it on screen or
        # into a second log. The private status only identifies the failure kind.
        state.update(
            status='failed',
            error_type=type(exc).__name__,
            message=('Der lokale MyAI-Server konnte nicht starten. Bitte die App schließen und erneut öffnen.'),
        )
    finally:
        ready.unlink(missing_ok=True)
        write_private(report, state)
        if sock is not None:
            sock.close()


if __name__ == '__main__':
    from jnius import autoclass

    activity = autoclass('org.kivy.android.PythonActivity').mActivity
    files = Path(str(activity.getFilesDir().getAbsolutePath()))

    unlock = autoclass('org.kivy.android.BrainUnlock')

    def password_prompt(create, error):
        from myai.app.account_join_start import ALREADY_SET_UP, JoinRequest

        account = not (files / 'myai-data' / 'auth.json').exists()
        link = None if error else unlock.takeLink()  # U7: the QR code from „Gerät hinzufügen“ that opened MyAI
        if account and not error:
            if link is not None:
                return JoinRequest(link=link)  # straight to the sign-in dialog; it waits for the password
            # U7: first start offers a new account or the account from another device.
            choice = unlock.choose(activity)
            if choice < 0:
                return None
            if choice == unlock.LINK:
                return JoinRequest(link=unlock.takeLink())
            if choice == unlock.EXISTING_ACCOUNT:
                return JoinRequest()
        elif link is not None and not account:
            error = ALREADY_SET_UP
        answer = unlock.request(activity, create, account, error)
        if answer is None:
            return None
        raw = bytes(value & 0xFF for value in answer)
        if raw[:1] == bytes((unlock.OTHER_ACCOUNT,)) and len(raw) > 1 and not create and not account:
            # „Anderes Konto …“ after the warning, with this device's own password.
            try:
                return JoinRequest(replace=True, current=raw[1:].decode('utf-8'))
            except UnicodeError:
                return None
        if raw and account:
            from myai.app.profile_signin import decode_account

            return decode_account(raw)
        return raw

    def join_prompt(device, message):
        from myai.app.account_join_start import JoinLink, Scanned

        link = unlock.takeLink()  # scanned while MyAI was searching or waiting
        if link is not None:
            return JoinLink(link)
        answer = unlock.join(activity, device, message, isinstance(device, Scanned))
        if answer is None:
            return None
        raw = bytes(value & 0xFF for value in answer)
        if raw == bytes((0, unlock.LINK)):  # BrainUnlock.LINK_ANSWER
            return JoinLink(unlock.takeLink())
        try:
            return raw.decode('utf-8')
        finally:
            del raw

    run(
        Path(__file__).resolve().parent,
        files,
        Path(str(activity.getApplicationInfo().nativeLibraryDir)),
        password_prompt=password_prompt,
        join_prompt=join_prompt,
        notice=lambda text: unlock.notice(activity, text),
    )
