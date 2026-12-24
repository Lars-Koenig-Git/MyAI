package org.kivy.android;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;

/**
 * Hinweis aufs Handy: Android notices for automations and the briefing.
 * The text names the automation, never what it found; the lock screen shows only the public version.
 * Tapping opens MyAI at the place the server named (a chat, a document, the briefing, the calendar or the to-dos).
 */
final class AutomationNotices {
    static final String CHANNEL = "automation_notices";
    static final String TAG_PREFIX = "automation:";
    private static final String OPEN_ACTION = "org.myai.OPEN_NOTICE";
    private static final String EXTRA_PLACE = "org.myai.notice.place";
    private static final String EXTRA_KEY = "org.myai.notice.key";
    private static final String PREFS = "myai_notices";
    private static final String DEFAULT_NAME = "MyAI";

    private AutomationNotices() { }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static boolean validPlace(String place) {
        return place != null && place.matches("(?:chat|document)-[A-Za-z0-9_-]{1,100}|briefing|calendar|tasks");
    }

    static boolean validName(String name) {
        return name != null && name.matches("[\\p{L}\\p{N} -]{1,40}") && !name.trim().isEmpty();
    }

    /** U4: the chosen name, as last seen from the unlocked server; the alarms use it while MyAI is closed. */
    static String name(Context c) {
        String name = prefs(c).getString("name", DEFAULT_NAME);
        return validName(name) ? name : DEFAULT_NAME;
    }

    static void rememberName(Context c, String name) {
        if (validName(name) && !name.equals(name(c))) prefs(c).edit().putString("name", name).apply();
    }

    static String publicText(Context c) { return name(c) + " hat etwas für dich."; }

    /** A secret of this installation: only MyAI's own notices open a place in MyAI, not another app's intent. */
    private static synchronized String key(Context c) {
        String key = prefs(c).getString("open_key", "");
        if (key.matches("[0-9a-f]{64}")) return key;
        byte[] bytes = new byte[32];
        new SecureRandom().nextBytes(bytes);
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(String.format(java.util.Locale.ROOT, "%02x", b & 255));
        key = out.toString();
        prefs(c).edit().putString("open_key", key).commit();
        return key;
    }

    /** The place a notice tap names, or null for every other intent. The intent no longer carries it afterwards. */
    static String place(Context c, Intent intent) {
        if (intent == null || !OPEN_ACTION.equals(intent.getAction())) return null;
        String place = intent.getStringExtra(EXTRA_PLACE), given = intent.getStringExtra(EXTRA_KEY);
        intent.removeExtra(EXTRA_PLACE);
        intent.removeExtra(EXTRA_KEY);
        intent.setAction(null);
        if (!validPlace(place) || given == null || !MessageDigest.isEqual(
                given.getBytes(StandardCharsets.US_ASCII), key(c).getBytes(StandardCharsets.US_ASCII))) return null;
        return place;
    }

    static boolean isOpenIntent(Intent intent) {
        return intent != null && OPEN_ACTION.equals(intent.getAction());
    }

    static PendingIntent tap(Context c, String place, int code) {
        Intent launch = c.getPackageManager().getLaunchIntentForPackage(c.getPackageName());
        if (launch == null || launch.getComponent() == null) return null;
        Intent open = new Intent(OPEN_ACTION).setComponent(new ComponentName(c, launch.getComponent().getClassName()))
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        if (validPlace(place)) open.putExtra(EXTRA_PLACE, place).putExtra(EXTRA_KEY, key(c));
        else open = launch;
        return PendingIntent.getActivity(c, code, open, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    static void channel(Context c) {
        NotificationChannel channel = new NotificationChannel(CHANNEL, "Automationen", NotificationManager.IMPORTANCE_DEFAULT);
        channel.setDescription("Ergebnisse von Automationen und Fragen, die auf deine Erlaubnis warten.");
        channel.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
        ((NotificationManager)c.getSystemService(Context.NOTIFICATION_SERVICE)).createNotificationChannel(channel);
    }

    /** One notice: full text only when unlocked; the lock screen reads „<Name> hat etwas für dich.“ */
    static Notification build(Context c, String channel, String text, PendingIntent tap) {
        return build(c, channel, text, tap, false);
    }

    /** silent: the phone rang for it already (AwayNotices); a child of a group that only its summary may sound. */
    private static Notification build(Context c, String channel, String text, PendingIntent tap, boolean silent) {
        String name = name(c);
        Notification shown = new Notification.Builder(c, channel)
            .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle(name).setContentText(publicText(c))
            .build();
        Notification.Builder b = new Notification.Builder(c, channel)
            .setSmallIcon(android.R.drawable.ic_dialog_info).setContentTitle(name).setContentText(text)
            .setStyle(new Notification.BigTextStyle().bigText(text))
            .setVisibility(Notification.VISIBILITY_PRIVATE).setPublicVersion(shown)
            .setOnlyAlertOnce(true).setAutoCancel(true);
        if (tap != null) b.setContentIntent(tap);
        if (silent) b.setGroup("myai-heard").setGroupAlertBehavior(Notification.GROUP_ALERT_SUMMARY);
        return b.build();
    }

    /** Posts or replaces the notice of one automation chat (group = tag) and remembers that it was shown. */
    static void show(Context c, String group, String text, String place, String id, boolean silent) {
        channel(c);
        String tag = TAG_PREFIX + group;
        ((NotificationManager)c.getSystemService(Context.NOTIFICATION_SERVICE))
            .notify(tag, 0, build(c, CHANNEL, text, tap(c, place, tag.hashCode()), silent));
        remember(c, id);
    }

    /** Read in MyAI meanwhile: the notice of that automation chat goes. */
    static void withdraw(Context c, String group) {
        ((NotificationManager)c.getSystemService(Context.NOTIFICATION_SERVICE)).cancel(TAG_PREFIX + group, 0);
    }

    private static final int SHOWN_KEPT = 64;

    static synchronized boolean wasShown(Context c, String id) {
        return ("," + prefs(c).getString("shown", "") + ",").contains("," + id + ",");
    }

    private static synchronized void remember(Context c, String id) {
        if (!id.matches("[0-9a-f]{32}") || wasShown(c, id)) return;
        java.util.ArrayList<String> ids = new java.util.ArrayList<>();
        for (String old : prefs(c).getString("shown", "").split(",")) if (old.matches("[0-9a-f]{32}")) ids.add(old);
        ids.add(id);
        while (ids.size() > SHOWN_KEPT) ids.remove(0);
        prefs(c).edit().putString("shown", String.join(",", ids)).apply();
    }

    /** After signing out: nothing of the previous person stays in the notification shade. */
    static void clear(Context c) {
        prefs(c).edit().remove("shown").apply();
        NotificationManager manager = (NotificationManager)c.getSystemService(Context.NOTIFICATION_SERVICE);
        for (android.service.notification.StatusBarNotification shown : manager.getActiveNotifications()) {
            String tag = shown.getTag();
            if (tag != null && tag.startsWith(TAG_PREFIX)) manager.cancel(tag, shown.getId());
        }
    }
}
