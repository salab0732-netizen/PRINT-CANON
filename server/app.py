"""
WiFi Print Server — طباعة من الهاتف عبر الواي فاي إلى طابعة موصولة بالكمبيوتر (Windows)
شغّله على الكمبيوتر، ثم افتح العنوان الظاهر من متصفح الهاتف.
"""
import os
import shutil
import socket
import sys
import tempfile
import uuid

from urllib.parse import urlencode

from flask import Flask, jsonify, render_template_string, request

PORT = 8765
APP_VERSION = "1.4.0"
REPO = "salab0732-netizen/PRINT-CANON"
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
DM_ORIENTATION, DM_PAPERSIZE, DM_DEFAULTSOURCE, DM_PRINTQUALITY = 0x1, 0x2, 0x200, 0x400
DM_COLOR, DM_DUPLEX = 0x800, 0x1000
RENDER_DPI = {"draft": 150, "normal": 200, "high": 300}
DM_QUALITY = {"draft": -1, "normal": -3, "high": -4}  # DMRES_DRAFT / MEDIUM / HIGH


def _num(form, name, default, lo, hi):
    try:
        v = int(float(form.get(name, default)))
    except (TypeError, ValueError):
        v = default
    return max(lo, min(hi, v))


def _choice(value, allowed, default):
    return value if value in allowed else default


def parse_options(form):
    pages = "".join(c for c in form.get("pages", "") if c.isdigit() or c in ",-")
    nup = _num(form, "nup", 1, 1, 9)
    return {
        "copies": _num(form, "copies", 1, 1, 99),
        "collate": form.get("collate", "1") == "1",
        "pages": pages,
        "parity": _choice(form.get("parity"), ("all", "odd", "even"), "all"),
        "reverse": str(form.get("reverse", "")).lower() in ("on", "1", "true"),
        "paper": _num(form, "paper", 0, 0, 200),
        "orient": _choice(form.get("orient"), ("auto", "portrait", "landscape"), "auto"),
        "color": form.get("color", "color") != "gray",
        "duplex": _num(form, "duplex", 0, 0, 2),  # 0 وجه واحد، 1 الحافة الطويلة، 2 القصيرة
        "quality": _choice(form.get("quality"), ("draft", "normal", "high"), "normal"),
        "scale": _choice(form.get("scale"), ("fit", "fill", "actual"), "fit"),
        "margin": _num(form, "margin", 0, 0, 40),
        "nup": nup if nup in (1, 2, 4, 6, 9) else 1,
        "tray": _num(form, "tray", 0, 0, 1000),
    }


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


def select_pages(total, opts):
    idx = parse_pages(opts["pages"], total)
    if opts["parity"] == "odd":
        idx = [i for i in idx if (i + 1) % 2 == 1]
    elif opts["parity"] == "even":
        idx = [i for i in idx if (i + 1) % 2 == 0]
    if opts["reverse"]:
        idx.reverse()
    return idx


class Source:
    """مصدر الصفحات: PDF (يُرسم عند الطلب) أو صورة واحدة."""

    def __init__(self, path, ext, dpi):
        from PIL import Image, ImageOps

        self.kind = "pdf" if ext == ".pdf" else "img"
        if self.kind == "pdf":
            import pymupdf

            self.doc = pymupdf.open(path)
            self.count = len(self.doc)
            self.dpi = dpi
        else:
            img = Image.open(path)
            raw_dpi = img.info.get("dpi", (96, 96))[0] or 96
            self.img = ImageOps.exif_transpose(img).convert("RGB")
            self.count = 1
            self.dpi = raw_dpi if raw_dpi >= 30 else 96

    def page(self, i):
        if self.kind == "img":
            return self.img
        from PIL import Image

        pix = self.doc[i].get_pixmap(dpi=self.dpi, alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    def close(self):
        if self.kind == "pdf":
            self.doc.close()


def compose(imgs, n):
    """يجمع عدة صفحات في ورقة واحدة (2 / 4 / 6 / 9)."""
    from PIL import Image, ImageDraw

    cols, rows = {2: (2, 1), 4: (2, 2), 6: (3, 2), 9: (3, 3)}[n]
    w, h = imgs[0].size
    if w > h:
        w, h = h, w
    cw, ch = (h, w) if cols > rows else (w, h)  # 2 و 6: ورقة أفقية
    sheet = Image.new("RGB", (cw, ch), "white")
    gap = max(4, cw // 150)
    cell_w = (cw - gap * (cols + 1)) // cols
    cell_h = (ch - gap * (rows + 1)) // rows
    d = ImageDraw.Draw(sheet)
    for k, im in enumerate(imgs):
        r, c = divmod(k, cols)
        t = im.copy()
        t.thumbnail((cell_w, cell_h))
        x = gap + c * (cell_w + gap) + (cell_w - t.width) // 2
        y = gap + r * (cell_h + gap) + (cell_h - t.height) // 2
        sheet.paste(t, (x, y))
        d.rectangle((x, y, x + t.width - 1, y + t.height - 1), outline=(200, 200, 200))
    return sheet


def render_sheet(src, group, opts):
    imgs = [src.page(i) for i in group]
    img = imgs[0] if len(imgs) == 1 else compose(imgs, opts["nup"])
    if not opts["color"]:
        img = img.convert("L")
    return img


def make_dc(printer, opts):
    """يُنشئ سياق الطباعة مع إعدادات الطابعة (ورق، وجهين، لون، جودة...)."""
    import win32gui
    import win32print
    import win32ui

    handle = win32print.OpenPrinter(printer)
    try:
        dm = win32print.GetPrinter(handle, 2).get("pDevMode")
    finally:
        win32print.ClosePrinter(handle)
    if dm is None:
        dc = win32ui.CreateDC()
        dc.CreatePrinterDC(printer)
        return dc

    if opts["paper"]:
        dm.PaperSize = opts["paper"]
        dm.Fields |= DM_PAPERSIZE
    if opts["orient"] != "auto":
        dm.Orientation = 1 if opts["orient"] == "portrait" else 2
        dm.Fields |= DM_ORIENTATION
    dm.Color = 2 if opts["color"] else 1
    dm.Fields |= DM_COLOR
    if opts["duplex"]:
        dm.Duplex = 2 if opts["duplex"] == 1 else 3  # 2: الحافة الطويلة، 3: القصيرة
    else:
        dm.Duplex = 1
    dm.Fields |= DM_DUPLEX
    dm.PrintQuality = DM_QUALITY[opts["quality"]]
    dm.Fields |= DM_PRINTQUALITY
    if opts["tray"]:
        dm.DefaultSource = opts["tray"]
        dm.Fields |= DM_DEFAULTSOURCE
    return win32ui.CreateDCFromHandle(win32gui.CreateDC("WINSPOOL", printer, dm))


def draw_image(dc, img, box):
    from PIL import ImageWin

    ImageWin.Dib(img).draw(dc.GetHandleOutput(), box)


def place(img, pw, ph, dpi_dev, src_dpi, opts):
    """يحسب مستطيل الرسم داخل مساحة الطباعة حسب الاتجاه والمقياس والهوامش."""
    m = int(opts["margin"] * dpi_dev / 25.4)
    aw, ah = max(1, pw - 2 * m), max(1, ph - 2 * m)
    if opts["orient"] == "auto" and (img.width > img.height) != (pw > ph):
        img = img.rotate(90, expand=True)
    if opts["scale"] == "fill":
        s = max(aw / img.width, ah / img.height)
    elif opts["scale"] == "actual":
        s = dpi_dev / float(src_dpi)
    else:
        s = min(aw / img.width, ah / img.height)
    w, h = max(1, int(img.width * s)), max(1, int(img.height * s))
    x, y = m + (aw - w) // 2, m + (ah - h) // 2
    return img, (x, y, x + w, y + h), (m, m, m + aw, m + ah)


def print_job(src, sheets, printer, opts, title="WiFi Print", dc_factory=make_dc):
    import win32con

    dc = dc_factory(printer, opts)
    pw, ph = dc.GetDeviceCaps(win32con.HORZRES), dc.GetDeviceCaps(win32con.VERTRES)
    dpi_dev = dc.GetDeviceCaps(win32con.LOGPIXELSX)
    n_pages = 0

    def emit(img):
        nonlocal n_pages
        img, box, clip = place(img, pw, ph, dpi_dev, src.dpi, opts)
        dc.StartPage()
        try:
            if opts["scale"] != "fit":
                dc.IntersectClipRect(clip)
        except Exception:  # noqa: BLE001
            pass
        draw_image(dc, img, box)
        dc.EndPage()
        n_pages += 1

    dc.StartDoc(title)
    try:
        if opts["collate"] and len(sheets) > 1:  # 1,2,3 ثم 1,2,3
            for _ in range(opts["copies"]):
                for g in sheets:
                    emit(render_sheet(src, g, opts))
        else:  # 1,1,1 ثم 2,2,2
            for g in sheets:
                img = render_sheet(src, g, opts)
                for _ in range(opts["copies"]):
                    emit(img)
        dc.EndDoc()
    except Exception:
        dc.AbortDoc()
        raise
    finally:
        dc.DeleteDC()
    return n_pages


def word_to_pdf(path):
    import win32com.client

    out = path + ".pdf"
    word = win32com.client.Dispatch("Word.Application")  # يحتاج Microsoft Word
    word.Visible = False
    try:
        doc = word.Documents.Open(path, ReadOnly=True)
        doc.ExportAsFixedFormat(out, 17)  # 17 = PDF
        doc.Close(False)
    finally:
        word.Quit()
    return out


def describe(opts):
    return f"{opts['copies']} نسخة"


def print_file(path, printer, opts):
    ext = os.path.splitext(path)[1].lower()
    if not IS_WINDOWS:
        return f"[تجريبي] كان سيُطبع {os.path.basename(path)} على {printer} {opts}"

    import pythoncom

    pythoncom.CoInitialize()
    extra = None
    try:
        if ext in (".doc", ".docx"):
            extra = word_to_pdf(path)
            path, ext = extra, ".pdf"
        src = Source(path, ext, RENDER_DPI[opts["quality"]])
        try:
            idx = select_pages(src.count, opts)
            n = opts["nup"] if src.kind == "pdf" else 1
            sheets = [idx[k:k + n] for k in range(0, len(idx), n)]
            printed = print_job(src, sheets, printer, opts)
        finally:
            src.close()
        return f"تم إرسال {printed} ورقة للطابعة"
    finally:
        pythoncom.CoUninitialize()
        if extra and os.path.exists(extra):
            os.remove(extra)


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
  main{max-width:520px;margin:16px auto;padding:0 14px 30px}
  .card{background:#fff;border-radius:14px;padding:16px;box-shadow:0 1px 4px #0001;margin-bottom:14px}
  label{display:block;font-size:14px;margin:12px 0 6px;color:#556}
  select,input[type=number],input[type=text]{width:100%;padding:12px;border:1px solid #cfd6e0;border-radius:10px;font-size:16px;background:#fff}
  .pick{display:block;text-align:center;border:2px dashed #1f6feb;color:#1f6feb;border-radius:12px;padding:26px 10px;font-size:17px;cursor:pointer;word-break:break-all}
  .pick.has{background:#e8f0fe;border-style:solid}
  input[type=file]{display:none}
  .row{display:flex;gap:10px}.row>div{flex:1}
  .chk{display:flex;align-items:center;gap:8px;margin-top:14px;font-size:15px}
  .chk label{margin:0;color:#1c2330}
  details{margin-top:14px;border-top:1px solid #e6eaf0;padding-top:10px}
  summary{cursor:pointer;color:#1f6feb;font-weight:700;padding:6px 0}
  button{width:100%;padding:15px;margin-top:16px;border:0;border-radius:12px;background:#1f6feb;color:#fff;font-size:18px;font-weight:700}
  button:disabled{background:#9db7e6}
  #msg{margin-top:14px;padding:12px;border-radius:10px;display:none;font-size:15px;line-height:1.7}
  .ok{background:#e6f6ea;color:#14692b}.err{background:#fdeaea;color:#a12626}
</style>
</head>
<body>
<header>🖨️ الطباعة من الهاتف</header>
<main>
 <form id="f" class="card">
  <label class="pick" id="pick" for="file">اضغط لاختيار ملف أو أكثر (PDF / صور / Word)</label>
  <input type="file" id="file" name="file" multiple accept=".pdf,.jpg,.jpeg,.png,.bmp,.gif,.tif,.tiff,.doc,.docx,image/*,application/pdf">

  {% if need_pin %}<label>رمز PIN</label><input type="text" name="pin" inputmode="numeric" autocomplete="off">{% endif %}

  <label>الطابعة</label>
  <select name="printer" id="printer">
   {% for p in printers %}<option value="{{p}}" {{'selected' if p==default else ''}}>{{p}}</option>{% endfor %}
  </select>

  <div class="row">
   <div><label>عدد النسخ</label><input type="number" name="copies" value="1" min="1" max="99"></div>
   <div><label>الصفحات (اختياري)</label><input type="text" name="pages" placeholder="مثال: 1-3,5"></div>
  </div>

  <details>
   <summary>⚙️ إعدادات متقدمة</summary>

   <div class="row">
    <div><label>أي الصفحات</label>
     <select name="parity"><option value="all">الكل</option><option value="odd">الفردية فقط</option><option value="even">الزوجية فقط</option></select></div>
    <div><label>ترتيب الصفحات</label>
     <select name="reverse"><option value="">عادي</option><option value="on">عكسي</option></select></div>
   </div>

   <div class="row">
    <div><label>تجميع النسخ</label>
     <select name="collate"><option value="1">نعم (1،2،3 ثم 1،2،3)</option><option value="0">لا (1،1،1 ثم 2،2،2)</option></select></div>
    <div><label>صفحات في الورقة</label>
     <select name="nup"><option value="1">1</option><option value="2">2</option><option value="4">4</option><option value="6">6</option><option value="9">9</option></select></div>
   </div>

   <div class="row">
    <div><label>حجم الورق</label><select name="paper" id="paper"><option value="0">الافتراضي</option></select></div>
    <div><label>الاتجاه</label>
     <select name="orient"><option value="auto">تلقائي</option><option value="portrait">عمودي</option><option value="landscape">أفقي</option></select></div>
   </div>

   <div class="row">
    <div id="colorBox"><label>اللون</label>
     <select name="color"><option value="color">ألوان</option><option value="gray">أبيض وأسود</option></select></div>
    <div><label>الجودة</label>
     <select name="quality"><option value="normal">عادية</option><option value="draft">مسودة (توفير حبر)</option><option value="high">عالية</option></select></div>
   </div>

   <div id="duplexBox"><label>الطباعة على الوجهين</label>
    <select name="duplex"><option value="0">وجه واحد</option><option value="1">وجهان — الحافة الطويلة</option><option value="2">وجهان — الحافة القصيرة</option></select></div>

   <div class="row">
    <div><label>مقياس الطباعة</label>
     <select name="scale"><option value="fit">ملاءمة الصفحة</option><option value="fill">ملء الصفحة (قص)</option><option value="actual">الحجم الفعلي</option></select></div>
    <div><label>الهوامش (مم)</label><input type="number" name="margin" value="0" min="0" max="40"></div>
   </div>

   <div id="trayBox"><label>درج الورق</label><select name="tray" id="tray"><option value="0">تلقائي</option></select></div>
  </details>

  <button id="go" type="submit">طباعة</button>
  <div id="msg"></div>
 </form>
 <p style="text-align:center;color:#99a;font-size:12px">Print Canon v{{ version }}</p>
</main>
<script>
const f=document.getElementById('f'),file=document.getElementById('file'),pick=document.getElementById('pick'),
      go=document.getElementById('go'),msg=document.getElementById('msg');
const KEY='printSettings';
function save(){
  const o={};
  for(const el of f.elements){
    if(!el.name||el.type==='file'||el.name==='pages'||el.name==='printer')continue;
    o[el.name]=el.type==='checkbox'?el.checked:el.value;
  }
  try{localStorage.setItem(KEY,JSON.stringify(o))}catch(e){}
}
function restore(){
  let o={};try{o=JSON.parse(localStorage.getItem(KEY)||'{}')}catch(e){}
  for(const k in o){const el=f.elements[k];if(el&&el.type!=='file'){if(el.type==='checkbox')el.checked=o[k];else el.value=o[k]}}
}
function fill(sel,items,first){
  sel.innerHTML='';
  const a=document.createElement('option');a.value='0';a.textContent=first;sel.appendChild(a);
  (items||[]).forEach(i=>{const o=document.createElement('option');o.value=i.id;o.textContent=i.name;sel.appendChild(o)});
}
async function loadCaps(){
  try{
    const r=await fetch('/caps?printer='+encodeURIComponent(f.printer.value));
    const c=await r.json();
    fill(f.paper,c.papers,'الافتراضي');fill(f.tray,c.bins,'تلقائي');
    document.getElementById('duplexBox').style.display=c.duplex?'block':'none';
    document.getElementById('colorBox').style.display=c.color===false?'none':'block';
    document.getElementById('trayBox').style.display=(c.bins&&c.bins.length)?'block':'none';
  }catch(e){}
  restore();
}
f.printer.onchange=loadCaps;
loadCaps();
file.onchange=()=>{
  const n=file.files.length;
  pick.textContent=n===0?'اضغط لاختيار ملف أو أكثر (PDF / صور / Word)':(n===1?('📄 '+file.files[0].name):('📄 '+n+' ملفات'));
  pick.classList.toggle('has',n>0);
};
function show(t,ok){msg.textContent=t;msg.className=ok?'ok':'err';msg.style.display='block'}
f.onsubmit=async e=>{
  e.preventDefault();
  if(!file.files.length){show('اختر ملفًا أولًا',false);return}
  save();
  go.disabled=true;msg.style.display='none';
  const results=[];let allOk=true;
  for(let i=0;i<file.files.length;i++){
    go.textContent='جارٍ الإرسال '+(i+1)+'/'+file.files.length+'…';
    const fd=new FormData(f);fd.delete('file');fd.append('file',file.files[i]);
    try{
      const r=await fetch('/print',{method:'POST',body:fd});
      const j=await r.json();
      results.push(file.files[i].name+': '+j.message);if(!j.ok)allOk=false;
    }catch(x){results.push(file.files[i].name+': تعذّر الاتصال بالكمبيوتر');allOk=false}
  }
  show(results.join('\\n'),allOk);msg.style.whiteSpace='pre-line';
  go.disabled=false;go.textContent='طباعة';
};
</script>
</body></html>"""


@app.get("/")
def index():
    printers, default = list_printers()
    return render_template_string(PAGE, printers=printers, default=default, need_pin=bool(read_pin()), version=APP_VERSION)


@app.get("/caps")
def caps():
    """قدرات الطابعة: أحجام الورق، الأدراج، الوجهان، الألوان."""
    printer = request.args.get("printer", "")
    if not IS_WINDOWS:
        return jsonify(papers=[{"id": 9, "name": "A4"}, {"id": 1, "name": "Letter"}], bins=[], duplex=True, color=True)
    papers, bins, duplex, color = [], [], True, True
    try:
        handle = win32print.OpenPrinter(printer)
        try:
            port = win32print.GetPrinter(handle, 2)["pPortName"]
        finally:
            win32print.ClosePrinter(handle)

        def dc(cap):
            try:
                return win32print.DeviceCapabilities(printer, port, cap)
            except Exception:  # noqa: BLE001
                return []

        seen = set()
        for i, n in zip(dc(2), dc(16)):  # DC_PAPERS, DC_PAPERNAMES
            n = str(n).strip("\\x00 ").strip()
            if n and n not in seen:
                seen.add(n)
                papers.append({"id": int(i), "name": n})
        bins = [{"id": int(i), "name": str(n).strip("\\x00 ").strip()} for i, n in zip(dc(6), dc(12))]
        duplex = bool(dc(7))   # DC_DUPLEX
        color = bool(dc(32))   # DC_COLORDEVICE
    except Exception:  # noqa: BLE001
        pass
    return jsonify(papers=papers, bins=bins, duplex=duplex, color=color)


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

    opts = parse_options(request.form)
    path = os.path.join(TMP_DIR, uuid.uuid4().hex + ext)  # اسم عشوائي، لا نستخدم اسم المستخدم
    up.save(path)
    try:
        return jsonify(ok=True, message="✅ " + print_file(path, printer, opts))
    except Exception as e:  # noqa: BLE001
        return jsonify(ok=False, message=f"خطأ: {e}"), 500
    finally:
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


# ---------------------------------------------------------------- التحديث التلقائي
_update = {"tag": None, "url": None}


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
    url = next((a["browser_download_url"] for a in d.get("assets", []) if a["name"] == "WiFiPrint.exe"), None)
    return d.get("tag_name", ""), url


def check_update():
    """يرجع رقم الإصدار الجديد إن وُجد، وإلا None."""
    try:
        tag, url = fetch_latest()
    except Exception:  # noqa: BLE001
        return None
    if url and _ver(tag) > _ver(APP_VERSION):
        _update.update(tag=tag, url=url)
        return tag
    _update.update(tag=None, url=None)
    return None


def apply_update():
    """يحمّل الإصدار الجديد ويستبدل الملف الحالي ثم يعيد تشغيله (بعد إغلاق هذه النسخة)."""
    import subprocess
    import urllib.request

    url = _update["url"]
    if not url or not url.startswith(f"https://github.com/{REPO}/releases/download/"):
        raise RuntimeError("رابط التحديث غير موثوق")
    if not getattr(sys, "frozen", False):
        raise RuntimeError("التحديث التلقائي للملف التنفيذي فقط")
    exe = sys.executable
    new = exe + ".new"
    req = urllib.request.Request(url, headers={"User-Agent": "WiFiPrint"})
    with urllib.request.urlopen(req, timeout=60) as r, open(new, "wb") as out:
        shutil.copyfileobj(r, out)
    with open(new, "rb") as f:
        head = f.read(2)
    if head != b"MZ" or os.path.getsize(new) < 5_000_000:
        os.remove(new)
        raise RuntimeError("الملف المحمّل غير صالح")

    bat = os.path.join(tempfile.gettempdir(), "wifiprint_update.bat")
    with open(bat, "w", encoding="utf-8") as f:
        f.write(
            "@echo off\r\nchcp 65001 >nul\r\nset n=0\r\n:retry\r\nping 127.0.0.1 -n 2 >nul\r\n"
            f'move /y "{new}" "{exe}" >nul 2>&1\r\n'
            "if not errorlevel 1 goto done\r\nset /a n+=1\r\nif %n% lss 40 goto retry\r\nexit /b\r\n"
            f':done\r\nstart "" "{exe}"\r\ndel "%~f0"\r\n'
        )
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    subprocess.Popen(["cmd", "/c", bat], env=env, close_fds=True, creationflags=0x08000000 | 0x00000008)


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
                    apply_update()
                except Exception as e:  # noqa: BLE001
                    notify(icon, f"تعذّر التحديث: {e}")
                    return
                icon.stop()
            threading.Thread(target=work, daemon=True).start()

        menu = pystray.Menu(
            pystray.MenuItem("ربط هاتف (رمز QR)", lambda i, it: open_qr_page(), default=True),
            pystray.MenuItem(lambda item: f"⬆️ تحديث إلى {_update['tag']}", do_update,
                             visible=lambda item: bool(_update["tag"])),
            pystray.MenuItem("التحقق من التحديثات", manual_check),
            pystray.MenuItem("التشغيل مع ويندوز", toggle_auto, checked=lambda item: autostart_value() is not None),
            pystray.MenuItem("مجلد الإعدادات (PIN)", open_settings),
            pystray.MenuItem("خروج", quit_app),
        )
        icon = pystray.Icon("WiFiPrint", make_tray_icon(), "Print Canon — يعمل في الخلفية", menu)

        def auto_check(ic):
            import time

            time.sleep(8)
            while True:
                tag = check_update()
                if tag:
                    notify(ic, f"يتوفر إصدار جديد {tag}. اضغط الأيقونة بزر الفأرة الأيمن ← تحديث.")
                time.sleep(24 * 3600)

        def setup(ic):
            ic.visible = True
            threading.Thread(target=auto_check, args=(ic,), daemon=True).start()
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
