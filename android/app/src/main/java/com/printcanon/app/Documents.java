package com.printcanon.app;

import android.app.Activity;
import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Matrix;
import android.graphics.Paint;
import android.graphics.pdf.PdfDocument;
import android.os.Bundle;
import android.os.CancellationSignal;
import android.os.ParcelFileDescriptor;
import android.print.PageRange;
import android.print.PrintAttributes;
import android.print.PrintDocumentAdapter;
import android.print.PrintDocumentInfo;
import android.print.PrintManager;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** ملفات جاهزة لنافذة الطباعة في أندرويد. */
class Documents {
    private static final Pattern LINK = Pattern.compile("(?i)\\bhttps?://[^\\s<>\"«»]+");

    /** أول رابط في النص المشترك («عنوان الصفحة https://...»)، أو null. */
    static String link(String s) {
        Matcher m = LINK.matcher(s == null ? "" : s);
        return m.find() ? m.group().replaceAll("[.,،;؛:!]+$", "") : null;
    }

    static void print(Activity a, final byte[] pdf, String name) {
        final String title = PrintClient.fileName(name);
        ((PrintManager) a.getSystemService(Context.PRINT_SERVICE)).print(title, new PrintDocumentAdapter() {
            @Override
            public void onLayout(PrintAttributes old, PrintAttributes now, CancellationSignal stop, LayoutResultCallback cb, Bundle extras) {
                if (stop.isCanceled()) cb.onLayoutCancelled();
                else cb.onLayoutFinished(new PrintDocumentInfo.Builder(title).setContentType(PrintDocumentInfo.CONTENT_TYPE_DOCUMENT)
                        .setPageCount(PrintDocumentInfo.PAGE_COUNT_UNKNOWN).build(), false);
            }

            @Override
            public void onWrite(PageRange[] pages, ParcelFileDescriptor to, CancellationSignal stop, WriteResultCallback cb) {
                try (OutputStream out = new FileOutputStream(to.getFileDescriptor())) {
                    out.write(pdf);
                    cb.onWriteFinished(new PageRange[]{PageRange.ALL_PAGES});
                } catch (IOException e) {
                    cb.onWriteFailed(null);
                }
            }
        }, new PrintAttributes.Builder().setMediaSize(PrintAttributes.MediaSize.ISO_A4).build());
    }

    /** كل صورة في صفحة A4، بهامش 5 مم، والعريضة في صفحة عرضية. */
    static byte[] fromImages(List<byte[]> images) throws IOException {
        PdfDocument doc = new PdfDocument();
        try {
            for (byte[] d : images) {
                BitmapFactory.Options o = new BitmapFactory.Options();
                o.inJustDecodeBounds = true;
                BitmapFactory.decodeByteArray(d, 0, d.length, o);
                if (o.outWidth <= 0) throw new IOException("image");
                o.inJustDecodeBounds = false;
                o.inSampleSize = 1;
                while (Math.max(o.outWidth, o.outHeight) / o.inSampleSize > 5000) o.inSampleSize *= 2; // A4 بدقة 300 = 3508
                Bitmap b = BitmapFactory.decodeByteArray(d, 0, d.length, o);
                if (b == null) throw new IOException("image");
                int turn = rotation(d);
                if (turn != 0) {
                    Matrix m = new Matrix();
                    m.postRotate(turn);
                    b = Bitmap.createBitmap(b, 0, 0, b.getWidth(), b.getHeight(), m, true);
                }
                boolean wide = b.getWidth() > b.getHeight();
                int w = wide ? 842 : 595, h = wide ? 595 : 842;
                PdfDocument.Page p = doc.startPage(new PdfDocument.PageInfo.Builder(w, h, 1).create());
                float s = Math.min((w - 28f) / b.getWidth(), (h - 28f) / b.getHeight());
                Matrix m = new Matrix();
                m.setScale(s, s);
                m.postTranslate((w - b.getWidth() * s) / 2, (h - b.getHeight() * s) / 2);
                p.getCanvas().drawBitmap(b, m, new Paint(Paint.FILTER_BITMAP_FLAG));
                doc.finishPage(p);
                b.recycle();
            }
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            doc.writeTo(out);
            return out.toByteArray();
        } finally {
            doc.close();
        }
    }

    /** اتجاه صور الكاميرا (EXIF). */
    private static int rotation(byte[] d) {
        if (android.os.Build.VERSION.SDK_INT < 24) return 0;
        try {
            int o = new android.media.ExifInterface(new ByteArrayInputStream(d)).getAttributeInt("Orientation", 1);
            return o == 3 ? 180 : o == 6 ? 90 : o == 8 ? 270 : 0;
        } catch (Exception e) {
            return 0;
        }
    }
}
