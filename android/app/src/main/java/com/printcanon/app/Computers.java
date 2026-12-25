package com.printcanon.app;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.URL;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CompletionService;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;

/** أجهزة الكمبيوتر المحفوظة وطابعاتها، والبحث عن الجهاز المتاح الآن. بلا أي اعتماد على أندرويد. */
class Computers {

    static class Printer {
        final String name, label;

        Printer(String name, String label) {
            this.name = name;
            this.label = label;
        }

        String title() {
            return label.isEmpty() ? name : label;
        }

        /** طابعات ويندوز التي لا تُخرج ورقة. المطابقة ضيقة كي لا تختفي طابعة حقيقية مثل Brother FAX-2840. */
        boolean isVirtual() {
            return VIRTUAL.matcher(name.trim()).matches();
        }
    }

    private static final Pattern VIRTUAL = Pattern.compile(
            "(.*\\bOneNote\\b.*|Microsoft Print to PDF|Microsoft XPS Document Writer|Fax|Generic / Text Only|Adobe PDF"
                    + "|Foxit .*PDF.*Printer|CutePDF Writer|PDFCreator|doPDF.*|PDF24.*)( \\([^()]*\\))?",
            Pattern.CASE_INSENSITIVE);

    static class Pc {
        String id = "", name = "", host = "", pin = "", port = "8765"; // host: اسم الجهاز في ويندوز
        final List<String> ips = new ArrayList<>();
        final List<Printer> printers = new ArrayList<>();
        final Set<String> favs = new LinkedHashSet<>(); // أسماء الطابعات المفضلة، منفصلة لأن قائمة الطابعات تُستبدل عند كل اتصال

        String title() {
            if (!name.isEmpty()) return name;
            if (!host.isEmpty()) return host;
            return ips.isEmpty() ? "PC" : ips.get(0);
        }
    }

    /** جهاز وُجد على الشبكة. */
    static class Found {
        final Pc pc;
        final String ip, id, host;

        Found(Pc pc, String ip, String id, String host) {
            this.pc = pc;
            this.ip = ip;
            this.id = id;
            this.host = host;
        }

        String base() {
            return "http://" + ip + ":" + pc.port;
        }
    }

    final List<Pc> list = new ArrayList<>();

    static Computers parse(String json) {
        Computers c = new Computers();
        try {
            JSONArray a = new JSONArray(json);
            for (int i = 0; i < a.length(); i++) {
                JSONObject o = a.getJSONObject(i);
                Pc p = new Pc();
                p.id = o.optString("id");
                p.name = o.optString("name");
                p.host = o.optString("host");
                p.pin = o.optString("pin");
                p.port = o.optString("port", "8765");
                JSONArray ips = o.optJSONArray("ips");
                for (int k = 0; ips != null && k < ips.length(); k++) p.ips.add(ips.getString(k));
                p.printers.addAll(parsePrinters(o.optJSONArray("printers")));
                JSONArray favs = o.optJSONArray("favs");
                for (int k = 0; favs != null && k < favs.length(); k++) p.favs.add(favs.getString(k));
                c.list.add(p);
            }
        } catch (JSONException ignored) {
        }
        return c;
    }

    static List<Printer> parsePrinters(JSONArray a) {
        List<Printer> out = new ArrayList<>();
        for (int k = 0; a != null && k < a.length() && k < 50; k++) {
            JSONObject o = a.optJSONObject(k);
            if (o == null || o.optString("name").isEmpty()) continue;
            Printer x = new Printer(o.optString("name"), o.optString("label"));
            if (!x.isVirtual()) out.add(x); // لا تظهر أبدًا، لا هنا ولا في نافذة الطباعة في أندرويد
        }
        return out;
    }

    String json() {
        JSONArray a = new JSONArray();
        try {
            for (Pc p : list) {
                JSONArray pr = new JSONArray();
                for (Printer x : p.printers) pr.put(new JSONObject().put("name", x.name).put("label", x.label));
                a.put(new JSONObject().put("id", p.id).put("name", p.name).put("host", p.host).put("pin", p.pin)
                        .put("port", p.port).put("ips", new JSONArray(p.ips)).put("printers", pr)
                        .put("favs", new JSONArray(p.favs)));
            }
        } catch (JSONException ignored) {
        }
        return a.toString();
    }

    Pc byId(String id) {
        if (id == null || id.isEmpty()) return null;
        for (Pc p : list) if (p.id.equals(id)) return p;
        return null;
    }

    /** يضيف جهازًا، أو يحدّث عنوانه ورمزه إن كان محفوظًا مع بقاء اسمه وطابعاته. */
    Pc add(Pc n) {
        Pc old = byId(n.id);
        for (Pc p : list) { // مضاف يدويًا قبل معرفة معرّفه
            if (old != null) break;
            if (p.id.isEmpty() && p.port.equals(n.port) && p.ips.equals(n.ips)) old = p;
            // الجهاز نفسه بمعرّف جديد بعد إعادة تثبيت البرنامج: الاسم نفسه وعنوان مشترك
            else if (!n.host.isEmpty() && p.host.equalsIgnoreCase(n.host) && !Collections.disjoint(p.ips, n.ips)) old = p;
        }
        if (old == null) {
            list.add(n);
            return n;
        }
        old.id = n.id;
        if (!n.host.isEmpty()) old.host = n.host;
        if (!n.name.isEmpty()) old.name = n.name;
        old.pin = n.pin;
        old.port = n.port;
        old.ips.clear();
        old.ips.addAll(n.ips);
        return old;
    }

    /** يثبّت نتيجة البحث: المعرّف إن كان مجهولًا، والعنوان الذي ردّ أولًا في القائمة. */
    Pc confirm(Found f) {
        Pc p = f.pc;
        if (p.id.isEmpty() && !f.id.isEmpty()) {
            Pc same = byId(f.id);
            if (same != null) { // الجهاز نفسه محفوظ مرتين
                if (!p.pin.isEmpty()) same.pin = p.pin;
                same.port = p.port;
                list.remove(p);
                p = same;
            }
            p.id = f.id;
        }
        if (!f.host.isEmpty()) p.host = f.host;
        p.ips.remove(f.ip);
        p.ips.add(0, f.ip);
        while (p.ips.size() > 4) p.ips.remove(p.ips.size() - 1);
        return p;
    }

    // ------------------------------------------------------------ البحث

    /** يجرّب كل العناوين معًا. يفضّل الجهاز prefer إن ردّ، وإلا أول جهاز في القائمة ردّ. لا يُرسل رمز PIN هنا. */
    static Found find(List<Pc> pcs, Pc prefer) {
        ExecutorService pool = Executors.newCachedThreadPool(r -> {
            Thread t = new Thread(r);
            t.setDaemon(true);
            return t;
        });
        try {
            CompletionService<Found> cs = new ExecutorCompletionService<>(pool);
            int n = 0;
            for (final Pc p : pcs) {
                Set<String> ips = new LinkedHashSet<>(p.ips);
                for (final String ip : ips) {
                    cs.submit(() -> probe(p, ip));
                    n++;
                }
                if (!p.id.isEmpty() && p.host.matches("[A-Za-z0-9-]+")) { // إن غيّر الراوتر العنوان
                    cs.submit(() -> probe(p, InetAddress.getByName(p.host + ".local").getHostAddress()));
                    n++;
                }
            }
            Found best = null;
            long end = System.nanoTime() + TimeUnit.SECONDS.toNanos(4);
            while (n-- > 0) {
                Future<Found> f = cs.poll(end - System.nanoTime(), TimeUnit.NANOSECONDS);
                if (f == null) break;
                Found x;
                try {
                    x = f.get();
                } catch (Exception e) {
                    continue;
                }
                if (x == null) continue;
                if (x.pc == prefer) return x;
                if (best == null || pcs.indexOf(x.pc) < pcs.indexOf(best.pc)) best = x;
            }
            return best;
        } catch (InterruptedException e) {
            return null;
        } finally {
            pool.shutdownNow();
        }
    }

    /** null إن لم يردّ أو كان جهازًا آخر على العنوان نفسه. */
    private static Found probe(Pc p, String ip) {
        if (ip.indexOf(':') >= 0) return null; // IPv6 غير مدعوم
        String base = "http://" + ip + ":" + p.port;
        try {
            JSONObject o = new JSONObject(get(base + "/id"));
            String id = o.optString("id");
            if (id.isEmpty() || !p.id.isEmpty() && !p.id.equals(id)) return null;
            return new Found(p, ip, id, o.optString("name"));
        } catch (Exception e) {
            if (!p.id.isEmpty()) return null;
        }
        try { // برنامج كمبيوتر أقدم من 1.6 لا يعرف معرّفه
            return "ok".equals(get(base + "/ping")) ? new Found(p, ip, "", "") : null;
        } catch (Exception e) {
            return null;
        }
    }

    private static String get(String url) throws Exception {
        return get(url, 2000, 4096);
    }

    static String get(String url, int readTimeout, int max) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        try {
            c.setConnectTimeout(1500);
            c.setReadTimeout(readTimeout);
            c.setInstanceFollowRedirects(false);
            if (c.getResponseCode() != 200) throw new Exception("HTTP");
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) {
                byte[] b = new byte[2048];
                int n;
                while (out.size() < max && (n = in.read(b)) > 0) out.write(b, 0, n);
            }
            return out.toString("UTF-8");
        } finally {
            c.disconnect();
        }
    }
}
