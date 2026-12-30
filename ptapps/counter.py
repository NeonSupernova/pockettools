"""Tally counters in an animated sci-fi HUD (Pythonista scene).

Any number of counters with a step, an optional goal, undo and a 24 h activity strip. The
selected one fills the big dial: tap the dial or + to add, − to subtract. The strip of gauges
at the bottom switches counters; + NEW adds one; ⋯ renames, reorders or deletes.
Countdowns live in their own app (Countdown); old countdown entries are moved there.

Data: data/counter/counters.json.
"""
import time

import ui
import console
import dialogs
from objc_util import on_main_thread

from ptlib import storage, haptics, log, hud
from ptlib.hud import ink, ring, ticks, dots, dashes, polygon, disc, text, radial_labels, brackets, \
    TOP, THIN

_log = log.get('counter')
TITLE = 'Counter'
APP = 'counter'
HIST_MAX = 600


# ---------------------------------------------------------------- model
def norm(c):
    c.setdefault('name', 'Count')
    c.setdefault('value', 0)
    c.setdefault('step', 1)
    c.setdefault('goal', 0)
    c.setdefault('hist', [])
    c['kind'] = 'count'
    return c


def frac(c):
    if c.get('goal'):
        return max(0.0, min(1.0, c['value'] / float(c['goal'])))
    return (c['value'] % 100) / 100.0


def activity(c, now=None, bins=24, span=86400.0):
    """Net change per bin over the last `span` seconds (oldest first)."""
    now = time.time() if now is None else now
    out = [0] * bins
    for t, dv in c.get('hist', []):
        age = now - t
        if 0 <= age < span:
            out[bins - 1 - int(age / span * bins)] += dv
    return out


def load():
    try:
        from ptapps import countdown
        countdown.migrate()
    except Exception:
        _log.exception('countdown migration failed')
    d = storage.load(APP, 'counters.json') or {}
    cs = [norm(c) for c in (d.get('counters') or []) if c.get('kind', 'count') == 'count']
    return {'counters': cs or [norm({'name': 'Count'})], 'sel': d.get('sel', 0)}


# ---------------------------------------------------------------- animated dial
class CounterScene(hud.HudScene):
    shown = None

    def build_dial(self, node, R):
        self.shown = None
        self._labels_key = None
        # frame: hexagon and outer scale (static), fine dashes turning slowly
        self.texture_ring(node, lambda c: (polygon(c, c, R * 0.99, 6, TOP, 0.22),
                                           ring(c, c, R * 0.93, 0.25, 0.6),
                                           ticks(c, c, R * 0.93, 120, 0.55, short=3, long=8, every=10)))
        self.scale_ring = None
        self.texture_ring(node, lambda c: dashes(c, c, R * 0.805, 72, 0.35, 0.8, 0.35), period=160)
        # progress band and square sub-dial
        self.band = hud.SegRing(node, R * 0.74, 40, radial=R * 0.07, on=0.88, off=0.09)
        self.squares = hud.SegRing(node, R * 0.645, 50, tangent=R * 0.022, radial=R * 0.022,
                                   on=0.8, off=0.14)
        self.texture_ring(node, lambda c: dots(c, c, R * 0.6, 90, 0.5), period=90)
        self.texture_ring(node, lambda c: ring(c, c, R * 0.56, 0.35, 0.8))
        self.step_ring = None
        # centre: dark disc, radar sweep, labels
        self.texture_ring(node, lambda c: (disc(c, c, R * 0.47, (0, 0, 0, 0.92)),
                                           ring(c, c, R * 0.47, 0.5, 1.0)), z=1)
        self.radar = self.sweep(node, R * 0.46, z=2, alpha=0.30)
        hud.spin(self.radar, 7)
        r = R * 0.46
        self.name_lb = self.label(node, '', 10, alpha=0.7, y=r * 0.55)
        self.value_lb = self.label(node, '0', r * 0.62, THIN, alpha=0.97, y=0)
        self.sub_lb = self.label(node, '', 9, alpha=0.6, y=-r * 0.5)
        self.show(False)

    def _labels(self, c, R):
        """Scale labels depend on the goal and step, so they're rebuilt when those change."""
        key = (c.get('goal') or 0, c['step'])
        if key == self._labels_key:
            return
        self._labels_key = key
        for attr in ('scale_ring', 'step_ring'):
            old = getattr(self, attr)
            if old is not None:
                old.remove_from_parent()
        top = key[0] or 100
        self.scale_ring = self.texture_ring(
            self.dial, lambda cc: radial_labels(cc, cc, R * 0.86, ['%g' % round(top * k / 12.0, 1)
                                                                    for k in range(12)], 7, 0.5))
        self.step_ring = self.texture_ring(
            self.dial, lambda cc: radial_labels(cc, cc, R * 0.52, ['%+d' % key[1]] * 24, 6, 0.4),
            period=240, clockwise=False)

    def show(self, animate=True):
        if self.dial is None or self.owner is None:
            return
        c = self.owner.cur
        R = self.R
        self._labels(c, R)
        f = frac(c)
        self.band.set(f * 40, animate)
        self.squares.set(c['value'] % 50, animate, stagger=0.004)
        v = str(c['value'])
        self.name_lb.text = hud.spaced(c['name'])[:28]
        r = R * 0.46
        size = r * (0.62 if len(v) <= 4 else (0.44 if len(v) <= 6 else 0.32))
        self.value_lb.font = (THIN, size)
        self.value_lb.text = v
        goal = c.get('goal') or 0
        self.sub_lb.text = ('GOAL %d · %d%%' % (goal, round(f * 100))) if goal else 'STEP %+d' % c['step']
        self.shown = id(c)

    def bumped(self, sign, reached=False):
        if self.dial is None:
            return
        self.show(True)
        self.punch(self.value_lb, 1.22 if sign > 0 else 0.86)
        self.shock(0.45, 0.62 if sign > 0 else 0.4, alpha=0.6, dur=0.45, width=1.5)
        self.glow(self.radar, 0.7, 0.30, 0.6)
        if reached:
            for k in range(3):
                self.dial.run_action(scene_wait_call(0.12 * k, lambda: self.shock(0.5, 1.15, 0.9, 0.9, 2.5)))
            self.band.flash_all()

    def tapped(self):
        if self.owner is not None:
            self.owner.bump(1)


def scene_wait_call(delay, fn):
    A = hud.scene.Action
    return A.sequence(A.wait(delay), A.call(fn))


# ---------------------------------------------------------------- ui pieces
class Activity(ui.View):
    """24 h activity: bars per hour plus the running total as a line."""

    def __init__(self):
        super().__init__()
        self.background_color = None
        self.c = None

    def draw(self):
        c = self.c
        if c is None:
            return
        W, H = self.width, self.height
        ui.set_color((0, 0, 0, 0.5))
        ui.Path.rect(1, 1, W - 2, H - 2).fill()
        brackets(1, 1, W - 2, H - 2, 0.5)
        p = ui.Path()
        for i in range(0, int(W), 6):
            p.move_to(i, H - 2)
            p.line_to(i, H - (6 if i % 30 == 0 else 3))
        p.line_width = 0.5
        ui.set_color(ink(0.35))
        p.stroke()
        x0, x1, y0, y1 = 10, W - 10, 14, H - 10
        bins = activity(c)
        top = max([abs(b) for b in bins] + [1])
        bw = (x1 - x0) / len(bins)
        for i, b in enumerate(bins):
            hgt = (y1 - y0) * abs(b) / top
            ui.set_color(ink(0.55 if b > 0 else 0.25))
            ui.Path.rect(x0 + i * bw + 1, y1 - hgt, bw - 2, hgt).fill()
        run, pts = 0, []
        for b in bins:
            run += b
            pts.append(run)
        lo, hi = min(pts + [0]), max(pts + [1])
        line = ui.Path()
        for i, v in enumerate(pts):
            x = x0 + (i + 0.5) * bw
            y = y1 - (y1 - y0) * (v - lo) / float(hi - lo or 1)
            (line.move_to if i == 0 else line.line_to)(x, y)
        line.line_width = 1.2
        ui.set_color(ink(0.9))
        line.stroke()
        text('24 H  ·  %+d' % sum(bins), x0, 2, 120, 12, 7, 0.6, align=ui.ALIGN_LEFT)
        text('NOW', x1 - 40, 2, 40, 12, 7, 0.6, align=ui.ALIGN_RIGHT)


@log.instrument
class CounterView(ui.View):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.background_color = hud.BG
        self.d = load()
        self.undo = []
        self.scn = CounterScene()
        self.scn.owner = self
        self.sv = hud.scene_view(self.scn)
        self.header = hud.Header('Counters', self._sub)
        self.strip = Activity()
        self.minus = hud.HudButton('−', lambda s: self.bump(-1), size=30, strong=True)
        self.plus = hud.HudButton('+', lambda s: self.bump(1), size=30, strong=True)
        self.small = [hud.HudButton('STEP', self.on_step, 11), hud.HudButton('GOAL', self.on_goal, 11),
                      hud.HudButton('UNDO', self.on_undo, 11), hud.HudButton('RESET', self.on_reset, 11)]
        self.gauges = hud.GaugeStrip(self)
        for v in [self.sv, self.header, self.strip, self.minus, self.plus] + self.small + [self.gauges]:
            self.add_subview(v)
        self.right_button_items = [ui.ButtonItem(title='⋯', action=self.on_more)]
        self.refresh(animate=False)

    def _sub(self):
        n = len(self.d['counters'])
        return '%d COUNTER%s  ·  %d TOTAL' % (n, '' if n == 1 else 'S',
                                               sum(c['value'] for c in self.d['counters']))

    # ---- state
    @property
    def cur(self):
        cs = self.d['counters']
        self.d['sel'] = max(0, min(self.d.get('sel', 0), len(cs) - 1))
        return cs[self.d['sel']]

    def save(self):
        storage.save(APP, 'counters.json', self.d)

    def refresh(self, animate=True):
        self.strip.c = self.cur
        self.gauges.sync(self.d['counters'], self.d['sel'])
        self.scn.show(animate)
        for v in (self.header, self.strip):
            v.set_needs_display()

    def gauge_info(self, c):
        f = frac(c)
        return str(c['value']), f, ('%d%%' % round(f * 100)) if c.get('goal') else 'TALLY', c['name']

    # ---- layout
    def layout(self):
        W, H, p = self.width, self.height, 8
        self.sv.frame = (0, 0, W, H)
        self.header.frame = (0, 0, W, 34)
        y, gh, ch = 34, 112, 64 + 40 + 56 + 3 * p
        dial = max(160, min(W - 2 * p, H - y - ch - gh - 2 * p))
        self.scn.place(W / 2.0, y + dial / 2.0, dial)
        y += dial + p
        self.strip.frame = (p, y, W - 2 * p, 56)
        y += 56 + p
        half = (W - 3 * p) / 2.0
        self.minus.frame = (p, y, half * 0.7, 64)
        self.plus.frame = (2 * p + half * 0.7, y, W - 3 * p - half * 0.7, 64)
        y += 64 + p
        q = (W - 5 * p) / 4.0
        for i, b in enumerate(self.small):
            b.frame = (p + i * (q + p), y, q, 40)
        y += 40 + p
        self.gauges.frame = (0, y, W, max(60, H - y - p))
        self.gauges.place()

    # ---- actions
    def select(self, i):
        if i >= len(self.d['counters']):
            self.on_add(None)
            return
        if i != self.d['sel']:
            self.d['sel'] = i
            haptics.tap(0)
            self.save()
            self.refresh()
            self.scn.shock(0.3, 0.9, 0.5, 0.5, 1.0)

    def bump(self, sign):
        c = self.cur
        dv = sign * c['step']
        self.undo.append((id(c), c['value']))
        c['value'] += dv
        c['hist'].append([round(time.time(), 1), dv])
        del c['hist'][:-HIST_MAX]
        reached = bool(c.get('goal')) and c['value'] == c['goal'] and dv > 0
        haptics.tap(2 if reached else (1 if sign > 0 else 0))
        self.save()
        self.strip.c = c
        self.strip.set_needs_display()
        self.header.set_needs_display()
        self.gauges.sync(self.d['counters'], self.d['sel'])
        self.scn.bumped(sign, reached)
        if reached:
            console.hud_alert('%s: goal reached' % c['name'], 'success', 1.2)

    def on_undo(self, sender):
        c = self.cur
        for i in range(len(self.undo) - 1, -1, -1):
            if self.undo[i][0] == id(c):
                old = self.undo.pop(i)[1]
                c['hist'].append([round(time.time(), 1), old - c['value']])
                c['value'] = old
                self.save()
                self.refresh()
                self.scn.punch(self.scn.value_lb, 0.85)
                return
        console.hud_alert('Nothing to undo', 'error', 0.8)

    @on_main_thread
    def _apply(self, fn):
        fn()
        self.save()
        self.refresh()

    @log.bg
    def on_step(self, sender):
        c = self.cur
        try:
            v = int(console.input_alert('Step', 'How much + and − change it', str(c['step']), 'Set'))
        except (KeyboardInterrupt, ValueError):
            return
        if v:
            self._apply(lambda: c.__setitem__('step', abs(v)))

    @log.bg
    def on_goal(self, sender):
        c = self.cur
        try:
            v = int(console.input_alert('Goal', '0 for none. The dial fills toward it.',
                                        str(c.get('goal') or 0), 'Set'))
        except (KeyboardInterrupt, ValueError):
            return
        self._apply(lambda: c.__setitem__('goal', max(0, v)))

    @log.bg
    def on_reset(self, sender):
        c = self.cur
        try:
            console.alert('Reset', 'Reset "%s" to 0?' % c['name'], 'Reset')
        except KeyboardInterrupt:
            return

        def f():
            self.undo.append((id(c), c['value']))
            c['hist'].append([round(time.time(), 1), -c['value']])
            c['value'] = 0
        self._apply(f)

    @log.bg
    def on_add(self, sender):
        try:
            name = console.input_alert('New counter', '', '', 'Add').strip()
        except KeyboardInterrupt:
            return
        if not name:
            return

        def f():
            self.d['counters'].append(norm({'name': name}))
            self.d['sel'] = len(self.d['counters']) - 1
        self._apply(f)

    @log.bg
    def on_more(self, sender):
        c = self.cur
        pick = dialogs.list_dialog(c['name'], ['Rename', 'New counter', 'Move left', 'Delete'])
        if pick == 'Rename':
            try:
                name = console.input_alert('Rename', '', c['name'], 'Save').strip()
            except KeyboardInterrupt:
                return
            if name:
                self._apply(lambda: c.__setitem__('name', name))
        elif pick == 'New counter':
            self.on_add(None)
        elif pick == 'Move left':
            i = self.d['sel']
            if i > 0:
                def f():
                    cs = self.d['counters']
                    cs[i - 1], cs[i] = cs[i], cs[i - 1]
                    self.d['sel'] = i - 1
                self._apply(f)
        elif pick == 'Delete':
            if len(self.d['counters']) <= 1:
                console.hud_alert('Keep at least one', 'error', 1)
                return
            try:
                console.alert('Delete', 'Delete "%s"?' % c['name'], 'Delete')
            except KeyboardInterrupt:
                return

            def f():
                del self.d['counters'][self.d['sel']]
                self.d['sel'] = max(0, self.d['sel'] - 1)
            self._apply(f)

    def stop(self):
        self.save()
        try:
            self.sv.paused = True
        except Exception:
            pass


def make_view():
    return CounterView()
