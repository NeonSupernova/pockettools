"""Counters and countdowns in a sci-fi HUD.

Any number of tallies (step, optional goal, undo, 24 h activity) and countdowns to a date and
time (days/hours/minutes/seconds, progress from when it was set, T+ once it passes). The
selected one fills the big dial; the rest sit in a strip of small gauges below: tap one to
select it, tap + NEW to add. ⋯ renames, edits or deletes the selected one.

Data: data/counter/counters.json, the same file the old plain counter used (old entries
load as tallies with their values).
"""
import math
import random
import time
from datetime import datetime, timedelta

import ui
import console
import dialogs
from objc_util import on_main_thread

from ptlib import storage, haptics, log

_log = log.get('counter')
TITLE = 'Counter'
APP = 'counter'
HIST_MAX = 600

BG = '#050708'
INK = (0.86, 0.90, 0.92)
THIN = 'HelveticaNeue-Thin'
LIGHT = 'HelveticaNeue-Light'
MONO = 'Menlo'
TAU = 2 * math.pi
TOP = -math.pi / 2  # 12 o'clock


def ink(a):
    return (INK[0], INK[1], INK[2], a)


def spaced(s):
    return ' '.join(str(s).upper())


# ---------------------------------------------------------------- model
def norm(c):
    c.setdefault('kind', 'count')
    c.setdefault('name', 'Count')
    if c['kind'] == 'count':
        c.setdefault('value', 0)
        c.setdefault('step', 1)
        c.setdefault('goal', 0)
        c.setdefault('hist', [])
    else:
        c.setdefault('start', time.time())
        c.setdefault('target', time.time() + 86400)
    return c


def frac(c, now=None):
    """0..1 fill of the main arc."""
    if c['kind'] == 'count':
        if c.get('goal'):
            return max(0.0, min(1.0, c['value'] / float(c['goal'])))
        return (c['value'] % 100) / 100.0
    now = time.time() if now is None else now
    span = c['target'] - c['start']
    return 1.0 if span <= 0 else max(0.0, min(1.0, (now - c['start']) / span))


def split(seconds):
    s = int(abs(seconds))
    return s // 86400, s // 3600 % 24, s // 60 % 60, s % 60


def countdown_text(c, now=None):
    now = time.time() if now is None else now
    rem = c['target'] - now
    d, h, m, s = split(rem)
    return ('T-' if rem >= 0 else 'T+'), d, h, m, s, rem


def short_value(c, now=None):
    if c['kind'] == 'count':
        return str(c['value'])
    sign, d, h, m, s, rem = countdown_text(c, now)
    if d:
        return '%s%dd %02dh' % (sign, d, h)
    return '%s%02d:%02d:%02d' % (sign, h, m, s)


def activity(c, now=None, bins=24, span=86400.0):
    """Net change per bin over the last `span` seconds (oldest first)."""
    now = time.time() if now is None else now
    out = [0] * bins
    for t, dv in c.get('hist', []):
        age = now - t
        if 0 <= age < span:
            out[bins - 1 - int(age / span * bins)] += dv
    return out


# ---------------------------------------------------------------- drawing kit
def ring(cx, cy, r, alpha, w=1.0):
    p = ui.Path.oval(cx - r, cy - r, 2 * r, 2 * r)
    p.line_width = w
    ui.set_color(ink(alpha))
    p.stroke()


def arc(cx, cy, r, a0, a1, alpha, w):
    if a1 <= a0:
        return
    p = ui.Path()
    p.move_to(cx + r * math.cos(a0), cy + r * math.sin(a0))
    p.add_arc(cx, cy, r, a0, a1, True)
    p.line_width = w
    ui.set_color(ink(alpha))
    p.stroke()


def ticks(cx, cy, r, n, alpha, short=4.0, long=9.0, every=5, w=0.6, upto=None):
    p_short, p_long = ui.Path(), ui.Path()
    for i in range(n):
        if upto is not None and i >= upto:
            break
        a = TOP + TAU * i / n
        L, p = (long, p_long) if i % every == 0 else (short, p_short)
        c, s = math.cos(a), math.sin(a)
        p.move_to(cx + r * c, cy + r * s)
        p.line_to(cx + (r - L) * c, cy + (r - L) * s)
    for p, a in ((p_short, alpha * 0.7), (p_long, alpha)):
        p.line_width = w
        ui.set_color(ink(a))
        p.stroke()


def segments(cx, cy, r, w, n, lit, alpha_on, alpha_off, gap=0.012, start=TOP, sweep=TAU):
    """A ring cut into n blocks; the first `lit` (float) are bright, the rest dim."""
    step = sweep / n
    for i in range(n):
        a0, a1 = start + i * step + gap, start + (i + 1) * step - gap
        on = i < int(lit)
        if not on and i < lit:  # partly lit block
            m = a0 + (a1 - a0) * (lit - int(lit))
            arc(cx, cy, r, a0, m, alpha_on, w)
            arc(cx, cy, r, m, a1, alpha_off, w)
            continue
        arc(cx, cy, r, a0, a1, alpha_on if on else alpha_off, w)


def squares(cx, cy, r, n, size, lit, alpha_on, alpha_off):
    on, off = ui.Path(), ui.Path()
    for i in range(n):
        a = TOP + TAU * i / n
        x, y = cx + r * math.cos(a) - size / 2, cy + r * math.sin(a) - size / 2
        (on if i < lit else off).append_path(ui.Path.rect(x, y, size, size))
    ui.set_color(ink(alpha_on))
    on.fill()
    off.line_width = 0.6
    ui.set_color(ink(alpha_off))
    off.stroke()


def dots(cx, cy, r, n, alpha, size=1.4):
    p = ui.Path()
    for i in range(n):
        a = TOP + TAU * i / n
        p.append_path(ui.Path.oval(cx + r * math.cos(a) - size / 2, cy + r * math.sin(a) - size / 2, size, size))
    ui.set_color(ink(alpha))
    p.fill()


def polygon(cx, cy, r, sides, rot, alpha, w=0.8):
    p = ui.Path()
    for i in range(sides + 1):
        a = rot + TAU * i / sides
        (p.move_to if i == 0 else p.line_to)(cx + r * math.cos(a), cy + r * math.sin(a))
    p.line_width = w
    ui.set_color(ink(alpha))
    p.stroke()


def wedge(cx, cy, r, a0, a1, alpha):
    if a1 <= a0:
        return
    p = ui.Path()
    p.move_to(cx, cy)
    p.line_to(cx + r * math.cos(a0), cy + r * math.sin(a0))
    p.add_arc(cx, cy, r, a0, a1, True)
    p.close()
    ui.set_color(ink(alpha))
    p.fill()


def disc(cx, cy, r, color):
    ui.set_color(color)
    ui.Path.oval(cx - r, cy - r, 2 * r, 2 * r).fill()


def text(s, x, y, w, h, size, alpha=0.9, font=MONO, align=ui.ALIGN_CENTER):
    ui.draw_string(s, rect=(x, y, w, h), font=(font, size), color=ink(alpha), alignment=align)


def radial_labels(cx, cy, r, labels, size, alpha, offset=0.0):
    """Small labels around a ring, each turned to follow it (like a dial's scale)."""
    n = len(labels)
    for i, s in enumerate(labels):
        a = TOP + offset + TAU * i / n
        with ui.GState():
            ui.concat_ctm(ui.Transform.translation(cx + r * math.cos(a), cy + r * math.sin(a)))
            ui.concat_ctm(ui.Transform.rotation(a + math.pi / 2))
            text(s, -30, -size * 0.7, 60, size * 1.6, size, alpha)


def brackets(x, y, w, h, alpha, L=7.0, lw=1.0):
    p = ui.Path()
    for (px, py, dx, dy) in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
        p.move_to(px + dx * L, py)
        p.line_to(px, py)
        p.line_to(px, py + dy * L)
    p.line_width = lw
    ui.set_color(ink(alpha))
    p.stroke()


# ---------------------------------------------------------------- views
class Dial(ui.View):
    """The big HUD dial for the selected counter or countdown."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.background_color = None
        self.c = None
        self.flash = 0.0

    def touch_ended(self, touch):
        self.owner.dial_tapped()

    def draw(self):
        c = self.c
        if c is None:
            return
        W, H = self.width, self.height
        R = min(W, H) / 2.0 - 4
        cx, cy = W / 2.0, H / 2.0
        now = time.time()
        f = frac(c, now)
        # frame: hexagon, outer scale, tick ring
        polygon(cx, cy, R * 0.99, 6, TOP, 0.22)
        ring(cx, cy, R * 0.93, 0.25, 0.6)
        ticks(cx, cy, R * 0.93, 120, 0.55, short=3, long=8, every=10)
        if c['kind'] == 'count':
            self._count(c, cx, cy, R, f)
        else:
            self._countdown(c, cx, cy, R, f, now)

    def _count(self, c, cx, cy, R, f):
        goal = c.get('goal') or 0
        top = goal if goal else 100
        radial_labels(cx, cy, R * 0.86, ['%g' % round(top * k / 12.0, 1) for k in range(12)], 7, 0.5)
        # main band: 40 blocks, lit to the fill
        segments(cx, cy, R * 0.74, R * 0.07, 40, f * 40, 0.85, 0.10)
        # squares: the last digits of the value, like a sub-dial
        squares(cx, cy, R * 0.645, 50, max(2.5, R * 0.022), c['value'] % 50, 0.75, 0.25)
        dots(cx, cy, R * 0.6, 90, 0.5)
        ring(cx, cy, R * 0.56, 0.35, 0.8)
        # step ring: tiny repeating labels
        radial_labels(cx, cy, R * 0.52, ['%+d' % c['step']] * 24, 6, 0.4)
        disc(cx, cy, R * 0.47, (0, 0, 0, 0.92))
        ring(cx, cy, R * 0.47, 0.5, 1.0)
        wedge(cx, cy, R * 0.46, TOP, TOP + TAU * f, 0.10 + 0.25 * self.flash)
        r = R * 0.46
        text(spaced(c['name'])[:28], cx - r, cy - r * 0.62, 2 * r, 16, 10, 0.7)
        size = r * (0.62 if len(str(c['value'])) <= 4 else 0.44)
        text(str(c['value']), cx - r, cy - size * 0.62, 2 * r, size * 1.25, size, 0.95, THIN)
        sub = ('GOAL %d · %d%%' % (goal, round(f * 100))) if goal else 'STEP %+d' % c['step']
        text(sub, cx - r, cy + r * 0.40, 2 * r, 14, 9, 0.6)

    def _countdown(self, c, cx, cy, R, f, now):
        sign, d, h, m, s, rem = countdown_text(c, now)
        radial_labels(cx, cy, R * 0.86, ['%02d' % (k * 5) for k in range(12)], 7, 0.5)
        # seconds: the tick ring lights up as the minute runs down
        lit = s if rem >= 0 else 60 - s
        ticks(cx, cy, R * 0.80, 60, 0.95, short=5, long=5, every=60, w=1.4, upto=60 - lit if rem >= 0 else lit)
        # minutes band, hours blocks, overall progress
        segments(cx, cy, R * 0.72, R * 0.06, 60, m, 0.80, 0.08, gap=0.006)
        segments(cx, cy, R * 0.64, R * 0.035, 24, h, 0.70, 0.12, gap=0.02)
        arc(cx, cy, R * 0.585, TOP, TOP + TAU * f, 0.9, 2.0)
        ring(cx, cy, R * 0.585, 0.2, 0.6)
        dots(cx, cy, R * 0.55, 72, 0.45)
        disc(cx, cy, R * 0.5, (0, 0, 0, 0.92))
        ring(cx, cy, R * 0.5, 0.5, 1.0)
        wedge(cx, cy, R * 0.49, TOP, TOP + TAU * f, 0.08)
        r = R * 0.5
        text(spaced(c['name'])[:28], cx - r, cy - r * 0.66, 2 * r, 16, 10, 0.7)
        big = '%02d:%02d:%02d' % (h, m, s)
        size = r * 0.36
        text('%s %d DAY%s' % (sign, d, '' if d == 1 else 'S'), cx - r, cy - r * 0.40, 2 * r, 16, 11, 0.85)
        text(big, cx - r, cy - size * 0.55, 2 * r, size * 1.3, size, 0.95, THIN)
        text('H R S       M I N       S E C', cx - r, cy + size * 0.62, 2 * r, 12, 7, 0.45)
        when = datetime.fromtimestamp(c['target']).strftime('%a %d %b %Y  %H:%M').upper()
        text(when if rem >= 0 else 'R E A C H E D', cx - r, cy + r * 0.48, 2 * r, 14, 8, 0.6)


class Strip(ui.View):
    """Lower panel: 24 h activity for a tally, the timeline for a countdown."""

    def __init__(self):
        super().__init__()
        self.background_color = None
        self.c = None

    def draw(self):
        c = self.c
        if c is None:
            return
        W, H = self.width, self.height
        brackets(1, 1, W - 2, H - 2, 0.5)
        # fine ruler along the bottom
        p = ui.Path()
        for i in range(0, int(W), 6):
            p.move_to(i, H - 2)
            p.line_to(i, H - (6 if i % 30 == 0 else 3))
        p.line_width = 0.5
        ui.set_color(ink(0.35))
        p.stroke()
        x0, x1, y0, y1 = 10, W - 10, 14, H - 10
        if c['kind'] == 'count':
            bins = activity(c)
            top = max([abs(b) for b in bins] + [1])
            bw = (x1 - x0) / len(bins)
            for i, b in enumerate(bins):
                hgt = (y1 - y0) * abs(b) / top
                ui.set_color(ink(0.55 if b > 0 else 0.25))
                ui.Path.rect(x0 + i * bw + 1, y1 - hgt, bw - 2, hgt).fill()
            # running total as a line over the bars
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
        else:
            f = frac(c)
            ui.set_color(ink(0.15))
            ui.Path.rect(x0, y0 + 6, x1 - x0, y1 - y0 - 12).fill()
            ui.set_color(ink(0.6))
            ui.Path.rect(x0, y0 + 6, (x1 - x0) * f, y1 - y0 - 12).fill()
            x = x0 + (x1 - x0) * f
            p = ui.Path()
            p.move_to(x, y0)
            p.line_to(x, y1)
            p.line_width = 1.4
            ui.set_color(ink(0.95))
            p.stroke()
            fmt = '%d %b %H:%M'
            text('SET ' + datetime.fromtimestamp(c['start']).strftime(fmt).upper(), x0, 2, 140, 12, 7, 0.6,
                 align=ui.ALIGN_LEFT)
            text(datetime.fromtimestamp(c['target']).strftime(fmt).upper(), x1 - 140, 2, 140, 12, 7, 0.6,
                 align=ui.ALIGN_RIGHT)
            text('%d%%' % round(f * 100), x0, y1 - 2, x1 - x0, 12, 7, 0.8)


class HudButton(ui.View):
    def __init__(self, title, action, size=15, strong=False):
        super().__init__()
        self.background_color = None
        self.title, self.action, self.size, self.strong = title, action, size, strong
        self.down = False

    def touch_began(self, touch):
        self.down = True
        self.set_needs_display()

    def touch_ended(self, touch):
        self.down = False
        self.set_needs_display()
        x, y = touch.location
        if 0 <= x <= self.width and 0 <= y <= self.height:
            self.action(self)

    def draw(self):
        W, H = self.width, self.height
        ui.set_color(ink(0.22 if self.down else (0.08 if self.strong else 0.03)))
        ui.Path.rect(0, 0, W, H).fill()
        r = ui.Path.rect(0.5, 0.5, W - 1, H - 1)
        r.line_width = 0.5
        ui.set_color(ink(0.25))
        r.stroke()
        brackets(0.5, 0.5, W - 1, H - 1, 0.9 if self.strong else 0.6)
        text(self.title, 0, H / 2 - self.size * 0.7, W, self.size * 1.5, self.size, 0.95,
             LIGHT if self.strong else MONO)


class Gauge(ui.View):
    """One small gauge in the strip of all counters."""

    def __init__(self, owner, index):
        super().__init__()
        self.owner, self.index = owner, index
        self.background_color = None
        self.c = None
        self.selected = False

    def touch_ended(self, touch):
        self.owner.select(self.index)

    def draw(self):
        W, H = self.width, self.height
        brackets(1, 1, W - 2, H - 2, 0.8 if self.selected else 0.3)
        if self.selected:
            ui.set_color(ink(0.06))
            ui.Path.rect(1, 1, W - 2, H - 2).fill()
        cx, cy, r = W / 2.0, H * 0.42, min(W, H) * 0.32
        if self.c is None:  # the "+ NEW" tile
            ring(cx, cy, r, 0.35, 0.8)
            dots(cx, cy, r * 0.8, 24, 0.4)
            text('+', cx - r, cy - r * 0.6, 2 * r, r * 1.2, r * 0.9, 0.9, THIN)
            text('N E W', 0, H - 20, W, 12, 8, 0.7)
            return
        c = self.c
        f = frac(c)
        ring(cx, cy, r, 0.25, 0.6)
        ticks(cx, cy, r + 4, 40, 0.4, short=2, long=4, every=10, w=0.5)
        arc(cx, cy, r, TOP, TOP + TAU * f, 0.95, 3.0)
        dots(cx, cy, r * 0.8, 30, 0.35)
        v = short_value(c)
        size = 15 if len(v) <= 4 else (11 if len(v) <= 7 else 9)
        text(v, cx - r * 1.4, cy - size * 0.7, r * 2.8, size * 1.5, size, 0.95, LIGHT)
        label = ('%d%%' % round(f * 100)) if (c['kind'] == 'countdown' or c.get('goal')) else 'TALLY'
        text(label, 0, cy + r + 4, W, 11, 7, 0.55)
        text(spaced(c['name'])[:14], 0, H - 20, W, 12, 8, 0.8)


@log.instrument
class CounterView(ui.View):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.background_color = BG
        d = storage.load(APP, 'counters.json') or {}
        self.d = {'counters': [norm(c) for c in d.get('counters') or [{'name': 'Count', 'value': 0}]],
                  'sel': d.get('sel', 0)}
        self.undo = []
        rnd = random.Random(7)
        self.stars = [(rnd.random(), rnd.random(), rnd.random()) for _ in range(140)]
        self.dial = Dial(self)
        self.strip = Strip()
        self.minus = HudButton('−', lambda s: self.bump(-1), size=30, strong=True)
        self.plus = HudButton('+', lambda s: self.bump(1), size=30, strong=True)
        self.b_step = HudButton('STEP', self.on_step, 11)
        self.b_goal = HudButton('GOAL', self.on_goal, 11)
        self.b_undo = HudButton('UNDO', self.on_undo, 11)
        self.b_reset = HudButton('RESET', self.on_reset, 11)
        self.b_date = HudButton('SET DATE & TIME', self.on_date, 13, strong=True)
        self.b_restart = HudButton('RESTART', self.on_restart, 11)
        self.scroll = ui.ScrollView()
        self.scroll.background_color = None
        self.scroll.shows_horizontal_scroll_indicator = False
        self.gauges = []
        for v in (self.dial, self.strip, self.minus, self.plus, self.b_step, self.b_goal, self.b_undo,
                  self.b_reset, self.b_date, self.b_restart, self.scroll):
            self.add_subview(v)
        self.right_button_items = [ui.ButtonItem(title='⋯', action=self.on_more)]
        self.update_interval = 0.5
        self.refresh()

    # ---- state ----
    @property
    def cur(self):
        cs = self.d['counters']
        self.d['sel'] = max(0, min(self.d.get('sel', 0), len(cs) - 1))
        return cs[self.d['sel']]

    def save(self):
        storage.save(APP, 'counters.json', self.d)

    def refresh(self):
        c = self.cur
        self.dial.c = self.strip.c = c
        tally = c['kind'] == 'count'
        for b in (self.minus, self.plus, self.b_step, self.b_goal, self.b_undo, self.b_reset):
            b.hidden = not tally
        self.b_date.hidden = self.b_restart.hidden = tally
        self._gauges()
        for v in (self, self.dial, self.strip):
            v.set_needs_display()

    def _gauges(self):
        n = len(self.d['counters']) + 1
        while len(self.gauges) < n:
            g = Gauge(self, len(self.gauges))
            self.gauges.append(g)
            self.scroll.add_subview(g)
        while len(self.gauges) > n:
            self.scroll.remove_subview(self.gauges.pop())
        for i, g in enumerate(self.gauges):
            g.index = i
            g.c = self.d['counters'][i] if i < n - 1 else None
            g.selected = i == self.d['sel']
            g.set_needs_display()
        self._layout_gauges()

    def _layout_gauges(self):
        gw, gh, p = 92, max(60, self.scroll.height), 8
        for i, g in enumerate(self.gauges):
            g.frame = (p + i * (gw + p), 0, gw, gh)
        self.scroll.content_size = (p + len(self.gauges) * (gw + p), gh)

    # ---- layout / background ----
    def layout(self):
        W, H, p = self.width, self.height, 8
        y = 34
        gh = 112
        bh = 120
        dial = max(160, min(W - 2 * p, H - y - 64 - bh - gh - 4 * p))
        self.dial.frame = ((W - dial) / 2.0, y, dial, dial)
        y += dial + p
        self.strip.frame = (p, y, W - 2 * p, 56)
        y += 56 + p
        half = (W - 3 * p) / 2.0
        self.minus.frame = (p, y, half * 0.7, 64)
        self.plus.frame = (2 * p + half * 0.7, y, W - 3 * p - half * 0.7, 64)
        self.b_date.frame = (p, y, W - 2 * p, 64)
        y += 64 + p
        q = (W - 5 * p) / 4.0
        for i, b in enumerate((self.b_step, self.b_goal, self.b_undo, self.b_reset)):
            b.frame = (p + i * (q + p), y, q, 40)
        self.b_restart.frame = (p, y, W - 2 * p, 40)
        y += 40 + p
        self.scroll.frame = (0, y, W, max(60, H - y - p))
        self._layout_gauges()

    def draw(self):
        W, H = self.width, self.height
        p = ui.Path()
        for x, y, b in self.stars:
            s = 0.6 + b * 1.1
            p.append_path(ui.Path.oval(x * W, y * H, s, s))
        ui.set_color(ink(0.18))
        p.fill()
        n = len(self.d['counters'])
        downs = sum(1 for c in self.d['counters'] if c['kind'] == 'countdown')
        text('C O U N T E R S', 0, 4, W, 18, 15, 0.9, LIGHT)
        text('%d TALL%s  ·  %d COUNTDOWN%s' % (n - downs, 'Y' if n - downs == 1 else 'IES', downs,
                                               '' if downs == 1 else 'S'), 0, 21, W, 12, 7, 0.5)

    def update(self):
        # countdowns tick: redraw only what shows one
        if self.cur['kind'] == 'countdown':
            self.dial.set_needs_display()
            self.strip.set_needs_display()
        for g in self.gauges:
            if g.c is not None and g.c['kind'] == 'countdown':
                g.set_needs_display()
        if self.dial.flash > 0:
            self.dial.flash = max(0.0, self.dial.flash - 0.5)
            self.dial.set_needs_display()

    # ---- actions ----
    def select(self, i):
        if i >= len(self.d['counters']):
            self.on_add(None)
            return
        if i != self.d['sel']:
            self.d['sel'] = i
            haptics.tap(0)
            self.save()
            self.refresh()

    def dial_tapped(self):
        if self.cur['kind'] == 'count':
            self.bump(1)

    def bump(self, sign):
        c = self.cur
        dv = sign * c['step']
        self.undo.append((id(c), c['value']))
        c['value'] += dv
        c['hist'].append([round(time.time(), 1), dv])
        del c['hist'][:-HIST_MAX]
        self.dial.flash = 1.0
        haptics.tap(1 if sign > 0 else 0)
        if c.get('goal') and c['value'] == c['goal']:
            haptics.tap(2)
            console.hud_alert('%s: goal reached' % c['name'], 'success', 1.2)
        self.save()
        self.refresh()

    def on_undo(self, sender):
        c = self.cur
        for i in range(len(self.undo) - 1, -1, -1):
            if self.undo[i][0] == id(c):
                old = self.undo.pop(i)[1]
                c['hist'].append([round(time.time(), 1), old - c['value']])
                c['value'] = old
                self.save()
                self.refresh()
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
            s = console.input_alert('Goal', '0 for none. The dial fills toward it.', str(c.get('goal') or 0), 'Set')
            v = int(s)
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

    def _ask_date(self, title, name, when):
        try:
            r = dialogs.form_dialog(title, fields=[
                {'type': 'text', 'key': 'name', 'title': 'Name', 'value': name},
                {'type': 'datetime', 'key': 'when', 'title': 'Date & time', 'value': when}])
        except KeyboardInterrupt:
            return None
        if not r:
            return None
        w = r.get('when')
        if not isinstance(w, datetime):
            return None
        return (r.get('name') or name).strip() or name, w.timestamp()

    @log.bg
    def on_date(self, sender):
        c = self.cur
        r = self._ask_date('Countdown', c['name'], datetime.fromtimestamp(c['target']))
        if r:
            def f():
                c['name'], c['target'] = r
                if c['target'] <= c['start']:
                    c['start'] = time.time()
            self._apply(f)

    @log.bg
    def on_restart(self, sender):
        c = self.cur
        self._apply(lambda: c.__setitem__('start', time.time()))

    @log.bg
    def on_add(self, sender):
        kinds = ['Tally counter', 'Countdown to a date & time']
        k = dialogs.list_dialog('New', kinds)
        if k is None:
            return
        if k == kinds[0]:
            try:
                name = console.input_alert('New counter', '', '', 'Add').strip()
            except KeyboardInterrupt:
                return
            if not name:
                return
            c = norm({'kind': 'count', 'name': name})
        else:
            r = self._ask_date('New countdown', 'Countdown',
                               (datetime.now() + timedelta(days=1)).replace(second=0, microsecond=0))
            if not r:
                return
            c = norm({'kind': 'countdown', 'name': r[0], 'target': r[1], 'start': time.time()})

        def f():
            self.d['counters'].append(c)
            self.d['sel'] = len(self.d['counters']) - 1
        self._apply(f)
        _log.info('added %s', c['kind'])

    @log.bg
    def on_more(self, sender):
        c = self.cur
        opts = ['Rename', 'New…'] + (['Edit date & time'] if c['kind'] == 'countdown' else []) + \
            ['Move left', 'Delete']
        pick = dialogs.list_dialog(c['name'], opts)
        if pick == 'Rename':
            try:
                name = console.input_alert('Rename', '', c['name'], 'Save').strip()
            except KeyboardInterrupt:
                return
            if name:
                self._apply(lambda: c.__setitem__('name', name))
        elif pick == 'New…':
            self.on_add(None)
        elif pick == 'Edit date & time':
            self.on_date(None)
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
        self.update_interval = 0
        self.save()


def make_view():
    return CounterView()
