package com.printcanon.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Matrix;
import android.graphics.Rect;
import android.graphics.pdf.PdfRenderer;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.RouteInfo;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.URL;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.CompletionService;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;

/**
 * الطباعة بلا كمبيوتر: الطابعة على شبكة الواي فاي (الراوتر أو DIRECT-...)، والإنترنت من بيانات الهاتف إن لم يكن في الواي فاي إنترنت.
 */
class Direct {
    /** بداية معرّف الطابعة المباشرة في نظام الطباعة. معرّف الكمبيوتر 12 حرفًا فلا يختلطان. */
    static final String ID = "direct/";

    /** طابعة محفوظة: تظهر في القائمة وهي مطفأة أيضًا. */
    static class Saved {
        String uid, model, host, path;
        int port;
    }

    private static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences("cfg", Context.MODE_PRIVATE);
    }

    static synchronized List<Saved> saved(Context c) {
        List<Saved> out = new ArrayList<>();
        try {
            JSONArray a = new JSONArray(prefs(c).getString("direct", "[]"));
            for (int i = 0; i < a.length(); i++) {
                JSONObject o = a.getJSONObject(i);
                Saved s = new Saved();
                s.uid = o.getString("uid");
                s.model = o.getString("model");
                s.host = o.getString("host");
                s.path = o.getString("path");
                s.port = o.getInt("port");
                out.add(s);
            }
        } catch (JSONException ignored) {
        }
        return out;
    }

    private static synchronized void save(Context c, Ipp.Printer p) {
        try {
            JSONArray a = new JSONArray();
            a.put(new JSONObject().put("uid", p.uid).put("model", p.model).put("host", p.host).put("path", p.path).put("port", p.port));
            for (Saved s : saved(c))
                if (!s.uid.equals(p.uid) && a.length() < 10)
                    a.put(new JSONObject().put("uid", s.uid).put("model", s.model).put("host", s.host).put("path", s.path).put("port", s.port));
            prefs(c).edit().putString("direct", a.toString()).apply();
        } catch (JSONException ignored) {
        }
    }

    // ------------------------------------------------------------ الشبكات

    private static ConnectivityManager cm(Context c) {
        return (ConnectivityManager) c.getApplicationContext().getSystemService(Context.CONNECTIVITY_SERVICE);
    }

    /** شبكة الواي فاي، حتى لو كان أندرويد يفضّل بيانات الهاتف لأنها بلا إنترنت. */
    @SuppressWarnings("deprecation")
    static Network wifi(Context c) {
        ConnectivityManager m = cm(c);
        for (Network n : m.getAllNetworks()) {
            NetworkCapabilities k = m.getNetworkCapabilities(n);
            if (k != null && k.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) && !k.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return n;
        }
        return null;
    }

    interface Online {
        void done(boolean ok);
    }

    /** إنترنت لمتصفح التطبيق. إن كان الواي فاي بلا إنترنت (شبكة الطابعة) يستعمل بيانات الهاتف. */
    static class Internet {
        private final ConnectivityManager m;
        private ConnectivityManager.NetworkCallback callback;
        private Online online;

        Internet(Context c) {
            m = cm(c);
        }

        /** من الخيط الرئيسي، والرد عليه. */
        void open(Online result) {
            Network now = m.getActiveNetwork();
            NetworkCapabilities k = now == null ? null : m.getNetworkCapabilities(now);
            if (k != null && k.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)) {
                result.done(true);
                return;
            }
            online = result;
            final Handler main = new Handler(Looper.getMainLooper());
            callback = new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(final Network n) {
                    main.post(() -> {
                        if (callback == null) return; // أُغلق
                        m.bindProcessToNetwork(n); // الطابعة تُفتح على الواي فاي صراحةً فلا تتأثر
                        answer(true);
                    });
                }
            };
            try {
                m.requestNetwork(new NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_CELLULAR)
                        .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build(), callback);
            } catch (RuntimeException e) {
                callback = null;
                answer(false);
                return;
            }
            main.postDelayed(() -> answer(false), 10000);
        }

        private void answer(boolean ok) {
            Online o = online;
            online = null;
            if (o != null) o.done(ok);
        }

        void close() {
            online = null;
            if (callback == null) return;
            m.bindProcessToNetwork(null);
            m.unregisterNetworkCallback(callback);
            callback = null;
        }
    }

    // ------------------------------------------------------------ البحث عن الطابعة

    private static void probe(CompletionService<Ipp.Printer> cs, Set<String> seen, int[] count, final Network net, final String host, final int port, final String path) {
        if (!seen.add(host + ":" + port + "/" + path)) return;
        count[0]++;
        cs.submit(() -> {
            Ipp.Printer p = new Ipp.Printer(host, port, path, (URL u) -> (HttpURLConnection) net.openConnection(u));
            p.load();
            p.format(true); // لا تُعرض طابعة لا تقبل صورًا نقطية
            return p;
        });
    }

    /** يبحث في شبكة الواي فاي (حتى 5 ثوان). uid: يرجع فور العثور عليها؛ و"" يرجع بأول طابعة؛ و null يجمعها كلها. */
    static List<Ipp.Printer> find(Context c, String uid) {
        List<Ipp.Printer> out = new ArrayList<>();
        final Network net = wifi(c);
        if (net == null) return out;
        ExecutorService pool = Executors.newCachedThreadPool(r -> {
            Thread t = new Thread(r);
            t.setDaemon(true);
            return t;
        });
        CompletionService<Ipp.Printer> cs = new ExecutorCompletionService<>(pool);
        Set<String> seen = new LinkedHashSet<>(), own = new LinkedHashSet<>();
        int[] waiting = {0};
        try (DatagramSocket udp = new DatagramSocket()) {
            for (Saved s : saved(c)) probe(cs, seen, waiting, net, s.host, s.port, s.path);
            LinkProperties lp = cm(c).getLinkProperties(net);
            if (lp != null) {
                for (LinkAddress a : lp.getLinkAddresses()) {
                    if (!(a.getAddress() instanceof Inet4Address)) continue;
                    String ip = a.getAddress().getHostAddress();
                    own.add(ip);
                    probe(cs, seen, waiting, net, ip.substring(0, ip.lastIndexOf('.')) + ".1", 631, "ipp/print"); // الطابعة نفسها في DIRECT
                }
                for (RouteInfo r : lp.getRoutes())
                    if (r.getGateway() instanceof Inet4Address && !r.getGateway().isAnyLocalAddress())
                        probe(cs, seen, waiting, net, r.getGateway().getHostAddress(), 631, "ipp/print");
            }
            boolean listen = true;
            try {
                net.bindSocket(udp);
                udp.setSoTimeout(150);
                byte[] q = Ipp.mdnsQuery();
                udp.send(new DatagramPacket(q, q.length, InetAddress.getByName("224.0.0.251"), 5353));
            } catch (IOException e) {
                listen = false;
            }
            long start = System.nanoTime();
            byte[] buf = new byte[9000];
            while (true) {
                long ms = (System.nanoTime() - start) / 1000000;
                if (listen && ms > 2500) listen = false;
                if (ms > 5000 || !listen && waiting[0] == 0) break;
                if (listen) {
                    try {
                        DatagramPacket d = new DatagramPacket(buf, buf.length);
                        udp.receive(d);
                        String host = d.getAddress().getHostAddress();
                        if (!own.contains(host))
                            for (String s : Ipp.parseMdns(buf, d.getLength())) {
                                int k = s.indexOf('/');
                                probe(cs, seen, waiting, net, host, Integer.parseInt(s.substring(0, k)), s.substring(k + 1));
                            }
                    } catch (IOException ignored) { // لا رد بعد
                    }
                }
                Future<Ipp.Printer> f = listen ? cs.poll() : cs.poll(200, TimeUnit.MILLISECONDS);
                if (f == null) continue;
                waiting[0]--;
                Ipp.Printer p;
                try {
                    p = f.get();
                } catch (java.util.concurrent.ExecutionException e) {
                    continue;
                }
                boolean known = false;
                for (Ipp.Printer x : out) known |= x.uid.equals(p.uid);
                if (known) continue;
                out.add(p);
                save(c, p);
                if (uid != null && (uid.isEmpty() || uid.equals(p.uid))) break;
            }
        } catch (IOException | InterruptedException ignored) {
        } finally {
            pool.shutdownNow();
        }
        return out;
    }

    /** الطابعة المطلوبة إن كانت على الشبكة الآن، وإلا null. */
    static Ipp.Printer find1(Context c, String uid) {
        for (Ipp.Printer p : find(c, uid)) if (p.uid.equals(uid)) return p;
        return null;
    }

    // ------------------------------------------------------------ الطباعة

    /** مكان الصفحة على الورقة: مصفوفة من نقاط PDF إلى نقاط الطباعة. {a, b, c, d, tx, ty} */
    static float[] place(int pw, int ph, int w, int h, int dpi, double left, double top, double right, double bottom) {
        boolean turn = pw > ph != w > h && pw != ph;
        double sw = turn ? ph : pw, sh = turn ? pw : ph, scale = dpi / 72.0, x, y;
        if (Math.abs(sw * scale - w) < w * 0.02 && Math.abs(sh * scale - h) < h * 0.02) { // الصفحة بمقاس الورقة: كما هي
            x = (w - sw * scale) / 2;
            y = (h - sh * scale) / 2;
        } else { // مقاس آخر: ملاءمة داخل ما تطبعه الطابعة
            double k = dpi / 25.4, aw = w - (left + right) * k, ah = h - (top + bottom) * k;
            scale = Math.min(aw / sw, ah / sh);
            x = left * k + (aw - sw * scale) / 2;
            y = top * k + (ah - sh * scale) / 2;
        }
        float s = (float) scale;
        // الدوران 90°: ‏(px, py) ← (ph - py, px)
        return turn ? new float[]{0, -s, s, 0, (float) (x + ph * scale), (float) y} : new float[]{s, 0, 0, s, (float) x, (float) y};
    }

    /** يحوّل ملف PDF إلى صور الطابعة ويرسله. الملفات المؤقتة تُحذف دائمًا. */
    static void print(Context c, Ipp.Printer p, File pdf, Ipp.Paper paper, boolean color, int copies, String title) throws IOException {
        p.ready();
        final Ipp.Format f = p.format(color);
        final int w = (int) Math.round(paper.w / 25.4 * f.dpi), h = (int) Math.round(paper.h / 25.4 * f.dpi);
        final boolean pwg = f.mime.equals("image/pwg-raster"), jpeg = f.mime.equals("image/jpeg");
        List<File> pages = new ArrayList<>();
        try {
            // يُرسم الملف كله أولًا، فلا تخرج ورقة إن فشل الرسم
            try (ParcelFileDescriptor fd = ParcelFileDescriptor.open(pdf, ParcelFileDescriptor.MODE_READ_ONLY);
                 PdfRenderer r = new PdfRenderer(fd)) {
                for (int i = 0; i < r.getPageCount(); i++) {
                    if (p.isCancelled()) throw new IOException("cancelled");
                    File out = File.createTempFile("job", ".ras", c.getCacheDir());
                    pages.add(out);
                    try (PdfRenderer.Page page = r.openPage(i); OutputStream o = new BufferedOutputStream(new FileOutputStream(out), 65536)) {
                        float[] m = place(page.getWidth(), page.getHeight(), w, h, f.dpi,
                                p.margin("left"), p.margin("top"), p.margin("right"), p.margin("bottom"));
                        if (jpeg) {
                            Bitmap b = draw(page, m, w, 0, h, null);
                            b.compress(Bitmap.CompressFormat.JPEG, 92, o);
                            b.recycle();
                        } else {
                            o.write(pwg ? Ipp.pwgHeader(w, h, f.bpp, f.dpi, 4, paper.key) : Ipp.urfHeader(w, h, f.bpp, f.dpi, 4));
                            raster(page, m, w, h, f.bpp, o);
                        }
                    }
                }
            } catch (SecurityException e) {
                throw new Ipp.UserError("الملف محمي بكلمة مرور", "Le document est protégé par un mot de passe");
            } catch (OutOfMemoryError e) {
                throw new Ipp.UserError("الصفحة كبيرة على ذاكرة الهاتف", "Page trop grande pour la mémoire du téléphone");
            }
            if (pages.isEmpty()) throw new Ipp.UserError("الملف فارغ", "Document vide");
            List<File> all = new ArrayList<>();
            for (int i = 0; i < copies; i++) all.addAll(pages);
            if (jpeg) { // صورة لكل مهمة
                for (File x : all) {
                    List<File> one = new ArrayList<>();
                    one.add(x);
                    p.submit(body(new byte[0], one), f, paper, color, title, 0);
                }
                return;
            }
            byte[] head = pwg ? "RaS2".getBytes(Ipp.UTF8)
                    : ByteBuffer.allocate(12).put("UNIRAST\0".getBytes(Ipp.UTF8)).putInt(all.size()).array();
            p.submit(body(head, all), f, paper, color, title, 6000);
        } finally {
            for (File x : pages) x.delete();
        }
    }

    private static Ipp.Body body(final byte[] head, final List<File> files) {
        return new Ipp.Body() {
            @Override
            public long size() {
                long n = head.length;
                for (File f : files) n += f.length();
                return n;
            }

            @Override
            public void writeTo(OutputStream out) throws IOException {
                out.write(head);
                byte[] b = new byte[65536];
                for (File f : files) {
                    try (InputStream in = new FileInputStream(f)) {
                        int n;
                        while ((n = in.read(b)) > 0) out.write(b, 0, n);
                    }
                }
            }
        };
    }

    /** شريطًا شريطًا: ورقة A4 كاملة بدقة 600 لا تتسع لها ذاكرة بعض الهواتف. */
    private static void raster(PdfRenderer.Page page, float[] m, int w, int h, int bpp, OutputStream out) throws IOException {
        int band = Math.min(h, 1024);
        Bitmap b = null;
        int[] px = new int[w];
        byte[] data = new byte[w * band * bpp];
        for (int y = 0; y < h; y += band) {
            int n = Math.min(band, h - y), at = 0;
            b = draw(page, m, w, y, band, b);
            for (int i = 0; i < n; i++) {
                b.getPixels(px, 0, w, 0, i, w, 1);
                for (int v : px) {
                    int r = v >> 16 & 255, g = v >> 8 & 255, l = v & 255;
                    if (bpp == 3) {
                        data[at++] = (byte) r;
                        data[at++] = (byte) g;
                        data[at++] = (byte) l;
                    } else data[at++] = (byte) ((299 * r + 587 * g + 114 * l + 500) / 1000);
                }
            }
            Ipp.rows(out, data, w, n, bpp);
        }
        if (b != null) b.recycle();
    }

    private static Bitmap draw(PdfRenderer.Page page, float[] m, int w, int top, int height, Bitmap b) {
        if (b == null) b = Bitmap.createBitmap(w, height, Bitmap.Config.ARGB_8888);
        b.eraseColor(Color.WHITE);
        Matrix t = new Matrix();
        t.setValues(new float[]{m[0], m[1], m[4], m[2], m[3], m[5] - top, 0, 0, 1});
        page.render(b, new Rect(0, 0, w, height), t, PdfRenderer.Page.RENDER_MODE_FOR_PRINT);
        return b;
    }

    static String text(Throwable e) {
        boolean fr = "fr".equals(Locale.getDefault().getLanguage());
        if (e instanceof Ipp.UserError) return fr ? ((Ipp.UserError) e).fr : ((Ipp.UserError) e).ar;
        return fr ? "Impression directe impossible. Vérifiez que l'imprimante est allumée et le VPN désactivé"
                : "تعذّرت الطباعة المباشرة. تأكد أن الطابعة تعمل وأن VPN متوقف";
    }
}
