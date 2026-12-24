// Die Kachel einer behaltenen Ansicht (14c, „Auf die Pinnwand“): Titel der Ansicht, darunter klein Datei und Marken
// („cafe-alt.csv · vor 12 Uhr“, damit gleich lautende Kacheln aus verschiedenen Dateien sofort unterscheidbar sind),
// große Zahl, kleine Grafik ohne Achsen und, wenn nötig, ein Satz zum Stand („Stand vom 8.1. Seitdem geändert.“,
// „Die Datei liegt auf dem PC …“). Alles kommt fertig aus dem gespeicherten Ergebnis (Befehl ``ansicht``): die
// Kachel rechnet nichts und braucht die Datei nicht. Antippen öffnet den eigenen Reiter dieser Ansicht.

import { grafikDaten, wieGerechnet } from './myaiTablesAnswer.js?v=20261221v1';

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

/** „cafe-alt.csv · vor 12 Uhr“: woher die Ansicht ist und wie eingegrenzt, eine kleine Zeile unter dem Titel. */
export function herkunft(ansicht, ergebnis) {
  const zeile = el('p', 'myai-tbl-view-source');
  zeile.dataset.tblViewSource = ansicht.quelle.name;
  zeile.dataset.tblViewMarks = '';
  zeile.append(el('span', 'myai-tbl-view-file', ansicht.quelle.name));
  const marken = (ergebnis?.marken || []).map(marke => marke.text).join(' · ');
  if (marken) zeile.append(` · ${marken}`);
  return zeile;
}

export async function kachel(host, {element, project, tile, run, stand, title, openTab}) {
  let gezeigt;
  try {
    gezeigt = await run('ansicht', {kachel: tile});
  } catch (error) {
    element.replaceChildren(el('p', 'myai-tbl-notice', error.message));
    return;
  }
  const {ansicht, ergebnis} = gezeigt;
  title(ansicht.titel);
  if (gezeigt.stand) stand(gezeigt.stand);
  const knopf = el('button', 'myai-tbl-view-tile');
  knopf.type = 'button';
  knopf.dataset.tblViewTile = ansicht.kachel;
  knopf.setAttribute('aria-label', `${ansicht.titel} öffnen`);
  knopf.addEventListener('click', () => {
    void openTab(project, {tile: ansicht.kachel}).catch(error => host.notify(error.message));
  });
  knopf.append(herkunft(ansicht, ergebnis));
  if (!ergebnis) {
    knopf.append(el('p', 'myai-tbl-notice', gezeigt.zustand || 'Kommt beim nächsten Abgleich.'));
    element.replaceChildren(knopf);
    return;
  }
  const leer = !ergebnis.gruppen.length && !ergebnis.zaehlung.zeilen;
  const zahl = el('p', leer ? 'myai-tbl-view-total is-empty' : 'myai-tbl-view-total',
    leer ? 'Keine passenden Buchungen.' : ergebnis.gesamt.text);
  zahl.dataset.tblViewTotal = '';
  knopf.append(zahl);
  // Nach „Daten aktualisieren“: um wie viel und seit wann („+0,50 € seit 8.1.“).
  if (gezeigt.veraenderung) {
    const seit = el('p', 'myai-tbl-view-change', gezeigt.veraenderung.text);
    seit.dataset.tblViewChange = '';
    knopf.append(seit);
  }
  const daten = grafikDaten(ergebnis);
  if (daten) {
    const bild = el('div', 'myai-tbl-view-chart');
    bild.setAttribute('aria-hidden', 'true');
    knopf.append(bild);
    host.chart(bild, {...daten, linien: [], klein: true}).catch(() => bild.remove());
  }
  if (gezeigt.zustand) {
    const zustand = el('p', 'myai-tbl-view-state', gezeigt.zustand);
    zustand.dataset.tblViewState = '';
    knopf.append(zustand);
  }
  element.replaceChildren(knopf);
}

/** Der Reiter einer Ansicht, deren Datei hier nicht liegt: das gespeicherte Ergebnis zum Lesen (Titel, Stand, Marken,
 * Grafik, Satz, Rechenweg). Ändern geht dort, wo die Datei liegt. */
export function gespeichert(host, {ansicht, ergebnis, zustand}) {
  const box = el('section', 'myai-tbl-result');
  box.dataset.tblStored = ansicht.kachel;
  const titel = el('h2', 'myai-tbl-result-title', ansicht.titel);
  titel.dataset.tblAnswerTitle = '';
  box.append(titel, herkunft(ansicht, ergebnis));
  if (zustand) {
    const satz = el('p', 'myai-tbl-notice', zustand);
    satz.dataset.tblViewState = '';
    box.append(satz);
  }
  if (!ergebnis) {
    if (!zustand) box.append(el('p', 'myai-tbl-notice', 'Kommt beim nächsten Abgleich.'));
    return box;
  }
  const daten = grafikDaten(ergebnis);
  if (daten) {
    const bild = el('div', 'myai-tbl-result-chart');
    box.append(bild);
    host.chart(bild, daten).then(gezeichnet => {
      if (!gezeichnet && bild.isConnected) bild.replaceChildren(el('p', 'myai-tbl-result-total', ergebnis.gesamt.text));
    }).catch(() => bild.replaceChildren(el('p', 'myai-tbl-result-total', ergebnis.gesamt.text)));
  } else {
    box.append(el('p', 'myai-tbl-result-total', ergebnis.gesamt.text));
  }
  box.append(el('p', 'myai-tbl-result-line', ergebnis.zeile));
  if (ergebnis.rechenweg.length) {
    let wie = wieGerechnet(ergebnis.rechenweg, false, umschalten);
    function umschalten() {
      const neu = wieGerechnet(ergebnis.rechenweg, wie.childElementCount < 2, umschalten);
      wie.replaceWith(neu);
      wie = neu;
    }
    box.append(wie);
  }
  return box;
}
