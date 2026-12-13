package rad.gateway;

import java.lang.reflect.Method;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.atomic.AtomicInteger;

/** Real WebKit callback/capability regression; uses a private loopback fixture only. */
public final class NativeWebViewProbe {
    public static void main(String[] args) throws Exception {
        if (args.length != 1 || !args[0].matches("http://127\\.0\\.0\\.1:[0-9]+/probe"))
            throw new IllegalArgumentException("Expected private loopback fixture");
        Class<?> platform = Class.forName("javafx.application.Platform");
        Method later = platform.getMethod("runLater", Runnable.class);
        AtomicReference<Object> engine = new AtomicReference<>();
        AtomicReference<Throwable> failure = new AtomicReference<>();
        AtomicInteger queries = new AtomicInteger(), loaded = new AtomicInteger();
        CountDownLatch ready = new CountDownLatch(1);
        platform.getMethod("startup", Runnable.class).invoke(null, (Runnable) () -> {
            try {
                Object view = Class.forName("javafx.scene.web.WebView").getConstructor().newInstance();
                Object web = view.getClass().getMethod("getEngine").invoke(view);
                engine.set(web);
                web.getClass().getMethod("load", String.class).invoke(web, args[0]);
            } catch (Throwable error) { failure.set(error); }
            finally { ready.countDown(); }
        });
        if (!ready.await(10, TimeUnit.SECONDS)) throw new IllegalStateException("Toolkit timeout");
        for (int iteration = 0; iteration < 40 && failure.get() == null; iteration++) {
            CountDownLatch tick = new CountDownLatch(1);
            later.invoke(null, (Runnable) () -> {
                try {
                    Object web = engine.get();
                    Object worker = web.getClass().getMethod("getLoadWorker").invoke(web);
                    Object state = Class.forName("javafx.concurrent.Worker").getMethod("getState").invoke(worker);
                    if ("SUCCEEDED".equals(String.valueOf(state))) {
                        web.getClass().getMethod("executeScript", String.class).invoke(web,
                                "document.createElement('audio').canPlayType('audio/mpeg')");
                        queries.incrementAndGet(); loaded.incrementAndGet();
                    }
                } catch (Throwable error) { failure.set(error); }
                finally { tick.countDown(); }
            });
            if (!tick.await(3, TimeUnit.SECONDS)) throw new IllegalStateException("Callback timeout");
            Thread.sleep(100);
        }
        if (failure.get() != null || queries.get() < 3 || loaded.get() < 3) {
            System.out.println("{\"webview_media_callbacks_ready\":false}");
            System.exit(2);
        }
        System.out.println("{\"webview_media_callbacks_ready\":true,\"capability_queries\":" + queries.get() + "}");
        System.exit(0);
    }
}
