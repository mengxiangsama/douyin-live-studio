import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import editor
import monitor
import publisher
from common import read, write
from highlights import select,ass_text


class Cases(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir=Path(tmp.name).resolve()
        for mod in [editor,monitor,publisher]:
            p=patch.object(mod,'HOME',self.dir)
            p.start()
            self.addCleanup(p.stop)
        self.live=('room','抖音直播',{'status':2},self.dir,'主播')
        self.off=('room','抖音直播',{'status':4})

    def jobs(self):
        return list((self.dir/'queue').glob('*.json'))

    def test_sequence(self):
        monitor.event(*self.off)
        monitor.event(*self.live)
        (self.dir/'主播_a_000.ts').touch()
        monitor.event('room','抖音直播',{})
        monitor.event('room','抖音直播',None)
        monitor.event('room','抖音直播',{'status':3})
        self.assertFalse(self.jobs())
        monitor.event(*self.live)
        (self.dir/'主播_a_001.ts').touch()
        (self.dir/'别人_a_000.mp4').touch()
        self.assertFalse(self.jobs())
        monitor.event(*self.off)
        monitor.event(*self.off)
        job,=self.jobs()
        self.assertEqual(len(editor.discover(read(job))),2)
        self.assertEqual(read(job)['status'],'waiting')

    def test_stable_remux_and_restart(self):
        monitor.event(*self.live)
        for n in ('a','b'):
            (self.dir/f'主播_{n}.ts').touch()
        monitor.event(*self.off)
        job,=self.jobs()
        editor.process(job,read(job))
        self.assertEqual(read(job)['status'],'waiting')
        for n in ('a','b'):
            (self.dir/f'主播_{n}.mp4').write_bytes(b'data')
        editor.process(job,read(job))
        self.assertTrue(all(f.endswith('.mp4') for f in read(job)['snapshot']))
        source=self.dir/'主播_a.mp4'
        source.write_bytes(b'growing')
        editor.process(job,read(job))
        self.assertEqual(read(job)['snapshot'][str(source)][0],7)
        with patch('editor.time.time',return_value=time.time()+30),patch('editor.render',side_effect=[{'done':1},KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                editor.process(job,read(job))
        self.assertEqual(read(job)['status'],'editing')
        with patch('editor.render',return_value={'done':2}) as render:
            editor.process(job,read(job))
            render.assert_called_once_with(self.dir/'主播_b.mp4',None)
        self.assertEqual(read(job)['status'],'review')
        self.assertTrue(source.exists())

    def test_reconnect_after_restart(self):
        monitor.event(*self.live)
        data=read(next((self.dir/'active').glob('*.json')))
        monitor.event(*self.live)
        monitor.event(*self.off)
        self.assertEqual(read(self.jobs()[0])['id'],data['id'])

    def test_instrument(self):
        src=monitor.REC/'main.py'
        if not src.exists():
            self.skipTest('录制依赖未安装')
        monitor.instrument(src.read_text(encoding='utf-8-sig'))

    def test_selector(self):
        rows=[dict(a=i*4,b=i*4+3,text=t,confidence=.9)
              for i,t in enumerate(['是谁说的？','你先来','那我真来','好','不行了','结果全输了','哈哈哈','服了'])]
        plan=select(rows,[dict(time=24,rms=.3)],45)
        self.assertTrue(30<=plan[1]-plan[0]<=45)
        self.assertIsNone(select(rows,[],45))
        self.assertIsNone(select(rows,[dict(time=24,rms=.3)],25))
        self.assertNotIn('{bad}',ass_text('{bad}',rows,0,40))

    def test_duplicate_post(self):
        f=self.dir/'test.mp4'
        f.write_bytes(b'example')
        req=dict(file=str(f),title='标题',desc='',submit=True)
        ledger=self.dir/'posts'/(publisher.fingerprint(f)+'.json')
        for status in ('pending','listed','reviewing'):
            write(ledger,dict(status=status))
            msg=asyncio.run(publisher.publish(None,req,None))
            self.assertIn('阻止重复投稿',msg)

    def test_context_titles(self):
        from highlights import title_for
        def rows(*phrases):
            return [dict(text=t,confidence=.96) for t in phrases]
        for t in ['珍姐来什么','咱俩重新问谁问来','为啥你他妈最是你跟纯真最是两']:
            self.assertIsNone(title_for(rows(t),None))
        clip = rows('灵敏度设置没啊','忘了','必须放辣锅')
        self.assertEqual(title_for(clip,None),'忘了调灵敏度，锅底倒是选好了')
        self.assertIsNone(title_for([dict(text='跳舞',confidence=.3)],None))
        turn = rows('珍姐要跳舞了','有人偷看')
        self.assertEqual(title_for(turn,None),'说好跳舞，谁在偷看？')

    def test_account(self):
        self.assertTrue(publisher.account_matches('抖音号：test.1','test.1'))
        self.assertFalse(publisher.account_matches('抖音号：test.11','test.1'))
        self.assertFalse(publisher.account_matches('扫码登录','test.1'))

    def test_reuse(self):
        async def scenario():
            page=AsyncMock()
            page.url=publisher.UPLOAD
            page.get_by_text=Mock(return_value=Mock(first=AsyncMock()))
            page.get_by_text('').first.is_visible.return_value=False
            page.locator=Mock(return_value=AsyncMock())
            page.locator('').count.return_value=1
            for _ in range(2):
                self.assertTrue(await publisher.ready(page))
            page.context.new_page.assert_not_called()
            page.get_by_text('').first.is_visible.return_value=True
            self.assertFalse(await publisher.ready(page))
        asyncio.run(scenario())


if __name__=='__main__':
    unittest.main()
