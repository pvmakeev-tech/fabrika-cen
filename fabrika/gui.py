# -*- coding: utf-8 -*-
"""Окно «Фабрики цен»: ссылка на фото или папка -> сеть -> «Запустить» -> Excel открывается сам.
Распознавание идёт отдельным процессом (python -m fabrika run ...), окно не зависает."""
import os, re, sys, json, queue, subprocess, threading, time
try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
except ImportError:  # окно tk не нужно для нового интерфейса и проверок
    tk = ttk = filedialog = messagebox = None

from fabrika import __version__
from fabrika.run import CHAINS, SECTION_CHOICES

GREEN = '#2F7A14'; BG = '#F4F4F4'; ORANGE = '#F18000'
TITLES = {'dixy': 'Дикси', 'pyat': 'Пятёрочка', 'perek': 'Перекрёсток', 'magnit': 'Магнит', 'kb': 'Красное&Белое'}
ORDER = ['dixy', 'pyat', 'perek', 'magnit', 'kb']
HOME = os.environ.get('FABRIKA_HOME') or os.path.expanduser('~/FabrikaNeutral')
SETTINGS = os.path.join(HOME, 'настройки.json')
PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINK_HINT = 'Вставьте ссылку на фото (Google Диск / Яндекс Диск / iCloud)'


def load_settings():
    try: return json.load(open(SETTINGS, encoding='utf-8'))
    except Exception: return {}


def save_settings(d):
    try:
        os.makedirs(HOME, exist_ok=True)
        json.dump(d, open(SETTINGS, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    except Exception: pass


def human_error(lines, code):
    """Последнее понятное сообщение из вывода процесса."""
    for l in reversed(lines):
        if 'ОШИБКА' in l: return l.split('ОШИБКА:', 1)[-1].strip() or l.strip()
    for l in reversed(lines):
        if l.startswith(('Нет такой папки', 'В папке')): return l.strip()
    tail = ' '.join(l.strip() for l in lines[-3:])
    if 'MemoryError' in tail: return 'Не хватило памяти. Закройте лишние программы и запустите снова — готовые фото повторно не распознаются.'
    if 'Permission' in tail or 'Operation not permitted' in tail:
        return 'macOS не даёт программе доступ к этой папке. Разрешите доступ (Системные настройки → Конфиденциальность → Файлы и папки) или выберите другую папку.'
    return f'Программа остановилась с ошибкой (код {code}). Подробности в файле {os.path.join(HOME, "журнал.txt")}.'


class App:
    def __init__(self, root):
        self.root = root; self.proc = None; self.q = queue.Queue(); self.lines = []; self.folder = None; self.result = None
        self.st = load_settings()
        root.title(f'Фабрика цен {__version__}')
        root.configure(bg=BG); root.minsize(640, 470)
        self._icon()
        s = ttk.Style(root)
        try: s.theme_use('clam')
        except Exception: pass
        s.configure('.', background=BG, font=('Helvetica', 14))
        s.configure('TLabel', background=BG); s.configure('TFrame', background=BG)
        s.configure('H.TLabel', font=('Helvetica', 22, 'bold'), foreground=GREEN, background=BG)
        s.configure('S.TLabel', font=('Helvetica', 13), foreground='#555555', background=BG)
        s.configure('Go.TButton', font=('Helvetica', 16, 'bold'), foreground='white', background=ORANGE, padding=(24, 10), borderwidth=0)
        s.map('Go.TButton', background=[('disabled', '#C9C9C9'), ('active', '#D97300')])
        s.configure('B.TButton', padding=(12, 6))
        s.configure('green.Horizontal.TProgressbar', troughcolor='#E2E2E2', background=GREEN, bordercolor=BG, lightcolor=GREEN, darkcolor=GREEN)

        f = ttk.Frame(root, padding=22); f.pack(fill='both', expand=True)
        ttk.Label(f, text='Фабрика цен', style='H.TLabel').pack(anchor='w')
        ttk.Label(f, text='Фото ценников → Excel. Без интернета, кроме скачивания по ссылке.', style='S.TLabel').pack(anchor='w', pady=(0, 14))

        ttk.Label(f, text=LINK_HINT).pack(anchor='w')
        r1 = ttk.Frame(f); r1.pack(fill='x', pady=(4, 2))
        self.url = tk.StringVar()
        self.e = tk.Entry(r1, textvariable=self.url, font=('Helvetica', 14), relief='solid', bd=1, highlightthickness=0)
        self.e.pack(side='left', fill='x', expand=True, ipady=6)
        ttk.Button(r1, text='Вставить', style='B.TButton', command=self.paste).pack(side='left', padx=(8, 0))
        self._menu()

        r2 = ttk.Frame(f); r2.pack(fill='x', pady=(8, 0))
        ttk.Label(r2, text='или фото уже на Маке:').pack(side='left')
        ttk.Button(r2, text='Выбрать папку…', style='B.TButton', command=self.pick).pack(side='left', padx=8)
        self.flab = ttk.Label(r2, text='', style='S.TLabel'); self.flab.pack(side='left', fill='x')

        r3 = ttk.Frame(f); r3.pack(fill='x', pady=(16, 0))
        ttk.Label(r3, text='Сеть (чьи ценники на фото):').pack(side='left')
        self.chain = tk.StringVar(value=TITLES.get(self.st.get('chain', 'dixy'), 'Дикси'))
        ttk.Combobox(r3, textvariable=self.chain, values=[TITLES[k] for k in ORDER], state='readonly', width=16).pack(side='left', padx=8)
        ttk.Label(r3, text='Группы мониторинга:').pack(side='left', padx=(12, 0))
        self.section = tk.StringVar(value='Авто')
        ttk.Combobox(r3, textvariable=self.section, values=['Авто'] + list(SECTION_CHOICES), state='readonly', width=11).pack(side='left', padx=8)

        r4 = ttk.Frame(f); r4.pack(fill='x', pady=(20, 6))
        self.go = ttk.Button(r4, text='Запустить', style='Go.TButton', command=self.start); self.go.pack(side='left')
        self.stop_b = ttk.Button(r4, text='Остановить', style='B.TButton', command=self.stop, state='disabled'); self.stop_b.pack(side='left', padx=10)
        self.open_b = ttk.Button(r4, text='Открыть результат', style='B.TButton', command=self.open_result, state='disabled'); self.open_b.pack(side='right')

        self.pb = ttk.Progressbar(f, style='green.Horizontal.TProgressbar', mode='determinate', maximum=100); self.pb.pack(fill='x', pady=(6, 4))
        self.status = tk.StringVar(value='Вставьте ссылку или выберите папку, затем нажмите «Запустить».')
        ttk.Label(f, textvariable=self.status, wraplength=590).pack(anchor='w')
        self.log = tk.Text(f, height=7, font=('Menlo', 11), bg='white', fg='#333333', relief='solid', bd=1, state='disabled', wrap='word')
        self.log.pack(fill='both', expand=True, pady=(8, 0))
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after(300, self.prefill)
        root.after(150, self.poll)
        auto = os.environ.get('FABRIKA_GUI_AUTOCLOSE')
        if auto: root.after(int(float(auto) * 1000), self.close)

    # ---------- мелочи интерфейса ----------
    def _icon(self):
        for p in (os.path.join(PKG_DIR, 'fabrika', 'icon.png'), os.path.join(HOME, 'icon.png')):
            if os.path.exists(p):
                try: self._img = tk.PhotoImage(file=p); self.root.iconphoto(True, self._img)
                except Exception: pass
                break

    def _menu(self):
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label='Вставить', command=self.paste)
        m.add_command(label='Очистить', command=lambda: self.url.set(''))
        for ev in ('<Button-2>', '<Button-3>', '<Control-Button-1>'):
            self.e.bind(ev, lambda e: m.tk_popup(e.x_root, e.y_root))
        # Cmd+V при русской раскладке тоже должен вставлять
        self.e.bind('<Command-Key>', self._cmdkey)

    def _cmdkey(self, e):
        if e.keysym.lower() in ('v', 'cyrillic_em'):
            self.paste(); return 'break'
        if e.keysym.lower() in ('a', 'cyrillic_ef'):
            self.e.select_range(0, 'end'); return 'break'

    def paste(self):
        try: t = self.root.clipboard_get()
        except Exception: t = ''
        if t.strip():
            self.url.set(t.strip()); self.folder = None; self.flab.config(text='')

    def prefill(self):
        try: t = self.root.clipboard_get().strip()
        except Exception: t = ''
        if re.search(r'(disk\.yandex|yadi\.sk|drive\.google|docs\.google|icloud\.com)', t) and not self.url.get():
            self.url.set(t); self.say('Ссылка подставлена из буфера обмена. Проверьте и нажмите «Запустить».')

    def pick(self):
        d = filedialog.askdirectory(title='Папка с фото ценников', initialdir=self.st.get('last_dir') or os.path.expanduser('~'))
        if d:
            self.folder = d; self.url.set(''); self.flab.config(text=os.path.basename(d) or d)
            self.st['last_dir'] = os.path.dirname(d); save_settings(self.st)

    def say(self, t): self.status.set(t)

    def add_log(self, t):
        self.log.config(state='normal'); self.log.insert('end', t + '\n'); self.log.see('end'); self.log.config(state='disabled')

    # ---------- запуск ----------
    def start(self):
        url = self.url.get().strip()
        if url == LINK_HINT: url = ''
        if not url and not self.folder:
            messagebox.showwarning('Фабрика цен', 'Вставьте ссылку на фото или нажмите «Выбрать папку».'); return
        key = {v: k for k, v in TITLES.items()}[self.chain.get()]
        self.st['chain'] = key; save_settings(self.st)
        cmd = [sys.executable, '-u', '-m', 'fabrika', 'run', '--chain', key]
        cmd += ['--url', url] if url else ['--photos', self.folder]
        if self.section.get() != 'Авто': cmd += ['--section', self.section.get()]
        self.lines = []; self.result = None; self.out_dir = None
        self.log.config(state='normal'); self.log.delete('1.0', 'end'); self.log.config(state='disabled')
        self.pb.config(mode='indeterminate'); self.pb.start(12)
        self.say('Скачиваю фото по ссылке…' if url else 'Запускаю распознавание…')
        self.go.config(state='disabled'); self.stop_b.config(state='normal'); self.open_b.config(state='disabled')
        os.makedirs(HOME, exist_ok=True)
        env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8')
        self.logf = open(os.path.join(HOME, 'журнал.txt'), 'a', encoding='utf-8')
        self.logf.write(f'\n===== {time.strftime("%d.%m.%Y %H:%M:%S")} {" ".join(cmd[3:])}\n')
        self.proc = subprocess.Popen(cmd, cwd=PKG_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                                     errors='replace', env=env, bufsize=1, start_new_session=True)
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()

    def _reader(self, p):
        for l in p.stdout: self.q.put(('line', l.rstrip('\n')))
        self.q.put(('done', p.wait()))

    def poll(self):
        try:
            while True:
                kind, v = self.q.get_nowait()
                if kind == 'line': self.on_line(v)
                else: self.on_done(v)
        except queue.Empty: pass
        self.root.after(150, self.poll)

    def _determinate(self, i, n):
        if str(self.pb.cget('mode')) != 'determinate': self.pb.stop(); self.pb.config(mode='determinate')
        self.pb['value'] = 100.0 * i / max(n, 1)

    def on_line(self, l):
        self.lines.append(l)
        try: self.logf.write(l + '\n'); self.logf.flush()
        except Exception: pass
        if l.startswith('Traceback') or l.startswith('  File'): return
        m = re.match(r'\[скачано (\d+)/(\d+)\]', l)
        if m:
            self._determinate(int(m[1]), int(m[2])); self.say(f'Скачиваю фото: {m[1]} из {m[2]}'); return
        m = re.match(r'\[(\d+)/(\d+)\].*осталось ~([\d.]+) мин', l)
        if m:
            self._determinate(int(m[1]), int(m[2])); self.say(f'Распознаю ценники: фото {m[1]} из {m[2]}, осталось примерно {m[3]} мин'); return
        if l.startswith('Папка для фото:'): self.out_dir = l.split(':', 1)[1].strip()
        if l.startswith('кадров:'): self.say('Распознаю ценники… ' + l)
        if l.startswith('Разброс по группам мониторинга'): self.say('Раскладываю фото по группам мониторинга и собираю Excel…')
        if l.startswith('Excel:'): self.result = l.split(':', 1)[1].strip()
        if l.startswith(('Python ', '  (жёстких')): return
        self.add_log(l)

    def on_done(self, code):
        self.pb.stop(); self.go.config(state='normal'); self.stop_b.config(state='disabled')
        try: self.logf.close()
        except Exception: pass
        stopped = getattr(self, '_stopped', False); self._stopped = False; self.proc = None
        if stopped:
            self.pb.config(mode='determinate'); self.pb['value'] = 0
            self.say('Остановлено. При повторном запуске той же папки готовые фото заново не распознаются.'); return
        if code == 0 and self.result and os.path.exists(self.result):
            self.pb.config(mode='determinate'); self.pb['value'] = 100
            self.say('Готово! Excel открыт, папка с результатом — в Finder.')
            self.open_b.config(state='normal'); self.open_result(); return
        self.pb.config(mode='determinate'); self.pb['value'] = 0
        msg = human_error(self.lines, code)
        self.say('Ошибка: ' + msg)
        messagebox.showerror('Фабрика цен — ошибка', msg)

    def open_result(self):
        if self.result and os.path.exists(self.result):
            subprocess.Popen(['open', self.result])
            subprocess.Popen(['open', os.path.dirname(self.result)])

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self._stopped = True
            try: os.killpg(self.proc.pid, 15)
            except Exception: self.proc.terminate()

    def close(self):
        if self.proc and self.proc.poll() is None:
            if not os.environ.get('FABRIKA_GUI_AUTOCLOSE') and not messagebox.askyesno('Фабрика цен', 'Идёт обработка. Остановить и закрыть?'):
                return
            self.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    try: root.tk.call('tk', 'appname', 'Фабрика цен')
    except Exception: pass
    App(root)
    root.lift(); root.attributes('-topmost', True); root.after(800, lambda: root.attributes('-topmost', False))
    root.mainloop()


if __name__ == '__main__':
    main()
