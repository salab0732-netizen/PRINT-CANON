package com.printcanon.app;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.ByteBuffer;
import java.nio.charset.Charset;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * طباعة مباشرة من الهاتف إلى طابعة على الواي فاي بلا كمبيوتر (IPP، كما في AirPrint و Mopria).
 * الخوارزمية نفسها في server/ipp.py. بلا أي اعتماد على أندرويد.
 */
class Ipp {
    static final Charset UTF8 = Charset.forName("UTF-8");
    static final int PRINT_JOB = 0x0002, CANCEL_JOB = 0x0008, GET_JOB = 0x0009, GET_PRINTER = 0x000B;
    static final int INT = 0x21, ENUM = 0x23, RESOLUTION = 0x32, NAME = 0x42, KEYWORD = 0x44, URI = 0x45, CHARSET = 0x47, LANGUAGE = 0x48, MIME = 0x49;

    /** خطأ يُعرض للمستخدم. */
    static class UserError extends IOException {
        final String ar, fr;

        UserError(String ar, String fr) {
            super(fr);
            this.ar = ar;
            this.fr = fr;
        }
    }

    /** يفتح الاتصال على شبكة بعينها (واي فاي الطابعة)، ولو كان إنترنت الهاتف على شبكة أخرى. */
    interface Opener {
        HttpURLConnection open(URL url) throws IOException;
    }

    /** ملف المهمة الجاهز. */
    interface Body {
        long size();

        void writeTo(OutputStream out) throws IOException;
    }

    static class Reply {
        int status;
        final Map<String, List<Object>> attrs = new HashMap<>();

        List<Object> all(String name) {
            List<Object> l = attrs.get(name);
            return l == null ? Collections.emptyList() : l;
        }

        boolean has(String name, Object value) {
            return all(name).contains(value);
        }

        int num(String name, int fallback) {
            List<Object> l = all(name);
            return !l.isEmpty() && l.get(0) instanceof Integer ? (Integer) l.get(0) : fallback;
        }

        String text(String name) {
            List<Object> l = all(name);
            return l.isEmpty() ? "" : String.valueOf(l.get(0)).trim();
        }
    }

    // ------------------------------------------------------------ الرسائل

    static void attr(ByteArrayOutputStream out, int tag, String name, Object... values) {
        for (int i = 0; i < values.length; i++) {
            byte[] n = i == 0 ? name.getBytes(UTF8) : new byte[0];
            byte[] v = values[i] instanceof Integer ? ByteBuffer.allocate(4).putInt((Integer) values[i]).array()
                    : values[i] instanceof byte[] ? (byte[]) values[i] : String.valueOf(values[i]).getBytes(UTF8);
            out.write(tag);
            out.write(n.length >> 8);
            out.write(n.length);
            out.write(n, 0, n.length);
            out.write(v.length >> 8);
            out.write(v.length);
            out.write(v, 0, v.length);
        }
    }

    static byte[] build(int op, String uri, ByteArrayOutputStream attrs, ByteArrayOutputStream job) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] head = {1, 1, (byte) (op >> 8), (byte) op, 0, 0, 0, 1, 1};
        out.write(head, 0, head.length);
        attr(out, CHARSET, "attributes-charset", "utf-8");
        attr(out, LANGUAGE, "attributes-natural-language", "en");
        attr(out, URI, "printer-uri", uri);
        if (op == GET_JOB || op == CANCEL_JOB) append(out, attrs); // job-id يلي printer-uri مباشرة
        attr(out, NAME, "requesting-user-name", "PrintCanon");
        if (op != GET_JOB && op != CANCEL_JOB) append(out, attrs);
        if (job != null && job.size() > 0) {
            out.write(2);
            append(out, job);
        }
        out.write(3);
        return out.toByteArray();
    }

    private static void append(ByteArrayOutputStream out, ByteArrayOutputStream more) {
        if (more != null) out.write(more.toByteArray(), 0, more.size());
    }

    /** محتوى المجموعات (collections) غير مطلوب فيُتجاوز. */
    static Reply parse(byte[] d) throws IOException {
        try {
            ByteBuffer b = ByteBuffer.wrap(d);
            Reply r = new Reply();
            r.status = b.getShort(2) & 0xFFFF;
            b.position(8);
            String name = "";
            int depth = 0;
            while (b.hasRemaining()) {
                int tag = b.get() & 255;
                if (tag == 3) break;
                if (tag < 0x10) continue;
                byte[] k = new byte[b.getShort() & 0xFFFF];
                b.get(k);
                byte[] v = new byte[b.getShort() & 0xFFFF];
                b.get(v);
                if (tag == 0x34) depth++;
                else if (tag == 0x37) depth--;
                if (depth > 0 || tag == 0x37 || tag == 0x4A) continue;
                if (k.length > 0) name = new String(k, UTF8);
                Object x;
                if ((tag == INT || tag == ENUM) && v.length == 4) x = ByteBuffer.wrap(v).getInt();
                else if (tag == RESOLUTION && v.length == 9) {
                    ByteBuffer q = ByteBuffer.wrap(v);
                    int w = q.getInt(), h = q.getInt();
                    if (w != h) continue;
                    x = q.get() == 3 ? w : (int) Math.round(w * 2.54);
                } else if (tag == 0x22) x = v.length > 0 && v[0] != 0;
                else if (tag >= 0x40 && tag < 0x60) x = new String(v, UTF8);
                else continue;
                List<Object> l = r.attrs.get(name);
                if (l == null) r.attrs.put(name, l = new ArrayList<>());
                l.add(x);
            }
            return r;
        } catch (RuntimeException e) {
            throw new IOException("IPP", e);
        }
    }

    // ------------------------------------------------------------ الصور النقطية

    /** يضغط أسطر الصورة. الترميز مشترك بين PWG و URF. */
    static void rows(OutputStream out, byte[] data, int width, int height, int bpp) throws IOException {
        int line = width * bpp, y = 0;
        while (y < height) {
            int n = 1;
            while (n < 256 && y + n < height && same(data, y * line, (y + n) * line, line)) n++;
            out.write(n - 1);
            for (int x = 0; x < width; x += 128) {
                int at = y * line + x * bpp, count = Math.min(128, width - x);
                boolean flat = count == 1 || same(data, at, at + bpp, (count - 1) * bpp);
                out.write(flat ? count - 1 : 257 - count);
                out.write(data, at, flat ? bpp : count * bpp);
            }
            y += n;
        }
    }

    private static boolean same(byte[] d, int a, int b, int n) {
        for (int i = 0; i < n; i++) if (d[a + i] != d[b + i]) return false;
        return true;
    }

    static byte[] pwgHeader(int width, int height, int bpp, int dpi, int quality, String media) {
        ByteBuffer h = ByteBuffer.allocate(1796);
        text(h, 0, "PwgRaster");
        nums(h, 276, dpi, dpi);
        nums(h, 340, 1);
        nums(h, 352, Math.round(width * 72f / dpi), Math.round(height * 72f / dpi));
        nums(h, 372, width, height);
        nums(h, 384, 8, 8 * bpp, width * bpp, 0, bpp == 3 ? 19 : 18); // sRGB / sGray
        nums(h, 420, bpp);
        nums(h, 452, 0, 1, 1, 0, 0, width, height, 0xFFFFFF, quality);
        text(h, 1732, media);
        return h.array();
    }

    private static void nums(ByteBuffer h, int at, int... v) {
        for (int i = 0; i < v.length; i++) h.putInt(at + 4 * i, v[i]);
    }

    private static void text(ByteBuffer h, int at, String s) {
        byte[] b = s.getBytes(UTF8);
        h.position(at);
        h.put(b, 0, Math.min(63, b.length));
    }

    static byte[] urfHeader(int width, int height, int bpp, int dpi, int quality) {
        ByteBuffer h = ByteBuffer.allocate(32);
        h.put((byte) (8 * bpp)).put((byte) (bpp == 3 ? 1 : 0)).put((byte) 1).put((byte) quality);
        h.putInt(0).putInt(0).putInt(width).putInt(height).putInt(dpi).putInt(0).putInt(0);
        return h.array();
    }

    // ------------------------------------------------------------ الطابعة

    static class Paper {
        final String key;
        final double w, h; // مم

        Paper(String key, double w, double h) {
            this.key = key;
            this.w = w;
            this.h = h;
        }
    }

    /** نوع الملف ودقته وعدد ألوان النقطة. */
    static class Format {
        final String mime;
        final int dpi, bpp;

        Format(String mime, int dpi, int bpp) {
            this.mime = mime;
            this.dpi = dpi;
            this.bpp = bpp;
        }
    }

    private static final Pattern MEDIA = Pattern.compile("(.+)_([\\d.]+)x([\\d.]+)(mm|in)");

    static class Printer {
        final String host, path;
        final int port;
        String uid = "", model = "";
        private final Opener net;
        private volatile Reply attrs;
        private volatile HttpURLConnection conn;
        private volatile int job = 0;
        private volatile boolean cancelled = false;

        Printer(String host, int port, String path, Opener net) {
            this.host = host;
            this.port = port;
            this.path = path.replaceAll("^/+|/+$", "");
            this.net = net;
        }

        private String uri() {
            return "ipp://" + host + ":" + port + "/" + path;
        }

        private Reply call(byte[] message, Body body, int timeout) throws IOException {
            HttpURLConnection c = net.open(new URL("http", host, port, "/" + path));
            if (body != null) conn = c;
            try {
                c.setRequestMethod("POST");
                c.setDoOutput(true);
                c.setUseCaches(false);
                c.setInstanceFollowRedirects(false);
                c.setConnectTimeout(3000);
                c.setReadTimeout(timeout);
                c.setRequestProperty("Content-Type", "application/ipp");
                // طول ثابت: لا يعيد أندرويد الإرسال وحده، فلا يُطبع الملف مرتين
                c.setFixedLengthStreamingMode(message.length + (body == null ? 0 : body.size()));
                try (OutputStream out = c.getOutputStream()) {
                    out.write(message);
                    if (body != null) body.writeTo(out);
                }
                if (c.getResponseCode() != 200) throw new IOException("HTTP " + c.getResponseCode());
                ByteArrayOutputStream in = new ByteArrayOutputStream();
                try (InputStream i = c.getInputStream()) {
                    byte[] b = new byte[8192];
                    int n;
                    while ((n = i.read(b)) > 0 && in.size() < 4_000_000) in.write(b, 0, n);
                }
                return parse(in.toByteArray());
            } finally {
                c.disconnect();
            }
        }

        /** يسأل الطابعة عن اسمها وقدراتها. */
        Reply load() throws IOException {
            ByteArrayOutputStream a = new ByteArrayOutputStream();
            attr(a, KEYWORD, "requested-attributes", "all");
            Reply r = call(build(GET_PRINTER, uri(), a, null), null, 5000);
            if (r.status >= 0x400) throw new IOException("IPP 0x" + Integer.toHexString(r.status));
            attrs = r;
            uid = r.text("printer-uuid");
            if (uid.isEmpty()) uid = host + ":" + port + "/" + path;
            model = r.text("printer-make-and-model");
            if (model.isEmpty()) model = r.text("printer-name");
            if (model.isEmpty()) model = "Printer";
            if (model.length() > 60) model = model.substring(0, 60);
            return r;
        }

        List<Paper> papers() {
            Map<String, Paper> out = new LinkedHashMap<>();
            List<Object> keys = new ArrayList<>(attrs.all("media-default"));
            keys.addAll(attrs.all("media-supported"));
            for (Object o : keys) {
                String k = String.valueOf(o);
                Matcher m = MEDIA.matcher(k);
                if (!m.matches() || k.startsWith("custom_") || k.startsWith("roll_") || out.containsKey(k)) continue;
                double unit = "mm".equals(m.group(4)) ? 1 : 25.4;
                try {
                    out.put(k, new Paper(k, Double.parseDouble(m.group(2)) * unit, Double.parseDouble(m.group(3)) * unit));
                } catch (NumberFormatException ignored) {
                }
            }
            if (out.isEmpty()) out.put("", new Paper("iso_a4_210x297mm", 210, 297));
            return new ArrayList<>(out.values());
        }

        /** الورق المطلوب بالمليمتر، أو null إن كانت الطابعة لا تعرفه. */
        Paper paper(double w, double h) {
            for (Paper p : papers()) if (Math.abs(p.w - w) < 2 && Math.abs(p.h - h) < 2) return p;
            return null;
        }

        boolean color() {
            List<Object> c = attrs.all("color-supported");
            if (!c.isEmpty()) return Boolean.TRUE.equals(c.get(0));
            return attrs.all("print-color-mode-supported").isEmpty() || attrs.has("print-color-mode-supported", "color");
        }

        /** الهامش الذي لا تطبع فيه الطابعة، بالمليمتر. */
        double margin(String side) {
            int max = 0;
            for (Object x : attrs.all("media-" + side + "-margin-supported")) if (x instanceof Integer) max = Math.max(max, (Integer) x);
            return max > 0 ? Math.min(20, max / 100.0) : 5;
        }

        Format format(boolean color) throws UserError {
            List<Integer> dpi = new ArrayList<>();
            if (attrs.has("document-format-supported", "image/pwg-raster")) {
                for (Object x : attrs.all("pwg-raster-document-resolution-supported")) if (x instanceof Integer) dpi.add((Integer) x);
                List<Object> t = attrs.all("pwg-raster-document-type-supported");
                boolean grey = (t.isEmpty() || t.contains("sgray_8")) && (!color || !t.isEmpty() && !t.contains("srgb_8"));
                return new Format("image/pwg-raster", nearest(dpi), grey ? 1 : 3);
            }
            if (attrs.has("document-format-supported", "image/urf")) {
                List<Object> urf = attrs.all("urf-supported");
                for (Object x : urf) {
                    if (!String.valueOf(x).startsWith("RS")) continue;
                    Matcher m = Pattern.compile("\\d+").matcher(String.valueOf(x));
                    while (m.find()) dpi.add(Integer.parseInt(m.group()));
                }
                return new Format("image/urf", nearest(dpi), urf.contains("W8") && (!color || !urf.contains("SRGB24")) ? 1 : 3);
            }
            if (attrs.has("document-format-supported", "image/jpeg")) return new Format("image/jpeg", 300, 3);
            throw new UserError("هذه الطابعة لا تقبل الطباعة المباشرة من الهاتف", "Cette imprimante n'accepte pas l'impression directe");
        }

        private static int nearest(List<Integer> found) {
            int best = 0;
            for (int d : found) if (best == 0 || Math.abs(d - 300) < Math.abs(best - 300) || Math.abs(d - 300) == Math.abs(best - 300) && d < best) best = d;
            return best == 0 ? 300 : best;
        }

        /** خطأ واضح إن كانت الطابعة متوقفة. */
        void ready() throws IOException {
            Reply a = load();
            if (a.num("printer-state", 3) != 5) return;
            String why = a.all("printer-state-reasons").toString();
            String[][] known = {{"media-empty", "لا يوجد ورق", "plus de papier"}, {"media-needed", "لا يوجد ورق", "plus de papier"},
                    {"jam", "ورق عالق", "bourrage papier"}, {"open", "الغطاء مفتوح", "capot ouvert"}, {"empty", "الحبر فارغ", "encre vide"}};
            for (String[] k : known)
                if (why.contains(k[0])) throw new UserError("الطابعة متوقفة: " + k[1], "Imprimante arrêtée : " + k[2]);
            throw new UserError("الطابعة متوقفة، انظر الرسالة على شاشتها", "Imprimante arrêtée : voyez le message sur son écran");
        }

        void submit(Body file, Format f, Paper paper, boolean color, String title, long watchMs) throws IOException {
            ByteArrayOutputStream ops = new ByteArrayOutputStream(), jobAttrs = new ByteArrayOutputStream();
            String t = title == null || title.trim().isEmpty() ? "Print Canon" : title.trim();
            attr(ops, NAME, "job-name", t.length() > 60 ? t.substring(0, 60) : t);
            attr(ops, MIME, "document-format", f.mime);
            attr(jobAttrs, KEYWORD, "media", paper.key);
            if (attrs.has("print-quality-supported", 4)) attr(jobAttrs, ENUM, "print-quality", 4);
            String mode = color ? "color" : "monochrome";
            if (attrs.has("print-color-mode-supported", mode)) attr(jobAttrs, KEYWORD, "print-color-mode", mode);
            if (cancelled) throw new IOException("cancelled");
            Reply r;
            try { // الطابعة تستقبل على مهل أثناء الطباعة، لذلك المهلة طويلة
                r = call(build(PRINT_JOB, uri(), ops, jobAttrs), file, 300000);
            } catch (ConnectException e) {
                throw new UserError("تعذّر الاتصال بالطابعة", "Impossible de joindre l'imprimante");
            } catch (IOException e) {
                throw new UserError("انقطع الاتصال بالطابعة أثناء الإرسال. تأكد هل طُبع الملف قبل الإعادة",
                        "Connexion à l'imprimante interrompue. Vérifiez si le document est sorti avant de réessayer");
            }
            if (r.status == 0x0503 || r.status == 0x0506 || r.status == 0x0507)
                throw new UserError("الطابعة مشغولة الآن، أعد المحاولة بعد قليل", "Imprimante occupée, réessayez dans un instant");
            if (r.status >= 0x400) {
                String code = " (IPP 0x" + Integer.toHexString(r.status) + ")";
                throw new UserError("رفضت الطابعة الملف" + code, "L'imprimante a refusé le document" + code);
            }
            job = r.num("job-id", 0);
            if (cancelled) cancelJob();
            watch(watchMs);
        }

        /** يكشف المهمة التي ألغتها الطابعة فور استلامها. */
        private void watch(long ms) throws IOException {
            long end = System.nanoTime() + ms * 1000000;
            while (job > 0 && !cancelled && System.nanoTime() < end) {
                Reply a;
                try {
                    a = call(build(GET_JOB, uri(), jobId(), null), null, 5000);
                } catch (IOException e) {
                    return;
                }
                int state = a.num("job-state", 9);
                if ((state == 7 || state == 8) && !cancelled) {
                    String why = " " + a.all("job-state-reasons");
                    throw new UserError("ألغت الطابعة المهمة" + why, "L'imprimante a annulé la tâche" + why);
                }
                if (state == 9) return;
                try {
                    Thread.sleep(1000);
                } catch (InterruptedException e) {
                    return;
                }
            }
        }

        private ByteArrayOutputStream jobId() {
            ByteArrayOutputStream a = new ByteArrayOutputStream();
            attr(a, INT, "job-id", job);
            return a;
        }

        boolean isCancelled() {
            return cancelled;
        }

        void cancel() {
            cancelled = true;
            if (job > 0) {
                cancelJob();
                return;
            }
            HttpURLConnection c = conn;
            if (c != null) c.disconnect();
        }

        private void cancelJob() {
            try {
                call(build(CANCEL_JOB, uri(), jobId(), null), null, 5000);
            } catch (IOException ignored) {
            }
        }
    }

    // ------------------------------------------------------------ البحث (mDNS)

    /** سؤال «من يقدّم IPP؟» مع طلب رد مباشر إلينا. */
    static byte[] mdnsQuery() {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        byte[] head = {0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0};
        o.write(head, 0, head.length);
        for (String s : new String[]{"_ipp", "_tcp", "local"}) {
            o.write(s.length());
            o.write(s.getBytes(UTF8), 0, s.length());
        }
        byte[] tail = {0, 0, 12, (byte) 0x80, 1};
        o.write(tail, 0, tail.length);
        return o.toByteArray();
    }

    private static String dnsName(ByteBuffer b, int pos, int[] end) {
        StringBuilder s = new StringBuilder();
        int stop = -1, hops = 0;
        while (true) {
            int n = b.get(pos) & 255;
            if (n >= 0xC0) {
                if (stop < 0) stop = pos + 2;
                pos = (n & 0x3F) << 8 | b.get(pos + 1) & 255;
                if (++hops > 40) throw new IllegalArgumentException("loop");
            } else if (n == 0) {
                end[0] = stop < 0 ? pos + 1 : stop;
                return s.toString();
            } else {
                if (s.length() > 0) s.append('.');
                s.append(string(b, pos + 1, n));
                pos += 1 + n;
            }
        }
    }

    private static String string(ByteBuffer b, int at, int n) {
        byte[] x = new byte[n];
        for (int i = 0; i < n; i++) x[i] = b.get(at + i);
        return new String(x, UTF8);
    }

    /** ["المنفذ/المسار"] لخدمات IPP المعلنة في الرد. */
    static List<String> parseMdns(byte[] data, int length) {
        List<String> out = new ArrayList<>(), names = new ArrayList<>();
        Map<String, Integer> ports = new HashMap<>();
        Map<String, String> paths = new HashMap<>();
        try {
            ByteBuffer b = ByteBuffer.wrap(data, 0, length).slice();
            int[] p = {12};
            for (int i = b.getShort(4) & 0xFFFF; i > 0; i--) {
                dnsName(b, p[0], p);
                p[0] += 4;
            }
            for (int i = (b.getShort(6) & 0xFFFF) + (b.getShort(8) & 0xFFFF) + (b.getShort(10) & 0xFFFF); i > 0; i--) {
                String name = dnsName(b, p[0], p);
                int kind = b.getShort(p[0]) & 0xFFFF, n = b.getShort(p[0] + 8) & 0xFFFF, at = p[0] + 10;
                if (kind == 12 && name.equalsIgnoreCase("_ipp._tcp.local")) names.add(dnsName(b, at, new int[1]));
                else if (kind == 33) ports.put(name, b.getShort(at + 4) & 0xFFFF);
                else if (kind == 16) {
                    for (int k = at; k < at + n; k += 1 + (b.get(k) & 255)) {
                        String s = string(b, k + 1, b.get(k) & 255);
                        if (s.toLowerCase(java.util.Locale.ROOT).startsWith("rp=")) paths.put(name, s.substring(3));
                    }
                }
                p[0] = at + n;
            }
        } catch (RuntimeException e) {
            return out;
        }
        for (String x : names) out.add((ports.containsKey(x) ? ports.get(x) : 631) + "/" + (paths.containsKey(x) ? paths.get(x) : "ipp/print"));
        return out;
    }
}
