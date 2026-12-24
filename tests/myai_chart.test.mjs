// 14c: host.chart (myai/web/js/myaiChart.js) zeichnet nur fertige, benannte Zahlen in fester Form.
import assert from 'node:assert/strict';
import test from 'node:test';

import { BEISPIELE } from '../tools/browser/chart_arten.mjs';
import { ARTEN, MAX_BILD_ZEILEN, MAX_PUNKTE, beschreibung, bildGueltig, bildTeile, ersatzTabelle, gueltig, hoeheFuer, optionen,
  zahlText, zeilenText } from '../myai/web/js/myaiChart.js';
import { legendeLayout, rasterLayout, rasterTreffer, stufeVon, zeitleisteLayout, zeitleisteTreffer } from '../myai/web/js/myaiChartPaint.js';

const daten = {
  art: 'saeule',
  titel: 'Umsatz nach Wochentag: 22,50 €',
  punkte: [
    {name: 'Montag', kurz: 'Mo', wert: 1000},
    {name: 'Dienstag', kurz: 'Di', wert: 1250},
    {name: 'Mittwoch', kurz: 'Mi', wert: null},
    {name: 'Dezember (bis 9.)', kurz: 'Dez', wert: 300, hell: true},
  ],
  achse: [{wert: 0, text: '0 €'}, {wert: 500, text: '5 €'}, {wert: 1000, text: '10 €'}, {wert: 1500, text: '15 €'}],
  linien: [{text: 'Ziel 12,00 €', werte: 1200}, {text: 'Vorjahr', werte: [900, null, 1100, null]}],
};
const thema = {tinte: '#111', schrift: 'sans-serif', groesse: 12, akzent: '#34a8c9', linie: '#ccc', leise: '#888',
  reihen: ['#34a8c9', '#e0a862', '#b99cf2', '#6cc78c', '#e4737c'], gut: '#6cc78c', schlecht: '#e4737c', grund: '#0f1c2b'};
const kopie = wert => structuredClone(wert);

test('only named, bounded data in the fixed form is drawn', () => {
  assert.ok(gueltig(daten));
  assert.ok(gueltig({...daten, art: 'linie', linien: []}));
  const punkt = {name: 'A', wert: 1};
  // Ein Punkt darf sein Wort mitbringen („Platz 3“ statt der Zahl, mit der die Linie gezeichnet wird); es steht beim Antippen und im Text.
  const mitWort = {...daten, art: 'linie', linien: [], punkte: daten.punkte.map(eins => ({...eins, text: 'Platz 3'}))};
  assert.ok(gueltig(mitWort));
  assert.equal(zeilenText(mitWort, 0), `${daten.punkte[0].name}: Platz 3`);
  assert.equal(gueltig({...mitWort, punkte: [{...mitWort.punkte[0], text: 'x'.repeat(41)}]}), false);
  for (const falsch of [
    null, [], {...daten, art: 'torte'}, {...daten, extra: 1}, {...daten, titel: ''},
    {...daten, punkte: []}, {...daten, punkte: Array.from({length: MAX_PUNKTE + 1}, () => punkt)},
    {...daten, punkte: [{...punkt, wert: Number.NaN}]}, {...daten, punkte: [{...punkt, wert: '1'}]},
    {...daten, punkte: [{...punkt, farbe: 'rot'}]}, {...daten, punkte: [{...punkt, name: 'a\nb'}]},
    {...daten, achse: [{wert: 0, text: '0'}]}, {...daten, achse: [{wert: 5, text: '5'}, {wert: 0, text: '0'}]},
    {...daten, linien: [{text: 'Vorjahr', werte: [1]}]}, {...daten, linien: [...daten.linien, daten.linien[0]]},
  ]) {
    assert.equal(gueltig(falsch), false, JSON.stringify(falsch)?.slice(0, 80));
  }
});

test('gaps stay gaps, started parts are lighter, comparisons are dashed lines and the axis says the words of MyAI', () => {
  const o = optionen(daten, thema, 800);
  const [saeulen, ziel, vorjahr] = o.series;
  assert.equal(saeulen.type, 'bar');
  assert.deepEqual(saeulen.data.map(punkt => punkt.value), [1000, 1250, null, 300], 'fehlend ist nie 0');
  assert.deepEqual(saeulen.data.map(punkt => punkt.itemStyle?.opacity ?? 1), [1, 1, 1, 0.45]);
  assert.deepEqual(ziel.data, [1200, 1200, 1200, 1200]);
  assert.deepEqual(vorjahr.data, [900, null, 1100, null]);
  for (const linie of [ziel, vorjahr]) assert.equal(linie.lineStyle.type, 'dashed');
  assert.deepEqual(o.xAxis.data, ['Montag', 'Dienstag', 'Mittwoch', 'Dezember (bis 9.)']);
  assert.equal(o.xAxis.triggerEvent, true, 'auch der Name unter der Säule lässt sich antippen');
  assert.deepEqual([o.yAxis.min, o.yAxis.max, o.yAxis.interval], [0, 1500, 500]);
  assert.deepEqual([0, 500, 1000, 1500, 250].map(o.yAxis.axisLabel.formatter), ['0 €', '5 €', '10 €', '15 €', '']);
  assert.deepEqual(optionen(daten, thema, 390).xAxis.data, ['Mo', 'Di', 'Mi', 'Dez'], 'am Handy die kurzen Namen');

  // Die Lücke steht in der Grafik: „keine Daten“ klein und gedämpft an der leeren Stelle, sonst nichts.
  const luecke = o.series.at(-1);
  assert.equal(o.series.length, 4);
  assert.deepEqual(luecke.data, [null, null, 0, null]);
  assert.equal(luecke.label.formatter, 'keine Daten');
  assert.equal(luecke.label.color, thema.leise);
  assert.ok(luecke.silent && luecke.itemStyle.color === 'transparent' && luecke.barGap === '-100%');
  assert.equal(optionen({...daten, punkte: daten.punkte.filter(punkt => punkt.wert !== null),
    linien: []}, thema, 800).series.length, 1, 'ohne Lücke kein Text');

  const linie = optionen({...daten, art: 'linie', linien: []}, thema, 800).series[0];
  assert.equal(linie.type, 'line');
  assert.equal(linie.connectNulls, false, 'eine Lücke in der Linie');
  assert.deepEqual(linie.data.map(punkt => punkt.value), [1000, 1250, null, 300]);
});

test('the small chart of a tile is only the shape: no axes, no gap text', () => {
  assert.ok(gueltig({...daten, linien: [], klein: true}));
  assert.equal(gueltig({...daten, klein: 'ja'}), false);
  const o = optionen({...daten, linien: [], klein: true}, thema, 300);
  assert.equal(o.series.length, 1);
  assert.equal(o.xAxis.show, false);
  assert.equal(o.yAxis.show, false);
});

test('an answer as a picture: title, lines, chart or a table of up to 60 rows, and the time and file at the foot', () => {
  const bild = {titel: 'Umsatz nach Wochentag · Dezember 2026', zeilen: ['Beträge in € · 4 von 5 Buchungen · 17,50 €',
    'vor 12 Uhr'], fuss: 'Stand: 14.12.2026, 14:02 · kasse.csv', grafik: daten};
  assert.ok(bildGueltig(bild));
  assert.deepEqual(bildTeile(bild).map(teil => teil.art),
    ['titel', 'zeile', 'zeile', 'grafik', 'legende', 'legende', 'fuss']);
  assert.equal(bildTeile(bild).at(4).text, '– – Ziel 12,00 €');
  const tabelle = {...bild, grafik: undefined, tabelle: [['Montag', '10,00 €'], ['Mittwoch', 'keine Daten']]};
  delete tabelle.grafik;
  assert.ok(bildGueltig(tabelle));
  assert.deepEqual(bildTeile(tabelle).filter(teil => teil.art === 'tabelle').map(teil => [teil.text, teil.wert]),
    tabelle.tabelle);
  for (const falsch of [
    {...bild, tabelle: tabelle.tabelle}, {...tabelle, tabelle: []},
    {...tabelle, tabelle: Array.from({length: MAX_BILD_ZEILEN + 1}, () => ['A', '1'])},
    {...bild, zeilen: ['a', 'b', 'c', 'd']}, {...bild, fuss: ''}, {...bild, grafik: {...daten, art: 'torte'}},
    {...bild, farbe: 'rot'},
  ]) {
    assert.equal(bildGueltig(falsch), false);
  }
});

test('every example of every kind is in the fixed form, has words for readers and a table', () => {
  assert.deepEqual(Object.values(BEISPIELE).map(beispiel => beispiel.art).filter((art, nr, alle) => alle.indexOf(art) === nr).sort(),
    [...ARTEN].sort(), 'jede Art hat ein Beispiel');
  for (const [name, beispiel] of Object.entries(BEISPIELE)) {
    assert.ok(gueltig(beispiel), name);
    assert.ok(beschreibung(beispiel).startsWith(beispiel.titel.replace(/[.:]?$/, '.')), name);
    const tabelle = ersatzTabelle(beispiel);
    assert.ok(tabelle.zeilen.length && tabelle.zeilen.every(zeile => zeile.length === tabelle.kopf.length), name);
    assert.ok(beschreibung(beispiel).length <= 1600, name);
  }
  assert.match(beschreibung(BEISPIELE.balken), /Reels 4\.200/);
  assert.match(beschreibung(BEISPIELE.balken), /Stories keine Daten/, 'fehlend ist nie 0');
  assert.match(beschreibung(BEISPIELE.verlauf), /Verlauf von 310 auf 480, niedrigster Wert 310, höchster 480/);
  assert.equal(zahlText(null), 'keine Daten');
  assert.equal(zahlText(1250.5, '€'), '1.250,5\u00a0€');
});

test('several lines: up to five (as many as Google Trends compares), equal length, a „davor“ is dashed in the colour of its series, a legend can hide series', () => {
  const daten = BEISPIELE.linien;
  assert.equal(daten.reihen.length, 4);
  assert.equal(gueltig({...daten, reihen: [...daten.reihen, {name: 'Fünfte', werte: daten.reihen[0].werte}]}), true);
  for (const falsch of [
    {...daten, reihen: []}, {...daten, reihen: [...daten.reihen, {name: 'Fünfte', werte: daten.reihen[0].werte}, {name: 'Sechste', werte: daten.reihen[0].werte}]},
    {...daten, reihen: [{name: 'Kurz', werte: [1, 2]}]}, {...daten, reihen: [{name: 'A', werte: daten.reihen[0].werte.map(() => 'x')}]},
    {...daten, reihen: [daten.reihen[0], daten.reihen[0]]}, {...daten, reihen: [{...daten.reihen[0], davor: true}]},
    {...daten, reihen: [{...daten.reihen[0], farbe: 'rot'}]}, {...daten, punkte: [{name: 'A', wert: 1}], reihen: [{name: 'A', werte: [1]}]},
    {...daten, art: 'torte'}, {...daten, untertitel: ''}, {...daten, achse: undefined},
  ]) {
    assert.equal(gueltig(falsch), false, JSON.stringify(falsch).slice(0, 90));
  }
  const o = optionen(daten, thema, 800);
  assert.deepEqual(o.series.map(reihe => reihe.name), ['Instagram', 'Facebook', 'Google', 'Newsletter']);
  assert.deepEqual(o.series.map(reihe => reihe.lineStyle.color), thema.reihen.slice(0, 4));
  assert.equal(new Set(o.series.map(reihe => reihe.symbol)).size, 4, 'auch ohne Farben unterscheidbar');
  assert.deepEqual(o.series[1].data.map(punkt => punkt.value), daten.reihen[1].werte, 'null bleibt eine Lücke');
  assert.equal(o.series[1].connectNulls, false);
  assert.equal(o.series.length, 4, 'ohne ganz leere Stelle kein Text');
  assert.deepEqual(o.xAxis.data.slice(0, 2), ['Woche 45', 'Woche 46']);
  assert.deepEqual(optionen(daten, thema, 390).xAxis.data.slice(0, 2), ['KW 45', 'KW 46']);
  assert.deepEqual(optionen(daten, thema, 800, {aus: [0, 2]}).series.map(reihe => reihe.name), ['Facebook', 'Newsletter']);

  const davor = optionen(BEISPIELE.linienDavor, thema, 800).series;
  assert.equal(davor[0].lineStyle.type, 'solid');
  assert.equal(davor[1].lineStyle.type, 'dashed');
  assert.equal(davor[1].lineStyle.color, davor[0].lineStyle.color, 'das „davor“ trägt die Farbe seiner Reihe');
  assert.equal(davor[1].showSymbol, false);

  const leer = kopie(daten);
  for (const reihe of leer.reihen) reihe.werte[3] = null;
  const luecke = optionen(leer, thema, 800).series.at(-1);
  assert.equal(luecke.label.formatter, 'keine Daten');
  assert.deepEqual(luecke.data, [null, null, null, 0, null, null, null, null], 'nur wo keine Reihe einen Wert hat');
  assert.deepEqual(optionen(leer, thema, 800, {aus: [0, 1, 2]}).series.at(-1).data[3], 0);
  assert.equal(zeilenText(daten, 0), 'Woche 45: Instagram 620 · Facebook 410 · Google 200 · Newsletter 90');
  assert.equal(zeilenText(daten, 7, [0]), 'Woche 52: Facebook keine Daten · Google 450 · Newsletter 170');
});

test('columns grouped or stacked: up to four series, gaps stay gaps, stacked columns share one stack', () => {
  const gruppiert = optionen(BEISPIELE.saeulen, thema, 800);
  assert.deepEqual(gruppiert.series.map(reihe => reihe.type), ['bar', 'bar', 'bar']);
  assert.ok(gruppiert.series.every(reihe => reihe.stack === undefined));
  assert.deepEqual(gruppiert.series[2].data.map(punkt => punkt.value), [52, 61, null, 66, 74, 80, 45]);
  const gestapelt = optionen(BEISPIELE.gestapelt, thema, 800);
  assert.ok(gestapelt.series.every(reihe => reihe.stack === 'summe'));
  assert.equal(gueltig({...BEISPIELE.saeulen, gestapelt: 'ja'}), false);
  assert.equal(gueltig({...BEISPIELE.saeulen, reihen: [{...BEISPIELE.saeulen.reihen[0], davor: true}, BEISPIELE.saeulen.reihen[1]]}),
    false, 'ein „davor“ gibt es nur bei Linien');
  assert.equal(gueltig({...BEISPIELE.saeulen, punkte: Array.from({length: 61}, (_, nr) => ({name: `P${nr}`})),
    reihen: [{name: 'A', werte: Array.from({length: 61}, () => 1)}]}), false, 'höchstens 60 Gruppen');
  const leer = kopie(BEISPIELE.saeulen);
  for (const reihe of leer.reihen) reihe.werte[2] = null;
  const luecke = optionen(leer, thema, 800).series.at(-1);
  assert.equal(luecke.type, 'line', 'der Text nimmt neben den Säulen keinen Platz');
  assert.equal(luecke.label.formatter, 'keine Daten');
});

test('horizontal bars: named, long names wrap, an optional text at the bar, a gap says „keine Daten“', () => {
  const daten = BEISPIELE.balken;
  assert.equal(gueltig({...daten, punkte: [{name: 'A', wert: 1, farbe: 'x'}]}), false);
  assert.equal(gueltig({...daten, punkte: Array.from({length: 31}, (_, nr) => ({name: `P${nr}`, wert: nr}))}), false);
  assert.equal(gueltig({...daten, werte: 'nein'}), false);
  assert.equal(gueltig({...daten, punkte: [{name: 'A', wert: 1, text: ''}]}), false);
  assert.ok(gueltig({...daten, achse: undefined}));
  const o = optionen(daten, thema, 390);
  assert.equal(o.yAxis.type, 'category');
  assert.equal(o.yAxis.inverse, true, 'die erste Gruppe steht oben');
  assert.equal(o.yAxis.axisLabel.overflow, 'break');
  assert.ok(o.yAxis.axisLabel.width <= 390 * 0.34 + 1, 'Namen brechen um statt den Balken zu verdrängen');
  assert.match(o.yAxis.axisLabel.formatter(daten.punkte[3].name), /^Beiträge mit Umfrage .*…$/, 'ein sehr langer Name wird gekürzt');
  assert.equal(o.yAxis.axisLabel.formatter('Reels'), 'Reels');
  assert.equal(o.xAxis.show, false, 'ohne Achse nur der Text am Balken');
  assert.equal(o.series[0].label.formatter({dataIndex: 0}), '4.200');
  assert.equal(o.series[0].label.formatter({dataIndex: 1}), '2.800');
  assert.deepEqual(o.series[0].data.map(punkt => punkt.value), [4200, 2800, 2200, 1500, 0]);
  assert.equal(o.series[0].data[4].label.formatter, 'keine Daten');
  assert.equal(o.series[0].data[4].itemStyle.color, 'transparent', 'fehlend ist nie ein Balken');
  assert.equal(optionen({...daten, werte: false}, thema, 390).series[0].label.show, false);
  const mitAchse = optionen(BEISPIELE.balkenOhneZahl, thema, 800);
  assert.deepEqual([mitAchse.xAxis.min, mitAchse.xAxis.max, mitAchse.xAxis.show], [0, 1200, true]);
  assert.equal(mitAchse.series[0].label.show, false);
  assert.ok(hoeheFuer(daten, 390) > hoeheFuer(daten, 800), 'am Handy mehr Platz für umbrochene Namen');
  assert.equal(hoeheFuer(daten, 800), 14 + 5 * 44);
});

test('the raster of weekday × time: empty fields stay empty, five steps, taps find the field', () => {
  const daten = BEISPIELE.raster;
  const kopf = {...daten};
  for (const falsch of [
    {...kopf, zellen: daten.zellen.slice(1)}, {...kopf, zellen: daten.zellen.map(zeile => zeile.slice(1))},
    {...kopf, zeilen: Array.from({length: 13}, (_, nr) => `Z${nr}`), zellen: Array.from({length: 13}, () => [1, 2, 3, 4])},
    {...kopf, spalten: Array.from({length: 25}, (_, nr) => `S${nr}`), zellen: daten.zeilen.map(() => Array.from({length: 25}, () => 1))},
    {...kopf, zellen: daten.zellen.map(zeile => zeile.map(() => '1'))}, {...kopf, legende: {wenig: 'a'}},
    {...kopf, zeilen: []}, {...kopf, farbe: 'rot'},
  ]) {
    assert.equal(gueltig(falsch), false, JSON.stringify(falsch).slice(0, 80));
  }
  assert.ok(gueltig({...kopf, legende: undefined}));
  assert.equal(optionen(daten, thema, 800), null, 'das Raster zeichnet MyAI selbst');
  const layout = rasterLayout(daten, 390, thema);
  assert.equal(layout.felder.length, 28);
  assert.equal(layout.felder[8].wert, null);
  assert.equal(layout.felder[8].stufe, null, 'ein leeres Feld hat keine Stufe, nie die niedrigste');
  assert.deepEqual([layout.min, layout.max], [3, 24]);
  assert.deepEqual([3, 24, 10, 13.5].map(wert => stufeVon(wert, 3, 24)), [0, 4, 1, 2]);
  assert.equal(stufeVon(5, 5, 5), 4, 'lauter gleiche Werte');
  assert.ok(layout.felder.every(feld => feld.x >= 0 && feld.x + feld.w <= 390 && feld.w > 30), 'jedes Feld ist am Handy antippbar');
  assert.ok(layout.feldHoehe >= 28, 'und mindestens so hoch wie ein Finger breit');
  const feld = layout.felder[5];  // Dienstag, Mittags
  assert.equal(rasterTreffer(layout, feld.x + feld.w / 2, feld.y + feld.h / 2, daten), 5);
  assert.equal(rasterTreffer(layout, feld.x + feld.w + 0.5, feld.y + feld.h / 2, daten), 5, 'die Lücke teilen sich die Nachbarn');
  assert.equal(rasterTreffer(layout, feld.x + feld.w + 2.5, feld.y + feld.h / 2, daten), 6);
  assert.equal(rasterTreffer(layout, 2, 2, daten), -1);
  assert.equal(rasterTreffer(layout, 380, layout.unten + 40, daten), -1);
  assert.equal(zeilenText(daten, 5), 'Dienstag, Mittags: 6');
  assert.equal(zeilenText(daten, 8), 'Mittwoch, Morgens: keine Daten');
  const stunden = rasterLayout(BEISPIELE.rasterStunden, 390, thema);
  assert.ok(stunden.schritt >= 1 && stunden.felder.length === 84);
  assert.equal(hoeheFuer(daten, 390, thema), layout.hoehe);
  assert.equal(rasterLayout(BEISPIELE.rasterStunden, 390, {...thema, groesse: 24}).legendeZeilen, 2, 'die Legende bricht um');
  assert.equal(rasterLayout({...daten, zellen: daten.zellen.map(zeile => zeile.map(() => null))}, 390, thema).max, 0);
});

test('the timeline: one bar per task on a week axis, „heute“ is a line, done tasks are paler, taps find the row', () => {
  const daten = BEISPIELE.zeitleiste;
  for (const falsch of [
    {...daten, eintraege: []}, {...daten, farbe: 'rot'}, {...daten, heute: 99}, {...daten, heute: '12'},
    {...daten, eintraege: [{...daten.eintraege[0], von: 8, bis: 7}]}, {...daten, eintraege: [{...daten.eintraege[0], bis: 29}]},
    {...daten, eintraege: [{...daten.eintraege[0], von: null}]}, {...daten, eintraege: [{...daten.eintraege[0], text: ''}]},
    {...daten, eintraege: [{...daten.eintraege[0], erledigt: 'ja'}]}, {...daten, achse: [daten.achse[0]]},
    {...daten, eintraege: Array.from({length: 41}, () => daten.eintraege[0])},
  ]) {
    assert.equal(gueltig(falsch), false, JSON.stringify(falsch).slice(0, 80));
  }
  assert.ok(gueltig({...daten, heute: undefined}), 'ohne „heute“ ist es auch eine Zeitleiste');
  assert.equal(optionen(daten, thema, 800), null, 'die Zeitleiste zeichnet MyAI selbst');
  const handy = zeitleisteLayout(daten, 390, thema);
  assert.equal(handy.zeilen.length, 4);
  assert.ok(handy.zeilen.every(zeile => zeile.von >= 0 && zeile.von + zeile.breit <= 390 && zeile.breit >= 8), 'jeder Balken liegt im Bild');
  assert.ok(handy.hoeheZeile >= 36, 'am Handy ist eine Zeile so hoch wie ein Finger breit');
  assert.ok(handy.zeilen[0].erledigt && !handy.zeilen[1].erledigt);
  assert.ok(handy.mitLegende, 'mit Erledigtem steht die Legende da');
  assert.ok(handy.heute > handy.striche[1].x && handy.heute < handy.striche[2].x, 'heute liegt in der zweiten Woche');
  assert.equal(zeitleisteLayout({...daten, heute: undefined}, 390, thema).heute, null);
  assert.deepEqual(zeitleisteLayout({...daten, heute: 1}, 390, thema).striche.map(strich => strich.verdeckt), daten.achse.map((_, nr) => nr === 0), 'kein Datum unter der Linie „heute“');
  assert.equal(zeitleisteLayout({...daten, eintraege: daten.eintraege.map(eins => ({...eins, erledigt: undefined}))}, 390, thema).mitLegende, false);
  const pc = zeitleisteLayout(daten, 900, thema);
  assert.ok(pc.links > 100 && pc.zeilen[2].von > pc.links, 'am PC stehen die Namen links von den Balken');
  const zeile = handy.zeilen[2];
  assert.equal(zeitleisteTreffer(handy, zeile.von + 3, zeile.oben + 5, daten), 2);
  assert.equal(zeitleisteTreffer(handy, 100, 2, daten), -1);
  assert.equal(zeitleisteTreffer(handy, 100, handy.unten + 10, daten), -1);
  assert.equal(zeilenText(daten, 0), 'Buchungslink reparieren: 5.–11.1., erledigt');
  assert.equal(zeilenText(daten, 3), 'Eine Anzeige für den Anfängerkurs schalten: 26.1.–1.2.');
  assert.equal(hoeheFuer(daten, 390, thema), handy.hoehe);
  assert.match(beschreibung(daten), /Titel der Startseite neu schreiben: 10\.–19\.1\./);
  assert.deepEqual(ersatzTabelle(daten).kopf, ['Name', 'Zeitraum']);
});

test('the ring for shares: at most five parts and „Sonstige“, only positive totals, centre text', () => {
  const daten = BEISPIELE.ring;
  assert.equal(daten.teile.length, 6);
  for (const falsch of [
    {...daten, teile: [...daten.teile, {name: 'Noch mehr', wert: 1}]},
    {...daten, teile: daten.teile.map(teil => ({...teil, sonstige: undefined}))},
    {...daten, teile: [{...daten.teile.at(-1)}, ...daten.teile.slice(0, -1)]},
    {...daten, teile: [{name: 'A', wert: 0}]}, {...daten, teile: [{name: 'A', wert: -1}, {name: 'B', wert: 3}]},
    {...daten, teile: [{name: 'A', wert: null}]}, {...daten, teile: []}, {...daten, mitte: ''},
    {...daten, teile: [{name: 'A', wert: 1, sonstige: true}, {name: 'B', wert: 1, sonstige: true}]},
    {...daten, teile: [null]},
  ]) {
    assert.equal(gueltig(falsch), false, JSON.stringify(falsch).slice(0, 80));
  }
  assert.ok(gueltig({...daten, teile: daten.teile.slice(0, 5), mitte: undefined}));
  const o = optionen(daten, thema, 390);
  assert.equal(o.series[0].type, 'pie');
  assert.equal(o.series[0].data.length, 6);
  assert.deepEqual(o.series[0].data.slice(0, 5).map(teil => teil.itemStyle.color), thema.reihen);
  assert.equal(o.series[0].data[5].itemStyle.color, thema.leise, 'Sonstige ist gedämpft');
  assert.equal(o.series[1].label.formatter, '1.240\nBesuche');
  assert.equal(optionen({...daten, mitte: undefined}, thema, 390).series.length, 1);
  assert.equal(zeilenText(daten, 0), 'Google: 46\u00a0%');
  assert.equal(zeilenText({...daten, teile: [{name: 'A', wert: 1, text: '33,3 %'}, {name: 'B', wert: 2}]}, 0), 'A: 33,3 %');
  assert.equal(ersatzTabelle(daten).zeilen.map(zeile => zeile[1]).join(' '),
    ['46', '21', '14', '8', '5', '6'].map(zahl => `${zahl}\u00a0%`).join(' '));
});

test('the small line of a tile: shape only, no axes, tone colours, a gap stays open, words for readers', () => {
  const daten = BEISPIELE.verlauf;
  for (const falsch of [
    {...daten, punkte: [{name: 'A', wert: 1}]}, {...daten, ton: 'schön'}, {...daten, punkte: [{name: 'A', wert: 1, hell: true}, {name: 'B', wert: 2}]},
    {...daten, punkte: daten.punkte.map(punkt => ({...punkt, kurz: 'x'}))},
  ]) {
    assert.equal(gueltig(falsch), false);
  }
  const o = optionen(daten, thema, 200);
  assert.equal(o.xAxis.show, false);
  assert.equal(o.yAxis.show, false);
  assert.equal(o.series[0].connectNulls, false);
  assert.equal(o.series[0].lineStyle.color, thema.gut);
  assert.equal(optionen({...daten, ton: 'schlecht'}, thema, 200).series[0].lineStyle.color, thema.schlecht);
  assert.equal(optionen({...daten, ton: undefined}, thema, 200).series[0].lineStyle.color, thema.akzent);
  assert.equal(o.series[0].data[4], null, 'die Lücke bleibt');
  assert.equal(o.series[0].data.at(-1).symbol, 'circle', 'der letzte Wert trägt einen Punkt');
  assert.ok(o.yAxis.min < 310 && o.yAxis.max > 480);
  assert.ok(optionen({...daten, punkte: daten.punkte.map(punkt => ({...punkt, wert: 5}))}, thema, 200).yAxis.max > 5, 'lauter gleiche Werte');
  assert.ok(optionen(daten, thema, 400, {bild: true}).series[0].data.at(-1).label.show, 'im Dokument mit Zahlen am Anfang und Ende');
});

test('the old calls stay valid: column, line, small column, unit and subtitle are new optional words', () => {
  assert.ok(gueltig({...daten, untertitel: 'Dez 2026', einheit: '€'}));
  assert.equal(gueltig({...daten, untertitel: 'x'.repeat(161)}), false);
  assert.equal(gueltig({...daten, einheit: 'x'.repeat(17)}), false);
  assert.equal(gueltig({...daten, reihen: []}), false, 'Reihen gibt es nur bei linien und saeulen');
  assert.equal(gueltig({...daten, punkte: [{name: 'A', wert: 1, text: '1'}]}), false);
  assert.match(beschreibung(daten), /^Umsatz nach Wochentag: 22,50 €\. Montag 1\.000, Dienstag 1\.250, Mittwoch keine Daten,/);
});

test('legends in a picture break into lines and keep a colour for every entry', () => {
  const eintraege = BEISPIELE.linien.reihen.map((reihe, nr) => ({name: reihe.name, farbe: thema.reihen[nr]}));
  const breit = legendeLayout(eintraege, 800, thema);
  assert.equal(new Set(breit.plaetze.map(platz => platz.y)).size, 1);
  const schmal = legendeLayout(eintraege, 200, thema);
  assert.ok(new Set(schmal.plaetze.map(platz => platz.y)).size > 1, 'umgebrochen');
  assert.ok(schmal.hoehe > breit.hoehe);
  assert.ok(schmal.plaetze.every(platz => platz.x < 200));
});
