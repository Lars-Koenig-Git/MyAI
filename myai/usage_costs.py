"""Guthaben und Verbrauch: what model answers cost, counted on this device, and the OpenRouter credit.

Only numbers are kept, never content: per month (UTC, the month OpenRouter counts in), automation,
provider and model the number of answers, the tokens and the summed cost. Where the cost comes from:

- OpenRouter states the cost of each answer in its usage object; it is always included
  (https://openrouter.ai/docs/use-cases/usage-accounting) and is trusted only from openrouter.ai.
- Otherwise the cost is estimated as tokens times the list price. Together AI names its prices in its own
  model list. For the other direct providers it is OpenRouter's public model list
  (https://openrouter.ai/docs/api-reference/list-available-models), which names the same models;
  OpenRouter passes the providers' list prices on unchanged. While such a provider is used, MyAI asks for its
  list at most once a day (load_prices): OpenRouter's without a key and without saying anything about the person.
- What a provider reads from its cache is cheaper. The usage object says how much that was (_tokens) and the
  price list what it costs; without a known cache price the full price counts. Anthropic's is documented
  (_ANTHROPIC_CACHE).
- Without a known price the answer counts as "Preis unbekannt"; nothing is guessed. Answers of Together AI counted
  before its prices were known get their estimate from the tokens kept (_reprice).

The key's state comes from GET https://openrouter.ai/api/v1/key with the person's own key
(https://openrouter.ai/docs/api/reference/limits): limit_remaining is what the key may still spend up
to its own limit (not the account balance), null when the key has no limit; usage_monthly is what the
key used this UTC month; is_free_tier and free_model_daily_requests describe the free use. GET
/api/v1/credits (the account balance) needs a management key and is therefore not used; an empty
account shows as HTTP 402 on a model request instead. The key goes only to openrouter.ai, without
proxies or redirects, from a worker thread (name lookup never blocks the app), the answer is read
only up to 64 kB and every number is checked before it is shown. MyAI asks by itself only while
OpenRouter is in use; otherwise only when the person opens Einstellungen → Modelle.
"""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import math
import re
import threading
import time
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Path, Query, Request
from sqlalchemy import Column, Float, Integer, String, Text, inspect

import myai.base.database as _database
from myai.base.database import Base

router = APIRouter()
OPENROUTER = 'https://openrouter.ai/api/v1'
CREDITS_PAGE = 'https://openrouter.ai/settings/credits'
KEYS_PAGE = 'https://openrouter.ai/settings/keys'
LOW_CREDIT = 1.0  # US dollars: below this the chat warns
LOW_FREE_REQUESTS = 10
ACCOUNT_SECONDS = 300  # ask OpenRouter at most every five minutes
ERROR_SECONDS = 60  # after one failure; from the second failure in a row: ACCOUNT_SECONDS
STALE_SECONDS = 3600  # a view asked earlier is shown without asking for at most this long
PAYMENT_SECONDS = 3600  # an OpenRouter 402 stays visible this long unless an answer succeeds first
ACCOUNT_LIMIT = 64_000
PRICES_LIMIT = 2_000_000
PRICES_SECONDS = 86_400  # ask for missing list prices at most once a day
KEEP_MONTHS = 12
DELETED = '~'  # automation counts that outlive their automation
# Direct providers whose models OpenRouter lists under its own name.
_LISTED_AS = {
    'openai': 'openai/',
    'anthropic': 'anthropic/',
    'gemini': 'google/',
    'deepseek': 'deepseek/',
    'mistral': 'mistralai/',
    'grok': 'x-ai/',
}
# Providers whose own model list names prices (Together AI: pricing.input/output per million tokens).
# Their prices are kept next to OpenRouter's under this prefix; no OpenRouter id starts with '@'.
_OWN_LIST = {'together': '@together/'}
_MAX_COST = 1000.0  # one answer never costs more; anything larger is a broken number
_MAX_PRICE = 0.001  # US dollars per token (1 000 $ per million)
_MAX_TOKENS = 100_000_000
_MAX_MONEY = 1_000_000_000.0

# Who pays for the model request running in this task; set next to the model approval.
payer = ContextVar('myai_cost_payer', default=None)
# The model request running in this task (see Meter); set by the model transport.
current_meter = ContextVar('myai_cost_meter', default=None)
# What runs by itself without being an automation of the list (KS2): „Automatisch lernen“ and the mail rules count
# under their own mark next to the automations, so their cards and the split name them.
LEARN, MAIL, WATCH, JOB = '~learn', '~mail', '~watch', '~job'
source = ContextVar('myai_cost_source', default='')


class UsageCost(Base):
    __tablename__ = 'myai_usage_costs'
    id = Column(String(64), primary_key=True)
    owner = Column(String, nullable=False, index=True)
    month = Column(String(7), nullable=False)
    automation = Column(String(36), nullable=False, default='')
    provider = Column(String(40), nullable=False)
    model = Column(String(120), nullable=False)
    answers = Column(Integer, nullable=False, default=0)
    reported = Column(Integer, nullable=False, default=0)
    estimated = Column(Integer, nullable=False, default=0)
    unknown = Column(Integer, nullable=False, default=0)
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    cost = Column(Float, nullable=False, default=0.0)


class UsagePrices(Base):
    """List prices from the last model lists (OpenRouter, Together AI), per person; public numbers, kept apart from prefs."""

    __tablename__ = 'myai_usage_prices'
    owner = Column(String, primary_key=True)
    prices = Column(Text, nullable=False, default='{}')


class SpendingCap(Base):
    """What the person's automations may cost in a month at most, in US cents. Only on this device, like the counts it
    is compared with: neither in the device sync nor in a backup. No row: no cap."""

    __tablename__ = 'myai_automation_caps'
    owner = Column(String, primary_key=True)
    cents = Column(Integer, nullable=False)


_lock = threading.Lock()


def init_store(db):
    for model in (UsageCost, UsagePrices, SpendingCap):
        model.__table__.create(db.connection(), checkfirst=True)


def _kept(db, model):
    """Reading never makes a table: before the first count there is simply nothing."""
    return inspect(db.connection()).has_table(model.__tablename__)


def _month(now=None):
    return (now or datetime.now(timezone.utc)).strftime('%Y-%m')


def amount(value, *, low=0.0, high=_MAX_MONEY):
    """A number from outside, or None: no bool, no NaN, no infinity, nothing out of range."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and low <= value <= high else None


def _count(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_TOKENS:
        return 0
    return value


def provider_for(url):
    """The provider behind a model address; None for a model on this device or in the home network."""
    from myai.assistant import _PROVIDER_SPECS

    if not isinstance(url, str):
        return None
    clean = url.rstrip('/')
    for name, spec in _PROVIDER_SPECS.items():
        base = spec.get('base_url') or ''
        if base and clean == base.rstrip('/'):
            return name
    try:
        host = (urlsplit(clean).hostname or '').lower().rstrip('.')
    except ValueError:
        return None
    if not host or host == 'localhost' or host.endswith(('.local', '.lan', '.home.arpa', '.internal')):
        return None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return 'custom'
    # Own networks (home, Tailscale/CGNAT, loopback) cost nothing.
    return 'custom' if address.is_global else None


def _price(entry):
    """A list price [input, output], and behind it what reading from and writing into the cache costs, if known."""
    while entry[-1] is None:
        entry = entry[:-1]
    return entry


def catalog_prices(entries, accepted_ids):
    """Per-token list prices (_price) from OpenRouter's model list, only clean numbers."""
    if not isinstance(entries, list):
        return {}
    accepted, counts, prices = set(accepted_ids), {}, {}
    for item in entries[:5000]:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or item['id'] not in accepted:
            continue
        model = item['id']
        if model.startswith('@'):
            continue  # the prefix of the providers' own lists (_OWN_LIST)
        counts[model] = counts.get(model, 0) + 1
        pricing = item.get('pricing') if isinstance(item.get('pricing'), dict) else {}
        pair = []
        for field in ('prompt', 'completion', 'input_cache_read', 'input_cache_write'):
            raw = pricing.get(field)
            try:
                value = float(raw) if isinstance(raw, str) and len(raw) <= 32 else None
            except ValueError:
                value = None
            pair.append(amount(value, high=_MAX_PRICE) if value is not None else None)
        if None not in pair[:2]:
            prices[model] = _price(pair)
    # A model listed twice has no single price.
    return {model: pair for model, pair in prices.items() if counts[model] == 1}


def save_prices(owner, prices, provider='openrouter'):
    """Replace the list prices of one provider; the other provider's prices stay.

    prices: {model: _price} in US dollars per token, as the provider's list names them.
    """
    prefix = _OWN_LIST.get(provider, '')
    if provider != 'openrouter' and not prefix:
        raise ValueError('no price list for this provider')
    mine = (lambda key: key.startswith(prefix)) if prefix else (lambda key: not key.startswith('@'))
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        row = db.get(UsagePrices, owner)
        if row is None:
            row = UsagePrices(owner=owner)
            db.add(row)
        try:
            kept = json.loads(row.prices or '{}')
        except ValueError:
            kept = {}
        kept = {key: value for key, value in kept.items() if not mine(key)} if isinstance(kept, dict) else {}
        kept.update({prefix + model: pair for model, pair in prices.items()})
        row.prices = json.dumps(kept, separators=(',', ':'))
        db.commit()


def together_prices(per_million):
    """Together's list prices (US dollars per million tokens) as prices per token, only clean numbers."""
    prices = {}
    for model, pair in per_million.items():
        if isinstance(model, str) and isinstance(pair, list) and 2 <= len(pair) <= 3:
            values = [
                amount(value / 1_000_000, high=_MAX_PRICE) if amount(value) is not None else None for value in pair
            ]
            if None not in values[:2]:
                prices[model] = _price(values)
    return prices


def _prices(owner):
    with _database.SessionLocal() as db:
        row = db.get(UsagePrices, owner) if _kept(db, UsagePrices) else None
        raw = row.prices if row else '{}'
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


# https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching: reading costs a tenth of the input price,
# writing (for five minutes, as MyAI does) a quarter more.
_ANTHROPIC_CACHE = (0.1, 1.25)


def _listed_names(provider, model):
    """What a model may be called in the price list: without the date of its release, a version with a dot."""
    if provider == 'openrouter':
        return [model]
    if provider in _OWN_LIST:
        return [_OWN_LIST[provider] + model]
    if provider not in _LISTED_AS:
        return []
    plain = re.sub(r'-(?:20\d{6}|20\d\d-\d\d-\d\d|latest)$', '', model.removeprefix('models/'))
    names = (model, plain, re.sub(r'(?<=-\d)-(?=\d(?:-|$))', '.', plain))
    return [_LISTED_AS[provider] + name for name in dict.fromkeys(names)]


def estimate(owner, provider, model, input_tokens, output_tokens, *, cached=0, written=0):
    """Tokens times the list price (OpenRouter's, or the provider's own list), or None when no price is known.

    ``cached`` and ``written``: how many of the input tokens the provider read from its cache or put there.
    """
    if not (input_tokens or output_tokens) or not isinstance(model, str):
        return None
    prices = _prices(owner)
    entry = next((prices[name] for name in _listed_names(provider, model) if name in prices), None)
    if not isinstance(entry, list) or not 2 <= len(entry) <= 4:
        return None
    prompt, completion, read, write = (amount(value, high=_MAX_PRICE) for value in (entry + [None, None])[:4])
    if prompt is None or completion is None:
        return None
    if provider == 'anthropic':
        read, write = (
            prompt * share if known is None else known for share, known in zip(_ANTHROPIC_CACHE, (read, write))
        )
    cached = min(cached, input_tokens)
    written = min(written, input_tokens - cached)
    return amount(
        (input_tokens - cached - written) * prompt
        + cached * (prompt if read is None else read)
        + written * (prompt if write is None else write)
        + output_tokens * completion
    )


def _tokens(usage):
    """(input, output, of the input read from the provider's cache, written into it), as the usage object says it.

    Every provider names the cache differently: prompt_tokens_details.cached_tokens (OpenAI, Gemini, Grok,
    OpenRouter), cached_tokens (Together AI), prompt_cache_hit_tokens (DeepSeek), cache_read_input_tokens (Anthropic).
    """
    details = usage.get('prompt_tokens_details')
    details = details if isinstance(details, dict) else {}
    named = (
        details.get('cached_tokens'),
        usage.get('cached_tokens'),
        usage.get('prompt_cache_hit_tokens'),
        usage.get('cache_read_input_tokens'),
    )
    cached = max(_count(value) for value in named)
    written = max(_count(details.get('cache_write_tokens')), _count(usage.get('cache_creation_input_tokens')))
    output = _count(usage.get('completion_tokens', usage.get('output_tokens')))
    if 'prompt_tokens' in usage:
        given = _count(usage['prompt_tokens'])
        # Gemini and Grok leave the thinking out of completion_tokens; the total holds it.
        output = max(output, _count(usage.get('total_tokens')) - given)
    else:
        # Anthropic's input_tokens leave out what came from its cache or went there.
        given = _count(usage.get('input_tokens')) + cached + written
    return given, output, min(cached, given), min(written, given)


# Pieces of work that want to know what they cost (an answer, a Literaturrecherche in it): a tuple of dicts, the
# inner piece counts for the outer one too. Each gets the cost in US dollars and how many requests were of which
# kind ('reported', 'estimated', 'unknown', 'free').
tally = ContextVar('myai_usage_tally', default=())


@contextmanager
def counting(collected):
    """Everything asked of a model in here is counted in the dict ``collected``."""
    token = tally.set((*tally.get(), collected))
    try:
        yield collected
    finally:
        tally.reset(token)


def note(url, model, usage, *, priced=True):
    """Count one model request of the paying person; content never reaches this function.

    priced=False: tokens of this kind (e.g. images) have no text list price, so only a stated cost counts.
    """
    owner = payer.get()
    if not isinstance(owner, str) or not owner or not isinstance(usage, dict):
        return
    provider = provider_for(url)
    if provider is None:
        # Runs on this device or in an own network: nothing to pay.
        for collected in tally.get():
            collected['free'] = collected.get('free', 0) + 1
        return
    model = model.strip()[:120] if isinstance(model, str) and model.strip() else 'unbekannt'
    input_tokens, output_tokens, cached, written = _tokens(usage)
    cost, kind = None, 'unknown'
    if provider == 'openrouter':
        cost = amount(usage.get('cost'), high=_MAX_COST)
        kind = 'reported' if cost is not None else kind
        if cost:
            # OpenRouter charged an answer: there is credit again (a free model's answer proves nothing).
            _payment.pop(owner, None)
    if cost is None and priced:
        cost = amount(
            estimate(owner, provider, model, input_tokens, output_tokens, cached=cached, written=written),
            high=_MAX_COST,
        )
        kind = 'estimated' if cost is not None else kind
    for collected in tally.get():
        collected['cost'] = collected.get('cost', 0.0) + (cost or 0.0)
        collected[kind] = collected.get(kind, 0) + 1
    from myai.schedules import running

    automation = running.get()
    if not isinstance(automation, str) or not automation:
        from myai.agent_work_context import current as job

        # What a job from a chat costs counts on its own and towards the monthly cap.
        automation = JOB if job.get() else source.get() if source.get() in (LEARN, MAIL, WATCH) else ''
    add(
        owner,
        provider,
        model,
        kind,
        input_tokens,
        output_tokens,
        cost or 0.0,
        automation=automation if isinstance(automation, str) else '',
    )


def receipt(collected, expected=None):
    """What a piece of work cost (a dict of ``counting``), as its answer keeps it: numbers only, None for nothing.

    ``expected``: the estimate the person saw before, so that both can stand side by side.
    """
    kinds = {kind: collected.get(kind, 0) for kind in ('reported', 'estimated', 'unknown')}
    requests = sum(kinds.values())
    if not requests and not collected.get('free'):
        return None
    result = {'usd': round(collected.get('cost', 0.0), 6), 'requests': requests}
    result.update((kind, kinds[kind]) for kind in ('estimated', 'unknown') if kinds[kind])
    if expected is not None:
        result['expected'] = round(expected, 6)
    return result


def keep(owner, session_id, message_id, collected, expected=None):
    """Work that ended after its answer was saved (learning from it, a stopped request): its cost joins the answer."""
    from myai.assistant import SessionLocal
    from myai.base.database import ChatMessage, Session

    cost = receipt(collected, expected)
    with SessionLocal() as db:
        row = (
            db.query(ChatMessage)
            .join(Session, Session.id == ChatMessage.session_id)
            .filter(ChatMessage.id == message_id, ChatMessage.session_id == session_id, Session.owner == owner)
            .first()
        )
        metadata = _metadata(row.meta_data) if row is not None else {}
        if cost is None or row is None or metadata.get('cost') == cost:
            return
        row.meta_data = json.dumps({**metadata, 'cost': cost}, ensure_ascii=False)
        db.commit()


def _metadata(text):
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def chat_total(owner, session_id):
    """What the answers of a chat cost together, earlier versions included; None when it is not this person's."""
    from myai.assistant import SessionLocal
    from myai.base.database import ChatMessage, ChatMessageVersion, Session
    from myai.chat_versions import stored_messages

    with SessionLocal() as db:
        if db.query(Session.id).filter_by(id=session_id, owner=owner).first() is None:
            return None
        kept = [text for (text,) in db.query(ChatMessage.meta_data).filter_by(session_id=session_id)]
        for (text,) in db.query(ChatMessageVersion.messages).filter_by(session_id=session_id):
            try:
                kept += [item['metadata'] for item in stored_messages(text)]
            except ValueError:
                continue
    total = {'usd': 0.0, 'requests': 0, 'unknown': 0, 'answers': 0}
    for text in kept:
        cost = _metadata(text).get('cost')
        if not isinstance(cost, dict):
            continue
        total['answers'] += 1
        total['usd'] += amount(cost.get('usd')) or 0.0
        for name in ('requests', 'unknown'):
            total[name] += _count(cost.get(name))
    return {**total, 'usd': round(total['usd'], 6)}


# What a larger piece of work takes as a rule, in tokens (input, output), to say before it starts what it may cost.
# A research: about five rounds of searching, in each six pages of up to 15 000 characters cut down to what matters,
# the report written anew after every round, and the report at the end (engine.deep_research). An automation: three
# requests with MyAI's instructions and tools and a short answer. A package's runs bring their own numbers.
_TYPICAL = {'research': (180_000, 30_000), 'automation': (30_000, 1_500)}
THINKING_FACTOR = 3  # a model that thinks before it answers writes about this much more


def expected(owner, kind, record):
    """{'usd': an estimate or None, 'free': runs on an own device} for a piece of work with this model. ``kind`` is a
    name of ``_TYPICAL`` or the numbers ``(input, output)`` themselves."""
    from myai.engine.llm_core import _supports_thinking

    provider = provider_for(record.get('base_url'))
    if provider is None:
        return {'usd': 0.0, 'free': True}
    input_tokens, output_tokens = _TYPICAL[kind] if isinstance(kind, str) else kind
    if _supports_thinking(str(record.get('model') or '')):
        output_tokens *= THINKING_FACTOR
    return {'usd': estimate(owner, provider, record.get('model'), input_tokens, output_tokens), 'free': False}


CHARS_PER_TOKEN = (
    3  # at least this many characters make a token of German text: more tokens than this a text cannot have in practice
)


def ceiling(owner, record, input_chars, output_tokens):
    """What one request may cost at the most: the whole input (``input_chars`` characters at ``CHARS_PER_TOKEN``) and the whole
    output limit (``output_tokens``, thinking room included) at the list price. ``{'usd': the amount or None when no price is
    known, 'free': runs on an own device}``."""
    provider = provider_for(record.get('base_url'))
    if provider is None:
        return {'usd': 0.0, 'free': True}
    input_tokens = -(-int(input_chars) // CHARS_PER_TOKEN)
    return {'usd': estimate(owner, provider, record.get('model'), input_tokens, int(output_tokens)), 'free': False}


def in_words(usd, german=True):
    """„etwa 2 Cent“, „etwa 1,20 $“: the one way MyAI writes an amount (the page: myaiCosts.js)."""
    cents = int(usd * 100 + 0.5)
    if cents < 1:
        return 'unter 1 Cent' if german else 'less than 1 cent'
    if cents < 100:
        return f'etwa {cents} Cent' if german else f'about {cents} cent{"" if cents == 1 else "s"}'
    return f'etwa {usd:.2f} $'.replace('.', ',') if german else f'about ${usd:.2f}'


def _text_size(content):
    """Characters of text only: pictures and files (base64) are no text tokens and are not guessed."""
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(
            len(part['text'])
            for part in content
            if isinstance(part, dict)
            and part.get('type') in ('text', 'input_text')
            and isinstance(part.get('text'), str)
        )
    return 0


class Meter:
    """One streamed model request: counts it even when it ends early or without a stated usage.

    The transport sets it and puts what the provider said into `usage`; when that was counted, `noted` is set
    and nothing more happens. Otherwise, once text arrived, the request counts with tokens estimated from the
    characters (four per token) and, where a list price is known, an estimated cost. A 402 from OpenRouter marks
    that the OpenRouter account has no credit left.
    """

    def __init__(self, url, model, messages):
        self.url, self.model, self.noted, self.chars, self.usage = url, model, False, 0, None
        size = 0
        for message in messages if isinstance(messages, list) else ():
            content = message.get('content') if isinstance(message, dict) else None
            size += _text_size(content)
        self.input_tokens = min(size // 4, _MAX_TOKENS)

    def see(self, chunk):
        if not isinstance(chunk, str):
            return
        try:
            if chunk.startswith('event: error'):
                data = next((line[6:] for line in chunk.splitlines() if line.startswith('data: ')), '{}')
                if json.loads(data).get('status') == 402 and provider_for(self.url) == 'openrouter':
                    owner = payer.get()
                    if isinstance(owner, str) and owner:
                        _payment[owner] = time.monotonic()
            elif chunk.startswith('data: {"delta"'):
                delta = json.loads(chunk[6:]).get('delta')
                self.chars += len(delta) if isinstance(delta, str) else 0
            elif chunk.startswith('data: {') and '"tool_calls"' in chunk:
                for call in json.loads(chunk[6:]).get('calls') or ():
                    arguments = call.get('arguments') if isinstance(call, dict) else None
                    self.chars += len(arguments) if isinstance(arguments, str) else 0
        except (ValueError, AttributeError):
            pass

    def finish(self):
        if self.noted or not (self.chars or self.usage):
            return
        self.noted = True
        try:
            # Ended before the provider had said everything: the longer of what it said and what arrived.
            usage = self.usage or {'input_tokens': self.input_tokens}
            field = 'completion_tokens' if 'prompt_tokens' in usage else 'output_tokens'
            written = max(_count(usage.get(field)), self.chars // 4, 1)
            note(self.url, self.model, {**usage, field: written})
        except Exception:  # noqa: BLE001 - counting never breaks an answer
            import logging

            logging.getLogger(__name__).warning('Kosten einer Anfrage konnten nicht gezählt werden.', exc_info=True)


_payment = {}


def payment_required(owner):
    since = _payment.get(owner)
    return since is not None and time.monotonic() - since < PAYMENT_SECONDS


def _oldest_kept(month):
    year, number = int(month[:4]), int(month[5:7])
    index = year * 12 + number - 1 - (KEEP_MONTHS - 1)
    return f'{index // 12:04d}-{index % 12 + 1:02d}'


def _row_id(owner, month, automation, provider, model):
    return hashlib.sha256('\0'.join((owner, month, automation, provider, model)).encode()).hexdigest()


def add(owner, provider, model, kind, input_tokens, output_tokens, cost, *, automation='', month=None):
    month = month or _month()
    row_id = _row_id(owner, month, automation, provider, model)
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        # Only the last twelve months are kept.
        db.query(UsageCost).filter(UsageCost.owner == owner, UsageCost.month < _oldest_kept(_month())).delete()
        row = db.get(UsageCost, row_id)
        if row is None:
            row = UsageCost(
                id=row_id,
                owner=owner,
                month=month,
                automation=automation,
                provider=provider,
                model=model,
                answers=0,
                reported=0,
                estimated=0,
                unknown=0,
                input_tokens=0,
                output_tokens=0,
                cost=0.0,
            )
            db.add(row)
        row.answers += 1
        setattr(row, kind, getattr(row, kind) + 1)
        row.input_tokens = min(row.input_tokens + input_tokens, 2**62)
        row.output_tokens = min(row.output_tokens + output_tokens, 2**62)
        row.cost = min(row.cost + cost, _MAX_MONEY)
        db.commit()


def _total(rows):
    result = {'usd': 0.0, 'answers': 0, 'unknown': 0, 'estimated': 0}
    for row in rows:
        result['usd'] += row.cost
        result['answers'] += row.answers
        result['unknown'] += row.unknown
        result['estimated'] += row.estimated
    result['usd'] = round(result['usd'], 6)
    return result


def _rows(owner, month):
    with _database.SessionLocal() as db:
        rows = db.query(UsageCost).filter_by(owner=owner, month=month).all() if _kept(db, UsageCost) else []
        db.expunge_all()
    return [_reprice(owner, row) for row in rows]


def _reprice(owner, row):
    """A count from before the price was known, shown with today's list price; the stored row stays as it is."""
    if row.unknown and not row.reported and row.provider in _OWN_LIST:
        cost = estimate(owner, row.provider, row.model, row.input_tokens, row.output_tokens)
        if cost is not None:
            row.cost, row.estimated, row.unknown = cost, row.answers, 0
    return row


def fold_deleted(owner, automation):
    """A deleted automation's counts move into one row each, so month sums stay right."""
    if not automation or automation == DELETED:
        return
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        gone = db.query(UsageCost).filter_by(owner=owner, automation=automation).all()
        for row in gone:
            target_id = _row_id(owner, row.month, DELETED, row.provider, row.model)
            target = db.get(UsageCost, target_id)
            if target is None:
                target = UsageCost(
                    id=target_id,
                    owner=owner,
                    month=row.month,
                    automation=DELETED,
                    provider=row.provider,
                    model=row.model,
                    answers=0,
                    reported=0,
                    estimated=0,
                    unknown=0,
                    input_tokens=0,
                    output_tokens=0,
                    cost=0.0,
                )
                db.add(target)
            for field in ('answers', 'reported', 'estimated', 'unknown', 'input_tokens', 'output_tokens', 'cost'):
                setattr(target, field, getattr(target, field) + getattr(row, field))
            db.delete(row)
        db.commit()


def forget_owner(owner):
    """A deleted person: their counts, prices and remembered OpenRouter state go with them."""
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        db.query(UsageCost).filter_by(owner=owner).delete()
        db.query(UsagePrices).filter_by(owner=owner).delete()
        db.query(SpendingCap).filter_by(owner=owner).delete()
        db.commit()
    forget_account(owner)


def clear(owner):
    """Bereich leeren: every count of this person; returns how many rows went."""
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        removed = db.query(UsageCost).filter_by(owner=owner).delete()
        db.commit()
    _payment.pop(owner, None)
    return removed


def count(owner):
    """Bereich leeren: how many counts of this person there are."""
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        return db.query(UsageCost).filter_by(owner=owner).count()


def by_automation(owner, month=None):
    """{automation id: total} for this month, as the automation list shows it."""
    groups = {}
    for row in _rows(owner, month or _month()):
        if row.automation:
            groups.setdefault(row.automation, []).append(row)
    return {automation: _total(rows) for automation, rows in groups.items()}


def month_summary(owner, month=None):
    rows = _rows(owner, month or _month())
    providers = {}
    for row in rows:
        providers.setdefault(row.provider, []).append(row)
    return {
        'all': _total(rows),
        'chats': _total([row for row in rows if not row.automation]),
        'automations': _total([row for row in rows if row.automation]),
        # KS2: part of „automations“, named on their own.
        'learn': _total([row for row in rows if row.automation == LEARN]),
        'jobs': _total([row for row in rows if row.automation == JOB]),
        'mail': _total([row for row in rows if row.automation == MAIL]),
        'providers': {name: _total(items) for name, items in sorted(providers.items())},
    }


MAX_CAP = 10_000.0  # US dollars; more than that is a typing mistake


def set_cap(owner, usd):
    """The most this person's automations may cost in a month, in US dollars (whole cents); None: no cap."""
    with _lock, _database.SessionLocal() as db:
        init_store(db)
        if usd is None:
            db.query(SpendingCap).filter_by(owner=owner).delete()
        else:
            if (value := amount(usd, high=MAX_CAP)) is None:
                raise ValueError('cap')
            db.merge(SpendingCap(owner=owner, cents=round(value * 100)))
        db.commit()


def cap(owner):
    """The person's cap in US dollars, or None."""
    with _database.SessionLocal() as db:
        row = db.get(SpendingCap, owner) if _kept(db, SpendingCap) else None
        return None if row is None else row.cents / 100


def _spent_by_plans(owner):
    """This month's costs of the automations the cap can stop, deleted ones included: „Automatisch lernen“ and the
    mail rules have their own switches and count on their own."""
    return _total([row for row in _rows(owner, _month()) if row.automation not in ('', LEARN, MAIL)])


def cap_reached(owner):
    """Whether this month's cap for what runs by itself is used up."""
    limit = cap(owner)
    return limit is not None and _spent_by_plans(owner)['usd'] >= limit


def cap_state(owner):
    limit, spent = cap(owner), _spent_by_plans(owner)
    return {
        'limit': limit,
        'spent': spent['usd'],
        # Answers without a known price are in no sum; the page says so next to the cap.
        'unknown': spent['unknown'],
        'reached': limit is not None and spent['usd'] >= limit,
    }


# Runs that passed the cap and have not ended yet: owner -> {token: what each will probably cost}. Their answers are not
# counted yet, so runs starting at the same moment (several at 08:00) would all pass a cap only one of them fits under.
_held = {}
_held_lock = threading.Lock()


def _held_for(owner):
    return sum(list((_held.get(owner) or {}).values()))


def over_cap(owner, kind, record):
    """Why a run with this model may not start under the person's cap, as one sentence; '' when it may.

    ``kind``: as in ``expected``. A run also stays out when it would as a rule take the month past the cap. What runs
    going on right now will probably cost counts as spent already (``claim``)."""
    limit = cap(owner)
    if limit is None:
        return ''
    spent = _spent_by_plans(owner)['usd'] + _held_for(owner)
    said = f'Deine Monatsgrenze von {_exact(limit)} für Automationen'
    if spent >= limit:
        return f'{said} ist erreicht. Nächsten Monat geht es von selbst weiter.'
    if spent + (expected(owner, kind, record)['usd'] or 0.0) > limit:
        so_far = in_words(spent) if spent else 'nichts'
        return f'{said} reicht für diesen Durchgang voraussichtlich nicht mehr (bisher {so_far} ausgegeben).'
    return ''


def claim(owner, kind, record):
    """``over_cap`` for a run that starts now: (sentence, None) when it may not, else ('', token). Its expected cost
    stays set aside until ``release(owner, token)``, when its answer is counted."""
    with _held_lock:
        if text := over_cap(owner, kind, record):
            return text, None
        token = object()
        _held.setdefault(owner, {})[token] = expected(owner, kind, record)['usd'] or 0.0
        return '', token


def release(owner, token):
    with _held_lock:
        held = _held.get(owner, {})
        held.pop(token, None)
        if not held:
            _held.pop(owner, None)


def _exact(usd):
    """An amount the person typed: „50 Cent“, „5 $“, „2,50 $“."""
    cents = round(usd * 100)
    if cents < 100:
        return f'{cents} Cent'
    return f'{cents // 100} $' if cents % 100 == 0 else f'{usd:.2f} $'.replace('.', ',')


def parse_key(payload):
    """What GET /api/v1/key says about the key, every value checked; None for unknown or unusable."""
    data = payload.get('data') if isinstance(payload, dict) else None
    data = data if isinstance(data, dict) else {}
    daily = data.get('free_model_daily_requests')
    free = None
    if isinstance(daily, dict):
        values = {name: daily.get(name) for name in ('used', 'limit', 'remaining')}
        if all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 1_000_000 for v in values.values()):
            free = values
    return {
        'free_tier': data.get('is_free_tier') is True,
        'limit': amount(data.get('limit')),
        'limit_remaining': amount(data.get('limit_remaining'), low=-_MAX_MONEY),
        'usage_monthly': amount(data.get('usage_monthly')),
        'free_requests': free,
    }


def _account_view(info):
    remaining = info['limit_remaining']
    free = info['free_requests']
    low = remaining is not None and remaining < LOW_CREDIT
    free_low = bool(info['free_tier'] and free and free['remaining'] < LOW_FREE_REQUESTS)
    return {
        'state': 'ok',
        'free_tier': info['free_tier'],
        'remaining': round(remaining, 4) if remaining is not None else None,
        'limit': round(info['limit'], 4) if info['limit'] is not None else None,
        'month': round(info['usage_monthly'], 4) if info['usage_monthly'] is not None else None,
        'free_requests': free,
        'low': low and not info['free_tier'],
        'empty': remaining is not None and remaining <= 0,
        'free_low': free_low,
    }


_accounts = {}


def _key_error(status):
    if status is None:
        return 'Keine Verbindung zu OpenRouter. Das Guthaben zeigt MyAI, sobald dein Gerät wieder im Internet ist.'
    if status in (401, 403):
        return 'OpenRouter kennt den gespeicherten Schlüssel nicht mehr. Trag ihn unter „KI verbinden“ neu ein.'
    if status == 429:
        return 'OpenRouter meldet gerade zu viele Anfragen. Das Guthaben zeigt MyAI in ein paar Minuten.'
    return 'OpenRouter nennt das Guthaben gerade nicht. MyAI fragt in ein paar Minuten noch einmal.'


async def _fetch(target, key, limit):
    from myai.app.network import network_access
    import httpx

    # The client's own limit counts per read; an answer that only drips must not hold up the costs page.
    async with asyncio.timeout(20), httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=10.0) as client:
        with network_access(target):
            headers = {'Authorization': f'Bearer {key}'} if key else {}
            async with client.stream('GET', target, headers=headers) as response:
                if response.status_code != 200:
                    return None, response.status_code
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data.extend(chunk)
                    if len(data) > limit:
                        return None, 0
    return json.loads(data), 200


def _ask(key):
    """In a worker thread with its own loop: the name lookup of network_access never blocks the app."""
    import httpx

    try:
        payload, status = asyncio.run(_fetch(OPENROUTER + '/key', key, ACCOUNT_LIMIT))
        return _account_view(parse_key(payload)) if payload is not None else _error_view(status)
    except (httpx.TransportError, OSError):
        return _error_view(None)
    except Exception:  # noqa: BLE001 - any other failure is "no answer", never shown raw
        return _error_view(0)


def _error_view(status):
    return {'state': 'error', 'message': _key_error(status)}


_locks = {}


def _owner_lock(owner):
    key = (owner, id(asyncio.get_running_loop()))
    if key not in _locks:
        _locks[key] = asyncio.Lock()
    return _locks[key]


async def openrouter_account(owner, *, ask=True):
    """The key's view, asked from OpenRouter at most every five minutes; None without an OpenRouter key.

    ask=False only returns what is already known and never goes to the network.
    """
    from myai.assistant import read_provider

    record = await asyncio.to_thread(read_provider, owner, 'openrouter')
    if not record or not record.get('key') or record.get('base_url') != OPENROUTER:
        return None
    digest = hashlib.sha256(record['key'].encode()).hexdigest()
    async with _owner_lock(owner):
        cached = _accounts.get(owner)
        now = time.monotonic()
        if cached and cached['digest'] == digest:
            if ask and now < cached['until']:
                return cached['view']
            # Without asking, a known view is shown for an hour at most, never yesterday's numbers.
            if not ask and now - cached['at'] < STALE_SECONDS:
                return cached['view']
        if not ask:
            return None
        view = await asyncio.to_thread(_ask, record['key'])
        failures = (
            (cached['failures'] + 1 if cached and cached['digest'] == digest else 1) if view['state'] != 'ok' else 0
        )
        seconds = ERROR_SECONDS if failures == 1 else ACCOUNT_SECONDS
        now = time.monotonic()
        _accounts[owner] = {'until': now + seconds, 'at': now, 'digest': digest, 'view': view, 'failures': failures}
        return view


_prices_asked = {}


async def load_prices(owner, providers):
    """The price lists for the providers in use, each asked at most once a day. True when a list came."""
    loaded = False
    if 'together' in providers:
        loaded = await _load_list(owner, 'together', ['together'])
    if direct := [name for name in _LISTED_AS if name in providers]:
        loaded = await _load_list(owner, 'openrouter', direct) or loaded
    return loaded


async def _load_list(owner, source, providers):
    from myai.assistant import _PROVIDER_SPECS, read_provider

    key = None
    for provider in providers:
        record = await asyncio.to_thread(read_provider, owner, provider)
        if record and record.get('key') and record.get('base_url') == _PROVIDER_SPECS[provider]['base_url']:
            key = record['key']
    if not key:
        return False
    async with _owner_lock(owner):
        asked = _prices_asked.get((owner, source))
        if asked is not None and time.monotonic() - asked < PRICES_SECONDS:
            return False
        _prices_asked[owner, source] = time.monotonic()
        # OpenRouter's list is public: it gets no key, least of all another provider's.
        key = key if source in _OWN_LIST else None
        prices = await asyncio.to_thread(_ask_prices, source, _PROVIDER_SPECS[source]['base_url'] + '/models', key)
        if prices:
            await asyncio.to_thread(save_prices, owner, prices, source)
    return bool(prices)


def _ask_prices(source, target, key):
    from myai.model_catalog import together_choices

    try:
        payload, _ = asyncio.run(_fetch(target, key, PRICES_LIMIT))
        entries = payload.get('data') if isinstance(payload, dict) else payload
        ids = [item['id'] for item in entries if isinstance(item, dict) and isinstance(item.get('id'), str)]
        if source == 'together':
            return together_prices(together_choices(entries, ids)['prices'])
        return catalog_prices(entries, ids)
    except Exception:  # noqa: BLE001 - without a list the price simply stays unknown
        return {}


def in_use(owner):
    """Whether OpenRouter is used now: chat model, a task's model, a personality or an automation."""
    from myai.assistant import _owner_preferences
    from myai.schedules import Schedule

    prefs = _owner_preferences(owner)
    roles = prefs.get('myai_model_roles')
    if isinstance(roles, dict) and any(
        isinstance(b, dict) and b.get('provider') == 'openrouter' for b in roles.values()
    ):
        return True
    personas = prefs.get('myai_persona_models')
    if isinstance(personas, dict) and 'openrouter' in personas.values():
        return True
    with _database.SessionLocal() as db:
        return db.query(Schedule.id).filter_by(owner=owner, provider='openrouter').first() is not None


def forget_account(owner=None):
    if owner is None:
        _accounts.clear()
        _payment.clear()
        _prices_asked.clear()
    else:
        _accounts.pop(owner, None)
        _payment.pop(owner, None)
        for asked in [asked for asked in _prices_asked if asked[0] == owner]:
            _prices_asked.pop(asked)


@router.get('/api/myai/assistant/costs')
async def costs(request: Request, open: bool = False, chat: str = ''):
    """open: Einstellungen → Modelle is open; chat: the provider the chat uses right now (a hint)."""
    from myai.assistant import _PROVIDER_SPECS, _owner

    owner = _owner(request)
    ask = open or chat == 'openrouter' or await asyncio.to_thread(in_use, owner)
    account = await openrouter_account(owner, ask=ask)
    summary = await asyncio.to_thread(month_summary, owner)
    # Asked again by itself while such a provider is used; never by a page that only lies open.
    if (open or chat) and await load_prices(owner, {chat, *summary['providers']}):
        summary = await asyncio.to_thread(month_summary, owner)
    for name, total in summary['providers'].items():
        spec = _PROVIDER_SPECS.get(name)
        total['label'] = spec['label'] if spec and name != 'custom' else 'Eigener Anbieter'
    return {
        'month': _month(),
        'device': summary,
        'openrouter': account,
        'payment_required': payment_required(owner),
        'credits_page': CREDITS_PAGE,
        'keys_page': KEYS_PAGE,
        'low_credit': LOW_CREDIT,
    }


@router.get('/api/myai/assistant/costs/estimate')
def estimated(
    request: Request,
    kind: Literal['research', 'automation'],
    provider: Annotated[str, Query(max_length=40)] = '',
    model: Annotated[str, Query(max_length=120)] = '',
    base_url: Annotated[str, Query(max_length=2048)] = '',
    deep: bool = False,
    persona: Annotated[str, Query(max_length=100)] = '',
):
    """What a research or one run of an automation will probably cost; ``usd`` None: nobody knows.

    With ``model``: exactly that connected model (a research). Otherwise an automation's: ``provider`` or, without
    one, the main model; ``deep``: an automation that researches thoroughly; ``persona``: its personality, which may
    answer with a model of its own.
    """
    from myai.assistant import _owner, _owner_preferences, read_provider
    from myai.model_roles import connected_model
    from myai.schedules import _model

    owner = _owner(request)
    if model:
        record = connected_model(owner, {'provider': provider, 'model': model, 'base_url': base_url})
    else:
        try:
            item = {'provider': provider, 'research': 'deep' if deep else '', 'persona': persona}
            record = _model(owner, item, _owner_preferences(owner))
        except HTTPException:
            record = None
        if record and not record.get('base_url'):
            record = read_provider(owner, record['provider'])
    if not record:
        return {'usd': None, 'free': False}
    return expected(owner, 'research' if deep else kind, record)


@router.get('/api/myai/assistant/sessions/{session_id}/costs')
def chat_costs(session_id: Annotated[str, Path(max_length=128)], request: Request):
    from myai.assistant import _owner

    total = chat_total(_owner(request), session_id)
    if total is None:
        raise HTTPException(404, 'Chat nicht gefunden')
    return total


@router.post('/api/myai/assistant/data/clear/usage')
async def clear_usage(request: Request):

    from myai.assistant import _owner
    from myai.app.backup_gate import BackupBusy, gate

    owner = _owner(request)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get('confirm') != 'LEEREN':
        raise HTTPException(422, 'Bitte zur Bestätigung LEEREN eingeben.')
    try:
        with gate.request():
            return {'removed': await asyncio.to_thread(clear, owner)}
    except BackupBusy as error:
        raise HTTPException(409, str(error)) from None
