// Eine Grafik aus fertigen Zahlen für Seiten von Paketen (host.chart): Säulen und Linien (auch mehrere Reihen,
// Säulen gestapelt), waagerechte Balken, Raster Wochentag × Tageszeit, Zeitleiste, Ring für Anteile und die kleine Verlaufslinie
// einer Kachel, jeweils in einer festen, geprüften Form (myaiChartForm.js). Fehlt ein Wert (null), bleibt eine Lücke mit
// „keine Daten“, nie eine 0; angefangene Abschnitte (Monat ab dem 7.) sind heller; Ziel und Vorjahr sind gestrichelte
// Linien mit Text darunter. Gerechnet und gerundet wird vorher; hier wird nur gezeichnet, mit dem vorhandenen
// ECharts-Build (wie myaiChatCharts.js). Farben und Schrift kommen aus tokens.css, hell und dunkel.

import {ARTEN, MAX_PUNKTE, anteilText, beschreibung, ersatzTabelle, gueltig, zahlText, zeilenText} from './myaiChartForm.js?v=20261222v2';
import {farbenJeReihe, hoeheFuer, optionen, reihenFarben} from './myaiChartOptions.js?v=20261222v2';
import {EIGENE_ARTEN, eigenLayout, eigenMalen, eigenTreffer, legendeLayout, legendeMalen, lesbarAuf, mischen, ringListeMalen}
  from './myaiChartPaint.js?v=20261222v2';

export {ARTEN, MAX_PUNKTE, beschreibung, ersatzTabelle, gueltig, hoeheFuer, optionen, zahlText, zeilenText};

const istObjekt = wert => !!wert && typeof wert === 'object' && !Array.isArray(wert);
const nurSchluessel = (wert, erlaubt) => Object.keys(wert).every(key => erlaubt.includes(key));
const text = (wert, max = 130) => typeof wert === 'string' && wert.length > 0 && wert.length <= max
  && !/[\x00-\x1f\x7f]/.test(wert);

let laden;
function bibliothek() {
  if (window.echarts) return Promise.resolve(window.echarts);
  if (!laden) laden = new Promise((fertig, fehler) => {
    const script = document.createElement('script');
    script.src = '/static/lib/echarts.simple.min.js?v=6.1.0';
    script.onload = () => fertig(window.echarts);
    script.onerror = () => { laden = null; fehler(new Error('Grafik nicht verfügbar')); };
    document.head.append(script);
  });
  return laden;
}

// ---------------------------------------------------------------- Farben aus tokens.css

// Die Reihenfolge der Farben für mehrere Reihen und Teile; die Legende benutzt dieselben Namen (myai.css).
export const FARB_TOKENS = ['--myai-magenta', '--myai-amber', '--myai-model', '--myai-success', '--myai-danger'];
const FARB_SONST = ['#34a8c9', '#e0a862', '#b99cf2', '#6cc78c', '#e4737c'];
let probe;

/** Eine Farbe aus tokens.css als #rrggbb (auch ``color-mix(…)`` und Namen werden aufgelöst), sonst ``sonst``. */
function farbe(wert, sonst) {
  try {
    probe ??= Object.assign(document.createElement('canvas'), {width: 1, height: 1}).getContext('2d', {willReadFrequently: true});
    probe.clearRect(0, 0, 1, 1);
    probe.fillStyle = wert;
    probe.fillRect(0, 0, 1, 1);
    const [r, g, b, a] = probe.getImageData(0, 0, 1, 1).data;
    return a ? `#${[r, g, b].map(teil => teil.toString(16).padStart(2, '0')).join('')}` : sonst;
  } catch {
    return sonst;
  }
}

function hintergrund(element) {
  for (let knoten = element; knoten; knoten = knoten.parentElement) {
    const grund = getComputedStyle(knoten).backgroundColor;
    if (grund && !/^rgba\(.*,\s*0\)$|^transparent$/.test(grund)) return grund;
  }
  return getComputedStyle(document.documentElement).getPropertyValue('--myai-surface').trim() || '#0f1c2b';
}

function thema(element) {
  const stil = getComputedStyle(element);
  const token = (name, sonst) => stil.getPropertyValue(name).trim() || sonst;
  const reihen = FARB_TOKENS.map((name, nr) => farbe(token(name, FARB_SONST[nr]), FARB_SONST[nr]));
  return {
    tinte: farbe(stil.color, '#eaf3fa'), schrift: stil.fontFamily, groesse: parseFloat(stil.fontSize) * 0.85,
    akzent: reihen[0], linie: farbe(token('--myai-line', '#1f3346'), '#1f3346'),
    leise: farbe(token('--myai-muted', '#a8bed2'), '#a8bed2'), reihen, gut: reihen[3], schlecht: reihen[4],
    grund: farbe(hintergrund(element), '#0f1c2b'),
  };
}

/** Die Farben für weißes Papier: die der Seite, soweit sie dort lesbar sind, helle etwas abgedunkelt. */
function papierThema(groesse = null) {
  const stil = getComputedStyle(document.body);
  const token = name => stil.getPropertyValue(name).trim();
  const lesbar = wert => (lesbarAuf(wert, '#fff', '#000') === '#fff' ? wert : mischen(wert, '#000', 0.4));
  const reihen = FARB_TOKENS.map((name, nr) => lesbar(farbe(token(name) || FARB_SONST[nr], FARB_SONST[nr])));
  return {
    tinte: farbe(token('--paper-ink'), '#111111'), schrift: stil.fontFamily, groesse: groesse ?? parseFloat(stil.fontSize),
    akzent: reihen[0], linie: '#c8c8c8', leise: '#666666', reihen, gut: reihen[3], schlecht: reihen[4],
    grund: farbe(token('--paper'), '#ffffff'),
  };
}

// ---------------------------------------------------------------- Auf der Seite

const el = (name, klasse, inhalt) => {
  const knoten = document.createElement(name);
  if (klasse) knoten.className = klasse;
  if (inhalt !== undefined) knoten.textContent = inhalt;
  return knoten;
};

/** Die Zahlen als Tabelle (Ersatz, wenn ECharts fehlt). */
export function tabelleElement(daten) {
  const {kopf, zeilen} = ersatzTabelle(daten);
  const tabelle = el('table', 'myai-chart-table');
  tabelle.append(el('caption', 'myai-chart-table-title', daten.titel));
  const thead = el('thead');
  const kopfZeile = el('tr');
  for (const name of kopf) kopfZeile.append(el('th', '', name));
  thead.append(kopfZeile);
  const tbody = el('tbody');
  for (const zeile of zeilen) {
    const tr = el('tr');
    zeile.forEach((zelle, nr) => tr.append(el(nr ? 'td' : 'th', '', zelle)));
    tbody.append(tr);
  }
  tabelle.append(thead, tbody);
  return tabelle;
}

const farbNummer = (daten, nr) => {
  let eigene = -1;
  for (let i = 0; i <= nr; i += 1) if (!daten.reihen[i].davor) eigene += 1;
  return Math.max(eigene, 0) % FARB_TOKENS.length;
};

function legendeFuer(daten, {umschalten, antippen}) {
  const legende = el('div', 'myai-chart-legend');
  if (daten.linien?.length) {
    for (const linie of daten.linien) legende.append(el('span', 'myai-chart-legend-line', linie.text));
  } else if (daten.reihen?.length > 1) {
    legende.setAttribute('role', 'group');
    legende.setAttribute('aria-label', 'Anzeigen');
    daten.reihen.forEach((reihe, nr) => {
      const knopf = el('button', 'myai-chart-legend-item');
      knopf.type = 'button';
      knopf.setAttribute('aria-pressed', 'true');
      const marke = el('span', `myai-chart-swatch${reihe.davor ? ' is-before' : ''}${daten.art === 'saeulen' ? ' is-box' : ''}`);
      marke.dataset.reihe = String(farbNummer(daten, nr));
      knopf.append(marke, el('span', '', reihe.name));
      knopf.addEventListener('click', () => umschalten(nr, knopf));
      legende.append(knopf);
    });
  } else if (daten.art === 'ring') {
    legende.classList.add('is-list');
    daten.teile.forEach((teil, nr) => {
      const knopf = el('button', 'myai-chart-legend-item');
      knopf.type = 'button';
      const marke = el('span', 'myai-chart-swatch is-box');
      marke.dataset.reihe = teil.sonstige ? 'rest' : String(nr % FARB_TOKENS.length);
      knopf.append(marke, el('span', 'myai-chart-legend-name', teil.name),
        el('span', 'myai-chart-legend-value', zeilenText(daten, nr).slice(teil.name.length + 2)));
      knopf.addEventListener('click', () => antippen(nr));
      legende.append(knopf);
    });
  }
  return legende;
}

/**
 * Zeichnet ``daten`` in ``element`` und hält die Grafik bei Größenänderungen und beim Wechsel zwischen hell und
 * dunkel passend. ``antippen(index)`` bekommt den Punkt, dessen Säule, Punkt, Balken, Feld, Teil oder Achsenname
 * angetippt wurde (nur Punkte mit Wert; im Raster ist ``index`` Zeile × Spaltenzahl + Spalte). ``kopf`` schreibt
 * Titel und Untertitel über die Grafik. Ergebnis: ein Versprechen auf ``true`` (gezeichnet) oder ``false`` (ECharts
 * fehlt: im Element steht dann die Tabelle der Zahlen).
 */
export async function zeichnen(element, daten, {antippen, kopf = false} = {}) {
  if (!gueltig(daten)) throw new TypeError('Diese Grafikdaten haben nicht die feste Form.');
  const klein = daten.klein === true || daten.art === 'verlauf';
  const flaeche = el('div', klein ? 'myai-chart-plot is-small' : 'myai-chart-plot');
  flaeche.setAttribute('role', 'img');
  flaeche.setAttribute('aria-label', beschreibung(daten));
  const ueber = [];
  if (kopf && !klein) {
    ueber.push(el('h3', 'myai-chart-title', daten.titel));
    if (daten.untertitel) ueber.push(el('p', 'myai-chart-sub', daten.untertitel));
  }
  const aus = new Set();
  let grafik = null;
  let breite = 0;
  const zeile = el('p', 'myai-chart-readout');
  zeile.hidden = true;
  zeile.setAttribute('aria-live', 'polite');
  const hatWert = index => {
    if (daten.art === 'ring') return true;
    if (daten.art === 'raster') return daten.zellen[Math.floor(index / daten.spalten.length)][index % daten.spalten.length] !== null;
    if (daten.art === 'zeitleiste') return true;
    if (daten.reihen) return daten.reihen.some((reihe, nr) => !aus.has(nr) && reihe.werte[index] !== null);
    return daten.punkte[index].wert !== null;
  };
  const wahl = index => {
    zeile.textContent = zeilenText(daten, index, [...aus]);
    zeile.hidden = false;
    if (hatWert(index)) antippen?.(index);
  };
  const legende = klein ? el('div') : legendeFuer(daten, {
    antippen: wahl,
    umschalten: (nr, knopf) => {
      if (!aus.has(nr) && aus.size === daten.reihen.length - 1) return;  // eine Reihe bleibt immer sichtbar
      if (aus.has(nr)) aus.delete(nr); else aus.add(nr);
      knopf.setAttribute('aria-pressed', String(!aus.has(nr)));
      zeile.hidden = true;
      malen();
    },
  });
  element.replaceChildren(...ueber, flaeche, ...(legende.childElementCount ? [legende] : []), ...(klein ? [] : [zeile]));
  // Das Raster und die Zeitleiste zeichnet MyAI selbst auf eine Leinwand (der kleine ECharts-Build hat sie nicht); alles andere ECharts.
  const eigen = EIGENE_ARTEN.includes(daten.art);
  let engine;
  if (!eigen) {
    try {
      engine = await bibliothek();
    } catch {
      element.replaceChildren(...(klein ? [] : [tabelleElement(daten)]));
      return false;
    }
  }
  let farben = null;
  let eigenNr = null;
  const leinwand = eigen ? el('canvas') : null;
  function malen() {
    if (!grafik && !eigen) return;
    farben = thema(element);
    if (eigen) {
      const stift = leinwand.getContext('2d');
      stift.font = `400 ${farben.groesse}px ${farben.schrift}`;
      const hoehe = eigenLayout(daten, breite, farben, text => stift.measureText(text).width).hoehe;
      const dichte = window.devicePixelRatio || 1;
      leinwand.width = Math.round(breite * dichte);
      leinwand.height = Math.round(hoehe * dichte);
      Object.assign(leinwand.style, {width: `${breite}px`, height: `${hoehe}px`, display: 'block'});
      flaeche.style.height = `${hoehe}px`;
      stift.setTransform(dichte, 0, 0, dichte, 0, 0);
      eigenNr = eigenMalen(stift, daten, farben, breite);
      return;
    }
    const hoehe = hoeheFuer(daten, breite, farben);
    if (hoehe && flaeche.style.height !== `${hoehe}px`) {
      flaeche.style.height = `${hoehe}px`;
      grafik.resize();
    }
    grafik.setOption(optionen(daten, farben, breite, {aus: [...aus]}), true);
  }
  // Welcher Punkt liegt unter dem Finger? Auf der Achse (Säulen, Linien, Balken) oder im Raster.
  const treffer = (x, y) => {
    if (eigen) return eigenNr ? eigenTreffer(eigenNr, x, y, daten) : -1;
    const waagerecht = daten.art === 'balken';
    const anzahl = daten.punkte.length;
    const achse = waagerecht ? {yAxisIndex: 0} : {xAxisIndex: 0};
    const lage = waagerecht ? y : x;
    const index = Math.round(grafik.convertFromPixel(achse, lage));
    const [vorn, hinten] = [-0.5, anzahl - 0.5].map(stelle => grafik.convertToPixel(achse, stelle));
    return index >= 0 && index < anzahl && lage >= Math.min(vorn, hinten) - 1 && lage <= Math.max(vorn, hinten) + 1
      ? index : -1;
  };
  // Gezeichnet wird, sobald die Fläche im Bild ist und eine Breite hat (die Seite hängt sie oft erst danach ein).
  // (Ein Bild später, damit die Höhe, die malen() setzt, nicht in die Meldung „ResizeObserver loop“ läuft.)
  let bereit = false;
  const anpassen = () => {
    if (bereit && !flaeche.isConnected) {
      beobachter.disconnect();
      umschlag.disconnect();
      grafik?.dispose();
      return;
    }
    const jetzt = flaeche.clientWidth;
    if (!jetzt || jetzt === breite) return;
    breite = jetzt;
    if (eigen) {
      if (!bereit) {
        flaeche.append(leinwand);
        leinwand.addEventListener('click', ereignis => {
          const box = leinwand.getBoundingClientRect();
          const index = treffer(ereignis.clientX - box.left, ereignis.clientY - box.top);
          if (index >= 0) wahl(index);
        });
      }
    } else if (grafik) {
      grafik.resize();
    } else {
      grafik = engine.init(flaeche, null, {renderer: 'canvas'});
      if (daten.art === 'ring') {
        grafik.on('click', ereignis => { if (ereignis.seriesType === 'pie') wahl(ereignis.dataIndex); });
      } else if (!klein) {
        grafik.getZr().on('click', ereignis => {
          const index = treffer(ereignis.offsetX, ereignis.offsetY);
          if (index >= 0) wahl(index);
        });
      }
    }
    bereit = true;
    malen();
  };
  const beobachter = new ResizeObserver(() => requestAnimationFrame(anpassen));
  // Wechselt die Seite zwischen hell und dunkel, wird mit den neuen Farben noch einmal gezeichnet.
  const umschlag = new MutationObserver(() => {
    if (!flaeche.isConnected) return;
    malen();
  });
  umschlag.observe(document.documentElement, {attributes: true, attributeFilter: ['class', 'style', 'data-myai-studio-theme']});
  beobachter.observe(flaeche);
  return true;
}

/**
 * Die Grafik auf eine Leinwand in doppelter Auflösung, auf Papierfarben: ECharts für Säulen, Linien, Balken, Ring und
 * Verlauf, das Raster, die Zeitleiste und die Legende (Reihen, Teile) malt MyAI dazu. Ergebnis: {leinwand, hoehe} (Höhe in Pixeln).
 */
async function grafikLeinwand(daten, papier, breite, standardHoehe) {
  const dichte = 2;
  const maler = (b, h) => {
    const leinwand = Object.assign(document.createElement('canvas'), {width: b * dichte, height: h * dichte});
    const stift = leinwand.getContext('2d');
    stift.scale(dichte, dichte);
    stift.fillStyle = papier.grund;
    stift.fillRect(0, 0, b, h);
    return {leinwand, stift};
  };
  const messblatt = document.createElement('canvas').getContext('2d');
  messblatt.font = `400 ${papier.groesse}px ${papier.schrift}`;
  const messen = text => messblatt.measureText(text).width;
  if (EIGENE_ARTEN.includes(daten.art)) {
    const hoehe = eigenLayout(daten, breite, papier, messen).hoehe;
    const {leinwand, stift} = maler(breite, hoehe);
    eigenMalen(stift, daten, papier, breite);
    return {leinwand, hoehe};
  }
  const engine = await bibliothek();
  const zeichnenEcharts = async (b, h) => {
    const grafik = engine.init(document.createElement('div'), null, {width: b, height: h, renderer: 'canvas'});
    try {
      grafik.setOption(optionen(daten, papier, b, {bild: true}), true);
      return grafik.renderToCanvas({pixelRatio: dichte, backgroundColor: papier.grund});
    } finally {
      grafik.dispose();
    }
  };
  if (daten.art === 'ring') {
    // Links der Ring (mit der Zahl in der Mitte), rechts die Liste der Teile.
    const seite = 240;
    const {leinwand, stift} = maler(breite, seite);
    stift.drawImage(await zeichnenEcharts(seite, seite), 0, 0, seite, seite);
    const farben = reihenFarben(papier);
    const eintraege = daten.teile.map((teil, nr) => ({name: teil.name, wert: anteilText(daten, teil),
      farbe: teil.sonstige ? papier.leise : farben[nr % farben.length]}));
    const zeilen = Math.round(papier.groesse * 2.1) * eintraege.length;
    ringListeMalen(stift, eintraege, seite + 24, (seite - zeilen) / 2, breite - seite - 32, papier);
    return {leinwand, hoehe: seite};
  }
  const hoehe = hoeheFuer(daten, breite, papier) ?? standardHoehe;
  const farben = daten.reihen?.length > 1 ? farbenJeReihe(daten.reihen, reihenFarben(papier)) : null;
  const legende = farben ? legendeLayout(daten.reihen.map((reihe, nr) => ({name: reihe.name, farbe: farben[nr].farbe,
    davor: reihe.davor, kasten: daten.art === 'saeulen'})), breite, papier, messen) : null;
  const oben = legende ? legende.hoehe : 0;
  const {leinwand, stift} = maler(breite, hoehe + oben);
  if (legende) legendeMalen(stift, legende, papier);
  stift.drawImage(await zeichnenEcharts(breite, hoehe), 0, oben, breite, hoehe);
  return {leinwand, hoehe: hoehe + oben};
}

/**
 * Die Grafik als Bild für ein Dokument (host.createDocument): auf Papierfarben, in Druckbreite, auch aus einem
 * verborgenen Reiter; Reihen und Teile tragen ihre Legende im Bild. Ergebnis: ein PNG-Blob.
 */
export async function bild(daten, {breite = 800, hoehe = 360} = {}) {
  if (!gueltig(daten) || daten.klein) throw new TypeError('Diese Grafikdaten haben nicht die feste Form.');
  const {leinwand} = await grafikLeinwand(daten, papierThema(), breite, hoehe);
  const blob = await new Promise(fertig => leinwand.toBlob(fertig, 'image/png'));
  if (!blob) throw new Error('Das Bild der Grafik konnte nicht erstellt werden.');
  return blob;
}

// ---------------------------------------------------------------- Als Bild (14c Herunterladen)
//
// Eine Antwort als PNG: Titel, darunter Einheit, Zeitraum und Marken, die Grafik (oder die Zahlen als Tabelle bis
// ``MAX_BILD_ZEILEN`` Zeilen) und „Stand: … · Datei“. Immer gleich groß und auf weißem Papier (--paper, --paper-ink),
// am Handy wie am PC; gezeichnet mit denselben Optionen wie auf der Seite.

export const MAX_BILD_ZEILEN = 60;
const BILD_BREITE = 960;
const BILD_RAND = 32;
const GRAFIK_HOEHE = 360;

/** Ob ein Bild in der festen Form ist: ``titel``, bis drei ``zeilen``, ``fuss`` und entweder ``grafik`` (Form von
 * ``gueltig``) oder ``tabelle`` ([[Name, Wert]], bis ``MAX_BILD_ZEILEN``). */
export function bildGueltig(bild) {
  if (!istObjekt(bild) || !nurSchluessel(bild, ['titel', 'zeilen', 'fuss', 'grafik', 'tabelle'])) return false;
  if (!text(bild.titel, 240) || !text(bild.fuss, 240)) return false;
  if (!Array.isArray(bild.zeilen) || bild.zeilen.length > 3 || !bild.zeilen.every(zeile => text(zeile, 400))) return false;
  if ((bild.grafik === undefined) === (bild.tabelle === undefined)) return false;
  if (bild.grafik !== undefined) return gueltig(bild.grafik);
  return Array.isArray(bild.tabelle) && bild.tabelle.length > 0 && bild.tabelle.length <= MAX_BILD_ZEILEN
    && bild.tabelle.every(zeile => Array.isArray(zeile) && zeile.length === 2 && zeile.every(zelle => text(zelle)));
}

/** Was auf dem Bild steht, von oben nach unten: [{art, text}] (titel, zeile, grafik, legende, tabelle, fuss). */
export function bildTeile(bild) {
  const teile = [{art: 'titel', text: bild.titel}, ...bild.zeilen.map(zeile => ({art: 'zeile', text: zeile}))];
  if (bild.grafik) {
    teile.push({art: 'grafik', text: bild.grafik.titel});
    for (const linie of bild.grafik.linien || []) teile.push({art: 'legende', text: `– – ${linie.text}`});
  } else {
    for (const [name, wert] of bild.tabelle) teile.push({art: 'tabelle', text: name, wert});
  }
  teile.push({art: 'fuss', text: bild.fuss});
  return teile;
}

function umbrechen(stift, inhalt, breite) {
  const zeilen = [];
  let zeile = '';
  for (const wort of inhalt.split(' ')) {
    const neu = zeile ? `${zeile} ${wort}` : wort;
    if (zeile && stift.measureText(neu).width > breite) {
      zeilen.push(zeile);
      zeile = wort;
    } else {
      zeile = neu;
    }
  }
  return [...zeilen, zeile];
}

/** Zeichnet ``bild`` (``bildGueltig``) und gibt das PNG als Blob; wirft, wenn ECharts fehlt oder das Bild nicht
 * entsteht. */
export async function bildBlob(bild) {
  if (!bildGueltig(bild)) throw new TypeError('Dieses Bild hat nicht die feste Form.');
  const stil = getComputedStyle(document.body);
  const token = (name, sonst) => stil.getPropertyValue(name).trim() || sonst;
  const papier = token('--paper', '#fff');
  const farben = papierThema(14);
  const innen = BILD_BREITE - 2 * BILD_RAND;
  let grafik = null;
  let grafikHoehe = GRAFIK_HOEHE;
  if (bild.grafik) ({leinwand: grafik, hoehe: grafikHoehe} = await grafikLeinwand(bild.grafik, farben, innen, GRAFIK_HOEHE));
  const schrift = (groesse, dick = 400) => `${dick} ${groesse}px ${farben.schrift}`;
  const art = {
    titel: {font: schrift(24, 600), hoehe: 32, alpha: 1}, zeile: {font: schrift(15), hoehe: 22, alpha: 0.7},
    legende: {font: schrift(14), hoehe: 20, alpha: 0.7}, tabelle: {font: schrift(15), hoehe: 30, alpha: 1},
    fuss: {font: schrift(13), hoehe: 20, alpha: 0.6},
  };
  const messen = document.createElement('canvas').getContext('2d');
  const plan = bildTeile(bild).map(teil => {
    if (teil.art === 'grafik') return {...teil, hoehe: grafikHoehe + 12};
    messen.font = art[teil.art].font;
    const zeilen = teil.art === 'tabelle' ? [teil.text] : umbrechen(messen, teil.text, innen);
    return {...teil, zeilen, hoehe: zeilen.length * art[teil.art].hoehe + (teil.art === 'zeile' ? 0 : 8)};
  });
  const hoehe = BILD_RAND * 2 + plan.reduce((summe, teil) => summe + teil.hoehe, 0);
  const leinwand = document.createElement('canvas');
  leinwand.width = BILD_BREITE * 2;
  leinwand.height = hoehe * 2;
  const stift = leinwand.getContext('2d');
  stift.scale(2, 2);
  stift.fillStyle = papier;
  stift.fillRect(0, 0, BILD_BREITE, hoehe);
  stift.textBaseline = 'top';
  let y = BILD_RAND;
  for (const teil of plan) {
    if (teil.art === 'grafik') {
      stift.drawImage(grafik, BILD_RAND, y + 6, innen, grafikHoehe);
      y += teil.hoehe;
      continue;
    }
    const form = art[teil.art];
    stift.font = form.font;
    stift.fillStyle = farben.tinte;
    stift.globalAlpha = form.alpha;
    if (teil.art === 'tabelle') {
      stift.fillText(teil.text, BILD_RAND, y + 6, innen * 0.7);
      stift.textAlign = 'right';
      stift.fillText(teil.wert, BILD_BREITE - BILD_RAND, y + 6, innen * 0.28);
      stift.textAlign = 'left';
      stift.globalAlpha = 0.12;
      stift.fillRect(BILD_RAND, y + form.hoehe - 1, innen, 1);
    } else {
      teil.zeilen.forEach((zeile, index) => stift.fillText(zeile, BILD_RAND, y + (teil.art === 'zeile' ? 0 : 4)
        + index * form.hoehe));
    }
    stift.globalAlpha = 1;
    y += teil.hoehe;
  }
  const blob = await new Promise(fertig => leinwand.toBlob(fertig, 'image/png'));
  if (!blob) throw new Error('Das Bild ließ sich nicht erstellen.');
  return blob;
}
