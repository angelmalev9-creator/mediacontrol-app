package bg.mediagrup.player;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.RectF;
import android.os.SystemClock;
import android.view.View;

/**
 * What the screen shows until the player's page is up: black, the МЕДИЯ ГРУП logo and a small ring of dots,
 * nothing else (no text). Same look as the player's page, the Windows backdrop and the Linux boot screen:
 * logo 45% of the width (at most 35% of the height), centred; the dots under it.
 * Drawn from the view's own size, so it fits every screen and orientation; it only animates while shown.
 */
public class SplashView extends View {
    static final float LOGO_W = 0.45f;     // of the width
    static final float LOGO_MAX_H = 0.35f; // of the height
    static final float DOTS = 0.035f;      // ring diameter, of the shorter side
    static final float GAP = 0.06f;        // logo bottom → ring top, of the shorter side
    static final int N = 12;
    static final long STEP_MS = 83;        // one turn ≈ 1 s

    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
    private final Rect src = new Rect();
    private final RectF dst = new RectF();
    private Bitmap logo;

    public SplashView(Context ctx) {
        super(ctx);
        setBackgroundColor(Color.BLACK);
        try {
            BitmapFactory.Options o = new BitmapFactory.Options();
            o.inScaled = false;            // drawable-nodpi: the full-size picture, scaled when drawn
            o.inJustDecodeBounds = true;
            BitmapFactory.decodeResource(getResources(), R.drawable.mg_logo, o);
            o.inJustDecodeBounds = false;
            o.inSampleSize = 1;
            while (o.outWidth / o.inSampleSize > 2200) o.inSampleSize *= 2;   // enough for a 4K screen at 45%
            logo = BitmapFactory.decodeResource(getResources(), R.drawable.mg_logo, o);
        } catch (Throwable e) {
            logo = null;                   // a black screen with the dots is still right
        }
        if (logo != null) src.set(0, 0, logo.getWidth(), logo.getHeight());
    }

    @Override
    protected void onDraw(Canvas c) {
        super.onDraw(c);
        float w = getWidth(), h = getHeight(), s = Math.min(w, h);
        if (w <= 0 || h <= 0) return;
        float bottom = h / 2f;
        if (logo != null && logo.getWidth() > 0) {
            float lw = w * LOGO_W, lh = lw * logo.getHeight() / logo.getWidth();
            if (lh > h * LOGO_MAX_H) {
                lh = h * LOGO_MAX_H;
                lw = lh * logo.getWidth() / logo.getHeight();
            }
            dst.set((w - lw) / 2f, (h - lh) / 2f, (w + lw) / 2f, (h + lh) / 2f);
            paint.setAlpha(255);
            c.drawBitmap(logo, src, dst, paint);
            bottom = dst.bottom;
        }
        // the ring: 12 dots, the brightest one moves round once a second
        float d = s * DOTS, r = d / 2f, dot = d * 0.09f;
        float cx = w / 2f, cy = bottom + s * GAP + r;
        int head = (int) ((SystemClock.uptimeMillis() / STEP_MS) % N);
        paint.setColor(Color.WHITE);
        for (int i = 0; i < N; i++) {
            int age = (head - i + N) % N;  // 0 = the newest
            paint.setAlpha((int) (210 * Math.max(0.15f, 1f - age / (float) N)));
            double a = 2 * Math.PI * i / N - Math.PI / 2;
            c.drawCircle(cx + (float) (Math.cos(a) * (r - dot)), cy + (float) (Math.sin(a) * (r - dot)), dot, paint);
        }
        if (getVisibility() == VISIBLE && isAttachedToWindow()) postInvalidateDelayed(STEP_MS);
    }

    @Override
    protected void onVisibilityChanged(View v, int visibility) {
        super.onVisibilityChanged(v, visibility);
        if (visibility == VISIBLE) invalidate();
    }
}
