"""Run with ./studio browser-test. Uses a disposable local page, no external post."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
import publisher
from common import SAU


async def run():
    sys.path.insert(0,str(SAU))
    from patchright.async_api import async_playwright
    from uploader.douyin_uploader.main import DouYinVideo

    async def send(action):
        reader,writer=await asyncio.open_unix_connection(str(publisher.SOCKET))
        writer.write((json.dumps(dict(action=action))+'\n').encode())
        await writer.drain()
        msg=(await reader.readline()).decode().strip()
        writer.close()
        return msg

    with tempfile.TemporaryDirectory(dir='/private/tmp') as tmp:
        publisher.SOCKET=Path(tmp)/'test.sock'
        publisher.HOME = publisher.autopost.HOME = Path(tmp)
        publisher.autopost.CONFIG = Path(tmp)/'auto.json'
        landing=Path(tmp)/'local.html'
        landing.write_text('<input class="upload-btn-input" type="file">')
        publisher.UPLOAD=landing.as_uri()
        async with async_playwright() as pw:
            for index in range(2):
                ctx=await pw.chromium.launch_persistent_context(
                    str(Path(tmp)/'profile'),channel='chrome',headless=True,chromium_sandbox=True)
                try:
                    page=ctx.pages[0]
                    await page.goto(publisher.UPLOAD)
                    if index==0:
                        await page.evaluate("localStorage.setItem('studio-test','kept')")
                    else:
                        assert await page.evaluate("localStorage.getItem('studio-test')")=='kept'
                    publisher.SOCKET.unlink(missing_ok=True)
                    task=asyncio.create_task(publisher.serve(page,DouYinVideo))
                    for _ in range(100):
                        if publisher.SOCKET.exists():
                            break
                        await asyncio.sleep(.02)
                    assert await send('check')=='投稿页可用'
                    assert await send('check')=='投稿页可用'
                    import cleanup
                    managed=Path(tmp)/'manage.html'
                    managed.write_text('''<article class="creator-work-card">
                        <div class="creator-work-card__title">测试作品</div>
                        <div class="creator-work-card__publish">2026年12月23日 12:00</div>
                        <div class="creator-work-card__labels">已发布</div>
                        <div><span class="metric-label">播放</span>
                        <span class="metric-value">1.2万</span></div></article>''',encoding='utf-8')
                    cleanup.MANAGE=managed.as_uri()
                    entries,_=await cleanup.cards(page)
                    assert entries[0]['passed'] and entries[0]['metrics']['播放']=='1.2万'
                    assert len(ctx.pages)==1 and ctx.pages[0] is page
                    assert os.stat(publisher.SOCKET).st_mode & 0o777 == 0o600
                    await send('close')
                    await task
                finally:
                    await ctx.close()
    print('PASS 同一标签页、两次检查、重启保留测试标记、私有套接字')


if __name__=='__main__':
    asyncio.run(run())
