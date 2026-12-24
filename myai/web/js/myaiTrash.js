// Papierkorb (Laien-Klicktest C3, D7, D8): „Chat löschen“ legt den Chat sofort in den
// Papierkorb, ohne Rückfrage, und die Meldung bietet „Rückgängig“ (AGENTS „Oberfläche“ 7). Dort
// bleibt er 30 Tage; „Endgültig löschen“ im Papierkorb fragt, weil es sich nicht rückgängig machen lässt.

import uiModule from './ui.js?v=20261223v51';

async function call(url, options = {}) {
  const response = await fetch(url, { credentials: 'same-origin', ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : '';
    throw new Error(detail || 'Das hat nicht geklappt. Bitte gleich noch einmal versuchen.');
  }
  return data;
}

/** Puts one chat into the trash; throws with a German message (e.g. starred, answer running). */
export const trashChat = id => call(`/api/session/${encodeURIComponent(id)}`, { method: 'DELETE' });
export const restoreChat = id => call(`/api/myai/trash/chats/${encodeURIComponent(id)}/restore`, { method: 'POST' });

/**
 * Deletes these chats ({id, name}) into the trash and says so with „Rückgängig“. ``onChange`` runs after
 * the deletion and after the undo (reload lists). Resolves with the identifiers that went.
 */
export async function deleteChatsWithUndo(chats, { onChange = null } = {}) {
  const gone = [];
  let error = null;
  for (const chat of chats) {
    try {
      await trashChat(chat.id);
      gone.push(chat);
    } catch (problem) {
      error = error || problem;
    }
  }
  if (gone.length) {
    window.dispatchEvent(new CustomEvent('myai-chats-trashed', { detail: { ids: gone.map(chat => chat.id) } }));
    await onChange?.();
    const message = gone.length === 1 ? 'Chat gelöscht' : `${gone.length} Chats gelöscht`;
    uiModule.showUndoToast(error ? `${message}. ${error.message}` : message, async () => {
      const back = await Promise.all(gone.map(chat => restoreChat(chat.id).then(() => true, () => false)));
      const missing = back.filter(ok => !ok).length;
      await onChange?.();
      if (missing) uiModule.showError(`${missing === 1 ? 'Ein Chat ließ' : `${missing} Chats ließen`} sich nicht zurückholen.`);
      else uiModule.showToast(gone.length === 1 ? 'Der Chat ist wieder da' : 'Die Chats sind wieder da');
    });
  } else if (error) {
    uiModule.showError(error.message);
  }
  return gone.map(chat => chat.id);
}

/** The words for an item's remaining time in the trash. */
export function daysLeftText(days) {
  return days <= 1 ? 'noch 1 Tag' : `noch ${days} Tage`;
}
