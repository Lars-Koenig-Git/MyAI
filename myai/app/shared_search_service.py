"""Optional hosted MyAI search endpoint with installation credentials and quotas."""

import asyncio
from contextlib import closing
from datetime import datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import logging
from math import ceil
import os
from pathlib import Path
import re
import sqlite3
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_BRAVE_URL = 'https://api.search.brave.com/res/v1/web/search'
_REQUEST_LIMIT = 4096
_RESPONSE_LIMIT = 600 * 1024
_FRESHNESS = {'day': 'pd', 'week': 'pw', 'month': 'pm', 'year': 'py'}


class Lookup(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=400, strict=True)
    language: Literal['de', 'en']
    freshness: Literal['day', 'week', 'month', 'year'] | None = None


class Quota:
    def __init__(self, database, *, daily, per_installation):
        if type(daily) is not int or type(per_installation) is not int or not 1 <= per_installation <= daily:
            raise ValueError('Ungültige Suchkontingente')
        self.database = database
        self.daily = daily
        self.per_installation = per_installation
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS quota (
                day TEXT NOT NULL, scope TEXT NOT NULL, used INTEGER NOT NULL, PRIMARY KEY (day, scope)
            )''')
            db.execute('''CREATE TABLE IF NOT EXISTS provider_pause (
                id INTEGER PRIMARY KEY CHECK (id = 1), resume_at REAL NOT NULL
            )''')

    def reserve(self, installation, now):
        day = now.date().isoformat()
        with closing(sqlite3.connect(self.database, timeout=2)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            pause = db.execute('SELECT resume_at FROM provider_pause WHERE id = 1').fetchone()
            if pause and pause[0] > now.timestamp():
                return 'provider', ceil(pause[0] - now.timestamp())
            db.execute('DELETE FROM quota WHERE day < ?', (day,))
            scopes = {'total': self.daily, installation: self.per_installation}
            counts = dict(
                db.execute(
                    'SELECT scope, used FROM quota WHERE day = ? AND scope IN (?, ?)', (day, 'total', installation)
                )
            )
            if any(counts.get(scope, 0) >= limit for scope, limit in scopes.items()):
                reset = datetime.combine(now.date() + timedelta(days=1), time.min, timezone.utc)
                return 'daily', ceil((reset - now).total_seconds())
            db.executemany(
                '''INSERT INTO quota(day, scope, used) VALUES (?, ?, 1)
                ON CONFLICT(day, scope) DO UPDATE SET used = used + 1''',
                [(day, scope) for scope in scopes],
            )

    def defer_provider(self, now, seconds):
        with closing(sqlite3.connect(self.database, timeout=2)) as db, db:
            (resume_at,) = db.execute(
                '''INSERT INTO provider_pause(id, resume_at) VALUES (1, ?)
                ON CONFLICT(id) DO UPDATE SET resume_at = max(resume_at, excluded.resume_at)
                RETURNING resume_at''',
                (now.timestamp() + seconds,),
            ).fetchone()
            return ceil(resume_at - now.timestamp())


def _provider_wait(headers, now):
    def seconds(value):
        return int(value) if re.fullmatch(r'[0-9]{1,9}', value) else None

    retry = headers.get('retry-after', '').strip()
    delay = seconds(retry)
    if delay is None and retry:
        try:
            resume = parsedate_to_datetime(retry)
            if resume.tzinfo is not None:
                delay = ceil((resume - now).total_seconds())
        except (ValueError, OverflowError):
            pass
    remaining = [seconds(part.strip()) for part in headers.get('x-ratelimit-remaining', '').split(',')]
    resets = [seconds(part.strip()) for part in headers.get('x-ratelimit-reset', '').split(',')]
    if len(resets) == 1:
        applicable = resets
    elif len(resets) == len(remaining):
        applicable = [reset for left, reset in zip(remaining, resets, strict=True) if left == 0]
    else:
        applicable = []
    candidates = [value for value in (delay, *applicable) if value is not None and value >= 0]
    return max(1, max(candidates, default=30))


def _search_limit(kind, seconds):
    detail = 'Suchkontingent für heute erreicht' if kind == 'daily' else 'Der Suchanbieter meldet ein Suchlimit'
    return HTTPException(429, detail, headers={'X-MyAI-Search-Limit': kind, 'Retry-After': str(seconds)})


def search_app(search, quota, approved_hashes):
    if not approved_hashes or any(not re.fullmatch(r'[0-9a-f]{64}', value) for value in approved_hashes):
        raise ValueError('Erwartet werden SHA-256-Fingerabdrücke der freigegebenen Installationsschlüssel')
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post('/v1/search')
    async def lookup(request: Request):
        match = re.fullmatch(r'Bearer ([A-Za-z0-9_-]{43,128})', request.headers.get('authorization', ''))
        installation = hashlib.sha256(match[1].encode()).hexdigest() if match else None
        if installation not in approved_hashes:
            raise HTTPException(401, 'Suchzugang nicht freigegeben')
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > _REQUEST_LIMIT:
                raise HTTPException(413, 'Suchanfrage zu groß')
            body.extend(chunk)
        try:
            data = Lookup.model_validate_json(body)
            if any(ord(char) < 32 or ord(char) == 127 for char in data.query) or len(data.query.split()) > 75:
                raise ValueError
        except (ValidationError, ValueError):
            raise HTTPException(422, 'Ungültige Suchanfrage') from None
        now = datetime.now(timezone.utc)
        try:
            limit = await asyncio.to_thread(quota.reserve, installation, now)
        except sqlite3.Error:
            raise HTTPException(503, 'Suchkontingent ist derzeit nicht verfügbar') from None
        if limit:
            raise _search_limit(*limit)
        try:
            rows = await search(data)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429:
                now = datetime.now(timezone.utc)
                try:
                    wait = await asyncio.to_thread(quota.defer_provider, now, _provider_wait(exc.response.headers, now))
                except sqlite3.Error:
                    raise HTTPException(503, 'Suchkontingent ist derzeit nicht verfügbar') from None
                raise _search_limit('provider', wait) from None
            raise HTTPException(502, 'Der Suchanbieter konnte die Anfrage nicht annehmen') from None
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            raise HTTPException(502, 'Der Suchanbieter ist derzeit nicht verfügbar') from None
        return JSONResponse({'results': rows}, headers={'Cache-Control': 'no-store'})

    return app


async def _search_brave(data, credential):
    params = {'q': data.query, 'search_lang': data.language, 'count': 5, 'extra_snippets': 'true'}
    if data.freshness:
        params['freshness'] = _FRESHNESS[data.freshness]
    headers = {
        'X-Subscription-Token': credential,
        'Accept': 'application/json',
        'Accept-Encoding': 'identity',
        'User-Agent': 'MyAI-Search-Service/1.0',
    }
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10) as client:
        async with client.stream('GET', _BRAVE_URL, params=params, headers=headers) as response:
            response.raise_for_status()
            if response.headers.get('content-encoding', 'identity').lower() not in ('', 'identity'):
                raise ValueError
            content = bytearray()
            async for chunk in response.aiter_raw():
                if len(content) + len(chunk) > _RESPONSE_LIMIT:
                    raise ValueError
                content.extend(chunk)
    results = json.loads(content).get('web', {}).get('results', [])
    if not isinstance(results, list):
        raise ValueError
    rows = []
    for result in results[:5]:
        if isinstance(result, dict) and all(isinstance(result.get(field), str) for field in ('title', 'url')):
            description = result.get('description')
            rows.append(
                {
                    'title': result['title'][:300],
                    'url': result['url'][:4096],
                    'snippet': description[:1200] if isinstance(description, str) else '',
                }
            )
    return rows


def create_brave_app():
    """Factory for the operator's own authorized MyAI deployment."""
    logging.getLogger('httpx').setLevel(logging.WARNING)
    credential = os.environ.get('MYAI_HOSTED_BRAVE_API_KEY', '')
    if not re.fullmatch(r'[!-~]{1,4096}', credential):
        raise ValueError('Der Brave-Schlüssel für den Dienst fehlt')
    hashes = set(os.environ.get('MYAI_SEARCH_INSTALLATION_HASHES', '').split())
    database = Path(os.environ['MYAI_SEARCH_QUOTA_DB'])
    if not database.is_absolute():
        raise ValueError('Das Suchkontingent benötigt einen absoluten Datenbankpfad')
    quota = Quota(
        database,
        daily=int(os.environ['MYAI_SEARCH_DAILY_LIMIT']),
        per_installation=int(os.environ['MYAI_SEARCH_INSTALLATION_LIMIT']),
    )

    async def search(data):
        return await _search_brave(data, credential)

    return search_app(search, quota, hashes)
