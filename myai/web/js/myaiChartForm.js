// Die feste Form der Grafiken von host.chart (myaiChart.js): Prüfung, Text für Vorleser, Tabelle als Ersatz.
// Arten: saeule, linie (eine Reihe über benannte Punkte), linien und saeulen (bis 5 Reihen, Säulen auch gestapelt),
// balken (waagerecht, Gruppen mit Namen), raster (Wochentag × Tageszeit), ring (Anteile), verlauf (Kachel),
// zeitleiste (ein Balken je Vorhaben von Beginn bis Ende über einer Achse mit Wochen, „heute“ als Linie).
// Gerechnet und gerundet wird vorher; hier steht nur, wie die fertigen Zahlen aussehen müssen.

export const MAX_PUNKTE = 400;
export const MAX_REIHEN = 5;  // so viele Begriffe vergleicht Google Trends
export const MAX_SAEULEN = 60;
export const MAX_BALKEN = 30;
export const MAX_ZEILEN = 12;
export const MAX_SPALTEN = 24;
export const MAX_TEILE = 6;  // höchstens 5 Teile und „Sonstige“
export const MAX_VORHABEN = 40;  // Zeilen einer Zeitleiste
const MAX_STRICHE = 20;
const MAX_LINIEN = 2;
const MAX_TEXT = 1600;  // so viel liest der Vorleser höchstens vor

export const ARTEN = ['saeule', 'linie', 'linien', 'saeulen', 'balken', 'raster', 'ring', 'verlauf', 'zeitleiste'];
const GEMEINSAM = ['art', 'titel', 'untertitel', 'einheit'];
const SCHLUESSEL = {
  saeule: [...GEMEINSAM, 'punkte', 'achse', 'linien', 'klein'],
  linie: [...GEMEINSAM, 'punkte', 'achse', 'linien', 'klein'],
  linien: [...GEMEINSAM, 'punkte', 'reihen', 'achse'],
  saeulen: [...GEMEINSAM, 'punkte', 'reihen', 'achse', 'gestapelt'],
  balken: [...GEMEINSAM, 'punkte', 'achse', 'werte'],
  raster: [...GEMEINSAM, 'zeilen', 'spalten', 'zellen', 'legende'],
  ring: [...GEMEINSAM, 'teile', 'mitte'],
  verlauf: [...GEMEINSAM, 'punkte', 'ton'],
  zeitleiste: [...GEMEINSAM, 'eintraege', 'achse', 'heute'],
};

export const istObjekt = wert => !!wert && typeof wert === 'object' && !Array.isArray(wert);
const nurSchluessel = (wert, erlaubt) => Object.keys(wert).every(key => erlaubt.includes(key));
export const text = (wert, max = 130) => typeof wert === 'string' && wert.length > 0 && wert.length <= max
  && !/[\x00-\x1f\x7f]/.test(wert);
export const zahl = wert => typeof wert === 'number' && Number.isFinite(wert);
const wertOderNull = wert => wert === null || zahl(wert);
const gesamt = (wert, min, max) => Array.isArray(wert) && wert.length >= min && wert.length <= max;

function achseGueltig(achse) {
  return gesamt(achse, 2, MAX_STRICHE) && achse.every((strich, index) => istObjekt(strich)
    && nurSchluessel(strich, ['wert', 'text']) && zahl(strich.wert) && text(strich.text, 40)
    && (index === 0 || strich.wert > achse[index - 1].wert));
}

/** Punkte mit Name (und kurzem Namen), mit ``wert`` (einreihig), ``text`` (Wert als Wort) oder ohne Wert. */
function punkteGueltig(punkte, {max, wert, text: mitText = false, kurz = true, hell = true}) {
  const erlaubt = ['name', ...(kurz ? ['kurz'] : []), ...(hell ? ['hell'] : []), ...(wert ? ['wert'] : []),
    ...(mitText ? ['text'] : [])];
  return gesamt(punkte, 1, max) && punkte.every(punkt => istObjekt(punkt) && nurSchluessel(punkt, erlaubt)
    && text(punkt.name) && (punkt.kurz === undefined || text(punkt.kurz))
    && (punkt.hell === undefined || typeof punkt.hell === 'boolean')
    && (punkt.text === undefined || text(punkt.text, 40))
    && (!wert || wertOderNull(punkt.wert)));
}

function reihenGueltig(reihen, punkte, davor) {
  return gesamt(reihen, 1, MAX_REIHEN) && reihen.every(reihe => istObjekt(reihe)
    && nurSchluessel(reihe, ['name', 'werte', ...(davor ? ['davor'] : [])]) && text(reihe.name, 60)
    && (reihe.davor === undefined || typeof reihe.davor === 'boolean')
    && Array.isArray(reihe.werte) && reihe.werte.length === punkte.length && reihe.werte.every(wertOderNull))
    && new Set(reihen.map(reihe => reihe.name)).size === reihen.length
    && reihen.some(reihe => !reihe.davor);
}

function rasterGueltig(daten) {
  const {zeilen, spalten, zellen, legende} = daten;
  return gesamt(zeilen, 1, MAX_ZEILEN) && zeilen.every(name => text(name, 40))
    && gesamt(spalten, 1, MAX_SPALTEN) && spalten.every(name => text(name, 40))
    && gesamt(zellen, zeilen.length, zeilen.length)
    && zellen.every(zeile => gesamt(zeile, spalten.length, spalten.length) && zeile.every(wertOderNull))
    && (legende === undefined || (istObjekt(legende) && nurSchluessel(legende, ['wenig', 'viel'])
      && text(legende.wenig, 24) && text(legende.viel, 24)));
}

function ringGueltig(daten) {
  const {teile, mitte} = daten;
  if (!gesamt(teile, 1, MAX_TEILE) || !teile.every(istObjekt) || (mitte !== undefined && !text(mitte, 40))) return false;
  const rest = teile.filter(teil => teil.sonstige === true);
  // Höchstens fünf eigene Teile; was darüber hinausgeht, ist „Sonstige“ und steht zuletzt.
  if (rest.length > 1 || teile.length - rest.length > MAX_TEILE - 1 || (rest.length && !teile.at(-1).sonstige)) return false;
  return teile.every(teil => istObjekt(teil) && nurSchluessel(teil, ['name', 'wert', 'text', 'sonstige'])
    && text(teil.name, 60) && zahl(teil.wert) && teil.wert >= 0 && (teil.text === undefined || text(teil.text, 40))
    && (teil.sonstige === undefined || typeof teil.sonstige === 'boolean'))
    && teile.reduce((summe, teil) => summe + teil.wert, 0) > 0;
}

/** Eine Zeitleiste: ``eintraege`` ``[{name, von, bis, text, erledigt?}]`` (Zahlen auf der Achse, ``text`` der Zeitraum in Worten), ``achse`` die Striche
 *  (Wochen), ``heute`` ein Wert auf der Achse. Alle Werte liegen auf der Achse; ein Vorhaben endet nie vor seinem Beginn. */
function zeitleisteGueltig(daten) {
  const {eintraege, achse, heute} = daten;
  if (!achseGueltig(achse)) return false;
  const [anfang, ende] = [achse[0].wert, achse.at(-1).wert];
  return gesamt(eintraege, 1, MAX_VORHABEN) && eintraege.every(eins => istObjekt(eins)
    && nurSchluessel(eins, ['name', 'von', 'bis', 'text', 'erledigt']) && text(eins.name, 60) && text(eins.text, 40)
    && zahl(eins.von) && zahl(eins.bis) && eins.von >= anfang && eins.bis <= ende && eins.von <= eins.bis
    && (eins.erledigt === undefined || typeof eins.erledigt === 'boolean'))
    && (heute === undefined || (zahl(heute) && heute >= anfang && heute <= ende));
}

/** Ob die Daten in der festen Form sind: nur benannte Felder, begrenzt, Zahlen endlich oder null. */
export function gueltig(daten) {
  if (!istObjekt(daten) || !ARTEN.includes(daten.art) || !nurSchluessel(daten, SCHLUESSEL[daten.art])) return false;
  if (!text(daten.titel, 240) || (daten.untertitel !== undefined && !text(daten.untertitel, 160))
    || (daten.einheit !== undefined && !text(daten.einheit, 16))) return false;
  switch (daten.art) {
    case 'saeule':
    case 'linie': {
      const {punkte, achse, linien = [], klein} = daten;
      if (klein !== undefined && typeof klein !== 'boolean') return false;
      return punkteGueltig(punkte, {max: MAX_PUNKTE, wert: true, text: true}) && achseGueltig(achse)
        && Array.isArray(linien) && linien.length <= MAX_LINIEN && linien.every(linie => istObjekt(linie)
          && nurSchluessel(linie, ['text', 'werte']) && text(linie.text)
          && (zahl(linie.werte) || (Array.isArray(linie.werte) && linie.werte.length === punkte.length
            && linie.werte.every(wertOderNull))));
    }
    case 'linien':
    case 'saeulen': {
      const {punkte, reihen, achse, gestapelt} = daten;
      if (gestapelt !== undefined && typeof gestapelt !== 'boolean') return false;
      return punkteGueltig(punkte, {max: daten.art === 'linien' ? MAX_PUNKTE : MAX_SAEULEN, wert: false})
        && reihenGueltig(reihen, punkte, daten.art === 'linien') && achseGueltig(achse);
    }
    case 'balken':
      return punkteGueltig(daten.punkte, {max: MAX_BALKEN, wert: true, text: true, kurz: false})
        && (daten.achse === undefined || achseGueltig(daten.achse))
        && (daten.werte === undefined || typeof daten.werte === 'boolean');
    case 'raster':
      return rasterGueltig(daten);
    case 'ring':
      return ringGueltig(daten);
    case 'zeitleiste':
      return zeitleisteGueltig(daten);
    default:  // verlauf
      return punkteGueltig(daten.punkte, {max: MAX_PUNKTE, wert: true, kurz: false, hell: false})
        && daten.punkte.length >= 2 && (daten.ton === undefined || ['gut', 'schlecht'].includes(daten.ton));
  }
}

// ---------------------------------------------------------------- Wörter zu den Zahlen

const format = new Intl.NumberFormat('de-DE', {maximumFractionDigits: 2});

/** Eine Zahl als Wort („1.250“, „4,5 %“); fehlend ist „keine Daten“, nie 0. */
export function zahlText(wert, einheit) {
  if (wert === null || wert === undefined) return 'keine Daten';
  const zahlWort = format.format(wert);
  return einheit ? `${zahlWort}\u00a0${einheit}` : zahlWort;
}

/** Der Anteil eines Teils am Ganzen in ganzen Prozent (zum Lesen; wer es genauer hat, gibt ``text``). */
export function anteilText(daten, teil) {
  if (teil.text) return teil.text;
  const summe = daten.teile.reduce((rest, eines) => rest + eines.wert, 0);
  return `${Math.round(teil.wert / summe * 100)}\u00a0%`;
}

/** Die Reihen einer Grafik mit mehreren: [{name, werte, davor}] (bei einer Reihe: eine mit dem Namen des Titels). */
export function reihenVon(daten) {
  if (daten.reihen) return daten.reihen;
  return [{name: daten.titel, werte: (daten.punkte || []).map(punkt => punkt.wert)}];
}

const punktName = punkt => punkt.name;

/** Ein Satz zu einem angetippten Punkt (Säule, Punkt, Balken, Feld, Teil): „Montag: Instagram 120 · Facebook 90“. */
export function zeilenText(daten, index, ausgeblendet = []) {
  switch (daten.art) {
    case 'saeule':
    case 'linie':
    case 'verlauf':
      return `${daten.punkte[index].name}: ${daten.punkte[index].text ?? zahlText(daten.punkte[index].wert, daten.einheit)}`;
    case 'linien':
    case 'saeulen': {
      const sichtbar = daten.reihen.filter((_, nr) => !ausgeblendet.includes(nr));
      return `${daten.punkte[index].name}: ${sichtbar.map(reihe => `${reihe.name} ${zahlText(reihe.werte[index], daten.einheit)}`)
        .join(' · ')}`;
    }
    case 'balken':
      return `${daten.punkte[index].name}: ${daten.punkte[index].text ?? zahlText(daten.punkte[index].wert, daten.einheit)}`;
    case 'raster': {
      const zeile = Math.floor(index / daten.spalten.length);
      const spalte = index % daten.spalten.length;
      return `${daten.zeilen[zeile]}, ${daten.spalten[spalte]}: ${zahlText(daten.zellen[zeile][spalte], daten.einheit)}`;
    }
    case 'zeitleiste':
      return `${daten.eintraege[index].name}: ${daten.eintraege[index].text}${daten.eintraege[index].erledigt ? ', erledigt' : ''}`;
    default:  // ring
      return `${daten.teile[index].name}: ${anteilText(daten, daten.teile[index])}`;
  }
}

/** Alles, was die Grafik zeigt, als Sätze (für Vorleser und als Ersatz): ``[[Name, Wert …]]``-Tabelle. */
export function ersatzTabelle(daten) {
  switch (daten.art) {
    case 'saeule':
    case 'linie':
    case 'verlauf':
      return {kopf: ['Name', 'Wert'], zeilen: daten.punkte.map(punkt => [punkt.name,
        punkt.text ?? zahlText(punkt.wert, daten.einheit)])};
    case 'linien':
    case 'saeulen':
      return {kopf: ['Name', ...daten.reihen.map(reihe => reihe.name)],
        zeilen: daten.punkte.map((punkt, nr) => [punkt.name,
          ...daten.reihen.map(reihe => zahlText(reihe.werte[nr], daten.einheit))])};
    case 'balken':
      return {kopf: ['Name', 'Wert'], zeilen: daten.punkte.map(punkt => [punkt.name,
        punkt.text ?? zahlText(punkt.wert, daten.einheit)])};
    case 'raster':
      return {kopf: ['', ...daten.spalten], zeilen: daten.zeilen.map((name, nr) => [name,
        ...daten.zellen[nr].map(wert => zahlText(wert, daten.einheit))])};
    case 'zeitleiste':
      return {kopf: ['Name', 'Zeitraum'], zeilen: daten.eintraege.map(eins => [eins.name,
        `${eins.text}${eins.erledigt ? ', erledigt' : ''}`])};
    default:
      return {kopf: ['Teil', 'Anteil'], zeilen: daten.teile.map(teil => [teil.name, anteilText(daten, teil)])};
  }
}

/** Der Text für Vorleser: Titel, Untertitel und alle Zahlen in einem Satz-Gefüge (begrenzt). */
export function beschreibung(daten) {
  const tabelle = ersatzTabelle(daten);
  let koerper;
  if (daten.art === 'verlauf') {
    const werte = daten.punkte.map(punkt => punkt.wert).filter(zahl);
    koerper = werte.length
      ? `Verlauf von ${zahlText(werte[0], daten.einheit)} auf ${zahlText(werte.at(-1), daten.einheit)}, `
        + `niedrigster Wert ${zahlText(Math.min(...werte), daten.einheit)}, höchster ${zahlText(Math.max(...werte), daten.einheit)}.`
      : 'keine Daten.';
  } else if (daten.art === 'linien' || daten.art === 'saeulen') {
    koerper = daten.reihen.map((reihe, nr) => `${reihe.name}: ${daten.punkte.map((punkt, index) => `${
      punktName(punkt)} ${tabelle.zeilen[index][nr + 1]}`).join(', ')}`).join('. ') + '.';
  } else if (daten.art === 'raster') {
    koerper = tabelle.zeilen.map(zeile => `${zeile[0]}: ${zeile.slice(1).map((wert, nr) => `${
      daten.spalten[nr]} ${wert}`).join(', ')}`).join('. ') + '.';
  } else if (daten.art === 'zeitleiste') {
    koerper = tabelle.zeilen.map(zeile => `${zeile[0]}: ${zeile[1]}`).join('. ') + '.';
  } else {
    koerper = tabelle.zeilen.map(zeile => `${zeile[0]} ${zeile[1]}`).join(', ') + '.';
  }
  const satz = [daten.titel.replace(/[.:]?$/, '.'), ...(daten.untertitel ? [daten.untertitel.replace(/[.:]?$/, '.')] : []),
    koerper].join(' ');
  return satz.length > MAX_TEXT ? `${satz.slice(0, MAX_TEXT - 1)}…` : satz;
}
