package com.printcanon.app;

import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;

/** طابعة IPP وهمية تتكلم البروتوكول الحقيقي، بقدرات Canon G3020. */
class FakePrinter {
    final ServerSocket socket = new ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"));
    final List<Integer> ops = new ArrayList<>();
    volatile Ipp.Reply jobRequest;
    volatile byte[] job;
    volatile int state = 3, answer = 0, jobState = 9;
    volatile String reasons = "none", format = "image/urf";

    FakePrinter() throws IOException {
        Thread t = new Thread(() -> {
            while (!socket.isClosed()) {
                try (Socket s = socket.accept()) {
                    serve(s);
                } catch (IOException ignored) {
                }
            }
        });
        t.setDaemon(true);
        t.start();
    }

    Ipp.Printer client() {
        return new Ipp.Printer("127.0.0.1", socket.getLocalPort(), "/ipp/print", u -> (java.net.HttpURLConnection) u.openConnection());
    }

    private void serve(Socket s) throws IOException {
        DataInputStream in = new DataInputStream(s.getInputStream());
        StringBuilder head = new StringBuilder();
        while (head.indexOf("\r\n\r\n") < 0) head.append((char) in.readUnsignedByte());
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("(?i)content-length: (\\d+)").matcher(head);
        if (!m.find()) throw new IOException("length");
        byte[] body = new byte[Integer.parseInt(m.group(1))];
        in.readFully(body);
        int op = ByteBuffer.wrap(body).getShort(2);
        synchronized (ops) {
            ops.add(op);
        }
        ByteArrayOutputStream a = new ByteArrayOutputStream();
        int status = 0;
        if (op == Ipp.GET_PRINTER) {
            a.write(4);
            Ipp.attr(a, Ipp.NAME, "printer-make-and-model", "Canon G3020 series");
            Ipp.attr(a, Ipp.URI, "printer-uuid", "urn:uuid:1234");
            Ipp.attr(a, Ipp.ENUM, "printer-state", state);
            Ipp.attr(a, Ipp.KEYWORD, "printer-state-reasons", reasons);
            Ipp.attr(a, Ipp.KEYWORD, "print-color-mode-supported", "color", "monochrome");
            Ipp.attr(a, Ipp.MIME, "document-format-supported", "application/octet-stream", format, "image/jpeg");
            Ipp.attr(a, Ipp.KEYWORD, "urf-supported", "W8", "SRGB24", "RS300-600");
            Ipp.attr(a, Ipp.RESOLUTION, "pwg-raster-document-resolution-supported", res(300), res(600));
            Ipp.attr(a, Ipp.KEYWORD, "pwg-raster-document-type-supported", "sgray_8", "srgb_8");
            Ipp.attr(a, Ipp.KEYWORD, "media-default", "iso_a4_210x297mm");
            Ipp.attr(a, Ipp.KEYWORD, "media-supported", "na_letter_8.5x11in", "iso_a5_148x210mm", "custom_min_55x89mm");
            Ipp.attr(a, Ipp.INT, "media-left-margin-supported", 0, 340);
            Ipp.attr(a, Ipp.ENUM, "print-quality-supported", 4, 5);
        } else if (op == Ipp.PRINT_JOB) {
            jobRequest = Ipp.parse(body);
            int end = 8; // نتجاوز الخصائص حتى نهايتها
            while (body[end] != 3) {
                if (body[end] < 0x10) {
                    end++;
                    continue;
                }
                ByteBuffer b = ByteBuffer.wrap(body);
                end += 3 + b.getShort(end + 1);
                end += 2 + b.getShort(end);
            }
            job = java.util.Arrays.copyOfRange(body, end + 1, body.length);
            status = answer;
            a.write(2);
            Ipp.attr(a, Ipp.INT, "job-id", 7);
        } else if (op == Ipp.GET_JOB) {
            a.write(2);
            Ipp.attr(a, Ipp.ENUM, "job-state", jobState);
            Ipp.attr(a, Ipp.KEYWORD, "job-state-reasons", "aborted-by-system");
        }
        a.write(3);
        OutputStream out = s.getOutputStream();
        out.write(("HTTP/1.1 200 OK\r\nContent-Type: application/ipp\r\nContent-Length: " + (8 + a.size()) + "\r\nConnection: close\r\n\r\n").getBytes("UTF-8"));
        out.write(new byte[]{1, 1, (byte) (status >> 8), (byte) status, 0, 0, 0, 1});
        out.write(a.toByteArray());
        out.flush();
    }

    private static byte[] res(int dpi) {
        return ByteBuffer.allocate(9).putInt(dpi).putInt(dpi).put((byte) 3).array();
    }

    /** يفك ترميز الأسطر كما تفعل الطابعة. يبدأ من at[0] ويحرّكه إلى نهاية الصفحة. */
    static byte[] decode(byte[] d, int[] at, int w, int h, int bpp) {
        byte[] out = new byte[w * h * bpp];
        int y = 0, p = at[0];
        while (y < h) {
            int repeat = (d[p++] & 255) + 1, x = 0, line = y * w * bpp;
            while (x < w) {
                int c = d[p++] & 255;
                if (c < 128) {
                    for (int i = 0; i <= c; i++) System.arraycopy(d, p, out, line + (x + i) * bpp, bpp);
                    p += bpp;
                    x += c + 1;
                } else {
                    int n = 257 - c;
                    System.arraycopy(d, p, out, line + x * bpp, n * bpp);
                    p += n * bpp;
                    x += n;
                }
            }
            for (int i = 1; i < repeat; i++) System.arraycopy(out, line, out, line + i * w * bpp, w * bpp);
            y += repeat;
        }
        at[0] = p;
        return out;
    }
}
