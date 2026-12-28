"""Local scheduling, candidate ranking and account-scoped performance feedback."""
import hashlib
import json
import re
import statistics
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from common import identity, read, write

ZONE = ZoneInfo('Asia/Shanghai')
TIMES = ('12:00', '18:00', '20:30', '22:30')
DEFAULT = dict(slots=list(TIMES), limit=4, threshold=65, late_threshold=80, window=20, immediate=False)


def settings(home):
    path = home/'schedule.json'
    opts = {**DEFAULT, **(read(path) if path.exists() else {})}
    slots = opts['slots']
    if not (type(opts['immediate']) is bool and isinstance(slots,list) and 1<=len(slots)<=4 and sorted(set(slots))==slots
            and all(re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',s) for s in slots)
            and all(type(opts[k]) is int for k in ('limit','window','threshold','late_threshold'))
            and 1<=opts['limit']<=4 and 1<=opts['window']<=30
            and 0<=opts['threshold']<=opts['late_threshold']<=100):
        raise ValueError('请核对 schedule.json')
    return opts


def folder(home,cfg):
    return home/'operations'/hashlib.sha256(cfg['account'].encode()).hexdigest()[:20]


def local(stamp):
    return datetime.fromtimestamp(stamp,ZONE)


def receipts(home,cfg):
    for path in (home/'auto-results').glob('*/*.mp4.json'):
        r = read(path)
        if r.get('account')==cfg['account'] and r.get('submitted'):
            yield r


def window(now,opts,history):
    today = [local(r['submitted']) for r in history if local(r['submitted']).date()==now.date()]
    if len(today)>=opts['limit']:
        return None
    for label in opts['slots']:
        h,m = map(int,label.split(':'))
        start = now.replace(hour=h,minute=m,second=0,microsecond=0)
        if start<=now<start+timedelta(minutes=opts['window']) and not any(
                t>=start or now-t<timedelta(minutes=60) for t in today):
            return label
    return None


def frames(path):
    import cv2
    video = cv2.VideoCapture(str(path))
    hashes = []
    try:
        n = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
        for k in range(6):
            video.set(cv2.CAP_PROP_POS_FRAMES,int(n*(k+.5)/6))
            ok,frame = video.read()
            if not ok:
                raise ValueError('无法读取成片画面')
            h = len(frame)
            gray = cv2.cvtColor(frame[h//3:2*h//3],cv2.COLOR_BGR2GRAY)
            small = cv2.resize(gray,(10,9),interpolation=cv2.INTER_AREA)
            hashes.append(int(''.join('1' if b else '0' for b in
                                     (small[:,1:]>small[:,:-1]).flat),2))
    finally:
        video.release()
    return hashes


def feature(home,item):
    from publisher import fingerprint
    path = Path(item['file'])
    if path.is_symlink() or identity(path)!=item['identity']:
        raise ValueError('成片已变化')
    sub = path.with_suffix('.ass')
    key = hashlib.sha256(str((path,item['identity'],identity(sub) if sub.exists() else None)).encode()).hexdigest()
    cache = home/'features'/(key+'.json')
    if cache.exists():
        return read(cache)
    lines = []
    if sub.is_file() and not sub.is_symlink():
        for line in sub.read_text(encoding='utf-8-sig').splitlines():
            if line.startswith('Dialogue:'):
                text = re.sub(r'\{[^}]*\}', '',line.split(',',9)[-1]).replace(r'\N','')
                if text and text!=path.stem:
                    lines.append(text)
    text = ''.join(lines)
    duration = item.get('duration',0)
    risk = item.get('uncertain',0)
    score = 35 + (15 if 30<=duration<=45 else 8) + min(20,len(set(lines))*2)
    score += 10*bool(re.search('怎么|为啥|谁|吗|[?？]',text[:40]+path.stem))
    score += 12*bool(re.search('哈哈|笑|居然|没想到|结果|竟然|不行|反而|太.{1,5}了|哎呀',text))
    score -= round(28*risk/max(1,len(lines)+risk))
    normalized = re.sub(r'[^一-鿿a-z0-9]','',text.lower())
    f = dict(digest=fingerprint(path),visual=frames(path),text=normalized,
             score=max(0,score),duration=duration,lines=len(lines),title=path.stem,
             anchor=path.parent.parent.name,kind=genre(path.stem))
    write(cache,f)
    return f


def genre(title):
    if re.search('[?？]|为啥|怎么|谁|吗',title):
        return '提问'
    if re.search('却|竟|没想到|结果|反转|以前|现在|居然',title):
        return '转折'
    return '直述'


def duplicate(a,b):
    if a['digest']==b['digest'] or a['title']==b['title']:
        return True
    def grams(s):
        return {s[i:i+3] for i in range(len(s)-2)}
    x,y = grams(a['text']),grams(b['text'])
    overlap = len(x & y)/max(1,len(x|y))
    same = sum((i^j).bit_count()<=6 for i,j in zip(a['visual'],b['visual']))
    return ((min(len(x),len(y))>=15 and overlap>=.78) or
            (same>=5 and (overlap>.35 or (same==6 and len(set(a['visual']))>=4
                                               and abs(a['duration']-b['duration'])<.75))))


def candidates(home,cfg):
    for job in sorted((home/'queue').glob('*.json')):
        data = read(job)
        if data.get('ended',0)<cfg['since'] or data.get('status')!='review':
            continue
        for raw,item in data.get('results',{}).items():
            if not item.get('file') or item.get('skipped') or item.get('source')!=raw:
                continue
            path = Path(item['file'])
            state = home/'auto-results'/job.stem/(path.name+'.json')
            if path.parent==Path(raw).parent/'切片' and path.suffix=='.mp4' and not state.exists():
                yield item,state


def rank(home,cfg,history,cutoff,slot=None):
    d = folder(home,cfg)
    feedback = read(d/'feedback.json') if (d/'feedback.json').exists() else {}
    past = [r['feature'] for r in history if r.get('feature')]
    require_title = settings(home)['immediate']
    ranked = []
    for item,state in candidates(home,cfg):
        try:
            f = feature(home,item)
        except FileNotFoundError:
            # A manually removed clip must not block unrelated recordings.
            if not Path(item['file']).exists():
                continue
            raise
        score = min(100,f['score'] + feedback.get(f['kind'],0) + feedback.get(f['anchor'],0))
        if slot and score>=cutoff:
            score = min(100,score+feedback.get(slot+' '+f['kind'],0))
        ranked.append((score,f,item,state))
    best = None
    report = []
    for score,f,item,state in sorted(ranked,key=lambda x:-x[0]):
        path = Path(item['file'])
        if (home/'posts'/(f['digest']+'.json')).exists() or any(duplicate(f,b) for b in past):
            reason = '重复或已锁定'
        elif (require_title or 'checked_title' in item) and item.get('checked_title') != path.stem:
            reason = '标题待复核'
        elif not 30<=f['duration']<=90 or f['lines']<4 or score<cutoff:
            reason = '待复核'
        else:
            reason = '可排期'
            past.append(f)
            if best is None:
                best = state,dict(file=str(path),title=path.stem,desc='',submit=True,
                                  account=cfg['account'],auto=cfg,identity=item['identity'],feature=f)
        report.append(dict(title=f['title'],score=score,reason=reason))
    if not (d/'ranking.json').exists() or read(d/'ranking.json') != report:
        write(d/'ranking.json',report)
    return best


def choose(home,cfg,now):
    opts = settings(home)
    history = list(receipts(home,cfg))
    if opts['immediate']:
        if sum(local(r['submitted']).date()==now.date() for r in history) >= opts['limit']:
            return None
        best = rank(home,cfg,history,opts['threshold'])
        if best:
            slot = folder(home,cfg)/'immediate'/(best[1]['feature']['digest']+'.json')
            if slot.exists():
                raise ValueError('检测到未完成的即时投稿，请先核对投稿结果')
            best[1]['slot'] = str(slot)
        return best
    label = window(now,opts,history)
    if not label:
        return None
    slot = folder(home,cfg)/'slots'/(now.strftime('%Y%m%d-')+label.replace(':','')+'.json')
    if slot.exists():
        return None
    best = rank(home,cfg,history,opts['late_threshold'] if label=='22:30' else opts['threshold'],label)
    if best:
        best[1]['slot'] = str(slot)
    return best


def number(value):
    match = re.fullmatch(r'([0-9]+(?:\.[0-9]+)?)(万|亿|[wW])?%?',str(value).replace(',','').strip())
    if not match:
        return None
    n = float(match[1]) * (10**8 if match[2]=='亿' else 10000 if match[2] else 1)
    return round(n,2) if '%' in str(value) else int(n)


def draft(comment):
    if re.search('哪天|什么时候|几点|直播时间',comment):
        return '具体开播时间以主播主页预告为准哦。'
    if re.search('哪一场|求原|完整版|后续',comment):
        return '你想看这段的前情还是后续？'
    if re.search('哈哈|笑死|搞笑',comment):
        return '你是从哪一句开始笑的？'
    if re.search('错字|听错|字幕',comment):
        return '谢谢提醒，方便说下是哪一秒吗？'
    return '谢谢留言！'


def analyse(path):
    import csv
    with path.open(encoding='utf-8-sig',newline='') as f:
        rows = list(csv.DictReader(f))
    peers = sorted([r for r in rows if r.get('标题') and number(r.get('播放')) is not None],
                   key=lambda r:number(r['播放']),reverse=True)[:10]
    lines = ['同类作品观察（按导入样本播放量排序）']
    for r in peers:
        lines.append(f"{r['标题']} · {genre(r['标题'])} · 播放 {r['播放']} · 看点 {r.get('看点') or '未知'}")
    for label in ('时长秒','看点出现秒','镜头数'):
        vals = [number(r.get(label)) for r in peers]
        vals = [v for v in vals if v is not None]
        if vals:
            lines.append(f'{label}中位数 {statistics.median(vals):g}')
    if peers:
        from collections import Counter
        lines.append('高播放样本常见标题类型 '+Counter(genre(r['标题']) for r in peers).most_common(1)[0][0])
    lines.append('评论回复草稿（仅本地，需人工确认）')
    for r in rows:
        if r.get('评论'):
            lines.extend(['原评论 '+r['评论'],'建议回复 '+draft(r['评论'])])
    return lines


def summarize(d,now,rows,history):
    yesterday = (now.date()-timedelta(days=1)).isoformat()
    previous = d/(yesterday+'.json')
    old = {(r['title'],r['stamp']):r for r in read(previous)} if previous.exists() else {}
    lines = [f'{now:%Y-%m-%d %H:%M} 运营复盘（北京时间）',
             '昨日发布作品截至当前的累计数据，未显示的指标记为未知']
    stats = {}
    baseline = []
    for r in rows:
        if not r.get('stamp') or not r.get('passed'):
            continue
        when = local(r['stamp'])
        title = r['title']
        if when.date().isoformat()==yesterday:
            lines.append(title+'  '+'  '.join(f'{k} {r[k] if r.get(k) is not None else "未知"}' for k in
                                             ['播放','点赞','评论','分享','完播率%']))
        n = r.get('播放')
        if n is None:
            continue
        prior = old.get((title,r['stamp']),{}).get('播放')
        if prior is not None:
            lines.append(f'{title} 自上次日报播放变化 {n-prior:+}')
        if not 1<=(now.date()-when.date()).days<=14 or n<50:
            continue
        score = n
        if r.get('点赞') is not None:
            score += 3*r['点赞']
        if r.get('评论') is not None:
            score += 5*r['评论']
        if r.get('完播率%') is not None:
            score *= 1+min(100,r['完播率%'])/200
        baseline.append(score)
        stats.setdefault(genre(title),[]).append(score)
        stats.setdefault(when.strftime('%H:')+('30' if when.minute>=30 else '00')+' '+genre(title),[]).append(score)
        for entry in history:
            feat = entry.get('feature',{})
            if feat.get('title')==title and abs(entry['submitted']-r['stamp'])<180:
                stats.setdefault(feat['anchor'],[]).append(score)
                break
    if len(lines)==2:
        lines.append('当前可见列表没有可统计的昨日作品或历史增量')
    lines.extend(today_stats(rows,now))
    lines.append(f'本次可见已发布作品 {sum(bool(r.get("passed")) for r in rows)} 条')
    visible = [r for r in rows if r.get('passed') and r.get('播放') is not None]
    if visible:
        top = max(visible,key=lambda r:r['播放'])
        lines.append(f"可见作品播放最高 《{top['title']}》 {top['播放']} 次")
    weights = {}
    if len(baseline)>=6:
        center = statistics.median(baseline)
        for key,values in stats.items():
            if len(values)>=3:
                weights[key] = max(-5,min(5,round(5*(statistics.median(values)/center-1))))
    lines.append('选片加减分 '+(json.dumps(weights,ensure_ascii=False) if weights else '样本不足，保持原分'))
    if (d/'samples.csv').exists():
        lines.extend(analyse(d/'samples.csv'))
    write(d/'feedback.json',weights)
    write(d/'report.json',lines)
    write(d/(now.date().isoformat()+'.json'),rows)
    return lines


async def daily(home,cfg,page,now,force=False):
    from cleanup import cards
    from publisher import check_account
    d = folder(home,cfg)
    if not force and (now.hour<9 or (d/(now.date().isoformat()+'.json')).exists()):
        return
    attempt = d/'attempt.json'
    if not force and attempt.exists() and now.timestamp()-read(attempt)['ts']<1800:
        return
    write(attempt,dict(ts=now.timestamp()))
    if not await check_account(page,cfg['account']):
        raise PermissionError('账号不符或需验证，请检查专用窗口')
    history = list(receipts(home,cfg))
    wanted = {r['feature']['title'] for r in history if r.get('feature')
              and 0<=(now.date()-local(r['submitted']).date()).days<=14}
    entries,_ = await cards(page,wanted)
    if not entries or not any(r['passed'] for r in entries):
        print('日报暂缓，未读到已发布数据',flush=True)
        return
    rows = []
    for r in entries:
        row = dict(title=r['title'],stamp=r['stamp'],passed=r['passed'])
        for name in ['播放','点赞','评论','分享','完播率']:
            row[name+'%' if name=='完播率' else name] = number(r.get('metrics',{}).get(name))
        rows.append(row)
    summarize(d,now,rows,history)
    print('已生成日报，执行 ./studio ops report 查看',flush=True)
    return True


def command(home,action,path=None):
    config = home/'auto.json'
    cfg = read(config) if config.exists() else {}
    if action=='enable':
        if not cfg.get('account'):
            raise ValueError('请先绑定抖音号')
        opts = settings(home)
        if not (home/'schedule.json').exists():
            write(home/'schedule.json',opts)
        write(config,dict(cfg,operations=True))
        return '排期已开启，自动发布状态 '+cfg['mode']
    if action=='disable':
        write(config,dict(cfg,operations=False,mode='off'))
        return '已关闭排期和自动发布'
    if action=='samples':
        if not path:
            raise ValueError('需要 CSV 路径')
        lines = analyse(path)
        if cfg.get('account'):
            d = folder(home,cfg)
            d.mkdir(parents=True,exist_ok=True,mode=0o700)
            if path.resolve()!=(d/'samples.csv').resolve():
                (d/'samples.csv').write_bytes(path.read_bytes())
        return '\n'.join(lines)
    if not cfg.get('account'):
        return '尚未绑定'
    d = folder(home,cfg)
    if action=='today':
        snapshot = d/(local(time.time()).date().isoformat()+'.json')
        if not snapshot.exists():
            return '今日尚无快照'
        return '采集时间 '+str(local(snapshot.stat().st_mtime).strftime('%H:%M'))+'\n'+'\n'.join(today_stats(read(snapshot),local(time.time())))
    if action=='report':
        return '\n'.join(read(d/'report.json')) if (d/'report.json').exists() else '尚未生成日报'
    now = local(time.time())
    opts = settings(home)
    history = list(receipts(home,cfg))
    count = sum(local(r['submitted']).date()==now.date() for r in history)
    lines = ['排期'+('开启' if cfg.get('operations') else '关闭')+'，自动发布 '+cfg['mode'],
             f"今日工作台已提交 {count} 条，每日上限 {opts['limit']} 条",'北京时间 '+' / '.join(opts['slots'])]
    if opts['immediate']:
        lines[-1] = f"下播剪辑完成即发，评分 ≥ {opts['threshold']} 分"
    if action=='queue':
        rank(home,cfg,history,opts['threshold'])
        lines.extend(f"{r['score']} 分  {r['reason']}  {r['title']}" for r in read(d/'ranking.json'))
    return '\n'.join(lines)


def today_stats(rows,now):
    today = [r for r in rows if r.get('stamp') and r.get('passed')
             and local(r['stamp']).date()==now.date()]
    views = [r['播放'] for r in today if r.get('播放') is not None]
    lines = [f'今日可见已发布 {len(today)} 条，读到播放数 {len(views)} 条，'
             + (f'合计 {sum(views)} 次' if views else '播放数未知')]
    for r in today:
        label = local(r['stamp']).strftime('%H:%M')
        title = r['title'].split(' ')[0][:30]
        nums = '  '.join(f"{k} {r[k] if r.get(k) is not None else '未知'}"
                         for k in ('播放','点赞','评论','完播率%'))
        lines.append(f'{label} {title}  {nums}')
    return lines


NOTICE = re.compile(r'限制推荐|减少推荐|不予推荐|不适宜推荐|不推荐给|推荐受限|账号异常|账号处罚|账号封禁|投稿受限|禁止投稿|禁止发布|违规处罚|作品违规|仅自己可见|流量受限|安全验证|身份验证')


async def audit(home,cfg,page):
    from publisher import check_account,MANAGE
    from cleanup import CARD
    if not cfg.get('account') or not await check_account(page,cfg['account']):
        return '账号未匹配或登录失效，未读取数据'
    hints = sorted(set(NOTICE.findall(await page.locator('body').inner_text())))
    await page.goto(MANAGE,wait_until='domcontentloaded',timeout=90000)
    await page.locator(CARD).first.wait_for(state='visible',timeout=30000)
    cards = await page.locator(CARD).evaluate_all("""els=>els.map(e=>{
        const f=n=>e.querySelector('[class*="creator-work-card__'+n+'"]')?.innerText||''
        return {title:f('title'),status:[f('labels'),f('status'),f('publish')].join(' ')}
    })""")
    alerts = [r['title'][:22]+' '+','.join(sorted(set(NOTICE.findall(r['status']))))
              for r in cards if NOTICE.search(r['status'])]
    write(folder(home,cfg)/'notices.json',dict(checked=time.time(),home=hints,visible=len(cards),alerts=alerts))
    return f'首页提示词 {hints}，作品卡片 {len(cards)}，卡片提示 {alerts}'
