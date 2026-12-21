"""Extra onboard sensing for OmniTwin: barometer, speaker-chirp echo, flashlight response.

Barometer: CMAltimeter only reports through a block handler. The block here has the
simplest possible signature (two object pointers, no return value), is kept alive
for as long as updates run, and runs on its own operation queue; the caller guards
the whole thing with a crash flag so a bad iOS build can't crash every survey.

Echo: a short linear chirp (2-9 kHz) is played on the loudspeaker three times while
the microphone records a WAV file. A matched filter (cross-correlation with the
chirp) turns the recording into an impulse-response-like trace: the first big peak
is the direct path from speaker to microphone, later peaks are reflections (delay
x speed of sound / 2 = distance to the reflecting surface), and the energy decay
after the direct peak gives a reverberation time (Schroeder integration, RT60
extrapolated from T20, or T10 when the decay is shallow). Phone loudspeakers and
mics are not measurement gear: distances are rough (about +/-0.15 m) and anything
under ~0.3 m is hidden in the direct sound. The recording is deleted after analysis.

Flashlight: torch on/off with AVCaptureDevice, read by ARKit's light estimate.
"""
import logging
import math
import os
import struct
import time
import wave
from ctypes import c_bool, c_float, c_long, c_void_p

_log = logging.getLogger('pt.sense')

SR = 44100
CHIRP_S = 0.012
F0, F1 = 2000.0, 9000.0
GAP_S = 0.45          # between chirps: long enough for a room's echoes to die down
REPEATS = 3
LEAD_S = 0.35         # silence before the first chirp (noise floor, and recorder start-up)
SPEED = 343.0         # m/s at about 20 C
MIN_DIST, MAX_DIST = 0.3, 6.0


# ---------------------------------------------------------------- barometer
_graveyard = []   # native objects that ObjC may still call into: never freed while the app runs


class Barometer(object):
    def __init__(self):
        self.kpa = self.rel = None
        self.t = 0.0
        self.error = None
        self._alt = self._block = self._queue = None

    @staticmethod
    def available():
        try:
            from objc_util import ObjCClass
            return bool(ObjCClass('CMAltimeter').isRelativeAltitudeAvailable())
        except Exception:
            return False

    def start(self):
        try:
            from objc_util import ObjCBlock, ObjCClass, ObjCInstance
            if not self.available():
                self.error = 'no barometer on this device'
                return False

            def handler(_blk, data, err):
                if not data:
                    return
                try:
                    d = ObjCInstance(data)
                    self.kpa = float(d.pressure().doubleValue())
                    self.rel = float(d.relativeAltitude().doubleValue())
                    if not self.t:
                        _log.info('barometer: first reading %.2f kPa', self.kpa)
                    self.t = time.time()
                except Exception as e:  # never let an exception cross back into the block
                    self.error = str(e)
            # the main queue, as in Pythonista's own CMAltimeter examples: a block called on a
            # background queue's thread is what crashed a survey on the phone
            self._block = ObjCBlock(handler, restype=None, argtypes=[c_void_p, c_void_p, c_void_p])
            self._queue = ObjCClass('NSOperationQueue').mainQueue()
            self._alt = ObjCClass('CMAltimeter').alloc().init()
            _graveyard.extend([handler, self._block, self._alt])
            _log.info('barometer: start (main queue)')
            self._alt.startRelativeAltitudeUpdatesToQueue_withHandler_(self._queue, self._block)
            return True
        except Exception as e:
            self.error = str(e)
            _log.exception('barometer start failed')
            self._alt = None
            return False

    def stop(self):
        alt, self._alt = self._alt, None
        if alt is not None:
            try:
                alt.stopRelativeAltitudeUpdates()
            except Exception:
                pass
        self._block = None   # the block and the altimeter stay alive in _graveyard

    def read(self, max_age=5.0):
        if self.kpa is None or time.time() - self.t > max_age:
            return None
        return self.kpa, self.rel


# ---------------------------------------------------------------- chirp + echo
def chirp_samples(sr=SR):
    n = int(sr * CHIRP_S)
    out = []
    k = (F1 - F0) / CHIRP_S
    for i in range(n):
        t = i / float(sr)
        w = 0.5 - 0.5 * math.cos(2 * math.pi * i / (n - 1))   # Hann window: no clicks
        out.append(w * math.sin(2 * math.pi * (F0 * t + 0.5 * k * t * t)))
    return out


def write_chirp_wav(path, sr=SR, volume=0.9):
    c = chirp_samples(sr)
    frames = [0.0] * int(sr * LEAD_S)
    for _ in range(REPEATS):
        frames += c + [0.0] * int(sr * GAP_S)
    with wave.open(path, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b''.join(struct.pack('<h', int(max(-1, min(1, v * volume)) * 32767)) for v in frames))
    return len(frames) / float(sr)


def read_wav(path):
    import numpy as np
    with wave.open(path, 'rb') as w:
        sr, ch, width, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if width == 2:
        x = np.frombuffer(raw, dtype='<i2').astype(np.float64) / 32768.0
    elif width == 4:
        x = np.frombuffer(raw, dtype='<i4').astype(np.float64) / 2147483648.0
    else:
        x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float64) - 128) / 128.0
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def _envelope(x, sr):
    import numpy as np
    k = max(1, int(sr * 0.0004))
    return np.convolve(np.abs(x), np.ones(k) / k, mode='same')


def _rt60(env, i0, sr, floor):
    """Schroeder backward integration from the direct peak; RT60 from T20 (or T10), seconds."""
    import numpy as np
    seg = env[i0:i0 + int(sr * 0.4)] ** 2
    noise = floor ** 2
    seg = np.maximum(seg - noise, 0)
    if seg.sum() <= 0:
        return None, 'no decay'
    sch = np.cumsum(seg[::-1])[::-1]
    db = 10 * np.log10(sch / sch[0] + 1e-30)
    rng = 10 * np.log10(env[i0] ** 2 / max(noise, 1e-30))
    lo, hi, how = -5.0, -25.0, "T20"
    if rng < 30:
        lo, hi, how = -5.0, -15.0, "T10"
    if rng < 20:
        return None, 'decay hidden in noise (%.0f dB range)' % rng
    a = np.argmax(db <= lo)
    b = np.argmax(db <= hi)
    if b <= a:
        return None, 'decay too short to fit'
    t = np.arange(a, b) / float(sr)
    slope = np.polyfit(t, db[a:b], 1)[0]
    if slope >= 0:
        return None, 'no decay'
    return float(-60.0 / slope), how


def analyze(rec, sr, chirp=None):
    """Recording (numpy array) -> {'ok', 'why', 'snr', 'rt60', 'rt_how', 'refl': [[m, dB below direct]]}."""
    import numpy as np
    c = np.array(chirp if chirp is not None else chirp_samples(sr))
    if len(rec) < len(c) * 4:
        return {'ok': False, 'why': 'recording too short'}
    nfft = 1 << int(math.ceil(math.log(len(rec) + len(c), 2)))
    corr = np.fft.irfft(np.fft.rfft(rec, nfft) * np.conj(np.fft.rfft(c, nfft)), nfft)[:len(rec)]
    env = _envelope(corr, sr)
    floor = float(np.median(env)) or 1e-12
    min_sep = int(sr * 0.25)
    peaks = []
    e = env.copy()
    for _ in range(REPEATS):  # the direct sound of each chirp
        i = int(np.argmax(e))
        if e[i] < floor * 6:
            break
        peaks.append(i)
        e[max(0, i - min_sep):i + min_sep] = 0
    if not peaks:
        return {'ok': False, 'why': 'no chirp heard: speaker volume up, nothing covering speaker or mic',
                'snr': 0.0}
    peaks.sort()
    snr = 20 * math.log10(min(env[i] for i in peaks) / floor)
    if snr < 15:
        return {'ok': False, 'why': 'chirp too faint (%.0f dB over noise): turn the volume up or reduce noise' % snr,
                'snr': round(snr, 1)}
    refl_all, rts = [], []
    lo = int(sr * 2 * MIN_DIST / SPEED)
    hi = int(sr * 2 * MAX_DIST / SPEED)
    for i in peaks:
        d0 = env[i]
        seg = env[i + lo:i + hi]
        w = int(sr * 0.004)
        found = []
        for j in range(1, len(seg) - 1):
            if seg[j] >= seg[j - 1] and seg[j] > seg[j + 1] and seg[j] > max(floor * 4, d0 * 0.1):
                local = float(np.median(seg[max(0, j - w):j + w]))
                if seg[j] > 2.5 * local:  # stands out of the diffuse tail: a distinct surface
                    found.append((float(seg[j]), j + lo))
        found.sort(reverse=True)
        kept = []
        for v, j in found:
            if all(abs(j - k) > sr * 0.0012 for _, k in kept):
                kept.append((v, j))
            if len(kept) >= 4:
                break
        refl_all.append([(j / float(sr) * SPEED / 2.0, 20 * math.log10(v / d0)) for v, j in kept])
        rt, how = _rt60(env, i, sr, floor)
        if rt is not None and 0.05 < rt < 5.0:
            rts.append(rt)
    # a reflection counts if (nearly) every chirp saw it: one-off peaks are noise
    merged = []
    for dist, lvl in sorted(x for r in refl_all for x in r):
        if merged and abs(dist - merged[-1][0][-1]) < 0.12:
            merged[-1][0].append(dist)
            merged[-1][1].append(lvl)
        else:
            merged.append(([dist], [lvl]))
    need = max(1, len(peaks) - 1)
    refl = sorted([[round(sum(d) / len(d), 2), round(sum(l) / len(l), 1)] for d, l in merged if len(d) >= need],
                  key=lambda r: r[1], reverse=True)[:4]
    out = {'ok': True, 'snr': round(snr, 1), 'chirps': len(peaks), 'refl': sorted(refl)}
    if rts:
        rts.sort()
        out['rt60'] = round(rts[len(rts) // 2], 2)
        out['rt_how'] = how if len(rts) else ''
        out['rt_spread'] = round(rts[-1] - rts[0], 2)
    else:
        out['rt60'] = None
        out['rt_how'] = how
    return out


def _speaker_route(started=False):
    """Play and record at once, out of the loudspeaker (not the earpiece).

    Before recording: the category, with DefaultToSpeaker. Once recording: only the output port
    override, which reroutes without interrupting the recorder (a category change could)."""
    try:
        from objc_util import ObjCClass, ns
        s = ObjCClass('AVAudioSession').sharedInstance()
        if not started:
            s.setCategory_withOptions_error_(ns('AVAudioSessionCategoryPlayAndRecord'), 8 | 1, None,
                                             restype=c_bool, argtypes=[c_void_p, c_long, c_void_p])
            s.setActive_error_(True, None, restype=c_bool, argtypes=[c_bool, c_void_p])
        else:
            s.overrideOutputAudioPort_error_(0x73706b72, None, restype=c_bool,  # 'spkr'
                                             argtypes=[c_long, c_void_p])
    except Exception:
        _log.exception('audio route for the echo test')


def echo_test(tmp_dir):
    """Chirp three times and analyze what the mic heard. Blocks for about 2 s."""
    import sound
    chirp_path = os.path.join(tmp_dir, 'chirp.wav')
    rec_path = os.path.join(tmp_dir, 'echo.wav')
    dur = write_chirp_wav(chirp_path)
    _speaker_route()
    rec = sound.Recorder(rec_path)
    try:
        rec.record()
        _speaker_route(started=True)   # the recorder may have set its own category: force the loudspeaker
        time.sleep(0.15)
        p = sound.Player(chirp_path)
        p.play()
        time.sleep(dur + 0.3)
        rec.stop()
        x, sr = read_wav(rec_path)
        res = analyze(x, sr)
        res['rec_s'] = round(len(x) / float(sr), 2)
        return res
    finally:
        try:
            rec.stop()
        except Exception:
            pass
        for f in (rec_path, chirp_path):
            if os.path.exists(f):
                os.remove(f)   # privacy: only the numbers are kept


# ---------------------------------------------------------------- flashlight
def torch(on):
    """Turn the back-camera torch on or off. True when the torch did what was asked."""
    from objc_util import ObjCClass, ns
    dev = ObjCClass('AVCaptureDevice').defaultDeviceWithMediaType_(ns('vide'))
    if dev is None or not dev.hasTorch():
        return False
    if not dev.lockForConfiguration_(None, restype=c_bool, argtypes=[c_void_p]):
        return False
    try:
        if on:
            dev.setTorchModeOnWithLevel_error_(0.8, None, restype=c_bool, argtypes=[c_float, c_void_p])  # a C float
        else:
            dev.setTorchMode_(0, restype=None, argtypes=[c_long])
    finally:
        dev.unlockForConfiguration()
    return True


def flash_test(read_light, settle=0.7, window=0.8):
    """Light estimate with the torch off, on, off again. read_light() -> lumens or None."""
    def avg():
        vals, t0 = [], time.time()
        while time.time() - t0 < window:
            v = read_light()
            if v is not None:
                vals.append(v)
            time.sleep(0.1)
        return sum(vals) / len(vals) if vals else None
    time.sleep(0.2)
    off = avg()
    if not torch(True):
        return {'ok': False, 'why': 'no torch on this device'}
    try:
        time.sleep(settle)
        on = avg()
    finally:
        torch(False)
    time.sleep(settle)
    off2 = avg()
    if off is None or on is None or off2 is None:
        return {'ok': False, 'why': 'no ARKit light estimate'}
    base = (off + off2) / 2.0
    drift = abs(off - off2)
    gain = on - base
    return {'ok': True, 'off': round(base), 'on': round(on), 'gain': round(gain), 'drift': round(drift),
            'ratio': round(on / base, 2) if base > 0 else None,
            'reliable': drift < max(40.0, abs(gain) * 0.5)}
