package com.printcanon.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertTrue;

import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.pdf.PdfDocument;

import androidx.test.core.app.ApplicationProvider;
import androidx.test.ext.junit.runners.AndroidJUnit4;

import org.junit.Test;
import org.junit.runner.RunWith;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.ByteBuffer;

/** رسم PDF على هاتف حقيقي ثم إرساله إلى طابعة وهمية، وفحص نقاط الورقة التي وصلت. */
@RunWith(AndroidJUnit4.class)
public class DirectPrintTest {
    private final Context c = ApplicationProvider.getApplicationContext();

    /** مربع أحمر أعلى اليسار وأزرق أسفل اليمين. */
    private File pdf(int w, int h) throws IOException {
        PdfDocument d = new PdfDocument();
        PdfDocument.Page p = d.startPage(new PdfDocument.PageInfo.Builder(w, h, 1).create());
        Canvas k = p.getCanvas();
        Paint a = new Paint();
        a.setColor(Color.RED);
        k.drawRect(0, 0, 100, 100, a);
        a.setColor(Color.BLUE);
        k.drawRect(w - 100, h - 100, w, h, a);
        d.finishPage(p);
        File f = File.createTempFile("test", ".pdf", c.getCacheDir());
        try (FileOutputStream o = new FileOutputStream(f)) {
            d.writeTo(o);
        }
        d.close();
        return f;
    }

    private void check(int pw, int ph, int redX, int redY, int blueX, int blueY) throws IOException {
        FakePrinter f = new FakePrinter();
        Ipp.Printer p = f.client();
        p.load();
        File file = pdf(pw, ph);
        Direct.print(c, p, file, p.paper(210, 297), true, 2, "test");
        file.delete();
        byte[] j = f.job;
        assertEquals("UNIRAST", new String(j, 0, 7, "UTF-8"));
        assertEquals(2, ByteBuffer.wrap(j).getInt(8));
        int[] at = {12};
        for (int copy = 0; copy < 2; copy++) {
            int w = ByteBuffer.wrap(j).getInt(at[0] + 12), h = ByteBuffer.wrap(j).getInt(at[0] + 16);
            assertEquals(2480, w);
            assertEquals(3508, h);
            at[0] += 32;
            byte[] img = FakePrinter.decode(j, at, w, h, 3);
            assertEquals(0xFF0000, at(img, w, redX, redY));
            assertEquals(0x0000FF, at(img, w, blueX, blueY));
            assertEquals(0xFFFFFF, at(img, w, w / 2, h / 2)); // لا ورقة سوداء ولا فارغة
        }
        assertEquals(j.length, at[0]);
        for (String s : c.getCacheDir().list()) assertTrue(s, !s.endsWith(".ras"));
    }

    private static int at(byte[] d, int w, int x, int y) {
        int i = (y * w + x) * 3;
        return (d[i] & 255) << 16 | (d[i + 1] & 255) << 8 | d[i + 2] & 255;
    }

    @Test
    public void portrait() throws IOException {
        check(595, 842, 150, 150, 2330, 3350);
    }

    @Test
    public void landscapeIsTurned() throws IOException {
        check(842, 595, 2330, 150, 150, 3350);
    }
}
