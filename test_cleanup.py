import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch

import cleanup
from common import identity,read,write


class Cleanup(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.home = home
        root = home/'downloads'
        p = patch.multiple(cleanup,HOME=home,ROOT=root,NEXT=0)
        p.start()
        self.addCleanup(p.stop)
        self.cfg = dict(account='demo',mode='on',cleanup=True,since=100)
        write(home/'auto.json',self.cfg)
        self.job = home/'queue'/'abc.json'
        folder = root/'demo'
        (folder/'切片').mkdir(parents=True)
        data = dict(status='review',ended=120,sources=[dict(folder=str(folder),anchor='demo')],
                    snapshot={},results={},originals={})
        self.files = []
        self.rows = []
        for name in ['one','two','skip']:
            raw = folder/f'demo_{name}.mp4'
            raw.write_bytes(b'raw')
            data['snapshot'][str(raw)] = identity(raw)
            if name=='skip':
                data['results'][str(raw)] = dict(skipped='no speech')
                self.skipped = raw
                continue
            ts = raw.with_suffix('.ts')
            ts.write_bytes(b'ts')
            data['originals'][str(ts)] = identity(ts)
            clip = folder/'切片'/(name+'.mp4')
            clip.write_bytes(b'clip')
            data['results'][str(raw)] = dict(source=str(raw),file=str(clip),identity=identity(clip))
            write(home/'auto-results'/'abc'/(clip.name+'.json'),
                  dict(account='demo',result='已提交，审核中',submitted=140,posted=161,identity=identity(clip)))
            self.files.extend([clip,raw,ts])
            self.rows.append(dict(passed=True,title=name,stamp=120))
        write(self.job,data)

    async def check(self,account=True):
        cleanup.NEXT = 0
        with patch('cleanup.check_account',AsyncMock(return_value=account)), \
             patch('cleanup.cards',AsyncMock(return_value=(self.rows,'审核通过'))), \
             patch('cleanup.subprocess.run') as trash:
            trash.side_effect = lambda cmd,**kwargs: [Path(p).unlink() for p in cmd[1:]]
            await cleanup.inspect_queue(None,self.cfg)
            return trash

    async def test_all_passed(self):
        (await self.check()).assert_not_called()
        trash = await self.check()
        self.assertEqual(set(trash.call_args.args[0][1:]),set(map(str,self.files)))
        self.assertEqual(read(self.job)['status'],'trashed')
        self.assertTrue(self.skipped.exists())
        (await self.check()).assert_not_called()

    async def test_protect(self):
        (await self.check(False)).assert_not_called()
        self.rows[1]['passed'] = False
        (await self.check()).assert_not_called()
        self.rows[1].update(passed=True,stamp=900)
        (await self.check()).assert_not_called()
        self.rows[1]['stamp'] = 120
        self.rows.append(self.rows[1])
        (await self.check()).assert_not_called()
        self.rows.pop()
        (await self.check()).assert_not_called()
        self.files[2].write_bytes(b'new ts')
        (await self.check()).assert_not_called()

    def test_review(self):
        for text in ['审核中','未通过','已下架','申诉中','违规','发布失败']:
            self.assertFalse(cleanup.passed(text,'','审核通过'))
        self.assertFalse(cleanup.passed('播放 编辑作品 审核通过','',''))
        self.assertTrue(cleanup.passed('播放 编辑作品','','审核通过'))
