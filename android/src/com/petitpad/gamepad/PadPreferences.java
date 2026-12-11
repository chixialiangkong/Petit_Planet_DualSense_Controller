package com.petitpad.gamepad;

import android.content.Context;
import android.content.SharedPreferences;

import org.json.JSONObject;

import java.util.Iterator;
import java.util.Map;
import java.util.Set;
import java.util.function.Consumer;

/** Reads and writes the workbench's existing SharedPreferences format. */
final class PadPreferences {
    private static final String PREFS_NAME = "petitpad_prefs";
    private static final String KEY_BINDINGS = "bindings_json";
    private static final String KEY_SWIPES = "swipes_json";
    private static final String KEY_CONFIG = "config_json";

    private final SharedPreferences prefs;

    PadPreferences(Context context) {
        prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
    }

    void load(Map<String, String> bindings, Map<String, String> touchpadSwipes,
              Set<String> actionIds, Consumer<JSONObject> applyConfig) {
        try {
            String rawB = prefs.getString(KEY_BINDINGS, null);
            if (rawB != null) {
                JSONObject obj = new JSONObject(rawB);
                Iterator<String> it = obj.keys();
                while (it.hasNext()) {
                    String k = it.next();
                    if (actionIds.contains(k)) {
                        bindings.put(k, PadState.normalizeChord(obj.optString(k, "")));
                    }
                }
            }
            String rawS = prefs.getString(KEY_SWIPES, null);
            if (rawS != null) {
                JSONObject obj = new JSONObject(rawS);
                for (String dir : new String[]{"up", "down", "left", "right"}) {
                    if (obj.has(dir)) {
                        String val = obj.optString(dir, "");
                        if (val.isEmpty() || actionIds.contains(val)) {
                            touchpadSwipes.put(dir, val);
                        }
                    }
                }
            }
            String rawC = prefs.getString(KEY_CONFIG, null);
            if (rawC != null) {
                applyConfig.accept(new JSONObject(rawC));
            }
        } catch (Exception ignored) {
        }
    }

    void save(Map<String, String> bindings, Map<String, String> touchpadSwipes,
              JSONObject config) {
        try {
            JSONObject bObj = new JSONObject();
            for (Map.Entry<String, String> e : bindings.entrySet()) {
                bObj.put(e.getKey(), e.getValue());
            }
            JSONObject sObj = new JSONObject();
            for (Map.Entry<String, String> e : touchpadSwipes.entrySet()) {
                sObj.put(e.getKey(), e.getValue());
            }
            prefs.edit()
                    .putString(KEY_BINDINGS, bObj.toString())
                    .putString(KEY_SWIPES, sObj.toString())
                    .putString(KEY_CONFIG, config.toString())
                    .apply();
        } catch (Exception ignored) {
        }
    }
}
