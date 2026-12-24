// Tabellen im Vorhaben (14a, 14b): eine CSV- oder Excel-Datei als Tabelle im Reiter mit dem Dateinamen.
// MyAI liest die Datei und sagt, wie es sie versteht (Lesezeile, Fragen, „So habe ich die Datei verstanden“); die
// Seite bekommt nur einen kurzlebigen Schlüssel und fragt Deutung und Zeilen in Fenstern (Befehle deutung, zeilen,
// zelle, spalte), nie die ganze Datei. Berichtigen geht über Antworten, den Spaltenkopf und die Zeilennummer
// (deutung-aendern), zurück über „Rückgängig“ oder frühere Fassungen (deutung-setzen). Dieser Teil ist der Reiter;
// die Tabelle selbst (Sortieren, Nachladen, Fußzeile, Tastatur, alles zur Spalte) steht in tabelle.js, ihr Modell
// in tabelleModell.js. Lesen, neu Aufbauen und Verstehen laufen bei MyAI als Vorgang (A3): an der Stelle der Tabelle
// steht so lange eine Fortschrittszeile mit „Abbrechen“. „Daten aktualisieren“ (A3): eine neue Datei ersetzt die
// Tabelle erst nach einer Vorschau und „Übernehmen“; nichts wird zusammengezählt (aktualisieren-vorschau,
// aktualisierung mit der Aktion „uebernehmen“ oder „verwerfen“).

import { alleAnsichten } from './myaiTablesViews.js?v=20261219v4';
import { antwort as antwortBauen } from './myaiTablesAnswer.js?v=20261221v1';
import { gespeichert } from './myaiTablesTile.js?v=20261219v4';
import { ganzeSpalten, tabelle as tabelleBauen } from './myaiTablesGrid.js?v=20261219v4';
import { auswahlVon, zahl } from './myaiTablesModel.js?v=20261219v4';

const ZEILENWAHL = [
  ['data', 'eine Buchung'], ['check', 'eine Summe'], ['note', 'ein Hinweis ohne Betrag'], ['skip', 'auslassen'],
];
const NUR = {data: 'verwendete Zeilen', check: 'Kontrollzeilen', note: 'Zeilen ohne Betrag', open: 'ungeklärte Zeilen',
  skip: 'ausgelassene Zeilen'};
const MORE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg>';

// Was der Reiter je Vorhaben zeigt; bleibt, wenn MyAI den Reiter neu zeichnet.
// {art: 'tabelle', quelle, blatt_id, name} · {art: 'blatt', upload, name, blaetter} · {art: 'fehler', name, text}
// · {art: 'laedt', name}: eine Datei wird gerade geöffnet (Fortschritt in ``laufend``)
// · {art: 'aktualisieren', alt, neu, zuordnung}: Vorschau „Daten aktualisieren“ (alt und neu je {quelle, blatt_id,
//   name}) · {art: 'aktualisieren-blatt', alt, upload, name, blaetter}: welches Blatt der neuen Datei dazugehört
// Eine Tabelle merkt sich der Reiter an ihrer dauerhaften Kennung (Fassung und Blatt), nie am kurzlebigen Schlüssel;
// den holt er bei jedem Zeichnen frisch aus der Liste.
const gezeigt = new Map();
// Dateien, bei denen die Person „Eigene Tabelle“ gewählt hat: das Angebot „Daten aktualisieren“ kommt nicht wieder, auch
// nicht nach dem Neuladen (eine Vorliebe dieses Browsers, die letzten 200; ohne Speicher gilt sie bis zum Neuladen).
const EIGENE_KEY = 'myai-eigene-tabellen';
const eigeneWahl = {
  liste() {
    try {
      const gelesen = JSON.parse(localStorage.getItem(EIGENE_KEY) || '[]');
      return Array.isArray(gelesen) ? gelesen.filter(eins => typeof eins === 'string') : [];
    } catch {
      return [];
    }
  },
  merk: new Set(),
  has(key) { return this.merk.has(key) || this.liste().includes(key); },
  add(key) {
    this.merk.add(key);
    try {
      localStorage.setItem(EIGENE_KEY, JSON.stringify([...this.liste().filter(eins => eins !== key), key].slice(-200)));
    } catch {
      // ohne Speicher: bis zum Neuladen
    }
  },
};

export const istTabelle = name => /\.(csv|xlsx)$/iu.test(String(name || ''));

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function knopf(label, className, onClick) {
  const node = el('button', className, label);
  node.type = 'button';
  node.addEventListener('click', async event => {
    node.disabled = true;
    try { await onClick(event); } finally { node.disabled = false; }
  });
  return node;
}

// ---------------------------------------------------------------- Vorgang: Fortschritt und „Abbrechen“

// Was je Vorhaben gerade gelesen wird: {name, vorgang, abbruch: AbortController, knoten}. Nur in dieser Seite.
const laufend = new Map();
// Wer so lange gewartet hat, bekommt „… geöffnet“ gemeldet; schneller erscheint die Tabelle selbst als Rückmeldung
// (und verdeckt keine Meldung, etwa über eine Datei, die nicht mitkam).
const LANGE_MS = 1500;

const mb = bytes => Math.max(1, Math.round(bytes / 1e6));

function fortschrittText(name, vorgang) {
  const state = vorgang?.state || 'waiting';
  if (state === 'uploading') {
    return vorgang.total >= 1e6 ? `${name} wird hochgeladen … ${zahl(mb(vorgang.sent))} von ${zahl(mb(vorgang.total))} MB`
      : `${name} wird hochgeladen …`;
  }
  if (state === 'waiting') return 'Wartet, bis eine andere Datei fertig gelesen ist …';
  if (state === 'understanding' || vorgang.kind === 'understand') return 'MyAI sieht sich Spalten und Summen an …';
  if (vorgang.kind === 'rebuild') return 'Die Tabelle wird neu aufgebaut …';
  return `${name} wird gelesen …${vorgang.rows ? ` ${zahl(vorgang.rows)} Zeilen` : ''}`;
}

function melden(eintrag, vorgang) {
  eintrag.vorgang = vorgang;
  const knoten = eintrag.knoten;
  if (!knoten?.zeile.isConnected) return;
  knoten.text.textContent = fortschrittText(eintrag.name, vorgang);
  knoten.zeile.dataset.tblProgress = vorgang?.state || 'waiting';
}

// Eine Zeile an der Stelle, an der danach die Tabelle steht; rechts immer „Abbrechen“ (am Handy darunter).
function fortschritt(eintrag) {
  const zeile = el('div', 'myai-tbl-progress');
  zeile.dataset.tblProgress = eintrag.vorgang?.state || 'waiting';
  zeile.setAttribute('role', 'status');
  zeile.setAttribute('aria-live', 'polite');
  const text = el('p', 'myai-tbl-progress-text', fortschrittText(eintrag.name, eintrag.vorgang));
  const abbrechen = el('button', 'myai-project-btn myai-tbl-progress-cancel', 'Abbrechen');
  abbrechen.type = 'button';
  abbrechen.dataset.tblCancel = '';
  abbrechen.addEventListener('click', () => {
    abbrechen.disabled = true;
    eintrag.abbruch.abort();
  });
  zeile.append(text, abbrechen);
  eintrag.knoten = {zeile, text};
  return zeile;
}

// Der Reiter zeigt, wie weit eine Datei ist. Steht er schon da, kommt die Zeile mit „Abbrechen“ sofort: der Weg zum Server kann
// hinter einer großen Datei warten. Danach zeichnet ``zeigen`` ihn ganz.
function ladenZeigen(host, project, eintrag) {
  laufend.set(project, eintrag);
  gezeigt.set(project, {art: 'laedt', name: eintrag.name});
  const da = offen.get(project);
  if (da?.wrap.isConnected) {
    da.stand = null;
    da.wrap.replaceChildren(...[...da.wrap.children].slice(0, da.wrap.children.length > 1 ? 1 : 0), fortschritt(eintrag));
  }
  void zeigen(host, project).catch(() => {});
}

/** Öffnet eine Datei des Vorhabens als Tabelle und merkt sich, was der Reiter zeigen soll; mit ``datei`` (vom Gerät
 * gewählt) wird sie zuerst hochgeladen. Solange zeigt der Reiter die Fortschrittszeile; „Abbrechen“ lässt alles wie
 * vorher. Mit ``revision`` („Datei zuordnen“) nimmt MyAI nur genau diese Datei; sonst bleibt alles wie vorher. */
export async function oeffnen(host, project, upload, name, blatt, datei = null, revision = '', erneut = false) {
  const vorher = gezeigt.get(project);
  const eintrag = {name, vorgang: null, abbruch: new AbortController(), knoten: null};
  const seit = performance.now();
  laufend.get(project)?.abbruch.abort();
  ladenZeigen(host, project, eintrag);
  let gross = 0;
  try {
    if (datei) {
      const angenommen = await host.importTable(project, datei, {signal: eintrag.abbruch.signal,
        onProgress: vorgang => melden(eintrag, vorgang), revision});
      upload = angenommen.upload;
      name = angenommen.name;  // „kasse (2).csv“, wenn das Vorhaben schon eine andere „kasse.csv“ hat
      gross = angenommen.large ? angenommen.size : 0;
    }
    const antwort = await host.openTable(project, upload, blatt, {signal: eintrag.abbruch.signal,
      onProgress: vorgang => melden(eintrag, vorgang)});
    if (antwort.sheets) {
      gezeigt.set(project, {art: 'blatt', upload, name, blaetter: antwort.sheets});
      return {name, blaetter: antwort.sheets};
    }
    const {revision: quelle, sheet_key: blattId} = antwort.table;
    gezeigt.set(project, {art: 'tabelle', quelle, blatt_id: blattId, name: antwort.table.name});
    if (revision) {
      host.notify('Passt. Die Tabelle ist wieder da.');
    } else if (gross) {
      host.notify(`${name} geöffnet. ${zahl(antwort.rows)} Zeilen. Die Datei ist groß (${zahl(mb(gross))} MB) und bleibt auf diesem PC.`);
    } else if (performance.now() - seit >= LANGE_MS) {
      host.notify(`${name} geöffnet. ${zahl(antwort.rows)} Zeilen.`);
    }
    return {name, tabelle: antwort.table};
  } catch (error) {
    if (error.cancelled || revision) {
      if (vorher) gezeigt.set(project, vorher); else gezeigt.delete(project);
      host.notify(error.message);
      return error.cancelled ? {name, abgebrochen: true} : {name, fehler: error.message};
    }
    // Eine Datei des Vorhabens, die sich nicht öffnen ließ: liegt sie nicht mehr hier (fehlt im MyAI-Ordner, war
    // nicht in der Sicherung), sagt der Reiter es wie unter „Dateien“, mit „Datei zuordnen“, wo das geht.
    const stand = !datei && String(upload).startsWith('file:') && !error.cancelled
      ? await host.run(project, 'datei-stand', {datei: upload}).catch(() => null) : null;
    if (stand?.zustand && stand.zustand !== 'here') {
      gezeigt.set(project, {art: 'woanders', upload, name, state: stand.zustand, text: stand.satz});
      return {name, woanders: stand.satz};
    }
    // Eben fehlte sie, jetzt ist sie da: MyAI hat sie inzwischen im MyAI-Ordner wiedergefunden (verschoben oder umbenannt).
    if (stand && error.status === 404 && !erneut) return await oeffnen(host, project, upload, name, blatt, null, '', true);
    gezeigt.set(project, {art: 'fehler', name, text: error.message});
    return {name, fehler: error.message};
  } finally {
    if (laufend.get(project) === eintrag) laufend.delete(project);
  }
}

// Ein Befehl wartet auf einen Vorgang (die Tabelle wird neu aufgebaut oder verstanden): Fortschritt bis zum Ende,
// dann zeichnet der Reiter sich neu. „Abbrechen“ lässt die Tabelle, wie sie war, und bietet den neuen Versuch an.
function vorgangFolgen(host, project, wrap, liste, name, vorgang, neuZeichnen) {
  const eintrag = {name, vorgang, abbruch: new AbortController(), knoten: null};
  wrap.replaceChildren(kopf(host, project, '', liste), fortschritt(eintrag));
  host.followTable(project, vorgang, {signal: eintrag.abbruch.signal, onProgress: neu => melden(eintrag, neu)})
    .then(() => neuZeichnen(), error => {
      if (!wrap.isConnected) return;
      const box = el('div', 'myai-tbl-empty');
      box.dataset.tblTableStopped = '';
      const text = el('p', '', error.cancelled ? error.message : `„${name}“ ließ sich nicht öffnen. ${error.message}`);
      text.setAttribute('role', 'status');
      const nochmal = knopf('Noch einmal versuchen', 'myai-project-btn', () => neuZeichnen());
      nochmal.dataset.tblRetry = '';
      box.append(text, nochmal);
      wrap.replaceChildren(kopf(host, project, '', liste), box);
    });
}

// Dateien vom Start oder aus „Dateien“ ({id, name, state, note}) oder vom Gerät gewählt ({datei, name}, werden zuerst
// hochgeladen): Tabellen öffnen sich hier, der Reiter kommt nach vorn. Liegt eine Datei nicht auf diesem Gerät
// (state wie unter „Dateien“), sagt der Reiter, wo sie ist.
export async function dateienOeffnen(host, project, dateien) {
  const ergebnisse = [];
  for (const datei of dateien) {
    const vorher = gezeigt.get(project);
    const woanders = datei.state && datei.state !== 'here';
    if (woanders) gezeigt.set(project, {art: 'woanders', upload: datei.id, name: datei.name, state: datei.state, text: datei.note});
    const ergebnis = woanders ? {name: datei.name, woanders: datei.note}
      : await oeffnen(host, project, datei.id, datei.name, undefined, datei.datei);
    // Die erste Datei bleibt im Bild; die übrigen liegen danach in der Liste oder melden sich selbst.
    if (ergebnisse.length && vorher) gezeigt.set(project, vorher);
    ergebnisse.push(ergebnis);
  }
  // Die erste Datei zeigt der Reiter selbst; für die übrigen nur, was nicht geklappt hat oder noch eine Wahl braucht.
  const meldungen = ergebnisse.slice(1).filter(item => !item.tabelle).map(item => (item.fehler || item.woanders
    ? `„${item.name}“: ${item.fehler || item.woanders}`
    : `„${item.name}“ hat mehrere Blätter. Tippe die Datei unter Dateien an, um eines zu wählen.`));
  if (meldungen.length) host.notify(meldungen.join(' '));
  await zeigen(host, project);
  return ergebnisse;
}

// Der Reiter je Vorhaben, wie er zuletzt gezeichnet wurde: {wrap, stand, run, title}.
const offen = new Map();

// Bringt den Reiter nach vorn und zeichnet ihn neu, falls er schon vorn war und noch das Vorige zeigt.
async function zeigen(host, project) {
  await host.openTab(project);
  const da = offen.get(project);
  if (!da?.wrap.isConnected || da.stand === gezeigt.get(project)) return;
  const neu = await bauen(host, project, da.run, da.title);
  if (da.wrap.isConnected) da.wrap.replaceWith(neu);
}

/** „In der Tabelle zeigen“ unter einer Chat-Antwort (14c): diese Tabelle mit genau der Auswertung und den Marken
 * aus dem Chat, als Übersicht. MyAI rechnet sie neu; passt sie nicht mehr, gilt der Vorschlag. „Ansicht öffnen“
 * (Paket 15): gibt die Kachel der behaltenen Ansicht zurück, deren Reiter MyAI dann öffnet. */
export async function ausChat(host, project, zustand) {
  // „Ansicht öffnen“ (Kurzfassung einer behaltenen Ansicht): kein Zustand zu setzen, MyAI öffnet den Reiter dieser Kachel.
  if (zustand.kachel) return zustand.kachel;
  const stand = {art: 'tabelle', quelle: zustand.quelle, blatt_id: zustand.blatt_id, name: zustand.name};
  gezeigt.set(project, stand);
  const ansicht = ansichtVon(project, stand);
  ansicht.eng = null;
  ansicht.gewuenscht = {schluessel: zustand.schluessel, auswahl: zustand.auswahl, rechnung: zustand.rechnung,
    darstellung: zustand.darstellung};
  await zeigen(host, project);
}

function dateiWaehlen(host, project, knopfNode) {
  const picker = document.createElement('input');
  picker.type = 'file';
  picker.multiple = true;
  picker.hidden = true;
  picker.accept = '.csv,.xlsx';
  picker.dataset.tblTableInput = '';
  picker.addEventListener('change', async () => {
    const picked = [...(picker.files || [])];
    picker.remove();
    if (!picked.length) return;
    knopfNode.disabled = true;
    try {
      const tabellen = picked.filter(datei => istTabelle(datei.name));
      if (picked.length > tabellen.length) host.notify('Hier öffnen sich nur CSV- und Excel-Dateien als Tabelle.');
      if (tabellen.length) await dateienOeffnen(host, project, tabellen.map(datei => ({datei, name: datei.name})));
    } catch (error) {
      host.notify(error.message);
    } finally {
      knopfNode.disabled = false;
    }
  }, {once: true});
  document.body.append(picker);
  picker.click();
}

function leer(host, project) {
  const box = el('div', 'myai-tbl-empty');
  box.dataset.tblTablesEmpty = '';
  const hochladen = el('button', 'myai-project-btn is-primary', 'Tabelle hochladen');
  hochladen.type = 'button';
  hochladen.dataset.tblTableUpload = '';
  hochladen.addEventListener('click', () => dateiWaehlen(host, project, hochladen));
  box.append(el('p', '', 'Hier siehst du CSV- und Excel-Dateien deines Projekts als Tabelle.'), hochladen);
  return box;
}

// Den Dateinamen zeigt MyAI als Überschrift und Reitertitel (title in ansicht); hier stehen Angaben und „⋯“.
// ``von``: die gemerkte Ansicht, aus der heraus man aktualisiert (vorgewählt in der Vorschau); ``eigen``: die Tabelle
// dieses Reiters, wenn es nicht der Reiter der Datei ist.
function kopf(host, project, zeile, tabellen, eigene = () => [], {von = '', eigen = null} = {}) {
  const head = el('div', 'myai-tbl-table-head');
  const text = el('div', 'myai-tbl-table-title');
  if (zeile) {
    const p = el('p', 'myai-tbl-table-meta', zeile);
    p.dataset.tblTableMeta = '';
    text.append(p);
  }
  const more = el('button', 'myai-pv-more');
  more.type = 'button';
  more.innerHTML = MORE_ICON;
  more.dataset.tblTableMore = '';
  more.setAttribute('aria-label', 'Mehr zu Tabellen');
  more.setAttribute('aria-haspopup', 'menu');
  more.addEventListener('click', event => {
    event.stopPropagation();
    const stand = eigen || gezeigt.get(project);
    const aktuell = stand?.art === 'tabelle'
      && tabellen.find(item => item.quelle === stand.quelle && item.blatt_id === stand.blatt_id);
    host.menu(more, [
      ...eigene(),
      ...tabellen.filter(item => !item.ersetzt).map(item => ({
        label: `${item.name}${item.blatt ? ` · ${item.blatt}` : ''}${item.fassungen > 1 ? ` · Fassung ${item.fassung}` : ''}`,
        run: () => {
          gezeigt.set(project, {art: 'tabelle', quelle: item.quelle, blatt_id: item.blatt_id, name: item.name});
          return zeigen(host, project);
        },
      })),
      {label: 'Tabelle hochladen', run: () => dateiWaehlen(host, project, more)},
      ...(aktuell ? [{label: 'Daten aktualisieren', run: () => aktualisierenWaehlen(host, project, aktuell, von)}] : []),
    ], {label: 'Tabellen'});
  });
  head.append(text, more);
  return head;
}

function blattWahl(host, project, stand) {
  const box = el('section', 'myai-tbl-sheets');
  box.dataset.tblSheets = '';
  box.append(el('p', '', `„${stand.name}“ hat mehrere Blätter. Welches möchtest du sehen?`));
  const liste = el('ul', 'myai-tbl-list');
  stand.blaetter.forEach((name, index) => {
    const li = el('li', 'myai-tbl-row');
    const wahl = knopf('', 'myai-tbl-open', async () => {
      await oeffnen(host, project, stand.upload, stand.name, index);
      await zeigen(host, project);
    });
    wahl.dataset.tblSheet = name;
    wahl.append(el('span', '', name));
    li.append(wahl);
    liste.append(li);
  });
  box.append(liste);
  return box;
}

function fehler(host, project, stand) {
  const box = el('div', 'myai-tbl-empty');
  box.dataset.tblTableError = '';
  const text = el('p', '', `„${stand.name}“ ließ sich nicht als Tabelle öffnen. ${stand.text}`);
  text.setAttribute('role', 'alert');
  const neu = el('button', 'myai-project-btn', 'Andere Datei hochladen');
  neu.type = 'button';
  neu.addEventListener('click', () => dateiWaehlen(host, project, neu));
  box.append(text, neu);
  return box;
}

// Die Datei liegt nicht auf diesem Gerät (auf dem PC, kommt noch, nicht in der Sicherung, fehlt im MyAI-Ordner): ein
// Satz; wo sie sich wieder herstellen lässt, „Datei zuordnen“ als einzige Aktion. MyAI sucht zuerst selbst im
// MyAI-Ordner nach genau demselben Inhalt („Gefunden unter …“ mit „Übernehmen“), sonst wählt man die Datei.
function woanders(host, project, stand) {
  const box = el('div', 'myai-tbl-empty');
  box.dataset.tblTableElsewhere = stand.state;
  const text = el('p', '', stand.text);
  text.setAttribute('role', 'status');
  box.append(text);
  if (stand.state !== 'omitted' && stand.state !== 'missing') return box;
  const revision = stand.upload.replace(/^file:/u, '');
  const waehlen = () => {
    const picker = document.createElement('input');
    picker.type = 'file';
    picker.hidden = true;
    picker.accept = '.csv,.xlsx';
    picker.dataset.tblTableInput = '';
    picker.addEventListener('change', async () => {
      const datei = picker.files?.[0];
      picker.remove();
      if (!datei) return;
      await oeffnen(host, project, stand.upload, stand.name, undefined, datei, revision);
      await zeigen(host, project);
    }, {once: true});
    document.body.append(picker);
    picker.click();
  };
  const zuordnen = knopf('Datei zuordnen', 'myai-project-btn is-primary', async () => {
    let gefunden = '';
    try {
      ({gefunden} = await offen.get(project).run('datei-zuordnen', {datei: stand.upload}));
    } catch (error) {
      host.notify(error.message);
      return;
    }
    if (!gefunden) {
      waehlen();
      return;
    }
    text.textContent = `Gefunden unter „${gefunden}“.`;
    const nehmen = knopf('Übernehmen', 'myai-project-btn is-primary', async () => {
      try {
        const da = await offen.get(project).run('datei-zuordnen', {datei: stand.upload, pfad: gefunden});
        await oeffnen(host, project, da.upload, da.name, undefined, null, revision);
        await zeigen(host, project);
      } catch (error) {
        host.notify(error.message);
      }
    });
    nehmen.dataset.tblTableAssignTake = '';
    const anders = knopf('Andere Datei wählen', 'myai-project-btn', waehlen);
    zuordnen.replaceWith(nehmen, anders);
  });
  zuordnen.dataset.tblTableAssign = '';
  box.append(zuordnen);
  return box;
}

function fehlt(host, project, stand) {
  const box = el('div', 'myai-tbl-empty');
  box.dataset.tblTableGone = '';
  const text = el('p', '', `„${stand.name}“ liegt nicht mehr in diesem Projekt. Lade sie neu hoch, um sie wieder zu sehen.`);
  text.setAttribute('role', 'status');
  const neu = el('button', 'myai-project-btn', 'Tabelle hochladen');
  neu.type = 'button';
  neu.addEventListener('click', () => dateiWaehlen(host, project, neu));
  box.append(text, neu);
  return box;
}

// Frühere Fassung, Blatt und Fassung der Datei; was in der Datei steht, sagt die Lesezeile darunter, wie viel die
// Fußzeile.
function metaZeile(deutung, frueher) {
  // Eine frühere Fassung sagt, von wann sie ist (Wortlaut von MyAI, wie bei früheren Projektdateien).
  const teile = frueher ? [frueher.line] : [];
  if (deutung.blatt) teile.push(`Blatt „${deutung.blatt}“`);
  if (deutung.fassungen > 1) teile.push(`Datei in Fassung ${deutung.fassung} von ${deutung.fassungen}`);
  return teile.join(' · ');
}

// Was der Reiter je Vorhaben über das Zeichnen hinaus weiß: offenes Blatt „So habe ich …“, zurückgestellte Fragen
// (je Lesart). Liegt nur in dieser Seite.
const blick = new Map();
const blickVon = project => {
  if (!blick.has(project)) blick.set(project, {verstanden: false, spaeter: new Set(), einzeln: '', einzelnAb: 1});
  return blick.get(project);
};

// Je Tabelle (Fassung und Blatt) die Ansicht: Reihenfolge, „Zeilen zeigen“ (nur diese Zeilenarten), ganz
// gezeigte Spalten, die Antwort darüber und die Buchungen einer angetippten Säule (14c, antwort.js). Sie übersteht
// Neuzeichnen und Reiterwechsel, nicht den Neustart; nichts davon im Browserspeicher.
const ansichten = new Map();
// Der Reiter einer gemerkten Ansicht (``stand.gemerkt``: ihre Kachel) hat seine eigene.
const ansichtVon = (project, stand) => {
  const schluessel = `${project}:${stand.quelle}:${stand.blatt_id}:${stand.gemerkt || ''}`;
  if (!ansichten.has(schluessel)) ansichten.set(schluessel, {ordnung: [], nur: null, ganz: {}, antwort: null, eng: null,
    gewuenscht: null});
  return ansichten.get(schluessel);
};

// ---------------------------------------------------------------- Ändern und zurücknehmen

// Eine typisierte Änderung der Lesart; die Meldung sagt die Wirkung, „Rückgängig“ stellt die vorige Fassung wieder
// ein. Danach zeichnet MyAI den Reiter neu (die Werte des Pakets haben sich geändert).
async function aendern(host, run, deutung, aenderung, neuZeichnen) {
  try {
    const antwort = await run('deutung-aendern', {tabelle: deutung.tabelle, erwartet: deutung.lesart, aenderung});
    if (antwort.lesart === deutung.lesart) {
      host.notify(antwort.meldung);
      return;
    }
    host.notify(antwort.meldung, {undo: () => setzen(host, run, {...deutung, lesart: antwort.lesart}, antwort.vorher,
      neuZeichnen, 'Rückgängig gemacht.')});
  } catch (error) {
    host.notify(error.message);
    await neuZeichnen();
  }
}

async function setzen(host, run, deutung, fassung, neuZeichnen, meldung = '') {
  try {
    const antwort = await run('deutung-setzen', {tabelle: deutung.tabelle, fassung, erwartet: deutung.lesart});
    host.notify(meldung || antwort.meldung);
  } catch (error) {
    host.notify(error.message);
    await neuZeichnen();
  }
}

// „Diese Spalte ist …“ und „Zahlen lesen als …“ als Einträge {label, aktiv, run}: der Spaltendialog zeigt sie als
// Knöpfe, „So habe ich …“ als Menü.
function spaltenWahl(host, run, deutung, spalte, neuZeichnen) {
  const mit = aenderung => () => aendern(host, run, deutung, aenderung, neuZeichnen);
  const rollen = deutung.rollen.map(({rolle, name}) => ({label: name, aktiv: rolle === spalte.rolle,
    run: mit({art: 'rolle', spalte: spalte.nr, rolle})}));
  rollen.push({label: 'Nichts davon', aktiv: !spalte.rolle, run: mit({art: 'rolle', spalte: spalte.nr, rolle: ''})});
  const zahlen = spalte.schreibweise === undefined ? [] : [
    ['de', 'Komma als Dezimalzeichen (1.234,50)'], ['en', 'Punkt als Dezimalzeichen (1,234.50)'],
  ].map(([wert, label]) => ({label, aktiv: spalte.schreibweise === wert,
    run: mit({art: 'schreibweise', spalte: spalte.nr, wert})}));
  return {rollen, zahlen};
}

const alsMenue = wahl => wahl.map(item => ({label: item.aktiv ? `${item.label} ✓` : item.label,
  run: () => (item.aktiv ? null : item.run())}));

function rollenMenue(host, run, deutung, spalte, anker, neuZeichnen) {
  const {rollen, zahlen} = spaltenWahl(host, run, deutung, spalte, neuZeichnen);
  const wahl = alsMenue(rollen);
  if (zahlen.length) {
    wahl.push({label: 'Zahlen lesen als …', run: () => host.menu(anker, alsMenue(zahlen),
      {title: `Zahlen in „${spalte.name}“`, label: 'Zahlen lesen als', sheet: true})});
  }
  host.menu(anker, wahl, {title: `„${spalte.name}“ ist …`, label: `Spalte ${spalte.name}`, sheet: true});
}

function zeilenMenue(host, run, deutung, zeile, anker, neuZeichnen) {
  host.menu(anker, ZEILENWAHL.map(([wert, text]) => ({
    label: zeile.art === wert ? `${text} ✓` : text,
    run: () => (zeile.art === wert ? null
      : aendern(host, run, deutung, {art: 'zeile', zeile: zeile.zeile, wert}, neuZeichnen)),
  })), {title: `Zeile ${zeile.zeile} ist …`, label: `Zeile ${zeile.zeile}`, sheet: true});
}

function kopfMenue(host, run, deutung, anker, neuZeichnen) {
  const zeilen = Array.from({length: Math.min(5, deutung.zeilen)}, (_, index) => index + 1);
  host.menu(anker, [
    ...zeilen.map(nr => ({label: deutung.kopf === nr ? `Zeile ${nr} ✓` : `Zeile ${nr}`,
      run: () => (deutung.kopf === nr ? null : aendern(host, run, deutung, {art: 'kopf', zeile: nr}, neuZeichnen))})),
    {label: deutung.kopf ? 'Es gibt keine' : 'Es gibt keine ✓',
      run: () => (deutung.kopf ? aendern(host, run, deutung, {art: 'kopf', zeile: 0}, neuZeichnen) : null)},
  ], {title: 'Überschriften stehen in …', label: 'Überschriften', sheet: true});
}

async function fassungenMenue(host, run, deutung, anker, neuZeichnen) {
  try {
    const {fassungen} = await run('fassungen', {tabelle: deutung.tabelle});
    if (!fassungen.length) {
      host.notify('Es gibt noch keine früheren Fassungen. Jede Änderung legt eine an.');
      return;
    }
    host.menu(anker, fassungen.slice().reverse().map(item => {
      const zeit = new Date(item.zeit).toLocaleString('de-DE', {day: 'numeric', month: 'numeric', hour: '2-digit',
        minute: '2-digit'});
      return {label: `Fassung ${item.nummer} · ${zeit}${item.aktuell ? ' ✓' : ''}`,
        run: () => (item.aktuell ? null : setzen(host, run, deutung, item.lesart, neuZeichnen))};
    }), {title: 'Frühere Fassungen', label: 'Frühere Fassungen', sheet: true});
  } catch (error) {
    host.notify(error.message);
  }
}

// ---------------------------------------------------------------- Lesezeile, Fragekarte, „So habe ich …“

function fragekarte(host, run, deutung, project, ansicht, neuZeichnen) {
  const stand = blickVon(project);
  const tabelle = `${deutung.quelle}:${deutung.blatt_id}`;
  const einzeln = frage => frage.antworten.some(antwort => antwort.einzeln);
  if (!deutung.fragen.some(einzeln)) stand.einzeln = '';
  const offen = deutung.fragen.filter(frage => !stand.spaeter.has(`${deutung.lesart}:${frage.id}`));
  if (!offen.length) return null;
  const frage = offen[0];
  const karte = el('section', 'myai-tbl-question');
  karte.dataset.tblQuestion = frage.id;
  if (offen.length > 1) karte.append(el('p', 'myai-tbl-question-count', `Frage 1 von ${offen.length}`));
  const text = el('p', 'myai-tbl-question-text', frage.text);
  text.id = `mkt-frage-${project}`;
  karte.append(text);
  // „Einzeln“: die Zeilen seitenweise mit je einer Wahl; jede Antwort gilt nur für ihre Zeile. Gilt für diese
  // Tabelle, bis keine solche Frage mehr offen ist. Keine Zeile bleibt ungezeigt: „Weitere Zeilen“ blättert.
  if (einzeln(frage) && stand.einzeln === tabelle) {
    const liste = el('ul', 'myai-tbl-single');
    const blaettern = el('div', 'myai-tbl-single-pages');
    const ab = stand.einzelnAb || 1;
    run('summenzeilen', {tabelle: deutung.tabelle, ab}).then(seite => {
      for (const item of seite.zeilen) {
        const li = el('li', 'myai-tbl-single-row');
        li.dataset.tblSingle = String(item.zeile);
        li.append(el('span', 'myai-tbl-single-text', item.text));
        const wahl = el('span', 'myai-tbl-single-choice');
        for (const [wert, wort] of [['check', 'Summe'], ['data', 'Buchung']]) {
          const knopfNode = knopf(wort, 'myai-project-btn', () => aendern(host, run, deutung,
            {art: 'zeile', zeile: item.zeile, wert}, neuZeichnen));
          knopfNode.dataset.tblAnswer = wort;
          wahl.append(knopfNode);
        }
        li.append(wahl);
        liste.append(li);
      }
      if (ab > 1) {
        const vorn = knopf('Von vorn', 'myai-tbl-link', async () => {
          stand.einzelnAb = 1;
          await neuZeichnen();
        });
        vorn.dataset.tblSingleFirst = '';
        blaettern.append(vorn);
      }
      if (seite.weiter) {
        const weiter = knopf('Weitere Zeilen', 'myai-tbl-link', async () => {
          stand.einzelnAb = seite.weiter;
          await neuZeichnen();
        });
        weiter.dataset.tblSingleMore = '';
        blaettern.append(weiter);
      }
    }).catch(error => host.notify(error.message));
    const zurueck = knopf('Alle gleich beantworten', 'myai-tbl-link', async () => {
      stand.einzeln = '';
      stand.einzelnAb = 1;
      await neuZeichnen();
    });
    zurueck.dataset.tblSingleBack = '';
    karte.append(liste, blaettern, zurueck);
    return karte;
  }
  const antworten = el('div', 'myai-tbl-answers');
  antworten.setAttribute('role', 'group');
  antworten.setAttribute('aria-labelledby', text.id);
  frage.antworten.forEach((antwort, index) => {
    const knopfNode = knopf('', `myai-project-btn myai-tbl-answer${index === 0 ? ' is-primary' : ''}`, async () => {
      if (antwort.einzeln) {
        stand.einzeln = tabelle;
        stand.einzelnAb = 1;
        await neuZeichnen();
      } else if (antwort.zeigen) {
        ansicht.nur = antwort.zeigen;
        await neuZeichnen();
      } else {
        await aendern(host, run, deutung, antwort.aenderung, neuZeichnen);
      }
    });
    knopfNode.dataset.tblAnswer = antwort.text;
    knopfNode.append(el('span', 'myai-tbl-answer-text', antwort.text));
    if (antwort.unter) knopfNode.append(el('span', 'myai-tbl-answer-sub', antwort.unter));
    antworten.append(knopfNode);
  });
  if (frage.andere?.length) {
    const andere = knopf('Andere …', 'myai-project-btn myai-tbl-answer', () => host.menu(andere,
      frage.andere.map(antwort => ({label: antwort.text,
        run: () => aendern(host, run, deutung, antwort.aenderung, neuZeichnen)})), {title: frage.text, sheet: true}));
    andere.dataset.tblAnswer = 'Andere …';
    antworten.append(andere);
  }
  karte.append(antworten);
  if (frage.spaeter) {
    const spaeter = knopf('Später', 'myai-tbl-later', async () => {
      stand.spaeter.add(`${deutung.lesart}:${frage.id}`);
      await neuZeichnen();
    });
    spaeter.dataset.tblLater = '';
    karte.append(spaeter);
  }
  return karte;
}

function verstanden(host, run, deutung, project, ansicht, neuZeichnen) {
  const stand = blickVon(project);
  const blatt = el('aside', 'myai-tbl-understood');
  blatt.dataset.tblUnderstood = '';
  blatt.setAttribute('aria-label', 'So habe ich die Datei verstanden');
  const griff = el('span', 'myai-tbl-sheet-grip');
  griff.setAttribute('aria-hidden', 'true');
  const kopfzeile = el('div', 'myai-tbl-understood-head');
  kopfzeile.append(el('h3', '', 'So habe ich die Datei verstanden'));
  const mehr = el('button', 'myai-pv-more');
  mehr.type = 'button';
  mehr.innerHTML = MORE_ICON;
  mehr.dataset.tblReadingMore = '';
  mehr.setAttribute('aria-label', 'Mehr zur Lesart');
  mehr.setAttribute('aria-haspopup', 'menu');
  mehr.addEventListener('click', event => {
    event.stopPropagation();
    host.menu(mehr, [
      {label: 'Frühere Fassungen', run: () => fassungenMenue(host, run, deutung, mehr, neuZeichnen)},
      ...(deutung.vorschlag ? [] : [{label: 'Zurück zum Vorschlag von MyAI',
        run: () => setzen(host, run, deutung, '', neuZeichnen)}]),
    ], {label: 'Lesart', sheet: true});
  });
  const zu = knopf('Schließen', 'myai-tbl-close', async () => {
    stand.verstanden = false;
    await neuZeichnen();
  });
  zu.dataset.tblUnderstoodClose = '';
  kopfzeile.append(mehr, zu);
  const liste = el('ul', 'myai-tbl-sentences');
  for (const satz of deutung.saetze) {
    const li = el('li', 'myai-tbl-sentence');
    li.append(el('span', 'myai-tbl-sentence-text', satz.text));
    let aktion = null;
    if (satz.zeilen) {
      aktion = knopf('Zeilen zeigen', 'myai-tbl-link', async () => {
        ansicht.nur = [satz.zeilen];
        // Am Handy deckt das Blatt die Tabelle zu: es geht zu, damit man die Zeilen sieht.
        if (matchMedia('(max-width: 768px)').matches) stand.verstanden = false;
        await neuZeichnen();
      });
    } else if (satz.art === 'kopf') {
      aktion = knopf('Ändern', 'myai-tbl-link', () => kopfMenue(host, run, deutung, aktion, neuZeichnen));
    } else if (satz.art === 'rolle') {
      aktion = knopf('Ändern', 'myai-tbl-link', () => host.menu(aktion, deutung.spalten.map(spalte => ({
        label: spalte.unter && spalte.rolle ? `${spalte.name} · ${spalte.unter}` : spalte.name,
        run: () => rollenMenue(host, run, deutung, spalte, aktion, neuZeichnen),
      })), {title: 'Welche Spalte?', label: 'Spalte wählen', sheet: true}));
    }
    if (aktion) {
      aktion.dataset.tblSentenceAction = satz.art;
      li.append(aktion);
    }
    liste.append(li);
  }
  const details = el('details', 'myai-tbl-details');
  details.append(el('summary', '', 'Details'));
  const zeilen = el('ul', '');
  for (const zeile of deutung.details) zeilen.append(el('li', '', zeile));
  details.append(zeilen);
  blatt.append(griff, kopfzeile, liste, details);
  return blatt;
}

// Das erste Fenster der Ansicht. Passt eine gemerkte Sortierung nicht mehr (die Spalte ist inzwischen unklar
// gelesen), sagt die Seite das und zeigt die Reihenfolge der Datei.
async function erstesFenster(host, run, zugriff, ansicht) {
  const frage = () => run('zeilen', {tabelle: zugriff, auswahl: auswahlVon(ansicht), ordnung: ansicht.ordnung,
    ...ganzeSpalten(ansicht)});
  try {
    return await frage();
  } catch (error) {
    if (error.status !== 409 || error.preparing !== undefined || !ansicht.ordnung.length) throw error;
    host.notify(error.message);
    ansicht.ordnung = [];
    return frage();
  }
}

async function tabelleZeigen(host, project, run, stand, tabellen, neuZeichnen, title = () => {}) {
  const blickStand = blickVon(project);
  const ansicht = ansichtVon(project, stand);
  // Der Reiter einer gemerkten Ansicht heißt wie ihre Kachel, auch nach „Umbenennen …“; der Reiter der Datei bleibt
  // beim Dateinamen.
  ansicht.benennen = stand.gemerkt ? text => title(text || stand.name) : null;
  const deutung = await run('deutung', {tabelle: stand.tabelle});
  // Die Antwort (14c) rechnet, während die ersten Zeilen kommen; klappt sie nicht, bleibt die Tabelle.
  const antwortKommt = antwortBauen(host, {run, projekt: project, zugriff: stand.tabelle, deutung, ansicht,
    neuZeichnen})
    .catch(error => {
      host.notify(error.message);
      return null;
    });
  const erste = await erstesFenster(host, run, stand.tabelle, ansicht);
  if (erste.lesart !== deutung.lesart) return tabelleZeigen(host, project, run, stand, tabellen, neuZeichnen, title);
  const nur = ansicht.nur;
  const sichtbar = deutung.spalten.slice(0, erste.spalten || deutung.spalten.length)
    .map(spalte => ({...spalte, index: spalte.nr - 1}));
  const raster = {zuruecksetzen: () => []};
  const frueher = tabellen.find(item => item.tabelle === stand.tabelle && item.ersetzt)?.frueher;
  const teile = [kopf(host, project, metaZeile(deutung, frueher), tabellen, () => raster.zuruecksetzen(),
    {von: ansicht.gemerkt?.id || '', eigen: stand.gemerkt ? tabelleVon(stand) : null})];

  // Lesezeile und Fragekarte in einem Rahmen über der Tabelle.
  const rahmenOben = el('section', 'myai-tbl-reading');
  rahmenOben.dataset.tblReading = deutung.lesart;
  const lesezeile = knopf('', 'myai-tbl-readline', async () => {
    blickStand.verstanden = !blickStand.verstanden;
    await neuZeichnen();
  });
  lesezeile.dataset.tblReadline = '';
  lesezeile.setAttribute('aria-expanded', String(blickStand.verstanden));
  lesezeile.append(el('span', 'myai-tbl-readline-text', deutung.lesezeile),
    el('span', 'myai-tbl-readline-more', blickStand.verstanden ? 'Weniger' : 'So gelesen'));
  rahmenOben.append(lesezeile);
  const datei = tabellen.find(item => item.tabelle === stand.tabelle);
  if (datei?.geaendert) rahmenOben.append(geaendertZeile(host, project, datei));
  if (deutung.hinweis) {
    const hinweis = el('p', 'myai-tbl-notice', deutung.hinweis);
    hinweis.dataset.tblNotice = '';
    rahmenOben.append(hinweis);
  }
  const karte = fragekarte(host, run, deutung, project, ansicht, neuZeichnen);
  if (karte) rahmenOben.append(karte);
  const gleicherAufbau = !stand.gemerkt && datei?.aehnlich && !eigeneWahl.has(schluessel(project, datei))
    && tabellen.find(item => item.tabelle === datei.aehnlich.tabelle);
  if (gleicherAufbau) teile.push(aufbauAngebot(host, project, neuZeichnen, gleicherAufbau, datei));
  teile.push(rahmenOben);
  const antwortKnoten = await antwortKommt;
  if (antwortKnoten) teile.push(antwortKnoten);

  if (nur && !ansicht.eng) {
    const hinweis = el('div', 'myai-tbl-only');
    hinweis.dataset.tblOnly = nur.join(' ');
    hinweis.append(el('span', '', `Nur ${nur.map(art => NUR[art] || art).join(' und ')}: ${zahl(erste.treffer)}`));
    const alle = knopf('Alle Zeilen zeigen', 'myai-tbl-link', async () => {
      ansicht.nur = null;
      await neuZeichnen();
    });
    alle.dataset.tblAll = '';
    hinweis.append(alle);
    teile.push(hinweis);
  }
  if (sichtbar.length < deutung.breite) {
    teile.push(el('p', 'myai-tbl-table-note', `Hier die ersten ${zahl(sichtbar.length)} von ${zahl(deutung.breite)} Spalten.`));
  }

  const flaeche = el('div', `myai-tbl-table-area${blickStand.verstanden ? ' has-understood' : ''}`);
  const block = el('div', 'myai-tbl-table-block');
  const gebaut = tabelleBauen(host, {
    run, zugriff: stand.tabelle, deutung, sichtbar, ansicht, erste, neuZeichnen,
    spalteIst: spalte => spaltenWahl(host, run, deutung, spalte, neuZeichnen),
    zeileIst: (zeile, anker) => zeilenMenue(host, run, deutung, zeile, anker, neuZeichnen),
    kopfzeileIst: anker => kopfMenue(host, run, deutung, anker, neuZeichnen),
  });
  raster.zuruecksetzen = gebaut.zuruecksetzen;
  block.append(gebaut.wirt, gebaut.fuss);
  flaeche.append(block);
  if (blickStand.verstanden) flaeche.append(verstanden(host, run, deutung, project, ansicht, neuZeichnen));
  teile.push(flaeche);
  return teile;
}

// ---------------------------------------------------------------- Daten aktualisieren

// Ablage C: die Datei im MyAI-Ordner wurde außerhalb von MyAI geändert. Die Tabelle bleibt, wie sie war; erst
// „Daten aktualisieren“ nimmt die neue Fassung, mit Vorschau wie jede andere neue Datei. Nie von selbst.
function geaendertZeile(host, project, datei) {
  const zeile = el('p', 'myai-tbl-notice');
  zeile.dataset.tblChanged = '';
  zeile.setAttribute('role', 'status');
  const knopfNeu = knopf('Daten aktualisieren', 'myai-project-btn', async () => {
    knopfNeu.disabled = true;
    try {
      const neu = await offen.get(project).run('aktualisieren-aus-ordner', {tabelle: datei.tabelle});
      await aktualisieren(host, project, merke(datei), {upload: neu.upload, name: neu.name});
    } catch (error) {
      knopfNeu.disabled = false;
      host.notify(error.message);
    }
  });
  knopfNeu.dataset.tblChangedUpdate = '';
  zeile.append(el('span', '', `„${datei.name}“ wurde geändert. `), knopfNeu);
  return zeile;
}

const schluessel = (project, eintrag) => `${project}~${eintrag.quelle}~${eintrag.blatt_id}`;
const merke = (eintrag, von = '') => ({quelle: eintrag.quelle, blatt_id: eintrag.blatt_id, name: eintrag.name,
  blatt: eintrag.blatt, geoeffnet: eintrag.geoeffnet, von});
const tabelleVon = eintrag => ({art: 'tabelle', quelle: eintrag.quelle, blatt_id: eintrag.blatt_id, name: eintrag.name});
const gleich = (a, b) => a.quelle === b.quelle && a.blatt_id === b.blatt_id;
const tagVon = iso => new Date(iso).toLocaleDateString('de-DE', {day: 'numeric', month: 'numeric'});

// Eine Datei, die gebaut ist wie eine ältere Tabelle des Vorhabens (MyAI erkennt es an den Spalten): ein Satz und
// die eine Hauptaktion. Die Vorschau zeigt Zeitraum, Summe und Überschneidung; ersetzt wird erst mit „Übernehmen“.
function aufbauAngebot(host, project, neuZeichnen, alt, neu) {
  const box = el('section', 'myai-tbl-same-build');
  box.dataset.tblSameBuild = alt.name;
  const aktualisieren = knopf('Daten aktualisieren', 'myai-project-btn is-primary', async () => {
    gezeigt.set(project, {art: 'aktualisieren', alt: merke(alt), neu: merke(neu), zuordnung: {}, ausAngebot: true});
    await zeigen(host, project);
  });
  aktualisieren.dataset.tblSameBuildUpdate = '';
  const eigene = knopf('Eigene Tabelle', 'myai-tbl-link', async () => {
    eigeneWahl.add(schluessel(project, neu));
    await neuZeichnen();
  });
  eigene.dataset.tblSameBuildOwn = '';
  box.append(el('p', 'myai-tbl-same-build-text', `Gleicher Aufbau wie „${alt.name}“`), aktualisieren, eigene);
  return box;
}

function aktualisierenWaehlen(host, project, alt, von = '') {
  const picker = document.createElement('input');
  picker.type = 'file';
  picker.hidden = true;
  picker.accept = '.csv,.xlsx';
  picker.dataset.tblUpdateInput = '';
  picker.addEventListener('change', () => {
    const datei = picker.files?.[0];
    picker.remove();
    if (!datei) return;
    if (!istTabelle(datei.name)) host.notify('Hier öffnen sich nur CSV- und Excel-Dateien als Tabelle.');
    else void aktualisieren(host, project, merke(alt, von), {datei, name: datei.name});
  }, {once: true});
  document.body.append(picker);
  picker.click();
}

// Die neue Datei wird angenommen und gelesen wie jede andere (Fortschritt, „Abbrechen“); dieselbe Datei oder eine
// schon offene Tabelle ändert nichts. Danach zeigt der Reiter die Vorschau.
async function aktualisieren(host, project, alt, {datei = null, upload = '', name, blatt}) {
  let vorher;
  try {
    vorher = (await offen.get(project).run('tabellen', {})).tabellen;
  } catch (error) {
    host.notify(error.message);
    return;
  }
  const eintrag = {name, vorgang: null, abbruch: new AbortController(), knoten: null};
  const signal = eintrag.abbruch.signal;
  const onProgress = vorgang => melden(eintrag, vorgang);
  laufend.get(project)?.abbruch.abort();
  ladenZeigen(host, project, eintrag);
  try {
    if (datei) upload = (await host.importTable(project, datei, {signal, onProgress})).upload;
    let antwort = await host.openTable(project, upload, blatt, {signal, onProgress});
    if (antwort.sheets) {
      const passend = antwort.sheets.indexOf(alt.blatt);
      if (passend < 0) {
        gezeigt.set(project, {art: 'aktualisieren-blatt', alt, upload, name, blaetter: antwort.sheets});
        return;
      }
      antwort = await host.openTable(project, upload, passend, {signal, onProgress});
    }
    const neu = {quelle: antwort.table.revision, blatt_id: antwort.table.sheet_key, name: antwort.table.name};
    if (gleich(neu, alt)) {
      gezeigt.set(project, tabelleVon(alt));
      host.notify('Das ist dieselbe Datei wie bisher. Es ändert sich nichts.');
    } else if (vorher.some(item => gleich(item, neu))) {
      gezeigt.set(project, tabelleVon(alt));
      host.notify(`„${neu.name}“ ist schon als eigene Tabelle offen.`);
    } else {
      gezeigt.set(project, {art: 'aktualisieren', alt, neu, zuordnung: {}});
    }
  } catch (error) {
    gezeigt.set(project, tabelleVon(alt));
    host.notify(error.message);
  } finally {
    if (laufend.get(project) === eintrag) laufend.delete(project);
    await zeigen(host, project);
  }
}

function aktualisierenBlatt(host, project, stand) {
  const box = el('section', 'myai-tbl-sheets');
  box.dataset.tblUpdateSheets = '';
  box.append(el('p', '', `In „${stand.name}“ gibt es kein Blatt „${stand.alt.blatt}“. Welches Blatt gehört dazu?`));
  const liste = el('ul', 'myai-tbl-list');
  stand.blaetter.forEach((name, index) => {
    const li = el('li', 'myai-tbl-row');
    const wahl = knopf('', 'myai-tbl-open', () => aktualisieren(host, project, stand.alt,
      {upload: stand.upload, name: stand.name, blatt: index}));
    wahl.dataset.tblSheet = name;
    wahl.append(el('span', '', name));
    li.append(wahl);
    liste.append(li);
  });
  const abbrechen = knopf('Abbrechen', 'myai-project-btn', async () => {
    gezeigt.set(project, tabelleVon(stand.alt));
    await zeigen(host, project);
  });
  box.append(liste, abbrechen);
  return box;
}

// Die Vorschau: was sich ändern würde, Fragen davor, dann „Übernehmen“, „Als eigene Tabelle öffnen“ oder
// „Abbrechen“.
async function vorschauZeichnen(host, project, run, wrap, liste, stand, neuZeichnen) {
  const alt = liste.find(item => gleich(item, stand.alt));
  const neu = liste.find(item => gleich(item, stand.neu));
  if (!alt || !neu) {
    gezeigt.set(project, tabelleVon(stand.alt));
    wrap.append(kopf(host, project, '', liste), fehlt(host, project, alt ? stand.neu : stand.alt));
    return;
  }
  let vorschau;
  try {
    vorschau = await run('aktualisieren-vorschau', {alt: alt.tabelle, neu: neu.tabelle, zuordnung: stand.zuordnung});
  } catch (error) {
    if (error.preparing) {
      vorgangFolgen(host, project, wrap, liste, neu.name, error.preparing, neuZeichnen);
    } else {
      wrap.append(kopf(host, project, '', liste), fehler(host, project, {name: neu.name, text: error.message}));
    }
    return;
  }
  const box = el('section', 'myai-tbl-reading myai-tbl-update');
  box.dataset.tblUpdate = vorschau.lesart;
  box.append(el('h3', 'myai-tbl-update-title', 'Daten aktualisieren'),
    el('p', 'myai-tbl-table-meta', `„${neu.name}“ statt „${alt.name}“ vom ${tagVon(alt.geoeffnet)}`));
  const fakten = el('dl', 'myai-tbl-update-facts');
  for (const zeile of vorschau.zeilen) fakten.append(el('dt', '', zeile.was), el('dd', '', zeile.text));
  box.append(fakten);
  for (const hinweis of vorschau.hinweise) {
    const p = el('p', 'myai-tbl-notice', hinweis);
    p.dataset.tblUpdateNotice = '';
    box.append(p);
  }
  // Ansichten auf der Pinnwand, die aus dieser Tabelle rechnen: mit Häkchen gehen sie zur neuen Datei mit
  // („+0,50 € seit …“), ohne bleiben sie beim alten Stand. Vorgewählt: die, aus der heraus
  // man aktualisiert; ohne eine solche alle.
  const da = vorschau.ansichten.map(item => item.view_id);
  stand.gewaehlt = (stand.gewaehlt ?? (stand.alt.von ? [stand.alt.von] : da)).filter(id => da.includes(id));
  if (vorschau.ansichten.length) {
    const gruppe = el('fieldset', 'myai-tbl-update-views');
    gruppe.dataset.tblUpdateViews = '';
    gruppe.append(el('legend', '', 'Kacheln mit der neuen Datei rechnen'));
    for (const item of vorschau.ansichten) {
      const zeile = el('label', 'myai-tbl-update-view');
      const haken = el('input');
      haken.type = 'checkbox';
      haken.checked = stand.gewaehlt.includes(item.view_id);
      haken.dataset.tblUpdateView = item.titel;
      haken.addEventListener('change', () => {
        stand.gewaehlt = haken.checked ? [...stand.gewaehlt, item.view_id]
          : stand.gewaehlt.filter(id => id !== item.view_id);
      });
      zeile.append(haken, el('span', '', item.titel));
      gruppe.append(zeile);
    }
    box.append(gruppe);
  }
  const frage = vorschau.fragen[0];
  if (frage) {
    const karte = el('section', 'myai-tbl-question');
    karte.dataset.tblQuestion = `aktualisieren-${frage.rolle}`;
    if (vorschau.fragen.length > 1) {
      karte.append(el('p', 'myai-tbl-question-count', `Frage 1 von ${vorschau.fragen.length}`));
    }
    karte.append(el('p', 'myai-tbl-question-text', frage.text));
    const antworten = el('div', 'myai-tbl-answers');
    for (const antwort of frage.antworten) {
      const wahl = knopf(antwort.text, 'myai-project-btn myai-tbl-answer', async () => {
        stand.zuordnung = {...stand.zuordnung, [frage.rolle]: antwort.spalte};
        await neuZeichnen();
      });
      wahl.dataset.tblAnswer = antwort.text;
      antworten.append(wahl);
    }
    karte.append(antworten);
    box.append(karte);
  }
  const zurAlten = async meldung => {
    gezeigt.set(project, tabelleVon(alt));
    if (meldung) host.notify(meldung);
    await zeigen(host, project);
  };
  const verwerfen = (mit = []) => run('aktualisierung', {aktion: 'verwerfen', alt: alt.tabelle, neu: neu.tabelle,
    zurueck: mit.map(item => ({view_id: item.view_id, erwartet: item.revision, ziel: item.vorher}))});
  const aktionen = el('div', 'myai-tbl-answers myai-tbl-update-actions');
  const uebernehmen = knopf('Übernehmen', 'myai-project-btn is-primary', async () => {
    try {
      const ergebnis = await run('aktualisierung', {aktion: 'uebernehmen', alt: alt.tabelle, neu: neu.tabelle,
        erwartet: vorschau.erwartet, lesart: vorschau.lesart, zuordnung: stand.zuordnung, ansichten: stand.gewaehlt});
      const summe = vorschau.zeilen.find(zeile => zeile.was === 'Summe');
      gezeigt.set(project, tabelleVon(neu));
      host.notify(`${ergebnis.meldung}${summe ? ` Summe ${summe.text}.` : ''}`, {undo: async () => {
        try {
          const zurueck = await verwerfen(ergebnis.ansichten);
          await zurAlten(zurueck.meldung.includes('anderswo') ? zurueck.meldung
            : `Wieder die Fassung vom ${tagVon(alt.geoeffnet)}.`);
        } catch (error) {
          host.notify(error.message);
          await zeigen(host, project);
        }
      }});
      await zeigen(host, project);
    } catch (error) {
      host.notify(error.message);
      await neuZeichnen();
    }
  });
  uebernehmen.disabled = vorschau.fragen.length > 0;
  uebernehmen.dataset.tblUpdateTake = '';
  const eigene = knopf('Als eigene Tabelle öffnen', 'myai-project-btn', async () => {
    eigeneWahl.add(schluessel(project, neu));
    gezeigt.set(project, tabelleVon(neu));
    host.notify(`„${neu.name}“ ist jetzt eine eigene Tabelle.`);
    await zeigen(host, project);
  });
  eigene.dataset.tblUpdateOwn = '';
  const abbrechen = knopf('Abbrechen', 'myai-project-btn', async () => {
    if (stand.ausAngebot) { // die Datei lag schon als eigene Tabelle im Vorhaben: sie bleibt
      gezeigt.set(project, tabelleVon(neu));
      host.notify(`Abgebrochen. „${neu.name}“ bleibt eine eigene Tabelle.`);
      await zeigen(host, project);
      return;
    }
    try {
      await verwerfen();
      await zurAlten('Abgebrochen. Die Tabelle bleibt wie bisher.');
    } catch (error) {
      host.notify(error.message);
    }
  });
  abbrechen.dataset.tblUpdateCancel = '';
  aktionen.append(uebernehmen, eigene, abbrechen);
  box.append(aktionen);
  wrap.append(kopf(host, project, '', liste), box);
}

async function bauen(host, project, run, title = () => {}) {
  const liste = (await run('tabellen', {})).tabellen;
  const wrap = el('div', 'myai-tbl-tables');
  wrap.dataset.tblTables = project;
  offen.set(project, {wrap, stand: gezeigt.get(project), run, title});
  let stand = gezeigt.get(project);
  // Ohne eigene Wahl zeigt der Reiter die zuletzt geöffnete Tabelle; eine gewählte, die fehlt, bleibt als fehlend sichtbar.
  const zuletzt = liste.find(item => !item.ersetzt);
  if (!stand && zuletzt) stand = {art: 'tabelle', quelle: zuletzt.quelle, blatt_id: zuletzt.blatt_id, name: zuletzt.name};
  const eintrag = stand?.art === 'tabelle'
    && liste.find(item => item.quelle === stand.quelle && item.blatt_id === stand.blatt_id);
  title(eintrag?.frueher?.title || stand?.name || stand?.alt?.name || '');
  if (!stand) {
    wrap.append(leer(host, project));
  } else if (stand.art === 'laedt') {
    const lauf = laufend.get(project);
    wrap.append(kopf(host, project, '', liste), lauf ? fortschritt(lauf) : leer(host, project));
  } else if (stand.art === 'tabelle' && !eintrag) {
    wrap.append(kopf(host, project, '', liste), fehlt(host, project, stand));
  } else if (stand.art === 'blatt') {
    wrap.append(kopf(host, project, '', liste), blattWahl(host, project, stand));
  } else if (stand.art === 'fehler') {
    wrap.append(kopf(host, project, '', liste), fehler(host, project, stand));
  } else if (stand.art === 'woanders') {
    wrap.append(kopf(host, project, '', liste), woanders(host, project, stand));
  } else if (stand.art === 'aktualisieren-blatt') {
    wrap.append(kopf(host, project, '', liste), aktualisierenBlatt(host, project, stand));
  } else {
    // Nach einer Änderung, einem „Später“ oder „Zeilen zeigen“ zeichnet der Reiter sich selbst neu. Ersetzt wird der
    // Reiter, wie er jetzt dasteht: ein „Rückgängig“ kommt aus einer schon ersetzten Zeichnung.
    const neuZeichnen = async () => {
      const jetzt = offen.get(project)?.wrap || wrap;
      const neu = await bauen(host, project, run, title);
      if (jetzt.isConnected) jetzt.replaceWith(neu);
    };
    if (stand.art === 'aktualisieren') {
      await vorschauZeichnen(host, project, run, wrap, liste, stand, neuZeichnen);
      return wrap;
    }
    try {
      wrap.append(...await tabelleZeigen(host, project, run, {...stand, tabelle: eintrag.tabelle}, liste, neuZeichnen,
        title));
    } catch (error) {
      if (error.preparing) {
        vorgangFolgen(host, project, wrap, liste, stand.name, error.preparing, neuZeichnen);
      } else {
        wrap.replaceChildren(kopf(host, project, '', liste), fehler(host, project, {name: stand.name,
          text: error.message}));
      }
    }
  }
  return wrap;
}

// ---------------------------------------------------------------- Der Reiter einer gemerkten Ansicht (14c)

// Je Kachel der Reiter, wie er zuletzt gezeichnet wurde (für ein „Rückgängig“ aus einer schon ersetzten Zeichnung).
const gemerkteReiter = new Map();

// Liegt die Datei hier, ist es die Tabelle mit genau dieser Antwort darüber (MyAI rechnet sie neu); sonst zeigt der
// Reiter das gespeicherte Ergebnis mit seinem Stand.
async function gemerktBauen(host, project, run, title, kachelId) {
  const wrap = el('div', 'myai-tbl-tables');
  wrap.dataset.tblTables = project;
  wrap.dataset.tblViewTab = kachelId;
  gemerkteReiter.set(`${project}~${kachelId}`, wrap);
  const neuZeichnen = async () => {
    const jetzt = gemerkteReiter.get(`${project}~${kachelId}`) || wrap;
    const neu = await gemerktBauen(host, project, run, title, kachelId);
    if (jetzt.isConnected) jetzt.replaceWith(neu);
  };
  let info;
  try {
    info = await run('ansicht', {kachel: kachelId});
  } catch (error) {
    wrap.append(el('p', 'myai-tbl-notice', error.message));
    return wrap;
  }
  const gemerkt = info.ansicht;
  title(gemerkt.titel);
  if (!info.tabelle) {
    wrap.append(gespeichert(host, info));
    if (info.nachziehbar) wrap.append(nachziehenKnopf(host, run, gemerkt, neuZeichnen));
    else if (info.neu_anlegen) wrap.append(el('p', 'myai-tbl-notice', info.neu_anlegen));
    return wrap;
  }
  const liste = (await run('tabellen', {})).tabellen;
  const stand = {art: 'tabelle', quelle: gemerkt.quelle.revision, blatt_id: gemerkt.quelle.blatt_id,
    name: gemerkt.quelle.name, tabelle: info.tabelle, gemerkt: kachelId};
  const ansicht = ansichtVon(project, stand);
  // Die Wahl der Ansicht gilt beim ersten Öffnen und wenn sie anderswo geändert wurde; sonst bleibt, was man gerade
  // ausprobiert (dann heißt die Hauptaktion „Änderung behalten“).
  if (!ansicht.gemerkt || ansicht.gemerkt.current !== gemerkt.current) {
    ansicht.gewuenscht = {...gemerkt.wahl};
    ansicht.eng = null;
  }
  ansicht.gemerkt = {id: gemerkt.id, kachel: gemerkt.kachel, current: gemerkt.current, titel: gemerkt.titel,
    wahl: gemerkt.wahl, veraenderung: info.veraenderung || null};
  try {
    wrap.append(...await tabelleZeigen(host, project, run, stand, liste, neuZeichnen, title));
  } catch (error) {
    if (error.preparing) vorgangFolgen(host, project, wrap, liste, stand.name, error.preparing, neuZeichnen);
    else wrap.replaceChildren(gespeichert(host, info), el('p', 'myai-tbl-notice', error.message));
  }
  return wrap;
}

// Paket 15: eine beim Aktualisieren stehen gebliebene Ansicht rechnet auf Wunsch mit der neuen Datei („Rückgängig“
// holt den alten Stand zurück). Geht das nicht von selbst (Spalten nicht wiedergefunden, Lesart weg), steht statt des
// Knopfes der Satz „Bitte neu anlegen“ (gleich vorab, wenn MyAI es schon weiß: ``neu_anlegen``).
function nachziehenKnopf(host, run, gemerkt, neuZeichnen) {
  const knopfNode = knopf('Auf die neuen Daten bringen', 'myai-project-btn is-primary myai-tbl-view-carry', async () => {
    try {
      const out = await run('ansicht-nachziehen', {view_id: gemerkt.id, erwartet: gemerkt.current});
      await neuZeichnen();
      host.notify(out.meldung, {undo: async () => {
        await run('ansicht-zurueck', {view_id: gemerkt.id, erwartet: out.revision, ziel: out.vorher})
          .catch(error => host.notify(error.message));
        await neuZeichnen();
      }});
    } catch (error) {
      // Geht es doch nicht von selbst (409), steht statt des Knopfes der Satz „Bitte neu anlegen“.
      if (error.status === 409 && error.message.includes('Bitte neu anlegen')) {
        knopfNode.replaceWith(el('p', 'myai-tbl-notice', error.message));
      } else {
        host.notify(error.message);
      }
    }
  });
  knopfNode.dataset.tblViewCarry = gemerkt.kachel;
  return knopfNode;
}

/** Der Reiter eines Projekts (er heißt nach der Datei): die zuletzt geöffnete Tabelle, die Blattwahl oder der Fehler.
 * Mit ``tile`` der Reiter einer gemerkten Ansicht (er heißt wie ihre Kachel), mit „alle“ der Reiter „Alle Ansichten“. */
export async function ansicht(host, {element, project, run, title, tile = ''}) {
  if (tile === 'alle') {
    element.replaceChildren(await alleAnsichten(host, {project, run, title}));
    return;
  }
  element.replaceChildren(tile ? await gemerktBauen(host, project, run, title, tile) : await bauen(host, project, run,
    title));
}
