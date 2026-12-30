package com.example;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.dataformat.xml.XmlMapper;
import com.sun.net.httpserver.HttpServer;
import org.apache.hc.client5.http.classic.methods.HttpGet;
import org.apache.hc.client5.http.impl.classic.CloseableHttpClient;
import org.apache.hc.client5.http.impl.classic.HttpClients;
import org.apache.hc.core5.http.ClassicHttpResponse;
import org.apache.hc.core5.http.io.entity.EntityUtils;

import java.io.ByteArrayOutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.zip.GZIPOutputStream;

/** Offline compatibility checks for the dependency APIs used by StockInsiderBot. */
public final class DependencyCompatibilityTest {
    public static void main(String[] args) throws Exception {
        var symbols = StockInsiderBot.parseTickers(" synth, FICT, SYNTH, ,fict");
        check(java.util.Arrays.equals(symbols, new String[]{"SYNTH", "FICT"}), "Preserve first occurrence of each symbol");
        String missing = StockInsiderBot.emptyScanMessage(false, 1, 2476, symbols);
        check(missing.contains("No Form 4 filings found for SYNTH, FICT.") && missing.endsWith("1 day."), "Missing filing status");
        String filtered = StockInsiderBot.emptyScanMessage(true, 7, 2476, symbols);
        check(filtered.contains("filings found") && filtered.contains("USD 2,476") && filtered.contains("7 days")
                && !filtered.contains("today"), "A filtered scan must not claim no trading today");
        String xml = """
                <ownershipDocument><issuer><issuerCik>0000000123</issuerCik>
                <issuerTradingSymbol>TEST</issuerTradingSymbol></issuer>
                <reportingOwner><reportingOwnerId><rptOwnerName>Test Owner</rptOwnerName>
                </reportingOwnerId></reportingOwner><nonDerivativeTable>
                <nonDerivativeTransaction><transactionAmounts><transactionShares>
                <value>150</value></transactionShares></transactionAmounts></nonDerivativeTransaction>
                </nonDerivativeTable></ownershipDocument>
                """;
        ObjectMapper jsonMapper = new ObjectMapper();
        String message = "Test notification — \"quoted\"";
        String json = jsonMapper.writeValueAsString(Map.of(
                "content", message, "allowed_mentions", Map.of("parse", List.of())));
        JsonNode payload = jsonMapper.readTree(json);
        check(message.equals(payload.path("content").asText()), "JSON content round-trip changed");
        check(payload.path("allowed_mentions").path("parse").isArray()
                && payload.path("allowed_mentions").path("parse").isEmpty(), "Mentions must remain disabled");

        ByteArrayOutputStream compressed = new ByteArrayOutputStream();
        try (GZIPOutputStream gzip = new GZIPOutputStream(compressed)) {
            gzip.write(xml.getBytes(StandardCharsets.UTF_8));
        }
        byte[] body = compressed.toByteArray();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/form4", exchange -> {
            try {
                exchange.getResponseHeaders().set("Content-Type", "application/xml; charset=UTF-8");
                exchange.getResponseHeaders().set("Content-Encoding", "gzip");
                exchange.sendResponseHeaders(200, body.length);
                exchange.getResponseBody().write(body);
            } finally {
                exchange.close();
            }
        });
        server.start();
        try (CloseableHttpClient client = HttpClients.createDefault()) {
            String url = "http://127.0.0.1:" + server.getAddress().getPort() + "/form4";
            try (ClassicHttpResponse response = client.execute(new HttpGet(url))) {
                check(response.getCode() == 200, "HTTP request failed");
                String decoded = EntityUtils.toString(response.getEntity());
                check(xml.equals(decoded), "Compressed HTTP body changed");
                JsonNode form = new XmlMapper().readTree(decoded);
                check("0000000123".equals(form.path("issuer").path("issuerCik").asText()), "CIK changed");
                check("TEST".equals(form.path("issuer").path("issuerTradingSymbol").asText()), "Ticker changed");
                check(form.path("nonDerivativeTable").path("nonDerivativeTransaction")
                        .path("transactionAmounts").path("transactionShares").path("value").asInt() == 150,
                        "Share count changed");
            }
        } finally {
            server.stop(0);
        }
        testMasterIndexSelectsOnlyForm4();
        testSubmissionDocumentPaths();
        testProductionForm4Parser();
        testExerciseSaleDoesNotImplyLiquidation();
        testNotificationFailureWithoutExternalSend();
        testInvalidConfigFailsWithRedactedDiagnostics();
        System.out.println("Dependency compatibility and Form 4 workflow tests passed");
    }

    // SEC index form names are exact: 40-F, 424B5 and 497 are not
    // insider ownership reports. Treating them as Form 4 creates false
    // filing-processing failures and can mark a valid scan as partial.
    private static void testMasterIndexSelectsOnlyForm4() {
        String index = """
                CIK|Company Name|Form Type|Date Filed|Filename
                000123|Synthetic|4|2026-12-28|edgar/data/123/four.txt
                123|Synthetic|4/A|2026-12-28|edgar/data/123/amend.txt
                123|Synthetic|40-F|2026-12-28|edgar/data/123/annual.txt
                123|Synthetic|40-F/A|2026-12-28|edgar/data/123/annual-amend.txt
                123|Synthetic|424B5|2026-12-28|edgar/data/123/prospectus.txt
                123|Synthetic|497|2026-12-28|edgar/data/123/fund.txt
                321|Other|4|2026-12-28|edgar/data/321/untracked.txt
                123|Synthetic|4|2026-12-28|edgar/data/123/four.txt
                """;
        check(StockInsiderBot.parseMasterIdx(index, java.util.Set.of("123")).equals(List.of(
                "https://www.sec.gov/Archives/edgar/data/123/four.txt",
                "https://www.sec.gov/Archives/edgar/data/123/amend.txt")),
                "Only unique Form 4 and Form 4/A filings for the requested issuer are eligible");
    }

    // SEC filing accession paths are independent of the primary XML filename.
    // These are synthetic accessions, never actual account or configured symbols.
    private static void testSubmissionDocumentPaths() {
        String directory = "/Archives/edgar/data/123/000000012326000001/";
        String stem = "0000000123-26-000001";
        String expected = "https://www.sec.gov" + directory + stem + ".txt";
        for (String suffix : List.of("-index.htm", "-index.html")) {
            check(expected.equals(StockInsiderBot.submissionFromIndexUrl("https://www.sec.gov" + directory + stem + suffix)),
                    "Canonical SEC complete submission URL was not resolved");
            check(expected.equals(StockInsiderBot.submissionFromIndexUrl(directory + stem + suffix)),
                    "Relative SEC index URL was not resolved");
        }
        for (String invalid : List.of("https://example.com" + directory + stem + "-index.htm",
                "http://www.sec.gov" + directory + stem + "-index.htm",
                "https://www.sec.gov@evil.example" + directory + stem + "-index.htm",
                directory + "0000000123-26-000002-index.htm",
                directory + stem + "-index.htm?redirect=1", directory + "ownership.xml", "not a url")) {
            check(StockInsiderBot.submissionFromIndexUrl(invalid) == null, "Unexpected index URL must be rejected");
        }
        String today = java.time.LocalDate.now(java.time.ZoneId.of("America/New_York")).toString();
        String old = java.time.LocalDate.now(java.time.ZoneId.of("America/New_York")).minusDays(20).toString();
        String goodEntry = "<entry><filing-date>" + today + "</filing-date><filing-href>"
                + directory + stem + "-index.htm</filing-href></entry>";
        String feed = "<feed>" + goodEntry + goodEntry
                + "<entry><filing-date>" + today + "</filing-date></entry>"
                + "<entry><filing-href>" + directory + stem + "-index.htm</filing-href></entry>"
                + "<entry><filing-date>" + old + "</filing-date><filing-href>"
                + directory + stem + "-index.htm</filing-href></entry></feed>";
        check(StockInsiderBot.parseBrowseEdgarAtom(feed, 1).equals(List.of(expected)),
                "Browse fallback must deduplicate valid accessions and skip missing or out-of-window entries");
    }

    // No external API, webhook or live credentials are used by these cases.
    private static void testNotificationFailureWithoutExternalSend() throws Exception {
        var posts = new java.util.concurrent.atomic.AtomicInteger();
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/mock", exchange -> {
            posts.incrementAndGet();
            try { exchange.getRequestBody().readAllBytes(); exchange.sendResponseHeaders(503, -1); }
            finally { exchange.close(); }
        });
        server.start();
        try {
            boolean delivered=StockInsiderBot.sendDiscordMessages("http://127.0.0.1:"+server.getAddress().getPort()+"/mock", List.of("Synthetic alert"));
            check(!delivered && posts.get()==1,"Rejected webhook must not be silently successful or replayed");
            try { InsiderDiagnostics.requireNotification(delivered); throw new AssertionError("Failed delivery accepted"); }
            catch (InsiderDiagnostics.NotificationDeliveryFailure expected) { }
        } finally { server.stop(0); }
    }

    private static void testInvalidConfigFailsWithRedactedDiagnostics() throws Exception {
        var output=java.nio.file.Files.createTempFile("insider-empty-test", ".json");
        try {
            var pb=new ProcessBuilder(java.nio.file.Path.of(System.getProperty("java.home"),"bin","java").toString(),"-cp",System.getProperty("java.class.path"),StockInsiderBot.class.getName());
            pb.environment().remove("TICKERS");
            pb.environment().remove("DISCORD_WEBHOOK_URL");
            pb.environment().put("INSIDER_DIAGNOSTIC_FILE",output.toString());
            pb.redirectErrorStream(true);
            var process=pb.start();
            check(process.waitFor(10,java.util.concurrent.TimeUnit.SECONDS),"Empty config must fail promptly");
            check(process.exitValue()!=0,"Empty config must not report success");
            JsonNode log=new ObjectMapper().readTree(java.nio.file.Files.readString(output));
            check(log.path("events").path("CONFIG_INVALID").asInt()==1 && log.path("events").path("RUN_FAILED").asInt()==1 && !log.path("events").has("RUN_SUCCEEDED"),"Missing safe failed-run diagnosis");
        } finally { java.nio.file.Files.deleteIfExists(output); }
    }

    // The actual parser used by the scheduled bot, not a duplicate
    // calculation or an external SEC/Discord call. All records are fictional.
    private static void testProductionForm4Parser() throws Exception {
        String buy = transaction("P", 150, "12.50", "");
        String sell = transaction("S", 40, "15.00", "<footnoteId id=\"F1\"/>");
        String withheld = transaction("S", 80, "20.00", "<footnoteId id=\"F2\"/>");
        String grant = transaction("A", 500, "25.00", "");
        String invalid = transaction("S", 0, "30.00", "");
        String body = "<ownershipDocument><issuer><issuerCik>0000000123</issuerCik>"
                + "<issuerTradingSymbol>FICT</issuerTradingSymbol></issuer>"
                + "<reportingOwner><reportingOwnerId><rptOwnerName>Fictional Owner</rptOwnerName>"
                + "</reportingOwnerId><reportingOwnerRelationship><isDirector>1</isDirector>"
                + "</reportingOwnerRelationship></reportingOwner><nonDerivativeTable>"
                + buy + sell + withheld + grant + invalid
                + "</nonDerivativeTable><footnotes><footnote id=\"F1\">Rule 10b5-1 plan</footnote>"
                + "<footnote id=\"F2\">Sell to cover tax withholding</footnote>"
                + "</footnotes></ownershipDocument>";
        Map<String, List<StockInsiderBot.AlertEntry>> actual =
                StockInsiderBot.parseForm4("<XML>" + body + "</XML>", Map.of("123", "SYNTH"));
        // The primary ownership XML need not be first in a complete submission.
        String complete = "<DOCUMENT><TYPE>EX-99<XML><attachment>Fictional</attachment></XML></DOCUMENT>"
                + "<DOCUMENT><TYPE>4<XML>" + body + "</XML></DOCUMENT>";
        Map<String, List<StockInsiderBot.AlertEntry>> fromSubmission =
                StockInsiderBot.parseForm4(complete, Map.of("123", "SYNTH"));
        check(fromSubmission.keySet().equals(java.util.Set.of("SYNTH"))
                && fromSubmission.get("SYNTH").size() == 2, "Primary ownership XML lost after supporting document");
        check(StockInsiderBot.parseForm4("<XML><attachment>Not a Form 4</attachment></XML>", Map.of("123", "SYNTH")).isEmpty(),
                "Supporting XML alone must not count as a Form 4");
        check(actual.keySet().equals(java.util.Set.of("SYNTH")), "CIK normalization changed");
        List<StockInsiderBot.AlertEntry> records = actual.get("SYNTH");
        check(records.size() == 2, "Grant, zero quantity or tax-withholding sale was counted");
        StockInsiderBot.AlertEntry purchase = records.get(0), sale = records.get(1);
        check("BUY".equals(purchase.type) && purchase.shares == 150 && purchase.amount == 1875.0
                && purchase.netAmount == 1875.0 && !purchase.is10b51, "Incorrect purchase attribution");
        check("SELL".equals(sale.type) && sale.shares == 40 && sale.amount == 600.0
                && sale.netAmount == -600.0 && sale.is10b51, "Incorrect planned sale attribution");
        Map<String, List<StockInsiderBot.AlertEntry>> aggregated = StockInsiderBot.aggregateAlerts(actual, 2475);
        StockInsiderBot.AlertEntry net = aggregated.get("SYNTH").get(0);
        check(net.amount == 2475.0 && net.netAmount == 1275.0 && net.netShares == 110
                && net.buyShares == 150 && net.sellShares == 40 && !net.is10b51,
                "Same-owner/date gross threshold or net attribution changed");
        check(StockInsiderBot.aggregateAlerts(actual, 2476).isEmpty(), "Below-threshold filing reported");
        List<String> notification = StockInsiderBot.buildGroupedNotification(aggregated);
        check(notification.size() == 1 && notification.get(0).contains("SYNTH")
                && notification.get(0).length() <= 2000, "Actual parser-to-notification flow failed");
        check(StockInsiderBot.parseForm4(body.replace("<isDirector>1</isDirector>",
                "<isDirector>0</isDirector>"), Map.of()).isEmpty(), "Non-officer/director reported");
        check(StockInsiderBot.parseForm4("Not a Form 4", Map.of()).isEmpty(), "Invalid filing reported");
    }

    private static void testExerciseSaleDoesNotImplyLiquidation() throws Exception {
        String header = "<ownershipDocument><issuer><issuerCik>0000000123</issuerCik>"
                + "<issuerTradingSymbol>FICT</issuerTradingSymbol></issuer>"
                + "<reportingOwner><reportingOwnerId><rptOwnerName>Fictional Owner</rptOwnerName>"
                + "</reportingOwnerId><reportingOwnerRelationship><isOfficer>1</isOfficer>"
                + "</reportingOwnerRelationship></reportingOwner><nonDerivativeTable>";
        String exercise = transaction("M", 50000, "0.03", "").replace("<value>2000</value>", "<value>50100</value>");
        String sale = transaction("S", 50000, "100", "").replace("<value>2000</value>", "<value>100</value>");
        String end = "</nonDerivativeTable></ownershipDocument>";
        String body = header + exercise + sale + end;
        var parsed = StockInsiderBot.parseForm4(body, Map.of("123", "FICT"));
        check(parsed.get("FICT").size() == 1, "Exercise must not be double-counted as a buy or sale");
        var entry = StockInsiderBot.aggregateAlerts(parsed, 500000).get("FICT").get(0);
        check(entry.sharesOwnedAfter == 100 && entry.sellShares == 50000 && entry.sellAmount == 5000000
                && !entry.holdingChangeInferable, "Exercise-sale pair has uncertain stake change, not a liquidation");
        String report = String.join("\n", StockInsiderBot.buildGroupedNotification(Map.of("FICT", List.of(entry))));
        check(report.contains("该类申报余额 100") && !report.contains("-99.8%"), "Avoid implying liquidation");
        var simple = StockInsiderBot.aggregateAlerts(StockInsiderBot.parseForm4(header + sale + end,
                Map.of("123", "FICT")), 500000).get("FICT").get(0);
        check(simple.holdingChangeInferable, "A single ordinary sale retains the implied transaction-only ratio");
        String simpleReport = String.join("\n", StockInsiderBot.buildGroupedNotification(Map.of("FICT", List.of(simple))));
        check(simpleReport.contains("-99.8%"), "Maintain single-transaction ratio");
        var multi = StockInsiderBot.aggregateAlerts(Map.of("FICT", List.of(simple, simple)), 500000).get("FICT").get(0);
        check(!multi.holdingChangeInferable, "Do not infer ratio across distinct filing rows");
    }

    private static String transaction(String code, long shares, String price, String note) {
        return "<nonDerivativeTransaction><transactionDate><value>2026-02-03</value></transactionDate>"
                + "<transactionCoding><transactionCode>" + code + "</transactionCode>" + note
                + "</transactionCoding><transactionAmounts><transactionShares><value>" + shares
                + "</value></transactionShares><transactionPricePerShare><value>" + price
                + "</value></transactionPricePerShare></transactionAmounts>"
                + "<postTransactionAmounts><sharesOwnedFollowingTransaction><value>2000</value>"
                + "</sharesOwnedFollowingTransaction></postTransactionAmounts></nonDerivativeTransaction>";
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
