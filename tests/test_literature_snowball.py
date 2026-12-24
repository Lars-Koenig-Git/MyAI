"""Literatur 5: following the citations of the best works, against a synthetic OpenAlex and model only.

The citation nets are invented: cycles between the best works, works the search found already (same id or the same
DOI), a preprint with its published version, a retracted work, invalid ids, a reference list of thousands and more
citing works than are fetched.
"""

import json
import re

import pytest

from test_assistant_credentials import database, request, save  # noqa: F401
from test_literature_review import (  # noqa: F401
    KEY,
    _ask,
    _card,
    _paper,
    _start,
    _text,
    library,
    model,
)
from myai.app import device_chat_cards as cards
import myai.literature_openalex as openalex
import myai.literature_review as review
import myai.literature_snowball as snowball


def _search(library):
    """Forty works from the search: W1–W10 answer the question (W1–W5 cited most), W11–W40 are useful."""
    rows = [
        _paper(n, publication_year=2020, cited_by_count=1000 - 10 * n if n <= 5 else 5)
        if n <= 10
        else _paper(n, f'Useful trial {n} of fasting and memory', publication_year=2020, cited_by_count=5)
        for n in range(1, 41)
    ]
    library.default = (40, [rows])


def _net(library):
    """The citation net around W1–W5."""
    huge = [f'https://openalex.org/W{n}' for n in range(1000, 6000)]
    library.references = {
        'W1': [
            'https://openalex.org/W2',  # another start work: a cycle
            'https://openalex.org/W7',  # found by the search already
            *(f'https://openalex.org/W{n}' for n in range(101, 141)),  # forty new, thirty are taken
            'https://openalex.org/A5',  # no work
            'W103',  # not an OpenAlex address
            'https://evil.example/W104',
            'https://openalex.org/W1',  # itself
        ],
        'W2': [
            'https://openalex.org/W1',
            'https://openalex.org/W101',
            *(f'https://openalex.org/W{n}' for n in range(150, 156)),
        ],
        'W3': huge,
        'W4': [f'https://openalex.org/W{n}' for n in range(2000, 2060)],
        'W5': [f'https://openalex.org/W{n}' for n in range(3000, 3030)],
    }
    library.known = {f'W{n}': _paper(n, f'Relevant cited work {n} on fasting and memory') for n in range(101, 141)}
    library.known.update(
        {
            'W150': _paper(150, 'Marginal cited work'),
            'W151': _paper(151, 'Relevant retracted work', is_retracted=True),
            # The same DOI as W8 of the search: no new work.
            'W152': _paper(
                152,
                'Relevant copy of a found work',
                locations=[{'landing_page_url': 'https://doi.org/10.5555/synthetic.8'}],
            ),
            'W153': _paper(153, 'Relevant pair on fasting', type='preprint', publication_year=2021, locations=[]),
            'W154': _paper(
                154,
                'Relevant pair on fasting',
                publication_year=2021,
                authorships=[{'author': {'display_name': 'Mara Autor153'}}],
            ),
            'W155': _paper(155, 'Unrelated cited work'),
        }
    )
    library.known['W153']['authorships'] = [{'author': {'display_name': 'Mara Autor153'}}]
    library.citing = {
        'W1': [_paper(n, f'Relevant citing work {n} on fasting') for n in range(200, 260)],
        'W4': [_paper(1), _paper(7)],  # a cycle back to the start and a work of the search
    }


def test_the_citations_of_the_five_best_works_bring_new_works_and_at_most_five_enter_the_twenty(library, model):
    _search(library)
    _net(library)
    ran = _start(_ask())
    kinds = [kind for kind, _ in library.citations]
    # One request for the reference lists, the new ids in packs of 100, then the citing works of each start work.
    assert kinds == ['references', 'ids', 'ids', 'citing', 'citing', 'citing', 'citing', 'citing']
    starts = library.citations[0][1]['filter'][0].removeprefix('ids.openalex:').split('|')
    assert starts == ['W1', 'W2', 'W3', 'W4', 'W5']
    asked = [
        name
        for kind, params in library.citations
        if kind == 'ids'
        for name in params['filter'][0].split(',')[0].removeprefix('ids.openalex:').split('|')
    ]
    # At most thirty per work, none the search found, none twice, none of the start works, only real ids.
    assert asked == [
        *(f'W{n}' for n in range(101, 131)),
        *(f'W{n}' for n in range(150, 156)),
        *(f'W{n}' for n in range(1000, 1030)),
        *(f'W{n}' for n in range(2000, 2030)),
        *(f'W{n}' for n in range(3000, 3030)),
    ]
    assert [
        len(params['filter'][0].split(',')[0].split('|')) for kind, params in library.citations if kind == 'ids'
    ] == [
        100,
        26,
    ]
    # The kinds of works and the period of the run go with every request.
    for kind, params in library.citations[1:]:
        assert 'type:article|review|preprint' in params['filter'][0]
        assert 'from_publication_date:2015-01-01' in params['filter'][0]
    assert [params['filter'][0].split(',')[0] for kind, params in library.citations if kind == 'citing'] == [
        f'cites:W{n}' for n in range(1, 6)
    ]
    assert all(KEY not in str(request.url) for request in library.requests if request.url.host == 'api.openalex.org')

    progress = [event['text'] for event in ran if event.get('type') == 'model_progress']
    assert 'Verfolge Zitate von 5 Arbeiten …' in progress
    assert 'Prüfe 20 über Zitate gefundene Abstracts …' in progress
    # Twenty new works were rated, the closest to the question first; none twice, none the search had.
    rated = [messages for kind, messages in model.calls if kind == 'rate'][-2:]
    titles = re.findall(r'^\[\d+\] (.*)$', rated[0][1]['content'] + rated[1][1]['content'], re.M)
    assert len(titles) == 20 and len(set(titles)) == 20 and not any('copy of a found' in title for title in titles)

    card = _card(ran, review.REVIEW)
    marked = [work for work in card['works'] if work.get('snowball')]
    assert len(card['works']) == 20 and len(marked) == review.SNOWBALL_TAKEN == 5
    # They replace the five weakest of the search: ten that answer the question stay, five useful ones remain.
    assert sum(work['note'] == 3 and not work.get('snowball') for work in card['works']) == 10
    assert sum(work['note'] == 2 for work in card['works']) == 5
    # The mark travels with the chat as it is (protocol 36 takes any field of a work).
    cards.check_card(card, lambda value, limit: None)
    assert json.dumps(card).count('"snowball": true') == 5

    report = _text(ran)
    assert report.count('über Zitate gefunden') == 6  # five works of the list and the sentence of the search
    assert (
        '- Über Zitate gesucht: Zu den 5 besten Arbeiten (passt gut zur Frage) wurden 36 Arbeiten geholt, auf die sie sich '
        'berufen, und 52 spätere, die sie zitieren. Neu waren davon 83: 20 bewertet, 20 geeignet, 5 in der Auswahl '
        '(höchstens 5, markiert „über Zitate gefunden“). 1 zurückgezogene wurde aussortiert.'
    ) in report
    # The search's own numbers stay as they were.
    assert (
        'gefunden 160 → doppelt 120 → zurückgezogen 0 → übrig 40 → bewertet 40 → geeignet 40 → ausgewählt 20' in report
    )
    assert re.search(r'Die \d+ Suchen und 8 Abfragen zu Zitaten gehen vom kostenlosen Tagesguthaben', report)


def test_merging_keeps_only_new_works_with_the_rules_of_the_search():
    def row(number, title, **extra):
        return openalex.review_work(_paper(number, title, **extra))

    found = [row(1, 'Relevant trial one'), row(2, 'Relevant trial two')]
    candidates = [
        row(1, 'Relevant trial one'),  # the same work
        row(3, 'Copy', locations=[{'landing_page_url': 'https://doi.org/10.5555/synthetic.2'}]),  # the same DOI
        row(4, 'Pair', type='preprint', locations=[]),
        row(5, 'Pair', authorships=[{'author': {'display_name': 'Mara Autor4'}}], publication_year=2019),
        row(6, 'Retracted', is_retracted=True),
        row(6, 'Retracted', is_retracted=True),
        row(7, 'New'),
        row(7, 'New'),
    ]
    candidates[2]['first_author'] = 'autor4'
    new, counts = review.new_over_citations(found, candidates)
    assert [work['id'] for work in new] == ['W5', 'W7'] and all(work['snowball'] for work in new)
    assert counts['retracted'] == 1 and counts['duplicates'] == 2 and counts['preprints_replaced'] == 1


def test_at_most_five_works_found_over_citations_enter_the_twenty():
    search = [{'note': 2, 'study': 'rct', 'cited_by': 1, 'year': 2020, 'id': f'S{n}'} for n in range(30)]
    over = [{'note': 3, 'study': 'rct', 'cited_by': 1, 'year': 2020, 'id': f'C{n}', 'snowball': True} for n in range(9)]
    top, suitable = review.choose(search + over)
    assert len(top) == 20 and suitable == 39
    assert [work['id'] for work in top[:5]] == [f'C{n}' for n in range(5)] and not any(
        w.get('snowball') for w in top[5:]
    )


def test_with_fewer_best_works_those_are_followed_and_without_any_nothing_is_asked(library, model):
    rows = [_paper(n) if n <= 2 else _paper(n, f'Useful trial {n}') for n in range(1, 13)]
    library.default = (12, [rows])
    report = _text(_start(_ask()))
    assert sorted(library.citations[0][1]['filter'][0].removeprefix('ids.openalex:').split('|')) == ['W1', 'W2']
    assert '- Über Zitate gesucht: Zu den 2 besten Arbeiten (passt gut zur Frage) wurden 0 Arbeiten geholt' in report
    library.citations.clear()
    library.default = (12, [[_paper(n, f'Useful trial {n}') for n in range(1, 13)]])
    report = _text(_start(_ask()))
    assert library.citations == []
    assert '- Über Zitate gesucht: nicht möglich, weil keine Arbeit die Frage direkt beantwortet.' in report
    assert 'Abfragen zu Zitaten' not in report


def test_a_used_up_key_or_failed_requests_leave_the_report_without_the_step_and_it_says_so(library, model):
    _search(library)
    _net(library)
    library.citation_status = {'references': 429}
    ran = _start(_ask())
    report = _text(ran)
    # The first refusal ends the step; the run goes on and ends with its report.
    assert [kind for kind, _ in library.citations] == ['references']
    assert (
        f'- Über Zitate gesucht: ausgefallen. {openalex.MESSAGES["daily"]} Die Auswahl beruht nur auf der Suche.'
        in report
    )
    assert report.startswith('# Literaturrecherche') and '## Was fehlt' in report
    assert not any(work.get('snowball') for work in _card(ran, review.REVIEW)['works'])
    assert 'Abfragen zu Zitaten' not in report and 'Abfrage zu Zitaten' not in report

    library.citations.clear()
    library.citation_status = {'citing': 500}
    report = _text(_start(_ask()))
    # A failed request leaves the others: the works the reference lists brought are used.
    assert [kind for kind, _ in library.citations] == ['references', 'ids', 'ids', *['citing'] * 5]
    assert 'wurden 36 Arbeiten geholt, auf die sie sich berufen, und 0 spätere' in report
    assert ' 5 Abfragen sind nicht gelungen.' in report
    assert re.search(r'und 3 Abfragen zu Zitaten gehen vom', report)


def test_slow_requests_end_the_step_in_time_and_the_report_says_so(library, model, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(review, '_now', lambda: clock[0])
    _search(library)
    _net(library)
    asked = _ask()
    packs = []

    async def slow_rating(kind):
        if kind == 'rate':
            packs.append(kind)
            if len(packs) == 1:
                clock[0] += 470  # the rating of the search ends at minute eight

    def slow_requests(kind):
        clock[0] += 40

    model.during = slow_rating
    library.during_citations = slow_requests
    ran = _start(asked)
    # The reference lists and one pack of ids came; then too little time was left for another request.
    assert [kind for kind, _ in library.citations] == ['references', 'ids']
    report = _text(ran)
    assert 'Aus Zeitgründen wurden nicht alle Zitate geholt.' in report
    assert 'wurden 36 Arbeiten geholt, auf die sie sich berufen, und 0 spätere' in report
    # The works that came were rated in the time that was left, and the report was written.
    assert '**Kurzfazit.**' in report and any(work.get('snowball') for work in _card(ran, review.REVIEW)['works'])


def test_only_strict_ids_go_out():
    for ids in (['W1;drop'], ['w1'], ['W'], ['W1', 'W2 '], [f'W{n}' for n in range(101)], [], [1]):
        with pytest.raises(ValueError):
            openalex.by_ids_url(ids)
    for value in ('W12x', 'https://openalex.org/W1', 'W1|W2'):
        with pytest.raises(ValueError):
            openalex.citing_url(value)
    with pytest.raises(ValueError):
        openalex.references_url(['W1', 'A2'])
    assert openalex.citing_url('W42').startswith('https://api.openalex.org/works?filter=cites%3AW42%2Ctype%3A')
    assert snowball.MAX_REQUESTS == 8


def test_an_english_question_gets_the_english_words(library, model):
    _search(library)
    _net(library)
    model.answers['clarify'] = {'question': 'Does intermittent fasting improve memory?', 'language': 'en', 'ask': []}
    asked = _ask('Does intermittent fasting help memory?', response_language='auto')
    ran = _start(asked, response_language='auto')
    report = _text(ran)
    assert any(event.get('text') == 'Following the citations of 5 works …' for event in ran)
    assert (
        '- Searched over citations: for the 5 best works (fits the question well), 36 works they build on and 52 later works'
        in report
    )
    assert report.count('found over citations') == 6 and '8 requests for citations' in report


def test_an_id_with_other_digits_is_no_id_and_never_ends_the_run(library, model):
    """„W١٢“ (Arabic-Indic digits) passes ``\\d`` but is no OpenAlex id: never a start work, never asked for."""
    _search(library)
    _net(library)
    rows = library.default[1][0]
    rows[0] = _paper(1, publication_year=2020, cited_by_count=2000, id='https://openalex.org/W١٢')
    library.references['W2'] = ['https://openalex.org/W١٢٣', 'https://openalex.org/W150']
    library.citing['W2'] = [_paper(300, 'Relevant citing work 300', id='https://openalex.org/W٣٠٠')]
    report = _text(_start(_ask()))
    assert report.startswith('# Literaturrecherche') and '## Was fehlt' in report
    sent = json.dumps([params for _, params in library.citations], ensure_ascii=False)
    assert '١' not in sent and '٣' not in sent
    assert library.citations[0][1]['filter'][0] == 'ids.openalex:W2|W3|W4|W5|W6'
    assert openalex.review_work(_paper(9, id='https://openalex.org/W١٢')) is None


def test_a_start_work_with_such_an_id_is_left_out_without_an_error(library, model):
    import asyncio

    async def run():
        return await snowball.fetch(
            KEY,
            lambda: None,
            {'year_from': None, 'year_to': None},
            [{'id': 'W١٢', 'cited_by': 5}, {'id': 'W1;x', 'cited_by': 5}],
            set(),
            until=lambda: 100,
        )

    result = asyncio.run(run())
    assert result['requests'] == 0 and result['failed'] == 0 and library.citations == []


def test_whatever_fails_in_the_step_the_report_is_written_without_it(library, model, monkeypatch):
    _search(library)
    _net(library)

    async def broken(*args, **kwargs):
        raise RuntimeError('synthetic')

    monkeypatch.setattr(snowball, 'fetch', broken)
    ran = _start(_ask())
    report = _text(ran)
    assert '**Kurzfazit.**' in report
    assert '- Über Zitate gesucht: ausgefallen wegen eines Fehlers. Die Auswahl beruht nur auf der Suche.' in report
    assert not any(work.get('snowball') for work in _card(ran, review.REVIEW)['works'])


def test_sorting_the_new_works_gets_only_the_time_that_is_left(library, model, monkeypatch):
    import numpy as np

    import myai.memory_recall as recall

    seen = []

    def embed(queries, texts, *, cancel=None, seconds=0):
        seen.append(seconds)
        return np.ones((len(queries), 2), dtype=np.float32), np.ones((len(texts), 2), dtype=np.float32)

    monkeypatch.setattr(recall, 'semantic_status', lambda: {'ready': True, 'reason': ''})
    monkeypatch.setattr(recall, 'embed', embed)
    clock = [1000.0]
    monkeypatch.setattr(review, '_now', lambda: clock[0])
    _search(library)
    _net(library)
    _start(_ask())
    # The search's works with their 300 s, the new ones with what is left until the step ends minus its reserve.
    assert seen[:2] == [300, review.SNOWBALL_UNTIL - review.SNOWBALL_RESERVE]

    seen.clear()
    packs = []

    async def slow_rating(kind):
        if kind == 'rate':
            packs.append(kind)
            if len(packs) == 1:
                clock[0] += 470

    def slow_requests(kind):
        clock[0] += 30

    model.during = slow_rating
    library.during_citations = slow_requests
    clock[0] = 1000.0
    asked = _ask()
    ran = _start(asked)
    # No time left for the local model: the shared words sort the new works, and they are still rated.
    assert seen == [300] and 'Prüfe 20 über Zitate gefundene Abstracts …' in [
        event.get('text') for event in ran if event.get('type') == 'model_progress'
    ]
