package org.kivy.android;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import org.json.JSONObject;

public final class ReminderReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context c, Intent intent) {
        String action = intent.getAction();
        // After a restart of the phone or an update of MyAI the saved alarms ring again, also while MyAI stays closed.
        if (Intent.ACTION_BOOT_COMPLETED.equals(action) || Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            for (ReminderAlarms.Kind candidate : ReminderAlarms.Kind.values())
                ReminderAlarms.schedule(c, candidate, ReminderAlarms.list(c, candidate));
            AwayNotices.schedule(c);
            return;
        }
        // Another time zone: floating times move to the same clock time there (the next start of MyAI confirms them).
        if (Intent.ACTION_TIMEZONE_CHANGED.equals(action)) { ReminderAlarms.rezone(c); return; }
        // „Auch unterwegs melden“: one short look at the server, off the main thread.
        if (AwayNotices.ACTION.equals(action)) {
            PendingResult pending = goAsync();
            Context app = c.getApplicationContext();
            new Thread(() -> {
                try { AwayNotices.ring(app); } finally { pending.finish(); }
            }).start();
            return;
        }
        ReminderAlarms.Kind kind = null;
        for (ReminderAlarms.Kind candidate : ReminderAlarms.Kind.values()) if (candidate.action.equals(action)) kind = candidate;
        if (kind == null) return;
        Uri uri = intent.getData();
        if (uri == null || !"myai-alarm".equals(uri.getScheme()) || !kind.host.equals(uri.getHost()) || uri.getPathSegments().size() != 2) return;
        String key = uri.getPathSegments().get(0); long at;
        try { at = Long.parseLong(uri.getPathSegments().get(1)); } catch (NumberFormatException ignored) { return; }
        long age = System.currentTimeMillis() - at;
        if (!key.matches("[0-9a-f]{64}") || age < 0) return;
        JSONObject alarm = ReminderAlarms.consume(c, kind, key, at);
        if (alarm == null || age > ReminderAlarms.GRACE) return;
        if (Build.VERSION.SDK_INT >= 33 && c.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) return;
        ReminderAlarms.channel(c, kind);
        // The briefing opens itself; a reminder opens the calendar or the to-dos. The lock screen shows only the
        // public version („… hat etwas für dich“); after unlocking a reminder names its title and time.
        String open = kind == ReminderAlarms.Kind.BRIEFING ? "briefing" : alarm.optString("open", "");
        if (!"briefing".equals(open) && !ReminderAlarms.validOpen(open)) open = null;
        String text = kind == ReminderAlarms.Kind.BRIEFING
            ? kind.message.replace("MyAI", AutomationNotices.name(c)) : ReminderAlarms.text(c, alarm);
        String tag = kind.host + ":" + key;
        Notification notice = AutomationNotices.build(c, kind.channel, text, AutomationNotices.tap(c, open, tag.hashCode()));
        ((NotificationManager)c.getSystemService(Context.NOTIFICATION_SERVICE)).notify(tag, 0, notice);
    }
}
