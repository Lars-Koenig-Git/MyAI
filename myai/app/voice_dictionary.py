"""Eigenes Wörterbuch: Namen und Fachwörter, die die lokale Spracherkennung richtig schreiben soll.

Es gehört einer Person (Einstellungen dieser Person auf diesem Gerät), hat höchstens 100 Einträge und geht
nur als kurzer Hinweis an die lokale Erkennung (`voice.transcribe`). In Chat, Modelle, Protokolle oder
Abgleich gelangt es nicht.
"""

import unicodedata

from myai.app.voice_process import MAX_PROMPT_CHARS, valid_prompt

PREFERENCE = 'myai_voice_dictionary'
MAX_TERMS = 100
MAX_TERM_CHARS = 40


def clean_term(value):
    """One entry as the person sees it: single line, no control characters, 1 to 40 characters."""
    if not isinstance(value, str):
        raise ValueError('Ein Wort im Wörterbuch ist kein Text.')
    term = ' '.join(unicodedata.normalize('NFC', value).split())
    if not term:
        raise ValueError('Ein Wort im Wörterbuch ist leer.')
    if len(term) > MAX_TERM_CHARS:
        raise ValueError(f'„{term[:12]}…“ ist zu lang (höchstens {MAX_TERM_CHARS} Zeichen).')
    if not term.isprintable():
        raise ValueError('Sonderzeichen ohne Anzeige sind im Wörterbuch nicht erlaubt.')
    return term


def clean_terms(values):
    """The whole list: every entry valid, doubles (any case) dropped, at most 100."""
    if not isinstance(values, list):
        raise ValueError('Das Wörterbuch ist keine Liste.')
    terms, seen = [], set()
    for value in values:
        term = clean_term(value)
        if term.casefold() not in seen:
            seen.add(term.casefold())
            terms.append(term)
    if len(terms) > MAX_TERMS:
        raise ValueError(f'Das Wörterbuch hat Platz für höchstens {MAX_TERMS} Wörter.')
    return terms


def hint(terms):
    """The words as one recognition hint, and how many of them fit into it.

    Whisper reads only the end of a long hint, so the words are taken from the top of the list
    until the safe length is reached.
    """
    chosen, length = [], 1
    for term in terms:
        length += len(term) + 2
        if length > MAX_PROMPT_CHARS:
            break
        chosen.append(term)
    text = ', '.join(chosen) + '.' if chosen else ''
    return (text, len(chosen)) if valid_prompt(text) else ('', 0)


def terms(owner):
    """The stored list of this person; anything invalid in the file is left out, never passed on."""
    from myai.assistant import _owner_preferences

    raw = _owner_preferences(owner).get(PREFERENCE)
    kept = []
    for value in raw if isinstance(raw, list) else []:
        try:
            kept.append(clean_term(value))
        except ValueError:
            continue
    try:
        return clean_terms(kept[:MAX_TERMS])
    except ValueError:
        return []


def prompt(owner):
    return hint(terms(owner))[0]


def status(owner):
    words = terms(owner)
    return {'terms': words, 'max_terms': MAX_TERMS, 'max_term_chars': MAX_TERM_CHARS, 'used': hint(words)[1]}


def save(owner, body):
    """{"terms": [...]} replaces the whole list (add, remove and edit are all one save)."""
    from myai.api.prefs_routes import _update_for_user
    from myai.assistant import _lock

    if not isinstance(body, dict) or set(body) != {'terms'}:
        raise ValueError('Bitte eine Liste von Wörtern senden.')
    words = clean_terms(body['terms'])

    def update(prefs):
        if words:
            prefs[PREFERENCE] = words
        else:
            prefs.pop(PREFERENCE, None)

    with _lock:
        _update_for_user(owner, update, inherit_legacy=False)
    return status(owner)
