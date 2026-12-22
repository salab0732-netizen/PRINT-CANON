package com.printcanon.app;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Map;

/** يرسل ملف PDF مع خياراته إلى برنامج الكمبيوتر في طلب واحد. بلا أي اعتماد على أندرويد. */
class PrintClient {
    private volatile HttpURLConnection conn;
    private volatile boolean cancelled = false;

    /** يرجع رد الخادم JSON، حتى في حالة الخطأ. لا يعيد المحاولة أبدًا حتى لا يُطبع الملف مرتين. */
    String print(String base, Map<String, String> fields, String name, InputStream pdf) throws IOException {
        String boundary = "PrintCanon" + Long.toHexString(System.nanoTime());
        HttpURLConnection c = (HttpURLConnection) new URL(base + "/print").openConnection();
        conn = c;
        try {
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setInstanceFollowRedirects(false);
            c.setConnectTimeout(5000);
            c.setReadTimeout(5 * 60 * 1000); // الملفات الكبيرة تأخذ وقتًا
            c.setChunkedStreamingMode(0);
            c.setRequestProperty("Content-Type", "multipart/form-data; boundary=" + boundary);
            if (cancelled) throw new IOException("cancelled");
            try (OutputStream out = c.getOutputStream()) {
                for (Map.Entry<String, String> e : fields.entrySet()) {
                    out.write(("--" + boundary + "\r\nContent-Disposition: form-data; name=\"" + e.getKey()
                            + "\"\r\n\r\n" + e.getValue() + "\r\n").getBytes("UTF-8"));
                }
                out.write(("--" + boundary + "\r\nContent-Disposition: form-data; name=\"file\"; filename=\""
                        + fileName(name) + "\"\r\nContent-Type: application/pdf\r\n\r\n").getBytes("UTF-8"));
                byte[] b = new byte[65536];
                int n;
                while ((n = pdf.read(b)) > 0) {
                    if (cancelled) throw new IOException("cancelled");
                    out.write(b, 0, n);
                }
                out.write(("\r\n--" + boundary + "--\r\n").getBytes("UTF-8"));
            }
            InputStream in = c.getResponseCode() < 400 ? c.getInputStream() : c.getErrorStream();
            return in == null ? "" : read(in);
        } finally {
            c.disconnect();
        }
    }

    void cancel() {
        cancelled = true;
        HttpURLConnection c = conn;
        if (c != null) c.disconnect();
    }

    static String fileName(String name) {
        String s = name == null ? "" : name.replaceAll("[\\p{Cntrl}\"\\\\/:*?<>|]+", " ").trim();
        if (s.toLowerCase(java.util.Locale.ROOT).endsWith(".pdf")) s = s.substring(0, s.length() - 4).trim();
        if (s.length() > 80) s = s.substring(0, 80).trim();
        return (s.isEmpty() ? "document" : s) + ".pdf";
    }

    private static String read(InputStream in) throws IOException {
        try (InputStream i = in) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] b = new byte[4096];
            int n;
            while (out.size() < 200000 && (n = i.read(b)) > 0) out.write(b, 0, n);
            return out.toString("UTF-8");
        }
    }
}
