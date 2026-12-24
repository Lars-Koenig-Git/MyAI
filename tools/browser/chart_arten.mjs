// Beispiele für jede Art von host.chart (myai/web/js/myaiChart.js): erfundene Zahlen eines Cafés, in der festen Form.
// Gebraucht vom Browserlauf `charts` (jede Art auf einer echten Seite) und von tests/myai_chart.test.mjs.

const wochen = ['KW 45', 'KW 46', 'KW 47', 'KW 48', 'KW 49', 'KW 50', 'KW 51', 'KW 52'];
const punkteWochen = wochen.map(name => ({name: `Woche ${name.slice(3)}`, kurz: name}));
const tage = [['Montag', 'Mo'], ['Dienstag', 'Di'], ['Mittwoch', 'Mi'], ['Donnerstag', 'Do'], ['Freitag', 'Fr'],
  ['Samstag', 'Sa'], ['Sonntag', 'So']];
const punkteTage = tage.map(([name, kurz]) => ({name, kurz}));
const achse1500 = [{wert: 0, text: '0'}, {wert: 500, text: '500'}, {wert: 1000, text: '1.000'}, {wert: 1500, text: '1.500'}];

export const linien = {
  art: 'linien', titel: 'Instagram bringt die meisten Menschen zu dir', untertitel: 'Erreichte Menschen je Woche, 3.11.–28.12.',
  punkte: punkteWochen, achse: achse1500,
  reihen: [
    {name: 'Instagram', werte: [620, 700, 880, 760, 1010, 1180, 1240, 1320]},
    {name: 'Facebook', werte: [410, 380, 450, 420, 400, 470, 430, null]},
    {name: 'Google', werte: [200, 240, 260, 310, 330, 360, 420, 450]},
    {name: 'Newsletter', werte: [90, 95, 120, 110, 130, 125, 160, 170]},
  ],
};

export const linienDavor = {
  art: 'linien', titel: 'Mehr Besucher als im Zeitraum davor', untertitel: 'Besucher der Webseite je Woche, davor gestrichelt',
  einheit: 'Besucher', punkte: punkteWochen, achse: achse1500,
  reihen: [
    {name: 'Dieser Zeitraum', werte: [640, 700, 690, 810, 960, 1040, 1180, 1250]},
    {name: 'Davor', werte: [600, 580, 640, 610, 620, 700, 690, 720], davor: true},
  ],
};

export const saeulen = {
  art: 'saeulen', titel: 'Reels bekommen an jedem Tag die meisten Reaktionen', untertitel: 'Reaktionen je Wochentag, letzte 90 Tage',
  punkte: punkteTage,
  achse: [{wert: 0, text: '0'}, {wert: 50, text: '50'}, {wert: 100, text: '100'}, {wert: 150, text: '150'}],
  reihen: [
    {name: 'Reels', werte: [88, 94, 70, 120, 140, 130, 76]},
    {name: 'Bilder', werte: [40, 46, 38, 52, 61, 70, 34]},
    {name: 'Karussell', werte: [52, 61, null, 66, 74, 80, 45]},
  ],
};

export const gestapelt = {
  ...saeulen, art: 'saeulen', gestapelt: true, titel: 'Am Wochenende kommen die meisten Reaktionen zusammen',
  achse: [{wert: 0, text: '0'}, {wert: 100, text: '100'}, {wert: 200, text: '200'}, {wert: 300, text: '300'}],
  reihen: saeulen.reihen.map(reihe => ({...reihe, werte: reihe.werte.map(wert => (wert === null ? 0 : wert))})),
};

export const balken = {
  art: 'balken', titel: 'Reels erreichen fast doppelt so viele wie Bilder', untertitel: 'Erreichte Menschen je Beitragsart, Mittelwert',
  punkte: [
    {name: 'Reels', wert: 4200, text: '4.200'},
    {name: 'Karussell', wert: 2800, text: '2.800'},
    {name: 'Bilder', wert: 2200, text: '2.200'},
    {name: 'Beiträge mit Umfrage oder Gewinnspiel in den letzten drei Monaten', wert: 1500, text: '1.500'},
    {name: 'Stories', wert: null},
  ],
};

export const balkenOhneZahl = {
  art: 'balken', titel: 'Die Startseite wird am meisten besucht', einheit: 'Besuche', werte: false,
  punkte: [{name: 'Startseite', wert: 820}, {name: 'Speisekarte', wert: 610}, {name: 'Kontakt', wert: 240}],
  achse: [{wert: 0, text: '0'}, {wert: 400, text: '400'}, {wert: 800, text: '800'}, {wert: 1200, text: '1.200'}],
};

const zeiten = ['Morgens', 'Mittags', 'Nachmittags', 'Abends'];
export const raster = {
  art: 'raster', titel: 'Freitagabend und Samstag mittags kommen die meisten Reaktionen', untertitel: 'Reaktionen je Beitrag, Mittelwert',
  zeilen: tage.map(([name]) => name), spalten: zeiten,
  zellen: [[4, 7, 5, 9], [3, 6, 5, 10], [null, 5, 4, 8], [5, 8, 7, 12], [6, 9, 8, 21], [9, 24, 15, 14], [4, 8, 6, 5]],
  legende: {wenig: 'weniger', viel: 'mehr'},
};

export const rasterStunden = {
  art: 'raster', titel: 'Deine Follower sind abends am meisten online', untertitel: 'Aktive Follower je Stunde',
  zeilen: tage.map(([, kurz]) => kurz), spalten: Array.from({length: 12}, (_, nr) => String(nr * 2)),
  zellen: tage.map((_, tag) => Array.from({length: 12}, (__, nr) => (tag === 2 && nr < 3 ? null : Math.round(
    10 + 90 * Math.exp(-(((nr * 2) - 19) ** 2) / 18) + tag * 2 + nr)))),
};

export const ring = {
  art: 'ring', titel: 'Fast die Hälfte kommt über Google', untertitel: 'Besuche der Webseite nach Herkunft', mitte: '1.240 Besuche',
  teile: [
    {name: 'Google', wert: 570}, {name: 'Direkt', wert: 260}, {name: 'Instagram', wert: 174}, {name: 'Facebook', wert: 99},
    {name: 'Newsletter', wert: 62}, {name: 'Sonstige', wert: 75, sonstige: true},
  ],
};

export const verlauf = {
  art: 'verlauf', titel: 'Reichweite: 4.200, 12 % mehr als im Monat davor', ton: 'gut',
  punkte: [310, 340, 330, 360, null, 380, 370, 410, 400, 430, 420, 450, 470, 480].map((wert, nr) => ({name: `Tag ${nr + 1}`, wert})),
};

export const zeitleiste = {
  art: 'zeitleiste', titel: 'Drei Dinge laufen, eines ist erledigt', untertitel: 'Maßnahmen von Beginn bis Ende, je Woche',
  achse: [{wert: 0, text: '5.1.'}, {wert: 7, text: '12.1.'}, {wert: 14, text: '19.1.'}, {wert: 21, text: '26.1.'}, {wert: 28, text: '2.2.'}],
  heute: 12,
  eintraege: [
    {name: 'Buchungslink reparieren', von: 0, bis: 7, text: '5.–11.1.', erledigt: true},
    {name: 'Titel der Startseite neu schreiben', von: 5, bis: 15, text: '10.–19.1.'},
    {name: 'Kursseite mit Fotos und Preisen füllen', von: 9, bis: 24, text: '14.–28.1.'},
    {name: 'Eine Anzeige für den Anfängerkurs schalten', von: 21, bis: 28, text: '26.1.–1.2.'},
  ],
};

export const saeule = {
  art: 'saeule', titel: 'Umsatz nach Wochentag: 22,50 €',
  punkte: [{name: 'Montag', kurz: 'Mo', wert: 1000}, {name: 'Dienstag', kurz: 'Di', wert: 1250}, {name: 'Mittwoch', kurz: 'Mi', wert: null},
    {name: 'Dezember (bis 9.)', kurz: 'Dez', wert: 300, hell: true}],
  achse: [{wert: 0, text: '0 €'}, {wert: 500, text: '5 €'}, {wert: 1000, text: '10 €'}, {wert: 1500, text: '15 €'}],
  linien: [{text: 'Ziel 12,00 €', werte: 1200}, {text: 'Vorjahr', werte: [900, null, 1100, null]}],
};

export const linie = {...saeule, art: 'linie', titel: 'Umsatz im Verlauf: 22,50 €', linien: []};

export const BEISPIELE = {linien, linienDavor, saeulen, gestapelt, balken, balkenOhneZahl, raster, rasterStunden, ring, verlauf,
  zeitleiste, saeule, linie};
