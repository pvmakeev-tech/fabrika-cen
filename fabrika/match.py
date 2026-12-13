# -*- coding: utf-8 -*-
"""Шаблоны расчёта цены и строгое сопоставление ценника со строкой шаблона.
Цена ставится сама, только если совпали ВСЕ признаки: вид, сорт, фасовка (вес), единица (кг / шт / упаковка).
Страна НЕ учитывается (решение автора 02.11.2026). Другая фасовка: позиции образца 28.10 — их формулы (packrule);
0.3.6: остальные упаковки — пересчёт по весу «цена × наш вес / вес конкурента» (weightrule, наш вес — каталог компании или название строки).
Аналоги по сорту в файл не ставятся — только предлагаются в «Проверить» (до 5 кандидатов).
Не совпало или подходят 2+ строки — ценник уходит в «Проверить», строку выбирает Специалист,
выбор запоминается в справочнике соответствий (в следующий раз встанет сам)."""
from fabrika import steps as _ST   # патч 45
import os, re, json, difflib
import openpyxl
from fabrika import packrule as PR
from fabrika import weightrule as WR   # 0.3.6: пересчёт по весу для всех строк
from fabrika import catalog as CAT

TPL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates')
# сеть программы -> подпись столбца в шаблонах
CHAIN_COL = {'dixy': 'Дикси', 'pyat': '5 ка', 'magnit': 'Магнит', 'perek': 'Перекрёсток', 'kb': 'Красное&Белое'}
COUNTRIES = ['россия', 'турция', 'египет', 'китай', 'азербайджан', 'узбекистан', 'таджикистан', 'армения', 'грузия', 'иран',
             'израиль', 'марокко', 'юар', 'чили', 'аргентина', 'эквадор', 'колумбия', 'испания', 'италия', 'греция', 'сербия',
             'молдова', 'беларусь', 'казахстан', 'киргизия', 'кыргызстан', 'вьетнам', 'таиланд', 'индия', 'пакистан', 'перу',
             'бразилия', 'мексика', 'нидерланды', 'польша', 'франция', 'абхазия', 'кения', 'коста-рика', 'филиппины']
STOP = {'вес', 'весовой', 'весовые', 'шт', 'мск', 'охл', 'охлажденный', 'охлажденная', 'кг', 'г', 'гр', 'фас', 'пакет', 'лоток',
        'импорт', 'цб', 'и', 'с', 'из', 'для', 'в', 'на', 'кат', 'ф',
        'подложка'}   # 0.3.9.5 патч 33: «подложка» — упаковка, как «лоток» (лист «Мясо» 05.11)
END = ('ыми', 'ими', 'ого', 'его', 'ому', 'ему', 'ая', 'яя', 'ое', 'ее', 'ые', 'ие', 'ый', 'ий', 'ой', 'ов', 'ев', 'ей',
       'ы', 'и', 'а', 'я', 'о', 'е', 'у', 'ю', 'ь')


def norm(s):
    s = (s or '').lower().replace('ё', 'е')
    return re.sub(r'\s+', ' ', re.sub(r'[^0-9a-zа-я%.,]+', ' ', s)).strip()


def stem(w):
    for e in END:
        if w.endswith(e) and len(w) - len(e) >= 3: w = w[:-len(e)]; break
    return w[:6]


def grams(s):
    """фасовка в граммах из названия: 300г, 0,5 кг, 450 гр."""
    m = re.search(r'(\d+(?:[.,]\d+)?)\s*(кг|гр|г)(?![а-я])', norm(s))
    if not m: return None
    v = float(m[1].replace(',', '.'))
    return int(round(v * 1000)) if m[2] == 'кг' else int(round(v))


def pieces(s):
    m = re.search(r'(\d+)\s*шт', norm(s))
    return int(m[1]) if m else None


def country_of(text):
    t = norm(text)
    for c in COUNTRIES:
        if re.search(r'(?<![а-я])' + c[:5], t): return c
    return None


def words(name):
    out = []
    for w in norm(name).replace(',', ' ').replace('.', ' ').split():
        if w in STOP or re.fullmatch(r'[\d%]+[а-я]*', w) or len(w) < 2: continue
        if any(w.startswith(c[:5]) for c in COUNTRIES): continue
        out.append(_meat_stem(stem(w)))
    return out


def _meat_stem(w):
    """0.3.9.5 патч 33 (лист «Мясо»): «свиная/свиной/свинины», «говяжий/говядины», «св-гов» — одна основа.
    В шаблонах ФРОВ и Птица таких слов нет — их сопоставление не меняется."""
    if w.startswith('свин') or w == 'св': return 'свин'
    if w.startswith('говя') or w == 'гов': return 'говяд'
    return w


CHAIN_LABELS = ['5 ка', 'пятерочка', 'магнит', 'дикси', 'чижик', 'лента', 'ашан', 'глобус', 'перекресток', 'красное', 'к&б', 'стм', 'вкусвилл', 'перекрёсток']


def _is_chain(v):
    t = norm(str(v or '')).replace(' ', '')
    return bool(t) and any(t.startswith(x.replace(' ', '')) for x in CHAIN_LABELS)


class Template:
    """Шаблон / рабочий файл: строка шапки с сетями ищется сама (первые 10 строк), наименования — в столбце A.
    У сети может быть блок из нескольких столбцов (объединённые ячейки шапки) — пишем в первый."""
    def __init__(self, key, path, sheet=None, name_col=1, name_fix=None):   # патч 29: name_col/name_fix — профиль «код + название» (код в A, название в B)
        self.key = key; self.path = path; self.rows = []; self.chain_cols = {}
        wb = openpyxl.load_workbook(path)
        ws = wb[sheet] if sheet else wb.worksheets[0]; self.sheet = ws.title
        # 0.3.9.5 патч 33: лист мяса (название листа или подпись над шапкой «…Мясо») — свинина/говядина здесь товар, а не «не наше»
        self.meat = 'мяс' in norm(ws.title) or any('мяс' in norm(str(ws.cell(r, 1).value or '')) for r in range(1, 4))
        best = (0, None)
        for r in range(1, min(ws.max_row, 10) + 1):
            n = sum(_is_chain(ws.cell(r, c).value) for c in range(2, ws.max_column + 1))
            if n > best[0]: best = (n, r)
        hdr = best[1] or 3; self.hdr = hdr
        spans = {}
        for rng in ws.merged_cells.ranges:
            if rng.min_row == hdr == rng.max_row: spans[rng.min_col] = list(range(rng.min_col, rng.max_col + 1))
        pack_col = None
        for c in range(name_col + 1, ws.max_column + 1):
            v = ws.cell(hdr, c).value
            if v and _is_chain(v): self.chain_cols[str(v).strip()] = spans.get(c, [c])
            elif v and 'упаков' in norm(str(v)): pack_col = c
        for r in range(hdr + 1, ws.max_row + 1):
            n = ws.cell(r, name_col).value
            if n and re.match(r'(комментари|примечани)', norm(str(n))): break   # 0.3.9.5 патч 33: ниже — пояснения, не товары (лист «Мясо» 05.11)
            if not n or not str(n).strip() or norm(str(n)) in ('итого',): continue
            if name_fix: n = name_fix(str(n))
            b = ws.cell(r, pack_col).value if pack_col else None
            self._add(r, str(n).strip(), int(b) if isinstance(b, (int, float)) else None)
        self.vocab = {}
        for it in self.rows:
            self.vocab.setdefault(it['vid'], set()).update(it['sort'])

    def _add(self, r, name, pack_col):
        g = grams(name) or pack_col
        pc = pieces(name)
        low = norm(name)
        if PR.row_unit(name): unit = PR.row_unit(name)   # Авокадо / Авокадо Хасс — за 1 шт, как в образце 28.10
        elif pc or re.search(r'(?<![а-я])шт(?![а-я])', low): unit = 'шт'
        elif g: unit = 'уп'
        else: unit = 'кг'  # весовой товар — цена за кг (правило «Весовое — за кг»)
        c = country_of(name)
        if c is None and 'импорт' in low: c = 'импорт'
        w = words(name)
        if not w: return
        self.rows.append(dict(tpl=self.key, row=r, name=name, vid=w[0], sort=set(w[1:]), country=c, grams=g, pcs=pc, unit=unit))

    def col_for(self, chain):
        lab = CHAIN_COL.get(chain, chain)
        k = norm(lab).replace(' ', '').replace('ё', 'е')
        for h, v in self.chain_cols.items():
            hh = norm(h).replace(' ', '')
            if hh == k or hh.startswith(k) or (len(k) > 3 and k in hh): return v
        return None

    def label_for(self, chain):
        cols = self.col_for(chain)
        return next((h for h, v in self.chain_cols.items() if v == cols), None) if cols else None


# 0.3.9.3 патч 12: синонимы названий «как на ценнике» -> «как в шаблоне». Совпадение по синониму — точное (сразу в файл).
# Встроенные пары — templates/synonyms.json; свои — synonyms.json в папке «Фабрика цен» (FABRIKA_HOME) или файл из FABRIKA_SYNONYMS.
_SYN = None
def synonym_files():
    fs = [os.path.join(TPL_DIR, 'synonyms.json')]
    try:
        from fabrika import passport as _PP
        fs.append(os.path.join(_PP.home(), 'synonyms.json'))
    except Exception: pass
    if os.environ.get('FABRIKA_SYNONYMS'): fs.append(os.environ['FABRIKA_SYNONYMS'])
    return fs

def synonyms(reload=False):
    """[(слова ценника, слова шаблона, «ценник», «шаблон»)] — слова после words() (основы)."""
    global _SYN
    if _SYN is not None and not reload: return _SYN
    import json
    out = []; seen = set()
    for fn in synonym_files():
        try: d = json.load(open(fn, encoding='utf-8'))
        except (OSError, ValueError): continue
        prs = d.get('pairs', []) if isinstance(d, dict) else d
        if isinstance(d, dict): prs = list(prs) + [[k, v] for k, v in d.items() if not k.startswith('_') and k != 'pairs' and isinstance(v, str)]
        for p in prs:
            if not (isinstance(p, (list, tuple)) and len(p) == 2): continue
            a, b = words(str(p[0])), words(str(p[1]))
            if a and b and (tuple(a), tuple(b)) not in seen:
                seen.add((tuple(a), tuple(b))); out.append((a, b, str(p[0]), str(p[1])))
    out.sort(key=lambda x: -len(x[0]))   # длинные пары раньше
    _SYN = out
    return out

def apply_synonyms(wl):
    """Список основ слов ценника -> (новый список, [«ценник» -> «шаблон»]). Все слова пары должны быть в названии."""
    hit = []
    for a, b, ta, tb in synonyms():
        if not all(w in wl for w in a): continue
        i = wl.index(a[0]); rest = [w for w in wl if w not in a]
        wl = rest[:i] + [w for w in b if w not in rest] + rest[i:]
        hit.append(f'«{ta}» = «{tb}»')
    return wl, hit

_T = None
def templates():
    global _T
    if _T is None:
        _T = {}
        from fabrika import company as C
        p = C.get().get('template', '')
        if p and os.path.isfile(p):
            _T['Компания'] = Template('Компания', p)
        demo = os.environ.get('FABRIKA_DEMO_TEMPLATES', '')   # только для тестов: придуманные демо-шаблоны tests/fixtures
        if demo and not _T:
            for key, fn in (('ФРОВ', 'демо_ФРОВ.xlsx'), ('Птица', 'демо_Птица.xlsx')):
                q = os.path.join(demo, fn)
                if os.path.exists(q): _T[key] = Template(key, q)
    return _T


NOT_PRODUCE = re.compile(r'напит|(?<![а-я])нап(?![а-я])|нектар|(?<![а-я])сок(?![а-я])|пиво|(?<![а-я])пив(?![а-я])|сидр|лимонад|энерг|ж/б|т/п|с/б|чипс|сухар|морож|йогурт|сырок|варень|джем|(?<![а-я])чай|кофе|конфет|шокол|мармел|соус|кетчуп|приправ|хлопь|завтрак|снек|вафл|сироп|компот|пюре|консерв|маринов|(?<![а-я])сыр(?![а-я])|колбас|пельмен|морс|вино|квашен|корейск|бзмж|(?<![а-я])масло|творо|стейк|говяж|свин|сушен|молот|солен|резан|индил|(?<![а-я])шт\.?уп')
VOLUME = re.compile(r'\d+(?:[.,]\d+)?\s*(?:л|мл)(?![а-я])')


MEAT = ('стейк', 'говяж', 'свин')   # 0.3.9.5 патч 33: для листа «Мясо» это товар
# «вино» внутри «свиной/свино-говяжий» — не напиток: для листа «Мясо» «вино» только отдельным словом
NOT_PRODUCE_MEAT_OK = re.compile('|'.join((r'(?<![а-я])вин(?:о|а|ный|ные)?(?![а-я])' if x == 'вино' else x)
                                          for x in NOT_PRODUCE.pattern.split('|') if x not in MEAT))


def not_produce(r, meat_ok=False):
    """напитки, консервы, сладости и т. п. — не ФРОВ/Птица, даже если в названии «лайм» или «манго».
    meat_ok (патч 33): в файле есть лист «Мясо» — свинина, говядина, стейк не исключаются."""
    t = (r.get('name') or '').lower().replace('ё', 'е')
    rx = NOT_PRODUCE_MEAT_OK if meat_ok else NOT_PRODUCE
    return bool(rx.search(t) or VOLUME.search(t) or VOLUME.search((r.get('pack') or '').lower()))


_NM_UNIT = re.compile(r'(?<![0-9A-Za-zА-Яа-яЁё])([0-9ОOЗ]{1,4}(?:[.,][0-9])?)\s*(КГ|KG|ГР|Г|G)(?![A-Za-zА-Яа-яЁё])', re.I)
_NM_PC = re.compile(r'(?<![0-9A-Za-zА-Яа-яЁё])1\s*ШТ(?![A-Za-zА-Яа-яЁё])', re.I)


def name_grams(name):
    """фасовка из названия с исправлением О->0, З->3: «5ООГ» -> 500, «1КГ» -> 1000; None — нет."""
    for x in _NM_UNIT.finditer(name or ''):
        tok = x.group(1)
        if not re.search(r'[0-9]', tok) or not re.match(r'[0-9З]', tok, re.I): continue
        v = float(tok.upper().replace('О', '0').replace('O', '0').replace('З', '3').replace(',', '.'))
        return int(round(v * 1000)) if x.group(2).upper() in ('КГ', 'KG') else int(round(v))
    return None


def name_grams_all(name):
    """все фасовки в названии (О->0, З->3), без повторов, по порядку."""
    out = []
    for x in _NM_UNIT.finditer(name or ''):
        tok = x.group(1)
        if not (re.search(r'[0-9]', tok) and re.match(r'[0-9З]', tok, re.I)) and not re.fullmatch(r'З[ОO]+', tok, re.I): continue
        v = float(tok.upper().replace('О', '0').replace('O', '0').replace('З', '3').replace(',', '.'))
        g = int(round(v * 1000)) if x.group(2).upper() in ('КГ', 'KG') else int(round(v))
        if g not in out: out.append(g)
    return out


# слова-виды, которые законно стоят рядом с другим видом («ГРИБЫ ШАМПИНЬОНЫ», «САЛАТ РУККОЛА», «ФИЛЕ БЕДРА»)
_GENERIC_VID = ('гриб', 'салат', 'фил', 'бедр', 'зелен', 'ягод', 'овощ', 'фрукт')


def merged_vids(a, T, name=None):
    """разные виды товара в одном названии (слиты два ценника: «ЗЕЛЕНЬ ЛУК … ПЕТРУШКА») -> список видов, иначе [].
    Патч 45: смесь в одном ценнике («ЛУК/УКРОП», «РУККОЛА-ШПИНАТ», «МИКС», «АССОРТИ») — не слияние."""
    if name is not None and _ST.is_mix(name): return []
    vids = sorted({it['vid'] for t in T.values() for it in t.rows if it['vid'] in a['words']})
    vids = [v for v in vids if not any(v.startswith(g) or g.startswith(v) for g in _GENERIC_VID)]
    return vids if len(vids) > 1 else []


def from_name(r):
    """единица/фасовка из НАЗВАНИЯ на ценнике, когда поля «за 1 кг» / «вес» не прочитаны:
    «ЯБЛОКИ ГРЕННИ СМИТ 1КГ» -> за 1 кг (цена за 1 кг = цена ценника); «РЕДИС 5ООГ» -> 500 г (О->0, З->3 — ошибки распознавания);
    «ЧЕСНОК 1ШТ» -> за 1 шт. Возвращает копию r с пометкой from_name; ничего не придумывает, если в названии этого нет."""
    name = r.get('name') or ''
    out = dict(r); why = []
    ga = name_grams_all(name)
    if len(ga) > 1:   # в одном названии две фасовки — почти всегда слиты два ценника
        out['pack_conflict'] = 'в названии несколько фасовок: ' + ', '.join('%d г' % g for g in ga); return out
    gn = name_grams(name); gp = grams(r.get('pack') or '')
    if gn and gp and gn != gp:   # в названии одна фасовка, в поле «вес» другая (часто — слиты два ценника)
        out['pack_conflict'] = 'в названии %d г, на ценнике %d г' % (gn, gp); return out
    if r.get('unit') and r.get('pack'): return out
    m = None
    for x in _NM_UNIT.finditer(name):
        tok = x.group(1)
        if not re.search(r'[0-9]', tok) or not re.match(r'[0-9З]', tok, re.I): continue
        m = x; break
    if m:
        v = float(m.group(1).upper().replace('О', '0').replace('O', '0').replace('З', '3').replace(',', '.'))
        kg = m.group(2).upper() in ('КГ', 'KG')
        if kg and abs(v - 1) < 1e-9 and not r.get('unit') and not r.get('pack'):
            p = [float(str(x).replace(',', '.')) for x in (r.get('price'), r.get('card_price')) if x not in (None, '')]
            if p:
                out['unit'] = '1 кг'; out['per_kg'] = ('%.2f' % min(p)); out['pack'] = ''
                why.append('в названии «%s» — цена за 1 кг' % m.group(0).strip())
        elif not r.get('pack'):
            g = int(round(v * 1000)) if kg else int(round(v))
            if 5 <= g <= 10000:
                out['pack'] = '%d г' % g; why.append('фасовка %d г из названия «%s»' % (g, m.group(0).strip()))
    if not why and not r.get('unit') and not r.get('pack') and _ST.P45:   # патч 45 п.3: «ВЕС», «1КГ» вплотную, «Икг/ikr»
        try:
            T_ = templates(); vids = merged_vids(tag_attrs(dict(r, unit='', pack='')), T_) or None
        except Exception: vids = None
        kw = _ST.kg_from_name(name, vids)
        p = [float(str(x).replace(',', '.')) for x in (r.get('price'), r.get('card_price')) if x not in (None, '')]
        if kw and p:
            out['unit'] = '1 кг'; out['per_kg'] = ('%.2f' % min(p)); out['pack'] = ''; why.append(kw)
    if not why and not r.get('unit') and not r.get('pack') and _NM_PC.search(name):
        out['pack'] = '1 шт'; why.append('в названии «1ШТ» — цена за 1 шт')
    if why: out['from_name'] = '; '.join(why)
    return out


def tag_attrs(r):
    """признаки ценника из распознавания."""
    name = _ST.strip_variety(r.get('name') or '')   # патч 45 п.5: «Бычье/Горячее сердце» у томатов — сорт, не птица
    unit = r.get('unit') or ''
    g = grams(r.get('pack') or '') or None
    if r.get('pack_conflict'): g = None; unit = ''   # фасовка спорная -> «Проверить», формулы нет
    if unit: tu = 'кг'
    elif g: tu = 'уп'
    elif re.search(r'цена за 1 ?шт|за 1 ?шт', norm(r.get('txt', ''))): tu = 'шт'
    elif (r.get('pack') or '').strip() == '1 шт': tu = 'шт'
    else: tu = None
    c = country_of(name)
    if c is None:
        c = country_of(' '.join((r.get('txt') or '').split('|')[-6:]))  # страна обычно внизу ценника
    try:   # патч 15: сокращения («продовол» -> «продовольственная», «2С» -> «второй сорт») — только для сопоставления
        from fabrika import names as _NM; name_m = _NM.expand(name, for_match=True)
    except Exception: name_m = name
    wl, syn = apply_synonyms(words(name_m))   # 0.3.9.3 патч 12
    if r.get('first_price'): wl = wl + [w for w in FP_WORDS if w not in wl]   # патч 18: ценник «Первая цена» — бренд в признаки
    return dict(words=set(wl), first=set(wl[:3]), country=c, grams=g, pcs=pieces(name), unit=tu, syn=syn, packed=_ST.packed(name))


FP_WORDS = None   # патч 18: слова «первая цена» после words() (заполняется ниже)


def is_first_price_row(it):
    return bool(it) and 'первая цена' in norm(it.get('name', ''))


def first_price_fallback(it, tags):
    """Патч 18 (правило автора): строки «… Первая цена» нет на фото — берём самый дешёвый подходящий товар любой марки
    (тот же вид и сорт без слов «первая цена», та же единица). -> (цена, ценник) или None."""
    if not is_first_price_row(it): return None
    need = set(it['sort']) - set(FP_WORDS)
    best = None
    for t in tags:
        r = t['_r'] if '_r' in t else t
        a = tag_attrs(r)
        if it['vid'] not in a['words'] or not need <= a['words']: continue
        if a['unit'] != it['unit']: continue
        if it['unit'] == 'уп' and it.get('grams') and a['grams'] != it['grams']: continue
        v = _price_for(r, it['unit'])
        if v is not None and (best is None or v < best[0]): best = (v, t)
    return best


def _price_for(r, unit):
    """цена в единице строки шаблона; None — не известна (не придумываем)."""
    def f(v):
        try: return float(v) if v not in (None, '') else None
        except (TypeError, ValueError): return None
    if unit == 'кг':
        return f(r.get('per_kg')) if r.get('unit') else None
    v = [x for x in (f(r.get('price')), f(r.get('card_price'))) if x is not None]
    return min(v) if v else None


def match(r, chain, dictionary=None, T=None):
    """-> dict(status: auto | dict | check | outside, row, cands, why, price, unit)."""
    T = T or templates(); a = tag_attrs(r); key = dict_key(r.get('name'))
    d = (dictionary or {}).get(chain, {}).get(key) if key else None
    if d:
        it = next((x for t in T.values() for x in t.rows if x['tpl'] == d['tpl'] and x['row'] == d['row']), None)
        if not it and d.get('name'):  # выбор, сделанный для шаблона, переносится в другой файл по точному названию строки
            it = next((x for t in T.values() for x in t.rows if norm(x['name']) == norm(d['name'])), None)
        if it and not _ST.strict_ok(r.get('name'), it['name']): it = None   # патч 46: Фламенко — строгий сорт, не аналог
        if it:
            an = d.get('kind') == 'analog'
            if an and a.get('syn') and it['vid'] in a['words'] and it['sort'] <= a['words']:   # 0.3.9.3 патч 12: по синониму это тот же товар
                return dict(status='dict', item=it, cands=[it], kind='exact', syn=a['syn'],
                            why='точное совпадение по синониму ' + ', '.join(a['syn']), price=_price_for(r, it['unit']), unit=it['unit'])
            return dict(status='dict', item=it, cands=[it], kind='analog' if an else 'exact',
                        why='аналог — так решил Специалист (справочник соответствий)' if an else 'по справочнику соответствий (выбор Специалиста)',
                        price=_price_for(r, it['unit']), unit=it['unit'])
        if d.get('tpl') == '-': return dict(status='outside', item=None, cands=[], why='Специалист отметил: товара нет в шаблонах', price=None, unit=None)
    meat_only = False
    if not_produce(r):
        if any(getattr(t, 'meat', False) for t in T.values()) and not not_produce(r, meat_ok=True):
            meat_only = True   # патч 33: свинина/говядина — ищем только на листе «Мясо»
        else:
            return dict(status='outside', item=None, cands=[], why='не фрукт/овощ/птица (напиток, консервы, сладости и т. п.)', price=None, unit=None)
    pool = [it for t in T.values() for it in t.rows if it['vid'] in a['words'] and (not meat_only or getattr(T.get(it['tpl']), 'meat', False))
            and _ST.strict_ok(r.get('name'), it['name'])]   # патч 46: строка строгого сорта (Фламенко) — только для этого сорта
    if not pool:
        return dict(status='outside', item=None, cands=similar_in(T, r.get('name')), why='вид товара не найден в шаблонах ФРОВ и Птица', price=None, unit=None)
    ok, why, fok, wok = [], [], [], []
    ranked = sorted(((diffs(a, it, T[it['tpl']].vocab.get(it['vid'], set())), it) for it in pool), key=lambda x: len(x[0]))
    strict_asis = False
    mv = merged_vids(a, T, r.get('name') or '')
    mix = merged_vids(a, T) if (not mv and _ST.is_mix(r.get('name') or '')) else []
    if mix:   # патч 45 п.5: смесь в одном ценнике — не «слиты два ценника», но и не строка одного вида: шаг 2, выбрать аналог
        top = []
        for dfs, it in ranked:
            if any(norm(x['name']) == norm(it['name']) for x in top): continue
            top.append(dict(it, diff=dfs))
            if len(top) == NC: break
        return dict(status='check', item=None, cands=top, why='смесь в одном ценнике (' + ', '.join(mix) + ') — точной строки нет, выберите аналог', price=None, unit=None, mix=True)
    if mv:   # слиты два ценника — не угадываем, какой из них, только «Проверить»
        top = []
        for dfs, it in ranked:
            if any(norm(x['name']) == norm(it['name']) for x in top): continue
            top.append(dict(it, diff=dfs))
            if len(top) == NC: break
        return dict(status='check', item=None, cands=top, why='в названии два разных товара (' + ', '.join(mv) + ') — похоже, слиты два ценника; сверьте с фото', price=None, unit=None, merged=True)
    for it in pool:
        voc = T[it['tpl']].vocab.get(it['vid'], set())
        extra = (a['words'] & voc) - it['sort']
        miss = it['sort'] - a['words']
        if miss: why.append(f"«{it['name']}»: нет сорта {', '.join(sorted(miss))}"); continue
        if extra and not _ST.strict_sort(it['name']): why.append(f"«{it['name']}»: на ценнике другой сорт"); continue   # патч 46: у «Фламенко» лишние слова («красные круглые») не мешают
        if it['unit'] == 'кг' and _ST.packed(r.get('name')) and not _ST.packed(it['name']) and not (_ST.P47 and _ST.pack_ok_row(it['name'], r.get('name'))):   # патч 46 п.1 (автор): «упак/фас» — другой товар, не весовая строка; патч 47: кроме «мытой» строки
            why.append(f"«{it['name']}»: на ценнике фасованный товар («упак/фас»), в файле — нет"); continue
        st_ = _ST.strict_sort(it['name'])
        if st_:   # патч 46: строгий сорт совпал (вид и все слова сорта есть) — без проверки «вид в начале» и без пересчёта фасовки
            if a['unit'] != it['unit'] and not (it['unit'] == 'уп' and a['unit'] in (None, 'уп')):
                why.append(f"«{it['name']}»: единица {it['unit']}, на ценнике {a['unit'] or 'не прочитана'}"); continue
            ok.append(it); strict_asis = strict_asis or (it['unit'] == 'уп' and a['grams'] != it['grams']); continue
        if it['vid'] not in a['first']:
            why.append(f"«{it['name']}»: «{it['vid']}…» не в начале названия ценника"); continue
        # страна не учитывается (решение автора 02.11.2026)
        if PR.rule(it['name']) and formula_for(it['name'], a, 1.0, 1.0):
            fok.append(it); continue   # фасовка другая, но позиция из образца с формулой — пересчёт формулой
        if a['unit'] != it['unit']:
            why.append(f"«{it['name']}»: единица {it['unit']}, на ценнике {a['unit'] or 'не прочитана'}"); continue
        if it['unit'] == 'уп' and a['grams'] and not PR.rule(it['name']):   # 0.3.6: упаковка другого веса — пересчёт по весу
            W = CAT.our_weight(it['name'], it['grams'])[0]
            if W and abs(a['grams'] - W) < 0.5: ok.append(it); continue
            if WR.make(it['name'], it['grams'], 1.0, a['grams']): wok.append(it); continue
        if it['unit'] == 'уп' and a['grams'] != it['grams']:
            why.append(f"«{it['name']}»: фасовка {it['grams']} г, на ценнике {a['grams'] or 'не прочитана'}"); continue
        if it['unit'] == 'шт' and (it['pcs'] or 1) != (a['pcs'] or 1):
            why.append(f"«{it['name']}»: штук в упаковке не совпало"); continue
        ok.append(it)
    u = {}
    for it in ok: u.setdefault((it['tpl'], norm(it['name'])), it)  # одинаковые строки (напр. «Хурма» дважды) — один товар
    ok = list(u.values())
    if len(ok) == 1:
        it = ok[0]
        if _ST.strict_sort(it['name']):
            return dict(status='auto', item=it, cands=ok, strict=True, syn=a.get('syn') or [], unit=it['unit'],
                        why='строгий сорт «Фламенко» совпал' + (f"; фасовка на ценнике {a['grams'] or 'не прочитана'} г — цена как на ценнике, без пересчёта" if strict_asis else ''),
                        price=_price_for(r, 'уп' if it['unit'] == 'уп' else it['unit']))
        return dict(status='auto', item=it, cands=ok, why='совпали вид, сорт, фасовка и единица' + ('; синоним ' + ', '.join(a['syn']) if a.get('syn') else ''),
                    syn=a.get('syn') or [], price=_price_for(r, it['unit']), unit=it['unit'])
    if len(ok) > 1 and _ST.P47:   # патч 47: «МОРКОВЬ ВЕС» — «Морковь вес», а не «Морковь импорт»: ровно одна строка «… вес», все слова которой есть на ценнике
        exact = [it for it in ok if _ST.weight_row(it['name']) and _ST.row_words_in_tag(it['name'], r.get('name'), it['vid'])]   # только явная строка «… вес» (Голден/Голден Импорт — по-прежнему выбор)
        if len(exact) == 1:
            it = exact[0]
            return dict(status='auto', item=it, cands=[it], why='совпали вид, сорт, фасовка и единица; все слова строки есть на ценнике (другие строки: ' + ', '.join(x['name'] for x in ok if x is not it)[:80] + ')',
                        syn=a.get('syn') or [], price=_price_for(r, it['unit']), unit=it['unit'])
    if len(ok) > 1:
        return dict(status='check', item=None, cands=[dict(it, diff=[]) for it in ok[:NC]], why=f'подходят {len(ok)} строки файла — выберите одну', price=None, unit=None)
    fu = {}
    for it in fok + wok: fu.setdefault((it['tpl'], norm(it['name'])), it)
    fok = list(fu.values())
    if len(fok) == 1:
        it = fok[0]
        how = '(образец 28.10)' if PR.rule(it['name']) else 'по весу: цена × наш вес / вес на ценнике'
        return dict(status='auto', item=it, cands=fok, formula=True, why='совпали вид и сорт; фасовка другая — цена пересчитана формулой в ячейке ' + how, price=None, unit=it['unit'])
    if len(fok) > 1:
        return dict(status='check', item=None, cands=[dict(it, diff=[]) for it in fok[:NC]], why=f'подходят {len(fok)} строки файла (с пересчётом по формуле) — выберите одну', price=None, unit=None)
    top = []
    for dfs, it in ranked:
        if any(norm(x['name']) == norm(it['name']) for x in top): continue
        top.append(dict(it, diff=dfs))
        if len(top) == NC: break
    return dict(status='check', item=None, cands=top, why=('фасовка спорная (' + r['pack_conflict'] + ') — ' if r.get('pack_conflict') else '') + 'точного совпадения нет — ниже похожие строки и чем они отличаются', price=None, unit=None)


NC = 5   # кандидатов в «Проверить» — блок из 5


def formula_for(name, a, price, per_kg):
    """формула пересчёта (packrule) для позиции name по признакам ценника a; None — не применяется."""
    R = PR.rule(name) or {}
    u = a.get('unit')
    if a.get('grams') and R.get('kind') in ('wt', 'perkg'): u = 'уп'   # на ценнике упаковки часто есть и «за 1 кг» — берём цену упаковки
    return PR.make(name, price=price, per_kg=per_kg if a.get('unit') == 'кг' else None, unit=u, grams=a.get('grams'), pcs=a.get('pcs'))


def diffs(a, it, voc=()):
    """Чем строка файла отличается от ценника: вид, сорт, страна, фасовка/вес, единица. Пусто — совпадает полностью."""
    out = []
    if it['vid'] not in a['words']: out.append(f"вид: в файле «{it['vid']}»")
    miss = it['sort'] - a['words']; extra = (a['words'] & set(voc)) - it['sort']
    W = re.findall(r'[а-яёa-z]+', it['name'].lower())
    full = lambda st: next((w for w in W if w.startswith(st)), st)
    if miss: out.append('сорт: в файле «' + ' '.join(full(x) for x in sorted(miss)) + '», на ценнике нет')
    elif extra: out.append('сорт: на ценнике «' + ', '.join(sorted(extra)) + '», в файле нет')
    elif it['vid'] in a['words'] and it['vid'] not in a['first']: out.append('вид товара не в начале названия на ценнике')
    if a.get('packed') and it['unit'] == 'кг' and not _ST.packed(it['name']) and not (_ST.P47 and _ST.pack_ok_row(it['name'], ' '.join(a.get('words') or []))): out.append('на ценнике фасованный товар («упак/фас»), в файле — весовой')   # патч 46
    # страна не сравнивается (решение автора 02.11.2026)
    U = {'кг': 'за кг', 'шт': 'за шт', 'уп': 'упаковка', None: 'не прочитана'}
    if a['unit'] != it['unit']: out.append(f"единица: в файле {U.get(it['unit'], it['unit'])}, на ценнике {U.get(a['unit'], a['unit'])}")
    elif it['unit'] == 'уп' and a['grams'] != it['grams']: out.append(f"фасовка: в файле {it['grams']} г, на ценнике {str(a['grams']) + ' г' if a['grams'] else 'не прочитана'}")
    elif it['unit'] == 'шт' and (it['pcs'] or 1) != (a['pcs'] or 1): out.append(f"штук в упаковке: в файле {it['pcs'] or 1}, на ценнике {a['pcs'] or 1}")
    return out


def similar_in(T, name, n=6):
    q = norm(name)
    sc = [(difflib.SequenceMatcher(None, q, norm(it['name'])).ratio(), it) for t in T.values() for it in t.rows]
    return [it for s_, it in sorted(sc, key=lambda x: -x[0])[:n] if s_ > 0.3]


def similar(name, n=6):
    T = templates(); q = norm(name)
    sc = [(difflib.SequenceMatcher(None, q, norm(it['name'])).ratio(), it) for t in T.values() for it in t.rows]
    return [it for s, it in sorted(sc, key=lambda x: -x[0])[:n] if s > 0.3]


def dict_key(name):
    return norm(name)[:80]


def find_rows(q, n=30):
    T = templates(); qn = norm(q)
    rows = [it for t in T.values() for it in t.rows if not qn or qn in norm(it['name'])]
    return rows[:n]


def public(it):
    if not it: return None
    return dict(tpl=it['tpl'], row=it['row'], name=it['name'], unit=it['unit'], grams=it['grams'], country=it['country'], diff=it.get('diff'))

FP_WORDS = words('первая цена')
