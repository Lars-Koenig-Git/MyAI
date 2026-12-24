"""Was ein Lauf eines Pakets mit MyAI teilt (``myai.package_runs``): der Fehler als Satz, die Aufsicht über einen Lauf
und, wo der Lauf sucht oder ein Modell fragt, das gewählte Modell mit Preis.

* ``Failed``: ein Satz für die Person, der Status der Antwort und, was fehlt.
* ``Job``: ein Lauf je Vorhaben und Art gleichzeitig, abbrechbar (``Running.cancel``, die Verbindung ist weg oder die
  Freigabe), höchstens ``seconds`` lang, mit einem Stand.
* ``ready``: das gewählte Modell (und, wo der Lauf sucht, der gewählte Suchdienst, nie ein anderer) oder ein Satz, was fehlt
  und wohin.
* ``model_cost`` und ``service_name``: die Kosten vor dem Klick in Worten.
"""

import asyncio
from contextvars import ContextVar
import logging
import threading

logger = logging.getLogger(__name__)

CANCELLED = 'Abgebrochen. Es wurde nichts gespeichert.'
UNCHECKED = 'MyAI konnte nicht mehr prüfen, ob das noch erlaubt ist, und hat deshalb angehalten.'
UNCHECKED_AFTER = 10  # looks in a row that failed


class Failed(Exception):
    """Why a run did not finish, in a sentence for the person; ``status`` for the click's answer."""

    def __init__(self, message, status=502, missing=None):
        super().__init__(message)
        self.status = status
        # The access that is missing (``suche``): the page offers its place in the catalog „Datenquellen“.
        self.missing = missing


# Ein Lauf, der von selbst bezahlt, setzt hier eine Merkliste: ``{'n': Zahl der begonnenen Such- und Modellanfragen,
# 'grenze': Höchstbetrag in Dollar oder None, 'ausgegeben': Dict von ``usage_costs.counting``}``. Jede Such- und Modellanfrage meldet sich vor dem
# Senden mit ``anfrage``; ``n`` sagt danach, ob schon etwas hinausging (nur dann ist die Woche verbraucht), die Grenze hält den Lauf an, bevor
# eine Anfrage mehr kosten könnte, als zugestimmt ist.
merkliste = ContextVar('myai_job_merkliste', default=None)
OVER_LIMIT = 'Der Höchstbetrag für diesen Lauf wäre überschritten. MyAI hat angehalten und nichts mehr gefragt.'


class LimitReached(Failed):
    """Der Höchstbetrag eines Laufs von selbst ist erreicht: der Lauf hört auf, was schon gespeichert ist, bleibt."""


def request_ceiling(record, messages, max_tokens):
    """What this one model request may cost at the most, in dollars (0.0 when it costs nothing, None when no price is known)."""
    from myai.context_usage import with_thinking_room
    from myai.usage_costs import ceiling, payer

    chars = sum(len(m['content']) for m in messages if isinstance(m.get('content'), str))
    found = ceiling(payer.get() or '', record, chars, with_thinking_room(record, max_tokens))
    return found['usd']


def anfrage(most=0.0):
    """Eine Such- oder Modellanfrage beginnt (``most``: was sie höchstens kosten kann, in Dollar). Läuft ein Lauf mit Höchstbetrag und würde
    er ihn damit überschreiten, ist es ``Failed``; sonst wird sie gezählt."""
    merk = merkliste.get()
    if merk is None:
        return
    grenze = merk.get('grenze')
    if grenze is not None and (merk['ausgegeben'].get('cost', 0.0) + (most or 0.0)) > grenze + 1e-9:
        raise LimitReached(OVER_LIMIT, 409)
    merk['n'] += 1


class Running:
    """One run going on: its progress line (``phase``, ``step`` of ``total``) and how it ends: „Abbrechen“ and the time limit
    (``ended`` is then the sentence for the person), a withdrawn permission (``revoked``) and, for a run that keeps what is
    done (``keeps``), ``halt``."""

    def __init__(self, *, keeps=False, sentence=CANCELLED):
        self.phase = ''
        self.step = self.total = 0
        self.task = None
        self.keeps = keeps
        self.sentence = sentence
        self.cancelled = False
        self.late = False
        self.ended = ''
        self.revoked = None  # why the permission or the add-on no longer covers this run
        self.halt = threading.Event()

    def _stop(self):
        """Ends the task once: a second end would interrupt what the first lets it finish."""
        if self.cancelled or self.late:
            return False
        if self.task is not None:
            self.task.cancel()
        return True

    def cancel(self):
        """„Abbrechen“ or a lost connection; a run that keeps what is done finishes by itself."""
        if self.keeps:
            self.halt.set()
        elif self._stop():
            self.cancelled, self.ended = True, self.sentence

    def revoke(self, why):
        if self._stop():
            self.cancelled, self.revoked = True, why

    def time_up(self, sentence):
        if self._stop():
            self.late, self.ended = True, sentence


class Job:
    """One run and its limits: how long it may take and how it ends. ``running`` (``{(owner, package, project): Running}``)
    is shared by all runs of one kind: one at a time per key."""

    def __init__(self, running, *, seconds, again, late, cancelled=CANCELLED, poll=0.5, keeps=False, stays=False):
        self.running = running
        self.seconds = seconds
        self.again = again  # the sentence when one runs already
        self.late = late  # the sentence when it took too long
        self.cancelled = cancelled
        self.poll = poll  # seconds between two looks whether the run may still go on
        self.keeps = keeps  # „Abbrechen“ ends it early (``Running.halt``) instead of throwing it away
        self.stays = stays  # a lost connection does not end it

    async def _watch(self, disconnected, still, state):
        failed = 0
        while True:
            try:
                why = await asyncio.to_thread(still)
                failed = 0
            except Exception:  # noqa: BLE001 - a busy moment must not end the supervision
                failed += 1
                logger.warning('Ein Lauf ließ sich gerade nicht prüfen (%d).', failed, exc_info=True)
                why = UNCHECKED if failed >= UNCHECKED_AFTER else None
            if why:
                state.revoke(why)
                return
            if disconnected is not None and await disconnected():
                state.cancel()
                disconnected = None
            await asyncio.sleep(self.poll)

    async def run(self, key, work, *, still, disconnected=None):
        """``await work(state)`` as a job: one at a time per ``key``, ended by ``Running.cancel``, by ``disconnected`` (an
        async function), by the time limit and by ``still()`` (the sentence why the run must not go on, else None). Raises
        ``Failed``; a revoked run raises ``PermissionError`` with that sentence."""
        if key in self.running:
            raise Failed(self.again, 409)
        state = self.running[key] = Running(keeps=self.keeps, sentence=self.cancelled)
        state.task = asyncio.create_task(work(state))
        watcher = asyncio.create_task(self._watch(None if self.stays else disconnected, still, state))
        timer = asyncio.get_running_loop().call_later(self.seconds, state.time_up, self.late)
        try:
            return await state.task
        except asyncio.CancelledError:
            if state.revoked:
                raise PermissionError(state.revoked) from None
            if state.ended:
                raise Failed(state.ended, 504 if state.late else 409) from None
            raise
        finally:
            timer.cancel()
            watcher.cancel()
            if not state.task.done():
                state.task.cancel()
            self.running.pop(key, None)


def search_ready(owner):
    """The search route the person chose, or ``Failed`` with a sentence and the next step (the web switch must be on,
    pages and hits come through it). Never another service."""
    from myai.assistant_context import WEB_DISABLED, web_enabled_for
    from myai.search_settings import search_route, search_setup_message

    if not web_enabled_for(owner):
        raise Failed(WEB_DISABLED, 409)
    route = search_route(owner)
    if route is None:
        raise Failed(search_setup_message(owner), 409, missing='suche')
    return route


def ready(owner, provider=None, *, search=True, role='main'):
    """``(model record, search route or None)`` that a run uses, or ``Failed`` with a sentence and the next step. The model
    is the chosen one (``provider``, else the person's model of this ``role``: „Recherche“ follows the chat model while
    nothing else is chosen there, ``myai.model_roles``); with ``search`` the search service is the one the person chose:
    never another one. The web switch must be on either way (pages are loaded through it). Nothing here recommends a
    provider."""
    from fastapi import HTTPException

    from myai.assistant import _PROVIDER_SPECS, _request_model
    from myai.assistant_context import WEB_DISABLED, web_enabled_for
    from myai.model_roles import resolve_role

    if provider and provider not in _PROVIDER_SPECS:
        raise Failed('Unbekanntes Modell.', 422)
    if search:
        route = search_ready(owner)
    elif not web_enabled_for(owner):
        raise Failed(WEB_DISABLED, 409)
    else:
        route = None
    try:
        record = _request_model(owner, {'provider': provider}) if provider else resolve_role(owner, role)
    except HTTPException as exc:
        raise Failed(str(exc.detail), exc.status_code) from None
    spec = _PROVIDER_SPECS.get((record or {}).get('provider'))
    if (
        not record
        or not record.get('model')
        or not record.get('base_url')
        or not spec
        or (spec['requires_api_key'] and not record.get('key'))
    ):
        raise Failed(
            'Es ist noch kein Modell eingerichtet. Öffne „Modelle“ und richte eines ein.', 409, missing='modell'
        )
    return record, route


def service_name(route):
    from myai.web_access import _SERVICE_NAMES

    return _SERVICE_NAMES[route[0]]


def model_cost(owner, record, tokens, count):
    """What the model may cost for ``count`` pieces of work of ``tokens`` ``(input, output)`` as a rule, in words:
    ``{'art': 'kostenlos' | 'unbekannt' | 'schaetzung', 'usd'?, 'satz'}``."""
    from myai.usage_costs import expected, in_words

    one = expected(owner, tokens, record)
    if one['free']:
        return {'art': 'kostenlos', 'satz': 'Das Modell läuft bei dir selbst und kostet nichts.'}
    if one['usd'] is None:
        return {'art': 'unbekannt', 'satz': f'Was {record["model"]} kostet, weiß MyAI nicht.'}
    usd = round(one['usd'] * count, 6)
    return {'art': 'schaetzung', 'usd': usd, 'satz': f'Das Modell kostet {in_words(usd)}.'}


def model_ceiling(owner, record, count, chars, max_tokens, tries):
    """The most the model may cost for ``count`` pieces of work, each ``tries`` requests of ``chars`` characters in and ``max_tokens`` out
    (thinking room included): ``{'art': 'kostenlos' | 'unbekannt' | 'schaetzung', 'usd'?, 'satz'}`` like ``model_cost``, but from the
    real limits of the run, not from what it takes as a rule. A run from itself holds to it."""
    from myai.context_usage import with_thinking_room
    from myai.usage_costs import ceiling, in_words

    one = ceiling(owner, record, chars, with_thinking_room(record, max_tokens))
    if one['free']:
        return {'art': 'kostenlos', 'satz': 'Das Modell läuft bei dir selbst und kostet nichts.'}
    if one['usd'] is None:
        return {'art': 'unbekannt', 'satz': f'Was {record["model"]} kostet, weiß MyAI nicht.'}
    usd = round(one['usd'] * tries * count, 6)
    return {'art': 'schaetzung', 'usd': usd, 'satz': f'Das Modell kostet höchstens {in_words(usd)}.'}
