// Ein Dokument als genau eine neue Fassung ändern, mit „Rückgängig“ (Paket 15 „In ein Dokument einfügen“, Paket 18
// „Annahmen bestätigen“ und „Diese Stelle aktualisieren“): die eine Stelle im Kern, die das tut.
//
//  - Der Editor speichert zuerst, was die Person getippt hat (nie wird mit ihrem Tippen vermischt: ``force_version``).
//  - ``change(text)`` gibt {text, anzahl}; ohne ``anzahl`` ändert sich nichts und ``empty`` sagt es.
//  - „Rückgängig“ bringt die Fassung davor zurück, solange das Dokument noch genau diese Fassung zeigt.

const failure = (saved, text) => new Error(typeof saved.detail === 'string' ? saved.detail : text);
const JSON_HEADERS = {'Content-Type': 'application/json'};

// Ein offenes Dokument zeigt, was gespeichert wurde.
const refreshOpen = async id => {
  const shown = window.documentModule;
  if (shown?.isDocumentOpen?.(id) && shown.getCurrentDocId?.() === id) await shown.loadDocument(id, {notify: false});
};

/**
 * Ändert das Dokument ``id`` als eine neue Fassung. ``check(doc)`` darf werfen (falsches Vorhaben, falsche Sprache);
 * ``said({anzahl, title})`` ist der Satz mit „Rückgängig“; ``undone()`` läuft nach dem Zurücknehmen. Wirft mit einem Satz für
 * die Person, wenn es nicht ging; gibt {id, title} oder, wenn nichts zu ändern war, null.
 */
export async function changeDocument(id, change, {summary, said, check = () => {}, empty = 'Dazu gibt es nichts mehr zu ändern.', undone = () => {}}) {
  const ui = await import('./ui.js?v=20261223v51');
  const path = `/api/document/${encodeURIComponent(id)}`;
  if (await window.documentModule?.flushDocumentForChat?.(id) === false) throw new Error('Speichere zuerst deine Änderungen im Dokument.');
  const found = await fetch(path, {credentials: 'same-origin', cache: 'no-store'});
  if (!found.ok) throw new Error('Dieses Dokument gibt es nicht mehr.');
  const doc = await found.json().catch(() => ({}));
  check(doc);
  const changed = change(String(doc.current_content ?? ''));
  if (!changed.anzahl) {
    ui.showToast(empty);
    return null;
  }
  const before = doc.version_count || 1;
  const response = await fetch(path, {method: 'PUT', credentials: 'same-origin', headers: JSON_HEADERS,
    body: JSON.stringify({content: changed.text, force_version: true, summary, expected_revision: doc.revision})});
  const saved = await response.json().catch(() => ({}));
  if (response.status === 409) throw new Error('Das Dokument hat sich inzwischen geändert. Bitte versuche es noch einmal.');
  if (!response.ok) throw failure(saved, 'Das Dokument ließ sich nicht speichern.');
  await refreshOpen(id);  // wer danach den Text liest (das Blatt „Hinweise“), liest die neue Fassung
  const title = saved.title || doc.title || 'Ohne Titel';
  ui.showUndoToast(said({anzahl: changed.anzahl, title}), async () => {
    try {
      const back = await fetch(`${path}/restore/${before}`, {method: 'POST', credentials: 'same-origin', headers: JSON_HEADERS,
        body: JSON.stringify({expected_revision: saved.revision})});
      if (back.status === 409) throw new Error('Das Dokument wurde inzwischen geändert. Rückgängig ist nicht mehr möglich.');
      if (!back.ok) throw failure(await back.json().catch(() => ({})), 'Das ging nicht zurück.');
      await refreshOpen(id);
      undone();
      ui.showToast('Rückgängig gemacht.');
    } catch (error) {
      ui.showError(error.message);
    }
  });
  return {id, title};
}
