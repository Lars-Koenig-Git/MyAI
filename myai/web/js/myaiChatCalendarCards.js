import {_ds, formatWhen} from './calendar/utils.js?v=20261222v20';
import {mountWeekStrip} from './myaiMiniCalendar.js?v=20261205v7';

// Calendar tool results are already owner-scoped by the assistant backend.
// Render their bounded display rows as text; only the explicit review action
// may open the existing external-calendar preview flow.

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null && text !== '') node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

function button(text, callback) {
  const node = element('button', text);
  node.type = 'button';
  node.addEventListener('click', callback);
  return node;
}

// One row per event: a later state replaces an earlier one, but a merely found
// row never hides the change („Aktualisiert“, „Erstellt“) that carries „Rückgängig“.
function rowsFrom(toolEvents) {
  const rows = [];
  const byEvent = new Map();
  const seen = new Set();
  for (const event of Array.isArray(toolEvents) ? toolEvents : []) {
    const cards = event?.chat_cards;
    if (cards?.kind !== 'calendar' || !Array.isArray(cards.rows)) continue;
    for (const row of cards.rows) {
      if (!row || typeof row !== 'object') continue;
      if (row.uid && !row.review) {
        const index = byEvent.get(row.uid);
        if (index === undefined) { byEvent.set(row.uid, rows.length); rows.push(row); }
        else if (row.status !== 'found' || rows[index].status === 'found') rows[index] = row;
        continue;
      }
      const key = [row.uid || '', row.action || '', row.dtstart || '', row.summary || ''].join('\u0000');
      if (seen.has(key)) continue;
      seen.add(key);
      rows.push(row);
    }
  }
  return rows.slice(0, 8);
}

// A calendar time as a Date: with zone as that instant, a local time ("2026-12-03T17:00:00")
// and an all-day date as written, never shifted by the browser's zone.
function parseTime(value, allDay) {
  const raw = String(value || '').trim();
  const local = raw.match(/^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::\d{2}(?:\.\d+)?)?)?$/);
  if (local) {
    const [, year, month, day, hour = '0', minute = '0'] = local;
    return {date: new Date(Number(year), Number(month) - 1, Number(day), Number(hour), Number(minute)),
      dateOnly: allDay || local[4] === undefined};
  }
  if (allDay || !/[zZ]|[+-]\d{2}:?\d{2}$/.test(raw)) return null;
  const date = new Date(raw);
  return Number.isNaN(date.valueOf()) ? null : {date, dateOnly: false};
}

// As common calendars show it: "Fr., 4. Dez., 10:00–11:00"; another year adds the year,
// another end day its own date.
function timeLabel(row) {
  const start = parseTime(row.dtstart, row.all_day);
  const end = parseTime(row.dtend, row.all_day);
  if (!start) return [row.dtstart, row.dtend].map(value => String(value || '').trim()).filter(Boolean).join(' – ');
  return formatWhen(start.date, end?.date, {allDay: start.dateOnly});
}

function statusLabel(row) {
  const action = String(row.action || '').trim();
  const status = String(row.status || '').trim();
  const labels = {
    create: 'Erstellt', reuse: 'Bereits vorhanden', update: 'Aktualisiert', delete: 'Gelöscht',
    created: 'Erstellt', updated: 'Aktualisiert', deleted: 'Gelöscht',
    'already exists': 'Bereits vorhanden', 'pending approval': 'Wartet auf Freigabe',
  };
  if (status.toLowerCase() === 'found') return '';
  return labels[status.toLowerCase()] || labels[action] || status;
}

// O1 3b: ⋯ eines Termins mit „Dem Projekt zuordnen …“ / „Aus dem Projekt nehmen“ (wie im Kalender).
function projectMenu(uid) {
  const more = button('⋯', async () => {
    const [{PROJECT_QUESTION, projectChoices}, {choiceMenu}] = await Promise.all([
      import('./myaiEventProject.js?v=20261223v51'), import('./myaiDownload.js?v=20261223v51')]);
    const choices = await projectChoices(uid, {pick: rows => choiceMenu(more, rows, {label: 'Projekt wählen', title: PROJECT_QUESTION})});
    if (choices.length) choiceMenu(more, choices, {label: 'Termin'});
  });
  more.className = 'myai-chat-card-more';
  more.setAttribute('aria-label', 'Mehr zu diesem Termin');
  more.setAttribute('aria-haspopup', 'menu');
  more.title = 'Mehr';
  return more;
}

function renderReview(reviewId, controls, status, isActive) {
  const labels = {accepted:'Im Kalender gespeichert.', cancelled:'Abgebrochen.', executing:'Wird gespeichert …',
    failed:'Der Kalender hat den Termin abgelehnt.', conflict:'Die Freigabe oder der Termin wurde geändert.',
    unknown:'Ausgang unklar. Bitte prüfe den Kalender.'};
  function apply(preview) {
    if (!isActive()) return;
    status.textContent = labels[preview.status] || 'Wartet auf Bestätigung';
    reviewButton.hidden = preview.status !== 'pending';
    reviewButton.disabled = false;
  }
  const reviewButton = button('Terminvorschau prüfen', async () => {
    if (!isActive()) return;
    reviewButton.disabled = true;
    try {
      const module = await import('./myaiCalendarWrite.js?v=20261222v15');
      if (isActive()) apply(await module.showCalendarWritePreview(reviewId, {isActive}));
    } catch (error) {
      if (isActive()) {
        status.textContent = error.message;
        reviewButton.disabled = false;
      }
    }
  });
  controls.append(reviewButton);
  if (isActive()) void import('./myaiCalendarWrite.js?v=20261222v15')
    .then(module => module.getCalendarWritePreview(reviewId)).then(apply)
    .catch(error => { if (isActive()) status.textContent = error.message; });
}

/**
 * Mount native calendar previews for tool events in one assistant turn.
 * Returns true when a card was mounted, otherwise false.
 */
// Funktionsprüfung 3.12.: under a short answer stood up to eight found events. Three are shown; the others
// open with „N weitere anzeigen“. A changed row (created, moved, deleted) is always shown: it carries „Rückgängig“.
const FOUND_SHOWN = 3;

export function mountCalendarCards(wrap, toolEvents, {isActive = () => true} = {}) {
  const rows = rowsFrom(toolEvents);
  if (!wrap || !rows.length) return false;

  const card = element('section', '', 'myai-chat-card myai-mini myai-mini-calendar');
  const list = element('ul', '', 'myai-chat-card-list');
  const head = element('div', '', 'myai-mini-head');
  head.append(element('h3', rows.length === 1 ? 'Kalendertermin' : 'Kalendertermine'));
  card.append(head, list);
  wrap.append(card);

  const later = [];
  let foundShown = 0;
  for (const row of rows) {
    const item = element('li', '', 'myai-chat-card-item');
    if (row.status === 'found' && ++foundShown > FOUND_SHOWN) { item.hidden = true; later.push(item); }
    // U5 B: „Rückgängig“ sits in the row of the change, never in one that only shows a found event.
    if (row.uid && !row.review && row.status !== 'found') item.setAttribute('data-myai-item', String(row.uid));
    const title = element('strong', row.summary || 'Kalendertermin', 'myai-chat-card-title');
    const metaParts = [timeLabel(row), row.calendar === 'Personal' ? 'Privat' : row.calendar, row.location].filter(value => String(value || '').trim());
    const meta = element('p', metaParts.join(' · '), 'myai-chat-card-meta');
    const description = row.description ? element('p', row.description, 'myai-chat-card-meta') : null;
    const controls = element('div', '', 'myai-chat-card-actions');
    const status = element('span', statusLabel(row), 'myai-chat-card-meta');
    status.setAttribute('role', 'status');

    if (row.uid && !row.review) {
      const link = element('a', 'Im Kalender öffnen');
      link.setAttribute('href', '#event-' + String(row.uid));
      controls.append(link);
      // Ein gelöschter Termin lässt sich keinem Projekt mehr zuordnen.
      if (!/^delete/.test(String(row.action || '')) && String(row.status || '') !== 'deleted') controls.append(projectMenu(row.uid));
    }
    if (typeof row.review?.id === 'string' && /^[0-9a-f]{32}$/.test(row.review.id)) {
      renderReview(row.review.id, controls, status, isActive);
    }
    item.append(title, meta);
    if (description) item.append(description);
    if (controls.children?.length) item.append(controls);
    // A found event needs no „Gefunden“ (O1, CH6); a change or a pending review says what happened.
    if (status.textContent || row.review) item.append(status);
    list.append(item);
  }
  if (later.length) {
    const more = button(`${later.length} weitere anzeigen`, () => {
      const open = later[0].hidden;
      for (const item of later) item.hidden = !open;
      more.textContent = open ? 'Weniger anzeigen' : `${later.length} weitere anzeigen`;
      more.setAttribute('aria-expanded', String(open));
    });
    more.setAttribute('aria-expanded', 'false');
    card.append(more);
  }
  // AF2: under the rows the week around the first appointment, live from the calendar (a day to tap, „Vergrößern“).
  const anchor = rows.map(row => parseTime(row.dtstart, row.all_day)?.date).find(Boolean);
  if (anchor) mountWeekStrip(card, _ds(anchor), {isActive, head});
  return true;
}

export default {mountCalendarCards};
