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


class StreamMismatch(RuntimeError):
    """Remux changed the relationship between audio and video."""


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
            failed = [v for v in doc.get('verification') or []
                      if isinstance(v,dict) and v.get('ok') is False]
            detail = doc.get('error') or failed or doc.get('verification')
            if name=='export' and not doc.get('error') and failed and all(
                    v.get('step')=='stream_lengths' for v in failed):
                raise StreamMismatch('音视频结束时间不一致 '+str(failed[0].get('ends')))
            raise RuntimeError(name+' '+str(detail)[:400])
    return doc


def render(src, dest, span=None, subtitles=True, corrected=None, original=None, recovered=None):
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
                return {'skipped':'音画时间差无法可靠校准，待复核','timeline_error':True}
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
        if recovered:
            result.update(recovered=recovered,start=start+recovered[0],end=end+recovered[0])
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
        try:
            tool('export',src,'--preset','copy','-o',temp,writing=True)
            if identity(src)!=signature:
                raise RuntimeError('TS 仍在变化，保留原片')
            item=render(temp,None,original=src)
            if not item.get('timeline_error'):
                return item
            problem=item['skipped']
        except StreamMismatch as exc:
            problem=str(exc)
        temp.unlink(missing_ok=True)
        return recover_segment(src,signature,Path(tmp),problem)


def recover_segment(src,signature,tmp,problem):
    from recovery import safe_spans
    print(src.name,problem,'尝试连续区间',flush=True)
    failures=[]
    no_hook=False
    for i,(left,right) in enumerate(safe_spans(src)[:3]):
        safe = tmp/f'safe-{i}.mp4'
        if identity(src)!=signature:
            raise RuntimeError('原片已经变化')
        try:
            # Accurate seek decodes up to ten seconds before the requested
            # start. If that crosses damaged packets, move inside this span.
            for attempt in range(2):
                try:
                    tool('cut',src,'--start',left,'--end',right,'--accurate',
                         '--preset','veryfast','-o',safe,writing=True)
                    break
                except RuntimeError as err:
                    if attempt or right-left<42 or 'decodable' not in str(err):
                        raise
                    safe.unlink(missing_ok=True)
                    left=round(left+10,3)
            if identity(src)!=signature:
                raise RuntimeError('原片已经变化')
            item=render(safe,None,original=src,recovered=[left,right])
            if not item.get('skipped'):
                return item
            failures.append(item['skipped'])
            if item['skipped'].startswith('没有找到可靠的对白反应'):
                no_hook=True
        except (RuntimeError,ValueError,subprocess.SubprocessError) as err:
            if 'No space left' in str(err) or not enough_space(src):
                raise
            failures.append(str(err)[:120])
        finally:
            safe.unlink(missing_ok=True)
    if no_hook and all(reason.startswith('没有找到可靠的对白反应') for reason in failures):
        return dict(skipped='连续区间未找到可靠的对白反应，保留原片',recovery_reason=problem)
    raise RuntimeError(f'{problem}，连续区间未出片：{failures or "无可用区间"}')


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
        try:
            if src.is_symlink() or identity(src)!=signature:
                raise RuntimeError('录像仍在变化，请待转码完成重试')
            for sidecar in (src.parent/'切片').glob('*.json'):
                try:
                    item = read(sidecar)
                except (OSError,ValueError):
                    continue
                video = sidecar.with_suffix('.mp4')
                if (isinstance(item,dict) and item.get('source')==raw and item.get('file')==str(video)
                        and video.is_file() and not video.is_symlink() and item.get('identity')==identity(video)):
                    data['results'][raw]=item
                    break
            else:
                if src.suffix=='.ts' and not enough_space(src):
                    if data['status']!='space':
                        data.update(status='space')
                        write(job,data)
                    return
                if data['status']=='space':
                    data.update(status='editing')
                    write(job,data)
                data['results'][raw]=render_segment(src,signature)
        except Exception as exc:
            if src.suffix=='.ts' and (getattr(exc,'errno',None)==28 or 'No space left' in str(exc)
                                      or (src.is_file() and not enough_space(src))):
                data.update(status='space')
                write(job,data)
                return
            message = f'{type(exc).__name__}: {str(exc)[:450]}'
            data['results'][raw]=dict(source=raw,skipped='分段失败，保留原片',failure=message)
            print('分段失败',src.name,message,flush=True)
        write(job,data)
    data.pop('error',None)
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
