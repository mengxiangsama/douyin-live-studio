"""Exercise the installed uploader and mention guards against offline HTML."""
import asyncio
import sys
from common import SAU
from topics import mention, verify


async def run():
    sys.path.insert(0, str(SAU))
    from patchright.async_api import async_playwright
    from uploader.douyin_uploader.main import DouYinVideo
    target = ('测试主播(游戏)', 'demo123')
    tags = ['测试', '直播切片']
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel='chrome', headless=True, chromium_sandbox=True)
        page = await browser.new_page(offline=True)
        page.set_default_timeout(4000)
        form = """<input placeholder="填写作品标题">
        <div contenteditable="true" class="zone-container"></div>
        <div><span>测试主播（游戏）</span><span>抖音号：demo1234</span></div>"""
        option = """<div><span onclick="let e=document.querySelector('.zone-container');
        e.innerHTML=e.innerText.replace('@demo123','')+'<b contenteditable=false>@测试主播（游戏）</b>'">
        测试主播（游戏）</span><span>抖音号：demo123</span></div>"""
        await page.set_content(form + option)
        await DouYinVideo.fill_title_and_description(None, page, '保留原标题', '', tags)
        await mention(page, target)
        await verify(page, tags, target)
        assert await page.locator('input').input_value() == '保留原标题'
        async def blocked(coro):
            try:
                await coro
            except ValueError:
                return
            raise AssertionError('Should have blocked')
        await blocked(verify(page, ['缺失'], target))
        await page.locator('.zone-container').fill('#测试 #直播切片 @测试主播（游戏）')
        await blocked(verify(page, tags, target))
        for rows in [option*2, option.replace('测试主播','其他人')]:
            await page.set_content(form + rows)
            await blocked(mention(page, target))
        await browser.close()
        print('PASS 标题、话题、准确匹配、拒绝缺失话题/纯文本@/重复账号/昵称不符')


if __name__ == '__main__':
    asyncio.run(run())
