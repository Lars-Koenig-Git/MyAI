// Die Tabelle im Reiter (14b), übernommen aus der Datenansicht von MyDL Studio („Daten & Ergebnisse“,
// products/studio/ui/src/product/data.js): eine echte <table> mit festem Kopf und fester Spalte „Zeile“, gezeichnet
// in Fenstern (nur die Zeilen im Bild und ein Polster darum, Platzhalter darüber und darunter). Jeder Spaltenkopf ist
// ein Knopf, der „alles zur Spalte“ öffnet (Zusammenfassung über alle Buchungen, „Diese Spalte ist …“, Sortieren);
// daneben der Sortierknopf ↕ ▲ ▼.
//
// Anders als in MyDL liegt die Datei nicht in der Seite: MyAI liefert Fenster ab einem Anker (Befehl zeilen), die
// Seite lädt beim Scrollen in beide Richtungen nach und hält höchstens MAX_GELADEN Zeilen. Darunter die Fußzeile
// „Zeilen 1–15 von 200.000“ mit „Anfang“ und „Ende“. Was die Ansicht sich merkt (Ordnung, „Zeilen zeigen“), liegt nur
// im offenen Reiter (``ansicht``), nie im Browserspeicher.

import {
  anfuegen, auswahlVon, fehlerArt, fusszeile, nachladen, neuesteGewinnt, passt, sortierSatz, sortierWahl, sortierung,
  umschalten, vorrat, weiterAb, zahl,
} from './myaiTablesModel.js?v=20261219v4';

const ZEICHEN = {check: 'Σ', open: '?', skip: '–'};  // in der Spalte „Zeile“: nicht verwendete Zeilen
const GEDAEMPFT = new Set(['above', 'header', 'note', 'skip', 'check', 'open']);
const ZEILE_HOCH = 34;  // jede Zeile mindestens so hoch (tables.css); höhere (ganze Spalten) misst die Seite
const GANZ_BREIT = 480;  // eine ganze Spalte höchstens so breit, etwa 60 Zeichen je Zeile; der Rest bricht um
const POLSTER = 12;  // so viele Zeilen über und unter dem Bild stehen schon bereit
const NAH = 600;  // so viele Pixel vor dem Rand des Geladenen lädt die Seite das nächste Fenster
const PFEIL = {ascending: '▲', descending: '▼', none: '↕'};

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

/** Was ``zeilen`` über ganz gezeigte Spalten wissen muss: ``{ganz: [nr, …]}`` oder nichts. */
export function ganzeSpalten(ansicht) {
  const ganz = Object.keys(ansicht.ganz || {}).map(Number);
  return ganz.length ? {ganz} : {};
}

const zahlenSpalte = spalte => ['money', 'number', 'duration'].includes(spalte.art)
  && spalte.unter !== 'noch nicht eindeutig';

/**
 * Baut die Tabelle mit ihrer Fußzeile. ``erste`` ist die erste Antwort von ``zeilen``; ``ansicht`` ({ordnung, nur})
 * gehört dem Reiter und überlebt das Neuzeichnen. ``spalteIst(spalte)`` gibt die Wahl aus A2 („Diese Spalte ist …“,
 * „Zahlen lesen als …“) als ``{rollen, zahlen}`` mit Einträgen ``{label, aktiv, run}``; ``zeileIst`` und
 * ``kopfzeileIst`` öffnen die Menüs „Zeile 6 ist …“ und „Überschriften stehen in …“.
 * Ergebnis: ``{wirt, fuss, zuruecksetzen}``.
 */
export function tabelle(host, o) {
  const {run, zugriff, deutung, sichtbar, ansicht, erste, neuZeichnen, spalteIst, zeileIst, kopfzeileIst} = o;
  const lesart = erste.lesart;
  const spalten = erste.spalten;
  let stand = vorrat(erste);
  let laedt = '';
  let fassung = 0;  // zählt jede Änderung des Vorrats; das Fenster wird dann neu gezeichnet
  const schlange = neuesteGewinnt(eingabe => run('zeilen', eingabe));

  const wirt = el('div', 'myai-tbl-table');
  wirt.dataset.tblTable = zugriff;
  wirt.dataset.rows = String(stand.treffer);
  const box = el('div', 'myai-tbl-scroll');
  box.tabIndex = 0;
  box.setAttribute('role', 'region');
  box.setAttribute('aria-label', 'Zeilen der Tabelle. Pfeiltasten und Bild auf/ab blättern, Strg+Ende springt ans Ende, '
    + 'Eingabe wählt eine Zelle.');
  const raster = el('table', 'myai-tbl-grid');
  const kopf = el('thead');
  const koerper = el('tbody');
  raster.append(kopf, koerper);
  box.append(raster);
  wirt.append(box);

  // Fußzeile unter der Tabelle, außerhalb des seitlich scrollenden Bereichs.
  const fuss = el('div', 'myai-tbl-foot');
  fuss.dataset.tblTableFoot = '';
  fuss.hidden = true;
  const bereich = el('span', 'myai-tbl-foot-rows');
  bereich.dataset.tblTableRange = '';
  const meldung = el('span', 'myai-tbl-foot-status');
  meldung.setAttribute('role', 'status');
  meldung.dataset.tblTableStatus = '';
  const ansage = el('span', 'a11y-visually-hidden');
  ansage.setAttribute('aria-live', 'polite');
  const anfangKnopf = knopf('Anfang', 'myai-tbl-link myai-tbl-foot-btn', () => anfang());
  anfangKnopf.dataset.tblTableFirst = '';
  const endeKnopf = knopf('Ende', 'myai-tbl-link myai-tbl-foot-btn', () => ende());
  endeKnopf.dataset.tblTableLast = '';
  fuss.append(bereich, meldung, anfangKnopf, endeKnopf, ansage);

  // ------------------------------------------------------------ Kopf: Name öffnet alles zur Spalte, daneben ↕ ▲ ▼

  const koepfe = new Map();  // nr → {th, sort}
  const kopfZeile = el('tr');
  kopfZeile.setAttribute('aria-rowindex', '1');
  const zeilenKopf = el('th', 'myai-tbl-c0', 'Zeile');
  zeilenKopf.scope = 'col';
  kopfZeile.append(zeilenKopf);
  for (const spalte of sichtbar) {
    const th = el('th', zahlenSpalte(spalte) ? 'is-num' : '');
    th.scope = 'col';
    const reihe = el('div', 'myai-tbl-th');
    const name = knopf('', 'myai-tbl-col', () => spaltenDialog(spalte, name));
    name.dataset.spalte = String(spalte.nr);
    name.setAttribute('aria-haspopup', 'dialog');
    name.append(el('span', 'myai-tbl-col-name', spalte.name));
    if (spalte.unter) {
      name.append(el('span', `myai-tbl-col-kind${spalte.unter === 'noch nicht eindeutig' ? ' is-open' : ''}`,
        spalte.unter));
    }
    // MyDL: der erste Tipp sortiert aufsteigend, jeder weitere dreht um.
    const sort = knopf('', 'myai-tbl-sort', () => sortieren(spalte, umschalten(ansicht.ordnung, spalte)));
    sort.dataset.tblSort = String(spalte.nr);
    sort.setAttribute('aria-label', `Nach „${spalte.name}“ sortieren`);
    reihe.append(name, sort);
    th.append(reihe);
    kopfZeile.append(th);
    koepfe.set(spalte.nr, {th, sort});
  }
  kopf.append(kopfZeile);

  const koepfeZeigen = () => {
    for (const spalte of sichtbar) {
      const {th, sort} = koepfe.get(spalte.nr);
      const wert = sortierung(ansicht.ordnung, spalte.nr);
      th.setAttribute('aria-sort', wert);
      sort.textContent = PFEIL[wert];
    }
  };
  koepfeZeigen();

  // Spaltenköpfe: nur ein Knopf in der Tab-Folge; Pfeil links/rechts wechselt, Pos1/Ende springen.
  const kopfKnoepfe = [...kopf.querySelectorAll('button')];
  kopfKnoepfe.forEach((node, index) => {
    node.tabIndex = index === 0 ? 0 : -1;
    node.addEventListener('keydown', event => {
      const ziel = {ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: kopfKnoepfe.length - 1}[event.key];
      if (ziel === undefined) return;
      event.preventDefault();
      const neu = kopfKnoepfe[Math.max(0, Math.min(kopfKnoepfe.length - 1, ziel))];
      kopfKnoepfe.forEach(item => { item.tabIndex = item === neu ? 0 : -1; });
      neu.focus();
    });
  });

  // Die Spalte „Zeile“ ist so breit wie die größte Zeilennummer mit Zeichen davor („Σ 200.001“).
  const zeilenBreite = Math.max(56, Math.ceil(20 + 9 * (zahl(deutung.zeilen || 0).length + 2)));
  box.style.setProperty('--mkt-c0', `${zeilenBreite}px`);

  // ------------------------------------------------------------ Zeilen in Fenstern (wie MyDL productDataPaint)

  const zelle = (tag, className, text) => {
    const node = el(tag, className);
    node.textContent = text;
    return node;
  };
  const platzhalter = hoehe => {
    const tr = el('tr', 'myai-tbl-spacer');
    tr.setAttribute('aria-hidden', 'true');
    const td = el('td');
    td.colSpan = sichtbar.length + 1;
    td.style.height = `${hoehe}px`;
    tr.append(td);
    return tr;
  };
  // „Spalte ganz zeigen“: so breit, dass die Texte lesbar sind, höchstens GANZ_BREIT und nie breiter als das Bild;
  // lange Texte brechen um. Gemerkt wird die Breite der längsten Zelle (px), am Handy wird die Spalte schmaler.
  ansicht.ganz ||= {};
  const ganzBreite = spalte => {
    const natur = ansicht.ganz[spalte.nr];
    if (!natur) return 0;
    const frei = box.clientWidth ? box.clientWidth - zeilenKopf.getBoundingClientRect().width - 16 : GANZ_BREIT;
    return Math.round(Math.max(Math.min(natur, GANZ_BREIT, frei), Math.min(240, frei)));
  };
  // Die Zelle mit dem Tastaturzeiger: {platz, c} mit c = Spaltenindex oder -1 für „Zeile“.
  let zeiger = null;
  const zeileBauen = zeile => {
    const tr = el('tr', GEDAEMPFT.has(zeile.art) ? 'is-dim' : '');
    tr.dataset.art = zeile.art;
    tr.dataset.platz = String(zeile.platz);
    tr.setAttribute('aria-rowindex', String(zeile.platz + 1));
    // Die Zeile im Original (bei CSV der Datensatz, die Kopfzeile ist 1), damit man sie in der Datei findet;
    // davor das Zeichen nicht verwendeter Zeilen. Tippen öffnet „Diese Zeile ist …“.
    const nr = el('th', 'myai-tbl-c0');
    nr.scope = 'row';
    nr.dataset.c = '-1';
    const zeichen = ZEICHEN[zeile.art];
    if (zeichen) nr.append(el('span', 'myai-tbl-mark', zeichen), ' ');
    nr.append(zahl(zeile.zeile));
    if (zeile.grund) nr.title = zeile.grund;
    tr.append(nr);
    for (const spalte of sichtbar) {
      const breite = ganzBreite(spalte);
      const text = (zeile.zellen[spalte.index] ?? '') + (breite && (zeile.gekuerzt || []).includes(spalte.index)
        ? ' …' : '');
      const td = zelle('td', [zahlenSpalte(spalte) ? 'is-num' : '', spalte.unter === 'noch nicht eindeutig'
        ? 'is-open' : '', breite ? 'is-whole' : ''].filter(Boolean).join(' '), text);
      td.dataset.c = String(spalte.index);
      if (breite) td.style.width = td.style.minWidth = td.style.maxWidth = `${breite}px`;
      tr.append(td);
    }
    if (zeiger?.platz === zeile.platz) {
      const ziel = tr.querySelector(`[data-c="${zeiger.c}"]`);
      if (ziel) {
        ziel.tabIndex = 0;
        ziel.classList.add('is-cursor');
      }
    }
    return tr;
  };

  // Höhe je geladener Zeile: 34 px, bis eine gemessen ist (umgebrochene Texte in ganzen Spalten sind höher). Die
  // Summen davor sagen, wo eine Zeile steht; daraus die Platzhalter und welche Zeilen im Bild sind.
  const gemessen = new Map();  // platz → px
  let summen = null;
  const hoehe = index => gemessen.get(stand.zeilen[index].platz) ?? ZEILE_HOCH;
  const lagen = () => {
    if (summen?.fassung === fassung && summen.length === stand.zeilen.length + 1) return summen;
    summen = new Float64Array(stand.zeilen.length + 1);
    for (let index = 0; index < stand.zeilen.length; index += 1) summen[index + 1] = summen[index] + hoehe(index);
    summen.fassung = fassung;
    return summen;
  };
  // Die Zeile an der Höhe ``y`` (in Pixeln ab der ersten geladenen Zeile).
  const zeileBei = y => {
    const lage = lagen();
    let unten = 0;
    let oben = Math.max(0, stand.zeilen.length - 1);
    while (unten < oben) {
      const mitte = Math.ceil((unten + oben) / 2);
      if (lage[mitte] <= y) unten = mitte;
      else oben = mitte - 1;
    }
    return unten;
  };

  let fenster = '';
  // Zeichnet die Zeilen um ``oben`` (Scrollstand in Pixeln); nur wenn sich das Fenster oder der Vorrat geändert hat.
  // Danach misst es die gezeichneten Zeilen; war eine über dem Bild höher als gedacht, bleibt das Bild trotzdem stehen.
  function malen(oben = box.scrollTop) {
    const n = stand.zeilen.length;
    const kopfHoch = kopf.offsetHeight;
    const lage = lagen();
    const oberste = n ? zeileBei(oben) : 0;
    const von = Math.max(0, oberste - POLSTER);
    const bis = Math.min(n, (n ? zeileBei(oben + box.clientHeight - kopfHoch) : 0) + 1 + POLSTER);
    const schluessel = `${fassung}:${von}:${bis}`;
    if (schluessel === fenster) return;
    fenster = schluessel;
    const hatteFokus = koerper.contains(document.activeElement);
    const teile = document.createDocumentFragment();
    const vorn = von > 0 ? platzhalter(lage[von]) : null;
    const hinten = bis < n ? platzhalter(lage[n] - lage[bis]) : null;
    if (vorn) teile.append(vorn);
    for (let index = von; index < bis; index += 1) teile.append(zeileBauen(stand.zeilen[index]));
    if (hinten) teile.append(hinten);
    koerper.replaceChildren(teile);
    raster.setAttribute('aria-rowcount', String(stand.treffer + 1));
    let verschoben = 0;
    let anders = false;
    for (const tr of koerper.querySelectorAll('tr[data-platz]')) {
      const index = Number(tr.dataset.platz) - stand.platz;
      const hoch = tr.getBoundingClientRect().height;
      const vorher = hoehe(index);
      if (Math.abs(hoch - vorher) < 0.5) continue;
      gemessen.set(Number(tr.dataset.platz), hoch);
      anders = true;
      if (index < oberste) verschoben += hoch - vorher;
    }
    if (anders) {
      summen = null;
      const neu = lagen();
      if (vorn) vorn.firstChild.style.height = `${neu[von]}px`;
      if (hinten) hinten.firstChild.style.height = `${neu[n] - neu[bis]}px`;
      if (verschoben) box.scrollTop = oben + verschoben;
    }
    if (hatteFokus) (koerper.querySelector('.is-cursor') || box).focus({preventScroll: true});
    breitenHalten();
  }

  // Spalten wachsen mit, wenn weiter hinten längere Werte stehen (Zeile 199.999), aber nie zurück: sonst springt die
  // Tabelle beim Scrollen hin und her.
  const breiten = new Map();
  function breitenHalten() {
    for (const th of kopfZeile.children) {
      const breite = Math.ceil(th.getBoundingClientRect().width);
      if (breite > (breiten.get(th) || 0)) {
        breiten.set(th, breite);
        th.style.minWidth = `${breite}px`;
      }
    }
  }

  // Neu zeichnen und neu messen, etwa nachdem eine Spalte ganz oder wieder schmal ist.
  function neuMessen() {
    gemessen.clear();
    summen = null;
    breiten.clear();
    for (const th of kopfZeile.children) th.style.minWidth = '';
    fenster = '';
    malen();
    bereichZeigen();
  }

  // ------------------------------------------------------------ Fußzeile

  const bereichZeigen = () => {
    const n = stand.zeilen.length;
    const kopfHoch = kopf.offsetHeight;
    const halb = ZEILE_HOCH / 2;
    const erste = n ? zeileBei(box.scrollTop + halb) : 0;
    const letzte = n ? Math.max(erste, zeileBei(box.scrollTop + box.clientHeight - kopfHoch - halb)) : 0;
    bereich.textContent = n ? fusszeile(stand.platz + erste, stand.platz + letzte, stand.treffer)
      : fusszeile(0, 0, stand.treffer);
    // Passt alles ohne Scrollen ins Bild, sagt die Lesezeile schon alles: dann keine Fußzeile.
    fuss.hidden = !(stand.treffer > n || box.scrollHeight > box.clientHeight + 1) && fuss.dataset.state !== 'aktion';
    wirt.dataset.range = bereich.textContent;
  };

  const meldungZeigen = (text, aktion = null) => {
    meldung.replaceChildren();
    if (text) meldung.append(el('span', '', text));
    if (aktion) meldung.append(aktion);
    fuss.dataset.state = laedt || (aktion ? 'aktion' : '');
  };

  const nochEinmal = (label, wiederholen) => {
    const node = knopf(label, 'myai-tbl-link myai-tbl-foot-btn', () => wiederholen());
    node.dataset.tblTableRetry = '';
    return node;
  };

  // ------------------------------------------------------------ Laden

  // Ein Fenster holen und einsetzen. ``wie``: 'vor'/'zurueck' (anhängen), 'anfang', 'ende' oder 'sortieren'
  // (ersetzen). Antworten einer überholten Anfrage oder einer anderen Ansicht gelten nicht.
  async function holen(eingabe, wie, vorher = null) {
    laedt = wie;
    if (wie === 'vor' || wie === 'zurueck') meldungZeigen('Weitere Zeilen werden geladen …');
    else meldungZeigen('');
    const gefragt = {lesart, nur: ansicht.nur, eng: ansicht.eng, ordnung: ansicht.ordnung};
    let antwort;
    try {
      antwort = await schlange.stellen({tabelle: zugriff, auswahl: auswahlVon(gefragt), ordnung: gefragt.ordnung,
        spalten, ...ganzeSpalten(ansicht), ...eingabe});
    } catch (error) {
      laedt = '';
      return fehler(error, () => holen(eingabe, wie, vorher), vorher);
    }
    if (!antwort) return;  // überholt: eine neuere Anfrage gilt
    laedt = '';
    if (antwort.lesart !== lesart) return neuZeichnen();
    if (!passt({lesart, nur: ansicht.nur, eng: ansicht.eng, ordnung: ansicht.ordnung}, antwort) || !wirt.isConnected) return;
    const schritt = anfuegen(wie === 'vor' || wie === 'zurueck' ? stand : {zeilen: [], platz: 0}, antwort);
    stand = schritt.vorrat;
    fassung += 1;
    if (schritt.wo === 'ersetzt') {
      gemessen.clear();
      zeiger = null;
    }
    let oben = box.scrollTop;
    // Oben angefügt: die Zeilen im Bild bleiben, wo sie waren.
    if (schritt.wo === 'vorn') oben += lagen()[schritt.neu.length];
    else if (schritt.wo === 'ersetzt' && wie === 'ende') oben = lagen()[stand.zeilen.length];
    else if (schritt.wo === 'ersetzt' && wie === 'bei') {
      oben = lagen()[Math.max(0, stand.zeilen.findIndex(zeile => zeile.nr === eingabe.bei))];
    } else if (schritt.wo === 'ersetzt') oben = 0;
    malen(Math.max(0, oben));
    box.scrollTop = oben;
    malen();
    meldungZeigen('');
    wirt.dataset.loaded = String(stand.zeilen.length);
    wirt.dataset.rows = String(stand.treffer);
    bereichZeigen();
  }

  function fehler(error, wiederholen, vorher) {
    const art = fehlerArt(error);
    if (art === 'aufbau') {
      meldungZeigen('Die Tabelle wird gerade neu aufbereitet.', nochEinmal('Noch einmal', wiederholen));
      fuss.hidden = false;
      return;
    }
    if (art === 'fehler') {
      meldungZeigen('Nachladen hat nicht geklappt.', nochEinmal('Noch einmal', wiederholen));
      fuss.hidden = false;
      return;
    }
    // 'neu': inzwischen anders gelesen oder die Spalte erst klären; 'weg': die Datei liegt nicht mehr im Vorhaben.
    if (vorher) ansicht.ordnung = vorher;
    if (art === 'neu') host.notify(error.message);
    return neuZeichnen();
  }

  const nachladenWenn = () => {
    if (laedt) return;
    if (box.scrollTop + box.clientHeight > box.scrollHeight - NAH) {
      const schritt = nachladen(stand, 'vor');
      if (schritt === 'vor') void holen({anker: stand.weiter, richtung: 'vor'}, 'vor');
      else if (schritt === 'voll' && !meldung.querySelector('[data-tbl-table-next]')) {
        const weiter = nochEinmal(weiterAb(stand), () => holen({anker: stand.weiter, richtung: 'vor'}, 'anfang'));
        weiter.dataset.tblTableNext = '';
        meldungZeigen('', weiter);
        fuss.hidden = false;
      }
    }
    if (box.scrollTop < NAH && nachladen(stand, 'zurueck') === 'zurueck') {
      void holen({anker: stand.zurueck, richtung: 'zurueck'}, 'zurueck');
    }
  };

  async function anfang() {
    if (stand.platz <= 1) {
      box.scrollTop = 0;
      return;
    }
    await holen({}, 'anfang');
  }

  async function ende() {
    if (!stand.weiter) {
      box.scrollTop = box.scrollHeight;
      return;
    }
    await holen({ende: true}, 'ende');
  }

  // Beim Scrollen sofort zeichnen, höchstens einmal je Bild.
  let geplant = false;
  box.addEventListener('scroll', () => {
    if (geplant) return;
    geplant = true;
    requestAnimationFrame(() => {
      geplant = false;
      malen();
      nachladenWenn();
      bereichZeigen();
    });
  }, {passive: true});

  // ------------------------------------------------------------ Zellen: tippen, Tastatur

  // Der Zeiger steht auf einer Zelle (Tippen oder Eingabe in der Tabelle); Pfeile bewegen ihn, Eingabe öffnet, was
  // die Zelle zeigt: die Zeilennummer „Zeile 6 ist …“ (in der Kopfzeile „Überschriften stehen in …“), jede andere
  // Zelle ihren ganzen Text.
  const spaltenFolge = [-1, ...sichtbar.map(spalte => spalte.index)];
  function zeigerSetzen(platz, c) {
    if (!stand.zeilen.length) return null;
    const index = Math.max(0, Math.min(stand.zeilen.length - 1, platz - stand.platz));
    zeiger = {platz: stand.platz + index, c};
    const lage = lagen();
    const sicht = box.clientHeight - kopf.offsetHeight;
    if (lage[index] < box.scrollTop) box.scrollTop = lage[index];
    else if (lage[index + 1] > box.scrollTop + sicht) box.scrollTop = lage[index + 1] - sicht;
    fenster = '';
    malen();
    const ziel = koerper.querySelector('.is-cursor');
    if (!ziel) return null;
    ziel.focus({preventScroll: true});
    if (c !== -1) seitlichZeigen(ziel);
    return ziel;
  }

  // Eine Zelle oder einen Kopf seitlich ins Bild holen, nicht unter die feste Spalte „Zeile“.
  function seitlichZeigen(node) {
    const rand = box.getBoundingClientRect();
    const ort = node.getBoundingClientRect();
    const links = rand.left + zeilenKopf.getBoundingClientRect().width;
    if (ort.left < links) box.scrollLeft -= links - ort.left;
    else if (ort.right > rand.right) box.scrollLeft += Math.min(ort.right - rand.right, ort.left - links);
  }

  function oeffnen(ziel) {
    const zeile = stand.zeilen[Number(ziel.closest('tr').dataset.platz) - stand.platz];
    if (!zeile) return;
    if (ziel.tagName === 'TH') {
      if (zeile.art === 'header' || zeile.art === 'above') kopfzeileIst(ziel);
      else zeileIst({zeile: zeile.zeile, art: zeile.art}, ziel);
      return;
    }
    const spalte = sichtbar.find(item => String(item.index) === ziel.dataset.c);
    if (spalte) zellText(zeile, spalte, ziel);
  }

  koerper.addEventListener('click', event => {
    const ziel = event.target.closest('th[data-c], td[data-c]');
    const tr = ziel?.closest('tr[data-platz]');
    if (!tr) return;
    const neu = zeigerSetzen(Number(tr.dataset.platz), Number(ziel.dataset.c));
    if (neu) oeffnen(neu);
  });

  function zellTaste(event, ziel) {
    if (wirt.querySelector('.myai-tbl-popup:popover-open')) return;  // Esc schließt erst den ganzen Text
    const platz = Number(ziel.closest('tr').dataset.platz);
    const c = Number(ziel.dataset.c);
    const stelle = spaltenFolge.indexOf(c);
    const seite = Math.max(1, Math.floor((box.clientHeight - kopf.offsetHeight) / ZEILE_HOCH) - 1);
    const spalteAn = schritt => spaltenFolge[Math.max(0, Math.min(spaltenFolge.length - 1, stelle + schritt))];
    const schritte = {
      ArrowDown: () => zeigerSetzen(platz + 1, c),
      ArrowUp: () => zeigerSetzen(platz - 1, c),
      ArrowRight: () => zeigerSetzen(platz, spalteAn(1)),
      ArrowLeft: () => zeigerSetzen(platz, spalteAn(-1)),
      PageDown: () => zeigerSetzen(platz + seite, c),
      PageUp: () => zeigerSetzen(platz - seite, c),
      Home: () => zeigerSetzen(platz, spaltenFolge[0]),
      End: () => zeigerSetzen(platz, spaltenFolge[spaltenFolge.length - 1]),
      Enter: () => oeffnen(ziel),
      ' ': () => oeffnen(ziel),
      F2: () => oeffnen(ziel),
      Escape: () => box.focus(),
    };
    const schritt = schritte[event.key];
    if (!schritt) return;
    event.preventDefault();
    schritt();
  }

  // In der Tabelle: Pfeile, Bild auf/ab, Pos1/Ende im Geladenen, Strg+Pos1/Strg+Ende zum Anfang/Ende der Auswahl,
  // Eingabe setzt den Zeiger auf die erste Zelle im Bild.
  box.addEventListener('keydown', event => {
    const ziel = event.target.closest?.('th[data-c], td[data-c]');
    if (ziel && koerper.contains(ziel)) {
      zellTaste(event, ziel);
      return;
    }
    if (event.target !== box) return;
    const strg = event.ctrlKey || event.metaKey;
    const seite = box.clientHeight - kopf.offsetHeight - ZEILE_HOCH;
    const schritte = {
      ArrowDown: () => { box.scrollTop += ZEILE_HOCH; },
      ArrowUp: () => { box.scrollTop -= ZEILE_HOCH; },
      ArrowRight: () => { box.scrollLeft += 80; },
      ArrowLeft: () => { box.scrollLeft -= 80; },
      PageDown: () => { box.scrollTop += seite; },
      PageUp: () => { box.scrollTop -= seite; },
      Home: () => (strg ? anfang() : (box.scrollTop = 0)),
      End: () => (strg ? ende() : (box.scrollTop = box.scrollHeight)),
      Enter: () => {
        const sichtbarer = stand.platz + zeileBei(box.scrollTop + ZEILE_HOCH / 2);
        const imBild = zeiger && zeiger.platz >= sichtbarer && koerper.querySelector('.is-cursor');
        zeigerSetzen(imBild ? zeiger.platz : sichtbarer, imBild ? zeiger.c : spaltenFolge[Math.min(1, spaltenFolge.length - 1)]);
      },
    };
    const schritt = schritte[event.key];
    if (!schritt) return;
    event.preventDefault();
    void schritt();
  });

  function zellText(zeile, spalte, td) {
    wirt.querySelector('.myai-tbl-popup')?.remove();
    const box = el('div', 'myai-tbl-popup');
    box.popover = 'auto';
    box.dataset.tblCell = '';
    const text = el('p', '', td.textContent || '–');
    box.append(el('strong', '', `${spalte.name} · Zeile ${zahl(zeile.zeile)}`), text);
    if (zeile.grund) box.append(el('p', 'myai-tbl-popup-why', zeile.grund));
    if ((zeile.gekuerzt || []).includes(spalte.index)) {
      text.textContent = 'Wird geladen …';
      run('zelle', {tabelle: zugriff, nr: zeile.nr, spalte: spalte.index})
        .then(ganz => { text.textContent = ganz.text + (ganz.gekuerzt ? ' …' : ''); },
          error => { text.textContent = error.message; });
    }
    box.addEventListener('toggle', event => { if (event.newState === 'closed') box.remove(); });
    wirt.append(box);
    box.showPopover();
    const ort = td.getBoundingClientRect();
    const breite = box.offsetWidth;
    box.style.left = `${Math.max(8, Math.min(ort.left, innerWidth - breite - 8))}px`;
    const unten = ort.bottom + 4 + box.offsetHeight < innerHeight;
    box.style.top = `${unten ? ort.bottom + 4 : Math.max(8, ort.top - box.offsetHeight - 4)}px`;
  }

  // ------------------------------------------------------------ Sortieren

  function sortieren(spalte, ordnung) {
    const vorher = ansicht.ordnung;
    ansicht.ordnung = ordnung;
    koepfeZeigen();
    ansage.textContent = sortierSatz(spalte, ordnung);
    void holen({}, 'sortieren', vorher);
  }

  function ganzUmschalten(spalte) {
    if (ganzBreite(spalte)) {
      delete ansicht.ganz[spalte.nr];
      neuMessen();
      host.notify(`„${spalte.name}“ wieder schmal.`);
      return;
    }
    ansicht.ganz[spalte.nr] = 2 + Math.max(0, ...[...koerper.querySelectorAll(`td[data-c="${spalte.index}"]`)]
      .map(td => td.scrollWidth));
    neuMessen();
    seitlichZeigen(koepfe.get(spalte.nr).th);
    host.notify(`„${spalte.name}“ ganz gezeigt.`);
    // Die geladenen Texte sind auf 80 Zeichen gekürzt: dieselbe Stelle noch einmal, mit den langen Texten.
    if (stand.zeilen.some(zeile => (zeile.gekuerzt || []).includes(spalte.index))) {
      void holen({bei: stand.zeilen[zeileBei(box.scrollTop + ZEILE_HOCH / 2)].nr}, 'bei');
    }
  }

  // ------------------------------------------------------------ Alles zur Spalte (MyDL productDataColumn)

  function spaltenDialog(spalte, ausloeser) {
    const dialog = el('dialog', 'myai-tbl-dialog');
    dialog.dataset.tblColumn = String(spalte.nr);
    const titelId = `mkt-spalte-${zugriff.slice(0, 8)}-${spalte.nr}`;
    dialog.setAttribute('aria-labelledby', titelId);
    const griff = el('span', 'myai-tbl-sheet-grip');
    griff.setAttribute('aria-hidden', 'true');
    const titel = el('h2', '', spalte.name);
    titel.id = titelId;
    titel.tabIndex = -1;
    const kopfteil = el('header', 'myai-tbl-dialog-head');
    kopfteil.append(titel);
    if (spalte.unter) kopfteil.append(el('p', 'myai-tbl-dialog-kind', spalte.unter));
    const inhalt = el('div', 'myai-tbl-summary');
    inhalt.dataset.tblSummary = 'laedt';
    const laden = el('p', 'myai-tbl-dialog-note', 'Wird berechnet …');
    laden.setAttribute('role', 'status');
    inhalt.append(laden);

    const schliessen = () => dialog.close();
    // Erst zu, dann handeln: Menüs und Meldungen von MyAI liegen unter einem offenen Dialog.
    const waehlen = item => () => {
      schliessen();
      if (!item.aktiv || item.umschalten) void item.run();
    };
    const knoepfe = (ueberschrift, eintraege, name) => {
      const liste = el('div', 'myai-tbl-choices');
      liste.setAttribute('role', 'group');
      liste.setAttribute('aria-label', ueberschrift);
      for (const item of eintraege) {
        const node = knopf(item.label, `myai-tbl-choice${item.aktiv ? ' is-on' : ''}`, waehlen(item));
        node.setAttribute('aria-pressed', String(item.aktiv));
        node.dataset[name] = item.label;
        liste.append(node);
      }
      return liste;
    };
    const auswahlListe = (ueberschrift, eintraege, name) => {
      const teil = el('section', 'myai-tbl-dialog-part');
      teil.append(el('h3', '', ueberschrift), knoepfe(ueberschrift, eintraege, name));
      return teil;
    };
    // Ruhig: eine Zeile „Diese Spalte ist: Betrag · Ändern“; erst „Ändern“ klappt die Wahl auf.
    const einklappbar = (frage, eintraege, name) => {
      const teil = el('section', 'myai-tbl-dialog-part myai-tbl-fold');
      const zeile = el('p', 'myai-tbl-fold-line');
      zeile.append(`${frage}: `, el('strong', '', eintraege.find(item => item.aktiv)?.label || '–'), ' · ');
      const liste = knoepfe(frage, eintraege, name);
      liste.hidden = true;
      liste.id = `${titelId}-${name}`;
      const aendern = knopf('Ändern', 'myai-tbl-link', () => {
        liste.hidden = !liste.hidden;
        aendern.setAttribute('aria-expanded', String(!liste.hidden));
        if (!liste.hidden) (liste.querySelector('.is-on') || liste.querySelector('button'))?.focus();
      });
      aendern.setAttribute('aria-expanded', 'false');
      aendern.setAttribute('aria-controls', liste.id);
      aendern.dataset.tblColumnChange = name;
      zeile.append(aendern);
      teil.append(zeile, liste);
      return teil;
    };
    const {rollen, zahlen} = spalteIst(spalte);
    const teile = [];
    // Lange Texte (etwa eine Rezension): die Spalte so breit, dass man sie lesen kann, mit Zeilenumbruch.
    const gekappt = [...koerper.querySelectorAll(`td[data-c="${spalte.index}"]`)]
      .some(td => td.scrollWidth > td.clientWidth + 1);
    if (ganzBreite(spalte) || gekappt || spalte.art === 'text') {
      teile.push(auswahlListe('Breite', [{label: 'Spalte ganz zeigen', aktiv: Boolean(ganzBreite(spalte)),
        umschalten: true, run: () => ganzUmschalten(spalte)}], 'tblColumnWhole'));
    }
    teile.push(einklappbar('Diese Spalte ist', rollen, 'tblColumnRole'));
    if (zahlen.length) teile.push(einklappbar('Zahlen lesen als', zahlen, 'tblColumnNumbers'));

    // Unten wie in MyDL: die beiden Richtungen und „Schließen“.
    const fusszeileDialog = el('footer', 'myai-tbl-dialog-acts');
    for (const item of sortierWahl(spalte, ansicht.ordnung)) {
      const node = knopf(item.label.replace(' ✓', ''), 'myai-project-btn', waehlen({aktiv: item.aktiv,
        run: () => sortieren(spalte, item.ordnung)}));
      node.setAttribute('aria-pressed', String(item.aktiv));
      node.dataset.tblColumnSort = node.textContent;
      fusszeileDialog.append(node);
    }
    const zu = knopf('Schließen', 'myai-project-btn is-primary', schliessen);
    zu.dataset.tblColumnClose = '';
    fusszeileDialog.append(zu);
    dialog.append(griff, kopfteil, inhalt, ...teile, fusszeileDialog);
    // Tippen neben das Blatt schließt es; Esc schließt es von selbst. Danach steht der Fokus wieder am Kopf.
    dialog.addEventListener('click', event => { if (event.target === dialog) schliessen(); });
    dialog.addEventListener('close', () => {
      dialog.remove();
      if (ausloeser.isConnected) ausloeser.focus();
    });
    wirt.append(dialog);
    dialog.showModal();
    titel.focus();

    run('spalte', {tabelle: zugriff, spalte: spalte.nr}).then(antwort => {
      inhalt.replaceChildren(...zusammenfassung(antwort));
      inhalt.dataset.tblSummary = antwort.art;
    }, error => {
      const text = el('p', 'myai-tbl-dialog-note', error.message);
      text.setAttribute('role', 'status');
      inhalt.replaceChildren(text);
      inhalt.dataset.tblSummary = 'fehler';
    });
  }

  // Die Zusammenfassung zeichnen; jede Zahl kommt fertig geschrieben vom Paket (tabellen.spalte), außer Anzahlen.
  function zusammenfassung(z) {
    const teile = [];
    const fakten = el('dl', 'myai-tbl-facts');
    const fakt = (name, wert) => {
      const paar = el('div');
      paar.append(el('dt', '', name), el('dd', '', wert));
      fakten.append(paar);
    };
    fakt('Mit Wert', `${zahl(z.gueltig)} von ${zahl(z.zeilen)} ${z.zeilen === 1 ? 'Buchung' : 'Buchungen'}`);
    for (const item of z.kennwerte) fakt(item.name, item.wert);
    teile.push(fakten);

    const balkenTabelle = (ueberschrift, zeilen, mitProzent) => {
      const teil = el('section', 'myai-tbl-dialog-part');
      teil.append(el('h3', '', ueberschrift));
      const tafel = el('table', 'myai-tbl-stats');
      const groesste = Math.max(1, ...zeilen.map(item => item.anzahl));
      const kopfzeile = el('tr');
      for (const [text, klasse] of [['Wert', ''], ['Anzahl', 'is-num'], ...(mitProzent ? [['Prozent', 'is-num']] : [])]) {
        const th = el('th', klasse, text);
        th.scope = 'col';
        kopfzeile.append(th);
      }
      const leer = el('th');
      leer.append(el('span', 'a11y-visually-hidden', 'Balken'));
      kopfzeile.append(leer);
      const thead = el('thead');
      thead.append(kopfzeile);
      const tbody = el('tbody');
      for (const item of zeilen) {
        const tr = el('tr', item.weitere ? 'is-more' : '');
        tr.append(el('td', 'myai-tbl-stats-name', item.wert), el('td', 'is-num', zahl(item.anzahl)));
        if (mitProzent) tr.append(el('td', 'is-num', item.prozent));
        const zelleBalken = el('td', 'myai-tbl-barcell');
        const balken = el('span', 'myai-tbl-bar');
        balken.setAttribute('aria-hidden', 'true');
        const fuellung = el('i');
        fuellung.style.width = `${(item.anzahl * 100) / groesste}%`;
        balken.append(fuellung);
        zelleBalken.append(balken);
        tr.append(zelleBalken);
        tbody.append(tr);
      }
      tafel.append(thead, tbody);
      teil.append(tafel);
      return teil;
    };
    if (z.haeufigkeiten.length) teile.push(balkenTabelle('Häufigkeiten', z.haeufigkeiten, true));
    for (const verteilung of z.verteilungen) {
      teile.push(balkenTabelle(verteilung.titel, verteilung.balken.map(item => ({wert: item.name,
        anzahl: item.anzahl})), false));
    }
    const fehlt = el('section', 'myai-tbl-dialog-part');
    fehlt.append(el('h3', '', 'Fehlende Werte'));
    if (z.fehlend.length) {
      const liste = el('dl', 'myai-tbl-facts');
      for (const item of z.fehlend) {
        const paar = el('div');
        paar.append(el('dt', '', item.name === 'leer' ? 'Leer' : 'Nicht lesbar'),
          el('dd', '', `${zahl(item.anzahl)} (${item.prozent})`));
        liste.append(paar);
      }
      fehlt.append(liste);
    } else {
      fehlt.append(el('p', 'myai-tbl-dialog-note', 'Keine.'));
    }
    teile.push(fehlt);
    return teile;
  }

  // ------------------------------------------------------------ Erstes Zeichnen

  wirt.dataset.loaded = String(stand.zeilen.length);
  // Die Fußzeile steht immer ganz im Bild: die Tabelle ist höchstens so hoch, dass darunter Platz für sie bleibt
  // (über der unteren Leiste am Handy), mindestens 240 px, höchstens 640 px.
  function hoeheAnpassen() {
    let eltern = wirt.parentElement;
    while (eltern && !/(auto|scroll)/u.test(getComputedStyle(eltern).overflowY)) eltern = eltern.parentElement;
    const rahmen = eltern ? eltern.getBoundingClientRect() : {top: 0, bottom: innerHeight};
    const leiste = document.querySelector('.myai-phone-bar')?.getBoundingClientRect();
    const unten = Math.min(rahmen.bottom, innerHeight, leiste?.height ? leiste.top : innerHeight);
    const oben = box.getBoundingClientRect().top + (eltern?.scrollTop || 0);
    const fussHoch = Math.max(fuss.offsetHeight, matchMedia('(max-width: 768px)').matches ? 48 : 36);
    const frei = unten - Math.max(oben, rahmen.top) - fussHoch - 16;
    box.style.maxHeight = `${Math.round(Math.max(240, Math.min(640, frei)))}px`;
  }
  const beiGroesse = () => {
    if (!wirt.isConnected) {
      removeEventListener('resize', beiGroesse);
      return;
    }
    hoeheAnpassen();
    malen();
    bereichZeigen();
  };

  let runden = 0;
  requestAnimationFrame(function erstesBild() {
    if (!wirt.isConnected) {
      if (++runden < 600) requestAnimationFrame(erstesBild);
      return;
    }
    hoeheAnpassen();
    addEventListener('resize', beiGroesse, {passive: true});
    malen();
    bereichZeigen();
    wirt.dataset.ready = 'true';
  });

  // Was „⋯“ der Ansicht dazu anbietet: nur, wenn es etwas zurückzusetzen gibt.
  const zuruecksetzen = () => (ansicht.ordnung.length ? [{label: 'Sortierung zurücksetzen', run: () => {
    sortieren(sichtbar[0] || {name: ''}, []);
    host.notify('Wieder in der Reihenfolge der Datei.');
  }}] : []);

  return {wirt, fuss, zuruecksetzen};
}
