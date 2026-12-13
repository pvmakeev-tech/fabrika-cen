# -*- coding: utf-8 -*-
"""Авторазброс фото по группам мониторинга визита (Овощи, Фрукты, Грибы, Зелень, Птица; неясные — «Проверить»).
Соответствие «товар -> группа мониторинга» лежит в sections.json (редактируемый файл рядом с этим модулем).
Порядок выбора группы мониторинга фото: --section > подпапка с названием группы мониторинга > авто по названию товара на главном ценнике."""
import os, re, json, shutil, difflib, unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CFG = os.path.join(HERE, 'sections.json')
LAT = str.maketrans('ABCEHKMOPTXYaceopxyb', 'АВСЕНКМОРТХУасеорхуь')
PACK = re.compile(r'\d+[.,]?\d*\s?(кг|г|гр|мл|л|шт)\b\.?')
MARK = '.fabrika_sections'
OFF_DIR = 'Другое'
FILLER = {'вес', 'весовой', 'весовые', 'весовая', 'фас', 'фасов', 'охл', 'пакет', 'лоток', 'мск', 'шт', 'кг', 'г', 'гр', 'уп'}

def core_name(n):
    """Для сравнения с шаблоном: без «вес», «пакет», «охл» и т. п."""
    return ' '.join(w for w in n.split() if w not in FILLER and not w.isdigit())

def norm(s):
    s = (s or '').replace('Ё', 'Е').replace('ё', 'е')
    out = []
    for w in re.split(r'\s+', s):
        if re.search('[А-Яа-я]', w) and re.search('[A-Za-z]', w): w = w.translate(LAT)
        out.append(w)
    s = ' '.join(out).lower()
    s = re.sub(r'[^а-яa-z0-9 ]+', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()

class Sections:
    def __init__(self, path=None):
        self.path = path or DEFAULT_CFG
        c = json.load(open(self.path, encoding='utf-8'))
        self.cfg = c
        self.names = list(c['sections']); self.fallback = c.get('fallback', 'Проверить')
        self.off = c.get('off_visit', 'Другое')  # молочка, яйца, бакалея… — не наши группы мониторинга: не проверяются, откладываются на будущее
        self.ratio = float(c.get('template_min_ratio', 0.8))
        self.maxpos = int(c.get('max_word_pos', 3)); self.fill = set(c.get('filling_words', []))
        def K(k): return norm(k) + (' ' if k.endswith(' ') else '')  # пробел в конце = целое слово
        st = []  # (стем, тип, группа мониторинга)
        for sec, ks in c.get('keywords', {}).items():
            st += [(K(k), 'kw', sec) for k in ks]
        for sec, ks in c.get('weak', {}).items():
            st += [(K(k), 'weak', sec) for k in ks]
        st += [(K(k), 'excl', None) for k in c.get('exclude', [])]
        self.stems = [s for s in st if s[0]]
        self.exa = [K(k) for k in c.get('exclude_anywhere', []) if K(k)]
        self.soft = [K(k) for k in c.get('exclude_soft', []) if K(k)]  # бренд/признак: не отменяет явное ключевое слово в начале названия
        self.strong = sorted({s[0].strip() for s in self.stems if s[1] == 'kw' and len(s[0].strip()) >= 4}, key=len, reverse=True)
        self.items = [(core_name(norm(PACK.sub(' ', i['name'].lower()))), i['section'], i['name']) for i in c.get('template_items', [])]
        al = {k.lower().replace('ё', 'е'): v for k, v in c.get('folder_aliases', {}).items()}
        for n in self.names + [self.off, self.fallback]: al.setdefault(n.lower().replace('ё', 'е'), n)
        self.aliases = al

    def folder_section(self, name):
        name = unicodedata.normalize('NFC', name)  # macOS может хранить «й/ё» в имени папки в разложенном виде
        return self.aliases.get(name.strip().lower().replace('ё', 'е'))

    def classify_name(self, name, pack=''):
        """-> (группа мониторинга или None, основание). None = не определено («Проверить»)."""
        name = unicodedata.normalize('NFC', name or '')
        sec, why = self._classify(name)
        if sec and sec != 'Птица' and re.search(r'\d\s?(мл|л)\b', ((name or '') + ' ' + (pack or '')).lower()):
            return None, f'возможно {sec}, но объём в мл/л — напиток или жидкость, проверить'
        jw = self.cfg.get('jar_weight_g')
        if sec in ('Овощи', 'Фрукты', 'Грибы') and jw:
            for m in re.finditer(r'(\d{3})\s?(г|гр)\b', ((name or '') + ' ' + (pack or '')).lower()):
                g = int(m.group(1))
                if jw['min'] <= g <= jw['max'] and g % jw.get('except_multiple_of', 100):
                    return None, f'возможно {sec}, но {jw["why"]} ({g} г)'
        return sec, why

    def _classify(self, name):
        try:   # патч 45 п.5: «Томаты Бычье/Горячее сердце» — сорт томатов, не «Птица»
            from fabrika import steps as _ST; name = _ST.strip_variety(name or '')
        except Exception: pass
        n = norm(PACK.sub(' ', (name or '').lower()))
        if len(re.findall('[а-я]', n)) < 3: return None, 'название не прочитано'
        # 1) похожий товар из шаблона расчёта цены
        best = (0, None, None); cn = core_name(n)
        for it, sec, orig in self.items:
            r = difflib.SequenceMatcher(None, cn, it).ratio()
            if r > best[0]: best = (r, sec, orig)
        if best[0] >= self.ratio:
            return best[1], f'шаблон: «{best[2]}» (сходство {best[0]:.2f})'
        # 2) ключевые слова: самое раннее слово названия; при нескольких ключах на одном месте — самый длинный
        words = n.split(); weak = None
        padded = ' ' + n + ' '
        for k in self.exa:
            if (' ' + k) in padded:
                return None, f'не свежий товар / не из групп мониторинга визита («{k.strip()}»)'
        soft = next((k for k in self.soft if (' ' + k) in padded), None)
        if soft:
            first = [s for s in self.stems if (' '.join(words) + ' ').startswith(s[0]) and s[1] == 'kw']
            if not first:
                return None, f'не из групп мониторинга визита («{soft.strip()}», ключевого слова в начале нет)'
        for i in range(len(words)):
            tail = ' '.join(words[i:]) + ' '
            hits = [s for s in self.stems if tail.startswith(s[0])]
            if not hits: continue
            stem, typ, sec = max(hits, key=lambda s: len(s[0]))
            if typ == 'excl':
                return None, f'не из групп мониторинга визита (слово «{words[i]}»)'
            if typ == 'kw':
                if i > 0 and words[i - 1] in self.fill:  # «пирог с капустой», «слойка с вишней» — это начинка
                    return None, f'«{words[i - 1]} {words[i]}» — начинка/вкус, не свежий товар'
                if i > self.maxpos:
                    return None, f'ключевое слово «{stem.strip()}» далеко от начала названия — проверить'
                return sec, f'ключевое слово «{stem.strip()}»'
            if weak is None: weak = (sec, stem)
        if weak:
            return None, f'возможно {weak[0]} (только прилагательное «{weak[1]}»)'
        glued = next((k for k in self.strong if k in n.replace(' ', '')), None)
        if glued:  # «ЛУКШАЛОТ», «ФЕИХОАВЕС» — слово склеено распознаванием
            sec = next(s[2] for s in self.stems if s[0].strip() == glued and s[1] == 'kw')
            return None, f'возможно {sec} (слово «{glued}» внутри склеенного текста)'
        return None, 'нет ключевых слов групп мониторинга'

    def kind(self, r, sw):
        """Тип ценника: ours (наша группа), doubt (возможно наша), other (прочитан, не наш), unread."""
        sc, why = sw
        if sc: return 'ours'
        if why.startswith(('возможно', 'ключевое слово')): return 'doubt'
        if why.startswith(('не свежий', 'не из групп', '«')): return 'other'
        words = [x for x in norm(r.get('name', '')).split() if len(x) >= 4 and re.search('[а-я]', x)]
        if why.startswith('нет ключевых слов') and len(words) >= 2: return 'other'
        return 'unread'

    def classify_photo(self, res, W=None, H=None):
        """res: ценники кадра. Главный — самый крупный по высоте цены; при близких (±15%) — ближе к центру кадра.
        Итог: группа мониторинга; «Другое» — на фото только не наши товары (молочка, яйца, бакалея…, не проверяются);
        «Проверить» — сомнение в наших группах или группу не определить вовсе.
        -> (группа мониторинга, основание, примечание, группы мониторинга по ценникам)"""
        if not res: return self.fallback, 'на фото не найдено ценников — группу не определить', '', []
        per = [self.classify_name(r.get('name', ''), r.get('pack', '')) for r in res]
        K = [self.kind(r, sw) for r, sw in zip(res, per)]
        def h(r): return r['pbox'][3] - r['pbox'][1]
        hmax = max(h(r) for r in res)
        cx = (W or 0) / 2; cy = (H or 0) / 2
        big = [i for i, r in enumerate(res) if h(r) >= 0.85 * hmax]
        main = min(big, key=lambda i: abs((res[i]['pbox'][0] + res[i]['pbox'][2]) / 2 - cx) + abs((res[i]['pbox'][1] + res[i]['pbox'][3]) / 2 - cy)) if W else big[0]
        known = sorted({s for s, _ in per if s})
        note = 'группы мониторинга смешаны: ' + ', '.join(known) if len(known) > 1 else ''
        n_ours, n_doubt, n_other = K.count('ours'), K.count('doubt'), K.count('other')
        sec, why = per[main]
        P = f'главный ценник ({res[main].get("price") or "?"}): '
        if K[main] == 'ours':
            if n_other > n_ours + n_doubt:  # полка консервов/бакалеи с отдельными «перец», «томаты»
                return self.fallback, (f'главный ценник — {sec} ({why}), но на фото больше не наших товаров '
                                       f'({n_other} из {len(res)}: консервы, соусы и т. п.) — проверить'), note, per
            return sec, P + why, note, per
        weak_rest = all(k in ('ours', 'unread') or w.startswith('нет ключевых слов') for k, (_, w) in zip(K, per))
        if len(known) == 1 and n_doubt == 0 and weak_rest and (n_ours >= 2 or K[main] == 'unread' or why.startswith('нет ключевых слов')):
            return known[0], f'главный ценник не определён ({why}); по остальным ценникам кадра ({known[0]}: {n_ours} шт.)', note, per
        if n_ours or n_doubt:
            what = ', '.join(known) or 'возможно наши'
            return self.fallback, P + why + f'; на фото есть товары наших групп мониторинга ({what}) — проверить', note, per
        if n_other and (K[main] == 'other' or n_other >= len(res) / 2):
            return self.off, 'не из групп мониторинга визита (молочка, яйца, бакалея, напитки…): ' + P + why, note, per
        return self.fallback, P + why + ' — группу мониторинга не определить', note, per

def place(files_sections, out, mode='copy'):
    """Копирует (или жёстко связывает) фото в <out>/Группы мониторинга/<группа мониторинга>/. Исходники не трогаются.
    Папка Группы мониторинга пересобирается заново при каждом запуске (только если её создала программа)."""
    root = os.path.join(out, 'Группы мониторинга')
    od = os.path.join(out, OFF_DIR)
    if os.path.isdir(od) and os.path.exists(os.path.join(od, MARK)): shutil.rmtree(od)
    if os.path.isdir(root):
        if os.path.exists(os.path.join(root, MARK)): shutil.rmtree(root)
        else: raise SystemExit(f'Папка {root} создана не программой — переименуйте её, чтобы не потерять файлы')
    os.makedirs(root); open(os.path.join(root, MARK), 'w').write('папка создана «Фабрикой цен», пересобирается при каждом запуске\n')
    used = set(); n_link = n_copy = 0; placed = {}
    for src, sec in files_sections:
        d = os.path.join(out, sec) if sec == OFF_DIR else os.path.join(root, sec)
        if sec == OFF_DIR and not os.path.exists(os.path.join(d, MARK)):
            if os.path.isdir(d): shutil.rmtree(d) if os.path.exists(os.path.join(d, MARK)) else None
            os.makedirs(d, exist_ok=True); open(os.path.join(d, MARK), 'w').write('не наши группы мониторинга (молочка, яйца, бакалея…): отложено на будущее\n')
        os.makedirs(d, exist_ok=True)
        base = os.path.basename(src); dst = os.path.join(d, base); k = 2
        while dst in used or os.path.exists(dst):
            b, e = os.path.splitext(base); dst = os.path.join(d, f'{b}_{k}{e}'); k += 1
        used.add(dst)
        try:
            if mode != 'link': raise OSError
            os.link(src, dst); n_link += 1
        except OSError:
            shutil.copy2(src, dst); n_copy += 1
        placed[src] = dst
    return placed, n_link, n_copy
