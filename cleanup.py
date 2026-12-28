"""Permanently delete verified recordings and approved local clips separately."""
import asyncio
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from topics import norm
from common import HOME, read, write, identity
from publisher import MANAGE, check_account

ROOT = Path.home()/'Downloads'/'抖音直播'
NEXT = 0
CARD = 'article[class*="creator-work-card"]'
BLOCK = re.compile('审核中|审核未通过|未通过|不通过|审核失败|已下架|待审核|复审|申诉|违规|限制|处理中|转码中|发布中|定时发布|待发布|发布失败|已删除')
POSITIVE = re.compile(r'^(?:审核通过|已通过审核|已通过|已发布|发布成功)(?:\s*[（(]?\d+[）)]?)?$')


def passed(text, status, scope):
    if BLOCK.search(text):
        return False
    return bool(POSITIVE.fullmatch(scope) or
                any(POSITIVE.fullmatch(s.strip()) for s in status.splitlines()))


async def cards(page, wanted=None):
    await page.goto(MANAGE,wait_until='domcontentloaded',timeout=90000)
    await page.locator(CARD).first.wait_for(state='visible',timeout=30000)
    scope = ''
    # Confirm the platform's own review filter, not a page-wide text match.
    selection = page.locator('[class*="content-select-selection-text"]')
    review = selection.filter(has_text=re.compile('^审核状态$'))
    if await review.count()==1:
        await review.click()
        await asyncio.sleep(1)
        option = page.get_by_text(POSITIVE)
        for choice in await option.all():
            if not await choice.is_visible() or await choice.evaluate("e=>!!e.closest('article')"):
                continue
            label = (await choice.inner_text()).strip()
            await choice.click()
            await asyncio.sleep(4)
            if label in [s.strip() for s in await selection.all_inner_texts()]:
                scope = label
            break
    if scope and wanted:
        for _ in range(12):
            titles = page.locator(CARD+' [class*="creator-work-card__title"]')
            current = {t.strip() for t in await titles.all_inner_texts()}
            if wanted <= current or not current:
                break
            before = await titles.count()
            await page.locator(CARD).last.scroll_into_view_if_needed(timeout=5000)
            await asyncio.sleep(2)
            if await titles.count()<=before:
                break
    raw = await page.locator(CARD).evaluate_all("""els=>els.map(e=>{
        const field=n=>e.querySelector('[class*="creator-work-card__'+n+'"]')?.innerText||''
        const metrics = {};
        for(const label of e.querySelectorAll('[class*="metric-label"]')){
            const value = label.parentElement.querySelector('[class*="metric-value"]');
            if(value) metrics[label.innerText.trim()]=value.innerText.trim();
        }
        return {metrics,title:field('title').trim(),date:field('publish'),text:e.innerText,
            status:[field('labels'),field('status'),field('publish')].join('\\n')}
    })""")
    if not page.url.startswith(MANAGE):
        return [],''
    rows = []
    for r in raw:
        d = re.search(r'\d{4}年\d{1,2}月\d{1,2}日\s+\d\d?:\d\d',r['date'])
        stamp = None
        if d:
            stamp = datetime.strptime(d[0],'%Y年%m月%d日 %H:%M').replace(tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()
        rows.append(dict(title=r['title'],stamp=stamp,metrics=r.get('metrics',{}),passed=passed(r['text'],r['status'],scope)))
    return rows, scope


def confirmed(rows,title,state):
    # Accept exactly the submitted title or its complete known topic/mention suffix.
    expected = {norm(title), norm(state.get('display_title') or title)}
    matches = [r for r in rows if norm(r['title']) in expected]
    if len(matches)!=1:
        return False
    r = matches[0]
    return bool(r['passed'] and r['stamp'] and state['submitted']-60<=r['stamp']<=state['posted']+60)


def pairs(data, cfg):
    """Only finalized recorder jobs with unambiguous one-to-one provenance."""
    if (not cfg.get('cleanup') or cfg.get('mode') not in ('on','paused') or not cfg.get('account')
            or data.get('status') != 'review' or data['ended'] < cfg['since']
            or set(data['results']) != set(data['snapshot'])):
        return {}
    result = {}
    for raw, item in data['results'].items():
        if item.get('skipped'):
            continue
        src, clip = Path(raw), Path(item['file'])
        if (item.get('source') != raw or src.parent.parent != ROOT or
                not any(str(src.parent) == part['folder'] and src.name.startswith(part['anchor']+'_')
                        for part in data['sources']) or clip.parent != src.parent/'切片'
                or clip.suffix != '.mp4' or src.suffix not in ('.mp4','.ts') or clip.stem in result):
            return {}
        originals = {src: data['snapshot'][raw]}
        ts = src.with_suffix('.ts')
        if src.suffix == '.ts' and data.get('originals',{}).get(raw) != data['snapshot'][raw]:
            return {}
        if str(ts) in data.get('originals', {}):
            originals[ts] = data['originals'][str(ts)]
        result[clip.stem] = (clip, item, originals)
    return result


def unchanged(path, signature):
    return (path.resolve() == path and path.is_file() and not path.is_symlink()
            and identity(path) == signature and signature[0] > 0)


def validate(clip, expected):
    probe = subprocess.run(['ffprobe','-v','error','-show_streams','-of','json',str(clip)],
                           capture_output=True, check=True, timeout=30)
    streams = json.loads(probe.stdout)['streams']
    video, = [s for s in streams if s['codec_type']=='video']
    audio, = [s for s in streams if s['codec_type']=='audio']
    v, a = float(video['duration']), float(audio['duration'])
    if not ((video['width'],video['height']) == (1080,1920) and 29.9 <= v <= 90.1
            and abs(v-expected) <= .25 and abs(v-a) <= .25
            and abs(float(video['start_time'])-float(audio['start_time'])) <= .25):
        raise ValueError('切片规格或音画时间异常')
    result = subprocess.run(['ffmpeg','-nostdin','-v','error','-xerror','-threads','2',
                             '-i',str(clip),'-map','0:v:0','-map','0:a:0',
                             '-progress','pipe:1','-f','null','-'],
                            capture_output=True, check=True, timeout=300)
    frames = re.findall(rb'^frame=(\d+)', result.stdout, re.M)
    if result.stderr or not frames or int(frames[-1]) < (v-.25)*30:
        raise ValueError('切片解码不完整')


def delete_original(path, signature):
    if (path.parent.parent != ROOT or path.parent.name == '切片'
            or path.suffix not in ('.ts', '.mp4') or not unchanged(path,signature)):
        raise ValueError('原片路径或文件记录不匹配')
    path.unlink()


def delete_clip(path, signature):
    if (path.parent.parent.parent != ROOT or path.parent.name != '切片'
            or path.suffix != '.mp4' or not unchanged(path,signature)):
        raise ValueError('切片路径或文件记录不匹配')
    path.unlink()


def current(job, data, cfg):
    return read(HOME/'auto.json') == cfg and read(job) == data


async def clean_sources(cfg, only=None):
    for job in (HOME/'queue').glob('*.json'):
        if only is not None and job != only:
            continue
        data = read(job)
        for title, (clip, item, originals) in pairs(data,cfg).items():
            if title in data.get('sources_recycled', {}):
                continue
            try:
                # A TS may already have been removed before a restart.
                deleted = data.get('originals_deleted', {})
                remaining = {p:s for p,s in originals.items() if deleted.get(str(p)) != s}
                files = {**remaining, clip:item['identity']}
                if not all(unchanged(p,sig) for p,sig in files.items()):
                    continue
                await asyncio.to_thread(validate,clip,item['duration'])
                if not current(job,data,cfg):
                    return
                if not all(unchanged(p,sig) for p,sig in files.items()):
                    continue
                # Keep the MP4 until the associated TS has been removed.
                for path, sig in sorted(remaining.items(), key=lambda pair: pair[0].suffix != '.ts'):
                    if not current(job,data,cfg) or not unchanged(clip,item['identity']):
                        return
                    delete_original(path,sig)
                    data.setdefault('originals_deleted', {})[str(path)] = sig
                    write(job,data)
                data.setdefault('sources_recycled', {})[title] = dict(
                    time=time.time(), identity=item['identity'], source=item['source'], method='unlink')
                write(job,data)
                print('切片验证通过，原片已永久删除', title, len(originals),flush=True)
            except Exception as exc:
                print('原片清理未完成',title,type(exc).__name__,flush=True)


async def source_worker(stop):
    while not stop.is_set():
        try:
            config = HOME/'auto.json'
            if config.is_file():
                cfg = read(config)
                if cfg.get('mode') == 'on':
                    await clean_sources(cfg)
        except Exception as exc:
            print('原片清理暂缓',type(exc).__name__,flush=True)
        await asyncio.sleep(30)


def pending_clips(job, data, cfg):
    for title, (clip,item,_) in pairs(data,cfg).items():
        done = data.get('sources_recycled',{}).get(title,{})
        if (title in data.get('clips_recycled',{}) or done.get('source') != item['source']
                or done.get('identity') != item['identity'] or not unchanged(clip,item['identity'])):
            continue
        receipt = HOME/'auto-results'/job.stem/(clip.name+'.json')
        if not receipt.is_file():
            continue
        state = read(receipt)
        if (state.get('account') == cfg['account'] and state.get('identity') == item['identity']
                and state.get('result','').startswith('已提交') and state['submitted'] >= data['ended']):
            yield title,clip,state


async def inspect_queue(page,cfg):
    global NEXT
    if time.monotonic() < NEXT:
        return
    NEXT = time.monotonic()+180
    jobs = list((HOME/'queue').glob('*.json'))
    wanted = {title for job in jobs for title,_,_ in pending_clips(job,read(job),cfg)}
    if not wanted:
        return
    if not await check_account(page,cfg['account']):
        print('无法核对账号，暂停清理',flush=True)
        return
    rows,_ = await cards(page,wanted)
    for job in jobs:
        data = read(job)
        for title,clip,state in pending_clips(job,data,cfg):
            if title not in wanted:
                continue
            marker = HOME/'auto-results'/job.stem/'approved-clips'/(clip.name+'.json')
            if not confirmed(rows,title,state):
                marker.unlink(missing_ok=True)
                continue
            if not marker.exists() or read(marker) != state:
                write(marker,state)
                continue
            if (not current(job,data,cfg) or not unchanged(clip,state['identity'])
                    or read(HOME/'auto-results'/job.stem/(clip.name+'.json')) != state):
                continue
            delete_clip(clip,state['identity'])
            data.setdefault('clips_recycled',{})[title] = time.time()
            if set(data['clips_recycled']) == set(pairs(data,cfg)):
                data.update(status='cleaned',recycled=time.time())
            write(job,data)
            print('审核通过，本地切片已永久删除',title,flush=True)
