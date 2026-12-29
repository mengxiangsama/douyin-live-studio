"""Observe the recorder's own confirmed live status, including reconnects."""
import fcntl
import hashlib
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from reconnect import Reconnect, logger_for
from common import HOME, REC, ROOT, read, write

lock = threading.Lock()


def transition(room, directory=None, anchor=None):
    key = hashlib.sha256(room.encode()).hexdigest()
    active = HOME / 'active' / (key + '.json')
    with lock:
        if directory is not None:
            data = read(active) if active.exists() else dict(id=uuid.uuid4().hex, sources=[])
            directory = str(Path(directory).resolve())
            if not any(x['folder'] == directory for x in data['sources']):
                data['sources'].append(dict(folder=directory, anchor=anchor, since=time.time()-1))
            write(active, data)
        elif active.exists():
            data = read(active)
            data.update(ended=time.time(), status='waiting')
            queue = HOME / 'queue' / (data['id'] + '.json')
            write(active, data)
            queue.parent.mkdir(exist_ok=True)
            os.replace(active, queue)
            print('下播，剪辑已排队', data['id'], flush=True)


def event(room, platform, payload, *args):
    if platform != '抖音直播' or not isinstance(payload,dict):
        return
    if payload.get('status') != (2 if args else 4):
        return
    try:
        transition(room,*args)
    except Exception as exc:
        print('剪辑事件保存失败', type(exc).__name__, flush=True)


def space_paused(free, configured, paused):
    # Preserve room for one 30-minute remux and clipping work space.
    return free < max(8, configured) + (2 if paused else 0)


def instrument(text):
    # Let the editor remux one closed TS at a time, never a thread per segment.
    setting = next(line for line in text.splitlines() if line.startswith('    converts_to_mp4 ='))
    text = text.replace(setting,setting+" and video_save_type.upper() != 'TS'")
    # Preserve upstream post-processing, but own the Douyin TS process lifetime.
    a = text.index('    process = subprocess.Popen(', text.index('def check_subprocess('))
    b = text.index('    subs_file_path =',a)
    spawn = text[a:b]
    if 'ffmpeg_command, stdin=subprocess.PIPE' not in spawn:
        raise RuntimeError('无法定位录制进程')
    text = text[:a]+"""    if save_type == 'TS' and 'douyin.com/' in record_url:
        try:
            process = _retry.record(record_url,ffmpeg_command,
                lambda: 'removed' if record_url in url_comments else
                        'disk_pause' if exit_recording else None)
        finally:
            recording.discard(record_name)
        if record_url in url_comments or exit_recording:
            clear_record_info(record_name,record_url)
            return record_url in url_comments
    else:
"""+''.join('    '+line if line.strip() else line for line in spawn.splitlines(True))+text[b:]
    lookup = "                    if not port_info.get(\"anchor_name\", ''):"
    if text.count(lookup)!=1:
        raise RuntimeError('无法定位房间状态检查')
    text = text.replace(lookup,lookup+"""
                        if platform == '抖音直播':
                            _retry.note(record_url,'lookup_failed')""")
    wait = '                while x:'
    if text.count(wait)!=1:
        raise RuntimeError('无法定位重连等待')
    text = text.replace(wait,"""                x = _retry.delay(record_url,x,exit_recording or record_url in url_comments)
"""+wait)
    start = text.index("    if utils.check_disk_capacity(check_path, show=first_run) < disk_space_limit:")
    end = text.index("    def contains_url(",start)
    if 'sys.exit(-1)' not in text[start:end]:
        raise RuntimeError('磁盘保护逻辑版本不匹配')
    text = text[:start]+'''    exit_recording = _space_paused(utils.check_disk_capacity(check_path, show=first_run),
                                     disk_space_limit, exit_recording)

'''+text[end:]
    live = '                            content = f"\\r{record_name} 正在直播中..."'
    if text.count(live)!=1:
        raise RuntimeError('无法定位开播检查')
    text = text.replace(live, '''                            if exit_recording:
                                time.sleep(10)
                                continue
'''+live)

    for marker, call in [
        ("if port_info['is_live'] is False:", "_studio(record_url,platform,locals().get('json_data'))"),
        ("recording.add(record_name)", "_studio(record_url,platform,locals().get('json_data'),full_path,anchor_name)")]:
        lines = text.splitlines(keepends=True)
        hits = [i for i, line in enumerate(lines) if line.strip() == marker]
        if len(hits) != (1 if marker.endswith(":") else 2):
            raise RuntimeError("录制器版本不匹配，请核对 " + marker)
        i = hits[0]
        indent = lines[i].split(marker)[0] + ('    ' if marker.endswith(':') else '')
        lines.insert(i+1, indent + call + '\n')
        text = ''.join(lines)
    line = 'print(f"当前时间: {now}")'
    if text.count(line)!=1:
        raise RuntimeError("无法定位终端状态栏")
    text = text.replace(line,line+'\n            _studio_status(recording, exit_recording)')
    # Preserve the user's raw TS even if an older configuration requests removal.
    setting = next(line for line in text.splitlines() if line.strip().startswith('delete_origin_file ='))
    text = text.replace(setting,'    delete_origin_file = False')
    return compile(text, str(REC/'main.py'), 'exec')


def status(recording, paused=False):
    if paused:
        print("磁盘空间不足，暂停录制，释放空间后自动恢复")
    try:
        jobs = [read(p) for p in (HOME/'queue').glob('*.json')]
        print(f'下播自动剪辑已开启 | 录制中 {len(recording)} | ' + ' | '.join(
            label+str(sum(data['status']==key for data in jobs))
            for key,label in [('waiting','等待转码 '),('space','等待磁盘空间 '),('editing','剪辑中 '),('review','待审核 '),('error','失败 ')]))
        for job in jobs:
            if job['status']=='error':
                print(job['id'],job['error'][:90])
    except OSError:
        print('剪辑队列暂时不可读')


def run():
    guard = (HOME/'monitor.lock').open('a+')
    try:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("直播工作台已运行，已阻止重复启动")
    # An older standalone installation does not take our lock.
    if sys.platform == 'darwin':
        check = subprocess.run(['/usr/sbin/lsof','-a','-d','cwd','-c','Python','-c','python','-t',str(REC)],
                               capture_output=True,text=True)
        for pid in check.stdout.split():
            if pid.isdecimal() and int(pid)!=os.getpid():
                cmd = subprocess.run(['/bin/ps','-p',pid,'-o','args='],text=True,capture_output=True).stdout
                if 'main.py' in cmd or 'monitor.py' in cmd:
                    raise SystemExit('检测到原录制程序仍在运行，已阻止重复录制')
    guard.truncate(0)
    guard.seek(0)
    guard.write(str(os.getpid()))
    guard.flush()
    main = REC/'main.py'
    code = instrument(main.read_text(encoding='utf-8-sig'))
    # The editor has a separate process so CPU-heavy jobs cannot block room polling.
    log = (HOME/'editor.log').open('a')
    worker = subprocess.Popen([ROOT/'studio', 'worker'], stdout=log, stderr=log)
    def supervise():
        nonlocal worker
        while True:
            worker.wait()
            if closing.wait(3):
                return
            worker = subprocess.Popen([ROOT/'studio', 'worker'], stdout=log, stderr=log)
    closing = threading.Event()
    threading.Thread(target=supervise,daemon=True).start()
    os.chdir(REC)
    sys.path.insert(0, str(REC))
    sys.argv = [str(main)]
    retry = Reconnect(logger_for(HOME))
    def observe(room, platform, payload, *args):
        if platform=='抖音直播' and not args and isinstance(payload,dict) and payload.get('status')==4:
            retry.offline(room)
        event(room,platform,payload,*args)

    env = dict(__name__='__main__', __file__=str(main), _retry=retry, _studio=observe, _studio_status=status, _space_paused=space_paused)
    try:
        exec(code, env)
    finally:
        closing.set()
        if worker.poll() is None:
            worker.terminate()


if __name__ == '__main__':
    run()
