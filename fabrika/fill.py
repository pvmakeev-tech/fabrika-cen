# -*- coding: utf-8 -*-
"""fill: вписать цены из готового запуска распознавания (Excel запуска («<Сеть>_<дата>_…_N фото.xlsx» в 0.3.0, «ценники.xlsx» в 0.2.x) + progress.jsonl рядом)
в КОПИЮ рабочего файла (например рабочий файл за неделю).
Правила: столбец сети ищется по шапке; строгое совпадение (вид/сорт/страна/фасовка/единица), сомнительное — на лист «Проверить»;
итог за 1 ед.; весовое — за кг; две цены -> наименьшая + жёлтая заливка; у каждой пустой ячейки — примечание с причиной;
уже заполненные ячейки не трогаются; исходный файл не меняется."""
from fabrika import steps as _ST   # патч 46
import os, re, json, time, shutil
import openpyxl
from openpyxl.comments import Comment
from openpyxl.styles import Font, PatternFill, Alignment
from fabrika import match as M
from fabrika import weightrule as WR   # 0.3.6
from fabrika import store as S
from fabrika.rules import YELLOW
from fabrika import style05 as Y5   # 0.3.9.6 патч 34 (в нейтральной версии — опция профиля style05, по умолчанию выкл.)


def _dash_on():
    """Профиль компании: ставить «-» в пустую ячейку (по умолчанию нет)."""
    try:
        from fabrika import company as C
        return bool(C.get().get('dash_empty'))
    except Exception:
        return False


AUTH = 'Фабрика цен'
HDR = PatternFill('solid', fgColor='2F7A14')
KEY2LAB = {'dixy': 'Дикси', 'pyat': '5 ка', 'magnit': 'Магнит', 'perek': 'Перекрёсток', 'kb': 'Красное&Белое'}
# какие сети программа умеет распознавать с фото (профили ценников)
ENGINE = {'дикси': 'dixy', '5ка': 'pyat', 'пятерочка': 'pyat', 'магнит': 'magnit', 'перекресток': 'perek', 'красное': 'kb'}
NOT_YET = {
    'чижик': 'Чижик: профиля ценника в программе нет (обучены Пятёрочка, Перекрёсток, Магнит, Дикси, К&Б). Фото Чижика не тестировались — цены не вписываются.',
    'лента': 'Лента Интернет: это цена с сайта, а не с фото ценника. Сбор цен с сайтов (слайд 15) ещё не сделан.',
    'ашан': 'Ашан Интернет: это цена с сайта, а не с фото ценника. Сбор цен с сайтов (слайд 15) ещё не сделан.',
    'глобус': 'Глобус Интернет: это цена с сайта, а не с фото ценника. Сбор цен с сайтов (слайд 15, Глобус — автоматически) ещё не сделан.',
}


def _k(s): return M.norm(str(s or '')).replace(' ', '').replace('ё', 'е')


def column_status(label):
    k = _k(label)
    for a, v in ENGINE.items():
        if k.startswith(a): return dict(engine=v, ok=True, why='')
    for a, v in NOT_YET.items():
        if k.startswith(a): return dict(engine=None, ok=False, why=v)
    return dict(engine=None, ok=False, why=f'{label}: сеть программе неизвестна')


def _cm(cell, text, w=320, h=110, append=False):
    if append and cell.comment and cell.comment.text and AUTH not in (cell.comment.author or ''):
        text = cell.comment.text.rstrip() + '\n— ' + AUTH + ': ' + text
    c = Comment(text, AUTH); c.width = w; c.height = h; cell.comment = c


def resolve_run(excel):
    """ценники.xlsx или папка запуска -> папка с progress.jsonl (если нет — собираем его из листа «Ценники»)."""
    p = os.path.abspath(os.path.expanduser(excel))
    d = p if os.path.isdir(p) else os.path.dirname(p)
    if os.path.isdir(os.path.join(d, 'Результат_распознавания')): d = os.path.join(d, 'Результат_распознавания')
    if os.path.exists(os.path.join(d, 'progress.jsonl')): return d, 'progress.jsonl'
    from fabrika.passport import find_excel, run_of_excel
    if p.endswith('.xlsx'):
        rd = run_of_excel(p)  # копия из «Фабрика цен — результаты» -> рабочая папка запуска (с правками Специалиста)
        if rd and os.path.exists(os.path.join(rd, 'progress.jsonl')): return rd, 'progress.jsonl'
    x = p if p.endswith('.xlsx') else find_excel(d)
    if not os.path.exists(x): raise SystemExit(f'Не найден Excel распознавания: {x}')
    wbx = openpyxl.load_workbook(x, read_only=True)
    rows = list(wbx['Ценники'].iter_rows(values_only=True))
    if 'Другое' in wbx.sheetnames: rows += list(wbx['Другое'].iter_rows(values_only=True))[1:]
    h = [str(v or '') for v in rows[0]]; ix = {n: i for i, n in enumerate(h)}
    g = lambda row, n: row[ix[n]] if n in ix else None
    frames = {}
    for row in rows[1:]:
        f = g(row, 'Файл')
        if not f: continue
        un = str(g(row, 'Ед. цены') or '')
        r = dict(name=g(row, 'Наименование') or '', price=g(row, 'Цена'), old=g(row, 'Старая цена'), card_price=g(row, 'Цена по карте/акции'),
                 mech=g(row, 'Механика') or '', pack=str(g(row, 'Вес/ед.') or ''), per_kg=g(row, 'Цена за кг'),
                 unit='1 кг' if g(row, 'Цена за кг') not in (None, '') else '', unit100='100' in un,
                 check=bool(g(row, 'Проверить')), flags=[str(g(row, 'Причина') or '')] if g(row, 'Причина') else [], txt=g(row, 'Наименование') or '')
        frames.setdefault(f, []).append(r)
    cache = os.path.join(S.home(), 'из_excel', re.sub(r'\W+', '_', d)[-60:]); os.makedirs(cache, exist_ok=True)
    with open(os.path.join(cache, 'progress.jsonl'), 'w', encoding='utf-8') as fo:
        for f, res in frames.items():
            fo.write(json.dumps(dict(file=os.path.join(os.path.dirname(d), f), hash=f'x{abs(hash(f))}', frame=f, res=res), ensure_ascii=False) + '\n')
    shutil.copy(x, os.path.join(cache, 'ценники.xlsx'))
    return cache, 'лист «Ценники» (без progress.jsonl: страна и «за 1 шт» читаются хуже)'


# 0.3.9.5 патч 33: файл компании с несколькими листами (05.11: «Фров», «Птица», «Мясо») — заполняются все листы с шапкой сетей.
# Распознавание одно, сопоставление — по строкам каждого листа. Файл с одним таким листом заполняется как раньше.
SERVICE_SHEETS = ('Проверить', 'Фото (Фабрика цен)', 'Паспорт', 'Ценники', 'Другое', 'Не взято', 'Группы мониторинга')


def chain_sheets(path):
    """Видимые листы файла, где есть шапка с сетями и строки товаров (служебные листы программы не считаются)."""
    wb = openpyxl.load_workbook(path, read_only=True)
    names = [ws.title for ws in wb.worksheets if ws.sheet_state == 'visible' and not ws.title.startswith(SERVICE_SHEETS)]
    wb.close(); out = []
    for n in names:
        try: T = M.Template('Рабочий файл', path, n)
        except Exception: continue
        if T.chain_cols and T.rows: out.append(n)
    return out


def file_info(path, sheet=None):
    if sheet is None:
        shs = chain_sheets(path)
        if len(shs) > 1:   # патч 33
            per = [file_info(path, n) for n in shs]
            d = dict(per[0]); d.update(sheet=', '.join(shs), items=sum(x['items'] for x in per), fill_sheets=[dict(sheet=x['sheet'], items=x['items'], cols=x['cols']) for x in per])
            return d
    T = M.Template('Рабочий файл', path, sheet)
    if not T.rows:   # патч 29: файл профиля «код + название» — код в A, название в B
        from fabrika.profiles import camel
        T2 = M.Template('Рабочий файл', path, sheet, name_col=2, name_fix=camel)
        if T2.rows: T = T2
    wb = openpyxl.load_workbook(path, read_only=True)
    cols = []
    for lab, cc in T.chain_cols.items():
        st = column_status(lab)
        cols.append(dict(label=lab, col=cc[0], **st))
    return dict(path=path, name=os.path.basename(path), sheet=T.sheet, sheets=wb.sheetnames, hdr=T.hdr, items=len(T.rows), cols=cols)


def _fill_multi(excel, path, sheets, column, chain, out, save):
    """патч 33: листы по очереди в одну копию файла; у каждого листа свои «Проверить <лист>» и «Фото (Фабрика цен) <лист>»."""
    import tempfile
    tmpd = tempfile.mkdtemp(prefix='fabrika_fill_'); cur = path; per = []; skipped = []
    try:
        for i, sh in enumerate(sheets):
            nxt = os.path.join(tmpd, '%d.xlsx' % i)
            r = fill(excel, cur, column, chain, out=nxt, sheet=sh, save=save, aux=' ' + sh, ys=Y5.sheet_style(sh))   # патч 34: «Птица»/«Мясо» — оформление автора
            if not r.get('ok'): skipped.append('лист «%s»: %s' % (sh, r.get('msg', ''))); continue
            per.append(r)
            if save: cur = nxt
        if not per: return dict(ok=False, msg='Ни один лист не заполнен. ' + ' | '.join(skipped))
        f = per[0]; S_ = lambda k: sum(x.get(k, 0) or 0 for x in per)
        msg = '\n'.join('Лист «%s». %s' % (x['sheet'], x['msg']) for x in per) + (('\nНе заполнены: ' + ' | '.join(skipped)) if skipped else '')
        rows_out = [dict(o, sheet=x['sheet']) for x in per for o in x.get('out', [])]
        res = dict(ok=True, dashes=S_('dashes'), formula=S_('formula'), filled=S_('filled'), empty=S_('empty'), two=S_('two'), kept=S_('kept'), check=S_('check'),
                   rows=S_('rows'), col=f['col'], sheet=', '.join(x['sheet'] for x in per), chain=f['chain'], src=f['src'], src_kind=f['src_kind'],
                   warn=f.get('warn', ''), msg=msg, out=rows_out, tags=f.get('tags'), skipped=skipped,
                   sheets=[dict(sheet=x['sheet'], col=x['col'], rows=x['rows'], filled=x['filled'], empty=x['empty'], kept=x['kept'], two=x['two'], check=x['check']) for x in per])
        if not save: return res
        if not out:
            stem = os.path.splitext(os.path.basename(path))[0]
            from fabrika.passport import results_root
            rd = results_root(); os.makedirs(rd, exist_ok=True)
            out = os.path.join(rd, f'{stem}_заполнено_{f["col"].replace(" ", "")}_{time.strftime("%d.%m.%Y_%H%M%S")}.xlsx')
        if os.path.abspath(out) == os.path.abspath(path): return dict(res, ok=False, msg='Нельзя записывать в исходный файл — только в копию')
        shutil.move(cur, out); res['path'] = out
        return res
    finally: shutil.rmtree(tmpd, ignore_errors=True)


def fill(excel, path, column=None, chain=None, out=None, sheet=None, save=True, fmt=None, aux='', ys=None):
    """-> dict(ok, path, filled, empty, two, kept, check, msg, rows)
    fmt (патч 29, профиль «код + название»): dict(name_col, name_fix, two='slash'). None — Наша сеть, как раньше.
    патч 33: Наша сеть, лист не задан, в файле несколько листов с шапкой сетей -> заполняются все (sheets=[…] в ответе)."""
    if sheet is None and not fmt:
        shs = chain_sheets(path)
        if len(shs) > 1: return _fill_multi(excel, path, shs, column, chain, out, save)
    fmt = fmt or {}
    T = M.Template('Рабочий файл', path, sheet, **{k: fmt[k] for k in ('name_col', 'name_fix') if k in fmt})
    run_dir, src_kind = resolve_run(excel)
    ed = S._jload(os.path.join(run_dir, 'проверка.json'), {})
    chain = chain or ed.get('chain') or next((x['chain'] for x in S.list_runs() if os.path.abspath(x['out']) == os.path.abspath(run_dir)), None)
    if not column:
        if not chain: return dict(ok=False, msg='Не понял, какая сеть в запуске — выберите столбец сети')
        column = KEY2LAB.get(chain, chain)
    lab = next((h for h in T.chain_cols if _k(h) == _k(column)), None) or next((h for h in T.chain_cols if _k(h).startswith(_k(column))), None)
    if not lab: return dict(ok=False, msg=f'В файле нет столбца «{column}». Есть: {", ".join(T.chain_cols)}')
    st = column_status(lab)
    if not st['ok']: return dict(ok=False, msg=st['why'] + ' Файл не создан.')
    chain = chain or st['engine']
    warn = ''
    if st['engine'] != chain:
        warn = f'Внимание: запуск распознан как «{KEY2LAB.get(chain, chain)}», а заполняется столбец «{lab}».'
    col = T.chain_cols[lab][0]
    run = S.Run(run_dir, chain, T={'Рабочий файл': T})
    wb = openpyxl.load_workbook(path); ws = wb[T.sheet]
    names = {}
    for it in T.rows: names.setdefault(M.norm(it['name']), []).append(it['row'])
    by_row, pending, doubt = {}, {}, []
    for t in run.tags:
        it = t['m_item']; es = t['edit'].get('status')
        if it and not _ST.strict_ok(t['name'], it['name']):   # патч 46: строка «Фламенко» — только ценник этого сорта; другие томаты не аналог
            doubt.append((t, 'строка «%s» — строгий сорт, ценник «%s» не подходит (не аналог)' % (it['name'], t['name'][:40]), [])); continue
        if t['m_status'] == 'check' and t.get('m_cands'):
            t = dict(t, m_cands=[c for c in t['m_cands'] if c and _ST.strict_ok(t['name'], c['name'])])
        if es == 'absent':
            if ys and it and t['m_status'] in ('auto', 'dict', 'manual') and not t.get('analog'):   # патч 34, правило 2: «нет <цена>»
                for r in names.get(M.norm(it['name']), [it['row']]): by_row.setdefault(r, []).append(t)
            continue
        if it and t['m_status'] in ('auto', 'dict', 'manual') and t.get('analog'):
            # аналог по сорту в файл не ставится — только предложение в «Проверить» (правило автора 02.11.2026)
            rows = names.get(M.norm(it['name']), [it['row']])
            for r in rows: pending.setdefault(r, []).append(t)
            doubt.append((t, 'аналог по сорту («%s» → «%s») — в файл не ставится, только предложение' % (t['name'][:40], it['name']), rows)); continue
        if it and t['m_status'] in ('auto', 'dict', 'manual'):
            rows = names.get(M.norm(it['name']), [it['row']])
            if t['_r'].get('unit100') and es not in ('ok', 'fixed') and t['edit'].get('per_kg') is None:   # патч 20: «за 100 г» — без пересчёта, в «Проверить»
                for r in rows: pending.setdefault(r, []).append(t)
                doubt.append((t, 'цена за 100 г', rows)); continue
            if (t['check'] and es not in ('ok', 'fixed')) or es == 'second':
                for r in rows: pending.setdefault(r, []).append(t)
                doubt.append((t, 'строка найдена, но распознавание сомнительное: ' + ', '.join(t['flags'][:3]), rows)); continue
            for r in rows: by_row.setdefault(r, []).append(t)
            if t.get('cat_doubt') and es not in ('ok', 'fixed'): doubt.append((t, t['cat_doubt'], rows))   # 0.3.6
        elif t['m_status'] == 'check':
            rows = sorted({r for c in t['m_cands'] if c for r in names.get(M.norm(c['name']), [c['row']])})
            for r in rows: pending.setdefault(r, []).append(t)
            doubt.append((t, t['m_why'], rows))
    filled = empty = two = kept = nform = dashes = 0; out_rows = []; yel = set(); conflicts = []
    src = os.path.basename(os.path.dirname(run_dir)) if os.path.basename(run_dir) == 'Результат_распознавания' else os.path.basename(run_dir)
    # гиперссылки на фото: комментарии в Excel не кликабельны -> отдельные столбцы справа и лист «Фото (Фабрика цен)»
    from fabrika import links as LK
    from fabrika.passport import load as _pload
    _pas = _pload(run_dir) or {}
    cloud = _pas.get('source', '') if str(_pas.get('source', '')).startswith('http') else ''
    lc = ws.max_column + 1
    for k, h in ((0, 'Фото (Фабрика цен)'), (1, 'Ценник крупно')):
        c = ws.cell(T.hdr, lc + k, h); c.font = Font(bold=True); ws.column_dimensions[openpyxl.utils.get_column_letter(lc + k)].width = 16
    rowtag = {}

    def tag_links(t):
        ph = LK.photo_target(run_dir, t['path'], cloud=cloud)
        cp = LK.crop_path(run_dir, t['frame'], t['j'])
        if not os.path.exists(cp):
            d = next((x for x in run.recs if x['file'] == t['path']), None)
            if d:
                try: LK.make_crops(run_dir, [d], workers=1)
                except Exception: pass
        return ph, (cp if os.path.exists(cp) else None)
    empties = []   # патч 34: причины пустых ячеек — на лист «Проверить <лист>»
    resolved_units = Y5.units(T, lab, col, by_row, pending, ys)
    if not fmt and ys:   # патч 36: также отсутствующие бренды в уже существующих подстолбцах сети
        missing = []; cols = T.chain_cols[lab]; brands = Y5.sub_map(ys, lab)
        occupied = {Y5.target_cell(ws, it['row'], cc).coordinate for it, cc, *_ in resolved_units}
        for it in T.rows:
            for k in sorted({0} | set(brands)):
                if k >= len(cols): continue
                target = Y5.target_cell(ws, it['row'], cols[k])
                if target.coordinate in occupied: continue
                occupied.add(target.coordinate)
                missing.append((it, cols[k], [], pending.get(it['row']), brands.get(k, ())))
        # Existing price units stay last in per-row service-sheet summaries.
        resolved_units = missing + resolved_units
    for it, ccol, L, PEND, sbr in resolved_units:
        cell = Y5.target_cell(ws, it['row'], ccol) if ys else ws.cell(it['row'], col)
        absent = False
        if ys: L, absent = Y5.split_absent(L)
        tt = (L or PEND or [None])[0]
        if tt:
            ph, cp = tag_links(tt); rowtag[it['row']] = (tt, ph, cp)
            if ph: LK.set_link(ws.cell(it['row'], lc), ph, 'фото ▸')
            if cp: LK.set_link(ws.cell(it['row'], lc + 1), cp, 'ценник ▸')
        unit = {'кг': 'за 1 кг', 'шт': 'за 1 шт', 'уп': f"за упаковку {it['grams']} г"}[it['unit']]
        vals, packed = WR.split_weighed([(t['eff']['value'], t) for t in L if t['eff']['value'] is not None])   # патч 21: весовой — в ячейку
        vals = WR.prefer_exact(vals)   # 0.3.6
        p49_why = None
        if _ST.P49 and vals:   # патч 49 (автор 09.11): общая строка — только ценник с базовым названием без сорта; в строку с фасовкой — без явного сорта («мини», «черный»)
            _sw = [(v, t, _ST.p49_extra(it, t.get('name') or (t.get('_r') or {}).get('name'), M.words)) for v, t in vals]
            _base = [(v, t) for v, t, w in _sw if not w]
            if _base:
                if len(_base) < len(vals): L = [t for _, t in _base] + [t for t in L if all(t is not b for _, b in _base)]
                vals = _base
            else:
                _c = '; '.join('%s %.2f (%s)' % ((t.get('name') or '')[:40], v, t['file']) for v, t, _ in _sw)
                _pb = [t for t in (PEND or []) if not _ST.p49_extra(it, t.get('name'), M.words)]
                if _pb: _c = 'ценник с базовым названием есть, но распознан с сомнением: ' + '; '.join('%s (%s)' % ((t.get('name') or '')[:40], t.get('file', '')) for t in _pb[:3]) + '; сорта: ' + _c
                p49_why = 'пусто: в общую строку идёт ценник с базовым названием без сорта, на фото только сорта/другие названия: ' + _c + ' — проверить, см. лист «Проверить»'
                for v, t, w in _sw if cell.value in (None, '', '-') else ():
                    doubt.append((t, 'строка «%s»: на ценнике сорт/другое название («%s») — ценника с базовым названием нет, проверить (кандидат %.2f)' % (it['name'], ' '.join(w)[:40], v), [it['row']]))
        if _ST.P46 and any(t.get('dup_older') for _, t in vals):   # патч 46 п.3: даты видны — ценник с более ранней датой не берём
            vals = [(v, t) for v, t in vals if not t.get('dup_older')] or vals
        fpb = None
        if not L and not PEND and M.is_first_price_row(it):   # патч 18: «Первая цена» нет — самый дешёвый подходящий
            fpb = M.first_price_fallback(it, [t for t in run.tags if t['edit'].get('status') != 'absent' and not t['_r'].get('unit100')])
            if fpb: L = [fpb[1]]; vals = [fpb]
        if cell.value not in ((None, '', '-') if not fmt else (None, '')):
            kept += 1
            if vals and round(vals[0][0], 2) != round(float(cell.value) if isinstance(cell.value, (int, float)) else -1, 2):
                conflicts.append((it, cell.value, vals))
            out_rows.append(dict(row=it['row'], name=it['name'], unit=it['unit'], value=cell.value, yellow=False, kept=True, comment='уже было заполнено — не трогали'))
            continue
        why = p49_why
        if why: pass
        elif not L:
            if PEND:
                why = 'пусто: похожий ценник есть, но строка не подтверждена — см. лист «Проверить»: ' + '; '.join(sorted({p['name'][:40] for p in PEND}))[:200]
            else:
                why = f'пусто: ценника этого товара нет на фото запуска «{src}»'
        elif not vals:
            why = f'пусто: ценник найден ({L[0]["file"]}), но цена {unit} не прочитана' + (' — на ценнике нет «за 1 кг» / «за 100 г»' if it['unit'] == 'кг' else '')
            if L[0].get('analog'): why = f'аналог: {L[0]["name"]}\n' + why
        elif (_ST.P47 and it['unit'] == 'кг' and _ST.weight_row(it['name']) and len({round(v, 2) for v, _ in vals}) > 1 and len({_ST.same_name_key(t['name']) for _, t in vals}) == len(vals)
              and not any(_ST.packed(t['name']) for _, t in vals)):   # патч 47 (автор): несколько голых весовых с разными названиями в строке «… вес» — берём самый дешёвый
            vals = [min(vals, key=lambda x: x[0])]
        if why is None and L and vals and len({round(v, 2) for v, _ in vals}) > 1:
            same = _ST.P46 and len({_ST.same_name_key(t['name']) for _, t in vals}) == 1
            if same:   # патч 46 п.3 (автор): один товар, два ценника с разной ценой, дата не видна — не заполняем, человек сверяет
                why = 'пусто: ' + _ST.DUP_TXT + ': ' + '; '.join(f'{v:.2f} ({t["file"]})' for v, t in vals) + ' — см. лист «Проверить»'
                doubt.append((vals[0][1], _ST.DUP_TXT + ': ' + ', '.join(f'{v:.2f} ({t["file"]})' for v, t in vals), [it['row']]))
            else:
                why = 'пусто: на разных ценниках разные цены: ' + '; '.join(f'{v:.2f} ({t["file"]})' for v, t in vals) + ' — см. лист «Проверить»'
                doubt.append((vals[0][1], 'разные цены одного товара: ' + ', '.join(f'{v:.2f}' for v, _ in vals), [it['row']]))
        if why and not fmt and not L and not PEND and _ST.P47 and not _dash_on():   # патч 47: «-» по умолчанию не ставим (включается в профиле компании: dash_empty)
            if cell.value == '-': cell.value = None   # «-» от прежнего заполнения этого же файла
            empty += 1
            out_rows.append(dict(row=it['row'], name=it['name'], unit=it['unit'], value=None, yellow=False, kept=False, comment=''))
            continue
        if why and not fmt and not L and not PEND:   # профиль компании dash_empty=true: товара на фото нет -> «-»
            from copy import copy
            cell.value = '-'
            alignment = copy(cell.alignment); alignment.horizontal = 'center'; alignment.vertical = 'center'
            cell.alignment = alignment; cell.comment = None
            empty += 1; dashes += 1
            out_rows.append(dict(row=it['row'], name=it['name'], unit=it['unit'], value='-', yellow=False, kept=False, comment=''))
            continue
        if why and ys:   # патч 34, правило 5: без примечания в ячейке — причина только на «Проверить <лист>»
            empties.append((it, why, ccol)); empty += 1
            out_rows.append(dict(row=it['row'], name=it['name'], unit=it['unit'], value=None, yellow=False, kept=False, comment=why)); continue
        if why:
            if fmt.get('empty_value') is not None:   # патч 31b: профиль «код + название» — «-1» в пустую ячейку сети (для заливки в другую программу, ответ автора 04.11 №5)
                cell.value = fmt['empty_value']; why += '\nв ячейке «-1» — цены нет (правило профиля)'
            _cm(cell, why, 300, 90, append=True); empty += 1
            out_rows.append(dict(row=it['row'], name=it['name'], unit=it['unit'], value=None, yellow=False, kept=False, comment=why)); continue
        v, t = vals[0]
        if _ST.P49 and tt is not None and t is not tt:   # патч 49: ссылки «фото ▸ / ценник ▸» и «Ценник (как распознан)» — на тот ценник, чья цена в ячейке
            ph, cp = tag_links(t); rowtag[it['row']] = (t, ph, cp)
            if ph: LK.set_link(ws.cell(it['row'], lc), ph, 'фото ▸')
            if cp: LK.set_link(ws.cell(it['row'], lc + 1), cp, 'ценник ▸')
        fx = t['eff'].get('formula')
        if fx and fmt.get('formula') is False and t.get('final') is not None:   # профиль «код + название»: фасовку не пересчитываем (правило 29.10), объём — в примечание
            fx = ''; v = float(t['final']); _repack = f"другая фасовка на ценнике ({t['_r'].get('pack') or '—'}) — без пересчёта, цена как на ценнике (правило профиля)"
        else: _repack = ''
        cell.value = fx if fx else v; filled += 1
        y5n = []
        if ys:   # патч 34: «жц …», «нет …», «…/750г», «… мир» — текст с запятой; чистое число остаётся числом
            cell.value, _reg, y5n = Y5.cell_value(it, t, v, fx, absent, sbr)
            if isinstance(cell.value, str) and not cell.value.startswith('='): fx = ''
        if fx: nform += 1
        an = [x for _, x in vals if x.get('analog')]
        note = ([f'аналог: {t["name"]}'] if t.get('analog') else []) + [f'{unit}; фото {t["file"]} (запуск «{src}»)', {'auto': 'совпали вид и сорт; фасовка другая — пересчёт формулой' if fx else 'совпали вид, сорт, фасовка, единица',
                'dict': 'по справочнику соответствий', 'manual': 'строку выбрал Специалист'}.get(t['m_status'], 'правило «Первая цена»' if fpb else t['m_status'])]
        if fx: note.insert(0, 'ФОРМУЛА %s = %.2f ₽: %s; цена на ценнике %s%s' % (fx, v, t['eff'].get('formula_how', ''), t['price'] if t['price'] is not None else '—',
                                ('; по карте/акции %s' % t['card']) if t['card'] is not None else ''))
        if _repack: note.insert(0, _repack)
        if t['edit'].get('status') == 'fixed': note.append('цену исправил Специалист')
        elif t['edit'].get('status') == 'ok': note.append('цену подтвердил Специалист')
        if t['_r'].get('from_name') and t['edit'].get('per_kg') is None: note.append('единица/фасовка взята из названия на ценнике: ' + t['_r']['from_name'])
        if t['multi']: note.append(f'акция «{t["multi"]}» на несколько штук в итог не идёт')
        if (t.get('_r') or {}).get('old_note'): note.append(t['_r']['old_note'])   # патч 24: старая цена — копейки не прочитаны / зачёркнутая
        if fpb: note.insert(0, WR.fp_note(*fpb))
        if packed: note.append('весовой и фасованный одного товара: в ячейке — весовой %.2f ₽ за 1 кг; фасованный дешевле: %s (правило автора)' % (
            v, '; '.join('%.2f ₽ за 1 кг (%s, фото %s)' % (pv, pt.get('pack') or 'фасовка', pt['file']) for pv, pt in packed[:3])))
        if any(x['eff']['two'] for _, x in vals) and fmt.get('two') == 'slash':   # профиль «код + название»: «большая/меньшая», без заливки (правило 29.10)
            _t = next(x for _, x in vals if x['eff']['two']); _ps = sorted({round(float(y), 2) for y in (_t['price'], _t['card'], (_t.get('_r') or {}).get('old')) if y not in (None, '')}, reverse=True)
            if len(_ps) >= 2 and not fx: cell.value = fmt.get('two_sep', '/').join(f'{y:.2f}'.replace('.', ',') for y in _ps[:2])   # патч 31: « / » как в сданном ФРОВ 42
            two += 1; note.append('две цены: в ячейке «большая / меньшая» (правило профиля)')
        elif any(x['eff']['two'] for _, x in vals):
            cell.fill = Y5.FILL if ys else YELLOW; two += 1; yel.add(it['row']); note.append(next(x['eff']['note'] for _, x in vals if x['eff']['two']))
        notes = [x['edit']['note'] for _, x in vals if x['edit'].get('note')]
        if notes: note.append('Заметка: ' + ' | '.join(notes))
        cd = [x['cat_doubt'] for _, x in vals if x.get('cat_doubt') and x['edit'].get('status') not in ('ok', 'fixed')]
        if cd: note.append('ПРОВЕРИТЬ: ' + cd[0])   # 0.3.6
        if y5n: note = y5n + note
        txt = '\n'.join(note); _cm(cell, txt, 320, 120)
        out_rows.append(dict(row=it['row'], name=it['name'], unit=it['unit'], value=(cell.value if ys else v), formula=fx or '', yellow=it['row'] in yel, kept=False, comment=txt))
    # лист «Проверить»
    sn = ('Проверить' + aux)[:31]
    while sn in wb.sheetnames: sn += ' (2)' if sn == 'Проверить' else ''; sn = sn if sn not in wb.sheetnames else sn + '_'
    P = wb.create_sheet(sn)
    head = ['№', 'Ценник (как распознан)', 'Цена', 'Цена по карте', 'Итог за 1 ед.', 'Ед.', 'Фото', 'Почему в «Проверить»', 'Похожие строки файла', 'Что сделать', 'Ценник крупно'] + (['Старая цена (в итог не идёт)'] if _ST.P46 else [])   # патч 46 п.2
    P.append(head)
    for c in P[1]: c.font = Font(bold=True, color='FFFFFF'); c.fill = HDR; c.alignment = Alignment(wrap_text=True, vertical='center')
    rowname = {it['row']: it['name'] for it in T.rows}
    n = 0
    for t, why, rows in doubt:
        n += 1
        P.append([n, t['name'], t['price'], t['card'], t['final'], t['unit'] or '', t['file'], why,
                  '; '.join(f'стр. {r}: {rowname.get(r, "")}' for r in rows[:5]),
                  'Сверьте с фото и впишите цену вручную или подтвердите в программе (экран «Проверить») — выбор запомнится'])
        ph, cp = tag_links(t)
        if ph: LK.set_link(P.cell(P.max_row, 7), ph, t['file'])
        if cp: LK.set_link(P.cell(P.max_row, 11), cp, 'ценник ▸')
        if _ST.P46 and t.get('old') is not None: P.cell(P.max_row, 12, t['old'])
    for it, old, vals in conflicts:
        n += 1
        P.append([n, vals[0][1]['name'], vals[0][1]['price'], vals[0][1]['card'], vals[0][0], '', vals[0][1]['file'],
                  f'ячейка уже была заполнена ({old}), на ценнике {vals[0][0]:.2f} — программа её НЕ меняла', f'стр. {it["row"]}: {it["name"]}', 'Решите сами'])
        ph, cp = tag_links(vals[0][1])
        if ph: LK.set_link(P.cell(P.max_row, 7), ph, vals[0][1]['file'])
        if cp: LK.set_link(P.cell(P.max_row, 11), cp, 'ценник ▸')
    import openpyxl.utils as _U
    for it, why, cc in empties:   # патч 34, правило 5
        n += 1
        P.append([n, '', '', '', '', '', '', why, f'стр. {it["row"]}: {it["name"]} (ячейка {_U.get_column_letter(cc)}{it["row"]}, оставлена пустой)',
                  'Если ценник есть на фото — впишите цену вручную; иначе оставьте ячейку пустой'])
    if n == 0: P.append(['', 'Сомнительных ценников нет', '', '', '', '', '', '', '', ''])
    for i, w in enumerate([5, 48, 9, 11, 11, 8, 22, 60, 50, 50, 14], 1): P.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    for row in P.iter_rows(min_row=2):
        for c in row: c.alignment = Alignment(wrap_text=True, vertical='top')
    P.freeze_panes = 'A2'
    # лист «Фото (Фабрика цен)»: каждая позиция, у которой есть ценник, — ссылка на фото и на кроп
    fn = ('Фото (Фабрика цен)' + aux)[:31]
    if fn in wb.sheetnames: del wb[fn]
    F = wb.create_sheet(fn)
    F.append(['Строка', 'Позиция', 'Значение в файле', 'Что сделала программа', 'Фото', 'Ценник крупно', 'Ценник (как распознан)', 'Примечание'])
    for c in F[1]: c.font = Font(bold=True, color='FFFFFF'); c.fill = HDR; c.alignment = Alignment(wrap_text=True, vertical='center')
    orow = {o['row']: o for o in out_rows}
    for it in T.rows:
        o = orow.get(it['row']); rt = rowtag.get(it['row'])
        if not rt: continue
        t, ph, cp = rt
        what = 'уже было заполнено — не трогали' if o and o.get('kept') else ('вписано' if o and o.get('value') is not None else 'пусто (причина в примечании)')
        F.append([it['row'], it['name'], o.get('value') if o else None, what, '', '', t['name'], (o or {}).get('comment', '')])
        r = F.max_row
        if ph: LK.set_link(F.cell(r, 5), ph, t['file'])
        if cp: LK.set_link(F.cell(r, 6), cp, 'ценник ▸')
        from openpyxl.worksheet.hyperlink import Hyperlink
        c1 = F.cell(r, 1); c1.hyperlink = Hyperlink(ref=c1.coordinate, location=f"'{T.sheet}'!A{it['row']}"); c1.style = 'Hyperlink'  # к позиции в файле
    for i, w in enumerate([8, 44, 12, 26, 24, 14, 44, 70], 1): F.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    for row in F.iter_rows(min_row=2):
        for c in row: c.alignment = Alignment(wrap_text=True, vertical='top')
    F.freeze_panes = 'A2'
    _two_txt = f'две цены «большая / меньшая» {two}' if fmt.get('two') == 'slash' else f'жёлтых (две цены) {two}'   # патч 31: в профиле «код + название» заливки нет
    msg = (f'Столбец «{lab}»: вписано {filled}, пустых с причиной {empty}, уже было заполнено {kept} (не трогали), '
           f'{_two_txt}, по формуле {nform}; на листе «{sn}» — {n}')
    res = dict(ok=True, dashes=dashes, formula=nform, filled=filled, empty=empty, two=two, kept=kept, check=n, rows=len(T.rows), col=lab, sheet=T.sheet, chain=chain,
               src=src, src_kind=src_kind, warn=warn, msg=msg, out=out_rows, tags=len(run.tags))
    if not save: return res
    if not out:
        stem = os.path.splitext(os.path.basename(path))[0]
        from fabrika.passport import results_root
        rd = results_root(); os.makedirs(rd, exist_ok=True)
        if fmt.get('out_dir'): rd = fmt['out_dir']; os.makedirs(rd, exist_ok=True)
        out = os.path.join(rd, f'{stem}_заполнено_{lab.replace(" ", "")}_{time.strftime("%d.%m.%Y_%H%M%S")}.xlsx')
    if os.path.abspath(out) == os.path.abspath(path): return dict(res, ok=False, msg='Нельзя записывать в исходный файл — только в копию')
    for _sn in fmt.get('drop_sheets') or ():   # патч 31b: профиль «код + название» — без «Сложности в работе» (указание автора 04.11)
        if _sn in wb.sheetnames: del wb[_sn]
    wb.save(out); res['path'] = out
    return res
