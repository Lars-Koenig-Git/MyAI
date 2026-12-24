"""Das Aussehen von MyAI per Chat ändern, ohne dass je freier Text oder fremder Code in die Oberfläche kommt.

A theme is seven small choices, nothing else: ``mode``, ``accent``, ``surface_tone``, ``radius``, ``density``,
``font``, ``font_scale``. Every value is checked against a fixed list (or a ``#RRGGBB`` colour / a number in a range), so there is
no way to smuggle CSS, URLs or scripts through it. What reaches the page is built here from that checked theme:

* ``to_css_vars``: a plain ``dict`` of variables that really exist in ``myai/web/tokens.css``, with values that are
  colours, numbers or ``0px``/``999px`` only. Density, font and text size have no variable there; ``to_layout`` hands
  them over as checked values (the page already knows the ``density-…`` and ``font-…`` classes).
* Readability is not left to chance: the chosen accent colour must stand out from the background (contrast >= 3.0) and
  the accent colour used for text is always derived to reach >= 4.5. Fixed surface palettes are tested for >= 4.5.
* A wish in everyday German (``interpret_wish``) only *proposes* a change; nothing is saved until ``apply_theme``.
* Per person, ``current`` and ``previous`` are kept, so ``undo_theme`` is one click.
"""

from __future__ import annotations

from collections.abc import Mapping
import math
import re
from typing import Any

from sqlalchemy import JSON, Column, DateTime, String, delete

from myai.base.database import Base, utcnow_naive

MODES = ('dark', 'light', 'system')
TONES = ('cool', 'neutral', 'warm')
RADII = ('sharp', 'balanced', 'round')
DENSITIES = ('compact', 'comfortable', 'spacious')
# The font choices of the page: each but 'standard' is a class ``font-<name>`` whose stack is in tokens.css.
FONTS = ('standard', 'sans', 'serif', 'typewriter', 'opendyslexic')
FONT_SCALE_MIN, FONT_SCALE_MAX = 0.9, 1.2
FIELDS = ('mode', 'accent', 'surface_tone', 'radius', 'density', 'font', 'font_scale')

UI_CONTRAST = 3.0  # accent against the surfaces it sits on (buttons, lines, focus rings)
TEXT_CONTRAST = 4.5  # text against its surface

# Named accent colours: (dark background, light background). Chosen per background so "system" stays readable.
ACCENTS: dict[str, tuple[str, str]] = {
    'türkis': ('#34a8c9', '#0f6f8c'),
    'blau': ('#5b9bf0', '#1f5fbf'),
    'grün': ('#4cbf7a', '#1f7a45'),
    'orange': ('#f0954a', '#b3500d'),
    'rot': ('#ee6b72', '#b8303a'),
    'violett': ('#a78bf0', '#6a45c2'),
}
_ACCENT_ALIASES = {'tuerkis': 'türkis', 'gruen': 'grün', 'lila': 'violett'}

# Surface palettes per (background, tone): the names follow the --myai-* variables in tokens.css.
_SURFACES: dict[tuple[str, str], dict[str, str]] = {
    ('dark', 'cool'): {
        'surface': '#0f1c2b',
        'raised': '#08111c',
        'inset': '#0f1c2b',
        'line': '#1f3346',
        'ink': '#eaf3fa',
        'muted': '#a8bed2',
        'muted_strong': '#d3e3f0',
        'hover': '#16273a',
    },
    ('dark', 'neutral'): {
        'surface': '#1b1d21',
        'raised': '#121316',
        'inset': '#1b1d21',
        'line': '#34373d',
        'ink': '#eef0f2',
        'muted': '#b0b5bc',
        'muted_strong': '#d6d9dd',
        'hover': '#25282d',
    },
    ('dark', 'warm'): {
        'surface': '#221d19',
        'raised': '#17130f',
        'inset': '#221d19',
        'line': '#41372e',
        'ink': '#f6efe8',
        'muted': '#c4b6a8',
        'muted_strong': '#e3d8cc',
        'hover': '#2d2620',
    },
    ('light', 'cool'): {
        'surface': '#e9eef3',
        'raised': '#f9fbfd',
        'inset': '#e0e7ee',
        'line': '#c3cfda',
        'ink': '#0d1b28',
        'muted': '#44576a',
        'muted_strong': '#2d3f50',
        'hover': '#d7e0e9',
    },
    ('light', 'neutral'): {
        'surface': '#eeeeef',
        'raised': '#fbfbfb',
        'inset': '#e4e4e6',
        'line': '#c9c9cd',
        'ink': '#1a1b1e',
        'muted': '#50535a',
        'muted_strong': '#34363b',
        'hover': '#dcdcdf',
    },
    ('light', 'warm'): {
        'surface': '#f3eee7',
        'raised': '#fcfaf6',
        'inset': '#eae3d9',
        'line': '#d4c9ba',
        'ink': '#2a2118',
        'muted': '#5f5143',
        'muted_strong': '#3f3326',
        'hover': '#e5ddd0',
    },
}

_RADIUS_SCALE = {'sharp': '0', 'balanced': '1', 'round': '1.5'}
_DENSITY_CLASS = {'compact': 'density-compact', 'comfortable': None, 'spacious': 'density-spacious'}

# The only variables this module may ever emit; tests check each one exists in myai/web/tokens.css.
ALLOWED_VARS = frozenset(
    {
        '--bg', '--fg', '--panel', '--border', '--red',
        '--myai-surface', '--myai-surface-raised', '--myai-surface-inset', '--myai-canvas',
        '--myai-line', '--myai-ink', '--myai-muted', '--myai-muted-strong', '--myai-hover',
        '--myai-magenta', '--myai-violet',
        '--radius-scale', '--radius-full',
    }
)  # fmt: skip
_VALUE = re.compile(r'#[0-9a-f]{6}|[0-9]{1,3}(\.[0-9]{1,2})?|[0-9]{1,3}px')
_HEX = re.compile(r'#[0-9a-fA-F]{6}')

DEFAULT_THEME: dict[str, Any] = {
    'mode': 'dark',
    'accent': 'türkis',
    'surface_tone': 'cool',
    'radius': 'balanced',
    'density': 'comfortable',
    'font': 'standard',
    'font_scale': 1.0,
}


class ThemeError(ValueError):
    """A wish or a theme that cannot be used; the message is one friendly German sentence."""


class ReadabilityError(ThemeError):
    """The accent colour would be hard to see; ``suggestion`` is a colour that is readable instead."""

    def __init__(self, message: str, suggestion: str):
        super().__init__(message)
        self.suggestion = suggestion


# Colours and contrast ----------------------------------------------------------------------------------------------


def _rgb(color: Any) -> tuple[int, int, int]:
    if not isinstance(color, str) or not _HEX.fullmatch(color):
        raise ThemeError('Eine Farbe muss so aussehen: #1a2b3c.')
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _hex(rgb) -> str:
    return '#%02x%02x%02x' % tuple(max(0, min(255, round(part))) for part in rgb)


def relative_luminance(color: str) -> float:
    """WCAG 2 relative luminance of ``#RRGGBB`` (0 = black, 1 = white)."""

    def channel(value: int) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(part) for part in _rgb(color))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast_ratio(fg: str, bg: str) -> float:
    """WCAG 2 contrast ratio between two colours, 1.0 (identical) to 21.0 (black on white)."""
    first, second = relative_luminance(fg), relative_luminance(bg)
    light, dark = max(first, second), min(first, second)
    return (light + 0.05) / (dark + 0.05)


def _mix(color: str, target: str, amount: float) -> str:
    start, end = _rgb(color), _rgb(target)
    return _hex(a + (b - a) * amount for a, b in zip(start, end, strict=True))


def _backgrounds(mode: str, tone: str) -> list[tuple[str, dict[str, str]]]:
    """The concrete backgrounds a mode can show ("system" can be either)."""
    names = ('dark', 'light') if mode == 'system' else (mode,)
    return [(name, _SURFACES[(name, tone)]) for name in names]


def _accent_for(accent: str, dark: bool) -> str:
    return ACCENTS[accent][0 if dark else 1] if accent in ACCENTS else accent


def _readable_on(color: str, surfaces: Mapping[str, str], ratio: float) -> bool:
    return all(contrast_ratio(color, surfaces[key]) >= ratio for key in ('surface', 'raised'))


def accent_ink(accent: str, dark: bool, tone: str = 'cool') -> str:
    """The accent colour for coloured text: the accent itself, moved toward white/black only as far as needed."""
    surfaces = _SURFACES[('dark' if dark else 'light', tone)]
    base = _accent_for(accent, dark)
    target = '#ffffff' if dark else '#000000'
    for step in range(0, 101):
        candidate = _mix(base, target, step / 100)
        if _readable_on(candidate, surfaces, TEXT_CONTRAST):
            return candidate
    return target


def suggest_readable_accent(accent: str, mode: str = 'dark', tone: str = 'cool') -> str:
    """The colour closest to ``accent`` (same hue, lighter or darker) that is readable in ``mode``; never silent.

    Callers decide whether to use it; ``validate_theme`` only reports it.
    """
    if mode not in MODES or tone not in TONES:
        raise ThemeError('Dieses Aussehen gibt es nicht.')
    backgrounds = _backgrounds(mode, tone)
    base = accent if accent.startswith('#') else None
    if base is None:
        key = _ACCENT_ALIASES.get(accent.casefold(), accent.casefold())
        if key not in ACCENTS:
            raise ThemeError('Diese Farbe kenne ich nicht.')
        base = ACCENTS[key][0]
    base = base.lower()
    _rgb(base)
    for step in range(0, 101):
        for target in ('#ffffff', '#000000'):
            candidate = _mix(base, target, step / 100)
            if all(_readable_on(candidate, surfaces, UI_CONTRAST) for _, surfaces in backgrounds):
                return candidate
    return ACCENTS[DEFAULT_THEME['accent']][0]


# Checking a theme --------------------------------------------------------------------------------------------------


def _choice(value: Any, allowed: tuple[str, ...], message: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ThemeError(message)
    return value


def _accent(value: Any) -> str:
    if isinstance(value, str):
        name = _ACCENT_ALIASES.get(value.strip().casefold(), value.strip().casefold())
        if name in ACCENTS:
            return name
        if _HEX.fullmatch(value.strip()):
            return value.strip().lower()
    raise ThemeError('Die Hauptfarbe muss ein Farbname wie „blau“ oder eine Farbe wie #1f5fbf sein.')


def _font_scale(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ThemeError('Die Schriftgröße muss eine Zahl sein.')
    if not FONT_SCALE_MIN <= value <= FONT_SCALE_MAX:
        raise ThemeError('Die Schrift kann zwischen 90 % und 120 % groß sein.')
    return round(float(value), 2)


def _check_readable(theme: Mapping[str, Any]) -> None:
    accent = theme['accent']
    if accent in ACCENTS:
        return  # named colours come in a dark and a light variant, both tested
    for name, surfaces in _backgrounds(theme['mode'], theme['surface_tone']):
        if not _readable_on(accent, surfaces, UI_CONTRAST):
            word = 'dunklen' if name == 'dark' else 'hellen'
            hint = 'heller' if name == 'dark' else 'dunkler'
            raise ReadabilityError(
                f'Diese Hauptfarbe ist auf dem {word} Hintergrund schwer zu erkennen. Wähle eine {hint}e Farbe.',
                suggest_readable_accent(accent, theme['mode'], theme['surface_tone']),
            )


def validate_theme(raw: Any, base: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The checked, complete theme. Missing fields come from ``base`` (default: ``DEFAULT_THEME``).

    Anything unknown, malformed or hard to read raises ``ThemeError`` with a German sentence (never the offending text).
    """
    if not isinstance(raw, Mapping):
        raise ThemeError('Das Aussehen ist nicht lesbar.')
    if any(not isinstance(key, str) or key not in FIELDS for key in raw):
        raise ThemeError('Diese Einstellung gibt es nicht.')
    merged = {**(DEFAULT_THEME if base is None else base), **raw}
    theme = {
        'mode': _choice(merged['mode'], MODES, 'Das Aussehen kann hell, dunkel oder wie auf dem Gerät sein.'),
        'accent': _accent(merged['accent']),
        'surface_tone': _choice(merged['surface_tone'], TONES, 'Die Flächen können kühl, neutral oder warm sein.'),
        'radius': _choice(merged['radius'], RADII, 'Die Ecken können eckig, dezent oder rund sein.'),
        'density': _choice(merged['density'], DENSITIES, 'Die Abstände können kompakt, normal oder luftig sein.'),
        'font': _choice(merged['font'], FONTS, 'Diese Schriftart gibt es nicht.'),
        'font_scale': _font_scale(merged['font_scale']),
    }
    _check_readable(theme)
    return theme


# What reaches the page ---------------------------------------------------------------------------------------------


def _resolved_dark(theme: Mapping[str, Any], prefers_dark: bool) -> bool:
    if not isinstance(prefers_dark, bool):
        raise ThemeError('Ob das Gerät dunkel ist, fehlt.')
    return prefers_dark if theme['mode'] == 'system' else theme['mode'] == 'dark'


def to_css_vars(theme: Mapping[str, Any], *, prefers_dark: bool = True) -> dict[str, str]:
    """Variables of ``tokens.css`` and their checked values; ``prefers_dark`` only matters for mode ``system``."""
    theme = validate_theme(theme)
    dark = _resolved_dark(theme, prefers_dark)
    palette = _SURFACES[('dark' if dark else 'light', theme['surface_tone'])]
    accent = _accent_for(theme['accent'], dark)
    ink = accent_ink(theme['accent'], dark, theme['surface_tone'])  # small coloured text needs 4.5:1, not 3:1
    values = {
        '--bg': palette['surface'],
        '--fg': palette['ink'],
        '--panel': palette['raised'],
        '--border': palette['line'],
        '--red': accent,
        '--myai-surface': palette['surface'],
        '--myai-surface-raised': palette['raised'],
        '--myai-surface-inset': palette['inset'],
        '--myai-canvas': palette['surface'],
        '--myai-line': palette['line'],
        '--myai-ink': palette['ink'],
        '--myai-muted': palette['muted'],
        '--myai-muted-strong': palette['muted_strong'],
        '--myai-hover': palette['hover'],
        '--myai-magenta': ink,
        '--myai-violet': ink,
        '--radius-scale': _RADIUS_SCALE[theme['radius']],
        '--radius-full': '0px' if theme['radius'] == 'sharp' else '999px',
    }
    if set(values) != ALLOWED_VARS or any(not _VALUE.fullmatch(value) for value in values.values()):
        raise ThemeError('Das Aussehen konnte nicht sicher umgesetzt werden.')  # a bug here must never reach the page
    return values


def to_layout(theme: Mapping[str, Any], *, prefers_dark: bool = True) -> dict[str, Any]:
    """What ``tokens.css`` has no variable for: the page's colour scheme, density class, font class and text size, all
    checked. ``font_class`` is only there for a font other than the standard one."""
    theme = validate_theme(theme)
    layout = {
        'color_scheme': 'dark' if _resolved_dark(theme, prefers_dark) else 'light',
        'density_class': _DENSITY_CLASS[theme['density']],
        'font_scale': theme['font_scale'],
    }
    if theme['font'] != 'standard':
        layout['font_class'] = 'font-' + theme['font']
    return layout


# Presets and wishes ------------------------------------------------------------------------------------------------

_PRESET_PATCHES: dict[str, dict[str, Any]] = {
    'Standard': {},
    'Warm & ruhig': {'surface_tone': 'warm', 'radius': 'round', 'accent': 'orange'},
    'Klar & sachlich': {'surface_tone': 'neutral', 'radius': 'sharp', 'accent': 'blau'},
    'Kontrastreich': {'surface_tone': 'neutral', 'accent': 'orange', 'font_scale': 1.1},
    'Kompakt': {'density': 'compact', 'font_scale': 0.95},
    'Große Schrift': {'density': 'spacious', 'font_scale': 1.2},
}
# A preset is a look, not a reading aid: it keeps the chosen font. Only „Standard“ puts that back too.
PRESETS: dict[str, dict[str, Any]] = {
    name: {
        field: value
        for field, value in validate_theme(patch, DEFAULT_THEME).items()
        if field != 'font' or name == 'Standard'
    }
    for name, patch in _PRESET_PATCHES.items()
}

_NAMES = {
    'mode': {'dark': 'dunkles Aussehen', 'light': 'helles Aussehen', 'system': 'Aussehen wie auf deinem Gerät'},
    'surface_tone': {'cool': 'kühle Flächen', 'neutral': 'neutrale Flächen', 'warm': 'warme Flächen'},
    'radius': {'sharp': 'eckige Ecken', 'balanced': 'dezent gerundete Ecken', 'round': 'runde Ecken'},
    'density': {'compact': 'kompaktere Abstände', 'comfortable': 'normale Abstände', 'spacious': 'luftigere Abstände'},
    'font': {
        'standard': 'die Standardschrift',
        'sans': 'die Schrift deines Geräts',
        'serif': 'eine Schrift mit Serifen',
        'typewriter': 'die Schreibmaschinenschrift',
        'opendyslexic': 'die Leseschrift OpenDyslexic',
    },
}
_COLOR_WORDS = (
    (r'blau\w*', 'blau'),
    (r'gr(?:ü|ue)n\w*', 'grün'),
    (r't(?:ü|ue)rkis\w*', 'türkis'),
    (r'orange\w*', 'orange'),
    (r'rot\w*', 'rot'),
    (r'violett\w*', 'violett'),
    (r'lila\w*', 'violett'),
)
_STRONG = re.compile(r'\b(viel|deutlich|sehr|ganz)\b')
# „Standardschrift“ and „normale Schrift“ mean only the font, never the whole standard look.
_STANDARD_FONT = r'(?:standard|normale[rn]?) ?schrift(?:art)?|schrift(?:art)? (?:auf )?standard|inter'
_FONT_WORDS = (
    (
        r'open ?dyslexic|dyslexi\w*|legasthen\w*|leseschrift\w*|lesbarer\w*|leserlicher\w*|(?:besser|leichter) lesbar\w*'
        r'|(?:bessere[rn]?|lesbare[rn]?) schrift(?:art)?',
        'opendyslexic',
    ),
    (r'serifenlos\w*|ohne serifen|systemschrift\w*|schlichte[rn]? schrift(?:art)?', 'sans'),
    (r'(?<!ohne )serif(?!enlos)\w*|wie gedruckt', 'serif'),
    (r'schreibmaschine\w*|monospace\w*|festbreite\w*', 'typewriter'),
    (_STANDARD_FONT, 'standard'),
)
_WORD = r'(?<![\wäöüß])(?:%s)(?![\wäöüß])'


def _normal(text: str) -> str:
    return re.sub(r'\s+', ' ', re.sub(r'[^\w\säöüß&]', ' ', text.casefold().replace('&', ' und '))).strip()


def _step(options: tuple[str, ...], current: str, delta: int) -> str:
    return options[max(0, min(len(options) - 1, options.index(current) + delta))]


def _events(text: str) -> list[tuple[int, str, Any]]:
    """What the sentence asks for, in the order it says it: ``(position, field, value or step)``."""
    found: list[tuple[int, str, Any]] = []

    def add(pattern: str, field: str, value: Any, flags: int = 0):
        for match in re.finditer(pattern, text, flags):
            found.append((match.start(), field, value))

    add(_WORD % r'wärmer\w*|waermer\w*|warm', 'surface_tone', ('set', 'warm'))
    add(_WORD % r'kühler\w*|kuehler\w*|kühl|kuehl', 'surface_tone', ('set', 'cool'))
    add(_WORD % r'neutraler\w*|neutral\w*', 'surface_tone', ('set', 'neutral'))
    add(_WORD % r'runder\w*|rund\w*', 'radius', ('step', 1))
    add(_WORD % r'eckiger\w*|eckig\w*', 'radius', ('step', -1))
    add(_WORD % r'kompakter\w*', 'density', ('step', -1))
    add(_WORD % r'kompakt', 'density', ('set', 'compact'))
    add(_WORD % r'luftiger\w*|luftig\w*|mehr platz', 'density', ('step', 1))
    add(_WORD % r'größer\w*|groesser\w*|grösser\w*|größe\w*', 'font_scale', ('step', 1))
    add(_WORD % r'kleiner\w*', 'font_scale', ('step', -1))
    add(_WORD % r'hell|heller|helle|helles|hellen|hellem', 'mode', ('set', 'light'))
    add(_WORD % r'dunkel|dunkler|dunkle|dunkles|dunklen|dunklem', 'mode', ('set', 'dark'))
    add(_WORD % r'automatisch|wie das gerät|wie mein gerät|wie auf dem gerät', 'mode', ('set', 'system'))
    for pattern, name in _COLOR_WORDS:
        add(_WORD % pattern, 'accent', ('set', name))
    for pattern, name in _FONT_WORDS:
        add(_WORD % pattern, 'font', ('set', name))
    found.sort(key=lambda item: item[0])
    return found


def _describe(patch: Mapping[str, Any], before: Mapping[str, Any]) -> list[str]:
    parts = []
    for field, value in patch.items():
        if field == 'accent':
            parts.append(f'die Hauptfarbe {value.capitalize()}' if value in ACCENTS else 'eine eigene Hauptfarbe')
        elif field == 'font_scale':
            more = value > before['font_scale']
            parts.append(f'{"größere" if more else "kleinere"} Schrift ({round(value * 100)} %)')
        else:
            parts.append(_NAMES[field][value])
    return parts


def _join(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else ', '.join(parts[:-1]) + ' und ' + parts[-1]


def _answer(patch, preview, summary, action=None):
    return {'patch': patch, 'preview': preview, 'summary': summary, 'action': action}


def interpret_wish(text: Any, current: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """A wish in everyday German → ``{patch, preview, summary, action}``. Pure: nothing is saved or changed.

    ``patch`` holds only the fields that would change, ``preview`` is the whole theme as it would look (feed it to
    ``to_css_vars``), ``summary`` is the sentence to show the person. ``action`` is ``None``, ``'reset'`` ("Standard") or
    ``'undo'`` ("wie vorher"; the caller calls ``undo_theme``). If the accent colour of the result would be hard to see,
    it is moved to the nearest readable one and the sentence says so.
    """
    now = validate_theme(DEFAULT_THEME if current is None else current)
    if not isinstance(text, str) or not text.strip():
        return _answer({}, now, 'Sag mir, was du ändern möchtest, zum Beispiel „etwas wärmer und runder“.')
    words = _normal(text[:500])
    if re.search(_WORD % r'wie vorher|rückgängig|zurück|mach das rückgängig', words):
        return _answer({}, now, 'Ich stelle das Aussehen von vorher wieder her.', 'undo')
    whole_look = re.sub(_WORD % _STANDARD_FONT, ' ', words)
    if re.search(_WORD % r'standard|zurücksetzen|werkseinstellung\w*|wie am anfang', whole_look):
        patch = {key: value for key, value in DEFAULT_THEME.items() if now[key] != value}
        summary = (
            'Ich würde alles auf das Standard-Aussehen zurückstellen.'
            if patch
            else 'Es ist schon das Standard-Aussehen.'
        )
        return _answer(patch, validate_theme(DEFAULT_THEME), summary, 'reset' if patch else None)
    for name, theme in PRESETS.items():
        if words == _normal(name) or (' ' in _normal(name) and _normal(name) in words):
            patch = {key: value for key, value in theme.items() if now[key] != value}
            return _answer(
                patch,
                {**now, **theme},
                f'Ich würde „{name}“ nehmen. Gefällt dir das?' if patch else f'„{name}“ ist schon eingestellt.',
            )
    strong = 2 if _STRONG.search(words) else 1
    result = dict(now)
    for _, field, (kind, value) in _events(words):
        if kind == 'set':
            result[field] = value
        elif field == 'radius':
            result[field] = _step(RADII, result[field], value * strong)
        elif field == 'density':
            result[field] = _step(DENSITIES, result[field], value * strong)
        else:
            moved = result['font_scale'] + 0.1 * value * strong
            result[field] = round(max(FONT_SCALE_MIN, min(FONT_SCALE_MAX, moved)), 2)
    nudged = False
    try:
        result = validate_theme(result)
    except ReadabilityError as unreadable:
        result['accent'] = unreadable.suggestion
        result = validate_theme(result)
        nudged = True
    patch = {key: value for key, value in result.items() if now[key] != value}
    if not patch:
        asked = bool(_events(words))
        sentence = (
            'Das ist schon so eingestellt, mehr geht hier nicht.'
            if asked
            else 'Das habe ich nicht verstanden. Du kannst zum Beispiel sagen: „etwas wärmer und runder“.'
        )
        return _answer({}, now, sentence)
    summary = f'Ich würde {_join(_describe(patch, now))} einstellen.'
    if nudged:
        summary += ' Die Hauptfarbe habe ich etwas angepasst, damit sie gut lesbar bleibt.'
    return _answer(patch, result, summary + ' Gefällt dir das? Erst dann übernehme ich es.')


# Storage per person, with undo -------------------------------------------------------------------------------------


class ThemeSetting(Base):
    __tablename__ = 'theme_settings'
    owner = Column(String, primary_key=True)
    current = Column(JSON, nullable=False)
    previous = Column(JSON, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=utcnow_naive)


def init_store(db):
    ThemeSetting.__table__.create(db.connection(), checkfirst=True)


def _owner(owner: Any) -> str:
    if not isinstance(owner, str) or not owner.strip():
        raise ValueError('Person fehlt.')
    return owner


def _stored(value: Any) -> dict[str, Any] | None:
    """What is stored, checked again; a damaged value counts as not there."""
    try:
        return validate_theme(value)
    except ThemeError:
        return None


def get_theme(db, owner) -> dict[str, Any]:
    row = db.get(ThemeSetting, _owner(owner))
    return (row and _stored(row.current)) or dict(DEFAULT_THEME)


def has_saved(db, owner) -> bool:
    row = db.get(ThemeSetting, _owner(owner))
    return row is not None and _stored(row.current) is not None


def can_undo(db, owner) -> bool:
    row = db.get(ThemeSetting, _owner(owner))
    return row is not None and _stored(row.previous) is not None


def preview_theme(db, owner, patch) -> dict[str, Any]:
    """The theme as it would be with ``patch`` on top of the current one. Reads only."""
    return validate_theme(patch, get_theme(db, owner))


def _save(db, owner: str, new: dict[str, Any], previous: dict[str, Any] | None) -> None:
    row = db.get(ThemeSetting, owner)
    if row is None:
        row = ThemeSetting(owner=owner, current=new, previous=previous)
        db.add(row)
    else:
        row.current, row.previous = new, previous
    row.updated_at = utcnow_naive()
    db.flush()


def apply_theme(db, owner, theme) -> dict[str, Any]:
    """Saves ``theme`` (fields left out stay as they are). The theme before it is kept for ``undo_theme``."""
    owner = _owner(owner)
    before = get_theme(db, owner)
    new = validate_theme(theme, before)
    if new != before:
        _save(db, owner, new, before)
    return new


def undo_theme(db, owner) -> dict[str, Any] | None:
    """Back to the theme before the last change; ``None`` when there is nothing to go back to."""
    owner = _owner(owner)
    row = db.get(ThemeSetting, owner)
    previous = row and _stored(row.previous)
    if not previous:
        return None
    _save(db, owner, previous, None)
    return previous


def reset_theme(db, owner) -> dict[str, Any]:
    """Back to the standard look; the theme before it stays available for ``undo_theme``."""
    owner = _owner(owner)
    before = get_theme(db, owner)
    if before != DEFAULT_THEME:
        _save(db, owner, dict(DEFAULT_THEME), before)
    return dict(DEFAULT_THEME)


def forget_owner(db, owner) -> int:
    """A deleted account: its look goes with it; returns how many rows."""
    return db.execute(delete(ThemeSetting).where(ThemeSetting.owner == _owner(owner))).rowcount
