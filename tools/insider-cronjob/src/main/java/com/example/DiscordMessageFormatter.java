package com.example;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

final class DiscordMessageFormatter {
    // UTF-16 length is conservative for supplementary characters (e.g. emoji).
    static final int MAX_CONTENT = 2000;
    private static final String FENCE = "```";
    private static final String SEPARATOR = "\n  ──────────────\n";

    private DiscordMessageFormatter() {}

    // SEC-supplied names/titles must not introduce new lines or code fences.
    static String safeField(String value) {
        if (value == null) return "";
        String clean = value.replaceAll("[\\p{Cntrl}\\p{Zl}\\p{Zp}]+", " ")
                .replace('`', 'ˋ').strip();
        if (clean.length() <= 300) return clean;
        int end = safeEnd(clean, 299);
        return clean.substring(0, end) + "…";
    }

    static List<String> grouped(String header, Map<String, List<String>> groups) {
        List<String> messages = new ArrayList<>();
        String page = header;
        boolean hasRecords = false;
        String suffix = "\n" + FENCE;
        for (Map.Entry<String, List<String>> group : groups.entrySet()) {
            List<String> records = group.getValue();
            if (records.isEmpty()) continue;
            String heading = "@@ " + safeField(group.getKey()) + "  (" + records.size() + " 笔) @@";
            String block = FENCE + "diff\n" + heading;
            // Keep a company together when it fits in a fresh message.
            String whole = block + "\n" + String.join(SEPARATOR, records) + suffix;
            if (whole.length() <= MAX_CONTENT && joined(page, whole).length() > MAX_CONTENT
                    && hasRecords) {
                messages.add(page);
                page = "";
            }
            int index = 0;
            int inBlock = 0;
            while (index < records.size()) {
                String addition = (inBlock == 0 ? "\n" : SEPARATOR) + records.get(index);
                if (joined(page, block + addition + suffix).length() <= MAX_CONTENT) {
                    block += addition;
                    index++;
                    inBlock++;
                    continue;
                }
                // Close every fence before sending; never divide a trade.
                if (inBlock > 0) {
                    page = joined(page, block + suffix);
                }
                if (page.isEmpty()) {
                    throw new IllegalArgumentException("Single insider record exceeds Discord content limit");
                }
                messages.add(page);
                page = "";
                block = FENCE + "diff\n" + heading + (index == 0 ? "" : "（续）");
                inBlock = 0;
            }
            page = joined(page, block + suffix);
            hasRecords = true;
        }
        if (hasRecords) messages.add(page);
        return messages;
    }

    private static String joined(String page, String block) {
        return page.isEmpty() ? block : page + "\n\n" + block;
    }

    // Plain-text status/error notifications also need length-safe pagination.
    static List<String> plain(String header, String text) {
        List<String> messages = new ArrayList<>();
        String prefix = header + "\n";
        int limit = MAX_CONTENT - prefix.length();
        if (limit < 2) throw new IllegalArgumentException("Discord header too long");
        String remaining = text.replace('`', 'ˋ');
        while (remaining.length() > limit) {
            int end = safeEnd(remaining, limit);
            int newline = remaining.lastIndexOf('\n', end - 1);
            if (newline > 0) end = newline + 1;
            messages.add(prefix + remaining.substring(0, end));
            remaining = remaining.substring(end);
            prefix = "";
            limit = MAX_CONTENT;
        }
        if (!remaining.isEmpty() || messages.isEmpty()) messages.add(prefix + remaining);
        return messages;
    }

    private static int safeEnd(String text, int end) {
        if (end < text.length() && end > 0 && Character.isHighSurrogate(text.charAt(end - 1))
                && Character.isLowSurrogate(text.charAt(end))) return end - 1;
        return end;
    }
}
