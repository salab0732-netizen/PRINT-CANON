package com.printcanon.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.provider.OpenableColumns;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions;
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning;
import com.google.mlkit.vision.barcode.common.Barcode;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

public class MainActivity extends Activity {

    private static final int REQ_FILE = 1, REQ_SITE = 2, REQ_DIRECT = 3;
    private boolean siteOpen = false;
    private volatile byte[] siteFile;
    private String siteName;
    private boolean pendingSite = false; // ملف جاء من متصفح الموقع وينتظر الصفحة

    private WebView web;
    private SharedPreferences prefs;
    private ValueCallback<Uri[]> filePathCallback;
    private final ArrayList<Uri> pendingShares = new ArrayList<>();
    private boolean launchedByShare = false;
    private String pendingText; // نص أو رابط مشترك
    private String pendingTitle;
    private String sharedText; // سُلّم للصفحة، ويُعاد تسليمه عند تبديل الكمبيوتر
    /** ملفات «مشاركة» التي سُلّمت لصفحة الطباعة، وتقرؤها الصفحة من SHARED_PATH. */
    private final ArrayList<Uri> pageShares = new ArrayList<>();
    private static final String SHARED_PATH = "/__shared/";
    private boolean pageFailed = false;

    private Computers pcs; // يُستعمل من الواجهة فقط
    private Computers.Pc current;
    private volatile String base = ""; // عنوان الكمبيوتر الذي ردّ الآن
    private String wantedPrinter; // اختيرت من «طابعاتي»
    private int search = 0;
    private boolean pageReady = false; // صفحة الطباعة مفتوحة وتستقبل الأوامر
    private static final String RETRY = "printcanon://retry", OPEN_FILE = "printcanon://file", OPEN_LINK = "printcanon://link";
    private Ipp.Printer direct; // الطابعة المتصلة الآن بلا كمبيوتر، أو null

    /** النص حسب لغة الهاتف: فرنسي، وإلا عربي. */
    private static String t(String ar, String fr) {
        return "fr".equals(Locale.getDefault().getLanguage()) ? fr : ar;
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        prefs = getSharedPreferences("cfg", MODE_PRIVATE);

        web = new WebView(this);
        setContentView(web);

        WebSettings st = web.getSettings();
        st.setJavaScriptEnabled(true);
        st.setDomStorageEnabled(true);

        web.addJavascriptInterface(new PageStore(), "PrintCanonApp");

        web.setWebViewClient(new WebViewClient() {
            @SuppressWarnings("deprecation")
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, String url) {
                if (RETRY.equals(url)) connect(null);
                else if (OPEN_FILE.equals(url)) pickDirect();
                else if (OPEN_LINK.equals(url)) askLink();
                else return false;
                return true;
            }

            @Override
            public void onPageStarted(WebView v, String url, Bitmap icon) {
                pageFailed = false;
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                if (isServerPage(url)) {
                    v.clearHistory();
                    deliverToPage();
                } // عند الفشل تبقى الملفات منتظرة حتى «إعادة المحاولة»
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest req) {
                return openShared(req.getUrl());
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame()) {
                    pageFailed = true;
                    showNotFound();
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView w, ValueCallback<Uri[]> cb, FileChooserParams p) {
                if (filePathCallback != null) filePathCallback.onReceiveValue(null);
                filePathCallback = cb;
                try {
                    startActivityForResult(p.createIntent(), REQ_FILE);
                } catch (Exception e) {
                    filePathCallback = null;
                    return false;
                }
                return true;
            }
        });

        collectShares(getIntent());
        if (!launchedByShare && System.currentTimeMillis() - prefs.getLong("lastCheck", 0) > 12L * 3600 * 1000) {
            prefs.edit().putLong("lastCheck", System.currentTimeMillis()).apply();
            checkUpdate(false);
        }
        loadComputers();
        connect(null); // الملفات المشتركة تُسلَّم في onPageFinished
    }

    // ------------------------------------------------------------ الربط بصفحة الطباعة
    private boolean isServerPage(String url) {
        return !pageFailed && !base.isEmpty() && url != null && (url.equals(base) || url.startsWith(base + "/"));
    }

    /** يعطي الصفحة رمز PIN والملفات. لا طباعة من هنا أبدًا: الصفحة تعرض المعاينة أولًا. */
    private void deliverToPage() {
        web.evaluateJavascript("typeof window.printCanonText==='function'", r -> {
            if (!"true".equals(r)) {
                if (pendingText != null || !pendingShares.isEmpty()) {
                    new AlertDialog.Builder(this)
                            .setTitle(t("حدّث برنامج الكمبيوتر", "Mettez à jour le programme du PC"))
                            .setMessage(t("المعاينة قبل الطباعة تحتاج WiFiPrint 1.5 أو أحدث على الكمبيوتر.",
                                    "L'aperçu avant impression demande WiFiPrint 1.5 ou plus récent sur le PC."))
                            .setPositiveButton("OK", null)
                            .show();
                }
                return;
            }
            pageReady = true;
            web.evaluateJavascript("printCanonPin(" + JSONObject.quote(current == null ? "" : current.pin) + ")", null);
            applyWantedPrinter();
            if (pendingSite) {
                pendingSite = false;
                pendingText = sharedText = null;
                HashMap<String, String> o = new HashMap<>();
                o.put("name", siteName);
                o.put("url", SHARED_PATH + "site");
                web.evaluateJavascript("printCanonShared([" + new JSONObject(o) + "])", null);
                return;
            }
            if (pendingText != null) {
                web.evaluateJavascript("printCanonText(" + JSONObject.quote(pendingText) + ","
                        + JSONObject.quote(pendingTitle == null ? "" : pendingTitle) + ")", null);
                sharedText = pendingText;
                pendingText = null;
                return;
            }
            if (pendingShares.isEmpty()) return;
            JSONArray items = new JSONArray();
            synchronized (pageShares) {
                pageShares.clear();
                pageShares.addAll(pendingShares);
                pendingShares.clear();
                for (int i = 0; i < pageShares.size(); i++) {
                    HashMap<String, String> o = new HashMap<>();
                    o.put("name", displayName(pageShares.get(i)));
                    o.put("url", SHARED_PATH + i);
                    items.put(new JSONObject(o));
                }
            }
            web.evaluateJavascript("printCanonShared(" + items + ")", null);
        });
    }

    private WebResourceResponse openShared(Uri url) {
        String path = url.getPath();
        if (path == null || !path.startsWith(SHARED_PATH) || base.isEmpty() || !url.toString().startsWith(base + SHARED_PATH)) return null;
        if (path.equals(SHARED_PATH + "site")) {
            byte[] d = siteFile;
            return d == null ? null : new WebResourceResponse("application/octet-stream", null, new java.io.ByteArrayInputStream(d));
        }
        try {
            Uri file;
            synchronized (pageShares) {
                file = pageShares.get(Integer.parseInt(path.substring(SHARED_PATH.length())));
            }
            return new WebResourceResponse("application/octet-stream", null, getContentResolver().openInputStream(file));
        } catch (Exception e) {
            return null; // يصل الطلب إلى الخادم فيردّ 404 وتعرض الصفحة خطأ
        }
    }

    // ------------------------------------------------------------ أجهزة الكمبيوتر والطابعات

    /** تستعمله صفحة الطباعة لحفظ خيارات كل طابعة. لا يعطيها رمز PIN ولا قائمة الأجهزة. */
    private class PageStore {
        @JavascriptInterface
        public String load(String pc) {
            return prefs.getString("page_" + pc, "");
        }

        @JavascriptInterface
        public void save(String pc, String json) {
            if (pc != null && pc.length() <= 40 && json != null && json.length() < 200000)
                prefs.edit().putString("page_" + pc, json).apply();
        }

        /** الموقع لا يفتح إلا في متصفح: يتصفحه المستخدم بنفسه داخل التطبيق. */
        @JavascriptInterface
        public void openSite(String url) {
            runOnUiThread(() -> {
                if (!pageReady || siteOpen || !SiteActivity.isWeb(url)) return;
                siteOpen = true;
                startActivityForResult(new Intent(MainActivity.this, SiteActivity.class).putExtra("url", url), REQ_SITE);
            });
        }

        @JavascriptInterface
        public void printers(String pc, String json) {
            runOnUiThread(() -> {
                Computers.Pc p = pcs.byId(pc);
                if (p == null || p != current) return;
                try {
                    List<Computers.Printer> l = Computers.parsePrinters(new JSONArray(json));
                    p.printers.clear();
                    p.printers.addAll(l);
                    saveComputers();
                } catch (Exception ignored) {
                }
            });
        }
    }

    private void loadComputers() {
        pcs = Computers.parse(prefs.getString("pcs", "[]"));
        String old = prefs.getString("server", ""); // إعدادات 1.5
        if (pcs.list.isEmpty() && !old.isEmpty()) {
            Computers.Pc p = fromAddress(old);
            if (p != null) {
                p.pin = prefs.getString("pin", "");
                pcs.add(p);
            }
        }
        int i = prefs.getInt("current", 0);
        current = i >= 0 && i < pcs.list.size() ? pcs.list.get(i) : null;
    }

    private void saveComputers() {
        prefs.edit().putString("pcs", pcs.json()).putInt("current", Math.max(0, pcs.list.indexOf(current))).apply();
    }

    /** 192.168.1.4 أو 192.168.1.4:8765، وإلا null. */
    private Computers.Pc fromAddress(String s) {
        s = s.trim().replaceFirst("^https?://", "").replaceFirst("/.*$", "");
        if (!s.matches("[A-Za-z0-9.-]+(:[0-9]{1,5})?")) return null;
        Computers.Pc p = new Computers.Pc();
        int k = s.indexOf(':');
        if (k > 0) p.port = s.substring(k + 1);
        p.ips.add(k > 0 ? s.substring(0, k) : s);
        return p;
    }

    private void message(String title, String text, String link) {
        String html = "<html dir='" + t("rtl", "ltr") + "'><meta name='viewport' content='width=device-width'><body style='font-family:sans-serif;text-align:center;padding:40px 20px'><h3>"
                + title + "</h3><p>" + text + "</p>" + link + "</body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    private void showNotFound() {
        base = "";
        message(t("تعذّر الاتصال بالكمبيوتر", "Impossible de joindre l'ordinateur"),
                t("تأكد أن البرنامج يعمل على الكمبيوتر وأن الهاتف على الشبكة نفسها (وأوقف VPN). إن تغيّر عنوان الكمبيوتر فامسح رمز QR مرة أخرى، وتبقى إعداداتك محفوظة.",
                        "Vérifiez que le programme tourne sur le PC et que le téléphone est sur le même réseau (VPN désactivé). Si l'adresse du PC a changé, scannez à nouveau le QR : vos réglages sont conservés."),
                "<p><a href='" + RETRY + "'>" + t("إعادة المحاولة", "Réessayer") + "</a></p>");
    }

    /** يتصل بالجهاز only، أو (null) بآخر جهاز استُعمل إن كان متاحًا وإلا بأي جهاز محفوظ متاح. */
    private void connect(final Computers.Pc only) {
        final int my = ++search;
        direct = null;
        if (only != null) prefs.edit().remove("useDirect").apply(); // اختار كمبيوترًا
        final String useDirect = only != null ? "" : prefs.getString("useDirect", "");
        base = "";
        pageReady = false;
        setTitle(only != null ? only.title() : "Print Canon");
        message(only != null ? t("جارٍ البحث عن الكمبيوتر…", "Recherche de l'ordinateur…") : t("جارٍ البحث عن الطابعة…", "Recherche de l'imprimante…"), only != null ? android.text.TextUtils.htmlEncode(only.title()) : "", "");
        final List<Computers.Pc> list = only != null ? Collections.singletonList(only) : new ArrayList<>(pcs.list);
        final Computers.Pc prefer = only != null ? only : current;
        new Thread(() -> {
            // المختارة مباشرة أولًا، ثم الكمبيوتر، ثم أي طابعة على الواي فاي بلا كمبيوتر
            Ipp.Printer d = useDirect.isEmpty() ? null : Direct.find1(this, useDirect);
            final Computers.Found f = d != null ? null : Computers.find(list, prefer);
            if (d == null && f == null && only == null) {
                List<Ipp.Printer> any = Direct.find(this, "");
                if (!any.isEmpty()) d = any.get(0);
            }
            final Ipp.Printer found = d;
            runOnUiThread(() -> {
                if (my != search || isFinishing()) return; // بدأ بحث أحدث
                if (found != null) {
                    openDirect(found);
                    return;
                }
                if (f == null && pcs.list.isEmpty()) {
                    showNotFound();
                    addComputer();
                    return;
                }
                if (f == null || !pcs.list.contains(f.pc)) {
                    wantedPrinter = null;
                    showNotFound();
                    return;
                }
                current = pcs.confirm(f);
                saveComputers();
                base = f.base();
                setTitle(current.title());
                web.loadUrl(base + "/");
            });
        }).start();
    }

    // ------------------------------------------------------------ بلا كمبيوتر

    private void openDirect(Ipp.Printer p) {
        direct = p;
        wantedPrinter = null;
        setTitle(p.model);
        String name = android.text.TextUtils.htmlEncode(p.model), b = "<p><a style='display:block;padding:14px;border-radius:10px;background:#1a56a8;color:#fff;text-decoration:none' href='";
        message("🟢 " + name, t("متصل بالطابعة مباشرة، بلا كمبيوتر.<br>من أي تطبيق: مشاركة ← Print Canon.", "Connecté directement à l'imprimante, sans ordinateur.<br>Depuis une appli : Partager → Print Canon."),
                b + OPEN_LINK + "'>" + t("طباعة رابط", "Imprimer un lien") + "</a></p>" + b + OPEN_FILE + "'>" + t("طباعة ملف أو صورة", "Imprimer un fichier ou une image") + "</a></p>"
                        + "<p><small>" + t("في نافذة الطباعة اختر من الأعلى: ", "Dans la fenêtre d'impression, choisissez en haut : ") + name + t(" (مباشرة)", " (direct)") + "</small></p>");
        if (pendingText != null) {
            String s = pendingText;
            sharedText = s;
            pendingText = null;
            openText(s);
        } else if (!pendingShares.isEmpty()) {
            List<Uri> l = new ArrayList<>(pendingShares);
            synchronized (pageShares) { // ينتقل مع المستخدم إن اختار كمبيوترًا
                pageShares.clear();
                pageShares.addAll(l);
            }
            pendingShares.clear();
            printUris(l);
        }
    }

    /** رابط: يُفتح في متصفح التطبيق. نص بلا رابط: يُطبع كما هو. */
    private void openText(String s) {
        if (siteOpen) return;
        String url = Documents.link(s);
        Intent i = new Intent(this, SiteActivity.class).putExtra("direct", true);
        if (url != null) i.putExtra("url", url);
        else i.putExtra("text", s.length() > 200000 ? s.substring(0, 200000) : s);
        siteOpen = true;
        startActivityForResult(i, REQ_SITE);
    }

    private void askLink() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(20), dp(12), dp(20), 0);
        final EditText e = input(box, t("الصق الرابط", "Collez le lien"), "");
        e.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        new AlertDialog.Builder(this)
                .setTitle(t("طباعة رابط", "Imprimer un lien"))
                .setView(box)
                .setPositiveButton(t("فتح", "Ouvrir"), (d, w) -> {
                    String s = e.getText().toString().trim();
                    if (Documents.link(s) == null && s.matches("[^\\s/]+\\.[^\\s]+")) s = "https://" + s;
                    if (Documents.link(s) != null) openText(s);
                    else Toast.makeText(this, t("رابط غير صالح", "Lien non valide"), Toast.LENGTH_LONG).show();
                })
                .setNegativeButton(t("إلغاء", "Annuler"), null)
                .show();
    }

    private void pickDirect() {
        try {
            startActivityForResult(new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                    .putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"application/pdf", "image/*"}), REQ_DIRECT);
        } catch (Exception e) {
            Toast.makeText(this, t("لا يوجد تطبيق لاختيار الملفات", "Aucune appli pour choisir un fichier"), Toast.LENGTH_LONG).show();
        }
    }

    private void printUris(final List<Uri> uris) {
        new Thread(() -> {
            List<byte[]> data = new ArrayList<>();
            for (Uri u : uris) {
                try (InputStream in = getContentResolver().openInputStream(u)) {
                    ByteArrayOutputStream o = new ByteArrayOutputStream();
                    byte[] b = new byte[65536];
                    int n;
                    while ((n = in.read(b)) > 0 && o.size() < 60_000_000) o.write(b, 0, n);
                    data.add(o.toByteArray());
                } catch (Exception | OutOfMemoryError e) {
                    data.add(null);
                }
            }
            printData(data, displayName(uris.get(0)));
        }).start();
    }

    /** يفتح نافذة الطباعة في أندرويد: فيها المعاينة والنسخ والصفحات. لا يُستدعى من الخيط الرئيسي. */
    private void printData(List<byte[]> data, final String name) {
        final List<byte[]> docs = new ArrayList<>();
        List<byte[]> images = new ArrayList<>();
        boolean bad = false;
        for (byte[] d : data) {
            String type = SiteActivity.type(d);
            if (".pdf".equals(type)) docs.add(d);
            else if (type != null && !".docx".equals(type)) images.add(d);
            else bad = true;
        }
        try {
            if (!images.isEmpty()) docs.add(Documents.fromImages(images));
        } catch (Exception | OutOfMemoryError e) {
            bad = true;
        }
        final boolean failed = bad;
        runOnUiThread(() -> {
            if (isFinishing() || isDestroyed()) return;
            if (failed) new AlertDialog.Builder(this)
                    .setTitle(t("ملف لا يُطبع بلا كمبيوتر", "Fichier non imprimable sans PC"))
                    .setMessage(t("الطباعة المباشرة تقبل PDF والصور والروابط والنصوص. ملفات Word تحتاج الكمبيوتر، أو احفظها PDF أولًا.",
                            "L'impression directe accepte PDF, images, liens et textes. Pour Word, utilisez le PC ou enregistrez d'abord en PDF."))
                    .setPositiveButton("OK", null).show();
            for (byte[] d : docs) Documents.print(this, d, name);
        });
    }

    private void applyWantedPrinter() {
        if (wantedPrinter == null) return;
        web.evaluateJavascript("window.printCanonPrinter&&printCanonPrinter(" + JSONObject.quote(wantedPrinter) + ")", null);
        wantedPrinter = null;
    }

    private void chooseDirect(String uid) {
        prefs.edit().putString("useDirect", uid).apply();
        choose(null, null);
    }

    private void choose(Computers.Pc p, String printer) {
        wantedPrinter = printer;
        if (p != null && p == current && pageReady) {
            applyWantedPrinter();
            return;
        }
        // الملف المشترك ينتقل مع المستخدم إلى الكمبيوتر الآخر
        if (pendingText == null && pendingShares.isEmpty()) {
            pendingText = sharedText;
            synchronized (pageShares) {
                pendingShares.addAll(pageShares);
            }
        }
        connect(p);
    }

    /** «طابعاتي»: المفضلة أولًا، ثم طابعات كل كمبيوتر تحت اسمه وحالته الآن. */
    private void showPrinters() {
        if (pcs.list.isEmpty() && Direct.saved(this).isEmpty()) {
            addComputer();
            return;
        }
        final LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(box);
        final AlertDialog dlg = new AlertDialog.Builder(this)
                .setTitle(t("طابعاتي", "Mes imprimantes"))
                .setView(scroll)
                .setNeutralButton(t("إضافة كمبيوتر", "Ajouter un PC"), (d, w) -> addComputer())
                .setNegativeButton(t("إلغاء", "Annuler"), null)
                .create();
        final Map<Computers.Pc, Boolean> online = new HashMap<>(); // غير موجود = جارٍ الفحص
        fillPrinters(box, dlg, online);
        dlg.show();
        for (final Computers.Pc p : pcs.list) {
            Computers one = new Computers(); // نسخة للخيط الآخر
            one.list.add(p);
            final Computers.Pc copy = Computers.parse(one.json()).list.get(0);
            new Thread(() -> {
                final boolean ok = Computers.find(Collections.singletonList(copy), copy) != null;
                runOnUiThread(() -> {
                    online.put(p, ok);
                    if (dlg.isShowing()) fillPrinters(box, dlg, online);
                });
            }).start();
        }
    }

    private void fillPrinters(LinearLayout box, AlertDialog dlg, Map<Computers.Pc, Boolean> online) {
        box.removeAllViews();
        final Runnable refill = () -> fillPrinters(box, dlg, online);
        boolean title = false;
        List<Direct.Saved> saved = Direct.saved(this);
        if (!saved.isEmpty()) header(box, t("📱 مباشرة، بلا كمبيوتر", "📱 Direct, sans ordinateur"));
        for (final Direct.Saved s : saved)
            row(box, "🖨 " + s.model + (direct != null && direct.uid.equals(s.uid) ? "\n" + status(true) : ""), v -> {
                dlg.dismiss();
                chooseDirect(s.uid);
            });
        for (Computers.Pc p : pcs.list) {
            for (Computers.Printer x : p.printers) {
                if (!p.favs.contains(x.name)) continue;
                if (!title) header(box, t("★ المفضلة", "★ Favorites"));
                title = true;
                printerRow(box, dlg, p, x, x.title() + "\n" + p.title() + " · " + status(online.get(p)), refill);
            }
        }
        for (final Computers.Pc p : pcs.list) {
            LinearLayout h = header(box, "💻 " + p.title() + "\n" + status(online.get(p)));
            icon(h, "✎", t("تغيير الاسم", "Renommer"), v -> {
                dlg.dismiss();
                editComputer(p);
            });
            for (Computers.Printer x : p.printers) {
                if (p.favs.contains(x.name)) continue; // ظهرت في الأعلى
                printerRow(box, dlg, p, x, "🖨 " + x.title(), refill);
            }
            if (p.printers.isEmpty()) // لم يُفتح بعد
                row(box, t("اضغط للاتصال وعرض الطابعات", "Touchez pour se connecter et voir les imprimantes"), v -> {
                    dlg.dismiss();
                    choose(p, null);
                });
        }
    }

    private static String status(Boolean online) {
        return online == null ? t("… جارٍ الفحص", "… Vérification")
                : online ? t("🟢 متصل", "🟢 Connecté") : t("⚪ غير متصل", "⚪ Hors ligne");
    }

    private int dp(int n) {
        return (int) (n * getResources().getDisplayMetrics().density);
    }

    private LinearLayout header(LinearLayout box, String text) {
        LinearLayout r = row(box, text, null);
        r.setBackgroundColor(0x14000000);
        ((TextView) r.getChildAt(0)).setTypeface(Typeface.DEFAULT_BOLD);
        return r;
    }

    private void printerRow(LinearLayout box, AlertDialog dlg, Computers.Pc p, Computers.Printer x, String text, Runnable refill) {
        LinearLayout r = row(box, text, v -> {
            dlg.dismiss();
            choose(p, x.name);
        });
        final boolean fav = p.favs.contains(x.name);
        icon(r, fav ? "★" : "☆", fav ? t("إزالة من المفضلة", "Retirer des favorites") : t("إضافة إلى المفضلة", "Ajouter aux favorites"), v -> {
            if (fav) p.favs.remove(x.name);
            else p.favs.add(x.name);
            saveComputers();
            refill.run();
        });
    }

    private LinearLayout row(LinearLayout box, String text, View.OnClickListener click) {
        LinearLayout r = new LinearLayout(this);
        r.setGravity(Gravity.CENTER_VERTICAL);
        TextView v = new TextView(this);
        v.setText(text);
        v.setTextSize(16);
        v.setTextColor(0xFF202124);
        v.setMinHeight(dp(48));
        v.setGravity(Gravity.CENTER_VERTICAL | Gravity.START);
        v.setPadding(dp(24), dp(6), dp(8), dp(6));
        if (click != null) touchable(v, click);
        r.addView(v, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));
        box.addView(r);
        return r;
    }

    private void icon(LinearLayout r, String text, String what, View.OnClickListener click) {
        TextView v = new TextView(this);
        v.setText(text);
        v.setTextSize(22);
        v.setTextColor(0xFF1A56A8);
        v.setGravity(Gravity.CENTER);
        v.setContentDescription(what);
        touchable(v, click);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(dp(48), dp(48));
        lp.setMarginEnd(dp(8));
        r.addView(v, lp);
    }

    private void touchable(View v, View.OnClickListener click) {
        TypedValue bg = new TypedValue();
        getTheme().resolveAttribute(android.R.attr.selectableItemBackground, bg, true);
        v.setBackgroundResource(bg.resourceId);
        v.setOnClickListener(click);
    }

    private void showComputers() {
        if (pcs.list.isEmpty()) {
            addComputer();
            return;
        }
        String[] titles = new String[pcs.list.size()];
        for (int i = 0; i < titles.length; i++) titles[i] = pcs.list.get(i).title();
        final List<Computers.Pc> list = new ArrayList<>(pcs.list);
        new AlertDialog.Builder(this)
                .setTitle(t("أجهزة الكمبيوتر", "Ordinateurs"))
                .setItems(titles, (d, i) -> editComputer(list.get(i)))
                .setNegativeButton(t("إلغاء", "Annuler"), null)
                .show();
    }

    /** الخدمة تعمل عادة مباشرة بعد التثبيت، وبعض الهواتف تطلب تفعيلها. */
    private void showSystemPrint() {
        new AlertDialog.Builder(this)
                .setTitle(t("الطباعة من المواقع والتطبيقات", "Imprimer depuis les sites et applis"))
                .setMessage(t("عند الضغط على «طباعة» في أي موقع أو تطبيق، اختر طابعتك من القائمة أعلى النافذة ← «كل الطابعات».\n\nإن لم تظهر، افتح الإعدادات وفعّل Print Canon.",
                        "Après « Imprimer » dans un site ou une appli, choisissez votre imprimante dans la liste en haut → « Toutes les imprimantes ».\n\nSi elle n'apparaît pas, ouvrez les réglages et activez Print Canon."))
                .setPositiveButton(t("فتح الإعدادات", "Ouvrir les réglages"), (d, w) -> {
                    try {
                        startActivity(new Intent(android.provider.Settings.ACTION_PRINT_SETTINGS));
                    } catch (Exception e) {
                        Toast.makeText(this, t("ابحث عن «الطباعة» في إعدادات الهاتف", "Cherchez « Impression » dans les paramètres"), Toast.LENGTH_LONG).show();
                    }
                })
                .setNegativeButton(t("إغلاق", "Fermer"), null)
                .show();
    }

    private void addComputer() {
        new AlertDialog.Builder(this)
                .setTitle(t("إضافة كمبيوتر", "Ajouter un PC"))
                .setMessage(t("على الكمبيوتر: أيقونة البرنامج بجانب الساعة ← «ربط هاتف»، ثم امسح الرمز. مرة واحدة لكل كمبيوتر.",
                        "Sur le PC : icône près de l'horloge → connecter un téléphone, puis scannez le code. Une seule fois par PC."))
                .setPositiveButton(t("مسح QR", "Scanner le QR"), (d, w) -> scanQr())
                .setNeutralButton(t("إدخال العنوان يدويًا", "Saisir l'adresse"), (d, w) -> editComputer(null))
                .setNegativeButton(t("إلغاء", "Annuler"), null)
                .show();
    }

    private EditText input(LinearLayout box, String title, String value) {
        TextView l = new TextView(this);
        l.setText(title);
        box.addView(l);
        EditText e = new EditText(this);
        e.setSingleLine(true);
        e.setText(value);
        box.addView(e);
        return e;
    }

    /** p = null لإضافة جهاز جديد. */
    private void editComputer(final Computers.Pc p) {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, pad, pad, 0);
        final String shown = p == null || p.ips.isEmpty() ? "" : p.ips.get(0) + ":" + p.port;
        final EditText name = input(box, t("الاسم، مثل: المكتب أو المنزل", "Nom, ex. : Bureau ou Maison"), p == null ? "" : p.title());
        final EditText addr = input(box, t("العنوان، مثل 192.168.1.4:8765", "Adresse, ex. 192.168.1.4:8765"), shown);
        final EditText pin = input(box, t("رمز PIN", "Code PIN"), p == null ? "" : p.pin);

        AlertDialog.Builder b = new AlertDialog.Builder(this)
                .setTitle(p == null ? t("إضافة كمبيوتر", "Ajouter un PC") : p.title())
                .setView(box)
                .setPositiveButton(t("حفظ", "Enregistrer"), null)
                .setNegativeButton(t("إلغاء", "Annuler"), null);
        if (p != null) b.setNeutralButton(t("حذف", "Supprimer"), (d, w) -> confirmDelete(p));
        final AlertDialog dlg = b.create();
        dlg.show();
        dlg.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> { // يبقى مفتوحًا عند الخطأ
            Computers.Pc n = fromAddress(addr.getText().toString());
            if (n == null) {
                addr.setError(t("عنوان غير صالح", "Adresse non valide"));
                return;
            }
            dlg.dismiss();
            Computers.Pc x = p;
            if (x == null) {
                x = pcs.add(n);
            } else if (!shown.equals(n.ips.get(0) + ":" + n.port)) {
                x.port = n.port;
                x.ips.remove(n.ips.get(0));
                x.ips.add(0, n.ips.get(0));
            }
            x.name = name.getText().toString().trim();
            x.pin = pin.getText().toString().trim();
            saveComputers();
            if (p == null || p == current) {
                pageReady = false; // العنوان أو الرمز تغيّر
                choose(x, null);
            }
        });
    }

    private void confirmDelete(final Computers.Pc p) {
        new AlertDialog.Builder(this)
                .setTitle(t("حذف ", "Supprimer ") + p.title() + t("؟", " ?"))
                .setMessage(t("تُحذف إعدادات طابعاته من هذا الهاتف.", "Les réglages de ses imprimantes seront effacés de ce téléphone."))
                .setPositiveButton(t("حذف", "Supprimer"), (d, w) -> {
                    boolean active = p == current;
                    pcs.list.remove(p);
                    if (active) current = null;
                    saveComputers();
                    if (!p.id.isEmpty()) prefs.edit().remove("page_" + p.id).apply();
                    if (pcs.list.isEmpty()) {
                        prefs.edit().remove("server").remove("pin").apply();
                        search++;
                        showNotFound();
                        addComputer();
                    } else if (active) connect(null);
                })
                .setNegativeButton(t("إلغاء", "Annuler"), null)
                .show();
    }

    // ------------------------------------------------------------ تحديث التطبيق
    private boolean isNewer(String a, String b) {
        String[] x = a.replaceAll("[^0-9.]", "").split("\\.");
        String[] y = b.replaceAll("[^0-9.]", "").split("\\.");
        for (int i = 0; i < 3; i++) {
            int p = i < x.length && !x[i].isEmpty() ? Integer.parseInt(x[i]) : 0;
            int q = i < y.length && !y[i].isEmpty() ? Integer.parseInt(y[i]) : 0;
            if (p != q) return p > q;
        }
        return false;
    }

    private void checkUpdate(final boolean manual) {
        new Thread(() -> {
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(
                        "https://api.github.com/repos/salab0732-netizen/PRINT-CANON/releases/latest").openConnection();
                c.setConnectTimeout(8000);
                c.setReadTimeout(8000);
                c.setRequestProperty("User-Agent", "PrintCanon");
                ByteArrayOutputStream bo = new ByteArrayOutputStream();
                try (InputStream in = c.getInputStream()) {
                    byte[] buf = new byte[8192];
                    int n;
                    while ((n = in.read(buf)) > 0) bo.write(buf, 0, n);
                }
                JSONObject j = new JSONObject(bo.toString("UTF-8"));
                String tag = j.optString("tag_name", "");
                String url = null;
                JSONArray assets = j.optJSONArray("assets");
                if (assets != null) {
                    for (int i = 0; i < assets.length(); i++) {
                        JSONObject a = assets.getJSONObject(i);
                        if ("PrintCanon.apk".equals(a.optString("name"))) url = a.optString("browser_download_url");
                    }
                }
                String cur = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
                final String fUrl = url, fTag = tag;
                if (url != null && isNewer(tag, cur)) {
                    runOnUiThread(() -> new AlertDialog.Builder(this)
                            .setTitle(t("يتوفر إصدار جديد ", "Nouvelle version ") + fTag)
                            .setMessage(t("سيُفتح التحميل في المتصفح، ثم اضغط على الملف المحمّل لتثبيته فوق القديم.", "Le téléchargement s'ouvrira dans le navigateur ; touchez ensuite le fichier pour l'installer."))
                            .setPositiveButton(t("تحديث", "Mettre à jour"), (d, w) -> startActivity(
                                    new Intent(Intent.ACTION_VIEW, Uri.parse(fUrl))))
                            .setNegativeButton(t("لاحقًا", "Plus tard"), null)
                            .show());
                } else if (manual) {
                    final String fCur = cur;
                    runOnUiThread(() -> Toast.makeText(this, t("أنت على أحدث إصدار (", "Vous avez la dernière version (") + fCur + ")", Toast.LENGTH_LONG).show());
                }
            } catch (Exception e) {
                if (manual) runOnUiThread(() -> Toast.makeText(this, t("تعذّر التحقق من التحديث", "Vérification impossible"), Toast.LENGTH_LONG).show());
            }
        }).start();
    }

    // ------------------------------------------------------------ مسح رمز QR
    private void scanQr() {
        GmsBarcodeScannerOptions opts = new GmsBarcodeScannerOptions.Builder()
                .setBarcodeFormats(Barcode.FORMAT_QR_CODE).build();
        GmsBarcodeScanning.getClient(this, opts).startScan()
                .addOnSuccessListener(b -> applyQr(b.getRawValue()))
                .addOnFailureListener(e -> {
                    Toast.makeText(this, t("تعذّر فتح الماسح، أدخل العنوان يدويًا", "Scanner indisponible, saisissez l'adresse"), Toast.LENGTH_LONG).show();
                    editComputer(null);
                });
    }

    private void applyQr(String raw) {
        Uri u = raw != null && raw.startsWith("printcanon://") ? Uri.parse(raw) : null;
        String hosts = u == null ? null : u.getQueryParameter("h");
        Computers.Pc n = null;
        if (hosts != null) {
            String port = u.getQueryParameter("p");
            for (String h : hosts.split(",")) {
                Computers.Pc x = fromAddress(h + ":" + (port == null || port.isEmpty() ? "8765" : port));
                if (x == null) continue;
                if (n == null) n = x;
                else n.ips.addAll(x.ips);
            }
        }
        if (n == null) {
            Toast.makeText(this, t("رمز QR غير صالح", "QR non valide"), Toast.LENGTH_LONG).show();
            return;
        }
        n.id = param(u, "i");
        n.host = param(u, "n");
        n.pin = param(u, "pin");
        Computers.Pc p = pcs.add(n);
        saveComputers();
        Toast.makeText(this, t("✅ حُفظ: ", "✅ Enregistré : ") + p.title(), Toast.LENGTH_LONG).show();
        pageReady = false;
        choose(p, null);
    }

    private static String param(Uri u, String key) {
        String v = u.getQueryParameter(key);
        return v == null ? "" : v;
    }

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        menu.add(0, 1, 0, t("طابعاتي", "Imprimantes")).setShowAsAction(MenuItem.SHOW_AS_ACTION_ALWAYS);
        menu.add(0, 4, 0, t("إضافة كمبيوتر (مسح QR)", "Ajouter un PC (scanner le QR)"));
        menu.add(0, 5, 0, t("أجهزة الكمبيوتر", "Ordinateurs"));
        menu.add(0, 6, 0, t("الطباعة من المواقع والتطبيقات", "Imprimer depuis les sites et applis"));
        menu.add(0, 2, 0, t("تحديث", "Actualiser"));
        menu.add(0, 3, 0, t("التحقق من تحديث التطبيق", "Vérifier les mises à jour"));
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        if (item.getItemId() == 1) showPrinters();
        else if (item.getItemId() == 4) scanQr();
        else if (item.getItemId() == 5) showComputers();
        else if (item.getItemId() == 2) choose(null, null);
        else if (item.getItemId() == 6) showSystemPrint();
        else if (item.getItemId() == 3) checkUpdate(true);
        return true;
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onActivityResult(int req, int res, Intent data) {
        if (req == REQ_FILE && filePathCallback != null) {
            filePathCallback.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(res, data));
            filePathCallback = null;
            return;
        }
        if (req == REQ_SITE) {
            siteOpen = false;
            if (res != RESULT_OK || SiteActivity.file == null) return;
            if (direct != null) {
                final byte[] d = SiteActivity.file;
                final String name = SiteActivity.fileName;
                SiteActivity.file = null;
                new Thread(() -> printData(Collections.singletonList(d), name)).start();
                return;
            }
            pendingSite = true;
            siteFile = SiteActivity.file;
            siteName = SiteActivity.fileName;
            if (pageReady) deliverToPage();
            return;
        }
        if (req == REQ_DIRECT) {
            if (res == RESULT_OK && data != null && data.getData() != null) printUris(Collections.singletonList(data.getData()));
            return;
        }
        super.onActivityResult(req, res, data);
    }

    @Override
    protected void onDestroy() {
        if (isFinishing() && siteFile != null && SiteActivity.file == siteFile) SiteActivity.file = null; // لا نمحو ملف نافذة أخرى
        super.onDestroy();
    }

    // ------------------------------------------------------------ المشاركة المباشرة
    @SuppressWarnings({"deprecation", "unchecked"})
    private void collectShares(Intent i) {
        if (i == null) return;
        String a = i.getAction();
        if (Intent.ACTION_SEND.equals(a)) {
            Uri u = i.getParcelableExtra(Intent.EXTRA_STREAM);
            if (u != null) {
                pendingShares.add(u);
                launchedByShare = true;
            } else {
                CharSequence text = i.getCharSequenceExtra(Intent.EXTRA_TEXT);
                if (text != null && !text.toString().trim().isEmpty()) {
                    pendingText = text.toString();
                    pendingTitle = i.getStringExtra(Intent.EXTRA_SUBJECT);
                    launchedByShare = true;
                }
            }
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(a)) {
            ArrayList<Uri> l = i.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (l != null) {
                pendingShares.addAll(l);
                launchedByShare = true;
            }
        }
    }

    private String displayName(Uri uri) {
        String name = null;
        try (Cursor c = getContentResolver().query(uri, null, null, null, null)) {
            if (c != null && c.moveToFirst()) {
                int idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (idx >= 0) name = c.getString(idx);
            }
        } catch (Exception ignored) {
        }
        if (name == null) name = "file";
        if (!name.contains(".")) {
            String mime = getContentResolver().getType(uri);
            if (mime != null) {
                if (mime.contains("pdf")) name += ".pdf";
                else if (mime.contains("png")) name += ".png";
                else if (mime.contains("jpeg") || mime.contains("jpg")) name += ".jpg";
                else if (mime.contains("webp")) name += ".webp";
                else if (mime.equals("application/msword")) name += ".doc";
                else if (mime.contains("word")) name += ".docx";
                else if (mime.equals("text/plain")) name += ".txt";
            }
        }
        return name;
    }
}
