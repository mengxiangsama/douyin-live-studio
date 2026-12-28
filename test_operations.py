import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import autopost
import operations as ops
import publisher
from common import write, read, identity


class Ops(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.conf = self.home/'auto.json'
        self.cfg = dict(account='example',mode='on',since=1,operations=True)
        write(self.conf,self.cfg)
        self.day = datetime(2026,12,24,12,tzinfo=ops.ZONE)
        self.folder = ops.folder(self.home,self.cfg)
        p = patch.multiple(autopost,HOME=self.home,CONFIG=self.conf)
        p.start()
        self.addCleanup(p.stop)

    def job(self,name='sample',lines=10):
        raw = self.home/'主播'/f'{name}.mp4'
        clip = raw.parent/'切片'/raw.name
        clip.parent.mkdir(parents=True,exist_ok=True)
        clip.write_bytes(name.encode())
        clip.with_suffix('.ass').write_text(''.join(
            f'Dialogue: 0,0,1,Main,,0,0,0,,{name}台词{i}\n' for i in range(lines)))
        row = dict(source=str(raw),file=str(clip),checked_title=name,duration=40,identity=identity(clip))
        write(self.home/'queue'/(name+'.json'),dict(ended=10,status='review',results={str(raw):row}))
        return clip

    def test_slots_and_limits(self):
        for t in ops.TIMES:
            hour,minute = map(int,t.split(':'))
            now = self.day.replace(hour=hour,minute=minute)
            self.assertEqual(ops.window(now,ops.DEFAULT,[]),t)
            self.assertIsNone(ops.window(now+timedelta(minutes=20),ops.DEFAULT,[]))
            self.assertIsNone(ops.window(now,ops.DEFAULT,[dict(submitted=now.timestamp())]))
        four = [dict(submitted=self.day.timestamp()-7200)]*4
        self.assertIsNone(ops.window(self.day,ops.DEFAULT,four))
        self.assertEqual(ops.window(self.day+timedelta(days=1),ops.DEFAULT,four),'12:00')

    @patch('operations.frames',return_value=[1]*6)
    async def test_immediate_inclusive_and_once(self,_):
        self.job('即时测试')
        write(self.home/'schedule.json',dict(immediate=True,threshold=85,late_threshold=85))
        now = self.day.replace(hour=23,minute=57)
        item,_ = next(ops.candidates(self.home,self.cfg))
        feature = ops.feature(self.home,item)
        send = AsyncMock(return_value='已提交，审核中')
        with patch('operations.feature',return_value=dict(feature,score=84)):
            self.assertIsNone(ops.choose(self.home,self.cfg,now))
        with patch('operations.feature',return_value=dict(feature,score=85)), \
             patch('operations.local',return_value=now),patch('operations.daily',AsyncMock()):
            await autopost.tick(None,None,send)
            await autopost.tick(None,None,send)
        send.assert_awaited_once()
        self.assertIn('≥ 85',ops.command(self.home,'status'))

    @patch('operations.frames',return_value=[1]*6)
    def test_immediate_guards(self,_):
        clip = self.job('怎么笑了')
        write(self.home/'schedule.json',dict(immediate=True,threshold=85,late_threshold=85,limit=1))
        with patch('operations.receipts',return_value=[dict(submitted=self.day.timestamp())]):
            self.assertIsNone(ops.choose(self.home,self.cfg,self.day))
        state,req = ops.choose(self.home,self.cfg,self.day)
        write(Path(req['slot']),{'title':clip.stem})
        with self.assertRaises(ValueError):
            ops.choose(self.home,self.cfg,self.day)
        job=self.home/'queue'/'怎么笑了.json'
        write(job,dict(read(job),status='editing'))
        self.assertIsNone(ops.choose(self.home,self.cfg,self.day))

    @patch('operations.frames',return_value=[1]*6)
    def test_title_guard(self,_):
        self.job('怎么笑了')
        write(self.home/'schedule.json',dict(immediate=True,threshold=85,late_threshold=85))
        job = self.home/'queue'/'怎么笑了.json'
        data = read(job)
        row = next(iter(data['results'].values()))
        for wrong in [None, '其他']:
            row['checked_title'] = wrong
            write(job,data)
            self.assertIsNone(ops.choose(self.home,self.cfg,self.day))
            self.assertEqual(read(self.folder/'ranking.json')[0]['reason'],'标题待复核')

    @patch('operations.frames',return_value=[1]*6)
    def test_missing_clip_does_not_block_new_session(self,_):
        write(self.home/'schedule.json',dict(immediate=True,threshold=85,late_threshold=85))
        self.job('旧片').unlink()
        self.job('怎么笑了')
        self.assertEqual(ops.choose(self.home,self.cfg,self.day)[1]['title'],'怎么笑了')
        with patch('operations.receipts',return_value=[dict(submitted=self.day.timestamp())]*4):
            self.assertIsNone(ops.choose(self.home,self.cfg,self.day))

    def test_repeat(self):
        a = dict(title='A',visual=list(range(6)),text='这是测试内容不重复的文本片段测试至少十五个字符',digest='a',duration=36)
        self.assertTrue(ops.duplicate(a,dict(a,title='B',visual=[123]*6,digest='b')))
        self.assertTrue(ops.duplicate(a,dict(a,title='B',text='',digest='b')))
        self.assertFalse(ops.duplicate(a,dict(a,title='B',visual=[65535]*6,text='',digest='b')))

    @patch('operations.frames',return_value=[1]*6)
    async def test_rank_and_restart(self,_):
        self.job('普通',6)
        self.job('怎么笑了')
        send = AsyncMock(return_value='已提交，审核中')
        with patch('operations.local',return_value=self.day),patch('operations.daily',AsyncMock()):
            await autopost.tick(None,None,send)
            await autopost.tick(None,None,send)
        send.assert_awaited_once()
        self.assertEqual(send.await_args.args[1]['title'],'怎么笑了')
        self.assertTrue((self.folder/'slots'/'20261224-1200.json').exists())

    @patch('operations.frames',return_value=[2]*6)
    def test_late_and_hold(self,_):
        self.job('一般',8)
        self.assertIsNone(ops.choose(self.home,self.cfg,self.day.replace(hour=22,minute=30)))
        self.assertIsNotNone(ops.choose(self.home,self.cfg,self.day))
        self.job('没有字幕',0)
        ops.rank(self.home,self.cfg,[],65)
        self.assertEqual(read(self.folder/'ranking.json')[-1]['reason'],'待复核')

    async def test_daily_and_missing_metrics(self):
        row = dict(title='问答',stamp=self.day.timestamp()-86400,passed=True,
                   metrics={'播放':'1.2万','评论':'23','点赞':'1,505'})
        fetch = AsyncMock(return_value=([row],'已发布'))
        with patch('publisher.check_account',AsyncMock(return_value=True)),patch('cleanup.cards',fetch):
            for _ in range(2):
                await ops.daily(self.home,self.cfg,None,self.day)
        fetch.assert_awaited_once()
        report = ops.command(self.home,'report')
        self.assertIn('播放 12000',report)
        self.assertIn('点赞 1505',report)
        self.assertIn('完播率% 未知',report)

    async def test_pause_on_verification(self):
        with patch('operations.choose',return_value=None),patch('operations.daily',side_effect=PermissionError('需要验证')):
            await autopost.tick(None,None,AsyncMock())
        self.assertEqual(read(self.conf)['mode'],'paused')

    async def test_delayed_listing(self):
        row = dict(title='作品 #老四',passed=True,stamp=1000)
        with patch('publisher.asyncio.sleep',AsyncMock()), patch('publisher.check_account',AsyncMock(return_value=True)) as check, patch('cleanup.cards',AsyncMock(side_effect=[([],''),([row],'已发布')])) as cards:
            self.assertEqual(await publisher.recheck_pending(None,'demo','作品','作品 #老四',1000,1020),'listed')
            check.return_value = False
            self.assertEqual(await publisher.recheck_pending(None,'demo','作品','作品 #老四',1000,1020),'pending')
            self.assertEqual(cards.await_count,2)

    async def test_exact_card(self):
        page = Mock(url=publisher.MANAGE)
        page.locator.return_value.evaluate_all = AsyncMock(return_value=['编辑作品'])
        record = dict(title='我的作品',passed=True,stamp=1000)
        with patch('cleanup.cards',AsyncMock(return_value=([record],'已发布'))):
            self.assertEqual(await publisher.manage_result(page,'我的作品',1000),'listed')
            self.assertEqual(await publisher.manage_result(page,'其他标题',1000),'pending')
            self.assertEqual(await publisher.manage_result(page,'我的作品',3000),'pending')

    def test_learning(self):
        rows = [dict(title='为什么吗' if i<3 else '现场',stamp=self.day.timestamp()-86400,
                     passed=True,播放=1000 if i<3 else 100) for i in range(6)]
        ops.summarize(self.folder,self.day,rows,[])
        feedback = read(self.folder/'feedback.json')
        self.assertGreater(feedback['提问'],feedback['直述'])

    def test_samples(self):
        csv = self.home/'sample.csv'
        csv.write_text('标题,播放,时长秒,看点出现秒,评论\n为什么吗,500,40,3,字幕有错字\n')
        report = ops.command(self.home,'samples',csv)
        self.assertIn('中位数 40',report)
        self.assertIn('哪一秒',report)

    def test_invalid_config(self):
        write(self.home/'schedule.json',dict(limit=9))
        with self.assertRaises(ValueError):
            ops.settings(self.home)

    def test_missing_is_not_zero(self):
        r = dict(title='样例',passed=True,stamp=self.day.timestamp())
        stats = ops.today_stats([r,dict(r,播放=0)],self.day)
        self.assertIn('读到播放数 1 条',stats[0])
        self.assertIn('播放 未知',stats[1])
        self.assertIn('播放 0',stats[2])

    async def test_audit(self):
        page = Mock(goto=AsyncMock())
        card = page.locator.return_value
        card.inner_text=AsyncMock(return_value='创作者首页')
        card.first.wait_for=AsyncMock()
        card.evaluate_all=AsyncMock(return_value=[dict(title='标题',status='限制推荐')])
        with patch('publisher.check_account',AsyncMock(return_value=True)):
            msg = await ops.audit(self.home,self.cfg,page)
        self.assertIn('限制推荐',msg)
        self.assertEqual(read(self.folder/'notices.json')['visible'],1)
