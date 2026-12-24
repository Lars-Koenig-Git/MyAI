// Kontakte im Chat: a mail draft may name its recipient („Anna“). MyAI looks the name up on this device when the draft
// shows; the model never gets the address. One contact with one address is taken, everything else the person chooses.

const ADDRESS = /^[^@\s<>",;]{1,64}@[^@\s<>",;]{1,255}$/;

/** The names among a draft's recipients. */
export function draftNames(draft) {
  return (Array.isArray(draft?.to_names) ? draft.to_names : []).filter(name => typeof name === 'string' && name.trim())
    .map(name => name.trim()).slice(0, 20);
}

/** What the card says for one looked-up name. */
export function recipientText(name, found) {
  switch (found?.state) {
    case 'one': return `${found.name} <${found.address}>`;
    case 'choice': return found.changed ? `Deine Kontakte haben sich geändert. Welche Adresse für „${name}“?` : found.similar ? `Meinst du für „${name}“ …?` : `Welche Adresse für „${name}“?`;
    case 'no_address': return `Bei ${found.name} steht keine Mailadresse. Trag sie im Mailfenster ein.`;
    case 'off': return `„${name}“: MyAI darf deine Kontakte nicht nachschlagen. Trag die Adresse im Mailfenster ein.`;
    case 'none': return `„${name}“ steht nicht in deinen Kontakten. Trag die Adresse im Mailfenster ein.`;
    default: return `„${name}“ ließ sich gerade nicht nachschlagen. Trag die Adresse im Mailfenster ein.`;
  }
}

async function lookUp(name, key, fetchImpl) {
  try {
    const response = await fetchImpl('/api/myai/assistant/contacts/match', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name, key})});
    return response.ok ? await response.json() : null;
  } catch { return null; }
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

/**
 * The recipients of a draft that names people: {node, ready, addresses()}. ``node`` goes into the card, ``ready``
 * resolves once every name was looked up, ``addresses()`` are the addresses for the mail window so far, ``missing()``
 * one sentence about who still has none (or '').
 */
export function draftRecipients(draft, {isActive = () => true, onChoose = () => {}, fetchImpl = (...args) => fetch(...args)} = {}) {
  const node = element('div', '', 'myai-draft-recipients');
  const fixed = typeof draft?.to === 'string' ? draft.to.split(',').map(part => part.trim()).filter(Boolean) : [];
  const chosen = new Map();
  // Which contact a name meant when the draft was made: another one is never taken silently.
  const key = name => String(draft.to_keys?.[draft.to_names.findIndex(item => typeof item === 'string' && item.trim() === name)] || '');
  if (fixed.length) node.append(element('span', `An: ${fixed.join(', ')}`));
  const ready = Promise.all(draftNames(draft).map(async name => {
    const line = element('div', '', 'myai-draft-recipient');
    const text = element('span', `An: ${name} …`);
    line.append(text);
    node.append(line);
    const found = await lookUp(name, key(name), fetchImpl);
    if (!isActive()) return;
    const taken = found?.state === 'one' && ADDRESS.test(found.address || '');
    if (taken) chosen.set(name, found.address);
    text.textContent = (taken ? 'An: ' : '') + recipientText(name, found);
    if (found?.state !== 'choice') return;
    const group = element('div', '', 'myai-draft-choices');
    group.setAttribute('role', 'group');
    group.setAttribute('aria-label', text.textContent);
    for (const person of (Array.isArray(found.people) ? found.people : []).filter(item => ADDRESS.test(item?.address || ''))) {
      const button = element('button', '', 'myai-draft-choice');
      button.type = 'button';
      button.setAttribute('aria-pressed', 'false');
      button.append(element('strong', person.name), element('span', person.address));
      button.addEventListener('click', () => {
        chosen.set(name, person.address);
        onChoose();
        text.textContent = `An: ${recipientText(name, {state: 'one', ...person})}`;
        for (const other of group.children) other.setAttribute('aria-pressed', String(other === button));
      });
      group.append(button);
    }
    line.append(group);
    if (found.more > 0) line.append(element('small', `Es gibt ${found.more} weitere. Schreib den ganzen Namen, um sie zu finden.`));
  }));
  const addresses = () => [...new Set([...fixed, ...draftNames(draft).map(name => chosen.get(name)).filter(Boolean)])].join(', ');
  const missing = () => {
    const names = [...new Set(draftNames(draft))].filter(name => !chosen.has(name)).map(name => `„${name}“`);
    return names.length ? `${names.join(', ')} ${names.length > 1 ? 'fehlen' : 'fehlt'} noch als Empfänger.` : '';
  };
  return {node, ready, addresses, missing};
}
