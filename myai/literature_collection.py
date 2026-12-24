"""Literatursammlung je Projekt (Literatur 3): the works a person keeps for a project.

An own table instead of the project sources; the collection is synced between devices.

Taking a work in: the browser only names a chat, one of its answers and OpenAlex ids. The works come from
the card stored with that answer (the report of a Literaturrecherche or the cards of „Fachliteratur
suchen“), never from the browser. With a key and web allowed, the works are asked for once more at OpenAlex
by their ids alone, for the abstract, all names, volume, pages and licence; without, they are taken as the
card has them and say that the abstract is missing.

Title, names, journal and abstract are foreign text: stored and shown as plain text, never as an
instruction, a link or markup. What the chat model said about a work (note, reason, kind of study) stays in
its own ``model_`` fields. Nothing here reaches a model: a project's overview only says how many works there are.

Between devices (protocol 32) a collection is never overwritten as a whole. Two collections are joined work
by work (``merge_states``): what is missing on one side arrives, a removal travels as the id of the work,
and a missing collection never deletes anything. No step compares the clocks of two devices for things done
one after the other: a change made here is stamped later than everything this device has seen of the work.
"""

import asyncio
import json
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import inspect

from myai import literature_openalex as openalex
from myai.base.database import (
    Project,
    ProjectLiterature,
    ProjectLiteratureRemoved,
    ProjectLiteratureSearch,
    utcnow_naive,
)
from myai.literature_report import STUDY, _line, _model_text, belastbarkeit, passung

MAX_WORKS = 1000  # per project, for what the person takes in
MAX_NOTE = 2000
MAX_SYNCED_WORKS = 2000  # two devices that each filled a collection still join
MAX_REMOVED = 5000
MAX_SEARCHES = 600
# „Rückgängig“ after „Entfernen“: what was removed stays on this device for so long (while MyAI runs).
UNDO_SECONDS = 600
MAX_UNDO = 50
UNDO_GONE = 'Das lässt sich nicht mehr rückgängig machen. Im Chat kannst du die Arbeit wieder aufnehmen.'
FULL = (
    'In der Literatursammlung dieses Projekts ist nur noch Platz für {left} von höchstens {limit} Arbeiten. '
    'Es wurde nichts aufgenommen. Entferne Arbeiten, die du nicht mehr brauchst, oder wähle weniger aus.'
)
# No time later than this is taken from another device or a backup. The limit is a fixed year and not
# „a little after now“: a device whose clock is wrong must still be able to sync, and the times only have
# to stay far enough from the end of the calendar that „one second later“ always exists.
_LATEST = datetime(8999, 12, 31, 23, 59, 59)
NOT_IN_CARD = 'Diese Arbeiten stehen nicht in dieser Antwort.'
_WORK = re.compile(r'W\d{1,15}')
_DOI = re.compile(r'10\.\d{4,9}/\S{1,200}')
_REVIEW_ID = re.compile(r'[0-9a-f]{32}')
_LICENCE = re.compile(r'[a-z0-9][a-z0-9.+-]{0,39}')
_DAY = re.compile(r'\d{4}-\d{2}-\d{2}')
_TYPES = ('article', 'review', 'preprint')
_TEXT_LIMITS = {
    'title': 300,
    'journal': 200,
    'volume': 40,
    'issue': 40,
    'first_page': 40,
    'last_page': 40,
    'model_reason': 240,
    'source_label': 400,
}
# One work as it travels between devices and into the lists; ``_OWN`` is what the person wrote.
_META = (
    'dois', 'title', 'authors', 'more_authors', 'year', 'journal', 'volume', 'issue', 'first_page', 'last_page',
    'work_type', 'cited_by', 'abstract', 'level', 'free_url', 'license', 'preprint', 'retracted',
)  # fmt: skip
_MODEL = ('model_note', 'model_reason', 'model_study', 'source_kind', 'source_id', 'source_label')
_OWN = ('thumb', 'user_note', 'changed_at')
_ABSTRACT = ('abstract', 'level')
_DESCRIPTION = tuple(name for name in _META if name not in _ABSTRACT)
WORK_FIELDS = ('openalex_id', *_META, *_MODEL, 'added_at', 'kept_after', *_OWN)
SEARCH_FIELDS = (
    'review_id', 'position', 'question', 'query', 'kind', 'filter', 'year_from', 'year_to', 'searched_on', 'total',
)  # fmt: skip


def has_tables(db):
    return ProjectLiterature.__tablename__ in inspect(db.connection()).get_table_names()


def _now():
    return utcnow_naive().replace(microsecond=0)


def _stamp(value):
    return value.replace(microsecond=0).isoformat() if value is not None else None


def _time(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}', value):
        raise ValueError('invalid literature time')
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError('invalid literature time') from exc
    if parsed > _LATEST:
        raise ValueError('invalid literature time')
    return parsed


def _after(*seen):
    """A time for a change made now: later than every time this device has seen of the thing changed.

    Never past ``_LATEST``: there the times stand still instead of running out of the calendar.
    """
    known = [value for value in seen if value is not None]
    later = (min(value.replace(microsecond=0), _LATEST) + timedelta(seconds=1) for value in known)
    return min(max([_now(), *later]), _LATEST)


def _list(stored):
    try:
        value = json.loads(stored or '[]')
    except ValueError:
        return []
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def free_link(value):
    """An https address without sign-in part, or ''."""
    if not isinstance(value, str) or not value.startswith('https://') or len(value) > 2048:
        return ''
    if any(not character.isprintable() or character.isspace() for character in value):
        return ''
    try:
        parts = urlsplit(value)
    except ValueError:
        return ''
    return value if parts.hostname and not parts.username and not parts.password else ''


def doi_link(dois):
    return f'https://doi.org/{dois[0]}' if dois else ''


# The portable form: what device sync and the lists read ----------------------------------------------------


def _work_values(row):
    values = {name: getattr(row, name) for name in WORK_FIELDS}
    values['dois'] = _list(row.dois)
    values['authors'] = _list(row.authors)
    for name in ('added_at', 'changed_at', 'kept_after'):
        values[name] = _stamp(values[name])
    return values


def state(db, project_id):
    """A project's collection in its portable form: works, removals and search strings, each sorted."""
    works = db.query(ProjectLiterature).filter_by(project_id=project_id).order_by(ProjectLiterature.openalex_id)
    removed = db.query(ProjectLiteratureRemoved).filter_by(project_id=project_id)
    searches = db.query(ProjectLiteratureSearch).filter_by(project_id=project_id)
    return {
        'works': [_work_values(row) for row in works],
        'removed': sorted([row.openalex_id, _stamp(row.removed_at)] for row in removed),
        'searches': sorted(
            ({name: getattr(row, name) for name in SEARCH_FIELDS} for row in searches),
            key=lambda item: (item['review_id'], item['position']),
        ),
    }


def is_empty(value):
    return not (value['works'] or value['removed'] or value['searches'])


def _text(value, limit, *, lines=False):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError('invalid literature text')
    if any(not (c.isprintable() or (lines and c == '\n')) for c in value):
        raise ValueError('invalid literature text')
    value.encode('utf-8')
    return value


def _whole(value, low, high, *, optional=False):
    if value is None and optional:
        return None
    if type(value) is not int or not low <= value <= high:
        raise ValueError('invalid literature number')
    return value


def _normal_work(work):
    if not isinstance(work, dict) or set(work) != set(WORK_FIELDS):
        raise ValueError('invalid literature work')
    if not isinstance(work['openalex_id'], str) or not _WORK.fullmatch(work['openalex_id']):
        raise ValueError('invalid literature work')
    dois, authors = work['dois'], work['authors']
    if not isinstance(dois, list) or len(dois) > 5 or len(set(dois)) != len(dois):
        raise ValueError('invalid literature DOIs')
    if any(not isinstance(doi, str) or not _DOI.fullmatch(doi) or doi != doi.lower() for doi in dois):
        raise ValueError('invalid literature DOIs')
    if not isinstance(authors, list) or len(authors) > openalex.COLLECTION_AUTHORS:
        raise ValueError('invalid literature names')
    for name in authors:
        if not _text(name, 120).strip():
            raise ValueError('invalid literature names')
    for name, limit in _TEXT_LIMITS.items():
        _text(work[name], limit)
    if not work['title'].strip():
        raise ValueError('invalid literature title')
    _text(work['abstract'], openalex.COLLECTION_ABSTRACT + 2)
    _text(work['user_note'], MAX_NOTE, lines=True)
    for name in ('more_authors', 'preprint', 'retracted'):
        if type(work[name]) is not bool:
            raise ValueError('invalid literature flag')
    _whole(work['year'], 1000, 3000, optional=True)
    _whole(work['cited_by'], 0, 10**9)
    _whole(work['model_note'], 0, 3, optional=True)
    if (
        work['work_type'] not in _TYPES
        or work['level'] not in ('title', 'abstract')
        or work['level'] != ('abstract' if work['abstract'] else 'title')
        or work['thumb'] not in (-1, 0, 1)
        or type(work['thumb']) is not int
        or work['source_kind'] not in ('review', 'search')
        or work['model_study'] not in ('', *STUDY)
        or (
            work['source_id'] != ''
            and not (isinstance(work['source_id'], str) and _REVIEW_ID.fullmatch(work['source_id']))
        )
        or (work['license'] != '' and not (isinstance(work['license'], str) and _LICENCE.fullmatch(work['license'])))
        or (work['free_url'] != '' and free_link(work['free_url']) != work['free_url'])
    ):
        raise ValueError('invalid literature work')
    for name in ('added_at', 'changed_at'):
        _time(work[name])
    if work['kept_after'] is not None:
        _time(work['kept_after'])
    return dict(work)


def _normal_search(search):
    if not isinstance(search, dict) or set(search) != set(SEARCH_FIELDS):
        raise ValueError('invalid literature search')
    if not isinstance(search['review_id'], str) or not _REVIEW_ID.fullmatch(search['review_id']):
        raise ValueError('invalid literature search')
    _whole(search['position'], 0, 99)
    _whole(search['total'], 0, 10**9)
    _whole(search['year_from'], 1000, 3000, optional=True)
    _whole(search['year_to'], 1000, 3000, optional=True)
    _text(search['question'], 400)
    if not _text(search['query'], 400).strip():
        raise ValueError('invalid literature search')
    _text(search['kind'], 20)
    _text(search['filter'], 120)
    if not isinstance(search['searched_on'], str) or not _DAY.fullmatch(search['searched_on']):
        raise ValueError('invalid literature search')
    return dict(search)


def normalize_state(value):
    """A collection as another device or a backup sent it, checked field by field; ValueError otherwise."""
    if not isinstance(value, dict) or set(value) != {'works', 'removed', 'searches'}:
        raise ValueError('invalid literature collection')
    works, removed, searches = value['works'], value['removed'], value['searches']
    if not all(isinstance(part, list) for part in (works, removed, searches)):
        raise ValueError('invalid literature collection')
    if len(works) > MAX_SYNCED_WORKS or len(removed) > MAX_REMOVED or len(searches) > MAX_SEARCHES:
        raise ValueError('literature collection too large')
    works = sorted((_normal_work(work) for work in works), key=lambda work: work['openalex_id'])
    if len({work['openalex_id'] for work in works}) != len(works):
        raise ValueError('invalid literature collection')
    gone = []
    for entry in removed:
        if (
            not isinstance(entry, list)
            or len(entry) != 2
            or not isinstance(entry[0], str)
            or not _WORK.fullmatch(entry[0])
        ):
            raise ValueError('invalid literature removal')
        _time(entry[1])
        gone.append([entry[0], entry[1]])
    if len({entry[0] for entry in gone}) != len(gone):
        raise ValueError('invalid literature removal')
    searches = sorted(
        (_normal_search(search) for search in searches), key=lambda item: (item['review_id'], item['position'])
    )
    if len({(item['review_id'], item['position']) for item in searches}) != len(searches):
        raise ValueError('invalid literature search')
    return {'works': works, 'removed': sorted(gone), 'searches': searches}


def check_stored(works, searches, removed):
    """The rows of the three tables as a backup holds them (columns as stored, times as text): every
    project's collection must be one this module would accept from another device; ValueError otherwise.

    A work that is also listed as removed is refused: removed means it is in the collection no more.
    """

    def moment(value):
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError('invalid literature time')
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError('invalid literature time') from exc
        if parsed.tzinfo is not None:
            raise ValueError('invalid literature time')
        return _stamp(parsed)

    def names(value):
        try:
            items = json.loads(value) if isinstance(value, str) else None
        except ValueError:
            items = None
        if not isinstance(items, list):
            raise ValueError('invalid literature list')
        return items

    projects = {}

    def of(row):
        if not isinstance(row.get('project_id'), str):
            raise ValueError('invalid literature project')
        return projects.setdefault(row['project_id'], {'works': [], 'removed': [], 'searches': []})

    for row in works:
        work = {name: row.get(name) for name in WORK_FIELDS}
        work.update(dois=names(row.get('dois')), authors=names(row.get('authors')))
        for name in ('added_at', 'changed_at'):
            work[name] = moment(row.get(name))
        work['kept_after'] = moment(row['kept_after']) if row.get('kept_after') is not None else None
        of(row)['works'].append(work)
    for row in searches:
        of(row)['searches'].append({name: row.get(name) for name in SEARCH_FIELDS})
    for row in removed:
        of(row)['removed'].append([row.get('openalex_id'), moment(row.get('removed_at'))])
    for collection in projects.values():
        checked = normalize_state(collection)
        if {work['openalex_id'] for work in checked['works']} & {entry[0] for entry in checked['removed']}:
            raise ValueError('removed work in literature collection')


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _join_work(a, b):
    """Two copies of the same work become one, the same in whatever order and grouping devices meet.

    A copy taken in again after a later removal replaces the other one whole: the other one is the work
    that removal took away, with its thumb and note. Two copies of the same taking-in are joined part by
    part, and every part has its own fixed winner: the description with more authors, an abstract before
    none (a copy without abstract is no other description), what the model said before nothing, the
    earlier day it was taken in, and of thumb and note the later change. Equal ranks are settled by the
    written form, so no part ever depends on which copy came first.
    """
    if a['kept_after'] != b['kept_after']:
        return dict(max(a, b, key=lambda work: work['kept_after'] or ''))

    def part(names, rank):
        return max(
            ({name: work[name] for name in names} for work in (a, b)), key=lambda item: (*rank(item), _canonical(item))
        )

    joined = {
        'openalex_id': a['openalex_id'],
        **part(_DESCRIPTION, lambda item: (len(item['authors']),)),
        **part(_ABSTRACT, lambda item: (bool(item['abstract']),)),
        **part(_MODEL, lambda item: (item['model_note'] is not None, item['source_kind'] == 'review')),
        'added_at': min(a['added_at'], b['added_at']),
        'kept_after': a['kept_after'],
        **part(_OWN, lambda item: (item['changed_at'],)),
    }
    return {name: joined[name] for name in WORK_FIELDS}


def merge_states(a, b):
    """Two collections of one project joined: the same result in whatever order and grouping devices meet.

    A removal takes the work away unless the work was taken in again knowing that removal. A work that is
    there again needs its removal no longer. Nothing is deleted because it is missing on one side.

    For one work this is always „the latest wins“ along one line: taken in, removed at r, taken in again
    after r, removed later, … and ``_join_work`` for two copies at the same place on that line. The search
    strings follow the works; for collections as this program writes them (a work from a
    Literaturrecherche comes with its search strings) the grouping does not matter for them either.
    """
    removed = {}
    for identifier, when in [*a['removed'], *b['removed']]:
        removed[identifier] = max(when, removed.get(identifier, when))
    works = {}
    for work in [*a['works'], *b['works']]:
        known = works.get(work['openalex_id'])
        works[work['openalex_id']] = _join_work(known, work) if known else dict(work)
    for identifier, when in list(removed.items()):
        work = works.get(identifier)
        if work is None:
            continue
        if (work['kept_after'] or '') >= when:
            del removed[identifier]
        else:
            del works[identifier]
    # The search strings of a Literaturrecherche stay as long as one of its works is in the collection.
    live = {work['source_id'] for work in works.values() if work['source_kind'] == 'review'}
    searches = {}
    for search in [*a['searches'], *b['searches']]:
        if search['review_id'] not in live:
            continue
        key = (search['review_id'], search['position'])
        known = searches.get(key)
        searches[key] = max(known, search, key=_canonical) if known else search
    # The newest stay when a list is over its size; both devices drop the same ones.
    newest_removed = sorted(removed.items(), key=lambda item: (item[1], item[0]), reverse=True)[:MAX_REMOVED]
    newest_searches = sorted(
        searches.values(), key=lambda item: (item['searched_on'], item['review_id'], -item['position']), reverse=True
    )[:MAX_SEARCHES]
    return {
        'works': [works[identifier] for identifier in sorted(works)],
        'removed': sorted([identifier, when] for identifier, when in newest_removed),
        'searches': sorted(newest_searches, key=lambda item: (item['review_id'], item['position'])),
    }


def _row_values(work):
    values = {name: work[name] for name in WORK_FIELDS}
    values['dois'] = json.dumps(work['dois'], ensure_ascii=False)
    values['authors'] = json.dumps(work['authors'], ensure_ascii=False)
    for name in ('added_at', 'changed_at'):
        values[name] = _time(work[name])
    values['kept_after'] = _time(work['kept_after']) if work['kept_after'] is not None else None
    return values


def apply_state(db, owner, project_id, wanted):
    """Make the project's stored collection equal to ``wanted`` (a normalized state); only what differs is written."""
    current = state(db, project_id)
    have = {work['openalex_id']: work for work in current['works']}
    want = {work['openalex_id']: work for work in wanted['works']}
    rows = db.query(ProjectLiterature).filter_by(project_id=project_id)
    for identifier in have.keys() - want.keys():
        rows.filter_by(openalex_id=identifier).delete(synchronize_session=False)
    for identifier, work in want.items():
        if identifier not in have:
            db.add(ProjectLiterature(id=uuid.uuid4().hex, owner=owner, project_id=project_id, **_row_values(work)))
        elif have[identifier] != work:
            rows.filter_by(openalex_id=identifier).update(_row_values(work), synchronize_session=False)
    if current['removed'] != wanted['removed']:
        db.query(ProjectLiteratureRemoved).filter_by(project_id=project_id).delete(synchronize_session=False)
        db.add_all(
            ProjectLiteratureRemoved(
                id=uuid.uuid4().hex, owner=owner, project_id=project_id, openalex_id=identifier, removed_at=_time(when)
            )
            for identifier, when in wanted['removed']
        )
    if current['searches'] != wanted['searches']:
        db.query(ProjectLiteratureSearch).filter_by(project_id=project_id).delete(synchronize_session=False)
        db.add_all(
            ProjectLiteratureSearch(id=uuid.uuid4().hex, owner=owner, project_id=project_id, **search)
            for search in wanted['searches']
        )
    db.flush()


def merge_into(db, owner, project_id, incoming):
    """Join what another device holds for this project into what is stored here. True when something changed.

    The caller owns the transaction. Read and written in one go, so a work the person takes in or removes
    at the same moment is neither lost nor undone.
    """
    if not has_tables(db):
        return False
    if db.query(Project.id).filter_by(id=project_id, owner=owner).first() is None:
        return False
    current = state(db, project_id)
    merged = merge_states(current, incoming)
    if merged == current:
        return False
    apply_state(db, owner, project_id, merged)
    return True


def forget_project(db, owner, project_id):
    """A project is being deleted: its collection goes with it, also what was removed from it."""
    _forget_undo(owner, project_id)
    if not has_tables(db):
        return
    for model in (ProjectLiterature, ProjectLiteratureRemoved, ProjectLiteratureSearch):
        db.query(model).filter_by(owner=owner, project_id=project_id).delete(synchronize_session=False)


def count(db, owner, project_id):
    if not has_tables(db):
        return 0
    return db.query(ProjectLiterature.id).filter_by(owner=owner, project_id=project_id).count()


# What the person sees ------------------------------------------------------------------------------------


def _shown(row):
    dois = _list(row.dois)
    study = STUDY.get(row.model_study)
    return {
        'id': row.id,
        'openalex_id': row.openalex_id,
        'title': row.title,
        'authors': _list(row.authors),
        'more_authors': bool(row.more_authors),
        'year': row.year,
        'journal': row.journal,
        'volume': row.volume,
        'issue': row.issue,
        'first_page': row.first_page,
        'last_page': row.last_page,
        'type': row.work_type,
        'cited_by': row.cited_by,
        'has_abstract': bool(row.abstract),  # the text itself only on request: a list of a thousand stays small
        'doi': doi_link(dois),
        'free_url': free_link(row.free_url),
        'license': row.license,
        'preprint': bool(row.preprint),
        'retracted': bool(row.retracted),
        # What the chat model said in a Literaturrecherche; the page marks it as MyAI's estimate.
        'model': {'note': row.model_note, 'reason': row.model_reason, 'study': study[0] if study else ''},
        # „Wie belastbar?“ and „Passt zu deiner Frage?“ are rules, computed here from the stored columns.
        'reliability': belastbarkeit(
            {
                'study': row.model_study,
                'preprint': row.preprint,
                'retracted': row.retracted,
                'abstract': row.abstract,
            }
        ),
        'fit': passung({'note': row.model_note}),
        'source': {'kind': row.source_kind, 'label': row.source_label},
        'added_at': _stamp(row.added_at),
        'thumb': row.thumb,
        'note': row.user_note,
    }


def abstract(db, owner, project_id, work_id):
    return _owned(db, owner, project_id, work_id).abstract


def listing(db, owner, project_id):
    """The collection for the tab „Projekt“: newest first."""
    if not has_tables(db):
        return []
    rows = (
        db.query(ProjectLiterature)
        .filter_by(owner=owner, project_id=project_id)
        .order_by(ProjectLiterature.added_at.desc(), ProjectLiterature.openalex_id)
    )
    return [_shown(row) for row in rows]


def known_ids(db, owner, project_id):
    if not has_tables(db):
        return []
    rows = db.query(ProjectLiterature.openalex_id).filter_by(owner=owner, project_id=project_id)
    return sorted(identifier for (identifier,) in rows)


def _owned(db, owner, project_id, work_id):
    row = db.query(ProjectLiterature).filter_by(id=work_id, owner=owner, project_id=project_id).one_or_none()
    if row is None:
        raise HTTPException(404, 'Diese Arbeit ist nicht mehr in der Sammlung.')
    return row


def change(db, owner, project_id, work_id, *, thumb=None, note=None):
    """The person's thumb or note for one work."""
    row = _owned(db, owner, project_id, work_id)
    if thumb is not None:
        row.thumb = thumb
    if note is not None:
        row.user_note = '\n'.join(_line(part, MAX_NOTE) for part in note.replace('\r', '').split('\n')).strip()[
            :MAX_NOTE
        ]
    row.changed_at = _after(row.changed_at)
    db.flush()
    return _shown(row)


def _remove(db, owner, project_id, row):
    known = db.query(ProjectLiteratureRemoved).filter_by(project_id=project_id, openalex_id=row.openalex_id).first()
    # Later than the removal this work was taken in again after, whatever this device's clock says.
    when = _after(row.kept_after, known.removed_at if known else None)
    if known:
        known.removed_at = when
    else:
        db.add(
            ProjectLiteratureRemoved(
                id=uuid.uuid4().hex, owner=owner, project_id=project_id, openalex_id=row.openalex_id, removed_at=when
            )
        )
    db.delete(row)


def _drop_unused_searches(db, project_id):
    """The search strings of a Literaturrecherche go with the last of its works (``merge_states`` does the same)."""
    live = db.query(ProjectLiterature.source_id).filter_by(project_id=project_id, source_kind='review').distinct()
    db.query(ProjectLiteratureSearch).filter(
        ProjectLiteratureSearch.project_id == project_id,
        ProjectLiteratureSearch.review_id.not_in([identifier for (identifier,) in live]),
    ).delete(synchronize_session=False)


def _trim_removed(db, project_id):
    extra = db.query(ProjectLiteratureRemoved).filter_by(project_id=project_id).count() - MAX_REMOVED
    if extra > 0:
        oldest = (
            db.query(ProjectLiteratureRemoved.id)
            .filter_by(project_id=project_id)
            .order_by(ProjectLiteratureRemoved.removed_at, ProjectLiteratureRemoved.openalex_id)
            .limit(extra)
        )
        db.query(ProjectLiteratureRemoved).filter(
            ProjectLiteratureRemoved.id.in_([identifier for (identifier,) in oldest])
        ).delete(synchronize_session=False)


# What „Rückgängig“ brings back, by its key: (owner, project, until, the work as stored, its search strings).
_undo = {}
_undo_lock = threading.Lock()


def _keep_for_undo(owner, project_id, work, searches):
    key = secrets.token_urlsafe(16)
    now = time.monotonic()
    with _undo_lock:
        for old in [old for old, entry in _undo.items() if entry[2] < now]:
            del _undo[old]
        while len(_undo) >= MAX_UNDO:
            del _undo[min(_undo, key=lambda old: _undo[old][2])]
        _undo[key] = (owner, project_id, now + UNDO_SECONDS, work, searches)
    return key


def remove(db, owner, project_id, work_id):
    """Take one work out of the collection, on every device: its id is kept as removed.

    Returns the key for „Rückgängig“ (``restore``): the work with the person's thumb and note and the search
    strings that went with it stay on this device for ``UNDO_SECONDS``.
    """
    row = _owned(db, owner, project_id, work_id)
    work = {'id': row.id, **_work_values(row)}
    searches = []
    if row.source_kind == 'review' and row.source_id:
        searches = [
            {name: getattr(search, name) for name in SEARCH_FIELDS}
            for search in db.query(ProjectLiteratureSearch).filter_by(project_id=project_id, review_id=row.source_id)
        ]
    _remove(db, owner, project_id, row)
    db.flush()
    _drop_unused_searches(db, project_id)
    _trim_removed(db, project_id)
    return _keep_for_undo(owner, project_id, work, searches)


def restore(db, owner, project_id, key):
    """„Rückgängig“: the removed work comes back as it was, with thumb, note and its search strings.

    It counts as taken in again after its removal (``kept_after``), so the removal does not take it away
    again at the next sync, on no device. A work that is back already (taken in from the chat, or from
    another device) stays as it is. HTTPException(409) when the key is unknown or too old.
    """
    with _undo_lock:
        entry = _undo.get(key) if isinstance(key, str) else None
    if entry is None or entry[:2] != (owner, project_id) or entry[2] < time.monotonic():
        raise HTTPException(409, UNDO_GONE)
    work, searches = entry[3], entry[4]
    ids, dois = _taken(db, project_id)
    if work['openalex_id'] in ids or dois.intersection(work['dois']):
        _used(key)
        return
    if len(ids) >= MAX_WORKS:
        raise HTTPException(409, FULL.format(left=0, limit=MAX_WORKS))
    gone = db.query(ProjectLiteratureRemoved).filter_by(project_id=project_id, openalex_id=work['openalex_id']).first()
    values = _row_values({name: work[name] for name in WORK_FIELDS})
    if gone:
        # As when the person takes the work in again: the removal known here no longer counts, on any device.
        values['kept_after'] = gone.removed_at
        db.delete(gone)
    taken = db.query(ProjectLiterature.id).filter_by(id=work['id']).first() is not None
    db.add(
        ProjectLiterature(id=uuid.uuid4().hex if taken else work['id'], owner=owner, project_id=project_id, **values)
    )
    known = {
        position
        for (position,) in db.query(ProjectLiteratureSearch.position).filter_by(
            project_id=project_id, review_id=work['source_id']
        )
    }
    missing = [search for search in searches if search['position'] not in known]
    if db.query(ProjectLiteratureSearch.id).filter_by(project_id=project_id).count() + len(missing) <= MAX_SEARCHES:
        db.add_all(
            ProjectLiteratureSearch(id=uuid.uuid4().hex, owner=owner, project_id=project_id, **search)
            for search in missing
        )
    db.flush()
    # Only now: a full collection keeps the key, „Rückgängig“ works once there is room again.
    _used(key)


def _used(key):
    with _undo_lock:
        _undo.pop(key, None)


def _forget_undo(owner, project_id=None):
    """„Bereich leeren“ or a deleted project: nothing of it comes back by „Rückgängig“."""
    with _undo_lock:
        for old in [old for old, entry in _undo.items() if entry[0] == owner and project_id in (None, entry[1])]:
            del _undo[old]


def clear_all(db, owner):
    """„Bereich leeren“: every work of every collection of this person goes, as removed, so it syncs."""
    _forget_undo(owner)
    if not has_tables(db):
        return 0
    rows = db.query(ProjectLiterature).filter_by(owner=owner).all()
    for row in rows:
        _remove(db, owner, row.project_id, row)
    db.flush()
    db.query(ProjectLiteratureSearch).filter_by(owner=owner).delete(synchronize_session=False)
    for (project_id,) in db.query(ProjectLiteratureRemoved.project_id).filter_by(owner=owner).distinct():
        _trim_removed(db, project_id)
    return len(rows)


# Taking works in ------------------------------------------------------------------------------------------


def _clean(value, limit):
    return openalex._plain(value, limit) if isinstance(value, str) else ''


def _card_dois(work):
    values = work.get('dois') if isinstance(work.get('dois'), list) else []
    found = []
    for value in [work.get('doi'), *values]:
        name = openalex._doi_name(value)
        if name and name not in found:
            found.append(name)
    return found[:5]


def _card_authors(work):
    """(names, cut) from a stored card: the report keeps up to three names, the search card one last name."""
    names = work.get('names')
    if isinstance(names, list):
        clean = [_clean(name, 120) for name in names if isinstance(name, str)]
        return [name for name in clean if name and name != 'et al.'][:3], 'et al.' in clean
    short = _clean(work.get('authors'), 120)
    if short.endswith(' et al.'):
        return [short.removesuffix(' et al.')], True
    return ([short] if short else []), False


def _from_card(work, source):
    """A work of a stored card as a collection row, or None when the card does not name it properly."""
    if not isinstance(work, dict) or not isinstance(work.get('id'), str) or not _WORK.fullmatch(work['id']):
        return None
    title = _clean(work.get('title'), 300)
    if not title:
        return None
    authors, cut = _card_authors(work)
    year, cited, note = work.get('year'), work.get('cited_by'), work.get('note')
    reviewed = source['source_kind'] == 'review'
    return {
        'openalex_id': work['id'],
        'dois': _card_dois(work),
        'title': title,
        'authors': authors,
        'more_authors': cut,
        'year': year if type(year) is int and 1000 <= year <= 3000 else None,
        'journal': _clean(work.get('journal'), 200),
        'volume': '',
        'issue': '',
        'first_page': '',
        'last_page': '',
        'work_type': work['type']
        if work.get('type') in _TYPES
        else ('preprint' if work.get('preprint') is True else 'article'),
        'cited_by': cited if type(cited) is int and 0 <= cited <= 10**9 else 0,
        'abstract': '',
        'level': 'title',
        'free_url': free_link(work.get('free_url')),
        'license': '',
        'preprint': work.get('preprint') is True,
        'retracted': False,
        'model_note': note if reviewed and type(note) is int and 0 <= note <= 3 else None,
        'model_reason': _model_text(work.get('reason'), 240) if reviewed else '',
        'model_study': work['study'] if reviewed and work.get('study') in STUDY else '',
        **source,
    }


def card_works(owner, session_id, message_id):
    """({OpenAlex id: work}, search strings) from the cards stored with one of the person's own answers.

    404 when the chat or the answer is not this person's.
    """
    from myai.assistant import _history
    from myai.literature_review import REVIEW

    messages = _history(owner, session_id, include_metadata=True)
    message = next((item for item in messages if item.get('id') == message_id and item['role'] == 'assistant'), None)
    if message is None:
        raise HTTPException(404, 'Diese Antwort gibt es nicht mehr.')
    metadata = message.get('metadata') if isinstance(message.get('metadata'), dict) else {}
    events = metadata.get('tool_events') if isinstance(metadata.get('tool_events'), list) else []
    cards = [event.get('chat_cards') for event in events if isinstance(event, dict)]
    cards = [card for card in cards if isinstance(card, dict)]
    works, searches = {}, []
    review = next(
        (card for card in reversed(cards) if card.get('kind') == REVIEW and card.get('state') == 'done'), None
    )
    if review is not None and isinstance(review.get('id'), str) and _REVIEW_ID.fullmatch(review['id']):
        question = _line(review.get('question'), 400)
        source = {'source_kind': 'review', 'source_id': review['id'], 'source_label': question}
        for work in review.get('works') if isinstance(review.get('works'), list) else []:
            row = _from_card(work, source)
            if row:
                works.setdefault(row['openalex_id'], row)
        searches = _card_searches(review, question)
    for card in cards:
        if card.get('kind') != 'literature':
            continue
        source = {'source_kind': 'search', 'source_id': '', 'source_label': _line(card.get('query'), 400)}
        for work in card.get('works') if isinstance(card.get('works'), list) else []:
            row = _from_card(work, source)
            if row:
                works.setdefault(row['openalex_id'], row)
    return works, searches


def _card_searches(review, question):
    """The search strings of a finished Literaturrecherche as data: string, filter, period, day, hits."""
    day = review.get('date') if isinstance(review.get('date'), str) and _DAY.fullmatch(review['date']) else ''
    if not day:
        return []

    def year(value):
        return value if type(value) is int and 1000 <= value <= 3000 else None

    found = []
    for row in (review.get('searches') if isinstance(review.get('searches'), list) else [])[:100]:
        query = _line(row.get('query'), 400) if isinstance(row, dict) else ''
        # The second page of a search is the same string again; a search that failed found nothing.
        if not query or row.get('failed') or row.get('page') not in (None, 1):
            continue
        if any(item['query'] == query for item in found):
            continue
        total = row.get('total')
        found.append(
            {
                'review_id': review['id'],
                'position': len(found),
                'question': question,
                'query': query,
                'kind': _line(row.get('kind'), 20),
                'filter': _line(review.get('filter'), 120),
                'year_from': year(review.get('year_from')),
                'year_to': year(review.get('year_to')),
                'searched_on': day,
                'total': total if type(total) is int and 0 <= total <= 10**9 else 0,
            }
        )
    return found


def _fetch(owner, ids):
    """{id: work as OpenAlex has it now} for these ids; what cannot be fetched is simply missing."""
    from myai.assistant_context import WEB_DISABLED, web_enabled_for
    from myai.search_settings import read_openalex_key

    key = read_openalex_key(owner)
    if not key or not web_enabled_for(owner):
        return {}

    def authorize():
        if not web_enabled_for(owner):
            raise PermissionError(WEB_DISABLED)
        if read_openalex_key(owner) != key:
            raise PermissionError('Der OpenAlex-Schlüssel wurde gerade geändert.')

    found = {}
    for start in range(0, len(ids), openalex.COLLECTION_PAGE):
        part = ids[start : start + openalex.COLLECTION_PAGE]
        try:
            found.update(openalex.collection_works(key, openalex.collection_url(part), authorize))
        except (PermissionError, openalex.OpenAlexError):
            break  # the works are taken in as the card has them
    return {identifier: work for identifier, work in found.items() if identifier in ids}


def _completed(row, fetched):
    """The card's work with what OpenAlex says now; the model's fields and the source stay as they are."""
    if not fetched:
        return row
    own = openalex._doi_name(fetched.get('doi'))
    dois = [doi for doi in ([own] if own else []) + list(fetched['dois']) + row['dois'] if doi]
    return {
        **row,
        'dois': list(dict.fromkeys(dois))[:5],
        'title': fetched['title'],
        'authors': fetched['authors'],
        'more_authors': fetched['more_authors'],
        'year': fetched['year'],
        'journal': fetched['journal'],
        'volume': fetched['volume'],
        'issue': fetched['issue'],
        'first_page': fetched['first_page'],
        'last_page': fetched['last_page'],
        'work_type': fetched['type'],
        'cited_by': min(fetched['cited_by'], 10**9),
        'abstract': fetched['abstract'],
        'level': 'abstract' if fetched['abstract'] else 'title',
        'free_url': free_link(fetched['free_url']),
        'license': fetched['license'],
        'preprint': fetched['preprint'],
        'retracted': fetched['retracted'],
    }


def _taken(db, project_id):
    """What is in the collection already: OpenAlex ids and every DOI."""
    ids, dois = set(), set()
    for identifier, stored in db.query(ProjectLiterature.openalex_id, ProjectLiterature.dois).filter_by(
        project_id=project_id
    ):
        ids.add(identifier)
        dois.update(_list(stored))
    return ids, dois


def _new(rows, ids, dois):
    fresh = []
    ids, dois = set(ids), set(dois)
    for row in rows:
        if row['openalex_id'] in ids or dois.intersection(row['dois']):
            continue
        ids.add(row['openalex_id'])
        dois.update(row['dois'])
        fresh.append(row)
    return fresh


async def add(sessions, owner, project_id, session_id, message_id, wanted):
    """Take works of a stored answer into the project's collection.

    ``wanted``: 'all' or a list of OpenAlex ids; every id must be a work of that answer's cards (400
    otherwise). A work that is in the collection already (same OpenAlex id or a shared DOI) is counted, not
    stored twice. Over the limit nothing is taken in and the message says how much room there is.
    """
    from myai.project_sources import get_project

    def prepare():
        with sessions() as db:
            project = get_project(db, owner, project_id)
            if not has_tables(db):
                raise HTTPException(503, 'Die Literatursammlung ist auf diesem Gerät noch nicht eingerichtet.')
            name = project.name
            ids, dois = _taken(db, project_id)
            total = len(ids)
        works, searches = card_works(owner, session_id, message_id)
        if wanted == 'all':
            chosen = list(works.values())
        else:
            if not wanted or len(set(wanted)) != len(wanted) or any(identifier not in works for identifier in wanted):
                raise HTTPException(400, NOT_IN_CARD)
            chosen = [works[identifier] for identifier in wanted]
        if not chosen:
            raise HTTPException(400, NOT_IN_CARD)
        fresh = _new(chosen, ids, dois)
        if fresh and total + len(fresh) > MAX_WORKS:
            raise HTTPException(409, FULL.format(left=max(0, MAX_WORKS - total), limit=MAX_WORKS))
        return name, chosen, fresh, searches

    name, chosen, fresh, searches = await asyncio.to_thread(prepare)
    # Only the ids go out, and only for works that are new here. No database lock is held meanwhile.
    fetched = await asyncio.to_thread(_fetch, owner, [row['openalex_id'] for row in fresh]) if fresh else {}

    def store():
        with sessions.begin() as db:
            get_project(db, owner, project_id)
            ids, dois = _taken(db, project_id)
            rows = _new([_completed(row, fetched.get(row['openalex_id'])) for row in fresh], ids, dois)
            if rows and len(ids) + len(rows) > MAX_WORKS:
                raise HTTPException(409, FULL.format(left=max(0, MAX_WORKS - len(ids)), limit=MAX_WORKS))
            for row in rows:
                gone = (
                    db.query(ProjectLiteratureRemoved)
                    .filter_by(project_id=project_id, openalex_id=row['openalex_id'])
                    .first()
                )
                now = _now()
                db.add(
                    ProjectLiterature(
                        id=uuid.uuid4().hex,
                        owner=owner,
                        project_id=project_id,
                        **{
                            **row,
                            'dois': json.dumps(row['dois']),
                            'authors': json.dumps(row['authors'], ensure_ascii=False),
                        },
                        added_at=now,
                        changed_at=now,
                        # Taken in again on purpose: the removal known here no longer counts, on any device.
                        kept_after=gone.removed_at if gone else None,
                    )
                )
                if gone:
                    db.delete(gone)
            if rows and searches:
                review_id = searches[0]['review_id']
                known = db.query(ProjectLiteratureSearch.id).filter_by(project_id=project_id, review_id=review_id)
                if known.first() is None and any(row['source_id'] == review_id for row in rows):
                    db.add_all(
                        ProjectLiteratureSearch(id=uuid.uuid4().hex, owner=owner, project_id=project_id, **search)
                        for search in searches
                    )
                    extra = db.query(ProjectLiteratureSearch).filter_by(project_id=project_id).count() - MAX_SEARCHES
                    if extra > 0:
                        db.flush()
                        oldest = (
                            db.query(ProjectLiteratureSearch.id)
                            .filter(
                                ProjectLiteratureSearch.project_id == project_id,
                                ProjectLiteratureSearch.review_id != review_id,
                            )
                            .order_by(ProjectLiteratureSearch.searched_on, ProjectLiteratureSearch.review_id)
                            .limit(extra)
                        )
                        db.query(ProjectLiteratureSearch).filter(
                            ProjectLiteratureSearch.id.in_([identifier for (identifier,) in oldest])
                        ).delete(synchronize_session=False)
            db.flush()
            return {
                'project': {'id': project_id, 'name': name},
                'added': len(rows),
                'already': len(chosen) - len(rows),
                'without_abstract': sum(not row['abstract'] for row in rows),
                'total': len(ids) + len(rows),
                'ids': known_ids(db, owner, project_id),
            }

    return await asyncio.to_thread(store)
