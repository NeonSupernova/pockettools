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

Barometer, Wi-Fi, UWB and speaker echo are listed as unsupported, with why.
All analysis (evidence status, candidate sources, guidance, comparison,
insights, export) lives in ptlib/twin.py; this file is sensors and UI.

Library -> Space (explorer: layers, legend, tap a cell to inspect) ->
Survey (stand on a cell, tap it, Sample; follow the suggested cell).
Data: data/omnitwin/<id>.json, photos in data/omnitwin/<id>/.
"""
import json
import math
import os
import threading
import time

import ui
import console
import dialogs
from objc_util import on_main_thread

from ptlib import theme, storage, haptics, log, twin
from ptlib.ticker import Ticker

_log = log.get('omnitwin')
TITLE = 'OmniTwin'
APP = 'omnitwin'
SAMPLE_SECONDS = 3.0

# Palette from the OmniTwin design: layer colours identify modality, never confidence.
C = {'bg': '#101419', 'panel': '#192129', 'panel2': '#243039', 'text': '#E9EFF3', 'muted': '#9AABB5',
     'geo': '#58D8E5', 'snd': '#B8A0FF', 'mag': '#ED8BC5', 'ble': '#F4B75F', 'lux': '#F2DF85',
     'ok': '#7CD5A6', 'warn': '#F3B267', 'unknown': '#65747E'}
LAYER_COLOR = {'mag': C['mag'], 'snd': C['snd'], 'lux': C['lux'], 'ble': C['ble'], 'coverage': C['geo'],
               'evidence': C['geo'], 'objects': C['geo'], 'changes': C['mag']}
STATUS_COLOR = {'measured': C['geo'], 'corroborated': C['ok'], 'estimated': C['geo'], 'hypothesized': C['warn'],
                'conflicted': C['warn'], 'unknown': C['unknown']}
UNSUPPORTED = [
    ('Barometer', 'only reachable through a block-based API this app avoids for stability'),
    ('Wi-Fi', 'iOS does not expose nearby networks or signal strength to apps'),
    ('UWB', 'works only with cooperating devices; it is not a general radar'),
    ('Acoustic echo', 'speaker chirps are not part of this version'),
    ('GPS', 'not used: indoors it adds nothing to a room grid and it is personal data'),
]


def rgba(hexcolor, a=1.0):
    h = hexcolor.lstrip('#')
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0, a)


# ---- storage ----
def _path(*p):
    d = os.path.join(storage.BASE, APP, *p[:-1]) if len(p) > 1 else os.path.join(storage.BASE, APP)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, p[-1]) if len(p) > 1 else d


def list_spaces():
    out = []
    for n in os.listdir(_path()):
        if n.endswith('.json'):
            s = storage.load(APP, n)
            if s and s.get('format') is None and 'cols' in s:
                out.append(s)
    return sorted(out, key=lambda s: -max([s['created']] + [o['t'] for o in s['obs']]))


def save_space(space):
    storage.save(APP, space['id'] + '.json', space)


# ---- sensors ----
class Sensors(object):
    """Owns every sensor for a survey; all start/stop calls are idempotent."""

    def __init__(self, enabled):
        self.enabled = dict(enabled)
        self.caps = {}
        self.motion = self.scanner = self.meter = self.recorder = None
        self._rec_path = None

    def start(self):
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
        self.caps['snd'] = 'ok' if self.enabled.get('snd', True) else 'off'
        if self.enabled.get('lux', True):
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
        for name, why in UNSUPPORTED:
            self.caps[name.lower()] = 'unsupported: ' + why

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

    def __init__(self, sensors):
        self.s = sensors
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
        out['still'] = bool(self.motion) and sum(self.motion) / len(self.motion) < 0.04
        out['flat'] = bool(self.flat) and sum(self.flat) / len(self.flat) < -0.9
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
        for cell, col, w in ((self.suggested, C['geo'], 3), (self.selected, C['text'], 3)):
            if cell:
                p = ui.Path.rect(ox + cell[0] * size + 1.5, oy + cell[1] * size + 1.5, size - 3, size - 3)
                p.line_width = w
                ui.set_color(rgba(col))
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
        if self.layer in ('mag', 'snd', 'lux') or (self.layer == 'ble' and self.ble_uid):
            cv.data = twin.grid(s, key)
            vals = [d['value'] for d in cv.data.values() if d['status'] in ('measured', 'conflicted')]
            if vals:
                cv.vmin, cv.vmax = min(vals), max(vals)
                f = twin.LAYERS['ble' if self.layer == 'ble' else self.layer]['fmt']
                lg.lo, lg.hi = f % cv.vmin, f % cv.vmax
                lg.unit = twin.LAYERS['ble' if self.layer == 'ble' else self.layer]['unit']
            kinds = {'mag': ('mag',), 'snd': ('snd',), 'ble': ('ble',), 'lux': ()}[self.layer]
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
                cv.marks[ob['cell']] = ('⚡' if ob['electronic'] else '') + ob['labels'][0][0][:7]
            cv.color = C['geo']
            lg.text = 'photo labels (on-device, can be wrong)\n⚡ = looks like electronics'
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
                 ('lux', 'Illumination (EV)'), ('objects', 'Objects (photos)'), ('coverage', 'Coverage'),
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
        self.btns = [_btn('Insights', self.on_insights), _btn('Note', self.on_note), _btn('Export', self.on_export)]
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
        for layer in ('mag', 'snd', 'lux'):
            spec = twin.LAYERS[layer]
            g = twin.grid(s, layer)[cell]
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
        mags = [o['mag'] for o in here if o.get('mag')]
        if mags and mags[-1].get('acc', 2) < 1:
            out.append('Magnetometer calibration was low: wave the phone in a figure-8 and resample.')
        obs = [ob for ob in twin.objects(s) if ob['cell'] == cell]
        for ob in obs:
            out.append('Photo: %s (on-device labels; editable as a note)%s' % (
                ', '.join('%s %d%%' % (l, round(c * 100)) for l, c in ob['labels'][:4]),
                ' · looks like electronics' if ob['electronic'] else ''))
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
        try:
            text = console.input_alert('Note at %s' % twin.cell_name(self.selected),
                                       'Annotations never overwrite observations.', '', 'Save').strip()
        except KeyboardInterrupt:
            return
        if text:
            self._add_note(text)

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


# ---- survey ----
@log.instrument
class SurveyView(_GridScreen):
    def __init__(self, explorer, space):
        super().__init__()
        self.explorer = explorer
        self.setup(space)
        self.name = 'Survey'
        prefs = storage.load(APP, 'prefs.json', {}) or {}
        self.enabled = dict({'mag': True, 'ble': True, 'snd': True, 'lux': True}, **prefs.get('enabled', {}))
        self.sensors = Sensors(self.enabled)
        self.sensors.start()
        self.session = twin.new_session(space, self.sensors.caps)
        self.sampler = None
        self.selected = None
        self.last_cell = None
        self.chips = {}
        for key, label in (('mag', 'MAG'), ('ble', 'BLE'), ('snd', 'MIC'), ('lux', 'LIGHT')):
            b = _btn(label, lambda s, k=key: self.on_chip(k), size=12)
            self.chips[key] = b
            self.add_subview(b)
        self.info_btn = _btn('ⓘ', self.on_info, size=15)
        self.live = theme.label('', 12, C['text'], mono=True, align=ui.ALIGN_LEFT)
        self.guide = theme.label('', 13, C['geo'], align=ui.ALIGN_LEFT, lines=2)
        self.sample_btn = _btn('Tap the cell you are standing on', self.on_sample, fg=C['bg'], bg=C['geo'], size=16)
        self.photo_btn = _btn('Photo', self.on_photo)
        self.finish_btn = _btn('Finish', self.on_finish)
        for v in (self.info_btn, self.live, self.guide, self.sample_btn, self.photo_btn, self.finish_btn):
            self.add_subview(v)
        self.ticker = Ticker(0.1, self.tick, self)
        self.ticker.start()
        _surveys.add(self)
        self._suggest()
        self.paint()
        self.refresh_chips()

    def layout(self):
        W, H, p = self.width, self.height, 8
        self.layer_btn.frame = (p, p, W - 2 * p, 32)
        cw = (W - 6 * p - 40) / 4.0
        for i, k in enumerate(('mag', 'ble', 'snd', 'lux')):
            self.chips[k].frame = (p + i * (cw + p), 46, cw, 30)
        self.info_btn.frame = (W - p - 40, 46, 40, 30)
        bottom = 3 * p + 48 + 40
        gh = max(150, min(W - 2 * p, H - 84 - bottom - 70))
        self.canvas.frame = (p, 84, W - 2 * p, gh)
        y = 84 + gh + 2
        self.legend.frame = (p, y, W - 2 * p, 30)
        self.live.frame = (p + 2, y + 30, W - 2 * p, 16)
        self.guide.frame = (p + 2, y + 46, W - 2 * p, 34)
        self.sample_btn.frame = (p, H - 2 * p - 48 - 40, W - 2 * p, 48)
        half = (W - 3 * p) / 2.0
        self.photo_btn.frame = (p, H - p - 40, half, 40)
        self.finish_btn.frame = (2 * p + half, H - p - 40, half, 40)

    def refresh_chips(self):
        for k, b in self.chips.items():
            cap = self.sensors.caps.get(k, '')
            on = cap == 'ok' or cap == 'starting'
            b.background_color = LAYER_COLOR[k] if on else C['panel2']
            b.tint_color = C['bg'] if on else (C['muted'] if cap == 'off' else C['warn'])
            b.title = {'mag': 'MAG', 'ble': 'BLE', 'snd': 'MIC', 'lux': 'LIGHT'}[k] + (
                '' if on else (' off' if cap == 'off' else ' ✕'))

    def _suggest(self):
        cell, msg = twin.suggest(self.space, self.session, self.last_cell)
        self.canvas.suggested = cell
        self.guide.text = ('Suggested %s: ' % twin.cell_name(cell) if cell else '') + msg

    # ---- live loop ----
    def tick(self):
        s = self.sensors
        if self.sampler is not None:
            if self.sampler.tick():
                self._finish_sample()
            else:
                self.sample_btn.title = 'Sampling %s… hold still  %d%%' % (
                    twin.cell_name(self.selected), round(100 * self.sampler.progress))
        m = s.mag()
        a, gz = s.posture()
        parts = []
        if m:
            parts.append('|B| %.1f uT%s' % (m[3], '' if m[4] >= 1 else ' (calibrate)'))
        parts.append('BLE %d' % s.ble_live())
        if s.meter is not None and s.meter.running:
            r = s.meter.read()
            if r:
                parts.append('EV %.1f' % r['ev'])
        if a is not None:
            parts.append(('still' if a < 0.04 else 'moving') + (' · flat' if gz < -0.9 else ' · tilt'))
        self.live.text = '  '.join(parts)
        if int(time.time() * 10) % 10 == 0:
            self.refresh_chips()

    def cell_tapped(self, cell):
        if self.sampler is not None:
            return
        self.selected = cell
        self.canvas.selected = cell
        self.sample_btn.title = 'Sample %s (3 s: hold still, flat, screen up)' % twin.cell_name(cell)
        self.canvas.set_needs_display()

    def on_sample(self, sender):
        if self.selected is None:
            console.hud_alert('Tap the cell you are standing on first', 'error', 1.2)
            return
        if self.sampler is None and self.sensors is not None:
            haptics.tap(0)
            self.sampler = Sampler(self.sensors)

    def _finish_sample(self):
        res = self.sampler.result(self.space)
        self.sampler = None
        twin.add_observation(self.space, self.session, self.selected, res)
        self.session['caps'] = dict(self.sensors.caps)
        save_space(self.space)
        haptics.tap(1)
        warn = []
        if not res.get('still'):
            warn.append('you were moving')
        if not res.get('flat'):
            warn.append('phone not flat')
        console.hud_alert('Sampled %s%s' % (twin.cell_name(self.selected), ' (%s)' % ', '.join(warn) if warn else ''),
                          'success' if not warn else 'error', 1.0)
        self.last_cell = self.selected
        self.sample_btn.title = 'Sampled %s · tap the next cell' % twin.cell_name(self.selected)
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
        caps = self.sensors.caps
        lines = []
        for k, what in (('mag', 'Magnetic field: |B| and vector in uT. A disturbance is not proof of a device.'),
                        ('ble', 'Bluetooth: signal strength of advertising devices. Not distance, not exact position.'),
                        ('snd', 'Microphone: relative level only (dBFS), audio deleted after each sample.'),
                        ('lux', 'Front camera exposure -> EV. Depends on where the lens points: keep it flat.')):
            lines.append('%s\n   status: %s' % (what, caps.get(k, '?')))
        lines.append('\nNot measured by this version:')
        for name, why in UNSUPPORTED:
            lines.append('%s: %s' % (name, why))
        console.alert('Sensors', '\n'.join(lines), 'OK', hide_cancel_button=True)

    @log.bg
    def on_photo(self, sender):
        if self.selected is None:
            console.hud_alert('Tap the cell the object is on first', 'error', 1.2)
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

    @on_main_thread
    def _add_photo(self, name, labels):
        twin.add_observation(self.space, self.session, self.selected,
                             {'photo': name, 'labels': labels, 'still': True, 'flat': True})
        save_space(self.space)
        console.hud_alert('Photo at %s: %s' % (twin.cell_name(self.selected), labels[0][0]), 'success', 1.4)
        self.paint()

    def on_finish(self, sender):
        self.close_survey()
        self.navigation_view.pop_view()

    def close_survey(self):
        _surveys.discard(self)
        if self.sensors is None:
            return
        self.ticker.stop()
        self.sensors.stop()
        self.sensors = None
        self.session['end'] = time.time()
        if not any(o['session'] == self.session['id'] for o in self.space['obs']):
            self.space['sessions'].remove(self.session)  # empty scans are not history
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
    def _open(self, sp):
        self.refresh()
        self.child = SpaceView(self, sp)
        self.navigation_view.push_view(self.child)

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
        self.refresh()

    def tick(self):
        close_offscreen_surveys()

    def stop(self):
        self.watch.stop()
        for v in list(_surveys):
            v.close_survey()


_surveys = set()  # open surveys: sensors must stop however the view is left


def close_offscreen_surveys():
    """Pushed views get no pop callback, so the screens under a survey check on it."""
    for v in list(_surveys):
        if not v.on_screen:
            _log.info('survey left without Finish: stopping sensors')
            v.close_survey()


def make_view():
    return LibraryView()
