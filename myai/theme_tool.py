"""Das Aussehen im Chat vorschlagen (``suggest_theme``): nur eine Vorschau, gespeichert wird nie.

Das Modell liefert entweder den Wunsch in den Worten der Person (``wish_text``) oder einzelne Felder (``patch``).
Alles läuft durch ``myai.theme_customizer``; gespeichert wird erst, wenn die Person auf der Karte „Übernehmen“ klickt
(``/api/myai/assistant/theme/apply`` in ``myai.theme_routes``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import json
from typing import Any

from myai import theme_customizer as tc
from myai.theme_routes import MAX_WISH

TOOL = 'suggest_theme'

SCHEMA = {
    'type': 'function',
    'function': {
        'name': TOOL,
        'description': 'Zeigt eine Vorschau für das Aussehen von MyAI (hell/dunkel, Hauptfarbe, Flächen, Ecken, '
        'Abstände, Schriftart, Schriftgröße). Speichert NIE etwas: übernommen wird erst, wenn die Person auf „Übernehmen“ klickt. '
        'Gib entweder wish_text (den Wunsch in den Worten der Person) oder patch (nur die Felder, die sich ändern). '
        'Behaupte nie, das Aussehen sei schon geändert.',
        'parameters': {
            'type': 'object',
            'properties': {
                'wish_text': {
                    'type': 'string',
                    'maxLength': MAX_WISH,
                    'description': 'Der Wunsch auf Deutsch, zum Beispiel „dunkler, mehr blau, kompakter“.',
                },
                'patch': {
                    'type': 'object',
                    'properties': {
                        'mode': {'type': 'string', 'enum': list(tc.MODES)},
                        'accent': {
                            'type': 'string',
                            'description': f'Farbname ({", ".join(tc.ACCENTS)}) oder eine Farbe wie #1f5fbf.',
                        },
                        'surface_tone': {'type': 'string', 'enum': list(tc.TONES)},
                        'radius': {'type': 'string', 'enum': list(tc.RADII)},
                        'density': {'type': 'string', 'enum': list(tc.DENSITIES)},
                        'font': {'type': 'string', 'enum': list(tc.FONTS)},
                        'font_scale': {'type': 'number', 'minimum': tc.FONT_SCALE_MIN, 'maximum': tc.FONT_SCALE_MAX},
                    },
                    'additionalProperties': False,
                },
            },
            'required': [],
            'additionalProperties': False,
        },
    },
}

_EMPTY = 'Sag mir, was du ändern möchtest, zum Beispiel „etwas wärmer und runder“.'
_NO_UNDO = 'Es gibt nichts, was sich rückgängig machen lässt.'


def _refused(error: str, suggestion: str | None = None) -> dict[str, Any]:
    return {'ok': False, 'error': error, **({'suggestion': suggestion} if suggestion else {})}


def _patch_summary(patch: Mapping[str, Any], before: Mapping[str, Any]) -> str:
    if not patch:
        return 'Das ist schon so eingestellt.'
    parts = tc._join(tc._describe(patch, before))
    return f'Ich würde {parts} einstellen. Gefällt dir das? Erst dann übernehme ich es.'


def handle_suggest_theme(db, owner, *, wish_text: Any = '', patch: Any = None, prefers_dark: bool = True) -> dict:
    """``{ok, action, summary, patch, css_vars, layout, can_undo}``, or ``{ok: False, error, suggestion?}``.

    Reads the stored look and never writes. ``action`` is ``None``, ``'reset'`` or ``'undo'``; an explicit ``patch``
    wins over ``wish_text``.
    """
    wish_text = '' if wish_text is None else wish_text
    if not isinstance(wish_text, str):
        return _refused(_EMPTY)
    if len(wish_text) > MAX_WISH:
        return _refused(f'Der Wunsch ist zu lang. Bitte höchstens {MAX_WISH} Zeichen.')
    explicit = patch is not None and patch != {}
    if not explicit and not wish_text.strip():
        return _refused(_EMPTY)
    try:
        current = tc.get_theme(db, owner)
        can_undo = tc.can_undo(db, owner)
        if explicit:
            preview = tc.preview_theme(db, owner, patch)
            changed = {key: value for key, value in preview.items() if current[key] != value}
            action, summary = None, _patch_summary(changed, current)
        else:
            answer = tc.interpret_wish(wish_text, current)
            preview, changed = answer['preview'], answer['patch']
            action, summary = answer['action'], answer['summary']
            if action == 'undo' and not can_undo:
                return _refused(_NO_UNDO)
        return {
            'ok': True,
            'action': action,
            'summary': summary,
            'patch': changed,
            'css_vars': tc.to_css_vars(preview, prefers_dark=prefers_dark),
            'layout': tc.to_layout(preview, prefers_dark=prefers_dark),
            'can_undo': can_undo,
        }
    except tc.ReadabilityError as error:
        return _refused(str(error), error.suggestion)
    except tc.ThemeError as error:
        return _refused(str(error))


def _run(content: str, owner: str) -> dict:
    from myai.base.database import SessionLocal

    try:
        values = json.loads(content or '{}')
    except ValueError:
        values = None
    if not isinstance(values, dict) or set(values) - {'wish_text', 'patch'}:
        return {'error': _EMPTY, 'exit_code': 1}
    with SessionLocal() as db:
        result = handle_suggest_theme(db, owner, **values)
    if not result['ok']:
        hint = f' Lesbar wäre {result["suggestion"]}.' if result.get('suggestion') else ''
        return {'error': result['error'] + hint, 'exit_code': 1}
    return {
        'output': f'Nur eine Vorschau, noch nichts gespeichert. {result["summary"]} '
        'Die Karte im Chat wartet auf „Übernehmen“.',
        'exit_code': 0,
        'theme_preview': result,
    }


async def tool(content: str, owner: str) -> dict:
    """Run one ``suggest_theme`` call from the agent loop."""
    return await asyncio.to_thread(_run, content, owner)
