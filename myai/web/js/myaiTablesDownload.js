// Herunterladen (14c) im Menü „⋯“ der Antwort: Ergebnis als Excel · Ergebnis als CSV · Grafik als Bild · Buchungen
// als Excel · Buchungen als CSV. Die Dateien schreibt MyAI als Vorgang (Befehl export) aus genau der Fassung, die die
// Antwort zeigt; dauert es, steht unter der Antwort eine Zeile mit Fortschritt und „Abbrechen“ (wie beim Öffnen,
// A3), danach sagt MyAI, wo die Datei liegt. Das Bild zeichnet MyAI aus denselben Zahlen wie die Seite
// (host.saveImage); die Seite rechnet nichts.

import { zahl } from './myaiTablesModel.js?v=20261219v4';

const WAEHRUNG = {EUR: '€', USD: '$', GBP: '£', CHF: 'CHF'};
const MAX_BILD_ZEILEN = 60;
const ZEIGEN_MS = 600;  // schneller fertig: keine Fortschrittszeile, nur die Meldung
const laufend = new WeakMap();  // Antwort → {abbruch, name, vorgang, zeile, text}

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

const zwei = wert => String(wert).padStart(2, '0');

/** „14.12.2026, 14:02“ aus dem Stand einer Antwort (Mikrosekunden seit 1970), in der Ortszeit des Geräts. */
export function standText(mikro) {
  const tag = new Date(Math.floor(mikro / 1000));
  return `${tag.getDate()}.${tag.getMonth() + 1}.${tag.getFullYear()}, ${zwei(tag.getHours())}:${zwei(tag.getMinutes())}`;
}

/** Der Dateiname des Bildes: wie MyAI Excel und CSV benennt („… – Stand 2026-12-14 14-02.png“), an einer Kachel nach
 * ihr. */
export function bildName(ergebnis, titel = ergebnis.titel) {
  const tag = new Date(Math.floor(ergebnis.stand / 1000));
  const stand = `${tag.getFullYear()}-${zwei(tag.getMonth() + 1)}-${zwei(tag.getDate())} `
    + `${zwei(tag.getHours())}-${zwei(tag.getMinutes())}`;
  return `${titel} – Stand ${stand}.png`;
}

/**
 * Was auf dem Bild einer Antwort steht (Form von host.saveImage): Titel, Einheit mit der Zeile der Antwort, Marken,
 * die Grafik (``grafik``, Form von host.chart) oder die Zahlen als Tabelle, unten „Stand: … · Datei“. Null, wenn die
 * Tabelle mehr als 60 Zeilen hätte: dann gibt es Excel und CSV.
 */
export function bildVon(ergebnis, grafik) {
  const einheit = WAEHRUNG[ergebnis.gesamt.einheit];
  const zeilen = [[einheit && `Beträge in ${einheit}`, ergebnis.zeile].filter(Boolean).join(' · ').slice(0, 400)];
  if (ergebnis.marken.length) zeilen.push(ergebnis.marken.map(marke => marke.text).join(' · ').slice(0, 400));
  const fuss = `Stand: ${standText(ergebnis.stand)} · ${ergebnis.quelle.name}`.slice(0, 240);
  const titel = ergebnis.titel.slice(0, 240);
  if (grafik) return {titel, zeilen, fuss, grafik};
  const tabelle = [...ergebnis.gruppen.map(gruppe => [gruppe.name, gruppe.text]), ['Gesamt', ergebnis.gesamt.text]];
  return tabelle.length <= MAX_BILD_ZEILEN ? {titel, zeilen, fuss, tabelle} : null;
}

/** Was die Fortschrittszeile sagt: wartet, oder „„…xlsx“ wird erstellt … 12.000 von 200.000 Zeilen“. */
export function fortschrittText(name, vorgang) {
  if (!vorgang || vorgang.state === 'waiting') return 'Wartet, bis eine andere Datei fertig ist …';
  const weit = vorgang.total ? ` ${zahl(vorgang.rows)} von ${zahl(vorgang.total)} Zeilen` : '';
  return `„${name}“ wird erstellt …${weit}`;
}

function melden(eintrag, vorgang) {
  eintrag.vorgang = vorgang;
  if (eintrag.text) eintrag.text.textContent = fortschrittText(eintrag.name, vorgang);
  if (eintrag.zeile) eintrag.zeile.dataset.tblProgress = vorgang?.state || 'waiting';
}

// Dieselbe Zeile wie beim Öffnen einer Datei: Text links, „Abbrechen“ rechts (am Handy darunter).
function zeile(eintrag) {
  const knoten = el('div', 'myai-tbl-progress');
  knoten.dataset.tblDownload = '';
  knoten.setAttribute('role', 'status');
  knoten.setAttribute('aria-live', 'polite');
  const text = el('p', 'myai-tbl-progress-text', fortschrittText(eintrag.name, eintrag.vorgang));
  const abbrechen = el('button', 'myai-project-btn myai-tbl-progress-cancel', 'Abbrechen');
  abbrechen.type = 'button';
  abbrechen.dataset.tblCancel = '';
  abbrechen.addEventListener('click', () => {
    abbrechen.disabled = true;
    eintrag.abbruch.abort();
  });
  knoten.append(text, abbrechen);
  Object.assign(eintrag, {zeile: knoten, text});
  melden(eintrag, eintrag.vorgang);
  return knoten;
}

/** Die Fortschrittszeile eines laufenden Downloads dieser Antwort, damit sie nach dem Neuzeichnen bleibt. */
export function laufendeZeile(box) {
  const eintrag = laufend.get(box);
  return eintrag?.zeile ? [eintrag.zeile] : [];
}

async function datei(host, {run, projekt, box, eingabe}) {
  if (laufend.has(box)) {
    host.notify('Es wird schon eine Datei erstellt.');
    return;
  }
  const eintrag = {abbruch: new AbortController(), name: '', vorgang: null};
  laufend.set(box, eintrag);
  const zeigen = setTimeout(() => box.isConnected && box.append(zeile(eintrag)), ZEIGEN_MS);
  try {
    const vorgang = await run('export', eingabe);
    eintrag.name = vorgang.name;
    melden(eintrag, vorgang);
    await host.saveExport(projekt, vorgang, {signal: eintrag.abbruch.signal, onProgress: neu => melden(eintrag, neu)});
  } catch (error) {
    if (error.cancelled) host.notify('Herunterladen abgebrochen.');
    else if (!error.said) host.notify(error.message);
  } finally {
    clearTimeout(zeigen);
    eintrag.zeile?.remove();
    laufend.delete(box);
  }
}

async function bildSpeichern(host, bild, name) {
  try {
    await host.saveImage(bild, name);
  } catch (error) {
    host.notify(error.message || 'Das Bild ließ sich nicht erstellen.');
  }
}

/**
 * Öffnet das Menü „Herunterladen“ an ``anker``. ``wahl`` ist die Auswahl, Rechnung und Darstellung der gezeigten
 * Antwort, ``ergebnis`` ihr Ergebnis, ``grafik`` ihre Grafikdaten (null, wenn sie als Tabelle steht); ``box`` die
 * Antwort, unter der die Fortschrittszeile steht. ``gemerkt``: die Kachel ({id, current, titel}), wenn die Antwort
 * genau so auf der Pinnwand liegt; dann schreibt MyAI genau diese Fassung und benennt die Datei nach der Kachel.
 */
export function herunterladen(host, anker, {run, projekt, zugriff, wahl, ergebnis, grafik, box, gemerkt = null}) {
  const eingabe = {tabelle: zugriff, auswahl: wahl.auswahl, rechnung: wahl.rechnung, darstellung: wahl.darstellung,
    ...(gemerkt ? {view_id: gemerkt.id, view_revision: gemerkt.current} : {})};
  const als = (format, umfang) => () => datei(host, {run, projekt, box, eingabe: {...eingabe, format, umfang}});
  const bild = bildVon(ergebnis, grafik);
  host.menu(anker, [
    {label: 'Ergebnis als Excel', run: als('xlsx', 'ergebnis')},
    {label: 'Ergebnis als CSV', run: als('csv', 'ergebnis')},
    ...(bild ? [{label: grafik ? 'Grafik als Bild' : 'Tabelle als Bild',
      run: () => bildSpeichern(host, bild, bildName(ergebnis, gemerkt?.titel))}] : []),
    {label: 'Buchungen als Excel', run: als('xlsx', 'buchungen')},
    {label: 'Buchungen als CSV', run: als('csv', 'buchungen')},
  ], {title: 'Herunterladen', label: 'Herunterladen', sheet: true});
}
