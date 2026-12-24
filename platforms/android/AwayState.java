package org.kivy.android;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashSet;

/**
 * What the phone remembers of the signals (AwayNotices): heard – already rung or known, never again; rang – rung by a
 * signal, its exact notice comes without a sound; open – what the general notice shown right now stands for. No
 * Android in here, so it is checked on the computer.
 */
final class AwayState {
    private static final int KEPT = 512;
    final LinkedHashSet<String> heard, rang, open;

    AwayState(String heard, String rang, String open) {
        this.heard = set(heard);
        this.rang = set(rang);
        this.open = set(open);
    }

    private static LinkedHashSet<String> set(String joined) {
        LinkedHashSet<String> ids = new LinkedHashSet<>(Arrays.asList(joined.split(",")));
        ids.remove("");
        return ids;
    }

    static String joined(LinkedHashSet<String> ids) {
        ArrayList<String> list = new ArrayList<>(ids);
        return String.join(",", list.subList(Math.max(0, list.size() - KEPT), list.size()));
    }

    /**
     * A signal arrived; showing: the general notice is on the screen (not tapped, swiped away or timed out). True if
     * the phone should ring. A probe rings but stands for no message.
     */
    boolean signal(String[] ids, boolean probe, boolean showing) {
        if (!showing) open.clear();
        boolean ring = false;
        for (String id : ids) {
            if (!heard.add(id)) continue;
            ring = true;
            if (!probe) {
                rang.add(id);
                open.add(id);
            }
        }
        return ring;
    }

    /** A message is here (shown, waiting or read). True if the general notice now stands for nothing any more. */
    boolean known(String id) {
        heard.add(id);
        return open.remove(id) && open.isEmpty();
    }

    /** True if the phone rang for this message already: its exact notice comes silently, once. */
    boolean rangFor(String id) {
        return rang.remove(id);
    }

    /** MyAI was opened: the general notice has done its work. */
    void opened() {
        open.clear();
    }
}
