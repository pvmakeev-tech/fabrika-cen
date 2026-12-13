# -*- coding: utf-8 -*-
"""Пересчёт цены по ФОРМУЛЕ В ЯЧЕЙКЕ — правило автора по образцу заполненного шаблона.

Цена на ценнике/сайте ÷ фасовка × вес строки. В ячейку пишется ФОРМУЛА как есть (например =159.99/0.4*0.3), не число.
Применяется ТОЛЬКО к позициям, у которых в образце стояла формула (сопоставление по НАЗВАНИЮ позиции, не по номеру строки).
Все остальные несовпадения фасовки — пусто с причиной + «Проверить».
Файл одинаковый в fabrika/ и fabrika_sites/ (self-test сверяет)."""
import re

# kind:
#   wt     — позиция = упаковка T г; на ценнике другая фасовка P г: =цена/P*T (стиль: kg «/0.4*0.3», g «/75*30», ratio «/2» или «*0.7»)
#   perkg  — позиция весовая (за кг); на ценнике упаковка P г: =цена/P(кг)
#   kg2pc  — позиция за 1 шт; на ценнике цена за кг: =цена_за_кг*вес_шт (средний вес из образца)
#   packpc — позиция за 1 шт; на ценнике упаковка N шт: =цена/N
#   pc2n   — позиция N шт; на ценнике цена за 1 шт: =цена*N
RULES = {
    # Built-in rules are intentionally empty in the public edition. Example (key = lower-case template row name):
    # 'mushrooms 300g': dict(kind='wt', T=300, style='kg', ex='=159.99/0.4*0.3'),
}
SAMPLE = 'built-in example rule'


def key(name):
    return re.sub(r'\s+', ' ', str(name or '').lower().replace('ё', 'е')).strip()


# 0.4.0: правила пересчёта из профиля компании (зелень/грибы/авокадо и т.п.), ставятся на время одного заполнения
EXTRA = {}


def rule(name):
    k = key(name)
    return RULES.get(k) or EXTRA.get(k)


def num(v):
    s = ('%.2f' % float(v)).rstrip('0').rstrip('.')
    return s


def _g(x):  # 400 -> 0.4 ; 1000 -> 1
    return num(x / 1000.0)


def make(name, price=None, per_kg=None, unit=None, grams=None, pcs=None):
    """Формула для позиции name по признакам ценника/товара сайта.
    unit: 'кг' (цена за кг) | 'уп' (упаковка grams г) | 'шт' (за штуку / упаковка pcs шт).
    price — итог за упаковку/штуку (меньшая из двух цен); per_kg — цена за кг.
    -> dict(formula, value, how) или None (правило не применяется или совпало без пересчёта)."""
    R = rule(name)
    if not R: return None
    k = R['kind']; f = None; how = ''
    if k == 'wt':
        T = R['T']
        if unit != 'уп' or not grams or price is None or abs(grams - T) < 0.5: return None
        if not (T / 10.0 <= grams <= T * 10): return None
        P = grams
        if R['style'] == 'kg': f = '=%s/%s*%s' % (num(price), _g(P), _g(T))
        elif R['style'] == 'g': f = '=%s/%s*%s' % (num(price), num(P), num(T))
        else:
            q = P / float(T)
            m_ = T / float(P)
            if abs(q - round(q)) < 1e-9 and q > 1: f = '=%s/%s' % (num(price), num(q))
            elif abs(m_ * 100 - round(m_ * 100)) < 1e-9: f = '=%s*%s' % (num(price), num(m_))
            else: f = '=%s/%s*%s' % (num(price), num(P), num(T))   # 0.4.1: 70/75 = 0.9333… — без округления множителя
        how = 'на ценнике упаковка %s г, позиция %s г' % (num(P), num(T))
    elif k == 'perkg':
        if unit != 'уп' or not grams or price is None or not (50 <= grams <= 5000) or abs(grams - 1000) < 0.5: return None
        f = '=%s/%s' % (num(price), _g(grams)); how = 'на ценнике упаковка %s г, позиция за 1 кг' % num(grams)
    elif k == 'kg2pc':
        if unit != 'кг' or per_kg is None: return None
        f = '=%s*%s' % (num(per_kg), num(R['w'])); how = 'на ценнике цена за 1 кг, позиция за 1 шт (средний вес %s кг, как в образце)' % num(R['w'])
    elif k == 'packpc':
        if not pcs or pcs < 2 or pcs > 12 or price is None: return None
        f = '=%s/%s' % (num(price), int(pcs)); how = 'на ценнике упаковка %d шт, позиция за 1 шт' % pcs
    elif k == 'pc2n':
        if unit != 'шт' or (pcs or 1) != 1 or price is None: return None
        f = '=%s*%s' % (num(price), R['n']); how = 'на ценнике цена за 1 шт, позиция %d шт' % R['n']
    if not f: return None
    return dict(formula=f, value=round(evaluate(f), 2), how=how + '; формула по ' + SAMPLE)


def evaluate(f):
    m = re.fullmatch(r'=([\d.]+)([/*][\d.]+)([/*][\d.]+)?', f)
    if not m: raise ValueError(f)
    v = float(m[1])
    for op in (m[2], m[3]):
        if not op: continue
        x = float(op[1:]); v = v / x if op[0] == '/' else v * x
    return v


def row_unit(name):
    """единица позиции по образцу (Авокадо / Авокадо Хасс — за 1 шт), иначе None"""
    R = rule(name)
    return R.get('unit') if R else None
