"""Literatur 3: the literature collection of a project, against a synthetic OpenAlex and a synthetic model only."""

import asyncio
from datetime import datetime, timedelta
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI, Request

from test_assistant_credentials import database, request  # noqa: F401
from assistant_patch import patch_assistant
from test_literature_review import _ask, _last, _paper, _session, _start, library, model  # noqa: F401
from test_literature_search import KEY, _answer, _web
import myai.assistant as assistant
import myai.literature_collection as collection
import myai.literature_openalex as openalex
import myai.search_settings as search
from myai import data_clear, project_overview
from myai.api import project_routes
from myai.base.database import (
    ChatMessage,
    Document,
    Note,
    Project,
    ProjectChatMail,
    ProjectEvent,
    ProjectFileVersion,
    ProjectLiterature,
    ProjectLiteratureRemoved,
    ProjectLiteratureSearch,
    ProjectSource,
    Session,
)

TABLES = (
    Project,
    ProjectSource,
    ProjectFileVersion,
    ProjectEvent,
    ProjectChatMail,
    Document,
    Note,
    ProjectLiterature,
    ProjectLiteratureSearch,
    ProjectLiteratureRemoved,
)


def _full(number, **extra):
    """A work as OpenAlex answers a request by id: with pages, licence and all names."""
    row = _paper(
        number,
        biblio={'volume': '12', 'issue': '3', 'first_page': '101', 'last_page': '118'},
        best_oa_location={'license': 'cc-by'},
        authorships=[{'author': {'display_name': f'Mara Autor{number}'}}]
        + [{'author': {'display_name': f'Person Nummer{index}'}} for index in range(4)],
    )
    row.update(extra)
    return row


class ById:
    """Answers requests by OpenAlex id; every other request goes to the library of the Literaturrecherche."""

    def __init__(self, library):  # noqa: F811
        self.library, self.asked, self.rows, self.fail = library, [], {}, None

    def __call__(self, sent):
        params = parse_qs(urlsplit(str(sent.url)).query)
        if (
            'search.title_and_abstract' in params
            or sent.url.path != '/works'
            or 'has_content' in params.get('filter', [''])[0]
            # Literatur 5: the requests for citations of the run (reference lists, works with the filters of the run).
            or params.get('select') == ['id,referenced_works']
            or 'type:' in params.get('filter', [''])[0]
        ):
            return self.library(sent)
        assert sent.url.host == 'api.openalex.org' and sent.headers['authorization'] == f'Bearer {KEY}'
        assert KEY not in str(sent.url)
        # Nothing but the ids and the fields wanted goes out.
        assert set(params) == {'filter', 'per_page', 'select'}
        assert params['filter'][0].startswith('ids.openalex:')
        ids = params['filter'][0].removeprefix('ids.openalex:').split('|')
        self.asked.append(ids)
        if self.fail:
            return _answer(self.fail, {'error': 'synthetic'})
        rows = [self.rows.get(identifier, _full(int(identifier[1:]))) for identifier in ids]
        return _answer(200, {'meta': {'count': len(rows)}, 'results': [row for row in rows if row]})


@pytest.fixture
def by_id(library, monkeypatch, database):  # noqa: F811
    for table in TABLES:
        table.__table__.create(database, checkfirst=True)
    fake = ById(library)
    monkeypatch.setattr(openalex, '_PinnedTransport', lambda address: httpx.MockTransport(fake))
    monkeypatch.setattr(project_routes, 'SessionLocal', assistant.SessionLocal)
    with assistant.SessionLocal.begin() as db:
        db.add_all(
            [
                Project(id='fasten', owner='alice', name='Fasten'),
                Project(id='zweites', owner='alice', name='Zweites'),
                Project(id='bobs', owner='bob', name='Fasten'),
            ]
        )
    return fake


@pytest.fixture
def app(by_id):
    app = FastAPI()

    class Auth:
        def get_privileges(self, user):
            return {'can_use_documents': True}

    app.state.auth_manager = Auth()

    @app.middleware('http')
    async def identity(http: Request, call_next):
        http.state.current_user = http.headers.get('x-user', 'alice')
        http.state.api_token = False
        return await call_next(http)

    app.include_router(project_routes.router)
    app.include_router(data_clear.router)
    return app


def _call(app, method, url, *, user='alice', **kwargs):
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            return await client.request(method, url, headers={'x-user': user}, **kwargs)

    return asyncio.run(run())


@pytest.fixture
def report(by_id, model):  # noqa: F811
    """A finished Literaturrecherche in a chat of the project „Fasten“: (chat id, id of its answer, its card)."""
    sid = _session(_start(_ask()))
    with assistant.SessionLocal.begin() as db:
        db.get(Session, sid).folder = 'Fasten'
    message = _last(sid)
    card = [event['chat_cards'] for event in message['metadata']['tool_events']][-1]
    assert card['kind'] == 'literature_review' and card['state'] == 'done' and len(card['works']) == 20
    by_id.library.requests.clear()
    return sid, message['id'], card


def _add(app, report, works='all', project='fasten', **kwargs):
    sid, mid, _ = report
    body = {'session_id': sid, 'message_id': mid, 'works': works}
    return _call(app, 'POST', f'/api/projects/{project}/literature', json=body, **kwargs)


def _rows(project='fasten'):
    with assistant.SessionLocal() as db:
        rows = db.query(ProjectLiterature).filter_by(project_id=project).order_by(ProjectLiterature.openalex_id).all()
        db.expunge_all()
        return rows


def _removed(project='fasten'):
    with assistant.SessionLocal() as db:
        return {
            row.openalex_id: row.removed_at for row in db.query(ProjectLiteratureRemoved).filter_by(project_id=project)
        }


# Taking works in -------------------------------------------------------------------------------------------


def test_the_top_works_of_a_report_go_into_the_project_with_everything_openalex_knows(app, by_id, report):
    sid, mid, card = report
    answer = _add(app, report)
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body['project'] == {'id': 'fasten', 'name': 'Fasten'}
    assert (body['added'], body['already'], body['without_abstract'], body['total']) == (20, 0, 0, 20)
    assert body['ids'] == sorted(work['id'] for work in card['works'])
    # One request for all twenty, by their ids alone.
    assert [sorted(ids) for ids in by_id.asked] == [sorted(work['id'] for work in card['works'])]
    rows = _rows()
    assert len(rows) == 20 and {row.owner for row in rows} == {'alice'}
    first = next(row for row in rows if row.openalex_id == card['works'][0]['id'])
    kept = card['works'][0]
    number = int(first.openalex_id[1:])
    assert first.title == kept['title'] and first.year == kept['year']
    assert json.loads(first.authors) == [f'Mara Autor{number}'] + [f'Person Nummer{index}' for index in range(4)]
    assert not first.more_authors
    assert (first.volume, first.issue, first.first_page, first.last_page) == ('12', '3', '101', '118')
    assert first.license == 'cc-by' and first.work_type == 'article' and not first.preprint and not first.retracted
    assert first.abstract == f'Fasting improved recall in group {number} .' and first.level == 'abstract'
    assert json.loads(first.dois) == [f'10.5555/synthetic.{number}']
    assert first.free_url == f'https://repository.example.org/{number}.pdf'
    # What the model said stays what it is; where the work came from is kept.
    assert (first.model_note, first.model_reason, first.model_study) == (kept['note'], kept['reason'], kept['study'])
    assert (first.source_kind, first.source_id, first.source_label) == ('review', card['id'], card['question'])
    assert first.thumb == 0 and first.user_note == '' and first.kept_after is None
    # The search strings of that Literaturrecherche are kept as data, with day, filter and hits.
    with assistant.SessionLocal() as db:
        searches = db.query(ProjectLiteratureSearch).order_by(ProjectLiteratureSearch.position).all()
        queries = [row['query'] for row in card['searches'] if not row.get('failed') and row['page'] == 1]
        assert [row.query for row in searches] == list(dict.fromkeys(queries))
        assert {row.review_id for row in searches} == {card['id']}
        assert {row.searched_on for row in searches} == {card['date']}
        assert {row.filter for row in searches} == {'type:article|review|preprint'}
        assert {(row.year_from, row.year_to) for row in searches} == {(2015, None)}
        assert searches[0].total == 40 and searches[0].question == card['question']


def test_a_work_is_never_stored_twice_and_single_works_can_be_chosen(app, by_id, report):
    _, _, card = report
    ids = [work['id'] for work in card['works']]
    assert _add(app, report, ids[:3]).json()['added'] == 3
    again = _add(app, report, ids[:5]).json()
    assert (again['added'], again['already'], again['total']) == (2, 3, 5)
    # Only the two new ones were asked for at OpenAlex.
    assert [sorted(asked) for asked in by_id.asked] == [sorted(ids[:3]), sorted(ids[3:5])]
    everything = _add(app, report).json()
    assert (everything['added'], everything['already'], everything['total']) == (15, 5, 20)
    assert len(_rows()) == 20
    with assistant.SessionLocal() as db:
        assert db.query(ProjectLiteratureSearch.review_id).distinct().count() == 1
    # The same work under another OpenAlex id but with a shared DOI counts as there already.
    other = _add(app, report, ids[:1], project='zweites')
    assert other.json()['added'] == 1
    with assistant.SessionLocal.begin() as db:
        row = db.query(ProjectLiterature).filter_by(project_id='zweites').one()
        row.openalex_id = 'W999999'
    assert _add(app, report, ids[:1], project='zweites').json() == {
        'project': {'id': 'zweites', 'name': 'Zweites'},
        'added': 0,
        'already': 1,
        'without_abstract': 0,
        'total': 1,
        'ids': ['W999999'],
    }


def test_only_works_of_that_answer_and_only_own_chats_and_projects(app, by_id, report):
    sid, mid, card = report
    for works in (['W424242'], [card['works'][0]['id'], 'W424242'], [], ['W1', 'W1'], ['42'], ['W1; drop']):
        answer = _add(app, report, works)
        assert answer.status_code == 400 and answer.json()['detail'] == collection.NOT_IN_CARD, works
    assert _add(app, report, 'some').status_code == 422
    assert _add(app, report, project='bobs').status_code == 404
    assert _add(app, report, user='bob').status_code == 404
    assert _add(app, report, user='bob', project='bobs').status_code == 404, 'another person names this chat'
    wrong = {'session_id': sid, 'message_id': 'no-such-message', 'works': 'all'}
    assert _call(app, 'POST', '/api/projects/fasten/literature', json=wrong).status_code == 404
    with assistant.SessionLocal() as db:
        question = db.query(ChatMessage).filter_by(session_id=sid, role='user').first().id
    asked = {'session_id': sid, 'message_id': question, 'works': 'all'}
    assert _call(app, 'POST', '/api/projects/fasten/literature', json=asked).status_code == 404
    assert not _rows() and not _rows('bobs') and not by_id.asked


def test_without_key_or_web_the_works_are_taken_as_the_card_has_them(app, by_id, report):
    _, _, card = report
    ids = [work['id'] for work in card['works']]
    _web('alice', False)
    first = _add(app, report, ids[:2]).json()
    assert (first['added'], first['without_abstract']) == (2, 2)
    _web('alice', True)
    asyncio.run(asyncio.to_thread(search.delete_literature_key, request('alice')))
    assert _add(app, report, ids[2:3]).json()['without_abstract'] == 1
    assert not by_id.asked and not by_id.library.requests, 'nothing went out'
    row = _rows()[0]
    kept = next(work for work in card['works'] if work['id'] == row.openalex_id)
    assert row.title == kept['title'] and row.abstract == '' and row.level == 'title'
    assert json.loads(row.authors) == [name for name in kept['names'] if name != 'et al.']
    assert row.model_note == kept['note'] and row.volume == '' and row.license == ''
    shown = _call(app, 'GET', '/api/projects/fasten/literature').json()['works']
    assert {work['has_abstract'] for work in shown} == {False}


def test_openalex_failing_or_leaving_a_work_out_still_takes_the_works_in(app, by_id, report):
    _, _, card = report
    ids = [work['id'] for work in card['works']]
    by_id.fail = 500
    assert _add(app, report, ids[:1]).json() == {
        'project': {'id': 'fasten', 'name': 'Fasten'},
        'added': 1,
        'already': 0,
        'without_abstract': 1,
        'total': 1,
        'ids': ids[:1],
    }
    by_id.fail = None
    by_id.rows[ids[1]] = None  # OpenAlex does not return this one
    answer = _add(app, report, ids[1:3]).json()
    assert (answer['added'], answer['without_abstract']) == (2, 1)


def test_what_openalex_sends_is_foreign_text_and_links_are_https_only(app, by_id, report):
    _, _, card = report
    one, two = (work['id'] for work in card['works'][:2])
    by_id.rows[one] = _full(
        int(one[1:]),
        display_name='<script>alert(1)</script><b>Fett</b>\u202e und [Link](https://evil.example)',
        open_access={'is_oa': True, 'oa_url': 'http://unsafe.example/x.pdf'},
        best_oa_location={'license': 'cc-by" onmouseover="x'},
        biblio={'volume': 'x' * 400, 'issue': {'no': 1}, 'first_page': 7, 'last_page': None},
        is_retracted=True,
        authorships=[{'author': {'display_name': f'<i>Name</i> {index}'}} for index in range(45)],
    )
    by_id.rows[two] = _full(int(two[1:]), open_access={'is_oa': True, 'oa_url': 'https://user:pw@host.example/x'})
    assert _add(app, report, [one, two]).status_code == 200
    rows = {row.openalex_id: row for row in _rows()}
    row = rows[one]
    # No markup and no control character is kept; what looks like Markdown is plain text (shown as text only).
    assert row.title == 'Fett und [Link](https://evil.example)'
    assert row.free_url == '' and row.license == '' and row.retracted is True
    assert row.volume == 'x' * 40 and row.issue == '' and row.first_page == '7' and row.last_page == ''
    names = json.loads(row.authors)
    assert len(names) == 30 and names[0] == 'Name 0' and row.more_authors is True
    assert rows[two].free_url == '', 'no address with a sign-in part'
    shown = {work['openalex_id']: work for work in _call(app, 'GET', '/api/projects/fasten/literature').json()['works']}
    assert shown[one]['retracted'] is True and shown[one]['free_url'] == ''
    assert shown[one]['doi'] == f'https://doi.org/10.5555/synthetic.{int(one[1:])}'
    assert 'abstract' not in shown[one] and shown[one]['has_abstract'] is True
    read = _call(app, 'GET', f"/api/projects/fasten/literature/{shown[one]['id']}").json()
    assert read == {'abstract': f'Fasting improved recall in group {int(one[1:])} .'}


def test_the_cards_of_fachliteratur_suchen_can_be_taken_in_by_their_id(app, by_id):
    cards = {
        'kind': 'literature',
        'query': 'fasting memory',
        'total': 2,
        'works': [
            {
                'id': 'W7',
                'title': 'Fasting and memory',
                'authors': 'Beispiel et al.',
                'year': 2021,
                'journal': 'Journal of Synthetic Studies',
                'cited_by': 4,
                'doi': 'https://doi.org/10.5555/Synthetic.7',
                'free_url': None,
                'url': 'https://doi.org/10.5555/synthetic.7',
                'preprint': True,
            },
            {'id': None, 'title': 'An older card without id', 'authors': 'Alt', 'year': 2001},
        ],
    }
    events = [{'tool': 'search_literature', 'exit_code': 0, 'chat_cards': cards}]
    with assistant.SessionLocal.begin() as db:
        db.add(Session(id='chat', owner='alice', name='Suche', model='', endpoint_url='', headers={}))
        db.add(
            ChatMessage(
                id='answer',
                session_id='chat',
                role='assistant',
                content='x',
                meta_data=json.dumps({'tool_events': events}),
            )
        )
    _web('alice', False)
    body = {'session_id': 'chat', 'message_id': 'answer', 'works': ['W7']}
    assert _call(app, 'POST', '/api/projects/fasten/literature', json=body).json()['added'] == 1
    (row,) = _rows()
    assert (row.source_kind, row.source_id, row.source_label) == ('search', '', 'fasting memory')
    assert json.loads(row.authors) == ['Beispiel'] and row.more_authors is True and row.preprint is True
    assert json.loads(row.dois) == ['10.5555/synthetic.7'] and row.work_type == 'preprint'
    assert row.model_note is None and row.model_study == '' and row.model_reason == ''
    everything = {'session_id': 'chat', 'message_id': 'answer', 'works': 'all'}
    assert _call(app, 'POST', '/api/projects/fasten/literature', json=everything).json()['already'] == 1
    known = _call(app, 'GET', '/api/projects/literature/chat', params={'session_id': 'chat'}).json()
    assert known == {'project': None, 'ids': []}, 'this chat is in no project'
    with assistant.SessionLocal.begin() as db:
        db.get(Session, 'chat').folder = 'Fasten'
    known = _call(app, 'GET', '/api/projects/literature/chat', params={'session_id': 'chat'}).json()
    assert known == {'project': {'id': 'fasten', 'name': 'Fasten'}, 'ids': ['W7']}
    assert _call(app, 'GET', '/api/projects/literature/chat', params={'session_id': 'chat'}, user='bob').json() == {
        'project': None,
        'ids': [],
    }


def test_a_full_collection_says_so_and_takes_nothing(app, by_id, report, monkeypatch):
    _, _, card = report
    monkeypatch.setattr(collection, 'MAX_WORKS', 4)
    ids = [work['id'] for work in card['works']]
    assert _add(app, report, ids[:3]).json()['total'] == 3
    full = _add(app, report, ids[2:6])
    assert full.status_code == 409 and len(_rows()) == 3
    assert full.json()['detail'] == (
        'In der Literatursammlung dieses Projekts ist nur noch Platz für 1 von höchstens 4 Arbeiten. '
        'Es wurde nichts aufgenommen. Entferne Arbeiten, die du nicht mehr brauchst, oder wähle weniger aus.'
    )
    # What is there already does not count again.
    assert _add(app, report, ids[:4]).json() == {
        'project': {'id': 'fasten', 'name': 'Fasten'},
        'added': 1,
        'already': 3,
        'without_abstract': 0,
        'total': 4,
        'ids': sorted(ids[:4]),
    }
    # Joined from two devices a collection can hold more than a person may take in: everything stays and
    # is shown, nothing more is taken in, and a work that is there already is simply there already.
    monkeypatch.setattr(collection, 'MAX_WORKS', 2)
    over = _add(app, report, ids[4:5])
    assert over.status_code == 409 and 'nur noch Platz für 0 von höchstens 2 Arbeiten' in over.json()['detail']
    assert (_add(app, report, ids[:2]).json()['added'], _add(app, report, ids[:2]).json()['already']) == (0, 2)
    listed = _call(app, 'GET', '/api/projects/fasten/literature').json()
    assert len(listed['works']) == 4 == len(_rows()) and listed['limit'] == 2


# Thumb, note, removing ---------------------------------------------------------------------------------------


def test_thumb_and_note_are_the_persons_own_and_each_change_is_later_than_the_last(app, by_id, report):
    _, _, card = report
    _add(app, report, [card['works'][0]['id']])
    work = _call(app, 'GET', '/api/projects/fasten/literature').json()['works'][0]
    url = f"/api/projects/fasten/literature/{work['id']}"
    # A clock that runs behind what this device has seen of the work: the change still counts as later.
    ahead = datetime(2099, 1, 1, 12, 0, 0)
    with assistant.SessionLocal.begin() as db:
        db.get(ProjectLiterature, work['id']).changed_at = ahead
    changed = _call(app, 'PATCH', url, json={'thumb': 1}).json()
    assert changed['thumb'] == 1 and changed['note'] == ''
    assert _rows()[0].changed_at == ahead + timedelta(seconds=1)
    noted = _call(app, 'PATCH', url, json={'note': '  Für Kapitel 2\r\nwichtig\x00\u202e  '}).json()
    assert noted == {**changed, 'note': 'Für Kapitel 2\nwichtig'}
    assert _rows()[0].changed_at == ahead + timedelta(seconds=2)
    assert _call(app, 'PATCH', url, json={'thumb': 0}).json()['thumb'] == 0
    for bad in ({}, {'thumb': 2}, {'thumb': 'up'}, {'note': 'x' * 2001}):
        assert _call(app, 'PATCH', url, json=bad).status_code == 422
    assert _call(app, 'PATCH', url, json={'thumb': 1}, user='bob').status_code == 404
    assert _call(app, 'PATCH', f"/api/projects/zweites/literature/{work['id']}", json={'thumb': 1}).status_code == 404
    assert _call(app, 'GET', url, user='bob').status_code == 404
    assert _call(app, 'GET', '/api/projects/fasten/literature', user='bob').status_code == 404


@pytest.mark.parametrize('seen', [datetime(8999, 12, 31, 23, 59, 59), datetime(9999, 12, 31, 23, 59, 59)])
def test_times_at_the_end_of_the_calendar_stop_nothing(app, by_id, report, seen):
    """Another device takes no time after the year 8999; one that is stored all the same breaks no step."""
    _add(app, report)
    works = _call(app, 'GET', '/api/projects/fasten/literature').json()['works']
    assert len(works) >= 3
    first, second = works[0], works[1]
    with assistant.SessionLocal.begin() as db:
        for row in db.query(ProjectLiterature).filter_by(project_id='fasten'):
            row.changed_at = row.kept_after = seen
        db.add(
            ProjectLiteratureRemoved(
                id='r1', owner='alice', project_id='fasten', openalex_id=first['openalex_id'], removed_at=seen
            )
        )
    url = '/api/projects/fasten/literature/'
    assert _call(app, 'PATCH', url + first['id'], json={'thumb': 1}).json()['thumb'] == 1
    assert _call(app, 'PATCH', url + first['id'], json={'note': 'bleibt'}).json()['note'] == 'bleibt'
    assert _call(app, 'DELETE', url + first['id']).status_code == 200
    assert _call(app, 'DELETE', url + second['id']).status_code == 200
    with assistant.SessionLocal.begin() as db:
        assert collection.clear_all(db, 'alice') == len(works) - 2
    latest = datetime(8999, 12, 31, 23, 59, 59)
    assert _rows() == [] and set(_removed().values()) == {latest}
    # What is stored now is again something every other device takes.
    with assistant.SessionLocal() as db:
        held = collection.state(db, 'fasten')
    assert collection.normalize_state(held) == held and len(held['removed']) == len(works)


def test_removing_keeps_only_the_id_and_taking_in_again_overrides_that_removal(app, by_id, report):
    _, _, card = report
    one, two = (work['id'] for work in card['works'][:2])
    _add(app, report, [one, two])
    shown = {work['openalex_id']: work for work in _call(app, 'GET', '/api/projects/fasten/literature').json()['works']}
    url = f"/api/projects/fasten/literature/{shown[one]['id']}"
    assert _call(app, 'DELETE', url, user='bob').status_code == 404
    answer = _call(app, 'DELETE', url).json()
    assert answer['removed'] is True and isinstance(answer['undo'], str)
    assert _call(app, 'DELETE', url).status_code == 404
    assert [row.openalex_id for row in _rows()] == [two]
    removed = _removed()
    assert list(removed) == [one]
    with assistant.SessionLocal() as db:
        # The search strings stay while one work of that Literaturrecherche is still there.
        assert db.query(ProjectLiteratureSearch).count() > 0
        stored = [list(map(str, row)) for row in db.execute(ProjectLiteratureRemoved.__table__.select())]
    assert shown[one]['title'] not in json.dumps(stored), 'only the id of a removed work is kept'
    # Taken in again on purpose: the work remembers which removal it overrides; the removal is gone.
    assert _add(app, report, [one]).json()['added'] == 1
    again = next(row for row in _rows() if row.openalex_id == one)
    assert again.kept_after == removed[one] and not _removed()
    # Removed once more: later than the removal it overrode, also with a clock that runs behind.
    with assistant.SessionLocal.begin() as db:
        db.get(ProjectLiterature, again.id).kept_after = datetime(2099, 1, 1)
    assert _call(app, 'DELETE', f'/api/projects/fasten/literature/{again.id}').status_code == 200
    assert _removed()[one] == datetime(2099, 1, 1, 0, 0, 1)
    # With its last work the search strings of a Literaturrecherche go too.
    last = next(row for row in _rows() if row.openalex_id == two)
    assert _call(app, 'DELETE', f'/api/projects/fasten/literature/{last.id}').status_code == 200
    with assistant.SessionLocal() as db:
        assert db.query(ProjectLiteratureSearch).count() == 0 and db.query(ProjectLiterature).count() == 0


def _restore(app, key, project='fasten', **kwargs):
    return _call(app, 'POST', f'/api/projects/{project}/literature/restore', json={'undo': key}, **kwargs)


def test_undo_after_removing_brings_the_work_back_with_thumb_note_and_search_strings(app, by_id, report, monkeypatch):
    _, _, card = report
    one = card['works'][0]['id']
    _add(app, report, [one])
    work = _call(app, 'GET', '/api/projects/fasten/literature').json()['works'][0]
    url = f"/api/projects/fasten/literature/{work['id']}"
    assert _call(app, 'PATCH', url, json={'thumb': 1}).status_code == 200
    assert _call(app, 'PATCH', url, json={'note': 'Für Kapitel 2'}).status_code == 200
    with assistant.SessionLocal() as db:
        before = collection.state(db, 'fasten')
    assert before['searches']
    key = _call(app, 'DELETE', url).json()['undo']
    with assistant.SessionLocal() as db:
        assert db.query(ProjectLiteratureSearch).count() == 0, 'the search strings went with the last work'
    removed = _removed()[one]
    # Only the person who removed it, only for this project, only with the key.
    assert _restore(app, key, user='bob').status_code == 404
    assert _restore(app, key, 'zweites').status_code == 409
    assert _restore(app, 'guessed').status_code == 409
    assert _restore(app, key).json() == {'restored': True}
    back = _call(app, 'GET', '/api/projects/fasten/literature').json()['works']
    assert [(item['id'], item['thumb'], item['note']) for item in back] == [(work['id'], 1, 'Für Kapitel 2')]
    with assistant.SessionLocal() as db:
        after = collection.state(db, 'fasten')
    # The same work, now marked as taken in again after its removal; the removal no longer counts.
    assert after['searches'] == before['searches'] and after['removed'] == []
    assert after['works'][0]['kept_after'] == removed.isoformat()
    assert {**after['works'][0], 'kept_after': None} == {**before['works'][0], 'kept_after': None}
    # Once is enough; the key is gone.
    detail = _restore(app, key)
    assert detail.status_code == 409 and detail.json()['detail'] == collection.UNDO_GONE
    # After the time for „Rückgängig“ the work stays removed.
    monkeypatch.setattr(collection, 'UNDO_SECONDS', -1)
    late = _call(app, 'DELETE', url).json()['undo']
    assert _restore(app, late).status_code == 409
    assert _rows() == []


def test_undo_leaves_a_work_alone_that_is_back_already(app, by_id, report):
    _, _, card = report
    one = card['works'][0]['id']
    _add(app, report, [one])
    work = _call(app, 'GET', '/api/projects/fasten/literature').json()['works'][0]
    key = _call(app, 'DELETE', f"/api/projects/fasten/literature/{work['id']}").json()['undo']
    assert _add(app, report, [one]).json()['added'] == 1
    assert _restore(app, key).json() == {'restored': True}
    assert [row.openalex_id for row in _rows()] == [one]


def test_undo_waits_for_room_in_a_full_collection(app, by_id, report, monkeypatch):
    _, _, card = report
    ids = [work['id'] for work in card['works']]
    _add(app, report, ids[:2])
    works = {work['openalex_id']: work for work in _call(app, 'GET', '/api/projects/fasten/literature').json()['works']}
    key = _call(app, 'DELETE', f"/api/projects/fasten/literature/{works[ids[0]]['id']}").json()['undo']
    monkeypatch.setattr(collection, 'MAX_WORKS', 1)
    full = _restore(app, key)
    assert full.status_code == 409 and 'nur noch Platz für 0' in full.json()['detail']
    # The key is still good: with room again the work comes back.
    assert _call(app, 'DELETE', f"/api/projects/fasten/literature/{works[ids[1]]['id']}").status_code == 200
    assert _restore(app, key).json() == {'restored': True}
    assert [row.openalex_id for row in _rows()] == [ids[0]]
    assert _restore(app, key).json()['detail'] == collection.UNDO_GONE


@pytest.mark.parametrize('cleared', ['area', 'project'])
def test_no_undo_after_clearing_the_area_or_deleting_the_project(app, by_id, report, cleared):
    _, _, card = report
    one = card['works'][0]['id']
    _add(app, report, [one])
    work = _call(app, 'GET', '/api/projects/fasten/literature').json()['works'][0]
    key = _call(app, 'DELETE', f"/api/projects/fasten/literature/{work['id']}").json()['undo']
    with assistant.SessionLocal.begin() as db:
        if cleared == 'area':
            collection.clear_all(db, 'alice')
        else:
            collection.forget_project(db, 'alice', 'fasten')
    gone = _restore(app, key)
    assert gone.status_code == 409 and gone.json()['detail'] == collection.UNDO_GONE
    assert _rows() == []


# Project overview, deleting a project, clearing the area -----------------------------------------------------


def test_the_overview_only_says_how_many_works_there_are(app, by_id, report, monkeypatch):
    sid, _, card = report
    _add(app, report)
    monkeypatch.setattr(project_overview, 'mail_state', lambda owner: (False, ''))
    monkeypatch.setattr(project_overview, 'areas_off', lambda owner, documents_permitted=True: (set(), ''))
    with assistant.SessionLocal() as db:
        project = db.get(Project, 'fasten')
        data = project_overview.collect(db, 'alice', project, sid)
        assert data['literature'] == 20
        assert data['text'].splitlines()[-1] == 'Literatur: 20 Arbeiten in der Sammlung'
        for work in card['works']:
            assert work['title'] not in data['text'] and work['authors'] not in data['text']
        # With documents set to „Gar nicht“ the line is not in the text; the tab still knows the number.
        monkeypatch.setattr(
            project_overview,
            'areas_off',
            lambda owner, documents_permitted=True: ({'notes', 'documents', 'literature'}, 'x'),
        )
        off = project_overview.collect(db, 'alice', project, sid)
        assert off['literature'] == 20 and 'Literatur' not in off['text']
        assert project_overview.collect(db, 'alice', db.get(Project, 'zweites'), sid)['text'] == ''
    assert _call(app, 'GET', '/api/projects/fasten/literature').json()['limit'] == collection.MAX_WORKS


def test_deleting_the_project_takes_its_collection_along(app, by_id, report):
    _, _, card = report
    ids = [work['id'] for work in card['works']]
    _add(app, report, ids[:3])
    _add(app, report, ids[:2], project='zweites')
    work = _call(app, 'GET', '/api/projects/fasten/literature').json()['works'][0]
    _call(app, 'DELETE', f"/api/projects/fasten/literature/{work['id']}")
    assert _call(app, 'DELETE', '/api/projects/by-name/Fasten').json()['deleted'] is True
    with assistant.SessionLocal() as db:
        for table in (ProjectLiterature, ProjectLiteratureRemoved, ProjectLiteratureSearch):
            assert db.query(table).filter_by(project_id='fasten').count() == 0, table.__tablename__
        assert db.query(ProjectLiterature).filter_by(project_id='zweites').count() == 2


def test_clearing_the_area_removes_every_collection_of_this_person_only(app, by_id, report, monkeypatch):
    _, _, card = report
    patch_assistant(monkeypatch, '_owner', lambda http: http.state.current_user)
    ids = [work['id'] for work in card['works']]
    _add(app, report, ids[:3])
    _add(app, report, ids[:2], project='zweites')
    with assistant.SessionLocal.begin() as db:
        db.add(ProjectLiterature(id='bobs-work', owner='bob', project_id='bobs', openalex_id='W1', title='Bobs'))
    url = '/api/myai/assistant/data/clear/literature'
    assert _call(app, 'POST', url, json={'confirm': 'leeren'}).status_code == 422
    assert _call(app, 'POST', url, json={'confirm': 'LEEREN'}).json() == {'removed': 5}
    with assistant.SessionLocal() as db:
        assert [row.id for row in db.query(ProjectLiterature)] == ['bobs-work']
        assert db.query(ProjectLiteratureSearch).count() == 0
        # Each work went as removed, so the next device sync takes it away on the other devices too.
        assert db.query(ProjectLiteratureRemoved).filter_by(project_id='fasten').count() == 3
        assert db.query(ProjectLiteratureRemoved).filter_by(project_id='zweites').count() == 2
    assert _call(app, 'POST', url, json={'confirm': 'LEEREN'}).json() == {'removed': 0}


# Export ----------------------------------------------------------------------------------------------------


def test_the_export_is_a_file_built_from_what_is_stored_without_any_request(app, by_id, report):
    _, _, card = report
    one = card['works'][0]['id']
    by_id.rows[one] = _full(int(one[1:]), display_name='=SUMME(1) {Titel} % mit\nZeilenumbruch', is_retracted=True)
    _add(app, report, [one, card['works'][1]['id']])
    work = next(
        item
        for item in _call(app, 'GET', '/api/projects/fasten/literature').json()['works']
        if item['openalex_id'] == one
    )
    _call(app, 'PATCH', f"/api/projects/fasten/literature/{work['id']}", json={'note': '@wichtig', 'thumb': -1})
    by_id.asked.clear()
    _web('alice', False)  # an export needs neither the web nor a key
    bib = _call(app, 'GET', '/api/projects/fasten/literature/export', params={'format': 'bibtex'})
    assert bib.status_code == 200 and bib.headers['content-type'] == 'application/x-bibtex; charset=utf-8'
    assert bib.headers['content-disposition'] == (
        "attachment; filename=\"Literatur.bib\"; filename*=UTF-8''Literatur%20Fasten.bib"
    )
    assert bib.headers['x-content-type-options'] == 'nosniff' and bib.headers['cache-control'] == 'no-store'
    assert bib.text.count('\n@') == 1 and bib.text.startswith('@article{')
    assert '  title = {RETRACTED: =SUMME(1) \\{Titel\\} \\% mit Zeilenumbruch},' in bib.text
    assert '  annote = {@wichtig}' in bib.text and '  volume = {12},' in bib.text and 'Fasting improved' not in bib.text
    ris = _call(app, 'GET', '/api/projects/fasten/literature/export', params={'format': 'ris'})
    assert ris.text.count('ER  - ') == 2 and 'N1  - Retracted\r\n' in ris.text and 'N1  - @wichtig\r\n' in ris.text
    table = _call(app, 'GET', '/api/projects/fasten/literature/export', params={'format': 'csv'})
    assert table.content.startswith(b'\xef\xbb\xbf"Titel";"Autoren";')
    assert '"\'=SUMME(1) {Titel} % mit Zeilenumbruch"' in table.text and '"\'@wichtig"' in table.text
    assert '"passt nicht"' in table.text and 'Fasting improved' not in table.text
    assert not by_id.asked and not by_id.library.requests
    assert _call(app, 'GET', '/api/projects/fasten/literature/export', params={'format': 'docx'}).status_code == 422
    assert _call(app, 'GET', '/api/projects/fasten/literature/export').status_code == 422
    assert (
        _call(app, 'GET', '/api/projects/fasten/literature/export', params={'format': 'csv'}, user='bob').status_code
        == 404
    )
