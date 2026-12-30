"""Countdowns to a date and time, in an animated sci-fi HUD (Pythonista scene).

Each countdown has a name, a target date/time, optional repeat (daily, weekly, monthly,
yearly) and an optional iOS notification when it ends. The selected one fills the dial:
days plus HH:MM:SS, a second-hand sweep, seconds/minutes/hours rings and progress since it
was set. Past the target it counts up (T+), or rolls to the next date if it repeats.

Data: data/countdown/countdowns.json. Countdowns made in the old combined Counter app are
moved here the first time either app opens.
"""
import calendar
import json
import time
from datetime import datetime, timedelta

import ui
import console
import dialogs
from objc_util import on_main_thread

from ptlib import storage, haptics, log, hud
from ptlib.hud import ink, ring, ticks, dots, dashes, polygon, disc, text, radial_labels, brackets, TOP, THIN

_log = log.get('countdown')
TITLE = 'Countdown'
APP = 'countdown'
REPEATS = ['none', 'daily', 'weekly', 'monthly', 'yearly']


# ---------------------------------------------------------------- model
def norm(c):
    now = time.time()
    c.setdefault('name', 'Countdown')
    c.setdefault('target', now + 86400)
    c.setdefault('start', now)
    c.setdefault('repeat', 'none')
    c.setdefault('alert', True)
    c.setdefault('nid', None)
    c['kind'] = 'countdown'
    return c


def migrate():
    """Move countdowns out of the old combined counter file (once; idempotent)."""
    old = storage.load('counter', 'counters.json')
    if not old or not any(c.get('kind') == 'countdown' for c in old.get('counters') or []):
        return 0
    moved = [norm(dict(c)) for c in old['counters'] if c.get('kind') == 'countdown']
    d = storage.load(APP, 'countdowns.json') or {'items': [], 'sel': 0}
    have = {(c['name'], round(c['target'])) for c in d['items']}
    d['items'] += [c for c in moved if (c['name'], round(c['target'])) not in have]
    storage.save(APP, 'countdowns.json', d)
    old['counters'] = [c for c in old['counters'] if c.get('kind') != 'countdown']
    old['sel'] = 0
    storage.save('counter', 'counters.json', old)
    _log.info('moved %d countdown(s) from Counter', len(moved))
    return len(moved)


def advance(t, rep):
    if rep == 'daily':
        return t + timedelta(days=1)
    if rep == 'weekly':
        return t + timedelta(days=7)
    if rep == 'monthly':
        y, m = (t.year + 1, 1) if t.month == 12 else (t.year, t.month + 1)
        return t.replace(year=y, month=m, day=min(t.day, calendar.monthrange(y, m)[1]))
    if rep == 'yearly':
        y = t.year + 1
        return t.replace(year=y, day=min(t.day, calendar.monthrange(y, t.month)[1]))
    return t


def roll(c, now=None):
    """For a repeating countdown whose target has passed, move it to the next occurrence."""
    now = time.time() if now is None else now
    rep = c.get('repeat') or 'none'
    if rep not in REPEATS[1:] or c['target'] > now:
        return False
    t = datetime.fromtimestamp(c['target'])
    prev = t
    for _ in range(5000):
        if t.timestamp() > now:
            break
        prev, t = t, advance(t, rep)
    c['start'], c['target'] = prev.timestamp(), t.timestamp()
    return True


def frac(c, now=None):
    now = time.time() if now is None else now
    span = c['target'] - c['start']
    return 1.0 if span <= 0 else max(0.0, min(1.0, (now - c['start']) / span))


def split(seconds):
    s = int(abs(seconds))
    return s // 86400, s // 3600 % 24, s // 60 % 60, s % 60


def parts(c, now=None):
    now = time.time() if now is None else now
    rem = c['target'] - now
    d, h, m, s = split(rem)
    return ('T-' if rem >= 0 else 'T+'), d, h, m, s, rem


def short_value(c, now=None):
    sign, d, h, m, s, rem = parts(c, now)
    if d:
        return '%s%dd %02dh' % (sign, d, h)
    return '%s%02d:%02d:%02d' % (sign, h, m, s)


# ---------------------------------------------------------------- notifications
def _cancel(c):
    nid = c.get('nid')
    c['nid'] = None
    if nid is None:
        return
    try:
        import notification
        notification.cancel(nid)
    except Exception:
        _log.debug('cancel notification failed', exc_info=True)


def schedule(c):
    """(Re)schedule the end-of-countdown notification for c."""
    _cancel(c)
    if not c.get('alert', True):
        return
    delay = c['target'] - time.time()
    if delay <= 1:
        return
    msg = '%s: countdown reached' % c['name']
    try:
        import notification
        try:
            n = notification.schedule(msg, delay=delay, sound_name='default', title='Countdown')
        except TypeError:
            n = notification.schedule(msg, delay, 'default')
        try:
            json.dumps(n)
            c['nid'] = n
        except (TypeError, ValueError):
            c['nid'] = str(n) if n is not None else None
        _log.info('notification scheduled in %.0f s', delay)
    except Exception:
        _log.exception('schedule notification failed')


# ---------------------------------------------------------------- animated dial
class CountdownScene(hud.HudScene):
    last = None  # (id, second) shown

    def build_dial(self, node, R):
        self.last = None
        self.reached = False
        self.texture_ring(node, lambda c: (polygon(c, c, R * 0.99, 6, TOP, 0.22),
                                           ring(c, c, R * 0.93, 0.25, 0.6),
                                           ticks(c, c, R * 0.93, 120, 0.55, short=3, long=8, every=10),
                                           radial_labels(c, c, R * 0.86, ['%02d' % (k * 5) for k in range(12)],
                                                         7, 0.5)))
        self.secs = hud.SegRing(node, R * 0.775, 60, tangent=1.6, radial=R * 0.05, on=0.95, off=0.12)
        self.mins = hud.SegRing(node, R * 0.705, 60, radial=R * 0.055, on=0.80, off=0.08, fill=0.86)
        self.hours = hud.SegRing(node, R * 0.635, 24, radial=R * 0.032, on=0.70, off=0.12, fill=0.8)
        self.prog = hud.SegRing(node, R * 0.585, 120, radial=2.0, on=0.95, off=0.16, fill=0.92)
        self.texture_ring(node, lambda c: dots(c, c, R * 0.553, 72, 0.45), period=120)
        self.texture_ring(node, lambda c: dashes(c, c, R * 0.525, 36, 0.3, 0.8, 0.4), period=200,
                          clockwise=False)
        self.texture_ring(node, lambda c: (disc(c, c, R * 0.5, (0, 0, 0, 0.92)),
                                           ring(c, c, R * 0.5, 0.5, 1.0)), z=1)
        self.hand = self.sweep(node, R * 0.49, span=1.4, z=2, alpha=0.32)
        r = R * 0.5
        self.name_lb = self.label(node, '', 10, alpha=0.7, y=r * 0.62)
        self.days_lb = self.label(node, '', 11, alpha=0.85, y=r * 0.33)
        self.clock_lb = self.label(node, '', r * 0.36, THIN, alpha=0.97, y=0)
        self.units_lb = self.label(node, 'H R S       M I N       S E C', 7, alpha=0.45, y=-r * 0.26)
        self.when_lb = self.label(node, '', 8, alpha=0.6, y=-r * 0.5)
        self.tick(force=True, animate=False)

    def tick(self, force=False, animate=True):
        owner = self.owner
        if self.dial is None or owner is None:
            return
        if not owner.items:
            if self.last != 'empty':
                self.last = 'empty'
                self.name_lb.text = 'N O   C O U N T D O W N S'
                self.days_lb.text = ''
                self.clock_lb.text = '--:--:--'
                self.when_lb.text = 'T A P   +   N E W'
                for r_ in (self.secs, self.mins, self.hours, self.prog):
                    r_.set(0, False)
            return
        now = time.time()
        c = owner.cur
        changed_item = self.last is None or not isinstance(self.last, tuple) or self.last[0] != id(c)
        # second hand: one smooth turn a minute
        self.hand.rotation = -hud.TAU * ((now % 60.0) / 60.0)
        if roll(c, now):  # a repeating countdown just hit zero: celebrate, then show the next one
            owner.rolled(c)
            if not changed_item:
                self.boom()
            changed_item = True
        key = (id(c), int(now))
        if key == self.last and not force:
            return
        self.last = key
        sign, d, h, m, s, rem = parts(c, now)
        up = rem < 0
        anim = animate and not changed_item
        self.secs.set(s, anim, stagger=0.0, dur=0.25)
        if anim:
            self.secs.blink(s if not up else s - 1, 1.0)
        self.mins.set(m, animate)
        self.hours.set(h, animate)
        self.prog.set(frac(c, now) * 120, animate, stagger=0.003)
        self.name_lb.text = hud.spaced(c['name'])[:28]
        self.days_lb.text = '%s %d DAY%s' % (sign, d, '' if d == 1 else 'S')
        self.clock_lb.text = '%02d:%02d:%02d' % (h, m, s)
        rep = c.get('repeat') or 'none'
        when = datetime.fromtimestamp(c['target']).strftime('%a %d %b %Y  %H:%M').upper()
        self.when_lb.text = ('R E A C H E D' if up else when) + ('' if rep == 'none' else '  ·  ' + rep.upper())
        if anim and s == 0 and not up:
            self.shock(0.5, 0.75, 0.5, 0.6, 1.2)  # each minute
        if changed_item:
            self.reached = up
        elif up and not self.reached:
            self.reached = True
            self.boom()
        elif not up:
            self.reached = False

    def boom(self):
        for k in range(4):
            A = hud.scene.Action
            self.dial.run_action(A.sequence(A.wait(0.15 * k), A.call(
                lambda: self.shock(0.45, 1.25, 0.95, 1.0, 2.5))))
        for r_ in (self.secs, self.mins, self.hours, self.prog):
            r_.flash_all()
        self.punch(self.clock_lb, 1.3)
        if self.owner is not None:
            self.owner.reached_now()

    def selected(self):
        self.last = None
        self.tick(force=True)
        self.shock(0.3, 0.9, 0.5, 0.5, 1.0)
        self.punch(self.clock_lb, 1.12)


# ---------------------------------------------------------------- ui pieces
class Timeline(ui.View):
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
        x0, x1, y0, y1 = 10, W - 10, 14, H - 10
        f = frac(c)
        ui.set_color(ink(0.15))
        ui.Path.rect(x0, y0 + 6, x1 - x0, y1 - y0 - 12).fill()
        n = 48
        bw = (x1 - x0) / float(n)
        for i in range(n):
            if (i + 0.5) / n <= f:
                ui.set_color(ink(0.65))
                ui.Path.rect(x0 + i * bw + 0.5, y0 + 6, bw - 1, y1 - y0 - 12).fill()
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


@log.instrument
class CountdownView(ui.View):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.background_color = hud.BG
        try:
            migrate()
        except Exception:
            _log.exception('migration failed')
        d = storage.load(APP, 'countdowns.json') or {}
        self.items = [norm(c) for c in d.get('items') or []]
        self.sel = d.get('sel', 0)
        for c in self.items:
            if roll(c):
                schedule(c)
        self.scn = CountdownScene()
        self.scn.owner = self
        self.sv = hud.scene_view(self.scn)
        self.header = hud.Header('Countdowns', self._sub)
        self.timeline = Timeline()
        self.b_date = hud.HudButton('SET DATE & TIME', self.on_date, 13, strong=True)
        self.b_restart = hud.HudButton('RESTART', self.on_restart, 11)
        self.b_repeat = hud.HudButton('REPEAT', self.on_repeat, 11)
        self.b_alert = hud.HudButton('ALERT', self.on_alert, 11)
        self.empty = hud.HudButton('+ NEW COUNTDOWN', self.on_add, 15, strong=True)
        self.gauges = hud.GaugeStrip(self)
        for v in (self.sv, self.header, self.timeline, self.b_date, self.b_restart, self.b_repeat,
                  self.b_alert, self.gauges, self.empty):
            self.add_subview(v)
        self.right_button_items = [ui.ButtonItem(title='⋯', action=self.on_more)]
        self.update_interval = 1.0
        self.refresh()

    def _sub(self):
        n = len(self.items)
        nxt = min([c['target'] for c in self.items if c['target'] > time.time()] or [0])
        tail = ''
        if nxt:
            tail = '  ·  NEXT ' + datetime.fromtimestamp(nxt).strftime('%d %b %H:%M').upper()
        return '%d COUNTDOWN%s%s' % (n, '' if n == 1 else 'S', tail)

    # ---- state
    @property
    def cur(self):
        self.sel = max(0, min(self.sel, len(self.items) - 1))
        return self.items[self.sel]

    def save(self):
        storage.save(APP, 'countdowns.json', {'items': self.items, 'sel': self.sel})

    def refresh(self):
        has = bool(self.items)
        for v in (self.timeline, self.b_date, self.b_restart, self.b_repeat, self.b_alert):
            v.hidden = not has
        self.empty.hidden = has
        self.timeline.c = self.cur if has else None
        if has:
            c = self.cur
            self.b_repeat.title = 'REPEAT · %s' % (c.get('repeat') or 'none').upper()
            self.b_alert.title = 'ALERT · %s' % ('ON' if c.get('alert', True) else 'OFF')
            self.scn.last = None
        self.gauges.sync(self.items, self.sel)
        for v in (self.header, self.timeline, self.b_repeat, self.b_alert):
            v.set_needs_display()

    def gauge_info(self, c):
        f = frac(c)
        return short_value(c), f, '%d%%' % round(f * 100), c['name']

    def update(self):
        self.gauges.redraw()
        self.timeline.set_needs_display()

    def rolled(self, c):
        schedule(c)
        self.save()
        self.refresh()

    def reached_now(self):
        haptics.tap(2)
        console.hud_alert('%s: reached' % self.cur['name'], 'success', 1.5)

    # ---- layout
    def layout(self):
        W, H, p = self.width, self.height, 8
        self.sv.frame = (0, 0, W, H)
        self.header.frame = (0, 0, W, 34)
        y, gh, ch = 34, 112, 64 + 40 + 56 + 3 * p
        dial = max(160, min(W - 2 * p, H - y - ch - gh - 2 * p))
        self.scn.place(W / 2.0, y + dial / 2.0, dial)
        y += dial + p
        self.timeline.frame = (p, y, W - 2 * p, 56)
        y += 56 + p
        self.b_date.frame = (p, y, W - 2 * p, 64)
        self.empty.frame = (p, y, W - 2 * p, 64)
        y += 64 + p
        q = (W - 4 * p) / 3.0
        for i, b in enumerate((self.b_restart, self.b_repeat, self.b_alert)):
            b.frame = (p + i * (q + p), y, q, 40)
        y += 40 + p
        self.gauges.frame = (0, y, W, max(60, H - y - p))
        self.gauges.place()

    # ---- actions
    def select(self, i):
        if i >= len(self.items):
            self.on_add(None)
            return
        if i != self.sel:
            self.sel = i
            haptics.tap(0)
            self.save()
            self.refresh()
            self.scn.selected()

    @on_main_thread
    def _apply(self, fn, resched=None):
        fn()
        if resched is not None:
            schedule(resched)
        self.save()
        self.refresh()
        self.scn.selected()

    def _ask(self, title, c):
        rep = c.get('repeat') or 'none'
        try:
            r = dialogs.form_dialog(title, fields=[
                {'type': 'text', 'key': 'name', 'title': 'Name', 'value': c['name']},
                {'type': 'datetime', 'key': 'when', 'title': 'Date & time',
                 'value': datetime.fromtimestamp(c['target'])},
                {'type': 'switch', 'key': 'alert', 'title': 'Notify me when it ends',
                 'value': bool(c.get('alert', True))}])
        except KeyboardInterrupt:
            return None
        if not r or not isinstance(r.get('when'), datetime):
            return None
        return {'name': (r.get('name') or c['name']).strip() or c['name'], 'target': r['when'].timestamp(),
                'alert': bool(r.get('alert', True)), 'repeat': rep}

    @log.bg
    def on_add(self, sender):
        base = norm({'name': 'Countdown',
                     'target': (datetime.now() + timedelta(days=1)).replace(second=0, microsecond=0).timestamp()})
        r = self._ask('New countdown', base)
        if not r:
            return
        c = norm(dict(base, start=time.time(), **r))

        def f():
            self.items.append(c)
            self.sel = len(self.items) - 1
        self._apply(f, resched=c)
        _log.info('added countdown (repeat %s, alert %s)', c['repeat'], c['alert'])

    @log.bg
    def on_date(self, sender):
        c = self.cur
        r = self._ask('Countdown', c)
        if not r:
            return

        def f():
            c.update(r)
            if c['target'] <= c['start'] or c['start'] > time.time():
                c['start'] = time.time()
        self._apply(f, resched=c)

    def on_restart(self, sender):
        c = self.cur
        self._apply(lambda: c.__setitem__('start', time.time()))

    @log.bg
    def on_repeat(self, sender):
        c = self.cur
        pick = dialogs.list_dialog('Repeat', [r.capitalize() for r in REPEATS])
        if pick:
            self._apply(lambda: c.__setitem__('repeat', pick.lower()), resched=c)

    def on_alert(self, sender):
        c = self.cur
        self._apply(lambda: c.__setitem__('alert', not c.get('alert', True)), resched=c)
        console.hud_alert('Alert %s' % ('on' if c['alert'] else 'off'), 'success', 0.7)

    @log.bg
    def on_more(self, sender):
        if not self.items:
            self.on_add(None)
            return
        c = self.cur
        pick = dialogs.list_dialog(c['name'], ['Rename', 'Edit date & time', 'New countdown', 'Move left',
                                               'Delete'])
        if pick == 'Rename':
            try:
                name = console.input_alert('Rename', '', c['name'], 'Save').strip()
            except KeyboardInterrupt:
                return
            if name:
                self._apply(lambda: c.__setitem__('name', name), resched=c)
        elif pick == 'Edit date & time':
            self.on_date(None)
        elif pick == 'New countdown':
            self.on_add(None)
        elif pick == 'Move left':
            i = self.sel
            if i > 0:
                def f():
                    self.items[i - 1], self.items[i] = self.items[i], self.items[i - 1]
                    self.sel = i - 1
                self._apply(f)
        elif pick == 'Delete':
            try:
                console.alert('Delete', 'Delete "%s"?' % c['name'], 'Delete')
            except KeyboardInterrupt:
                return

            def f():
                _cancel(c)
                self.items.remove(c)
                self.sel = max(0, self.sel - 1)
            self._apply(f)

    def stop(self):
        self.update_interval = 0
        self.save()
        try:
            self.sv.paused = True
        except Exception:
            pass


def make_view():
    return CountdownView()
