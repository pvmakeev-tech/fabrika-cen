# -*- coding: utf-8 -*-
"""Офлайн-распознавание ценников: поиск ценников в кадре + чтение + разбор по правилам сети."""
import os, re, io, hashlib, time
import numpy as np, cv2
from PIL import Image, ImageOps
try:
    import pillow_heif; pillow_heif.register_heif_opener()
except Exception:
    pass

DEBUG = bool(os.environ.get('TS_DEBUG'))
HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = os.environ.get('TS_MODELS', os.path.join(HERE, 'models'))
TESSDATA = os.environ.get('TS_TESSDATA', os.path.join(HERE, '..', 'tessdata'))

# ---------------- загрузка ----------------
def file_hash(path, n=1 << 20):
    h = hashlib.sha1()
    with open(path, 'rb') as f:
        h.update(f.read(n)); f.seek(0, 2); h.update(str(f.tell()).encode())
    return h.hexdigest()

def load_image(path):
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)  # автоповорот по EXIF
    return np.array(im.convert('RGB'))

# ---------------- OCR-движки ----------------
class Rapid:
    name = 'rapidocr'
    def __init__(self, threads=0, rec='cyrillic_PP-OCRv5_rec_mobile.onnx', det='PP-OCRv6_det_small.onnx', coreml=False):
        from rapidocr import RapidOCR
        p = {"Global.log_level": "error", "Global.use_cls": False, "Global.max_side_len": 9000,
             "Det.limit_type": "max", "Det.limit_side_len": 3200,
             "Det.model_path": os.path.join(MODELS, det), "Rec.model_path": os.path.join(MODELS, rec)}
        from rapidocr.utils.typings import LangRec, OCRVersion, ModelType
        p.update({"Rec.lang_type": LangRec.CYRILLIC, "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.model_type": ModelType.MOBILE})
        if coreml:  # Apple Silicon: CoreML (Neural Engine/GPU); опционально, по умолчанию CPU
            p["EngineConfig.onnxruntime.use_coreml"] = True
            p["EngineConfig.onnxruntime.coreml_ep_cfg.ModelCacheDirectory"] = os.path.join(os.path.expanduser('~'), '.cache', 'fabrika_coreml')
        if threads:
            p["EngineConfig.onnxruntime.intra_op_num_threads"] = threads
            p["EngineConfig.onnxruntime.inter_op_num_threads"] = 1
        self.e = RapidOCR(params=p)
        p2 = dict(p); p2["Global.use_det"] = False
        self.e_rec = RapidOCR(params=p2)
    def rec_only(self, img):
        r = self.e_rec(img)
        try:
            return [(t, float(c)) for t, c in zip(r.txts, r.scores)]
        except Exception:
            return []
    def __call__(self, img, limit=3200):
        """img: RGB ndarray. -> [[x0,y0,x1,y1,text,conf]] в пикселях img"""
        r = self.e(img)
        out = []
        if r.boxes is None: return out
        for b, t, c in zip(r.boxes, r.txts, r.scores):
            xs = [p[0] for p in b]; ys = [p[1] for p in b]
            out.append([float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys)), t, float(c)])
        return out

class Tess:
    """Tesseract (rus+eng) для чтения вырезанного ценника (разреженный текст)."""
    name = 'tesseract'
    def __init__(self, lang='rus+eng', path=None):
        import tesserocr
        self.api = tesserocr.PyTessBaseAPI(path=path or TESSDATA, lang=lang, psm=tesserocr.PSM.SPARSE_TEXT)
        self.ts = tesserocr
    def __call__(self, img):
        try:
            return self._call(img)
        except RuntimeError:
            return []
    def _call(self, img):
        api = self.api; RIL = self.ts.RIL
        api.SetImage(Image.fromarray(img)); api.Recognize()
        it = api.GetIterator(); out = []
        if it is None: return out
        for w in self.ts.iterate_level(it, RIL.TEXTLINE):
            t = w.GetUTF8Text(RIL.TEXTLINE)
            if not t or not t.strip(): continue
            bb = w.BoundingBox(RIL.TEXTLINE)
            if bb is None: continue
            # строку режем на слова, чтобы отделить рубли/копейки по высоте
            out.append([bb[0], bb[1], bb[2], bb[3], t.strip(), w.Confidence(RIL.TEXTLINE) / 100.0])
        # дополнительно слова (нужно для цифр разной высоты в одной строке)
        api.SetImage(Image.fromarray(img)); api.Recognize(); it = api.GetIterator(); words = []
        for w in self.ts.iterate_level(it, RIL.WORD):
            t = w.GetUTF8Text(RIL.WORD); bb = w.BoundingBox(RIL.WORD)
            if t and bb and re.fullmatch(r"[\d.,'’₽рp]+", t.strip()):
                words.append([bb[0], bb[1], bb[2], bb[3], t.strip(), w.Confidence(RIL.WORD) / 100.0])
        return [o for o in out if not re.fullmatch(r"[\d\s.,'’₽рp]+", o[4])] + words

# ---------------- геометрия по сетям ----------------
# поля рамки ценника вокруг крупной цены, в высотах цены: (влево, вправо, вверх, вниз)
CHAINS = {
    'pyat':   dict(win=(1.9, 1.7, 1.3, 0.7), minh=0.014, title='Пятёрочка'),
    'perek':  dict(win=(3.4, 1.8, 1.8, 1.1), minh=0.009, title='Перекрёсток'),
    'magnit': dict(win=(4.2, 1.1, 2.1, 0.7), minh=0.011, title='Магнит'),
    'dixy':   dict(win=(3.2, 1.3, 1.6, 0.9), minh=0.010, title='Дикси', old_near=True, left_fix=True, yellow_promo=True),
    'kb':     dict(win=(2.4, 2.0, 1.8, 1.4), minh=0.010, title='Красное&Белое'),
}
# Исправления 0.2.0 (по разметке Дикси). Можно выключить переменной окружения TS_FIX=0 (для сравнения «до/после»).
FIX = {k: os.environ.get('TS_FIX_' + k, os.environ.get('TS_FIX', '1')) != '0' for k in ('OLD', 'G100', 'LEFT', 'MULTI')}
PR = re.compile(r'^\d{2,5}(?:[.,]\d{0,2})?[рpР₽]?$')
# Предел высоты рублей (доля короткой стороны кадра). 0.2.x: 0.13 — на крупных снимках Пятёрочки (16:9, цена 14–16%) ценники терялись.
MAXH = float(os.environ.get('TS_MAXH', '0.22'))

FOCUS = os.environ.get('TS_FOCUS', '1') != '0'   # 0.3.9.3 патч 16: только ценники в фокусе (свой ряд, не дальний и не мелкий)
SPLIT = os.environ.get('TS_SPLIT', '1') != '0'   # патч 16: «199169» — две соседние цены, склеенные OCR, делим по зазору
EDGE5 = os.environ.get('TS_EDGE5', '1') != '0'   # патч 25 (top-5 тип 5): ценник у края кадра
OWN = os.environ.get('TS_OWN', '1') != '0'   # патчи 23–24 (top-5 типы 3–4): кешбэк — не акция; цены и подписи — только своего ценника
SUPK = os.environ.get('TS_SUPK', '1') != '0'   # патч 19: «129» + мелкие верхние «99» одним словом «12999» -> 129.99 (по высоте цифр)
FIRSTP = os.environ.get('TS_FIRSTP', '1') != '0'   # патч 18: длинный ценник Магнита «Первая цена» — название с товара на полке над ним
NAMEZ2 = os.environ.get('TS_NAMEZ2', '1') != '0'   # патч 16: «название не прочитано» — перечитать полосу названия крупнее/резче до пропуска
STRICT26 = os.environ.get('TS_STRICT26', '1') != '0'   # патч 26: строгое правило 5 — обрезанный краем кадра ценник пропускается целиком, даже если цена и название читаются
CASE26 = os.environ.get('TS_CASE26', '1') != '0'   # патч 26: строка названия Магнита прочитана целиком заглавными («ШПИНАТ/ РОСТКИ») — регистр букв по словам, буквы не меняем
NAMEV = os.environ.get('TS_NAMEV', '1') != '0'   # патч 26 (решение автора 04.11): в поле «название» — текст ценника дословно, с фасовкой («Рис длиннозерный 2с 800г»); фасовка и «2С» — только в «товар» для сопоставления

_SPLITK = set()
def split_merged(tok, img):
    """Крупные цифры «199169» (две цены вплотную, мелкие копейки между ними OCR потерял): ширина ≫ высоты — ищем зазор без
    чернил в нижней части (копейки — вверху) и делим на два токена."""
    out = []
    for q in tok:
        s_ = q[4].replace(' ', '')
        w, h = q[2] - q[0], q[3] - q[1]
        if img is not None and re.fullmatch(r'\d{5,6}', s_) and h > 40 and w > 2.5 * h:
            x0, y0, x1, y1 = [int(v) for v in q[:4]]
            g = cv2.cvtColor(img[y0 + int(0.4 * h):y1, x0:x1], cv2.COLOR_RGB2GRAY)
            if g.size:
                _, bw = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
                col = (bw > 0).mean(axis=0); n = len(s_); best = None
                for k in range(2, n - 1):   # левая часть — k цифр
                    c = int(w * k / n); a_, b_ = max(0, c - int(0.6 * w / n)), min(len(col), c + int(0.6 * w / n))
                    seg_ = col[a_:b_]
                    if not len(seg_): continue
                    run = 0; mr = 0; mi = a_
                    for i_, v in enumerate(seg_):
                        run = run + 1 if v < 0.03 else 0
                        if run > mr: mr = run; mi = a_ + i_ - run // 2
                    if mr > 0.25 * w / n and (best is None or mr > best[0]): best = (mr, k, mi)
                if best:
                    _, k, mi = best; xm = x0 + mi
                    l_ = [q[0], q[1], xm - 0.02 * h, q[3], s_[:k], q[5]]; r_ = [xm + 0.02 * h, q[1], q[2], q[3], s_[k:], q[5]]
                    _SPLITK.update({tuple(round(v) for v in l_[:4]), tuple(round(v) for v in r_[:4])}); out += [l_, r_]
                    continue
        out.append(q)
    return out

def glyph_split(img, box, s):
    """Патч 19: в слове цены «12999» последние 2 цифры заметно ниже остальных и прижаты к верху -> это копейки.
    -> x границы рубли|копейки в координатах кадра или None (не уверены — ничего не меняем)."""
    if img is None or not re.fullmatch(r'\d{4,6}', s or ''): return None
    H, W = img.shape[:2]; x0, y0, x1, y1 = [int(round(v)) for v in box]; h = y1 - y0
    X0, Y0, X1, Y1 = max(0, x0 - 2), max(0, int(y0 - 0.08 * h)), min(W, x1 + 2), min(H, int(y1 + 0.08 * h))
    if X1 - X0 < 10 or Y1 - Y0 < 10: return None
    g = img[Y0:Y1, X0:X1]
    g = cv2.cvtColor(g, cv2.COLOR_RGB2GRAY) if g.ndim == 3 else g
    _, bw = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    n, lab, st, _ = cv2.connectedComponentsWithStats(bw, 8)
    cc = [list(st[i][:4]) for i in range(1, n) if st[i][3] > 0.2 * h and st[i][4] > 0.002 * bw.size and st[i][3] < 0.98 * bw.shape[0]]
    cc.sort(key=lambda c: c[0]); m = []
    for c in cc:   # обломки одной цифры (перекрытие по x) — склеиваем
        if m and c[0] < m[-1][0] + 0.6 * m[-1][2] and c[0] + c[2] <= m[-1][0] + m[-1][2] + 0.4 * c[2]:
            a = m[-1]; ax1, ay1 = max(a[0] + a[2], c[0] + c[2]), max(a[1] + a[3], c[1] + c[3])
            a[0], a[1] = min(a[0], c[0]), min(a[1], c[1]); a[2], a[3] = ax1 - a[0], ay1 - a[1]
        else: m.append(list(c))
    if len(m) != len(s): return None
    rub, kop = m[:-2], m[-2:]
    hr = sorted(c[3] for c in rub)[len(rub) // 2]; tr = min(c[1] for c in rub)
    if max(c[3] for c in kop) < 0.72 * hr and all(c[1] - tr < 0.3 * hr for c in kop) and min(c[3] for c in kop) > 0.3 * hr:
        return float(X0 + int(kop[0][0]) - 1)
    return None

def first_price_tag(T):
    """Патч 18: на ценнике «ПЕРВАЯ ЦЕНА» (Магнит, длинный ценник)."""
    up = ' '.join(t[4] for t in T).upper().replace(' ', '')
    return bool(re.search(r'П[EЕ][PР][ВB][AА][ЯR]Ц[EЕ][НH][AА]', up))

def lap_sharp(img, pb):
    """Резкость крупной цены: дисперсия лапласиана вырезки, приведённой к высоте 64 px (сравнимо между ценниками)."""
    x0, y0, x1, y1 = [int(v) for v in pb]
    c = img[max(0, y0):y1, max(0, x0):x1]
    if c.size == 0: return 0.0
    k = 64.0 / max(1, c.shape[0])
    g = cv2.cvtColor(cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC), cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(g, cv2.CV_64F).var())

_NZU = 3.0; _NZR = 0.3   # патч 16: зона названия Дикси — до 3 высот цифр над ценой, не правее копеек + 0.3h

def focus_filter(anchors, img, subject=None):
    """Патч 16: оставить ценники снимаемого ряда. Главные — с крупной ценой ≥ 0.7 от самой крупной в кадре;
    отбрасываются: (б) цена < 0.3 от самой крупной — дальний ценник; (в) не в ряду ближних ценников (≥ 0.55) и цена < 0.45 — другой ряд/стеллаж (в ряду — порог 0.3: круг «%» у Дикси мельче белой цены);
    (а) нерезкий относительно главных (лапласиан < 0.35 медианы), не в их ряду и цена < 0.6 от самой крупной. Точка фокуса из EXIF (если есть) — её ценник не отбрасывается.
    -> (оставленные, [(якорь, причина)])"""
    if not anchors: return anchors, []
    hm = max(a['h'] for a in anchors)
    for a in anchors: a['_sharp'] = lap_sharp(img, a['pb'])
    main = [a for a in anchors if a['h'] >= 0.7 * hm]
    near = [a for a in anchors if a['h'] >= 0.55 * hm]   # ближние полки: по ним определяется «ряд»
    ms = sorted(a['_sharp'] for a in main)[len(main) // 2] if main else 0
    keep, gone = [], []
    for a in anchors:
        h = a['h']; cy = (a['pb'][1] + a['pb'][3]) / 2
        if subject and a['pb'][0] - h <= subject[0] <= a['pb'][2] + h and a['pb'][1] - 2 * h <= subject[1] <= a['pb'][3] + h:
            keep.append(a); continue
        why = ''
        row = any(m['pb'][1] - 0.8 * m['h'] <= cy <= m['pb'][3] + 0.8 * m['h'] for m in near)   # в ряду снимаемых ценников (та же полка)
        if h < (0.3 if row else 0.45) * hm:
            why = (f'вне фокуса: ценник дальний — цифры цены {h / hm:.2f} от самых крупных в кадре' if row or h < 0.3 * hm else
                   f'вне фокуса: другой ряд/стеллаж (цифры {h / hm:.2f} от крупных, не в ряду снимаемых ценников)')
        elif a not in main and not row and ms and a['_sharp'] < 0.35 * ms and h < 0.6 * hm:
            why = 'вне фокуса: нерезкий относительно снимаемых ценников'
        if why: gone.append((a, why))
        else: keep.append(a)
    return keep, gone

def exif_subject(path, W, H):
    """Точка фокуса (EXIF SubjectArea) в координатах повернутого кадра; None — нет."""
    try:
        im = Image.open(path); ex = im.getexif(); e = ex.get_ifd(0x8769)
        sa = e.get(37396); pw, ph_ = e.get(40962), e.get(40963); o = ex.get(274, 1)
        if not sa or len(sa) < 2 or not pw or not ph_: return None
        x, y = float(sa[0]), float(sa[1])
        if o in (6, 8): pw, ph_ = ph_, pw; x, y = (ph_ - y, x) if o == 6 else (y, pw - x)
        sx = W / pw; y = y * sx - (ph_ * sx - H) / 2   # кадр по ширине, по высоте мог быть обрезан (16:9 из 4:3)
        x = x * sx
        if len(sa) == 4 and sa[2] > 0.3 * pw: return None   # область фокуса почти весь кадр — нет точки
        return (x, y) if 0 <= x <= W and 0 <= y <= H else None
    except Exception:
        return None

def find_anchors(tokens, W, H, chain, img=None):
    """img (0.3.9.3 патч 11): если дан — у каждого ценника свой прямоугольник (цвет фона), и крупная цена соседнего
    целого ценника, попавшая в окно поиска, больше не глушится — она становится отдельным ценником."""
    cfg = CHAINS[chain]; S = min(W, H); bx = []
    for x0, y0, x1, y1, t, c in tokens:
        s = t.replace(' ', '')
        if not PR.match(s) or '%' in t: continue
        h = y1 - y0; w = x1 - x0
        if h < cfg['minh'] * S or h > MAXH * S or w < 0.5 * h: continue
        bx.append([x0, y0, x1, y1, s, h, c])
    bx.sort(key=lambda b: -b[5]); keep = []
    L, R, T, B = cfg['win']
    for b in bx:
        h = b[5]; cx = (b[0] + b[2]) / 2; cy = (b[1] + b[3]) / 2
        sp_ = tuple(round(v) for v in b[:4]) in _SPLITK   # патч 16: половинки склеенной пары — два ценника, друг друга не глушат
        def _ov(p, q):
            ix = max(0, min(p[2], q[2]) - max(p[0], q[0])); iy = max(0, min(p[3], q[3]) - max(p[1], q[1]))
            return ix * iy / max(1, min((p[2] - p[0]) * (p[3] - p[1]), (q[2] - q[0]) * (q[3] - q[1])))
        def _sup(k):
            ks = tuple(round(v) for v in k['pb'][:4]) in _SPLITK
            rx = 0.4 if ks else 1.2   # у половинки склейки справа — только её копейки, дальше — соседний ценник
            if not (k['pb'][0] - 0.3 * k['h'] < cx < k['pb'][2] + rx * k['h'] and k['pb'][1] - 0.6 * k['h'] < cy < k['pb'][3] + 0.6 * k['h']): return False
            return not (sp_ and ks and _ov(b, k['pb']) < 0.5)
        if any(_sup(k) for k in keep):
            continue
        def _inside(k):
            if not (k['box'][0] < cx < k['box'][2] and k['box'][1] < cy < k['box'][3] and h < 0.75 * k['h']): return False
            if img is None or not SEG or h < 0.6 * k['h']: return True   # мелкие числа (старая цена, «за кг») — как раньше
            if 'rect' not in k: k['rect'] = tag_rect(img, k['box'], k['pb'])
            rc = k['rect']
            if rc is None: return True
            m = 0.1 * k['h']   # крупное число вне цветного прямоугольника этого ценника — цена соседнего целого ценника
            if rc[0] - m < cx < rc[2] + m and rc[1] - m < cy < rc[3] + m:
                if not OWNR: return True
                # патч 28: два жёлтых ценника вплотную слились в один прямоугольник (IMG_1951: 369.99 рядом с 169.99).
                # Своё окно числа отделено от крупной цены соседа по горизонтали и не накрывает её — это отдельный ценник
                own = tag_rect(img, [max(0, b[0] - L * h), max(0, b[1] - T * h), min(W, b[2] + R * h), min(H, b[3] + B * h)], b[:4])
                if own is None: return True
                kp = k['pb']
                holds = own[0] <= b[0] and own[1] <= b[1] and own[2] >= b[2] and own[3] >= b[3]
                apart = own[2] <= kp[0] - 0.1 * h or own[0] >= kp[2] + 0.1 * h
                return not (holds and apart and own[2] - own[0] >= 2.0 * h and kp[1] < cy < kp[3])   # на одной высоте с ценой соседа (IMG_1729: старая 49.99 выше цены своего ценника — не отдельный ценник)
            own = tag_rect(img, [max(0, b[0] - L * h), max(0, b[1] - T * h), min(W, b[2] + R * h), min(H, b[3] + B * h)], b[:4])
            if own is None: return True
            g = 0.15 * min(h, k['h'])   # между ценниками должен быть зазор фона; вплотную — это вторая цена того же ценника («по карте»)
            gap = max(own[0] - rc[2], rc[0] - own[2], own[1] - rc[3], rc[1] - own[3])
            return gap < g
        if any(_inside(k) for k in keep):
            continue
        box = [max(0, b[0] - L * h), max(0, b[1] - T * h), min(W, b[2] + R * h), min(H, b[3] + B * h)]
        keep.append(dict(pb=b[:4], h=h, box=box, p=b[4], pc=b[6]))
    return keep

FRAME50 = os.environ.get('TS_FRAME50', '1') != '0'   # 0.5.0: ценник любого цвета по рамке бумаги + копейки
SEG = os.environ.get('TS_SEG', '1') != '0'   # 0.3.9.3 патч 11: свой прямоугольник у каждого ценника (TS_SEG=0 — как раньше, для сравнения)
NAMEB = os.environ.get('TS_NAMEB', '1') != '0'   # патч 28: блок названия Пятёрочки, «4ООГ» → «400Г»
OLDV = os.environ.get('TS_OLDV', '1') != '0'   # патч 28: размытая старая цена — сверка чтений
OWNR = os.environ.get('TS_OWNR', '1') != '0'   # патч 28: соседний ценник вплотную внутри общего жёлтого прямоугольника

def tag_rect(img, box, pb):
    """Прямоугольник ценника по цвету фона под крупной ценой (жёлтый/белый) внутри окна поиска box; None — не нашли."""
    r = tight(img, box, pb, strict=True)
    return r

def segment(anchors, W, H, chain):
    """0.3.9.3 патч 11: прямоугольник каждого ценника = окно поиска ∩ цветной прямоугольник ∩ граница с соседями.
    Граница двух соседних ценников (в ряд или друг над другом) — между их крупными ценами в пропорции окна сети
    (у Магнита цена справа на ценнике, у Дикси — посередине), так текст соседа не попадает в чужой ценник."""
    L, R, Tt, B = CHAINS[chain]['win']
    for a in anchors:
        x0, y0, x1, y1 = a.get('ubox') or a['box']; rc = a.get('rect')
        if rc is not None:
            m = 0.12 * a['h']; x0, y0, x1, y1 = max(x0, rc[0] - m), max(y0, rc[1] - m), min(x1, rc[2] + m), min(y1, rc[3] + m)
        a['seg'] = [x0, y0, x1, y1]
    for a in anchors:
        pa = a['pb']; ha = a['h']
        for q in anchors:
            if q is a: continue
            pq = q['pb']; hq = q['h']
            oy = min(pa[3], pq[3]) - max(pa[1], pq[1]); ox = min(pa[2], pq[2]) - max(pa[0], pq[0])
            if oy > -0.6 * min(ha, hq) and abs((pa[1] + pa[3]) - (pq[1] + pq[3])) / 2 < 1.5 * max(ha, hq):   # один ряд
                if pq[0] >= pa[2] - 0.2 * ha:   # сосед справа
                    g = pq[0] - pa[2]; xb = pa[2] + g * (R * ha) / (R * ha + L * hq) if g > 0 else (pa[2] + pq[0]) / 2
                    if a['seg'][2] > xb: a['seg'][2] = max(pa[2] + 0.05 * ha, xb)
                elif pq[2] <= pa[0] + 0.2 * ha:   # сосед слева
                    g = pa[0] - pq[2]; xb = pq[2] + g * (R * hq) / (R * hq + L * ha) if g > 0 else (pa[0] + pq[2]) / 2
                    if a['seg'][0] < xb: a['seg'][0] = min(pa[0] - 0.05 * ha, xb)
            elif ox > -0.5 * min(ha, hq):   # один столбец: ценник над/под
                if pq[1] >= pa[3]:
                    g = pq[1] - pa[3]; yb = pa[3] + g * (B * ha) / (B * ha + Tt * hq)
                    if a['seg'][3] > yb: a['seg'][3] = max(pa[3] + 0.05 * ha, yb)
                elif pq[3] <= pa[1]:
                    g = pa[1] - pq[3]; yb = pq[3] + g * (B * hq) / (B * hq + Tt * ha)
                    if a['seg'][1] < yb: a['seg'][1] = min(pa[1] - 0.05 * ha, yb)
    return anchors

PCT = os.environ.get('TS_PCT', '1') != '0'
NAMEZ = os.environ.get('TS_NAMEZ', '1') != '0'   # патч 15: строка названия дочитывается крупнее; фасовка из строки под названием; СТМ-бренд   # 0.3.9.3 патч 15 (Дикси: в чёрном кружке процент, а не цена)
PCT_RE = re.compile(r'^\s*[-–−]?\s*(\d{1,2})\s*%\s*$')

def pct_mark(T, tok):
    """Патч 15 (правило автора 04.11): в чёрном кружке Дикси бывает цена по карте ИЛИ процент (скидка/кешбэк).
    Вырезка ценника часто теряет знак «%» («20» вместо «20%»), а чтение всего кадра его видит — тогда к «20» дописываем «%»:
    это процент (в «Механику»), цена берётся крупная рядом. Число без «%» в кружке — цена по карте (патч 14)."""
    P = [q for q in tok if PCT_RE.match(q[4])]
    if not P: return T
    out = []
    for q in T:
        s = q[4].replace(' ', '')
        if re.fullmatch(r'\d{1,2}', s):
            cx, cy = (q[0] + q[2]) / 2, (q[1] + q[3]) / 2
            for p in P:
                if p[0] <= cx <= p[2] and p[1] <= cy <= p[3] and PCT_RE.match(p[4]).group(1) == s:
                    q = list(q[:4]) + [s + '%'] + list(q[5:]); break
        out.append(q)
    return out

CIRCLE = os.environ.get('TS_CIRCLE', '1') != '0'   # 0.3.9.3 патч 14 (Дикси: цена в чёрном кружке)

def twins(anchors, img, tok=()):
    """Дикси (патч 14): две крупные цены вплотную на ОДНОМ ценнике (без карты + по карте в кружке) — один ценник, не два."""
    out = []; gone = set()
    for i, a in enumerate(anchors):
        if i in gone: continue
        for j, q in enumerate(anchors):
            if j <= i or j in gone: continue
            ha, hq = a['h'], q['h']; pa, pq = a['pb'], q['pb']; hm = max(ha, hq)
            if not (0.7 < ha / hq < 1.43) or abs((pa[1] + pa[3]) - (pq[1] + pq[3])) / 2 > 0.5 * hm: continue
            gx = max(pq[0] - pa[2], pa[0] - pq[2])
            if not (0 <= gx < 1.5 * hm): continue
            da, dq = dark_share(img, pa, ha), dark_share(img, pq, hq)   # одна из цен — в чёрном кружке, другая — на светлом
            cue = cardcue(tok, pa, ha, r'ПО ?КАРТ') and cardcue(tok, pq, hq, r'БЕЗ ?КАРТ') or cardcue(tok, pq, hq, r'ПО ?КАРТ') and cardcue(tok, pa, ha, r'БЕЗ ?КАРТ')
            if not cue and not (max(da, dq) > 0.35 and max(da, dq) > 2.0 * min(da, dq)): continue   # подписи «по карте»/«без карты» под ценами — тоже признак одного ценника
            ra, rq = a.get('rect'), q.get('rect')
            if ra is None or rq is None: continue
            gap = max(rq[0] - ra[2], ra[0] - rq[2], rq[1] - ra[3], ra[1] - rq[3])
            if gap >= 0.15 * min(ha, hq): continue
            p_, s_ = (a, q) if ha >= hq else (q, a)
            p_['twin'] = s_; p_['rect'] = [min(ra[0], rq[0]), min(ra[1], rq[1]), max(ra[2], rq[2]), max(ra[3], rq[3])]
            p_['ubox'] = [min(a['box'][0], q['box'][0]), min(a['box'][1], q['box'][1]), max(a['box'][2], q['box'][2]), max(a['box'][3], q['box'][3])]
            gone.add(i if p_ is q else j); break
    return [a for k, a in enumerate(anchors) if k not in gone]

def _nk(x):
    return re.sub(r'(?i)карто(?=[фш])', 'k@pto', x) if SEG else x   # картофель/картошка — не «карта»

def nmcut(t):
    """Строка названия, в которой служебное слово стоит не в начале: оставить часть до него (если там ≥6 букв)."""
    m = NAMEX.search(_nk(t[4]))
    if m and m.start() > 0:
        pre = t[4][:m.start()].rstrip(' ,.-')
        if len(re.findall(r'[А-ЯЁа-яё]', pre)) >= 6: return list(t[:4]) + [pre] + list(t[5:])
    return t

def cardcue(tok, b, h, pat):
    """Подпись под ценой (Дикси): «ЦЕНА ПО КАРТЕ» / «ЦЕНА БЕЗ КАРТЫ» сразу под крупными цифрами."""
    cx = (b[0] + b[2]) / 2
    for t in tok:
        if re.search(pat, t[4].upper().replace('K', 'К').replace('A', 'А').replace('P', 'Р').replace('T', 'Т').replace('O', 'О')) \
           and b[3] - 0.3 * h <= t[1] <= b[3] + 0.9 * h and t[0] - 0.5 * h <= cx <= t[2] + 0.5 * h:
            return True
    return False

def edge_cut(img, r):
    """Патч 25 (top-5 тип 5, правило автора): ценник у края кадра. -> причина «обрезан» или '' (ценник целиком в кадре).
    Цифры цены, которые начинаются/кончаются у среза кадра, считаются обрезанными: справа — если копейки не прочитаны
    или цифры упираются в край; слева — если между краем и первой цифрой есть тёмные штрихи (остаток цифры) или зазора нет;
    сверху/снизу — если цифры упираются в край. Цену по видимой части не достраиваем никогда."""
    b = r.get('_big')
    if not b or img is None: return ''
    H, W = img.shape[:2]; h = b[3] - b[1]; m = max(4, 0.004 * W)
    kop_miss = any(f == 'копейки не прочитаны' or 'копейки не прочитаны (у' in f for f in r.get('flags') or [])
    if b[2] >= W - m or (b[2] >= W - 0.01 * W - 0.3 * h and kop_miss) or (r.get('pbox') and r['pbox'][2] >= 0.99 * W and kop_miss):
        return 'ценник обрезан краем кадра справа: видны не все цифры цены — цену не достраиваем'
    if b[1] <= 2 or b[3] >= H - 2:
        return 'ценник обрезан краем кадра сверху/снизу: цифры цены упираются в край'
    if b[0] < 0.01 * W + 0.3 * h:
        gap = int(b[0])
        if gap <= 2: return 'ценник обрезан краем кадра слева: первая цифра цены упирается в край'
        g = img[int(b[1]):int(b[3]), 0:gap]
        if g.size:
            gg = g.max(axis=2) if g.ndim == 3 else g
            ref = float(np.percentile(img[int(b[1]):int(b[3]), int(b[0]):int(b[2])].max(axis=2), 95))
            if float((gg < 0.45 * ref).mean()) > 0.04: return 'ценник обрезан краем кадра слева: у края остаток цифры — цену не достраиваем'
    return ''

BASE27 = os.environ.get('FABRIKA_BASE27', '1') != '0'   # патч 27: обрез/закрытие — только если задета базовая информация
EDGE_DARK = 0.7      # патч 26: доля тёмного в полосе у края кадра на высоте цены — разрезана тёмная плашка ценника

def edge_dark(img, pb, sd):
    H, W = img.shape[:2]; x0, y0, x1, y1 = [int(v) for v in pb]; hb = max(1, y1 - y0); w = max(3, int(0.02 * hb))
    st = {'L': img[y0:y1, 0:w], 'R': img[y0:y1, W - w:W], 'T': img[0:w, x0:x1], 'B': img[H - w:H, x0:x1]}[sd]
    if not st.size: return 0.0
    thr = 0.45 * float(np.percentile(img[y0:y1, x0:x1].max(axis=2), 90))
    return float((st.max(axis=2) < thr).mean())

EDGE_TOUCH = 0.012   # патч 26: свой текст ближе к краю кадра (доля высоты цены) — край режет надпись

def own_edge(pb, T, sd, W, H, link=0.35, vy=0.8, fg=1.0):
    """Патч 26: расстояние от края кадра (сторона sd) до напечатанного на своём ценнике. Свой текст — цена и токены,
    связанные с ней цепочкой (зазор <= link*hb по x и <= vy*hb по y). Несвязанный токен на той же строке, отделённый
    от текста ближе к цене просветом >= fg*hb (или >= 0.5*hb, если в нём <= 3 знаков), — обрывок соседнего ценника."""
    x0, y0, x1, y1 = pb; hb = max(1, y1 - y0)
    band = [t for t in T if t[1] < y1 + .5 * hb and t[3] > y0 - 1.6 * hb] if sd in 'LR' else [t for t in T if t[0] < x1 + .5 * hb and t[2] > x0 - .5 * hb]
    def lk(a, b):
        dx = max(0, max(a[0], b[0]) - min(a[2], b[2])); dy = max(0, max(a[1], b[1]) - min(a[3], b[3])); return dx <= link * hb and dy <= vy * hb
    own = [list(pb)]; rest = list(band); ch = True
    while ch:
        ch = False
        for t in rest[:]:
            if any(lk(t, q) for q in own): own.append(t); rest.remove(t); ch = True
    d = {'L': lambda t: t[0], 'R': lambda t: W - t[2], 'T': lambda t: t[1], 'B': lambda t: H - t[3]}[sd]
    keep = list(own)
    for t in rest:
        if sd in 'LR':
            line = [q for q in own + rest if q is not t and min(q[3], t[3]) - max(q[1], t[1]) > 0.5 * (t[3] - t[1])]
            inner = [q for q in line if (q[2] <= t[0] if sd == 'R' else q[0] >= t[2])]
            if inner:
                g = min((t[0] - q[2]) if sd == 'R' else (q[0] - t[2]) for q in inner)
                if g >= fg * hb or (g >= 0.5 * hb and len(re.sub(r'\W', '', str(t[4]))) <= 3): continue
        keep.append(t)
    if BASE27:   # патч 27 (правило автора 04.11): считается только базовая информация — строки названия (с фасовкой), «Цена за …» и сама цена.
        # Плашка («ВЫГОДА», «-14%», «кешбэк»), старая цена, копейки/«РУБ»/«ШТ» справа от цены, код и дата снизу — не базовая:
        # обрез их краем кадра ценник не исключает (копейки и так проверяются правилом 7 — не прочитаны, цена не берётся).
        keep = [list(pb)] + [t for t in keep[1:] if (len(re.findall(r'[А-ЯЁа-яёA-Za-z]', str(t[4]))) >= 3 and t[3] <= y0 + 0.3 * hb)
                             or re.search(r'(?i)цена\s*за', str(t[4]))]
        if sd == 'L':   # слева от своей цены «РУБ» — это хвост соседнего ценника (свой «РУБ» всегда справа от цены); если он заходит
            nr = [t for t in T if t[2] <= x0 and re.fullmatch(r'(?i)\W*(РУБ|PY6|PYБ|РYБ|РУ6|PУБ)\W*', str(t[4]).strip())   # на колонку строк названия —
                  and t[1] < y1 and t[3] > y0]                                                                               # соседний ценник закрывает начало названия
            if nr and any(t[0] < max(q[2] for q in nr) - 0.05 * hb for t in keep[1:]): return 0.0
    return min(d(t) for t in keep)

def whole_cut(img, pb, thr=18, edges=True, sc=100.0, T=None, others=None):
    """Патч 26 (строгое правило 5, решение автора 04.11): ценник берём, только если он целиком в кадре.
    Бумага ценника = связная область цвета фона под ценой, разрезанная контурами (края ценника, тени, соседние ценники).
    Если эта область доходит до края кадра — ценник обрезан (стороны L/R/T/B). Блики, царапины и грязь внутри ценника
    на результат не влияют: проверяется только край кадра, а не местный контраст."""
    H, W = img.shape[:2]; x0, y0, x1, y1 = [int(v) for v in pb]; hb = max(1, y1 - y0)
    m = max(4, int(0.004 * max(W, H)))
    lim = dict(L=2.5 * hb, R=2.5 * hb, T=1.6 * hb, B=1.0 * hb)
    near = [s for s, r in (('L', x0), ('R', W - x1), ('T', y0), ('B', H - y1)) if r <= lim[s]]
    if not near: return '', {}
    X0, Y0 = max(0, int(x0 - 3 * hb)), max(0, int(y0 - 2 * hb)); X1, Y1 = min(W, int(x1 + 3 * hb)), min(H, int(y1 + 1.4 * hb))
    s = min(1.0, sc / hb)
    a = cv2.resize(img[Y0:Y1, X0:X1], None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(a, cv2.COLOR_RGB2LAB).astype(np.float32)
    px0, py0, px1, py1 = [int((v - o) * s) for v, o in zip((x0, y0, x1, y1), (X0, Y0, X0, Y0))]
    P = lab[py0:py1, px0:px1].reshape(-1, 3)
    pc = np.median(P[P[:, 0] >= np.percentile(P[:, 0], 60)], axis=0)
    d = np.sqrt(((lab - pc) ** 2).sum(-1))
    mk = (d < thr).astype(np.uint8)
    if edges:
        g = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY); e = cv2.Canny(cv2.GaussianBlur(g, (3, 3), 0), 20, 50)
        mk[cv2.dilate(e, np.ones((3, 3), np.uint8)) > 0] = 0
    n, lb, st, _ = cv2.connectedComponentsWithStats(mk, connectivity=4)
    v = lb[py0:py1, px0:px1]; v = v[v > 0]
    if len(v) == 0: return ''.join(near), {'нет фона': 1}
    l = np.bincount(v).argmax(); bx, by, bw, bh = st[l][:4]
    mm = max(1, int(m * s)); hh, ww = lb.shape; out = []
    if 'L' in near and X0 == 0 and bx <= mm: out.append('L')
    if 'R' in near and X1 == W and bx + bw >= ww - mm: out.append('R')
    if 'T' in near and Y0 == 0 and by <= mm: out.append('T')
    if 'B' in near and Y1 == H and by + bh >= hh - mm: out.append('B')
    # «нет поля»: цифры у самого края
    for sd, r in (('L', x0), ('R', W - x1), ('T', y0), ('B', H - y1)):
        if sd in near and r < 0.2 * hb and sd not in out: out.append(sd)
    if T is not None or others:   # обрезом считаем, только если край кадра режет напечатанное на ценнике: свой текст
        keep = []                 # (цепочка от цены) упирается в край, и между ценой и краем нет другой цены.
        for sd in out:            # Пустое поле бумаги у края — не обрез; обрывок соседнего ценника у края — не свой текст.
            e = own_edge(pb, T or [], sd, W, H)
            if sd == 'L':   nb = [o for o in others or [] if o[2] <= x0 + .1 * hb and min(o[3], y1) - max(o[1], y0) > .4 * hb]
            elif sd == 'R': nb = [o for o in others or [] if o[0] >= x1 - .1 * hb and min(o[3], y1) - max(o[1], y0) > .4 * hb]
            elif sd == 'T': nb = [o for o in others or [] if o[3] <= y0 and min(o[2], x1) - max(o[0], x0) > .4 * hb]
            else:           nb = [o for o in others or [] if o[1] >= y1 and min(o[2], x1) - max(o[0], x0) > .4 * hb]
            if nb: continue
            if e <= max(3.0, EDGE_TOUCH * hb) or ((sd in 'TB' or not BASE27) and edge_dark(img, pb, sd) >= EDGE_DARK): keep.append(sd)   # патч 27: разрезанная краем боковая плашка («ВЫГОДА», «кешбэк») — не обрез; сверху/снизу — как раньше
        out = keep
    rect = [int(X0 + bx / s), int(Y0 + by / s), int(X0 + (bx + bw) / s), int(Y0 + (by + bh) / s)]
    return ''.join(out), dict(rect=rect)

def dark_share(img, b, h):
    import numpy as _np
    H_, W_ = img.shape[:2]; m = 0.4 * h
    x0, y0, x1, y1 = int(max(0, b[0] - m)), int(max(0, b[1] - m)), int(min(W_, b[2] + m)), int(min(H_, b[3] + m))
    a = img[y0:y1, x0:x1]
    if a.size == 0: return 0.0
    M = 1.5 * h   # порог «тёмного» — от яркости ценника вокруг (при слабом свете кружок серый, а не чёрный)
    w = img[int(max(0, b[1] - M)):int(min(H_, b[3] + M)), int(max(0, b[0] - M)):int(min(W_, b[2] + M))].max(axis=2)
    thr = max(70.0, min(120.0, 0.5 * float(_np.percentile(w, 95))))
    return float((a.max(axis=2) < thr).mean())

def same_bg(img, b1, b2, h):
    """Фон вокруг двух цен одного цвета (оба жёлтые / оба белые)."""
    import numpy as _np
    H_, W_ = img.shape[:2]
    def bg(b):
        m = 0.5 * h; a = img[int(max(0, b[1] - m)):int(min(H_, b[3] + m)), int(max(0, b[0] - m)):int(min(W_, b[2] + m))].reshape(-1, 3).astype(float)
        if not len(a): return None
        br = a.max(axis=1); a = a[br >= _np.percentile(br, 60)]
        return _np.median(a, axis=0)
    c1, c2 = bg(b1), bg(b2)
    if c1 is None or c2 is None: return False
    return float(_np.abs(c1 - c2).max()) < 45

def circle_price(r, T, img, chain, others=()):
    """Патч 14: у Дикси две крупные цены одного ценника — верная в чёрном кружке (по карте); вторая — вторая цена (правило 2).
    Кружок не нашёлся -> наименьшая из двух. Флаг «рядом ещё крупное число» в этом случае не ставится."""
    if chain != 'dixy' or not CIRCLE or not r.get('_big') or not r.get('price'): return r
    b = r['_big']; hb = b[3] - b[1]
    cp_ = r.get('_circ_pb')
    def val(t):
        v = t[4].replace(' ', '').replace(',', '.')
        if cp_ and cp_[0] <= (t[0] + t[2]) / 2 <= cp_[2] and cp_[1] <= (t[1] + t[3]) / 2 <= cp_[3]:
            v = re.sub(r'^(\d{2,4})[:;%]$', r'\1', v)   # цифры в кружке OCR дочитал с мусором: «79:», «29%»
        if re.fullmatch(r'\d{2,4}\.\d{2}', v): return v
        if not re.fullmatch(r'\d{2,4}', v): return None
        h = t[3] - t[1]
        k = [q for q in T if q is not t and KOP_OK.match(q[4].replace(' ', '')) and t[2] - 0.45 * h <= q[0] < t[2] + 1.0 * h
             and q[1] > t[1] - 0.3 * h and q[3] < t[3] + 0.45 * h and (q[3] - q[1]) < 0.7 * h]
        if not k: return None
        return f"{int(v)}.{KOP_OK.match(min(k, key=lambda q: abs(q[0] - t[2]))[4].replace(' ', '')).group(1)}"
    def other_main(t):   # крупная цена другого ценника (свой якорь) — не наша
        cx, cy = (t[0] + t[2]) / 2, (t[1] + t[3]) / 2
        return any(o[0] <= cx <= o[2] and o[1] <= cy <= o[3] for o in others)
    bb = [round(v) for v in b]
    two = [t for t in T if [round(v) for v in t[:4]] != bb and abs(t[0] - b[0]) > 0.3 * hb and (t[3] - t[1]) >= 0.75 * hb and val(t) and not other_main(t)
           and max(t[0] - b[2], b[0] - t[2]) < 1.5 * hb and abs((t[1] + t[3]) - (b[1] + b[3])) < 1.0 * hb]
    if len(two) != 1: return r
    up_ = ' '.join(q[4] for q in T).upper()
    if r.get('multi') or re.search(r'ПРИ ПОКУПК|БОЛЕЕ ШТ|ОТ ?\d ?ШТ|ЗА ?КАЖДУЮ', up_): return r   # мультипак/«при покупке от N шт» — не цена за 1 шт
    t2 = two[0]; v2 = val(t2); v1 = r['price']
    try: f1, f2 = float(v1), float(v2)
    except ValueError: return r
    if abs(f1 - f2) < 0.01 or not (0.4 < f1 / f2 < 2.5): return r
    d1, d2 = dark_share(img, b, hb), dark_share(img, t2[:4], t2[3] - t2[1])
    if d1 > 0.35 and d1 > 1.6 * d2: main, sec, how = v1, v2, 'в чёрном кружке'
    elif d2 > 0.35 and d2 > 1.6 * d1: main, sec, how = v2, v1, 'в чёрном кружке'
    elif not same_bg(img, b, t2[:4], hb): return r   # кружка нет и фон разный — это соседний ценник, не наш
    else: main, sec, how = (v1, v2, 'кружок не найден — наименьшая') if f1 <= f2 else (v2, v1, 'кружок не найден — наименьшая')
    if float(sec) < float(main): sec = ''   # цена в кружке не наименьшая — вторую не пишем, чтобы итог остался ценой в кружке
    r = dict(r); r['price'] = main; r['card_price'] = main
    if sec: r['old'] = sec   # вторая крупная цена того же ценника (без карты) — вторая цена, правило 2
    r['flags'] = [f for f in r['flags'] if f not in ('рядом ещё крупное число', 'акция без второй цены')]
    r['circle'] = how; r['conf'] = max(r['conf'], 0.9) if not [f for f in r['flags'] if f not in ('ценник у края кадра',) and not (OWN and f == 'старая цена: копейки не прочитаны')] else r['conf']   # патч 24: копейки старой цены — в примечание, не в «Проверить»
    return r

def same_seg(b, seg):
    """Патч 17: крупная цена — в том же прямоугольнике ценника, что и название (центр цены внутри ценника)."""
    return in_seg(b, seg)

def own_tag(T, pb, others=(), tight=False):
    """Патч 23 (top-5 тип 3, правило автора): в одном прямоугольнике оказались два ценника (Магнит, Пятёрочка: одна крупная цена
    на ценник). Есть вторая крупная цена в том же ряду — граница посередине между её копейками/подписями и нашей ценой;
    текст за границей (чужие цена, старая цена, название) отбрасываем. -> (T, граница или None)"""
    hb = pb[3] - pb[1]; cy = (pb[1] + pb[3]) / 2; cut = None
    num = lambda q: re.fullmatch(r'\d{2,4}|\d{1,4}[.,]\d{2}', q[4].replace(' ', ''))
    row = lambda q: (q[3] - q[1]) >= 0.6 * hb and abs((q[1] + q[3]) / 2 - cy) < 0.6 * hb and (q[2] <= pb[0] or q[0] >= pb[2])
    row2 = lambda q: (q[3] - q[1]) >= 0.5 * hb and abs((q[1] + q[3]) / 2 - cy) < 0.6 * hb and (pb[0] - q[2] >= 0.5 * hb or q[0] - pb[2] >= 0.5 * hb)   # вплотную — своя старая цена, не сосед
    oth = [q for q in T if num(q) and row(q)] + ([list(o[:4]) + ['', 1.0] for o in others if row2(o)] if tight else [])   # и крупные цены соседних ценников кадра
    L = [q for q in oth if q[2] <= pb[0]]; R = [q for q in oth if q[0] >= pb[2]]
    lo, hi = None, None
    if L:
        o = max(L, key=lambda q: q[2]); band = (o[1] - 0.5 * (o[3] - o[1]), o[3] + 0.3 * (o[3] - o[1]))
        ext = max([o[2]] + [q[2] for q in T if (num(q) or re.search(r'(?i)py[6б]|руб', q[4])) and o[0] < (q[0] + q[2]) / 2 < pb[0] and band[0] <= (q[1] + q[3]) / 2 <= band[1] and q[2] < pb[0] and q[0] <= o[2] + 0.3 * (o[3] - o[1])])   # копейки/«руб» соседа — вплотную к его цене
        lo = min(ext + 0.3 * (o[3] - o[1]), (ext + pb[0]) / 2) if tight else (ext + pb[0]) / 2   # Магнит: ценник соседа кончается сразу за его копейками/«руб/шт»
    if R:
        o = min(R, key=lambda q: q[0])
        ext = max([pb[2]] + [q[2] for q in T if (num(q) or re.search(r'(?i)py[6б]|руб', q[4])) and pb[2] - 0.2 * hb < q[0] and q[2] < o[0] and abs((q[1] + q[3]) / 2 - cy) < 0.8 * hb])
        if tight: ext = max([ext] + [q[2] for q in T if num(q) and q[0] < pb[2] + 0.3 * hb and q[2] < o[0] and pb[1] - 0.8 * hb <= (q[1] + q[3]) / 2 <= pb[3] + 0.3 * hb])   # своя старая цена над копейками
        hi = min(ext + 0.05 * hb, (ext + o[0]) / 2) if tight else (ext + o[0]) / 2   # Магнит: цена у правого края ценника
    if lo is None and hi is None: return T, None
    T2 = [q for q in T if (lo is None or (q[0] + q[2]) / 2 >= lo) and (hi is None or (q[0] + q[2]) / 2 <= hi)]
    return T2, (lo, hi)

def in_seg(t, seg):
    cx, cy = (t[0] + t[2]) / 2, (t[1] + t[3]) / 2
    return seg[0] <= cx <= seg[2] and seg[1] <= cy <= seg[3]

STRIKE = os.environ.get('TS_STRIKE', '1') != '0'   # 0.3.9.3 патч 13
STRIKE_MAP = {'0': '86', '8': '0', '6': '0', '1': '7', '7': '1'}

def multi_hint(up):
    return bool(re.search(r'НА ?ВТОР|1 ?\+ ?1|2 ?\+ ?1|ОТ ?\d ?ШТ', up))

def strike_variants(v):
    """«109.99» -> [(число замен, вариант)]: 0↔8, 0↔6, 1↔7 в рублях, 1–2 замены."""
    rub, kop = v.split('.'); out = []
    for i, ch in enumerate(rub):
        for c in STRIKE_MAP.get(ch, ''):
            r1 = rub[:i] + c + rub[i + 1:]
            if r1[0] != '0': out.append((1, f'{r1}.{kop}'))
            for j in range(i + 1, len(rub)):
                for c2 in STRIKE_MAP.get(rub[j], ''):
                    r2 = r1[:j] + c2 + r1[j + 1:]
                    if r2[0] != '0': out.append((2, f'{r2}.{kop}'))
    return out

def tight(img, box, pb, strict=False):
    """Уточнение рамки по цвету фона под ценой (жёлтый / белый)."""
    x0, y0, x1, y1 = [int(v) for v in box]; h = pb[3] - pb[1]
    a = img[y0:y1, x0:x1]
    if a.size == 0: return None if strict else box
    s = min(1.0, 500 / max(a.shape[:2])); sm = cv2.resize(a, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(sm, cv2.COLOR_RGB2HSV)
    px0, py0, px1, py1 = [int((v - o) * s) for v, o in zip(pb, (x0, y0, x0, y0))]
    reg = hsv[max(0, py0):py1, max(0, px0):px1].reshape(-1, 3)
    if len(reg) == 0: return None if strict else box
    lt = reg[reg[:, 2] >= np.percentile(reg[:, 2], 60)]
    hm, sm_, vm = np.median(lt, 0)
    if sm_ > 80: m = (np.abs(hsv[..., 0].astype(int) - hm) < 12) & (hsv[..., 1] > sm_ * 0.55) & (hsv[..., 2] > vm * 0.6)
    else: m = (hsv[..., 1] < max(60, sm_ * 2)) & (hsv[..., 2] > vm * 0.72)
    m = m.astype(np.uint8) * 255
    k = max(3, int(0.35 * h * s)); m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m)
    cx = min(max(int(((pb[0] + pb[2]) / 2 - x0) * s), 0), lab.shape[1] - 1); cy = min(max(int(((pb[1] + pb[3]) / 2 - y0) * s), 0), lab.shape[0] - 1)
    l = lab[cy, cx]
    if l == 0:
        win = lab[max(0, cy - k):cy + k, max(0, cx - k):cx + k]; v = win[win > 0]
        if len(v) == 0: return None if strict else box
        l = np.bincount(v).argmax()
    bx, by, bw, bh, ar = st[l]
    X0 = x0 + bx / s; Y0 = y0 + by / s; X1 = x0 + (bx + bw) / s; Y1 = y0 + (by + bh) / s
    if X1 - X0 < 1.3 * (pb[2] - pb[0]) or Y1 - Y0 < 1.2 * h or ar < 0.25 * bw * bh: return None if strict else box
    pad = 0.08 * h
    return [max(x0, X0 - pad), max(y0, Y0 - pad), min(x1, X1 + pad), min(y1, Y1 + pad)]

# ---------------- разбор текста ценника ----------------
LAT_UP = str.maketrans('ABCEHKMOPTXY', 'АВСЕНКМОРТХУ')
LAT = str.maketrans('ABCEHKMOPTXaceopxy', 'АВСЕНКМОРТХасеорху')
def cyr(w):
    if re.search('[А-Яа-яЁё]', w) and re.search('[A-Za-z]', w): w = w.translate(LAT)
    return w
NAMEX = re.compile(r'^B[bBЬ]l?-?$|^Вb-?$|^[Гr][ОO0]-?\.?$|^Д[АA]$|Безк|БЕЗК|^X5$|^UXS$|^Rs$|^CD$|^Gxs$|КАРТ|KAPT|ЦЕНН|ЛИНЕЙ|ВЫГОД|руб|РУБ|кешб|КЕШБ|КЁШБ|КЭШБ|КЕШЕ|^\W*АПЕЛЬС?ИН\W*$|КАРТОЙ ?АПЕЛ|Пр[оО]и[зв]|Пронз|Изгот|Перекр|СКИДК|Без к|без к|БЕЗ К|6E3|5E3|Отзыв|e-mail|тел[.:/]|ПОКАР|ПО КАР|Цена за|ЦЕНА ЗА|^Цена|^ЦЕНА|WT\.|^шт|за 1 ?(кг|л|шт)|Дата|ДАТА|Код|КОД|арт\.|Арт|www|http|Магнит(?! ?/)|МАГНИТ(?! ?/)|ДИКСИ|Дикси|Красное|КРАСНОЕ|Пятёроч|ПЯТЕРОЧ|Пятероч|Моя цена|МОЯ ЦЕНА|Товар недели|ТОВАР НЕДЕЛИ|до \d|ДО \d|Россия$|РОССИЯ$|Страна', re.I)
KOP3 = re.compile(r"^(\d{2})[09PР₽R]$")   # 0.5.0: «99R» — латинская R вместо «₽»
KOP_OK = re.compile(r"^[.,'’]?(\d{2})[рpРP₽Rr'’.]?$")   # 0.5.0: «99R» (жёлтый ценник Пятёрочки 32,99)

# копейки, которые реально встречаются у сети (по эталонам akcenty/26.10); прочие — повод проверить
KOP_ZOOM_OK = {'pyat': ('99', '49', '90', '89', '79', '69', '59', '39', '29', '19'), 'dixy': ('90', '99'),   # патч 19: «обычные» копейки сети для дочитывания в увеличении
               'magnit': ('99', '90', '49', '89', '79', '69', '59', '39', '29', '19'), 'perek': ('99', '90', '49'), 'kb': ('99', '89', '69', '90')}
KOP_USUAL = {'pyat': ('99',), 'perek': ('99', '00'), 'magnit': ('99',), 'dixy': ('90', '99', '00'), 'kb': ('99', '89', '69', '90')}
_ZF_OFF = False


def parse_tag(*a, **k):
    """Патч 27: если в названии О→0 заменено, _nraw — название того же разбора без замены (длины прочтений сравниваются как до патча)."""
    global _ZF_OFF
    r = _parse_tag27(*a, **k)
    if r.pop('_zf', False):
        _ZF_OFF = True
        try: r['_nraw'] = _parse_tag27(*a, **k).get('name')
        finally: _ZF_OFF = False
    return r


P45 = os.environ.get('TS_P45', '1') != '0'
P47 = os.environ.get('TS_P47', '1') != '0'   # патч 47 (автор 08.11.2026 23:4x): «СОЦ. ЦЕНА» Дикси — нормальная цена   # патч 45 (утверждено автором 08.11.2026)
BD_OK = 'больше = дешевле: итог = цена за 1 шт (обе цены прочитаны)'
_BDW = re.compile(r'ДЕШЕВЛЕ|Е?ШЕВЛЕ|ЕВЛЕ|ОЛЬШЕ|ЛЬШЕ|ЬШЕ|ЬWЕ|БОЛЬШ')


def _name_vids(name):
    """виды товара шаблонов в названии (для защиты «СВЕКЛА1КГ КАРТОФЕЛЬ»); None — не удалось."""
    try:
        from fabrika import match as _M
        return _M.merged_vids(_M.tag_attrs(dict(name=name)), _M.templates()) or None
    except Exception: return None


def _bd45(T, big, pf, chain):
    """Патч 45 п.1: ценник Пятёрочки «Больше = дешевле»: слева «БОЛЬШЕ / ДЕШЕВЛЕ», «ОТ 2 ШТ» на уровне крупной цены и «ЗА 1 ШТ» ниже;
    крупная цена — «от 2 шт», цена за 1 шт — рубли+копейки ниже крупной. -> (цена за 1 шт или '', копейки прочитаны)."""
    if chain != 'pyat': return '', False
    hb = big[3] - big[1]; U = lambda q: q[4].upper().replace(' ', '').translate(LAT_UP)
    left = [q for q in T if (q[0] + q[2]) / 2 < big[0] and big[1] - 1.5 * hb < (q[1] + q[3]) / 2 < big[3] + 1.5 * hb]
    words = any(_BDW.search(U(q)) for q in left)
    two = [q for q in left if re.fullmatch(r'2\w?', U(q)) and big[1] - 0.2 * hb < (q[1] + q[3]) / 2 < big[3] + 0.3 * hb]
    one = [q for q in left if re.fullmatch(r'[1I]', U(q)) and two and (q[1] + q[3]) / 2 > (two[0][1] + two[0][3]) / 2 and abs(q[0] - two[0][0]) < 0.6 * hb]
    if not (words and two and one): return '', False
    bcy = (big[1] + big[3]) / 2
    low = [q for q in T if q is not big and re.fullmatch(r'\d{2,4}', q[4].replace(' ', '')) and 0.3 * hb < (q[3] - q[1]) < 0.8 * hb
           and (q[1] + q[3]) / 2 > bcy and q[1] < big[3] + 0.8 * hb and q[2] > big[0] and q[0] < big[2] + 0.5 * hb]
    for a in sorted(low, key=lambda q: q[1]):
        ha = a[3] - a[1]
        kk = [b for b in T if b is not a and b is not big and KOP_OK.match(b[4].replace(' ', '')) and -0.3 * ha <= b[0] - a[2] < 0.8 * ha and abs(b[1] - a[1]) < 0.5 * ha]
        for v, k in ([(f"{int(a[4].replace(' ', ''))}.{KOP_OK.match(kk[0][4].replace(' ', '')).group(1)}", True)] if kk else []) + [(f"{int(a[4].replace(' ', ''))}.99", False)]:
            if pf < float(v) <= 2 * pf: return v, k
    return '', False


def _parse_tag27(T, chain, edge=False, pb=None):
    """T: токены вырезки [x0,y0,x1,y1,text,conf]. -> dict полей + флаги."""
    T = [[a, b, c, d, ' '.join(cyr(w) for w in t.split()), cf] for a, b, c, d, t, cf in T]
    txt = ' | '.join(t[4] for t in sorted(T, key=lambda t: (t[1], t[0])))
    up = txt.upper(); flags = []; conf = 1.0; conf_old = 1.0
    # крупные рубли: самый высокий чисто цифровой токен (или «рубли+копейки» одним токеном)
    T = [[a, b, c, d, re.sub(r'^(\d{1,5})[.,]$', r'\1', t), cf] for a, b, c, d, t, cf in T]
    # 0.3.9.3: «59.999» (лишняя цифра после копеек), «189.90!» -> 189.90
    T = [[a, b, c, d, re.sub(r'^(\d{1,5}[.,](?:\d{2}(?=[!|\'"’`])|(?:99|90)(?=\d)))[\d!|\'"’`]$', r'\1', t.strip()), cf] for a, b, c, d, t, cf in T]
    dig = [t for t in T if re.fullmatch(r'\d{1,5}([.,]\d{2})?', t[4].replace(' ', ''))]
    if pb is not None:
        ph = pb[3] - pb[1]
        for t in T:   # 0.3.9.3: крупная «189..» на самом якоре (две точки) — это рубли 189
            if re.fullmatch(r'\d{1,5}\.\.', t[4].strip()) and (t[3] - t[1]) > 0.55 * ph and t[0] < pb[2] and t[2] > pb[0] and t[1] < pb[3] and t[3] > pb[1]:
                t[4] = t[4].strip()[:-2]; dig.append(t)
        near = [t for t in dig if t[0] < pb[2] + 0.3 * ph and t[2] > pb[0] - 0.3 * ph and t[1] < pb[3] + 0.3 * ph and t[3] > pb[1] - 0.3 * ph and (t[3] - t[1]) > 0.55 * ph]
        if SEG and not near and dig:   # 0.3.9.3 патч 11: на месте якоря крупных рублей нет («29%» в круге) — не берём чужие цифры из рамки
            dig = []
        dig = near or dig
        tall = max(dig, key=lambda t: t[3] - t[1]) if dig else None
        if tall and not (pb[0] - 1.0 * ph < (tall[0] + tall[2]) / 2 < pb[2] + 1.0 * ph):   # 0.3.9.3: самое крупное число далеко от якоря (соседний «99169» вместо «299»)
            th = tall[3] - tall[1]; junk = len(re.sub(r'\D', '', tall[4])) >= 5 and '.' not in tall[4] and ',' not in tall[4]
            cen = [t for t in dig if pb[0] - 0.3 * ph < (t[0] + t[2]) / 2 < pb[2] + 0.3 * ph and (junk or (t[3] - t[1]) >= 0.85 * th)]
            dig = cen or dig   # только склейка «99169» или почти такая же крупная цифра у якоря; копейки «99» у якоря — не крупная цена
    big = max(dig, key=lambda t: t[3] - t[1]) if dig else None
    price = ''; kop_found = False
    had_old = False; bad = ''; bad_val = None   # 0.3.9.3: «невозможная» цена -> пусто + «проверить» (решение в конце разбора)
    def kop_cut(b, h):
        # копейки есть, но не прочитаны (обрезаны краем/смазаны): мелкая 1–2-значная цифра вплотную справа -> «1399» это рубли, а не 13.99
        return any(t is not b and re.fullmatch(r'\d{1,2}', t[4].replace(' ', '')) and b[2] - 0.3 * h <= t[0] < b[2] + 0.6 * h
                   and (t[3] - t[1]) < 0.7 * h and t[1] < b[3] for t in T)
    # пары «мелкие рубли + копейки» (старая цена / без карты) — отмечаем, чтобы не принять их копейки за копейки крупной цены
    pairs = []; used = set()
    for a_ in T:
        if a_ is big or not re.fullmatch(r'\d{2,5}', a_[4].replace(' ', '')): continue
        ha = a_[3] - a_[1]
        if big and ha > 0.75 * (big[3] - big[1]): continue
        for b_ in T:
            if b_ is a_ or b_ is big: continue
            m2 = KOP_OK.match(b_[4].replace(' ', ''))
            if m2 and -0.15 * ha <= b_[0] - a_[2] < 0.6 * ha and abs(b_[1] - a_[1]) < 0.45 * ha and (b_[3] - b_[1]) < 0.95 * ha:
                pairs.append((f'{int(a_[4].replace(" ", ""))}.{m2.group(1)}', a_)); used.add(id(a_)); used.add(id(b_)); break
    kop_id = None
    if big:
        h = big[3] - big[1]; s = big[4].replace(' ', '').replace(',', '.')
        if '.' in s:
            price = s; kop_found = True
        else:
            ks = [t for t in T if t is not big and id(t) not in used and big[2] - 0.45 * h <= t[0] < big[2] + 1.0 * h and t[1] > big[1] - 0.3 * h and t[3] < big[3] + 0.45 * h
                  and (t[3] - t[1]) < 0.7 * h and (KOP_OK.match(t[4].replace(' ', '')) or KOP3.match(t[4].replace(' ', '')))]
            # патч 28: «050» (овал «шт.» под нечитаемыми копейками) -> «05» — трёхзначное чтение с хвостом-«₽» берём как копейки
            # только если копейки обычны для сети; иначе — как раньше «копейки не прочитаны» (Проверить)
            k3 = [t for t in ks if not KOP_OK.match(t[4].replace(' ', '')) and t[4].replace(' ', '')[0] == '0' and t[4].replace(' ', '')[-1] != '9' and KOP3.match(t[4].replace(' ', '')).group(1) not in KOP_ZOOM_OK.get(chain, ('99', '90'))]   # только «0x0» (IMG_1553 «050»); «349» (старая цена) и «340» (копейки 34₽ мультипака, IMG_1526) не трогаем
            if k3: ks = [t for t in ks if all(t is not q for q in k3)]; used.update(id(q) for q in k3)   # и старой ценой «50.99» не становится
            if OWN and chain == 'pyat':   # патч 24 (Пятёрочка): копейки крупной цены — верхний индекс справа; не нижняя строка («за 1 шт 43») и не мелкая цена «189 | 99» над ней
                ks = [t for t in ks if (t[1] + t[3]) / 2 < big[3] - 0.25 * h and not (t[1] < big[1] - 0.1 * h and any(
                    q is not t and KOP_OK.match(q[4].replace(' ', '')) and abs(q[1] - t[1]) < 0.5 * (t[3] - t[1]) and q[0] > (t[0] + t[2]) / 2 for q in T))]
            if ks:
                k = min(ks, key=lambda t: (0 if re.search('[PР₽рpR]', t[4]) else 1, abs(t[0] - big[2]) + 0.5 * abs(t[1] - big[1])))
                mm = KOP_OK.match(k[4].replace(' ', '')) or KOP3.match(k[4].replace(' ', ''))
                kop = mm.group(1); kop_found = True; kop_id = id(k)
                if FIX['OLD'] and CHAINS.get(chain, {}).get('old_near'): used.add(id(k))  # копейки крупной цены не могут быть старой ценой
                conf = min(conf, k[5])
                price = f'{int(s)}.{kop}'
            elif len(s) >= 4 and (big[2] - big[0]) > 1.6 * h and not kop_cut(big, h):
                price = f'{int(s[:-2])}.{s[-2:]}'; flags.append('копейки слиты с рублями'); conf = min(conf, 0.7)
                if s[-2:] not in KOP_USUAL.get(chain, ('99', '90', '00')):   # 0.3.9.3: «3591» -> 35.91, «3004» (-30%) -> 30.04, «2344» -> 23.44
                    bad, bad_val = f'склейка «{s}»: копейки .{s[-2:]} не бывают у сети', price
            else:
                price = f'{int(s)}.99' if chain in ('pyat', 'perek', 'magnit') else f'{int(s)}.00'
                flags.append('копейки не прочитаны'); conf = min(conf, 0.5)
                rub_under = any(re.fullmatch(r'(РУБ|PY[6Б]|РУ[6Б]|PYБ)\.?', t[4].replace(' ', '').upper()) and big[0] <= (t[0] + t[2]) / 2 <= big[2]
                                and big[3] - 0.15 * h <= t[1] <= big[3] + 0.6 * h for t in T)   # белый ценник «99 / РУБ / за шт» — целые рубли
                if chain == 'dixy' and price.endswith('.00') and not rub_under:   # 0.3.9.3: у Дикси «.00» — догадка, а не цена (обрез, «70%», граммы)
                    bad, bad_val = f'крупно «{s}», копейки не прочитаны (у Дикси .90/.99 — догадка .00 не ставим)', price
        conf = min(conf, big[5])
    else:
        flags.append('крупная цена не найдена'); conf = 0.0
    d_big = None; klub = None
    if big and not kop_found and re.fullmatch(r'[1-9]\d?', big[4].replace(' ', '')):
        v_ = int(big[4].replace(' ', '')); d_ = v_ * 10 if v_ < 10 else v_
        if 10 <= d_ <= 90 and d_ % 5 == 0: d_big = d_   # крупное «70»/«7»/«20» без копеек — скорее процент в круге, чем цена
    if chain == 'dixy' and d_big and not re.search(r'КАЖД|ЕДИНИЦ', up):
        h = big[3] - big[1]; bcy = (big[1] + big[3]) / 2; cand = []
        for a_ in T:
            if a_ is big or not re.fullmatch(r'\d{2,4}', a_[4].replace(' ', '')): continue
            ha = a_[3] - a_[1]
            if ha < 0.5 * h or (a_[0] + a_[2]) / 2 > big[0] or abs((a_[1] + a_[3]) / 2 - bcy) > 1.2 * h or big[0] - a_[2] > 3 * h: continue
            for b_ in T:
                m2 = KOP_OK.match(b_[4].replace(' ', ''))
                if b_ is not a_ and b_ is not big and m2 and -0.3 * ha <= b_[0] - a_[2] < 0.8 * ha and abs(b_[1] - a_[1]) < 0.5 * ha and (b_[3] - b_[1]) < 0.8 * ha:
                    cand.append((a_, b_, m2.group(1))); break
        cash = re.search(r'К[ЕЭ][ШWЩ]Б|[КK][EЕЭ][ШWЩ]Б|БЭК', up)   # «КЕШБЭК 20%» — не скидка на 2-й товар
        if cand and (cash or re.search(r'СКИ|CKИ|CKN|СКN|ВТОР|BТОР|ТОВАР', up)):
            a_, b_, kp = max(cand, key=lambda c_: c_[0][3] - c_[0][1])
            used.add(id(big)); used.add(id(a_)); used.add(id(b_))
            flags = [f for f in flags if f != 'копейки не прочитаны']
            b0 = big[4].strip(); big = a_; price = f'{int(a_[4].replace(" ", ""))}.{kp}'; kop_found = True
            if cash:
                flags.append(f'крупное «{b0}» — кешбэк {d_big}% по карте, цена — без кешбэка'); d_big = None
            else:
                flags.append(f'«Клуб друзей»: крупное «{b0}» — скидка {d_big}% на 2-й товар, итог = цена за 1 шт')
                klub = d_big
            conf = min(0.85, a_[5], b_[5]); bad = ''; bad_val = None
    # прочие суммы: старая/без карты/за кг
    oth = list(pairs); merged = set(); explicit = {v for v, _ in pairs}
    for t in T:
        if t is big or id(t) in used and klub: continue
        s = t[4].replace(' ', '')
        m1 = re.fullmatch(r'(\d{1,5})[.,](\d{2})[рpР₽]?', s)
        m = m1 or (re.fullmatch(r'(\d{2,4})(\d{2})', s) if big and (t[3] - t[1]) < 0.6 * (big[3] - big[1]) else None)
        if m:
            v = f'{int(m.group(1))}.{m.group(2)}'
            if v != price:
                oth.append((v, t)); (explicit if m1 else merged).add(v)   # 0.3.9.3: «94530» без точки (штрихкод/дата) — отдельно
    # исключаем «цену за кг/л» (подпись рядом) — грубо: сумма в строке со словами «за 1»/«кг»
    def near_unit(t):
        return any(re.search(r'за ?1|1 ?кг|1 ?л\b|за кг|ЗА 1|1КГ', q[4], re.I) and abs((q[1] + q[3]) / 2 - (t[1] + t[3]) / 2) < 1.2 * (t[3] - t[1]) for q in T)
    oth2 = [(v, t) for v, t in oth if not near_unit(t)]
    pf = float(price) if price else 0
    old = ''
    hi = [(v, t) for v, t in oth2 if pf < float(v) <= 4 * pf and not (v in merged and v not in explicit and float(v) > 2 * pf)]
    near_old = FIX['OLD'] and CHAINS.get(chain, {}).get('old_near') and big
    if near_old:
        hb_ = big[3] - big[1]; bcx = (big[0] + big[2]) / 2; bcy = (big[1] + big[3]) / 2
        def _near(t):
            cx = (t[0] + t[2]) / 2; cy = (t[1] + t[3]) / 2
            return big[0] - 1.0 * hb_ < cx < big[2] + 1.5 * hb_ and big[1] - 1.6 * hb_ < cy < big[3] + 1.0 * hb_
        hi = [(v, t) for v, t in hi if _near(t)]
    if OWN and kop_id: hi = [(v, t) for v, t in hi if id(t) != kop_id]
    if hi:
        if near_old:  # ближайшая к крупной цене (а не самая крупная — та бывает от соседнего ценника)
            old = min(hi, key=lambda vt: abs((vt[1][0] + vt[1][2]) / 2 - bcx) + abs((vt[1][1] + vt[1][3]) / 2 - bcy))[0]
        else:
            old = max(hi, key=lambda vt: vt[1][3] - vt[1][1])[0]
        if not re.search(r'[09]$', old):
            flags.append('старая цена: необычные копейки')
            if P45: conf_old = min(conf_old, 0.8)   # патч 45 (автор): обычная цена в расценку не идёт — не сомнительно
            else: conf = min(conf, 0.8)
    _bd = any(re.search(r'ДЕШЕВЛЕ|ЕШЕВЛЕ', t[4].upper()) for t in T) or any(re.search(r'БОЛЬШЕ|ОЛЬШЕ', t[4].upper()) and (
        not (OWN and big) or (t[1] + t[3]) / 2 >= big[1] - 0.5 * (big[3] - big[1])) for t in T)   # патч 23: «БОЛЬШЕ ЕЩЁ ВКУСА» на упаковке над ценником — не акция
    if hi: pass
    elif big and pf and _bd:
        # «Больше = дешевле»: ниже крупной цены — обычная цена за 1 шт тем же крупным шрифтом
        hb = big[3] - big[1]
        lo = [t for t in T if t is not big and re.fullmatch(r'\d{2,4}', t[4].replace(' ', '')) and (t[3] - t[1]) > 0.55 * hb and big[3] - 0.3 * hb < t[1] < big[3] + 1.0 * hb and abs(t[0] - big[0]) < 1.0 * hb]
        if lo and int(lo[0][4].replace(' ', '')) >= int(float(price)):
            old = f"{int(lo[0][4].replace(' ', ''))}.{price.split('.')[1] if price else '99'}"; flags.append('обычная цена: копейки как у акционной')
    if not old and big and pf:
        # старая цена без прочитанных копеек: мелкое целое число больше крупной цены (179 | …, 1499 → 149.99)
        hb = big[3] - big[1]; cands = []; paired = []
        for t in T:
            if t is big or id(t) in used: continue
            if OWN and id(t) == kop_id: continue   # патч 24: копейки самой цены («89 | 99») — не старая цена 99.99
            v = t[4].replace(' ', '')
            if OWN and '.' in price and t[0] >= big[2] - 0.2 * hb and t[0] < big[2] + 0.6 * hb and t[1] >= big[1] - 0.2 * hb and t[3] <= big[3] + 0.3 * hb \
                    and len(v) == 3 and v[:2] == price.split('.')[1]: continue   # патч 24: «99₽» прочитано как «992» — это копейки цены, не старая цена
            if not re.fullmatch(r'\d{2,4}', v) or not (0.15 * hb < (t[3] - t[1]) < 0.75 * hb): continue
            if near_unit(t): continue
            if near_old and not _near(t): continue
            th = t[3] - t[1]
            kk = [q for q in T if q is not t and q is not big and id(q) != kop_id and KOP_OK.match(q[4].replace(' ', '')) and -0.4 * th <= q[0] - t[2] < 0.8 * th
                  and abs(q[1] - t[1]) < 0.5 * th and (q[3] - q[1]) < 0.9 * th] if OWN else []
            if kk:   # патч 24: мелкие копейки старой цены справа сверху («159 | 99») — прочитаны
                c_ = f'{int(v)}.{KOP_OK.match(kk[0][4].replace(" ", "")).group(1)}'
                if pf < float(c_) <= 3 * pf: paired.append(c_); continue
            for c_ in ([f'{int(v)}.99'] + ([f'{int(v[:-1])}.99', f'{int(v[:-2])}.{v[-2:]}'] if len(v) >= 3 else [])):
                if pf < float(c_) <= 3 * pf: cands.append(c_); break
        if paired: old = paired[0]
        elif cands:
            old = cands[0]; flags.append('старая цена: копейки не прочитаны')
            if OWN: old_note0 = f'старая цена {old}: копейки не прочитаны (основная цена верная — в «Проверить» не отправлено, правило автора)'
            elif P45: conf_old = min(conf_old, 0.8)
            else: conf = min(conf, 0.8)
    up = up.replace('BBL', 'ВЫ').replace('BBI', 'ВЫ').replace('BB', 'ВЫ').translate(LAT_UP)
    disc = re.findall(r'[-–]\s?(\d{1,2})\s?%', txt)
    old_note = locals().get('old_note0', '')
    if STRIKE and not old and big and pf and disc and not multi_hint(up):
        # 0.3.9.3 патч 13: зачёркнутая старая цена читается с ошибкой (189.99 -> «109.99»): мелкое число слева/над крупной ценой
        # меньше текущей -> пробуем путаницы 0↔8, 0↔6, 1↔7 и берём вариант, который сходится со скидкой на ценнике
        hb = big[3] - big[1]; got = {}
        for t in T:
            v = t[4].replace(' ', '').replace(',', '.')
            if t is big or not re.fullmatch(r'\d{2,5}\.\d{2}', v) or not (t[3] - t[1]) < 0.75 * hb: continue
            if (t[0] + t[2]) / 2 > big[2] or float(v) >= pf: continue
            for n_, w in strike_variants(v):
                fw = float(w)
                if fw > pf and any(abs((fw - pf) / fw * 100 - int(x)) <= 2.0 for x in disc):
                    got.setdefault(n_, set()).add(w)
        if got:
            best = got[min(got)]
            if len(best) == 1:
                old = best.pop(); old_note = f'старая цена зачёркнута, прочитана по скидке −{disc[0]}%'
    old_strike = ''
    if OWN and big and pf:   # патч 24: зачёркнутая старая цена над ценой («2499» + мелкие «99», последняя цифра — это копейки) — в примечание
        hb = big[3] - big[1]
        for t in T:
            v = t[4].replace(' ', '')
            if t is big or not re.fullmatch(r'\d{3,5}', v) or not (0.25 * hb < (t[3] - t[1]) < 0.75 * hb) or (t[1] + t[3]) / 2 >= big[1]: continue
            th = t[3] - t[1]; dw = (t[2] - t[0]) / len(v)
            for q in T:
                mk = KOP_OK.match(q[4].replace(' ', ''))
                if q is t or not mk or not (t[0] + 0.5 * (t[2] - t[0]) < q[0] < t[2] + 0.3 * th) or abs(q[1] - t[1]) > 0.4 * th or (q[3] - q[1]) > 0.7 * th: continue
                n_ = max(0, int(round((t[2] - q[0]) / dw))) if q[0] < t[2] else 0
                rb = v[:-n_] if n_ else v
                if not rb or n_ > 1: continue
                w_ = f'{int(rb)}.{mk.group(1)}'
                if float(w_) > max(pf, float(old or 0)) and float(w_) <= 4 * pf: old_strike = w_
                break
            if old_strike: break
        if old_strike and old_strike != old:
            old_note = (old_note + '; ' if old_note else '') + f'зачёркнутая старая цена {old_strike}'
    card = (bool(re.search(r'ПО ?КАРТ|С ?КАРТ|ЦЕНА ПО|ПОКАРТ|БЕЗ ?К[АО]РТ', up)) and not re.search(r'КЕШБ|КЁШБ|КЕШЕ|КЭШБ|АПЕЛЬ|АПЕЛ', up)) or bool(re.search(r'БЕЗ ?К[АО]РТ', up))
    mech = []
    if disc: mech.append(f'-{disc[0]}%')
    if card: mech.append('по карте')
    if re.search(r'ВЫГОД|ВЫ-?\s?ГО|ВЫ-|\| ?Г[О0]-', up): mech.append('ВЫГОДНО')
    if _bd: mech.append('больше = дешевле')
    if re.search(r'МОЯ ?ЦЕН', up): mech.append('Моя цена')
    if re.search(r'ТОВАР НЕДЕЛИ', up): mech.append('Товар недели')
    m = re.search(r'ОТ ?(\d) ?ШТ', up)
    if m: mech.append(f'от {m.group(1)} шт')
    if re.search(r'1 ?\+ ?1', up): mech.append('1+1')
    if re.search(r'КЕШБ|КЁШБ|КЕШЕ|KEWE|КЭШБ', up): mech.append('кешбэк')
    # --- правило 0.2.0: итог — цена за ОДНУ единицу. Акции «-N% на второй товар», «1+1», «от N шт», «больше = дешевле»
    # в итог не идут: ставим обычную цену за 1 шт, механику с акционной цифрой пишем в «Механику».
    multi = ''
    upm = up   # 0.3.9.3: надписи акции ищем только рядом с этой ценой (иначе «НА ВТОРОЙ ТОВАР»/«2+1» соседнего ценника)
    if big:
        hb_ = big[3] - big[1]
        upm = ' | '.join(t[4] for t in sorted(T, key=lambda t: (t[1], t[0])) if big[0] - 2.6 * hb_ < (t[0] + t[2]) / 2 < big[2] + 4.5 * hb_
                         and big[1] - 2.5 * hb_ < (t[1] + t[3]) / 2 < big[3] + 3.0 * hb_).upper()
        upm = upm.replace('BBL', 'ВЫ').replace('BBI', 'ВЫ').replace('BB', 'ВЫ').translate(LAT_UP)
    upr = upm   # у Дикси круг «N% на второй товар» всегда справа от своей цены; левее — это круг соседнего ценника
    if big and chain == 'dixy' and not d_big:   # крупное «7»/«20» — сам круг, подписи акции левее него
        upr = ' | '.join(t[4] for t in sorted(T, key=lambda t: (t[1], t[0])) if big[0] - 0.3 * hb_ < (t[0] + t[2]) / 2 < big[2] + 4.5 * hb_
                         and big[1] - 2.5 * hb_ < (t[1] + t[3]) / 2 < big[3] + 3.0 * hb_).upper()
        upr = upr.replace('BBL', 'ВЫ').replace('BBI', 'ВЫ').replace('BB', 'ВЫ').translate(LAT_UP)
    _bd45v, _bd45k = (_bd45(T, big, pf, chain) if (P45 and big and pf) else ('', False))   # патч 45 п.1
    if FIX['MULTI'] and price and not re.search(r'СТАРАЯ ?ЦЕН', up):  # «Старая цена» — обычная скидка, не мультипак
        if _bd45v: multi = 'больше = дешевле'
        elif klub: multi = 'на 2-й товар'
        elif re.search(r'ВТОР(ОЙ|УЮ|ОГО)|КАЖДУЮ ?ВТ|НА ?ВТ\b|НАВТ|2-?Й ТОВАР', upr): multi = 'на 2-й товар'
        elif re.search(r'[12] ?\+ ?1', upm): multi = re.search(r'([12]) ?\+ ?1', upm).group(1) + '+1'
        elif re.search(r'ОТ ?([2-9]) ?ШТ', upm): multi = 'от ' + re.search(r'ОТ ?([2-9]) ?ШТ', upm).group(1) + ' шт'
        elif _bd and re.search(r'БОЛЬШЕ|ОЛЬШЕ|ДЕШЕВЛЕ|ЕШЕВЛЕ', upm): multi = 'больше = дешевле'
        elif re.search(r'ЗА ?[2-9] ?ШТ|ПРИ ?ПОКУПКЕ[ |]*[2-9]|[2-9]-?Х И БОЛЕЕ', upm): multi = 'за несколько шт'
    # 0.3.9.3 (правило автора 04.11): «1+1»/«2+1» не учитываем — итог = обычная цена за 1 шт, напечатанная на ценнике.
    # У Дикси: мелко «Цена за 1шт 259.98», крупно 129.99 «цена за 1 шт при покупке 2-х» (= 259.98/2; у «2+1» = ×2/3).
    # OCR часто читает «1+1» как «I+T»/«T+T», «2+1» как «T+Z» — поэтому знак «+» рядом + проверка арифметикой.
    plus_n = 0; plus_ok = False
    if FIX['MULTI'] and price and big and multi in ('1+1', '2+1', 'за несколько шт'):
        hb_ = big[3] - big[1]
        m_ = re.search(r'([12]) ?\+ ?1', upm)
        m3 = re.search(r'ПРИ ?ПОКУПКЕ[ |]*([23])-?Х', upm)
        ptok = any(re.fullmatch(r"[12IТTlL|ZЗ7]\s?\+\s?[12IТTlL|ZЗ7]", t[4].strip()) for t in T
                   if big[0] - 2.6 * hb_ < (t[0] + t[2]) / 2 < big[2] + 4.5 * hb_ and big[1] - 2.5 * hb_ < (t[1] + t[3]) / 2 < big[3] + 3.0 * hb_)
        if m_: plus_n = int(m_.group(1)) + 1
        elif m3 and (ptok or multi == 'за несколько шт'): plus_n = int(m3.group(1))
        elif ptok: plus_n = -1   # «+» есть, сколько штук — не прочитано: пробуем 2 и 3
    if multi:
        promo_v = price; d0 = int(disc[0]) if disc else None
        def unitline(t):
            return any(re.search(r'КГ|100 ?Г|1 ?Л\b|ЗА ?КГ', q[4], re.I) and abs((q[1] + q[3]) / 2 - (t[1] + t[3]) / 2) < 1.2 * (t[3] - t[1]) for q in T)
        reg = [(v, t) for v, t in oth if float(v) > pf and not unitline(t)]
        ints = {q[4].replace(' ', '') for q in T}
        pick = None; old_m = ''
        if _bd45v:   # патч 45 п.1 (правило автора): «Больше = дешевле» — в итог всегда цена за 1 шт (нижняя), цена «от 2 шт» — в механику
            pick = _bd45v
            flags = [f for f in flags if not f.startswith('старая цена') and not f.startswith('обычная цена: копейки') and not (_bd45k and f == 'копейки не прочитаны')]
        if plus_n:
            for k_ in ([plus_n] if plus_n > 0 else [2, 3]):
                ok = [(v, t) for v, t in reg if v in explicit and abs(float(v) * (k_ - 1) / k_ - pf) <= 0.02]
                if ok:
                    pick = ok[0][0]; plus_ok = True; multi = f'{k_ - 1}+1'
                    flags = [f for f in flags if f != 'старая цена: необычные копейки']
                    flags.append(f'акция «{k_ - 1}+1» не учитывается: итог = обычная цена за 1 шт с ценника')
                    break
            if not pick and plus_n > 0 and big:
                # арифметика не сошлась (крупная прочитана с ошибкой): обычная «Цена за 1шт» — явная сумма рядом с подписью «за 1шт» (не «при покупке»)
                lab1 = [q for q in T if re.search(r'[З3]А ?1 ?Ш', q[4].upper().translate(LAT_UP)) and not re.search(r'ПОКУП|ПРИ', q[4].upper())]
                ex_ = [(v, t) for v, t in reg if v in explicit and float(v) <= plus_n * pf + 0.02
                       and any(abs((q[1] + q[3]) / 2 - (t[1] + t[3]) / 2) < 1.2 * (t[3] - t[1]) and q[2] <= t[0] + 0.5 * (t[3] - t[1]) for q in lab1)]
                if len(ex_) == 1:
                    pick = ex_[0][0]; plus_ok = True; multi = f'{plus_n - 1}+1'; conf = min(conf, 0.7)
                    flags.append(f'акция «{plus_n - 1}+1» не учитывается: обычная цена за 1 шт по подписи «Цена за 1шт» — проверить')
        # 0.3.9.3: «ЗА 1 ШТ БЕЗ КАРТЫ 74.99 / ЗА 1 ШТ ПО КАРТЕ 66.99 / ОТ 2 ШТ 59.99» (Магнит): подписи и суммы сверху вниз по порядку
        # 0.3.9.3 патч 09 (правило автора 04.11 «ЗА 1 ШТ тоже учитывай»): простая подпись «ЗА 1 ШТ» (без «БЕЗ КАРТЫ»/«ПО КАРТЕ») —
        # цена у неё = цена за 1 шт. Подпись читается и с типичными ошибками OCR: «ЗА1ШТ», «3А 1 ШТ», «ЗАТ ШТ», «2А1 ШТ», «ЗА! ШТ», «ЗАИШТ».
        LAB1 = r'(?<![А-ЯЁ])[З3]А ?1 ?Ш[ТT]|(?<![А-ЯЁ])(?:ЗА[Т!И]|2А1) ?Ш[ТT]'
        lab = sorted([q for q in T if re.search(LAB1, q[4].upper().translate(LAT_UP)) and not re.search(r'ПОКУП|ПРИ|ЦЕН', q[4].upper().translate(LAT_UP))
                      and (re.search(r'К[АО]РТ', q[4].upper().translate(LAT_UP)) or chain == 'magnit')], key=lambda q: q[1])
        kinds = []
        for q in lab:
            qu = q[4].upper().translate(LAT_UP).replace(' ', '')
            kinds.append('без' if re.search(r'БЕЗК', qu) else ('по' if re.search(r'ПОК[АО]РТ', qu) else ('?' if re.search(r'К[АО]РТ', qu) else 'шт')))
        if big and lab and (len(lab) >= 2 or kinds == ['шт']):
            vals = sorted([(v, t) for v, t in reg if v in explicit and (t[1] + t[3]) / 2 < (big[1] + big[3]) / 2], key=lambda vt: vt[1][1])
            if len(vals) == len(lab):
                one = ''
                for k_, (v, t) in zip(kinds, vals):
                    if k_ == 'без': old_m = v
                    elif k_ == 'по': pick = v
                    elif k_ == 'шт': one = v
                if pick:
                    if one and not old_m and float(one) > float(pick): old_m = one
                    flags.append('мультипак: обычная цена — «за 1 шт» по подписи')
                elif one:
                    pick = one; flags.append('мультипак: обычная цена — по подписи «ЗА 1 ШТ»')
                elif old_m: pick, old_m = old_m, ''; flags.append('мультипак: обычная цена — «за 1 шт без карты» по подписи')
        dd = [d for d in ([d0] if d0 else []) + [int(x) for x in re.findall(r'(?<![\d.,])(\d{1,2}) ?%', upr)] + ([d_big] if d_big and not klub else []) if d and 5 <= d <= 95]
        for d1 in dict.fromkeys(dd):  # проверка по скидке: обычная × (1 - N%) = цена за 2-ю единицу
            if pick: break
            ok = [(v, t) for v, t in reg if re.search(r'[09]$', v) and float(v) <= 10 * max(pf, 50)
                  and (str(int(float(v) * (100 - d1) / 100 + 1e-6)) in ints or abs(float(v) * (100 - d1) / 100 - pf) < 0.02)]
            if ok:
                pick = ok[0][0]; d0 = d0 or d1
                if d_big and not klub and d1 == d_big: promo_v = f'{float(pick) * (100 - d1) / 100:.2f}'   # крупное «20» было процентом
        if not pick and multi not in ('на 2-й товар', '1+1', '2+1'):
            # 0.3.9.3: «49.99 / 39.90 ЦЕНА ЗА 1ШТ / 35.91 при покупке 3-х и более»: обычная за 1 шт — рубли+копейки средним шрифтом, ниже старой
            hb_ = big[3] - big[1] if big else 0; pp = []
            for a_ in T:   # пара «рубли + копейки» (может быть почти как крупная — до 1.0 её высоты)
                if a_ is big or not re.fullmatch(r'\d{2,4}', a_[4].replace(' ', '')) or not (0.4 * hb_ < a_[3] - a_[1] <= 1.0 * hb_): continue
                ha = a_[3] - a_[1]
                for b_ in T:
                    m2 = KOP_OK.match(b_[4].replace(' ', ''))
                    if b_ is not a_ and b_ is not big and m2 and -0.3 * ha <= b_[0] - a_[2] < 0.6 * ha and abs(b_[1] - a_[1]) < 0.45 * ha and (b_[3] - b_[1]) < 0.95 * ha:
                        v = f'{int(a_[4].replace(" ", ""))}.{m2.group(1)}'
                        if pf < float(v) <= 2 * pf and (not old or float(v) < float(old)) and not unitline(a_): pp.append((v, a_))
                        break
            if pp and big:
                bcx_ = (big[0] + big[2]) / 2; bcy_ = (big[1] + big[3]) / 2
                pick = min(pp, key=lambda vt: abs((vt[1][0] + vt[1][2]) / 2 - bcx_) + abs((vt[1][1] + vt[1][3]) / 2 - bcy_))[0]
                if old and float(old) > float(pick): old_m = old
                flags.append('мультипак: обычная цена — рубли+копейки рядом с акционной')
        if not pick and old: pick = old
        if not pick and klub: pick = price   # «Клуб друзей»: крупная цена и есть цена за 1 шт
        if not pick and chain == 'dixy' and multi == 'на 2-й товар' and kop_found and pf >= 20 and not re.search(r'КАЖД|ЕДИНИЦ', upm) and re.search(r'\d ?%', upm):
            pick = price; flags.append('мультипак: крупная цена — обычная за 1 шт (скидка % на 2-й товар) — проверить'); conf = min(conf, 0.8)
        if not pick and (pf < 20 or d_big):
            # «каждую вторую»: крупная цифра — процент/обрезок, обычная цена за 1 шт напечатана явно с копейками (189.90)
            ex_ = [(v, t) for v, t in reg if v in explicit and re.search(r'[09]$', v) and 20 <= float(v) <= 5000]
            if ex_ and big:
                bcx_ = (big[0] + big[2]) / 2; bcy_ = (big[1] + big[3]) / 2
                pick = min(ex_, key=lambda vt: abs((vt[1][0] + vt[1][2]) / 2 - bcx_) + abs((vt[1][1] + vt[1][3]) / 2 - bcy_))[0]
                flags.append('мультипак: обычная цена взята по явной цене с копейками — проверить'); conf = min(conf, 0.7)
        if not pick:
            rr = [(v, t) for v, t in reg if float(v) <= 4 * pf and re.search(r'[09]$', v)]
            if rr and big:
                bcx_ = (big[0] + big[2]) / 2; bcy_ = (big[1] + big[3]) / 2
                pick = min(rr, key=lambda vt: abs((vt[1][0] + vt[1][2]) / 2 - bcx_) + abs((vt[1][1] + vt[1][3]) / 2 - bcy_))[0]
                flags.append('мультипак: обычная цена выбрана по положению — проверить'); conf = min(conf, 0.8)
        if klub: d0 = klub
        note = f'акция {multi}' + (f' -{d0}%' if d0 else '') + (f': {promo_v} — в итог не идёт (итог = цена за 1 шт)' if promo_v != pick else ' (итог = цена за 1 шт)')
        mech.append(note)
        if pick:
            if pick != price: bad = ''; bad_val = None
            price = pick; pf = float(pick); old = old_m
            if _bd45v:
                multi_price = promo_v
                flags.append(BD_OK if _bd45k else 'больше = дешевле: итог = цена за 1 шт, копейки цены за 1 шт не прочитаны — проверить')
                if _bd45k: conf = max(conf, 0.9)
            else: flags.append('мультипак: итог = обычная цена за 1 шт')
        else:
            flags.append(f'мультипак: обычная цена за 1 шт не прочитана ({promo_v} — цена по акции {multi}, в итог не идёт)')
            price = ''; pf = 0; old = ''; conf = 0.0
    # проверка согласованности скидки
    if old and pf and not multi and float(old) > 2 * pf:
        # 0.3.9.3: старая в 2+ раза больше — оставляем, только если её подтверждает процент скидки на ценнике
        real = (float(old) - pf) / float(old) * 100
        if not any(abs(real - int(x)) <= 2.5 for x in re.findall(r'(?<![\d.,])(\d{1,2}) ?%', txt)):
            # 0.3.9.3 патч 11: правило 8 оставлено только как защита — без пометок «проверить» (чужие цифры отрезает прямоугольник ценника)
            if float(old) > 2.5 * pf and not SEG:
                flags.append(f'старая цена {old} больше цены в {float(old) / pf:.1f} раза, скидкой не подтверждена — не взята, проверить'); old = ''; had_old = True
                if not P45: conf = min(conf, 0.7)
            elif float(old) > 2.5 * pf: old = ''; had_old = True   # защита: такая старая цена в итог не идёт, ценник не помечаем
            elif not SEG:   # 2–2.5 раза бывает по-настоящему (−50…60%)
                flags.append(f'старая цена {old} больше цены в {float(old) / pf:.1f} раза — проверить')
                if not P45: conf = min(conf, 0.7)
    if disc and old and pf and not multi:
        real = (float(old) - pf) / float(old) * 100
        if abs(real - int(disc[0])) > 2.5:
            flags.append(f'скидка {disc[0]}% не сходится с ценами'); conf = min(conf, 0.6)
    if pf and (pf < 5 or pf > 50000): flags.append('цена вне диапазона'); conf = 0
    # 0.3.9.3: невозможные цены -> пусто + «проверить» (раньше уходили значением: 99169.90, 2710.26, 9.99 с обрезанного «279.99»)
    if price and not bad:
        kp_ = price.split('.')[1] if '.' in price else ''
        if pf > 50000: bad = f'{price} — вне диапазона'
        elif re.match(r'0\d', price): bad = f'{price} — цена с нуля (дата/код)'
        elif pf < 10 and (edge or pb is None or not re.search(r'[А-ЯЁа-яё]{3}.*[А-ЯЁа-яё]{3}', txt) or re.search(r'НЕ ?ПРОЧ', ' '.join(flags).upper())):
            bad = f'{price} — меньше 10 ₽, вероятно обрезана первая цифра'
        elif pf < 10 and chain in ('dixy', 'magnit'): bad = f'{price} — меньше 10 ₽, вероятно обрезана первая цифра'
        elif kp_ and not re.search(r'[09]$', kp_) and not plus_ok and big and '.' in big[4].replace(',', '.') and chain in ('dixy', 'magnit', 'pyat'):
            bad = f'{price} — копейки .{kp_} не бывают у сети (дата/код)'
        if bad: bad_val = price
    if price and not bad and big and SEG and price.split('.')[0] == re.sub(r'\D', '', re.split(r'[.,]', big[4])[0]):   # только если цена — это сами крупные рубли   # 0.3.9.3 патч 11: «1 699.90» — отдельная цифра вплотную слева от рублей: первая цифра отрезана/не склеена
        hb = big[3] - big[1]
        frag = [t for t in T if t is not big and re.fullmatch(r'\d{1,2}', t[4].replace(' ', '')) and 0.7 * hb <= (t[3] - t[1]) <= 1.25 * hb
                and abs((t[1] + t[3]) - (big[1] + big[3])) < 0.3 * hb
                and big[0] - 0.6 * hb <= t[2] <= big[0] + 0.15 * hb and t[0] < big[0]
                and min(t[3], big[3]) - max(t[1], big[1]) > 0.5 * (t[3] - t[1])]
        if frag: bad = f'{price} — перед ценой отдельная цифра «{frag[0][4].strip()}» (цена прочитана не целиком)'; bad_val = price; frag_t = frag[0][:4]
    if bad and price and price == bad_val:
        flags.append(f'цена не взята: {bad} — проверить'); had_old = had_old or bool(old); price = ''; pf = 0; old = ''; conf = 0.0
    # название: строки выше крупной цены
    T_nm = [nmcut(t) for t in T] if SEG else T   # 0.3.9.3: «КАРТОФЕЛЬ…», «ЯБЛОКИ … цена за» — служебное слово в хвосте строки не выбрасывает всё название
    nm = [t for t in T_nm if len(re.findall(r'[А-ЯЁа-яёA-Za-z]', t[4])) >= 3 and not NAMEX.search(_nk(t[4]))
          and (not big or t[3] < big[1] + 0.35 * (big[3] - big[1]))
          and (not big or (t[3] - t[1]) < 0.7 * (big[3] - big[1]))
          and not (FOCUS and SEG and chain == 'dixy' and big and ((t[1] + t[3]) / 2 < big[1] - _NZU * (big[3] - big[1]) or t[0] > big[2] + _NZR * (big[3] - big[1])))]   # патч 16: у Дикси название — не выше 3 высот цифр над ценой (выше — товар/соседний стеллаж)
    if NAMEZ:   # патч 15: строка фасовки «500г»/«500r» под названием — в название (для фасовки), потом из хвоста названия убирается
        nm += [t for t in T_nm if t not in nm and re.fullmatch(r'\d+[.,]?\d*\s?(г|r|гр|кг|мл|л)', t[4].strip(), re.I)
               and (not big or t[3] < big[1] + 0.35 * (big[3] - big[1])) and (not big or (t[3] - t[1]) < 0.7 * (big[3] - big[1]))
               and any(abs(t[1] - q[3]) < 1.5 * (q[3] - q[1]) or abs(t[1] - q[1]) < 0.6 * (q[3] - q[1]) for q in nm)]
    nm.sort(key=lambda t: (t[1], t[0]))
    lines = []
    for t in nm:
        if lines and abs(t[1] - lines[-1][-1][1]) < 0.6 * (t[3] - t[1]): lines[-1].append(t)
        else: lines.append([t])
    if NAMEB and chain == 'pyat' and big and len(lines) >= 2:   # патч 28: у Пятёрочки название — один блок строк с общим левым краем над ценой
        def _cy(l): return len(re.findall(r'[А-ЯЁа-яё]', ' '.join(q[4] for q in l)))
        ia = max((i for i, l in enumerate(lines) if _cy(l) >= 3 and min(q[0] for q in l) <= big[0]), default=None)
        if ia is not None:
            blk = [lines[ia]]; lx = min(q[0] for q in lines[ia])
            for l in reversed(lines[:ia]):
                lh = max(q[3] - q[1] for q in l); top = min(q[1] for q in blk[0])
                if abs(min(q[0] for q in l) - lx) < 0.6 * lh and top - max(q[3] for q in l) < 1.2 * lh: blk.insert(0, l)
                else: break
            blk += [l for l in lines[ia + 1:] if abs(min(q[0] for q in l) - lx) < 0.6 * max(q[3] - q[1] for q in l)]
            if len(blk) < len(lines) and sum(_cy(l) for l in blk) >= 6: lines = blk
    name = ' '.join(' '.join(q[4] for q in sorted(l, key=lambda q: q[0])) for l in lines)[:140]
    _zf = NAME27 and not _ZF_OFF and zero_fix(name) != name
    if _zf: name = zero_fix(name)   # патч 27: «1ОШТ» → «10ШТ», «18ОГ» → «180Г» (буква О между цифрой и единицей — это 0)
    if NAMEB:   # патч 30 (misc): перенос «СЛИ- ВОВИДНЫЕ» → «СЛИВОВИДНЫЕ»
        # «4ООГ» → «400Г» — уже делает zero_fix (патч 27)
        name = re.sub(r'(?<=[А-ЯЁа-яё]{2})- (?=[А-ЯЁа-яё]{2})', '', name) if chain == 'pyat' else name
        name = re.sub(r'(?<=\d)(КГ|МЛ)(?=[А-ЯЁ]{3})', r'\1 ', name)   # «1КГСЛИВОВИДНЫЕ» → «1КГ СЛИВОВИДНЫЕ»
    pk = re.findall(r'(\d+[.,]?\d*)\s?(кг|г|гр|мл|л|шт)(?![А-Яа-я])', name.replace('Г', 'г').replace('Л', 'л').replace('КГ', 'кг').replace('ШТ', 'шт').replace('МЛ', 'мл'))
    pack = (pk[-1][0] + ' ' + pk[-1][1]) if pk else ''
    name_v = name
    if NAMEZ:   # патч 15: «2с» — сорт, пишем «2С»; фасовка — в своё поле, из хвоста названия убираем
        name = re.sub(r'(?<=\s)(\d)[сcСC](?=\s|$)', r'\1С', name)
        def _wfix(m):   # «воог»/«в0ог»/«80ог» в хвосте — это «800г» (OCR путает 8→в, 0→о)
            w = m.group(1); t = w[:-1].translate(str.maketrans('вВзЗбБоОoO', '8833660000'))
            if w[-1] in 'тТ' and len(t) < 3: return m.group(0)   # «вот» — слово; «воот» — «800г» (г→т)
            return ' ' + t + 'г' if t.isdigit() and t[0] != '0' else m.group(0)
        name = re.sub(r'\s([1-9вВзЗбБ][0-9оОoO]{1,3}[гrГтТ])$', _wfix, name)
        if not pack:
            pk3 = re.findall(r'\s(\d+)г$', name)
            if pk3: pack = pk3[-1] + ' г'
        if not pack:
            pk2 = re.findall(r'(\d+[.,]?\d*)\s?r$', name)
            if pk2: pack = pk2[-1] + ' г'
        if pack:
            nm2 = re.sub(r'(?:(?<=\s)|(?<=\.)(?<!\d\.))\d+(?:[.,]\d+)?\s?(кг|г|гр|мл|л|шт|r)\.?$', '', name, flags=re.I).strip()   # «О,75Л» (О вместо 0) — не трогаем
            if len(re.findall(r'[А-ЯЁа-яё]', nm2)) >= 6: name = nm2
    name_vt = ''
    if NAMEZ and NAMEV:   # патч 26: для поля «название» — дословно, с фасовкой; только явные ошибки OCR в фасовке: «воот» → «800г», «500r» → «500г»
        name_vt = re.sub(r'(?<=\d)r$', 'г', re.sub(r'\s([1-9вВзЗбБ][0-9оОoO]{1,3}[гrГтТ])$', _wfix, name_v))
    if multi: conf = min(conf, conf_old)   # патч 45: у мультипака «обычная» цена — это итог, её сомнения остаются
    conf_ne = conf
    if edge: flags.append('ценник у края кадра'); conf = min(conf, 0.6)
    if len(re.findall(r'[А-ЯЁа-яё]', name)) < 6: flags.append('название не прочитано')
    promo = bool(old or disc or card or any(x in mech for x in ('ВЫГОДНО', 'Моя цена', 'Товар недели', '1+1', 'больше = дешевле')) or re.search(r'от \d шт', ' '.join(mech)))
    cue = bool(re.search(r'КАРТ|KAPT|ЦЕНН|ЛИНЕЙ|ВЫГОД|ВЫ-|BЫ|BB|BB-|ГО-|Г0-|РУБ|кешб|КЕШБ|АПЕЛЬС|СКИДК|ШТ|КГ|\\bЛ\\b|ЦЕНА|%', up))
    is_tag = bool(big) and (kop_found or bool(old) or had_old or cue or bool(_bd45v))   # патч 45: «Больше = дешевле» — ценник
    if is_tag and 'дата/код' in bad and not cue and not had_old:   # 0.3.9.3: дата/код на упаковке («310.286») — не ценник
        is_tag = False
    # --- проверки правдоподобия (чтобы ошибки не уходили без пометки) ---
    if price and '.' in price:
        kp = price.split('.')[1]
        kp90 = kp == '90' and chain in ('pyat', 'magnit') and kop_id is not None and conf >= 0.9   # патч 28: .90 у Пятёрочки/Магнита бывает (эталоны) — если копейки прочитаны отдельно и уверенно
        # патч 45 п.5: настоящие копейки Магнита (.19/.59/…) и «соц. цена» Дикси (.49) — не сомнительны, если копейки прочитаны отдельно и уверенно
        kp45 = P45 and kop_id is not None and conf >= 0.9 and (chain == 'magnit' or (chain == 'dixy' and re.search(r'СОЦ' if not P47 else r'С[О0]Ц', up)))
        if kp not in KOP_USUAL.get(chain, ('99', '90', '00')) and not kp90 and not kp45 and not (plus_ok and kp in ('98', '97', '96', '95', '94', '93', '92')): flags.append(f'необычные копейки .{kp}'); conf = min(conf, 0.7)
    if price and not old and not multi and (disc or (chain in ('magnit', 'dixy', 'perek') and card)):
        flags.append('акция без второй цены')
        if not P45: conf = min(conf, 0.7)   # патч 45 (автор 08.11): обычная цена в расценку не идёт — не прочитана, не сомнительно
    if big:
        hb = big[3] - big[1]
        rest = [t for t in T if t is not big and id(t) not in used and re.fullmatch(r'\d{2,4}[.,]?\d{0,2}', t[4].replace(' ', ''))
                and (t[3] - t[1]) > 0.5 * hb and not near_unit(t)
                and not (old and t[4].replace(' ', '').replace(',', '.').startswith(old.split('.')[0]))]
        if rest: flags.append('рядом ещё крупное число'); conf = min(conf, 0.7)
    else: rest = []
    # цена за кг для весового товара: «Цена за 1 кг» -> как на ценнике; «Цена за 100 г» -> патч 20: без пересчёта, в «Проверить»
    unit = ''; per_kg = ''; unit100 = False
    if FIX['G100'] and price:
        upn = up.replace('0', 'О').replace('O', 'О')  # «1ОО Г» после OCR
        low = min(float(v) for v in (price, price if promo else '') if v)
        if re.search(r'(ЗА|ЦЕНА)\s*1[ОO0]{2}\s*(Г|ГР|G)\b', up.translate(LAT_UP)) or re.search(r'ЗА\s*1ОО\s*Г', upn):
            unit100 = True; unit = '100 г'; per_kg = ''   # патч 20 (автор): за 100 г не пересчитываем (×10 не делаем)
            flags.append('цена за 100 г')
        elif re.search(r'ЦЕНА\s*ЗА\s*1?\s*КГ|ЗА\s*1\s*КГ', up) and not pack:
            unit = 'кг'; per_kg = f'{low:.2f}'
        elif P45 and (not pack or re.fullmatch(r'1\s?кг\.?', pack.strip(), re.I)):   # патч 45 п.3: «руб/кг», окошко «1 кг», «ВЕС»/«1КГ» в названии
            from fabrika import steps as _ST
            kw = _ST.kg_from_text(txt, [q[4] for q in T])
            # правило автора 08.11: «ВЕС», «1 кг», «цена за (1) кг», «руб/кг» -> единица кг автоматически, без флага и без вопроса
            kw = kw or _ST.kg_from_name(name, _name_vids(name))
            if kw: unit = 'кг'; per_kg = f'{low:.2f}'; pack = ''; unit_why = kw
    return dict(multi_price=locals().get('multi_price', ''), unit_why=locals().get('unit_why', ''), _zf=_zf, _nconf=round(min([q[5] for q in nm]) if nm else 0.0, 3), _name_v=name_vt, _frag=locals().get('frag_t'), _big=big[:4] if big else None, _rest=[q[:5] for q in rest] if big and rest else [], old_note=old_note, old_strike=old_strike, conf_ne=round(conf_ne, 3), is_tag=is_tag, name=name, price=price, old=old, card_price=price if (promo and not multi) else '', multi=multi, mech=', '.join(mech), pack=pack,
                unit=unit, unit100=unit100, per_kg=per_kg, conf=round(conf, 3), flags=flags, txt=txt[:500])

def yellow_share(img, pb):
    """Доля жёлтого фона вокруг крупной цены (жёлтый ценник Дикси = акция)."""
    H, W = img.shape[:2]; h = pb[3] - pb[1]
    x0, y0, x1, y1 = int(max(0, pb[0] - 0.6 * h)), int(max(0, pb[1] - 0.3 * h)), int(min(W, pb[2] + 0.6 * h)), int(min(H, pb[3] + 0.3 * h))
    a = img[y0:y1, x0:x1]
    if a.size == 0: return 0.0
    s = min(1.0, 200 / max(a.shape[:2])); a = cv2.resize(a, None, fx=s, fy=s, interpolation=cv2.INTER_AREA) if s < 1 else a
    hsv = cv2.cvtColor(a, cv2.COLOR_RGB2HSV)
    m = (hsv[..., 0] >= 15) & (hsv[..., 0] <= 38) & (hsv[..., 1] > 90) & (hsv[..., 2] > 110)
    return float(m.mean())

def apply_color(r, img, chain):
    """Дикси: акционные ценники жёлтые. Если цена акции не найдена по тексту, но фон жёлтый — помечаем акцию."""
    if not (FIX['OLD'] and CHAINS.get(chain, {}).get('yellow_promo') and r.get('price')): return r
    y = yellow_share(img, r['pbox'])
    r['yellow'] = round(y, 2)
    if y >= 0.30 and not r.get('card_price') and not r.get('multi'):
        r['card_price'] = r['price']
        r['mech'] = ', '.join([m for m in (r.get('mech'), 'жёлтый ценник (акция)') if m])
    return r

# 0.3.9.3 патч 10: правило автора — обрезанные и нечитаемые ценники пропускаем и не учитываем
# (ни в файле, ни в «Проверить», ни в «Базе цен»); в сводке — одна строка «Пропущено N …».
# Ценник у края кадра с уверенно прочитанной ценой НЕ пропускается.
SKIP_PREFIX = ('цена не взята:',)
SKIP_EXACT = ('крупная цена не найдена', 'цена вне диапазона', 'название не прочитано')   # патч 13: без названия не сопоставить с шаблоном

def skip_entry(r):
    """Патч 45: запись о пропущенном ценнике (для папки «Пропущено» и листа причин). Цену по видимым цифрам не пишем."""
    why = r.get('skip') or ''
    if not why:
        for f in r.get('flags') or []:
            f = str(f)
            if f.startswith(SKIP_PREFIX) or f in SKIP_EXACT: why = f; break
    return dict(why=why or 'обрезанный или нечитаемый ценник', box=[int(v) for v in (r.get('box') or [])],
                pbox=[int(v) for v in (r.get('pbox') or [])], name=(r.get('name') or '')[:80])

def unreadable(r):
    """True — ценник обрезан или не читается: цена не взята по правилу 7 (склейка/копейки/«0»/>50000/<10 ₽/«.00» Дикси),
    крупная цена не найдена, цена вне диапазона."""
    if not isinstance(r, dict): return False
    if r.get('skip'): return True
    for f in r.get('flags') or []:
        f = str(f)
        if f == 'название не прочитано' and os.environ.get('TS_SKIPNAME', '1') == '0': continue   # только для сравнения «было/стало»
        if f in SKIP_EXACT or f.startswith(SKIP_PREFIX): return True
    return False

SKIP_LINE = 'Пропущено {n} обрезанных или нечитаемых ценников'

def old_info(r, f):
    """патч 45 (автор 08.11): вторая (обычная/старая) цена в расценку не идёт — её пометки не делают ценник сомнительным.
    У мультипака «обычная» цена — это итог за 1 шт, поэтому там пометки остаются."""
    return P45 and not r.get('multi') and (f.startswith('старая цена') or f == 'акция без второй цены')

def check_flag(r, thr=0.9):
    """«проверить», если цена под сомнением или нет названия."""
    return r['conf'] < thr or any(f for f in r['flags'] if not old_info(r, f) and f not in ('ценник у края кадра', 'название не прочитано') and not f.startswith('копейки мелкие верхние') and not f.startswith('копейки дочитаны в увеличении') and not f.startswith('копейки подтверждены в увеличении') and not f.startswith('старая цена дочитана в увеличении') and f != BD_OK and not f.startswith('обычная цена дочитана в увеличении') and not f.startswith('соц. цена (Дикси)') and not (OWN and f == 'старая цена: копейки не прочитаны') and f != 'у края кадра, но целиком в кадре')

def _letters(s): return re.sub(r'[^0-9A-Za-zА-ЯЁа-яё]', '', s)
def case_fix(img, r, rec):
    """Патч 26 (IMG_1879): OCR читает строку «САЛАТНАЯ СМЕСЬ Шпинат/ ростки золотого» целиком заглавными.
    Перечитываем ту же строку по словам (разрывы по просветам) и берём ТОЛЬКО регистр: если буквы по словам
    совпали с прочитанными (без учёта регистра) — регистр как на ценнике; иначе ничего не меняем. Буквы не угадываются."""
    caps = r.pop('_caps', None)
    if not caps or img is None or not r.get('name'): return r
    H, W = img.shape[:2]
    for q in caps:
        x0, y0, x1, y1, t = int(max(0, q[0])), int(max(0, q[1])), int(min(W, q[2])), int(min(H, q[3])), q[4]
        if t not in r['name'] or x1 - x0 < 20 or y1 - y0 < 8: continue
        g = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY)
        k = min(3.0, max(1.0, 48.0 / (y1 - y0))); g = cv2.resize(g, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
        kz = max(9, int(0.6 * g.shape[0])) | 1   # чёрная шляпа: текст без градиента фона/бликов
        bh = cv2.morphologyEx(g, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_RECT, (kz, kz)))
        _, bw = cv2.threshold(bh, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU); bw = bw > 0
        rs = bw.sum(axis=1); rows = np.where(rs >= 0.25 * rs.max())[0] if rs.max() else []
        if len(rows) < 4: continue
        bands = np.split(rows, np.where(np.diff(rows) > 1)[0] + 1); rows = max(bands, key=len)   # сама строка, без соседней
        if len(rows) < 4: continue
        th_ = rows[-1] - rows[0] + 1; ink = bw[rows[0]:rows[-1] + 1].sum(axis=0) >= 2
        gap = max(3, int(0.2 * th_)); cuts = [0]; run = 0
        for i, v in enumerate(ink):
            run = run + 1 if not v else 0
            if run == gap: cuts.append(i - gap // 2)
        cuts.append(len(ink))
        if len(cuts) < 4: continue
        # суффиксы строки с границы слова: первый, где буквы совпали со строкой (без учёта регистра), даёт регистр хвоста
        L0 = _letters(t); done = False
        def _ok(z):   # регистр правдоподобен: каждое слово ВСЕ ЗАГЛАВНЫЕ, С заглавной или все строчные
            ws = [w for w in re.split(r'[^А-Яа-яЁёA-Za-z]+', z) if w]
            return ws and all(w.isupper() or w.islower() or (w[0].isupper() and w[1:].islower()) for w in ws) and any(not w.isupper() for w in ws)
        for c0 in cuts[1:-2]:
            for sc in (1.0, 1.5):
                c = img[y0:y1, x0 + int(c0 / k):x1]; f = k * sc
                c = cv2.resize(c, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC) if f > 1 else c
                z = rec(c); zz = z[0][0] if z else ''; zt = _letters(zz)
                if z and z[0][1] >= 0.9 and len(zt) >= 4 and L0.upper().endswith(zt.upper()) and zt != L0[-len(zt):] and _ok(zz):
                    # граница только по слову: перед хвостом в исходной строке — не буква
                    n = 0; pos = len(t)
                    for j in range(len(t) - 1, -1, -1):
                        if _letters(t[j]): n += 1
                        if n == len(zt): pos = j; break
                    if pos > 0 and _letters(t[pos - 1]): continue
                    got = L0[:-len(zt)] + zt; done = True; break
            if done: break
        if not done: continue
        parts = None
        if got.upper() != _letters(t).upper() or got == _letters(t): continue
        it = iter(got); nt = ''.join((next(it) if _letters(ch) else ch) for ch in t)
        if nt != t: r['name'] = r['name'].replace(t, nt, 1); r.setdefault('flags', [])
    return r

NAME27 = os.environ.get('FABRIKA_NAME27', '1') != '0'
def zero_fix(s):
    """Патч 27: в фасовке OCR читает 0 как букву О: «1ОШТ» → «10ШТ», «45ОГ» → «450Г». Только число, которое начинается с цифры
    (перед ним не буква: «З5ОГ» — это «350г», его разбирает правка хвоста), и сразу за ним единица."""
    return re.sub(r'(?<![А-ЯЁа-яёA-Za-z0-9])(\d[0-9ОOоo]*)(?=\s?(?:ШТ|шт|Шт|ГР|гр|Г|г|КГ|кг|Кг|МЛ|мл|Мл|Л|л)(?![А-ЯЁа-яёA-Za-z]))',
                  lambda m: m.group(1).translate(str.maketrans('ОOоo', '0000')), s)

def sibling_name(res):
    """Патч 27 (IMG_1521): строка названия прочитана неуверенно (начало слеплено/смазано: «ЯБВАКРАСНАЯ ЦЕНА…»), а в том же кадре
    уверенно прочитан ценник с той же строкой названия («ЯЙЦА КРАСНАЯ ЦЕНА…»): все цифры совпадают, совпадает весь хвост строки
    (>= 3/4 длины), различается только начало (<= 6 букв). Тогда название — как на уверенно прочитанном ценнике (это напечатанный
    текст той же строки в том же кадре, не догадка). Иначе ничего не меняется."""
    if not NAME27: return res
    def key(n): return re.sub(r'[\W_]', '', (n or '').upper())
    for r in res:
        c = r.get('_nconf')
        if not r.get('name') or c is None or c >= 0.9: continue
        A = key(r['name'])
        for q in res:
            if q is r or not q.get('name') or (q.get('_nconf') or 0) < 0.98 or q['name'] == r['name']: continue
            B = key(q['name'])
            if re.sub(r'\D', '', A) != re.sub(r'\D', '', B): continue
            k = 0
            while k < min(len(A), len(B)) and A[-1 - k] == B[-1 - k]: k += 1
            pa, pq = A[:len(A) - k], B[:len(B) - k]
            if k >= max(20, 0.75 * len(B)) and 1 <= len(pa) <= 6 and 1 <= len(pq) <= 6 and re.fullmatch(r'[А-ЯЁA-Z]+', pq):
                was = r['name']; r['name'] = q['name']
                for f in ('product', 'brand', 'stm'):
                    if f in q: r[f] = q[f]
                    else: r.pop(f, None)
                r.setdefault('flags', []).append('название сверено с таким же ценником в кадре («%s» → «%s»)' % (was[:40], q['name'][:40]))
                break
    return res

def name_verbatim(r):
    """Патч 26 (решение автора 04.11): в поле «название» — текст ценника дословно, с фасовкой («Рис длиннозерный 2с 800г»).
    «Товар»/бренд для сопоставления, флаги и «Проверить» — как раньше (по названию без фасовки). Только если дословный текст
    начинается с того же названия (название не заменено товаром с полки — «Первая цена»)."""
    nv = r.pop('_name_v', '')
    if NAMEV and nv and not r.get('first_price') and r.get('name') and re.sub(r'\W', '', nv).upper().startswith(re.sub(r'\W', '', r['name']).upper()):
        r['name'] = nv
    return r

def crowd_flags(res, chain):
    """Соседний ценник попал в окно (узкие ценники Дикси): цены/названия могут перепутаться."""
    if chain not in ('dixy',): return res
    for r in res:
        b = r.get('seg') or r['box']   # 0.3.9.3 патч 11: сосед — только если его цена внутри СВОЕГО прямоугольника ценника
        pc = ((r['pbox'][0] + r['pbox'][2]) / 2, (r['pbox'][1] + r['pbox'][3]) / 2)
        for q in res:
            if q is r: continue
            qc = ((q['pbox'][0] + q['pbox'][2]) / 2, (q['pbox'][1] + q['pbox'][3]) / 2)
            h = r['pbox'][3] - r['pbox'][1]
            if b[0] < qc[0] < b[2] and abs(qc[1] - pc[1]) < 1.5 * h:
                if 'соседний ценник в окне' not in r['flags']: r['flags'].append('соседний ценник в окне')
                r['check'] = True
    return res

# ---------------- обработка одного кадра ----------------
def _kop_regions(b):
    x0, y0, x1, y1 = b; h = y1 - y0
    X0, X1 = x1 - 0.05 * h, x1 + 0.75 * h
    return [(X0, y0 - 0.05 * h, X1, y0 + 0.55 * h), (X0, y0 + 0.3 * h, X1, y0 + 0.85 * h), (X0, y0 + 0.05 * h, X1, y0 + 0.7 * h)]

class Recognizer:
    def __init__(self, chain, reader='rapid', threads=0, pass1_side=(1600, 3200), price_px=150, use_tight=False, coreml=False):
        self.chain = chain; self.det = Rapid(threads=threads, coreml=coreml)
        self.reader = self.det if reader == 'rapid' else Tess()
        self.pass1_side = pass1_side; self.price_px = price_px; self.use_tight = use_tight
    def kop_rescue(self, img, b):
        """Копейки мелко справа от рублей: распознаём участки без детектора."""
        if self.reader is not self.det: return None
        H, W = img.shape[:2]; h = b[3] - b[1]
        for (x0, y0, x1, y1) in _kop_regions(b):
            x0, y0, x1, y1 = int(max(0, x0)), int(max(0, y0)), int(min(W, x1)), int(min(H, y1))
            if x1 - x0 < 8 or y1 - y0 < 8: continue
            c = img[y0:y1, x0:x1]; k = 48 / c.shape[0]
            c = cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
            for t, cf in self.det.rec_only(c):
                t2 = t.replace(' ', '')
                m = KOP_OK.match(t2) or KOP3.match(t2)
                if m and cf > 0.6:
                    return [x0, y0, x1, y0 + 0.5 * (y1 - y0), m.group(1), cf * 0.97]
        return None
    def kop_zoom(self, img, b, sg=None, ok=None):
        """Патч 19 (дополнение, top-5 тип 2, одобрено автором 04.11): копейки мелко справа сверху от рублей не прочитаны —
        вырезаем этот участок, увеличиваем в 2 и 3 раза и перечитываем. Берём, только если оба увеличения дали одни и те же
        две цифры (уверенность ≥ 0.7) и такие копейки обычны для сети. Иначе None — ценник, как и раньше, не берётся."""
        H, W = img.shape[:2]; h = b[3] - b[1]
        x0, y0, x1, y1 = b[2] - 0.1 * h, b[1] - 0.12 * h, b[2] + 0.9 * h, b[1] + 0.9 * h   # сверху справа (Дикси/Магнит) или ниже, у «₽» (Пятёрочка)
        if sg: x0, y0, x1, y1 = max(x0, sg[0]), max(y0, sg[1]), min(x1, sg[2]), min(y1, sg[3])   # только свой ценник
        x0, y0, x1, y1 = int(max(0, x0)), int(max(0, y0)), int(min(W, x1)), int(min(H, y1))
        if x1 - x0 < 8 or y1 - y0 < 8: return None
        ok = ok or KOP_ZOOM_OK.get(self.chain, ('99', '90'))   # патч 47: ok — свои копейки (соц. цена Дикси)
        got = []
        for k in (2.0, 3.0):
            c = cv2.resize(img[y0:y1, x0:x1], None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
            best = None
            Q = self.reader(c)
            for q in Q:
                t2 = re.sub(r'\s', '', q[4]); m = re.fullmatch(r"[.,'’]?(\d{2})[^\d]{0,2}", t2)
                qh = (q[3] - q[1]) / k; qy = q[1] / k + y0; qx = q[0] / k + x0
                if not m or q[5] < 0.7 or not (0.08 * h <= qh <= 0.75 * h) or qy > b[1] + 0.7 * h or qx < b[2] - 0.25 * h: continue
                # копейки другой цены («Без карты 109 99»): слева вплотную цифры той же строки — не наши
                if any(o is not q and re.search(r'\d', o[4]) and (o[0] + o[2]) / 2 < q[0] and q[0] - o[2] < 1.0 * (q[3] - q[1])
                       and abs((o[1] + o[3]) / 2 - (q[1] + q[3]) / 2) < 0.5 * (q[3] - q[1]) and (o[3] - o[1]) / k < 0.75 * h for o in Q): continue
                if self.chain == 'pyat' and not re.search(r'[PР₽FR]$', t2): continue   # у Пятёрочки копейки основной цены — с «₽»
                if best is None or q[5] > best[5]: best = [qx, qy, q[2] / k + x0, q[3] / k + y0, m.group(1), float(q[5])]
            got.append(best)
        if not all(got) or got[0][4] != got[1][4] or got[0][4] not in ok: return None
        g = got[1]; return [g[0], g[1], g[2], g[3], g[4] + 'P', max(0.95, min(got[0][5], g[5]))]
    def soc_zoom(self, img, r, sg=None):
        """Патч 47 (автор 08.11): у Дикси «СОЦ. ЦЕНА» — нормальная цена, её копейки (.29, .49 …) не сомнительны.
        Надпись «СОЦ. ЦЕНА» — вертикальная полоса слева от цены, обычным чтением не видна. Вырезаем участок слева от крупной цены,
        поворачиваем на 90° в обе стороны и ищем «СОЦ». Найдено — и копейки подтверждены увеличением ×2 и ×3 (одни и те же цифры) —
        пометку «необычные копейки» снимаем. Иначе ничего не меняется."""
        b = r['_big']; h = b[3] - b[1]; H, W = img.shape[:2]
        kp = r['price'].split('.')[1]
        x0, y0, x1, y1 = b[0] - 4.5 * h, b[1] - 2.0 * h, b[0] - 0.3 * h, b[3] + 1.4 * h
        x0, y0, x1, y1 = int(max(0, x0)), int(max(0, y0)), int(min(W, x1)), int(min(H, y1))
        if x1 - x0 < 16 or y1 - y0 < 16: return False
        c = img[y0:y1, x0:x1]
        k = min(3.0, max(1.0, 64.0 / max(1.0, 0.35 * h)))
        if k > 1: c = cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
        seen = False
        for rot in (cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_90_COUNTERCLOCKWISE):
            txt = ' '.join(q[4] for q in self.reader(cv2.rotate(c, rot)) if q[5] >= 0.4).upper().translate(LAT_UP)
            if re.search(r'С[О0]Ц', txt): seen = True; break
        if not seen: return False
        ez = self.kop_zoom(img, b, sg, ok=(kp,))
        return bool(ez and ez[4][:2] == kp)
    def old_zoom(self, img, r, sg=None):
        """Патч 45 п.4 (утверждено автором 08.11): акция («по карте»/«-N%»), а обычная цена мелко не прочитана —
        вырезаем участок вокруг крупной цены, увеличиваем ×2 и ×3 и перечитываем. Берём число, только если оба увеличения
        дали одно и то же, оно больше цены и не больше 3× цены, и его подтверждает скидка на ценнике (±2.5%) или подпись «без карты»."""
        b = r['_big']; h = b[3] - b[1]; H, W = img.shape[:2]; pf = float(r['price'])
        x0, y0, x1, y1 = b[0] - 1.2 * h, b[1] - 1.8 * h, b[2] + 2.2 * h, b[3] + 0.8 * h
        if sg: x0, y0, x1, y1 = max(x0, sg[0]), max(y0, sg[1]), min(x1, sg[2]), min(y1, sg[3])
        x0, y0, x1, y1 = int(max(0, x0)), int(max(0, y0)), int(min(W, x1)), int(min(H, y1))
        if x1 - x0 < 16 or y1 - y0 < 16: return None
        disc = [int(x) for x in re.findall(r'[-–]\s?(\d{1,2})\s?%', r.get('txt', '') + ' ' + (r.get('mech') or ''))]
        got = []; label = False
        for k in (2.0, 3.0):
            c = cv2.resize(img[y0:y1, x0:x1], None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
            Q = [[q[0] / k + x0, q[1] / k + y0, q[2] / k + x0, q[3] / k + y0, q[4].replace(' ', ''), q[5]] for q in self.reader(c)]
            Q = [q for q in Q if not (b[0] - 0.1 * h < (q[0] + q[2]) / 2 < b[2] + 0.1 * h and b[1] - 0.1 * h < (q[1] + q[3]) / 2 < b[3] + 0.1 * h)]   # не сама цена
            if any(re.search(r'БЕЗ ?К|БЕЗК', q[4].upper().translate(LAT_UP)) for q in Q): label = True
            vals = set()
            for q in Q:
                if q[5] < 0.7: continue
                m = re.fullmatch(r'(\d{2,4})[.,](\d{2})[рpРP₽]?', q[4])
                if m: vals.add(f'{int(m.group(1))}.{m.group(2)}'); continue
                if re.fullmatch(r'\d{2,4}', q[4]):
                    qh = q[3] - q[1]
                    kk = [o for o in Q if o is not q and KOP_OK.match(o[4]) and -0.3 * qh <= o[0] - q[2] < 0.8 * qh and abs(o[1] - q[1]) < 0.5 * qh and o[5] >= 0.7]
                    if kk: vals.add(f'{int(q[4])}.{KOP_OK.match(kk[0][4]).group(1)}')
            ok = set()
            for v in vals:
                fv = float(v)
                if not (pf < fv <= 3 * pf): continue
                if self.chain != 'magnit' and not re.search(r'[09]$', v): continue
                ok.add(v)
            got.append(ok)
        both = got[0] & got[1] if len(got) == 2 else set()
        if disc: both = {v for v in both if any(abs((float(v) - pf) / float(v) * 100 - d) <= 2.5 for d in disc)}
        elif not label: both = set()
        if len(both) != 1: return None
        v = both.pop()
        r['old'] = v
        r['flags'] = [f for f in r['flags'] if f != 'акция без второй цены'] + ['обычная цена дочитана в увеличении: «%s»' % v]
        if not check_flag(dict(r, conf=1.0)): r['conf'] = max(r['conf'], r.get('conf_ne', r['conf']))
        return v
    def old_vote(self, img, r, T, tok):
        """Патч 28 (IMG_2593: старая цена 249.50 вместо 249.90): мелкая старая цена размыта, чтения расходятся.
        Если чтение всего кадра в том же месте даёт другое число той же длины, перечитываем участок 4 способами
        (детектор ×2 и ×3, распознавание без детектора ×1 и ×2). Все четыре согласны — берём их число (с пометкой);
        иначе — пометка «старая цена: разночтение» и «Проверить». Без разночтения ничего не меняется."""
        ov = r['old'].replace(',', '.')
        def nv(t): return re.sub(r'\s', '', t).replace(',', '.')
        ot = [q for q in T if nv(q[4]) == ov]
        if len(ot) != 1: return
        o = ot[0]; ow, oh = o[2] - o[0], o[3] - o[1]
        def iou(p, q):
            ix = max(0, min(p[2], q[2]) - max(p[0], q[0])); iy = max(0, min(p[3], q[3]) - max(p[1], q[1]))
            u = (p[2] - p[0]) * (p[3] - p[1]) + (q[2] - q[0]) * (q[3] - q[1]) - ix * iy
            return ix * iy / max(1.0, u)
        alt = {nv(q[4]) for q in tok if iou(q, o) > 0.5 and re.fullmatch(r'\d{2,4}\.\d{2}', nv(q[4]))} - {ov}
        alt = {v for v in alt if len(v) == len(ov) and v.split('.')[0] == ov.split('.')[0]}   # расходятся только копейки
        if not alt: return
        H, W = img.shape[:2]
        x0, y0, x1, y1 = int(max(0, o[0] - 0.3 * oh)), int(max(0, o[1] - 0.3 * oh)), int(min(W, o[2] + 0.3 * oh)), int(min(H, o[3] + 0.3 * oh))
        c = img[y0:y1, x0:x1]; got = []
        for k in (2.0, 3.0):
            z = cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
            Q = [nv(q[4]) for q in self.reader(z) if q[5] >= 0.7]
            got.append(Q[0] if len(Q) == 1 else None)
        if self.reader is self.det:
            for k in (1.0, 2.0):
                z = cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC) if k != 1.0 else c
                Q = [nv(t) for t, cf in self.det.rec_only(z) if cf >= 0.7]
                got.append(Q[0] if len(Q) == 1 else None)
        if len(got) == 4 and len(set(got)) == 1 and got[0] in alt:
            r['_oldfix'] = (ov, got[0])   # подставляется в конце разбора (до того старая цена = прочитанный текст: по нему ищутся строки ценника)
        elif not (len(got) == 4 and len(set(got)) == 1 and got[0] == ov):
            r['flags'].append('старая цена: разночтение %s / %s' % (ov, '/'.join(sorted(alt)))); r['check'] = True
    def read_box(self, img, box, ph):
        x0, y0, x1, y1 = [int(v) for v in box]
        crop = img[y0:y1, x0:x1]
        k = min(3.0, max(0.5, self.price_px / ph))
        crop = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC if k > 1 else cv2.INTER_AREA)
        T = [[q[0] / k + x0, q[1] / k + y0, q[2] / k + x0, q[3] / k + y0, q[4], q[5]] for q in self.reader(crop)]
        return [q for q in T if x0 < (q[0] + q[2]) / 2 < x1 and y0 < (q[1] + q[3]) / 2 < y1]
    def left_rescue(self, img, r, T, x0, y0, x1, y1, a, edge):
        """Крупные рубли упёрлись в левый край рамки -> первая цифра могла не попасть (349.90 -> 49.90).
        Расширяем рамку влево на 1 высоту рублей и читаем заново. Берём, только если новое число = старое с цифрой спереди."""
        b = r['_big']; hb = b[3] - b[1]
        if b[0] > x0 + 0.03 * (x1 - x0) or x0 <= 0: return None, None, None
        old_rub = r['price'].split('.')[0]
        nx0 = int(max(0, x0 - 1.0 * hb))
        T2 = self.read_box(img, (nx0, y0, x1, y1), a['h'])
        if SEG and a.get('seg'):   # 0.3.9.3 патч 11: и здесь — только свой ценник (слева допускаем 1 высоту рублей)
            sg = a['seg']; T2 = [q for q in T2 if in_seg(q, (min(sg[0], nx0), sg[1], sg[2], sg[3]))]
        r2 = parse_tag(T2, self.chain, edge=edge, pb=a['pb'])
        if not r2.get('_big') or not r2['price']: return None, None, None
        nb = r2['_big']; new_rub = r2['price'].split('.')[0]
        same_h = abs((nb[3] - nb[1]) - hb) < 0.25 * hb
        if same_h and len(new_rub) == len(old_rub) + 1 and new_rub.endswith(old_rub) and r2['price'].split('.')[1:] == r['price'].split('.')[1:]:
            r2['flags'].append(f'первая цифра дочитана: рамка расширена влево ({r["price"]} -> {r2["price"]})')
            r2['conf'] = min(r2['conf'], 0.85)
            return r2, T2, nx0
        return None, None, None
    def name_zoom(self, img, r, T, a, edge):
        """Патч 15: мелкая строка названия в вырезке, уменьшенной по крупной цене, читается не целиком («Рис длиннозе»).
        Перечитываем полосу названия (в пределах своего ценника) крупнее; берём, если цена/старая не изменились, а букв в названии больше."""
        b = r.get('_big')
        if not (NAMEZ and b and r['price'] and r['name']): return r, T, ''
        hb = b[3] - b[1]; ws = set(r['name'].split())
        nt = [t for t in T if (t[3] - t[1]) < 0.6 * hb and t[3] < b[1] + 0.35 * hb and set(t[4].split()) & ws]
        if not nt: return r, T, ''
        hn = sorted(t[3] - t[1] for t in nt)[len(nt) // 2]
        sg = a.get('seg') if SEG else None; sg0 = sg[1] if sg else None
        if sg: sg = (sg[0], max(0, sg[1] - 1.0 * hn), sg[2], sg[3])   # прямоугольник по цвету бывает ниже верхнего края ценника на строку — первая строка названия
        bx = sg or r['box']
        rx0, rx1 = bx[0], bx[2]
        oc = a.get('own_cut')   # патч 23: только свой ценник — за границей соседний (его название не берём)
        if oc: rx0, rx1 = (rx0 if oc[0] is None else max(rx0, oc[0])), (rx1 if oc[1] is None else min(rx1, oc[1]))
        ry0 = max(bx[1], min(t[1] for t in nt) - 2.0 * hn); ry1 = min(bx[3], b[1], max(t[3] for t in nt) + 1.8 * hn)
        if ry1 - ry0 < hn or rx1 - rx0 < 2 * hn: return r, T, ''
        k = min(4.0, max(1.0, 48.0 / max(hn, 1)))
        x0, y0 = int(max(0, rx0)), int(max(0, ry0)); x1, y1 = int(min(img.shape[1], rx1)), int(min(img.shape[0], ry1))
        if x1 - x0 < 8 or y1 - y0 < 8: return r, T, ''
        crop = cv2.resize(img[y0:y1, x0:x1], None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
        Z = [[q[0] / k + x0, q[1] / k + y0, q[2] / k + x0, q[3] / k + y0, q[4], q[5]] for q in self.reader(crop)]
        Z = [q for q in Z if x0 <= (q[0] + q[2]) / 2 <= x1 and y0 <= (q[1] + q[3]) / 2 <= y1 and (q[3] - q[1]) < 0.6 * hb and (not sg or in_seg(q, sg))]
        cyr = lambda s: len(re.findall(r'[А-ЯЁа-яё]', s)) >= max(3, 0.7 * len(re.findall(r'[А-ЯЁа-яёA-Za-z]', s)))
        nt0 = min(t[1] for t in nt) - 0.3 * hn
        Z = [q for q in Z if (q[1] + q[3]) / 2 >= nt0 or (cyr(q[4]) and 0.5 * hn <= q[3] - q[1] <= 1.5 * hn and q[3] >= nt0 - 0.6 * hn)]   # мелкий текст выше (состав, «Поставщик» на коробке) — не название; выше прочитанных строк названия — только кириллица (латиница и «3OHHC» там — упаковка товара)
        if not Z: return r, T, ''
        inr = lambda q: x0 <= (q[0] + q[2]) / 2 <= x1 and y0 <= (q[1] + q[3]) / 2 <= y1 and (q[3] - q[1]) < 0.6 * hb
        T2 = [q for q in T if not inr(q)] + Z
        r2 = parse_tag(T2, self.chain, edge=edge, pb=a['pb'])
        L = lambda s: len(re.findall(r'[А-ЯЁа-яёA-Za-z]', s or ''))
        if r2['price'] == r['price'] and r2['old'] == r['old'] and L(r2.get('_nraw', r2['name'])) > L(r.get('_nraw', r['name'])):
            zt = ' | '.join(q[4] for q in sorted(Z, key=lambda q: (round(q[1] / max(hn, 1)), q[0])))
            r = dict(r, name=r2['name'], pack=r2['pack'] or r['pack'], _name_v=r2.get('_name_v', ''), _nconf=r2.get('_nconf', r.get('_nconf')), _nraw=r2.get('_nraw', r2['name']))
            if 'название не прочитано' in r['flags'] and len(re.findall(r'[А-ЯЁа-яё]', r2['name'] or '')) >= 6:   # патч 22: название дочитано — ценник не пропускаем
                r['flags'] = [f for f in r['flags'] if f != 'название не прочитано'] + ['название дочитано по увеличенной полосе']
            return r, T2, zt
        if r2['price'] == r['price'] and r2['pack'] and not r['pack']: r = dict(r, pack=r2['pack'])
        return r, T, ''
    def first_price(self, img, r, a):
        """Патч 18: длинный ценник Магнита «Первая цена» — товар определяем по упаковке на полке НАД ценником
        (в пределах ширины своего ценника). Цена — только со своего ценника (патч 17), название — с товара; всегда «Проверить»."""
        r = dict(r, first_price=True, brand=r.get('brand') or 'Первая цена', flags=list(r['flags']))
        bx = (a.get('seg') if SEG else None) or r['box']; th = max(1, bx[3] - bx[1])
        H, W = img.shape[:2]
        x0, x1 = int(max(0, bx[0])), int(min(W, bx[2])); y1 = int(max(0, bx[1])); y0 = int(max(0, bx[1] - 2.5 * th))
        prod = ''
        if y1 - y0 > 20 and x1 - x0 > 40:
            crop = img[y0:y1, x0:x1]; k = min(2.0, max(1.0, 1600.0 / max(crop.shape[:2])))
            if k != 1.0: crop = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
            Z = [q for q in self.reader(crop) if len(re.findall(r'[А-ЯЁа-яё]', q[4])) >= 3 and not PR.match(q[4].replace(' ', ''))]
            Z.sort(key=lambda q: (round(q[1] / max(1, q[3] - q[1])), q[0]))
            prod = ' '.join(q[4] for q in Z)[:80].strip()
        if len(re.findall(r'[А-ЯЁа-яё]', prod)) >= 6:
            r['name_tag'] = r.get('name', ''); r['name'] = prod; r.pop('_nraw', None)
            r['flags'].append('Первая цена: название по товару на полке над ценником')
        else:
            r['flags'].append('Первая цена: товар над ценником не прочитан')
        return r
    def name_rescue(self, img, r, T, a, edge):
        """Патч 16: название не прочитано — до пропуска перечитываем полосу над крупной ценой: крупнее, с контрастом (CLAHE)
        и с повышением резкости (обратная свёртка). Берём лучший вариант, если цена не изменилась и в названии ≥6 букв."""
        b = r['_big']; hb = b[3] - b[1]; sg = a.get('seg') if SEG else None
        bx = sg or r['box']
        x0, x1 = int(max(bx[0], 0)), int(min(bx[2], b[2] + 0.6 * hb)); y0 = int(max(bx[1], b[1] - 1.0 * hb)); y1 = int(b[1] + 0.1 * hb)   # правее копеек — уже соседний ценник
        oc = a.get('own_cut')   # патч 23: только свой ценник
        if oc: x0, x1 = (x0 if oc[0] is None else max(x0, int(oc[0]))), (x1 if oc[1] is None else min(x1, int(oc[1])))
        if y1 - y0 < 20 or x1 - x0 < 40: return r, T, ''
        g0 = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_RGB2GRAY)
        def rl(g, sig, it):
            g = g.astype(np.float32) / 255 + 1e-3; e = g.copy()
            for _ in range(it):
                c = cv2.GaussianBlur(e, (0, 0), sig); e = np.clip(e * cv2.GaussianBlur(g / (c + 1e-4), (0, 0), sig), 0, 2)
            return np.clip(e * 255, 0, 255).astype(np.uint8)
        cl = cv2.createCLAHE(3.0, (8, 8))
        L = lambda s_: len(re.findall(r'[А-ЯЁа-яё]', s_ or ''))
        best = None
        hn = 0.12 * hb   # строка названия ≈ 0.12 высоты крупных цифр
        for var in ('clahe', 'rl3', 'rl4', 'rl5'):
            g = cl.apply(g0) if var == 'clahe' else rl(g0, int(var[2]) * hb / 360.0 * 1.0 + 0.5, 20)
            for tgt in (24, 36):
                k = min(3.0, max(0.25, tgt / max(hn, 1)))
                z = cv2.resize(g, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_CUBIC)
                Z = [[q[0] / k + x0, q[1] / k + y0, q[2] / k + x0, q[3] / k + y0, q[4], q[5]] for q in self.reader(cv2.cvtColor(z, cv2.COLOR_GRAY2RGB))]
                Z = [q for q in Z if (q[3] - q[1]) < 0.35 * hb and (not sg or in_seg(q, sg))]
                if not Z: continue
                T2 = [q for q in T if not ((q[3] - q[1]) < 0.35 * hb and y0 <= (q[1] + q[3]) / 2 <= b[1] and L(q[4]) >= 1)] + Z
                r2 = parse_tag(T2, self.chain, edge=edge, pb=a['pb'])
                if r2['price'] != r['price'] or r2['old'] != r['old']: continue
                if best is None or L(r2.get('_nraw', r2['name'])) > L(best[0].get('_nraw', best[0]['name'])): best = (r2, T2, Z, var)
        if best and L(best[0]['name']) >= 6:
            r2, T2, Z, var = best
            zt = ' | '.join(q[4] for q in sorted(Z, key=lambda q: (q[1], q[0])))
            r = dict(r, name=r2['name'], pack=r2['pack'] or r['pack'], _name_v=r2.get('_name_v', ''), _nconf=r2.get('_nconf', r.get('_nconf')), _nraw=r2.get('_nraw', r2['name']), flags=[f for f in r['flags'] if f != 'название не прочитано'] + [f'название дочитано по увеличенной полосе ({var})'])
            return r, T2, zt
        return r, T, ''
    def frame(self, img, subject=None):
        H, W = img.shape[:2]; t0 = time.time()
        tok = []
        for side in self.pass1_side:
            s = min(1.0, side / max(W, H))
            small = cv2.resize(img, (int(W * s), int(H * s)), interpolation=cv2.INTER_AREA) if s < 1 else img
            tok += [[a / s, b / s, c / s, d / s, t, cf] for a, b, c, d, t, cf in self.det(small)]
        t1 = time.time()
        _SPLITK.clear()
        if SPLIT: tok = split_merged(tok, img)
        anchors = find_anchors(tok, W, H, self.chain, img=img if SEG else None); res = []; dropped = []; skipped = 0; skip_list = []; nottag = 0
        if SEG:   # 0.3.9.3 патч 11: сначала прямоугольник каждого ценника, потом разбор текста только внутри него
            for a in anchors:
                if 'rect' not in a: a['rect'] = tag_rect(img, a['box'], a['pb'])
            if self.chain == 'dixy' and CIRCLE: anchors = twins(anchors, img, tok)   # патч 14
            segment(anchors, W, H, self.chain)
            nfocus = 0
            if FOCUS:
                anchors, gone_f = focus_filter(anchors, img, subject)
                nfocus = len(gone_f)
                if DEBUG: dropped += [dict(skip=w_, focus=True, pbox=[int(v) for v in a_['pb']], box=[int(v) for v in a_['box']], price='', old='', mech='', name='', flags=[], txt='', h=round(a_['h']), sharp=round(a_.get('_sharp', 0), 1)) for a_, w_ in gone_f]
        if not SEG: nfocus = 0
        for a in anchors:
            box = tight(img, a['box'], a['pb']) if self.use_tight else a['box']
            x0, y0, x1, y1 = [int(v) for v in box]
            crop = img[y0:y1, x0:x1]
            k = min(3.0, max(0.5, self.price_px / a['h']))
            crop = cv2.resize(crop, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC if k > 1 else cv2.INTER_AREA)
            T = [[q[0] / k + x0, q[1] / k + y0, q[2] / k + x0, q[3] / k + y0, q[4], q[5]] for q in self.reader(crop)]
            edge = a['pb'][0] < 0.01 * W or a['pb'][2] > 0.99 * W or a['pb'][1] < 0.01 * H or a['pb'][3] > 0.99 * H
            T = [q for q in T if (q[0] + q[2]) / 2 > x0 and (q[0] + q[2]) / 2 < x1 and (q[1] + q[3]) / 2 > y0 and (q[1] + q[3]) / 2 < y1]
            if SPLIT: T = split_merged(T, img)
            if a.get('twin'):   # патч 14: второй крупной цены того же ценника — её вырезка (из кэша OCR), без повторов
                tw = a['twin']; bx2 = [int(v) for v in tw['box']]; c2 = img[bx2[1]:bx2[3], bx2[0]:bx2[2]]
                k2 = min(3.0, max(0.5, self.price_px / tw['h']))
                c2 = cv2.resize(c2, None, fx=k2, fy=k2, interpolation=cv2.INTER_CUBIC if k2 > 1 else cv2.INTER_AREA)
                T2 = [[q[0] / k2 + bx2[0], q[1] / k2 + bx2[1], q[2] / k2 + bx2[0], q[3] / k2 + bx2[1], q[4], q[5]] for q in self.reader(c2)]
                def _iou(p, q):
                    ix = max(0, min(p[2], q[2]) - max(p[0], q[0])); iy = max(0, min(p[3], q[3]) - max(p[1], q[1]))
                    u = (p[2] - p[0]) * (p[3] - p[1]) + (q[2] - q[0]) * (q[3] - q[1]) - ix * iy
                    return ix * iy / u if u > 0 else 0
                def _dl(q): return len(re.sub(r'\D', '', q[4]))
                T = [p for p in T if not any(_iou(q, p) > 0.3 and _dl(q) > _dl(p) for q in T2)]   # «1» вместо «119» — берём полное чтение из вырезки
                T = T + [q for q in T2 if not any(_iou(q, p) > 0.3 for p in T)]
            if SEG and a.get('seg'): T = [q for q in T if in_seg(q, a['seg'])]   # текст соседнего ценника — не наш
            own_cut = None
            if OWN and self.chain in ('magnit', 'pyat'): T, own_cut = own_tag(T, a['pb'], [o['pb'] for o in anchors if o is not a], tight=self.chain == 'magnit')   # патч 23: два ценника в одном прямоугольнике
            r = parse_tag(T, self.chain, edge=edge, pb=a['pb'])
            if r.get('_frag') and dark_share(img, r['_frag'], r['_frag'][3] - r['_frag'][1]) > 0.3:   # «цифра» — из тёмной полосы «-38%», не обрезок цены
                fb = [round(v) for v in r['_frag']]
                T = [q for q in T if [round(v) for v in q[:4]] != fb]; r = parse_tag(T, self.chain, edge=edge, pb=a['pb'])
            if self.chain == 'dixy' and PCT and not r['price'] and r.get('_big'):   # патч 15: взяли «20» из кружка «20%» — это процент, не цена
                T2 = pct_mark(T, tok); bt = [q for q in T2 if [round(v) for v in q[:4]] == [round(v) for v in r['_big']]]
                if bt and bt[0][4].endswith('%'):
                    r2 = parse_tag(T2, self.chain, edge=edge, pb=a['pb'])
                    if r2['price']:
                        n_ = bt[0][4][:-1]; b_ = bt[0]; hb_ = b_[3] - b_[1]
                        cash_ = any(re.search(r'К[ЕЭ][ШWЩ]|[КK][EЕЭ][ШWЩ]|БЭК', q[4].upper()) and abs((q[0] + q[2]) / 2 - (b_[0] + b_[2]) / 2) < 1.5 * hb_ and 0 < (q[1] + q[3]) / 2 - b_[3] < 1.5 * hb_ for q in tok)
                        m_ = [f'-{n_}%'] + (['кешбэк'] if cash_ and 'кешбэк' not in r2['mech'] else []) + ([r2['mech']] if r2['mech'] else [])
                        r = dict(r2, mech=', '.join(m_)); T = T2
            if a.get('twin') and not any(f.startswith('мультипак: итог') for f in r['flags']) and re.search(r'ПРИ ПОКУПК|БОЛЕЕ ШТ|ОТ ?\d ?ШТ|ЗА ?КАЖДУЮ', ' '.join(q[4] for q in T).upper()):
                lt = min((a, a['twin']), key=lambda q: dark_share(img, q['pb'], q['h']))   # мультипак в кружке не берём — цена за 1 шт
                if lt is not a: r = parse_tag(T, self.chain, edge=edge, pb=lt['pb'])
            elif a.get('twin') and not r['price']:   # патч 14: цену в кружке не прочитали — берём вторую крупную того же ценника
                r = parse_tag(T, self.chain, edge=edge, pb=a['twin']['pb'])
                if r['price']: r['_circ_pb'] = a['pb']
            if FIX['LEFT'] and CHAINS[self.chain].get('left_fix') and r.get('_big') and r['price']:
                r2, T2, x0n = self.left_rescue(img, r, T, x0, y0, x1, y1, a, edge)
                if r2 is not None: r, T, x0 = r2, T2, x0n
            if 'копейки не прочитаны' in r['flags'] and r.get('_big'):
                extra = self.kop_rescue(img, r['_big'])
                if extra:
                    r = parse_tag(T + [extra], self.chain, edge=edge, pb=a['pb'])
            if SUPK and 'копейки не прочитаны' in r['flags'] and r.get('_big'):   # патч 19 (top-5 тип 2): перечитать копейки в увеличении
                sgk = (a.get('seg') if SEG else None) or [x0, y0, x1, y1]
                if not edge_cut(img, dict(r, pbox=None)):   # обрезанный краем кадра — по правилу пропускается (тип 5); целый у края — дочитываем
                    ez = self.kop_zoom(img, r['_big'], a.get('seg') if SEG else None)
                    if ez:
                        r2 = parse_tag(T + [ez], self.chain, edge=edge, pb=a['pb'])
                        if r2['price'] and 'копейки не прочитаны' not in r2['flags'] and r2.get('_big') == r['_big']:   # та же крупная цена
                            r, T = r2, T + [ez]; r['flags'].append('копейки дочитаны в увеличении: «%s»' % ez[4][:2])
            if SUPK and r.get('_big') and any(('копейки' in f or 'склейка' in f) for f in r['flags']):   # патч 19
                bt = next((t for t in T if [round(v) for v in t[:4]] == [round(v) for v in r['_big']]), None)
                bh_ = r['_big'][3] - r['_big'][1]
                ot_ = any(re.fullmatch(r'[оoО][тT]', t[4].strip()) and t[3] <= r['_big'][1] + 0.3 * bh_ and r['_big'][1] - 1.5 * bh_ <= t[1] for t in T)   # «от 23.99» — рекламная табличка
                sg_ = (a.get('seg') if SEG else None) or [x0, y0, x1, y1]
                cut_ = sg_[0] <= 3 or sg_[2] >= img.shape[1] - 3   # обрезан краем кадра — по правилу выгрузки пропускается, не дочитываем
                sx = glyph_split(img, r['_big'], bt[4].replace(' ', '')) if bt and not ot_ and not cut_ else None
                if sx:
                    s_ = bt[4].replace(' ', ''); T2 = [t for t in T if t is not bt] + [[bt[0], bt[1], sx, bt[3], s_[:-2], bt[5]], [sx, bt[1], bt[2], bt[1] + 0.55 * (bt[3] - bt[1]), s_[-2:], bt[5]]]
                    r2 = parse_tag(T2, self.chain, edge=edge, pb=a['pb'])
                    if r2['price'] and r2['price'].replace('.', '') == s_:
                        r, T = r2, T2; r['flags'].append('копейки мелкие верхние: «%s» = %s.%s (по высоте цифр)' % (s_, s_[:-2], s_[-2:]))
            if OLDV and r.get('old') and r['price']: self.old_vote(img, r, T, tok)   # патч 28
            r['box'] = [int(x0), int(y0), int(x1), int(y1)]; r['pbox'] = [int(v) for v in a['pb']]
            if SEG and a.get('seg'): r['seg'] = [int(v) for v in a['seg']]
            if FIRSTP and self.chain == 'magnit' and r['is_tag'] and first_price_tag(T):   # патч 18
                r = self.first_price(img, r, a)
            r = apply_color(r, img, self.chain)
            r = circle_price(r, T, img, self.chain, [q['pb'] for q in anchors if q is not a])   # патч 14
            if NAMEZ2 and r['is_tag'] and 'название не прочитано' in r['flags'] and r['price'] and r.get('_big'):
                r, T, zt = self.name_rescue(img, r, T, dict(a, own_cut=own_cut) if own_cut else a, edge)
                if zt: r['txt_name'] = zt
            if NAMEZ and r['is_tag']:
                r, T, zt = self.name_zoom(img, r, T, dict(a, own_cut=own_cut) if own_cut else a, edge)
                if zt: r['txt_name'] = zt   # дословно, что прочитано в полосе названия крупнее (txt — как было)
                try:
                    from fabrika import names as _NM
                    r.update(_NM.normalize(r, self.chain))
                except Exception: pass
            r.pop('_rest', None); r.pop('_circ_pb', None); r.pop('_frag', None)
            if DEBUG: r['_T'] = [[round(v, 1) for v in q[:4]] + [q[4], round(q[5], 3)] for q in T]; r['_edge'] = edge
            if FRAME50 and not r['price'] and 'крупная цена не найдена' in r['flags']:
                # 0.5.0: крупная цена прочитана на всём кадре (якорь), но пропала при чтении вырезки (крупные «99» жёлтых ценников
                # Пятёрочки уменьшаются и теряются). Добавляем чтение всего кадра внутри своего ценника (его цветной прямоугольник)
                # и разбираем ещё раз. Берём, только если копейки прочитаны и крупная цена — та же, что у якоря.
                def _iou50(p, q):
                    ix = max(0, min(p[2], q[2]) - max(p[0], q[0])); iy = max(0, min(p[3], q[3]) - max(p[1], q[1]))
                    u = (p[2] - p[0]) * (p[3] - p[1]) + (q[2] - q[0]) * (q[3] - q[1]) - ix * iy
                    return ix * iy / u if u > 0 else 0
                sg50 = list((a.get('seg') if SEG else None) or [x0, y0, x1, y1])
                rc50 = a.get('rect')
                if rc50 is not None:
                    m50 = 0.1 * a['h']; sg50 = [max(sg50[0], rc50[0] - m50), max(sg50[1], rc50[1] - m50), min(sg50[2], rc50[2] + m50), min(sg50[3], rc50[3] + m50)]
                add = [list(a['pb'][:4]) + [a['p'], a['pc']]] if a.get('pc', 0) >= 0.8 else []
                add += [list(q) for q in tok if in_seg(q, sg50) and _iou50(q, a['pb']) < 0.3]
                T50 = [q for q in T if _iou50(q, a['pb']) < 0.3 and in_seg(q, sg50)]
                for q in add:
                    if not any(_iou50(q, o) > 0.3 for o in T50): T50.append(q)
                h50 = a['h']; T50 = [q for q in T50 if a['pb'][0] - 2.0 * h50 <= (q[0] + q[2]) / 2 <= a['pb'][2] + 2.0 * h50]
                if CHAINS[self.chain].get('left_fix'): T50 = [q for q in T50 if (q[0] + q[2]) / 2 >= a['pb'][0] - 1.5 * h50]   # Дикси: название над ценой, не левее 1.5 высоты цены   # текст соседнего ценника сбоку — не наш
                T50, oc50 = own_tag(T50, a['pb'], [o['pb'] for o in anchors if o is not a], tight=self.chain == 'magnit') if OWN else (T50, own_cut)
                r50 = parse_tag(T50, self.chain, edge=edge, pb=a['pb']) if add else dict(price='')
                if (r50['price'] and r50.get('_big') and _iou50(r50['_big'], a['pb']) > 0.5 and r50.get('is_tag')
                        and not any(f in r50['flags'] for f in ('копейки не прочитаны', 'копейки слиты с рублями', 'крупная цена не найдена'))
                        and not any(f.startswith(('склейка', 'цена не взята')) for f in r50['flags'])):
                    r, T, own_cut = r50, T50, oc50
                    r['flags'] = r['flags'] + ['крупная цена взята из чтения всего кадра (0.5.0)']
                    r['box'] = [int(x0), int(y0), int(x1), int(y1)]; r['pbox'] = [int(v) for v in a['pb']]
                    if SEG and a.get('seg'): r['seg'] = [int(v) for v in a['seg']]
                    r = apply_color(r, img, self.chain)
                    try:
                        from fabrika import names as _NM
                        r.update(_NM.normalize(r, self.chain))
                    except Exception: pass
                    r.pop('_rest', None); r.pop('_circ_pb', None); r.pop('_frag', None)
                    if DEBUG: r['_T'] = [[round(v, 1) for v in q[:4]] + [q[4], round(q[5], 3)] for q in T]; r['_edge'] = edge
            if FRAME50 and not r['is_tag'] and r.get('_big') and r['price'] and '.' in r['price'] and not r.get('skip'):
                # 0.5.0: ценник любого цвета (белый, жёлтый, красный, промо) — крупная цена с прочитанными копейками внутри
                # своего прямоугольника бумаги ценника. Подписи («КАРТА», «ВЫГОДА», «КГ») OCR мог не прочитать — ценник не теряем.
                bg_ = r['_big']; bt_ = next((t for t in T if [round(v) for v in t[:4]] == [round(v) for v in bg_]), None)
                if (bt_ is not None and bt_[5] >= 0.9 and not any(f in r['flags'] for f in ('копейки не прочитаны', 'копейки слиты с рублями'))
                        and not any(f.startswith(('склейка', 'дата/код')) for f in r['flags'])
                        and tag_rect(img, a['box'], a['pb']) is not None):
                    r['is_tag'] = True; r['flags'] = r['flags'] + ['ценник найден по рамке (0.5.0): подписи не прочитаны — проверьте']
                    r['frame50'] = True
            if not r['is_tag']:
                if DEBUG: dropped.append(r)
                nottag += 1
                continue
            r['box'] = [int(x0), int(y0), int(x1), int(y1)]; r['pbox'] = [int(v) for v in a['pb']]
            if own_cut: r['own_cut'] = [None if v is None else int(v) for v in own_cut]   # патч 23: граница своего ценника по x
            if EDGE5 and 'ценник у края кадра' in r['flags'] and not r.get('skip'):   # патч 25: у края — либо целиком (без «Проверить»), либо пропуск
                why_e = edge_cut(img, r)
                if why_e or not r['price']:
                    r['skip'] = why_e or 'ценник у края кадра: цена не прочитана'
                    r['price'] = r['old'] = r['card_price'] = ''   # по видимым цифрам цену не пишем никуда (ни в файл, ни в «Проверить», ни в «Базу цен»)
                elif '.' in r['price'] and not any(f in r['flags'] for f in ('копейки не прочитаны', 'копейки слиты с рублями')) and len(re.findall(r'[А-ЯЁа-яё]', r.get('name') or '')) >= 6:
                    r['flags'] = [f for f in r['flags'] if f != 'ценник у края кадра'] + ['у края кадра, но целиком в кадре']
                    if r['conf'] >= 0.6 - 1e-6: r['conf'] = max(r['conf'], r.get('conf_ne', r['conf']))
            if SEG and a.get('seg') and r.get('_big') is not None and r['price'] and not same_seg(r['_big'], a['seg']):   # патч 17
                r['skip'] = 'цена не с того ценника, где напечатано название'
            if STRICT26 and r['price'] and not r.get('skip'):
                cut26, _ = whole_cut(img, r['pbox'], T=T, others=[o['pb'] for o in anchors if o is not a])
                if cut26:
                    r['skip'] = 'ценник обрезан краем кадра (%s): берём только целый ценник' % '/'.join(dict(L='слева', R='справа', T='сверху', B='снизу')[c] for c in cut26)
            if CASE26 and self.chain == 'magnit' and r['price'] and not r.get('skip'):
                r['_caps'] = [q[:5] for q in T if len(q[4].split()) >= 3 and re.search('[А-ЯЁ]{3}', q[4]) and not re.search('[а-яё]', q[4]) and q[3] < a['pb'][1]]
            if unreadable(r):   # 0.3.9.3 патч 10: не в файл, не в «Проверить», не в «Базу цен» — только счётчик
                skipped += 1
                if P45: skip_list.append(skip_entry(r))   # патч 45: вырезка и причина каждого пропуска (правило пропуска не менялось)
                if DEBUG: dropped.append(dict(r, skip=r.get('skip') or 'обрезанный или нечитаемый ценник'))
                continue
            if SUPK and OWN and r['price'] and '.' in r['price'] and 0.8 <= r['conf'] < 0.9 and not r['flags'] and r.get('_big') and not edge_cut(img, dict(r, pbox=None)):
                ez = self.kop_zoom(img, r['_big'], a.get('seg') if SEG else None)   # патч 24 (тип 2): копейки прочитаны неуверенно — перечитать в увеличении
                if ez and ez[4][:2] == r['price'].split('.')[1]:
                    r['conf'] = 0.9; r['flags'].append('копейки подтверждены в увеличении: «%s»' % ez[4][:2])
            if r.get('_oldfix'):   # патч 28
                ov_, nv_ = r.pop('_oldfix')
                if r.get('old') == ov_: r['old'] = nv_; r['flags'].append('старая цена дочитана в увеличении: «%s» → %s' % (ov_, nv_))
            if P47 and self.chain == 'dixy' and r['price'] and r.get('_big') and any(f.startswith('необычные копейки') for f in r['flags']):   # патч 47: соц. цена Дикси
                try:
                    if self.soc_zoom(img, r, a.get('seg') if SEG else None):
                        kp_ = r['price'].split('.')[1]
                        r['flags'] = [f for f in r['flags'] if not f.startswith('необычные копейки')] + ['соц. цена (Дикси): копейки .%s — обычная цена' % kp_]
                        r['soc'] = True
                        if not check_flag(dict(r, conf=1.0)): r['conf'] = max(r['conf'], r.get('conf_ne', r['conf']))
                except Exception: pass
            if P45 and r['price'] and 'акция без второй цены' in r['flags'] and r.get('_big'):   # патч 45 п.4
                try: self.old_zoom(img, r, a.get('seg') if SEG else None)
                except Exception: pass
            r['check'] = check_flag(r)
            res.append(r)
        res = crowd_flags(res, self.chain)
        for r in res: name_verbatim(r)   # патч 26
        res = sibling_name(res)   # патч 27
        for r in res: r.pop('_nconf', None); r.pop('_nraw', None)
        if CASE26 and self.chain == 'magnit' and hasattr(self.det, 'rec_only'):
            for r in res: case_fix(img, r, self.det.rec_only)
        for r in res: r.pop('_caps', None)
        info = dict(pass1=round(t1 - t0, 2), pass2=round(time.time() - t1, 2), n=len(res), W=W, H=H, skipped_unreadable=skipped)
        if P45: info['skipped_list'] = skip_list
        info['skipped_focus'] = nfocus
        info['frames50'] = dict(candidates=len(anchors) + nfocus, records=len(res), unreadable=skipped, not_tag=nottag, focus=nfocus)   # 0.5.0: сверка «рамок найдено / записей»
        if DEBUG:
            info['dropped'] = dropped; info['tok'] = [[round(v, 1) for v in q[:4]] + [q[4], round(q[5], 3)] for q in tok]
        return res, info
        return res, dict(pass1=round(t1 - t0, 2), pass2=round(time.time() - t1, 2), n=len(res), W=W, H=H)
