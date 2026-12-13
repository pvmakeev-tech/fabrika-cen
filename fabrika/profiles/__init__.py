# -*- coding: utf-8 -*-
"""Профили выгрузки. Распознавание фото — ОДИН раз, общая база. Выгрузка — по профилю.
Нейтральная версия: один профиль «company» («Профиль компании»): шаблон по умолчанию — пример из программы,
свой шаблон выбирается в «Система → Профиль компании» (fabrika/company.py). Другие форматы можно добавить
json-файлом в эту папку (поля format/columns, как у профиля «код + название»).
edition.json = {"edition": "closed"} — сборка для закрытого контура (без Перекрёстка)."""
import os, json, time

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)


def edition():
    try:
        with open(os.path.join(PKG, 'edition.json'), encoding='utf-8') as f: return json.load(f).get('edition', 'full')
    except Exception: return 'full'


def _load():
    out = {}
    for fn in sorted(os.listdir(HERE), key=lambda f: (f != 'company.json', f)):
        if fn.endswith('.json'):
            with open(os.path.join(HERE, fn), encoding='utf-8') as f: p = json.load(f)
            if edition() == 'closed' and p.get('id') != 'company': continue
            if p['id'] == 'company':
                from fabrika import company as C
                c = C.get(); p.update(title=c.get('name') or 'Профиль компании', chains=c.get('chains') or p['chains'], template=c.get('template') or '', template_status='ready' if c.get('template') else 'not_configured')
            out[p['id']] = p
    return out


def profiles(): return _load()


def get(pid='company'):
    P = _load()
    if pid not in P: raise KeyError(f'профиль «{pid}» в этой версии программы недоступен')
    return P[pid]


def recognition_chains(base):
    """Список сетей распознавания: в сборке для закрытого контура без Перекрёстка."""
    drop = set() if edition() != 'closed' else {'perek'}
    return [k for k in base if k not in drop]


def ready(p):
    """-> (ok, причина). Профиль без настоящего шаблона выгружать нельзя."""
    if p.get('template_status') != 'ready':
        return False, p.get('template_note') or 'шаблон профиля не настроен'
    t = template_path(p)
    if not t or not os.path.exists(t): return False, f'файл шаблона не найден: {t}'
    return True, ''


def template_path(p):
    t = p.get('template') or ''
    return t if not t or os.path.isabs(t) else os.path.join(PKG, t)


def out_dir(p):
    from fabrika.passport import results_root
    d = results_root()
    if p.get('subdir'): d = os.path.join(d, p['subdir'])
    os.makedirs(d, exist_ok=True); return d


def allows_chain(p, chain): return chain in p.get('chains', [])


def history_path(p):
    from fabrika import store as S
    d = os.path.join(S.home(), 'профили', p['id']); os.makedirs(d, exist_ok=True)
    return os.path.join(d, 'история_выгрузок.jsonl')


def log(p, rec):
    rec = dict(rec, profile=p['id'], t=time.strftime('%d.%m.%Y %H:%M:%S'))
    with open(history_path(p), 'a', encoding='utf-8') as f: f.write(json.dumps(rec, ensure_ascii=False) + '\n')


def history(p):
    try: return [json.loads(l) for l in open(history_path(p), encoding='utf-8') if l.strip()]
    except FileNotFoundError: return []


def camel(n):
    """«АпельсиныОтборныеВес» -> «Апельсины Отборные Вес»; «[П] АнанасыГолдВес» -> «Ананасы Голд Вес» (метка [П] — в примечание Специалисту)."""
    import re
    n = re.sub(r'^\s*\[П\]\s*', '', n)
    n = re.sub(r'(?<=[а-яёa-z])(?=[А-ЯЁA-Z])', ' ', n)
    n = re.sub(r'(?<=[а-яА-ЯёЁ])(?=\d)|(?<=\d)(?=[а-яА-ЯёЁ]{2})', ' ', n)
    n = re.sub(r'\bвес\.?$|\bВес\.?$', 'вес', n)
    return n.strip()


def do_fill(pid, excel, path, column=None, chain=None):
    """Выгрузка в профиль. «Профиль компании» -> fill.fill() по шапке файла (правила — из company.py)."""
    from fabrika import fill as F
    if pid == 'default': pid = 'company'   # старое имя профиля
    p = get(pid)
    ok, why = ready(p) if pid != 'company' else (True, '')
    if not ok: return dict(ok=False, profile=pid, msg=f'Выгрузка для «{p["title"]}» недоступна: {why}')
    if chain and not allows_chain(p, chain):
        return dict(ok=False, profile=pid, msg=f'Сеть запуска не входит в профиль «{p["title"]}» — в его файл не выгружается.')
    if column:
        st = F.column_status(column)
        if st['engine'] and not allows_chain(p, st['engine']):
            return dict(ok=False, profile=pid, msg=f'Столбец «{column}» не относится к сетям профиля «{p["title"]}».')
    if pid == 'company':
        r = F.fill(excel, path, column, chain)
    else:
        fm = dict(p.get('format') or {}); fm['out_dir'] = out_dir(p)
        if fm.get('name_fix') == 'camel': fm['name_fix'] = camel
        if not column and chain: column = (p.get('columns') or {}).get(chain)
        if not column: return dict(ok=False, profile=pid, msg=f'Не понял, какая сеть в запуске — выберите столбец сети')
        r = F.fill(excel, path, column, chain, fmt=fm)
    if r.get('ok'): log(p, dict(path=r.get('path'), col=r.get('col'), filled=r.get('filled'), src=r.get('src')))
    return dict(r, profile=pid)
