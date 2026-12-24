// Automationen: the frame of a card in the list: heading with details, the state switch, short notes, the „⋯“ menu.
import { about } from './myaiCosts.js?v=20261223v51';
import { registerMenuDismiss } from './escMenuStack.js?v=20261223v51';
import { node } from './myaiAutomationsBasics.js?v=20261223v51';
import { historyLine } from './myaiAutomationState.js?v=20261222v1';
import { checkRows } from './myaiAutomationsPlan.js?v=20261223v51';

export function button(label, className, action) {
  const element = node('button', className, label);
  element.type = 'button';
  element.addEventListener('click', async () => {
    element.disabled = true;
    await action();
    element.disabled = false;
  });
  return element;
}

export const details = entry => entry.querySelector('.myai-auto-info');
// The month's cost in a few words for the card's one line; the full sentence stands in the details.
export function costWord(cost) {
  const usd = Number(cost?.usd);
  return cost?.answers > 0 && usd > 0 ? `diesen Monat ${about(usd)}` : '';
}

export function stateText(entry, text) {
  entry.querySelector('.myai-auto-head').append(node('span', 'myai-auto-state myai-auto-state-done', text));
  entry.classList.add('is-paused');
}

// A short word on the card after switching or changing it; it goes after a few seconds. undo: takes the change back.
export function flash(entry, text, undo = null) {
  const line = node('p', 'myai-auto-flash', text);
  if (undo) line.append(' ', button('Rückgängig', 'myai-auto-link', undo));
  line.setAttribute('role', 'status');
  entry.querySelector('.myai-auto-head').after(line);
  setTimeout(() => line.remove(), undo ? 12000 : 6000);
}

// What „Prüfen (ohne zu starten)“ found: ready or what is missing, then what would happen. answer: from the server.
export function checkResult(answer) {
  const box = node('div', 'myai-auto-check-result');
  if (!answer.ok) {
    box.append(node('p', 'myai-auto-error', answer.message));
    return box;
  }
  const {problems} = answer.result;
  const head = !problems.length ? 'Alles bereit.' : problems.some(problem => problem.blocks) ? 'So klappt es noch nicht:' : 'Läuft, aber nicht ganz:';
  box.append(node('p', problems.length ? 'myai-auto-check-head is-look' : 'myai-auto-check-head', head));
  for (const problem of problems) box.append(node('p', 'myai-auto-lack', problem.text));
  const rows = node('dl', 'myai-auto-check-rows');
  for (const [label, text] of checkRows(answer.result)) rows.append(node('dt', '', label), node('dd', '', text));
  box.append(rows, node('p', 'small myai-auto-hint', 'Nur geprüft: nichts gestartet, nichts gespeichert, keine Kosten.'));
  return box;
}

// „Verlauf“: what the last runs brought, folded; read when it is opened and again when the list renders anew.
const SHOWN_RUNS = 8;
export function historyPart({open, zone, read, toggled}) {
  const box = node('details', 'myai-auto-history');
  const list = node('div');
  list.setAttribute('role', 'status');
  box.append(node('summary', '', 'Verlauf'), list);
  function draw(runs) {
    if (!runs) return list.replaceChildren(node('p', 'myai-auto-error', 'Der Verlauf ließ sich nicht laden.'));
    if (!runs.length) return list.replaceChildren(node('p', 'small myai-auto-hint', 'Noch nicht gelaufen.'));
    const rows = node('ol', 'myai-auto-runs');
    let earlier = false;
    for (const run of runs) {
      if (!run.current && !earlier) {
        earlier = true;
        if (run !== runs[0]) rows.append(node('li', 'myai-auto-runs-before', 'Vor deiner letzten Änderung'));
      }
      const {when, word, why, tone} = historyLine(run, zone);
      const row = node('li', tone ? `myai-auto-run is-${tone}` : 'myai-auto-run');
      const text = node('span');
      text.append(node('strong', '', word), why ? ` · ${why}` : '');
      row.append(node('time', '', when), text);
      rows.append(row);
    }
    const rest = [...rows.children].slice(SHOWN_RUNS);
    for (const row of rest) row.hidden = true;
    list.replaceChildren(rows);
    if (!rest.length) return undefined;
    const more = button('Ältere zeigen', 'myai-auto-link', async () => {
      for (const row of rest) row.hidden = false;
      more.remove();
    });
    return list.append(more);
  }
  const look = async () => draw(await read());
  box.open = open;
  if (open) void look();
  box.querySelector('summary').addEventListener('click', () => {
    toggled(!box.open);
    if (!box.open) void look();
  });
  return box;
}

export function createCards({panel, state}) {
  // Overview first: a card shows its name, one line and its switch; the details open with a click on the name
  // and stay open while the list renders anew.
  const expanded = new Set();
  function card(icon, title, whenText, key) {
    const entry = node('li', 'myai-auto-card');
    const head = node('div', 'myai-auto-head');
    const symbol = node('span', 'myai-auto-icon', icon);
    symbol.setAttribute('aria-hidden', 'true');
    const heading = node('button', 'myai-auto-heading myai-auto-toggle');
    heading.type = 'button';
    heading.append(node('strong', 'myai-schedule-title', title), node('span', 'myai-auto-when', whenText));
    const info = node('div', 'myai-auto-info');
    const show = open => {
      info.hidden = !open;
      heading.setAttribute('aria-expanded', String(open));
      heading.title = open ? 'Weniger zeigen' : 'Mehr zeigen';
      if (open) expanded.add(key); else expanded.delete(key);
    };
    show(expanded.has(key));
    heading.addEventListener('click', () => show(info.hidden));
    head.append(symbol, heading);
    entry.append(head, info);
    return entry;
  }

  // AU4/AU5: the state as a switch on each card („Läuft“ / „Angehalten“); with „Alle anhalten“ everything shows
  // „Angehalten“ and its own switch waits until „Alle fortsetzen“.
  // „Wartet“: switched on, but held back by something the card names (e.g. MyAI may not read mail).
  function stateSwitch(entry, title, on, change, {waiting = false} = {}) {
    const label = node('label', 'myai-auto-switch');
    const box = node('input', 'myai-schedule-toggle');
    box.type = 'checkbox';
    box.setAttribute('role', 'switch');
    box.checked = on && !state.allPaused && !state.pauseUnknown;
    box.disabled = state.allPaused || state.pauseUnknown;
    box.setAttribute('aria-label', `„${title}“ läuft`);
    const runs = on && !state.allPaused && !state.pauseUnknown;
    // Without knowing whether all is paused, the card does not claim to run (nor to be paused).
    const text = node('span', 'myai-auto-state', state.pauseUnknown ? 'Unklar' : runs && waiting ? 'Wartet' : runs ? 'Läuft' : 'Angehalten');
    text.classList.toggle('is-waiting', runs && waiting);
    label.append(box, text);
    entry.classList.toggle('is-paused', !runs || waiting);
    box.addEventListener('change', async () => {
      box.disabled = true;
      await change(box.checked);
    });
    entry.querySelector('.myai-auto-head').append(label);
    return box;
  }

  let openMenu = null;
  function closeMenu({focus = false} = {}) {
    if (!openMenu) return;
    const {menu, toggle, unregister} = openMenu;
    unregister();
    menu.hidden = true;
    toggle.setAttribute('aria-expanded', 'false');
    openMenu = null;
    if (focus) toggle.focus();
  }
  panel.ownerDocument.addEventListener('pointerdown', event => {
    if (openMenu && !openMenu.wrap.contains(event.target)) closeMenu();
  });

  // AU5: what is not needed every time sits under „⋯“ (Bearbeiten, Chat öffnen, Löschen …).
  function moreMenu(title, entries) {
    const wrap = node('div', 'myai-auto-more-wrap');
    const toggle = node('button', 'myai-auto-more-button', '⋯');
    toggle.type = 'button';
    toggle.setAttribute('aria-label', `Weitere Möglichkeiten für „${title}“`);
    toggle.setAttribute('aria-haspopup', 'menu');
    toggle.setAttribute('aria-expanded', 'false');
    const menu = node('div', 'myai-auto-menu');
    menu.setAttribute('role', 'menu');
    menu.hidden = true;
    for (const [label, className, action] of entries) {
      const item = button(label, className, async () => { closeMenu(); await action(); });
      item.setAttribute('role', 'menuitem');
      menu.append(item);
    }
    toggle.addEventListener('click', () => {
      const show = menu.hidden;
      closeMenu();
      if (!show) return;
      menu.hidden = false;
      toggle.setAttribute('aria-expanded', 'true');
      // Escape closes only an open „⋯“ menu, wherever the focus is, not Automationen (the app's Escape order).
      openMenu = {menu, toggle, wrap, unregister: registerMenuDismiss(() => closeMenu({focus: true}))};
      menu.querySelector('button')?.focus();
    });
    menu.addEventListener('keydown', event => {
      if (event.key !== 'Escape') return;
      // Escape closes only the menu, not Automationen.
      event.preventDefault();
      event.stopPropagation();
      closeMenu({focus: true});
    });
    wrap.append(toggle, menu);
    return wrap;
  }

  return {
    card,
    stateSwitch,
    moreMenu,
    closeMenu,
    // The „⋯“ menu opened while the list was loading: its card, so the fresh card can open it again.
    openedCard: () => openMenu?.wrap.closest('li'),
  };
}
