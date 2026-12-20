package bg.mediagrup.player;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.util.Log;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewTreeObserver;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.ConsoleMessage;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * The screen: the player's own page (the same renderer as on Windows) in a full-screen WebView, from the agent on
 * this device (http://127.0.0.1:8765/). Not paired yet → the pairing page (/pair). Kept on and in front.
 * Maintenance: Back 5 times (remote) or 7 taps in the top-left corner (touch) → a menu to leave for 10 minutes.
 */
public class PlayerActivity extends Activity {
    private static final long OUT_MS = 10 * 60 * 1000L;
    private FrameLayout root;
    private WebView web;
    private SplashView splash;
    private final Handler h = new Handler(Looper.getMainLooper());
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private String shown = "";
    private long missingSince = 0, lastReload = 0, backAt = 0, tapAt = 0;
    private int backs = 0, taps = 0;
    private boolean leaving = false, inMaintenance = false, resumed = false, webStarted = false;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON | WindowManager.LayoutParams.FLAG_FULLSCREEN
                | WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        }
        root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);
        splash = new SplashView(this);     // black, logo, dots: no text on the screen (states go to the log)
        root.addView(splash, new FrameLayout.LayoutParams(-1, -1));
        setContentView(root);
        if (BuildConfig.DEBUG) debugIntent(getIntent());
        Local.startAgent(this, "screen");
        // the logo first: loading WebView takes a second or more on a TV box, so it starts after the first frame
        root.getViewTreeObserver().addOnPreDrawListener(new ViewTreeObserver.OnPreDrawListener() {
            @Override
            public boolean onPreDraw() {
                root.getViewTreeObserver().removeOnPreDrawListener(this);
                h.post(PlayerActivity.this::startWeb);
                return true;
            }
        });
        h.postDelayed(this::startWeb, 3000);                    // in case the window is not drawn (screen off)
    }

    private void startWeb() {
        if (webStarted || isFinishing() || isDestroyed()) return;
        webStarted = true;
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG);
        makeWeb();
        tick();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        if (BuildConfig.DEBUG) debugIntent(intent);
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void makeWeb() {
        if (web != null) {
            root.removeView(web);
            web.destroy();
        }
        web = new WebView(this);
        web.setBackgroundColor(Color.BLACK);
        web.setVisibility(View.INVISIBLE);
        web.setLayerType(View.LAYER_TYPE_HARDWARE, null);
        if (Build.VERSION.SDK_INT >= 26) web.setDefaultFocusHighlightEnabled(false);   // no green frame after a key press
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);          // videos with sound start by themselves, as on Windows
        s.setTextZoom(100);                                     // the system font size must not change the templates
        s.setSupportZoom(false);
        s.setAllowFileAccess(false);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);              // the agent serves the page; its cache is the player's
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                String host = r.getUrl().getHost();
                return !("127.0.0.1".equals(host) || "localhost".equals(host));   // nothing else opens on the screen
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                if (url != null && url.startsWith(Local.BASE)) {
                    web.setVisibility(View.VISIBLE);
                    splash.setVisibility(View.GONE);
                }
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame()) {
                    Log.w(Local.TAG, "page error " + e.getErrorCode() + " " + e.getDescription());
                    shown = "";
                    splash.setVisibility(View.VISIBLE);
                }
            }

            @Override
            public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail d) {
                Log.w(Local.TAG, "WebView renderer gone; a new one");
                shown = "";
                makeWeb();
                return true;
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onConsoleMessage(ConsoleMessage m) {
                Log.i(Local.TAG + "Web", m.messageLevel() + " " + m.message() + " (" + m.sourceId() + ":" + m.lineNumber() + ")");
                return true;
            }
        });
        root.addView(web, 0, new FrameLayout.LayoutParams(-1, -1));
    }

    /** Asks the agent how it is: paired → the player page, not paired → /pair; no answer → start it again. */
    private void tick() {
        if (isFinishing()) return;
        io.execute(() -> {
            String s = Local.http("GET", "/local/status", null, 3000);
            h.post(() -> onStatus(s));
        });
    }

    private void onStatus(String s) {
        long now = System.currentTimeMillis();
        if (resumed) Local.writeUi(this, "front", now);       // the watchdog sees that the screen is alive
        if (s == null) {
            if (missingSince == 0) missingSince = now;
            if (now - missingSince > 20000) {
                Log.w(Local.TAG, "the agent does not answer: starting it");
                Local.startAgent(this, "no answer");
                missingSince = now;
            }
            h.postDelayed(this::tick, 2000);
            return;
        }
        missingSince = 0;
        boolean paired = false;
        double last = 0;
        try {
            JSONObject j = new JSONObject(s);
            paired = j.optBoolean("paired");
            inMaintenance = j.optBoolean("maintenance");
            JSONObject r = j.optJSONObject("renderer");
            if (r != null) last = r.optDouble("last_health", 0);
        } catch (Exception ignored) {
        }
        String want = paired ? "/" : "/pair";
        if (!want.equals(shown)) {
            if (!(shown.equals("/pair") && paired && web.getUrl() != null && web.getUrl().endsWith("/"))) {
                shown = want;
                web.loadUrl(Local.BASE + want);
            } else {
                shown = want;
            }
        } else if (paired && !inMaintenance && last > 0 && now / 1000.0 - last > 120 && now - lastReload > 120000) {
            Log.w(Local.TAG, "the page stopped reporting: reload");
            lastReload = now;
            web.reload();
        }
        if (paired) askAutostart();
        h.postDelayed(this::tick, shown.isEmpty() ? 2000 : paired ? 15000 : 3000);   // not paired yet: see the pairing at once
    }

    // ------------------------------------------------------------------ full screen
    private void immersive() {
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c != null) {
                c.hide(WindowInsets.Type.systemBars());
                c.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        } else {
            getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY | View.SYSTEM_UI_FLAG_FULLSCREEN
                    | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                    | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN);
        }
    }

    @Override
    public void onWindowFocusChanged(boolean focus) {
        super.onWindowFocusChanged(focus);
        if (focus) immersive();
    }

    @Override
    protected void onResume() {
        super.onResume();
        immersive();
        String[] ui = Local.readUi(this);
        if (ui != null && "out".equals(ui[0])) {
            io.execute(() -> Local.http("POST", "/local/maintenance", "{\"on\":false}", 3000));   // back from maintenance
        }
        leaving = false;
        resumed = true;
        Local.writeUi(this, "front", System.currentTimeMillis());
        if (web != null) web.onResume();
    }

    @Override
    protected void onPause() {
        super.onPause();
        resumed = false;
        if (!leaving) Local.writeUi(this, "back", System.currentTimeMillis());
    }

    @Override
    protected void onDestroy() {
        h.removeCallbacksAndMessages(null);
        io.shutdownNow();
        if (web != null) web.destroy();
        super.onDestroy();
    }

    // ------------------------------------------------------------------ maintenance (the staff, not the viewers)
    @Override
    public boolean dispatchKeyEvent(KeyEvent e) {
        if (e.getKeyCode() == KeyEvent.KEYCODE_BACK) {
            if (e.getAction() == KeyEvent.ACTION_UP) {
                long now = System.currentTimeMillis();
                backs = now - backAt < 4000 ? backs + 1 : 1;
                backAt = now;
                if (backs >= 5) {
                    backs = 0;
                    menu();
                }
            }
            return true;                                         // Back never closes the player
        }
        return super.dispatchKeyEvent(e);
    }

    @Override
    public boolean dispatchTouchEvent(MotionEvent e) {
        if (e.getActionMasked() == MotionEvent.ACTION_DOWN && e.getX() < root.getWidth() * 0.15f && e.getY() < root.getHeight() * 0.15f) {
            long now = System.currentTimeMillis();
            taps = now - tapAt < 4000 ? taps + 1 : 1;
            tapAt = now;
            if (taps >= 7) {
                taps = 0;
                menu();
            }
        }
        return super.dispatchTouchEvent(e);
    }

    private void menu() {
        String[] items = {"Продължи да показва", "Настройки на Android (плейърът спира за 10 мин.)",
                "Излез за 10 минути", "Пускане при включване на устройството"};
        new AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Медия Контрол Плейър " + BuildConfig.VERSION_NAME)
                .setItems(items, (d, which) -> {
                    if (which == 1 || which == 2) {
                        leaving = true;
                        Local.writeUi(this, "out", System.currentTimeMillis() + OUT_MS);
                        io.execute(() -> Local.http("POST", "/local/maintenance", "{\"on\":true}", 3000));
                        if (which == 1) startActivity(new Intent(Settings.ACTION_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
                        else moveTaskToBack(true);
                    } else if (which == 3) {
                        autostartHelp(true);
                    }
                }).show();
    }

    // ------------------------------------------------------------------ start at power-on (Android 10+)
    private boolean canStartAlone() {
        return Build.VERSION.SDK_INT < 29 || Settings.canDrawOverlays(this) || isHome();
    }

    private boolean isHome() {
        Intent i = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME);
        android.content.pm.ResolveInfo r = getPackageManager().resolveActivity(i, 0);
        return r != null && r.activityInfo != null && getPackageName().equals(r.activityInfo.packageName);
    }

    private void askAutostart() {
        if (canStartAlone()) return;
        SharedPreferences p = getSharedPreferences("ui", MODE_PRIVATE);
        if (System.currentTimeMillis() - p.getLong("asked", 0) < 7L * 24 * 3600 * 1000) return;
        p.edit().putLong("asked", System.currentTimeMillis()).apply();
        autostartHelp(false);
    }

    private void autostartHelp(boolean fromMenu) {
        if (canStartAlone()) {
            new AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                    .setMessage("✓ Плейърът тръгва сам при включване на устройството.").setPositiveButton("OK", null).show();
            return;
        }
        Intent overlay = new Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:" + getPackageName()));
        boolean hasOverlay = overlay.resolveActivity(getPackageManager()) != null;
        Intent home = new Intent(Settings.ACTION_HOME_SETTINGS);
        boolean hasHome = home.resolveActivity(getPackageManager()) != null;
        AlertDialog.Builder b = new AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Пускане при включване")
                .setMessage("За да тръгва плейърът сам след включване или спиране на тока, Android иска едно от двете:\n\n"
                        + "• разрешение „Показване върху други приложения“ за „Медия Контрол Плейър“, или\n"
                        + "• „Медия Контрол Плейър“ като начален екран (Home).")
                .setNegativeButton(fromMenu ? "Затвори" : "Не сега", null);
        if (hasOverlay) b.setPositiveButton("Разреши", (d, w) -> startActivity(overlay));
        if (hasHome) b.setNeutralButton("Начален екран", (d, w) -> startActivity(home));
        else b.setNeutralButton("Начален екран", (d, w) -> {
            Intent i = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(Intent.createChooser(i, "Начален екран"));
        });
        b.show();
    }

    // ------------------------------------------------------------------ test builds: another server (CI)
    private void debugIntent(Intent i) {
        if (i == null || !i.hasExtra("server")) return;
        String v = i.getStringExtra("server") + "|" + (i.getBooleanExtra("insecure", false) ? "1" : "0");
        try (FileOutputStream o = new FileOutputStream(new File(getFilesDir(), "debug_server.txt"))) {
            o.write(v.getBytes(StandardCharsets.UTF_8));
            Log.i(Local.TAG, "debug server " + v);
        } catch (Exception e) {
            Log.w(Local.TAG, "debug server: " + e);
        }
    }
}
