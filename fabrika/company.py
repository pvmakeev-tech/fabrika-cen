# -*- coding: utf-8 -*-
"""0.3.9.7-neutral: «Профиль компании» — чья это программа. Хранится в папке данных: профиль_компании.json.
Поля: name (название компании), own_label (как называть свою сеть в отчётах; по умолчанию «Наша сеть»),
template (путь к своему шаблону .xlsx; пусто — пример шаблона из программы), chains (сети мониторинга),
dash_empty (ставить «-» в пустую ячейку; по умолчанию НЕТ), formula (пересчёт по весу формулой; да),
two ('min' — меньшая из двух цен с выделением; 'slash' — «большая / меньшая»),
style05 (оформление «жц / нет / цена/вес» на листах «Птица»/«Мясо»; по умолчанию ВЫКЛ)."""
import os, json

DEFAULTS = dict(name='', own_label='Наша сеть', template='', dash_empty=False, formula=True, two='min', style05=False,
                chains=['pyat', 'magnit', 'dixy', 'chizhik', 'lenta', 'auchan', 'globus', 'perek'])
FILE = 'профиль_компании.json'


def path():
    from fabrika import store as S
    return os.path.join(S.home(), FILE)


def get():
    p = dict(DEFAULTS)
    try:
        with open(path(), encoding='utf-8') as f: p.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    if not (p.get('own_label') or '').strip(): p['own_label'] = DEFAULTS['own_label']
    return p


def own_label(): return get()['own_label']


def save(p):
    cur = get(); cur.update({k: v for k, v in (p or {}).items() if k in DEFAULTS})
    if cur.get('two') not in ('min', 'slash'): cur['two'] = 'min'
    cur['dash_empty'] = bool(cur.get('dash_empty')); cur['style05'] = bool(cur.get('style05')); cur['formula'] = cur.get('formula') is not False
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    tmp = path() + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: json.dump(cur, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path()); return cur
