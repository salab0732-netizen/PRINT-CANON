package com.printcanon.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.print.PrintAttributes;
import android.print.PrinterCapabilitiesInfo;
import android.print.PrinterId;
import android.print.PrinterInfo;
import android.printservice.PrintJob;
import android.printservice.PrintService;
import android.printservice.PrinterDiscoverySession;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.InputStream;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * خدمة طباعة في نظام أندرويد: تظهر الطابعات المحفوظة في نافذة «طباعة» لكل التطبيقات والمواقع.
 * كائنات PrintJob والجلسة تُستعمل من الخيط الرئيسي فقط، والشبكة من خيوط أخرى.
 */
public class PrintCanonService extends PrintService {
    private static final PrintAttributes.MediaSize[] SIZES = {
            PrintAttributes.MediaSize.ISO_A4, PrintAttributes.MediaSize.ISO_A5, PrintAttributes.MediaSize.ISO_A3,
            PrintAttributes.MediaSize.ISO_B5, PrintAttributes.MediaSize.NA_LETTER, PrintAttributes.MediaSize.NA_LEGAL};

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Map<Object, Runnable> running = new HashMap<>(); // كيف تُلغى كل مهمة

    private static String t(String ar, String fr) {
        return "fr".equals(Locale.getDefault().getLanguage()) ? fr : ar;
    }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("cfg", MODE_PRIVATE);
    }

    private Computers computers() {
        return Computers.parse(prefs(this).getString("pcs", "[]"));
    }

    // المعرّف: معرّف الكمبيوتر (12 حرفًا) ثم / ثم اسم الطابعة
    private static String pcOf(PrinterId id) {
        String s = id.getLocalId();
        return s.substring(0, Math.max(0, s.indexOf('/')));
    }

    private static String printerOf(PrinterId id) {
        String s = id.getLocalId();
        return s.substring(s.indexOf('/') + 1);
    }

    @Override
    protected PrinterDiscoverySession onCreatePrinterDiscoverySession() {
        return new Session();
    }

    private class Session extends PrinterDiscoverySession {
        private volatile boolean closed = false;

        @Override
        public void onStartPrinterDiscovery(List<PrinterId> priority) {
            for (Direct.Saved s : Direct.saved(PrintCanonService.this)) showDirect(s.uid, s.model, PrinterInfo.STATUS_IDLE, null);
            lookDirect(null);
            for (Computers.Pc pc : computers().list) {
                if (pc.id.isEmpty() || pc.printers.isEmpty()) continue; // لم يُفتح في التطبيق بعد
                show(pc, PrinterInfo.STATUS_IDLE, null);
                look(pc, null);
            }
        }

        private void show(Computers.Pc pc, int status, PrinterId only) {
            List<PrinterInfo> out = new ArrayList<>();
            for (Computers.Printer p : pc.printers) {
                PrinterId id = generatePrinterId(pc.id + "/" + p.name);
                if (only != null && !only.equals(id)) continue;
                PrinterInfo.Builder b = new PrinterInfo.Builder(id, p.title(), status).setDescription(pc.title());
                for (PrinterInfo old : getPrinters()) // لا نمحو القدرات المعروفة
                    if (old.getId().equals(id) && old.getCapabilities() != null) b.setCapabilities(old.getCapabilities());
                out.add(b.build());
            }
            if (!out.isEmpty()) addPrinters(out);
        }

        private void showDirect(String uid, String model, int status, PrinterCapabilitiesInfo caps) {
            PrinterId id = generatePrinterId(Direct.ID + uid);
            PrinterInfo.Builder b = new PrinterInfo.Builder(id, model + t(" (مباشرة)", " (direct)"), status)
                    .setDescription(t("بلا كمبيوتر", "Sans ordinateur"));
            for (PrinterInfo old : getPrinters())
                if (caps == null && old.getId().equals(id)) caps = old.getCapabilities();
            if (caps != null) b.setCapabilities(caps);
            addPrinters(Collections.singletonList(b.build()));
        }

        /** طابعات الواي فاي بلا كمبيوتر. uid = null: كلها. */
        private void lookDirect(final String uid) {
            new Thread(() -> {
                final List<Ipp.Printer> found = Direct.find(PrintCanonService.this, uid);
                main.post(() -> {
                    if (closed) return;
                    for (Direct.Saved s : Direct.saved(PrintCanonService.this)) {
                        if (uid != null && !uid.equals(s.uid)) continue;
                        Ipp.Printer p = null;
                        for (Ipp.Printer x : found) if (x.uid.equals(s.uid)) p = x;
                        showDirect(s.uid, s.model, p == null ? PrinterInfo.STATUS_UNAVAILABLE : PrinterInfo.STATUS_IDLE,
                                p == null ? null : capabilities(generatePrinterId(Direct.ID + s.uid), p));
                    }
                });
            }).start();
        }

        /** يبحث عن الكمبيوتر، وإن طُلبت طابعة بعينها يقرأ قدراتها. */
        private void look(final Computers.Pc pc, final PrinterId want) {
            new Thread(() -> {
                Computers.Found f = Computers.find(Collections.singletonList(pc), pc);
                JSONObject caps = null;
                if (f != null && want != null) {
                    try {
                        caps = new JSONObject(Computers.get(f.base() + "/caps?printer="
                                + java.net.URLEncoder.encode(printerOf(want), "UTF-8"), 8000, 200000));
                    } catch (Exception ignored) { // نعرض A4 على الأقل
                    }
                }
                final JSONObject c = caps;
                main.post(() -> {
                    if (closed) return;
                    show(pc, f == null ? PrinterInfo.STATUS_UNAVAILABLE : PrinterInfo.STATUS_IDLE, want);
                    if (f == null || want == null) return;
                    for (PrinterInfo p : getPrinters()) {
                        if (!p.getId().equals(want)) continue;
                        addPrinters(Collections.singletonList(
                                new PrinterInfo.Builder(p).setCapabilities(capabilities(want, c)).build()));
                    }
                });
            }).start();
        }

        @Override
        public void onStartPrinterStateTracking(PrinterId id) {
            if (id.getLocalId().startsWith(Direct.ID)) {
                lookDirect(id.getLocalId().substring(Direct.ID.length()));
                return;
            }
            Computers.Pc pc = computers().byId(pcOf(id));
            if (pc != null) look(pc, id);
        }

        @Override
        public void onValidatePrinters(List<PrinterId> ids) {
        }

        @Override
        public void onStopPrinterDiscovery() {
        }

        @Override
        public void onStopPrinterStateTracking(PrinterId id) {
        }

        @Override
        public void onDestroy() {
            closed = true;
        }
    }

    private static PrinterCapabilitiesInfo capabilities(PrinterId id, JSONObject caps) {
        PrinterCapabilitiesInfo.Builder b = new PrinterCapabilitiesInfo.Builder(id);
        JSONArray papers = caps == null ? null : caps.optJSONArray("papers");
        boolean any = false;
        for (PrintAttributes.MediaSize m : SIZES) {
            if (!has(papers, m)) continue;
            b.addMediaSize(m, !any);
            any = true;
        }
        if (!any) b.addMediaSize(PrintAttributes.MediaSize.ISO_A4, true);
        b.addResolution(new PrintAttributes.Resolution("300", "300 dpi", 300, 300), true);
        boolean color = caps != null && caps.optBoolean("color");
        b.setColorModes(PrintAttributes.COLOR_MODE_MONOCHROME | (color ? PrintAttributes.COLOR_MODE_COLOR : 0),
                color ? PrintAttributes.COLOR_MODE_COLOR : PrintAttributes.COLOR_MODE_MONOCHROME);
        boolean duplex = caps != null && caps.optBoolean("duplex");
        b.setDuplexModes(PrintAttributes.DUPLEX_MODE_NONE
                | (duplex ? PrintAttributes.DUPLEX_MODE_LONG_EDGE | PrintAttributes.DUPLEX_MODE_SHORT_EDGE : 0),
                PrintAttributes.DUPLEX_MODE_NONE);
        b.setMinMargins(new PrintAttributes.Margins(200, 200, 200, 200)); // 5 مم
        return b.build();
    }

    private static PrinterCapabilitiesInfo capabilities(PrinterId id, Ipp.Printer p) {
        PrinterCapabilitiesInfo.Builder b = new PrinterCapabilitiesInfo.Builder(id);
        boolean any = false;
        for (PrintAttributes.MediaSize m : SIZES) {
            if (p.paper(m.getWidthMils() * 0.0254, m.getHeightMils() * 0.0254) == null) continue;
            b.addMediaSize(m, !any);
            any = true;
        }
        if (!any) b.addMediaSize(PrintAttributes.MediaSize.ISO_A4, true);
        b.addResolution(new PrintAttributes.Resolution("300", "300 dpi", 300, 300), true);
        boolean color = p.color();
        b.setColorModes(PrintAttributes.COLOR_MODE_MONOCHROME | (color ? PrintAttributes.COLOR_MODE_COLOR : 0),
                color ? PrintAttributes.COLOR_MODE_COLOR : PrintAttributes.COLOR_MODE_MONOCHROME);
        b.setDuplexModes(PrintAttributes.DUPLEX_MODE_NONE, PrintAttributes.DUPLEX_MODE_NONE);
        b.setMinMargins(new PrintAttributes.Margins(mils(p, "left"), mils(p, "top"), mils(p, "right"), mils(p, "bottom")));
        return b.build();
    }

    private static int mils(Ipp.Printer p, String side) {
        return (int) Math.ceil(p.margin(side) / 0.0254);
    }

    private static boolean has(JSONArray papers, PrintAttributes.MediaSize m) {
        for (int i = 0; papers != null && i < papers.length(); i++) {
            JSONObject p = papers.optJSONObject(i);
            if (p != null && Math.abs(p.optDouble("w", 0) - m.getWidthMils() * 0.0254) < 2
                    && Math.abs(p.optDouble("h", 0) - m.getHeightMils() * 0.0254) < 2) return true;
        }
        return false;
    }

    // ------------------------------------------------------------ الطباعة

    @Override
    protected void onPrintJobQueued(final PrintJob job) {
        final PrinterId id = job.getInfo().getPrinterId();
        if (id != null && id.getLocalId().startsWith(Direct.ID)) {
            printDirect(job, id.getLocalId().substring(Direct.ID.length()));
            return;
        }
        final Computers.Pc pc = id == null ? null : computers().byId(pcOf(id));
        final ParcelFileDescriptor data = job.getDocument().getData();
        if (pc == null || data == null) {
            job.fail(t("هذه الطابعة لم تعد محفوظة في Print Canon", "Imprimante absente de Print Canon"));
            return;
        }
        final Map<String, String> o = options(job, pc, printerOf(id));
        final String name = job.getDocument().getInfo().getName();
        final PrintClient client = new PrintClient();
        running.put(job.getId(), client::cancel);
        job.start();
        new Thread(() -> {
            String error;
            try (InputStream in = new ParcelFileDescriptor.AutoCloseInputStream(data)) {
                Computers.Found f = Computers.find(Collections.singletonList(pc), pc);
                if (f == null) {
                    error = t("تعذّر الاتصال بالكمبيوتر ", "Impossible de joindre ") + pc.title();
                } else {
                    JSONObject r = new JSONObject(client.print(f.base(), o, name, in));
                    error = r.optBoolean("ok") ? null : r.optString("message", "HTTP");
                }
            } catch (Exception e) {
                error = t("انقطع الاتصال. تأكد هل طُبع الملف قبل الإعادة.", "Connexion interrompue. Vérifiez si le document est sorti avant de réessayer.");
            }
            final String err = error;
            main.post(() -> {
                running.remove(job.getId());
                if (!job.isStarted()) return; // أُلغيت
                if (err == null) job.complete();
                else job.fail(err);
            });
        }).start();
    }

    /** من الهاتف إلى الطابعة مباشرة. */
    private void printDirect(final PrintJob job, final String uid) {
        final ParcelFileDescriptor data = job.getDocument().getData();
        if (data == null) {
            job.fail(t("تعذّر قراءة الملف", "Document illisible"));
            return;
        }
        PrintAttributes a = job.getInfo().getAttributes();
        PrintAttributes.MediaSize size = (a.getMediaSize() == null ? PrintAttributes.MediaSize.ISO_A4 : a.getMediaSize()).asPortrait();
        final double w = size.getWidthMils() * 0.0254, h = size.getHeightMils() * 0.0254;
        final boolean color = a.getColorMode() != PrintAttributes.COLOR_MODE_MONOCHROME;
        final int copies = Math.max(1, job.getInfo().getCopies());
        final String name = job.getDocument().getInfo().getName();
        final Ipp.Printer[] printer = {null}; // بين خيطين
        final boolean[] stop = {false};
        running.put(job.getId(), () -> {
            Ipp.Printer p;
            synchronized (stop) {
                stop[0] = true;
                p = printer[0];
            }
            if (p != null) p.cancel();
        });
        job.start();
        new Thread(() -> {
            String error = null;
            java.io.File pdf = null;
            try (InputStream in = new ParcelFileDescriptor.AutoCloseInputStream(data)) {
                pdf = java.io.File.createTempFile("job", ".pdf", getCacheDir()); // قارئ PDF في أندرويد يحتاج ملفًا
                try (java.io.OutputStream out = new java.io.FileOutputStream(pdf)) {
                    byte[] b = new byte[65536];
                    int n;
                    while ((n = in.read(b)) > 0) out.write(b, 0, n);
                }
                Ipp.Printer p = Direct.find1(this, uid);
                if (p == null) throw new Ipp.UserError("الطابعة غير موجودة على الواي فاي. شغّلها وصِل الهاتف بشبكتها (DIRECT-...) أو بالراوتر نفسه",
                        "Imprimante introuvable. Allumez-la et connectez le téléphone à son Wi-Fi (DIRECT-...) ou au même routeur");
                synchronized (stop) {
                    printer[0] = p;
                    if (stop[0]) throw new java.io.IOException("cancelled");
                }
                Ipp.Paper paper = p.paper(w, h);
                if (paper == null) throw new Ipp.UserError("الطابعة لا تدعم هذا الورق", "Format de papier non pris en charge");
                Direct.print(this, p, pdf, paper, color && p.color(), copies, name);
            } catch (Exception e) {
                android.util.Log.w("PrintCanon", "direct", e);
                error = Direct.text(e);
            } finally {
                if (pdf != null) pdf.delete();
            }
            final String err = error;
            main.post(() -> {
                running.remove(job.getId());
                if (!job.isStarted()) return; // أُلغيت
                if (err == null) job.complete();
                else {
                    job.fail(err);
                    android.widget.Toast.makeText(this, err, android.widget.Toast.LENGTH_LONG).show(); // بعض الهواتف لا تعرض السبب
                }
            });
        }).start();
    }

    private Map<String, String> options(PrintJob job, Computers.Pc pc, String printer) {
        PrintAttributes a = job.getInfo().getAttributes();
        Map<String, String> o = new LinkedHashMap<>();
        o.put("pin", pc.pin);
        o.put("lang", t("ar", "fr"));
        o.put("printer", printer);
        o.put("copies", "" + Math.max(1, job.getInfo().getCopies()));
        int d = a.getDuplexMode();
        o.put("duplex", d == PrintAttributes.DUPLEX_MODE_LONG_EDGE ? "1" : d == PrintAttributes.DUPLEX_MODE_SHORT_EDGE ? "2" : "0");
        o.put("color", a.getColorMode() == PrintAttributes.COLOR_MODE_MONOCHROME ? "gray" : "color");
        // الملف جاهز بمقاس الورق الذي اختاره المستخدم في نافذة أندرويد
        o.put("mode", "size");
        o.put("scale", "shrink");
        o.put("autopaper", "1");
        try { // ما لا تعرضه نافذة أندرويد يؤخذ من خيارات هذه الطابعة المحفوظة في التطبيق
            JSONObject set = new JSONObject(prefs(this).getString("page_" + pc.id, "{}"))
                    .getJSONObject("printers").getJSONObject(printer).getJSONObject("set");
            for (String k : new String[]{"quality", "tray"}) if (set.has(k)) o.put(k, set.getString(k));
            if (set.has("toner")) o.put("toner", set.optBoolean("toner") || "1".equals(set.optString("toner")) ? "1" : "0");
        } catch (Exception ignored) {
        }
        return o;
    }

    @Override
    protected void onRequestCancelPrintJob(PrintJob job) {
        final Runnable c = running.remove(job.getId());
        job.cancel();
        if (c != null) new Thread(c).start();
    }
}
