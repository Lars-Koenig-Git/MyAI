// What a card under Automationen says about the last run, the pause, the clock and parts that did not load.
// Words come from the state the server keeps (myai/run_states.py), never from the text of a result.

const WORDS = {
  succeeded: 'Erledigt',
  partial: 'Teilweise erledigt',
  failed: 'Fehlgeschlagen',
  skipped: 'Ausgelassen',
  needs_user: 'Braucht dich',
  cancelled: 'Abgebrochen',
  interrupted: 'Unterbrochen',
  outcome_unclear: 'Ergebnis unklar',
};
const TROUBLE = new Set(['failed', 'interrupted', 'outcome_unclear']);

// {word, why, tone} of the last run, or null when it never ran as it is now.
export function lastRun(item) {
  const word = WORDS[item?.last_state];
  if (!word) return null;
  // The word already says „abgebrochen“ or „ausgelassen“: the sentence behind it starts with the reason.
  const why = String(item.last_result || '').replace(/^(?:Fehler|Abgebrochen|Ausgelassen|Unterbrochen)(?::|\.)\s*/, '')
    .replace(/^Erledigt(?:[,;]\s*|$)/, '');
  const tone = TROUBLE.has(item.last_state) ? 'trouble' : ['partial', 'needs_user'].includes(item.last_state) ? 'look' : '';
  return {word, why, tone};
}

// „Verlauf“: one past or present run as {when, word, why, tone}. zone: the automation's own clock.
const STEPS = {checking: 'sieht nach', asking: 'arbeitet am Ergebnis', delivering: 'schreibt das Ergebnis'};
export function historyLine(run, zone = deviceZone()) {
  const moment = new Date(run.started_at || run.created_at);
  const when = Number.isNaN(moment.getTime()) ? '' : moment.toLocaleString('de-DE',
    {weekday: 'short', day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', timeZone: zone});
  const own = run.trigger === 'manual' ? 'von dir gestartet' : '';
  const said = (...parts) => parts.filter(Boolean).map((part, at, all) => at < all.length - 1 ? part.replace(/\.$/, '') : part).join(' · ');
  if (run.state === 'queued') return {when, word: 'Wartet', why: own, tone: ''};
  if (run.state === 'running') return {when, word: 'Läuft gerade', why: said(STEPS[run.step], own), tone: ''};
  const {word = 'Beendet', why = '', tone = ''} = lastRun({last_state: run.state, last_result: run.result}) || {};
  // „Nichts Neues“ is the news itself; a gap is already named in the sentence of the run.
  const nothing = run.state === 'succeeded' && run.outcome === 'nothing';
  const all = run.state === 'succeeded' && run.planned > 0 && run.checked === run.planned;
  const places = all ? `${run.planned} ${run.planned === 1 ? 'Quelle' : 'Quellen'} geprüft` : '';
  const quiet = nothing && run.result === 'Nichts Wichtiges' ? 'Nichts Wichtiges' : 'Nichts Neues';
  return {when, word: nothing ? quiet : word, why: said(nothing ? '' : why, places, own), tone};
}

// The one button that leads to where the problem is solved, as [what, label]; null when there is nothing to do here.
// The server names what helps (schedules._solution); a question or an open end waits in the automation's chat.
const SOLUTIONS = {
  rights: 'Rechte prüfen', search: 'Websuche einrichten', model: 'Modell wählen', edit_model: 'Modell wählen',
  mail: 'Mail verbinden', persona: 'Persönlichkeit prüfen', edit_persona: 'Persönlichkeit wählen',
  edit_skill: 'Automation bearbeiten', budget: 'Grenze anpassen', edit_mailbox: 'Postfach wählen',
  edit_document: 'Dokument wählen',
};
export function solutionOf(item) {
  if (item.running) return null;
  const known = (item.problems || []).filter(problem => SOLUTIONS[problem.solution]);
  const {solution} = known.find(problem => problem.blocks) || known[0] || {};
  if (solution) return [solution, SOLUTIONS[solution]];
  if (item.last_state === 'needs_user' && item.last_outcome === 'budget') return item.done ? ['budget', SOLUTIONS.budget] : null;
  if (!item.session_id) return null;
  if (item.last_state === 'outcome_unclear') return ['chat', 'Im Chat nachsehen'];
  // Asked in the middle of its work, not stopped before it: only then is there a question in the chat.
  return item.last_state === 'needs_user' && item.last_outcome ? ['chat', 'Im Chat antworten'] : null;
}

// The groups above the list. Every card is in exactly one of them, by its typed state and never by its text.
const GROUPS = [['needs', 'Braucht dich'], ['active', 'Aktiv'], ['paused', 'Angehalten'], ['done', 'Erledigt']];
const LOOK = new Set(['needs_user', 'failed', 'outcome_unclear']);

// on: its switch is on; over: no time is left; blocked: something the person can fix keeps it from running.
export function groupOf({on = false, over = false, running = false, blocked = false, lastState = null}) {
  if (running) return 'active';
  if (!on && !over) return 'paused';
  if (LOOK.has(lastState) || (blocked && !over)) return 'needs';
  return over ? 'done' : 'active';
}

// The choices above the list for the groups of its cards: only groups that have cards, and none at all while every
// card is in the same one. A chosen group that became empty falls back to „Alle“.
export function filterChoices(groups, chosen) {
  const filled = GROUPS.map(([key, label]) => ({key, label, count: groups.filter(group => group === key).length}))
    .filter(entry => entry.count);
  if (filled.length < 2) return {chosen: 'all', choices: []};
  return {chosen: filled.some(entry => entry.key === chosen) ? chosen : 'all',
    choices: [{key: 'all', label: 'Alle', count: groups.length}, ...filled]};
}

export const blocked = item => (item?.problems || []).some(problem => problem.blocks);

const WEEKDAYS = ['So', 'Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa'];
// The next times as the automation's own clock shows them („2026-12-22T08:00:00+01:00“): „Di 22.12., 08:00“.
export function nextDates(runs, thisYear = new Date().getFullYear()) {
  return (runs || []).map(run => {
    const [year, month, day] = run.slice(0, 10).split('-');
    const weekday = WEEKDAYS[new Date(Date.UTC(Number(year), Number(month) - 1, Number(day))).getUTCDay()];
    return `${weekday} ${day}.${month}.${Number(year) === thisYear ? '' : year}, ${run.slice(11, 16)}`;
  }).join(' · ');
}
export const datesLabel = runs => runs?.length === 1 ? 'Nächster Termin' : 'Nächste Termine';

// „Alle anhalten“ takes effect here at once; other devices only hear of it when they connect.
export function pauseWords(otherDevices) {
  return otherDevices
    ? ['Hier ist alles angehalten.', 'Hier läuft nichts von selbst, nichts kostet. Deine anderen Geräte folgen beim nächsten Verbinden.']
    : ['Alles ist angehalten.', 'Nichts läuft von selbst, nichts kostet.'];
}

// B3/B24: where automations run and what happens while that device is off, in one sentence. background: what
// /api/myai/assistant/background says (null when unknown); android: this is the phone.
export function deviceLine(background, name, android = false) {
  if (android) return `Läuft auf diesem Handy, solange ${name} hier läuft. Was du verpasst, kommt beim nächsten Öffnen einmal.`;
  if (background?.protected) {
    return `Läuft auf diesem Computer, solange ${name} geöffnet und entsperrt ist. Was du verpasst, kommt danach einmal.`;
  }
  if (background?.enabled) {
    return 'Läuft auf diesem Computer, auch ohne offenes Fenster und bei gesperrtem Bildschirm. '
      + 'Ist der Computer aus, kommt der Lauf beim nächsten Start einmal.';
  }
  return `Läuft auf diesem Computer, solange ${name} offen ist, auch bei gesperrtem Bildschirm. `
    + `Ist ${name} zu oder der Computer aus, kommt der Lauf beim nächsten Start einmal.`;
}

// B9: what „Mitteilung testen“ found, as one sentence. answer: {shown, quiet} from the server, or null.
export function noticeWords(answer, name) {
  if (!answer) return 'Das ging gerade nicht. Bitte noch einmal.';
  const quiet = answer.quiet ? ' Gerade ist Ruhezeit: Mitteilungen von Automationen kommen erst danach.' : '';
  if (answer.shown === false) return `Auf diesem Computer kann ${name} keine Mitteilungen zeigen. Das Ergebnis steht immer im Chat oder Dokument.`;
  const sent = answer.shown ? 'Mitteilung geschickt.' : 'Mitteilung losgeschickt, ob sie ankam, ist unklar.';
  return `${sent} Nicht gesehen? Dann erlaube Mitteilungen für ${name} in den Einstellungen deines Computers.${quiet}`;
}

export function cityOf(zone) {
  return String(zone || '').split('/').at(-1).replace(/_/g, ' ');
}

export const deviceZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'Europe/Berlin';

const SINGULAR = new Set(['Abwesenheit', '„Automatisch lernen“']);
function joined(names) {
  return names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} und ${names.at(-1)}`;
}

// The parts of the page, each with its last known state: a part that fails to load never looks like an empty one.
export function pageParts(fetchImpl) {
  const known = new Map();
  let failed = [];
  return {
    begin() { failed = []; },
    async read(name, url, empty) {
      try {
        const response = await fetchImpl(url);
        // Not offered to this person or on this device: there is nothing to show and nothing went wrong.
        if (response.status === 403 || response.status === 404) return empty;
        if (!response.ok) throw new Error(String(response.status));
        known.set(name, await response.json());
      } catch {
        failed.push(name);
      }
      return known.has(name) ? known.get(name) : empty;
    },
    // The one sentence for everything missing, or ''.
    missing() {
      if (!failed.length) return '';
      const kept = failed.some(name => known.has(name)) ? ' Du siehst den letzten bekannten Stand.' : '';
      return `${joined(failed)} ${failed.length === 1 && SINGULAR.has(failed[0]) ? 'konnte' : 'konnten'} nicht geladen werden.${kept}`;
    },
  };
}

/** A sent mail as the value of its choice in the form. */
export const mailKey = mail => mail ? JSON.stringify([mail.account, mail.id]) : '';

/** The mail that stays chosen once the sent mails are there: what the form shows now, never what it showed before. */
export const stillChosen = (selected, mails) => mails.find(mail => mail && mailKey(mail) === selected) || null;

// B16: what an entry in „Nur auf bestimmten Seiten“ really does (myai/web_sites.py, myai/automation_sources.py):
// - Opening: an entry always lets MyAI open the address, everything below it and the same address on subdomains
//   (shop.example.org for example.org); a path never narrows it to the one page.
// - Reading for changes: an address with „https://“ is read as exactly that page (a root address is the start page
//   only); an entry without it counts as the website or the path with everything below, and is looked at by the model.
// siteChoice gives {page, site, shown, root}: page as stored, site as stored, shown without „https://“ and a final
// „/“, root when the address is only the start page; null for an address without a path and without „https://“,
// which always means the whole website.
export function siteChoice(value) {
  const match = String(value ?? '').trim().match(/^(?:(https?):\/\/)?([^\s/?#]+\.[^\s/?#]{2,})([/?][^\s]*)?$/i);
  if (!match || (!match[1] && /^\/*$/.test(match[3] ?? ''))) return null;
  const host = match[2].toLowerCase().replace(/\.$/, '');
  const page = `${(match[1] || 'https').toLowerCase()}://${host}${match[3] ?? '/'}`;
  const shown = page.replace(/^https?:\/\//, '').replace(/\/$/, '');
  const site = host.replace(/:\d+$/, '').replace(/^www\./, '');
  return {page, site, shown, root: /^\/*$/.test(match[3] ?? '')};
}

// What gets checked and what MyAI may open, in one plain line: for the one page, or for the whole website instead.
export function siteScopeWords(choice, whole) {
  if (!choice) return '';
  if (whole) return `Geprüft werden alle Seiten auf ${choice.site} und seinen Unteradressen${choice.root ? '' : `, nicht nur ${choice.shown}`}`;
  const below = choice.root ? 'die ganze Website' : 'alles darunter';
  return `Geprüft wird ${choice.root ? 'die Startseite' : 'die Seite'} ${choice.shown}; MyAI darf auch ${below} und Unteradressen wie shop.${choice.site} öffnen`;
}

// The meaning of one stored entry next to its name, as it is really enforced (see B16 above).
export function siteLabel(entry) {
  const text = String(entry ?? '').trim();
  const shown = text.replace(/^https?:\/\//i, '').replace(/\/$/, '');
  const path = /[/?]/.test(shown);
  if (/^https?:\/\//i.test(text)) return {shown, scope: path ? 'Seite geprüft, darunter erlaubt' : 'Startseite geprüft, ganze Website erlaubt'};
  return {shown, scope: path ? 'diese Seite und darunter' : 'ganze Website'};
}
