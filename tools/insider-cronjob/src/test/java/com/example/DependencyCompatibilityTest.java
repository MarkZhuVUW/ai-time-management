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
        System.out.println("Dependency compatibility tests passed");
    }

    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
}
