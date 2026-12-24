"""U6: the model setup a paired device takes over, never with a key.

The chosen provider and model, the model roles, the persona models and the
assistant's name travel with the normal preference sync. Provider endpoints live
in the ModelEndpoint table next to their encrypted key, so a key-free copy of
each endpoint (model and address) is kept in the preference
`myai_provider_setup`. A synced setup creates or updates the endpoint without a
key and never changes or clears a key that is already there.

What only works on this device stays local: the local model server, the model
loaded on this phone and any address on this device (loopback).
"""

import ipaddress
import json
import re
import socket
from urllib.parse import urlsplit

from fastapi import HTTPException

from myai.base.database import ModelEndpoint

SETUP = 'myai_provider_setup'
ROLES_PREF = 'myai_model_roles'
PERSONA_MODELS = 'myai_persona_models'
_TEMPLATE = re.compile(r'user-[A-Za-z0-9_-]{1,80}\Z')


def _assistant():
    from myai import assistant

    return assistant


# An endpoint that already exists here but only works here (or in this network).
LOCAL_ONLY = {'local_only': True}


def _ip(host):
    """The address a numeric host means, also in short forms like 127.1 or 0x7f000001."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if not host or not all(part and all(c in '0123456789abcdefx' for c in part) for part in host.split('.')):
        return None
    try:
        return ipaddress.ip_address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def on_device(url):
    """True for an address that reaches only this device or its local network.

    Such an endpoint never syncs and never takes a key from another device.
    Unreadable addresses count as local, so they stay where they are.
    """
    try:
        host = (urlsplit(url).hostname or '').rstrip('.').lower()
    except (TypeError, ValueError):
        return True
    if not host or host in ('localhost', 'localhost.localdomain') or host.endswith(('.localhost', '.local')):
        return True
    address = _ip(host)
    if address is None:
        return False
    if getattr(address, 'ipv4_mapped', None):
        address = address.ipv4_mapped
    return not address.is_global or address.is_multicast


def shared_provider(provider):
    """A provider whose setup may go to another device; never the local server or the phone model (L1b)."""
    return isinstance(provider, str) and provider in _assistant()._PROVIDER_SPECS and provider not in ('local', 'phone')


def _model_name(value, *, required):
    if (
        not isinstance(value, str)
        or len(value) > 120
        or value != value.strip()
        or (required and not value)
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError('invalid model name')
    return value


def _address(provider, value):
    assistant = _assistant()
    if not shared_provider(provider) or not isinstance(value, str):
        raise ValueError('invalid provider')
    if provider in assistant._ADVANCED:
        try:
            cleaned = assistant._valid_base_url(value)
        except HTTPException:
            raise ValueError('invalid address') from None
        if cleaned != value or on_device(value):
            raise ValueError('device-only address')
        return value
    if value != assistant._PROVIDER_SPECS[provider]['base_url']:
        raise ValueError('fixed provider address changed')
    return value


def clean_setup(provider, value):
    """The key-free part of one provider endpoint; raises ValueError."""
    if not isinstance(value, dict) or set(value) != {'model', 'base_url'}:
        raise ValueError('invalid provider setup')
    return {'model': _model_name(value['model'], required=False), 'base_url': _address(provider, value['base_url'])}


def clean_role(role, value):
    """One saved model role; a role on a device-only model raises ValueError."""
    from myai.model_roles import IMAGE_APIS, ROLES

    if role not in ROLES or not isinstance(value, dict):
        raise ValueError('invalid model role')
    fields = {'provider', 'model', 'base_url'} | ({'api'} if role == 'images' else set())
    if set(value) - {'invalidated'} != fields or value.get('invalidated', True) is not True:
        raise ValueError('invalid model role fields')
    provider = value['provider']
    cleaned = {
        'provider': provider,
        'model': _model_name(value['model'], required=True),
        'base_url': _address(provider, value['base_url']),
    }
    if role == 'images':
        if value['api'] != IMAGE_APIS.get(provider):
            raise ValueError('invalid image interface')
        cleaned['api'] = value['api']
    if 'invalidated' in value:
        cleaned['invalidated'] = True
    return cleaned


def clean_persona_model(template_id, value):
    if not _TEMPLATE.fullmatch(template_id) or not shared_provider(value):
        raise ValueError('invalid persona model')
    return value


def clean_role_id(role):
    """A role that travels to paired devices; ValueError for others.

    „Automatisch lernen“ (``upkeep``, O1 Paket 2) stays on the device it was chosen on: each device keeps
    its texts up to date itself, and devices older than it would refuse the record.
    """
    from myai.model_roles import ROLES

    if role not in ROLES or role == 'upkeep':
        raise ValueError('invalid model role')


def clean_template_id(template_id):
    if not isinstance(template_id, str) or not _TEMPLATE.fullmatch(template_id):
        raise ValueError('invalid template identity')


def _row(db, owner, provider):
    assistant = _assistant()
    return db.query(ModelEndpoint).filter_by(id=assistant._endpoint_id(owner, provider), owner=owner).first()


def _entry(provider, row):
    """The key-free copy of an endpoint row, or LOCAL_ONLY if it stays on this device.

    LOCAL_ONLY blocks the provider in the sync, so a peer cannot replace it.
    """
    models = _assistant()._models(row.pinned_models)
    try:
        return clean_setup(provider, {'model': models[0] if len(models) == 1 else '', 'base_url': row.base_url})
    except ValueError:
        return dict(LOCAL_ONLY)


def seed(db, owner, prefs):
    """Copy existing endpoints once, so setups from before U6 sync too. Returns True if changed."""
    if isinstance(prefs.get(SETUP), dict):
        return False
    setup = {}
    for provider in _assistant()._PROVIDER_SPECS:
        if shared_provider(provider) and (row := _row(db, owner, provider)) is not None:
            setup[provider] = _entry(provider, row)
    prefs[SETUP] = setup
    return True


def remember(db, owner, provider):
    """Keep the key-free copy in line after a local save or delete. Call after commit."""
    from myai.api.prefs_routes import _update_for_user

    assistant = _assistant()
    if not shared_provider(provider):
        return
    row = _row(db, owner, provider)
    entry = _entry(provider, row) if row is not None else None
    current = assistant._owner_preferences(owner).get(SETUP)
    if isinstance(current, dict) and current.get(provider) == entry and (entry or provider not in current):
        return

    def update(prefs):
        seed(db, owner, prefs)
        setup = dict(prefs[SETUP])
        if entry is None:
            setup.pop(provider, None)
        else:
            setup[provider] = entry
        prefs[SETUP] = setup

    _update_for_user(owner, update, inherit_legacy=False)


def apply_setup(db, owner, before, after):
    """Bring endpoints in line with a synced setup in the caller's transaction.

    Keys are never written, changed or cleared here: a key stays with the
    address it was given for, and an endpoint with a key is never removed.
    Returns (kept, moved): providers whose setup could not apply (the endpoint
    here works only on this device, or its key belongs to another address),
    and (provider, address) changes made.
    """
    assistant = _assistant()
    before = before if isinstance(before, dict) else {}
    after = after if isinstance(after, dict) else {}
    kept, moved = set(), []
    for provider in sorted(set(before) | set(after)):
        if before.get(provider) == after.get(provider) or not shared_provider(provider):
            continue
        try:
            wanted = clean_setup(provider, after[provider]) if after.get(provider) is not None else None
        except ValueError:
            continue
        row = _row(db, owner, provider)
        if row is not None:
            assistant._canonicalize_old_openai(row, provider)
        pinned = json.dumps([wanted['model']] if wanted and wanted['model'] else [])
        if row is not None and on_device(row.base_url):
            kept.add(provider)  # Works only here: a peer never replaces or removes it.
            continue
        if wanted is None:
            if row is not None and not row.api_key:
                db.delete(row)
        elif row is None:
            db.add(
                ModelEndpoint(
                    id=assistant._endpoint_id(owner, provider),
                    owner=owner,
                    name=assistant._PROVIDER_SPECS[provider]['label'],
                    base_url=wanted['base_url'],
                    pinned_models=pinned,
                    cached_models='[]',
                    model_refresh_mode='manual',
                )
            )
        elif row.base_url != wanted['base_url'] and row.api_key:
            kept.add(provider)
        else:
            if row.base_url != wanted['base_url']:
                row.base_url = wanted['base_url']
                row.cached_models = '[]'
                moved.append((provider, wanted['base_url']))
            row.pinned_models = pinned
            row.model_refresh_mode = 'manual'
    return kept, moved


def _usable(db, owner, binding):
    """True if the endpoint here (after the setup was applied) is the one the role names."""
    if not isinstance(binding, dict) or not shared_provider(binding.get('provider')):
        return True
    row = _row(db, owner, binding['provider'])
    return row is None or row.base_url == binding.get('base_url')


def _revert(result, before, key, entry):
    """Put one map entry back to its value before the sync."""
    old = before.get(key) if isinstance(before.get(key), dict) else {}
    values = dict(result.get(key) or {})
    if entry in old:
        values[entry] = old[entry]
    else:
        values.pop(entry, None)
    result[key] = values


def apply_synced(db, owner, before, after):
    """Apply the model setup of synced preferences in the caller's transaction.

    Returns (preferences, rejected identifiers, notices). A setup, role or
    personality model that cannot work here (the endpoint here works only on
    this device, or names another address) keeps its local value and counts as
    rejected, so the sync shows it instead of drifting. Notices are
    ('address', provider label, address) or ('main', provider label, model).
    """
    assistant = _assistant()
    result, rejected, notices = dict(after), set(), []
    old_setup = before.get(SETUP) if isinstance(before.get(SETUP), dict) else {}
    kept, moved = apply_setup(db, owner, old_setup, after.get(SETUP))
    for provider in kept:
        _revert(result, before, SETUP, provider)
        rejected.add('model-provider-' + provider)
    old_roles = before.get(ROLES_PREF) if isinstance(before.get(ROLES_PREF), dict) else {}
    if isinstance(result.get(ROLES_PREF), dict):
        for role, binding in list(result[ROLES_PREF].items()):
            if binding != old_roles.get(role) and not _usable(db, owner, binding):
                _revert(result, before, ROLES_PREF, role)
                rejected.add('model-role-' + role)
    old_personas = before.get(PERSONA_MODELS) if isinstance(before.get(PERSONA_MODELS), dict) else {}
    if isinstance(result.get(PERSONA_MODELS), dict):
        for template_id, provider in list(result[PERSONA_MODELS].items()):
            if provider == old_personas.get(template_id) or not shared_provider(provider):
                continue
            row = _row(db, owner, provider)
            if provider in kept or (row is not None and on_device(row.base_url)):
                _revert(result, before, PERSONA_MODELS, template_id)
                rejected.add('persona-model-' + template_id)
    for provider, address in moved:
        notices.append(('address', assistant._PROVIDER_SPECS[provider]['label'], address))
    roles = result.get(ROLES_PREF) if isinstance(result.get(ROLES_PREF), dict) else {}
    main = roles.get('main')
    if isinstance(main, dict) and main != old_roles.get('main') and shared_provider(main.get('provider')):
        notices.append(('main', assistant._PROVIDER_SPECS[main['provider']]['label'], str(main.get('model'))))
    return result, rejected, notices
