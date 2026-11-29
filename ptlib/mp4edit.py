"""Pure-Python MP4 audio remux: defragment, add chapters, make .m4b.

iOS has no ffmpeg, but two jobs ffmpeg normally does here are just box
shuffling, no re-encoding:

1. Defragment. YouTube serves audio as fragmented "DASH" MP4 (moov with empty
   sample tables, then moof+mdat pairs). It plays, but some apps (Apple
   Books, Music import, some car stereos) dislike it; yt-dlp's "m4a fixup"
   is an ffmpeg remux to a plain MP4. remux() does the same: it collects
   every sample from the fragments (or from an ordinary sample table),
   writes them into one mdat and builds normal stts/stsz/stsc/stco tables.

2. Chapters. Two kinds, as ffmpeg writes them for .m4b:
   - a QuickTime chapter track: a disabled 'text' track whose samples are the
     chapter titles, referenced from the audio track by tref/chap. Apple
     Books, BookPlayer and anything built on AVFoundation read these.
   - a Nero 'chpl' box in moov/udta, read by VLC, foobar2000 and others.

Only single-audio-track files are handled (that's what audio downloads
are); anything with video raises Unsupported and the caller keeps the
original. Sample data is copied in large contiguous runs, so a multi-hour
audiobook needs little memory. Tags are written afterwards by mutagen,
which keeps all stco offsets right when it grows the moov.
"""
import os
import struct

CONTAINERS = {b'moov', b'trak', b'mdia', b'minf', b'stbl', b'edts', b'dinf', b'mvex',
              b'moof', b'traf', b'udta', b'tref'}
SAMPLES_PER_CHUNK = 64
COPY_BLOCK = 1 << 20


class Unsupported(Exception):
    pass


# ---- box tree ----
class Box(object):
    __slots__ = ('type', 'data', 'children')

    def __init__(self, type, data=b'', children=None):
        self.type = type
        self.data = data
        self.children = children

    def find(self, *path):
        node = self
        for t in path:
            node = next((c for c in node.children or [] if c.type == t), None)
            if node is None:
                return None
        return node

    def findall(self, t):
        return [c for c in self.children or [] if c.type == t]

    def remove(self, t):
        self.children = [c for c in self.children if c.type != t]

    def serialize(self):
        body = b''.join(c.serialize() for c in self.children) if self.children is not None else self.data
        n = len(body) + 8
        if n > 0xFFFFFFFF:
            return struct.pack('>I4sQ', 1, self.type, n + 8) + body
        return struct.pack('>I4s', n, self.type) + body


def _parse(buf, start, end):
    out = []
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack_from('>I4s', buf, pos)
        hdr = 8
        if size == 1:
            size = struct.unpack_from('>Q', buf, pos + 8)[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or pos + size > end:
            raise Unsupported('corrupt box %r at %d' % (typ, pos))
        if typ in CONTAINERS:
            out.append(Box(typ, children=_parse(buf, pos + hdr, pos + size)))
        else:
            out.append(Box(typ, bytes(buf[pos + hdr:pos + size])))
        pos += size
    return out


def scan(f):
    """Top level: [(type, offset, header_size, size, Box or None)]. moov/moof/ftyp parsed."""
    f.seek(0, 2)
    end = f.tell()
    pos = 0
    out = []
    while pos + 8 <= end:
        f.seek(pos)
        h = f.read(16)
        size, typ = struct.unpack_from('>I4s', h)
        hdr = 8
        if size == 1:
            size = struct.unpack_from('>Q', h, 8)[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            raise Unsupported('corrupt top-level box at %d' % pos)
        box = None
        if typ in (b'moov', b'moof', b'ftyp'):
            f.seek(pos + hdr)
            body = f.read(size - hdr)
            box = Box(typ, children=_parse(body, 0, len(body))) if typ in CONTAINERS else Box(typ, body)
        out.append((typ, pos, hdr, size, box))
        pos += size
    return out


# ---- field helpers ----
def _full(data):
    return data[0], int.from_bytes(data[1:4], 'big')


def _hdlr_type(trak):
    h = trak.find(b'mdia', b'hdlr')
    return h.data[8:12] if h is not None else None


def _timescale_duration(data):
    """(version, timescale, duration, offset_of_timescale) for mvhd/mdhd payloads."""
    v = data[0]
    if v == 1:
        ts, dur = struct.unpack_from('>IQ', data, 20)
        return v, ts, dur, 20
    ts, dur = struct.unpack_from('>II', data, 12)
    return v, ts, dur, 12


def _set_duration(data, dur):
    """Rewrite the duration in an mvhd/mdhd payload, upgrading to version 1 if needed."""
    v, ts, _, off = _timescale_duration(data)
    if v == 0 and dur > 0xFFFFFFFF:
        c, m = struct.unpack_from('>II', data, 4)
        data = bytes([1]) + data[1:4] + struct.pack('>QQIQ', c, m, ts, dur) + data[20:]
        return data
    if v == 1:
        return data[:off + 4] + struct.pack('>Q', dur) + data[off + 12:]
    return data[:off + 4] + struct.pack('>I', dur) + data[off + 8:]


def _set_tkhd_duration(data, dur):
    v = data[0]
    if v == 1:
        return data[:28] + struct.pack('>Q', dur) + data[36:]
    if dur > 0xFFFFFFFF:
        c, m, tid, r = struct.unpack_from('>IIII', data, 4)
        return bytes([1]) + data[1:4] + struct.pack('>QQIIQ', c, m, tid, r, dur) + data[24:]
    return data[:20] + struct.pack('>I', dur) + data[24:]


def _track_id(trak):
    d = trak.find(b'tkhd').data
    return struct.unpack_from('>I', d, 20 if d[0] == 1 else 12)[0]


# ---- sample collection ----
def _samples_from_stbl(stbl):
    """[(offset, size, duration)] from an ordinary (non-fragmented) sample table."""
    stsz = stbl.find(b'stsz')
    if stsz is None:
        raise Unsupported('no stsz (stz2 not supported)')
    fixed, count = struct.unpack_from('>II', stsz.data, 4)
    sizes = [fixed] * count if fixed else list(struct.unpack_from('>%dI' % count, stsz.data, 12))
    if not count:
        return []
    co = stbl.find(b'stco') or stbl.find(b'co64')
    n = struct.unpack_from('>I', co.data, 4)[0]
    chunks = struct.unpack_from('>%d%s' % (n, 'I' if co.type == b'stco' else 'Q'), co.data, 8)
    stsc = stbl.find(b'stsc').data
    m = struct.unpack_from('>I', stsc, 4)[0]
    runs = [struct.unpack_from('>III', stsc, 8 + 12 * i) for i in range(m)]
    stts = stbl.find(b'stts').data
    k = struct.unpack_from('>I', stts, 4)[0]
    durs = []
    for i in range(k):
        c, d = struct.unpack_from('>II', stts, 8 + 8 * i)
        durs.extend([d] * c)
    out = []
    si = 0
    for ri, (first, per, _) in enumerate(runs):
        last = runs[ri + 1][0] - 1 if ri + 1 < len(runs) else len(chunks)
        for ch in range(first, last + 1):
            off = chunks[ch - 1]
            for _ in range(per):
                if si >= count:
                    break
                out.append((off, sizes[si], durs[si] if si < len(durs) else (durs[-1] if durs else 0)))
                off += sizes[si]
                si += 1
    return out


def _samples_from_fragments(top, trex_defaults, track_id):
    out = []
    for typ, pos, hdr, size, box in top:
        if typ != b'moof':
            continue
        for traf in box.findall(b'traf'):
            tfhd = traf.find(b'tfhd').data
            _, fl = _full(tfhd)
            tid = struct.unpack_from('>I', tfhd, 4)[0]
            if tid != track_id:
                continue
            p = 8
            base = pos
            d_dur, d_size = trex_defaults.get('dur', 0), trex_defaults.get('size', 0)
            if fl & 0x1:
                base = struct.unpack_from('>Q', tfhd, p)[0]
                p += 8
            if fl & 0x2:
                p += 4
            if fl & 0x8:
                d_dur = struct.unpack_from('>I', tfhd, p)[0]
                p += 4
            if fl & 0x10:
                d_size = struct.unpack_from('>I', tfhd, p)[0]
                p += 4
            ptr = None
            for trun in traf.findall(b'trun'):
                d = trun.data
                _, tf = _full(d)
                n = struct.unpack_from('>I', d, 4)[0]
                q = 8
                if tf & 0x1:
                    ptr = base + struct.unpack_from('>i', d, q)[0]
                    q += 4
                elif ptr is None:
                    ptr = base
                if tf & 0x4:
                    q += 4
                for _ in range(n):
                    dur, sz = d_dur, d_size
                    if tf & 0x100:
                        dur = struct.unpack_from('>I', d, q)[0]
                        q += 4
                    if tf & 0x200:
                        sz = struct.unpack_from('>I', d, q)[0]
                        q += 4
                    if tf & 0x400:
                        q += 4
                    if tf & 0x800:
                        q += 4
                    out.append((ptr, sz, dur))
                    ptr += sz
    return out


def read_samples(path):
    """(top, moov, audio trak, samples, media timescale). Raises Unsupported."""
    with open(path, 'rb') as f:
        top = scan(f)
    moov = next((b for t, _, _, _, b in top if t == b'moov'), None)
    if moov is None:
        raise Unsupported('no moov box')
    traks = moov.findall(b'trak')
    if any(_hdlr_type(t) == b'vide' for t in traks):
        raise Unsupported('file has video; only audio files are remuxed')
    sound = [t for t in traks if _hdlr_type(t) == b'soun']
    if len(sound) != 1:
        raise Unsupported('expected one audio track, found %d' % len(sound))
    trak = sound[0]
    tid = _track_id(trak)
    _, ts, _, _ = _timescale_duration(trak.find(b'mdia', b'mdhd').data)
    if any(t == b'moof' for t, _, _, _, _ in top):
        defaults = {}
        for trex in (moov.find(b'mvex').findall(b'trex') if moov.find(b'mvex') is not None else []):
            if struct.unpack_from('>I', trex.data, 4)[0] == tid:
                _, dd, ds, _ = struct.unpack_from('>IIII', trex.data, 8)
                defaults = {'dur': dd, 'size': ds}
        samples = _samples_from_fragments(top, defaults, tid)
    else:
        samples = _samples_from_stbl(trak.find(b'mdia', b'minf', b'stbl'))
    if not samples:
        raise Unsupported('no audio samples found')
    return top, moov, trak, samples, ts


def is_fragmented(path):
    with open(path, 'rb') as f:
        return any(t == b'moof' for t, _, _, _, _ in scan(f))


# ---- builders ----
def _stts(durs):
    runs = []
    for d in durs:
        if runs and runs[-1][1] == d:
            runs[-1][0] += 1
        else:
            runs.append([1, d])
    return Box(b'stts', struct.pack('>II', 0, len(runs)) + b''.join(struct.pack('>II', c, d) for c, d in runs))


def _stsz(sizes):
    return Box(b'stsz', struct.pack('>III', 0, 0, len(sizes)) + struct.pack('>%dI' % len(sizes), *sizes))


def _stsc(n_samples, per):
    full, rem = divmod(n_samples, per)
    entries = []
    if full:
        entries.append((1, per, 1))
    if rem:
        entries.append((full + 1, rem, 1))
    return Box(b'stsc', struct.pack('>II', 0, len(entries)) + b''.join(struct.pack('>III', *e) for e in entries))


def _co(offsets, wide):
    if wide:
        return Box(b'co64', struct.pack('>II', 0, len(offsets)) + struct.pack('>%dQ' % len(offsets), *offsets))
    return Box(b'stco', struct.pack('>II', 0, len(offsets)) + struct.pack('>%dI' % len(offsets), *offsets))


def _chunk_offsets(sizes, per, start):
    offs, pos = [], start
    for i in range(0, len(sizes), per):
        offs.append(pos)
        pos += sum(sizes[i:i + per])
    return offs


def _ftyp(brand):
    return Box(b'ftyp', brand + struct.pack('>I', 0) + b''.join(
        dict.fromkeys([brand, b'M4A ', b'mp42', b'isom'])))


def normalise_chapters(chapters, total_seconds):
    """[(start_ms, title)] sorted, starting at 0, inside the audio."""
    out = []
    for c in chapters or []:
        try:
            s = float(c.get('start_time') or 0)
        except (TypeError, ValueError):
            continue
        title = (c.get('title') or '').strip() or 'Chapter %d' % (len(out) + 1)
        if 0 <= s < total_seconds:
            out.append((int(round(s * 1000)), title))
    out.sort()
    dedup = []
    for s, t in out:
        if dedup and s <= dedup[-1][0]:
            continue
        dedup.append((s, t))
    if dedup and dedup[0][0] > 0:
        dedup.insert(0, (0, 'Start'))
    return dedup


def _chapter_samples(chs):
    out = []
    for _, title in chs:
        t = title.encode('utf-8')[:1024]
        out.append(struct.pack('>H', len(t)) + t + struct.pack('>I4sI', 12, b'encd', 0x100))
    return out


_TEXT_ENTRY = bytes([
    0, 0, 0, 1, 0, 0, 0, 0, 0, 0,  # displayFlags, justification, background colour
    0, 0, 0, 0, 0, 0, 0, 0,        # default text box
    0, 0, 0, 0, 0, 1, 0, 0,        # style record: chars, font id, flags, size
    0, 0, 0, 0,                    # foreground colour
    0, 0, 0, 0x0D]) + b'ftab' + bytes([0, 1, 0, 1, 0])


def _chapter_trak(track_id, movie_dur, total_ms, chs, sample_offsets):
    durs = [(chs[i + 1][0] if i + 1 < len(chs) else total_ms) - chs[i][0] for i in range(len(chs))]
    sizes = [len(s) for s in _chapter_samples(chs)]
    ident = struct.pack('>9I', 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
    tkhd = Box(b'tkhd', struct.pack('>B3sIIIII', 0, (2).to_bytes(3, 'big'), 0, 0, track_id, 0, movie_dur)
               + struct.pack('>IIhhhH', 0, 0, 0, 0, 0, 0) + ident + struct.pack('>II', 0, 0))
    mdhd = Box(b'mdhd', struct.pack('>IIIIIHH', 0, 0, 0, 1000, total_ms, 0x55C4, 0))
    hdlr = Box(b'hdlr', struct.pack('>II4sIII', 0, 0, b'text', 0, 0, 0) + b'Chapters\x00')
    gmin = Box(b'gmin', struct.pack('>IHHHHhH', 0, 0x40, 0x8000, 0x8000, 0x8000, 0, 0))
    text = Box(b'text', struct.pack('>H8IH', 1, 0, 0, 0, 1, 0, 0, 0, 0x4000, 0))
    gmhd = Box(b'gmhd', children=[gmin, text])
    dinf = Box(b'dinf', children=[Box(b'dref', struct.pack('>II', 0, 1) + struct.pack('>I4sI', 12, b'url ', 1))])
    entry = struct.pack('>I4s6xH', 16 + len(_TEXT_ENTRY), b'text', 1) + _TEXT_ENTRY
    stsd = Box(b'stsd', struct.pack('>II', 0, 1) + entry)
    stbl = Box(b'stbl', children=[stsd, _stts(durs), _stsc(len(sizes), 1), _stsz(sizes),
                                  _co(sample_offsets, sample_offsets and max(sample_offsets) > 0xFFFFFFFF)])
    minf = Box(b'minf', children=[gmhd, dinf, stbl])
    return Box(b'trak', children=[tkhd, Box(b'mdia', children=[mdhd, hdlr, minf])])


def _chpl(chs):
    chs = chs[:255]
    body = struct.pack('>IIB', 0x01000000, 0, len(chs))
    for s, title in chs:
        t = title.encode('utf-8')[:255]
        body += struct.pack('>QB', s * 10000, len(t)) + t
    return Box(b'chpl', body)


# ---- main entry ----
def remux(src, dst, chapters=None, audiobook=False):
    """Write src (fragmented or not) to dst as a plain MP4/M4A, optionally with chapters
    and the M4B brand. Returns {'samples', 'seconds', 'chapters', 'was_fragmented'}."""
    top, moov, trak, samples, ts = read_samples(src)
    was_frag = any(t == b'moof' for t, _, _, _, _ in top)
    sizes = [s for _, s, _ in samples]
    durs = [d for _, _, d in samples]
    media_dur = sum(durs)
    seconds = media_dur / float(ts)
    chs = normalise_chapters(chapters, seconds) if chapters else []
    ch_samples = _chapter_samples(chs) if chs else []
    ch_sizes = [len(s) for s in ch_samples]
    total_ms = int(round(seconds * 1000))

    mvhd = moov.find(b'mvhd')
    _, movie_ts, _, _ = _timescale_duration(mvhd.data)
    movie_dur = int(round(seconds * movie_ts))
    audio_id = _track_id(trak)
    next_id = struct.unpack_from('>I', mvhd.data, len(mvhd.data) - 4)[0]
    chap_id = max(next_id, audio_id + 1)

    # audio track: fresh sample table, no edit list / old chapter reference
    trak.remove(b'edts')
    trak.remove(b'tref')
    trak.find(b'tkhd').data = _set_tkhd_duration(trak.find(b'tkhd').data, movie_dur)
    mdhd = trak.find(b'mdia', b'mdhd')
    mdhd.data = _set_duration(mdhd.data, media_dur)
    stbl = trak.find(b'mdia', b'minf', b'stbl')
    stsd = stbl.find(b'stsd')
    if chs:
        trak.children.insert(1, Box(b'tref', children=[Box(b'chap', struct.pack('>I', chap_id))]))

    moov.children = [c for c in moov.children if c.type not in (b'mvex', b'trak')]
    mvhd.data = _set_duration(mvhd.data, movie_dur)
    mvhd.data = mvhd.data[:-4] + struct.pack('>I', chap_id + 1 if chs else max(next_id, audio_id + 1))
    udta = moov.find(b'udta')
    if udta is not None:
        udta.remove(b'chpl')
    if chs:
        if udta is None:
            udta = Box(b'udta', children=[])
            moov.children.append(udta)
        udta.children.insert(0, _chpl(chs))

    ftyp = _ftyp(b'M4B ' if audiobook else b'M4A ')
    payload = sum(sizes) + sum(ch_sizes)
    wide_mdat = payload + 8 > 0xFFFFFFFF
    mdat_hdr = 16 if wide_mdat else 8

    def build(audio_offs, ch_offs, wide):
        stbl.children = [stsd, _stts(durs), _stsc(len(sizes), SAMPLES_PER_CHUNK), _stsz(sizes),
                         _co(audio_offs, wide)]
        traks = [trak]
        if chs:
            traks.append(_chapter_trak(chap_id, movie_dur, total_ms, chs, ch_offs))
        kids = sorted((c for c in moov.children if c.type != b"trak"), key=lambda c: c.type != b"mvhd")
        moov.children = kids[:1] + traks + kids[1:]  # mvhd first, then traks
        return moov.serialize()

    n_chunks = (len(sizes) + SAMPLES_PER_CHUNK - 1) // SAMPLES_PER_CHUNK
    wide = None
    for wide in (False, True):
        moov_size = len(build([0] * n_chunks, [0] * len(ch_sizes), wide))
        start = len(ftyp.serialize()) + moov_size + mdat_hdr
        if wide or start + payload <= 0xFFFFFFFF:
            break
    audio_offs = _chunk_offsets(sizes, SAMPLES_PER_CHUNK, start)
    ch_offs, p = [], start + sum(sizes)
    for s in ch_sizes:
        ch_offs.append(p)
        p += s
    moov_bytes = build(audio_offs, ch_offs, wide)
    assert len(moov_bytes) == moov_size

    # copy sample data in contiguous runs
    runs = []
    for off, sz, _ in samples:
        if runs and runs[-1][0] + runs[-1][1] == off:
            runs[-1][1] += sz
        else:
            runs.append([off, sz])
    tmp = dst + '.remux'
    with open(src, 'rb') as fin, open(tmp, 'wb') as out:
        out.write(ftyp.serialize())
        out.write(moov_bytes)
        if wide_mdat:
            out.write(struct.pack('>I4sQ', 1, b'mdat', payload + 16))
        else:
            out.write(struct.pack('>I4s', payload + 8, b'mdat'))
        for off, n in runs:
            fin.seek(off)
            while n > 0:
                b = fin.read(min(COPY_BLOCK, n))
                if not b:
                    raise Unsupported('file ended early')
                out.write(b)
                n -= len(b)
        for s in ch_samples:
            out.write(s)
    os.replace(tmp, dst)
    return {'samples': len(sizes), 'seconds': seconds, 'chapters': len(chs), 'was_fragmented': was_frag}
