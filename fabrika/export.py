# -*- coding: utf-8 -*-
"""progress.jsonl -> Excel запуска (имя — как у папки результата).
Лист «Ценники»: по строке на ценник. Сомнительные строки — светло-оранжевая заливка; «Итог за 1 ед.» при двух ценах на ценнике — жёлтая заливка (правило 02.11) + примечание к «Цене».
Пустые ячейки с ценами/названием получают примечание Excel с причиной, почему пусто. Цифры не придумываются.
Лист «Другое»: ценники фото не из наших групп мониторинга (молочка, яйца, бакалея…) — отложены на будущее, не проверяются.
Лист «Фото»: группа мониторинга каждого фото и основание. Лист «Группы мониторинга»: сколько фото и ценников в каждой группы мониторинга и откуда соответствие."""
from fabrika import steps as _ST   # патч 45
import json, os, openpyxl
from fabrika import geom as G
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.comments import Comment

HEAD = ['Кадр', 'Файл', 'Ценник крупно', 'Группа мониторинга', 'Наименование', 'Цена', 'Старая цена', 'Цена по карте/акции', 'Итог за 1 ед.', 'Ед. цены', 'Механика', 'Вес/ед.',
        'Цена за кг', 'Проверить', 'Причина', 'Уверенность', 'Группа мониторинга по названию', 'Основание группы мониторинга', 'Заметка']
WIDTH = (11, 22, 14, 11, 55, 10, 11, 12, 11, 8, 30, 10, 11, 11, 40, 10, 14, 50, 30)
A = 'Фабрика цен'

def _f(v):
    try: return float(v) if v not in (None, '') else None
    except (ValueError, TypeError): return None

from fabrika.rules import final as _final, two_prices, two_note, YELLOW  # две цены -> наименьшая + жёлтая заливка

def _cm(cell, txt, w=260, h=70):
    c = Comment(txt, A); c.width = w; c.height = h; cell.comment = c

def _why_empty(col, r):
    """Причина пустой ячейки — только то, что известно из распознавания."""
    fl = '; '.join(r.get('flags', []))
    if col == 'Наименование': return 'название на ценнике не прочитано' + (f' ({fl})' if fl else '')
    if col == 'Цена': return 'цена не прочитана' + (f': {fl}' if fl else '')
    if col == 'Старая цена':
        if 'акция без второй цены' in fl: return 'похоже на акцию, но вторая (старая) цена не найдена — проверить по фото'
        return 'старой (зачёркнутой) цены рядом с ценой не найдено'
    if col == 'Цена по карте/акции':
        if r.get('multi'): return f'акция «{r["multi"]}» действует не на 1 шт — в итог не идёт (см. «Механика»)'
        return 'признаков акции/цены по карте на ценнике не найдено'
    if col == 'Итог за 1 ед.': return 'цена за 1 шт не прочитана' + (f': {fl}' if fl else '')
    if col == 'Ед. цены': return 'на ценнике не прочитано «за 1 кг» / «за 100 г»; обычно это цена за 1 шт'
    if col == 'Цена за кг':
        if r.get('pack'): return f'фасованный товар ({r["pack"]}) — на ценнике цена за упаковку; за кг не пересчитывается'
        return 'на ценнике нет «цена за 1 кг» / «за 100 г» — товар штучный или единица не прочитана'
    return ''

ST_TXT = {'ok': 'Специалист: верно', 'fixed': 'Специалист: исправлено', 'absent': 'Специалист: товара нет на полке — в файл переоценки не идёт',
          'second': 'Специалист: отправлено на вторую проверку', 'skip': ''}
EDIT_KEYS = (('price', 'price'), ('old', 'old'), ('card', 'card_price'), ('per_kg', 'per_kg'), ('mech', 'mech'), ('pack', 'pack'))


def apply_edit(r, e):
    """Правка Специалиста поверх распознанного ценника -> (новый r, текст для «Заметки»)."""
    if not e: return r, ''
    r = dict(r); was = []
    for ek, rk in EDIT_KEYS:
        if e.get(ek) is not None:
            old = r.get(rk)
            r[rk] = e[ek]
            if ek == 'per_kg' and not r.get('unit'): r['unit'] = '1 кг'
            if str(old or '') != str(e[ek]): was.append(f'{rk}: было «{old or "пусто"}»')
    st = e.get('status')
    if st in ('ok', 'fixed'): r['check'] = False
    if st == 'second': r['check'] = True
    an = f"аналог: {r.get('name', '')} → строка «{(e.get('row') or {}).get('name', '')}»" if e.get('kind') == 'analog' and e.get('row') else ''
    note = '; '.join(x for x in [an, ST_TXT.get(st, ''), ', '.join(was), e.get('note') or ''] if x)
    return r, note


def export(prog, path, secmap=None, meta=None, files=None, passport=None, edits=None):
    """edits: {'<hash[:12]>:<j>': правка из проверка.json} — исправления Специалиста идут прямо в Excel."""
    secmap = secmap or {}; meta = meta or {}; edits = edits or {}
    recs = {}
    for l in open(prog, encoding='utf-8'):
        try: d = json.loads(l)
        except Exception: continue
        recs[d['file']] = d
    for d in recs.values(): G.apply(d)  # перекрытые/обрезанные ценники не берём (лист «Не взято» скрытый)
    order = [p for p in (files or recs) if p in recs]
    # гиперссылки: фото в папке запуска + крупный кроп ценника (Ценники/…jpg рядом с Excel рабочей папки)
    from fabrika import links as L
    out_dir = os.path.dirname(os.path.abspath(path)); placed_abs = {p: os.path.join(out_dir, r) for p, r in (meta.get('placed') or {}).items()}
    cloud = (passport or {}).get('source', '') if str((passport or {}).get('source', '')).startswith('http') else ''
    try: L.make_crops(out_dir, [recs[p] for p in order])
    except Exception as e: print('кропы ценников не созданы:', e)
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Ценники'
    ws.append(HEAD)
    for c in ws[1]: c.font = Font(bold=True)
    wo = wb.create_sheet('Другое')  # не наши группы мониторинга (молочка, яйца, бакалея…): данные сохраняем, не проверяем
    wo.append(HEAD)
    for c in wo[1]: c.font = Font(bold=True)
    fill = PatternFill('solid', fgColor='FCE4D6')  # светло-оранжевый «проверить» (не жёлтый)
    ix = {h: i for i, h in enumerate(HEAD)}
    n_rows = 0; tags_by_sec = {}; nofrov_src = []
    for p in order:
        d = recs[p]; sec = secmap.get(p)
        per = sec[3] if sec and len(sec) > 3 else []
        W = wo if (sec and meta.get('off') and sec[0] == meta['off']) else ws
        for i, r in enumerate(d.get('res', [])):
            j = r.get('j', i)  # исходный номер ценника в кадре (не меняется после фильтра перекрытых)
            e = edits.get(f"{d.get('hash', d['frame'])[:12]}:{j}")
            r, enote = apply_edit(r, e)
            pj = j if len(per) > len(d.get('res', [])) else i
            ts, twhy = per[pj] if pj < len(per) else (None, '')
            psec = sec[0] if sec else ''
            if sec: tags_by_sec[psec] = tags_by_sec.get(psec, 0) + 1
            basis = (sec[1] if sec else '') + (f'; {sec[2]}' if sec and sec[2] else '')
            if twhy and (not sec or twhy not in basis): basis = (basis + '; ' if basis else '') + f'этот ценник: {twhy}'
            row = [d['frame'], os.path.basename(d['file']), '', psec, r.get('name', ''), _f(r.get('price')), _f(r.get('old')),
                   _f(r.get('card_price')), _final(r), r.get('unit', ''), r.get('mech', ''), r.get('pack', ''), _f(r.get('per_kg')),
                   'ПРОВЕРИТЬ' if r.get('check') else '', '; '.join(r.get('flags', [])), r.get('conf'),
                   ts or 'не определена', basis, enote]
            if W is wo and _ST.P45 and not (e and e.get('status') in ('absent', 'second')):   # патч 45: «Другое» сомнительным не считается
                row[ix['Проверить']] = ''
            if W is ws and _ST.P45 and not (e and e.get('status') == 'absent'): nofrov_src.append((d, j, r, psec))
            if e and e.get('status') == 'absent': row[ix['Проверить']] = 'НЕТ НА ПОЛКЕ'
            elif e and e.get('status') == 'second': row[ix['Проверить']] = 'ВТОРАЯ ПРОВЕРКА'
            W.append(row); n = W.max_row; n_rows += W is ws
            L.set_link(W.cell(n, 2), L.photo_target(out_dir, p, placed_abs, cloud), row[1])
            cp = L.crop_path(out_dir, d['frame'], j)
            if os.path.exists(cp): L.set_link(W.cell(n, 3), cp, f'ценник {j + 1} ▸')
            if row[ix['Проверить']] and W is ws:
                for c in W[n]: c.fill = fill
            if row[ix['Проверить']] or row[ix['Причина']]:
                if row[ix['Цена']] is not None:
                    _cm(W.cell(n, ix['Цена'] + 1), f"{row[ix['Причина']] or 'проверить'}\nфайл: {row[1]}, кадр {row[0]}\nуверенность: {row[ix['Уверенность']]}", 300, 110)
            if two_prices(r) and row[ix['Итог за 1 ед.']] is not None:
                c = W.cell(n, ix['Итог за 1 ед.'] + 1); c.fill = YELLOW
                _cm(c, two_note(r) + (f"\nакция «{r['multi']}» на несколько штук в итог не идёт" if r.get('multi') else '') + (f"\n{r['old_note']}" if r.get('old_note') else ''), 300, 90)
            elif r.get('multi') and row[ix['Итог за 1 ед.']] is not None:
                _cm(W.cell(n, ix['Итог за 1 ед.'] + 1), f"акция «{r['multi']}» в итог не идёт: итог = цена за 1 шт. Механика — в колонке «Механика»", 280, 80)
            for col in ('Наименование', 'Цена', 'Старая цена', 'Цена по карте/акции', 'Итог за 1 ед.', 'Ед. цены', 'Цена за кг'):
                v = row[ix[col]]
                if v in (None, ''): _cm(W.cell(n, ix[col] + 1), 'пусто: ' + _why_empty(col, r))
            if r.get('unit') and row[ix['Цена за кг']] is not None:
                _cm(W.cell(n, ix['Цена за кг'] + 1), 'цена за 1 кг вписана Специалистом (на ценнике цена за 100 г)' if r.get('unit100')
                    else 'на ценнике цена за 1 кг (весовой товар)')
    for S_ in (ws, wo):
        for i, w in enumerate(WIDTH): S_.column_dimensions[openpyxl.utils.get_column_letter(i + 1)].width = w
        S_.freeze_panes = 'A2'; S_.auto_filter.ref = S_.dimensions

    # --- Фото ---
    wf = wb.create_sheet('Фото')
    wf.append(['Кадр', 'Файл', 'Группа мониторинга', 'Основание', 'Примечание', 'Ценников', 'Положено в', 'Исходный путь'])
    for c in wf[1]: c.font = Font(bold=True)
    placed = meta.get('placed', {})
    for p in order:
        d = recs[p]; sec = secmap.get(p)
        wf.append([d['frame'], os.path.basename(p), sec[0] if sec else '', sec[1] if sec else 'группы мониторинга не считались',
                   (sec[2] if sec else '') + (' ДУБЛЬ' if d.get('dup') else '') + (f" ОШИБКА: {d['error']}" if d.get('error') else ''),
                   len(d.get('res', [])), placed.get(p, ''), p])
        L.set_link(wf.cell(wf.max_row, 2), L.photo_target(out_dir, p, placed_abs, cloud), os.path.basename(p))
        if sec and sec[0] == meta.get('fallback'):
            for c in wf[wf.max_row]: c.fill = fill
        elif sec and sec[0] == meta.get('off'):
            for c in wf[wf.max_row]: c.fill = PatternFill('solid', fgColor='EDEDED')
    for col, w in zip('ABCDEFGH', (11, 22, 11, 70, 40, 9, 40, 60)): wf.column_dimensions[col].width = w
    wf.freeze_panes = 'A2'; wf.auto_filter.ref = wf.dimensions

    # --- Группы мониторинга ---
    wsx = wb.create_sheet('Группы мониторинга')
    wsx.append(['Группа мониторинга', 'Фото', 'Ценников', 'Папка'])
    for c in wsx[1]: c.font = Font(bold=True)
    cnt = {}
    for p in order:
        if secmap.get(p): cnt[secmap[p][0]] = cnt.get(secmap[p][0], 0) + 1
    names = list(meta.get('names', [])) + ([meta['off']] if meta.get('off') else []) + ([meta['fallback']] if meta.get('fallback') else [])
    for s in names + [s for s in cnt if s not in names]:
        wsx.append([s, cnt.get(s, 0), tags_by_sec.get(s, 0), (s if s == meta.get('off') else f'Группы мониторинга/{s}') if cnt.get(s) else '—'])
    wsx.append(['Итого', sum(cnt.values()), sum(tags_by_sec.values()), ''])
    for c in wsx[wsx.max_row]: c.font = Font(bold=True)
    wsx.append([]); wsx.append(['Режим', meta.get('mode', '')])
    wsx.append(['Соответствие товар -> группа мониторинга', meta.get('source', '')])
    wsx.append(['Как выбирается группа мониторинга', meta.get('how', '')])
    wsx.append(['Файл соответствий', meta.get('path', '')])
    for row in wsx.iter_rows(min_row=wsx.max_row - 3):
        for c in row: c.alignment = Alignment(wrap_text=True, vertical='top')
    for col, w in zip('ABCD', (28, 90, 10, 20)): wsx.column_dimensions[col].width = w
    # --- Не взято (СКРЫТЫЙ служебный лист): ценники видны не целиком — в итог и в «Проверить» не идут ---
    wn = wb.create_sheet('Не взято'); wn.sheet_state = 'hidden'
    wn.append(['Кадр', 'Файл', 'Ценник крупно', 'Почему не взят', 'Что прочитано (не используется)', 'Цена (не используется)'])
    for c in wn[1]: c.font = Font(bold=True)
    nx = {}
    for p in order:
        d = recs[p]
        for x in d.get('excluded', []):
            nx[x['why']] = nx.get(x['why'], 0) + 1
            wn.append([d['frame'], os.path.basename(p), '', x['why'], x.get('name', ''), x.get('price', '')])
            ph = L.photo_target(out_dir, p, placed_abs, cloud)
            if ph: L.set_link(wn.cell(wn.max_row, 2), ph, os.path.basename(p))
            cp = L.crop_path(out_dir, d['frame'], x['j0'])
            if os.path.exists(cp): L.set_link(wn.cell(wn.max_row, 3), cp, f"ценник {x['j0'] + 1} ▸")
    for col, w in zip('ABCDEF', (8, 26, 14, 48, 50, 12)): wn.column_dimensions[col].width = w
    n_nofrov = n_skip = None
    if _ST.P45:   # патч 45: шаг 2 «Сопоставление с ФРОВ» — отдельный лист; пропущенные ценники — вырезки и причины
        try: n_nofrov = _nofrov_sheet(wb, nofrov_src, (passport or {}).get('chain', ''), out_dir, p_target=lambda p_: L.photo_target(out_dir, p_, placed_abs, cloud))
        except Exception as e_: print('лист «Нет строки ФРОВ» не создан:', e_)
        try: n_skip = _skip_sheet(wb, [recs[p] for p in order], out_dir, p_target=lambda p_: L.photo_target(out_dir, p_, placed_abs, cloud))
        except Exception as e_: print('лист «Пропущено» не создан:', e_)
    if passport is not None and n_nofrov is not None: passport['frov_missing'] = n_nofrov   # патч 45: и в паспорт.json
    if passport:
        passport = dict(passport, not_taken=sum(nx.values()), not_taken_by=nx)
        from fabrika.passport import sheet
        sheet(wb, passport, meta.get('names', []))
    wb.save(path)
    return n_rows


# ---------------- патч 45 ----------------
NOFROV_SHEET = 'Нет строки ФРОВ'
SKIP_SHEET = 'Пропущено'


def _nofrov_sheet(wb, src, chain, out_dir, p_target=None):
    """Шаг 2: ценник прочитан, но точной строки шаблона ФРОВ нет — выбрать аналог. Цена при этом НЕ сомнительная."""
    from fabrika import links as L, match as M
    T = M.templates()
    w = wb.create_sheet(NOFROV_SHEET)
    w.append(['Кадр', 'Файл', 'Ценник крупно', 'Группа мониторинга', 'Наименование', 'Итог за 1 ед.', 'Статус', 'Почему', 'Похожие строки ФРОВ'])
    for c in w[1]: c.font = Font(bold=True)
    n = 0
    for d, j, r, sec in src:
        try: st, why, cands = _ST.step2_for_row(r, chain, T)
        except Exception: continue
        if st not in ('нет строки', 'слиты'): continue
        if st == 'слиты': continue   # слитые ценники — это ошибка чтения (шаг 1), они в «Проверить»
        n += 1
        w.append([d['frame'], os.path.basename(d['file']), '', sec, r.get('name', ''), _final(r), _ST.NOFROV, why,
                  '; '.join((c_.get('name') or '') for c_ in (cands or [])[:5])])
        if p_target:
            ph = p_target(d['file'])
            if ph: L.set_link(w.cell(w.max_row, 2), ph, os.path.basename(d['file']))
        cp = L.crop_path(out_dir, d['frame'], j)
        if os.path.exists(cp): L.set_link(w.cell(w.max_row, 3), cp, f'ценник {j + 1} ▸')
    for col, wd in zip('ABCDEFGHI', (8, 24, 13, 16, 44, 11, 30, 60, 70)): w.column_dimensions[col].width = wd
    w.freeze_panes = 'A2'; w.auto_filter.ref = w.dimensions
    return n


def _skip_sheet(wb, recs, out_dir, p_target=None):
    """Пропущенные (обрезанные/нечитаемые) ценники: правило пропуска не менялось — только вырезка и причина для разбора.
    Цену по видимым цифрам не пишем."""
    from fabrika import links as L
    rows = L.skip_crops(out_dir, recs)
    w = wb.create_sheet(SKIP_SHEET)
    w.append(['Кадр', 'Файл', 'Вырезка', 'Причина пропуска', 'Что прочитано в названии (не используется)'])
    for c in w[1]: c.font = Font(bold=True)
    for d, k, e, cp in rows:
        w.append([d['frame'], os.path.basename(d['file']), '', e.get('why', ''), e.get('name', '')])
        if p_target:
            ph = p_target(d['file'])
            if ph: L.set_link(w.cell(w.max_row, 2), ph, os.path.basename(d['file']))
        if cp and os.path.exists(cp): L.set_link(w.cell(w.max_row, 3), cp, f'пропуск {k + 1} ▸')
    for col, wd in zip('ABCDE', (8, 24, 13, 60, 50)): w.column_dimensions[col].width = wd
    w.freeze_panes = 'A2'
    return len(rows)
