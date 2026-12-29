import io
import logging
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import monitor
from reconnect import Reconnect


class RetryTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.out = self.root/'主播_2026-12-29_%03d.ts'
        self.log = io.StringIO()
        logger = logging.Logger('test')
        logger.addHandler(logging.StreamHandler(self.log))
        self.retry = Reconnect(logger,stall=.15)
        self.room = 'https://example.invalid/?cookie=SECRET'
        self.cmd = ['ffmpeg','-y','-i','https://example.invalid/?key=SECRET',str(self.out)]

    def fake(self,code=1,msg=b''):
        child = Mock(pid=100,stdout=io.BytesIO(msg),returncode=code)
        child.poll.return_value = code
        return patch('reconnect.subprocess.Popen',return_value=child)

    def delay(self):
        return self.retry.delay(self.room,30,False)

    def test_exit_retries_without_leaking(self):
        with self.fake(msg=b'HTTP error 403 Forbidden ?auth=SECRET\nCookie: SECRET\n'):
            self.retry.record(self.room,self.cmd,lambda:None)
        self.assertEqual(self.delay(),0)
        self.assertIn('HTTP_403',self.log.getvalue())
        self.assertNotIn('SECRET',self.log.getvalue())
        self.assertEqual(self.retry.delay('other',30,False),30)
        self.assertEqual([self.delay() for _ in range(7)],[1,2,4,8,15,30,30])
        with self.fake(0,b'out_time_us=35000000\n'):
            self.retry.record(self.room,self.cmd,lambda:None)
        self.assertEqual(self.delay(),0)
        self.retry.offline(self.room)
        self.assertEqual(self.delay(),30)

    def test_no_overwrite_or_duplicate(self):
        existing = Path(str(self.out).replace('%03d','000'))
        existing.write_bytes(b'first')
        with self.fake(0) as popen:
            self.retry.record(self.room,self.cmd,lambda:None)
        cmd = popen.call_args.args[0]
        self.assertNotEqual(cmd[-1],str(self.out))
        self.assertIn('%03d.ts',cmd[-1])
        self.assertNotIn('-y',cmd)
        self.assertEqual(existing.read_bytes(),b'first')
        self.assertEqual(popen.call_count,1)

    def test_stopped(self):
        for reason in ['disk_pause','removed']:
            with self.fake():
                self.retry.record(self.room,self.cmd,lambda:reason)
            self.assertEqual(self.delay(),30)

    def test_spawn_failure(self):
        with patch('reconnect.subprocess.Popen',side_effect=OSError(2,'SECRET')):
            with self.assertRaises(OSError):
                self.retry.record(self.room,self.cmd,lambda:None)
        self.assertEqual(self.delay(),0)
        self.assertNotIn('SECRET',self.log.getvalue())

    @unittest.skipUnless(shutil.which('ffmpeg'),'ffmpeg unavailable')
    def test_real_http_failure(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading

        class Offline(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_error(503)
            def log_message(self,*args):
                pass
        with HTTPServer(('127.0.0.1',0),Offline) as server:
            server.timeout=4
            thread=threading.Thread(target=server.handle_request,daemon=True)
            thread.start()
            self.retry.stall=5
            self.cmd[3]=f'http://127.0.0.1:{server.server_port}/fixture?key=SECRET'
            with patch.dict('os.environ',{'no_proxy':'127.0.0.1','NO_PROXY':'127.0.0.1'}):
                proc=self.retry.record(self.room,self.cmd,lambda:None)
            thread.join(timeout=5)
        self.assertNotEqual(proc.returncode,0)
        self.assertEqual(self.delay(),0)
        self.assertIn('HTTP_503',self.log.getvalue())
        self.assertNotIn('SECRET',self.log.getvalue())

    def test_stalled_process(self):
        cmd = ['/bin/sh','-c','exec sleep 20']
        original = subprocess.Popen
        with patch('reconnect.subprocess.Popen',side_effect=lambda *a,**kw: original(cmd,**kw)):
            proc = self.retry.record(self.room,self.cmd,lambda:None)
        self.assertIsNotNone(proc.poll())
        self.assertIn('stalled',self.log.getvalue())
        self.assertEqual(self.delay(),0)

    @unittest.skipUnless(shutil.which('ffmpeg'),'ffmpeg unavailable')
    def test_real_ffmpeg_eof_and_reopen(self):
        self.retry.stall = 10
        cmd=['ffmpeg','-y','-v','error','-f','lavfi','-i','color=s=96x96:r=10',
             '-t','1','-c:v','mpeg2video','-f','segment','-segment_time','1800',
             '-segment_format','mpegts','-reset_timestamps','1',str(self.out)]
        for n in range(2):
            proc=self.retry.record(self.room,cmd,lambda:None)
            self.assertEqual(proc.returncode,0,self.log.getvalue())
            self.assertEqual(self.delay(),n)
        self.assertEqual(len(list(self.root.glob('*.ts'))),2)
        self.assertIn('event=receiving',self.log.getvalue())

    @unittest.skipUnless((monitor.REC/'main.py').exists(),'recorder unavailable')
    def test_instrumented_recorder(self):
        import types
        code=monitor.instrument((monitor.REC/'main.py').read_text(encoding='utf-8-sig'))
        funcs={c.co_name:c for c in code.co_consts if isinstance(c,types.CodeType)}
        self.assertIn('delay',funcs['start_record'].co_names)
        env=dict(_retry=self.retry,recording={'name'},url_comments=[],exit_recording=False,
                 create_time_file=False,split_video_by_time=True,converts_to_mp4=False,
                 Path=Path,time=time)
        check=types.FunctionType(funcs['check_subprocess'],env)
        with self.fake(0):
            self.assertFalse(check('name','https://live.douyin.com/123',self.cmd,'TS',''))
        self.assertFalse(env['recording'])
        self.assertEqual(self.retry.delay('https://live.douyin.com/123',300,False),0)
