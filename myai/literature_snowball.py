"""Zitate verfolgen (Literatur 5): one round of citation chasing from the best works of a Literaturrecherche.

Of the five best works (note 3; fewer when there are fewer) the
works they cite (their reference lists, at most 30 each that the search has not found yet, asked for by their ids
in packs of 100) and the later works that cite them (``cites:``, at most 50 each, the most cited first). Only
OpenAlex ids (W and digits) and filters go out, with the kinds of works and the period of the run, one request
after the other. The new works then go through merging and rating like the others (``literature_review``); at
most five of them may enter the top twenty, marked „über Zitate gefunden“. Not repeated: a second round brings
mostly noise.

The step never ends the run: time, a failed request or a used-up key leave the report without it (or with what
came so far), and the report says so.
"""

import asyncio
import math

from myai import literature_openalex as openalex

STARTS = 5  # works whose citations are followed
BACKWARD = 30  # works cited by one start work
FORWARD = openalex.CITING_PAGE  # later works citing one start work
MAX_REQUESTS = 1 + math.ceil(STARTS * BACKWARD / openalex.SNOWBALL_PAGE) + STARTS
# What OpenAlex counts for the most requests of the step (list and filter requests only).
MAX_USD = MAX_REQUESTS * openalex.LIST_USD
_STOPS = ('rejected', 'not_activated', 'daily', 'limit')


async def fetch(key, authorize, plan, starts, known, *, until):
    """The works around ``starts`` (works of the run) that OpenAlex knows, as the search reads them.

    ``known``: ids the search found already (not asked for again backward); ``until()``: seconds left for
    fetching, no request starts below DEADLINE. Returns {'works' (backward first), 'cited', 'citing', 'requests'
    (answered), 'failed', 'stopped' (None, 'time' or 'openalex'), 'message'}."""
    result = {'works': [], 'cited': 0, 'citing': 0, 'requests': 0, 'failed': 0, 'stopped': None, 'message': ''}
    years = {'year_from': plan['year_from'], 'year_to': plan['year_to']}

    async def ask(call):
        """One request, ``call(key)`` with its address built inside; None when it failed or the step has to end."""
        if result['stopped']:
            return None
        if until() < openalex.DEADLINE:
            result['stopped'] = 'time'
            return None
        try:
            answer = await asyncio.to_thread(call, key)
        except openalex.OpenAlexError as error:
            if error.kind in _STOPS:
                result['stopped'], result['message'] = 'openalex', str(error)
            else:
                result['failed'] += 1
        except PermissionError as error:
            # Web access off or the key changed during the run: said as it is.
            result['stopped'], result['message'] = 'openalex', str(error)
        except Exception:  # noqa: BLE001 - one failed request (or an id that is none) leaves the others
            result['failed'] += 1
        else:
            result['requests'] += 1
            return answer
        return None

    # Only works with a valid id are followed; no other text ever goes into an address.
    starts = [work for work in starts if isinstance(work.get('id'), str) and openalex._ID.fullmatch(work['id'])]
    ids = [work['id'] for work in starts]
    lists = (await ask(lambda key: openalex.references(key, ids, authorize)) if ids else None) or {}
    skip, wanted = set(known) | set(ids), []
    for work_id in ids:
        new = [item for item in lists.get(work_id, ()) if item not in skip][:BACKWARD]
        skip.update(new)
        wanted += new
    for first in range(0, len(wanted), openalex.SNOWBALL_PAGE):
        pack = wanted[first : first + openalex.SNOWBALL_PAGE]
        found = await ask(
            lambda key: openalex.snowball_works(key, openalex.by_ids_url(pack, **years), authorize, len(pack))
        )
        result['works'] += found or []
        result['cited'] += len(found or [])
    for work in starts:
        if not work.get('cited_by'):
            continue  # nothing cites it yet: no request
        found = await ask(
            lambda key: openalex.snowball_works(key, openalex.citing_url(work['id'], **years), authorize, FORWARD)
        )
        result['works'] += found or []
        result['citing'] += len(found or [])
    return result
