package io.github.p3maker.ff7fsvr;

import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.graphics.drawable.StateListDrawable;
import android.view.Gravity;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/** The setup screen's look, built in code (the app has no resources): dark cards, Mako accent. */
final class Style {
    static final int BG = Color.rgb(11, 14, 19);
    static final int CARD = Color.rgb(21, 26, 34);
    static final int CARD_EDGE = Color.rgb(36, 44, 56);
    static final int TEXT = Color.rgb(235, 240, 245);
    static final int MUTED = Color.rgb(140, 152, 168);
    static final int ACCENT = Color.rgb(24, 232, 178);     // Mako green
    static final int ACCENT_DIM = Color.rgb(16, 92, 76);
    static final int WARN = Color.rgb(255, 184, 64);
    static final int ERROR = Color.rgb(255, 99, 99);
    static final int DISABLED = Color.rgb(44, 52, 64);

    static final Typeface MEDIUM = Typeface.create("sans-serif-medium", Typeface.NORMAL);
    static final Typeface BOLD = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD);

    enum State { OK, TODO, WAIT, ERROR }

    private final float density;

    Style(Context ctx) {
        density = ctx.getResources().getDisplayMetrics().density;
    }

    int dp(float v) {
        return Math.round(v * density);
    }

    GradientDrawable rounded(int fill, float radiusDp, int strokeColor) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(fill);
        d.setCornerRadius(dp(radiusDp));
        if (strokeColor != 0) d.setStroke(dp(1), strokeColor);
        return d;
    }

    LinearLayout card(Context ctx) {
        LinearLayout card = new LinearLayout(ctx);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setBackground(rounded(CARD, 14, CARD_EDGE));
        card.setPadding(dp(18), dp(14), dp(18), dp(14));
        return card;
    }

    LinearLayout.LayoutParams spaced(int topDp) {
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(topDp);
        return lp;
    }

    TextView text(Context ctx, float sp, int color, Typeface face) {
        TextView t = new TextView(ctx);
        t.setTextSize(sp);
        t.setTextColor(color);
        t.setTypeface(face);
        t.setLineSpacing(0, 1.15f);
        return t;
    }

    /** Filled pill button (primary) or outlined (secondary); dimmed when disabled. */
    Button button(Context ctx, String label, boolean primary) {
        Button b = new Button(ctx);
        b.setText(label);
        b.setAllCaps(false);
        b.setTypeface(MEDIUM);
        b.setTextSize(primary ? 17 : 14);
        b.setStateListAnimator(null);
        b.setMinHeight(0);
        b.setMinimumHeight(0);
        int padV = dp(primary ? 14 : 8), padH = dp(primary ? 24 : 16);
        b.setPadding(padH, padV, padH, padV);
        StateListDrawable bg = new StateListDrawable();
        bg.addState(new int[] {-android.R.attr.state_enabled}, rounded(DISABLED, 28, 0));
        bg.addState(new int[] {}, primary ? rounded(ACCENT, 28, 0) : rounded(Color.TRANSPARENT, 28, ACCENT));
        b.setBackground(new RippleDrawable(ColorStateList.valueOf(Color.argb(60, 255, 255, 255)), bg, null));
        b.setTextColor(new ColorStateList(
                new int[][] {{-android.R.attr.state_enabled}, {}},
                new int[] {MUTED, primary ? Color.rgb(6, 24, 20) : ACCENT}));
        return b;
    }

    /** Round status badge: check, exclamation, dot or cross. */
    void badge(TextView v, State s) {
        int color;
        String glyph;
        switch (s) {
            case OK: color = ACCENT; glyph = "✓"; break;
            case TODO: color = WARN; glyph = "!"; break;
            case ERROR: color = ERROR; glyph = "✕"; break;
            default: color = MUTED; glyph = "•"; break;
        }
        GradientDrawable d = new GradientDrawable();
        d.setShape(GradientDrawable.OVAL);
        d.setColor(Color.argb(40, Color.red(color), Color.green(color), Color.blue(color)));
        d.setStroke(dp(1.5f), color);
        v.setBackground(d);
        v.setText(glyph);
        v.setTextColor(color);
        v.setGravity(Gravity.CENTER);
    }

    /** One step of the checklist: badge, title, detail and an optional action button. */
    final class Step {
        final LinearLayout root;
        final TextView badge, title, detail;
        final Button action;

        Step(Context ctx, String name) {
            root = new LinearLayout(ctx);
            root.setOrientation(LinearLayout.HORIZONTAL);
            root.setGravity(Gravity.CENTER_VERTICAL);
            root.setPadding(0, dp(10), 0, dp(10));
            badge = text(ctx, 15, MUTED, BOLD);
            root.addView(badge, new LinearLayout.LayoutParams(dp(30), dp(30)));
            LinearLayout texts = new LinearLayout(ctx);
            texts.setOrientation(LinearLayout.VERTICAL);
            texts.setPadding(dp(14), 0, dp(10), 0);
            title = text(ctx, 16, TEXT, MEDIUM);
            title.setText(name);
            detail = text(ctx, 13.5f, MUTED, Typeface.DEFAULT);
            texts.addView(title);
            texts.addView(detail);
            root.addView(texts, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
            action = button(ctx, "", false);
            action.setVisibility(View.GONE);
            root.addView(action, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT));
        }

        void set(State s, String text) {
            badge(badge, s);
            detail.setText(text);
            detail.setTextColor(s == State.ERROR ? ERROR : MUTED);
        }

        void action(String label, View.OnClickListener onClick) {
            action.setVisibility(label == null ? View.GONE : View.VISIBLE);
            if (label != null) {
                action.setText(label);
                action.setOnClickListener(onClick);
            }
        }
    }

    View divider(Context ctx) {
        View v = new View(ctx);
        v.setBackgroundColor(CARD_EDGE);
        v.setLayoutParams(new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(1)));
        return v;
    }
}
