"""Connect the existing iterative researcher to this request's approved transports."""

import asyncio
from contextlib import aclosing
import json
import time

from fastapi import HTTPException

from myai import prompts
from myai.assistant import _safe_model_error
from myai.assistant_context import WEB_DISABLED, active_web_request, approved_model, seconds_left
from myai.context_usage import with_thinking_room
from myai.search_settings import BRAVE_KEY_REQUIRED, search_available, search_setup_message
from myai.specialists import MAX_RESEARCH_TASK
from myai.web_access import execute_fetch, execute_search
from myai.engine.deep_research import DeepResearcher, MAX_REPORT_CONTINUATIONS, ResearchOutputLimit
from myai.engine.endpoint_resolver import build_headers
from myai.engine.llm_core import stream_llm
from myai.engine.prompt_security import UNTRUSTED_CONTEXT_POLICY

MAX_MODEL_OUTPUT_CHARS = 24000
MAX_REPORT_CHARS = MAX_MODEL_OUTPUT_CHARS * (1 + MAX_REPORT_CONTINUATIONS)


async def run_deep_research(
    owner, record, task, language_instruction='', progress=None, *, final_context=(), current_final_context=None
):
    """Run one request-bound research job, returning the agent tool result shape."""

    def fail(message):
        return {'error': message, 'exit_code': 1, 'sources': []}

    request = active_web_request(owner)
    if request is None:
        return fail(WEB_DISABLED)
    if (
        not isinstance(record, dict)
        or approved_model.get() != (record.get('base_url'), record.get('model'))
        or not record.get('base_url')
        or not record.get('model')
        or not isinstance(record.get('key'), str)
    ):
        return fail('Das Recherchemodell ist für diesen Auftrag nicht freigegeben.')
    if not isinstance(task, str) or not task.strip() or len(task) > MAX_RESEARCH_TASK:
        return fail('Bitte einen konkreten, begrenzten Rechercheauftrag angeben.')
    if not search_available(owner):
        return {**fail(search_setup_message(owner)), 'code': BRAVE_KEY_REQUIRED}

    errors = []
    fetch_errors = {}
    search_errors = []
    successful_searches = 0
    search_key_missing = False
    start = time.monotonic()
    left = seconds_left()
    # The enclosing chat ends after 900 seconds; from a chat only the time left for its steps counts.
    limit = 900 if left is None else max(1, min(900, left))
    headers = build_headers(record['key'], record['base_url'])

    async def llm(messages, temperature, max_tokens, timeout):
        if active_web_request(owner) is None:
            raise PermissionError(WEB_DISABLED)
        remaining = limit - (time.monotonic() - start)
        if remaining <= 0:
            raise TimeoutError('Recherchezeit abgelaufen')
        prompt = [{'role': 'system', 'content': UNTRUSTED_CONTEXT_POLICY + '\n' + language_instruction}] + messages
        parts, size, done = [], 0, False
        failure_detail = None
        try:
            async with asyncio.timeout(min(timeout, remaining)):
                async with aclosing(
                    stream_llm(
                        record['base_url'],
                        record['model'],
                        prompt,
                        headers=headers,
                        temperature=temperature,
                        max_tokens=with_thinking_room(record, max_tokens),
                        timeout=timeout,
                    )
                ) as stream:
                    async for chunk in stream:
                        if chunk.startswith('event: error'):
                            data_line = next(
                                (line[6:] for line in chunk.splitlines() if line.startswith('data: ')), '{}'
                            )
                            event = json.loads(data_line)
                        elif chunk.startswith('data: [DONE]'):
                            done = True
                            continue
                        elif chunk.startswith('data: '):
                            event = json.loads(chunk[6:])
                        else:
                            continue
                        if (
                            chunk.startswith('event: error')
                            or event.get('error')
                            or event.get('code') == 'incomplete_output'
                        ):
                            failure_detail = _safe_model_error(event)
                            if event.get('code') == 'incomplete_output' and event.get('finish_reason') in (
                                'length',
                                'max_tokens',
                                'max_output_tokens',
                            ):
                                raise ResearchOutputLimit(failure_detail, partial_output=''.join(parts))
                            raise ValueError(failure_detail)
                        delta = event.get('delta')
                        if isinstance(delta, str) and not event.get('thinking'):
                            size += len(delta)
                            if size > MAX_MODEL_OUTPUT_CHARS:
                                raise ResearchOutputLimit(
                                    'Der Bericht überschreitet die Größenbegrenzung von MyAI.',
                                    partial_output=''.join(parts),
                                )
                            parts.append(delta)
            result = ''.join(parts).strip()
            if not done:
                failure_detail = _safe_model_error({'code': 'incomplete_output', 'finish_reason': 'stream_closed'})
                raise ValueError(failure_detail)
            if not result:
                raise ValueError('Modell lieferte keine Antwort')
            return result
        except (asyncio.CancelledError, ResearchOutputLimit):
            raise
        except HTTPException as error:  # the provider was removed or changed (connection_check)
            errors.append(str(error.detail))
            raise
        except TimeoutError:
            errors.append('Die Modellanfrage hat das Zeitlimit erreicht.')
            raise
        except Exception:
            errors.append(failure_detail or 'Modellanfrage fehlgeschlagen oder blieb leer')
            raise

    async def search(query):
        nonlocal search_key_missing, successful_searches
        if time.monotonic() - start > limit:
            return []
        result = await execute_search(json.dumps({'query': query}), None)
        if result.get('exit_code') != 0:
            search_key_missing |= result.get('code') == BRAVE_KEY_REQUIRED
            detail = result.get('error', 'Websuche fehlgeschlagen')
            errors.append(detail)
            search_errors.append(detail)
            researcher._last_search_error = detail
            return []
        successful_searches += 1
        provider = result.get('provider', 'brave')
        if provider not in researcher.providers_used:
            researcher.providers_used.append(provider)
        return result.get('sources', [])

    async def fetch(url):
        if time.monotonic() - start > limit:
            return {'success': False}
        result = await execute_fetch(json.dumps({'url': url}), None)
        if result.get('exit_code') != 0:
            fetch_errors[url] = result.get('error', 'Seite konnte nicht gelesen werden')
            return {'success': False, 'retryable': result.get('retryable') is True}
        text = result.get('output', '').split('\n\n<!-- SOURCES:', 1)[0]
        if text:
            fetch_errors.pop(url, None)
        sources = result.get('sources') or []
        return {'success': bool(text), 'content': text[:12000], 'title': sources[0].get('title', '') if sources else ''}

    def evaluated_sources():
        sources = {}
        for finding in researcher.findings:
            url = finding.get('url')
            if url and url not in sources:
                sources[url] = {'url': url, 'title': finding.get('title') or url}
        return list(sources.values())

    def emit(event):
        if event.get('code') == 'report_output_limit':
            errors.append('Der Schlussbericht hat das Ausgabelimit erreicht')
        if event.get('phase') == 'error' and not search_errors:
            errors.append(event.get('message') or 'Recherche unvollständig')
        if progress is not None:
            if event.get('phase') == 'reading' and event.get('new_sources'):
                event = {**event, 'evaluated_sources': evaluated_sources()}
            progress(event)

    async def write_report(messages, **options):
        if not final_context:
            return await llm(messages, **options)
        context = current_final_context(final_context) if current_final_context else final_context
        policy = {
            'role': 'system',
            'content': (
                'Nimm passende Quellen aus dem Projekt der Person mit auf. Mach deutlich, was aus dem Projekt stammt '
                'und was aus dem Internet. Interne Links zu einer Projektquelle bleiben, wie sie sind.'
            ),
        }
        # This callback runs only after the last round of web searches and page fetches.
        return await llm([policy, *context, *messages], **options)

    # N1 c: a question that asks for research also gets the works of „Fachliteratur suchen“ (same rights, key
    # and search words as in the chat); they start the findings, as foreign text in their guarded blocks.
    from myai.literature_tool import research_findings

    literature, literature_card = await research_findings(owner)

    researcher = DeepResearcher(
        record['model'],
        llm_callback=llm,
        # The last part of a limited time is for the report.
        max_time=limit if left is None else limit - min(240, limit * 0.35),
        search_callback=search,
        fetch_callback=fetch,
        progress_callback=emit,
        report_callback=write_report,
        style=prompts.text(owner, 'deep_research'),
        own_style=prompts.changed(owner, 'deep_research'),
    )
    try:
        output = await researcher.research(task.strip(), prior_findings=literature)
    except asyncio.CancelledError:
        researcher.cancel()
        raise
    except Exception:
        return fail(
            WEB_DISABLED
            if active_web_request(owner) is None
            else 'Die Tiefenrecherche konnte nicht abgeschlossen werden.'
        )
    if active_web_request(owner) is None:
        return fail(WEB_DISABLED)
    errors.extend(fetch_errors.values())
    sources = evaluated_sources()
    if not successful_searches:
        if search_key_missing:
            return {**fail(search_setup_message(owner)), 'code': BRAVE_KEY_REQUIRED}
        if search_errors:
            return fail(search_errors[-1])
        if errors:
            return fail(errors[-1])
        return fail(
            'Das Recherchemodell hat keine Suchanfragen erstellt. Bitte Modell prüfen oder das Thema eingrenzen.'
        )
    if not sources or not output.strip():
        return fail(errors[-1] if errors else 'Es konnten keine verwertbaren Quellen ausgewertet werden.')
    reason = researcher.completion_reason
    incomplete = {
        'round_limit': 'Die maximale Rundenzahl wurde erreicht; die Vollständigkeit ist nicht bestätigt',
        'time_limit': 'Die verfügbare Recherchezeit wurde erreicht; die Vollständigkeit ist nicht bestätigt',
        'no_queries': 'Es konnten keine weiteren Suchanfragen erstellt werden; die Vollständigkeit ist nicht bestätigt',
        'no_findings': 'Weitere Suchrunden lieferten keine verwertbaren Quellen',
        'cancelled': 'Die Recherche wurde abgebrochen',
    }
    if reason != 'enough_evidence':
        errors.append(incomplete.get(reason, 'Die Vollständigkeit der Recherche ist nicht bestätigt'))
    if researcher.report_incomplete:
        errors.append('Der Schlussbericht konnte nicht fertiggestellt werden. Hier ist der bisherige Stand')
    if len(output) > MAX_REPORT_CHARS:
        paragraphs = output[:MAX_REPORT_CHARS].rsplit('\n\n', 1)
        output = paragraphs[0] if len(paragraphs) > 1 else 'Die ausgewerteten Quellen stehen im Chat.'
        errors.append('Der Bericht wurde wegen seiner Länge gekürzt')
    if errors:
        output = (
            'Hinweis: Die Recherche ist möglicherweise unvollständig: '
            + '; '.join(dict.fromkeys(errors))[:1000]
            + '\n\n'
            + output
        )
    return {
        'output': output,
        'exit_code': 0,
        'sources': sources,
        'partial': bool(errors),
        'completion_reason': reason,
        'stats': researcher.get_stats(),
        **({'code': BRAVE_KEY_REQUIRED} if search_key_missing else {}),
        **({'chat_cards': literature_card} if literature_card else {}),
    }
