# -*- coding: utf-8 -*-
"""Пакетная обработка папки с фото ценников (тестовая версия «Фабрики цен»).
Очередь, продолжение после сбоя (progress.jsonl), пропуск дублей (по содержимому и по имени IMG_xxxx)."""
import os, re, json, time, argparse, platform, multiprocessing as mp
EXT = ('.jpg', '.jpeg', '.heic', '.heif', '.png', '.mov', '.mp4', '.m4v')   # патч 27_video: и видео вдоль полки
PREF = {'.heic': 0, '.heif': 0, '.jpg': 1, '.jpeg': 1, '.png': 2, '.mov': 5, '.mp4': 5, '.m4v': 5}   # Live Photo (IMG_1234.HEIC + IMG_1234.MOV): берём фото, ролик не нужен
CHAINS = ('pyat', 'perek', 'magnit', 'dixy', 'kb')
CHAIN_TITLES = {'pyat': 'Пятёрочка', 'perek': 'Перекрёсток', 'magnit': 'Магнит', 'dixy': 'Дикси', 'kb': 'Красное&Белое'}
SECTION_CHOICES = ('Овощи', 'Фрукты', 'Грибы', 'Зелень', 'Птица', 'Мясо', 'Проверить')
SKIP_DIRS = ('Результат_распознавания', 'Группы мониторинга', 'Секции', 'Кадры видео')

def list_images(folder, prefer='orig', skip=()):
    files = []; skip = {os.path.abspath(p) for p in skip}
    for root, dirs, fs in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith('.') and os.path.abspath(os.path.join(root, d)) not in skip]
        for f in fs:
            if f.lower().endswith(EXT) and not f.startswith(('._', '.')) and not re.search(r'__v\d{6}_t\d{5}\.jpg$', f, re.I):   # кадры видео — не исходники
                files.append(os.path.join(root, f))
    by = {}
    for p in sorted(files):
        m = re.search(r'(IMG_\d{3,5}|DSC_?\d{3,5}|\d{8}_\d{6})', os.path.basename(p), re.I)
        key = m.group(1).upper() if m else os.path.splitext(os.path.basename(p))[0]
        ext = os.path.splitext(p)[1].lower(); rank = PREF[ext] if prefer == 'orig' else -PREF[ext]
        if key not in by or rank < by[key][0]: by[key] = (rank, p)
    return [v[1] for k, v in sorted(by.items())]

def frame_no(p):
    from fabrika.video import frame_label
    fl = frame_label(p)   # кадр видео: «IMG_1234 · 12,3 с»
    if fl: return fl
    m = re.search(r'(IMG_\d{3,5})', os.path.basename(p), re.I)
    return m.group(1).upper() if m else os.path.splitext(os.path.basename(p))[0]

def default_parallel():
    """Apple Silicon: по 1 процессу на ~4 ядра, потоки ONNX = 4. M5 (10 ядер) -> 2 x 4."""
    n = os.cpu_count() or 4
    w = max(1, min(4, n // 4)); return w, max(1, min(4, n // w))

_R = None
def _init(chain, threads, coreml):
    global _R
    from fabrika.core import Recognizer
    _R = Recognizer(chain, threads=threads, coreml=coreml)

def _work(p):
    from fabrika.core import load_image, file_hash
    t = time.time()
    try:
        h = file_hash(p); img = load_image(p); t1 = time.time()
        try:
            from fabrika.core import exif_subject
            subj = exif_subject(p, img.shape[1], img.shape[0])   # 0.3.9.3 патч 16: точка фокуса из EXIF
        except Exception: subj = None
        res, info = _R.frame(img, subject=subj)
        for r in res: r.pop('_big', None)
        info['load'] = round(t1 - t, 2); info['total'] = round(time.time() - t, 2)
        return dict(file=p, hash=h, frame=frame_no(p), res=res, info=info)
    except Exception as e:
        return dict(file=p, hash=None, frame=frame_no(p), res=[], info={}, error=repr(e))

def run(a):
    if getattr(a, 'url', None):
        from fabrika.download import fetch, LinkError
        try:
            a.photos = fetch(a.url, root=a.dest_root, max_files=a.max_files)
        except LinkError as e:
            raise SystemExit(f'ОШИБКА: {e}')
    if not a.photos: raise SystemExit('ОШИБКА: укажите папку с фото (--photos) или ссылку (--url)')
    photos = os.path.abspath(os.path.expanduser(a.photos))
    if not os.path.isdir(photos): raise SystemExit(f'Нет такой папки с фото: {photos}')
    from fabrika import passport as PP
    if a.chain == 'auto':
        from fabrika.autonet import run_auto
        return run_auto(a)
    elif (getattr(a, 'chain_how', '') or '').startswith('из строки'):
        print(f'Сеть: {CHAIN_TITLES[a.chain]} ({a.chain_how})', flush=True)   # задана Специалистом в строке — фото не проверяем
    elif not hasattr(a, '_autonet_files') and not os.environ.get('FABRIKA_NO_DETECT') and not a.limit:
        try:
            from fabrika.detect import detect_chain
            ch, why = detect_chain(photos, hint=' '.join(filter(None, [getattr(a, 'url', '') or '', PP.album_of(photos)])))
        except Exception as e:
            ch, why = None, f'проверка не удалась: {e}'
        a.chain_how = 'выбрана вручную'
        if ch and ch != a.chain:
            a.chain_warn = f'выбрана сеть «{CHAIN_TITLES[a.chain]}», а по фото похоже на «{CHAIN_TITLES[ch]}» ({why}). Проверьте сеть!'
            print('ВНИМАНИЕ: ' + a.chain_warn, flush=True)
        elif ch: a.chain_how = f'выбрана вручную, по фото подтверждается ({why})'
    files0 = list_images(photos, a.prefer, skip=[])
    out = a.out and os.path.abspath(os.path.expanduser(a.out))
    if not out:
        _nv = sum(1 for f in files0 if f.lower().endswith(('.mov', '.mp4', '.m4v')))   # патч 27_video
        out = PP.result_dir(photos, a.chain, len(files0) - _nv, n_videos=_nv)
    os.makedirs(out, exist_ok=True)
    files = getattr(a, '_autonet_files', None)
    if files is None:
        files = list_images(photos, a.prefer, skip=[out])
        if a.limit: files = files[:a.limit]
    if not files: raise SystemExit(f'В папке {photos} нет фото (.jpg .heic .png) и видео (.mov .mp4)')
    from fabrika import video as VID
    if hasattr(a, '_autonet_files'):
        vids = a._autonet_videos
    else:
        files, vids = VID.expand(files, out, log=lambda m: print(m, flush=True))   # патч 27_video: видео -> выбранные кадры
    if not files: raise SystemExit(f'В папке {photos} нет фото, а видео не прочитаны')
    print(f'Результат: {out}', flush=True)
    dw, dt = default_parallel(); W = a.workers or dw; T = a.threads or dt
    print(f'Python {platform.python_version()} {platform.machine()} | процессов {W} x потоков {T} | CoreML: {"да" if a.coreml else "нет"}')
    if platform.system() == 'Darwin' and platform.machine() != 'arm64':
        print('ВНИМАНИЕ: Python работает через Rosetta (x86_64) — будет в 2–3 раза медленнее. См. ЗАПУСК_НА_MAC.md, раздел «Ошибки».')
    t_start = time.time()
    prog = os.path.join(out, 'progress.jsonl'); done = {}; hashes = set()
    if os.path.exists(prog):
        for l in open(prog, encoding='utf-8'):
            try:
                d = json.loads(l)
                if not d.get('error'): done[d['file']] = d; hashes.add(d['hash'])
            except Exception: pass
    todo = [p for p in files if p not in done]
    print(f'кадров: {len(files)}, уже готово: {len(done)}, в очереди: {len(todo)}', flush=True)
    t0 = time.time(); n = 0
    progress = getattr(a, '_autonet_progress', lambda n, total: None)
    progress(len(done), len(files))
    if todo:
        from fabrika.guard_pool import GuardPool
        TO = getattr(a, 'photo_timeout', 0) or float(os.environ.get('FABRIKA_PHOTO_TIMEOUT', '60'))
        diag = os.path.join(out, 'зависания.txt')
        print(f'защита: таймаут на фото {TO:.0f} с (растёт до 8× медианы), упавший/зависший воркер перезапускается', flush=True)
        gp = GuardPool(W, a.chain, T, a.coreml, timeout=TO, diag=diag, log=lambda m: print(m, flush=True))
        with open(prog, 'a', encoding='utf-8') as fo:
            for d in gp.run(todo):
                n += 1
                if d['hash'] and d['hash'] in hashes: d['dup'] = True; d['res'] = []
                if d['hash']: hashes.add(d['hash'])
                fo.write(json.dumps(d, ensure_ascii=False) + '\n'); fo.flush()
                el = time.time() - t0
                tail = (f" {d['error']}" if d.get('skipped') else (f" ОШИБКА {d['error']}" if d.get('error') else ''))
                print(f"[{len(done)+n}/{len(files)}] {os.path.basename(d['file'])}: ценников {len(d['res'])}, {d['info'].get('total','?')} с; осталось ~{el/n*(len(todo)-n)/60:.1f} мин" + tail, flush=True)
                progress(len(done) + n, len(files))
        st = gp.stats
        if st['hung'] or st['crashed']:
            print(f"ВНИМАНИЕ: пропущено фото — зависло {st['hung']}, упало {st['crashed']} (перезапусков воркеров {st['restarts']}). Подробности: {diag}. Повторный запуск задачи попробует их ещё раз.", flush=True)
    if vids: VID.dedupe_progress(prog, vids, log=lambda m: print(m, flush=True))   # патч 27_video: один ценник в нескольких кадрах — одна строка
    try:   # 0.5.1: перепроверка цен ИИ (Qwen3.5-2B, судья 4B, локально). Цены не меняет, только пометка «Проверить». Выключить: FABRIKA_VLM=0 или scripts/toggle_ai_check.command
        from fabrika import vlmcheck as _VC
        if _VC.enabled(): _VC.verify(prog, a.chain, log=lambda m: print(m, flush=True))
    except Exception as _e: print(f'ВНИМАНИЕ: перепроверка ИИ пропущена: {_e}', flush=True)
    from fabrika.export import export
    secmap, meta = sort_sections(a, photos, out, prog, files)
    try:  # для пересборки Excel после правок на экране «Проверить» (без повторной раскладки фото)
        json.dump(dict(secmap={p: list(v) for p, v in secmap.items()}, meta=meta, files=files),
                  open(os.path.join(out, 'группы.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    except OSError: pass
    pas = PP.make(a, photos, out, files, secmap, prog, t_start)
    xl = os.path.join(out, pas['excel']); k = export(prog, xl, secmap, meta, files, passport=pas)
    old = PP.load(out) or {}
    try: pas['excel_copy'] = PP.publish(xl, old)
    except OSError as e: print(f'ВНИМАНИЕ: не удалось положить копию в «{PP.RESULTS_NAME}»: {e}'); pas['excel_copy'] = ''
    PP.save(out, pas, k)
    try:   # 0.3.8 идея 31: каждый распознанный ценник — в «Базу цен» (локальная SQLite), файл ФРОВ не нужен
        from fabrika import pricedb as _DB
        _r = _DB.ingest_photo_run(out, a.chain, pas)
        print(f'«База цен»: записано ценников {_r["n"]} (выгрузка №{_r["session_id"]}, сомнительных {_r["doubt"]})', flush=True)
    except Exception as _e: print(f'ВНИМАНИЕ: «База цен» не обновлена: {_e}', flush=True)
    oth = (pas.get('groups') or {}).get((meta or {}).get('off') or 'Другое', {}).get('tags', 0)
    nt = pas.get('not_taken', 0)
    print(f"Пропущено {pas.get('skipped_unreadable', 0)} обрезанных или нечитаемых ценников", flush=True)   # 0.3.9.3 патч 10: одна строка, без списка
    # 0.3.4: «ценников» = все целиком видимые ценники (как в 0.2.3, но без обрезанных/перекрытых); раньше здесь было только число строк листа групп мониторинга
    print(f'\nГОТОВО: {pas.get("tags", k)} ценников за {time.time()-t0:.0f} с '
          f'(лист «Ценники» — группы мониторинга и «Проверить»: {k}; лист «Другое»: {oth}; обрезанных краем/перекрытых не взято: {nt})'
          f'\nExcel: {pas["excel_copy"] or xl}')
    return pas['excel_copy'] or xl

def sort_sections(a, photos, out, prog, files):
    """Группа мониторинга каждого фото: --section > подпапка с названием группы мониторинга > авто по названию на главном ценнике.
    Фото копируются/связываются в <out>/Группы мониторинга/<группа мониторинга>/, исходники не трогаются."""
    from fabrika.sections import Sections, place
    S = Sections(a.sections_file)
    recs = {}
    for l in open(prog, encoding='utf-8'):
        try: d = json.loads(l)
        except Exception: continue
        recs[d['file']] = d  # последняя запись по файлу
    from fabrika import geom as G
    for d in recs.values(): G.apply(d)  # перекрытые/обрезанные — не в группы, не в «Проверить»
    by_hash = {}; secmap = {}
    for p in files:
        d = recs.get(p)
        if d is None: continue
        if a.section:
            secmap[p] = (a.section, 'указано вручную (--section)', '', []); continue
        rel = os.path.relpath(os.path.dirname(p), photos)
        fs = None
        if rel != '.':
            for part in reversed(rel.split(os.sep)):
                fs = S.folder_section(part)
                if fs: break
        if fs:
            secmap[p] = (fs, f'подпапка «{rel}»', '', [S.classify_name(r.get('name', ''), r.get('pack', '')) for r in d.get('res', [])]); continue
        if d.get('error'):
            secmap[p] = (S.fallback, 'фото не прочитано: ' + d['error'][:80], '', []); continue
        if d.get('dup'):
            secmap[p] = None; continue  # дубль — той же группы мониторинга, что оригинал (ниже)
        info = d.get('info') or {}
        secmap[p] = S.classify_photo(d.get('res', []), info.get('W'), info.get('H'))
        if d.get('hash'): by_hash.setdefault(d['hash'], secmap[p])
    for p, v in list(secmap.items()):
        if v is None:
            o = by_hash.get(recs[p].get('hash'))
            secmap[p] = (o[0], 'дубль другого фото (то же содержимое): ' + o[1], o[2], []) if o else (S.fallback, 'дубль другого фото', '', [])
    placed, nl, nc = place([(p, v[0]) for p, v in secmap.items()], out, a.place)
    cnt = {}
    for v in secmap.values(): cnt[v[0]] = cnt.get(v[0], 0) + 1
    print('\nРазброс по группам мониторинга -> ' + os.path.join(out, 'Группы мониторинга'))
    for s in S.names + [S.off, S.fallback]:
        if cnt.get(s): print(f'  {s}: {cnt[s]} фото')
    print(f'  (жёстких ссылок {nl}, копий {nc}; исходные фото не тронуты)')
    meta = dict(source=S.cfg.get('status', ''), how=S.cfg.get('how', ''), path=S.path, names=S.names, fallback=S.fallback, off=S.off,
                placed={p: os.path.relpath(v, out) for p, v in placed.items()}, mode='группа мониторинга вручную' if a.section else 'авто')
    return secmap, meta

def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m fabrika', description='Фабрика цен (тест): фото ценников -> Excel')
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run', help='распознать папку с фото')
    r.add_argument('--photos', default=None, help='папка с фото ценников (HEIC/JPG/PNG, можно с подпапками)')
    r.add_argument('--url', default=None, help='вместо папки: публичная ссылка на Google Диск / Яндекс Диск (папка, фото или .zip) / общий альбом iCloud')
    r.add_argument('--dest-root', default=None, help='куда качать фото по ссылке (по умолчанию ~/FabrikaNeutral/Фото/<дата_время>)')
    r.add_argument('--max-files', type=int, default=0, help='скачать по ссылке только первые N файлов (для пробы)')
    r.add_argument('--chain', required=True, choices=CHAINS + ('auto',), help='сеть: pyat=Пятёрочка, perek=Перекрёсток, magnit=Магнит, dixy=Дикси, kb=Красное&Белое, auto=определить по фото')
    r.add_argument('--chain-how', default='', help='как задана сеть (для паспорта); «из строки…» — сеть написана Специалистом перед ссылкой, автоопределение не делается')
    r.add_argument('--out', default=None, help='куда сохранить результат (по умолчанию Excel кладётся в ~/Desktop/«Фабрика цен — результаты»/<Сеть_дата_время_источник_N фото>.xlsx, рабочая папка — ~/FabrikaNeutral/Запуски/)')
    r.add_argument('--source-name',default='',help='название исходной папки/альбома для автосетей')
    r.add_argument('--autonet-plan', default=None, help='кэш плана автосортировки; принимается автоматически')
    r.add_argument('--confirm-autonet', default='', help='совместимость со старой очередью; подтверждение не требуется')
    r.add_argument('--workers', type=int, default=0, help='процессов (0 = авто)')
    r.add_argument('--threads', type=int, default=0, help='потоков на процесс (0 = авто)')
    r.add_argument('--photo-timeout', type=float, default=0, help='0.3.2: предел на одно фото, с (0 = 60 или FABRIKA_PHOTO_TIMEOUT); зависшее фото пропускается')
    r.add_argument('--coreml', action='store_true', help='эксперимент: CoreML на Apple Silicon')
    r.add_argument('--limit', type=int, default=0, help='обработать только первые N фото (для пробы)')
    r.add_argument('--prefer', default='orig', choices=('orig', 'jpg'))
    r.add_argument('--section', default=None, choices=SECTION_CHOICES,
                   help='положить все фото в одну группу мониторинга вручную (без авторазброса)')
    r.add_argument('--sections-file', default=None, help='свой файл соответствий товар->группа мониторинга (по умолчанию fabrika/sections.json)')
    r.add_argument('--place', default='copy', choices=('copy', 'link'),
                   help='как класть фото в Группы мониторинга: copy = копия (по умолчанию), link = жёсткая ссылка (не занимает места, но правка файла в Группах мониторинга меняет и оригинал)')
    fl = sub.add_parser('fill', help='вписать цены из готового запуска в КОПИЮ рабочего файла')
    fl.add_argument('--excel', required=True, help='Excel запуска (или папка результата)')
    fl.add_argument('--file', required=True, help='рабочий файл .xlsx (например рабочий файл за неделю)')
    fl.add_argument('--column', help='столбец сети как в шапке файла (по умолчанию — сеть запуска)')
    fl.add_argument('--chain', choices=CHAINS, help='сеть запуска (если программа не определила сама)')
    fl.add_argument('--sheet', help='лист (по умолчанию первый)')
    fl.add_argument('--out', help='куда сохранить копию (по умолчанию рядом с файлом, имя …_заполнено_…)')
    sub.add_parser('selftest', help='проверить, что библиотеки и модели на месте')
    sub.add_parser('gui', help='окно программы (то же, что значок «Фабрика цен»)')
    f = sub.add_parser('fetch', help='только скачать фото по ссылке')
    f.add_argument('--url', required=True); f.add_argument('--dest', default=None); f.add_argument('--max-files', type=int, default=0)
    a = ap.parse_args(argv)
    if a.cmd == 'run': run(a)
    elif a.cmd == 'fill':
        from fabrika.fill import fill
        r = fill(a.excel, os.path.abspath(os.path.expanduser(a.file)), a.column, a.chain, a.out, a.sheet)
        print(r['msg'])
        if r.get('warn'): print(r['warn'])
        if r.get('path'): print('Готово:', r['path'])
        if not r['ok']: raise SystemExit(1)
    elif a.cmd == 'gui':
        try:
            gmain = None
            if os.environ.get('FABRIKA_GUI', '').lower() != 'tk':
                try:
                    import webview  # noqa: F401  (pywebview: окно в стиле экранов v1.0)
                    from fabrika.gui_web import main as gmain
                except ImportError:
                    gmain = None
            if gmain is None:
                from fabrika.gui import main as gmain  # запасное окно (tkinter)
        except Exception as e:
            import subprocess
            subprocess.run(['osascript', '-e', f'display alert "Фабрика цен" message "Окно программы не открылось: {repr(e)[:150]}" as critical'])
            raise
        gmain()
    elif a.cmd == 'fetch':
        from fabrika.download import main as fmain
        fmain(['--url', a.url] + (['--dest', a.dest] if a.dest else []) + ['--max-files', str(a.max_files)])
    else: selftest()

def selftest():
    import numpy, cv2, onnxruntime as ort, openpyxl, PIL, pillow_heif, rapidocr
    try:
        import gdown; print('gdown (Google Диск)', gdown.__version__)
    except ImportError: print('gdown НЕ установлен — ссылки Google Диска не будут работать (Яндекс Диск работает)')
    try:
        import tkinter; print('окно (tkinter/Tk)', tkinter.TkVersion)
    except Exception: print('tkinter НЕ найден — окно программы не откроется')
    try:
        import webview; print('окно (pywebview)', getattr(webview, '__version__', '?'))
    except Exception: print('pywebview не установлен — откроется запасное окно (tkinter)')
    from fabrika.core import MODELS
    print('Python', platform.python_version(), platform.machine(), platform.system(), platform.mac_ver()[0] or '')
    print('numpy', numpy.__version__, '| opencv', cv2.__version__, '| onnxruntime', ort.__version__, '| openpyxl', openpyxl.__version__,
          '| pillow', PIL.__version__, '| pillow-heif', pillow_heif.__version__)
    print('onnxruntime providers:', ort.get_available_providers())
    for m in ('PP-OCRv6_det_small.onnx', 'cyrillic_PP-OCRv5_rec_mobile.onnx'):
        print('модель', m, 'OK' if os.path.exists(os.path.join(MODELS, m)) else 'НЕТ ФАЙЛА!')
    pillow_heif.register_heif_opener()
    print('HEIC:', 'OK' if '.heic' in PIL.Image.registered_extensions() else 'НЕТ поддержки HEIC!')
    from fabrika.sections import Sections
    S = Sections()
    t = [('Капуста белокочанная', 'Овощи'), ('БАНАНЫ ВЕС', 'Фрукты'), ('Шампиньоны 300г', 'Грибы'), ('УКРОП 50Г', 'Зелень'),
         ('ФИЛЕ ГРУДКИ ЦЫПЛЕНКА-БРОЙЛЕРА', 'Птица'), ('ГОРОШЕК ЗЕЛЕНЫЙ КОНСЕРВ.', None)]
    bad = [(n, e, S.classify_name(n)[0]) for n, e in t if S.classify_name(n)[0] != e]
    print('группы мониторинга:', ', '.join(S.names), f'| товаров из шаблонов: {len(S.items)} |', 'разбор OK' if not bad else f'ОШИБКА разбора {bad}')
    from fabrika.batch import parse_lines
    tl = [('Пятёрочка https://disk.yandex.ru/d/a1', 'pyat'), ('пятерочка https://x.ru/2', 'pyat'), ('5ка https://x.ru/3', 'pyat'),
          ('Pyaterochka https://x.ru/4', 'pyat'), ('Dixie https://x.ru/5', 'dixy'), ('ДИКСИ https://x.ru/6', 'dixy'), ('dixy https://x.ru/7', 'dixy'),
          ('Magnit https://x.ru/8', 'magnit'), ('Магнит https://x.ru/9', 'magnit'), ('Перекрёсток https://x.ru/10', 'perek'),
          ('Perekrestok https://x.ru/11', 'perek'), ('Красное&Белое https://x.ru/12', 'kb'), ('КБ https://x.ru/13', 'kb'), ('K&B https://x.ru/14', 'kb'),
          ('Лента https://x.ru/15', None), ('https://x.ru/16', None), ('Магнит Дикси https://x.ru/17', None)]
    got, _ = parse_lines('\n'.join(t for t, _ in tl))
    pbad = [(t, e, g[2]) for (t, e), g in zip(tl, got) if g[2] != e or g[0] != 'ссылка'] + ([('число ссылок', len(tl), len(got))] if len(got) != len(tl) else [])
    print('сеть из строки перед ссылкой:', 'OK' if not pbad else f'ОШИБКА {pbad}')
    from fabrika.batch import budget
    import inspect; from fabrika import guard_pool
    gok = budget(3, 18, 24) == (1, 4) and '.imap(' not in inspect.getsource(run) and hasattr(guard_pool, 'GuardPool')
    print('защита от зависаний (таймаут на фото, перезапуск воркера) и общий бюджет ядер:', 'OK' if gok else 'ОШИБКА')
    from fabrika import __version__
    print('версия', __version__)
    if bad: raise SystemExit('selftest: ошибка групп мониторинга')
    if pbad: raise SystemExit('selftest: ошибка разбора сети в строке')
    print('selftest OK')
