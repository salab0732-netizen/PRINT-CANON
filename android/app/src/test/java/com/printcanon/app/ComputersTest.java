package com.printcanon.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertSame;
import static org.junit.Assert.assertTrue;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;

import java.io.IOException;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.Arrays;
import java.util.Collections;

/** كمبيوتران وهميان على هذا الجهاز: المكتب والمنزل. */
public class ComputersTest {

    static class FakePc {
        final ServerSocket socket = new ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"));

        /** id = null: برنامج أقدم من 1.6. */
        FakePc(String id, String host) throws IOException {
            Thread t = new Thread(() -> {
                while (true) {
                    try (Socket s = socket.accept()) {
                        byte[] b = new byte[4096];
                        int n = s.getInputStream().read(b);
                        String req = new String(b, 0, Math.max(n, 0), "UTF-8");
                        String body = req.startsWith("GET /ping") ? "ok"
                                : req.startsWith("GET /id") && id != null ? "{\"id\":\"" + id + "\",\"name\":\"" + host + "\"}" : null;
                        String r = body == null ? "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                                : "HTTP/1.1 200 OK\r\nContent-Length: " + body.length() + "\r\nConnection: close\r\n\r\n" + body;
                        s.getOutputStream().write(r.getBytes("UTF-8"));
                    } catch (IOException e) {
                        if (socket.isClosed()) return;
                    }
                }
            });
            t.setDaemon(true);
            t.start();
        }

        String port() {
            return "" + socket.getLocalPort();
        }
    }

    FakePc officePc, homePc;
    Computers all;
    Computers.Pc office, home;

    static Computers.Pc pc(String id, String port, String... ips) {
        Computers.Pc p = new Computers.Pc();
        p.id = id;
        p.port = port;
        p.ips.addAll(Arrays.asList(ips));
        return p;
    }

    static Computers.Found findOne(Computers.Pc p) {
        return Computers.find(Collections.singletonList(p), p);
    }

    @Before
    public void start() throws IOException {
        officePc = new FakePc("aaa", "OFFICE");
        homePc = new FakePc("bbb", "HOME");
        all = new Computers();
        office = all.add(pc("aaa", officePc.port(), "127.0.0.9", "127.0.0.1"));
        home = all.add(pc("bbb", homePc.port(), "127.0.0.1"));
    }

    @After
    public void stop() throws IOException {
        officePc.socket.close();
        homePc.socket.close();
    }

    @Test
    public void prefersLastUsedThenListOrder() {
        assertSame(home, Computers.find(all.list, home).pc);
        assertSame(office, Computers.find(all.list, office).pc);
        assertSame(office, Computers.find(all.list, null).pc);
    }

    @Test
    public void usesTheOtherPcWhenLastUsedIsAway() throws IOException {
        officePc.socket.close();
        assertSame(home, Computers.find(all.list, office).pc);
        homePc.socket.close();
        assertNull(Computers.find(all.list, office));
    }

    @Test
    public void sameAddressButOtherComputerIsRefused() {
        assertNull(findOne(pc("aaa", homePc.port(), "127.0.0.1")));
    }

    @Test
    public void oldServerWithoutIdStillWorks() throws IOException {
        FakePc old = new FakePc(null, "");
        Computers.Pc p = pc("", old.port(), "127.0.0.1");
        assertEquals("", findOne(p).id);
        assertNull(findOne(pc("aaa", old.port(), "127.0.0.1")));
        old.socket.close();
    }

    @Test
    public void manualDuplicateIsMergedAndWorkingAddressComesFirst() {
        Computers.Pc manual = pc("", officePc.port(), "127.0.0.1");
        all.list.add(manual);
        assertSame(office, all.confirm(findOne(manual)));
        assertEquals(2, all.list.size());
        assertEquals("127.0.0.1", office.ips.get(0));
        assertEquals("OFFICE", office.title());
    }

    @Test
    public void scanningAgainKeepsNameAndPrinters() {
        office.name = "المكتب";
        office.printers.add(new Computers.Printer("HP", "ملوّنة"));
        assertSame(office, all.add(pc("aaa", "8765", "192.168.1.77")));
        assertEquals(2, all.list.size());
        assertEquals("المكتب", office.title());
        assertEquals("ملوّنة", office.printers.get(0).title());
        assertEquals("192.168.1.77", office.ips.get(0));
    }

    @Test
    public void hidesOnlyVirtualPrinters() {
        for (String n : new String[]{"OneNote (Desktop)", "OneNote (version de bureau) – Protégé", "OneNote for Windows 10",
                "Microsoft Print to PDF", "Microsoft Print to PDF (Copie 1)", "Generic / Text Only", "Fax"})
            assertTrue(n, new Computers.Printer(n, "").isVirtual());
        for (String n : new String[]{"Canon LBP6030/6040/6018L", "Canon G3020 series (Copie 1)", "Canon G3020 (Wi-Fi)",
                "Brother FAX-2840", "HP LaserJet Fax"})
            assertFalse(n, new Computers.Printer(n, "").isVirtual());
        office.printers.add(new Computers.Printer("Fax", "فاكس"));
        office.printers.add(new Computers.Printer("HP", ""));
        assertEquals(1, Computers.parse(all.json()).byId("aaa").printers.size());
    }

    @Test
    public void reinstalledPcIsNotAddedTwice() {
        office.host = "OFFICE";
        Computers.Pc again = pc("ccc", "8765", "127.0.0.1");
        again.host = "OFFICE";
        assertSame(office, all.add(again));
        assertEquals("ccc", office.id);
        Computers.Pc other = pc("ddd", "8765", "10.0.0.5");
        other.host = "OFFICE";
        assertSame(other, all.add(other));
    }

    @Test
    public void favouriteSurvivesSavingAndScanningAgain() {
        office.favs.add("HP");
        all.add(pc("aaa", "8765", "192.168.1.77"));
        Computers.Pc p = Computers.parse(all.json()).byId("aaa");
        assertTrue(p.favs.contains("HP"));
        assertTrue(Computers.parse("[{\"id\":\"x\"}]").byId("x").favs.isEmpty()); // محفوظ من إصدار أقدم
    }

    @Test
    public void savesAndLoads() {
        office.printers.add(new Computers.Printer("HP", ""));
        assertEquals(all.json(), Computers.parse(all.json()).json());
        assertEquals("HP", Computers.parse(all.json()).list.get(0).printers.get(0).title());
        assertTrue(Computers.parse("x").list.isEmpty());
    }
}
