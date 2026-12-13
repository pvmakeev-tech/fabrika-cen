"""Фильтр перекрытых/обрезанных ценников (правило автора, 02.11.2026):
распознаём ТОЛЬКО ценники, видные целиком. Наложенные друг на друга, частично перекрытые и обрезанные краем кадра
в распознавание не берём, в «Проверить» не отправляем, в итог не пишем — только счётчик в паспорте и служебный лист.
Один целый ценник с двумя ценами (обычная + по карте) — НЕ перекрытие (вторая цена внутри одной рамки — норма)."""
import os

WHY_EDGE = 'обрезан краем кадра'
WHY_OVL = 'наложен на другой ценник'
WHY_BIG = 'наложен на другой ценник (две крупные цены вплотную)'


def _area(b): return max(0, b[2] - b[0]) * max(0, b[3] - b[1])


def _inter(a, b):
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))) if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3] else 0


def _words(s):
    import re
    return {w for w in re.findall(r'[A-ZА-ЯЁ0-9]{3,}', (s or '').upper().replace('Y', 'У')) if not w.isdigit()}


def same_tag(r, q):
    """Две крупные цены — это ОДИН целый ценник «обычная + по карте» (не колода), если цены РАЗНЫЕ и название одно
    (пример Дикси: «ШАЙН СЕККО БЕЛ СУХ 0,75Л» 999.90 и 899.90 по карте). Колода у автора (028): одинаковые 49.99, названия нет."""
    try: a, b = float(r.get('price') or 0), float(q.get('price') or 0)
    except ValueError: return False
    if not a or not b or abs(a - b) < 0.01: return False
    A, B = _words(r.get('name')), _words(q.get('name'))
    return bool(A and B) and len(A & B) >= min(2, len(A), len(B))


def reasons(d):
    """{индекс ценника: причина} для кадра progress.jsonl.
    Рамка «box» — это зона поиска (шире самого ценника), поэтому соседние целые ценники её пересекают — это НЕ перекрытие.
    Судим по рамке крупной цены «pbox»:
      • цена у края кадра (ближе ½ высоты цифр) — ценник обрезан;
      • рамки крупных цен двух ценников пересекаются — ценники наложены;
      • «рядом ещё крупное число» — в зоне ценника вторая крупная цена, которая не старая и не «за кг» (второй ценник под/над ним).
    Две цены одного целого ценника (обычная + по карте) не исключаются: старая/вторая цена внутри ценника этим правилом не считается."""
    R = d.get('res') or []; info = d.get('info') or {}; W, H = info.get('W'), info.get('H'); out = {}
    for j, r in enumerate(R):
        pb = r.get('pbox') or r.get('box')
        if not pb: continue
        if W and H:
            m = 0.5 * (pb[3] - pb[1])
            if pb[0] <= m or pb[1] <= m or pb[2] >= W - m or pb[3] >= H - m: out[j] = WHY_EDGE; continue
        for k, q in enumerate(R):
            qb = q.get('pbox')
            if k == j or not qb: continue
            if _inter(pb, qb) > 0 and not same_tag(r, q): out[j] = WHY_OVL; break
        if j in out: continue
        # «колода карт»: крупные цены двух ценников вплотную (зазор < ¼ высоты цифр, на одной высоте), и у ОБОИХ рядом ещё крупная цена.
        # Один флаг «рядом ещё крупное число» сам по себе НЕ исключает: проверка глазами показала, что так помечены и целые ценники
        # с двумя ценами (обычная + по карте) и плотные ряды целых ценников.
        big = 'рядом ещё крупное число' in (r.get('flags') or [])
        for k, q in enumerate(R):
            qb = q.get('pbox')
            if k == j or not qb or not big or 'рядом ещё крупное число' not in (q.get('flags') or []): continue
            h = min(pb[3] - pb[1], qb[3] - qb[1]); oy = min(pb[3], qb[3]) - max(pb[1], qb[1])
            gx = max(pb[0], qb[0]) - min(pb[2], qb[2])
            if not (h > 0 and oy > 0.5 * h and gx < 0.25 * h): continue
            try: pa, pq = float(r.get('price') or 0), float(q.get('price') or 0)
            except ValueError: pa = pq = 0
            if pa and pq and min(pa, pq) < 0.5 * max(pa, pq): continue  # «109.99» + «10.99» — обрывок цены того же ЦЕЛОГО ценника, не колода
            if same_tag(r, q): continue  # обычная + по карте на одном целом ценнике (одно название, разные цены) — не колода
            out[j] = WHY_BIG; break
    return out


def apply(d):
    """Убирает невзятые ценники из d['res'] (в d['excluded'] с причиной). Повторный вызов безопасен."""
    if d.get('_geom'): return d
    import os
    ex = {} if os.environ.get('FABRIKA_NO_GEOM') else reasons(d)  # FABRIKA_NO_GEOM=1 — только для сравнения «было/стало»
    if ex:
        d['excluded'] = [dict(r, why=ex[j], j0=j) for j, r in enumerate(d['res']) if j in ex]
        d['res'] = [r for j, r in enumerate(d['res']) if j not in ex]
    # 0.3.9.3 патч 10: обрезанные/нечитаемые ценники (старые прогоны, где они ещё лежат в progress.jsonl) — пропускаем
    # и не учитываем: ни в файл, ни в «Проверить», ни в «Базу цен»; только счётчик d['unreadable'] для строки сводки.
    # Номер ценника j сохраняем прежним, чтобы правки «Проверить» не съехали на соседний ценник.
    if not os.environ.get('FABRIKA_KEEP_UNREADABLE'):
        res = d.get('res') or []
        if any(unreadable(r) for r in res):
            keep = []
            for i, r in enumerate(res):
                if unreadable(r): continue
                r.setdefault('j', i); keep.append(r)
            d['unreadable'] = len(res) - len(keep); d['res'] = keep
            d['unreadable_list'] = [dict(why=next((str(f) for f in (r.get('flags') or []) if str(f) in SKIP_EXACT or str(f).startswith(SKIP_PREFIX)), r.get('skip') or 'обрезанный или нечитаемый ценник'),
                                         box=r.get('box') or [], pbox=r.get('pbox') or [], name=(r.get('name') or '')[:80]) for r in res if unreadable(r)]   # патч 45
    d['_geom'] = True
    return d

SKIP_PREFIX = ('цена не взята:',)
SKIP_EXACT = ('крупная цена не найдена', 'цена вне диапазона', 'название не прочитано')   # патч 13

def unreadable(r):
    """Тот же признак, что core.unreadable (патч 10), без загрузки распознавания."""
    if not isinstance(r, dict): return False
    if r.get('skip'): return True
    keep_noname = os.environ.get('TS_SKIPNAME', '1') == '0'   # откат правила «без названия — пропуск» (как в core.unreadable)
    return any((str(f) in SKIP_EXACT and not (keep_noname and str(f) == 'название не прочитано')) or str(f).startswith(SKIP_PREFIX)
               for f in (r.get('flags') or []))

def skipped(d):
    """Сколько ценников кадра пропущено как обрезанные или нечитаемые (новые прогоны — счётчик распознавания, старые — фильтр apply)."""
    return int(((d.get('info') or {}).get('skipped_unreadable') or 0)) + int(d.get('unreadable') or 0)
