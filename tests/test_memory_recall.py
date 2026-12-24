"""Synthetic tests for local memory ranking and canonical-context boundaries."""

import asyncio
import json
from pathlib import Path
import sys
import threading

import numpy as np
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace

import test_assistant_credentials  # synthetic environment and import path
from assistant_patch import patch_assistant
from myai.app import brain_json, memory_vector_cache
import myai.assistant as assistant
from myai import context_preferences, memory_recall  # noqa: F401 - before a test replaces what it imports
from myai.memory_access import memory_authority
from myai.engine.memory import MemoryManager
from myai.engine import ai_interaction
from myai.base.atomic_io import atomic_write_json
from myai.base.database import ChatDeletedMessage, ChatMessage, ChatMessageVersion, ModelEndpoint, Session, TrashEntry
import myai.base.secret_storage as secret_storage

# Kept before the autouse fixture replaces it for the faked-encoder tests.
_REAL_SEMANTIC_STATUS = memory_recall.semantic_status


@pytest.fixture(autouse=True)
def offline_tokenizer(monkeypatch):
    tokenizer = Tokenizer(WordLevel({'[UNK]': 0}, unk_token='[UNK]'))
    tokenizer.pre_tokenizer = Whitespace()
    monkeypatch.setattr(memory_recall, '_get_tokenizer', lambda: tokenizer)


@pytest.fixture(autouse=True)
def semantic_model_ready(monkeypatch):
    """Tests fake the encoder; they must not depend on model files on this machine."""
    monkeypatch.setattr(memory_recall, 'semantic_status', lambda: {'ready': True, 'reason': 'synthetic'})


@pytest.fixture(autouse=True)
def no_leftover_precompute():
    """A chat turn registers its owner for background encoding; tests start without any."""
    memory_recall._precompute_owners.clear()
    yield
    memory_recall._precompute_owners.clear()


@pytest.fixture
def recall_database(monkeypatch, tmp_path):
    """Give async chat tests their own temporary SQLite and encryption key."""
    engine = create_engine('sqlite:///' + str(tmp_path / 'recall-chat.sqlite'))
    for table in (
        ModelEndpoint.__table__,
        Session.__table__,
        ChatMessage.__table__,
        ChatMessageVersion.__table__,
        ChatDeletedMessage.__table__,
        TrashEntry.__table__,
    ):
        table.create(engine)
    patch_assistant(monkeypatch, 'SessionLocal', sessionmaker(bind=engine))
    monkeypatch.setattr(secret_storage, '_KEY_PATH', tmp_path / '.recall_app_key')
    monkeypatch.setattr(secret_storage, '_fernet', None)
    try:
        yield engine
    finally:
        engine.dispose()


class DeterministicEncoder:
    """Return fixed vectors of the model dimension; this tests wiring, not language quality."""

    def __init__(self, vectors=None):
        self.vectors = vectors or {}
        self.calls = []

    def encode(self, texts, query_count=0):
        self.calls.append(list(texts))
        result = np.zeros((len(texts), memory_recall.DIMENSION), dtype=np.float32)
        for row, text in enumerate(texts):
            vector = self.vectors.get(text, (0.0, 1.0))
            result[row, 0] = vector[0]
            result[row, 1] = vector[1]
        return result


def _entry(memory_id, text, *, owner='alice', character=None):
    item = {'id': memory_id, 'text': text, 'owner': owner}
    if character is not None:
        item['character'] = character
    return item


def _patch_memory_file(monkeypatch, tmp_path, entries):
    path = tmp_path / 'memory.json'
    path.write_text(json.dumps(entries), encoding='utf-8')
    monkeypatch.setattr('myai.engine.constants.MEMORY_FILE', str(path))
    return path


def _shown_text(context):
    return json.dumps(context, ensure_ascii=False)


def test_semantic_ranking_uses_threshold_without_fixed_result_count(monkeypatch):
    vectors = {'query': (1.0, 0.0)}
    entries = []
    for i in range(6):
        text = f'match-{i}'
        vectors[text] = (1.0, 0.0)
        entries.append(_entry(str(i), text))
    # float32 cannot hold the cutoff exactly; stay just on the including side.
    cutoff = memory_recall.similarity_threshold(memory_recall.DEFAULT_LEVEL)
    at, below = cutoff + 1e-6, cutoff - 0.01
    vectors['boundary'] = (at, float(np.sqrt(1 - at**2)))
    vectors['below-threshold'] = (below, float(np.sqrt(1 - below**2)))
    entries.extend((_entry('boundary', 'boundary'), _entry('below', 'below-threshold')))
    encoder = DeterministicEncoder(vectors)
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)

    ranked = memory_recall.rank('query', entries, semantic=True)

    assert [item['id'] for item in ranked] == ['0', '1', '2', '3', '4', '5', 'boundary']
    assert len(ranked) > 5
    assert 'below' not in [item['id'] for item in ranked]
    assert [
        item['id']
        for item in memory_recall.rank(
            'query', [_entry('boundary', 'boundary'), _entry('below', 'below-threshold')], semantic=True
        )
    ] == ['boundary']


def test_semantic_ranking_keeps_a_memory_holding_every_search_word(monkeypatch):
    # A bare keyword embeds far from the sentence that contains it.
    far = (0.0, 1.0)
    vectors = {
        'Sternapfel': (1.0, 0.0),
        'Meine Lieblingsfrucht ist Sternapfel.': far,
        'Ich mag Äpfel.': far,
        'Sternapfel und Kiwi': (1.0, 0.0),
    }
    monkeypatch.setattr(memory_recall, '_get_model', lambda: DeterministicEncoder(vectors))
    entries = [
        _entry('fruit', 'Meine Lieblingsfrucht ist Sternapfel.'),
        _entry('apple', 'Ich mag Äpfel.'),
    ]

    assert [item['id'] for item in memory_recall.rank('Sternapfel', entries, semantic=True)] == ['fruit']
    # Only when every content word is present; one shared word is not enough.
    assert memory_recall.rank('Sternapfel und Kiwi', entries, semantic=True) == []


def test_lexical_mode_keeps_existing_overlap_and_does_not_encode(monkeypatch):
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    entries = [_entry('hit', 'grüner Tee am Morgen'), _entry('miss', 'Busfahrt zum Büro')]

    assert memory_recall.rank('Tee am Morgen', entries, semantic=False) == [entries[0]]
    assert encoder.calls == []


def test_unknown_semantic_query_has_no_match(monkeypatch):
    encoder = DeterministicEncoder({'query': (1.0, 0.0), 'unrelated': (0.0, 1.0)})
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    assert memory_recall.rank('query', [_entry('x', 'unrelated')], semantic=True) == []


@pytest.mark.parametrize(
    'query',
    [
        'Was ist mein Kontostand?',
        'Was weißt du über meine Kfz-Versicherung?',
        'Wann war meine letzte Impfung?',
    ],
)
def test_lexical_grammar_does_not_match_unrelated_memories(query):
    entries = [
        _entry('course', 'Der Kurs ist am Dienstag und war früher am Montag.'),
        _entry('gift', 'Eine Freundin freut sich über Karten.'),
    ]
    assert memory_recall.rank(query, entries) == []


@pytest.mark.parametrize(
    ('query', 'fact', 'distraction'),
    [
        (
            'Wann muss Jana für die Kontrolle zum Zahnarzt?',
            'Jana hat am Freitag um zehn Uhr einen Kontrolltermin in ihrer Zahnarztpraxis.',
            'Martin muss den Vorgang für die Gruppe festhalten.',
        ),
        ('When is the meeting with Casey?', 'Casey is available on Friday.', 'I submitted a form with the receipt.'),
        ('When does Alice work?', 'Alice takes the morning shift on Monday.', 'Bob does yoga on weekdays.'),
    ],
)
def test_word_search_matches_content_instead_of_function_words(query, fact, distraction):
    entries = [_entry('unrelated', distraction), _entry('fact', fact)]

    assert memory_recall.rank(query, entries) == [entries[1]]


def test_word_search_prioritizes_multiple_matches_with_a_tight_context_budget():
    exact = _entry('exact', 'Jana hat am Freitag einen Zahnarzttermin beim Zahnarzt am Marktplatz.')
    partial = _entry('partial', 'Jana muss zur Arbeit.')

    assert memory_recall.rank('Wann muss Jana zum Zahnarzt?', [partial, exact], max_chars=len(exact['text'])) == [exact]


def test_lexical_topic_and_negation_survive_function_word_filter():
    entries = [_entry('course', 'Der Kurs ist am Dienstag.'), _entry('dislike', 'Ich mag Haselnüsse nicht.')]
    assert memory_recall.rank('Wann ist mein Kurs?', entries) == [entries[0]]
    assert memory_recall.rank('Was mag ich nicht?', entries) == [entries[1]]


def test_semantic_failure_is_503_without_lexical_fallback(monkeypatch, tmp_path):
    _patch_memory_file(monkeypatch, tmp_path, [_entry('x', 'query')])

    def unavailable():
        raise RuntimeError('synthetic model unavailable')

    monkeypatch.setattr(memory_recall, '_get_model', unavailable)
    with pytest.raises(HTTPException) as failure:
        assistant._relevant_saved_context('alice', 'query', memories=True, semantic=True)
    assert failure.value.status_code == 503


def test_only_owner_and_matching_persona_reach_encoder(monkeypatch, tmp_path):
    _patch_memory_file(
        monkeypatch,
        tmp_path,
        [
            _entry('own', 'own memory', owner='alice'),
            _entry('persona', 'persona memory', owner='alice', character='captain'),
            _entry('other-persona', 'secret persona text', owner='alice', character='other'),
            _entry('other-owner', 'foreign owner text', owner='bob'),
        ],
    )
    encoder = DeterministicEncoder({'query': (1.0, 0.0), 'own memory': (1.0, 0.0), 'persona memory': (1.0, 0.0)})
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)

    context, receipt = assistant._relevant_saved_context(
        'alice', 'query', memories=True, persona_name='captain', semantic=True
    )

    assert encoder.calls == [['query', 'own memory', 'persona memory']]
    assert 'secret persona text' not in _shown_text(context)
    assert 'foreign owner text' not in _shown_text(context)
    assert {item['id'] for item in receipt} == {'own', 'persona'}


def test_update_and_delete_are_seen_from_canonical_json_on_next_recall(monkeypatch, tmp_path):
    path = _patch_memory_file(monkeypatch, tmp_path, [_entry('stable-id', 'old canonical text')])
    encoder = DeterministicEncoder(
        {'question': (1.0, 0.0), 'old canonical text': (1.0, 0.0), 'updated canonical text': (1.0, 0.0)}
    )
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)

    before, _ = assistant._relevant_saved_context('alice', 'question', memories=True, semantic=True)
    assert 'old canonical text' in _shown_text(before)
    path.write_text(json.dumps([_entry('stable-id', 'updated canonical text')]), encoding='utf-8')
    after_update, _ = assistant._relevant_saved_context('alice', 'question', memories=True, semantic=True)
    assert 'updated canonical text' in _shown_text(after_update)
    assert 'old canonical text' not in _shown_text(after_update)
    path.write_text('[]', encoding='utf-8')
    after_delete, receipt = assistant._relevant_saved_context('alice', 'question', memories=True, semantic=True)
    assert after_delete == []
    assert receipt == []
    assert encoder.calls == [['question', 'old canonical text'], ['question', 'updated canonical text']]


@pytest.mark.parametrize('semantic', [False, True])
def test_exact_name_beats_similar_contacts_without_blending_entries(monkeypatch, semantic):
    query = 'wo arbeitet anna meyer'
    first = {**_entry('meier', 'Anna Meier arbeitet im Verlag und kennt Frau Meyer.'), 'kind': 'work_contact'}
    match = {**_entry('meyer', 'Anna Meyer arbeitet im Laden.'), 'kind': 'work_contact'}
    encoder = DeterministicEncoder(
        {query: (1.0, 0.0), first['text']: (1.0, 0.0), match['text']: (0.75, float(np.sqrt(1 - 0.75**2)))}
    )
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    ranked = memory_recall.rank(query, [first, match], semantic=semantic)
    assert ranked == [match, first]


def test_a_large_memory_brings_the_nearest_ones_as_a_list_to_use_only_where_it_fits(
    monkeypatch, tmp_path, recall_database
):
    question = 'Was soll ich heute kochen?'
    near = [_entry(f'n{i}', f'Isst gern Gericht {i}') for i in range(memory_recall.BEST + 5)]
    sure = _entry('sure', 'Ist Vegetarier.')
    filler = [_entry(f'f{i}', f'Fakt Nummer {i}') for i in range(assistant.SMALL_MEMORY_COUNT)]
    level = memory_recall._CALIBRATED_SIMILARITY - memory_recall.NEAR / 2
    vectors = {question: (1.0, 0.0), sure['text']: (1.0, 0.0)}
    vectors.update((entry['text'], (level, (1 - level**2) ** 0.5)) for entry in near)
    vectors.update((entry['text'], (0.5, 0.75**0.5)) for entry in filler)
    monkeypatch.setattr(memory_recall, '_get_model', lambda: DeterministicEncoder(vectors))
    _patch_memory_file(monkeypatch, tmp_path, [*filler, *near, sure])
    used = {}
    context, receipt = assistant._relevant_saved_context('alice', question, memories=True, semantic=True, used=used)
    first, rest = (item['content'] for item in context)
    assert 'relevante Erinnerung' in first and 'Vegetarier' in first and 'Gericht' not in first
    assert assistant.SMALL_MEMORY_LABEL in rest and rest.count('Gericht') == memory_recall.BEST - 1
    assert 'Fakt' not in _shown_text(context)
    assert len(receipt) == memory_recall.BEST and used['always'] == set()


def test_a_saved_message_names_few_of_many_memories_and_those_of_strangers_first(monkeypatch):
    from myai import assistant_model_context as model_context
    from myai import memory_access

    monkeypatch.setattr(memory_access, 'foreign_ids', lambda owner: {'m90', 'm95'})
    sources = [{'type': 'document', 'id': 'd', 'name': 'Plan', 'truncated': False}]
    memories = [{'type': 'memory', 'id': f'm{i}', 'name': 'Erinnerung'} for i in range(100)]
    kept = model_context.stored_receipt('alice', [*memories, *sources])
    assert kept[0] == sources[0] and [item['id'] for item in kept[1:4]] == ['m90', 'm95', 'm0']
    assert len(kept) == 1 + model_context.STORED_MEMORIES
    assert model_context.stored_receipt('alice', memories[:3]) == memories[:3]


def test_the_ids_of_earlier_memories_do_not_go_to_the_model_but_stay_in_the_checksum_of_a_summary():
    receipt = [{'type': 'memory', 'id': 'secret-id', 'name': 'Erinnerung'}]
    history = [{'id': 'q', 'role': 'user', 'content': 'Hallo', 'metadata': {'context_receipt': receipt}}]
    assert assistant._history_for_model(history) == [{'role': 'user', 'content': 'Hallo'}]
    assert 'secret-id' in str(assistant._history_for_model(history, memory_ids=True))


def test_an_ambiguous_first_name_brings_every_person_of_that_name(monkeypatch, tmp_path, recall_database):
    """The model gets all of them and answers or asks; no fixed sentence of MyAI in between."""
    contacts = [
        {**_entry('meier', 'Anna Meier arbeitet in der Werkstatt.'), 'category': 'contact'},
        {**_entry('meyer', 'Anna Meyer arbeitet beim Fahrradverleih.'), 'kind': 'work_contact'},
        {**_entry('private', 'Anna Berg arbeitet im Büro.', owner='bob'), 'category': 'contact'},
        {**_entry('old', 'Anna Marks arbeitet im Archiv.'), 'category': 'contact', 'superseded_by': 'meyer'},
    ]
    filler = [_entry(f'f{i}', f'Fakt Nummer {i}') for i in range(assistant.SMALL_MEMORY_COUNT)]
    _patch_memory_file(monkeypatch, tmp_path, contacts + filler)
    for question in ('Wo arbeitet Anna?', 'Such mir Geschenke für Anna.'):
        context, receipt = assistant._relevant_saved_context('alice', question, memories=True)
        shown = _shown_text(context)
        assert 'Anna Meier' in shown and 'Anna Meyer' in shown and len(receipt) == 2
        assert 'Anna Berg' not in shown and 'Anna Marks' not in shown


def test_exact_name_stays_eligible_below_semantic_threshold_without_matching_over_punctuation(monkeypatch):
    query = 'was macht ana müller-klein'
    match = {**_entry('name', 'Ana Müller-Klein arbeitet im Archiv.'), 'category': 'contact'}
    punctuation = {**_entry('other', 'Das ist Ana. Müller-Klein gehört zur anderen Abteilung.'), 'category': 'contact'}
    unrelated = 'was weißt du über das Archiv?'
    encoder = DeterministicEncoder({query: (1.0, 0.0), unrelated: (1.0, 0.0)})
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    assert memory_recall.rank(query, [punctuation, match], semantic=True, threshold=0.75) == [match]
    assert memory_recall.rank(unrelated, [punctuation, match], semantic=True, threshold=0.75) == []


def test_contact_name_matches_common_keyboard_punctuation(monkeypatch):
    query = "what does marie o'connor do"
    memory = {**_entry('contact', 'Marie O’Connor ist Trainerin.'), 'kind': 'friend'}
    encoder = DeterministicEncoder({query: (1.0, 0.0)})
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    assert memory_recall.rank(query, [memory], semantic=True, threshold=0.75) == [memory]


def test_memory_citation_requires_an_owned_original_quote(monkeypatch, tmp_path, recall_database):
    quote = 'Meine Lieferadresse ist Eibenweg 12.'
    valid = {
        **_entry('a', quote),
        'source': 'confirmed_proposal',
        'source_message_id': 'original',
        'session_id': 'owned',
    }
    foreign = {**valid, 'id': 'b', 'session_id': 'foreign', 'source_message_id': 'other-user'}
    private = {**valid, 'id': 'c', 'session_id': 'private', 'source_message_id': 'private-msg'}
    _patch_memory_file(monkeypatch, tmp_path, [valid, foreign, private])
    with assistant.SessionLocal.begin() as db:
        db.add_all(
            Session(id=identifier, owner=owner, name=title, model='test', endpoint_url='local')
            for identifier, owner, title in [
                ('owned', 'alice', 'Eigener Chat'),
                ('foreign', 'bob', 'Fremder Chat'),
                ('private', 'alice', 'Incognito'),
            ]
        )
        db.add_all(
            ChatMessage(
                id=identifier, session_id=session_id, role='user', content=quote + ' Vertraulicher Rest der Nachricht.'
            )
            for identifier, session_id in [('original', 'owned'), ('other-user', 'foreign'), ('private-msg', 'private')]
        )
    for allow_sources in (True, False):
        context, _ = assistant._relevant_saved_context(
            'alice', 'Lieferadresse', memories=True, cite_memory_sources=allow_sources
        )
        payload = _shown_text(context)
        assert quote in payload and ('#session-owned' in payload) == allow_sources
        assert not any(text in payload for text in ('#session-foreign', '#session-private', 'Vertraulicher Rest'))
    with assistant.SessionLocal.begin() as db:
        db.get(ChatMessage, 'original').content = 'Bearbeiteter Quelltext.'
    context, _ = assistant._relevant_saved_context('alice', 'Lieferadresse', memories=True, cite_memory_sources=True)
    assert quote in _shown_text(context) and '#session-owned' not in _shown_text(context)


def test_semantic_recall_reuses_authorized_vectors_and_encodes_new_text_only(monkeypatch):
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    candidates = [_entry(str(i), f'synthetic note {i}') for i in range(1200)]
    found = memory_recall.rank('first', candidates, semantic=True)
    assert found and memory_recall.rank('first', candidates, semantic=True) == found
    assert sum(map(len, encoder.calls)) == 1202
    candidates[1]['text'] = 'replacement note'
    candidates[2]['superseded_by'] = 'added'
    memory_recall.rank('follow-up', candidates, semantic=True)
    assert set(encoder.calls[-1]) == {'follow-up', 'replacement note'}
    memory_recall.rank('new scope', [_entry('other', 'replacement note', owner='bob')], semantic=True)
    assert encoder.calls[-1] == ['new scope', 'replacement note']


def test_semantic_recall_scores_a_large_collection_before_applying_budget(monkeypatch):
    early = _entry('early', 'earlier possible match')
    best = _entry('best', 'best matching memory')
    encoder = DeterministicEncoder({'query': (1.0, 0.0), early['text']: (0.7, 0.0), best['text']: (1.0, 0.0)})
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    entries = [early, *(_entry(str(i), f'unrelated text {i}') for i in range(4500)), best]
    budget = len(best['text'])

    assert memory_recall.rank('query', entries, semantic=True, max_chars=budget) == [best]
    assert sum(map(len, encoder.calls)) == len(entries) + 1
    assert max(map(len, encoder.calls)) <= memory_recall._ENCODE_BATCH
    encoder.calls.clear()
    assert memory_recall.rank('query', entries, semantic=True, max_chars=budget) == [best]
    assert encoder.calls == [['query']]


def test_cancelled_semantic_search_stops_before_encoding_the_next_batch(monkeypatch):
    cancel = threading.Event()

    class CancelAfterOneBatch(DeterministicEncoder):
        def encode(self, texts, query_count=0):
            result = super().encode(texts, query_count)
            cancel.set()
            return result

    encoder = CancelAfterOneBatch()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    entries = [_entry(str(i), f'candidate {i}') for i in range(512)]
    with pytest.raises(HTTPException) as error:
        memory_recall.rank('query', entries, semantic=True, cancel=cancel)
    assert error.value.status_code == 499
    assert len(encoder.calls) == 1


def test_semantic_search_deadline_is_checked_after_a_slow_encode(monkeypatch):
    clock = [0.0]

    class SlowEncoder(DeterministicEncoder):
        def encode(self, texts, query_count=0):
            result = super().encode(texts, query_count)
            clock[0] = memory_recall._SEARCH_SECONDS
            return result

    encoder = SlowEncoder()
    monkeypatch.setattr(memory_recall, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    with pytest.raises(HTTPException) as error:
        memory_recall.rank('query', [_entry('candidate', 'candidate')], semantic=True)
    assert error.value.status_code == 504
    assert len(encoder.calls) == 1


@pytest.fixture
def protected_memory(monkeypatch, tmp_path):
    monkeypatch.setattr(brain_json, '_directory', None)
    monkeypatch.setattr(brain_json, '_codec', None)
    monkeypatch.delenv('MYAI_RUNTIME', raising=False)
    brain_json.configure(tmp_path, b'x' * 32)
    memory = tmp_path / 'memory.json'
    entries = [_entry('a', 'a synthetic canonical memory')]
    atomic_write_json(memory, entries)
    return memory, entries, tmp_path / brain_json.RECALL_CACHE_FILE


def test_encrypted_recall_cache_is_reused_after_an_encoder_restart(monkeypatch, protected_memory):
    memory, entries, cache = protected_memory
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    captured = memory_vector_cache.snapshot(memory)
    assert memory_recall.rank('query', entries, semantic=True, cache_snapshot=captured) == entries
    assert encoder.calls == [['query', entries[0]['text']]]
    assert cache.read_bytes().startswith(brain_json.MAGIC)
    assert entries[0]['text'].encode() not in cache.read_bytes()

    restarted = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: restarted)
    assert memory_recall.rank('query', entries, semantic=True, cache_snapshot=captured) == entries
    assert restarted.calls == [['query']]

    other_owner = [_entry('other', entries[0]['text'], owner='bob')]
    assert memory_recall.rank('query', other_owner, semantic=True, cache_snapshot=captured) == other_owner
    assert restarted.calls[-1] == ['query', other_owner[0]['text']]


def test_changed_memory_discards_disk_cache_and_blocks_late_repopulation(monkeypatch, protected_memory):
    memory, entries, cache = protected_memory
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    captured = memory_vector_cache.snapshot(memory)
    memory_recall.rank('query', entries, semantic=True, cache_snapshot=captured)
    assert cache.exists()
    atomic_write_json(memory, [])
    assert not cache.exists()

    memory_recall.rank('another query', entries, semantic=True, cache_snapshot=captured)
    assert not cache.exists()


def _cached_digests(cache):
    decoded = memory_vector_cache._decode(brain_json.read(cache), np)
    return set(decoded[1]) if decoded else set()


def test_a_new_memory_only_encodes_itself_after_a_restart(monkeypatch, protected_memory):
    memory, entries, cache = protected_memory
    monkeypatch.setattr(memory_recall, '_get_model', lambda: DeterministicEncoder())
    memory_recall.rank('query', entries, semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
    added = [*entries, _entry('b', 'a second synthetic memory')]
    atomic_write_json(memory, added)
    assert cache.exists(), 'adding a memory keeps the vectors of the others'

    restarted = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: restarted)
    memory_recall.rank('query', added, semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
    assert restarted.calls == [['query', 'a second synthetic memory']]
    assert _cached_digests(cache) == {memory_vector_cache.entry_digest('alice', None, e['text']) for e in added}


def test_deleting_a_memory_removes_its_vector_at_once(monkeypatch, protected_memory):
    memory, entries, cache = protected_memory
    kept = _entry('b', 'a synthetic memory that stays')
    atomic_write_json(memory, [*entries, kept])
    monkeypatch.setattr(memory_recall, '_get_model', DeterministicEncoder)
    memory_recall.rank('query', [*entries, kept], semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
    assert len(_cached_digests(cache)) == 2

    atomic_write_json(memory, [kept])
    assert _cached_digests(cache) == {memory_vector_cache.entry_digest('alice', None, kept['text'])}


def test_cache_of_an_earlier_format_or_model_is_not_used(monkeypatch, protected_memory):
    memory, entries, cache = protected_memory
    monkeypatch.setattr(memory_recall, '_get_model', DeterministicEncoder)
    memory_recall.rank('query', entries, semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
    digest = memory_vector_cache.entry_digest('alice', None, entries[0]['text'])
    snapshot = memory_vector_cache.snapshot(memory)
    assert memory_vector_cache.load(snapshot, b'\0' * 32, np) is None
    model_id, stored = memory_vector_cache._decode(brain_json.read(cache), np)
    assert memory_vector_cache.load(snapshot, model_id, np).keys() == {digest}
    from myai.base.atomic_io import atomic_write_bytes

    old = memory_vector_cache._encode(model_id, stored, np).replace(b'MYAIRECALL\x03', b'MYAIRECALL\x02', 1)
    atomic_write_bytes(cache, old, require_protection=True)
    assert memory_vector_cache.load(memory_vector_cache.snapshot(memory), model_id, np) is None


def _wait_for(condition, seconds=10):
    import time

    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, 'background precompute did not finish'
        time.sleep(0.02)


@pytest.fixture
def background_precompute(monkeypatch, protected_memory):
    """Point the background pass at the test file; returns the owners with meaning search on."""
    import myai.engine.constants

    memory, _, _ = protected_memory
    enabled = {'alice'}
    monkeypatch.setattr(myai.engine.constants, 'MEMORY_FILE', str(memory))
    monkeypatch.setattr(memory_recall, '_PRECOMPUTE_DELAY', 0.01)
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: {'myai_memory_semantic': owner in enabled})
    # Only precompute() connects saves to the shared background thread.
    monkeypatch.setattr(memory_vector_cache, '_listeners', [])
    memory_recall._precompute_wake.clear()
    return enabled


def test_switching_on_encodes_existing_and_later_memories_in_the_background(
    monkeypatch, protected_memory, background_precompute
):
    memory, entries, cache = protected_memory
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    first = memory_vector_cache.entry_digest('alice', None, entries[0]['text'])
    memory_recall.precompute('alice')
    _wait_for(lambda: cache.exists() and _cached_digests(cache) == {first})

    added = _entry('b', 'a synthetic memory saved later')
    atomic_write_json(memory, [*entries, added])
    second = memory_vector_cache.entry_digest('alice', None, added['text'])
    _wait_for(lambda: _cached_digests(cache) == {first, second})
    assert encoder.calls == [[entries[0]['text']], [added['text']]]

    restarted = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: restarted)
    memory_recall.rank('query', [*entries, added], semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
    assert restarted.calls == [['query']], 'the next question waits for no memory'


def test_opening_myai_prepares_the_first_question_once(monkeypatch, protected_memory, background_precompute):
    _, entries, cache = protected_memory
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    monkeypatch.setattr(memory_recall, '_precompute_owners', set())
    memory_recall.prepare('alice')
    _wait_for(cache.exists)
    woken = []
    monkeypatch.setattr(memory_recall, 'precompute', woken.append)
    memory_recall.prepare('alice')
    assert encoder.calls == [[entries[0]['text']]] and not woken, 'opening it again starts nothing'
    monkeypatch.setattr(memory_recall, '_android', lambda: True)
    memory_recall.prepare('bob')
    assert not woken


def test_background_pass_encodes_only_owners_with_meaning_search_on(
    monkeypatch, protected_memory, background_precompute
):
    memory, entries, cache = protected_memory
    atomic_write_json(memory, [*entries, _entry('c', 'synthetic note of bob', owner='bob')])
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    memory_recall._precompute_owners.update({'alice', 'bob', 'carol'})
    memory_recall._precompute_once()
    assert encoder.calls == [[entries[0]['text']]]

    # Switched off through sync or restore: the saved setting decides.
    background_precompute.clear()
    atomic_write_json(memory, [*entries, _entry('d', 'another synthetic note')])
    memory_recall._precompute_once()
    assert len(encoder.calls) == 1


def test_background_pass_waits_while_the_model_is_not_set_up(monkeypatch, protected_memory, background_precompute):
    monkeypatch.setattr(memory_recall, 'semantic_status', lambda: {'ready': False, 'reason': 'synthetic missing'})
    monkeypatch.setattr(memory_recall, '_get_model', lambda: pytest.fail('model must not load'))
    memory_recall._precompute_owners.add('alice')
    memory_recall._precompute_once()


def test_switching_off_during_a_pass_keeps_nothing_of_that_owner(monkeypatch, protected_memory, background_precompute):
    memory, _, cache = protected_memory
    many = [_entry(f'm{index}', f'synthetic memory number {index}') for index in range(memory_recall._SCORE_BATCH + 2)]
    atomic_write_json(memory, many)

    class SwitchedOff(DeterministicEncoder):
        def encode(self, texts, query_count=0):
            background_precompute.clear()
            return super().encode(texts, query_count)

    encoder = SwitchedOff()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    memory_recall._precompute_owners.add('alice')
    memory_recall._precompute_once()
    assert sum(map(len, encoder.calls)) == memory_recall._SCORE_BATCH, 'the second batch is not encoded'
    assert not cache.exists()


def test_same_text_in_another_persona_has_its_own_vector(monkeypatch, protected_memory):
    memory, _, cache = protected_memory
    entries = [_entry('a', 'shared synthetic text'), _entry('b', 'shared synthetic text', character='captain')]
    atomic_write_json(memory, entries)
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    memory_recall.rank('query', entries, semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
    assert encoder.calls == [['query', 'shared synthetic text', 'shared synthetic text']]
    assert len(_cached_digests(cache)) == 2


def test_vectors_of_deleted_text_are_gone_before_the_new_file_is_in_place(monkeypatch, protected_memory):
    memory, entries, cache = protected_memory
    monkeypatch.setattr(memory_recall, '_get_model', DeterministicEncoder)
    memory_recall.rank('query', entries, semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
    assert cache.exists()

    def stopped(self, target):
        raise OSError('synthetic stop right before the replace')

    monkeypatch.setattr(Path, 'replace', stopped)
    with pytest.raises(OSError):
        atomic_write_json(memory, [])
    assert not cache.exists()


@pytest.mark.parametrize(
    'damage',
    [
        lambda data: data[:-4],
        lambda data: data + b'\0' * 4,
        lambda data: data.replace(b'\x01\x00', b'\x00\x00', 1),
        lambda data: data[: len(memory_vector_cache._MAGIC) + 32] + (10**6).to_bytes(4, 'little') + data[48:],
        lambda data: (
            data[: len(memory_vector_cache._MAGIC) + 32] + (2).to_bytes(4, 'little') + data[47:81] * 2 + data[81:] * 2
        ),
        lambda data: data[:-4] + np.float32('nan').tobytes(),
    ],
    ids=['truncated', 'extended', 'zero-count', 'huge-count', 'duplicate', 'nan'],
)
def test_damaged_cache_contents_are_rejected(damage):
    entries = {b'd' * 32: np.ones((1, memory_recall.DIMENSION), dtype=np.float32)}
    data = memory_vector_cache._encode(b'm' * 32, entries, np)
    assert memory_vector_cache._decode(data, np)[1].keys() == entries.keys()
    assert memory_vector_cache._decode(damage(data), np) is None


def test_a_search_that_runs_out_of_time_keeps_its_finished_vectors(monkeypatch, protected_memory):
    memory, _, cache = protected_memory
    many = [_entry(f'm{index}', f'synthetic memory number {index}') for index in range(memory_recall._SCORE_BATCH + 2)]
    atomic_write_json(memory, many)

    class OutOfTime(DeterministicEncoder):
        def encode(self, texts, query_count=0):
            result = super().encode(texts, query_count)
            # Time runs out once the first scoring batch (query and 128 memories) is encoded.
            if sum(map(len, self.calls)) == 1 + memory_recall._SCORE_BATCH:
                monkeypatch.setattr(memory_recall, 'monotonic', lambda: float('inf'))
            return result

    monkeypatch.setattr(memory_recall, '_get_model', OutOfTime)
    with pytest.raises(HTTPException) as error:
        memory_recall.rank('query', many, semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
    assert error.value.status_code == 504
    assert len(_cached_digests(cache)) == memory_recall._SCORE_BATCH


def test_corrupt_encrypted_index_can_be_replaced(monkeypatch, protected_memory):
    memory, entries, cache = protected_memory
    cache.write_bytes(b'corrupt cache data')
    encoder = DeterministicEncoder()
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    assert (
        memory_recall.rank('query', entries, semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
        == entries
    )
    assert encoder.calls == [['query', entries[0]['text']]]
    assert cache.read_bytes().startswith(brain_json.MAGIC)


def test_index_is_kept_for_protected_files_on_android_too_but_not_for_unprotected_ones(monkeypatch, protected_memory):
    memory, _, _ = protected_memory
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    assert memory_vector_cache.snapshot(memory) is not None
    monkeypatch.delenv('MYAI_RUNTIME')
    monkeypatch.setattr(brain_json, '_directory', None)
    assert memory_vector_cache.snapshot(memory) is None


def test_android_uses_the_native_bridge_once_it_is_bundled(monkeypatch, tmp_path):
    import importlib.util

    from myai.app import android_recall

    monkeypatch.setattr(memory_recall, 'semantic_status', _REAL_SEMANTIC_STATUS)
    monkeypatch.setenv('MYAI_RUNTIME', 'android')
    monkeypatch.setattr(memory_recall, '_manifest', lambda verify_hashes: {})
    monkeypatch.setattr(memory_recall, 'MODEL_DIR', tmp_path)
    monkeypatch.setattr(android_recall, 'library_path', lambda: None)
    assert memory_recall.semantic_status()['ready'] is False, 'an APK without the bridge keeps word search'

    library = tmp_path / android_recall.LIBRARY
    library.write_bytes(b'synthetic')
    monkeypatch.setattr(android_recall, 'library_path', lambda: library)
    assert memory_recall.semantic_status()['ready'] is False, 'the tokenizer table is part of the model'
    (tmp_path / android_recall.TABLE).write_bytes(b'synthetic')
    real_find_spec = importlib.util.find_spec
    # Android has neither onnxruntime nor tokenizers for Python; numpy is enough.
    monkeypatch.setattr(
        importlib.util,
        'find_spec',
        lambda name: None if name in {'onnxruntime', 'tokenizers'} else real_find_spec(name),
    )
    assert memory_recall.semantic_status()['ready'] is True

    class FakeBridge:
        def embed(self, prompts, np):
            self.prompts = prompts
            return np.zeros((len(prompts), memory_recall.DIMENSION), dtype=np.float32)

    bridge = FakeBridge()
    memory_recall._AndroidEncoder(bridge).encode(['Frage', 'Notiz'], 1)
    assert bridge.prompts == [memory_recall._QUERY_PREFIX + 'Frage', memory_recall._DOCUMENT_PREFIX + 'Notiz']


def test_restore_rollback_invalidates_a_cache_of_discarded_content(monkeypatch, protected_memory):
    import sqlite3

    from myai.app import backup_journal

    memory, entries, cache = protected_memory
    monkeypatch.setattr(memory_recall, '_get_model', DeterministicEncoder)
    database = sqlite3.connect(memory.parent / 'app.db')
    try:
        database.execute('CREATE TABLE fixture (id INTEGER)')
    finally:
        database.close()
    changed = [_entry('new', 'synthetic content discarded by restore rollback')]
    with pytest.raises(RuntimeError, match='abort restore'):
        with backup_journal.transaction(memory.parent, [memory]):
            atomic_write_json(memory, changed)
            memory_recall.rank('query', changed, semantic=True, cache_snapshot=memory_vector_cache.snapshot(memory))
            assert cache.exists()
            raise RuntimeError('abort restore')
    assert json.loads(brain_json.read(memory)) == entries
    assert not cache.exists()


def test_manage_memory_semantic_search_filters_before_encode(monkeypatch, tmp_path):
    manager = MemoryManager(str(tmp_path))
    entries = [
        _entry('alice-general', 'my general memory'),
        _entry('alice-persona', 'my captain memory', character='captain'),
        _entry('alice-other-persona', 'hidden other-persona memory', character='pilot'),
        _entry('bob-private', 'foreign Bob memory', owner='bob'),
    ]
    manager.save(entries)
    monkeypatch.setattr(ai_interaction, '_memory_manager', manager)
    monkeypatch.setattr(ai_interaction, '_memory_vector', None)
    patch_assistant(
        monkeypatch, '_owner_preferences', lambda owner: {'memory_enabled': True, 'myai_memory_semantic': True}
    )
    encoder = DeterministicEncoder(
        {'paraphrase query': (1.0, 0.0), 'my general memory': (1.0, 0.0), 'my captain memory': (1.0, 0.0)}
    )
    monkeypatch.setattr(memory_recall, '_get_model', lambda: encoder)
    authority = {
        'owner': 'alice',
        'session_id': 'synthetic-session',
        'active': True,
        'read_enabled': True,
        'persona_name': 'captain',
    }
    token = memory_authority.set(authority)
    try:
        result = asyncio.run(ai_interaction.do_manage_memory('search\nparaphrase query', 'synthetic-session', 'alice'))
    finally:
        memory_authority.reset(token)

    assert result['exit_code'] == 0
    assert 'my general memory' in result['results']
    assert 'my captain memory' in result['results']
    assert 'hidden other-persona memory' not in result['results']
    assert 'foreign Bob memory' not in result['results']
    assert encoder.calls == [['paraphrase query', 'my general memory', 'my captain memory']]
    assert authority['seen_memory_ids'] == {'alice-general', 'alice-persona'}


def test_manage_memory_semantic_failure_does_not_use_legacy_search(monkeypatch, tmp_path):
    manager = MemoryManager(str(tmp_path))
    manager.save([_entry('alice-exact', 'search phrase')])
    monkeypatch.setattr(ai_interaction, '_memory_manager', manager)
    monkeypatch.setattr(ai_interaction, '_memory_vector', None)
    patch_assistant(
        monkeypatch, '_owner_preferences', lambda owner: {'memory_enabled': True, 'myai_memory_semantic': True}
    )

    def unavailable():
        raise RuntimeError('synthetic model unavailable')

    monkeypatch.setattr(memory_recall, '_get_model', unavailable)
    token = memory_authority.set(
        {'owner': 'alice', 'session_id': 'synthetic-session', 'active': True, 'read_enabled': True, 'persona_name': ''}
    )
    try:
        result = asyncio.run(ai_interaction.do_manage_memory('search\nsearch phrase', 'synthetic-session', 'alice'))
    finally:
        memory_authority.reset(token)

    assert result['exit_code'] == 1
    assert 'unavailable' in result['error'].lower() or 'nicht verfügbar' in result['error'].lower()
    assert 'search phrase' not in result.get('results', '')


@pytest.mark.parametrize('change', [None, 0.9, 'switched off', 'deleted', 'another one saved'])
def test_memory_tool_answers_although_something_changes_meanwhile(monkeypatch, tmp_path, change):
    manager = MemoryManager(str(tmp_path))
    manager.save([_entry('alice-exact', 'synthetic selected memory')])
    monkeypatch.setattr(ai_interaction, '_memory_manager', manager)
    prefs = {'memory_enabled': True, 'myai_memory_threshold': None, 'myai_memory_context_chars': 1000.5}
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: dict(prefs))

    def rank(query, candidates, *, threshold, max_chars, **kwargs):
        assert (threshold, max_chars) == (memory_recall.DEFAULT_LEVEL, 1000)
        if change == 'switched off':
            prefs['memory_enabled'] = False
        elif change == 'deleted':
            manager.save([])
        elif change == 'another one saved':
            manager.save([*manager.load_all(), _entry('other', 'another synthetic memory')])
        else:
            prefs['myai_memory_threshold'] = change
        return candidates

    monkeypatch.setattr(memory_recall, 'rank', rank)
    authority = {
        'owner': 'alice',
        'session_id': 'synthetic-session',
        'active': True,
        'read_enabled': True,
        'persona_name': '',
    }
    token = memory_authority.set(authority)
    try:
        result = asyncio.run(ai_interaction.do_manage_memory('search\nsynthetic', 'synthetic-session', 'alice'))
    finally:
        memory_authority.reset(token)

    if change == 'switched off':
        assert result['error'] == 'Erinnerungen verwenden ist ausgeschaltet.' and not authority.get('seen_memory_ids')
    elif change == 'deleted':
        assert 'synthetic selected memory' not in str(result) and not authority.get('seen_memory_ids')
    else:
        assert 'synthetic selected memory' in result['results']
        assert authority['seen_memory_ids'] == {'alice-exact'}


def test_memory_tool_list_limits_output_and_exposed_ids(monkeypatch, tmp_path):
    from myai import context_preferences

    manager = MemoryManager(str(tmp_path))
    entries = [_entry(f'owner-{i:02d}', f'Synthetic memory {i:02d} ' + 'x' * 155) for i in range(30)]
    manager.save(entries + [_entry('foreign-id', 'Foreign synthetic memory', owner='bob')])
    monkeypatch.setattr(ai_interaction, '_memory_manager', manager)
    monkeypatch.setattr(context_preferences, '_owner_preferences', lambda owner: {'myai_memory_context_chars': 1000})
    authority = {
        'owner': 'alice',
        'session_id': 'synthetic-session',
        'active': True,
        'read_enabled': True,
        'persona_name': '',
    }
    token = memory_authority.set(authority)
    try:
        result = asyncio.run(ai_interaction.do_manage_memory('list', 'synthetic-session', 'alice'))
    finally:
        memory_authority.reset(token)

    assert result['exit_code'] == 0
    heading, body = result['results'].split('\n\n', 1)
    assert 'of 30' in heading and 'search' in heading
    assert len(body) <= 1000
    visible_ids = {entry['id'] for entry in entries if f"`{entry['id']}`" in body}
    assert 1 < len(visible_ids) < len(entries)
    assert authority['seen_memory_ids'] == visible_ids
    assert 'foreign-id' not in body


def _configure_blocked_chat_recall(monkeypatch, tmp_path, entries):
    import test_assistant_credentials as credentials
    from myai.api import prefs_routes

    path = tmp_path / 'memory.json'
    path.write_text(json.dumps(entries), encoding='utf-8')
    monkeypatch.setattr('myai.engine.constants.MEMORY_FILE', str(path))
    monkeypatch.setattr(prefs_routes, 'PREFS_FILE', str(tmp_path / 'prefs.json'))
    prefs_routes._save_for_user(
        'alice',
        {
            'memory_enabled': True,
            'myai_memory_semantic': True,
        },
    )
    credentials.save('alice', 'anthropic', 'synthetic-model', 'synthetic-key')
    return path, prefs_routes


def _assert_no_chat_writes_or_provider_calls(monkeypatch):
    from myai.base.database import ChatMessage, Session

    sent = []

    async def unexpected_provider_call(*args, **kwargs):
        sent.append((args, kwargs))
        raise AssertionError('the cancelled or rejected chat must not reach a model')

    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', unexpected_provider_call)
    with assistant.SessionLocal() as db:
        assert db.query(Session).filter_by(owner='alice').count() == 0
        assert db.query(ChatMessage).count() == 0
    assert sent == []


async def _chat_with_changes(monkeypatch, change):
    """One chat turn; ``change(n)`` runs while the n-th search of the memories is under way. Returns the messages
    the model got, the events of the chat and how often the memories were searched."""
    import test_assistant_credentials as credentials

    searches, sent, events = [], [], []

    def rank(query, candidates, **kwargs):
        searches.append([entry['text'] for entry in candidates])
        change(len(searches))
        return candidates

    async def model(url, name, messages, **kwargs):
        sent.extend(messages)
        yield 'data: {"delta":"Synthetic response"}\n\n'
        yield 'data: [DONE]\n\n'

    monkeypatch.setattr(memory_recall, 'rank', rank)
    monkeypatch.setattr('myai.engine.agent_loop.stream_agent_loop', model)
    request = credentials.request(
        'alice',
        {'provider': 'anthropic', 'message': 'synthetic question', 'context': {'memories': True}},
    )
    response = await assistant.chat(request)
    async for chunk in response.body_iterator:
        events += [json.loads(line[6:]) for line in chunk.splitlines() if line.startswith('data: {')]
    assert [event['error'] for event in events if 'error' in event] == []
    assert any(event.get('delta') == 'Synthetic response' for event in events)
    return json.dumps(sent, ensure_ascii=False), events, len(searches)


@pytest.mark.parametrize(
    ('key', 'value', 'recalled'),
    [('memory_enabled', False, False), ('myai_memory_semantic', False, True), ('myai_memory_threshold', 0.9, True)],
)
def test_a_setting_changed_elsewhere_during_the_search_costs_no_answer(
    recall_database, monkeypatch, tmp_path, key, value, recalled
):
    _, prefs_routes = _configure_blocked_chat_recall(monkeypatch, tmp_path, [_entry('live', 'synthetic memory')])

    def change(search):
        current = prefs_routes._load_for_user('alice')
        prefs_routes._save_for_user('alice', {**current, key: value})

    sent, events, _ = asyncio.run(_chat_with_changes(monkeypatch, change))
    assert ('synthetic memory' in sent) is recalled
    receipt = [event['data'] for event in events if event.get('type') == 'context_receipt']
    assert bool(receipt) is recalled


@pytest.mark.parametrize('kind', ['added', 'edited', 'deleted'])
def test_a_memory_changed_in_another_chat_during_the_search_costs_no_answer(
    recall_database, monkeypatch, tmp_path, kind
):
    path, _ = _configure_blocked_chat_recall(
        monkeypatch, tmp_path, [_entry('stable-id', 'old synthetic memory'), _entry('kept', 'kept synthetic memory')]
    )

    def change(search):
        old = {
            'added': [_entry('stable-id', 'old synthetic memory'), _entry('new', 'new synthetic memory')],
            'edited': [_entry('stable-id', 'new synthetic memory')],
            'deleted': [],
        }[kind]
        path.write_text(json.dumps([*old, _entry('kept', 'kept synthetic memory')]), encoding='utf-8')

    sent, _, searches = asyncio.run(_chat_with_changes(monkeypatch, change))
    assert searches == 2, 'gathered once more with the new state'
    assert 'kept synthetic memory' in sent
    assert ('old synthetic memory' in sent) is (kind == 'added')
    assert ('new synthetic memory' in sent) is (kind != 'deleted')


def test_memories_that_keep_changing_still_get_an_answer_without_the_stale_one(recall_database, monkeypatch, tmp_path):
    path, _ = _configure_blocked_chat_recall(
        monkeypatch, tmp_path, [_entry('kept', 'kept synthetic memory'), _entry('busy', 'version 0')]
    )

    def change(search):
        path.write_text(
            json.dumps([_entry('kept', 'kept synthetic memory'), _entry('busy', f'version {search}')]), encoding='utf-8'
        )

    sent, _, searches = asyncio.run(_chat_with_changes(monkeypatch, change))
    assert searches == 3
    assert 'kept synthetic memory' in sent and 'version' not in sent


def test_a_memory_deleted_after_the_search_is_not_sent(recall_database, monkeypatch, tmp_path):
    """Between the search and the model's start: gathered again, the answer comes without it."""
    path, _ = _configure_blocked_chat_recall(
        monkeypatch, tmp_path, [_entry('gone', 'deleted synthetic memory'), _entry('kept', 'kept synthetic memory')]
    )
    from myai import assistant_turn_prepare as prepare

    start = prepare._start_chat

    def delayed(*args, **kwargs):
        path.write_text(json.dumps([_entry('kept', 'kept synthetic memory')]), encoding='utf-8')
        return start(*args, **kwargs)

    monkeypatch.setattr(prepare, '_start_chat', delayed)
    sent, _, searches = asyncio.run(_chat_with_changes(monkeypatch, lambda search: None))
    assert searches == 2
    assert 'kept synthetic memory' in sent and 'deleted synthetic memory' not in sent


def test_cancelled_chat_recall_worker_finishes_without_chat_or_model(recall_database, monkeypatch, tmp_path):
    import test_assistant_credentials as credentials

    _configure_blocked_chat_recall(monkeypatch, tmp_path, [_entry('live', 'synthetic memory')])
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    signalled = []

    def blocked_rank(query, candidates, *, semantic=False, cancel=None, **kwargs):
        started.set()
        if not release.wait(5):
            raise AssertionError('test did not release the controlled recall worker')
        signalled.append(cancel.is_set())
        finished.set()
        return candidates

    monkeypatch.setattr(memory_recall, 'rank', blocked_rank)
    _assert_no_chat_writes_or_provider_calls(monkeypatch)
    request = credentials.request(
        'alice',
        {
            'provider': 'anthropic',
            'message': 'synthetic question',
            'context': {'memories': True},
        },
    )

    async def scenario():
        task = asyncio.create_task(assistant.chat(request))
        if not await asyncio.to_thread(started.wait, 5):
            await task
            pytest.fail('recall worker did not start')
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        assert await asyncio.to_thread(finished.wait, 5), 'read-only worker did not finish'
        assert signalled == [True]

    try:
        asyncio.run(scenario())
    finally:
        release.set()
    _assert_no_chat_writes_or_provider_calls(monkeypatch)


def test_disconnected_http_request_does_not_start_provider_after_recall(monkeypatch, tmp_path, recall_database):
    import test_assistant_credentials as credentials

    _configure_blocked_chat_recall(monkeypatch, tmp_path, [_entry('live', 'synthetic memory')])
    monkeypatch.setattr(memory_recall, 'rank', lambda query, candidates, **kwargs: candidates)
    _assert_no_chat_writes_or_provider_calls(monkeypatch)
    request = credentials.request(
        'alice',
        {
            'provider': 'anthropic',
            'message': 'synthetic question',
            'context': {'memories': True},
        },
    )

    async def disconnected():
        return True

    request.is_disconnected = disconnected
    with pytest.raises(HTTPException) as error:
        asyncio.run(assistant.chat(request))
    assert error.value.status_code == 499
    _assert_no_chat_writes_or_provider_calls(monkeypatch)


def test_cancelled_memory_tool_search_does_not_grant_found_ids(monkeypatch, tmp_path):
    manager = MemoryManager(str(tmp_path))
    manager.save([_entry('private-id', 'matching synthetic text')])
    monkeypatch.setattr(ai_interaction, '_memory_manager', manager)
    patch_assistant(monkeypatch, '_owner_preferences', lambda owner: {})
    started, release = threading.Event(), threading.Event()
    authority = {'owner': 'alice', 'session_id': 'synthetic', 'active': True, 'read_enabled': True}
    signalled = []

    def blocked_rank(query, candidates, **kwargs):
        started.set()
        assert release.wait(5)
        signalled.append(kwargs['cancel'].is_set())
        return candidates

    monkeypatch.setattr(memory_recall, 'rank', blocked_rank)

    async def scenario():
        token = memory_authority.set(authority)
        try:
            task = asyncio.create_task(ai_interaction.do_manage_memory('search\nsynthetic', 'synthetic', 'alice'))
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
            memory_authority.reset(token)

    asyncio.run(scenario())
    assert signalled == [True]
    assert not authority.get('seen_memory_ids')


def test_vector_cache_and_manifest_match_the_recall_model():
    manifest = json.loads(memory_recall.MANIFEST.read_text(encoding='utf-8'))
    assert manifest['model'] == memory_recall.MODEL and manifest['dimension'] == memory_recall.DIMENSION
    assert memory_vector_cache._DIMENSION == memory_recall.DIMENSION
    assert memory_recall._REQUIRED <= {row['path'] for row in manifest['files']}


def test_setting_level_keeps_its_meaning_and_maps_to_the_model_similarity():
    assert memory_recall.DEFAULT_LEVEL == 0.5
    assert [memory_recall.similarity_threshold(level) for level in (0.0, 0.5, 1.0)] == [0.5, 0.75, 1.0]


def test_meaning_search_falls_back_to_words_until_the_model_is_set_up(monkeypatch):
    monkeypatch.setattr(memory_recall, 'semantic_status', lambda: {'ready': False, 'reason': 'missing'})
    assert memory_recall.semantic_enabled({'myai_memory_semantic': True}) is False
    monkeypatch.setattr(memory_recall, 'semantic_status', lambda: {'ready': True, 'reason': 'ok'})
    assert memory_recall.semantic_enabled({'myai_memory_semantic': True}) is True
    # On by default once set up; only an explicit off keeps word search.
    assert memory_recall.semantic_enabled({}) is True
    assert memory_recall.semantic_enabled({'myai_memory_semantic': False}) is False


def test_memory_tool_uses_word_search_while_the_switched_on_model_is_missing(monkeypatch, tmp_path):
    manager = MemoryManager(str(tmp_path))
    manager.save([_entry('alice-exact', 'search phrase')])
    monkeypatch.setattr(ai_interaction, '_memory_manager', manager)
    monkeypatch.setattr(ai_interaction, '_memory_vector', None)
    patch_assistant(
        monkeypatch, '_owner_preferences', lambda owner: {'memory_enabled': True, 'myai_memory_semantic': True}
    )
    monkeypatch.setattr(memory_recall, 'semantic_status', lambda: {'ready': False, 'reason': 'missing'})

    def unexpected():
        raise AssertionError('the missing model must not be loaded')

    monkeypatch.setattr(memory_recall, '_get_model', unexpected)
    token = memory_authority.set(
        {'owner': 'alice', 'session_id': 'synthetic-session', 'active': True, 'read_enabled': True, 'persona_name': ''}
    )
    try:
        result = asyncio.run(ai_interaction.do_manage_memory('search\nsearch phrase', 'synthetic-session', 'alice'))
    finally:
        memory_authority.reset(token)

    assert result.get('exit_code', 0) == 0, result
    assert 'search phrase' in json.dumps(result, ensure_ascii=False)


def test_a_small_memory_goes_along_whole_and_a_large_one_only_by_meaning(monkeypatch, tmp_path, recall_database):
    # Funktionsprüfung 3.12.: „ins Café … was soll ich bestellen“ scored 0.66 against „nur grüner Tee“,
    # as low as an unrelated question; the saved preference and the wife's name were never used.
    tea = _entry('tea', 'Ich trinke keinen Kaffee, nur grünen Tee.')
    wife = _entry('wife', 'Meine Frau heißt Sabine.')
    foreign = _entry('foreign', 'Bob trinkt Kakao.', owner='bob')
    persona = _entry('persona', 'Nur für die Persona Kapitän.', character='Kapitän')
    old = {**_entry('old', 'Meine Frau heißt Susanne.'), 'superseded_by': 'wife'}
    question = 'Ich gehe mit meiner Frau ins Café. Was soll ich bestellen?'
    # Below the threshold for both memories, like the measured 0.66.
    vectors = {'Wie heißt meine Frau?': (1.0, 0.0), wife['text']: (1.0, 0.0), question: (0.6, -0.8)}
    monkeypatch.setattr(memory_recall, '_get_model', lambda: DeterministicEncoder(vectors))
    _patch_memory_file(monkeypatch, tmp_path, [tea, wife, foreign, persona, old])
    for semantic in (True, False):
        # Also at the strictest level (1.0) the small memory goes along whole.
        context, receipt = assistant._relevant_saved_context(
            'alice', question, memories=True, semantic=semantic, threshold=1.0
        )
        shown = _shown_text(context)
        assert 'nur grünen Tee' in shown and 'Sabine' in shown and len(receipt) == 2
        assert 'Kakao' not in shown and 'Kapitän' not in shown and 'Susanne' not in shown
        # Word search already finds „Frau“; meaning search finds neither. The rest is one list in one message.
        labels = [assistant.SMALL_MEMORY_LABEL in item['content'] for item in context]
        assert labels == ([True] if semantic else [False, True])
        assert context[-1]['metadata'] == {'trusted': True, 'source': assistant.SMALL_MEMORY_LABEL}
    context, _ = assistant._relevant_saved_context('alice', question, memories=True, semantic=True)
    assert len(context) == 1
    assert '- Ich trinke keinen Kaffee, nur grünen Tee.\n- Meine Frau heißt Sabine.' in context[0]['content']
    # A matching memory keeps its own label and comes first; the rest follows as background.
    context, _ = assistant._relevant_saved_context('alice', 'Wie heißt meine Frau?', memories=True, semantic=True)
    assert 'Sabine' in context[0]['content'] and 'relevante Erinnerung' in context[0]['content']
    assert assistant.SMALL_MEMORY_LABEL in context[1]['content'] and 'Tee' in context[1]['content']
    # Above the small size only meaning search decides: no unrelated memory goes along.
    many = [tea, wife] + [_entry(f'f{i}', f'Fakt Nummer {i}') for i in range(assistant.SMALL_MEMORY_COUNT)]
    _patch_memory_file(monkeypatch, tmp_path, many)
    context, receipt = assistant._relevant_saved_context('alice', question, memories=True, semantic=True)
    assert context == [] and receipt == []
    long_text = [tea, _entry('long', 'x' * assistant.SMALL_MEMORY_CHARS)]
    _patch_memory_file(monkeypatch, tmp_path, long_text)
    assert assistant._relevant_saved_context('alice', question, memories=True, semantic=True) == ([], [])
