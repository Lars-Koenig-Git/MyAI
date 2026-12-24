"""Routes of the look customizer (``myai.theme_customizer``): show, preview, wish, apply, undo, reset.

Only ``/apply``, ``/undo`` and ``/reset`` write; ``/preview`` and ``/wish`` never save anything. Every value that
leaves here was checked by ``myai.theme_customizer``; a refused value is a 422 with one friendly German sentence
(and, when the accent colour is hard to see, a ``suggestion`` that is readable instead).
"""

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StrictStr

import myai.base.database as _database
from myai import theme_customizer as tc

MAX_WISH = 300

router = APIRouter(prefix='/api/myai/assistant/theme')


def _owner(request: Request):
    from myai.assistant import _owner as owner_of

    return owner_of(request)


def _db():
    return _database.SessionLocal()


class PatchInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    patch: dict


class WishInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: StrictStr


def _refused(error: tc.ThemeError):
    body = {'detail': str(error)}
    if isinstance(error, tc.ReadabilityError):
        body['suggestion'] = error.suggestion
    return JSONResponse(body, status_code=422)


def _shown(theme, dark: bool) -> dict:
    return {
        'theme': theme,
        'css_vars': tc.to_css_vars(theme, prefers_dark=dark),
        'layout': tc.to_layout(theme, prefers_dark=dark),
    }


def _saved(db, owner: str, theme, dark: bool) -> dict:
    return {**_shown(theme, dark), 'can_undo': tc.can_undo(db, owner)}


@router.get('')
@router.get('/')
def read_route(owner=Depends(_owner), dark: bool = Query(True)):
    """The current look, ready for the page. ``dark`` says whether the device is dark (matters for mode ``system``)."""
    with _db() as db:
        theme = tc.get_theme(db, owner)
        shown = _saved(db, owner, theme, dark)
        saved = tc.has_saved(db, owner)
    return {**shown, 'saved': saved, 'presets': tc.PRESETS}


@router.post('/preview')
def preview_route(body: PatchInput, owner=Depends(_owner), dark: bool = Query(True)):
    try:
        with _db() as db:
            theme = tc.preview_theme(db, owner, body.patch)
        return {**_shown(theme, dark), 'summary': 'So würde es aussehen. Erst mit „Übernehmen“ wird es gespeichert.'}
    except tc.ThemeError as error:
        return _refused(error)


@router.post('/wish')
def wish_route(body: WishInput, owner=Depends(_owner), dark: bool = Query(True)):
    if len(body.text) > MAX_WISH:
        return _refused(tc.ThemeError(f'Der Wunsch ist zu lang. Bitte höchstens {MAX_WISH} Zeichen.'))
    try:
        with _db() as db:
            answer = tc.interpret_wish(body.text, tc.get_theme(db, owner))
        return {
            'action': answer['action'],
            'patch': answer['patch'],
            'preview': answer['preview'],
            'summary': answer['summary'],
            **{key: value for key, value in _shown(answer['preview'], dark).items() if key != 'theme'},
        }
    except tc.ThemeError as error:
        return _refused(error)


@router.post('/apply')
def apply_route(body: PatchInput, owner=Depends(_owner), dark: bool = Query(True)):
    try:
        with _db() as db, db.begin():
            theme = tc.apply_theme(db, owner, body.patch)
            return _saved(db, owner, theme, dark)
    except tc.ThemeError as error:
        return _refused(error)


@router.post('/undo')
def undo_route(owner=Depends(_owner), dark: bool = Query(True)):
    with _db() as db, db.begin():
        theme = tc.undo_theme(db, owner)
        if theme is None:
            return _refused(tc.ThemeError('Es gibt nichts, was sich rückgängig machen lässt.'))
        return _saved(db, owner, theme, dark)


@router.post('/reset')
def reset_route(owner=Depends(_owner), dark: bool = Query(True)):
    with _db() as db, db.begin():
        theme = tc.reset_theme(db, owner)
        return _saved(db, owner, theme, dark)
