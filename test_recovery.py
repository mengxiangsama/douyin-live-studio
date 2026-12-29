import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch,Mock

import cli
import cleanup
import editor
import operations
from common import identity, read, write
from recovery import continuous_ranges


class Recovery(unittest.TestCase):
    def test_discontinuities(self):
        tracks=[dict(index=0,codec_type='audio',codec_name='aac'),dict(index=1,codec_type='video')]
        rows=[dict(stream_index=i,dts_time=t/50) for i in (0,1) for t in range(6001)
              if not (i==1 and 2500<t<3000)]
        rows.insert(1001,dict(stream_index=0,dts_time=19.5))
        self.assertEqual(continuous_ranges(tracks,rows),[(62,118)])
        self.assertFalse(continuous_ranges(tracks,rows[:1200]))

    def test_failure_detail_survives(self):
        fail=dict(step='stream_lengths',ends=dict(audio=622.177,video=561.673),ok=False)
        result=Mock(returncode=1,stdout=json.dumps(dict(verified=False,verification=[
            dict(step='probe',ok=True,padding='x'*600),fail])))
        with patch('editor.subprocess.run',return_value=result):
            with self.assertRaisesRegex(editor.StreamMismatch,'622.177'):
                editor.tool('export','file')

    def test_fallback_and_timeline(self):
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/'test.ts'
            src.write_bytes(b'test')
            sig=identity(src)
            for error in (True,False):
                def tool(name,*args,**kw):
                    if error and name=='export':
                        raise editor.StreamMismatch('60s')
                attempts=[{'skipped':'no reaction'},{'file':'ok'}]
                if not error:
                    attempts.insert(0,dict(skipped='gap',timeline_error=True))
                with patch('editor.tool',side_effect=tool),patch('editor.render',side_effect=attempts) as render,patch('recovery.safe_spans',return_value=[(10,70),(90,140)]):
                    self.assertEqual(editor.render_segment(src,sig),{'file':'ok'})
                    self.assertEqual(render.call_args.kwargs['recovered'],[90,140])
                    self.assertEqual(identity(src),sig)

    def test_bad_preroll_moves_inside_span(self):
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/'source.ts'
            src.write_bytes(b'ts')
            with patch('recovery.safe_spans',return_value=[(140.609,208.905)]),patch(
                    'editor.tool',side_effect=[RuntimeError('decodable'),{}]),patch(
                    'editor.render',return_value={'file':'ok'}) as render:
                editor.recover_segment(src,identity(src),Path(tmp),'gap')
            self.assertEqual(render.call_args.kwargs['recovered'],[150.609,208.905])

    def test_missing_source_and_corrupt_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            (folder/'切片').mkdir()
            (folder/'切片'/'old.json').write_text('{')
            src=folder/'new.mp4'
            src.write_bytes(b'new')
            data=dict(status='editing',results={},snapshot={str(folder/'gone.ts'):[1,1],str(src):identity(src)})
            with patch('editor.render',return_value={'file':'new'}) as render:
                editor.process(folder/'job.json',data)
            render.assert_called_once_with(src,None)
            self.assertEqual(data['status'],'review')
            self.assertIn('failure',data['results'][str(folder/'gone.ts')])

    def test_middle_failure_does_not_block_post_or_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve()
            job=home/'queue'/'abc.json'
            folder=home/'demo'
            (folder/'切片').mkdir(parents=True)
            originals={}
            for i in range(1,8):
                src=folder/f'demo_{i}.ts'
                src.write_bytes(b'source')
                originals[str(src)]=identity(src)
            cfg=dict(account='test',since=1,cleanup=True,mode='on')
            write(job,dict(status='editing',ended=20,results={},snapshot=originals,originals=originals,
                           sources=[dict(folder=str(folder),anchor='demo')]))
            def render(src,sig):
                if src.stem=='demo_6':
                    raise ValueError('bad audio')
                dest=folder/'切片'/(src.stem+'.mp4')
                dest.write_bytes(b'clip')
                return dict(file=str(dest),identity=identity(dest),source=str(src),checked_title=dest.stem)
            with patch('editor.render_segment',side_effect=render),patch('editor.enough_space',return_value=True):
                editor.process(job,read(job))
            data=read(job)
            self.assertEqual(data['status'],'review')
            self.assertEqual(len(list(operations.candidates(home,cfg))),6)
            with patch.object(cleanup,'ROOT',home):
                self.assertEqual(len(cleanup.pairs(data,cfg)),6)
            self.assertTrue(cli.prepare_retry(data))
            self.assertFalse(cli.prepare_retry(data))
            with patch('editor.render_segment',return_value={'skipped':'no hook'}) as retry,patch('editor.enough_space',return_value=True):
                editor.process(job,data)
            self.assertEqual(retry.call_count,1)
            self.assertEqual(retry.call_args.args[0].stem,'demo_6')
