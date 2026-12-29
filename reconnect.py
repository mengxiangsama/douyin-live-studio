"""Douyin TS recorder diagnostics. Never persist a URL, command or raw stderr."""
import hashlib
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time
import uuid


def logger_for(home):
    log = logging.getLogger('studio.reconnect')
    log.setLevel(logging.INFO)
    log.propagate = False
    if not log.handlers:
        handler = RotatingFileHandler(home/'recording.log', maxBytes=2**20,
                                      backupCount=4, encoding='utf-8', delay=True)
        handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
        log.addHandler(handler)
    return log


def classify(line):
    # Allowlist diagnostic categories only. FFmpeg messages may include headers.
    match = re.search(rb'(?:http error |server returned |http/[\d.]+ )([45]\d\d)\b',line)
    if match:
        return 'HTTP_'+match[1].decode()
    for token, label in ((b'no space left','disk_full'), (b'timed out','timeout'),
                         (b'connection reset','reset'), (b'connection refused','refused'),
                         (b'resolve hostname','dns'), (b'network is unreachable','network'),
                         (b'end of file','eof'), (b'broken pipe','broken_pipe'),
                         (b'input/output error','io'), (b'invalid data','invalid_media'),
                         (b'certificate verify failed','tls')):
        if token in line:
            return label
    return None


class Reconnect:
    def __init__(self, log, stall=30):
        self.log = log
        self.stall = stall
        self.attempts = {}

    def note(self, room, event, **fields):
        key = hashlib.sha256(room.encode()).hexdigest()[:12]
        self.log.info('room=%s event=%s %s', key, event,
                      ' '.join(f'{k}={v}' for k,v in fields.items()))

    def offline(self, room):
        if self.attempts.pop(room,None) is not None:
            self.note(room,'offline')

    def delay(self, room, normal, stopped):
        if stopped:
            self.attempts.pop(room,None)
        n = self.attempts.get(room)
        if n is None:
            return normal
        delay = (0,1,2,4,8,15,30)[min(n,6)]
        self.attempts[room] = n+1
        self.note(room,'retry',attempt=n+1,wait_s=delay)
        return delay

    def record(self, room, cmd, stop):
        """Wait for exit before re-querying the room on the same recorder thread."""
        progress = dict(last=time.monotonic(), media=None, reason=None)
        began = progress['last']
        # On same-second reconnect -y must never truncate the previous TS.
        cmd = list(cmd)
        target = Path(cmd[-1])
        if os.path.lexists(str(target).replace('%03d','000')):
            cmd[-1] = str(target.with_name(target.stem.replace('_%03d','')+
                         '_'+uuid.uuid4().hex[:10]+('_%03d' if '%03d' in target.name else '')+'.ts'))
        if cmd[1] == '-y':
            cmd[1] = '-n'
        cmd[1:1] = ['-nostats','-progress','pipe:1']
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT)
        except OSError as err:
            self.note(room,'spawn_error',errno=err.errno)
            self.attempts.setdefault(room,0)
            raise
        self.note(room,'start',pid=proc.pid)

        def drain():
            for line in iter(lambda:proc.stdout.readline(8192),b''):
                if re.fullmatch(rb'out_time_us=-?\d+\s*',line):
                    pos = int(line.split(b'=')[1])
                    prev = progress['media']
                    if prev is None or pos != prev:
                        if prev is None:
                            self.note(room,'receiving',pid=proc.pid)
                        progress.update(last=time.monotonic(),media=pos)
                else:
                    reason = classify(line.lower())
                    if reason and reason != progress['reason']:
                        progress['reason'] = reason
                        self.note(room,'diagnostic',pid=proc.pid,reason=reason)

        reader = threading.Thread(target=drain,daemon=True)
        reader.start()
        reason = None
        try:
            while proc.poll() is None:
                reason = stop()
                if not reason and time.monotonic()-progress['last'] >= self.stall:
                    reason = 'stalled'
                if reason:
                    proc.send_signal(signal.SIGINT)
                    break
                try:
                    proc.wait(timeout=.25)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if proc.poll() is None:
                if not reason:
                    proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            reader.join()
            proc.stdout.close()
        elapsed = int(time.monotonic()-began)
        media = (progress['media'] or 0)/1e6
        self.note(room,'exit',pid=proc.pid,code=proc.returncode,elapsed_s=elapsed,
                  media_s=round(media,2),reason=reason or progress['reason'] or
                  ('eof' if not proc.returncode else 'unknown'))
        if reason in ('removed','disk_pause') or stop():
            self.attempts.pop(room,None)
        elif media>=30:
            self.attempts[room] = 0
        else:
            self.attempts.setdefault(room,0)
        return proc
