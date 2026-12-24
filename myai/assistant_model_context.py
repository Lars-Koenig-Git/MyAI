"""What the model gets to see of a chat: its history, selected items, saved memories and skills; and the
routes of the context window and the compaction of a chat.
"""

import hashlib
import asyncio
import json
from pathlib import Path
import re
from datetime import timezone
from threading import Event

from fastapi import HTTPException, Request

from myai.base.database import SessionLocal, Session, ChatMessage, Note, CalendarCal, CalendarEvent
from myai import phone_model
from myai.memory_recall import DEFAULT_LEVEL

from myai.assistant_base import router, _lock, _active_sessions, _owner, _owner_preferences
from myai.assistant_providers import _PROVIDER_SPECS, PROVIDERS, _request_model


def _utc(value):
    """Stored times are naive UTC; say so, or browsers read them as local time."""
    return value.replace(tzinfo=timezone.utc).isoformat() if value else None


def _message_dict(row, include_metadata):
    item = {'role': row.role, 'content': row.content}
    if include_metadata:
        item['id'] = row.id
        item['timestamp'] = _utc(row.timestamp)
        if row.meta_data:
            try:
                item['metadata'] = json.loads(row.meta_data)
            except (ValueError, TypeError):
                pass
    return item


def shown_metadata(metadata):
    """The metadata of an answer as the browser gets it: what the saved steps keep for the next questions of the model
    (``kept_steps.FIELDS``) stays out."""
    from myai.engine.kept_steps import FIELDS

    events = metadata.get('tool_events') if isinstance(metadata, dict) else None
    if not isinstance(events, list):
        return metadata
    kept = [
        {key: value for key, value in event.items() if key not in FIELDS} if isinstance(event, dict) else event
        for event in events
    ]
    return {**metadata, 'tool_events': kept}


def _research_model_context(message):
    metadata = message.get('metadata')
    if message['role'] != 'assistant' or not isinstance(metadata, dict):
        return None
    from myai.engine.prompt_security import untrusted_context_message

    if metadata.get('research') is True:
        return untrusted_context_message('gespeicherter Recherchebericht', message['content'])
    events = metadata.get('tool_events')
    if any(
        isinstance(event, dict)
        and isinstance(event.get('chat_cards'), dict)
        and event['chat_cards'].get('kind') == 'literature_review'
        for event in (events if isinstance(events, list) else ())
    ):
        # Literatur 2: the report holds titles and findings from OpenAlex; later turns read it as data.
        return untrusted_context_message('gespeicherter Literaturbericht', message['content'])
    return None


def _require_writable_chat(owner, session_id):
    if not session_id:
        return
    from myai.chat_versions import require_free

    # CA1: while a version of this chat is being replaced, only that turn writes into it.
    require_free(session_id)
    with SessionLocal() as db:
        row = db.query(Session.mode, Session.folder).filter_by(id=session_id, owner=owner).first()
        from myai.trash import IN_TRASH, chat_in_trash

        if row is not None and chat_in_trash(db, session_id):
            raise HTTPException(409, IN_TRASH)
    if row is None:
        raise HTTPException(404, 'Gespräch nicht gefunden')
    if row.mode == 'research':
        raise HTTPException(409, 'Öffne beim Recherchebericht „Im neuen Chat nachfragen“.')
    return row.folder


def _history(owner, session_id, *, include_metadata=False):
    if not session_id:
        return []
    db = SessionLocal()
    try:
        session = db.query(Session).filter_by(id=session_id, owner=owner).first()
        if not session:
            raise HTTPException(404, "Gespräch nicht gefunden")
        rows = (
            db.query(ChatMessage).filter_by(session_id=session_id).order_by(ChatMessage.timestamp, ChatMessage.id).all()
        )
        messages = [_message_dict(row, True) for row in rows if row.role in ('user', 'assistant')]
        if include_metadata:
            return messages
        return [
            _research_model_context(message) or {key: message[key] for key in ('role', 'content')}
            for message in messages
        ]
    finally:
        db.close()


def _selected_context(owner, items):
    """Resolve only explicitly selected, owner-scoped workspace items; connected calendars are only read."""
    from datetime import datetime, timedelta
    from myai.api.calendar_routes import _event_to_dict, _expand_rrule, _resolve_base_uid
    from myai.engine.prompt_security import untrusted_context_message

    if not isinstance(items, list) or len(items) > 10:
        raise HTTPException(422, "Ungültige Kontextauswahl")
    db = SessionLocal()
    result = []
    try:
        for item in items:
            if (
                not isinstance(item, dict)
                or set(item) != {"kind", "id"}
                or item.get("kind") not in {"note", "calendar"}
                or not isinstance(item.get("id"), str)
                or not 1 <= len(item["id"]) <= 200
            ):
                raise HTTPException(422, "Kontextquelle oder ID wird nicht unterstützt")
            kind, item_id = item["kind"], item["id"]
            if kind == "note":
                row = db.query(Note).filter_by(id=item_id, owner=owner).first()
                if not row:
                    raise HTTPException(404, "Ausgewählter Kontext nicht gefunden")
                data = {
                    "id": row.id,
                    "title": row.title or "",
                    "content": row.content or "",
                    "items": row.items or "",
                    "note_type": row.note_type,
                    "board_status": row.board_status,
                    "due_date": row.due_date,
                }
            else:
                try:
                    base_id = _resolve_base_uid(item_id)
                except ValueError:
                    raise HTTPException(404, "Ausgewählter Kontext nicht gefunden") from None
                row = (
                    db.query(CalendarEvent)
                    .join(CalendarCal)
                    .filter(
                        CalendarEvent.uid == base_id,
                        CalendarCal.owner == owner,
                        CalendarEvent.status != "cancelled",
                    )
                    .first()
                )
                if not row:
                    raise HTTPException(404, "Ausgewählter Kontext nicht gefunden")
                if "::" in item_id:
                    try:
                        occurrence_start = datetime.fromisoformat(item_id.split("::", 1)[1])
                        if occurrence_start.tzinfo is not None or not row.rrule:
                            raise ValueError()
                        matches = _expand_rrule(row, occurrence_start, occurrence_start + timedelta(minutes=1))
                        event = next(value for value in matches if value["uid"] == item_id)
                    except (ValueError, StopIteration, OverflowError):
                        raise HTTPException(404, "Ausgewählter Kontext nicht gefunden") from None
                else:
                    event = _event_to_dict(row)
                data = {
                    key: event.get(key)
                    for key in (
                        "uid",
                        "series_uid",
                        "summary",
                        "dtstart",
                        "dtend",
                        "all_day",
                        "is_utc",
                        "description",
                        "location",
                        "rrule",
                        "calendar",
                    )
                }
            encoded = json.dumps(data, ensure_ascii=False, default=str)
            if len(encoded) > 100_000:
                raise HTTPException(413, "Ausgewählter Kontext ist zu groß")
            result.append(
                untrusted_context_message("ausgewählte " + ("Notiz" if kind == "note" else "Kalendertermin"), encoded)
            )
        return result
    finally:
        db.close()


def stored_receipt(owner, receipt):
    """The sources a saved message names: of many memories only the first, those with a stranger's words before all."""
    from myai.memory_access import foreign_ids

    memories = [item for item in receipt if item['type'] == 'memory']
    if len(memories) <= STORED_MEMORIES:
        return receipt
    foreign = foreign_ids(owner)
    memories.sort(key=lambda item: item['id'] not in foreign)
    return [item for item in receipt if item['type'] != 'memory'] + memories[:STORED_MEMORIES]


def _after(content, said, start):
    """Where the paragraph ``said`` of an answer ends, looked for from ``start`` on; None when it is not there."""
    at = content.find(said, start)
    while at >= 0:
        end = at + len(said)
        if (not content[start:at].strip() or content[at - 1] == '\n') and content[end : end + 1] in ('', '\n'):
            return end
        at = content.find(said, at + 1)
    return None


def _earlier_steps(events, content, seed, most=None):
    """What the model did in an earlier answer, as in the running one, and what is left of the answer after it.

    Round by round: what the model wrote before the calls, the calls with their arguments, and the answers of the
    tools with their results, failures too. ``content`` is the text of the answer, None when it stays in one piece;
    ``seed`` names the answer, for steps that hold no identifier of their own. ``most`` characters of each result.
    """
    from myai.app.device_chat_cards import LOCAL_TOOLS
    from myai.engine import kept_steps
    from myai.engine.agent_loop import GUARDED_WHEN_KEPT, _append_tool_results
    from myai.engine.prompt_security import GUARD_CLOSE, GUARD_OPEN, _escape_guard_markers, untrusted_block

    rounds, number = [], 0
    for event in events:
        # The receipts of contacts and photos stay on their device; the model history must be the same on both.
        if not isinstance(event, dict) or event.get('tool') in LOCAL_TOOLS:
            continue
        tool, started = event['tool'], event.get('status') == 'started'
        if started and (tool in ('ask_user', 'update_plan') or kept_steps.reads_only(tool, event.get('command'))):
            continue
        if event.get('exit_code') is None and not started:
            continue
        left_out = not started and not event['exit_code'] and tool in kept_steps.PARTLY and not event.get('result')
        if started:
            text = 'outcome_unknown: Es ist nicht bekannt, ob die Aktion geklappt hat.'
        elif left_out:
            text = 'Das Ergebnis wird hier nicht wiederholt; sieh bei Bedarf neu nach.'
        else:
            text = kept_steps.clip(event.get('result') or event.get('output') or '', most or kept_steps.RESULT_CHARS)
        arguments = event.get('call') or event.get('command') or ''
        needs_guard = (
            event.get('guard')
            or (not started and not left_out and tool in GUARDED_WHEN_KEPT and not event.get('exit_code'))
            or GUARD_OPEN in text
            or GUARD_CLOSE in text
        )
        label = f'Ergebnis von {tool}'
        call_id = event.get('call_id') or hashlib.sha256(f'{seed}:{number}'.encode()).hexdigest()[:9]
        number += 1
        step = {
            'call': {
                'id': call_id,
                'name': tool,
                'arguments': _escape_guard_markers(kept_steps.call(arguments, tool, most or kept_steps.CALL_CHARS)),
            },
            'text': untrusted_block(label, text) if needs_guard else text,
            # A model without calls of its own gets the results unguarded in one guarded message (agent_loop._text_calls).
            'metadata': {'plain': text, 'label': label} if needs_guard else None,
        }
        said = event.get('said') or ''
        if not rounds or said or rounds[-1]['round'] != event.get('round', 1):
            rounds.append({'round': event.get('round', 1), 'said': said, 'steps': []})
        rounds[-1]['steps'].append(step)

    place = 0
    for entry in rounds:
        end = _after(content, entry['said'], place) if content and entry['said'] else None
        entry['text'] = content[place:end].strip() if end else ''
        place = end or place
    if content and place and not content[place:].strip():
        # The answer ended with these words: they stay its last message.
        last = next(entry for entry in reversed(rounds) if entry['text'])
        place, last['text'] = place - len(last['text']), ''
    result = []
    for entry in rounds:
        start, steps = len(result), entry['steps']
        texts = [step['text'] for step in steps]
        _append_tool_results(
            result, entry['text'], [step['call'] for step in steps], texts, texts, True, entry['round']
        )
        for message, step in zip(result[start + 1 :], steps):
            if step['metadata']:
                message['metadata'] = step['metadata']
    return result, content[place:].strip() if content and place else content


def _history_for_model(messages, *, memory_ids=False, step_chars=None):
    """Reapply persisted tool outcomes and research reports as data.

    ``memory_ids``: with the bare ids of the memories that went along earlier, as the checksum of a summary has them
    (conversation_context._prefix_hash); to the model they say nothing.
    ``step_chars``: how much of each step goes along, less than the chat keeps."""
    from myai.engine.prompt_security import untrusted_context_message
    from myai.photo_chat import for_model

    result = []
    for message in for_model(messages):
        metadata = message.get("metadata") or {}
        receipt = metadata.get("context_receipt", []) if isinstance(metadata, dict) else []
        if isinstance(receipt, list):
            left_out = ('project_source',) if memory_ids else ('project_source', 'memory')
            receipt = [item for item in receipt if not isinstance(item, dict) or item.get('type') not in left_out]
        if message.get("role") == "user" and isinstance(receipt, list) and receipt:
            result.append(
                untrusted_context_message(
                    "früher ausgewählte Quellen (Referenzen)", json.dumps(receipt, ensure_ascii=False)
                )
            )
        events = metadata.get("tool_events", []) if isinstance(metadata, dict) else []
        report = _research_model_context(message)
        content = message['content']
        if isinstance(events, list) and events:
            whole = report or metadata.get('edited') or not isinstance(content, str) or message.get('role') == 'user'
            steps, rest = _earlier_steps(
                events, None if whole else content, message.get('id') or len(result), step_chars
            )
            result.extend(steps)
            content = content if whole else rest
        if message.get('role') == 'user':
            from myai.chat_quote import model_messages

            # CA2a: a quoted passage goes along as reference data before the question.
            result.extend(model_messages(message['content']))
            continue
        result.append(report or {'role': message['role'], 'content': content})
    return result


# Funktionsprüfung 3.12.: „Café, bestellen, meine Frau“ found neither „nur grüner Tee“ nor „Sabine“; the
# meaning score of a long, many-sided request lies as low as for an unrelated one (0.66 against 0.65 for
# the weather), so no threshold separates them. A small memory therefore goes along whole, like the saved
# memories of common assistants. Also at the strictest level and in automations. Up to
# about 100 sentences; a larger one brings its best matches, also those a little below the threshold.
SMALL_MEMORY_COUNT = 100
SMALL_MEMORY_CHARS = 8000
STORED_MEMORIES = 40  # so many of them the saved message names at most
MEMORY_LABEL = "relevante Erinnerung"
PINNED_LABEL = "angeheftete Erinnerungen, gelten immer"
SMALL_MEMORY_LABEL = "weitere gespeicherte Erinnerungen, nur nutzen, wenn sie zur Bitte passen"


def _small_memory_rest(candidates, ranked, max_chars):
    """All current memories not already ranked, if the whole memory is small; else none."""
    current = [entry for entry in candidates if not entry.get('superseded_by')]
    size = sum(len(entry['text']) for entry in current)
    if not current or len(current) > SMALL_MEMORY_COUNT or size > min(max_chars, SMALL_MEMORY_CHARS):
        return []
    picked = {id(entry) for entry in ranked}
    return [entry for entry in current if id(entry) not in picked]


def _pinned(candidates, max_chars):
    """„Anheften“: these memories go along with every question, as far as they fit."""
    from myai.memory_recall import _fit_char_budget

    return _fit_char_budget(
        [entry for entry in candidates if entry.get('pinned') is True and not entry.get('superseded_by')], max_chars
    )


def _read_memories(path):
    from myai.base.atomic_io import read_json_bytes

    try:
        entries = json.loads(read_json_bytes(path)) if path.is_file() else []
    except (OSError, ValueError):
        raise HTTPException(503, "Erinnerungen konnten nicht gelesen werden") from None
    return entries if isinstance(entries, list) else []


def _own_memories(entries, owner, persona_name):
    return [
        entry
        for entry in entries
        if isinstance(entry, dict)
        and entry.get("owner") == owner
        and isinstance(entry.get("text"), str)
        and (not entry.get("character") or entry.get("character") == persona_name)
    ]


def _own_skills(manager, owner):
    return [entry for entry in manager.load(owner=owner) if entry.get("status") == "published"]


def _skill_content(skill):
    """What the model gets of a saved working style."""
    fields = ("name", "description", "when_to_use", "procedure", "verification", "pitfalls")
    return json.dumps({key: skill.get(key) for key in fields}, ensure_ascii=False)


def saved_context_current(owner, persona_name, used):
    """Whether what _relevant_saved_context took (its ``used``) is still saved exactly like that.

    What was added or changed besides does not matter: the answer only must not use something the person
    changed, deleted or switched off meanwhile.
    """
    from myai.engine.constants import DATA_DIR, MEMORY_FILE

    prefs = _owner_preferences(owner)
    memories, skills = used.get("memories"), used.get("skills")
    if memories:
        if prefs.get("memory_enabled") is False:
            return False
        saved = {
            (str(entry.get("id") or ""), entry["text"])
            for entry in _own_memories(_read_memories(Path(MEMORY_FILE)), owner, persona_name)
            if not entry.get("superseded_by")
        }
        if not memories <= saved:
            return False
    if skills:
        from myai.services.memory.skills import SkillsManager

        if prefs.get("skills_enabled") is False:
            return False
        if not skills <= {_skill_content(entry) for entry in _own_skills(SkillsManager(str(DATA_DIR)), owner)}:
            return False
    return True


def _relevant_saved_context(
    owner,
    message,
    *,
    memories=False,
    skills=False,
    persona_name="",
    semantic=False,
    history=None,
    threshold=DEFAULT_LEVEL,
    max_chars=12000,
    cite_memory_sources=False,
    cancel=None,
    named_skill_only=False,
    used=None,
):
    """Retrieve bounded, relevant data only for explicitly selected categories.

    What changes or goes meanwhile (another chat, another window) is left out instead of failing. ``used``
    receives what was taken, for saved_context_current.
    """
    from myai.engine.constants import DATA_DIR, MEMORY_FILE
    from myai.engine.prompt_security import own_context_message, untrusted_context_message
    from myai.memory_access import own_words

    result, receipt = [], []
    if memories:
        path = Path(MEMORY_FILE)
        if path.is_file():
            cache_snapshot = None
            if semantic:
                from myai.memory_recall import precompute
                from myai.app.memory_vector_cache import snapshot

                cache_snapshot = snapshot(path)
                # Later saves of this owner are encoded in the background.
                precompute(owner, now=False)
            entries = _read_memories(path)
            from myai.memory_recall import _fit_char_budget, contacts_named, rank

            candidates = _own_memories(entries, owner, persona_name)
            pinned = _pinned(candidates, max_chars)
            room = max_chars - sum(len(entry['text']) for entry in pinned)
            near = []
            # Without a question (only in the preview on the page „Wissen und Verhalten“) nothing fits it.
            ranked = (
                rank(
                    message,
                    candidates,
                    semantic=semantic,
                    history=history,
                    threshold=threshold,
                    max_chars=room,
                    cancel=cancel,
                    cache_snapshot=cache_snapshot,
                    near=near,
                )
                if message.strip()
                else []
            )
            if semantic:
                # The search takes a moment: an entry changed or deleted meanwhile does not go along.
                current = _own_memories(_read_memories(path), owner, persona_name)
                if current != candidates:
                    saved = {str(entry.get("id")): entry for entry in current}
                    candidates = [entry for entry in candidates if saved.get(str(entry.get("id"))) == entry]
                    kept = {id(entry) for entry in candidates}
                    ranked = [entry for entry in ranked if id(entry) in kept]
                    pinned = [entry for entry in pinned if id(entry) in kept]
                    near = [entry for entry in near if id(entry) in kept]
            known = {id(entry) for entry in pinned}
            ranked = [entry for entry in ranked if id(entry) not in known]
            known |= {id(entry) for entry in ranked}
            people = [entry for entry in contacts_named(message, candidates) if id(entry) not in known]
            ranked = [*ranked, *_fit_char_budget(people, room - sum(len(entry['text']) for entry in ranked))]
            background = _small_memory_rest(candidates, [*pinned, *ranked], max_chars)
            known |= {id(entry) for entry in (*ranked, *background)}
            near = _fit_char_budget(
                [entry for entry in near if id(entry) not in known],
                room - sum(len(entry['text']) for entry in ranked),
            )
            source_chats = {}
            if cite_memory_sources:
                from myai.memory_access import source_chats as memory_source_chats

                source_chats = memory_source_chats(owner, [*pinned, *ranked, *background, *near])

            def shown(entry):
                text = entry["text"]
                if len(text) > 10000:
                    raise HTTPException(413, "Ausgewählte Erinnerung ist zu groß")
                receipt.append({"type": "memory", "id": str(entry.get("id") or ""), "name": "Erinnerung"})
                if used is not None:
                    used.setdefault("memories", set()).add((str(entry.get("id") or ""), text))
                source = source_chats.get(entry.get('id'))
                return f'{text}\nBeleg: [Quellgespräch](#session-{source})' if source else text

            def wrapped(entry):
                return own_context_message if own_words(entry) else untrusted_context_message

            def listed(label, entries):
                """Several memories as one list in one message."""
                for wrap in (own_context_message, untrusted_context_message):
                    lines = ["- " + shown(entry).replace("\n", "\n  ") for entry in entries if wrapped(entry) is wrap]
                    if lines:
                        result.append(wrap(label, "\n".join(lines)))

            if used is not None:
                used['always'] = {str(entry.get("id") or "") for entry in (*pinned, *background)}
            listed(PINNED_LABEL, pinned)
            for entry in ranked:
                result.append(wrapped(entry)(MEMORY_LABEL, shown(entry)))
            # The rest of a small memory, or what comes nearest in a large one.
            listed(SMALL_MEMORY_LABEL, background or near)
    if skills:
        root = Path(DATA_DIR)
        if (root / "skills").is_dir() or (root / "skills.json").is_file():
            from myai.services.memory.skills import SkillsManager

            from myai.skill_learning import OWN_SKILLS
            from myai.skill_recall import pick_skills

            manager = SkillsManager(str(root))
            owned = _own_skills(manager, owner)
            picked = pick_skills(message, owned, semantic=semantic, cancel=cancel) if message.strip() else []
            if picked:
                # Choosing takes a moment too: what was changed, switched off or deleted meanwhile stays out.
                current = {_skill_content(entry) for entry in _own_skills(manager, owner)}
                picked = [skill for skill in picked if _skill_content(skill) in current]
            if named_skill_only:
                # Skills are not selected for this chat: only the one the person named.
                from myai.skill_recall import is_named, named_skill

                picked = [skill for skill in picked if is_named(skill, named_skill(message))][:1]
            for skill in picked:
                encoded = _skill_content(skill)
                if len(encoded) > 20000:
                    raise HTTPException(413, "Ausgewählte Arbeitsweise ist zu groß")
                if used is not None:
                    used.setdefault("skills", set()).add(encoded)
                # A method learned from an answer with pages or mails in it may hold a stranger's words.
                own = skill.get("source") in OWN_SKILLS
                wrap = own_context_message if own else untrusted_context_message
                result.append(wrap("Arbeitsweise der Person", encoded))
                name = str(skill.get("name") or "")
                receipt.append({"type": "skill", "id": name, "name": name or "Skill", **({"own": True} if own else {})})
    return result, receipt


def _saved_context_revision(owner, persona_name, *, memories=False, skills=False):
    """Recognise a change of the selected stores while a turn is prepared."""
    from myai.engine.constants import DATA_DIR, MEMORY_FILE

    data = {}
    if memories:
        data['memories'] = _own_memories(_read_memories(Path(MEMORY_FILE)), owner, persona_name)
    if skills:
        from myai.services.memory.skills import SkillsManager

        data['skills'] = SkillsManager(str(DATA_DIR)).load(owner=owner)
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def _context_while_connected(request, owner, message, **kwargs):
    """Watch real ASGI disconnects throughout the read-only inference wait.

    A nonblocking is_disconnected() poll alone can miss a disconnect through
    the HTTP middleware. The body is fully parsed before this function starts;
    no other consumer reads receive until this watcher has been cancelled.
    """
    cancel = Event()
    try:
        return await _await_connected(
            request, asyncio.to_thread(_relevant_saved_context, owner, message, **kwargs, cancel=cancel)
        )
    finally:
        cancel.set()


async def _await_connected(request, awaitable):
    """Cancel read/preparation work if the already parsed request disconnects."""
    recall = asyncio.create_task(awaitable)
    watcher = None

    async def disconnected():
        while True:
            event = await request.receive()
            if event["type"] == "http.disconnect":
                return

    try:
        if hasattr(request, "receive"):
            watcher = asyncio.create_task(disconnected())
            done, _ = await asyncio.wait((recall, watcher), return_when=asyncio.FIRST_COMPLETED)
            if watcher in done:
                raise HTTPException(499, "Auftrag wurde abgebrochen.")
        result = await recall
        if watcher is None and hasattr(request, "is_disconnected") and await request.is_disconnected():
            raise HTTPException(499, "Auftrag wurde abgebrochen.")
        return result
    finally:
        tasks = [task for task in (recall, watcher) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _model_unchanged(owner, body, record):
    """Whether the approved model may still be used: same provider, address and key.

    Several chats run side by side; choosing another model in one of them does not end the others.
    """
    from myai.model_roles import connected_model

    current = connected_model(owner, {**record, 'provider': body.get('provider')})
    return bool(current and all(current.get(k) == record.get(k) for k in ('model', 'base_url', 'key')))


async def _compact_requested(request, owner, session_id, body, record, *, expected_digest=None):
    from myai.conversation_context import compact

    # Use the same session reservation as the foreground chat, without a second store.
    with _lock:
        if session_id in _active_sessions:
            raise HTTPException(409, 'Für dieses Gespräch läuft bereits ein Auftrag')
        _active_sessions.add(session_id)
    from myai.context_usage import window_override

    window_token = window_override.set(dict(record))
    try:
        async with asyncio.timeout(900):
            return await _await_connected(
                request,
                compact(
                    owner,
                    session_id,
                    {**record, 'provider': body['provider']},
                    expected_digest=expected_digest,
                    validate_record=lambda: _model_unchanged(owner, body, record),
                ),
            )
    finally:
        window_override.reset(window_token)
        with _lock:
            _active_sessions.discard(session_id)


@router.post('/api/myai/assistant/context/status')
async def context_status(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Kontextanfrage') from None
    if not isinstance(body, dict) or body.get('provider') not in PROVIDERS:
        raise HTTPException(422, 'Anbieter fehlt')
    record = _request_model(owner, body)
    if not record or not record.get('model'):
        raise HTTPException(409, 'Bitte zuerst Anbieter und Modell einrichten')
    sid = body.get('session_id')
    if sid is not None and (not isinstance(sid, str) or len(sid) > 100):
        raise HTTPException(422, 'Ungültiges Gespräch')
    draft = body.get('message', '')
    if not isinstance(draft, str) or len(draft) > 20000:
        raise HTTPException(422, 'Ungültiger Entwurf')
    from myai.conversation_context import load_context, model_context
    from myai.context_usage import snapshot
    from myai.context_preferences import context_settings

    history, summary, revision = load_context(owner, sid)
    messages, checkpoint = model_context(history, summary)
    compactable_rows = len(history)
    if body.get('chat_history') is False:
        messages, checkpoint = [], None
        compactable_rows += summary[1] if summary else 0
    # Preview only: full instructions, selected sources and schemas are counted
    # by the agent immediately before the actual provider request.
    messages = messages + ([{'role': 'user', 'content': draft}] if draft else [])
    status = snapshot(messages, {**record, 'provider': body['provider']}, phase='preview')
    from myai.engine.llm_core import _is_ollama_native_url

    status['requires_window'] = not status['context_length'] and _is_ollama_native_url(record['base_url'])
    last = next(
        (
            m.get('metadata', {}).get('context_usage')
            for m in reversed(history)
            if isinstance(m.get('metadata', {}).get('context_usage'), dict)
        ),
        None,
    )
    return {
        **status,
        'complete': False,
        'checkpoint': checkpoint,
        'history_digest': revision,
        'window_setting': record.get('context_window', 0),
        'can_compact': compactable_rows >= 8,
        'last_request': last if last and last.get('target') == status['target'] else None,
        'settings': context_settings(owner),
    }


@router.put('/api/myai/assistant/context/window')
async def set_context_window(request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Fenstergröße') from None
    if not isinstance(body, dict) or body.get('provider') not in PROVIDERS:
        raise HTTPException(422, 'Anbieter fehlt')
    value = body.get('tokens')
    if isinstance(value, bool) or not isinstance(value, int) or (value != 0 and not 1024 <= value <= 2000000):
        raise HTTPException(422, 'Fenstergröße: 0 für automatisch oder 1024 bis 2000000 Tokens')
    record = _request_model(owner, body)
    if not record or not record.get('model'):
        raise HTTPException(409, 'Bitte zuerst ein Modell einrichten')
    from myai.context_usage import target_key
    from myai.api.prefs_routes import _update_for_user

    with _lock:

        def set_window(prefs):
            windows = prefs.get('myai_context_windows', {})
            windows = dict(windows) if isinstance(windows, dict) else {}
            if value:
                windows[target_key(record)] = value
            else:
                windows.pop(target_key(record), None)
            prefs['myai_context_windows'] = windows

        _update_for_user(owner, set_window, inherit_legacy=False)
    return {'tokens': value}


@router.post('/api/myai/assistant/sessions/{session_id}/compact')
async def compact_session(session_id: str, request: Request):
    owner = _owner(request)
    try:
        body = await request.json()
    except (ValueError, UnicodeError):
        raise HTTPException(422, 'Ungültige Kontextanfrage') from None
    if not isinstance(body, dict) or body.get('provider') not in PROVIDERS:
        raise HTTPException(422, 'Anbieter fehlt')
    record = _request_model(owner, body)
    if (
        not record
        or not record.get('model')
        or (_PROVIDER_SPECS[body['provider']]['requires_api_key'] and not record.get('key'))
    ):
        raise HTTPException(409, 'Bitte zuerst Anbieter und Modell einrichten')
    if body['provider'] == phone_model.PROVIDER:
        raise phone_model.unsupported('Zusammenfassen')
    digest = body.get('history_digest')
    if digest is not None and (not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)):
        raise HTTPException(422, 'Ungültiger Gesprächsstand')
    return await _compact_requested(request, owner, session_id, body, record, expected_digest=digest)
