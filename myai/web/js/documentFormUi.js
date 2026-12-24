// Paket 18 · Belegtes Dokument, Bauteil A: die Oberfläche zum gemeinsamen Aufbau (documentForm.js).
// Hier steht nur Zeigen und Tippen; was ein Hinweis ist und was „bestätigen“ ändert, sagt documentForm.js.
//
//  - ``syncHintButton``: der ruhige Textknopf „2 Hinweise“ in der Zeile über dem Text, nur wenn es welche gibt.
//  - ``openHintSheet``: das Blatt dazu (am Handy von unten). Eine Annahme bestätigen und eine Stelle mit neuer Zahl übernehmen
//    („Übernehmen“, „Alle übernehmen“) sind je eine neue Fassung mit „Rückgängig“ (documentChange.js, wie „In ein Dokument
//    einfügen“), nie eine Rückfrage; Annahmen mit € nur einzeln.
//  - ``syncPicks``: im leeren neuen Dokument die vier Vorlagen.

import { changeDocument } from './documentChange.js';
import { ARTEN, alleBestaetigen, annahmenGruppen, bestaetigen, hinweise, hinweisArten } from './documentForm.js';

const CHANGED = 'myai:document-form-changed';
/** Der Text oder die Daten des Dokuments haben sich geändert: ein offenes Blatt liest neu. */
export const notifyFormChanged = id => window.dispatchEvent(new CustomEvent(CHANGED, { detail: { id } }));
const mehrzahl = (anzahl, eins, viele) => `${anzahl} ${anzahl === 1 ? eins : viele}`;

/** Zeigt oder versteckt den Knopf „N Hinweise“ je nach dem gespeicherten Text; gibt die Hinweise zurück.
 * ``sammeln(text)`` gibt die Liste [{art, stelle, satz}]; Bauteil B hängt hier die Hinweise aus Daten an. */
export function syncHintButton(button, text, sammeln = hinweise) {
  if (!button) return typeof text === 'string' ? sammeln(text) : [];
  // Derselbe Text gibt dieselben Hinweise: nicht bei jedem Tastendruck neu lesen.
  if (button._hinweiseFuer === text && button._sammeln === sammeln) return button._hinweise;
  const liste = typeof text === 'string' ? sammeln(text) : [];
  Object.assign(button, { _hinweiseFuer: text, _sammeln: sammeln, _hinweise: liste });
  button.hidden = liste.length === 0;
  const wort = mehrzahl(liste.length, 'Hinweis', 'Hinweise');
  if (button.textContent !== wort) button.textContent = wort;
  return liste;
}

/** Die vier Vorlagen im leeren neuen Dokument: ``box`` wird einmal gefüllt, ``onPick(art)`` bekommt die gewählte Art. */
export function syncPicks(box, visible, onPick) {
  if (!box) return;
  box.hidden = !visible;
  if (box.dataset.ready) return;
  box.dataset.ready = '1';
  const label = document.createElement('span');
  label.className = 'doc-form-picks-label';
  label.textContent = 'Oder mit einer Vorlage beginnen:';
  box.append(label);
  for (const art of ARTEN) {
    const knopf = document.createElement('button');
    knopf.type = 'button';
    knopf.dataset.formArt = art;
    knopf.textContent = art;
    knopf.addEventListener('click', () => onPick(art));
    box.append(knopf);
  }
}

/** Ändert den gespeicherten Text als eine neue Fassung (documentChange.js); Fehler stehen als kurzer Satz, nie als Rückfrage. */
async function saveChange(id, change, { summary, said }) {
  try {
    return Boolean(await changeDocument(id, change, { summary, said: ({ anzahl }) => said(anzahl),
      empty: 'Dazu gibt es nichts mehr zu bestätigen.',
      undone: () => notifyFormChanged(id) }));  // an open sheet reads the text anew
  } catch (error) {
    (await import('./ui.js?v=20261223v51')).showError(error.message || 'Das ließ sich nicht speichern.');
    return false;
  }
}

const element = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};

const bestaetigt = anzahl => `${mehrzahl(anzahl, 'Annahme', 'Annahmen')} bestätigt.`;
/** Die Hinweise, deren Stelle sich aus ihrer Ansicht ersetzen lässt, je Stelle einmal. */
const ersetzbar = liste => liste.filter((hinweis, platz) => hinweis.aktualisieren
  && liste.findIndex(eins => eins.aktualisieren && eins.stelle.zeile === hinweis.stelle.zeile) === platz);

/**
 * Das Blatt mit den Hinweisen. ``getText()`` gibt den gespeicherten Text (er ändert sich mit jeder Fassung),
 * ``goTo(stelle)`` zeigt die Stelle im Dokument, ``aktualisieren([hinweis, …])`` ersetzt die Stellen aus ihren Ansichten (alle
 * zusammen eine Fassung mit „Rückgängig“), ``opener`` bekommt den Fokus zurück. Gibt eine Funktion zum Schließen zurück.
 */
export function openHintSheet({ id, getText, goTo, opener = null, sammeln = hinweise, aktualisieren = null }) {
  document.querySelector('[data-doc-form-sheet]')?.remove();
  const wrap = element('div', 'doc-form-sheet-wrap');
  wrap.dataset.docFormSheet = '1';
  const backdrop = element('div', 'doc-form-backdrop');
  const sheet = element('section', 'doc-form-sheet');
  sheet.setAttribute('role', 'dialog');
  sheet.setAttribute('aria-modal', 'true');
  sheet.setAttribute('aria-label', 'Hinweise');
  wrap.append(backdrop, sheet);
  let busy = false;

  const follow = event => { if (event.detail?.id === id && wrap.isConnected) draw(); };
  window.addEventListener(CHANGED, follow);
  const close = () => {
    wrap.remove();
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener(CHANGED, follow);
    if (opener?.isConnected) opener.focus({ preventScroll: true });
  };
  const onKey = event => {
    if (event.key === 'Tab') {  // the keyboard stays in the sheet while it is open
      const buttons = [...sheet.querySelectorAll('button')];
      const edge = event.shiftKey ? buttons[0] : buttons.at(-1);
      if (buttons.length && (document.activeElement === edge || !sheet.contains(document.activeElement))) {
        event.preventDefault();
        (event.shiftKey ? buttons.at(-1) : buttons[0]).focus();
      }
      return;
    }
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    close();
  };
  backdrop.addEventListener('click', close);
  document.addEventListener('keydown', onKey, true);

  // Eine Änderung am Dokument (eine Fassung, „Rückgängig“ steht in der kurzen Meldung); Fehler als kurzer Satz.
  const work = async change => {
    if (busy) return;
    busy = true;
    sheet.setAttribute('aria-busy', 'true');
    try {
      await change();
    } catch (error) {
      (await import('./ui.js?v=20261223v51')).showError(error.message || 'Das ließ sich nicht speichern.');
    }
    busy = false;
    sheet.removeAttribute('aria-busy');
    if (wrap.isConnected) draw();
  };

  const run = (change, said) => work(() => saveChange(id, change, { summary: 'Annahmen bestätigt', said }));

  // Eine Zeile: der Satz und ein oder zwei Knöpfe ([[Beschriftung, Tipp], …]).
  const row = (satz, knoepfe) => {
    const item = element('li', 'doc-form-row');
    item.append(element('span', 'doc-form-row-text', satz));
    const box = element('span', 'doc-form-row-btns');
    for (const [label, onTap] of knoepfe) {
      const knopf = element('button', 'doc-form-row-btn', label);
      knopf.type = 'button';
      knopf.addEventListener('click', onTap);
      box.append(knopf);
    }
    item.append(box);
    return item;
  };
  const zurStelle = hinweis => ['Zur Stelle', () => { close(); goTo?.(hinweis.stelle); }];
  const uebernehmen = hinweis => ['Übernehmen', () => void work(() => aktualisieren([hinweis]))];

  function draw() {
    const liste = sammeln(getText());
    if (!liste.length) { close(); return; }
    sheet.replaceChildren();
    const head = element('header', 'doc-form-sheet-head');
    head.append(element('span', 'doc-form-grip'));
    head.append(element('h3', '', mehrzahl(liste.length, 'Hinweis', 'Hinweise')));
    const closeBtn = element('button', 'doc-form-close', 'Schließen');
    closeBtn.type = 'button';
    closeBtn.addEventListener('click', close);
    head.append(closeBtn);
    sheet.append(head);

    const { alle, einzeln } = annahmenGruppen(liste);
    const annahmen = [...alle, ...einzeln];
    if (annahmen.length) {
      const group = element('div', 'doc-form-group');
      group.dataset.group = 'annahmen';
      const top = element('div', 'doc-form-group-head');
      top.append(element('strong', '', `${mehrzahl(annahmen.length, 'Annahme', 'Annahmen')} offen`));
      if (alle.length > 1) {
        const knopf = element('button', 'doc-form-all', 'Alle bestätigen');
        knopf.type = 'button';
        knopf.dataset.formAll = '1';
        knopf.addEventListener('click', () => void run(alleBestaetigen, bestaetigt));
        top.append(knopf);
      }
      group.append(top);
      const ul = element('ul', 'doc-form-list');
      for (const hinweis of annahmen) {
        ul.append(row(hinweis.satz.replace(/^Annahme(?: mit Euro)? noch offen: /, ''),
          [['Bestätigen', () => void run(text => bestaetigen(text, [hinweis.stelle]), bestaetigt)]]));
      }
      group.append(ul);
      sheet.append(group);
    }
    const geaendert = liste.filter(hinweis => hinweis.art === 'zahl-geaendert');
    if (geaendert.length) {
      const group = element('div', 'doc-form-group');
      group.dataset.group = 'zahlen';
      const top = element('div', 'doc-form-group-head');
      const stellen = new Set(geaendert.map(hinweis => hinweis.stelle.zeile)).size;
      top.append(element('strong', '', stellen === 1 ? '1 Stelle hat neue Zahlen' : `${stellen} Stellen haben neue Zahlen`));
      const alle = aktualisieren ? ersetzbar(geaendert) : [];
      if (alle.length > 1) {
        const knopf = element('button', 'doc-form-all', 'Alle übernehmen');
        knopf.type = 'button';
        knopf.dataset.formTakeAll = '1';
        knopf.addEventListener('click', () => void work(() => aktualisieren(alle)));
        top.append(knopf);
      }
      group.append(top);
      const ul = element('ul', 'doc-form-list');
      for (const hinweis of geaendert) {
        ul.append(row(hinweis.satz, hinweis.aktualisieren && aktualisieren ? [uebernehmen(hinweis), zurStelle(hinweis)] : [zurStelle(hinweis)]));
      }
      group.append(ul);
      sheet.append(group);
    }
    const rest = liste.filter(hinweis => hinweisArten[hinweis.art]?.aktion !== 'bestaetigen' && hinweis.art !== 'zahl-geaendert');
    if (rest.length) {
      const ul = element('ul', 'doc-form-list doc-form-others');
      for (const hinweis of rest) {
        ul.append(row(hinweis.satz, hinweis.aktualisieren && aktualisieren ? [uebernehmen(hinweis), zurStelle(hinweis)] : [zurStelle(hinweis)]));
      }
      sheet.append(ul);
    }
    sheet.querySelector('button:not(.doc-form-close)')?.focus({ preventScroll: true });
  }

  document.body.append(wrap);
  draw();
  return close;
}
