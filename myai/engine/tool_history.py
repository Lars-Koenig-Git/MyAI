"""Tool results of one long answer: the oldest are shortened before they fill the model's context.

With up to 30 rounds the pages read would otherwise be sent again, whole, with every round. As long as they
fit, they stay: a model whose notes disappear reads the same pages again and again. What was shortened can be
read again (a page stays in memory for the answer).
"""

import re

from myai.engine.prompt_security import GUARD_CLOSE, GUARD_OPEN, untrusted_block

# While the model's window is unknown: of all results together …
MOST_CHARS = 120_000
LEFT_CHARS = 60_000  # … and after shortening
# With a known window: shortened only when a request fills this share of what fits …
FULL_SHARE = 0.8
# … and then far down, so it stays rare: every shortening makes the provider's cache of the request useless.
LEFT_SHARE = 0.5
# However large the window, all results together cost at most so many tokens a round …
MOST_TOKENS = 80_000
LEFT_TOKENS = 50_000  # … and after shortening
KEPT_CHARS = 4000  # of one shortened result where there is room: how it begins and what fits the question
LEAST_CHARS = 800  # where there is none
KEPT_ROUNDS = 2
PASSAGE = 500
SHORTENED = '\n[Gekürzt. Bei Bedarf erneut lesen.]'
# What can be read again at any time.
LOOKUPS = {'web_search', 'web_fetch', 'search_literature', 'search_chats', 'manage_documents', 'read_attachment'}


def _shown(text, label):
    return untrusted_block(label, text) if label else text


def _passages(text, words, room):
    """The passages of a text with most of the words, at most ``room`` characters, in their order."""
    found = []
    for start in range(0, len(text), PASSAGE):
        piece = text[start : start + PASSAGE]
        lowered = piece.casefold()
        if hits := sum(word in lowered for word in words):
            found.append((-hits, start, piece))
    best = sorted(found)[: max(0, room // PASSAGE)]
    return [piece for _, _, piece in sorted(best, key=lambda passage: passage[1])]


def _cut(text, kept, words):
    guarded = GUARD_OPEN in text
    if guarded or kept < 4 * PASSAGE:
        cut = text[:kept]
    else:
        head = kept // 2
        cut = '\n[…]\n'.join([text[:head], *_passages(text[head:], words, kept - head)])
    # A guarded part stays closed, or everything after it would count as foreign text too.
    if cut.count(GUARD_OPEN) > cut.count(GUARD_CLOSE):
        cut += '\n' + GUARD_CLOSE
    return cut + SHORTENED


class ToolHistory:
    def __init__(self, question=''):
        self._rounds = []
        self._words = list(dict.fromkeys(re.findall(r'\w{5,}', question[:4000].casefold())))[:30]

    def add(self, messages, tools, texts, labels, reads=()):
        """The messages one round appended: its results in order, or all of them in the last message.

        ``labels`` names the foreign results, which the model gets as guarded blocks; ``reads`` says what
        was read by which result, None for the others.
        """
        single = [message for message in messages if message.get('role') == 'tool']
        reads = [*reads, *[None] * (len(texts) - len(reads))]
        if single:
            entries = [
                {'message': message, 'tool': tool, 'text': text, 'label': label, 'reads': {read} - {None}}
                for message, tool, text, label, read in zip(single, tools, texts, labels, reads)
            ]
        else:
            tool = 'web_fetch' if set(tools) <= LOOKUPS else 'other'
            entries = [
                {
                    'message': messages[-1],
                    'tool': tool,
                    'text': '\n\n'.join(texts),
                    'label': 'tool execution results',
                    'reads': set(reads) - {None},
                }
            ]
        for entry in entries:
            entry.update(full=entry['text'], kept=len(entry['text']), cut=False)
        self._rounds.append(entries)

    def _entries(self):
        return [entry for entries in self._rounds for entry in entries]

    def size(self):
        return sum(len(entry['text']) for entry in self._entries())

    def message_ids(self):
        """Which messages belong to this answer."""
        return {id(entry['message']) for entry in self._entries()}

    def gone(self):
        """What was read and no longer stands whole in the request."""
        whole, cut = set(), set()
        for entry in self._entries():
            (cut if entry['cut'] else whole).update(entry['reads'])
        return cut - whole

    def shorten(self, left=LEFT_CHARS, *, everything=False, last=None):
        """Shorten the oldest results until ``left`` characters remain; True when something got shorter.

        Usually only lookups before the last rounds; ``everything`` when the answer cannot go on otherwise.
        ``last`` rounds stay as they are.
        """
        if last is None:
            last = 0 if everything else KEPT_ROUNDS
        rounds = self._rounds[: len(self._rounds) - last] if last < len(self._rounds) else []
        entries = [entry for entries in rounds for entry in entries if everything or entry['tool'] in LOOKUPS]
        kept = max(LEAST_CHARS, min(KEPT_CHARS, left // max(1, len(entries))))
        shortened = False
        for entry in entries:
            if self.size() <= left:
                break
            if entry['kept'] <= kept:
                continue
            text = _cut(entry['full'], kept, self._words)
            if len(text) >= len(entry['text']):
                continue
            entry.update(text=text, kept=kept, cut=True)
            entry['message']['content'] = _shown(text, entry['label'])
            shortened = True
        return shortened
