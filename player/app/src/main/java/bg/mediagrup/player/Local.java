package bg.mediagrup.player;

import android.content.Context;
import android.content.Intent;
import android.os.Build;
import android.util.Log;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/** Small helpers shared by the activity, the service and the boot receiver. */
final class Local {
    static final String TAG = "MCPlayer";
    static final int PORT = 8765;                 // the agent's page (sbagent local_port), only on 127.0.0.1
    static final String BASE = "http://127.0.0.1:" + PORT;

    private Local() {}

    /** GET/POST to the agent on this device; null when it does not answer. */
    static String http(String method, String path, String body, int timeoutMs) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL(BASE + path).openConnection();
            c.setConnectTimeout(timeoutMs);
            c.setReadTimeout(timeoutMs);
            c.setRequestMethod(method);
            c.setRequestProperty("X-SB-Local", "1");          // the agent's own command-line marker (not a web page)
            if (body != null) {
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                try (OutputStream o = c.getOutputStream()) { o.write(body.getBytes(StandardCharsets.UTF_8)); }
            }
            int code = c.getResponseCode();
            InputStream in = code < 400 ? c.getInputStream() : c.getErrorStream();
            if (in == null) return code < 400 ? "" : null;
            ByteArrayOutputStream b = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = in.read(buf)) > 0) b.write(buf, 0, n);
            in.close();
            return code < 400 ? b.toString("UTF-8") : null;
        } catch (Exception e) {
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    static void startAgent(Context ctx, String why) {
        Intent i = new Intent(ctx, AgentService.class);
        try {
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i); else ctx.startService(i);
        } catch (Exception e) {
            Log.w(TAG, "agent not started (" + why + "): " + e);
        }
    }

    static void startPlayer(Context ctx, String why) {
        Intent i = new Intent(ctx, PlayerActivity.class);
        i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT);
        i.putExtra("why", why);
        try {
            ctx.startActivity(i);
        } catch (Exception e) {
            Log.w(TAG, "player not started (" + why + "): " + e);
        }
    }

    /** What the screen does, shared between the two processes: "front <ms>", "back <ms>", "out <until ms>". */
    static void writeUi(Context ctx, String state, long value) {
        try (FileOutputStream o = new FileOutputStream(new File(ctx.getFilesDir(), "ui_state"))) {
            o.write((state + " " + value).getBytes(StandardCharsets.UTF_8));
        } catch (Exception ignored) {
        }
    }

    static String[] readUi(Context ctx) {
        try (InputStream in = new java.io.FileInputStream(new File(ctx.getFilesDir(), "ui_state"))) {
            byte[] b = new byte[64];
            int n = in.read(b);
            String[] p = new String(b, 0, Math.max(n, 0), StandardCharsets.UTF_8).trim().split(" ");
            return p.length == 2 ? p : null;
        } catch (Exception e) {
            return null;
        }
    }
}
