"""Validated context limits and model choices (OpenRouter, Together AI) from explicitly requested provider catalogs.

OpenRouter's model-list schema documents the top-level context_length field:
https://openrouter.ai/docs/api/api-reference/models/get-models
Together AI's SDK defines the same optional integer on ModelObject:
https://github.com/togethercomputer/together-python/blob/main/src/together/types/models.py
"""

import re

_TOGETHER_ENDPOINTS = ('https://api.together.xyz/v1', 'https://api.together.ai/v1')


def catalog_windows(provider, base_url, entries, accepted_ids):
    if not (
        (provider == 'openrouter' and base_url == 'https://openrouter.ai/api/v1')
        or (provider == 'together' and base_url in _TOGETHER_ENDPOINTS)
    ):
        return {}
    if not isinstance(entries, list):
        return {}
    accepted = set(accepted_ids)
    counts = {}
    windows = {}
    for item in entries[:5000]:
        if not isinstance(item, dict):
            continue
        model = item.get('id')
        if not isinstance(model, str) or model not in accepted:
            continue
        counts[model] = counts.get(model, 0) + 1
        value = item.get('context_length')
        if isinstance(value, int) and not isinstance(value, bool) and 1024 <= value <= 2000000:
            windows[model] = value
    # Ambiguous duplicate records cannot safely describe a single model.
    return {model: value for model, value in windows.items() if counts[model] == 1}


# Together AI: windows that the provider's own model page names for exactly these model ids ("Context length" column,
# https://docs.together.ai/docs/serverless/models, read 16.12.2026). They hold only on Together's own endpoints; no
# other host and no other model id, not even a sibling or "DeepSeek" in general, inherits them.
_TOGETHER_WINDOWS = {
    'deepseek-ai/DeepSeek-V4.1-Flash': 1000000,
    'deepseek-ai/DeepSeek-V4.1-Flash-1017': 1000000,
    'deepseek-ai/DeepSeek-V4.1-Flash-1017-fast': 1000000,
    'deepseek-ai/DeepSeek-V4.1-Flash-1017-spot': 1000000,
    'deepseek-ai/DeepSeek-V4.1-Flash-1214': 1000000,
    'deepseek-ai/DeepSeek-V4.1-Flash-1214-fast': 1000000,
    'deepseek-ai/DeepSeek-V4.1-Flash-1214-spot': 1000000,
}


# The same for DeepSeek's own endpoint (https://api-docs.deepseek.com/quick_start/pricing, read 23.12.2026).
_DEEPSEEK_WINDOWS = {'deepseek-flash': 1000000, 'deepseek-v4-pro': 1000000}


def documented_window(base_url, model):
    """The window the provider's documentation names for this exact model on its own endpoint, else None."""
    if base_url == 'https://api.deepseek.com/v1' and isinstance(model, str):
        return _DEEPSEEK_WINDOWS.get(model)
    if base_url not in _TOGETHER_ENDPOINTS or not isinstance(model, str):
        return None
    return _TOGETHER_WINDOWS.get(model)


_EVERYDAY = re.compile(r'^(google/gemini-|openai/gpt-|anthropic/).*(flash|mini|haiku)')
_NOT_EVERYDAY = re.compile(r'lite|nano|image|audio|preview|exp|search|research|realtime')


def openrouter_choices(entries, accepted_ids):
    """Free and paid chat models and one suggestion each, only from OpenRouter's own list data.

    Free means the price fields say "0" (or the id ends in ":free"). A suggestion is a text model
    that can use tools, because calendar, mail and tasks need them: the newest free one, and the
    newest small everyday model of the large vendors for paid use (else the newest tool model under
    1 $ per million input tokens). Nothing is added that the list does not contain.
    """
    if not isinstance(entries, list):
        return {'free': [], 'paid': [], 'names': {}, 'recommended': {'free': None, 'paid': None}}
    accepted = set(accepted_ids)
    free, paid, names, rows = [], [], {}, {}
    for item in entries[:5000]:
        if not isinstance(item, dict):
            continue
        model = item.get('id')
        if not isinstance(model, str) or model not in accepted or model in rows:
            continue
        architecture = item.get('architecture')
        outputs = architecture.get('output_modalities') if isinstance(architecture, dict) else None
        if isinstance(outputs, list) and 'text' not in outputs:
            continue
        pricing = item.get('pricing') if isinstance(item.get('pricing'), dict) else {}
        prompt, completion = pricing.get('prompt'), pricing.get('completion')
        is_free = model.endswith(':free') or (prompt == '0' and completion in (None, '0'))
        try:
            price = float(prompt)
        except (TypeError, ValueError):
            price = None
        if not is_free and (price is None or price <= 0):
            continue  # routers and unpriced entries are no plain choice
        name = item.get('name')
        if isinstance(name, str) and name.strip() and len(name) <= 120 and not any(ord(c) < 32 for c in name):
            names[model] = name.strip()
        parameters = item.get('supported_parameters')
        created = item.get('created')
        context = item.get('context_length')
        rows[model] = {
            'tools': isinstance(parameters, list) and 'tools' in parameters,
            'created': created if isinstance(created, int) and not isinstance(created, bool) else 0,
            'context': context if isinstance(context, int) and not isinstance(context, bool) else 0,
            'price': price or 0.0,
        }
        (free if is_free else paid).append(model)

    def newest(models):
        return max(models, key=lambda model: (rows[model]['created'], model), default=None)

    tool_free = [model for model in free if rows[model]['tools'] and rows[model]['context'] >= 16000]
    tool_paid = [model for model in paid if rows[model]['tools']]
    everyday = [model for model in tool_paid if _EVERYDAY.match(model) and not _NOT_EVERYDAY.search(model)]
    cheap = [model for model in tool_paid if rows[model]['price'] <= 0.000001]
    return {
        'free': free,
        'paid': paid,
        'names': names,
        'recommended': {'free': newest(tool_free) or newest(free), 'paid': newest(everyday) or newest(cheap)},
    }


# Together AI: a checked short list (Funktionsprüfung 3.12.2026, calendar, mail and tasks with tools).
# The suggestion is for everything; it appears only when the
# account's own model list contains it; the first match counts.
_TOGETHER_SUGGESTION = ('deepseek-ai/DeepSeek-V4.1-Flash-1017', 'deepseek-ai/DeepSeek-V4.1-Flash')
# Together's list also holds image, speech and search helpers; they cannot answer in the chat.
_TOGETHER_NOT_CHAT = {'image', 'embedding', 'rerank', 'moderation', 'audio', 'transcribe', 'video', 'tts', 'stt'}
_MAX_PRICE_PER_MILLION = 1000.0


def _per_million(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if 0 <= value <= _MAX_PRICE_PER_MILLION else None


def together_choices(entries, accepted_ids):
    """Chat models of a Together AI list, the suggested one, and list prices.

    Prices are Together's own `pricing.input`/`pricing.output` (US dollars per million tokens), shown
    only when both are clean numbers and not both zero; behind them `pricing.cached_input`, if it is named. Nothing is added that the list does not contain.
    """
    empty = {'all': [], 'names': {}, 'prices': {}, 'suggested': None}
    if not isinstance(entries, list):
        return empty
    accepted = set(accepted_ids)
    counts, rows = {}, {}
    for item in entries[:5000]:
        if not isinstance(item, dict):
            continue
        model = item.get('id')
        if not isinstance(model, str) or model not in accepted:
            continue
        counts[model] = counts.get(model, 0) + 1
        kind = item.get('type')
        if isinstance(kind, str) and kind.lower() in _TOGETHER_NOT_CHAT:
            continue
        rows[model] = item
    # A model listed twice has no single name or price.
    rows = {model: item for model, item in rows.items() if counts[model] == 1}
    names, prices = {}, {}
    for model, item in rows.items():
        name = item.get('display_name')
        if isinstance(name, str) and name.strip() and len(name) <= 120 and not any(ord(c) < 32 for c in name):
            names[model] = name.strip()
        pricing = item.get('pricing') if isinstance(item.get('pricing'), dict) else {}
        pair = [_per_million(pricing.get('input')), _per_million(pricing.get('output'))]
        cached = _per_million(pricing.get('cached_input'))
        if None not in pair and any(pair):
            prices[model] = pair if cached is None else [*pair, cached]
    suggested = next((model for model in _TOGETHER_SUGGESTION if model in rows), None)
    return {
        'all': [model for model in accepted_ids if model in rows],
        'names': names,
        'prices': prices,
        'suggested': suggested,
    }
