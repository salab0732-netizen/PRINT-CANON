"""روابط Pinterest: زر «مشاركة» يرسل رابط الدبوس لا الصورة، فنجلب صورته الأصلية لطباعتها."""
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

import weblink
from layout import UserError

MAX_PAGE, MAX_IMAGE = 5_000_000, 40_000_000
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
    nxt, status, _, data = weblink.request(url, limit)
    if nxt is None and status != 200:
        raise OSError(f"HTTP {status}")
    return nxt, data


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
                return data, weblink.image_ext(data)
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
