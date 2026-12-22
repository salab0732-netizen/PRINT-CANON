"""روابط Pinterest: زر «مشاركة» يرسل رابط الدبوس لا الصورة، فنجلب صورته الأصلية لطباعتها."""
import http.client
import io
import re
import socket
import ssl
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from layout import UserError
from webpdf import check_link

MAX_PAGE, MAX_IMAGE, TIMEOUT = 5_000_000, 40_000_000, 15
EXT = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}
SITE = re.compile(r"(?:pin\.it|(?:[a-z0-9-]+\.)*pinterest\.(?:com|[a-z]{2}|com?\.[a-z]{2}))", re.I)
IMAGES = re.compile(r"(?:[a-z0-9-]+\.)*pinimg\.com", re.I)


def _host(url):
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def find_pin(text):
    """رابط Pinterest داخل النص المشترك (مثل «Take a look! https://pin.it/x»)، أو None."""
    links = re.findall(r"https?://[^\s<>\"]+", text, re.I)
    if len(links) != 1 or len(text) > 2000 or not SITE.fullmatch(_host(links[0])):
        return None
    return links[0]


def _open(url, limit):
    """طلب واحد دون تحويل. يتصل بالعنوان الذي فُحص نفسه، فلا يصل إلى الشبكة المحلية."""
    host, ip = check_link(url)
    u = urlsplit(url)
    secure = u.scheme.lower() == "https"
    port = u.port or (443 if secure else 80)
    c = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
    try:
        s = socket.create_connection((ip.strip("[]"), port), TIMEOUT)
        c.sock = s
        if secure:
            c.sock = ssl.create_default_context().wrap_socket(s, server_hostname=host)
        path = (u.path or "/") + ("?" + u.query if u.query else "")
        c.request("GET", path, headers={"User-Agent": "Mozilla/5.0 (compatible; WiFiPrint)", "Accept": "*/*"})
        r = c.getresponse()
        if r.status in (301, 302, 303, 307, 308):
            return urljoin(url, r.getheader("Location") or ""), b""
        if r.status != 200:
            raise OSError(f"HTTP {r.status}")
        data = r.read(limit + 1)
        if len(data) > limit:
            raise OSError("too big")
        return None, data
    finally:
        c.close()


def fetch(url, limit, allowed):
    for _ in range(8):
        if not allowed.fullmatch(_host(url)):
            raise OSError("unexpected site")
        url, data = _open(url, limit)
        if url is None:
            return data
    raise OSError("too many redirects")


class _Meta(HTMLParser):
    image = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta" and not self.image and "og:image" in (a.get("property"), a.get("name")):
            self.image = a.get("content")


def image_url(page):
    m = _Meta()
    m.feed(page)
    return m.image if m.image and IMAGES.fullmatch(_host(m.image)) else None


def _check_image(data):
    from PIL import Image

    with Image.open(io.BytesIO(data)) as img:
        ext = EXT[img.format]
        img.verify()
    return ext


def download(url):
    """يرجع (بيانات الصورة، الامتداد)."""
    try:
        found = image_url(fetch(url, MAX_PAGE, SITE).decode("utf-8", "replace"))
        if not found:
            raise OSError("no image")
        big = re.sub(r"(pinimg\.com)/\d+x\d*/", r"\1/originals/", found)
        last = None
        for u in dict.fromkeys((big, found)):  # الأصلية أوضح في الطباعة، وليست متاحة دائمًا
            try:
                data = fetch(u, MAX_IMAGE, IMAGES)
                return data, _check_image(data)
            except Exception as e:  # noqa: BLE001
                last = e
        raise last
    except UserError:
        raise
    except Exception as e:  # noqa: BLE001
        raise UserError(
            "تعذّر جلب الصورة من Pinterest. في Pinterest اضغط ⋯ ثم «تنزيل الصورة»، وشاركها من المعرض",
            "Image Pinterest introuvable. Dans Pinterest : ⋯ → « Télécharger l'image », puis partagez-la depuis la galerie",
            502) from e
