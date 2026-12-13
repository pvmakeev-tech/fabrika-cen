"""0.3.9.3 патч 15: нормализация названия с ценника — СТМ-бренд и словарь сокращений (templates/abbreviations.json).
Исходный текст OCR (txt, name) не меняется: результат — отдельные поля brand / stm / product и ключ для сопоставления."""
import json, os, re
HERE = os.path.dirname(os.path.abspath(__file__))
_D = None

def _files():
    fs = [os.path.join(HERE, 'templates', 'abbreviations.json')]
    try:
        from fabrika import passport as _PP
        fs.append(os.path.join(_PP.home(), 'abbreviations.json'))
    except Exception: pass
    if os.environ.get('FABRIKA_ABBR'): fs.append(os.environ['FABRIKA_ABBR'])
    return fs

def data(reload=False):
    global _D
    if _D is not None and not reload: return _D
    ab, stm = [], []
    for fn in _files():
        try: d = json.load(open(fn, encoding='utf-8'))
        except (OSError, ValueError): continue
        ab += [a for a in d.get('abbr', []) if a.get('from') and a.get('to')]
        stm += [s for s in d.get('stm', []) if s.get('match') and s.get('brand')]
    ab.sort(key=lambda a: -len(a['from']))
    _D = (ab, stm)
    return _D

def _rx(w):   # слово целиком, без учёта регистра; «2С» ловит и латинскую C
    w = re.escape(w).replace('С', '[СC]').replace('с', '[сc]')
    return re.compile(r'(?<![\wА-Яа-яЁё])' + w + r'(?![\wА-Яа-яЁё])', re.I)

def expand(s, for_match=False):
    """Раскрыть сокращения. for_match=False — keep-сокращения остаются как на ценнике."""
    for a in data()[0]:
        if a.get('keep') and not for_match: continue
        s = _rx(a['from']).sub(a['to'], s)
    return re.sub(r'\s+', ' ', s).strip()

def split_brand(name, chain=''):
    """(бренд, название без бренда, СТМ?)"""
    for s in data()[1]:
        if s.get('chain') and chain and s['chain'] != chain: continue
        m = re.search(s['match'], name, re.I)
        if m: return s['brand'], (name[:m.start()] + ' ' + name[m.end():]).strip(' ,.-/'), True
    return '', name, False

def normalize(r, chain=''):
    nm = r.get('name') or ''
    brand, rest, stm = split_brand(nm, chain)
    out = dict(product=expand(rest))
    if brand: out.update(brand=brand, stm=stm)
    return out
