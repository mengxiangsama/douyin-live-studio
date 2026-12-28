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
            data['results'][str(raw)] = dict(source=str(raw),file=str(clip),identity=identity(clip),duration=35)
            write(home/'auto-results'/'abc'/(clip.name+'.json'),
                  dict(account='demo',result='已提交，审核中',submitted=140,posted=161,identity=identity(clip)))
            self.files.extend([clip,raw,ts])
            self.rows.append(dict(passed=True,title=name,stamp=120))
        write(self.job,data)

    async def check(self,account=True):
        cleanup.NEXT = 0
        with patch('cleanup.check_account',AsyncMock(return_value=account)), \
             patch('cleanup.cards',AsyncMock(return_value=(self.rows,'审核通过'))), \
             patch('cleanup.delete_clip',wraps=cleanup.delete_clip) as remove:
            await cleanup.inspect_queue(None,self.cfg)
            return remove


    async def sources(self, verify=None):
        with patch('cleanup.validate',side_effect=verify), patch('cleanup.delete_original',wraps=cleanup.delete_original) as move:
            await cleanup.clean_sources(self.cfg)
            return move

    async def test_paused_posting_keeps_verified_source_cleanup(self):
        self.cfg.update(mode='paused')
        write(self.home/'auto.json',self.cfg)
        self.assertEqual((await self.sources()).call_count,4)
        self.assertEqual([f.exists() for f in self.files],[True,False,False]*2)
        self.assertTrue(self.skipped.exists())

    async def test_before_post_and_restart(self):
        import operations
        for p in (self.home/'auto-results'/'abc').glob('*.json'):
            p.unlink()
        move = await self.sources()
        self.assertEqual(move.call_count,4)
        self.assertEqual([f.exists() for f in self.files],[True,False,False]*2)
        self.assertTrue(self.skipped.exists())
        self.assertEqual(len(list(operations.candidates(self.home,self.cfg))),2)
        self.assertEqual(read(self.job)['status'],'review')
        (await self.sources()).assert_not_called()
        (await self.check()).assert_not_called()

    async def test_no_trash_and_restart_after_partial_failure(self):
        original = cleanup.delete_original
        def interrupt(path, sig):
            if path == self.files[1]:
                raise PermissionError('blocked')
            original(path,sig)
        with patch('cleanup.validate'), patch('cleanup.subprocess.run') as trash, \
             patch('cleanup.delete_original',side_effect=interrupt):
            await cleanup.clean_sources(self.cfg)
            trash.assert_not_called()
        self.assertFalse(self.files[2].exists())
        self.assertTrue(self.files[1].is_file())
        self.files[2].write_bytes(b'new recording')
        move = await self.sources()
        self.assertEqual(move.call_count,1)
        self.assertFalse(self.files[1].exists())
        self.assertEqual(self.files[2].read_bytes(),b'new recording')
        self.assertTrue(self.files[0].exists())
        self.assertEqual(read(self.job)['sources_recycled']['one']['method'],'unlink')

    def test_direct_delete_rejects_unrelated_paths(self):
        link = self.files[1].with_name('redirect.mp4')
        link.symlink_to(self.files[1])
        for path in [link,self.files[0],self.job]:
            with self.assertRaises(ValueError):
                cleanup.delete_original(path,identity(path))
            self.assertTrue(path.exists())

    def test_clip_guard(self):
        clip = self.files[0]
        link = clip.with_name('替身.mp4')
        link.symlink_to(clip)
        for path in [self.files[1],link,self.job]:
            with self.assertRaises(ValueError):
                cleanup.delete_clip(path,identity(path))
        with self.assertRaises(ValueError):
            cleanup.delete_clip(clip,[0,0])
        self.assertTrue(clip.exists())

    async def test_separate_approvals(self):
        await self.sources()
        self.rows[1]['passed'] = False
        (await self.check()).assert_not_called()
        signature = identity(self.files[0])
        remove = await self.check()
        remove.assert_called_once_with(self.files[0],signature)
        self.assertFalse(self.files[0].exists())
        self.assertEqual(read(self.job)['status'],'review')
        self.assertTrue(self.files[3].exists())
        self.rows[1]['passed'] = True
        (await self.check()).assert_not_called()
        (await self.check()).assert_called_once()
        self.assertEqual(read(self.job)['status'],'cleaned')
        self.assertTrue(self.skipped.exists())
        (await self.check()).assert_not_called()

    async def test_protect(self):
        await self.sources()
        (await self.check(False)).assert_not_called()
        self.rows[1]['passed'] = False
        self.rows[0]['stamp'] = 900
        (await self.check()).assert_not_called()
        self.rows[0]['stamp'] = 120
        self.rows.append(self.rows[0])
        (await self.check()).assert_not_called()
        self.rows.pop()
        (await self.check()).assert_not_called()
        self.files[0].write_bytes(b'changed clip')
        (await self.check()).assert_not_called()

    async def test_invalid_media(self):
        (await self.sources(ValueError('broken'))).assert_not_called()
        self.assertTrue(all(f.exists() for f in self.files))
        (await self.check()).assert_not_called()
        (await self.check()).assert_not_called()

    async def test_change_during_validation(self):
        self.files[2].write_bytes(b'changed ts')
        (await self.sources(lambda clip,d:clip.write_bytes(b'changed'))).assert_not_called()
        self.assertTrue(all(f.exists() for f in self.files))

    async def test_disabled_during_validation(self):
        def disable(*args):
            write(self.home/'auto.json',dict(self.cfg,cleanup=False))
        (await self.sources(disable)).assert_not_called()

    async def test_incomplete_or_untrusted(self):
        data = read(self.job)
        for changes in [dict(status='editing'),dict(ended=80),dict(snapshot={}),dict(sources=[])]:
            write(self.job,dict(data,**changes))
            (await self.sources()).assert_not_called()
        write(self.job,data)
        self.cfg['cleanup'] = False
        write(self.home/'auto.json',self.cfg)
        (await self.sources()).assert_not_called()

    def test_probe_rejects_bad_audio(self):
        import json
        streams = [dict(codec_type='video',width=1080,height=1920,duration=35,start_time=0),
                   dict(codec_type='audio',duration=35,start_time=2)]
        with patch('cleanup.subprocess.run') as run:
            run.return_value.stdout = json.dumps(dict(streams=streams))
            with self.assertRaises(ValueError):
                cleanup.validate(self.files[0],35)
            run.assert_called_once()

    def test_full_tagged_title(self):
        from topics import display_title
        title = '测试 标题'
        displayed = display_title(title,['测试','切片'],('示例(游戏)','demo'))
        state = dict(submitted=100,posted=103,display_title=displayed)
        card = dict(title='测试 标题 #测试 #切片 @示例（游戏）',stamp=100,passed=True)
        self.assertTrue(cleanup.confirmed([card],title,state))
        self.assertFalse(cleanup.confirmed([dict(card,title=card['title']+'其他')],title,state))
        self.assertFalse(cleanup.confirmed([card,dict(card,title=title)],title,state))
        self.assertFalse(cleanup.confirmed([dict(card,passed=False)],title,state))

    def test_review(self):
        for text in ['审核中','未通过','已下架','申诉中','违规','发布失败']:
            self.assertFalse(cleanup.passed(text,'','审核通过'))
        self.assertFalse(cleanup.passed('播放 编辑作品 审核通过','',''))
        self.assertTrue(cleanup.passed('播放 编辑作品','','审核通过'))
