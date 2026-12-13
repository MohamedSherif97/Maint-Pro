package com.maintpro.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.graphics.Color;
import android.view.Gravity;
import android.text.InputType;
import android.widget.Toast;

public class MainActivity extends Activity {
    private static final String PREFS = "maintpro_settings";
    private static final String KEY_URL = "server_url";
    private WebView web;
    private ProgressBar progress;
    private TextView status;
    private SharedPreferences prefs;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(Color.rgb(20,42,67));
        getWindow().setNavigationBarColor(Color.rgb(20,42,67));
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String url = prefs.getString(KEY_URL, "");
        if (url == null || url.trim().isEmpty()) showSetup(); else showWeb(url);
    }

    private void showSetup() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setGravity(Gravity.CENTER_HORIZONTAL);
        root.setPadding(dp(24), dp(40), dp(24), dp(24));
        root.setBackgroundColor(Color.rgb(246,248,251));

        TextView logo = new TextView(this);
        logo.setText("MaintPro"); logo.setTextColor(Color.rgb(31,58,95));
        logo.setTextSize(32); logo.setGravity(Gravity.CENTER); logo.setTypeface(null, 1);
        root.addView(logo, new LinearLayout.LayoutParams(-1, dp(64)));

        TextView desc = new TextView(this);
        desc.setText("إدارة الصيانة والشركات\nللبدء، أدخل رابط السيرفر الآمن الخاص بحسابك.");
        desc.setTextColor(Color.DKGRAY); desc.setTextSize(16); desc.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams dlp = new LinearLayout.LayoutParams(-1, -2); dlp.setMargins(0, dp(18), 0, dp(22)); root.addView(desc, dlp);

        EditText input = new EditText(this);
        input.setSingleLine(true); input.setHint("https://your-company.example.com");
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setText(prefs.getString(KEY_URL, ""));
        root.addView(input, new LinearLayout.LayoutParams(-1, dp(54)));

        Button go = new Button(this); go.setText("حفظ وفتح MaintPro");
        LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(-1, dp(52)); blp.setMargins(0, dp(18), 0, 0); root.addView(go, blp);
        go.setOnClickListener(v -> {
            String value = input.getText().toString().trim();
            if (!value.startsWith("https://") || value.length() < 12 || value.contains(" ")) {
                Toast.makeText(this, "لازم تدخل رابط يبدأ بـ https://", Toast.LENGTH_LONG).show(); return;
            }
            Uri parsed = Uri.parse(value);
            if (parsed.getHost() == null) { Toast.makeText(this, "الرابط غير صحيح", Toast.LENGTH_LONG).show(); return; }
            prefs.edit().putString(KEY_URL, value.replaceAll("/+$", "")).apply();
            showWeb(prefs.getString(KEY_URL, value));
        });

        TextView note = new TextView(this);
        note.setText("ملحوظة: التطبيق يحتاج سيرفر MaintPro منشورًا على الإنترنت بشهادة HTTPS. التطبيق لا ينشئ الاستضافة أو قاعدة البيانات تلقائيًا.");
        note.setTextColor(Color.GRAY); note.setTextSize(13);
        LinearLayout.LayoutParams nlp = new LinearLayout.LayoutParams(-1, -2); nlp.setMargins(0, dp(24), 0, 0); root.addView(note, nlp);
        setContentView(root);
    }

    private void showWeb(String baseUrl) {
        LinearLayout root = new LinearLayout(this); root.setOrientation(LinearLayout.VERTICAL);
        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progress.setMax(100); root.addView(progress, new LinearLayout.LayoutParams(-1, dp(3)));
        status = new TextView(this); status.setText("جاري الاتصال بـ MaintPro..."); status.setTextSize(12); status.setPadding(dp(12), dp(4), dp(12), dp(4));
        root.addView(status, new LinearLayout.LayoutParams(-1, -2));
        web = new WebView(this); root.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(root);

        WebSettings s = web.getSettings(); s.setJavaScriptEnabled(true); s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true); s.setLoadWithOverviewMode(true); s.setUseWideViewPort(true);
        s.setAllowFileAccess(false); s.setAllowContentAccess(false); s.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptCookie(true); CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);
        web.setWebChromeClient(new WebChromeClient() {
            @Override public void onProgressChanged(WebView view, int p) { progress.setProgress(p); progress.setVisibility(p >= 100 ? View.GONE : View.VISIBLE); }
            @Override public void onReceivedTitle(WebView view, String title) { if (title != null && !title.isEmpty()) status.setText(title); }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override public void onPageStarted(WebView view, String url, Bitmap icon) { progress.setVisibility(View.VISIBLE); status.setText("جاري التحميل..."); }
            @Override public void onPageFinished(WebView view, String url) { status.setText("متصل بـ MaintPro"); }
            @Override public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl(); String scheme = uri.getScheme() == null ? "" : uri.getScheme();
                if (scheme.equals("https") && uri.getHost() != null && uri.getHost().equals(Uri.parse(baseUrl).getHost())) return false;
                if (scheme.equals("tel") || scheme.equals("mailto") || scheme.equals("https")) {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, uri)); } catch (Exception ignored) {}
                    return true;
                }
                return true;
            }
            @Override public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) status.setText("تعذر الاتصال. راجع الإنترنت ورابط السيرفر.");
            }
        });
        web.setDownloadListener((url, userAgent, contentDisposition, mimeType, contentLength) -> {
            try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url))); }
            catch (Exception e) { Toast.makeText(this, "تعذر فتح الملف", Toast.LENGTH_SHORT).show(); }
        });
        web.loadUrl(baseUrl);
    }

    @Override public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else new AlertDialog.Builder(this).setMessage("هل تريد إغلاق MaintPro؟")
            .setNegativeButton("إلغاء", null).setPositiveButton("إغلاق", (d,w) -> finish()).show();
    }
    private int dp(int value) { return (int)(value * getResources().getDisplayMetrics().density + 0.5f); }
}
