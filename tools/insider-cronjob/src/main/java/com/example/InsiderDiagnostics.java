package com.example;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.EnumMap;

/** Bounded, allowlisted diagnostics: never record a ticker, URL, payload or error message. */
final class InsiderDiagnostics {
    enum Event {
        RUN_STARTED, RUN_SUCCEEDED, RUN_PARTIAL, CONFIG_INVALID, TICKER_MAPPING_FALLBACK,
        TICKER_NOT_MAPPED, MASTER_INDEX_UNAVAILABLE, BROWSE_UNAVAILABLE,
        INDEX_PAGE_UNAVAILABLE, BROWSE_ENTRY_INVALID, FILING_PROCESS_FAILED, HTTP_RETRY_EXHAUSTED,
        NOTIFICATION_NOT_CONFIGURED, NOTIFICATION_REJECTED, NOTIFICATION_INTERRUPTED,
        NOTIFICATION_FAILED, RUN_FAILED
    }
    private final EnumMap<Event, Long> counts = new EnumMap<>(Event.class);

    void record(Event event) { counts.merge(event, 1L, (a,b) -> a == Long.MAX_VALUE ? a : a + b); }

    boolean observed(Event event) { return counts.containsKey(event); }

    String json(Instant now) {
        StringBuilder out = new StringBuilder("{\"timestamp\":\"").append(now).append("\",\"component\":\"insider\",\"events\":{");
        boolean first=true;
        for (var entry : counts.entrySet()) {
            if (!first) out.append(',');
            first=false;
            out.append('"').append(entry.getKey().name()).append("\":").append(entry.getValue());
        }
        return out.append("}}\n").toString();
    }

    void save(String destination) throws IOException {
        if (destination == null || destination.isBlank()) return;
        Files.writeString(Path.of(destination), json(Instant.now()));
    }

    static void requireNotification(boolean delivered) {
        if (!delivered) throw new NotificationDeliveryFailure();
    }

    /** Delivery may be partial; do not retry or send a second alert automatically. */
    static final class NotificationDeliveryFailure extends RuntimeException {
        NotificationDeliveryFailure() { super("Notification delivery failed or is unverified"); }
    }
}
