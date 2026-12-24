// Paket 18 · Belegtes Dokument, Bauteil B: die Regeln für die Hinweise, die Daten brauchen (reine Funktionen, keine
// Oberfläche, kein Netz). documentForm.js gibt die Einheiten aus dem Text („Zahlenzeile mit Quellenlinks“), die Seite
// des Dokuments liest die Daten aus dem vorhandenen Befehl ``ansicht`` (Vergleich und gemerkte Ansichten), und hier
// steht nur, was daraus ein Hinweis wird:
//
//   quellen-widersprechen  das zitierte Feld hat zwei Angaben (``g: widerspruch`` oder ``alt``)
//   quelle-alt             ``q.abruf`` oder der ``q.stand`` der Seite ist über ein Jahr alt
//   quelle-fehlt           das zitierte Feld hat einen Wert ohne Quelle (``k: ohne``)
//   zahl-passt-nicht       eine Zahl mit €, % oder Dezimalkomma steht nicht so in der Quelle
//   zahl-geaendert         dieselbe Zahl hat sich seit dem Datum der Quellenzeile geändert; ist die Zeile noch die unveränderte
//                          eingefügte Zeile der gemerkten Ansicht (mit der früheren Gesamtzahl) und nennt die Ansicht genau
//                          eine Zahl, auch ``vorher``, ``jetzt`` und ``aktualisieren``; sonst nur der Hinweis
//
// Die Anschrift eines Dokuments in die Ansichten („Anker“) hat nur die feste Form unten; alles andere öffnet nichts.

/** ``#ansicht-<Vorhaben>-<acht Ziffern>`` (gemerkte Ansicht), ``#ansicht-<Vorhaben>-aktion`` (die Aktion) oder
 * ``#ansicht-<Vorhaben>-vergleich`` mit optional ``.z-xxxxx-yyyyy`` (ein Feld des Vergleichs). Jede andere Schreibweise ist
 * keine Anschrift in eine Ansicht. */
const ANKER = /^#ansicht-([A-Za-z0-9_-]{1,64})-(?:([0-9a-f]{8}|aktion)|(vergleich)(?:\.(z-[a-z0-9]{5}-[a-z0-9]{5}))?)$/;

/** {projectId, kachel, feld} oder null; ``kachel`` ist die Kachel (acht Ziffern), „aktion“ oder „vergleich“, ``feld`` nur beim Vergleich. */
export function parseAnker(href) {
  const gefunden = ANKER.exec(typeof href === 'string' ? href : '');
  return gefunden ? {projectId: gefunden[1], kachel: gefunden[2] || gefunden[3], feld: gefunden[4] || ''} : null;
}

const TAG = 24 * 60 * 60 * 1000;
const JAHR = 365 * TAG;

// ---------------------------------------------------------------- Zahlen

// Eine Zahl: Tausenderpunkte, optional Dezimalkomma, optional Einheit dahinter. Nicht aus Daten wie 12.12.2026 herausschneiden.
const ZAHL = /(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d+))?(?:\s?(€|EUR|%))?/giu;

/** Die Zahlen eines Textes: [{text, wert, einheit, prueft}]. ``wert`` ist die Zahl ohne Schreibweise („9,50“ und „9,5“ sind
 * „9.5“), ``prueft`` gilt nur für Zahlen mit €, % oder Dezimalkomma (nur diese prüft MyAI). */
export function zahlen(text) {
  const aus = [];
  for (const treffer of String(text ?? '').matchAll(ZAHL)) {
    const ganz = treffer[1].replace(/\./g, '').replace(/^0+(?=\d)/, '');
    const bruch = (treffer[2] || '').replace(/0+$/, '');
    const einheit = treffer[3] ? (treffer[3] === '%' ? '%' : '€') : '';
    aus.push({text: treffer[0].trim(), wert: bruch ? `${ganz}.${bruch}` : ganz, einheit, prueft: Boolean(einheit) || treffer[2] !== undefined});
  }
  return aus;
}

const einheitPasst = (links, rechts) => !links || !rechts || links === rechts;
const enthaelt = (liste, zahl) => liste.some(eine => eine.wert === zahl.wert && einheitPasst(eine.einheit, zahl.einheit));

// ---------------------------------------------------------------- Daten

const tagVon = wert => {
  const tag = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(wert ?? ''));
  return tag ? Date.UTC(Number(tag[1]), Number(tag[2]) - 1, Number(tag[3])) : null;
};
const ende = (jahr, monat) => Date.UTC(jahr, monat, 0);  // der letzte Tag des Monats (monat 1–12)

/** Der späteste Tag, den ein Stand nennt („gültig bis 3/2025“, „Stand 12.3.2026“, „2025“): ms oder null. */
export function standTag(text) {
  const tage = [];
  const wort = String(text ?? '');
  for (const eins of wort.matchAll(/(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)/g)) tage.push(Date.UTC(Number(eins[3]), Number(eins[2]) - 1, Number(eins[1])));
  for (const eins of wort.matchAll(/(?<![\d.])(\d{1,2})[/.](\d{4})(?!\d)/g)) {
    if (Number(eins[1]) >= 1 && Number(eins[1]) <= 12) tage.push(ende(Number(eins[2]), Number(eins[1])));
  }
  for (const eins of wort.matchAll(/(?<![\d.,/])((?:19|20)\d{2})(?![\d,]|\.\d)/g)) tage.push(ende(Number(eins[1]), 12));
  return tage.length ? Math.max(...tage) : null;
}

const heuteTag = daten => {
  const jetzt = daten?.heute instanceof Date ? daten.heute : new Date();
  return Date.UTC(jetzt.getFullYear(), jetzt.getMonth(), jetzt.getDate());
};

/** Das Datum aus der Quellenzeile einer Stelle („… abgerufen 12.12.2026“, „… Stand 8.1.2026“): ms oder null. */
export function zeilenTag(links) {
  for (const link of links) {
    const gefunden = /(?:abgerufen|Stand)\s+(\d{1,2})\.(\d{1,2})\.(\d{4})/.exec(link.text);
    if (gefunden) return Date.UTC(Number(gefunden[3]), Number(gefunden[2]) - 1, Number(gefunden[1]));
  }
  return null;
}

const schluessel = feld => `z-${String(feld.a).slice(2)}-${String(feld.s).slice(2)}`;
const nennt = (text, name) => String(name ?? '').trim().length > 1 && text.includes(String(name).trim().toLocaleLowerCase('de'));

function feldTexte(feld) {
  return [feld.w, ...(feld.alt || []).map(eine => eine.w)].filter(Boolean).join(' ');
}

/** Die Felder, auf die ein Link zeigt: ``{felder, breit}``; ``breit``, wenn der Link den ganzen Vergleich meint. Nennt der Text
 * einen Anbieter oder ein Kriterium, bleiben nur diese Felder (so zählt „Kleines Frühstück“ nicht für den Wert des Wochenendes). */
function felderZu(link, daten, text) {
  const vergleich = daten?.vergleich;
  if (!vergleich) return null;
  const alle = vergleich.felder || [];
  const anker = parseAnker(link.href);
  let felder;
  let breit = false;
  if (anker) {
    if (anker.projectId !== daten.projekt || anker.kachel !== 'vergleich') return null;
    felder = anker.feld ? alle.filter(feld => schluessel(feld) === anker.feld) : alle;
    breit = !anker.feld;
  } else if (/^https:\/\//.test(link.href)) {
    felder = alle.filter(feld => feld.url === link.href || (feld.alt || []).some(eine => eine.url === link.href));
  } else return null;
  if (!felder.length) return null;
  if (felder.length > 1) {
    const klein = text.toLocaleLowerCase('de');
    const anbieter = new Map((vergleich.anbieter || []).map(eins => [eins.key, eins.name]));
    const spalten = new Map((vergleich.spalten || []).map(eins => [eins.key, eins]));
    const nachAnbieter = felder.filter(feld => nennt(klein, anbieter.get(feld.a)));
    if (nachAnbieter.length) felder = nachAnbieter;
    const nachSpalte = felder.filter(feld => nennt(klein, spalten.get(feld.s)?.name) || nennt(klein, spalten.get(feld.s)?.bezug));
    if (nachSpalte.length) felder = nachSpalte;
    breit = breit && felder.length === alle.length;
  } else breit = false;
  return {felder, breit, alle};
}

/** Die Felder, die ihren Wert rechnen: Ableitungen derselben Anbieter, die auf eines der Felder zurückgehen (nicht veraltet). */
const ableitungen = (felder, alle) => alle.filter(feld => feld.k === 'ableitung' && !feld.veraltet
  && felder.some(eins => eins.a === feld.a && (feld.rechnung?.aus || []).includes(schluessel(eins))));

/** Wovon die Zahl in einer Stelle spricht, nur aus dem, was dasteht: der Text vor der Zahl („Umsatz Montag“), sonst der Titel der
 * Ansicht aus ihrer Quellenzeile („Quelle: Umsatz Montag · kasse.csv · Stand 8.1.2026“); sonst leer. Nichts wird ergänzt. */
function bezeichnung(text, zahl, quelle) {
  const rein = wort => wort.replace(/^[\s:–—,.;-]+|[\s:–—,.;-]+$/g, '');
  const platz = text.indexOf(zahl);
  const name = (platz > 0 ? rein(text.slice(0, platz)) : '') || /^Quelle:\s*(.+?)\s·\s/.exec(quelle)?.[1] || '';
  return name.length > 40 ? `…${name.slice(-40).replace(/^\S*\s/, '')}` : name;
}

/** Ob zwei Zeilen derselbe Text sind (Leerraum zählt einfach); ohne die frühere Zeile nie. */
const gleicherText = (zeile, frueher) => {
  const glatt = text => String(text ?? '').replace(/\s+/g, ' ').trim();
  return Boolean(frueher) && glatt(zeile) === glatt(String(frueher).slice(0, 400));
};

const alt = (feld, heute) => {
  const abruf = tagVon(feld.abruf);
  const stand = standTag(feld.stand);
  return (abruf !== null && heute - abruf > JAHR) || (stand !== null && heute - stand > JAHR);
};

/**
 * Die Hinweise aus Daten. ``einheiten``: [{zeile, text (die Zahlenzeile ohne Links), stelle (Text für „Zur Stelle“), links:
 * [{text, href}], bis?}], ``daten``: {projekt, heute?, vergleich: die Antwort von ``ansicht`` mit ``art: vergleich`` (kurz),
 * ansichten: {kachel: {kurz, stand}}}. Ergebnis: [{art, stelle: {zeile, text}, satz, …}].
 */
export function belegHinweise(einheiten, daten, kurz = text => text) {
  if (!daten) return [];
  const aus = [];
  const heute = heuteTag(daten);
  for (const einheit of einheiten) {
    const stelle = {zeile: einheit.zeile, text: einheit.stelle};
    const gesagt = (art, satz, mehr = {}) => aus.push({art, stelle, satz, ...mehr});
    const geprueft = zahlen(einheit.text).filter(zahl => zahl.prueft);
    const wo = `„${kurz(einheit.stelle)}“`;
    const tagZeile = zeilenTag(einheit.links);
    const ziele = einheit.links.map(link => ({link, ...(felderZu(link, daten, einheit.text) || {})})).filter(ziel => ziel.felder);
    const ansichtLinks = einheit.links.map(link => ({link, anker: parseAnker(link.href)}))
      .filter(eins => eins.anker && eins.anker.projectId === daten.projekt && eins.anker.kachel !== 'vergleich' && daten.ansichten?.[eins.anker.kachel]);

    // Felder des Vergleichs
    const kandidaten = ziele.flatMap(ziel => [...ziel.felder, ...ableitungen(ziel.felder, ziel.alle)]);
    if (ziele.length) {
      const passend = ziele.flatMap(ziel => ziel.felder).filter(feld => geprueft.some(zahl => enthaelt(zahlen(feldTexte(feld)), zahl)));
      const fehlend = geprueft.find(zahl => !enthaelt(kandidaten.flatMap(feld => zahlen(feldTexte(feld))), zahl));
      if (fehlend) {
        const quelleTag = Math.max(...ziele.flatMap(ziel => ziel.felder).map(feld => tagVon(feld.abruf) ?? 0));
        const dort = ziele.length === 1 && ziele[0].felder.length === 1 ? ziele[0].felder[0].w : '';
        const geaendert = tagZeile !== null && quelleTag > tagZeile;
        gesagt(geaendert ? 'zahl-geaendert' : 'zahl-passt-nicht',
          geaendert ? `Bei ${wo} hat sich die Zahl geändert: ${fehlend.text} stand in der Quelle, jetzt ${dort || 'etwas anderes'}.`
            : `Bei ${wo} passt ${fehlend.text} nicht zur Quelle${dort ? ` (dort: ${dort})` : ''}.`);
      }
      // Wovon die Quelle spricht: die Felder mit der Zahl, sonst (ohne Zahl) nur ein einzelnes oder genanntes Feld.
      const befund = passend.length ? passend
        : ziele.filter(ziel => !ziel.breit).flatMap(ziel => ziel.felder);
      if (befund.some(feld => feld.g === 'widerspruch' || (feld.alt || []).length)) {
        gesagt('quellen-widersprechen', `Bei ${wo} widersprechen sich die Quellen.`);
      }
      if (befund.some(feld => feld.k === 'ohne')) gesagt('quelle-fehlt', `Bei ${wo} fehlt die Quelle: der Wert ist ohne Quelle eingetragen.`);
      if (befund.some(feld => alt(feld, heute))) gesagt('quelle-alt', `Die Quelle bei ${wo} ist über ein Jahr alt.`);
    }

    // Gemerkte Ansichten
    for (const {link, anker} of ansichtLinks) {
      const ansicht = daten.ansichten[anker.kachel];
      const stand = tagVon(ansicht.stand);
      const fehlend = geprueft.find(zahl => !enthaelt(zahlen(ansicht.kurz), zahl));
      if (fehlend) {
        const tag = zeilenTag([link]) ?? tagZeile;
        const geaendert = tag !== null && stand !== null && stand > tag;
        // Ersetzt wird nur die Zeile, die MyAI selbst eingefügt und die Person nicht angefasst hat (genau die frühere Zeile der
        // Ansicht), mit genau einer Zahl, die die frühere Gesamtzahl der Ansicht ist; und die Ansicht nennt genau eine neue Zahl.
        // Alles andere (eigene Sätze, Teilwerte, Ziele) bleibt unberührt: nur der Hinweis mit „Zur Stelle“.
        const jetzt = zahlen(ansicht.kurz).filter(zahl => zahl.prueft);
        const unveraendert = einheit.einfach && geprueft.length === 1 && gleicherText(einheit.text, ansicht.vorherKurz)
          && enthaelt(zahlen(ansicht.vorher).filter(zahl => zahl.prueft), fehlend);
        // Die unveränderte frühere Zeile mit der früheren Gesamtzahl: eine Änderung, auch am selben Tag (Bericht und neue Datei);
        // der Vergleich der Tage entscheidet nur, wenn die frühere Zeile nicht stimmt.
        if (unveraendert && jetzt.length === 1) {
          const name = bezeichnung(einheit.stelle, fehlend.text, link.text);
          gesagt('zahl-geaendert', `${name ? `${name}: war` : 'War'} ${fehlend.text}, jetzt ${jetzt[0].text}`,
            {vorher: fehlend.text, jetzt: jetzt[0].text, aktualisieren: {kachel: anker.kachel}});
        } else {
          gesagt(geaendert ? 'zahl-geaendert' : 'zahl-passt-nicht',
            geaendert ? `Die Ansicht bei ${wo} hat sich geändert, ${fehlend.text} steht dort nicht mehr. Bitte die Stelle prüfen.`
              : `Bei ${wo} passt ${fehlend.text} nicht zur Quelle.`);
        }
      }
      if (stand !== null && heute - stand > JAHR) gesagt('quelle-alt', `Die Quelle bei ${wo} ist über ein Jahr alt.`);
    }
  }
  return aus;
}
