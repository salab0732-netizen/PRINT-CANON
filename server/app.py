"""
WiFi Print Server — طباعة من الهاتف عبر الواي فاي إلى طابعة موصولة بالكمبيوتر (Windows)
شغّله على الكمبيوتر، ثم افتح العنوان الظاهر من متصفح الهاتف.
"""
import base64
import hashlib
import io
import os
import re
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid

from urllib.parse import urlencode, urlsplit

from flask import Flask, jsonify, render_template, render_template_string, request

import ipp
import pins
import weblink
import webpdf
from layout import MM, Geometry, UserError, crop, parse_options, plan, rotate_box

PORT = int(os.environ.get("WIFIPRINT_PORT", 8765))  # المتغيّر للاختبار فقط
REPO = "salab0732-netizen/PRINT-CANON"
MAX_MB = 50
ALLOWED = {".pdf", ".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".tif", ".tiff", ".doc", ".docx", ".txt"}
PREFERRED_PRINTER_HINT = "6030"  # يختار طابعة Canon LBP6030 تلقائيًا

INTERACTIVE = sys.stdout is not None  # False عند التشغيل المخفي (pythonw)
if sys.stdout is None:  # التشغيل المخفي (pythonw)
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

IS_WINDOWS = sys.platform.startswith("win")
if getattr(sys, "frozen", False):  # عند التشغيل كملف exe
    HERE = os.path.dirname(sys.executable)
    RES = VERSION_DIR = sys._MEIPASS
else:
    HERE = RES = os.path.dirname(os.path.abspath(__file__))
    VERSION_DIR = os.path.dirname(HERE)
with open(os.path.join(VERSION_DIR, "VERSION"), encoding="utf-8") as _f:
    APP_VERSION = _f.read().strip()  # المصدر الوحيد لرقم الإصدار

DATA_DIR = os.path.join(os.environ.get("APPDATA", HERE), "WiFiPrint")  # الإعدادات و pin.txt
TMP_DIR = os.path.join(tempfile.gettempdir(), "wifi_print")
os.makedirs(TMP_DIR, exist_ok=True)

app = Flask(__name__, template_folder=os.path.join(RES, "templates"))
app.config["MAX_CONTENT_LENGTH"] = MAX_MB * 1024 * 1024

if IS_WINDOWS:
    import win32print  # pip install pywin32


# ---------------------------------------------------------------- رمز PIN
PIN_OFF = ("off", "none")  # يكتبها المستخدم في pin.txt لإلغاء الرمز عمدًا
PIN_TRIES, PIN_WINDOW = 5, 300  # خمس محاولات خاطئة ثم انتظار خمس دقائق
_memory_pin = ""
_bad_pins = {}  # العنوان -> أوقات المحاولات الخاطئة
_pin_lock = threading.Lock()


def _pin_file():
    for folder in (HERE, DATA_DIR):
        try:
            with open(os.path.join(folder, "pin.txt"), encoding="utf-8-sig") as f:
                pin = f.read().strip()
            if pin:
                return pin
        except (OSError, UnicodeDecodeError):
            continue
    return ""


def ensure_pin():
    """ينشئ رمزًا عشوائيًا إن لم يوجد. يرجع True إذا أُنشئ رمز جديد."""
    global _memory_pin
    if _pin_file():
        return False
    pin = f"{secrets.randbelow(10**6):06d}"
    _memory_pin = pin  # يبقى الخادم محميًا حتى لو تعذّرت الكتابة
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(os.path.join(DATA_DIR, "pin.txt"), "w", encoding="utf-8") as f:
            f.write(pin)
    except OSError:
        pass
    return True


_pc_id = ""


def pc_id():
    """معرّف ثابت لهذا الكمبيوتر: عنوانا المكتب والمنزل قد يتطابقان، فيميّز التطبيق بينهما بهذا المعرّف."""
    global _pc_id
    with _pin_lock:
        if _pc_id:
            return _pc_id
        path = os.path.join(DATA_DIR, "id.txt")
        try:
            with open(path, encoding="utf-8") as f:
                saved = f.read().strip()
        except (OSError, UnicodeDecodeError):
            saved = ""
        if len(saved) == 12 and all(c in "0123456789abcdef" for c in saved):
            _pc_id = saved
            return _pc_id
        _pc_id = secrets.token_hex(6)
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(_pc_id)
        except OSError:
            pass
        return _pc_id


def read_pin():
    pin = _pin_file() or _memory_pin
    return "" if pin.lower() in PIN_OFF else pin


def check_pin():
    pin = read_pin()
    if not pin:
        return
    ip, now = request.remote_addr, time.monotonic()
    with _pin_lock:
        recent = [t for t in _bad_pins.get(ip, []) if now - t < PIN_WINDOW]
        if len(recent) >= PIN_TRIES:
            raise UserError("محاولات خاطئة كثيرة. انتظر خمس دقائق",
                            "Trop d'essais incorrects. Attendez cinq minutes", 429)
        given = request.form.get("pin", "").strip()
        if secrets.compare_digest(given.encode(), pin.encode()):
            _bad_pins.pop(ip, None)
            return
        if given:  # الحقل الفارغ ليس محاولة تخمين
            _bad_pins[ip] = recent + [now]
    raise UserError("رمز PIN غير صحيح", "Code PIN incorrect", 403)


_last_request = time.monotonic()


@app.before_request
def note_activity():
    global _last_request
    if request.path not in ("/ping", "/id"):
        _last_request = time.monotonic()


@app.before_request
def same_origin_only():
    """يمنع مواقع الإنترنت المفتوحة في متصفح على الشبكة من إرسال أوامر طباعة."""
    origin = request.headers.get("Origin")
    if request.method == "POST" and origin and urlsplit(origin).netloc != request.host:
        raise UserError("طلب من موقع آخر مرفوض", "Requête d'un autre site refusée", 403)


def lang():
    return "fr" if request.values.get("lang") == "fr" else "ar"


@app.errorhandler(UserError)
def user_error(e):
    return jsonify(ok=False, message=e.text(lang()), code=e.code), e.code


@app.errorhandler(413)
def too_large(_e):  # لا نقرأ النموذج هنا لأنه تجاوز الحد
    return jsonify(ok=False, code=413, message=f"الملف أكبر من {MAX_MB} MB — Fichier trop volumineux"), 413


# ---------------------------------------------------------------- الطابعات
wifi = ipp.Registry(os.path.join(DATA_DIR, "wifi_printers.json"), lambda: local_ips())


def list_printers():
    """طابعات ويندوز ثم طابعات الواي فاي المباشرة."""
    names, default = windows_printers()
    shown = list(printer_queues(names, default))
    direct = [n for n in wifi.names() if n not in shown]
    if default not in shown:
        default = base_name(default) if base_name(default) in shown else (shown + direct + [""])[0]
    return shown + direct, default


# طابعات لا تُخرج ورقة، ولا تظهر أبدًا. المطابقة ضيقة كي لا تختفي طابعة حقيقية مثل Brother FAX-2840
VIRTUAL = re.compile(r"(.*\bOneNote\b.*|Microsoft Print to PDF|Microsoft XPS Document Writer|Fax|Generic / Text Only|Adobe PDF"
                     r"|Foxit .*PDF.*Printer|CutePDF Writer|PDFCreator|doPDF.*|PDF24.*)( \([^()]*\))?", re.I)
COPY = re.compile(r"( \((copie|copy|نسخة) ?\d*\))+$", re.I)


def base_name(name):
    """Canon G3020 series (Copie 1) -> Canon G3020 series"""
    return COPY.sub("", name)


def queue_state(name):
    """(متصلة الآن، المنفذ، برنامج التشغيل) كما يراها ويندوز."""
    try:
        handle = win32print.OpenPrinter(name)
        try:
            info = win32print.GetPrinter(handle, 2)
        finally:
            win32print.ClosePrinter(handle)
    except Exception:  # noqa: BLE001
        return False, "", ""
    off = info["Attributes"] & 0x400 or info["Status"] & (0x80 | 0x1000)  # WORK_OFFLINE، OFFLINE، NOT_AVAILABLE
    return not off, info["pPortName"] or "", info.get("pDriverName") or ""


def printer_queues(names, default=""):
    """{الاسم الظاهر: الاسم في ويندوز}. يضيف ويندوز «(Copie 1)» حين تُضاف طابعة موجودة: تظهر مرة واحدة، ويُطبع على النسخة المتصلة."""
    groups, out = {}, {}
    for n in names:
        if not VIRTUAL.fullmatch(n.strip()):
            groups.setdefault(base_name(n), []).append(n)
    for base, same in groups.items():
        if len(same) == 1:
            out[base] = same[0]
            continue
        state = {n: queue_state(n) for n in same}
        drivers = {state[n][2] for n in same if len(state[n]) > 2 and state[n][2]}
        if len(drivers) > 1:  # مثل USB ببرنامج Microsoft IPP Class Driver ونسخة الشبكة ببرنامج Canon: طابعتان مختلفتان فعلًا
            out.update((n, n) for n in same)
            continue
        live = [n for n in same if state[n][0]]
        usb = {state[n][1]: n for n in reversed(live) if state[n][1].upper().startswith("USB")}
        if len(usb) > 1:  # موصولتان معًا على منفذين: طابعتان حقيقيتان من النوع نفسه
            out.update((n, n) for n in same if n in usb.values())
            continue
        cable = [n for n in live if state[n][1].upper().startswith("USB")]
        if len(cable) == 1:  # الكابل أوثق: ويندوز يرى نسخة الشبكة (WSD/IP) متصلة حتى وواي فاي الطابعة مطفأ
            out[base] = cable[0]
            continue
        pool = live or same
        out[base] = next((n for n in (default, base) if n in pool), pool[0])
    return out


def real_queue(name):
    """اسم ويندوز الفعلي للطابعة الظاهرة."""
    if wifi.get(name):
        return name
    return printer_queues(*windows_printers()).get(name, name)


def windows_printers():
    if not IS_WINDOWS:
        return ["Canon LBP6030/6040/6018L (تجريبي)"], "Canon LBP6030/6040/6018L (تجريبي)"
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    names = [p[2] for p in win32print.EnumPrinters(flags)]
    try:
        default = win32print.GetDefaultPrinter() if names else ""
    except Exception:  # noqa: BLE001 — لا توجد طابعة افتراضية
        default = names[0] if names else ""
    for n in names:
        if PREFERRED_PRINTER_HINT in n:
            default = n
            break
    return names, default


def pick_printer():
    printers, default = list_printers()
    printer = request.form.get("printer") or default
    if printer not in printers:
        printer = base_name(printer)  # اسم محفوظ في الهاتف من إصدار أقدم
    if printer not in printers:
        raise UserError("الطابعة غير موجودة", "Imprimante introuvable")
    return real_queue(printer)


def clean_name(n):
    """أسماء ويندوز تنتهي بمحرف فارغ، وما بعده ليس من الاسم."""
    return str(n).split("\0")[0].strip()


def device_caps(printer):
    out = {"papers": [], "bins": [], "duplex": True, "color": True}
    if wifi.get(printer):
        try:
            return wifi.get(printer).caps()
        except (ipp.Offline, OSError):  # مطفأة الآن: الأحجام المعتادة، والخطأ يظهر عند الطباعة
            return dict(out, papers=[{"id": 9, "name": "A4", "w": 210.0, "h": 297.0}], duplex=False)
    if not IS_WINDOWS:
        out["papers"] = [{"id": 9, "name": "A4", "w": 210.0, "h": 297.0}]
        return out
    try:
        handle = win32print.OpenPrinter(printer)
        try:
            port = win32print.GetPrinter(handle, 2)["pPortName"]
        finally:
            win32print.ClosePrinter(handle)
    except Exception:  # noqa: BLE001
        return out

    def dc(cap):
        try:
            return win32print.DeviceCapabilities(printer, port, cap)
        except Exception:  # noqa: BLE001
            return []

    seen = set()
    ids, names, sizes = dc(2) or [], dc(16) or [], dc(3) or []  # DC_PAPERS, DC_PAPERNAMES, DC_PAPERSIZE
    for k, (i, n) in enumerate(zip(ids, names)):
        n = clean_name(n)
        if n and n not in seen:
            seen.add(n)
            size = sizes[k] if k < len(sizes) else {"x": 0, "y": 0}
            out["papers"].append({"id": int(i), "name": n, "w": size["x"] / 10, "h": size["y"] / 10})
    out["bins"] = [{"id": int(i), "name": clean_name(n)} for i, n in zip(dc(6) or [], dc(12) or [])]
    out["duplex"] = dc(7) == 1  # DC_DUPLEX
    out["color"] = dc(32) == 1  # DC_COLORDEVICE
    return out


def matching_paper(papers, size):
    """رقم ورق الطابعة المطابق لمقاس الصفحة (بالبوصة) بفارق 3 مم، أو 0."""
    w, h = sorted((size[0] * MM, size[1] * MM))
    for p in papers:
        pw, ph = sorted((p["w"], p["h"]))
        if abs(pw - w) <= 3 and abs(ph - h) <= 3:
            return p["id"]
    return 0


# ---------------------------------------------------------------- الطباعة
DM_ORIENTATION, DM_PAPERSIZE, DM_DEFAULTSOURCE, DM_PRINTQUALITY = 0x1, 0x2, 0x200, 0x400
DM_COLOR, DM_DUPLEX = 0x800, 0x1000
RENDER_DPI = {"draft": 150, "normal": 200, "high": 300}
DM_QUALITY = {"draft": -1, "normal": -3, "high": -4}  # DMRES_DRAFT / MEDIUM / HIGH
MAX_PIXELS = 40_000_000
RENDER_LOCK = threading.Lock()  # PyMuPDF لا يدعم عدة خيوط في الوقت نفسه


class Source:
    """مصدر الصفحات: PDF أو صورة (وتُطبع كل صفحات TIFF)."""

    def __init__(self, path, ext, annots=True):
        from PIL import Image

        self.kind = "pdf" if ext == ".pdf" else "img"
        self.annots = annots
        self._cache = None
        if self.kind == "pdf":
            import pymupdf

            with RENDER_LOCK:
                self.doc = pymupdf.open(path)
                if self.doc.needs_pass:
                    self.doc.close()
                    raise UserError("الملف محمي بكلمة سر", "Le document est protégé par un mot de passe")
                self.sizes = [(max(1, p.rect.width) / 72, max(1, p.rect.height) / 72) for p in self.doc]
        else:
            self.doc = Image.open(path)
            frames = getattr(self.doc, "n_frames", 1) if ext in (".tif", ".tiff") else 1
            self.sizes = [self._frame_size(i) for i in range(frames)]
        if not self.sizes:
            self.close()
            raise UserError("الملف فارغ", "Le document est vide")

    def _frame_size(self, i):
        if i or getattr(self.doc, "n_frames", 1) > 1:
            self.doc.seek(i)
        dpi = self.doc.info.get("dpi") or (96, 96)
        dx, dy = (float(d) if d and float(d) >= 30 else 96.0 for d in dpi[:2])
        w, h = self.doc.width / dx, self.doc.height / dy
        return (h, w) if self.doc.getexif().get(0x0112) in (5, 6, 7, 8) else (w, h)

    def page(self, i, dpi):
        """صورة الصفحة i بدقة dpi (بالنسبة لمقاسها الأصلي)."""
        from PIL import Image, ImageOps

        w, h = self.sizes[i]
        dpi = max(20, min(dpi, (MAX_PIXELS / (w * h)) ** 0.5))
        key = (i, round(dpi))
        if self._cache and self._cache[0] == key:  # أوراق الملصق المتتالية من الصفحة نفسها
            return self._cache[1]
        if self.kind == "pdf":
            with RENDER_LOCK:
                p = self.doc[i]
                if not self.annots:  # التعليقات فقط؛ حقول النماذج المعبأة تبقى
                    for a in list(p.annots() or []):
                        p.delete_annot(a)
                pix = p.get_pixmap(dpi=round(dpi), alpha=False)
                img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        else:
            if getattr(self.doc, "n_frames", 1) > 1:
                self.doc.seek(i)
            img = ImageOps.exif_transpose(self.doc)
            if img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info:  # الشفاف أبيض لا أسود
                img = img.convert("RGBA")
                white = Image.new("RGBA", img.size, "white")
                img = Image.alpha_composite(white, img)
            img = img.convert("RGB")
            limit = (max(1, round(w * dpi)), max(1, round(h * dpi)))
            if img.width > limit[0]:
                img = img.resize(limit, Image.LANCZOS)
        self._cache = (key, img)
        return img

    def close(self):
        if self.kind == "pdf":
            with RENDER_LOCK:
                self.doc.close()
        else:
            self.doc.close()


def make_dc(printer, opts):
    """يُنشئ سياق الطباعة مع إعدادات الطابعة (ورق، وجهين، لون، جودة...)."""
    import win32gui
    import win32ui

    handle = win32print.OpenPrinter(printer)
    try:
        dm = win32print.GetPrinter(handle, 2).get("pDevMode")
        if dm is not None:
            set_devmode(dm, opts)
            merge_devmode(handle, printer, dm)
    finally:
        win32print.ClosePrinter(handle)
    if dm is None:
        dc = win32ui.CreateDC()
        dc.CreatePrinterDC(printer)
        return dc
    return win32ui.CreateDCFromHandle(open_driver(lambda: win32gui.CreateDC("WINSPOOL", printer, dm)))


DM_IN_BUFFER, DM_OUT_BUFFER = 8, 2


def merge_devmode(handle, printer, dm):
    """يسلّم التغييرات لبرنامج التشغيل ليدمجها في إعداداته الخاصة، كما تفعل نافذة الطباعة في Word.
    بعض برامج التشغيل (Canon IJ للطابعات النافثة للحبر) تحفظ الورق والجودة في جزء خاص لا تراه الحقول العامة."""
    try:
        win32print.DocumentProperties(0, handle, printer, dm, dm, DM_IN_BUFFER | DM_OUT_BUFFER)
    except Exception as e:  # noqa: BLE001 — نطبع بالإعدادات كما هي
        print_log(f"DocumentProperties: {e}")


def set_devmode(dm, opts):
    if opts["paper"]:
        dm.PaperSize = opts["paper"]
        dm.Fields |= DM_PAPERSIZE
    dm.Orientation = 1  # الاتجاه يحسبه layout، فتبقى ورقة الطابعة عمودية دائمًا
    dm.Fields |= DM_ORIENTATION
    dm.Color = 2 if opts["color"] else 1
    dm.Fields |= DM_COLOR
    dm.Duplex = {0: 1, 1: 2, 2: 3}[opts["duplex"]]  # 2: الحافة الطويلة، 3: القصيرة
    dm.Fields |= DM_DUPLEX
    dm.PrintQuality = DM_QUALITY[opts["quality"]]
    dm.Fields |= DM_PRINTQUALITY
    if opts["tray"]:
        dm.DefaultSource = opts["tray"]
        dm.Fields |= DM_DEFAULTSOURCE


ABORTED = 995  # ERROR_OPERATION_ABORTED: انقطع اتصال برنامج التشغيل بالطابعة


def open_driver(create, tries=3, wait=1.0):
    """يعيد المحاولة عند انقطاع اتصال برنامج التشغيل. آمن: لم يُرسل شيء للطابعة بعد."""
    for left in range(tries - 1, -1, -1):
        try:
            return create()
        except Exception as e:  # noqa: BLE001
            if not e.args or e.args[0] != ABORTED:
                raise
            if not left:
                raise UserError("الطابعة لا تستجيب. تأكد أنها مشغّلة ومتصلة بالكمبيوتر ثم أعد المحاولة",
                                "L'imprimante ne répond pas. Vérifiez qu'elle est allumée et reliée au PC, puis réessayez",
                                503) from e
            time.sleep(wait)


def geometry(dc):
    cap = dc.GetDeviceCaps
    dx, dy = cap(88), cap(90)  # LOGPIXELSX/Y
    pw, ph = cap(8) / dx, cap(10) / dy  # HORZRES/VERTRES
    return Geometry(pw, ph, (cap(110) or cap(8)) / dx, (cap(111) or cap(10)) / dy, cap(112) / dx, cap(113) / dy)


def tiles(src, sheet, geo, opts, dpi):
    """يرسم صفحات الورقة: يعطي (صورة، مستطيل بالبوصة على ورقة الطابعة)."""
    from PIL import Image, ImageDraw

    for pl in sheet.placements:
        img = src.page(pl.page, dpi * pl.scale)
        part = crop(pl, img.size)
        if part is None:
            continue
        px, box = part
        img = img.crop(px)
        if not opts["color"]:
            img = img.convert("L")
        if opts["toner"]:  # تفتيح حقيقي للألوان، لا يعتمد على برنامج تشغيل الطابعة
            img = img.point(lambda v: 255 - int((255 - v) * 0.6))
        if pl.border:
            grey = 160 if img.mode == "L" else (160, 160, 160)
            ImageDraw.Draw(img).rectangle((0, 0, img.width - 1, img.height - 1), outline=grey)
        if sheet.rotated:
            img = img.transpose(Image.Transpose.ROTATE_90)
            box = rotate_box(box, geo)
        yield img, box


def prepare(src, printer, opts):
    """يضبط الخيارات المرتبطة بالطابعة: الورق المطابق للصفحة والوجهان للكتيّب."""
    opts = dict(opts)
    caps = device_caps(printer)
    if opts["autopaper"] and not opts["paper"]:
        opts["paper"] = matching_paper(caps["papers"], src.sizes[0])
    if opts["mode"] == "booklet":
        opts["duplex"] = 2 if opts["side"] == "both" and caps["duplex"] else 0
    return opts


BAND_ROWS = 256  # أسطر كل قطعة: صورة الصفحة كاملة دفعة واحدة تفوق ذاكرة بعض برامج التشغيل فتخرج الورقة بيضاء أو ناقصة
SRCCOPY, RC_STRETCHDIB = 0x00CC0020, 0x2000


class DrawError(Exception):
    pass


def dib_bands(img, rows=BAND_ROWS):
    """صورة -> قطع أفقية جاهزة لـ StretchDIBits: (y0، y1، BITMAPINFOHEADER، البكسلات BGR من الأعلى للأسفل).
    دائمًا 24 بت: الرمادي 8 بت بلوحة ألوان لا تفهمه كل برامج التشغيل، والأبيض والأسود يحدده إعداد اللون."""
    import struct

    img = img.convert("RGB")
    w, stride = img.width, (img.width * 3 + 3) & ~3
    for y0 in range(0, img.height, rows):
        y1 = min(img.height, y0 + rows)
        raw = img.crop((0, y0, w, y1)).tobytes("raw", "BGR", stride, 1)
        header = struct.pack("<IiiHHIIiiII", 40, w, -(y1 - y0), 1, 24, 0, len(raw), 0, 0, 0, 0)
        yield y0, y1, header, raw


def stretch_dib(hdc, x, y, w, h, src_w, src_h, header, raw):
    import ctypes
    from ctypes import wintypes

    f = ctypes.windll.gdi32.StretchDIBits
    f.argtypes = [wintypes.HDC] + [ctypes.c_int] * 8 + [ctypes.c_char_p, ctypes.c_char_p, wintypes.UINT, wintypes.DWORD]
    f.restype = ctypes.c_int
    return f(hdc, x, y, w, h, 0, 0, src_w, src_h, raw, header, 0, SRCCOPY)


def draw_image(hdc, img, box, blit=stretch_dib, rows=BAND_ROWS):
    """يرسم الصورة في المستطيل box (بنقاط الطابعة) قطعة بعد قطعة، بلا فراغ بين القطع، ويتحقق من كل قطعة."""
    x0, y0, x1, y1 = box
    h = img.height
    for top, bottom, header, raw in dib_bands(img, rows):
        d0, d1 = y0 + round((y1 - y0) * top / h), y0 + round((y1 - y0) * bottom / h)
        if d1 <= d0:
            continue
        r = blit(hdc, x0, d0, x1 - x0, d1 - d0, img.width, bottom - top, header, raw)
        if r in (0, -1):  # 0 أو GDI_ERROR: رفض برنامج التشغيل رسم القطعة
            raise DrawError(f"StretchDIBits={r} band {top}-{bottom}/{h}")


def driver_info(printer, dc):
    """للسجل: برنامج التشغيل والمنفذ وهل يقبل الصور المكبّرة."""
    try:
        handle = win32print.OpenPrinter(printer)
        try:
            info = win32print.GetPrinter(handle, 2)
        finally:
            win32print.ClosePrinter(handle)
        drv, port = info.get("pDriverName", ""), info.get("pPortName", "")
    except Exception:  # noqa: BLE001
        drv = port = "?"
    try:
        caps = dc.GetDeviceCaps(38)  # RASTERCAPS
        res = f"{dc.GetDeviceCaps(88)}dpi stretchdib={bool(caps & RC_STRETCHDIB)}"
    except Exception:  # noqa: BLE001
        res = "?"
    return f"driver={drv} port={port} {res}"


def print_log(text):
    """سجل الطباعة (آخر 200 سطر) في مجلد الإعدادات: print.log"""
    path = os.path.join(DATA_DIR, "print.log")
    lines = []
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()[-199:]
    except (OSError, UnicodeDecodeError):
        pass
    lines.append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}")
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


def print_job(src, printer, opts, title="Print Canon", dc_factory=make_dc, output=None, blit=stretch_dib):
    dc = dc_factory(printer, opts)
    n_pages = 0
    try:
        geo = geometry(dc)
        dx, dy = dc.GetDeviceCaps(88), dc.GetDeviceCaps(90)
        sheets = plan(src.sizes, geo, opts)  # الأخطاء تظهر هنا قبل إرسال أي ورقة
        if IS_WINDOWS:
            print_log(f"v{APP_VERSION} {printer!r} {driver_info(printer, dc)} paper={opts['paper']} "
                      f"color={opts['color']} quality={opts['quality']} sheets={len(sheets)}x{opts['copies']}")

        def render(sheet):
            return list(tiles(src, sheet, geo, opts, RENDER_DPI[opts["quality"]]))

        def emit(parts):
            nonlocal n_pages
            dc.StartPage()
            for img, (x0, y0, x1, y1) in parts:
                box = (round(x0 * dx), round(y0 * dy), round(x1 * dx), round(y1 * dy))
                draw_image(dc.GetHandleOutput(), img, box, blit)
            dc.EndPage()
            n_pages += 1

        if output:
            dc.StartDoc(title, output)
        else:
            dc.StartDoc(title)
        try:
            if opts["collate"] and len(sheets) > 1:  # 1,2,3 ثم 1,2,3
                for _ in range(opts["copies"]):
                    for s in sheets:
                        emit(render(s))
            else:  # 1,1,1 ثم 2,2,2
                for s in sheets:
                    parts = render(s)
                    for _ in range(opts["copies"]):
                        emit(parts)
            dc.EndDoc()
        except DrawError as e:
            dc.AbortDoc()
            print_log(f"{printer!r} {e}")
            raise UserError("رفض برنامج تشغيل الطابعة رسم الصفحة، فأُلغيت المهمة. أرسل ملف print.log من مجلد الإعدادات",
                            "Le pilote de l'imprimante a refusé de dessiner la page  : tâche annulée. Envoyez le fichier print.log du dossier des réglages",
                            502) from e
        except Exception:
            dc.AbortDoc()
            raise
    finally:
        dc.DeleteDC()
    return n_pages


def draw_sheet(src, sheet, geo, opts, dpi, mode="RGB"):
    """الورقة كاملة بهوامشها في صورة واحدة: للمعاينة وللطباعة المباشرة."""
    from PIL import Image

    canvas = Image.new(mode, (round(geo.paper_w * dpi), round(geo.paper_h * dpi)), "white")
    for img, (x0, y0, x1, y1) in tiles(src, sheet, geo, opts, dpi):
        w, h = max(1, round((x1 - x0) * dpi)), max(1, round((y1 - y0) * dpi))
        canvas.paste(img.resize((w, h), Image.LANCZOS),
                     (round((x0 + geo.off_x) * dpi), round((y0 + geo.off_y) * dpi)))
    return canvas


def print_direct(src, printer, opts, title="Print Canon"):
    """طباعة مباشرة عبر الواي فاي، بلا برنامج تشغيل ويندوز."""
    try:
        printer.ready()
    except (ipp.Offline, OSError):
        printer = wifi.online(printer.label)
        printer.ready()
    geo = printer.geometry(opts)
    fmt, dpi, mode = printer.raster(opts["color"])
    sheets = plan(src.sizes, geo, opts)

    def pages():
        if opts["collate"] and len(sheets) > 1:
            for _ in range(opts["copies"]):
                for s in sheets:
                    yield draw_sheet(src, s, geo, opts, dpi, mode)
        else:
            for s in sheets:
                img = draw_sheet(src, s, geo, opts, dpi, mode)
                for _ in range(opts["copies"]):
                    yield img

    return printer.send(pages(), fmt, dpi, opts, title)


A4 = Geometry(200 / MM, 287 / MM, 210 / MM, 297 / MM, 5 / MM, 5 / MM)


def fallback_geometry(printer, opts):
    """مقاس الورق المختار بهوامش 5 مم، حين لا تستجيب الطابعة."""
    for p in device_caps(printer)["papers"]:
        if p["id"] == opts["paper"] and p["w"] > 20 and p["h"] > 20:
            return Geometry((p["w"] - 10) / MM, (p["h"] - 10) / MM, p["w"] / MM, p["h"] / MM, 5 / MM, 5 / MM)
    return A4


def preview_sheet(src, printer, opts, number):
    """يرسم ورقة واحدة كما ستخرج من الطابعة. لا يرسل شيئًا للطابعة."""
    from PIL import Image

    geo = A4
    direct = wifi.get(printer)
    if direct:
        try:
            geo = direct.geometry(opts)
        except (ipp.Offline, OSError):
            pass
    elif IS_WINDOWS:
        try:
            dc = make_dc(printer, opts)
        except Exception:  # noqa: BLE001 — المعاينة لا تحتاج طابعة متصلة
            geo = fallback_geometry(printer, opts)
        else:
            try:
                geo = geometry(dc)
            finally:
                dc.DeleteDC()
    sheets = plan(src.sizes, geo, opts)
    number = max(0, min(number, len(sheets) - 1))
    sheet = sheets[number]
    dpi = 900 / max(geo.paper_w, geo.paper_h)
    canvas = draw_sheet(src, sheet, geo, opts, dpi)
    if sheet.rotated:  # نعرضها معتدلة للقراءة
        canvas = canvas.transpose(Image.Transpose.ROTATE_270)
    buf = io.BytesIO()
    canvas.save(buf, "JPEG", quality=82)
    first = sheet.placements[0].page if sheet.placements else 0
    paper = (geo.paper_h, geo.paper_w) if sheet.rotated else (geo.paper_w, geo.paper_h)

    def mm(size):
        return f"{size[0] * MM:.1f} × {size[1] * MM:.1f}"

    return {
        "image": "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(),
        "sheet": number, "sheets": len(sheets), "total": len(src.sizes),
        "pages": [p.page + 1 for p in sheet.placements], "page": first + 1,
        "scale": round(sheet.placements[0].scale * 100) if sheet.placements else 100,
        "doc": mm(src.sizes[first]), "paper": mm(paper),
    }


def word_to_pdf(path):
    import pythoncom
    import win32com.client

    out = path + ".pdf"
    pythoncom.CoInitialize()
    try:
        word = win32com.client.DispatchEx("Word.Application")  # نسخة مستقلة عن Word المفتوح عند المستخدم
        try:
            word.Visible = False
            word.DisplayAlerts = 0
            word.AutomationSecurity = 3  # تعطيل وحدات الماكرو
            doc = word.Documents.Open(path, ReadOnly=True)
            doc.ExportAsFixedFormat(out, 17)  # 17 = PDF
            doc.Close(False)
        finally:
            word.Quit()
    finally:
        pythoncom.CoUninitialize()
    return out


# ---------------------------------------------------------------- الملفات المرفوعة
DOC_TTL, MAX_DOCS = 30 * 60, 40
_docs = {}  # رمز -> {path, ext, name, used, busy}
_docs_lock = threading.Lock()


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def purge_docs():
    now = time.monotonic()
    with _docs_lock:
        idle = sorted((k for k, d in _docs.items() if not d["busy"]), key=lambda k: _docs[k]["used"])
        extra = len(_docs) - MAX_DOCS
        for n, k in enumerate(idle):
            if n < extra or now - _docs[k]["used"] > DOC_TTL:
                _remove(_docs.pop(k)["path"])


def clean_tmp():
    """يحذف ما تركه تشغيل سابق في مجلد البرنامج المؤقت."""
    for n in os.listdir(TMP_DIR):
        path = os.path.join(TMP_DIR, n)
        try:
            if time.time() - os.path.getmtime(path) > 2 * DOC_TTL:  # الأحدث قد يخص نسخة تعمل الآن
                os.remove(path)
        except OSError:
            pass


def store_data(data, ext, name):
    path = os.path.join(TMP_DIR, uuid.uuid4().hex + ext)
    with open(path, "wb") as f:
        f.write(data)
    return register(path, ext, name)


def store_text(text):
    """نص أو رابط من زر «مشاركة»: يتحول إلى PDF، ورابط Pinterest إلى صورته."""
    pin = pins.find_pin(text)
    if pin:
        return store_data(*pins.download(pin), "Pinterest")
    if webpdf.is_link(text):
        found = weblink.direct_file(text)
        if found:
            return store_data(*found)
    path = os.path.join(TMP_DIR, uuid.uuid4().hex + ".pdf")
    try:
        if webpdf.is_link(text):
            webpdf.link_to_pdf(text, path)
        else:
            webpdf.text_to_pdf(text, path)
    except Exception:
        _remove(path)
        raise
    return register(path, ".pdf", request.form.get("name") or " ".join(text.split())[:60])


def store_upload():
    if request.form.get("text"):
        return store_text(request.form["text"])
    up = request.files.get("file")
    if not up or not up.filename:
        raise UserError("لم يتم اختيار ملف", "Aucun fichier choisi")
    ext = os.path.splitext(up.filename)[1].lower()
    if ext not in ALLOWED:
        raise UserError(f"نوع الملف {ext} غير مدعوم", f"Type de fichier {ext} non pris en charge")
    path = os.path.join(TMP_DIR, uuid.uuid4().hex + ext)  # اسم عشوائي، لا نستخدم اسم المستخدم
    up.save(path)
    if ext in (".doc", ".docx"):
        if not IS_WINDOWS:
            _remove(path)
            raise UserError("ملفات Word تحتاج ويندوز", "Les fichiers Word nécessitent Windows")
        try:
            pdf = word_to_pdf(path)
        except Exception as e:  # noqa: BLE001
            _remove(path + ".pdf")
            raise UserError(f"تعذّر فتح ملف Word (يلزم Microsoft Word): {e}",
                            f"Impossible d'ouvrir le fichier Word (Microsoft Word requis) : {e}", 500) from e
        finally:
            _remove(path)
        path, ext = pdf, ".pdf"
    elif ext == ".txt":
        try:
            with open(path, "rb") as f:
                text = webpdf.decode(f.read(2_000_001))
            if len(text) > 1_000_000:
                raise UserError("الملف النصي كبير جدًا", "Fichier texte trop long")
            webpdf.text_to_pdf(text, path + ".pdf")
        finally:
            _remove(path)
        path, ext = path + ".pdf", ".pdf"
    return register(path, ext, os.path.basename(up.filename))


def register(path, ext, name):
    token = secrets.token_urlsafe(16)
    title = "".join(c for c in name if c.isprintable())[:80] or "Print Canon"
    with _docs_lock:
        _docs[token] = {"path": path, "ext": ext, "name": title, "used": time.monotonic(), "busy": 0}
    purge_docs()
    t = threading.Timer(DOC_TTL + 5, purge_docs)
    t.daemon = True
    t.start()
    return token


def drop_doc(token):
    with _docs_lock:
        d = _docs.pop(token, None)
    if d:
        _remove(d["path"])


class open_doc:
    """يفتح ملفًا مرفوعًا ويمنع حذفه أثناء الاستعمال."""

    def __init__(self, token, annots):
        with _docs_lock:
            self.d = _docs.get(token)
            if not self.d:
                raise UserError("انتهت صلاحية الملف، اختره من جديد", "Fichier expiré, choisissez-le à nouveau", 410)
            self.d["busy"] += 1
        self.annots = annots

    def __enter__(self):
        try:
            self.src = Source(self.d["path"], self.d["ext"], self.annots)
        except UserError:
            self._release()
            raise
        except Exception as e:  # noqa: BLE001
            self._release()
            raise UserError("تعذّر فتح الملف، قد يكون تالفًا", "Impossible d'ouvrir le fichier (endommagé ?)") from e
        return self.src, self.d["name"]

    def _release(self):
        with _docs_lock:
            self.d["busy"] -= 1
            self.d["used"] = time.monotonic()

    def __exit__(self, *_exc):
        self.src.close()
        self._release()


# ---------------------------------------------------------------- الصفحة
@app.get("/")
def index():
    wifi.refresh()
    printers, default = list_printers()
    return render_template("index.html", printers=printers, default=default,
                           need_pin=bool(read_pin()), version=APP_VERSION, max_mb=MAX_MB, pc_id=pc_id())


@app.get("/caps")
def caps():
    """قدرات الطابعة: أحجام الورق، الأدراج، الوجهان، الألوان."""
    return jsonify(device_caps(real_queue(request.args.get("printer", ""))))


@app.post("/upload")
def do_upload():
    check_pin()
    token = store_upload()
    try:
        with open_doc(token, True) as (src, name):
            return jsonify(ok=True, token=token, name=name, total=len(src.sizes))
    except UserError:
        drop_doc(token)
        raise


@app.post("/preview")
def do_preview():
    check_pin()
    printer, opts = pick_printer(), parse_options(request.form)
    try:
        number = int(request.form.get("sheet", 0))
    except ValueError:
        number = 0
    with open_doc(request.form.get("token", ""), opts["annots"]) as (src, _name):
        try:
            return jsonify(ok=True, **preview_sheet(src, printer, prepare(src, printer, opts), number))
        except UserError:
            raise
        except Exception as e:  # noqa: BLE001
            raise UserError(f"تعذّرت المعاينة: {e}", f"Aperçu impossible : {e}", 500) from e


@app.post("/print")
def do_print():
    check_pin()
    printer, opts = pick_printer(), parse_options(request.form)
    sent = request.form.get("token")
    token = sent or store_upload()  # التطبيق القديم يرسل الملف مباشرة
    try:
        with open_doc(token, opts["annots"]) as (src, name):
            opts = prepare(src, printer, opts)
            if wifi.get(printer):
                n = print_direct(src, wifi.get(printer), opts, title=name)
            elif IS_WINDOWS:
                n = print_job(src, printer, opts, title=name)
            else:
                n = len(plan(src.sizes, A4, opts)) * opts["copies"]
    except UserError:
        raise
    except Exception as e:  # noqa: BLE001
        raise UserError(f"خطأ: {e}", f"Erreur : {e}", 500) from e
    finally:
        if not sent:
            drop_doc(token)
    unit = ("وجه", "face(s)") if opts["duplex"] else ("ورقة", "feuille(s)")
    text = f"✅ {n} {unit[1]} envoyée(s) à l'imprimante" if lang() == "fr" else f"✅ تم إرسال {n} {unit[0]} للطابعة"
    return jsonify(ok=True, message=text, printed=n)


# ---------------------------------------------------------------- رمز QR
QR_PAGE = """<!doctype html>
<html lang="ar" dir="rtl"><head><meta charset="utf-8"><title>ربط الهاتف</title>
<style>
 body{font-family:system-ui,Tahoma,sans-serif;background:#f2f4f7;margin:0;color:#1c2330;text-align:center}
 header{background:#1f6feb;color:#fff;padding:18px;font-size:22px;font-weight:700}
 .card{background:#fff;max-width:460px;margin:24px auto;padding:24px;border-radius:16px;box-shadow:0 1px 6px #0002}
 .qr svg{width:380px;height:380px;max-width:100%}
 ol{text-align:right;line-height:2;padding-right:22px}
 code{background:#eef2f8;padding:2px 8px;border-radius:6px;direction:ltr;display:inline-block}
</style></head><body>
<header>🖨️ ربط الهاتف بالكمبيوتر<br><small dir="ltr">Connecter le téléphone</small></header>
<div class="card">
 <div class="qr">{{ svg|safe }}</div>
 <ol>
  <li>افتح تطبيق <b>Print Canon</b> على الهاتف.</li>
  <li>اضغط القائمة ⋮ ← «إضافة كمبيوتر (مسح QR)».</li>
  <li>وجّه الكاميرا إلى الرمز من مسافة 20–30 سم، وقلّل إضاءة الانعكاس على الشاشة.</li>
 </ol>
 <ol dir="ltr" style="text-align:left;padding:0 0 0 22px">
  <li>Ouvrez l'application <b>Print Canon</b> sur le téléphone.</li>
  <li>Menu ⋮ → « Ajouter un PC (scanner le QR) ».</li>
  <li>Visez le code à 20–30 cm de l'écran.</li>
 </ol>
 <p>العناوين: {% for h in hosts %}<code>{{h}}:{{port}}</code> {% endfor %}</p>
 {% if pin %}<p>رمز PIN — Code PIN : <code style="font-size:22px">{{ pin }}</code></p>
 <p>الرمز مُضمَّن في QR. اكتبه يدويًا فقط عند استعمال المتصفح.<br><span dir="ltr">Déjà inclus dans le QR ; à saisir seulement depuis un navigateur.</span></p>{% endif %}
</div></body></html>"""


def lan_first(ips):
    def rank(ip):
        if ip.startswith("192.168.") or ip.startswith("10."):
            return 0
        if ip.startswith("172."):
            return 1
        return 2
    return sorted(ips, key=rank)


@app.get("/ping")
def ping():
    return "ok"


@app.get("/id")
def identity():
    return jsonify(id=pc_id(), name=socket.gethostname())


@app.get("/qr")
def qr_page():
    # فحص Host يمنع موقعًا خارجيًا من قراءة الرمز عبر تحويل اسم نطاقه إلى 127.0.0.1
    if request.remote_addr not in ("127.0.0.1", "::1") or urlsplit("//" + request.host).hostname not in (
            "127.0.0.1", "localhost", "::1"):
        return "هذه الصفحة تُفتح من الكمبيوتر نفسه فقط", 403
    import segno

    all_hosts = lan_first(local_ips())
    lan = [h for h in all_hosts if h.startswith(("192.168.", "10.", "172."))]
    hosts = (lan or all_hosts)[:2]  # عناوين قليلة = رمز أبسط وأسهل في المسح
    params = {"h": ",".join(hosts), "p": PORT, "i": pc_id()}  # الاسم يأخذه التطبيق من /id: رمز أقصر أسهل مسحًا
    if read_pin():
        params["pin"] = read_pin()
    payload = "printcanon://c?" + urlencode(params, safe=",")
    svg = segno.make(payload, error="l").svg_inline(border=4, dark="#000", light="#fff", omitsize=True)  # viewBox: يتمدد ولا يُقصّ
    return render_template_string(QR_PAGE, svg=svg, hosts=hosts, port=PORT, pin=read_pin())


# ---------------------------------------------------------------- التشغيل
def local_ips():
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(i for i in ips if not i.startswith("127."))


# ---------------------------------------------------------------- التحديث التلقائي
_update = {"tag": None, "url": None, "digest": None}
CHECK_EVERY = 6 * 3600
IDLE = 10 * 60  # لا تحديث أثناء الطباعة ولا بعدها بقليل
MANUAL_FLAG, TRIED_FILE = "manual_update.flag", "update_tried.txt"


def auto_update_on():
    return not os.path.exists(os.path.join(DATA_DIR, MANUAL_FLAG))


def set_auto_update(on):
    path = os.path.join(DATA_DIR, MANUAL_FLAG)
    if on:
        _remove(path)
    else:
        with open(path, "w") as f:
            f.write("1")


def tried_update():
    try:
        with open(os.path.join(DATA_DIR, TRIED_FILE), encoding="utf-8") as f:
            return f.read().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def is_idle():
    with _docs_lock:
        busy = any(d["busy"] for d in _docs.values())
    return not busy and time.monotonic() - _last_request > IDLE


def _ver(tag):
    import re

    return tuple(int(x) for x in re.findall(r"\d+", tag)[:3])


def fetch_latest():
    import json
    import urllib.request

    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/releases/latest", headers={"User-Agent": "WiFiPrint"}
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        d = json.load(r)
    a = next((a for a in d.get("assets", []) if a["name"] == "WiFiPrint.exe"), {})
    return d.get("tag_name", ""), a.get("browser_download_url"), a.get("digest")


def check_update():
    """يرجع رقم الإصدار الجديد إن وُجد، وإلا None."""
    try:
        tag, url, digest = fetch_latest()
    except Exception:  # noqa: BLE001
        return None
    if url and _ver(tag) > _ver(APP_VERSION):
        _update.update(tag=tag, url=url, digest=digest)
        return tag
    _update.update(tag=None, url=None, digest=None)
    return None


def download_update():
    """يحمّل الإصدار الجديد بجانب الملف الحالي، ولا يقبله إلا إذا طابق بصمته في GitHub."""
    import urllib.request

    url, digest = _update["url"], _update["digest"] or ""
    if not url or not url.startswith(f"https://github.com/{REPO}/releases/download/"):
        raise RuntimeError("رابط التحديث غير موثوق")
    if not digest.startswith("sha256:"):
        raise RuntimeError("لا توجد بصمة للتحقق من الملف")
    if not getattr(sys, "frozen", False):
        raise RuntimeError("التحديث التلقائي للملف التنفيذي فقط")
    new = sys.executable + ".new"
    h = hashlib.sha256()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "WiFiPrint"})
        with urllib.request.urlopen(req, timeout=60) as r, open(new, "wb") as out:
            while chunk := r.read(1 << 20):
                h.update(chunk)
                out.write(chunk)
        if "sha256:" + h.hexdigest() != digest.lower():
            raise RuntimeError("الملف المحمّل غير مطابق للأصل")
    except Exception:
        _remove(new)
        raise
    return new


def install_update(new):
    """يضع الإصدار الجديد مكان الحالي ويشغّله، ثم تُغلق هذه النسخة. ويندوز يسمح بتغيير اسم برنامج وهو يعمل،
    فلا حاجة إلى cmd (كان يفتح نوافذ سوداء ويخطئ في أسماء المجلدات العربية)."""
    import subprocess

    exe = sys.executable
    old = exe + ".old"
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, TRIED_FILE), "w", encoding="utf-8") as f:
        f.write(_update["tag"])
    _remove(old)
    os.rename(exe, old)
    try:
        os.rename(new, exe)
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
        subprocess.Popen([exe, "--after-update"], env=env, cwd=os.path.dirname(exe), close_fds=True)
    except Exception:  # نعيد النسخة الحالية كما كانت
        if os.path.exists(exe):
            _remove(new)
            os.rename(exe, new)
        os.rename(old, exe)
        raise


def after_update_cleanup():
    """يحذف النسخة السابقة وبقايا المحدّث القديم."""
    if getattr(sys, "frozen", False):
        for path in (sys.executable + ".old", sys.executable + ".new",
                     os.path.join(tempfile.gettempdir(), "wifiprint_update.bat")):
            for _ in range(20):
                _remove(path)
                if not os.path.exists(path):
                    break
                time.sleep(0.5)


# ---------------------------------------------------------------- التشغيل في الخلفية (أيقونة بجانب الساعة)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "WiFiPrint"
# هنا يسجّل ويندوز ما أوقفه المستخدم من «مدير المهام ← بدء التشغيل»، فلا يعمل البرنامج رغم وجوده في Run
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
_mutex = None


def run_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --startup'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pythonw}" "{os.path.abspath(__file__)}"'


def autostart_value():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, RUN_NAME)[0]
    except OSError:
        return None


def autostart_on():
    import winreg

    if autostart_value() is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as k:
            state = winreg.QueryValueEx(k, RUN_NAME)[0]
        return not (state and state[0] & 1)  # رقم فردي = موقوف
    except OSError:
        return True


def log_start():
    """سجل صغير يبيّن هل شغّل ويندوز البرنامج، وبعد كم ثانية من الإقلاع."""
    import ctypes

    path = os.path.join(DATA_DIR, "start.log")
    lines = []
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()[-29:]
    except (OSError, UnicodeDecodeError):
        pass
    tick = ctypes.windll.kernel32.GetTickCount64
    tick.restype = ctypes.c_uint64
    how = "windows" if "--startup" in sys.argv else "update" if "--after-update" in sys.argv else "user"
    lines.append(f"{time.strftime('%Y-%m-%d %H:%M:%S')} v{APP_VERSION} {how} boot+{tick() // 1000}s")
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


def set_autostart(on):
    """يستدعيه المستخدم من القائمة (أو أول تشغيل)، فيلغي أيضًا إيقافه السابق من مدير المهام."""
    import winreg

    if on:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, RUN_NAME)
        except OSError:
            pass

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, run_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def open_qr_page():
    import webbrowser

    webbrowser.open(f"http://127.0.0.1:{PORT}/qr")


def make_tray_icon():
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 62, 62), radius=14, fill=(31, 111, 235, 255))
    d.rectangle((20, 12, 44, 26), fill="white")          # الورقة العلوية
    d.rounded_rectangle((12, 24, 52, 42), radius=4, fill="white")  # جسم الطابعة
    d.rectangle((20, 36, 44, 52), fill=(235, 240, 250, 255), outline=(31, 111, 235, 255))  # الورقة الخارجة
    d.ellipse((44, 28, 48, 32), fill=(31, 111, 235, 255))
    return img


def run_server():
    wifi.refresh(0)  # يبحث عن طابعات الواي فاي من البداية
    app.run(host="0.0.0.0", port=PORT, threaded=True, use_reloader=False)


def tray_main():
    global _mutex

    import win32api
    import win32event
    import winerror

    # نسخة واحدة فقط: لو كان يعمل بالفعل نفتح صفحة الربط ونخرج
    updating = "--after-update" in sys.argv
    end = time.monotonic() + 60
    while True:
        _mutex = win32event.CreateMutex(None, False, "WiFiPrint_Print_Canon")
        if win32api.GetLastError() != winerror.ERROR_ALREADY_EXISTS:
            break
        if not updating or time.monotonic() > end:
            if not updating:
                open_qr_page()
            return
        win32api.CloseHandle(_mutex)  # بعد التحديث: ننتظر إغلاق النسخة السابقة
        time.sleep(0.3)

    os.makedirs(DATA_DIR, exist_ok=True)
    log_start()
    flag = os.path.join(DATA_DIR, "first_run.flag")
    first = not os.path.exists(flag)
    if first:  # أول تشغيل: فعّل التشغيل مع ويندوز وافتح صفحة الربط
        set_autostart(True)
        with open(flag, "w") as f:
            f.write("1")
    elif autostart_on() and autostart_value() != run_command():
        set_autostart(True)  # الملف انتقل لمكان آخر: صحّح المسار

    new_pin = ensure_pin()
    if first or new_pin:  # رمز جديد: يجب مسح QR من جديد
        threading.Timer(2.0, open_qr_page).start()
    clean_tmp()
    threading.Thread(target=run_server, daemon=True).start()
    threading.Thread(target=after_update_cleanup, daemon=True).start()

    try:
        import pystray

        def toggle_auto(icon, item):
            set_autostart(not autostart_on())

        def open_settings(icon, item):
            os.startfile(DATA_DIR)

        def quit_app(icon, item):
            icon.stop()

        def notify(ic, text):
            try:
                ic.notify(text, "Print Canon")
            except Exception:  # noqa: BLE001
                pass

        def manual_check(icon, item):
            def work():
                tag = check_update()
                notify(icon, f"يتوفر إصدار جديد {tag}. اختر «تحديث» من القائمة." if tag
                       else f"أنت على أحدث إصدار ({APP_VERSION}).")
            threading.Thread(target=work, daemon=True).start()

        def do_update(icon, item):
            def work():
                notify(icon, "جارٍ تحميل التحديث… سيُعاد تشغيل البرنامج تلقائيًا.")
                try:
                    install_update(download_update())
                except Exception as e:  # noqa: BLE001
                    notify(icon, f"تعذّر التحديث: {e}")
                    return
                icon.stop()
            threading.Thread(target=work, daemon=True).start()

        menu = pystray.Menu(
            pystray.MenuItem("ربط هاتف (QR) — Connecter un téléphone", lambda i, it: open_qr_page(), default=True),
            pystray.MenuItem(lambda item: f"⬆️ تحديث — Mettre à jour : {_update['tag']}", do_update,
                             visible=lambda item: bool(_update["tag"])),
            pystray.MenuItem("التحقق من التحديثات — Mises à jour", manual_check),
            pystray.MenuItem("تحديث تلقائي — Mise à jour automatique", lambda i, it: set_auto_update(not auto_update_on()),
                             checked=lambda item: auto_update_on()),
            pystray.MenuItem("التشغيل مع ويندوز — Démarrer avec Windows", toggle_auto, checked=lambda item: autostart_on()),
            pystray.MenuItem("مجلد الإعدادات (PIN) — Paramètres", open_settings),
            pystray.MenuItem("خروج — Quitter", quit_app),
        )
        icon = pystray.Icon("WiFiPrint", make_tray_icon(), "Print Canon — يعمل في الخلفية", menu)

        def auto_check(ic):
            time.sleep(8)
            told = None
            while True:
                tag = check_update()
                # محاولة تلقائية واحدة لكل إصدار: إن فشل الاستبدال يبقى التحديث اليدوي
                if tag and auto_update_on() and tried_update() != tag:
                    try:
                        new = download_update()
                        while not is_idle():
                            time.sleep(30)
                        if auto_update_on():
                            install_update(new)
                            ic.stop()
                            return
                        _remove(new)
                    except Exception:  # noqa: BLE001 — انقطاع مؤقت: نعيد المحاولة في الفحص التالي
                        pass
                elif tag and told != tag:
                    told = tag
                    notify(ic, f"يتوفر إصدار جديد {tag}. اضغط الأيقونة بزر الفأرة الأيمن ← تحديث.")
                time.sleep(CHECK_EVERY)

        def setup(ic):
            ic.visible = True
            threading.Thread(target=auto_check, args=(ic,), daemon=True).start()
            if new_pin:
                notify(ic, "أُنشئ رمز PIN لحماية الطابعة. امسح رمز QR من الهاتف مرة أخرى.\n"
                           "Code PIN créé : scannez à nouveau le QR.")
            elif tried_update() == "v" + APP_VERSION:
                _remove(os.path.join(DATA_DIR, TRIED_FILE))
                notify(ic, f"تم التحديث إلى {APP_VERSION} — Mis à jour")
            elif first:
                notify(ic, "البرنامج يعمل في الخلفية. اضغط الأيقونة لربط الهاتف.\n"
                           "Le programme tourne en arrière-plan.")

        icon.run(setup)
    except Exception:  # noqa: BLE001
        threading.Event().wait()  # بدون أيقونة: يبقى الخادم يعمل
    os._exit(0)


def console_main():
    ensure_pin()
    clean_tmp()
    print("=" * 50)
    print("Open one of these addresses in the phone browser:")
    for ip in local_ips():
        print(f"   http://{ip}:{PORT}")
    print("=" * 50)
    if INTERACTIVE:
        threading.Timer(1.5, open_qr_page).start()
    run_server()


if __name__ == "__main__":
    if IS_WINDOWS and "--console" not in sys.argv:
        tray_main()
    else:
        console_main()
