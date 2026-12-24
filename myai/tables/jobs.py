"""Vorgänge der Tabellen (14a A3): opening a file, building a prepared file anew, working out how a table is read and
writing a download (14c, ``export``) run as a job with progress and „Abbrechen“, never inside a request.

A job lives in memory only (gone with a restart). It belongs to one person and to the add-on and Vorhaben it was
started for (``scopes``, the Vorhaben); only they follow or cancel it (the callers check person and Vorhaben before). States::

    waiting → reading | understanding | writing → done | failed | cancelled

``waiting``: in the line of imports (``store.Turn``) without a thread of its own; when its turn comes the line starts
it again (``Turn.on_go``). One that waits longer than ``store.MAX_WAIT_SECONDS`` ends with a sentence. The heavy part
runs in a child process on the PC (``worker``, when ``use_processes`` switched it on at the start of MyAI) and in the
job's thread elsewhere (phone, Windows, tests), with the same function (``source.build``). The same work asked for
twice (the same prepared file and part of it, ``key``) is one job. A finished job is kept ``KEEP_SECONDS`` for the page
to read its outcome. A download (``export``) ends at once when it is cancelled: its work, which may be in the middle of
packing the file, throws away what it made when it gets there (``myai.tables.export``).
"""

import logging
from secrets import token_urlsafe
import threading
from time import monotonic

from . import prepare as preparing, store

KEEP_SECONDS = 600
SWEEP_SECONDS = 0.1
CHECK_SECONDS = 0.5  # how often a job asks whether it may go on (``stop``)
CANCELLED = 'Abgebrochen. Es wurde nichts übernommen.'
_FAILED = 'Die Tabelle ließ sich gerade nicht öffnen. Bitte versuche es noch einmal.'
FINISHED = frozenset(('done', 'failed', 'cancelled'))
KINDS = ('open', 'rebuild', 'understand', 'export')
logger = logging.getLogger(__name__)

_lock = threading.Lock()
_jobs = {}  # id: Job
_sweeper = None
_processes = False


def use_processes(on):
    """Prepare files in a child process (``worker``) where one can run; switched on by the start of MyAI on the PC."""
    global _processes
    _processes = bool(on)


def processes():
    from . import worker

    return _processes and worker.available()


class Job:
    """One job; ``work(job)`` does it in the job's thread and may raise ``store.Waiting`` to wait for its turn
    (``job.turn``); it is called again from the start when the turn comes."""

    def __init__(self, owner, scope, kind, name, work, *, key=None, stop=None, table=None):
        self.id = token_urlsafe(18)
        self.owner = owner
        self.scopes = {scope}  # the Vorhaben (project ids) that may follow it
        self.kind = kind
        self.name = name
        self.key = key
        self.table = table  # the binding (``ProjectTable.id``) the job works for, if any
        self.state = 'waiting'
        self.rows = self.cells = 0
        self.total = 0  # rows a download writes in all (``export``); 0 when not known
        self.result = None
        self.message, self.status = '', 0
        self.since = monotonic()
        self.turn = store.Turn(owner)
        self.turn.on_go = self._resume
        self.turn.job = self
        self._work = work
        self._stop = stop  # () -> a sentence why the job may not go on, or None
        self._why = None  # (state, message, status) once it is to end early
        self._checked = 0.0
        self._lock = threading.Lock()
        self._finished = threading.Event()
        self._finished_at = None

    # ------------------------------------------------------------ Running

    def _resume(self):
        threading.Thread(target=self._run, name='myai-table-job', daemon=True).start()

    def _run(self):
        try:
            result = self._work(self)
        except store.Waiting:
            with self._lock:
                ending = self._why is not None
                if not ending and self.turn.state == 'waiting' and self.state not in FINISHED:
                    self.state, self.since = 'waiting', monotonic()
            if ending:
                self.turn.leave()
                self._finish(*self._why)
            else:
                _sweep_soon()
            return
        except BaseException as error:  # noqa: BLE001 - every end of a job is told to the page
            self.turn.leave()
            self._failed(error)
            return
        self.turn.leave()  # the work leaves its turn itself; this is for a way out before it got there
        self._finish('done', '', 0, result)

    def _failed(self, error):
        why = self._why
        status = getattr(error, 'status', None)
        if why is not None:
            self._finish(*why)
        elif isinstance(error, preparing.Cancelled):
            self._finish('cancelled', CANCELLED, 409)
        elif type(status) is int and 400 <= status <= 599 and isinstance(error, Exception):
            self._finish('failed', str(error), status)
        else:
            logger.warning('A table job failed (%s)', type(error).__name__)
            self._finish('failed', _FAILED, 500)

    def _finish(self, state, message, status, result=None):
        with self._lock:
            if self.state in FINISHED:
                return
            self.state, self.message, self.status, self.result = state, message, status, result
            self._finished_at = monotonic()
        self._finished.set()

    # ------------------------------------------------------------ What the work tells and asks

    def report(self, phase=None, rows=None, cells=None, total=None):
        """The job is ``phase`` ('reading', 'understanding', 'writing') and got ``rows`` and ``cells`` far, of
        ``total`` rows."""
        with self._lock:
            if self.state in FINISHED:
                return
            if phase is not None:
                self.state = phase
            if rows is not None:
                self.rows, self.cells = rows, cells or 0
            if total is not None:
                self.total = total

    def cancelled(self):
        """For the work's ``cancel``: True once the job is to end (cancelled, permission gone)."""
        if self._why is not None:
            return True
        now = monotonic()
        if self._stop is not None and now - self._checked >= CHECK_SECONDS:
            self._checked = now
            message = self._stop()
            if message:
                self._why = ('failed', message, 403)
                return True
        return False

    def cancel(self, message=None, status=409):
        """End the job: cancelled by the person (``message`` None) or failed with ``message``. A waiting job leaves
        the line at once, a running one within a moment (its process is ended); a download ends at once."""
        with self._lock:
            if self.state in FINISHED:
                return False
            self._why = ('cancelled', CANCELLED, 409) if message is None else ('failed', message, status)
            waiting = self.turn.state == 'waiting' and self.state == 'waiting'
        if waiting:
            self.turn.leave()
        if waiting or self.kind == 'export':
            self._finish(*self._why)
        return True

    # ------------------------------------------------------------ What the caller sees

    def wait(self, seconds):
        """True when the job finished within ``seconds``."""
        return self._finished.wait(seconds)

    async def finished(self, seconds=None):
        """Wait for the end of the job without holding a thread, at most ``seconds``; True when it ended."""
        import anyio

        end = None if seconds is None else monotonic() + seconds
        while not self._finished.is_set():
            if end is not None and monotonic() >= end:
                return False
            await anyio.sleep(0.05)
        return True

    def outcome(self):
        """The result of a finished job; TableError with its sentence when it failed or was cancelled."""
        if self.state == 'done':
            return self.result
        raise preparing.TableError(self.message, self.status or 409)

    def public(self):
        """What a page may know of the job: never a cell, only its file's name and how far it got."""
        with self._lock:
            shown = {
                'job': self.id,
                'kind': self.kind,
                'state': self.state,
                'name': self.name,
                'rows': self.rows,
                'cells': self.cells,
            }
            if self.kind == 'export':
                shown['total'] = self.total
                if self.state == 'done':
                    shown |= {'file': self.result['name'], 'size': self.result['size']}
            if self.state in ('failed', 'cancelled'):
                shown |= {'message': self.message, 'status': self.status}
        return shown


def start(owner, scope, kind, name, work, *, key=None, stop=None, table=None):
    """Start a job, or join the running one doing the same work (``key``) for the same person."""
    if kind not in KINDS:
        raise ValueError('kind')
    with _lock:
        _drop_finished()
        if key is not None:
            for job in _jobs.values():
                if job.key == key and job.owner == owner and job.state not in FINISHED and job._why is None:
                    job.scopes.add(scope)
                    return job
        job = Job(owner, scope, kind, name, work, key=key, stop=stop, table=table)
        _jobs[job.id] = job
    job._resume()
    return job


def kept(kind):
    """The ids of the jobs of ``kind`` still waiting, running, or done and kept for the page (``KEEP_SECONDS``)."""
    with _lock:
        _drop_finished()
        return {job.id for job in _jobs.values() if job.kind == kind and job.state not in ('failed', 'cancelled')}


def find(owner, scope, job_id):
    """The job ``job_id`` when it belongs to this person and was started or joined for ``scope``; else None."""
    if type(job_id) is not str:
        return None
    with _lock:
        job = _jobs.get(job_id)
    return job if job is not None and job.owner == owner and scope in job.scopes else None


def cancel(owner=None, table_id=None):
    """End the jobs of a person and/or binding at once (access ended, file gone)."""
    from .store import _MISSING

    if table_id is not None:
        message, status = _MISSING, 404
    else:
        message, status = 'Bitte melde dich neu an.', 403
    with _lock:
        found = [
            job
            for job in _jobs.values()
            if job.state not in FINISHED
            and (owner is None or job.owner == owner)
            and (table_id is None or job.table == table_id)
        ]
    for job in found:
        job.cancel(message, status)


def _drop_finished():
    now = monotonic()
    for job_id in [
        job_id
        for job_id, job in _jobs.items()
        if job._finished_at is not None and now - job._finished_at > KEEP_SECONDS
    ]:
        del _jobs[job_id]


def _sweep_soon():
    """One thread for all waiting jobs: ends those waiting too long or no longer allowed; gone when none waits."""
    global _sweeper
    with _lock:
        if _sweeper is not None and _sweeper.is_alive():
            return
        _sweeper = threading.Thread(target=_sweep, name='myai-table-jobs', daemon=True)
        _sweeper.start()


def _sweep():
    global _sweeper
    import time

    while True:
        time.sleep(SWEEP_SECONDS)
        with _lock:
            waiting = [job for job in _jobs.values() if job.state == 'waiting' and job.turn.state == 'waiting']
        if not waiting:
            with _lock:
                if not any(job.state == 'waiting' and job.turn.state == 'waiting' for job in _jobs.values()):
                    _sweeper = None
                    return
            continue
        now = monotonic()
        for job in waiting:
            if now - job.since > store.MAX_WAIT_SECONDS:
                job.cancel(store._CROWDED, 503)
            elif job.cancelled():
                job.cancel(*job._why[1:])
