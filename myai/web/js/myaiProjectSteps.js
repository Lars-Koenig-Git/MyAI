// Die Schritte „Projekt aktualisieren“ im Chat: aufeinanderfolgende Befehle sind eine Zeile, die sich mitzählt, und eine
// Fehlermeldung steht nur da, wenn am Ende der Antwort etwas offen bleibt (mit dem Grund, den der Befehl selbst nannte).
// Live und beim Wiederöffnen liest alles dieselbe Funktion aus denselben gespeicherten Schritten.
//
// Ein Befehl mit mehreren Dingen liefert ``ergebnis``: je Eintrag ``id``, ``feld`` (Name), ``art`` und, wenn er abgelehnt
// wurde (``art`` „nein“), ``grund`` in einem Satz; ``was`` „spalte“ steht bei einer Spalte. Ein Eintrag mit ``id`` ist erledigt,
// sobald ein späterer Befehl dieselbe ``id`` annimmt. Ein ganzer Befehl, der scheitert, und ein Eintrag ohne ``id`` gelten
// als erledigt, sobald derselbe Befehl danach einmal gelungen ist: das Modell hat es dann selbst behoben.

export const PROJECT_TOOL = 'project_action';
const REASON = 160;

const isProject = event => event?.tool === PROJECT_TOOL;
const finished = event => event && event.status !== 'started' && event.pending !== true && event.exit_code != null;

function plain(value) {
  if (value && typeof value === 'object' && !Array.isArray(value)) return value;
  if (typeof value !== 'string' || !value.trim()) return {};
  try {
    const parsed = JSON.parse(value);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
  } catch (_) { return {}; }
}

/** Der Befehl, den dieser Schritt aufgerufen hat („ideen:zettel-schreiben“), sonst ''. */
const targetOf = event => String(plain(event?.command).target || '');

/** Die Antwort des Befehls (der Inhalt unter seinem Namen); {} bei einem Fehler oder bei abgeschnittenem Text. */
function outcomeOf(event) {
  if (event?.exit_code !== 0 || typeof event.output !== 'string') return {};
  const value = plain(event.output);
  const inner = value[targetOf(event)];
  return inner && typeof inner === 'object' && !Array.isArray(inner) ? inner : {};
}

const sentence = text => String(text ?? '').replace(/\s+/gu, ' ').trim().slice(0, REASON);

/** Der Grund eines gescheiterten Befehls: sein eigener Satz, nie ein Allgemeinsatz. */
export function failureReason(event) {
  const text = sentence(typeof event?.output === 'string' ? event.output : '');
  return /^[[{<]|Traceback|Error:/u.test(text) ? '' : text;
}

/** Was nach allen Befehlen dieser Antwort offen ist: ``[{target, was, grund, id, spalte}]`` in der Reihenfolge des Auftretens. */
function openItems(events) {
  const open = new Map();
  let anonymous = 0;
  for (const event of (events || []).filter(item => isProject(item) && finished(item))) {
    const target = targetOf(event);
    if (event.exit_code === 0) {
      // Ein gelungener Befehl erledigt die Einzelfälle ohne Kennung und ganze Fehlversuche desselben Befehls.
      for (const [key, item] of open) if (item.anonym && item.target === target) open.delete(key);
      const ergebnis = outcomeOf(event).ergebnis;
      for (const item of Array.isArray(ergebnis) ? ergebnis : []) {
        if (!item || typeof item !== 'object') continue;
        const id = typeof item.id === 'string' ? item.id : '';
        if (item.art !== 'nein') {
          if (id) open.delete(`${target}|${id}`);
          continue;
        }
        const key = id ? `${target}|${id}` : `anonym|${anonymous++}`;
        open.set(key, {target, was: sentence(item.feld), grund: sentence(item.grund), id, anonym: !id,
          spalte: item.was === 'spalte'});
      }
    } else {
      open.set(`anonym|${anonymous++}`, {target, was: '', grund: failureReason(event), id: '', anonym: true, spalte: false,
        ganz: true});
    }
  }
  return [...open.values()];
}

const NOUN = (count, spalte) => (spalte ? ['Eintrag', 'Einträge'] : ['Wert', 'Werte'])[count === 1 ? 0 : 1];

/** Die Zeilen unter der Antwort: je Grund eine, „2 Werte nicht eingetragen: Die Textstelle steht so nicht auf der Seite.“;
 *  ein ganzer abgelehnter Befehl steht mit seinem Satz. Höchstens drei. */
export function openLines(events) {
  const lines = [];
  const reasons = new Map();
  for (const item of openItems(events)) {
    if (item.ganz) {
      lines.push(item.grund || 'Das Projekt ließ sich nicht ändern.');
      continue;
    }
    const entry = reasons.get(item.grund) || {count: 0, spalte: true};
    entry.count += 1;
    entry.spalte = entry.spalte && item.spalte;
    reasons.set(item.grund, entry);
  }
  for (const [grund, {count, spalte}] of reasons) {
    lines.push(`${count} ${NOUN(count, spalte)} nicht eingetragen${grund ? `: ${grund}` : '.'}`);
  }
  return [...new Set(lines)].slice(0, 3);
}

/** Die Zeile für laufende Befehle: der Text bekommt ab dem zweiten Befehl „(n)“. */
export const liveLine = (text, count) => (count > 1 ? `${text} (${count})` : text);

/** Die Überschrift eines gespeicherten Schritts oder einer Gruppe: „Projekt aktualisiert“, „… (5 Schritte)“; bei einem
 *  Einzelschritt die Meldung des Befehls, wenn er eine kurze nannte. */
export function stepTitle(events) {
  const [first] = events;
  if (events.length === 1) {
    const meldung = sentence(outcomeOf(first).meldung);
    return meldung || 'Projekt aktualisiert';
  }
  return `Projekt aktualisiert (${events.length} Schritte)`;
}
