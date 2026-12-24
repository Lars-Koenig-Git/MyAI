const ACCOUNT_ID = /^mail-[a-f0-9]{64}$/;

export function androidMailReadPath(provider) {
  if (provider === 'google') return '/myai/android/mail-google';
  if (provider === 'microsoft') return '/myai/android/mail-microsoft';
  return null;
}

export function androidMailSendHandoff(account) {
  if (!account || !ACCOUNT_ID.test(account.id || '')
      || !['google', 'microsoft'].includes(account.provider)) return null;
  const providerPath = account.provider === 'google' ? 'google' : 'microsoft';
  return {accountId:account.id, path:`/myai/android/mail-${providerPath}-send/${account.id}`};
}

export function mailSendReturnAccount(accounts, pendingAccountId) {
  if (!ACCOUNT_ID.test(pendingAccountId || '') || !Array.isArray(accounts)) return null;
  return accounts.find(account => account.id === pendingAccountId
    && ['google', 'microsoft'].includes(account.provider)) || null;
}

export function androidMailForeground(window, document) {
  return window.__myaiAndroidForeground === true && document.visibilityState === 'visible';
}

export function startAndroidMailChecks(window, document, check, abort) {
  let timer = null;
  let pageOpen = true;
  const active = () => pageOpen && androidMailForeground(window, document);
  const tick = () => { if (active()) check(); };
  const sync = () => {
    if (active()) {
      if (timer !== null) return;
      timer = window.setInterval(tick, 60_000);
      tick();
    } else {
      if (timer !== null) window.clearInterval(timer);
      timer = null;
      abort();
    }
  };
  document.addEventListener('visibilitychange', sync);
  window.addEventListener('myai:android-foreground', sync);
  window.addEventListener('pagehide', () => { pageOpen = false; sync(); });
  window.addEventListener('pageshow', () => { pageOpen = true; sync(); });
  sync();
}
