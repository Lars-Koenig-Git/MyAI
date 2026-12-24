// Automationen: the pages to look at („Nur auf bestimmten Seiten“) in the form.
// B16: an address with a path asks with one tap whether only that page or the whole website is meant, and says in
// one line what gets checked and opened. Each chosen entry names what is really enforced.
import { siteChoice, siteLabel, siteScopeWords } from './myaiAutomationState.js?v=20261222v1';
import { node } from './myaiAutomationsBasics.js?v=20261223v51';

export function createSites(form, {field, error, changed}) {
  const siteList = form.querySelector('.myai-auto-sites');
  const scopeBox = form.querySelector('[data-site-scope]');
  const scopeLine = form.querySelector('[data-site-scope-line]');
  let sites = [];

  const typed = () => field('site').value.split(/[\s,;]+/).map(entry => entry.trim()).filter(Boolean);
  // The choice is offered for one typed address with a path; several at once are taken as typed.
  const offered = () => {
    const entries = typed();
    return entries.length === 1 ? siteChoice(entries[0]) : null;
  };
  const whole = () => form.querySelector('[name="site_scope"]:checked')?.value === 'site';

  function showScope() {
    const choice = offered();
    scopeBox.hidden = !choice;
    scopeLine.textContent = siteScopeWords(choice, whole());
  }

  function render() {
    siteList.replaceChildren(...sites.map(site => {
      const {shown, scope} = siteLabel(site);
      const item = node('li', 'myai-auto-site');
      item.append(node('span', '', shown), node('small', 'myai-auto-site-scope-word', scope));
      const remove = node('button', 'myai-auto-site-remove', '✕');
      remove.type = 'button';
      remove.setAttribute('aria-label', `${shown} entfernen`);
      remove.addEventListener('click', () => {
        sites = sites.filter(entry => entry !== site);
        render();
        changed();
      });
      item.append(remove);
      return item;
    }));
  }

  function add() {
    const input = field('site');
    const choice = offered();
    const entries = choice ? [whole() ? choice.site : choice.page] : typed();
    const bad = entries.find(entry => !/^(?:https?:\/\/)?[^\s/]+\.[^\s/]{2,}/i.test(entry));
    if (bad) {
      error.textContent = `„${bad}“ sieht nicht wie eine Webseite aus. Beispiel: heise.de`;
      return false;
    }
    for (const entry of entries) if (!sites.includes(entry) && sites.length < 10) sites.push(entry);
    input.value = '';
    resetScope();
    render();
    changed();
    return true;
  }

  function resetScope() {
    for (const radio of form.querySelectorAll('[name="site_scope"]')) radio.checked = radio.value === 'page';
    showScope();
  }

  form.querySelector('[data-site-add]').addEventListener('click', add);
  field('site').addEventListener('input', showScope);
  for (const radio of form.querySelectorAll('[name="site_scope"]')) radio.addEventListener('change', showScope);
  field('site').addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      add();
    }
  });

  return {
    items: () => sites,
    set(items) {
      sites = [...items];
      resetScope();
      render();
    },
    add,
  };
}
