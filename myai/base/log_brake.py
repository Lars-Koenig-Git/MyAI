"""Brake for repeated log lines.

A library that hits a strange file can write tens of thousands of identical lines in seconds
and push every other entry out of the rotating log. ``attach`` puts a filter on a handler
that lets the same message through at most ``SAME_MESSAGE_LIMIT`` times per window and one
logger at most ``PER_LOGGER_LIMIT`` lines per window. What was held back is reported with one
summary line ("... N-mal wiederholt (unterdrueckt)") when the window is over. CRITICAL always passes.
"""

import logging
import threading
import time
from collections import OrderedDict

WINDOW_SECONDS = 60.0
SAME_MESSAGE_LIMIT = 20
PER_LOGGER_LIMIT = 600
MAX_TRACKED_KEYS = 1000
_TEMPLATE_CHARS = 200


class _Slot:
    __slots__ = ("start", "count", "held_back", "level", "name", "text")

    def __init__(self, now, level, name, text):
        self.start = now
        self.count = 0
        self.held_back = 0
        self.level = level
        self.name = name
        self.text = text


class LogBrake(logging.Filter):
    """Filter for one handler; it writes its summary lines straight to that handler."""

    def __init__(
        self,
        handler,
        same_message_limit=SAME_MESSAGE_LIMIT,
        per_logger_limit=PER_LOGGER_LIMIT,
        window=WINDOW_SECONDS,
        max_keys=MAX_TRACKED_KEYS,
        clock=time.monotonic,
    ):
        super().__init__()
        self._handler = handler
        self._same_limit = same_message_limit
        self._logger_limit = per_logger_limit
        self._window = window
        self._max_keys = max_keys
        self._clock = clock
        self._lock = threading.Lock()
        self._messages = OrderedDict()
        self._loggers = OrderedDict()
        self._next_flush = None

    def filter(self, record):
        if record.levelno >= logging.CRITICAL:
            return True
        now = self._clock()
        summaries = []
        with self._lock:
            self._flush_expired(now, summaries)
            text = str(record.msg)[:_TEMPLATE_CHARS]
            allowed = self._take(
                self._messages,
                (record.name, record.levelno, text),
                self._same_limit,
                now,
                record,
                text,
                summaries,
            ) and self._take(
                self._loggers,
                record.name,
                self._logger_limit,
                now,
                record,
                None,
                summaries,
            )
        for summary in summaries:
            self._write(summary)
        return allowed

    def _take(self, table, key, limit, now, record, text, summaries):
        slot = table.get(key)
        if slot is not None and now - slot.start >= self._window:
            self._summarise(slot, summaries)
            slot = None
        if slot is None:
            slot = _Slot(now, record.levelno, record.name, text)
            table[key] = slot
            while len(table) > self._max_keys:
                _, oldest = table.popitem(last=False)
                self._summarise(oldest, summaries)
        else:
            table.move_to_end(key)
        if slot.count >= limit:
            slot.held_back += 1
            self._note_pending(slot)
            return False
        slot.count += 1
        return True

    def _note_pending(self, slot):
        end = slot.start + self._window
        if self._next_flush is None or end < self._next_flush:
            self._next_flush = end

    def _flush_expired(self, now, summaries):
        if self._next_flush is None or now < self._next_flush:
            return
        self._next_flush = None
        for table in (self._messages, self._loggers):
            for key in list(table):
                slot = table[key]
                if slot.held_back == 0:
                    continue
                if now - slot.start >= self._window:
                    self._summarise(slot, summaries)
                    del table[key]
                else:
                    self._note_pending(slot)

    @staticmethod
    def _summarise(slot, summaries):
        if slot.held_back <= 0:
            return
        what = slot.text if slot.text is not None else f"{slot.name}: viele verschiedene Meldungen"
        summaries.append((slot.name, slot.level, f"{what} ... {slot.held_back}-mal wiederholt (unterdrückt)"))
        slot.held_back = 0

    def _write(self, summary):
        name, level, message = summary
        record = logging.LogRecord(name, level, "", 0, message, None, None)
        self._handler.acquire()
        try:
            self._handler.emit(record)
        finally:
            self._handler.release()


def attach(handler, **options):
    """Put a brake on ``handler`` and return it."""
    brake = LogBrake(handler, **options)
    handler.addFilter(brake)
    return brake
