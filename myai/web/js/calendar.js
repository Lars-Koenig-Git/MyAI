/**
 * Calendar Module — CalDAV-backed month/week/year calendar.
 */

import uiModule from './ui.js?v=20261223v51';
import spinnerModule from './spinner.js?v=20261205v2';
import * as Modals from './modalManager.js?v=20261210v10';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import { makeWindowDraggable } from './windowDrag.js?v=20261223v51';
import { attachColorPicker } from './colorPicker.js?v=20261205v1';
import { bindMenuDismiss, escCloses } from './escMenuStack.js?v=20261223v51';
import { areaOf, packageIcon } from './myaiExtensions.js';
import { CHANGED as EVENT_PROJECT_CHANGED, PROJECT_QUESTION, projectChoices, projectOf, seriesUid } from './myaiEventProject.js?v=20261223v51';
import { takeoverNotes, takeoverSummary } from './myaiCalendarTakeover.js?v=20261224v56';
import { createFetchedRanges } from './calendarFetchedRanges.js?v=20261222v15';
import { isConnectedExternalCalendar, isManagedExternalCalendar, mountCalendarWriteSettings, prepareCalendarWrite } from './myaiCalendarWrite.js?v=20261222v15';
import { WEEKDAYS, WEEKDAYS_SUN, MONTHS, MON_SHORT, WEEKDAY_NAMES, formatDayLong, formatWhen, formatDateField, parseClock, durationLabel, moveRrule, dropSeriesUndos, repeatChoices, matchRepeatChoice, describeRrule, parseRrule, buildRrule, CAL_PALETTE, CAL_COLORS, _CAL_CUSTOM_GRADIENT, _TYPE_PALETTE, _trashIcon, _moreIcon, _isCalBgImage, _calBgImageUrl, _cssUrlEscape, _calReadableTextColor, _ds, _addDays, _shiftDT, _tzOffset, _localDateOf, overlapColumns } from './calendar/utils.js?v=20261222v20';

const API_BASE = window.location.origin;
// Open a file picker, upload the chosen image, return the URL string.
function _pickCalBgImage() {
  return new Promise(resolve => {
    const input = document.createElement('input');
    input.type = 'file';
    input.accept = 'image/*';
    input.style.cssText = 'position:fixed; left:-9999px; top:-9999px;';
    document.body.appendChild(input);
    let done = false;
    const finish = (v) => { if (done) return; done = true; input.remove(); resolve(v); };
    input.addEventListener('change', async () => {
      const file = input.files?.[0];
      if (!file) return finish(null);
      const fd = new FormData();
      fd.append('files', file);
      try {
        const res = await fetch(`${API_BASE}/api/upload`, { method: 'POST', body: fd, credentials: 'same-origin' });
        const data = await res.json();
        const fileId = data.files?.[0]?.id;
        if (!fileId) throw new Error('Upload failed');
        finish(`${API_BASE}/api/upload/${fileId}`);
      } catch { finish(null); }
    });
    setTimeout(() => { if (!done && !input.files?.length) finish(null); }, 30000);
    input.click();
  });
}

let _open = false;
// Set when the calendar opens so the first month render scrolls today's
// cell into view — the grid scrolls on mobile and today can sit below the
// fold, so we always land on the current date.
let _scrollToTodayOnOpen = false;
let _currentDate = new Date();
let _events = [];
let _allEvents = {};
const _fetched = createFetchedRanges();
let _calendars = [];
let _hiddenCals = new Set();
let _hiddenTypes = new Set();   // event_type values to hide
// "Only important" filter — when true, only events with importance
// high/critical render, regardless of their category. Toggled via the "!"
// chip; orthogonal to _hiddenTypes (which deals with event_type categories).
let _onlyImportant = false;

let _filtersCollapsed = localStorage.getItem('cal-filters-collapsed') === '1';
// Week-start preference: 'mon' (default, Mon=first col) or 'sun' (Sun=first col).
let _weekStartSun = localStorage.getItem('cal-week-start') === 'sun';
let _selectedDay = null;
// Like common calendars – the week on a PC, the schedule
// ("Terminübersicht") on a phone, afterwards the view the person chose last.
const _VIEWS = ['day', 'week', 'month', 'year', 'agenda'];
function _defaultView() {
  let saved = null;
  try { saved = localStorage.getItem('cal-view'); } catch {}
  if (_VIEWS.includes(saved)) return saved;
  return _isPhone() ? 'agenda' : 'week';
}
function _isPhone() { return window.innerWidth <= 768; }

// Schmales Fenster (O1 5c): Die Woche braucht etwa 620 px, sonst bleiben von jedem Termin zwei Buchstaben. Hat die Person
// noch keine Ansicht gewählt, zeigt ein schmales Fenster den Tag; wird es breiter, kommt die Woche zurück. Nichts davon
// wird gespeichert, und eine gewählte Ansicht bleibt immer, wie sie ist.
const _WEEK_MIN_WIDTH = 620;
let _autoDay = false;
function _applyAutoView() {
  let chosen = false;
  try { chosen = _VIEWS.includes(localStorage.getItem('cal-view')); } catch {}
  if (chosen || _isPhone()) { _autoDay = false; return; }
  const width = document.querySelector('#calendar-modal > .modal-content')?.clientWidth || 0;
  if (!width) return;
  if (width < _WEEK_MIN_WIDTH && _view === 'week') { _view = 'day'; _autoDay = true; }
  else if (width >= _WEEK_MIN_WIDTH && _autoDay && _view === 'day') { _view = 'week'; _autoDay = false; }
}
let _sizeWatch = null;
function _setView(view) {
  if (!_VIEWS.includes(view)) return;
  _view = view;
  try { localStorage.setItem('cal-view', view); } catch {}
}
let _view = 'week';
let _searchQuery = '';
let _escHandler = null;
let _modal = null;

let _dragUid = null;
let _slideDir = 0;  // -1 = prev, +1 = next, 0 = none

// (Single undo stack lives at `_calUndoStack` further below; this used to
// hold a one-deep `_lastUndo` which has been collapsed into that stack.)

function _showCalUndoToast(label, undoFn, series) {
  // Push onto the shared undo stack (also used by month drag-drop) so
  // Cmd/Ctrl+Z and the toast button consume the same source of truth.
  // `series` names the series a "Rückgängig" belongs to (see dropSeriesUndos).
  _pushCalUndo({ label, run: undoFn, series });
  const isMac = /Mac|iPhone|iPad/.test(navigator.platform || '') || /Mac/.test(navigator.userAgent || '');
  uiModule.showUndoToast(label, _popAndRunCalUndo, { hint: isMac ? '⌘Z' : 'Ctrl+Z' });
}

// ── API ──

function _rangeIsCached(start, end) {
  // Check if [start, end] is fully covered by any single fetched range
  return _fetched.covers(start, end);
}

function _filterPool(start, end) {
  // Return all events in pool that overlap [start, end)
  return Object.values(_allEvents).filter(ev => {
    const evStart = ev.all_day ? ev.dtstart : _localDateOf(ev.dtstart);
    const evEnd = ev.all_day ? ev.dtend : _localDateOf(ev.dtend || ev.dtstart);
    return evStart < end && evEnd >= start;
  }).sort((a, b) => a.dtstart < b.dtstart ? -1 : 1);
}

async function _fetchEvents(start, end, force) {
  if (!force && _rangeIsCached(start, end)) {
    _events = _filterPool(start, end);
    return;
  }
  // Render from pool immediately if we have any cached data
  const hasCache = Object.keys(_allEvents).length > 0;
  if (hasCache) _events = _filterPool(start, end);
  const asked = _fetched.current();
  const fetchPromise = fetch(`${API_BASE}/api/calendar/events?start=${start}&end=${end}`, { credentials: 'same-origin' })
    .then(r => {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    })
    .then(data => {
      // Asked before something was saved: the answer is old, ask again.
      if (asked !== _fetched.current()) return _fetchEvents(start, end, true);
      // An invalidated pool can still be shown until the fresh range arrives.
      if (hasCache && _fetched.empty()) _allEvents = {};
      (data.events || []).forEach(ev => { _allEvents[ev.uid] = ev; });
      _fetched.add(start, end, asked);
      _events = _filterPool(start, end);
      // Re-render in background when new data arrives (if calendar still open)
      if (_open && hasCache) _render();
    })
    .catch(e => { console.error('Calendar: failed to fetch events', e); });
  // If we have cache, don't block on fetch — return immediately so render is instant
  if (hasCache) return;
  // No cache — must await the fetch
  await fetchPromise;
}

// Prefetch surrounding months in background — fire-and-forget, no blocking
function _prefetchAdjacent() {
  const ranges = [];
  if (_view === 'month' || _view === 'week' || _view === 'day') {
    // Prefetch ±2 months around current
    for (let offset = -2; offset <= 2; offset++) {
      if (offset === 0) continue;
      const d = new Date(_currentDate.getFullYear(), _currentDate.getMonth() + offset, 1);
      ranges.push(_monthRange(d));
    }
  } else if (_view === 'year') {
    // Prefetch prev/next year
    ranges.push([`${_currentDate.getFullYear() - 1}-01-01`, `${_currentDate.getFullYear()}-01-01`]);
    ranges.push([`${_currentDate.getFullYear() + 1}-01-01`, `${_currentDate.getFullYear() + 2}-01-01`]);
  }
  // Fire all prefetches in parallel, ignore failures
  for (const [s, e] of ranges) {
    if (_rangeIsCached(s, e)) continue;
    const asked = _fetched.current();
    fetch(`${API_BASE}/api/calendar/events?start=${s}&end=${e}`, { credentials: 'same-origin' })
      .then(r => {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(d => {
        // Asked before something was saved: the answer is old and is dropped.
        if (asked !== _fetched.current()) return;
        (d.events || []).forEach(ev => { _allEvents[ev.uid] = ev; });
        _fetched.add(s, e, asked);
      })
      .catch(() => {});
  }
}

let _calendarsError = null;
async function _fetchCalendars({ background = false } = {}) {
  try {
    const res = await fetch(`${API_BASE}/api/calendar/calendars`, { credentials: 'same-origin', cache: 'no-store' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Kalender gerade nicht erreichbar');
    if (background && !_canRefreshCalendarView()) return false;
    _calendarsError = data.error || null;
    _calendars = data.calendars || [];
    _calendars.forEach((c, i) => {
      if (!c.color || c.color.startsWith('<')) c.color = CAL_PALETTE[i % CAL_PALETTE.length];
    });
    return true;
  } catch (e) {
    if (!background) { _calendars = []; _calendarsError = e.message || 'Keine Verbindung'; }
    return false;
  }
}

function _calendarSyncErrors(data) {
  const errors = [...(Array.isArray(data?.caldav?.errors) ? data.caldav.errors : [])]
    .filter(message => !String(message).toLowerCase().includes('caldav is not configured'));
  for (const account of (data?.cloud?.accounts || [])) {
    if (!account?.ok && account?.error) errors.push(account.error);
  }
  return errors;
}

// Pull all connected providers through the shared sync endpoint. Google and
// Microsoft are normalized into the same local tables as CalDAV, so the rest
// of the calendar UI does not need provider-specific paths.
async function _syncExternalCalendars() {
  try {
    const res = await fetch(`${API_BASE}/api/calendar/sync`, {
      method: 'POST', credentials: 'same-origin',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`);
    const errors = _calendarSyncErrors(data);
    const events = Number(data?.caldav?.events || 0) + Number(data?.imported || 0) + Number(data?.updated || 0);
    return { ...data, events, errors };
  } catch (e) {
    return { errors: [e.message || 'Abgleich fehlgeschlagen'] };
  }
}

function _optimisticEvent(data, uid) {
  const cal = _calendars.find(c => c.href === data.calendar_href) || _calendars[0];
  return {
    uid,
    summary: data.summary || '',
    dtstart: data.dtstart,
    dtend: data.dtend || data.dtstart,
    all_day: !!data.all_day,
    description: data.description || '',
    location: data.location || '',
    rrule: data.rrule || '',
    reminder_minutes: data.reminder_minutes ?? null,
    calendar: cal?.name || '',
    calendar_href: data.calendar_href || cal?.href || '',
    // Per-event color override (including the bg:<url> sentinel for custom
    // backgrounds) wins over the parent calendar's default hex.
    color: (data.color !== undefined && data.color !== null) ? data.color : (cal?.color || ''),
  };
}

// v2 review error-handling MEDs: every fetch here previously checked
// only `.then(r => r.json())` with no `r.ok` test. A 500/404 still
// resolved the promise and the optimistic state got promoted to truth.
// All three flows now inspect `r.ok` and roll back the optimistic
// state + surface a toast on the failure path.
async function _createEvent(data, onCreated = null) {
  const tempUid = 'temp-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8);
  _allEvents[tempUid] = _optimisticEvent(data, tempUid);
  fetch(`${API_BASE}/api/calendar/events`, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  }).then(async r => {
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }).then(d => {
    if (d.uid) {
      delete _allEvents[tempUid];
      _allEvents[d.uid] = _optimisticEvent(data, d.uid);
      // The months loaded before (also the ones fetched ahead) do not know this event, a series least of all.
      _fetched.discard();
      if (_open) _render();
      // Wer den Termin angelegt hat, erfährt seine Kennung, sobald sie da ist (nur im eigenen Kalender).
      try { onCreated?.(d.uid); } catch (_) { /* der Termin steht, auch wenn der Rückruf scheitert */ }
    }
  }).catch((e) => {
    delete _allEvents[tempUid];
    if (_open) _render();
    if (window.uiModule) window.uiModule.showError('Termin konnte nicht angelegt werden: ' + (e?.message || 'unbekannter Fehler'));
  });
  return { uid: tempUid };
}

async function _updateEvent(uid, data, { scope = 'series' } = {}) {
  const current = _allEvents[uid] || _events.find(event => event.uid === uid) || {};
  const eventCalendar = _calendars.find(calendar => calendar.href === current.calendar_href);
  const sourceCalendar = eventCalendar || { source: current.source };
  if (isConnectedExternalCalendar(sourceCalendar) && !isManagedExternalCalendar(sourceCalendar)) {
    uiModule.showToast('CalDAV-Termine bleiben in MyAI schreibgeschützt.');
    return { ok: false, external: true };
  }
  if (isManagedExternalCalendar(sourceCalendar)) {
    const merged = { ...current, ...data };
    try {
      const accepted = await prepareCalendarWrite({
        action: 'update',
        calendarId: merged.calendar_href,
        uid,
        event: {
          summary: merged.summary || '',
          dtstart: merged.dtstart,
          dtend: merged.dtend,
          all_day: !!merged.all_day,
          description: merged.description || '',
          location: merged.location || '',
        },
      });
      if (accepted) _fetched.discard();
      return { ok: accepted, external: true };
    } catch (error) {
      uiModule.showToast(error.message || 'Änderung konnte nicht vorbereitet werden');
      return { ok: false, external: true };
    }
  }
  // A date of a series changes the series (or splits it), so every shown date
  // may change: wait for the answer and read the period anew.
  if (uid.includes('::')) {
    try {
      const response = await fetch(`${API_BASE}/api/calendar/events/${encodeURIComponent(uid)}?scope=${encodeURIComponent(scope)}`, {
        method: 'PUT', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(result.detail || 'HTTP ' + response.status);
      _allEvents = {};
      _fetched.discard();
      return { ok: true, uid: result.uid || uid, previous: result.previous || null, after: result.after || null };
    } catch (e) {
      uiModule.showError('Termin konnte nicht geändert werden: ' + (e?.message || 'unbekannter Fehler'));
      return { ok: false };
    }
  }
  const merged = { ...(_allEvents[uid] || {}), ...data };
  const _preMergeBackup = _allEvents[uid];
  _allEvents[uid] = _optimisticEvent(merged, uid);
  fetch(`${API_BASE}/api/calendar/events/${encodeURIComponent(uid)}`, {
    method: 'PUT', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
  }).then(r => {
    if (!r.ok) throw new Error('HTTP ' + r.status);
  }).catch((e) => {
    if (_preMergeBackup) _allEvents[uid] = _preMergeBackup;
    else delete _allEvents[uid];
    if (_open) _render();
    if (window.uiModule) window.uiModule.showError('Termin konnte nicht geändert werden: ' + (e?.message || 'unbekannter Fehler'));
  });
  return { ok: true };
}

// „Rückgängig“ for a change to a series: the server answered with the series as it was and
// the state right after the change. Undo puts it back and removes a part split off – only while
// nothing changed since (otherwise the server refuses and says so). Without that answer it says so too.
function _offerSeriesUndo(result, label) {
  if (!result?.ok) return;
  if (!result.previous || !result.after) {
    uiModule.showToast(`${label} – Rückgängig ist hier nicht möglich.`);
    return;
  }
  _showCalUndoToast(label, async () => {
    const { uid, ...previous } = result.previous;
    try {
      const response = await fetch(`${API_BASE}/api/calendar/events/${encodeURIComponent(uid)}/restore`, {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ previous, ...result.after }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || 'Rückgängig ist hier nicht möglich.');
      dropSeriesUndos(_calUndoStack, uid, result.after.created);
    } catch (error) {
      uiModule.showError(error.message || 'Rückgängig ist hier nicht möglich.');
    }
    _allEvents = {};
    _fetched.discard();
    _render();
  }, result.previous.uid);
}

async function _deleteEvent(uid, { scope = 'series' } = {}) {
  // Multiple "sibling" UIDs may need to vanish optimistically:
  //   1. The exact uid the user clicked.
  //   2. If the user clicked a RECURRING occurrence (uid contains "::"),
  //      the server deletes the master + every occurrence — so we strip
  //      the master uid AND every "master::*" expansion from the
  //      client-side caches too. Without this, deleting one day of a
  //      multi-day recurring task only removed THAT day visually; the
  //      other days kept rendering until the next full refresh.
  //   3. If the user clicked the master, strip every "master::*"
  //      expansion (same prefix scan).
  const deleteOccurrenceOnly = scope === 'occurrence' && uid.includes('::');
  const deleteFollowing = scope === 'following' && uid.includes('::');
  const masterUid = uid.includes('::') ? uid.split('::')[0] : uid;
  const from = uid.split('::')[1] || '';
  const backups = {};
  const _matches = deleteOccurrenceOnly
    ? (k) => k === uid
    : deleteFollowing
      ? (k) => k.startsWith(masterUid + '::') && k.split('::')[1] >= from
      : (k) => k === uid || k === masterUid || k.startsWith(masterUid + '::');

  for (const k of Object.keys(_allEvents)) {
    if (_matches(k)) {
      backups[k] = _allEvents[k];
      delete _allEvents[k];
    }
  }
  if (Array.isArray(_events)) {
    _events = _events.filter(e => !(e && _matches(e.uid || '')));
  }
  if (_open) _render();
  _updateBadge && _updateBadge();
  const isRecurring = uid.includes('::');
  const scopeParam = deleteOccurrenceOnly ? '?scope=occurrence' : deleteFollowing ? '?scope=following' : '';
  fetch(`${API_BASE}/api/calendar/events/${encodeURIComponent(uid)}${scopeParam}`, {
    method: 'DELETE', credentials: 'same-origin',
  }).then(r => {
    // 404 = the event was already deleted by another session/device. That's
    // exactly the state we want, so treat it as success — don't restore the
    // row, otherwise the user can never clear stale cached events that were
    // deleted from desktop while mobile was open (and vice versa).
    if (!r.ok && r.status !== 404) throw new Error('HTTP ' + r.status);
    if (isRecurring) {
      _fetched.discard();
    }
  }).catch((e) => {
    // Server rejected — restore every uid we optimistically stripped.
    for (const [k, ev] of Object.entries(backups)) {
      _allEvents[k] = ev;
      if (Array.isArray(_events)) _events.push(ev);
    }
    if (window.uiModule) window.uiModule.showError('Termin konnte nicht gelöscht werden: ' + (e?.message || 'unbekannter Fehler'));
    if (_open) _render();
  });
  return { ok: true };
}

// ── Date helpers ──
// _ds, _addDays, _shiftDT, _localDateOf, _tzOffset live in ./calendar/utils.js
// _monthRange / _weekRange / _today depend on _ds so they stay here.

function _today() { return _ds(new Date()); }

function _monthRange(d) {
  const y = d.getFullYear(), m = d.getMonth();
  const first = new Date(y, m, 1);
  const dow = _weekStartSun ? first.getDay() : (first.getDay() + 6) % 7;
  const gs = new Date(y, m, 1 - dow);
  const ge = new Date(gs); ge.setDate(gs.getDate() + 42);
  return [_ds(gs), _ds(ge)];
}

function _weekRange(d) {
  const dow = _weekStartSun ? d.getDay() : (d.getDay() + 6) % 7;
  const s = new Date(d); s.setDate(d.getDate() - dow);
  const e = new Date(s); e.setDate(s.getDate() + 7);
  return [_ds(s), _ds(e)];
}

function _dayRange(d) {
  const e = new Date(d.getFullYear(), d.getMonth(), d.getDate() + 1);
  return [_ds(d), _ds(e)];
}

function _agendaRange(d) {
  const e = new Date(d); e.setMonth(e.getMonth() + 3);
  return [_ds(d), _ds(e)];
}

// The dates the current view shows, for fetching and refreshing.
function _viewRange() {
  if (_view === 'year') return [`${_currentDate.getFullYear()}-01-01`, `${_currentDate.getFullYear() + 1}-01-01`];
  if (_view === 'week') return _weekRange(_currentDate);
  if (_view === 'day') return _dayRange(_currentDate);
  if (_view === 'agenda') return _agendaRange(_currentDate);
  return _monthRange(_currentDate);
}

// One step back or forward in the current view (arrows, swipe, wheel).
function _stepView(direction) {
  _closePopovers();
  _miniOffset = 0;
  _slideDir = direction;
  if (_view === 'year') _currentDate = new Date(_currentDate.getFullYear() + direction, 0, 1);
  else if (_view === 'week') _currentDate.setDate(_currentDate.getDate() + 7 * direction);
  else if (_view === 'day') _currentDate.setDate(_currentDate.getDate() + direction);
  else if (_view === 'agenda') _currentDate.setDate(_currentDate.getDate() + 30 * direction);
  else _currentDate = new Date(_currentDate.getFullYear(), _currentDate.getMonth() + direction, 1);
}

function _eventsForDay(dateStr) {
  return _events.filter(e => {
    if (!_eventVisible(e)) return false;
    if (e.all_day) {
      // Zero-duration all-day event (dtstart == dtend) is a single-day event
      if (e.dtstart === e.dtend) return e.dtstart === dateStr;
      return e.dtstart <= dateStr && e.dtend > dateStr;
    }
    // Multi-day timed events: show on each day they span
    const startDate = _localDateOf(e.dtstart);
    const endDate = _localDateOf(e.dtend);
    if (startDate !== endDate) return startDate <= dateStr && endDate >= dateStr;
    return startDate === dateStr;
  });
}

function _calColor(ev) {
  // Custom bg-image colors fall back to the parent calendar's solid hex
  // in spots that need a plain color (dots, multi-day bars, week tile
  // borders). The full image is shown via _calItemBgStyle() where it
  // makes sense (event-item rows).
  if (_isCalBgImage(ev.color)) {
    const c = _calendars.find(c => c.href === ev.calendar_href);
    return c?.color || 'var(--accent)';
  }
  if (ev.color && !ev.color.startsWith('<')) return ev.color;
  const c = _calendars.find(c => c.href === ev.calendar_href);
  return c?.color || 'var(--accent)';
}

function _calEventFg(ev) {
  return _calReadableTextColor(_calColor(ev));
}

// Extra inline style for an event row when the event has a custom BG image.
// Returns '' for normal solid-color events.
function _calItemBgStyle(ev) {
  if (!_isCalBgImage(ev.color)) return '';
  const url = _calBgImageUrl(ev.color);
  return `background-image: linear-gradient(color-mix(in srgb, var(--bg) 70%, transparent), color-mix(in srgb, var(--bg) 70%, transparent)), url('${_cssUrlEscape(url)}'); background-size: cover; background-position: center;`;
}

function _todayCount() {
  const t = _today();
  return _events.filter(e => {
    if (!_eventVisible(e)) return false;
    if (e.all_day) {
      if (e.dtstart === e.dtend) return e.dtstart === t;
      return e.dtstart <= t && e.dtend > t;
    }
    return _localDateOf(e.dtstart) === t;
  }).length;
}

function _findEventByUid(uid) {
  return _allEvents[uid] || _events.find(e => e && e.uid === uid) || null;
}

// Escape for the calendar's own small windows, lists and questions: answered before
// everything else on the page (window, capture phase), the newest one first.
const _escapeStack = [];
let _escapeBound = false;
function _escapeFirst(onEscape) {
  _escapeStack.push(onEscape);
  if (!_escapeBound) {
    _escapeBound = true;
    window.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape' || !_escapeStack.length) return;
      e.preventDefault();
      e.stopPropagation();
      _escapeStack.at(-1)();
    }, true);
  }
  return onEscape;
}
function _escapeDone(onEscape) {
  const index = _escapeStack.lastIndexOf(onEscape);
  if (index !== -1) _escapeStack.splice(index, 1);
}

// Changing or deleting one date of a series asks, as common calendars do:
// "Nur dieser Termin", "Dieser und alle folgenden Termine" or "Alle Termine".
// Resolves to 'occurrence' | 'following' | 'series', or null when cancelled.
function _askSeriesScope(ev, { action = 'edit', allowOccurrence = true } = {}) {
  return new Promise(resolve => {
    const deleting = action === 'delete';
    const choices = [
      ...(allowOccurrence ? [['occurrence', 'Nur dieser Termin']] : []),
      ['following', 'Dieser und alle folgenden Termine'],
      ['series', 'Alle Termine'],
    ];
    const overlay = document.createElement('div');
    overlay.className = 'modal cal-choice-overlay';
    overlay.style.display = '';
    overlay.style.zIndex = String(topPortalZ());
    overlay.innerHTML = `
      <div class="modal-content styled-confirm-box cal-scope-dialog" role="dialog" aria-modal="true" aria-labelledby="cal-scope-title">
        <div class="modal-header"><h4 id="cal-scope-title">${deleting ? 'Wiederkehrenden Termin löschen' : 'Wiederkehrenden Termin speichern'}</h4></div>
        <div class="modal-body">
          ${ev?.summary ? `<p class="cal-scope-name">„${_e(ev.summary)}“</p>` : ''}
          <div class="cal-scope-options" role="radiogroup">
            ${choices.map(([value, label], index) => `<label class="cal-scope-option"><input type="radio" name="cal-scope" value="${value}"${index === 0 ? ' checked' : ''}> <span>${label}</span></label>`).join('')}
          </div>
        </div>
        <div class="modal-footer" style="gap:8px;flex-wrap:wrap;">
          <button class="confirm-btn confirm-btn-secondary" data-choice="cancel">Abbrechen</button>
          <button class="confirm-btn ${deleting ? 'confirm-btn-danger' : 'confirm-btn-primary'}" data-choice="ok">${deleting ? 'Löschen' : 'OK'}</button>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    const close = (value) => {
      _escapeDone(onKey);
      overlay.remove();
      resolve(value);
    };
    const onKey = _escapeFirst(() => close(null));
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay) return close(null);
      const btn = e.target.closest('[data-choice]');
      if (!btn) return;
      close(btn.dataset.choice === 'cancel' ? null : overlay.querySelector('input[name="cal-scope"]:checked')?.value || null);
    });
    overlay.querySelector('input[name="cal-scope"]:checked')?.focus();
  });
}

// One date of a series (its uid names the date); the series itself has no "::".
function _isSeriesDate(ev) {
  return !!(ev && ev.uid?.includes('::') && (ev.is_recurrence || ev.rrule));
}

async function _confirmAndDeleteEvent(ev) {
  if (!ev) return;
  const eventCalendar = _calendars.find(calendar => calendar.href === ev.calendar_href);
  const sourceCalendar = eventCalendar || { source: ev.source };
  if (isConnectedExternalCalendar(sourceCalendar) && !isManagedExternalCalendar(sourceCalendar)) {
    uiModule.showToast('CalDAV-Termine bleiben in MyAI schreibgeschützt.');
    return;
  }
  if (isManagedExternalCalendar(sourceCalendar)) {
    if (sourceCalendar.source === 'microsoft') {
      uiModule.showToast('Microsoft-Termine können hier noch nicht geändert oder gelöscht werden.');
      return;
    }
    try {
      await prepareCalendarWrite({ action: 'delete', calendarId: ev.calendar_href, uid: ev.uid });
    } catch (error) {
      uiModule.showToast(error.message || 'Änderung konnte nicht vorbereitet werden');
    }
    return;
  }
  const name = ev.summary ? `„${ev.summary}“` : 'diesen Termin';
  // The question replaces the small window, so Escape answers the question.
  _closePopovers();
  let scope = 'series';
  if (_isSeriesDate(ev)) {
    scope = await _askSeriesScope(ev, { action: 'delete' });
    if (!scope) return;
  } else {
    const ok = await uiModule.styledConfirm(`${name} löschen?`, { title: 'Termin löschen', confirmText: 'Löschen', cancelText: 'Abbrechen', danger: true });
    if (!ok) return;
  }
  try { await _deleteEvent(ev.uid, { scope }); setTimeout(() => _render(), 100); }
  catch (_) { uiModule.showToast('Löschen hat nicht geklappt'); }
}

// Per-event ⋮ menu: Bearbeiten / Löschen
function _wireQuickDelete(body) {
  body.querySelectorAll('.cal-event-more').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const uid = btn.dataset.uid;
      if (!uid) return;
      const ev = _findEventByUid(uid);
      if (!ev) return;
      _showEventMoreMenu(ev, btn);
    });
  });
}

function _clampDropdown(dropdown, anchorRect) {
  const margin = 8;
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const r = dropdown.getBoundingClientRect();
  const w = r.width, h = r.height;
  // Horizontal: prefer right-aligned with anchor, clamp to viewport
  let left = anchorRect.right - w;
  if (left + w > vw - margin) left = vw - margin - w;
  if (left < margin) left = margin;
  // Vertical: below anchor if it fits, else above
  let top = anchorRect.bottom + 4;
  if (top + h > vh - margin) {
    const above = anchorRect.top - 4 - h;
    top = above >= margin ? above : Math.max(margin, vh - margin - h);
  }
  dropdown.style.left = `${left}px`;
  dropdown.style.top = `${top}px`;
  dropdown.style.right = 'auto';
}

// „Kalender abgleichen“ (unter ⋯ Mehr): holt die verbundenen Kalender (Google, Microsoft, CalDAV) und lädt den sichtbaren
// Zeitraum neu. Rückmeldung als kurze Meldung, weil der Knopf selbst im Menü verschwindet.
let _syncRunning = false;
async function _syncNow() {
  if (_syncRunning) return;
  _syncRunning = true;
  uiModule?.showToast?.('Kalender werden abgeglichen …');
  const range = _viewRange();
  let syncData = { errors: [] };
  try {
    syncData = await _syncExternalCalendars();
    _allEvents = {};
    _fetched.discard();
    await _fetchCalendars();
    await _fetchEvents(range[0], range[1], /*force*/ true).catch(() => {});
  } finally {
    _syncRunning = false;
    if (_open) _render();
    uiModule?.showToast?.(syncData.errors?.length ? 'Kalender aktualisiert – ein Konto braucht deine Aufmerksamkeit' : 'Alle Kalender sind abgeglichen');
  }
}

// Small dropdown under `anchor`; items are {icon, label, onClick, danger}. A title names the question (O1 5b).
function _showCalDropdown(anchor, items, {title = ''} = {}) {
  document.querySelectorAll('.cal-event-dropdown').forEach(d => { if (typeof d._dismiss === 'function') d._dismiss(); else d.remove(); });
  const dropdown = document.createElement('div');
  dropdown.className = 'cal-event-dropdown';
  let closeMenu = () => dropdown.remove();
  const rect = anchor.getBoundingClientRect();
  dropdown.style.cssText = `position:fixed;z-index:${topPortalZ()};min-width:180px;background:var(--panel,var(--bg));border:1px solid var(--border);border-radius:var(--radius-m);box-shadow:0 8px 24px rgba(0,0,0,0.3);padding:4px;font-size:12px;top:${rect.bottom + 4}px;left:0px;visibility:hidden;`;

  const _item = (item, onClick) => {
    const it = document.createElement('div');
    it.className = 'dropdown-item-compact' + (item.danger ? ' dropdown-item-danger' : '') + (item.active ? ' is-active' : '');
    it.setAttribute('role', 'menuitem');
    it.tabIndex = 0;
    it.innerHTML = `${item.icon ? `<span class="dropdown-icon">${item.icon}</span>` : ''}<span>${item.label}</span>${item.hint ? `<kbd class="cal-menu-key">${item.hint}</kbd>` : ''}`;
    for (const [name, value] of Object.entries(item.attrs || {})) it.setAttribute(name, value);
    it.addEventListener('click', (e) => { e.stopPropagation(); onClick(); });
    it.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick(); } });
    return it;
  };

  dropdown.setAttribute('role', 'menu');
  if (title) {
    const heading = document.createElement('div');
    heading.className = 'cal-menu-title';
    heading.textContent = title;
    dropdown.setAttribute('aria-label', title);
    dropdown.appendChild(heading);
  }
  for (const item of items) {
    dropdown.appendChild(_item(item, () => { closeMenu(); item.onClick(); }));
  }

  document.body.appendChild(dropdown);
  dropdown._anchorRect = rect;
  _clampDropdown(dropdown, rect);
  dropdown.style.visibility = '';
  // Escape closes the menu first, not the calendar window under the pointer.
  const onEscape = _escapeFirst(() => closeMenu());
  closeMenu = bindMenuDismiss(dropdown, () => { _escapeDone(onEscape); dropdown.remove(); }, (ev2) => !dropdown.contains(ev2.target) && ev2.target !== anchor);
}

const _editIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>';

const _folderIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>';

// O1 3b: „Dem Projekt zuordnen …“ / „Aus dem Projekt nehmen“; die zweite Stufe (welches Projekt) im selben Menü.
async function _projectItems(ev, anchor) {
  const rect = anchor.getBoundingClientRect();
  // Das kleine Terminfenster ist zu, wenn die Projektwahl kommt: sie erscheint dann dort, wo das ⋯ war.
  const place = () => (anchor.isConnected ? anchor : { getBoundingClientRect: () => rect });
  const choices = await projectChoices(ev.uid, {
    pick: rows => _showCalDropdown(place(), rows.map(row => ({ icon: _folderIcon, label: _e(row.label), onClick: row.run })), { title: PROJECT_QUESTION }),
  });
  return choices.map(choice => ({ icon: _folderIcon, label: _e(choice.label), onClick: choice.run, attrs: { 'data-cal-project': '' } }));
}

async function _showEventMoreMenu(ev, anchor) {
  const project = await _projectItems(ev, anchor);
  _showCalDropdown(anchor, [
    { icon: _editIcon, label: 'Bearbeiten', onClick: () => { _closePopovers(); _showEventForm(ev); } },
    ...project,
    { icon: _trashIcon, label: 'Löschen', onClick: () => _confirmAndDeleteEvent(ev), danger: true },
  ]);
}

// ── Badge ──

const BADGE_SEEN_KEY = 'odysseus-calendar-badge-seen';

function _todayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function _isBadgeSeenToday() {
  try { return localStorage.getItem(BADGE_SEEN_KEY) === _todayStr(); } catch { return false; }
}

function _markBadgeSeen() {
  try { localStorage.setItem(BADGE_SEEN_KEY, _todayStr()); } catch {}
}

function _updateBadge() {
  const btn = document.getElementById('tool-calendar-btn');
  if (!btn) return;
  let badge = btn.querySelector('.cal-badge');
  const count = _todayCount();
  if (count > 0 && !_isBadgeSeenToday()) {
    if (!badge) { badge = document.createElement('span'); badge.className = 'cal-badge'; btn.appendChild(badge); }
    badge.title = `Heute ${count} ${count > 1 ? 'Termine' : 'Termin'}`;
  } else if (badge) badge.remove();
}

// ── Modal ──

function _getModal() {
  if (_modal) return _modal;
  _modal = document.createElement('div');
  _modal.id = 'calendar-modal';
  _modal.className = 'modal';
  _modal.style.display = 'none';
  _modal.innerHTML = `
    <div class="modal-content cal-modal-content">
      <div class="modal-header">
        <h4><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:6px"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>Kalender</h4>
        <button class="close-btn" id="cal-close" aria-label="Kalender schließen">✖</button>
      </div>
      <div class="cal-layout">
        <aside class="cal-side" id="cal-side" aria-label="Monatsübersicht und Kalender" hidden></aside>
        <div class="modal-body" id="cal-body"></div>
      </div>
      <button type="button" class="cal-fab myai-fab" id="cal-fab" title="Neuer Termin" aria-label="Neuer Termin">+</button>
    </div>`;
  document.body.appendChild(_modal);
  _modal.querySelector('#cal-fab').addEventListener('click', () => _createNew());
  _modal.querySelector('#cal-close').addEventListener('click', closeCalendar);
  _modal.addEventListener('click', (e) => { if (e.target === _modal) closeCalendar(); });
  // Make draggable via the shared helper (skipped for shell-managed workspace surfaces).
  {
    const content = _modal.querySelector('.modal-content');
    const header = _modal.querySelector('.modal-header');
    if (content && header) {
      makeWindowDraggable(_modal, { content, header });
    }
  }
  return _modal;
}

// ── Render dispatch ──

// Quick-add hint examples — the placeholder cycles through these every few
// seconds so users see different prompt shapes (events, deadlines, recurring).
const _QA_HINT_EXAMPLES = [
  'Zahnarzt morgen 14 Uhr',
  'Abendessen mit Anna Freitag 20 Uhr',
  'Kaffee mit Jonas Samstag 9 Uhr',
  'Mama anrufen morgen früh',
  'Friseur nächsten Dienstag 15 Uhr',
  'Steuererklärung bis Freitag abgeben',
  'Sport jeden Werktag 7 Uhr',
  'Flug nach Mallorca Sonntag 6:30',
  'Elternabend Montag 19 Uhr',
  'Müll rausbringen jeden Donnerstag',
];
function _initQuickAddHintCycle() {
  const span = document.getElementById('qa-hint-example');
  if (!span) return;
  // Pick one random example per calendar open — no interval cycling.
  const idx = Math.floor(Math.random() * _QA_HINT_EXAMPLES.length);
  span.textContent = _QA_HINT_EXAMPLES[idx];
}

// Stash the quick-add input's state (focus + caret + value) before a
// re-render so background fetches don't kick the user out mid-type. Picked
// up by _wireAll after the new DOM lands.
let _qaPendingRestore = null;
// True while the user is actively in the quick-add field. On mobile a
// programmatic re-focus after a DOM rebuild can't reopen the soft keyboard, so
// we must NOT swap the calendar body out from under an active quick-add — we
// defer the render and flush it on blur instead.
let _renderPending = false;
let _qaSubmitting = false;
function _qaTyping() {
  const el = document.getElementById('cal-quickadd');
  return !!el && document.activeElement === el;
}

// Update only the search-results portion of the day-detail panel, keeping
// the search input element itself in the DOM so the on-screen keyboard
// doesn't dismiss between keystrokes. Used by the search input's `input`
// listener instead of a full _render().
function _updateDaySearchResults() {
  const dayDetail = document.querySelector('.cal-day-detail');
  if (!dayDetail) { _render(); return; }
  // Searching forces a selected day so the panel is always available
  // (matches the logic in _render).
  if (_searchQuery && !_selectedDay) _selectedDay = _today();
  const ds = _selectedDay || _today();
  // Build the day-detail HTML in a detached node so we can extract its
  // children (results, header, etc.) without touching the live input.
  const tmp = document.createElement('div');
  tmp.innerHTML = _dayDetailHTML(ds);
  const fresh = tmp.querySelector('.cal-day-detail');
  if (!fresh) return;
  // Remove every child of the live day-detail except the search-wrap.
  const keep = dayDetail.querySelector('.cal-search-wrap');
  [...dayDetail.children].forEach(c => { if (c !== keep) c.remove(); });
  // Move children from the fresh build into the live panel, skipping
  // the duplicate search-wrap.
  [...fresh.children].forEach(c => {
    if (!c.classList.contains('cal-search-wrap')) dayDetail.appendChild(c);
  });
  // Re-wire click handlers on the newly-inserted event rows.
  dayDetail.querySelectorAll('.cal-event-item').forEach(it => {
    it.addEventListener('click', (e) => {
      if (e.target.closest('.cal-event-more')) return;
      const ev = _findEventByUid(it.dataset.uid);
      if (ev) _showEventInfo(ev, it);
    });
  });
  dayDetail.querySelector('#cal-add-day')?.addEventListener('click', () => _createNew(_selectedDay));
  _wireQuickDelete(dayDetail);
}

// Change the view and keep the date in focus, as common calendars do.
function _switchView(view) {
  _closePopovers();
  _miniOffset = 0;
  _setView(view);
  _searchQuery = '';
  if (_selectedDay && view !== 'agenda') _currentDate = new Date(_selectedDay + 'T00:00:00');
  // The schedule starts today so you see "what's coming up".
  if (view === 'agenda') _currentDate = new Date();
  _selectedDay = (view === 'month') ? _ds(_currentDate) : null;
  _render();
}

// Step between calendar views by "zoom level" — pinch IN goes year→month→week,
// pinch OUT goes the other way. Agenda is its own thing so it's excluded.
function _zoomView(direction) {
  const chain = ['year', 'month', 'week'];
  const idx = chain.indexOf(_view);
  if (idx < 0) return;
  const next = idx + direction;
  if (next < 0 || next >= chain.length) return;
  _switchView(chain[next]);
}

// Monotonic counter bumped on every _render() call. The async per-view
// render functions snapshot this at entry and bail before painting DOM if
// a newer render has already started. Stops fast prev/next/today clicks
// from letting a slow fetch clobber the latest layout.
let _renderToken = 0;
function _isStaleRender(t) { return t !== _renderToken; }

function _render() {
  // Don't rebuild the DOM while the user is typing in quick-add — defer it.
  if (_qaTyping()) { _renderPending = true; return; }
  _closePicker();
  const contextBody = document.getElementById('cal-body');
  if (contextBody) delete contextBody.dataset.myaiEventUid;
  _applyAutoView();
  _renderSide();
  // O1 KA2: the invitation to connect other calendars shows only while the calendar is still empty.
  const calModal = document.getElementById('calendar-modal');
  if (calModal) calModal.dataset.calEmpty = Object.keys(_allEvents).length ? '0' : '1';
  // Empty state: no calendars configured or connection failed
  if (!_calendars.length) {
    _renderEmpty();
    return;
  }
  _renderToken++;
  // Search now lives inside the day-detail panel and filters in place,
  // so we don't replace the whole calendar body when a query is active.
  // Force a selected day in month/week so the panel (and its search box)
  // is always available.
  if (_searchQuery && (_view === 'month' || _view === 'week' || _view === 'day') && !_selectedDay) {
    _selectedDay = _today();
  }
  if (_view === 'agenda') _renderAgenda();
  else if (_view === 'year') _renderYear();
  else if (_view === 'week' || _view === 'day') _renderWeek();
  else _renderMonth();
  // Prefetch adjacent in background after a short delay
  setTimeout(() => _prefetchAdjacent(), 200);
}

function _renderEmpty() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const hasError = !!_calendarsError;
  body.innerHTML = `
    <div class="cal-empty-state">
      <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.3">
        <rect x="3" y="4" width="18" height="18" rx="2"/>
        <line x1="16" y1="2" x2="16" y2="6"/>
        <line x1="8" y1="2" x2="8" y2="6"/>
        <line x1="3" y1="10" x2="21" y2="10"/>
      </svg>
      <div class="cal-empty-title">${hasError ? 'Kalender gerade nicht erreichbar' : 'Noch keine Kalender'}</div>
      <div class="cal-empty-msg">${hasError ? _e(_calendarsError) : 'Lege einen Kalender an oder importiere eine Kalenderdatei.'}</div>
      ${hasError ? `
        <button class="cal-btn cal-btn-primary" id="cal-goto-settings">Einstellungen öffnen</button>
      ` : `
        <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:4px;">
          <button class="cal-btn cal-btn-primary" id="cal-empty-new">Neuer Kalender</button>
          <button class="cal-btn" id="cal-empty-import">Kalenderdatei importieren</button>
        </div>
        <div style="margin-top:10px;font-size:11px;opacity:0.55;">Oder <a href="#" id="cal-empty-caldav" style="color:var(--accent, var(--red));text-decoration:none;font-weight:600;">einen Kalender verbinden</a>.</div>
      `}
    </div>`;
  document.getElementById('cal-goto-settings')?.addEventListener('click', () => {
    closeCalendar();
    const modal = document.getElementById('settings-modal');
    if (modal) {
      modal.classList.remove('hidden');
      const tab = modal.querySelector('[data-settings-tab="integrations"]');
      if (tab) tab.click();
    }
  });
  // New / Import open the calendar settings panel; the panel already
  // has the "New calendar" button and the .ics file picker. Import
  // triggers the file picker immediately so it's a one-click flow.
  document.getElementById('cal-empty-new')?.addEventListener('click', () => {
    _showCalSettings();
    setTimeout(() => document.getElementById('cal-settings-add')?.click(), 50);
  });
  document.getElementById('cal-empty-import')?.addEventListener('click', () => {
    _showCalSettings();
    setTimeout(() => document.getElementById('cal-import-file')?.click(), 50);
  });
  document.getElementById('cal-empty-caldav')?.addEventListener('click', (e) => {
    e.preventDefault();
    closeCalendar();
    // Integrations is an admin tab — settingsModule.open() only sets
    // the .active class for admin tabs; the actual panel renders via
    // adminModule.open(). Without the admin-first branch the modal
    // appears with Integrations highlighted but showing the previous
    // panel, so the user has to click the tab again to land there.
    if (window.adminModule && typeof window.adminModule.open === 'function') {
      try { window.adminModule.open('integrations'); return; } catch (_) {}
    }
    if (window.settingsModule && typeof window.settingsModule.open === 'function') {
      try { window.settingsModule.open('integrations'); return; } catch (_) {}
    }
    const modal = document.getElementById('settings-modal');
    if (modal) {
      modal.classList.remove('hidden');
      const tab = modal.querySelector('[data-settings-tab="integrations"]');
      if (tab) tab.click();
    }
  });
}

// ── Header + Filters (shared) ──

function _isoWeekNumber(d) {
  // ISO 8601: weeks start Monday; week 1 contains the year's first Thursday.
  const tgt = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  // Move to Thursday of this week (so the year is determined correctly).
  tgt.setDate(tgt.getDate() + 3 - ((tgt.getDay() + 6) % 7));
  const yearStart = new Date(tgt.getFullYear(), 0, 1);
  return Math.ceil(((tgt - yearStart) / 86400000 + 1) / 7);
}

function _viewTitle() {
  const d = _currentDate;
  if (_view === 'day') return d.toLocaleDateString('de-DE', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
  if (_view === 'year') return String(d.getFullYear());
  if (_view === 'agenda') return _ds(d) === _today() ? 'Ab heute' : 'Ab ' + formatDayLong(d);
  if (_view === 'week') {
    const [s, e] = _weekRange(d);
    const first = new Date(s + 'T00:00:00');
    const last = new Date(e + 'T00:00:00'); last.setDate(last.getDate() - 1);
    if (first.getMonth() !== last.getMonth()) {
      const short = x => x.toLocaleDateString('de-DE', { month: 'short' });
      return first.getFullYear() === last.getFullYear()
        ? `${short(first)} – ${short(last)} ${last.getFullYear()}`
        : `${short(first)} ${first.getFullYear()} – ${short(last)} ${last.getFullYear()}`;
    }
  }
  return MONTHS[d.getMonth()] + ' ' + d.getFullYear();
}

// Shorter form of a long date title for narrow windows ("Di., 8. Dez. 2026"); empty when the title is short anyway.
function _viewTitleShort() {
  const d = _currentDate;
  const short = x => x.toLocaleDateString('de-DE', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
  if (_view === 'day') return short(d);
  if (_view === 'agenda') return _ds(d) === _today() ? '' : 'Ab ' + short(d);
  return '';
}

// Toolbar like common calendars: Neuer Termin, Heute, ‹ ›, the period, and the view menu on the right.
function _headerHTML() {
  const weekSuffix = _view === 'week'
    ? ` <span class="cal-week-no">KW ${_isoWeekNumber(_currentDate)}</span>`
    : '';
  const stepName = { day: 'Tag', week: 'Woche', month: 'Monat', year: 'Jahr', agenda: 'Zeitraum' }[_view];
  const titleShort = _viewTitleShort();
  return `<div class="cal-toolbar">
    <div class="cal-toolbar-nav">
      <button class="cal-add-btn cal-add-btn-text cal-create-btn" id="cal-add" title="Neuer Termin (C)"><span class="cal-add-plus">+</span><span class="cal-add-label">Neuer Termin</span></button>
      <button class="cal-nav cal-today-btn" id="cal-today" title="Heute (T)">Heute</button>
      <button class="cal-nav" id="cal-prev" title="${stepName} zurück" aria-label="${stepName} zurück">&lsaquo;</button>
      <button class="cal-nav" id="cal-next" title="${stepName} weiter" aria-label="${stepName} weiter">&rsaquo;</button>
      <span class="cal-title">${titleShort ? `<span class="cal-title-long">${_e(_viewTitle())}</span><span class="cal-title-short">${_e(titleShort)}</span>` : _e(_viewTitle())}${weekSuffix}</span>
    </div>
    <span class="cal-toolbar-break" aria-hidden="true"></span>
    <div class="cal-toolbar-right">
      <button class="cal-nav cal-view-menu" id="cal-view-menu" type="button" aria-haspopup="menu" title="Ansicht wählen">${_VIEW_LABELS[_view]} <span aria-hidden="true">▾</span></button>
      <button class="cal-filter-toggle cal-nav" id="cal-more" type="button" aria-haspopup="menu" title="Mehr">⋯ Mehr</button>
    </div>
  </div>
  <div class="cal-quickadd-row" id="cal-quickadd-row">
    <input
      type="text"
      id="cal-quickadd"
      class="cal-quickadd-input"
      placeholder=" "
      aria-label="Termin schnell eintragen"
      autocomplete="off"
      maxlength="1000"
    />
    <span class="cal-quickadd-hint" id="cal-quickadd-hint" aria-hidden="true"><span class="qa-hint-accent">Schnell eintragen</span> – <span class="qa-hint-example" id="qa-hint-example">Zahnarzt morgen 14 Uhr</span> <svg class="qa-hint-enter" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="9 10 4 15 9 20"/><path d="M20 4v7a4 4 0 0 1-4 4H4"/></svg></span>
    <span class="cal-quickadd-status" id="cal-quickadd-status"></span>
  </div>`;
}

const _VIEW_LABELS = { day: 'Tag', week: 'Woche', month: 'Monat', year: 'Jahr', agenda: 'Terminübersicht' };
// Keys as in common calendars: D, W, M, Y (year), A (schedule).
const _VIEW_KEYS = { day: 'D', week: 'W', month: 'M', year: 'Y', agenda: 'A' };
const _TYPE_LABELS = {
  '!': '! Wichtig', work: 'Arbeit', personal: 'Privat', health: 'Gesundheit', travel: 'Reise',
  meal: 'Essen', social: 'Treffen', admin: 'Erledigungen', other: 'Sonstiges',
};
const _typeLabel = type => _TYPE_LABELS[type] || type;
// The local default calendar is stored as "Personal"; the name stays, the display is German.
const _calName = name => (name === 'Personal' ? 'Privat' : name);

function _calendarLabel(calendar) {
  const name = _calName(calendar.name);
  if (!_calendars.some(other => other.href !== calendar.href && _calName(other.name) === name)) return name;
  const source = {google: 'Google', microsoft: 'Outlook', caldav: 'Verbunden', ics: 'Kalender-Adresse'}[calendar.source] || 'MyAI';
  return `${name} · ${source}`;
}
const _IMPORTANCE_LABELS = { high: 'wichtig', critical: 'sehr wichtig' };
const _RSVP_LABELS = { accepted: 'zugesagt', tentative: 'vielleicht', declined: 'abgesagt', needsAction: 'offen' };
const _gearIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09a1.65 1.65 0 0 0-1-1.51 1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.6 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.68 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>';
const _syncIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 4v6h6"/><path d="M23 20v-6h-6"/><path d="M20.49 9A9 9 0 0 0 5.64 5.64L1 10m22 4l-4.64 4.36A9 9 0 0 1 3.51 15"/></svg>';
const _filterIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/></svg>';
const _searchIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35"/></svg>';
const _importIcon = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>';

function _filtersData() {
  // Build chip HTML once; reused by toolbar toggle + chip-row renderers.
  let calFilters = '';
  if (_calendars.length > 1) {
    calFilters = _calendars.map(c => {
      const off = _hiddenCals.has(c.href);
      return `<label class="cal-filter-item${off ? ' cal-filter-off' : ''}" data-href="${_e(c.href)}">
        <span class="cal-filter-dot" style="background:${c.color}"></span>${_e(_calendarLabel(c))}</label>`;
    }).join('');
  }
  const presentTypes = new Set(_events.map(e => e.event_type).filter(Boolean));
  const hasUntagged = _events.some(e => !e.event_type);
  const hasImportant = _events.some(e => e.importance === 'high' || e.importance === 'critical');
  if (hasImportant) presentTypes.add('!');
  const typeOrder = ['!', 'work', 'personal', 'health', 'travel', 'meal', 'social', 'admin', 'other'];
  let typeFilters = '';
  for (const t of typeOrder) {
    if (!presentTypes.has(t)) continue;
    const off = (t === '!') ? false : _hiddenTypes.has(t);
    const active = (t === '!') && _onlyImportant;
    const label = _typeLabel(t);
    typeFilters += `<label class="cal-filter-item${off ? ' cal-filter-off' : ''}${active ? ' cal-filter-active' : ''}${t === '!' ? ' cal-filter-important' : ''}" data-type="${t}">
      <span class="cal-filter-dot" style="background:${_TYPE_PALETTE[t]}"></span>${label}</label>`;
  }
  // „ohne Kategorie“ only means something next to other categories.
  if (hasUntagged && typeFilters) {
    const off = _hiddenTypes.has('__untagged__');
    typeFilters += `<label class="cal-filter-item${off ? ' cal-filter-off' : ''}" data-type="__untagged__">
      <span class="cal-filter-dot" style="background:${_TYPE_PALETTE.untagged}"></span>ohne Kategorie</label>`;
  }
  return { calFilters, typeFilters };
}

function _filtersRowHTML() {
  // Chip row beneath the toolbar — empty when collapsed.
  if (_filtersCollapsed) return '';
  const { calFilters, typeFilters } = _filtersData();
  if (!calFilters && !typeFilters) return '';
  const sep = (calFilters && typeFilters) ? '<span style="opacity:0.3;margin:0 4px">·</span>' : '';
  return `<div class="cal-filters">${calFilters}${sep}${typeFilters}</div>`;
}

function _eventVisible(e) {
  if (_hiddenCals.has(e.calendar_href)) return false;
  // "Only important" mode short-circuits category filters: nothing else
  // matters except whether the event itself is high/critical.
  if (_onlyImportant) {
    return e.importance === 'high' || e.importance === 'critical';
  }
  if (e.event_type) {
    if (_hiddenTypes.has(e.event_type)) return false;
  } else if (_hiddenTypes.has('__untagged__')) {
    return false;
  }
  return true;
}

// ── Month View ──

async function _renderMonth() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const _tk = _renderToken;
  const [rs, re] = _monthRange(_currentDate);
  await _fetchEvents(rs, re);
  if (_isStaleRender(_tk)) return; // newer render already in flight
  const today = _today();
  const y = _currentDate.getFullYear(), m = _currentDate.getMonth();

  const slideClass = _slideDir > 0 ? ' cal-slide-in-right' : _slideDir < 0 ? ' cal-slide-in-left' : '';
  _slideDir = 0;
  let h = _headerHTML() + _filtersRowHTML() + `<div class="cal-grid${slideClass}">`;
  h += '<div class="cal-week-headers">';
  for (const wd of (_weekStartSun ? WEEKDAYS_SUN : WEEKDAYS)) h += `<div class="cal-weekday">${wd}</div>`;
  h += '</div>';

  const first = new Date(y, m, 1);
  const dow = _weekStartSun ? first.getDay() : (first.getDay() + 6) % 7;
  const gs = new Date(y, m, 1 - dow);

  const multiDay = _events.filter(e => {
    if (!_eventVisible(e)) return false;
    const startD = new Date(e.dtstart), endD = new Date(e.dtend);
    return Math.round((endD - startD) / 86400000) > 1 || (!e.all_day && _localDateOf(e.dtstart) !== _localDateOf(e.dtend));
  });
  // The last day a bar covers: all-day ends are exclusive (a Sa–So holiday ends on Monday).
  const lastDayOf = md => (md.all_day && md.dtend > md.dtstart ? _addDays(md.dtend, -1) : _localDateOf(md.dtend));
  const multiUids = new Set(multiDay.map(e => e.uid));

  // Render 6 week rows. Each row is a positioned container that holds
  // 7 day cells AND any multi-day bars that span the row, drawn as an
  // absolute overlay on top of the cells. This avoids the old "each
  // bar lives inside its start cell and gets clipped at the cell edge"
  // problem so a multi-day event reads as one continuous line across
  // every day it covers.
  for (let row = 0; row < 6; row++) {
    // Count how many multi-day bars overlap any column in this row so
    // cells can reserve top padding for them — otherwise the bars
    // (drawn as absolute overlays) sit on top of the day-number and
    // single-event rows below.
    const rowStartCd0 = new Date(gs); rowStartCd0.setDate(gs.getDate() + row * 7);
    const rowEndCd0 = new Date(gs); rowEndCd0.setDate(gs.getDate() + row * 7 + 6);
    const rowStart0 = _ds(rowStartCd0);
    const rowEnd0 = _ds(rowEndCd0);
    const barsInRow = multiDay.filter(md => {
      const mdStart = _localDateOf(md.dtstart);
      const mdEnd = lastDayOf(md);
      return !(mdEnd < rowStart0 || mdStart > rowEnd0);
    }).length;
    h += `<div class="cal-week-row" style="--bars:${barsInRow}">`;
    // Day cells for this row
    for (let col = 0; col < 7; col++) {
      const i = row * 7 + col;
      const cd = new Date(gs); cd.setDate(gs.getDate() + i);
      const d = _ds(cd);
      const isOther = cd.getMonth() !== m;
      const cls = 'cal-day' + (isOther ? ' cal-other' : '') + (d === today ? ' cal-today' : '') + (d === _selectedDay ? ' cal-selected' : '');
      h += `<div class="${cls}" data-date="${d}"><span class="cal-day-num">${cd.getDate()}</span>`;
      // Single events — show up to 3 inline rows (multi-day events are
      // drawn separately as an overlay below).
      const singles = _eventsForDay(d).filter(e => !multiUids.has(e.uid));
      if (singles.length) {
        const maxInline = window.innerWidth <= 768 ? 2 : 3;
        const showInline = singles.slice(0, maxInline);
        for (const ev of showInline) {
          const t = ev.all_day ? '' : _fmtTime(ev.dtstart);
          const _impMark = ev.importance === 'critical' ? '<span style="color:var(--red);margin-right:2px" title="sehr wichtig">!!</span>'
                         : ev.importance === 'high' ? '<span style="color:var(--orange,#e5a33a);margin-right:2px" title="wichtig">!</span>' : '';
          const _typeBadge = ev.event_type ? `<span class="cal-event-type-badge" data-type="${_e(ev.event_type)}" title="${_e(_typeLabel(ev.event_type))}"></span>` : '';
          h += `<div class="cal-event-row" draggable="true" data-uid="${_e(ev.uid)}" title="${_e(ev.summary)}${ev.event_type ? ' · ' + _typeLabel(ev.event_type) : ''}${ev.importance && ev.importance !== 'normal' ? ' · ' + (_IMPORTANCE_LABELS[ev.importance] || ev.importance) : ''}">
            <span class="cal-event-row-dot" style="background:${_calColor(ev)}"></span>
            ${_typeBadge}
            ${t ? `<span class="cal-event-row-time">${t}</span>` : ''}
            <span class="cal-event-row-name">${_impMark}${_e(ev.summary)}</span>
          </div>`;
        }
        if (singles.length > maxInline) h += `<div class="cal-event-more">+${singles.length - maxInline} weitere</div>`;
      }
      h += '</div>';
    }
    // Multi-day overlay bars for this row. Stack each bar one slot below
    // the previous so two events on the same row don't overlap.
    let barSlot = 0;
    for (const md of multiDay) {
      const mdStart = _localDateOf(md.dtstart);
      const mdEnd = lastDayOf(md);
      // Compute the row's date range
      const rowStartCd = new Date(gs); rowStartCd.setDate(gs.getDate() + row * 7);
      const rowEndCd = new Date(gs); rowEndCd.setDate(gs.getDate() + row * 7 + 6);
      const rowStart = _ds(rowStartCd);
      const rowEnd = _ds(rowEndCd);
      if (mdEnd < rowStart || mdStart > rowEnd) continue; // not in this row
      // Column within the row where the bar starts and how many days it spans
      const startCol = mdStart < rowStart ? 0 : ((new Date(mdStart + 'T00:00:00') - rowStartCd) / 86400000);
      const endCol   = mdEnd > rowEnd     ? 6 : ((new Date(mdEnd   + 'T00:00:00') - rowStartCd) / 86400000);
      const startColInt = Math.round(startCol);
      const endColInt = Math.round(endCol);
      const span = endColInt - startColInt + 1;
      // Proportional offsets for timed events that span across midnight
      // (e.g. 8 PM Mon → 5 AM Tue). Without this, an overnight serve
      // window visually fills the ENTIRE next day even when it only
      // covers a few hours. All-day events keep the full-day shape.
      // Bar visually spans from column (col+startFrac) to (col+span-1+endFrac),
      // so a 8 PM→5 AM run shows ~17% of day 1 + ~21% of day 2, not 200%.
      let startFrac = 0;
      let endFrac = 1;
      if (!md.all_day) {
        try {
          const sIso = md.dtstart || '';
          const eIso = md.dtend || '';
          const sDate = sIso ? new Date(sIso) : null;
          const eDate = eIso ? new Date(eIso) : null;
          // First-visible-day fraction (0 = midnight start). Clamp to 0
          // when the event started before this row, so the bar still
          // starts at the row's left edge.
          if (sDate && !isNaN(sDate) && mdStart >= rowStart) {
            const midnight = new Date(sDate); midnight.setHours(0, 0, 0, 0);
            startFrac = Math.max(0, Math.min(1, (sDate - midnight) / 86400000));
          }
          if (eDate && !isNaN(eDate) && mdEnd <= rowEnd) {
            const midnight = new Date(eDate); midnight.setHours(0, 0, 0, 0);
            endFrac = Math.max(0, Math.min(1, (eDate - midnight) / 86400000));
            // CalDAV end-times are exclusive: an event ending at exactly
            // 00:00 on day N really ended at end-of-day N-1, so endFrac=0
            // would visually paint a zero-width slice. Snap to a small
            // visible minimum (5% of a day) so the bar still registers.
            if (endFrac === 0) endFrac = 1;
          }
        } catch (_) { startFrac = 0; endFrac = 1; }
      }
      h += `<div class="cal-multiday" style="--col:${startColInt};--span:${span};--slot:${barSlot};--start-frac:${startFrac.toFixed(4)};--end-frac:${endFrac.toFixed(4)};background:${_calColor(md)};--cal-event-fg:${_calEventFg(md)}" draggable="true" data-uid="${_e(md.uid)}" title="${_e(md.summary)}">${_e(md.summary)}</div>`;
      barSlot++;
    }
    h += '</div>';
  }
  h += '</div>';
  if (_selectedDay) h += _dayDetailHTML(_selectedDay);
  // Capture the grid's scroll position before innerHTML wipes it —
  // selecting a day shouldn't jump the user back to the top of the
  // month, that hides the row they just clicked.
  const _prevGrid = body.querySelector('.cal-grid');
  const _prevScroll = _prevGrid ? _prevGrid.scrollTop : 0;
  // If the user grabbed the quick-add field mid-fetch, skip the swap (which
  // would destroy the focused input + drop the keyboard) and defer until blur.
  if (_qaTyping()) { _renderPending = true; return; }
  body.innerHTML = h;
  const _newGrid = body.querySelector('.cal-grid');
  if (_newGrid && _prevScroll) _newGrid.scrollTop = _prevScroll;
  // On open, scroll today's cell into view so the current date is always
  // visible even when its row sits below the fold (mobile scrolls the grid).
  if (_scrollToTodayOnOpen) {
    _scrollToTodayOnOpen = false;
    const todayCell = body.querySelector('.cal-day.cal-today');
    if (todayCell && _newGrid) {
      requestAnimationFrame(() => {
        try { todayCell.scrollIntoView({ block: 'center', behavior: 'auto' }); }
        catch { _newGrid.scrollTop = Math.max(0, todayCell.offsetTop - _newGrid.clientHeight / 2); }
      });
    }
  }
  _wireAll(body);
  _updateBadge();
}

// ── Week View ──

// Hour-grid week view. Each column is a day; a vertical hour rail on the
// left labels 6am–11pm. Events render as absolute-positioned blocks.
// Drag on an empty cell to scaffold a new event for that range.
// Render the full 24-hour day so events at any hour are reachable.
// On first open the grid auto-scrolls to ~7 AM so the default landing
// still matches the old "morning is visible" behaviour; subsequent
// renders preserve whatever scrollTop the user is on.
const WEEK_HOUR_START = 0;
const WEEK_HOUR_END   = 24;
const WK_DEFAULT_SCROLL_HOUR = 7;
let _wkScrollY = null;       // remembered scroll position across renders
let _wkScrolledOnce = false; // tracks the first auto-scroll-to-morning
// KA1: after saving, the week shows the saved event (an hour above it), also when the
// week was hidden behind the editor while it was drawn.
let _wkFocusHour = null;
function _hourOf(isoStr) {
  if (typeof isoStr !== 'string' || isoStr.length < 13) return null;
  if (/[Zz]$|[+\-]\d{2}:?\d{2}$/.test(isoStr)) {
    const d = new Date(isoStr);
    return isNaN(d) ? null : d.getHours() + d.getMinutes() / 60;
  }
  const match = isoStr.match(/T(\d{2}):(\d{2})/);
  return match ? Number(match[1]) + Number(match[2]) / 60 : null;
}
function _focusWeekHour(hour) {
  if (hour == null) return;
  _wkFocusHour = hour;
  let shown = null;
  const until = Date.now() + 2500;
  const step = () => {
    const wrap = document.querySelector('#cal-body .cal-wk-wrap');
    // Each newly drawn, visible week is placed once; scrolling by hand afterwards stays.
    if (wrap && wrap !== shown && wrap.clientHeight > 0) {
      wrap.scrollTop = Math.max(0, (hour - 1) * WEEK_HOUR_PX);
      _wkScrollY = wrap.scrollTop;
      _wkScrolledOnce = true;
      shown = wrap;
    }
    if (Date.now() < until) requestAnimationFrame(step);
    else if (_wkFocusHour === hour) _wkFocusHour = null;
  };
  requestAnimationFrame(step);
}
// pixel height per hour — user-zoomable, persisted in localStorage so the
// preference sticks across reloads. Bounds keep the layout sane.
const WK_PX_MIN = 28;
const WK_PX_MAX = 120;
const WK_PX_DEFAULT = 64;
let WEEK_HOUR_PX = (() => {
  const saved = parseInt(localStorage.getItem('cal-wk-hour-px') || '', 10);
  return (saved >= WK_PX_MIN && saved <= WK_PX_MAX) ? saved : WK_PX_DEFAULT;
})();
function _wkSetZoom(px) {
  // Capture the hour currently at the top of the viewport so the same
  // hour stays put across the zoom-induced re-render — otherwise the
  // saved pixel scrollTop misaligns at the new px/hour.
  const wrap = document.querySelector('.cal-wk-wrap');
  let _hourAtTop = null;
  if (wrap && WEEK_HOUR_PX) _hourAtTop = wrap.scrollTop / WEEK_HOUR_PX;
  WEEK_HOUR_PX = Math.max(WK_PX_MIN, Math.min(WK_PX_MAX, Math.round(px)));
  try { localStorage.setItem('cal-wk-hour-px', String(WEEK_HOUR_PX)); } catch {}
  if (_hourAtTop != null) _wkScrollY = Math.round(_hourAtTop * WEEK_HOUR_PX);
  if (_view === 'week') _render();
}
function _wkZoomBy(delta) { _wkSetZoom(WEEK_HOUR_PX + delta); }
function _wkHours() { return WEEK_HOUR_END - WEEK_HOUR_START; }

// Round a Y offset (px from top of grid) to the nearest 15-minute slot,
// returns minutes-from-WEEK_HOUR_START.
function _wkPxToMin(y) {
  const totalMin = (y / WEEK_HOUR_PX) * 60;
  return Math.max(0, Math.round(totalMin / 15) * 15);
}
function _wkMinToHHMM(mins) {
  const t = WEEK_HOUR_START * 60 + mins;
  const h = Math.floor(t / 60), m = t % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
}
function _wkFormatHourLabel(h) {
  const use12 = (new Date()).toLocaleString('de-DE').toLowerCase().match(/am|pm/);
  if (!use12) return `${String(h).padStart(2, '0')}:00`;
  const ampm = h < 12 ? 'AM' : 'PM';
  const hh = ((h + 11) % 12) + 1;
  return `${hh} ${ampm}`;
}
function _wkEventTopHeight(ev, dayStr) {
  // Convert event start/end (local) into top/height in px relative to the
  // day's grid origin. Clamp to visible window.
  // The dtstart/dtend strings are like "2026-05-11T09:00:00" (no tz), so
  // pull the time portion directly to avoid TZ math drift; falls back to
  // Date math if the string isn't shaped as expected.
  const _toMin = (iso, fallbackDate) => {
    if (!iso) return null;
    const mins = _timeToMin(iso);
    if (mins !== null && iso.includes('T')) {
      // If the event spans into a previous/next day, clamp to today's bounds.
      const evDate = _localDateOf(iso);
      if (evDate < fallbackDate) return 0;             // event started before today
      if (evDate > fallbackDate) return 24 * 60;       // event ends after today
      return mins;
    }
    // All-day or date-only — treat as start of day.
    return 0;
  };
  const startMin = _toMin(ev.dtstart, dayStr);
  const endMin   = _toMin(ev.dtend, dayStr) ?? (startMin + 60);
  const gridStart = WEEK_HOUR_START * 60;
  const gridEnd   = WEEK_HOUR_END * 60;
  const sMin = Math.max(gridStart, startMin);
  const eMin = Math.min(gridEnd, Math.max(endMin, sMin + 15));
  const top = (sMin - gridStart) * (WEEK_HOUR_PX / 60);
  const height = Math.max(18, (eMin - sMin) * (WEEK_HOUR_PX / 60));
  return { top, height };
}

async function _renderWeek() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const _tk = _renderToken;
  // Stash current scroll so we can restore after re-render (zoom, drag,
  // etc. all rebuild the body).
  const _prevWrap = body.querySelector('.cal-wk-wrap');
  // A week drawn while hidden has no scroll position; it must not reset the remembered one to 00:00.
  if (_prevWrap && _prevWrap.clientHeight > 0) _wkScrollY = _prevWrap.scrollTop;
  const dayView = _view === 'day';
  const [rs, re] = dayView ? _dayRange(_currentDate) : _weekRange(_currentDate);
  await _fetchEvents(rs, re);
  if (_isStaleRender(_tk)) return;
  const today = _today();
  const ws = new Date(rs + 'T00:00:00');

  // Build day list once (used for both all-day strip and grid).
  const days = [];
  for (let i = 0; i < (dayView ? 1 : 7); i++) {
    const d = new Date(ws); d.setDate(ws.getDate() + i);
    days.push({ d, ds: _ds(d), idx: i });
  }

  // Hour rail on the left. The spacer up top hosts the zoom controls
  // (toolbar is already crowded — this empty 56-px corner is a free home).
  let railHtml = `<div class="cal-wk-rail">
    <div class="cal-wk-rail-spacer">
      <button class="cal-wk-zoom" id="cal-wk-zoom-out" title="Kleiner (–)" aria-label="Kleiner">−</button>
      <button class="cal-wk-zoom" id="cal-wk-zoom-in" title="Größer (+)" aria-label="Größer">+</button>
    </div>`;
  for (let h = WEEK_HOUR_START; h < WEEK_HOUR_END; h++) {
    railHtml += `<div class="cal-wk-rail-cell" style="height:${WEEK_HOUR_PX}px;"><span>${_wkFormatHourLabel(h)}</span></div>`;
  }
  railHtml += '</div>';

  // Day columns
  let colsHtml = '<div class="cal-wk-cols">';
  for (const { d, ds, idx } of days) {
    const isToday = ds === today;
    const allDayEvents = _eventsForDay(ds).filter(e => _eventVisible(e) && e.all_day);
    const timedEvents  = _eventsForDay(ds).filter(e => _eventVisible(e) && !e.all_day);

    const isSun = d.getDay() === 0;
    colsHtml += `<div class="cal-wk-col${isToday ? ' cal-wk-today' : ''}${isSun && !_weekStartSun ? ' cal-wk-sun' : ''}" data-date="${ds}">`;
    const dayName = dayView ? WEEKDAY_NAMES[d.getDay()] : (_weekStartSun ? WEEKDAYS_SUN : WEEKDAYS)[idx];
    colsHtml += `<button type="button" class="cal-wk-col-head" data-goto-day="${ds}" title="${_e(formatDayLong(d))} als Tag zeigen"><span class="cal-wk-dn">${dayName}</span><span class="cal-wk-dt">${d.getDate()}</span></button>`;
    // All-day strip
    colsHtml += `<div class="cal-wk-allday">`;
    for (const ev of allDayEvents) {
      colsHtml += `<div class="cal-wk-allday-event" data-uid="${_e(ev.uid)}" style="background:${_calColor(ev)};--cal-event-fg:${_calEventFg(ev)};" title="${_e(ev.summary)}">${_e(ev.summary)}</div>`;
    }
    colsHtml += `</div>`;
    // Hour-grid body
    colsHtml += `<div class="cal-wk-grid" data-date="${ds}" style="height:${_wkHours() * WEEK_HOUR_PX}px;">`;
    // Hour cell lines
    for (let h = WEEK_HOUR_START; h < WEEK_HOUR_END; h++) {
      colsHtml += `<div class="cal-wk-cell" data-hour="${h}" style="height:${WEEK_HOUR_PX}px;"></div>`;
    }
    // Now-line indicator (only on today)
    if (isToday) {
      const now = new Date();
      const minSinceStart = (now.getHours() - WEEK_HOUR_START) * 60 + now.getMinutes();
      if (minSinceStart >= 0 && minSinceStart <= _wkHours() * 60) {
        const top = minSinceStart * (WEEK_HOUR_PX / 60);
        colsHtml += `<div class="cal-wk-now" style="top:${top}px;"></div>`;
      }
    }
    // Timed event blocks. Each block carries a 6-px bottom-edge handle
    // for drag-to-resize (extend duration without opening the form).
    const boxes = timedEvents.map(ev => _wkEventTopHeight(ev, ds));
    const places = overlapColumns(boxes.map(box => ({ start: box.top, end: box.top + box.height })));
    for (const [n, ev] of timedEvents.entries()) {
      const { top, height } = boxes[n];
      const { column, columns } = places[n];
      // Allein bleibt ein Termin in voller Breite (CSS); sonst teilen sich die Gleichzeitigen die Spalte.
      const side = columns > 1 ? `left:calc(${column * 100 / columns}% + 1px);width:calc(${100 / columns}% - 2px);right:auto;` : '';
      const t = _fmtTime(ev.dtstart) + '–' + _fmtTime(ev.dtend);
      // Custom-bg events get the image as the tile background; solid-color
      // events keep the original tinted treatment.
      let bgDecl;
      if (_isCalBgImage(ev.color)) {
        const _url = _calBgImageUrl(ev.color);
        bgDecl = `background-image: linear-gradient(color-mix(in srgb, var(--bg) 55%, transparent), color-mix(in srgb, var(--bg) 55%, transparent)), url('${_cssUrlEscape(_url)}'); background-size: cover; background-position: center;`;
      } else {
        bgDecl = `background:color-mix(in srgb, ${_calColor(ev)} 18%, var(--bg));`;
      }
      colsHtml += `<div class="cal-wk-block${columns > 1 ? ' cal-wk-block-shared' : ''}" data-uid="${_e(ev.uid)}" style="top:${top}px;height:${height}px;${side}border-left-color:${_calColor(ev)};${bgDecl}">`;
      colsHtml += `<div class="cal-wk-block-name">${_e(ev.summary)}</div>`;
      colsHtml += `<div class="cal-wk-block-time">${t}</div>`;
      colsHtml += `<div class="cal-wk-block-resize" title="Ziehen, um die Dauer zu ändern"></div>`;
      colsHtml += `</div>`;
    }
    colsHtml += `</div></div>`;  // /cal-wk-grid /cal-wk-col
  }
  colsHtml += '</div>';

  let h = _headerHTML() + _filtersRowHTML();
  h += `<div class="cal-wk-wrap${dayView ? ' cal-wk-day' : ''}">${railHtml}${colsHtml}</div>`;
  // If the user grabbed the quick-add field mid-fetch, skip the swap (which
  // would destroy the focused input + drop the keyboard) and defer until blur.
  if (_qaTyping()) { _renderPending = true; return; }
  body.innerHTML = h;
  _wireAll(body);

  // Single click (tap) an event block → its small info window. A drag-to-move or
  // drag-to-resize sets `justResized` in its mouseup so the trailing click
  // doesn't also open it; the bottom-edge resize handle is ignored too.
  body.querySelectorAll('.cal-wk-block, .cal-wk-allday-event').forEach(el => {
    el.addEventListener('click', (e) => {
      if (e.target.classList.contains('cal-wk-block-resize')) return;
      if (el.dataset.justResized) { delete el.dataset.justResized; return; }
      e.stopPropagation();
      const ev = _events.find(x => x.uid === el.dataset.uid);
      if (ev) _showEventInfo(ev, el);
    });
  });
  // The date above a column opens that day; a click into the all-day strip makes an all-day appointment.
  body.querySelectorAll('[data-goto-day]').forEach(head => head.addEventListener('click', () => {
    _currentDate = new Date(head.dataset.gotoDay + 'T00:00:00');
    _switchView('day');
  }));
  body.querySelectorAll('.cal-wk-allday').forEach(strip => strip.addEventListener('click', (e) => {
    if (e.target.closest('.cal-wk-allday-event')) return;
    const ds = strip.closest('.cal-wk-col')?.dataset.date;
    if (ds) _showQuickCreate({ ds, allDay: true, anchorRect: strip.getBoundingClientRect() });
  }));

  // Drag the body of a block to reschedule (different day or time). The
  // bottom-edge handle has its own gesture (resize) and stops here, so
  // the two never fight. Same duration is preserved.
  body.querySelectorAll('.cal-wk-block').forEach(block => {
    block.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      if (e.target.classList.contains('cal-wk-block-resize')) return; // resize wins
      e.preventDefault();
      const uid = block.dataset.uid;
      const ev = _events.find(x => x.uid === uid);
      if (!ev) return;
      const cols = Array.from(body.querySelectorAll('.cal-wk-grid'));
      if (!cols.length) return;
      // Local/display timing
      const startMin0 = _timeToMin(ev.dtstart) ?? 0;
      const endMin0   = _timeToMin(ev.dtend) ?? startMin0 + 60;

      let durationMin = endMin0 - startMin0;
      const startDs = _localDateOf(ev.dtstart);
      const endDs = ev.dtend ? _localDateOf(ev.dtend) : startDs;
      if (endDs > startDs && endMin0 <= startMin0) {
        durationMin += 24 * 60;
      }
      durationMin = Math.max(15, durationMin);

      // Where did the cursor grab the block? (offset from block-top in px)
      const blockRect = block.getBoundingClientRect();
      const grabOffsetPx = e.clientY - blockRect.top;

      // Ghost that follows the cursor across columns.
      const ghost = block.cloneNode(true);
      ghost.classList.add('cal-wk-block-ghost');
      ghost.style.pointerEvents = 'none';
      ghost.style.opacity = '0.85';
      ghost.style.left = ghost.style.width = ghost.style.right = '';
      ghost.querySelector('.cal-wk-block-resize')?.remove();
      // Mute the original while dragging.
      block.style.opacity = '0.25';

      let nextDs = null;
      let nextStartMin = startMin0;
      let activeGrid = null;
      let moved = false;
      const _attachGhost = (grid) => {
        if (activeGrid === grid) return;
        activeGrid = grid;
        grid.appendChild(ghost);
      };
      const onMove = (mv) => {
        moved = true;
        // Pick the column under the cursor. If the cursor lands between
        // columns (gutter/border) or just outside the grid horizontally,
        // snap to the nearest column instead of giving up — that's why
        // horizontal cross-day drag could feel stuck before.
        let cur = cols.find(c => {
          const r = c.getBoundingClientRect();
          return mv.clientX >= r.left && mv.clientX <= r.right;
        });
        if (!cur) {
          let best = null, bestDist = Infinity;
          for (const c of cols) {
            const r = c.getBoundingClientRect();
            const cx = (r.left + r.right) / 2;
            const d = Math.abs(mv.clientX - cx);
            if (d < bestDist) { bestDist = d; best = c; }
          }
          cur = best;
        }
        if (!cur) return;
        _attachGhost(cur);
        const r = cur.getBoundingClientRect();
        const yIn = Math.max(0, Math.min(cur.clientHeight, mv.clientY - r.top));
        // Subtract the grab offset so the cursor stays at the same spot
        // inside the block as you drag it around.
        const blockTopY = yIn - grabOffsetPx;
        const snapMin = Math.max(0, Math.round(_wkPxToMin(blockTopY) / 15) * 15);
        nextStartMin = WEEK_HOUR_START * 60 + snapMin;
        nextDs = cur.dataset.date;
        const top = (nextStartMin - WEEK_HOUR_START * 60) * (WEEK_HOUR_PX / 60);
        const height = durationMin * (WEEK_HOUR_PX / 60);
        ghost.style.top = top + 'px';
        ghost.style.height = height + 'px';
        const hh = String(Math.floor(nextStartMin / 60)).padStart(2, '0');
        const mm = String(nextStartMin % 60).padStart(2, '0');
        const hh2 = String(Math.floor((nextStartMin + durationMin) / 60)).padStart(2, '0');
        const mm2 = String((nextStartMin + durationMin) % 60).padStart(2, '0');
        const timeEl = ghost.querySelector('.cal-wk-block-time');
        if (timeEl) timeEl.textContent = `${hh}:${mm}–${hh2}:${mm2}`;
      };
      const onUp = async (up) => {
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        ghost.remove();
        block.style.opacity = '';
        // Only suppress the trailing click-open if the user actually dragged —
        // a plain click (no movement) must still open the event.
        if (moved) block.dataset.justResized = '1';
        // Decide whether anything actually moved.
        const oldDs = _localDateOf(ev.dtstart);
        if (!nextDs) return;
        if (nextDs === oldDs && nextStartMin === startMin0) return;
        // Snapshot the original times so we can offer an Undo.
        const prevDtstart = ev.dtstart;
        const prevDtend = ev.dtend;
        const newEndMin = nextStartMin + durationMin;
        const hh = String(Math.floor(nextStartMin / 60)).padStart(2, '0');
        const mm = String(nextStartMin % 60).padStart(2, '0');
        const newDtstartDate = new Date(`${nextDs}T${hh}:${mm}:00`);
        const _tz = _tzOffsetForDate(newDtstartDate);
        const newDtstart = `${nextDs}T${hh}:${mm}:00${_tz}`;
        const newDtend = _addMinutesToLocalIso(newDtstart, durationMin);
        try {
          if (_isSeriesDate(ev)) {
            const scope = await _askSeriesScope(ev);
            const result = scope ? await _updateEvent(uid, { dtstart: newDtstart, dtend: newDtend }, { scope }) : null;
            _render();
            _offerSeriesUndo(result, 'Termin verschoben');
            return;
          }
          const result = await _updateEvent(uid, { dtstart: newDtstart, dtend: newDtend });
          if (result?.external && !result.ok) { _render(); return; }
          _render();
          _showCalUndoToast('Termin verschoben', async () => {
            try {
              await _updateEvent(uid, { dtstart: prevDtstart, dtend: prevDtend });
              _render();
            } catch (err) { console.error('Undo failed:', err); }
          });
        } catch {
          _render();
        }
      };
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });
  });

  // Drag the bottom edge of a timed block to extend / shrink the event.
  // Snaps to 15-min increments; releases with a PUT to /api/calendar/events.
  body.querySelectorAll('.cal-wk-block .cal-wk-block-resize').forEach(handle => {
    handle.addEventListener('mousedown', (e) => {
      if (e.button !== 0) return;
      e.stopPropagation();
      e.preventDefault();
      const block = handle.closest('.cal-wk-block');
      const grid = block.parentElement;
      const ds = grid.dataset.date;
      const uid = block.dataset.uid;
      const ev = _events.find(x => x.uid === uid);
      if (!ev || !grid || !ds) return;
      const startMin = _timeToMin(ev.dtstart) ?? 0;
      const initialTop = parseFloat(block.style.top || '0');
      const gridRect = grid.getBoundingClientRect();
      let newEndMin = startMin;
      let resized = false;
      const onMove = (mv) => {
        resized = true;
        const y = Math.max(0, Math.min(grid.clientHeight, mv.clientY - gridRect.top));
        // Snap to 15-min increments; enforce a 15-min minimum duration.
        newEndMin = Math.max(startMin + 15, Math.round(_wkPxToMin(y) / 15) * 15);
        const newHeight = Math.max(18, (newEndMin - startMin) * (WEEK_HOUR_PX / 60));
        block.style.height = newHeight + 'px';
        const timeEl = block.querySelector('.cal-wk-block-time');
        if (timeEl) {
          const hh = String(Math.floor(newEndMin / 60)).padStart(2, '0');
          const mm = String(newEndMin % 60).padStart(2, '0');
          timeEl.textContent = `${_fmtTime(ev.dtstart)}–${hh}:${mm}`;
        }
      };
      const onUp = async () => {
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        if (resized) block.dataset.justResized = '1';
        if (newEndMin === startMin) return;
        const prevDtend = ev.dtend;
        const durationMin = newEndMin - startMin;
        const newDtend = _addMinutesToLocalIso(ev.dtstart, durationMin);
        try {
          if (_isSeriesDate(ev)) {
            const scope = await _askSeriesScope(ev);
            const result = scope ? await _updateEvent(uid, { dtstart: _addMinutesToLocalIso(ev.dtstart, 0), dtend: newDtend }, { scope }) : null;
            _render();
            _offerSeriesUndo(result, 'Dauer geändert');
            return;
          }
          const result = await _updateEvent(uid, { dtend: newDtend });
          if (result?.external && !result.ok) { _render(); return; }
          _render();
          _showCalUndoToast('Dauer geändert', async () => {
            try {
              await _updateEvent(uid, { dtend: prevDtend });
              _render();
            } catch (err) { console.error('Undo failed:', err); }
          });
        } catch (err) {
          // Roll back the visual on failure
          _render();
        }
      };
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });
  });

  // Free time: a click makes one hour from that half hour, dragging over hours makes that range;
  // both open the small window, the marked time stays visible behind it.
  body.querySelectorAll('.cal-wk-grid').forEach(grid => {
    grid.addEventListener('mousedown', (e) => {
      // Don't start a drag-create when the press lands on an existing event.
      if (e.target.closest('.cal-wk-block')) return;
      if (e.button !== 0) return;
      e.preventDefault();
      _closePopovers();
      const rect = grid.getBoundingClientRect();
      const ds = grid.dataset.date;
      const startY = e.clientY - rect.top;
      let dragged = false;
      const ghost = document.createElement('div');
      ghost.className = 'cal-wk-ghost';
      grid.appendChild(ghost);
      const show = (startMin, endMin) => {
        ghost.style.top = (startMin / 60) * WEEK_HOUR_PX + 'px';
        ghost.style.height = ((endMin - startMin) / 60) * WEEK_HOUR_PX + 'px';
        ghost.dataset.start = _wkMinToHHMM(startMin);
        ghost.dataset.end = _wkMinToHHMM(Math.min(endMin, 24 * 60 - 1));
        ghost.textContent = `${ghost.dataset.start} – ${endMin >= 24 * 60 ? '24:00' : ghost.dataset.end}`;
      };
      const clickRange = () => {
        const startMin = Math.min(23 * 60, Math.floor(((startY / WEEK_HOUR_PX) * 60) / 30) * 30);
        show(startMin, startMin + 60);
      };
      const onMove = (mv) => {
        const y2 = Math.max(0, Math.min(grid.clientHeight, mv.clientY - rect.top));
        if (!dragged && Math.abs(y2 - startY) < 6) return;
        dragged = true;
        const y1 = Math.min(startY, y2);
        const yEnd = Math.max(startY, y2);
        const startMin = _wkPxToMin(y1);
        show(startMin, Math.max(_wkPxToMin(yEnd), startMin + 15));
      };
      const onUp = () => {
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        if (!dragged) clickRange();
        const end = ghost.dataset.end === '23:59' ? '00:00' : ghost.dataset.end;
        ghost.textContent = '(Kein Titel)';
        _showQuickCreate({ ds, start: ghost.dataset.start, end, anchorRect: ghost.getBoundingClientRect(), ghost });
      };
      clickRange();
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });
  });

  // Restore scroll. Default-land at WK_DEFAULT_SCROLL_HOUR the first time
  // week view opens; afterwards keep the user's last position.
  const _wrap = body.querySelector('.cal-wk-wrap');
  if (_wrap) {
    if (_wkFocusHour != null) {
      _wrap.scrollTop = Math.max(0, (_wkFocusHour - 1) * WEEK_HOUR_PX);
    } else if (_wkScrollY != null) {
      _wrap.scrollTop = _wkScrollY;
    } else if (!_wkScrolledOnce) {
      _wrap.scrollTop = WK_DEFAULT_SCROLL_HOUR * WEEK_HOUR_PX;
      // Only a visible week keeps this position; a hidden one tries again next time.
      _wkScrolledOnce = _wrap.clientHeight > 0;
    }
  }

  // Zoom buttons in the rail-spacer corner.
  document.getElementById('cal-wk-zoom-in')?.addEventListener('click', (e) => { e.stopPropagation(); _wkZoomBy(+12); });
  document.getElementById('cal-wk-zoom-out')?.addEventListener('click', (e) => { e.stopPropagation(); _wkZoomBy(-12); });

  // Keyboard zoom (`+` / `-`), Ctrl/Cmd-wheel zoom — both only fire while
  // we're in week view and no text input has focus.
  if (!body._wkZoomKeysWired) {
    body._wkZoomKeysWired = true;
    document.addEventListener('keydown', (e) => {
      if (_view !== 'week') return;
      const tag = (document.activeElement?.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
      if (e.key === '+' || e.key === '=' ) { e.preventDefault(); _wkZoomBy(+12); }
      else if (e.key === '-' || e.key === '_') { e.preventDefault(); _wkZoomBy(-12); }
      else if (e.key === '0') { e.preventDefault(); _wkSetZoom(WK_PX_DEFAULT); }
    });
  }
  body.querySelector('.cal-wk-wrap')?.addEventListener('wheel', (e) => {
    if (!(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    _wkZoomBy(e.deltaY < 0 ? +8 : -8);
  }, { passive: false });

  _updateBadge();
}

// ── Agenda View ──

async function _renderAgenda() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const _tk = _renderToken;
  // Fetch 3 months forward from current date
  const s = _ds(_currentDate);
  const eDate = new Date(_currentDate); eDate.setMonth(eDate.getMonth() + 3);
  const e = _ds(eDate);
  await _fetchEvents(s, e);
  if (_isStaleRender(_tk)) return;

  // Filter + group by date
  const visible = _events.filter(ev => !!_eventVisible(ev))
    .sort((a, b) => a.dtstart < b.dtstart ? -1 : 1);

  let h = _headerHTML() + _filtersRowHTML() + '<div class="cal-agenda">';
  // Group events by local date, then always surface today (when it's inside
  // the agenda window) even if it has no events, so the user can see "today".
  const byDate = new Map();
  for (const ev of visible) {
    const d = _localDateOf(ev.dtstart);
    if (!byDate.has(d)) byDate.set(d, []);
    byDate.get(d).push(ev);
  }
  const today = _today();
  if (today >= s && today <= e && !byDate.has(today)) byDate.set(today, []);
  const dates = [...byDate.keys()].sort();

  if (!dates.length) {
    // Empty-state mirrors the email panel: short message + a Settings ›
    // Integrations link to set up CalDAV, OR a quick "Create event" action.
    h += '<div class="cal-empty" style="display:flex;align-items:center;justify-content:center;gap:10px;flex-wrap:wrap;">' +
      '<span>Keine anstehenden Termine</span>' +
      '<span style="opacity:0.7;font-size:11px;">' +
        '<a href="#" data-cal-open-settings="integrations" style="color:var(--accent,var(--red));text-decoration:underline;">Kalender verbinden</a>' +
        ' &middot; ' +
        '<a href="#" data-cal-create-event="1" style="color:var(--accent,var(--red));text-decoration:underline;">Termin anlegen</a>' +
      '</span>' +
    '</div>';
  } else {
    for (const date of dates) {
      const evs = byDate.get(date);
      const todayBadge = (date === today) ? ' <span class="cal-agenda-today-badge">Heute</span>' : '';
      h += `<div class="cal-agenda-day${date === today ? ' is-today' : ''}"><div class="cal-agenda-date">${_fmtDate(date)}${todayBadge}</div>`;
      if (!evs.length) {
        h += '<div class="cal-agenda-empty">Keine Termine</div>';
      }
      for (const ev of evs) {
        const t = ev.all_day ? 'Ganztägig' : _fmtTime(ev.dtstart) + ' – ' + _fmtTime(ev.dtend);
        const _typeTag = ev.event_type
          ? `<span class="cal-event-tag" style="color:${_TYPE_PALETTE[ev.event_type] || _TYPE_PALETTE.other};border-color:${_TYPE_PALETTE[ev.event_type] || _TYPE_PALETTE.other}">#${_e(_typeLabel(ev.event_type))}</span>`
          : '';
        const _impMark = ev.importance === 'critical' ? '<span style="color:var(--red);margin-right:4px" title="sehr wichtig">!!</span>'
                       : ev.importance === 'high' ? '<span style="color:var(--orange,#e5a33a);margin-right:4px" title="wichtig">!</span>' : '';
        h += `<div class="cal-agenda-event" data-uid="${_e(ev.uid)}">
          <div class="cal-event-dot" style="background:${_calColor(ev)}"></div>
          <div class="cal-event-info">
            <div class="cal-event-name">${_impMark}${_e(ev.summary)} ${_typeTag}</div>
            <div class="cal-event-time">${t}${ev.location ? ' · ' + _locHTML(ev.location) : ''}</div>
          </div>
          <button class="cal-event-more" data-uid="${_e(ev.uid)}" title="Mehr" aria-label="Mehr">${_moreIcon}</button>
        </div>`;
      }
      h += '</div>';
    }
  }
  h += '</div>';
  // If the user grabbed the quick-add field mid-fetch, skip the swap (which
  // would destroy the focused input + drop the keyboard) and defer until blur.
  if (_qaTyping()) { _renderPending = true; return; }
  body.innerHTML = h;
  _wireAll(body);
  _wireQuickDelete(body);
  body.querySelectorAll('.cal-agenda-event').forEach(el => el.addEventListener('click', (e) => {
    if (e.target.closest('.cal-event-more')) return;
    const ev = _findEventByUid(el.dataset.uid);
    if (ev) _showEventInfo(ev, el);
  }));
  // Empty-state links: Settings › Integrations + Create event.
  body.querySelector('[data-cal-open-settings]')?.addEventListener('click', (e) => {
    e.preventDefault();
    closeCalendar();
    const modal = document.getElementById('settings-modal');
    if (modal) {
      modal.classList.remove('hidden');
      const tab = modal.querySelector('[data-settings-tab="integrations"]');
      if (tab) tab.click();
    }
  });
  body.querySelector('[data-cal-create-event]')?.addEventListener('click', (e) => {
    e.preventDefault();
    _createNew();
  });
  _updateBadge();
}

// ── Year View ──

async function _renderYear() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const _tk = _renderToken;
  const y = _currentDate.getFullYear();
  await _fetchEvents(`${y}-01-01`, `${y + 1}-01-01`);
  if (_isStaleRender(_tk)) return;
  const today = _today();

  let h = _headerHTML() + _filtersRowHTML() + '<div class="cal-year">';
  for (let m = 0; m < 12; m++) {
    h += `<div class="cal-year-month" data-month="${m}"><div class="cal-year-month-title">${MON_SHORT[m]}</div>`;
    h += '<div class="cal-year-grid">';
    for (const wd of (_weekStartSun ? ['S','M','T','W','T','F','S'] : ['M','T','W','T','F','S','S'])) h += `<div class="cal-year-wd">${wd}</div>`;
    const first = new Date(y, m, 1);
    const dow = _weekStartSun ? first.getDay() : (first.getDay() + 6) % 7;
    const daysInMonth = new Date(y, m + 1, 0).getDate();
    for (let p = 0; p < dow; p++) h += '<div class="cal-year-cell"></div>';
    for (let d = 1; d <= daysInMonth; d++) {
      const ds = `${y}-${String(m + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
      const evs = _eventsForDay(ds);
      const isToday = ds === today;
      let cls = 'cal-year-cell cal-year-day';
      if (isToday) cls += ' cal-year-today';
      if (evs.length) cls += ' cal-year-has';
      h += `<div class="${cls}" data-date="${ds}" title="${evs.length ? evs.length + (evs.length > 1 ? ' Termine' : ' Termin') : ''}">${d}</div>`;
    }
    h += '</div></div>';
  }
  h += '</div>';
  // If the user grabbed the quick-add field mid-fetch, skip the swap (which
  // would destroy the focused input + drop the keyboard) and defer until blur.
  if (_qaTyping()) { _renderPending = true; return; }
  body.innerHTML = h;
  _wireAll(body);
  // Month box click → jump to month view (but not when clicking a specific day)
  body.querySelectorAll('.cal-year-month').forEach(el => {
    el.addEventListener('click', (e) => {
      if (e.target.closest('.cal-year-day')) return;
      const m = parseInt(el.dataset.month);
      _currentDate = new Date(_currentDate.getFullYear(), m, 1);
      _view = 'month';
      _render();
    });
  });
  // Day click in year view → jump to month
  body.querySelectorAll('.cal-year-day').forEach(el => {
    el.addEventListener('click', () => {
      const d = el.dataset.date;
      _currentDate = new Date(d + 'T00:00:00');
      _selectedDay = d;
      _view = 'month';
      _render();
    });
  });
  _updateBadge();
}

// ── Shared HTML builders ──

function _dayDetailHTML(dateStr) {
  const isToday = dateStr === _today();
  // Search lives inside the day panel now — typing filters the panel
  // body to global search results instead of just this day's events.
  // Magnifying-glass icon inside the search field via a wrapper + padding-left.
  const searchInput = `<div class="cal-search-wrap">
    <svg class="cal-search-icon" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35"/></svg>
    <input type="search" class="cal-search-input cal-day-search" id="cal-search" placeholder="Alle Termine durchsuchen …" aria-label="Alle Termine durchsuchen" value="${_e(_searchQuery)}" />
  </div>`;
  let h = `<div class="cal-splitter" role="separator" aria-orientation="horizontal" tabindex="0" title="Ziehen, um die Größe zu ändern" aria-label="Größe ändern"><div class="cal-splitter-grip"></div></div>
    <div class="cal-day-detail">
    ${searchInput}
    <div class="cal-detail-header">
      <span>${_fmtDate(dateStr)}${isToday ? ' <span style="color:var(--accent, var(--red));font-weight:600;">(heute)</span>' : ''}</span>
      <button class="cal-add-btn cal-add-btn-text cal-add-btn-sm" id="cal-add-day" title="Neuer Termin"><span class="cal-add-plus">+</span><span class="cal-add-label">Neu</span></button>
    </div>`;
  if (_searchQuery) {
    const q = _searchQuery.toLowerCase();
    const results = Object.values(_allEvents || {})
      .filter(_eventVisible)
      .filter(e =>
        (e.summary || '').toLowerCase().includes(q) ||
        (e.description || '').toLowerCase().includes(q) ||
        (e.location || '').toLowerCase().includes(q)
      )
      .sort((a, b) => (a.dtstart || '').localeCompare(b.dtstart || ''));
    h += `<div class="cal-day-search-meta">${results.length} Treffer</div>`;
    if (!results.length) {
      h += '<div class="cal-empty">Keine passenden Termine</div>';
    } else {
      results.forEach(ev => {
        const date = ev.all_day ? ev.dtstart : _localDateOf(ev.dtstart);
        const t = ev.all_day ? 'Ganztägig' : _fmtTime(ev.dtstart) + ' – ' + _fmtTime(ev.dtend);
        const bgStyle = _calItemBgStyle(ev);
        h += `<div class="cal-event-item${bgStyle ? ' cal-event-item-bg' : ''}" data-uid="${_e(ev.uid)}"${bgStyle ? ` style="${bgStyle}"` : ''}>
          <div class="cal-event-dot" style="background:${_calColor(ev)}"></div>
          <div class="cal-event-info">
            <div class="cal-event-name">${_e(ev.summary)}</div>
            <div class="cal-event-time">${_fmtDate(date)} · ${t}</div>
            ${ev.location ? `<div class="cal-event-loc">${_locHTML(ev.location)}</div>` : ''}
          </div>
          <button class="cal-event-more" data-uid="${_e(ev.uid)}" title="Mehr" aria-label="Mehr">${_moreIcon}</button>
        </div>`;
      });
    }
    return h + '</div>';
  }
  const evs = _eventsForDay(dateStr);
  if (!evs.length) h += '<div class="cal-empty">Keine Termine</div>';
  else evs.forEach(ev => {
    const t = ev.all_day ? 'Ganztägig' : _fmtTime(ev.dtstart) + ' – ' + _fmtTime(ev.dtend);
    const _bgStyle = _calItemBgStyle(ev);
    h += `<div class="cal-event-item${_bgStyle ? ' cal-event-item-bg' : ''}" data-uid="${_e(ev.uid)}"${_bgStyle ? ` style="${_bgStyle}"` : ''}><div class="cal-event-dot" style="background:${_calColor(ev)}"></div><div class="cal-event-info"><div class="cal-event-name">${_e(ev.summary)}</div><div class="cal-event-time">${t}</div>${ev.location ? `<div class="cal-event-loc">${_locHTML(ev.location)}</div>` : ''}</div><button class="cal-event-more" data-uid="${_e(ev.uid)}" title="Mehr" aria-label="Mehr">${_moreIcon}</button></div>`;
  });
  return h + '</div>';
}

// ── Wire all common listeners ──

function _wireAll(body) {
  // ── Day-detail splitter (drag to resize) ────────────────────────
  // Restores the saved height each render so the user's choice survives
  // navigation between months/weeks. Drag adjusts a single CSS variable
  // on #cal-body — the grid clamps its height and the day-detail expands
  // / contracts accordingly via CSS rules.
  try {
    const calBody = document.getElementById('cal-body');
    const splitter = body.querySelector('.cal-splitter');
    if (calBody && splitter) {
      // Only seed from localStorage on the first wire-up. Subsequent
      // renders (every keystroke when the user is typing in search)
      // would otherwise clobber an in-progress focus-expand and bounce
      // the day-detail pane up and down on every character.
      const alreadySet = calBody.style.getPropertyValue('--cal-detail-h');
      if (!alreadySet) {
        const saved = parseInt(localStorage.getItem('odysseus.cal.detailH') || '0', 10);
        if (saved && saved > 80) calBody.style.setProperty('--cal-detail-h', saved + 'px');
      }
      let startY = 0, startH = 240, dragging = false;
      const onMove = (ev) => {
        if (!dragging) return;
        const y = ev.touches ? ev.touches[0].clientY : ev.clientY;
        // Drag UP (smaller y) → bigger day-detail. Allow the pane to grow
        // all the way to the top of the visible viewport so the user can
        // hide the calendar entirely. We leave ~24px headroom so the
        // splitter handle itself stays grabbable to drag back down.
        const vh = (window.visualViewport?.height) || window.innerHeight;
        const newH = Math.max(40, Math.min(vh - 24, startH + (startY - y)));
        calBody.style.setProperty('--cal-detail-h', newH + 'px');
      };
      const onUp = () => {
        if (!dragging) return;
        dragging = false;
        splitter.classList.remove('cal-splitter-dragging');
        document.removeEventListener('pointermove', onMove);
        document.removeEventListener('pointerup', onUp);
        document.removeEventListener('touchmove', onMove);
        document.removeEventListener('touchend', onUp);
        const cur = calBody.style.getPropertyValue('--cal-detail-h');
        const px = parseInt(cur, 10);
        if (px) { try { localStorage.setItem('odysseus.cal.detailH', String(px)); } catch {} }
      };
      const onDown = (ev) => {
        ev.preventDefault();
        dragging = true;
        splitter.classList.add('cal-splitter-dragging');
        startY = ev.touches ? ev.touches[0].clientY : ev.clientY;
        const detail = body.querySelector('.cal-day-detail');
        startH = detail ? detail.getBoundingClientRect().height : 240;
        document.addEventListener('pointermove', onMove);
        document.addEventListener('pointerup', onUp, { once: false });
        document.addEventListener('touchmove', onMove, { passive: false });
        document.addEventListener('touchend', onUp);
      };
      splitter.addEventListener('pointerdown', onDown);
      splitter.addEventListener('touchstart', onDown, { passive: false });

      // Double-tap (or double-click) the splitter to reset the day-detail
      // pane to its CSS default height.
      let _lastTap = 0;
      const resetSplit = () => {
        calBody.style.removeProperty('--cal-detail-h');
        try { localStorage.removeItem('odysseus.cal.detailH'); } catch {}
      };
      splitter.addEventListener('dblclick', resetSplit);
      splitter.addEventListener('touchend', () => {
        const now = Date.now();
        if (now - _lastTap < 320) {
          resetSplit();
          _lastTap = 0;
        } else {
          _lastTap = now;
        }
      });
    }
  } catch {}

  // ── Quick-add input ─────────────────────────────────────────────
  const _qaInput = document.getElementById('cal-quickadd');
  const _qaStatus = document.getElementById('cal-quickadd-status');
  _initQuickAddHintCycle();
  if (_qaInput && !_qaInput._wired) {
    _qaInput._wired = true;
    const _submitQA = async () => {
      const text = _qaInput.value.trim();
      if (!text || _qaSubmitting) return;
      // Use a flag rather than `disabled` to block double-submit — disabling
      // the input blurs it, which would flush a deferred render and wipe the
      // spinner's container mid-parse.
      _qaSubmitting = true;
      // Whirlpool spinner after the text — but only once parsing has run long
      // enough to be worth showing (~250ms), so fast parses don't flash it.
      let _qaSpin = null;
      let _qaSpinTimer = null;
      if (_qaStatus) {
        _qaStatus.textContent = '';
        try {
          const sp = (await import('./spinner.js?v=20261205v2')).default;
          _qaSpinTimer = setTimeout(() => {
            _qaSpin = sp.createWhirlpool(14);
            _qaSpin.element.style.cssText = 'display:inline-block;vertical-align:middle;position:relative;top:1px;left:-2px;margin-left:4px;';
            _qaStatus.appendChild(_qaSpin.element);
          }, 250);
        } catch {
          _qaSpinTimer = setTimeout(() => { if (_qaStatus) _qaStatus.textContent = 'wird gelesen …'; }, 250);
        }
      }
      try {
        const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
        const tzOffset = -new Date().getTimezoneOffset();
        // The same model the chat answers with (the chat page names it; nothing else is stored for this).
        let model = null;
        let modelProblem = '';
        try { model = await window.__myaiDocumentModel?.(); } catch (e) { modelProblem = e?.message || ''; }
        const chosen = model?.provider && model.model
          ? { provider: model.provider, model: model.model, base_url: model.base_url,
              ...(model.model_role ? { model_role: model.model_role } : {}) }
          : {};
        const res = await fetch(`${API_BASE}/api/calendar/quick-parse`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text, tz, tz_offset: tzOffset, ...chosen }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) {
          if (_qaStatus) _qaStatus.textContent = '';
          if (data.code === 'no_model') {
            // Without a model nothing can read the line; lead straight to the provider setup.
            // A main model that is only unavailable says so in its own words.
            const message = /Hauptmodell/.test(modelProblem) ? modelProblem : data.error;
            uiModule.showToast(message, { duration: 10000, action: 'KI verbinden', onAction: async () => {
              (await import('./myaiProviderSetup.js?v=20261223v52')).openProviderSetup();
            } });
            return;
          }
          // The server's sentences are complete German sentences; only an unknown failure gets a lead-in.
          uiModule.showError(data.error || (typeof data.detail === 'string' ? data.detail : '')
            || `Schnell eintragen hat nicht geklappt (Fehler ${res.status}).`);
          return;
        }
        // Open the editor with the parsed fields, so the person checks them before saving.
        const ev = data.event;
        const ds = (ev.dtstart || '').slice(0, 10);
        const de = (ev.dtend || '').slice(0, 10) || ds;
        const lastDay = ev.all_day && de > ds ? _addDays(de, -1) : de;
        _showEventForm(null, ds, lastDay, {
          allDay: !!ev.all_day, title: ev.summary || '',
          ...(ev.all_day ? {} : { start: _fmtTime(ev.dtstart) || undefined, end: _fmtTime(ev.dtend) || undefined }),
        });
        const set = (id, v) => { const el = document.getElementById(id); if (el && v != null) el.value = v; };
        set('cal-f-loc', ev.location);
        set('cal-f-desc', ev.description);
        document.getElementById('cal-f-loc')?.dispatchEvent(new Event('input'));
        // Reset for next quick add.
        _qaInput.value = '';
      } catch (e) {
        uiModule.showError('Schnell eintragen hat nicht geklappt: ' + e.message);
      } finally {
        _qaSubmitting = false;
        clearTimeout(_qaSpinTimer);
        if (_qaSpin) { try { _qaSpin.destroy(); } catch {} _qaSpin.element?.remove(); }
        if (_qaStatus) _qaStatus.textContent = '';
      }
    };
    _qaInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); _submitQA(); }
      else if (e.key === 'Escape') { _qaInput.value = ''; _qaInput.blur(); }
    });
    // Flush any render we deferred while the field was focused.
    _qaInput.addEventListener('blur', () => {
      if (_renderPending) { _renderPending = false; _render(); }
    });
  }
  // After a background re-render (e.g. /events fetch returning), restore
  // focus + caret + value so the user can keep typing uninterrupted.
  if (_qaInput && _qaPendingRestore) {
    _qaInput.value = _qaPendingRestore.value;
    _qaInput.focus();
    try {
      _qaInput.setSelectionRange(_qaPendingRestore.selStart, _qaPendingRestore.selEnd);
    } catch {}
    _qaPendingRestore = null;
  }
  // Q anywhere on the page (when not typing elsewhere) focuses quick-add.
  if (!body._qaShortcutWired) {
    body._qaShortcutWired = true;
    document.addEventListener('keydown', (e) => {
      if (!_open) return;
      if (e.key !== 'q' && e.key !== 'Q') return;
      const tag = (document.activeElement?.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
      const inp = document.getElementById('cal-quickadd');
      if (inp) { e.preventDefault(); inp.focus(); inp.select(); }
    });
  }

  // Pinch zoom on the calendar body changes the view granularity:
  // year ⇆ month ⇆ week. Pinch IN zooms to a tighter view, pinch OUT
  // zooms out. Fires once per gesture so a strong pinch doesn't skip
  // straight from year to week (the user gets one step at a time and
  // can release-and-pinch again).
  if (body && !body._pinchZoomWired) {
    body._pinchZoomWired = true;
    let pinchStart = 0, pinchActive = false, pinchFired = false;
    const dist = (ts) => Math.hypot(ts[0].clientX - ts[1].clientX, ts[0].clientY - ts[1].clientY);
    body.addEventListener('touchstart', (e) => {
      if (e.touches.length === 2) {
        pinchStart = dist(e.touches);
        pinchActive = true;
        pinchFired = false;
      }
    }, { passive: true });
    body.addEventListener('touchmove', (e) => {
      if (!pinchActive || pinchFired || e.touches.length !== 2) return;
      const ratio = dist(e.touches) / pinchStart;
      if (ratio > 1.35)      { _zoomView(+1); pinchFired = true; }
      else if (ratio < 0.7)  { _zoomView(-1); pinchFired = true; }
    }, { passive: true });
    body.addEventListener('touchend', (e) => {
      if (e.touches.length < 2) pinchActive = false;
    }, { passive: true });
  }

  // Touch swipe ← → on the calendar body switches months/weeks/etc. Only
  // fires when the swipe is clearly horizontal so vertical scrolling inside
  // long event lists isn't hijacked. Attached fresh on each render via
  // _wireAll → existing prev/next handlers do the actual navigation.
  if (body && !body._swipeWired) {
    body._swipeWired = true;
    let _sx = 0, _sy = 0, _t0 = 0, _tracking = false;
    body.addEventListener('touchstart', (e) => {
      if (!e.touches || e.touches.length !== 1) return;
      _sx = e.touches[0].clientX;
      _sy = e.touches[0].clientY;
      _t0 = Date.now();
      _tracking = true;
    }, { passive: true });
    body.addEventListener('touchend', (e) => {
      if (!_tracking) return;
      _tracking = false;
      const t = e.changedTouches && e.changedTouches[0];
      if (!t) return;
      const dx = t.clientX - _sx;
      const dy = t.clientY - _sy;
      const dt = Date.now() - _t0;
      // Threshold: at least 50px horizontal, dominant axis is horizontal,
      // and reasonably quick (under 600ms) so it feels intentional.
      if (Math.abs(dx) < 50) return;
      if (Math.abs(dx) < Math.abs(dy) * 1.3) return;
      if (dt > 600) return;
      if (dx < 0) document.getElementById('cal-next')?.click();
      else document.getElementById('cal-prev')?.click();
    }, { passive: true });
  }

  for (const [id, direction] of [['cal-prev', -1], ['cal-next', 1]]) {
    document.getElementById(id)?.addEventListener('click', () => {
      _stepView(direction);
      // Keep a day selected in month/week so the day-detail panel — which hosts
      // the search box — stays available (otherwise browsing hides search).
      _selectedDay = (_view === 'month' || _view === 'week' || _view === 'day') ? _ds(_currentDate) : null;
      _render();
    });
  }
  document.getElementById('cal-today')?.addEventListener('click', () => {
    _closePopovers();
    _currentDate = new Date();
    _selectedDay = (_view === 'agenda' || _view === 'year') ? null : _today();
    _miniOffset = 0;
    _render();
  });
  // If the user typed in quick-add but pressed „Neuer Termin“ instead of Enter, treat
  // it as a quick-add (parse the text) rather than opening a blank event — a
  // common mix-up since the two controls sit side by side.
  const _tryQuickAddFromButton = () => {
    const qa = document.getElementById('cal-quickadd');
    if (qa && qa.value.trim()) {
      qa.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      return true;
    }
    return false;
  };
  document.getElementById('cal-add')?.addEventListener('click', () => { if (!_tryQuickAddFromButton()) _createNew(); });
  document.getElementById('cal-add-day')?.addEventListener('click', () => { if (!_tryQuickAddFromButton()) _createNew(_selectedDay); });

  // Search input — re-render rebuilds the day-detail DOM on each keystroke,
  // so refocus and restore caret position to keep typing smooth.
  const searchInput = document.getElementById('cal-search');
  if (searchInput) {
    if (document.activeElement?.id === 'cal-search') {
      // First call after a re-render: refocus and place caret at end.
      searchInput.focus();
      const len = searchInput.value.length;
      try { searchInput.setSelectionRange(len, len); } catch {}
    }
    searchInput.addEventListener('input', (e) => {
      _searchQuery = e.target.value.trim();
      // Partial update: swap only the search results inside the day-detail
      // panel, leaving the search input element itself in place. A full
      // _render() destroys the input via innerHTML, and on iOS the
      // keyboard dismisses even if a brand-new input is focused
      // synchronously after. Keeping the same input element across
      // keystrokes is the only way to keep the keyboard up.
      _updateDaySearchResults();
    });
    // Mobile: when the search input gains focus the on-screen keyboard
    // pops up. Expand the day-detail pane to (near) the visible viewport
    // height so the search bar sits at the top of the screen, well above
    // the keyboard, instead of staying squashed behind it.
    searchInput.addEventListener('focus', () => {
      if (window.innerWidth > 768) return;
      const calBody = document.getElementById('cal-body');
      if (!calBody) return;
      const vh = (window.visualViewport?.height) || window.innerHeight;
      const target = vh - 24;
      // Skip if already expanded — every keystroke triggers a re-render
      // which re-focuses the input. Re-running this on each keystroke
      // would shove the layout around as the user types.
      const cur = parseInt(calBody.style.getPropertyValue('--cal-detail-h'), 10) || 0;
      if (cur >= target - 24) return;
      calBody.style.setProperty('--cal-detail-h', target + 'px');
    });
  }

  body.querySelector('#cal-view-menu')?.addEventListener('click', (e) => {
    _showCalDropdown(e.currentTarget, _VIEWS.map(view => ({
      label: _VIEW_LABELS[view], hint: _VIEW_KEYS[view], active: view === _view,
      attrs: { 'data-view': view }, onClick: () => _switchView(view),
    })));
  });
  // "Mehr": filter chips and .ics import live here instead of the toolbar.
  body.querySelector('#cal-more')?.addEventListener('click', (e) => {
    const { calFilters, typeFilters } = _filtersData();
    const items = [];
    // Im Fenster und im Reiter gibt es keine eigene Kopfzeile: „MyAI fragen“ steht dann hier (wie bei der Mail).
    const ask = document.querySelector('#calendar-modal .myai-workspace-assistant-trigger');
    if (ask && !ask.checkVisibility()) items.push({ icon: '<span aria-hidden="true">✦</span>', label: 'MyAI fragen', attrs: { 'data-cal-ask': '1' }, onClick: () => ask.click() });
    if (calFilters || typeFilters) {
      items.push({ icon: _filterIcon, label: _filtersCollapsed ? 'Filter zeigen' : 'Filter ausblenden', onClick: () => {
        _filtersCollapsed = !_filtersCollapsed;
        localStorage.setItem('cal-filters-collapsed', _filtersCollapsed ? '1' : '0');
        _render();
      } });
    }
    // The search sits below the month, beside the chosen day's appointments.
    items.push({ icon: _searchIcon, label: 'Termine durchsuchen', onClick: () => {
      if (_view !== 'month') _switchView('month');
      _selectedDay = _selectedDay || _today();
      _render();
      _until(() => document.getElementById('cal-search')).then(input => input?.focus());
    } });
    // Kalenderkonten, abgleichen und Einstellungen gehören hierher, überall gleich (PC, Fenster, Reiter, Handy).
    const accounts = document.querySelector('#calendar-modal .myai-calendar-add-account');
    if (accounts) items.push({ icon: _ICONS.calendar, label: 'Kalenderkonten', attrs: { 'data-cal-accounts': '1' }, onClick: () => accounts.click() });
    items.push({ icon: _syncIcon, label: 'Kalender abgleichen', attrs: { 'data-cal-sync': '1' }, onClick: () => void _syncNow() });
    items.push({ icon: _gearIcon, label: 'Kalender-Einstellungen', attrs: { 'data-cal-settings': '1' }, onClick: () => _showCalSettings() });
    items.push({ icon: _importIcon, label: 'Kalenderdatei importieren', onClick: () => {
      _showCalSettings();
      setTimeout(() => document.getElementById('cal-import-file')?.click(), 50);
    } });
    _showCalDropdown(e.currentTarget, items);
  });
  body.querySelectorAll('.cal-filter-item').forEach(it => it.addEventListener('click', (e) => {
    const href = it.dataset.href;
    const type = it.dataset.type;
    if (href) {
      // Solo-filter: click = show only this calendar; click again = show all.
      // Shift/Ctrl+click = toggle individually (legacy hide/show).
      const allHrefs = Array.from(body.querySelectorAll('.cal-filter-item[data-href]')).map(el => el.dataset.href);
      if (e.shiftKey || e.ctrlKey || e.metaKey) {
        _hiddenCals.has(href) ? _hiddenCals.delete(href) : _hiddenCals.add(href);
      } else {
        const soloed = !_hiddenCals.has(href) && allHrefs.every(h => h === href || _hiddenCals.has(h));
        if (soloed) {
          _hiddenCals.clear();
        } else {
          _hiddenCals.clear();
          allHrefs.forEach(h => { if (h !== href) _hiddenCals.add(h); });
        }
      }
    } else if (type) {
      // "!" chip toggles a separate "only important" axis — clicking it
      // doesn't solo-hide other categories the way a normal type chip does.
      if (type === '!') {
        _onlyImportant = !_onlyImportant;
        // Clear category hides so importance becomes the active filter.
        if (_onlyImportant) _hiddenTypes.clear();
      } else {
        const allTypes = Array.from(body.querySelectorAll('.cal-filter-item[data-type]'))
          .map(el => el.dataset.type)
          .filter(t => t !== '!');
        // Engaging a category filter cancels "only important" so it doesn't
        // silently keep filtering on top.
        _onlyImportant = false;
        if (e.shiftKey || e.ctrlKey || e.metaKey) {
          _hiddenTypes.has(type) ? _hiddenTypes.delete(type) : _hiddenTypes.add(type);
        } else {
          const soloed = !_hiddenTypes.has(type) && allTypes.every(t => t === type || _hiddenTypes.has(t));
          if (soloed) {
            _hiddenTypes.clear();
          } else {
            _hiddenTypes.clear();
            allTypes.forEach(t => { if (t !== type) _hiddenTypes.add(t); });
          }
        }
      }
    }
    _render();
  }));
  body.querySelectorAll('.cal-day[data-date]').forEach(cell => cell.addEventListener('click', (e) => {
    if (e.target.closest('.cal-event-item,.cal-multiday,.cal-event-row')) return;
    const d = cell.dataset.date;
    // The date number and „+N weitere“ open that day, as in common calendars.
    if (e.target.closest('.cal-day-num, .cal-event-more')) {
      _currentDate = new Date(d + 'T00:00:00');
      _switchView('day');
      return;
    }
    // On a PC a click into a day offers a new all-day appointment there (small window).
    // On a phone the first tap shows the day's appointments below, a second tap creates one.
    if (!_isPhone()) {
      const rect = cell.getBoundingClientRect();
      if (_selectedDay !== d) { _selectedDay = d; _render(); }
      _showQuickCreate({ ds: d, allDay: true, anchorRect: rect });
      return;
    }
    if (_selectedDay === d) {
      _createNew(d);
      return;
    }
    _selectedDay = d;
    _render();
  }));
  body.querySelectorAll('.cal-event-item, .cal-event-row, .cal-multiday').forEach(it => it.addEventListener('click', (e) => {
    if (e.target.closest('.cal-event-more')) return;
    e.stopPropagation();
    const ev = _findEventByUid(it.dataset.uid);
    if (ev) _showEventInfo(ev, it);
  }));
  _wireQuickDelete(body);

  // Drag
  body.querySelectorAll('[draggable="true"][data-uid]').forEach(el => {
    el.addEventListener('dragstart', (e) => {
      _dragUid = el.dataset.uid;
      e.dataTransfer.effectAllowed = 'move';
      el.classList.add('cal-dragging');
    });
    el.addEventListener('dragend', () => {
      el.classList.remove('cal-dragging');
      _dragUid = null;
      body.querySelectorAll('.cal-drag-over').forEach(d => d.classList.remove('cal-drag-over'));
    });
  });
  // Helper — find the day cell directly under the cursor at (x,y). Reading
  // it from the cursor is more reliable than trusting whichever cell fired
  // the `drop` event: if the user releases over a nested event item or
  // multi-day bar, the drop fires on the inner element and the calling
  // cell's `data-date` may be the wrong row.
  const _cellAtPoint = (x, y) => {
    const stack = document.elementsFromPoint ? document.elementsFromPoint(x, y) : [document.elementFromPoint(x, y)];
    for (const el of stack) {
      if (!el || !el.closest) continue;
      // Prefer the month-view day cell, fall back to any data-date target
      // (e.g. week-view column) so week-view drag still works.
      const dayCell = el.closest('.cal-day[data-date]');
      if (dayCell) return dayCell;
      const anyCell = el.closest('[data-date]');
      if (anyCell) return anyCell;
    }
    return null;
  };
  body.querySelectorAll('[data-date]').forEach(cell => {
    cell.addEventListener('dragover', (e) => {
      if (!_dragUid) return;
      e.preventDefault();
      // Only highlight the cell genuinely under the cursor — prevents two
      // adjacent cells flashing as the cursor crosses a border.
      const target = _cellAtPoint(e.clientX, e.clientY);
      body.querySelectorAll('.cal-drag-over').forEach(c => {
        if (c !== target) c.classList.remove('cal-drag-over');
      });
      if (target) target.classList.add('cal-drag-over');
    });
    cell.addEventListener('dragleave', (e) => {
      // Only clear if the cursor really left this cell (dragleave fires when
      // entering a child too — that's the flicker bug).
      const target = _cellAtPoint(e.clientX, e.clientY);
      if (target !== cell) cell.classList.remove('cal-drag-over');
    });
    cell.addEventListener('drop', async (e) => {
      e.preventDefault();
      e.stopPropagation();
      body.querySelectorAll('.cal-drag-over').forEach(c => c.classList.remove('cal-drag-over'));
      if (!_dragUid) return;
      // Drop target = whichever cell is actually under the cursor at release,
      // not the bubbling target. Fixes "drops on wrong day" reports.
      const target = _cellAtPoint(e.clientX, e.clientY) || cell;
      const nd = target.dataset.date;
      const ev = _events.find(e => e.uid === _dragUid);
      if (!ev || !nd) return;
      const od = _localDateOf(ev.dtstart);
      if (od === nd) return;
      const diff = Math.round((new Date(nd + 'T00:00:00') - new Date(od + 'T00:00:00')) / 86400000);
      // Snapshot the original times for undo BEFORE we mutate.
      const undoSnap = { uid: ev.uid, dtstart: ev.dtstart, dtend: ev.dtend };
      const moved = { dtstart: _shiftDT(ev.dtstart, diff), dtend: ev.dtend ? _shiftDT(ev.dtend, diff) : undefined };
      if (_isSeriesDate(ev)) {
        const scope = await _askSeriesScope(ev);
        const result = scope ? await _updateEvent(ev.uid, moved, { scope }) : null;
        _render();
        _offerSeriesUndo(result, 'Verschoben');
        return;
      }
      const result = await _updateEvent(ev.uid, moved);
      if (result?.external && !result.ok) { _render(); return; }
      _pushCalUndo({ label: 'move', run: () => _updateEvent(undoSnap.uid, { dtstart: undoSnap.dtstart, dtend: undoSnap.dtend || undefined }).then(_render) });
      _render();
      uiModule.showUndoToast('Verschoben', _popAndRunCalUndo, { hint: 'Ctrl+Z' });
    });
  });
}

// ── Undo stack (calendar) ──
const _calUndoStack = [];
function _pushCalUndo(entry) {
  _calUndoStack.push(entry);
  if (_calUndoStack.length > 20) _calUndoStack.shift();
}
function _popAndRunCalUndo() {
  const entry = _calUndoStack.pop();
  if (entry && typeof entry.run === 'function') {
    try { entry.run(); } catch {}
  }
}
// Ctrl/Cmd+Z anywhere inside the calendar modal undoes the last drag-move.
if (typeof window !== 'undefined' && !window._calUndoBound) {
  window._calUndoBound = true;
  document.addEventListener('keydown', (e) => {
    if (!(e.ctrlKey || e.metaKey) || e.key !== 'z' || e.shiftKey) return;
    // Skip if the user's typing in a real field — let the browser's text undo run.
    const t = e.target;
    if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable)) return;
    const modal = document.getElementById('calendar-modal');
    if (!modal || modal.classList.contains('hidden') || !_calUndoStack.length) return;
    e.preventDefault();
    _popAndRunCalUndo();
  });
}

// ── Calendar Settings ──

async function _showCalSettings() {
  const existing = document.getElementById('cal-settings-panel');
  if (existing) { existing.remove(); return; }

  const cals = _calendars;
  const COLORS = ['#5b8abf','#4caf50','#ff9800','#e91e63','#9c27b0','#00bcd4','#795548','#607d8b','#f44336','#7c4dff'];

  const overlay = document.createElement('div');
  overlay.id = 'cal-settings-panel';
  overlay.className = 'modal';
  overlay.style.display = 'flex';
  overlay.style.zIndex = '999';
  overlay.innerHTML = `
    <div class="modal-content" style="width:420px;max-width:92vw;">
      <div class="modal-header">
        <h4>Kalender-Einstellungen</h4>
        <button class="close-btn" id="cal-settings-close" aria-label="Kalender-Einstellungen schließen">\u2716</button>
      </div>
      <div class="modal-body" style="padding:16px;display:flex;flex-direction:column;gap:16px;">
        <div>
          <div style="font-size:11px;opacity:0.5;margin-bottom:6px;">Deine Kalender</div>
          <div id="cal-settings-list" style="display:flex;flex-direction:column;gap:4px;">
            ${cals.map(c => `
              <div class="cal-settings-row" data-id="${_e(c.href)}" style="display:flex;align-items:center;gap:8px;padding:6px 8px;border-radius:var(--radius-m);background:color-mix(in srgb, var(--fg) 4%, transparent);">
                <input type="color" value="${c.color || '#5b8abf'}" class="cal-s-color" title="Farbe" aria-label="Farbe" style="width:24px;height:24px;border:none;background:none;cursor:pointer;padding:0;border-radius:var(--radius-circle);overflow:hidden;" />
                <input type="text" value="${_e(_calName(c.name))}" class="cal-s-name" aria-label="Name des Kalenders" style="flex:1;background:none;border:1px solid var(--border);border-radius:var(--radius-s);padding:3px 6px;color:var(--fg);font-size:12px;" />
                <button class="cal-s-del" title="Kalender löschen" aria-label="Kalender löschen" style="background:none;border:none;color:var(--accent, var(--red));opacity:0.75;cursor:pointer;padding:2px;display:flex;position:relative;top:4px;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg></button>
              </div>
            `).join('')}
          </div>
          <div id="cal-write-settings" style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border);"></div>
          <button class="memory-toolbar-btn" id="cal-settings-add" style="margin-top:8px;">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="var(--accent, var(--red))" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
            Neuer Kalender
          </button>
        </div>
        <div style="border-top:1px solid var(--border);padding-top:12px;">
          <div style="font-size:11px;opacity:0.5;margin-bottom:6px;">Kalenderdatei importieren</div>
          <div style="display:flex;gap:8px;align-items:center;">
            <label class="memory-toolbar-btn" style="cursor:pointer;">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="position:relative;top:5px;margin-right:3px;"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
              <span style="position:relative;top:4px;">Datei wählen (.ics)</span>
              <input type="file" accept=".ics,.ical" id="cal-import-file" style="display:none;" />
            </label>
            <span id="cal-import-status" style="font-size:11px;opacity:0.6;"></span>
          </div>
          <div style="font-size:10px;opacity:0.4;margin-top:4px;">Wähle eine Kalenderdatei (.ics), um ihre Termine zu übernehmen. Google Kalender, Apple Kalender und Outlook können solche Dateien speichern.</div>
        </div>
        <div style="border-top:1px solid var(--border);padding-top:12px;">
          <div style="font-size:11px;opacity:0.5;margin-bottom:6px;">Kalender exportieren</div>
          <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
            ${cals.map(c => `
              <button class="memory-toolbar-btn cal-s-export-chip" data-id="${_e(c.href)}" title="${_e(_calendarLabel(c))} als .ics herunterladen" style="cursor:pointer;">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="position:relative;top:2px;margin-right:3px;"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
                <span style="position:relative;top:1px;">${_e(_calendarLabel(c))}</span>
              </button>
            `).join('')}
          </div>
          <div style="font-size:10px;opacity:0.4;margin-top:4px;">Lade einen Kalender als .ics-Datei herunter, als Sicherung oder für ein anderes Programm.</div>
        </div>
        <div style="border-top:1px solid var(--border);padding-top:12px;">
          <div style="font-size:11px;opacity:0.5;margin-bottom:6px;">Woche beginnt am</div>
          <div style="display:flex;gap:6px;">
            <button id="cal-wstart-mon" type="button" style="font-size:12px;padding:3px 10px;border-radius:var(--radius-s);border:1px solid var(--border);background:${!_weekStartSun ? 'color-mix(in srgb, var(--accent,var(--red)) 18%, var(--panel))' : 'var(--panel)'};color:var(--fg);cursor:pointer;transition:background 0.1s,border-color 0.1s;outline:none;">Montag</button>
            <button id="cal-wstart-sun" type="button" style="font-size:12px;padding:3px 10px;border-radius:var(--radius-s);border:1px solid var(--border);background:${_weekStartSun ? 'color-mix(in srgb, var(--accent,var(--red)) 18%, var(--panel))' : 'var(--panel)'};color:var(--fg);cursor:pointer;transition:background 0.1s,border-color 0.1s;outline:none;">Sonntag</button>
          </div>
        </div>
        <div style="border-top:1px solid var(--border);padding-top:12px;">
          <div style="font-size:11px;opacity:0.5;margin-bottom:6px;">Abgleich</div>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <button class="memory-toolbar-btn" id="cal-settings-sync-now" style="cursor:pointer;">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" style="position:relative;top:2px;margin-right:3px;"><polyline points="23 4 23 10 17 10"/><polyline points="1 20 1 14 7 14"/><path d="M3.51 9a9 9 0 0 1 14.85-3.36L23 10M1 14l4.64 4.36A9 9 0 0 0 20.49 15"/></svg>
              <span style="position:relative;top:1px;">Jetzt abgleichen</span>
            </button>
            <span id="cal-settings-sync-status" style="font-size:11px;opacity:0.6;"></span>
          </div>
          <div style="font-size:10px;opacity:0.4;margin-top:4px;">Ruft die ausgewählten externen Kalender ab.</div>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);
  mountCalendarWriteSettings(overlay.querySelector('#cal-write-settings'), cals, {
    onChanged: () => { _fetched.discard(); _render(); },
  });

  const cleanup = () => overlay.remove();
  escCloses(overlay, cleanup);
  overlay.querySelector('#cal-settings-close').addEventListener('click', cleanup);
  overlay.addEventListener('click', (e) => { if (e.target === overlay) cleanup(); });

  // Week-start toggle: save to localStorage, update module state, re-render.
  const _monBtn = overlay.querySelector('#cal-wstart-mon');
  const _sunBtn = overlay.querySelector('#cal-wstart-sun');
  const _activeStyle  = 'color-mix(in srgb, var(--accent,var(--red)) 18%, var(--panel))';
  const _inactiveStyle = 'var(--panel)';
  const _applyWeekStartActive = () => {
    if (_monBtn) _monBtn.style.background = _weekStartSun ? _inactiveStyle : _activeStyle;
    if (_sunBtn) _sunBtn.style.background = _weekStartSun ? _activeStyle : _inactiveStyle;
  };
  _monBtn?.addEventListener('click', () => {
    _weekStartSun = false;
    localStorage.setItem('cal-week-start', 'mon');
    _applyWeekStartActive();
    if (_open) _render();
  });
  _sunBtn?.addEventListener('click', () => {
    _weekStartSun = true;
    localStorage.setItem('cal-week-start', 'sun');
    _applyWeekStartActive();
    if (_open) _render();
  });

  // Create a new (local) calendar. Defaults the name + next palette color, then
  // reopens the panel so the user can rename it inline and pick a color.
  overlay.querySelector('#cal-settings-add')?.addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    const color = COLORS[_calendars.length % COLORS.length];
    try {
      const r = await fetch(`${API_BASE}/api/calendar/calendars?name=${encodeURIComponent('Neuer Kalender')}&color=${encodeURIComponent(color)}`, { method: 'POST', credentials: 'same-origin' });
      const d = await r.json().catch(() => ({}));
      if (!r.ok || !d.ok) throw new Error(d.error || 'Kalender konnte nicht angelegt werden');
      _calendars.push({ name: d.name, href: d.id, color: d.color });
      _allEvents = {}; _fetched.discard();
      _render();
      cleanup();
      _showCalSettings();
      // Focus the new row's name field so it's ready to rename.
      setTimeout(() => {
        const rows = document.querySelectorAll('#cal-settings-list .cal-settings-row');
        const last = rows[rows.length - 1];
        const nm = last?.querySelector('.cal-s-name');
        if (nm) { nm.focus(); nm.select(); }
      }, 30);
    } catch (err) {
      btn.disabled = false;
      if (window.showError) window.showError(err.message || 'Kalender konnte nicht angelegt werden');
      else console.error(err);
    }
  });

  // Color + name changes
  overlay.querySelectorAll('.cal-settings-row').forEach(row => {
    const id = row.dataset.id;
    const colorInput = row.querySelector('.cal-s-color');
    const nameInput = row.querySelector('.cal-s-name');
    const delBtn = row.querySelector('.cal-s-del');
    const calendar = _calendars.find(c => c.href === id);
    if (calendar?.account_id?.startsWith('oauth-')) {
      colorInput.disabled = true;
      nameInput.readOnly = true;
      delBtn.style.display = 'none';
      return;
    }

    let saveTimer;
    const save = () => {
      clearTimeout(saveTimer);
      saveTimer = setTimeout(async () => {
        await fetch(`${API_BASE}/api/calendar/calendars/${id}?name=${encodeURIComponent(nameInput.value)}&color=${encodeURIComponent(colorInput.value)}`, { method: 'PUT' });
        if (uiModule?.showToast) uiModule.showToast(`„${nameInput.value || 'Kalender'}“ gespeichert`);
        // Update local calendar list
        const c = _calendars.find(c => c.href === id);
        if (c) { c.name = nameInput.value; c.color = colorInput.value; }
        // Update colors on cached events
        for (const uid of Object.keys(_allEvents)) {
          if (_allEvents[uid].calendar_href === id) {
            _allEvents[uid].color = colorInput.value;
            _allEvents[uid].calendar = nameInput.value;
          }
        }
       
        _fetched.discard();
        _render();
      }, 300);
    };
    colorInput.addEventListener('input', save);
    nameInput.addEventListener('change', save);
    // Upgrade the native color box into the app's themed color picker.
    try { attachColorPicker(colorInput); } catch (_) {}

    delBtn.addEventListener('click', async () => {
      const name = nameInput.value;
      if (!await window.styledConfirm(`Kalender „${name}“ mit allen Terminen löschen?`, { title: 'Kalender löschen', confirmText: 'Löschen', cancelText: 'Abbrechen', danger: true })) return;
      await fetch(`${API_BASE}/api/calendar/calendars/${id}`, { method: 'DELETE' });
      row.remove();
      _allEvents = {}; _fetched.discard();
      _calendars = _calendars.filter(c => c.href !== id);
      _render();
    });
  });

  // ICS import
  overlay.querySelector('#cal-import-file').addEventListener('change', async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const status = overlay.querySelector('#cal-import-status');
    status.textContent = 'Wird importiert …';
    try {
      const fd = new FormData();
      fd.append('file', file);
      const zone = encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || '');
      const res = await fetch(`${API_BASE}/api/calendar/import?zone=${zone}`, { method: 'POST', body: fd, credentials: 'same-origin' });
      // Try JSON first; fall back to text so HTML auth-walls and bare
      // 500s surface something the user can act on instead of the
      // generic "Import failed".
      let data = null, raw = '';
      try { data = await res.clone().json(); } catch (_) { raw = await res.text().catch(() => ''); }
      if (res.ok && data && data.ok) {
        const item = { ...data, calendar: _calName(data.calendar) };
        status.textContent = [takeoverSummary([item]), ...takeoverNotes(item)].join(' ');
        _allEvents = {}; _fetched.discard();
        await _fetchCalendars();
        _render();
      } else {
        // FastAPI HTTPException → {detail}; some routes use {error}.
        const reason = (data && (data.detail || data.error)) || raw.slice(0, 200) || `HTTP ${res.status}`;
        status.textContent = `Import hat nicht geklappt: ${reason}`;
        console.error('Calendar import failed', res.status, data || raw);
      }
    } catch (err) {
      status.textContent = `Import hat nicht geklappt: ${err.message || err}`;
      console.error('Calendar import threw', err);
    }
    e.target.value = '';
  });

  // Export chips — one per calendar; downloads that calendar's .ics.
  overlay.querySelectorAll('.cal-s-export-chip').forEach(chip => {
    chip.addEventListener('click', () => {
      window.open(`${API_BASE}/api/calendar/export/${chip.dataset.id}`, '_blank');
    });
  });

  // Sync now — pulls every connected provider, then refreshes the panel and
  // calendar grid from the shared local representation.
  overlay.querySelector('#cal-settings-sync-now')?.addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    const status = overlay.querySelector('#cal-settings-sync-status');
    btn.disabled = true;
    status.textContent = 'Wird abgeglichen …';
    const data = await _syncExternalCalendars() || {};
    if (data.errors && data.errors.length) {
      status.textContent = `Abgleich hat nicht geklappt: ${data.errors[0]}`;
    } else {
      const parts = [];
      if (data.events) parts.push(`${data.events} ${data.events === 1 ? 'Termin' : 'Termine'}`);
      if (data.deleted) parts.push(`${data.deleted} entfernt`);
      status.textContent = parts.length ? `Abgeglichen – ${parts.join(', ')}` : 'Abgeglichen – nichts Neues';
      _allEvents = {}; _fetched.discard();
      await _fetchCalendars();
      _render();
      // Reopen the panel so the calendars list reflects any new ones.
      const reopenWith = !!document.getElementById('cal-settings-panel');
      cleanup();
      if (reopenWith) _showCalSettings();
    }
    btn.disabled = false;
  });

  // Integrations link — close this overlay and open Settings → Integrations.
}

// ── Event Form ──

// Pull an explicit clock time out of a free-text title so it can overrule the
// time pickers on save (e.g. title "Standup 10am" wins over a 9pm picker).
// Returns {h, m} in 24h, or null when the title has no unambiguous time.
function _parseTitleTime(text) {
  if (!text) return null;
  // 12-hour with am/pm — "10am", "10:30 pm", "at 7 p.m."
  let m = text.match(/\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m\.?\b/i);
  if (m) {
    let h = parseInt(m[1], 10);
    const mm = m[2] ? parseInt(m[2], 10) : 0;
    if (h < 1 || h > 12 || mm > 59) return null;
    const pm = m[3].toLowerCase() === 'p';
    if (pm && h !== 12) h += 12;
    if (!pm && h === 12) h = 0;
    return { h, m: mm };
  }
  // 24-hour HH:MM — "15:00", "at 9:30" (needs the colon to avoid matching
  // bare numbers like "room 5" or years).
  m = text.match(/\b([01]?\d|2[0-3]):([0-5]\d)\b/);
  if (m) return { h: parseInt(m[1], 10), m: parseInt(m[2], 10) };
  return null;
}

// ── Familiar flows („angelehnt an Google Calendar“) ──
// Click into free time: a small window with title, time, „Weitere Optionen“.
// Click an appointment: a small window with what it is, „Bearbeiten“ and „Löschen“.
// „Neuer Termin“ and „Weitere Optionen“: the full editor. On a phone both windows
// open as a sheet from the bottom and creating opens the full editor directly.

const _pad2 = n => String(n).padStart(2, '0');
const _ICONS = {
  close: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  edit: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z"/></svg>',
  trash: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>',
  clock: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>',
  repeat: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>',
  pin: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 1 1 18 0z"/><circle cx="12" cy="10" r="3"/></svg>',
  bell: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>',
  calendar: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
  text: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="4" y1="6" x2="20" y2="6"/><line x1="4" y1="12" x2="20" y2="12"/><line x1="4" y1="18" x2="14" y2="18"/></svg>',
  video: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/></svg>',
  lock: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>',
  more: '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/></svg>',
  folder: '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>',
};

const _REMINDERS = [[0, 'Bei Beginn'], [5, '5 Minuten vorher'], [10, '10 Minuten vorher'], [15, '15 Minuten vorher'],
  [30, '30 Minuten vorher'], [60, '1 Stunde vorher'], [120, '2 Stunden vorher'], [1440, '1 Tag vorher']];
function _reminderLabel(minutes) {
  if (minutes == null) return '';
  const known = _REMINDERS.find(([value]) => value === minutes);
  return known ? known[1] : `${minutes} Minuten vorher`;
}

// The start of a new appointment: the next full hour, as common calendars suggest.
function _nextHourRange() {
  const hour = Math.min(22, new Date().getHours() + 1);
  return { start: `${_pad2(hour)}:00`, end: `${_pad2(hour + 1)}:00` };
}

// Where new appointments go first: the first own calendar the person can write to.
function _defaultCalendarHref() {
  const visible = _calendars.filter(c => !_hiddenCals.has(c.href));
  const own = visible.find(c => !isConnectedExternalCalendar(c) && !c.read_only);
  return (own || visible[0] || _calendars[0])?.href || '';
}

function _calendarOptionsHTML(selected) {
  return _calendars.filter(c => !_hiddenCals.has(c.href) || c.href === selected).map(c =>
    `<option value="${_e(c.href)}"${c.href === selected ? ' selected' : ''}>${_e(_calendarLabel(c))}</option>`).join('');
}

function _eventDates(ev) {
  const parse = (value) => {
    if (!value) return null;
    if (value.length === 10) { const [y, m, d] = value.split('-').map(Number); return new Date(y, m - 1, d); }
    const date = new Date(value);
    return isNaN(date) ? null : date;
  };
  return { start: parse(ev.dtstart), end: parse(ev.dtend) };
}

// "Freitag, 4. Dezember, 10:00–11:00" for an appointment, the all-day end being exclusive.
function _eventWhen(ev) {
  const { start, end } = _eventDates(ev);
  if (!start) return '';
  return formatWhen(start, end, { allDay: !!ev.all_day, long: true });
}

function _isReadOnlyCalendar(ev) {
  const calendar = _calendars.find(c => c.href === ev.calendar_href) || { source: ev.source };
  return !!calendar.read_only || (isConnectedExternalCalendar(calendar) && !isManagedExternalCalendar(calendar));
}

// ── Small windows ──

let _popover = null;
function _closePopovers() {
  if (!_popover) return;
  const pop = _popover;
  _popover = null;
  _closePicker();
  pop._cleanup?.();
  pop.remove();
  document.querySelectorAll('.cal-pop-backdrop').forEach(node => node.remove());
  const body = document.getElementById('cal-body');
  if (body && !document.querySelector('.cal-form')) delete body.dataset.myaiEventUid;
}

function _openPopover(html, anchorRect, { className = '', label = '' } = {}) {
  _closePopovers();
  const sheet = _isPhone();
  const pop = document.createElement('div');
  pop.className = `cal-pop ${className}${sheet ? ' cal-pop-sheet' : ''}`;
  pop.setAttribute('role', 'dialog');
  if (label) pop.setAttribute('aria-label', label);
  pop.style.zIndex = String(topPortalZ());
  pop.innerHTML = html;
  if (sheet) {
    const backdrop = document.createElement('div');
    backdrop.className = 'cal-pop-backdrop';
    backdrop.style.zIndex = String(topPortalZ() - 1);
    backdrop.addEventListener('click', _closePopovers);
    document.body.appendChild(backdrop);
  }
  document.body.appendChild(pop);
  if (!sheet) _placePopover(pop, anchorRect);
  pop.querySelectorAll('[data-pop-close]').forEach(btn => btn.addEventListener('click', _closePopovers));
  // A press outside closes the window; a press on the free calendar may open the next one.
  const onDown = (e) => { if (!pop.contains(e.target) && !e.target.closest?.('.cal-picker')) _closePopovers(); };
  const armed = setTimeout(() => document.addEventListener('pointerdown', onDown, true), 0);
  // Escape closes this small window first, before MyAI's page-wide Escape closes the hovered calendar.
  const onKey = _escapeFirst(_closePopovers);
  pop._cleanup = () => {
    clearTimeout(armed);
    document.removeEventListener('pointerdown', onDown, true);
    _escapeDone(onKey);
  };
  _popover = pop;
  return pop;
}

// Beside the clicked place if there is room (right first), otherwise below or above.
function _placePopover(pop, rect) {
  const margin = 8, gap = 10;
  const w = pop.offsetWidth, h = pop.offsetHeight;
  const vw = window.innerWidth, vh = window.innerHeight;
  if (!rect) { pop.style.left = `${(vw - w) / 2}px`; pop.style.top = `${Math.max(margin, (vh - h) / 3)}px`; return; }
  let left = rect.right + gap;
  if (left + w > vw - margin) left = rect.left - gap - w;
  let top = rect.top;
  if (left < margin) {
    left = Math.min(Math.max(margin, rect.left), vw - margin - w);
    top = rect.bottom + gap;
    if (top + h > vh - margin) top = rect.top - gap - h;
  }
  top = Math.min(Math.max(margin, top), vh - margin - h);
  pop.style.left = `${Math.max(margin, left)}px`;
  pop.style.top = `${top}px`;
}

function _showEventInfo(ev, anchor) {
  if (!ev) return;
  const readOnly = _isReadOnlyCalendar(ev);
  const calendar = _calendars.find(c => c.href === ev.calendar_href);
  const { start } = _eventDates(ev);
  const day = start ? _ds(start) : _localDateOf(ev.dtstart);
  const invitation = Boolean(ev.is_invitation && ['google', 'microsoft'].includes(ev.source));
  let meetingUrl = '';
  try {
    const parsed = new URL(ev.online_meeting_url || '');
    if (['http:', 'https:'].includes(parsed.protocol)) meetingUrl = parsed.href;
  } catch (_) {}
  const row = (icon, content, extra = '') => `<div class="cal-pop-row${extra}"><span class="cal-pop-row-icon">${icon}</span><div>${content}</div></div>`;
  const html = `
    <div class="cal-pop-bar">
      ${readOnly ? '' : `<button type="button" class="cal-pop-icon" id="cal-i-edit" title="Bearbeiten" aria-label="Bearbeiten">${_ICONS.edit}</button>
      <button type="button" class="cal-pop-icon" id="cal-i-del" title="Löschen" aria-label="Löschen">${_ICONS.trash}</button>`}
      <button type="button" class="cal-pop-icon" data-cal-more title="Mehr" aria-label="Mehr" aria-haspopup="menu">${_ICONS.more}</button>
      <button type="button" class="cal-pop-icon" data-pop-close title="Schließen" aria-label="Schließen">${_ICONS.close}</button>
    </div>
    <div class="cal-pop-head">
      <span class="cal-pop-swatch" style="background:${_calColor(ev)}"></span>
      <div>
        <h3 class="cal-pop-heading">${_e(ev.summary || '(Ohne Titel)')}</h3>
        <p class="cal-pop-when">${_e(_eventWhen(ev))}</p>
        ${ev.rrule ? `<p class="cal-pop-sub">${_e(describeRrule(ev.rrule, day))}</p>` : ''}
      </div>
    </div>
    ${ev.location ? row(_ICONS.pin, _locHTML(ev.location)) : ''}
    ${meetingUrl ? row(_ICONS.video, `<a href="${_e(meetingUrl)}" target="_blank" rel="noopener noreferrer">Besprechung beitreten</a>`) : ''}
    ${ev.description ? row(_ICONS.text, `<div class="cal-pop-text">${_e(ev.description)}</div>`) : ''}
    ${ev.reminder_minutes != null ? row(_ICONS.bell, _e(_reminderLabel(ev.reminder_minutes))) : ''}
    ${row(_ICONS.calendar, _e(calendar ? _calendarLabel(calendar) : _calName(ev.calendar || 'Kalender')))}
    <div class="cal-pop-row cal-pop-project" hidden><span class="cal-pop-row-icon">${_ICONS.folder}</span><div></div></div>
    ${readOnly ? row(_ICONS.lock, 'Nur lesen: dieser Kalender lässt sich in MyAI nicht ändern.', ' cal-pop-note') : ''}
    ${invitation ? `<div class="cal-pop-rsvp"><span>Teilnehmen?${ev.response_status ? ` <em>${_e(_RSVP_LABELS[ev.response_status] || ev.response_status)}</em>` : ''}</span>
      <div class="cal-invitation-actions"><button type="button" data-cal-rsvp="accepted">Ja</button><button type="button" data-cal-rsvp="tentative">Vielleicht</button><button type="button" data-cal-rsvp="declined">Nein</button></div></div>` : ''}`;
  const rect = anchor?.getBoundingClientRect ? anchor.getBoundingClientRect() : null;
  const pop = _openPopover(html, rect, { className: 'cal-pop-info', label: ev.summary || 'Termin' });
  const body = document.getElementById('cal-body');
  if (body) body.dataset.myaiEventUid = ev.uid;
  pop.querySelector('#cal-i-edit')?.addEventListener('click', () => { _closePopovers(); _showEventForm(ev); });
  pop.querySelector('#cal-i-del')?.addEventListener('click', () => _confirmAndDeleteEvent(ev));
  // ⋯: das Projekt des Termins (auch bei Kalendern, die nur gelesen werden: der Termin selbst ändert sich nicht).
  const more = pop.querySelector('[data-cal-more]');
  more?.addEventListener('click', async (event) => {
    event.stopPropagation();
    const items = await _projectItems(ev, more);
    if (_popover === pop && items.length) _showCalDropdown(more, items);
  });
  _showEventProject(ev, pop);
  pop.querySelectorAll('[data-cal-rsvp]').forEach(button => button.addEventListener('click',
    () => _respondInvitation(ev, button.dataset.calRsvp, [...pop.querySelectorAll('[data-cal-rsvp]')])));
  (pop.querySelector('#cal-i-edit') || pop.querySelector('[data-pop-close]'))?.focus();
}

// Im kleinen Fenster eines Termins: zu welchem Projekt er gehört (nur wenn er zu einem gehört).
async function _showEventProject(ev, pop) {
  const line = pop.querySelector('.cal-pop-project');
  if (!line) return;
  let project = null;
  try { project = await projectOf(ev.uid); } catch (_) { project = null; }
  if (_popover !== pop) return;
  line.hidden = !project;
  // An appointment of a Vorhaben carries the sign and name of its package's area instead of „Projekt“.
  const area = areaOf(project);
  const sign = line.querySelector('.cal-pop-row-icon');
  if (area) sign.replaceChildren(packageIcon(area)); else sign.innerHTML = _ICONS.folder;
  line.querySelector('div').textContent = !project ? '' : area ? `In „${project.name}“ (${area.area.name})` : `Im Projekt „${project.name}“`;
}

window.addEventListener(EVENT_PROJECT_CHANGED, (event) => {
  const pop = _popover;
  const uid = document.getElementById('cal-body')?.dataset.myaiEventUid;
  if (pop && uid && seriesUid(uid) === event.detail?.uid) void _showEventProject({ uid }, pop);
});

async function _respondInvitation(ev, responseStatus, buttons) {
  if (!ev?.uid) return;
  buttons.forEach(item => { item.disabled = true; });
  try {
    const response = await fetch(`${API_BASE}/api/calendar/events/${encodeURIComponent(ev.uid)}/respond?response=${encodeURIComponent(responseStatus)}`, {
      method: 'POST',
      credentials: 'same-origin',
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok || !data.ok) throw new Error(data.detail || data.error || 'Antwort konnte nicht gesendet werden');
    ev.response_status = data.response_status || responseStatus;
    uiModule.showToast(`Einladung: ${_RSVP_LABELS[responseStatus] || responseStatus}`);
    _closePopovers();
    _render();
  } catch (error) {
    uiModule.showToast(error.message || 'Antwort konnte nicht gesendet werden');
    buttons.forEach(item => { item.disabled = false; });
  }
}

// Free time clicked or dragged: title, time, „Weitere Optionen“, „Speichern“.
function _showQuickCreate({ ds, start, end, allDay = false, anchorRect = null, ghost = null }) {
  if (_isPhone()) {
    ghost?.remove();
    _showEventForm(null, ds, ds, { start, end, allDay });
    return;
  }
  const calendarHref = _defaultCalendarHref();
  const several = _calendars.filter(c => !_hiddenCals.has(c.href)).length > 1;
  // Date and time can be changed right here, like in common calendars.
  const pop = _openPopover(`
    <div class="cal-pop-bar"><button type="button" class="cal-pop-icon" data-pop-close title="Schließen" aria-label="Schließen">${_ICONS.close}</button></div>
    <input type="text" id="cal-q-title" class="cal-pop-title" placeholder="Titel hinzufügen" aria-label="Titel" autocomplete="off" />
    <div class="cal-pop-row"><span class="cal-pop-row-icon">${_ICONS.clock}</span><div id="cal-q-when" class="cal-pop-when-fields">
      ${_dateFieldHTML('cal-q-date', ds, 'Datum')}
      ${allDay ? '<span class="cal-pop-allday">Ganztägig</span>' : `${_timeFieldHTML('cal-q-start', start, 'Beginn')}<span class="cal-editor-to">–</span>${_timeFieldHTML('cal-q-end', end, 'Ende', 'cal-q-start')}`}
    </div></div>
    ${several ? `<div class="cal-pop-row"><span class="cal-pop-row-icon">${_ICONS.calendar}</span><select id="cal-q-cal" class="cal-input" aria-label="Kalender">${_calendarOptionsHTML(calendarHref)}</select></div>` : ''}
    <div class="cal-pop-actions">
      <button type="button" class="cal-btn" id="cal-q-more">Weitere Optionen</button>
      <button type="button" class="cal-btn cal-btn-primary" id="cal-q-save">Speichern</button>
    </div>`, anchorRect, { className: 'cal-pop-create', label: 'Neuer Termin' });
  _wirePickers(pop);
  const cleanup = pop._cleanup;
  pop._cleanup = () => { cleanup?.(); ghost?.remove(); };
  const title = pop.querySelector('#cal-q-title');
  const startField = pop.querySelector('#cal-q-start');
  const endField = pop.querySelector('#cal-q-end');
  // A later start keeps the length, as in the editor.
  let lastStart = start;
  startField?.addEventListener('change', () => {
    const from = _clockMinutes(lastStart), to = _clockMinutes(endField.value), now = _clockMinutes(startField.value);
    if (from != null && to != null && now != null) {
      const length = (to - from + 1440) % 1440 || 60;
      const next = (now + length) % 1440;
      endField.value = endField.dataset.good = `${_pad2(Math.floor(next / 60))}:${_pad2(next % 60)}`;
    }
    lastStart = startField.value;
  });
  const values = () => ({
    title: title.value.trim(), calendarHref: pop.querySelector('#cal-q-cal')?.value || calendarHref,
    day: pop.querySelector('#cal-q-date').value, from: startField?.value || start, to: endField?.value || end,
  });
  const save = async () => {
    const { title: summary, calendarHref: href, day, from, to } = values();
    if (!summary) { title.focus(); title.classList.add('is-missing'); uiModule.showToast('Bitte gib einen Titel ein'); return; }
    const payload = {
      summary, all_day: allDay, description: '', location: '', rrule: '', calendar_href: href, reminder_minutes: null,
      dtstart: allDay ? day : `${day}T${from}:00${_tzOffsetForDate(new Date(`${day}T${from}:00`))}`,
      dtend: allDay ? _addDays(day, 1) : _endIso(day, from, to),
    };
    pop.querySelector('#cal-q-save').disabled = true;
    const done = await _saveEvent({ payload });
    if (done) _closePopovers();
    else if (pop.isConnected) pop.querySelector('#cal-q-save').disabled = false;
  };
  pop.querySelector('#cal-q-save').addEventListener('click', save);
  title.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); save(); } });
  pop.querySelector('#cal-q-more').addEventListener('click', () => {
    const { title: summary, calendarHref: href, day, from, to } = values();
    _closePopovers();
    const endDay = !allDay && to <= from ? _addDays(day, 1) : day;
    _showEventForm(null, day, endDay, { start: from, end: to, allDay, title: summary, calendarHref: href });
  });
  title.focus();
}

// An end time on the start day, or on the next day when it is not after the start (e.g. 23:00–00:00).
function _endIso(ds, start, end) {
  const endDay = end <= start ? _addDays(ds, 1) : ds;
  return `${endDay}T${end}:00${_tzOffsetForDate(new Date(`${endDay}T${end}:00`))}`;
}

// ── Own date and time fields: „Fr., 4. Dez. 2026“ with a small month, times as a
// 24-hour list in 15-minute steps, typing allowed. Never the browser's own fields, so never AM/PM.

// The small month (sidebar and date field): a grid of six weeks under the weekday initials.
// `focus` gives that day the one tab stop (the date field moves it with the arrow keys).
function _miniMonthGridHTML(first, { attr, selected = '', inView = () => false, focus = '' }) {
  const y = first.getFullYear(), m = first.getMonth();
  const dow = _weekStartSun ? first.getDay() : (first.getDay() + 6) % 7;
  const start = new Date(y, m, 1 - dow);
  const today = _today();
  const names = _weekStartSun ? ['Sonntag', ...WEEKDAY_NAMES.slice(1)] : [...WEEKDAY_NAMES.slice(1), 'Sonntag'];
  let rows = '';
  for (let week = 0; week < 6; week++) {
    let cells = '';
    for (let i = 0; i < 7; i++) {
      const d = new Date(start); d.setDate(start.getDate() + week * 7 + i);
      const ds = _ds(d);
      const cls = ['cal-mini-day', d.getMonth() !== m ? 'is-other' : '', ds === today ? 'is-today' : '', inView(ds) ? 'is-in-view' : '',
        ds === selected ? 'is-selected' : ''].filter(Boolean).join(' ');
      cells += `<button type="button" role="gridcell" class="${cls}" ${attr}="${ds}" aria-label="${_e(formatDayLong(d))}${ds === today ? ', heute' : ''}"`
        + ` aria-selected="${ds === selected}"${focus ? ` tabindex="${ds === focus ? 0 : -1}"` : ''}>${d.getDate()}</button>`;
    }
    rows += `<div role="row" class="cal-mini-row">${cells}</div>`;
  }
  const initials = (_weekStartSun ? WEEKDAYS_SUN : WEEKDAYS).map((day, i) => `<span role="columnheader" aria-label="${names[i]}">${day[0]}</span>`).join('');
  return `<div class="cal-mini-grid" role="grid" aria-label="${MONTHS[m]} ${y}"><div role="row" class="cal-mini-week">${initials}</div>${rows}</div>`;
}

function _dateFieldHTML(id, value, label) {
  return `<span class="cal-datefield"><input type="hidden" id="${id}" value="${_e(value)}" />`
    + `<button type="button" class="cal-input cal-date-btn" data-date-for="${id}" aria-haspopup="dialog" aria-label="${_e(label)}: ${_e(formatDateField(value))}">${_e(formatDateField(value))}</button></span>`;
}

function _timeFieldHTML(id, value, label, endOf = '') {
  return `<input type="text" id="${id}" class="cal-input cal-input-time cal-time" value="${_e(value)}" inputmode="numeric" autocomplete="off" maxlength="9"`
    + ` role="combobox" aria-autocomplete="list" aria-controls="cal-time-list" aria-label="${_e(label)}" aria-haspopup="listbox" aria-expanded="false"`
    + ` data-good="${_e(value)}"${endOf ? ` data-end-of="${endOf}"` : ''} />`;
}

let _picker = null;
function _closePicker() {
  if (!_picker) return;
  const picker = _picker;
  _picker = null;
  picker._cleanup?.();
  picker.remove();
}

// A list or month hangs under its field; it stays inside the screen.
function _placeUnder(node, field) {
  const r = field.getBoundingClientRect();
  const w = node.offsetWidth, h = node.offsetHeight, margin = 8;
  let top = r.bottom + 4;
  if (top + h > window.innerHeight - margin) top = Math.max(margin, r.top - 4 - h);
  node.style.left = `${Math.max(margin, Math.min(r.left, window.innerWidth - margin - w))}px`;
  node.style.top = `${top}px`;
}

function _openPickerNode(className, field, label, afterEscape = null) {
  _closePicker();
  const node = document.createElement('div');
  node.className = `cal-picker ${className}`;
  node.setAttribute('role', className === 'cal-time-list' ? 'listbox' : 'dialog');
  node.setAttribute('aria-label', label);
  node.style.zIndex = String(topPortalZ() + 2);
  // Presses inside keep the field's focus; outside they close the picker.
  node.addEventListener('pointerdown', (e) => e.preventDefault());
  document.body.appendChild(node);
  const onDown = (e) => { if (!node.contains(e.target) && e.target !== field) _closePicker(); };
  // Closed before this timer ran (a slow phone), it must not add its listener afterwards.
  const armed = setTimeout(() => document.addEventListener('pointerdown', onDown, true), 0);
  const onEscape = _escapeFirst(() => { _closePicker(); afterEscape?.(); });
  node._cleanup = () => {
    clearTimeout(armed);
    document.removeEventListener('pointerdown', onDown, true);
    _escapeDone(onEscape);
    field.setAttribute('aria-expanded', 'false');
    field.removeAttribute('aria-activedescendant');
  };
  field.setAttribute('aria-expanded', 'true');
  _picker = node;
  return node;
}

function _setDateField(input, ds) {
  input.value = ds;
  input.dispatchEvent(new Event('change', { bubbles: true }));
}

// The date field's small month: the chosen day has the focus; arrows move a day or a week,
// Bild↑/Bild↓ a month, Enter takes the day, Escape closes and returns to the button.
function _openDatePicker(input, button) {
  let focusDs = input.value || _today();
  const node = _openPickerNode('cal-date-picker', button, 'Datum wählen', () => button.focus());
  node._button = button;
  node.setAttribute('aria-modal', 'false');
  const paint = (moveFocus) => {
    const first = new Date(Number(focusDs.slice(0, 4)), Number(focusDs.slice(5, 7)) - 1, 1);
    node.innerHTML = `<div class="cal-mini-head"><span aria-live="polite">${MONTHS[first.getMonth()]} ${first.getFullYear()}</span>
      <button type="button" class="cal-mini-nav" data-pick-step="-1" aria-label="Vorheriger Monat">&lsaquo;</button>
      <button type="button" class="cal-mini-nav" data-pick-step="1" aria-label="Nächster Monat">&rsaquo;</button></div>
      ${_miniMonthGridHTML(first, { attr: 'data-pick-date', selected: input.value, focus: focusDs })}`;
    node.querySelectorAll('[data-pick-step]').forEach(step => step.addEventListener('click', () => {
      focusDs = _addMonths(focusDs, Number(step.dataset.pickStep));
      paint(false);
    }));
    node.querySelectorAll('[data-pick-date]').forEach(day => day.addEventListener('click', () => {
      _setDateField(input, day.dataset.pickDate);
      _closePicker();
      button.focus();
    }));
    if (moveFocus) node.querySelector(`[data-pick-date="${focusDs}"]`)?.focus();
  };
  node.addEventListener('keydown', (e) => {
    const steps = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 };
    if (e.key in steps) focusDs = _addDays(focusDs, steps[e.key]);
    else if (e.key === 'PageUp' || e.key === 'PageDown') focusDs = _addMonths(focusDs, e.key === 'PageUp' ? -1 : 1);
    else if (e.key === 'Tab') { e.preventDefault(); return; }
    else return;
    e.preventDefault();
    paint(true);
  });
  paint(false);
  _placeUnder(node, button);
  node.querySelector(`[data-pick-date="${focusDs}"]`)?.focus();
}

// The same day in another month, or that month's last day ("31. Jan." + 1 month = "28. Feb.").
function _addMonths(ds, months) {
  const y = Number(ds.slice(0, 4)), m = Number(ds.slice(5, 7)) - 1 + months, d = Number(ds.slice(8, 10));
  const last = new Date(y, m + 1, 0).getDate();
  return _ds(new Date(y, m, Math.min(d, last)));
}

function _timeOptions(input) {
  // An end list starts after the start and names the length, as long as both are on one day.
  const endOf = input.dataset.endOf ? document.getElementById(input.dataset.endOf) : null;
  const sameDay = input.dataset.endOf !== 'cal-f-start'
    || document.getElementById('cal-f-date')?.value === document.getElementById('cal-f-date-end')?.value;
  const startMin = endOf ? _clockMinutes(endOf.value) : null;
  const options = [];
  for (let minute = 0; minute < 24 * 60; minute += 15) {
    if (startMin != null && sameDay && minute <= startMin) continue;
    const clock = `${_pad2(Math.floor(minute / 60))}:${_pad2(minute % 60)}`;
    options.push({ clock, note: startMin != null && sameDay ? durationLabel(minute - startMin) : '' });
  }
  return options;
}

function _clockMinutes(clock) {
  const m = /^(\d{2}):(\d{2})$/.exec(clock || '');
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
}

function _openTimeList(input) {
  if (_picker?._field === input) return;
  const node = _openPickerNode('cal-time-list', input, 'Uhrzeit wählen');
  node._field = input;
  node.id = 'cal-time-list';
  const current = parseClock(input.value) || input.dataset.good;
  node.innerHTML = _timeOptions(input).map(({ clock, note }) =>
    `<div role="option" id="cal-time-${clock.replace(':', '')}" class="cal-time-option${clock === current ? ' is-active' : ''}" data-time="${clock}"`
    + ` aria-selected="${clock === current}">${clock}${note ? `<span>${note}</span>` : ''}</div>`).join('');
  if (node.querySelector('.is-active')) input.setAttribute('aria-activedescendant', node.querySelector('.is-active').id);
  node.style.minWidth = `${Math.max(input.offsetWidth, 150)}px`;
  node.querySelectorAll('[data-time]').forEach(option => option.addEventListener('click', () => {
    _setTimeField(input, option.dataset.time);
    _closePicker();
  }));
  _placeUnder(node, input);
  // Show the chosen time, or the next one after it, near the top.
  const currentMin = _clockMinutes(current);
  const target = node.querySelector('.is-active') || [...node.querySelectorAll('[data-time]')].find(o => _clockMinutes(o.dataset.time) >= (currentMin ?? 0));
  if (target) node.scrollTop = Math.max(0, target.offsetTop - node.clientHeight / 3);
}

function _setTimeField(input, clock) {
  input.value = clock;
  input.dataset.good = clock;
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
}

// Typed text becomes "HH:MM"; something unreadable goes back to the last good time.
function _normalizeTimeField(input) {
  const clock = parseClock(input.value);
  if (clock) { input.value = clock; input.dataset.good = clock; return true; }
  input.value = input.dataset.good || '';
  uiModule.showToast('Bitte eine Uhrzeit wie 14:30 eingeben');
  return false;
}

function _wirePickers(root) {
  root.querySelectorAll('[data-date-for]').forEach(button => {
    const input = document.getElementById(button.dataset.dateFor);
    if (!input) return;
    const label = (button.getAttribute('aria-label') || '').split(':')[0];
    input.addEventListener('change', () => {
      button.textContent = formatDateField(input.value);
      button.setAttribute('aria-label', `${label}: ${formatDateField(input.value)}`);
    });
    button.addEventListener('click', () => (_picker?._button === button ? _closePicker() : _openDatePicker(input, button)));
  });
  root.querySelectorAll('input.cal-time').forEach(input => {
    // Registered first, so every other listener sees a clean "HH:MM".
    input.addEventListener('change', () => _normalizeTimeField(input));
    input.addEventListener('focus', () => _openTimeList(input));
    input.addEventListener('click', () => _openTimeList(input));
    input.addEventListener('blur', () => { if (_picker?._field === input) _closePicker(); });
    input.addEventListener('keydown', (e) => {
      const list = _picker?._field === input ? _picker : null;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (!list) { _openTimeList(input); return; }
        const options = [...list.querySelectorAll('[data-time]')];
        const index = options.findIndex(option => option.classList.contains('is-active'));
        const next = options[Math.max(0, Math.min(options.length - 1, index + (e.key === 'ArrowDown' ? 1 : -1)))];
        options.forEach(option => { option.classList.toggle('is-active', option === next); option.setAttribute('aria-selected', String(option === next)); });
        if (next) {
          // The screen reader reads the time the arrow moved to; the focus stays in the field.
          input.setAttribute('aria-activedescendant', next.id);
          next.scrollIntoView({ block: 'nearest' });
        }
      } else if (e.key === 'Enter') {
        e.preventDefault();
        e.stopImmediatePropagation();
        const active = list?.querySelector('.is-active');
        const typed = parseClock(input.value);
        _closePicker();
        if (typed && typed !== input.dataset.good) _setTimeField(input, typed);
        else if (!typed && active) _setTimeField(input, active.dataset.time);
        else if (!typed) _normalizeTimeField(input);
      } else if (e.key === 'Tab') {
        _closePicker();
      }
    });
  });
}

// „Neuer Termin“, the phone's plus and the day's „Neu“: the full editor at the next full hour.
function _createNew(ds) {
  _closePopovers();
  const day = ds || _selectedDay || (_view === 'agenda' ? _today() : _ds(_currentDate));
  _showEventForm(null, day, day, _nextHourRange());
}

// Save a new or changed appointment the same way from the small window and the editor:
// connected calendars go through their own preview, local ones directly.
function _savedWhen({ dtstart, dtend, all_day }) {
  const date = value => new Date(all_day ? `${value}T00:00:00` : value);
  return formatWhen(date(dtstart), dtend ? date(dtend) : null, { allDay: !!all_day });
}

// Nach dem Speichern steht die Ansicht auf dem Tag des Termins. Zeigt die Terminübersicht ihn schon,
// bleibt sie stehen, sonst wären die Termine davor weg.
function _showDay(day) {
  _selectedDay = day;
  const [from, until] = _viewRange();
  if (_view === 'agenda' && from <= day && day < until) return;
  _currentDate = new Date(day + 'T00:00:00');
}

async function _saveEvent({ existing = null, payload, colorVal = '', scope = 'series', onCreated = null }) {
  const isEdit = !!existing;
  const targetCalendar = _calendars.find(calendar => calendar.href === payload.calendar_href);
  const originalCalendar = isEdit
    ? (_calendars.find(calendar => calendar.href === existing.calendar_href) || { source: existing.source })
    : null;
  if (isEdit && isConnectedExternalCalendar(originalCalendar) && payload.calendar_href !== existing.calendar_href) {
    uiModule.showToast('Der Kalender eines bestehenden Anbietertermins kann hier nicht geändert werden.');
    return false;
  }
  const writeCalendar = isEdit && isConnectedExternalCalendar(originalCalendar) ? originalCalendar : targetCalendar;
  const day = _localDateOf(payload.dtstart);
  if (isConnectedExternalCalendar(writeCalendar)) {
    if (!isManagedExternalCalendar(writeCalendar)) {
      uiModule.showToast('CalDAV-Termine bleiben in MyAI schreibgeschützt.');
      return false;
    }
    if (isEdit && writeCalendar.source === 'microsoft') {
      uiModule.showToast('Microsoft-Termine können hier noch nicht geändert werden.');
      return false;
    }
    const unsupportedChanged = [];
    if (payload.rrule && (!isEdit || payload.rrule !== (existing.rrule || ''))) unsupportedChanged.push('Wiederholung');
    if (isEdit
      ? payload.reminder_minutes !== (existing.reminder_minutes ?? null)
      : payload.reminder_minutes != null) unsupportedChanged.push('Benachrichtigung');
    if (isEdit
      ? colorVal !== (existing.color || '')
      : !!colorVal) unsupportedChanged.push('Farbe');
    if (unsupportedChanged.length) {
      uiModule.showToast(`${unsupportedChanged.join(', ')} wird bei verbundenen Kalendern nicht unterstützt.`);
      return false;
    }
    try {
      await prepareCalendarWrite({
        action: isEdit ? 'update' : 'create',
        calendarId: writeCalendar.href,
        uid: isEdit ? existing.uid : undefined,
        event: {
          summary: payload.summary,
          dtstart: payload.dtstart,
          dtend: payload.dtend,
          all_day: payload.all_day,
          description: payload.description,
          location: payload.location,
        },
        onAccepted: () => _showDay(day),
      });
      return true;
    } catch (e) {
      uiModule.showToast(e.message || 'Änderung konnte nicht vorbereitet werden');
      return false;
    }
  }
  try {
    let changedSeries = null;
    if (isEdit) {
      const result = await _updateEvent(existing.uid, payload, { scope });
      if (!result?.ok) return false;
      if (_isSeriesDate(existing)) changedSeries = result;
    } else {
      await _createEvent(payload, onCreated);
    }
    _showDay(day);
    if (!payload.all_day) _focusWeekHour(_hourOf(payload.dtstart));
    _render();
    if (changedSeries) _offerSeriesUndo(changedSeries, 'Termin gespeichert');
    else uiModule.showToast(`Termin gespeichert: ${_savedWhen(payload)}`, 4000);
    return true;
  } catch (e) {
    uiModule.showToast('Speichern hat nicht geklappt');
    return false;
  }
}

// The repeat list for the start date; an own rule that fits no choice stays as its own line.
function _repeatOptionsHTML(ds, rule) {
  const match = matchRepeatChoice(rule, ds);
  let html = repeatChoices(ds).map(choice =>
    `<option value="${_e(choice.value)}"${choice.value === match ? ' selected' : ''}>${_e(choice.label)}</option>`).join('');
  if (rule && match === null) html += `<option value="${_e(rule)}" data-own="1" selected>${_e(describeRrule(rule, ds))}</option>`;
  return html + '<option value="__custom">Benutzerdefiniert …</option>';
}

function _ruleChanged(before, after, ds) {
  if ((before || '') === (after || '')) return false;
  return !(before && matchRepeatChoice(before, ds) === after);
}

function _showEventForm(existing, defaultDate, defaultEndDate, preset = {}) {
  const body = document.getElementById('cal-body');
  if (!body) return;
  _renderToken++;  // eine Ansicht, die noch lädt, überzeichnet den Dialog nicht mehr
  _closePopovers();
  document.querySelector('#calendar-modal .cal-layout')?.classList.add('is-editing');
  if (existing?.uid) body.dataset.myaiEventUid = existing.uid;
  else delete body.dataset.myaiEventUid;
  const isEdit = !!existing;
  const ds = existing ? _localDateOf(existing.dtstart) : (defaultDate || _today());
  // All-day ends are stored exclusive (as in iCalendar); the editor shows the last day.
  const storedEnd = existing?.dtend ? _localDateOf(existing.dtend) : '';
  const de = existing
    ? (existing.all_day ? (storedEnd > ds ? _addDays(storedEnd, -1) : ds) : (storedEnd || ds))
    : (defaultEndDate || ds);
  const fallback = _nextHourRange();
  const st = existing && !existing.all_day ? _fmtTime(existing.dtstart) : (preset.start || fallback.start);
  const et = existing && !existing.all_day && existing.dtend ? _fmtTime(existing.dtend) : (preset.end || fallback.end);
  const ad = existing ? !!existing.all_day : !!(preset.allDay ?? (defaultEndDate && defaultEndDate !== defaultDate));
  const invitation = Boolean(existing?.is_invitation && ['google', 'microsoft'].includes(existing?.source));
  const attendees = Array.isArray(existing?.attendees) ? existing.attendees : [];
  const organizer = existing?.organizer && typeof existing.organizer === 'object' ? existing.organizer : {};
  let meetingUrl = '';
  try {
    const parsedMeeting = new URL(existing?.online_meeting_url || '');
    if (['http:', 'https:'].includes(parsedMeeting.protocol)) meetingUrl = parsedMeeting.href;
  } catch (_) {}
  const calendarHref = existing ? existing.calendar_href : (preset.calendarHref || _defaultCalendarHref());
  const calendar = _calendars.find(c => c.href === calendarHref);
  const several = _calendars.length > 1;
  const reminder = existing?.reminder_minutes ?? null;
  const field = (icon, content, label) => `<div class="cal-editor-field"><span class="cal-editor-icon" title="${label}">${icon}</span><div class="cal-editor-field-body">${content}</div></div>`;

  body.innerHTML = `<div class="cal-form cal-form-bespoke cal-editor" role="form" aria-label="${isEdit ? 'Termin bearbeiten' : 'Neuer Termin'}">
    <div class="cal-editor-bar">
      <button type="button" class="cal-editor-close" id="cal-f-cancel" title="Abbrechen" aria-label="Abbrechen">${_ICONS.close}</button>
      <input type="text" id="cal-f-sum" class="cal-input cal-editor-title" placeholder="Titel hinzufügen" aria-label="Titel" value="${_e(existing?.summary || preset.title || '')}" autocomplete="off" />
      <button type="button" id="cal-f-save" class="cal-btn cal-btn-primary">Speichern</button>
    </div>

    ${invitation ? `<section class="cal-invitation-card" aria-label="Einladung">
      <div class="cal-invitation-copy">
        <strong>Einladung${existing.response_status ? ` · ${_e(_RSVP_LABELS[existing.response_status] || existing.response_status)}` : ''}</strong>
        <span>${organizer.email || organizer.displayName || organizer.name ? `Von ${_e(organizer.displayName || organizer.name || organizer.email)}` : 'Über deinen verbundenen Kalender'}${attendees.length ? ` · ${attendees.length} ${attendees.length === 1 ? 'Gast' : 'Gäste'}` : ''}</span>
      </div>
      ${meetingUrl ? `<a class="cal-invitation-join" href="${_e(meetingUrl)}" target="_blank" rel="noopener noreferrer">Besprechung beitreten</a>` : ''}
      <div class="cal-invitation-actions">
        <button type="button" data-cal-rsvp="accepted">Zusagen</button>
        <button type="button" data-cal-rsvp="tentative">Vielleicht</button>
        <button type="button" data-cal-rsvp="declined">Absagen</button>
      </div>
    </section>` : ''}

    <div class="cal-editor-when${ad ? ' is-all-day' : ''}" id="cal-f-when">
      ${_dateFieldHTML('cal-f-date', ds, 'Beginn (Datum)')}
      ${_timeFieldHTML('cal-f-start', st, 'Beginn (Uhrzeit)')}
      <span class="cal-editor-to">bis</span>
      ${_timeFieldHTML('cal-f-end', et, 'Ende (Uhrzeit)', 'cal-f-start')}
      ${_dateFieldHTML('cal-f-date-end', de, 'Ende (Datum)')}
    </div>
    <div class="cal-editor-row">
      <label class="cal-editor-check"><input type="checkbox" id="cal-f-allday" ${ad ? 'checked' : ''} /> Ganztägig</label>
      <select id="cal-f-rrule" class="cal-input cal-editor-repeat" aria-label="Wiederholen">${_repeatOptionsHTML(ds, existing?.rrule || '')}</select>
    </div>
    <div class="cal-repeat-custom" id="cal-f-repeat-custom" hidden></div>

    <h4 class="cal-editor-section">Termindetails</h4>
    ${field(_ICONS.pin, `<div class="cal-loc-row">
        <input type="text" id="cal-f-loc" placeholder="Ort hinzufügen" aria-label="Ort" value="${_e(existing?.location || '')}" class="cal-input" />
        <a id="cal-f-loc-map" class="cal-loc-map" href="#" target="_blank" rel="noopener noreferrer" title="In Karten öffnen" aria-label="In Karten öffnen" tabindex="-1">${_ICONS.pin}</a>
      </div>`, 'Ort')}
    ${field(_ICONS.bell, `<div class="cal-editor-inline">
        <select id="cal-f-remind" class="cal-input" aria-label="Benachrichtigung">
          <option value=""${reminder == null ? ' selected' : ''}>Keine Benachrichtigung</option>
          ${_REMINDERS.map(([value, label]) => `<option value="${value}"${reminder === value ? ' selected' : ''}>${label}</option>`).join('')}
          ${reminder != null && !_REMINDERS.some(([value]) => value === reminder) ? `<option value="${Number(reminder)}" selected>${Number(reminder)} Minuten vorher</option>` : ''}
          <option value="custom">Genaue Uhrzeit …</option>
        </select>
        <span class="cal-editor-inline" id="cal-f-remind-custom" hidden>
          ${_dateFieldHTML('cal-f-remind-date', ds, 'Benachrichtigung am')}
          ${_timeFieldHTML('cal-f-remind-time', st, 'Benachrichtigung um')}
        </span>
      </div>`, 'Benachrichtigung')}
    ${field(_ICONS.calendar, `<div class="cal-editor-inline">
        ${several ? `<select id="cal-f-cal" class="cal-input cal-f-cal-select" aria-label="Kalender">${_calendarOptionsHTML(calendarHref)}</select>`
          : `<span class="cal-editor-calname">${_e(calendar ? _calendarLabel(calendar) : 'Kalender')}</span>`}
        <div class="note-color-picker" id="cal-f-colors" role="group" aria-label="Farbe">
          ${CAL_COLORS.map(c => {
            const cur = existing?.color || '';
            const isCustom = c.hex === 'custom';
            const isActive = isCustom ? _isCalBgImage(cur) : (cur === c.hex || (!cur && !c.hex));
            let bg;
            if (isCustom) {
              const url = _calBgImageUrl(cur);
              bg = url ? `center/cover no-repeat url('${_cssUrlEscape(url)}')` : _CAL_CUSTOM_GRADIENT;
            } else {
              bg = c.hex || 'var(--border)';
            }
            return `<span class="note-color-dot${isActive ? ' active' : ''}" data-color="${c.hex}" style="background:${bg}" title="${c.name}"></span>`;
          }).join('')}
        </div>
      </div>`, 'Kalender und Farbe')}
    ${field(_ICONS.text, `<textarea id="cal-f-desc" placeholder="Beschreibung hinzufügen" aria-label="Beschreibung" class="cal-input" rows="3">${_e(existing?.description || preset.description || '')}</textarea>`, 'Beschreibung')}

    ${isEdit ? `<div class="cal-form-actions"><button type="button" id="cal-f-del" class="cal-btn cal-btn-danger">${_ICONS.trash}Löschen</button></div>` : ''}
  </div>`;

  const $ = id => document.getElementById(id);
  _wirePickers(body);
  const whenRow = $('cal-f-when');
  $('cal-f-allday')?.addEventListener('change', (e) => whenRow.classList.toggle('is-all-day', e.target.checked));
  document.querySelectorAll('.cal-editor [data-cal-rsvp]').forEach(button => button.addEventListener('click',
    () => _respondInvitation(existing, button.dataset.calRsvp, [...document.querySelectorAll('.cal-editor [data-cal-rsvp]')])));

  // ── Wiederholen: the choices follow the start date; „Benutzerdefiniert …“ opens own settings.
  const repeat = $('cal-f-rrule');
  let lastRule = repeat.value;
  const customBox = $('cal-f-repeat-custom');
  const setOwnRule = (rule) => {
    repeat.querySelector('option[data-own]')?.remove();
    const preset = matchRepeatChoice(rule, $('cal-f-date').value);
    if (preset !== null) { repeat.value = preset; lastRule = preset; return; }
    const option = document.createElement('option');
    option.value = rule; option.dataset.own = '1';
    option.textContent = describeRrule(rule, $('cal-f-date').value);
    repeat.insertBefore(option, repeat.querySelector('option[value="__custom"]'));
    repeat.value = rule;
    lastRule = rule;
  };
  const openCustom = () => {
    const dsNow = $('cal-f-date').value || ds;
    const current = parseRrule(lastRule || `FREQ=WEEKLY`);
    const freq = current.freq || 'WEEKLY';
    const dayCodes = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'];
    const startCode = ['SU', 'MO', 'TU', 'WE', 'TH', 'FR', 'SA'][new Date(dsNow + 'T00:00:00').getDay()];
    const chosen = current.freq === 'WEEKLY' && current.byday.length ? current.byday : [startCode];
    const until = current.until ? `${current.until.slice(0, 4)}-${current.until.slice(4, 6)}-${current.until.slice(6, 8)}` : '';
    const choices = repeatChoices(dsNow);
    customBox.innerHTML = `
      <div class="cal-repeat-line"><span>Wiederholen alle</span>
        <input type="number" id="cal-r-interval" class="cal-input" min="1" max="99" value="${current.interval}" aria-label="Abstand" />
        <select id="cal-r-freq" class="cal-input" aria-label="Einheit">
          ${[['DAILY', 'Tage'], ['WEEKLY', 'Wochen'], ['MONTHLY', 'Monate'], ['YEARLY', 'Jahre']].map(([value, label]) =>
            `<option value="${value}"${value === freq ? ' selected' : ''}>${label}</option>`).join('')}
        </select></div>
      <div class="cal-repeat-line" data-for="WEEKLY"><span>Wiederholen am</span>
        <span class="cal-repeat-days">${dayCodes.map((code, index) =>
          `<button type="button" class="cal-repeat-day${chosen.includes(code) ? ' is-on' : ''}" data-day="${code}" aria-pressed="${chosen.includes(code)}" title="${WEEKDAY_NAMES[(index + 1) % 7]}">${WEEKDAY_NAMES[(index + 1) % 7][0]}</button>`).join('')}</span></div>
      <div class="cal-repeat-line" data-for="MONTHLY">
        <select id="cal-r-monthly" class="cal-input" aria-label="Monatlich">
          <option value="day">${_e(choices[3].label)}</option>
          <option value="weekday"${current.byday.some(code => /^-?\d/.test(code)) ? ' selected' : ''}>${_e(choices[4].label)}</option>
        </select></div>
      <fieldset class="cal-repeat-ends"><legend>Endet</legend>
        <label><input type="radio" name="cal-r-ends" value="never"${!current.until && !current.count ? ' checked' : ''} /> Nie</label>
        <div class="cal-repeat-until"><label><input type="radio" name="cal-r-ends" value="until"${current.until ? ' checked' : ''} /> Am</label> ${_dateFieldHTML('cal-r-until', until || _addDays(dsNow, 90), 'Endet am')}</div>
        <label><input type="radio" name="cal-r-ends" value="count"${current.count ? ' checked' : ''} /> Nach <input type="number" id="cal-r-count" class="cal-input" min="1" max="999" value="${current.count || 10}" aria-label="Anzahl Termine" /> Terminen</label>
      </fieldset>
      <div class="cal-repeat-actions"><button type="button" class="cal-btn" id="cal-r-cancel">Abbrechen</button><button type="button" class="cal-btn cal-btn-primary" id="cal-r-done">Fertig</button></div>`;
    const showFor = () => customBox.querySelectorAll('[data-for]').forEach(line => { line.hidden = line.dataset.for !== $('cal-r-freq').value; });
    showFor();
    $('cal-r-freq').addEventListener('change', showFor);
    customBox.querySelectorAll('.cal-repeat-day').forEach(button => button.addEventListener('click', () => {
      const on = !button.classList.contains('is-on');
      button.classList.toggle('is-on', on);
      button.setAttribute('aria-pressed', String(on));
    }));
    _wirePickers(customBox);
    $('cal-r-until').addEventListener('change', () => { customBox.querySelector('input[value="until"]').checked = true; });
    $('cal-r-count').addEventListener('focus', () => { customBox.querySelector('input[value="count"]').checked = true; });
    $('cal-r-cancel').addEventListener('click', () => { customBox.hidden = true; repeat.value = lastRule; });
    $('cal-r-done').addEventListener('click', () => {
      setOwnRule(buildRrule({
        freq: $('cal-r-freq').value,
        interval: Math.max(1, parseInt($('cal-r-interval').value, 10) || 1),
        days: [...customBox.querySelectorAll('.cal-repeat-day.is-on')].map(button => button.dataset.day),
        monthly: $('cal-r-monthly').value,
        ends: customBox.querySelector('input[name="cal-r-ends"]:checked')?.value || 'never',
        until: $('cal-r-until').value,
        count: parseInt($('cal-r-count').value, 10) || 0,
      }, $('cal-f-date').value || ds));
      customBox.hidden = true;
    });
    customBox.hidden = false;
  };
  repeat.addEventListener('change', () => {
    if (repeat.value === '__custom') { openCustom(); return; }
    customBox.hidden = true;
    lastRule = repeat.value;
  });

  // Keep end date >= start date; the repeat names follow the new start day, an own rule moves along.
  let shownDate = ds;
  $('cal-f-date')?.addEventListener('change', () => {
    const s = $('cal-f-date').value;
    const eEl = $('cal-f-date-end');
    if (eEl && eEl.value < s) _setDateField(eEl, s);
    const index = repeat.selectedIndex;
    const own = repeat.selectedOptions[0]?.dataset.own ? moveRrule(repeat.value, shownDate, s) : '';
    shownDate = s;
    repeat.innerHTML = _repeatOptionsHTML(s, own);
    if (!own && index >= 0 && index < repeat.options.length - 1) repeat.selectedIndex = index;
    lastRule = repeat.value;
  });
  // Color dot picker — also live-tints the form card (border, focus
  // rings, primary button) so the user sees the choice immediately.
  const _formCard = document.querySelector('.cal-form-bespoke');
  // Enter in the title saves, as in the small window; in other text fields it just leaves the field.
  if (_formCard) {
    _formCard.querySelectorAll('input[type="text"]:not(.cal-time)').forEach(inp => {
      inp.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter') return;
        e.preventDefault();
        if (inp.id === 'cal-f-sum') $('cal-f-save')?.click();
        else inp.blur();
      });
    });
  }
  // Tint the calendar-picker select with the chosen calendar's colour so it's
  // clear which calendar the event lands in.
  const _calSel = $('cal-f-cal');
  if (_calSel) {
    const _tintCalSel = () => {
      const c = _calendars.find(x => x.href === _calSel.value);
      const col = (c && c.color && !_isCalBgImage(c.color)) ? c.color : 'var(--accent, var(--red))';
      _calSel.style.background = `color-mix(in srgb, ${col} 16%, var(--bg))`;
    };
    _calSel.addEventListener('change', _tintCalSel);
    _tintCalSel();
  }
  const _applyFormTint = (hex) => {
    if (!_formCard) return;
    if (_isCalBgImage(hex)) {
      // Paint the form card with the uploaded image (mirrors how the notes
      // form previews a custom-bg note), plus a translucent overlay so text
      // stays readable. Chrome accent falls back to the theme accent.
      const url = _calBgImageUrl(hex);
      _formCard.style.setProperty('--ev-color', 'var(--accent)');
      _formCard.style.backgroundImage = `linear-gradient(color-mix(in srgb, var(--panel) 65%, transparent), color-mix(in srgb, var(--panel) 65%, transparent)), url('${_cssUrlEscape(url)}')`;
      _formCard.style.backgroundSize = 'cover';
      _formCard.style.backgroundPosition = 'center';
      _formCard.classList.add('cal-form-bg-image');
      return;
    }
    _formCard.classList.remove('cal-form-bg-image');
    _formCard.style.backgroundImage = '';
    _formCard.style.backgroundSize = '';
    _formCard.style.backgroundPosition = '';
    if (hex) _formCard.style.setProperty('--ev-color', hex);
    else _formCard.style.removeProperty('--ev-color');
  };
  document.querySelectorAll('#cal-f-colors .note-color-dot').forEach(dot => {
    dot.addEventListener('click', async () => {
      // Custom dot: prompt for an image upload. Empty input → no-op.
      if (dot.dataset.color === 'custom') {
        const url = await _pickCalBgImage();
        if (!url) return;
        const sentinel = 'bg:' + url;
        dot.dataset.color = sentinel;
        dot.style.background = `center/cover no-repeat url('${_cssUrlEscape(url)}')`;
        document.querySelectorAll('#cal-f-colors .note-color-dot').forEach(d => d.classList.remove('active'));
        dot.classList.add('active');
        _applyFormTint(sentinel);
        return;
      }
      document.querySelectorAll('#cal-f-colors .note-color-dot').forEach(d => d.classList.remove('active'));
      dot.classList.add('active');
      _applyFormTint(dot.dataset.color || '');
    });
  });
  _applyFormTint(existing?.color || '');
  // When the user changes the start time, shift the end time by the same
  // delta so the event keeps its original duration (or a 1-hour default if
  // start == end). Skipped if the user has already nudged the end input
  // since opening the form — we don't want to clobber a deliberate edit.
  (function _wireStartShiftsEnd() {
    const startEl = $('cal-f-start');
    const endEl = $('cal-f-end');
    if (!startEl || !endEl) return;
    const _toMin = (v) => {
      if (!v || !/^\d{2}:\d{2}$/.test(v)) return null;
      const [h, m] = v.split(':').map(n => parseInt(n, 10));
      return h * 60 + m;
    };
    const _toHHMM = (mins) => {
      const m = ((mins % 1440) + 1440) % 1440;
      return `${_pad2(Math.floor(m / 60))}:${_pad2(m % 60)}`;
    };
    const _autoAdvanceEndDate = () => {
      if ($('cal-f-allday')?.checked) return;
      const dv = $('cal-f-date')?.value;
      const dvEndEl = $('cal-f-date-end');
      if (!dv || !dvEndEl || dvEndEl.value !== dv) return;
      if (startEl.value && endEl.value && endEl.value <= startEl.value) _setDateField(dvEndEl, _addDays(dv, 1));
    };
    let prevStartMin = _toMin(startEl.value);
    endEl.addEventListener('input', () => { endEl.dataset.userEdited = '1'; });
    endEl.addEventListener('change', _autoAdvanceEndDate);
    startEl.addEventListener('change', () => {
      const newStartMin = _toMin(startEl.value);
      const endMin = _toMin(endEl.value);
      if (newStartMin == null) { prevStartMin = newStartMin; return; }
      let durationMin = 60;
      if (prevStartMin != null && endMin != null && endMin > prevStartMin) {
        durationMin = endMin - prevStartMin;
      } else if (endMin != null && endMin > newStartMin && endEl.dataset.userEdited === '1') {
        prevStartMin = newStartMin;
        return;
      }
      endEl.value = _toHHMM(newStartMin + durationMin);
      prevStartMin = newStartMin;
      _autoAdvanceEndDate();
    });
  })();
  // Custom reminder picker
  $('cal-f-remind')?.addEventListener('change', (e) => {
    $('cal-f-remind-custom').hidden = e.target.value !== 'custom';
  });
  // Abbrechen and Escape close the form; what was typed or chosen can be brought back.
  const form = body.querySelector('.cal-form');
  const entered = () => JSON.stringify([...form.querySelectorAll('input, select, textarea')]
    .map(field => (field.type === 'checkbox' ? field.checked : field.value))
    .concat(form.querySelector('.note-color-dot.active')?.dataset.color));
  const untouched = entered();
  const showForm = () => {
    _renderToken++;
    body.replaceChildren(form);
    document.querySelector('#calendar-modal .cal-layout')?.classList.add('is-editing');
    if (existing?.uid) body.dataset.myaiEventUid = existing.uid;
    escCloses(form, leaveForm);
  };
  const leaveForm = () => {
    const changed = entered() !== untouched;
    _render();
    if (changed) uiModule.showUndoToast('Entwurf verworfen', () => { if (_open) showForm(); });
  };
  escCloses(form, leaveForm);
  $('cal-f-cancel')?.addEventListener('click', leaveForm);
  $('cal-f-save')?.addEventListener('click', async (clickEvent) => {
    const saveButton = clickEvent.currentTarget;
    if (saveButton.disabled) return;
    const summary = $('cal-f-sum').value.trim();
    if (!summary) { $('cal-f-sum').focus(); uiModule.showToast('Bitte gib einen Titel ein'); return; }
    const dv = $('cal-f-date').value;
    const dvEnd = $('cal-f-date-end').value || dv;
    const isAD = $('cal-f-allday').checked;
    // Title overrules: if the title states a time, apply it to the start
    // (keeping the current duration) so the picker can't silently disagree.
    if (!isAD) {
      const tt = _parseTitleTime(summary);
      const startEl = $('cal-f-start');
      const endEl = $('cal-f-end');
      const newStart = tt ? `${_pad2(tt.h)}:${_pad2(tt.m)}` : null;
      if (newStart && startEl && startEl.value !== newStart) {
        const toMin = (v) => { const p = (v || '').split(':'); return p.length === 2 ? (+p[0]) * 60 + (+p[1]) : null; };
        const s0 = toMin(startEl.value), e0 = toMin(endEl?.value);
        const dur = (s0 != null && e0 != null && e0 > s0) ? e0 - s0 : 60;
        startEl.value = newStart;
        const endMin = (tt.h * 60 + tt.m + dur) % 1440;
        if (endEl) endEl.value = `${_pad2(Math.floor(endMin / 60))}:${_pad2(endMin % 60)}`;
      }
    }
    const activeDot = document.querySelector('#cal-f-colors .note-color-dot.active');
    const colorVal = activeDot?.dataset.color || '';
    const chosenRule = repeat.value === '__custom' ? lastRule : repeat.value;
    const ruleChanged = isEdit ? _ruleChanged(existing.rrule || '', chosenRule, ds) : !!chosenRule;
    const rrule = isEdit && !ruleChanged ? (existing.rrule || '') : chosenRule;
    // Append the user's current UTC offset so the backend stores events as
    // proper UTC instants (is_utc=True). Repeating appointments keep their
    // wall-clock time, so they are sent without one.
    const startVal = $('cal-f-start').value;
    const endVal = $('cal-f-end').value;
    const startTz = rrule ? '' : _tzOffsetForDate(new Date(`${dv}T${startVal}:00`));
    const endTz = rrule ? '' : _tzOffsetForDate(new Date(`${dvEnd}T${endVal}:00`));
    if (!isAD && new Date(`${dvEnd}T${endVal}:00`) <= new Date(`${dv}T${startVal}:00`)) {
      uiModule.showToast('Das Ende muss nach dem Beginn liegen');
      return;
    }
    if (isAD && dvEnd < dv) {
      uiModule.showToast('Das Ende muss nach dem Beginn liegen');
      return;
    }
    const payload = {
      summary,
      dtstart: isAD ? dv : `${dv}T${startVal}:00${startTz}`,
      // All-day ends are exclusive, as in iCalendar and connected calendars.
      dtend: isAD ? _addDays(dvEnd, 1) : `${dvEnd}T${endVal}:00${endTz}`,
      all_day: isAD,
      description: $('cal-f-desc').value,
      location: $('cal-f-loc').value,
      rrule,
      calendar_href: $('cal-f-cal')?.value || calendarHref || (_calendars[0]?.href || ''),
      color: colorVal || undefined,
    };
    const remindVal = $('cal-f-remind')?.value || '';
    if (remindVal === 'custom') {
      const customVal = `${$('cal-f-remind-date').value}T${$('cal-f-remind-time').value}:00`;
      const eventStart = isAD ? new Date(dv + 'T00:00:00') : new Date(`${dv}T${startVal}:00`);
      const minutes = (eventStart - new Date(customVal)) / 60000;
      if (!Number.isInteger(minutes) || minutes < 0 || minutes > 10080) {
        uiModule.showToast('Die Benachrichtigung darf höchstens sieben Tage vor dem Termin liegen'); return;
      }
      payload.reminder_minutes = minutes;
    } else {
      payload.reminder_minutes = remindVal === '' ? null : Number(remindVal);
    }
    let scope = 'series';
    if (isEdit && _isSeriesDate(existing) && !_isReadOnlyCalendar(existing)
        && !isConnectedExternalCalendar(_calendars.find(c => c.href === existing.calendar_href) || { source: existing.source })) {
      scope = await _askSeriesScope(existing, { allowOccurrence: !ruleChanged });
      if (!scope) return;
    }
    saveButton.disabled = true;
    try {
      await _saveEvent({ existing, payload, colorVal, scope, onCreated: isEdit ? null : preset.onCreated });
    } finally {
      if (saveButton.isConnected) saveButton.disabled = false;
    }
  });
  $('cal-f-del')?.addEventListener('click', async () => {
    await _confirmAndDeleteEvent(existing);
  });

  // Location → maps. The pin next to the input is enabled only when there is a location.
  const locInput = $('cal-f-loc');
  const locMap = $('cal-f-loc-map');
  const _syncLocMap = () => {
    if (!locMap) return;
    const v = (locInput?.value || '').trim();
    if (!v) {
      locMap.classList.add('is-disabled');
      locMap.removeAttribute('href');
      locMap.setAttribute('tabindex', '-1');
      locMap.setAttribute('aria-disabled', 'true');
    } else {
      locMap.classList.remove('is-disabled');
      locMap.setAttribute('href', 'https://www.openstreetmap.org/search?query=' + encodeURIComponent(v));
      locMap.setAttribute('tabindex', '0');
      locMap.removeAttribute('aria-disabled');
    }
  };
  locInput?.addEventListener('input', _syncLocMap);
  _syncLocMap();
  if (!isEdit) $('cal-f-sum')?.focus();
}

// ── Left column on wide screens: Neuer Termin, small month, „Meine Kalender“ ──

let _miniOffset = 0;
function _renderSide() {
  const side = document.getElementById('cal-side');
  if (!side) return;
  document.querySelector('#calendar-modal .cal-layout')?.classList.remove('is-editing');
  if (!_calendars.length) { side.hidden = true; side.innerHTML = ''; return; }
  side.hidden = false;
  const base = new Date(_currentDate.getFullYear(), _currentDate.getMonth() + _miniOffset, 1);
  const y = base.getFullYear(), m = base.getMonth();
  const [rs, re] = _view === 'agenda' ? [_ds(_currentDate), _addDays(_ds(_currentDate), 1)] : _viewRange();
  const marksRange = _view !== 'year' && _view !== 'month';
  const grid = _miniMonthGridHTML(base, { attr: 'data-mini-date', selected: _selectedDay || '', inView: ds => marksRange && ds >= rs && ds < re });
  side.innerHTML = `
    <button type="button" class="cal-add-btn cal-add-btn-text cal-create-btn cal-side-create" id="cal-side-create" title="Neuer Termin (C)"><span class="cal-add-plus">+</span><span class="cal-add-label">Neuer Termin</span></button>
    <div class="cal-mini" aria-label="Monatsübersicht">
      <div class="cal-mini-head"><span>${MONTHS[m]} ${y}</span>
        <button type="button" class="cal-mini-nav" data-mini-step="-1" aria-label="Vorheriger Monat">&lsaquo;</button>
        <button type="button" class="cal-mini-nav" data-mini-step="1" aria-label="Nächster Monat">&rsaquo;</button></div>
      ${grid}
    </div>
    <div class="cal-side-list">
      <h4>Meine Kalender</h4>
      ${_calendars.map(c => `<label class="cal-side-cal" title="${_e(_calendarLabel(c))}">
        <input type="checkbox" data-cal-toggle="${_e(c.href)}"${_hiddenCals.has(c.href) ? '' : ' checked'} style="accent-color:${_isCalBgImage(c.color) ? 'var(--accent)' : _e(c.color || 'var(--accent)')}" />
        <span>${_e(_calendarLabel(c))}</span></label>`).join('')}
    </div>`;
  side.querySelector('#cal-side-create')?.addEventListener('click', () => _createNew());
  side.querySelectorAll('[data-mini-step]').forEach(button => button.addEventListener('click', () => {
    _miniOffset += Number(button.dataset.miniStep);
    _renderSide();
  }));
  side.querySelectorAll('[data-mini-date]').forEach(button => button.addEventListener('click', () => {
    _closePopovers();
    const ds = button.dataset.miniDate;
    _currentDate = new Date(ds + 'T00:00:00');
    _selectedDay = ds;
    _miniOffset = 0;
    _render();
  }));
  side.querySelectorAll('[data-cal-toggle]').forEach(box => box.addEventListener('change', () => {
    const href = box.dataset.calToggle;
    if (box.checked) _hiddenCals.delete(href); else _hiddenCals.add(href);
    _render();
  }));
}

// ── Helpers ──

function _fmtDate(s) { return new Date(s + 'T00:00:00').toLocaleDateString('de-DE', { weekday: 'long', month: 'long', day: 'numeric' }); }

function _fmtTime(s) {
  if (!s || s.length < 16) return '';
  // Tz-aware timestamps from CalDAV/import are stored as UTC instants and
  // serialized with Z/offset. Display them in the browser's local timezone;
  // legacy naive timestamps keep their written wall-clock time.
  if (/[Zz]$|[+\-]\d{2}:?\d{2}$/.test(s)) {
    const d = new Date(s);
    if (!isNaN(d)) {
      return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
    }
  }
  return s.slice(11, 16);
}

function _timeToMin(iso) {
  const hm = _fmtTime(iso);
  if (!hm) return null;
  const m = hm.match(/^(\d{1,2}):(\d{2})$/);
  if (!m) return null;
  const h = parseInt(m[1], 10);
  const min = parseInt(m[2], 10);
  if (h < 0 || h > 23 || min < 0 || min > 59) return null;
  return h * 60 + min;
}

function _tzOffsetForDate(d) {
  const off = -d.getTimezoneOffset();
  const sign = off >= 0 ? '+' : '-';
  const abs = Math.abs(off);
  const hh = String(Math.floor(abs / 60)).padStart(2, '0');
  const mm = String(abs % 60).padStart(2, '0');
  return `${sign}${hh}:${mm}`;
}

function _addMinutesToLocalIso(baseIso, addMinutes) {
  const d = new Date(new Date(baseIso).getTime() + addMinutes * 60000);
  const y = d.getFullYear();
  const mo = String(d.getMonth() + 1).padStart(2, '0');
  const da = String(d.getDate()).padStart(2, '0');
  const h = String(d.getHours()).padStart(2, '0');
  const m = String(d.getMinutes()).padStart(2, '0');
  return `${y}-${mo}-${da}T${h}:${m}:00${_tzOffsetForDate(d)}`;
}

function _e(s) { return uiModule.esc ? uiModule.esc(s || '') : (s || '').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }

// Linkify a location string: URLs become clickable, plain addresses get a Maps link.
function _locHTML(loc) {
  if (!loc) return '';
  const urlRe = /(https?:\/\/[^\s]+)/gi;
  if (urlRe.test(loc)) {
    return loc.replace(urlRe, (url) => {
      const safe = _e(url);
      return `<a href="${safe}" target="_blank" rel="noopener" onclick="event.stopPropagation();">${safe}</a>`;
    }).replace(/\n/g, '<br>');
  }
  // No URL — link the whole thing to OpenStreetMap.
  const mapUrl = 'https://www.openstreetmap.org/search?query=' + encodeURIComponent(loc);
  return `<a href="${mapUrl}" target="_blank" rel="noopener" onclick="event.stopPropagation();" title="In OpenStreetMap öffnen">${_e(loc)}</a>`;
}

// ── Open / Close ──

let _wheelDebounce = 0;
function _wheelNav(e) {
  if (!_open) return;
  // Only the month turns pages with the wheel; day, week and the schedule scroll their hours and lists.
  if (_view !== 'month') return;
  // Don't intercept scroll inside the day-detail panel or any other inner scroll area
  if (e.target.closest('.cal-day-detail') || e.target.closest('.cal-form')) return;
  const body = document.getElementById('cal-body');
  if (!body) return;
  const now = Date.now();
  if (now - _wheelDebounce < 300) { e.preventDefault(); return; }
  if (Math.abs(e.deltaY) < 30) return;
  _wheelDebounce = now;
  e.preventDefault();
  _stepView(e.deltaY > 0 ? 1 : -1);
  _selectedDay = null;
  _render();
}

let _openLoad = Promise.resolve();  // das Lesen der Kalender beim Öffnen; wer danach etwas zeigt, wartet darauf
function openCalendar() {
  if (_open) return;
  _open = true;
  if (_todayCount() > 0) { _markBadgeSeen(); _updateBadge(); }
  const modal = _getModal();
  // Clean up any leftover state from a previous swipe-dismiss
  modal.classList.remove('hidden');
  const _content = modal.querySelector('.modal-content');
  if (_content) {
    _content.classList.remove('modal-closing', 'sheet-ready');
    _content.style.transform = '';
    _content.style.transition = '';
    _content.style.animation = '';
    _content.style.opacity = '';
  }
  modal.style.display = 'flex';
  Modals.register('calendar-modal', { closeFn: () => _doCloseCalendar() });
  _currentDate = new Date();
  _view = _defaultView();
  _autoDay = false;
  _selectedDay = _view === 'month' ? _today() : null;  // the month shows today's events below
  // Ändert sich die Breite des Fensters (Fenster neben dem Chat, Breite ziehen), passt sich die Ansicht an.
  _sizeWatch?.disconnect();
  const content = modal.querySelector(':scope > .modal-content');
  if (content && typeof ResizeObserver === 'function') {
    _sizeWatch = new ResizeObserver(() => {
      const before = _view;
      _applyAutoView();
      if (_open && _view !== before) _render();
    });
    _sizeWatch.observe(content);
  }
  _miniOffset = 0;
  _scrollToTodayOnOpen = true;  // first render lands on today's row
  // Show what is known at once, then read the period anew: changes from the chat,
  // another device or a connected calendar appear without reloading the page.
  _fetched.discard();
  _escHandler = (e) => {
    // A question about a series answers Escape itself.
    if (document.querySelector('.cal-choice-overlay')) return;
    if (e.key === 'Escape' && _popover) {
      e.preventDefault();
      _closePopovers();
      return;
    }
    const target = e.target;
    const typing = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable);
    if (e.key === 'Escape') {
      // The form and the settings close first: they are on MyAI's Escape stack (escCloses).
      closeCalendar();
    }
    else if (typing || e.ctrlKey || e.metaKey || e.altKey || document.querySelector('.cal-form, #cal-settings-panel')) return;
    // Pfeiltasten in der Reiterleiste oder am Griff eines Fensters gehören dorthin, nicht zur Woche.
    else if (target?.closest?.('#myai-tabbar, .myai-pin-head')) return;
    else if (e.key === 'ArrowLeft') document.getElementById('cal-prev')?.click();
    else if (e.key === 'ArrowRight') document.getElementById('cal-next')?.click();
    else if (e.key === 't' || e.key === 'T') document.getElementById('cal-today')?.click();
    else if (e.key === 'c' || e.key === 'C') { e.preventDefault(); _createNew(); }
    else {
      // D, W, M, Y, A switch the view, as in common calendars.
      const view = Object.keys(_VIEW_KEYS).find(key => _VIEW_KEYS[key] === e.key.toUpperCase());
      if (view) { e.preventDefault(); _closePopovers(); _switchView(view); }
    }
    // Cmd/Ctrl+Z is handled by the module-level `_calUndoBound` listener,
    // which consumes the shared `_calUndoStack`. Don't duplicate here.
  };
  document.addEventListener('keydown', _escHandler);
  const body = document.getElementById('cal-body');
  if (body) {
    body.innerHTML = '<div class="cal-loading"></div>';
    const wp = spinnerModule.createWhirlpool(28);
    wp.element.style.margin = '40px auto';
    body.querySelector('.cal-loading').appendChild(wp.element);
    body.addEventListener('wheel', _wheelNav, { passive: false });
  }
  _openLoad = _fetchCalendars().then(() => {
    _seenCalendarCopies = _calendarCopyRevision();
    if (_open) _render();
  });
  _calendarWatch = window.setInterval(_refreshCalendarCopies, 10_000);
}

// Open the calendar focused on a specific event (by uid) or date.
// Used by the chat anchor-link delegate so `[Wake up](#event-<uid>)`
// opens the calendar on that day with the event highlighted.
async function openCalendarTo(target) {
  openCalendar();
  if (!target) return;
  try {
    await _fetchCalendars();
    const targetStr = String(target || '').trim();
    if (targetStr.startsWith('search:')) {
      _searchQuery = targetStr.slice('search:'.length).trim();
      const now = new Date();
      await _fetchEvents(`${now.getFullYear()}-01-01`, `${now.getFullYear() + 2}-01-01`);
      _currentDate = now;
      _selectedDay = _ds(now);
      _view = 'month';  // the search lives below the month
      _render();
      return;
    }
    // If target looks like an ISO date (YYYY-MM-DD...), go straight there.
    let dt = null;
    const isoMatch = /^\d{4}-\d{2}-\d{2}/.test(targetStr);
    if (isoMatch) {
      dt = new Date(targetStr);
    } else {
      // Treat as an event uid — find it among loaded events.
      const ev = Object.values(_allEvents || {}).find(e => e.uid === targetStr || (e.uid || '').startsWith(targetStr));
      if (ev && ev.dtstart) dt = new Date(ev.dtstart);
      if (ev) _highlightEventUid = ev.uid;
    }
    if (dt && !isNaN(dt.getTime())) {
      // Stay in the person's view, on that date; a named appointment opens its small window.
      _currentDate = new Date(dt);
      _selectedDay = _ds(dt);
      if (_view === 'agenda' || _view === 'year') _setView(_isPhone() ? 'day' : 'week');
      _render();
      if (_highlightEventUid) {
        const uid = _highlightEventUid;
        _highlightEventUid = null;
        const node = await _until(() => document.querySelector(`#cal-body [data-uid="${CSS.escape(uid)}"]`));
        const ev = _findEventByUid(uid);
        if (ev) _showEventInfo(ev, node);
      }
    }
  } catch (e) { /* best-effort focus */ }
}

let _highlightEventUid = null;

// Wait briefly for a rendered node (renders read their period first).
async function _until(find, timeout = 1500) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const found = find();
    if (found) return found;
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  return null;
}

function _doCloseCalendar() {
  _open = false;
  window.clearInterval(_calendarWatch);
  _sizeWatch?.disconnect();
  _sizeWatch = null;
  if (_modal) {
    _modal.style.display = 'none';
    _modal.classList.add('hidden');
  }
  if (_escHandler) { document.removeEventListener('keydown', _escHandler); _escHandler = null; }
  // Drop any pending undo — closures captured event uids/state that may
  // no longer be valid by the time the user reopens. A reopened calendar
  // starts with a clean slate.
  _calUndoStack.length = 0;
}

function closeCalendar() {
  if (!_open) return;
  if (Modals.isRegistered('calendar-modal')) {
    Modals.close('calendar-modal');
  } else {
    _doCloseCalendar();
  }
}

function isCalendarOpen() {
  return _open;
}

// Calendar data now stays in the page's in-memory event pool. Discard the
// old derived cache; the local calendar API remains the source of the events.
try { localStorage.removeItem('odysseus-calendar-cache'); } catch (_) {}

(async () => {
  _updateBadge();
  try {
    await _fetchCalendars();
    const [s, e] = _monthRange(new Date());
    await _fetchEvents(s, e);
    _updateBadge();
  } catch (e) {}
})();

// Live-refresh when the AI agent adds/edits/deletes events. chat.js dispatches
// `calendar-refresh` after a manage_calendar tool call, so a new event shows up
// without the user hard-refreshing. Drop the cache (so adds/edits/deletes all
// reflect), refetch the visible range, re-render if open, and update the badge.
window.addEventListener('calendar-refresh', () => {
  _allEvents = {};
  _fetched.discard();
  const range = _viewRange();
  _fetchEvents(range[0], range[1], /*force*/ true)
    .then(() => { if (_open) _render(); _updateBadge(); })
    .catch(() => {});
});

// Cross-session catch-up: when the tab/app becomes visible again (you alt-tab
// back, the mobile app comes to the foreground, or you switch back from
// another browser session), drop the range cache and re-fetch. Without this,
// a delete or add on desktop never propagates to the still-open mobile tab
// until the user does a full reload — so stale events sit there undeletable
// (they 404 on the server). Triggers on every visibility change but the
// fetch is cheap and already de-duped by _fetchPromise on line ~120.
let _lastVisRefetchAt = 0;
const _VIS_REFETCH_MIN_MS = 10 * 1000;  // throttle if user is rapidly tab-flipping
async function _refreshCalendarAfterReturn() {
  const now = Date.now();
  if (now - _lastVisRefetchAt < _VIS_REFETCH_MIN_MS) return;
  _lastVisRefetchAt = now;
  _allEvents = {};
  _fetched.discard();
  const range = _viewRange();
  _fetchEvents(range[0], range[1], /*force*/ true)
    .then(() => { if (_open) _render(); _updateBadge(); })
    .catch(() => {});
}

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  _refreshCalendarAfterReturn();
});

// Same idea for window-level focus — covers desktop alt-tabbing back to a
// browser that already had the tab visible (visibilitychange won't fire).
window.addEventListener('focus', () => {
  _refreshCalendarAfterReturn();
});

let _calendarWatch = null;
let _checkingCalendarCopies = false;
let _seenCalendarCopies = '';

function _calendarCopyRevision() {
  return JSON.stringify(_calendars.filter(isConnectedExternalCalendar)
    .map(calendar => [calendar.href, calendar.updated_at]).sort());
}

function _canRefreshCalendarView() {
  return _open && document.visibilityState === 'visible'
    && !_popover && !_qaTyping() && document.activeElement?.id !== 'cal-search'
    && !document.querySelector('.cal-form, #cal-settings-panel, .cal-choice-overlay');
}

// The server reads providers. An open calendar redraws after changes to its local copies.
async function _refreshCalendarCopies() {
  if (!_canRefreshCalendarView() || _checkingCalendarCopies) return;
  _checkingCalendarCopies = true;
  try {
    if (!await _fetchCalendars({ background: true })) return;
    const revision = _calendarCopyRevision();
    if (revision === _seenCalendarCopies) return;
    if (!await _reloadCalendarEvents() || !_canRefreshCalendarView()) return;
    _seenCalendarCopies = revision;
    _render();
    _updateBadge();
  } finally {
    _checkingCalendarCopies = false;
  }
}

async function _reloadCalendarEvents() {
  _allEvents = {};
  _fetched.discard();
  const range = _viewRange();
  await _fetchEvents(range[0], range[1], /*force*/ true);
  return _rangeIsCached(range[0], range[1]);
}

// The account manager already performed the remote POST. Reload the local representation.
window.addEventListener('myai:calendar-synced', async () => {
  await _fetchCalendars();
  _seenCalendarCopies = _calendarCopyRevision();
  await _reloadCalendarEvents();
  if (_open) _render();
  _updateBadge();
});

// Reiter in einem Chat: Ansicht (Tag, Woche, Monat …), Datum, gewählter Tag, Suche und welche Kalender und Arten sichtbar sind
// lassen sich lesen und wieder einsetzen (N1 d2: je Reiter). Gespeichert wird nichts davon hier, das macht der Reiter.
const _DATE_TEXT = /^\d{4}-\d{2}-\d{2}$/;
const _MAX_HIDDEN = 30;
function getCalendarView() {
  const known = new Set(_calendars.map(c => c.href));
  // Ein gelöschter Kalender bleibt nicht in der gemerkten Ansicht hängen.
  const hiddenCals = [..._hiddenCals].filter(href => !known.size || known.has(href)).slice(0, _MAX_HIDDEN);
  return {
    view: _autoDay ? 'week' : _view, date: _ds(_currentDate), day: _selectedDay, search: _searchQuery,
    hiddenCals, hiddenTypes: [..._hiddenTypes].slice(0, _MAX_HIDDEN), important: _onlyImportant,
  };
}

function _textList(list) {
  return new Set((Array.isArray(list) ? list : []).filter(item => typeof item === 'string' && item.length <= 80).slice(0, _MAX_HIDDEN));
}

function setCalendarView(view = {}) {
  if (!_open) return;
  _closePopovers();
  // Ohne Angabe geht der Kalender so auf, wie er neu aufgeht: heute, in der gewohnten Ansicht.
  _view = _VIEWS.includes(view.view) ? view.view : _defaultView();
  _autoDay = false;
  _currentDate = _DATE_TEXT.test(view.date || '') ? new Date(`${view.date}T00:00:00`) : new Date();
  _selectedDay = _DATE_TEXT.test(view.day || '') ? view.day : (_view === 'month' ? _today() : null);
  _searchQuery = typeof view.search === 'string' ? view.search.slice(0, 300) : '';
  // Welche Kalender und Arten sichtbar sind, gehört zum Reiter. Fehlt die Angabe (neuer Reiter), bleibt, was zuletzt galt.
  if (Array.isArray(view.hiddenCals)) _hiddenCals = _textList(view.hiddenCals);
  if (Array.isArray(view.hiddenTypes)) _hiddenTypes = _textList(view.hiddenTypes);
  if (typeof view.important === 'boolean') _onlyImportant = view.important;
  _render();
}

// „/termin Zahnarzt morgen 14 Uhr“ from the chat: the same „Schnell eintragen“ as the line in the calendar
// (same reading by the chat's model, same messages, the form opens filled in; only „Speichern“ saves).
async function quickAdd(text) {
  openCalendar();
  const input = await _until(() => {
    const field = document.getElementById('cal-quickadd');
    return field?._wired ? field : null;
  }, 5000);
  if (!input) throw new Error('Der Kalender lässt sich gerade nicht öffnen. Bitte lade die Seite neu.');
  input.value = text;
  input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
}

// Ein neuer Termin im Termindialog, mit Titel, Tag, Zeit und Notiz schon eingetragen: die Person sieht ihn, ändert ihn und speichert (oder bricht ab);
// nichts wird still eingetragen. ``onCreated(uid)`` kommt, wenn der Termin im eigenen Kalender gespeichert ist. Gibt false zurück, wenn der Kalender
// nicht aufging.
async function openNewEvent({ title = '', day, lastDay, start, end, allDay = false, description = '', onCreated = null } = {}) {
  openCalendar();
  await _openLoad;  // erst nach dem Zeichnen, das das Öffnen auslöst
  if (!_open) return false;
  const first = day || _today();
  _showEventForm(null, first, allDay && lastDay > first ? lastDay : first, { title, start, end, allDay, description, onCreated });
  return !!document.getElementById('cal-f-sum');
}

const calendarModule = { openCalendar, closeCalendar, isCalendarOpen, getCalendarView, setCalendarView, quickAdd };
export { openCalendar, openCalendarTo, openNewEvent, closeCalendar, isCalendarOpen, getCalendarView, setCalendarView, quickAdd };
export default calendarModule;
