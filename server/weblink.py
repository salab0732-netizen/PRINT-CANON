"""طلبات الإنترنت للروابط المشتركة: ملفات PDF والصور المباشرة، والمواقع التي تمنع البرامج الآلية."""
import http.client
import io
import os
import re
import socket
import ssl
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from layout import UserError
from webpdf import check_link

TIMEOUT, MAX_FILE = 15, 40_000_000
BLOCKED_CODE = 424  # يفتح تطبيق الهاتف الموقع في متصفح داخلي
EXT = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}
FILES = ("application/pdf", "application/octet-stream", "image/", "text/html")
BLOCKED = ("هذا الموقع لا يسمح للبرامج بفتح صفحاته. اطبعها من متصفحك: في Chrome ⋮ ← مشاركة ← طباعة ← اختر طابعتك. "
           "أو نزّل الملف من الموقع وشاركه",
           "Ce site n'autorise pas l'ouverture automatique. Imprimez depuis votre navigateur : dans Chrome ⋮ → Partager → "
           "Imprimer → choisissez votre imprimante. Ou téléchargez le fichier et partagez-le")


def request(url, limit, want=lambda status, ctype: status == 200):
    """طلب واحد: (رابط التحويل أو None، الحالة، الترويسات، البيانات). لا تُقرأ البيانات إلا إن وافق want.
    يتصل بالعنوان الذي فُحص نفسه، فلا يصل إلى الشبكة المحلية."""
    host, ip = check_link(url)
    u = urlsplit(url)
    secure = u.scheme.lower() == "https"
    port = u.port or (443 if secure else 80)
    c = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
    try:
        c.sock = socket.create_connection((ip.strip("[]"), port), TIMEOUT)
        if secure:
            c.sock = ssl.create_default_context().wrap_socket(c.sock, server_hostname=host)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        c.request("GET", quote(path, safe="%/:=&?~#+!$,;'@()*[]"), headers={"User-Agent": "Mozilla/5.0 (compatible; WiFiPrint)", "Accept": "*/*"})
        r = c.getresponse()
        if r.status in (301, 302, 303, 307, 308):
            to = r.getheader("Location") or ""
            try:
                to = to.encode("latin-1").decode("utf-8")  # http.client يقرأ الترويسات latin-1
            except UnicodeError:
                pass
            return urljoin(url, to), r.status, r.headers, b""
        data = b""
        if want(r.status, (r.getheader("Content-Type") or "").lower()):
            data = r.read(limit + 1)
            if len(data) > limit:
                raise UserError("الملف كبير جدًا", "Fichier trop volumineux", 413)
        return None, r.status, r.headers, data
    finally:
        c.close()


def image_ext(data):
    """امتداد الصورة، أو خطأ إن لم تكن صورة سليمة مدعومة."""
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        ext = EXT[img.format]
        img.verify()
    return ext


class _Embedded(HTMLParser):
    """ملفات PDF التي تعرضها الصفحة داخلها، لا الروابط العادية في القوائم."""

    def __init__(self, base):
        super().__init__()
        self.base, self.found = base, []

    def handle_starttag(self, tag, attrs):
        if tag not in ("iframe", "embed", "object"):
            return
        a = dict(attrs)
        for k in ("src", "data", "data-src", "data-lazy-src"):
            if a.get(k):
                self._add(urljoin(self.base, a[k].strip()))

    def _add(self, url):
        try:
            u = urlsplit(url)
            q = parse_qs(u.query)
        except ValueError:
            return
        for k in ("file", "url", "src", "pdf"):
            for v in q.get(k, []):
                if re.search(r"\.pdf($|[?#])", v, re.I):
                    self.found.append(urljoin(url, v))
        if u.path.lower().endswith(".pdf"):
            self.found.append(url)
        drive = re.fullmatch(r"/file/d/([\w-]+)/preview", u.path)
        if drive and u.hostname == "drive.google.com":
            self.found.append("https://drive.google.com/uc?export=download&id=" + drive[1])


def embedded_pdf(page, base):
    p = _Embedded(base)
    p.feed(page)
    return p.found[0] if p.found else None


def _follow(url):
    for _ in range(8):
        nxt, status, headers, data = request(url, MAX_FILE, lambda s, t: s == 200 and t.startswith(FILES))
        if nxt is None:
            if status in (401, 403, 429) or status >= 500 or (headers.get("cf-mitigated") or "").lower() == "challenge":
                raise UserError(*BLOCKED, BLOCKED_CODE)
            return url, (headers.get("Content-Type") or "").lower(), data
        url = nxt
    raise OSError("too many redirects")


def direct_file(url):
    """(البيانات، الامتداد، الاسم) إن كان الرابط ملف PDF أو صورة، أو صفحة تعرض ملف PDF داخلها.
    None إن كان صفحة عادية يفتحها Edge."""
    try:
        url, ctype, data = _follow(url.strip())
        if ctype.startswith("text/html"):
            inner = embedded_pdf(data.decode("utf-8", "replace"), url)
            if not inner:
                return None
            url, ctype, data = _follow(inner)
    except UserError as e:
        if e.code == 413:
            return None
        raise
    except Exception:  # noqa: BLE001 — يحاول Edge
        return None
    name = unquote(os.path.basename(urlsplit(url).path)) or urlsplit(url).hostname
    if b"%PDF-" in data[:1024]:
        return data, ".pdf", name
    try:
        return data, image_ext(data), name
    except Exception:  # noqa: BLE001
        return None
