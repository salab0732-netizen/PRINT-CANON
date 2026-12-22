"""طلبات الإنترنت للروابط المشتركة: ملفات PDF والصور المباشرة، والمواقع التي تمنع البرامج الآلية."""
import http.client
import io
import os
import socket
import ssl
from urllib.parse import unquote, urljoin, urlsplit

from layout import UserError
from webpdf import check_link

TIMEOUT, MAX_FILE = 15, 40_000_000
EXT = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}
FILES = ("application/pdf", "application/octet-stream", "image/")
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
        c.request("GET", path, headers={"User-Agent": "Mozilla/5.0 (compatible; WiFiPrint)", "Accept": "*/*"})
        r = c.getresponse()
        if r.status in (301, 302, 303, 307, 308):
            return urljoin(url, r.getheader("Location") or ""), r.status, r.headers, b""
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


def direct_file(url):
    """(البيانات، الامتداد، الاسم) إن كان الرابط ملف PDF أو صورة، وNone إن كان صفحة عادية يفتحها Edge."""
    url = url.strip()
    try:
        for _ in range(8):
            nxt, status, headers, data = request(
                url, MAX_FILE, lambda s, t: s == 200 and t.startswith(FILES))
            if nxt is None:
                break
            url = nxt
        else:
            return None
    except UserError:
        raise
    except Exception:  # noqa: BLE001 — يحاول Edge
        return None
    if (headers.get("cf-mitigated") or "").lower() == "challenge":
        raise UserError(*BLOCKED, 502)
    if not data:
        return None
    name = unquote(os.path.basename(urlsplit(url).path)) or urlsplit(url).hostname
    if b"%PDF-" in data[:1024]:
        return data, ".pdf", name
    try:
        return data, image_ext(data), name
    except Exception:  # noqa: BLE001
        return None
