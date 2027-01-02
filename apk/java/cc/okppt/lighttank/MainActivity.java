package cc.okppt.lighttank;

import android.app.Activity;
import android.content.pm.ActivityInfo;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.Toast;

/**
 * 光影坦克 · Android 壳
 *
 * 设计取舍：**默认直接加载线上地址**，而不是把 HTML 打进包里当主界面。
 * 理由：这游戏是"一个单文件 + 公共 MQTT 房间"，联机靠同一份协议。
 * 如果 APK 内置一份 HTML，线上每次更新（改数值、修同步）APK 就和网页版不是同一版了，
 * 会出现"手机端和电脑端打架看不见对方/规则不一致"。
 * 所以这里做成薄壳：页面永远来自 games.okppt.cc，和浏览器里打开的是同一份代码，天然能联机。
 * 只在完全连不上服务器时（断网/域名挂了），退回包里自带的离线副本，保证还能单手练习。
 */
public class MainActivity extends Activity {

    /** 线上入口：和 web 端同一个地址、同一份代码 */
    static final String ONLINE = "https://games.okppt.cc/arcade/lighttank/";
    /** 离线兜底：打包时放进去的那份单文件版 */
    static final String OFFLINE = "file:///android_asset/index.html";

    private WebView web;
    private long lastBackAt = 0;
    private boolean fellBack = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE);

        web = new WebView(this);
        web.setBackgroundColor(Color.BLACK);
        FrameLayout root = new FrameLayout(this);
        root.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);      // 昵称 / 设备号 / "上次开的房间"都靠 localStorage
        s.setDatabaseEnabled(true);
        s.setAllowFileAccess(true);        // 离线副本走 file://
        s.setAllowContentAccess(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        s.setMediaPlaybackRequiresUserGesture(false);   // 开着炮不用先点一下才出声
        if (Build.VERSION.SDK_INT >= 21) {
            s.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);
        }
        s.setUserAgentString(s.getUserAgentString() + " LightTankAPK/1.0.50");

        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, String url) {
                if (url == null) return true;
                return !(url.startsWith("http://") || url.startsWith("https://") || url.startsWith("file://"));
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest req, WebResourceError err) {
                // 只有主文档挂了才切离线；某个贴图 404 不该把整页换掉
                if (Build.VERSION.SDK_INT >= 23 && req != null && !req.isForMainFrame()) return;
                fallbackToOffline();
            }

            @SuppressWarnings("deprecation")
            @Override
            public void onReceivedError(WebView v, int code, String desc, String failingUrl) {
                if (Build.VERSION.SDK_INT >= 23) return;    // 23+ 用上面那个带 isForMainFrame 的回调
                fallbackToOffline();
            }

            @Override
            public void onReceivedHttpError(WebView v, WebResourceRequest req, android.webkit.WebResourceResponse res) {
                // 服务器活着但主文档 4xx/5xx（nginx 挂了、证书页、404）也要能退回离线
                if (Build.VERSION.SDK_INT >= 23 && req != null && !req.isForMainFrame()) return;
                fallbackToOffline();
            }
        });

        web.loadUrl(ONLINE);
        goImmersive();
    }

    private void fallbackToOffline() {
        if (fellBack) return;
        fellBack = true;
        Toast.makeText(this, "连不上 games.okppt.cc，已切到离线单机", Toast.LENGTH_LONG).show();
        if (web != null) web.loadUrl(OFFLINE);
    }

    /** 全屏沉浸：把状态栏/导航栏收掉，横屏游戏才不被吃掉画面 */
    private void goImmersive() {
        View decor = getWindow().getDecorView();
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            android.view.WindowInsetsController c = getWindow().getInsetsController();
            if (c != null) {
                c.hide(android.view.WindowInsets.Type.statusBars() | android.view.WindowInsets.Type.navigationBars());
                c.setSystemBarsBehavior(
                        android.view.WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        } else {
            decor.setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY);
        }
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) goImmersive();
    }

    /** 返回键：二次确认退出，避免打着打着误触一下就把游戏关了 */
    @Override
    public boolean onKeyDown(int keyCode, KeyEvent event) {
        if (keyCode == KeyEvent.KEYCODE_BACK) {
            long now = System.currentTimeMillis();
            if (now - lastBackAt < 2000) {
                finish();
                return true;
            }
            lastBackAt = now;
            Toast.makeText(this, "再按一次退出（对局中的进度会丢）", Toast.LENGTH_SHORT).show();
            return true;
        }
        return super.onKeyDown(keyCode, event);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
        goImmersive();
    }

    @Override
    protected void onPause() {
        if (web != null) web.onPause();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            try {
                ViewGroup p = (ViewGroup) web.getParent();
                if (p != null) p.removeView(web);
                web.destroy();
            } catch (Throwable ignored) {
            }
            web = null;
        }
        super.onDestroy();
    }
}
