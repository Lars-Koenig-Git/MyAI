package org.kivy.android;

// Kamera 1: „Foto aufnehmen“ in the chat. The camera app writes one photo into MyAI's private cache
// through this provider and MyAI's page reads it from there. Not exported: only an app that MyAI
// hands the address to, with a one-time grant, may write the one file; nothing else is served.
// The file goes at the next photo, at sign-out and when MyAI starts again.
import android.content.ContentProvider;
import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.File;
import java.io.FileNotFoundException;
import java.io.IOException;
import java.security.SecureRandom;
import java.util.List;

public final class CameraPhotos extends ContentProvider {
    private static final String FOLDER = "myai-camera";
    private static final String NAME = "[A-Za-z0-9_-]{43}\\.jpg";
    // A camera photo larger than this is not passed on (the chat takes at most 10 MB after cleaning).
    static final long MAX_BYTES = 30L * 1024 * 1024;

    static String authority(Context context) {
        return context.getPackageName() + ".camera";
    }

    private static File folder(Context context) {
        return new File(context.getCacheDir(), FOLDER);
    }

    /** Removes every earlier photo. */
    static void clear(Context context) {
        File[] old = folder(context).listFiles();
        if (old != null) for (File file : old) file.delete();
    }

    /** A new, empty file for the next photo and its address for the camera app; earlier photos go. */
    static Uri newPhoto(Context context) throws IOException {
        clear(context);
        File dir = folder(context);
        if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("no camera folder");
        byte[] random = new byte[32];
        new SecureRandom().nextBytes(random);
        String name = android.util.Base64.encodeToString(random,
                android.util.Base64.URL_SAFE | android.util.Base64.NO_PADDING | android.util.Base64.NO_WRAP) + ".jpg";
        File file = new File(dir, name);
        if (!file.createNewFile()) throw new IOException("photo exists");
        return new Uri.Builder().scheme("content").authority(authority(context)).appendPath("photo").appendPath(name).build();
    }

    /** The photo behind a MyAI camera address, or null when it is not one, empty or too large. */
    static File taken(Context context, Uri uri) {
        File file = file(context, uri);
        return file != null && file.isFile() && file.length() > 0 && file.length() <= MAX_BYTES ? file : null;
    }

    private static File file(Context context, Uri uri) {
        if (uri == null || !"content".equals(uri.getScheme()) || !authority(context).equals(uri.getAuthority())
                || uri.getQuery() != null || uri.getFragment() != null) return null;
        List<String> parts = uri.getPathSegments();
        if (parts.size() != 2 || !"photo".equals(parts.get(0)) || !parts.get(1).matches(NAME)) return null;
        return new File(folder(context), parts.get(1));
    }

    @Override public boolean onCreate() { return true; }

    @Override public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
        File file = file(getContext(), uri);
        if (file == null || !file.isFile()) throw new FileNotFoundException();
        if ("r".equals(mode)) {
            if (file.length() > MAX_BYTES) throw new FileNotFoundException();
            return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
        }
        // The camera app writes the photo („w“, „wt“; some open it to read and write).
        if ("w".equals(mode) || "wt".equals(mode))
            return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_WRITE_ONLY | ParcelFileDescriptor.MODE_TRUNCATE);
        if ("rw".equals(mode) || "rwt".equals(mode))
            return ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_WRITE
                    | ("rwt".equals(mode) ? ParcelFileDescriptor.MODE_TRUNCATE : 0));
        throw new FileNotFoundException();
    }

    @Override public Cursor query(Uri uri, String[] projection, String selection, String[] args, String order) {
        File file = file(getContext(), uri);
        if (file == null || !file.isFile()) return null;
        MatrixCursor cursor = new MatrixCursor(new String[] {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE});
        cursor.addRow(new Object[] {"Foto.jpg", file.length()});
        return cursor;
    }

    @Override public String getType(Uri uri) { return file(getContext(), uri) == null ? null : "image/jpeg"; }
    @Override public Uri insert(Uri uri, ContentValues values) { return null; }
    @Override public int delete(Uri uri, String selection, String[] args) { return 0; }
    @Override public int update(Uri uri, ContentValues values, String selection, String[] args) { return 0; }
}
