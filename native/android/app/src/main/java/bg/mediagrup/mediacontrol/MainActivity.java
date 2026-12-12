package bg.mediagrup.mediacontrol;

import android.app.UiModeManager;
import android.content.res.Configuration;
import android.os.Bundle;
import android.webkit.WebSettings;
import android.webkit.WebView;
import com.getcapacitor.BridgeActivity;

/**
 * Медия Контрол. На Android TV добавя „MediaControlTV“ към User-Agent-а, за да може началният екран
 * (https://mediagrup.bg/mediacontrol/app/) да избере направо режим „Екран“ и да даде фокус за дистанционното.
 */
public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        try {
            UiModeManager ui = (UiModeManager) getSystemService(UI_MODE_SERVICE);
            boolean tv = (ui != null && ui.getCurrentModeType() == Configuration.UI_MODE_TYPE_TELEVISION)
                    || getPackageManager().hasSystemFeature("android.software.leanback");
            if (tv && getBridge() != null) {
                WebView w = getBridge().getWebView();
                WebSettings s = w.getSettings();
                if (!s.getUserAgentString().contains("MediaControlTV")) {
                    s.setUserAgentString(s.getUserAgentString() + " MediaControlTV");
                    w.reload();
                }
            }
        } catch (Exception ignored) {
            // the start page still works without the TV hint
        }
    }
}
