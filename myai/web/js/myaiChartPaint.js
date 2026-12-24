// Was der kleine ECharts-Build nicht kann, zeichnet MyAI selbst auf eine Leinwand (Canvas 2D): das Raster Wochentag ×
// Tageszeit und die Legende im Bild für Dokumente. Dieselben Funktionen malen auf der Seite und ins PNG.
// Alles rechnet mit ``thema`` (Farben und Schrift aus tokens.css, siehe myaiChart.js) und der Breite in Pixeln.

import {zahlText} from './myaiChartForm.js?v=20261222v2';

const SCHMAL = 480;
export const RASTER_STUFEN = 5;

// ---------------------------------------------------------------- Farben mischen

function rgbVon(farbe) {
  const hex = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(farbe || '');
  if (hex) {
    const voll = hex[1].length === 3 ? [...hex[1]].map(zeichen => zeichen + zeichen).join('') : hex[1];
    return [0, 2, 4].map(stelle => parseInt(voll.slice(stelle, stelle + 2), 16));
  }
  const rgb = /^rgba?\(\s*(\d+)[\s,]+(\d+)[\s,]+(\d+)/i.exec(farbe || '');
  return rgb ? [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])] : [128, 128, 128];
}

const hexVon = rgb => `#${rgb.map(teil => Math.round(Math.min(255, Math.max(0, teil))).toString(16).padStart(2, '0')).join('')}`;

/** ``anteil`` (0 bis 1) des Wegs von ``von`` nach ``zu``. */
export function mischen(von, zu, anteil) {
  const [a, b] = [rgbVon(von), rgbVon(zu)];
  return hexVon(a.map((teil, nr) => teil + (b[nr] - teil) * anteil));
}

/** Schwarz oder weiß, je nachdem, was auf ``hintergrund`` besser zu lesen ist. */
export function lesbarAuf(hintergrund, hell = '#fff', dunkel = '#111') {
  const [r, g, b] = rgbVon(hintergrund);
  return (r * 299 + g * 587 + b * 114) / 1000 > 150 ? dunkel : hell;
}

// ---------------------------------------------------------------- Maße

export const ungefaehr = thema => text => text.length * thema.groesse * 0.58;
const schrift = (thema, groesse = thema.groesse, dick = 400) => `${dick} ${groesse}px ${thema.schrift}`;

function kuerzen(stift, text, breite) {
  if (stift.measureText(text).width <= breite) return text;
  let kurz = text;
  while (kurz.length > 1 && stift.measureText(`${kurz}…`).width > breite) kurz = kurz.slice(0, -1);
  return `${kurz}…`;
}

const rundRechteck = (stift, x, y, breite, hoehe, radius) => {
  stift.beginPath();
  if (stift.roundRect) stift.roundRect(x, y, breite, hoehe, radius); else stift.rect(x, y, breite, hoehe);
};

// ---------------------------------------------------------------- Legende (Linien und Säulen im Bild)

/** Wo jeder Eintrag der Legende steht, in Zeilen umbrochen: ``eintraege`` ist [{name, farbe, davor, kasten}]. */
export function legendeLayout(eintraege, breite, thema, messen = ungefaehr(thema)) {
  const zeile = Math.round(thema.groesse * 1.9);
  const plaetze = [];
  let x = 4;
  let y = 0;
  for (const eintrag of eintraege) {
    const platz = 22 + messen(eintrag.name);
    if (x + platz > breite && x > 4) {
      x = 4;
      y += zeile;
    }
    plaetze.push({...eintrag, x, y: y + zeile / 2});
    x += platz + 14;
  }
  return {hoehe: y + zeile + 4, plaetze};
}

export function legendeMalen(stift, layout, thema, versatzY = 0) {
  stift.font = schrift(thema);
  stift.textBaseline = 'middle';
  stift.textAlign = 'left';
  for (const platz of layout.plaetze) {
    const y = platz.y + versatzY;
    stift.save();
    stift.strokeStyle = platz.farbe;
    stift.fillStyle = platz.farbe;
    if (platz.kasten) {
      rundRechteck(stift, platz.x, y - 6, 12, 12, 3);
      stift.fill();
    } else {
      stift.lineWidth = platz.davor ? 2 : 3;
      stift.setLineDash(platz.davor ? [4, 3] : []);
      stift.beginPath();
      stift.moveTo(platz.x, y);
      stift.lineTo(platz.x + 18, y);
      stift.stroke();
    }
    stift.restore();
    stift.fillStyle = thema.tinte;
    stift.fillText(platz.name, platz.x + (platz.kasten ? 18 : 24), y);
  }
}

/** Die Liste der Teile eines Rings im Bild: Farbkasten, Name und Anteil, eine Zeile je Teil. */
export function ringListeMalen(stift, eintraege, x, y, breite, thema) {
  const zeile = Math.round(thema.groesse * 2.1);
  stift.textBaseline = 'middle';
  eintraege.forEach((eintrag, nr) => {
    const mitte = y + nr * zeile + zeile / 2;
    stift.fillStyle = eintrag.farbe;
    rundRechteck(stift, x, mitte - 6, 12, 12, 3);
    stift.fill();
    stift.font = schrift(thema);
    stift.fillStyle = thema.leise;
    stift.textAlign = 'right';
    stift.fillText(eintrag.wert, x + breite, mitte);
    const wertBreite = stift.measureText(eintrag.wert).width;
    stift.fillStyle = thema.tinte;
    stift.textAlign = 'left';
    stift.fillText(kuerzen(stift, eintrag.name, breite - 26 - wertBreite), x + 20, mitte);
  });
  return eintraege.length * zeile;
}

// ---------------------------------------------------------------- Raster (Wochentag × Tageszeit)

/** Die Stufe 0 bis 4 eines Werts zwischen dem kleinsten und dem größten des Rasters. */
export function stufeVon(wert, min, max) {
  if (max <= min) return RASTER_STUFEN - 1;
  return Math.min(RASTER_STUFEN - 1, Math.floor((wert - min) / (max - min) * RASTER_STUFEN));
}

export const stufenFarbe = (thema, stufe) => mischen(thema.grund || '#000000', thema.akzent,
  0.26 + 0.74 * stufe / (RASTER_STUFEN - 1));

/** Wo jedes Feld liegt (in Pixeln), damit Zeichnen und Antippen dasselbe Raster benutzen. */
export function rasterLayout(daten, breite, thema, messen = ungefaehr(thema)) {
  const groesse = thema.groesse;
  const anzahl = daten.spalten.length;
  const links = Math.min(breite * 0.3, Math.max(...daten.zeilen.map(messen))) + 12;
  const luecke = breite < SCHMAL ? 3 : 4;
  const feldBreite = (breite - links - 2 - luecke * (anzahl - 1)) / anzahl;
  const feldHoehe = Math.round(Math.min(44, Math.max(28, feldBreite * 0.8)));
  const kopf = Math.round(groesse * 2.2);
  const werte = daten.zellen.flat().filter(wert => wert !== null);
  const [min, max] = werte.length ? [Math.min(...werte), Math.max(...werte)] : [0, 0];
  const felder = [];
  daten.zellen.forEach((zeile, z) => zeile.forEach((wert, s) => felder.push({
    z, s, wert, x: links + s * (feldBreite + luecke), y: kopf + z * (feldHoehe + luecke), w: feldBreite, h: feldHoehe,
    stufe: wert === null ? null : stufeVon(wert, min, max),
  })));
  const unten = kopf + daten.zeilen.length * (feldHoehe + luecke);
  // Spaltennamen: lange Namen werden gekürzt; nur wenn selbst kurze Namen nicht nebeneinander passen (24 Stunden am
  // Handy), steht nur jeder n-te.
  const breitester = Math.max(...daten.spalten.map(messen));
  const schritt = breitester <= (feldBreite + luecke) * 1.6 ? 1 : Math.ceil((breitester + 6) / (feldBreite + luecke));
  // Die Legende („weniger … mehr“, leeres Feld) steht unter dem Raster; reicht die Breite nicht, in zwei Zeilen.
  const kachel = Math.round(groesse * 1.3);
  const wort = daten.legende || {wenig: 'weniger', viel: 'mehr'};
  const legendeBreite = messen(wort.wenig) + messen(wort.viel) + RASTER_STUFEN * (kachel + 2) + 26
    + (werte.length < daten.zellen.flat().length ? kachel + 11 + messen('keine Daten') : 0);
  const legendeZeilen = legendeBreite + 8 > breite ? 2 : 1;
  return {links, kopf, luecke, feldBreite, feldHoehe, felder, min, max, unten, schritt, kachel, wort, legendeZeilen,
    hoehe: Math.round(unten + groesse * 0.9 + legendeZeilen * (kachel + 8))};
}

/** Das Feld unter dem Punkt (x, y) als Nummer (Zeile × Spaltenzahl + Spalte) oder -1; die Lücke zwischen zwei Feldern wird zwischen ihnen geteilt. */
export function rasterTreffer(layout, x, y, daten) {
  const s = Math.floor((x - layout.links + layout.luecke / 2) / (layout.feldBreite + layout.luecke));
  const z = Math.floor((y - layout.kopf + layout.luecke / 2) / (layout.feldHoehe + layout.luecke));
  if (x < layout.links - 2 || y < layout.kopf - 2 || s < 0 || z < 0 || s >= daten.spalten.length || z >= daten.zeilen.length) {
    return -1;
  }
  return z * daten.spalten.length + s;
}

/** Zeichnet das Raster samt Legende („weniger … mehr“, leeres Feld = keine Daten) auf ``stift`` (in CSS-Pixeln). */
export function rasterMalen(stift, daten, thema, breite) {
  const layout = rasterLayout(daten, breite, thema, text => {
    stift.font = schrift(thema);
    return stift.measureText(text).width;
  });
  stift.font = schrift(thema);
  stift.textBaseline = 'middle';
  stift.fillStyle = thema.tinte;
  stift.textAlign = 'right';
  daten.zeilen.forEach((name, z) => stift.fillText(kuerzen(stift, name, layout.links - 10), layout.links - 8,
    layout.kopf + z * (layout.feldHoehe + layout.luecke) + layout.feldHoehe / 2));
  stift.textAlign = 'center';
  stift.textBaseline = 'bottom';
  stift.font = schrift(thema, thema.groesse * 0.86);
  daten.spalten.forEach((name, s) => {
    if (s % layout.schritt) return;
    stift.fillText(kuerzen(stift, name, (layout.feldBreite + layout.luecke) * layout.schritt - 2),
      layout.links + s * (layout.feldBreite + layout.luecke) + layout.feldBreite / 2, layout.kopf - 6);
  });
  const mitText = layout.feldBreite >= thema.groesse * 2.4;
  stift.textBaseline = 'middle';
  stift.font = schrift(thema);
  for (const feld of layout.felder) {
    stift.save();
    rundRechteck(stift, feld.x, feld.y, feld.w, feld.h, 4);
    if (feld.wert === null) {
      stift.strokeStyle = thema.leise;
      stift.lineWidth = 1;
      stift.setLineDash([3, 3]);
      stift.stroke();
    } else {
      const farbe = stufenFarbe(thema, feld.stufe);
      stift.fillStyle = farbe;
      stift.fill();
      if (mitText) {
        stift.fillStyle = lesbarAuf(farbe);
        stift.fillText(zahlText(feld.wert), feld.x + feld.w / 2, feld.y + feld.h / 2);
      }
    }
    stift.restore();
  }
  // Legende: fünf Stufen von „weniger“ bis „mehr“, dazu das leere Feld.
  const {kachel, wort} = layout;
  const y = layout.unten + thema.groesse * 0.9;
  stift.font = schrift(thema, thema.groesse * 0.95);
  stift.fillStyle = thema.leise;
  stift.textAlign = 'left';
  stift.textBaseline = 'middle';
  let x = 4;
  stift.fillText(wort.wenig, x, y + kachel / 2);
  x += stift.measureText(wort.wenig).width + 8;
  for (let stufe = 0; stufe < RASTER_STUFEN; stufe += 1) {
    rundRechteck(stift, x, y, kachel, kachel, 3);
    stift.fillStyle = stufenFarbe(thema, stufe);
    stift.fill();
    x += kachel + 2;
  }
  stift.fillStyle = thema.leise;
  stift.fillText(wort.viel, x + 6, y + kachel / 2);
  x += 6 + stift.measureText(wort.viel).width + 18;
  if (daten.zellen.some(zeile => zeile.includes(null))) {
    const leerY = layout.legendeZeilen === 2 ? y + kachel + 8 : y;
    if (layout.legendeZeilen === 2) x = 4;
    stift.save();
    rundRechteck(stift, x, leerY, kachel, kachel, 3);
    stift.strokeStyle = thema.leise;
    stift.setLineDash([3, 3]);
    stift.stroke();
    stift.restore();
    stift.fillStyle = thema.leise;
    stift.fillText('keine Daten', x + kachel + 6, leerY + kachel / 2);
  }
  return layout;
}

// ---------------------------------------------------------------- Zeitleiste (Vorhaben von Beginn bis Ende über Wochen)

/** Wo jede Zeile, jeder Balken und jeder Strich der Zeitleiste liegt (in Pixeln), damit Zeichnen und Antippen dasselbe benutzen. Am Handy steht der Name
 *  über dem Balken (die ganze Breite für beides), am PC links davon. */
export function zeitleisteLayout(daten, breite, thema, messen = ungefaehr(thema)) {
  const groesse = thema.groesse;
  const schmal = breite < SCHMAL;
  const [anfang, ende] = [daten.achse[0].wert, daten.achse.at(-1).wert];
  const links = schmal ? 4 : Math.min(breite * 0.34, Math.max(...daten.eintraege.map(eins => messen(eins.name)))) + 14;
  const rechts = breite - 8;
  const x = wert => links + (wert - anfang) / (ende - anfang) * (rechts - links);
  const heute = daten.heute === undefined ? null : x(daten.heute);
  const bandHeute = heute === null ? 0 : Math.round(groesse * 1.5);
  const kopf = bandHeute + Math.round(groesse * 1.9);
  const hoeheZeile = schmal ? Math.round(groesse * 3.2) : Math.max(30, Math.round(groesse * 2.4));
  const balken = schmal ? 12 : 16;
  const zeilen = daten.eintraege.map((eins, nr) => {
    const oben = kopf + nr * hoeheZeile;
    const von = x(eins.von);
    return {nr, oben, von, breit: Math.max(8, x(eins.bis) - von), erledigt: eins.erledigt === true,
      nameY: schmal ? oben + groesse * 0.95 : oben + hoeheZeile / 2,
      balkenY: schmal ? oben + hoeheZeile - balken - 4 : oben + (hoeheZeile - balken) / 2};
  });
  // Ein Datum, durch das die Linie „heute“ liefe, bleibt weg: beides übereinander liest niemand.
  const striche = daten.achse.map(strich => ({x: x(strich.wert), text: strich.text,
    verdeckt: heute !== null && heute > x(strich.wert) && heute < x(strich.wert) + 8 + messen(strich.text)}));
  const abstand = striche.length > 1 ? striche[1].x - striche[0].x : breite;
  const breitester = Math.max(...striche.map(strich => messen(strich.text)));
  const schritt = breitester + 8 <= abstand ? 1 : Math.ceil((breitester + 8) / abstand);
  const unten = kopf + daten.eintraege.length * hoeheZeile;
  const kachel = Math.round(groesse * 1.3);
  const mitLegende = daten.eintraege.some(eins => eins.erledigt);
  return {links, rechts, kopf, bandHeute, hoeheZeile, balken, zeilen, striche, schritt, unten, heute, kachel, mitLegende,
    hoehe: Math.round(unten + 6 + (mitLegende ? kachel + 10 : 0))};
}

/** Die Zeile unter dem Punkt (x, y) als Nummer oder -1. */
export function zeitleisteTreffer(layout, x, y, daten) {
  const nr = Math.floor((y - layout.kopf) / layout.hoeheZeile);
  return y >= layout.kopf && nr >= 0 && nr < daten.eintraege.length && x >= 0 ? nr : -1;
}

/** Zeichnet die Zeitleiste: Wochen oben, ein Balken je Vorhaben, „heute“ als Linie; Erledigtes ist blasser. */
export function zeitleisteMalen(stift, daten, thema, breite) {
  const layout = zeitleisteLayout(daten, breite, thema, text => {
    stift.font = schrift(thema);
    return stift.measureText(text).width;
  });
  const schmal = breite < SCHMAL;
  stift.font = schrift(thema, thema.groesse * 0.86);
  stift.textBaseline = 'middle';
  stift.textAlign = 'left';
  const achseY = layout.bandHeute + (layout.kopf - layout.bandHeute) / 2 - 1;
  layout.striche.forEach((strich, nr) => {
    stift.fillStyle = thema.linie;
    stift.fillRect(Math.round(strich.x), layout.kopf - 4, 1, layout.unten - layout.kopf + 4);
    if (nr % layout.schritt === 0 && !strich.verdeckt && strich.x < layout.rechts - 2) {
      stift.fillStyle = thema.leise;
      stift.fillText(strich.text, strich.x + 4, achseY);
    }
  });
  stift.font = schrift(thema);
  for (const zeile of layout.zeilen) {
    const eins = daten.eintraege[zeile.nr];
    stift.globalAlpha = zeile.erledigt ? 0.55 : 1;
    stift.fillStyle = thema.tinte;
    stift.textAlign = 'left';
    stift.fillText(kuerzen(stift, eins.name, (schmal ? breite - 8 : layout.links - 14)), schmal ? 4 : 0, zeile.nameY);
    stift.globalAlpha = zeile.erledigt ? 0.35 : 1;
    stift.fillStyle = thema.akzent;
    rundRechteck(stift, zeile.von, zeile.balkenY, zeile.breit, layout.balken, 4);
    stift.fill();
  }
  stift.globalAlpha = 1;
  if (layout.heute !== null) {
    stift.fillStyle = thema.tinte;
    const linie = (von, bis) => stift.fillRect(Math.round(layout.heute) - 1, von, 2, bis - von);
    if (schmal) {  // am Handy stehen die Namen über den Balken: die Linie geht nur durch die Balken, nicht durch die Schrift
      linie(layout.bandHeute, layout.kopf);
      for (const zeile of layout.zeilen) linie(zeile.balkenY - 3, zeile.balkenY + layout.balken + 3);
    } else {
      linie(layout.bandHeute, layout.unten);
    }
    stift.font = schrift(thema, thema.groesse * 0.86, 600);
    const wortBreite = stift.measureText('heute').width + 12;
    const stelle = Math.min(Math.max(layout.heute - wortBreite / 2, 0), breite - wortBreite);
    rundRechteck(stift, stelle, 0, wortBreite, layout.bandHeute - 2, 4);
    stift.fill();
    stift.fillStyle = lesbarAuf(thema.tinte);
    stift.textAlign = 'center';
    stift.fillText('heute', stelle + wortBreite / 2, (layout.bandHeute - 2) / 2);
  }
  if (layout.mitLegende) {
    const y = layout.unten + 6;
    stift.font = schrift(thema, thema.groesse * 0.95);
    stift.textAlign = 'left';
    let x = 4;
    for (const [alpha, wort] of [[1, 'offen'], [0.35, 'erledigt']]) {
      stift.globalAlpha = alpha;
      stift.fillStyle = thema.akzent;
      rundRechteck(stift, x, y, layout.kachel, layout.kachel, 3);
      stift.fill();
      stift.globalAlpha = 1;
      stift.fillStyle = thema.leise;
      stift.fillText(wort, x + layout.kachel + 6, y + layout.kachel / 2);
      x += layout.kachel + 6 + stift.measureText(wort).width + 18;
    }
  }
  return layout;
}

// ---------------------------------------------------------------- Arten, die MyAI selbst zeichnet

/** Die Arten, die nicht ECharts, sondern dieser Code auf eine Leinwand malt (der kleine ECharts-Build hat sie nicht). */
export const EIGENE_ARTEN = ['raster', 'zeitleiste'];

export const eigenLayout = (daten, breite, thema, messen) => (daten.art === 'raster'
  ? rasterLayout(daten, breite, thema, messen) : zeitleisteLayout(daten, breite, thema, messen));
export const eigenMalen = (stift, daten, thema, breite) => (daten.art === 'raster'
  ? rasterMalen(stift, daten, thema, breite) : zeitleisteMalen(stift, daten, thema, breite));
export const eigenTreffer = (layout, x, y, daten) => (daten.art === 'raster'
  ? rasterTreffer(layout, x, y, daten) : zeitleisteTreffer(layout, x, y, daten));
