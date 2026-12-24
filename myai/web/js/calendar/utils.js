// static/js/calendar/utils.js
//
// Pure constants + zero-state helpers for the calendar UI.
// No DOM, no fetch, no global mutable state — safe to import anywhere.

export const WEEKDAYS     = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So'];
export const WEEKDAYS_SUN = ['So', 'Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa'];


export const MONTHS = ['Januar', 'Februar', 'März', 'April', 'Mai', 'Juni',
  'Juli', 'August', 'September', 'Oktober', 'November', 'Dezember'];

export const MON_SHORT = ['Jan', 'Feb', 'Mär', 'Apr', 'Mai', 'Jun', 'Jul', 'Aug', 'Sep', 'Okt', 'Nov', 'Dez'];

export const CAL_PALETTE = [
  'var(--accent)', '#5b8abf', '#bf6b5b', '#5bbf7a', '#bf9a5b',
  '#9a5bbf', '#5bbfb8', '#bf8a5b', '#7070c0', '#bf5b8a',
];

export const CAL_COLORS = [
  { name: 'Standard', hex: '' },
  // Pale/pastel palette — softer event tints.
  { name: 'Rot',     hex: '#f0b5ba' },
  { name: 'Orange',  hex: '#e8ccb2' },
  { name: 'Gelb',    hex: '#f2dfbd' },
  { name: 'Grün',    hex: '#cce0bc' },
  { name: 'Blau',    hex: '#b0d7f7' },
  { name: 'Lila',    hex: '#e2bcee' },
  { name: 'Türkis',  hex: '#abdbe0' },
  { name: 'Rosa',    hex: '#f0b5cc' },
  // Custom — mirrors the notes color picker. Clicking opens a file picker
  // and the chosen image URL is stored as a `bg:<url>` sentinel.
  { name: 'Eigenes Bild', hex: 'custom' },
];

export const _CAL_CUSTOM_GRADIENT = 'conic-gradient(from 0deg, #e06c75, #d19a66, #e5c07b, #98c379, #61afef, #c678dd, #e06c75)';

// Per-event-type accent palette. Used by the colored dots in month/year
// grids and the chip stripe behind agenda rows.
export const _TYPE_PALETTE = {
  '!':      '#e5a33a',  // important — amber, less harsh than red
  work:     '#5b8abf',
  personal: '#a07ae0',
  health:   '#e06c75',
  travel:   '#e5a33a',
  meal:     '#d8b974',
  social:   '#82c882',
  admin:    '#888888',
  other:    '#6b9cb5',
  untagged: '#555',
};

// SVG icon literals reused across the calendar UI.
export const _trashIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>';
export const _moreIcon  = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>';
export const _bellIcon  = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>';

// ── background CSS helpers ──

export function _isCalBgImage(c) {
  return typeof c === 'string' && c.startsWith('bg:');
}

export function _calBgImageUrl(c) {
  return _isCalBgImage(c) ? c.slice(3) : '';
}

// Escape a value for safe embedding inside a single-quoted CSS `url('...')`.
// Backslashes MUST be escaped first: otherwise a trailing/embedded `\` in the
// (CalDAV-syncable, untrusted) bg-image URL would escape the closing quote we
// add for `'` and let the value break out of the string (CodeQL
// js/incomplete-sanitization). `"` is percent-encoded for good measure.
export function _cssUrlEscape(s) {
  return String(s == null ? '' : s)
    .replace(/\\/g, '\\\\')
    .replace(/'/g, "\\'")
    .replace(/"/g, '%22');
}

function _hexToRgb(c) {
  if (typeof c !== 'string') return null;
  const m = c.trim().match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (!m) return null;
  const hex = m[1].length === 3
    ? m[1].split('').map(ch => ch + ch).join('')
    : m[1];
  return {
    r: parseInt(hex.slice(0, 2), 16),
    g: parseInt(hex.slice(2, 4), 16),
    b: parseInt(hex.slice(4, 6), 16),
  };
}

function _relativeLuminance({ r, g, b }) {
  return [r, g, b].map(v => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  }).reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
}

function _contrastRatio(a, b) {
  const light = Math.max(a, b);
  const dark = Math.min(a, b);
  return (light + 0.05) / (dark + 0.05);
}

export function _calReadableTextColor(bg) {
  const rgb = _hexToRgb(bg);
  if (!rgb) return 'var(--fg)';
  const lum = _relativeLuminance(rgb);
  const white = _contrastRatio(lum, 1);
  const ink = _contrastRatio(lum, 0.006);
  return ink >= white ? '#111820' : '#ffffff';
}

// ── date helpers ──

// `YYYY-MM-DD` string from a Date.
export function _ds(d) {
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}

export function _addDays(dateStr, n) {
  if (typeof dateStr !== 'string' || !dateStr) return '';
  const d = new Date(dateStr + 'T00:00:00');
  if (isNaN(d)) return '';
  d.setDate(d.getDate() + n);
  return _ds(d);
}

export function _shiftDT(iso, days) {
  if (typeof iso !== 'string' || !iso) return '';
  const d = new Date(iso);
  if (isNaN(d)) return '';
  d.setDate(d.getDate() + days);
  return _ds(d) + (iso.length > 10 ? 'T' + iso.slice(11) : '');
}

// Current user's UTC offset as `±HH:MM`. Used to stamp event payloads so
// the backend can interpret naive datetimes in the user's tz.
export function _tzOffset() {
  const o = -new Date().getTimezoneOffset();
  const sign = o >= 0 ? '+' : '-';
  const h = String(Math.floor(Math.abs(o) / 60)).padStart(2, '0');
  const m = String(Math.abs(o) % 60).padStart(2, '0');
  return `${sign}${h}:${m}`;
}

// For naive datetimes (no tz suffix), display the date portion as written —
// TimeTree and many sync tools store "local time" without an offset, so
// re-interpreting them via the user's tz would shift days.
//
// For tz-aware ISO (`Z` or `±HH:MM`), parse as an absolute instant and
// bucket by the USER's local date. Without this an event at
// "2026-05-13T22:00:00Z" (07:00 May 14 JST) would render on May 13.
export function _localDateOf(isoStr) {
  if (typeof isoStr !== 'string' || !isoStr) return '';
  if (isoStr.length === 10) return isoStr;
  if (/[Zz]$|[+\-]\d{2}:?\d{2}$/.test(isoStr)) {
    const d = new Date(isoStr);
    if (!isNaN(d)) {
      const y  = d.getFullYear();
      const m  = String(d.getMonth() + 1).padStart(2, '0');
      const dd = String(d.getDate()).padStart(2, '0');
      return `${y}-${m}-${dd}`;
    }
  }
  return isoStr.slice(0, 10);
}

// ── Familiar wording („angelehnt an Google Calendar“) ──
// Times read like in common calendars: "Fr., 4. Dez., 10:00–11:00"; the year
// only when it is not this year. Repeat choices and their names follow the
// usual "Wiederholen" list. Pure helpers, shared by the calendar and chat cards.

export const WEEKDAY_NAMES = ['Sonntag', 'Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag'];
const _BYDAY = ['SU', 'MO', 'TU', 'WE', 'TH', 'FR', 'SA'];
const _ORDINALS = { 1: 'ersten', 2: 'zweiten', 3: 'dritten', 4: 'vierten', '-1': 'letzten' };
const _UNITS = { DAILY: ['Tag', 'Tage'], WEEKLY: ['Woche', 'Wochen'], MONTHLY: ['Monat', 'Monate'], YEARLY: ['Jahr', 'Jahre'] };

function _date(dateStr) {
  return new Date(String(dateStr).slice(0, 10) + 'T00:00:00');
}

/** "Fr., 4. Dez." – with the year when it is another year than `now`. */
export function formatDayShort(date, now = new Date()) {
  const options = { weekday: 'short', day: 'numeric', month: 'short' };
  if (date.getFullYear() !== now.getFullYear()) options.year = 'numeric';
  return new Intl.DateTimeFormat('de-DE', options).format(date);
}

/** "Freitag, 4. Dezember" – with the year when it is another year than `now`. */
export function formatDayLong(date, now = new Date()) {
  const options = { weekday: 'long', day: 'numeric', month: 'long' };
  if (date.getFullYear() !== now.getFullYear()) options.year = 'numeric';
  return new Intl.DateTimeFormat('de-DE', options).format(date);
}

export function formatClock(date) {
  return new Intl.DateTimeFormat('de-DE', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(date);
}

/**
 * One line for a start and end: "Fr., 4. Dez., 10:00–11:00", "Fr., 4. Dez., 22:00 – Sa., 5. Dez., 06:30",
 * all-day "Sa., 12. Dez." or "Mo., 21. Dez. – Mi., 23. Dez." (the given all-day end is exclusive).
 */
export function formatWhen(start, end, { allDay = false, now = new Date(), long = false } = {}) {
  const day = date => (long ? formatDayLong(date, now) : formatDayShort(date, now));
  if (allDay) {
    const last = end && new Date(end.getFullYear(), end.getMonth(), end.getDate() - 1);
    return last && last > start ? `${day(start)} – ${day(last)}` : day(start);
  }
  if (!end) return `${day(start)}, ${formatClock(start)}`;
  if (start.toDateString() === end.toDateString()) return `${day(start)}, ${formatClock(start)}–${formatClock(end)}`;
  return `${day(start)}, ${formatClock(start)} – ${day(end)}, ${formatClock(end)}`;
}

/** RRULE text → {FREQ, INTERVAL, BYDAY: [...], BYMONTHDAY, COUNT, UNTIL}. */
export function parseRrule(rule) {
  const parts = {};
  for (const part of String(rule || '').replace(/^RRULE:/i, '').split(';')) {
    const [key, value] = part.split('=');
    if (key && value) parts[key.trim().toUpperCase()] = value.trim().toUpperCase();
  }
  return {
    freq: parts.FREQ || '',
    interval: Math.max(1, parseInt(parts.INTERVAL || '1', 10) || 1),
    byday: parts.BYDAY ? parts.BYDAY.split(',').filter(Boolean) : [],
    bymonthday: parts.BYMONTHDAY || '',
    count: parts.COUNT ? parseInt(parts.COUNT, 10) || 0 : 0,
    until: parts.UNTIL || '',
  };
}

// 1..4 for the first to fourth weekday of the month, -1 for a fifth one ("letzten").
function _weekOfMonth(date) {
  const nth = Math.ceil(date.getDate() / 7);
  return nth >= 5 ? -1 : nth;
}

/** The usual repeat choices for a start date, in the familiar order. */
export function repeatChoices(dateStr) {
  const date = _date(dateStr);
  const dow = date.getDay();
  const nth = _weekOfMonth(date);
  const month = new Intl.DateTimeFormat('de-DE', { month: 'long' }).format(date);
  return [
    { value: '', label: 'Wiederholt sich nicht' },
    { value: 'FREQ=DAILY', label: 'Täglich' },
    { value: `FREQ=WEEKLY;BYDAY=${_BYDAY[dow]}`, label: `Wöchentlich am ${WEEKDAY_NAMES[dow]}` },
    { value: 'FREQ=MONTHLY', label: `Monatlich am ${date.getDate()}.` },
    { value: `FREQ=MONTHLY;BYDAY=${nth}${_BYDAY[dow]}`, label: `Monatlich am ${_ORDINALS[nth]} ${WEEKDAY_NAMES[dow]}` },
    { value: 'FREQ=YEARLY', label: `Jährlich am ${date.getDate()}. ${month}` },
    { value: 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR', label: 'Jeden Werktag (Montag bis Freitag)' },
  ];
}

function _sameRule(a, b, dateStr) {
  const x = parseRrule(a), y = parseRrule(b);
  const dow = _BYDAY[_date(dateStr).getDay()];
  const days = r => (r.freq === 'WEEKLY' && !r.byday.length ? [dow] : r.byday).slice().sort().join(',');
  return x.freq === y.freq && x.interval === y.interval && days(x) === days(y) &&
    x.bymonthday === y.bymonthday && x.count === y.count && x.until === y.until;
}

/** The preset a rule means for this start date ('' = none), or null when only "Benutzerdefiniert" fits. */
export function matchRepeatChoice(rule, dateStr) {
  if (!rule) return '';
  const found = repeatChoices(dateStr).find(choice => choice.value && _sameRule(choice.value, rule, dateStr));
  return found ? found.value : null;
}

function _untilDate(until) {
  const m = String(until || '').match(/^(\d{4})(\d{2})(\d{2})/);
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : null;
}

function _dayList(codes) {
  const names = codes.map(code => WEEKDAY_NAMES[_BYDAY.indexOf(code.replace(/^[-\d]+/, ''))]).filter(Boolean);
  if (names.length <= 1) return names.join('');
  return names.slice(0, -1).join(', ') + ' und ' + names.at(-1);
}

/** A rule in plain words, e.g. "Alle 2 Wochen am Montag und Mittwoch, bis 31. Dez.". */
export function describeRrule(rule, dateStr, now = new Date()) {
  if (!rule) return 'Wiederholt sich nicht';
  const r = parseRrule(rule);
  const unbounded = String(rule).replace(/;?(COUNT|UNTIL)=[^;]*/gi, '');
  const preset = repeatChoices(dateStr).find(choice => choice.value && _sameRule(choice.value, unbounded, dateStr));
  let text = preset?.label;
  if (!text) {
    const [one, many] = _UNITS[r.freq] || ['Mal', 'Mal'];
    const every = r.interval === 1
      ? { DAILY: 'Täglich', WEEKLY: 'Wöchentlich', MONTHLY: 'Monatlich', YEARLY: 'Jährlich' }[r.freq] || 'Regelmäßig'
      : `Alle ${r.interval} ${many || one}`;
    const date = _date(dateStr);
    const nthDay = r.byday.find(code => /^-?\d/.test(code));
    if (r.freq === 'WEEKLY') text = `${every} am ${_dayList(r.byday.length ? r.byday : [_BYDAY[date.getDay()]])}`;
    else if (r.freq === 'MONTHLY' && nthDay) text = `${every} am ${_ORDINALS[parseInt(nthDay, 10)] || ''} ${_dayList([nthDay])}`;
    else if (r.freq === 'MONTHLY') text = `${every} am ${r.bymonthday || date.getDate()}.`;
    else if (r.freq === 'YEARLY') text = `${every} am ${new Intl.DateTimeFormat('de-DE', { day: 'numeric', month: 'long' }).format(date)}`;
    else text = every;
  }
  if (r.count) text += `, ${r.count} Mal`;
  const until = _untilDate(r.until);
  if (until) text += `, bis ${formatDayShort(until, now).replace(/^\p{L}+\.,\s*/u, '')}`;
  return text;
}

/**
 * Build a rule from the "Benutzerdefiniert" fields: every `interval` `freq`, on `days`
 * (weekly), `monthly` 'day' | 'weekday', ending 'never' | 'until' (YYYY-MM-DD) | 'count'.
 */
export function buildRrule({ freq = 'WEEKLY', interval = 1, days = [], monthly = 'day', ends = 'never', until = '', count = 0 }, dateStr) {
  const date = _date(dateStr);
  const parts = [`FREQ=${freq}`];
  if (interval > 1) parts.push(`INTERVAL=${interval}`);
  if (freq === 'WEEKLY') {
    const order = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'];
    const chosen = order.filter(code => days.includes(code));
    parts.push(`BYDAY=${(chosen.length ? chosen : [_BYDAY[date.getDay()]]).join(',')}`);
  }
  if (freq === 'MONTHLY' && monthly === 'weekday') parts.push(`BYDAY=${_weekOfMonth(date)}${_BYDAY[date.getDay()]}`);
  if (ends === 'until' && /^\d{4}-\d{2}-\d{2}$/.test(until)) parts.push(`UNTIL=${until.replace(/-/g, '')}T235959`);
  if (ends === 'count' && count > 0) parts.push(`COUNT=${Math.min(999, Math.floor(count))}`);
  return parts.join(';');
}

// ── Own date and time fields (German, 24 hours, never AM/PM) ──

/** "Fr., 4. Dez. 2026" for "2026-12-04" – always with the year, as on the date button. */
export function formatDateField(dateStr) {
  const date = _date(dateStr);
  if (isNaN(date)) return '';
  return new Intl.DateTimeFormat('de-DE', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' }).format(date);
}

/**
 * A typed clock time as "HH:MM", or null: "9" → 09:00, "930" → 09:30, "14.30", "14:30 Uhr", "9 pm" → 21:00.
 */
export function parseClock(text) {
  const raw = String(text || '').trim().toLowerCase().replace(/\s*uhr$/, '').replace(/\s+/g, ' ');
  const m = raw.match(/^(\d{1,2})(?:[:.,]?(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$/);
  if (!m) return null;
  let hour = Number(m[1]);
  const minute = m[2] === undefined ? 0 : Number(m[2]);
  if (m[3]) {
    if (hour < 1 || hour > 12) return null;
    if (m[3].startsWith('p') && hour !== 12) hour += 12;
    if (m[3].startsWith('a') && hour === 12) hour = 0;
  }
  if (hour > 23 || minute > 59) return null;
  return `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`;
}

/** "30 Min.", "1 Std.", "1,5 Std.", "2 Std. 15 Min." for the end-time list. */
export function durationLabel(minutes) {
  if (minutes < 60) return `${minutes} Min.`;
  const hours = Math.floor(minutes / 60), rest = minutes % 60;
  if (!rest) return `${hours} Std.`;
  if (rest === 30) return `${hours},5 Std.`;
  return `${hours} Std. ${rest} Min.`;
}

/**
 * An own rule after the start date moved: weekly days move by the same number of weekdays,
 * "am ersten Freitag" becomes the new date's weekday in its week of the month; other rules stay.
 */
export function moveRrule(rule, fromDs, toDs) {
  if (!rule || !fromDs || !toDs || fromDs === toDs) return rule;
  const from = _date(fromDs), to = _date(toDs);
  const shift = to.getDay() - from.getDay();
  const r = parseRrule(rule);
  return String(rule).split(';').map(part => {
    const [key, value] = part.split('=');
    if ((key || '').toUpperCase() !== 'BYDAY' || !value) return part;
    if (r.freq === 'WEEKLY') {
      const order = ['MO', 'TU', 'WE', 'TH', 'FR', 'SA', 'SU'];
      const days = value.toUpperCase().split(',').map(code => _BYDAY[(_BYDAY.indexOf(code) + shift + 7) % 7]);
      return 'BYDAY=' + order.filter(code => days.includes(code)).join(',');
    }
    if (r.freq === 'MONTHLY' && /^-?\d/.test(value)) return `BYDAY=${_weekOfMonth(to)}${_BYDAY[to.getDay()]}`;
    return part;
  }).join(';');
}

/**
 * After a series was put back, older "Rückgängig" entries for it (or for the part split off and now
 * removed) are void: the series changed again, so they could only answer "Inzwischen geändert".
 * Removes them from the stack in place; entries of other changes stay.
 */
export function dropSeriesUndos(stack, ...uids) {
  const gone = uids.filter(Boolean);
  for (let i = stack.length - 1; i >= 0; i--) {
    if (gone.includes(stack[i].series)) stack.splice(i, 1);
  }
  return stack;
}

// Gleichzeitige Termine nebeneinander: je Gruppe sich überlappender Blöcke so viele Spalten wie nötig.
// items: [{start, end}]; zurück kommt in gleicher Reihenfolge {column, columns}.
export function overlapColumns(items) {
  const places = items.map(() => ({column: 0, columns: 1}));
  const order = items.map((_, index) => index)
    .sort((a, b) => items[a].start - items[b].start || items[b].end - items[a].end);
  let group = [], ends = [], groupEnd = -Infinity;
  const close = () => { for (const index of group) places[index].columns = ends.length; group = []; ends = []; };
  for (const index of order) {
    const {start, end} = items[index];
    if (start >= groupEnd) close();
    let column = ends.findIndex(busy => busy <= start);
    if (column < 0) column = ends.length;
    ends[column] = end;
    places[index].column = column;
    group.push(index);
    groupEnd = Math.max(groupEnd, end);
  }
  close();
  return places;
}
