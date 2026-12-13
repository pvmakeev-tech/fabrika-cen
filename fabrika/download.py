# -*- coding: utf-8 -*-
"""Скачивание фото по ссылке (Google Диск / Яндекс Диск / общий альбом iCloud) в обычную папку для распознавания.
Работает только с публичными ссылками («Доступ по ссылке» / «Поделиться»). Пароли и входы в аккаунт не нужны.
Качаются фото (.jpg .jpeg .heic .heif .png), видео (.mov .mp4 .m4v) и архивы .zip; архивы распаковываются рядом."""
import os, re, sys, time, json, zipfile, datetime
from urllib.parse import quote

PHOTO_EXT = ('.jpg', '.jpeg', '.heic', '.heif', '.png')
VIDEO_EXT = ('.mov', '.mp4', '.m4v')
MEDIA_EXT = PHOTO_EXT + VIDEO_EXT
KEEP_EXT = MEDIA_EXT + ('.zip',)
DEFAULT_ROOT = os.path.join(os.environ.get('FABRIKA_HOME') or os.path.expanduser('~/FabrikaNeutral'), 'Фото')  # предварительная 0.3.0 живёт в своей папке
YA_API = 'https://cloud-api.yandex.net/v1/disk/public/resources'
UA = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 15_0) FabrikaCen/0.2.1'}


class LinkError(Exception):
    """Ошибка с понятным русским текстом для пользователя."""


def say(msg):
    print(msg, flush=True)


def clean_url(text):
    m = re.search(r'https?://\S+', (text or '').strip())
    if not m:
        t = (text or '').strip()
        if re.match(r'^(disk\.yandex|yadi\.sk|drive\.google|docs\.google)', t): return 'https://' + t.split()[0]
        raise LinkError('Это не похоже на ссылку. Скопируйте ссылку целиком, она начинается с https://')
    return m.group(0).rstrip('.,;)»"\'')


def host_of(url):
    u = url.lower()
    if 'drive.google.com' in u or 'docs.google.com' in u: return 'gdrive'
    if re.search(r'(disk\.yandex\.[a-z]+|yadi\.sk|disk\.360\.yandex)', u): return 'yadisk'
    if 'photos.app.goo.gl' in u or 'photos.google.com' in u:
        raise LinkError('Ссылки на Google Фото пока не поддерживаются. Сложите фото в папку на Google Диске или Яндекс Диске и пришлите ссылку на папку.')
    if 'icloud.com' in u: return 'icloud'
    if 'cloud.mail.ru' in u:
        raise LinkError('Облако Mail.ru пока не поддерживается. Нужна ссылка на Google Диск или Яндекс Диск.')
    return 'direct'


def new_dest(root=None):
    root = os.path.expanduser(root or DEFAULT_ROOT)
    d = os.path.join(root, datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S'))
    os.makedirs(d, exist_ok=True)
    return d


def _wanted(name):
    return name.lower().endswith(KEEP_EXT) and not os.path.basename(name).startswith('.')


def _safe(name):
    name = re.sub(r'[\x00-\x1f/\\:]', '_', name).strip() or 'файл'
    return name[:180]


# ---------------- Яндекс Диск ----------------
def _ya_get(session, params, tries=6):
    import requests
    for k in range(tries):
        try:
            r = session.get(YA_API, params=params, headers=UA, timeout=60)
        except requests.RequestException:
            if k == tries - 1: raise LinkError('Нет связи с Яндекс Диском. Проверьте интернет (или VPN) и попробуйте ещё раз.')
            time.sleep(2 * (k + 1)); continue
        if r.status_code == 200: return r.json()
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(int(r.headers.get('Retry-After', 0) or 0) or 3 * (k + 1)); continue
        if r.status_code == 404:
            raise LinkError('Яндекс Диск: по ссылке ничего не найдено. Ссылка удалена, закрыта или скопирована не полностью. '
                            'Проверьте, что у папки включено «Поделиться → Доступ по ссылке».')
        if r.status_code == 403:
            raise LinkError('Яндекс Диск не даёт скачать по этой ссылке (доступ закрыт или запрещено скачивание). '
                            'Владелец должен включить доступ по ссылке и разрешить скачивание.')
        raise LinkError(f'Яндекс Диск ответил ошибкой {r.status_code}. Попробуйте позже.')
    raise LinkError('Яндекс Диск не отвечает (слишком много запросов). Подождите минуту и попробуйте снова.')


def _ya_list(session, key, path='/', rel=''):
    """Рекурсивно: список (относительный путь, ссылка на файл или None, путь на Диске, размер)."""
    out = []; off = 0
    while True:
        p = dict(public_key=key, limit=500, offset=off, fields='type,name,path,file,size,_embedded.items.type,_embedded.items.name,'
                 '_embedded.items.path,_embedded.items.file,_embedded.items.size,_embedded.total')
        if path != '/': p['path'] = path
        d = _ya_get(session, p)
        if path=='/' and not rel and isinstance(d.get('name'),str):session._fabrika_album_title=d['name']
        if d.get('type') == 'file':
            return [(_safe(d['name']), d.get('file'), path, d.get('size') or 0)]
        emb = d.get('_embedded') or {}; items = emb.get('items') or []
        for it in items:
            nm = _safe(it['name'])
            if it['type'] == 'dir':
                out += _ya_list(session, key, it['path'], os.path.join(rel, nm))
            elif _wanted(nm):
                out.append((os.path.join(rel, nm), it.get('file'), it['path'], it.get('size') or 0))
        off += len(items)
        if not items or off >= (emb.get('total') or 0): break
    return out


def _stream(session, url, target, size=0, tries=4):
    import requests
    if os.path.exists(target) and size and os.path.getsize(target) == size: return
    tmp = target + '.part'
    for k in range(tries):
        try:
            with session.get(url, headers=UA, stream=True, timeout=120) as r:
                if r.status_code != 200: raise requests.HTTPError(str(r.status_code))
                with open(tmp, 'wb') as f:
                    for ch in r.iter_content(1 << 16): f.write(ch)
            os.replace(tmp, target); return
        except Exception:
            if k == tries - 1: raise
            time.sleep(2 * (k + 1))


def _save_album_title(session,dest):
    """Only an explicit title already returned by the provider; no extra requests."""
    title=getattr(session,'_fabrika_album_title','')
    path=os.path.join(dest,'альбом.txt')
    if not isinstance(title,str) or not title.strip() or os.path.exists(path):return
    with open(path+'.tmp','w',encoding='utf-8') as f:f.write(title.strip()+'\n')
    os.replace(path+'.tmp',path)


def fetch_yadisk(url, dest, max_files=0):
    import requests
    s = requests.Session()
    say('Яндекс Диск: получаю список файлов…')
    files = _ya_list(s, url)
    if max_files: files = files[:max_files]
    if not files: return 0
    total = sum(f[3] for f in files)
    say(f'Найдено файлов: {len(files)} ({total/1e6:.0f} МБ)')
    for i, (rel, href, path, size) in enumerate(files, 1):
        target = os.path.join(dest, rel); os.makedirs(os.path.dirname(target), exist_ok=True)
        if not href:
            p = dict(public_key=url)
            if path and path != '/': p['path'] = path
            import requests as _r
            r = s.get(YA_API + '/download', params=p, headers=UA, timeout=60)
            if r.status_code != 200: raise LinkError(f'Яндекс Диск не отдал файл «{rel}» (ошибка {r.status_code}).')
            href = r.json().get('href')
        try:
            _stream(s, href, target, size)
        except Exception as e:
            raise LinkError(f'Не удалось скачать «{rel}» с Яндекс Диска: связь оборвалась. Запустите ещё раз — скачанное повторно не качается.') from e
        say(f'[скачано {i}/{len(files)}] {rel}')
    _save_album_title(s,dest)
    return len(files)



# ---------------- iCloud (общий альбом по публичной ссылке) ----------------
ICLOUD_PRIVATE = ('iCloud не даёт открыть альбом по этой ссылке. На iPhone: Фото → Альбомы → общий альбом → «Люди» (значок человечка) → '
                  'включите «Общедоступный веб-сайт» и скопируйте ссылку заново.')
IMG_TYPES = ('public.heic', 'public.heif', 'public.jpeg', 'public.png', 'public.jpg')
_B62 = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'


def _ic_token(url):
    m = re.search(r'/shared/album/([A-Za-z0-9_-]{10,})', url)
    if m: return 'ck', m.group(1)
    m = re.search(r'sharedalbum/?#([A-Za-z0-9]{10,})', url)
    if m: return 'stream', m.group(1)
    m = re.search(r'#(?:/)?([A-Za-z0-9_-]{15,})\s*$', url) or re.search(r'/(?:photos|share)/[#/]*([A-Za-z0-9_-]{15,})', url)
    if m: return 'ck', m.group(1)
    raise LinkError('Не понимаю эту ссылку iCloud. Нужна ссылка на общий альбом: photos.icloud.com/shared/album/… или icloud.com/sharedalbum/#…')


def _ic_post(session, url, body, tries=3):
    import requests
    for k in range(tries):
        try:
            r = session.post(url, data=json.dumps(body), timeout=(10, 45),
                             headers=dict(UA, **{'Content-Type': 'text/plain', 'Origin': 'https://www.icloud.com'}))
        except requests.RequestException:
            if k == tries - 1: raise LinkError('Нет связи с iCloud. Проверьте интернет (или VPN) и попробуйте ещё раз.')
            time.sleep(2 * (k + 1)); continue
        if r.status_code >= 500 or r.status_code == 429:
            time.sleep(3 * (k + 1)); continue
        return r
    raise LinkError('iCloud не отвечает. Подождите минуту и попробуйте снова.')


def _ic_ck_list(session, token):
    """Новые общие альбомы (photos.icloud.com/shared/album/…): CloudKit, публичный доступ по ключу ссылки."""
    import urllib.parse as U
    r = _ic_post(session, 'https://ckdatabasews.icloud.com/database/1/com.apple.photos.cloud/production/public/records/resolve?'
                 + U.urlencode(dict(remapEnums='true', getCurrentSyncToken='true', sharing_url_key=token)), {'shortGUIDs': [{'value': token}]})
    if r.status_code != 200: raise LinkError(ICLOUD_PRIVATE)
    res = (r.json().get('results') or [{}])[0]
    apa = res.get('anonymousPublicAccess') or {}
    if res.get('serverErrorCode') or not apa.get('token') or not res.get('zoneID'):
        if res.get('requireAppleLogin'): raise LinkError('Этот альбом iCloud открывается только после входа в Apple ID. ' + ICLOUD_PRIVATE)
        raise LinkError(ICLOUD_PRIVATE)
    base = (apa.get('databasePartition') or 'https://ckdatabasews.icloud.com').rstrip('/')
    scope = (res.get('databaseScope') or 'SHARED').lower()
    url = (f'{base}/database/1/com.apple.photos.cloud/production/{scope}/records/query?'
           + U.urlencode(dict(remapEnums='true', getCurrentSyncToken='true', sharing_url_key=token, publicAccessAuthToken=apa['token'])))
    masters = {}; used = []; marker = None
    for _ in range(500):
        body = {'query': {'recordType': 'CPLAssetAndMasterByAssetDateWithoutHiddenOrDeleted',
                          'filterBy': [{'fieldName': 'direction', 'comparator': 'EQUALS', 'fieldValue': {'value': 'ASCENDING', 'type': 'STRING'}}]},
                'zoneID': res['zoneID'], 'resultsLimit': 200}
        if marker: body['continuationMarker'] = marker
        q = _ic_post(session, url, body)
        if q.status_code != 200: raise LinkError(ICLOUD_PRIVATE)
        j = q.json(); recs = j.get('records') or []
        for rec in recs:
            f = rec.get('fields') or {}
            if rec.get('recordType') == 'CPLMaster': masters[rec['recordName']] = f
            elif rec.get('recordType') == 'CPLAsset':
                mr = ((f.get('masterRef') or {}).get('value') or {}).get('recordName')
                if mr and mr not in used: used.append(mr)
        marker = j.get('continuationMarker')
        if not marker or not recs: break
    order = used or list(masters)
    out = []
    for i, mid in enumerate(order, 1):
        f = masters.get(mid)
        if not f: continue
        typ = (f.get('resOriginalFileType') or f.get('itemType') or {}).get('value', '')
        res_ = None
        for key in ('resOriginalRes', 'resJPEGFullRes', 'resJPEGMedRes'):
            v = (f.get(key) or {}).get('value') or {}
            if v.get('downloadURL'):
                if key != 'resOriginalRes': typ = (f.get(key.replace('Res', 'FileType')) or {}).get('value', 'public.jpeg')
                res_ = v; break
        if not res_ or (typ and typ not in IMG_TYPES): continue
        try:
            import base64; name = base64.b64decode(f['filenameEnc']['value']).decode('utf-8')
        except Exception:
            name = f'IMG_{i:04d}'
        ext = {'public.heic': '.HEIC', 'public.heif': '.HEIF', 'public.png': '.PNG'}.get(typ, '.JPG')
        if os.path.splitext(name)[1].lower() not in PHOTO_EXT: name = os.path.splitext(name)[0] + ext
        out.append((_safe(name), res_['downloadURL'].replace('${f}', quote(name)), res_.get('size') or 0))
    return out


def _ic_stream_list(session, token):
    """Классические общие альбомы (icloud.com/sharedalbum/#…): sharedstreams webstream + webasseturls."""
    c = token[0]
    part = _B62.index(token[1]) if c == 'A' else (_B62.index(token[1]) * 62 + _B62.index(token[2]) if c == 'B' else 23)
    host = f'p{part:02d}-sharedstreams.icloud.com'
    for _ in range(3):
        r = _ic_post(session, f'https://{host}/{token}/sharedstreams/webstream', {'streamCtag': None})
        if r.status_code == 330:
            host = (r.json() or {}).get('X-Apple-MMe-Host') or r.headers.get('X-Apple-MMe-Host') or host; continue
        break
    if r.status_code != 200: raise LinkError(ICLOUD_PRIVATE)
    body=r.json()
    if isinstance(body.get('streamName'),str):session._fabrika_album_title=body['streamName']
    photos = body.get('photos') or []
    best = {}
    for ph in photos:
        if ph.get('mediaAssetType') == 'video': continue
        ders = ph.get('derivatives') or {}
        cand = [d for d in ders.values() if d.get('checksum')]
        if not cand: continue
        d = max(cand, key=lambda d: (int(d.get('width') or 0) * int(d.get('height') or 0), int(d.get('fileSize') or 0)))
        best[ph['photoGuid']] = (d['checksum'], int(d.get('fileSize') or 0), ph.get('dateCreated', ''))
    urls = {}
    guids = list(best)
    for i in range(0, len(guids), 25):
        r = _ic_post(session, f'https://{host}/{token}/sharedstreams/webasseturls', {'photoGuids': guids[i:i + 25]})
        if r.status_code != 200: raise LinkError('iCloud не отдал ссылки на фото. Попробуйте ещё раз.')
        for ck, it in (r.json().get('items') or {}).items():
            urls[ck] = 'https://' + it['url_location'] + it['url_path']
    out = []
    for n, g in enumerate(guids, 1):
        ck, size, _ = best[g]
        if ck not in urls: continue
        path = urls[ck].split('?')[0]
        ext = os.path.splitext(path)[1].lower() if os.path.splitext(path)[1].lower() in PHOTO_EXT else '.jpg'
        out.append((f'IMG_{n:04d}{ext}', urls[ck], size))
    return out


def fetch_icloud(url, dest, max_files=0):
    import requests
    s = requests.Session()
    kind, token = _ic_token(url)
    say('iCloud: получаю список фото альбома…')
    files = _ic_ck_list(s, token) if kind == 'ck' else _ic_stream_list(s, token)
    if max_files: files = files[:max_files]
    if not files: return 0
    seen = set(); total = sum(f[2] for f in files)
    say(f'Найдено фото: {len(files)}' + (f' ({total/1e6:.0f} МБ)' if total else ''))
    for i, (name, href, size) in enumerate(files, 1):
        base, ext = os.path.splitext(name); nm = name; k = 1
        while nm.lower() in seen: k += 1; nm = f'{base}_{k}{ext}'
        seen.add(nm.lower())
        try:
            _stream(s, href, os.path.join(dest, nm), size)
        except Exception as e:
            raise LinkError(f'Не удалось скачать «{nm}» из iCloud (связь оборвалась или ссылка устарела). Запустите ещё раз.') from e
        say(f'[скачано {i}/{len(files)}] {nm}')
    _save_album_title(s,dest)
    return len(files)


# ---------------- Google Диск ----------------
def _gd_ids(url):
    m = re.search(r'/folders/([\w-]{10,})', url)
    if m: return 'folder', m.group(1)
    m = re.search(r'/(?:file|document|spreadsheets|presentation)/d/([\w-]{10,})', url) or re.search(r'[?&]id=([\w-]{10,})', url)
    if m: return 'file', m.group(1)
    raise LinkError('Не понимаю эту ссылку Google Диска. Нужна ссылка на папку (…/drive/folders/…) или на файл (…/file/d/…).')


def _gd_list(gid, dest):
    """Список файлов папки Google Диска (рекурсивно), без документов Google (Docs/Sheets — это не фото)."""
    from collections import namedtuple
    F = namedtuple('F', 'id path local_path')
    try:
        from gdown.download_folder import _download_and_parse_google_drive_link, _get_directory_structure, _get_session
        sess, _ = _get_session(proxy=None, use_cookies=False, user_agent='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                               '(KHTML, like Gecko) Chrome/98.0.4758.102 Safari/537.36', cookies_file=None)
        try:
            root = _download_and_parse_google_drive_link(sess=sess, folder_id=gid, quiet=True, verify=True, timeout=60)
        finally:
            sess.close()
        out = []
        for f, path in _get_directory_structure(gdrive_file=root, previous_path=''):
            if f is None or f.is_google_native(): continue
            out.append(F(f.id, path, os.path.join(dest, path)))
        return out
    except (ImportError, TypeError):
        import gdown
        return gdown.download_folder(id=gid, output=dest, quiet=True, skip_download=True)


GD_PRIVATE = ('Google Диск не даёт скачать по этой ссылке. Откройте доступ: «Поделиться → Общий доступ → Все, у кого есть ссылка» '
              'и скопируйте ссылку заново.')


def fetch_gdrive(url, dest, max_files=0):
    try:
        import gdown
    except ImportError:
        raise LinkError('Не установлен модуль для Google Диска (gdown). Запустите установку обновления 0.2.1 (setup_mac.sh).')
    from gdown.exceptions import FileURLRetrievalError
    kind, gid = _gd_ids(url)
    import io, contextlib
    if kind == 'file':
        say('Google Диск: скачиваю файл…')
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                p = gdown.download(id=gid, output=dest + os.sep, quiet=True, resume=True, retries=3)
        except FileURLRetrievalError:
            raise LinkError(GD_PRIVATE)
        except Exception as e:
            raise LinkError(_net_or(e, 'Google Диск'))
        if not p: raise LinkError(GD_PRIVATE)
        if not _wanted(p):
            os.remove(p)
            raise LinkError('По ссылке не фото и не zip-архив. Нужна ссылка на папку с фото, на фото или на .zip с фото.')
        say(f'[скачано 1/1] {os.path.basename(p)}'); return 1
    say('Google Диск: получаю список файлов…')
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            lst = _gd_list(gid, dest)
    except FileURLRetrievalError:
        raise LinkError(GD_PRIVATE)
    except LinkError:
        raise
    except Exception as e:
        raise LinkError(_net_or(e, 'Google Диск', GD_PRIVATE))
    if lst is None: raise LinkError(GD_PRIVATE)
    lst = [f for f in lst if _wanted(f.path)]
    if max_files: lst = lst[:max_files]
    if not lst: return 0
    say(f'Найдено файлов: {len(lst)}')
    for i, f in enumerate(lst, 1):
        os.makedirs(os.path.dirname(f.local_path), exist_ok=True)
        ok = False
        for k in range(3):
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    gdown.download(id=f.id, output=f.local_path, quiet=True, resume=True, retries=2)
                ok = True; break
            except FileURLRetrievalError:
                if k == 2: raise LinkError(f'Google Диск не отдал файл «{f.path}» (часто из-за лимита скачиваний Google). Подождите и запустите снова — скачанное повторно не качается.')
                time.sleep(3)
            except Exception as e:
                if k == 2: raise LinkError(_net_or(e, 'Google Диск'))
                time.sleep(3)
        say(f'[скачано {i}/{len(lst)}] {f.path}')
    return len(lst)


def _net_or(e, host, default=None):
    t = repr(e)
    if any(x in t for x in ('ConnectionError', 'Timeout', 'NameResolution', 'Max retries', 'SSLError')):
        return f'Нет связи с сервисом {host}. Проверьте интернет (или VPN) и попробуйте ещё раз.'
    return default or f'{host}: не удалось скачать ({t[:150]}).'


# ---------------- прямая ссылка на файл/архив ----------------
def fetch_direct(url, dest, max_files=0):
    import requests
    s = requests.Session()
    name = _safe(os.path.basename(url.split('?')[0])) or 'download'
    if not _wanted(name):
        raise LinkError('Поддерживаются ссылки на Google Диск, Яндекс Диск и общий альбом iCloud (или прямая ссылка на .zip / фото).')
    say('Скачиваю файл по прямой ссылке…')
    try:
        _stream(s, url, os.path.join(dest, name))
    except Exception as e:
        raise LinkError(_net_or(e, 'по ссылке', 'Не удалось скачать файл по ссылке.'))
    say(f'[скачано 1/1] {name}'); return 1


# ---------------- архивы ----------------
def unzip_all(dest):
    n = 0
    for root, _, fs in os.walk(dest):
        for f in fs:
            if not f.lower().endswith('.zip'): continue
            zp = os.path.join(root, f); out = os.path.join(root, os.path.splitext(f)[0])
            try:
                with zipfile.ZipFile(zp) as z:
                    for info in z.infolist():
                        nm = info.filename
                        if not (info.flag_bits & 0x800):  # имена из Windows-архивов (cp866)
                            try: nm = nm.encode('cp437').decode('cp866')
                            except Exception: pass
                        if info.is_dir() or '__MACOSX' in nm or not nm.lower().endswith(MEDIA_EXT): continue
                        parts = [_safe(p) for p in nm.replace('\\', '/').split('/') if p not in ('', '.', '..')]
                        if not parts: continue
                        t = os.path.join(out, *parts); os.makedirs(os.path.dirname(t), exist_ok=True)
                        with z.open(info) as src, open(t, 'wb') as dst:
                            while True:
                                b = src.read(1 << 16)
                                if not b: break
                                dst.write(b)
                        n += 1
            except zipfile.BadZipFile:
                raise LinkError(f'Архив «{f}» повреждён или скачался не полностью. Запустите ещё раз.')
            say(f'Архив «{f}» распакован')
    return n


def count_photos(folder):
    n = 0
    for root, dirs, fs in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in ('Результат_распознавания', 'Группы мониторинга', 'Секции')]
        n += sum(1 for f in fs if f.lower().endswith(MEDIA_EXT) and not f.startswith('.'))
    return n


def _drop_if_empty(dest):
    """Пустую папку от неудачной ссылки не оставляем."""
    try:
        left = [f for _, _, fs in os.walk(dest) for f in fs if f != 'ссылка.txt']
        if not left:
            import shutil; shutil.rmtree(dest)
    except Exception: pass


def fetch(url_text, dest=None, root=None, max_files=0):
    """Скачать по ссылке в новую папку. Возвращает путь к папке с фото. Ошибки — LinkError с русским текстом."""
    url = clean_url(url_text); h = host_of(url)
    dest = dest or new_dest(root); os.makedirs(dest, exist_ok=True)
    say(f'Папка для фото: {dest}')
    with open(os.path.join(dest, 'ссылка.txt'), 'w', encoding='utf-8') as f:
        f.write(url + '\n')
    fn = {'gdrive': fetch_gdrive, 'yadisk': fetch_yadisk, 'icloud': fetch_icloud, 'direct': fetch_direct}[h]
    try:
        fn(url, dest, max_files)
        unzip_all(dest)
        n = count_photos(dest)
        if not n:
            raise LinkError('По ссылке нет фото и видео (.jpg, .heic, .png, .mov, .mp4) — проверьте, что это нужная папка.')
    except LinkError:
        _drop_if_empty(dest); raise
    say(f'Фото скачано: {n}')
    return dest


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog='python -m fabrika fetch')
    ap.add_argument('--url', required=True); ap.add_argument('--dest', default=None); ap.add_argument('--max-files', type=int, default=0)
    a = ap.parse_args(argv)
    try:
        print('ПАПКА:', fetch(a.url, a.dest, max_files=a.max_files))
    except LinkError as e:
        print('ОШИБКА:', e, flush=True); sys.exit(2)


if __name__ == '__main__':
    main()
