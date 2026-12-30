package com.example;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.dataformat.xml.XmlMapper;
import org.apache.hc.client5.http.classic.methods.HttpGet;
import org.apache.hc.client5.http.impl.classic.CloseableHttpClient;
import org.apache.hc.client5.http.impl.classic.HttpClients;
import org.apache.hc.core5.http.ClassicHttpResponse;
import org.apache.hc.core5.http.HttpEntity;
import org.apache.hc.core5.http.HttpStatus;
import org.apache.hc.core5.http.io.entity.EntityUtils;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.time.LocalDate;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.*;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class StockInsiderBot {

    private static final String SEC_BASE = "https://www.sec.gov/Archives/";
    private static final String TICKER_URL = "https://www.sec.gov/include/ticker.txt";
    private static final String DEFAULT_SEC_USER_AGENT = "SEC4-Insider-Bot AdminContact@example.com";
    private static final String DEFAULT_SEC_CONTACT_EMAIL = "contact@example.com";
    private static final long DEFAULT_MINIMUM_USD = 500_000L;
    private static final int DEFAULT_MAX_LOOKBACK_DAYS = 1;
    private static final boolean DEFAULT_DEBUG = false;
    private static final Duration HTTP_TIMEOUT = Duration.ofSeconds(30);
    private static final Map<String, String> FALLBACK_TICKER_MAP = Map.ofEntries(
            Map.entry("BRKB", "1067983"),
            Map.entry("BRK-B", "1067983"),
            Map.entry("MSFT", "0000789019"),
            Map.entry("ZTS", "0001555285"),
            Map.entry("STZ", "0001593873"));

    private static final InsiderDiagnostics diagnostics = new InsiderDiagnostics();

    public static void main(String[] args) {
        diagnostics.record(InsiderDiagnostics.Event.RUN_STARTED);
        int status = run(args);
        diagnostics.record(status == 0 ? InsiderDiagnostics.Event.RUN_SUCCEEDED : status == 3 ? InsiderDiagnostics.Event.RUN_PARTIAL : InsiderDiagnostics.Event.RUN_FAILED);
        try {
            diagnostics.save(System.getenv("INSIDER_DIAGNOSTIC_FILE"));
        } catch (java.io.IOException | RuntimeException ex) {
            System.err.println("Insider diagnostics write failed");
            status = 1;
        }
        if (status != 0) System.exit(status);
    }

    private static int run(String[] args) {
        try {
            Map<String, String> options = parseOptions(args);
            String tickersArg = firstNonBlank(options.get("tickers"), System.getenv("TICKERS"),
                    options.get("positional"));
            long minimumUsd = parseLong(firstNonBlank(options.get("threshold"), System.getenv("THRESHOLD_USD")),
                    DEFAULT_MINIMUM_USD);
            int maxLookbackDays = parseInt(firstNonBlank(options.get("lookback"), System.getenv("LOOKBACK_DAYS")),
                    DEFAULT_MAX_LOOKBACK_DAYS);
            boolean debug = parseBoolean(firstNonBlank(options.get("debug"), System.getenv("DEBUG")), DEFAULT_DEBUG);
            setDebug(debug);
            logDebug("Debug mode enabled: " + debug);
            logDebug("Configured scan started");

            if (tickersArg == null || tickersArg.isBlank()) {
                System.out.println("No tickers provided. Use --tickers=... or TICKERS env.");
                diagnostics.record(InsiderDiagnostics.Event.CONFIG_INVALID);
                return 1;
            }

            String[] tickers = parseTickers(tickersArg);
            if (tickers.length == 0) {
                System.out.println("No valid tickers found in input.");
                diagnostics.record(InsiderDiagnostics.Event.CONFIG_INVALID);
                return 1;
            }

            Map<String, String> tickerToCik = downloadTickerMapping();
            if (tickerToCik.isEmpty()) {
                System.err.println("Failed to download SEC ticker mapping.");
                return 1;
            }

            Map<String, String> cikToRequestedTicker = new HashMap<>();
            Set<String> ciks = new HashSet<>();
            for (String ticker : tickers) {
                String cik = findCikForTicker(ticker, tickerToCik);
                if (cik != null) {
                    String normalizedCik = cik.replaceFirst("^0+(?!$)", "");
                    ciks.add(normalizedCik);
                    cikToRequestedTicker.put(normalizedCik, ticker);
                    logDebug("Ticker mapping available");
                } else {
                    diagnostics.record(InsiderDiagnostics.Event.TICKER_NOT_MAPPED);
                    System.err.println("Warning: ticker not found in SEC mapping");
                }
            }

            if (ciks.isEmpty()) {
                System.err.println("No valid CIKs found for provided tickers.");
                return 1;
            }

            LocalDate currentDate = LocalDate.now(ZoneId.of("America/New_York"));
            List<String> form4Urls = new ArrayList<>();
            MasterIndex masterIndex = findMasterIndex(currentDate, maxLookbackDays);
            if (masterIndex != null) {
                form4Urls.addAll(parseMasterIdx(masterIndex.content, ciks));
                logDebug("Master index lookup returned " + form4Urls.size() + " Form 4 URLs.");
            } else {
                logDebug("Unable to find a valid SEC master index in the last " + maxLookbackDays + " days.");
            }

            if (form4Urls.isEmpty()) {
                logDebug("No Form 4 URLs in master index. Falling back to SEC browse API...");
                form4Urls.addAll(fetchForm4UrlsFromEdgarBrowse(ciks, maxLookbackDays));
                logDebug("Browse API fallback returned " + form4Urls.size() + " Form 4 XML URLs.");
            }

            if (form4Urls.isEmpty()) {
                if (incompleteCoverage()) throw new IllegalStateException("SEC filing coverage incomplete");
                System.out.println("No matching Form 4 filings found.");
                InsiderDiagnostics.requireNotification(sendNotification(emptyScanMessage(false, maxLookbackDays, minimumUsd, tickers)));
                return 0;
            }

            Map<String, List<AlertEntry>> allRawAlerts = new LinkedHashMap<>();
            Set<String> tickersWithForm4 = new HashSet<>();
            int processedCount = 0;
            int failedCount = 0;
            for (String url : form4Urls) {
                try {
                    String xml = downloadText(url);
                    logDebug("Processing Form 4");
                    if (extractXmlPayload(xml).isBlank()) throw new IllegalStateException("Form 4 payload unavailable");
                    Map<String, List<AlertEntry>> parsed = parseForm4(xml, cikToRequestedTicker);
                    parsed.forEach((ticker, alerts) -> {
                        tickersWithForm4.add(ticker);
                        if (!alerts.isEmpty()) {
                            allRawAlerts.computeIfAbsent(ticker, k -> new ArrayList<>()).addAll(alerts);
                        }
                    });
                    processedCount++;
                } catch (Exception ex) {
                    failedCount++;
                    diagnostics.record(InsiderDiagnostics.Event.FILING_PROCESS_FAILED);
                    System.err.println("Warning: failed to process Form 4");
                }
            }

            if (processedCount == 0 && failedCount > 0) {
                throw new Exception("Failed to process any of the " + failedCount + " Form 4 filings found.");
            }

            Map<String, List<AlertEntry>> aggregatedAlerts = aggregateAlerts(allRawAlerts, minimumUsd);

            Map<String, List<AlertEntry>> filteredAlerts = new LinkedHashMap<>();
            for (String ticker : tickers) {
                if (aggregatedAlerts.containsKey(ticker) && !aggregatedAlerts.get(ticker).isEmpty()) {
                    filteredAlerts.put(ticker, aggregatedAlerts.get(ticker));
                }
            }

            if (filteredAlerts.isEmpty()) {
                if (incompleteCoverage()) throw new IllegalStateException("SEC filing coverage incomplete");
                System.out.println("No matching alerts.");
                InsiderDiagnostics.requireNotification(sendNotification(emptyScanMessage(true, maxLookbackDays, minimumUsd, tickers)));
                return 0;
            }

            List<String> messages = buildGroupedNotification(filteredAlerts);
            InsiderDiagnostics.requireNotification(sendNotification(messages));
            System.out.println("Insider notification delivered.");
            // Partial reporting is not a successful full scan; do not replay the sent pages.
            return incompleteCoverage() ? 3 : 0;
        } catch (InsiderDiagnostics.NotificationDeliveryFailure e) {
            // Never replay a possibly partially delivered multi-page notification.
            diagnostics.record(InsiderDiagnostics.Event.NOTIFICATION_FAILED);
            System.err.println("Insider notification delivery failed or is unverified.");
            return 2;
        } catch (Exception e) {
            System.err.println("Fatal Insider processing error.");
            sendErrorNotification("Insider Bot Error: processing failed; inspect the redacted run diagnostics.");
            return 1;
        }
    }

    private static boolean incompleteCoverage() {
        return diagnostics.observed(InsiderDiagnostics.Event.TICKER_NOT_MAPPED)
                || diagnostics.observed(InsiderDiagnostics.Event.BROWSE_UNAVAILABLE)
                || diagnostics.observed(InsiderDiagnostics.Event.INDEX_PAGE_UNAVAILABLE)
                || diagnostics.observed(InsiderDiagnostics.Event.BROWSE_ENTRY_INVALID)
                || diagnostics.observed(InsiderDiagnostics.Event.FILING_PROCESS_FAILED);
    }

    // ---------- AlertEntry ----------
    static final class AlertEntry {
        final String ownerName;
        final String position;
        final String type;
        final long shares;
        final double price;
        final double amount;
        final boolean is10b51;
        final String transactionDate;
        final long sharesOwnedAfter;
        final boolean holdingChangeInferable;
        final double buyAmount;
        final double sellAmount;
        final double netAmount;
        final long buyShares;
        final long sellShares;
        final long netShares;

        AlertEntry(String ownerName, String position, String type,
                long shares, double price, double amount, boolean is10b51,
                String transactionDate, long sharesOwnedAfter,
                double buyAmount, double sellAmount, double netAmount,
                long buyShares, long sellShares, long netShares, boolean holdingChangeInferable) {
            this.ownerName = ownerName;
            this.position = position;
            this.type = type;
            this.shares = shares;
            this.price = price;
            this.amount = amount;
            this.is10b51 = is10b51;
            this.transactionDate = transactionDate;
            this.sharesOwnedAfter = sharesOwnedAfter;
            this.holdingChangeInferable = holdingChangeInferable;
            this.buyAmount = buyAmount;
            this.sellAmount = sellAmount;
            this.netAmount = netAmount;
            this.buyShares = buyShares;
            this.sellShares = sellShares;
            this.netShares = netShares;
        }
    }

    // ---------- 聚合：同人同日合并，总交易额大于阈值 ----------
    static Map<String, List<AlertEntry>> aggregateAlerts(Map<String, List<AlertEntry>> rawAlerts,
            long threshold) {
        Map<String, List<AlertEntry>> result = new LinkedHashMap<>();
        for (Map.Entry<String, List<AlertEntry>> entry : rawAlerts.entrySet()) {
            String ticker = entry.getKey();
            List<AlertEntry> list = entry.getValue();

            Map<String, Map<String, List<AlertEntry>>> dateOwnerMap = new LinkedHashMap<>();
            for (AlertEntry e : list) {
                dateOwnerMap.computeIfAbsent(e.transactionDate, k -> new LinkedHashMap<>())
                        .computeIfAbsent(e.ownerName, k -> new ArrayList<>())
                        .add(e);
            }

            List<AlertEntry> aggregated = new ArrayList<>();
            for (Map.Entry<String, Map<String, List<AlertEntry>>> dateEntry : dateOwnerMap.entrySet()) {
                for (Map.Entry<String, List<AlertEntry>> ownerEntry : dateEntry.getValue().entrySet()) {
                    List<AlertEntry> trades = ownerEntry.getValue();

                    double totalBuyAmount = 0, totalSellAmount = 0;
                    long totalBuyShares = 0, totalSellShares = 0;
                    String position = trades.get(0).position;
                    long lastOwnedAfter = trades.get(trades.size() - 1).sharesOwnedAfter;
                    boolean allPlan = trades.stream().allMatch(e -> e.is10b51);

                    for (AlertEntry t : trades) {
                        totalBuyAmount += t.buyAmount;
                        totalSellAmount += t.sellAmount;
                        totalBuyShares += t.buyShares;
                        totalSellShares += t.sellShares;
                    }

                    double totalAmount = totalBuyAmount + totalSellAmount;
                    if (totalAmount < threshold) continue;

                    double netAmount = totalBuyAmount - totalSellAmount;
                    long netShares = totalBuyShares - totalSellShares;
                    String type = netAmount > 0 ? "BUY" : "SELL";
                    double weightPrice;
                    long displayShares;
                    if (netAmount > 0) {
                        weightPrice = totalBuyShares > 0 ? totalBuyAmount / totalBuyShares : 0;
                        displayShares = totalBuyShares;
                    } else {
                        weightPrice = totalSellShares > 0 ? totalSellAmount / totalSellShares : 0;
                        displayShares = totalSellShares;
                    }

                    aggregated.add(new AlertEntry(
                            ownerEntry.getKey(), position, type,
                            displayShares, weightPrice, totalAmount, allPlan,
                            dateEntry.getKey(), lastOwnedAfter,
                            totalBuyAmount, totalSellAmount, netAmount,
                            totalBuyShares, totalSellShares, netShares,
                            trades.size() == 1 && trades.get(0).holdingChangeInferable));
                }
            }
            if (!aggregated.isEmpty()) result.put(ticker, aggregated);
        }
        return result;
    }

// ---------- 通知构建 ----------
static List<String> buildGroupedNotification(Map<String, List<AlertEntry>> alertsByTicker) {
    Map<String, List<String>> groups = new LinkedHashMap<>();
    String today = LocalDate.now(ZoneId.of("Pacific/Auckland"))
            .format(DateTimeFormatter.ofPattern("yyyy-MM-dd"));
    String header = "🔔 **Insider Alerts** · " + today;
    for (Map.Entry<String, List<AlertEntry>> tickerEntry : alertsByTicker.entrySet()) {
        List<String> records = new ArrayList<>();
        for (AlertEntry e : tickerEntry.getValue()) {
            StringBuilder msg = new StringBuilder();

            // 日期：MM-DD
            String date = e.transactionDate.isEmpty() ? "N/A"
                    : (e.transactionDate.length() >= 10
                            ? e.transactionDate.substring(5)
                            : e.transactionDate);

            String plan = e.is10b51 ? " [计划]" : "";
            String position = (e.position == null || e.position.isBlank()
                    || "Unknown Position".equals(e.position)) ? "" : "·" + DiscordMessageFormatter.safeField(e.position);

            // 变动百分比
            long beforeShares = e.sharesOwnedAfter - e.netShares;
            String pctStr = "";
            if (e.holdingChangeInferable && beforeShares > 0) {
                double pct = Math.abs(e.netShares) * 100.0 / beforeShares;
                if (pct > 0) {
                    double signed = e.netAmount >= 0 ? pct : -pct;
                    pctStr = String.format("%+.1f%%", signed);
                }
            }
            String pctTail = pctStr.isEmpty() ? "" : "·" + pctStr;

            // 持仓
            String holdingStr;
            if (e.sharesOwnedAfter > 0) {
                double hv = e.sharesOwnedAfter * e.price;
                holdingStr = String.format("该类申报余额 %s≈%s",
                        formatNumber(e.sharesOwnedAfter), formatAmount(hv));
            } else {
                holdingStr = "该类申报余额 N/A";
            }

            // 主行
            String mainLine;
            String tradeDetail = null;
            boolean isMixed = e.buyShares > 0 && e.sellShares > 0;

            if (isMixed) {
                String dirEmoji = e.netAmount > 0 ? "🟢" : (e.netAmount < 0 ? "🔴" : "⚪");
                String dirText  = (e.netAmount != 0) ? "净" : "";
                String netSign  = e.netShares > 0 ? "+" : (e.netShares < 0 ? "-" : "");
                mainLine = String.format("%s%s %s·%s%s%s",
                        dirEmoji, dirText, formatAmount(Math.abs(e.netAmount)),
                        netSign, formatNumber(Math.abs(e.netShares)), pctTail);
                tradeDetail = String.format("买 %s(%s) 卖 %s(%s)",
                        formatNumber(e.buyShares),  formatAmount(e.buyAmount),
                        formatNumber(e.sellShares), formatAmount(e.sellAmount));
            } else if (e.buyShares > 0) {
                mainLine = String.format("🟢 %s·%s@$%.0f%s",
                        formatAmount(e.buyAmount), formatNumber(e.buyShares), e.price, pctTail);
            } else {
                mainLine = String.format("🔴 %s·%s@$%.0f%s",
                        formatAmount(e.sellAmount), formatNumber(e.sellShares), e.price, pctTail);
            }

            // 行前缀: 主动买=绿(+) / 主动卖=红(-) / 10b5-1=灰(空格)
            String p;
            if (e.is10b51)                  p = " ";
            else if ("BUY".equals(e.type))  p = "+";
            else                            p = "-";

            msg.append(p).append(' ').append(DiscordMessageFormatter.safeField(e.ownerName)).append(position).append(plan).append('\n');
            msg.append(p).append(' ').append(mainLine).append('\n');
            if (tradeDetail != null) {
                msg.append(p).append(' ').append(tradeDetail).append('\n');
            }
            msg.append(p).append(' ').append(holdingStr).append('·').append(DiscordMessageFormatter.safeField(date));
            records.add(msg.toString());
        }
        groups.put(tickerEntry.getKey(), records);
    }
    return DiscordMessageFormatter.grouped(header, groups);
}
    // ---------- Form 4 解析 ----------
    static Map<String, List<AlertEntry>> parseForm4(String xml,
            Map<String, String> cikToRequestedTicker) throws Exception {
        Map<String, List<AlertEntry>> alerts = new LinkedHashMap<>();
        String xmlPayload = extractXmlPayload(xml);
        if (xmlPayload.isBlank()) return alerts;

        XmlMapper mapper = new XmlMapper();
        JsonNode root = mapper.readTree(xmlPayload);
        JsonNode issuer = root.path("issuer");
        String rawXmlCik = issuer.path("issuerCik").asText(issuer.path("issuerCIK").asText("Unknown"));
        String normalizedXmlCik = rawXmlCik.replaceFirst("^0+(?!$)", "");
        String ticker = cikToRequestedTicker.getOrDefault(normalizedXmlCik,
                issuer.path("issuerTradingSymbol").asText("Unknown"));

        JsonNode reportingOwner = root.path("reportingOwner");
        if (!isOfficerOrDirector(reportingOwner)) {
            logDebug("Skipping non-officer/director");
            return alerts;
        }
        String ownerName = reportingOwner.path("reportingOwnerId").path("rptOwnerName").asText("Unknown Owner");
        String position = extractPosition(reportingOwner);

        // A P/S row is not a complete holding history. Do not infer the
        // change in ownership if another transaction (including an exercise)
        // appears in this filing, or if the security itself is a derivative.
        JsonNode derivTable = root.path("derivativeTable");
        if (derivTable.isMissingNode()) derivTable = root.path("ownershipDocument").path("derivativeTable");
        boolean hasDerivativeTransactions = !derivTable.path("derivativeTransaction").isMissingNode();

        // 非衍生品表
        JsonNode nonDeriv = root.path("nonDerivativeTable");
        if (nonDeriv.isMissingNode()) nonDeriv = root.path("ownershipDocument").path("nonDerivativeTable");
        if (!nonDeriv.isMissingNode()) {
            JsonNode nonTrans = nonDeriv.path("nonDerivativeTransaction");
            if (!nonTrans.isMissingNode()) {
                Iterable<JsonNode> txList = nonTrans.isArray() ? nonTrans : Collections.singletonList(nonTrans);
                for (JsonNode tx : txList) {
                    boolean singleStockTransaction = !nonTrans.isArray() || nonTrans.size() == 1;
                    AlertEntry entry = processTransaction(tx, ownerName, position, root,
                            singleStockTransaction && !hasDerivativeTransactions);
                    if (entry != null) alerts.computeIfAbsent(ticker, k -> new ArrayList<>()).add(entry);
                }
            }
        }

        // 衍生品表
        if (!derivTable.isMissingNode()) {
            JsonNode derivTrans = derivTable.path("derivativeTransaction");
            if (!derivTrans.isMissingNode()) {
                Iterable<JsonNode> txList = derivTrans.isArray() ? derivTrans : Collections.singletonList(derivTrans);
                for (JsonNode tx : txList) {
                    AlertEntry entry = processTransaction(tx, ownerName, position, root, false);
                    if (entry != null) alerts.computeIfAbsent(ticker, k -> new ArrayList<>()).add(entry);
                }
            }
        }

        return alerts;
    }

    private static boolean detectPlanTrade(JsonNode transaction, JsonNode docRoot) {
    // 收集 transactionCoding 上挂的 footnoteId（可能单条或数组）
    JsonNode fnRef = transaction.path("transactionCoding").path("footnoteId");
    Set<String> ids = new HashSet<>();
    if (fnRef.isArray()) {
        for (JsonNode n : fnRef) {
            String id = n.path("id").asText(n.path("_id").asText(""));
            if (!id.isBlank()) ids.add(id);
        }
    } else if (!fnRef.isMissingNode()) {
        String id = fnRef.path("id").asText(fnRef.path("_id").asText(""));
        if (!id.isBlank()) ids.add(id);
    }
    if (ids.isEmpty() || docRoot == null) return false;

    JsonNode footnotesNode = docRoot.path("footnotes");
    if (footnotesNode.isMissingNode()) return false;
    JsonNode fnNode = footnotesNode.path("footnote");
    Iterable<JsonNode> list = fnNode.isArray() ? fnNode : Collections.singletonList(fnNode);
    for (JsonNode fn : list) {
        String id = fn.path("id").asText(fn.path("_id").asText(""));
        if (!ids.contains(id)) continue;
        String text = fn.path("").asText(fn.asText("")).toLowerCase(Locale.ROOT);
        if (text.contains("10b5-1") || text.contains("rule 10b5")) return true;
    }
    return false;
}
    private static AlertEntry processTransaction(JsonNode transaction, String ownerName, String position,
            JsonNode docRoot, boolean holdingChangeInferable) {
        String code = transaction.path("transactionCoding").path("transactionCode").asText();
        if (!"P".equals(code) && !"S".equals(code)) return null;

            logDebug("Transaction coding inspected");

        if (!transaction.path("exerciseDate").isMissingNode() &&
                !transaction.path("exerciseDate").asText().isBlank()) return null;

        if (isSellToCover(transaction, docRoot)) return null;

        long shares = extractLong(transaction, "transactionAmounts.transactionShares");
        double price = extractDouble(transaction, "transactionAmounts.transactionPricePerShare");
        if (shares <= 0 || price <= 0) return null;

        double amount = shares * price;
        String type = "P".equals(code) ? "BUY" : "SELL";
        JsonNode planNode = transaction.path("transactionCoding").path("is10b5-1Transaction");
        String planText = planNode.isMissingNode() ? ""
                : (planNode.isObject() ? planNode.path("value").asText("") : planNode.asText(""));
        boolean isPlan = detectPlanTrade(transaction, docRoot);
        String transactionDate = extractText(transaction, "transactionDate", "");
        if (!transactionDate.isEmpty() && transactionDate.length() >= 10)
            transactionDate = transactionDate.substring(0, 10);

        long sharesOwnedAfter = extractLong(transaction, "postTransactionAmounts.sharesOwnedFollowingTransaction");
        if (sharesOwnedAfter <= 0)
            sharesOwnedAfter = extractLong(transaction, "sharesOwnedFollowingTransaction");

        double buyAmount = "BUY".equals(type) ? amount : 0;
        double sellAmount = "SELL".equals(type) ? amount : 0;
        long buyShares = "BUY".equals(type) ? shares : 0;
        long sellShares = "SELL".equals(type) ? shares : 0;

        return new AlertEntry(ownerName, position, type,
                shares, price, amount, isPlan,
                transactionDate, sharesOwnedAfter,
                buyAmount, sellAmount, buyAmount - sellAmount,
                buyShares, sellShares, buyShares - sellShares, holdingChangeInferable && sharesOwnedAfter > 0);
    }

    // ---------- Sell-to-cover 检测 ----------
    private static boolean isSellToCover(JsonNode transaction, JsonNode docRoot) {
        String[] paths = {"footnote", "footnotes", "remarks", "transactionText", "explanatoryText"};
        for (String p : paths) {
            if (containsSellToCoverText(extractText(transaction, p, ""))) return true;
        }

        Set<String> referencedIds = new HashSet<>();
        collectFootnoteIds(transaction, referencedIds);
        logDebug("Transaction footnotes inspected");

        if (!referencedIds.isEmpty() && docRoot != null) {
            JsonNode footnotesNode = docRoot.path("footnotes");
            if (!footnotesNode.isMissingNode()) {
                JsonNode fnNode = footnotesNode.path("footnote");
                Iterable<JsonNode> fnList = fnNode.isArray() ? fnNode : Collections.singletonList(fnNode);
                for (JsonNode fn : fnList) {
                    String id = fn.path("id").asText(fn.path("_id").asText(""));
                    String text = fn.path("").asText(fn.asText(""));
                    logDebug("Footnote inspected");
                    if (referencedIds.contains(id) && containsSellToCoverText(text)) return true;
                }
            }
        }
        return false;
    }

    private static boolean containsSellToCoverText(String raw) {
        String t = raw.toLowerCase(Locale.ROOT);
        return t.contains("sell to cover") || t.contains("sell-to-cover")
                || t.contains("tax withholding") || t.contains("satisfy tax")
                || t.contains("satisfy withholding") || t.contains("withhold")
                || t.contains("tax obligation") || t.contains("net settlement")
                || (t.contains("rsu") && (t.contains("tax") || t.contains("vest")));
    }

    private static void collectFootnoteIds(JsonNode node, Set<String> ids) {
        if (node == null || node.isMissingNode()) return;
        if (node.isObject()) {
            JsonNode fnId = node.path("footnoteId");
            if (!fnId.isMissingNode()) {
                String id = fnId.path("id").asText(fnId.path("_id").asText(fnId.asText("")));
                if (!id.isBlank()) ids.add(id);
            }
            node.fields().forEachRemaining(e -> collectFootnoteIds(e.getValue(), ids));
        } else if (node.isArray()) {
            node.forEach(child -> collectFootnoteIds(child, ids));
        }
    }

    // ---------- 辅助方法 ----------
    private static boolean isTruthy(JsonNode node) {
        if (node == null || node.isMissingNode()) return false;
        String direct = node.asText("");
        if ("true".equalsIgnoreCase(direct) || "1".equals(direct)) return true;
        String val = node.path("value").asText("");
        return "true".equalsIgnoreCase(val) || "1".equals(val);
    }

    private static boolean isOfficerOrDirector(JsonNode reportingOwner) {
        JsonNode rel = reportingOwner.path("reportingOwnerRelationship");
        if (rel.isMissingNode()) return false;
        return isTruthy(rel.path("isDirector")) || isTruthy(rel.path("isOfficer"));
    }

    private static String extractPosition(JsonNode reportingOwner) {
        JsonNode rel = reportingOwner.path("reportingOwnerRelationship");
        List<String> titles = new ArrayList<>();
        appendIfPresent(rel, "officerTitle", titles);
        appendIfPresent(rel, "directorTitle", titles);
        appendIfPresent(rel, "otherTitle", titles);
        if (!titles.isEmpty()) return String.join(", ", titles);
        String alt = rel.path("relationshipTitle").asText();
        if (!alt.isBlank()) return alt;
        alt = reportingOwner.path("reportingOwnerId").path("rptOwnerTitle").asText();
        return alt.isBlank() ? "Unknown Position" : alt;
    }

    private static void appendIfPresent(JsonNode rel, String field, List<String> titles) {
        JsonNode node = rel.path(field);
        if (!node.isMissingNode() && !node.asText().isBlank()) titles.add(node.asText().trim());
    }

    private static long extractLong(JsonNode root, String path) {
        JsonNode node = nodeAt(root, path);
        if (node.isNumber()) return node.asLong(0);
        if (node.isTextual() && !node.asText().isBlank()) return parseLongSafely(node.asText());
        JsonNode val = node.path("value");
        if (!val.isMissingNode() && !val.isNull()) {
            if (val.isNumber()) return val.asLong(0);
            if (val.isTextual() && !val.asText().isBlank()) return parseLongSafely(val.asText());
        }
        return 0;
    }

    private static double extractDouble(JsonNode root, String path) {
        JsonNode node = nodeAt(root, path);
        if (node.isNumber()) return node.asDouble(0.0);
        if (node.isTextual() && !node.asText().isBlank()) return parseDoubleSafely(node.asText());
        JsonNode val = node.path("value");
        if (!val.isMissingNode() && !val.isNull()) {
            if (val.isNumber()) return val.asDouble(0.0);
            if (val.isTextual() && !val.asText().isBlank()) return parseDoubleSafely(val.asText());
        }
        return 0.0;
    }

    private static String extractText(JsonNode root, String path, String fallback) {
        JsonNode node = nodeAt(root, path);
        if (!node.isMissingNode() && !node.asText().isBlank()) return node.asText();
        JsonNode val = node.path("value");
        if (!val.isMissingNode() && !val.asText().isBlank()) return val.asText();
        return fallback;
    }

    private static JsonNode nodeAt(JsonNode root, String path) {
        JsonNode node = root;
        for (String part : path.split("\\.")) node = node.path(part);
        return node;
    }

    private static long parseLongSafely(String text) {
        try { return (long) Double.parseDouble(text.replaceAll("[^0-9.\\-]", "")); }
        catch (NumberFormatException e) { return 0; }
    }

    private static double parseDoubleSafely(String text) {
        try { return Double.parseDouble(text.replaceAll("[^0-9.\\-]", "")); }
        catch (NumberFormatException e) { return 0.0; }
    }

    private static String formatNumber(long num) {
        if (num >= 1_000_000) return String.format("%.1fM", num / 1_000_000.0);
        if (num >= 1_000) return String.format("%.1fK", num / 1_000.0);
        return Long.toString(num);
    }

    private static String formatAmount(double amount) {
        if (amount >= 1_000_000) return String.format("$%.1fM", amount / 1_000_000.0);
        if (amount >= 1_000) return String.format("$%.1fK", amount / 1_000.0);
        return String.format("$%.0f", amount);
    }

    // ---------- 网络 / 通知 ----------
    private static Map<String, String> parseOptions(String[] args) {
        Map<String, String> options = new HashMap<>();
        String positional = null;
        for (String arg : args) {
            if (arg == null || arg.isBlank()) continue;
            if (arg.startsWith("--")) {
                String normalized = arg.substring(2);
                String[] parts = normalized.split("=", 2);
                if (parts.length == 2) options.put(parts[0].toLowerCase(Locale.ROOT), parts[1]);
                else options.put(parts[0].toLowerCase(Locale.ROOT), "true");
            } else if (positional == null) positional = arg;
        }
        options.put("positional", positional);
        return options;
    }

    private static String firstNonBlank(String... values) {
        for (String v : values) if (v != null && !v.isBlank()) return v;
        return null;
    }

    private static boolean debugEnabled = DEFAULT_DEBUG;
    private static void setDebug(boolean enabled) { debugEnabled = enabled; }
    private static void logDebug(String msg) { if (debugEnabled) System.out.println("DEBUG: " + msg); }

    private static long parseLong(String value, long fallback) {
        try { if (value != null && !value.isBlank()) return Long.parseLong(value.trim()); }
        catch (NumberFormatException ignored) {}
        return fallback;
    }

    private static int parseInt(String value, int fallback) {
        try { if (value != null && !value.isBlank()) return Integer.parseInt(value.trim()); }
        catch (NumberFormatException ignored) {}
        return fallback;
    }

    private static boolean parseBoolean(String value, boolean fallback) {
        if (value == null || value.isBlank()) return fallback;
        String v = value.trim().toLowerCase(Locale.ROOT);
        return !(v.equals("false") || v.equals("0") || v.equals("no") || v.equals("off"));
    }

    static String[] parseTickers(String tickersArg) {
        return Arrays.stream(tickersArg.split(",")).map(String::trim).filter(s -> !s.isEmpty())
                .map(s -> s.toUpperCase(Locale.ROOT)).distinct().toArray(String[]::new);
    }

    private static Map<String, String> downloadTickerMapping() {
        Map<String, String> map = new HashMap<>();
        try {
            String content = downloadText(TICKER_URL);
            if (content != null && !content.isBlank()) {
                for (String line : content.split("\\R")) {
                    String[] parts = line.trim().split("\\t");
                    if (parts.length == 2) map.put(parts[0].toUpperCase(Locale.ROOT), parts[1]);
                }
            }
        } catch (Exception e) { /* fallback is recorded below */ }
        if (map.isEmpty()) { diagnostics.record(InsiderDiagnostics.Event.TICKER_MAPPING_FALLBACK); map.putAll(FALLBACK_TICKER_MAP); }
        return map;
    }

    private static String findCikForTicker(String ticker, Map<String, String> tickerToCik) {
        String clean = ticker.toUpperCase(Locale.ROOT).replaceAll("[^A-Z0-9]", "");
        if (clean.isBlank()) return null;
        for (Map.Entry<String, String> e : tickerToCik.entrySet())
            if (e.getKey().toUpperCase(Locale.ROOT).replaceAll("[^A-Z0-9]", "").equals(clean)) return e.getValue();
        for (Map.Entry<String, String> e : FALLBACK_TICKER_MAP.entrySet())
            if (e.getKey().toUpperCase(Locale.ROOT).replaceAll("[^A-Z0-9]", "").equals(clean)) return e.getValue();
        return null;
    }

    private static MasterIndex findMasterIndex(LocalDate startDate, int maxLookbackDays) {
        LocalDate date = startDate;
        StringBuilder content = new StringBuilder();
        LocalDate found = null;
        for (int i = 0; i < maxLookbackDays; i++) {
            String dateStr = date.format(DateTimeFormatter.ofPattern("yyyyMMdd"));
            String url = SEC_BASE + "edgar/daily-index/" + date.getYear() + "/QTR" +
                    ((date.getMonthValue() - 1) / 3 + 1) + "/master." + dateStr + ".idx";
            try {
                String idx = downloadText(url);
                if (idx != null && !idx.isBlank()) {
                    content.append(idx);
                    if (found == null) found = date;
                }
            } catch (Exception ignored) { diagnostics.record(InsiderDiagnostics.Event.MASTER_INDEX_UNAVAILABLE); }
            date = date.minusDays(1);
        }
        return content.length() > 0 && found != null
                ? new MasterIndex(found.format(DateTimeFormatter.ofPattern("yyyyMMdd")), content.toString())
                : null;
    }

    private static String downloadText(String url) throws Exception {
        Exception lastEx = null;
        for (int i = 0; i < 3; i++) {
            try (CloseableHttpClient client = HttpClients.createDefault()) {
                HttpGet get = new HttpGet(url);
                get.setHeader("User-Agent", firstNonBlank(System.getenv("SEC_USER_AGENT"), DEFAULT_SEC_USER_AGENT));
                get.setHeader("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8");
                get.setHeader("From", firstNonBlank(System.getenv("SEC_CONTACT_EMAIL"), DEFAULT_SEC_CONTACT_EMAIL));
                try (ClassicHttpResponse resp = client.execute(get)) {
                    if (resp.getCode() == HttpStatus.SC_OK) return EntityUtils.toString(resp.getEntity());
                    else if (resp.getCode() == 403 || resp.getCode() == 404) throw new Exception("HTTP " + resp.getCode());
                    else lastEx = new Exception("HTTP " + resp.getCode());
                }
            } catch (Exception e) {
                lastEx = e;
                if (i < 2) Thread.sleep(1000);
            }
        }
        diagnostics.record(InsiderDiagnostics.Event.HTTP_RETRY_EXHAUSTED);
        throw lastEx != null ? lastEx : new Exception("SEC download failed");
    }

    static List<String> parseMasterIdx(String content, Set<String> ciks) {
        Set<String> urls = new LinkedHashSet<>();
        for (String line : content.split("\\R")) {
            if (line.isBlank() || line.startsWith("CIK|") || line.startsWith("-----")) continue;
            String[] parts = line.split("\\|", 6);
            if (parts.length < 5) continue;
            String cik = parts[0].trim().replaceFirst("^0+(?!$)", "");
            String formType = parts[2].trim();
            if (ciks.contains(cik) && (formType.equals("4") || formType.equals("4/A")))
                urls.add(SEC_BASE + parts[4].trim());
        }
        return new ArrayList<>(urls);
    }

    private static List<String> fetchForm4UrlsFromEdgarBrowse(Set<String> ciks, int maxDays) {
        Set<String> urls = new LinkedHashSet<>();
        for (String cik : ciks) {
            try {
                String atom = downloadText("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK="
                        + cik + "&type=4&owner=include&count=100&output=atom");
                if (atom != null) urls.addAll(parseBrowseEdgarAtom(atom, maxDays));
            } catch (Exception e) { diagnostics.record(InsiderDiagnostics.Event.BROWSE_UNAVAILABLE); }
        }
        return new ArrayList<>(urls);
    }

    static List<String> parseBrowseEdgarAtom(String atom, int maxDays) {
        Set<String> urls = new LinkedHashSet<>();
        LocalDate threshold = LocalDate.now(ZoneId.of("America/New_York")).minusDays(maxDays);
        Pattern entry = Pattern.compile("<entry>(.*?)</entry>", Pattern.DOTALL);
        Pattern datePat = Pattern.compile("<filing-date>(.*?)</filing-date>");
        Pattern hrefPat = Pattern.compile("<filing-href>(.*?)</filing-href>");
        Matcher m = entry.matcher(atom);
        while (m.find()) {
            String e = m.group(1);
            Matcher dm = datePat.matcher(e);
            Matcher hm = hrefPat.matcher(e);
            if (!dm.find()) {
                diagnostics.record(InsiderDiagnostics.Event.BROWSE_ENTRY_INVALID);
                continue;
            }
            try {
                LocalDate d = LocalDate.parse(dm.group(1).trim());
                if (!d.isBefore(threshold)) {
                    String submissionUrl = hm.find() ? submissionFromIndexUrl(hm.group(1).trim()) : null;
                    if (submissionUrl != null) urls.add(submissionUrl);
                    else diagnostics.record(InsiderDiagnostics.Event.BROWSE_ENTRY_INVALID);
                }
            } catch (Exception ignored) { diagnostics.record(InsiderDiagnostics.Event.BROWSE_ENTRY_INVALID); }
        }
        return new ArrayList<>(urls);
    }

    // The SEC filing index exposes the complete submission text alongside the
    // individual documents. The primary XML has no mandated filename (it may
    // be ownership.xml, doc4.xml, etc.) and may not be the first document.
    // Derive the canonical text link only for a validated SEC accession URL.
    static String submissionFromIndexUrl(String indexUrl) {
        if (indexUrl == null || indexUrl.isBlank()) return null;
        try {
            URI uri = URI.create("https://www.sec.gov").resolve(indexUrl);
            if (!"https".equalsIgnoreCase(uri.getScheme()) || !"www.sec.gov".equalsIgnoreCase(uri.getHost())
                    || uri.getUserInfo() != null || uri.getPort() != -1
                    || uri.getRawQuery() != null || uri.getRawFragment() != null) return null;
            Matcher m = Pattern.compile("^/Archives/edgar/data/(\\d+)/(\\d{18})/(\\d{10}-\\d{2}-\\d{6})-index\\.html?$")
                    .matcher(uri.getRawPath());
            if (!m.matches() || !m.group(2).equals(m.group(3).replace("-", ""))) return null;
            return SEC_BASE + "edgar/data/" + m.group(1) + "/" + m.group(2) + "/" + m.group(3) + ".txt";
        } catch (IllegalArgumentException ex) {
            return null;
        }
    }

    private static String extractXmlPayload(String raw) {
        if (raw == null) return "";
        // A complete SEC submission may contain supporting XML before the
        // Form 4. Select the ownership document, not the first XML block.
        Matcher m = Pattern.compile("<ownershipDocument(?:\\s[^>]*)?>.*?</ownershipDocument>", Pattern.DOTALL).matcher(raw);
        String clean = m.find() ? m.group() : "";
        clean = clean.replaceAll("[\\x00-\\x08\\x0B\\x0C\\x0E-\\x1F]", "")
                .replaceAll("&(?!(amp|apos|quot|lt|gt|#\\d+);)", "&amp;")
                .replaceAll("</\\s+", "</")
                .replaceAll("<\\s+(?=[a-zA-Z_/?!])", "<");
        return clean.trim();
    }

    private static boolean sendNotification(String msg) {
        return sendNotification(DiscordMessageFormatter.plain("**Insider Alert**", msg));
    }

    private static boolean sendNotification(List<String> messages) {
        String discord = System.getenv("DISCORD_WEBHOOK_URL");
        if (discord == null || discord.isBlank()) { diagnostics.record(InsiderDiagnostics.Event.NOTIFICATION_NOT_CONFIGURED); return false; }
        return sendDiscordMessages(discord, messages);
    }

    private static void sendErrorNotification(String err) {
        String discord = System.getenv("DISCORD_WEBHOOK_URL");
        if (discord != null && !discord.isBlank()) {
            sendDiscordMessages(discord, DiscordMessageFormatter.plain("**Insider Bot Error**", err));
        }
    }

    static boolean sendDiscordMessages(String url, List<String> messages) {
        boolean ok = true;
        for (String content : messages) {
            if (!sendSingle(url, content)) ok = false;
            if (Thread.currentThread().isInterrupted()) return false;
        }
        return ok;
    }

    private static boolean sendSingle(String url, String content) {
        try {
            if (content.length() > DiscordMessageFormatter.MAX_CONTENT) {
                diagnostics.record(InsiderDiagnostics.Event.NOTIFICATION_REJECTED);
                System.err.println("Discord message exceeds content limit");
                return false;
            }
            String json = new ObjectMapper().writeValueAsString(Map.of(
                    "content", content, "allowed_mentions", Map.of("parse", List.of())));
            HttpClient client = HttpClient.newBuilder().connectTimeout(HTTP_TIMEOUT).build();
            HttpRequest req = HttpRequest.newBuilder()
                    .uri(URI.create(url))
                    .timeout(HTTP_TIMEOUT)
                    .header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofString(json))
                    .build();
            HttpResponse<String> resp = client.send(req, HttpResponse.BodyHandlers.ofString());
            if (resp.statusCode() >= 200 && resp.statusCode() < 300) return true;
            diagnostics.record(InsiderDiagnostics.Event.NOTIFICATION_REJECTED);
            System.err.println("Discord webhook returned HTTP " + resp.statusCode());
            return false;
        } catch (InterruptedException e) {
            diagnostics.record(InsiderDiagnostics.Event.NOTIFICATION_INTERRUPTED);
            Thread.currentThread().interrupt();
            return false;
        } catch (Exception e) {
            diagnostics.record(InsiderDiagnostics.Event.NOTIFICATION_FAILED);
            System.err.println("Discord webhook failed");
            return false;
        }
    }

    static String emptyScanMessage(boolean foundFilings, int days, long minimumUsd, String[] tickers) {
        String window = days + (days == 1 ? " day" : " days");
        String result = foundFilings
                ? String.format(Locale.US, "Form 4 filings found. No qualifying purchases or sales reached the USD %,d alert threshold.", minimumUsd)
                : "No Form 4 filings found for " + String.join(", ", tickers) + ".";
        return result + " Lookback period of " + window + ".";
    }

    private static class MasterIndex {
        final String indexDate;
        final String content;
        MasterIndex(String d, String c) { indexDate = d; content = c; }
    }
}
