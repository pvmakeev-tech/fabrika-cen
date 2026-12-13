# -*- coding: utf-8 -*-
"""Общие правила цены (0.3.0, правило автора от 02.11.2026):
- если на ценнике две цены (обычная и по карте/акции, или старая и новая) — в итог идёт НАИМЕНЬШАЯ,
  а её ячейка в «Файле для переоценки» и в выгрузке ценников заливается ЖЁЛТЫМ;
- акции на несколько штук («−N% на второй», «1+1», «от N шт») в итог не идут (их цена уже убрана из цены по карте)."""
from openpyxl.styles import PatternFill

YELLOW = PatternFill('solid', fgColor='FFFF00')


def f(v):
    try: return float(v) if v not in (None, '') else None
    except (ValueError, TypeError): return None


def prices(r):
    """все цены на ценнике, действующие на 1 шт (без мультипак-акций)."""
    return [x for x in (f(r.get('price')), f(r.get('card_price')), f(r.get('old'))) if x is not None]


import os as _os, re as _re
P49 = _os.environ.get('TS_P49', '1') != '0'   # патч 49 (09.11.2026), откат TS_P49=0
_ONE_PLUS_ONE = _re.compile(r'(?<!\d)[1IТTI]\s*\+\s*[1IТTI](?!\d)|ПРИ\s*ПО[КН]У[ПН]\w*\s*2|ЕДИНОВРЕМ', _re.I)


def one_plus_one(r):
    """патч 49: Дикси «1+1» — «цена за шт. при покупке 2-х единовременно» (109.99), сверху цена за 1 шт (219.98 = 2 × 109.99).
    -> цена за 1 шт или None."""
    if not P49: return None
    p, od = f(r.get('price')), f(r.get('old'))
    if p is None or od is None or abs(od - 2 * p) > 0.051: return None
    return od if _ONE_PLUS_ONE.search(str(r.get('txt') or '')) else None


def final(r):
    o = one_plus_one(r)
    if o is not None: return o   # патч 49: акция на 2 шт в итог не идёт — цена за 1 шт
    v = [x for x in (f(r.get('price')), f(r.get('card_price'))) if x is not None]
    return min(v) if v else None


def two_prices(r):
    return len({round(x, 2) for x in prices(r)}) >= 2


def two_note(r):
    o = one_plus_one(r)
    if o is not None:
        return 'акция «1+1»: цена за 1 шт %.2f; %.2f — цена за шт. при покупке 2-х, в итог не идёт (правило автора: акция на несколько штук — цена за 1 шт)' % (o, f(r.get('price')))
    v = sorted({round(x, 2) for x in prices(r)})
    cp, od = f(r.get('card_price')), f(r.get('old'))
    if cp is not None and od is not None and od > cp and 'карт' in str(r.get('mech') or '').lower() and len(v) == 2:   # патч 26: «по карте 99.99 / без карты 169.99» (решение автора 04.11)
        return f'на ценнике две цены: по карте {cp:.2f} / без карты {od:.2f} — взята наименьшая (жёлтая заливка по правилу)'
    return 'на ценнике две цены: ' + ' / '.join(f'{x:.2f}' for x in v) + ' — взята наименьшая (жёлтая заливка по правилу)'
