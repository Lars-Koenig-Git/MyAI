import { getWebEnabled, setWebEnabled } from './myaiWebToggle.js?v=20261205v1';
import { KEYS } from './storage.js?v=20261205v1';
// Connect the existing composer and message renderer to the restricted assistant.
import { CHATS_CHANGED, TOO_MANY, openChats } from './myaiOpenChats.js?v=20261210v1';
import { ChatRun, openAnswer } from './myaiChatRun.js?v=20261221v3';
import { createLiveTurn } from './myaiLiveTurn.js?v=20261224v56';
import { PROJECT_TOOL, liveLine } from './myaiProjectSteps.js?v=20261223v51';
import { addMessage, hideWelcomeScreen, removeAskUserCards, setAskUserHandler, showWelcomeScreen } from './chatRenderer.js?v=20261224v56';
import { getMyAIProfile, openProviderSetup } from './myaiProviderSetup.js?v=20261223v52';
import { initMyaiVoice, playWorkingCue, SEND_PAUSE_MS } from './myaiVoice.js?v=20261222v13';
import * as personas from './presets.js?v=20261223v51';
import * as files from './fileHandler.js?v=20261223v51';
import { initSearchSettings } from './myaiSearchSettings.js?v=20261223v52';
import { initModelRoles } from './myaiModelRoles.js?v=20261223v51';
import { initMyaiAwayNotices } from './myaiAwayNotices.js?v=20261223v51';
import { initMyaiReminders } from './myaiReminders.js?v=20261223v51';
import { initMyaiProtocol } from './myaiProtocol.js?v=20261223v51';
import { initMyaiSchedules, mountAutomationFeedback, takeMailReturn as takeAutomationReturn } from './myaiAutomations.js?v=20261224v56';
import { foldPlannedRequest } from './myaiPlannedRequest.js?v=20261221v1';
import { initMyaiBackup } from './myaiBackup.js?v=20261223v52';
import { initMyaiCosts } from './myaiCosts.js?v=20261223v51';
import { hasAccountDevices, initMyaiDevicePreview, missingKeyHint } from './myaiDevicePreview.js?v=20261223v51';
import { initMyaiAccountDevices, initMyaiJoinQuestion } from './myaiAccountDevices.js?v=20261223v51';
import { modelDisplayName, personaModelChoices } from './myaiModelName.js?v=20261210v11';
import { compactionNotice, initMyaiContext } from './myaiContextUsage.js?v=20261210v11';
import { thinking } from './myaiThinking.js?v=20261210v10';
import { initAgentWork } from './myaiAgentWork.js?v=20261222v33';
import { createMailWindow } from './myaiMailWindow.js?v=20261223v51';
import { mountMailCards } from './myaiChatMailCards.js?v=20261206v1';
import { uploadImage } from './myaiDocumentImages.js?v=20261205v1';
import { mountCharts, documentCharts } from './myaiChatCharts.js?v=20261212v2';
import { mountTodoCards } from './myaiChatTodoCards.js?v=20261222v20';
import { mountMiniMail } from './myaiMiniMail.js?v=20261206v1';
import { mountChangeUndo, mountConfirmations, openOffers as openCardOffers, showWaitingQuestions, spokenOffers as cardOffers } from './myaiChatConfirmations.js?v=20261223v51';
import { mountCalendarCards } from './myaiChatCalendarCards.js?v=20261223v51';
import { mountFileCards } from './myaiChatFiles.js?v=20261223v51';
import { mountLiteratureCards } from './myaiChatLiteratureCards.js?v=20261207v2';
import { literatureCollector } from './myaiChatLiteratureCollect.js?v=20261223v51';
import { isLiteratureReport, literatureCard, mountLiteratureReview, openLiteratureQuestion, refreshLiteraturePlans } from './myaiChatLiteratureReview.js?v=20261223v51';
import { mailDrafts, mountMailDrafts } from './myaiChatMailDraft.js?v=20261210v11';
import { HEADING as PHOTO_HEADING, mountPhotoCards, savePhotoSearch, savedSearch } from './myaiChatPhotos.js?v=20261224v56';
// Same address as everywhere else (no ?v=): one module, one list of started package pages.
import { mountPackageViewCards } from './myaiExtensions.js';
import { mountTableCards } from './myaiTables.js?v=20261224v56';
import { MAX_QUESTION_CHARS, perspectivesReady, showPerspectives } from './myaiPerspectives.js?v=20261223v51';
import { assistantName, loadAssistantName, onAssistantName, saveAssistantName } from './myaiName.js?v=20261223v51';
import { initMyaiDataClear, initMyaiDeviceWipe } from './myaiDataClear.js?v=20261223v51';
import { initLibraryPlace } from './myaiLibraryPlace.js?v=20261224v56';
import { initMyaiDeveloper } from './myaiDeveloper.js?v=20261223v51';
import { initConnections } from './myaiConnections.js?v=20261223v52';
import { handleServiceReturn, initServices } from './myaiServices.js?v=20261223v52';
import { initChatDocuments } from './myaiChatDocuments.js?v=20261223v51';
import { chooseShareTarget, plainSharedName, sharedSummary } from './myaiShare.js?v=20261223v51';
import { initComposerDrafts } from './myaiComposerDrafts.js?v=20261210v9';
import { close as closeSettings, open as openSettingsTab } from './settings.js?v=20261223v51';
import { mountSelfReport, showAccess } from './myaiSelfReport.js?v=20261223v51';
import { loadSavedTheme, mountThemeCards, mountThemeSettings } from './myaiThemeWish.js?v=20261222v4';
import { mountCodingProposal } from './myaiCodingCard.js?v=20261222v11';
import { allowMailSend, canRenewMailSend, connectMailbox, openCalendarConnectionSettings, openMailConnectionSettings,
  openManagedMailSource, renewMailSend } from './myaiWorkspaceOnboarding.js?v=20261224v56';
import { fetchAssistantHistory } from './sessions.js?v=20261224v56';
import { connectChatVersions, limitVersionActions, mountVersionNav } from './myaiChatVersions.js?v=20261223v51';
import { answerTitle, composeQuote, initQuoteAsk, splitQuote } from './myaiChatQuote.js?v=20261210v1';
import { KEY_REFUSED, initChatCommands, slashKey } from './myaiChatCommands.js?v=20261224v56';
import uiModule from './ui.js?v=20261223v51';
document.body.dataset.myaiRuntime = 'local-assistant';

const input = document.querySelector('#message');
const sendButton = document.querySelector('.send-btn');
window._updateSendBtnIcon?.();
let searchSettingsRevision = 0;
let searchKeySaved = 'Suchschlüssel gespeichert. Du kannst die Frage erneut senden.';
const openSearchSettings = initSearchSettings(document.querySelector('[data-settings-panel="search"]'), source => {
  searchKeySaved = source === 'shared' ? 'Suchdienst freigegeben. Du kannst die Frage erneut senden.'
    : source === 'brave' || source === 'tavily' ? 'Suchschlüssel gespeichert. Du kannst die Frage erneut senden.'
    : 'Websuche eingerichtet. Du kannst die Frage erneut senden.';
  searchSettingsRevision++;
  if (status.contains(searchSetupButton)) status.textContent = searchKeySaved;
});
const settingsData = document.querySelector('#myai-settings-data-actions');
initModelRoles(document.querySelector('#myai-settings-models'));
const reminders = initMyaiReminders(document.querySelector('#myai-settings-reminders'), {name: assistantName});
initMyaiAwayNotices(document.querySelector('#myai-settings-away'));
onAssistantName(() => reminders?.rename?.());
initMyaiProtocol(document.querySelector('[data-settings-panel="protocol"]'));
// Hinweis aufs Handy: a tapped Android notice opens MyAI with ?myai_open=<place>; the place opens as from
// its automation card. A chat opens as the restored chat of this tab; a reminder opens the calendar or the to-dos.
// B23: a desktop notice of an automation opens its card (automation-<id>).
const NOTICE_PLACE = /^(?:(?:chat|document|automation)-[A-Za-z0-9_-]{1,100}|briefing|calendar|tasks)$/;
const noticePlace = (() => {
  const params = new URLSearchParams(window.location.search);
  if (!params.has('myai_open')) return '';
  const place = params.get('myai_open') || '';
  params.delete('myai_open');
  // Older Android WebViews have no URLSearchParams.size.
  const rest = params.toString();
  window.history.replaceState(null, '', window.location.pathname + (rest ? `?${rest}` : '') + window.location.hash);
  return NOTICE_PLACE.test(place) ? place : '';
})();
if (noticePlace.startsWith('chat-')) sessionStorage.setItem('myai-assistant-session', noticePlace.slice('chat-'.length));
const openAutomationDocument = async id => {
  window.myaiAutomationsArea?.close();
  await window.documentModule?.loadDocument(id, {isCurrent: () => true});
};
const automations = initMyaiSchedules(document.querySelector('#myai-schedules'), {
  briefing: document.querySelector('#myai-demo-briefing-card'),
  openChat: async id => {
    window.myaiAutomationsArea?.close();
    // AU7: an open area (e.g. Mail) would stay in front; the chat comes forward first.
    document.querySelector('#myai-primary-nav [data-myai-workspace="chat"]')?.click();
    await loadSession(id);
    // ST3: an automation starts its chat on its own; the list learns it here, so head and list say its name.
    if (!window.sessionModule?.getSessions?.()?.some(chat => String(chat.id) === String(id))) await window.sessionModule?.loadSessions?.();
  },
  // U3b: an automation that keeps a document up to date opens it like any document.
  openDocument: openAutomationDocument,
  openBriefing: () => {
    const card = document.querySelector('#myai-demo-briefing-card');
    if (!card) return;
    card.open = true;
    const plan = card.querySelector('#myai-demo-schedule-details');
    if (plan) plan.open = true;
    card.scrollIntoView?.({block: 'nearest'});
    card.querySelector('#myai-demo-schedule-enabled')?.focus();
  },
  // Mail rules belong to a mailbox: they open in Mail next to its messages.
  openMailRules: () => {
    window.myaiAutomationsArea?.close();
    document.querySelector('#myai-primary-nav [data-myai-workspace="mail"]')?.click();
    const rules = document.querySelector('#email-lib-modal [data-mail-workflows]');
    if (rules) rules.open = true;
  },
  // AB1: an automation for mail without a mailbox: Mail with the account window; afterwards back (below).
  connectMail: () => {
    window.myaiAutomationsArea?.close();
    connectMailbox();
  },
});
// AB1: once the mailbox is connected (or sending allowed), Automationen opens again at the template it came from.
window.addEventListener('myai:mail-connected', () => {
  const key = takeAutomationReturn();
  if (key) window.dispatchEvent(new CustomEvent('myai:plan-template', {detail: {key}}));
});
// Automationen has two tabs: 'self' („Läuft von allein“) and 'say' („Läuft, wenn ich es sage“, the Arbeitsweisen).
function openAutomations(tab) {
  if (!window.myaiAutomationsArea?.isOpen()) document.querySelector('.myai-primary-nav [data-myai-workspace="automations"]')?.click();
  window.myaiAutomationsArea?.showTab(tab);
}
window.addEventListener('myai:open-automations', ({detail}) => openAutomations(detail?.tab));
function openPersonas(detail) {
  window.dispatchEvent(new CustomEvent('myai:open-personas', {detail}));
}
// A6: a published skill ("Arbeitsweise") runs on request (into the composer) or as an automation.
const skillLabel = value => (typeof value === 'string' ? value.replace(/[„“"\n]/g, '').trim() : '');
// AW1: „Ausführen“ starts a new chat and sends at once; it never writes into a chat that happens to be open.
window.addEventListener('myai:run-skill', ({detail}) => {
  const name = skillLabel(detail?.name);
  if (!name) return;
  window.myaiAutomationsArea?.close();
  document.querySelector('#myai-primary-nav [data-myai-workspace="chat"]')?.click();
  startNewChat(null, {apart: true});
  input.value = `Führe die Arbeitsweise „${name}“ aus.`;
  input.dispatchEvent(new Event('input', {bubbles: true}));
  void send();
});
// Ideen zum Antippen (start page): an automation card opens the assistant at its template.
window.addEventListener('myai:plan-template', async ({detail}) => {
  if (!automations || typeof detail?.key !== 'string') return;
  openAutomations('self');
  await automations.planTemplate(detail.key);
});
// B20: „Auf Änderungen achten“ at a document or a project (their ⋯ menus): Automationen opens with the form filled in.
window.addEventListener('myai:watch-item', async ({detail}) => {
  if (!automations) return;
  openAutomations('self');
  await automations.watchItem(detail);
});
// A card whose function is not set up yet leads to the one missing step.
window.addEventListener('myai:start-setup', ({detail}) => {
  if (detail?.need === 'mailbox') openMailConnectionSettings();
  else if (detail?.need === 'mail_read' || detail?.need === 'web') openSettingsTab('protocol');
});
// „Was MyAI darf“ (Einstellungen → Protokoll und Rechte, or the start card without a chat model): the same card as in the chat.
window.addEventListener('myai:show-access', () => {
  const modal = document.querySelector('#myai-access-modal');
  if (!modal) return;
  modal.classList.remove('hidden');
  modal.querySelector('.close-btn')?.focus();
  void showAccess(modal.querySelector('#myai-access-body'), {title: modal.querySelector('#myai-access-title'),
    openSettings: tab => { modal.classList.add('hidden'); openSettingsTab(tab); }});
});
window.addEventListener('myai:plan-skill', async ({detail}) => {
  const name = skillLabel(detail?.name);
  if (!name || !automations) return;
  openAutomations('self');
  await automations.planSkill(name, skillLabel(detail?.title));
});
// Verbindungen: the services a person connects with one button; their sign-in page leads back here.
const connectionsPanel = document.querySelector('[data-settings-panel="connections"]');
initServices(connectionsPanel, {confirm: (...args) => uiModule.styledConfirm(...args), toast: text => uiModule.showToast(text)});
window.addEventListener('myai:open-connections', () => openSettingsTab('connections'));
handleServiceReturn(openSettingsTab, text => uiModule.showToast(text));
// P1: which model each own personality answers with.
void loadPersonaModels();
window.addEventListener('myai:persona-models-changed', () => void loadPersonaModels());
// PE4: „Antwortet mit“ (Gehirn → Persönlichkeit, myaiPersonas.js).
window.addEventListener('myai:persona-form', ({detail}) => {
  const row = document.querySelector('#myai-persona-model-row');
  const select = document.querySelector('#myai-persona-model');
  const stored = personaModels[detail?.templateId] || '';
  select.replaceChildren(...personaModelChoices(available, stored).map(choice => {
    const option = new Option(choice.label, choice.value);
    if (choice.title) option.title = choice.title;
    return option;
  }));
  select.value = stored;
  // W1: only a really changed choice is stored; an untouched one never overwrites the saved model.
  select.dataset.stored = select.value;
  row.hidden = available.filter(item => item.chat_ready).length < 2 && !stored;
});
// Saved keys stay visible as connected; U6: a provider set up on a paired device arrives without its key, say how to bring it over.
{
  const list = document.querySelector('#myai-settings-key-status');
  let keyStatusRequest = 0;
  async function renderKeyStatus() {
    if (!list) return;
    const request = ++keyStatusRequest;
    const [providers, keys, accountDevices] = await Promise.all([
      fetch('/api/myai/assistant/providers').then(r => (r.ok ? r.json() : {})).catch(() => ({})),
      fetch('/api/myai/assistant/devices/preview/paired/keys').then(r => (r.ok ? r.json() : {})).catch(() => ({})),
      hasAccountDevices(),
    ]);
    const records = providers.providers || [];
    const item = (textContent, className = '') => Object.assign(document.createElement('li'), {textContent, className});
    const lines = records.filter(record => record.key_configured && !record.text_only)
      .map(record => item(`${record.label} ist verbunden, der Schlüssel ist gespeichert.`,
        'myai-key-connected'));
    lines.push(...records.filter(record => record.key_missing).map(record => item(missingKeyHint(record.label, accountDevices))));
    const arrived = (keys.received || []).find(entry => entry.stored);
    if (arrived) lines.push(item(`${arrived.summary}.`));
    if (request === keyStatusRequest) list.replaceChildren(...lines);  // only the latest answer, never a stale one
  }
  document.querySelector('#settings-modal [data-settings-tab="ai"]')?.addEventListener('click', () => void renderKeyStatus());
  document.querySelector('#user-bar-settings')?.addEventListener('click', () => void renderKeyStatus());
  window.addEventListener('myai:model-configuration-changed', () => void renderKeyStatus());
  void renderKeyStatus();
}
// Beide Ansichten speichern denselben Namen und zeigen ihn nach dem Speichern sofort an.
{
  const forms = [...document.querySelectorAll('[data-assistant-name-form]')].map(form => ({
    form, input: form.querySelector('input'), save: form.querySelector('button'), status: form.nextElementSibling,
  }));
  function busy(value) {
    for (const {input, save} of forms) {
      input.readOnly = value;
      save.disabled = value;
    }
  }
  function fill(name) {
    for (const {input} of forms) input.value = name;
  }
  onAssistantName(fill);
  busy(true);
  void loadAssistantName().then(fill).finally(() => busy(false));
  for (const {form, input, save, status} of forms) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (save.disabled) return;
      for (const entry of forms) entry.status.textContent = '';
      busy(true);
      try {
        const name = await saveAssistantName(input.value);
        status.textContent = `Gespeichert. Deine KI heißt jetzt ${name}.`;
      } catch (error) {
        status.textContent = error.message;
      } finally {
        busy(false);
      }
    });
  }
}
initMyaiBackup(settingsData);
// B2: clear an area through MyAI's own delete path; developer status.
initMyaiDataClear(settingsData?.closest('.admin-card'));
void initMyaiDeviceWipe(document.querySelector('[data-settings-panel="data"]'));
// Ablage: where the person's files lie (Einstellungen → Daten → „Deine Dateien“, the line at the first start).
initLibraryPlace(document.querySelector('[data-settings-panel="data"]'));
initMyaiDeveloper(document.querySelector('[data-settings-panel="developer"]'));
// U7: adding a device is signing in there; the manual pairing is for developers.
initMyaiAccountDevices(settingsData);
initMyaiJoinQuestion();
initMyaiDevicePreview(document.querySelector('#myai-developer-devices'));
for (const id of ['myai-backup-open', 'myai-device-preview-open', 'myai-account-devices-open']) {
  document.getElementById(id)?.addEventListener('click', () => closeSettings({immediate:true}), {capture:true});
}
for (const [selector, action] of [
  ['#myai-settings-provider-open', openProviderSetup],
  ['#myai-settings-personas-open', () => openPersonas()],
  ['#myai-settings-mail-open', openMailConnectionSettings],
  ['#myai-settings-calendar-open', openCalendarConnectionSettings],
]) {
  document.querySelector(selector)?.addEventListener('click', () => {
    closeSettings({immediate:true});
    action();
  });
}
// N1 e: Einstellungen → Verbindungen leads each service to the place that already sets it up.
initConnections(document.querySelector('[data-settings-panel="connections"]'), {
  mail: () => { closeSettings({immediate:true}); openMailConnectionSettings(); },
  calendar: () => { closeSettings({immediate:true}); openCalendarConnectionSettings(); },
  drive: () => document.querySelector('#myai-backup-open')?.click(),
  search: () => openSearchSettings?.(),
  literature: () => openSearchSettings?.('literature'),
});
// Das Aussehen: einmal beim Start, das Feld bei jedem Öffnen von „Darstellung“ neu (eine Karte im Chat kann es geändert
// haben). Schließen nimmt eine nur ausprobierte Vorschau wieder ab.
void loadSavedTheme();
{
  const modal = document.querySelector('#settings-modal');
  const place = document.querySelector('#myai-settings-look');
  let look = null;
  modal?.addEventListener('myai:settings-tab', ({detail}) => {
    look?.cancelPreview();
    if (detail === 'appearance' && place) look = mountThemeSettings(place);
  });
  if (modal) new MutationObserver(() => { if (modal.classList.contains('hidden')) look?.cancelPreview(); })
    .observe(modal, {attributes: true, attributeFilter: ['class']});
}
// U5c: a failed step under an answer opens the matching setting.
window.__myaiStepSettings = {calendar:openCalendarConnectionSettings, mail:openMailConnectionSettings,
  provider:openProviderSetup,
  // P1: Gehirn → Persönlichkeit („Was darf <Name>?“).
  personas:() => openPersonas(),
  ...(openSearchSettings ? {search:() => openSearchSettings(), literature:() => openSearchSettings('literature')} : {})};
let provider = sessionStorage.getItem('myai-assistant-provider') || null;
let providerRequest = 0;
let providerChoiceVersion = 0;
let allowInitialSingle = provider === null;
let available = [];
openChats.restore();
// The chat on screen and what belongs to it (myaiOpenChats.js); ``sessionId`` is its id, null for a new one.
const firstSession = sessionStorage.getItem('myai-assistant-session') || null;
let chat = firstSession ? openChats.open(firstSession) : openChats.fresh();
let sessionId = chat.id;
openChats.show(chat);
let viewedWork = null;
// CA1: whether the open chat keeps versions (a normal chat: no Auftrag, no research report).
let versionsOffered = false;
const WAIT_FOR_ANSWER = 'Bitte warte, bis die laufende Antwort fertig ist.';
// The chat on screen answers, writes or is being changed. The other chats have nothing to do with it.
const isBusy = () => openChats.busy(chat) || chat.holds > 0;
// The chat's own messages are being changed (rewritten, summarized): it waits; the others go on.
function holdChat() {
  const held = chat;
  held.holds++;
  refreshPicker();
  return () => { held.holds--; refreshPicker(); };
}
function refreshSendButton() {
  sendButton?.toggleAttribute('data-myai-running', openChats.busy(chat));
  window._updateSendBtnIcon?.();
}
let mainRole = null;
let deepResearchRole = null;
// A model or a message is being chosen or changed on the server, for a moment.
let selectionBusy = false;
// The answer the voice mode asked for and reads aloud; it belongs to the chat on screen.
let voiceRun = null;
let calendarRefreshTimer;
function refreshPicker() {
  const picker = document.querySelector('#model-picker-btn');
  const waits = selectionBusy || chat.holds > 0;
  if (picker) { picker.disabled = waits; picker.setAttribute('aria-busy', String(waits)); }
}
function setSelectionBusy(value) {
  selectionBusy = value;
  refreshPicker();
}
window.__myaiModelTarget = () => currentChatModel() || {provider};
let navigationVersion = 0;
const modelLabel = document.querySelector('#model-picker-label');
const pickerMenu = document.querySelector('#model-picker-menu');
const pickerList = document.querySelector('#model-picker-list');
const pickerSearch = document.querySelector('#model-picker-search');
const status = document.createElement('p');
status.setAttribute('role', 'status');
status.id = 'myai-assistant-status';
status.className = 'myai-assistant-status';
status.textContent = '';
// Notes from MyAI (missing model, drafts, held attachments) stand above the
// input box, never inside it: the box holds only what the person types.
const composerNotices = document.createElement('div');
composerNotices.id = 'myai-composer-notices';
composerNotices.className = 'myai-composer-notices';
composerNotices.append(status);
const composerBar = input?.closest('.chat-input-bar');
if (composerBar) composerBar.before(composerNotices);
else input?.parentElement?.prepend(composerNotices);
// Costs: under Einstellungen → Modelle, in the ⋯ of the chat; notes here for a low credit and before a research.
initMyaiCosts(document.querySelector('#myai-settings-costs'), composerNotices,
  {researchModel: () => deepResearchRole ? deepResearchRole.ready && deepResearchRole : currentChatModel()});
// U5 B: a question an automation left waits here until the person answers.
void showWaitingQuestions(composerNotices);
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible') void showWaitingQuestions(composerNotices);
});
const braveKeyRequired = 'BRAVE_SEARCH_KEY_REQUIRED';
const searchSetupButton = document.createElement('button');
searchSetupButton.type = 'button';
searchSetupButton.className = 'btn-secondary';
searchSetupButton.id = 'myai-search-setup-from-chat';
searchSetupButton.textContent = 'Websuche einrichten';
searchSetupButton.addEventListener('click', () => openSearchSettings?.());
function searchSetupNote(message) {
  return [(message || 'Richte unter Websuche einen Suchdienst ein.') + ' ', ...(openSearchSettings ? [searchSetupButton] : [])];
}
function showSearchSetup(message) {
  status.replaceChildren(...searchSetupNote(message));
}
// Literatur 1: without an OpenAlex key a question about studies shows the way to „Fachliteratur“.
const literatureSetupButton = document.createElement('button');
literatureSetupButton.type = 'button';
literatureSetupButton.className = 'btn-secondary';
literatureSetupButton.id = 'myai-literature-setup-from-chat';
literatureSetupButton.textContent = 'Fachliteratur einrichten';
literatureSetupButton.addEventListener('click', () => openSearchSettings?.('literature'));
// At most once per chat while the page is open: the hint must not repeat under every question.
const literatureSetupChats = new Set();
function showLiteratureSetup(message, {always = false} = {}) {
  const chat = sessionId || '';
  // The mode „Literaturrecherche“ cannot work without the key: it says so every time.
  if (!always && (!chat || literatureSetupChats.has(chat))) return;
  if (chat) literatureSetupChats.add(chat);
  status.textContent = message + ' ';
  if (openSearchSettings) status.append(literatureSetupButton);
}
const draftNotice = document.createElement('p');
draftNotice.id = 'myai-composer-draft-status';
draftNotice.className = 'myai-assistant-status';
draftNotice.setAttribute('role', 'status');
draftNotice.hidden = true;
status.after(draftNotice);
// A key typed after „/“ is never kept as a draft (CA2a, slashKey).
const composer = input && initComposerDrafts({input, notice: draftNotice, withheld: slashKey});
// A new chat has one stored draft; one whose message is on its way goes on with a draft of its own (key).
const draftKey = which => which.id ?? (which.detached ? which.key : null);
// Ein neuer Chat neben dem ersten (etwa im Projekt): was in ihm steht, überlebt das Neuladen.
const UNSENT_KEY = 'myai-unsent-chats';
try {
  for (const {text, pending} of composer ? JSON.parse(localStorage.getItem(UNSENT_KEY) || '[]') : []) {
    const kept = Object.assign(openChats.apart(), {pending, unsent: true, open: false, begun: Date.now()});
    composer.own(kept.key, String(text));
  }
} catch (_) { /* Speicher gesperrt oder Eintrag kaputt */ }
function storeUnsent() {
  const kept = openChats.all().filter(other => !other.id && other.detached)
    .map(other => ({text: composer.own(other.key), pending: other.pending || null})).filter(({text}) => text.trim());
  try {
    if (kept.length) localStorage.setItem(UNSENT_KEY, JSON.stringify(kept));
    else localStorage.removeItem(UNSENT_KEY);
  } catch (_) { /* Speicher gesperrt */ }
}
if (composer) {
  let soon = 0;
  input.addEventListener('input', () => {
    if (!chat.detached || chat.id) return;
    clearTimeout(soon);
    soon = setTimeout(storeUnsent, 250);
  });
  for (const name of [CHATS_CHANGED, 'pagehide']) window.addEventListener(name, storeUnsent);
}
composer?.show(sessionId);
// Der Chat daneben (myaiSideChat.js) zeigt seinen Entwurf und übergibt, was dort getippt wurde.
window.__myaiComposer = {ready: async () => composer?.ready(),
  peek: async (which, id) => composer?.peek(which ? draftKey(which) : id)};
// Funktionsprüfung 3.12.: the server takes at most this many characters per message
// (myai/assistant.py MAX_MESSAGE_CHARS). Say so while typing or pasting, not only after sending.
const MAX_MESSAGE_CHARS = 20000;
const COUNT = new Intl.NumberFormat('de-DE');
const tooLong = document.createElement('p');
tooLong.id = 'myai-composer-too-long';
tooLong.className = 'myai-assistant-status myai-composer-too-long';
tooLong.setAttribute('role', 'status');
tooLong.hidden = true;
draftNotice.after(tooLong);
function messageTooLong(text = input?.value || '') {
  const over = text.length > MAX_MESSAGE_CHARS;
  tooLong.hidden = !over;
  tooLong.textContent = over ? `Deine Nachricht ist zu lang (höchstens ${COUNT.format(MAX_MESSAGE_CHARS)} Zeichen, `
    + `jetzt ${COUNT.format(text.length)}). Füge lange Texte als Datei oder Dokument hinzu.` : '';
  return over;
}
input?.addEventListener('input', () => messageTooLong());
// The person's account may use documents (init.js marks it otherwise from the account status).
const documentsAllowed = () => document.body.dataset.myaiDocuments !== 'off';
// CA2a: Schrägstrich-Befehle; a typed command never goes to the model.
const commands = input && initChatCommands({input, notices: composerNotices, documentsAllowed,
  // PE3: „@“ lists the own personalities (the same ones „@Name“ answers with).
  personas: () => personas.getUserTemplates().map(item => item?.name).filter(name => typeof name === 'string' && name.trim()),
  newPersona: () => openPersonas({create: true}),
  // „/entwurf“, „/überarbeiten“: the document writing of this chat (myaiChatDocuments.js).
  write: (kind, text) => writeDocument(kind, text),
  findPhotos,
  sendAsText: text => {
    if (input.value.trim() && input.value !== text) return false;
    input.value = text;
    return send(undefined, {asText: true});
  }});
// „/fotos …“: the search is kept in the shown chat (or a new one); returns what is missing for it, if anything.
async function findPhotos(text) {
  const own = chat;
  if (isBusy() || selectionBusy || viewedWork) throw new Error('Das geht gerade nicht. Warte, bis MyAI fertig ist, oder nimm einen anderen Chat.');
  const saved = await savePhotoSearch(text, {sessionId: own.id, project: own.pending?.project || ''});
  if (saved.missing) return saved.missing;
  adoptChat(own, saved.sessionId);
  void window.sessionModule?.loadSessions();
  if (chat === own) await loadSession(saved.sessionId);
  return null;
}
// CA2a „Nachfragen“: a marked passage of an answer goes with the next question as its quote.
const quoteAsk = initQuoteAsk({bar: composerBar, input,
  canQuote: () => !viewedWork,
  onPick() { if ((window.__myaiGetMode?.() || 'standard') !== 'standard') void window.__myaiSelectMode?.('standard'); }});
function preserveVoiceDraft() {
  window.dispatchEvent(new CustomEvent('myai:voice-stop', {detail:{preserveDraft:true}}));
}
const mailOption = document.querySelector('[data-myai-chat-mode="mail"]');
let mailVoice = true;
// The same mail window as in the mail area (U5 Nr. 36), here with the draft of this conversation. It stands
// on the bottom right like there (full screen on a phone); the chat next to it stays usable.
const chatMail = createMailWindow(document.body, {
  id: 'myai-chat-mail',
  className: 'myai-mail-window-sheet',
  draftKind: 'mail',
  getLanguage: () => document.querySelector('#myai-voice-language')?.value,
  getModel: () => window.__myaiDocumentModel(),
  isBusy: () => isBusy() || selectionBusy,
  getScope: () => draftKey(chat),
  allowSend: allowMailSend,
  renewSend: renewMailSend,
  canRenewSend: canRenewMailSend,
  openAccounts: openMailConnectionSettings,
  onClose: () => window.dispatchEvent(new CustomEvent('myai:chat-mail-close')),
});
window.addEventListener('myai:workspace-changed', ({detail}) => { if (detail?.workspace !== 'chat') chatMail.close(); });
window.addEventListener('myai:chat-mode-changed', ({detail}) => {
  const mail = detail?.mode === 'mail';
  if (mail) preserveVoiceDraft();
  chatMail.setVisible(mail, {voice:mailVoice});
  if (deepResearchRole) void refreshProviders().catch(() => {});
});
function closeChatMail() {
  chatMail.close();
  if (window.__myaiGetMode?.() === 'mail') window.__myaiSelectMode?.('standard');
}
window.addEventListener('myai:chat-mail-close', closeChatMail);
window.addEventListener('myai:workspace-changed', ({detail}) => {
  if (detail?.workspace === 'chat' && window.__myaiGetMode?.() === 'mail') {
    chatMail.setVisible(true, {voice:mailVoice});
  }
});
const endButton = document.createElement('button'); endButton.id = 'myai-end-conversation';
endButton.type = 'button'; endButton.className = 'export-dropdown-item hidden';
endButton.innerHTML = '<span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M9.5 9.5h5v5h-5z"/></svg></span><span>Beenden und neuen Chat starten</span>';
document.querySelector('#export-delete-btn')?.before(endButton);
document.querySelector('#export-dl-btn')?.addEventListener('click', () => {
  endButton.classList.toggle('hidden', !sessionId);
});
const post = (url, body) => fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
// Messages whose fate is open when the page is loaded again in the middle of an answer: one per chat.
const pendingTurnKey = 'myai-pending-chat-turn';
const reloadedTurns = readPendingTurns();
function readPendingTurns() {
  try {
    const turns = [].concat(JSON.parse(sessionStorage.getItem(pendingTurnKey)) ?? []);
    return turns.filter(turn => typeof turn?.id === 'string' && (typeof turn.source === 'string' || turn.source === null));
  } catch (_) { return []; }
}
for (const turn of reloadedTurns) {
  // The same message sent once more from this chat is recognized. One of a new chat that made room for the
  // next new chat (aside) has nothing to do with the new chat on screen.
  const sender = turn.source ? openChats.byId(turn.source) : chat.id || turn.aside ? null : chat;
  if (sender) sender.pendingTurn ??= turn;
}
function rememberPendingTurn(which, turn) {
  which.pendingTurn = turn;
  storePendingTurns();
}
function storePendingTurns() {
  const turns = [...new Set([...reloadedTurns, ...openChats.all().map(other => other.pendingTurn).filter(Boolean)])];
  try {
    if (turns.length) sessionStorage.setItem(pendingTurnKey, JSON.stringify(turns.map(({id, source, aside}) => ({id, source, ...(aside ? {aside} : {})}))));
    else sessionStorage.removeItem(pendingTurnKey);
  } catch (_) {}
}
async function turnReceipt(id, signal) {
  const response = await fetch(`/api/myai/assistant/turns/${encodeURIComponent(id)}`, {signal});
  if (!response.ok) return null;
  const data = await response.json();
  return typeof data?.session_id === 'string' && typeof data?.user_message_id === 'string' ? data : null;
}
const attachmentReady = document.createElement('p');
attachmentReady.id = 'myai-uploaded-attachments'; attachmentReady.hidden = true;
status.after(attachmentReady);
function renderUploaded() {
  attachmentReady.replaceChildren(); attachmentReady.hidden = chat.uploaded.length === 0;
  if (!chat.uploaded.length) return;
  attachmentReady.append(document.createTextNode('Anhänge bereit: ' + chat.uploaded.map(item => item.name).join(', ') + ' '));
  const remove = document.createElement('button'); remove.type = 'button'; remove.textContent = 'Entfernen';
  remove.addEventListener('click', () => clearUploaded(chat)); attachmentReady.append(remove);
}
function clearUploaded(which) {
  which.uploaded = [];
  if (which === chat) renderUploaded();
}
chat.files = files.createBox();
files.useBox(chat.files);
const contextUsed = document.createElement('p');
contextUsed.id = 'myai-context-used';
contextUsed.className = 'myai-assistant-status';
document.querySelector('#myai-context-usage-mount')?.append(contextUsed);
// „Internet“: an einer Stelle an oder aus, unter Einstellungen → Websuche und im Gehirn (myaiBrain.js).
const webSwitch = document.querySelector('#myai-search-web-toggle');
const webStatus = document.querySelector('#myai-search-web-status');
const webPreferenceUrl = '/api/myai/assistant/context/preferences/myai_web_enabled';
let webPreferenceUpdate = Promise.resolve();
let webNote = '';
async function saveWebPreference(enabled) {
  const response = await fetch(webPreferenceUrl, {
    method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({value:enabled}),
  });
  if (!response.ok) throw new Error('Webzugriff konnte nicht gespeichert werden.');
}
function updateWebPreference(update) {
  webSwitch.disabled = true;
  showWebPreference('Einstellung wird geprüft …');
  webPreferenceUpdate = update().then(() => {
    showWebPreference();
  }).catch(() => {
    setWebEnabled(false);
    showWebPreference('Einstellung konnte nicht bestätigt werden. Dieser Chat sendet ohne Webzugriff.');
  }).finally(() => { webSwitch.disabled = false; });
}
function showWebPreference(message = '') {
  webSwitch.checked = getWebEnabled();
  // The switch already shows on/off; the line under it only speaks when something is checked or went wrong.
  webStatus.textContent = webNote = message;
  window.dispatchEvent(new CustomEvent('myai:web-access'));
}
function allowWeb(enabled) {
  if (!enabled) setWebEnabled(false);
  updateWebPreference(async () => {
    await saveWebPreference(enabled);
    setWebEnabled(enabled);
  });
}
window.__myaiWebAccess = {allowed:getWebEnabled, note:() => webNote, allow:allowWeb};
updateWebPreference(async () => {
  const response = await fetch(webPreferenceUrl, {cache:'no-store'});
  if (!response.ok) throw new Error('Webeinstellung konnte nicht geladen werden.');
  const saved = (await response.json()).value;
  if (typeof saved === 'boolean') setWebEnabled(saved);
  else if (!getWebEnabled()) await saveWebPreference(false);
});
webSwitch.addEventListener('change', () => allowWeb(webSwitch.checked));
window.addEventListener('storage', event => {
  if (event.key === KEYS.TOGGLES && !webSwitch.disabled) showWebPreference();
});

// Incognito has no execution path yet: hide its button instead of showing a
// greyed-out control nobody can use (U5a).
const incognitoButton = document.querySelector('#incognito-btn');
if (incognitoButton) {
  incognitoButton.disabled = true;
  incognitoButton.hidden = true;
  incognitoButton.classList.add('myai-not-connected');
}

// Each chat stays with the model it was answered with; a choice in another chat does not change it. The choice in
// the settings („Modelle“) counts for all of them again.
const CHAT_MODELS = 'myai-chat-models';
const MAX_CHAT_MODELS = 200;
function readChatModels() {
  try {
    const kept = JSON.parse(localStorage.getItem(CHAT_MODELS));
    return kept && typeof kept === 'object' && !Array.isArray(kept) ? kept : {};
  } catch (_) { return {}; }
}
function storeChatModel(which) {
  if (!which.id || !which.model) return;
  const {[which.id]: before, ...kept} = readChatModels();
  kept[which.id] = which.model;
  const ids = Object.keys(kept);
  for (const id of ids.slice(0, Math.max(0, ids.length - MAX_CHAT_MODELS))) delete kept[id];
  try { localStorage.setItem(CHAT_MODELS, JSON.stringify(kept)); } catch (_) {}
}
function setChatModel(which, {provider, model, base_url}) {
  which.model = {provider, model, base_url};
  storeChatModel(which);
}
function forgetChatModels() {
  for (const which of openChats.all()) delete which.model;
  try { localStorage.removeItem(CHAT_MODELS); } catch (_) {}
}
// Another window chose a model: for one chat, or in the settings for all of them.
window.addEventListener('storage', event => {
  if (event.key !== CHAT_MODELS) return;
  if (event.newValue === null) for (const which of openChats.all()) delete which.model;
  refreshProviders().catch(() => {});
});
let roleChange = null;  // {main}: the main model before a choice in the settings that is not read yet
const sameModel = (a, b) => Boolean(a && b) && ['provider', 'model', 'base_url'].every(key => a[key] === b[key]);
// null: the model of this chat is gone. Never quietly another one, the person chooses (chatModelHint).
function currentChatModel(which = chat) {
  const main = mainChatModel();
  which.model ??= (which.id && readChatModels()[which.id]) || undefined;
  const own = which.model;
  if (!own || sameModel(own, main)) return main;
  const connected = available.some(item => item.provider === own.provider && item.base_url === own.base_url
    && item.configured && item.chat_ready);
  return connected ? {...own, model_role: 'chat'} : null;
}
function mainChatModel() {
  const saved = available.find(item => item.provider === (mainRole?.provider || provider) && item.chat_ready);
  const usesRole = mainRole?.ready;
  // A separately saved chat model can still match an obsolete role exactly.
  // Never change the effective model or recipient if the role is unavailable.
  if (mainRole && !usesRole && (!saved || saved.model !== mainRole.model || saved.base_url !== mainRole.base_url)) return null;
  const target = usesRole ? mainRole : saved;
  if (!target?.model) return null;
  return {provider:target.provider, model:target.model, base_url:target.base_url, ...(usesRole ? {model_role:'main'} : {})};
}
function chatModelHint(which = chat) {
  if (which.model && mainChatModel()) return 'Das Modell dieses Chats ist nicht mehr verfügbar. Bitte wähle im Chat ein anderes.';
  if (mainRole && available.some(item => item.chat_ready)) {
    return 'Dein Hauptmodell ist gerade nicht verfügbar. Du kannst im Chat ein anderes gespeichertes Modell wählen.';
  }
  if (mainRole) return 'Dein Hauptmodell ist gerade nicht verfügbar. Prüfe es unter Einstellungen → Modelle → „KI verbinden“.';
  return available.some(item => item.chat_ready) ? 'Bitte im Chat ein gespeichertes Modell wählen.'
    : 'Bitte zuerst eine KI verbinden. Das geht hier oder unter Einstellungen → Modelle → „KI verbinden“.';
}
// The hint about a missing model offers the setup and goes away once a model works.
const providerSetupButton = document.createElement('button');
providerSetupButton.type = 'button';
providerSetupButton.className = 'btn-secondary';
providerSetupButton.id = 'myai-provider-setup-from-chat';
providerSetupButton.textContent = 'Jetzt einrichten';
providerSetupButton.addEventListener('click', () => openProviderSetup());
let shownModelHint = '';
function clearModelHint() {
  if (shownModelHint && status.textContent === shownModelHint) status.textContent = '';
  shownModelHint = '';
}
function providerLabel(id) {
  return available.find(item => item.provider === id)?.label || id;
}
async function refreshProviders(signal) {
  const requestVersion = ++providerRequest;
  const choiceVersion = providerChoiceVersion;
  const [response, roleResponse] = await Promise.all([
    fetch('/api/myai/assistant/providers', {signal}),
    fetch('/api/myai/assistant/model-roles', {signal}),
  ]);
  if (!response.ok || !roleResponse.ok) throw new Error('Anbieter konnten nicht geladen werden.');
  const records = (await response.json()).providers || [];
  const roles = (await roleResponse.json()).roles;
  if (requestVersion !== providerRequest || choiceVersion !== providerChoiceVersion) return;
  available = records;
  mainRole = roles.main;
  if (roleChange) {
    if (!sameModel(roleChange.main || {}, mainRole || {})) forgetChatModels();
    roleChange = null;
  }
  deepResearchRole = roles.deep_research;
  const configured = available.filter(item => item.configured && item.chat_ready !== false);
  if (mainRole) {
    provider = mainRole.provider;
    sessionStorage.setItem('myai-assistant-provider', provider);
  } else if (!mainChatModel() && allowInitialSingle && configured.length === 1) {
    provider = configured[0].provider;
    sessionStorage.setItem('myai-assistant-provider', provider);
  }
  allowInitialSingle = false;
  showChatModel();
}
function showChatModel() {
  const configured = available.filter(item => item.configured && item.chat_ready !== false);
  const research = window.__myaiGetMode?.() === 'research' ? deepResearchRole : null;
  const selected = research ? (research.ready ? research : null) : currentChatModel();
  if (modelLabel) {
    const onPhone = selected && available.find(item => item.provider === selected.provider)?.text_only;
    // On the phone the short pill keeps the model name readable; the full label is the tooltip.
    // The button shows a readable name; the provider and exact model id stay in the tooltip and the menu (O1, CH2).
    const state = research ? 'Recherchemodell prüfen' : mainChatModel() ? 'Modell wählen' : mainRole ? 'Hauptmodell prüfen' : configured.length ? 'Modell wählen' : 'KI verbinden';
    modelLabel.textContent = onPhone ? `${selected.model} · Handy` : selected ? modelDisplayName(selected.model) : state;
    modelLabel.title = onPhone ? `${selected.model} · ${providerLabel(selected.provider)}`
      : selected ? `${providerLabel(selected.provider)} · ${selected.model}` : state;
  }
  const card = document.querySelector('#myai-model-setup');
  if (card) card.hidden = configured.length > 0 || research?.ready === true;
  if (selected) clearModelHint();
  document.body.classList.toggle('myai-needs-provider', !selected);
  window.dispatchEvent(new CustomEvent('myai:chat-model-state', {detail:documentModelState()}));
  window.__myaiRefreshContext?.();
  window.__myaiRefreshContextUsage?.();
}
// P1: own personalities can be addressed with @Name; each may answer with its own model.
let personaModels = {};
async function loadPersonaModels() {
  try {
    const response = await fetch('/api/myai/assistant/persona/models', {cache: 'no-store'});
    if (!response.ok) return false;
    personaModels = (await response.json()).models || {};
    return true;
  } catch {
    return false;
  }
}
function mentionedPersona(message) {
  const text = String(message || '').trimStart();
  if (!text.startsWith('@')) return null;
  const templates = personas.getUserTemplates().filter(item => item && typeof item.name === 'string' && item.name.trim())
    .sort((a, b) => b.name.length - a.name.length);
  const lower = text.toLowerCase();
  const template = templates.find(item => {
    const name = '@' + item.name.trim().toLowerCase();
    return lower.startsWith(name) && (lower.length === name.length || /[\s,:;.!?]/.test(lower[name.length]));
  });
  if (!template) return null;
  return {
    persona: {name: template.name.trim(), system_prompt: template.system_prompt || '',
      temperature: template.temperature ?? 1, max_tokens: template.max_tokens ?? 0,
      ...templateId(template)},
    provider: typeof template.id === 'string' ? personaModels[template.id] || '' : '',
  };
}
// P1: the id of a saved personality goes along, so that the server finds its rights after a rename too.
function templateId(template) {
  return typeof template?.id === 'string' && /^user-[A-Za-z0-9_-]{1,80}$/.test(template.id) ? {id: template.id} : {};
}
function selectedPersona() {
  const id = personas.getSelectedPreset();
  const value = id ? personas.getPreset(id) : null;
  if (!value || value.enabled === false) return null;
  const name = value.character_name || value.name || '';
  const saved = personas.getUserTemplates().find(item => item?.name === name);
  return {name, system_prompt: value.system_prompt || '',
    temperature: value.temperature ?? 1, max_tokens: value.max_tokens ?? 0, ...templateId(saved)};
}
async function selectedContext(signal, research = false, selected = window.__myaiGetContextSelection?.()) {
  const context = {chat_history: selected?.chatHistory ?? true,
    memories: selected?.memories ?? false, skills: selected?.skills ?? false,
    web: getWebEnabled(), items: []};
  if (research && !selected?.project) return {web:context.web};
  if (selected?.private) throw new Error('Inkognito ist noch nicht angeschlossen. Bitte für dieses Gespräch ausschalten.');
  if (selected?.project) {
    const response = await fetch('/api/projects?areas=true', {signal});
    if (!response.ok) throw new Error('Projektkontext konnte nicht geladen werden.');
    const payload = await response.json();
    const project = (Array.isArray(payload) ? payload : payload.projects || []).find(item => item.name === selected.projectName);
    if (!project?.id) throw new Error('Bitte zuerst ein gespeichertes Projekt wählen.');
    context.project_id = project.id;
  }
  if (research) return {web:context.web, project_id:context.project_id};
  if (selected?.currentItem) {
    const kind = selected.item?.kind;
    const id = selected.item?.id || selected.item?.uid;
    if (!id) throw new Error('Das gewählte Element konnte nicht bestimmt werden. Bitte erneut öffnen oder im Kontext abwählen.');
    if (kind === 'document') context.document_id = id;
    else if (['note', 'task', 'calendar'].includes(kind)) context.items.push({kind:kind === 'task' ? 'note' : kind, id});
    else throw new Error('Für diese Quelle fehlt noch ein eingerichteter Anschluss. Bitte im Kontext abwählen.');
  }
  return context;
}
// „Wissen und Verhalten“ (myaiBrain.js) shows what a message would bring along right now; nothing is sent to the model.
// Without a model (none connected yet, or this chat's is gone) the body names none: the page shows the rest all the same.
window.__myaiTurnBody = async message => {
  await Promise.all([webPreferenceUpdate, modelsRead]);
  return {...currentChatModel(), message, session_id:sessionId, persona:mentionedPersona(message)?.persona || selectedPersona(),
    context:await selectedContext(), timezone:Intl.DateTimeFormat().resolvedOptions().timeZone, thinking:thinking(),
    response_language:document.querySelector('#myai-voice-language')?.value || 'de'};
};
function showContextReceipt(items) {
  const counts = new Map();
  for (const item of items || []) {
    const name = `${item.name || ({history:'Verlauf',memory:'Erinnerung',skill:'Arbeitsweise',note:'Notiz',calendar:'Termin',project:'Projekt',document:'Dokument',attachment:'Anhang'}[item.type] || item.type)}${item.truncated ? ' (gekürzt)' : ''}`;
    counts.set(name, (counts.get(name) || 0) + 1);
  }
  // A small memory goes along whole: "Erinnerung (5)" instead of five equal names.
  const names = [...counts].map(([name, count]) => count > 1 ? `${name} (${count})` : name);
  contextUsed.textContent = names.length ? 'Zuletzt genutzt: ' + names.join(' · ') : '';
}
function modelSelectionHint() {
  const configured = available.some(item => item.configured);
  const detail = chatModelHint();
  status.textContent = detail;
  if (!available.some(item => item.chat_ready)) status.append(' ', providerSetupButton);
  shownModelHint = status.textContent;
  if (configured) { renderPicker(); pickerMenu?.classList.remove('hidden'); }
  return detail;
}
function documentModelState() {
  const target = currentChatModel();
  return target ? {choice:{...target, label:providerLabel(target.provider)}} : {error:chatModelHint()};
}
window.__myaiDocumentModel = async signal => {
  await refreshProviders(signal);
  const {choice, error} = documentModelState();
  if (!choice) throw new Error(error);
  return choice;
};
const {routeWriting, write: writeDocument, refreshLinkedDocuments: refreshChatDocuments, getLinkedDocument, leaveChat: leaveDocuments, stopWriting} = initChatDocuments({
  input, getModel:window.__myaiDocumentModel, getChat:() => chat,
  onWritingChange(which) {
    if (which === chat) {
      if (which.writing) status.textContent = '';
      refreshSendButton();
    }
    if (!which.writing) which.writingText = '';
    openChats.changed();
  },
  async ensureSession(which, name, model, signal) {
    const {label, ...binding} = model;
    const response = await fetch('/api/myai/assistant/sessions', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({name, ...binding}), signal});
    const data = await response.json();
    if (!response.ok || !data.id) throw new Error(typeof data.detail === 'string' ? data.detail : 'Gespräch konnte nicht angelegt werden.');
    if (signal.aborted) throw new Error('Das Gespräch hat sich geändert.');
    const draft = draftKey(which);
    adoptChat(which, data.id);
    composer?.move(draft, data.id);
    chatMail.adoptConversation(data.id, draft);
    if (which === chat) {
      await loadSession(data.id);
    }
    void window.sessionModule?.loadSessions();
  },
  async showWritingResult(which, instruction) {
    composer?.sent(which.id, instruction, which.id);
    which.writingText = '';
    if (which !== chat) { openChats.mark(which, 'new'); return; }
    try {
      await loadSession(which.id);
      await linkedDocumentsReady;
    } catch (_) {
      throw new Error('Das Dokument ist gespeichert. Öffne den Chat erneut, um den Eintrag zu sehen.');
    }
  },
  showStatus(text, which, running = false) {
    which.writingText = running ? text : '';
    if (which !== chat) {
      if (running) return;
      // Read when the person comes back to that chat.
      which.notice = [text];
      openChats.mark(which, 'error');
      return;
    }
    showWriting(text);
  },
  canRoute: () => !isBusy() && !selectionBusy && !viewedWork && !chatMail.busy() && !openChats.full()
    && !['research', 'literature'].includes(window.__myaiGetMode?.())});

// What the writing of a document is doing, at the end of its chat.
function showWriting(text) {
  const history = document.querySelector('#chat-history');
  if (!history) return;
  let activity = history.querySelector('.myai-document-activity');
  if (!activity) {
    activity = document.createElement('p');
    activity.className = 'myai-document-activity myai-live-turn';
    activity.setAttribute('role', 'status');
    hideWelcomeScreen();
    history.append(activity);
  }
  activity.textContent = text;
  history.scrollTop = history.scrollHeight;
}

let linkedDocumentsReady = Promise.resolve();
function refreshLinkedDocuments(id) {
  linkedDocumentsReady = refreshChatDocuments(id).then(() => window.__myaiRefreshContext?.());
  return linkedDocumentsReady;
}
async function saveSelectedDocument(id) {
  if (!id) return;
  if (!await window.documentModule?.flushDocumentForChat?.(id)) {
    throw new Error('Der aktuelle Dokumenttext konnte noch nicht vollständig gespeichert werden. Prüfe den Editor und sende danach erneut.');
  }
  const selected = window.__myaiGetContextSelection?.();
  if (!selected?.currentItem || selected.item?.kind !== 'document' || (selected.item.id || selected.item.uid) !== id) {
    throw new Error('Das Dokument im Chat-Kontext hat sich geändert. Prüfe die Auswahl und sende erneut.');
  }
}
window.__myaiChatDocument = getLinkedDocument;

async function prepareRecording() {
  try {
    const {runtime} = await getMyAIProfile();
    return runtime?.local_voice === false ? 'Lokale Sprache ist in dieser App-Fassung nicht verfügbar.' : null;
  } catch (_) { return 'Sprachmodus konnte nicht geprüft werden. Bitte Anmeldung prüfen.'; }
}
function renderPicker() {
  if (!pickerList) return;
  const query = pickerSearch?.value.trim().toLowerCase() || '';
  pickerList.replaceChildren();
  for (const item of available.filter(item => item.configured)) {
    const models = [...new Set([item.model, ...(item.models || [])].filter(Boolean))];
    for (const model of models) {
      if (query && !`${item.label} ${model}`.toLowerCase().includes(query)) continue;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'model-switch-item';
      button.dataset.assistantProvider = item.provider;
      button.dataset.assistantModel = model;
      const modelName = document.createElement('span');
      modelName.className = 'mp-model-name';
      modelName.textContent = modelDisplayName(model);
      const endpointName = document.createElement('span');
      endpointName.className = 'model-switch-ep';
      // CH1: lesbarer Name, darunter nur der Anbieter; die Kennung steht im Tooltip.
      endpointName.textContent = item.label;
      button.title = model;
      button.append(modelName, endpointName);
      button.addEventListener('click', async event => {
        event.preventDefault(); event.stopPropagation();
        if (isBusy() || selectionBusy) return;
        button.disabled = true;
        pickerMenu?.classList.add('hidden');
        try { await pickChatModel(item, model); }
        catch (error) { status.textContent = error.message; }
        finally { button.disabled = false; }
      });
      pickerList.append(button);
    }
  }
  if (!pickerList.childElementCount) {
    const empty = document.createElement('p');
    empty.textContent = 'Noch kein passendes Modell eingerichtet. Über + „KI verbinden“.';
    pickerList.append(empty);
  }
}
// Choosing a model, in the menu of the chat or under „Wissen und Verhalten“ (myaiBrain.js).
async function pickChatModel(item, model) {
  if (isBusy() || selectionBusy) throw new Error(WAIT_FOR_ANSWER);
  setSelectionBusy(true);
  providerChoiceVersion++;
  try { await chooseChatModel(item, model); }
  finally { setSelectionBusy(false); }
}
window.__myaiChatModels = {
  list: () => available.filter(item => item.configured && item.chat_ready !== false),
  current: () => documentModelState().choice || null,
  choose: (id, model) => pickChatModel(available.find(item => item.provider === id), model),
};
// What a click in the model choice does: this model answers in the chat from now on.
async function chooseChatModel(item, model) {
  const which = chat;  // another chat may be on screen before it is saved
  const response = await post('/api/myai/assistant/providers', {provider: item.provider, model,expected_base_url:item.base_url});
  if (!response.ok) throw new Error('Modell oder Anbieteradresse hat sich geändert. Bitte erneut auswählen.');
  await selectProvider(item.provider, {model,base_url:item.base_url}, which);
}
async function selectProvider(selected, choice, which = chat) {
  providerChoiceVersion++;
  if (choice) {
    const response = await post('/api/myai/assistant/model-roles', {roles:{main:{provider:selected, model:choice.model,base_url:choice.base_url}}});
    if (!response.ok) {
      const data = await response.json();
      if (response.status === 422 && typeof data.detail === 'string' && data.detail.includes('Bilderzeugung statt Chat')) {
        window.dispatchEvent(new CustomEvent('myai:configure-model-role', {detail:{role:'images',provider:selected,model:choice.model}}));
        return;
      }
      throw new Error(data.detail || 'Das Chatmodell konnte nicht gewählt werden. Bitte unter Einstellungen → Modelle → „Für einzelne Aufgaben ein anderes Modell wählen“ prüfen.');
    }
  }
  if (provider !== selected) clearUploaded(which);
  allowInitialSingle = false;
  provider = selected;
  sessionStorage.setItem('myai-assistant-provider', provider);
  await refreshProviders();
  const chosen = choice?.model ? {...choice, provider: selected} : mainChatModel();
  if (chosen) setChatModel(which, chosen);
  window.dispatchEvent(new CustomEvent('myai:model-configuration-changed'));
}
window.addEventListener('myai:model-configuration-changed', () => { refreshProviders().catch(() => {}); });
window.addEventListener('myai:refresh-provider-display', () => { refreshProviders().catch(() => {}); });
window.addEventListener('myai:model-roles-changed', () => {
  providerChoiceVersion++;
  // Only another main model counts for all chats (refreshProviders); the other choices leave them as they are.
  roleChange ??= {main: mainRole};
  refreshProviders().catch(() => { status.textContent = 'Modellrollen konnten nicht geladen werden.'; });
});
window.addEventListener('myai:assistant-provider-selected', event => {
  if (event.detail?.provider) {
    if (selectionBusy) { status.textContent = 'Bitte die laufende Modellauswahl abwarten.'; return; }
    setSelectionBusy(true);
    selectProvider(event.detail.provider, event.detail).catch(error => { status.textContent = error.message; })
      .finally(() => { setSelectionBusy(false); });
  }
});
pickerSearch?.addEventListener('input', event => {
  event.stopImmediatePropagation();
  renderPicker();
}, true);
document.addEventListener('click', event => {
  const sendClick = sendButton && event.target.closest('.send-btn') === sendButton;
  if (sendClick) {
    event.preventDefault(); event.stopImmediatePropagation();
    if (chat.run) {
      const run = chat.run;
      window.dispatchEvent(new CustomEvent('myai:voice-stop', {detail: {replyStopped: true}}));
      run.stop().catch(error => { if (run.chat === chat) status.textContent = error.message; });
    } else if (chat.writing) {
      stopWriting();
      document.querySelector('#chat-history .myai-document-activity')?.remove();
    } else {
      void send();
    }
    return;
  }
  if (event.target.closest('#rail-new-session, #sidebar-new-chat-btn')) {
    event.preventDefault(); event.stopImmediatePropagation();
    openNewChat();
    // Funktionsprüfung 3.12.: on a phone the menu covered the new chat; it closes like after opening a chat.
    if (window.innerWidth <= 768) {
      document.getElementById('sidebar')?.classList.add('hidden');
      window.syncRailSide?.();
    }
    input?.focus();
    return;
  }
  if (event.target.closest('#myai-connect-provider-btn, #model-picker-add-models-btn')) {
    event.preventDefault(); event.stopImmediatePropagation(); pickerMenu?.classList.add('hidden'); openProviderSetup();
    return;
  }
  if (event.target.closest('#model-picker-btn, #model-picker-refresh-btn')) {
    event.preventDefault(); event.stopImmediatePropagation();
    if (isBusy()) return;
    const shouldOpen = pickerMenu?.classList.contains('hidden') || !!event.target.closest('#model-picker-refresh-btn');
    refreshProviders().then(() => {
      renderPicker(); pickerMenu?.classList.toggle('hidden', !shouldOpen);
    }).catch(() => { status.textContent = 'Anbieter konnten nicht geladen werden.'; });
    return;
  }
  if (!event.target.closest('#model-picker-wrap')) pickerMenu?.classList.add('hidden');
}, true);

function appendVoiceDraft(text, separate = false) {
  if (!input) return false;
  const existing = input.value;
  const separator = existing && !/\s$/.test(existing) ? (separate ? '\n' : ' ') : '';
  input.setRangeText(separator + text.trim(), existing.length, existing.length, 'preserve');
  input.dispatchEvent(new Event('input', {bubbles:true}));
  return true;
}

function saveVoiceDraft(text) {
  if (!appendVoiceDraft(text, true)) return false;
  void composer?.saveNow();
  input.focus();
  status.textContent = 'Spracheingabe steht im Eingabefeld.';
  return true;
}

const toolActivity = {
  manage_documents: ['Dokument', 'Dokumentauftrag läuft …'],
  manage_memory: ['Erinnerungen', 'Erinnerungen werden bearbeitet …'],
  manage_calendar: ['Kalender', 'Kalender wird bearbeitet …'],
  manage_notes: ['Aufgabe', 'Aufgabe wird bearbeitet …'],
  manage_todos: ['Aufgabe', 'Aufgabe wird bearbeitet …'],
  make_file: ['Datei', 'Ich erstelle die Datei …'],
  web_search: ['Websuche', 'Ich suche im Internet …'],
  web_fetch: ['Quelle', 'Ich lese die Quelle …'],
  search_literature: ['Fachliteratur', 'Ich suche Fachliteratur …'],
  plan_literature_review: ['Literaturrecherche', 'Ich plane die Literaturrecherche …'],
  project_action: ['Projekt', 'Ich aktualisiere das Projekt …'],
  read_attachment: ['Datei', 'Ich lese in der Datei …'],
  manage_contacts: ['Kontakte', 'Ich sehe in den Kontakten nach …'],
  search_photos: ['Fotos', 'Ich suche die Fotos …'],
  search_chats: ['Gesprächssuche', 'Ich suche in früheren Gesprächen …'],
  delegate_task: ['Spezialistenauftrag', 'Spezialist bearbeitet den Auftrag …'],
  suggest_theme: ['Vorschau', 'Ich bereite eine Vorschau vor …'],
  coding_workspace: ['Projektordner', 'Ich sehe im Projektordner nach …'],
  mcp_tools: ['Verbundener Dienst', 'Ich nutze den verbundenen Dienst …'],
  start_work: ['Auftrag', 'Ich starte den Auftrag …'],
};

// The words of a step that is still running; the finished line comes from myaiToolSteps.js.
const runningText = (event, count) => (event?.tool === PROJECT_TOOL
  ? liveLine(toolActivity[PROJECT_TOOL][1], count) : toolActivity[event?.tool]?.[1] || '');

// CA1: ``version`` = {of, text} sends an edited own message, {of, answer:true} asks for a new answer;
// both replace the shown conversation from the message ``of`` on, the earlier version stays.
// ``asText``: a text that looks like a command goes out as a message all the same („Trotzdem als Nachricht senden“).
// ``literature``: {start, confirmed, searches} sends „Starten“ of a Literaturrecherche plan; what stands in the input stays there.
async function send(spokenText, {onDelta, responseLanguage, spoken = false, onTool, onSent, onToolEvents, onTextEnd, version, asText = false, literature = null, choice = null} = {}) {
  const own = choice?.chat || chat;
  const choiceFail = reason => ({ ok: false, error: reason || WAIT_FOR_ANSWER });
  if (openChats.busy(own) || own.holds > 0 || selectionBusy || chatMail.busy()) {
    if (own.holds) {
      if (own === chat) status.textContent = WAIT_FOR_ANSWER;
      else own.notice = [WAIT_FOR_ANSWER];
    }
    return choice ? choiceFail(own.holds ? WAIT_FOR_ANSWER : 'Dieses Gespräch wartet noch auf eine laufende Aktion.') : false;
  }
  const replaced = version
    ? document.querySelector(`#chat-history .msg[data-myai-message-id="${CSS.escape(version.of)}"]`) : null;
  if (version && (!replaced || !sessionId || !versionsOffered)) {
    status.textContent = 'Diese Nachricht ist nicht mehr geöffnet. Öffne den Chat und versuche es noch einmal.';
    return false;
  }
  if (!version && !literature && !choice && typeof spokenText === 'string' && input) {
    if (input.value.trim()) {
      saveVoiceDraft(spokenText);
      status.textContent = 'Sprachtext steht beim vorhandenen Entwurf. Bitte Eingabe prüfen und senden.';
      return false;
    }
    input.value = spokenText;
    input.dispatchEvent(new Event('input', {bubbles:true}));
  }
  const message = choice ? choice.text
    : version ? (version.answer ? questionOf(replaced)?.dataset.raw || 'Neue Antwort' : version.text)
    : literature ? 'Recherche starten' : input?.value || '';
  if (!message.trim()) return false;
  // Too long: the text stays in the input (and its draft); nothing goes out.
  if (messageTooLong(message)) { if (!version && !choice) input?.focus(); return false; }
  if (!version && !literature && !choice && typeof spokenText !== 'string' && !asText && commands?.handle(message)) return false;
  // A text that begins with „/“ and holds something like a key never goes out: not as a misspelt command
  // („/setup: …“), not edited, not as „Trotzdem senden“. It stays where it was typed.
  if (slashKey(message)) {
    if (version || choice || !commands) status.textContent = KEY_REFUSED;
    else commands.refuseKey();
    return false;
  }
  // The quote of the question: from the input for a new message, the one stored with it for a version.
  const quote = (literature || choice) ? null
    : (version ? (version.answer ? questionOf(replaced) : replaced)?.dataset.quote : quoteAsk.current()) || null;
  if (quote && !version && (viewedWork || !['standard', undefined].includes(window.__myaiGetMode?.()))) {
    status.textContent = 'Nachfragen zu einer Textstelle geht nur im normalen Chat. Wähle oben „Chat“ oder entferne das Zitat.';
    return false;
  }
  if (!version && !literature && !choice && !quote && routeWriting(message)) return false;
  // Its text stays in the input.
  if (openChats.full()) { status.textContent = TOO_MANY; return false; }
  // P1: the personality's own model must be known before an "@Name" message goes out.
  if (!choice && message.trimStart().startsWith('@')) {
    // Waiting for the models already counts as sending: a second click on „Neue Antwort“ does nothing.
    const release = holdChat();
    const known = await loadPersonaModels().catch(() => false);
    release();
    if (!known) {
      const failed = 'Die Modelle der Persönlichkeiten konnten nicht geladen werden. Bitte erneut senden.';
      if (own === chat) status.textContent = failed; else own.notice = [failed];
      return false;
    }
    // Another chat is on screen meanwhile: the message waits in the input of its own chat.
    if (own !== chat) return false;
    if (version && (!replaced.isConnected || !sessionId)) {
      status.textContent = 'Diese Nachricht ist nicht mehr geöffnet. Öffne den Chat und versuche es noch einmal.';
      return false;
    }
  }
  if (!version && !literature && !choice && window.__myaiGetMode?.() === 'perspectives') {
    const trimmed = message.trim();
    if (trimmed.length > MAX_QUESTION_CHARS) {
      status.textContent = `Für Perspektiven darf die Frage höchstens ${MAX_QUESTION_CHARS.toLocaleString('de-DE')} Zeichen lang sein (aktuell ${trimmed.length.toLocaleString('de-DE')}). Bitte kürzen.`;
      input?.focus();
      return false;
    }
    const history = document.querySelector('#chat-history');
    if (!history) return false;
    hideWelcomeScreen();
    const models = available.map(item => ({...item, label: providerLabel(item.provider)}));
    const canCompare = perspectivesReady(models).length >= 2;
    showPerspectives(history, trimmed, models, {onSetup: openProviderSetup});
    if (canCompare) {
      input.value = '';
      input.dispatchEvent(new Event('input', {bubbles: true}));
    }
    return canCompare;
  }
  const sendWork = version || literature ? null : (own === chat ? viewedWork : null);
  if (sendWork && (sendWork.state !== 'open' || sendWork.uncertain_action)) {
    status.textContent = sendWork.uncertain_action ? 'Bitte zuerst den unklaren Werkzeugausgang im Auftrag prüfen.' : 'Dieser Auftrag ist beendet. Für eine neue Aufgabe öffne einen neuen Chat.';
    return false;
  }
  // A new version is always a normal chat turn, whatever the input below is set to.
  // „Starten“ of a plan belongs to the Literaturrecherche, whatever the input below is set to by now.
  const modeNow = () => literature ? 'literature'
    : (version || choice) ? 'chat' : ({research: 'deep_research', literature: 'literature'})[window.__myaiGetMode?.()] || 'chat';
  const sendMode = modeNow();
  // P1: "@Analyst …" asks that personality, with its own model if it has one.
  const mention = sendMode === 'chat' && !choice ? mentionedPersona(message) : null;
  const mentionItem = mention?.provider ? available.find(item => item.provider === mention.provider && item.chat_ready) : null;
  const mentionTarget = mentionItem ? {provider:mentionItem.provider, model:mentionItem.model, base_url:mentionItem.base_url} : null;
  if (mention?.provider && !mentionTarget) {
    // Never quietly another model: a personality set to a model that is not ready does not answer.
    status.textContent = `${mention.persona.name} soll mit einem Modell antworten, das gerade nicht eingerichtet ist. Bitte unter Wissen und Verhalten → „Persönlichkeit“ → „Ändern“ prüfen.`;
    return false;
  }
  const hadProviders = available.length > 0;
  const targetForMode = () => mentionTarget || (sendMode === 'deep_research' && deepResearchRole
    ? {...deepResearchRole, model_role:'deep_research'} : currentChatModel(own));
  let sendTarget = targetForMode();
  let roleName = sendTarget?.model_role;
  let sendProvider = sendTarget?.provider || provider;
  if (sendMode === 'chat' && sendTarget && !mentionTarget) setChatModel(own, sendTarget);
  const sendSession = own.id;
  const startQuiet = Boolean(!sendSession && window.__myaiIsPendingQuiet?.());
  let streamSession = sendSession;
  const response_language = responseLanguage || document.querySelector('#myai-voice-language')?.value || 'de';
  // From here on the answer belongs to its chat, whichever one is on screen by then.
  const run = new ChatRun(own, {cancelUpload: () => files.cancelUpload(own.files)});
  const {signal} = run;
  own.run = run;
  own.question = message.trim().split('\n')[0].slice(0, 120);
  if (!own.id) own.pending = window.sessionModule?.getPendingChat?.() || null;
  if (spoken) voiceRun = run;
  run.replaces = version?.of || '';
  const onScreen = () => own === chat;
  // A note above the input of this chat; read there when the person comes back to it.
  const say = (...parts) => {
    const text = parts.map(part => part?.textContent ?? part ?? '').join('').trim();
    if (text) failReason = text;
    if (onScreen()) status.replaceChildren(...parts); else own.notice = parts;
  };
  let failReason = '';
  const said = () => (onScreen() ? status.textContent : own.notice.map(part => part.textContent ?? part).join(''));
  openChats.changed();
  refreshSendButton();
  say();
  // What the chat's surroundings say is read now; another chat may be on screen a moment later.
  const modeUnchanged = () => !onScreen() || Boolean(choice) || modeNow() === sendMode;
  const linked = linkedDocumentsReady;
  // Deep Research and the Literaturrecherche work with the typed request alone.
  const research = sendMode !== 'chat';
  const persona = research ? null : (mention?.persona || selectedPersona());
  // The questions MyAI asked back about a Literaturrecherche: this message is their answer.
  const literatureAnswer = sendMode === 'literature' && !literature
    ? openLiteratureQuestion(document.querySelector('#chat-history')) : '';
  // Show the question at once. The input is emptied without an input event,
  // so the saved draft keeps the text until the server has stored the turn.
  const welcomeWasVisible = !document.querySelector('#welcome-screen')?.classList.contains('hidden');
  // The replaced message and what followed it leave the page; the new turn takes their place.
  for (let node = version?.answer ? questionOf(replaced)?.nextSibling || replaced : replaced; node;) {
    const next = node.nextSibling; node.remove(); node = next;
  }
  const pendingLook = {question: !version?.answer, quote};
  const showTurn = () => {
    const turn = createLiveTurn(message, {...pendingLook, running: runningText});
    run.turn?.remove();
    run.turn = turn;
    if (onScreen()) turn.show();
    return turn;
  };
  const openCard = !version && onScreen() ? document.querySelector('#chat-history .ask-user-card') : null;
  own.openCard = null;
  showTurn().progress(version?.answer ? 'MyAI antwortet neu …' : 'Wird gesendet …');
  if (openCard) openCard.hidden = true;
  if (!version && !choice && input && input.value === message) {
    quoteAsk.take();
    composer?.sending(message);
    input.value = '';
    input.style.height = '';
  }
  const searchSettingsAtSend = searchSettingsRevision;
  const showSetup = detail => {
    if (searchSettingsRevision !== searchSettingsAtSend) say(searchKeySaved);
    else if (onScreen()) showSearchSetup(detail);
    else own.notice = searchSetupNote(detail);
  };
  const toolEvents = [];
  const cardEvents = [];
  let actionStarted = false;
  let neverSent = false;
  let preview;
  let saved = false;
  let streamEnded = false;
  let streamError = '';
  let savedIncomplete = false;
  let submittedTurnId;
  let existingReceipt = false;
  let recoveredOtherMessage = false;
  let asksBack = false;
  function acceptSavedTurn(id, savedMessage = message) {
    streamSession = id;
    const draft = draftKey(own);
    adoptChat(own, id);
    if (!saved && !version) {
      if (own.pendingTurn?.id === submittedTurnId) rememberPendingTurn(own, null);
      if (startQuiet && id) {
        window.__myaiMarkQuietChat?.(id, true);
        window.__myaiClearPendingQuiet?.();
      }
      if (!choice) {
        composer?.sent(draft, savedMessage, id);
        if (!sendSession) chatMail.adoptConversation(id, draft);
      }
    }
    if (onScreen()) showWorkInChat(id);
    if (!version && onScreen()) removeAskUserCards(document.querySelector('#chat-history'));
    saved = true;
  }
  // The stored turn takes the place of what was shown while it was written (on screen at least; the others read
  // it from the server when they come back). True once it is certain that it is stored.
  async function restoreSavedTurn() {
    // A version that saved nothing is undone by the server; the earlier one is shown again below.
    if (version && !saved) return false;
    let id = saved ? streamSession : run.sessionId;
    if ((!id || (!saved && !run.messageId)) && !submittedTurnId) return false;
    for (const delay of [0, 200]) {
      if (delay) await new Promise(resolve => setTimeout(resolve, delay));
      if (run.dropped) return false;
      const check = new AbortController();
      const timeout = setTimeout(() => check.abort(), 1000);
      let history;
      try {
        if ((!id || (!saved && !run.messageId)) && submittedTurnId) {
          const receipt = await turnReceipt(submittedTurnId, check.signal).catch(() => null);
          if (run.dropped) return false;
          if (!receipt) continue;
          id = receipt.session_id;
          run.messageId = receipt.user_message_id;
          existingReceipt = true;
        }
        history = await fetchAssistantHistory(id, {limit:50, signal:check.signal}).catch(() => null);
      } finally {
        clearTimeout(timeout);
      }
      if (run.dropped) return false;
      if (!Array.isArray(history?.messages)) continue;
      const storedUser = history.messages.find(item => item.role === 'user' && item.id === run.messageId);
      if (saved || storedUser) {
        recoveredOtherMessage = Boolean(existingReceipt && storedUser && storedUser.content !== composeQuote(quote, message));
        acceptSavedTurn(id, storedUser ? splitQuote(storedUser.content).question : message);
        if (!version && !choice) clearUploaded(own);
        run.turn = null;
        run.settling = true;
        if (onScreen()) await loadSession(id, {history});
        void window.sessionModule?.loadSessions();
        return true;
      }
    }
    return false;
  }
  function showUnavailableHistory() {
    if (!version && !choice) clearUploaded(own);
    if (onScreen()) window.sessionModule?.setCurrentSessionId(streamSession);
    void window.sessionModule?.loadSessions();
    const text = savedIncomplete ? (streamError || 'Die Teilantwort wurde gespeichert.')
      : streamEnded && !streamError ? 'Die Antwort wurde gespeichert.'
        : 'Dein Beitrag ist gespeichert. Die Antwort kann unvollständig sein.';
    if (onScreen()) preview.progress(`${text} Der Verlauf ist gerade nicht abrufbar. Öffne diesen Chat erneut.`);
  }
  try {
    await Promise.all([webPreferenceUpdate, linked]);
    signal.throwIfAborted();
    if ((!choice && !onScreen()) || !modeUnchanged()) throw new Error('Gespräch oder Modus hat sich geändert, bevor die Nachricht gesendet war. Bitte erneut senden.');
    const selection = window.__myaiGetContextSelection?.();
    const savedDocument = saveSelectedDocument(selection?.currentItem && selection.item?.kind === 'document' && !research
      ? selection.item.id || selection.item.uid : null);
    savedDocument.catch(() => {});
    await refreshProviders(signal);
    signal.throwIfAborted();
    if (!hadProviders && !sendTarget) {
      sendTarget = targetForMode();
      roleName = sendTarget?.model_role;
      sendProvider = sendTarget?.provider || provider;
      if (sendMode === 'chat' && sendTarget && !mentionTarget) setChatModel(own, sendTarget);
    }
    if (!modeUnchanged()) throw new Error('Anbieter, Gespräch oder Modus hat sich geändert. Bitte die Auswahl prüfen und erneut senden.');
    if ((sendTarget || targetForMode()) && !sameModel(targetForMode(), sendTarget)) throw new Error('Das Modell hat sich geändert. Bitte Auswahl prüfen und erneut senden.');
    if (roleName === 'deep_research' && !sendTarget.ready) {
      throw new Error('Das Recherchemodell ist gerade nicht verfügbar. Prüfe es unter Einstellungen → Modelle → „Für einzelne Aufgaben ein anderes Modell wählen“.');
    }
    if (!sendTarget) {
      failReason = 'Bitte wähle zuerst ein Modell aus.';
      // Without a model nothing was sent: no new chat appears, the text stays in the input, only the hint shows.
      if (onScreen()) { neverSent = !own.id; modelSelectionHint(); } else say(chatModelHint(own));
      return choice ? { ok: false, error: failReason } : false;
    }
    const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (research && !literature && (own.files.files.length || own.uploaded.length)) {
      throw new Error(`${sendMode === 'literature' ? 'Die Literaturrecherche' : 'Deep Research'} verwendet den Auftrag im Eingabefeld. Wechsle für Anhänge in den Chat-Modus.`);
    }
    await savedDocument;
    const context = await selectedContext(signal, research, selection);
    if (startQuiet && !sendSession) context.quiet = true;
    signal.throwIfAborted();
    // An edited message and a new answer keep the files of the question; new ones wait for the next message.
    if (!version && !literature && !choice && own.files.files.length) {
      const expected = own.files.files.length;
      const ids = await files.uploadPending({sessionId:sendSession, box:own.files});
      if (ids.length !== expected) {
        signal.throwIfAborted();
        throw new Error(own.files.error
          || 'Anhänge wurden nicht vollständig hochgeladen. Die Nachricht wurde nicht gesendet.');
      }
      own.uploaded.push(...ids.map(id => ({id, name:own.files.meta.find(item => item.id === id)?.name || 'Datei'})));
      if (onScreen()) renderUploaded();
    }
    signal.throwIfAborted();
    if (onScreen()) await saveSelectedDocument(context.document_id);
    signal.throwIfAborted();
    if (!modeUnchanged() || !sameModel(targetForMode(), sendTarget)) throw new Error('Anbieter, Gespräch oder Modus hat sich geändert. Die Nachricht wurde nicht gesendet. Bitte Auswahl und Anhänge prüfen.');
    context.web = context.web && getWebEnabled();
    const sentRole = targetForMode()?.model_role;
    const sendBody = {provider:sendProvider, message, session_id: sendSession, timezone, response_language, mode:sendMode,
        ...(sendTarget ? {model:sendTarget.model,base_url:sendTarget.base_url} : {}),
        // Read again: a model chosen elsewhere meanwhile leaves this chat its own, which is no longer the main model.
        ...(sentRole ? {model_role:sentRole} : {}),
        persona, context, attachments: version || literature || choice ? [] : own.uploaded.map(item => item.id),
        ...(choice?.cardChoice ? { card_choice: true } : {}),
        ...(literature ? {literature_start: literature.start, literature_confirmed: literature.confirmed === true,
          ...(literature.searches ? {literature_searches: literature.searches} : {})} : {}),
        ...(literatureAnswer ? {literature_answer: literatureAnswer} : {}),
        // CA2a: the marked passage the question is about; the server keeps it apart from the question.
        ...(quote && !version ? {quote} : {})};
    // The voice mode marks its own messages: the model answers for being read aloud.
    if (spoken && !sendWork && sendMode === 'chat') sendBody.spoken = true;
    if (!sendWork && sendMode === 'chat') sendBody.thinking = thinking();
    if (version) sendBody.new_version_of = version.of;
    else if (sendWork) Object.assign(sendBody, {request_id:crypto.randomUUID(), expected_revision:sendWork.revision, input:message});
    else {
      const fingerprint = JSON.stringify(sendBody);
      let previous = own.pendingTurn;
      // Without a fingerprint: remembered before the page was loaded again.
      if (previous && (previous.source !== sendSession || (previous.fingerprint ?? fingerprint) !== fingerprint)) previous = null;
      if (previous) {
        // Is that message saved and in view here, or has it become a stored version since, its turn is used up:
        // this message is a new one.
        const earlier = await turnReceipt(previous.id, AbortSignal.timeout(2000)).catch(() => null);
        if (earlier && (earlier.archived
          || document.querySelector(`#chat-history [data-myai-message-id="${CSS.escape(earlier.user_message_id)}"]`))) previous = null;
      }
      submittedTurnId = sendBody.client_turn_id = previous?.id ?? crypto.randomUUID();
      rememberPendingTurn(own, {id:submittedTurnId, source:sendSession, aside:own.detached, fingerprint});
    }
    const destination = sendWork ? `/api/myai/assistant/work/${encodeURIComponent(sendWork.id)}/run` : '/api/myai/assistant/chat';
    if (typeof onSent === 'function') onSent();
    const post = () => fetch(destination, {method:'POST', headers:{'Content-Type':'application/json'}, signal, body:JSON.stringify(sendBody)});
    // The same chat in a second window, or the last answer is just ending: the message waits for its turn.
    const {result, reader, first} = await openAnswer(post, {signal, waits: Boolean(submittedTurnId),
      onWait: () => run.turn?.progress('In diesem Chat entsteht gerade noch eine Antwort. Deine Nachricht kommt danach dran …')});
    if (!result.ok || !result.body) {
      let detail = 'Anfrage fehlgeschlagen. Bitte Anbieter und Modell prüfen.';
      try {
        const data = await result.json();
        if (data.detail?.code === braveKeyRequired) {
          showSetup(data.detail.message);
          return false;
        }
        if (data.detail?.code === 'OPENALEX_KEY_REQUIRED' && typeof data.detail.message === 'string') {
          if (onScreen()) showLiteratureSetup(data.detail.message.slice(0, 300), {always: true});
          else say(data.detail.message.slice(0, 300));
          return false;
        }
        if (typeof data.detail === 'string') detail = data.detail;
      } catch (_) {}
      if (sendWork && result.status === 409 && onScreen()) await loadSession(sendSession);
      say(detail);
      return;
    }
    preview = showTurn();
    const decoder = new TextDecoder();
    let ahead = first;
    let buffer = '', reply = '', researchFailure = '';
    let lastTool = '', projectCount = 0;
    let searchSetupRequired = false, searchSetupDetail = '', literatureSetup = '';
    while (true) {
      const part = ahead || await reader.read();
      ahead = null;
      buffer += decoder.decode(part.value || new Uint8Array(), {stream: !part.done});
      const lines = buffer.split('\n'); buffer = lines.pop();
      for (const line of lines) {
        if (line === 'data: [DONE]') { streamEnded = true; continue; }
        if (!line.startsWith('data: ')) continue;
        const data = JSON.parse(line.slice(6));
        if (run.dropped) continue;
        if (data.type === 'run_started') {
          run.sessionId = data.run_id;
          run.token = data.run_token;
          run.messageId = data.user_message_id;
          openChats.changed();
        }
        if (data.type === 'work_state' && data.data && onScreen()) {
          workPanel.update(data.data);
          if (data.data.id === sendWork?.id) viewedWork = data.data;
        }
        if (data.delta) {
          reply += data.delta;
          preview.delta(data.delta);
          if (onScreen() && typeof onDelta === 'function') onDelta(data.delta);
        }
        if (data.type === 'thinking' && typeof data.text === 'string') preview.thinking(data.text);
        if (data.type === 'model_progress' && typeof data.text === 'string') preview.progress(data.text);
        if (data.type === 'literature_setup' && typeof data.message === 'string') literatureSetup = data.message.slice(0, 300);
        if (data.error) streamError = data.error;
        if (data.type === 'context_receipt' && onScreen()) showContextReceipt(data.data);
        if (data.type === 'context_usage' && onScreen()) contextPanel.accept(data.data);
        if (data.type === 'context_compaction') {
          if (data.state === 'running') preview.progress('Ältere Nachrichten werden zusammengefasst …');
          else if (data.state === 'skipped') preview.progress('MyAI arbeitet mit dem bisherigen Verlauf weiter …');
          else if (data.state === 'done') preview.progress('Ältere Nachrichten zusammengefasst. MyAI antwortet …');
        }
        if (data.type === 'research_progress') {
          const names = {planning:'Deep Research plant …',searching:'Deep Research sucht …',reading:'Deep Research liest Quellen …',analyzing:'Deep Research wertet aus …',writing:'Deep Research schreibt den Bericht …'};
          preview.record(names[data.phase] || 'Deep Research arbeitet …');
        }
        if (data.type === 'tool_start' && typeof data.tool === 'string' && onScreen() &&
            typeof onTool === 'function') onTool(data.tool);
        if (data.type === 'tool_start' && Object.hasOwn(toolActivity, data.tool)) {
          if (['manage_todos', 'manage_calendar', 'manage_memory'].includes(data.tool)) actionStarted = true;
          if (data.tool === 'manage_documents' && /"action"\s*:\s*"(?:create|propose)"/.test(data.command)) actionStarted = true;
          // Befehle des Projekts in Folge sind eine Zeile, die sich mitzählt. Jeder Schritt steht einmal in der Liste
          // und zeigt am Ende denselben Text wie die gespeicherte Antwort (myaiToolSteps.js).
          if (data.tool === PROJECT_TOOL) projectCount = lastTool === PROJECT_TOOL ? projectCount + 1 : 1;
          preview.begin(data);
        }
        if (data.type === 'tool_start' && typeof data.tool === 'string') lastTool = data.tool;
        // E1: the cards this turn made (approvals, first-time questions, mail drafts) for the voice.
        if (data.type === 'tool_output' && (data.confirmation || data.mail_draft || data.reconnect)) cardEvents.push(data);
        // Shown at once; the saved answer takes the card over (renderHistoryPage).
        if (data.type === 'tool_output' && data.theme_preview && onScreen()) {
          const turn = document.querySelector('#chat-history .myai-live-turn');
          if (turn) mountThemeCards(turn, [data]);
        }
        if (data.type === 'tool_output' && data.coding_proposal && onScreen()) {
          const turn = document.querySelector('#chat-history .myai-live-turn');
          if (turn) mountCodingProposal(turn, {proposal: data.coding_proposal, onToast: text => uiModule.showToast(text)});
        }
        if (data.confirmation || data.ask_user || data.type === 'ask_user') asksBack = true;
        if (data.type === 'tool_output' && typeof data.chat_cards?.kind === 'string' && data.chat_cards.kind.startsWith('literature_')) {
          // The Literaturrecherche tells its own progress; its card is drawn with the saved answer.
          toolEvents.push(data);
          preview.finish(data);
        } else if (data.type === 'tool_output' && data.rejected) {
          preview.drop(data.tool);
          preview.progress('MyAI antwortet …');
        } else if (data.type === 'tool_output' && Object.hasOwn(toolActivity, data.tool)) {
          toolEvents.push(data);
          preview.finish(data);
          // An open document shows a new suggestion from the chat right away.
          if (data.proposal_document_id && onScreen()) window.documentModule?.showMyaiProposals?.(data.proposal_document_id);
          if (data.tool === 'manage_calendar' && data.exit_code === 0) {
            clearTimeout(calendarRefreshTimer);
            calendarRefreshTimer = setTimeout(() => window.dispatchEvent(new Event('calendar-refresh')), 600);
          }
          const [subject] = toolActivity[data.tool];
          const detail = data.tool === 'delegate_task' && typeof data.output === 'string' ? data.output.trim().slice(0, 400) : '';
          const failure = data.exit_code === 0 ? '' : (detail || `${subject} konnte nicht bearbeitet werden.`);
          if (sendMode === 'deep_research' && data.tool === 'delegate_task') researchFailure = failure;
          if (data.tool === PROJECT_TOOL) preview.progress(liveLine(toolActivity[data.tool][1], projectCount));
          else preview.progress(failure || `${subject} bearbeitet. MyAI antwortet …`);
          if (data.code === braveKeyRequired) {
            searchSetupRequired = true;
            if (data.exit_code && typeof data.output === 'string' && data.output.length <= 400) searchSetupDetail = data.output;
            showSetup(searchSetupDetail);
          } else if (data.tool === 'web_search' && data.exit_code === 0) searchSetupRequired = false;
          if (data.tool === 'search_literature' && data.code === 'OPENALEX_KEY_REQUIRED' && typeof data.output === 'string') {
            literatureSetup = data.output.slice(0, 300);
          }
        }
        if (data.type === 'turn_already_saved' && data.archived) {
          // The remembered turn belongs to a message that is a stored version by now: it is used up,
          // and what was typed goes back into the input.
          if (own.pendingTurn?.id === submittedTurnId) rememberPendingTurn(own, null);
          streamError = 'Das Senden hat nicht geklappt. Bitte noch einmal senden.';
        } else if (data.type === 'turn_already_saved') {
          run.sessionId = data.session_id;
          run.messageId = data.user_message_id;
          existingReceipt = true;
        } else if (data.session_id) {
          acceptSavedTurn(data.session_id);
          savedIncomplete = data.metadata?.stopped === true || data.metadata?.response_status === 'incomplete';
        }
      }
      if (part.done) break;
    }
    if (run.dropped) return false;
    if (!streamEnded) throw new Error('Verbindung unterbrochen.');
    run.finished = Boolean(saved && !savedIncomplete && !streamError);
    // The voice says the last words now; loading the saved conversation again takes a moment.
    if (onScreen() && typeof onTextEnd === 'function') onTextEnd(cardEvents.slice());
    const restored = (saved || existingReceipt) && await restoreSavedTurn();
    if (run.dropped) return false;
    if (saved && !restored) showUnavailableHistory();
    const createdDocument = toolEvents.findLast(event => event.created_document_id)?.created_document_id;
    if (restored && createdDocument && onScreen() && !signal.aborted) {
      void window.documentModule?.loadDocument(createdDocument, {isCurrent: onScreen});
    }
    if (!saved) {
      const failed = existingReceipt ? 'Die vorige Nachricht ist gespeichert. Der Verlauf ist gerade nicht abrufbar.'
        : streamError || researchFailure || 'Antwort unterbrochen. Deine Eingabe ist noch da.';
      failReason = failed;
      if (onScreen()) preview.progress(failed); else say(failed);
    }
    if (searchSetupRequired) {
      showSetup(searchSetupDetail);
      if (!saved || savedIncomplete || streamError || researchFailure) {
        return choice && (saved || existingReceipt) ? { ok: true } : choice ? { ok: false, error: failReason } : false;
      }
    } else if (saved || onScreen()) say(recoveredOtherMessage ? 'Die vorige Nachricht wurde wieder geöffnet. Deine neue Eingabe ist noch im Entwurf.'
      : streamError && saved && !savedIncomplete
      ? (toolEvents.length ? `${streamError} Bereits ausgeführte Aktionen stehen im Verlauf.`
        : actionStarted ? `${streamError} Die Aktion kann bereits gespeichert sein; bitte Verlauf und Eintrag prüfen.` : streamError)
      : (saved && !savedIncomplete ? researchFailure : ''));
    if (literatureSetup && !searchSetupRequired && saved && !streamError && !recoveredOtherMessage && onScreen()) {
      showLiteratureSetup(literatureSetup);
    }
    // E1: the voice reads only the cards of exactly this turn.
    if (typeof onToolEvents === 'function') onToolEvents(cardEvents.slice());
    if (choice) return { ok: Boolean(saved || existingReceipt), error: saved || existingReceipt ? '' : failReason };
    return saved && !streamError && !researchFailure ? reply : false;
  } catch (error) {
    if (run.dropped) return choice ? { ok: false, error: failReason } : false;
    if (signal.aborted && !submittedTurnId && !preview) return choice ? { ok: false, error: failReason || 'Antwort gestoppt.' } : false;
    if ((preview || submittedTurnId) && await restoreSavedTurn()) {
      return choice ? { ok: Boolean(saved || existingReceipt), error: '' } : false;
    }
    if (run.dropped) return choice ? { ok: false, error: failReason } : false;
    if (submittedTurnId && !preview) preview = showTurn();
    // In a chat that is not on screen the note waits above its input.
    const tell = text => { failReason = text; if (onScreen()) preview?.progress(text); else say(text); };
    const netText = /failed to fetch|networkerror|load failed/i.test(String(error?.message || ''))
      ? 'Verbindung zum Server fehlgeschlagen. Bitte erneut versuchen.'
      : (error?.message || 'Anfrage fehlgeschlagen. Bitte erneut versuchen.');
    if (saved && preview) {
      showUnavailableHistory();
    } else if (existingReceipt) {
      tell('Die vorige Nachricht ist gespeichert. Der Verlauf ist gerade nicht abrufbar.');
    } else if (actionStarted) {
      failReason = 'Verbindung unterbrochen. Die Aktion kann bereits gespeichert sein; bitte Verlauf und Eintrag prüfen.';
      if (onScreen()) preview?.progress('Antwort unterbrochen.');
      say(failReason);
    } else if (preview) {
      tell(error.name === 'AbortError' ? 'Antwort gestoppt.' : 'Verbindung unterbrochen. Der gespeicherte Verlauf konnte nicht bestätigt werden.');
    } else {
      failReason = netText;
      say(netText);
    }
    return choice ? { ok: Boolean(saved || existingReceipt), error: saved || existingReceipt ? '' : failReason } : false;
  }
  finally {
    if (!preview) {
      run.turn?.remove();
      if (welcomeWasVisible && onScreen() && !own.id) showWelcomeScreen();
    }
    if (version) {
      version.saved = saved;
      if (!saved && !run.dropped && onScreen()) {
        // Nothing took the place of the earlier version: it is shown again.
        const why = streamError || said() || 'Antwort unterbrochen. Der Chat ist wie vorher.';
        run.turn = null;
        await showEarlierVersion(sendSession);
        say(why);
      }
    } else if (!literature && !choice && !saved && !existingReceipt && !run.dropped) {
      // Not stored: the question goes back into the input of the same chat, with its quote.
      if (composer?.release(draftKey(own), message)) {
        if (onScreen()) quoteAsk.restore(quote); else own.quote ||= quote;
        own.unsent = !neverSent;
      }
    }
    if (neverSent) own.question = '';
    // Nothing was stored: the question stays open with what was chosen and typed, also after a chat switch.
    if (openCard && !saved && !existingReceipt && !run.dropped) {
      own.openCard = openCard;
      openCard.hidden = false;
      if (onScreen() && !openCard.isConnected) document.querySelector('#chat-history').append(openCard);
    }
    own.run = null;
    if (voiceRun === run) voiceRun = null;
    // Unseen until the person looks into this chat; what they stopped themselves is no news.
    if (!run.dropped && !run.stopped && !inView(own)) openChats.mark(own, !saved || streamError ? 'error' : asksBack ? 'waiting' : 'new');
    else openChats.changed();
    run.end();
    window.dispatchEvent(new CustomEvent('myai:reply-finished'));
    if (run.endChat) endChat(own);
    refreshSendButton();
  }
}
// The own message an answer on the page belongs to.
function questionOf(answer) {
  let node = answer.previousElementSibling;
  while (node && !node.classList.contains('msg-user')) node = node.previousElementSibling;
  return node;
}
// After a version turn that saved nothing: wait until the server has put the earlier version back.
async function showEarlierVersion(id) {
  let history = null;
  for (const delay of [0, 300, 700, 1500, 3000]) {
    if (delay) await new Promise(resolve => setTimeout(resolve, delay));
    if (sessionId !== id) return;
    history = await fetchAssistantHistory(id, {limit:50}).catch(() => null);
    if (history && !history.replacing) break;
  }
  if (sessionId !== id) return;
  await loadSession(id, history ? {history} : {}).catch(() => {});
}
// Open the chat again where the person is reading; ``messageId`` is brought into view if it is not.
async function reloadInPlace(id, messageId) {
  const box = document.querySelector('#chat-history');
  const top = box?.scrollTop ?? 0;
  await loadSession(id);
  if (!box || sessionId !== id) return;
  box.scrollTop = top;
  if (messageId) box.querySelector(`.msg[data-myai-message-id="${CSS.escape(messageId)}"]`)?.scrollIntoView({block:'nearest'});
}
async function versionRequest(path, body, fallback) {
  const response = await post(path, body);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : fallback);
  return data;
}
const DELETE_FAILED = 'Das Löschen hat nicht geklappt. Bitte versuche es noch einmal.';
function sendChoice(targetId, text, { cardChoice = false } = {}) {
  const targetChat = targetId ? openChats.byId(targetId) : chat;
  const answer = String(text || '').trim();
  if (!targetChat || !answer) return Promise.resolve({ ok: false, error: 'Bitte eine Antwort eingeben.' });
  return send(undefined, { choice: { chat: targetChat, text: answer, cardChoice } });
}
setAskUserHandler({
  activeSessionId: () => sessionId,
  isSessionRunning: targetId => {
    const target = targetId ? openChats.byId(targetId) : chat;
    // While the chat is summarized the card stays; a click then is turned down with a note.
    return Boolean(target && openChats.busy(target) && !target.run?.settling);
  },
  send: (text, { sessionId: targetId, cardChoice } = {}) => sendChoice(targetId, text, { cardChoice }),
});
connectChatVersions({
  offered: () => versionsOffered,
  busy: () => isBusy() || selectionBusy || chatMail.busy(),
  send: version => send(undefined, {version}),
  keepText(text) {
    if (input.value.trim()) return;
    input.value = text;
    input.dispatchEvent(new Event('input', {bubbles:true}));
  },
  otherModels() {
    const current = currentChatModel();
    return available.filter(item => item.configured).flatMap(item =>
      [...new Set([item.model, ...(item.models || [])].filter(Boolean))]
        .filter(model => !(current && current.provider === item.provider && current.model === model))
        .map(model => ({provider:item.provider, model, base_url:item.base_url, label:item.label})));
  },
  // „Neue Antwort mit anderem Modell“: the chat changes to that model and stays with it.
  async answerWithModel(messageId, choice) {
    const which = chat;
    setSelectionBusy(true);
    providerChoiceVersion++;
    try {
      await chooseChatModel(choice, choice.model);
    } catch (error) {
      status.textContent = error.message;
      return;
    } finally { setSelectionBusy(false); }
    if (which !== chat) return;
    const now = currentChatModel();
    if (now?.provider !== choice.provider || now.model !== choice.model) return;
    await send(undefined, {version:{of:messageId, answer:true}});
  },
  async rewrite(messageId, how) {
    const id = sessionId;
    const which = chat;
    const release = holdChat();
    try {
      await refreshProviders();
      const target = currentChatModel();
      if (!target) throw new Error(chatModelHint());
      const data = await versionRequest(
        `/api/myai/assistant/sessions/${encodeURIComponent(id)}/messages/${encodeURIComponent(messageId)}/rewrite`,
        {...target, how}, 'Das Modell hat nicht geantwortet. Bitte versuche es gleich noch einmal.');
      if (sessionId === id) await reloadInPlace(id, data.message_id);
      else openChats.mark(which, 'new');
    } finally {
      release();
      if (status.textContent === WAIT_FOR_ANSWER) status.textContent = '';
    }
  },
  documentsAllowed,
  async saveDocument(messageId) {
    const shown = answersShown.get(messageId);
    if (!shown) throw new Error('Diese Antwort ist nicht mehr geöffnet. Öffne den Chat noch einmal.');
    await saveAnswerDocument(shown.message, shown.question);
  },
  // CA2b „Löschen“: first what would go, then the deletion itself; the chat is drawn anew from what is stored.
  async deletion(messageId) {
    const response = await fetch(
      `/api/myai/assistant/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/deletion`);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : DELETE_FAILED);
    return data;
  },
  // ``found`` is what the question named: exactly that goes, or nothing if the chat changed meanwhile.
  async remove(messageId, found) {
    const id = sessionId;
    setSelectionBusy(true);
    try {
      const response = await fetch(
        `/api/myai/assistant/sessions/${encodeURIComponent(id)}/messages/${encodeURIComponent(messageId)}`,
        {method: 'DELETE', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({message_ids: found.message_ids, versions: found.versions})});
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : DELETE_FAILED);
      if (sessionId === id) await reloadInPlace(id);
      // The chat may be called after another question now.
      void window.sessionModule?.loadSessions();
    } catch (error) {
      // The chat may have changed meanwhile (another device): show what is there now.
      if (sessionId === id) await reloadInPlace(id).catch(() => {});
      throw error;
    } finally { setSelectionBusy(false); }
  },
  async showVersion(versionId) {
    const id = sessionId;
    setSelectionBusy(true);
    try {
      const data = await versionRequest(
        `/api/myai/assistant/sessions/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}/show`,
        {}, 'Die Fassung ließ sich nicht zeigen. Bitte versuche es noch einmal.');
      if (sessionId === id) await reloadInPlace(id, data.message_id);
    } catch (error) {
      // The chat may have changed meanwhile (another device): show what is there now.
      if (sessionId === id) await reloadInPlace(id).catch(() => {});
      throw error;
    } finally { setSelectionBusy(false); }
  },
});
// ---------------------------------------------------------------- Several chats open at once

// The chat on screen is read: nothing in it is news any more.
const inView = which => which === chat && !document.hidden && (document.body.dataset.myaiWorkspace || 'chat') === 'chat';
function chatSeen() {
  if (chat.mark && inView(chat)) openChats.mark(chat, '');
}
window.addEventListener('myai:workspace-changed', () => setTimeout(chatSeen));
document.addEventListener('visibilitychange', chatSeen);

// A new chat got its id with its first stored answer.
function adoptChat(which, id) {
  if (which.id === id) return;
  openChats.adopt(which, id);
  storeChatModel(which);
  if (which !== chat) return;
  sessionId = id;
  rememberLastChat(id);
  sessionStorage.setItem('myai-assistant-session', id);
}

// From now on the composer, its notes and its settings are those of ``next``; those of the chat before stay with it.
function showChat(next) {
  if (next === chat) return;
  voiceRun = null;  // its answer goes on, only the voice mode ends
  preserveVoiceDraft();
  closeChatMail();
  leaveDocuments(chat);
  const before = chat;
  before.quote = quoteAsk.take();
  before.notice = shownModelHint && status.textContent === shownModelHint ? [] : [...status.childNodes];
  before.mode = window.__myaiGetMode?.() || 'standard';
  before.unsent = Boolean(before.quote || before.uploaded.length || before.files.files.length || (input?.value || '').trim());
  // A new chat whose message is on its way leaves the place of the next new chat.
  if (!next.id) for (const other of openChats.all()) {
    if (other === next || other.id || other.detached || !openChats.busy(other)) continue;
    composer?.detach(other.key);
    chatMail.setAside(other.key);
    other.detached = true;
    if (other.pendingTurn) rememberPendingTurn(other, {...other.pendingTurn, aside: true});
  }
  chat = next;
  sessionId = chat.id;
  openChats.show(chat);
  chat.files ||= files.createBox();
  files.useBox(chat.files);
  renderUploaded();
  quoteAsk.show(chat.quote);
  status.replaceChildren(...chat.notice);
  if ((window.__myaiGetMode?.() || 'standard') !== (chat.mode || 'standard')) window.__myaiSelectMode?.(chat.mode || 'standard');
  composer?.show(draftKey(chat));
  messageTooLong();
  viewedWork = null;
  versionsOffered = false;
  showChatModel();
  refreshPicker();
  refreshSendButton();
}

// A chat that has no id yet: an empty one, or one whose first answer is being written.
function showUnsavedChat(next) {
  navigationVersion++;
  showChat(next);
  window.sessionModule?.setCurrentSessionId(null, {clearPending: true, pending: next.pending});
  sessionStorage.removeItem('myai-assistant-session');
  workPanel.show(null);
  void refreshLinkedDocuments(null);
  document.querySelector('#chat-history')?.replaceChildren();
  contextUsed.textContent = '';
  if (next.run?.turn) next.run.turn.show();
  else if (next.writingText) showWriting(next.writingText);
  else showWelcomeScreen();
  contextPanel.clear();
  window.__myaiRefreshContext?.();
  window.__myaiRefreshContextUsage?.();
}

// „Neuer Chat“. ``pending``: the project it is started in. Answers in other chats go on.
// ``apart``: really empty, next to a new chat in which something is already begun.
function startNewChat(pending = null, {apart = false} = {}) {
  const next = apart ? openChats.apart() : openChats.fresh();
  if (apart) { composer?.aside(next.key); chatMail.aside(next.key); }
  next.pending = pending;
  next.mode = 'standard';
  next.notice = [];
  const presetUploaded = Array.isArray(pending?.uploaded)
    ? pending.uploaded.filter(item => item?.id && item?.name).map(item => ({id: String(item.id), name: String(item.name)}))
    : [];
  if (next === chat) {
    quoteAsk.clear();
    chat.uploaded = presetUploaded;
    renderUploaded();
    rememberPendingTurn(chat, null);
    preserveVoiceDraft();
    closeChatMail();
    status.textContent = '';
    // O1 CH8: a new chat is an ordinary chat; Literaturrecherche, Deep Research or Perspektiven end with the old one.
    if (window.__myaiGetMode?.() && window.__myaiGetMode() !== 'standard') window.__myaiSelectMode?.('standard');
  } else {
    next.uploaded = presetUploaded;
  }
  showUnsavedChat(next);
}

// „Neuer Chat“, wo immer man gerade ist: ein leerer Chat außerhalb jedes Projekts steht vorn. Die Ansicht „Projekt“,
// die Bereiche (Mail, Kalender …) und die Fenster im Chat hören auf dieses Ereignis und machen ihm Platz.
function openNewChat() {
  startNewChat();
  window.dispatchEvent(new CustomEvent('myai:session-changed', {detail: {id: null, project: '', shown: true}}));
}

window.__myaiNewProjectChat = pending => {
  startNewChat(pending, {apart: true});
  window.dispatchEvent(new CustomEvent('myai:session-changed', {detail: {id: null, project: pending.project, shown: true}}));
};

// Reiter, Handy-Blatt und Seitenleiste zeigen einen offenen Chat.
window.__myaiShowChat = key => {
  const next = openChats.byKey(key);
  if (!next || next === chat) return;
  if (next.id) { void window.sessionModule?.selectSession(next.id); return; }
  showUnsavedChat(next);
  window.dispatchEvent(new CustomEvent('myai:session-changed', {detail: {id: null, project: next.pending?.project || '', shown: true}}));
};
// „Beenden und neuen Chat starten“ (gesprochen „Gespräch beenden“).
function endChat(which) {
  openChats.close(which);
  if (which === chat) startNewChat();
}
// Says how it ended (ChatRun.stop), so the voice can tell when a last action is uncertain.
async function stopVoiceReply() {
  const run = voiceRun;
  if (!run) return 'finished';
  // A known run can have saved the original message while being stopped.
  // Let send() reconcile it before trying the spoken correction.
  if (!run.known) run.dropped = true;
  let outcome = 'unknown';
  try {
    if (run.known) outcome = await run.stop();
    // No longer running there: its last words are usually on the way already.
    if (run.known && outcome === 'unknown') await Promise.race([run.ended, new Promise(resolve => setTimeout(resolve, 2000))]);
  } finally {
    run.controller.abort();
    await run.ended;
  }
  return outcome === 'unknown' && run.finished ? 'finished' : outcome;
}
endButton.addEventListener('click', async () => {
  const ending = chat;
  const run = ending.run;
  if (!ending.id || endButton.disabled) return;
  if (run && !run.sessionId) { status.textContent = 'Der Versand wird vorbereitet. Bitte kurz warten und es dann noch einmal versuchen.'; return; }
  endButton.disabled = true;
  try {
    await workPanel.endConversation(ending.id);
    if (ending !== chat || run !== ending.run) return;
    if (run) { run.endChat = true; await run.stop(); }
    else endChat(ending);
  } catch (error) {
    if (run) run.endChat = false;
    if (ending === chat) status.textContent = error.message;
  } finally { endButton.disabled = false; }
});
document.querySelector('#chat-form')?.addEventListener('submit', event => { event.preventDefault(); event.stopImmediatePropagation(); send(); }, true);
input?.addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); event.stopImmediatePropagation(); send(); }
}, true);
async function loadSession(id, {history} = {}) {
  const version = ++navigationVersion;
  const open = openChats.byId(id);
  // Its first answer is being written: there is nothing stored to load yet.
  if (open && !open.id) { showUnsavedChat(open); return; }
  let data, run;
  try {
    // An answer that ended meanwhile is part of what is stored: read it again.
    do {
      run = openChats.byId(id)?.run;
      data = history ?? await fetchAssistantHistory(id, {limit:50});
      if (version !== navigationVersion) return;
    } while (!history && run && run !== openChats.byId(id)?.run);
  } catch (error) {
    if (version !== navigationVersion) return;
    throw error;
  }
  showChat(openChats.open(id));
  openChats.rename(window.sessionModule?.getSessions?.() || []);
  run = chat.run;
  rememberLastChat(id);
  viewedWork = data.saved_work || null;
  versionsOffered = data.replaceable === true;
  sessionStorage.setItem('myai-assistant-session', id);
  window.sessionModule?.setCurrentSessionId(id);
  const box = document.querySelector('#chat-history');
  box.replaceChildren();
  answersShown.clear();
  hideWelcomeScreen();
  renderHistoryPage(run ? run.before(data.messages) : data.messages, id, box, data.folder, data.compaction, data.role_before);
  addOlderHistoryButton(id, box, data.next_before, version);
  showWorkInChat(id);
  run?.turn?.show();
  // The same question again: the card from before takes its place, with what was typed into it.
  const asked = box.querySelector('.ask-user-card');
  const question = card => card.querySelector('.ask-user-question')?.textContent;
  if (asked && chat.openCard && question(asked) === question(chat.openCard)) asked.replaceWith(chat.openCard);
  if (chat.writingText) showWriting(chat.writingText);
  const lastUser = [...data.messages].reverse().find(message => message.role === 'user');
  showContextReceipt(lastUser?.metadata?.context_receipt);
  window.__myaiRefreshContext?.();
  window.__myaiRefreshContextUsage?.();
  void refreshLinkedDocuments(id);
}

// The page was loaded again in the middle of an answer: what was stored of it meanwhile is shown, and its question
// leaves the draft. ``turn``: {id, source}, the chat it was sent from (null: a new one).
async function recoverReloadedTurn(turn) {
  const view = navigationVersion;
  const signal = AbortSignal.timeout(2000);
  const receipt = await turnReceipt(turn.id, signal);
  if (!receipt) return;
  const sender = openChats.all().find(other => other.pendingTurn === turn);
  const used = () => { if (sender) rememberPendingTurn(sender, null); };
  // Saved, and replaced by another version since: nothing is missing, the remembered turn is used up.
  if (receipt.archived) { used(); return; }
  const history = await fetchAssistantHistory(receipt.session_id, {limit:50, signal});
  const sent = history.messages.find(item => item.role === 'user' && item.id === receipt.user_message_id);
  if (!sent) return;
  const message = splitQuote(sent.content).question;
  const onScreen = () => sender === chat && sessionId === turn.source && navigationVersion === view && !isBusy();
  if (onScreen()) await composer?.show(turn.source);
  used();
  if (!onScreen()) {
    await composer?.settle(turn.source, message);
    openChats.mark(openChats.open(receipt.session_id), 'new');
  } else {
    if (!turn.source) {
      adoptChat(chat, receipt.session_id);
      chatMail.adoptConversation(receipt.session_id);
    }
    composer?.sent(turn.source, message, receipt.session_id);
    await loadSession(receipt.session_id, {history});
  }
  void window.sessionModule?.loadSessions();
}

function addOlderHistoryButton(id, box, before, version) {
  if (!before) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'session-show-more-btn';
  button.textContent = 'Ältere Nachrichten laden';
  box.prepend(button);
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      const data = await fetchAssistantHistory(id, {limit:50, before});
      if (version !== navigationVersion || sessionId !== id) return;
      button.remove();
      const existing = [...box.childNodes];
      const first = box.firstElementChild;
      const previousTop = first?.getBoundingClientRect().top;
      box.replaceChildren();
      const lastQuestion = renderHistoryPage(data.messages, id, box, data.folder, data.compaction, data.role_before);
      // The older page cannot still be waiting for an answer from this chat.
      box.querySelectorAll('.ask-user-card').forEach(card => card.remove());
      // The request of a research report stays as it is, also when the report was loaded first.
      if (existing.find(node => node.classList?.contains('msg'))?.dataset.myaiVersionLimit === 'all') {
        lastQuestion.forEach(part => limitVersionActions(part, 'all'));
      }
      box.append(...existing);
      addOlderHistoryButton(id, box, data.next_before, version);
      if (first) box.scrollBy(0, first.getBoundingClientRect().top - previousTop);
    } catch (error) {
      status.textContent = error.message;
      button.disabled = false;
    }
  });
}

function appendReportFollowUp(wrap, reportId, id) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'session-show-more-btn myai-report-follow-up';
  button.textContent = 'Im neuen Chat nachfragen';
  button.addEventListener('click', async () => {
    if (isBusy() || selectionBusy || sessionId !== id) return;
    button.disabled = true;
    setSelectionBusy(true);
    const version = navigationVersion;
    try {
      const response = await post(`/api/myai/assistant/sessions/${encodeURIComponent(id)}/reports/${encodeURIComponent(reportId)}/follow-up`, {});
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Folgechat konnte nicht erstellt werden.');
      if (version === navigationVersion) {
        await loadSession(result.id);
        if (sessionId === result.id) {
          status.textContent = 'Bericht kopiert. Du kannst jetzt eine Frage dazu stellen.';
          input?.focus();
        }
      }
      await window.sessionModule?.loadSessions();
    } catch (error) {
      if (sessionId === id) status.textContent = error.message;
    } finally {
      button.disabled = false;
      setSelectionBusy(false);
    }
  });
  wrap.append(button);
}

// The saved answers of the open chat with the question each one answers, for „Als Dokument speichern“.
const answersShown = new Map();

// A document title from the answer: its first heading, else the question it answers, else its first line.

// B1 / CA2a: an answer becomes a document with its sources: the research report's button and
// „Als Dokument speichern“ under ··· of every answer go this one way.
async function saveAnswerDocument(message, question = '') {
  const metadata = message.metadata || {};
  const seen = new Set();
  const sources = [...(metadata.research_sources || []), ...(metadata.web_sources || [])]
    .filter(source => source && typeof source.url === 'string' && source.url.startsWith('https://')
      && !seen.has(source.url) && seen.add(source.url))
    .map(source => `- [${String(source.title || source.url).replace(/[\[\]]/g, '').replace(/\s+/g, ' ').trim()}](${
      source.url.replace(/\(/g, '%28').replace(/\)/g, '%29').replace(/\s/g, '%20')})`);
  const text = String(message.content || '').trim();
  const title = answerTitle(text, question, `Antwort von ${assistantName()}`);
  // A chart that cannot be drawn or uploaded must not cost the answer itself.
  let charts = '';
  let chartsMissing = false;
  try {
    charts = await documentCharts(metadata.charts, uploadImage);
  } catch (error) {
    console.error('Chart picture failed:', error);
    chartsMissing = true;
  }
  const body = text + charts;
  const response = await post('/api/document', {title, language: 'markdown',
    content: sources.length ? `${body}\n\n## Quellen\n${sources.join('\n')}\n` : body});
  const saved = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof saved.detail === 'string' ? saved.detail : 'Das Dokument ließ sich nicht speichern.');
  uiModule.showToast(`„${saved.title || title}“ ist ${chartsMissing ? 'ohne Grafik ' : ''}in Dokumenten gespeichert.`, {leadingIcon: 'check', duration: 8000, action: 'Öffnen',
    onAction: () => window.documentModule?.loadDocument(saved.id, {isCurrent: () => true})});
  return saved;
}

function appendReportDocument(wrap, message, question) {
  if (!documentsAllowed()) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'session-show-more-btn myai-report-document';
  button.textContent = 'Als Dokument speichern';
  button.addEventListener('click', async () => {
    button.disabled = true;
    try {
      await saveAnswerDocument(message, question);
    } catch (error) {
      uiModule.showError(error.message);
    } finally {
      button.disabled = false;
    }
  });
  wrap.append(button);
}

// The shared files from the shell, each handed out once.
async function takeSharedFiles(share) {
  const received = [];
  for (let index = 0; index < share.files.length; index++) {
    const item = share.files[index] || {};
    try {
      const response = await fetch(`/myai/android/shared/${share.token}/${index}`, {cache: 'no-store'});
      if (!response.ok) throw new Error(String(response.status));
      const blob = await response.blob();
      received.push(new File([blob], plainSharedName(item.name, index), {type: blob.type || item.type || ''}));
    } catch (_) {}
  }
  return {received, missing: share.files.length - received.length};
}
// „In Dokumente“: PDFs as they are, photos together as one PDF; then Dokumente opens.
async function keepSharedFiles(share, text) {
  uiModule.showToast('Wird in Dokumente gespeichert …', 60000);
  const {received, missing} = await takeSharedFiles(share);
  let kept = [], failed = received.map(file => file.name);
  if (received.length) {
    try {
      const { keepAsDocuments } = await import('./myaiScan.js?v=20261223v51');
      ({kept, failed} = await keepAsDocuments(received));
    } catch (_) {}
  }
  if (kept.length) document.querySelector('#myai-primary-nav [data-myai-workspace="documents"]')?.click();
  if (failed.length || missing) {
    const what = failed.length === 1 && !missing ? `„${failed[0]}“ konnte` : kept.length ? 'Ein Teil konnte' : 'Das Geteilte konnte';
    uiModule.showError(`${what} nicht in Dokumente gespeichert werden. Bitte noch einmal teilen.`);
    return;
  }
  const said = `${kept.length === 1 ? `„${kept[0].title}“ ist` : `${kept.length} Dokumente sind`} gespeichert.`;
  uiModule.showToast(text ? `${said} Der Text dazu wurde nicht übernommen.` : said, {leadingIcon: 'check', duration: 8000,
    ...(kept.length === 1 ? {action: 'Öffnen', onAction: () => window.documentModule?.loadDocument(kept[0].id, {isCurrent: () => true})} : {})});
}
// ``roleBefore``: who wrote the message before this page (the server says so for a page that is not
// the start of the chat). Returns the parts of the own message the page ends with, if it ends with one.
function renderHistoryPage(messages, id, box, folder, compaction = null, roleBefore = null) {
  let mailRequest = '';
  let questionParts = [];
  let question = '';
  for (const message of messages) {
    if (message.role === 'user') {
      const text = typeof message.content === 'string' ? splitQuote(message.content).question : '';
      question = text;
      mailRequest = /\b(?:mail|e-?mail)\b/iu.test(text)
        && /\b(?:schreib(?:e|en)?|formulier(?:e|en)?|entwirf|verfass(?:e|en)?|sende|draft|write|compose|send)\b/iu.test(text) ? text : '';
    }
    const incomplete = message.metadata?.stopped === true || message.metadata?.response_status === 'incomplete';
    // MyAI renders the saved reason in the message. The inherited Continue
    // control assumes the older composer and can overwrite an unsent draft.
    let metadata = incomplete ? {...message.metadata, stopped:false} : message.metadata;
    // MyAI saved one combined answer, even when tool calls occupied several rounds.
    const rounds = metadata?.round_texts;
    if (rounds?.length === 2 && rounds[0] === '' && rounds[1] === message.content && metadata?.tool_events?.length) {
      metadata = {...metadata, tool_events: metadata.tool_events.map(event => ({...event, round:1}))};
    }
    // Literatur 2: the plan and the run of the Literaturrecherche are no steps of the model; their cards follow below.
    if (literatureCard(metadata?.tool_events)) {
      metadata = {...metadata, tool_events: metadata.tool_events
        .filter(event => !String(event?.chat_cards?.kind || '').startsWith('literature_'))};
    }
    // Show when the message was written, not when the chat was opened.
    if (message.timestamp) metadata = {...metadata, timestamp:message.timestamp};
    // PE5: an answer of a personality is headed with its name instead of „MyAI“ (one header, not two).
    if (message.role === 'assistant' && typeof message.metadata?.persona_name === 'string' && message.metadata.persona_name) {
      metadata = {...metadata, character_name:message.metadata.persona_name};
    }
    if (message.role === 'user' && message.metadata?.by_myai) {
      const note = document.createElement('p');
      note.className = 'myai-went-on';
      note.textContent = 'Hier ging es weiter.';
      box.append(note);
      continue;
    }
    const drawnBefore = box.lastElementChild;
    const photoSearch = savedSearch(message);
    const wrap = addMessage(message.role, photoSearch ? PHOTO_HEADING : message.content,
      undefined, metadata, {sessionId: id});
    if (message.role === 'user') foldPlannedRequest(wrap, message.content);
    if (wrap && message.id) {
      wrap.dataset.myaiMessageId = message.id;
      // An answer with steps is drawn in several parts; the buttons sit on one of them.
      const parts = [];
      for (let node = drawnBefore ? drawnBefore.nextElementSibling : box.firstElementChild; node; node = node.nextElementSibling) {
        if (node.classList.contains('msg')) { node.dataset.myaiMessageId = message.id; parts.push(node); }
      }
      if (message.role === 'user') questionParts = parts;
      // A research report and its request stay as they are; an answer that follows no own message
      // (a second answer, a line that starts the chat) has no question to answer anew.
      else if (message.metadata?.research === true || photoSearch || literatureCard(message.metadata?.tool_events)) {
        [...questionParts, ...parts].forEach(part => limitVersionActions(part, 'all'));
      }
      else if (roleBefore !== 'user') parts.forEach(part => limitVersionActions(part, 'answer'));
      mountVersionNav(parts.find(part => part.querySelector(':scope > .msg-footer')) || wrap, message.versions);
    }
    if (message.role !== 'user') questionParts = [];
    if (message.role === 'assistant' && message.id) answersShown.set(message.id, {message, question: roleBefore === 'user' ? question : ''});
    roleBefore = message.role;
    // An answer that reached its step limit goes on with one click, while it is the last one.
    if (wrap && message.role === 'assistant' && message.metadata?.can_continue === true && message === messages.at(-1)) {
      const onward = document.createElement('button');
      onward.type = 'button';
      onward.className = 'myai-answer-continue';
      onward.textContent = 'Weiter';
      onward.addEventListener('click', () => {
        onward.remove();
        void sendChoice(id, 'Weiter');
      });
      wrap.append(onward);
    }
    if (incomplete && message.role === 'assistant' && wrap && message.metadata?.can_continue !== true
        && !/Antwort abgebrochen; der gespeicherte Text kann unvollständig sein\.|Antwort gestoppt\./.test(String(message.content))
        && !literatureCard(message.metadata?.tool_events)) {
      const notice = document.createElement('p');
      notice.textContent = 'Antwort unterbrochen.';
      wrap.append(notice);
    }
    if (wrap && message.id && message.role === 'assistant' && message.metadata?.research === true) {
      appendReportFollowUp(wrap, message.id, id);
      appendReportDocument(wrap, message, question);
    }
    // Literatur 2: a finished literature report can be kept as a document, like a research report.
    if (wrap && message.id && message.role === 'assistant' && !incomplete && isLiteratureReport(message.metadata)) {
      appendReportDocument(wrap, message, '');
    }
    if (wrap && folder && message.id && message.role === 'assistant' && !incomplete && !message.metadata?.mail_query && !photoSearch
        && typeof message.content === 'string' && message.content.trim()) {
      // B2: not a button under every answer, but an entry in the ··· of the answer.
      let saving = false;
      wrap._myaiMoreActions = [{id: 'project-source', icon: '\u2295', title: 'Als Projektquelle speichern',
        offered: () => !saving && !wrap.dataset.myaiProjectSource, async handler() {
          saving = true;
          try {
            await window.__myaiSaveProjectAnswer(folder, message.id);
            wrap.dataset.myaiProjectSource = 'saved';
            uiModule.showToast('In Projektquellen gespeichert.');
          } catch (error) {
            uiModule.showError(error.message);
          } finally {
            saving = false;
          }
        }}];
    }
    if (wrap && message.role === 'assistant') {
      const isActive = () => sessionId === id && wrap.isConnected;
      mountCharts(wrap, message);
      mountTodoCards(wrap, message.metadata?.tool_events, {isActive});
      mountConfirmations(wrap, message.metadata?.tool_events, {isActive});
      mountFileCards(wrap, message.metadata?.tool_events, {isActive});
      mountCalendarCards(wrap, message.metadata?.tool_events, {isActive});
      mountThemeCards(wrap, message.metadata?.tool_events, {messageId: message.id, latest: message === messages.at(-1)});
      for (const event of message.metadata?.tool_events || []) {
        if (event?.coding_proposal) mountCodingProposal(wrap, {proposal: event.coding_proposal, onToast: text => uiModule.showToast(text)});
      }
      // Literatur 3: works of a stored, complete answer can go into the collection of the chat's project.
      const collect = message.id && !incomplete ? literatureCollector({sessionId: id, messageId: message.id, isActive}) : null;
      mountLiteratureCards(wrap, message.metadata?.tool_events, {collect});
      mountLiteratureReview(wrap, message, {isActive, collect, start: (start, confirmed, searches) => send(undefined, {literature: {start, confirmed, searches}})});
      mountPhotoCards(wrap, message, {isActive});
      mountPackageViewCards(wrap, message.metadata?.tool_events, {isActive});
      mountTableCards(wrap, message.metadata?.tool_events, {isActive});
      mountChangeUndo(wrap, message.metadata?.tool_events, {isActive});
      mountSelfReport(wrap, message, {isActive, openSettings: openSettingsTab, openMail: openMailConnectionSettings});
      // An automation's result: „Passt so“ / „Bitte anders …“ under it.
      const automation = message.metadata?.automation;
      if (message.id && typeof automation?.id === 'string') {
        mountAutomationFeedback(wrap, {scheduleId: automation.id, title: String(automation.title || ''),
          messageId: message.id, feedback: automation.feedback || null, isActive});
      }
      // „Antworten“ in einer kleinen Mailliste geht denselben Weg wie im Mailfenster; gesendet wird erst nach „Senden“ und der Bestätigung dort.
      const replyMail = async ({accountId, messageId, subject}) => {
        if (!isActive() || isBusy() || selectionBusy || chatMail.busy()) return;
        await window.__myaiSelectMode?.('mail');
        if (isActive()) await chatMail.open({mode: 'reply', accountId, replyTo: messageId, subject, own: true});
      };
      mountMiniMail(wrap, message.metadata?.tool_events, {isActive, reply: replyMail});
      mountMailDrafts(wrap, message.metadata?.tool_events, {isActive, async open(draft) {
        if (!isActive() || isBusy() || selectionBusy || chatMail.busy()) return;
        await window.__myaiSelectMode?.('mail');
        if (isActive()) await chatMail.fillChatDraft({recipient: draft.to, subject: draft.subject, body: draft.body,
          accountId: draft.account_id, note: draft.note,
          replyTo: typeof draft.reply_to_message_id === 'string' ? draft.reply_to_message_id : undefined});
      }});
      // A draft MyAI prepared has its own card; the answer's words are then no mail of their own.
      mountMailCards(wrap, message, {mailRequest: mailDrafts(message.metadata?.tool_events).length ? '' : mailRequest, isActive, chatModel: currentChatModel, replyMail,
        async editDraft(draft) {
          if (!isActive() || isBusy() || selectionBusy || chatMail.busy()) return;
          await window.__myaiSelectMode?.('mail');
          if (isActive()) await chatMail.fillChatDraft(draft);
        },
        openMail(accountId, messageId, draft) {
          if (!isActive()) return;
          if (messageId) openManagedMailSource(accountId, messageId, draft);
          else openMailConnectionSettings();
        },
      });
      mailRequest = '';
    }
    // U5c: mark where older messages were summarized for the model.
    if (compaction && message.id === compaction.through_id) box.append(compactionNotice(compaction));
  }
  refreshLiteraturePlans(box);
  return questionParts;
}
window.addEventListener('myai:session-changed', event => {
  if (event.detail?.shown) return;
  const id = event.detail?.id ?? null;
  if (id !== sessionId) {
    voiceRun = null;
    preserveVoiceDraft();
  }
  if (!id) { startNewChat(window.sessionModule?.getPendingChat?.()); return; }
  loadSession(id).catch(() => {
    openChats.show(chat);
    window.sessionModule?.setCurrentSessionId(sessionId);
    document.querySelectorAll('.list-item.active-session').forEach(item => item.classList.remove('active-session'));
    if (sessionId) document.querySelector(`.list-item[data-session-id="${CSS.escape(sessionId)}"]`)?.classList.add('active-session');
    status.textContent = 'Gespräch konnte nicht geöffnet werden.';
  });
});
// Names, and chats that were deleted elsewhere since they were opened here.
const uncheckedChats = new Set(openChats.all().map(other => other.id).filter(id => id && id !== sessionId));
window.addEventListener('myai:sessions-updated', () => {
  const listed = window.sessionModule?.getSessions?.() || [];
  openChats.rename(listed);
  for (const id of uncheckedChats) {
    uncheckedChats.delete(id);
    if (listed.some(item => String(item.id) === id)) continue;
    fetch(`/api/myai/assistant/sessions/${encodeURIComponent(id)}`, {method: 'HEAD'})
      .then(response => { if (response.status === 404) openChats.forget(id); }).catch(() => {});
  }
});
let releaseCompacting = () => {};
const contextPanel = initMyaiContext({status, afterCompact:loadSession,
  setBusy(value) { releaseCompacting(); releaseCompacting = value ? holdChat() : () => {}; },
  getState: () => {
    return {...currentChatModel(),
      session_id:sessionId, message:slashKey(input?.value) ? '' : input?.value || '', busy:isBusy() || selectionBusy,
      chat_history:window.__myaiGetContextSelection?.()?.chatHistory ?? true};
  }});
const workMount = document.createElement('section');
workMount.id = 'myai-chat-work';
workMount.className = 'myai-agent-work-mount';
workMount.hidden = true;
const workPanel = initAgentWork({mount:workMount, openSession:loadSession, getState:async () => {
  await refreshProviders();
  const target = currentChatModel();
  if (!target) throw new Error(chatModelHint());
  const sourceSession = sessionId;
  const persona = selectedPersona();
  const context = await selectedContext();
  await saveSelectedDocument(context.document_id);
  if (sourceSession !== sessionId) throw new Error('Das Gespräch hat sich geändert. Bitte öffne den Auftrag erneut.');
  return {...target,
    session_id:sourceSession, persona, context,
    timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,
    response_language:document.querySelector('#myai-voice-language')?.value || 'de'};
}});
function showWorkInChat(id) {
  const history = document.querySelector('#chat-history');
  if (history && workMount.parentElement !== history) history.append(workMount);
  workPanel.show(id);
}
const initializedChat = firstSession ? loadSession(firstSession).catch(() => {
  if (sessionId !== firstSession || reloadedTurns.some(turn => turn.source === firstSession)) return;
  openChats.close(chat);
  showUnsavedChat(openChats.fresh());
}) : Promise.resolve();
void initializedChat.then(async () => {
  for (const turn of reloadedTurns) await recoverReloadedTurn(turn).catch(() => {});
  reloadedTurns.length = 0;
  storePendingTurns();
});
function openPlace(place) {
  if (place.startsWith('chat-')) {
    loadSession(place.slice('chat-'.length)).catch(() => { status.textContent = 'Gespräch konnte nicht geöffnet werden.'; });
  } else if (place.startsWith('document-')) {
    openAutomationDocument(place.slice('document-'.length)).catch(() => {
      status.textContent = 'Das Dokument konnte nicht geöffnet werden.';
    });
  } else if (place.startsWith('automation-')) {
    openAutomations('self');
    void automations?.showSchedule(place.slice('automation-'.length));
  } else if (place === 'briefing') openAutomations('self');
  else if (place === 'calendar' || place === 'tasks') document.querySelector(`[data-myai-workspace="${place}"]`)?.click();
}
const openNoticePlace = () => openPlace(noticePlace);
// A notice tapped while MyAI is open: the Android shell opens the place without reloading the page, so a
// draft and a running answer stay as they are. Like the automation card's buttons.
window.__myaiOpenPlace = place => {
  if (typeof place !== 'string' || !NOTICE_PLACE.test(place)) return false;
  closeSettings({immediate: true});
  window.myaiAutomationsArea?.close();
  if (place.startsWith('chat-')) document.querySelector('#myai-primary-nav [data-myai-workspace="chat"]')?.click();
  openPlace(place);
  return true;
};
// „Teilen → MyAI“ on Android: the shell kept what another app shared and hands it over once. A small choice
// asks where it goes: into the chat last seen in the app, a new chat or (files) Dokumente; a text without such a chat goes
// into a new one at once. Files become attachments, text waits in the input; nothing is sent before „Senden“.
const SHARE_TOKEN = /^[A-Za-z0-9_-]{43}$/;
const LAST_CHAT = 'myai-last-chat';  // on this device only, not synced
function rememberLastChat(id) {
  if (!id) return;
  const name = window.sessionModule?.getSessions?.().find(chat => String(chat.id) === String(id))?.name;
  try { localStorage.setItem(LAST_CHAT, JSON.stringify({id, name: typeof name === 'string' ? name.slice(0, 120) : ''})); } catch (_) {}
}
function lastChat() {
  if (sessionId) rememberLastChat(sessionId);
  try {
    const kept = JSON.parse(localStorage.getItem(LAST_CHAT) || 'null');
    if (!kept || typeof kept.id !== 'string') return null;
    const name = window.sessionModule?.getSessions?.().find(chat => String(chat.id) === kept.id)?.name;
    return {id: kept.id, name: (typeof name === 'string' && name.trim()) || kept.name || ''};
  } catch (_) { return null; }
}
window.__myaiReceiveShare = share => {
  if (!share || !SHARE_TOKEN.test(share.token) || !Array.isArray(share.files) || share.files.length > 10) return false;
  const text = typeof share.text === 'string' ? share.text.slice(0, MAX_MESSAGE_CHARS) : '';
  const open = async () => {
    closeSettings({immediate: true});
    window.myaiAutomationsArea?.close();
    // The chat last seen here, if it still exists for this person (a quick check, the chat is not loaded).
    let last = lastChat();
    if (last && !(await fetch(`/api/myai/assistant/sessions/${encodeURIComponent(last.id)}`, {method: 'HEAD'})
      .then(response => response.ok).catch(() => false))) last = null;
    const target = last || share.files.length
      ? await chooseShareTarget(sharedSummary(share.files, text), last, share.files.length > 0) : 'new';
    if (!target) return;
    if (target === 'documents') { await keepSharedFiles(share, text); return; }
    document.querySelector('#myai-primary-nav [data-myai-workspace="chat"]')?.click();
    if (target === 'new') document.querySelector('#sidebar-new-chat-btn')?.click();
    else if (sessionId !== last.id) {
      try { await loadSession(last.id); } catch (_) {
        status.textContent = 'Der Chat konnte nicht geöffnet werden. Das Geteilte liegt in einem neuen Chat.';
        document.querySelector('#sidebar-new-chat-btn')?.click();
      }
    }
    const {received, missing} = await takeSharedFiles(share);
    if (missing) status.textContent = 'Eine geteilte Datei konnte nicht übernommen werden. Bitte noch einmal teilen.';
    if (received.length) await files.addFiles(received, {skipCrop: true});
    if (text && input) {
      input.value = input.value.trim() ? `${input.value.trimEnd()}\n${text}` : text;
      input.dispatchEvent(new Event('input', {bubbles: true}));
    }
    input?.focus();
  };
  void open();
  return true;
};
if (noticePlace && !noticePlace.startsWith('chat-')) {
  if (document.readyState === 'complete') setTimeout(openNoticePlace, 0);
  else window.addEventListener('load', openNoticePlace, {once: true});
}
// The models are known once this is done (also when reading them failed).
const modelsRead = refreshProviders().catch(() => { if (modelLabel) modelLabel.textContent = 'KI verbinden'; });
// U5c: a short speaking pause sends; "Erst per Sprachbefehl senden" is optional.
initMyaiVoice({sendMessage:send, stopReply:stopVoiceReply, commandDialogue:true, sendByCommand:false, sendPauseMs:SEND_PAUSE_MS, cue:playWorkingCue,
  spokenOffers: events => cardOffers(document.querySelector('#chat-history'), events),
  openOffers: () => openCardOffers(document.querySelector('#chat-history')),
  getPersonaId: () => personas.getSelectedPreset?.() || '',
  canSend: () => !isBusy() && !chatMail.busy(), prepareRecording,
  getAssistantName: () => personas.getCharacterName?.() || assistantName(), saveDraft: saveVoiceDraft,
  composerDraft: {append: appendVoiceDraft, read: () => input?.value || '', focus: () => input?.focus()}});
// Keep language selection for text answers, but do not offer microphone/audio
// controls when this host explicitly has no connected local voice runtime.
getMyAIProfile().then(profile => {
  mailVoice = profile.runtime?.local_voice !== false;
  window.__myaiLocalVoice = mailVoice;
  if (mailOption) mailOption.hidden = false;
  if (profile.runtime?.platform === 'android' && profile.runtime.local_voice) {
    const headset = document.querySelector('#myai-voice-headset');
    if (headset) headset.hidden = false;
  }
  if (profile.runtime?.local_voice !== false) return;
  document.body.dataset.myaiLocalVoice = 'unavailable';
  const button = document.querySelector('#voice-mode-btn');
  if (button) {
    button.disabled = true;
    button.title = 'Sprachmodus ist auf Android noch nicht angeschlossen.';
    button.setAttribute('aria-label', button.title);
  }
  const panel = document.querySelector('#myai-voice-controls');
  if (panel && !document.querySelector('#myai-voice-unavailable')) {
    const hint = document.createElement('small');
    hint.id = 'myai-voice-unavailable';
    hint.textContent = 'Sprachmodus auf Android noch nicht verfügbar.';
    panel.append(hint);
  }
}).catch(() => {});
