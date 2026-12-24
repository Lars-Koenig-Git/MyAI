// Kleiner Wochenstreifen im Chat (AF2): unter den Terminkarten steht die Woche um den betroffenen Termin, live aus dem
// Kalender. Ein Tag antippen zeigt seine Termine, ein Termin antippen klappt seine Einzelheiten auf. „Vergrößern“ öffnet
// den Kalender als Reiter mit derselben Woche. Alles Gezeigte wird als Text eingesetzt.

import { WEEKDAYS, _ds, _localDateOf, formatClock, formatDayLong, formatDayShort } from './calendar/utils.js?v=20261222v20';
import { enlargeButton, registerMini } from './myaiMiniLive.js?v=20261205v7';

const DAY = /^\d{4}-\d{2}-\d{2}$/;
const MAX_DOTS = 3;

function dateOf(day) { return new Date(`${day}T00:00:00`); }

// Die sieben Tage (Montag bis Sonntag) um ein Datum.
export function weekDays(day) {
  const date = DAY.test(day || '') ? dateOf(day) : new Date();
  date.setDate(date.getDate() - ((date.getDay() + 6) % 7));
  return Array.from({length: 7}, (_, index) => {
    const next = new Date(date.getFullYear(), date.getMonth(), date.getDate() + index);
    return _ds(next);
  });
}

// Die Tage, an denen ein Termin stattfindet (ein ganztägiger Termin endet am Vortag seines Endes).
export function eventDayKeys(event) {
  const first = event.all_day ? String(event.dtstart).slice(0, 10) : _localDateOf(event.dtstart);
  let last = event.all_day ? _ds(new Date(dateOf(String(event.dtend).slice(0, 10)).getTime() - 86400000)) : _localDateOf(event.dtend || event.dtstart);
  if (!DAY.test(first)) return [];
  if (!DAY.test(last) || last < first) last = first;
  const days = [];
  for (let cursor = first; cursor <= last && days.length < 14;) {
    days.push(cursor);
    const next = dateOf(cursor);
    next.setDate(next.getDate() + 1);
    cursor = _ds(next);
  }
  return days;
}

export function eventsOnDay(events, day) {
  return (Array.isArray(events) ? events : []).filter(event => event && eventDayKeys(event).includes(day))
    .sort((a, b) => (b.all_day === true) - (a.all_day === true) || String(a.dtstart).localeCompare(String(b.dtstart)));
}

function timeText(event) {
  if (event.all_day) return 'Ganztägig';
  const start = new Date(event.dtstart);
  const end = event.dtend ? new Date(event.dtend) : null;
  if (Number.isNaN(start.getTime())) return '';
  return end && !Number.isNaN(end.getTime()) && end > start ? `${formatClock(start)}–${formatClock(end)}` : formatClock(start);
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

async function readEvents(days) {
  const next = dateOf(days[6]);
  next.setDate(next.getDate() + 1);
  const params = new URLSearchParams({start: days[0], end: _ds(next)});
  const response = await fetch(`/api/calendar/events?${params}`, {credentials: 'same-origin', cache: 'no-store'});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Der Kalender ließ sich nicht laden.');
  return Array.isArray(data.events) ? data.events : [];
}

// anchor: der Tag des Termins, um den es im Chat geht.
export function mountWeekStrip(card, anchor, {isActive = () => true, head = null} = {}) {
  const days = weekDays(anchor);
  const today = _ds(new Date());
  const root = element('div', '', 'myai-mini-week');
  root.dataset.miniApp = 'calendar';
  const bar = element('div', '', 'myai-mini-weekbar');
  bar.setAttribute('role', 'group');
  bar.setAttribute('aria-label', `Woche ab ${formatDayShort(dateOf(days[0]))}`);
  const list = element('ul', '', 'myai-mini-events');
  const status = element('p', 'Woche wird geladen …', 'myai-chat-card-meta');
  status.setAttribute('role', 'status');
  root.append(bar, status, list);
  card.append(root);

  let events = [];
  let selected = DAY.test(anchor || '') && days.includes(anchor) ? anchor : (days.includes(today) ? today : days[0]);
  const live = () => isActive() && root.isConnected;

  head?.append(enlargeButton('calendar', () => ({view: 'week', date: selected, day: selected}), {
    isActive, offerLabel: () => `Woche ab ${formatDayShort(dateOf(days[0]))} zeigen`,
  }));

  function drawBar() {
    bar.replaceChildren(...days.map((day, index) => {
      const button = element('button', '', 'myai-mini-day');
      button.type = 'button';
      const own = eventsOnDay(events, day);
      if (day === today) button.classList.add('is-today');
      if (day === anchor) button.classList.add('is-anchor');
      if (day === selected) button.classList.add('is-selected');
      button.setAttribute('aria-pressed', String(day === selected));
      button.setAttribute('aria-label', `${formatDayLong(dateOf(day))}, ${own.length ? `${own.length} Termin${own.length === 1 ? '' : 'e'}` : 'keine Termine'}`);
      const dots = element('span', '', 'myai-mini-dots');
      for (const event of own.slice(0, MAX_DOTS)) {
        const dot = element('i');
        if (/^#[0-9a-f]{3,8}$/i.test(event.color || '')) dot.style.background = event.color;
        dots.append(dot);
      }
      if (own.length > MAX_DOTS) dots.append(element('b', '+'));
      button.append(element('span', WEEKDAYS[index], 'myai-mini-wd'), element('span', String(dateOf(day).getDate()), 'myai-mini-dn'), dots);
      button.addEventListener('click', () => {
        if (!live()) return;
        selected = day;
        drawBar();
        drawList();
      });
      return button;
    }));
  }

  function drawList() {
    const own = eventsOnDay(events, selected);
    if (!own.length) {
      list.replaceChildren(element('li', `${formatDayLong(dateOf(selected))}: keine Termine.`, 'myai-chat-card-meta'));
      return;
    }
    list.replaceChildren(...own.map(event => {
      const item = element('li', '', 'myai-mini-event');
      const line = element('button', '', 'myai-mini-event-line');
      line.type = 'button';
      line.setAttribute('aria-expanded', 'false');
      const dot = element('i', '', 'myai-mini-dot');
      if (/^#[0-9a-f]{3,8}$/i.test(event.color || '')) dot.style.background = event.color;
      line.append(dot, element('span', timeText(event), 'myai-mini-time'), element('strong', event.summary || 'Termin'));
      const details = element('div', '', 'myai-mini-event-details');
      details.hidden = true;
      for (const text of [event.location, event.description, event.calendar === 'Personal' ? 'Privat' : event.calendar]) {
        if (text) details.append(element('p', String(text).slice(0, 400), 'myai-chat-card-meta'));
      }
      if (!details.children.length) details.append(element('p', 'Keine weiteren Angaben.', 'myai-chat-card-meta'));
      line.addEventListener('click', () => {
        if (!live()) return;
        details.hidden = !details.hidden;
        line.setAttribute('aria-expanded', String(!details.hidden));
      });
      item.append(line, details);
      return item;
    }));
  }

  async function load() {
    if (!live()) return;
    try {
      events = await readEvents(days);
      if (!live()) return;
      status.textContent = '';
    } catch (error) {
      if (live()) status.textContent = error.message;
      return;
    }
    drawBar();
    drawList();
  }

  drawBar();
  registerMini(root, load, 'calendar');
  void load();
}
