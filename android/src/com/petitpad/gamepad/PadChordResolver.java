package com.petitpad.gamepad;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Resolves one Android input frame. PadState serializes calls and publishes the result. */
final class PadChordResolver {
    private final Set<String> prevPressed = new HashSet<>();
    private final Set<String> modifierUsed = new HashSet<>();
    private final Set<String> consumedKeys = new HashSet<>();
    private final Set<String> activeChords = new HashSet<>();

    PadState.ActionFrame step(Set<String> pressed, Map<String, String> bindings,
                              Map<String, PadState.ActionSpec> actions) {
        Set<String> justPressed = new HashSet<>(pressed);
        justPressed.removeAll(prevPressed);
        Set<String> justReleased = new HashSet<>(prevPressed);
        justReleased.removeAll(pressed);

        consumedKeys.removeAll(justReleased);

        List<String[]> chords = new ArrayList<>();
        List<String[]> singles = new ArrayList<>();
        Set<String> modifiers = new HashSet<>();

        for (Map.Entry<String, String> entry : bindings.entrySet()) {
            String actId = entry.getKey();
            String norm = PadState.normalizeChord(entry.getValue());
            if (norm.isEmpty() || !actions.containsKey(actId)) {
                continue;
            }
            int plus = norm.indexOf('+');
            if (plus > 0) {
                String mod = norm.substring(0, plus);
                String key = norm.substring(plus + 1);
                chords.add(new String[]{actId, mod, key});
                modifiers.add(mod);
            } else {
                singles.add(new String[]{actId, norm});
            }
        }

        Set<String> held = new HashSet<>();
        Set<String> tapped = new HashSet<>();
        Set<String> nextActiveChords = new HashSet<>();

        for (String[] c : chords) {
            String actId = c[0], mod = c[1], key = c[2];
            PadState.ActionSpec spec = actions.get(actId);
            if (pressed.contains(mod) && pressed.contains(key)) {
                modifierUsed.add(mod);
                consumedKeys.add(key);
                nextActiveChords.add(actId);
                if ("hold".equals(spec.mode)) {
                    held.add(actId);
                } else if (!activeChords.contains(actId)) {
                    tapped.add(actId);
                }
            }
        }

        activeChords.clear();
        activeChords.addAll(nextActiveChords);

        for (String[] s : singles) {
            String actId = s[0], key = s[1];
            PadState.ActionSpec spec = actions.get(actId);
            if (modifiers.contains(key)) {
                if ("hold".equals(spec.mode)) {
                    if (pressed.contains(key) && !modifierUsed.contains(key)) {
                        held.add(actId);
                    }
                } else {
                    if (justReleased.contains(key) && !modifierUsed.contains(key)) {
                        tapped.add(actId);
                    }
                }
                continue;
            }
            if (consumedKeys.contains(key)) {
                continue;
            }
            if ("hold".equals(spec.mode)) {
                if (pressed.contains(key)) {
                    held.add(actId);
                }
            } else {
                if (justPressed.contains(key)) {
                    tapped.add(actId);
                }
            }
        }

        modifierUsed.removeAll(justReleased);
        prevPressed.clear();
        prevPressed.addAll(pressed);

        Set<String> activeModifiers = new HashSet<>();
        for (String m : modifiers) {
            if (pressed.contains(m)) {
                activeModifiers.add(m);
            }
        }

        return new PadState.ActionFrame(held, tapped, activeModifiers);
    }

    void reset() {
        prevPressed.clear();
        modifierUsed.clear();
        consumedKeys.clear();
        activeChords.clear();
    }
}
