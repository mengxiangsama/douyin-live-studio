"""Map decoded WAV time to continuous intervals of an AAC recording."""
import struct


def boxes(f, bounds, kind):
    pos, end = bounds
    while pos < end:
        f.seek(pos)
        size, tag = struct.unpack('>I4s', f.read(8))
        if size == 1:
            size, = struct.unpack('>Q', f.read(8))
        elif size == 0:
            size = end-pos
        if not f.tell() <= pos+size <= end:
            raise ValueError('MP4 box')
        if tag == kind:
            yield f.tell(), pos+size
        pos += size


def packet_table(src):
    with src.open('rb') as f:
        def box(parent, kind):
            return next(boxes(f, parent, kind))

        def read(parent, offset, n):
            if offset+n > parent[1]-parent[0]:
                raise ValueError('MP4 truncated')
            f.seek(parent[0]+offset)
            return f.read(n)

        movie = box((0,src.stat().st_size), b'moov')
        for track in boxes(f,movie,b'trak'):
            media = box(track,b'mdia')
            if read(box(media,b'hdlr'),8,4) != b'soun':
                continue
            if list(boxes(f,track,b'edts')):
                # Allow a single unit-rate priming edit only.
                edits = box(box(track,b'edts'),b'elst')
                ver = read(edits,0,1)[0]
                if read(edits,4,4) != b'\0\0\0\1' or ver not in (0,1):
                    raise ValueError('edit list')
                offset = 16 if ver else 12
                delay, rate = struct.unpack('>qI' if ver else '>iI',
                                             read(edits,offset,offset-4))
                if not 0 <= delay <= 2048 or rate != 65536:
                    raise ValueError('edit offset')
            header = box(media,b'mdhd')
            scale = int.from_bytes(read(header,20 if read(header,0,1)[0] else 12,4),'big')
            table = box(box(box(media,b'minf'),b'stbl'),b'stts')
            count = int.from_bytes(read(table,4,4),'big')
            if not 0 < count <= 500000:
                raise ValueError('sample count')
            return scale, list(struct.iter_unpack('>II',read(table,8,count*8)))
    raise ValueError('no audio')


def intervals(entries, scale, decoded, duration):
    # A long AAC packet includes missing wall time AFTER its 1024 samples.
    if scale <= 0:
        return []
    start = cursor = missing = jitter = 0
    windows = []
    for i, (count, delta) in enumerate(entries):
        if count <= 0:
            return []
        cursor += count * 1024
        if abs(delta-1024)<=64 or (i==len(entries)-1 and count==1 and 0<delta<1024):
            jitter += count*(delta-1024)
            if abs(jitter)>scale*.045:
                return []
            continue
        if count != 1 or delta < 1024 + scale*.12:
            return []
        windows.append((start/scale,cursor/scale,missing/scale))
        missing += delta - 1024
        start = cursor
    if abs(decoded-cursor/scale)>.08 or abs(duration-(cursor+missing)/scale)>.18:
        return []
    windows.append((start/scale,min(decoded,duration-missing/scale),missing/scale))
    return windows


def timeline(src, probe, length):
    duration = probe['duration']
    audio = probe['audio']
    if abs((audio.get('start_time') or 0)-(probe.get('start_time') or 0))>.08:
        return []
    if abs(length-duration)<=.12:
        return [(0,min(length,duration),0)]
    if audio.get('codec')!='aac' or probe.get('stream_counts',{}).get('audio')!=1:
        return []
    try:
        scale, entries = packet_table(src)
        if scale == audio.get('sample_rate'):
            return intervals(entries,scale,length,duration)
    except (ValueError, StopIteration, struct.error):
        pass
    return []
