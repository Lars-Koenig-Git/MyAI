// Tabelle im Alltag (14b): was die Seite über Auswahl, Reihenfolge und geladene Zeilen weiß, ohne DOM.
// Die Auswahl (welche Zeilen) und die Ordnung (welche Reihenfolge) haben dieselbe Form wie im Kern
// (myai/tables/query.py); die Seite rechnet nichts nach und formatiert nichts, sie merkt sich nur, was MyAI zuletzt
// geliefert hat, und fragt das nächste Fenster ab einem Anker. Höchstens eine Anfrage läuft, höchstens eine wartet,
// immer die neueste (neuesteGewinnt).

export const MAX_GELADEN = 10_000;  // Zeilen, die die Seite höchstens hält; danach „Weiter ab Zeile …“
// Die Tabelle zeigt alle Zeilen außer der Kopfzeile: die steht als Überschrift über den Spalten.
export const ALLE_ZEILEN = ['above', 'check', 'data', 'note', 'open', 'skip'];

const TEIL = {text: 'text', number: 'wert', money: 'wert', duration: 'wert', date: 'tag', instant: 'tag',
  time: 'minute'};
const WORTE = {
  text: ['A bis Z', 'Z bis A'],
  wert: ['Kleinste zuerst', 'Größte zuerst'],
  tag: ['Älteste zuerst', 'Neueste zuerst'],
  minute: ['Früheste zuerst', 'Späteste zuerst'],
};
const RICHTUNG = {text: ['von A bis Z', 'von Z bis A'], wert: ['kleinste zuerst', 'größte zuerst'],
  tag: ['älteste zuerst', 'neueste zuerst'], minute: ['früheste zuerst', 'späteste zuerst']};

export const zahl = wert => Number(wert).toLocaleString('de-DE');

/** Wonach eine Spalte sortiert wird: Text, Wert (Zahl, Geld, Dauer), Tag (Datum, Zeitpunkt) oder Minute (Uhrzeit). */
export const sortierTeil = spalte => TEIL[spalte.art] || 'text';

/** Die beiden Einträge „Kleinste zuerst“/„Größte zuerst“ (je nach Art) mit ✓ an der geltenden Richtung. */
export function sortierWahl(spalte, ordnung) {
  const teil = sortierTeil(spalte);
  const erste = ordnung[0];
  return WORTE[teil].map((wort, index) => {
    const ab = index === 1;
    const aktiv = Boolean(erste && erste.col === spalte.nr && erste.ab === ab);
    return {label: aktiv ? `${wort} ✓` : wort, aktiv, ordnung: sortiert(ordnung, spalte.nr, teil, ab)};
  });
}

/** Neue Ordnung: die gewählte Spalte zuerst, die bisher erste danach (wie stabiles Sortieren), höchstens zwei. */
export function sortiert(ordnung, col, teil, ab) {
  return [{col, teil, ab}, ...ordnung.filter(item => item.col !== col)].slice(0, 2);
}

/** Der Sortierknopf im Kopf (wie MyDL): der erste Tipp sortiert aufsteigend, jeder weitere dreht die Richtung um. */
export function umschalten(ordnung, spalte) {
  const erste = ordnung[0];
  return sortiert(ordnung, spalte.nr, sortierTeil(spalte), Boolean(erste && erste.col === spalte.nr && !erste.ab));
}

/** ``aria-sort`` einer Spalte: nur die erste Sortierung zählt. */
export function sortierung(ordnung, col) {
  const erste = ordnung[0];
  if (!erste || erste.col !== col) return 'none';
  return erste.ab ? 'descending' : 'ascending';
}

/** Kurzer Satz nach dem Sortieren, für die Ansage: „Sortiert nach „Betrag“, größte zuerst.“ */
export function sortierSatz(spalte, ordnung) {
  const erste = ordnung[0];
  if (!erste) return 'Wieder in der Reihenfolge der Datei.';
  return `Sortiert nach „${spalte.name}“, ${RICHTUNG[erste.teil][erste.ab ? 1 : 0]}.`;
}

const kanonisch = ordnung => JSON.stringify((ordnung || []).map(({ab, col, teil}) => ({ab, col, teil})));
export const gleicheOrdnung = (a, b) => kanonisch(a) === kanonisch(b);

/** Die Auswahl für den Kern: welche Zeilenarten („Zeilen zeigen“ aus A2: nur diese). */
export const auswahl = nur => ({v: 1, zeilen: nur ? [...nur].sort() : ALLE_ZEILEN});

/** Die Auswahl einer Ansicht: nach dem Antippen einer Säule (14c, ``eng``) genau deren Buchungen, sonst ``nur``. */
export const auswahlVon = ansicht => ansicht.eng?.auswahl || auswahl(ansicht.nur);

// Gleiche Auswahl heißt gleicher Inhalt, egal in welcher Reihenfolge die Schlüssel stehen.
const geordnet = wert => (Array.isArray(wert) ? wert.map(geordnet) : wert && typeof wert === 'object'
  ? Object.fromEntries(Object.keys(wert).sort().map(key => [key, geordnet(wert[key])])) : wert);
export const gleicheAuswahl = (a, b) => JSON.stringify(geordnet(a)) === JSON.stringify(geordnet(b));

/** Ob eine Antwort zur jetzigen Ansicht gehört: dieselbe Lesart, dieselbe Auswahl, dieselbe Ordnung. */
export function passt(ansicht, antwort) {
  return antwort.lesart === ansicht.lesart && gleicheAuswahl(antwort.auswahl, auswahlVon(ansicht))
    && gleicheOrdnung(antwort.ordnung, ansicht.ordnung);
}

/** „Zeilen 1–131 von 200.000“; ohne Zeilen „Keine Zeilen“. */
export function fusszeile(von, bis, treffer) {
  if (!treffer || !von) return 'Keine Zeilen';
  return `Zeilen ${zahl(von)}–${zahl(bis)} von ${zahl(treffer)}`;
}

// ---------------------------------------------------------------- Neueste gewinnt

/**
 * Schickt Anfragen nacheinander über ``senden``: höchstens eine läuft, höchstens eine wartet (die neueste); eine
 * ältere, die noch wartet, wird nie gesendet. Jede Anfrage bekommt ihre Antwort nur, wenn sie noch die neueste ist,
 * sonst ``null`` (die Seite verwirft sie). Fehler einer überholten Anfrage gehen ebenso still unter.
 */
export function neuesteGewinnt(senden) {
  let folge = 0;
  let laeuft = null;
  let wartet = null;
  const pumpen = async () => {
    if (laeuft || !wartet) return;
    laeuft = wartet;
    wartet = null;
    const auftrag = laeuft;
    try {
      const antwort = await senden(auftrag.anfrage);
      auftrag.fertig(auftrag.nummer === folge ? antwort : null);
    } catch (error) {
      if (auftrag.nummer === folge) auftrag.fehler(error);
      else auftrag.fertig(null);
    } finally {
      laeuft = null;
      void pumpen();
    }
  };
  return {
    stellen(anfrage) {
      folge += 1;
      const nummer = folge;
      return new Promise((fertig, fehler) => {
        wartet?.fertig(null);
        wartet = {anfrage, nummer, fertig, fehler};
        void pumpen();
      });
    },
    get unterwegs() { return (laeuft ? 1 : 0) + (wartet ? 1 : 0); },
  };
}

// ---------------------------------------------------------------- Der Vorrat geladener Zeilen

/** Der Vorrat aus einer Antwort von ``zeilen``: Zeilen mit ihrem Platz, Anker davor und danach. */
export function vorrat(antwort) {
  return {
    zeilen: antwort.zeilen.map((zeile, index) => ({...zeile, platz: antwort.platz + index})),
    platz: antwort.platz,
    treffer: antwort.treffer,
    weiter: antwort.weiter,
    zurueck: antwort.zurueck,
  };
}

/**
 * Fügt ein weiteres Fenster an: hinten, wenn es dort anschließt, vorn, wenn es davor endet, sonst ersetzt es den
 * Vorrat. Ergebnis ``{vorrat, neu, wo}`` mit ``wo`` 'hinten', 'vorn' oder 'ersetzt' und den neuen Zeilen.
 */
export function anfuegen(alt, antwort) {
  const neu = vorrat(antwort);
  const ende = alt.platz + alt.zeilen.length;
  if (alt.zeilen.length && neu.zeilen.length && neu.platz === ende) {
    return {wo: 'hinten', neu: neu.zeilen,
      vorrat: {...alt, zeilen: [...alt.zeilen, ...neu.zeilen], treffer: neu.treffer, weiter: neu.weiter}};
  }
  if (alt.zeilen.length && neu.zeilen.length && neu.platz + neu.zeilen.length === alt.platz) {
    return {wo: 'vorn', neu: neu.zeilen,
      vorrat: {...alt, zeilen: [...neu.zeilen, ...alt.zeilen], platz: neu.platz, treffer: neu.treffer,
        zurueck: neu.zurueck}};
  }
  return {wo: 'ersetzt', neu: neu.zeilen, vorrat: neu};
}

/** Was als Nächstes geladen werden darf: 'vor', 'zurueck', oder 'voll' (dann „Weiter ab Zeile …“). */
export function nachladen(stand, richtung) {
  const anker = richtung === 'vor' ? stand.weiter : stand.zurueck;
  if (!anker) return null;
  if (stand.zeilen.length >= MAX_GELADEN) return richtung === 'vor' ? 'voll' : null;
  return richtung;
}

/** Der Knopf, wenn der Vorrat voll ist: „Weiter ab Zeile 10.001“. */
export const weiterAb = stand => `Weiter ab Zeile ${zahl(stand.platz + stand.zeilen.length)}`;

/**
 * Was ein Fehler beim Laden heißt: 'aufbau' (die Tabelle wird neu aufbereitet, 409 mit Vorgang), 'weg' (die Datei
 * liegt nicht mehr im Vorhaben, 404), 'neu' (inzwischen anders gelesen oder die Spalte erst klären, 409) oder
 * 'fehler' (Nachladen hat nicht geklappt).
 */
export function fehlerArt(error) {
  if (error?.status === 409 && error.preparing !== undefined) return 'aufbau';
  if (error?.status === 404) return 'weg';
  if (error?.status === 409) return 'neu';
  return 'fehler';
}
