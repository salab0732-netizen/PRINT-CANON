package com.printcanon.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.Bitmap;
import android.net.Uri;
import android.os.Bundle;
import android.provider.OpenableColumns;
import android.view.Menu;
import android.view.MenuItem;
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
import java.util.HashMap;
import java.util.Locale;

public class MainActivity extends Activity {

    private static final int REQ_FILE = 1;

    private WebView web;
    private SharedPreferences prefs;
    private ValueCallback<Uri[]> filePathCallback;
    private final ArrayList<Uri> pendingShares = new ArrayList<>();
    private boolean launchedByShare = false;
    private String pendingText; // نص أو رابط مشترك
    private String pendingTitle;
    /** ملفات «مشاركة» التي سُلّمت لصفحة الطباعة، وتقرؤها الصفحة من SHARED_PATH. */
    private final ArrayList<Uri> pageShares = new ArrayList<>();
    private static final String SHARED_PATH = "/__shared/";
    private boolean pageFailed = false;

    /** النص حسب لغة الهاتف: فرنسي، وإلا عربي. */
    private static String t(String ar, String fr) {
        return "fr".equals(Locale.getDefault().getLanguage()) ? fr : ar;
    }

    private static String[] pick(String[] ar, String[] fr) {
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

        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView v, String url, Bitmap icon) {
                pageFailed = false;
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                if (isServerPage(url)) deliverToPage(); // عند الفشل تبقى الملفات منتظرة حتى «إعادة المحاولة»
            }

            @Override
            public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest req) {
                return openShared(req.getUrl());
            }

            @Override
            public void onReceivedError(WebView v, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame()) {
                    pageFailed = true;
                    String html = "<html dir='" + t("rtl", "ltr") + "'><body style='font-family:sans-serif;text-align:center;padding:40px'>"
                            + "<h3>" + t("تعذّر الاتصال بالكمبيوتر", "Impossible de joindre l'ordinateur") + "</h3>"
                            + "<p>" + t("تأكد أن البرنامج يعمل على الكمبيوتر وأن الهاتف على نفس الواي فاي (وأوقف VPN).",
                            "Vérifiez que le programme tourne sur le PC et que le téléphone est sur le même Wi-Fi (VPN désactivé).") + "</p>"
                            + "<p><a href='" + server() + "'>" + t("إعادة المحاولة", "Réessayer") + "</a></p></body></html>";
                    v.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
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
        if (server().isEmpty()) {
            showServerDialog();
        } else {
            web.loadUrl(server()); // الملفات المشتركة تُسلَّم في onPageFinished
        }
    }

    // ------------------------------------------------------------ الربط بصفحة الطباعة
    private boolean isServerPage(String url) {
        return !pageFailed && !server().isEmpty() && url != null && (url.equals(server()) || url.startsWith(server() + "/"));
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
            web.evaluateJavascript("printCanonPin(" + JSONObject.quote(prefs.getString("pin", "")) + ")", null);
            if (pendingText != null) {
                web.evaluateJavascript("printCanonText(" + JSONObject.quote(pendingText) + ","
                        + JSONObject.quote(pendingTitle == null ? "" : pendingTitle) + ")", null);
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
        if (path == null || !path.startsWith(SHARED_PATH) || !url.toString().startsWith(server() + SHARED_PATH)) return null;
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

    // ------------------------------------------------------------ الإعدادات
    private String server() {
        return prefs.getString("server", "");
    }

    private String normalize(String s) {
        s = s.trim();
        if (s.isEmpty()) return "";
        if (!s.startsWith("http://") && !s.startsWith("https://")) s = "http://" + s;
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        String hostPart = s.substring(s.indexOf("//") + 2);
        if (!hostPart.contains(":")) s = s + ":8765";
        return s;
    }

    private void showServerDialog() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, pad, pad, 0);

        final EditText addr = new EditText(this);
        addr.setHint(t("عنوان الكمبيوتر مثل 192.168.1.4:8765", "Adresse du PC, ex. 192.168.1.4:8765"));
        addr.setSingleLine(true);
        addr.setText(server());
        box.addView(addr);

        final EditText pin = new EditText(this);
        pin.setHint(t("رمز PIN (اختياري)", "Code PIN"));
        pin.setSingleLine(true);
        pin.setText(prefs.getString("pin", ""));
        box.addView(pin);

        new AlertDialog.Builder(this)
                .setTitle(t("إعداد الاتصال", "Connexion"))
                .setView(box)
                .setCancelable(!server().isEmpty())
                .setPositiveButton(t("حفظ", "Enregistrer"), (d, w) -> {
                    String s = normalize(addr.getText().toString());
                    if (s.isEmpty()) {
                        Toast.makeText(this, t("أدخل العنوان", "Saisissez l'adresse"), Toast.LENGTH_SHORT).show();
                        showServerDialog();
                        return;
                    }
                    prefs.edit().putString("server", s).putString("pin", pin.getText().toString().trim()).apply();
                    web.loadUrl(s);
                })
                .setNeutralButton(t("مسح QR", "Scanner le QR"), (d, w) -> scanQr())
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
                    showServerDialog();
                });
    }

    private void applyQr(String raw) {
        if (raw == null || !raw.startsWith("printcanon://")) {
            Toast.makeText(this, t("رمز QR غير صالح", "QR non valide"), Toast.LENGTH_LONG).show();
            if (server().isEmpty()) showServerDialog();
            return;
        }
        Uri u = Uri.parse(raw);
        final String hosts = u.getQueryParameter("h");
        String port = u.getQueryParameter("p");
        final String pin = u.getQueryParameter("pin");
        final String pr = u.getQueryParameter("pr");
        if (hosts == null || hosts.isEmpty()) {
            Toast.makeText(this, t("رمز QR غير صالح", "QR non valide"), Toast.LENGTH_LONG).show();
            if (server().isEmpty()) showServerDialog();
            return;
        }
        if (port == null || port.isEmpty()) port = "8765";
        final String fPort = port;
        Toast.makeText(this, t("جارٍ البحث عن الكمبيوتر…", "Recherche de l'ordinateur…"), Toast.LENGTH_SHORT).show();
        new Thread(() -> {
            String chosen = null;
            for (String h : hosts.split(",")) {
                if (reachable("http://" + h + ":" + fPort)) {
                    chosen = h;
                    break;
                }
            }
            final boolean ok = chosen != null;
            final String host = ok ? chosen : hosts.split(",")[0];
            runOnUiThread(() -> {
                prefs.edit()
                        .putString("server", "http://" + host + ":" + fPort)
                        .putString("pin", pin == null ? "" : pin)
                        .putString("printer", pr == null ? "" : pr)
                        .apply();
                Toast.makeText(this, ok ? t("✅ تم الاتصال وحفظ الإعدادات", "✅ Connecté, paramètres enregistrés")
                        : t("حُفظت الإعدادات لكن الكمبيوتر لا يردّ الآن", "Paramètres enregistrés, mais le PC ne répond pas"), Toast.LENGTH_LONG).show();
                web.loadUrl(server());
            });
        }).start();
    }

    private boolean reachable(String base) {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(base + "/ping").openConnection();
            c.setConnectTimeout(1500);
            c.setReadTimeout(1500);
            boolean ok = c.getResponseCode() == 200;
            c.disconnect();
            return ok;
        } catch (Exception e) {
            return false;
        }
    }

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        menu.add(0, 1, 0, t("تغيير عنوان الكمبيوتر", "Changer l'adresse du PC"));
        menu.add(0, 2, 0, t("تحديث", "Actualiser"));
        menu.add(0, 3, 0, t("التحقق من تحديث التطبيق", "Vérifier les mises à jour"));
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        if (item.getItemId() == 1) showServerDialog();
        else if (item.getItemId() == 2 && !server().isEmpty()) web.loadUrl(server());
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
        super.onActivityResult(req, res, data);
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
