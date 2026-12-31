"""Named tally counters with a clicks-over-time chart.

Big + to count, − and Reset below. Every click is timestamped; the chart shows clicks per
bin over the last hour, 24 h, 7 days or 30 days (+ clicks up, − clicks down) with totals.
Tap a row to select, tap the selected row to rename, swipe to delete.
Countdowns live in their own app (Countdown); old countdown entries are moved there.

Data: data/counter/counters.json  ({'counters': [{name, value, step, hist: [[t, dv], ...]}], ...}).
"""
import time

import ui
import console
from objc_util import on_main_thread

from ptlib import theme, storage, haptics, log

_log = log.get('counter')
TITLE = 'Counter'
APP = 'counter'
HIST_MAX = 20000          # clicks kept per counter (enough for 30 days of heavy use)

# (label, span seconds, bins, bin label, period words, left-edge label)
PERIODS = [('1H', 3600.0, 30, '2 min', 'hour', '−60 min'),
           ('24H', 86400.0, 24, 'hour', '24 h', '−24 h'),
           ('7D', 7 * 86400.0, 28, '6 h', '7 days', '−7 d'),
           ('30D', 30 * 86400.0, 30, 'day', '30 days', '−30 d')]


# ---------------------------------------------------------------- model
def norm(c):
    c.setdefault('name', 'Count')
    c.setdefault('value', 0)
    c.setdefault('step', 1)
    c.setdefault('goal', 0)
    c.setdefault('hist', [])
    c['kind'] = 'count'
    return c


def clicks(c, span, bins, now=None):
    """Per bin over the last `span` seconds (oldest first): (up clicks, down clicks)."""
    now = time.time() if now is None else now
    up, down = [0] * bins, [0] * bins
    for t, dv in c.get('hist', []):
        age = now - t
        if 0 <= age < span:
            i = bins - 1 - int(age / span * bins)
            if dv > 0:
                up[i] += 1
            elif dv < 0:
                down[i] += 1
    return up, down


def net(c, span, now=None):
    now = time.time() if now is None else now
    return sum(dv for t, dv in c.get('hist', []) if 0 <= now - t < span)


def load():
    try:
        from ptapps import countdown
        countdown.migrate()
    except Exception:
        _log.exception('countdown migration failed')
    d = storage.load(APP, 'counters.json') or {}
    cs = [norm(c) for c in (d.get('counters') or []) if c.get('kind', 'count') == 'count']
    return {'counters': cs or [norm({'name': 'Count'})], 'sel': d.get('sel', 0),
            'period': d.get('period', 1)}


# ---------------------------------------------------------------- chart
class ClickChart(ui.View):
    def __init__(self):
        super().__init__()
        self.background_color = theme.PANEL
        self.corner_radius = 10
        self.c = None
        self.period = 1

    def draw(self):
        c = self.c
        if c is None:
            return
        name, span, bins, binlab, words, left = PERIODS[self.period]
        up, down = clicks(c, span, bins)
        W, H = self.width, self.height
        n_up, n_down = sum(up), sum(down)
        head = '%d click%s' % (n_up + n_down, '' if n_up + n_down == 1 else 's')
        if n_down:
            head += '  (+%d / −%d)' % (n_up, n_down)
        head += '  ·  net %+d' % net(c, span)
        ui.draw_string(head, rect=(10, 6, W - 20, 16), font=(theme.BOLD, 12), color=theme.TEXT)
        peak = max(up)
        sub = 'last %s · per %s' % (words, binlab) + (' · peak %d' % peak if peak else '')
        ui.draw_string(sub, rect=(10, 22, W - 20, 14), font=(theme.FONT, 10), color=theme.MUTED)
        x0, x1, y0, y1 = 10, W - 10, 42, H - 18
        mid = y1 - (y1 - y0) * (0.25 if n_down else 0.0)
        top = max(max(up), max(down), 1)
        bw = (x1 - x0) / float(bins)
        g = ui.Path()
        g.move_to(x0, mid)
        g.line_to(x1, mid)
        g.line_width = 0.5
        ui.set_color(theme.MUTED)
        g.stroke()
        for i in range(bins):
            if up[i]:
                h = (mid - y0) * up[i] / float(top)
                ui.set_color(theme.CYAN)
                ui.Path.rounded_rect(x0 + i * bw + 1, mid - h, max(1, bw - 2), h, 2).fill()
            if down[i]:
                h = (y1 - mid) * down[i] / float(top)
                ui.set_color(theme.RED)
                ui.Path.rounded_rect(x0 + i * bw + 1, mid, max(1, bw - 2), h, 2).fill()
        if not (n_up or n_down):
            ui.draw_string('no clicks in this period', rect=(0, (y0 + y1) / 2 - 8, W, 16),
                           font=(theme.FONT, 11), color=theme.MUTED, alignment=ui.ALIGN_CENTER)
        ui.draw_string(left, rect=(x0, H - 15, 80, 12), font=(theme.FONT, 9), color=theme.MUTED)
        ui.draw_string('now', rect=(x1 - 60, H - 15, 60, 12), font=(theme.FONT, 9), color=theme.MUTED,
                       alignment=ui.ALIGN_RIGHT)


# ---------------------------------------------------------------- view
@log.instrument
class CounterView(ui.View):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.background_color = theme.BG
        self.d = load()
        self.name_lbl = theme.label('', 18, theme.MUTED, bold=True)
        self.value_lbl = theme.label('0', 96, theme.CYAN, bold=True)
        self.plus = theme.button('+', lambda s: self.bump(1), bg=theme.PANEL_HI, fg=theme.AMBER, size=72)
        self.minus = theme.button('−', lambda s: self.bump(-1), size=32)
        self.reset_btn = theme.button('Reset', self.on_reset, fg=theme.RED)
        self.period_sc = ui.SegmentedControl()
        self.period_sc.segments = [p[0] for p in PERIODS]
        self.period_sc.selected_index = max(0, min(self.d['period'], len(PERIODS) - 1))
        self.period_sc.tint_color = theme.AMBER
        self.period_sc.action = self.on_period
        self.chart = ClickChart()
        self.chart.period = self.period_sc.selected_index
        self.tv = theme.table(self, 48)
        for v in (self.name_lbl, self.value_lbl, self.plus, self.minus, self.reset_btn,
                  self.period_sc, self.chart, self.tv):
            self.add_subview(v)
        self.right_button_items = [ui.ButtonItem(title='Add', action=self.on_add)]
        self.update_interval = 30   # keep the chart's "now" edge moving
        self.refresh()

    @property
    def cur(self):
        cs = self.d['counters']
        self.d['sel'] = max(0, min(self.d.get('sel', 0), len(cs) - 1))
        return cs[self.d['sel']]

    def layout(self):
        W, H, p = self.width, self.height, 8
        y = 4
        self.name_lbl.frame = (p, y, W - 2 * p, 22)
        y += 22
        self.value_lbl.frame = (p, y, W - 2 * p, 96)
        y += 96 + 4
        ph = max(96, H * 0.17)
        self.plus.frame = (p, y, W - 2 * p, ph)
        y += ph + p
        half = (W - 3 * p) / 2.0
        self.minus.frame = (p, y, half, 46)
        self.reset_btn.frame = (2 * p + half, y, half, 46)
        y += 46 + p
        self.period_sc.frame = (p, y, W - 2 * p, 29)
        y += 29 + 6
        ch = max(110, min(150, H * 0.2))
        self.chart.frame = (p, y, W - 2 * p, ch)
        y += ch + p
        self.tv.frame = (0, y, W, max(0, H - y))

    def update(self):
        self.chart.set_needs_display()

    def refresh(self):
        c = self.cur
        step = c.get('step', 1) or 1
        self.name_lbl.text = c['name']
        self.value_lbl.text = str(c['value'])
        self.plus.title = '+' if step == 1 else '+%d' % step
        self.minus.title = '−' if step == 1 else '−%d' % step
        self.chart.c = c
        self.chart.set_needs_display()
        self.tv.reload()

    def save(self):
        storage.save(APP, 'counters.json', self.d)

    def bump(self, sign):
        c = self.cur
        dv = sign * (c.get('step', 1) or 1)
        c['value'] += dv
        c['hist'].append([round(time.time(), 1), dv])
        del c['hist'][:-HIST_MAX]
        haptics.tap(1 if sign > 0 else 0)
        self.save()
        self.refresh()

    def on_period(self, sender):
        self.d['period'] = sender.selected_index
        self.chart.period = sender.selected_index
        self.chart.set_needs_display()
        self.save()

    @on_main_thread
    def _apply(self, fn):
        fn()
        self.save()
        self.refresh()

    @log.bg
    def on_reset(self, sender):
        c = self.cur
        try:
            choice = console.alert('Reset', 'Reset "%s" to 0?' % c['name'], 'Reset value',
                                   'Reset value + click history')
        except KeyboardInterrupt:
            return

        def f():
            c['value'] = 0
            if choice == 2:
                c['hist'] = []
        self._apply(f)

    @log.bg
    def on_add(self, sender):
        try:
            name = console.input_alert('New counter', '', '', 'Add').strip()
        except KeyboardInterrupt:
            return
        if name:
            def f():
                self.d['counters'].append(norm({'name': name}))
                self.d['sel'] = len(self.d['counters']) - 1
            self._apply(f)

    @log.bg
    def _rename(self, row):
        c = self.d['counters'][row]
        try:
            name = console.input_alert('Rename', '', c['name'], 'Save').strip()
        except KeyboardInterrupt:
            return
        if name:
            self._apply(lambda: c.__setitem__('name', name))

    # ---- table ----
    def tableview_number_of_sections(self, tv):
        return 1

    def tableview_number_of_rows(self, tv, section):
        return len(self.d['counters'])

    def tableview_cell_for_row(self, tv, section, row):
        c = self.d['counters'][row]
        now = time.time()
        today = sum(1 for t, dv in c.get('hist', []) if now - t < 86400)
        detail = '%d   (%d today)' % (c['value'], today) if today else str(c['value'])
        cell = theme.cell(c['name'], detail, style='value1')
        if row == self.d['sel']:
            cell.accessory_type = 'checkmark'
            cell.text_label.text_color = theme.AMBER
        return cell

    def tableview_did_select(self, tv, section, row):
        if row == self.d['sel']:
            self._rename(row)
        else:
            self.d['sel'] = row
            self.save()
            self.refresh()

    def tableview_can_delete(self, tv, section, row):
        return len(self.d['counters']) > 1

    def tableview_delete(self, tv, section, row):
        del self.d['counters'][row]
        if self.d['sel'] >= row:
            self.d['sel'] = max(0, self.d['sel'] - 1)
        self.save()
        self.refresh()

    def stop(self):
        self.update_interval = 0
        self.save()


def make_view():
    return CounterView()
