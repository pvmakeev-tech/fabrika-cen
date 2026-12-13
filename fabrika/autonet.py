# -*- coding: utf-8 -*-
"""Патч 35. Смешанный альбом: EXIF + OCR каждого кадра, автоматически принятый план.
Не меняет Recognizer, цены и форматы выгрузки. Сомнения — отдельные файлы, не пауза.
"""
import copy
import datetime as dt
import hashlib
import json
import os
import re
import shutil
from collections import Counter
from pathlib import Path

SCHEMA = 2
GAP_SECONDS = 600
UNKNOWN = 'Проверить'


def write_json(path, data):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(path) + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def media_files(folder, prefer='orig', skip=()):
    """Без слияния одинаковых IMG_номеров из РАЗНЫХ подпапок. Live Photo остаётся фото."""
    from fabrika.run import EXT, PREF, SKIP_DIRS
    by = {}; skip = {os.path.realpath(p) for p in skip}
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d not in SKIP_DIRS
                         and os.path.realpath(os.path.join(root, d)) not in skip)
        for name in sorted(files):
            ext = Path(name).suffix.lower()
            if ext not in EXT or name.startswith('.') or re.search(r'__v\d{6}_t\d{5}\.jpg$', name, re.I): continue
            key = (root, Path(name).stem.casefold())
            rank = PREF[ext] if prefer == 'orig' or ext in ('.mov', '.mp4', '.m4v') else -PREF[ext]
            if key not in by or rank < by[key][0]: by[key] = (rank, os.path.abspath(os.path.join(root, name)))
    return sorted(p for _, p in by.values())


def stamps(files):
    return [[p, os.stat(p).st_size, os.stat(p).st_mtime_ns] for p in files]


def capture_time(path):
    """EXIF DateTimeOriginal (+OffsetTimeOriginal); не подменяется временем скачивания."""
    from fabrika.video import is_video, creation_time
    if is_video(path):
        value = creation_time(path)
        return value.isoformat(timespec='seconds') if value else None
    from PIL import Image
    import pillow_heif
    pillow_heif.register_heif_opener()
    try:
        with Image.open(path) as im:
            ex = im.getexif(); sub = ex.get_ifd(34665)
            value = sub.get(36867) or sub.get(36868) or ex.get(306)
            if not value: return None
            date = dt.datetime.strptime(str(value).strip('\x00'), '%Y:%m:%d %H:%M:%S')
            off = sub.get(36881) or sub.get(36880)
            if off and re.fullmatch(r'[+-]\d\d:\d\d', str(off)):
                sign = 1 if off[0] == '+' else -1
                date = date.replace(tzinfo=dt.timezone(sign * dt.timedelta(hours=int(off[1:3]), minutes=int(off[4:6]))))
                date = date.astimezone().replace(tzinfo=None)
            return date.isoformat(timespec='seconds')
    except Exception: return None


def evidence(path, ocr):
    from fabrika.core import load_image
    from fabrika.detect import SIGN
    import cv2
    im = load_image(path); h, w = im.shape[:2]; scale = min(1.0, 1600 / max(h, w))
    if scale < 1: im = cv2.resize(im, (max(1, int(w * scale)), max(1, int(h * scale))))
    text = ' '.join(x[4] for x in ocr(im)).lower()
    # «Апельсин» also occurs in juice/liqueur product names; alone it is NOT a chain identifier.
    patterns = dict(SIGN, pyat=SIGN['pyat'].replace('апельсин|', ''))
    scores = {k: min(3, len(re.findall(rx, text))) for k, rx in patterns.items()}
    ranked = sorted(scores, key=lambda k: -scores[k]); first, second = ranked[:2]
    ch = first if scores[first] and scores[first] >= 2 * max(scores[second], 0.5) else None
    return dict(chain=ch, scores=scores)


def _vote(rows):
    votes = Counter(r.get('chain') for r in rows if r.get('chain'))
    if not votes: return None
    best, n = votes.most_common(1)[0]
    return best if n >= 2 and n / sum(votes.values()) >= .7 else None


def group_rows(rows, gap_seconds=GAP_SECONDS):
    """Временные блоки, устойчивые смены сети (>=2 кадра), голосование блока.
    Без EXIF — только непосредственные признаки; между разными сетями неизвестные не угадываются.
    Один противоречащий кадр не меняет сеть блока и уходит в неопределённые.
    """
    dated = sorted((r for r in rows if r.get('taken')), key=lambda r: (r.get('clip_taken') or r['taken'], r.get('clip') or r['file'], r['taken'], r['file']))
    blocks = []
    for row in dated:
        if not blocks or (dt.datetime.fromisoformat(row.get('clip_taken') or row['taken']) - dt.datetime.fromisoformat(blocks[-1][-1].get('clip_taken') or blocks[-1][-1]['taken'])).total_seconds() > gap_seconds:
            blocks.append([])
        blocks[-1].append(row)
    groups, unknown = [], []
    for block in blocks:
        # Find persistent runs of direct per-frame evidence, ignoring unlabelled frames.
        runs = []
        for i, row in enumerate(block):
            if not row.get('chain'): continue
            if not runs or runs[-1]['chain'] != row['chain']: runs.append(dict(chain=row['chain'], idx=[]))
            runs[-1]['idx'].append(i)
        stable = [r for r in runs if len(r['idx']) >= 2]
        # Adjacent stable runs of the same chain are one store (an isolated conflicting frame is unknown).
        merged = []
        for run in stable:
            if merged and merged[-1]['chain'] == run['chain']: merged[-1]['idx'] += run['idx']
            else: merged.append(dict(chain=run['chain'], idx=list(run['idx'])))
        if len(merged) <= 1:
            ch = _vote(block)
            keep = []
            for row in block:
                if ch and not row.get('error') and row.get('chain') in (None, ch): keep.append(row)
                elif row.get('chain') and len(block) == 1 and not row.get('error'): keep.append(row); ch = row['chain']
                else: unknown.append(row)
            if keep: groups.append(dict(chain=ch, rows=keep))
        else:
            # Borders without evidence remain unknown. Do not guess a transition by file name.
            buckets = [[] for _ in merged]
            for i, row in enumerate(block):
                owner = None
                for n, run in enumerate(merged):
                    lo = 0 if n == 0 else run['idx'][0]
                    hi = len(block)-1 if n == len(merged)-1 else run['idx'][-1]
                    if lo <= i <= hi and not row.get('error') and row.get('chain') in (None, run['chain']): owner = n; break
                if owner is None: unknown.append(row)
                else: buckets[owner].append(row)
            groups.extend(dict(chain=r['chain'], rows=b) for r, b in zip(merged, buckets) if b)
    undated = {}
    for row in rows:
        if row.get('taken'): continue
        if row.get('chain') and not row.get('error'): undated.setdefault(row['chain'], []).append(row)
        else: unknown.append(row)
    groups.extend(dict(chain=k, rows=v) for k, v in sorted(undated.items()))
    for i, g in enumerate(groups, 1): g['id'] = f'{i:02d}_{g["chain"]}'
    assert sum(len(g['rows']) for g in groups) + len(unknown) == len(rows)
    return groups, unknown


# Folder/album hints are metadata, not new OCR rules. Unsupported photo profiles are never borrowed.
NAME_TITLES = dict(lenta='Лента',auchan='Ашан',globus='Глобус',chizhik='Чижик',verny='Верный',metro='Метро',okey='Окей')
NAME_ALIASES = dict(lenta=('лента','lenta'),auchan=('ашан','auchan'),globus=('глобус','globus'),chizhik=('чижик','chizhik'),verny=('верный','verny'),metro=('метро','metro'),okey=('окей','о кей','okey'))

def chain_title(chain):
    from fabrika.detect import TITLES
    return TITLES.get(chain, NAME_TITLES.get(chain,chain))

def name_chain(text):
    import unicodedata
    from fabrika.detect import NAME_ALIAS
    text=unicodedata.normalize('NFC',str(text or '')).casefold().replace('ё','е').replace('_',' ')
    aliases=dict(NAME_ALIAS,**NAME_ALIASES)
    hits={chain for chain,names in aliases.items() for alias in names if re.search(r'(?<![a-zа-я0-9])'+re.escape(alias)+r'(?![a-zа-я0-9])',text)}
    return next(iter(hits)) if len(hits)==1 else None

def folder_hint(photos, source_name=''):
    from fabrika import passport as PP
    album=PP.album_of(photos) if photos else ''
    # The album's actual title wins over generated download folders and UI descriptions.
    for source,text in [('название альбома',album),('название папки',os.path.basename(str(photos or '').rstrip('/'))),('название источника',source_name)]:
        chain=name_chain(text)
        if chain:return dict(chain=chain,title=chain_title(chain),source=source,text=text)
    return {}

def refresh_name_prior(plan,source_name=''):
    """Upgrade cached rc7 plans without OCR; explicit per-frame evidence always wins."""
    from fabrika.run import CHAINS
    plan=copy.deepcopy(plan);hint=folder_hint(plan['photos'],source_name or plan.get('source_name',''))
    chain=hint.get('chain');supported=chain in CHAINS;assigned=conflicts=0
    unsupported=[]
    for row in plan['rows']:
        if 'evidence_chain' not in row:
            # Old video votes may have labelled a frame with no direct sign.
            row['evidence_chain']=None if row.get('clip_vote') and not any((row.get('scores') or {}).values()) else row.get('chain')
        if not chain and plan.get('name_hint') and (row.get('hint_assigned') or row.get('hint_unsupported')):
            row['chain']=row['evidence_chain'];row.pop('hint_assigned',None);row.pop('hint_unsupported',None);row.pop('reason',None)
        if chain:
            row['chain']=row['evidence_chain'];row.pop('hint_assigned',None);row.pop('hint_unsupported',None)
            if not row.get('error') and not row.get('chain'):
                if supported:row['chain']=chain;row['hint_assigned']=True;assigned+=1
                else:row['hint_unsupported']=True;row['reason']='Сеть из названия: '+chain_title(chain)+'; фотопрофиль не поддержан, чужие правила не применены';unsupported.append(row)
            elif row.get('chain') and row['chain']!=chain:conflicts+=1
    groups,unknown=group_rows([r for r in plan['rows'] if not r.get('hint_unsupported')])
    if supported:
        # A majority of contrary signs must not swallow a named-chain frame (including an isolated one).
        for row in list(unknown):
            if row.get('chain')!=chain or row.get('error'):continue
            candidates=[]
            for group in groups:
                if group['chain']!=chain:continue
                distances=[]
                for peer in group['rows']:
                    if not row.get('taken') and not peer.get('taken'):distances.append(0)
                    elif row.get('taken') and peer.get('taken'):
                        distances.append(abs((dt.datetime.fromisoformat(row['taken'])-dt.datetime.fromisoformat(peer['taken'])).total_seconds()))
                if distances and min(distances)<=GAP_SECONDS:candidates.append((min(distances),group))
            if candidates:min(candidates,key=lambda x:x[0])[1]['rows'].append(row)
            else:groups.append(dict(chain=chain,rows=[row]))
            unknown.remove(row)
    unknown+=unsupported
    groups.sort(key=lambda g:min((r.get('clip_taken') or r.get('taken') or '9999',r['file']) for r in g['rows']))
    for i,group in enumerate(groups,1):group['id']=f'{i:02d}_{group["chain"]}'
    assert sum(len(g['rows']) for g in groups)+len(unknown)==len(plan['rows'])
    plan.pop('hint_info',None)
    plan.update(groups=groups,unknown=unknown,name_hint=hint,name_assigned=assigned,name_conflicts=conflicts,policy=44,source_name=source_name or plan.get('source_name',''))
    if chain:
        plan['hint_info']='Сеть из %s: %s; кадров без признаков: %d; с признаками другой сети: %d — другие сети отдельно, сомнения в «Проверить».'%(hint['source'],hint['title'],assigned,conflicts)
        if not supported:plan['hint_info']+=' Фотопрофиль этой сети не поддержан; кадры без признаков сохранены в «Проверить», без подмены сети.'
    plan['token']=token(plan)
    return plan


def prepare(photos, out, prefer='orig', limit=0, ocr=None, log=print, source_name=''):
    from fabrika import video as V
    from fabrika.core import Rapid
    out = os.path.abspath(out); os.makedirs(out, exist_ok=True)
    originals = media_files(photos, prefer, skip=[out])
    if limit: originals = originals[:limit]
    if not originals: raise ValueError('В папке нет фото и видео')
    files, vids = [], {}
    for source in originals:
        if V.is_video(source):
            # Different folders may contain different videos with the same IMG_ number.
            bucket = os.path.join(out, 'Видео_' + hashlib.sha256(source.encode()).hexdigest()[:12])
            selected, manifests = V.expand([source], bucket, log=log)
            files.extend(selected); vids.update(manifests)
        else: files.append(source)
    # Unreadable videos are retained as unknown originals, never silently lost.
    failed = [p for p in originals if V.is_video(p) and not (vids.get(os.path.abspath(p)) or {}).get('chosen')]
    vids = {p: m for p, m in vids.items() if m.get('chosen')}
    rows = []; ocr = ocr or Rapid(threads=2)
    for i, p in enumerate(files, 1):
        row = dict(file=p, taken=capture_time(p))
        try: row.update(evidence(p, ocr))
        except Exception as e: row.update(chain=None, scores={}, error=str(e))
        row['evidence_chain']=row.get('chain')
        rows.append(row)
        log(f'AUTONET_SCAN {i} {len(files)}')
    rows.extend(dict(file=p, taken=capture_time(p), chain=None, error='видео не прочитано') for p in failed)
    # Frames from overlapping clips must not be interleaved into alternating networks.
    # Vote within each clip first, then use its capture time and consecutive frames in the temporal block.
    for source, manifest in vids.items():
        clip_rows = []
        for row in rows:
            if any(row['file'] == os.path.join(manifest['dir'], c['file']) for c in manifest['chosen']):
                row['clip'] = source; row['clip_taken'] = capture_time(source); clip_rows.append(row)
        ch = _vote(clip_rows)
        votes = [r for r in clip_rows if r.get('chain')]
        if not ch and votes and len({r['chain'] for r in votes}) == 1 and max(max((r.get('scores') or {}).values(), default=0) for r in votes) >= 3:
            ch = votes[0]['chain']
        if ch:
            for row in clip_rows:
                if not row.get('error') and row.get('chain') in (None, ch): row['chain'] = ch; row['clip_vote'] = True
    groups, unknown = group_rows(rows)
    plan = dict(schema=SCHEMA, photos=os.path.abspath(photos), out=out, prefer=prefer, limit=limit,
                originals=stamps(originals), frames=stamps(files), rows=rows, groups=groups, unknown=unknown, videos=vids,
                gap_seconds=GAP_SECONDS)
    plan = refresh_name_prior(plan,source_name)
    write_json(os.path.join(out, 'автосортировка.json'), plan)
    return plan


def token(plan):
    return hashlib.sha256(json.dumps({k: v for k, v in plan.items() if k != 'token'}, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def validate(plan, photos, prefer='orig', limit=0):
    if plan.get('schema') != SCHEMA or plan.get('token') != token(plan): raise ValueError('План автосортировки повреждён')
    if os.path.abspath(photos) != plan['photos'] or prefer != plan['prefer'] or limit != plan['limit']:
        raise ValueError('План относится к другому источнику/режиму')
    originals = media_files(photos, prefer, skip=[plan['out']])
    if limit: originals = originals[:limit]
    if stamps(originals) != plan['originals'] or stamps([x[0] for x in plan['frames']]) != plan['frames']:
        raise ValueError('Фото/видео изменились после определения сети. Запустите автосортировку заново')


def question(plan):
    names = ', '.join(f'{chain_title(g["chain"])} {len(g["rows"])}' for g in plan['groups']) or 'сети уверенно не определены'
    n = len(plan['groups'])
    noun = 'магазин' if n % 10 == 1 and n % 100 != 11 else 'магазина' if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else 'магазинов'
    return f'Нашёл {n} {noun}: {names} — ' + ('распознаю. ' if n else 'сохраняю для проверки. ') + f'Неопределённых кадров: {len(plan["unknown"])} — в отдельной папке «Проверить».'


def place_unknown(plan):
    root = Path(plan['out']) / UNKNOWN; root.mkdir(exist_ok=True)
    for i, row in enumerate(plan['unknown'], 1):
        p = Path(row['file']); dest = root / f'{i:04d}_{p.name}'
        if not dest.exists(): shutil.copy2(p, dest)
    write_json(root/'причины.json', plan['unknown'])
    return str(root)


def run_auto(a):
    from fabrika import passport as PP, video as V
    from fabrika.run import run
    from fabrika.detect import TITLES
    photos = os.path.abspath(os.path.expanduser(a.photos))
    plan_path = getattr(a, 'autonet_plan', None)
    source_name=getattr(a,'source_name','')
    if plan_path:out=os.path.dirname(os.path.abspath(plan_path))
    else:
        key=hashlib.sha256(photos.encode()).hexdigest()[:16]
        out=os.path.abspath(a.out) if a.out else os.path.join(PP.home(),'Автосортировка',key)
        plan_path=os.path.join(out,'автосортировка.json')
    try:
        with open(plan_path,encoding='utf-8') as f:plan=json.load(f)
        validate(plan,photos,a.prefer,a.limit)
    except (OSError,ValueError,KeyError) as e:
        if getattr(a,'autonet_plan',None):print('Сохранённый план недоступен или устарел — автоматически пересканирую: '+str(e),flush=True)
        plan=prepare(photos,out,a.prefer,a.limit,source_name=source_name)
    plan=refresh_name_prior(plan,source_name)
    write_json(plan_path,plan)
    for video, manifest in plan['videos'].items():
        print(f'видео {os.path.basename(video)}: {len(manifest["chosen"])} кадров выбрано из {manifest["frames"]} (кэш автосортировки)', flush=True)
    print('AUTONET_ACCEPT '+json.dumps(dict(path=plan_path,token=plan['token'],message=question(plan)),ensure_ascii=False),flush=True)
    if plan.get('hint_info'):print('AUTONET_INFO '+plan['hint_info'],flush=True)
    unknown_dir = place_unknown(plan)
    total = len(plan['rows']); complete = len(plan['unknown']); results = []
    print(f'AUTONET_PROGRESS {complete} {total}', flush=True)
    for g in plan['groups']:
        child = copy.copy(a); child.chain = g['chain']; child.url = None
        child.out = os.path.join(plan['out'], 'прогон_' + plan['token'][:12], g['id']); child.chain_how = 'авто: EXIF + голосование по кадрам' + (' + название папки/альбома' if plan.get('name_hint') else '')
        child._autonet_files = [r['file'] for r in g['rows']]
        wanted = set(child._autonet_files)
        child._autonet_videos = {}
        for source, manifest in plan['videos'].items():
            chosen = [c for c in manifest['chosen'] if os.path.join(manifest['dir'], c['file']) in wanted]
            if chosen: child._autonet_videos[source] = dict(manifest, chosen=chosen)
        def progress(n, count, base=complete): print(f'AUTONET_PROGRESS {base+n} {total}', flush=True)
        child._autonet_progress = progress
        print(f'Автосортировка: {TITLES[g["chain"]]} · {len(g["rows"])} кадров', flush=True)
        xl = run(child)
        pas = PP.load(child.out) or {}
        results.append(dict(id=g['id'], chain=child.chain, title=TITLES[child.chain], out=child.out, excel=xl,
                            photos=pas.get('photos', 0), tags=pas.get('tags', 0), errors=pas.get('errors', 0), groups=pas.get('groups', {})))
        complete += len(g['rows']); print(f'AUTONET_PROGRESS {complete} {total}', flush=True)
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Автосортировка'
    ws.append(['Магазин', 'Сеть', 'Кадров', 'Ценников', 'Ошибок чтения', 'Excel', 'Папка'])
    for r in results: ws.append([r['id'], r['title'], r['photos'], r['tags'], r['errors'], r['excel'], r['out']])
    ws.append(['Неопределённые', '', len(plan['unknown']), '', '', '', unknown_dir])
    for col in ('F','G'): ws.column_dimensions[col].width = 70
    xl = os.path.join(plan['out'], 'Автосортировка.xlsx'); wb.save(xl)
    summary = dict(plan=plan_path, results=results, unknown=len(plan['unknown']), unknown_dir=unknown_dir, photos=total,
                   tags=sum(r['tags'] for r in results), excel=xl, pct=100, name_hint=plan.get('name_hint',{}), name_conflicts=plan.get('name_conflicts',0), hint_info=plan.get('hint_info',''))
    summary_path = os.path.join(plan['out'], 'итог_автосортировки.json'); write_json(summary_path, summary)
    print('AUTONET_DONE ' + summary_path, flush=True)
    print('Excel: ' + xl, flush=True)
    return xl
