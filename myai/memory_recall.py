"""Bounded, local ranking of already authorized canonical memories."""

import contextlib
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import threading
import unicodedata
from time import monotonic, sleep
from collections import OrderedDict
from itertools import pairwise

from fastapi import HTTPException
from myai.app.configuration import ROOT, memory_model_directory

MANIFEST = ROOT / "docs/memory-runtime.json"
MODEL_DIR = memory_model_directory()
MODEL = "google/embeddinggemma-2"
DIMENSION = 768
_ONNX_FILE = "model_q4.onnx"
_REQUIRED = {_ONNX_FILE, _ONNX_FILE + "_data", "config.json", "tokenizer.json", "tokenizer_config.json"}
_TOKENIZER_FILE = MODEL_DIR / "tokenizer.json"
# EmbeddingGemma's retrieval prompts; questions and stored memories differ.
_QUERY_PREFIX = "task: search result | query: "
_DOCUMENT_PREFIX = "title: none | text: "
# Model input per text, including BOS/EOS and the prompt. Longer memories are split.
_MAX_MODEL_TOKENS = 256
# The stored setting myai_memory_threshold is a level from 0 to 1, not a raw
# similarity, so it keeps its meaning across models, synced devices and backups:
# 0.5 is the calibrated default. MiniLM used it as its cosine directly.
DEFAULT_LEVEL = 0.5
# EmbeddingGemma 2 cosine for level 0.5. tools/memory_eval found the best F1 at
# 0.776; 0.75 keeps more right memories (85 % instead of 69 %) and in the eval
# brought about 1.7 memories per question and none for general knowledge questions.
_CALIBRATED_SIMILARITY = 0.75
# How far below the threshold the nearest memories still go along, and how many (``near``).
NEAR = 0.05
BEST = 12


def similarity_threshold(level):
    """Map the setting level linearly: 0 -> 0.5, 0.5 -> 0.75, 1 -> 1.0."""
    return _CALIBRATED_SIMILARITY + (level - DEFAULT_LEVEL) * 2 * (1 - _CALIBRATED_SIMILARITY)


_DEFAULT_MAX_CHARS = 12000
_MAX_CONTEXT_MESSAGES = 4
_MAX_CONTEXT_MESSAGE_TOKENS = 40
_LEXICAL_FUNCTION_WORDS = frozenset(
    "ich mir mich wir uns sie ihr ihn ihm mein meine meinen "
    "der die das dem den des ein eine einen einem und was wie wer wann ist sind war waren "
    "bin bist habe hast hat haben kann kannst können muss musst müssen "
    "für fuer zum zur mit beim von auf aus nach vor bei seit über ueber unter zwischen "
    "the and what who where when how why are was were has have had does did can could must "
    "for with from about into over after before".split()
)
_KIND_QUERIES = {
    'arbeitskontakte': 'work_contact',
    'berufliche kontakte': 'work_contact',
    'work contacts': 'work_contact',
    'kollegen': 'work_contact',
    'colleagues': 'work_contact',
    'freunde': 'friend',
    'friends': 'friend',
    'familienmitglieder': 'family',
    'family members': 'family',
    'wünsche': 'wish',
    'wishes': 'wish',
    'ziele': 'goal',
    'goals': 'goal',
    'vorlieben': 'preference',
    'preferences': 'preference',
    'assistentenvorlieben': 'setting',
    'assistant preferences': 'setting',
}
_KIND_QUERY_PREFIX = re.compile(
    r'^(?:(?:wer|was) sind meine |who are my |what are my |(?:zeige |liste )(?:mir )?meine |(?:meine|my) )'
)
_lock = threading.Lock()
_model = None
_tokenizer = None
_vector_lock = threading.Lock()
_vector_cache = OrderedDict()
_CACHE_CHUNKS = 16384
_MAX_CANDIDATES = 16000
_MAX_TEXT_CHARS = 2_000_000
_SEARCH_SECONDS = 110
_SCORE_BATCH = 128
_ENCODE_BATCH = 32
_ERROR = "Lokale Bedeutungssuche ist nicht verfügbar. Bitte Vorbereitung prüfen."
_NAME_WORD = re.compile(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*")


def _manifest(*, verify_hashes):
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if (
        manifest.get("format") != "myai-local-memory-runtime-v2"
        or manifest.get("model") != MODEL
        or manifest.get("dimension") != DIMENSION
    ):
        raise ValueError("Ungültiges Modellmanifest")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise ValueError("Modellliste fehlt")
    names = set()
    base = MODEL_DIR.resolve()
    for item in files:
        name, expected = item["path"], item["sha256"]
        if not isinstance(name, str) or Path(name).name != name or name in names:
            raise ValueError("Ungültiger Modellpfad")
        if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise ValueError("Ungültiger Modellhash")
        path = MODEL_DIR / name
        if path.is_symlink() or path.resolve().parent != base or not path.is_file():
            raise ValueError("Modelldatei fehlt")
        if "bytes" in item and path.stat().st_size != item["bytes"]:
            raise ValueError("Ungültige Modellgröße")
        if verify_hashes:
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    raise ValueError("Ungültiger Modellhash")
        names.add(name)
    if not _REQUIRED <= names:
        raise ValueError("Modelldateien fehlen")
    return manifest


def _android():
    return os.environ.get("MYAI_RUNTIME") == "android"


def semantic_status():
    """Check local preparation without loading weights or accessing the network."""
    try:
        if _android():
            # The APK brings numpy, the native bridge and the model files.
            from myai.app.android_recall import TABLE, library_path

            if importlib.util.find_spec("numpy") is None or library_path() is None or not (MODEL_DIR / TABLE).is_file():
                raise RuntimeError("Lokale Abhängigkeiten fehlen")
        elif any(importlib.util.find_spec(name) is None for name in ("onnxruntime", "numpy", "tokenizers")):
            raise RuntimeError("Lokale Abhängigkeiten fehlen")
        _manifest(verify_hashes=False)
        return {"ready": True, "reason": "Lokale Modelldateien vorhanden"}
    except Exception:
        return {"ready": False, "reason": _ERROR}


class _AndroidEncoder:
    """The same encoder through the native bridge (platforms/android/memory_recall)."""

    def __init__(self, bridge):
        import numpy as np

        self._bridge = bridge
        self._np = np

    def encode(self, texts, query_count=0):
        prompts = [(_QUERY_PREFIX if i < query_count else _DOCUMENT_PREFIX) + text for i, text in enumerate(texts)]
        return self._bridge.embed(prompts, self._np)


_bridge = None


def _android_bridge():
    """One native session serves both tokenizer and encoder; caller holds _lock."""
    global _bridge
    if _bridge is None:
        from myai.app.android_recall import Bridge, library_path

        _bridge = Bridge(
            library_path(),
            MODEL_DIR / _ONNX_FILE,
            _TOKENIZER_FILE,
            threads=min(4, os.cpu_count() or 1),
            max_tokens=_MAX_MODEL_TOKENS,
        )
    return _bridge


class _Encoder:
    """Local EmbeddingGemma 2 text encoder; the ONNX graph pools and normalizes."""

    def __init__(self):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        # Keep onnxruntime's native telemetry off before the first session.
        ort.disable_telemetry_events()
        options = ort.SessionOptions()
        # Up to four cores: the first search embeds every memory once.
        options.intra_op_num_threads = min(4, os.cpu_count() or 1)
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(str(MODEL_DIR / _ONNX_FILE), options, providers=["CPUExecutionProvider"])
        # The multimodal export also takes image, video and audio features; text search passes none.
        self._empty = {
            item.name: np.zeros((0, 512), dtype=np.float32)
            for item in self._session.get_inputs()
            if item.name.endswith("_features")
        }
        self._tokenizer = Tokenizer.from_file(str(_TOKENIZER_FILE))
        self._tokenizer.enable_truncation(_MAX_MODEL_TOKENS)
        self._tokenizer.enable_padding(pad_id=self._tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        self._np = np

    def encode(self, texts, query_count=0):
        """Embed texts; the first query_count are questions, the rest stored memories."""
        prompts = [(_QUERY_PREFIX if i < query_count else _DOCUMENT_PREFIX) + text for i, text in enumerate(texts)]
        encodings = self._tokenizer.encode_batch(prompts)
        feed = {
            "input_ids": self._np.array([e.ids for e in encodings], dtype=self._np.int64),
            "attention_mask": self._np.array([e.attention_mask for e in encodings], dtype=self._np.int64),
            **self._empty,
        }
        return self._session.run(["sentence_embedding"], feed)[0].astype(self._np.float32)


def semantic_enabled(prefs):
    """Meaning search unless switched off, and only when the current model is set up.

    On by default since M3: on invented data it finds 85 % of the right
    memories against 44 % for word search (tools/context_eval/memories.py).

    After a model change the new files may still be missing; then recall falls
    back to word search instead of failing every chat turn. The settings page
    shows that the model needs setting up.
    """
    return prefs.get("myai_memory_semantic", True) is True and semantic_status()["ready"]


def _get_model():
    global _model
    with _lock:
        if _model is None:
            _manifest(verify_hashes=True)
            model = _AndroidEncoder(_android_bridge()) if _android() else _Encoder()
            if model.encode(["Test"]).shape != (1, DIMENSION):
                raise ValueError("Ungültige Modelldimension")
            _model = model
        return _model


def _get_tokenizer():
    """Load the exact local tokenizer pinned with the embedding model."""
    global _tokenizer
    with _lock:
        if _tokenizer is None:
            _manifest(verify_hashes=True)
            if _android():
                _tokenizer = _android_bridge()
            else:
                from tokenizers import Tokenizer

                _tokenizer = Tokenizer.from_file(str(_TOKENIZER_FILE))
                _tokenizer.no_truncation()
        return _tokenizer


def _content_token_limit(tokenizer):
    # The model input also holds BOS/EOS and the longer of the two prompts.
    specials = len(tokenizer.encode("", add_special_tokens=True).ids)
    prompt = max(len(_token_ids(prefix, tokenizer)) for prefix in (_QUERY_PREFIX, _DOCUMENT_PREFIX))
    # A decoded chunk can tokenize a few tokens longer again; keep a margin.
    return max(1, _MAX_MODEL_TOKENS - specials - prompt - 4)


def _token_ids(text, tokenizer):
    return tokenizer.encode(text, add_special_tokens=False).ids


def _decode(tokenizer, token_ids):
    return tokenizer.decode(token_ids, skip_special_tokens=True).strip()


def _bounded_text(text, tokenizer, limit):
    ids = _token_ids(text, tokenizer)
    if len(ids) <= limit:
        return text
    return _decode(tokenizer, ids[:limit])


def _memory_chunks(text, tokenizer, limit):
    ids = _token_ids(text, tokenizer)
    if len(ids) <= limit:
        return [text]
    return [_decode(tokenizer, ids[start : start + limit]) for start in range(0, len(ids), limit)]


_ELLIPTICAL_START = re.compile(
    r"^(?:und|aber|warum|wieso|weshalb|"
    r"kannst du das|kannst du sie|kannst du ihn|mehr dazu|und dann|"
    r"nein|doch|stattdessen|eigentlich|korrektur|nicht ganz|"
    r"and|but|why|what about|can you explain|tell me more|"
    r"no[, ]|actually|instead|correction)\b",
    re.IGNORECASE,
)
_ELLIPTICAL_REFERENCE = re.compile(
    r"\b(?:das|dazu|darüber|damit|davon|daran|darauf|dabei|"
    r"ihn|ihnen|ihm|sie|er|es|diese[rs]?|diesem|dieser|this|that|it|them|those)\b",
    re.IGNORECASE,
)
_TOPIC_RESET = re.compile(
    r"^(?:neues? thema|anderes thema|themenwechsel|vergiss das|"
    r"wechseln wir das thema|new topic|different topic|change topic)\b",
    re.IGNORECASE,
)


def _is_elliptical(query):
    words = re.findall(r"\w+", query)
    reference = bool(_ELLIPTICAL_REFERENCE.search(query))
    start = bool(_ELLIPTICAL_START.match(query.strip()))
    if len(words) > 3 and re.match(r'^(?:warum|wieso|weshalb|why)\b', query.strip(), re.I) and not reference:
        start = False
    short_followup = query.strip().casefold().rstrip('?!., ') in {
        'wann',
        'wo',
        'wie',
        'warum',
        'wieso',
        'weshalb',
        'weiter',
        'mehr',
        'genauer',
        'morgen auch',
        'heute auch',
        'was meinst du',
        'was noch',
        'how',
        'when',
        'where',
    }
    return not _TOPIC_RESET.match(query.strip()) and (short_followup or start or reference)


def _context_query(query, history, tokenizer, token_limit):
    """Add only a short recent exchange to an elliptical follow-up query."""
    if not isinstance(history, (list, tuple)) or not _is_elliptical(query):
        return None
    messages = []
    for item in history:
        if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
            continue
        content = item.get("content")
        if not isinstance(content, str) or not content.strip():
            continue
        messages.append((item["role"], content.strip()))
    if not any(role == "user" for role, _ in messages[-_MAX_CONTEXT_MESSAGES:]):
        return None

    # Keep the current question first and give each prior turn a small fixed
    # allowance. Older topics and long assistant replies cannot crowd it out.
    limit = _content_token_limit(tokenizer)
    current = _bounded_text(query.strip(), tokenizer, min(limit, token_limit))
    parts = [f"Aktuelle Frage: {current}"]
    remaining = max(0, min(limit, token_limit) - len(_token_ids(" ".join(parts), tokenizer)))
    for role, content in reversed(messages[-_MAX_CONTEXT_MESSAGES:]):
        if remaining <= 0:
            break
        allowance = min(_MAX_CONTEXT_MESSAGE_TOKENS, remaining)
        snippet = _bounded_text(content, tokenizer, allowance)
        if not snippet:
            continue
        label = "Nutzer" if role == "user" else "MyAI"
        part = f"{label}: {snippet}"
        # Labels and joining punctuation consume model tokens too. Recheck the
        # complete string and trim this message if needed.
        candidate = " ".join([*parts, part])
        ids = _token_ids(candidate, tokenizer)
        while len(ids) > min(limit, token_limit) and allowance > 0:
            allowance -= 1
            snippet = _bounded_text(content, tokenizer, allowance)
            part = f"{label}: {snippet}"
            candidate = " ".join([*parts, part])
            ids = _token_ids(candidate, tokenizer)
        if allowance <= 0 or not snippet:
            continue
        parts.append(part)
        remaining = min(limit, token_limit) - len(ids)
    contextual = " ".join(parts)
    return contextual if len(_token_ids(contextual, tokenizer)) > len(_token_ids(current, tokenizer)) else None


def _validate_options(threshold, max_chars):
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not math.isfinite(threshold)
        or threshold < -1
        or threshold > 1
    ):
        raise HTTPException(422, "Ungültige Ähnlichkeitsschwelle")
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 0 <= max_chars <= 40000:
        raise HTTPException(422, "Ungültiges Zeichenbudget für Erinnerungen")


def _fit_char_budget(entries, max_chars):
    result = []
    used = 0
    for entry in entries:
        text = entry["text"]
        if len(text) > max_chars - used:
            continue
        result.append(entry)
        used += len(text)
    return result


def _contact_phrase_match(phrases, entry):
    if not phrases:
        return False
    return any((first.casefold(), last.casefold()) in phrases for first, last in _contact_names(entry))


def _contact_names(entry):
    if entry.get('category') == 'contact' or entry.get('kind') in ('friend', 'family', 'work_contact'):
        yield from (
            (first, last) for first, last in _contact_pairs(entry['text']) if first[0].isupper() and last[0].isupper()
        )


def contacts_named(query, candidates):
    """The saved people whose first name stands in the question: the model sees all of the same name and
    decides from the chat who is meant, or asks."""
    terms = {match.group().casefold() for match in _NAME_WORD.finditer(query)} - _LEXICAL_FUNCTION_WORDS
    return [
        entry
        for entry in candidates
        if not entry.get('superseded_by') and any(first.casefold() in terms for first, _ in _contact_names(entry))
    ]


def _contact_pairs(text):
    text = unicodedata.normalize('NFC', text).replace('’', "'").replace('‑', '-')
    return (
        (first.group(), last.group())
        for first, last in pairwise(_NAME_WORD.finditer(text))
        if text[first.end() : last.start()].isspace()
    )


def _contact_phrases(query):
    return {
        pair
        for pair in _contact_pairs(query.casefold())
        if all(len(word) >= 2 and word not in _LEXICAL_FUNCTION_WORDS for word in pair)
    }


def _terms(text):
    # Keep negations such as "nicht" and "not" searchable.
    return {word.casefold() for word in re.findall(r"\w+", text) if len(word) >= 3} - _LEXICAL_FUNCTION_WORDS


def _lexical(query, candidates):
    from myai.engine.memory import get_text_similarity

    terms = _terms(query)
    phrases = _contact_phrases(query)
    identity = bool(re.search(r"\b(?:wer bin ich|wie hei(?:ß|ss)e ich|who am i|what is my name)\b", query, re.I))
    scored = []
    for entry in candidates:
        text = entry["text"]
        overlap = terms & {word.casefold() for word in re.findall(r"\w+", text) if len(word) >= 3}
        identity_match = identity and bool(re.search(r"\b(?:name|hei(?:ß|ss)e|called)\b", text, re.I))
        exact_contact = _contact_phrase_match(phrases, entry)
        if overlap or identity_match or exact_contact:
            scored.append(((identity_match, exact_contact, len(overlap), get_text_similarity(query, text)), entry))
    return [entry for _, entry in sorted(scored, key=lambda value: value[0], reverse=True)]


def _check_search(deadline, cancel):
    # Native tokenizer and encoder calls finish their current work before
    # they return control to Python for the next check.
    if cancel is not None and cancel.is_set():
        raise HTTPException(499, "Auftrag wurde abgebrochen.")
    if monotonic() >= deadline:
        raise HTTPException(504, "Die lokale Bedeutungssuche braucht zu lange. Bitte versuche es erneut.")


def _encode(model, texts, np, deadline, cancel, query_count=0):
    if not texts:
        return np.empty((0, DIMENSION), dtype=np.float32)
    parts = []
    for start in range(0, len(texts), _ENCODE_BATCH):
        _check_search(deadline, cancel)
        batch = texts[start : start + _ENCODE_BATCH]
        vectors = model.encode(batch, max(0, min(len(batch), query_count - start)))
        if vectors.shape != (len(batch), DIMENSION) or not np.isfinite(vectors).all():
            raise ValueError('Ungültige Modellantwort')
        parts.append(vectors)
    return parts[0] if len(parts) == 1 else np.concatenate(parts)


def _remember_vectors(updated):
    if updated:
        with _vector_lock:
            _vector_cache.update(updated)
            chunks = sum(len(value) for value in _vector_cache.values())
            while chunks > _CACHE_CHUNKS:
                chunks -= len(_vector_cache.popitem(last=False)[1])


def _recall_vectors(model, queries, candidates, keys, tokenizer, token_limit, np, deadline, cancel, stored):
    cached = {}
    with _vector_lock:
        for key in keys:
            if key in _vector_cache:
                cached[key] = _vector_cache[key]
                _vector_cache.move_to_end(key)
    if stored is not None:
        restored = {key: stored[key[1]].copy() for key in keys if key not in cached and key[1] in stored}
        _remember_vectors(restored)
        cached.update(restored)
    missing = {}
    inputs = list(queries)
    for key, entry in zip(keys, candidates):
        if key in cached or key in missing:
            continue
        start = len(inputs)
        inputs.extend(_memory_chunks(entry['text'], tokenizer, token_limit))
        missing[key] = slice(start, len(inputs))
    encoded = _encode(model, inputs, np, deadline, cancel, len(queries))
    updated = {key: encoded[positions].astype(np.float32, copy=True) for key, positions in missing.items()}
    _remember_vectors(updated)
    cached.update(updated)
    return encoded[: len(queries)], [cached[key] for key in keys]


def embed(queries, texts, *, cancel=None, seconds=_SEARCH_SECONDS):
    """Vectors of the local model for another part of MyAI (Literaturrecherche): (questions, texts).

    Nothing is cached or stored; a text longer than the model reads is cut. Raises when
    the model is not set up, when ``cancel`` is set or after ``seconds``.
    """
    import numpy as np

    model, tokenizer = _get_model(), _get_tokenizer()
    limit = _content_token_limit(tokenizer)
    bounded = [_bounded_text(text, tokenizer, limit) for text in (*queries, *texts)]
    encoded = _encode(model, bounded, np, monotonic() + seconds, cancel, len(queries))
    return encoded[: len(queries)], encoded[len(queries) :]


def _cache_model_id(token_limit):
    """Disk vectors are valid only for this model, chunk length and (Android) tokenizer table."""
    table = b''
    if _android():
        from myai.app.android_recall import TABLE

        table = b'\0' + hashlib.sha256((MODEL_DIR / TABLE).read_bytes()).digest()
    return hashlib.sha256(MANIFEST.read_bytes() + b'\0' + str(token_limit).encode() + table).digest()


def rank(
    query,
    candidates,
    semantic=False,
    *,
    threshold=DEFAULT_LEVEL,
    max_chars=_DEFAULT_MAX_CHARS,
    history=None,
    cancel=None,
    cache_snapshot=None,
    near=None,
):
    """Return canonical entries; caller must filter owner and persona first.

    ``near``: a list that receives the next ones, a little (NEAR) below the threshold, up to BEST in all. „Was soll
    ich heute kochen?“ is nearest to „Ist Vegetarier“, yet below it.
    """
    _validate_options(threshold, max_chars)
    cutoff = similarity_threshold(threshold)
    if not isinstance(query, str):
        raise HTTPException(422, "Ungültige Suchfrage")
    candidates = [entry for entry in candidates if not entry.get('superseded_by')]
    kind = _KIND_QUERIES.get(_KIND_QUERY_PREFIX.sub('', query.casefold().strip().rstrip('.!?').strip()))
    if kind:
        typed = [entry for entry in candidates if entry.get('kind') == kind]
        if typed:
            return _fit_char_budget(typed, max_chars)
    if not semantic:
        lexical_query = query
        if isinstance(history, (list, tuple)) and _is_elliptical(query):
            recent = [
                item['content']
                for item in history
                if isinstance(item, dict)
                and item.get('role') in {'user', 'assistant'}
                and isinstance(item.get('content'), str)
            ]
            lexical_query += '\n' + '\n'.join(text[:500] for text in recent[-2:])
        return _fit_char_budget(_lexical(lexical_query, candidates), max_chars)
    if not candidates or max_chars == 0:
        return []
    if (
        len(candidates) > _MAX_CANDIDATES
        or any(len(m['text']) > 10000 for m in candidates)
        or sum(len(m['text']) for m in candidates) > _MAX_TEXT_CHARS
    ):
        raise HTTPException(413, "Zu viele oder zu große Erinnerungen für die lokale Bedeutungssuche")
    deadline = monotonic() + _SEARCH_SECONDS
    pending_store = {}
    try:
        import numpy as np

        _check_search(deadline, cancel)
        tokenizer = _get_tokenizer()
        token_limit = _content_token_limit(tokenizer)
        current_query = _bounded_text(query, tokenizer, token_limit)
        contextual_query = _context_query(query, history, tokenizer, token_limit)
        queries = [current_query]
        if contextual_query:
            queries.append(contextual_query)
        _check_search(deadline, cancel)
        model = _get_model()
        from myai.app.memory_vector_cache import entry_digest

        keys = [
            (model, entry_digest(entry.get('owner'), entry.get('character'), entry['text'])) for entry in candidates
        ]
        stored = model_id = None
        if cache_snapshot is not None:
            from myai.app import memory_vector_cache

            try:
                model_id = _cache_model_id(token_limit)
            except OSError:
                cache_snapshot = None
            if cache_snapshot is not None:
                stored = memory_vector_cache.load(cache_snapshot, model_id, np)
        matches = []
        phrases = _contact_phrases(query)
        terms = _terms(query)
        query_vectors = None
        for start in range(0, len(candidates), _SCORE_BATCH):
            _check_search(deadline, cancel)
            batch = candidates[start : start + _SCORE_BATCH]
            encoded_queries, memory_vectors = _recall_vectors(
                model,
                queries if start == 0 else (),
                batch,
                keys[start : start + len(batch)],
                tokenizer,
                token_limit,
                np,
                deadline,
                cancel,
                stored,
            )
            if start == 0:
                query_vectors = encoded_queries.T
            if cache_snapshot is not None:
                # Anything not yet on disk is stored, also vectors that only
                # the process cache still held.
                pending_store.update(
                    (key[1], vectors)
                    for key, vectors in zip(keys[start : start + len(batch)], memory_vectors)
                    if stored is None or key[1] not in stored
                )
            for entry, vectors in zip(batch, memory_vectors):
                score = float((vectors @ query_vectors).max())
                # A literal full name in a contact is direct evidence that
                # the semantic similarity score can miss.
                exact_contact = _contact_phrase_match(phrases, entry)
                # A memory holding every content word of the question, such as
                # the single search word "Sternapfel", is a hit the cosine of a
                # short keyword can miss.
                literal = bool(terms) and terms <= _terms(entry["text"])
                if exact_contact or literal or score >= cutoff - (0 if near is None else NEAR):
                    matches.append((exact_contact, literal, score, entry))
        _check_search(deadline, cancel)
        if pending_store:
            memory_vector_cache.store(cache_snapshot, model_id, pending_store, np)
            pending_store = {}
            _check_search(deadline, cancel)
        matches.sort(key=lambda match: match[:3], reverse=True)
        sure = sum(exact or literal or score >= cutoff for exact, literal, score, _ in matches)
        found = _fit_char_budget((entry for *_, entry in matches[:sure]), max_chars)
        if near is not None:
            room = max_chars - sum(len(entry['text']) for entry in found)
            near += _fit_char_budget((entry for *_, entry in matches[sure:BEST]), room)
        return found
    except HTTPException as error:
        if error.status_code == 504 and pending_store:
            # A search that ran out of time keeps the vectors it finished.
            with contextlib.suppress(Exception):
                memory_vector_cache.store(cache_snapshot, model_id, pending_store, np)
        raise
    except Exception:
        raise HTTPException(503, _ERROR) from None


# Background precompute: after a memory change, encode new memories of owners
# with meaning search on, so the next question does not wait for them.
_PRECOMPUTE_DELAY = 1.0
# Encoded vectors are written at most this often and at the end of a pass;
# every write re-encrypts the whole cache while memory saves wait.
_PRECOMPUTE_STORE_SECONDS = 30.0
_precompute_lock = threading.Lock()
_precompute_owners = set()
_precompute_wake = threading.Event()
_precompute_thread = None


def precompute(owner, *, now=True):
    """Encode this owner's memories in the background after every change.

    With now=True (meaning search switched on) the existing memories are
    encoded at once; a chat turn only registers the owner, its own search
    encodes what is missing.
    """
    global _precompute_thread
    from myai.app import memory_vector_cache

    memory_vector_cache.on_write(_precompute_wake.set)
    with _precompute_lock:
        _precompute_owners.add(owner or '')
        if _precompute_thread is None or not _precompute_thread.is_alive():
            _precompute_thread = threading.Thread(target=_precompute_loop, name='myai-memory-precompute', daemon=True)
            _precompute_thread.start()
    if now:
        _precompute_wake.set()


def prepare(owner):
    """MyAI was opened: load the model and encode what is missing now, so the first question does not wait for it.

    Once per start; on the phone only the question itself does it (battery, memory).
    """
    if _android():
        return
    with _precompute_lock:
        if (owner or '') in _precompute_owners:
            return
    precompute(owner)


def stop_precompute(owner):
    with _precompute_lock:
        _precompute_owners.discard(owner or '')


def _precompute_loop():
    while True:
        _precompute_wake.wait()
        # Several saves in a row are encoded together.
        sleep(_PRECOMPUTE_DELAY)
        _precompute_wake.clear()
        try:
            _precompute_once()
        except Exception:
            # The next search encodes what is still missing.
            pass


def _active_owners():
    """Registered owners whose saved setting still has meaning search on.

    The setting can also change through device sync or a restore, which do not
    call stop_precompute.
    """
    from myai.assistant import _owner_preferences

    with _precompute_lock:
        owners = set(_precompute_owners)
    return {owner for owner in owners if semantic_enabled(_owner_preferences(owner))}


def _precompute_once():
    from myai.base.atomic_io import read_json_bytes
    from myai.app import memory_vector_cache
    from myai.engine.constants import MEMORY_FILE

    owners = _active_owners()
    if not owners:
        return
    snapshot = memory_vector_cache.snapshot(MEMORY_FILE)
    if snapshot is None:
        return
    import numpy as np

    entries = json.loads(read_json_bytes(MEMORY_FILE))
    if not isinstance(entries, list):
        return
    candidates = [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and (entry.get('owner') or '') in owners
        and isinstance(entry.get('text'), str)
        and not entry.get('superseded_by')
    ]
    # The same limits as a search; beyond them a search refuses anyway.
    if (
        not candidates
        or len(candidates) > _MAX_CANDIDATES
        or any(len(entry['text']) > 10000 for entry in candidates)
        or sum(len(entry['text']) for entry in candidates) > _MAX_TEXT_CHARS
    ):
        return
    tokenizer = _get_tokenizer()
    token_limit = _content_token_limit(tokenizer)
    model = _get_model()
    model_id = _cache_model_id(token_limit)
    stored = memory_vector_cache.load(snapshot, model_id, np) or {}
    chunks = sum(len(vectors) for vectors in stored.values())
    keys = [
        (model, memory_vector_cache.entry_digest(e.get('owner'), e.get('character'), e['text'])) for e in candidates
    ]
    missing = [(key, entry) for key, entry in zip(keys, candidates) if key[1] not in stored]
    owner_of = {key[1]: entry.get('owner') or '' for key, entry in missing}
    pending = {}
    last_store = monotonic()
    try:
        for start in range(0, len(missing), _SCORE_BATCH):
            # A new save restarts the pass with the new file, and so does a
            # changed set of owners.
            if _precompute_wake.is_set():
                return
            if _active_owners() != owners:
                _precompute_wake.set()
                return
            batch = missing[start : start + _SCORE_BATCH]
            batch_keys = [key for key, _ in batch]
            _, vectors = _recall_vectors(
                model, (), [e for _, e in batch], batch_keys, tokenizer, token_limit, np, monotonic() + 3600, None, None
            )
            chunks += sum(len(v) for v in vectors)
            if chunks > memory_vector_cache.MAX_CHUNKS:
                return  # the cache cannot hold more; searches keep them in memory
            pending.update((key[1], v) for key, v in zip(batch_keys, vectors))
            if monotonic() - last_store >= _PRECOMPUTE_STORE_SECONDS:
                memory_vector_cache.store(snapshot, model_id, pending, np)
                pending, last_store = {}, monotonic()
    finally:
        # Nothing is kept for an owner who switched meaning search off meanwhile.
        active = _active_owners() if pending else set()
        pending = {digest: v for digest, v in pending.items() if owner_of[digest] in active}
        if pending:
            memory_vector_cache.store(snapshot, model_id, pending, np)
