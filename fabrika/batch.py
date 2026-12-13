# -*- coding: utf-8 -*-
"""Пакетная загрузка (0.3.0): много ссылок/папок одной кнопкой «Запустить всё».
0.3.2: «несколько голов» — до 4 задач распознаются одновременно (общий бюджет ядер), скачивание в 2 потока, сторож зависаний. Было (0.3.0): распознавание по очереди (одно на Мак).
Сеть и группы мониторинга — авто. Если у задачи сеть не определилась или ссылка не скачалась — задача уходит в «Проверить»/«Ошибка»,
остальные идут дальше. В конце — общий отчёт (Excel) в ~/Desktop/«Фабрика цен — результаты»."""
import os, re, sys, json, time, threading, subprocess
from fabrika import passport as PP

LINK = re.compile(r'https?://\S+', re.I)
TITLES = PP.TITLES
WAIT, DL, READY, REC, DONE, CHECK, ERR, STOP = 'в очереди', 'скачивание', 'ждёт распознавания', 'распознавание', 'готово', 'Проверить', 'ошибка', 'остановлено'
CONFIRM = 'подтвердить магазины'
ACTIVE = (WAIT, DL, READY, REC, CONFIRM)


def parse_lines(text):
    """Текст из большого поля -> [(вид, источник, сеть|None, как_написано)]; мусорные строки -> ошибки.
    0.3.1: название сети перед ссылкой/папкой («Пятёрочка https://…», «Dixie https://…», «Магнит ~/Фото/…») задаёт сеть задачи;
    не распознано — сеть None (определится автоматически, как раньше)."""
    from fabrika.detect import chain_from_name
    out, bad = [], []
    for raw in (text or '').replace('\r', '\n').split('\n'):
        l = raw.strip().strip('"\'«»')
        if not l: continue
        m = LINK.search(l)
        if m:
            pre = l[:m.start()].strip(); ch = chain_from_name(pre) if pre else None
            out += [('ссылка', u.rstrip('.,;)'), ch, pre if ch else '') for u in LINK.findall(l)]; continue
        p = os.path.expanduser(l)
        if os.path.isdir(p): out.append(('папка', os.path.abspath(p), None, '')); continue
        m = re.match(r'^(.*?)\s+([~/].*)$', l)
        if m and os.path.isdir(os.path.expanduser(m[2].strip().strip('"\'«»'))):
            ch = chain_from_name(m[1])
            if ch: out.append(('папка', os.path.abspath(os.path.expanduser(m[2].strip().strip('"\'«»'))), ch, m[1].strip())); continue
        bad.append(l)
    return out, bad


def mem_gb():
    try: return os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 2 ** 30
    except Exception:
        try:
            import subprocess as sp; return int(sp.check_output(['sysctl', '-n', 'hw.memsize'])) / 2 ** 30
        except Exception: return 16.0


def budget(k, cores=None, mem=None):
    """0.3.4: общий бюджет = как у одной задачи в 0.2.3 (Mac 18 ядер: 4 процесса × 4 потока), делится между k задачами.
    Замер 02.11 на Mac: 3 задачи × (2×3) = 6 фото одновременно — 453 с на 675 фото, медленнее, чем 0.2.3 подряд 4×4 (404 с):
    при 6 фото сразу каждое фото считается в 1,5 раза дольше. Поэтому одновременно в работе не больше фото, чем в 0.2.3.
    Mac 18/24: 1 задача -> 4×4; 2 -> 2×4 каждая; 3 и 4 -> 1×4 каждая. Память: ~1,2 ГБ на процесс распознавания."""
    cores = cores or os.cpu_count() or 4; mem = mem or mem_gb(); k = max(1, int(k))
    w0 = max(1, min(4, cores // 4)); t0 = max(1, min(4, cores // w0))   # = default_parallel() в run.py (0.2.3)
    w = max(1, round(w0 / k)); t = t0
    while t > 1 and k * w * t > cores * 1.25: t -= 1                    # сумма потоков всех задач не больше ядер ×1,25
    while w > 1 and k * w * 1.2 > max(2.0, mem - 4): w -= 1             # 4 ГБ оставляем системе и окну
    return w, t


PAR_DEFAULT = 1   # 0.3.4: по умолчанию одна задача распознаётся за раз с бюджетом 0.2.3 (Mac 4×4), остальные качаются и ждут
PAR_KEY = 'параллельно_задач_0393'   # 0.3.9.3: новый ключ — сохранённое «2» из 0.3.4–0.3.9 не переносится: задачи строго по одной на полную мощность (4×4)
STALE_S = int(os.environ.get('FABRIKA_STALE_S', 3600))   # 0.3.9.3: задача, прерванная при прошлом запуске программы, сама не продолжается


def done_run_with(sig):
    """0.3.9.3: готовый запуск (Запуски/*) с теми же фото: все кадры уже в progress.jsonl."""
    if not sig: return None
    try:
        from fabrika import store as ST
        for r in ST.list_runs():
            d = r.get('photos')
            if not d or not os.path.isdir(d) or photo_sig(d) != sig: continue
            n_ph = sum(1 for f in os.listdir(d) if f.lower().endswith(('.heic', '.jpg', '.jpeg', '.png')))
            n_done = sum(1 for _ in open(os.path.join(r['out'], 'progress.jsonl'), encoding='utf-8'))
            if n_done >= n_ph: return dict(out=r['out'], name=r.get('name'), photos_dir=d)
    except Exception: pass
    return None


def photo_sig(d):
    """0.3.9.3: «отпечаток» папки фото — имена+размеры снимков. Одинаковый у разных папок с теми же фото
    (альбом скачан дважды: ~/FabrikaNeutral/Фото/… и ~/FabrikaNeutral/Фото/…)."""
    try:
        import hashlib
        ex = ('.heic', '.jpg', '.jpeg', '.png', '.mov', '.mp4', '.m4v')   # патч 27_video
        it = sorted((f, os.path.getsize(os.path.join(d, f))) for f in os.listdir(d) if f.lower().endswith(ex))
        return hashlib.sha1(repr(it).encode()).hexdigest() if it else ''
    except Exception: return ''


def load_parallel():
    try:
        from fabrika.gui import load_settings
        v = int(os.environ.get('FABRIKA_PARALLEL') or load_settings().get(PAR_KEY, PAR_DEFAULT))
    except Exception: v = PAR_DEFAULT
    return min(4, max(1, v))


STALL_WARN = int(os.environ.get('FABRIKA_STALL_WARN', 180))     # «нет прогресса N мин» на экране
STALL_KILL = int(os.environ.get('FABRIKA_STALL_KILL', 900))    # страховка: задача без единого фото 15 мин — перезапуск (не больше 2 раз), потом «ошибка»



def _kadr(n):
    """1 кадр, 2 кадра, 5 кадров."""
    n = abs(int(n)); return 'кадр' if n % 10 == 1 and n % 100 != 11 else 'кадра' if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 'кадров'

class Batch:
    def __init__(self, pkg_dir, logf=None, max_files=None):
        self.pkg = pkg_dir; self.jobs = []; self.lock = threading.RLock(); self.cv = threading.Condition(self.lock)
        self.running = False; self.seq = 0; self.procs = {}; self.report = ''; self.t0 = None
        self.max_files = max_files; self.logp = logf; self.state_p = os.path.join(PP.home(), 'очередь.json')
        self.par = load_parallel(); self.threads = []; self._deleting = set(); self._auto_resume_pending = False
        self._load()

    # ---------- хранение (окно можно закрыть и открыть) ----------
    def _load(self):
        try:
            with open(self.state_p,encoding='utf-8') as f:d=json.load(f)
            self.jobs = d.get('jobs', []); self.report = d.get('report', '')
            migrated=[]
            for j in self.jobs:
                ask=j.get('autonet_ask')
                from fabrika.autonet import folder_hint
                hint=folder_hint(j.get('photos_dir') or (j.get('src') if j.get('kind')=='папка' else ''),j.get('short',''))
                needs_chain=j.get('status')==CHECK and not j.get('dup_ask') and (j.get('chain') in ('auto','',None) or 'сеть' in (j.get('stage','')+' '+j.get('msg','')).lower())
                if (j.get('status')==CONFIRM and ask) or (needs_chain and hint):
                    j.update(status=READY if j.get('photos_dir') else WAIT,chain='auto',stale=False,t_end=None,autonet_ask=None,auto_resume_44=True,
                             stage='продолжу автоматически',msg=('Сеть из названия: '+hint['title']+'. ' if hint else '')+'Магазины приняты автоматически — распознаю, без вопроса.')
                    if ask:j.update(autonet_plan=ask.get('path'),autonet_token=ask.get('token',''))
                    migrated.append(j['id'])
                if j.get('auto_resume_44') and j['status'] in (WAIT,READY):
                    self._auto_resume_pending=True
                    continue
                if j['status'] in (DL, REC, WAIT, READY):
                    # 0.3.9.3: задачи прошлого запуска программы (в т.ч. «распознавание» от 02.11) сами НЕ продолжаются —
                    # «Возобновить» (с места остановки) или «Отменить». Раньше «Запустить всё» поднимало их молча и они шли первыми.
                    t0 = j.get('t_start') or j.get('t_prog')
                    when = time.strftime('%d.%m %H:%M', time.localtime(t0)) if t0 else ('добавлена в ' + (j.get('added') or '?'))
                    what = 'прервана' if j['status'] in (DL, REC) else 'не начата'
                    j.update(status=STOP, stale=True, stage='', msg=f'{what} при прошлом запуске программы ({when}). «Возобновить» — продолжит с места остановки, «Отменить» — убрать из очереди')
            if migrated:
                import shutil
                backup=self.state_p+'.до_44_'+time.strftime('%Y%m%d_%H%M%S')+'_'+str(time.time_ns())+'.json'
                shutil.copy2(self.state_p,backup)
                self._save()
                self._log('[пакет] патч 44: автоматически продолжатся задачи '+', '.join(migrated)+'; прежняя очередь: '+backup)
        except Exception as e:self._log('[пакет] чтение очереди: '+str(e))

    def _save(self):
        try:
            os.makedirs(PP.home(), exist_ok=True)
            with open(self.state_p+'.tmp','w',encoding='utf-8') as f:
                json.dump(dict(jobs=self.jobs,report=self.report),f,ensure_ascii=False,indent=1);f.flush();os.fsync(f.fileno())
            os.replace(self.state_p+'.tmp',self.state_p)
        except Exception as e:self._log('[пакет] очередь не сохранена: '+str(e))

    def resume_automatic(self):
        """Only patch-44 migrated waits resume at startup; other interrupted jobs stay stopped."""
        if not self._auto_resume_pending:return dict(ok=True,resumed=False)
        result=self.start(auto_only=True)
        if result.get('ok'):self._auto_resume_pending=False
        return dict(result,resumed=result.get('ok',False))

    def _upd(self, j, **kw):
        with self.lock:
            if j.get('id') in self._deleting or j not in self.jobs: return
            j.update(kw); self.seq += 1; self._save(); self.cv.notify_all()

    def _log(self, t):
        if not self.logp: return
        try:
            with open(self.logp, 'a', encoding='utf-8') as f: f.write(t + '\n')
        except Exception: pass

    # ---------- команды окна ----------
    def add(self, text, chain='auto', section='Авто', decisions=None):
        items, bad = parse_lines(text)
        decisions = decisions or {}   # 0.3.9.3 патч 08: ответ на вопрос «фото уже загружались», данный при выборе папки
        added, dup, again = [], [], []   # again (0.3.9.3): те же фото уже распознаны — спросить пользователя
        with self.lock:
            have = {j['src'] for j in self.jobs if j['status'] in ACTIVE}
            for kind, src, lch, lname in items:
                if src in have: dup.append(src); continue
                have.add(src)
                ch = lch or (chain if chain in TITLES else 'auto')
                how = f'из строки: «{lname}»' if lch else ('выбрана вручную' if ch != 'auto' else '')
                j = dict(id=f'j{int(time.time()*1000)%10**9}{len(self.jobs)}', n=len(self.jobs) + 1, kind=kind, src=src,
                         short=self._short(kind, src), chain=ch, chain_how=how, line_name=lname, section=section or 'Авто',
                         status=WAIT, pct=0, stage='', photos_dir=src if kind == 'папка' else '', photos=0, tags=0,
                         out='', excel='', msg='', warn='', groups={}, added=time.strftime('%H:%M'), t_start=None, t_end=None)
                prev = None
                if kind == 'папка':   # 0.3.9.3 патч 08: те же снимки (по содержимому) уже загружались -> спросить, не гонять молча
                    sig = photo_sig(src); j['sig'] = sig
                    info = None
                    try:
                        from fabrika import dupwarn as DW
                        info = DW.check(src)
                    except Exception: info = None
                    if info is not None:
                        if info.get('dup'):
                            dec = decisions.get(src) or decisions.get(src.rstrip('/'))
                            prev = dict(out=info['prev']['out'], name=info['prev']['name'])
                            if dec in ('new', 'replace'):
                                self.jobs.append(j); r_ = self._apply(j, info, dec); self.jobs.remove(j)
                                if not r_.get('ok'): bad.append(r_.get('msg') or src); continue
                                prev = None
                            elif dec in ('open', 'cancel'): continue
                            else: self._ask(j, info)
                    if info is None or (not info.get('dup') and not j.get('rep')):   # запасной путь (как было): имена+размеры (задачи очереди, запуски без отпечатков)
                        prev = next((x for x in self.jobs if sig and x['status'] == DONE and (x.get('sig') or (x.get('photos_dir') and photo_sig(x['photos_dir']))) == sig), None)
                        prev = prev or done_run_with(sig)
                        if prev:
                            j.update(status=STOP, dup_of=prev.get('out') or prev.get('photos_dir'),
                                     msg=f'эти фото уже распознаны: «{prev.get("name") or prev.get("short")}». «Возобновить» — распознать заново, «Отменить» — убрать из очереди')
                self.jobs.append(j); added.append(j['id'])
                if j.get('dup_of') and prev: again.append(dict(id=j['id'], short=j.get('short') or src, prev=prev.get('name') or prev.get('short') or '', prev_out=j['dup_of'], info=j.get('dup_ask')))
            self.seq += 1; self._save(); self.cv.notify_all()
        return dict(ok=bool(added), added=len(added), dup=dup, bad=bad, again=again)

    # ---------- 0.3.9.3 патч 08: повторные фото ----------
    @staticmethod
    def _lite(info):
        return {k: v for k, v in info.items() if k not in ('dup_files',)}

    def _ask(self, j, info):
        """Задача ждёт ответа: «только новые» / «открыть прошлый» / «всё заново (заменить)» / «отменить»."""
        p = info['prev']
        part = '' if info['full'] else f' Новых: {info["new"]}.'
        j.update(status=STOP, stage='', dup_of=p['out'], dup_ask=self._lite(info),
                 msg=f'Эти фото уже загружались: {info["dup"]} из {info["total"]}, запуск от {p["when"]}, сеть {p["chain_t"]}, {p["folder"]}.{part} Выберите, что сделать.')

    def _apply(self, j, info, dec):
        from fabrika import dupwarn as DW
        p = info.get('prev') or {}
        if dec == 'new':
            if not info.get('new'): return dict(ok=False, msg=f'Новых фото нет — все {info.get("total")} уже загружались («{p.get("name", "")}»).')
            sub = DW.make_subset(j.get('photos_dir') or j['src'], info['new_files'])
            j.update(photos_dir=sub, rep=DW.info_for_job(info, 'new'), dup_of='', dup_ask=None, stale=False,
                     status=READY if j['kind'] == 'ссылка' else WAIT, short=(j.get('short') or '') + ' · только новые',
                     msg=f'только новые: {info["new"]} из {info["total"]} фото; {info["dup"]} уже были в «{p.get("name", "")}» — повторно не распознаются')
        elif dec == 'replace':
            j.update(rep=DW.info_for_job(info, 'replace'), out=DW.replace_out(p.get('out'), j.get('chain')), dup_of='', dup_ask=None, stale=False,
                     status=READY if j['kind'] == 'ссылка' and j.get('photos_dir') else WAIT,
                     msg=f'распознаю всё заново: прошлый результат «{p.get("name", "")}» будет заменён в «Базе цен» (папка прошлого запуска остаётся)')
        elif dec in ('open', 'cancel'):
            if j in self.jobs: self.jobs.remove(j)
            return dict(ok=True, removed=True, prev_out=p.get('out', ''), prev_chain=p.get('chain', ''))
        else: return dict(ok=False, msg='Неизвестный ответ.')
        return dict(ok=True)

    def decide(self, jid, dec):
        """Ответ на вопрос по задаче в очереди (папка вставлена строкой или фото скачаны по ссылке)."""
        with self.lock:
            j = self._get(jid)
            if not j: return dict(ok=False, msg='Нет такой задачи.')
            info = j.get('dup_ask')
            if not info: return dict(ok=False, msg='По этой задаче вопрос уже не нужен.')
            if dec == 'new' and not info.get('new_files') and info.get('new'):
                try:
                    from fabrika import dupwarn as DW
                    info = DW.check(j.get('photos_dir') or j['src'])
                except Exception: pass
            r = self._apply(j, info, dec); self.seq += 1; self._save(); self.cv.notify_all()
        if r.get('ok') and dec in ('new', 'replace') and not self.running: self.start()
        return r

    @staticmethod
    def _short(kind, src):
        if kind == 'папка': return 'папка «' + os.path.basename(src.rstrip('/')) + '»'
        if 'icloud' in src:
            m = re.search(r'(?:/album/|#)([A-Za-z0-9_-]{6,})', src); return 'альбом iCloud ' + (m.group(1)[:7] if m else '')
        if 'yandex' in src or 'yadi.sk' in src: return 'Яндекс Диск'
        if 'google' in src: return 'Google Диск'
        return src[:40]

    def start(self, auto_only=False):
        with self.lock:
            for j in self.jobs:
                if not auto_only and j['status'] == STOP and not j.get('stale') and not j.get('dup_of'):   # 0.3.9.3: старые/повторные — только по «Возобновить»
                    j.update(status=READY if j.get('photos_dir') else WAIT, msg='')
            if not any(j['status'] in (WAIT, READY) for j in self.jobs):
                return dict(ok=False, msg='В очереди нет задач. Вставьте ссылки или папки (по одной на строку).')
            if not self.running:
                self.running = True; self.report = ''; self.t0 = time.time()
                self.threads = []
                for i in range(2): self.threads.append(threading.Thread(target=self._dl_loop, name=f'_xdl{i}', daemon=True))
                for i in range(self.par): self.threads.append(threading.Thread(target=self._rec_loop, name=f'_xrec{i}', daemon=True))
                self.threads.append(threading.Thread(target=self._watchdog, name='_wd', daemon=True))
                self._live = sum(1 for t in self.threads if t.name.startswith('_x'))
                for t in self.threads: t.start()
            else:
                self._top_up()
            self.seq += 1; self.cv.notify_all()
        return dict(ok=True)

    def _top_up(self):
        """Число голов поменяли во время работы — добавить потоки распознавания."""
        alive = sum(1 for t in self.threads if t.name.startswith('_xrec') and t.is_alive())
        for i in range(alive, self.par):
            t = threading.Thread(target=self._rec_loop, name=f'_xrec{i}', daemon=True); self.threads.append(t)
            self._live = getattr(self, '_live', 0) + 1; t.start()

    def set_parallel(self, n):
        """Сколько задач распознаётся одновременно (1–4). Сохраняется в настройки.json."""
        n = min(4, max(1, int(n)))
        with self.lock:
            self.par = n
            try:
                from fabrika.gui import load_settings, save_settings
                d = load_settings(); d[PAR_KEY] = n; save_settings(d)
            except Exception: pass
            if self.running: self._top_up()
            self.seq += 1; self.cv.notify_all()
        w, t = budget(n)
        return dict(ok=True, par=n, workers=w, threads=t)

    def restart(self, jid):
        """«Перезапустить задачу»: зависла / ошибка / остановлена -> снова в очередь; продолжит с progress.jsonl
        (уже распознанные фото не пересчитываются; пропущенные «зависло/упало» пробуются ещё раз)."""
        with self.lock:
            j = self._get(jid)
            if not j: return dict(ok=False, msg='Нет такой задачи.')
            if j['status'] == REC:
                j['restart_req'] = 'вручную'; p = self.procs.get(j['id'] + 'rec')
                if p:
                    try: os.killpg(p.pid, 15)
                    except Exception:
                        try: p.terminate()
                        except Exception: pass
                return dict(ok=True, msg='перезапускаю…')
            if j['status'] in (DL, WAIT, READY): return dict(ok=False, msg='Задача ещё в работе.')
            if j['status'] == DONE: return dict(ok=False, msg='Задача уже готова.')
            j.update(status=READY if j.get('photos_dir') and os.path.isdir(j['photos_dir']) else WAIT, msg='перезапущена — продолжит с того места, где остановилась',
                     stall=0, t_end=None, stale=False, dup_of=''); self.report = ''
            self.seq += 1; self._save(); self.cv.notify_all()
        if not self.running: self.start()
        return dict(ok=True)

    def _watchdog(self):
        while self.running:
            time.sleep(5)
            now = time.time()
            with self.lock:
                for j in self.jobs:
                    if j['status'] != REC or j['id'] in self._deleting: continue
                    st = now - (j.get('t_prog') or now)
                    m = int(st // 60) if st >= STALL_WARN else 0
                    if m != j.get('stall', 0): j['stall'] = m; self.seq += 1
                    if st >= STALL_KILL and not j.get('restart_req'):
                        n = j.get('auto_restarts', 0)
                        j['restart_req'] = 'авто' if n < 2 else 'стоп'; j['auto_restarts'] = n + 1
                        self._log(f'[пакет] задача {j["n"]}: нет прогресса {m} мин — ' + ('перезапуск' if n < 2 else 'остановлена'))
                        p = self.procs.get(j['id'] + 'rec')
                        if p:
                            try: os.killpg(p.pid, 15)
                            except Exception: pass

    def set_chain(self, jid, chain):
        """«Проверить»: сеть не определилась -> Специалист выбрал сеть -> задача снова в очередь распознавания."""
        with self.lock:
            j = self._get(jid)
            if not j or jid in self._deleting or chain not in TITLES: return dict(ok=False, msg='Задача удалена или сеть не выбрана.')
            self._upd(j, chain=chain, chain_how='выбрана вручную', status=READY if j.get('photos_dir') else WAIT, msg=f'сеть выбрана вручную: {TITLES[chain]}', pct=0)
        if not self.running: self.start()
        return dict(ok=True)


    def confirm_stores(self, jid, token, accept=True):
        """Единственное подтверждение всего плана; «нет» — отмена, не выбор сети по кадрам."""
        with self.lock:
            j = self._get(jid)
            ask = j.get('autonet_ask') if j else None
            if not ask or j['status'] != CONFIRM or token != ask['token']:
                return dict(ok=False, msg='Вопрос уже закрыт или план изменился.')
            if not accept:
                self._upd(j, status=STOP, stale=True, autonet_ask=None, msg='Автосортировка отменена. Можно задать сеть явно или запустить заново.')
                return dict(ok=True)
            self._upd(j, status=READY, autonet_plan=ask['path'], autonet_token=token, autonet_ask=None,
                      stage='магазины подтверждены — распознаю по очереди', t_prog=time.time())
        if not self.running: self.start()
        return dict(ok=True)

    def resume(self, jid):
        """0.3.9.3: «Возобновить» старую/повторную задачу (= «Перезапустить задачу»: продолжит с progress.jsonl).
        Патч 08: у задачи с вопросом «фото уже загружались» — то же, что «Распознать всё заново (заменить прошлый результат)»."""
        j = self._get(jid)
        if j and j.get('dup_ask'): return self.decide(jid, 'replace')
        return self.restart(jid)

    def cancel(self, jid):
        """0.3.9.3: «Отменить» старую задачу: убрать из очереди; уже распознанное и Excel остаются в папке запуска."""
        return self.remove(jid)

    @staticmethod
    def _stop_job_process(p):
        """Остановить только группу этой задачи, дождаться лидера, убрать дочерние воркеры."""
        try: os.killpg(p.pid, 15)
        except ProcessLookupError: pass
        except Exception:
            try: p.terminate()
            except Exception: pass
        try:
            p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try: os.killpg(p.pid, 9)
            except Exception:
                try: p.kill()
                except Exception: pass
            try: p.wait(timeout=5)
            except Exception: return False
        except Exception: return False
        # Лидер мог завершиться раньше своих OCR-процессов; они в той же отдельной группе.
        try: os.killpg(p.pid, 9)
        except ProcessLookupError: pass
        except Exception: pass
        return True

    def remove(self, jid):
        """Только запись очереди. Фото, кэш, результаты, Excel и База цен остаются."""
        with self.lock:
            j = self._get(jid)
            if not j: return dict(ok=False, msg='Нет такой задачи.')
            self._deleting.add(jid)  # _proc больше не сможет стартовать между проверкой и удалением.
            procs = [p for key, p in self.procs.items() if key in (jid + 'dl', jid + 'rec')]
            self.seq += 1; self.cv.notify_all()
        # Не держим lock: поток stdout должен дочитать завершение процесса.
        for p in procs:
            if not self._stop_job_process(p):
                with self.lock:
                    j['msg'] = 'Не удалось остановить задачу. Нажмите «Удалить» ещё раз.'
                    self.seq += 1; self._save(); self.cv.notify_all()
                return dict(ok=False, msg=j['msg'])
        with self.lock:
            if j in self.jobs: self.jobs.remove(j)
            for key in (jid + 'dl', jid + 'rec'): self.procs.pop(key, None)
            self._deleting.discard(jid)
            self.report = ''; self.seq += 1; self._save(); self.cv.notify_all()
        self._log('[пакет] задача %s удалена из очереди; фото и результаты сохранены' % jid)
        return dict(ok=True)

    def stop(self):
        with self.lock:
            self.running = False
            for p in list(self.procs.values()):
                try: os.killpg(p.pid, 15)
                except Exception:
                    try: p.terminate()
                    except Exception: pass
            self.seq += 1; self.cv.notify_all()
        return dict(ok=True)

    def new(self):
        """«Новый запуск»: убрать завершённые задачи из списка (результаты остаются в «Истории запусков»)."""
        with self.lock:
            if any(j['status'] in (DL, REC) for j in self.jobs): return dict(ok=False, msg='Идёт обработка. Новые ссылки можно добавлять прямо сейчас — они встанут в очередь.')
            self.jobs = [j for j in self.jobs if j['status'] in (WAIT, READY)]; self.report = ''; self.seq += 1; self._save()
        return dict(ok=True)

    def state(self):
        with self.lock:
            J = [dict(j) for j in self.jobs]
            c = lambda *s: sum(1 for j in J if j['status'] in s)
            tot = len(J); pct = round(sum((100 if j['status'] in (DONE, CHECK, ERR) else j['pct']) for j in J) / tot) if tot else 0
            w, t = budget(self.par)
            return dict(seq=self.seq, running=self.running and c(*ACTIVE) > 0, jobs=J, report=self.report, pct=pct, par=self.par,
                        par_cpu=f'{w}×{t}', cores=os.cpu_count(), rec_now=c(REC), dl_now=c(DL),
                        total=tot, done=c(DONE), check=c(CHECK), err=c(ERR), active=c(*ACTIVE), titles=TITLES)

    def _get(self, jid): return next((j for j in self.jobs if j['id'] == jid), None)

    # ---------- работа ----------
    def _proc(self, key, cmd, on_line):
        env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8')
        self._log(f'\n===== {time.strftime("%d.%m.%Y %H:%M:%S")} [пакет] {" ".join(cmd[3:])}')
        jid = key[:-2] if key.endswith('dl') else key[:-3]
        with self.lock:
            if jid in self._deleting or not self._get(jid): return -15, []
            p = subprocess.Popen(cmd, cwd=self.pkg, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                                 errors='replace', env=env, bufsize=1, start_new_session=True)
            self.procs[key] = p
        lines = []
        for l in p.stdout:
            l = l.rstrip('\n'); lines.append(l); self._log(l)
            with self.lock:
                if jid in self._deleting or not self._get(jid): continue
                try: on_line(l)
                except Exception: pass
        code = p.wait()
        with self.lock: self.procs.pop(key, None)
        return code, lines

    def _next(self, status, claim=None):
        with self.lock:
            while self.running:
                j = next((j for j in self.jobs if j['status'] == status and j['id'] not in self._deleting), None)
                if j:
                    if claim: j['status'] = claim; self.seq += 1   # атомарно: две «головы» не возьмут одну задачу
                    return j
                if not any(x['status'] in ACTIVE for x in self.jobs): break
                self.cv.wait(1.0)
            return None

    def _dl_loop(self):
        while self.running:
            j = self._next(WAIT, claim=DL)
            if not j: break
            if j['kind'] == 'папка':
                self._upd(j, status=READY, stage='', photos_dir=j.get('photos_dir') or j['src']); continue
            self._upd(j, status=DL, stage='скачиваю…', t_start=time.time())
            cmd = [sys.executable, '-u', '-m', 'fabrika', 'fetch', '--url', j['src']]
            if self.max_files: cmd += ['--max-files', str(self.max_files)]
            def on(l, j=j):
                m = re.match(r'\[скачано (\d+)/(\d+)\]', l)
                if m: self._upd(j, pct=round(40 * int(m[1]) / max(1, int(m[2]))), stage=f'скачано {m[1]} из {m[2]}', photos=int(m[2]))
                if l.startswith('Папка для фото:'): self._upd(j, photos_dir=l.split(':', 1)[1].strip())
            code, lines = self._proc(j['id'] + 'dl', cmd, on)
            with self.lock:
                if j['id'] in self._deleting or j not in self.jobs: continue
                if not self.running and code: self._upd(j, status=STOP, stage=''); break
                if code == 0 and j.get('photos_dir') and os.path.isdir(j['photos_dir']):
                    info = None
                    if not j.get('rep'):   # 0.3.9.3 патч 08: по ссылке скачаны те же фото, что уже загружались -> спросить
                        try:
                            from fabrika import dupwarn as DW
                            info = DW.check(j['photos_dir'])
                        except Exception: info = None
                    if info and info.get('dup'):
                        with self.lock: self._ask(j, info); j['pct'] = 40; self.seq += 1; self._save(); self.cv.notify_all()
                    else: self._upd(j, status=READY, pct=40, stage='скачано, ждёт распознавания')
                else:
                    from fabrika.gui import human_error
                    self._upd(j, status=ERR, stage='', msg='не скачалось: ' + human_error(lines, code), t_end=time.time())
        self._maybe_finish()

    def _rec_loop(self):
        while self.running:
            j = self._next(READY, claim=REC)
            if not j: break
            base = 40 if j['kind'] == 'ссылка' else 0
            with self.lock:
                k = min(self.par, max(1, sum(1 for x in self.jobs if x['status'] in (REC, READY, DL, WAIT))))
            w, t = budget(k)
            self._upd(j, status=REC, stage='определяю сеть…' if j['chain'] == 'auto' else 'распознаю…', t_start=j.get('t_start') or time.time(), warn='',
                      t_prog=time.time(), stall=0, skipped=0, cpu=f'{w}×{t}', restart_req=None, auto_resume_44=False)
            cmd = [sys.executable, '-u', '-m', 'fabrika', 'run', '--chain', j['chain'], '--photos', j['photos_dir'], '--workers', str(w), '--threads', str(t)]
            if j.get('out'): cmd += ['--out', j['out']]   # продолжение в ту же папку (progress.jsonl)
            if (j.get('chain_how') or '').startswith('из строки'): cmd += ['--chain-how', j['chain_how']]   # сеть задана в строке — без автоопределения
            if j['section'] and j['section'] != 'Авто': cmd += ['--section', j['section']]
            if j['chain'] == 'auto':cmd += ['--source-name',j.get('short') or j.get('name') or '']
            if j['chain'] == 'auto' and j.get('autonet_plan'):
                cmd += ['--autonet-plan', j['autonet_plan'], '--confirm-autonet', j.get('autonet_token', '')]
            st = dict(sec=False, auto=j['chain'] == 'auto')
            def on(l, j=j):
                if l.startswith('AUTONET_CONFIRM '):
                    ask = json.loads(l.split(' ', 1)[1])
                    st['legacy_auto']=ask
                    self._upd(j,autonet_plan=ask['path'],autonet_token=ask['token'],autonet_ask=None,pct=base+10,stage='магазины приняты автоматически — продолжаю',msg='План принят автоматически, без вопроса.',t_prog=time.time())
                elif l.startswith('AUTONET_ACCEPT '):
                    accepted=json.loads(l.split(' ',1)[1])
                    self._upd(j,autonet_plan=accepted['path'],autonet_token=accepted['token'],autonet_ask=None,pct=base+10,stage='магазины приняты автоматически — распознаю',msg=accepted['message'],autonet_note=accepted['message'],t_prog=time.time())
                elif l.startswith('AUTONET_INFO '):
                    self._upd(j,warn=l.split(' ',1)[1])
                elif l.startswith('AUTONET_SCAN '):
                    _, n, total = l.split()
                    self._upd(j, pct=base + round(10 * int(n) / max(1, int(total))),
                              stage=f'определяю сеть каждого кадра: {n} из {total}', photos=int(total), t_prog=time.time(), stall=0)
                elif l.startswith('AUTONET_PROGRESS '):
                    _, n, total = l.split()
                    lo = base + 10
                    self._upd(j, pct=lo + round((99-lo) * int(n) / max(1, int(total))),
                              stage=f'распознано/отложено {n} из {total}', t_prog=time.time(), stall=0)
                elif l.startswith('AUTONET_DONE '):
                    with open(l.split(' ', 1)[1], encoding='utf-8') as f: summary = json.load(f)
                    st['summary'] = summary
                    self._upd(j, out=os.path.dirname(l.split(' ', 1)[1]), autonet_results=summary['results'],
                              autonet_unknown=summary['unknown'], excel=summary['excel'])
                elif l.startswith('Сеть по фото:'):
                    m = re.match(r'Сеть по фото: (.+?) \((.*)\)$', l); self._upd(j, msg=l, stage='распознаю…')
                    k = next((k for k, t in TITLES.items() if m and m[1] == t), None)
                    if k: self._upd(j, chain=k, chain_how='авто')
                elif l.startswith('ВНИМАНИЕ:'): self._upd(j, warn=l[len('ВНИМАНИЕ:'):].strip())
                elif l.startswith('Результат:'):
                    self._upd(j, out=l.split(':', 1)[1].strip())
                    if j.get('rep'):   # 0.3.9.3 патч 08: пометка «повтор» у запуска (по ней «История» и «База цен»)
                        try:
                            from fabrika import dupwarn as DW; DW.write_mark(j['out'], j['rep'])
                        except Exception: pass
                elif l.startswith('Excel:'): self._upd(j, excel=l.split(':', 1)[1].strip())
                elif l.startswith('видео ') and ' кадров выбрано из ' in l:   # патч 27_video
                    m = re.match(r'видео (.+?): (\d+) кадров выбрано', l)
                    vv = [x for x in (j.get('video') or []) if not (m and x.startswith(m[1] + ': '))] + ([f'{m[1]}: {m[2]} кадров'] if m else [])   # повтор строки (продолжение) не удваивает
                    nk = sum(int(x.rsplit(": ", 1)[1].split()[0]) for x in vv)
                    self._upd(j, video=vv, stage=f'видео: {nk} {_kadr(nk)} выбрано, распознаю', t_prog=time.time(), stall=0)
                elif l.startswith('Разброс по группам') and not st['auto']: st['sec'] = True; self._upd(j, stage='раскладываю по группам мониторинга, собираю Excel…', pct=99)
                else:
                    m = re.match(r'\[(\d+)/(\d+)\]\s+.+?: ценников (\d+)', l)
                    if m and not st['auto']: self._upd(j, pct=base + round((99 - base) * int(m[1]) / int(m[2])), photos=int(m[2]), tags=j['tags'] + int(m[3]),
                                    stage=f'фото {m[1]} из {m[2]}', t_prog=time.time(), stall=0,
                                    skipped=j.get('skipped', 0) + (1 if 'пропущено:' in l else 0))
                    m = re.match(r'кадров: (\d+), уже готово: (\d+)', l)
                    if m and not st['auto']: self._upd(j, photos=int(m[1]), tags=0, t_prog=time.time(),
                                    pct=base + round((99 - base) * int(m[2]) / max(1, int(m[1]))), stage=f'продолжаю: готово {m[2]} из {m[1]}' if int(m[2]) else j.get('stage'))
            code, lines = self._proc(j['id'] + 'rec', cmd, on)
            with self.lock:
                if j['id'] in self._deleting or j not in self.jobs: continue
                rq = j.get('restart_req')
                if rq and code:
                    if rq == 'стоп':
                        self._upd(j, status=ERR, stage='', restart_req=None, msg='нет прогресса 15 мин после 2 перезапусков — нажмите «Перезапустить задачу»', t_end=time.time())
                    else:
                        self._upd(j, status=READY, stage='перезапуск — продолжит с места остановки', restart_req=None, stall=0,
                                  msg='перезапущена ' + ('автоматически (нет прогресса 15 мин)' if rq == 'авто' else 'вручную'))
                    continue
                if not self.running and code: self._upd(j, status=STOP, stage=''); break
                txt = '\n'.join(lines[-30:])
                if code == 3 and st.get('legacy_auto'):
                    self._upd(j, status=READY, autonet_ask=None, stage='магазины приняты автоматически — продолжаю', stall=0)
                    continue
                if code == 0 and st.get('summary'):
                    sm = st['summary']; groups = {}
                    for r in sm['results']:
                        for k, v in r['groups'].items(): groups[k] = groups.get(k, 0) + v['photos']
                        try:
                            from fabrika import store
                            store.register_run(r['out'], r['chain'], j['src'])
                        except Exception: pass
                    self._upd(j, status=DONE, pct=100, stage='', photos=sm['photos'], tags=sm['tags'], groups=groups,
                              warn=' '.join(s for s in [(f'Неопределённых кадров: {sm["unknown"]}; папка «Проверить»: {sm["unknown_dir"]}' if sm['unknown'] else ''),(sm.get('hint_info','') if sm.get('name_conflicts') else '')] if s),
                              name=f'Автосортировка · {len(sm["results"])} магазина', t_end=time.time())
                elif code == 0 and j.get('excel') and os.path.exists(j['excel']):
                    pas = PP.load(j['out']) or {}
                    g = pas.get('groups', {})
                    self._upd(j, status=DONE, pct=100, stage='', tags=pas.get('tags', j['tags']), photos=pas.get('photos', j['photos']),
                              groups={k: v['photos'] for k, v in g.items()}, warn=pas.get('chain_warn') or j.get('warn', ''), t_end=time.time(), name=pas.get('name', ''))
                    try:
                        from fabrika import store; store.register_run(j['out'], pas.get('chain', j['chain']), j['src'])
                    except Exception: pass
                elif 'СЕТЬ НЕ ОПРЕДЕЛЕНА' in txt:
                    why = next((l for l in lines if l.startswith('Сеть по фото:')), '').replace('Сеть по фото: не определена ', '')
                    from fabrika.autonet import folder_hint
                    hint=folder_hint(j.get('photos_dir',''),j.get('short',''))
                    if hint:self._upd(j,status=READY,chain='auto',stage='продолжаю по названию',pct=base,msg='Сеть из названия: '+hint['title']+'; проверяю кадры автоматически.')
                    else:self._upd(j, status=CHECK, stage='ожидает выбора сети', pct=base, msg='сеть по фото не определена ' + why + '. Выберите значок сети в строке очереди.', t_end=time.time())
                else:
                    from fabrika.gui import human_error
                    self._upd(j, status=ERR, stage='', msg=human_error(lines, code), t_end=time.time())
        self._maybe_finish()

    def _maybe_finish(self):
        with self.lock:
            self._live = getattr(self, '_live', 1) - 1
            if self._live > 0: return          # другие «головы» ещё работают — отчёт соберёт последняя
            if any(j['status'] in ACTIVE for j in self.jobs) and self.running: return
            fin = [j for j in self.jobs if j['status'] in (DONE, CHECK, ERR)]
            if fin and not self.report and not any(j['status'] in ACTIVE for j in self.jobs):
                try: self.report = self._report(fin)
                except Exception as e: self.report = ''; self._log(f'общий отчёт не собран: {e}')
            self.running = False; self.seq += 1; self._save()

    def _report(self, J):
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Общий отчёт'
        names = ['Овощи', 'Фрукты', 'Грибы', 'Зелень', 'Птица', 'Мясо']
        H = ['№', 'Источник', 'Сеть', 'Статус', 'Фото', 'Ценников'] + names + ['Другое', 'Проверить'] + P45C + ['Замечание', 'Excel', 'Папка результата']
        ws.append([f'Общий отчёт пакета · {time.strftime("%d.%m.%Y %H:%M")} · задач {len(J)}']); ws['A1'].font = Font(bold=True, size=13)
        ws.append(H)
        for c in ws[2]: c.font = Font(bold=True, color='FFFFFF'); c.fill = PatternFill('solid', fgColor='2F7A14'); c.alignment = Alignment(wrap_text=True)
        for i, j in enumerate(J, 1):
            g = j.get('groups', {})
            ws.append([i, j['src'], (', '.join(r['title'] for r in j['autonet_results']) if j.get('autonet_results') else TITLES.get(j['chain'], 'не определена')), j['status'], j.get('photos'), j.get('tags')] +
                      [g.get(n, 0) for n in names] + [g.get('Другое', 0), g.get('Проверить', 0)] + _p45_counts(j) + [j.get('warn') or j.get('msg', ''),
                                                      os.path.basename(j.get('excel', '')), j.get('out', '')])
            if j['status'] != DONE:
                for c in ws[ws.max_row]: c.fill = PatternFill('solid', fgColor='FCE4D6')
        ws.append(['Итого', '', '', f'готово {sum(j["status"] == DONE for j in J)} из {len(J)}', sum(j.get('photos') or 0 for j in J),
                   sum(j.get('tags') or 0 for j in J)] + [sum(j.get('groups', {}).get(n, 0) for j in J) for n in names + ['Другое', 'Проверить']]
                  + [sum((_p45_counts(j)[k] or 0) for j in J) for k in range(len(P45C))])
        for c in ws[ws.max_row]: c.font = Font(bold=True)
        for col, w in zip('ABCDEFGHIJKLMNOPQRST', (5, 50, 14, 12, 7, 9, 7, 7, 7, 7, 7, 7, 8, 10) + ((12, 12, 11) if P45C else ()) + (45, 45, 50)): ws.column_dimensions[col].width = w
        ws.freeze_panes = 'A3'
        d = PP.results_root(); os.makedirs(d, exist_ok=True)
        p = os.path.join(d, f'Общий_отчёт_пакета_{time.strftime("%d.%m.%Y_%H-%M-%S")}_{len(J)} задач.xlsx')
        wb.save(p); return p


# патч 45: в общем отчёте — сомнительные чтения, «нет строки ФРОВ» и пропущенные ценники отдельными колонками
P45C = ['Сомнительно (чтение)', 'Нет строки ФРОВ', 'Пропущено'] if os.environ.get('TS_P45', '1') != '0' else []


def _p45_counts(j):
    if not P45C: return []
    outs = [r.get('out') for r in j.get('autonet_results') or []] or [j.get('out')]
    c = [0, 0, 0]; got = False
    for o in outs:
        pas = PP.load(o) if o else None
        if not pas: continue
        got = True
        c[0] += pas.get('tags_check') or 0; c[1] += pas.get('frov_missing') or 0; c[2] += pas.get('skipped_unreadable') or 0
    return c if got else [None, None, None]
