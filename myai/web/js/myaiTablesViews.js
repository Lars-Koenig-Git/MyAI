// „Alle Ansichten“ (Paket 15, Weg A): ein Reiter mit allem, was die Person aus einer Tabelle behalten hat, auch was
// nicht (mehr) auf der Pinnwand liegt. Oben das Suchfeld (Titel, Datei, Eingrenzung oder die Zahl selbst, „17,50“),
// darunter je Ansicht eine Zeile: Titel und Zahl, klein „kasse.csv · vor 12 Uhr · Stand 8.1.“ und, wenn sie dort
// liegt, „Auf der Pinnwand“. Antippen öffnet die Ansicht; „⋯“: Auf die Pinnwand / Von der Pinnwand nehmen,
// Umbenennen …, Löschen … (fragt einmal, weil es alle Geräte trifft). Alles kommt aus dem Befehl ``ansichten``. Der
// Eine Erweiterung kann eigene Zeilen dazwischenstellen (mit ``frage``: was man im Chat dazu fragt); sie öffnen ihre Seite.

const LEER = 'Hier steht alles, was du aus einer Tabelle behalten hast.';
const MORE_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg>';

// Je Vorhaben das Suchwort, damit es bleibt, wenn MyAI den Reiter neu zeichnet.
const suchen = new Map();

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

/** „kasse.csv · vor 12 Uhr · Stand 8.1.“ */
export function herkunftZeile(zeile) {
  return [zeile.datei, zeile.marken, zeile.stand].filter(Boolean).join(' · ');
}

function zeileBauen(host, project, run, item, neuLaden) {
  const zeile = el('li', 'myai-tbl-views-row');
  zeile.dataset.tblViewRow = item.view_id || item.kachel;
  const oeffnen = el('button', 'myai-tbl-views-open');
  oeffnen.type = 'button';
  const kopf = el('span', 'myai-tbl-views-head');
  kopf.append(el('span', 'myai-tbl-views-title', item.titel));
  if (item.zahl) {
    const zahl = el('span', 'myai-tbl-views-number', item.zahl);
    zahl.dataset.tblViewNumber = '';
    kopf.append(zahl);
  }
  const unten = el('span', 'myai-tbl-views-meta');
  unten.append(el('span', 'myai-tbl-views-source', herkunftZeile(item)));
  if (item.auf_pinnwand) {
    const marke = el('span', 'myai-tbl-views-pinned', 'Auf der Pinnwand');
    marke.dataset.tblViewPinned = '';
    unten.append(marke);
  }
  oeffnen.append(kopf, unten);
  oeffnen.addEventListener('click', () => {
    void host.openTab(project, {tile: item.kachel}).catch(error => host.notify(error.message));
  });
  const mehr = el('button', 'myai-tbl-views-more');
  mehr.type = 'button';
  mehr.innerHTML = MORE_ICON;
  mehr.setAttribute('aria-label', `Mehr zu „${item.titel}“`);
  mehr.setAttribute('aria-haspopup', 'menu');
  mehr.dataset.tblViewMore = item.view_id || item.kachel;
  mehr.addEventListener('click', () => host.menu(mehr, item.frage ? fragenMenue(host, project, item.frage) : menue(host, run, item, neuLaden),
    {label: `„${item.titel}“`, title: `„${item.titel}“`, sheet: true}));
  zeile.append(oeffnen, mehr);
  return zeile;
}

// Die Zeile einer Erweiterung hat keine Pinnwand-Kachel und keinen Namen zum Ändern: sie öffnet ihre Seite.
function fragenMenue(host, project, frage) {
  return [{label: 'Im Chat fragen', run: () => host.startChat(project, `Hilf mir bei der Frage „${frage}“`)
    .catch(error => host.notify(error.message))}];
}

function menue(host, run, item, neuLaden) {
  const verwalten = async (aktion, zurueck) => {
    try {
      // Löschen nur, solange die Ansicht noch so dasteht wie in der Zeile (sonst 409: anderswo geändert).
      const out = await run('ansicht-verwalten', {view_id: item.view_id, aktion,
        ...(aktion === 'loeschen' ? {erwartet: item.current} : {})});
      await neuLaden();
      host.notify(out.meldung, zurueck ? {undo: async () => {
        await run('ansicht-verwalten', {view_id: item.view_id, aktion: zurueck}).catch(error => host.notify(error.message));
        await neuLaden();
      }} : {});
    } catch (error) {
      host.notify(error.message);
      await neuLaden();
    }
  };
  return [
    item.auf_pinnwand
      ? {label: 'Von der Pinnwand nehmen', run: () => verwalten('abnehmen', 'zurueck')}
      : {label: 'Auf die Pinnwand', run: () => verwalten('anheften', 'abnehmen')},
    {label: 'Umbenennen …', run: async () => {
      const roh = await host.prompt('Wie soll die Ansicht heißen?', {title: 'Umbenennen', defaultValue: item.titel,
        confirmText: 'Umbenennen', maxLength: 120});
      const titel = String(roh || '').trim().replace(/\s+/gu, ' ');
      if (!titel || titel === item.titel) return;
      try {
        const out = await run('ansicht-aendern', {view_id: item.view_id, erwartet: item.current, titel});
        await neuLaden();
        host.notify(out.meldung, {undo: async () => {
          await run('ansicht-zurueck', {view_id: item.view_id, erwartet: out.revision, ziel: item.current})
            .catch(error => host.notify(error.message));
          await neuLaden();
        }});
      } catch (error) {
        host.notify(error.message);
        await neuLaden();
      }
    }},
    {label: 'Löschen …', run: async () => {
      if (!await host.confirm(`„${item.titel}“ auf allen Geräten löschen?`,
        {title: 'Ansicht löschen', confirmText: 'Löschen', danger: true})) return;
      await verwalten('loeschen');
    }},
  ];
}

// Noch nichts behalten: ein Satz und ein Knopf dorthin, wo man etwas behält (der Reiter mit den Tabellen).
function leerZeile(host, project) {
  const zeile = el('li', 'myai-tbl-views-empty');
  const knopf = el('button', 'myai-project-btn is-primary', 'Tabelle öffnen');
  knopf.type = 'button';
  knopf.dataset.tblViewsOpenTables = '';
  knopf.addEventListener('click', () => void host.openTab(project).catch(error => host.notify(error.message)));
  zeile.append(el('p', '', LEER), knopf);
  return zeile;
}

/** Der Reiter „Alle Ansichten“ eines Vorhabens. */
export async function alleAnsichten(host, {project, run, title}) {
  title('Alle Ansichten');
  const wrap = el('div', 'myai-tbl-views');
  wrap.dataset.tblViews = project;
  const feld = el('input', 'myai-tbl-views-search');
  feld.type = 'search';
  feld.placeholder = 'Suchen: Name, Datei oder Zahl';
  feld.setAttribute('aria-label', 'Ansichten durchsuchen');
  feld.value = suchen.get(project) || '';
  const liste = el('ul', 'myai-tbl-views-list');
  const fuss = el('div', 'myai-tbl-views-foot');
  let seite = 0;
  let lauf = 0;
  const laden = async ({weiter = false} = {}) => {
    const meiner = ++lauf;
    seite = weiter ? seite + 1 : 0;
    let out;
    try {
      out = await run('ansichten', {suche: feld.value.trim(), seite});
    } catch (error) {
      if (meiner === lauf) liste.replaceChildren(el('li', 'myai-tbl-notice', error.message));
      return;
    }
    if (meiner !== lauf) return;
    const neuLaden = () => laden();
    const zeilen = out.ansichten.map(item => zeileBauen(host, project, run, item, neuLaden));
    if (weiter) liste.append(...zeilen);
    else liste.replaceChildren(...zeilen);
    fuss.replaceChildren();
    if (!out.alle) {
      liste.replaceChildren(leerZeile(host, project));
      feld.hidden = true;
      return;
    }
    feld.hidden = false;
    if (!out.gesamt) {
      liste.replaceChildren(el('li', 'myai-tbl-views-empty', `Keine Ansicht passt zu „${feld.value.trim()}“.`));
      return;
    }
    if (liste.childElementCount < out.gesamt) {
      const mehr = el('button', 'myai-project-btn myai-tbl-views-next', 'Weitere zeigen');
      mehr.type = 'button';
      mehr.addEventListener('click', () => void laden({weiter: true}));
      fuss.append(mehr);
    }
  };
  let warten;
  feld.addEventListener('input', () => {
    suchen.set(project, feld.value);
    clearTimeout(warten);
    warten = setTimeout(() => void laden(), 250);
  });
  wrap.append(feld, liste, fuss);
  await laden();
  return wrap;
}
