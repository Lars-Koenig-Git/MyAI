"""Whether searching and reading on the web still brings something new in one answer.

No small limit on the number of searches: what counts is whether they find anything the model has not seen.
"""

from myai.web_access import source_id
from myai.web_addresses import page_key

MOST_IDLE = 3  # rounds of searching without a new hit, then the answer is due
MOST_BARREN = 5  # rounds in a row on the web that brought nothing at all
NOTHING_NEW = 'Nichts Neues: alle Treffer standen schon da. Antworte jetzt mit dem, was du hast, und sag, was fehlt.'


def _page(place):
    try:
        return page_key(place or '')
    except ValueError:
        return None


class WebProgress:
    def __init__(self, urls=()):
        self._hits = {}  # source ids and addresses of the hits shown -> the page
        self._read = set()  # hits that were opened
        self._idle = 0  # searches without a new hit, until a new hit is found or a hit is read for the first time
        self._barren = 0
        self._learn(urls)
        self._start()

    def _start(self):
        self._searched = self._fetched = self._found = self._other = False

    def _learn(self, urls):
        pages = {page_key(url) for url in urls}
        new = pages - set(self._hits.values())
        for url in urls:
            self._hits[source_id(url)] = self._hits[page_key(url)] = page_key(url)
        return new

    def repeated(self, tool):
        """This exact search was answered already; looking a page up again is free."""
        if tool == 'web_search':
            self._searched = True

    def saw(self, tool, result, place=None):
        """Note one result; ``place`` is what a web_fetch asked for. Gives what to tell the model."""
        done = result.get('exit_code') in (0, None) and not result.get('error')
        if tool == 'web_search':
            self._searched = True
            sources = result.get('sources')
            if done and (not isinstance(sources, list) or self._learn([source['url'] for source in sources])):
                self._found = True
            elif done:
                return NOTHING_NEW
        elif tool == 'web_fetch':
            self._fetched = True
            if done:
                self._other = True
                page = self._hits.get(place) or self._hits.get(_page(place))
                if page and page not in self._read:
                    self._read.add(page)
                    self._found = True
        else:
            self._other = self._other or done
        return None

    def stuck(self):
        """At the end of a round: whether to stop and answer now."""
        if self._found:
            self._idle = 0
        elif self._searched:
            self._idle += 1
        if self._found or self._other:
            self._barren = 0
        elif self._searched or self._fetched:
            self._barren += 1
        self._start()
        return self._idle >= MOST_IDLE or self._barren >= MOST_BARREN
