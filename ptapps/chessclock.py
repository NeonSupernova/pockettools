"""Chess clock for two players sharing one phone.

Lay the phone flat between the players. Each owns half the screen; the top
half is drawn upside down so it reads correctly from across the table. Press
your own half after you move: your clock stops and your opponent's starts.
Before the game, the first press starts the *other* side's clock, as on a
physical clock (Black presses to start White).

Time controls: presets from bullet to classical, or custom per side (for
handicaps), with Fischer increment (seconds added after each move) or US
delay (the clock waits that long each move before counting down). Pause
stops both clocks; a paused game survives leaving the app. Time is measured
with time.monotonic(), so the display rate never affects accuracy.
"""
import math
import time

import ui
import console
import dialogs
from objc_util import on_main_thread

from ptlib import theme, storage, haptics, log
from ptlib.ticker import Ticker

_log = log.get('chessclock')
TITLE = 'Chess Clock'
APP = 'chessclock'
LOW = 20.0   # seconds: show tenths and the warning colour below this

PRESETS = [  # (name, minutes, increment seconds)
    ('Bullet 1+0', 1, 0), ('Bullet 2+1', 2, 1), ('Blitz 3+0', 3, 0), ('Blitz 3+2', 3, 2),
    ('Blitz 5+0', 5, 0), ('Blitz 5+3', 5, 3), ('Rapid 10+0', 10, 0), ('Rapid 10+5', 10, 5),
    ('Rapid 15+10', 15, 10), ('Classical 30+0', 30, 0), ('Classical 30+20', 30, 20),
    ('Classical 90+30', 90, 30),
]
DEFAULT = {'base': [300, 300], 'inc': [3, 3], 'mode': 'fischer', 'names': ['Bottom', 'Top'], 'label': 'Blitz 5+3'}


class Clock(object):
    """Two-player clock state. Player 0 is the bottom half, 1 the top. `now` is injectable for tests."""

    def __init__(self, base=(300, 300), inc=(0, 0), mode='fischer', now=time.monotonic):
        self.base, self.inc, self.mode, self.now = list(base), list(inc), mode, now
        self.remaining = [float(b) for b in base]
        self.moves = [0, 0]
        self.active = None      # whose clock runs (or would run, when paused)
        self.running = False
        self.flagged = None     # player who ran out
        self.turn_used = 0.0    # seconds of the current turn before the last pause
        self.turn_start = None  # monotonic start of the current running stretch

    def _turn_elapsed(self):
        return self.turn_used + (self.now() - self.turn_start if self.running else 0.0)

    def _charge(self, elapsed):
        """Clock time a turn of `elapsed` seconds costs (US delay: the first inc seconds are free)."""
        if self.mode == 'delay':
            return max(0.0, elapsed - self.inc[self.active])
        return elapsed

    def time_left(self, p):
        if p == self.active and self.flagged is None:
            return self.remaining[p] - self._charge(self._turn_elapsed())
        return self.remaining[p]

    def started(self):
        return self.active is not None

    def press(self, p):
        """Player p pressed their half. Returns True if the clocks changed."""
        if self.flagged is not None:
            return False
        if self.active is None:            # first press starts the other side
            self._start_turn(1 - p)
            return True
        if p != self.active or not self.running:
            return False                   # not your turn (or paused): ignore stray taps
        left = self.time_left(p)
        if left <= 0:
            return self.check_flag()
        self.remaining[p] = left + (self.inc[p] if self.mode == 'fischer' else 0)
        self.moves[p] += 1
        self._start_turn(1 - p)
        return True

    def _start_turn(self, p):
        self.active, self.running = p, True
        self.turn_used, self.turn_start = 0.0, self.now()

    def pause(self):
        if self.running:
            self.turn_used = self._turn_elapsed()
            self.running = False

    def resume(self):
        if self.active is not None and not self.running and self.flagged is None:
            self.running, self.turn_start = True, self.now()

    def check_flag(self):
        """Call regularly: True the moment the running side's time hits zero."""
        if self.running and self.time_left(self.active) <= 0:
            self.remaining[self.active] = 0.0
            self.flagged, self.running = self.active, False
            return True
        return False

    # ---- persistence (a paused snapshot) ----
    def to_dict(self):
        self.pause()
        return {'base': self.base, 'inc': self.inc, 'mode': self.mode, 'remaining': self.remaining,
                'moves': self.moves, 'active': self.active, 'flagged': self.flagged, 'turn_used': self.turn_used}

    @classmethod
    def from_dict(cls, d, now=time.monotonic):
        c = cls(d['base'], d['inc'], d.get('mode', 'fischer'), now)
        c.remaining, c.moves = [float(x) for x in d['remaining']], list(d['moves'])
        c.active, c.flagged, c.turn_used = d.get('active'), d.get('flagged'), float(d.get('turn_used', 0))
        return c


def fmt(seconds):
    """h:mm:ss, m:ss, or m:ss.t under LOW seconds."""
    s = max(0.0, seconds)
    if s < LOW:
        return '%d:%04.1f' % (int(s // 60), math.floor((s % 60) * 10) / 10.0)
    s = int(math.ceil(s))
    h, rem = divmod(s, 3600)
    return '%d:%02d:%02d' % (h, rem // 60, rem % 60) if h else '%d:%02d' % (rem // 60, rem % 60)


def describe(settings):
    b, i, m = settings['base'], settings['inc'], settings['mode']

    def one(k):
        mins = b[k] / 60.0
        t = ('%g' % mins) if mins >= 1 else '%ds' % b[k]
        return t + ('+%d' % i[k] if i[k] and m == 'fischer' else (' d%d' % i[k] if i[k] else ''))
    same = b[0] == b[1] and i[0] == i[1]
    return (one(0) if same else '%s vs %s' % (one(0), one(1))) + (' delay' if m == 'delay' and any(i) else '')


class _Half(ui.View):
    """One player's half: reacts on touch-down, like a real clock button."""

    def __init__(self, owner, player):
        super().__init__()
        self.owner, self.player = owner, player
        self.corner_radius = 16
        self.time_lbl = theme.label('', 80, theme.TEXT, mono=True)
        self.time_lbl.font = (theme.MONO + '-Bold', 80)
        self.info_lbl = theme.label('', 16, theme.MUTED)
        for v in (self.time_lbl, self.info_lbl):
            v.touch_enabled = False
            self.add_subview(v)

    def layout(self):
        w, h = self.width, self.height
        size = max(40, min(110, w / 5.2, h / 2.6))
        self.time_lbl.font = (theme.MONO + '-Bold', size)
        self.time_lbl.frame = (0, h / 2.0 - size * 0.7, w, size * 1.3)
        self.info_lbl.frame = (0, h / 2.0 + size * 0.65, w, 24)

    def touch_began(self, touch):
        self.owner.press(self.player)


@log.instrument
class ChessClockView(ui.View):
    def __init__(self):
        super().__init__()
        self.background_color = theme.BG
        self.settings = dict(DEFAULT, **(storage.load(APP, 'settings.json') or {}))
        saved = storage.load(APP, 'game.json')
        self.clock = Clock.from_dict(saved) if saved else self._new_clock()
        self.halves = [_Half(self, 0), _Half(self, 1)]
        self.halves[1].transform = ui.Transform.rotation(math.pi)  # faces the player across the table
        self.pause_btn = theme.button('Pause', self.on_pause, size=16, bg=theme.PANEL_HI)
        self.reset_btn = theme.button('Reset', self.on_reset, size=16)
        self.set_btn = theme.button('Time', self.on_settings, size=16)
        self.mid_lbl = theme.label('', 12, theme.MUTED)
        for v in self.halves + [self.pause_btn, self.reset_btn, self.set_btn, self.mid_lbl]:
            self.add_subview(v)
        self._awake = None
        self.ticker = Ticker(0.05, self.tick, self)
        self.ticker.start()
        self.refresh()

    def _new_clock(self):
        s = self.settings
        return Clock(s['base'], s['inc'], s['mode'])

    # ---- layout / drawing ----
    def layout(self):
        W, H, p = self.width, self.height, 8
        bar = 56
        half = (H - bar - 4 * p) / 2.0
        self.halves[1].frame = (p, p, W - 2 * p, half)
        y = p + half + p
        bw = (W - 4 * p) / 3.0
        for i, b in enumerate((self.reset_btn, self.pause_btn, self.set_btn)):
            b.frame = (p + i * (bw + p), y, bw, bar - 14)
        self.mid_lbl.frame = (p, y + bar - 14, W - 2 * p, 14)
        self.halves[0].frame = (p, y + bar + p, W - 2 * p, half)

    def refresh(self):
        c = self.clock
        names = self.settings['names']
        for p, h in enumerate(self.halves):
            left = c.time_left(p)
            h.time_lbl.text = fmt(left)
            turn = c.active == p
            if c.flagged == p:
                bg, fg, info = theme.RED, theme.BG, '%s: time is up' % names[p]
            elif c.flagged is not None:
                bg, fg, info = theme.GREEN, theme.BG, '%s wins on time' % names[p]
            elif turn and c.running:
                bg, fg = (theme.RED if left < 10 else theme.AMBER), theme.BG
                info = '%s · move %d' % (names[p], c.moves[p] + 1)
            else:
                bg, fg = theme.PANEL, (theme.TEXT if not turn else theme.AMBER)
                info = '%s · %d moves' % (names[p], c.moves[p])
                if not c.started():
                    info = '%s · press to start the other clock' % names[p]
                elif turn:
                    info = '%s · paused' % names[p]
            h.background_color = bg
            h.time_lbl.text_color = fg
            h.info_lbl.text_color = fg if bg != theme.PANEL else theme.MUTED
            h.info_lbl.text = info
        if c.flagged is not None:
            self.pause_btn.title = 'Game over'
        else:
            self.pause_btn.title = 'Resume' if (c.started() and not c.running) else 'Pause'
        self.pause_btn.enabled = c.started() and c.flagged is None
        self.pause_btn.alpha = 1.0 if self.pause_btn.enabled else 0.5
        self.mid_lbl.text = describe(self.settings)
        if c.running != self._awake:  # keep the screen on mid-game (native call: only on change)
            self._awake = c.running
            console.set_idle_timer_disabled(c.running)

    # ---- clock events ----
    def tick(self):
        if self.clock.check_flag():
            _log.info('flag: player %d', self.clock.flagged)
            haptics.tap(2)
            self.save()
        self.refresh()

    def press(self, p):
        if self.clock.press(p):
            haptics.tap(1)
            self.refresh()

    def on_pause(self, sender):
        c = self.clock
        if c.running:
            c.pause()
        else:
            c.resume()
        self.save()
        self.refresh()

    @log.bg
    def on_reset(self, sender):
        if self.clock.started() and self.clock.flagged is None:
            try:
                console.alert('Reset clock', 'Start a new game with %s?' % describe(self.settings), 'Reset')
            except KeyboardInterrupt:
                return
        self._reset()

    @on_main_thread
    def _reset(self):
        self.clock = self._new_clock()
        storage.save(APP, 'game.json', None)
        self.refresh()

    @log.bg
    def on_settings(self, sender):
        self._pause_main()
        names = [n for n, _, _ in PRESETS] + ['Custom…']
        pick = dialogs.list_dialog('Time control (now %s)' % describe(self.settings), names)
        if pick is None:
            return
        s = dict(self.settings)
        if pick != 'Custom…':
            _, mins, inc = PRESETS[names.index(pick)]
            s.update(base=[mins * 60] * 2, inc=[inc] * 2, mode='fischer', label=pick)
        else:
            s = self._custom(s)
            if s is None:
                return
        self._apply_settings(s)

    def _custom(self, s):
        b, i, nm = s['base'], s['inc'], s['names']
        r = dialogs.form_dialog(title='Custom time control', sections=[
            ('Bottom player', [
                {'type': 'text', 'key': 'n0', 'title': 'Name', 'value': nm[0]},
                {'type': 'number', 'key': 'm0', 'title': 'Minutes', 'value': '%g' % (b[0] / 60.0)},
                {'type': 'number', 'key': 'i0', 'title': 'Increment / delay (s)', 'value': str(i[0])}]),
            ('Top player', [
                {'type': 'text', 'key': 'n1', 'title': 'Name', 'value': nm[1]},
                {'type': 'number', 'key': 'm1', 'title': 'Minutes', 'value': '%g' % (b[1] / 60.0)},
                {'type': 'number', 'key': 'i1', 'title': 'Increment / delay (s)', 'value': str(i[1])}]),
            ('Mode', [{'type': 'switch', 'key': 'delay', 'title': 'Delay instead of increment',
                       'value': s['mode'] == 'delay'}]),
        ])
        if not r:
            return None
        try:
            base = [max(1, int(round(float(r['m%d' % k] or 0) * 60))) for k in (0, 1)]
            inc = [max(0, int(float(r['i%d' % k] or 0))) for k in (0, 1)]
        except ValueError:
            console.hud_alert('Numbers only', 'error')
            return None
        names = [(r['n%d' % k] or '').strip() or DEFAULT['names'][k] for k in (0, 1)]
        return dict(s, base=base, inc=inc, names=names, mode='delay' if r['delay'] else 'fischer', label='Custom')

    @on_main_thread
    def _pause_main(self):
        self.clock.pause()
        self.save()
        self.refresh()

    @on_main_thread
    def _apply_settings(self, s):
        self.settings = s
        storage.save(APP, 'settings.json', s)
        self.clock = self._new_clock()
        storage.save(APP, 'game.json', None)
        _log.info('time control: %s', describe(s))
        self.refresh()

    def save(self):
        c = self.clock
        running = c.running
        storage.save(APP, 'game.json', c.to_dict() if c.started() and c.flagged is None else None)
        if running:
            c.resume()  # to_dict pauses to snapshot; keep playing

    def stop(self):
        self.ticker.stop()
        self.clock.pause()
        self.save()
        console.set_idle_timer_disabled(False)


def make_view():
    return ChessClockView()
