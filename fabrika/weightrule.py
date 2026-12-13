# -*- coding: utf-8 -*-
"""0.3.6: пересчёт цены по весу для ВСЕХ сопоставленных строк (правило автора / ИТ компании):
    итоговая цена = цена конкурента × наш вес / вес конкурента
Наш вес — из каталога компании (ves, пара «точно») или из названия строки шаблона; вес конкурента — с ценника.
16 позиций образца 28.10 (packrule) считаются, как раньше, своими формулами — этот модуль их не трогает.
В ячейку пишется формула, как в образце: =цена/вес_конкурента*наш_вес (граммы)."""
from fabrika import packrule as PR
from fabrika import catalog as CAT


def make(item_name, item_grams, price, tag_grams):
    """-> dict(formula, value, how, W, P) или None (не применяется / веса совпали)."""
    if PR.rule(item_name): return None          # образец 28.10 — своя формула (packrule)
    if price is None or not tag_grams: return None
    W, wsrc, _ = CAT.our_weight(item_name, item_grams)
    if not W: return None
    P = tag_grams
    if abs(P - W) < 0.5: return None
    if not (W / 10.0 <= P <= W * 10): return None   # другая фасовка не в 10 раз — иначе это, скорее всего, ошибка чтения
    f = '=%s/%s*%s' % (PR.num(price), PR.num(P), PR.num(W))
    return dict(formula=f, value=round(PR.evaluate(f), 2), W=W, P=P,
                how='на ценнике упаковка %s г, наш вес %s г (%s): цена × %s / %s' % (PR.num(P), PR.num(W), wsrc, PR.num(W), PR.num(P)))


import os as _os
P48 = _os.environ.get('TS_P48', '1') != '0'   # патч 48 (09.11.2026), откат TS_P48=0


def prefer_exact(vals):
    """[(значение, ценник)] одной ячейки: если есть ценник ровно нашего веса — берём его, пересчитанные по весу отбрасываем
    (иначе 99.99 за 250 г и 199.99×250/500 = 100.00 дали бы «разные цены» и пустую ячейку). Нет точного — пересчёт."""
    ex = [x for x in vals if not x[1]['eff'].get('wrule') and not (P48 and x[1]['eff'].get('formula'))]   # патч 48: и пересчёт формулой фасовки
    return ex if ex and len(ex) < len(vals) else vals


def _weighed(t):
    """ценник весового товара: цена «за 1 кг» прямо с ценника (без пересчёта фасовки)."""
    r = t.get('_r') or {}
    return (r.get('unit') in ('кг', '1 кг') or t.get('unit') in ('кг', '1 кг')) and not r.get('unit100') \
        and not t['eff'].get('formula') and not t['eff'].get('wrule')


def split_weighed(vals):
    """Патч 21 (правило автора): весовой и фасованный одного товара -> в ячейку весовой, фасованный (если дешевле) — в комментарий.
    -> (значения для ячейки, фасованные дешевле весового)"""
    w = [x for x in vals if _weighed(x[1])]; p = [x for x in vals if not _weighed(x[1])]
    if not (w and p): return vals, []
    lo = min(v for v, _ in w)
    return w, sorted([x for x in p if x[0] < lo], key=lambda x: x[0])


def fp_note(v, t):
    r = t.get('_r') or {}
    br = r.get('brand') or r.get('stm') or (t.get('name') or r.get('name') or '').split(' ')[0]
    return '«Первая цена» на фото нет — взят самый дешёвый подходящий товар: %s (марка: %s; вес/фасовка: %s) — %.2f ₽; фото %s' % (
        (t.get('name') or r.get('name') or '')[:60], br or '—', t.get('pack') or r.get('pack') or '—', v, t.get('file', ''))
