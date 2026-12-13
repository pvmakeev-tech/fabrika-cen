# -*- coding: utf-8 -*-
"""Определение сети по фото: 1) подсказка в названии альбома / ссылке / папке; 2) текст на 8 фото (OCR кадра целиком).
Возвращает (chain|None, объяснение). Если не уверены — None: задача уходит в «Проверить», остальные идут дальше."""
import os, re

HINT = [('pyat', r'пят[её]рочк|pyaterochk|5ka|пятерка|пятёрка|(?<![a-zа-я])5ка'), ('perek', r'перекр[её]ст|perekr'),
        ('magnit', r'магнит|magnit'), ('dixy', r'дикси|dixy|dixie'), ('kb', r'красное.{0,3}белое|(?<![a-zа-я])к&б|(?<![a-z])kb(?![a-z])|krasnoe')]
SIGN = {
    'pyat': r'апельсин|global ?vil|глобал вил|кешб[эе]к|5ka|пят[её]рочк|выручай',
    'dixy': r'\d{9,11}_\d|дикси|dixy|клуб друзей|клуб друзен',
    'magnit': r'(?:py6|руб|pyб|ру6)\s?/\s?(?:kr|кг|шт|wt|шt|кt)|магнит|magnit|маrнит',
    'perek': r'перекр[её]ст|perekr|x5 ?клуб|клуб x5',
    'kb': r'красное ?(?:&|и) ?белое|krasnoe',
}
TITLES = {'pyat': 'Пятёрочка', 'perek': 'Перекрёсток', 'magnit': 'Магнит', 'dixy': 'Дикси', 'kb': 'Красное&Белое'}


# Названия сети, которые Специалист пишет в строке перед ссылкой («Пятёрочка https://…», «Dixie https://…»), рус/лат, любой регистр.
NAME_ALIAS = {
    'pyat': ('пятерочка', 'пятерка', '5ка', '5-ка', '5 ка', 'pyaterochka', 'pyatyorochka', 'pyaterocka', '5ka', 'x5 пятерочка'),
    'dixy': ('дикси', 'dixy', 'dixie', 'diksi'),
    'magnit': ('магнит', 'magnit'),
    'perek': ('перекресток', 'perekrestok', 'perekriostok'),
    'kb': ('красное&белое', 'красное и белое', 'красное белое', 'красное & белое', 'кб', 'к&б', 'k&b', 'kb', 'krasnoe&beloe', 'krasnoe i beloe', 'krasnoe beloe'),
}
_NA = {a: k for k, v in NAME_ALIAS.items() for a in v}


def chain_from_name(text):
    """Название сети, написанное Специалистом (строка перед ссылкой) -> ключ сети или None.
    Сначала точное совпадение с алиасом (после чистки знаков), потом from_hint по тексту; два разных совпадения -> None."""
    t = (text or '').lower().replace('ё', 'е').strip()
    t = t.strip(' \t:;,.—–-|<>«»"\'()[]#№')
    t = re.sub(r'\s+', ' ', t)
    if not t: return None
    if t in _NA: return _NA[t]
    hits = {k for a, k in _NA.items() if re.search(r'(?<![a-zа-я0-9])' + re.escape(a) + r'(?![a-zа-я0-9])', t)}
    if len(hits) == 1: return hits.pop()
    if hits: return None
    return from_hint(t)


def from_hint(text):
    t = (text or '').lower().replace('ё', 'е')
    hits = [k for k, rx in HINT if re.search(rx.replace('[её]', 'е'), t)]
    return hits[0] if len(hits) == 1 else None


def detect_chain(photos, hint='', n=12, ocr=None):
    h = from_hint(hint + ' ' + os.path.basename(photos.rstrip(os.sep)))
    if h: return h, f'по названию альбома/ссылки/папки («{TITLES[h]}»)'
    from fabrika.run import list_images
    from fabrika.core import load_image
    import numpy as np, cv2
    fs = list_images(photos)
    if not fs: return None, 'в папке нет фото'
    idx = sorted({int(len(fs) * (i + 0.5) / n) for i in range(n)})
    if ocr is None:
        from fabrika.core import Rapid
        ocr = Rapid(threads=4)
    score = {k: 0 for k in SIGN}; seen = {k: 0 for k in SIGN}
    for i in idx:
        try:
            from fabrika import video as _V   # патч 27_video: из видео — кадр из середины ролика
            im = _V.middle_frame(fs[i]) if _V.is_video(fs[i]) else load_image(fs[i]); im = np.asarray(im)
            hh, ww = im.shape[:2]; s = 1600 / max(hh, ww)
            txt = ' '.join(x[4] for x in ocr(cv2.resize(im, (int(ww * s), int(hh * s))))).lower()
        except Exception:
            continue
        for k, rx in SIGN.items():
            m = len(re.findall(rx, txt))
            if m: score[k] += min(m, 3); seen[k] += 1
    best = sorted(score.items(), key=lambda x: -x[1])
    (k1, s1), (k2, s2) = best[0], best[1]
    if s1 >= 2 and seen[k1] >= 2 and s1 >= 2 * max(s2, 1):
        return k1, f'по надписям на {seen[k1]} из {len(idx)} проверенных фото ({TITLES[k1]})'
    tops = ', '.join(f'{TITLES[k]} {v}' for k, v in best if v) or 'признаков сети нет'
    return None, f'по фото сеть не определена уверенно ({tops})'
