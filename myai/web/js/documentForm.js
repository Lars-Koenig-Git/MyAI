// Paket 18 · Belegtes Dokument, Bauteil A: der gemeinsame Aufbau (Analyse, Plan, Arbeitsauftrag, Erfolgsbericht).
//
// Kein neues Dokumentformat: ein Dokument bleibt Markdown mit Fassungen. Der Aufbau ist eine Kopfzeile
// „Art: Plan · 15.12.2026 · Aufwand: …“ und feste Überschriften. Nur Dokumente mit dieser Zeile bekommen Hinweise,
// alle anderen bleiben unberührt. Hier steht nur, was der Text allein sagt (reine Funktionen, keine Oberfläche).
//
// Eine „Stelle“ ist, was MyAI beim Einfügen aus einer Auswertung schreibt: optional die Grafik als Bild, die
// Zahlenzeile und zuletzt die Quellenzeile (ein Link „Quelle: …“), jeweils als eigener Absatz.
//
// Hinweise sind eine Liste von {art, stelle: {zeile, text}, satz}; sie sperren nie das Speichern. ``hinweise(text, daten)``
// ist die eine Sammelfunktion: aus dem Text allein (A) und, wenn die Seite Daten gelesen hat, aus den Daten (B,
// documentBelege.js). Die Oberfläche liest nur diese Liste und ``hinweisArten``.

import { belegHinweise, parseAnker } from './documentBelege.js';

export const ARTEN = ['Analyse', 'Plan', 'Arbeitsauftrag', 'Erfolgsbericht'];
export const ABSCHNITTE = ['Aussagen', 'Grafiken', 'Annahmen', 'Grenzen', 'Quellen'];

const AUFWAND = {
  Analyse: 'keiner',
  Plan: 'Stunden und Euro',
  Arbeitsauftrag: 'Stunden',
  Erfolgsbericht: 'Stunden und Euro, tatsächlich',
};

/** Die Reihenfolge der Weiterführung: aus einer Analyse wird ein Plan, daraus ein Arbeitsauftrag, daraus ein Bericht. */
export const naechsteArt = art => (ARTEN.includes(art) ? ARTEN[ARTEN.indexOf(art) + 1] || null : null);

/** Die Hinweisarten und was die Person dazu tun kann („bestaetigen“ ändert das Dokument; ein Hinweis mit
 * ``aktualisieren: {kachel}`` ersetzt die Stelle aus ihrer Ansicht; sonst „Zur Stelle“). */
export const hinweisArten = {
  'quelle-fehlt': {aktion: 'stelle'},
  'grafik-ohne-aussage': {aktion: 'stelle'},
  'annahme-offen': {aktion: 'bestaetigen'},
  'quellen-widersprechen': {aktion: 'stelle'},
  'quelle-alt': {aktion: 'stelle'},
  'zahl-passt-nicht': {aktion: 'stelle'},
  'zahl-geaendert': {aktion: 'stelle'},
};

export const datumText = (wann = new Date()) => {
  const tag = wann instanceof Date ? wann : new Date(wann ?? Date.now());
  return (Number.isNaN(tag.getTime()) ? new Date() : tag).toLocaleDateString('de-DE', {day: '2-digit', month: '2-digit', year: 'numeric'});
};

const zeilenVon = text => String(text ?? '').replace(/\r\n?/g, '\n').split('\n');
const entschuetzt = text => String(text).replace(/\\([\\`*_{}[\]()#+\-.!|>~<])/g, '$1');
const kurz = (text, grenze = 50) => {
  const rein = entschuetzt(text).replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[*_`]/g, '').replace(/\s+/g, ' ').trim();
  return rein.length > grenze ? `${rein.slice(0, grenze - 1).trimEnd()} …` : rein;
};

/** Die Kopfzeile des Aufbaus: „Art: Plan · 15.12.2026 · Aufwand: Stunden und Euro“. */
const kopfzeile = (art, datum) => `Art: ${art} · ${datum} · Aufwand: ${AUFWAND[art]}`;

/** Das leere Gerüst einer Vorlage: {title, text}. Ohne Modell, ohne Daten. */
export function vorlage(art, {titel = '', datum = datumText()} = {}) {
  if (!ARTEN.includes(art)) throw new TypeError('art');
  const name = String(titel).replace(/\s+/g, ' ').trim() || art;
  const text = [`# ${name}`, '', kopfzeile(art, datum), '', 'Frage:', '', 'Empfehlung:', '', 'Ziel:', '',
    ...ABSCHNITTE.flatMap(abschnitt => [`## ${abschnitt}`, ''])].join('\n');
  return {title: name, text};
}

const KOPF = /^Art:\s*(Analyse|Plan|Arbeitsauftrag|Erfolgsbericht)\s*(?:·\s*(.*))?$/;

/** Die Art eines Dokuments aus seiner Kopfzeile (die ersten Zeilen genügen) oder null. */
export function formArt(text) {
  let gesehen = 0;
  for (const zeile of zeilenVon(text)) {
    if (!zeile.trim()) continue;
    if (++gesehen > 6) break;
    const treffer = KOPF.exec(zeile.trim());
    if (treffer) return treffer[1];
  }
  return null;
}

const AUFGABE = /^(\s*[-*+]\s+)\[([ xX])\]\s+(.*)$/;
const LISTE = /^\s*(?:[-*+]|\d+[.)])\s+(.*)$/;
const UEBERSCHRIFT = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const BILD = /^!\[((?:\\.|[^\]\\])*)\]\(([^)\s]*)\)$/;
const QUELLE = /^\[((?:\\.|[^\]\\])+)\]\((#ansicht-[^)\s]+|https:\/\/[^)\s]+)\)$/;
const ZAHL = /€|\d\s?%|\d,\d/;
const LINK = /(!?)\[((?:\\.|[^\]\\])*)\]\(([^)\s]*)\)/g;

/** Die Links eines Absatzes (ohne Bilder): [{text, href}]. */
const linksVon = roh => [...String(roh).matchAll(LINK)].filter(eins => !eins[1]).map(eins => ({text: entschuetzt(eins[2]).trim(), href: eins[3]}));
/** Der Absatz ohne seine Links und Bilder (die Zahlen im Linktext, etwa ein Datum, zählen nicht). */
const ohneLinks = roh => entschuetzt(String(roh).replace(LINK, ' ')).replace(/\s+/g, ' ').trim();
const EURO = /€|\b(?:euro|eur)\b/i;

/** Ob eine Annahme Geld nennt: solche werden nie mit „Alle bestätigen“ bestätigt. */
export const istEuroAnnahme = text => EURO.test(String(text));

function absaetze(zeilen) {
  const liste = [];
  let abschnitt = '';
  let offen = null;
  let zaun = '';
  const schliessen = () => {
    if (!offen) return;
    const roh = offen.zeilen.join(' ').trim();
    const bild = BILD.exec(roh);
    const quelle = bild ? null : QUELLE.exec(roh);
    liste.push({
      zeile: offen.von, bis: offen.bis, abschnitt, roh, text: kurz(roh, 4000),
      kind: bild ? 'bild' : quelle ? 'quelle' : 'text',
      alt: bild ? entschuetzt(bild[1]).trim() : '',
      quelle: quelle ? {text: entschuetzt(quelle[1]), href: quelle[2]} : null,
    });
    offen = null;
  };
  zeilen.forEach((zeile, index) => {
    if (/^\s{0,3}(```|~~~)/.test(zeile)) {
      schliessen();
      zaun = zaun ? '' : zeile.trim().slice(0, 3);
      liste.push({zeile: index, bis: index, abschnitt, roh: zeile, text: '', kind: 'code'});
      return;
    }
    if (zaun) return;
    if (!zeile.trim()) { schliessen(); return; }
    const kopf = UEBERSCHRIFT.exec(zeile);
    if (kopf) {
      schliessen();
      if (kopf[1].length === 2) abschnitt = kopf[2].trim();
      liste.push({zeile: index, bis: index, abschnitt, roh: zeile, text: kopf[2].trim(), kind: 'ueberschrift', stufe: kopf[1].length});
      return;
    }
    const aufgabe = AUFGABE.exec(zeile);
    if (aufgabe) {
      schliessen();
      liste.push({zeile: index, bis: index, abschnitt, roh: zeile, text: kurz(aufgabe[3], 4000), kind: 'aufgabe', erledigt: aufgabe[2] !== ' '});
      return;
    }
    const eintrag = LISTE.exec(zeile);
    if (eintrag) {
      schliessen();
      liste.push({zeile: index, bis: index, abschnitt, roh: eintrag[1].trim(), text: kurz(eintrag[1], 4000), kind: 'liste'});
      return;
    }
    if (/^\s*\|/.test(zeile)) { schliessen(); liste.push({zeile: index, bis: index, abschnitt, roh: zeile, text: '', kind: 'tabelle'}); return; }
    if (!offen) offen = {von: index, bis: index, zeilen: []};
    offen.zeilen.push(zeile.trim());
    offen.bis = index;
  });
  schliessen();
  return liste;
}

/**
 * Der Aufbau eines Dokuments: {art, datum, felder: {frage, empfehlung, ziel}, abschnitte: [{name, zeile}], stellen,
 * bilder, annahmen} oder null, wenn die Kopfzeile fehlt. Eine Stelle: {zeile, bild, alt, zahlen, quelle, texte}.
 */
export function parseForm(text) {
  const zeilen = zeilenVon(text);
  const art = formArt(text);
  if (!art) return null;
  const liste = absaetze(zeilen);
  const kopf = zeilen.map(zeile => KOPF.exec(zeile.trim())).find(Boolean);
  const datum = (kopf?.[2] || '').split('·').map(teil => teil.trim()).find(teil => /^\d{1,2}\.\d{1,2}\.\d{4}$/.test(teil)) || '';

  const stellen = [];
  const inStelle = new Set();
  let puffer = [];
  liste.forEach((absatz, index) => {
    if (absatz.kind === 'bild') puffer = [index];
    else if (absatz.kind === 'text') puffer.push(index);
    else if (absatz.kind === 'quelle') {
      const mit = puffer.map(nummer => liste[nummer]);
      const bild = mit[0]?.kind === 'bild' ? mit[0] : null;
      const texte = mit.filter(eins => eins.kind === 'text');
      stellen.push({zeile: (mit[0] || absatz).zeile, bis: absatz.bis, bild: Boolean(bild), alt: bild?.alt || '', zahlen: texte.length > 0,
        quelle: absatz.quelle, texte: [...texte.map(eins => eins.text), absatz.text],
        inhalt: texte.map(eins => ohneLinks(eins.roh)).join(' ').trim(), erste: texte[0]?.text || '',
        links: [...texte.flatMap(eins => linksVon(eins.roh)), {text: absatz.quelle.text, href: absatz.quelle.href}]});
      for (const nummer of [...puffer, index]) inStelle.add(nummer);
      puffer = [];
    } else puffer = [];
  });

  const felder = {};
  for (const [schluessel, name] of [['frage', 'Frage'], ['empfehlung', 'Empfehlung'], ['ziel', 'Ziel']]) {
    const hier = liste.find(absatz => absatz.kind === 'text' && absatz.roh.startsWith(`${name}:`));
    felder[schluessel] = hier ? hier.roh.slice(name.length + 1).trim() : '';
  }
  return {
    art, datum, felder, stellen, liste, inStelle,
    abschnitte: liste.filter(absatz => absatz.kind === 'ueberschrift' && absatz.stufe === 2).map(absatz => ({name: absatz.text, zeile: absatz.zeile})),
    annahmen: liste.filter(absatz => absatz.kind === 'aufgabe' && absatz.abschnitt === 'Annahmen')
      .map(absatz => ({zeile: absatz.zeile, text: absatz.text, offen: !absatz.erledigt, euro: istEuroAnnahme(absatz.text)})),
  };
}

/**
 * Die Einheiten, die Daten prüfen: eine Stelle (Zahlenzeile mit ihrer Quellenzeile) oder ein Satz mit einem Link:
 * [{zeile, bis, stelle (Text für „Zur Stelle“), text (ohne Links), links: [{text, href}], einfach}]; ``einfach``: eine Stelle aus
 * genau einer Zahlenzeile (nur eine solche lässt sich aus ihrer Ansicht ersetzen).
 */
export function einheiten(form) {
  const aus = form.stellen.filter(stelle => stelle.zahlen).map(stelle => ({zeile: stelle.zeile, bis: stelle.bis, stelle: stelle.erste,
    text: stelle.inhalt, links: stelle.links, einfach: stelle.texte.length === 2}));
  form.liste.forEach((absatz, index) => {
    if ((absatz.kind !== 'text' && absatz.kind !== 'liste') || form.inStelle.has(index)) return;
    const links = linksVon(absatz.roh);
    if (links.length) aus.push({zeile: absatz.zeile, bis: absatz.bis, stelle: absatz.text, text: ohneLinks(absatz.roh), links});
  });
  return aus;
}

/** Was die Seite lesen muss, um die Hinweise aus Daten zu rechnen: {vergleich, kacheln} oder null (ohne Aufbau, ohne Links). */
export function belegBedarf(text) {
  const form = parseForm(text);
  if (!form) return null;
  const links = einheiten(form).flatMap(einheit => einheit.links);
  const kacheln = new Set();
  let vergleich = false;
  for (const link of links) {
    const anker = parseAnker(link.href);
    if (!anker) vergleich ||= /^https:\/\//.test(link.href);
    else if (anker.kachel === 'vergleich') vergleich = true;
    else if (anker.kachel !== 'aktion') kacheln.add(anker.kachel); // die Aktion hat keine behaltene Ansicht zu lesen
  }
  return vergleich || kacheln.size ? {vergleich, kacheln: [...kacheln].slice(0, 12)} : null;
}

/**
 * Die Hinweise: [{art, stelle: {zeile, text}, satz}], nach Zeile. Sie sperren nie das Speichern. Aus dem Text allein
 * (Quelle fehlt, Grafik ohne Aussage, Annahme offen); mit ``daten`` (was ``ansicht`` zum Vergleich und zu den Ansichten
 * sagt, siehe documentBelege.js) auch die Hinweise zu Quelle und Zahl.
 */
export function hinweise(text, daten = null) {
  const form = parseForm(text);
  if (!form) return [];
  const aus = [];
  form.liste.forEach((absatz, index) => {
    if (absatz.kind === 'text' || absatz.kind === 'liste') {
      const belegt = form.inStelle.has(index) || /\]\(|https?:\/\//.test(absatz.roh);
      if (absatz.abschnitt === 'Aussagen' && ZAHL.test(absatz.text) && !belegt) {
        aus.push({art: 'quelle-fehlt', stelle: {zeile: absatz.zeile, text: absatz.text},
          satz: `Bei „${kurz(absatz.text)}“ fehlt die Quelle.`});
      }
    } else if (absatz.kind === 'bild') {
      const stelle = form.stellen.find(eine => eine.zeile === absatz.zeile);
      if (!stelle || !stelle.zahlen) {
        aus.push({art: 'grafik-ohne-aussage', stelle: {zeile: absatz.zeile, text: absatz.alt},
          satz: `Zur Grafik „${kurz(absatz.alt || 'ohne Namen')}“ fehlt der Satz mit der Zahl und der Quelle.`});
      }
    }
  });
  for (const annahme of form.annahmen) {
    if (!annahme.offen) continue;
    aus.push({art: 'annahme-offen', stelle: {zeile: annahme.zeile, text: annahme.text},
      satz: annahme.euro ? `Annahme mit Euro noch offen: ${kurz(annahme.text)}` : `Annahme noch offen: ${kurz(annahme.text)}`});
  }
  if (daten) aus.push(...belegHinweise(einheiten(form), daten, kurz));
  return aus.sort((links, rechts) => links.stelle.zeile - rechts.stelle.zeile);
}

/**
 * Ersetzt genau die Absätze einer Stelle (Grafik, Zahlenzeile, Quellenzeile) durch ``teile`` (Markdown-Absätze) als ein
 * Text: {text, anzahl}. Gefunden wird nur die Stelle, die noch genau so dasteht, wie ``ziel`` sie nannte: dieselbe Zahlenzeile
 * mit derselben Adresse der Quelle und ohne einen später ergänzten Absatz dazwischen; an ihrer Zeile, sonst als die einzige
 * mit diesen Angaben. Ist sie nicht mehr eindeutig die unveränderte, bleibt alles. Alle anderen Zeilen bleiben Zeichen für Zeichen.
 */
export function ersetzeStelle(text, ziel, teile) {
  const form = parseForm(text);
  const gleiche = (form ? form.stellen.filter(stelle => stelle.zahlen) : [])
    .filter(stelle => stelle.erste === ziel.text && stelle.quelle.href === ziel.href && stelle.texte.length === 2);
  const dort = gleiche.filter(stelle => stelle.zeile === ziel.zeile);
  const eine = dort.length ? (dort.length === 1 ? dort[0] : null) : (gleiche.length === 1 ? gleiche[0] : null);
  if (!eine || !teile.length) return {text: String(text ?? ''), anzahl: 0};
  const zeilen = zeilenVon(text);
  zeilen.splice(eine.zeile, eine.bis - eine.zeile + 1, ...teile.join('\n\n').split('\n'));
  return {text: zeilen.join('\n'), anzahl: 1};
}

/** Die offenen Annahmen, geteilt: ``alle`` (ohne Geld, mit „Alle bestätigen“) und ``einzeln`` (mit €, nur einzeln). */
export function annahmenGruppen(liste) {
  const offen = liste.filter(hinweis => hinweis.art === 'annahme-offen');
  return {
    alle: offen.filter(hinweis => !istEuroAnnahme(hinweis.stelle.text)),
    einzeln: offen.filter(hinweis => istEuroAnnahme(hinweis.stelle.text)),
  };
}

const KAESTCHEN = /\[ \]/;

/**
 * Setzt bei den genannten offenen Annahmen ([{zeile, text}]) das Häkchen: {text, anzahl}. Steht die Annahme nicht mehr
 * in dieser Zeile (das Dokument hat sich bewegt), wird sie an ihrem Wortlaut wiedergefunden; sonst bleibt sie.
 */
export function bestaetigen(text, ziele) {
  const zeilen = zeilenVon(text);
  const form = parseForm(text);
  if (!form) return {text: String(text ?? ''), anzahl: 0};
  const offen = form.annahmen.filter(annahme => annahme.offen);
  const benutzt = new Set();
  let anzahl = 0;
  for (const ziel of ziele) {
    const dort = offen.find(annahme => annahme.zeile === ziel.zeile && annahme.text === ziel.text && !benutzt.has(annahme.zeile))
      || offen.find(annahme => annahme.text === ziel.text && !benutzt.has(annahme.zeile));
    if (!dort) continue;
    benutzt.add(dort.zeile);
    zeilen[dort.zeile] = zeilen[dort.zeile].replace(KAESTCHEN, '[x]');
    anzahl += 1;
  }
  return {text: zeilen.join('\n'), anzahl};
}

/** „Alle bestätigen“: alle offenen Annahmen ohne Geld. Annahmen mit € bleiben offen. */
export function alleBestaetigen(text) {
  const ziele = annahmenGruppen(hinweise(text)).alle.map(hinweis => hinweis.stelle);
  return bestaetigen(text, ziele);
}

/**
 * Was offen ist, in Zahlen: {annahmen, quellen, pruefen}. Annahmen, fehlende Quellen und, mit ``daten``, Hinweise zu Quelle und
 * Zahl (``pruefen``) machen ein Dokument vorläufig; es ist dieselbe Liste wie im Blatt (``hinweise``).
 */
export function offenes(text, daten = null) {
  const liste = hinweise(text, daten);
  const zaehle = art => liste.filter(hinweis => hinweis.art === art).length;
  return {
    annahmen: zaehle('annahme-offen'),
    quellen: zaehle('quelle-fehlt'),
    pruefen: liste.length - zaehle('annahme-offen') - zaehle('quelle-fehlt') - zaehle('grafik-ohne-aussage'),
  };
}

const mehrzahl = (anzahl, eins, viele) => `${anzahl} ${anzahl === 1 ? eins : viele}`;

/**
 * Die Kopfzeile von Word und PDF (``daten``: was die Seite zu Quelle und Zahl gelesen hat, sonst nur aus dem Text): {fassung: „Fassung 7 · 15.12.2026“, vorlaeufig: „Vorläufig: 2 Annahmen offen“
 * oder ''}; null für Dokumente ohne diesen Aufbau (die behalten ihre Ausgabe, wie sie ist).
 */
export function ausgabeKopf(text, {fassung = 0, datum = new Date(), daten = null} = {}) {
  if (!formArt(text)) return null;
  const {annahmen, quellen, pruefen} = offenes(text, daten);
  const teile = [];
  if (annahmen) teile.push(mehrzahl(annahmen, 'Annahme offen', 'Annahmen offen'));
  if (quellen) teile.push(mehrzahl(quellen, 'Quelle fehlt', 'Quellen fehlen'));
  if (pruefen) teile.push(mehrzahl(pruefen, 'Hinweis zu prüfen', 'Hinweise zu prüfen'));
  const nummer = Number(fassung) > 0 ? `Fassung ${Number(fassung)} · ` : '';
  return {fassung: `${nummer}${datumText(datum)}`, vorlaeufig: teile.length ? `Vorläufig: ${teile.join(', ')}` : ''};
}

const ALS_TITEL = new RegExp(`^(?:${ARTEN.join('|')})(?=\\s|:|$)\\s*:?\\s*`);

function felderBlock(zeilen, name) {
  const von = zeilen.findIndex(zeile => zeile.trim().startsWith(`${name}:`));
  if (von < 0) return `${name}:`;
  let bis = von + 1;
  while (bis < zeilen.length && zeilen[bis].trim() && !UEBERSCHRIFT.test(zeilen[bis]) && !/^(Frage|Empfehlung|Ziel|Art):/.test(zeilen[bis].trim())) bis += 1;
  return zeilen.slice(von, bis).join('\n').trimEnd();
}

/**
 * Das Dokument als nächste Art weiterführen, als Kopie: Frage und Ziel werden übernommen, das Datum ist heute, die
 * Empfehlung beginnt neu. Alles ab der ersten Überschrift „##“ (alle Stellen, Annahmen, Quellenzeilen) bleibt
 * Zeichen für Zeichen wie es war. Ergebnis: {title, text}; ohne den Aufbau wirft es.
 */
export function alsArt(text, art, {titel = '', datum = datumText()} = {}) {
  const form = parseForm(text);
  if (!form || !ARTEN.includes(art)) throw new TypeError('aufbau');
  const zeilen = zeilenVon(text);
  const ersteUeberschrift = zeilen.findIndex(zeile => /^##\s/.test(zeile));
  const kopf = ersteUeberschrift < 0 ? zeilen : zeilen.slice(0, ersteUeberschrift);
  const rumpf = ersteUeberschrift < 0 ? [] : zeilen.slice(ersteUeberschrift);
  const alt = String(titel).replace(/\s+/g, ' ').trim() || String(zeilen.find(zeile => /^#\s/.test(zeile))?.slice(2) ?? '').trim();
  const rest = alt.replace(ALS_TITEL, '').trim();
  const name = rest ? `${art} ${rest}` : art;
  const vorhanden = new Set(form.abschnitte.map(abschnitt => abschnitt.name));
  const fehlend = ABSCHNITTE.filter(abschnitt => !vorhanden.has(abschnitt)).flatMap(abschnitt => ['', `## ${abschnitt}`, '']);
  const neu = [`# ${name}`, '', kopfzeile(art, datum), '', felderBlock(kopf, 'Frage'), '', 'Empfehlung:', '', felderBlock(kopf, 'Ziel'), ''];
  const text2 = [...neu, ...rumpf, ...fehlend].join('\n').replace(/\s+$/, '') + '\n';
  return {title: name, text: text2};
}

/**
 * Name einer Kopie im selben Vorhaben: „Plan Plakate“ → „Plan Plakate (2)“; ist auch der nicht frei, die nächste Zahl.
 * `belegt` sind die Namen, die dort schon vergeben sind (das Original zählt dazu).
 */
export function kopieTitel(titel, belegt) {
  const basis = String(titel || '').replace(/\s+/g, ' ').trim() || 'Ohne Titel';
  const frei = new Set(belegt);
  if (!frei.has(basis)) return basis;
  const wurzel = basis.replace(/\s*\(\d+\)$/, '');
  let n = 2;
  while (frei.has(`${wurzel} (${n})`)) n++;
  return `${wurzel} (${n})`;
}
