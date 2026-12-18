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
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.text.InputType;
import android.widget.ArrayAdapter;
import android.widget.EditText;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.LinearLayout;
import android.widget.Toast;

import com.google.mlkit.vision.codescanner.GmsBarcodeScannerOptions;
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning;
import com.google.mlkit.vision.barcode.common.Barcode;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;

public class MainActivity extends Activity {

    private static final int REQ_FILE = 1;

    private WebView web;
    private SharedPreferences prefs;
    private ValueCallback<Uri[]> filePathCallback;
    private final ArrayList<Uri> pendingShares = new ArrayList<>();
    private boolean launchedByShare = false;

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
            public void onReceivedError(WebView v, WebResourceRequest req, WebResourceError err) {
                if (req.isForMainFrame()) {
                    String html = "<html dir='rtl'><body style='font-family:sans-serif;text-align:center;padding:40px'>"
                            + "<h3>تعذّر الاتصال بالكمبيوتر</h3>"
                            + "<p>تأكد أن البرنامج يعمل على الكمبيوتر وأن الهاتف على نفس الواي فاي (وأوقف VPN).</p>"
                            + "<p><a href='" + server() + "'>إعادة المحاولة</a></p></body></html>";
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
            web.loadUrl(server());
            flushShares();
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
        addr.setHint("عنوان الكمبيوتر مثل 192.168.1.4:8765");
        addr.setSingleLine(true);
        addr.setText(server());
        box.addView(addr);

        final EditText pin = new EditText(this);
        pin.setHint("رمز PIN (اختياري)");
        pin.setSingleLine(true);
        pin.setText(prefs.getString("pin", ""));
        box.addView(pin);

        new AlertDialog.Builder(this)
                .setTitle("إعداد الاتصال")
                .setView(box)
                .setCancelable(!server().isEmpty())
                .setPositiveButton("حفظ", (d, w) -> {
                    String s = normalize(addr.getText().toString());
                    if (s.isEmpty()) {
                        Toast.makeText(this, "أدخل العنوان", Toast.LENGTH_SHORT).show();
                        showServerDialog();
                        return;
                    }
                    prefs.edit().putString("server", s).putString("pin", pin.getText().toString().trim()).apply();
                    web.loadUrl(s);
                    flushShares();
                })
                .setNeutralButton("مسح QR", (d, w) -> scanQr())
                .setNegativeButton("إلغاء", null)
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
                            .setTitle("يتوفر إصدار جديد " + fTag)
                            .setMessage("سيُفتح التحميل في المتصفح، ثم اضغط على الملف المحمّل لتثبيته فوق القديم.")
                            .setPositiveButton("تحديث", (d, w) -> startActivity(
                                    new Intent(Intent.ACTION_VIEW, Uri.parse(fUrl))))
                            .setNegativeButton("لاحقًا", null)
                            .show());
                } else if (manual) {
                    final String fCur = cur;
                    runOnUiThread(() -> Toast.makeText(this, "أنت على أحدث إصدار (" + fCur + ")", Toast.LENGTH_LONG).show());
                }
            } catch (Exception e) {
                if (manual) runOnUiThread(() -> Toast.makeText(this, "تعذّر التحقق من التحديث", Toast.LENGTH_LONG).show());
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
                    Toast.makeText(this, "تعذّر فتح الماسح، أدخل العنوان يدويًا", Toast.LENGTH_LONG).show();
                    showServerDialog();
                });
    }

    private void applyQr(String raw) {
        if (raw == null || !raw.startsWith("printcanon://")) {
            Toast.makeText(this, "رمز QR غير صالح", Toast.LENGTH_LONG).show();
            if (server().isEmpty()) showServerDialog();
            return;
        }
        Uri u = Uri.parse(raw);
        final String hosts = u.getQueryParameter("h");
        String port = u.getQueryParameter("p");
        final String pin = u.getQueryParameter("pin");
        final String pr = u.getQueryParameter("pr");
        if (hosts == null || hosts.isEmpty()) {
            Toast.makeText(this, "رمز QR غير صالح", Toast.LENGTH_LONG).show();
            if (server().isEmpty()) showServerDialog();
            return;
        }
        if (port == null || port.isEmpty()) port = "8765";
        final String fPort = port;
        Toast.makeText(this, "جارٍ البحث عن الكمبيوتر…", Toast.LENGTH_SHORT).show();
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
                Toast.makeText(this, ok ? "✅ تم الاتصال وحفظ الإعدادات"
                        : "حُفظت الإعدادات لكن الكمبيوتر لا يردّ الآن", Toast.LENGTH_LONG).show();
                web.loadUrl(server());
                flushShares();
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
        menu.add(0, 1, 0, "تغيير عنوان الكمبيوتر");
        menu.add(0, 2, 0, "تحديث");
        menu.add(0, 3, 0, "التحقق من تحديث التطبيق");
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
            }
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(a)) {
            ArrayList<Uri> l = i.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (l != null) {
                pendingShares.addAll(l);
                launchedByShare = true;
            }
        }
    }

    private static final String[] COLOR_L = {"ألوان", "أبيض وأسود"};
    private static final String[] COLOR_V = {"color", "gray"};
    private static final String[] DUPLEX_L = {"وجه واحد", "وجهان — الحافة الطويلة", "وجهان — الحافة القصيرة"};
    private static final String[] DUPLEX_V = {"0", "1", "2"};
    private static final String[] PAPER_L = {"الافتراضي", "A4", "A3", "A5", "Letter", "Legal"};
    private static final String[] PAPER_V = {"0", "9", "8", "11", "1", "5"};
    private static final String[] SCALE_L = {"ملاءمة الصفحة", "ملء الصفحة (قص)", "الحجم الفعلي"};
    private static final String[] SCALE_V = {"fit", "fill", "actual"};
    private static final String[] ORIENT_L = {"تلقائي", "عمودي", "أفقي"};
    private static final String[] ORIENT_V = {"auto", "portrait", "landscape"};
    private static final String[] NUP_L = {"1", "2", "4", "6", "9"};
    private static final String[] QUALITY_L = {"عادية", "مسودة (توفير حبر)", "عالية"};
    private static final String[] QUALITY_V = {"normal", "draft", "high"};
    private static final String[] PARITY_L = {"كل الصفحات", "الفردية فقط", "الزوجية فقط"};
    private static final String[] PARITY_V = {"all", "odd", "even"};

    private TextView label(String t) {
        TextView v = new TextView(this);
        v.setText(t);
        v.setPadding(0, (int) (10 * getResources().getDisplayMetrics().density), 0, 0);
        return v;
    }

    private Spinner spinner(LinearLayout box, String title, String[] labels, String[] values, String key) {
        box.addView(label(title));
        Spinner sp = new Spinner(this);
        sp.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item, labels));
        String saved = prefs.getString(key, values[0]);
        for (int i = 0; i < values.length; i++) if (values[i].equals(saved)) sp.setSelection(i);
        box.addView(sp);
        return sp;
    }

    /** نافذة خيارات الطباعة عند المشاركة، وتتذكر آخر اختيار. */
    private void flushShares() {
        if (pendingShares.isEmpty()) return;
        final ArrayList<Uri> list = new ArrayList<>(pendingShares);
        pendingShares.clear();

        ScrollView sv = new ScrollView(this);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        box.setPadding(pad, pad / 2, pad, 0);
        sv.addView(box);

        box.addView(label("عدد النسخ"));
        final EditText copies = new EditText(this);
        copies.setInputType(InputType.TYPE_CLASS_NUMBER);
        copies.setText(prefs.getString("o_copies", "1"));
        box.addView(copies);

        box.addView(label("الصفحات (اختياري، مثال 1-3,5)"));
        final EditText pages = new EditText(this);
        pages.setSingleLine(true);
        box.addView(pages);

        final Spinner parity = spinner(box, "أي الصفحات", PARITY_L, PARITY_V, "o_parity");
        final Spinner color = spinner(box, "اللون", COLOR_L, COLOR_V, "o_color");
        final Spinner duplex = spinner(box, "الطباعة على الوجهين", DUPLEX_L, DUPLEX_V, "o_duplex");
        final Spinner paper = spinner(box, "حجم الورق", PAPER_L, PAPER_V, "o_paper");
        final Spinner orient = spinner(box, "الاتجاه", ORIENT_L, ORIENT_V, "o_orient");
        final Spinner scale = spinner(box, "مقياس الطباعة", SCALE_L, SCALE_V, "o_scale");
        final Spinner nup = spinner(box, "صفحات في الورقة", NUP_L, NUP_L, "o_nup");
        final Spinner quality = spinner(box, "الجودة", QUALITY_L, QUALITY_V, "o_quality");

        box.addView(label("الهوامش (مم)"));
        final EditText margin = new EditText(this);
        margin.setInputType(InputType.TYPE_CLASS_NUMBER);
        margin.setText(prefs.getString("o_margin", "0"));
        box.addView(margin);

        new AlertDialog.Builder(this)
                .setTitle("خيارات الطباعة (" + list.size() + " ملف)")
                .setView(sv)
                .setCancelable(false)
                .setPositiveButton("طباعة", (d, w) -> {
                    HashMap<String, String> o = new HashMap<>();
                    String c = copies.getText().toString().trim();
                    o.put("copies", c.isEmpty() ? "1" : c);
                    o.put("pages", pages.getText().toString().trim());
                    o.put("parity", PARITY_V[parity.getSelectedItemPosition()]);
                    o.put("color", COLOR_V[color.getSelectedItemPosition()]);
                    o.put("duplex", DUPLEX_V[duplex.getSelectedItemPosition()]);
                    o.put("paper", PAPER_V[paper.getSelectedItemPosition()]);
                    o.put("orient", ORIENT_V[orient.getSelectedItemPosition()]);
                    o.put("scale", SCALE_V[scale.getSelectedItemPosition()]);
                    o.put("nup", NUP_L[nup.getSelectedItemPosition()]);
                    o.put("quality", QUALITY_V[quality.getSelectedItemPosition()]);
                    String m = margin.getText().toString().trim();
                    o.put("margin", m.isEmpty() ? "0" : m);
                    prefs.edit()
                            .putString("o_copies", o.get("copies")).putString("o_parity", o.get("parity"))
                            .putString("o_color", o.get("color")).putString("o_duplex", o.get("duplex"))
                            .putString("o_paper", o.get("paper")).putString("o_orient", o.get("orient"))
                            .putString("o_scale", o.get("scale")).putString("o_nup", o.get("nup"))
                            .putString("o_quality", o.get("quality")).putString("o_margin", o.get("margin"))
                            .apply();
                    startUploads(list, o);
                })
                .setNegativeButton("إلغاء", (d, w) -> {
                    if (launchedByShare) finish();
                })
                .show();
    }

    private void startUploads(final ArrayList<Uri> list, final Map<String, String> opts) {
        new Thread(() -> {
            for (Uri u : list) {
                final String msg = upload(u, opts);
                runOnUiThread(() -> Toast.makeText(this, msg, Toast.LENGTH_LONG).show());
            }
            if (launchedByShare) {
                runOnUiThread(() -> web.postDelayed(this::finish, 1500));
            }
        }).start();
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
                else if (mime.contains("word")) name += ".docx";
            }
        }
        return name;
    }

    private void field(DataOutputStream out, String boundary, String name, String value) throws Exception {
        out.writeBytes("--" + boundary + "\r\n");
        out.writeBytes("Content-Disposition: form-data; name=\"" + name + "\"\r\n\r\n");
        out.write(value.getBytes("UTF-8"));
        out.writeBytes("\r\n");
    }

    /** يرسل الملف إلى الكمبيوتر ويرجع رسالة النتيجة. */
    private String upload(Uri uri, Map<String, String> opts) {
        try {
            String boundary = "----pc" + UUID.randomUUID();
            HttpURLConnection c = (HttpURLConnection) new URL(server() + "/print").openConnection();
            c.setConnectTimeout(8000);
            c.setReadTimeout(120000);
            c.setDoOutput(true);
            c.setRequestMethod("POST");
            c.setChunkedStreamingMode(0);
            c.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);

            DataOutputStream out = new DataOutputStream(c.getOutputStream());
            for (Map.Entry<String, String> e : opts.entrySet()) field(out, boundary, e.getKey(), e.getValue());
            field(out, boundary, "pin", prefs.getString("pin", ""));
            String pr = prefs.getString("printer", "");
            if (!pr.isEmpty()) field(out, boundary, "printer", pr);
            out.writeBytes("--" + boundary + "\r\n");
            String fname = displayName(uri).replace("\"", "_").replace("\r", "").replace("\n", "");
            out.write(("Content-Disposition: form-data; name=\"file\"; filename=\"" + fname + "\"\r\n").getBytes("UTF-8"));
            out.writeBytes("Content-Type: application/octet-stream\r\n\r\n");
            try (InputStream in = getContentResolver().openInputStream(uri)) {
                byte[] buf = new byte[16384];
                int n;
                while (in != null && (n = in.read(buf)) > 0) out.write(buf, 0, n);
            }
            out.writeBytes("\r\n--" + boundary + "--\r\n");
            out.flush();

            int code = c.getResponseCode();
            InputStream is = code >= 400 ? c.getErrorStream() : c.getInputStream();
            ByteArrayOutputStream bo = new ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while (is != null && (n = is.read(buf)) > 0) bo.write(buf, 0, n);
            try {
                return new JSONObject(bo.toString("UTF-8")).optString("message", "HTTP " + code);
            } catch (Exception e) {
                return "HTTP " + code;
            }
        } catch (Exception e) {
            return "تعذّر الاتصال بالكمبيوتر";
        }
    }
}
