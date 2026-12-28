import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import cleanup
import editor
import monitor
from common import identity,read,write


class Storage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root/'demo'
        self.folder.mkdir()
        self.job = self.root/'queue'/'test.json'
        self.paths = [self.folder/f'demo_{n:03}.ts' for n in range(8)]
        for p in self.paths:
            p.write_bytes(b'test')
        sizes = {str(p):identity(p) for p in self.paths}
        write(self.job,dict(status='editing',ended=5,sources=[dict(folder=str(self.folder),anchor='demo')],
                            snapshot=sizes,originals=sizes,results={}))

    def run_job(self):
        editor.process(self.job,read(self.job))

    def test_watermarks(self):
        self.assertTrue(monitor.space_paused(7,1,False))
        self.assertTrue(monitor.space_paused(9,1,True))
        self.assertFalse(monitor.space_paused(10,1,True))
        self.assertTrue(monitor.space_paused(11,12,False))

    def test_wait_resume_and_interruption(self):
        with patch('editor.enough_space',return_value=False),patch('editor.tool') as tool:
            self.run_job()
            self.assertEqual(read(self.job)['status'],'space')
            tool.assert_not_called()
        seen=[]
        def export(name,src,*args,writing):
            self.assertTrue(writing)
            self.assertFalse(list(self.folder.rglob('*.mp4')))
            Path(args[-1]).write_bytes(b'partial')
            seen.append(src)
            if len(seen)==3:
                raise KeyboardInterrupt
        with patch('editor.enough_space',return_value=True),patch('editor.tool',side_effect=export),patch('editor.render',return_value={'skipped':'test'}):
            with self.assertRaises(KeyboardInterrupt):
                self.run_job()
            self.assertEqual(len(read(self.job)['results']),2)
            self.assertFalse(list(self.folder.rglob('*.mp4')))
            self.run_job()
        self.assertEqual(seen,self.paths[:3]+self.paths[2:])
        self.assertEqual(read(self.job)['status'],'review')
        self.assertTrue(all(p.exists() for p in self.paths))

    def test_out_of_space_during_export(self):
        with patch('editor.enough_space',return_value=True),patch('editor.tool',side_effect=OSError(28,'No space left')),patch('editor.render') as render:
            self.run_job()
            render.assert_not_called()
        self.assertEqual(read(self.job)['status'],'space')
        self.assertTrue(all(p.exists() for p in self.paths))

    def test_verified_ts_only(self):
        cfg=dict(cleanup=True,mode='on',account='demo',since=0)
        write(self.root/'auto.json',cfg)
        d=read(self.job)
        src=self.paths[0]
        out=self.folder/'切片'/'test.mp4'
        out.parent.mkdir()
        out.write_bytes(b'video')
        d.update(status='review',results={str(p):dict(skipped='no clip') for p in self.paths})
        d['results'][str(src)]=dict(file=str(out),identity=identity(out),duration=35,source=str(src))
        write(self.job,d)
        with patch.multiple(cleanup,ROOT=self.root,HOME=self.root),patch('cleanup.validate') as validate:
            asyncio.run(cleanup.clean_sources(cfg))
            validate.assert_called_once_with(out,35)
        self.assertFalse(src.exists())
        self.assertTrue(out.exists() and all(p.exists() for p in self.paths[1:]))
