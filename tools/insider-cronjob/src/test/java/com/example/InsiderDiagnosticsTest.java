package com.example;

import java.nio.file.Files;
import java.time.Instant;

public final class InsiderDiagnosticsTest {
    public static void main(String[] args) throws Exception {
        var log=new InsiderDiagnostics();
        log.record(InsiderDiagnostics.Event.RUN_STARTED);
        for(int i=0;i<10000;i++)log.record(InsiderDiagnostics.Event.NOTIFICATION_REJECTED);
        if(!log.observed(InsiderDiagnostics.Event.NOTIFICATION_REJECTED))throw new AssertionError("Failure disappeared");
        if(log.observed(InsiderDiagnostics.Event.RUN_SUCCEEDED))throw new AssertionError("Unexpected success");
        String json=log.json(Instant.parse("2026-01-01T00:00:00Z"));
        if(!json.equals("{\"timestamp\":\"2026-01-01T00:00:00Z\",\"component\":\"insider\",\"events\":{\"RUN_STARTED\":1,\"NOTIFICATION_REJECTED\":10000}}\n"))throw new AssertionError("Unbounded or unstructured diagnostics");
        InsiderDiagnostics.requireNotification(true);
        try { InsiderDiagnostics.requireNotification(false); throw new AssertionError("False success"); }
        catch (InsiderDiagnostics.NotificationDeliveryFailure expected) { }
        var output=Files.createTempFile("insider-safe-test", ".json");
        try { log.save(output.toString()); if(Files.size(output)>512)throw new AssertionError("Diagnostic size"); }
        finally { Files.deleteIfExists(output); }
        System.out.println("Insider bounded diagnostics and delivery guard passed");
    }
}
