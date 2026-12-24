"""Only recycle validated local media of a completed automatic job."""
import asyncio
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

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
    matches = [r for r in rows if r['title']==title]
    if len(matches)!=1:
        return False
    r = matches[0]
    return bool(r['passed'] and r['stamp'] and state['submitted']-60<=r['stamp']<=state['posted']+60)


def plan(job,data,cfg):
    if (data['status']!='review' or data['ended']<cfg['since']
            or set(data['results'])!=set(data['snapshot'])):
        return
    files, receipts = {}, {}
    for raw,item in data['results'].items():
        if item.get('skipped'):
            continue
        src = Path(raw)
        clip = Path(item['file'])
        if (item.get('source')!=raw or src.parent.parent!=ROOT or
                not any(str(src.parent)==part['folder'] and src.name.startswith(part['anchor']+'_')
                        for part in data['sources']) or clip.parent!=src.parent/'切片'
                or clip.suffix!='.mp4' or src.suffix!='.mp4' or clip.stem in receipts):
            return
        receipt = HOME/'auto-results'/job.stem/(clip.name+'.json')
        if not receipt.is_file():
            return
        state = read(receipt)
        if (state.get('account')!=cfg['account'] or state.get('identity')!=item['identity']
                or not state.get('result','').startswith('已提交') or state['submitted']<data['ended']):
            return
        receipts[clip.stem] = state
        files[clip] = item['identity']
        files[src] = data['snapshot'][raw]
        ts = src.with_suffix('.ts')
        if str(ts) in data.get('originals',{}):
            files[ts] = data['originals'][str(ts)]
    if receipts:
        return files, receipts


def recycle(job,data,cfg,files):
    if read(HOME/'auto.json')!=cfg or read(job)!=data:
        return
    for p,signature in files.items():
        if (p.resolve()!=p or not p.is_file() or p.is_symlink() or identity(p)!=signature):
            print('文件已变化，保留本场素材',job.stem,flush=True)
            return
    subprocess.run(['/usr/bin/trash',*map(str,files)],check=True,timeout=120)
    if any(p.exists() for p in files):
        raise RuntimeError('未全部移入废纸篓')
    data.update(status='trashed',recycled=time.time())
    write(job,data)
    print('审核通过，已移入废纸篓',job.stem,len(files),flush=True)


async def inspect_queue(page,cfg):
    global NEXT
    if time.monotonic()<NEXT:
        return
    NEXT = time.monotonic()+180
    pending = []
    for job in (HOME/'queue').glob('*.json'):
        data = read(job)
        item = plan(job,data,cfg)
        if item:
            pending.append((job,data,*item))
    if not pending:
        return
    if not await check_account(page,cfg['account']):
        print('无法核对账号，暂停清理',flush=True)
        return
    wanted = {title for _,_,_,receipts in pending for title in receipts}
    rows,scope = await cards(page,wanted)
    for job,data,files,receipts in pending:
        # Require two separate successful checks before touching local media.
        marker = HOME/'auto-results'/job.stem/'approved'
        if not all(confirmed(rows,title,state) for title,state in receipts.items()):
            marker.unlink(missing_ok=True)
            continue
        if not marker.exists() or read(marker)!=receipts:
            write(marker,receipts)
            continue
        recycle(job,data,cfg,files)
