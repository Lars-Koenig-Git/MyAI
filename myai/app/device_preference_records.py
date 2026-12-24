"""Pure owner-preference records for device sync; caller owns persistence."""

import math
import re

from fastapi import HTTPException

_SCALARS = {
    'persona_custom',
    'myai_memory_threshold',
    'myai_memory_context_chars',
    'myai_context_compact_at',
    'myai_context_auto_compact',
}
_PERSONA_FIELDS = {'name', 'system_prompt', 'inject_prefix', 'inject_suffix', 'temperature', 'max_tokens', 'enabled'}
_TEMPLATE = re.compile(r'user-[A-Za-z0-9_-]{1,80}\Z')
# O1 Paket 2: the page „Über dich“ (myai.about_me) with its choices per place, open questions and wishes. Joined
# entry by entry, never a conflict.
ABOUT = 'about-me'
# N1 a: the site lists under Websuche (myai.web_sites) as one record. Changed on one device, they
# go to the other; changed on both, both devices take the stricter join (``stricter_sites``).
SITES = 'web-sites'
# P1: what an own personality may do travels in its template as ``rights`` (myai.persona_rights).
RIGHTS = 'rights'
# Paket P: „Alle anhalten“ holds for the account on every paired device (myai.automation_pause). One
# record {'paused', 'at'}, its id is the preference key like the scalars; changed on both devices, the newer change
# counts on both (``newer_pause``).
PAUSE = 'myai_automation_pause'
# Page „Wissen und Verhalten“: may MyAI look things up in the earlier chats?
CHATS = 'myai_previous_chats'
# And the prompts the person changed (myai.prompts): one record, joined entry by entry, never a conflict.
PROMPTS = 'prompts'
# U6: the model setup without keys, one record per entry of a map.
_NAME = 'myai_assistant_name'
_MAPS = (
    ('model-provider-', 'myai_provider_setup'),
    ('model-role-', 'myai_model_roles'),
    ('persona-model-', 'myai_persona_models'),
)


def _map_entry(identifier):
    """(preference key, entry key) of a model setup record; raises ValueError."""
    from myai import model_setup

    for prefix, key in _MAPS:
        if identifier.startswith(prefix):
            entry = identifier[len(prefix) :]
            if prefix == 'model-provider-':
                if not model_setup.shared_provider(entry):
                    raise ValueError('invalid provider identity')
            elif prefix == 'model-role-':
                model_setup.clean_role_id(entry)
            else:
                model_setup.clean_template_id(entry)
            return key, entry
    raise ValueError('invalid preference identity')


def is_model_setup(identifier):
    return identifier == _NAME or identifier.startswith(tuple(prefix for prefix, _ in _MAPS))


def check_identifier(identifier):
    if not isinstance(identifier, str):
        raise ValueError('invalid preference identity')
    if identifier == PAUSE:
        return
    if identifier in (ABOUT, SITES, CHATS, PROMPTS):
        return
    if identifier in _SCALARS or _TEMPLATE.fullmatch(identifier):
        return
    if not is_model_setup(identifier):
        raise ValueError('invalid preference identity')
    if identifier != _NAME:
        _map_entry(identifier)


def _persona(value, identifier, *, strict):
    from myai.assistant import _clean_persona
    from myai import persona_rights

    template = identifier != 'persona_custom'
    if value is None and not template:
        return None
    rights = None
    if template and isinstance(value, dict) and RIGHTS in value:
        rights = persona_rights.clean(value[RIGHTS])
        if not rights or (strict and rights != value[RIGHTS]):
            raise ValueError('invalid persona rights')
        value = {key: item for key, item in value.items() if key != RIGHTS}
    fields = _PERSONA_FIELDS | ({'id'} if template else set())
    if not isinstance(value, dict) or (strict and set(value) != fields):
        raise ValueError('invalid persona fields')
    if template and value.get('id') != identifier:
        raise ValueError('invalid template identity')
    try:
        cleaned = _clean_persona(value)
    except HTTPException as exc:
        raise ValueError('invalid persona') from exc
    if not isinstance(cleaned, dict):
        raise ValueError('invalid persona')
    if not template:
        cleaned.pop('id', None)
    try:
        for key in ('name', 'system_prompt', 'inject_prefix', 'inject_suffix'):
            cleaned[key].encode('utf-8')
    except UnicodeError as exc:
        raise ValueError('invalid persona text') from exc
    if template:
        if not cleaned['name'].strip():
            raise ValueError('template name required')
        cleaned['id'] = identifier
        if rights:
            cleaned[RIGHTS] = rights
    return cleaned


_ABOUT_KEY = 'myai_about_me'
_PROMPTS_KEY = 'myai_prompts'


def joined(pages, current, incoming):
    """Both devices' page „Über dich“ or prompts in one; ``pages`` is the module they belong to."""
    try:
        return pages.merge(current, incoming) if current is not None else pages.normalize(incoming)
    except ValueError:
        return pages.normalize(incoming)  # an unreadable one here: the other device's counts


def _model_value(identifier, value):
    from myai import model_setup
    from myai.assistant_name import clean

    if identifier == _NAME:
        if not isinstance(value, str) or clean(value) != value:
            raise ValueError('invalid assistant name')
        return value
    key, entry = _map_entry(identifier)
    if key == 'myai_provider_setup':
        return model_setup.clean_setup(entry, value)
    if key == 'myai_model_roles':
        return model_setup.clean_role(entry, value)
    return model_setup.clean_persona_model(entry, value)


def _sites(value):
    from myai import web_sites

    if not isinstance(value, dict) or set(value) != {'never', 'only', 'allowed'} or type(value['only']) is not bool:
        raise ValueError('invalid site lists')
    return {
        'never': web_sites._clean(value['never']),
        'only': value['only'],
        'allowed': web_sites._clean(value['allowed']),
    }


def stored_sites(prefs):
    """The site lists of these owner preferences as a record value, or None while they were never saved."""
    from myai import web_sites

    if not any(key in prefs for key in web_sites.KEYS):
        return None
    return {
        'never': prefs.get(web_sites.NEVER, []),
        'only': prefs.get(web_sites.ONLY, False),
        'allowed': prefs.get(web_sites.ALLOWED, []),
    }


TOO_LONG_NAMES = {'never': 'Nie besuchen', 'allowed': 'Erlaubte Seiten'}


def too_long_sites(one, other):
    """The lists („Nie besuchen“, „Erlaubte Seiten“) whose join would hold more sites than a list may."""
    from myai.web_sites import MAX_ENTRIES

    one, other = _sites(one), _sites(other)
    joined = {'never': set(one['never']) | set(other['never'])}
    if not one['only'] and not other['only']:
        joined['allowed'] = set(one['allowed']) | set(other['allowed'])
    return [TOO_LONG_NAMES[key] for key, sites in joined.items() if len(sites) > MAX_ENTRIES]


def stricter_sites(one, other):
    """Both devices changed the lists: never looser than either wants. The same on both devices.

    „Nie besuchen“ holds the sites of both; „Nur bestimmte Seiten besuchen“ is on if one has it on; then only the
    sites both allow (or those of the one that has it on) count as allowed. A join longer than a list may be is no
    join (ValueError): no block is lifted silently; the lists stay a conflict until one device shortens them.
    """
    if too_long_sites(one, other):
        raise ValueError('site lists too long together')
    one, other = _sites(one), _sites(other)
    if one['only'] and other['only']:
        allowed = set(one['allowed']) & set(other['allowed'])
    elif one['only'] or other['only']:
        allowed = set(one['allowed'] if one['only'] else other['allowed'])
    else:
        allowed = set(one['allowed']) | set(other['allowed'])
    return {
        'never': sorted(set(one['never']) | set(other['never'])),
        'only': one['only'] or other['only'],
        'allowed': sorted(allowed),
    }


def _pause(value):
    from myai.automation_pause import clean_wish

    return clean_wish(value)


def newer_pause(mine, theirs):
    """Paket P: both devices switched „Alle anhalten“ at once. The newer switch counts, the same on both devices;
    at the very same moment „angehalten“ (nothing runs, nothing costs). None: no such pair."""
    if mine is None or theirs is None or mine['kind'] != 'preference' or mine['id'] != PAUSE or theirs['id'] != PAUSE:
        return None
    try:
        one, other = _pause(mine['values']['value']), _pause(theirs['values']['value'])
    except ValueError:
        return None
    from datetime import datetime

    newer = max((one, other), key=lambda wish: (datetime.fromisoformat(wish['at']), wish['paused']))
    return {**mine, 'values': {'value': newer}}


def _value(identifier, value, *, strict):
    if identifier == PAUSE:
        clean = _pause(value)
        if strict and clean != value:
            raise ValueError('invalid pause')
        return clean
    if identifier == SITES:
        clean = _sites(value)
        if strict and clean != value:
            raise ValueError('invalid site lists')
        return clean
    if identifier == ABOUT:
        from myai.about_me import normalize as about

        clean = about(value)
        if strict and clean != value:
            raise ValueError('invalid page about the person')
        return clean
    if identifier == PROMPTS:
        from myai.prompts import normalize as prompts

        clean = prompts(value)
        if strict and clean != value:
            raise ValueError('invalid prompts')
        return clean
    if identifier == 'persona_custom' or _TEMPLATE.fullmatch(identifier):
        return _persona(value, identifier, strict=strict)
    if is_model_setup(identifier):
        return _model_value(identifier, value)
    if identifier in ('myai_context_auto_compact', CHATS):
        if type(value) is not bool:
            raise ValueError('invalid preference flag')
        return value
    from myai.context_preferences import _NUMBERS

    _, low, high = _NUMBERS[identifier]
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not low <= value <= high
        or not math.isfinite(value)
        or (identifier.endswith('_chars') and type(value) is not int)
    ):
        raise ValueError('invalid numeric preference')
    return value if identifier.endswith('_chars') else float(value)


def normalize(record):
    if not isinstance(record, dict) or set(record) != {'id', 'kind', 'values'} or record['kind'] != 'preference':
        raise ValueError('invalid preference record')
    identifier = record['id']
    check_identifier(identifier)
    values = record['values']
    if not isinstance(values, dict) or set(values) != {'value'}:
        raise ValueError('invalid preference fields')
    return {
        'id': identifier,
        'kind': 'preference',
        'values': {'value': _value(identifier, values['value'], strict=True)},
    }


def _record(identifier, value):
    return {
        'id': identifier,
        'kind': 'preference',
        'values': {'value': _value(identifier, value, strict=False)},
    }


def _every_rights():
    """Every possible ``rights`` of a template (a few hundred), the empty one first."""
    from itertools import product

    from myai import persona_rights

    areas = list(persona_rights.AREAS)
    options = [(None, *persona_rights.AREAS[area][1]) for area in areas]
    for values in product(*options):
        yield {area: value for area, value in zip(areas, values) if value is not None}


def join_persona(mine, theirs, base=None):
    """P1 (protocol 36): both devices changed one personality at once. Both take the same joined template instead of
    a conflict that is never resolved: per area the stricter rights of both; the text of the one that changed it (from
    ``base``, the hash both last agreed on), or, both changed, the same of the two on both devices. None: no join."""
    from myai import persona_rights
    from myai.app.device_sync_merge import digest

    if mine is None or theirs is None or mine['kind'] != 'preference' or not _TEMPLATE.fullmatch(mine['id']):
        return None
    one, other = mine['values']['value'], theirs['values']['value']
    if not isinstance(one, dict) or not isinstance(other, dict):
        return None

    def text(value):
        return {key: item for key, item in value.items() if key != RIGHTS}

    def record(words, rights):
        return {**mine, 'values': {'value': {**words, **({RIGHTS: rights} if rights else {})}}}

    try:
        rights = persona_rights.stricter_rights(
            persona_rights.clean(one.get(RIGHTS, {})), persona_rights.clean(other.get(RIGHTS, {}))
        )
    except ValueError:
        return None

    def unchanged(words):
        # The base is only a hash: was it these words with any rights?
        return base is not None and any(digest(record(words, choice)) == base for choice in _every_rights())

    if text(one) == text(other):
        words = text(one)
    elif unchanged(text(one)):
        words = text(other)  # only the other device changed the text
    elif unchanged(text(other)):
        words = text(one)
    else:
        words = max(
            (text(one), text(other)), key=lambda value: digest(record(value, None))
        )  # both changed it: the same on both devices
    return record(words, rights)


def _templates(prefs):
    """Return indexed templates and whether an unidentifiable item exists."""
    raw = prefs.get('persona_templates', [])
    if not isinstance(raw, list):
        return {}, True
    index, ambiguous = {}, False
    for item in raw:
        identifier = item.get('id') if isinstance(item, dict) else None
        if not isinstance(identifier, str) or not _TEMPLATE.fullmatch(identifier):
            ambiguous = True
            continue
        index.setdefault(identifier, []).append(item)
    return index, ambiguous


def _map_values(prefs, known):
    """Model setup entries as {identifier: [value]} and identifiers that cannot sync."""
    values, blocked = {}, set()
    if _NAME in prefs:
        values[_NAME] = [prefs[_NAME]]
    for prefix, key in _MAPS:
        entries = prefs.get(key, {})
        if not isinstance(entries, dict):
            blocked.update(identifier for identifier in known if identifier.startswith(prefix))
            continue
        for entry, value in entries.items():
            identifier = prefix + str(entry)
            if value is None:
                continue  # A role without a choice follows the chat model, like a missing one.
            try:
                check_identifier(identifier)
            except ValueError:
                continue  # Only on this device, e.g. the local model server.
            values[identifier] = [value]
    return values, blocked


def export_with_blocked(prefs, *, limit, known_ids=()):
    if not isinstance(prefs, dict) or type(limit) is not int or limit < 1:
        raise ValueError('invalid preferences or limit')
    known = set(known_ids)
    for identifier in known:
        check_identifier(identifier)
    if len(known) > limit:
        raise ValueError('preference export limit exceeded')
    templates = prefs.get('persona_templates', [])
    if isinstance(templates, list) and len(templates) > 2 * limit:
        raise ValueError('preference export limit exceeded')
    index, ambiguous = _templates(prefs)
    records, blocked = [], set()
    values = {key: [prefs[key]] for key in _SCALARS if key in prefs}
    values.update(index)
    model_values, blocked = _map_values(prefs, known)
    values.update(model_values)
    if prefs.get(_ABOUT_KEY) is not None:
        values[ABOUT] = [prefs[_ABOUT_KEY]]
    if stored_sites(prefs) is not None:
        values[SITES] = [stored_sites(prefs)]
    if CHATS in prefs:
        values[CHATS] = [prefs[CHATS]]
    from myai import prompts

    # An entry that cannot be read stays here, the others travel.
    if own := prompts.readable(prefs.get(_PROMPTS_KEY)):
        values[PROMPTS] = [own]
    if prefs.get(PAUSE) is not None:
        values[PAUSE] = [prefs[PAUSE]]
    for identifier, items in values.items():
        try:
            if len(items) != 1:
                raise ValueError('duplicate template')
            records.append(_record(identifier, items[0]))
        except ValueError:
            blocked.add(identifier)
    if ambiguous:
        blocked.update(
            identifier for identifier in known if _TEMPLATE.fullmatch(identifier) and identifier not in index
        )
    if len(records) > limit or len(blocked) > limit:
        raise ValueError('preference export limit exceeded')
    return sorted(records, key=lambda record: record['id']), sorted(blocked)


def apply_batch(prefs, changes):
    """Apply independent comparisons to a copy and return rejected IDs."""
    if not isinstance(prefs, dict) or not isinstance(changes, (list, tuple)):
        raise ValueError('invalid preferences or changes')
    normalized, seen = [], set()
    for change in changes:
        if not isinstance(change, (list, tuple)) or len(change) != 2:
            raise ValueError('invalid preference change')
        existing, incoming = change
        if existing is None and incoming is None:
            raise ValueError('change requires a preference')
        existing = normalize(existing) if existing is not None else None
        incoming = normalize(incoming) if incoming is not None else None
        identifier = (existing or incoming)['id']
        if (incoming and incoming['id'] != identifier) or identifier in seen:
            raise ValueError('duplicate or changed preference identity')
        seen.add(identifier)
        normalized.append((identifier, existing, incoming))
    result, rejected = dict(prefs), set()
    for identifier, existing, incoming in normalized:
        if identifier in (ABOUT, PROMPTS):
            from myai import about_me, prompts

            # „Über dich“ and the prompts are joined, never compared: both devices keep what the other wrote. A removal
            # is never carried (clearing writes an empty page, or back to the original, with new times instead).
            key, pages = (_ABOUT_KEY, about_me) if identifier == ABOUT else (_PROMPTS_KEY, prompts)
            if incoming is not None:
                result[key] = joined(pages, result.get(key), incoming['values']['value'])
            continue
        if identifier == SITES:
            from myai import web_sites

            try:
                raw = stored_sites(result)
                actual = _record(identifier, raw) if raw is not None else None
            except ValueError:
                rejected.add(identifier)
                continue
            if actual != existing:
                rejected.add(identifier)
                continue
            for key in web_sites.KEYS:
                result.pop(key, None)
            if incoming is not None:
                value = incoming['values']['value']
                result.update(
                    {
                        web_sites.NEVER: value['never'],
                        web_sites.ONLY: value['only'],
                        web_sites.ALLOWED: value['allowed'],
                    }
                )
            continue
        is_template = bool(_TEMPLATE.fullmatch(identifier))
        mapped = _map_entry(identifier) if is_model_setup(identifier) and identifier != _NAME else None
        if mapped:
            key, entry = mapped
            entries = result.get(key, {})
            if not isinstance(entries, dict):
                rejected.add(identifier)
                continue
            raw = entries.get(entry)
            try:
                actual = _record(identifier, raw) if raw is not None else None
            except ValueError:
                rejected.add(identifier)
                continue
            if actual != existing:
                rejected.add(identifier)
                continue
            entries = dict(entries)
            if incoming is None:
                entries.pop(entry, None)
            else:
                entries[entry] = incoming['values']['value']
            result[key] = entries
            continue
        if is_template:
            index, ambiguous = _templates(result)
            items = index.get(identifier, [])
            if (len(items) > 1) or (not items and ambiguous):
                rejected.add(identifier)
                continue
            present = bool(items)
            raw = items[0] if present else None
        else:
            present = identifier in result
            raw = result.get(identifier)
        try:
            actual = _record(identifier, raw) if present else None
        except ValueError:
            rejected.add(identifier)
            continue
        if actual != existing:
            rejected.add(identifier)
            continue
        if is_template:
            templates = list(result.get('persona_templates', []))
            if present:
                position = next(
                    i for i, item in enumerate(templates) if isinstance(item, dict) and item.get('id') == identifier
                )
                if incoming is None:
                    del templates[position]
                else:
                    templates[position] = incoming['values']['value']
            elif incoming is not None:
                templates.append(incoming['values']['value'])
            result['persona_templates'] = templates
        elif incoming is None:
            result.pop(identifier, None)
        else:
            result[identifier] = incoming['values']['value']
    return result, rejected
