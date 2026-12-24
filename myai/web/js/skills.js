// skills.js — loads the person's skills (Arbeitsweisen) and hands them to the cards in
// myaiSkillCards.js.

import { syncPrefToggle } from './memory.js?v=20261224v56';
import { initWayForm, renderSkillCards } from './myaiSkillCards.js?v=20261223v51';

const API = window.location.origin;
let skills = [];
let _loadPromise = null;

export async function loadSkills() {
  if (_loadPromise) return _loadPromise;
  _loadPromise = (async () => {
    try {
      const res = await fetch(`${API}/api/skills`);
      const data = await res.json();
      // Dedupe by name (case-insensitive): the API has occasionally returned the same skill twice.
      const _seen = new Set();
      skills = (data.skills || []).filter(sk => {
        const k = String(sk?.name || sk?.id || '').toLowerCase();
        if (!k) return true;
        if (_seen.has(k)) return false;
        _seen.add(k);
        return true;
      });
      renderSkillsList();
    } catch (e) {
      console.error('Failed to load skills:', e);
    } finally {
      _loadPromise = null;
    }
  })();
  return _loadPromise;
}

function renderSkillsList() {
  const container = document.getElementById('skills-list');
  if (!container) return;
  initWayForm(() => loadSkills());
  renderSkillCards(container, skills, { reload: () => loadSkills() });
}

// „Einstellungen für Arbeitsweisen“: switched off, the list is dimmed and says so above.
function showEnabled() {
  const on = document.getElementById('skills-enabled-header-toggle').checked;
  document.getElementById('skills-list').style.opacity = on ? '' : '0.3';
  document.getElementById('myai-ways-off').hidden = on;
}

async function loadSwitches() {
  await syncPrefToggle('skills-enabled-header-toggle', 'skills_enabled',
    'Arbeitsweisen werden genutzt', 'Arbeitsweisen sind ausgeschaltet', false);
  showEnabled();
  await syncPrefToggle('myai-skill-learning-toggle', 'myai_skill_learning',
    'Arbeitsweisen lernen eingeschaltet', 'Arbeitsweisen lernen ausgeschaltet', false);
}

export default { loadSkills };

// Load once at start so the list is ready when the tab „Läuft, wenn ich es sage“ opens, and again each time it does.
document.addEventListener('DOMContentLoaded', () => {
  if (!document.getElementById('skills-list')) return;
  const toggle = document.getElementById('skills-enabled-header-toggle');
  document.getElementById('skills-search').addEventListener('input', renderSkillsList);
  toggle.addEventListener('change', showEnabled);
  document.getElementById('myai-ways-on').addEventListener('click', () => { if (!toggle.checked) toggle.click(); });
  void loadSkills();
  void loadSwitches();
});
window.addEventListener('myai:ways-opened', () => {
  void loadSkills();
  void loadSwitches();
});
