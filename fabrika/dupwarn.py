# -*- coding: utf-8 -*-
"""0.3.9.3-preview, патч 08_dup_photos_warn (просьба автора 04.11: «программа говорила и предупреждала о том что грузятся одни и те же фото
и давала варианты ответов и как-то помечала, чтобы не было путаницы»).

Что делает:
* check(папка) — сразу при выборе папки (до распознавания) сравнивает снимки по содержимому (тот же отпечаток, что в progress.jsonl:
  sha1 первых 1 МБ + размер) со снимками прошлых запусков. Ответ: сколько из M уже загружались, в каком запуске (дата, сеть, папка).
* make_subset(...) — «Распознать только новые»: папка-подборка из ссылок на новые снимки в ~/FabrikaNeutral/Фото/Только новые/…
  (в папку Специалиста ничего не пишется, сами фото не копируются).
* write_mark/read_mark — пометка «повтор» у запуска (файл «повтор.json» в папке запуска): откуда, сколько фото повтор, что выбрано.
  По ней «История», очередь и «База цен» показывают «повтор» / «частично повтор: N фото» со ссылкой на исходный запуск.
Старые папки запусков не удаляются никогда."""
import os, json, time, hashlib, threading

MARK = 'повтор.json'
EXT = ('.heic', '.jpg', '.jpeg', '.png', '.mov', '.mp4', '.m4v')   # патч 27_video
_LOCK = threading.Lock()
_CACHE = {}        # out -> (mtime, size, {hash: file})
_FCACHE = {}       # (path, size, mtime) -> hash


def file_hash(path, n=1 << 20):
    """= core.file_hash (без тяжёлого импорта core): sha1(первые 1 МБ + размер)."""
    try:
        st = os.stat(path); k = (path, st.st_size, st.st_mtime)
        if k in _FCACHE: return _FCACHE[k]
        h = hashlib.sha1()
        with open(path, 'rb') as f:
            h.update(f.read(n)); f.seek(0, 2); h.update(str(f.tell()).encode())
        _FCACHE[k] = h.hexdigest(); return _FCACHE[k]
    except OSError: return ''


def folder_files(d):
    try:
        from fabrika.run import list_images
        return list_images(d)
    except Exception:
        out = []
        for root, dirs, fs in os.walk(d):
            dirs[:] = [x for x in dirs if not x.startswith('.') and x != 'Результат_распознавания']
            out += [os.path.join(root, f) for f in sorted(fs) if f.lower().endswith(EXT) and not f.startswith('.')]
        return out


def run_hashes(out):
    """{hash: файл} готового запуска — из его progress.jsonl (кэш по времени и размеру файла)."""
    p = os.path.join(out, 'progress.jsonl')
    try: st = os.stat(p)
    except OSError: return {}
    with _LOCK:
        c = _CACHE.get(out)
        if c and c[0] == st.st_mtime and c[1] == st.st_size: return c[2]
    m = {}
    try:
        for l in open(p, encoding='utf-8'):
            if '"hash"' not in l: continue
            try: d = json.loads(l)
            except Exception: continue
            if d.get('hash') and not d.get('error'): m.setdefault(d['hash'], d.get('file') or '')
    except OSError: pass
    with _LOCK: _CACHE[out] = (st.st_mtime, st.st_size, m)
    return m


def _runs():
    try:
        from fabrika import store as ST
        return ST.list_runs()
    except Exception: return []


def _when(r):
    p = r.get('passport') or {}
    return p.get('started') or r.get('date') or time.strftime('%d.%m.%Y %H:%M', time.localtime(os.path.getmtime(os.path.join(r['out'], 'progress.jsonl'))))


def _folder_of(r):
    p = r.get('passport') or {}
    m = read_mark(r['out'])
    if m.get('orig_short'): return m['orig_short']
    return p.get('source_short') or ('папка «%s»' % os.path.basename((r.get('photos') or '').rstrip('/')))


def check(path, skip_out=()):
    """Те же снимки уже загружались? -> dict(total, dup, new, full, prev{…}, runs, new_files, dup_files) или dup=0."""
    from fabrika.passport import TITLES
    files = folder_files(path); hs = [(f, file_hash(f)) for f in files]
    hs = [(f, h) for f, h in hs if h]
    res = dict(path=path, short='папка «%s»' % os.path.basename(path.rstrip('/')), total=len(hs), dup=0, new=len(hs), full=False,
               prev=None, runs=0, new_files=[f for f, _ in hs], dup_files=[])
    if not hs: return res
    want = {h for _, h in hs}; hit = {}; best = None
    skip = {os.path.abspath(x) for x in skip_out if x}
    for r in _runs():
        if os.path.abspath(r['out']) in skip: continue
        rh = run_hashes(r['out']); common = want & set(rh)
        if not common: continue
        for h in common: hit.setdefault(h, r['out'])
        if not best or len(common) > best[0]: best = (len(common), r)
        res['runs'] += 1
    if not hit: return res
    n, r = best
    res.update(dup=len(hit), new=len(hs) - len(hit), full=len(hit) == len(hs),
               new_files=[f for f, h in hs if h not in hit], dup_files=[f for f, h in hs if h in hit],
               prev=dict(out=r['out'], name=r.get('name') or os.path.basename(r['out']), chain=r.get('chain') or '',
                         chain_t=TITLES.get(r.get('chain'), r.get('chain') or '—'), when=_when(r), folder=_folder_of(r),
                         excel=r.get('excel') or '', n=n))
    return res


def make_subset(src, new_files, home=None):
    """«Распознать только новые»: подборка ссылок на новые снимки (папка в ~/FabrikaNeutral/Фото/Только новые/)."""
    from fabrika import passport as PP
    root = os.path.join(home or PP.home(), 'Фото', 'Только новые')
    name = '%s · новые %d фото · %s' % (os.path.basename(src.rstrip('/')) or 'фото', len(new_files), time.strftime('%d.%m_%H-%M-%S'))
    d = os.path.join(root, name.replace('/', '_')); os.makedirs(d, exist_ok=True)
    for f in new_files:
        t = os.path.join(d, os.path.basename(f)); k = 2
        while os.path.lexists(t):
            b, e = os.path.splitext(os.path.basename(f)); t = os.path.join(d, '%s_%d%s' % (b, k, e)); k += 1
        try: os.symlink(os.path.abspath(f), t)
        except OSError:
            import shutil; shutil.copy2(f, t)
    return d


def info_for_job(info, mode):
    """Пометка задачи/запуска по ответу Специалиста."""
    p = info.get('prev') or {}
    kind = 'повтор' if info.get('full') else 'частично повтор'
    if mode == 'new': kind = 'частично повтор'
    return dict(kind=kind, mode=mode, n_dup=info.get('dup', 0), n_new=info.get('new', 0), total=info.get('total', 0),
                of_out=p.get('out', ''), of_name=p.get('name', ''), of_when=p.get('when', ''), of_chain=p.get('chain', ''),
                orig_src=info.get('path', ''), orig_short=info.get('short', ''), at=time.strftime('%d.%m.%Y %H:%M'))


def label(m):
    """Текст метки: «повтор» / «частично повтор: N фото»."""
    if not m: return ''
    if m.get('kind') == 'повтор': return 'повтор'
    return 'частично повтор: %s фото' % m.get('n_dup', 0)


def write_mark(out, m):
    if not out or not m: return
    try:
        os.makedirs(out, exist_ok=True)
        json.dump(m, open(os.path.join(out, MARK), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    except OSError: pass


def read_mark(out):
    try: return json.load(open(os.path.join(out, MARK), encoding='utf-8'))
    except Exception: return {}


def replace_out(prev_out, chain):
    """«Распознать всё заново»: новая папка запуска рядом с прошлой (прошлая остаётся как есть)."""
    from fabrika import passport as PP
    base = os.path.basename((prev_out or '').rstrip('/')) or ('%s_повтор' % chain)
    d = os.path.join(PP.runs_root(), '%s · заново %s' % (base, time.strftime('%d.%m_%H-%M')))
    k = 2; d0 = d
    while os.path.exists(d): d = '%s_%d' % (d0, k); k += 1
    return d
