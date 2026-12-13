# -*- coding: utf-8 -*-
"""0.3.9.3 патч 27_video: видео вдоль полки (.mov/.mp4/.m4v, iPhone HEVC/H.264, 4K).

Как работает:
1. expand(): видео -> выбранные кадры (JPEG, качество 95) в <папка запуска>/Кадры видео/<имя видео>/.
   Один проход по ролику: сдвиг кадра к кадру — фазовая корреляция (cv2.phaseCorrelate) на уменьшенной копии,
   резкость — дисперсия лапласиана. Следующий кадр берётся, когда камера ушла на 0,45–0,67 ширины кадра
   (перекрытие соседних выбранных кадров не меньше 1/3), из этого окна — самый резкий.
   Ценник шириной до 1/3 кадра (≤4–5 ценников по ширине) целиком попадает хотя бы в один выбранный кадр.
   Дата съёмки кадра = creation_time видео (атом mvhd, UTC -> местное время) + время кадра; пишется в EXIF
   DateTimeOriginal, поэтому «База цен» берёт дату съёмки как для фото.
2. Каждый кадр распознаётся обычным Recognizer.frame — все правила фото действуют без изменений
   (целый ценник, базовая информация, правило края кадра, нечитаемые пропускаются).
3. dedupe_progress(): один и тот же ценник в нескольких кадрах одного видео — одна строка.
   Совпадение — по месту на полке: крупная цена переводится в общие координаты ролика (накопленный сдвиг кадра);
   центры ближе 0,5 ширины/высоты крупной цены -> тот же ценник; либо та же цена (и старая) и рамки ценника
   перекрываются ≥ 50% меньшей (рамка цены могла лечь на другое число того же ценника). Остаётся лучшее чтение
   (сначала целое по правилу края выгрузки, затем без «Проверить», выше уверенность, длиннее название, дальше от края кадра); остальные — в d['video_dup'] (в файл, «Проверить» и «Базу цен» не идут).
   Если чтения одного ценника в разных кадрах разошлись по цене — оставшееся чтение помечается «Проверить».

Mac: opencv-python (колёса для macOS) читает HEVC/H.264 встроенным FFmpeg; поворот iPhone (метаданные rotation)
OpenCV ≥4.5 применяет сам (CAP_PROP_ORIENTATION_AUTO). HDR (HLG/Dolby Vision, 10 бит) OpenCV переводит в 8 бит без
тон-маппинга — цвета бледнее; поэтому в инструкции HDR-видео выключено, а в журнале — предупреждение."""
import os, re, json, time, struct, datetime, shutil, subprocess

VIDEO_EXT = ('.mov', '.mp4', '.m4v')
FRAMES_DIR = 'Кадры видео'
LO, HI = 0.45, 2.0 / 3.0          # окно сдвига до следующего кадра (доля кадра): перекрытие ≥ 1/3
START = 0.01                      # первый кадр — самый резкий в самом начале ролика (до сдвига 0,01 кадра): левый край полки не теряем
END = 0.01                        # последний кадр ролика берётся, если он ушёл от последнего выбранного больше чем на 0,01 кадра
SMALL = 480                       # ширина копии для сдвига
SHARPW = 960                      # ширина копии для резкости
MAN = 'кадры.json'
TAG = '__v'                       # IMG_1234__v000123.jpg — кадр 123 видео IMG_1234.MOV


def is_video(p): return str(p).lower().endswith(VIDEO_EXT)


def is_frame(p): return TAG in os.path.basename(str(p))


def frame_label(p):
    """«Кадр» для Excel: IMG_1234 · 12,3 с (время кадра в видео)."""
    b = os.path.basename(p); m = re.match(r'(.+?)__v(\d+)_t(\d+)\.', b)
    if not m: return None
    k = re.search(r'(IMG_\d{3,5})', m.group(1), re.I)
    return '%s · %s с' % (k.group(1).upper() if k else m.group(1), ('%.1f' % (int(m.group(3)) / 10.0)).replace('.', ','))


# ------------------------------------------------------------------ дата съёмки
def creation_time(path):
    """creation_time видео (местное время) или None. Без ffprobe: атом moov/mvhd (секунды с 1904-01-01 UTC)."""
    try:
        with open(path, 'rb') as f:
            data = _find_atom(f, [b'moov', b'mvhd'])
        if data:
            ver = data[0]
            secs = struct.unpack('>Q', data[4:12])[0] if ver == 1 else struct.unpack('>I', data[4:8])[0]
            if secs > 0:
                utc = datetime.datetime(1904, 1, 1, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=secs)
                if utc.year >= 2005: return utc.astimezone().replace(tzinfo=None)
    except Exception: pass
    return None


def _find_atom(f, path):
    f.seek(0, 2); end = f.tell(); f.seek(0); start = 0
    for i, name in enumerate(path):
        pos = start; found = None
        while pos + 8 <= end:
            f.seek(pos); hdr = f.read(8)
            if len(hdr) < 8: break
            size, typ = struct.unpack('>I4s', hdr); hl = 8
            if size == 1: size = struct.unpack('>Q', f.read(8))[0]; hl = 16
            elif size == 0: size = end - pos
            if size < hl: break
            if typ == name: found = (pos + hl, pos + size); break
            pos += size
        if not found: return None
        start, end = found
    f.seek(start); return f.read(min(end - start, 4096))


def hdr_info(path):
    """'HLG'/'PQ' если видео HDR (по ffprobe, если он есть), иначе ''."""
    fp = shutil.which('ffprobe')
    if not fp: return ''
    try:
        o = subprocess.run([fp, '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=color_transfer,pix_fmt', '-of', 'json', path],
                           capture_output=True, text=True, timeout=20).stdout
        s = (json.loads(o).get('streams') or [{}])[0]
        t = s.get('color_transfer', '')
        return 'HLG' if t == 'arib-std-b67' else 'PQ' if t == 'smpte2084' else ''
    except Exception: return ''


# ------------------------------------------------------------------ выбор кадров
def _gray(fr, w):
    import cv2
    h = int(round(fr.shape[0] * w / fr.shape[1]))
    return cv2.cvtColor(cv2.resize(fr, (w, h), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)


def _sharp(g):
    import cv2
    h, w = g.shape; c = g[h // 6: h - h // 6, w // 10: w - w // 10]
    return float(cv2.Laplacian(c, cv2.CV_64F).var())


def select(path, on_frame=None, log=print):
    """Один проход: вызывает on_frame(idx, t, full_bgr, pos_full, sharp) для выбранных кадров. -> dict(сводка)."""
    import cv2, numpy as np
    cap = cv2.VideoCapture(path)
    if not cap.isOpened(): raise RuntimeError('видео не открывается: %s' % os.path.basename(path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0; nfr = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, int(round(fps / 30.0)))      # 60 к/с -> каждый 2-й кадр
    win = None; prev = None; pos = np.zeros(2); vel = np.zeros(2); i = -1; n_read = 0; n_weak = 0; n_fast = 0
    anchor = None; best = None; last = None; first_pos = None; chosen = []; W = H = 0; k = 1.0
    def commit(c):
        nonlocal anchor
        chosen.append(dict(idx=c['idx'], t=round(float(c['t']), 2), dx=round(float(c['pos'][0]), 1), dy=round(float(c['pos'][1]), 1), sharp=round(float(c['sharp']), 1)))
        if on_frame: on_frame(c['idx'], c['t'], c['fr'], c['pos'], c['sharp'])
        anchor = c['pos'].copy()
    def dist(p, q): return max(abs(p[0] - q[0]) / W, abs(p[1] - q[1]) / H)
    while True:
        ok = cap.grab()
        if not ok: break
        i += 1
        if i % step: continue
        ok, fr = cap.retrieve()
        if not ok or fr is None: continue
        n_read += 1
        if not W:
            H, W = fr.shape[:2]; k = W / float(SMALL)
        g = _gray(fr, SMALL).astype(np.float32)
        if win is None: win = cv2.createHanningWindow((g.shape[1], g.shape[0]), cv2.CV_32F)
        if prev is not None:
            (sx, sy), resp = cv2.phaseCorrelate(prev, g, win)
            if resp > 0.03: vel = np.array((sx * k, sy * k)); pos += vel
            else: pos += vel; n_weak += 1   # слабый отклик (смаз, тряска, перекрыто): сдвиг как у предыдущего кадра
        prev = g
        s = _sharp(_gray(fr, SHARPW)); t = i / fps
        cur = dict(idx=i, t=t, fr=fr, pos=pos.copy(), sharp=s)
        if first_pos is None: first_pos = pos.copy()
        if anchor is None:                         # начало ролика: самый резкий до сдвига START
            if dist(pos, first_pos) <= START:
                if best is None or s > best['sharp']: best = cur
                last = cur; continue
            commit(best); best = None
        d = dist(pos, anchor)
        if LO <= d <= HI:
            if best is None or s > best['sharp']: best = cur
        elif d > HI:
            if best is None: n_fast += 1   # камера ушла дальше окна за один шаг — перекрытие меньше 1/3
            commit(best if best is not None else (last if last is not None and dist(last['pos'], anchor) > 0.05 else cur)); best = None
            d = dist(pos, anchor)
            if LO <= d <= HI: best = cur
        last = cur
    cap.release()
    if anchor is None and best is not None: commit(best); best = None
    if best is not None and last is not None and best is not last and dist(last['pos'], best['pos']) > END:
        commit(best); best = None   # в окне был кадр резче, но до конца ролика ещё есть полка — берём и его, и последний
    if best is not None: commit(best)
    elif last is not None and anchor is not None and dist(last['pos'], anchor) > END: commit(last)
    return dict(fps=round(fps, 3), frames=nfr or i + 1, read=n_read, W=W, H=H, chosen=chosen, weak=n_weak, fast=n_fast,
                pan=dict(dx=round(float(pos[0]), 1), dy=round(float(pos[1]), 1)))


def _exif_bytes(dt):
    from PIL import Image
    ex = Image.Exif(); v = dt.strftime('%Y:%m:%d %H:%M:%S')
    ex[306] = v; ifd = ex.get_ifd(0x8769); ifd[36867] = v; ifd[36868] = v
    return ex.tobytes()


def extract(path, dest, log=print):
    """Видео -> кадры в dest (повторный вызов для того же видео берёт готовые кадры по манифесту)."""
    from fabrika.core import file_hash
    os.makedirs(dest, exist_ok=True)
    h = file_hash(path); mp = os.path.join(dest, MAN)
    try:
        with open(mp, encoding='utf-8') as fi: m = json.load(fi)
        if m.get('hash') == h and all(os.path.exists(os.path.join(dest, c['file'])) for c in m['chosen']):
            return m
    except Exception: pass
    from PIL import Image
    import cv2
    t0 = time.time(); ct = creation_time(path); stem = os.path.splitext(os.path.basename(path))[0]
    def save(idx, t, fr, pos, sharp):
        f = '%s%s%06d_t%05d.jpg' % (stem, TAG, idx, int(round(t * 10)))
        im = Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
        kw = dict(quality=95, subsampling=0)
        if ct: kw['exif'] = _exif_bytes(ct + datetime.timedelta(seconds=t))
        im.save(os.path.join(dest, f + '.tmp'), 'JPEG', **kw); os.replace(os.path.join(dest, f + '.tmp'), os.path.join(dest, f))
    s = select(path, save, log)
    for c in s['chosen']: c['file'] = '%s%s%06d_t%05d.jpg' % (stem, TAG, c['idx'], int(round(c['t'] * 10)))
    s.update(video=os.path.abspath(path), hash=h, created=ct.strftime('%d.%m.%Y %H:%M:%S') if ct else '', hdr=hdr_info(path),
             secs=round(time.time() - t0, 1))
    with open(mp + '.tmp', 'w', encoding='utf-8') as fo: json.dump(s, fo, ensure_ascii=False, indent=1)
    os.replace(mp + '.tmp', mp)
    return s


def expand(files, out, log=print):
    """Список файлов очереди: видео заменяется выбранными кадрами. -> (files, {video: manifest})."""
    res, vids = [], {}
    for p in files:
        if not is_video(p): res.append(p); continue
        stem = os.path.splitext(os.path.basename(p))[0]
        dest = os.path.join(out, FRAMES_DIR, stem)
        try:
            m = extract(p, dest, log)
        except Exception as e:
            log('ВНИМАНИЕ: видео %s не прочитано: %s' % (os.path.basename(p), e)); continue
        fr = [os.path.join(dest, c['file']) for c in m['chosen']]
        vids[os.path.abspath(p)] = dict(m, dir=dest)
        dur = m['frames'] / max(m['fps'], 1)
        log('видео %s: %d кадров выбрано из %d (%.0f с ролика, %dx%d%s)' % (os.path.basename(p), len(fr), m['frames'], dur, m['W'], m['H'],
            ', HDR %s — цвета могут быть искажены, снимайте с выключенным HDR' % m['hdr'] if m.get('hdr') else ''))
        if m.get('fast'): log('ВНИМАНИЕ: видео %s: камера местами двигалась слишком быстро (%d раз) — ценники на этих участках могли не попасть целиком ни в один кадр; идите медленнее' % (os.path.basename(p), m['fast']))
        if not m.get('created'): log('ВНИМАНИЕ: у видео %s нет даты съёмки — дата будет по времени распознавания' % os.path.basename(p))
        res += fr
    return res, vids


# ------------------------------------------------------------------ один ценник в нескольких кадрах
def _letters(s): return len(re.findall(r'[А-ЯЁа-яёA-Za-z]', s or ''))


def _rank(r, W, H):
    pb = r.get('pbox') or r.get('box') or [0, 0, 0, 0]
    margin = min(pb[0], pb[1], W - pb[2], H - pb[3]) / float(max(W, H) or 1)
    m = 0.5 * (pb[3] - pb[1])   # то же правило края, что в выгрузке (geom.WHY_EDGE): у края кадра ценник не берётся
    whole = not (pb[0] <= m or pb[1] <= m or pb[2] >= W - m or pb[3] >= H - m)
    return (1 if whole else 0, 0 if r.get('skip') else 1, 0 if r.get('check') else 1,
            round(float(r.get('conf') or 0), 2), min(_letters(r.get('name')), 40), margin)


def _ovl(a, b):
    """Пересечение двух рамок / площадь меньшей."""
    iw = min(a[2], b[2]) - max(a[0], b[0]); ih = min(a[3], b[3]) - max(a[1], b[1])
    if iw <= 0 or ih <= 0: return 0.0
    sa = (a[2] - a[0]) * (a[3] - a[1]); sb = (b[2] - b[0]) * (b[3] - b[1])
    return iw * ih / float(max(1, min(sa, sb)))


def dedupe(recs, manifests):
    """recs: {file: запись progress}. Убирает повторы одного ценника между кадрами одного видео. -> число убранных."""
    by_file = {}
    for v, m in manifests.items():
        for c in m['chosen']: by_file[os.path.join(m['dir'], c['file'])] = (v, c)
    groups = {}
    for f, d in recs.items():
        if f in by_file and not d.get('error'):
            groups.setdefault(by_file[f][0], []).append(d)
    removed = 0
    for v, D in groups.items():
        m = manifests[v]; W, H = m['W'], m['H']
        items = []
        for d in D:
            c = by_file[d['file']][1]
            for i, r in enumerate(d.get('res') or []):
                pb = r.get('pbox') or r.get('box')
                if not pb or not r.get('price'): continue
                cx = (pb[0] + pb[2]) / 2.0 - c['dx']; cy = (pb[1] + pb[3]) / 2.0 - c['dy']
                sg = r.get('seg') or r.get('box') or pb
                sg = (sg[0] - c['dx'], sg[1] - c['dy'], sg[2] - c['dx'], sg[3] - c['dy'])
                items.append(dict(d=d, i=i, r=r, cx=cx, cy=cy, w=pb[2] - pb[0], h=pb[3] - pb[1], t=c['t'], sg=sg))
        par = list(range(len(items)))
        def fd(x):
            while par[x] != x: par[x] = par[par[x]]; x = par[x]
            return x
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                A, B = items[a], items[b]
                if A['d'] is B['d']: continue
                if abs(A['cx'] - B['cx']) < 0.5 * max(A['w'], B['w']) and abs(A['cy'] - B['cy']) < 0.5 * max(A['h'], B['h']):
                    par[fd(a)] = fd(b)
                elif (A['r']['price'], A['r'].get('old') or '') == (B['r']['price'], B['r'].get('old') or '') and _ovl(A['sg'], B['sg']) >= 0.5:
                    # та же цена и тот же ценник по площади (рамка цены могла лечь на другое число ценника)
                    par[fd(a)] = fd(b)
        cl = {}
        for a in range(len(items)): cl.setdefault(fd(a), []).append(items[a])
        drop = {}
        for g in cl.values():
            # из одного кадра в группе — только один ценник (два разных ценника кадра не сливаем)
            if len(g) < 2: continue
            g.sort(key=lambda x: _rank(x['r'], W, H), reverse=True); keep = g[0]
            seen_d = {id(keep['d'])}; others = []
            for x in g[1:]:
                if id(x['d']) in seen_d: continue
                seen_d.add(id(x['d'])); others.append(x)
            prices = sorted({x['r']['price'] for x in [keep] + others})
            if len(prices) > 1:
                kr = keep['r']; kr['flags'] = list(kr.get('flags') or []) + ['видео: в соседних кадрах цена прочитана иначе (%s)' % ' / '.join(prices)]
                kr['check'] = True
            for x in others:
                drop.setdefault(id(x['d']), (x['d'], set()))[1].add(x['i'])
                x['r']['dup_of'] = '%s · ценник %s' % (frame_label(keep['d']['file']) or keep['d']['frame'], keep['i'] + 1)
        for d, idx in drop.values():
            res = d.get('res') or []
            for i, r in enumerate(res): r.setdefault('j', i)
            d['video_dup'] = (d.get('video_dup') or []) + [res[i] for i in sorted(idx)]
            d['res'] = [r for i, r in enumerate(res) if i not in idx]
            removed += len(idx)
    return removed


def dedupe_progress(prog, manifests, log=print):
    """Переписывает progress.jsonl: повторы ценников в кадрах видео убраны (повторный вызов безопасен)."""
    if not manifests or not os.path.exists(prog): return 0
    lines = []; recs = {}
    for l in open(prog, encoding='utf-8'):
        try: d = json.loads(l)
        except Exception: continue
        lines.append(d); recs[d['file']] = d   # последняя запись по файлу
    n = dedupe(recs, manifests)
    tmp = prog + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fo:
        for d in lines:
            if recs.get(d['file']) is d: fo.write(json.dumps(d, ensure_ascii=False) + '\n')
    os.replace(tmp, prog)
    nv = len(manifests); kept = sum(len(d.get('res') or []) for f, d in recs.items() if is_frame(f))
    log('видео: %d ролик(ов), ценников %d, повторов одного ценника в соседних кадрах убрано %d' % (nv, kept, n))
    return n


def middle_frame(path):
    """Кадр из середины ролика (RGB) — для определения сети по фото."""
    import cv2
    cap = cv2.VideoCapture(path); n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if n > 2: cap.set(cv2.CAP_PROP_POS_FRAMES, n // 2)
    ok, fr = cap.read(); cap.release()
    if not ok: raise RuntimeError('кадр не прочитан')
    return cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)


def count(folder):
    """(фото, видео) в папке — для подписи после выбора папки."""
    from fabrika.run import list_images
    fs = list_images(folder)
    v = sum(1 for f in fs if is_video(f)); return len(fs) - v, v
