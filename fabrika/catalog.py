# -*- coding: utf-8 -*-
"""0.3.6: каталог товаров компании (номенклатура ФРОВ) для расчёта цены по весу.

Источник 1 — SQL Server компании (запрос ИТ компании, 02.11.2026), через pyodbc:
    SELECT idItem, nameItem, warehouse_group, ves FROM dbo.olFactRetailProdDim
    WHERE activeStatus IN (1,2,3,4) AND nameItem IN (<sku_list>)
  ves — в кг: вес_г = ves*1000 (ves <= 0 или пусто -> вес неизвестен).
  Подключение — ключи MATCHING_SQL_DRIVER, MATCHING_SQL_SERVER, MATCHING_SQL_DATABASE, MATCHING_SQL_USER,
  MATCHING_SQL_PASSWORD, MATCHING_SQL_TRUST_CERTIFICATE (+ необязательно MATCHING_SQL_TIMEOUT, с).
  Берутся из переменных окружения, иначе из config.json (папка программы или FABRIKA_HOME). Логины не придумываются:
  если ключей нет — SQL просто не используется.
Источник 2 (запасной, например на ноутбуке без доступа к серверу) — файл сопоставления
  catalog_data/mapping.csv: наша строка шаблона -> nameItem ИТ компании и уверенность (точно / вероятно / нет пары);
  вес — из названия nameItem.
pyodbc необязателен: нет модуля, нет сети, ошибка запроса -> программа работает дальше на запасном источнике.
Распознавание ценников этот модуль не трогает."""
import os, re, csv, json, threading

DATA = os.environ.get('FABRIKA_CATALOG_DATA') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'catalog_data')   # своя папка каталога компании
SKU_FILE = os.path.join(DATA, 'sku_list.txt')
MAP_FILE = os.path.join(DATA, 'mapping.csv')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEYS = ('MATCHING_SQL_DRIVER', 'MATCHING_SQL_SERVER', 'MATCHING_SQL_DATABASE', 'MATCHING_SQL_USER',
        'MATCHING_SQL_PASSWORD', 'MATCHING_SQL_TRUST_CERTIFICATE', 'MATCHING_SQL_TIMEOUT')
QUERY = ('SELECT [idItem], [nameItem], [warehouse_group], [ves] FROM [dbo].[olFactRetailProdDim] '
         'WHERE [activeStatus] IN (1,2,3,4) AND [nameItem] IN ({marks})')
_lock = threading.RLock()
_state = None


def norm(s):
    return re.sub(r'\s+', ' ', str(s or '').lower().replace('ё', 'е')).strip()


def grams_of(name):
    """вес из названия: «300г», «0,5 кг», «350гр» -> граммы; нет — None."""
    m = re.search(r'(\d+(?:[.,]\d+)?)\s*(кг|гр|г)(?![а-яa-z])', norm(name))
    if not m: return None
    v = float(m[1].replace(',', '.'))
    return int(round(v * 1000)) if m[2] == 'кг' else int(round(v))


def sku_list(path=SKU_FILE):
    with open(path, encoding='utf-8-sig') as fh:
        return [x.strip() for x in fh if x.strip()]


def sql_config(env=None, files=None):
    """ключи MATCHING_SQL_* : окружение важнее config.json. -> dict (пустой — SQL не настроен)."""
    env = os.environ if env is None else env
    cfg = {}
    for p in files if files is not None else (os.path.join(ROOT, 'config.json'),
                                               os.path.join(os.environ.get('FABRIKA_HOME') or os.path.expanduser('~/FabrikaNeutral'), 'config.json')):
        try:
            with open(p, encoding='utf-8') as fh: j = json.load(fh)
            for k in KEYS:
                if j.get(k) not in (None, ''): cfg[k] = j[k]
        except Exception: pass
    for k in KEYS:
        if env.get(k): cfg[k] = env[k]
    return cfg if cfg.get('MATCHING_SQL_SERVER') and cfg.get('MATCHING_SQL_DATABASE') else {}


def conn_str(cfg):
    p = ['DRIVER={%s}' % str(cfg.get('MATCHING_SQL_DRIVER') or 'ODBC Driver 18 for SQL Server').strip('{}'),
         'SERVER=%s' % cfg['MATCHING_SQL_SERVER'], 'DATABASE=%s' % cfg['MATCHING_SQL_DATABASE']]
    if cfg.get('MATCHING_SQL_USER'):
        p += ['UID=%s' % cfg['MATCHING_SQL_USER'], 'PWD=%s' % (cfg.get('MATCHING_SQL_PASSWORD') or '')]
    else:
        p.append('Trusted_Connection=yes')
    tc = str(cfg.get('MATCHING_SQL_TRUST_CERTIFICATE', '')).lower()
    if tc in ('1', 'true', 'yes', 'да'): p.append('TrustServerCertificate=yes')
    return ';'.join(p) + ';'


def load_catalog_from_sql(cfg=None, names=None, pyodbc=None):
    """-> (dict nameItem_norm -> запись, сообщение). Пустой dict — SQL недоступен (причина в сообщении). Не падает."""
    cfg = sql_config() if cfg is None else cfg
    if not cfg: return {}, 'SQL не настроен (нет MATCHING_SQL_SERVER / MATCHING_SQL_DATABASE)'
    if pyodbc is None:
        try: import pyodbc  # noqa: F811 — необязательный модуль
        except Exception as e: return {}, f'pyodbc не установлен ({type(e).__name__})'
    names = names if names is not None else sku_list()
    if not names: return {}, 'пустой список sku_list'
    try:
        cn = pyodbc.connect(conn_str(cfg), timeout=int(float(cfg.get('MATCHING_SQL_TIMEOUT') or 10)))
        try:
            cur = cn.cursor(); cur.execute(QUERY.format(marks=','.join('?' * len(names))), list(names))
            rows = cur.fetchall()
        finally:
            try: cn.close()
            except Exception: pass
    except Exception as e:
        return {}, f'SQL недоступен: {type(e).__name__}: {str(e)[:160]}'
    out = {}
    for r in rows:
        idi, nm, wg, ves = (r[0], r[1], r[2], r[3]) if not hasattr(r, 'nameItem') else (r.idItem, r.nameItem, r.warehouse_group, r.ves)
        try: v = float(ves) if ves is not None else None
        except (TypeError, ValueError): v = None
        out[norm(nm)] = dict(idItem=idi, nameItem=nm, warehouse_group=wg, ves=v,
                             weight_g=int(round(v * 1000)) if v and v > 0 else None)
    return out, f'SQL: {len(out)} позиций из {len(names)}'


def load_mapping(path=MAP_FILE):
    """наша строка шаблона (norm) -> dict(name_item, conf, weight_g_name, row, note)."""
    out = {}
    with open(path, encoding='utf-8-sig') as fh:
        for r in csv.DictReader(fh, delimiter=';'):
            ours = r.get('Наше название (шаблон ФРОВ)') or ''
            if not ours.strip(): continue
            ni = (r.get('nameItem каталога') or '').strip()
            out[norm(ours)] = dict(ours=ours.strip(), name_item=ni or None, conf=(r.get('Уверенность') or '').strip(),
                                   weight_g_name=grams_of(ni) if ni else None, row=r.get('Строка шаблона'), note=r.get('Примечание') or '')
    return out


def state(reload=False, cfg=None, pyodbc=None):
    """каталог загружается один раз за запуск программы."""
    global _state
    with _lock:
        if _state is None or reload:
            try: mp = load_mapping()
            except Exception as e: mp = {}; merr = f'файл сопоставления не прочитан: {e}'
            else: merr = ''
            sql, msg = load_catalog_from_sql(cfg, pyodbc=pyodbc) if (cfg is None or cfg) else ({}, 'SQL выключен')
            _state = dict(mapping=mp, sql=sql, source='SQL' if sql else 'сопоставление', msg=msg + ('; ' + merr if merr else ''))
        return _state


def info(template_name):
    """что каталог компании знает о нашей строке шаблона -> dict(name_item, conf, weight_g, w_src) или None."""
    S = state(); m = S['mapping'].get(norm(template_name))
    if not m or not m['name_item']: return None
    rec = S['sql'].get(norm(m['name_item']))
    if rec and rec['weight_g']:
        w, src = rec['weight_g'], 'каталог компании (ves = %s кг)' % ('%g' % rec['ves'])
    else:
        w, src = m['weight_g_name'], 'вес из названия в каталоге компании'
    return dict(name_item=m['name_item'], conf=m['conf'], weight_g=w, w_src=src, in_sql=bool(rec), idItem=(rec or {}).get('idItem'))


def our_weight(template_name, template_grams):
    """«наш вес» строки для пересчёта: каталог (только пара «точно») или вес из названия шаблона.
    -> (вес_г или None, откуда, сомнение или '')."""
    c = info(template_name)
    if c and c['conf'] == 'точно' and c['weight_g']:
        return c['weight_g'], c['w_src'] + ' «%s»' % c['name_item'], ''
    doubt = ''
    if c and c['conf'] == 'вероятно':
        if c['weight_g'] and template_grams and c['weight_g'] != template_grams:
            doubt = ('вероятная пара в каталоге компании: «%s» (%d г), у нас в шаблоне %d г — вес каталога НЕ применён, '
                     'проверьте пару' % (c['name_item'], c['weight_g'], template_grams))
        else:
            doubt = 'вероятная пара в каталоге компании: «%s» — проверьте пару' % c['name_item']
    return (template_grams or None), ('вес из названия строки шаблона' if template_grams else ''), doubt
