"""One local user, one persistent browser, one serialized publishing tab."""
import asyncio
import time
import autopost
import topics
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from common import HOME, SAU, SOCKET, write, read, identity

UPLOAD = 'https://creator.douyin.com/creator-micro/content/upload'
MANAGE = 'https://creator.douyin.com/creator-micro/content/manage'
INPUT = 'input.upload-btn-input,div[class^="container"] input[type=file]'


def fingerprint(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda:f.read(1024*1024),b''):
            h.update(block)
    return h.hexdigest()


def check_request(req):
    path = Path(req['file']).resolve(strict=True)
    title = req['title'].strip()
    if not path.is_file() or path.suffix.lower() != '.mp4' or not path.stat().st_size:
        raise ValueError('请选择 MP4 成片')
    if not 1 <= len(title) <= 30 or len(req['desc'])>1000:
        raise ValueError('标题需 1 到 30 字，简介不超过 1000 字')
    return path, title


async def ready(page):
    await page.goto(UPLOAD,wait_until='domcontentloaded',timeout=90000)
    for _ in range(60):
        if await page.get_by_text('扫码登录',exact=True).first.is_visible():
            return False
        if page.url.startswith(UPLOAD) and await page.locator(INPUT).count():
            return True
        await asyncio.sleep(.5)
    raise RuntimeError('页面加载超时，登录状态未确定，请查看常驻窗口')


def account_matches(body,expected):
    ids = re.findall(r'抖音号\s*[:：]?\s*([A-Za-z0-9_.-]+)',body)
    return bool(expected) and set(ids)=={expected}


async def check_account(page,expected):
    await page.goto('https://creator.douyin.com/creator-micro/home',
                    wait_until='domcontentloaded',timeout=90000)
    for _ in range(45):
        body = await page.locator('body').inner_text()
        if account_matches(body,expected):
            return True
        if '扫码登录' in body:
            print('请在专用窗口完成登录，未上传。',flush=True)
            return False
        await asyncio.sleep(1)
    return False


async def manage_result(page,title,submitted,display=None):
    from cleanup import CARD, cards, confirmed
    display = display or title
    for _ in range(12):
        matches = await page.locator(CARD).evaluate_all("""(els,names)=>els.filter(e=>
          names.includes(e.querySelector('[class*="creator-work-card__title"]')?.innerText.trim().normalize('NFKC').toLowerCase())
        ).map(e=>e.innerText)""",[topics.norm(title),topics.norm(display)])
        if len(matches)>1:
            return 'pending'
        if matches:
            if re.search('未通过|已下架|审核失败|违规',matches[0]):
                return 'rejected'
            if '审核中' in matches[0]:
                return 'reviewing'
            break
        await asyncio.sleep(1)
    if page.url.startswith(MANAGE):
        entries,_ = await cards(page,{title})
        if confirmed(entries,title,dict(submitted=submitted,posted=time.time(),display_title=display)):
            return 'listed'
    return 'pending'


async def recheck_pending(page, account, title, display, submitted, posted):
    # Some posts appear only after moderation. Never click submit on a retry.
    from cleanup import cards, confirmed
    state = dict(submitted=submitted,posted=posted,display_title=display)
    for delay in (30, 60, 120):
        await asyncio.sleep(delay)
        if not await check_account(page,account):
            return 'pending'
        entries,_ = await cards(page,{display})
        if confirmed(entries,title,state):
            return 'listed'
    return 'pending'


async def publish(page,req,uploader):
    src,title = check_request(req)
    if req.get('auto') and identity(src)!=req['identity']:
        return '成片已变化'
    digest = fingerprint(src)
    ledger = HOME/'posts'/(digest+'.json')
    if ledger.exists():
        return '已阻止重复投稿，记录为 '+read(ledger)['status']+'，请核对作品管理页'
    if not await check_account(page,req.get('account')):
        return '无法匹配创作者首页的抖音号，已暂停。请查看登录账号。'
    from cleanup import CARD
    await page.goto(MANAGE,wait_until='domcontentloaded',timeout=90000)
    for _ in range(45):
        body = await page.locator('body').inner_text()
        if title in body:
            return '同名作品已存在，已阻止重复投稿'
        if await page.locator(CARD).count():
            titles = await page.locator(CARD+' [class*="creator-work-card__title"]').all_inner_texts()
            if title in [t.strip() for t in titles]:
                return '同名作品已存在，已阻止重复投稿'
            if titles and all(t.strip() for t in titles) and len(titles)==await page.locator(CARD).count():
                break
        elif any(k in body for k in ('编辑作品','暂无作品','还没有发布作品')):
            break
        await asyncio.sleep(1)
    else:
        return '无法核对作品列表，已暂停'
    if not await ready(page):
        return '请在常驻窗口完成登录，再重新提交'
    tags,target = topics.metadata(HOME,src,req.get('auto'))
    app = uploader(title,str(src),tags,0,'',desc=req['desc'],headless=False,debug=False)
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp)/'clip.mp4'
        shutil.copyfile(src,copy)
        if fingerprint(copy)!=digest:
            raise RuntimeError('文件已变化')
        await page.locator(INPUT).first.set_input_files(str(copy))
        await page.wait_for_url('https://creator.douyin.com/creator-micro/content/**',
                                wait_until='domcontentloaded')
        await app.fill_title_and_description(page,title,req['desc'],tags)
        if target:
            await topics.mention(page,target)
        for _ in range(360):
            if await page.get_by_text("上传失败",exact=False).first.is_visible():
                raise RuntimeError('上传失败，尚未提交')
            if await page.locator('[class^="long-card"] div:has-text("重新上传")').count():
                break
            await asyncio.sleep(1)
        else:
            raise RuntimeError('上传超时，请检查页面')
        if req.get('auto'):
            body = await page.locator('body').inner_text()
            if re.search('身份验证|安全验证|请完成验证|账号异常|禁止投稿|违规提示|发布受限|扫码登录',body):
                return '平台要求验证或提示异常，请在专用窗口处理'
        if target:
            await topics.verify(page,tags,target)
        if not req.get('submit'):
            return '已上传，未点击发布，请在常驻页检查'
        if urlparse(page.url).hostname != 'creator.douyin.com':
            raise RuntimeError('不在抖音创作者中心')
        button = page.get_by_role('button',name='发布',exact=True)
        await button.wait_for(state='visible')
        if req.get('auto') and read(autopost.CONFIG)!=req['auto']:
            return '自动发布已关闭或更换绑定'
        submitted = time.time()
        write(ledger,dict(status='pending',title=title))
        await button.click()
        await asyncio.sleep(1)
        if not page.url.startswith(MANAGE) and await app.handle_auto_video_cover(page):
            await button.click()
        for i in range(600):
            if page.url.startswith(MANAGE):
                state=await manage_result(page,title,submitted,topics.display_title(title,tags,target))
                if state == 'pending' and req.get('auto'):
                    state = await recheck_pending(page, req['account'], title,
                        topics.display_title(title,tags,target), submitted, time.time())
                write(ledger,dict(status=state,title=title))
                return {'listed':'已提交，作品列表已找到','reviewing':'已提交，审核中',
                        'rejected':'平台未通过，请核对作品页','pending':'状态待确认，已锁定投稿'}[state]
            if i%10==0:
                print('等待抖音返回结果。如出现本人验证，请在当前标签页完成。',flush=True)
            await asyncio.sleep(1)
        return '状态待确认，请核对作品页，已锁定投稿'


async def serve(page,uploader):
    busy = asyncio.Lock()
    stop = asyncio.Event()
    page.on('close',lambda *_:stop.set())

    async def handle(reader,writer):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(),5))
            if req['action']=='status':
                msg = '浏览器已连接，'+('正在处理任务' if busy.locked() else '空闲')
            elif busy.locked():
                msg = '当前有任务，请稍后重试'
            elif req['action']=='check':
                async with busy:
                    msg = '投稿页可用' if await ready(page) else '请在当前窗口扫码登录'
            elif req['action'] in ('refresh','audit'):
                async with busy:
                    import operations
                    cfg = read(autopost.CONFIG)
                    if req['action']=='audit':
                        msg = await operations.audit(HOME,cfg,page)
                    else:
                        done = await operations.daily(HOME,cfg,page,operations.local(time.time()),force=True)
                        msg = '已更新，执行 ./studio ops today 查看' if done else '未读到已发布作品'
            elif req['action']=='review-check':
                async with busy:
                    cfg = read(autopost.CONFIG)
                    if not await check_account(page,cfg.get('account')):
                        msg = '账号未匹配'
                    else:
                        from cleanup import cards
                        entries,scope = await cards(page)
                        msg = (f'作品卡片 {len(entries)}，审核筛选 {scope or "未确认"}，'
                               f'可确认 {sum(x["passed"] and bool(x["stamp"]) for x in entries)}')
            elif req['action']=='publish':
                async with busy:
                    msg = await publish(page,req,uploader)
            elif req['action']=='close':
                msg = '正在关闭常驻窗口'
                stop.set()
            else:
                raise ValueError('未知请求')
        except Exception as e:
            msg = '失败 '+(str(e)[:140] if type(e) in (ValueError,RuntimeError) else type(e).__name__)
        writer.write((msg+'\n').encode())
        await writer.drain()
        writer.close()

    SOCKET.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(handle,path=str(SOCKET))
    os.chmod(SOCKET,0o600)
    print('工作台已就绪',flush=True)
    async with server:
        from cleanup import source_worker
        cleaner = asyncio.create_task(source_worker(stop))
        task = asyncio.create_task(autopost.run(page,uploader,publish,busy,stop))
        try:
            await stop.wait()
        finally:
            task.cancel()
            cleaner.cancel()
            await asyncio.gather(task,cleaner,return_exceptions=True)


async def main():
    guard = (HOME/'browser.lock').open('a+')
    fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
    sys.path.insert(0,str(SAU))
    from patchright.async_api import async_playwright
    from uploader.douyin_uploader.main import DouYinVideo
    profile = HOME/'chrome'
    profile.mkdir(mode=0o700,exist_ok=True)
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            str(profile),channel='chrome',headless=False,chromium_sandbox=True,
            args=['--disable-quic','--lang=zh-CN'])
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            print('请在专用 Chrome 直接登录。保持窗口打开，可最小化。',flush=True)
            binding = autopost.CONFIG.exists() and read(autopost.CONFIG)['mode']=='binding'
            await page.goto(autopost.DASHBOARD if binding else UPLOAD,wait_until='commit',timeout=90000)
            await serve(page,DouYinVideo)
        finally:
            SOCKET.unlink(missing_ok=True)
            await ctx.close()


if __name__=='__main__':
    asyncio.run(main())
