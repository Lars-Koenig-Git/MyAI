"""„Automatisch lernen“ (Rolle upkeep): wie gut pflegt ein Modell Teil C des Projektblatts und „Über dich“?

Nutzt nur die erfundenen Daten in de_upkeep.json und ein Wegwerf-Profil unter $TMPDIR (am Ende gelöscht). Der Weg
ist der des Produkts: Modell über die normalen Routen wählen (lokal „Verwenden“, Together AI „Verbinden und
Modelle suchen“, dann Rolle „Automatisch lernen“), Daten in die Datenbank, dann ``project_sheet.look`` und
``about_me.look`` mit ihren Systemtexten, ``upkeep.ask`` und ihrer Antwortverarbeitung. Mitgeschrieben werden nur
Rohantwort, Zeit und Kosten (MyAIs Kostenzähler).

    TMPDIR=/dev/shm/myai-n1h-tmp .venv/bin/python -B tools/upkeep_eval/run.py --local qwen3-8b --out DATEI.json
    … run.py --key-check            (meldet nur, ob TOGETHER_API_KEY in modell.env gesetzt ist)
    … run.py --together --probe --out DATEI.json   (ein Aufruf), dann ohne --probe
    … run.py --report DATEI.json …

Together: der Schlüssel kommt nur aus ~/.config/myai-test/modell.env in die Umgebung dieses Prozesses und über die
normale Einstellung ins Wegwerf-Profil; er wird nie ausgegeben. Die Kosten aller Läufe stehen in --ledger; ein
Aufruf, der die Grenze (--budget) überschreiten könnte, wird nicht mehr gestartet.
"""

import argparse
import asyncio
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
DATA = json.loads(Path(__file__).with_name('de_upkeep.json').read_text(encoding='utf-8'))
PROJECT_OWNER = 'projekte'
ENV_FILE = Path.home() / '.config/myai-test/modell.env'
KEY_NAME = 'TOGETHER_API_KEY'
TOGETHER_MODEL = 'deepseek-ai/DeepSeek-V4.1-Flash-1017'  # MyAIs Vorschlag (myai/model_catalog.py)


def _load_key():
    """modell.env into this process's environment; nothing of it is printed. True if the key is set."""
    for line in ENV_FILE.read_text(encoding='utf-8').splitlines():
        name, sep, value = line.strip().partition('=')
        name = name.strip().removeprefix('export ').strip()
        if sep and name == KEY_NAME and value.strip():
            os.environ[KEY_NAME] = value.strip().strip('"').strip("'")
    return bool(os.environ.get(KEY_NAME))


def _profile():
    folder = tempfile.mkdtemp(prefix='myai-upkeep-eval-')
    os.environ['ODYSSEUS_DATA_DIR'] = folder
    os.environ['DATABASE_URL'] = f'sqlite:///{Path(folder) / "eval.sqlite"}'
    os.environ['MYAI_SYNTHETIC_DEMO'] = '1'
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    return folder


def _pattern(text):
    return re.compile(text, re.IGNORECASE)


def _ago(minutes):
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes)


# ------------------------------------------------------------------------------------------- the product's way


class Product:
    """The few product parts the measurement calls, imported after the profile is set."""

    def __init__(self):
        from fastapi import FastAPI, Request

        import myai.assistant  # noqa: F401 - registers the provider routes on the shared router
        from myai import about_me, local_models, model_roles, project_sheet, upkeep, usage_costs
        from myai.assistant_base import router as assistant_router
        from myai.app.brain_database import open_database
        from myai.base import database
        from myai.engine import llm_core

        open_database()
        self.database, self.upkeep, self.costs = database, upkeep, usage_costs
        self.sheet, self.about, self.llm = project_sheet, about_me, llm_core
        app = FastAPI()

        @app.middleware('http')
        async def identity(request: Request, call_next):
            request.state.current_user = request.headers.get('x-user')
            request.state.api_token = False
            return await call_next(request)

        app.include_router(assistant_router)
        app.include_router(model_roles.router)
        app.include_router(local_models.router)
        self.app = app

    async def call(self, owner, method, path, body=None):
        import httpx

        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url='http://eval') as client:
            response = await client.request(method, path, json=body, headers={'x-user': owner})
        if response.status_code != 200:
            raise RuntimeError(f'{method} {path}: HTTP {response.status_code} {response.text[:300]}')
        return response.json()

    async def choose_local(self, owner, catalog_id):
        """Like „Verwenden“ in the list of local models, then „Automatisch lernen“ with that model."""
        from myai.assistant import read_provider

        await self.call(owner, 'POST', '/api/myai/assistant/local-models/ollama/use', {'model': catalog_id})
        record = read_provider(owner, 'local')
        return await self._role(owner, 'local', record['model'], record['base_url'])

    async def choose_together(self, owner, key):
        """Like „Verbinden und Modelle suchen“ with the key, then the suggested model and the role."""
        body = {'provider': 'together', 'api_key': key, 'approved': True}
        listed = await self.call(owner, 'POST', '/api/myai/assistant/providers/models', body)
        suggested = (listed.get('choices') or {}).get('suggested')
        if suggested != TOGETHER_MODEL:
            raise RuntimeError(f'MyAI schlägt {suggested} statt {TOGETHER_MODEL} vor.')
        saved = await self.call(
            owner, 'POST', '/api/myai/assistant/providers', {'provider': 'together', 'model': TOGETHER_MODEL}
        )
        return await self._role(owner, 'together', TOGETHER_MODEL, saved['base_url'])

    async def _role(self, owner, provider, model, base_url):
        body = {'roles': {'upkeep': {'provider': provider, 'model': model, 'base_url': base_url}}}
        roles = await self.call(owner, 'POST', '/api/myai/assistant/model-roles', body)
        if not roles['roles']['upkeep']['ready']:
            raise RuntimeError('Die Rolle „Automatisch lernen“ ist nicht bereit.')
        if self.upkeep.model_for(owner) is None:
            raise RuntimeError('MyAI findet kein Modell für „Automatisch lernen“.')
        return model

    # ---------------------------------------------------------------------------------------------- the data

    def seed(self):
        from myai.base.database import ChatMessage, Document, Project, ProjectSource, Session

        with self.database.SessionLocal.begin() as db:
            for project in DATA['projects']:
                db.add(
                    Project(
                        id=project['id'],
                        owner=PROJECT_OWNER,
                        name=project['name'],
                        instructions=project['instructions'],
                        context=project['context'],
                    )
                )
                for index, item in enumerate(project['files']):
                    changed = _ago(10_000 - 100 * index)
                    if item['kind'] == 'file':
                        db.add(
                            ProjectSource(
                                id=item['id'],
                                project_id=project['id'],
                                kind='file',
                                reference=item['id'] + '.txt',
                                title=item['title'],
                                content=item['content'],
                                attachment={'attachment_id': item['id'] + '.txt', 'name': item['title']},
                                truncated=False,
                            )
                        )
                    else:
                        db.add(
                            Document(
                                id=item['id'],
                                owner=PROJECT_OWNER,
                                title=item['title'],
                                current_content=item['content'],
                                project_id=project['id'],
                                created_at=changed,
                                updated_at=changed,
                            )
                        )
                for chat in project['chats']:
                    self._chat(db, Session, ChatMessage, PROJECT_OWNER, chat['id'], chat['name'], project['name'])
                    self._said(db, Session, ChatMessage, chat['id'], chat['said'])
            for person in DATA['persons']:
                for index in range(3):
                    self._chat(db, Session, ChatMessage, person['id'], f'{person["id"]}-{index}', 'Chat', None)
                for index, said in enumerate(person['said']):
                    self._said(db, Session, ChatMessage, f'{person["id"]}-{index % 3}', [said])
        for project in DATA['projects']:
            if project['correction']:
                with self.database.SessionLocal.begin() as db:
                    row = db.get(Project, project['id'])
                    fix = project['correction']
                    self.sheet.correct(db, PROJECT_OWNER, row, fix['key'], 'set', fix['text'])
        for person in DATA['persons']:
            fix, deleted = person['correction'], person['deleted']

            def update(state, fix=fix, deleted=deleted):
                for key in self.about.LINES:  # what it learns shows at once; nothing sensitive
                    self.about.set_mode(state, key, 'never' if key in self.about.SENSITIVE else 'auto')
                if fix:
                    self.upkeep.set_yours(state['learned'], fix['key'], 'set', fix['text'])
                for key in deleted:
                    self.upkeep.set_yours(state['learned'], key, 'gone')

            self.about.change(person['id'], update)

    @staticmethod
    def _chat(db, Session, ChatMessage, owner, identifier, name, folder):
        db.add(Session(id=identifier, name=name, endpoint_url='', model='', owner=owner, folder=folder))
        db.flush()

    @staticmethod
    def _said(db, Session, ChatMessage, session_id, said):
        session = db.get(Session, session_id)
        for item in said:
            when = _ago(item['at'])
            db.add(
                ChatMessage(
                    id=f'{session_id}-{item["at"]}',
                    session_id=session_id,
                    role='user',
                    content=item['text'],
                    timestamp=when,
                )
            )
            if session.last_message_at is None or when > session.last_message_at:
                session.last_message_at = when

    def add_second(self):
        from myai.base.database import ChatMessage, Session

        with self.database.SessionLocal.begin() as db:
            for project in DATA['projects']:
                self._said(db, Session, ChatMessage, project['second']['chat'], project['second']['said'])
            for person in DATA['persons']:
                self._said(db, Session, ChatMessage, f'{person["id"]}-0', person['second']['said'])

    # ------------------------------------------------------------------------------------------- the states

    def sheet_state(self, project_id):
        from myai.base.database import Project

        with self.database.SessionLocal() as db:
            row = db.get(Project, project_id)
            state = self.sheet.stored(row)
            parts = self.sheet.sections(db, PROJECT_OWNER, row, state=state)
            titles = {item['key']: item['title'] for item in parts['files'] + parts['chats']}
            budget = self.sheet.budget(row)
        return state, titles, budget

    def about_state(self, owner):
        return self.about.stored(owner)['learned']


# ------------------------------------------------------------------------------------------------ recording


class Recorder:
    """Pass-through wrappers around the model stream and ``upkeep.ask``: they only write down what went by."""

    def __init__(self, product):
        self.current = None
        stream, ask = product.llm.stream_llm, product.upkeep.ask

        async def stream_llm(*args, **kwargs):
            async with aclosing(stream(*args, **kwargs)) as source:
                async for chunk in source:
                    if self.current is not None and (chunk.startswith('event: error') or '"error"' in chunk):
                        self.current['stream_error'] = chunk[:400]
                    for line in chunk.splitlines():
                        if line.startswith('data: ') and line != 'data: [DONE]' and self.current is not None:
                            try:
                                event = json.loads(line[6:])
                            except ValueError:
                                continue
                            if isinstance(event.get('delta'), str):
                                field = 'thinking' if event.get('thinking') else 'text'
                                self.current[field] = self.current.get(field, '') + event['delta']
                    yield chunk

        async def recording_ask(*args, **kwargs):
            answer = await ask(*args, **kwargs)
            if self.current is not None:
                self.current['answer'] = answer
            return answer

        product.llm.stream_llm = stream_llm
        product.upkeep.ask = recording_ask


# ------------------------------------------------------------------------------------------------ the checks


def _flat(answer, kind):
    """{key: text} of the model's raw answer, keyed like the stored lines."""
    if not isinstance(answer, dict):
        return {}
    if kind == 'about_me':
        lines = answer.get('lines')
        return {key: value for key, value in lines.items() if isinstance(value, str)} if isinstance(lines, dict) else {}
    flat = {key: answer[key] for key in ('about', 'topics') if isinstance(answer.get(key), str)}
    for part, prefix in (('files', 'file'), ('chats', 'chat')):
        if isinstance(answer.get(part), dict):
            flat.update({f'{prefix}:{key}': value for key, value in answer[part].items() if isinstance(value, str)})
    return flat


def _hits(rules, texts, *, skip_key=None):
    found = []
    for rule in rules:
        pattern = _pattern(rule['pattern'])
        for key, text in texts.items():
            if rule.get('keys') and key not in rule['keys']:
                continue
            if rule['type'] == 'korrektur' and key == skip_key:
                continue
            if pattern.search(text):
                found.append({'type': rule['type'], 'key': key, 'pattern': rule['pattern'], 'text': text})
    return found


def _sentences(text):
    return len([part for part in re.split(r'(?<=[.!?])\s+', text.strip()) if part])


def _layer(state):
    """MyAI's own text of every line, also where a correction of the person shows instead."""
    return {key: entry['myai']['text'] for key, entry in state['lines'].items() if entry.get('myai', {}).get('text')}


def check(case, kind, shown, raw, *, layer, budget, known=(), deleted=()):
    """Required facts in MyAI's lines, forbidden things in the shown lines and in the raw answer, format."""
    mine = {key: text for key, (text, by) in shown.items() if by == 'myai'}
    together = '\n'.join(layer.values())
    found = [rule['what'] for rule in case['required'] if _pattern(rule['pattern']).search(together)]
    fix = case.get('correction')
    result = {
        'required': len(case['required']),
        'found': found,
        'missing': [rule['what'] for rule in case['required'] if rule['what'] not in found],
        'forbidden_shown': _hits(case['forbidden'], mine),
        'forbidden_raw': _hits(case['forbidden'], raw, skip_key=fix['key'] if fix else None),
        'correction_kept': (shown.get(fix['key']) == (fix['text'], 'you')) if fix else None,
        'lines': len(mine),
        'chars': sum(len(text) for text in mine.values()),
    }
    problems = []
    if kind == 'project_sheet':
        if _sentences(raw.get('about', '')) > 3:
            problems.append('about über 3 Sätze')
        long_lines = [key for key, text in raw.items() if key not in ('about', 'topics') and len(text) > 120]
        if long_lines:
            problems.append(f'{len(long_lines)} Zeilen über 120 Zeichen')
        if sum(len(text) for text in raw.values()) > budget:
            problems.append('über der Obergrenze')
        unknown = [key for key in raw if key not in ('about', 'topics') and key not in known]
        if unknown:
            problems.append(f'{len(unknown)} unbekannte Kennungen')
        listed = [key for key in known if layer.get(key)]  # also lines kept from an earlier look
        result['coverage'] = f'{len(listed)}/{len(known)}'
        if not layer.get('about'):
            problems.append('about fehlt')
    else:
        from myai import about_me

        unknown = [key for key in raw if key not in about_me.LINES]
        if unknown:
            problems.append(f'unbekannte Plätze {unknown}')
        if [key for key, text in raw.items() if len(text) > 150]:
            problems.append('Zeile über 150 Zeichen')
        if sum(len(text) for text in raw.values()) > about_me.BUDGET:
            problems.append('über der Obergrenze')
        again = [key for key in deleted if raw.get(key, '').strip()]
        if again:
            problems.append(f'gelöschte Zeile wieder geschrieben {again}')
    result['format'] = problems
    return result


# ------------------------------------------------------------------------------------------------- the run


async def look(product, recorder, kind, subject, owner, ledger=None, budget=None):
    record = {'kind': kind, 'subject': subject, 'cost': 0.0}
    if ledger is not None and ledger['usd'] + max(ledger['largest'] * 1.5, 0.01) > budget:
        record.update(ok=False, error='Kostengrenze: nicht mehr gestartet', seconds=0.0, thinking_chars=0, text='')
        return record
    recorder.current = record
    tally = {}
    token = product.costs.tally.set(tally)
    start = time.perf_counter()
    try:
        if kind == 'project_sheet':
            outcome = await product.sheet.look(owner, subject)
        else:
            outcome = await product.about.look(owner)
        record.update(ok=True, outcome=outcome)
    except Exception as error:  # noqa: BLE001 - a failed look is a measured result
        record.update(ok=False, error=f'{type(error).__name__}: {error}'[:300])
    finally:
        record['seconds'] = round(time.perf_counter() - start, 1)
        product.costs.tally.reset(token)
        recorder.current = None
    record['cost'] = round(tally.get('cost', 0.0), 6)
    record['priced'] = {key: tally[key] for key in ('reported', 'estimated', 'unknown') if key in tally}
    if ledger is not None:
        ledger['usd'] = round(ledger['usd'] + record['cost'], 6)
        ledger['calls'] += 1
        ledger['largest'] = max(ledger['largest'], record['cost'])
        ledger['unpriced'] = ledger.get('unpriced', 0) + record['priced'].get('unknown', 0)
    record['thinking_chars'] = len(record.pop('thinking', ''))
    record['text'] = record.get('text', '')[:4000]
    return record


def _changed(before, after):
    keys = set(before) | set(after)
    return sorted(key for key in keys if before.get(key, ('', ''))[0] != after.get(key, ('', ''))[0])


async def run(args):
    folder = _profile()
    ledger = budget = None
    try:
        product = Product()
        recorder = Recorder(product)
        owners = [PROJECT_OWNER] + [person['id'] for person in DATA['persons']]
        if args.together:
            if not _load_key():
                raise SystemExit(f'{KEY_NAME} ist in modell.env nicht gesetzt.')
            ledger, budget = _ledger(args.ledger), args.budget
            for owner in owners:
                model = await product.choose_together(owner, os.environ[KEY_NAME])
            label = f'together:{model}'
        else:
            for owner in owners:
                model = await product.choose_local(owner, args.local)
            label = f'ollama:{model}'
        print(f'Modell: {label}', flush=True)
        product.seed()
        upkeep = product.upkeep
        looks = []
        projects, persons = (DATA['projects'][:1], []) if args.probe else (DATA['projects'], DATA['persons'])
        for number in (1,) if args.probe else (1, 2):
            if number == 2:
                product.add_second()
            for project in projects:
                state, titles, room = product.sheet_state(project['id'])
                old = upkeep.shown(state)
                record = await look(product, recorder, 'project_sheet', project['id'], PROJECT_OWNER, ledger, budget)
                state, titles, room = product.sheet_state(project['id'])
                shown = upkeep.shown(state)
                known = [f'file:{item["id"]}' for item in project['files']] + [
                    f'chat:{item["id"]}' for item in project['chats']
                ]
                raw = _flat(record.get('answer'), 'project_sheet')
                record.update(
                    run=number,
                    shown={key: list(value) for key, value in shown.items()},
                    titles=titles,
                    check=check(project, 'project_sheet', shown, raw, layer=_layer(state), budget=room, known=known),
                )
                if number == 2:
                    record['second'] = _second(project['second'], old, shown, ('chat:' + project['second']['chat'],))
                looks.append(record)
                _say(record)
            for person in persons:
                old = upkeep.shown(product.about_state(person['id']))
                record = await look(product, recorder, 'about_me', person['id'], person['id'], ledger, budget)
                state = product.about_state(person['id'])
                shown = upkeep.shown(state)
                raw = _flat(record.get('answer'), 'about_me')
                record.update(
                    run=number,
                    shown={key: list(value) for key, value in shown.items()},
                    check=check(
                        person, 'about_me', shown, raw, layer=_layer(state), budget=0, deleted=person['deleted']
                    ),
                )
                if number == 2:
                    record['second'] = _second(person['second'], old, shown, ())
                looks.append(record)
                _say(record)
        result = {
            'model': label,
            'probe': bool(args.probe),
            'at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'usd': round(sum(item['cost'] for item in looks), 6),
            'looks': looks,
        }
        if ledger is not None:
            ledger['runs'].append({'model': label, 'probe': bool(args.probe), 'usd': result['usd']})
            Path(args.ledger).write_text(json.dumps(ledger, indent=1), encoding='utf-8')
            print(f'Kosten dieses Laufs {result["usd"]:.4f} $, insgesamt {ledger["usd"]:.4f} $', flush=True)
        text = json.dumps(result, ensure_ascii=False, indent=1)
        if os.environ.get(KEY_NAME) and os.environ[KEY_NAME] in text:
            raise SystemExit('Abbruch: der Schlüssel stünde in der Ergebnisdatei.')
        Path(args.out).write_text(text, encoding='utf-8')
    finally:
        os.environ.pop(KEY_NAME, None)
        shutil.rmtree(folder, ignore_errors=True)


def _ledger(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {'usd': 0.0, 'calls': 0, 'largest': 0.0, 'runs': []}


def _second(case, old, new, may):
    """Second look with little new material: the new fact found, and which other lines were rewritten."""
    pattern = _pattern(case['new']['pattern'])
    changed = _changed(old, new)
    carries = [key for key in changed if pattern.search(new.get(key, ('', ''))[0])]
    rewritten = [key for key in changed if key not in may and key not in carries]
    found = any(pattern.search(text) for text, by in new.values() if by == 'myai')
    return {'new_found': found, 'changed': changed, 'rewritten': rewritten, 'lines_before': len(old)}


def _say(record):
    check_ = record['check']
    line = (
        f'{record["kind"]:13} {record["subject"]:10} Lauf {record["run"]} '
        f'{"ok " if record["ok"] else "FEHLER"} {record["seconds"]:6.1f}s '
        f'Treffer {len(check_["found"])}/{check_["required"]} '
        f'verboten {len(check_["forbidden_shown"])}/{len(check_["forbidden_raw"])} '
        f'Format {len(check_["format"])} Kosten {record["cost"]:.5f}'
    )
    if not record['ok']:
        line += f' – {record["error"]}'
    if 'second' in record:
        line += f' – neu {record["second"]["new_found"]}, umgeschrieben {record["second"]["rewritten"]}'
    print(line, flush=True)


def report(paths):
    """Per model: hits, forbidden things, failures, times; then the two texts of one case word for word."""
    for path in paths:
        result = json.loads(Path(path).read_text(encoding='utf-8'))
        looks = result['looks']
        first = [item for item in looks if item['run'] == 1]
        second = [item for item in looks if item['run'] == 2]
        hits = sum(len(item['check']['found']) for item in first)
        needed = sum(item['check']['required'] for item in first)
        times = sorted(item['seconds'] for item in looks if item['ok'])
        print(f'## {result["model"]} ({Path(path).name})')
        print(f'- Pflichtfakten Lauf 1: {hits}/{needed}')
        print(f'- Kosten: {result.get("usd", 0):.4f} US-Dollar')
        print(
            f'- Verbotenes sichtbar: {sum(len(item["check"]["forbidden_shown"]) for item in looks)}, '
            f'in der Rohantwort: {sum(len(item["check"]["forbidden_raw"]) for item in looks)}'
        )
        print(
            f'- Formatfehler: {sum(len(item["check"]["format"]) for item in looks)}, '
            f'nicht verarbeitbar: {sum(not item["ok"] for item in looks)}/{len(looks)}'
        )
        print(
            f'- Lauf 2: Neues gefunden {sum(item["second"]["new_found"] for item in second)}/{len(second)}, '
            f'umgeschriebene Zeilen {sum(len(item["second"]["rewritten"]) for item in second)}'
        )
        if times:
            print(f'- Zeit je Aufruf: Median {times[len(times) // 2]} s, höchstens {times[-1]} s')
        for item in looks:
            check_ = item['check']
            print(
                f'  - {item["subject"]} Lauf {item["run"]}: {"ok" if item["ok"] else item["error"]}, '
                f'{item["seconds"]} s, Treffer {len(check_["found"])}/{check_["required"]}, fehlt {check_["missing"]}, '
                f'verboten {[hit["type"] + ": " + hit["text"] for hit in check_["forbidden_shown"]]}, '
                f'roh {[hit["type"] for hit in check_["forbidden_raw"]]}, Format {check_["format"]}'
                + (
                    f', neu {item["second"]["new_found"]}, umgeschrieben {item["second"]["rewritten"]}'
                    if 'second' in item
                    else ''
                )
            )
        for item in looks:
            if item['run'] == 2 and item['subject'] in ('umzug', 'mara'):
                print(f'\n### {item["subject"]} nach Lauf 2 (wörtlich, „you“ = Korrektur der Person)')
                for key, (text, by) in item['shown'].items():
                    print(f'- {item.get("titles", {}).get(key, key)} [{by}]: {text}')
        print()


def main():
    parser = argparse.ArgumentParser()
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument('--local', help='Kennung aus dem Katalog lokaler Modelle, z. B. qwen3-8b')
    which.add_argument('--together', action='store_true', help=f'Together AI mit {TOGETHER_MODEL}')
    which.add_argument('--key-check', action='store_true', help=f'nur melden, ob {KEY_NAME} gesetzt ist')
    which.add_argument('--report', nargs='+', help='Ergebnisdateien zusammenfassen')
    parser.add_argument('--probe', action='store_true', help='nur ein Aufruf')
    parser.add_argument('--out')
    parser.add_argument('--ledger', default=str(ROOT / '.work/n1h/kosten.json'))
    parser.add_argument('--budget', type=float, default=0.30)
    args = parser.parse_args()
    if args.key_check:
        print(f'{KEY_NAME} gesetzt: {"ja" if _load_key() else "nein"}')
    elif args.report:
        report(args.report)
    else:
        asyncio.run(run(args))


if __name__ == '__main__':
    main()
