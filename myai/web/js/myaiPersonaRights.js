// P1: „Was darf <Name>?“ under Gehirn → Persönlichkeit. A personality can only do less than MyAI
// (myai/persona_rights.py): the server names the areas with the same words as the general rights, the choices per
// area, what MyAI itself may not do (greyed out here) and what each personality may do now.
const API = '/api/myai/assistant/persona/rights';

export async function loadPersonaRights(fetchImpl = fetch) {
  const response = await fetchImpl(API, {cache: 'no-store'});
  if (!response.ok) throw new Error('Die Rechte der Persönlichkeiten konnten nicht geladen werden.');
  return response.json();
}

// One row per area: the stored choice ('same' = wie MyAI), the offered choices and whether MyAI itself may not.
export function rightRows(data, templateId) {
  const chosen = data?.rights?.[templateId] || {};
  return (data?.areas || []).map(item => ({
    area: item.area,
    label: item.label,
    choices: item.choices.map(value => ({value, label: data.choices?.[value] || value})),
    value: chosen[item.area] || 'same',
    myaiCannot: item.myai === 'no',
  }));
}

export function rightsSummary(data, templateId) {
  const limited = Object.keys(data?.rights?.[templateId] || {}).length;
  return limited ? `${limited} ${limited === 1 ? 'Bereich' : 'Bereiche'} eingeschränkt` : 'Wie MyAI';
}

export async function savePersonaRight(templateId, area, value, fetchImpl = fetch) {
  const response = await fetchImpl(API, {method: 'PUT', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({template_id: templateId, area, value})});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das ging gerade nicht.');
  return data.rights || {};
}

export function personaRightsDetails(template, data, status, fetchImpl = fetch) {
  const details = document.createElement('details');
  details.className = 'myai-persona-rights';
  details.dataset.templateId = template.id;
  const summary = document.createElement('summary');
  const title = document.createElement('span');
  title.textContent = `Was darf ${template.name}?`;
  const state = document.createElement('small');
  state.textContent = rightsSummary(data, template.id);
  summary.append(title, state);
  details.append(summary);
  for (const row of rightRows(data, template.id)) {
    const line = document.createElement('label');
    line.className = 'myai-rights-row myai-rights-choice';
    line.dataset.area = row.area;
    const text = document.createElement('span');
    const name = document.createElement('span');
    name.textContent = row.label;
    text.append(name);
    const select = document.createElement('select');
    select.setAttribute('aria-label', `${template.name}: ${row.label}`);
    for (const choice of row.choices) select.append(new Option(choice.label, choice.value));
    select.value = row.value;
    line.append(text, select);
    if (row.myaiCannot) {
      // What MyAI itself may not do, no personality may do either: the short sentence stands under the area.
      select.disabled = true;
      line.classList.add('myai-persona-right-off');
      const note = document.createElement('small');
      note.textContent = `MyAI selbst darf das nicht. Ändern unter ${data.where || 'Einstellungen → Protokoll und Rechte'}.`;
      text.append(note);
    }
    let saved = row.value;
    select.addEventListener('change', async () => {
      select.disabled = true;
      try {
        const rights = await savePersonaRight(template.id, row.area, select.value, fetchImpl);
        data.rights = {...data.rights, [template.id]: rights};
        saved = select.value;
        state.textContent = rightsSummary(data, template.id);
        status.textContent = `Gespeichert: ${template.name} – ${row.label}: ${select.selectedOptions[0].textContent}.`;
      } catch (error) {
        select.value = saved;
        status.textContent = error.message;
      }
      select.disabled = false;
    });
    details.append(line);
  }
  return details;
}
