# -*- coding: utf-8 -*-
"""AI double-check of recognized prices (local, offline).
Step 1: Qwen3.5-2B re-reads every price-tag crop. Agrees with the pipeline -> accepted.
Step 2: on disagreement Qwen3.5-4B is the judge ("2 out of 3"). No agreement -> the tag is flagged CHECK with the reason and the
alternative reading. Pipeline prices are NEVER changed. Disable: scripts/toggle_ai_check.command or FABRIKA_VLM=0.
Models: llama.cpp (Metal) + GGUF files in $FABRIKA_VLM_ROOT/models_ii (see scripts/setup_ai_check.sh)."""
"""0.5.1-neutral: перепроверка цен ИИ на этом компьютере (без интернета, данные не уходят).
Шаг 1: Qwen3.5-2B заново читает каждый ценник (вырезка с фото). Совпало с «Фабрикой» — ценник принят.
Шаг 2: при расхождении судья Qwen3.5-4B. «2 из 3»: если судья согласен с «Фабрикой» — принят;
иначе ценник уходит в «Проверить» с пометкой и альтернативным чтением. Цены «Фабрики» НЕ меняются.
Выключить: scripts/toggle_ai_check.command, или FABRIKA_VLM=0.
Модели: llama.cpp (Metal) + GGUF в FabrikaNeutral/models_ii. Бенчмарк 09.12.2026 (Перекрёсток, 110 ценников):
одна «Фабрика» — 89% обе цены верно; с перепроверкой все 12 ошибок ушли в «Проверить»."""
import os, re, io, json, time, base64, subprocess, urllib.request, socket

def home():
    return os.environ.get('FABRIKA_HOME') or os.path.expanduser('~/FabrikaNeutral')
def _root():   # программа и модели лежат в ~/FabrikaNeutral даже при тестовом FABRIKA_HOME
    return os.environ.get('FABRIKA_VLM_ROOT') or os.path.expanduser('~/FabrikaNeutral')
def cfg_path(): return os.path.join(_root(), 'data', 'перепроверка_ИИ.json')
SERVER = lambda: os.path.join(_root(), 'runtime', 'llama', 'llama-server')
MDIR = lambda: os.path.join(_root(), 'models_ii')
M2 = ('Qwen3.5-2B-Q4_K_M.gguf', 'mmproj-Qwen3.5-2B-F16.gguf')
M4 = ('Qwen3.5-4B-Q4_K_M.gguf', 'mmproj-Qwen3.5-4B-Q8_0.gguf')
TITLES = {'pyat': 'Пятёрочка', 'perek': 'Перекрёсток', 'magnit': 'Магнит', 'dixy': 'Дикси', 'kb': 'Красное&Белое'}
TAG = 'перепроверка ИИ'

def cfg():
    try: return json.load(open(cfg_path(), encoding='utf-8'))
    except Exception: return {'enabled': True, 'judge': True}

def set_enabled(on):
    c = cfg(); c['enabled'] = bool(on)
    os.makedirs(os.path.dirname(cfg_path()), exist_ok=True)
    json.dump(c, open(cfg_path(), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return c

def ready(m):
    return os.path.isfile(SERVER()) and all(os.path.isfile(os.path.join(MDIR(), f)) for f in m)

def enabled():
    if os.environ.get('FABRIKA_VLM', '').lower() in ('0', 'off', 'нет', 'no'): return False
    return bool(cfg().get('enabled', True)) and ready(M2)

def P(x):
    if x is None: return None
    s = str(x).replace(',', '.').replace(' ', '').replace('₽', '')
    m = re.search(r'\d+(\.\d{1,2})?', s)
    if not m: return None
    v = float(m.group(0)); return round(v, 2) if v > 0 else None

def pair_fab(r):
    pr, old = P(r.get('price')), P(r.get('old'))
    return (old, pr) if (old and pr and old > pr) else (pr, None)

def pair_ai(d):
    pr, old = P(d.get('price')), P(d.get('old_price'))
    if old and pr and old > pr: return (old, pr)
    if old and pr and old < pr: return (pr, old)
    return (pr, None)

def fmt(p):
    a, b = p
    if a is None: return 'нет цены'
    return f'{a:.2f}' + (f' / по карте {b:.2f}' if b else '')

def prompt(chain):
    return (f'Это фото полки магазина {TITLES.get(chain, "")}. Прочитай ценник в центре кадра. Верни только JSON: '
            '{"name":"название товара как на ценнике, с весом/объёмом","price":"крупная цена",'
            '"old_price":"мелкая цена «без карты» или «обычная цена», если есть, иначе пусто"}. '
            'Копейки напечатаны мелкими цифрами справа сверху от рублей; пиши цену как рубли.копейки (две цифры копеек через точку). '
            'Читай цифры только с этого ценника. Название пиши полностью, все слова верхней строки ценника и вес. '
            'Если ценника нет, верни {"name":"","price":"","old_price":""}.')

def parse(txt):
    t = re.sub(r'```(json)?', '', txt or '').strip()
    objs = []
    try:
        j = json.loads(t); objs = j if isinstance(j, list) else [j]
    except Exception:
        for m in re.finditer(r'\{[^{}]*\}', t):
            try: objs.append(json.loads(m.group(0)))
            except Exception: pass
    for o in objs:
        if isinstance(o, dict) and P(o.get('price')) is not None: return o
    return {}

def crop_jpeg(img, r):
    """Вырезка как в бенчмарке 09.12: рамка цены + 15% по бокам, 60% сверху (название), 10% снизу; до 768 px."""
    from PIL import Image
    H, W = img.shape[:2]
    x0, y0, x1, y1 = [int(v) for v in r['box']]; w = x1 - x0; h = y1 - y0
    c = Image.fromarray(img[max(0, y0 - int(.6 * h)):min(H, y1 + int(.1 * h)), max(0, x0 - int(.15 * w)):min(W, x1 + int(.15 * w))])
    c.thumbnail((700, 500)); c.thumbnail((768, 768))
    b = io.BytesIO(); c.save(b, 'JPEG', quality=90); return b.getvalue()

def _free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p

class Server:
    def __init__(self, m, log):
        self.port = _free_port(); self.log = log
        lib = os.path.dirname(SERVER())
        env = dict(os.environ, DYLD_LIBRARY_PATH=lib, LD_LIBRARY_PATH=lib)
        th = str(max(2, min(8, (os.cpu_count() or 8) - 2)))
        lf = open(os.path.join(home(), 'data', 'logs', 'llama_server.log') if os.path.isdir(os.path.join(home(), 'data', 'logs')) else os.devnull, 'a')
        self.p = subprocess.Popen([SERVER(), '-m', os.path.join(MDIR(), m[0]), '--mmproj', os.path.join(MDIR(), m[1]),
                                   '--host', '127.0.0.1', '--port', str(self.port), '-ngl', '99', '-t', th, '-c', '4096', '-np', '1',
                                   '--temp', '0', '--reasoning', 'off', '--no-webui'], env=env, stdout=lf, stderr=subprocess.STDOUT)
        t0 = time.time()
        while time.time() - t0 < 180:
            if self.p.poll() is not None: raise RuntimeError(f'llama-server не запустился (код {self.p.returncode})')
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{self.port}/health', timeout=2).read(); return
            except Exception: time.sleep(1)
        self.stop(); raise RuntimeError('llama-server не ответил за 180 с')
    def ask(self, jpeg, text, timeout=120):
        body = {'messages': [{'role': 'user', 'content': [
            {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + base64.b64encode(jpeg).decode()}},
            {'type': 'text', 'text': text}]}], 'temperature': 0, 'max_tokens': 200}
        rq = urllib.request.Request(f'http://127.0.0.1:{self.port}/v1/chat/completions', json.dumps(body).encode(), {'Content-Type': 'application/json'})
        r = json.loads(urllib.request.urlopen(rq, timeout=timeout).read())
        return r['choices'][0]['message']['content']
    def stop(self):
        try:
            self.p.terminate(); self.p.wait(10)
        except Exception:
            try: self.p.kill()
            except Exception: pass

def _read(prog):
    L = []
    for l in open(prog, encoding='utf-8'):
        if l.strip():
            try: L.append(json.loads(l))
            except Exception: L.append({'_raw': l})
    return L

def _write(prog, L):
    tmp = prog + '.ii_tmp'
    with open(tmp, 'w', encoding='utf-8') as fo:
        for d in L: fo.write(d['_raw'] if '_raw' in d else json.dumps(d, ensure_ascii=False) + '\n')
    os.replace(tmp, prog)

def _run_stage(m, items, chain, log, key, name):
    """items: [(d, r)] -> r['ii'][key] = [обычная, по карте, название] или 'ошибка'."""
    from fabrika.core import load_image
    S = Server(m, log); txt = prompt(chain); cache = {}; t0 = time.time(); n = 0
    try:
        for d, r in items:
            f = d['file']
            try:
                if f not in cache: cache.clear(); cache[f] = load_image(f)
                a = parse(S.ask(crop_jpeg(cache[f], r), txt))
                p = pair_ai(a); r.setdefault('ii', {})[key] = [p[0], p[1], (a.get('name') or '')[:80]]
            except Exception as e:
                r.setdefault('ii', {})[key] = 'ошибка: ' + str(e)[:80]
            n += 1
            if n % 25 == 0 or n == len(items):
                el = time.time() - t0
                log(f'перепроверка ИИ ({name}): {n}/{len(items)}, {el/n:.1f} с/ценник, осталось ~{el/n*(len(items)-n)/60:.1f} мин')
    finally:
        S.stop()
    return (time.time() - t0) / max(1, n)

def verify(prog, chain, log=print):
    L = _read(prog)
    todo = [(d, r) for d in L if '_raw' not in d and not d.get('error') and not d.get('dup') and os.path.isfile(d.get('file') or '')
            for r in d.get('res', []) if r.get('price') and r.get('box') and 'ii' not in r]
    if not todo: return dict(n=0)
    log(f'перепроверка ИИ: ценников {len(todo)} (Qwen3.5-2B на этом компьютере; выключить — scripts/toggle_ai_check.command)')
    s2 = _run_stage(M2, todo, chain, log, 'q2b', 'Qwen3.5-2B')
    disp = [(d, r) for d, r in todo if not (isinstance(r['ii'].get('q2b'), list) and tuple(r['ii']['q2b'][:2]) == pair_fab(r))]
    s4 = 0
    if disp and cfg().get('judge', True) and ready(M4):
        log(f'перепроверка ИИ: расхождений {len(disp)}, судья Qwen3.5-4B')
        try: s4 = _run_stage(M4, disp, chain, log, 'q4b', 'Qwen3.5-4B')
        except Exception as e: log(f'ВНИМАНИЕ: судья Qwen3.5-4B не запустился: {e}')
    ok = flagged = err = 0
    for d, r in todo:
        ii = r['ii']; fab = pair_fab(r); a = ii.get('q2b'); b = ii.get('q4b')
        A = tuple(a[:2]) if isinstance(a, list) else None; B = tuple(b[:2]) if isinstance(b, list) else None
        if A is None and B is None:
            ii['итог'] = 'не проверено'; err += 1; continue
        if A == fab or B == fab:
            ii['итог'] = 'совпало' if A == fab else 'совпало (2 из 3)'; ok += 1; continue
        if A is not None and A == B and A[0] is not None:
            note = f'{TAG}: читает {fmt(A)} (2 из 3), «Фабрика» — {fmt(fab)}'
        else:
            alts = '; '.join(x for x in [f'2B: {fmt(A)}' if A else '', f'4B: {fmt(B)}' if B else ''] if x)
            note = f'{TAG}: разночтение ({alts}), «Фабрика» — {fmt(fab)}'
        ii['итог'] = 'на проверку'
        r.setdefault('flags', []).append(note); r['check'] = True; flagged += 1
    _write(prog, L)
    log(f'перепроверка ИИ: совпало {ok}, в «Проверить» {flagged}, не проверено {err}; 2B {s2:.1f} с/ценник' + (f', 4B {s4:.1f} с/ценник' if s4 else ''))
    return dict(n=len(todo), ok=ok, flagged=flagged, err=err, s2=s2, s4=s4)

if __name__ == '__main__':   # замер: python -m fabrika.vlmcheck bench <папка с вырезками> [perek]
    import sys, glob
    if len(sys.argv) > 2 and sys.argv[1] == 'bench':
        fs = sorted(glob.glob(os.path.join(sys.argv[2], '*.jpg'))); ch = sys.argv[3] if len(sys.argv) > 3 else 'perek'
        for m, nm in ((M2, '2B'), (M4, '4B')):
            S = Server(m, print); t = []
            try:
                for f in fs:
                    from PIL import Image
                    im = Image.open(f).convert('RGB'); im.thumbnail((768, 768)); b = io.BytesIO(); im.save(b, 'JPEG', quality=90)
                    t0 = time.time(); a = parse(S.ask(b.getvalue(), prompt(ch))); t.append(time.time() - t0)
                    print(nm, os.path.basename(f), fmt(pair_ai(a)), f'{t[-1]:.2f} с', flush=True)
            finally: S.stop()
            print(f'ИТОГ {nm}: {len(t)} вырезок, среднее {sum(t)/len(t):.2f} с/ценник, без первого {sum(t[1:])/max(1,len(t)-1):.2f}', flush=True)
    else:
        print('перепроверка ИИ:', 'включена' if enabled() else 'выключена', '| модели 2B:', ready(M2), '4B:', ready(M4))
