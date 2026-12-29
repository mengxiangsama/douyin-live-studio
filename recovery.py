"""Find continuous audio/video in damaged MPEG-TS recordings."""
import json
import subprocess


def continuous_ranges(streams, packets):
    tracks = {}
    for kind in ('audio','video'):
        candidates = [s for s in streams if s.get('codec_type')==kind]
        if len(candidates)!=1:
            return []
        tracks[candidates[0]['index']] = kind
    if not all(s.get('codec_name')=='aac' for s in streams if s.get('codec_type')=='audio'):
        return []
    first, last, gaps = {}, {}, []
    for row in packets:
        idx = row['stream_index']
        if idx not in tracks or row.get('dts_time') in (None,'N/A'):
            continue
        stamp = float(row['dts_time'])
        first.setdefault(idx,stamp)
        prev = last.get(idx)
        if prev is not None:
            delta = stamp-prev
            if delta <= 0 or delta > (.05 if tracks[idx]=='audio' else .35):
                gaps.append((min(prev,stamp),max(prev,stamp)))
        if 'C' in row.get('flags',''):
            gaps.append((stamp,stamp))
        last[idx] = stamp
    if set(first)!=set(tracks):
        return []
    # Leave room on both sides for decoder preroll, never join across a gap.
    left, stop = max(first.values())+2, min(last.values())-2
    spans = []
    for a,b in sorted(gaps)+[(stop+2,stop+2)]:
        right = min(stop,a-2)
        if right-left >= 32:
            spans.append((left,right))
        left = max(left,b+2)
    return sorted(spans,key=lambda s:s[0]-s[1])


def safe_spans(src):
    result = subprocess.run(['ffprobe','-v','error','-show_entries',
        'format=start_time:stream=index,codec_type,codec_name:packet=stream_index,dts_time,flags',
        '-of','json',str(src)],capture_output=True,check=True,timeout=180)
    data = json.loads(result.stdout)
    start = float(data['format']['start_time'])
    return [(round(a-start,3),round(b-start,3)) for a,b in
            continuous_ranges(data['streams'],data['packets']) if a>=start]
