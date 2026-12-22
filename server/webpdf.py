"""تحويل النصوص والروابط المشتركة من الهاتف إلى PDF بواسطة Edge (أو Chrome) دون نافذة."""
import html
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from layout import UserError

TIMEOUT = 50
_lock = threading.Lock()  # متصفح واحد في كل مرة

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<style>@page{{size:A4;margin:18mm}}body{{margin:0;font:13pt/1.7 "Segoe UI",Tahoma,sans-serif}}
p{{margin:0;min-height:1.7em;white-space:pre-wrap;overflow-wrap:anywhere;orphans:2;widows:2;text-align:start}}</style>
</head><body>{}</body></html>"""


def is_link(text):
    return re.fullmatch(r"https?://\S+", text.strip(), re.I) is not None


def decode(data):
    """ملف نصي: UTF-8 أو UTF-16، وإلا ترميز ويندوز المحلي."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("mbcs" if os.name == "nt" else "cp1256", "replace")


def check_link(url):
    """يقبل مواقع الإنترنت العامة فقط، ويرجع (المضيف، العنوان) لتثبيتهما في المتصفح."""
    bad = UserError("الرابط غير صالح", "Lien non valide")
    try:
        u = urlsplit(url)
        host, port = u.hostname, u.port or (443 if u.scheme.lower() == "https" else 80)
    except ValueError:
        raise bad from None
    if u.scheme.lower() not in ("http", "https") or not host or u.username or u.password:
        raise bad
    try:
        host = host.encode("idna").decode()
        found = [i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        raise UserError("تعذّر الوصول إلى الموقع", "Site introuvable", 502) from None
    if not found or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found):
        raise UserError("لا يمكن طباعة روابط الشبكة المحلية", "Les liens du réseau local ne sont pas acceptés")
    v4 = [a for a in found if ":" not in a]
    return host, (v4 or [f"[{found[0]}]"])[0]


def find_browser():
    roots = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    for tail in (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"):
        for r in roots:
            if r and os.path.isfile(os.path.join(r, tail)):
                return os.path.join(r, tail)
    raise UserError("يلزم Microsoft Edge أو Chrome على الكمبيوتر", "Microsoft Edge ou Chrome est requis sur le PC", 500)


def _run(address, out, extra=()):
    browser = find_browser()
    fail = UserError("تعذّر تحويل الصفحة إلى PDF. نزّل الملف وشاركه، أو احفظ الصفحة PDF من Chrome ثم شاركها",
                     "Conversion en PDF impossible. Téléchargez le fichier et partagez-le, ou enregistrez la page en PDF dans Chrome", 502)
    with _lock:
        profile = tempfile.mkdtemp(prefix="wifi_print_web_")
        try:
            p = subprocess.Popen(
                [browser, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                 "--disable-extensions", "--disable-sync", "--mute-audio", f"--user-data-dir={profile}",
                 "--no-pdf-header-footer", "--timeout=20000", *extra, f"--print-to-pdf={out}", address],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=0x08000000 if os.name == "nt" else 0)
            # msedge.exe قد يسلّم العمل لعملية أخرى ويعود فورًا، فننتظر الملف نفسه
            end = time.monotonic() + TIMEOUT
            while not _complete(out):
                if time.monotonic() > end or (p.poll() or 0) != 0:
                    _kill(profile)
                    raise fail
                time.sleep(0.15)
        finally:
            for _ in range(20):  # المتصفح يحرّر مجلده بعد لحظات
                shutil.rmtree(profile, ignore_errors=True)
                if not os.path.exists(profile):
                    break
                time.sleep(0.25)


def _complete(path):
    try:
        with open(path, "rb") as f:
            f.seek(max(0, os.path.getsize(path) - 64))
            return b"%%EOF" in f.read()
    except OSError:
        return False


def _kill(profile):
    """يوقف المتصفح الذي شغّلناه نحن فقط، ويعرفه من مجلده المؤقت الفريد."""
    if os.name != "nt":
        return
    name = os.path.basename(profile)
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' OR Name='chrome.exe'\" | "
         f"Where-Object {{ $_.CommandLine -like '*{name}*' }} | "
         "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
        creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)


def link_to_pdf(url, out):
    url = url.strip()
    host, ip = check_link(url)
    _run(url, out, [f"--host-resolver-rules=MAP {host} {ip}"])


def text_to_pdf(text, out):
    if not text.strip():
        raise UserError("النص فارغ", "Le texte est vide")
    # dir=auto لكل فقرة: العربية من اليمين والفرنسية من اليسار
    body = "".join(f'<p dir="auto">{html.escape(line)}</p>' for line in text.replace("\r\n", "\n").split("\n"))
    page = out + ".html"
    try:
        with open(page, "w", encoding="utf-8") as f:
            f.write(PAGE.format(body))
        _run(Path(page).as_uri(), out)
    finally:
        if os.path.exists(page):
            os.remove(page)
