"""تخطيط الأوراق: خيارات الطباعة، اختيار الصفحات، وحساب موضع كل صفحة.

كل القياسات بالبوصة، فالمعاينة والطباعة تستعملان الحساب نفسه وتتطابقان.
"""
import math
from collections import namedtuple

MM = 25.4
MAX_SHEETS = 2000
MAX_TILES = 100  # أقصى عدد أوراق للصفحة الواحدة في وضع الملصق

# pw/ph: مساحة الطباعة. paper_w/paper_h: الورقة كاملة. off_x/off_y: بداية مساحة الطباعة.
Geometry = namedtuple("Geometry", "pw ph paper_w paper_h off_x off_y")
# box: مستطيل الصفحة كاملة، clip: الجزء الظاهر منه، scale: نسبة التكبير
Placement = namedtuple("Placement", "page box clip scale border")
# landscape: الورقة المنطقية مُدارة 90 درجة بالنسبة لورقة الطابعة
Sheet = namedtuple("Sheet", "rotated placements")


class UserError(Exception):
    """خطأ يُعرض للمستخدم بلغته."""

    def __init__(self, ar, fr, code=400):
        super().__init__(ar)
        self.ar, self.fr, self.code = ar, fr, code

    def text(self, lang):
        return self.fr if lang == "fr" else self.ar


# ---------------------------------------------------------------- الخيارات
def _num(form, name, default, lo, hi):
    try:
        v = int(float(form.get(name, default)))
    except (TypeError, ValueError, OverflowError):
        v = default
    return max(lo, min(hi, v))


def _choice(form, name, allowed):
    v = form.get(name)
    return v if v in allowed else allowed[0]


def _flag(form, name, default=False):
    v = form.get(name)
    return default if v is None else str(v).lower() in ("1", "on", "true")


def parse_options(form):
    nup = _num(form, "nup", 1, 1, 16)
    nup = nup if nup in (1, 2, 4, 6, 9, 16) else 1
    mode = form.get("mode")
    if mode not in ("size", "poster", "multiple", "booklet"):
        mode = "multiple" if nup > 1 else "size"  # التطبيق القديم لا يرسل mode
    return {
        "mode": mode,
        "copies": _num(form, "copies", 1, 1, 99),
        "collate": _flag(form, "collate", True),
        "pages": form.get("pages", "") or "",
        "parity": _choice(form, "parity", ("all", "odd", "even")),
        "reverse": _flag(form, "reverse"),
        "paper": _num(form, "paper", 0, 0, 32767),
        "autopaper": _flag(form, "autopaper"),
        "orient": _choice(form, "orient", ("auto", "portrait", "landscape")),
        "color": form.get("color", "color") != "gray",
        "toner": _flag(form, "toner"),
        "duplex": _num(form, "duplex", 0, 0, 2),  # 0 وجه واحد، 1 الحافة الطويلة، 2 القصيرة
        "quality": _choice(form, "quality", ("normal", "draft", "high")),
        "scale": _choice(form, "scale", ("fit", "actual", "shrink", "custom", "fill")),
        "percent": _num(form, "percent", 100, 10, 400),
        "margin": _num(form, "margin", 0, 0, 40),
        "nup": nup,
        "border": _flag(form, "border", True),
        "rtl": _flag(form, "rtl"),
        "poster": _num(form, "poster", 200, 10, 1000),
        "overlap": _num(form, "overlap", 5, 0, 50),
        "side": _choice(form, "side", ("both", "front", "back")),
        "annots": _flag(form, "annots", True),
        "tray": _num(form, "tray", 0, 0, 32767),
    }


def parse_pages(spec, total):
    """'1-3,5' -> [0,1,2,4]. فارغ = كل الصفحات. نطاق غير صالح = خطأ واضح، ولا يُطبع شيء."""
    spec = spec.replace("،", ",").replace(";", ",").replace("–", "-").strip()
    if not spec:
        return list(range(total))
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        a, dash, b = (x.strip() for x in part.partition("-"))
        if (a and not a.isdecimal()) or (b and not b.isdecimal()) or not (a or b) or len(a + b) > 12:
            raise UserError(f"نطاق الصفحات غير صالح: {part[:20]}", f"Plage de pages non valide : {part[:20]}")
        lo = int(a) if a else 1
        hi = int(b) if b else (total if dash else lo)
        if lo <= hi:
            out += range(max(lo, 1) - 1, min(hi, total))
        else:  # 5-3 = ترتيب عكسي
            out += range(min(lo, total) - 1, max(hi, 1) - 2, -1)
    if not out:
        raise UserError(f"الصفحات المطلوبة غير موجودة. الملف فيه {total} صفحة",
                        f"Pages introuvables : le document contient {total} page(s)")
    return out


def select_pages(total, opts):
    idx = parse_pages(opts["pages"], total)
    if opts["parity"] != "all":
        want = 1 if opts["parity"] == "odd" else 0
        idx = [i for i in idx if (i + 1) % 2 == want]
        if not idx:
            raise UserError("لا توجد صفحات تطابق هذا الاختيار", "Aucune page ne correspond à cette sélection")
    if opts["reverse"]:
        idx.reverse()
    return idx


# ---------------------------------------------------------------- التخطيط
def _orientations(geo, opts):
    """[(مُدارة؟، العرض، الارتفاع)] حسب الاتجاه المطلوب؛ الأول هو المفضّل عند التساوي."""
    straight, turned = (False, geo.pw, geo.ph), (True, geo.ph, geo.pw)
    if opts["orient"] == "auto":
        return [straight, turned]
    want_landscape = opts["orient"] == "landscape"
    return [straight if (geo.pw > geo.ph) == want_landscape else turned]


def _usable(w, h, opts):
    m = opts["margin"] / MM
    return m, max(0.2, w - 2 * m), max(0.2, h - 2 * m)


def _scale(size, w, h, opts):
    fit = min(w / size[0], h / size[1])
    return {
        "fit": fit,
        "fill": max(w / size[0], h / size[1]),
        "actual": 1.0,
        "shrink": min(1.0, fit),
        "custom": opts["percent"] / 100.0,
    }[opts["scale"]]


def _centered(size, s, cell):
    x0, y0, x1, y1 = cell
    w, h = size[0] * s, size[1] * s
    x, y = x0 + (x1 - x0 - w) / 2, y0 + (y1 - y0 - h) / 2
    return (x, y, x + w, y + h)


def _best(options):
    """أكبر مقياس، ومع التساوي الخيار الأول."""
    best = options[0]
    for o in options[1:]:
        if o[0] > best[0] * 1.001:
            best = o
    return best


def _grid_sheet(group, sizes, geo, opts, grids, rtl, border):
    """يوزّع صفحات group على شبكة. None = خانة فارغة."""
    ref = next(sizes[p] for p in group if p is not None)
    gap = 0.08 if border else 0.0
    options = []
    for turned, w, h in _orientations(geo, opts):
        m, aw, ah = _usable(w, h, opts)
        for cols, rows in grids:
            cw, ch = (aw - gap * (cols - 1)) / cols, (ah - gap * (rows - 1)) / rows
            options.append((min(cw / ref[0], ch / ref[1]), turned, cols, cw, ch, m))
    _, turned, cols, cw, ch, m = _best(options)
    out = []
    for k, p in enumerate(group):
        if p is None:
            continue
        r, c = divmod(k, cols)
        if rtl:
            c = cols - 1 - c
        x, y = m + c * (cw + gap), m + r * (ch + gap)
        cell = (x, y, x + cw, y + ch)
        s = min(cw / sizes[p][0], ch / sizes[p][1])
        out.append(Placement(p, _centered(sizes[p], s, cell), cell, s, border))
    return Sheet(turned, out)


def _single_sheet(p, size, geo, opts):
    options = []
    for turned, w, h in _orientations(geo, opts):
        m, aw, ah = _usable(w, h, opts)
        options.append((min(aw / size[0], ah / size[1]), turned, (m, m, m + aw, m + ah)))
    _, turned, cell = _best(options)
    s = _scale(size, cell[2] - cell[0], cell[3] - cell[1], opts)
    return Sheet(turned, [Placement(p, _centered(size, s, cell), cell, s, False)])


def _poster_sheets(p, size, geo, opts):
    s = opts["poster"] / 100.0
    w, h = size[0] * s, size[1] * s
    options = []
    for turned, lw, lh in _orientations(geo, opts):
        m, aw, ah = _usable(lw, lh, opts)
        ov = min(opts["overlap"] / MM, aw / 2, ah / 2)
        cols = max(1, math.ceil((w - ov) / (aw - ov) - 1e-6))
        rows = max(1, math.ceil((h - ov) / (ah - ov) - 1e-6))
        options.append((cols * rows, turned, cols, rows, m, aw, ah, ov))
    n, turned, cols, rows, m, aw, ah, ov = min(options, key=lambda o: o[0])
    if n > MAX_TILES:
        raise UserError(f"الملصق يحتاج {n} ورقة للصفحة الواحدة، صغّر النسبة",
                        f"L'affiche demande {n} feuilles par page : réduisez l'échelle")
    # توسيط الملصق داخل مجموع الأوراق
    x0 = (cols * (aw - ov) + ov - w) / 2
    y0 = (rows * (ah - ov) + ov - h) / 2
    cell = (m, m, m + aw, m + ah)
    out = []
    for r in range(rows):
        for c in range(cols):
            x, y = m + x0 - c * (aw - ov), m + y0 - r * (ah - ov)
            out.append(Sheet(turned, [Placement(p, (x, y, x + w, y + h), cell, s, False)]))
    return out


def booklet_order(idx, side="both"):
    """ترتيب صفحات الكتيّب: وجه ثم ظهر لكل ورقة، صفحتان في كل وجه."""
    pages = list(idx) + [None] * (-len(idx) % 4)
    n = len(pages)
    out = []
    for k in range(n // 4):
        front = [pages[n - 1 - 2 * k], pages[2 * k]]
        back = [pages[2 * k + 1], pages[n - 2 - 2 * k]]
        out += {"both": [front, back], "front": [front], "back": [back]}[side]
    return out


GRIDS = {2: [(2, 1), (1, 2)], 4: [(2, 2)], 6: [(3, 2), (2, 3)], 9: [(3, 3)], 16: [(4, 4)]}


def plan(sizes, geo, opts):
    """يحوّل مقاسات الصفحات والخيارات إلى قائمة أوراق جاهزة للرسم."""
    idx = select_pages(len(sizes), opts)
    mode = opts["mode"]
    if mode == "booklet":
        o = dict(opts, orient="landscape")
        sheets = []
        for g in booklet_order(idx, opts["side"]):
            if any(p is not None for p in g):
                sheets.append(_grid_sheet(g, sizes, geo, o, [(2, 1)], opts["rtl"], False))
            else:
                sheets.append(Sheet(False, []))  # وجه فارغ يحفظ ترتيب الوجهين
    elif mode == "multiple" and opts["nup"] > 1:
        n = opts["nup"]
        sheets = []
        for k in range(0, len(idx), n):
            sheets.append(_grid_sheet(idx[k:k + n], sizes, geo, opts, GRIDS[n], opts["rtl"], opts["border"]))
    elif mode == "poster":
        sheets = []
        for p in idx:
            sheets += _poster_sheets(p, sizes[p], geo, opts)
            if len(sheets) > MAX_SHEETS:
                break
    else:
        sheets = [_single_sheet(p, sizes[p], geo, opts) for p in idx]
    if len(sheets) > MAX_SHEETS:
        raise UserError("عدد الأوراق كبير جدًا", "Trop de feuilles à imprimer")
    return sheets


def crop(pl, img_size):
    """يحسب الجزء الظاهر من الصورة: (قصّ بالبكسل، مستطيل الرسم) أو None إن لم يظهر شيء."""
    bx0, by0, bx1, by1 = pl.box
    x0, y0 = max(bx0, pl.clip[0]), max(by0, pl.clip[1])
    x1, y1 = min(bx1, pl.clip[2]), min(by1, pl.clip[3])
    if x1 - x0 <= 0 or y1 - y0 <= 0:
        return None
    w, h = img_size
    kx, ky = w / (bx1 - bx0), h / (by1 - by0)
    px0 = max(0, min(w - 1, math.floor((x0 - bx0) * kx + 1e-6)))
    py0 = max(0, min(h - 1, math.floor((y0 - by0) * ky + 1e-6)))
    px1 = max(px0 + 1, min(w, math.ceil((x1 - bx0) * kx - 1e-6)))
    py1 = max(py0 + 1, min(h, math.ceil((y1 - by0) * ky - 1e-6)))
    dest = (bx0 + px0 / kx, by0 + py0 / ky, bx0 + px1 / kx, by0 + py1 / ky)
    return (px0, py0, px1, py1), dest


def rotate_box(box, geo):
    """من إحداثيات الورقة المُدارة إلى ورقة الطابعة (دوران 90 عكس عقارب الساعة)."""
    x0, y0, x1, y1 = box
    lw = geo.ph
    return (y0, lw - x1, y1, lw - x0)
