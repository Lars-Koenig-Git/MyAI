package org.kivy.android;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.content.Intent;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.graphics.Color;
import android.text.InputType;
import android.text.method.HideReturnsTransformationMethod;
import android.text.method.PasswordTransformationMethod;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.widget.CheckBox;
import android.widget.CompoundButton;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import org.json.JSONException;
import org.json.JSONObject;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** Native password prompt, called from a background thread. */
public final class BrainUnlock {
    private BrainUnlock() { }

    private static final class Request {
        final CountDownLatch done = new CountDownLatch(1);
        private boolean finished;
        private byte[] result;
        AlertDialog dialog; // Accessed only on the main thread.

        synchronized boolean isFinished() { return finished; }

        synchronized void finish(byte[] value) {
            if (finished) {
                if (value != null) Arrays.fill(value, (byte) 0);
                return;
            }
            finished = true;
            result = value;
            done.countDown();
        }

        synchronized byte[] take() {
            byte[] value = result;
            result = null;
            return value;
        }

        synchronized void discard() {
            if (result != null) Arrays.fill(result, (byte) 0);
            result = null;
        }
    }

    private static boolean ended(Activity activity) {
        return activity.isFinishing()
                || (Build.VERSION.SDK_INT >= 17 && activity.isDestroyed());
    }

    /** U7: first byte of the unlock dialog's „Anderes Konto …“ answer, followed by this device's password. */
    public static final byte OTHER_ACCOUNT = 1;
    /** U7: first-start choices. */
    public static final int NEW_ACCOUNT = 0;
    public static final int EXISTING_ACCOUNT = 1;
    /** U7: a QR link arrived while the choice or the sign-in dialog was open (see takeLink). */
    public static final int LINK = 2;
    /** U7: what join() answers when a QR link arrived; no typed password starts with a NUL byte. */
    public static final byte[] LINK_ANSWER = {0, LINK};

    private static final int MAX_LINK = 160;
    private static String pendingLink; // Guarded by BrainUnlock.class.
    private static Request linkWaiter; // Accessed only on the main thread: the open choice or sign-in dialog.

    /**
     * U7: a myai://anmelden link (QR code from „Gerät hinzufügen“ on the other device).
     * Any app can send one, so it only fills in the first-start sign-in dialog, which still waits
     * for the password and „Anmelden“. Python checks every part of it (account_join.parse_link).
     * Returns true when the intent was such a link.
     */
    public static boolean offerLink(final Activity activity, Intent intent) {
        if (intent == null || !Intent.ACTION_VIEW.equals(intent.getAction())) return false;
        Uri data = intent.getData();
        if (data == null || !"myai".equals(data.getScheme())) return false;
        String link = data.toString();
        intent.setData(null);
        if (link.length() > MAX_LINK || !link.startsWith("myai://anmelden?")) return true;
        synchronized (BrainUnlock.class) {
            pendingLink = link;
        }
        if (activity == null) return true;
        new Handler(Looper.getMainLooper()).post(new Runnable() {
            @Override public void run() {
                Request waiter = linkWaiter;
                if (waiter == null) return;
                linkWaiter = null;
                waiter.finish(LINK_ANSWER.clone());
                if (waiter.dialog != null) waiter.dialog.dismiss();
            }
        });
        return true;
    }

    /** U7: the QR link that opened MyAI, once; null if there is none. */
    public static synchronized String takeLink() {
        String link = pendingLink;
        pendingLink = null;
        return link;
    }

    private interface Shown {
        void show(Request request);
    }

    /** Empty result means explicit deferral of creation; null means cancellation. */
    public static byte[] request(final Activity activity, final boolean create, final boolean account,
                                 final String error) {
        return run(activity, new Shown() {
            @Override public void show(Request request) {
                BrainUnlock.show(activity, create, account, error, request);
            }
        });
    }

    /** U7: first start. Returns NEW_ACCOUNT, EXISTING_ACCOUNT or -1 for cancellation. */
    public static int choose(final Activity activity) {
        byte[] answer = run(activity, new Shown() {
            @Override public void show(Request request) {
                showChoice(activity, request);
            }
        });
        if (answer != null && Arrays.equals(answer, LINK_ANSWER)) return LINK;
        return answer == null || answer.length != 1 ? -1 : answer[0];
    }

    /**
     * U7: the account password for the MyAI found on another device. device is null when nothing
     * was found; scanned means it came from a QR code and message already says so.
     * Returns the password, an empty array to search again, or null to go back.
     */
    public static byte[] join(final Activity activity, final String device, final String message,
                              final boolean scanned) {
        return run(activity, new Shown() {
            @Override public void show(Request request) {
                showJoin(activity, device, message, scanned, request);
            }
        });
    }

    private static AlertDialog waiting; // Accessed only on the main thread.
    private static WifiManager.MulticastLock multicast;

    /** U7: a note while MyAI searches or waits for „Zulassen“ on the other device; null closes it. */
    public static void notice(final Activity activity, final String text) {
        if (activity == null || ended(activity)) return;
        new Handler(Looper.getMainLooper()).post(new Runnable() {
            @Override public void run() {
                closeWaiting();
                if (text == null || ended(activity)) return;
                waiting = new AlertDialog.Builder(activity).setTitle("MyAI").setMessage(text).setCancelable(false).create();
                waiting.show();
            }
        });
    }

    private static void closeWaiting() {
        if (waiting != null) waiting.dismiss();
        waiting = null;
    }

    /** U7: Wi-Fi drops broadcasts without this; held only while joining is open. */
    public static synchronized void multicast(Activity activity, boolean on) {
        if (on && multicast == null && activity != null) {
            WifiManager wifi = (WifiManager) activity.getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if (wifi == null) return;
            multicast = wifi.createMulticastLock("myai-join");
            multicast.setReferenceCounted(false);
            multicast.acquire();
        } else if (!on && multicast != null) {
            if (multicast.isHeld()) multicast.release();
            multicast = null;
        }
    }

    private static byte[] run(final Activity activity, final Shown shown) {
        if (activity == null || Looper.myLooper() == Looper.getMainLooper() || ended(activity)) {
            return null;
        }
        final Handler handler = new Handler(Looper.getMainLooper());
        final Request request = new Request();
        if (!handler.post(new Runnable() {
            @Override public void run() {
                if (request.isFinished() || ended(activity)) {
                    request.finish(null);
                    return;
                }
                try {
                    closeWaiting();
                    shown.show(request);
                } catch (RuntimeException failure) {
                    request.finish(null);
                    if (request.dialog != null) request.dialog.dismiss();
                }
            }
        })) return null;

        boolean interrupted = false;
        try {
            while (!request.done.await(250, TimeUnit.MILLISECONDS)) {
                if (ended(activity)) {
                    request.finish(null);
                    break;
                }
            }
        } catch (InterruptedException failure) {
            interrupted = true;
            request.finish(null);
        } finally {
            handler.post(new Runnable() {
                @Override public void run() {
                    if (request.dialog != null) request.dialog.dismiss();
                }
            });
        }
        if (interrupted || ended(activity)) {
            request.discard();
            if (interrupted) Thread.currentThread().interrupt();
            return null;
        }
        return request.take();
    }

    /** Cancelling any of these dialogs ends the start: without the password MyAI has nothing to show. */
    private static final String CLOSE = "MyAI schließen";
    private static final String WHICH = "Gemeint ist das Passwort, das du beim Einrichten von MyAI gewählt hast.";

    private static EditText passwordField(Activity activity, String hint) {
        EditText field = new EditText(activity);
        field.setHint(hint);
        // The input type alone makes the field single-line. Never call setSingleLine() on it: that swaps the
        // hiding for its own transformation, the letters show and Android no longer reports a password field.
        field.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD
                | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        field.setTransformationMethod(PasswordTransformationMethod.getInstance());
        keepPrivate(field);
        return field;
    }

    /** No saved state, no autofill, no keyboard learning. */
    private static void keepPrivate(EditText field) {
        field.setSaveEnabled(false);
        if (Build.VERSION.SDK_INT >= 26) {
            field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
            field.setImeOptions(field.getImeOptions() | EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING);
        }
    }

    /** „Passwort anzeigen“: changes only how the letters are drawn, the keyboard stays in password mode. */
    private static CheckBox showPassword(Activity activity, final EditText... fields) {
        CheckBox box = new CheckBox(activity);
        box.setText("Passwort anzeigen");
        box.setSaveEnabled(false);
        box.setOnCheckedChangeListener(new CompoundButton.OnCheckedChangeListener() {
            @Override public void onCheckedChanged(CompoundButton button, boolean shown) {
                for (EditText field : fields) {
                    int start = field.getSelectionStart();
                    int end = field.getSelectionEnd();
                    field.setTransformationMethod(shown ? HideReturnsTransformationMethod.getInstance()
                            : PasswordTransformationMethod.getInstance());
                    if (start >= 0 && end >= 0) field.setSelection(start, end);
                }
            }
        });
        return box;
    }

    /**
     * The problem line under the fields. An EditText error bubble would lie over the buttons and take
     * their taps, so „MyAI schließen“ could not be pressed.
     */
    private static TextView problemLine(Context context) {
        TextView line = new TextView(context);
        // Dark red on a light dialog, light red on a dark one: the theme's own text colour tells which.
        int text = line.getCurrentTextColor();
        boolean dark = Color.red(text) * 299 + Color.green(text) * 587 + Color.blue(text) * 114 > 128000;
        line.setTextColor(dark ? Color.rgb(0xF2, 0xB8, 0xB5) : Color.rgb(0xB3, 0x26, 0x1E));
        line.setVisibility(View.GONE);
        if (Build.VERSION.SDK_INT >= 19) line.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        return line;
    }

    private static void problem(TextView line, String text) {
        line.setText(text);
        line.setVisibility(View.VISIBLE);
    }

    private static AlertDialog present(Activity activity, AlertDialog.Builder builder, final Request request,
                                       final EditText secret) {
        final AlertDialog dialog = builder.create();
        request.dialog = dialog;
        dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
            @Override public void onDismiss(DialogInterface ignored) {
                if (secret != null) secret.getText().clear();
                if (linkWaiter == request) linkWaiter = null;
                request.finish(null);
                request.dialog = null;
            }
        });
        if (request.isFinished() || ended(activity)) {
            request.finish(null);
            return null;
        }
        dialog.show();
        return dialog;
    }

    private static void showChoice(Activity activity, final Request request) {
        final String[] choices = {
            "Neu bei MyAI: Konto anlegen",
            "Ich nutze MyAI schon auf einem anderen Gerät: Anmelden",
        };
        AlertDialog.Builder builder = new AlertDialog.Builder(activity)
                .setTitle("Willkommen bei MyAI")
                .setItems(choices, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) {
                        request.finish(new byte[] {(byte) (which == 1 ? EXISTING_ACCOUNT : NEW_ACCOUNT)});
                    }
                })
                .setNegativeButton(CLOSE, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) {
                        request.finish(null);
                    }
                });
        if (present(activity, builder, request, null) != null) linkWaiter = request;
    }

    private static void showJoin(Activity activity, final String device, String message, boolean scanned,
                                 final Request request) {
        final EditText password = device == null ? null : passwordField(activity, "Dein MyAI-Passwort");
        StringBuilder text = new StringBuilder();
        // From a QR code the message says so itself („QR-Code von „PC“ erkannt. …“, account_join_start.LINK_TEXT).
        if (device != null && !scanned) {
            text.append("MyAI auf „").append(device).append("“ gefunden. Gib dein MyAI-Passwort ein, dasselbe wie dort.");
        }
        if (message != null && !message.isEmpty()) {
            if (text.length() > 0) text.append("\n\n");
            text.append(message);
        }
        AlertDialog.Builder builder = new AlertDialog.Builder(activity)
                .setTitle("Bei deinem Konto anmelden")
                .setMessage(text.toString())
                .setNegativeButton("Zurück", new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) {
                        request.finish(null);
                    }
                })
                .setNeutralButton("Noch einmal suchen", new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) {
                        request.finish(new byte[0]);
                    }
                });
        final TextView problem = password == null ? null : problemLine(builder.getContext());
        if (password != null) {
            LinearLayout fields = new LinearLayout(activity);
            fields.setOrientation(LinearLayout.VERTICAL);
            int padding = (int) (24 * activity.getResources().getDisplayMetrics().density);
            fields.setPadding(padding, 0, padding, 0);
            fields.addView(password);
            fields.addView(showPassword(activity, password));
            fields.addView(problem);
            builder.setView(fields).setPositiveButton("Anmelden", null);
        }
        final AlertDialog dialog = present(activity, builder, request, password);
        if (dialog != null) linkWaiter = request;
        if (dialog == null || password == null) return;
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                String value = password.getText().toString();
                byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
                if (bytes.length == 0 || bytes.length > 4096) {
                    Arrays.fill(bytes, (byte) 0);
                    problem(problem, bytes.length == 0 ? "Bitte gib dein MyAI-Passwort ein."
                            : "Das Passwort ist zu lang.");
                    return;
                }
                request.finish(bytes);
                dialog.dismiss();
            }
        });
    }

    /** U7: only with this device's own password, and only after an explicit „Verbinden“. */
    private static void confirmOtherAccount(Activity activity, final AlertDialog dialog, final EditText password,
                                            TextView problem, final Request request) {
        final String value = password.getText().toString();
        if (value.isEmpty()) {
            problem(problem, "Gib zuerst oben dein jetziges MyAI-Passwort ein. Ohne es wird nichts ersetzt.");
            return;
        }
        new AlertDialog.Builder(activity)
                .setTitle("Mit deinem Konto verbinden")
                .setMessage("Dieses Gerät mit deinem Konto verbinden: die Daten hier werden ersetzt. "
                        + "MyAI legt sie beiseite und löscht sie nicht. "
                        + "Danach meldest du dich mit dem MyAI-Passwort von deinem anderen Gerät an.")
                .setPositiveButton("Verbinden", new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface confirm, int which) {
                        byte[] typed = value.getBytes(StandardCharsets.UTF_8);
                        byte[] answer = new byte[typed.length + 1];
                        answer[0] = OTHER_ACCOUNT;
                        System.arraycopy(typed, 0, answer, 1, typed.length);
                        Arrays.fill(typed, (byte) 0);
                        request.finish(answer);
                        dialog.dismiss();
                    }
                })
                .setNegativeButton("Abbrechen", null)
                .show();
    }

    private static void show(final Activity activity, final boolean create, final boolean account, String error,
                             final Request request) {
        final EditText username = account ? new EditText(activity) : null;
        final EditText password = passwordField(activity, "Dein MyAI-Passwort");
        final EditText repeat = create ? passwordField(activity, "Passwort wiederholen") : null;
        LinearLayout fields = new LinearLayout(activity);
        fields.setOrientation(LinearLayout.VERTICAL);
        int padding = (int) (24 * activity.getResources().getDisplayMetrics().density);
        fields.setPadding(padding, 0, padding, 0);
        if (username != null) {
            username.setHint("Benutzername");
            username.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
            keepPrivate(username);
            fields.addView(username);
        }
        fields.addView(password);
        if (repeat != null) fields.addView(repeat);
        fields.addView(repeat == null ? showPassword(activity, password) : showPassword(activity, password, repeat));

        // One sentence says which password: the one chosen when MyAI was set up, or the one to choose now.
        String explain = create
                ? (account ? "Wähle einen Benutzernamen und dein MyAI-Passwort mit mindestens 12 Zeichen. "
                        : "Wähle dein MyAI-Passwort mit mindestens 12 Zeichen. ")
                        + "Du brauchst es bei jedem Start von MyAI."
                : "Gib dein MyAI-Passwort ein. " + WHICH;
        AlertDialog.Builder builder = new AlertDialog.Builder(activity)
                .setTitle(account ? "MyAI-Konto erstellen" : create ? "MyAI-Passwort wählen" : "Bei MyAI anmelden")
                // A problem text stands alone in the unlock dialog: it may name another password
                // („… geändert. Gib das neue Passwort ein.“), which WHICH would contradict.
                .setMessage(error == null || error.isEmpty() ? explain : create ? error + "\n\n" + explain : error)
                .setPositiveButton(account || create ? "Erstellen" : "Anmelden", null)
                .setNegativeButton(CLOSE, new DialogInterface.OnClickListener() {
                    @Override public void onClick(DialogInterface dialog, int which) {
                        request.finish(null);
                    }
                });
        final TextView problem = problemLine(builder.getContext());
        fields.addView(problem);
        builder.setView(fields);
        if (create) builder.setNeutralButton("Später", new DialogInterface.OnClickListener() {
            @Override public void onClick(DialogInterface dialog, int which) {
                request.finish(new byte[0]);
            }
        });
        // U7: this device had its own account; it joins the person's account after a warning.
        if (!create && !account) builder.setNeutralButton("Anderes Konto …", null);
        final AlertDialog dialog = builder.create();
        request.dialog = dialog;
        dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
            @Override public void onDismiss(DialogInterface ignored) {
                password.getText().clear();
                if (repeat != null) repeat.getText().clear();
                request.finish(null);
                request.dialog = null;
            }
        });
        if (request.isFinished() || ended(activity)) {
            request.finish(null);
            return;
        }
        dialog.show();
        if (!create && !account) {
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(new View.OnClickListener() {
                @Override public void onClick(View view) {
                    confirmOtherAccount(activity, dialog, password, problem, request);
                }
            });
        }
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View view) {
                String value = password.getText().toString();
                int length = value.codePointCount(0, value.length());
                byte[] bytes = value.getBytes(StandardCharsets.UTF_8);
                if (length < 12 || length > 1024 || bytes.length > 4096) {
                    Arrays.fill(bytes, (byte) 0);
                    problem(problem, length < 12 ? "Das Passwort braucht mindestens 12 Zeichen."
                            : "Das Passwort ist zu lang.");
                    return;
                }
                if (create && !value.contentEquals(repeat.getText())) {
                    Arrays.fill(bytes, (byte) 0);
                    problem(problem, "Die beiden Passwörter sind nicht gleich.");
                    return;
                }
                if (username != null) {
                    String name = username.getText().toString().trim().toLowerCase(Locale.ROOT);
                    if (name.isEmpty() || name.codePointCount(0, name.length()) > 100) {
                        Arrays.fill(bytes, (byte) 0);
                        problem(problem, name.isEmpty() ? "Bitte gib einen Benutzernamen ein."
                                : "Der Benutzername ist zu lang.");
                        return;
                    }
                    // The account password is checked with bcrypt, which reads at most 72 bytes.
                    if (bytes.length > 72) {
                        Arrays.fill(bytes, (byte) 0);
                        problem(problem, "Das Passwort ist zu lang. Nimm ein kürzeres.");
                        return;
                    }
                    Arrays.fill(bytes, (byte) 0);
                    try {
                        bytes = new JSONObject().put("username", name).put("password", value)
                            .toString().getBytes(StandardCharsets.UTF_8);
                    } catch (JSONException failure) {
                        request.finish(null);
                        dialog.dismiss();
                        return;
                    }
                }
                request.finish(bytes);
                dialog.dismiss();
            }
        });
    }
}
