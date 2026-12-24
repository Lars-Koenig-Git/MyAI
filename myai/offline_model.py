"""Resolve a private, on-device model for the owner."""

import ipaddress
import os
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException


async def get(owner):
    from myai.assistant import read_provider
    from myai.app.network import network_access
    from myai.engine.llm_core import _is_ollama_native_url, _ollama_api_root

    if os.environ.get('MYAI_RUNTIME') == 'android':
        from myai.app.android_local_model import record as android_record

        embedded = android_record(owner)
        if embedded is not None:
            return embedded

    record = read_provider(owner, 'local')
    if not record or not record['model']:
        raise HTTPException(409, 'Bitte zuerst ein lokales Modell in MyAI auswählen')
    origin = record['base_url']
    parts = urlsplit(origin)
    host = parts.hostname
    try:
        loopback = host == 'localhost' or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback or not _is_ollama_native_url(origin):
        raise HTTPException(409, 'Bitte Ollamas native Schnittstelle auf diesem Gerät auswählen')
    url = _ollama_api_root(origin) + '/status'
    try:
        with network_access(url):
            async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=5) as client:
                response = await client.get(url)
                response.raise_for_status()
                if response.json().get('cloud', {}).get('disabled') is True:
                    return record
    except (httpx.HTTPError, OSError, TypeError, ValueError, AttributeError):
        pass
    raise HTTPException(409, 'Ollama muss den reinen Lokalbetrieb bestätigen')


def current(owner, record):
    """Check both the selected model and the owner-bound embedded authorization."""
    if os.environ.get('MYAI_RUNTIME') == 'android':
        from myai.app.android_local_model import record as android_record

        embedded = android_record(owner)
        if record.get('kind') == 'android-llama' or embedded is not None:
            return embedded is not None and embedded == record
    from myai.assistant import read_provider

    return read_provider(owner, 'local') == record


def with_context(owner, record):
    from myai.assistant import _with_context_window
    from myai.context_usage import window_info

    if record.get('kind') == 'android-llama':
        return {
            **record,
            'provider': 'local',
            'base_url': '',
            'context_window': record['context_length'],
            '_offline_original': record.copy(),
        }
    effective = _with_context_window(owner, {**record, 'provider': 'local'})
    if not window_info(effective)[0]:
        raise HTTPException(409, 'Bitte das tatsächliche Modellfenster für Ollama unter Gesprächskontext einstellen')
    return effective
