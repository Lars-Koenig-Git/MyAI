"""Dauerläufer (A4): MyAI keeps running on the PC without a window.

Background work runs on the PC first; the phone reaches it while
the PC is on. With the start at login, automations, the briefing, mail rules
and the device sync run while no window is open. Profiles with a MyAI password
start alone only with „Auf diesem PC angemeldet bleiben“ (stay_signed_in);
otherwise they keep running while opened and unlocked.
"""

import asyncio
import os
import signal
import time
from subprocess import SubprocessError
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StrictBool

from myai.assistant import _owner
from myai.app.brain_database import profile_mode
from myai.app.configuration import product_version, require_demo_environment
from myai.app import desktop_background, stay_signed_in

router = APIRouter(prefix='/api/myai/assistant/background')
BACKGROUND_ENV = 'MYAI_BACKGROUND'
_lock = Lock()


class AutostartInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool


def _device_settings(request, owner):
    """Only the device's own administrator changes how this PC starts MyAI."""
    manager = getattr(request.app.state, 'auth_manager', None)
    if (
        manager is None
        or manager.get_username_for_token(request.cookies.get('odysseus_session')) != owner
        or not manager.is_admin(owner)
    ):
        raise HTTPException(403, 'Der Hintergrundstart gehört zu den Einstellungen für dieses Gerät.')


def _state(directory, enabled):
    return {
        'available': desktop_background.installed_profile(directory),
        'enabled': enabled,
        'protected': profile_mode(directory) != 'sqlite' and not stay_signed_in.remembered(directory),
        'background': os.environ.get(BACKGROUND_ENV) == '1',
        'version': product_version(),
    }


def _autostart(request, owner, action):
    with _lock:
        _device_settings(request, owner)
        directory = require_demo_environment()
        if not desktop_background.installed_profile(directory):
            if action != 'autostart-status':
                raise HTTPException(409, 'Der Hintergrundstart ist für die installierte Desktop-App verfügbar.')
            return _state(directory, False)
        try:
            enabled = desktop_background.control_installed(directory, action)
        except (ValueError, OSError, SubprocessError) as error:
            if action == 'autostart-status':
                # „MyAI beenden“ (Konto) is shown by the same answer: without a terminal window it is the only way to end MyAI.
                return _state(directory, False)
            message = str(error) if isinstance(error, ValueError) else 'Die Aufgabenplanung antwortet gerade nicht.'
            raise HTTPException(409, message) from None
        return _state(directory, enabled)


_ASK_EVERY = 900  # seconds; asking Windows takes a moment
_known = {}


def keeps_running():
    """„Im Hintergrund weiterlaufen“ is on for this profile on this PC."""
    if not _known or time.monotonic() - _known['at'] >= _ASK_EVERY:
        try:
            directory = require_demo_environment()
            on = desktop_background.installed_profile(directory) and desktop_background.control_installed(
                directory, 'autostart-status'
            )
        except (ValueError, OSError, SubprocessError, RuntimeError):
            on = False
        _known.update(at=time.monotonic(), on=on)
    return _known['on']


def may_learn(manager, owner):
    """„Automatisch lernen“ runs for a person signed in here; signed out, only with „Im Hintergrund weiterlaufen“."""
    return manager is not None and owner in manager.users and (manager.signed_in(owner) or keeps_running())


@router.get('')
def background_status(request: Request, owner=Depends(_owner)):
    return _autostart(request, owner, 'autostart-status')


@router.put('')
def set_background(body: AutostartInput, request: Request, owner=Depends(_owner)):
    state = _autostart(request, owner, 'autostart-enable' if body.enabled else 'autostart-disable')
    _known.clear()
    return state


@router.post('/stop', status_code=202)
async def stop(request: Request, owner=Depends(_owner)):
    """ "MyAI beenden": the server ends after this answer; the launcher then ends as well."""
    _device_settings(request, owner)
    asyncio.get_running_loop().call_later(0.5, signal.raise_signal, signal.SIGINT)
    return {'stopping': True}
