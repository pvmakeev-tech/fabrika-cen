# -*- coding: utf-8 -*-
"""Активные гиперссылки на фото в Excel: один клик — открывается фото (или крупный кроп ценника).
Ссылка — file:// на абсолютный путь на этом Маке: сначала копия фото в папке запуска, потом исходное фото; если фото нет на диске — URL облака."""
import os, json, threading
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

CROPS = 'Ценники'
_lock = threading.Lock()
_placed_cache = {}


def uri(p):
    if not p: return None
    if p.startswith(('http://', 'https://')): return p
    return Path(os.path.abspath(p)).as_uri()


def set_link(cell, target, text):
    """Ячейка-ссылка в стиле Excel «Гиперссылка»."""
    u = uri(target)
    cell.value = text
    if u:
        cell.hyperlink = u
        cell.style = 'Hyperlink'
    return cell


def placed_map(out):
    """{исходный путь -> копия в папке запуска} из группы.json."""
    k = os.path.abspath(out)
    if k not in _placed_cache:
        try: g = json.load(open(os.path.join(out, 'группы.json'), encoding='utf-8')); pl = g.get('meta', {}).get('placed', {})
        except Exception: pl = {}
        _placed_cache[k] = {p: os.path.join(out, r) for p, r in pl.items()}
    return _placed_cache[k]


def photo_target(out, p, placed=None, cloud=''):
    """Куда вести ссылку «Фото»: копия в папке запуска -> исходное фото -> ссылка на облако."""
    q = (placed or {}).get(p) if placed is not None else placed_map(out).get(p)
    if q and not os.path.isabs(q): q = os.path.join(out, q)
    for c in (q, p):
        if c and os.path.exists(c): return c
    return cloud or None


def crop_path(out, frame, j):
    return os.path.join(out, CROPS, f'{frame}_ценник{j + 1}.jpg')


def make_crops(out, recs, workers=4):
    """Крупные кропы ценников в <папка запуска>/Ценники/ (один раз; уже готовые не пересоздаются)."""
    from PIL import Image, ImageOps
    try:
        from pillow_heif import register_heif_opener; register_heif_opener()
    except Exception: pass
    os.makedirs(os.path.join(out, CROPS), exist_ok=True)

    def one(d):
        R = [(r.get('j', j), r) for j, r in enumerate(d.get('res', [])) if r.get('box') and not os.path.exists(crop_path(out, d['frame'], j))]
        if not R or not os.path.exists(d['file']): return 0
        try: im = ImageOps.exif_transpose(Image.open(d['file'])).convert('RGB')
        except Exception: return 0
        n = 0
        for j, r in R:
            x0, y0, x1, y1 = r['box']; dx = (x1 - x0) * 0.08; dy = (y1 - y0) * 0.08
            c = im.crop((max(0, x0 - dx), max(0, y0 - dy), min(im.width, x1 + dx), min(im.height, y1 + dy)))
            c.thumbnail((1400, 1400)); c.save(crop_path(out, d['frame'], j), 'JPEG', quality=85); n += 1
        return n
    with ThreadPoolExecutor(workers) as ex:
        return sum(ex.map(one, [d for d in recs if not d.get('dup') and d.get('res')]))


SKIPS = 'Пропущено'   # патч 45: вырезки пропущенных ценников


def skip_entries(d):
    """записи о пропусках кадра: из распознавания (info.skipped_list) и из фильтра старых прогонов (geom.apply)."""
    return list((d.get('info') or {}).get('skipped_list') or []) + list(d.get('unreadable_list') or [])


def skip_crops(out, recs):
    """<папка запуска>/Пропущено/<кадр>_пропускN.jpg -> [(d, k, запись, путь)]."""
    from PIL import Image, ImageOps
    try:
        from pillow_heif import register_heif_opener; register_heif_opener()
    except Exception: pass
    rows = []
    for d in recs:
        E = skip_entries(d)
        if not E or d.get('dup'): continue
        im = None
        for k, e in enumerate(E):
            cp = os.path.join(out, SKIPS, f"{d['frame']}_пропуск{k + 1}.jpg")
            b = e.get('box') or e.get('pbox')
            if b and len(b) == 4 and not os.path.exists(cp) and os.path.exists(d.get('file', '')):
                try:
                    if im is None: im = ImageOps.exif_transpose(Image.open(d['file'])).convert('RGB')
                    os.makedirs(os.path.join(out, SKIPS), exist_ok=True)
                    x0, y0, x1, y1 = b; dx = (x1 - x0) * 0.08; dy = (y1 - y0) * 0.08
                    c = im.crop((max(0, x0 - dx), max(0, y0 - dy), min(im.width, x1 + dx), min(im.height, y1 + dy)))
                    c.thumbnail((1400, 1400)); c.save(cp, 'JPEG', quality=85)
                except Exception: pass
            rows.append((d, k, e, cp if os.path.exists(cp) else ''))
    return rows
