"""Conversation-aware local recall tests with synthetic embeddings only."""

import numpy as np
import pytest
from fastapi import HTTPException
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace
from tokenizers.trainers import WordLevelTrainer

import test_assistant_credentials  # synthetic environment and repository import path
from myai import memory_recall


LONG_MEMORY = 'synthetischer langer Erinnerungstext über eine erfundene Reise. ' * 90


class FakeEncoder:
    def __init__(self, vectors=None):
        self.vectors = vectors or {}
        self.calls = []

    def encode(self, texts, query_count=0):
        self.calls.append(list(texts))
        result = np.zeros((len(texts), memory_recall.DIMENSION), dtype=np.float32)
        for index, text in enumerate(texts):
            pair = self.vectors.get(text, (1.0, 0.0))
            result[index, :2] = pair
        return result


def entry(memory_id, text):
    return {"id": memory_id, "text": text, "owner": "synthetic-owner"}


@pytest.fixture(autouse=True, params=['synthetic', 'installed'])
def tokenizer(request, monkeypatch):
    """A small word tokenizer everywhere, and the model's own one where its files are installed."""
    if request.param == 'installed':
        try:
            return memory_recall._get_tokenizer()
        except (OSError, ValueError):
            pytest.skip('local memory model not installed (tools/prepare_memory_runtime.py)')
    words = Tokenizer(WordLevel(unk_token='[UNK]'))
    words.pre_tokenizer = Whitespace()
    words.train_from_iterator([LONG_MEMORY], WordLevelTrainer(special_tokens=['[UNK]']))
    monkeypatch.setattr(memory_recall, '_get_tokenizer', lambda: words)
    return words


def test_elliptical_followup_uses_only_two_recent_user_assistant_pairs(monkeypatch, tokenizer):
    encoder = FakeEncoder()
    monkeypatch.setattr(memory_recall, "_get_model", lambda: encoder)
    history = [
        {"role": "user", "content": "Altes Thema, bitte nicht mehr heranziehen."},
        {"role": "assistant", "content": "Das war die frühere Unterhaltung."},
        {"role": "user", "content": "Welches Frühstücksgetränk mag ich?"},
        {"role": "assistant", "content": "Du trinkst morgens meistens grünen Tee."},
        {"role": "user", "content": "Das ist richtig."},
        {"role": "assistant", "content": "Gut, ich habe es verstanden."},
        {"role": "tool", "content": "Tooltext darf nicht in die Suchfrage."},
    ]

    memory_recall.rank("Und warum?", [entry("tea", "Ich trinke morgens grünen Tee.")], semantic=True, history=history)

    assert len(encoder.calls) == 1
    assert encoder.calls[0][0] == "Und warum?"
    context_query = encoder.calls[0][1]
    assert "Aktuelle Frage: Und warum?" in context_query
    assert "Welches Frühstücksgetränk mag ich?" in context_query
    assert "Du trinkst morgens meistens grünen Tee." in context_query
    assert "Altes Thema" not in context_query
    assert "Tooltext" not in context_query
    assert all(
        len(tokenizer.encode(prefix + text).ids) <= memory_recall._MAX_MODEL_TOKENS
        for text in encoder.calls[0]
        for prefix in (memory_recall._QUERY_PREFIX, memory_recall._DOCUMENT_PREFIX)
    )


@pytest.mark.parametrize(
    "query",
    [
        "Neues Thema: Welche Musik passt zum Joggen?",
        "Welche Musik passt zum Joggen, wenn ich morgens laufe?",
        "Welche Musik?",
        "Wie funktioniert Kernfusion?",
        "Warum regnet Wasser vom Himmel?",
    ],
)
def test_new_topic_or_full_question_does_not_mix_old_chat_topics(monkeypatch, query):
    encoder = FakeEncoder()
    monkeypatch.setattr(memory_recall, "_get_model", lambda: encoder)
    history = [
        {"role": "user", "content": "Ich mag grünen Tee zum Frühstück."},
        {"role": "assistant", "content": "Dann passt grüner Tee gut."},
    ]

    memory_recall.rank(query, [entry("tea", "Ich trinke grünen Tee.")], semantic=True, history=history)

    assert encoder.calls[0][0] == query
    assert len(encoder.calls[0]) == 2


def test_short_correction_keeps_the_recent_exchange_for_recall(monkeypatch):
    encoder = FakeEncoder()
    monkeypatch.setattr(memory_recall, "_get_model", lambda: encoder)
    query = "Nein, nächsten Freitag."
    history = [
        {"role": "user", "content": "Wann soll ich Alex anrufen?"},
        {"role": "assistant", "content": "Diesen Freitag um 10 Uhr."},
    ]

    memory_recall.rank(query, [entry("call", "Alex am Freitag anrufen.")], semantic=True, history=history)

    assert encoder.calls[0][0] == query
    assert "Diesen Freitag um 10 Uhr" in encoder.calls[0][1]
    assert "Aktuelle Frage: Nein, nächsten Freitag." in encoder.calls[0][1]


def test_long_memory_is_embedded_as_model_sized_chunks_and_returns_canonical_entry(monkeypatch, tokenizer):
    encoder = FakeEncoder()
    monkeypatch.setattr(memory_recall, "_get_model", lambda: encoder)
    original = entry("long", LONG_MEMORY)

    result = memory_recall.rank("Erzähl mir von der Reise", [original], semantic=True)

    assert result == [original]
    assert len(encoder.calls[0]) > 2
    assert all(
        len(tokenizer.encode(prefix + text).ids) <= memory_recall._MAX_MODEL_TOKENS
        for text in encoder.calls[0]
        for prefix in (memory_recall._QUERY_PREFIX, memory_recall._DOCUMENT_PREFIX)
    )


def test_returns_more_than_ten_matches_with_threshold_and_shared_text_budget(monkeypatch):
    encoder = FakeEncoder({"query": (1.0, 0.0)})
    monkeypatch.setattr(memory_recall, "_get_model", lambda: encoder)
    matches = [entry(str(index), f"passende synthetische Erinnerung {index}") for index in range(14)]
    boundary = entry("boundary", "Grenzfall")
    unrelated = entry("unrelated", "Nicht passend")
    encoder.vectors.update({item["text"]: (0.8, 0.6) for item in matches})
    below = memory_recall.similarity_threshold(memory_recall.DEFAULT_LEVEL) - 0.01
    encoder.vectors[boundary["text"]] = (below, float(np.sqrt(1 - below**2)))
    encoder.vectors[unrelated["text"]] = (0.0, 1.0)

    full = memory_recall.rank("query", [*matches, boundary, unrelated], semantic=True)
    assert full == matches
    assert len(full) == 14

    budget = sum(len(item["text"]) for item in matches[:11])
    limited = memory_recall.rank("query", [*matches, boundary, unrelated], semantic=True, max_chars=budget)
    assert limited == matches[:11]
    assert sum(len(item["text"]) for item in limited) <= budget

    lower_threshold = memory_recall.rank("query", [*matches, boundary, unrelated], semantic=True, threshold=0.4)
    assert lower_threshold == [*matches, boundary]


def test_max_chars_applies_to_lexical_results_and_options_are_validated():
    entries = [entry(str(index), f"Tee am Morgen, Eintrag {index}") for index in range(13)]
    found = memory_recall.rank("Tee am Morgen", entries, semantic=False, max_chars=len(entries[0]["text"]) * 3)
    assert len(found) == 3
    assert found == entries[:3]
    with pytest.raises(HTTPException) as invalid_threshold:
        memory_recall.rank("query", [], semantic=True, threshold=float("nan"))
    assert invalid_threshold.value.status_code == 422
    with pytest.raises(HTTPException) as invalid_budget:
        memory_recall.rank("query", [], semantic=True, max_chars=40001)
    assert invalid_budget.value.status_code == 422
