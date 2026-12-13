# -*- coding: utf-8 -*-
"""Данные экранов 0.3.0: запуски, ценники запуска, правки «Проверить», заметки, миниатюры, справочник соответствий, сводка.
Всё хранится в файлах рядом с результатом (Результат_распознавания/проверка.json) и в ~/FabrikaNeutral/.
Цифры берутся только из распознавания и из того, что ввёл Специалист."""
from fabrika import steps as _ST   # патч 45
from fabrika import geom as G_
import os, json, time, glob, base64, io, hashlib, threading
from PIL import Image, ImageOps
try:
    import pillow_heif; pillow_heif.register_heif_opener()
except Exception:
    pass
from fabrika import match as M
from fabrika import weightrule as WR, catalog as CAT   # 0.3.6
from fabrika.rules import final, two_prices, two_note, f as num

RES = 'Результат_распознавания'
_lock = threading.RLock()


def home():
    h = os.environ.get('FABRIKA_HOME') or os.path.expanduser('~/FabrikaNeutral')
    os.makedirs(h, exist_ok=True); return h


def _jload(p, d):
    try:
        with open(p, encoding='utf-8') as fh: return json.load(fh)
    except Exception: return d


def _jsave(p, v):
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh: json.dump(v, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


# ---------- запуски ----------
def runs_file(): return os.path.join(home(), 'запуски.json')


def register_run(out_dir, chain, source=''):
    with _lock:
        L = [x for x in _jload(runs_file(), []) if x.get('out') != out_dir]
        L.append(dict(out=out_dir, chain=chain, source=source, date=time.strftime('%d.%m.%Y %H:%M')))
        _jsave(runs_file(), L)


def list_runs():
    L = [x for x in _jload(runs_file(), []) if os.path.exists(os.path.join(x['out'], 'progress.jsonl'))]
    known = {x['out'] for x in L}
    for p in glob.glob(os.path.join(home(), 'Фото', '**', RES, 'progress.jsonl'), recursive=True) + \
             glob.glob(os.path.join(home(), 'Запуски', '*', 'progress.jsonl')):
        o = os.path.dirname(p)
        if o not in known:
            L.append(dict(out=o, chain='', source='', date=time.strftime('%d.%m.%Y %H:%M', time.localtime(os.path.getmtime(p)))))
    out = []
    for x in L:
        ed = _jload(os.path.join(x['out'], 'проверка.json'), {}).get('chain')
        from fabrika import passport as PP
        pas = PP.load(x['out']) or {}
        out.append(dict(x, chain=x.get('chain') or pas.get('chain') or ed or 'dixy',
                        photos=pas.get('photos_dir') or os.path.dirname(x['out']),
                        name=pas.get('name') or (os.path.basename(x['out']) if os.path.basename(os.path.dirname(x['out'])) == 'Запуски' else os.path.basename(os.path.dirname(x['out']))),
                        excel=PP.find_excel(x['out']), passport=pas))
    return sorted(out, key=lambda x: os.path.getmtime(os.path.join(x['out'], 'progress.jsonl')), reverse=True)


# ---------- один запуск ----------
class Run:
    def __init__(self, out_dir, chain='dixy', T=None):
        self.out = out_dir; self.chain = chain; self.T = T or M.templates()
        self.edits_path = os.path.join(out_dir, 'проверка.json')
        self.ed = _jload(self.edits_path, {})
        self.ed.setdefault('tags', {}); self.ed['chain'] = chain
        self.recs = []
        from fabrika import geom as G
        for l in open(os.path.join(out_dir, 'progress.jsonl'), encoding='utf-8'):
            try: self.recs.append(G.apply(json.loads(l)))
            except Exception: pass
        seen = {}
        for d in self.recs: seen[d['file']] = d  # последняя запись по файлу
        self.recs = [d for d in seen.values() if not d.get('dup')]
        self.secs = self._sections()
        self.dic = load_dict()
        self.tags = []
        for d in self.recs:
            res = d.get('res', [])
            old_xl = getattr(self, '_xlcnt', {}).get(os.path.basename(d['file']), 0) > len(res)   # Excel старого прогона ещё с пропущенными (патч 10)
            for i, r in enumerate(res):
                self.tags.append(self._tag(d, r.get('j', i), r, r.get('j', i) if old_xl else i))
        self._dup_pass()   # патч 46 п.3

    def _sections(self):
        from fabrika.passport import find_excel
        x = find_excel(self.out); m = {}; self._xlcnt = {}
        try:
            import openpyxl
            wb = openpyxl.load_workbook(x, read_only=True); cnt = self._xlcnt
            for sh in ('Ценники', 'Другое'):
                if sh not in wb.sheetnames: continue
                it = wb[sh].iter_rows(values_only=True); h = [str(v or '') for v in next(it)]
                fi = h.index('Файл') if 'Файл' in h else 1
                gi = next((i for i, x in enumerate(h) if x in ('Группа мониторинга', 'Секция')), 2)
                for row in it:
                    f = row[fi]; k = cnt.get(f, 0); cnt[f] = k + 1
                    m[(f, k)] = row[gi] or ''
        except Exception: pass
        return m

    def _tag(self, d, j, r, i=None):
        tid = f"{d.get('hash', d['frame'])[:12]}:{j}"
        e = self.ed['tags'].get(tid, {})
        r = M.from_name(r)   # «1КГ», «5ООГ», «1ШТ» в названии, если поля не прочитаны
        if r.get('unit100'):   # патч 20: старые запуски с «×10» — пересчёт не используем, ценник в «Проверить»
            r = dict(r, per_kg='', check=True, flags=[f if not f.startswith('цена за 100 г') else 'цена за 100 г' for f in r.get('flags', [])])
        mt = M.match(r, self.chain, self.dic, self.T)
        fin = final(r)
        t = dict(id=tid, file=os.path.basename(d['file']), path=d['file'], frame=d['frame'], j=j,
                 sec=self.secs.get((os.path.basename(d['file']), j if i is None else i), ''), name=r.get('name', ''),
                 price=num(r.get('price')), old=num(r.get('old')), card=num(r.get('card_price')), final=fin,
                 two=two_prices(r), two_note=two_note(r) if two_prices(r) else '', unit=r.get('unit', ''), per_kg=num(r.get('per_kg')),
                 pack=r.get('pack', ''), mech=r.get('mech', ''), multi=r.get('multi', ''), flags=r.get('flags', []),
                 check=bool(r.get('check')), conf=r.get('conf'), box=r.get('box'), pbox=r.get('pbox'),
                 m_status=mt['status'], m_why=mt['why'], m_item=M.public(mt['item']), m_cands=[M.public(c) for c in mt['cands']],
                 m_price=mt['price'], analog=mt.get('kind') == 'analog', edit=e, _r=r, merged=bool(mt.get('merged')))
        # правка Специалиста поверх распознанного
        if e.get('row'):
            it = next((x for tt in self.T.values() for x in tt.rows if x['tpl'] == e['row']['tpl'] and x['row'] == e['row']['row']), None)
            an = e.get('kind') == 'analog'
            if it: t.update(m_status='manual', m_item=M.public(it), analog=an, m_why='аналог — выбрал Специалист' if an else 'точное совпадение — выбрал Специалист')
        elif e.get('row') is False:
            t.update(m_status='outside', m_item=None, m_why='Специалист: товара нет в шаблонах')
        t['cat_doubt'] = cat_doubt(t)   # 0.3.6: «вероятная» пара каталога компании — в «Проверить», вес каталога не применяется
        if t['m_status'] in ('manual', 'outside'): t['merged'] = False
        t['eff'] = self.effective(t)
        t['frov'] = self.in_frov(t)   # патч 45: шаг 2 — «нет строки ФРОВ / выбрать аналог»
        t['queue'] = self.in_queue(t)
        t['why'] = reasons(t)
        return t

    def _dup_pass(self):
        """Патч 46 п.3 (автор 08.11): один и тот же товар (одинаковое название, та же строка ФРОВ), два ценника с разной ценой.
        Даты видны на всех и одна позже — берётся ценник с более поздней датой (остальные помечены, в «Проверить» не идут).
        Иначе — все такие ценники в «Проверить» с пометкой «два ценника с разной ценой — проверить» (обе цены и фото); ячейку fill не заполняет."""
        if not _ST.P46: return
        G = {}
        for t in self.tags:
            t.pop('dup_price', None); t.pop('dup_older', None)
            if t.get('sec') == 'Другое' or not t.get('m_item') or t['m_status'] not in ('auto', 'dict', 'manual'): continue
            if t['edit'].get('status') == 'absent' or t.get('final') is None: continue
            G.setdefault((t['m_item'].get('tpl'), t['m_item'].get('row'), _ST.same_name_key(t['name'])), []).append(t)
        for L in G.values():
            if len(L) < 2 or len({round(float(t['final']), 2) for t in L}) < 2: continue
            dates = [_ST.tag_date(t['_r'].get('txt', '')) for t in L]
            if all(dates) and sorted(dates)[-1] != sorted(dates)[-2]:
                last = max(dates)
                for t, dt in zip(L, dates):
                    if dt != last: t['dup_older'] = f'на ценнике дата {dt:%d.%m.%Y}, есть ценник с более поздней датой {last:%d.%m.%Y} — не берём'
                continue
            txt = _ST.DUP_TXT + ': ' + '; '.join(f"{float(t['final']):.2f} ({t['file']})" for t in L) + (' — дата на ценнике не видна' if not any(dates) else (' — дата видна не на всех ценниках' if not all(dates) else ' — даты на ценниках одинаковые'))
            for t in L:
                t['dup_price'] = txt
                if t['edit'].get('status') in ('ok', 'fixed', 'absent', 'second'): continue
                t['queue'] = True
                t['why'] = [w for w in t['why'] if w.get('s') != '? две цены'] + [dict(s='? две цены', t=txt, f='price')]

    def effective(self, t):
        """итог для файла переоценки в единице строки шаблона (или итог за 1 ед.)."""
        e = t['edit']; r = dict(t['_r'])
        if e.get('price') is not None: r['price'] = e['price']
        if e.get('card') is not None: r['card_price'] = e['card']
        if e.get('per_kg') is not None: r['per_kg'] = e['per_kg']; r['unit'] = r.get('unit') or '1 кг'
        if e.get('old') is not None: r['old'] = e['old']
        if e.get('mech') is not None: r['mech'] = e['mech']
        unit = (t['m_item'] or {}).get('unit')
        two = two_prices(r)
        nm = (t['m_item'] or {}).get('name')
        if nm and _ST.strict_sort(nm):   # патч 46: строгий сорт (Фламенко) — цена как на ценнике, без пересчёта веса/фасовки
            return dict(value=final(r) if unit != 'кг' else (num(r.get('per_kg')) if r.get('unit') else None), two=two, note=two_note(r) if two else '', unit=unit, strict=True)
        if nm and M.PR.rule(nm):   # позиция из образца 28.10 с формулой: другая фасовка -> формула в ячейке
            f = M.formula_for(nm, M.tag_attrs(r), final(r), num(r.get('per_kg')) if r.get('unit') else None)
            if f:
                return dict(value=f['value'], formula=f['formula'], formula_how=f['how'], two=two, note=two_note(r) if two else '', unit=unit)
        elif nm and unit == 'уп':   # 0.3.6: другая фасовка у любой строки-упаковки — пересчёт по весу
            a = M.tag_attrs(r)
            if a['unit'] == 'уп' and a['grams']:
                f = WR.make(nm, (t['m_item'] or {}).get('grams'), final(r), a['grams'])
                if f:
                    return dict(value=f['value'], formula=f['formula'], formula_how=f['how'], two=two, note=two_note(r) if two else '', unit=unit, wrule=True)
        if unit == 'кг':
            v = num(r.get('per_kg')) if r.get('unit') else None
        else:
            v = final(r)
        return dict(value=v, two=two, note=two_note(r) if two else '', unit=unit)

    def in_queue(self, t):
        st = t['edit'].get('status')
        if st in ('ok', 'fixed', 'absent', 'second'): return False
        if t.get('sec') == 'Другое': return False  # не наши группы мониторинга — отложено, не проверяем
        if _ST.P45:   # патч 45 (автор 08.11): «Проверить» — только проблемы чтения ценника (и слитые ценники); нет строки ФРОВ — шаг 2
            return bool(t['check']) or bool(t.get('merged'))
        return t['check'] or t['m_status'] == 'check' or bool(t.get('cat_doubt'))

    def in_frov(self, t):
        """патч 45, шаг 2: ценник прочитан, точной строки ФРОВ нет (или пара каталога «вероятная») — выбрать аналог."""
        if not _ST.P45: return False
        if t['edit'].get('status') in ('ok', 'fixed', 'absent'): return False
        return _ST.frov_missing(t)

    # ---- API для экранов ----
    def public(self, t):
        return {k: v for k, v in t.items() if not k.startswith('_')}

    def summary(self):
        T = self.tags
        st = [t['edit'].get('status') for t in T]
        return dict(photos=len(self.recs), tags=len(T), queue=sum(t['queue'] for t in T),
                    checked=st.count('ok') + st.count('fixed'), ok=st.count('ok'), fixed=st.count('fixed'), skip=st.count('skip'),
                    absent=st.count('absent'), second=st.count('second'), notes=sum(1 for t in T if t['edit'].get('note')),
                    auto=sum(t['m_status'] == 'auto' for t in T), dict=sum(t['m_status'] == 'dict' for t in T),
                    manual=sum(t['m_status'] == 'manual' for t in T), outside=sum(t['m_status'] == 'outside' for t in T),
                    m_check=sum(t['m_status'] == 'check' for t in T), two=sum(t['two'] for t in T),
                    flagged=sum(t['check'] for t in T), errors=sum(1 for d in self.recs if d.get('error')),
                    frov=sum(bool(t.get('frov')) for t in T),   # патч 45: «нет строки ФРОВ / выбрать аналог»
                    doubt=sum(bool(t['queue']) for t in T),    # патч 45: сомнительные чтения (= «Проверить»)
                    skipped=sum(G_.skipped(d) for d in self.recs if isinstance(d, dict)))

    def save_edit(self, tid, data):
        with _lock:
            e = self.ed['tags'].setdefault(tid, {})
            for k, v in data.items():
                if v is None and k in e: e.pop(k)
                elif v is not None: e[k] = v
            e['when'] = time.strftime('%d.%m.%Y %H:%M')
            _jsave(self.edits_path, self.ed)
            t = next(x for x in self.tags if x['id'] == tid)
            if data.get('status') != 'skip': journal(self, t, data)
            if 'row' in data:  # выбор строки -> справочник соответствий
                remember(self.chain, t['name'], data['row'], data.get('kind') or 'exact')
            i = self.tags.index(t)
            self.dic = load_dict()
            d = next(x for x in self.recs if os.path.basename(x['file']) == t['file'])
            self.tags[i] = self._tag(d, t['j'], t['_r'])
            self._dup_pass()   # патч 46 п.3
            return self.tags[i]


    def rebuild_excel(self):
        """Пересобрать Excel запуска с правками Специалиста и обновить копию в «Фабрика цен — результаты»."""
        from fabrika import passport as PP
        from fabrika.export import export
        from fabrika import geom as G
        g = _jload(os.path.join(self.out, 'группы.json'), None)
        pas = PP.load(self.out)
        if not g or not pas: return dict(ok=False, msg='запуск старой версии (0.2.x): правки учитываются при заполнении файла, но Excel запуска не пересобирается')
        # счётчики паспорта — по текущему правилу «только целые ценники» (после обновления программы могли измениться)
        R = [d for d in self.recs if isinstance(d, dict)]
        nx = {}
        for d in R:
            for x in d.get('excluded', []): nx[x['why']] = nx.get(x['why'], 0) + 1
        pas.update(tags=sum(len(d.get('res', [])) for d in R), tags_check=sum(1 for d in R for r in d.get('res', []) if r.get('check')),
                   not_taken=sum(nx.values()), not_taken_by=nx, skipped_unreadable=sum(G.skipped(d) for d in R))
        with _lock:
            xl = os.path.join(self.out, pas['excel'])
            tmp = os.path.join(self.out, '.пересборка.xlsx')
            export(os.path.join(self.out, 'progress.jsonl'), tmp, {p: tuple(v) for p, v in g['secmap'].items()}, g['meta'], g['files'],
                   passport=pas, edits=self.ed.get('tags', {}))
            os.replace(tmp, xl)
            try: pas['excel_copy'] = PP.publish(xl, pas)
            except OSError as e: return dict(ok=False, msg=f'Excel обновлён в рабочей папке, но копия на рабочем столе не записалась: {e}')
            json.dump(pas, open(os.path.join(self.out, 'паспорт.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        return dict(ok=True, path=pas['excel_copy'] or xl, when=time.strftime('%H:%M:%S'))


# ---------- почему ценник спорный ----------
_R = [  # (кусок флага, короткая метка, поле на ценнике)
    ('название не прочитано', '? название', 'name'), ('копейки', '? цена', 'price'), ('первая цифра', '? цена', 'price'),
    ('цена вне диапазона', '? цена', 'price'), ('рядом ещё крупное число', '? цена', 'price'), ('старая цена', '? скидка', 'old'),
    ('акция без второй цены', '? скидка', 'old'), ('скидка', '? скидка', 'old'), ('мультипак', '? мультипак', 'mech'),
    ('цена за 100 г', '? вес/ед.', 'unit'), ('соседний ценник', '? два ценника', 'box'), ('у края кадра', '? край кадра', 'box')]


def cat_doubt(t):
    """0.3.6: строка шаблона в каталоге компании сопоставлена только «вероятно» -> текст сомнения (с ценой, если пара верна), иначе ''."""
    it = t.get('m_item')
    if not it or t['m_status'] not in ('auto', 'dict', 'manual') or t.get('analog'): return ''
    try: W, _, d = CAT.our_weight(it['name'], it.get('grams'))
    except Exception: return ''
    if not d: return ''
    c = CAT.info(it['name']) or {}
    r = t['_r']; a = M.tag_attrs(r); P = a['grams'] if a['unit'] == 'уп' else None
    if c.get('weight_g') and P and final(r) is not None and c['weight_g'] != P:
        d += '; если пара верна: %.2f × %s / %s = %.2f ₽' % (final(r), c['weight_g'], P, final(r) * c['weight_g'] / P)
    return d


def reasons(t):
    out = []
    if t['price'] is None: out.append(dict(s='? цена', t='цена не прочитана', f='price'))
    if not t['name']: out.append(dict(s='? название', t='название не прочитано', f='name'))
    for fl in t['flags']:
        for k, s, f in _R:
            if k in fl:
                if not any(o['t'] == fl for o in out): out.append(dict(s=s, t=fl, f=f))
                break
        else: out.append(dict(s='? ' + fl[:14], t=fl, f='box'))
    if t.get('cat_doubt'): out.append(dict(s='? пара каталога', t=t['cat_doubt'], f='name', m=True, **({'step': 2} if _ST.P45 else {})))
    if t['m_status'] == 'check' and _ST.P45 and not t.get('merged'):
        out.append(dict(s='нет строки ФРОВ', t=_ST.NOFROV + (': ' + t['m_why'] if t.get('m_why') else ''), f='name', m=True, step=2))
    elif t['m_status'] == 'check': out.append(dict(s='? сопоставление', t='нет точной строки в файле переоценки' if 'точного' in (t['m_why'] or '') else (t['m_why'] or 'несколько похожих строк'), f='name', m=True))
    seen, res = set(), []
    for o in out:
        if (o['s'], o['t']) not in seen: seen.add((o['s'], o['t'])); res.append(o)
    return res


def field_box(t, field):
    """Где на фото поле, которое не прочиталось (в координатах фото). Приблизительно: по рамке цены и рамке ценника."""
    b, p = t.get('box'), t.get('pbox')
    if not b: return None
    x0, y0, x1, y1 = b
    if field == 'price' and p: return p
    if field == 'price': return [x0, y0 + (y1 - y0) * 0.35, x1, y1]
    if field == 'name': return [x0, y0, x1, (p[1] if p and p[1] > y0 else y0 + (y1 - y0) * 0.4)]
    if field in ('old', 'mech', 'unit') and p: return [x0, max(y0, p[1] - (p[3] - p[1]) * 0.2), x1, y1]
    return b


# ---------- журнал исправлений (для будущего дообучения; само дообучение пока НЕ включено) ----------
def journal_path(): return os.path.join(home(), 'Журнал_исправлений', 'исправления.jsonl')


def journal(run, t, data):
    try:
        os.makedirs(os.path.dirname(journal_path()), exist_ok=True)
        rec = dict(when=time.strftime('%Y-%m-%d %H:%M:%S'), run=run.out, chain=run.chain, file=t['path'], tid=t['id'], box=t['box'], pbox=t['pbox'],
                   was=dict(name=t['name'], price=t['price'], old=t['old'], card=t['card'], per_kg=t['per_kg'], mech=t['mech'], pack=t['pack']),
                   now={k: v for k, v in data.items() if k != 'row'}, why=[r['t'] for r in t.get('why', [])], flags=t['flags'], conf=t['conf'])
        with open(journal_path(), 'a', encoding='utf-8') as f: f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception: pass


def journal_count():
    try: return sum(1 for _ in open(journal_path(), encoding='utf-8'))
    except OSError: return 0


# ---------- справочник соответствий ----------
def dict_path(): return os.path.join(home(), 'справочник_соответствий.json')


def load_dict(): return _jload(dict_path(), {})


def remember(chain, tag_name, row, kind='exact'):
    """Выбор Специалиста -> справочник соответствий; применяется в следующих запусках. kind: exact (точное совпадение) | analog."""
    k = M.dict_key(tag_name)
    if not k: return
    with _lock:
        D = load_dict(); c = D.setdefault(chain, {})
        if row: c[k] = dict(tpl=row['tpl'], row=row['row'], name=row.get('name', ''), tag=tag_name, kind=kind if kind == 'analog' else 'exact',
                            when=time.strftime('%d.%m.%Y %H:%M'))
        else: c[k] = dict(tpl='-', row=0, name='нет в шаблонах', tag=tag_name, when=time.strftime('%d.%m.%Y %H:%M'))
        _jsave(dict_path(), D)


def forget(chain, key):
    with _lock:
        D = load_dict(); D.get(chain, {}).pop(key, None); _jsave(dict_path(), D)


# ---------- картинки ----------
def image(path, box=None, w=320, pad=0.08, cache_dir=None, hl=None):
    """data:image/jpeg;base64 — миниатюра фото или вырезка ценника (box в координатах фото после автоповорота).
    hl=(рамка, подпись) — подсветить непрочитанное поле фиолетовой рамкой."""
    key = hashlib.sha1(f'{path}|{box}|{w}|{hl}'.encode()).hexdigest()[:16]
    cp = os.path.join(cache_dir, key + '.jpg') if cache_dir else None
    if cp and os.path.exists(cp):
        return 'data:image/jpeg;base64,' + base64.b64encode(open(cp, 'rb').read()).decode()
    im = ImageOps.exif_transpose(Image.open(path)).convert('RGB')
    if hl and hl[0]:
        from PIL import ImageDraw, ImageFont
        dr = ImageDraw.Draw(im); hx = [int(v) for v in hl[0]]
        bw = (box[2] - box[0]) if box else im.width; lw = max(3, int(bw / 160)); fs = max(14, int(bw / 22))
        dr.rectangle(hx, outline=(124, 58, 237), width=lw)
        fnt = None
        for fp in ('/System/Library/Fonts/Supplemental/Arial Unicode.ttf', '/System/Library/Fonts/Helvetica.ttc', 'DejaVuSans.ttf',
                   '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'):
            try: fnt = ImageFont.truetype(fp, fs); break
            except Exception: pass
        fnt = fnt or ImageFont.load_default()
        tw = dr.textlength(hl[1], font=fnt); th = fs + 8
        ty = hx[1] - th if hx[1] - th > (box[1] if box else 0) else hx[1]
        dr.rectangle([hx[0], ty, hx[0] + tw + 12, ty + th], fill=(124, 58, 237))
        dr.text((hx[0] + 6, ty + 3), hl[1], fill='white', font=fnt)
    if box:
        x0, y0, x1, y1 = box; dx = (x1 - x0) * pad; dy = (y1 - y0) * pad
        im = im.crop((max(0, x0 - dx), max(0, y0 - dy), min(im.width, x1 + dx), min(im.height, y1 + dy)))
    im.thumbnail((w, w * 2 if box else w))
    b = io.BytesIO(); im.save(b, 'JPEG', quality=82)
    if cp:
        os.makedirs(cache_dir, exist_ok=True); open(cp, 'wb').write(b.getvalue())
    return 'data:image/jpeg;base64,' + base64.b64encode(b.getvalue()).decode()
