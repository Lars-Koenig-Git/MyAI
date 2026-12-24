// Die Antwort über der Tabelle (14c): was MyAI ohne Einrichten aus der Datei liest („Umsatz nach Wochentag“) mit
// Marken zum Eingrenzen („vor 12 Uhr ✕“, „+ Eingrenzen“), Grafik, Zeile (Buchungen · Bons · Summe · Zeitraum ·
// Lücken) und „Wie gerechnet?“. Eine Säule antippen zeigt genau ihre Buchungen in der Tabelle darunter, mit
// „← Zurück zur Übersicht“. Alle Zahlen und Wörter kommen fertig von MyAI (Befehle vorschlag, auswerten, marke);
// die Seite rechnet nichts und liest keine Eingabe selbst. Was gilt, merkt sich die Ansicht der Tabelle
// (``ansicht.antwort``, ``ansicht.eng``), nur in dieser Seite.

import { herunterladen, laufendeZeile } from './myaiTablesDownload.js?v=20261219v4';
import { neuesteGewinnt } from './myaiTablesModel.js?v=20261219v4';

const MORE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg>';

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function knopf(label, className, onClick) {
  const node = el('button', className, label);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}

const wert = bruch => bruch[0] / bruch[1];  // nur zum Zeichnen; die Wörter kommen gerundet von MyAI

/** Die Grafikdaten (Form von host.chart) aus einem Ergebnis, oder null, wenn MyAI die Zahlen als Tabelle zeigt. */
export function grafikDaten(ergebnis) {
  if (!['saeule', 'linie'].includes(ergebnis.grafik) || !ergebnis.gruppen.length
    || ergebnis.achse.striche.length < 2) return null;
  const linien = [];
  if (ergebnis.ziel) linien.push({text: ergebnis.ziel.text, werte: wert(ergebnis.ziel.wert)});
  if (ergebnis.gruppen.some(gruppe => gruppe.vorjahr)) {
    linien.push({text: 'Vorjahr', werte: ergebnis.gruppen.map(gruppe => (gruppe.vorjahr ? wert(gruppe.vorjahr) : null))});
  }
  return {
    art: ergebnis.grafik,
    titel: `${ergebnis.titel}: ${ergebnis.gesamt.text}`,
    punkte: ergebnis.gruppen.map(gruppe => ({
      name: gruppe.name, kurz: gruppe.kurz, wert: gruppe.wert ? wert(gruppe.wert) : null, hell: gruppe.teil,
    })),
    achse: ergebnis.achse.striche.map(strich => ({wert: wert(strich.wert), text: strich.text})),
    linien,
  };
}

/** Die Auswahl ohne die Marke an ``index`` (leere Listen fallen weg, wie im Kern). */
export function ohneMarke(auswahl, index) {
  const filter = (auswahl.filter || []).filter((_, nummer) => nummer !== index);
  const {filter: _alt, ...rest} = auswahl;
  return filter.length ? {...rest, filter} : rest;
}

/** Die Auswahl mit einer Marke mehr; eine auf dieselbe Spalte und denselben Teil ersetzt sie. */
export function mitMarke(auswahl, filt) {
  const filter = (auswahl.filter || []).filter(item => item.col !== filt.col || item.teil !== filt.teil);
  return {...auswahl, filter: [...filter, filt]};
}

const gleich = (a, b) => JSON.stringify(a) === JSON.stringify(b);
// Gleich ohne Rücksicht auf die Reihenfolge der Schlüssel (MyAI gibt Auswahl und Rechnung geprüft zurück).
const geordnet = wert => (Array.isArray(wert) ? wert.map(geordnet) : wert && typeof wert === 'object'
  ? Object.fromEntries(Object.keys(wert).sort().map(key => [key, geordnet(wert[key])])) : wert);
const gleicheWahl = (a, b) => ['auswahl', 'rechnung', 'darstellung'].every(key =>
  JSON.stringify(geordnet(a[key])) === JSON.stringify(geordnet(b[key])));
const auftrag = () => (crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`).replace(/[^0-9a-z]/giu, '').slice(0, 32);

// ---------------------------------------------------------------- Teile der Antwort

export function wieGerechnet(saetze, offen, umschalten) {
  const box = el('div', 'myai-tbl-how');
  const schalter = knopf('Wie gerechnet?', 'myai-tbl-link', umschalten);
  schalter.dataset.tblHow = '';
  schalter.setAttribute('aria-expanded', String(offen));
  box.append(schalter);
  if (offen) {
    const liste = el('ul', 'myai-tbl-how-list');
    liste.dataset.tblHowList = '';
    for (const satz of saetze) liste.append(el('li', '', satz));
    box.append(liste);
  }
  return box;
}

function zahlenTabelle(ergebnis, antippen) {
  const tabelle = el('table', 'myai-tbl-result-table');
  tabelle.dataset.tblAnswerTable = '';
  const koerper = tabelle.createTBody();
  ergebnis.gruppen.forEach((gruppe, index) => {
    const zeile = koerper.insertRow();
    const name = zeile.insertCell();
    if (gruppe.wert) {
      const wahl = knopf(gruppe.name, 'myai-tbl-link', () => antippen(index));
      wahl.dataset.tblGroup = gruppe.name;
      name.append(wahl);
    } else {
      name.textContent = gruppe.name;
    }
    zeile.insertCell().textContent = gruppe.text;
    if (gruppe.vorjahr_text) {
      const frueher = zeile.insertCell();
      frueher.className = 'myai-tbl-result-before';
      frueher.dataset.tblBefore = '';
      frueher.textContent = `Vorjahr ${gruppe.vorjahr_text}`;
    }
  });
  return tabelle;
}

// Die Marken einer Antwort: antippen passt eine an (dasselbe Menü wie „+ Eingrenzen“), ✕ löst sie mit „Rückgängig“.
// ``jetzt()`` gibt die gerade geltende Auswahl, ``setzen(auswahl, meldung, vorher)`` fragt MyAI damit neu.
function markenLeiste(host, {run, zugriff, angebote, marken, jetzt, setzen}) {
  const eingrenzen = (anker, angebot) => {
    const andere = {label: angebot.andere, run: async () => {
      const text = await host.prompt(`${angebot.name}: ${angebot.andere.replace(/ …$/u, '')}`,
        {placeholder: `z. B. ${angebot.beispiel}`});
      if (!text) return;
      try {
        const gelesen = await run('marke', {tabelle: zugriff, col: angebot.col, teil: angebot.teil, eingabe: text});
        if (gelesen.satz) {
          host.notify(gelesen.satz);
          return;
        }
        await setzen(mitMarke(jetzt(), gelesen.filter));
      } catch (error) {
        host.notify(error.message);
      }
    }};
    host.menu(anker, [
      ...angebot.wahl.map(wahl => ({label: wahl.text, run: () => setzen(mitMarke(jetzt(), wahl.filter))})),
      ...(angebot.andere ? [andere] : []),
    ], {title: angebot.name, label: angebot.name, sheet: true});
  };
  const leiste = el('div', 'myai-tbl-marks');
  leiste.dataset.tblMarks = '';
  marken.forEach((marke, index) => {
    const chip = el('span', 'myai-tbl-mark');
    chip.dataset.tblMark = marke.text;
    const angebot = angebote.find(item => item.col === marke.col && item.teil === marke.teil);
    const name = knopf(marke.text, 'myai-tbl-mark-text', () => angebot && eingrenzen(name, angebot));
    name.setAttribute('aria-label', `„${marke.text}“ anpassen`);
    const weg = knopf('✕', 'myai-tbl-mark-off', () => {
      const vorher = jetzt();
      void setzen(ohneMarke(vorher, index), `„${marke.text}“ entfernt.`, vorher);
    });
    weg.setAttribute('aria-label', `„${marke.text}“ entfernen`);
    weg.dataset.tblMarkOff = marke.text;
    chip.append(name, weg);
    leiste.append(chip);
  });
  if (angebote.length) {
    const plus = knopf('+ Eingrenzen', 'myai-tbl-mark-add', () => host.menu(plus, angebote.map(angebot => ({
      label: angebot.name, run: () => eingrenzen(plus, angebot),
    })), {title: 'Eingrenzen nach …', label: 'Eingrenzen', sheet: true}));
    plus.dataset.tblMarkAdd = '';
    leiste.append(plus);
  }
  return leiste;
}

// Was die Säulen-Ansicht aus der Antwort zu einer angetippten Gruppe braucht.
const engAus = (antwort_, lesart, gruppe) => ({lesart, gruppe, auswahl: antwort_.zeilen_auswahl,
  titel: antwort_.ergebnis.titel, zeile: antwort_.ergebnis.zeile, rechenweg: antwort_.ergebnis.rechenweg,
  marken: antwort_.ergebnis.marken, nur: antwort_.nur, nurText: antwort_.nur_text, wie: false});

// Die Antwort als Text für ein Dokument (neue Seite oder Ende einer vorhandenen), das man weitergibt: Titel, Grafik
// als Bild, eine Zahlenzeile in Alltagssprache (``ergebnis.kurz``, von MyAI: Gesamtwert, Zeitraum, Eingrenzung, fehlende
// Tage) und zuletzt die Quellenzeile „Quelle: Umsatz vormittags · kasse.csv · Stand 8.1.2026“. Sie ist im Dokument ein
// Link auf den Reiter der Ansicht ``kachel`` (MyAI baut die Adresse, Paket 15 Weg C); dort steht auch der Rechenweg.
// Die Zahlen im Dokument ändern sich nie von selbst.
export function dokument(ergebnis, {titel = '', kachel = ''} = {}) {
  const wann = Number.isFinite(ergebnis.stand) ? new Date(ergebnis.stand / 1000) : new Date();
  const tag = wann.toLocaleDateString('de-DE', {day: 'numeric', month: 'numeric', year: 'numeric'});
  const quelle = `Quelle: ${[titel || ergebnis.titel, ergebnis.quelle.name].join(' · ')} · Stand ${tag}`.slice(0, 300);
  const daten = grafikDaten(ergebnis);
  return {title: ergebnis.titel.slice(0, 120), chart: daten && !daten.klein ? daten : null,
    lines: [String(ergebnis.kurz).slice(0, 400)], quelle: kachel ? {text: quelle, kachel} : null};
}

// ---------------------------------------------------------------- Die Antwort

/**
 * Baut die Antwort zu einer geöffneten Tabelle. ``ansicht`` gehört dem Reiter (überlebt das Neuzeichnen);
 * ``neuZeichnen`` zeichnet den Reiter neu (nach dem Antippen einer Säule, wenn die Tabelle andere Zeilen zeigt).
 * Ergebnis: der Knoten oder null, solange MyAI noch nicht rechnet (eine Frage zur Lesart ist offen).
 */
export async function antwort(host, {run, projekt = '', zugriff, deutung, ansicht, neuZeichnen}) {
  if (ansicht.eng && ansicht.eng.lesart !== deutung.lesart) ansicht.eng = null;
  if (ansicht.eng) return eng(host, {run, zugriff, ansicht, neuZeichnen});
  let stand = ansicht.antwort;
  if (!stand || stand.lesart !== deutung.lesart) {
    const vorschlag = await run('vorschlag', {tabelle: zugriff});
    if (vorschlag.hinweis || !vorschlag.vorschlaege.length) return null;
    const alt = stand?.wahl;
    const erst = vorschlag.vorschlaege.find(item => item.schluessel === alt?.schluessel) || vorschlag.vorschlaege[0];
    stand = {lesart: deutung.lesart, vorschlaege: vorschlag.vorschlaege, angebote: vorschlag.angebote,
      wahl: {...erst}, wie: false, alsTabelle: false};
    ansicht.antwort = stand;
  }
  // „In der Tabelle zeigen“ im Chat: genau diese Auswertung mit ihren Marken (passt sie nicht mehr, gilt der Vorschlag).
  if (ansicht.gewuenscht) {
    stand.wahl = {...ansicht.gewuenscht};
    ansicht.gewuenscht = null;
  }
  const box = el('section', 'myai-tbl-result');
  box.dataset.tblResult = '';
  box.setAttribute('aria-live', 'polite');
  const schlange = neuesteGewinnt(eingabe => run('auswerten', eingabe));

  // Jede Änderung (Marke, Darstellung, anderer Vorschlag) fragt neu; nur die neueste Antwort wird gezeigt (G5).
  const fragen = async (wahl, gruppe) => {
    const eingabe = {tabelle: zugriff, auswahl: wahl.auswahl, rechnung: wahl.rechnung, darstellung: wahl.darstellung};
    return schlange.stellen(gruppe ? {...eingabe, gruppe} : eingabe);
  };
  const aendern = async (neu, meldung = '', vorher = null) => {
    stand.wahl = {...stand.wahl, ...neu};
    box.dataset.loading = '';
    try {
      const antwort_ = await fragen(stand.wahl);
      if (!antwort_ || !box.isConnected) return;
      // MyAI gibt Auswahl, Rechnung und Darstellung so zurück, wie es sie liest (z. B. ein getipptes Ziel als Betrag).
      Object.assign(stand.wahl, {auswahl: antwort_.auswahl, rechnung: antwort_.rechnung,
        darstellung: antwort_.darstellung});
      malen(antwort_);
      if (meldung) host.notify(meldung, vorher ? {undo: () => aendern(vorher, 'Rückgängig gemacht.')} : {});
    } catch (error) {
      if (vorher) stand.wahl = {...stand.wahl, ...vorher};
      host.notify(error.message);
    } finally {
      delete box.dataset.loading;
    }
  };

  const antippen = async (ergebnis, index) => {
    try {
      const antwort_ = await run('auswerten', {tabelle: zugriff, auswahl: stand.wahl.auswahl,
        rechnung: stand.wahl.rechnung, darstellung: stand.wahl.darstellung,
        gruppe: ergebnis.gruppen[index].schluessel});
      ansicht.eng = engAus(antwort_, deutung.lesart, ergebnis.gruppen[index].schluessel);
      await neuZeichnen();
    } catch (error) {
      host.notify(error.message);
    }
  };

  // ---------------------------------------------------------- Behalten (14c, Schritt 3)
  // „Auf die Pinnwand“ legt die Antwort als Ansicht mit eigener Kachel ab; danach gehört dieser Reiter zu ihr (er
  // heißt wie sie). Ändert man danach etwas, heißt die Hauptaktion „Änderung behalten“: Ausprobieren ändert die
  // Kachel nicht still. ``ansicht.gemerkt``: {id, kachel, current, titel, wahl}.
  let letzte = null;
  const neuMalen = () => letzte && box.isConnected && malen(letzte);
  const teileJetzt = () => ({schluessel: stand.wahl.schluessel || '', auswahl: stand.wahl.auswahl,
    rechnung: stand.wahl.rechnung, darstellung: stand.wahl.darstellung});
  const merken = gemerkt => {
    ansicht.gemerkt = gemerkt;
    ansicht.benennen?.(gemerkt?.titel || '');
    neuMalen();
  };
  // Dieselbe Wahl behält immer dieselbe Ansicht (auch wenn sie zuerst nur in ein Dokument eingefügt wurde): die
  // Kennung des Klicks bleibt je Wahl im Reiter. „Als neue Kachel“ ist ein neuer Klick.
  const auftragFuer = teile => {
    const alle = ansicht.auftraege ||= new Map();
    const schluessel = JSON.stringify(teile);
    if (!alle.has(schluessel)) alle.set(schluessel, auftrag());
    return alle.get(schluessel);
  };
  const behalten = async (alsNeu = false) => {
    const teile = teileJetzt();
    try {
      const out = await run('ansicht-behalten', {tabelle: zugriff, ...teile, auftrag: alsNeu ? auftrag() : auftragFuer(teile)});
      const vorher = ansicht.gemerkt;
      if (!alsNeu) merken({id: out.view_id, kachel: out.kachel, current: out.revision, titel: out.titel, wahl: teile});
      host.notify(out.meldung, {undo: async () => {
        try {
          await run('ansicht-zurueck', {view_id: out.view_id, erwartet: out.revision, ziel: ''});
          if (!alsNeu && ansicht.gemerkt?.id === out.view_id) merken(vorher);
          host.notify('Rückgängig gemacht.');
        } catch (error) {
          host.notify(error.message);
        }
      }});
    } catch (error) {
      host.notify(error.message);
    }
  };
  // Eine neue Fassung der gemerkten Ansicht (neue Wahl oder neuer Titel), mit „Rückgängig“ auf die vorige.
  const fassung = async (eingabe, wahl) => {
    const gemerkt = ansicht.gemerkt;
    try {
      const out = await run('ansicht-aendern', {view_id: gemerkt.id, erwartet: gemerkt.current, ...eingabe});
      merken({...gemerkt, current: out.revision, titel: out.titel, wahl: wahl || gemerkt.wahl});
      host.notify(out.meldung, {undo: async () => {
        try {
          await run('ansicht-zurueck', {view_id: gemerkt.id, erwartet: out.revision, ziel: gemerkt.current});
          if (ansicht.gemerkt?.id === gemerkt.id) merken(gemerkt);
          host.notify('Rückgängig gemacht.');
        } catch (error) {
          host.notify(error.message);
        }
      }});
    } catch (error) {
      host.notify(error.message);
      if (error.status === 409) await neuZeichnen();
    }
  };
  const behaltenLeiste = () => {
    const leiste = el('div', 'myai-tbl-keep');
    const gemerkt = ansicht.gemerkt;
    if (!gemerkt) {
      const pin = knopf('Auf die Pinnwand', 'myai-project-btn is-primary', () => behalten());
      pin.dataset.tblKeep = '';
      leiste.append(pin);
    } else if (gleicheWahl(gemerkt.wahl, stand.wahl)) {
      const da = el('p', 'myai-tbl-kept', 'Auf der Pinnwand');
      da.dataset.tblKept = gemerkt.titel;
      leiste.append(da);
    } else {
      const teile = teileJetzt();
      const aenderung = knopf('Änderung behalten', 'myai-project-btn is-primary', () => fassung({tabelle: zugriff,
        ...teile}, teile));
      aenderung.dataset.tblKeepChange = '';
      const neu = knopf('Als neue Kachel', 'myai-tbl-link', () => behalten(true));
      neu.dataset.tblKeepNew = '';
      leiste.append(aenderung, neu);
    }
    return leiste;
  };

  // „In ein Dokument einfügen …“ (Paket 15 Weg C): die Ansicht, auf die die Quellenzeile zeigt, ist die gemerkte (gleiche
  // Wahl) oder eine ohne Kachel (sie steht unter „Alle Ansichten“); dieselbe Antwort zweimal ist eine Ansicht.
  const ansichtFuerDokument = async () => {
    const gemerkt = ansicht.gemerkt;
    if (gemerkt && gleicheWahl(gemerkt.wahl, stand.wahl)) return {kachel: gemerkt.kachel, titel: gemerkt.titel};
    const teile = teileJetzt();
    const out = await run('ansicht-behalten', {tabelle: zugriff, ...teile, auftrag: auftragFuer(teile), pin: false});
    return {kachel: out.kachel, titel: out.titel};
  };
  const dokumentWaehlen = async (anker, ergebnis) => {
    const einfuegen = async ziel => {
      try {
        await host.createDocument(projekt, {...dokument(ergebnis, await ansichtFuerDokument()), ziel});
      } catch (error) {
        host.notify(error.message);
      }
    };
    let vorhanden;
    try {
      vorhanden = await host.documents(projekt);
    } catch (error) {
      host.notify(error.message);
      return;
    }
    host.menu(anker, [{label: 'Neues Dokument', run: () => einfuegen('')},
      ...vorhanden.map(doc => ({label: doc.title, run: () => einfuegen(doc.id)}))],
    {title: 'In ein Dokument einfügen', label: 'In ein Dokument einfügen', sheet: true});
  };

  const mehrMenue = (anker, antwort_, grafik) => {
    const {ergebnis, moeglich} = antwort_;
    const wahl = stand.wahl;
    const eintraege = [];
    const gemerkt = ansicht.gemerkt;
    if (gemerkt) {
      eintraege.push({label: 'Umbenennen …', run: async () => {
        const text = await host.prompt('Wie soll die Kachel heißen?', {title: 'Umbenennen',
          defaultValue: gemerkt.titel, maxLength: 120});
        if (text && text.trim() && text.trim() !== gemerkt.titel) await fassung({titel: text.trim()});
      }});
      if (!gleicheWahl(gemerkt.wahl, wahl)) {
        eintraege.push({label: 'Zurücksetzen', run: () => aendern({...gemerkt.wahl}, 'Wieder wie auf der Pinnwand.',
          {...wahl})});
      }
    }
    if (ergebnis.grafik !== 'tabelle' || stand.alsTabelle) {
      eintraege.push({label: stand.alsTabelle ? 'Als Grafik zeigen' : 'Als Tabelle zeigen', run: () => {
        stand.alsTabelle = !stand.alsTabelle;
        malen(antwort_);
      }});
    }
    if (wahl.rechnung.art !== 'anzahl') {
      eintraege.push({label: 'Ziel setzen …', run: async () => {
        const text = await host.prompt('Ziel je Balken', {placeholder: 'z. B. 12,00'});
        if (text) await aendern({darstellung: {...wahl.darstellung, ziel_eingabe: text}});
      }});
      if (wahl.darstellung.ziel !== undefined) {
        const {ziel: _ziel, ...ohne} = wahl.darstellung;
        eintraege.push({label: 'Ziel entfernen', run: () => aendern({darstellung: ohne})});
      }
    }
    if (moeglich.vorjahr && wahl.darstellung.vergleich !== 'vorjahr') {
      eintraege.push({label: 'Vorjahr zeigen', run: () => aendern({darstellung: {...wahl.darstellung,
        vergleich: 'vorjahr'}})});
    }
    if (moeglich.je_tag && wahl.rechnung.je !== 'tag') {
      eintraege.push({label: 'Je Tag im Durchschnitt', run: () => aendern({rechnung: {...wahl.rechnung,
        art: 'mittel', je: 'tag'}})});
    }
    if (wahl.rechnung.art === 'mittel') {
      const vorschlag = stand.vorschlaege.find(item => item.schluessel === wahl.schluessel);
      eintraege.push({label: 'Wieder die Summe', run: () => aendern({rechnung: vorschlag.rechnung})});
    }
    const kachel = gemerkt && gleicheWahl(gemerkt.wahl, wahl) ? gemerkt : null;  // genau wie auf der Pinnwand
    eintraege.push({label: 'Herunterladen …', run: () => herunterladen(host, anker, {run, projekt, zugriff,
      wahl: stand.wahl, ergebnis, grafik, box, gemerkt: kachel})});
    if (projekt) eintraege.push({label: 'In ein Dokument einfügen …', run: () => dokumentWaehlen(anker, ergebnis)});
    host.menu(anker, eintraege, {label: 'Mehr zur Antwort', sheet: true});
  };

  // „Was hat sich geändert?“ (nach „Daten aktualisieren“): das Ganze und jede Gruppe vorher → jetzt.
  const wasGeaendert = (veraenderung, ergebnis) => {
    const box_ = el('div', 'myai-tbl-how');
    const schalter = knopf('Was hat sich geändert?', 'myai-tbl-link', () => {
      stand.geaendert = !stand.geaendert;
      neuMalen();
    });
    schalter.dataset.tblChanged = '';
    schalter.setAttribute('aria-expanded', String(Boolean(stand.geaendert)));
    box_.append(schalter);
    if (stand.geaendert) {
      const liste = el('ul', 'myai-tbl-how-list');
      liste.dataset.tblChangedList = '';
      liste.append(el('li', '', `Gesamt: ${veraenderung.vorher} → ${ergebnis.gesamt.text} (${veraenderung.text})`));
      for (const gruppe of veraenderung.gruppen) liste.append(el('li', '', `${gruppe.name}: ${gruppe.vorher} → ${gruppe.jetzt}`));
      box_.append(liste);
    }
    return box_;
  };

  function malen(antwort_) {
    letzte = antwort_;
    const {ergebnis} = antwort_;
    const daten = stand.alsTabelle ? null : grafikDaten(ergebnis);
    const kopf = el('div', 'myai-tbl-result-head');
    const titel = el('h2', 'myai-tbl-result-title', ergebnis.titel);
    titel.dataset.tblAnswerTitle = '';
    const mehr = el('button', 'myai-pv-more');
    mehr.type = 'button';
    mehr.innerHTML = MORE_ICON;
    mehr.dataset.tblAnswerMore = '';
    mehr.setAttribute('aria-label', 'Mehr zur Antwort');
    mehr.setAttribute('aria-haspopup', 'menu');
    mehr.addEventListener('click', event => {
      event.stopPropagation();
      mehrMenue(mehr, antwort_, daten);
    });
    kopf.append(titel, mehr);

    const marken = markenLeiste(host, {run, zugriff, angebote: stand.angebote, marken: ergebnis.marken,
      jetzt: () => stand.wahl.auswahl,
      setzen: (auswahl, meldung, vorher) => aendern({auswahl}, meldung, vorher && {auswahl: vorher})});

    const bild = el('div', 'myai-tbl-result-chart');
    bild.dataset.tblAnswerChart = '';
    const tippen = index => antippen(ergebnis, index);
    if (daten) {
      host.chart(bild, daten, {pick: tippen}).then(gezeichnet => {
        if (!gezeichnet && bild.isConnected) bild.replaceChildren(zahlenTabelle(ergebnis, tippen));
      }).catch(() => bild.replaceChildren(zahlenTabelle(ergebnis, tippen)));
    } else if (ergebnis.gruppen.length) {
      bild.append(zahlenTabelle(ergebnis, tippen));
    } else {
      bild.append(el('p', 'myai-tbl-result-total', ergebnis.gesamt.text));
    }

    const zeile = el('p', 'myai-tbl-result-line', ergebnis.zeile);
    zeile.dataset.tblAnswerLine = '';
    const saetze = [...ergebnis.rechenweg, ...(antwort_.moeglich.je_tag_grund ? [antwort_.moeglich.je_tag_grund] : [])];
    const teile = [kopf, marken, bild, zeile];
    if (ergebnis.hinweis) teile.push(el('p', 'myai-tbl-notice', ergebnis.hinweis));
    teile.push(wieGerechnet(saetze, stand.wie, () => {
      stand.wie = !stand.wie;
      malen(antwort_);
    }));
    const veraenderung = ansicht.gemerkt?.veraenderung;
    if (veraenderung && gleicheWahl(ansicht.gemerkt.wahl, stand.wahl)) teile.push(wasGeaendert(veraenderung, ergebnis));
    const andere = stand.vorschlaege.filter(item => item.schluessel !== stand.wahl.schluessel);
    if (andere.length) {
      const auch = el('p', 'myai-tbl-also');
      auch.append(el('span', '', 'Auch:'));
      for (const item of andere) {
        const wahl = knopf(item.titel, 'myai-tbl-link', () => aendern({...item, auswahl: {...item.auswahl,
          ...(stand.wahl.auswahl.filter ? {filter: stand.wahl.auswahl.filter} : {})}}));
        wahl.dataset.tblProposal = item.schluessel;
        auch.append(wahl);
      }
      teile.push(auch);
    }
    teile.push(behaltenLeiste());
    box.replaceChildren(...teile, ...laufendeZeile(box));
    box.dataset.tblResult = ergebnis.auswahl_id;
  }

  box.append(el('p', 'myai-tbl-result-wait', 'MyAI rechnet …'));
  const gefragt = stand.wahl;
  const erste = await fragen(gefragt).catch(error => error);
  // Wählte die Person inzwischen im alten Bild eine andere Auswertung, gilt ihre Wahl und nicht diese Antwort.
  if (stand.wahl !== gefragt) return antwort(host, {run, projekt, zugriff, deutung, ansicht, neuZeichnen});
  if (erste instanceof Error) {
    // Passt die gemerkte Wahl nicht mehr (z. B. eine Spalte ist inzwischen anders gelesen), gilt wieder der Vorschlag.
    if (gleich(stand.wahl, stand.vorschlaege[0])) throw erste;
    stand.wahl = {...stand.vorschlaege[0]};
    host.notify(erste.message);
    return antwort(host, {run, projekt, zugriff, deutung, ansicht, neuZeichnen});
  }
  if (erste) {
    Object.assign(stand.wahl, {auswahl: erste.auswahl, rechnung: erste.rechnung, darstellung: erste.darstellung});
    malen(erste);
  }
  return box;
}

// Nach dem Antippen einer Säule: worum es geht, „← Zurück zur Übersicht“, die Marken (bedienbar, sie wirken auf
// diese Gruppe), „Wie gerechnet?“ und „Nur Montag“; die Tabelle darunter zeigt genau diese Buchungen.
function eng(host, {run, zugriff, ansicht, neuZeichnen}) {
  const stand = ansicht.eng;
  const box = el('section', 'myai-tbl-result is-narrow');
  box.dataset.tblDrill = stand.titel;
  const zurueck = knopf('← Zurück zur Übersicht', 'myai-tbl-back', async () => {
    ansicht.eng = null;
    await neuZeichnen();
  });
  zurueck.dataset.tblBack = '';
  const titel = el('h2', 'myai-tbl-result-title', stand.titel);
  const zeile = el('p', 'myai-tbl-result-line', stand.zeile);
  zeile.dataset.tblAnswerLine = '';
  const teile = [zurueck, titel];
  const uebersicht = ansicht.antwort;
  if (uebersicht && stand.gruppe) {
    // Eine Marke ändern rechnet dieselbe Gruppe neu; die Übersicht behält die Marken für „Zurück“.
    const setzen = async (auswahl, meldung = '', vorher = null) => {
      const wahl = uebersicht.wahl;
      try {
        const antwort_ = await run('auswerten', {tabelle: zugriff, auswahl, rechnung: wahl.rechnung,
          darstellung: wahl.darstellung, gruppe: stand.gruppe});
        uebersicht.wahl = {...wahl, auswahl: antwort_.auswahl};
        // „Wie gerechnet?“ bleibt offen, wenn es offen war: man sieht, was die Marke ändert.
        ansicht.eng = {...engAus(antwort_, stand.lesart, stand.gruppe), wie: stand.wie};
        await neuZeichnen();
        if (meldung) host.notify(meldung, vorher ? {undo: () => setzen(vorher, 'Rückgängig gemacht.')} : {});
      } catch (error) {
        host.notify(error.message);
      }
    };
    teile.push(markenLeiste(host, {run, zugriff, angebote: uebersicht.angebote, marken: stand.marken || [],
      jetzt: () => uebersicht.wahl.auswahl, setzen}));
  }
  teile.push(zeile);
  let wieKnoten;
  const wie = () => wieGerechnet(stand.rechenweg, stand.wie, () => {
    stand.wie = !stand.wie;
    const neu = wie();
    wieKnoten.replaceWith(neu);
    wieKnoten = neu;
  });
  wieKnoten = wie();
  teile.push(wieKnoten);
  if (stand.nur && uebersicht) {
    const nur = knopf(stand.nurText, 'myai-project-btn', async () => {
      uebersicht.wahl = {...uebersicht.wahl, auswahl: stand.nur};
      ansicht.eng = null;
      await neuZeichnen();
    });
    nur.dataset.tblOnlyGroup = '';
    teile.push(nur);
  }
  box.append(...teile);
  return box;
}
