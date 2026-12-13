package bg.mediagrup.player;

import android.app.Notification;
import android.app.PendingIntent;
import android.app.Service;
import android.app.admin.DevicePolicyManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageInfo;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.Process;
import android.os.SystemClock;
import android.util.Log;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

/**
 * The player itself: the same agent as on Windows / Linux (sbagent.py, in Python) runs here, in its own process
 * (":agent"), as a foreground service. When it stops (a new version was installed, a restart by schedule, an error)
 * the process ends and starts again with the new code. It also brings the screen back to the front if it was left.
 */
public class AgentService extends Service {
    private static volatile boolean running;
    private final Handler h = new Handler(Looper.getMainLooper());

    @Override
    public void onCreate() {
        super.onCreate();
        foreground();
        if (running) return;
        running = true;
        new Thread(this::agent, "agent").start();
        h.postDelayed(this::watch, 30000);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        foreground();
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    private void foreground() {
        Intent open = new Intent(this, PlayerActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        PendingIntent pi = PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder b = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(this, PlayerApp.CHANNEL) : new Notification.Builder(this);
        Notification n = b.setSmallIcon(android.R.drawable.ic_media_play)
                .setContentTitle(getString(R.string.app_name))
                .setContentText("Плейърът работи")
                .setOngoing(true)
                .setContentIntent(pi)
                .build();
        try {
            if (Build.VERSION.SDK_INT >= 34) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            else startForeground(1, n);
        } catch (Exception e) {
            Log.w(Local.TAG, "foreground: " + e);
        }
    }

    private void agent() {
        int code = -1;
        try {
            copyBundle();
            if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
            PyObject m = Python.getInstance().getModule("mcplayer");
            code = m.callAttr("run", getFilesDir().getAbsolutePath(), BuildConfig.VERSION_NAME, debugServer(), Build.VERSION.SDK_INT, this).toInt();
            Log.w(Local.TAG, "agent stopped (" + code + "); the player restarts");
        } catch (Throwable t) {
            Log.e(Local.TAG, "agent failed", t);
            SystemClock.sleep(5000);
        }
        // a fresh process loads a newly installed version; the system restarts this sticky service and the screen
        // (PlayerActivity) starts it again too if it does not answer
        Local.startAgent(this, "restart");
        SystemClock.sleep(300);
        Process.killProcess(Process.myPid());
    }

    public boolean canRebootDevice() {
        try {
            DevicePolicyManager dpm = getSystemService(DevicePolicyManager.class);
            return dpm != null && dpm.isDeviceOwnerApp(getPackageName())
                    && dpm.isAdminActive(new ComponentName(this, RebootAdminReceiver.class));
        } catch (RuntimeException e) {
            return false;
        }
    }

    public void rebootDevice() {
        if (!canRebootDevice()) throw new SecurityException("Device Owner is required");
        getSystemService(DevicePolicyManager.class).reboot(new ComponentName(this, RebootAdminReceiver.class));
    }

    public long bootEpochSeconds() {
        return (System.currentTimeMillis() - SystemClock.elapsedRealtime()) / 1000L;
    }

    /** The player code that came with this APK (assets/receiver.zip) → files/receiver-bundled.zip, once per APK. */
    private void copyBundle() throws Exception {
        PackageInfo pi = getPackageManager().getPackageInfo(getPackageName(), 0);
        SharedPreferences p = getSharedPreferences("agent", MODE_PRIVATE);
        File out = new File(getFilesDir(), "receiver-bundled.zip");
        if (out.exists() && p.getLong("bundle_of", 0) == pi.lastUpdateTime) return;
        File tmp = new File(getFilesDir(), "receiver-bundled.zip.tmp");
        try (InputStream in = getAssets().open("receiver.zip"); OutputStream o = new FileOutputStream(tmp)) {
            byte[] buf = new byte[65536];
            int n;
            while ((n = in.read(buf)) > 0) o.write(buf, 0, n);
        }
        if (!tmp.renameTo(out)) throw new IllegalStateException("cannot write " + out);
        p.edit().putLong("bundle_of", pi.lastUpdateTime).apply();
    }

    /** Test builds only: another server (CI emulator → a mock on the host). */
    private String debugServer() {
        if (!BuildConfig.DEBUG) return "";
        File f = new File(getFilesDir(), "debug_server.txt");
        if (!f.exists()) return "";
        try (InputStream in = new FileInputStream(f)) {
            byte[] b = new byte[512];
            int n = in.read(b);
            return new String(b, 0, Math.max(n, 0), StandardCharsets.UTF_8).trim();
        } catch (Exception e) {
            return "";
        }
    }

    /** The screen should show the player: bring it back if it was left (not during a maintenance exit). */
    private void watch() {
        try {
            String[] ui = Local.readUi(this);
            long now = System.currentTimeMillis();
            if (ui != null) {
                long t = Long.parseLong(ui[1]);
                // back: left the screen; out: the maintenance exit is over; front not renewed (every ≤15 s): the screen's process died
                if (("back".equals(ui[0]) && now - t > 45000) || ("out".equals(ui[0]) && now > t) || ("front".equals(ui[0]) && now - t > 60000)) {
                    Log.i(Local.TAG, "the player is not in front (" + ui[0] + "): bringing it back");
                    Local.writeUi(this, "back", now);
                    Local.startPlayer(this, "watchdog");
                }
            }
        } catch (Exception e) {
            Log.w(Local.TAG, "watch: " + e);
        }
        h.postDelayed(this::watch, 20000);
    }
}
