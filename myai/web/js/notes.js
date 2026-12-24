/**
 * Open a to-do or note from a chat link or a search result. The to-do list itself is myaiOrganizer.js;
 * reminders come from MyAI itself (myai/reminders.py), not from this page.
 */

import uiModule from './ui.js?v=20261223v51';

// Open a task or note from a chat link or a search result: a task in To-dos, a note in its document.
async function openNote(noteId) {
  if (!noteId) return document.querySelector('[data-myai-workspace="documents"]')?.click();
  const response = await fetch(`/api/myai/documents/from-note/${encodeURIComponent(noteId)}`);
  if (!response.ok) {
    uiModule.showError?.('Eintrag konnte nicht geöffnet werden.');
    return false;
  }
  const item = await response.json();
  if (item.document_id) return window.documentModule?.loadDocument?.(item.document_id);
  if (item.task_id) return window.myaiOrganizer.openItem(item.task_id);
  return false;
}

const notesModule = { openNote };
export default notesModule;
export { openNote };
window.notesModule = notesModule;
