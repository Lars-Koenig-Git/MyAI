package org.kivy.android;

// Android adapter for the existing local UI. No script bridge or test hooks.
import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.pm.PackageManager;
import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.Intent;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.util.Log;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.WebChromeClient;
import android.webkit.ValueCallback;
import android.webkit.PermissionRequest;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileNotFoundException;
import java.nio.charset.StandardCharsets;
import org.json.JSONObject;
import org.json.JSONArray;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.net.URLEncoder;
import java.time.OffsetDateTime;
import java.util.EnumSet;
import java.util.TimeZone;
import org.kivy.android.ReminderAlarms.Kind;

final class HostWebView {
    private final Activity activity;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final File host;
    private final Bundle previous;
    private WebView view;
    private boolean backPending;
    private int pageGeneration;
    private int port;
    private volatile boolean closed;
    private int polls;
    private static final int FILE_REQUEST = 4101;
    private static final int GALLERY_SAVE_REQUEST = 4105;
    // Kamera 1: „Foto aufnehmen“ (camera app into CameraPhotos) and „Teilen → MyAI“ (ShareIntake).
    private static final int CAMERA_REQUEST = 4109;
    private static final String SHARED_PATH = "/myai/android/shared/[A-Za-z0-9_-]{43}/[0-9]";
    private Uri cameraPhoto;
    private String shareToken;
    private volatile String deliveredShare;
    private int shareTries;
    private static final int GALLERY_MAX_BYTES = 10 * 1024 * 1024;
    private String saveUrl;
    private String saveCookie;
    private volatile int saveGeneration;
    private int pendingSaveGeneration;
    private boolean saveBusy;
    // N1 b: „Herunterladen“ puts the files the page leaves with MyAI into „Downloads“.
    private final AppDownloads downloads;
    private ValueCallback<Uri[]> files;
    private static final int AUDIO_REQUEST = 4102;
    private static final int HEADSET_REQUEST = 4103;
    private static final String HEADSET_PATH = "/myai/android/headset-permission";
    private static final String REMINDER_ENABLE = "/myai/android/reminders-enable";
    private static final String REMINDER_DISABLE = "/myai/android/reminders-disable";
    private static final String BRIEFING_ENABLE = "/myai/android/briefing-reminders-enable";
    private static final String BRIEFING_DISABLE = "/myai/android/briefing-reminders-disable";
    private static final String BRIEFING_SCHEDULE = "/api/myai/assistant/briefing/schedule";
    private static final String AUTOMATIONS_PAUSE = "/api/myai/assistant/automations/pause";
    private static final int NOTIFICATION_REQUEST = 4104;
    // Hinweis aufs Handy: notices of automations, read from the local server while MyAI runs.
    private static final String NOTICES = "/api/myai/assistant/phone-notices";
    private static final String NOTICES_ENABLE = "/myai/android/notices-enable";
    private static final String NOTICES_SETTINGS = "/myai/android/notices-settings";
    private static final String SCHEDULES = "/api/myai/assistant/schedules";
    private static final int NOTICE_REQUEST = 4108;
    private static final long NOTICE_SECONDS = 15;
    private final Runnable noticeTick = () -> noticeLoop();
    private boolean noticeBusy;
    // Raised at sign-out: an answer read for the previous person is never shown.
    private int noticeGeneration;
    private boolean noticeAsking;
    private boolean noticeFromSettings;
    private long noticeAskedAt;
    private String noticePlace;
    private final int[] reminderGeneration = new int[Kind.values().length];
    private final EnumSet<Kind> reminderBusy = EnumSet.noneOf(Kind.class);
    private Kind reminderPermission;
    private boolean firstNavigation = true;
    private final Runnable reminderTick = () -> reminderLoop();
    private long reminderBackgroundAt;
    // Paket P: „Alle anhalten“ as last read with the notices; it may change by the device sync, not only here.
    private Boolean automationsPaused;
    // A change of the pause came while the briefing's alarms were being read: read them once more right after.
    private boolean briefingAgain;
    private PermissionRequest audioRequest;
    private boolean foreground;
    private boolean resumed;
    // „Herunterladen“ only right after a touch: when it was (uptime), and how many files since then (UI thread).
    private long lastTouch;
    private int touchFiles;
    static final long DOWNLOAD_AFTER_TOUCH_MS = 2 * 60 * 1000;
    static final int DOWNLOADS_PER_TOUCH = 30;
    private String microsoftClientId;
    private String microsoftMailClientId;
    private String microsoftActiveClientId;
    private boolean microsoftMail;
    private int microsoftGeneration;
    private String microsoftCookie;
    private WebView microsoftView;
    private int microsoftPage;
    private boolean microsoftStarting;
    private String microsoftState;
    private String microsoftPending;
    private static final String MICROSOFT_PATH = "/myai/android/calendar-microsoft";
    private static final String MICROSOFT_MAIL_PATH = "/myai/android/mail-microsoft";
    private static final String MICROSOFT_MAIL_SEND_PREFIX = "/myai/android/mail-microsoft-send/";
    private static final String MICROSOFT_MAIL_MODIFY_PREFIX = "/myai/android/mail-microsoft-modify/";
    private static final String GOOGLE_PATH = "/myai/android/calendar-google";
    private static final String GOOGLE_MAIL_PATH = "/myai/android/mail-google";
    private static final String GOOGLE_MAIL_SEND_PREFIX = "/myai/android/mail-google-send/";
    private static final String GOOGLE_MAIL_MODIFY_PREFIX = "/myai/android/mail-google-modify/";
    private static final String GOOGLE_BACKUP_PATH = "/myai/android/backup-google";
    private static final String BACKUP_CLOSE_PATH = "/myai/android/backup-close";
    static final int GOOGLE_REQUEST = 4106;
    private boolean googleEnabled;
    private boolean googleBackupEnabled;
    private boolean googleMailEnabled;
    private String googleMode;
    private GoogleAuthorization googleAuthorization;
    private String googleCookie, googleRequestId;
    private WebView googleView;
    private int googlePage;
    private boolean googleBusy;
    private int googleGeneration;
    private JSONObject googlePending;

    interface GoogleAuthorization {
        void start();
        void onActivityResult(int result, Intent intent);
    }
    interface GoogleCallback {
        boolean canLaunch();
        void complete(String token, java.util.List<String> scopes, String error);
    }
    private boolean permissionInFlight;
    private boolean headsetPermissionInFlight;

    private boolean currentPageAllowed() {
        return view != null && view.getUrl() != null && allowed(Uri.parse(view.getUrl()));
    }

    private void cancelAudioRequest() {
        if (audioRequest != null) {
            PermissionRequest pending = audioRequest;
            audioRequest = null;
            pending.deny();
        }
    }

    private void requestAudio(PermissionRequest request) {
        boolean audio = false;
        for (String resource : request.getResources()) {
            if (PermissionRequest.RESOURCE_AUDIO_CAPTURE.equals(resource)) audio = true;
        }
        if (closed || !foreground || !resumed || audioRequest != null || permissionInFlight || headsetPermissionInFlight || !audio
                || !allowed(request.getOrigin()) || !currentPageAllowed()) {
            request.deny();
            return;
        }
        if (activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED) {
            request.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            return;
        }
        audioRequest = request;
        permissionInFlight = true;
        activity.requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, AUDIO_REQUEST);
    }

    private void requestHeadsetPermission() {
        if (closed || !foreground || permissionInFlight || headsetPermissionInFlight) return;
        if (activity.checkSelfPermission(Manifest.permission.MODIFY_AUDIO_SETTINGS)
                != PackageManager.PERMISSION_GRANTED) return;
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.S
                || activity.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)
                == PackageManager.PERMISSION_GRANTED) {
            headsetMessage(true);
            return;
        }
        headsetPermissionInFlight = true;
        activity.requestPermissions(new String[]{Manifest.permission.BLUETOOTH_CONNECT}, HEADSET_REQUEST);
    }

    private void headsetMessage(boolean granted) {
        Toast.makeText(activity, granted
                ? "Bluetooth-Zugriff erlaubt. Die tatsächliche Nutzung des Headset-Mikrofons ist nicht bestätigt."
                : "Bluetooth-Zugriff fehlt. Du kannst ihn in den Android-App-Berechtigungen erlauben.",
            Toast.LENGTH_LONG).show();
    }

    boolean onRequestPermissionsResult(int requestCode, String[] permissions, int[] results) {
        if (requestCode == NOTIFICATION_REQUEST) {
            Kind kind = reminderPermission;
            reminderPermission = null;
            if (kind != null && !closed && foreground && currentPageAllowed()) {
                if (notificationsAllowed(kind)) refreshReminders(kind, true);
                else reminderMessage("Benachrichtigungen wurden nicht erlaubt.");
            }
            notifyForeground();
            return true;
        }
        if (requestCode == NOTICE_REQUEST) {
            noticeAsking = false;
            boolean fromSettings = noticeFromSettings;
            noticeFromSettings = false;
            if (closed) return true;
            notifyForeground();
            if (noticesAllowed()) {
                Toast.makeText(activity, "Mitteilungen sind erlaubt.", Toast.LENGTH_SHORT).show();
                handler.post(noticeTick);
            } else if (fromSettings && System.currentTimeMillis() - noticeAskedAt < 700) {
                // Android did not even ask (refused twice before): its own settings are the only way.
                openNoticeSettings(false);
            } else {
                Toast.makeText(activity, "Keine Mitteilungen. Du kannst sie unter Einstellungen → Benachrichtigungen erlauben.",
                        Toast.LENGTH_LONG).show();
            }
            return true;
        }
        if (requestCode == HEADSET_REQUEST) {
            headsetPermissionInFlight = false;
            if (!closed && foreground && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                headsetMessage(activity.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT)
                        == PackageManager.PERMISSION_GRANTED);
            }
            return true;
        }
        if (requestCode != AUDIO_REQUEST) return false;
        PermissionRequest pending = audioRequest;
        audioRequest = null;
        permissionInFlight = false;
        if (pending != null) {
            if (!closed && foreground && currentPageAllowed() && allowed(pending.getOrigin())
                    && activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                        == PackageManager.PERMISSION_GRANTED) {
                pending.grant(new String[]{PermissionRequest.RESOURCE_AUDIO_CAPTURE});
            } else pending.deny();
        }
        return true;
    }

    HostWebView(Activity activity, Bundle previous) {
        downloads = new AppDownloads(activity, new AppDownloads.Host() {
            @Override public int port() { return port; }
            @Override public int generation() { return saveGeneration; }
            @Override public boolean valid(String cookie, int generation) { return saveValid(cookie, generation); }
            @Override public void message(String text) { saveMessage(text); }
        });
        this.activity = activity;
        this.previous = previous;
        host = new File(activity.getFilesDir(), "myai-data/.host");
        Intent started = activity.getIntent();
        // A tap on a notice that started MyAI; restored or reopened from the recent apps it is old.
        boolean old = previous != null || (started != null
                && (started.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0);
        String place = AutomationNotices.place(activity, started);
        noticePlace = old ? null : place;
        // A fresh start leaves no photo of an earlier run behind; shares older than ten minutes go.
        if (previous == null) CameraPhotos.clear(activity);
        ShareIntake.sweep(activity);
        String share = shareExtra(started);
        shareToken = old || !ShareIntake.known(share) ? null : share;
        fitBetweenBars();
    }

    private static String shareExtra(Intent intent) {
        try {
            return intent == null ? null : intent.getStringExtra(ShareIntake.EXTRA);
        } catch (RuntimeException broken) {
            return null;
        }
    }

    // S21 (3.12.): Android 15 draws every app under the button bar, and the keyboard no longer makes
    // the page smaller, so buttons at the bottom were hidden. MyAI keeps the page between the bars
    // and above the keyboard on every Android from 11 on; the page then never needs to know the bars.
    // The strips around it take the page's own background colour (theme-color), see barColour().
    private static final int DEFAULT_BAR_COLOUR = 0xff0f1c2b; // Studio Dunkel, as in index.html
    private final Runnable barTick = () -> barColour();

    @SuppressWarnings("deprecation")
    private void fitBetweenBars() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return;
        android.view.Window window = activity.getWindow();
        window.setDecorFitsSystemWindows(false);
        // Without this the keyboard pans the whole window up and pushes the page's top out of sight.
        window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
        window.setNavigationBarColor(android.graphics.Color.TRANSPARENT);
        window.setNavigationBarContrastEnforced(false);
        View root = window.getDecorView().findViewById(android.R.id.content);
        root.setBackgroundColor(DEFAULT_BAR_COLOUR);
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            android.graphics.Insets bars = insets.getInsets(
                    WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
            int keyboard = insets.getInsets(WindowInsets.Type.ime()).bottom;
            v.setPadding(bars.left, bars.top, bars.right, Math.max(bars.bottom, keyboard));
            return WindowInsets.CONSUMED;
        });
        root.requestApplyInsets();
    }

    // The page sets its background in <meta name="theme-color"> and changes it with the colour scheme.
    // Read while MyAI is in front, so the strips follow a scheme change within two seconds.
    private void barColour() {
        handler.removeCallbacks(barTick);
        if (closed || view == null || !resumed || Build.VERSION.SDK_INT < Build.VERSION_CODES.R) return;
        final WebView current = view;
        if (currentPageAllowed()) {
            current.evaluateJavascript("(function(){var m=document.querySelector('meta[name=\"theme-color\"]');"
                    + "return m?m.content:'';})()", result -> {
                if (closed || view != current || result == null || !result.matches("\"#[0-9a-fA-F]{6}\"")) return;
                int colour = 0xff000000 | Integer.parseInt(result.substring(2, 8), 16);
                View root = activity.getWindow().getDecorView().findViewById(android.R.id.content);
                root.setBackgroundColor(colour);
                int r = (colour >> 16) & 0xff, g = (colour >> 8) & 0xff, b = colour & 0xff;
                boolean light = (r * 299 + g * 587 + b * 114) / 1000 > 150;  // as the page decides it
                int dark = WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
                        | WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS;  // dark symbols on a light page
                WindowInsetsController bars = activity.getWindow().getInsetsController();
                if (bars != null) bars.setSystemBarsAppearance(light ? dark : 0, dark);
            });
        }
        handler.postDelayed(barTick, 2000);
    }

    private static String read(File file) throws Exception {
        try (FileInputStream stream = new FileInputStream(file)) {
            // Python may atomically replace the record while Android waits.
            // Take the size from the same open file that supplies the bytes.
            long length = stream.getChannel().size();
            if (length < 1 || length > 8192) throw new IllegalStateException("Invalid host record");
            byte[] bytes = new byte[(int) length];
            int at = 0, size;
            while (at < bytes.length && (size = stream.read(bytes, at, bytes.length-at)) > 0) at += size;
            if (at != bytes.length) throw new IllegalStateException("Incomplete host record");
            return new String(bytes, StandardCharsets.UTF_8);
        }
    }

    private boolean allowed(Uri uri) {
        return uri != null && "http".equals(uri.getScheme()) && "127.0.0.1".equals(uri.getHost())
            && uri.getPort() == port && uri.getUserInfo() == null;
    }

    private WebResourceResponse denied() {
        return new WebResourceResponse("text/plain", "UTF-8", 403, "Blocked",
            java.util.Collections.emptyMap(), new ByteArrayInputStream(new byte[0]));
    }

    private boolean navigate(Uri uri, boolean userGesture, boolean mainFrame) {
        if (allowed(uri)) {
            String encodedPath = uri.getEncodedPath();
            String decodedPath = uri.getPath();
            if (decodedPath != null && (decodedPath.startsWith(AppDownloads.PREFIX) || decodedPath.startsWith(AppDownloads.ALL_PREFIX))) {
                // Never a page: the page asks for its files with a request (downloadRequest), not by leaving.
                return true;
            }
            String savePrefix = "/myai/android/gallery-save/";
            if ((encodedPath != null && (encodedPath.startsWith(savePrefix)
                        || encodedPath.equals("/myai/android/gallery-save")))
                    || (decodedPath != null && (decodedPath.startsWith(savePrefix)
                        || decodedPath.equals("/myai/android/gallery-save")))) {
                if (mainFrame && userGesture && foreground && currentPageAllowed()
                        && uri.getQuery() == null && uri.getFragment() == null && encodedPath != null
                        && encodedPath.matches("/myai/android/gallery-save/[A-Za-z0-9][A-Za-z0-9._-]{0,122}\\.(?i:png|jpe?g|gif|webp)")) {
                    startGallerySave("http://127.0.0.1:" + port + "/api/generated-image/"
                            + encodedPath.substring(savePrefix.length()));
                }
                return true;
            }
            if (GOOGLE_PATH.equals(uri.getPath()) || GOOGLE_BACKUP_PATH.equals(uri.getPath())) {
                boolean backup = GOOGLE_BACKUP_PATH.equals(uri.getPath());
                if (uri.getPath().equals(uri.getEncodedPath()) && mainFrame && userGesture
                        && foreground && resumed && currentPageAllowed()
                        && uri.getQuery() == null && uri.getFragment() == null) startGoogle(backup ? "drive" : "calendar", null);
                return true;
            }
            if (GOOGLE_MAIL_PATH.equals(decodedPath)
                    || (decodedPath != null && (decodedPath.startsWith(GOOGLE_MAIL_SEND_PREFIX)
                    || decodedPath.startsWith(GOOGLE_MAIL_MODIFY_PREFIX)))) {
                if (mainFrame && userGesture && foreground && resumed && currentPageAllowed()
                        && uri.getQuery() == null && uri.getFragment() == null && encodedPath != null
                        && encodedPath.equals(decodedPath)) {
                    if (GOOGLE_MAIL_PATH.equals(encodedPath)) startGoogle("mail", null);
                    else if (encodedPath.matches("/myai/android/mail-google-send/mail-[a-f0-9]{64}"))
                        startGoogle("mail_send", encodedPath.substring(GOOGLE_MAIL_SEND_PREFIX.length()));
                    else if (encodedPath.matches("/myai/android/mail-google-modify/mail-[a-f0-9]{64}"))
                        startGoogle("mail_modify", encodedPath.substring(GOOGLE_MAIL_MODIFY_PREFIX.length()));
                }
                return true;
            }
            if (BACKUP_CLOSE_PATH.equals(decodedPath)) {
                if (BACKUP_CLOSE_PATH.equals(encodedPath) && mainFrame && userGesture
                        && foreground && resumed && currentPageAllowed()
                        && uri.getQuery() == null && uri.getFragment() == null) closeAfterBackup();
                return true;
            }
            if (MICROSOFT_PATH.equals(uri.getPath())) {
                if (MICROSOFT_PATH.equals(uri.getEncodedPath()) && mainFrame && userGesture
                        && foreground && resumed && currentPageAllowed()
                        && uri.getQuery() == null && uri.getFragment() == null) startMicrosoft(false, null);
                return true;
            }
            if (MICROSOFT_MAIL_PATH.equals(decodedPath)
                    || (decodedPath != null && (decodedPath.startsWith(MICROSOFT_MAIL_SEND_PREFIX)
                    || decodedPath.startsWith(MICROSOFT_MAIL_MODIFY_PREFIX)))) {
                if (mainFrame && userGesture && foreground && resumed && currentPageAllowed()
                        && uri.getQuery() == null && uri.getFragment() == null && encodedPath != null
                        && encodedPath.equals(decodedPath)) {
                    if (MICROSOFT_MAIL_PATH.equals(encodedPath)) startMicrosoft(true, null);
                    else if (encodedPath.matches("/myai/android/mail-microsoft-send/mail-[a-f0-9]{64}"))
                        startMicrosoft(true, "send/" + encodedPath.substring(MICROSOFT_MAIL_SEND_PREFIX.length()));
                    else if (encodedPath.matches("/myai/android/mail-microsoft-modify/mail-[a-f0-9]{64}"))
                        startMicrosoft(true, "modify/" + encodedPath.substring(MICROSOFT_MAIL_MODIFY_PREFIX.length()));
                }
                return true;
            }
            if (NOTICES_ENABLE.equals(decodedPath) || NOTICES_SETTINGS.equals(decodedPath)) {
                if (mainFrame && userGesture && foreground && resumed && currentPageAllowed()
                        && uri.getQuery() == null && uri.getFragment() == null && decodedPath.equals(encodedPath)) {
                    if (NOTICES_SETTINGS.equals(decodedPath)) openNoticeSettings(true);
                    else if (noticesAllowed()) Toast.makeText(activity, "Mitteilungen sind schon erlaubt.", Toast.LENGTH_SHORT).show();
                    else if (Build.VERSION.SDK_INT >= 33 && activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                            != PackageManager.PERMISSION_GRANTED) askNotices(true);
                    else openNoticeSettings(false);
                }
                return true;
            }
            String reminderPath = uri.getPath();
            boolean calendar = REMINDER_ENABLE.equals(reminderPath) || REMINDER_DISABLE.equals(reminderPath);
            boolean briefing = BRIEFING_ENABLE.equals(reminderPath) || BRIEFING_DISABLE.equals(reminderPath);
            if (calendar || briefing) {
                if (mainFrame && userGesture && foreground && currentPageAllowed()
                        && uri.getQuery() == null && uri.getFragment() == null) {
                    Kind kind = calendar ? Kind.CALENDAR : Kind.BRIEFING;
                    if (calendar) ReminderAlarms.choose(activity, REMINDER_ENABLE.equals(reminderPath));
                    if (REMINDER_DISABLE.equals(reminderPath) || BRIEFING_DISABLE.equals(reminderPath)) {
                        clearReminder(kind);
                        reminderMessage(calendar ? "Erinnerungen ausgeschaltet." : "Android-Mitteilung fürs Briefing ausgeschaltet.");
                    } else if (Build.VERSION.SDK_INT >= 33 && activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                        if (reminderPermission == null) {
                            reminderPermission = kind;
                            activity.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTIFICATION_REQUEST);
                        }
                    } else if (!notificationsAllowed(kind)) reminderMessage("Benachrichtigungen in den Android-Einstellungen erlauben.");
                    else refreshReminders(kind, true);
                    notifyForeground();
                }
                return true;
            }
            if (!HEADSET_PATH.equals(uri.getPath())) return false;
            if (mainFrame && userGesture && currentPageAllowed()
                    && uri.getQuery() == null && uri.getFragment() == null) requestHeadsetPermission();
            return true;
        }
        if (mainFrame && userGesture && uri != null && uri.getUserInfo() == null
                && ("https".equals(uri.getScheme()) || "http".equals(uri.getScheme()))
                && uri.getHost() != null && !"127.0.0.1".equals(uri.getHost())
                && !"localhost".equalsIgnoreCase(uri.getHost()) && !"::1".equals(uri.getHost())) {
            try {
                activity.startActivity(new Intent(Intent.ACTION_VIEW, uri)
                    .addCategory(Intent.CATEGORY_BROWSABLE));
            } catch (ActivityNotFoundException ignored) {
                android.widget.Toast.makeText(activity, "Kein Browser zum Öffnen des Links gefunden.",
                    android.widget.Toast.LENGTH_SHORT).show();
            }
        }
        return true;
    }

    // MyAI is German first. On a phone set to English the WebView showed its own
    // date and time fields and dialogs in English ("12/03/2026", "8:00 AM"); it reads this locale
    // when it starts.
    @SuppressWarnings("deprecation")
    private void useGerman() {
        java.util.Locale german = java.util.Locale.GERMANY;
        java.util.Locale.setDefault(german);
        android.os.LocaleList.setDefault(new android.os.LocaleList(german));
        android.content.res.Configuration config =
            new android.content.res.Configuration(activity.getResources().getConfiguration());
        config.setLocales(new android.os.LocaleList(german));
        activity.getResources().updateConfiguration(config, activity.getResources().getDisplayMetrics());
    }

    void start() {
        showMessage("MyAI wird gestartet …", false, null);
        useGerman();
        view = new WebView(activity);
        // Remembered for „Herunterladen“; the touch itself goes on to the page unchanged.
        view.setOnTouchListener((touched, event) -> {
            if (event.getActionMasked() == android.view.MotionEvent.ACTION_DOWN) {
                lastTouch = android.os.SystemClock.uptimeMillis();
                touchFiles = 0;
            }
            return false;
        });
        WebView.setWebContentsDebuggingEnabled(false);
        WebSettings settings = view.getSettings();
        settings.setUserAgentString(settings.getUserAgentString() + " MyAIAndroid");
        settings.setJavaScriptEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setDomStorageEnabled(true);
        settings.setAllowFileAccess(false);
        // Only system-picked documents are granted to this app. Direct content
        // navigation/resource requests are still denied by the client below.
        settings.setAllowContentAccess(true);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setJavaScriptCanOpenWindowsAutomatically(false);
        settings.setSupportMultipleWindows(false);
        view.setWebChromeClient(new WebChromeClient() {
            @Override public void onPermissionRequest(PermissionRequest request) { requestAudio(request); }
            @Override public void onPermissionRequestCanceled(PermissionRequest request) {
                if (audioRequest == request) audioRequest = null;
            }
            // MyAI asks with its own dialog. Should a page still call alert()/confirm(), answer in
            // German and without the system's "The page at http://127.0.0.1 says".
            @Override public boolean onJsAlert(WebView w, String url, String message, android.webkit.JsResult result) {
                return pageDialog(message, result, false);
            }
            @Override public boolean onJsConfirm(WebView w, String url, String message, android.webkit.JsResult result) {
                return pageDialog(message, result, true);
            }
            @Override public boolean onShowFileChooser(WebView w, ValueCallback<Uri[]> callback,
                    WebChromeClient.FileChooserParams params) {
                if (closed || !allowed(Uri.parse(w.getUrl()))) return false;
                if (files != null) files.onReceiveValue(null);
                files = callback;
                java.util.ArrayList<String> types = new java.util.ArrayList<>();
                boolean images = true;
                for (String type : params.getAcceptTypes()) {
                    if (type == null || type.isEmpty()) continue;
                    // Each accepted type may itself be a list ("image/jpeg,image/png").
                    for (String one : type.split(",")) {
                        one = one.trim();
                        if (!one.matches("[A-Za-z0-9!#$&^_.+*-]+/[A-Za-z0-9!#$&^_.+*-]+")) continue;
                        types.add(one);
                        images &= one.startsWith("image/");
                    }
                }
                // <input accept="image/*" capture>: „Foto aufnehmen“ opens the camera app, no file picker.
                if (params.isCaptureEnabled() && images && !types.isEmpty()) return takePhoto();
                Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE);
                intent.setType(types.size() == 1 ? types.get(0) : "*/*");
                if (types.size() > 1) intent.putExtra(Intent.EXTRA_MIME_TYPES, types.toArray(new String[0]));
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, params.getMode() == FileChooserParams.MODE_OPEN_MULTIPLE);
                intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
                try { activity.startActivityForResult(intent, FILE_REQUEST); }
                catch (ActivityNotFoundException ignored) {
                    files = null;
                    callback.onReceiveValue(null);
                    android.widget.Toast.makeText(activity, "Keine Dateiauswahl verfügbar.", android.widget.Toast.LENGTH_SHORT).show();
                }
                return true;
            }
        });
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest r) {
                return navigate(r.getUrl(), r.hasGesture(), r.isForMainFrame());
            }
            @Override public boolean shouldOverrideUrlLoading(WebView w, String url) {
                return navigate(Uri.parse(url), false, true);
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView w, WebResourceRequest r) {
                if (allowed(r.getUrl()) && "/api/auth/logout".equals(r.getUrl().getPath()) && "POST".equals(r.getMethod())) {
                    handler.post(() -> {
                        ++saveGeneration; clearReminders();
                        clearNotices();
                        shareToken = null; deliveredShare = null;
                        ShareIntake.clear(activity);
                        if (cameraPhoto == null) CameraPhotos.clear(activity);
                    });
                }
                if (allowed(r.getUrl()) && r.getUrl().getPath().startsWith(SCHEDULES) && !"GET".equals(r.getMethod())) {
                    // A saved automation may speak up: ask Android's permission soon, while the person is here.
                    handler.postDelayed(noticeTick, 1500);
                }
                if (allowed(r.getUrl()) && r.getUrl().getPath().startsWith("/api/calendar/events")
                        && ("POST".equals(r.getMethod()) || "PUT".equals(r.getMethod()) || "DELETE".equals(r.getMethod()))) {
                    handler.postDelayed(() -> refreshEnabledReminder(Kind.CALENDAR), 1000);
                }
                // „Alle anhalten“/„Alle fortsetzen“ change the briefing's alarms as saving its plan does.
                if (allowed(r.getUrl()) && (BRIEFING_SCHEDULE.equals(r.getUrl().getPath())
                        || AUTOMATIONS_PAUSE.equals(r.getUrl().getPath())) && "PUT".equals(r.getMethod())) {
                    handler.post(() -> {
                        reminderGeneration[Kind.BRIEFING.ordinal()]++;
                        ReminderAlarms.drop(activity, Kind.BRIEFING);
                        handler.postDelayed(() -> refreshEnabledReminder(Kind.BRIEFING), 1000);
                    });
                }
                if (allowed(r.getUrl()) && r.getUrl().getPath() != null && r.getUrl().getPath().startsWith("/myai/android/shared/"))
                    return shared(r);
                if (allowed(r.getUrl()) && r.getUrl().getPath() != null && r.getUrl().getPath().startsWith(AppDownloads.PREFIX))
                    return downloadRequest(r);
                if (allowed(r.getUrl()) && r.getUrl().getPath() != null && r.getUrl().getPath().startsWith(AppDownloads.ALL_PREFIX))
                    return saveAllRequest(r);
                return allowed(r.getUrl()) ? null : denied();
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView w, String url) {
                return allowed(Uri.parse(url)) ? null : denied();
            }
            @Override public void onPageStarted(WebView w, String url, Bitmap favicon) {
                ++pageGeneration;
                backPending = false;
                cancelAudioRequest();
                if (!firstNavigation && allowed(Uri.parse(url)) && "/login".equals(Uri.parse(url).getPath())) {
                    clearReminders();
                    clearNotices();
                }
                firstNavigation = false;
                if (!allowed(Uri.parse(url))) {
                    w.stopLoading();
                    showUnavailable("Diese Seite kann hier nicht geöffnet werden.");
                }
            }
            @Override public void onPageFinished(WebView w, String url) {
                if (w == view && allowed(Uri.parse(url))) {
                    notifyForeground();
                    barColour();
                    if ("/".equals(Uri.parse(url).getPath())) { openNoticePlace(); deliverShare(); }
                }
            }
            @Override public void onReceivedError(WebView w, WebResourceRequest request, WebResourceError error) {
                if (w == view && request.isForMainFrame() && !closed)
                    showUnavailable("MyAI ist gerade nicht erreichbar. Bitte die App neu öffnen.");
            }
            @Override public boolean onRenderProcessGone(WebView w, RenderProcessGoneDetail detail) {
                boolean current = w == view;
                if (current) {
                    ++pageGeneration;
                    backPending = false;
                    view = null;
                    audioRequest = null;
                    files = null;
                    ++saveGeneration;
                    saveUrl = null;
                    saveCookie = null;
                    handler.removeCallbacksAndMessages(null);
                }
                if (w.getParent() instanceof ViewGroup) ((ViewGroup)w.getParent()).removeView(w);
                w.destroy();
                if (!closed && current) {
                    showMessage("Die MyAI-Oberfläche wurde beendet.", true, activity::recreate);
                }
                return true;
            }
        });
        awaitReady();
    }

    private void awaitReady() {
        if (closed || view == null) return;
        // Read before the status: Python writes "cancelled" before its thread ends.
        boolean ended = PythonActivity.mPythonThread != null && !PythonActivity.mPythonThread.isAlive();
        if (startCancelled()) {
            // „MyAI schließen“ in the password dialog ended the start on purpose: close, no error.
            handler.removeCallbacksAndMessages(null);
            activity.finishAndRemoveTask();
            return;
        }
        if (ended) {
            showUnavailable("Der lokale MyAI-Server konnte nicht starten. Bitte die App neu öffnen.");
            return;
        }
        try {
            File report = new File(host, "status.json");
            if (report.isFile()) {
                String status = new JSONObject(read(report)).optString("status");
                if ("failed".equals(status)) {
                    showUnavailable("Der lokale MyAI-Server konnte nicht starten. Bitte die App neu öffnen.");
                    return;
                }
                if ("locked".equals(status)) {
                    polls = 0;
                    handler.postDelayed(() -> awaitReady(), 200);
                    return;
                }
            }
            if (++polls > 600) { showUnavailable("Der Start dauert zu lange. Bitte MyAI neu öffnen."); return; }
            File ready = new File(host, "ready.json");
            if (ready.isFile()) {
                JSONObject info = new JSONObject(read(ready));
                port = info.getInt("port");
                String capability = info.getString("capability");
                if (port < 1024 || port > 65535 || !capability.matches("[A-Za-z0-9_-]{43}"))
                    throw new IllegalStateException("Invalid readiness");
                googleEnabled = Boolean.TRUE.equals(info.opt("google_calendar_client"));
                googleBackupEnabled = Boolean.TRUE.equals(info.opt("google_drive_backup"));
                googleMailEnabled = Boolean.TRUE.equals(info.opt("google_mail_client"));
                Object microsoftId = info.opt("microsoft_calendar_client_id");
                if (microsoftId instanceof String && ((String)microsoftId).matches(
                        "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"))
                    microsoftClientId = (String)microsoftId;
                Object microsoftMailId = info.opt("microsoft_mail_client_id");
                if (microsoftMailId instanceof String && ((String)microsoftMailId).matches(
                        "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"))
                    microsoftMailClientId = (String)microsoftMailId;
                String origin = "http://127.0.0.1:" + port;
                String signin = info.optString("signin_ticket", "");
                String entry = origin + (signin.matches("[A-Za-z0-9_-]{43}") ? "/login#myai-start=" + signin : "/login");
                CookieManager cookies = CookieManager.getInstance();
                cookies.setAcceptCookie(true);
                cookies.setAcceptThirdPartyCookies(view, false);
                cookies.setCookie(origin, "myai_shell_cap=" + capability + "; Path=/; HttpOnly; SameSite=Strict", ok -> {
                    if (closed || view == null) return;
                    if (!Boolean.TRUE.equals(ok)) { showUnavailable("MyAI konnte den lokalen Zugriff nicht vorbereiten."); return; }
                    cookies.flush();
                    activity.setContentView(view);
                    // Restore only our own local history after installing this
                    // process's capability; otherwise show the normal login.
                    Bundle saved = previous == null ? null : previous.getBundle("myai.webview");
                    if (saved != null && view.restoreState(saved) != null && allowed(Uri.parse(view.getUrl()))) {
                        view.reload();
                    } else view.loadUrl(entry);
                    handler.postDelayed(noticeTick, 3000);
                });
                return;
            }
        } catch (FileNotFoundException changingRecord) {
            // The host can remove a stale readiness record while starting.
        } catch (Exception error) {
            Log.w("MyAIHost", "Invalid local startup record (" + error.getClass().getSimpleName() + ")");
            showUnavailable("MyAI konnte seinen lokalen Start nicht bestätigen. Bitte neu öffnen.");
            return;
        }
        handler.postDelayed(() -> awaitReady(), 200);
    }

    private boolean startCancelled() {
        try {
            File report = new File(host, "status.json");
            return report.isFile() && "cancelled".equals(new JSONObject(read(report)).optString("status"));
        } catch (Exception unreadable) {
            return false;
        }
    }

    void saveState(Bundle target) {
        if (view != null && port != 0) {
            Bundle saved = new Bundle();
            view.saveState(saved);
            target.putBundle("myai.webview", saved);
        }
    }
    boolean onActivityResult(int request, int result, Intent intent) {
        if (request == CAMERA_REQUEST) {
            Uri photo = cameraPhoto;
            cameraPhoto = null;
            ValueCallback<Uri[]> callback = files;
            files = null;
            // The camera app's write right ends here; nothing keeps a lasting right.
            if (photo != null) activity.revokeUriPermission(photo,
                    Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
            boolean taken = result == Activity.RESULT_OK && photo != null && !closed && currentPageAllowed()
                    && CameraPhotos.taken(activity, photo) != null;
            if (!taken) CameraPhotos.clear(activity);
            if (!taken && result == Activity.RESULT_OK && photo != null)
                Toast.makeText(activity, "Das Foto konnte nicht übernommen werden. Bitte noch einmal aufnehmen.",
                        Toast.LENGTH_LONG).show();
            if (callback != null) callback.onReceiveValue(taken ? new Uri[] {photo} : null);
            return true;
        }
        if (request == GOOGLE_REQUEST) {
            if (googleAuthorization != null && googleBusy && googleSessionValid())
                googleAuthorization.onActivityResult(result, intent);
            else clearGoogle();
            return true;
        }
        if (request == AppDownloads.SAVE_REQUEST) {
            downloads.chosen(result, intent);
            return true;
        }
        if (request == GALLERY_SAVE_REQUEST) {
            String url = saveUrl, cookie = saveCookie;
            saveUrl = null; saveCookie = null;
            if (url == null || cookie == null) return true;
            if (result != Activity.RESULT_OK || intent == null || intent.getData() == null) {
                saveBusy = false;
                return true;
            }
            Uri target = intent.getData();
            if (!"content".equals(target.getScheme()) || closed || !currentPageAllowed()
                    || !cookie.equals(CookieManager.getInstance().getCookie("http://127.0.0.1:" + port))) {
                saveBusy = false;
                saveMessage("Das Bild konnte nicht gespeichert werden. Bitte erneut anmelden und versuchen.");
                return true;
            }
            saveGalleryImage(url, cookie, target, pendingSaveGeneration);
            return true;
        }
        if (request != FILE_REQUEST) return false;
        if (files == null) return true;
        ValueCallback<Uri[]> callback = files;
        files = null;
        Uri[] chosen = WebChromeClient.FileChooserParams.parseResult(result, intent);
        if (chosen != null) {
            for (Uri uri : chosen) {
                if (uri == null || !"content".equals(uri.getScheme())) { chosen = null; break; }
            }
        }
        callback.onReceiveValue(chosen);
        return true;
    }
    private void saveMessage(String message) {
        if (!closed) Toast.makeText(activity, message, Toast.LENGTH_LONG).show();
    }

    private void startGallerySave(String url) {
        if (url == null) return;
        Uri uri = Uri.parse(url);
        String path = uri.getEncodedPath();
        if (closed || saveBusy || !foreground || !currentPageAllowed() || !allowed(uri)
                || uri.getQuery() != null || uri.getFragment() != null || path == null
                || !path.matches("/api/generated-image/[A-Za-z0-9][A-Za-z0-9._-]{0,122}\\.(?i:png|jpe?g|gif|webp)")) return;
        String cookie = CookieManager.getInstance().getCookie("http://127.0.0.1:" + port);
        if (cookie == null) { saveMessage("Bitte zuerst anmelden."); return; }
        String name = uri.getLastPathSegment();
        String type = galleryMime(name);
        saveBusy = true;
        saveUrl = url;
        saveCookie = cookie;
        pendingSaveGeneration = saveGeneration;
        Intent chooser = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(type).putExtra(Intent.EXTRA_TITLE, name)
                .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION);
        try { activity.startActivityForResult(chooser, GALLERY_SAVE_REQUEST); }
        catch (ActivityNotFoundException e) {
            saveBusy = false; saveUrl = null; saveCookie = null;
            saveMessage("Keine Dateiauswahl zum Speichern verfügbar.");
        }
    }

    // The browser may leave the Activity stopped. Keep the launch context only
    // in this instance; a cold start or recreated Activity cannot accept a reply.
    private void clearMicrosoft() {
        microsoftCookie = null; microsoftView = null; microsoftPending = null;
        microsoftState = null; microsoftStarting = false; microsoftActiveClientId = null;
        microsoftMail = false; ++microsoftGeneration;
    }

    private boolean microsoftSessionValid() {
        return !closed && microsoftView != null && microsoftView == view
                && microsoftPage == pageGeneration && currentPageAllowed()
                && microsoftCookie != null && microsoftCookie.equals(
                    CookieManager.getInstance().getCookie("http://127.0.0.1:" + port));
    }

    private HttpURLConnection calendarConnection(String path, String cookie) throws Exception {
        HttpURLConnection c = (HttpURLConnection)new URL("http://127.0.0.1:" + port + path)
                .openConnection(Proxy.NO_PROXY);
        c.setInstanceFollowRedirects(false);
        c.setConnectTimeout(10000); c.setReadTimeout(10000);
        c.setRequestMethod("POST"); c.setDoOutput(true);
        c.setRequestProperty("Cookie", cookie);
        c.setRequestProperty("Content-Type", "text/plain; charset=us-ascii");
        c.setRequestProperty("Accept-Encoding", "identity");
        return c;
    }

    private String microsoftAuthorizeState(String address, String clientId) {
        try {
            if (address == null || address.length() > 8192) return null;
            Uri u = Uri.parse(address);
            if (!"https".equals(u.getScheme()) || !"login.microsoftonline.com".equals(u.getHost())
                    || !"login.microsoftonline.com".equals(u.getEncodedAuthority())
                    || u.getUserInfo() != null || u.getPort() != -1 || u.getFragment() != null
                    || u.getEncodedPath() == null || !u.getEncodedPath().matches(
                        "/[A-Za-z0-9.-]+/oauth2/v2\\.0/authorize")) return null;
            java.util.List<String> ids = u.getQueryParameters("client_id");
            java.util.List<String> redirects = u.getQueryParameters("redirect_uri");
            java.util.List<String> states = u.getQueryParameters("state");
            return ids.size() == 1 && clientId.equals(ids.get(0))
                    && redirects.size() == 1 && ("msal" + clientId + "://auth").equals(redirects.get(0))
                    && states.size() == 1 && states.get(0).matches("[A-Za-z0-9_-]{43}") ? states.get(0) : null;
        } catch (Exception ignored) { return null; }
    }

    // grantPath: null (read), "send/mail-…" or "modify/mail-…" (M4e: "Mails ändern" on Android).
    private void startMicrosoft(boolean mail, String grantPath) {
        final String clientId = mail ? microsoftMailClientId : microsoftClientId;
        if (clientId == null || microsoftStarting) return;
        // A new deliberate attempt replaces a browser flow the user abandoned.
        clearMicrosoft();
        String cookie = CookieManager.getInstance().getCookie("http://127.0.0.1:" + port);
        if (cookie == null) { saveMessage("Bitte zuerst anmelden."); return; }
        microsoftStarting = true; microsoftCookie = cookie; microsoftView = view; microsoftPage = pageGeneration;
        microsoftActiveClientId = clientId; microsoftMail = mail;
        final int generation = microsoftGeneration;
        final String startPath = mail ? (grantPath == null ? "/api/myai/mail/native/microsoft/start"
                : "/api/myai/mail/native/microsoft/" + grantPath + "/start")
                : "/api/myai/calendar/native/microsoft/start";
        new Thread(() -> {
            String authorize = null; HttpURLConnection c = null;
            try {
                c = calendarConnection(startPath, cookie);
                c.setFixedLengthStreamingMode(0);
                try (OutputStream out = c.getOutputStream()) { }
                if (c.getResponseCode() != 200) throw new IllegalStateException();
                try (InputStream in = c.getInputStream(); java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream()) {
                    byte[] bytes = new byte[1024]; int n;
                    while ((n = in.read(bytes)) != -1) {
                        out.write(bytes, 0, n); if (out.size() > 16384) throw new IllegalStateException();
                    }
                    authorize = new JSONObject(out.toString("UTF-8")).getString("authorize");
                }
            } catch (Exception ignored) { }
            finally { if (c != null) c.disconnect(); }
            final String result = authorize;
            handler.post(() -> {
                if (generation != microsoftGeneration) return;
                String state = microsoftAuthorizeState(result, clientId);
                if (!microsoftStarting || !foreground || !resumed || !microsoftSessionValid()
                        || state == null) {
                    clearMicrosoft();
                    if (!closed && foreground && resumed) saveMessage(mail ? "Microsoft-Mail konnte nicht geöffnet werden." : "Microsoft-Kalender konnte nicht geöffnet werden.");
                    return;
                }
                microsoftState = state;
                microsoftStarting = false;
                try {
                    activity.startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(result))
                            .addCategory(Intent.CATEGORY_BROWSABLE).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                } catch (ActivityNotFoundException e) {
                    clearMicrosoft(); saveMessage("Kein Browser zum Öffnen gefunden.");
                }
            });
        }).start();
    }

    // Consume all intents for our configured scheme, including invalid ones,
    // so neither the WebView nor p4a listeners receive authorization data.
    boolean onNewIntent(Intent intent) {
        String share = shareExtra(intent);
        if (share != null) {
            if (ShareIntake.known(share)) { shareToken = share; shareTries = 0; deliverShare(); }
            return true;
        }
        if (AutomationNotices.isOpenIntent(intent)) {
            String place = AutomationNotices.place(activity, intent);
            if (place != null) { noticePlace = place; openNoticePlace(); }
            return true;
        }
        if (intent == null || !Intent.ACTION_VIEW.equals(intent.getAction()) || intent.getData() == null) return false;
        Uri u = intent.getData();
        String scheme = u.getScheme();
        if (scheme == null || !((microsoftClientId != null && ("msal" + microsoftClientId).equals(scheme))
                || (microsoftMailClientId != null && ("msal" + microsoftMailClientId).equals(scheme)))) return false;
        // Do not retain the provider reply in the Activity's intent object.
        intent.setData(null);
        String raw = u.toString();
        if (microsoftActiveClientId == null || !("msal" + microsoftActiveClientId).equals(scheme)
                || microsoftStarting || microsoftPending != null || !microsoftSessionValid()
                || !"auth".equals(u.getEncodedAuthority()) || u.getUserInfo() != null || u.getPort() != -1
                || (u.getEncodedPath() != null && !u.getEncodedPath().isEmpty())
                || u.getFragment() != null || u.getEncodedQuery() == null
                || raw.length() > 8192 || !raw.matches("[\\x21-\\x7e]+")) return true;
        java.util.List<String> states = u.getQueryParameters("state");
        if (microsoftState == null || states.size() != 1 || !microsoftState.equals(states.get(0))) return true;
        microsoftPending = raw;
        if (foreground && resumed) {
            String pending = microsoftPending; microsoftPending = null; finishMicrosoft(pending);
        }
        return true;
    }

    private boolean validMicrosoftResult(String location, boolean mail) {
        if (mail) return "/?myai_workspace=mail&mail_connected=1".equals(location)
                || "/?myai_workspace=mail&mail_send_connected=1".equals(location)
                || "/?myai_workspace=mail&mail_modify_connected=1".equals(location)
                || "/?myai_workspace=mail&mail_error=1".equals(location);
        if (location == null || location.length() > 1024
                || !location.matches("/\\?myai_workspace=calendar&calendar_oauth_provider=microsoft&calendar_oauth_(success=1&calendar_oauth_account=[A-Za-z0-9_-]{1,256}|error=[A-Za-z0-9_-]{1,128})")) return false;
        return true;
    }

    private void finishMicrosoft(String reply) {
        if (!foreground || !resumed || !microsoftSessionValid()) { clearMicrosoft(); return; }
        final String cookie = microsoftCookie;
        final boolean mail = microsoftMail;
        final int generation = microsoftGeneration;
        // Prevent another intent or click from starting a second callback.
        microsoftStarting = true;
        new Thread(() -> {
            String location = null; HttpURLConnection c = null;
            byte[] body = reply.getBytes(StandardCharsets.US_ASCII);
            try {
                c = calendarConnection(mail ? "/api/myai/mail/native/microsoft/callback"
                        : "/api/myai/calendar/native/microsoft/callback", cookie);
                c.setFixedLengthStreamingMode(body.length);
                try (OutputStream out = c.getOutputStream()) { out.write(body); }
                if (c.getResponseCode() == 303) location = c.getHeaderField("Location");
            } catch (Exception ignored) { }
            finally { java.util.Arrays.fill(body, (byte)0); if (c != null) c.disconnect(); }
            final String result = location;
            handler.post(() -> {
                if (generation != microsoftGeneration) return;
                boolean valid = microsoftStarting && foreground && resumed && microsoftSessionValid();
                clearMicrosoft();
                if (valid && validMicrosoftResult(result, mail)) view.loadUrl("http://127.0.0.1:" + port + result);
                else if (valid) saveMessage(mail ? "Microsoft-Mail konnte nicht verbunden werden." : "Microsoft-Kalender konnte nicht verbunden werden.");
            });
        }).start();
    }

    private void clearGoogle() {
        ++googleGeneration;
        googleAuthorization = null; googleCookie = null; googleView = null;
        googleRequestId = null; googlePending = null; googleBusy = false;
    }

    private boolean googleSessionValid() {
        return !closed && googleView != null && googleView == view
                && googlePage == pageGeneration && currentPageAllowed()
                && googleCookie != null && googleCookie.equals(
                    CookieManager.getInstance().getCookie("http://127.0.0.1:" + port));
    }

    private void startGoogle(String mode, String accountId) {
        final boolean backup = "drive".equals(mode);
        final boolean mail = mode.startsWith("mail");
        if (!(backup ? googleBackupEnabled : mail ? googleMailEnabled : googleEnabled) || googleBusy) return;
        String cookie = CookieManager.getInstance().getCookie("http://127.0.0.1:" + port);
        if (cookie == null) { saveMessage("Bitte zuerst anmelden."); return; }
        googleBusy = true; googleMode = mode; googleCookie = cookie; googleView = view; googlePage = pageGeneration;
        final int generation = ++googleGeneration;
        new Thread(() -> {
            String requestId = null; HttpURLConnection c = null;
            try {
                c = calendarConnection(backup ? "/api/myai/assistant/backup/google/native/start"
                        : "mail_send".equals(mode) ? "/api/myai/mail/native/google/send/" + accountId + "/start"
                        : "mail_modify".equals(mode) ? "/api/myai/mail/native/google/modify/" + accountId + "/start"
                        : mail ? "/api/myai/mail/native/google/start"
                        : "/api/myai/calendar/native/google/start", cookie);
                c.setFixedLengthStreamingMode(0);
                try (OutputStream out = c.getOutputStream()) { }
                if (c.getResponseCode() != 200) throw new IllegalStateException();
                try (InputStream in = c.getInputStream(); java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream()) {
                    byte[] bytes = new byte[1024]; int n;
                    while ((n = in.read(bytes)) != -1) {
                        out.write(bytes, 0, n); if (out.size() > 16384) throw new IllegalStateException();
                    }
                    requestId = new JSONObject(out.toString("UTF-8")).getString("request_id");
                }
            } catch (Exception ignored) { }
            finally { if (c != null) c.disconnect(); }
            final String id = requestId;
            handler.post(() -> {
                if (generation != googleGeneration) return;
                if (!googleBusy || !foreground || !resumed || !googleSessionValid()
                        || id == null || !id.matches("[A-Za-z0-9_-]{43}")) {
                    clearGoogle();
                    if (!closed && foreground && resumed) saveMessage(backup
                            ? "Google-Drive-Sicherung konnte nicht geöffnet werden." : mail ? "Google-Mail konnte nicht geöffnet werden." : "Google-Kalender konnte nicht geöffnet werden.");
                    return;
                }
                googleRequestId = id;
                try {
                    GoogleCallback callback = new GoogleCallback() {
                        @Override public boolean canLaunch() {
                            return generation == googleGeneration && googleBusy && foreground && resumed && googleSessionValid();
                        }
                        @Override public void complete(String token, java.util.List<String> scopes, String error) {
                            if (generation != googleGeneration) return;
                            if (!googleBusy || !googleSessionValid()) { clearGoogle(); return; }
                            try {
                                JSONObject body = new JSONObject().put("request_id", googleRequestId);
                                if (token == null || token.isEmpty() || scopes == null)
                                    body.put("error", "services_unavailable".equals(error) ? error : "access_denied");
                                else body.put("access_token", token).put("scopes", new JSONArray(scopes));
                                googlePending = body;
                                if (foreground && resumed) finishGoogle();
                            } catch (Exception ignored) { clearGoogle(); }
                        }
                    };
                    Class<?> helper = Class.forName("org.kivy.android.GoogleCalendarAuthorization");
                    googleAuthorization = (GoogleAuthorization)helper.getDeclaredConstructor(
                            Activity.class, GoogleCallback.class, String.class).newInstance(activity, callback, mode);
                    googleAuthorization.start();
                } catch (Exception | LinkageError ignored) {
                    clearGoogle(); saveMessage(backup ? "Google-Drive-Sicherung ist auf diesem Gerät nicht verfügbar."
                            : mail ? "Google-Mail ist auf diesem Gerät nicht verfügbar." : "Google-Kalender ist auf diesem Gerät nicht verfügbar.");
                }
            });
        }).start();
    }

    private void finishGoogle() {
        if (!foreground || !resumed || googlePending == null) return;
        if (!googleSessionValid()) { clearGoogle(); return; }
        final String cookie = googleCookie;
        final String mode = googleMode;
        final boolean backup = "drive".equals(mode);
        final boolean mail = mode.startsWith("mail");
        final int generation = googleGeneration;
        final byte[] body = googlePending.toString().getBytes(StandardCharsets.UTF_8);
        googlePending = null;
        googleAuthorization = null;
        new Thread(() -> {
            String location = null; HttpURLConnection c = null;
            try {
                c = calendarConnection(backup ? "/api/myai/assistant/backup/google/native/callback"
                        : mail ? "/api/myai/mail/native/google/callback"
                        : "/api/myai/calendar/native/google/callback", cookie);
                c.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                c.setFixedLengthStreamingMode(body.length);
                try (OutputStream out = c.getOutputStream()) { out.write(body); }
                if (c.getResponseCode() == 303) location = c.getHeaderField("Location");
            } catch (Exception ignored) { }
            finally { java.util.Arrays.fill(body, (byte)0); if (c != null) c.disconnect(); }
            final String result = location;
            handler.post(() -> {
                if (generation != googleGeneration) return;
                boolean valid = googleBusy && foreground && resumed && googleSessionValid();
                clearGoogle();
                if (valid && result != null && result.length() <= 1024 && (backup
                        ? result.matches("/\\?myai_backup_(connected=1|error=[a-z_]{1,128})")
                        : mail ? result.matches("/\\?myai_workspace=mail&mail_(connected|send_connected|modify_connected|error|services_unavailable)=1")
                        : result.matches("/\\?myai_workspace=calendar&calendar_oauth_provider=google&calendar_oauth_(success=1&calendar_oauth_account=[A-Za-z0-9_-]{1,256}|error=[A-Za-z0-9_-]{1,128})")))
                    view.loadUrl("http://127.0.0.1:" + port + result);
                else if (valid) saveMessage(backup ? "Google-Drive-Sicherung konnte nicht verbunden werden."
                        : mail ? "Google-Mail konnte nicht verbunden werden." : "Google-Kalender konnte nicht verbunden werden.");
            });
        }).start();
    }

    private void closeAfterBackup() {
        String origin = "http://127.0.0.1:" + port;
        String cookie = CookieManager.getInstance().getCookie(origin);
        if (cookie == null) return;
        final int generation = pageGeneration;
        new Thread(() -> {
            try {
                if (!loopbackJson("/api/myai/assistant/backup/status", cookie).getBoolean("restart_required")) return;
                handler.post(() -> {
                    if (!closed && foreground && resumed && generation == pageGeneration && currentPageAllowed()
                            && cookie.equals(CookieManager.getInstance().getCookie(origin)))
                        activity.finishAndRemoveTask();
                });
            } catch (Exception ignored) { }
        }).start();
    }

    private boolean saveValid(String cookie, int generation) {
        return !closed && generation == saveGeneration
                && cookie.equals(CookieManager.getInstance().getCookie("http://127.0.0.1:" + port));
    }

    private static String galleryMime(String name) {
        String lower = name.toLowerCase(java.util.Locale.ROOT);
        return lower.endsWith(".png") ? "image/png" : lower.endsWith(".gif") ? "image/gif"
                : lower.endsWith(".webp") ? "image/webp" : "image/jpeg";
    }

    private static boolean validGalleryBytes(byte[] b, String type) {
        if ("image/png".equals(type)) return b.length >= 8 && (b[0] & 255) == 137 && b[1] == 80
                && b[2] == 78 && b[3] == 71 && b[4] == 13 && b[5] == 10 && b[6] == 26 && b[7] == 10;
        if ("image/jpeg".equals(type)) return b.length >= 3 && (b[0] & 255) == 255
                && (b[1] & 255) == 216 && (b[2] & 255) == 255;
        if ("image/gif".equals(type)) return b.length >= 6 && b[0] == 71 && b[1] == 73 && b[2] == 70
                && b[3] == 56 && (b[4] == 55 || b[4] == 57) && b[5] == 97;
        return "image/webp".equals(type) && b.length >= 12 && b[0] == 82 && b[1] == 73
                && b[2] == 70 && b[3] == 70 && b[8] == 87 && b[9] == 69 && b[10] == 66 && b[11] == 80;
    }

    private void saveGalleryImage(String url, String cookie, Uri target, int generation) {
        new Thread(() -> {
            boolean success = false;
            boolean outputOpened = false;
            boolean writeAttempted = false;
            HttpURLConnection connection = null;
            try {
                if (!saveValid(cookie, generation)) throw new SecurityException();
                connection = (HttpURLConnection) new URL(url).openConnection(Proxy.NO_PROXY);
                connection.setInstanceFollowRedirects(false);
                connection.setConnectTimeout(10000); connection.setReadTimeout(10000);
                connection.setRequestProperty("Cookie", cookie);
                connection.setRequestProperty("Accept-Encoding", "identity");
                if (connection.getResponseCode() != 200) throw new IllegalStateException();
                String encoding = connection.getContentEncoding();
                if (encoding != null && !"identity".equalsIgnoreCase(encoding)) throw new IllegalStateException();
                String type = connection.getContentType();
                String expected = galleryMime(Uri.parse(url).getLastPathSegment());
                if (!expected.equals(type)) throw new IllegalStateException();
                long contentLength = connection.getContentLengthLong();
                if (contentLength <= 0 || contentLength > GALLERY_MAX_BYTES) throw new IllegalStateException();
                byte[] data = new byte[(int) contentLength];
                try (InputStream input = connection.getInputStream()) {
                    int at = 0;
                    while (at < data.length) {
                        if (!saveValid(cookie, generation)) throw new SecurityException();
                        int count = input.read(data, at, Math.min(8192, data.length - at));
                        if (count <= 0) throw new IllegalStateException();
                        at += count;
                    }
                    if (input.read() != -1) throw new IllegalStateException();
                }
                if (!validGalleryBytes(data, expected) || !saveValid(cookie, generation)) throw new IllegalStateException();
                try (OutputStream output = activity.getContentResolver().openOutputStream(target, "wt")) {
                    if (output == null) throw new IllegalStateException();
                    outputOpened = true;
                    for (int at = 0; at < data.length; at += 8192) {
                        if (!saveValid(cookie, generation)) throw new SecurityException();
                        writeAttempted = true;
                        output.write(data, at, Math.min(8192, data.length - at));
                    }
                    if (!saveValid(cookie, generation)) throw new SecurityException();
                }
                success = true;
            } catch (Exception ignored) {
                // The chooser created this document. Only clean up after an actual write attempt;
                // some providers cannot delete documents, so cleanup is best effort.
                if (outputOpened && writeAttempted) {
                    try { android.provider.DocumentsContract.deleteDocument(activity.getContentResolver(), target); }
                    catch (Exception ignoredDelete) { }
                }
            } finally {
                if (connection != null) connection.disconnect();
                final boolean done = success;
                handler.post(() -> {
                    saveBusy = false;
                    if (!closed) saveMessage(done ? "Bild gespeichert." : "Das Bild konnte nicht gespeichert werden.");
                });
            }
        }).start();
    }

    private boolean pageDialog(String message, android.webkit.JsResult result, boolean question) {
        if (closed || activity.isFinishing()) { result.cancel(); return true; }
        AlertDialog.Builder dialog = new AlertDialog.Builder(activity)
                .setMessage(message == null ? "" : message)
                .setPositiveButton("OK", (d, which) -> result.confirm())
                .setOnCancelListener(d -> result.cancel());
        if (question) dialog.setNegativeButton("Abbrechen", (d, which) -> result.cancel());
        dialog.show();
        return true;
    }

    // WebView history does not include menus, windows or sheets. Ask the current
    // local page to close the topmost one (search overlay, then MyAI's own
    // window.__myaiBack) before navigating or leaving the Activity.
    void goBack(Runnable fallback) {
        if (closed || backPending) return;
        final WebView current = view;
        if (current == null || !currentPageAllowed()) { fallback.run(); return; }
        final int generation = pageGeneration;
        backPending = true;
        current.evaluateJavascript("(function(){var e=document.getElementById('search-overlay');"
                + "if(e&&!e.classList.contains('hidden')){e.click();return e.classList.contains('hidden');}"
                + "try{return typeof window.__myaiBack==='function'&&window.__myaiBack()===true;}"
                + "catch(x){return false;}})()", result -> {
            if (closed || view != current || generation != pageGeneration || !backPending) return;
            backPending = false;
            if ("true".equals(result)) return;
            // A null/invalid result does not prove the UI declined the press.
            if (!"false".equals(result)) return;
            if (current.canGoBack()) current.goBack(); else fallback.run();
        });
    }
    void onStart() { foreground = true; reminderLoop(); watchAudioRoute(true); }
    void onStop() {
        foreground = false;
        watchAudioRoute(false);
        notifyForeground();
        for (Kind kind : Kind.values()) reminderGeneration[kind.ordinal()]++;
        handler.removeCallbacks(reminderTick);
        cancelAudioRequest();
    }

    private void notifyForeground() {
        if (closed || view == null || !currentPageAllowed()) return;
        view.evaluateJavascript("window.__myaiAndroidForeground=" + (foreground && resumed)
                + ";window.__myaiAndroidAudioForeground=" + (foreground && (resumed || (permissionInFlight && audioRequest != null)))
                + ";window.__myaiAndroidAudioRoute='" + audioRoute() + "'"
                + ";window.__myaiAndroidReminders='" + reminderState() + "'"
                + ";window.__myaiAndroidNotices=" + noticesAllowed()
                + ";window.dispatchEvent(new Event('myai:android-foreground'));", null);
    }

    // Sprachmodus E2: with headphones any sentence interrupts MyAI, over the
    // loudspeaker only „Stopp“ or the name. Anything not clearly headphones counts as loudspeaker
    // (a Bluetooth box or a car kit included).
    private android.media.AudioDeviceCallback audioRouteCallback;

    private void watchAudioRoute(boolean watch) {
        android.media.AudioManager audio = (android.media.AudioManager) activity.getSystemService(Activity.AUDIO_SERVICE);
        if (audio == null) return;
        if (!watch) {
            if (audioRouteCallback != null) audio.unregisterAudioDeviceCallback(audioRouteCallback);
            audioRouteCallback = null;
            return;
        }
        if (audioRouteCallback != null) return;
        audioRouteCallback = new android.media.AudioDeviceCallback() {
            @Override public void onAudioDevicesAdded(android.media.AudioDeviceInfo[] added) { notifyAudioRoute(); }
            @Override public void onAudioDevicesRemoved(android.media.AudioDeviceInfo[] removed) { notifyAudioRoute(); }
        };
        audio.registerAudioDeviceCallback(audioRouteCallback, handler);
    }

    private void notifyAudioRoute() {
        if (closed || view == null || !currentPageAllowed()) return;
        view.evaluateJavascript("window.__myaiAndroidAudioRoute='" + audioRoute()
                + "';window.dispatchEvent(new Event('myai:android-audio-route'));", null);
    }

    private String audioRoute() {
        android.media.AudioManager audio = (android.media.AudioManager) activity.getSystemService(Activity.AUDIO_SERVICE);
        if (audio == null) return "speaker";
        for (android.media.AudioDeviceInfo device : audio.getDevices(android.media.AudioManager.GET_DEVICES_OUTPUTS)) {
            int type = device.getType();
            if (type == android.media.AudioDeviceInfo.TYPE_WIRED_HEADPHONES
                    || type == android.media.AudioDeviceInfo.TYPE_WIRED_HEADSET
                    || type == android.media.AudioDeviceInfo.TYPE_USB_HEADSET
                    || (Build.VERSION.SDK_INT >= 31 && type == android.media.AudioDeviceInfo.TYPE_BLE_HEADSET)) return "headphones";
            if ((type == android.media.AudioDeviceInfo.TYPE_BLUETOOTH_A2DP || type == android.media.AudioDeviceInfo.TYPE_BLUETOOTH_SCO)
                    && bluetoothHeadphones(device)) return "headphones";
        }
        return "speaker";
    }

    // Only a Bluetooth device that calls itself headphones or a worn headset; needs the headset permission.
    private boolean bluetoothHeadphones(android.media.AudioDeviceInfo device) {
        if (Build.VERSION.SDK_INT < 28) return false;
        if (Build.VERSION.SDK_INT >= 31
                && activity.checkSelfPermission(Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) return false;
        try {
            android.bluetooth.BluetoothManager manager =
                    (android.bluetooth.BluetoothManager) activity.getSystemService(Activity.BLUETOOTH_SERVICE);
            android.bluetooth.BluetoothAdapter adapter = manager == null ? null : manager.getAdapter();
            String address = device.getAddress();
            if (adapter == null || address == null || !android.bluetooth.BluetoothAdapter.checkBluetoothAddress(address)) return false;
            android.bluetooth.BluetoothClass kind = adapter.getRemoteDevice(address).getBluetoothClass();
            if (kind == null) return false;
            int type = kind.getDeviceClass();
            return type == android.bluetooth.BluetoothClass.Device.AUDIO_VIDEO_HEADPHONES
                    || type == android.bluetooth.BluetoothClass.Device.AUDIO_VIDEO_WEARABLE_HEADSET;
        } catch (RuntimeException error) {
            return false;
        }
    }
    private boolean notificationsAllowed(Kind kind) {
        return (Build.VERSION.SDK_INT < 33 || activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
            && ((android.app.NotificationManager)activity.getSystemService(Activity.NOTIFICATION_SERVICE)).areNotificationsEnabled()
            && (Build.VERSION.SDK_INT < 26
                || ((android.app.NotificationManager)activity.getSystemService(Activity.NOTIFICATION_SERVICE)).getNotificationChannel(kind.channel) == null
                || ((android.app.NotificationManager)activity.getSystemService(Activity.NOTIFICATION_SERVICE)).getNotificationChannel(kind.channel).getImportance() != android.app.NotificationManager.IMPORTANCE_NONE);
    }
    private void reminderMessage(String message) { Toast.makeText(activity, message, Toast.LENGTH_LONG).show(); }
    private void clearReminder(Kind kind) {
        reminderGeneration[kind.ordinal()]++;
        ReminderAlarms.clear(activity, kind);
    }
    private void clearReminders() {
        for (Kind kind : Kind.values()) clearReminder(kind);
    }
    private void refreshEnabledReminder(Kind kind) {
        if (!foreground) return;
        if (kind == Kind.CALENDAR ? !ReminderAlarms.off(activity) : !ReminderAlarms.owner(activity, kind).isEmpty())
            refreshReminders(kind, false);
    }
    /** For the switch in the settings: on, off, or on while Android shows no notices of MyAI. */
    private String reminderState() {
        if (ReminderAlarms.off(activity)) return "off";
        return notificationsAllowed(Kind.CALENDAR) ? "on" : "blocked";
    }
    private void reminderLoop() {
        if (closed || !foreground) return;
        for (Kind kind : Kind.values()) refreshEnabledReminder(kind);
        handler.postDelayed(reminderTick, 15000);
    }
    private JSONObject loopbackJson(String path, String cookie) throws Exception {
        HttpURLConnection connection = (HttpURLConnection)new URL("http://127.0.0.1:" + port + path).openConnection(Proxy.NO_PROXY);
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(3000); connection.setReadTimeout(3000);
        connection.setRequestProperty("Cookie", cookie);
        try {
            if (connection.getResponseCode() != 200) throw new SecurityException("auth or projection unavailable");
            try (java.io.InputStream in = connection.getInputStream(); java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream()) {
                byte[] buf = new byte[4096]; int n;
                while ((n = in.read(buf)) != -1) { out.write(buf, 0, n); if (out.size() > 65536) throw new IllegalStateException(); }
                return new JSONObject(out.toString("UTF-8"));
            }
        } finally { connection.disconnect(); }
    }
    private void refreshReminders(Kind kind, boolean activate) { refreshReminders(kind, activate, false); }
    /** In the background for Termine and To-dos (what the device sync brought in rings while MyAI is closed) and for
     *  the briefing when „Alle anhalten“ changed (followPause). */
    private void refreshReminders(Kind kind, boolean activate, boolean background) {
        if (closed || (!foreground && !background) || port == 0) return;
        if (reminderBusy.contains(kind)) { if (activate) reminderMessage("Mitteilungen werden gerade aktualisiert. Bitte erneut versuchen."); return; }
        // Termine and To-dos are set also before Android allows notices: they ring once allowed (asked for below).
        if (kind != Kind.CALENDAR && !notificationsAllowed(kind)) {
            clearReminder(kind);
            if (activate) reminderMessage("Benachrichtigungen in den Android-Einstellungen erlauben.");
            return;
        }
        final int slot = kind.ordinal();
        final int generation = reminderGeneration[slot];
        final String cookie = CookieManager.getInstance().getCookie("http://127.0.0.1:" + port);
        if (cookie == null) { if (activate) reminderMessage("Bitte zuerst anmelden."); return; }
        reminderBusy.add(kind);
        new Thread(() -> {
            try {
                String username = loopbackJson("/api/auth/status", cookie).optString("username", "");
                if (username.isEmpty()) throw new SecurityException();
                String owner = ReminderAlarms.hash(username);
                String previousOwner = ReminderAlarms.owner(activity, kind);
                // The briefing needs its own yes; Termine and To-dos follow the switch on this phone.
                if (!activate && kind != Kind.CALENDAR && !owner.equals(previousOwner)) throw new SecurityException();
                String path = kind == Kind.CALENDAR
                    ? "/api/myai/assistant/reminders/upcoming?tz=" + URLEncoder.encode(TimeZone.getDefault().getID(), "UTF-8")
                    : BRIEFING_SCHEDULE + "/notifications";
                JSONObject projection = loopbackJson(path, cookie);
                JSONArray alarms = projection.getJSONArray("alarms"), recentAlarms = projection.getJSONArray("recent");
                if (alarms.length() > 64 || recentAlarms.length() > 64) throw new IllegalStateException();
                JSONArray next = new JSONArray(), recent = new JSONArray(); long now = System.currentTimeMillis();
                for (int i=0; i<alarms.length() + recentAlarms.length(); i++) {
                    boolean past = i >= alarms.length();
                    JSONObject alarm = past ? recentAlarms.getJSONObject(i - alarms.length()) : alarms.getJSONObject(i);
                    String open = alarm.optString("open", "");
                    // A reminder also brings its title and time for the notice after unlocking, and a floating
                    // time its wall time for a change of time zone; a briefing brings only id and instant.
                    String title = alarm.optString("title", ""), when = alarm.optString("when", ""), wall = alarm.optString("wall", "");
                    if (alarm.length() != (kind == Kind.CALENDAR ? 6 : 2) || (kind == Kind.CALENDAR && (!ReminderAlarms.validOpen(open)
                            || title.length() > 120 || !when.matches("|(?:1?[0-9]|2[0-3]):[0-5][0-9]")
                            || !wall.matches("|[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"))))
                        throw new IllegalStateException();
                    String id = alarm.getString("id"); long at = OffsetDateTime.parse(alarm.getString("at")).toInstant().toEpochMilli();
                    if (id.isEmpty() || id.length() > 2048 || at <= now - ReminderAlarms.GRACE || at > now + 31L*86400000L) continue;
                    JSONObject item = new JSONObject().put("key", ReminderAlarms.hash(id)).put("at", at);
                    if (kind == Kind.CALENDAR) item.put("open", open).put("title", title).put("when", when).put("wall", wall);
                    (past ? recent : next).put(item);
                }
                if (!username.equals(loopbackJson("/api/auth/status", cookie).optString("username", ""))) throw new SecurityException();
                handler.post(() -> {
                    reminderBusy.remove(kind);
                    briefingFollowUp(kind);
                    if (closed || (!foreground && !background) || generation != reminderGeneration[slot]) return;
                    if (kind == Kind.CALENDAR && !activate && ReminderAlarms.off(activity)) return;
                    String currentCookie = CookieManager.getInstance().getCookie("http://127.0.0.1:" + port);
                    if (!cookie.equals(currentCookie)) { clearReminder(kind); return; }
                    if (activate && kind == Kind.BRIEFING && next.length() == 0) {
                        reminderMessage("Speichere zuerst einen täglichen Briefing-Zeitplan.");
                        return;
                    }
                    ReminderAlarms.replace(activity, kind, owner, next, recent);
                    // A reminder is waiting but Android may not show it yet: ask once, in plain words.
                    if (kind == Kind.CALENDAR && next.length() > 0 && !notificationsAllowed(kind)) offerNotices();
                    if (activate) reminderMessage(kind == Kind.CALENDAR
                        ? "Erinnerungen eingeschaltet."
                        : "Android-Mitteilungen fürs Briefing aktiviert. Android kann sie verzögern.");
                });
            } catch (Exception e) {
                handler.post(() -> {
                    reminderBusy.remove(kind);
                    briefingFollowUp(kind);
                    if (closed || generation != reminderGeneration[slot]) return;
                    // In the background a locked or busy MyAI keeps the alarms; signing out clears them anyway.
                    if (e instanceof SecurityException && !background) clearReminder(kind);
                    if (activate) reminderMessage("Mitteilungen konnten nicht aktiviert werden. Bitte Anmeldung und Verbindung prüfen.");
                });
            }
        }).start();
    }
    // Hinweis aufs Handy ---------------------------------------------------------------------------------
    // While the process lives (also in the background, until Android stops it) the shell asks the local
    // server for new notices of the signed-in person, shows them and confirms them. Nothing leaves the phone.
    private boolean noticesAllowed() {
        android.app.NotificationManager manager =
            (android.app.NotificationManager)activity.getSystemService(Activity.NOTIFICATION_SERVICE);
        android.app.NotificationChannel channel = manager.getNotificationChannel(AutomationNotices.CHANNEL);
        return (Build.VERSION.SDK_INT < 33
                || activity.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
            && manager.areNotificationsEnabled()
            && (channel == null || channel.getImportance() != android.app.NotificationManager.IMPORTANCE_NONE);
    }
    private void noticeLoop() {
        handler.removeCallbacks(noticeTick);
        if (closed || port == 0) return;
        handler.postDelayed(noticeTick, NOTICE_SECONDS * 1000);
        // Erinnerungen: what the device sync brought in while MyAI is in the background gets its alarm, every few minutes.
        if (!foreground && !ReminderAlarms.off(activity) && System.currentTimeMillis() - reminderBackgroundAt > 5 * 60 * 1000L) {
            reminderBackgroundAt = System.currentTimeMillis();
            refreshReminders(Kind.CALENDAR, false, true);
        }
        if (noticeBusy) return;
        final String cookie = CookieManager.getInstance().getCookie("http://127.0.0.1:" + port);
        if (cookie == null) return;
        final int generation = noticeGeneration;
        noticeBusy = true;
        new Thread(() -> {
            JSONObject answer = null;
            try { answer = loopbackJson(NOTICES, cookie); } catch (Exception signedOutOrBusy) { }
            final JSONObject result = answer;
            handler.post(() -> {
                noticeBusy = false;
                if (closed || result == null || generation != noticeGeneration
                        || !cookie.equals(CookieManager.getInstance().getCookie("http://127.0.0.1:" + port))) return;
                followPause(result);
                showNotices(result, cookie);
                // Only after showing: it marks every known message, also the ones just shown.
                AwayNotices.update(activity, result.optJSONObject("away"));
            });
        }).start();
    }
    /** Paket P: „Alle anhalten“ came or went with the device sync: the briefing's alarms follow, as after the switch. */
    private void followPause(JSONObject answer) {
        if (!answer.has("paused")) return;
        boolean now = answer.optBoolean("paused", false);
        Boolean before = automationsPaused;
        automationsPaused = now;
        if (before == null || before == now || ReminderAlarms.owner(activity, Kind.BRIEFING).isEmpty()) return;
        reminderGeneration[Kind.BRIEFING.ordinal()]++;
        ReminderAlarms.drop(activity, Kind.BRIEFING);
        // A reading going on now is discarded (older generation): the alarms are set anew once it ends.
        if (reminderBusy.contains(Kind.BRIEFING)) briefingAgain = true;
        else refreshReminders(Kind.BRIEFING, false, true);
    }
    /** After a reading of alarms ends: the briefing's alarms dropped by followPause meanwhile are set anew. */
    private void briefingFollowUp(Kind kind) {
        if (kind != Kind.BRIEFING || !briefingAgain) return;
        briefingAgain = false;
        handler.post(() -> refreshReminders(Kind.BRIEFING, false, true));
    }
    /** Sign-out: nothing of the previous person stays, arrives late or opens later. */
    private void clearNotices() {
        noticeGeneration++;
        automationsPaused = null;
        briefingAgain = false;
        noticePlace = null;
        AutomationNotices.clear(activity);
        AwayNotices.clear(activity);
    }
    private void showNotices(JSONObject answer, String cookie) {
        String name = answer.optString("name", "");
        AutomationNotices.rememberName(activity, name);
        JSONArray notices = answer.optJSONArray("notices");
        if (notices == null || notices.length() > 10) return;
        if (!noticesAllowed()) {
            // Kept on the server until they are allowed (or too old): nothing is confirmed unseen.
            if (answer.optBoolean("wanted", false) || notices.length() > 0) offerNotices();
            return;
        }
        // Read in MyAI meanwhile (here or on the computer): taken back first.
        JSONArray withdrawn = new JSONArray();
        JSONArray back = answer.optJSONArray("withdraw");
        for (int i = 0; back != null && i < back.length() && i < 10; i++) {
            JSONObject item = back.optJSONObject(i);
            String id = item == null ? "" : item.optString("id", ""), group = item == null ? "" : item.optString("group", "");
            if (!id.matches("[0-9a-f]{32}") || !group.matches("[0-9a-f]{16}")) continue;
            AutomationNotices.withdraw(activity, group);
            withdrawn.put(id);
        }
        JSONArray shown = new JSONArray();
        for (int i = notices.length() - 1; i >= 0; i--) {  // oldest first: the newest of a chat stays
            JSONObject notice = notices.optJSONObject(i);
            if (notice == null) continue;
            String id = notice.optString("id", ""), group = notice.optString("group", "");
            String text = notice.optString("text", ""), place = notice.optString("open", "");
            if (!id.matches("[0-9a-f]{32}") || !group.matches("[0-9a-f]{16}") || text.isEmpty() || text.length() > 300
                    || (!place.isEmpty() && !AutomationNotices.validPlace(place))) continue;
            // Shown before but not confirmed (the confirmation got lost): confirmed again, not shown again.
            if (!AutomationNotices.wasShown(activity, id)) {
                boolean rang = AwayNotices.replaced(activity, notice.optString("source", ""));
                AutomationNotices.show(activity, group, text, place, id, rang);
            }
            shown.put(id);
        }
        if (shown.length() == 0 && withdrawn.length() == 0) return;
        final byte[] body;
        try {
            body = new JSONObject().put("ids", shown).put("withdrawn", withdrawn).toString().getBytes(StandardCharsets.UTF_8);
        }
        catch (Exception ignored) { return; }
        new Thread(() -> {
            HttpURLConnection c = null;
            try {
                c = calendarConnection(NOTICES + "/delivered", cookie);
                c.setRequestProperty("Content-Type", "application/json");
                c.setFixedLengthStreamingMode(body.length);
                try (OutputStream out = c.getOutputStream()) { out.write(body); }
                c.getResponseCode();
            } catch (Exception again) {
                // Shown with the same tag next time: replaced, not doubled.
            } finally { if (c != null) c.disconnect(); }
        }).start();
    }
    /** The first time MyAI has something to tell (a reminder, or an automation here may speak up): a plain question first. */
    private void offerNotices() {
        if (Build.VERSION.SDK_INT < 33 || closed || !foreground || !resumed || noticeAsking || reminderPermission != null
                || permissionInFlight || headsetPermissionInFlight || !currentPageAllowed()) return;
        android.content.SharedPreferences prefs = activity.getSharedPreferences("myai_notices", Activity.MODE_PRIVATE);
        if (prefs.getBoolean("offered", false)) return;
        prefs.edit().putBoolean("offered", true).apply();
        noticeAsking = true;
        String name = AutomationNotices.name(activity);
        new AlertDialog.Builder(activity)
            .setTitle("Mitteilungen aufs Handy?")
            .setMessage(name + " erinnert dich an Termine und To-dos und meldet sich, wenn eine Automation fertig ist "
                + "oder auf deine Erlaubnis wartet. "
                + "Auf dem Sperrbildschirm steht nur „" + AutomationNotices.publicText(activity) + "“\n\n"
                + "Gleich fragt Android, ob du Mitteilungen erlaubst.")
            .setPositiveButton("Weiter", (dialog, which) -> { noticeAsking = false; askNotices(false); })
            .setNegativeButton("Nicht jetzt", (dialog, which) -> {
                noticeAsking = false;
                Toast.makeText(activity, "Du kannst Mitteilungen später unter Einstellungen → Benachrichtigungen erlauben.",
                        Toast.LENGTH_LONG).show();
            })
            .setOnCancelListener(dialog -> noticeAsking = false)
            .show();
    }
    private void askNotices(boolean fromSettings) {
        if (closed || noticeAsking || Build.VERSION.SDK_INT < 33) return;
        noticeAsking = true;
        noticeFromSettings = fromSettings;
        noticeAskedAt = System.currentTimeMillis();
        activity.requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, NOTICE_REQUEST);
    }
    private void openNoticeSettings(boolean channelOnly) {
        AutomationNotices.channel(activity);
        Intent settings = channelOnly
            ? new Intent(Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_CHANNEL_ID, AutomationNotices.CHANNEL)
            : new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS);
        settings.putExtra(Settings.EXTRA_APP_PACKAGE, activity.getPackageName());
        try { activity.startActivity(settings); }
        catch (ActivityNotFoundException ignored) {
            Toast.makeText(activity, "Bitte in den Android-Einstellungen bei MyAI die Mitteilungen einschalten.",
                    Toast.LENGTH_LONG).show();
        }
    }
    /** „Foto aufnehmen“: the camera app writes one photo into MyAI's private cache (CameraPhotos). */
    private boolean takePhoto() {
        ValueCallback<Uri[]> callback = files;
        Uri output;
        try {
            output = CameraPhotos.newPhoto(activity);
        } catch (java.io.IOException noRoom) {
            files = null;
            callback.onReceiveValue(null);
            Toast.makeText(activity, "Für das Foto ist gerade kein Platz.", Toast.LENGTH_LONG).show();
            return true;
        }
        // No camera permission: MyAI does not declare it, so the camera app takes the photo itself.
        Intent capture = new Intent(android.provider.MediaStore.ACTION_IMAGE_CAPTURE)
                .putExtra(android.provider.MediaStore.EXTRA_OUTPUT, output)
                .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION);
        capture.setClipData(ClipData.newRawUri("", output));
        cameraPhoto = output;
        try {
            activity.startActivityForResult(capture, CAMERA_REQUEST);
        } catch (ActivityNotFoundException | SecurityException noCamera) {
            cameraPhoto = null;
            CameraPhotos.clear(activity);
            files = null;
            callback.onReceiveValue(null);
            Toast.makeText(activity, "Keine Kamera-App gefunden.", Toast.LENGTH_SHORT).show();
        }
        return true;
    }

    /** What another app shared opens in a new chat once the signed-in app shows; before that it waits. */
    private void deliverShare() {
        if (shareToken == null || closed || view == null || port == 0 || !currentPageAllowed()
                || !"/".equals(Uri.parse(view.getUrl()).getPath())) return;
        final String token = shareToken;
        org.json.JSONObject share;
        try {
            share = ShareIntake.describe(token);
        } catch (org.json.JSONException unexpected) {
            share = null;
        }
        if (share == null) { shareToken = null; return; }
        final WebView current = view;
        final int page = pageGeneration;
        // Only the page shown now may fetch this share's files (shared()).
        deliveredShare = token;
        // Names and text are JSON written here, so they reach the page as data, never as code.
        current.evaluateJavascript("(function(){return typeof window.__myaiReceiveShare==='function'"
                + "&&window.__myaiReceiveShare(" + share + ")===true;})()", result -> {
            if (closed || view != current || page != pageGeneration || !token.equals(shareToken)) return;
            if ("true".equals(result)) { shareToken = null; shareTries = 0; return; }
            // The chat is still loading: try again for a minute; the share itself lasts ten.
            if (++shareTries > 60) { shareToken = null; shareTries = 0; return; }
            handler.postDelayed(this::deliverShare, 1000);
        });
    }

    /** One file of the delivered share, once, to MyAI's own page; anything else finds nothing. */
    /**
     * „Herunterladen“ (N1 b): the page's request for the files it just left with MyAI. Answered here at
     * once, so the page stays as it is (no navigation: reading aloud and the voice mode go on); the files
     * are taken on the UI thread's terms.
     */
    private WebResourceResponse downloadRequest(WebResourceRequest r) {
        Uri url = r.getUrl();
        String path = url.getEncodedPath();
        String referer = r.getRequestHeaders() == null ? null : r.getRequestHeaders().get("Referer");
        Uri from = referer == null ? null : Uri.parse(referer);
        java.util.Map<String, String> headers = new java.util.HashMap<>();
        headers.put("Cache-Control", "no-store");
        boolean asked = "GET".equals(r.getMethod()) && !r.isForMainFrame() && path != null && path.matches(AppDownloads.PATH)
                && url.getQuery() == null && url.getFragment() == null
                && (from == null || (allowed(from) && "/".equals(from.getPath())));
        if (asked) handler.post(() -> takeDownloads(path));
        return new WebResourceResponse("text/plain", "UTF-8", asked ? 202 : 404, asked ? "Accepted" : "Not Found",
                headers, new ByteArrayInputStream(new byte[0]));
    }

    /** „Alle Dateien speichern“ (Ablage F): asked like „Herunterladen“, answered at once, taken on the UI thread. */
    private WebResourceResponse saveAllRequest(WebResourceRequest r) {
        Uri url = r.getUrl();
        String path = url.getEncodedPath();
        String referer = r.getRequestHeaders() == null ? null : r.getRequestHeaders().get("Referer");
        Uri from = referer == null ? null : Uri.parse(referer);
        java.util.Map<String, String> headers = new java.util.HashMap<>();
        headers.put("Cache-Control", "no-store");
        boolean asked = "GET".equals(r.getMethod()) && !r.isForMainFrame() && path != null && path.matches(AppDownloads.ALL_PATH)
                && url.getQuery() == null && url.getFragment() == null
                && (from == null || (allowed(from) && "/".equals(from.getPath())));
        if (asked) handler.post(() -> takeAll(path));
        return new WebResourceResponse("text/plain", "UTF-8", asked ? 202 : 404, asked ? "Accepted" : "Not Found",
                headers, new ByteArrayInputStream(new byte[0]));
    }

    /** UI thread: only MyAI's own page in front, and only shortly after the person touched it. */
    private void takeAll(String path) {
        if (closed) return;
        long since = android.os.SystemClock.uptimeMillis() - lastTouch;
        if (!foreground || !currentPageAllowed()) { saveMessage("Zum Speichern MyAI bitte offen lassen und noch einmal tippen."); return; }
        if (lastTouch == 0 || since > DOWNLOAD_AFTER_TOUCH_MS) {
            saveMessage("Zum Speichern bitte noch einmal auf „Alle Dateien speichern“ tippen.");
            return;
        }
        String cookie = CookieManager.getInstance().getCookie("http://127.0.0.1:" + port);
        if (cookie == null) { saveMessage("Bitte zuerst anmelden."); return; }
        downloads.startAll(path, cookie);
    }

    /** UI thread: only MyAI's own page in front, and only shortly after the person touched it. */
    private void takeDownloads(String path) {
        if (closed) return;
        int files = path.substring(AppDownloads.PREFIX.length()).split("\\.").length;
        long since = android.os.SystemClock.uptimeMillis() - lastTouch;
        if (!foreground || !currentPageAllowed()) { saveMessage("Zum Herunterladen MyAI bitte offen lassen und noch einmal tippen."); return; }
        if (lastTouch == 0 || since > DOWNLOAD_AFTER_TOUCH_MS || touchFiles + files > DOWNLOADS_PER_TOUCH) {
            saveMessage("Zum Herunterladen bitte noch einmal auf „Herunterladen“ tippen.");
            return;
        }
        String cookie = CookieManager.getInstance().getCookie("http://127.0.0.1:" + port);
        if (cookie == null) { saveMessage("Bitte zuerst anmelden."); return; }
        touchFiles += files;
        downloads.start(path, cookie);
    }

    private WebResourceResponse shared(WebResourceRequest r) {
        Uri url = r.getUrl();
        String token = deliveredShare;
        String path = url.getEncodedPath();
        String referer = r.getRequestHeaders() == null ? null : r.getRequestHeaders().get("Referer");
        Uri from = referer == null ? null : Uri.parse(referer);
        java.util.Map<String, String> headers = new java.util.HashMap<>();
        headers.put("Cache-Control", "no-store");
        headers.put("X-Content-Type-Options", "nosniff");
        WebResourceResponse missing = new WebResourceResponse("text/plain", "UTF-8", 404, "Not Found", headers,
                new ByteArrayInputStream(new byte[0]));
        if (!"GET".equals(r.getMethod()) || r.isForMainFrame() || path == null || !path.matches(SHARED_PATH)
                || url.getQuery() != null || url.getFragment() != null || token == null
                || !token.equals(url.getPathSegments().get(3))
                || (from != null && (!allowed(from) || !"/".equals(from.getPath())))) return missing;
        String[] type = {null};
        byte[] data = ShareIntake.take(activity, token, Integer.parseInt(url.getPathSegments().get(4)), type);
        if (data == null || type[0] == null) return missing;
        return new WebResourceResponse(type[0], null, 200, "OK", headers, new ByteArrayInputStream(data));
    }

    /** A tapped notice opens its place once the signed-in app shows; before that it waits (unlock, sign-in). */
    private void openNoticePlace() {
        if (noticePlace == null || closed || view == null || port == 0 || !currentPageAllowed()
                || !AutomationNotices.validPlace(noticePlace)
                || !"/".equals(Uri.parse(view.getUrl()).getPath())) return;
        final String place = noticePlace;
        final WebView current = view;
        final int page = pageGeneration;
        noticePlace = null;
        // Open in the running page, so a draft and a running answer stay; the place is checked, so it is safe text.
        current.evaluateJavascript("(function(){return typeof window.__myaiOpenPlace==='function'"
                + "&&window.__myaiOpenPlace('" + place + "')===true;})()", result -> {
            if (closed || view != current || page != pageGeneration || "true".equals(result)) return;
            current.loadUrl("http://127.0.0.1:" + port + "/?myai_open=" + place);
        });
    }
    void onPause() {
        resumed = false;
        handler.removeCallbacks(barTick);
        notifyForeground();
        if (view != null) view.onPause();
    }
    void onResume() {
        resumed = true;
        if (view != null) view.onResume();
        AwayNotices.opened(activity);
        notifyForeground();
        barColour();
        if (googlePending != null) finishGoogle();
        if (microsoftPending != null) {
            String pending = microsoftPending;
            microsoftPending = null;
            finishMicrosoft(pending);
        }
    }
    void destroy() {
        closed = true;
        downloads.close();
        clearMicrosoft();
        clearGoogle();
        backPending = false;
        ++pageGeneration;
        ++saveGeneration;
        saveUrl = null; saveCookie = null;
        handler.removeCallbacksAndMessages(null);
        cancelAudioRequest();
        if (files != null) { files.onReceiveValue(null); files = null; }
        deliveredShare = null;
        if (view != null) { view.stopLoading(); view.destroy(); view = null; }
    }
    void showUnavailable(String message) {
        handler.removeCallbacksAndMessages(null);
        cancelAudioRequest();
        showMessage(message, true, null);
    }
    private void showMessage(String message, boolean canClose, Runnable reopen) {
        LinearLayout content = new LinearLayout(activity);
        content.setOrientation(LinearLayout.VERTICAL);
        int padding = (int) (24 * activity.getResources().getDisplayMetrics().density);
        content.setPadding(padding, padding, padding, padding);
        TextView text = new TextView(activity);
        text.setText(message);
        text.setTextSize(18);
        content.addView(text);
        if (reopen != null) {
            Button reload = new Button(activity);
            reload.setText("Oberfläche neu laden");
            reload.setOnClickListener(v -> {
                reload.setEnabled(false);
                reopen.run();
            });
            content.addView(reload);
        }
        if (canClose) {
            Button close = new Button(activity);
            close.setText("App schließen");
            close.setOnClickListener(v -> activity.finish());
            content.addView(close);
        }
        activity.setContentView(content);
    }
}
