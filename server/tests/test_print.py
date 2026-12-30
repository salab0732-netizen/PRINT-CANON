"""اختبارات لا تحتاج طابعة ولا ترسل أي ورقة. التشغيل: python -m pytest server/tests"""
import io
import os
import sys
import tempfile

import pytest

_tmp = tempfile.mkdtemp(prefix="pc_test_")
os.environ["APPDATA"] = _tmp  # لا نلمس إعدادات البرنامج المثبّت
tempfile.tempdir = _tmp
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as srv  # noqa: E402
import layout  # noqa: E402
from layout import UserError, parse_options, parse_pages, plan  # noqa: E402

PW, PH = 8.27, 11.69
GEO = srv.A4


def opts(**kw):
    return parse_options({k: str(v) for k, v in kw.items()})


def pdf(pages=3, size=(595, 842)):
    import pymupdf

    d = pymupdf.open()
    for i in range(pages):
        d.new_page(width=size[0], height=size[1]).insert_text((72, 100), f"page {i + 1}", fontsize=40)
    return d.tobytes()


# ------------------------------------------------ الصفحات
@pytest.mark.parametrize("spec,want", [
    ("", [0, 1, 2, 3, 4]), ("1-3,5", [0, 1, 2, 4]), ("٢،٤", [1, 3]), ("4-", [3, 4]), ("-2", [0, 1]),
    ("3-10", [2, 3, 4]), ("3-1", [2, 1, 0]), (" 2 - 3 ", [1, 2]), ("1-999999999", [0, 1, 2, 3, 4]),
    ("10-4", [4, 3]),
])
def test_pages(spec, want):
    assert parse_pages(spec, 5) == want


@pytest.mark.parametrize("spec", ["10", "0", "abc", "1-x", "-", "7-9", "9-7", ",", "1--3"])
def test_bad_range_never_prints_everything(spec):
    with pytest.raises(UserError):
        parse_pages(spec, 5)


def test_parity_without_match():
    with pytest.raises(UserError):
        layout.select_pages(1, opts(parity="even"))


# ------------------------------------------------ التخطيط
def test_fit_and_auto_landscape():
    s = plan([(PW, PH), (PH, PW)], GEO, opts())
    assert [x.rotated for x in s] == [False, True]
    for sh in s:
        lw, lh = (GEO.ph, GEO.pw) if sh.rotated else (GEO.pw, GEO.ph)
        b = sh.placements[0].box
        assert b[0] >= -1e-6 and b[1] >= -1e-6 and b[2] <= lw + 1e-6 and b[3] <= lh + 1e-6


def test_actual_shrink_custom():
    small, big = (4, 4), (20, 20)
    assert plan([small], GEO, opts(scale="actual"))[0].placements[0].scale == 1
    assert plan([small], GEO, opts(scale="shrink"))[0].placements[0].scale == 1
    assert plan([big], GEO, opts(scale="shrink"))[0].placements[0].scale < 0.5
    assert plan([small], GEO, opts(scale="custom", percent=50))[0].placements[0].scale == 0.5


@pytest.mark.parametrize("n,sheets", [(2, 4), (4, 2), (6, 2), (9, 1), (16, 1)])
def test_multiple(n, sheets):
    s = plan([(PW, PH)] * 7, GEO, opts(nup=n))  # بلا mode كما يرسل التطبيق القديم
    assert len(s) == sheets
    assert [p.page for x in s for p in x.placements] == list(range(7))


def test_rtl_mirrors_columns():
    a = plan([(PW, PH)] * 2, GEO, opts(nup=2))[0].placements
    b = plan([(PW, PH)] * 2, GEO, opts(nup=2, rtl=1))[0].placements
    assert a[0].box[0] < a[1].box[0] and b[0].box[0] > b[1].box[0]


def test_booklet():
    assert layout.booklet_order(range(8)) == [[7, 0], [1, 6], [5, 2], [3, 4]]
    assert layout.booklet_order(range(5), "front") == [[None, 0], [None, 2]]
    assert layout.booklet_order(range(5), "back") == [[1, None], [3, 4]]
    n = [len(plan([(PW, PH)] * 1, GEO, opts(mode="booklet", side=s))) for s in ("both", "front", "back")]
    assert n == [2, 1, 1]


def test_poster_covers_page():
    s = plan([(PW, PH)], GEO, opts(mode="poster", poster=200))
    assert 4 <= len(s) <= 9
    seen = 0
    for sh in s:
        px, _ = layout.crop(sh.placements[0], (1000, 1400))
        seen += (px[2] - px[0]) * (px[3] - px[1])
    assert seen >= 1000 * 1400  # التداخل يزيد ولا ينقص
    with pytest.raises(UserError):
        plan([(PW, PH)], GEO, opts(mode="poster", poster=1000, margin=40))


# ------------------------------------------------ أسماء ويندوز
def test_names_keep_zero_and_x():
    assert srv.clean_name("Envelope #10\0\0") == "Envelope #10"
    assert srv.clean_name("A0\0") == "A0"
    assert srv.clean_name("8x10\0junk") == "8x10"


def test_matching_paper():
    papers = [{"id": 9, "w": 210, "h": 297}, {"id": 11, "w": 148.5, "h": 210}]
    assert srv.matching_paper(papers, (PH, PW)) == 9
    assert srv.matching_paper(papers, (5.83, 8.27)) == 11
    assert srv.matching_paper(papers, (3, 3)) == 0


# ------------------------------------------------ الملفات
def test_tiff_all_pages(tmp_path):
    from PIL import Image

    p = tmp_path / "x.tiff"
    f = [Image.new("RGB", (200, 300), c) for c in ("red", "green", "blue")]
    f[0].save(p, save_all=True, append_images=f[1:], dpi=(100, 100))
    s = srv.Source(str(p), ".tiff")
    assert len(s.sizes) == 3 and s.sizes[0] == pytest.approx((2, 3))
    assert [s.page(i, 100).getpixel((9, 9)) for i in range(3)] == [(255, 0, 0), (0, 128, 0), (0, 0, 255)]
    s.close()


def test_transparent_png_is_white(tmp_path):
    from PIL import Image

    p = tmp_path / "x.png"
    Image.new("RGBA", (50, 50), (0, 0, 0, 0)).save(p)
    s = srv.Source(str(p), ".png")
    assert s.page(0, 96).getpixel((5, 5)) == (255, 255, 255)
    s.close()


def test_comments_hidden_but_form_kept(tmp_path):
    import pymupdf

    d = pymupdf.open()
    pg = d.new_page()
    pg.draw_rect((0, 0, 1, 1))
    pg.add_rect_annot((50, 50, 150, 150)).update(fill_color=(1, 0, 0))
    w = pymupdf.Widget()
    w.field_name, w.field_type, w.rect = "a", pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.Rect(300, 300, 500, 340)
    w.fill_color, w.field_value = (0, 0, 1), "x"
    pg.add_widget(w)
    p = tmp_path / "a.pdf"
    d.save(p)
    for show, red in ((True, True), (False, False)):
        s = srv.Source(str(p), ".pdf", show)
        img = s.page(0, 72)
        assert (img.getpixel((100, 100)) == (255, 0, 0)) == red
        assert img.getpixel((480, 335)) == (0, 0, 255)
        s.close()


# ------------------------------------------------ الخادم
PRINTER = "T"


@pytest.fixture
def web(monkeypatch):
    jobs = []
    monkeypatch.setattr(srv, "list_printers", lambda: ([PRINTER], PRINTER))
    monkeypatch.setattr(srv, "windows_printers", lambda: ([PRINTER], PRINTER))
    monkeypatch.setattr(srv, "read_pin", lambda: "1234")
    monkeypatch.setattr(srv, "IS_WINDOWS", True)
    monkeypatch.setattr(srv, "device_caps", lambda p: {"papers": [], "bins": [], "duplex": False, "color": False})

    def job(src, printer, o, title=""):
        n = len(plan(src.sizes, GEO, o)) * o["copies"]
        jobs.append((title, n))
        return n
    monkeypatch.setattr(srv, "print_job", job)
    srv._bad_pins.clear()
    c = srv.app.test_client()
    c.jobs = jobs
    return c


G, COPY1 = "Canon G3020 series", "Canon G3020 series (Copie 1)"


@pytest.mark.parametrize("state,shown", [
    ({G: (True, "USB001"), COPY1: (False, "USB002")}, {G: G}),
    ({G: (False, "USB001"), COPY1: (True, "USB002")}, {G: COPY1}),  # أُعيد وصلها على منفذ آخر
    ({G: (True, "USB001"), COPY1: (True, "WSD-1")}, {G: G}),
    ({G: (True, "WSD-1"), COPY1: (True, "USB001")}, {G: COPY1}),  # ثُبّتت بالواي فاي أولًا ثم وُصلت بالكابل
    ({G: (True, "192.168.1.5"), COPY1: (True, "USB001")}, {G: COPY1}),
    # ما رآه المستخدم: USB ببرنامج ويندوز العام، والنسخة الثانية ببرنامج Canon على عنوان شبكة
    ({G: (True, "USB002", "Microsoft IPP Class Driver"), COPY1: (True, "IP_192.168.115.1", "Canon G3020 series")},
     {G: G, COPY1: COPY1}),
    ({G: (True, "USB002", "Canon G3020 series"), COPY1: (True, "IP_192.168.115.1", "Canon G3020 series")}, {G: G}),
    ({G: (False, ""), COPY1: (False, "")}, {G: G}),
    ({G: (True, "USB001"), COPY1: (True, "USB002")}, {G: G, COPY1: COPY1}),  # طابعتان حقيقيتان
])
def test_added_again_printer_is_shown_once(monkeypatch, state, shown):
    monkeypatch.setattr(srv, "queue_state", state.get)
    assert srv.printer_queues([COPY1, G]) == shown


def test_virtual_printers_never_listed(monkeypatch):
    real = ["Canon LBP6030/6040/6018L", "Brother FAX-2840"]
    virtual = ["OneNote (Desktop)", "OneNote (version de bureau) – Protégé", "OneNote for Windows 10",
               "Microsoft Print to PDF", "Generic / Text Only", "Fax", "Fax (Copie 1)"]
    monkeypatch.setattr(srv, "windows_printers", lambda: (virtual + real, "Fax"))
    monkeypatch.setattr(srv.wifi, "items", {})
    assert srv.list_printers() == (real, real[0])


def test_print_goes_to_connected_copy(monkeypatch):
    used = []
    monkeypatch.setattr(srv, "windows_printers", lambda: ([G, COPY1], G))
    monkeypatch.setattr(srv, "queue_state", {G: (False, "USB001"), COPY1: (True, "USB002")}.get)
    monkeypatch.setattr(srv.wifi, "items", {})
    for sent in (G, COPY1, ""):
        with srv.app.test_request_context(method="POST", data={"printer": sent}):
            used.append(srv.pick_printer())
    assert used == [COPY1] * 3
    with srv.app.test_request_context(method="POST", data={"printer": "Fax"}), pytest.raises(UserError):
        srv.pick_printer()


def up(data, name="a.pdf", **kw):
    return dict({"pin": "1234", "file": (io.BytesIO(data), name)}, **kw)


def test_upload_then_print(web):
    r = web.post("/upload", data=up(pdf())).get_json()
    assert r["ok"] and r["total"] == 3
    r = web.post("/print", data={"pin": "1234", "token": r["token"], "pages": "2", "copies": "2"}).get_json()
    assert r["ok"] and web.jobs == [("a.pdf", 2)]


def test_old_app_direct_upload_leaves_no_file(web):
    before = set(os.listdir(srv.TMP_DIR))
    assert web.post("/print", data=up(pdf(), nup="2")).get_json()["ok"]
    assert web.jobs == [("a.pdf", 2)] and set(os.listdir(srv.TMP_DIR)) == before


def test_bad_range_message_in_both_languages(web):
    for lang, word in (("fr", "Pages introuvables"), ("ar", "غير موجودة")):
        r = web.post("/print", data=up(pdf(5), pages="10", lang=lang))
        assert r.status_code == 400 and word in r.get_json()["message"]
    assert web.jobs == []


def test_pin_lockout(web):
    for _ in range(5):
        assert web.post("/print", data=up(pdf(), pin="0")).status_code == 403
    assert web.post("/print", data=up(pdf())).status_code == 429  # حتى الرمز الصحيح ينتظر
    assert web.jobs == []


def test_empty_pin_is_refused_but_not_counted(web):
    for _ in range(7):
        assert web.post("/print", data=up(pdf(), pin="")).status_code == 403
    assert web.post("/print", data=up(pdf())).status_code == 200


def test_other_site_blocked(web):
    assert web.post("/print", data=up(pdf()), headers={"Origin": "https://evil.example"}).status_code == 403
    assert web.post("/print", data=up(pdf()), headers={"Origin": "http://localhost"}).status_code == 200


def test_qr_page_hides_pin_from_others(web):
    assert web.get("/qr", headers={"Host": "evil.example"}).status_code == 403
    assert web.get("/qr", environ_base={"REMOTE_ADDR": "192.168.1.9"}).status_code == 403
    assert "1234" in web.get("/qr", headers={"Host": "127.0.0.1:8765"}).get_data(as_text=True)


def test_broken_and_unknown_files(web):
    assert web.post("/upload", data=up(b"garbage")).status_code == 400
    assert web.post("/upload", data=up(b"x", "a.exe")).status_code == 400
    assert web.post("/preview", data={"pin": "1234", "token": "nope"}).status_code == 410


def test_pin_created_once(monkeypatch):
    monkeypatch.setattr(srv, "HERE", _tmp)
    monkeypatch.setattr(srv, "DATA_DIR", os.path.join(_tmp, "cfg"))
    assert srv.ensure_pin() is True
    pin = srv.read_pin()
    assert len(pin) == 6 and pin.isdigit() and srv.ensure_pin() is False and srv.read_pin() == pin
    with open(os.path.join(_tmp, "cfg", "pin.txt"), "w") as f:
        f.write("off")
    assert srv.read_pin() == "" and srv.ensure_pin() is False


# ------------------------------------------------ طباعة حقيقية إلى ملف PDF عبر ويندوز
@pytest.mark.skipif(not srv.IS_WINDOWS or "Microsoft Print to PDF" not in srv.windows_printers()[0],
                    reason="يحتاج Microsoft Print to PDF")
@pytest.mark.parametrize("kw,pages", [
    ({}, 3), ({"copies": 2, "collate": 0, "pages": "1-2"}, 4), ({"nup": 2, "mode": "multiple"}, 2),
    ({"mode": "booklet"}, 2), ({"mode": "poster", "pages": "1", "poster": 150}, None),
    ({"color": "gray", "toner": 1}, 3),
])
def test_real_windows_print(tmp_path, kw, pages):
    import time

    import pymupdf

    p, out = tmp_path / "a.pdf", tmp_path / "out.pdf"
    p.write_bytes(pdf())
    src = srv.Source(str(p), ".pdf")
    printer = "Microsoft Print to PDF"
    o = srv.prepare(src, printer, opts(paper=9, **kw))
    n = srv.print_job(src, printer, o, title="فاتورة رقم 1.pdf", output=str(out))
    src.close()
    assert pages is None or n == pages
    for _ in range(100):
        try:
            with pymupdf.open(out) as d:
                assert len(d) == n
                pix = d[0].get_pixmap(dpi=30)
                assert min(pix.samples) < 200 or pix.samples.count(b"\xff") < len(pix.samples)
            return
        except (pymupdf.FileDataError, pymupdf.FileNotFoundError, pymupdf.EmptyFileError):
            time.sleep(0.2)
    pytest.fail("لم يُكتب ملف PDF")


# ------------------------------------------------ النصوص والروابط
def test_link_detection_and_text_encoding():
    import webpdf as w

    assert w.is_link(" https://example.com/a?b=1 ") and not w.is_link("انظر https://example.com")
    assert not w.is_link("file:///c:/x") and not w.is_link("--flag")
    assert w.decode("سلام".encode("utf-8-sig")) == w.decode("سلام".encode("utf-16")) == "سلام"


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8765/qr", "http://localhost/", "http://192.168.1.1/", "http://100.64.0.1/", "http://[::1]/",
    "http://2130706433/", "file:///c:/windows/win.ini", "http://user:pw@example.com/", "http://a:99999/",
])
def test_local_links_refused(url):
    import webpdf as w

    with pytest.raises(UserError):
        w.check_link(url)


@pytest.mark.skipif(not srv.IS_WINDOWS, reason="يحتاج Edge")
def test_real_text_to_pdf(web):
    text = "\n".join(f"{i} هذه فقرة عربية طويلة للتجربة <b> & français." for i in range(120))
    for data in ({"pin": "1234", "text": text}, up(text.encode(), "a.txt")):
        r = web.post("/upload", data=data).get_json()
        assert r["ok"] and r["total"] > 1, r
    assert not [n for n in os.listdir(srv.TMP_DIR) if n.endswith((".html", ".txt"))]


def test_webp_image(web):
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (90, 60), "red").save(b, "WEBP")
    assert web.post("/upload", data=up(b.getvalue(), "a.webp")).get_json()["total"] == 1


# ------------------------------------------------ عدة أجهزة وطابعات
def test_pc_id_is_kept_and_in_qr(web, monkeypatch):
    first = web.get("/id").get_json()
    assert len(first["id"]) == 12 and first["name"]
    monkeypatch.setattr(srv, "_pc_id", "")  # كأن البرنامج أُعيد تشغيله
    assert web.get("/id").get_json() == first
    assert first["id"] in web.get("/").get_data(as_text=True)


def test_id_does_not_reveal_pin(web):
    assert "1234" not in web.get("/id").get_data(as_text=True)


def test_qr_is_scaled_not_cut(web, monkeypatch):
    monkeypatch.setattr(srv, "local_ips", lambda: ["192.168.100.104", "192.168.156.101"])
    page = web.get("/qr", headers={"Host": "127.0.0.1:8765"}).get_data(as_text=True)
    svg = page[page.index("<svg"):page.index(">", page.index("<svg"))]
    assert "viewBox=" in svg and "width=" not in svg and "height=" not in svg


# ------------------------------------------------ Pinterest
def test_find_pin():
    import pins

    assert pins.find_pin("Take a look! 📌\nhttps://pin.it/4AbCd") == "https://pin.it/4AbCd"
    assert pins.find_pin("https://fr.pinterest.com/pin/123/") and pins.find_pin("https://www.pinterest.co.uk/pin/1/")
    for t in ("انظر https://example.com", "https://pinterest.com.evil.example/pin/1", "https://evilpin.it/x",
              "https://pin.it/a https://pin.it/b", "https://pinterest.evil.com/x", "نص عادي"):
        assert pins.find_pin(t) is None, t


@pytest.mark.parametrize("original_ok", [True, False])
def test_pinterest_share_prints_the_image(web, monkeypatch, original_ok):
    import pins
    from PIL import Image

    b = io.BytesIO()
    Image.new("RGB", (600, 900), "white").save(b, "JPEG")
    seen = []

    def fake(url, limit):
        seen.append(url)
        if url == "https://pin.it/x":
            return "https://www.pinterest.com/pin/1/", b""
        if "/pin/1/" in url:
            return None, b'<meta content="https://i.pinimg.com/736x/a/b.jpg" data-app="true" property="og:image"/>'
        if "originals" in url and not original_ok:
            raise OSError("HTTP 403")
        return None, b.getvalue()
    monkeypatch.setattr(pins, "_open", fake)
    r = web.post("/upload", data={"pin": "1234", "text": "Take a look! 📌\nhttps://pin.it/x"}).get_json()
    assert r["ok"] and r["total"] == 1, r
    assert seen[-1] == f"https://i.pinimg.com/{'originals' if original_ok else '736x'}/a/b.jpg"


def test_pinterest_failure_is_explained(web, monkeypatch):
    import pins

    for step in ((None, b"<html>login</html>"), ("http://192.168.1.1/", b"")):
        monkeypatch.setattr(pins, "_open", lambda url, limit, step=step: step)
        r = web.post("/upload", data={"pin": "1234", "text": "https://pin.it/x"}).get_json()
        assert not r["ok"] and "Pinterest" in r["message"]


@pytest.mark.skipif(not os.environ.get("LIVE_WEB"), reason="يحتاج الإنترنت")
def test_live_pinterest():
    import pins
    from PIL import Image

    data, ext = pins.download("https://www.pinterest.com/pin/524387950386303800/")
    print("LIVE", ext, len(data), Image.open(io.BytesIO(data)).size)


# ------------------------------------------------ التحديث التلقائي
class _Download(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


def _fake_release(monkeypatch, tmp_path, data, digest=None):
    import hashlib
    import urllib.request

    exe = tmp_path / "كانون للطباعة" / "WiFiPrint.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"old")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: _Download(data))
    monkeypatch.setattr(srv, "_update", {
        "tag": "v9.0.0", "url": f"https://github.com/{srv.REPO}/releases/download/v9.0.0/WiFiPrint.exe",
        "digest": digest or "sha256:" + hashlib.sha256(data).hexdigest()})
    return exe


def test_update_refuses_altered_file(monkeypatch, tmp_path):
    exe = _fake_release(monkeypatch, tmp_path, b"MZ" * 100, "sha256:" + "0" * 64)
    with pytest.raises(RuntimeError):
        srv.download_update()
    assert os.listdir(exe.parent) == ["WiFiPrint.exe"] and exe.read_bytes() == b"old"
    srv._update["digest"] = None
    with pytest.raises(RuntimeError):
        srv.download_update()


def test_update_waits_for_printing(web, monkeypatch):
    import time

    web.get("/")
    assert not srv.is_idle()
    monkeypatch.setattr(srv, "_last_request", time.monotonic() - srv.IDLE - 1)
    monkeypatch.setattr(srv, "_docs", {})
    assert srv.is_idle()
    web.get("/id")  # بحث الهاتف عن الكمبيوتر ليس طباعة
    assert srv.is_idle()
    monkeypatch.setattr(srv, "_docs", {"a": {"busy": 1}})
    assert not srv.is_idle()


def test_auto_update_switch():
    os.makedirs(srv.DATA_DIR, exist_ok=True)
    assert srv.auto_update_on()
    srv.set_auto_update(False)
    assert not srv.auto_update_on()
    srv.set_auto_update(True)
    assert srv.auto_update_on()


@pytest.mark.skipif(not srv.IS_WINDOWS, reason="يحتاج ويندوز")
def test_real_replace_on_windows(monkeypatch, tmp_path):
    """يستبدل برنامجًا وهو يعمل، في مجلد اسمه عربي."""
    import shutil
    import subprocess

    with open(r"C:\Windows\System32\hostname.exe", "rb") as f:
        data = f.read()
    exe = _fake_release(monkeypatch, tmp_path, data)
    shutil.copy(r"C:\Windows\System32\ping.exe", exe)
    running = subprocess.Popen([str(exe), "127.0.0.1", "-n", "30"], stdout=subprocess.DEVNULL)
    try:
        srv.install_update(srv.download_update())
        assert running.poll() is None and exe.read_bytes() == data
        assert srv.tried_update() == "v9.0.0"
    finally:
        running.kill()
        running.wait()
    srv.after_update_cleanup()
    assert os.listdir(exe.parent) == ["WiFiPrint.exe"]


def test_failed_replace_restores_program(monkeypatch, tmp_path):
    import subprocess

    exe = _fake_release(monkeypatch, tmp_path, b"MZnew")

    def broken(*a, **k):
        raise OSError("blocked")
    monkeypatch.setattr(subprocess, "Popen", broken)
    with pytest.raises(OSError):
        srv.install_update(srv.download_update())
    assert exe.read_bytes() == b"old"


# ------------------------------------------------ روابط الملفات المباشرة
def _reply(monkeypatch, *replies):
    import weblink

    left = list(replies)

    def fake(url, limit, want=None):
        nxt, status, headers, data = left.pop(0)
        ctype = headers.get("Content-Type", "")
        return nxt, status, headers, data if nxt is None and want(status, ctype) else b""
    monkeypatch.setattr(weblink, "request", fake)


def test_link_to_pdf_file_is_downloaded(web, monkeypatch):
    import fitz

    d = fitz.open()
    d.new_page()
    d.new_page()
    _reply(monkeypatch, ("https://example.com/f/a.pdf", 302, {}, b""),
           (None, 200, {"Content-Type": "application/pdf"}, d.tobytes()))
    r = web.post("/upload", data={"pin": "1234", "text": "https://example.com/x"}).get_json()
    assert r["ok"] and r["total"] == 2, r


def test_blocked_site_is_explained_quickly(web, monkeypatch):
    _reply(monkeypatch, (None, 403, {"cf-mitigated": "challenge", "Content-Type": "text/html"}, b"x"))
    r = web.post("/upload", data={"pin": "1234", "text": "https://example.com/x"}).get_json()
    assert not r["ok"] and "Chrome" in r["message"] and r["code"] == 424


def test_normal_page_goes_to_edge(web, monkeypatch):
    import weblink

    for h in ({"Content-Type": "text/html"}, {"Content-Type": "image/svg+xml"}):
        _reply(monkeypatch, (None, 200, h, b"<html>"))
        assert weblink.direct_file("https://example.com/") is None


@pytest.mark.skipif(not os.environ.get("LIVE_WEB"), reason="يحتاج الإنترنت")
def test_live_exam_site():
    import weblink

    data, ext, name = weblink.direct_file("https://www.dzexams.pro/data/26006/26006.pdf")
    print("LIVE", ext, len(data), name)
    assert ext == ".pdf"
    try:
        print("LIVE page", weblink.direct_file("https://www.dzexams.com/ar/2ap/mathematiques/e3"))
    except UserError as e:
        print("LIVE blocked", ascii(e.args))
    assert weblink.direct_file("https://fr.wikipedia.org/wiki/Biskra") is None


def test_exam_page_uses_its_embedded_pdf(web, monkeypatch):
    import fitz
    import weblink

    base = "https://eddirasa.com/x/"
    page = '<a href="/other.pdf">x</a><iframe src="/v/viewer.html?file=https%3A%2F%2Feddirasa.com%2Fu%2F%D8%A7%D8%AE%D8%AA%D8%A8%D8%A7%D8%B1%201.pdf#zoom=1"></iframe>'
    assert weblink.embedded_pdf(page, base) == "https://eddirasa.com/u/اختبار 1.pdf"
    assert weblink.embedded_pdf('<a href="a.pdf">1</a>', base) is None
    assert weblink.embedded_pdf('<embed src="a.pdf">', base) == base + "a.pdf"
    d = fitz.open()
    d.new_page()
    _reply(monkeypatch, (None, 200, {"Content-Type": "text/html; charset=UTF-8"}, page.encode()),
           (None, 200, {"Content-Type": "application/pdf"}, d.tobytes()))
    r = web.post("/upload", data={"pin": "1234", "text": base}).get_json()
    assert r["ok"] and r["total"] == 1, r


@pytest.mark.skipif(not os.environ.get("LIVE_WEB"), reason="يحتاج الإنترنت")
def test_live_embedded_exam():
    import time
    import weblink

    t = time.time()
    try:
        got = weblink.direct_file(LIVE_EXAM)
    except UserError as e:
        assert e.code == 424
        print("LIVE exam: the site refused this machine")
        return
    print("LIVE exam", got and (got[1], len(got[0]), ascii(got[2])), round(time.time() - t, 1), "s")
    assert got[1] == ".pdf"


LIVE_EXAM = ("https://eddirasa.com/%D8%A5%D8%AE%D8%AA%D8%A8%D8%A7%D8%B1-%D8%A7%D9%84%D9%81%D8%B5%D9%84-%D8%A7%D9%84%D8%AB%D8%A7%D9%84%D8%AB-"
             "%D9%81%D9%8A-%D8%A7%D9%84%D8%B1%D9%8A%D8%A7%D8%B6%D9%8A%D8%A7%D8%AA-%D8%A7%D9%84%D8%B3%D9%86-41/")


@pytest.mark.parametrize("status", [403, 429, 520])
def test_refused_link_opens_in_phone_browser(web, monkeypatch, status):
    _reply(monkeypatch, (None, status, {"Content-Type": "text/html"}, b"x"))
    r = web.post("/upload", data={"pin": "1234", "text": "https://example.com/x"}).get_json()
    assert r["code"] == 424


@pytest.mark.skipif(not srv.IS_WINDOWS, reason="يحتاج ويندوز")
def test_autostart_sees_task_manager_choice(monkeypatch):
    import winreg

    monkeypatch.setattr(srv, "RUN_NAME", "WiFiPrintTest")
    try:
        assert not srv.autostart_on()
        srv.set_autostart(True)
        assert srv.autostart_on()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, srv.APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "WiFiPrintTest", 0, winreg.REG_BINARY, bytes([3] + [0] * 11))
        assert srv.autostart_value() and not srv.autostart_on()
        srv.set_autostart(True)
        assert srv.autostart_on()
    finally:
        srv.set_autostart(False)
    assert not srv.autostart_on()


@pytest.mark.skipif(not srv.IS_WINDOWS, reason="يحتاج ويندوز")
def test_start_log(monkeypatch):
    os.makedirs(srv.DATA_DIR, exist_ok=True)
    monkeypatch.setattr(sys, "argv", ["x", "--startup"])
    srv.log_start()
    with open(os.path.join(srv.DATA_DIR, "start.log"), encoding="utf-8") as f:
        assert " windows boot+" in f.read()


def test_driver_abort_is_retried_then_explained():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise OSError(995, "CreateDC")
        return "dc"

    assert srv.open_driver(flaky, wait=0) == "dc" and len(calls) == 3

    def dead():
        raise OSError(995, "CreateDC")

    with pytest.raises(UserError):
        srv.open_driver(dead, wait=0)

    def other():
        calls.append(1)
        raise OSError(5, "CreateDC")

    calls.clear()
    with pytest.raises(OSError):
        srv.open_driver(other, wait=0)
    assert len(calls) == 1


def test_preview_works_when_printer_is_off(monkeypatch):
    def dead(*_a):
        raise OSError(995, "CreateDC")

    monkeypatch.setattr(srv, "IS_WINDOWS", True)
    monkeypatch.setattr(srv, "make_dc", dead)
    monkeypatch.setattr(srv, "device_caps", lambda p: {"papers": [{"id": 11, "name": "A5", "w": 148.0, "h": 210.0}]})
    src = srv.Source.__new__(srv.Source)
    src.sizes = [(5, 7)]
    from PIL import Image
    src.page = lambda i, dpi: Image.new("RGB", (500, 700), "red")
    out = srv.preview_sheet(src, "Canon G3020 series", opts(paper=11), 0)
    assert out["paper"] == "148.0 × 210.0" and out["image"].startswith("data:image/jpeg")


# ------------------------------------------------ الطباعة المباشرة عبر الواي فاي
import http.server  # noqa: E402
import struct  # noqa: E402
import threading  # noqa: E402

import ipp  # noqa: E402


def unpack(data, at, w, h, bpp):
    """يفك ضغط صفحة PWG/URF: يرجع (البكسلات، نهاية الصفحة)."""
    out = bytearray()
    while len(out) < w * h * bpp:
        rep, row = data[at] + 1, bytearray()
        at += 1
        while len(row) < w * bpp:
            n = data[at]
            at += 1
            if n < 128:
                row += data[at:at + bpp] * (n + 1)
                at += bpp
            else:
                row += data[at:at + (257 - n) * bpp]
                at += (257 - n) * bpp
        assert len(row) == w * bpp
        out += row * rep
    return bytes(out), at


@pytest.fixture
def wifi_printer(monkeypatch, tmp_path):
    """طابعة IPP وهمية تتكلم البروتوكول الحقيقي."""
    state = {"formats": ["image/urf", "image/jpeg", "image/pwg-raster"], "state": 3, "reasons": ["none"], "jobs": [], "job": 9, "status": 0}

    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            op, k = struct.unpack(">H", body[2:4])[0], ipp.KEYWORD
            a = b""
            status = 0
            if op == ipp.GET_PRINTER:
                a = b"\x04" + ipp._attr(ipp.NAME, "printer-make-and-model", "Canon G3020 series")
                a += ipp._attr(ipp.URI, "printer-uuid", "urn:uuid:1234") + ipp._attr(ipp.ENUM, "printer-state", state["state"])
                a += ipp._attr(k, "printer-state-reasons", *state["reasons"]) + ipp._attr(k, "print-color-mode-supported", "color", "monochrome")
                a += ipp._attr(ipp.MIME, "document-format-supported", *state["formats"]) + ipp._attr(k, "urf-supported", "W8", "SRGB24", "RS300-600")
                a += ipp._attr(k, "media-default", "iso_a4_210x297mm") + ipp._attr(k, "media-supported", "na_letter_8.5x11in", "custom_min_55x89mm")
                a += ipp._attr(ipp.INT, "media-left-margin-supported", 0, 340) + ipp._attr(ipp.INT, "media-top-margin-supported", 300)
                a += ipp._attr(ipp.RESOLUTION, "pwg-raster-document-resolution-supported", struct.pack(">iib", 300, 300, 3), struct.pack(">iib", 600, 600, 3))
            elif op == ipp.PRINT_JOB:
                status = state["status"]
                state["jobs"].append(body)
                a = b"\x02" + ipp._attr(ipp.INT, "job-id", 7)
            else:
                a = b"\x02" + ipp._attr(ipp.ENUM, "job-state", state["job"]) + ipp._attr(k, "job-state-reasons", "aborted-by-system")
            out = struct.pack(">BBHI", 1, 1, status, 1) + a + b"\x03"
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *_a):
            pass

    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    reg = ipp.Registry(str(tmp_path / "w.json"), lambda: [])
    monkeypatch.setattr(srv, "wifi", reg)
    reg.add(ipp.Printer("127.0.0.1", s.server_port))
    state["reg"], state["server"] = reg, s
    yield state
    s.shutdown()
    s.server_close()


DIRECT = "Canon G3020 series (Wi-Fi)"


def test_direct_print_needs_no_windows_driver(web, wifi_printer, monkeypatch):
    monkeypatch.setattr(srv, "list_printers", lambda: ([PRINTER, DIRECT], PRINTER))
    r = web.post("/upload", data=up(pdf())).get_json()
    r = web.post("/print", data={"pin": "1234", "token": r["token"], "printer": DIRECT, "pages": "1-2", "copies": "2"}).get_json()
    assert r["ok"] and r["printed"] == 4 and not web.jobs and len(wifi_printer["jobs"]) == 1
    data = wifi_printer["jobs"][0]
    at = data.index(b"RaS2") + 4
    for _ in range(4):
        w, h = struct.unpack(">II", data[at + 372:at + 380])
        assert (w, h) == (2480, 3508) and data[at:at + 9] == b"PwgRaster"
        _, at = unpack(data, at + 1796, w, h, 3)
    assert at == len(data)


def test_direct_urf_grey_pixels_are_exact(wifi_printer):
    from PIL import Image

    img = Image.effect_noise((300, 40), 90)
    img.paste(255, (0, 10, 300, 30))
    for page, head in ((ipp.urf_page, 32), (ipp.pwg_page, 1796)):
        data = b"".join(page(img, 300, 4, "iso_a4_210x297mm"))
        assert unpack(data, head, 300, 40, 1) == (img.tobytes(), len(data))
    wifi_printer["formats"] = ["image/urf"]
    p = wifi_printer["reg"].get(DIRECT)
    p.attrs(fresh=True)
    assert p.raster(False) == ("image/urf", 300, "L")
    geo = p.geometry(opts())
    assert round(geo.off_x * 25.4, 1) == 3.4 and [x["name"] for x in p.papers()] == ["A4", "Letter"]


@pytest.mark.parametrize("change", [{"job": 8}, {"status": 0x040A}, {"state": 5, "reasons": ["media-empty-error"]}])
def test_direct_failure_is_reported(web, wifi_printer, monkeypatch, change):
    monkeypatch.setattr(srv, "list_printers", lambda: ([DIRECT], DIRECT))
    wifi_printer.update(change)
    r = web.post("/print", data=up(pdf(1), printer=DIRECT)).get_json()
    assert not r["ok"] and (change.get("state") != 5 or ("ورق" in r["message"] and not wifi_printer["jobs"]))


def test_direct_printer_off(web, wifi_printer, monkeypatch):
    monkeypatch.setattr(srv, "list_printers", lambda: ([DIRECT], DIRECT))
    wifi_printer["server"].shutdown()
    wifi_printer["server"].server_close()
    p = wifi_printer["reg"].get(DIRECT)
    p._attrs = None
    assert ipp.Registry(wifi_printer["reg"].path, lambda: []).names() == [DIRECT]  # تبقى محفوظة
    t = web.post("/upload", data=up(pdf(1))).get_json()["token"]
    assert web.post("/preview", data={"pin": "1234", "token": t, "printer": DIRECT}).get_json()["ok"]
    r = web.post("/print", data={"pin": "1234", "token": t, "printer": DIRECT}).get_json()
    assert not r["ok"] and "DIRECT" in r["message"]


def test_mdns_reply():
    name = b"\x05Canon\x04_ipp\x04_tcp\x05local\0"
    svc = b"\x04_ipp\x04_tcp\x05local\0"

    def rr(n, kind, body):
        return n + struct.pack(">HHIH", kind, 1, 120, len(body)) + body

    data = struct.pack(">6H", 0, 0x8400, 0, 3, 0, 0) + rr(svc, 12, name)
    data += rr(name, 33, struct.pack(">HHH", 0, 0, 632) + b"\x01p\x05local\0") + rr(name, 16, b"\x0crp=ipp/print")
    assert ipp.parse_mdns(data) == [(632, "ipp/print")]


# ------------------------------------------------ الرسم على سياق الطابعة قطعةً قطعة
def test_bands_cover_the_box_without_gaps():
    from PIL import Image

    img = Image.new("L", (101, 1000), 0)
    img.putpixel((0, 0), 200)
    calls = []

    def blit(hdc, x, y, w, h, sw, sh, header, raw):
        calls.append((y, h, sw, sh, header, raw))
        return sh

    srv.draw_image(7, img, (10, 20, 210, 2020), blit, rows=300)
    assert [c[3] for c in calls] == [300, 300, 300, 100]
    tops = [c[0] for c in calls]
    assert tops[0] == 20 and all(a[0] + a[1] == b[0] for a, b in zip(calls, calls[1:]))
    assert calls[-1][0] + calls[-1][1] == 2020
    y, h, sw, sh, header, raw = calls[0]
    assert struct.unpack("<IiiHH", header[:16]) == (40, 101, -300, 1, 24)
    stride = (101 * 3 + 3) & ~3
    assert len(raw) == stride * 300 and raw[:4] == bytes((200, 200, 200, 0))  # الرمادي يصير 24 بت


class FakeDC:
    def __init__(self):
        self.log = []

    def GetDeviceCaps(self, i):
        return {88: 300, 90: 300, 8: 2400, 10: 3400, 110: 2480, 111: 3508, 112: 40, 113: 54}.get(i, 0)

    def __getattr__(self, name):
        return lambda *a: self.log.append(name) or 1


def test_refused_drawing_cancels_the_job(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "IS_WINDOWS", False)
    p = tmp_path / "a.pdf"
    p.write_bytes(pdf())
    src = srv.Source(str(p), ".pdf")
    dc = FakeDC()
    with pytest.raises(UserError):
        srv.print_job(src, "X", opts(paper=9), dc_factory=lambda *_: dc, blit=lambda *a: 0)
    assert "AbortDoc" in dc.log and "EndDoc" not in dc.log
    dc = FakeDC()
    n = srv.print_job(src, "X", opts(paper=9), dc_factory=lambda *_: dc, blit=lambda *a: a[6])
    src.close()
    assert n == 3 and dc.log.count("StartPage") == 3 and "EndDoc" in dc.log
