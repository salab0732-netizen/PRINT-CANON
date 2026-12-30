package com.printcanon.app;

import static org.junit.Assert.assertArrayEquals;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import org.junit.Test;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.Collections;
import java.util.Random;

/** الطباعة المباشرة من الهاتف، بلا أي ورقة. */
public class IppTest {
    private static Ipp.Body bytes(final byte[] b) {
        return new Ipp.Body() {
            @Override
            public long size() {
                return b.length;
            }

            @Override
            public void writeTo(OutputStream out) throws IOException {
                out.write(b);
            }
        };
    }

    private static void send(FakePrinter f, byte[] data) throws IOException {
        Ipp.Printer p = f.client();
        p.ready();
        p.submit(bytes(data), p.format(true), p.paper(210, 297), true, "درس", 3000);
    }

    @Test
    public void readsCapabilities() throws IOException {
        FakePrinter f = new FakePrinter();
        Ipp.Printer p = f.client();
        p.load();
        assertEquals("Canon G3020 series", p.model);
        assertEquals("urn:uuid:1234", p.uid);
        assertTrue(p.color());
        assertEquals("iso_a4_210x297mm", p.paper(210.0, 297.0).key);
        assertEquals("na_letter_8.5x11in", p.paper(215.9, 279.4).key);
        assertNull(p.paper(297, 420));
        assertEquals(3, p.papers().size());
        assertEquals(3.4, p.margin("left"), 0.001);
        assertEquals("image/urf", p.format(true).mime);
        assertEquals(300, p.format(true).dpi);
        assertEquals(3, p.format(true).bpp);
        assertEquals(1, p.format(false).bpp);
        f.format = "image/pwg-raster";
        p.load();
        assertEquals("image/pwg-raster", p.format(true).mime);
        assertEquals(300, p.format(true).dpi);
        assertEquals(1, p.format(false).bpp);
    }

    @Test
    public void sendsTheWholeJobOnce() throws IOException {
        FakePrinter f = new FakePrinter();
        byte[] data = new byte[700000];
        new Random(1).nextBytes(data);
        send(f, data);
        assertArrayEquals(data, f.job);
        assertEquals("image/urf", f.jobRequest.text("document-format"));
        assertEquals("iso_a4_210x297mm", f.jobRequest.text("media"));
        assertEquals("color", f.jobRequest.text("print-color-mode"));
        assertEquals("درس", f.jobRequest.text("job-name"));
        assertEquals(1, Collections.frequency(f.ops, Ipp.PRINT_JOB));
    }

    @Test
    public void explainsFailures() throws IOException {
        FakePrinter f = new FakePrinter();
        f.state = 5;
        f.reasons = "media-empty-error";
        expect(f, "papier");
        assertFalse(f.ops.contains(Ipp.PRINT_JOB)); // لا يُرسل شيء إلى طابعة متوقفة
        f.state = 3;
        f.answer = 0x040A;
        expect(f, "0x40a");
        f.answer = 0x0507;
        expect(f, "occupée");
        f.answer = 0;
        f.jobState = 8;
        expect(f, "aborted-by-system");
    }

    private static void expect(FakePrinter f, String part) throws IOException {
        try {
            send(f, new byte[10]);
        } catch (Ipp.UserError e) {
            assertTrue(e.fr, e.fr.contains(part));
            return;
        }
        fail(part);
    }

    @Test
    public void rasterIsExact() throws IOException {
        Random r = new Random(2);
        for (int bpp : new int[]{1, 3}) {
            int w = 517, h = 700;
            byte[] img = new byte[w * h * bpp];
            java.util.Arrays.fill(img, (byte) 255);
            for (int i = 0; i < 4000; i++) img[r.nextInt(img.length / 2)] = (byte) r.nextInt(256);
            ByteArrayOutputStream o = new ByteArrayOutputStream();
            Ipp.rows(o, img, w, h, bpp);
            int[] at = {0};
            assertArrayEquals(img, FakePrinter.decode(o.toByteArray(), at, w, h, bpp));
            assertEquals(o.size(), at[0]);
        }
    }

    private static void corner(float[] m, float px, float py, double x, double y) {
        assertEquals(x, m[0] * px + m[1] * py + m[4], 1.5);
        assertEquals(y, m[2] * px + m[3] * py + m[5], 1.5);
    }

    @Test
    public void placesPages() {
        int w = 2480, h = 3508; // A4
        float[] m = Direct.place(595, 842, w, h, 300, 5, 5, 5, 5);
        corner(m, 0, 0, 0, 0);
        corner(m, 595, 842, w, h);
        m = Direct.place(842, 595, w, h, 300, 5, 5, 5, 5); // عرضية: تُدار ولا تُقص
        corner(m, 0, 0, w, 0);
        corner(m, 842, 595, 0, h);
        m = Direct.place(300, 300, w, h, 300, 5, 5, 5, 5); // مقاس آخر: داخل الهوامش وفي الوسط
        corner(m, 0, 0, 59, (h - (w - 118)) / 2.0);
        corner(m, 300, 300, w - 59, (h + (w - 118)) / 2.0);
    }

    @Test
    public void readsMdns() throws IOException {
        ByteArrayOutputStream o = new ByteArrayOutputStream();
        o.write(new byte[]{0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 2});
        byte[] svc = "\4_ipp\4_tcp\5local\0".getBytes("UTF-8"), name = "\5Canon\4_ipp\4_tcp\5local\0".getBytes("UTF-8");
        rr(o, svc, 12, name);
        rr(o, name, 33, ("\0\0\0\0\2\170" + "\1p\5local\0").getBytes("UTF-8")); // 632
        rr(o, name, 16, "\14rp=ipp/print".getBytes("UTF-8"));
        assertEquals(Collections.singletonList("632/ipp/print"), Ipp.parseMdns(o.toByteArray(), o.size()));
        assertTrue(Ipp.parseMdns(new byte[]{1, 2, 3}, 3).isEmpty());
        assertTrue(Ipp.parseMdns(Ipp.mdnsQuery(), Ipp.mdnsQuery().length).isEmpty());
    }

    private static void rr(ByteArrayOutputStream o, byte[] name, int kind, byte[] d) throws IOException {
        o.write(name);
        o.write(new byte[]{0, (byte) kind, 0, 1, 0, 0, 0, 120, 0, (byte) d.length});
        o.write(d);
    }

    @Test
    public void findsTheSharedLink() {
        assertEquals("https://a.com/x.pdf?y=1", Documents.link("درس جميل https://a.com/x.pdf?y=1."));
        assertEquals("HTTP://A.com", Documents.link("HTTP://A.com"));
        assertNull(Documents.link("نص بلا رابط"));
    }
}
