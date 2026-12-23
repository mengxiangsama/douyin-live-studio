"""Conservative dialogue selection. All generated clips require human review."""
import collections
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
    model = Path(os.environ.get('STUDIO_MODEL',HOME/'ggml-base.bin')).expanduser()
    if not model.exists() and 'STUDIO_MODEL' not in os.environ:
        model = ROOT.parent/'work/ggml-base-q5_1-complete.bin'
    if not model.is_file() or not shutil.which('whisper-cli'):
        raise RuntimeError('需要本地 whisper-cli 和 STUDIO_MODEL')
    wav = folder/'speech.wav'
    tool('audio',src,'--mono','--sample-rate',16000,'-o',wav,writing=True)
    subprocess.run(['whisper-cli','-ng','-l','zh','-m',model,'-f',wav,'-ojf','-of',
                    folder/'asr','-ml','42','-bs','3','-bo','3','-t','4'],
                   stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=7200)
    import wave
    with wave.open(str(wav)) as sample:
        length = sample.getnframes()/sample.getframerate()
    rows = []
    for part in read(folder/'asr.json')['transcription']:
        text = part['text'].strip()
        tokens = [t['p'] for t in part['tokens'] if not t['text'].startswith('[_')]
        if text and tokens:
            rows.append(dict(a=part['offsets']['from']/1000,b=part['offsets']['to']/1000,
                             text=text,confidence=round(statistics.mean(tokens),3)))
    return rows,length


def select(rows,peaks,duration):
    if duration<30 or not peaks:
        return None
    counts = collections.Counter(r['text'] for r in rows)
    usable = [r for r in rows if r['confidence']>=.48 and counts[r['text']]<=4]
    top = max(p['rms'] for p in peaks)
    if top<.008:
        return None
    best = None
    # Locate the reaction, then expand back to a question and forward to the answer.
    for row in usable:
        t = row['a']
        text = row['text']
        if not (LAUGH.search(text) or REACTION.search(text) or TURN.search(text)):
            continue
        energy = max((p['rms'] for p in peaks if abs(p['time']-t)<4),default=0)/top
        context = [u for u in usable if t-45<=u['a']<=t+12]
        hooks = [u for u in context if u['a']<t and HOOK.search(u['text'])]
        if len(context)<5 or not (hooks or LAUGH.search(text) or TURN.search(text)):
            continue
        hook = min(hooks or context,key=lambda u:abs(t-u['a']-22))
        start = max(0, min(hook['a']-.18,duration-30.3))
        end = min(duration, max(start+30.3, max(u['b'] for u in context)+.6))
        if end-start>89.8 or end-start<30:
            continue
        score = energy*3 + 3*bool(LAUGH.search(text)) + 2*bool(hooks) + 2*bool(TURN.search(text))
        if score<3:
            continue
        if not best or score>best[0]:
            best = (score,start,end,hook)
    if best:
        _,start,end,hook = best
        return round(start,3),round(end,3),hook


def clean(text):
    return re.sub(r'[\\{}\r\n]', '', text).strip()


def title_for(rows,hook):
    for row in [hook]+sorted(rows,key=lambda r:r['confidence'],reverse=True):
        text = re.sub(r'[/:"*?<>|\[\]()]','',clean(row['text'])).strip(' .，。')
        if 4<=len(text)<=16 and row['confidence']>=.78 and not LAUGH.fullmatch(text):
            return text
    return '直播现场的意外反应'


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
