"""طباعة مباشرة إلى طابعة على الواي فاي بلا برنامج تشغيل ويندوز (IPP، كما في AirPrint و Mopria).

الطابعة والكمبيوتر على الشبكة نفسها: الراوتر، أو نقطة اتصال الهاتف، أو واي فاي الطابعة نفسها (DIRECT-...).
لا يحتاج إلى إنترنت.
"""
import http.client
import io
import json
import os
import re
import select
import socket
import struct
import tempfile
import threading
import time
import zlib

from layout import MM, Geometry, UserError

SUFFIX = " (Wi-Fi)"
JOB_BYTES_IN_MEMORY = 8 * 1024 * 1024

# أرقام ويندوز للأحجام المعروفة، فتبقى إعدادات الهاتف مفهومة لكل الطابعات
PAPERS = {"iso_a3": (8, "A3"), "iso_a4": (9, "A4"), "iso_a5": (11, "A5"), "iso_a6": (70, "A6"), "iso_b5": (34, "B5 ISO"),
          "jis_b5": (13, "B5"), "na_letter": (1, "Letter"), "na_legal": (5, "Legal"), "na_executive": (7, "Executive"),
          "na_index-4x6": (20001, "10×15 cm (4×6)"), "na_5x7": (20002, "13×18 cm (5×7)"),
          "na_govt-letter": (20003, "20×25 cm (8×10)"), "oe_photo-l": (20004, "9×13 cm (L)"),
          "iso_dl": (27, "DL"), "na_number-10": (20, "Com-10")}


class Offline(Exception):
    """لا اتصال بالطابعة، ولم يُرسل إليها شيء."""


# ---------------------------------------------------------------- رسائل IPP
GET_PRINTER, PRINT_JOB, GET_JOB = 0x000B, 0x0002, 0x0009
INT, ENUM, KEYWORD, URI, CHARSET, LANGUAGE, MIME, NAME, RESOLUTION = 0x21, 0x23, 0x44, 0x45, 0x47, 0x48, 0x49, 0x42, 0x32


def _attr(tag, name, *values):
    out = b""
    for i, v in enumerate(values):
        n = b"" if i else name.encode()
        v = struct.pack(">i", v) if tag in (INT, ENUM) else v if isinstance(v, bytes) else str(v).encode()
        out += struct.pack(">BH", tag, len(n)) + n + struct.pack(">H", len(v)) + v
    return out


def build(op, uri, attrs=b"", job=b""):
    out = struct.pack(">BBHI", 1, 1, op, 1) + b"\x01"
    out += _attr(CHARSET, "attributes-charset", "utf-8") + _attr(LANGUAGE, "attributes-natural-language", "en")
    out += _attr(URI, "printer-uri", uri) + _attr(NAME, "requesting-user-name", "PrintCanon") + attrs
    return out + (b"\x02" + job if job else b"") + b"\x03"


def parse(data):
    """(رمز الحالة، {اسم: [قيم]}). محتوى المجموعات (collections) غير مطلوب فيُتجاوز."""
    status, pos, out, name, depth = struct.unpack(">H", data[2:4])[0], 8, {}, "", 0
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag == 3:
            break
        if tag < 0x10:
            continue
        n = struct.unpack(">H", data[pos:pos + 2])[0]
        key = data[pos + 2:pos + 2 + n].decode("utf-8", "replace")
        pos += 2 + n
        n = struct.unpack(">H", data[pos:pos + 2])[0]
        v = data[pos + 2:pos + 2 + n]
        pos += 2 + n
        if tag == 0x34:
            depth += 1
        elif tag == 0x37:
            depth -= 1
        if depth or tag in (0x37, 0x4A):
            continue
        name = key or name
        if tag in (INT, ENUM) and len(v) == 4:
            v = struct.unpack(">i", v)[0]
        elif tag == RESOLUTION and len(v) == 9:
            x, y, unit = struct.unpack(">iib", v)
            v = (x, y) if unit == 3 else (round(x * 2.54), round(y * 2.54))
        elif tag == 0x22:
            v = v != b"\0"
        elif 0x40 <= tag < 0x60:
            v = v.decode("utf-8", "replace")
        elif tag < 0x20:  # no-value / unknown
            continue
        out.setdefault(name, []).append(v)
    return status, out


# ---------------------------------------------------------------- الصور النقطية
def _rows(img):
    """يضغط الصورة سطرًا سطرًا. الترميز مشترك بين PWG و URF."""
    bpp = len(img.getbands())
    data, line = img.tobytes(), img.width * bpp
    chunk = 128 * bpp

    def encode(row):
        out = bytearray()
        for i in range(0, line, chunk):
            part = row[i:i + chunk]
            n = len(part) // bpp
            if part == part[:bpp] * n:
                out.append(n - 1)
                out += part[:bpp]
            else:
                out.append(257 - n)
                out += part
        return bytes(out)

    y, h = 0, img.height
    while y < h:
        row, n = data[y * line:(y + 1) * line], 1
        while n < 256 and y + n < h and data[(y + n) * line:(y + n + 1) * line] == row:
            n += 1
        yield bytes((n - 1,)) + encode(row)
        y += n


def pwg_page(img, dpi, quality, media):
    h = bytearray(1796)

    def text(at, s):
        b = s.encode()[:63]
        h[at:at + len(b)] = b

    def num(at, *v):
        struct.pack_into(f">{len(v)}I", h, at, *v)

    n = len(img.getbands())
    text(0, "PwgRaster")
    num(276, dpi, dpi)
    num(340, 1)
    num(352, round(img.width * 72 / dpi), round(img.height * 72 / dpi))
    num(372, img.width, img.height)
    num(384, 8, 8 * n, img.width * n, 0, 19 if n == 3 else 18)  # sRGB / sGray
    num(420, n)
    num(452, 0, 1, 1, 0, 0, img.width, img.height, 0xFFFFFF, quality)
    text(1732, media)
    yield bytes(h)
    yield from _rows(img)


def urf_page(img, dpi, quality, _media):
    n = len(img.getbands())
    yield struct.pack(">BBBBIIIIIII", 8 * n, 1 if n == 3 else 0, 1, quality, 0, 0, img.width, img.height, dpi, 0, 0)
    yield from _rows(img)


# ---------------------------------------------------------------- الطابعة
class Printer:
    def __init__(self, host, port=631, path="ipp/print", uid="", label=""):
        self.host, self.port, self.path = host, int(port), path.strip("/")
        self.uid, self.label = uid, label
        self._attrs, self._at = None, 0.0

    @property
    def uri(self):
        return f"ipp://{self.host}:{self.port}/{self.path}"

    def save(self):
        return {"host": self.host, "port": self.port, "path": self.path, "uid": self.uid, "label": self.label}

    def call(self, message, body=None, timeout=5, size=0):
        """يرسل رسالة، ومعها ملف اختياريًا. Offline = لم يصل شيء إلى الطابعة."""
        conn = http.client.HTTPConnection(self.host, self.port, timeout=min(timeout, 5))
        try:
            try:
                conn.connect()
            except OSError as e:
                raise Offline(str(e)) from e
            conn.sock.settimeout(timeout)
            conn.putrequest("POST", "/" + self.path)
            conn.putheader("Content-Type", "application/ipp")
            conn.putheader("Content-Length", str(len(message) + size))
            conn.endheaders(message)
            if body:
                while True:
                    part = body.read(65536)
                    if not part:
                        break
                    conn.send(part)
            r = conn.getresponse()
            data = r.read(4 * 1024 * 1024)
            if r.status != 200 or len(data) < 9:
                raise OSError(f"HTTP {r.status}")
            return parse(data)
        except (http.client.HTTPException, struct.error, IndexError) as e:
            raise OSError(f"IPP: {e!r}") from e
        finally:
            conn.close()

    def attrs(self, fresh=False):
        if fresh or not self._attrs or time.monotonic() - self._at > 60:
            status, a = self.call(build(GET_PRINTER, self.uri, _attr(KEYWORD, "requested-attributes", "all")))
            if status >= 0x400:
                raise OSError(f"IPP 0x{status:04x}")
            self._attrs, self._at = a, time.monotonic()
        return self._attrs

    # ---- القدرات
    def papers(self):
        out, seen = [], set()
        a = self.attrs()
        for k in a.get("media-default", []) + a.get("media-supported", []):
            m = re.fullmatch(r"(.+)_([\d.]+)x([\d.]+)(mm|in)", str(k))
            if not m or k in seen or k.startswith(("custom_", "roll_")):
                continue
            seen.add(k)
            unit = 1 if m[4] == "mm" else MM
            pid, title = PAPERS.get(m[1], (21000 + zlib.crc32(k.encode()) % 11000, f"{m[1].split('_', 1)[-1]} ({m[2]}×{m[3]} {m[4]})"))
            out.append({"id": pid, "name": title, "w": float(m[2]) * unit, "h": float(m[3]) * unit, "key": k})
        return out or [{"id": 9, "name": "A4", "w": 210.0, "h": 297.0, "key": "iso_a4_210x297mm"}]

    def caps(self):
        modes = self.attrs().get("print-color-mode-supported", ["color"])
        color = self.attrs().get("color-supported", ["color" in modes])[0]
        return {"papers": [{k: p[k] for k in ("id", "name", "w", "h")} for p in self.papers()],
                "bins": [], "duplex": False, "color": bool(color)}

    def paper(self, opts):
        papers = self.papers()
        for want in (opts["paper"], 9):  # بلا اختيار: A4، لا Letter الذي تعلنه بعض الطابعات
            for p in papers:
                if p["id"] == want:
                    return p
        return papers[0]

    def geometry(self, opts):
        p = self.paper(opts)

        def margin(side):  # أكبر هامش تعلنه الطابعة: الأصغر (0) للطباعة بلا هوامش على ورق الصور
            v = [x for x in self.attrs().get(f"media-{side}-margin-supported", []) if isinstance(x, int)]
            return min(20.0, max(v) / 100) if v and max(v) > 0 else 5.0

        left, right, top, bottom = (margin(s) for s in ("left", "right", "top", "bottom"))
        return Geometry((p["w"] - left - right) / MM, (p["h"] - top - bottom) / MM, p["w"] / MM, p["h"] / MM, left / MM, top / MM)

    def raster(self, color):
        """(نوع الملف، الدقة، نمط الصورة) الذي تفهمه الطابعة."""
        a = self.attrs()
        formats = a.get("document-format-supported", [])

        def nearest(found):
            return min(found or [300], key=lambda d: (abs(d - 300), d))

        if "image/pwg-raster" in formats:
            dpi = nearest([x for x, y in a.get("pwg-raster-document-resolution-supported", []) if x == y])
            types = a.get("pwg-raster-document-type-supported", ["srgb_8", "sgray_8"])
            grey = "sgray_8" in types and (not color or "srgb_8" not in types)
            return "image/pwg-raster", dpi, "L" if grey else "RGB"
        if "image/urf" in formats:
            urf = [str(x) for x in a.get("urf-supported", [])]
            res = [int(d) for x in urf if x.startswith("RS") for d in re.findall(r"\d+", x)]
            grey = "W8" in urf and (not color or "SRGB24" not in urf)
            return "image/urf", nearest(res), "L" if grey else "RGB"
        if "image/jpeg" in formats:
            return "image/jpeg", 300, "RGB"
        raise UserError("هذه الطابعة لا تقبل الطباعة المباشرة، اختر نسختها المثبّتة في ويندوز",
                        "Cette imprimante n'accepte pas l'impression directe : choisissez celle installée dans Windows")

    # ---- الإرسال
    def ready(self):
        a = self.attrs(fresh=True)
        if a.get("printer-state", [3])[0] == 5:  # متوقفة
            reasons = " ".join(str(x) for x in a.get("printer-state-reasons", []))
            for key, ar, fr in (("media-empty", "لا يوجد ورق", "plus de papier"), ("media-needed", "لا يوجد ورق", "plus de papier"),
                                ("jam", "ورق عالق", "bourrage papier"), ("open", "الغطاء مفتوح", "capot ouvert"),
                                ("empty", "الحبر فارغ", "encre vide")):
                if key in reasons:
                    raise UserError(f"الطابعة متوقفة: {ar}", f"Imprimante arrêtée : {fr}", 503)
            raise UserError("الطابعة متوقفة، انظر الرسالة على شاشتها", "Imprimante arrêtée : voyez le message sur son écran", 503)

    def send(self, pages, fmt, dpi, opts, title):
        """pages: صور الأوراق كاملة. يجهّز الملف كله أولًا، فلا تخرج ورقة إن فشل الرسم."""
        media = self.paper(opts)["key"]
        quality = {"draft": 3, "normal": 4, "high": 5}[opts["quality"]]
        if fmt == "image/jpeg":  # صورة لكل مهمة
            n = 0
            for img in pages:
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=92, dpi=(dpi, dpi))
                self._submit(buf, fmt, media, quality, opts, title)
                n += 1
            return n
        page_bytes = pwg_page if fmt == "image/pwg-raster" else urf_page
        with tempfile.SpooledTemporaryFile(JOB_BYTES_IN_MEMORY) as f:
            f.write(b"RaS2" if page_bytes is pwg_page else b"UNIRAST\0" + bytes(4))
            n, last, span = 0, None, None
            for img in pages:
                if img is last:  # نسخة أخرى من الورقة نفسها
                    f.seek(span[0])
                    again = f.read(span[1] - span[0])
                    f.seek(0, 2)
                    f.write(again)
                else:
                    start = f.tell()
                    for part in page_bytes(img, dpi, quality, media):
                        f.write(part)
                    last, span = img, (start, f.tell())
                n += 1
            if page_bytes is urf_page:
                f.seek(8)
                f.write(struct.pack(">I", n))
            self._submit(f, fmt, media, quality, opts, title)
        return n

    def _submit(self, f, fmt, media, quality, opts, title):
        a = self.attrs()
        ops = _attr(NAME, "job-name", title.encode()[:200].decode("utf-8", "ignore") or "Print Canon")
        ops += _attr(MIME, "document-format", fmt)
        job = _attr(KEYWORD, "media", media)
        if quality in a.get("print-quality-supported", []):
            job += _attr(ENUM, "print-quality", quality)
        mode = "color" if opts["color"] else "monochrome"
        if mode in a.get("print-color-mode-supported", []):
            job += _attr(KEYWORD, "print-color-mode", mode)
        size = f.seek(0, 2) or f.tell()
        f.seek(0)
        try:  # الطابعة تستقبل على مهل أثناء الطباعة، لذلك المهلة طويلة
            status, r = self.call(build(PRINT_JOB, self.uri, ops, job), f, timeout=300, size=size)
        except OSError as e:
            raise UserError("انقطع الاتصال بالطابعة أثناء الإرسال. تأكد هل طُبع الملف قبل الإعادة",
                            "Connexion à l'imprimante interrompue. Vérifiez si le document est sorti avant de réessayer", 502) from e
        if status in (0x0503, 0x0506, 0x0507):
            raise UserError("الطابعة مشغولة الآن، أعد المحاولة بعد قليل", "Imprimante occupée, réessayez dans un instant", 503)
        if status >= 0x400:
            raise UserError(f"رفضت الطابعة الملف (IPP 0x{status:04x})", f"L'imprimante a refusé le document (IPP 0x{status:04x})", 502)
        self._watch(r.get("job-id", [0])[0])

    def _watch(self, job, seconds=6):
        """يكشف المهمة التي ألغتها الطابعة فور استلامها."""
        end = time.monotonic() + seconds
        while job and time.monotonic() < end:
            try:
                _, a = self.call(build(GET_JOB, self.uri, _attr(INT, "job-id", job)))
            except (Offline, OSError):
                return
            state = a.get("job-state", [9])[0]
            if state in (7, 8):
                why = ", ".join(str(x) for x in a.get("job-state-reasons", []))
                raise UserError(f"ألغت الطابعة المهمة ({why})", f"L'imprimante a annulé la tâche ({why})", 502)
            if state == 9:
                return
            time.sleep(1)


# ---------------------------------------------------------------- البحث في الشبكة
def _dns_name(data, pos):
    parts, end, hops = [], None, 0
    while True:
        n = data[pos]
        if n >= 0xC0:
            end = end or pos + 2
            pos = ((n & 0x3F) << 8) | data[pos + 1]
            hops += 1
            if hops > 40:
                raise ValueError("loop")
        elif n == 0:
            return ".".join(parts), end or pos + 1
        else:
            parts.append(data[pos + 1:pos + 1 + n].decode("utf-8", "replace"))
            pos += 1 + n


def parse_mdns(data):
    """[(المنفذ، المسار)] لخدمات IPP المعلنة في الرد."""
    qd, an, ns, ar = struct.unpack(">4H", data[4:12])
    pos, names, ports, paths = 12, [], {}, {}
    for _ in range(qd):
        pos = _dns_name(data, pos)[1] + 4
    for _ in range(an + ns + ar):
        name, pos = _dns_name(data, pos)
        kind, _cls, _ttl, n = struct.unpack(">HHIH", data[pos:pos + 10])
        pos += 10
        if kind == 12 and name.lower() == "_ipp._tcp.local":
            names.append(_dns_name(data, pos)[0])
        elif kind == 33:
            ports[name] = struct.unpack(">H", data[pos + 4:pos + 6])[0]
        elif kind == 16:
            i = pos
            while i < pos + n:
                item = data[i + 1:i + 1 + data[i]].decode("utf-8", "replace")
                if item.lower().startswith("rp="):
                    paths[name] = item[3:]
                i += 1 + data[i]
        pos += n
    return [(ports.get(x, 631), paths.get(x, "ipp/print")) for x in names]


def search(local_ips, seconds=2.5):
    """{(العنوان، المنفذ، المسار)}: ما أجاب عبر mDNS، مع بوابة كل شبكة (الطابعة نفسها في وضع DIRECT)."""
    query = struct.pack(">6H", 0, 0, 1, 0, 0, 0) + b"\x04_ipp\x04_tcp\x05local\0" + struct.pack(">HH", 12, 0x8001)
    socks, found = [], set()
    for ip in local_ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except OSError:
            continue
        try:
            s.bind((ip, 0))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            s.sendto(query, ("224.0.0.251", 5353))
            socks.append(s)
        except OSError:
            s.close()
        if ip.startswith(("192.168.", "10.", "172.")):
            found.add((ip.rsplit(".", 1)[0] + ".1", 631, "ipp/print"))
    end = time.monotonic() + seconds
    try:
        while socks and time.monotonic() < end:
            for s in select.select(socks, [], [], max(0, end - time.monotonic()))[0]:
                try:
                    data, (host, _) = s.recvfrom(9000)
                    found |= {(host, port, path) for port, path in parse_mdns(data)}
                except (OSError, ValueError, IndexError, struct.error):
                    continue
    finally:
        for s in socks:
            s.close()
    return {f for f in found if f[0] not in local_ips}


class Registry:
    """طابعات الواي فاي المعروفة. تبقى محفوظة وهي مطفأة، ويتبعها البرنامج إن تغيّر عنوانها."""

    def __init__(self, path, local_ips):
        self.path, self.local_ips = path, local_ips
        self.items, self._lock, self._scan, self._last = {}, threading.Lock(), threading.Lock(), -1e9
        try:
            with open(path, encoding="utf-8") as f:
                for d in json.load(f):
                    self.items[d["label"]] = Printer(**d)
        except (OSError, ValueError, TypeError, KeyError):
            self.items = {}

    def names(self):
        with self._lock:
            return list(self.items)

    def get(self, label):
        with self._lock:
            return self.items.get(label)

    def add(self, p):
        """يسأل الطابعة عن اسمها ومعرّفها ثم يحفظها."""
        a = p.attrs(fresh=True)
        p.uid = str(a.get("printer-uuid", [f"{p.host}:{p.port}/{p.path}"])[0])
        model = str((a.get("printer-make-and-model") or a.get("printer-name") or ["Printer"])[0]).strip()[:60]
        with self._lock:
            old = next((x for x in self.items.values() if x.uid == p.uid), None)
            p.label = old.label if old else model + SUFFIX
            if not old and p.label in self.items:
                p.label = f"{model} {p.uid[-4:]}{SUFFIX}"
            changed = not old or old.save() != p.save()
            self.items[p.label] = p
            data = [x.save() for x in self.items.values()]
        if changed:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                with open(self.path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
            except OSError:
                pass

    def scan(self):
        with self._scan:
            def check(where):
                try:
                    self.add(Printer(*where))
                except (Offline, OSError, ValueError):
                    pass
            threads = [threading.Thread(target=check, args=(w,), daemon=True) for w in search(self.local_ips())]
            for t in threads:
                t.start()
            for t in threads:
                t.join(6)
            self._last = time.monotonic()

    def refresh(self, every=30):
        """بحث في الخلفية، لا يؤخر الصفحة."""
        if time.monotonic() - self._last > every and not self._scan.locked():
            threading.Thread(target=self.scan, daemon=True).start()

    def online(self, label):
        """الطابعة وهي مستجيبة؛ يبحث عنها إن تغيّر عنوانها."""
        for again in (True, False):
            p = self.get(label)
            try:
                p.attrs()
                return p
            except (Offline, OSError) as e:
                if again:
                    self.scan()
                    continue
                raise UserError("الطابعة غير موجودة على الشبكة. شغّلها، وصِل الكمبيوتر بشبكة الواي فاي نفسها أو بشبكة الطابعة (DIRECT-...)",
                                "Imprimante introuvable sur le réseau. Allumez-la et reliez le PC au même Wi-Fi, ou au Wi-Fi de l'imprimante (DIRECT-...)",
                                503) from e
