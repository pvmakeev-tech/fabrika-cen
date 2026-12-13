# -*- coding: utf-8 -*-
"""Патч 45 (утверждено автором 08.11.2026): распознавание в два шага.
Шаг 1 «Распознавание»: «сомнительно / Проверить» — только за проблемы чтения самого ценника (цена, копейки, название, слиты ценники).
Шаг 2 «Сопоставление с ФРОВ»: нет точной строки шаблона — отдельный статус «нет строки ФРОВ / выбрать аналог»,
отдельный счётчик и отдельный лист; на «сомнительность» цены не влияет. Группа «Другое» сомнительной не считается.
Здесь же — общие помощники патча: единица «за кг» по надписям, сорта «…сердце», смеси через «/» и «-».
TS_P45=0 — поведение rc9 (только для сравнения «было/стало»)."""
import os, re

P45 = os.environ.get('TS_P45', '1') != '0'
NOFROV = 'нет строки ФРОВ / выбрать аналог'
OFF = 'Другое'

# --- п.5: сорта «Бычье сердце», «Горячее сердце» у томатов/хурмы — это сорт, а не птица и не «слиты два ценника» ---
_VARIETY = re.compile(r'(?<![а-яё])(?:бычь\w*|горяч\w*|волов\w*|сахарн\w*|розов\w*|малинов\w*|красн\w*)\s+сердц\w*'
                      r'|(?<![а-яё])сердц\w*\s+(?:бычь\w*|волов\w*)', re.I)
_VARIETY_ALWAYS = re.compile(r'(?<![а-яё])(?:бычь\w*|горяч\w*|волов\w*)\s+сердц\w*|(?<![а-яё])сердц\w*\s+(?:бычь\w*|волов\w*)', re.I)
_FRUITVEG = re.compile(r'томат|помидор|черри|хурм|перц|перец|капуст|морков', re.I)


def strip_variety(name):
    """«ТОМАТЫ ЧЕРРИ ГОРЯЧЕЕ СЕРДЦЕ 200Г» -> без слов сорта «…сердце» (только если в названии есть овощ/фрукт). Иначе как было."""
    if not P45 or not name: return name or ''
    n = name.replace('Ё', 'Е').replace('ё', 'е')
    if not re.search(r'сердц', n, re.I): return name
    if not _FRUITVEG.search(n):   # без слова «томат»: только однозначные сорта («Бычье/Горячее/Воловье сердце»), у птицы таких нет
        n2 = _VARIETY_ALWAYS.sub(' ', n)
        return re.sub(r'\s+', ' ', n2).strip() if n2 != n else name
    n2 = _VARIETY.sub(' ', n)
    if re.search(r'сердц', n2, re.I):   # «… сердце» без прилагательного при томатах/хурме — тоже сорт
        n2 = re.sub(r'(?<![а-яё])сердц\w*', ' ', n2, flags=re.I)
    return re.sub(r'\s+', ' ', n2).strip()


# --- п.5: смесь в одном ценнике («РУККОЛА-МАНГОЛЬД-ШПИНАТ», «ЛУК/УКРОП/ПЕТРУШКА», «МИКС», «АССОРТИ») — не слияние ---
_MIX = re.compile(r'(?<![а-яё])(?:микс|смесь|ассорти|набор)|[а-яё]{2}\s*[/\\]\s*[а-яё]{2}|[а-яё]{3}-\s?[а-яё]{3}', re.I)


def is_mix(name):
    return bool(P45 and name and _MIX.search(name.lower().replace('ё', 'е')))


# --- п.3: «за кг» по надписям ---
_LATK = str.maketrans('ABCEHKMOPTXY', 'АВСЕНКМОРТХУ')
_VES = re.compile(r'(?<![А-ЯЁ])В\.?Е\.?С\.?(?![А-ЯЁ])')
# «1КГ» вплотную к слову и типичные ошибки OCR: «Икг», «ikr», «1кr», «ТКГ», «1KF»; не «3КГ»/«ЗКГ» (это фасовка)
_ONEKG = re.compile(r'(?:(?<=[А-ЯЁA-Z])|(?<![0-9А-ЯЁA-Z]))[1ИIТTl]\s?К[ГRF](?![А-ЯЁA-Z])')
_RUBKG = re.compile(r'(?:РУБ|РУ6|РУБ\.|Р\.|₽|Р)\s?/\s?К[ГRF]?(?![А-ЯЁ])|ЦЕНА\s?ЗА\s?1?\s?К[ГRF]|ЗА\s?1\s?К[ГRF]|ЗА\s?КГ(?![А-ЯЁ])')
_ONEKG_TOKEN = re.compile(r'^1\s?К[ГRF]\.?$')


def _up(s):
    return (s or '').upper().replace('Ё', 'Е').translate(_LATK)


def kg_from_text(txt, tokens=()):
    """Надпись «руб/кг» (Магнит), «Цена за 1кг» (Дикси), окошко «1 кг» (Пятёрочка) в тексте самого ценника -> причина или ''."""
    if not P45: return ''
    u = _up(txt)
    m = _RUBKG.search(u)
    if m: return 'на ценнике «%s»' % m.group(0).strip()
    for t in tokens:
        if _ONEKG_TOKEN.match(_up(t).strip()): return 'на ценнике окошко «1 кг»'
    return ''


def kg_from_name(name, vids_in_name=None):
    """«БАНАНЫ ВЕС», «ГРУША КОНФЕРЕНЦИЯ1КГ», «МАНГО спелое Икг» -> причина или ''.
    Защита от слитых ценников: если в названии два разных вида товара (не смесь) — '' («СВЕКЛА1КГ КАРТОФЕЛЬ»)."""
    if not P45 or not name: return ''
    if vids_in_name is not None and len(vids_in_name) > 1 and not is_mix(name): return ''
    u = _up(name)
    if _VES.search(u): return 'в названии «ВЕС» — цена за 1 кг'
    m = _ONEKG.search(u)
    if m: return 'в названии «%s» — цена за 1 кг' % m.group(0).strip()
    return ''


# --- шаг 2 ---
def frov_missing(t):
    """t — ценник экрана (store.Run._tag) или словарь с m_status/cat_doubt/sec. True — нет точной строки ФРОВ (выбрать аналог)."""
    if t.get('sec') == OFF: return False
    st = (t.get('edit') or {}).get('status')
    if st in ('absent',): return False
    return t.get('m_status') == 'check' and not t.get('merged') or bool(t.get('cat_doubt'))


def step2_for_row(r, chain, T=None):
    """Строка Excel/прогресса -> (статус, пояснение, кандидаты) по тем же правилам сопоставления, что экран «Проверить».
    статус: 'есть строка' | 'нет строки' | 'вне шаблонов' | 'слиты'."""
    from fabrika import match as M, store as S
    r2 = M.from_name(dict(r))
    mt = M.match(r2, chain, S.load_dict(), T or M.templates())
    t = dict(m_status=mt['status'], m_item=M.public(mt['item']), analog=mt.get('kind') == 'analog', _r=r2, edit={})
    cd = S.cat_doubt(t) if mt['item'] else ''
    if mt.get('merged'): return 'слиты', mt['why'], mt['cands']
    if mt['status'] == 'check' or cd: return 'нет строки', (cd or mt['why']), mt['cands']
    if mt['status'] == 'outside': return 'вне шаблонов', mt['why'], []
    return 'есть строка', (mt['item'] or {}).get('name', ''), [mt['item']] if mt['item'] else []


# ---------------- патч 46 (правила автора по Дикси, 08.11.2026 23:2x МСК) ----------------
P46 = os.environ.get('TS_P46', '1') != '0'
# «упак / фас / фасованные / упакованные» — признак фасованного товара (у автора: «упакованные или фасованные или фас»)
_PACKED = re.compile(r'(?<![а-яё])(?:упак\w*|фас\w*|расфас\w*)', re.I)


def packed(name):
    """True — в названии есть признак фасованного товара («АПЕЛЬСИНЫ ОТБОРНЫЕ УПАК ВЕС»)."""
    return bool(P46 and name and _PACKED.search(_up(name).lower().replace('ё', 'е')))


def same_name_key(name):
    """ключ «одно и то же название» (регистр, латиница/кириллица, пробелы и знаки не важны)."""
    return re.sub(r'[^0-9а-я]+', '', _up(name).lower().replace('ё', 'е'))


_DATE = re.compile(r'(?<!\d)(\d{2})[./](\d{2})[./](\d{2}|\d{4})(?!\d)')


def tag_date(txt):
    """дата на ценнике (дд.мм.гг / дд.мм.гггг) -> (гггг, мм, дд) или None; невозможные даты («02.21.2025») — None."""
    import datetime
    best = None
    for d, m, y in _DATE.findall(txt or ''):
        y = int(y) + (2000 if len(y) == 2 else 0)
        try: dt = datetime.date(y, int(m), int(d))
        except ValueError: continue
        if not 2020 <= y <= 2035: continue
        best = max(best, dt) if best else dt
    return best


DUP_TXT = 'два ценника с разной ценой — проверить'


# патч 46 (автор 08.11 23:25): «Томаты Фламенко» — строгий сорт. В строку с «Фламенко» идёт только ценник с этим сортом;
# другие томаты — не аналог (не предлагаются), пересчёта веса/фасовки для такой строки нет (цена как на ценнике).
STRICT_SORTS = ('фламенк',)


def strict_sort(row_name):
    """строгий сорт строки ФРОВ («Томаты Черри Фламенко 250г» -> 'фламенк') или ''."""
    if not P46: return ''
    n = (row_name or '').lower().replace('ё', 'е')
    return next((w for w in STRICT_SORTS if w in n), '')


def strict_ok(tag_name, row_name):
    """False — строка строгого сорта, а на ценнике этого сорта нет."""
    w = strict_sort(row_name)
    return not w or w in _up(tag_name).lower().replace('ё', 'е').translate(str.maketrans('aceopxyk', 'асеорхук'))


# --- патч 47 (автор 08.11.2026 23:4x МСК) ---
P47 = os.environ.get('TS_P47', '1') != '0'
# 1) Наша сеть: «-» в пустые ячейки больше НЕ ставится (отмена правила патча 36) — ячейка без цены просто пустая. профиль «код + название» «-1» — без изменений.
# 2) Весовая строка ФРОВ («Картофель вес», «Морковь вес»): голый весовой товар без упаковки; «упак/фас» — другой товар.
#    Фасованный товар допустим только в строку, где есть его отличительное слово («Морковь мытая» ← «МОРКОВЬ МЫТАЯ ФАСОВАННАЯ 1КГ»).
# 3) «СОЦ. ЦЕНА» Дикси — нормальная цена (копейки .29/.49 и т. п. не сомнительны), надпись часто вертикальная — читается поворотом.
_SOC = re.compile(r'[СCс][ОOо0][ЦцU]')
def is_soc(txt): return bool(_SOC.search(txt or ''))
_QUAL_STOP = {'вес', 'весовой', 'весовая', 'весовые', 'кг', 'импорт', 'импортный', 'импортная', 'россия'}
def row_quals(row_name, vid_stems):
    """Отличительные слова строки ФРОВ (кроме вида товара, «вес», чисел): «Морковь мытая» → {'мыт'}."""
    out = set()
    for w in re.findall(r'[а-яё]{3,}', (row_name or '').lower()):
        if w in _QUAL_STOP or any(w.startswith(v) or v.startswith(w[:4]) for v in vid_stems): continue
        out.add(w[:3])
    return out
PACK_OK_QUALS = ('мыт',)   # строка ФРОВ с таким словом («Морковь мытая») — сама про фасованный товар: «мытая фасованная» туда подходит
def pack_ok_row(row_name, tag_name):
    rn, tn = (row_name or '').lower(), (tag_name or '').lower().translate(_LAT2CYR_L)
    return any(q in rn and q in tn for q in PACK_OK_QUALS)
_LAT2CYR_L = str.maketrans('abcehkmoptxy', 'авсенкмортху')
def name_stems(name):
    return {w[:4] for w in re.findall(r'[а-яё]{3,}', (name or '').lower().translate(_LAT2CYR_L))}
def row_words_in_tag(row_name, tag_name, vid):
    """Все слова строки (кроме вида) есть в названии ценника: «Морковь вес» ← «МОРКОВЬ ВЕС», но не «Морковь импорт»."""
    rs = name_stems(row_name) - {vid[:4]} - {w for w in name_stems(row_name) if vid.startswith(w) or w.startswith(vid[:4])}
    return rs <= name_stems(tag_name)
def weight_row(row_name):
    """Явно весовая строка ФРОВ: «Картофель вес», «Морковь вес», «Стебель сельдерея вес.» (правило «самый дешёвый голый весовой»)."""
    return bool(re.search(r'(?<![а-яё])вес(?![а-яё])', (row_name or '').lower()))


# ---- патч 49 (09.11.2026, правило автора): в общую строку («Хурма», «Апельсины», «Кабачки») идёт ценник с базовым названием
# без сорта; ценник с названием сорта («Хурма Шиш Бурун», «Хурма Инжирная», «Monster», «Мини») — другой товар.
# Нет ценника с базовым названием — ячейка пустая, кандидаты на листе «Проверить». Откат: TS_P49=0.
P49 = os.environ.get('TS_P49', '1') != '0'
_CYR2LAT49 = str.maketrans('авсенкмортхуь', 'abcehkmoptxyb')
NEUTRAL49 = ('стар', 'цен', 'скидк', 'акци', 'карт', 'за', 'руб', 'ру6', 'py6', 'pyб', 'вес', 'bec', 'упак', 'фас', 'расфас',
             'отечес', 'сезон', 'спел', 'свеж', 'штук', 'клуб', 'друз', 'зелен', 'global', 'villag', 'vill', 'sel', 'лента', 'fresh', 'магнит',
             'дикси', 'пятер', 'ашан', 'глобус', 'чижик', 'кажд', 'день', 'шт', 'кг', 'kg')


def neutral49(w):
    w = (w or '').lower()
    forms = {w, w.translate(_CYR2LAT49), w.translate(_LAT2CYR_L)}
    if any(re.search(r'карт|kapt|apt', f) for f in forms): return True   # «ПО КАРТЕ» в OCR («HORAPTE»)
    return len(w) <= 2 or bool(re.search(r'\d', w)) or bool(re.fullmatch(r'[иilт1]?[кk][гrг]|ень', w)) or any(f.startswith(n) for f in forms for n in NEUTRAL49)


def generic_row(it):
    """общая строка без сорта: весовая/за кг, сорт пуст, не «мытая» (у «Морковь мытая» свой сорт)."""
    return bool(P49 and it and it.get('unit') == 'кг' and not it.get('sort'))


def sort_words49(row_name, tag_name, words_fn, vid=''):
    """слова сорта на ценнике сверх вида и слов строки (основы после words_fn); [] — базовое название."""
    own = set(words_fn(row_name or '')) | {vid}
    return [w for w in words_fn(tag_name or '') if w not in own and not neutral49(w)]


SORT49 = ('мин', 'черн', 'желт', 'оранж', 'медов', 'короле', 'коктей', 'бэби', 'baby', 'monst', 'инжир')   # сорт у строки с фасовкой («Шампиньоны 300г», «Томаты Черри 250г»)


def p49_extra(it, tag_name, words_fn):
    """слова сорта, из-за которых ценник не идёт в строку: общая строка — любые лишние слова; строка с фасовкой/сортом — только явные сорта (SORT49)."""
    if not P49 or not it: return []
    w = sort_words49(it['name'], tag_name, words_fn, it.get('vid', ''))
    if generic_row(it): return w
    return [x for x in w if x.startswith(SORT49)]
