"""Local SenseVoice worker. Invoked in a separate Python environment."""
import json
import re
import sys
import wave
from pathlib import Path
from difflib import SequenceMatcher


def phrases(result, start, end):
    if result.lang not in ('<|zh|>','<|yue|>') or 'BGM' in result.event:
        return []
    rows = []
    words = []
    def flush():
        if words:
            text = ''.join(token for t,token in words).strip()
            if re.search('[一-鿿]',text):
                rows.append(dict(a=max(start,words[0][0]-.08),
                                 b=min(end,words[-1][0]+.45),text=text,
                                 event=result.event,emotion=result.emotion,window=(start,end)))
            words.clear()
    for token,t in zip(result.tokens,result.timestamps):
        t += start
        if re.fullmatch(r'[，。？！、,.?!]+',token):
            flush()
            continue
        if words and (t-words[-1][0]>.48 or len(words)>=14):
            flush()
        words.append((t,token))
    flush()
    return rows


def decode(rec, samples, seconds):
    rows = []
    for a in range(0,len(samples),seconds*16000):
        b = min(len(samples),a+seconds*16000)
        if b-a < 8000:
            break
        stream = rec.create_stream()
        stream.accept_waveform(16000,samples[a:b])
        rec.decode_stream(stream)
        rows.extend(phrases(stream.result,a/16000,b/16000))
    return rows


def compare(short, long):
    # Agreement between two different context windows, not a probability.
    for row in short:
        context = ''.join(item['text'] for item in long
                          if item['a']<row['b']-.1 and item['b']>row['a']+.1
                          and ('window' not in row or item.get('window') != row['window']))
        def normalize(s):
            return re.sub(r'[^一-鿿0-9A-Za-z]', '', s)
        text = normalize(row['text'])
        matches = SequenceMatcher(None,text,normalize(context),autojunk=False)
        n = sum(m.size for m in matches.get_matching_blocks())
        row['confidence'] = round(n/max(1,len(text)),3)
    return short


def consensus(passes):
    candidates = []
    for i,rows in enumerate(passes):
        for r in rows:
            scores = [compare([r],others)[0]['confidence']
                      for j,others in enumerate(passes) if i!=j]
            r['confidence'] = max(scores,default=0)
            # Very short fragments often match part of an unrelated longer line.
            if len(r['text'])==2 and (any(
                    q['text']!=r['text'] and abs(q['a']-r['a'])<.25
                    for j,other in enumerate(passes) if i!=j for q in other)
                    or not any(
                    q['text']==r['text'] and abs(q['a']-r['a'])<.35
                    for j,other in enumerate(passes) if i!=j for q in other)):
                r['confidence'] = min(.5,r['confidence'])
            if len(r['text'])>=2:
                candidates.append(r)
    kept = []
    for r in sorted(candidates,key=lambda r:(r['confidence'],len(r['text'])),reverse=True):
        if any(min(r['b'],k['b'])-max(r['a'],k['a'])>.20 for k in kept):
            continue
        kept.append(r)
    kept.sort(key=lambda r:r['a'])
    for x,y in zip(kept,kept[1:]):
        x['b'] = min(x['b'],y['a'])
    return kept


def main(folder, audio):
    import numpy as np
    import sherpa_onnx
    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(folder/'model.int8.onnx'),tokens=str(folder/'tokens.txt'),
        language='auto',use_itn=True,num_threads=3)
    with wave.open(audio) as f:
        if (f.getsampwidth(),f.getnchannels(),f.getframerate()) != (2,1,16000):
            raise ValueError('需要 16kHz 单声道 PCM16')
        samples = np.frombuffer(f.readframes(f.getnframes()),dtype='<i2').astype('float32')/32768
    print(json.dumps(consensus([decode(rec,samples,n) for n in (10,8,6)]),ensure_ascii=False))


if __name__ == '__main__':
    main(Path(sys.argv[1]),sys.argv[2])
