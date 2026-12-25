import json
import tempfile
import unittest
from pathlib import Path
from topics import metadata, norm


class Topics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.clip = self.home / '测试主播（游戏）' / '切片' / '精彩一局.mp4'
        self.clip.parent.mkdir(parents=True)
        self.rule = dict(name='测试主播(游戏)', handle='demo123', tags=['测试', '直播切片'],
                         when={'穿越火线':['穿越火线'], '瓦罗兰特':['瓦罗兰特']})
        self.config = self.home / 'topics.json'
        self.save()

    def save(self):
        self.config.write_text(json.dumps({'测试主播(游戏)':self.rule}))

    def test_dynamic_tags(self):
        self.clip.with_suffix('.ass').write_text('Title: 瓦罗兰特\nDialogue: 这局穿越火线')
        tags, target = metadata(self.home, self.clip, True)
        self.assertEqual(tags, ['测试', '直播切片', '穿越火线'])
        self.assertEqual(target, ('测试主播(游戏)', 'demo123'))
        self.assertEqual(norm('ABC（测试）'), 'abc(测试)')

    def test_skip_unrelated(self):
        for path, auto in [(self.clip,False),(self.home/'其他'/'切片'/'测试.mp4', True),
                           (self.clip.parent.parent/'原片.mp4',True)]:
            self.assertEqual(metadata(self.home,path,auto), ([],None))
        self.config.unlink()
        self.assertEqual(metadata(self.home,self.clip,True), ([],None))

    def test_cap_and_dedup(self):
        self.rule['tags'] = ['CF','cf','一','二','三','四','五']
        self.save()
        self.assertEqual(metadata(self.home,self.clip,True)[0], ['CF','一','二','三','四'])

    def test_malformed(self):
        self.rule['handle'] = ''
        self.save()
        with self.assertRaises(ValueError):
            metadata(self.home,self.clip,True)
