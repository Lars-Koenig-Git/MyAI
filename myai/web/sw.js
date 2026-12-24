// static/sw.js — MyAI PWA Service Worker
// Strategy:
//   - HTML (navigation): stale-while-revalidate. Instant open from cache,
//     background refresh so the next open has latest HTML.
//   - JS/CSS (/static/*.js|.css): network-first, cache fallback for offline.
//     (So code/style edits show up on a normal reload, no manual cache clear.)
//   - Other static assets (images/fonts/libs): cache-first with bg refresh.
//   - API / non-GET: never cached.
// Bump CACHE_NAME whenever the precache list or SW logic changes.
const CACHE_NAME = 'myai-v123-10468';

// Core shell precached on install so repeat opens are instant without any
// network wait. Keep this list in sync with the <script type="module"> tags
// and <link rel="stylesheet"> in index.html.
const PRECACHE = [
  '/',
  '/static/style.css?v=20261223v51',
  '/static/myai.css?v=20261223v52',
  '/static/css/documents.css?v=20261223v51',
  '/static/app.js?v=20261224v56',
  '/static/js/storage.js?v=20261205v1',
  '/static/js/ui.js?v=20261223v51',
  '/static/js/markdown.js?v=20261223v51',
  '/static/js/dragSort.js?v=20261208v1',
  '/static/js/sessions.js?v=20261224v56',
  '/static/js/memory.js?v=20261224v56',
  '/static/js/myaiServices.js?v=20261223v52',
  '/static/js/myaiSecretField.js?v=20261223v52',
  '/static/js/skills.js?v=20261224v56',
  '/static/js/myaiSkillCards.js?v=20261223v51',
  '/static/js/myaiMailRights.js?v=20261209v6',
  '/static/js/myaiMailWindow.js?v=20261223v51',
  '/static/js/myaiMailText.js?v=20261210v11',
  '/static/js/myaiMailRow.js?v=20261205v6',
  '/static/js/myaiMiniLive.js?v=20261205v7',
  '/static/js/myaiMiniMail.js?v=20261206v1',
  '/static/js/myaiMiniCalendar.js?v=20261205v7',
  '/static/js/myaiRichText.js?v=20261205v1',
  '/static/js/myaiDocumentRichEditor.js?v=20261206v2',
  '/static/js/myaiDocumentImages.js?v=20261205v1',
  '/static/js/myaiProjectFolders.js?v=20261223v51',
  '/static/js/myaiReadAloud.js?v=20261210v11',
  '/static/js/myaiChatVersions.js?v=20261223v51',
  '/static/js/myaiChatQuote.js?v=20261210v1',
  '/static/js/myaiChatCommands.js?v=20261224v56',
  '/static/js/myaiReminders.js?v=20261223v51',
  '/static/js/myaiAwayNotices.js?v=20261223v51',
  '/static/js/myaiVoiceVad.js',
  '/static/js/myaiVoiceChoice.js?v=20261222v13',
  '/static/js/myaiVoiceMic.js?v=20261221v2',
  '/static/js/myaiVoiceDictionary.js?v=20261221v2',
  '/static/js/myaiCosts.js?v=20261223v51',
  '/static/js/fileHandler.js?v=20261223v51',
  '/static/js/models.js?v=20261224v56',
  '/static/js/presets.js?v=20261223v51',
  '/static/js/myaiPersonas.js?v=20261223v51',
  '/static/js/myaiBrain.js?v=20261224v56',
  '/static/js/myaiPrompts.js?v=20261223v51',
  '/static/js/myaiPersonaRights.js?v=20261210v11',
  '/static/js/search.js',
  '/static/js/spinner.js?v=20261205v2',
  '/static/js/tts-ai.js?v=20261205v2',
  '/static/js/document.js?v=20261224v56',
  '/static/js/gallery.js?v=20261224v56',
  '/static/js/chatRenderer.js?v=20261224v56',
  '/static/js/myaiPhotoExtras.js?v=20261223v51',
  '/static/css/photo_extras.css?v=20261223v51',
  '/static/js/codeRunner.js?v=20261223v51',
  '/static/js/chat.js?v=20261224v56',
  '/static/js/search-chat.js?v=20261224v56',
  '/static/js/theme.js?v=20261222v11',
  '/static/js/myaiPackages.js',
  '/static/js/myaiExtensions.js',
  '/static/js/myaiTables.js?v=20261224v56',
  '/static/js/myaiTablesTab.js?v=20261219v4',
  '/static/js/myaiTablesGrid.js?v=20261219v4',
  '/static/js/myaiTablesModel.js?v=20261219v4',
  '/static/js/myaiTablesAnswer.js?v=20261221v1',
  '/static/js/myaiTablesTile.js?v=20261219v4',
  '/static/js/myaiTablesViews.js?v=20261219v4',
  '/static/js/myaiTablesDownload.js?v=20261219v4',
  '/static/js/settings.js?v=20261223v51',
  '/static/js/admin.js?v=20261223v51',
  '/static/js/init.js?v=20261222v30',
  '/static/js/myaiShell.js?v=20261224v56',
  '/static/js/myaiFetch.js?v=20261212v1',
  '/static/js/myaiTabs.js?v=20261224v56',
  '/static/js/myaiTabsModel.js?v=20261223v51',
  '/static/js/myaiThinking.js?v=20261210v10',
  '/static/js/myaiOpenChats.js?v=20261210v1',
  '/static/js/myaiSideChat.js?v=20261224v56',
  '/static/js/myaiChatRun.js?v=20261221v3',
  '/static/js/myaiLiveTurn.js?v=20261224v56',
  '/static/js/myaiProjectBoard.js?v=20261224v56',
  '/static/js/myaiToolPicker.js?v=20261221v1',
  '/static/js/myaiProjectPlace.js?v=20261224v56',
  '/static/js/myaiProjectFiles.js?v=20261224v56',
  '/static/js/myaiProjectSheet.js?v=20261223v51',
  '/static/js/myaiAboutMe.js?v=20261223v51',
  '/static/js/myaiLearn.js?v=20261223v51',
  '/static/js/myaiModelSelect.js?v=20261210v11',
  '/static/js/myaiChatHome.js?v=20261224v56',
  '/static/js/myaiPhoneBar.js?v=20261224v56',
  '/static/js/myaiWaiting.js?v=20261223v51',
  '/static/js/myaiStart.js?v=20261224v56',
  '/static/js/myaiStartIdeas.js?v=20261223v51',
  '/static/js/myaiSelfReport.js?v=20261223v51',
  '/static/js/myaiOrganizer.js?v=20261223v51',
  '/static/js/myaiContext.js?v=20261223v51',
  '/static/js/myaiWorkspaceAssistant.js?v=20261223v51',
  '/static/js/myaiContacts.js?v=20261223v51',
  '/static/js/myaiEventProject.js?v=20261223v51',
  '/static/js/myaiWorkspaceOnboarding.js?v=20261224v56',
  '/static/js/myaiConnectorShared.js?v=20261208v13',
  '/static/js/myaiCalendarConnector.js?v=20261224v56',
  '/static/js/myaiCalendarTakeover.js?v=20261224v56',
  '/static/js/myaiMailWorkflowRules.js?v=20261224v56',
  '/static/js/myaiMailReaderView.js?v=20261223v51',
  '/static/js/myaiEmpty.js?v=20261223v51',
  '/static/js/myaiMailConnector.js?v=20261224v56',
  '/static/js/myaiMailGuide.js?v=20261222v15',
  '/static/js/myaiMailAreaCompose.js?v=20261224v56',
  '/static/js/myaiMailReader.js?v=20261224v56',
  '/static/js/myaiAndroidMail.js',
  '/static/js/myaiProviderSetup.js?v=20261223v52',
  '/static/js/myaiServiceInfo.js?v=20261215v1',
  '/static/js/myaiLocalModels.js?v=20261222v20',
  '/static/js/myaiAutomations.js?v=20261224v56',
  '/static/js/myaiAutomationsBasics.js?v=20261223v51',
  '/static/js/myaiAutomationsPlan.js?v=20261223v51',
  '/static/js/myaiAutomationsMarkup.js?v=20261223v51',
  '/static/js/myaiAutomationsServer.js?v=20261223v51',
  '/static/js/myaiAutomationsFeedback.js?v=20261223v51',
  '/static/js/myaiAutomationsSites.js?v=20261223v51',
  '/static/js/myaiAutomationsMails.js?v=20261223v51',
  '/static/js/myaiAutomationsEditor.js?v=20261223v51',
  '/static/js/myaiAutomationsAway.js?v=20261223v51',
  '/static/js/myaiAutomationsCard.js?v=20261223v51',
  '/static/js/myaiAutomationsWatch.js?v=20261223v51',
  '/static/js/myaiAutomationsLimits.js?v=20261223v51',
  '/static/js/myaiAutomationsRows.js?v=20261223v51',
  '/static/js/myaiAutomationState.js?v=20261222v1',
  '/static/js/myaiFlowEditor.js?v=20261222v2',
  '/static/js/myaiThemeWish.js?v=20261222v4',
  '/static/js/myaiCodingCard.js?v=20261222v11',
  '/static/css/theme_customizer.css?v=20261222v11',
  '/static/css/flow.css?v=20261222v2',
  '/static/js/myaiPlannedRequest.js?v=20261221v1',
  '/static/js/myaiName.js?v=20261223v51',
  '/static/js/myaiChatMailDraft.js?v=20261210v11',
  '/static/js/myaiChatRecipients.js?v=20261210v11',
  '/static/js/myaiChatPhotos.js?v=20261224v56',
  '/static/js/myaiPerspectives.js?v=20261223v51',
  '/static/js/myaiDataClear.js?v=20261223v51',
  '/static/js/myaiDeveloper.js?v=20261223v51',
  '/static/js/myaiCoding.js?v=20261222v2',
  '/static/css/coding.css?v=20261222v2',
  '/static/js/myaiAccountDevices.js?v=20261223v51',
  '/static/js/myaiModelName.js?v=20261210v11',
  '/static/js/notes.js?v=20261223v51',
  '/static/js/calendar.js?v=20261224v56',
  '/static/js/calendarFetchedRanges.js?v=20261222v15',
  '/static/js/calendar/utils.js?v=20261222v20',
  '/static/js/myaiShortText.js?v=20261222v20',
  '/static/js/keyboard-shortcuts.js?v=20261223v51',
  '/static/js/sidebar-layout.js?v=20261208v1',
  '/static/js/section-management.js?v=20261205v2',
  '/static/lib/highlight.min.js',
];

self.addEventListener('install', (e) => {
  e.waitUntil(
    caches.open(CACHE_NAME).then(cache =>
      // addAll is atomic — if any item fails, none are cached. Use individual
      // puts so a single 404 can't block the whole install.
      Promise.all(
        PRECACHE.map(url =>
          fetch(url, { cache: 'reload' })
            .then(res => res.ok ? cache.put(url, res) : null)
            .catch(() => null)
        )
      )
    )
  );
  self.skipWaiting();
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE_NAME).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);

  // Never touch API calls or non-GET.
  if (url.pathname.startsWith('/api/') || e.request.method !== 'GET') return;

  // HTML navigation: stale-while-revalidate the app shell — but ONLY for the
  // SPA root. Other navigations (e.g. a deep-linked /static/*.html page) must
  // go to the network/static handlers below; otherwise every navigation was
  // served the app index, replacing the page the user actually asked for.
  if (e.request.mode === 'navigate' && url.pathname === '/') {
    e.respondWith(
      caches.open(CACHE_NAME).then(async cache => {
        const cached = await cache.match('/');
        const network = fetch(e.request).then(res => {
          if (res && res.ok) cache.put('/', res.clone());
          return res;
        }).catch(() => cached);
        return cached || network;
      })
    );
    return;
  }

  // JS/CSS: network-first — always try the network so code/style edits show up
  // on a normal reload; fall back to cache only when offline.
  if (url.pathname.startsWith('/static/') && /\.(js|css)(\?|$)/.test(url.pathname + url.search)) {
    e.respondWith(
      fetch(e.request).then(res => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE_NAME).then(cache => cache.put(e.request, copy));
        }
        return res;
      }).catch(() => caches.match(e.request))
    );
    return;
  }

  // Other static assets (images, fonts, libs): cache-first with background refresh.
  if (url.pathname.startsWith('/static/')) {
    e.respondWith(
      caches.open(CACHE_NAME).then(async cache => {
        const cached = await cache.match(e.request);
        const fetching = fetch(e.request).then(res => {
          if (res && res.ok) cache.put(e.request, res.clone());
          return res;
        }).catch(() => cached);
        return cached || fetching;
      })
    );
    return;
  }
});
