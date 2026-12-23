import struct
import tempfile
import unittest
from pathlib import Path

from highlights import choose, ass_text
from sense import compare, consensus, phrases
from types import SimpleNamespace
from timeline import intervals, timeline


def box(kind, payload):
    return struct.pack('>I4s',8+len(payload),kind)+payload


def audio_movie(entries):
    mdhd = box(b'mdhd',bytes(12)+struct.pack('>I',48000))
    hdlr = box(b'hdlr',bytes(8)+b'soun')
    data = b''.join(struct.pack('>II',*entry) for entry in entries)
    stts = box(b'stts',struct.pack('>II',0,len(entries))+data)
    media = box(b'mdia',mdhd+hdlr+box(b'minf',box(b'stbl',stts)))
    return box(b'moov',box(b'trak',media))


def dialogue(t):
    return [dict(a=t+i*3,b=t+i*3+2,text=text,confidence=.92)
            for i,text in enumerate(['谁先来？','你先来','那我来','好啊','结果输了','哈哈哈','服了'])]


class Timing(unittest.TestCase):
    def test_recorded_pattern(self):
        entries = [(1687,1024),(1,192512),(374,1024),(1,193536),
                   (374,1024),(1,192512),(374,1024),(1,193536),(246,1024)]
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder)/'sample.mp4'
            src.write_bytes(audio_movie(entries))
            probe = dict(audio=dict(codec='aac',sample_rate=48000),
                         stream_counts=dict(audio=1),duration=81.299667)
            windows = timeline(src,probe,3059*1024/48000)
            self.assertEqual(len(windows),5)
            self.assertAlmostEqual(windows[-1][2],16)
            self.assertAlmostEqual(windows[0][1],36.010667,places=5)
            self.assertIsNone(choose(dialogue(38),[dict(time=51,rms=.4)],windows))
            self.assertFalse(timeline(src,probe,59))
            src.write_bytes(b'corrupt')
            self.assertFalse(timeline(src,probe,65))

    def test_resumed_dialogue(self):
        windows = [(0,10,0),(10,55,4)]
        rows = [dict(a=9,b=12,text='跨断点',confidence=.99)] + dialogue(12)
        start,end,hook,kept = choose(rows,[dict(time=27,rms=.4)],windows)
        self.assertGreaterEqual(start,14)
        self.assertLessEqual(end,59)
        self.assertEqual(kept[0]['a'],16)
        script = ass_text('标题',kept,start,end)
        self.assertIn('0:00:00.18',script)
        self.assertNotIn('跨断点',script)

    def test_jitter(self):
        windows = intervals([(1500,1024),(1,992),(1,1056),(1,512)],48000,32.06,32.05)
        self.assertEqual(len(windows),1)
        self.assertFalse(intervals([(1500,1024),(3,50000)],48000,32,35))

    def test_music_noise_and_loops(self):
        peaks = [dict(time=14,rms=.95)]
        for text in ['哈哈哈','music','太厉害了']:
            rows = [dict(r,text=text) for r in dialogue(0)]
            self.assertIsNone(choose(rows,peaks,[(0,40,0)]))
        self.assertIsNone(choose(dialogue(0)[:2],peaks,[(0,40,0)]))

    def test_context_disagreement(self):
        rows = compare(dialogue(0),[dict(a=0,b=9,text='谁先来？你先来那我来')])
        self.assertEqual(rows[0]['confidence'],1)
        self.assertEqual(rows[-1]['confidence'],0)
        self.assertNotIn('服了',ass_text('标题',rows,0,30))

    def test_two_character_conflict(self):
        def line(text):
            return dict(text=text,a=1,b=2)
        rows = consensus([[line('吃点')],[line('就两')],[line('吃点')]])
        self.assertLess(rows[0]['confidence'],.73)
        tail = dict(line('结束'),window=(30,33))
        self.assertEqual(consensus([[tail.copy()],[tail.copy()]])[0]['confidence'],0)

    def test_token_time_and_bgm(self):
        r = SimpleNamespace(lang='<|zh|>',tokens=list('太辣了。'),timestamps=[.5,.7,.9,9],
                            event='<|Speech|>',emotion='<|HAPPY|>')
        line = phrases(r,10,20)[0]
        self.assertAlmostEqual(line['a'],10.42)
        self.assertAlmostEqual(line['b'],11.35)
        r.event = '<|BGM|>'
        self.assertFalse(phrases(r,10,20))

    def test_emotion_requires_context(self):
        rows = dialogue(0)
        for index,text in enumerate(['来试试','我来','再来','好啊','太辣了','喝水','好了']):
            rows[index].update(text=text,emotion='<|HAPPY|>')
        peaks = [dict(time=13,rms=.5)]
        self.assertIsNotNone(choose(rows,peaks,[(0,35,0)]))
        self.assertIsNone(choose(rows[4:],peaks,[(0,35,0)]))
