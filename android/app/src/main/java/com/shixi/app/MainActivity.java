package com.shixi.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.pm.ApplicationInfo;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.view.Gravity;
import android.view.WindowManager;
import android.webkit.CookieManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;


import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Iterator;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * TickPlan Android 壳：
 * - 加载 APK 内置 index.html（离线移动版，无服务器也能用）。
 * - 通过 AndroidBridge.postJson 代发 DeepSeek 接口请求，规避 WebView CORS。
 * - 只加载本地 file:///android_asset/ 内容，外部链接一律交给系统浏览器打开。
 */
public class MainActivity extends Activity {
    private static final String TAG = "TickPlan";
    private static final int REQUEST_FILE = 1001;
    private static final String PAGE_URL = "file:///android_asset/index.html";

    private WebView webView;
    private WebView courseWebView;
    private FrameLayout courseLayer;
    private LinearLayout courseBar;
    private ValueCallback<Uri[]> filePathCallback;
    private int insetLeft = 0, insetTop = 0, insetRight = 0, insetBottom = 0;
    private final ExecutorService executor = Executors.newCachedThreadPool();
    private final Handler mainHandler = new Handler(Looper.getMainLooper());

    private static final int REQUEST_NOTIFY = 2001;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true);
        }
        getWindow().setStatusBarColor(Color.parseColor("#fffef5"));
        getWindow().setNavigationBarColor(Color.parseColor("#fffef5"));
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            View decor = getWindow().getDecorView();
            decor.setSystemUiVisibility(decor.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            View decor = getWindow().getDecorView();
            decor.setSystemUiVisibility(decor.getSystemUiVisibility() | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        }
        // Android 15 / targetSdk 35 默认沉浸式布局：状态栏、导航栏与刘海区域由原生层显式让位。
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1) {
            WindowManager.LayoutParams params = getWindow().getAttributes();
            params.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_NEVER;
            getWindow().setAttributes(params);
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            getWindow().setNavigationBarDividerColor(Color.parseColor("#fffef5"));
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            getWindow().setDecorFitsSystemWindows(false);
        }

        webView = new WebView(this);
        webView.setBackgroundColor(Color.parseColor("#fffef5"));
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(true);
        settings.setAllowContentAccess(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setMediaPlaybackRequiresUserGesture(true);
        settings.setTextZoom(100);
        settings.setCacheMode(WebSettings.LOAD_NO_CACHE);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        settings.setUserAgentString(settings.getUserAgentString() + " TickPlanAndroid/1.0.0");

        // 把系统栏 / 刘海的安全区作为 WebView 内边距：顶部时间信号电量和底部手势条不会遮挡内容。
        webView.setOnApplyWindowInsetsListener((view, insets) -> {
            insetLeft = insets.getSystemWindowInsetLeft();
            insetTop = insets.getSystemWindowInsetTop();
            insetRight = insets.getSystemWindowInsetRight();
            insetBottom = insets.getSystemWindowInsetBottom();
            view.setPadding(insetLeft, insetTop, insetRight, insetBottom);
            return insets;
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                if (url == null) return true;
                if (url.startsWith("file:///android_asset/")) return false;
                if (url.startsWith("http://") || url.startsWith("https://")) {
                    try {
                        startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                    } catch (Exception ignored) {
                        Log.w(TAG, "cannot open external url");
                    }
                    return true;
                }
                return true;
            }
        });

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback, FileChooserParams params) {
                if (filePathCallback != null) filePathCallback.onReceiveValue(null);
                filePathCallback = callback;
                try {
                    Intent intent = params.createIntent();
                    intent.addCategory(Intent.CATEGORY_OPENABLE);
                    intent.setType("image/*");
                    startActivityForResult(Intent.createChooser(intent, "选择图片"), REQUEST_FILE);
                    return true;
                } catch (Exception e) {
                    filePathCallback = null;
                    Toast.makeText(MainActivity.this, "无法打开图片选择器", Toast.LENGTH_SHORT).show();
                    return false;
                }
            }
        });

        webView.addJavascriptInterface(new JsBridge(), "AndroidBridge");
        setContentView(webView);
        buildCourseLayer();
        webView.loadUrl(PAGE_URL);
    }
    /** 应用内教务登录/抓取网页层：登录后能直接读回当前课表页 HTML 交给 AI 解析。 */
    @SuppressLint("SetJavaScriptEnabled")
    private void buildCourseLayer() {
        courseLayer = new FrameLayout(this);
        courseLayer.setBackgroundColor(Color.parseColor("#ffffff"));
        courseLayer.setVisibility(View.GONE);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);

        courseBar = new LinearLayout(this);
        courseBar.setOrientation(LinearLayout.HORIZONTAL);
        courseBar.setGravity(Gravity.CENTER_VERTICAL);
        courseBar.setBackgroundColor(Color.parseColor("#ffffff"));
        Button back = new Button(this);
        back.setText("返回");
        back.setTextSize(14);
        back.setOnClickListener(v -> closeCourseLogin());
        TextView label = new TextView(this);
        label.setText("登录并进入课表页后，点「抓取当前页」");
        label.setTextSize(12);
        label.setTextColor(Color.parseColor("#5f6368"));
        label.setGravity(Gravity.CENTER);
        label.setLayoutParams(new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        Button grab = new Button(this);
        grab.setText("抓取当前页");
        grab.setTextSize(14);
        grab.setOnClickListener(v -> grabCoursePage());
        courseBar.addView(back);
        courseBar.addView(label);
        courseBar.addView(grab);
        root.addView(courseBar, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        courseWebView = new WebView(this);
        courseWebView.setBackgroundColor(Color.parseColor("#ffffff"));
        WebSettings cs = courseWebView.getSettings();
        cs.setJavaScriptEnabled(true);
        cs.setDomStorageEnabled(true);
        cs.setDatabaseEnabled(true);
        cs.setAllowFileAccess(true);
        cs.setSupportZoom(true);
        cs.setBuiltInZoomControls(true);
        cs.setDisplayZoomControls(false);
        cs.setUserAgentString("Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Mobile Safari/537.36 TickPlanAndroid/1.0.0");
        CookieManager.getInstance().setAcceptCookie(true);
        courseWebView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return false;
            }
        });
        courseWebView.setWebChromeClient(new WebChromeClient());
        root.addView(courseWebView, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        courseLayer.addView(root, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT));
        addContentView(courseLayer, new WindowManager.LayoutParams(
                WindowManager.LayoutParams.MATCH_PARENT, WindowManager.LayoutParams.MATCH_PARENT));
    }

    private void openCourseLogin(String url) {
        if (courseLayer == null || courseWebView == null) return;
        runOnUiThread(() -> {
            int pad = (int) (12 * getResources().getDisplayMetrics().density);
            courseBar.setPadding(pad, insetTop + pad / 2, pad, pad / 2);
            courseLayer.setVisibility(View.VISIBLE);
            try { courseWebView.loadUrl(url); } catch (Exception e) { Toast.makeText(MainActivity.this, "无法打开该网址", Toast.LENGTH_SHORT).show(); }
        });
    }

    private void closeCourseLogin() {
        if (courseLayer == null) return;
        runOnUiThread(() -> courseLayer.setVisibility(View.GONE));
    }

    private void grabCoursePage() {
        if (courseWebView == null) return;
        courseWebView.evaluateJavascript(
                "(function(){try{return document.documentElement?document.documentElement.outerHTML:'';}catch(e){return '';}})()",
                value -> {
                    String html = value == null ? "" : value;
                    try {
                        Object decoded = new org.json.JSONTokener(html).nextValue();
                        if (decoded instanceof String) html = (String) decoded;
                    } catch (Exception ignored) { }
                    if (html.length() > 1500000) html = html.substring(0, 1500000);
                    final String pageHtml = html;
                    closeCourseLogin();
                    mainHandler.post(() -> {
                        try {
                            String js = "window.__nativeCoursePageHtml && window.__nativeCoursePageHtml("
                                    + JSONObject.quote(pageHtml) + ");";
                            webView.evaluateJavascript(js, null);
                        } catch (Exception e) {
                            Log.w(TAG, "deliver course html failed: " + e.getClass().getSimpleName());
                        }
                    });
                });
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQUEST_FILE || filePathCallback == null) return;
        Uri[] results = null;
        if (resultCode == RESULT_OK && data != null) {
            ClipData clip = data.getClipData();
            if (clip != null && clip.getItemCount() > 0) {
                results = new Uri[clip.getItemCount()];
                for (int i = 0; i < clip.getItemCount(); i++) {
                    results[i] = clip.getItemAt(i).getUri();
                }
            } else if (data.getDataString() != null) {
                results = new Uri[]{Uri.parse(data.getDataString())};
            }
        }
        filePathCallback.onReceiveValue(results);
        filePathCallback = null;
    }

    @Override
    public void onBackPressed() {
        if (courseLayer != null && courseLayer.getVisibility() == View.VISIBLE) {
            closeCourseLogin();
            return;
        }
        webView.evaluateJavascript(
            "(function(){try{return !!(window.__onAndroidBack && window.__onAndroidBack());}catch(e){return false;}})()",
            value -> {
                if (!"true".equals(value)) runOnUiThread(this::superBack);
            }
        );
    }

    private void superBack() {
        super.onBackPressed();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (webView != null) webView.onPause();
        if (courseWebView != null) courseWebView.onPause();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webView != null) webView.onResume();
        if (courseWebView != null) courseWebView.onResume();
    }
    @Override
    protected void onDestroy() {
        executor.shutdownNow();
        if (courseWebView != null) {
            courseWebView.destroy();
            courseWebView = null;
        }
        if (webView != null) {
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }

    /** 供前端 JS 调用的原生能力；只注入本地资产页面。 */
    public class JsBridge {
        /** 异步 POST JSON；结果通过 window.__nativeHttpResult 回调给 JS。 */
        @JavascriptInterface
        public void postJson(String requestId, String url, String headersJson, String body, int timeoutMs) {
            executor.execute(() -> {
                String payload;
                HttpURLConnection connection = null;
                try {
                    URL target = new URL(url);
                    String protocol = target.getProtocol();
                    if (!"http".equals(protocol) && !"https".equals(protocol)) {
                        throw new IllegalArgumentException("unsupported protocol");
                    }
                    connection = (HttpURLConnection) target.openConnection();
                    connection.setRequestMethod("POST");
                    int timeout = Math.max(3000, Math.min(90000, timeoutMs));
                    connection.setConnectTimeout(timeout);
                    connection.setReadTimeout(timeout);
                    connection.setDoOutput(true);
                    connection.setDoInput(true);
                    connection.setUseCaches(false);
                    connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                    if (headersJson != null && !headersJson.isEmpty()) {
                        JSONObject headers = new JSONObject(headersJson);
                        Iterator<String> keys = headers.keys();
                        while (keys.hasNext()) {
                            String key = keys.next();
                            connection.setRequestProperty(key, headers.getString(key));
                        }
                    }
                    byte[] bytes = body == null ? new byte[0] : body.getBytes(StandardCharsets.UTF_8);
                    connection.setFixedLengthStreamingMode(bytes.length);
                    try (OutputStream os = connection.getOutputStream()) {
                        os.write(bytes);
                        os.flush();
                    }
                    int status = connection.getResponseCode();
                    InputStream stream = (status >= 200 && status < 300)
                            ? connection.getInputStream() : connection.getErrorStream();
                    String response = readStream(stream, 2 * 1024 * 1024);
                    JSONObject result = new JSONObject();
                    result.put("ok", status >= 200 && status < 300);
                    result.put("status", status);
                    result.put("body", response);
                    payload = result.toString();
                } catch (SocketTimeoutException e) {
                    payload = "{\"ok\":false,\"status\":0,\"error\":\"timeout\"}";
                } catch (Exception e) {
                    Log.w(TAG, "postJson failed: " + e.getClass().getSimpleName());
                    payload = "{\"ok\":false,\"status\":0,\"error\":\"network\"}";
                } finally {
                    if (connection != null) connection.disconnect();
                }
                deliver(requestId, payload);
            });
        }

        /** 异步 GET 网页文本（抓取课程表页面等）；结果同样通过 window.__nativeHttpResult 回调给 JS。 */
        /** 在应用内打开教务登录页，用户登录后可把当前课表页 HTML 交回 AI 解析。 */
        @JavascriptInterface
        public void openCourseLogin(String url) {
            if (url != null && url.matches("^https?://.*")) MainActivity.this.openCourseLogin(url);
        }

        @JavascriptInterface
        public void closeCourseLogin() {
            MainActivity.this.closeCourseLogin();
        }

        @JavascriptInterface
        public void getText(String requestId, String url, int timeoutMs) {
            executor.execute(() -> {
                String payload;
                HttpURLConnection connection = null;
                try {
                    URL target = new URL(url);
                    String protocol = target.getProtocol();
                    if (!"http".equals(protocol) && !"https".equals(protocol)) {
                        throw new IllegalArgumentException("unsupported protocol");
                    }
                    connection = (HttpURLConnection) target.openConnection();
                    connection.setRequestMethod("GET");
                    int timeout = Math.max(3000, Math.min(90000, timeoutMs));
                    connection.setConnectTimeout(timeout);
                    connection.setReadTimeout(timeout);
                    connection.setInstanceFollowRedirects(true);
                    connection.setRequestProperty("User-Agent", "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Mobile Safari/537.36 TickPlan/1.9");
                    connection.setRequestProperty("Accept", "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8");
                    connection.setRequestProperty("Accept-Language", "zh-CN,zh;q=0.9,en;q=0.6");
                    int status = connection.getResponseCode();
                    InputStream stream = (status >= 200 && status < 300)
                            ? connection.getInputStream() : connection.getErrorStream();
                    byte[] raw = readBytes(stream, 2 * 1024 * 1024);
                    String contentType = connection.getContentType() == null ? "" : connection.getContentType().toLowerCase();
                    String response;
                    int csIdx = contentType.indexOf("charset=");
                    if (csIdx >= 0) {
                        String cs = contentType.substring(csIdx + 8).split(";")[0].trim().replace("\"", "");
                        try {
                            response = new String(raw, java.nio.charset.Charset.forName(cs));
                        } catch (Exception ex) {
                            response = new String(raw, StandardCharsets.UTF_8);
                        }
                    } else {
                        String utf = new String(raw, StandardCharsets.UTF_8);
                        if (utf.indexOf('\uFFFD') >= 0) {
                            try {
                                response = new String(raw, java.nio.charset.Charset.forName("GB18030"));
                            } catch (Exception ex) {
                                response = utf;
                            }
                        } else {
                            response = utf;
                        }
                    }
                    JSONObject result = new JSONObject();
                    result.put("ok", status >= 200 && status < 300);
                    result.put("status", status);
                    result.put("body", response);
                    payload = result.toString();
                } catch (SocketTimeoutException e) {
                    payload = "{\"ok\":false,\"status\":0,\"error\":\"timeout\"}";
                } catch (Exception e) {
                    Log.w(TAG, "getText failed: " + e.getClass().getSimpleName());
                    payload = "{\"ok\":false,\"status\":0,\"error\":\"network\"}";
                } finally {
                    if (connection != null) connection.disconnect();
                }
                deliver(requestId, payload);
            });
        }

        private byte[] readBytes(InputStream stream, int limit) throws IOException {
            if (stream == null) return new byte[0];
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int count, total = 0;
            while ((count = stream.read(buffer)) != -1) {
                total += count;
                if (total > limit) break;
                bos.write(buffer, 0, count);
            }
            stream.close();
            return bos.toByteArray();
        }

        private String readStream(InputStream stream, int limit) throws IOException {
            if (stream == null) return "";
            ByteArrayOutputStream bos = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int count, total = 0;
            while ((count = stream.read(buffer)) != -1) {
                total += count;
                if (total > limit) break;
                bos.write(buffer, 0, count);
            }
            stream.close();
            return new String(bos.toByteArray(), StandardCharsets.UTF_8);
        }

        private void deliver(String requestId, String payload) {
            mainHandler.post(() -> {
                try {
                    String js = "window.__nativeHttpResult && window.__nativeHttpResult("
                            + JSONObject.quote(requestId) + "," + JSONObject.quote(payload) + ");";
                    webView.evaluateJavascript(js, null);
                } catch (Exception e) {
                    Log.w(TAG, "deliver failed: " + e.getClass().getSimpleName());
                }
            });
        }

        @JavascriptInterface
        public void copyText(String text) {
            mainHandler.post(() -> {
                try {
                    ClipboardManager manager = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                    if (manager != null) {
                        manager.setPrimaryClip(ClipData.newPlainText("TickPlan", text == null ? "" : text));
                        Toast.makeText(MainActivity.this, "已复制", Toast.LENGTH_SHORT).show();
                    }
                } catch (Exception e) {
                    Log.w(TAG, "copy failed: " + e.getClass().getSimpleName());
                }
            });
        }

        @JavascriptInterface
        public void shareText(String title, String text) {
            mainHandler.post(() -> {
                try {
                    Intent send = new Intent(Intent.ACTION_SEND);
                    send.setType("text/plain");
                    send.putExtra(Intent.EXTRA_SUBJECT, title == null ? "TickPlan" : title);
                    send.putExtra(Intent.EXTRA_TEXT, text == null ? "" : text);
                    startActivity(Intent.createChooser(send, "分享"));
                } catch (Exception e) {
                    Log.w(TAG, "share failed: " + e.getClass().getSimpleName());
                }
            });
        }
        @JavascriptInterface
        public void toast(String message) {
            mainHandler.post(() -> Toast.makeText(MainActivity.this, message == null ? "" : message, Toast.LENGTH_SHORT).show());
        }

        /** 供设置页“系统栏适配自检”显示真实数值。 */
        @JavascriptInterface
        public String getInsets() {
            try {
                JSONObject result = new JSONObject();
                result.put("top", insetTop);
                result.put("bottom", insetBottom);
                result.put("left", insetLeft);
                result.put("right", insetRight);
                result.put("sdk", Build.VERSION.SDK_INT);
                result.put("cutout", Build.VERSION.SDK_INT >= Build.VERSION_CODES.O_MR1 ? "NEVER" : "NOT_APPLICABLE");
                result.put("decorFits", Build.VERSION.SDK_INT >= Build.VERSION_CODES.R ? false : true);
                return result.toString();
            } catch (Exception e) {
                return "{\"top\":0,\"bottom\":0,\"left\":0,\"right\":0,\"sdk\":0,\"cutout\":\"UNKNOWN\",\"decorFits\":true}";
            }
        }

        @JavascriptInterface
        public String getAppInfo() {
            return "{\"name\":\"TickPlan\",\"version\":\"1.0.0\",\"platform\":\"android\"}";
        }
    }
}
