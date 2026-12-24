// Seite des Beispielpakets (nur Tests). Alles läuft über die Gastgeber-Schnittstelle von MyAI (myaiExtensions.js):
// Befehle über den geprüften Befehlsweg, Kacheln auf der Pinnwand von MyAI, Reiter und Bereich von MyAI.

function text(tag, value, className = '') {
  const node = document.createElement(tag);
  node.textContent = value;
  if (className) node.className = className;
  return node;
}

function button(label, action) {
  const node = text('button', label, 'myai-project-btn');
  node.type = 'button';
  node.addEventListener('click', async () => {
    node.disabled = true;
    try { await action(); } finally { node.disabled = false; }
  });
  return node;
}

const history = stand => (stand.mal ? `${stand.mal}-mal gezählt, zuletzt um ${stand.zuletzt}` : 'Noch nichts gezählt.');

export default function start(host) {
  const count = async run => {
    await run('zaehlen', {schritt: 1});
    host.notify('Eine Idee dazugezählt.');
  };
  host.tile('zaehler', async ({element, run}) => {
    const stand = await run('stand', {});
    element.replaceChildren(text('p', String(stand.zaehler), 'myai-board-empty is-value'), button('Idee zählen', () => count(run)));
  });
  host.tile('verlauf', async ({element, run}) => {
    element.replaceChildren(text('p', history(await run('stand', {})), 'myai-board-empty'));
  });
  // Mehrfach erlaubt: jede Kachel bekommt ihre eigene Kennung (tile) und zeigt ihren eigenen Zettel.
  host.tile('zettel', async ({element, run, tile, stand}) => {
    const {text: written, stand: when} = await run('zettel', {kachel: tile});
    if (when) stand(when);
    const shown = text('p', written || 'Noch leer.', 'myai-board-empty');
    shown.dataset.ideenZettel = tile;
    const write = button('Beschreiben', async () => {
      const wanted = await host.prompt('Was steht auf dem Zettel?', {title: 'Ideenzettel', defaultValue: written, maxLength: 200});
      if (wanted === null || wanted === undefined) return;
      await run('zettel-schreiben', {kachel: tile, text: String(wanted).trim()});
    });
    write.dataset.ideenSchreiben = tile;
    element.replaceChildren(shown, write);
  });
  host.view(async ({element, run}) => {
    const stand = await run('stand', {});
    element.replaceChildren(text('p', `${stand.zaehler} Ideen · ${history(stand)}`), button('Idee zählen', () => count(run)));
  });
  // The area lists the Vorhaben of this package only; MyAI keeps them as projects (board, tabs, chats).
  host.area(async ({element}) => {
    const list = await host.projects();
    const name = document.createElement('input');
    name.type = 'text';
    name.maxLength = 120;
    name.placeholder = 'Name des Vorhabens';
    name.setAttribute('aria-label', 'Name des Vorhabens');
    name.className = 'myai-ideen-name';
    const add = button('Neues Vorhaben', async () => {
      const wanted = name.value.trim();
      if (!wanted) { name.focus(); return; }
      try {
        await host.addProject(wanted);
        host.notify(`„${wanted}“ angelegt.`);
      } catch (error) { host.notify(error.message); }
    });
    add.dataset.ideenAdd = '';
    const form = document.createElement('div');
    form.className = 'myai-ideen-new';
    // Field and button side by side, wrapping on a narrow phone.
    Object.assign(form.style, {display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', width: '100%'});
    Object.assign(name.style, {flex: '1 1 12rem', minWidth: '0'});
    form.append(name, add);
    const rows = list.map(project => {
      const row = document.createElement('div');
      row.className = 'myai-ideen-row';
      Object.assign(row.style, {display: 'flex', gap: '8px', alignItems: 'center'});
      row.dataset.ideenProject = project.id;
      const open = button(project.name, () => host.openProject(project.id));
      open.dataset.ideenOpen = '';
      const remove = button('Löschen', async () => host.removeProject(project));
      remove.dataset.ideenRemove = '';
      remove.setAttribute('aria-label', `${project.name} löschen`);
      row.append(open, remove);
      return row;
    });
    element.replaceChildren(form, ...(rows.length ? rows : [text('p', 'Noch kein Vorhaben. Lege oben eines an.')]));
  });
}
