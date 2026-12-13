# -*- coding: utf-8 -*-
"""Паспорт запуска: понятное имя результата («Пятёрочка_02.11.2026_01-35_альбом iCloud 0639oaF_186 фото»),
рабочая папка ~/FabrikaNeutral/Запуски/<имя>/, копия Excel — в ~/Desktop/«Фабрика цен — результаты» (как горячая правка 0.2.3), лист «Паспорт запуска» в Excel и паспорт.json для «Истории запусков»."""
_P45 = __import__('os').environ.get('TS_P45', '1') != '0'   # патч 45
import os, re, json, time
from fabrika import __version__
from fabrika import geom as G

TITLES = {'pyat': 'Пятёрочка', 'perek': 'Перекрёсток', 'magnit': 'Магнит', 'dixy': 'Дикси', 'kb': 'Красное&Белое'}
OFF = 'Другое'
CHECK = 'Проверить'


def home():
    return os.environ.get('FABRIKA_HOME') or os.path.join(os.path.expanduser('~'), 'Фабрика_цен')


RESULTS_NAME = 'FabrikaNeutral — результаты'


def results_root():
    """Единая папка результатов на рабочем столе: Excel запусков, заполненные копии файла Специалиста, общие отчёты пакетов.
    Установщик эту папку не трогает."""
    return os.environ.get('FABRIKA_RESULTS') or os.path.join(os.path.expanduser('~'), 'Desktop', RESULTS_NAME)


def runs_root():
    """Рабочие папки запусков (progress.jsonl, паспорт.json, фото по группам мониторинга, проверка.json)."""
    return os.path.join(home(), 'Запуски')


def unique_path(d, fname):
    p = os.path.join(d, fname); base, ext = os.path.splitext(fname); k = 2
    while os.path.exists(p): p = os.path.join(d, f'{base}_{k}{ext}'); k += 1
    return p


def publish(xl, pas=None):
    """Копия Excel запуска в «Фабрика цен — результаты». Для того же запуска (повтор/правки) — перезаписываем ту же копию."""
    import shutil
    root = results_root(); os.makedirs(root, exist_ok=True)
    dst = (pas or {}).get('excel_copy') or ''
    if not dst or os.path.dirname(dst) != root:
        dst = os.path.join(root, os.path.basename(xl))
        if os.path.exists(dst): dst = unique_path(root, os.path.basename(xl))
    tmp = dst + '.tmp.xlsx'; shutil.copy2(xl, tmp); os.replace(tmp, dst)
    return dst


def _read(p):
    try: return open(p, encoding='utf-8').read().strip()
    except Exception: return ''


def link_of(photos): return _read(os.path.join(photos, 'ссылка.txt'))
def album_of(photos): return _read(os.path.join(photos, 'альбом.txt'))


def source_short(photos):
    url = link_of(photos); alb = album_of(photos)
    if url:
        if 'icloud.com' in url:
            m = re.search(r'(?:/album/|#)([A-Za-z0-9_-]{6,})', url)
            return f'альбом iCloud «{alb[:30]}»' if alb else 'альбом iCloud ' + (m.group(1)[:7] if m else '')
        m = re.search(r'disk\.yandex\.\w+/[di]/([\w-]{4,})', url)
        if m: return 'Яндекс Диск ' + m.group(1)[:6]
        m = re.search(r'(?:folders/|/d/|id=)([\w-]{6,})', url)
        if 'google' in url and m: return 'Google Диск ' + m.group(1)[:6]
        return 'ссылка ' + re.sub(r'^https?://(www\.)?', '', url).split('/')[0]
    return f'папка «{os.path.basename(photos.rstrip(os.sep))[:30]}»'


def _safe(s):
    s = re.sub(r'[\\/:*?"<>|\n\r\t]+', ' ', s).strip()
    return re.sub(r'\s+', ' ', s)


def result_dir(photos, chain, n_photos, when=None, n_videos=0):
    """Папка результата. Для той же папки фото и той же сети — та же папка (продолжение после сбоя)."""
    mark = os.path.join(photos, '.фабрика_результат.json')
    try: m = json.load(open(mark, encoding='utf-8'))
    except Exception: m = {}
    if m.get(chain) and os.path.isdir(m[chain]): return m[chain]
    t = time.localtime(when or time.time())
    name = _safe(f'{TITLES.get(chain, chain)}_{time.strftime("%d.%m.%Y_%H-%M", t)}_{source_short(photos)}_' + (f'{n_photos} фото и {n_videos} видео' if n_photos and n_videos else f'{n_videos} видео' if n_videos else f'{n_photos} фото'))   # патч 27_video
    root = runs_root(); os.makedirs(root, exist_ok=True)
    d = os.path.join(root, name); k = 2
    while os.path.exists(d): d = os.path.join(root, f'{name}_{k}'); k += 1
    m[chain] = d
    try: json.dump(m, open(mark, 'w', encoding='utf-8'), ensure_ascii=False)
    except OSError: pass
    return d


def make(a, photos, out, files, secmap, prog, t_start):
    recs = {}
    for l in open(prog, encoding='utf-8'):
        try: d = json.loads(l); recs[d['file']] = G.apply(d)
        except Exception: pass
    R = [recs[p] for p in files if p in recs]
    nx = {}
    for d in R:
        for x in d.get('excluded', []): nx[x['why']] = nx.get(x['why'], 0) + 1
    tags = sum(len(d.get('res', [])) for d in R)
    groups = {}
    for p in files:
        v = secmap.get(p)
        if not v: continue
        g = groups.setdefault(v[0], dict(photos=0, tags=0)); g['photos'] += 1; g['tags'] += len(recs.get(p, {}).get('res', []))
    name = os.path.basename(out.rstrip(os.sep))
    if name == 'Результат_распознавания': name = os.path.basename(os.path.dirname(out)) or name
    url = link_of(photos)
    return dict(
        name=name, excel=name + '.xlsx', version=__version__, chain=a.chain, chain_t=TITLES.get(a.chain, a.chain),
        chain_how=getattr(a, 'chain_how', '') or 'выбрана вручную', chain_warn=getattr(a, 'chain_warn', ''),
        started=time.strftime('%d.%m.%Y %H:%M', time.localtime(t_start)), finished='', seconds=0,
        source=url or photos, source_kind='ссылка' if url else 'папка на Маке', source_short=source_short(photos),
        album=album_of(photos), photos_dir=photos, out=out,
        photos=len(files), dups=sum(1 for d in R if d.get('dup')), errors=sum(1 for d in R if d.get('error')),
        tags=tags, tags_check=sum(1 for p in files if p in recs for r in recs[p].get('res', []) if r.get('check')
                                  and not (_P45 and (secmap.get(p) or ('',))[0] == 'Другое')),   # патч 45: «Другое» сомнительным не считается
        not_taken=sum(nx.values()), not_taken_by=nx,
        skipped_unreadable=sum(G.skipped(d) for d in R),   # 0.3.9.3 патч 10: одна строка в сводке, без списка
        groups=groups, mode='вручную: ' + a.section if getattr(a, 't_section', None) or a.section else 'авто',
        t0=t_start)


def save(out, pas, k):
    pas = dict(pas); pas['finished'] = time.strftime('%d.%m.%Y %H:%M'); pas['seconds'] = round(time.time() - pas.pop('t0', time.time()))
    pas['rows'] = k
    json.dump(pas, open(os.path.join(out, 'паспорт.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return pas


def load(out):
    try: return json.load(open(os.path.join(out, 'паспорт.json'), encoding='utf-8'))
    except Exception: return None


def run_of_excel(x):
    """Excel из «Фабрика цен — результаты» -> рабочая папка его запуска (по паспортам). None — не наш файл."""
    import glob
    x = os.path.abspath(x); b = os.path.basename(x)
    for pj in glob.glob(os.path.join(runs_root(), '*', 'паспорт.json')):
        try: p = json.load(open(pj, encoding='utf-8'))
        except Exception: continue
        if os.path.abspath(p.get('excel_copy') or '') == x or p.get('excel') == b:
            return os.path.dirname(pj)
    return None


def find_excel(out):
    """Excel запуска: из паспорта, иначе старое имя ценники.xlsx (версии 0.2.x)."""
    p = load(out)
    if p and os.path.exists(os.path.join(out, p.get('excel', ''))): return os.path.join(out, p['excel'])
    return os.path.join(out, 'ценники.xlsx')


def sheet(wb, pas, names):
    """Лист «Паспорт запуска» — первым."""
    from openpyxl.styles import Font, PatternFill, Alignment
    ws = wb.create_sheet('Паспорт запуска', 0)
    G = PatternFill('solid', fgColor='2F7A14'); W = Font(bold=True, color='FFFFFF'); B = Font(bold=True)
    ws.append(['Паспорт запуска', '']); ws['A1'].font = Font(bold=True, size=14)
    rows = [
        ('Сеть', pas['chain_t'] + f" ({pas['chain_how']})"),
        ('Внимание', pas.get('chain_warn') or ''),
        ('Дата и время запуска', pas['started']),
        ('Источник', pas['source_kind'] + ': ' + pas['source']),
        ('Альбом iCloud', pas['album'] or ('iCloud не отдал название альбома' if 'icloud' in pas['source'] else '—')),
        ('Папка с фото', pas['photos_dir']),
        ('Папка результата', pas['out']),
        ('Фото', f"{pas['photos']} (дублей {pas['dups']}, не прочитано {pas['errors']})"),
        ('Ценников найдено', f"{pas['tags']} (из них с пометкой «проверить» {pas['tags_check']})"),
        ('Не взято: перекрыт/обрезан', f"{pas.get('not_taken', 0)} — ценник виден не целиком (наложен на другой или обрезан краем кадра); "
                                        "в итог и в «Проверить» не идут, список — на скрытом листе «Не взято»"
                                        + (' (' + ', '.join(f'{k} — {v}' for k, v in pas.get('not_taken_by', {}).items()) + ')' if pas.get('not_taken_by') else '')),
        ('Нет строки ФРОВ (выбрать аналог)', (f"{pas['frov_missing']} — цена прочитана, точной строки шаблона нет; список — лист «Нет строки ФРОВ»"
                                               if pas.get('frov_missing') is not None else '')),   # патч 45: шаг 2, отдельно от «проверить»
        ('Пропущено', f"{pas.get('skipped_unreadable', 0)} обрезанных или нечитаемых ценников" + ('; вырезки и причины — лист «Пропущено», папка «Пропущено»' if _P45 and pas.get('skipped_unreadable') else '')),   # 0.3.9.3 патч 10
        ('Группы мониторинга', pas['mode']),
        ('Версия программы', 'Фабрика цен ' + pas['version']),
    ]
    for k, v in rows:
        if k == 'Внимание' and not v: continue
        ws.append([k, v]); ws.cell(ws.max_row, 1).font = B
        if k == 'Внимание': ws.cell(ws.max_row, 2).font = Font(bold=True, color='C00000')
    ws.append([])
    ws.append(['Группа мониторинга', 'Фото', 'Ценников', 'Что это'])
    for c in ws[ws.max_row]: c.font = W; c.fill = G
    expl = {OFF: 'не из групп мониторинга визита (молочка, яйца, бакалея, напитки…) — это не ошибка, цены не нужны',
            CHECK: 'спорные: ценник не найден / название не прочитано / неясно — посмотреть глазами'}
    G2 = pas['groups']
    for n in list(names) + [OFF, CHECK] + [x for x in G2 if x not in names and x not in (OFF, CHECK)]:
        g = G2.get(n, dict(photos=0, tags=0))
        if n in (OFF, CHECK) or g['photos'] or n in names:
            ws.append([n, g['photos'], g['tags'], expl.get(n, 'группа мониторинга визита')])
            if n == OFF: ws.cell(ws.max_row, 1).fill = PatternFill('solid', fgColor='EDEDED')
            if n == CHECK: ws.cell(ws.max_row, 1).fill = PatternFill('solid', fgColor='FCE4D6')
    ws.append(['Итого', sum(g['photos'] for g in G2.values()), sum(g['tags'] for g in G2.values()), ''])
    ws.cell(ws.max_row, 1).font = B
    ws.column_dimensions['A'].width = 30; ws.column_dimensions['B'].width = 70; ws.column_dimensions['C'].width = 11; ws.column_dimensions['D'].width = 70
    for row in ws.iter_rows():
        for c in row: c.alignment = Alignment(wrap_text=True, vertical='top')
    wb.active = 0
    return ws
