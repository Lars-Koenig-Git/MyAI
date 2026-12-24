"""Literatur 4: reading free full texts in the Literaturrecherche, against a synthetic OpenAlex and model only.

The full texts are invented GROBID XML files: good ones, packed ones, broken ones, huge ones, ones with a DTD
and entities, empty ones, and ones OpenAlex lists but does not deliver.
"""

import asyncio
import gzip
import json
import re

import pytest
from sqlalchemy import inspect, text

from test_assistant_credentials import database, request, save  # noqa: F401
from test_literature_review import (  # noqa: F401
    CLEAR,
    INJECTION,
    KEY,
    Library,
    Model,
    _ask,
    _card,
    _last,
    _paper,
    _session,
    _start,
    _text,
    library,
    model,
)
import myai.assistant as assistant
import myai.literature_fulltext as fulltext
import myai.literature_openalex as openalex
import myai.literature_review as review
import myai.memory_recall as recall
from myai.engine.prompt_security import GUARD_CLOSE, GUARD_OPEN

FINDING = 'Fasting improved delayed recall by twelve percent in the fasting group.'
PRIVATE = 'Unquoted sentence of the methods that must never be kept anywhere.'


def _words(count, word='assessment'):
    return ' '.join(f'Participants completed the {word} number {n}.' for n in range(count // 6 + 1)).split()[:count]


def _tei(*sections, extra=''):
    """A GROBID TEI file: front matter, body sections with paragraphs, references."""
    body = ''.join(
        '<div>'
        + (f'<head n="{n}">{head}</head>' if head else '')
        + ''.join(f'<p>{p}</p>' for p in paragraphs)
        + '</div>'
        for n, (head, paragraphs) in enumerate(sections, 1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        + extra
        + '<TEI xmlns="http://www.tei-c.org/ns/1.0"><teiHeader><fileDesc><titleStmt><title>Synthetic</title>'
        '</titleStmt></fileDesc><profileDesc><abstract><p>Abstract of the front matter.</p></abstract></profileDesc>'
        f'</teiHeader><text><body>{body}</body><back><div type="references"><listBibl><biblStruct>'
        '<monogr><title>Cited work</title></monogr></biblStruct></listBibl></div></back></text></TEI>'
    ).encode()


def _article(number):
    """A readable synthetic article: methods with a private sentence, results with the finding, a discussion."""
    return _tei(
        ('Methods', [' '.join(_words(180, 'method')) + ' ' + PRIVATE, ' '.join(_words(150, 'sample'))]),
        (
            'Results',
            [
                ' '.join(_words(120, 'result'))
                + f' {FINDING} '
                # Foreign text that reads like an order: for the model it stays data.
                + INJECTION
                + f' Group {number} was measured twice.',
            ],
        ),
        ('Discussion', [' '.join(_words(200, 'discussion'))]),
    )


@pytest.fixture
def few(library):
    """Eight suitable works, so all of them are in the report (fewer than twenty). By citations per year the
    report lists them as W8, W7, …, W1."""
    library.default = (8, [[_paper(number) for number in range(1, 9)]])
    return library


def _numbers(card, works):
    """The numbers in the report of these synthetic works (W1 … W8)."""
    order = [work['id'] for work in card['works']]
    return sorted(order.index(f'W{number}') + 1 for number in works)


# The whole way ---------------------------------------------------------------------------------------------


def test_free_full_texts_are_read_their_quotes_checked_and_only_the_report_keeps_them(few, model):
    few.texts = {f'W{number}': _article(number) for number in range(3, 9)}  # 1 and 2 have none
    model.answers['report'] = {
        'summary': 'Fasten verbesserte das verzögerte Erinnern [1].',
        'statements': [{'text': 'Die Merkleistung stieg um zwölf Prozent.', 'sources': [1], 'findings': ['1.1']}],
        'counter': [],
        'gaps': '',
    }
    asked = _ask()
    sid = _session(asked)
    ran = _start(asked)
    card = _card(ran, review.REVIEW)
    # OpenAlex was asked once which of the eight it keeps, then only those were fetched, one by one.
    assert len(few.content_checks) == 1 and sorted(few.content_checks[0]) == sorted(f'W{n}' for n in range(1, 9))
    assert few.downloads == [f'W{n}' for n in range(8, 2, -1)]  # in the order of the report
    progress = [event['text'] for event in ran if event.get('type') == 'model_progress']
    assert [line for line in progress if '(Volltext)' in line] == [
        f'Lese Arbeit {n} von 6 (Volltext) …' for n in range(1, 7)
    ]
    # Each request to the model holds the six best passages at most, in the guarded block, nothing more.
    reads = [messages for kind, messages in model.calls if kind == 'read']
    assert len(reads) == 6
    for messages in reads:
        block = messages[1]['content']
        assert block.startswith(f'Research question: {CLEAR}') and GUARD_OPEN in block and GUARD_CLOSE in block
        assert block.index(GUARD_OPEN) < block.index(INJECTION) < block.index(GUARD_CLOSE)
        assert 1 <= len(re.findall(r'^\[\d+\] Section: ', block, re.M)) <= fulltext.PASSAGES
        assert 'Abstract of the front matter' not in block and 'Cited work' not in block
        assert KEY not in json.dumps(messages)
    report = _text(ran)
    first = card['works'][0]['id']
    assert first in few.texts  # the best work was read
    assert (
        'Die Merkleistung stieg um zwölf Prozent.\n\n- Quelle [1] [Volltext, Abschnitt „Results“]: '
        f'„{FINDING[:-1]}“ – Mara Autor' in report
    )
    assert 'Bei 6 von 8 Arbeiten wurde der ganze Artikel gelesen, sonst nur die Kurzfassung (Abstract).' in report
    assert report.count('Volltext gelesen') == 6
    assert report.count(f'- Im ganzen Artikel, Abschnitt „Results“: Die Merkleistung stieg. „{FINDING[:-1]}“') == 6
    assert '- Volltext 6 von 8: Bei 6 Arbeiten wurde der ganze Artikel gelesen. OpenAlex hatte 6 der 8 frei' in report
    assert re.search(
        r'Die \d+ Suchen, 6 Abfragen zu Zitaten und 6 Volltexte gehen vom kostenlosen Tagesguthaben deines OpenAlex-Schlüssels ab; ohne '
        r'Guthaben kosten die Volltexte etwa 6 Cent \(je 0,01 US-Dollar\)\.',
        report,
    )
    missing = report.split('## Was fehlt', 1)[1]
    assert '- Kein freier Volltext bei OpenAlex: Nr. 7, 8.' in missing
    assert '- Bei 2 Arbeiten wurde nur die Kurzfassung gelesen.' in missing
    assert card['counts']['fulltext'] == 6
    assert sorted(work['level'] for work in card['works']) == ['abstract'] * 2 + ['fulltext'] * 6
    # Kept is the report (finding, quote, section) and the card; nothing else of a full text, anywhere.
    saved = _last(sid)
    assert saved['content'] == report
    assert PRIVATE not in json.dumps(saved, ensure_ascii=False) and 'Group 1 was measured' not in report
    assert [text for text in saved['metadata']['round_texts'] if text] == [report]  # the answer, nothing more
    assert FINDING not in json.dumps(saved['metadata']['tool_events'], ensure_ascii=False)
    with assistant.SessionLocal() as db:
        names = inspect(db.get_bind()).get_table_names()
        assert {'sessions', 'chat_messages'} <= set(names)
        for name in names:
            for row in db.execute(text(f'SELECT * FROM "{name}"')).all():
                assert PRIVATE not in repr(row) and 'participants completed the method' not in repr(row).casefold()


def test_files_that_cannot_be_read_leave_the_abstract_and_the_run_goes_on(few, model):
    bomb = (
        '<!DOCTYPE TEI [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
    )
    external = '<!DOCTYPE TEI [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
    few.texts = {
        'W1': gzip.compress(_article(1)),  # packed, as content.openalex.org sends it
        'W2': _tei(('Results', ['&c; ' + ' '.join(_words(250)) + ' ' + FINDING]), extra=bomb),
        'W3': _tei(('Results', ['&x; ' + ' '.join(_words(250)) + ' ' + FINDING]), extra=external),
        'W4': _article(4)[:-300],  # cut off: not well-formed
        'W5': _tei(('Results', ['Too short.'])),  # GROBID found next to no text
        'W6': (
            200,
            gzip.compress(b'<a>' + b'x' * (openalex.FULLTEXT_BYTES + 10) + b'</a>'),
            {'content-encoding': 'gzip'},
        ),
        'W7': (404, b'gone', {}),  # listed as there, but not delivered
        'W8': _tei(('Results', [' '.join(_words(320))])),  # readable, but nothing on the question
    }
    # More that cannot be read, in the run below: an encoding Python does not know, a packed file cut off.
    unknown = _article(9).replace(b'encoding="UTF-8"', b'encoding="foo"')
    few.texts['W4'] = unknown
    few.texts['W5'] = (200, gzip.compress(_article(5))[:-40], {'content-encoding': 'gzip'})
    few.texts['W1'] = (200, few.texts['W1'], {'content-encoding': 'gzip'})
    ran = _start(_ask())
    report = _text(ran)
    card = _card(ran, review.REVIEW)
    assert card['state'] == 'done' and report.startswith('# Literaturrecherche')
    levels = {work['id']: work['level'] for work in card['works']}
    assert levels.pop('W1') == 'fulltext' and set(levels.values()) == {'abstract'}
    # Only the readable files reached the model; nothing of the entities was expanded or fetched.
    reads = [messages[1]['content'] for kind, messages in model.calls if kind == 'read']
    assert len(reads) == 2 and 'aaaaaaaaaa' not in json.dumps(reads) and 'root:' not in json.dumps(reads)
    assert 'Volltext 1 von 8' in report and 'Bei 5 ließ sich der Text nicht lesen.' in report
    assert 'Bei 1 fand sich keine prüfbare Stelle zur Frage.' in report and 'Kein freier Volltext' in report
    # Counted are the files OpenAlex delivered whole; not the missing one, not the one that was too large.
    assert re.search(r'Die \d+ Suchen, 6 Abfragen zu Zitaten und 5 Volltexte', report)
    missing = report.split('## Was fehlt', 1)[1]
    numbers = ', '.join(map(str, _numbers(card, (2, 3, 4, 5, 6, 8))))
    assert f'- Kein freier Volltext bei OpenAlex: Nr. {_numbers(card, (7,))[0]}.' in missing
    assert f'- Frei verfügbar, aber hier nicht aus dem ganzen Artikel belegt: Nr. {numbers}.' in missing


def test_a_quote_that_is_not_in_the_text_is_dropped_and_the_work_stays_abstract(few, model):
    few.texts = {'W8': _article(8), 'W7': _article(7)}
    answers = iter(
        [
            {'findings': [{'text': 'Erfunden.', 'quote': 'Fasting doubled recall in every adult.', 'passage': 2}]},
            {'findings': [{'text': 'Stimmt.', 'quote': FINDING.replace(' ', '\n  ').lower(), 'passage': 1}]},
        ]
    )
    original = model.read
    model.read = lambda messages: next(answers, None) or original(messages)
    report = _text(_start(_ask()))
    # Whitespace and case differ, the words are the same: it counts. The invented one does not.
    assert report.count('Volltext gelesen') == 1
    assert '1 Zitat, das nicht wörtlich im ganzen Artikel steht' in report
    assert 'Bei 1 fand sich keine prüfbare Stelle zur Frage.' in report


def test_at_most_twelve_full_texts_are_read(library, model):
    library.texts = {f'W{number}': _article(number) for number in range(1, 41)}
    ran = _start(_ask())
    card = _card(ran, review.REVIEW)
    assert len(library.downloads) == 12 and len(library.content_checks[0]) == 20
    assert [work['id'] for work in card['works'][:12]] == library.downloads  # the best ones first
    report = _text(ran)
    assert (
        'Volltext 12 von 20' in report
        and 'OpenAlex hatte 20 der 20 frei verfügbar; gelesen werden höchstens 12' in report
    )
    assert (
        '- Frei verfügbar, aber hier nicht aus dem ganzen Artikel belegt: Nr. 13, 14, 15, 16, 17, 18, 19, 20.' in report
    )
    assert 'ohne Guthaben kosten die Volltexte etwa 12 Cent' in report


# Never the end of the run --------------------------------------------------------------------------------------


def test_a_used_up_key_or_a_failed_check_leaves_the_abstracts_with_the_reason(few, model):
    few.texts = {f'W{number}': (429, b'{"error": "daily_budget exceeded"}', {}) for number in range(1, 9)}
    report = _text(_start(_ask()))
    assert 'Tagesguthaben des OpenAlex-Schlüssels ist aufgebraucht' in report
    assert 'Volltext 0 von 8' in report and 'Gelesen wurden nur die Kurzfassungen' in report
    assert len(few.downloads) == 1  # after the refusal nothing more was fetched
    # The check itself fails: the report says that it was not known.
    few.downloads.clear()
    few.texts = {}
    few.content_status = 500
    report = _text(_start(_ask()))
    assert '- Volltext: OpenAlex konnte nicht sagen, welche Artikel frei verfügbar sind' in report
    assert few.downloads == [] and 'Nicht frei lesbar' not in report


def test_a_redirect_is_not_followed_and_the_key_goes_nowhere_else(few, model):
    few.texts = {'W8': (302, b'', {'location': 'https://publisher.example/paper.pdf'}), 'W7': _article(7)}
    report = _text(_start(_ask()))
    hosts = {request.url.host for request in few.requests}
    assert hosts == {'api.openalex.org', 'content.openalex.org'}
    assert 'Volltext 1 von 8' in report and 'Bei 1 ließ sich der Text nicht lesen.' in report


def test_slow_reading_ends_in_time_and_the_report_is_still_written(few, model, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(review, '_now', lambda: clock[0])
    few.texts = {f'W{number}': _article(number) for number in range(1, 9)}

    async def slow(kind):
        if kind == 'rate':
            clock[0] += 500  # rating took until minute eight and a bit
        if kind == 'read':
            clock[0] += 60

    model.during = slow
    ran = _start(_ask())
    reads = [seconds for kind, seconds in model.timeouts if kind == 'read']
    assert reads and all(seconds <= review.READ_UNTIL - 500 for seconds in reads)
    report = _text(ran)
    assert [kind for kind, _ in model.calls][-1] == 'report' and '**Kurzfazit.**' in report
    assert re.search(r'\d+ wurden nicht mehr gelesen, weil die Zeit nicht reichte\.', report)


def test_stopping_while_reading_keeps_the_interim_state_without_full_text(few, model):
    from myai.run_lifecycle import cancel_owned_run

    few.texts = {f'W{number}': _article(number) for number in range(1, 9)}
    asked = _ask()
    sid = _session(asked)

    async def stop(kind):
        if kind == 'read':
            assert await cancel_owned_run('alice', sid)
            await asyncio.sleep(0)

    model.during = stop
    ended = _start(asked)
    assert {'error': 'Antwort gestoppt.'} in ended
    saved = _last(sid)
    assert saved['metadata']['stopped'] is True and PRIVATE not in json.dumps(saved, ensure_ascii=False)
    assert not any(kind == 'report' for kind, _ in model.calls)


# The parts ------------------------------------------------------------------------------------------------------


def test_passages_have_three_to_five_hundred_words_within_their_section():
    parts = fulltext.sections(
        _tei(
            ('Introduction', [' '.join(_words(120)), ' '.join(_words(130)), ' '.join(_words(90))]),
            ('Results', [' '.join(_words(1200))]),
            ('Ethics', [' '.join(_words(40))]),
        )
    )
    found = fulltext.passages(parts)
    sizes = [(item['section'], len(item['text'].split())) for item in found]
    assert [section for section, _ in sizes] == ['Introduction', 'Results', 'Results', 'Results', 'Ethics']
    assert all(300 <= size <= 600 for section, size in sizes if section != 'Ethics')
    assert sum(size for _, size in sizes) == 120 + 130 + 90 + 1200 + 40


def test_a_huge_word_never_reaches_the_model_and_passages_stay_bounded(few, model):
    huge = 'x' * (7 * 1024 * 1024)
    long_words = ' '.join('y' * 70 for _ in range(400))  # 400 words of 70 characters: more than 4000 characters
    few.texts = {
        'W8': _tei(('Results', [huge + ' ' + ' '.join(_words(250)) + f' {FINDING}', long_words])),
    }
    report = _text(_start(_ask()))
    (sent,) = [messages[1]['content'] for kind, messages in model.calls if kind == 'read']
    assert 'xxxxxxxxxx' not in sent and len(sent) < fulltext.MODEL_CHARS + 2000
    assert 'Volltext 1 von 8' in report
    found = fulltext.passages(fulltext.sections(few.texts['W8']))
    # The text and the long words: 28 400 characters in eight passages of 50 words.
    assert all(len(item['text']) <= fulltext.MAX_CHARS for item in found) and len(found) == 1 + 8


def test_the_passages_closest_to_the_question_go_to_the_model_in_the_order_of_the_text():
    found = [{'section': f'S{n}', 'text': ' '.join(_words(300))} for n in range(10)]
    found[7]['text'] += ' intermittent fasting memory'
    found[2]['text'] += ' intermittent fasting'
    shown, by_meaning = asyncio.run(fulltext.best('Does intermittent fasting help memory?', found, False))
    assert not by_meaning and len(shown) == fulltext.PASSAGES and found[7] in shown and found[2] in shown
    assert [item['section'] for item in shown] == sorted(item['section'] for item in shown)


def test_the_local_meaning_model_sorts_the_passages_a_long_work_first_by_words(monkeypatch):
    import numpy as np

    seen = []

    def embed(queries, texts, *, cancel=None, seconds=0):
        seen.append((list(queries), len(texts)))
        return np.ones((1, 2), dtype=np.float32), np.array(
            [[1.0, 1.0] if 'hippocampus' in text else [0.1, 0.1] for text in texts], dtype=np.float32
        )

    monkeypatch.setattr(recall, 'embed', embed)
    found = [{'section': f'S{n}', 'text': ' '.join(_words(450))} for n in range(9)]
    found[8]['text'] += ' hippocampus'
    shown, by_meaning = asyncio.run(fulltext.best('Q?', found, True))
    assert by_meaning and found[8] in shown and seen == [(['Q?'], 9)]
    # A long work: only the passages that share most words with the question and the search strings are embedded.
    found = [{'section': f'S{n:03}', 'text': ' '.join(_words(300))} for n in range(100)]
    found[77]['text'] += ' hippocampus fasting'
    found[3]['text'] += ' fasting'
    shown, _ = asyncio.run(fulltext.best('Q?', found, True, '"intermittent fasting" AND memory'))
    assert seen[-1] == (['Q?'], fulltext.MAX_EMBED) and found[77] in shown and found[3] in shown
    assert [item['section'] for item in shown] == sorted(item['section'] for item in shown)


@pytest.mark.parametrize(
    'quote',
    [
        'fasting improved   delayed recall by twelve percent',
        'Fasting improved delayed recall by twelve per­cent',
        'the time‐restricted group',  # another dash
        'the time - restricted group',
    ],
)
def test_quotes_that_count(quote):
    text = 'In the time-restricted group, Fasting improved delayed recall by twelve per\u00adcent in the fasting group.'
    found = fulltext.checked_quote(quote, text)
    # Shown is the source as it stands (its case, its dash), not the model's copy.
    assert (
        found and found in text.replace('\u00ad', '') and len(found.split()) == len(quote.replace(' - ', '-').split())
    )


@pytest.mark.parametrize(
    'quote',
    [
        'improved recall',  # too short
        'ing improved delayed recall',  # not whole words
        ' '.join(['word'] * 26),  # too long
        'Fasting improved delayed memory by twelve percent',  # one word changed
        'see evil.com/x for improved delayed recall',  # an address
        'significant effect on delayed recall',  # the source says non-significant: a hyphen belongs to its word
        'p below 10-5 in all groups',  # the source has 10⁻⁵, which is not the same
    ],
)
def test_quotes_that_do_not_count(quote):
    text = (
        'Fasting improved delayed recall by twelve percent. There was a non-significant effect on delayed recall, '
        'p below 10⁻⁵ in all groups. ' + ' '.join(['word'] * 30) + ' see evil.com/x for x'
    )
    assert fulltext.checked_quote(quote, text) == ''


@pytest.mark.parametrize(
    'data',
    [
        b'',
        b'not xml at all',
        b'<?xml version="1.0"?><!DOCTYPE TEI SYSTEM "http://example.org/tei.dtd"><TEI/>',
        b'<TEI xmlns="http://www.tei-c.org/ns/1.0"><text><body></body></text></TEI>',
        b'<other>no TEI body</other>',
    ],
)
def test_files_that_are_no_readable_full_text(data):
    with pytest.raises(fulltext.Unreadable):
        fulltext.passages(fulltext.sections(data))


def test_a_full_text_url_carries_only_the_key_and_the_check_only_ids():
    for name in ('W١٢', 'W12\n', '../W1'):
        with pytest.raises(ValueError):
            openalex.content_url([name])
    assert openalex.content_url(['W1', 'W22']).endswith(
        'filter=ids.openalex%3AW1%7CW22%2Chas_content.grobid_xml%3Atrue&per_page=50&select=id'
    )
    with pytest.raises(ValueError):
        openalex.content_url(['W1', 'evil'])
    with pytest.raises(ValueError):
        openalex.fulltext(KEY, '../W1', lambda: None)


def test_the_unpacked_size_is_bounded():
    packed = gzip.compress(b'x' * 2000)
    assert openalex._unpacked(packed, 'gzip', 2000) == b'x' * 2000
    with pytest.raises(openalex.OpenAlexError):
        openalex._unpacked(packed, 'gzip', 1999)
    with pytest.raises(openalex.OpenAlexError):
        openalex._unpacked(b'not gzip', 'gzip', 2000)
    with pytest.raises(openalex.OpenAlexError):
        openalex._unpacked(packed, 'br', 2000)
    with pytest.raises(openalex.OpenAlexError):
        openalex._unpacked(packed[:-10], 'gzip', 2000)  # cut off before its end
