"""Bounded Android app adapter for a private copy of the pinned p4a activity."""

import difflib
import hashlib
from pathlib import Path


def apply(path, expected_sha):
    path = Path(path)
    original = path.read_text()
    if hashlib.sha256(original.encode()).hexdigest() != expected_sha:
        raise ValueError('Unexpected prepared p4a activity')
    s = original

    def replace(old, new):
        nonlocal s
        if s.count(old) != 1:
            raise ValueError('Unexpected activity context: ' + old[:80])
        s = s.replace(old, new, 1)

    replace(
        '    private ResourceManager resourceManager = null;',
        '    private HostWebView shellView;\n    private Runnable unregisterSystemBack;\n'
        '    private boolean forwarding; // U7: only passed a QR link on to MyAI\'s own task\n'
        '    private ResourceManager resourceManager = null;',
    )
    replace(
        'PowerManager.SCREEN_BRIGHT_WAKE_LOCK, "Screen On"', 'PowerManager.SCREEN_BRIGHT_WAKE_LOCK, "MyAI:ScreenOn"'
    )
    replace(
        '        Log.v(TAG, "My oncreate running");',
        '''        // A cold-start redirect has no live launch context. Do not retain its code.
        Intent initialIntent = getIntent();
        // U7: a QR link from „Gerät hinzufügen“ only fills in the first-start sign-in dialog. Reopened from
        // the recent apps or restored it is old and ignored; started inside another app's task (a camera
        // without NEW_TASK) it goes on to MyAI's own task, so an open dialog there gets it.
        boolean joinLink = initialIntent != null && initialIntent.getData() != null
                && "myai".equals(initialIntent.getData().getScheme());
        if (joinLink && (savedInstanceState != null
                || (initialIntent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0)) {
            initialIntent.setData(null);
        } else if (joinLink && !isTaskRoot()) {
            super.onCreate(savedInstanceState);
            forwarding = true;
            startActivity(new Intent(Intent.ACTION_VIEW, initialIntent.getData(), this, PythonActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP
                            | Intent.FLAG_ACTIVITY_SINGLE_TOP));
            finish();
            return;
        } else {
            BrainUnlock.offerLink(this, initialIntent);
        }
        if (initialIntent != null && Intent.ACTION_VIEW.equals(initialIntent.getAction())
                && initialIntent.getData() != null && initialIntent.getData().getScheme() != null
                && initialIntent.getData().getScheme().matches("msal[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")) {
            initialIntent.setData(null);
            android.widget.Toast.makeText(this, "Bitte die Microsoft-Anmeldung in MyAI erneut starten.",
                    android.widget.Toast.LENGTH_LONG).show();
        }
        if (mPythonThread != null) {
            super.onCreate(savedInstanceState);
            mActivity = this;
            shellView = new HostWebView(this, savedInstanceState);
            if (mPythonThread.isAlive()) shellView.start();
            else shellView.showUnavailable("Der lokale Server wurde beendet. Bitte die App neu starten.");
            return;
        }
        new File(getFilesDir(), "myai-data/.host/ready.json").delete();
        new File(getFilesDir(), "myai-data/.host/status.json").delete();
        Log.v(TAG, "My oncreate running");''',
    )
    replace(
        '        pythonThread.start();\n',
        '        pythonThread.start();\n        shellView = new HostWebView(this, savedInstanceState);\n        shellView.start();\n',
    )
    replace(
        '''        PythonUtil.unpackAsset(this, "private", app_root_file, true);
        PythonUtil.unpackPyBundle(
                this,
                getApplicationInfo().nativeLibraryDir + "/" + "libpybundle",
                app_root_file,
                false);''',
        '''        try {
            PythonUtil.unpackAsset(this, "private", app_root_file, true);
            PythonUtil.unpackPyBundle(this,
                    getApplicationInfo().nativeLibraryDir + "/libpybundle", app_root_file, false);
        } catch (PythonUtil.AssetInstallException error) {
            Log.e(TAG, "Could not prepare the bundled MyAI files", error);
            super.onCreate(savedInstanceState);
            shellView = new HostWebView(this, savedInstanceState);
            shellView.showUnavailable("MyAI konnte die App-Dateien nicht vorbereiten. "
                    + "Prüfe den freien Speicher und öffne MyAI erneut.");
            return;
        }''',
    )
    replace(
        '''    protected void onNewIntent(Intent intent) {
        if (this.newIntentListeners == null) return;''',
        '''    protected void onNewIntent(Intent intent) {
        if (BrainUnlock.offerLink(this, intent)) return;
        if (shellView != null && shellView.onNewIntent(intent)) return;
        if (this.newIntentListeners == null) return;''',
    )
    replace(
        '''    protected void onActivityResult(int requestCode, int resultCode, Intent intent) {
        if (this.activityResultListeners == null) return;''',
        '''    protected void onActivityResult(int requestCode, int resultCode, Intent intent) {
        if (shellView != null && shellView.onActivityResult(requestCode, resultCode, intent)) return;
        if (this.activityResultListeners == null) return;''',
    )
    replace(
        '''    @Override
    public void onDestroy() {
        Log.i("Destroy", "end of app");
        super.onDestroy();

        // make sure all child threads (python_thread) are stopped
        android.os.Process.killProcess(android.os.Process.myPid());
    }
''',
        '''    @Override
    public void onBackPressed() {
        if (shellView == null) leaveOnBack();
        else shellView.goBack(this::leaveOnBack);
    }

    private void leaveOnBack() {
        if (android.os.Build.VERSION.SDK_INT < 33) {
            super.onBackPressed();
        } else if (!isTaskRoot() || !moveTaskToBack(false)) {
            finishAfterTransition();
        }
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        if (shellView != null) shellView.saveState(outState);
        super.onSaveInstanceState(outState);
    }

    @Override
    protected void onStart() {
        super.onStart();
        if (android.os.Build.VERSION.SDK_INT >= 33 && unregisterSystemBack == null) {
            android.window.OnBackInvokedDispatcher dispatcher = getOnBackInvokedDispatcher();
            android.window.OnBackInvokedCallback callback = this::onBackPressed;
            dispatcher.registerOnBackInvokedCallback(android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT, callback);
            unregisterSystemBack = () -> dispatcher.unregisterOnBackInvokedCallback(callback);
        }
        if (shellView != null) shellView.onStart();
    }

    @Override
    protected void onStop() {
        if (unregisterSystemBack != null) {
            unregisterSystemBack.run();
            unregisterSystemBack = null;
        }
        if (shellView != null) shellView.onStop();
        super.onStop();
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        if (shellView != null && shellView.onRequestPermissionsResult(requestCode, permissions, results)) return;
        super.onRequestPermissionsResult(requestCode, permissions, results);
    }

    @Override
    protected void onPause() {
        if (shellView != null) shellView.onPause();
        super.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (shellView != null) {
            if (mPythonThread != null && !mPythonThread.isAlive())
                shellView.showUnavailable("Der lokale Server wurde beendet. Bitte MyAI neu öffnen.");
            else shellView.onResume();
        }
    }

    @Override
    public void onDestroy() {
        if (shellView != null) shellView.destroy();
        super.onDestroy();
        // A foreground app owns this process. Recreated activities reuse its
        // existing Python worker; finishing closes it instead of duplicating it.
        if (isFinishing() && !forwarding) android.os.Process.killProcess(android.os.Process.myPid());
    }
''',
    )
    path.write_text(s)
    return {
        'original_sha256': hashlib.sha256(original.encode()).hexdigest(),
        'modified_sha256': hashlib.sha256(s.encode()).hexdigest(),
        'diff': ''.join(
            difflib.unified_diff(
                original.splitlines(True), s.splitlines(True), fromfile='p4a-prepared', tofile='myai-android-app'
            )
        ),
    }
