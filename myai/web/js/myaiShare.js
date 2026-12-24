// „Teilen → MyAI“ (Kamera 1): what was shared, in a few words, and the choice where it goes.
// The Android shell hands the share to myaiAssistant.js (window.__myaiReceiveShare), which asks here.

export function sharedSummary(files, text) {
  const count = (number, one, many) => `${number} ${number === 1 ? one : many}`;
  const pictures = files.filter(file => String(file.type).startsWith('image/')).length;
  const pdfs = files.filter(file => file.type === 'application/pdf').length;
  const parts = [];
  if (pictures) parts.push(count(pictures, 'Foto', 'Fotos'));
  if (pdfs) parts.push(count(pdfs, 'PDF', 'PDFs'));
  if (text) parts.push(/^https?:\/\/\S+$/.test(text.trim()) ? 'Link' : 'Text');
  return parts.length > 1 ? `${parts.slice(0, -1).join(', ')} und ${parts.at(-1)}` : parts[0] || '';
}

// A shared file's name as shown: no folders, no control or invisible format characters (a writing-
// direction override like U+202E would make "gpj.exe" read as "exe.jpg"). Android already cleans it.
export function plainSharedName(name, index) {
  const plain = String(name || '').split(/[\\/]/).pop().replace(/[\p{Cc}\p{Cf}]/gu, '').trim().slice(0, 120);
  return plain || `Geteilt ${index + 1}`;
}

/** last: the chat last seen, or null; documents: the shared files can be kept in Dokumente. */
export function chooseShareTarget(summary, last, documents) {
  return new Promise(resolve => {
    const choice = document.createElement('dialog');
    choice.className = 'myai-choice-sheet myai-share-choice';
    choice.setAttribute('aria-labelledby', 'myai-share-what');
    const what = document.createElement('p');
    what.id = 'myai-share-what';
    what.textContent = `Geteilt: ${summary}`;
    const button = (target, text) => {
      const node = document.createElement('button');
      node.type = 'button';
      node.dataset.shareTarget = target;
      node.textContent = text;
      return node;
    };
    const buttons = [button('new', 'Neuer Chat')];
    if (last) buttons.unshift(button('last', last.name ? `In „${last.name}“` : 'In den letzten Chat'));
    if (documents) buttons.push(button('documents', 'In Dokumente'));
    choice.append(what, ...buttons);
    let target = null;
    choice.addEventListener('click', event => {
      const button = event.target.closest('[data-share-target]');
      if (button) { target = button.dataset.shareTarget; choice.close(); }
    });
    choice.addEventListener('close', () => { choice.remove(); resolve(target); });
    document.body.append(choice);
    choice.showModal();
    buttons[0].focus();
  });
}
