// Automationen: the words, addresses and small helpers every part of myaiAutomations*.js shares.

export const API = '/api/myai/assistant/schedules';
export const DAYS = [['mo', 'Mo', 'Montag'], ['di', 'Di', 'Dienstag'], ['mi', 'Mi', 'Mittwoch'], ['do', 'Do', 'Donnerstag'],
  ['fr', 'Fr', 'Freitag'], ['sa', 'Sa', 'Samstag'], ['so', 'So', 'Sonntag']];
export const WORKDAYS = ['mo', 'di', 'mi', 'do', 'fr'];
export const HOURS = [1, 2, 3, 4, 6, 8, 12];
// Every month without a fixed day (myai/schedules.py MONTH_RULES).
export const MONTH_RULES = {last: 'am letzten Tag', first_workday: 'am ersten Arbeitstag', last_workday: 'am letzten Arbeitstag'};
export const TASK = 'task';
export const REPLY = 'reply_check';
export const ANDROID = /\bMyAIAndroid\b/.test(navigator.userAgent);
export const PAUSE = '/api/myai/assistant/automations/pause';
export const CHECKS = '/api/myai/extensions/runs';
// AU4 (Laien-Durchklicken 3): after pausing one card says what that means.
export const PAUSED_NOTE = 'Angehalten – läuft nicht mehr und kostet nichts.';
export const RUNS_NOTE = 'Läuft wieder.';
export const FREE_REPLY = 'Kostenlos: Nachfassen sieht nur ins Postfach und fragt kein Modell.';

// Arbeitsweisen are stored by their slug (seiten-beobachten); people see the title (Seiten beobachten).
export const skillTitles = new Map();
export const skillTitle = name => skillTitles.get(name) || name;

export function when(value) {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime()) ? date.toLocaleString('de-DE', {dateStyle: 'short', timeStyle: 'short'}) : '';
}

export function isoDay(offset) {
  const day = new Date();
  day.setDate(day.getDate() + offset);
  return [day.getFullYear(), String(day.getMonth() + 1).padStart(2, '0'), String(day.getDate()).padStart(2, '0')].join('-');
}

export function germanDate(iso) {
  const [year, month, day] = String(iso || '').split('-');
  return day ? `${day}.${month}.${year}` : '';
}

export function list(items) {
  return items.length < 2 ? items.join('') : `${items.slice(0, -1).join(', ')} und ${items.at(-1)}`;
}

export async function detail(response) {
  const body = await response.json().catch(() => ({}));
  const value = body.detail;
  return typeof value === 'string' ? value : Array.isArray(value) ? 'Bitte die Angaben prüfen.' : 'Das ging nicht.';
}

export function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

export function workdays(weekdays) {
  return (weekdays || []).length === 5 && WORKDAYS.every(day => weekdays.includes(day));
}

export function options(select, entries, chosen) {
  select.replaceChildren(...entries.map(([value, label]) => new Option(label, value, false, value === chosen)));
  if (chosen && !entries.some(([value]) => value === chosen)) {
    select.append(new Option('Nicht mehr vorhanden – bitte neu wählen', chosen, false, true));
  }
}
