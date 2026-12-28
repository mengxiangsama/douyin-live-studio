import fcntl
import json
import os
import shutil
import subprocess
import sys
from timeline import timeline
from highlights import transcribe, choose, acoustic_peaks, title_for, ass_text
import tempfile
import time
from pathlib import Path

from common import HOME, ROOT, SKILL, read, write, identity


def tool(name, *args, writing=False, env=None):
    cmd = [sys.executable, str(SKILL/(name+'.py')), *map(str,args), '--json']
    for dry in ([True,False] if writing else [False]):
        run = subprocess.run(cmd + (['--dry-run'] if dry else []),
                             capture_output=True, text=True, timeout=7200,env=env)
        try:
            doc = json.loads(run.stdout)
        except ValueError:
            raise RuntimeError(name + ' 未返回 JSON ' + run.stderr[-240:])
        if run.returncode or (writing and not dry and not doc.get('verified')):
            raise RuntimeError(name + ' ' + str(doc.get('error',doc.get('verification')))[:400])
    return doc


def render(src, dest, span=None, subtitles=True, corrected=None, original=None):
    src = Path(src).resolve()
    auto = dest is None
    folder = (original or src).parent/'切片' if auto else Path(dest).resolve().parent
    folder.mkdir(parents=True,exist_ok=True)
    probe = tool('probe',src)
    duration = probe['duration']
    if not probe.get('video') or not probe.get('audio'):
        raise ValueError('缺少音视频流')
    if span is None and duration<30:
        return {'skipped':'素材不足 30 秒'}
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        tmp = Path(tmp)
        rows, hook, windows = [], None, []
        if span is None:
            rows,length = transcribe(src,tmp,tool)
            windows = timeline(src,probe,length)
            if not windows:
                return {'skipped':'音画时间差无法可靠校准，待复核'}
            if not any(b-a>=30 for a,b,_ in windows):
                return {'skipped':'断流后没有连续 30 秒素材，待复核'}
            plan = choose(rows,acoustic_peaks(tmp/'speech.wav'),windows)
            if not plan:
                return {'skipped':'没有找到可靠的对白反应，需人工复核','windows':windows}
            start,end,hook,rows = plan
        else:
            start,end = span
        if not 0 <= start < end <= duration+.001 or not 29.999<=end-start<=90.001:
            raise ValueError('请指定原片内 30 到 90 秒的片段')
        if auto:
            title = title_for(rows,hook,folder)
            if not title:
                # Keep the cut for review, never publish a placeholder or an ASR fragment.
                title = '对白待复核'
                for candidate in ['对白待复核','对话待复核','片段待复核','现场待复核','直播待复核','对白待校对','对话待校对','片段待校对']:
                    if not any((folder/(candidate+ext)).exists() for ext in ('.mp4','.png','.ass','.json')):
                        title = candidate
                        break
                else:
                    return {'skipped':'标题无法确认，请人工复核'}
            dest = folder/(title+'.mp4')
        dest = Path(dest).absolute()
        if dest.exists() or dest.is_symlink() or dest.suffix!='.mp4' or dest==src:
            raise ValueError('文件名冲突，请手动指定新的标题')
        for ext in ('.ass','.png','.json'):
            if dest.with_suffix(ext).exists():
                raise ValueError('同名预览或字幕已存在')
        job = tmp/'project.json'
        video = tmp/'vertical.mp4'
        write(job,dict(clips=[{'src':str(src),'in':start,'out':end}],
                       frame=dict(width=1080,aspect='9:16',fps=30,fit='blur'),
                       loudness=dict(lufs=-14,tp=-1.8),output=str(video)))
        result = tool('render',job,'--intermediate-preset','veryfast',writing=True)
        if subtitles:
            if span is not None and not corrected:
                rows,length = transcribe(video,tmp,tool)
            script = tmp/'captions.ass'
            if corrected:
                shutil.copyfile(corrected,script)
            else:
                script.write_text(ass_text(dest.stem,rows,start if span is None else 0,
                              end if span is None else end-start,probe['video']['width']>probe['video']['height']))
            out = tmp/'caption.mp4'
            result = tool('caption',video,'--ass',script,'--preset','veryfast','-o',out,writing=True)
            video = out
        file_id = result['output_identity']
        check = tool('check',video,'--platform','tiktok','--expect-identity',
                     f"{file_id['size']}:{file_id['mtime_ns']}")
        if check['failed']:
            raise RuntimeError('输出格式检查未通过')
        info = tool('probe',video)
        v = info['video']
        if (v['width'],v['height'],v['fps']) != (1080,1920,30) or abs(info['duration']-(end-start))>1:
            raise RuntimeError('竖屏参数或时长异常')
        sheet = dest.with_suffix('.png')
        tool('look',video,'--tiles','3x2','--width','720','-o',tmp/'sheet.png')
        result = dict(source=str(original or src),start=start,end=end,file=str(dest),sheet=str(sheet),
                    duration=info['duration'],windows=windows,warnings=check['warnings'],identity=identity(video),status='待复核',
                    uncertain=sum(r['confidence']<.78 for r in rows),
                    review_ranges=[[round(r['a']-start,2),round(r['b']-start,2)]
                                   for r in rows if r['confidence']<.78] if span is None else [])
        if auto:
            result['checked_title'] = None if title.endswith(('待复核','待校对')) else title
        write(dest.with_suffix('.json'),result)
        if subtitles:
            os.link(script,dest.with_suffix('.ass'))
        os.link(tmp/'sheet.png',sheet)
        os.link(video,dest)
        return result


def discover(data):
    files = set()
    for part in data['sources']:
        for f in Path(part['folder']).iterdir():
            if not f.name.startswith(part['anchor']+'_') or f.suffix.lower() not in ('.ts','.mp4','.mkv','.flv'):
                continue
            if f.is_symlink() or not f.is_file():
                continue
            stat = f.stat()
            born = getattr(stat,'st_birthtime',stat.st_mtime)
            if part['since'] <= born <= data['ended']+1:
                files.add(f)
    # A remuxed MP4 may be created after the first offline poll.
    return sorted({p.with_suffix('.mp4') if p.with_suffix('.mp4').is_file() else p for p in files})


def enough_space(src):
    # Include MP4 overhead, decoded audio, render intermediates and reserve.
    return shutil.disk_usage(src.parent).free >= src.stat().st_size * 1.1 + 4 * 1024**3


def render_segment(src, signature):
    if src.suffix != '.ts':
        return render(src,None)
    with tempfile.TemporaryDirectory(prefix='.studio-remux-',dir=src.parent) as tmp:
        temp = Path(tmp)/'segment.mp4'
        tool('export',src,'--preset','copy','-o',temp,writing=True)
        if identity(src)!=signature:
            raise RuntimeError('TS 仍在变化，保留原片')
        return render(temp,None,original=src)


def process(job, data):
    if data['status']=='waiting':
        sources = discover(data)
        snapshot = {str(p):identity(p) for p in sources}
        if not sources or snapshot != data.get('snapshot'):
            data.update(snapshot=snapshot,stable=time.time())
            if time.time()-data['ended']>7200 and not sources:
                raise RuntimeError('未找到本场录像')
            write(job,data)
            return
        if time.time()-data['stable'] < 15:
            return
        if sys.platform=='darwin':
            # A stalled writer may not change file size during the stability window.
            for src in sources:
                proc = subprocess.run(['/usr/sbin/lsof','-F','a',str(src)],capture_output=True,text=True)
                if any(line in ('aw','au') for line in proc.stdout.splitlines()):
                    return
        # Snapshot only the recorder's original TS alongside each remuxed MP4.
        originals = {}
        for src in sources:
            ts = src.with_suffix('.ts')
            if ts.is_file() and not ts.is_symlink() and any(
                    str(ts.parent)==part['folder'] and ts.name.startswith(part['anchor']+'_')
                    and part['since']<=getattr(ts.stat(),'st_birthtime',ts.stat().st_mtime)<=data['ended']+1
                    for part in data['sources']):
                originals[str(ts)] = identity(ts)
        data.update(status='editing',results={},originals=originals)
        write(job,data)
    for raw,signature in data['snapshot'].items():
        if raw in data['results']:
            continue
        src = Path(raw)
        if identity(src)!=signature:
            raise RuntimeError('录像仍在变化，请待转码完成重试')
        # Recover a finished output if the process stopped before saving the job.
        for sidecar in (src.parent/'切片').glob('*.json'):
            item = read(sidecar)
            video = sidecar.with_suffix('.mp4')
            if item.get('source')==str(src) and video.exists() and item.get('identity')==identity(video):
                data['results'][raw]=item
                break
        else:
            if src.suffix=='.ts':
                if not enough_space(src):
                    if data['status']!='space':
                        data.update(status='space')
                        write(job,data)
                    return
                if data['status']=='space':
                    data.update(status='editing')
                    write(job,data)
            try:
                data['results'][raw]=render_segment(src,signature)
            except (OSError,RuntimeError) as exc:
                if src.suffix!='.ts' or (enough_space(src) and 'No space left' not in str(exc)
                                         and getattr(exc,'errno',None)!=28):
                    raise
                data.update(status='space')
                write(job,data)
                return
        write(job,data)
    data.update(status='review')
    write(job,data)


def worker():
    guard = (HOME/'editor.lock').open('a+')
    fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
    os.nice(8)
    retry_cleanup = 0
    while True:
        for job in sorted((HOME/'queue').glob('*.json')):
            data = read(job)
            if data['status'] not in ('waiting','editing','space'):
                continue
            try:
                process(job,data)
            except Exception as exc:
                data.update(status='error',error=str(exc)[:500])
                write(job,data)
            print(job.stem,data['status'],flush=True)
        # A posting pause must not suspend local recording cleanup.
        if time.monotonic() >= retry_cleanup:
            try:
                import asyncio
                from cleanup import clean_sources
                config = HOME/'auto.json'
                cfg = read(config) if config.is_file() else {}
                if cfg.get('mode') == 'paused' and cfg.get('cleanup'):
                    asyncio.run(clean_sources(cfg))
            except Exception as exc:
                print('原片清理暂缓',type(exc).__name__,flush=True)
            retry_cleanup = time.monotonic()+30
        time.sleep(5)
