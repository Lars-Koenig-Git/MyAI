// How the chat shows a planned request of an automation (Funktionsprüfung 3.12.). The person reads the
// result, not the instruction MyAI gave itself: a note „Die Automation „Titel“ hat diesen Chat gestartet.“ with the
// instruction folded under „Auftrag anzeigen“. Pure and without imports, so it runs in the unit tests too.

export function plannedRequestParts(text) {
  const match = typeof text === 'string'
    && /^Geplanter Auftrag „([^\n]{1,300}?)“ \(automatisch gestartet\):\n([\s\S]*)$/u.exec(text);
  return match ? {title: match[1], task: match[2].trim()} : null;
}

// AU2: the person did not write this; it is a note from MyAI, not a „Du“ bubble.
export function foldPlannedRequest(wrap, text) {
  const parts = plannedRequestParts(text);
  const body = wrap?.querySelector?.('.body');
  if (!parts || !body) return;
  wrap.classList?.add('myai-planned-note');
  const role = wrap.querySelector('.role');
  if (role) role.textContent = 'MyAI';
  const head = document.createElement('p');
  head.textContent = `Die Automation „${parts.title}“ hat diesen Chat gestartet.`;
  const details = document.createElement('details');
  details.className = 'myai-auto-request';
  const summary = document.createElement('summary');
  summary.textContent = 'Auftrag anzeigen';
  const task = document.createElement('p');
  task.style.whiteSpace = 'pre-wrap';
  task.textContent = parts.task;
  details.append(summary, task);
  body.replaceChildren(head, details);
}
