package com.example;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

public final class DiscordMessageFormatterTest {
    private static final String HEADER = "🔔 **Insider Alerts** · 2026-12-01";
    private static final String FENCE = "```";

    public static void main(String[] args) {
        Map<String, List<String>> groups = new LinkedHashMap<>();
        groups.put("AAPL", records("AAPL", 1));
        groups.put("AMZN", records("AMZN", 30));
        groups.put("DHR", records("DHR", 2));
        groups.put("HD", records("HD", 1));
        groups.put("TEAM", records("TEAM", 4));
        groups.put("TTD", records("TTD", 1));
        List<String> pages = DiscordMessageFormatter.grouped(HEADER, groups);
        check(pages.size() > 1, "Expected pagination");
        for (int i = 0; i < pages.size(); i++) {
            String page = pages.get(i);
            check(page.length() <= 2000, "Message too long");
            check(i == 0 ? page.startsWith(HEADER + "\n\n" + FENCE + "diff\n")
                    : page.startsWith(FENCE + "diff\n") && !page.contains(HEADER),
                    "Header must appear only on first page");
            check(page.endsWith(FENCE), "Unclosed fence");
            int openingFences = 0;
            int closingFences = 0;
            boolean inFence = false;
            for (String line : page.split("\n")) {
                if (line.equals(FENCE + "diff")) {
                    check(!inFence, "Nested fence");
                    inFence = true;
                    openingFences++;
                } else if (line.equals(FENCE)) {
                    check(inFence, "Unexpected closing fence");
                    inFence = false;
                    closingFences++;
                } else if (line.startsWith("@@") || line.contains("持 ")) {
                    check(inFence, "Trade outside code block");
                }
            }
            check(!inFence, "Unbalanced fence");
            check(openingFences >= 1 && openingFences == closingFences, "Each company block must close");
        }
        Map<String, List<String>> compactGroups = new LinkedHashMap<>();
        for (String ticker : List.of("WM", "WMB", "WMT")) {
            compactGroups.put(ticker, records(ticker, 1));
        }
        List<String> compactPages = DiscordMessageFormatter.grouped(HEADER, compactGroups);
        check(compactPages.size() == 1, "Compact screenshot fixture should fit one page");
        String compactPage = compactPages.get(0);
        String boundary = FENCE + "\n\n" + FENCE + "diff\n@@ ";
        check(compactPage.contains(boundary + "WMB"), "Missing independent WM/WMB blocks");
        check(compactPage.contains(boundary + "WMT"), "Missing independent WMB/WMT blocks");
        check(compactPage.split(FENCE + "diff", -1).length - 1 == 3, "One block per company");

        Map<String, List<String>> packedGroups = new LinkedHashMap<>();
        packedGroups.put("FIRST", List.of("a".repeat(900)));
        packedGroups.put("SECOND", List.of("b".repeat(700), "c".repeat(700)));
        List<String> packed = DiscordMessageFormatter.grouped(HEADER, packedGroups);
        check(packed.size() == 2, "Whole company should move to next message");
        check(!packed.get(0).contains("@@ SECOND"), "Company unnecessarily split");
        check(packed.get(1).contains("@@ SECOND") && packed.get(1).contains("b".repeat(700))
                && packed.get(1).contains("c".repeat(700)), "Company records missing");
        check(!packed.get(1).contains("（续）"), "Unnecessary continuation marker");

        Map<String, List<String>> mixed = new LinkedHashMap<>();
        mixed.put("EMPTY", List.of());
        mixed.put("LONG", List.of("a".repeat(1100), "b".repeat(1100)));
        mixed.put("LAST", List.of("c".repeat(200)));
        List<String> mixedPages = DiscordMessageFormatter.grouped(HEADER, mixed);
        check(mixedPages.size() == 2, "Long company should split at trade boundary");
        check(mixedPages.get(0).contains("@@ LONG") && !mixedPages.get(0).contains("@@ EMPTY"),
                "Unexpected empty company");
        check(mixedPages.get(1).contains("@@ LONG  (2 笔) @@（续）")
                && mixedPages.get(1).contains(boundary + "LAST"), "Missing continuation or next company block");
        check(mixedPages.get(0).contains("a".repeat(1100)) && mixedPages.get(1).contains("b".repeat(1100)),
                "Long company trades split or lost");
        check(mixedPages.stream().allMatch(p -> p.length() <= 2000 && p.endsWith(FENCE)), "Invalid page");
        String joined = String.join("\n", pages);
        check(joined.indexOf(HEADER) == 0 && joined.lastIndexOf(HEADER) == 0, "Duplicate alert title");
        check(joined.contains("（续）"), "Missing continuation marker");
        for (List<String> group : groups.values()) {
            for (String record : group) {
                check(joined.indexOf(record) >= 0, "Missing or split record");
                check(joined.indexOf(record) == joined.lastIndexOf(record), "Duplicated record");
            }
        }
        check(DiscordMessageFormatter.grouped(HEADER, Map.of()).isEmpty(), "Empty group");
        String single = records("SINGLE", 1).get(0);
        check(DiscordMessageFormatter.grouped(HEADER, Map.of("SINGLE", List.of(single))).size() == 1,
                "Short notification should fit");
        String heading = "@@ LIMIT  (1 笔) @@";
        int room = 2000 - (HEADER + "\n\n" + FENCE + "diff\n" + heading + "\n\n" + FENCE).length();
        String exact = "x".repeat(room);
        check(DiscordMessageFormatter.grouped(HEADER, Map.of("LIMIT", List.of(exact))).get(0).length() == 2000,
                "Exact limit should fit");
        String dirty = "CEO\n" + FENCE + "diff\r\t" + "😀".repeat(300);
        String clean = DiscordMessageFormatter.safeField(dirty);
        check(!clean.contains(FENCE) && !clean.contains("\n") && clean.length() <= 300,
                "Unsafe SEC field");
        check(!Character.isHighSurrogate(clean.charAt(clean.length() - 2)), "Broken emoji in field");
        String longPlain = "😀".repeat(3500);
        List<String> plain = DiscordMessageFormatter.plain(HEADER, longPlain);
        StringBuilder reconstructed = new StringBuilder();
        for (int i = 0; i < plain.size(); i++) {
            String page = plain.get(i);
            check(page.length() <= 2000, "Plain message too long");
            check(!Character.isHighSurrogate(page.charAt(page.length() - 1)), "Broken emoji in page");
            check(i == 0 ? page.startsWith(HEADER + "\n") : !page.contains(HEADER),
                    "Plain header must appear only on first page");
            reconstructed.append(i == 0 ? page.substring(HEADER.length() + 1) : page);
        }
        check(longPlain.contentEquals(reconstructed), "Plain text lost");
        System.out.println("DiscordMessageFormatter regression tests passed");
    }

    private static List<String> records(String ticker, int n) {
        List<String> list = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            String prefix = i % 3 == 0 ? "+ " : i % 3 == 1 ? "- " : "  ";
            list.add(prefix + ticker + "-owner-" + i + "·" + "Senior Vice President ".repeat(5)
                    + "\n" + prefix + "🟢 $1.9M·13.4K@$142·+3.4%"
                    + "\n" + prefix + "持 409.9K≈$58.4M·11-24");
        }
        return list;
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
