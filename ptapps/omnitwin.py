"""OmniTwin Lite: a phone-only, multi-sensor survey of a room on a floor grid.

"Capture what can be measured, infer what can reasonably be inferred, and
explicitly identify what remains unknown." This is the Pythonista-sized
version of that idea. Geometry is a floor grid you define (no camera 3D
reconstruction here); on it, every sample records what this phone can
honestly measure from where you stand:

  Magnetic   |B| in uT (orientation-invariant) and the vector, device motion
  Bluetooth  RSSI of each advertising device (not distance), name if advertised
  Sound      relative level in dBFS (not calibrated SPL); raw audio is deleted
  Light      EV100 from the front camera's auto-exposure, phone flat, screen up
  Objects    a photo you take, labelled on-device by Vision (can be wrong)

Barometer (relative height), speaker-chirp echo (reverberation, reflections) and a flashlight
response test are optional; Wi-Fi and UWB are listed as unsupported, with why.
All analysis (evidence status, candidate sources, guidance, comparison,
insights, export) lives in ptlib/twin.py; this file is sensors and UI.

Library -> Space (explorer: layers, legend, tap a cell to inspect) ->
Survey (stand on a cell, tap it, Sample; follow the suggested cell).
Data: data/omnitwin/<id>.json, photos in data/omnitwin/<id>/.
"""
import io
import json
import math
import os
import re
import threading
import time

import ui
import console
import dialogs
from objc_util import on_main_thread

from ptlib import theme, storage, haptics, log, twin, roomgeo
from ptlib.ticker import Ticker

_log = log.get('omnitwin')
TITLE = 'OmniTwin'
APP = 'omnitwin'
SAMPLE_SECONDS = 3.0

# Palette from the OmniTwin design: layer colours identify modality, never confidence.
C = {'bg': '#101419', 'panel': '#192129', 'panel2': '#243039', 'text': '#E9EFF3', 'muted': '#9AABB5',
     'geo': '#58D8E5', 'snd': '#B8A0FF', 'mag': '#ED8BC5', 'ble': '#F4B75F', 'lux': '#F2DF85',
     'ok': '#7CD5A6', 'warn': '#F3B267', 'unknown': '#65747E'}
LAYER_COLOR = {'mag': C['mag'], 'snd': C['snd'], 'lux': C['lux'], 'arl': C['lux'], 'rt': C['snd'], 'ble': C['ble'], 'coverage': C['geo'],
               'evidence': C['geo'], 'objects': C['geo'], 'changes': C['mag']}
STATUS_COLOR = {'measured': C['geo'], 'corroborated': C['ok'], 'estimated': C['geo'], 'hypothesized': C['warn'],
                'conflicted': C['warn'], 'unknown': C['unknown']}
UNSUPPORTED = [
    ('Wi-Fi', 'iOS does not expose nearby networks or signal strength to apps'),
    ('UWB', 'works only with cooperating devices; it is not a general radar'),
    ('GPS', 'not used: indoors it adds nothing to a room grid and it is personal data'),
]


def rgba(hexcolor, a=1.0):
    h = hexcolor.lstrip('#')
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0, a)


# ---- storage ----
def _path(*parts):
    """data/omnitwin[/dirs...]/file: the last part is a file name; no parts is the folder itself."""
    d = os.path.join(storage.BASE, APP, *parts[:-1])
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, parts[-1]) if parts else d


def list_spaces():
    out = []
    for n in os.listdir(_path()):
        if n.endswith('.json'):
            s = storage.load(APP, n)
            if s and s.get('format') is None and 'cols' in s and not s.get('pending'):
                out.append(s)
    return sorted(out, key=lambda s: -max([s['created']] + [o['t'] for o in s['obs']]))


def save_space(space):
    storage.save(APP, space['id'] + '.json', space)


def _set_pref(key, value):
    prefs = storage.load(APP, 'prefs.json', {}) or {}
    prefs[key] = value
    storage.save(APP, 'prefs.json', prefs)


# ---- sensors ----
class Sensors(object):
    """Owns every sensor for a survey; all start/stop calls are idempotent."""

    def __init__(self, enabled, ar=False, baro=True):
        self.enabled = dict(enabled)
        self.ar = ar
        self.use_baro = baro
        self.baro = None
        self.caps = {}
        self.motion = self.scanner = self.meter = self.recorder = None
        self._rec_path = None

    def start(self, defer_ble=False):
        """defer_ble: don't scan Bluetooth yet (start_ble() later). Dozens of nearby devices mean
        a stream of callbacks on the main thread, which the AR room scan doesn't need."""
        if self.enabled.get('mag', True):
            try:
                import motion
                motion.start_updates()
                self.motion = motion
                self.caps['mag'] = 'ok'
            except Exception as e:
                self.caps['mag'] = 'unsupported: %s' % e
        else:
            self.caps['mag'] = 'off'
        if defer_ble and self.enabled.get('ble', True):
            self.caps['ble'] = 'starting'
        else:
            self.start_ble()
        self.caps['snd'] = 'ok' if self.enabled.get('snd', True) else 'off'
        if self.ar:  # ARKit owns the camera: light comes from ARKit's own estimate instead
            self.caps['lux'] = 'off: camera in use by AR (light from the ARKit estimate)'
            self.caps['arl'] = 'ok' if self.enabled.get('lux', True) else 'off'
        elif self.enabled.get('lux', True):
            try:
                from ptlib.camlight import LightMeter
                self.meter = LightMeter()
                self.caps['lux'] = 'starting'
                threading.Thread(target=self._start_meter, name='lightmeter', daemon=True).start()
            except Exception as e:  # one missing sensor must never take the survey down
                self.meter = None
                self.caps['lux'] = 'unsupported: %s' % e
        else:
            self.caps['lux'] = 'off'
        self.caps['baro'] = 'starting' if self.use_baro else 'off (turn on in ⓘ)'
        for name, why in UNSUPPORTED:
            self.caps[name.lower()] = 'unsupported: ' + why

    def start_baro(self):
        if not self.use_baro:
            self.caps['baro'] = 'off (turn on in ⓘ)'
            return
        try:
            from ptlib.extrasense import Barometer
            b = Barometer()
            _set_pref('baro_live', True)   # cleared on a clean stop; survives a hard crash
            if b.start():
                self.baro = b
                self.caps['baro'] = 'ok'
            else:
                self.caps['baro'] = 'unsupported: %s' % b.error
                _set_pref('baro_live', False)
        except Exception as e:
            self.caps['baro'] = 'unsupported: %s' % e
            _set_pref('baro_live', False)

    def start_ble(self):
        if self.scanner is not None:
            return
        if self.enabled.get('ble', True):
            try:
                from ptapps import blescan
                self.scanner = blescan.Scanner()
                self.scanner.start()
                self.caps['ble'] = 'ok'
            except Exception as e:
                self.caps['ble'] = 'unsupported: %s' % e
        else:
            self.caps['ble'] = 'off'

    def _start_meter(self):
        self.caps['lux'] = 'ok' if self.meter.start() else 'unsupported: %s' % self.meter.error

    def stop(self):
        if self.motion is not None:
            self.motion.stop_updates()
            self.motion = None
        if self.scanner is not None:
            self.scanner.shutdown()
            self.scanner = None
        if self.meter is not None:
            self.meter.stop()
            self.meter = None
        if self.baro is not None:
            self.baro.stop()
            self.baro = None
            _set_pref('baro_live', False)
        self.stop_mic()

    # live readings
    def mag(self):
        if self.motion is None:
            return None
        x, y, z, acc = self.motion.get_magnetic_field()
        b = math.sqrt(x * x + y * y + z * z)
        return None if b == 0 else (x, y, z, b, int(acc))

    def posture(self):
        if self.motion is None:
            return None, None
        ax, ay, az = self.motion.get_user_acceleration()
        gx, gy, gz = self.motion.get_gravity()
        return math.sqrt(ax * ax + ay * ay + az * az), gz

    def ble_live(self, window=6.0):
        if self.scanner is None:
            return 0
        now = time.time()
        return sum(1 for d in self.scanner.devices.values() if now - d.last_seen <= window)

    def start_mic(self):
        if not self.enabled.get('snd', True):
            return False
        try:
            import sound
            self._rec_path = _path('tmp', 'meter.m4a')
            self.recorder = sound.Recorder(self._rec_path)
            self.recorder.record()
            return True
        except Exception as e:
            self.caps['snd'] = 'unsupported: %s' % e
            self.recorder = None
            return False

    def mic_level(self):
        if self.recorder is None:
            return None
        try:
            m = self.recorder.meters
            return float(sum(m['average']) / len(m['average'])), float(max(m['peak']))
        except Exception as e:
            self.caps['snd'] = 'unsupported: no level meter (%s)' % e
            return None

    def stop_mic(self):
        r, self.recorder = self.recorder, None
        if r is not None:
            try:
                r.stop()
            except Exception:
                pass
        if self._rec_path and os.path.exists(self._rec_path):
            os.remove(self._rec_path)  # privacy: the level is kept, the audio is not


class Sampler(object):
    """One SAMPLE_SECONDS reading at a cell, driven by the survey's ticker."""

    def __init__(self, sensors, ar=None):
        self.s = sensors
        self.ar = ar
        self.arl = []
        self.t0 = time.time()
        self.mag, self.motion, self.flat, self.snd, self.lux = [], [], [], [], []
        self.ble_before = {}
        if sensors.scanner is not None:
            for d in sensors.scanner.devices.values():
                d.window = []
            sensors.scanner.rescan()
        self.mic = sensors.start_mic()

    @property
    def progress(self):
        return min(1.0, (time.time() - self.t0) / SAMPLE_SECONDS)

    def tick(self):
        m = self.s.mag()
        if m:
            self.mag.append(m)
        a, gz = self.s.posture()
        if a is not None:
            self.motion.append(a)
            self.flat.append(gz)
        lv = self.s.mic_level()
        if lv:
            self.snd.append(lv)
        if self.ar is not None and self.s.enabled.get('lux', True):
            lm = self.ar.light()
            if lm is not None:
                self.arl.append(lm)
        if self.s.meter is not None and self.s.meter.running and self.progress > 0.3:  # let exposure settle
            r = self.s.meter.read()
            if r:
                self.lux.append(r['ev'])
        if self.s.scanner is not None and time.time() - self.t0 > 1.0:
            self.s.scanner.rescan()  # a second report per device inside the window
        return self.progress >= 1.0

    def result(self, space):
        self.s.stop_mic()
        out = {'t': time.time()}
        if self.mag:
            n = len(self.mag)
            v = [sum(m[i] for m in self.mag) / n for i in range(3)]
            bs = [m[3] for m in self.mag]
            mean = sum(bs) / n
            out['mag'] = {'v': [round(x, 2) for x in v], 'b': round(mean, 2), 'n': n,
                          'sd': round(math.sqrt(sum((b - mean) ** 2 for b in bs) / n), 2),
                          'acc': min(m[4] for m in self.mag)}
        if self.snd:
            out['snd'] = {'avg': round(sum(a for a, _ in self.snd) / len(self.snd), 1),
                          'peak': round(max(p for _, p in self.snd), 1), 'n': len(self.snd)}
        if self.lux:
            mean = sum(self.lux) / len(self.lux)
            out['lux'] = {'ev': round(mean, 2), 'n': len(self.lux),
                          'sd': round(math.sqrt(sum((e - mean) ** 2 for e in self.lux) / len(self.lux)), 2)}
        if self.s.scanner is not None:
            ble = {}
            for uid, d in self.s.scanner.devices.items():
                vals = [v for v in d.window if v is not None]
                if d.last_seen >= self.t0 and vals:
                    ble[uid] = {'rssi': round(sum(vals) / len(vals), 1), 'n': len(vals)}
                    info = space['devices'].setdefault(uid, {})
                    if d.name:
                        info['name'] = d.name
                    if d.company():
                        info['company'] = d.company()
            out['ble'] = ble
        b = self.s.baro.read() if self.s.baro is not None else None
        if b:
            out['baro'] = {'kpa': round(b[0], 3), 'rel': round(b[1], 2)}
        if self.arl:
            mean = sum(self.arl) / len(self.arl)
            out['arl'] = {'lm': round(mean), 'n': len(self.arl),
                          'sd': round(math.sqrt(sum((v - mean) ** 2 for v in self.arl) / len(self.arl)), 1)}
        out['still'] = bool(self.motion) and sum(self.motion) / len(self.motion) < 0.04
        # AR tracking needs the camera looking at the room, so flatness does not apply there
        out['flat'] = None if self.ar is not None else (bool(self.flat) and sum(self.flat) / len(self.flat) < -0.9)
        return out


# ---- the grid ----
class GridCanvas(ui.View):
    """Floor grid: cells coloured by layer and evidence status, candidate regions as dashed boxes."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.background_color = C['panel']
        self.corner_radius = 10
        self.space = None
        self.data = {}          # cell -> {'value', 'status', ...}
        self.layer = 'mag'
        self.color = C['mag']
        self.vmin = self.vmax = None
        self.regions = []
        self.marks = {}         # cell -> short text (objects, notes)
        self.selected = None
        self.suggested = None
        self.highlight = set()
        self.me = None          # (x_m, z_m, fx, fz) in room metres, from AR tracking

    def geometry(self):
        s = self.space
        pad = 18
        size = min((self.width - pad - 6) / float(s['cols']), (self.height - pad - 6) / float(s['rows']))
        return size, pad, 6

    def draw(self):
        s = self.space
        if s is None:
            return
        size, ox, oy = self.geometry()
        font = ('<system>', max(8, min(11, size * 0.35)))
        for c in range(s['cols']):
            ui.draw_string(twin.cell_name((c, 0))[:-1], rect=(ox + c * size, 0, size, 14), font=font,
                           color=C['muted'], alignment=ui.ALIGN_CENTER)
        for r in range(s['rows']):
            ui.draw_string(str(r + 1), rect=(0, oy + r * size + size / 2 - 7, ox - 2, 14), font=font,
                           color=C['muted'], alignment=ui.ALIGN_RIGHT)
        for (c, r) in twin.cells(s):
            x, y = ox + c * size, oy + r * size
            d = self.data.get((c, r), {'status': 'unknown', 'value': None})
            self._cell(x, y, size, d)
        for (c, r) in self.highlight:
            p = ui.Path.rect(ox + c * size + 1, oy + r * size + 1, size - 2, size - 2)
            p.line_width = 2
            ui.set_color(rgba(C['text'], 0.9))
            p.stroke()
        for reg in self.regions:
            c0, r0, c1, r1 = reg['bbox']
            col = LAYER_COLOR.get(reg['kind'], C['warn'])
            p = ui.Path.rounded_rect(ox + c0 * size - 2, oy + r0 * size - 2, (c1 - c0 + 1) * size + 4,
                                     (r1 - r0 + 1) * size + 4, 6)
            p.line_width = 2.5 if reg['status'] == 'corroborated' else 1.5
            p.set_line_dash([6, 4])
            ui.set_color(rgba(col))
            p.stroke()
        for cell, text in self.marks.items():
            ui.draw_string(text, rect=(ox + cell[0] * size, oy + cell[1] * size + size - 13, size, 12),
                           font=('<system-bold>', 9), color=C['text'], alignment=ui.ALIGN_CENTER)
        self._draw_room(size, ox, oy)
        for cell, col, w in ((self.suggested, C['geo'], 3), (self.selected, C['text'], 3)):
            if cell:
                p = ui.Path.rect(ox + cell[0] * size + 1.5, oy + cell[1] * size + 1.5, size - 3, size - 3)
                p.line_width = w
                ui.set_color(rgba(col))
                p.stroke()

    def _draw_room(self, size, ox, oy):
        """Walls ARKit measured (solid), outline sides only estimated (dashed), and you."""
        geo, cm = self.space.get('geo'), self.space['cell']
        px = lambda x, z: (ox + x / cm * size, oy + z / cm * size)
        if geo:
            w, d = geo['w'], geo['d']
            edges = {'N': ((0, 0), (w, 0)), 'S': ((0, d), (w, d)), 'W': ((0, 0), (0, d)), 'E': ((w, 0), (w, d))}
            for side, (a, b) in edges.items():
                if geo['sides'].get(side) == 'estimated':
                    p = ui.Path()
                    p.move_to(*px(*a))
                    p.line_to(*px(*b))
                    p.line_width = 1.2
                    p.set_line_dash([4, 4])
                    ui.set_color(rgba(C['muted'], 0.9))
                    p.stroke()
            for wall in geo['walls']:
                p = ui.Path()
                p.move_to(*px(*wall['a']))
                p.line_to(*px(*wall['b']))
                p.line_width = 3.5 if wall['side'] != 'inner' else 2.5
                ui.set_color(rgba(C['text'] if wall['side'] != 'inner' else C['muted']))
                p.stroke()
        if self.me:
            x, y = px(self.me[0], self.me[1])
            ui.set_color(rgba(C['geo']))
            ui.Path.oval(x - 6, y - 6, 12, 12).fill()
            n = math.hypot(self.me[2], self.me[3]) or 1.0
            p = ui.Path()
            p.move_to(x, y)
            p.line_to(x + 18 * self.me[2] / n, y + 18 * self.me[3] / n)
            p.line_width = 2.5
            p.stroke()

    def _norm(self, v):
        if v is None or self.vmin is None or self.vmax == self.vmin:
            return 0.6
        return max(0.0, min(1.0, (v - self.vmin) / (self.vmax - self.vmin)))

    def _cell(self, x, y, size, d):
        st = d.get('status', 'unknown')
        inset = 1
        rect = (x + inset, y + inset, size - 2 * inset, size - 2 * inset)
        if self.layer == 'evidence':
            col = STATUS_COLOR.get(st, C['unknown'])
            a = 0.85 if st in ('measured', 'corroborated', 'conflicted') else 0.35
        elif self.layer == 'changes':
            col = {'changed': C['mag'], 'same': C['geo'], 'not comparable': C['unknown']}.get(st, C['unknown'])
            a = {'changed': 0.9, 'same': 0.25, 'not comparable': 0.3}.get(st, 0.15)
        elif st == 'unknown':
            col, a = C['unknown'], 0.18
        else:
            col = self.color
            a = 0.2 + 0.75 * self._norm(d.get('value'))
            if st == 'estimated':
                a *= 0.45
        ui.set_color(rgba(col, a))
        ui.Path.rect(*rect).fill()
        if st in ('estimated', 'not comparable'):  # hatching: inferred or incomparable, never "measured"
            ui.set_color(rgba(col, 0.6))
            p = ui.Path()
            step = max(5.0, size / 4.0)
            k = -size
            while k < size:
                p.move_to(rect[0] + max(0, k), rect[1] + max(0, -k))
                p.line_to(rect[0] + min(rect[2], k + rect[3]), rect[1] + min(rect[3], rect[2] - k))
                k += step
            p.line_width = 0.8
            p.stroke()
        elif st == 'unknown' and self.layer not in ('changes',):
            ui.set_color(rgba(C['unknown'], 0.7))
            ui.Path.oval(x + size / 2 - 1.5, y + size / 2 - 1.5, 3, 3).fill()
        if st == 'conflicted':
            p = ui.Path.rect(*rect)
            p.line_width = 2
            ui.set_color(rgba(C['warn']))
            p.stroke()

    def touch_ended(self, t):
        if self.space is None:
            return
        size, ox, oy = self.geometry()
        c, r = int((t.location[0] - ox) // size), int((t.location[1] - oy) // size)
        if 0 <= c < self.space['cols'] and 0 <= r < self.space['rows']:
            self.owner.cell_tapped((c, r))


class Legend(ui.View):
    def __init__(self):
        super().__init__()
        self.background_color = C['bg']
        self.text, self.color, self.lo, self.hi, self.unit = '', C['geo'], None, None, ''

    def draw(self):
        w = self.width
        if self.lo is not None:
            n = 24
            bw = (w * 0.45) / n
            for i in range(n):
                ui.set_color(rgba(self.color, 0.2 + 0.75 * i / (n - 1.0)))
                ui.Path.rect(i * bw, 2, bw + 0.5, 10).fill()
            ui.draw_string('%s – %s %s' % (self.lo, self.hi, self.unit), rect=(0, 14, w * 0.5, 14),
                           font=(theme.MONO, 10), color=C['muted'])
        ui.draw_string(self.text, rect=(w * 0.48, 0, w * 0.52, 30), font=('<system>', 10), color=C['muted'],
                       alignment=ui.ALIGN_RIGHT)


def _btn(title, action, fg=None, bg=None, size=14):
    return theme.button(title, action, size=size, bg=bg or C['panel2'], fg=fg or C['text'])


class _GridScreen(ui.View):
    """Shared bits of the explorer and the survey: a space, a layer, a canvas."""

    def setup(self, space):
        self.background_color = C['bg']
        self.space = space
        self.layer = 'mag'
        self.ble_uid = None
        self.compare_pair = None
        self.canvas = GridCanvas(self)
        self.legend = Legend()
        self.layer_btn = _btn('', self.on_layer)
        self.layer_btn.alignment = ui.ALIGN_LEFT
        for v in (self.canvas, self.legend, self.layer_btn):
            self.add_subview(v)

    def layer_key(self):
        return 'ble:' + self.ble_uid if self.layer == 'ble' and self.ble_uid else self.layer

    def layer_title(self):
        if self.layer == 'ble':
            return 'Bluetooth: %s' % (twin.device_label(self.space, self.ble_uid) if self.ble_uid else 'pick a device')
        if self.layer == 'changes' and self.compare_pair:
            return 'Changes: %s' % twin.LAYERS[self.compare_pair[2]]['name']
        return {'coverage': 'Coverage', 'evidence': 'Evidence', 'objects': 'Objects'}.get(
            self.layer, twin.LAYERS.get(self.layer, {}).get('name', self.layer))

    def paint(self):
        s, cv, lg = self.space, self.canvas, self.legend
        cv.space, cv.layer = s, self.layer
        cv.color = LAYER_COLOR.get(self.layer, C['geo'])
        cv.regions, cv.marks, cv.vmin = [], {}, None
        lg.lo = None
        key = self.layer_key()
        if self.layer in ('mag', 'snd', 'lux', 'arl') or (self.layer == 'ble' and self.ble_uid):
            cv.data = twin.grid(s, key)
            vals = [d['value'] for d in cv.data.values() if d['status'] in ('measured', 'conflicted')]
            if vals:
                cv.vmin, cv.vmax = twin.display_range(key, vals)  # noise in a uniform room stays pale
                f = twin.LAYERS['ble' if self.layer == 'ble' else self.layer]['fmt']
                lg.lo, lg.hi = f % min(vals), f % max(vals)
                lg.unit = twin.LAYERS['ble' if self.layer == 'ble' else self.layer]['unit']
            kinds = {'mag': ('mag',), 'snd': ('snd',), 'ble': ('ble',), 'lux': (), 'arl': ()}[self.layer]
            cv.regions = [r for r in twin.candidates(s) if r['kind'] in kinds and
                          (self.layer != 'ble' or r.get('uid') == self.ble_uid)]
            lg.text = 'solid measured · hatched estimated\ngrey unknown · dashed candidate region'
        elif self.layer == 'coverage':
            counts = {}
            for o in s['obs']:
                counts[tuple(o['cell'])] = counts.get(tuple(o['cell']), 0) + 1
            cv.data = dict((k, {'status': 'measured' if k in counts else 'unknown', 'value': counts.get(k)})
                           for k in twin.cells(s))
            if counts:
                cv.vmin, cv.vmax = 1, max(counts.values())
                lg.lo, lg.hi, lg.unit = '1', str(cv.vmax), 'samples'
            lg.text = '%d%% of cells sampled\ngrey = never measured' % round(100 * twin.coverage(s))
        elif self.layer == 'evidence':
            g = twin.grid(s, 'mag')
            cv.data = g
            cv.regions = twin.candidates(s)
            lg.text = 'cyan measured · amber conflicted · hatched estimated\ngrey unknown · bold box corroborated'
        elif self.layer == 'objects':
            cv.data = dict((k, {'status': 'unknown', 'value': None}) for k in twin.cells(s))
            for ob in twin.objects(s):
                cv.data[ob['cell']] = {'status': 'measured', 'value': None}
                cv.marks[ob['cell']] = ('⚡' if ob['electronic'] else '') + ob['name'][:7]
            cv.color = C['geo']
            lg.text = 'tagged objects and photo labels (on-device, can be wrong)\n⚡ = looks like electronics'
        elif self.layer == 'changes' and self.compare_pair:
            old, new, base = self.compare_pair
            cv.data = dict((k, {'status': 'unknown'}) for k in twin.cells(s))
            cv.data.update(twin.compare(s, old, new, base))
            lg.text = 'pink changed · faint same\nhatched = only one scan covered it'
        for n in s['notes']:
            cv.marks.setdefault(tuple(n['cell']), '✎')
        self.layer_btn.title = '  Layer: %s  ▾' % self.layer_title()
        cv.set_needs_display()
        lg.set_needs_display()

    @log.bg
    def on_layer(self, sender):
        items = [('mag', 'Magnetic field (uT)'), ('ble', 'Bluetooth device…'), ('snd', 'Sound level (dBFS)'),
                 ('lux', 'Illumination (EV)'), ('arl', 'Light, ARKit estimate (lm)'),
                 ('rt', 'Reverberation, echo tests (s)'), ('objects', 'Objects (tagged + photos)'),
                 ('coverage', 'Coverage'),
                 ('evidence', 'Evidence status')]
        if len(self._scans()) >= 2:
            items.append(('changes', 'Changes between scans…'))
        pick = dialogs.list_dialog('Layer', [t for _, t in items])
        if pick is None:
            return
        key = items[[t for _, t in items].index(pick)][0]
        if key == 'ble':
            devs = twin.ble_devices(self.space)
            if not devs:
                console.hud_alert('No Bluetooth devices observed yet', 'error', 1.2)
                return
            labels = ['%s · %d cells · best %d dBm' % (twin.device_label(self.space, u), n, b) for u, _, n, b in devs]
            d = dialogs.list_dialog('Bluetooth device', labels)
            if d is None:
                return
            self.ble_uid = devs[labels.index(d)][0]
        if key == 'changes':
            pair = self._pick_pair()
            if pair is None:
                return
            self.compare_pair = pair
        self._set_layer(key)

    def _scans(self):
        used = set(o['session'] for o in self.space['obs'])
        return [x for x in self.space['sessions'] if x['id'] in used]

    def _pick_pair(self):
        scans = self._scans()
        lab = ['%s · %d samples' % (time.strftime('%b %d %H:%M', time.localtime(x['start'])),
                                     sum(1 for o in self.space['obs'] if o['session'] == x['id'])) for x in scans]
        a = dialogs.list_dialog('Earlier scan', lab[:-1])
        if a is None:
            return None
        rest = lab[lab.index(a) + 1:]
        b = dialogs.list_dialog('Later scan', rest)
        if b is None:
            return None
        base = dialogs.list_dialog('Compare which layer?', ['Magnetic field', 'Sound level', 'Illumination'])
        if base is None:
            return None
        return (scans[lab.index(a)]['id'], scans[lab.index(b)]['id'],
                {'Magnetic field': 'mag', 'Sound level': 'snd', 'Illumination': 'lux'}[base])

    @on_main_thread
    def _set_layer(self, key):
        self.layer = key
        self.paint()
        self.after_layer()

    def after_layer(self):
        pass


# ---- explorer ----
@log.instrument
class SpaceView(_GridScreen):
    def __init__(self, library, space):
        super().__init__()
        self.library = library
        self.setup(space)
        self.name = space['name']
        self.survey_btn = _btn('Survey', self.on_survey, fg=C['bg'], bg=C['geo'], size=15)
        self.inspector = ui.TextView()
        self.inspector.editable = False
        self.inspector.background_color = C['panel']
        self.inspector.text_color = C['text']
        self.inspector.font = ('<system>', 13)
        self.inspector.corner_radius = 10
        self.btns = [_btn('Insights', self.on_insights), _btn('3D', self.on_3d), _btn('Note', self.on_note),
                     _btn('Export', self.on_export)]
        for v in [self.survey_btn, self.inspector] + self.btns:
            self.add_subview(v)
        self.selected = None
        self.watch = Ticker(0.5, close_offscreen_surveys, self)
        self.watch.start()
        self.paint()
        self.inspector.text = self.overview()

    def layout(self):
        W, H, p = self.width, self.height, 8
        self.layer_btn.frame = (p, p, W - 3 * p - 92, 36)
        self.survey_btn.frame = (W - p - 92, p, 92, 36)
        gh = min(W - 2 * p, H * 0.5)
        self.canvas.frame = (p, 52, W - 2 * p, gh)
        y = 52 + gh + 4
        self.legend.frame = (p, y, W - 2 * p, 30)
        y += 34
        bh = 40
        self.inspector.frame = (p, y, W - 2 * p, max(60, H - y - bh - 2 * p))
        bw = (W - (len(self.btns) + 1) * p) / float(len(self.btns))
        for i, b in enumerate(self.btns):
            b.frame = (p + i * (bw + p), H - p - bh, bw, bh)

    def overview(self):
        s = self.space
        lines = ['%s · %.1f × %.1f m grid, %.2g m cells' % (s['name'], s['w'], s['d'], s['cell']),
                 '%d samples in %d scan(s) · %d%% covered · layers: %s' % (
                     len(s['obs']), len(self._scans()), round(100 * twin.coverage(s)),
                     ', '.join(twin.layers_present(s)) or 'none yet'),
                 geometry_line(s),
                 '', 'Tap a cell to inspect it. Insights lists what the twin can answer; Survey adds samples.']
        if not s['obs']:
            lines.append('\nNo samples yet: tap Survey, stand in the room, tap the cell you are on.')
        return '\n'.join(lines)

    def refresh(self):
        self.canvas.selected = self.selected
        self.paint()
        self.inspector.text = self.inspect(self.selected) if self.selected else self.overview()
        if self.library is not None:
            self.library.refresh_main()

    def cell_tapped(self, cell):
        self.selected = None if cell == self.selected else cell
        self.canvas.highlight = set()
        self.refresh()

    def after_layer(self):
        self.refresh()

    def inspect(self, cell):
        """What is known about one cell, separating observations from inferences."""
        s = self.space
        x, y = (cell[0] + 0.5) * s['cell'], (cell[1] + 0.5) * s['cell']
        out = ['%s  (x %.2f m, y %.2f m)' % (twin.cell_name(cell), x, y), '']
        for layer in ('mag', 'snd', 'lux', 'arl', 'rt'):
            spec = twin.LAYERS[layer]
            g = twin.grid(s, layer)[cell]
            if layer in ('arl', 'rt') and g['status'] == 'unknown':
                continue  # only shown for spaces surveyed in AR mode / with echo tests
            if g['status'] == 'unknown':
                out.append('%s: unknown (not measured here or nearby)' % spec['name'])
                continue
            v = spec['fmt'] % g['value']
            if g['status'] == 'estimated':
                out.append('%s: ~%s %s  ESTIMATED from neighbours, not measured' % (spec['name'], v, spec['unit']))
            else:
                when = time.strftime('%b %d %H:%M', time.localtime(g['t']))
                out.append('%s: %s %s ±%s  %s · %d sample(s), %d visit(s) · %s%s' % (
                    spec['name'], v, spec['unit'], spec['fmt'] % g['sd'], g['status'].upper(), g['n'], g['visits'],
                    when, '' if g['quality'] == 'good' else ' · quality %s (moving/not flat)' % g['quality']))
        here = [o for o in s['obs'] if tuple(o['cell']) == cell]
        ble = {}
        for o in here:
            for uid, d in (o.get('ble') or {}).items():
                ble.setdefault(uid, []).append(d['rssi'])
        if ble:
            top = sorted(ble.items(), key=lambda kv: -max(kv[1]))[:5]
            out.append('Bluetooth heard here (RSSI is not distance): ' + '; '.join(
                '%s %d dBm' % (twin.device_label(s, u), max(v)) for u, v in top))
        for o in here:
            when = time.strftime('%b %d %H:%M', time.localtime(o['t']))
            if o.get('rt'):
                out += ['Echo test (%s):' % when] + ['  • ' + x for x in twin.echo_lines(s, o)]
            if o.get('flash'):
                f = o['flash']
                out.append('Flashlight test (%s): %d -> %d lm (+%d)%s. ESTIMATED: a strong response means near or '
                           'bright surfaces or a dark room; it is not a material identification.' % (
                               when, f['off'], f['on'], f['gain'], '' if f['reliable'] else ', room light drifted'))
            if o.get('baro'):
                out.append('Barometer (%s): %.2f kPa, %+.2f m relative height' % (when, o['baro']['kpa'],
                                                                                    o['baro']['rel']))
        mags = [o['mag'] for o in here if o.get('mag')]
        if mags and mags[-1].get('acc', 2) < 1:
            out.append('Magnetometer calibration was low: wave the phone in a figure-8 and resample.')
        obs = [ob for ob in twin.objects(s) if ob['cell'] == cell]
        for ob in obs:
            if not ob.get('placed'):
                out.append('Photo: %s (on-device labels; editable as a note)%s' % (
                    ', '.join('%s %d%%' % (l, round(c * 100)) for l, c in ob['labels'][:4]),
                    ' · looks like electronics' if ob['electronic'] else ''))
                continue
            ev = twin.object_evidence(s, ob)
            out += ['', '%s — visible object%s' % (ob['name'], ' (electronics)' if ob['electronic'] else ''),
                    'Observed:'] + ['  • ' + f for f in ev['facts']] + \
                   ['Inferred (not proof):'] + ['  • ' + f for f in ev['inferred']] + \
                   ['  ' + ev['verify'], '  Tagged %s. Rename or delete with Note.' % time.strftime(
                       '%b %d %H:%M', time.localtime(ob['t']))]
        for reg in twin.candidates(s):
            if cell in reg['cells']:
                out += ['', '%s — %s' % (reg['label'], reg['status'].upper()),
                        '  %s.' % reg['detail'],
                        '  Evidence from: %s.%s' % (', '.join(reg['support']),
                                                    ' Nearby objects: %s.' % ', '.join(reg['objects'])
                                                    if reg.get('objects') else ''),
                        '  Co-location suggests an association; it does not establish identity.']
                if reg['open']:
                    out.append('  Not bounded: the source may lie in unsampled cells next to it.')
        for n in s['notes']:
            if tuple(n['cell']) == cell:
                out.append('Note (%s): %s' % (time.strftime('%b %d', time.localtime(n['t'])), n['text']))
        if not here:
            out.append('\nNo observation on this cell. Survey it to replace estimates with measurements.')
        return '\n'.join(out)

    @log.bg
    def on_insights(self, sender):
        items = twin.insights(self.space)
        labels = ['[%s] %s' % (i['status'], i['title']) for i in items]
        pick = dialogs.list_dialog('What the twin can answer', labels)
        if pick is not None:
            self._show_insight(items[labels.index(pick)])

    @on_main_thread
    def _show_insight(self, item):
        self.selected = None
        self.canvas.highlight = set(tuple(c) for c in item['cells'])
        self.canvas.selected = None
        self.paint()
        self.inspector.text = '%s — %s\n\n%s\n\nHighlighted: %s' % (
            item['title'], item['status'].upper(), item['detail'],
            ', '.join(twin.cell_name(c) for c in item['cells'][:30]) or 'nothing to highlight')

    @log.bg
    def on_note(self, sender):
        if self.selected is None:
            console.hud_alert('Tap a cell first', 'error', 1)
            return
        placed = [ob for ob in self.space.get('objects', []) if tuple(ob['cell']) == self.selected]
        if placed:
            opts = ['Add a note'] + ['Rename %s' % (ob['label'] or 'object') for ob in placed] + \
                   ['Delete %s' % (ob['label'] or 'object') for ob in placed]
            pick = dialogs.list_dialog(twin.cell_name(self.selected), opts)
            if pick is None:
                return
            i = opts.index(pick)
            if i > 0:
                ob = placed[(i - 1) % len(placed)]
                if i <= len(placed):
                    try:
                        name = console.input_alert('Rename', 'The classifier\'s guesses are kept as evidence.',
                                                   ob['label'] or '', 'Save').strip()
                    except KeyboardInterrupt:
                        return
                    if name:
                        self._edit_object(ob['id'], name)
                else:
                    self._edit_object(ob['id'], None)
                return
        try:
            text = console.input_alert('Note at %s' % twin.cell_name(self.selected),
                                       'Annotations never overwrite observations.', '', 'Save').strip()
        except KeyboardInterrupt:
            return
        if text:
            self._add_note(text)

    @on_main_thread
    def _edit_object(self, oid, name):
        objs = self.space.get('objects', [])
        for ob in list(objs):
            if ob['id'] == oid:
                if name is None:
                    objs.remove(ob)
                    _log.info('object %s deleted', oid)
                else:
                    ob['label'] = name
                    _log.info('object %s renamed', oid)
        save_space(self.space)
        self.refresh()

    @on_main_thread
    def _add_note(self, text):
        self.space['notes'].append({'cell': list(self.selected), 'text': text, 't': time.time()})
        save_space(self.space)
        self.refresh()

    @log.bg
    def on_export(self, sender):
        opts = ['Full twin (JSON: observations, evidence, notes)', 'Observations only (CSV)']
        pick = dialogs.list_dialog('Export', opts)
        if pick is None:
            return
        base = ''.join(ch if ch.isalnum() else '_' for ch in self.space['name']) or 'twin'
        if pick == opts[0]:
            path = _path('export', base + '.omnitwin.json')
            with open(path, 'w') as f:
                json.dump(twin.export(self.space), f, indent=1)
        else:
            path = _path('export', base + '.csv')
            with open(path, 'w') as f:
                f.write(twin.export_csv(self.space))
        from ptlib import savefile
        savefile.save(path)

    def on_survey(self, sender):
        self.navigation_view.push_view(SurveyView(self, self.space))

    def on_3d(self, sender):
        from ptlib import scene3d
        if not scene3d.available():
            console.hud_alert('SceneKit is not available', 'error', 1.5)
            return
        self.navigation_view.push_view(TwinViewer(self.space, self.layer, self.ble_uid))


@log.instrument
class TwinViewer(_GridScreen):
    """Orbit / pan / pinch around the twin in 3D (SceneKit). Same layers and evidence rules as 2D."""

    def __init__(self, space, layer='mag', ble_uid=None):
        super().__init__()
        self.setup(space)
        self.name = '3D view'
        self.layer, self.ble_uid = layer if layer not in ('objects', 'changes') else 'mag', ble_uid
        self.show = {'walls': True, 'samples': True}
        self.canvas.hidden = True  # the 2D grid is not used here; the layer button and legend are
        self.host = ui.View(background_color=C['bg'])
        self.host.corner_radius = 10
        self.notes = theme.label('', 11, C['muted'], align=ui.ALIGN_LEFT, lines=0)
        for v in (self.host, self.notes):
            self.add_subview(v)
        self.right_button_items = [ui.ButtonItem(title='Samples', action=lambda s: self.toggle('samples')),
                                   ui.ButtonItem(title='Walls', action=lambda s: self.toggle('walls'))]
        from ptlib import scene3d
        self.scene = scene3d.Scene3D(self.host, C['bg'])
        self.started = False
        self.watch = Ticker(0.3, self.tick, self)
        self.watch.start()

    def layout(self):
        W, H, p = self.width, self.height, 8
        self.layer_btn.frame = (p, p, W - 2 * p, 36)
        self.host.frame = (p, 52, W - 2 * p, H - 52 - 104)
        self.legend.frame = (p, H - 98, W - 2 * p, 30)
        self.notes.frame = (p + 2, H - 66, W - 2 * p - 4, 62)

    def tick(self):
        if not self.started and self.host.width > 0:
            self.started = True
            if self.scene.start():
                self.redraw()
            else:
                self.notes.text = '3D view unavailable: %s' % self.scene.error
        close_offscreen_surveys()

    def toggle(self, what):
        self.show[what] = not self.show[what]
        console.hud_alert('%s %s' % (what.title(), 'shown' if self.show[what] else 'hidden'), 'success', 0.8)
        self.redraw()

    def after_layer(self):
        if self.layer in ('objects', 'changes'):
            console.hud_alert('That layer is 2D only', 'error', 1.2)
            self.layer = 'mag'
        self.redraw()

    def redraw(self):
        from ptlib import twin3d
        self.paint()  # updates the layer button and legend
        spec = twin3d.scene_spec(self.space, self.layer, C, self.ble_uid, self.show['walls'], self.show['samples'])
        self.scene.render(spec)
        self.notes.text = ' '.join(spec['notes']) + '  One finger orbits, two pan, pinch zooms.'

    def cell_tapped(self, cell):
        pass

    def stop(self):
        self.watch.stop()
        self.scene.stop()


def geometry_line(s):
    g = s.get('geo')
    if not g:
        return 'Geometry: grid entered by hand (no walls measured).'
    seen = [k for k, v in g['sides'].items() if v == 'measured']
    est = [k for k, v in g['sides'].items() if v == 'estimated']
    corners = 'marked corners' in g.get('source', '')
    bits = ['Geometry from ARKit: %.2f × %.2f m' % (g['w'], g['d']),
            'walls measured on %s%s' % (', '.join(seen) or 'no side', ' (marked corners)' if corners else '')]
    if est:
        bits.append('%s only estimated%s' % (', '.join(est), ' (assumed rectangular)' if corners else
                                             ' from the floor'))
    if g.get('height'):
        bits.append('ceiling %.2f m' % g['height'])
    if g.get('floor_area'):
        bits.append('floor %s %.1f m²' % ('area' if corners else 'seen', g['floor_area']))
    return ' · '.join(bits)


class Crosshair(ui.View):
    """A + over the middle of the camera view, and what it points at."""

    def __init__(self):
        super().__init__()
        self.touch_enabled = False
        self.background_color = None
        self.ok = False
        self.text = ''

    def draw(self):
        cx, cy = self.width / 2.0, self.height / 2.0
        col = C['ok'] if self.ok else C['warn']
        for w, c in ((4, (0, 0, 0, 0.5)), (2, col)):
            ui.set_color(c)
            p = ui.Path()
            p.line_width = w
            p.move_to(cx - 14, cy)
            p.line_to(cx + 14, cy)
            p.move_to(cx, cy - 14)
            p.line_to(cx, cy + 14)
            p.stroke()
        if self.text:
            r = (4, cy + 18, self.width - 8, 18)
            ui.set_color((0, 0, 0, 0.55))
            ui.Path.rounded_rect(self.width / 2.0 - 110, cy + 17, 220, 20, 6).fill()
            ui.draw_string(self.text, rect=r, font=(theme.MONO, 11), color=col, alignment=ui.ALIGN_CENTER)


# ---- survey ----
@log.instrument
class SurveyView(_GridScreen):
    """Guided sampling. Modes:
    grid  - no AR: tap the cell you stand on.
    scan  - new space from AR: walls come from marked floor corners and from ARKit's planes
            when it finds any; 'Use this room' fixes the grid.
    align - saved room, new AR session: propose where you are, you confirm (or align at A1).
    track - AR pose known in room coordinates: your cell is selected automatically."""

    def __init__(self, explorer, space, scan=False):
        super().__init__()
        self.explorer = explorer
        self.setup(space)
        self.name = 'Scan room' if scan else 'Survey'
        prefs = storage.load(APP, 'prefs.json', {}) or {}
        self.enabled = dict({'mag': True, 'ble': True, 'snd': True, 'lux': True}, **prefs.get('enabled', {}))
        self.ar = None
        self.ar_host = None
        if prefs.get('ar') is False and prefs.get('baro') is False and not prefs.get('ar_restored'):
            # one crash used to switch off both; it was the barometer (fixed): AR back on, once
            prefs.update(ar=True, ar_restored=True)
            storage.save(APP, 'prefs.json', prefs)
            _log.warning('AR re-enabled: it was switched off together with the barometer by one crash')
        crashed = log.previous_session_crashed()
        if prefs.get('baro_live') and crashed:
            # the newest native piece is the likeliest culprit: switch off only the barometer
            prefs.update(baro=False, baro_live=False, ar_live=False)
            storage.save(APP, 'prefs.json', prefs)
            _log.warning('barometer disabled: previous session crashed while it ran (AR left on)')
            console.hud_alert('Barometer turned off: the last session crashed while it ran (ⓘ to turn on)',
                              'error', 3)
        elif prefs.get('ar_live') and crashed:
            # the app died while AR was running: don't walk into the same native crash again
            prefs.update(ar=False, ar_live=False)
            storage.save(APP, 'prefs.json', prefs)
            _log.warning('AR disabled: previous session crashed while AR was running')
            console.hud_alert('AR turned off: the last session crashed while it ran (turn it on in ⓘ)', 'error', 3)
        self.use_baro = prefs.get('baro', True)
        use_ar = (scan or space.get('geo')) and prefs.get('ar', True)
        try:
            from ptlib import arkit
            use_ar = use_ar and arkit.supported()
        except Exception:
            _log.exception('ARKit module unavailable')
            use_ar = False
        if use_ar:
            if True:
                self.ar_host = ui.View(background_color='black')
                self.ar_host.corner_radius = 10
                self.add_subview(self.ar_host)
                self.ar = arkit.ARScanner(self.ar_host)
        self.mode = 'scan' if (scan and self.ar) else ('align' if self.ar else 'grid')
        self.sensors = Sensors(self.enabled, ar=self.ar is not None, baro=self.use_baro)
        self.sensors.start(defer_ble=self.mode in ('scan', 'align'))
        if self.ar is not None:
            self.sensors.caps['ar'] = 'starting'
        self.session = twin.new_session(space, self.sensors.caps)
        self.sampler = None
        self.selected = None
        self.last_cell = None
        self.tf = None              # AR world -> room frame
        self.room = None            # live room from the scan
        self.cands, self.cand_i = [], 0
        self.track = 'off'
        self.track_reason = ''
        self.corners = []           # floor corners marked this session, AR world (x, z)
        self.floor_y = None         # lowest floor height seen this session (ARKit drops planes)
        self.seen_planes = {}       # every plane ARKit reported this session, latest shape
        self.aim = (None, '')
        self.hit_broken = False
        self.ray = None             # (camera position, view direction) from the last snapshot
        self.last_pos = None
        self.resets = 0
        self.floor_best = 0.0       # area of the plane the floor height came from
        self.marks_key = None
        self.reg_key = None
        self.last_tick = None
        self.slow_logged = {}
        self.map_big = False        # AR: minimap (False) or the full grid over the camera
        self.overlay_dirty = True   # the twin drawn into the camera view needs redrawing
        self.overlay_at = 0.0
        self.overlay_key = None
        self.floor_assumed = False
        self.ticks = 0
        self.errors = {}
        self.logged = set()
        self.last_logged = {}
        self.shown = False          # set by the first tick, which only runs on screen
        self.offscreen_checks = 0
        self.ar_status = 'not started' if self.ar is not None else ''
        self.ar_started = time.time()
        self.chips = {}
        for key, label in (('mag', 'MAG'), ('ble', 'BLE'), ('snd', 'MIC'), ('lux', 'LIGHT')):
            b = _btn(label, lambda s, k=key: self.on_chip(k), size=12)
            self.chips[key] = b
            self.add_subview(b)
        self.info_btn = _btn('ⓘ', self.on_info, size=15)
        self.tests_btn = _btn('Tests', self.on_tests, size=12)
        self.live = theme.label('', 12, C['text'], mono=True, align=ui.ALIGN_LEFT)
        self.guide = theme.label('', 13, C['geo'], align=ui.ALIGN_LEFT, lines=2)
        self.sample_btn = _btn('Tap the cell you are standing on', self.on_sample, fg=C['bg'], bg=C['geo'], size=16)
        self.photo_btn = _btn('Photo', self.on_photo)
        self.finish_btn = _btn('Finish', self.on_finish)
        self.yes_btn = _btn('Yes, I am here', self.on_yes, fg=C['bg'], bg=C['ok'], size=14)
        self.next_btn = _btn('Other place', self.on_next, size=14)
        self.a1_btn = _btn('Align at A1', self.on_a1, size=14)
        self.mark_btn = _btn('Mark corner', self.on_mark, fg=C['bg'], bg=C['geo'], size=15)
        self.undo_btn = _btn('Undo', self.on_undo, size=14)
        self.use_btn = _btn('Use room', self.on_sample, size=14)
        self.cross = Crosshair()
        for v in (self.info_btn, self.tests_btn, self.live, self.guide, self.sample_btn, self.photo_btn, self.finish_btn,
                  self.yes_btn, self.next_btn, self.a1_btn, self.mark_btn, self.undo_btn, self.use_btn):
            self.add_subview(v)
        self.nav = theme.label('', 17, C['geo'], align=ui.ALIGN_CENTER)
        self.nav.hidden = True
        self.add_subview(self.nav)
        if self.ar_host is not None:
            self.ar_host.send_to_back()     # full screen: everything else floats over the camera
            for lbl in (self.guide, self.live, self.nav):
                lbl.background_color = (0, 0, 0, 0.5)
                lbl.corner_radius = 8
            self.add_subview(self.cross)  # added after the camera host, so it draws on top
        self.ticker = Ticker(0.1, self.tick, self)
        self.ticker.start()
        _surveys.add(self)
        self._set_mode(self.mode)
        self.paint()
        self.refresh_chips()

    def layout(self):
        W, H, p = self.width, self.height, 8
        self.layer_btn.frame = (p, p, W - 2 * p, 32)
        cw = (W - 7 * p - 40 - 52) / 4.0
        for i, k in enumerate(('mag', 'ble', 'snd', 'lux')):
            self.chips[k].frame = (p + i * (cw + p), 46, cw, 30)
        self.tests_btn.frame = (W - 2 * p - 40 - 52, 46, 52, 30)
        self.info_btn.frame = (W - p - 40, 46, 40, 30)
        by = H - 2 * p - 48 - 40
        if self.ar_host is not None:
            # the camera is the screen; the twin is drawn into it; the grid is a minimap
            self.ar_host.frame = self.cross.frame = (0, 0, W, H)
            self.guide.frame = (p, 84, W - 2 * p, 40)
            self.live.frame = (p, 126, W - 2 * p, 18)
            self.nav.frame = (p, 148, W - 2 * p, 34)
            if self.map_big:
                self.canvas.frame = (p, 186, W - 2 * p, by - 186 - 40)
                self.legend.frame = (p, by - 36, W - 2 * p, 30)
            else:
                m = min(150, W * 0.4)
                self.canvas.frame = (p, by - p - m, m, m)
                self.legend.frame = (p, by - p - m, 0, 0)
            self.legend.hidden = not self.map_big
        else:
            y = 84
            bottom = 3 * p + 48 + 40
            gh = max(130, min(W - 2 * p, H - y - bottom - 82))
            self.canvas.frame = (p, y, W - 2 * p, gh)
            y += gh + 2
            self.legend.frame = (p, y, W - 2 * p, 30)
            self.live.frame = (p + 2, y + 30, W - 2 * p, 16)
            self.guide.frame = (p + 2, y + 46, W - 2 * p, 34)
        by = H - 2 * p - 48 - 40
        self.sample_btn.frame = (p, by, W - 2 * p, 48)
        third = (W - 4 * p) / 3.0
        for i, b in enumerate((self.yes_btn, self.next_btn, self.a1_btn)):
            b.frame = (p + i * (third + p), by, third, 48)
        half = (W - 3 * p) / 2.0
        self.photo_btn.frame = (p, H - p - 40, half, 40)
        self.finish_btn.frame = (2 * p + half, H - p - 40, half, 40)
        if self.mode == 'scan':     # [Mark corner     ][Undo][Use room]
            u = (W - 4 * p) * 0.2
            self.mark_btn.frame = (p, by, W - 4 * p - 2.5 * u, 48)
            self.undo_btn.frame = (W - 2 * p - 2.5 * u - p, by, u, 48)
            self.use_btn.frame = (W - p - 1.5 * u, by, 1.5 * u, 48)
        else:                       # align: corners help find the saved room; Photo is not needed yet
            self.mark_btn.frame = (p, H - p - 40, half * 0.68, 40)
            self.undo_btn.frame = (p + half * 0.68 + p / 2.0, H - p - 40, half * 0.32 - p / 2.0, 40)

    def _set_mode(self, mode):
        self.mode = mode
        if mode in ('track', 'grid') and getattr(self, 'sensors', None) is not None:
            self.sensors.start_ble()  # paused while the room was scanned or found
        aligning = mode == 'align'
        for b in (self.yes_btn, self.next_btn, self.a1_btn):
            b.hidden = not aligning
        self.sample_btn.hidden = aligning or mode == 'scan'
        corners = mode in ('scan', 'align')
        self.mark_btn.hidden = self.undo_btn.hidden = not corners
        self.use_btn.hidden = mode != 'scan'
        self.photo_btn.hidden = aligning
        self.tests_btn.hidden = mode in ('scan', 'align')
        tag = self.ar_host is not None and mode == 'track'
        self.photo_btn.title = 'Tag object' if tag else 'Photo'
        self.cross.hidden = not (corners or tag)
        if tag:
            self.cross.ok, self.cross.text = True, 'aim the + at an object, then Tag object'
            self.cross.set_needs_display()
        self.nav.hidden = not (self.ar_host is not None and mode == 'track')
        self.overlay_dirty = True
        self._corner_titles()
        if mode == 'scan':
            self.guide.text = ('Aim the + at a floor corner and tap Mark corner; go round the room in order. '
                               'Walls ARKit finds by itself are added too.')
        elif mode == 'align':
            self.guide.text = ('Find the saved room: look at two walls that meet, or mark 3 floor corners '
                               'the first scan had.')
        elif mode == 'track':
            self.sample_btn.title = 'Sample where you stand'
            self._suggest()
        else:
            self._suggest()
        if self.width:
            self.layout()

    def _corner_titles(self):
        n = len(self.corners)
        self.mark_btn.title = 'Mark corner %d' % (n + 1) if self.mode == 'scan' else 'Corner %d' % (n + 1)
        self.undo_btn.enabled = n > 0
        if self.mode == 'scan':
            walls = sum(1 for w in (self.room or {}).get('walls', []) if w['side'] != 'inner')
            self.use_btn.title = 'Use room' if self.room is None else 'Use %.1f×%.1f' % (self.room['w'], self.room['d'])
            self.use_btn.background_color = C['ok'] if walls >= 2 else C['panel2']
            self.use_btn.tint_color = C['bg'] if walls >= 2 else C['text']

    def refresh_chips(self):
        for k, b in self.chips.items():
            cap = self.sensors.caps.get('arl' if (k == 'lux' and self.ar) else k, '')
            on = cap == 'ok' or cap == 'starting'
            b.background_color = LAYER_COLOR[k] if on else C['panel2']
            b.tint_color = C['bg'] if on else (C['muted'] if cap.startswith('off') else C['warn'])
            b.title = {'mag': 'MAG', 'ble': 'BLE', 'snd': 'MIC', 'lux': 'AR LIGHT' if self.ar else 'LIGHT'}[k] + (
                '' if on else (' off' if cap.startswith('off') else ' ✕'))

    def _suggest(self):
        cell, msg = twin.suggest(self.space, self.session, self.last_cell)
        self.canvas.suggested = cell
        self.guide.text = ('Suggested %s: ' % twin.cell_name(cell) if cell else '') + msg

    def paint(self):
        super().paint()
        self.overlay_dirty = True

    # ---- live loop ----
    def _log_change(self, key, value, message):
        """Log AR progress only when it changes, so the uploaded log tells the story of a scan."""
        if self.last_logged.get(key) != value:
            self.last_logged[key] = value
            if value not in ('', None):
                _log.info(message)

    def _stage(self, name, fn):
        """Run one part of the loop; a failure there must not stop the others. Each distinct
        error is logged once (with traceback) and shown on screen. Slow stages are logged
        (at most every 30 s each), so a UI freeze shows up in the log with its cause."""
        t0 = time.time()
        try:
            fn()
            dt = time.time() - t0
            if dt > 0.2 and time.time() - self.slow_logged.get(name, 0) > 30:
                self.slow_logged[name] = time.time()
                _log.warning('survey %s took %.2f s (mode %s, %d planes, %d corners)', name, dt, self.mode,
                             len(self.seen_planes), len(self.corners))
        except Exception as e:
            msg = '%s: %s' % (type(e).__name__, e)
            self.errors[name] = msg
            if (name, msg) not in self.logged:  # once per distinct error, not ten times a second
                self.logged.add((name, msg))
                _log.exception('survey %s failed', name)
            if name == 'AR':
                self.ar_status = 'error: %s' % msg
            return False
        return True

    def tick(self):
        s = self.sensors
        if s is None:
            return
        self.ticks += 1
        self.shown = True  # update() only runs while this view is on screen
        if self.ticks == 30 and s.use_baro and s.baro is None:
            s.start_baro()  # a few seconds in, on its own: the log then shows if it is what crashes
        now = time.time()
        if self.last_tick is not None and now - self.last_tick > 1.0 and \
                now - self.slow_logged.get('stall', 0) > 30:
            self.slow_logged['stall'] = now
            _log.warning('UI stall: %.1f s between survey ticks (mode %s)', now - self.last_tick, self.mode)
        self.last_tick = now
        if self.ar is not None:
            self._stage('AR', self._ar_tick)
        self._log_change('status', re.sub(r'\d+', 'N', self.ar_status), 'AR status: %s' % self.ar_status)
        if self.sampler is not None:
            self._stage('sampling', self._sample_tick)
        self._stage('readout', self._readout)
        if self.ticks % 10 == 0:
            self._stage('chips', self.refresh_chips)

    def _sample_tick(self):
        if self.sampler.tick():
            self._finish_sample()
        else:
            self.sample_btn.title = 'Sampling %s… hold still  %d%%' % (
                twin.cell_name(self.selected), round(100 * self.sampler.progress))

    def _readout(self):
        s = self.sensors
        m = s.mag()
        a, gz = s.posture()
        parts = []
        if m:
            parts.append('|B| %.1f uT%s' % (m[3], '' if m[4] >= 1 else ' (calibrate)'))
        parts.append('BLE %d' % s.ble_live())
        b = s.baro.read() if s.baro is not None else None
        if b:
            parts.append('%+.1f m' % b[1])
        if s.meter is not None and s.meter.running:
            r = s.meter.read()
            if r:
                parts.append('EV %.1f' % r['ev'])
        if self.ar is not None or self.ar_status.startswith(('error', 'failed')):
            parts.append('AR: %s' % self.ar_status)
        elif a is not None:
            parts.append(('still' if a < 0.04 else 'moving') + (' · flat' if gz < -0.9 else ' · tilt'))
        others = [k for k in self.errors if k != 'AR']
        if others:
            parts.append('⚠ %s: %s' % (others[0], self.errors[others[0]][:60]))
        self.live.text = '  '.join(parts)

    def _ar_tick(self):
        ar = self.ar
        if ar.view is None:
            if self.ar_host.width <= 0:
                self.ar_status = 'waiting for the camera view to be laid out'
            elif self.ticks % 10 == 1:
                self.ar_status = 'starting'
                _set_pref('ar_live', True)  # cleared on a clean stop; survives a hard crash
                ok = ar.start()
                self.sensors.caps['ar'] = 'ok' if ok else 'unsupported: %s' % ar.error
                self.ar_started = time.time()
                if not ok:
                    self.ar_status = 'failed to start: %s' % ar.error
                    self.ar = None
                    self._set_mode('grid')
                    self.guide.text = 'AR could not start (%s). Tap cells by hand instead.' % ar.error
            return
        if self.ticks % 3 == 0:
            snap = ar.snapshot()  # one main-thread trip for tracking + pose
            self.track, self.track_reason = snap['tracking'], snap['reason']
            self.ray = (snap['pos'], snap['dir']) if snap['pos'] is not None else None
            if self.track == 'starting':
                waited = time.time() - self.ar_started
                cam = ar.camera_permission()
                if cam in ('denied', 'restricted'):
                    self.ar_status = 'camera access %s: Settings › Pythonista › Camera' % cam
                elif waited > 4:
                    self.ar_status = 'no camera frames after %d s (camera %s)' % (waited, cam)
                else:
                    self.ar_status = 'starting camera…'
                return
            self.ar_status = 'tracking %s' % self.track + (' (%s)' % self.track_reason.split(':')[0]
                                                            if self.track_reason else '')
            self.errors.pop('AR', None)
            if self.ray is not None and self._world_reset(self.ray[0]):
                return
            if self.mode in ('scan', 'align'):
                self._update_aim()
            if self.ray is not None and self.tf is not None:
                pos, d = self.ray
                x, z = roomgeo.to_room(self.tf, pos[0], pos[2])
                f = roomgeo.rot((d[0], d[2]), -self.tf['theta'])
                old = self.canvas.me
                self.canvas.me = (x, z, f[0], f[1])
                if old is None or math.hypot(old[0] - x, old[1] - z) > 0.05 or \
                        abs(old[2] - f[0]) + abs(old[3] - f[1]) > 0.1:
                    self.canvas.set_needs_display()  # redraw only when you moved or turned
                cell = roomgeo.cell_of(self.space, (x, z))
                if self.mode == 'track' and self.sampler is None and cell and self.track == 'normal':
                    if cell != self.selected:
                        self.selected = cell
                        self.canvas.selected = cell
                        self.sample_btn.title = 'Sample %s (3 s, hold still)' % twin.cell_name(cell)
                elif self.mode == 'track' and self.sampler is None and self.track != 'normal':
                    self.sample_btn.title = 'Tracking %s: move slowly, show the camera the room' % self.track
        if self.ticks % 3 == 0 and self.mode == 'track':
            self._nav_update()
        if self.ticks % 5 == 0 and self.overlay_dirty and time.time() - self.overlay_at > 1.0:
            self._overlay_update()
        if self.ticks % 20 == 0 and self.mode in ('scan', 'align'):
            planes = ar.planes()
            self._remember(planes)
            v = sum(1 for p in planes if p['align'] == 'v')
            sv = sum(1 for p in self.seen_planes.values() if p['align'] == 'v')
            self._log_change('planes', (v, len(planes) - v, sv, len(self.seen_planes) - sv),
                             'AR planes now: %d vertical, %d horizontal; seen this scan: %d vertical, '
                             '%d horizontal; floor %s' % (
                                 v, len(planes) - v, sv, len(self.seen_planes) - sv,
                                 '%.2f m' % self.floor_y if self.floor_y is not None else 'not found'))
            if self.mode == 'scan':
                self._scan_update()
            else:
                self._align_update(planes)

    def _overlay_update(self):
        """Draw the twin into the camera view: tiles, outline, candidates, the next spot."""
        from ptlib import twin3d
        self.overlay_dirty, self.overlay_at = False, time.time()
        prims = None
        if self.tf is not None and self.mode in ('track', 'align'):
            spec = twin3d.ar_spec(self.space, self.layer, C, self.ble_uid,
                                  suggested=self.canvas.suggested if self.mode == 'track' else None,
                                  outline_only=self.mode == 'align')
            prims = spec['prims']
        floor = self.floor_y
        self.floor_assumed = floor is None and self.ray is not None
        if self.floor_assumed:
            floor = self.ray[0][1] - 1.35  # phone held at chest height: good enough to see the overlay
        key = (self.mode, self.layer, self.ble_uid, len(self.space['obs']), self.canvas.suggested,
               None if self.tf is None else tuple(round(v, 3) for v in (self.tf['theta'], self.tf['ox'], self.tf['oz'])),
               None if floor is None else round(floor, 2), len(self.space.get('objects', [])))
        if key == self.overlay_key:
            return
        self.overlay_key = key
        n = self.ar.show_prims('twin', prims, twin3d.room_to_world(self.tf) if self.tf else None, floor)
        self._log_change('overlay', (self.mode, n > 0), 'AR overlay: %d shapes in the camera view (%s)%s' % (
            n, self.mode, ', floor height assumed' if self.floor_assumed else ''))

    def _nav_update(self):
        """Arrow to the suggested next spot, from where the camera is and which way it faces."""
        from ptlib import twin3d
        cell = self.canvas.suggested
        if self.tf is None or self.ray is None or cell is None:
            text = '' if cell is None else 'Next: %s' % twin.cell_name(cell)
        elif cell == self.selected:
            text = 'You are at %s: hold still and tap Sample' % twin.cell_name(cell)
        else:
            cm = self.space['cell']
            x, z, yaw = twin3d.room_to_world(self.tf)
            rx, rz = (cell[0] + 0.5) * cm, (cell[1] + 0.5) * cm
            c, s_ = math.cos(yaw), math.sin(yaw)
            target = (rx * c + rz * s_ + x, -rx * s_ + rz * c + z)
            arrow, dist, words = twin3d.nav_hint(self.ray[0], self.ray[1], target)
            text = '%s  Next: %s · %.1f m %s' % (arrow, twin.cell_name(cell), dist, words)
        if text != self.nav.text:
            self.nav.text = text

    def _world_reset(self, pos):
        """ARKit sometimes loses its place and restarts its world at the phone's current pose: the
        camera jumps to the new origin. Everything marked in the old world is then meaningless."""
        last, self.last_pos = self.last_pos, pos
        if last is None:
            return False
        jump = math.sqrt(sum((a - b) ** 2 for a, b in zip(pos, last)))
        if not (jump > 0.6 and math.sqrt(sum(a * a for a in pos)) < 0.4):
            return False
        self.resets += 1
        _log.warning('AR world reset %d: camera jumped %.1f m to the new origin; %d corner(s), %d plane(s) dropped',
                     self.resets, jump, len(self.corners), len(self.seen_planes))
        had = len(self.corners)
        self.corners, self.seen_planes, self.floor_y, self.floor_best = [], {}, None, 0.0
        self.marks_key = None
        self._show_marks()
        if self.mode == 'scan':
            self.room, self.tf = None, None
            self._corner_titles()
            self.guide.text = 'AR lost its place and restarted%s. Point at the floor, then mark the corners again.' % (
                ': the %d corner%s marked are gone' % (had, 's' * (had != 1)) if had else '')
        elif self.mode == 'track':
            self.tf, self.canvas.me = None, None
            self._set_mode('align')
            self.guide.text = 'AR lost its place: find the room again (two walls, 3 corners, or Align at A1).'
        console.hud_alert('AR lost its place and restarted', 'error', 2)
        self.paint()
        return True

    def _remember(self, planes):
        """Keep every plane ARKit has shown (it merges and drops anchors). The floor is the
        biggest horizontal plane well below the phone (not a table or a bed), not the lowest:
        one stray low plane must not move it."""
        cam = self.ray[0] if self.ray else None
        for pl in planes:
            self.seen_planes[pl['id']] = pl
            if pl['align'] == 'h' and len(pl['pts']) >= 3:
                y = sum(q[1] for q in pl['pts']) / len(pl['pts'])
                area = roomgeo.poly_area([(q[0], q[2]) for q in pl['pts']])
                if (cam is None or y < cam[1] - 0.9) and area > self.floor_best:
                    self.floor_best, self.floor_y = area, y
        self._show_marks()

    def _show_marks(self):
        """Corners and the walls between them, drawn into the camera view (only when they change)."""
        if self.ar is None or not hasattr(self.ar, 'show_marks'):
            return
        key = (tuple(self.corners), None if self.floor_y is None else round(self.floor_y, 2))
        if key != self.marks_key:
            self.marks_key = key
            try:
                self.ar.show_marks(self.corners, self.floor_y, len(self.corners) >= 4)
            except Exception:
                _log.exception('AR marks could not be drawn')

    def _update_aim(self):
        ray = self.ray
        if ray is None:
            self.aim = (None, 'no camera pose yet')
        else:
            hit = None
            if self.floor_y is None and not self.hit_broken:
                try:
                    hit = self.ar.hit()
                except Exception:  # the floor-plane maths still works without hit tests
                    self.hit_broken = True
                    _log.exception('AR hit test failed; using the floor plane only')
            self.aim = roomgeo.aim_point(ray[0], ray[1], self.floor_y, hit)
            pt, why = self.aim
            if pt is not None and self.floor_y is None and ray[0][1] - pt[1] > 0.9 and ray[1][1] < -0.3:
                self.floor_y = pt[1]  # aimed down at a surface well below the phone: the floor
        pt, why = self.aim
        if self.track != 'normal':
            text, ok = 'tracking %s' % self.track, False
        elif pt is None:
            text, ok = why, False
        else:
            d = math.sqrt(sum((a - b) ** 2 for a, b in zip(pt, ray[0])))
            text, ok = '%s · %.1f m away' % (why, round(d, 1)), True
        if (text, ok) != (self.cross.text, self.cross.ok):
            self.cross.ok, self.cross.text = ok, text
            self.cross.set_needs_display()
        self._log_change('floor', True if self.floor_y is not None else None, 'AR floor found: %s m below the phone' % (
            '%.2f' % (ray[0][1] - self.floor_y) if ray and self.floor_y is not None else '?'))

    def on_mark(self, sender):
        pt, why = self.aim
        if self.track != 'normal':
            console.hud_alert('Tracking %s: %s' % (self.track, self.track_reason or 'move slowly') if
                              self.track == 'limited' else 'AR is still starting', 'error', 1.8)
            return
        if pt is None:
            console.hud_alert('Cannot mark: %s' % why, 'error', 1.6)
            return
        xz = (pt[0], pt[2])
        if self.corners and math.hypot(xz[0] - self.corners[-1][0], xz[1] - self.corners[-1][1]) < 0.3:
            console.hud_alert('That is the last corner again: aim at the next one', 'error', 1.4)
            return
        self.corners.append(xz)
        haptics.tap(0)
        _log.info('AR corner %d marked (%s)', len(self.corners), why)
        self._after_corners()

    def on_undo(self, sender):
        if self.corners:
            self.corners.pop()
            self._after_corners()

    def _after_corners(self):
        n = len(self.corners)
        self._show_marks()
        if self.mode == 'scan':
            self._scan_update()
            nxt = {0: 'Aim the + at a floor corner and tap Mark corner.',
                   1: 'Corner 1 marked. Follow the wall to the next corner and mark it.',
                   2: 'One wall. Mark the next corner: with 3 the room is a rectangle.',
                   3: 'Two walls: the room is assumed rectangular. Mark the 4th corner to measure it, '
                      'or more for an odd shape.'}
            self.guide.text = nxt.get(n, '%d walls (the last corner joins the first). Use room when done.' % n)
        else:
            self._align_update(self.ar.planes() if self.ar is not None else [])
        self._corner_titles()
        self.paint()

    def _corner_planes(self):
        return roomgeo.corner_planes(self.corners, self.floor_y) if len(self.corners) >= 2 else []

    def _scan_update(self):
        seen = list(self.seen_planes.values())
        if len(self.corners) >= 3:
            # the corners you marked ARE the room: ARKit's planes (furniture, stray patches) must
            # not stretch the outline; they still give the ceiling height
            room = roomgeo.build_room(self._corner_planes(), self.floor_y)
            if room is not None:
                lv = roomgeo.build_room([p for p in seen if p['align'] == 'h'], self.floor_y)
                room['height'] = lv['height'] if lv else None
                if len(self.corners) >= 4:
                    tfc = roomgeo.make_transform(room['theta'], *room['origin'])
                    room['floor'] = [[roomgeo.to_room(tfc, x, z) for x, z in self.corners]]
                    room['floor_area'] = roomgeo.poly_area(room['floor'][0])
        else:
            room = roomgeo.build_room(seen + self._corner_planes(), self.floor_y)
        if room is None or room['w'] < 0.5 or room['d'] < 0.5:
            return
        self.room = room
        walls = sum(1 for w in room['walls'] if w['side'] != 'inner')
        self._log_change('room', (walls, round(room['w'], 1), round(room['d'], 1)),
                         'AR room: %.1f x %.1f m, %d walls, sides %s' % (room['w'], room['d'], walls, room['sides']))
        sp, cm = self.space, self.space['cell']
        sp['w'], sp['d'] = room['w'], room['d']
        sp['cols'], sp['rows'] = max(1, int(math.ceil(room['w'] / cm))), max(1, int(math.ceil(room['d'] / cm)))
        sp['geo'] = room
        self.tf = roomgeo.make_transform(room['theta'], *room['origin'])
        walls = sum(1 for w in room['walls'] if w['side'] != 'inner')
        self._corner_titles()
        if not self.corners:
            self.guide.text = geometry_line(sp).replace('Geometry from ARKit: ', 'So far: ')
        self.paint()

    def _align_update(self, planes):
        key = (tuple(sorted((p['id'], len(p['pts'])) for p in planes if p['align'] == 'v')), tuple(self.corners))
        if key == self.reg_key:
            return  # nothing new to match: registration is the heaviest maths in the app
        self.reg_key = key
        reg = roomgeo.register(self.space['geo'], list(planes) + self._corner_planes())
        self._log_change('align', (reg['confidence'], len(reg['candidates'])), 'AR align: %s, %d candidate(s): %s' % (
            reg['confidence'], len(reg['candidates']), reg['note']))
        self.cands = reg['candidates']
        self.cand_i = min(self.cand_i, max(0, len(self.cands) - 1))
        self.overlay_dirty = True  # show the saved outline where this placement puts it
        if self.cands:
            self.tf = self.cands[self.cand_i]
            pos = self.ray[0] if self.ray else None
            where = roomgeo.cell_of(self.space, roomgeo.to_room(self.tf, pos[0], pos[2])) if pos else None
            self.yes_btn.title = 'Yes, I am at %s' % (twin.cell_name(where) if where else '?')
            self.guide.text = reg['note'] + (' (%d of %d)' % (self.cand_i + 1, len(self.cands))
                                             if len(self.cands) > 1 else '')
        else:
            self.tf = None
            self.canvas.me = None
            self.guide.text = reg['note']

    # ---- alignment ----
    def on_yes(self, sender):
        if self.tf is None:
            console.hud_alert('No placement yet: look at two walls that meet, or use Align at A1', 'error', 1.6)
            return
        self.session['align'] = {'method': 'walls', 'tf': self.tf}
        self._set_mode('track')

    def on_next(self, sender):
        if len(self.cands) > 1:
            self.cand_i = (self.cand_i + 1) % len(self.cands)
            self.tf = self.cands[self.cand_i]
            self.overlay_dirty = True
        else:
            console.hud_alert('No other placement fits', 'error', 1.2)

    def on_a1(self, sender):
        pose = self.ar.pose() if self.ar is not None else None
        if pose is None:
            console.hud_alert('AR is not tracking yet', 'error', 1.2)
            return
        self.tf = roomgeo.pose_transform(pose[0], pose[2], pose[3], pose[4], self.space['cell'])
        self.session['align'] = {'method': 'manual A1', 'tf': self.tf}
        console.hud_alert('Aligned: you are at A1, facing along row 1', 'success', 1.4)
        self._set_mode('track')

    # ---- sampling ----
    def cell_tapped(self, cell):
        if self.ar_host is not None and self.mode in ('scan', 'align', 'track'):
            self.map_big = not self.map_big  # AR picks your cell itself: a tap resizes the map
            self.layout()
            self.canvas.set_needs_display()
            return
        if self.sampler is not None or self.mode in ('scan', 'align'):
            return
        self.selected = cell
        self.canvas.selected = cell
        hint = '3 s, hold still' if self.ar else '3 s: hold still, flat, screen up'
        self.sample_btn.title = 'Sample %s (%s)' % (twin.cell_name(cell), hint)
        self.canvas.set_needs_display()

    def on_sample(self, sender):
        if self.mode == 'scan':
            return self._use_room()
        if self.selected is None:
            console.hud_alert('Tap the cell you are standing on first' if not self.ar else
                              'Waiting for your position', 'error', 1.2)
            return
        if self.sampler is None and self.sensors is not None:
            haptics.tap(0)
            self.sampler = Sampler(self.sensors, self.ar)

    def _use_room(self):
        if self.room is None:
            console.hud_alert('No walls or floor yet: keep scanning', 'error', 1.4)
            return
        self.space.pop('pending', None)
        self.session['align'] = {'method': 'scan', 'tf': self.tf}
        save_space(self.space)
        haptics.tap(1)
        console.hud_alert('Room saved: %.1f × %.1f m' % (self.room['w'], self.room['d']), 'success', 1.4)
        self._set_mode('track')
        self.paint()

    def _finish_sample(self):
        res = self.sampler.result(self.space)
        self.sampler = None
        if self.canvas.me is not None and self.mode == 'track':
            res['pos'] = [round(self.canvas.me[0], 2), round(self.canvas.me[1], 2)]  # metres in the room
        twin.add_observation(self.space, self.session, self.selected, res)
        self.session['caps'] = dict(self.sensors.caps)
        save_space(self.space)
        haptics.tap(1)
        warn = []
        if not res.get('still'):
            warn.append('you were moving')
        if res.get('flat') is False:
            warn.append('phone not flat')
        console.hud_alert('Sampled %s%s' % (twin.cell_name(self.selected), ' (%s)' % ', '.join(warn) if warn else ''),
                          'success' if not warn else 'error', 1.0)
        self.last_cell = self.selected
        self.sample_btn.title = 'Sampled %s · %s' % (twin.cell_name(self.selected),
                                                     'walk on' if self.ar else 'tap the next cell')
        self._suggest()
        self.paint()

    # ---- controls ----
    def on_chip(self, key):
        self.enabled[key] = not self.enabled.get(key, True)
        prefs = storage.load(APP, 'prefs.json', {}) or {}
        prefs['enabled'] = self.enabled
        storage.save(APP, 'prefs.json', prefs)
        console.hud_alert('%s %s (applies to the next survey)' % (key.upper(), 'on' if self.enabled[key] else 'off'),
                          'success', 1.2)

    @log.bg
    def on_info(self, sender):
        caps = self.sensors.caps if self.sensors else {}
        lines = []
        rows = [('mag', 'Magnetic field: |B| and vector in uT. A disturbance is not proof of a device.'),
                ('ble', 'Bluetooth: signal strength of advertising devices. Not distance, not exact position.'),
                ('snd', 'Microphone: relative level only (dBFS), audio deleted after each sample.')]
        if self.ar is not None:
            rows += [('ar', 'ARKit: walls and floor as planes, your position. Plane edges are partial.'),
                     ('arl', 'ARKit light estimate (lumens, 1000 = neutral). Not the same unit as EV.')]
        else:
            rows.append(('lux', 'Front camera exposure -> EV. Depends on where the lens points: keep it flat.'))
        rows += [('baro', 'Barometer: pressure and relative height per sample (multi-level context). Weather '
                          'drifts it; compare within one survey only.')]
        for k, what in rows:
            lines.append('%s\n   status: %s' % (what, caps.get(k, '?')))
        lines.append('\nTests (button, on demand): Echo test plays three short chirps from the speaker and '
                     'records 2 s (deleted after analysis) for reverberation and reflection distances; '
                     'Flashlight test turns the torch on for about a second (AR mode).')
        lines.append('\nNot measured by this version:')
        for name, why in UNSUPPORTED:
            lines.append('%s: %s' % (name, why))
        prefs = storage.load(APP, 'prefs.json', {}) or {}
        ar_on, baro_on = prefs.get('ar', True), prefs.get('baro', True)
        try:
            pick = console.alert('Sensors', '\n'.join(lines), 'OK', 'Turn AR %s' % ('off' if ar_on else 'on'),
                                 'Turn barometer %s' % ('off' if baro_on else 'on'), hide_cancel_button=True)
        except KeyboardInterrupt:
            return
        if pick == 2:
            _set_pref('ar', not ar_on)
            console.hud_alert('AR %s for the next survey' % ('off' if ar_on else 'on'), 'success', 1.5)
        elif pick == 3:
            _set_pref('baro', not baro_on)
            console.hud_alert('Barometer %s for the next survey' % ('off' if baro_on else 'on'), 'success', 1.5)

    @log.bg
    def on_tests(self, sender):
        if self.sampler is not None:
            console.hud_alert('Wait for the sample to finish', 'error', 1)
            return
        if self.selected is None:
            console.hud_alert('Stand on (or tap) the cell you are in first', 'error', 1.2)
            return
        opts = ['Echo test: 3 chirps from the speaker (2 s)', 'Flashlight test: torch on ~1 s (AR)']
        pick = dialogs.list_dialog('Test at %s' % twin.cell_name(self.selected), opts)
        if pick is None:
            return
        if pick == opts[0]:
            self.run_echo()
        else:
            self.run_flash()

    def _where(self):
        """Room position (x, z) and phone height above the floor, when AR knows them."""
        me = self.canvas.me if self.ar is not None and self.tf is not None else None
        h = None
        if me is not None and self.ray is not None and self.floor_y is not None:
            h = round(self.ray[0][1] - self.floor_y, 2)
        return ([round(me[0], 2), round(me[1], 2)] if me else None), h

    def run_echo(self):
        from ptlib import extrasense
        cell = self.selected
        pos, h = self._where()
        console.hud_alert('Chirping: hold the phone still, screen up, away from your body', 'success', 1.0)
        _log.info('echo test at %s (speaker chirps, recording deleted after analysis)', twin.cell_name(cell))
        try:
            res = extrasense.echo_test(_path('tmp'))
        except Exception as e:
            _log.exception('echo test failed')
            console.hud_alert('Echo test failed: %s' % e, 'error', 2)
            return
        if not res.get('ok'):
            _log.info('echo test: %s', res.get('why'))
            console.hud_alert('Echo test: %s' % res.get('why'), 'error', 2.5)
            return
        res['h'] = h
        _log.info('echo test: RT60 %s s (%s), %d reflection(s) %s, SNR %.0f dB', res.get('rt60'), res.get('rt_how'),
                  len(res['refl']), [r[0] for r in res['refl']], res['snr'])
        self._add_test(cell, {'rt': res, 'pos': pos}, 'Echo: RT60 %s s, %d reflection(s)' % (
            '%.2f' % res['rt60'] if res.get('rt60') is not None else '?', len(res['refl'])))

    def run_flash(self):
        from ptlib import extrasense
        if self.ar is None:
            console.hud_alert('The flashlight test needs AR: ARKit\'s light estimate sees what the torch lights',
                              'error', 2)
            return
        cell = self.selected
        pos, _ = self._where()
        _log.info('flashlight test at %s', twin.cell_name(cell))
        try:
            res = extrasense.flash_test(self.ar.light)
        except Exception as e:
            _log.exception('flashlight test failed')
            try:
                extrasense.torch(False)
            except Exception:
                pass
            console.hud_alert('Flashlight test failed: %s' % e, 'error', 2)
            return
        if not res.get('ok'):
            console.hud_alert('Flashlight test: %s' % res.get('why'), 'error', 2)
            return
        _log.info('flashlight test: off %s lm, on %s lm, gain %s, drift %s', res['off'], res['on'], res['gain'],
                  res['drift'])
        self._add_test(cell, {'flash': res, 'pos': pos}, 'Flashlight: +%d lm%s' % (
            res['gain'], '' if res['reliable'] else ' (room light drifted: repeat)'))

    @on_main_thread
    def _add_test(self, cell, data, msg):
        twin.add_observation(self.space, self.session, cell, dict(data, still=True, flat=None))
        save_space(self.space)
        console.hud_alert(msg, 'success', 1.6)
        self.overlay_dirty = True
        self.paint()

    @log.bg
    def on_photo(self, sender):
        if self.ar_host is not None and self.mode == 'track' and self.tf is not None:
            return self.on_object(sender)
        if self.selected is None:
            console.hud_alert('Stand on (or tap) the cell the object is on first', 'error', 1.2)
            return
        import photos
        img = photos.capture_image()
        if img is None:
            return
        console.show_activity()
        try:
            from ptlib import vision
            img = vision.prepare(img, 1280)
            labels = [[l, round(c, 3)] for l, c in vision.classify(img, top=6, min_conf=0.05)]
        except Exception:
            _log.exception('photo classification failed')
            labels = []
        finally:
            console.hide_activity()
        name = '%s.jpg' % int(time.time() * 1000)
        thumb = img.copy()
        thumb.thumbnail((640, 640))
        thumb.save(_path(self.space['id'], name), 'JPEG', quality=80)
        self._add_photo(name, labels or [['unrecognised', 0.0]])

    def on_object(self, sender):
        """Tag what is under the +: hit-test it in 3D, classify the camera image, let you name it."""
        from ptlib import arkit
        if self.track != 'normal' or self.ray is None:
            console.hud_alert('Tracking is %s: move slowly and show the camera the room first' % self.track, 'error', 1.6)
            return
        pos, dirn = self.ray
        try:
            h = self.ar.hit(arkit.HIT_OBJECT)
        except Exception:
            _log.exception('object hit test failed')
            h = None
        if h is None or not 0.1 < h[0] < 6.0:
            console.hud_alert('Nothing found under the +: aim at the object from 0.3–3 m, with some texture',
                              'error', 1.8)
            return
        d, how = h
        pt = [pos[i] + dirn[i] * d for i in range(3)]
        x, z = roomgeo.to_room(self.tf, pt[0], pt[2])
        cell = roomgeo.cell_of(self.space, (x, z))
        if cell is None:
            console.hud_alert('That point is outside the room outline', 'error', 1.4)
            return
        known = self.floor_y is not None
        floor = self.floor_y if known else pos[1] - 1.35
        y = max(0.0, pt[1] - floor)
        labels, photo = [], None
        console.show_activity()
        try:
            jpg = self.ar.snapshot_jpeg()
            if jpg:
                from PIL import Image
                from ptlib import vision
                img = vision.prepare(Image.open(io.BytesIO(jpg)), 1280)
                w, hgt = img.size
                k = min(w, hgt) * 0.5  # the middle of the view, where the + is
                img = img.crop((int(w / 2 - k / 2), int(hgt / 2 - k / 2), int(w / 2 + k / 2), int(hgt / 2 + k / 2)))
                labels = [[l, round(c, 3)] for l, c in vision.classify(img, top=6, min_conf=0.05)]
                photo = 'obj%d.jpg' % int(time.time() * 1000)
                img.thumbnail((480, 480))
                img.save(_path(self.space['id'], photo), 'JPEG', quality=80)
        except Exception:
            _log.exception('object snapshot/classification failed')
        finally:
            console.hide_activity()
        opts = ['%s (%d%%)' % (l, round(c * 100)) for l, c in labels[:5]] + ['Type a name…']
        pick = dialogs.list_dialog('What is at %s, %.1f m away?' % (twin.cell_name(cell), d), opts)
        if pick is None:
            return
        if pick == opts[-1]:
            try:
                label = console.input_alert('Name this object', '', labels[0][0] if labels else '', 'Save').strip()
            except KeyboardInterrupt:
                return
            if not label:
                return
        else:
            label = labels[opts.index(pick)][0]
        self._add_object(label, labels, (x, y, z), cell, how, d, photo, known)

    @on_main_thread
    def _add_object(self, label, labels, pos, cell, how, d, photo, known):
        ob = twin.add_object(self.space, self.session, label, labels, pos, cell, how, d, photo, known)
        save_space(self.space)
        _log.info('object tagged: %s at %s, %.2f m up, %s hit %.1f m away%s', label, twin.cell_name(cell), pos[1],
                  how, d, '' if known else ' (floor assumed)')
        console.hud_alert('%s pinned at %s' % (label, twin.cell_name(cell)), 'success', 1.2)
        self.overlay_dirty = True
        self.paint()
        return ob

    @on_main_thread
    def _add_photo(self, name, labels):
        twin.add_observation(self.space, self.session, self.selected,
                             {'photo': name, 'labels': labels, 'still': True, 'flat': None})
        save_space(self.space)
        console.hud_alert('Photo at %s: %s' % (twin.cell_name(self.selected), labels[0][0]), 'success', 1.4)
        self.paint()

    def on_finish(self, sender):
        abandoned = bool(self.space.get('pending'))
        self.close_survey()
        nav = self.navigation_view
        nav.pop_view()
        if abandoned and self.explorer is not None:
            nav.pop_view()  # the scan never produced a room: leave its empty explorer too

    def close_survey(self):
        _surveys.discard(self)
        if self.sensors is None:
            return
        self.ticker.stop()
        if self.ar is not None:
            self.ar.stop()
        _set_pref('ar_live', False)
        self.sensors.stop()
        self.sensors = None
        self.session['end'] = time.time()
        if not any(o['session'] == self.session['id'] for o in self.space['obs']):
            if self.session.get('align', {}).get('method') != 'scan':
                self.space['sessions'].remove(self.session)  # empty surveys are not history
        if self.space.get('pending'):
            # scan abandoned before "Use this room": nothing to keep
            try:
                os.remove(_path(self.space['id'] + '.json'))
            except OSError:
                pass
        else:
            save_space(self.space)
        if self.explorer is not None:
            self.explorer.refresh()

    def stop(self):
        self.close_survey()


# ---- library ----
@log.instrument
class LibraryView(ui.View):
    def __init__(self):
        super().__init__()
        self.background_color = C['bg']
        self.tv = theme.table(self, 66)
        self.tv.background_color = C['bg']
        self.tv.frame = self.bounds
        self.tv.flex = 'WH'
        self.add_subview(self.tv)
        self.right_button_items = [ui.ButtonItem(title='New space', action=self.on_new)]
        self.child = None
        self.watch = Ticker(0.5, self.tick, self)
        self.watch.start()
        self.refresh()

    def refresh(self):
        self.spaces = list_spaces()
        self.tv.reload()

    @on_main_thread
    def refresh_main(self):
        self.refresh()

    @log.bg
    def on_new(self, sender):
        try:
            from ptlib import arkit
            has_ar = arkit.supported()
        except Exception:  # AR must never take "New space" down with it
            _log.exception('ARKit module unavailable')
            has_ar = False
        how = 'size'
        if has_ar:
            opts = ['Scan the room with the camera (automatic walls)', 'Enter the size by hand']
            pick = dialogs.list_dialog('New space', opts)
            if pick is None:
                return
            how = 'scan' if pick == opts[0] else 'size'
        if how == 'scan':
            r = dialogs.form_dialog(title='Scan a room', fields=[
                {'type': 'text', 'key': 'name', 'title': 'Name', 'value': 'Room'},
                {'type': 'number', 'key': 'cell', 'title': 'Grid cell size (m)', 'value': '0.5'}])
            if not r:
                return
            try:
                c = float(r['cell'])
                if not 0.1 <= c <= 5:
                    raise ValueError
            except ValueError:
                console.hud_alert('Cell size 0.1–5 m', 'error', 1.5)
                return
            sp = twin.new_space(r['name'].strip() or 'Room', c, c, c)
            sp['pending'] = True  # until "Use this room": abandoned scans are removed
            save_space(sp)
            self._open(sp, scan=True)
            return
        r = dialogs.form_dialog(title='New space', fields=[
            {'type': 'text', 'key': 'name', 'title': 'Name', 'value': 'Room'},
            {'type': 'number', 'key': 'w', 'title': 'Width (m)', 'value': '4'},
            {'type': 'number', 'key': 'd', 'title': 'Length (m)', 'value': '3'},
            {'type': 'number', 'key': 'cell', 'title': 'Cell size (m)', 'value': '0.5'},
        ])
        if not r:
            return
        try:
            w, d, c = float(r['w']), float(r['d']), float(r['cell'])
            if not (0.5 <= w <= 60 and 0.5 <= d <= 60 and 0.1 <= c <= 5) or (w / c) * (d / c) > 1600:
                raise ValueError
        except ValueError:
            console.hud_alert('Sizes 0.5–60 m, cell 0.1–5 m, at most 1600 cells', 'error', 2)
            return
        sp = twin.new_space(r['name'].strip() or 'Room', w, d, c)
        save_space(sp)
        self._open(sp)

    @on_main_thread
    def _open(self, sp, scan=False):
        self.refresh()
        self.child = SpaceView(self, sp)
        self.navigation_view.push_view(self.child)
        if scan:
            self.navigation_view.push_view(SurveyView(self.child, sp, scan=True))

    def tableview_number_of_sections(self, tv):
        return 1

    def tableview_number_of_rows(self, tv, section):
        return len(self.spaces) or 1

    def tableview_cell_for_row(self, tv, section, row):
        if not self.spaces:
            return theme.cell('No spaces yet', 'Tap New space: name the room and give its size', fg=C['muted'],
                              bg=C['bg'])
        s = self.spaces[row]
        last = max([s['created']] + [o['t'] for o in s['obs']])
        detail = '%.1f×%.1f m · %d%% covered · %d scans · %s · %s' % (
            s['w'], s['d'], round(100 * twin.coverage(s)), len(s['sessions']),
            ', '.join(twin.layers_present(s)) or 'no layers yet', time.strftime('%b %d', time.localtime(last)))
        c = theme.cell(s['name'], detail, fg=C['text'], bg=C['bg'])
        c.accessory_type = 'disclosure_indicator'
        return c

    def tableview_did_select(self, tv, section, row):
        if self.spaces:
            self._open(self.spaces[row])

    def tableview_can_delete(self, tv, section, row):
        return bool(self.spaces)

    def tableview_delete(self, tv, section, row):
        s = self.spaces[row]
        os.replace(_path(s['id'] + '.json'), _path('_deleted', s['id'] + '.json'))  # recoverable
        photos = _path(s['id'], 'x')[:-2]
        if os.path.isdir(photos):
            os.replace(photos, _path('_deleted', s['id']))
        self.refresh()

    def tick(self):
        close_offscreen_surveys()

    def stop(self):
        self.watch.stop()
        for v in list(_surveys):
            v.close_survey()


_surveys = set()  # open surveys: sensors must stop however the view is left


def close_offscreen_surveys():
    """Pushed views get no pop callback, so the screens under a survey check on it.

    Only a survey that has been shown and is then off screen on two checks in a row
    counts as left: while a survey is still sliding in, the screen under it is briefly
    on screen and the survey is not yet, and that once shut every survey down 0.5 s
    after it opened (no AR, no readouts)."""
    for v in list(_surveys):
        if not v.shown or v.on_screen:
            v.offscreen_checks = 0
            continue
        v.offscreen_checks += 1
        if v.offscreen_checks >= 2:
            _log.info('survey left without Finish: stopping sensors')
            v.close_survey()


def make_view():
    return LibraryView()
