"""Process permitted desktop background work without opening an HTTP listener."""

import asyncio
from contextlib import suppress
import logging
import subprocess
import sys

from myai.app.backup_journal import DIRECTORY as RESTORE_JOURNAL, _is_link
from myai.app.brain_database import DB_NAME, profile_mode
from myai.app.configuration import (
    ASSISTANT_MARKER,
    ROOT,
    _environment,
    require_demo_environment,
    validate_data_directory,
)
from myai.app import desktop_closed_notice as closed_notice
from myai.app import device_wipe
from myai.app.runtime_instance import ProfileBusyError, ProfileLockError, acquire, close, foreground_gate

logger = logging.getLogger(__name__)
_MAIL_CYCLES_PER_WAKE = 4
_MAIL_WAKE_SECONDS = 120


def launch(data_dir, port):
    directory = validate_data_directory(data_dir)
    if not (directory / ASSISTANT_MARKER).is_file():
        return 0
    return subprocess.run(
        [sys.executable, '-X', 'utf8', '-B', '-m', 'myai.app.background_once'],
        cwd=ROOT,
        env=_environment(directory, port),
        stdin=subprocess.DEVNULL,
    ).returncode


async def _process_due_mail(owner_exists):
    from myai.mail_away import background_tick as answer_while_away
    from myai.mail_watch import background_check as watch_mail
    from myai.mail_workflows import background_check

    clock = asyncio.get_running_loop().time
    deadline = clock() + _MAIL_WAKE_SECONDS
    # Abwesenheit: one pass, within the same limits; what is left waits for the next wake.
    try:
        async with asyncio.timeout_at(deadline):
            await answer_while_away(owner_exists)
    except TimeoutError:
        logger.debug('Weitere Mails für die Abwesenheit bleiben für den nächsten Hintergrundlauf vorgemerkt.')
    # „Aufpasser fürs Postfach“: one look, within the same limits.
    try:
        async with asyncio.timeout_at(deadline):
            await watch_mail(owner_exists)
    except TimeoutError:
        logger.debug('Weitere neue Mails sieht der Aufpasser beim nächsten Hintergrundlauf an.')
    # Preserve the first cycle's normal time limits. Cap any additional work
    # so a burst of mail cannot keep the desktop profile locked for minutes.
    if await background_check(owner_exists) is None or clock() >= deadline:
        return
    try:
        async with asyncio.timeout_at(deadline):
            for _ in range(_MAIL_CYCLES_PER_WAKE - 1):
                if await background_check(owner_exists) is None:
                    break
    except TimeoutError:
        # The existing queue keeps unfinished work for the next wake.
        logger.debug('Weitere fällige Mails bleiben für den nächsten Hintergrundlauf vorgemerkt.')


async def _mail_until_foreground(directory, owner_exists):
    work = asyncio.create_task(_process_due_mail(owner_exists))
    try:
        while not work.done():
            try:
                with foreground_gate(directory):
                    pass
            except ProfileBusyError:
                # A queued mail survives cooperative cancellation and can resume
                # from the running app, with the normal per-rule checks.
                if work.cancel():
                    with suppress(asyncio.CancelledError):
                        await work
                    return
                break
            await asyncio.wait({work}, timeout=0.1)
        return work.result()
    finally:
        if not work.done():
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)


async def run():
    directory = require_demo_environment()
    try:
        with foreground_gate(directory):
            acquire(directory)
    except ProfileLockError as exc:
        print(exc, file=sys.stderr)
        return 0
    try:
        if device_wipe.pending(directory):
            return 0  # The person asked to delete this profile: no mail, no briefing, the next start deletes it.
        journal = directory / RESTORE_JOURNAL
        if _is_link(journal) or (journal.exists() and (not journal.is_dir() or any(journal.iterdir()))):
            return 0
        if not (directory / DB_NAME).is_file():
            return 0
        protected = profile_mode(directory) != 'sqlite'
        if protected and not closed_notice.load(directory / closed_notice.FILENAME):
            print('Für einen Hintergrundlauf ohne Hinweisfreigabe muss das geschützte Profil in MyAI geöffnet sein.')
            return 0

        from myai.app.guard import install_demo_guard
        from myai.app.network import ContextThreadPoolExecutor

        asyncio.get_running_loop().set_default_executor(ContextThreadPoolExecutor())
        install_demo_guard(allow_model_network=True, data_dir=directory)
        if protected:
            closed_notice.deliver_due(directory)
            return 0

        from myai.app.brain_database import open_database

        open_database()
        from myai.base.auth import AuthManager
        from myai.base.database import SessionLocal, engine
        from sqlalchemy.exc import SQLAlchemyError
        from myai.app.backup_gate import BackupBusy
        from myai.app import briefing_schedule as briefing
        from myai.automation_pause import init_store as init_automation_pause
        from myai.mail_watch import init_store as init_mail_watch

        try:
            manager = AuthManager()
            if not manager.users:
                return 0

            def owner_exists(owner):
                return owner in manager.users

            succeeded = True
            try:
                with SessionLocal.begin() as db:
                    briefing.init_store(db)
                    init_automation_pause(db)  # the planners ask for „Alle anhalten“
                    init_mail_watch(db)
                now = briefing._now()
                briefing.refresh_closed_notices(now, owner_exists=owner_exists)
                briefing.prepare_due(now, owner_exists=owner_exists)
                briefing.notify_ready(now, owner_exists=owner_exists)
            except (BackupBusy, SQLAlchemyError, ValueError):
                logger.warning('Das geplante Briefing konnte diesmal nicht verarbeitet werden.')
                succeeded = False
            try:
                await _mail_until_foreground(directory, owner_exists)
            except (BackupBusy, ProfileLockError, SQLAlchemyError, ValueError):
                logger.warning('Die automatische Mailprüfung konnte diesmal nicht verarbeitet werden.')
                succeeded = False
            return 0 if succeeded else 1
        finally:
            engine.dispose()
    finally:
        close()


if __name__ == '__main__':
    # On Windows, create asyncio's loopback self-pipe before installing the guard.
    raise SystemExit(asyncio.run(run()))
