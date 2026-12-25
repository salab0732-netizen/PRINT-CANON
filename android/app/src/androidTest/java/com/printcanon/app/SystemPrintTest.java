package com.printcanon.app;

import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

import android.content.Context;
import android.content.Intent;
import android.print.PrintAttributes;
import android.print.PrintManager;
import android.util.Log;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import androidx.test.core.app.ActivityScenario;
import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;
import androidx.test.uiautomator.By;
import androidx.test.uiautomator.BySelector;
import androidx.test.uiautomator.UiDevice;
import androidx.test.uiautomator.UiObject2;
import androidx.test.uiautomator.Until;

import org.json.JSONObject;
import org.junit.Test;
import org.junit.runner.RunWith;

import java.io.ByteArrayOutputStream;

/** يضغط «طباعة» كما يفعل Chrome، ويختار الطابعة من نافذة أندرويد، ويتأكد أن الملف وصل إلى برنامج الكمبيوتر. */
@RunWith(AndroidJUnit4.class)
public class SystemPrintTest {
    private static final String PC = "http://10.0.2.2:8765";
    private static final String SPOOLER = "com.android.printspooler:id/";
    private final UiDevice device = UiDevice.getInstance(InstrumentationRegistry.getInstrumentation());

    private UiObject2 find(BySelector s, int ms) throws Exception {
        UiObject2 o = device.wait(Until.findObject(s), ms);
        if (o == null) {
            ByteArrayOutputStream b = new ByteArrayOutputStream();
            device.dumpWindowHierarchy(b);
            for (String l : b.toString("UTF-8").split("(?=<node)"))
                if (!l.contains("text=\"\"") || !l.contains("resource-id=\"\"")) Log.e("E2E", l.length() > 300 ? l.substring(0, 300) : l);
        }
        assertNotNull("not on screen: " + s, o);
        return o;
    }

    private static void savePc(Context c) throws Exception {
        String id = new JSONObject(Computers.get(PC + "/id", 5000, 4096)).getString("id");
        Computers all = new Computers();
        Computers.Pc pc = new Computers.Pc();
        pc.id = id;
        pc.name = "Bureau";
        pc.pin = "1234";
        pc.ips.add("10.0.2.2");
        pc.printers.add(new Computers.Printer("HP Color 400", "Ma couleur"));
        all.list.add(pc);
        c.getSharedPreferences("cfg", Context.MODE_PRIVATE).edit().putString("pcs", all.json()).commit();
    }

    @Test
    public void printsFromAndroidDialog() throws Exception {
        Context c = InstrumentationRegistry.getInstrumentation().getTargetContext();
        savePc(c);

        ActivityScenario.launch(new Intent(c, MainActivity.class)).onActivity(a -> {
            WebView w = new WebView(a);
            w.setWebViewClient(new WebViewClient() {
                @Override
                public void onPageFinished(WebView v, String url) {
                    ((PrintManager) a.getSystemService(Context.PRINT_SERVICE)).print("DzExams",
                            v.createPrintDocumentAdapter("DzExams"),
                            new PrintAttributes.Builder().setMediaSize(PrintAttributes.MediaSize.ISO_A4).build());
                }
            });
            a.setTitle("e2e");
            w.setTag("keep");
            a.getWindow().getDecorView().setTag(w);
            w.loadDataWithBaseURL(null, "<h1>إختبار الفصل الثالث</h1>", "text/html", "utf-8", null);
        });

        find(By.res(SPOOLER + "destination_spinner"), 30000).click();
        UiObject2 mine = device.wait(Until.findObject(By.text(java.util.regex.Pattern.compile("Ma couleur|HP Color 400"))), 8000);
        if (mine == null) {
            find(By.textStartsWith("All printers"), 3000).click();
            mine = find(By.text(java.util.regex.Pattern.compile("Ma couleur|HP Color 400")), 15000);
        }
        mine.click();
        find(By.res(SPOOLER + "print_button").enabled(true), 30000).click();
        UiObject2 ok = device.wait(Until.findObject(By.res("android:id/button1")), 4000); // تأكيد أول استعمال
        if (ok != null) ok.click();

        String got = "";
        for (int i = 0; i < 40 && got.isEmpty(); i++) {
            Thread.sleep(1000);
            got = Computers.get(PC + "/last", 5000, 4096);
        }
        Log.i("E2E", "SERVER GOT " + got);
        assertTrue(got, got.contains("HP Color 400") && got.contains("DzExams"));
    }

    /** المتصفح الداخلي: الصفحة تعرض ملف PDF، و«معاينة» تسلّمه إلى صفحة الطباعة من الذاكرة. */
    @Test
    public void sitePdfGoesToPreview() throws Exception {
        Context c = InstrumentationRegistry.getInstrumentation().getTargetContext();
        for (String page : new String[]{"/exam", "/exam-download"}) {
            SiteActivity.file = null;
            c.startActivity(new Intent(c, SiteActivity.class).putExtra("url", PC + page).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            if (!page.equals("/exam")) find(By.text("DOWNLOAD"), 60000).click(); // والأولى تُفتح وحدها
            for (int i = 0; i < 120 && SiteActivity.file == null; i++) Thread.sleep(500);
            assertNotNull(page, SiteActivity.file);
            assertTrue(SiteActivity.fileName, SiteActivity.fileName.endsWith(".pdf"));
            Log.i("E2E", "SITE " + page + " " + SiteActivity.fileName + " " + SiteActivity.file.length);
        }
    }

    /** «معاينة» تأخذ الملف المفتوح في عارض الموقع كاملًا، لا صورة الصفحة. */
    @Test
    public void previewTakesDocumentFromViewer() throws Exception {
        for (int k = 0; k < 6; k++) openViewer();
    }

    private void openViewer() throws Exception {
        Context c = InstrumentationRegistry.getInstrumentation().getTargetContext();
        SiteActivity.file = null;
        c.startActivity(new Intent(c, SiteActivity.class).putExtra("url", PC + "/exam-viewer").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        find(By.textContains("READY"), 90000);
        find(By.text(java.util.regex.Pattern.compile("(?i)معاينة|Aperçu")), 5000).click();
        for (int i = 0; i < 60 && SiteActivity.file == null; i++) Thread.sleep(500);
        if (SiteActivity.file == null) find(By.text("what is on screen instead?"), 100);
        String pdf = new String(SiteActivity.file, "ISO-8859-1");
        Log.i("E2E", "VIEWER " + SiteActivity.fileName + " " + SiteActivity.file.length + " count4=" + pdf.contains("/Count 4"));
        assertTrue(pdf.contains("/Count 4"));
    }

    /** مشاركة رابط موقع يرفض البرامج: يفتح المتصفح الداخلي، ثم تظهر المعاينة في صفحة الطباعة دون أي ضغط. */
    @Test
    public void sharedLinkShowsPreviewByItself() throws Exception {
        Context c = InstrumentationRegistry.getInstrumentation().getTargetContext();
        savePc(c);
        c.startActivity(new Intent(c, MainActivity.class).setAction(Intent.ACTION_SEND).setType("text/plain")
                .putExtra(Intent.EXTRA_TEXT, "http://10.0.2.2:8765/exam").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        String got = "";
        for (int i = 0; i < 90 && !got.contains("pdf"); i++) {
            Thread.sleep(1000);
            got = Computers.get(PC + "/previewed", 5000, 4096);
        }
        Log.i("E2E", "PREVIEWED " + got);
        assertTrue(got, got.contains(".pdf"));
    }

    /** يبحث في النص ولو كان على سطرين، بخلاف By.textContains. */
    private static BySelector has(String s) {
        return By.text(java.util.regex.Pattern.compile(".*" + java.util.regex.Pattern.quote(s) + ".*", java.util.regex.Pattern.DOTALL));
    }

    /** «طابعاتي»: الوهمية مخفية، والحالة صحيحة، والمفضلة تنتقل إلى الأعلى وتبقى محفوظة. */
    @Test
    public void printerListIsTidy() throws Exception {
        Context c = InstrumentationRegistry.getInstrumentation().getTargetContext();
        savePc(c);
        android.content.SharedPreferences prefs = c.getSharedPreferences("cfg", Context.MODE_PRIVATE);
        Computers all = Computers.parse(prefs.getString("pcs", ""));
        Computers.Pc home = new Computers.Pc();
        home.id = "home";
        home.host = "DESKTOP-GD07CS9";
        home.ips.add("10.0.2.77");
        for (String n : new String[]{"OneNote (Desktop)", "Microsoft Print to PDF", "Fax", "Canon LBP6030/6040/6018L"})
            home.printers.add(new Computers.Printer(n, ""));
        all.list.add(home);
        prefs.edit().putString("pcs", all.json()).remove("showAll").commit();

        c.startActivity(new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK));
        find(By.text(java.util.regex.Pattern.compile("(?i)طابعاتي|Imprimantes")), 30000).click();
        find(has("🟢"), 15000);
        find(has("⚪"), 15000);
        assertTrue(!device.hasObject(has("OneNote")));
        device.executeShellCommand("screencap -p /data/local/tmp/list1.png");

        find(By.text("🖨 Canon LBP6030/6040/6018L"), 5000).getParent()
                .findObject(By.desc(java.util.regex.Pattern.compile("إضافة إلى المفضلة|Ajouter aux favorites"))).click();
        find(has("★ "), 5000);
        find(By.checkable(true), 5000).click();
        find(has("OneNote"), 5000);
        device.executeShellCommand("screencap -p /data/local/tmp/list2.png");
        assertTrue(Computers.parse(prefs.getString("pcs", "")).byId("home").favs.contains("Canon LBP6030/6040/6018L"));
        prefs.edit().remove("showAll").commit();
        device.pressBack();
    }
}
