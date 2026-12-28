"""Dialogue selection and conservative title generation."""
import json
import collections
import wave
from array import array
from bisect import bisect_left
import os
import re
import shutil
import statistics
import subprocess
from pathlib import Path

from common import HOME, ROOT, read

LAUGH = re.compile(r'哈{2,}|笑死|笑声|笑場|笑场|憋不住|笑了|嘿嘿|哈哈')
REACTION = re.compile(r'哇|哎呀|真的假的|咋|居然|怎么可能|没想到|结果|竟然|不是吧|我的天|太.{1,4}了|[!！]')
HOOK = re.compile(r'[?？]|为啥|怎么|咋|谁|什么|凭啥|能不能|到底|哪|猜|吗')
TURN = re.compile(r'但是|结果|其实|没想到|原来|居然|竟然|反而|可是|哪知道|然而|最后|谁知道')


def transcribe(src, folder, tool):
    wav = folder/'speech.wav'
    tool('audio',src,'--mono','--sample-rate',16000,'-o',wav,writing=True)
    with wave.open(str(wav)) as sample:
        length = sample.getnframes()/sample.getframerate()
    sense = HOME/'sense'
    if (sense/'ready').exists() and 'STUDIO_MODEL' not in os.environ:
        result = subprocess.run([sense/'env/bin/python',ROOT/'sense.py',sense,wav],
                                capture_output=True,text=True,timeout=7200,check=True)
        return json.loads(result.stdout),length
    model = Path(os.environ.get('STUDIO_MODEL', HOME/'ggml-base.bin')).expanduser()
    if not model.exists() and 'STUDIO_MODEL' not in os.environ:
        model = ROOT.parent/'work/ggml-base-q5_1-complete.bin'
    if not model.is_file() or not shutil.which('whisper-cli'):
        raise RuntimeError('需要本地 whisper-cli 和 STUDIO_MODEL')
    subprocess.run(['whisper-cli','-ng','-l','zh','-m',model,'-f',wav,'-ojf','-of',
                    folder/'asr','--prompt','以下是普通话直播对话，简体中文字幕。','-mc','64','-ml','42','-bs','3','-bo','3','-t','4'],
                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=7200)
    rows = []
    for part in read(folder/'asr.json')['transcription']:
        text = part['text'].strip()
        tokens = [t['p'] for t in part['tokens'] if not t['text'].startswith('[_')]
        if (text and tokens and not re.search(r'字幕组|字幕由|感谢观看|请不吝点赞|订阅频道|以下是普通话|简体中文字幕|(.{2,6})\1{3,}', text)
                and 0 < part['offsets']['to'] - part['offsets']['from'] <= 8500):
            rows.append(dict(a=part['offsets']['from']/1000,b=part['offsets']['to']/1000,
                             text=text,confidence=round(statistics.mean(tokens),3)))
    return rows,length


def acoustic_peaks(wav):
    # Read the same decoded clock as ASR. Peaks alone cannot identify laughter.
    peaks = []
    with wave.open(str(wav)) as f:
        if (f.getsampwidth(),f.getnchannels(),f.getframerate()) != (2,1,16000):
            raise ValueError('转写需要单声道 PCM16')
        while True:
            t = f.tell()/16000
            samples = array('h',f.readframes(1600))[::8]
            if not samples:
                break
            rms = (sum(x*x for x in samples)/len(samples))**.5/32768
            peaks.append(dict(time=t,rms=rms))
    return peaks


def choose(rows, peaks, windows):
    candidates = []
    for left,right,offset in windows:
        # Guard both sides of each dropout and discard straddling speech.
        a = left + (.15 if left else 0)
        b = right - (.15 if right != windows[-1][1] else 0)
        if b-a < 30:
            continue
        local = [dict(r,a=r['a']-a,b=min(b,r['b'])-a) for r in rows
                 if a<=r['a']<b and r['b']<=b+.001]
        levels = [dict(time=p['time']-a,rms=p['rms']) for p in peaks if a<=p['time']<b]
        plan = select(local,levels,b-a,scored=True)
        if plan:
            score,start,end,hook = plan
            shift = a+offset
            kept = [dict(r,a=r['a']+shift,b=r['b']+shift) for r in local
                    if start<=r['a'] and r['b']<=end+.001]
            candidates.append((score,round(start+shift,3),round(end+shift,3),hook,kept))
    if candidates:
        return max(candidates,key=lambda item:item[0])[1:]


def select(rows,peaks,duration,scored=False):
    if duration<30 or not peaks:
        return None
    counts = collections.Counter(r['text'] for r in rows)
    usable = [r for r in rows if r['confidence']>=.60 and counts[r['text']]<=3
              and re.search('[一-鿿]',r['text']) and len(r['text'])<=32]
    top = max(p['rms'] for p in peaks)
    if top<.008:
        return None
    times = [p["time"] for p in peaks]
    best = None
    # Locate the reaction, then expand back to a question and forward to the answer.
    for row in usable:
        t = row['a']
        text = row['text']
        laugh = bool(LAUGH.search(text)) or 'Laughter' in row.get('event','')
        emotional = row.get('emotion') in ('<|HAPPY|>','<|ANGRY|>','<|SURPRISED|>')
        if not (laugh or REACTION.search(text) or TURN.search(text)):
            continue
        near = peaks[bisect_left(times,t-.4):bisect_left(times,row['b']+1.5)]
        energy = max((p['rms'] for p in near),default=0)/top
        bursts = sum(x['rms']>max(.15*top,1.6*y['rms']) for y,x in zip(near,near[1:]))
        context = [u for u in usable if t-45<=u['a']<=t+12]
        hooks = [u for u in context if u['a']<t and HOOK.search(u['text'])]
        if len(context)<5 or not (hooks or laugh or TURN.search(text) or (emotional and REACTION.search(text))):
            continue
        hook = min(hooks or context,key=lambda u:abs(t-u['a']-22))
        start = max(0, min(hook['a']-.18,duration-30.3))
        end = min(duration, max(start+30.3, max(u['b'] for u in context)+.6))
        # Finish the current sentence, leaving room for a genuine reaction.
        for line in usable:
            if line['a'] < end < line['b']:
                end = min(duration,line['b']+.25)
                break
        if end-start>89.8 or end-start<30:
            continue
        visible = [u for u in context if start<=u['a'] and u['b']<=end and u['confidence']>=.73]
        if len({u['text'] for u in visible})<4 or not any(u['a']<t for u in visible):
            continue
        score = min(1,bursts/3) + min(len(visible),10)*.12 - max(0,end-start-45)*.035
        score += energy*3 + 3*laugh + int(emotional) + 2*bool(hooks) + 2*bool(TURN.search(text))
        if score<3:
            continue
        if not best or score>best[0]:
            best = (score,start,end,hook)
    if best:
        if scored:
            return best
        _,start,end,hook = best
        return round(start,3),round(end,3),hook


def clean(text):
    return re.sub(r'[\\{}\r\n]', '', text).strip()


# Editorial copy only. ASR text can trigger a title, never supply a name or fragment.
SUBJECTS = (
    ('灵敏度', '灵敏度'), ('火锅|辣锅|海底捞', '火锅'), ('猪脑', '猪脑'),
    ('组合', '组合名'), ('跳舞', '跳舞'), ('唱歌', '唱歌'), ('偷看', '偷看'),
    ('打赌|赌注', '打赌'), ('惩罚', '惩罚'), ('零分', '零分'), ('打分|评分', '打分'),
    ('提问|问问题|几个问题|个问题', '提问'), ('比赛|还比吗', '比赛'), ('队友', '队友'),
    ('狙击|打狙', '打狙'), ('单挑', '单挑'), ('排位', '排位'), ('走位', '走位'),
    ('枪法', '枪法'), ('爆头', '爆头'), ('复活', '复活'), ('连麦', '连麦'),
    ('礼物', '礼物'), ('外卖', '外卖'), ('吃饭', '吃饭'), ('奶茶', '奶茶'),
    ('手机', '手机'), ('耳机', '耳机'), ('鼠标', '鼠标'), ('键盘', '键盘'),
    ('工资', '工资'), ('房租', '房租'), ('相亲', '相亲'), ('结婚', '结婚'),
    ('表白', '表白'), ('前任', '前任'), ('道歉', '道歉'), ('请客', '请客'),
    ('粉丝', '粉丝'), ('弹幕', '弹幕'), ('直播间', '直播间'),
)


def title_options(rows):
    strong = [r for r in rows if r['confidence'] >= .88]
    lines = [r['text'] for r in strong]
    text = ' '.join(lines)
    subjects = []
    for line in lines:
        for pattern,word in SUBJECTS:
            if word not in subjects and re.search(pattern,line):
                subjects.append(word)
    if '灵敏度' in text and '忘了' in text and '辣锅' in text:
        yield '忘了调灵敏度，锅底倒是选好了'
    if '组合' in text and '零分' in text:
        yield '组合名刚想好，怎么就零分了？'
    if '还比吗' in text and '零分' in text:
        yield '接着比，还是直接零分？'
    if '跳舞' in text and '偷看' in text:
        yield '说好跳舞，谁在偷看？'
    if len(subjects)>1:
        yield f'怎么从{subjects[0]}聊到{subjects[-1]}了？'
    laugh = any(LAUGH.search(r['text']) or 'Laughter' in r.get('event','') for r in strong)
    question = any(HOOK.search(line) for line in lines)
    if subjects:
        word = subjects[0]
        if laugh:
            yield f'聊到{word}，怎么就笑了？'
        if question:
            yield f'说起{word}，这题你怎么答？'
        yield f'聊到{word}，你怎么看？'
    if question and laugh:
        yield '这问题一出，谁能忍住不笑？'
        yield '好好答题，怎么还笑场了？'
    if laugh:
        yield '哪句话让你没忍住笑了？'
    if '真的假的' in text:
        yield '这话到底是真是假？'
    if '我赢了' in text:
        yield '这一轮到底算谁赢？'


def title_for(rows,hook,folder=None):
    for title in title_options(rows):
        if len(title)>16:
            continue
        if folder is None or not any((folder/(title+ext)).exists() for ext in ('.mp4','.png','.ass','.json')):
            return title
    return None


def ass_text(title,rows,start,end,landscape=True):
    def clock(seconds):
        cs = round(seconds*100)
        return f'0:{cs//6000:02}:{cs//100%60:02}.{cs%100:02}'
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Main,Hiragino Sans GB,62,&H00FFFFFF,&H00FFFFFF,&H00191210,&H70000000,-1,0,0,0,100,100,1,0,1,4,2,5,0,0,0,1
[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    def line(a,b,text,y,size,color):
        return (f'Dialogue: 0,{clock(a)},{clock(b)},Main,,0,0,0,,'
                +r'{\pos(510,%d)\fs%d\c&H%s&}'%(y,size,color)+text+'\n')
    body = line(0,end-start,clean(title),405 if landscape else 220,
                min(82,885//max(len(title),1)),'60E6FF')
    counts = collections.Counter(row['text'] for row in rows)
    for r in rows:
        if counts[r['text']] > 3:
            continue
        text = clean(r['text'])
        a,b = max(0,r['a']-start),min(end-start,r['b']-start)
        if b-a<.18 or not text or r['confidence']<.73 or len(text)>32:
            continue
        if len(text)>15:
            mid=len(text)//2
            text=text[:mid]+r'\N'+text[mid:]
        body+=line(a,b,text,1460,58,'60E6FF' if REACTION.search(text) else 'FFFFFF')
    return header+body
