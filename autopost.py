"""Consume only new recorder jobs, serialized with the manual publishing tab."""
import asyncio
import operations
import topics
import re
import time
from pathlib import Path

from common import HOME, identity, read, write

CONFIG = HOME/'auto.json'
DASHBOARD = 'https://creator.douyin.com/creator-micro/home'


def configure(mode):
    old = read(CONFIG) if CONFIG.exists() else {}
    if mode == 'bind':
        cfg = dict(mode='binding',since=time.time(),cleanup=old.get('cleanup',False),operations=old.get('operations',False))
    elif mode == 'off':
        cfg = dict(mode='off',cleanup=old.get('cleanup',False),operations=old.get('operations',False))
    elif mode in ('cleanup-on','cleanup-off'):
        cfg = dict(old,cleanup=mode=='cleanup-on')
        cfg.setdefault('mode','off')
    elif mode == 'resume':
        if not old.get('account') or old.get('mode')!='paused':
            raise ValueError('没有可恢复的暂停任务')
        cfg = dict(old,mode='on',message='')
    else:
        return old.get('mode','off')+' '+('自动清理开启 ' if old.get('cleanup') else '')+old.get('message','')
    write(CONFIG,cfg)
    return cfg['mode']


async def bind(page,cfg):
    if not page.url.startswith(DASHBOARD):
        if not page.url.startswith('https://creator.douyin.com/creator-micro/'):
            return
        if '扫码登录' in await page.locator('body').inner_text():
            return
        await page.goto(DASHBOARD,wait_until='domcontentloaded',timeout=90000)
    body = await page.locator('body').inner_text()
    ids = set(re.findall(r'抖音号\s*[:：]?\s*([A-Za-z0-9_.-]+)',body))
    if len(ids)==1 and '扫码登录' not in body and read(CONFIG)==cfg:
        write(CONFIG,dict(cfg,mode='on',account=ids.pop()))
        print('已绑定本次登录账号，自动发布已开启',flush=True)


def next_clip(cfg):
    for job in sorted((HOME/'queue').glob('*.json')):
        data = read(job)
        if data.get('ended',0)<cfg['since'] or data.get('status') not in ('review','editing'):
            continue
        for raw,item in data.get('results',{}).items():
            if not item.get('file') or item.get('skipped') or item.get('source')!=raw:
                continue
            path = Path(item['file'])
            if 'checked_title' in item and item['checked_title'] != path.stem:
                continue
            if path.parent!=Path(raw).parent/'切片' or path.suffix!='.mp4':
                continue
            state = HOME/'auto-results'/job.stem/(path.name+'.json')
            if state.exists():
                continue
            if path.is_symlink() or identity(path)!=item['identity']:
                raise ValueError('成片已变化，请检查')
            return state,dict(file=str(path),title=path.stem,desc='',submit=True,
                              account=cfg['account'],auto=cfg,identity=item['identity'])


async def tick(page,uploader,publish):
    cfg = read(CONFIG)
    if cfg['mode']=='binding':
        await bind(page,cfg)
        return
    if cfg['mode']!='on':
        return
    try:
        scheduled = cfg.get('operations')
        now = operations.local(time.time())
        pending = operations.choose(HOME,cfg,now) if scheduled else next_clip(cfg)
        if not pending:
            if scheduled:
                try:
                    await operations.daily(HOME,cfg,page,now)
                except PermissionError:
                    raise
                except Exception as exc:
                    print('日报暂缓',type(exc).__name__,flush=True)
            if cfg.get('cleanup'):
                from cleanup import inspect_queue
                try:
                    await inspect_queue(page,cfg)
                except Exception as exc:
                    print('清理暂缓，保留素材',type(exc).__name__,flush=True)
            return
        state,req = pending
        if read(CONFIG)!=cfg:
            return
        submitted = time.time()
        if scheduled:
            write(Path(req['slot']),dict(title=req['title'],time=submitted))
        display = topics.display_title(req['title'],*topics.metadata(HOME,Path(req['file']),True))
        msg = await publish(page,req,uploader)
        if msg.startswith('已提交'):
            write(state,dict(result=msg,display_title=display,account=cfg['account'],posted=time.time(),
                             identity=req['identity'],submitted=submitted,feature=req.get('feature',{})))
            print(req['title'],msg,flush=True)
            return
    except (PermissionError,ValueError) as err:
        msg = str(err)
    except Exception as err:
        msg = '请核对作品管理页和本地文件 '+type(err).__name__
    if read(CONFIG)==cfg:
        write(CONFIG,dict(cfg,mode='paused',message=msg))
        print('自动发布已暂停',msg,flush=True)


async def run(page,uploader,publish,busy,stop):
    while not stop.is_set():
        if CONFIG.exists() and not busy.locked():
            try:
                async with busy:
                    await tick(page,uploader,publish)
            except Exception as exc:
                print('请查看登录窗口',type(exc).__name__,flush=True)
        await asyncio.sleep(5)
