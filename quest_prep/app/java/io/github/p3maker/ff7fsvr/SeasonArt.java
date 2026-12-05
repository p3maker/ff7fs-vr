package io.github.p3maker.ff7fsvr;

import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.LinearGradient;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.RadialGradient;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.Typeface;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;

/**
 * The authorial Season 1-4 atlases of the optional pak 9977 (mods/paks/build_season_art_pak.py),
 * drawn with Android's Canvas: the PC draws them with PowerShell and System.Drawing, which the
 * headset does not have. Same shapes, colors and positions as that script (580x512, the UV boxes
 * of the 1.0.28 T_Season sprites); the system sans-serif font stands in for Segoe UI.
 */
final class SeasonArt {
    static final int W = 580, H = 512;

    private final Canvas g;
    private final int accent, accentDark;
    private final Typeface regular = Typeface.create(Typeface.SANS_SERIF, Typeface.NORMAL);
    private final Typeface bold = Typeface.create(Typeface.SANS_SERIF, Typeface.BOLD);

    private SeasonArt(Canvas g, int accent, int accentDark) {
        this.g = g;
        this.accent = accent;
        this.accentDark = accentDark;
    }

    /** Bridge call "season_art": {"season", "theme": SEASON_THEMES entry, "out": BGRA file, "preview": PNG or ""}. */
    static void render(JSONObject req) throws Exception {
        JSONObject theme = req.getJSONObject("theme");
        Bitmap bmp = draw(theme.getString("title"), theme.getString("subtitle"), rgb(theme, "accent"),
                rgb(theme, "accent_dark"), rgb(theme, "btn_left"), rgb(theme, "btn_right"), theme.getString("emblem"));
        String preview = req.optString("preview", "");
        if (!preview.isEmpty()) {
            try (OutputStream out = new FileOutputStream(preview)) {
                bmp.compress(Bitmap.CompressFormat.PNG, 100, out);
            }
        }
        // Straight-alpha BGRA rows, top to bottom: System.Drawing's Format32bppArgb in memory.
        int[] argb = new int[W * H];
        bmp.getPixels(argb, 0, W, 0, 0, W, H);
        byte[] bgra = new byte[W * H * 4];
        for (int i = 0; i < argb.length; i++) {
            int p = argb[i];
            bgra[4 * i] = (byte) p;
            bgra[4 * i + 1] = (byte) (p >> 8);
            bgra[4 * i + 2] = (byte) (p >> 16);
            bgra[4 * i + 3] = (byte) (p >>> 24);
        }
        bmp.recycle();
        File out = new File(req.getString("out"));
        try (OutputStream os = new FileOutputStream(out)) {
            os.write(bgra);
        } catch (IOException e) {
            throw new IOException("writing " + out, e);
        }
    }

    private static int rgb(JSONObject theme, String key) throws Exception {
        JSONArray c = theme.getJSONArray(key);
        return Color.rgb(c.getInt(0), c.getInt(1), c.getInt(2));
    }

    private static int argb(int a, int rgb) {
        return (rgb & 0x00FFFFFF) | (a << 24);
    }

    static Bitmap draw(String title, String subtitle, int accent, int accentDark, int btnLeft, int btnRight,
                       String emblem) {
        Bitmap bmp = Bitmap.createBitmap(W, H, Bitmap.Config.ARGB_8888);
        bmp.eraseColor(Color.TRANSPARENT);
        SeasonArt a = new SeasonArt(new Canvas(bmp), accent, accentDark);
        a.paint(title, subtitle, btnLeft, btnRight, emblem);
        return bmp;
    }

    // ---------------------------------------------------------------- drawing primitives

    private static Paint fill(int color) {
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        p.setStyle(Paint.Style.FILL);
        p.setColor(color);
        return p;
    }

    private static Paint stroke(int color, float width) {
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        p.setStyle(Paint.Style.STROKE);
        p.setStrokeWidth(width);
        p.setColor(color);
        return p;
    }

    private static Path polygon(float... xy) {
        Path path = new Path();
        path.moveTo(xy[0], xy[1]);
        for (int i = 2; i < xy.length; i += 2) path.lineTo(xy[i], xy[i + 1]);
        path.close();
        return path;
    }

    private Paint font(Typeface face, float px, int color) {
        Paint p = fill(color);
        p.setTypeface(face);
        p.setTextSize(px);
        p.setSubpixelText(true);
        return p;
    }

    /** System.Drawing DrawString(x, y): (x, y) is the top-left of the line box, with GDI+'s left padding. */
    private void text(String s, Paint p, float x, float y) {
        Paint.FontMetrics fm = p.getFontMetrics();
        g.drawText(s, x + p.getTextSize() / 6f, y - fm.ascent, p);
    }

    /** GDI+ MeasureString width, which includes the same padding on both sides. */
    private static float measure(String s, Paint p) {
        return p.measureText(s) + p.getTextSize() / 3f;
    }

    private void textCentered(String s, Paint p, RectF box) {
        Paint.FontMetrics fm = p.getFontMetrics();
        p.setTextAlign(Paint.Align.CENTER);
        g.drawText(s, box.centerX(), box.centerY() - (fm.ascent + fm.descent) / 2f, p);
        p.setTextAlign(Paint.Align.LEFT);
    }

    /** PathGradientBrush over an ellipse: center color fading to the surround color at the edge. */
    private void ellipseGlow(RectF box, int center, int edge) {
        float rx = box.width() / 2f, ry = box.height() / 2f;
        RadialGradient shader = new RadialGradient(0, 0, rx, center, edge, Shader.TileMode.CLAMP);
        Matrix m = new Matrix();
        m.setScale(1f, ry / rx);
        m.postTranslate(box.centerX(), box.centerY());
        shader.setLocalMatrix(m);
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        p.setShader(shader);
        g.drawOval(box, p);
    }

    // ---------------------------------------------------------------- the atlas

    private void emblem(float cx, float cy, float r, String kind) {
        Path outer = polygon(cx, cy - r, cx + r * 0.92f, cy, cx, cy + r, cx - r * 0.92f, cy);
        float ir = r * 0.78f;
        Path inner = polygon(cx, cy - ir, cx + ir * 0.92f, cy, cx, cy + ir, cx - ir * 0.92f, cy);
        Paint dark = fill(Color.argb(235, 16, 20, 28));
        Paint acc = fill(accent);
        g.drawPath(outer, dark);
        g.drawPath(outer, stroke(accent, Math.max(1.6f, r * 0.08f)));
        g.drawPath(inner, stroke(Color.argb(220, 255, 255, 255), Math.max(1.0f, r * 0.035f)));
        switch (kind) {
            case "shinra":  // Midgar reactor / tower skyline
                g.drawRect(new RectF(cx - r * 0.14f, cy - r * 0.52f, cx + r * 0.14f, cy + r * 0.40f), acc);
                g.drawRect(new RectF(cx - r * 0.42f, cy - r * 0.24f, cx - r * 0.22f, cy + r * 0.40f), acc);
                g.drawRect(new RectF(cx + r * 0.22f, cy - r * 0.24f, cx + r * 0.42f, cy + r * 0.40f), acc);
                g.drawRect(new RectF(cx - r * 0.56f, cy + r * 0.28f, cx + r * 0.56f, cy + r * 0.42f), acc);
                break;
            case "dragon":  // twin angular wings + central crest
                g.drawPath(polygon(cx - r * 0.08f, cy + r * 0.10f, cx - r * 0.62f, cy - r * 0.38f,
                        cx - r * 0.48f, cy + r * 0.26f), acc);
                g.drawPath(polygon(cx + r * 0.08f, cy + r * 0.10f, cx + r * 0.62f, cy - r * 0.38f,
                        cx + r * 0.48f, cy + r * 0.26f), acc);
                g.drawPath(polygon(cx, cy - r * 0.56f, cx + r * 0.18f, cy + r * 0.05f, cx, cy + r * 0.56f,
                        cx - r * 0.18f, cy + r * 0.05f), acc);
                break;
            case "highway": {  // speed chevrons + 4-point star
                Paint p = stroke(accent, Math.max(2.0f, r * 0.11f));
                for (int i = 0; i < 3; i++) {
                    float yy = cy - r * 0.26f + i * (r * 0.26f);
                    g.drawLine(cx - r * 0.46f, yy + r * 0.12f, cx, yy - r * 0.10f, p);
                    g.drawLine(cx, yy - r * 0.10f, cx + r * 0.46f, yy + r * 0.12f, p);
                }
                g.drawPath(polygon(cx, cy - r * 0.56f, cx + r * 0.12f, cy - r * 0.34f, cx, cy - r * 0.22f,
                        cx - r * 0.12f, cy - r * 0.34f), acc);
                break;
            }
            default: {  // Gold Saucer 8-point crown star
                float[] pts = new float[32];
                for (int i = 0; i < 16; i++) {
                    double ang = i * Math.PI / 8.0 - Math.PI / 2.0;
                    float rad = (i % 2 == 0) ? r * 0.58f : r * 0.25f;
                    pts[2 * i] = (float) (cx + Math.cos(ang) * rad);
                    pts[2 * i + 1] = (float) (cy + Math.sin(ang) * rad);
                }
                g.drawPath(polygon(pts), acc);
                g.drawOval(new RectF(cx - r * 0.16f, cy - r * 0.16f, cx + r * 0.16f, cy + r * 0.16f), dark);
                break;
            }
        }
    }

    private void paint(String title, String subtitle, int btnLeft, int btnRight, String emblemKind) {
        int white = Color.argb(255, 245, 250, 255);
        int black = Color.argb(255, 10, 12, 16);
        int shadow = Color.argb(180, 0, 0, 0);

        // 1. T_TextImageBattlePassTitle: (1, 1, 578, 127)
        ellipseGlow(new RectF(24, 6, 24 + 530, 6 + 30), Color.argb(200, 12, 16, 22), Color.argb(0, 12, 16, 22));
        Paint topSeason = font(bold, 13.5f, accent);
        Paint topSub = font(regular, 13.5f, white);
        float w1 = measure(title, topSeason);
        float total = w1 + 14 + measure(subtitle, topSub);
        float tx = (580 - total) / 2f;
        text(title, topSeason, tx, 12);
        text(subtitle, topSub, tx + w1 + 14, 12);

        RectF ribbon = new RectF(74, 42, 74 + 432, 42 + 52);
        Paint rib = new Paint(Paint.ANTI_ALIAS_FLAG);
        rib.setShader(new LinearGradient(0, ribbon.top, 0, ribbon.bottom, accent, accentDark, Shader.TileMode.CLAMP));
        g.drawRect(ribbon, rib);
        Paint speed = stroke(argb(140, accent), 1.5f);
        for (int ly = 44; ly <= 92; ly += 4) {
            g.drawLine(16, ly, 74, ly, speed);
            g.drawLine(506, ly, 564, ly, speed);
        }
        textCentered("S E A S O N   P A S S", font(regular, 34, black), new RectF(74, 43, 74 + 432, 43 + 52));
        ellipseGlow(new RectF(70, 96, 70 + 440, 96 + 26), Color.argb(165, 0, 0, 0), Color.argb(0, 0, 0, 0));

        // 2. T_TextImageSeasonTitle: (1, 130, 354, 105)
        emblem(54, 182, 38, emblemKind);
        text(title, font(bold, 34, shadow), 108, 148);
        text(title, font(bold, 34, accent), 106, 146);
        text(subtitle, font(regular, 17, shadow), 110, 194);
        text(subtitle, font(regular, 17, white), 108, 192);

        // 3. T_ButtonGlobalMenuSeason1 (deselected): (1, 237, 335, 57)
        Paint btn1 = new Paint(Paint.ANTI_ALIAS_FLAG);
        btn1.setShader(new LinearGradient(1, 0, 1 + 335, 0, argb(232, btnLeft), argb(228, btnRight), Shader.TileMode.CLAMP));
        g.drawPath(polygon(1, 237, 268, 237, 324, 293, 1, 293), btn1);
        g.drawLine(1, 238, 268, 238, stroke(Color.argb(160, 220, 235, 245), 1.5f));
        emblem(114, 265, 21, emblemKind);
        text(title, font(bold, 19, shadow), 149, 245);
        text(title, font(bold, 19, white), 148, 244);
        Paint line = stroke(argb(120, accent), 1.0f);
        g.drawLine(148, 270, 270, 270, line);
        text("SEASON PASS", font(bold, 11.5f, white), 148, 273);

        // 4. T_ButtonGlobalMenuSeason2 (selected): (1, 296, 335, 57)
        Paint btn2 = new Paint(Paint.ANTI_ALIAS_FLAG);
        btn2.setShader(new LinearGradient(1, 0, 1 + 335, 0, Color.argb(245, 22, 68, 136), Color.argb(242, 34, 98, 198),
                Shader.TileMode.CLAMP));
        g.drawPath(polygon(1, 296, 268, 296, 324, 352, 1, 352), btn2);
        g.drawLine(1, 351, 323, 351, stroke(Color.argb(230, 56, 224, 255), 2.5f));
        emblem(114, 324, 21, emblemKind);
        text(title, font(bold, 19, shadow), 149, 304);
        text(title, font(bold, 19, accent), 148, 303);
        g.drawLine(148, 329, 270, 329, line);
        text("SEASON PASS", font(bold, 11.5f, white), 148, 332);
    }
}
