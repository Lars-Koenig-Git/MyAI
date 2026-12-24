// Aus den fertigen Zahlen einer Grafik (myaiChartForm.js) die Optionen für ECharts: Farben und Schrift kommen aus
// ``thema`` (myaiChart.js liest sie aus tokens.css, hell und dunkel), Breite in Pixeln aus der Seite. Gezeichnet wird
// nur mit Reihen und Achsen (der kleine Build von ECharts hat nur Säulen, Linien und Ringe; das Raster und die Legende
// im Bild zeichnet myaiChartPaint.js).
// Fehlt ein Wert (null), bleibt eine Lücke mit „keine Daten“, nie eine 0.

import {zahlText} from './myaiChartForm.js?v=20261222v2';
import {rasterLayout, zeitleisteLayout} from './myaiChartPaint.js?v=20261222v2';

const SCHMAL = 480;  // darunter stehen die kurzen Namen (Mo, Di …) an der Achse
const SYMBOLE = ['circle', 'rect', 'triangle', 'diamond', 'roundRect'];

/** Die Farben der Reihen: aus dem Thema (tokens.css), sonst nur der Akzent. */
export const reihenFarben = thema => (thema.reihen?.length ? thema.reihen : [thema.akzent]);

/** Eine Farbe je Reihe; ein „davor“ nimmt die Farbe der Reihe, zu der es gehört, und wird gestrichelt gezeichnet. */
export function farbenJeReihe(reihen, farben) {
  let eigene = -1;
  return reihen.map(reihe => {
    if (!reihe.davor) eigene += 1;
    return {farbe: farben[Math.max(eigene, 0) % farben.length], symbol: SYMBOLE[Math.max(eigene, 0) % SYMBOLE.length]};
  });
}

// ---------------------------------------------------------------- Ring (Anteile)

function ringOptionen(daten, thema, breite, extra = {}) {
  const farben = reihenFarben(thema);
  const teile = daten.teile.map((teil, nr) => ({
    name: teil.name, value: teil.wert,
    itemStyle: {color: teil.sonstige ? thema.leise : farben[nr % farben.length]},
  }));
  const mitte = daten.mitte ? [{
    // Der Text in der Mitte: ein unsichtbarer Ring ohne Fläche trägt ihn.
    type: 'pie', silent: true, radius: [0, '40%'], center: ['50%', '50%'], data: [{value: 1, name: daten.mitte}],
    itemStyle: {color: 'transparent'}, emphasis: {disabled: true}, labelLine: {show: false},
    label: {show: true, position: 'center', formatter: daten.mitte.replace(/ /, '\n'), color: thema.tinte,
      fontFamily: thema.schrift, fontWeight: 600, fontSize: Math.round(thema.groesse * (extra.bild ? 1.2 : 1.35)),
      lineHeight: Math.round(thema.groesse * 1.6)},
  }] : [];
  return {
    animation: false,
    series: [{type: 'pie', radius: ['58%', '84%'], center: ['50%', '50%'], data: teile,
      label: {show: false}, labelLine: {show: false}, emphasis: {disabled: true}, startAngle: 90,
      itemStyle: {borderColor: thema.grund || 'transparent', borderWidth: 2}}, ...mitte],
  };
}

// ---------------------------------------------------------------- Linien und Säulen

const luecken = (daten, thema, nullen, viele, art) => {
  if (!nullen.some(Boolean)) return [];
  const label = {show: true, position: 'top', formatter: 'keine Daten', color: thema.leise, fontFamily: thema.schrift,
    fontSize: Math.round(thema.groesse * 0.9), ...(viele ? {rotate: 90, align: 'left', verticalAlign: 'middle'} : {})};
  if (art === 'bar') {
    return [{type: 'bar', silent: true, barGap: '-100%', barMaxWidth: thema.groesse * 3, itemStyle: {color: 'transparent'},
      label, labelLayout: {hideOverlap: true}, data: nullen.map(leer => (leer ? 0 : null))}];
  }
  // Neben anderen Säulen darf der Text keinen Platz nehmen: eine unsichtbare Linie trägt ihn.
  return [{type: 'line', silent: true, symbol: 'circle', symbolSize: 1, itemStyle: {opacity: 0}, lineStyle: {opacity: 0},
    label, labelLayout: {hideOverlap: true}, data: nullen.map(leer => (leer ? 0 : null))}];
};

function kartesisch(daten, thema, breite, {aus = []} = {}) {
  const schmal = breite < SCHMAL;
  const schrift = {color: thema.tinte, fontFamily: thema.schrift, fontSize: thema.groesse};
  const striche = daten.achse;
  const schritt = striche[1].wert - striche[0].wert;
  const beschriftung = wert => {
    const nahe = striche.reduce((best, strich) => (Math.abs(strich.wert - wert) < Math.abs(best.wert - wert)
      ? strich : best), striche[0]);
    return Math.abs(nahe.wert - wert) <= schritt / 1000 ? nahe.text : '';
  };
  return {schmal, schrift, striche, schritt, beschriftung, aus};
}

function mehrereOptionen(daten, thema, breite, extra) {
  const k = kartesisch(daten, thema, breite, extra);
  const farben = farbenJeReihe(daten.reihen, reihenFarben(thema));
  const sichtbar = daten.reihen.map((reihe, nr) => ({reihe, nr})).filter(({nr}) => !k.aus.includes(nr));
  const saeulen = daten.art === 'saeulen';
  const gestapelt = saeulen && daten.gestapelt === true;
  const hell = nr => (daten.punkte[nr].hell ? {opacity: 0.45} : undefined);
  const reihen = sichtbar.map(({reihe, nr}) => {
    const {farbe, symbol} = farben[nr];
    if (saeulen) {
      return {type: 'bar', name: reihe.name, id: `reihe-${nr}`, stack: gestapelt ? 'summe' : undefined, barGap: '10%',
        barCategoryGap: gestapelt ? '35%' : '30%', barMaxWidth: thema.groesse * (gestapelt ? 3.4 : 2.4), emphasis: {disabled: true},
        itemStyle: {color: farbe, borderRadius: gestapelt ? 0 : [3, 3, 0, 0], borderColor: thema.grund || 'transparent',
          borderWidth: gestapelt ? 1 : 0},
        data: reihe.werte.map((wert, index) => ({value: wert, itemStyle: hell(index)}))};
    }
    return {type: 'line', name: reihe.name, id: `reihe-${nr}`, connectNulls: false, symbol, emphasis: {disabled: true},
      symbolSize: k.schmal ? 6 : 8, showSymbol: !reihe.davor && daten.punkte.length <= 31, z: reihe.davor ? 1 : 2,
      lineStyle: {color: farbe, width: reihe.davor ? 1.75 : 2.5, type: reihe.davor ? 'dashed' : 'solid',
        opacity: reihe.davor ? 0.75 : 1},
      itemStyle: {color: farbe}, data: reihe.werte.map((wert, index) => ({value: wert, itemStyle: hell(index)}))};
  });
  const nullen = daten.punkte.map((_, index) => sichtbar.every(({reihe}) => reihe.werte[index] === null));
  const viele = daten.punkte.length > (k.schmal ? 7 : 14);
  return {
    animation: false,
    grid: {left: 4, right: 12, top: 12, bottom: 4},
    xAxis: {type: 'category', triggerEvent: true, data: daten.punkte.map(punkt => (k.schmal && punkt.kurz) || punkt.name),
      axisLabel: {...k.schrift, hideOverlap: true}, axisTick: {show: false}, axisLine: {lineStyle: {color: thema.linie}}},
    yAxis: {type: 'value', min: k.striche[0].wert, max: k.striche.at(-1).wert, interval: k.schritt,
      axisLabel: {...k.schrift, formatter: k.beschriftung}, splitLine: {lineStyle: {color: thema.linie}}},
    series: [...reihen, ...luecken(daten, thema, nullen, viele, 'line')],
  };
}

// ---------------------------------------------------------------- Waagerechte Balken

function balkenOptionen(daten, thema, breite) {
  const schmal = breite < SCHMAL;
  const schrift = {color: thema.tinte, fontFamily: thema.schrift, fontSize: thema.groesse};
  const zeigen = daten.werte !== false;
  const werte = daten.punkte.map(punkt => punkt.wert).filter(zahl => zahl !== null);
  const beschriftet = punkt => punkt.text ?? zahlText(punkt.wert, daten.einheit);
  const labelBreite = zeigen
    ? Math.min(breite * 0.3, Math.max(...daten.punkte.map(punkt => (punkt.wert === null ? 0 : beschriftet(punkt).length)))
      * thema.groesse * 0.62 + 10)
    : 0;
  const namenBreite = Math.round(Math.min(breite * (schmal ? 0.34 : 0.3), thema.groesse * 14));
  // Höchstens drei Zeilen je Name; was darüber hinausgeht, wird mit „…“ gekürzt (der ganze Name steht im Text darunter).
  const zeichenJeZeile = Math.max(6, Math.floor(namenBreite / (thema.groesse * 0.56)));
  const kurzerName = name => (name.length > zeichenJeZeile * 3 - 4 ? `${name.slice(0, zeichenJeZeile * 3 - 4).trimEnd()}…` : name);
  const [von, bis] = daten.achse
    ? [daten.achse[0].wert, daten.achse.at(-1).wert]
    : [0, werte.length ? Math.max(...werte, 1e-9) : 1];
  const schritt = daten.achse ? daten.achse[1].wert - daten.achse[0].wert : undefined;
  const beschriftung = wert => {
    const nahe = daten.achse.reduce((best, strich) => (Math.abs(strich.wert - wert) < Math.abs(best.wert - wert)
      ? strich : best), daten.achse[0]);
    return Math.abs(nahe.wert - wert) <= schritt / 1000 ? nahe.text : '';
  };
  return {
    animation: false,
    grid: {left: 4, right: Math.round(labelBreite) + 8, top: 6, bottom: daten.achse ? 4 : 2},
    yAxis: {type: 'category', inverse: true, triggerEvent: true, data: daten.punkte.map(punkt => punkt.name),
      axisTick: {show: false}, axisLine: {lineStyle: {color: thema.linie}},
      axisLabel: {...schrift, interval: 0, width: namenBreite, overflow: 'break', lineOverflow: 'truncate', formatter: kurzerName,
        lineHeight: Math.round(thema.groesse * 1.25), height: Math.round(thema.groesse * 1.25) * 3}},
    xAxis: {type: 'value', min: von, max: bis, ...(schritt ? {interval: schritt} : {}), show: !!daten.achse,
      axisLabel: {...schrift, ...(daten.achse ? {formatter: beschriftung} : {})},
      splitLine: {show: !!daten.achse, lineStyle: {color: thema.linie}}},
    series: [{
      type: 'bar', barMaxWidth: Math.round(thema.groesse * 1.9), barCategoryGap: '38%', emphasis: {disabled: true},
      itemStyle: {color: thema.akzent, borderRadius: [0, 4, 4, 0]},
      data: daten.punkte.map(punkt => (punkt.wert === null
        ? {value: 0, itemStyle: {color: 'transparent'}, label: {show: true, position: 'right', formatter: 'keine Daten',
          color: thema.leise, fontFamily: thema.schrift, fontSize: Math.round(thema.groesse * 0.9)}}
        : {value: punkt.wert, itemStyle: punkt.hell ? {opacity: 0.45} : undefined}
      )),
      label: {show: zeigen, position: 'right', color: thema.tinte, fontFamily: thema.schrift, fontSize: thema.groesse,
        formatter: ({dataIndex}) => beschriftet(daten.punkte[dataIndex])},
    }],
  };
}

// ---------------------------------------------------------------- Kleine Verlaufslinie (Kachel)

function verlaufOptionen(daten, thema, breite, extra) {
  const farbe = daten.ton === 'gut' ? thema.gut || thema.akzent : daten.ton === 'schlecht' ? thema.schlecht || thema.akzent
    : thema.akzent;
  const werte = daten.punkte.map(punkt => punkt.wert).filter(wert => wert !== null);
  const [tief, hoch] = werte.length ? [Math.min(...werte), Math.max(...werte)] : [0, 1];
  const rand = (hoch - tief) * 0.15 || Math.abs(tief) * 0.1 || 1;
  const letzter = daten.punkte.findLastIndex(punkt => punkt.wert !== null);
  const ersterIndex = daten.punkte.findIndex(punkt => punkt.wert !== null);
  const marke = {symbol: 'circle', symbolSize: extra.bild ? 8 : 6, itemStyle: {color: farbe}};
  return {
    animation: false,
    grid: {left: 4, right: extra.bild ? Math.round(thema.groesse * 5) : 5, top: extra.bild ? 20 : 5, bottom: extra.bild ? 8 : 4},
    xAxis: {type: 'category', show: false, boundaryGap: false, data: daten.punkte.map(punkt => punkt.name)},
    yAxis: {type: 'value', show: false, min: tief - rand, max: hoch + rand},
    series: [{
      type: 'line', silent: true, symbol: 'none', connectNulls: false, lineStyle: {color: farbe, width: 2},
      areaStyle: {color: farbe, opacity: 0.14},
      data: daten.punkte.map((punkt, index) => (index === letzter || (extra.bild && index === ersterIndex)
        ? {value: punkt.wert, ...marke, label: extra.bild ? {show: true, position: index === letzter ? 'right' : 'top',
          formatter: zahlText(punkt.wert, daten.einheit), color: thema.tinte, fontFamily: thema.schrift, fontSize: thema.groesse}
          : undefined} : punkt.wert)),
    }],
  };
}

// ---------------------------------------------------------------- Einstieg

/** Die Höhe in Pixeln, die diese Grafik bei dieser Breite braucht, oder ``undefined`` (dann gilt die Standardhöhe).
 * ``thema`` nennt die Schriftgröße (``groesse``) für das Raster. */
export function hoeheFuer(daten, breite, thema = {}) {
  const schmal = breite < SCHMAL;
  switch (daten.art) {
    case 'balken':
      return 14 + daten.punkte.length * (schmal ? 56 : 44) + (daten.achse ? 26 : 0);
    case 'raster':
      return rasterLayout(daten, breite, {groesse: thema.groesse || 13}).hoehe;
    case 'zeitleiste':
      return zeitleisteLayout(daten, breite, {groesse: thema.groesse || 13}).hoehe;
    case 'ring':
      return schmal ? 210 : 230;
    default:
      return undefined;
  }
}

/** Die Optionen für ECharts; ``thema`` bringt Farben und Schrift aus tokens.css, ``breite`` die Breite in Pixeln.
 * ``extra``: ``aus`` (Nummern ausgeblendeter Reihen), ``bild`` (für ein Dokument). Das Raster zeichnet
 * myaiChartPaint.js, dafür gibt es keine Optionen (``null``). */
export function optionen(daten, thema, breite, extra = {}) {
  switch (daten.art) {
    case 'linien':
    case 'saeulen':
      return mehrereOptionen(daten, thema, breite, extra);
    case 'balken':
      return balkenOptionen(daten, thema, breite);
    case 'raster':
    case 'zeitleiste':
      return null;
    case 'ring':
      return ringOptionen(daten, thema, breite, extra);
    case 'verlauf':
      return verlaufOptionen(daten, thema, breite, extra);
    default:
      return einreihig(daten, thema, breite);
  }
}

// Eine Reihe über benannte Punkte (Säule oder Linie), wie sie die Tabellen-Ansichten zeichnen.
function einreihig(daten, thema, breite) {
  const k = kartesisch(daten, thema, breite);
  const hell = punkt => (punkt.hell ? {opacity: 0.45} : undefined);
  const haupt = daten.art === 'linie'
    ? {type: 'line', connectNulls: false, symbol: 'circle', symbolSize: k.schmal ? 5 : 7,
      showSymbol: daten.punkte.length <= 62, lineStyle: {color: thema.akzent, width: 2},
      itemStyle: {color: thema.akzent},
      data: daten.punkte.map(punkt => ({value: punkt.wert, itemStyle: hell(punkt)}))}
    : {type: 'bar', barGap: '-100%', barMaxWidth: thema.groesse * 3, itemStyle: {color: thema.akzent, borderRadius: [3, 3, 0, 0]},
      data: daten.punkte.map(punkt => ({value: punkt.wert, itemStyle: hell(punkt)}))};
  const vergleich = (daten.linien || []).map(linie => ({
    type: 'line', silent: true, symbol: 'none', connectNulls: false,
    lineStyle: {color: thema.leise, width: 1.5, type: 'dashed'},
    data: Array.isArray(linie.werte) ? linie.werte : daten.punkte.map(() => linie.werte),
  }));
  // Eine Lücke steht in der Grafik selbst: an der leeren Stelle klein und gedämpft „keine Daten“ (eine unsichtbare
  // Säule der Höhe 0 trägt den Text; bei vielen Punkten senkrecht, Überlappendes fällt weg).
  const viele = daten.punkte.length > (k.schmal ? 7 : 14);
  const nullen = daten.punkte.map(punkt => punkt.wert === null);
  const lueckenReihe = !daten.klein ? luecken(daten, thema, nullen, viele, 'bar') : [];
  if (daten.klein) {
    // Die kleine Grafik einer Kachel (14c): nur die Form, ohne Achsen und Beschriftung; die Zahl steht daneben.
    return {
      animation: false,
      grid: {left: 0, right: 0, top: 4, bottom: 0},
      xAxis: {type: 'category', show: false, data: daten.punkte.map(punkt => punkt.name)},
      yAxis: {type: 'value', show: false, min: k.striche[0].wert, max: k.striche.at(-1).wert},
      series: [{...haupt, silent: true, symbol: 'none', showSymbol: false}],
    };
  }
  return {
    animation: false,
    grid: {left: 4, right: 12, top: 12, bottom: 4},  // ECharts 6 hält die Beschriftung im Bild
    xAxis: {type: 'category', triggerEvent: true, data: daten.punkte.map(punkt => (k.schmal && punkt.kurz) || punkt.name),
      axisLabel: {...k.schrift, hideOverlap: true}, axisTick: {show: false},
      axisLine: {lineStyle: {color: thema.linie}}},
    yAxis: {type: 'value', min: k.striche[0].wert, max: k.striche.at(-1).wert, interval: k.schritt,
      axisLabel: {...k.schrift, formatter: k.beschriftung}, splitLine: {lineStyle: {color: thema.linie}}},
    series: [haupt, ...vergleich, ...lueckenReihe],
  };
}
