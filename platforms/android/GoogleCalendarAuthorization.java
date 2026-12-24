package org.kivy.android;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.Intent;
import com.google.android.gms.auth.api.identity.AuthorizationClient;
import com.google.android.gms.auth.api.identity.AuthorizationRequest;
import com.google.android.gms.auth.api.identity.AuthorizationResult;
import com.google.android.gms.auth.api.identity.Identity;
import com.google.android.gms.common.ConnectionResult;
import com.google.android.gms.common.GoogleApiAvailability;
import com.google.android.gms.common.api.Scope;
import java.util.List;

// Compiled only into the optional Google-enabled APK; no browser or JS bridge.
final class GoogleCalendarAuthorization implements HostWebView.GoogleAuthorization {
    private final Activity activity;
    private final HostWebView.GoogleCallback callback;
    private final AuthorizationClient client;
    private final String mode;
    private boolean awaitingResult;
    private boolean completed;

    GoogleCalendarAuthorization(Activity activity, HostWebView.GoogleCallback callback, String mode) {
        this.activity = activity;
        this.callback = callback;
        this.mode = mode;
        this.client = Identity.getAuthorizationClient(activity);
    }

    @Override public void start() {
        try {
            if (GoogleApiAvailability.getInstance().isGooglePlayServicesAvailable(activity) != ConnectionResult.SUCCESS) {
                fail("services_unavailable");
                return;
            }
            AuthorizationRequest request = AuthorizationRequest.builder()
                    .setRequestedScopes(requestedScopes())
                    .setOptOutIncludingGrantedScopes(true)
                    .build();
            client.authorize(request).addOnSuccessListener(result -> {
                if (completed) return;
                if (!callback.canLaunch() || result == null) { fail(); return; }
                if (result.hasResolution()) {
                    PendingIntent pending = result.getPendingIntent();
                    if (pending == null) { fail(); return; }
                    try {
                        awaitingResult = true;
                        activity.startIntentSenderForResult(pending.getIntentSender(), HostWebView.GOOGLE_REQUEST,
                                null, 0, 0, 0);
                    } catch (Exception e) { fail(); }
                } else deliver(result);
            }).addOnFailureListener(error -> fail());
        } catch (Exception | LinkageError e) { fail(); }
    }

    private List<Scope> requestedScopes() {
        Scope openId = new Scope("openid");
        Scope email = new Scope("https://www.googleapis.com/auth/userinfo.email");
        switch (mode) {
            case "mail":
                return java.util.Arrays.asList(openId, email,
                        new Scope("https://www.googleapis.com/auth/gmail.readonly"));
            case "mail_send":
                return java.util.Arrays.asList(openId, email,
                        new Scope("https://www.googleapis.com/auth/gmail.send"));
            case "mail_modify":
                return java.util.Arrays.asList(openId, email,
                        new Scope("https://www.googleapis.com/auth/gmail.modify"));
            case "drive":
                return java.util.Arrays.asList(openId, new Scope("email"),
                        new Scope("https://www.googleapis.com/auth/drive.appdata"));
            case "calendar":
                return java.util.Arrays.asList(openId, email,
                        new Scope("https://www.googleapis.com/auth/calendar.calendarlist.readonly"),
                        new Scope("https://www.googleapis.com/auth/calendar.events.readonly"));
            default:
                throw new IllegalArgumentException("Invalid Google authorization purpose");
        }
    }

    @Override public void onActivityResult(int result, Intent intent) {
        if (completed || !awaitingResult) return;
        awaitingResult = false;
        if (result != Activity.RESULT_OK || intent == null) { fail(); return; }
        try { deliver(client.getAuthorizationResultFromIntent(intent)); }
        catch (Exception | LinkageError e) { fail(); }
    }

    private void deliver(AuthorizationResult result) {
        if (completed) return;
        if (result == null || result.hasResolution() || result.getAccessToken() == null
                || result.getAccessToken().isEmpty() || result.getGrantedScopes() == null) {
            fail(); return;
        }
        completed = true;
        callback.complete(result.getAccessToken(), result.getGrantedScopes(), null);
    }

    private void fail() {
        fail("access_denied");
    }

    private void fail(String error) {
        if (completed) return;
        completed = true;
        awaitingResult = false;
        callback.complete(null, null, error);
    }
}
