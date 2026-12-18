"""
WiFi Print Server — طباعة من الهاتف عبر الواي فاي إلى طابعة موصولة بالكمبيوتر (Windows)
شغّله على الكمبيوتر، ثم افتح العنوان الظاهر من متصفح الهاتف.
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid

from urllib.parse import urlencode

from flask import Flask, jsonify, render_template_string, request

PORT = 8765
MAX_MB = 50
ALLOWED = {".pdf", ".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tif", ".tiff", ".doc", ".docx"}
PREFERRED_PRINTER_HINT = "6030"  # يختار طابعة Canon LBP6030 تلقائيًا

INTERACTIVE = sys.stdout is not None  # False عند التشغيل المخفي (pythonw)
if sys.stdout is None:  # التشغيل المخفي (pythonw)
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

IS_WINDOWS = sys.platform.startswith("win")
if getattr(sys, "frozen", False):  # عند التشغيل كملف exe
    HERE = os.path.dirname(sys.executable)
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.environ.get("APPDATA", HERE), "WiFiPrint")  # الإعدادات و pin.txt
TMP_DIR = os.path.join(tempfile.gettempdir(), "wifi_print")
os.makedirs(TMP_DIR, exist_ok=True)

def read_pin():
    for folder in (HERE, DATA_DIR):
        try:
            pin = open(os.path.join(folder, "pin.txt"), encoding="utf-8").read().strip()
            if pin:
                return pin
        except OSError:
            continue
    return ""


app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_MB * 1024 * 1024

if IS_WINDOWS:
    import win32print  # pip install pywin32


# ---------------------------------------------------------------- الطابعات
def list_printers():
    if not IS_WINDOWS:
        return ["Canon LBP6030/6040/6018L (تجريبي)"], "Canon LBP6030/6040/6018L (تجريبي)"
    flags = win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS
    names = [p[2] for p in win32print.EnumPrinters(flags)]
    default = win32print.GetDefaultPrinter() if names else ""
    for n in names:
        if PREFERRED_PRINTER_HINT in n:
            default = n
            break
    return names, default


# ---------------------------------------------------------------- الطباعة
def find_sumatra():
    candidates = [
        os.path.join(HERE, "SumatraPDF.exe"),
        shutil.which("SumatraPDF") or "",
        r"C:\Program Files\SumatraPDF\SumatraPDF.exe",
        r"C:\Program Files (x86)\SumatraPDF\SumatraPDF.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\SumatraPDF\SumatraPDF.exe"),
    ]
    return next((c for c in candidates if c and os.path.isfile(c)), None)


def print_with_sumatra(path, printer, copies, pages, fit):
    exe = find_sumatra()
    if not exe:
        return False
    settings = []
    if pages:
        settings.append(pages)
    if copies > 1:
        settings.append(f"{copies}x")
    settings.append("fit" if fit else "noscale")
    cmd = [exe, "-print-to", printer, "-print-settings", ",".join(settings), "-silent", path]
    subprocess.run(cmd, check=True, timeout=180)
    return True


def print_word(path, printer, copies):
    import win32com.client  # يحتاج Microsoft Word مثبتًا

    word = win32com.client.Dispatch("Word.Application")
    word.Visible = False
    try:
        word.ActivePrinter = printer
        doc = word.Documents.Open(path, ReadOnly=True)
        doc.PrintOut(Copies=copies, Background=False)
        doc.Close(False)
    finally:
        word.Quit()


def parse_pages(spec, total):
    """'1-3,5' -> [0,1,2,4] (فهارس تبدأ من 0). فارغ = كل الصفحات."""
    if not spec:
        return list(range(total))
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        try:
            lo = int(a) if a else 1
            hi = int(b) if b else (lo if "-" not in part else total)
        except ValueError:
            continue
        out += [i - 1 for i in range(lo, hi + 1) if 1 <= i <= total]
    return out or list(range(total))


def load_pages(path, ext, pages):
    """يرجع قائمة صور PIL جاهزة للطباعة."""
    from PIL import Image, ImageOps

    if ext == ".pdf":
        import pymupdf as fitz  # pip install pymupdf

        doc = fitz.open(path)
        imgs = []
        for i in parse_pages(pages, len(doc)):
            pix = doc[i].get_pixmap(dpi=200, alpha=False)
            imgs.append(Image.frombytes("RGB", (pix.width, pix.height), pix.samples))
        doc.close()
        return imgs

    img = Image.open(path)
    img = ImageOps.exif_transpose(img)  # يصحح اتجاه صور الهاتف
    return [img.convert("RGB")]


def print_images(images, printer, copies, fit, title):
    import win32con
    import win32ui
    from PIL import ImageWin

    hdc = win32ui.CreateDC()
    hdc.CreatePrinterDC(printer)
    pw = hdc.GetDeviceCaps(win32con.HORZRES)
    ph = hdc.GetDeviceCaps(win32con.VERTRES)
    dpi = hdc.GetDeviceCaps(win32con.LOGPIXELSX)
    hdc.StartDoc(title)
    try:
        for _ in range(copies):
            for img in images:
                if (img.width > img.height) != (pw > ph):
                    img = img.rotate(90, expand=True)  # يدوّر ليناسب اتجاه الورقة
                scale = min(pw / img.width, ph / img.height)
                if not fit:  # الحجم الطبيعي (96 نقطة/بوصة) دون تكبير
                    scale = min(scale, dpi / 96.0)
                w, h = int(img.width * scale), int(img.height * scale)
                x, y = (pw - w) // 2, (ph - h) // 2
                hdc.StartPage()
                ImageWin.Dib(img).draw(hdc.GetHandleOutput(), (x, y, x + w, y + h))
                hdc.EndPage()
        hdc.EndDoc()
    except Exception:
        hdc.AbortDoc()
        raise
    finally:
        hdc.DeleteDC()


def print_file(path, printer, copies, pages, fit):
    ext = os.path.splitext(path)[1].lower()
    if not IS_WINDOWS:
        return f"[تجريبي] كان سيُطبع {os.path.basename(path)} على {printer} ({copies} نسخة)"

    if ext in (".doc", ".docx"):
        print_word(path, printer, copies)
        return "تم إرسال المستند للطابعة"

    images = load_pages(path, ext, pages)
    print_images(images, printer, copies, fit, "WiFi Print")
    return f"تم إرسال {len(images)} صفحة للطابعة"


# ---------------------------------------------------------------- الصفحة
PAGE = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>طباعة عن بعد</title>
<style>
  *{box-sizing:border-box}
  body{font-family:system-ui,Tahoma,sans-serif;margin:0;background:#f2f4f7;color:#1c2330}
  header{background:#1f6feb;color:#fff;padding:18px;text-align:center;font-size:20px;font-weight:700}
  main{max-width:480px;margin:16px auto;padding:0 14px}
  .card{background:#fff;border-radius:14px;padding:16px;box-shadow:0 1px 4px #0001;margin-bottom:14px}
  label{display:block;font-size:14px;margin:12px 0 6px;color:#556}
  select,input[type=number],input[type=text]{width:100%;padding:12px;border:1px solid #cfd6e0;border-radius:10px;font-size:16px;background:#fff}
  .pick{display:block;text-align:center;border:2px dashed #1f6feb;color:#1f6feb;border-radius:12px;padding:26px 10px;font-size:17px;cursor:pointer}
  .pick.has{background:#e8f0fe;border-style:solid}
  input[type=file]{display:none}
  .row{display:flex;gap:10px}.row>div{flex:1}
  .chk{display:flex;align-items:center;gap:8px;margin-top:14px;font-size:15px}
  button{width:100%;padding:15px;margin-top:16px;border:0;border-radius:12px;background:#1f6feb;color:#fff;font-size:18px;font-weight:700}
  button:disabled{background:#9db7e6}
  #msg{margin-top:14px;padding:12px;border-radius:10px;display:none;font-size:15px}
  .ok{background:#e6f6ea;color:#14692b}.err{background:#fdeaea;color:#a12626}
</style>
</head>
<body>
<header>🖨️ الطباعة من الهاتف</header>
<main>
 <form id="f" class="card">
  <label class="pick" id="pick" for="file">اضغط لاختيار ملف (PDF / صورة / Word)</label>
  <input type="file" id="file" name="file" accept=".pdf,.jpg,.jpeg,.png,.bmp,.gif,.tif,.tiff,.doc,.docx,image/*,application/pdf">

  {% if need_pin %}<label>رمز PIN</label><input type="text" name="pin" id="pin" inputmode="numeric" autocomplete="off">{% endif %}

  <label>الطابعة</label>
  <select name="printer">
   {% for p in printers %}<option value="{{p}}" {{'selected' if p==default else ''}}>{{p}}</option>{% endfor %}
  </select>

  <div class="row">
   <div><label>عدد النسخ</label><input type="number" name="copies" value="1" min="1" max="50"></div>
   <div><label>صفحات (اختياري)</label><input type="text" name="pages" placeholder="مثال: 1-3"></div>
  </div>
  <div class="chk"><input type="checkbox" name="fit" id="fit" checked><label for="fit" style="margin:0">ملاءمة الحجم مع الورقة</label></div>

  <button id="go" type="submit">طباعة</button>
  <div id="msg"></div>
 </form>
</main>
<script>
const pinEl=document.getElementById('pin');if(pinEl){try{pinEl.value=localStorage.getItem('pin')||''}catch(e){}}
const f=document.getElementById('f'),file=document.getElementById('file'),pick=document.getElementById('pick'),
      go=document.getElementById('go'),msg=document.getElementById('msg');
file.onchange=()=>{pick.textContent=file.files[0]?('📄 '+file.files[0].name):'اضغط لاختيار ملف';pick.classList.toggle('has',!!file.files[0])};
function show(t,ok){msg.textContent=t;msg.className=ok?'ok':'err';msg.style.display='block'}
f.onsubmit=async e=>{
  e.preventDefault();
  if(!file.files[0]){show('اختر ملفًا أولًا',false);return}
  if(pinEl){try{localStorage.setItem('pin',pinEl.value)}catch(e){}}
  go.disabled=true;go.textContent='جارٍ الإرسال…';msg.style.display='none';
  try{
    const r=await fetch('/print',{method:'POST',body:new FormData(f)});
    const j=await r.json();
    show(j.message,j.ok);
  }catch(x){show('تعذّر الاتصال بالكمبيوتر',false)}
  go.disabled=false;go.textContent='طباعة';
};
</script>
</body></html>"""


@app.get("/")
def index():
    printers, default = list_printers()
    return render_template_string(PAGE, printers=printers, default=default, need_pin=bool(read_pin()))


@app.post("/print")
def do_print():
    pin = read_pin()
    if pin and request.form.get("pin", "").strip() != pin:
        return jsonify(ok=False, message="رمز PIN غير صحيح"), 403

    up = request.files.get("file")
    if not up or not up.filename:
        return jsonify(ok=False, message="لم يتم اختيار ملف"), 400

    ext = os.path.splitext(up.filename)[1].lower()
    if ext not in ALLOWED:
        return jsonify(ok=False, message=f"نوع الملف {ext or ''} غير مدعوم"), 400

    printers, default = list_printers()
    printer = request.form.get("printer") or default
    if printer not in printers:
        return jsonify(ok=False, message="الطابعة غير موجودة"), 400

    try:
        copies = max(1, min(50, int(request.form.get("copies", 1))))
    except ValueError:
        copies = 1
    pages = "".join(c for c in request.form.get("pages", "") if c.isdigit() or c in ",-")
    fit = request.form.get("fit") is not None

    path = os.path.join(TMP_DIR, uuid.uuid4().hex + ext)  # اسم عشوائي، لا نستخدم اسم المستخدم
    up.save(path)
    try:
        message = print_file(path, printer, copies, pages, fit)
        return jsonify(ok=True, message="✅ " + message)
    except subprocess.CalledProcessError:
        return jsonify(ok=False, message="فشلت الطباعة (SumatraPDF أعاد خطأ)"), 500
    except Exception as e:  # noqa: BLE001
        return jsonify(ok=False, message=f"خطأ: {e}"), 500
    finally:
        # نمهل الطابعة لحظة قبل الحذف لأن بعض البرامج تقرأ الملف بعد رجوع الأمر
        import threading

        threading.Timer(60, lambda: os.path.exists(path) and os.remove(path)).start()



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
<header>🖨️ ربط الهاتف بالكمبيوتر</header>
<div class="card">
 <div class="qr">{{ svg|safe }}</div>
 <ol>
  <li>افتح تطبيق <b>Print Canon</b> على الهاتف.</li>
  <li>اضغط القائمة ⋮ ← «تغيير عنوان الكمبيوتر» ← «مسح QR».</li>
  <li>وجّه الكاميرا إلى الرمز من مسافة 20–30 سم، وقلّل إضاءة الانعكاس على الشاشة.</li>
 </ol>
 <p>العناوين: {% for h in hosts %}<code>{{h}}:{{port}}</code> {% endfor %}</p>
 {% if pin %}<p>رمز PIN مُضمَّن في الرمز.</p>{% endif %}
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


@app.get("/qr")
def qr_page():
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return "هذه الصفحة تُفتح من الكمبيوتر نفسه فقط", 403
    import segno

    all_hosts = lan_first(local_ips())
    lan = [h for h in all_hosts if h.startswith(("192.168.", "10.", "172."))]
    hosts = (lan or all_hosts)[:2]  # عناوين قليلة = رمز أبسط وأسهل في المسح
    params = {"h": ",".join(hosts), "p": PORT}
    if read_pin():
        params["pin"] = read_pin()
    payload = "printcanon://c?" + urlencode(params, safe=",")
    svg = segno.make(payload, error="l").svg_inline(scale=10, border=4, dark="#000", light="#fff")
    return render_template_string(QR_PAGE, svg=svg, hosts=hosts, port=PORT, pin=bool(read_pin()))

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


# ---------------------------------------------------------------- التشغيل في الخلفية (أيقونة بجانب الساعة)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "WiFiPrint"
_mutex = None


def run_command():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pythonw}" "{os.path.abspath(__file__)}"'


def autostart_value():
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, RUN_NAME)[0]
    except OSError:
        return None


def set_autostart(on):
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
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
    app.run(host="0.0.0.0", port=PORT, threaded=True, use_reloader=False)


def tray_main():
    global _mutex
    import threading

    import win32api
    import win32event
    import winerror

    # نسخة واحدة فقط: لو كان يعمل بالفعل نفتح صفحة الربط ونخرج
    _mutex = win32event.CreateMutex(None, False, "WiFiPrint_Print_Canon")
    if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
        open_qr_page()
        return

    os.makedirs(DATA_DIR, exist_ok=True)
    flag = os.path.join(DATA_DIR, "first_run.flag")
    first = not os.path.exists(flag)
    if first:  # أول تشغيل: فعّل التشغيل مع ويندوز وافتح صفحة الربط
        set_autostart(True)
        open(flag, "w").write("1")
        threading.Timer(2.0, open_qr_page).start()
    elif autostart_value() is not None and autostart_value() != run_command():
        set_autostart(True)  # الملف انتقل لمكان آخر: صحّح المسار

    threading.Thread(target=run_server, daemon=True).start()

    try:
        import pystray

        def toggle_auto(icon, item):
            set_autostart(autostart_value() is None)

        def open_settings(icon, item):
            os.startfile(DATA_DIR)

        def quit_app(icon, item):
            icon.stop()

        menu = pystray.Menu(
            pystray.MenuItem("ربط هاتف (رمز QR)", lambda i, it: open_qr_page(), default=True),
            pystray.MenuItem("التشغيل مع ويندوز", toggle_auto, checked=lambda item: autostart_value() is not None),
            pystray.MenuItem("مجلد الإعدادات (PIN)", open_settings),
            pystray.MenuItem("خروج", quit_app),
        )
        icon = pystray.Icon("WiFiPrint", make_tray_icon(), "Print Canon — يعمل في الخلفية", menu)

        def setup(ic):
            ic.visible = True
            if first:
                try:
                    ic.notify("البرنامج يعمل في الخلفية. اضغط الأيقونة لربط الهاتف.", "Print Canon")
                except Exception:  # noqa: BLE001
                    pass

        icon.run(setup)
    except Exception:  # noqa: BLE001
        threading.Event().wait()  # بدون أيقونة: يبقى الخادم يعمل
    os._exit(0)


def console_main():
    print("=" * 50)
    print("Open one of these addresses in the phone browser:")
    for ip in local_ips():
        print(f"   http://{ip}:{PORT}")
    print("=" * 50)
    if INTERACTIVE:
        import threading

        threading.Timer(1.5, open_qr_page).start()
    run_server()


if __name__ == "__main__":
    if IS_WINDOWS and "--console" not in sys.argv:
        tray_main()
    else:
        console_main()
