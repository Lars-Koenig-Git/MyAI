"""Honest context estimates for the existing foreground model request.

No provider probe is made just to paint the meter. A cached discovered window
or Odysseus' existing model table can supply a limit; unknown stays unknown.
"""

import json
import hashlib
from urllib.parse import urlsplit
from contextvars import ContextVar

from myai.engine.model_context import estimate_tokens
from myai.model_catalog import documented_window

window_override = ContextVar('myai_context_window_override', default=None)
# Compaction target while a model's window is unknown. Hosted chat models offer
# far more; a smaller local server rejects the request, and MyAI then compacts.
UNKNOWN_WINDOW_TARGET = 32000


_HOSTED = {
    'api.openai.com',
    'api.anthropic.com',
    'generativelanguage.googleapis.com',
    'api.together.xyz',
    'api.together.ai',
    'api.deepseek.com',
    'api.mistral.ai',
    'api.groq.com',
    'openrouter.ai',
    'api.fireworks.ai',
    'api.x.ai',
}
# What older models write at most, whatever their window. A refusal makes the agent loop ask again with
# LEAST_ANSWER_TOKENS, so this list need not be complete.
_ANSWER_LIMITS = {
    'gpt-4-turbo': 4096,
    'gpt-4o': 16384,
    'claude-3-opus': 4096,
    'claude-3-sonnet': 4096,
    'claude-3-haiku': 4096,
    'claude-3-5': 8192,
    'claude-3.5': 8192,
    'gemini-1.5': 8192,
    'gemini-2.0': 8192,
    'command-r': 4096,
}
LEAST_ANSWER_TOKENS = 4096
THINKING_ROOM = 8000
LEAST_REPLY_ROOM = 1024


def useful_reserve(window, reserve):
    """The reply room worth keeping free before anything is summarized or shortened.

    A small window gives up part of a large reserve (at most a quarter of it, but never below 1024 tokens);
    a large window keeps the whole reserve. The agent loop may still lower it further as a last resort.
    """
    if not window or not reserve:
        return reserve
    return min(reserve, max(LEAST_REPLY_ROOM, window // 4))


def _hosted(base_url):
    return (urlsplit(base_url).hostname or '') in _HOSTED


def answer_tokens(model, base_url, window):
    """How many tokens one answer may take, the model's thinking included.

    A small or unknown local model keeps 4096, so the question still fits into its window.
    """
    if not window:
        tokens = 8192 if _hosted(base_url) else LEAST_ANSWER_TOKENS
    else:
        steps = ((200_000, 32000), (128_000, 16384), (64_000, 8192))
        tokens = next((tokens for least, tokens in steps if window >= least), LEAST_ANSWER_TOKENS)
    name = model.lower()
    return min([tokens, *(limit for part, limit in _ANSWER_LIMITS.items() if part in name)])


def with_thinking_room(record, tokens):
    """The limit for a short answer of ``tokens``: a hosted model may think before it writes, and what it thinks
    counts within the limit. Only what it really writes is paid. A small model of one's own keeps the plain limit."""
    window, _ = window_info(record)
    if not _hosted(record['base_url']) and (window or 0) < 32_000:
        return tokens
    return max(tokens, min(tokens + THINKING_ROOM, answer_tokens(record['model'], record['base_url'], window)))


def readable_tokens(record):
    """How much the model can take in at once; a small window gives up some of its reserve for the answer."""
    state = snapshot([], record)
    return max(state['input_budget'], (state['context_length'] or 0) * 2 // 3)


def reading_chars():
    """How much of a long text the answering model gets in one piece."""
    record = window_override.get()
    if not isinstance(record, dict):
        return 12000
    return max(4000, min(20000, int(readable_tokens(record) * 0.15 / 0.3)))


def _input_breakdown(messages, tool_tokens):
    """Partition the local estimate without counting a message twice."""
    breakdown = dict.fromkeys(('instructions', 'conversation', 'summary', 'sources', 'tool_exchange'), 0)
    breakdown['tool_schemas'] = tool_tokens
    for message in messages:
        meta = message.get('metadata')
        meta = meta if isinstance(meta, dict) else {}
        source = meta.get('source')
        if message.get('role') == 'tool' or message.get('tool_calls') or source == 'tool execution results':
            group = 'tool_exchange'
        elif meta.get('context_kind') == 'summary':
            group = 'summary'
        elif meta.get('trusted') is not None:
            group = 'sources'
        elif message.get('role') in ('system', 'developer'):
            group = 'instructions'
        else:
            group = 'conversation'
        breakdown[group] += estimate_tokens((message,))
    return breakdown


def target_key(record):
    provider = record.get('provider')
    scoped = window_override.get()
    if (
        provider is None
        and isinstance(scoped, dict)
        and all(scoped.get(k) == record.get(k) for k in ('base_url', 'model'))
    ):
        provider = scoped.get('provider')
    return hashlib.sha256(((provider or '') + '\n' + record['base_url'] + '\n' + record['model']).encode()).hexdigest()


def window_info(record):
    from myai.engine import model_context

    override = record.get('context_window')
    scoped = window_override.get()
    if isinstance(scoped, dict) and target_key(scoped) == target_key(record):
        override = scoped.get('context_window')
    if isinstance(override, int) and not isinstance(override, bool) and 1024 <= override <= 2000000:
        return override, 'user_setting'
    catalog = record.get('catalog_window')
    if isinstance(scoped, dict) and target_key(scoped) == target_key(record):
        catalog = scoped.get('catalog_window')
    if isinstance(catalog, int) and not isinstance(catalog, bool) and 1024 <= catalog <= 2000000:
        return catalog, 'provider_cache'
    # Baseline model tables do not prove the configured window of a local or
    # arbitrary compatible server. Use only discovered limits for that lane.
    hosted = _hosted(record['base_url'])
    cached = model_context._context_cache.get((record['base_url'], record['model']))
    # The legacy cache lacks owner and provider in its key. MyAI records have
    # a provider and must not inherit another user's discovered value.
    scoped_provider = (
        scoped.get('provider') if isinstance(scoped, dict) and target_key(scoped) == target_key(record) else None
    )
    if (
        hosted
        and record.get('provider') is None
        and scoped_provider is None
        and cached
        and cached[1]
        and isinstance(cached[0], int)
        and cached[0] > 0
    ):
        return cached[0], 'provider_cache'
    # Documented per exact model and endpoint; it also serves installs that saved no catalog value.
    documented = documented_window(record['base_url'], record['model'])
    if documented:
        return documented, 'model_table'
    known = model_context._lookup_known(record['model']) if hosted else None
    return (known, 'model_table') if known else (None, 'unknown')


def snapshot(messages, record, *, max_tokens=4096, tools=None, phase='prepared'):
    from myai.engine.context_budget import (
        compute_input_token_budget,
        budget_is_explicit,
        DEFAULT_BUDGET,
        DEFAULT_HARD_MAX,
    )
    from myai.engine.settings import get_setting

    window, source = window_info(record)
    reserve = max(1, int(max_tokens or 4096))
    configured = int(get_setting('agent_input_token_budget', DEFAULT_BUDGET) or DEFAULT_BUDGET)
    cap = int(get_setting('agent_input_token_hard_max', DEFAULT_HARD_MAX) or DEFAULT_HARD_MAX)
    allowance = compute_input_token_budget(configured, window or 0, budget_is_explicit(configured), hard_max=cap)
    if not window and not budget_is_explicit(configured):
        # Instructions and tool descriptions alone come close to the small
        # Odysseus default, which made every turn start a paid summary.
        allowance = max(allowance, min(UNKNOWN_WINDOW_TARGET, cap))
    # A budget is a policy bound, not evidence of the model's physical window.
    input_budget = max(0, min(allowance, window - reserve)) if window else allowance
    tool_tokens = (
        estimate_tokens([{'role': 'system', 'content': json.dumps(tools, ensure_ascii=False)}]) if tools else 0
    )
    breakdown = _input_breakdown(messages, tool_tokens)
    images = any(
        isinstance(m.get('content'), list)
        and any(isinstance(b, dict) and b.get('type') in {'image_url', 'image'} for b in m['content'])
        for m in messages
    )
    used = sum(breakdown.values())
    explicit = budget_is_explicit(configured)
    if window or explicit:
        hard_budget = input_budget
        hard_budget_source = 'configured_budget' if explicit and input_budget == configured else 'model_window'
        reason = 'input_budget' if used > hard_budget else None
    else:
        # The unknown-window default is a compaction target, not a known
        # capacity. Keep the independent auto safety ceiling enforceable.
        hard_budget = max(1, cap)
        hard_budget_source = 'auto_hard_max'
        reason = 'hard_max' if used > hard_budget else None
    return {
        'model': record['model'],
        'provider': record.get('provider'),
        'phase': phase,
        'target': target_key(record),
        'input_tokens': used,
        'tool_tokens': tool_tokens,
        'input_breakdown': breakdown,
        'output_reserve': reserve,
        'context_length': window,
        'window_source': source,
        'input_budget': input_budget,
        'remaining_tokens': max(0, window - used - reserve) if window else None,
        'context_percent': round(100 * used / window, 1) if window else None,
        'estimated': True,
        'images_unaccounted': images,
        'complete': not images,
        'over_budget': used > input_budget,
        'blocking': reason is not None,
        'reason': reason,
        'hard_budget': hard_budget,
        'hard_budget_source': hard_budget_source,
    }
