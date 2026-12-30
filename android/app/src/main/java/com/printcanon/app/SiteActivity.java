package com.printcanon.app;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.print.PrintAttributes;
import android.print.PrintManager;
import android.util.Base64;
import android.view.Menu;
import android.view.MenuItem;
import android.webkit.CookieManager;
import android.webkit.JavascriptInterface;
import android.webkit.URLUtil;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Locale;
import java.util.UUID;

/**
 * متصفح عادي داخل التطبيق للمواقع التي لا تفتح إلا في متصفح يستعمله إنسان. المستخدم يتصفح الموقع ويجتاز فحصه بنفسه.
 * ما يختار تنزيله أو معاينته يذهب إلى المعاينة من الذاكرة، ولا يُحفظ أي ملف على الهاتف.
 */
public class SiteActivity extends Activity {
    /** الملف الجاهز، تقرؤه MainActivity مرة واحدة. */
    static volatile byte[] file;
    static volatile String fileName;

    private static final int MAX = 40_000_000;
    /** ملف PDF الذي يعرضه الموقع داخل الصفحة: عارض مثل viewer.html?file=x.pdf أو إطار يفتح x.pdf مباشرة. */
    private static final String FIND = "(function(){var s=[];document.querySelectorAll('iframe,embed,object').forEach(function(e){"
            + "var u=e.src||e.data||e.getAttribute('data-src');if(!u)return;try{u=new URL(u,location.href);"
            + "['file','url','src','pdf'].forEach(function(k){var v=u.searchParams.get(k);if(v&&/\\.pdf($|[?#])/i.test(v))s.push(new URL(v,u).href)});"
            + "if(/\\.pdf$/i.test(u.pathname))s.push(u.href)}catch(x){}});return s[0]||''})()";

    /** عارض PDF.js المفتوح في الصفحة: نأخذ الملف الذي يعرضه للمستخدم الآن. */
    private static final String VIEWER = "(function(){var seen='';function look(w){var a;try{a=w.PDFViewerApplication}catch(e){return null}"
            + "if(a){if(a.pdfDocument)return a.pdfDocument;seen='wait'}"
            + "var f;try{f=w.document.querySelectorAll('iframe')}catch(e){return null}"
            + "for(var i=0;i<f.length;i++){if(f[i].offsetHeight<100)continue;var d=look(f[i].contentWindow);if(d)return d}return null}"
            + "var d=look(window);if(!d)return seen;"
            + "d.getData().then(function(b){var r=new FileReader();r.onload=function(){"
            + "PrintCanonSite.file('KEY',document.title,r.result.split(',')[1]||'')};r.readAsDataURL(new Blob([b]))})"
            + ".catch(function(){PrintCanonSite.file('KEY','','')});return 'ok'})()";

    private WebView web;
    private boolean direct = false; // بلا كمبيوتر: زر «طباعة» يفتح نافذة أندرويد مباشرة
    private Direct.Internet net;
    private String wanted; // رمز مؤقت لملف blob طلبه المستخدم
    private volatile boolean busy = false;
    private final java.util.Set<String> tried = new java.util.HashSet<>();

    private static String t(String ar, String fr) {
        return "fr".equals(Locale.getDefault().getLanguage()) ? fr : ar;
    }

    static boolean isWeb(String url) {
        return url != null && url.matches("(?i)https?://.+");
    }

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        final String url = getIntent().getStringExtra("url");
        final String plain = getIntent().getStringExtra("text"); // نص مشترك بلا رابط
        direct = getIntent().getBooleanExtra("direct", false);
        if (plain == null && !isWeb(url)) {
            finish();
            return;
        }
        web = new WebView(this);
        setContentView(web);
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setBuiltInZoomControls(true);
        web.getSettings().setDisplayZoomControls(false);
        web.getSettings().setUseWideViewPort(true);
        web.getSettings().setLoadWithOverviewMode(true);
        web.getSettings().setAllowFileAccess(false);
        web.getSettings().setAllowContentAccess(false);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);
        web.addJavascriptInterface(new Blob(), "PrintCanonSite");
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                return !isWeb(r.getUrl().toString()); // لا تفتح الإعلانات تطبيقات أخرى
            }

            @Override
            public void onPageStarted(WebView v, String u, android.graphics.Bitmap icon) {
                setTitle(Uri.parse(u).getHost());
            }

            @Override
            public void onPageFinished(WebView v, String u) { // الصفحة تعرض ملفًا: معاينة فورية دون أي ضغط
                if (plain != null) {
                    if (!busy) printPage();
                    busy = true;
                    return;
                }
                if (busy || !isWeb(u)) return;
                v.evaluateJavascript(FIND, r -> {
                    String f = text(r);
                    if (isWeb(f) && tried.add(f)) fetch(f, URLUtil.guessFileName(f, null, "application/pdf"));
                });
            }
        });
        web.setWebChromeClient(new WebChromeClient());
        web.setDownloadListener((u, agent, disposition, mime, size) -> {
            String name = URLUtil.guessFileName(u, disposition, mime);
            if (u.startsWith("blob:") || u.startsWith("data:")) readBlob(u, name);
            else fetch(u, name);
        });
        if (plain != null) {
            web.loadDataWithBaseURL(null, "<meta name='viewport' content='width=device-width'><body dir='auto' style='font:16px sans-serif;white-space:pre-wrap;overflow-wrap:anywhere'>"
                    + android.text.TextUtils.htmlEncode(plain), "text/html", "utf-8", null);
            return;
        }
        if (direct) {
            setTitle(t("جارٍ الاتصال بالإنترنت…", "Connexion à Internet…"));
            net = new Direct.Internet(this);
            net.open(ok -> {
                if (isFinishing() || isDestroyed()) return;
                if (ok) {
                    web.loadUrl(url);
                    Toast.makeText(this, t("اضغط «طباعة» عندما يظهر ما تريد طباعته", "Touchez « Imprimer » quand le document est affiché"), Toast.LENGTH_LONG).show();
                    return;
                }
                new android.app.AlertDialog.Builder(this)
                        .setTitle(t("لا يوجد إنترنت", "Pas d'Internet"))
                        .setMessage(t("واي فاي الطابعة بلا إنترنت. شغّل بيانات الهاتف ليفتح الرابط، وأبقِ الواي فاي متصلًا بالطابعة.",
                                "Le Wi-Fi de l'imprimante n'a pas Internet. Activez les données mobiles pour ouvrir le lien, en restant connecté à l'imprimante."))
                        .setPositiveButton(t("إعادة المحاولة", "Réessayer"), (d, w) -> recreate())
                        .setNegativeButton(t("إلغاء", "Annuler"), (d, w) -> finish())
                        .setOnCancelListener(d -> finish())
                        .show();
            });
            return;
        }
        web.loadUrl(url);
        Toast.makeText(this, t("افتح الملف ثم اضغط «معاينة»، أو زر «تحميل» في الموقع. لا يُحفظ شيء على الهاتف.",
                "Ouvrez le document puis « Aperçu », ou le bouton « Télécharger » du site. Rien n'est enregistré."), Toast.LENGTH_LONG).show();
    }

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        menu.add(0, 1, 0, getIntent().getBooleanExtra("direct", false) ? t("طباعة", "Imprimer") : t("معاينة", "Aperçu")).setShowAsAction(MenuItem.SHOW_AS_ACTION_ALWAYS);
        menu.add(0, 2, 0, t("فتح في متصفح الهاتف", "Ouvrir dans le navigateur"));
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        if (getIntent().getStringExtra("text") != null) {
            if (item.getItemId() == 1) printPage();
            return true;
        }
        if (item.getItemId() == 2) {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(web.getUrl() == null ? getIntent().getStringExtra("url") : web.getUrl())));
                Toast.makeText(this, t("في المتصفح: ⋮ ← مشاركة ← طباعة ← اختر طابعتك", "Dans le navigateur : ⋮ → Partager → Imprimer → votre imprimante"), Toast.LENGTH_LONG).show();
            } catch (Exception ignored) {
            }
            return true;
        }
        if (item.getItemId() != 1 || busy) return true;
        // الملف المفتوح الآن في العارض أولًا: المستخدم قد ينتقل بين النماذج دون أن يتغير رابط الصفحة
        final String key = UUID.randomUUID().toString();
        web.evaluateJavascript(VIEWER.replace("KEY", key), r -> {
            String state = text(r);
            if ("ok".equals(state)) {
                busy = true;
                wanted = key;
                setTitle(t("جارٍ تجهيز المعاينة…", "Préparation de l'aperçu…"));
                web.postDelayed(() -> {
                    if (!key.equals(wanted)) return;
                    wanted = null;
                    done(null, "");
                }, 60000);
            } else if ("wait".equals(state)) {
                Toast.makeText(this, t("الملف ما زال يُحمَّل، أعد المحاولة بعد لحظات", "Le document se charge encore, réessayez dans un instant"), Toast.LENGTH_LONG).show();
            } else {
                web.evaluateJavascript(FIND, x -> {
                    String u = text(x);
                    if (isWeb(u)) fetch(u, URLUtil.guessFileName(u, null, "application/pdf"));
                    else if (direct) printPage(); // نافذة أندرويد تعرض المعاينة قبل الطباعة
                    else noFile();
                });
            }
        });
        return true;
    }

    private static String text(String js) {
        try {
            return new org.json.JSONArray("[" + js + "]").optString(0);
        } catch (Exception e) {
            return "";
        }
    }

    /** لا نطبع صفحة الموقع بدل الملف دون أن يعلم المستخدم. */
    private void noFile() {
        new android.app.AlertDialog.Builder(this)
                .setTitle(t("لم أجد ملفًا في الصفحة", "Aucun document trouvé"))
                .setMessage(t("إن كان الملف ظاهرًا، فاضغط زر التنزيل في الموقع أو في العارض (») لتظهر معاينته.\n\nأو اطبع صفحة الموقع كما هي.",
                        "Si le document est affiché, utilisez le bouton de téléchargement du site ou du lecteur (») pour l'aperçu.\n\nOu imprimez la page du site telle quelle."))
                .setPositiveButton(t("طباعة الصفحة", "Imprimer la page"), (d, w) -> printPage())
                .setNegativeButton(t("إلغاء", "Annuler"), null)
                .show();
    }

    /** لا يوجد ملف في الصفحة: نافذة طباعة أندرويد للصفحة نفسها، وفيها المعاينة والطابعات. */
    private void printPage() {
        String name = web.getTitle() == null || web.getTitle().isEmpty() ? "Web" : web.getTitle();
        ((PrintManager) getSystemService(Context.PRINT_SERVICE)).print(name, web.createPrintDocumentAdapter(name),
                new PrintAttributes.Builder().setMediaSize(PrintAttributes.MediaSize.ISO_A4).build());
    }

    private void fetch(final String url, final String name) {
        if (busy) return;
        busy = true;
        setTitle(t("جارٍ تجهيز المعاينة…", "Préparation de l'aperçu…"));
        final String agent = web.getSettings().getUserAgentString(), from = web.getUrl();
        new Thread(() -> {
            byte[] data = null;
            try {
                data = download(url, agent, from);
            } catch (Exception ignored) {
            }
            final byte[] d = data;
            runOnUiThread(() -> done(d, name));
        }).start();
    }

    /** تنزيل عادي بجلسة المستخدم في هذا المتصفح، كما يفعل مدير التنزيل، لكن إلى الذاكرة. */
    private static byte[] download(String url, String agent, String from) throws IOException {
        for (int i = 0; i < 8; i++) {
            if (!isWeb(url)) throw new IOException("scheme");
            HttpURLConnection c = (HttpURLConnection) new URL(Uri.encode(url, "@#&=*+-_.,:!?()/~'%;$[]")).openConnection();
            try {
                c.setInstanceFollowRedirects(false);
                c.setConnectTimeout(10000);
                c.setReadTimeout(30000);
                c.setRequestProperty("User-Agent", agent);
                String cookie = CookieManager.getInstance().getCookie(url);
                if (cookie != null) c.setRequestProperty("Cookie", cookie);
                if (from != null) c.setRequestProperty("Referer", Uri.encode(from, "@#&=*+-_.,:!?()/~'%;$[]"));
                int code = c.getResponseCode();
                if (code >= 300 && code < 400 && c.getHeaderField("Location") != null) {
                    url = new URL(new URL(url), c.getHeaderField("Location")).toString();
                    continue;
                }
                if (code != 200) throw new IOException("HTTP " + code);
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                try (InputStream in = c.getInputStream()) {
                    byte[] b = new byte[65536];
                    int n;
                    while ((n = in.read(b)) > 0) {
                        out.write(b, 0, n);
                        if (out.size() > MAX) throw new IOException("too big");
                    }
                }
                return out.toByteArray();
            } finally {
                c.disconnect();
            }
        }
        throw new IOException("redirects");
    }

    private void readBlob(String url, String name) {
        if (busy) return;
        busy = true;
        wanted = UUID.randomUUID().toString();
        web.evaluateJavascript("fetch(" + JSONObject.quote(url) + ").then(r=>r.blob()).then(b=>{const f=new FileReader();"
                + "f.onload=()=>PrintCanonSite.file('" + wanted + "'," + JSONObject.quote(name) + ",f.result.split(',')[1]||'');"
                + "f.readAsDataURL(b)}).catch(()=>PrintCanonSite.file('" + wanted + "','',''))", null);
    }

    private class Blob {
        @JavascriptInterface
        public void file(String key, String name, String base64) {
            runOnUiThread(() -> {
                if (key == null || !key.equals(wanted) || base64 == null || base64.length() > MAX * 4L / 3) return;
                wanted = null;
                byte[] d = null;
                try {
                    d = Base64.decode(base64, Base64.DEFAULT);
                } catch (IllegalArgumentException ignored) {
                }
                done(d, name);
            });
        }
    }

    /** نوع الملف من محتواه: .pdf أو صورة أو Word، وإلا null. */
    static String type(byte[] d) {
        if (d == null || d.length < 12) return null;
        for (int i = 0; i < Math.min(1024, d.length - 4); i++)
            if (d[i] == '%' && d[i + 1] == 'P' && d[i + 2] == 'D' && d[i + 3] == 'F') return ".pdf";
        if ((d[0] & 255) == 0xFF && (d[1] & 255) == 0xD8) return ".jpg";
        if ((d[0] & 255) == 0x89 && d[1] == 'P' && d[2] == 'N' && d[3] == 'G') return ".png";
        if (d[0] == 'R' && d[1] == 'I' && d[2] == 'F' && d[3] == 'F' && d[8] == 'W' && d[9] == 'E') return ".webp";
        if (d[0] == 'P' && d[1] == 'K' && d[2] == 3 && new String(d, 0, Math.min(d.length, 4000), java.nio.charset.StandardCharsets.ISO_8859_1).contains("[Content_Types]"))
            return ".docx";
        return null;
    }

    private void done(byte[] data, String name) {
        busy = false;
        if (isFinishing() || isDestroyed()) return;
        String ext = type(data);
        if (ext == null) {
            setTitle(Uri.parse(web.getUrl() == null ? "" : web.getUrl()).getHost());
            Toast.makeText(this, t("تعذّر قراءة الملف من الموقع", "Impossible de lire le fichier du site"), Toast.LENGTH_LONG).show();
            return;
        }
        file = data;
        fileName = PrintClient.fileName(name).replaceFirst("(\\.[A-Za-z0-9]{2,5})?\\.pdf$", "") + ext;
        setResult(RESULT_OK, new Intent());
        finish();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        if (net != null) net.close();
        if (web != null) {
            web.stopLoading();
            web.setWebViewClient(new WebViewClient());
            web.setDownloadListener(null);
            web.clearCache(true);
            ((android.view.ViewGroup) web.getParent()).removeView(web);
            web.destroy();
        }
        super.onDestroy();
    }
}
