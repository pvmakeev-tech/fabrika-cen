# -*- coding: utf-8 -*-
"""0.3.9.6 патч 34: оформление ячеек (стиль 05) как у автора — листы «Птица» и «Мясо» файла на мониторинг 05.11
(образец файла «Мясо/Курица» 05.11; в нейтральной версии шаблон-образец не поставляется). Ответы автора 04.11 (t599u):
 1. две цены -> «жц <меньшая>» текстом + заливка FFF2CC, обычная цена — в примечание;
 2. «нет <цена>/<вес>г» — ценник есть, товара на полке нет (сейчас только по отметке Специалиста «товара нет на полке»;
    сама программа пустую полку не распознаёт);
 3. фасовка ценника не как у строки -> «<цена>/<вес>г» (цена как на ценнике, без пересчёта и формулы);
 4. пометка бренда «дом» (Домоседка) / «мир» (Мираторг), если бренд товара не бренд строки/подстолбца;
 5. пустая ячейка — без примечания, причина только на листе «Проверить <лист>»;
 6. заливка — только для «жц»; 7. в тексте — запятая, чистое число остаётся числом.
Плюс: у сети несколько подстолбцов (Птица: Магнит C–E, 5 ка F–H, Дикси J–L, Лента N–O) — товар идёт в подстолбец своего бренда.
Старые выгрузки по шаблон_ФРОВ / шаблон_Птица и лист «Фров» файла 05.11 этим модулем не меняются."""
import re
from openpyxl.styles import PatternFill
from fabrika import match as M

FILL = PatternFill('solid', fgColor='FFF2CC')   # правило 1: жёлтый как в образце автора
STYLE_SHEETS = ('птица', 'мясо')                  # листы, где действует оформление автора

# бренд -> как он пишется на ценнике (нижний регистр, после M.norm)
BRANDS = {
    'петелинка': ('петелинк', 'петелино'),
    'домоседка': ('домосед',),
    'мираторг': ('мираторг',),
    'первая свежесть': ('первая свежесть', 'перв свеж'),
    '365 дней': ('365 дн',),
    'тендер': ('тендер',),
}
# правило 4: пометки бренда в ячейке (пока только две, словарь можно дополнять)
MARKS = {'домоседка': 'дом', 'мираторг': 'мир'}
# подстолбцы сети: лист -> начало названия сети -> {номер подстолбца (с 0): бренды}. Товар без бренда или с брендом не из
# списка — в первый подстолбец (как раньше). Разметка по примечаниям образца 05_Наша сеть_Мясо_Курица — предположение, автору подтвердить.
SUBCOLS = {
    'птица': {
        'магнит': {0: ('домоседка',), 2: ('петелинка',)},
        '5ка': {2: ('петелинка',)},
        'дикси': {0: ('первая свежесть', 'тендер'), 2: ('петелинка',)},
        'лента': {0: ('первая свежесть',), 1: ('петелинка',)},
    },
}


def _enabled():
    """Нейтральная версия: оформление «стиль 05» включается в профиле компании (style05=true) или FABRIKA_STYLE05=1. По умолчанию ВЫКЛ."""
    import os
    if os.environ.get('FABRIKA_STYLE05', '').strip() in ('1', 'on', 'yes'): return True
    try:
        from fabrika import company as C
        return bool(C.get().get('style05'))
    except Exception:
        return False


def sheet_style(title):
    if not _enabled(): return None
    k = M.norm(str(title or "")).strip()
    return dict(sheet=k) if any(k.startswith(s) for s in STYLE_SHEETS) else None


def brand_of(text):
    s = ' ' + M.norm(str(text or '')).replace('ё', 'е') + ' '
    for b, keys in BRANDS.items():
        if any(k in s for k in keys): return b
    return None


def _ck(s): return M.norm(str(s or '')).replace(' ', '').replace('ё', 'е')


def sub_map(ys, lab):
    m = SUBCOLS.get((ys or {}).get('sheet', ''), {})
    return next((v for k, v in m.items() if _ck(lab).startswith(_ck(k))), {})


def tag_brand(t): return brand_of(t.get('name')) or brand_of((t.get('_r') or {}).get('txt'))


def route(t, lab, ys, n):
    """номер подстолбца для ценника t (0 — первый)."""
    b = tag_brand(t)
    for k, bs in sub_map(ys, lab).items():
        if b and b in bs and k < n: return k
    return 0


def units(T, lab, col, by_row, pending, ys):
    """(строка, столбец, ценники, «Проверить»-кандидаты, бренды подстолбца) для каждой ячейки, которую надо решить."""
    cols = T.chain_cols[lab]; out = []
    for it in T.rows:
        L = by_row.get(it['row'], []); P = pending.get(it['row'])
        if not ys or len(cols) == 1:
            out.append((it, col if not ys else cols[0], L, P, sub_map(ys, lab).get(0, ()))); continue
        g = {}
        for t in L: g.setdefault(route(t, lab, ys, len(cols)), []).append(t)
        if not g: out.append((it, cols[0], [], P, sub_map(ys, lab).get(0, ())))
        for k in sorted(g): out.append((it, cols[k], g[k], P if k == 0 else None, sub_map(ys, lab).get(k, ())))
    return out


def target_cell(ws, row, col):
    """объединённая ячейка (C7:E7) — пишем в её левую верхнюю."""
    for r in ws.merged_cells.ranges:
        if r.min_row <= row <= r.max_row and r.min_col <= col <= r.max_col: return ws.cell(r.min_row, r.min_col)
    return ws.cell(row, col)


def split_absent(L):
    """правило 2: ценники с отметкой «товара нет на полке» идут в ячейку, только если других нет."""
    pres = [t for t in L if t['edit'].get('status') != 'absent']
    return (pres, False) if pres or not L else (L, True)


def num(x):
    """правило 7: 228.99 -> «228,99», 329.90 -> «329,9», 159.00 -> «159»."""
    s = ('%.2f' % float(x)).rstrip('0').rstrip('.')
    return s.replace('.', ',')


def _f(x):
    try: return None if x in (None, '') else float(str(x).replace(',', '.'))
    except Exception: return None


def shelf_prices(t):
    e = t['edit']; r = t.get('_r') or {}
    p = _f(e.get('price')) if e.get('price') is not None else _f(t.get('price'))
    c = _f(e.get('card')) if e.get('card') is not None else _f(t.get('card'))
    o = _f(e.get('old')) if e.get('old') is not None else _f(t.get('old', r.get('old')))
    return p, c, o


def cell_value(it, t, v, fx, absent, row_brands=()):
    """-> (значение ячейки, обычная цена для примечания или None, заметки)."""
    notes = []
    p, c, o = shelf_prices(t)
    two = bool(t['eff'].get('two'))
    a = M.tag_attrs(t['_r']); g = a.get('grams') if a.get('unit') == 'уп' else None
    shelf = min([x for x in (p, c) if x is not None] or [None]) if (p is not None or c is not None) else None
    wtxt = None
    if g and shelf is not None and g != it.get('grams') and not (it.get('unit') == 'кг' and g == 1000):
        wtxt = '%s/%sг' % (num(shelf), int(g) if float(g).is_integer() else g)   # правило 3
        notes.append('фасовка на ценнике %sг, в строке %s — цена как на ценнике, без пересчёта (правило автора 04.11 №3)' % (
            int(g) if float(g).is_integer() else g, ('%sг' % it['grams']) if it.get('grams') else 'за 1 кг'))
    reg = None
    if two:
        ps = sorted({round(x, 2) for x in (p, c, o) if x is not None})
        reg = ps[-1] if len(ps) >= 2 else None
    b = tag_brand(t); rb = M.norm(it.get('name', ''))
    mark = MARKS.get(b) if b and b not in row_brands and not any(k in ' ' + rb + ' ' for k in BRANDS.get(b, ())) else None
    body = wtxt if wtxt else (None if v is None else num(v))
    if not (two or absent or wtxt or mark):
        return (fx if fx else v), None, notes
    s = ('нет ' if absent else ('жц ' if two else '')) + body + ((' ' + mark) if mark else '')
    if absent: notes.append('ценник есть, товара на полке нет (отметка Специалиста) — «нет» (правило автора 04.11 №2)')
    if mark: notes.append('бренд товара «%s» — пометка «%s» (правило автора 04.11 №4)' % (b, mark))
    if reg is not None: notes.insert(0, 'обычная цена %s; в ячейке меньшая акционная — «жц» (правило автора 04.11 №1)' % num(reg))
    return s, reg, notes
