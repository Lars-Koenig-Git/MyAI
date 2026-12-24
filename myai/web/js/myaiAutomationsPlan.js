// Automationen: the plan of a new automation (steps, templates, presets) and the plain sentences that describe a
// plan and its model, the same in the editor and on its card.
import { about } from './myaiCosts.js?v=20261223v51';
import { modelDisplayName } from './myaiModelName.js?v=20261210v11';
import { datesLabel, nextDates } from './myaiAutomationState.js?v=20261222v1';
import {
  DAYS, MONTH_RULES, REPLY, TASK, WORKDAYS, germanDate, list, skillTitle, workdays,
} from './myaiAutomationsBasics.js?v=20261223v51';

export const STEPS = {
  [TASK]: [['what', 'Was'], ['sources', 'Wo nachsehen'], ['result', 'Ergebnis'], ['when', 'Wann'], ['deliver', 'Mitteilung']],
  [REPLY]: [['what', 'Was'], ['when', 'Bis wann']],
};

export const TEMPLATES = [
  {key: 'research', icon: '◎', title: 'Auf dem Laufenden bleiben', text: 'Sucht regelmäßig Neues zu einem Thema und fasst es kurz zusammen.'},
  {key: 'watch', icon: '◉', title: 'Eine Webseite beobachten', text: 'Schaut auf einer Seite nach Änderungen, z. B. bei Preisen oder Terminen.'},
  {key: 'inbox', icon: '✉', title: 'Postfach zusammenfassen', text: 'Fasst an Werktagen morgens die wichtigen neuen Mails zusammen.'},
  {key: 'briefing', icon: '☀', title: 'Morgenbriefing', text: 'Morgens oder am Vorabend: Termine, Aufgaben, offene Mails und worauf du wartest.'},
  {key: 'reply', icon: '↩', title: 'An Antwort erinnern', text: 'Sagt Bescheid, wenn bis zu einem Tag keine Antwort auf eine Mail kam.'},
  {key: 'mail', icon: '⇢', title: 'Wenn eine Mail kommt', text: 'Für Mails von einer Adresse einen Entwurf oder eine Aufgabe vorbereiten.'},
  {key: 'away', icon: '✈', title: 'Abwesenheit', text: 'Beantwortet neue Mails selbst mit deinem Text, solange du weg bist.'},
  {key: 'skill', icon: '★', title: 'Arbeitsweise regelmäßig ausführen', text: 'Eine Arbeitsweise läuft zu festen Zeiten.'},
  {key: 'custom', icon: '✎', title: 'Eigene Aufgabe', text: 'Alles selbst einstellen, Schritt für Schritt.'},
];

export const PRESETS = {
  research: {
    kind: TASK, repeat: 'weekly', weekdays: ['mo'], time: '08:00', research: 'web', style: 'short', only_new: true, notify: 'new',
    label: 'Worüber willst du auf dem Laufenden bleiben?', placeholder: 'z. B. Neues zu E-Autos in Deutschland',
  },
  watch: {
    kind: TASK, repeat: 'daily', time: '09:00', research: 'web', scope: 'sites', style: 'short', only_new: true, notify: 'new',
    request: 'Was hat sich auf der Seite geändert? Nenne nur die Änderungen.',
    label: 'Worauf soll {name} auf der Seite achten?', placeholder: 'z. B. Ist der Preis unter 300 € gefallen?',
    hint: 'Die Seite gibst du im nächsten Schritt an.',
  },
  inbox: {
    kind: TASK, title: 'Postfach am Morgen', repeat: 'weekly', weekdays: WORKDAYS, time: '07:30', research: 'off',
    sources: ['mail'], style: 'short', only_new: true,
    request: 'Fasse die wichtigen neuen Mails seit dem letzten Mal zusammen. Was sollte ich beantworten?',
  },
  reply: {kind: REPLY, repeat: 'once', time: '09:00'},
  custom: {kind: TASK, repeat: 'daily', time: '08:00', research: 'web'},
  skill: {kind: TASK, repeat: 'daily', time: '08:00', research: 'web', skill: ''},
};

// B20: „Auf Änderungen achten“ at a document, a project, a mail or a page (window event myai:watch-item). The form opens
// filled in like a template; nothing is saved or started before the person's own click. Only a title, a wish and
// web addresses come along, never the text of a mail or a document. null for a kind it does not know.
const WATCHED = {
  document: {sources: ['documents'], what: 'im Dokument'},
  project: {sources: ['documents', 'calendar'], what: 'im Projekt'},
  mail: {sources: ['mail'], what: 'zur Mail'},
  site: {sources: [], what: 'auf der Seite'},
};
export function watchPlan(detail) {
  const watched = WATCHED[detail?.kind];
  if (!watched || !Object.hasOwn(WATCHED, detail.kind)) return null;
  const line = (value, limit) => (typeof value === 'string' ? value.replace(/[\s„“"]+/g, ' ').trim().slice(0, limit) : '');
  const title = line(detail.title, 100);
  const wish = typeof detail.instruction === 'string' ? detail.instruction.trim().slice(0, 2000) : '';
  const sites = (Array.isArray(detail.sites) ? detail.sites : []).filter(site => typeof site === 'string')
    .map(site => site.trim()).filter(site => /^(?:https?:\/\/)?[^\s/]+\.[^\s/]{2,}\S*$/i.test(site)).slice(0, 10);
  if (detail.kind === 'site' && !sites.length) return null;
  const mail = detail.kind === 'mail' && typeof detail.mailbox_id === 'string' ? detail.mailbox_id.slice(0, 80) : '';
  return {
    kind: TASK, repeat: 'daily', time: '08:00', style: 'short', only_new: true, notify: 'new',
    title: title ? `„${title}“ prüfen`.slice(0, 120) : '',
    request: `Was ist ${watched.what}${title ? ` „${title}“` : ''} neu oder hat sich geändert? Nenne nur Neues.`,
    instruction: wish, sources: watched.sources, research: sites.length ? 'web' : 'off', sites,
    ...(sites.length ? {scope: 'sites'} : {}), ...(mail ? {mailbox_id: mail} : {}),
  };
}

// AB4 (e): an automation reads and sums up, it never sends a mail by itself. A task that asks it to answer,
// send or forward mail hears so before it is saved; a few plain words, no model.
const SEND_ORDER = /\b(?:beantworte|antworte|sende|versende|schick|schicke|verschicke)\b|\bleite\b.*\bweiter\b/i;
const SEND_BY_ITSELF = /\b(?:automatisch|selbst|selbstständig|selbständig|für mich|in meinem namen)\b.*(?:antwort|send|schick|weiterleit)/i;
const REASON = /,?\s*\b(?:dass|weil|da|denn|solange|während)\b.*$/i;
export function promisesSending(text) {
  const value = String(text || '');
  if (!/mail|nachricht|absender|postfach/i.test(value)) return false;
  // „…, dass ich im Urlaub bin“ says what to write, not to whom: only the main clause decides whether it is meant
  // for oneself („schick mir …“).
  return value.split(/[.!?\n]+/).some(part => (SEND_ORDER.test(part) || SEND_BY_ITSELF.test(part))
    && !/\b(?:mir|ich|uns)\b/i.test(part.replace(REASON, '')));
}

// The plain sentence for a plan, the same in the editor and on its card. personal: what of the person goes along with
// every run besides the chosen places (myai/automation_sources.py personal).
export function sentence(plan, name, personal = []) {
  const at = plan.time || '08:00';
  if (plan.kind === REPLY) {
    // Only with a chosen mail can MyAI tell the answer from any other mail of that address.
    const awaited = plan.mail?.subject ? `ob ${plan.sender} auf „${plan.mail.subject}“ geantwortet hat`
      : `ob eine Mail von ${plan.sender || '…'} da ist`;
    const where = plan.mailbox_label ? ` im Postfach „${plan.mailbox_label}“` : '';
    return `Am ${germanDate(plan.date) || '…'} um ${at} prüft ${name}${where}, ${awaited}. `
      + `Nur wenn nicht, sagt ${name} dir Bescheid.`;
  }
  const days = (plan.weekdays || []).map(value => DAYS.find(([key]) => key === value));
  let whenText;
  if (plan.repeat === 'once') whenText = `Am ${germanDate(plan.date) || '…'} um ${at}`;
  else if (plan.repeat === 'daily') whenText = `Jeden Tag um ${at}`;
  else if (plan.repeat === 'weekly') whenText = workdays(plan.weekdays) ? `Werktags um ${at}` : `Jeden ${list(days.map(day => day[2]))} um ${at}`;
  else if (plan.repeat === 'monthly') whenText = `Jeden Monat ${MONTH_RULES[plan.month_rule] || `am ${plan.month_day || 1}.`} um ${at}`;
  else {
    const every = Number(plan.every_hours) === 1 ? 'Jede Stunde' : `Alle ${plan.every_hours || 2} Stunden`;
    const on = !days.length ? '' : workdays(plan.weekdays) ? ', werktags' : ` (${days.map(day => day[1]).join(', ')})`;
    whenText = `${every} von ${at} bis ${plan.end_time || '23:59'}${on}`;
  }
  const look = [];
  const sites = plan.sites || [];
  if (plan.research !== 'off') {
    look.push(sites.length ? `sieht auf ${list(sites.map(site => site.replace(/^https?:\/\//, '')))} nach`
      : plan.research === 'deep' ? 'recherchiert gründlich im Web' : 'sucht im Web');
  }
  const mails = plan.mailbox_label ? `deine Mails im Postfach „${plan.mailbox_label}“` : 'deine Mails';
  const own = {mail: mails, documents: 'deine Dokumente und Notizen', calendar: 'deinen Kalender mit Aufgaben'};
  const sources = (plan.sources || []).map(source => own[source]).filter(Boolean);
  if (sources.length) look.push(`liest ${list(sources)}`);
  if (plan.skill) look.push(`nutzt die Arbeitsweise „${skillTitle(plan.skill)}“`);
  if (!look.length) look.push('antwortet aus eigenem Wissen');
  const shape = {
    short: 'fasst das Ergebnis in 3 bis 5 Stichpunkten zusammen',
    detailed: 'schreibt einen ausführlichen Bericht',
    headlines: 'nennt nur die Überschriften',
    table: 'stellt das Ergebnis als Tabelle dar',
  }[plan.style] || 'fasst das Ergebnis zusammen';
  const title = plan.title ? `„${plan.title}“` : 'dieser Automation';
  const output = {
    replace: `hält das Dokument ${title} aktuell`,
    append: `sammelt es mit Datum im Dokument ${title}`,
  }[plan.output] || 'schreibt es in einen eigenen Chat';
  const notice = {
    new: 'Du bekommst nur eine Mitteilung, wenn es etwas Neues gibt.',
    important: `Du bekommst nur eine Mitteilung, wenn etwas Wichtiges dabei ist${plan.important ? ` (${plan.important})` : ''}.`,
    never: 'Ohne Mitteilung: du schaust selbst nach.',
  }[plan.notify] || 'Du bekommst bei jedem Ergebnis eine Mitteilung.';
  // B17: a run looks back to the one before, so the days in between are never left out.
  const gaps = plan.repeat === 'weekly' && days.length < 7;
  const back = !gaps ? '' : workdays(plan.weekdays) ? ' Montags schaut es bis Freitag zurück.' : ' Jeder Lauf schaut bis zum vorigen zurück.';
  const fresh = plan.only_new || plan.notify === 'new' ? ' (nur was seit dem letzten Mal neu ist)' : '';
  // Thorough research gets only the request.
  const known = personal.length && plan.research !== 'deep' ? ` ${name} nutzt dabei auch ${list(personal)}.` : '';
  return `${whenText}: ${name} ${list(look)}, ${shape}${fresh} und ${output}.${back}${known} ${notice}`;
}

// The model a run really uses, after the choice, the research model and the personality's own model.
// Without one it stays quiet: what is missing is named with everything else that is (problems).
const modelName = model => [model.label, modelDisplayName(model.model)].filter(Boolean).join(' · ');
export function modelLine(model) {
  return !model || model.error ? '' : `Läuft mit ${modelName(model)}.`;
}

// How often it runs in a month; before its first counted answer also that nothing was spent so far.
export function monthLine(item) {
  if (item.kind === REPLY || !item.month_runs) return '';
  const often = item.month_runs === 1 ? 'Läuft einmal im Monat' : `Läuft etwa ${item.month_runs}-mal im Monat`;
  return `${often}${item.cost_month?.answers ? '.' : ', bisher diesen Monat ohne Kosten.'}`;
}

// The month of a plan as rows of the check: how often and for how much, and what it has cost so far.
function monthRows({runs, free, least, most, spent}) {
  const often = runs === 1 ? 'einmal' : runs ? `etwa ${runs}-mal` : '';
  const range = least === 0 && most > 0 ? `von nichts bis ${about(most)}` : about(most);
  const price = free ? 'kostenlos' : typeof most !== 'number' ? 'Kosten vorher nicht bekannt'
    : most > 0 ? `${often && runs > 1 ? 'zusammen ' : ''}${range} (Schätzung)` : 'kostenlos';
  const rows = [[often ? 'Im Monat' : 'Kosten', [often, price].filter(Boolean).join(', ')]];
  if (spent?.answers) {
    const unknown = Math.min(spent.unknown || 0, spent.answers);
    const missing = 'Anbieter nennt keinen Preis';
    rows.push(['Bisher diesen Monat', unknown === spent.answers ? missing
      : (spent.usd > 0 ? about(spent.usd) : 'kostenlos') + (unknown ? `; bei ${unknown} von ${spent.answers} Anfragen: ${missing}` : '')]);
  }
  return rows;
}

// A saved automation as the form sends it, for a change with one click.
const FIELDS = ['title', 'kind', 'request', 'repeat', 'weekdays', 'date', 'time', 'timezone', 'provider', 'persona', 'instruction',
  'research', 'skill', 'sources', 'sites', 'style', 'only_new', 'notify', 'important', 'output', 'every_hours', 'end_time',
  'month_day', 'month_rule', 'mailbox_id'];
// With its document and, for Nachfassen, the address and the mail it waits for: an undo brings back all of it.
export const planOf = item => ({
  ...Object.fromEntries(FIELDS.map(key => [key, item[key]])),
  document: item.output && item.output !== 'chat' ? item.document_id || 'new' : '',
  ...(item.kind === REPLY ? {sender: item.sender || '', mail_account: item.mail?.account || '', mail_id: item.mail?.id || ''} : {}),
});

// „Kürzer fassen“ and „Weniger häufig“ where they change something: {label, said, plan}.
export function suggestions(item) {
  if (item.kind !== TASK || item.done) return [];
  const plan = planOf(item);
  const found = [];
  if (!['short', 'headlines'].includes(item.style)) {
    found.push({label: 'Kürzer fassen', said: 'Ab jetzt kurz: 3 bis 5 Stichpunkte.', plan: {...plan, style: 'short'}});
  }
  const rarer = values => ({...plan, every_hours: 0, end_time: '', ...values});
  if (item.repeat === 'hourly') {
    const days = item.weekdays.length ? {repeat: 'weekly'} : {repeat: 'daily'};
    found.push({label: 'Weniger häufig: einmal am Tag', said: `Läuft ab jetzt einmal am Tag um ${item.time}.`, plan: rarer(days)});
  } else if (item.repeat === 'daily' || (item.repeat === 'weekly' && item.weekdays.length > 1)) {
    const day = item.weekdays[0] || 'mo';
    const name = DAYS.find(([key]) => key === day)[2];
    found.push({label: 'Weniger häufig: einmal in der Woche', said: `Läuft ab jetzt jeden ${name} um ${item.time}.`,
      plan: rarer({repeat: 'weekly', weekdays: [day]})});
  }
  return found;
}

// „Prüfen (ohne zu starten)“: what the next run would do, as [label, text]; result as the server found it.
export function checkRows(result) {
  const places = result.places.map(place => place.open ? place.name : `${place.name} – geht gerade nicht`);
  return [
    [datesLabel(result.next_runs), nextDates(result.next_runs) || 'Keiner mehr'],
    ['Sieht nach', places.join(' · ') || 'Nirgends, antwortet aus eigenem Wissen'],
    result.personal.length && ['Nutzt auch', list(result.personal)],
    ...(result.month ? monthRows(result.month) : []),
    result.model && ['Modell', modelName(result.model)],
    result.persona && ['Persönlichkeit', result.persona],
  ].filter(Boolean);
}
