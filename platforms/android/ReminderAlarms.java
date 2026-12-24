package org.kivy.android;

import android.app.AlarmManager;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.time.ZoneId;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * Erinnerungen (O1): Termine and To-dos ring through these alarms also while MyAI is closed and after a
 * restart of the phone; they are on unless the person switched them off on this phone.
 * The app's private storage keeps a hash of each occurrence, its UTC instant, where a tap opens and, for the
 * notice after unlocking, its title and time; the lock screen shows only the neutral version.
 */
final class ReminderAlarms {
    enum Kind {
        CALENDAR("calendar", "myai_calendar_alarms", "org.myai.CALENDAR_ALARM", "calendar_reminders",
                "Erinnerungen", "Erinnerung an einen Termin. Tippe, um ihn in MyAI zu sehen."),
        BRIEFING("briefing", "myai_briefing_alarms", "org.myai.BRIEFING_ALARM", "briefing_reminders",
                "Morgenbriefing", "Zeit für dein Morgenbriefing. Tippe, um es zu öffnen.");

        final String host, prefs, action, channel, title, message;
        Kind(String host, String prefs, String action, String channel, String title, String message) {
            this.host = host; this.prefs = prefs; this.action = action;
            this.channel = channel; this.title = title; this.message = message;
        }
    }
    static final String TODO_MESSAGE = "Erinnerung an ein To-do. Tippe, um es in MyAI zu sehen.";
    /** Missed while the phone was off or asleep: still shown up to half an hour late, the same limit as on the PC. */
    static final long GRACE = 30L * 60 * 1000;
    /** After unlocking: „Zahnarzt um 14:00“ or „To-do: Steuer abgeben um 9:00“; without a title the fixed text. */
    static String text(Context c, JSONObject alarm) {
        boolean todo = "tasks".equals(alarm.optString("open"));
        String title = alarm.optString("title", "").replaceAll("\\s+", " ").trim();
        if (title.length() > 120) title = title.substring(0, 120);
        String when = alarm.optString("when", "");
        if (title.isEmpty()) return (todo ? TODO_MESSAGE : Kind.CALENDAR.message).replace("MyAI", AutomationNotices.name(c));
        return (todo ? "To-do: " : "") + title + (when.isEmpty() ? "" : " um " + when);
    }
    private static final String CHOICE = "myai_reminder_choice";
    private static SharedPreferences prefs(Context c, Kind kind) {
        return c.getSharedPreferences(kind.prefs, Context.MODE_PRIVATE);
    }
    /** The switch „Erinnerungen“ on this phone; signing out keeps it. */
    static boolean off(Context c) { return c.getSharedPreferences(CHOICE, Context.MODE_PRIVATE).getBoolean("off", false); }
    static void choose(Context c, boolean on) {
        c.getSharedPreferences(CHOICE, Context.MODE_PRIVATE).edit().putBoolean("off", !on).commit();
    }
    static boolean validOpen(String open) { return "calendar".equals(open) || "tasks".equals(open); }
    static String hash(String input) throws Exception {
        byte[] bytes = MessageDigest.getInstance("SHA-256").digest(input.getBytes("UTF-8"));
        StringBuilder out = new StringBuilder();
        for (byte b : bytes) out.append(String.format(java.util.Locale.ROOT, "%02x", b & 255));
        return out.toString();
    }
    private static PendingIntent intent(Context c, Kind kind, String token, long at) {
        Intent i = new Intent(c, ReminderReceiver.class).setAction(kind.action)
            .setData(Uri.parse("myai-alarm://" + kind.host + "/" + token + "/" + at));
        return PendingIntent.getBroadcast(c, 0, i, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }
    private static void cancelList(Context c, Kind kind, JSONArray list) {
        AlarmManager manager = (AlarmManager)c.getSystemService(Context.ALARM_SERVICE);
        for (int i=0; i<list.length(); i++) {
            JSONObject item = list.optJSONObject(i);
            if (item != null) manager.cancel(intent(c, kind, item.optString("key"), item.optLong("at")));
        }
    }
    static synchronized void clear(Context c, Kind kind) {
        drop(c, kind);
        prefs(c, kind).edit().clear().commit();
    }
    static synchronized void drop(Context c, Kind kind) {
        cancelList(c, kind, list(c, kind));
        prefs(c, kind).edit().remove("alarms").commit();
        NotificationManager manager = (NotificationManager)c.getSystemService(Context.NOTIFICATION_SERVICE);
        for (android.service.notification.StatusBarNotification shown : manager.getActiveNotifications()) {
            String tag = shown.getTag();
            if (tag != null && (tag.startsWith(kind.host + ":")
                    || (kind == Kind.CALENDAR && tag.matches("[0-9a-f]{64}")))) manager.cancel(tag, shown.getId());
        }
    }
    static JSONArray list(Context c, Kind kind) {
        try { return new JSONArray(prefs(c, kind).getString("alarms", "[]")); }
        catch (Exception ignored) { return new JSONArray(); }
    }
    static String owner(Context c, Kind kind) { return prefs(c, kind).getString("owner", ""); }
    private static boolean contains(JSONArray items, JSONObject needle) {
        for (int i=0; i<items.length(); i++) {
            JSONObject item = items.optJSONObject(i);
            if (item != null && item.optString("key").equals(needle.optString("key"))
                    && item.optLong("at") == needle.optLong("at")) return true;
        }
        return false;
    }
    static synchronized void replace(Context c, Kind kind, String owner, JSONArray future, JSONArray recent) {
        if (!owner.equals(owner(c, kind))) clear(c, kind);
        JSONArray old = list(c, kind), next = new JSONArray(), removed = new JSONArray(), added = new JSONArray();
        long now = System.currentTimeMillis();
        // An alarm that fired while the projection was in flight must not be re-added.
        for (int i=0; i<future.length(); i++) {
            JSONObject item = future.optJSONObject(i);
            if (item != null && (item.optLong("at") > now || contains(old, item))) next.put(item);
        }
        // An inexact Android alarm can still be pending after its due instant.
        // Keep it only while the server still confirms it, without resetting its timer.
        for (int i=0; i<old.length(); i++) {
            JSONObject item = old.optJSONObject(i);
            if (item != null && item.optLong("at") <= now && item.optLong("at") > now - GRACE && contains(recent, item) && !contains(next, item)) next.put(item);
        }
        for (int i=0; i<old.length(); i++) { JSONObject item = old.optJSONObject(i); if (item != null && !contains(next, item)) removed.put(item); }
        for (int i=0; i<next.length(); i++) { JSONObject item = next.optJSONObject(i); if (item != null && !contains(old, item)) added.put(item); }
        cancelList(c, kind, removed);
        if (!prefs(c, kind).edit().putString("owner", owner).putString("alarms", next.toString()).commit()) {
            clear(c, kind); return;
        }
        schedule(c, kind, added);
    }
    /** On time: exact where Android allows it (USE_EXACT_ALARM, no question to the person), else as close as Android lets. */
    static synchronized void schedule(Context c, Kind kind, JSONArray list) {
        AlarmManager manager = (AlarmManager)c.getSystemService(Context.ALARM_SERVICE);
        long now = System.currentTimeMillis();
        boolean exact = Build.VERSION.SDK_INT < 31 || manager.canScheduleExactAlarms();
        for (int i=0; i<list.length(); i++) {
            JSONObject item = list.optJSONObject(i);
            if (item == null) continue;
            String key = item.optString("key"); long at = item.optLong("at");
            if (!key.matches("[0-9a-f]{64}") || at <= now - GRACE) continue;
            PendingIntent alarm = intent(c, kind, key, at);
            try {
                if (exact) manager.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, Math.max(now, at), alarm);
                else manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, Math.max(now, at), alarm);
            } catch (SecurityException withdrawn) {
                exact = false;
                manager.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, Math.max(now, at), alarm);
            }
        }
    }
    /**
     * The phone moved to another time zone: a floating time (with its wall time) rings at the same clock time there,
     * like in the calendar; a time with a fixed zone keeps its instant. Also while MyAI stays closed.
     */
    static synchronized void rezone(Context c) {
        AlarmManager manager = (AlarmManager)c.getSystemService(Context.ALARM_SERVICE);
        JSONArray old = list(c, Kind.CALENDAR), moved = new JSONArray();
        ZoneId zone = ZoneId.systemDefault();
        for (int i=0; i<old.length(); i++) {
            JSONObject item = old.optJSONObject(i);
            if (item == null) continue;
            String wall = item.optString("wall", "");
            try {
                if (!wall.isEmpty()) {
                    long at = LocalDateTime.parse(wall).atZone(zone).toInstant().toEpochMilli();
                    if (at != item.optLong("at")) {
                        manager.cancel(intent(c, Kind.CALENDAR, item.optString("key"), item.optLong("at")));
                        item.put("at", at);
                    }
                }
                moved.put(item);
            } catch (Exception ignored) { moved.put(item); }
        }
        if (prefs(c, Kind.CALENDAR).edit().putString("alarms", moved.toString()).commit()) schedule(c, Kind.CALENDAR, moved);
    }
    /** The alarm that rang, taken off the list; null if it is no longer wanted. */
    static synchronized JSONObject consume(Context c, Kind kind, String key, long at) {
        JSONArray old = list(c, kind), kept = new JSONArray(); JSONObject found = null;
        for (int i=0; i<old.length(); i++) {
            JSONObject item = old.optJSONObject(i);
            if (item == null) continue;
            if (key.equals(item.optString("key")) && at == item.optLong("at")) { if (found == null) found = item; }
            else kept.put(item);
        }
        if (found == null || !prefs(c, kind).edit().putString("alarms", kept.toString()).commit()) return null;
        return found;
    }
    static void channel(Context c, Kind kind) {
        NotificationManager n = (NotificationManager)c.getSystemService(Context.NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= 26) n.createNotificationChannel(new NotificationChannel(kind.channel, kind.title, NotificationManager.IMPORTANCE_DEFAULT));
    }
}
