package bg.mediagrup.player;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.util.Log;

/** The device was switched on (or the app updated): start the player — no Chrome, no taps. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context ctx, Intent intent) {
        String a = intent == null ? "" : String.valueOf(intent.getAction());
        Log.i(Local.TAG, "start after " + a);
        Local.writeUi(ctx, "back", 0);
        Local.startAgent(ctx, a);
        Local.startPlayer(ctx, a);      // Android 10+: needs „Показване върху други приложения“ or the app as home screen
    }
}
