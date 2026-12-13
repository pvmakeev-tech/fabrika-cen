# -*- coding: utf-8 -*-
"""0.3.2: свой пул распознавания вместо multiprocessing.Pool.imap.
Почему: в Pool.imap результаты выдаются строго по порядку и без таймаута. Если один воркер
умер (Pool молча заменяет его, а задача теряется) или завис на одном фото — imap ждёт вечно:
остальные воркеры дорабатывают очередь и встают на 0% CPU, ошибок в логе нет (так было на Mac 02.11).
Здесь: у каждого воркера свой канал (Pipe), одна задача за раз, результаты в порядке готовности,
таймаут на фото, мёртвый/зависший воркер убивается и перезапускается, фото -> «пропущено».
Перед убийством зависшего воркера снимается стек Python (faulthandler) в «зависания.txt»."""
import os, sys, time, signal, statistics
import multiprocessing as mp
from multiprocessing.connection import wait

def _test_hooks(p):
    b = os.path.basename(p)
    h = os.environ.get('FABRIKA_TEST_HANG')
    if h and h in b:
        if os.environ.get('FABRIKA_TEST_HANG_BUSY'):
            while True: pass
        time.sleep(10 ** 6)
    c = os.environ.get('FABRIKA_TEST_CRASH')
    if c and c in b:
        os._exit(139)

def _wmain(conn, chain, threads, coreml, diag):
    try:
        import faulthandler
        f = open(diag, 'a', encoding='utf-8') if diag else sys.stderr
        faulthandler.enable(file=f, all_threads=True)          # падение (SIGSEGV и т.п.) -> стек в файл
        if hasattr(signal, 'SIGUSR1'):
            faulthandler.register(signal.SIGUSR1, file=f, all_threads=True)  # снимок стека зависшего воркера
    except Exception:
        pass
    from fabrika import run as RUN
    RUN._init(chain, threads, coreml)
    conn.send(('ready', os.getpid()))
    while True:
        try: p = conn.recv()
        except EOFError: break
        if p is None: break
        _test_hooks(p)
        conn.send(('done', RUN._work(p)))

class GuardPool:
    def __init__(self, n, chain, threads, coreml, timeout=60.0, init_timeout=300.0, diag=None, log=print):
        self.n, self.chain, self.threads, self.coreml = n, chain, threads, coreml
        self.timeout, self.init_timeout, self.diag, self.log = timeout, init_timeout, diag, log
        self.ctx = mp.get_context('spawn'); self.W = []; self.times = []; self.init_fail = 0
        self.stats = dict(restarts=0, hung=0, crashed=0, retried=0); self.slow = set()

    def _spawn(self):
        a, b = self.ctx.Pipe()
        pr = self.ctx.Process(target=_wmain, args=(b, self.chain, self.threads, self.coreml, self.diag), daemon=True)
        pr.start(); b.close()
        w = dict(proc=pr, conn=a, task=None, t=None, ready=False, born=time.time(), first=True)
        self.W.append(w); return w

    def _kill(self, w, snap=False):
        pr = w['proc']
        if snap and pr.is_alive() and hasattr(signal, 'SIGUSR1'):
            try:
                if self.diag:
                    with open(self.diag, 'a', encoding='utf-8') as f:
                        f.write(f"\n=== {time.strftime('%H:%M:%S')} зависло: {w['task']} (pid {pr.pid}, {time.time()-w['t']:.0f} с) — стек:\n")
                os.kill(pr.pid, signal.SIGUSR1); time.sleep(1.0)
            except Exception: pass
        try: pr.kill()
        except Exception: pass
        pr.join(5)
        try: w['conn'].close()
        except Exception: pass
        if w in self.W: self.W.remove(w)

    def limit(self, w):
        med = statistics.median(self.times[-50:]) if len(self.times) >= 5 else 0
        t = max(self.timeout, 8 * med)
        if w.get('task') in self.slow: t *= 2   # 0.3.4: повторная попытка после «зависло» — предел вдвое больше
        return t * 2 if w['first'] else t   # первое фото воркера: прогрев модели

    def run(self, todo):
        """Генератор: (dict результата) в порядке готовности. Никогда не ждёт вечно."""
        q = list(todo)[::-1]; retried = set(); left = len(q); last_beat = time.time()
        for _ in range(min(self.n, len(q))): self._spawn()
        try:
            while left > 0:
                for w in self.W:
                    if w['ready'] and w['task'] is None and q:
                        p = q.pop(); w['task'] = p; w['t'] = time.time()
                        try: w['conn'].send(p)
                        except (BrokenPipeError, OSError): pass
                conns = {w['conn']: w for w in self.W}
                for c in wait(list(conns), timeout=1.0):
                    w = conns[c]
                    try: msg = c.recv()
                    except (EOFError, OSError): continue      # умер — разберёмся ниже
                    if msg[0] == 'ready': w['ready'] = True; self.init_fail = 0
                    elif msg[0] == 'done':
                        d = msg[1]; tt = time.time() - w['t']; self.times.append(tt)
                        w['task'] = None; w['first'] = False; left -= 1; last_beat = time.time()
                        yield d
                now = time.time()
                for w in list(self.W):
                    dead = not w['proc'].is_alive()
                    if w['task'] is not None:
                        p = w['task']; el = now - w['t']
                        if dead or el > self.limit(w):
                            kind = 'упало' if dead else 'зависло'
                            self.stats['crashed' if dead else 'hung'] += 1
                            if dead and self.diag:
                                try:
                                    with open(self.diag, 'a', encoding='utf-8') as f:
                                        f.write(f"\n=== {time.strftime('%H:%M:%S')} воркер умер на {p} (код {w['proc'].exitcode})\n")
                                except OSError: pass
                            self._kill(w, snap=not dead); self.stats['restarts'] += 1
                            if dead and p not in retried:   # упал — даём фото ещё одну попытку на новом воркере
                                retried.add(p); q.append(p)
                            elif not dead and p not in retried:   # 0.3.4: «зависло» — ещё одна попытка в конце очереди (Мак мог быть занят другим), предел ×2
                                retried.add(p); self.slow.add(p); q.insert(0, p); self.stats['hung'] -= 1; self.stats['retried'] += 1
                                self.log(f"фото {os.path.basename(p)} не распозналось за {el:.0f} с — попробую ещё раз в конце очереди")
                            else:
                                left -= 1
                                why = f'пропущено: {kind}' + (f' (>{el:.0f} с)' if kind == 'зависло' else f' (воркер завершился, код {w["proc"].exitcode})')
                                from fabrika.run import frame_no
                                yield dict(file=p, hash=None, frame=frame_no(p), res=[], info={}, error=why, skipped=kind)
                            if q or any(x['task'] for x in self.W): self._spawn()
                    elif dead:
                        self._kill(w); self.stats['restarts'] += 1
                        if not w['ready']:
                            self.init_fail += 1
                            if self.init_fail >= 3: raise RuntimeError('распознаватель не запускается (3 попытки подряд) — см. зависания.txt')
                        if q: self._spawn()
                    elif not w['ready'] and now - w['born'] > self.init_timeout:
                        self._kill(w, snap=True); self.init_fail += 1; self.stats['restarts'] += 1
                        if self.init_fail >= 3: raise RuntimeError('распознаватель не запускается: модель не загрузилась за %d с' % self.init_timeout)
                        self._spawn()
                if q and len(self.W) < min(self.n, len(q) + sum(1 for w in self.W if w['task'])): self._spawn()
                if now - last_beat > 30:
                    busy = [now - w['t'] for w in self.W if w['task']]
                    self.log(f"… идёт распознавание: в работе {len(busy)} фото, самое долгое {max(busy, default=0):.0f} с (предел {self.timeout:.0f} с)")
                    last_beat = now
        finally:
            for w in list(self.W):
                try: w['conn'].send(None)
                except Exception: pass
            t = time.time() + 3
            for w in list(self.W):
                w['proc'].join(max(0.1, t - time.time()))
                if w['proc'].is_alive(): w['proc'].kill(); w['proc'].join(2)
            self.W = []


def _selftest():
    """python -m fabrika.guard_pool -> JSON: зависшее фото пропускается по таймауту, остальные распознаются."""
    import json, tempfile
    import numpy as np
    from PIL import Image
    d = tempfile.mkdtemp(); imgs = []
    for nm in ('a_IMG_0001.png', 'b_HANGTEST_IMG_0002.png', 'c_IMG_0003.png'):
        q = os.path.join(d, nm); Image.fromarray(np.full((120, 160, 3), 255, np.uint8)).save(q); imgs.append(q)
    os.environ['FABRIKA_TEST_HANG'] = 'HANGTEST'; t0 = time.time(); diag = os.path.join(d, 'зависания.txt')
    got = list(GuardPool(2, 'pyat', 1, False, timeout=3, diag=diag, log=lambda m: None).run(imgs))
    sk = [x for x in got if x.get('skipped')]
    print(json.dumps(dict(n=len(got), skipped=[(os.path.basename(x['file']), x['error']) for x in sk], sec=round(time.time() - t0, 1),
                          stack=open(diag, encoding='utf-8').read() if os.path.exists(diag) else ''), ensure_ascii=False))


if __name__ == '__main__':
    _selftest()
