import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import autopost
from common import identity, read, write


class Publishing(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.config = self.home/'auto.json'
        p = patch.multiple(autopost, HOME=self.home, CONFIG=self.config)
        p.start()
        self.addCleanup(p.stop)
        autopost.configure('bind')
        self.page = Mock(url=autopost.DASHBOARD)
        self.page.locator.return_value.inner_text = AsyncMock(return_value='抖音号：test-id')
        self.send = AsyncMock(return_value='已提交，审核中')
        self.tick = lambda: autopost.tick(self.page,None,self.send)

    def job(self,name='sample',age=1):
        raw = self.home/(name+'.mp4')
        clip = self.home/'切片'/raw.name
        clip.parent.mkdir(exist_ok=True)
        clip.write_bytes(b'clip')
        item = dict(source=str(raw),file=str(clip),identity=identity(clip))
        write(self.home/'queue'/(name+'.json'),dict(ended=read(self.config)['since']+age,
              status='review',results={str(raw):item}))
        return clip

    async def test_only_new_once(self):
        self.job('old',-100)
        self.job()
        await self.tick()
        await self.tick()
        await self.tick()
        self.send.assert_awaited_once()
        req = self.send.await_args.args[1]
        self.assertEqual((req['account'],req['title'],req['submit']),('test-id','sample',True))

    async def test_login(self):
        self.job()
        for text in ['扫码登录','抖音号：one 抖音号：two','']:
            self.page.locator.return_value.inner_text.return_value = text
            await self.tick()
        self.assertEqual(read(self.config)['mode'],'binding')
        self.send.assert_not_called()

    async def test_pause(self):
        await self.tick()
        self.job()
        self.send.return_value = '无法匹配创作者首页的抖音号'
        await self.tick()
        await self.tick()
        self.send.assert_awaited_once()
        self.assertEqual(read(self.config)['mode'],'paused')
        autopost.configure('resume')
        self.assertEqual(read(self.config)['account'],'test-id')

    async def test_off_and_modified(self):
        await self.tick()
        self.job().write_bytes(b'changed')
        await self.tick()
        self.assertEqual(read(self.config)['mode'],'paused')
        autopost.configure('off')
        await self.tick()
        self.send.assert_not_called()
