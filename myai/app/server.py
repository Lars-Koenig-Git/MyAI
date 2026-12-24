"""MyAI's local server: one start function puts the start steps in order, then the application is built.

Importing this module does nothing: no lock, no deleting, no database. Every way to run MyAI (PC launcher,
Windows server, Android, the browser checks) calls :func:`create_app` exactly once per process.
"""

import asyncio
from contextlib import asynccontextmanager, suppress
from functools import partial
from importlib import import_module
import logging
import os

from myai.app.backup_journal import recover_pending_restores
from myai.app.brain_database import engine_options, journal_opener, open_database, prepare, upgrade_media
from myai.app.brain_json import verify_files
from myai.app.configuration import clear_private_temp, require_demo_environment
from myai.app.device_wipe import finish as finish_device_wipe
from myai.app.guard import install_demo_guard
from myai.app.runtime_instance import acquire

# The routers in the order they are added; an earlier route wins over a later one with the same path.
ROUTERS = (
    ('myai.assistant', 'router'),
    ('myai.answer_rewrite', 'router'),
    ('myai.app.android_model_install', 'router'),
    ('myai.app.packages.routes', 'router'),
    ('myai.app.table_routes', 'router'),
    ('myai.local_models', 'router'),
    ('myai.document_collaboration', 'router'),
    ('myai.document_images', 'router'),
    ('myai.pdf_routes', 'router'),
    ('myai.agent_work_routes', 'router'),
    ('myai.drive_backup', 'router'),
    ('myai.app.composer_drafts', 'router'),
    ('myai.app.briefing_schedule', 'router'),
    ('myai.app.backup_routes', 'router'),
    ('myai.app.device_preview_routes', 'router'),
    ('myai.app.account_join_routes', 'public_router'),
    ('myai.app.account_join_routes', 'router'),
    ('myai.search_settings', 'router'),
    ('myai.data_services', 'router'),
    ('myai.web_sites', 'router'),
    ('myai.mail_accounts', 'router'),
    ('myai.mail_send', 'router'),
    ('myai.mail_compose', 'router'),
    ('myai.calendar_write', 'router'),
    ('myai.mail_workflows', 'router'),
    ('myai.mail_watch', 'router'),
    ('myai.mail_away', 'router'),
    ('myai.mail_query', 'router'),
    ('myai.mail_attachments', 'router'),
    ('myai.mail_change', 'router'),
    ('myai.context_preferences', 'router'),
    ('myai.action_log', 'router'),
    ('myai.self_report', 'router'),
    ('myai.contact_tool', 'router'),
    ('myai.persona_rights', 'router'),
    ('myai.schedules', 'router'),
    ('myai.automation_flow_store', 'router'),
    ('myai.theme_routes', 'router'),
    ('myai.coding_routes', 'router'),
    ('myai.terminal_routes', 'router'),
    ('myai.phone_notices', 'router'),
    ('myai.away_notices', 'router'),
    ('myai.waiting_for_you', 'router'),
    ('myai.start_page', 'router'),
    ('myai.usage_costs', 'router'),
    ('myai.automation_pause', 'router'),
    ('myai.data_clear', 'router'),
    ('myai.about_me', 'router'),
    ('myai.prompts', 'router'),
    ('myai.turn_preview', 'router'),
    ('myai.trash', 'router'),
    ('myai.assistant_name', 'router'),
    ('myai.chat_export', 'router'),
    ('myai.android_downloads', 'router'),
    ('myai.app.background_mode', 'router'),
    ('myai.perspectives', 'router'),
    ('myai.model_roles', 'router'),
    ('myai.reminders', 'router'),
    ('myai.role_images', 'router'),
    ('myai.app.voice_routes', 'router'),
    ('myai.app.mcp_routes', 'router'),
    ('myai.photos.routes', 'router'),
    ('myai.photos.remote_routes', 'router'),
    ('myai.library.routes', 'router'),
)

_started = False


def start():
    """Run the start steps in their fixed order and return the data folder and the unlocked profile.

    Each step needs the one before: only the locked profile may be tidied, only the unlocked one recovered,
    and the database opens only after an interrupted restore was rolled back and the files were checked.
    A corrupt restore journal or a profile that does not open stops the start here, before any data is read.
    """
    global _started
    if _started:
        raise RuntimeError('MyAI ist in diesem Prozess schon gestartet.')
    _started = True
    data = require_demo_environment()
    acquire(data)
    clear_private_temp(data)
    # „Alle meine Daten auf diesem Gerät löschen“: a start without the launcher finishes it here, before the
    # profile opens, and then starts as the first time.
    finish_device_wipe(data, locked=True)
    credentials = prepare(data)
    recover_pending_restores(data, open_database=journal_opener())
    verify_files(data)
    upgrade_media()
    install_demo_guard(allow_model_network=True, data_dir=data)
    existing_profile = (data / 'app.db').is_file()
    # P05: the database opens only now, after unlocking and recovery, and moves old data to the current format.
    open_database()
    if existing_profile:
        _finish_device_syncs(data)
    return data, credentials


def _finish_device_syncs(data):
    """Device syncs a crash interrupted are finished before anything else reads memory, settings or skills."""
    from myai.base.database import SessionLocal
    from myai.services.memory.skills import SkillsManager
    from myai.engine.constants import USER_PREFS_FILE
    from myai.app.device_memory_recovery import (
        finish_memory_sync,
        finish_preference_sync,
        pending_memory_sync,
        pending_preference_sync,
    )
    from myai.app.device_skill_bundle_recovery import finish_bundle_sync

    if pending_memory_sync(SessionLocal):
        from myai.engine.memory import MemoryManager

        finish_memory_sync(SessionLocal, MemoryManager(str(data)))
    if pending_preference_sync(SessionLocal):
        finish_preference_sync(SessionLocal, USER_PREFS_FILE)
    skills = SkillsManager(str(data))
    with skills.transaction:
        finish_bundle_sync(SessionLocal, skills)


def create_app():
    """Start MyAI (:func:`start`) and build the application; the uvicorn factory of every entry."""
    data, credentials = start()
    # 14a A3: on the PC a table file is prepared in a child process of its own (phone and Windows: in a thread).
    from myai.tables import jobs

    jobs.use_processes(True)
    from myai.app.application import app
    from myai.briefing import router as briefing_router
    from myai.base.database import SessionLocal
    from myai.app.account_join_service import watch_passwords
    from myai.app import stay_signed_in
    from myai.app.profile_signin import START_KEY_ENV, TICKET_ENV, begin

    # U7: every checked password keeps the join verifier and the account key current, also the start sign-in.
    from myai.app.account_password import configure as configure_account

    configure_account(SessionLocal, data)
    watch_passwords(app.state.auth_manager, SessionLocal)
    app.state.redeem_profile_signin = begin(
        app.state.auth_manager,
        os.environ.pop(TICKET_ENV, None),
        credentials,
        bytes.fromhex(os.environ.pop(START_KEY_ENV, '')),
    )

    def forget_signin():
        """Signing out ends „Auf diesem PC angemeldet bleiben“: the next start asks for the password."""
        app.state.redeem_profile_signin = None
        return stay_signed_in.forget(data)

    app.state.signin_remembered = lambda: stay_signed_in.remembered(data)
    app.state.forget_signin = forget_signin
    app.state.pending_join = getattr(credentials, 'join', None)
    del credentials
    from myai.app.configuration import product_version
    from myai.app.packages import official
    from myai.app.packages.store import PackageStore

    build = product_version()
    app.state.packages = PackageStore(
        data,
        int(build) if build.isascii() and build.isdecimal() else 0,
        list_url=official.LIST_URL,
        public_key=official.PUBLIC_KEY,
    )
    # Connector endpoints can contain private identifiers in their path.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("mcp").setLevel(logging.CRITICAL)

    from myai.app.boundary import DemoBoundary

    app.add_middleware(DemoBoundary)
    app.include_router(briefing_router)
    if engine_options() is not None:
        from myai.engine.upload_limits import ICS_MAX_BYTES, get_chat_upload_max_bytes
        from myai.app.multipart import MemoryMultipart

        app.add_middleware(MemoryMultipart, upload_limit=get_chat_upload_max_bytes(), calendar_limit=ICS_MAX_BYTES)
    from myai.app.backup_gate import BackupGateMiddleware

    app.add_middleware(BackupGateMiddleware)
    for module, name in ROUTERS:
        app.include_router(getattr(import_module(module), name))
    app.router.lifespan_context = partial(_assistant_lifespan, outer=app.router.lifespan_context, data_dir=data)
    return app


@asynccontextmanager
async def _assistant_lifespan(application, *, outer, data_dir):
    from myai.app.briefing_schedule import init_store as init_briefing_schedule, run_scheduler
    from myai.app.composer_drafts import init_store as init_composer_drafts
    from myai.app.device_preview_routes import close_all as close_device_previews, manual_active
    from myai.app.device_sync_runner import DeviceSyncRunner
    from myai.app.device_sync_store import init_store
    from myai.app.network import ContextThreadPoolExecutor
    from myai.automation_pause import init_store as init_automation_pause
    from myai.base.database import SessionLocal
    from myai.mail_away import run_background as run_away_replies
    from myai.mail_workflows import run_background_checks
    from myai.mail_watch import init_store as init_mail_watch
    from myai.automation_flow_store import init_store as init_automation_flows
    from myai.computer_use import init_store as init_computer_use
    from myai.photos.caption import init_store as init_photo_captions
    from myai.photos.people import init_store as init_photo_people
    from myai.theme_customizer import init_store as init_theme_customizer
    from myai.coding_routes import init_store as init_coding_workspaces
    from myai.terminal_routes import init_store as init_terminal
    from myai.away_notices import init_store as init_away_notices, run as run_away_notices
    from myai.phone_notices import init_store as init_phone_notices
    from myai.reminders import init_store as init_reminders, run_reminders
    from myai.schedules import init_store as init_schedules, run_scheduler as run_schedules
    from myai.data_budget import init_store as init_data_budget
    from myai.usage_costs import init_store as init_usage_costs

    # asyncio's getaddrinfo otherwise drops ContextVars in its DNS worker.
    # This is our own process/loop; other MyDL services remain untouched.
    asyncio.get_running_loop().set_default_executor(ContextThreadPoolExecutor(thread_name_prefix="myai-network"))
    from myai.agent_work import recover
    from myai.agent_work_routes import PROCESS_ID

    recover(PROCESS_ID)
    # runtime_instance already holds the exclusive profile lock.
    from myai.mail_send_approval import recover_interrupted
    from myai.calendar_write import recover_interrupted as recover_calendar_writes

    recover_interrupted()
    recover_calendar_writes()
    from myai.action_log import recover as recover_protocol

    recover_protocol()
    from myai.permission_ask import lapse_stale_questions, renew_consent

    from myai.prompts import adopt_answer_style

    # Rights given under an older, narrower card wording are asked for again, once; what was „Antwortstil“ becomes
    # „Eigene Regeln“. Never stops the start.
    for renew in (lapse_stale_questions, renew_consent, adopt_answer_style):
        try:
            renew()
        except Exception:
            logging.getLogger(__name__).warning("Ein Schritt beim Start ist nicht gelungen.", exc_info=True)
    async with outer(application):
        from myai.app.application import skills_manager
        from myai.engine.ai_interaction import _memory_manager
        from myai.api.prefs_routes import PREFS_FILE
        from myai.engine.constants import GENERATED_IMAGES_DIR
        from myai.app.device_gallery_files import DeviceGalleryFiles
        from myai.app.device_upload_store import DeviceUploadStore

        with SessionLocal.begin() as db:
            init_store(db)
            init_composer_drafts(db)
            init_briefing_schedule(db)
            init_reminders(db)
            init_schedules(db)
            init_automation_flows(db)
            init_computer_use(db)
            init_photo_captions(db)
            init_photo_people(db)
            init_theme_customizer(db)
            init_coding_workspaces(db)
            init_terminal(db)
            init_phone_notices(db)
            init_away_notices(db)
            init_usage_costs(db)
            init_data_budget(db)
            init_automation_pause(db)
            init_mail_watch(db)
        application.state.device_memory = _memory_manager
        application.state.device_uploads = DeviceUploadStore(application.state.upload_handler)
        application.state.device_gallery = DeviceGalleryFiles(SessionLocal, GENERATED_IMAGES_DIR)
        application.state.device_skills = skills_manager
        with suppress(OSError):
            await asyncio.to_thread(application.state.device_gallery.prune_abandoned)
        from myai.chat_delete import tidy_later

        # CA2b: files of deleted messages that had to wait a day. Beside the start, never in its way.
        tidy_later(application.state.upload_handler)
        application.state.device_preferences_path = PREFS_FILE
        runner = DeviceSyncRunner(
            SessionLocal,
            manual_active,
            memory_manager=_memory_manager,
            upload_store=application.state.device_uploads,
            preferences_path=PREFS_FILE,
            gallery_store=application.state.device_gallery,
            skills_manager=skills_manager,
        )
        application.state.device_sync = runner
        # U7: a join made at the start dialog is saved now that the database is ready.
        pending_join, application.state.pending_join = getattr(application.state, 'pending_join', None), None
        if pending_join is not None:
            from sqlalchemy.exc import SQLAlchemyError
            from myai.app.account_join_service import apply_join

            def save_join():
                with SessionLocal.begin() as db:
                    pin = apply_join(db, pending_join['username'], pending_join, data_dir)
                runner.wake(pending_join['username'], pin)

            try:
                await asyncio.to_thread(save_join)
            except (ValueError, OSError, SQLAlchemyError) as exc:
                logging.getLogger(__name__).warning('Joined account not saved (%s)', type(exc).__name__)
            del pending_join
        from myai.app.account_join_service import JoinService, log_password_adoption

        if len(application.state.auth_manager.users) == 1:
            (_owner_name,) = application.state.auth_manager.users
            await asyncio.to_thread(log_password_adoption, SessionLocal, _owner_name)

        try:
            application.state.account_join = JoinService(SessionLocal, application.state.auth_manager, wake=runner.wake)
        except OSError:
            application.state.account_join = None
        sync_stop = asyncio.Event()

        async def synchronize_devices():
            while not sync_stop.is_set():
                await asyncio.to_thread(runner.tick)
                try:
                    await asyncio.wait_for(sync_stop.wait(), timeout=2)
                except TimeoutError:
                    continue

        sync_task = asyncio.create_task(synchronize_devices())
        from myai import trash

        # Papierkorb: what lies there for 30 days goes, at the start and then every few hours.
        trash_task = asyncio.create_task(
            trash.keep_empty(
                sync_stop,
                upload_handler=application.state.upload_handler,
                session_manager=getattr(application.state, 'session_manager', None),
            )
        )
        from myai.photos.index import worker as photo_worker

        # Fotosuche: reads the photo folders in a low-priority thread while this profile is open.
        from myai.photos.faces_runtime import register as register_photo_faces

        register_photo_faces()
        photo_worker.start()

        def owner_exists(owner):
            manager = getattr(application.state, 'auth_manager', None)
            return manager is not None and owner in manager.users

        from myai.briefing import use_loop
        from myai import automation_pause

        use_loop(asyncio.get_running_loop())
        # Paket P: „Alle anhalten“ arriving with the device sync ends runs on this loop; what arrived (or was not
        # followed) while MyAI was closed takes effect before the planners start.
        automation_pause.use_loop(asyncio.get_running_loop())
        try:
            await asyncio.to_thread(automation_pause.follow_all, owner_exists)
        except Exception:  # noqa: BLE001 - the next device sync follows the wish again
            logging.getLogger(__name__).warning(
                '„Alle anhalten“ konnte beim Start nicht angeglichen werden.', exc_info=True
            )
        from myai import agent_work_routes

        agent_work_routes.start(application, owner_exists)  # jobs a restart interrupted go on
        briefing_task = asyncio.create_task(run_scheduler(sync_stop, owner_exists=owner_exists))
        mail_task = asyncio.create_task(run_background_checks(owner_exists))
        from myai.calendar_refresh import run_calendar_refresh

        calendar_task = asyncio.create_task(
            run_calendar_refresh(sync_stop, lambda: tuple(application.state.auth_manager.users))
        )
        # Abwesenheit: answers new mail of an approved period while MyAI runs on this device.
        away_task = asyncio.create_task(run_away_replies(owner_exists))
        # Paket 6: signals to the phone under way; idle while nothing waits.
        signal_task = asyncio.create_task(run_away_notices(sync_stop, owner_exists=owner_exists))
        schedules_task = asyncio.create_task(run_schedules(sync_stop, application, owner_exists=owner_exists))
        from myai.automation_flow_store import run_background as run_flows

        flows_task = asyncio.create_task(run_flows(sync_stop))
        # Erinnerungen (O1): the PC's desktop notice, also while no window is open (A4).
        reminders_task = asyncio.create_task(
            run_reminders(
                sync_stop, lambda: list(getattr(getattr(application.state, 'auth_manager', None), 'users', ()))
            )
        )
        from myai import project_sheet  # noqa: F401 - registers the project sheet with the upkeep
        from myai import about_me  # noqa: F401 - registers „Über dich“ with the upkeep
        from myai import package_runs

        package_runs.attach(application.state.packages)  # the scheduled runs of the add-ons
        from myai.upkeep import runner as upkeep_runner

        from myai.app.background_mode import may_learn
        from myai.automation_pause import paused as automations_paused

        def learning_owner(owner):
            # „Alle anhalten“ stops „Automatisch lernen“ too, and so does signing out: the runner skips whoever is not
            # there for it.
            return not automations_paused(owner) and may_learn(getattr(application.state, 'auth_manager', None), owner)

        # O1 Paket 2: MyAI keeps the project sheets up to date in the background, one at a time.
        upkeep_task = asyncio.create_task(upkeep_runner.run(sync_stop, application, learning_owner))
        try:
            yield
        finally:
            from myai.agent_work_routes import shutdown_background

            calendar_task.cancel()
            with suppress(asyncio.CancelledError):
                await calendar_task
            await asyncio.to_thread(photo_worker.stop)
            await shutdown_background()
            from myai.terminal import end_all as end_terminals

            await asyncio.to_thread(end_terminals)
            for task in (mail_task, away_task, flows_task):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            from myai.app.android_model_install import shutdown as stop_model_download

            await stop_model_download()
            from myai.app.voice_choices import shutdown as stop_voice_download

            await stop_voice_download()
            from myai.local_models import shutdown as stop_ollama_pull

            await stop_ollama_pull()
            sync_stop.set()
            if application.state.account_join is not None:
                await asyncio.to_thread(application.state.account_join.close)
            await asyncio.to_thread(runner.close)
            await sync_task
            # The pass logs its own errors; should one still come out, the other closing steps follow.
            try:
                await trash_task
            except Exception:
                logging.getLogger(__name__).warning('Papierkorb-Durchgang beim Beenden', exc_info=True)
            await briefing_task
            await reminders_task
            await signal_task
            schedules_task.cancel()
            with suppress(asyncio.CancelledError):
                await schedules_task
            upkeep_task.cancel()
            with suppress(asyncio.CancelledError):
                await upkeep_task
            from myai.schedules import shutdown as stop_schedules

            await stop_schedules()
            close_device_previews()
            from myai.app.piper_live import close

            await asyncio.to_thread(close)
            if os.name == 'nt':
                from myai.app.whisper_windows import close as close_whisper

                await asyncio.to_thread(close_whisper)
