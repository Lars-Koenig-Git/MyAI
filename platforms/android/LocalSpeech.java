package org.kivy.android;

import android.util.Base64;
import com.k2fsa.sherpa.onnx.GeneratedAudio;
import com.k2fsa.sherpa.onnx.OfflineTts;
import com.k2fsa.sherpa.onnx.OfflineTtsConfig;
import com.k2fsa.sherpa.onnx.OfflineTtsVitsModelConfig;
import java.io.File;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import org.json.JSONException;
import org.json.JSONObject;

/** Local Thorsten inference for the Python voice endpoint, with no WebView bridge. */
public final class LocalSpeech {
    private static OfflineTts voice;
    private static final int SAMPLE_RATE = 22050;

    private LocalSpeech() {}

    public static synchronized void warmThorsten(String directory) {
        if (voice != null) return;
        File model = new File(directory);
        OfflineTtsConfig config = new OfflineTtsConfig();
        OfflineTtsVitsModelConfig vits = config.getModel().getVits();
        File medium = new File(model, "medium.onnx");
        if (medium.isFile()) {
            vits.setModel(medium.getPath());
            try {
                File params = new File(model, "piper-settings.json");
                JSONObject settings = new JSONObject(new String(Files.readAllBytes(params.toPath()), StandardCharsets.UTF_8));
                vits.setNoiseScale((float) settings.getDouble("noise_scale"));
                vits.setNoiseScaleW((float) settings.getDouble("noise_w"));
                vits.setLengthScale((float) settings.getDouble("length_scale"));
            } catch (IOException | JSONException error) {
                throw new IllegalStateException("Invalid parameters for the Thorsten medium voice", error);
            }
        } else {
            File scratch = new File(model, "voice.onnx");
            vits.setModel((scratch.isFile() ? scratch : new File(model, "de_DE-thorsten-high.onnx")).getPath());
        }
        vits.setTokens(new File(model, "tokens.txt").getPath());
        vits.setDataDir(new File(model, "espeak-ng-data").getPath());
        config.getModel().setNumThreads(2);
        voice = new OfflineTts(null, config);
    }

    public static synchronized String thorsten(String directory, String text) {
        warmThorsten(directory);
        GeneratedAudio audio = voice.generate(text, 0, 1.0f);
        float[] samples = audio.getSamples();
        if (audio.getSampleRate() != SAMPLE_RATE || samples.length > SAMPLE_RATE * 90) {
            throw new IllegalStateException("Unexpected audio length or sample rate");
        }
        ByteBuffer pcm = ByteBuffer.allocate(samples.length * 2).order(ByteOrder.LITTLE_ENDIAN);
        for (float sample : samples) {
            pcm.putShort((short) Math.round(Math.max(-1, Math.min(1, sample)) * 32767));
        }
        return Base64.encodeToString(pcm.array(), Base64.NO_WRAP);
    }
}
