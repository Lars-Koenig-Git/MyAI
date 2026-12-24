// „Löschen“ of a document (Laien-Klicktest D6): at once, no question. It goes into the Papierkorb
// (30 days, myai/trash.py), so the message offers „Rückgängig“ (AGENTS „Oberfläche“ 7). Both ways
// carry the document's revision: a card or tab that is out of date neither removes newer text
// nor brings back something changed since; the server says so in plain German.

import uiModule from './ui.js?v=20261223v51';

async function call(id, path, method, revision) {
  const response = await fetch(`/api/document/${encodeURIComponent(id)}/${path}`, {
    method, credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ expected_revision: revision || '' }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das hat nicht geklappt.');
  return data;
}

/** Removes one document; resolves with {revision} for „Rückgängig“, throws with a German message. */
export const removeDocument = (id, revision) => call(id, 'user-delete', 'DELETE', revision);
export const restoreDocument = (id, revision) => call(id, 'restore-removed', 'POST', revision);

/**
 * Remove ``doc`` ({id, revision, title}) and say so with „Rückgängig“. ``onRestored`` runs after the
 * undo worked (e.g. reload the list). Throws, like removeDocument, if the removal itself failed.
 */
export async function deleteDocumentWithUndo(doc, { onRestored = null } = {}) {
  const removed = await removeDocument(doc.id, doc.revision);
  const title = (doc.title || '').trim() || 'Dokument';
  uiModule.showUndoToast(`„${title}“ gelöscht`, async () => {
    try {
      await restoreDocument(doc.id, removed.revision);
      uiModule.showToast(`„${title}“ ist wieder da`);
      await onRestored?.();
    } catch (error) {
      uiModule.showError(error.message);
    }
  });
  return removed;
}
