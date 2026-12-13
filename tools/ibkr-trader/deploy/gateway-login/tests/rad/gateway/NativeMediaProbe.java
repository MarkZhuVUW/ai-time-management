package rad.gateway;

/** Exercise the real bundled JavaFX media loader without an account or display. */
public final class NativeMediaProbe {
    public static void main(String[] args) {
        try {
            Object result = Class.forName("com.sun.media.jfxmedia.MediaManager")
                    .getMethod("getSupportedContentTypes").invoke(null);
            if (!(result instanceof String[] types) || types.length == 0)
                throw new IllegalStateException("No media capabilities");
            System.out.println("{\"media_runtime_ready\":true,\"content_type_count\":" + types.length + "}");
            System.exit(0);
        } catch (Throwable error) {
            Throwable cause = error;
            while (cause.getCause() != null) cause = cause.getCause();
            boolean missing = String.valueOf(cause.getMessage()).contains("libasound.so.2");
            System.out.println("{\"media_runtime_ready\":false,\"missing_alsa\":" + missing
                    + ",\"error_type\":\"" + cause.getClass().getSimpleName() + "\"}");
            System.exit(2);
        }
    }
}
