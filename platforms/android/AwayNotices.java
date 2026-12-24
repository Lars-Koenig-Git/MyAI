package org.kivy.android;

import android.Manifest;
import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.SystemClock;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.time.LocalTime;
import java.util.ArrayList;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import org.json.JSONArray;
import org.json.JSONObject;

/**
 * „Auch unterwegs melden“: about every quarter of an hour an alarm asks the ntfy server of each channel whether there
 * is something, also while MyAI is closed. No service stays running. A genuine signal shows „<Name> hat etwas für
 * dich.“ and nothing else; when the exact notice comes with the device sync, it takes that one's place silently.
 * The channels lie encrypted by an Android keystore key in private storage (no backup, shell_data_extraction.xml).
 * Nothing here is written to any log.
 */
final class AwayNotices {
    static final String ACTION = "org.myai.AWAY_ALARM";
    private static final String TAG = "away";
    private static final String PREFS = "myai_away";
    private static final String KEY_ALIAS = "myai_away";
    private static final long INTERVAL = AlarmManager.INTERVAL_FIFTEEN_MINUTES;
    /** Both calls of one alarm end before Android stops the receiver. */
    private static final int TIMEOUT = 3500;
    private static final long SHOWN_FOR = 12L * 60 * 60 * 1000;
    private static boolean armed;

    private AwayNotices() { }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    // Storage --------------------------------------------------------------------

    private static SecretKey storageKey() throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (store.containsAlias(KEY_ALIAS)) return (SecretKey) store.getKey(KEY_ALIAS, null);
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build());
        return generator.generateKey();
    }

    private static String seal(String plain) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, storageKey());
        byte[] sealed = cipher.doFinal(plain.getBytes(StandardCharsets.UTF_8));
        return Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP) + ":" + Base64.encodeToString(sealed, Base64.NO_WRAP);
    }

    private static JSONObject stored(Context c) {
        try {
            String[] parts = prefs(c).getString("channels", "").split(":");
            if (parts.length != 2) return null;
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, storageKey(), new GCMParameterSpec(128, Base64.decode(parts[0], Base64.NO_WRAP)));
            return new JSONObject(new String(cipher.doFinal(Base64.decode(parts[1], Base64.NO_WRAP)), StandardCharsets.UTF_8));
        } catch (Exception unreadable) { return null; }
    }

    private static AwayState state(Context c) {
        SharedPreferences p = prefs(c);
        return new AwayState(p.getString("heard", ""), p.getString("rang", ""), p.getString("open", ""));
    }

    /** Writes only what changed. */
    private static void keep(Context c, AwayState state) {
        SharedPreferences p = prefs(c);
        SharedPreferences.Editor edit = p.edit();
        boolean changed = false;
        String[] names = {"heard", "rang", "open"};
        String[] values = {AwayState.joined(state.heard), AwayState.joined(state.rang), AwayState.joined(state.open)};
        for (int i = 0; i < names.length; i++) {
            if (p.getString(names[i], "").equals(values[i])) continue;
            edit.putString(names[i], values[i]);
            changed = true;
        }
        if (changed) edit.commit();
    }

    private static NotificationManager notifications(Context c) {
        return (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
    }

    // From the running app -------------------------------------------------------

    /** What the unlocked server says (myai/phone_notices.away_for_shell); writes only what changed. */
    static synchronized void update(Context c, JSONObject away) {
        if (away == null) return;
        JSONArray given = away.optJSONArray("channels");
        JSONArray channels = new JSONArray();
        for (int i = 0; given != null && i < given.length() && i < 8; i++) {
            JSONObject item = given.optJSONObject(i);
            if (item != null && AwaySignal.validChannel(item.optString("server"), item.optString("topic"), item.optString("key")))
                channels.put(item);
        }
        if (channels.length() == 0) {
            if (prefs(c).contains("channels")) clear(c);
            return;
        }
        try {
            JSONObject wanted = new JSONObject().put("channels", channels);
            JSONArray quiet = away.optJSONArray("quiet");
            if (quiet != null && quiet.length() == 2) wanted.put("quiet", quiet);
            JSONObject before = stored(c);
            if (before == null || !before.toString().equals(wanted.toString()))
                prefs(c).edit().putString("channels", seal(wanted.toString())).commit();
            // Messages whose notice is here already: their signal stays silent, a general notice for them goes.
            AwayState state = state(c);
            boolean done = false;
            JSONArray sources = away.optJSONArray("known");
            for (int i = 0; sources != null && i < sources.length() && i < 64; i++)
                for (String id : idsOf(channels, sources.optString(i))) done |= state.known(id);
            keep(c, state);
            if (done) notifications(c).cancel(TAG, 0);
            if (!armed) schedule(c);
        } catch (Exception keystoreBusy) {
            // The next reading tries again.
        }
    }

    private static ArrayList<String> idsOf(JSONArray channels, String source) throws Exception {
        ArrayList<String> ids = new ArrayList<>();
        for (int i = 0; i < channels.length(); i++)
            ids.add(AwaySignal.id(channels.getJSONObject(i).getString("key"), source));
        return ids;
    }

    /** Before the exact notice of a message is shown: true if the phone rang for it already. */
    static synchronized boolean replaced(Context c, String source) {
        JSONObject data = stored(c);
        if (data == null || source.isEmpty()) return false;
        AwayState state = state(c);
        boolean rang = false, done = false;
        try {
            for (String id : idsOf(data.getJSONArray("channels"), source)) {
                rang |= state.rangFor(id);
                done |= state.known(id);
            }
        } catch (Exception ignored) { return false; }
        keep(c, state);
        if (done) notifications(c).cancel(TAG, 0);
        return rang;
    }

    /** MyAI came to the front: the general notice goes. */
    static synchronized void opened(Context c) {
        if (!prefs(c).contains("channels")) return;
        notifications(c).cancel(TAG, 0);
        AwayState state = state(c);
        state.opened();
        keep(c, state);
    }

    /** Sign-out, unpaired or switched off: nothing of it stays. */
    static synchronized void clear(Context c) {
        ((AlarmManager) c.getSystemService(Context.ALARM_SERVICE)).cancel(alarm(c));
        notifications(c).cancel(TAG, 0);
        prefs(c).edit().clear().commit();
        armed = false;
    }

    // The alarm ------------------------------------------------------------------

    private static PendingIntent alarm(Context c) {
        return PendingIntent.getBroadcast(c, 0, new Intent(c, ReminderReceiver.class).setAction(ACTION),
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    /** Also after a restart of the phone or an update of MyAI (ReminderReceiver). */
    static synchronized void schedule(Context c) {
        if (!prefs(c).contains("channels")) return;
        ((AlarmManager) c.getSystemService(Context.ALARM_SERVICE))
            .setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + INTERVAL, alarm(c));
        armed = true;
    }

    /** Android would show no notice: then nothing is asked, so the signals are still unheard once it may. */
    private static boolean allowed(Context c) {
        android.app.NotificationChannel channel = notifications(c).getNotificationChannel(AutomationNotices.CHANNEL);
        return (Build.VERSION.SDK_INT < 33
                || c.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
            && notifications(c).areNotificationsEnabled()
            && (channel == null || channel.getImportance() != NotificationManager.IMPORTANCE_NONE);
    }

    /** One look at every channel, off the main thread. A server that does not answer is asked again next time. */
    static void ring(Context c) {
        schedule(c);
        JSONObject data = stored(c);
        if (data == null || !allowed(c)) return;
        JSONArray quiet = data.optJSONArray("quiet");
        LocalTime now = LocalTime.now();
        // In the phone's quiet hours nothing is asked; the signals wait on the server.
        if (quiet != null && AwaySignal.quiet(quiet.optString(0), quiet.optString(1), now.getHour() * 60 + now.getMinute())) return;
        JSONArray channels = data.optJSONArray("channels");
        long deadline = System.nanoTime() + 2L * TIMEOUT * 1_000_000L;
        boolean ring = false, current = false;
        for (int i = 0; channels != null && i < channels.length(); i++) {
            JSONObject channel = channels.optJSONObject(i);
            // Too long without a sync with that computer: unpaired there, perhaps. It is not asked any more.
            if (channel == null || channel.optLong("until") * 1000 < System.currentTimeMillis()) continue;
            current = true;
            if (System.nanoTime() < deadline) ring |= look(c, channel, deadline);
        }
        if (!current) clear(c);
        else if (ring) show(c);
    }

    /** True if that channel holds a signal not heard before. */
    private static boolean look(Context c, JSONObject channel, long deadline) {
        String topic = channel.optString("topic"), key = channel.optString("key");
        String last = prefs(c).getString("since_" + topic, "");
        HttpURLConnection connection = null;
        try {
            URL url = new URL(channel.optString("server") + "/" + topic + "/json?poll=1&since="
                + (last.matches("[A-Za-z0-9]{1,32}") ? last : "12h"));
            connection = (HttpURLConnection) url.openConnection(Proxy.NO_PROXY);
            connection.setConnectTimeout(TIMEOUT);
            connection.setReadTimeout(TIMEOUT);
            connection.setInstanceFollowRedirects(false);
            connection.setRequestProperty("User-Agent", "client");
            if (connection.getResponseCode() != 200) return false;
            ArrayList<String> lines;
            try (InputStream in = connection.getInputStream()) { lines = AwaySignal.lines(in, deadline); }
            String newest = last;
            ArrayList<AwaySignal.Signal> signals = new ArrayList<>();
            for (String line : lines) {
                try {
                    JSONObject event = new JSONObject(line);
                    if (!"message".equals(event.optString("event"))) continue;
                    newest = event.optString("id", newest);
                    AwaySignal.Signal signal = AwaySignal.read(key, event.optString("message"),
                        System.currentTimeMillis(), event.optLong("time"));
                    if (signal != null) signals.add(signal);
                } catch (org.json.JSONException broken) {
                    // One broken line; the others count.
                }
            }
            return heard(c, topic, last, newest, signals);
        } catch (Exception offline) {
            return false;  // No network or no server: nothing to say.
        } finally { if (connection != null) connection.disconnect(); }
    }

    private static synchronized boolean heard(Context c, String topic, String last, String newest,
            ArrayList<AwaySignal.Signal> signals) {
        if (!prefs(c).contains("channels")) return false;  // cleared while the call was running
        boolean showing = false;
        for (android.service.notification.StatusBarNotification shown : notifications(c).getActiveNotifications())
            showing |= TAG.equals(shown.getTag());
        AwayState state = state(c);
        boolean ring = false;
        for (AwaySignal.Signal signal : signals) ring |= state.signal(signal.ids, signal.probe, showing || ring);
        keep(c, state);
        if (!newest.equals(last) && newest.matches("[A-Za-z0-9]{1,32}"))
            prefs(c).edit().putString("since_" + topic, newest).commit();
        return ring;
    }

    /** One general notice; a new one sounds again, also while the old one is still there. */
    private static synchronized void show(Context c) {
        AutomationNotices.channel(c);
        Notification notice = AutomationNotices.build(c, AutomationNotices.CHANNEL, AutomationNotices.publicText(c),
            AutomationNotices.tap(c, "", TAG.hashCode()));
        notifications(c).cancel(TAG, 0);
        notifications(c).notify(TAG, 0, Notification.Builder.recoverBuilder(c, notice).setTimeoutAfter(SHOWN_FOR).build());
    }
}
