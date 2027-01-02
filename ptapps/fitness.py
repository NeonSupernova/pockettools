"""Fitness: multi-discipline training log with Apple Health sync and calisthenics skill trees.

Tabs: Overview, Cardio, Skills (calisthenics), Strength, Mobility, Sports, Health.
• Cardio: activity, time, distance, heart rate → pace, calories, weekly distance, records.
• Skills: pick a goal (muscle-up, planche, front lever …); its skill tree shows each
  progression as locked / available / mastered. Tap a node to log a set; beating the target
  masters it and unlocks the next steps.
• Strength: lift, weight, reps, sets → estimated 1RM trend, weekly volume, PRs.
• Mobility / Sports: activity, minutes, intensity → weekly minutes.
• Health: sends workouts to Apple Health and pulls workouts, steps and weight back, through
  two Shortcuts (Pythonista cannot reach HealthKit directly). See ptlib/fitness.HEALTH_SETUP.

Data: data/fitness/log.json. Stored metric; shown in mi/lb or km/kg (Health tab).
"""
import time
from datetime import datetime

import ui
import console
import dialogs
import clipboard
import webbrowser
from objc_util import on_main_thread

from ptlib import theme, storage, log, haptics, eplot, moves
from ptlib import fitness as F

_log = log.get('fitness')
TITLE = 'Fitness'
APP = 'fitness'

DISC_COL = {'cardio': theme.CYAN, 'cali': theme.AMBER, 'strength': theme.RED,
            'mobility': theme.GREEN, 'sports': '#c77dff'}


def _f(s, default=None):
    try:
        s = ('%s' % s).strip().replace(',', '.')
        return float(s) if s else default
    except (TypeError, ValueError):
        return default


def _ts(dt):
    return time.mktime(dt.timetuple()) if isinstance(dt, datetime) else time.time()


# ---------------------------------------------------------------- shared tab pieces
@log.instrument
class EntryTab(ui.View):
    """Header text, a figure, a row of buttons and the list of matching entries."""
    discs = ()
    fig_h = 190

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.background_color = theme.BG
        self.head = theme.label('', 12, theme.TEXT, align=ui.ALIGN_LEFT, lines=0)
        self.fig = eplot.Figure()
        self.btns = [theme.button(t, a, bg=theme.PANEL_HI if i == 0 else theme.PANEL,
                                  fg=theme.AMBER if i == 0 else theme.TEXT, size=14)
                     for i, (t, a) in enumerate(self.buttons())]
        self.tv = theme.table(self, 50)
        for v in [self.head, self.fig, self.tv] + self.btns:
            self.add_subview(v)
        self.rows = []

    def buttons(self):
        return []

    def entries(self):
        return [e for e in self.app.entries if e['disc'] in self.discs]

    def header(self):
        return ''

    def figure(self):
        return None

    def layout(self):
        W, H, p = self.width, self.height, 8
        y = 6
        lines = max(1, self.head.text.count('\n') + 1)
        self.head.frame = (p + 2, y, W - 2 * p - 4, 15 * lines + 2)
        y += 15 * lines + 6
        if self.fig.spec:
            self.fig.frame = (p, y, W - 2 * p, self.fig_h)
            y += self.fig_h + p
        else:
            self.fig.frame = (0, y, 0, 0)
        if self.btns:
            bw = (W - p * (len(self.btns) + 1)) / float(len(self.btns))
            for i, b in enumerate(self.btns):
                b.frame = (p + i * (bw + p), y, bw, 38)
            y += 38 + p
        self.tv.frame = (0, y, W, max(0, H - y))

    def refresh(self):
        self.head.text = self.header()
        self.fig.set_spec(self.figure())
        self.rows = list(reversed(self.entries()))[:300]
        self.tv.reload()
        self.layout()

    # table
    def tableview_number_of_sections(self, tv):
        return 1

    def tableview_number_of_rows(self, tv, section):
        return len(self.rows) or 1

    def tableview_cell_for_row(self, tv, section, row):
        if not self.rows:
            return theme.cell('Nothing logged yet', 'Use the buttons above', fg=theme.MUTED)
        e = self.rows[row]
        u = self.app.units
        c = theme.cell(F.summary(e, *u), F.detail(e, *u))
        c.text_label.text_color = DISC_COL.get(e['disc'], theme.TEXT)
        img = thumb_image(moves.for_entry(e)[0][1])
        if img is not None and getattr(c, 'image_view', None) is not None:
            c.image_view.image = img
        return c

    def tableview_did_select(self, tv, section, row):
        if self.rows:
            self.app.open_entry(self.rows[row])

    def tableview_can_delete(self, tv, section, row):
        return bool(self.rows)

    def tableview_delete(self, tv, section, row):
        e = self.rows[row]
        self.app.entries.remove(e)
        _log.info('deleted %s %s', e['act'], e['id'])
        self.app.changed()


# ---------------------------------------------------------------- tabs
class OverviewTab(EntryTab):
    discs = tuple(d for d, _ in F.DISCIPLINES)

    def buttons(self):
        return [('+ Log activity', lambda s: self.app.log_any())]

    def header(self):
        es = self.app.entries
        w = F.week_totals(es)
        st = F.streak(es)
        lines = ['This week: %d sessions · %s · %d kcal · %d active day%s' % (
            w['sessions'], F.dur_str(w['minutes'] * 60), w['kcal'], w['days'], '' if w['days'] == 1 else 's'),
            'Streak: %d day%s' % (st, '' if st == 1 else 's')]
        steps = self.app.d.get('steps', {})
        today = steps.get(F.day_key(time.time()))
        if steps:
            last7 = [steps.get(F.day_key(time.time() - k * 86400)) for k in range(7)]
            got = [v for v in last7 if v]
            lines[1] += '   ·   steps today %s, 7-day avg %d' % (
                '{:,}'.format(today) if today else '–', sum(got) / len(got) if got else 0)
        g = self.app.d.get('goal')
        if g:
            pr = F.tree_progress(g, F.bests(es))
            nxt = (' · next: %s' % F.NODES[pr['next'][0]][0]) if pr['next'] else ''
            lines.append('Skill goal %s: %d/%d steps%s' % (F.GOAL[g][1], pr['done'], pr['total'], nxt))
        return '\n'.join(lines)

    def figure(self):
        per, labels = F.per_day(self.app.entries, 14)
        stacks = [(name, DISC_COL[d], per.get(d, [0] * 14)) for d, name in F.DISCIPLINES]
        return {'kind': 'columns', 'title': 'Minutes per day (2 weeks)', 'cats': labels, 'stacks': stacks,
                'highlight': 13, 'empty': 'log something to start the chart'}


class CardioTab(EntryTab):
    discs = ('cardio',)

    def buttons(self):
        return [('+ Log cardio', lambda s: self.app.log_activity('cardio'))]

    def header(self):
        dist = self.app.units[0]
        k = F.KM_PER_MI if dist == 'mi' else 1.0
        es = self.entries()
        w0 = F.week_start(time.time())
        wk = [e for e in es if e['t'] >= w0]
        km = sum(e.get('km') or 0 for e in wk)
        lines = ['This week: %.1f %s · %s · %d session%s' % (km / k, dist, F.dur_str(sum(e['dur'] for e in wk)),
                                                         len(wk), '' if len(wk) == 1 else 's')]
        rec = F.cardio_records(es)
        for act in ('run', 'walk', 'cycle', 'swim', 'row', 'hike'):
            r = rec.get(act)
            if r:
                bits = ['%s: longest %.2f %s' % (F.ACT[act][1], r['longest'] / k, dist)]
                if r['best_pace'] and act in ('run', 'walk', 'hike'):
                    bits.append('best pace %s /%s' % (F.pace_str(r['best_pace'] * k), dist))
                elif r['best_pace'] and act in ('swim', 'row'):
                    bits.append('best pace %s /100 m' % F.pace_str(r['best_pace'] / 10.0))
                elif r['best_pace']:
                    bits.append('best %.1f %s/h' % (3600 / r['best_pace'] / k, dist))
                lines.append(' · '.join(bits))
        return '\n'.join(lines[:4])

    def figure(self):
        k = F.KM_PER_MI if self.app.units[0] == 'mi' else 1.0
        per, labels = F.per_week(self.entries(), 12, value='km')
        per_m, _ = F.per_week(self.entries(), 12)
        use_dist = any(any(v) for v in per.values())
        src = per if use_dist else per_m
        stacks = [(F.ACT[a][1], theme.SERIES[i % len(theme.SERIES)], [v / (k if use_dist else 1) for v in vals])
                  for i, (a, vals) in enumerate(sorted(src.items()))]
        return {'kind': 'columns', 'cats': labels, 'stacks': stacks, 'highlight': 11,
                'title': 'Weekly %s (12 weeks, by week start)' % (self.app.units[0] if use_dist else 'minutes'),
                'empty': 'log a run, ride, swim …'}


class StrengthTab(EntryTab):
    discs = ('strength',)

    def buttons(self):
        return [('+ Log a lift', lambda s: self.app.log_lift())]

    def header(self):
        mass = self.app.units[1]
        k = F.KG_PER_LB if mass == 'lb' else 1.0
        hist = F.lift_history(self.entries())
        vol = F.volume(self.entries(), 2)
        lines = ['Volume this week %s %s (last week %s)' % ('{:,.0f}'.format(vol[-1] / k), mass,
                                                         '{:,.0f}'.format(vol[0] / k))]
        top = sorted(hist.items(), key=lambda kv: -len(kv[1]))[:3]
        for ex, h in top:
            pr = max(h, key=lambda x: x[1])
            lines.append('%s: e1RM %.0f %s (PR %s)' % (ex, h[-1][1] / k, mass, F.set_text(pr[2], mass).split(': ')[1]))
        return '\n'.join(lines)

    def figure(self):
        k = F.KG_PER_LB if self.app.units[1] == 'lb' else 1.0
        hist = F.lift_history(self.entries())
        top = sorted(hist.items(), key=lambda kv: -len(kv[1]))[:4]
        now = time.time()
        series = [{'pts': [((t - now) / 86400.0, v / k) for t, v, s in h], 'label': ex[:14],
                   'color': theme.SERIES[i % len(theme.SERIES)]} for i, (ex, h) in enumerate(top) if len(h) > 1]
        if series:
            for se in series:
                se['w'] = 2
            pts = [(se['pts'][-1][0], se['pts'][-1][1], '', se['color']) for se in series]
            return {'kind': 'xy', 'title': 'e1RM (%s)' % self.app.units[1], 'series': series,
                    'xlabel': 'days ago', 'points': pts}
        vol = F.volume(self.entries(), 12)
        _, labels = F.per_week([], 12)
        return {'kind': 'columns', 'title': 'Weekly volume (%s × reps)' % self.app.units[1], 'cats': labels,
                'stacks': [('volume', theme.RED, [v / k for v in vol])], 'highlight': 11,
                'empty': 'log two sessions of a lift to see its 1RM trend'}


class MinutesTab(EntryTab):
    disc = 'mobility'
    discs = ('mobility',)

    def buttons(self):
        return [('+ Log %s' % F.DISC_NAME[self.disc].lower(), lambda s: self.app.log_activity(self.disc))]

    def header(self):
        es = self.entries()
        w0 = F.week_start(time.time())
        wk = [e for e in es if e['t'] >= w0]
        st = F.streak(es)
        lines = ['This week: %s over %d day%s · streak %d day%s' % (
            F.dur_str(sum(e['dur'] for e in wk)), len(set(F.day_key(e['t']) for e in wk)),
            '' if len(set(F.day_key(e['t']) for e in wk)) == 1 else 's', st, '' if st == 1 else 's')]
        by = {}
        for e in es:
            by[e['act']] = by.get(e['act'], 0) + e['dur']
        if by:
            lines.append('All time: ' + ', '.join('%s %s' % (F.ACT[a][1], F.dur_str(v))
                                                   for a, v in sorted(by.items(), key=lambda kv: -kv[1])[:3]))
        rp = [e['rpe'] for e in wk if e.get('rpe')]
        if rp:
            lines.append('Average intensity this week: RPE %.1f' % (sum(rp) / float(len(rp))))
        return '\n'.join(lines)

    def figure(self):
        per, labels = F.per_week(self.entries(), 12)
        stacks = [(F.ACT[a][1], theme.SERIES[i % len(theme.SERIES)], vals)
                  for i, (a, vals) in enumerate(sorted(per.items()))]
        return {'kind': 'columns', 'cats': labels, 'stacks': stacks, 'highlight': 11,
                'title': 'Weekly minutes (12 weeks)', 'empty': 'nothing logged yet'}


class MobilityTab(MinutesTab):
    disc = 'mobility'
    discs = ('mobility',)


class SportsTab(MinutesTab):
    disc = 'sports'
    discs = ('sports',)


# ---------------------------------------------------------------- skill tree
class TreeView(ui.View):
    CH, GAP = 70, 30

    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self.background_color = theme.BG
        self.rects = {}
        self.down = None

    def plan(self, W):
        g = self.tab.app.d.get('goal')
        if not g:
            return {}, 0
        tiers = F.GOAL[g][2]
        n = max(len(t) for t in tiers)
        cw = min(132.0, (W - 16 - (n - 1) * 8) / n)
        rects = {}
        for r, tier in enumerate(tiers):
            tw = len(tier) * cw + (len(tier) - 1) * 8
            x0 = (W - tw) / 2.0
            y = 10 + r * (self.CH + self.GAP)
            for i, nid in enumerate(tier):
                rects[nid] = (x0 + i * (cw + 8), y, cw, self.CH)
        return rects, 10 + len(tiers) * (self.CH + self.GAP)

    def draw(self):
        g = self.tab.app.d.get('goal')
        if not g:
            return
        best = self.tab.best
        pr = self.tab.progress
        st = pr['states']
        self.rects, _ = self.plan(self.width)
        goal_nodes = set(F.GOAL[g][2][-1])
        for nid, (x, y, w, h) in self.rects.items():
            for req in F.NODES[nid][3]:
                if req not in self.rects:
                    continue
                rx, ry, rw, rh = self.rects[req]
                p = ui.Path()
                p.move_to(rx + rw / 2, ry + rh)
                p.add_curve(x + w / 2, y, rx + rw / 2, ry + rh + self.GAP * 0.6, x + w / 2, y - self.GAP * 0.6)
                p.line_width = 2 if st[req] == 'mastered' else 1
                ui.set_color(theme.GREEN if st[req] == 'mastered' else theme.PANEL_HI)
                p.stroke()
        for nid, (x, y, w, h) in self.rects.items():
            name, kind, target, req, cue = F.NODES[nid]
            s = st[nid]
            b = best.get(nid, 0)
            box = ui.Path.rounded_rect(x, y, w, h, 9)
            col = {'mastered': theme.GREEN, 'available': theme.AMBER, 'locked': theme.PANEL_HI}[s]
            ui.set_color({'mastered': '#17352a', 'available': theme.PANEL, 'locked': '#14181d'}[s])
            box.fill()
            box.line_width = 2.5 if nid in goal_nodes else (1.5 if s != 'locked' else 1)
            ui.set_color(col)
            box.stroke()
            unit = 's' if kind == 'hold' else ''
            an = moves.ANIMS.get(nid)
            tw = min(44.0, w * 0.36)
            if an is not None:
                with ui.GState():
                    ui.concat_ctm(ui.Transform.translation(x + w - tw - 3, y + 4))
                    dim = s == 'locked'
                    moves.draw(an, moves.key_time(an), tw, 36, fg=theme.MUTED if dim else theme.TEXT,
                               far='#3a424c' if dim else '#6b7580', prop='#343c46', pad=2,
                               accent=theme.MUTED if dim else theme.AMBER, muscles=not dim,
                               bg={'mastered': '#17352a', 'available': theme.PANEL, 'locked': '#14181d'}[s])
            ui.draw_string(name, rect=(x + 6, y + 5, w - tw - 10, 40), font=(theme.BOLD, 10),
                           color=theme.TEXT if s != 'locked' else theme.MUTED)
            if s == 'locked':
                need = [F.NODES[r][0] for r in req if st.get(r, F.node_state(r, best)) != 'mastered']
                line = '🔒 %d%s goal' % (target, unit) if not need else '🔒 after %s' % need[0]
            elif s == 'mastered':
                line = '✓ best %d%s / %d%s' % (b, unit, target, unit)
            else:
                line = 'best %d%s / %d%s' % (b, unit, target, unit)
            ui.draw_string(line, rect=(x + 6, y + h - 24, w - 12, 12), font=(theme.FONT, 9),
                           color=col if s != 'locked' else theme.MUTED)
            if s == 'available':
                fr = min(1.0, b / float(target))
                ui.set_color(theme.PANEL_HI)
                ui.Path.rounded_rect(x + 6, y + h - 9, w - 12, 4, 2).fill()
                ui.set_color(theme.AMBER)
                ui.Path.rounded_rect(x + 6, y + h - 9, max(4, (w - 12) * fr), 4, 2).fill()
            if nid in goal_nodes:
                ui.draw_string('GOAL', rect=(x + w - 40, y - 12, 36, 11), font=(theme.BOLD, 8),
                               color=theme.AMBER, alignment=ui.ALIGN_RIGHT)

    def hit(self, pt):
        for nid, (x, y, w, h) in self.rects.items():
            if x <= pt[0] <= x + w and y <= pt[1] <= y + h:
                return nid
        return None

    def touch_began(self, touch):
        self.down = self.hit(touch.location)

    def touch_ended(self, touch):
        nid = self.hit(touch.location)
        if nid and nid == self.down:
            self.tab.app.node_menu(nid)
        self.down = None


@log.instrument
class SkillsTab(ui.View):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.background_color = theme.BG
        self.goal_btn = theme.button('Choose a goal ▾', lambda s: self.app.pick_goal(), bg=theme.PANEL_HI,
                                     fg=theme.AMBER, size=15)
        self.log_btn = theme.button('+ Log a set', lambda s: self.app.log_cali(), size=14)
        self.head = theme.label('', 12, theme.TEXT, align=ui.ALIGN_LEFT, lines=0)
        self.sv = ui.ScrollView()
        self.sv.background_color = theme.BG
        self.tree = TreeView(self)
        self.sv.add_subview(self.tree)
        self.legend = theme.label('green = mastered · amber = train now · grey = locked · tap a step to see how',
                                  10, theme.MUTED)
        for v in (self.goal_btn, self.log_btn, self.head, self.sv, self.legend):
            self.add_subview(v)
        self.best, self.progress = {}, {'states': {}, 'done': 0, 'total': 0, 'next': []}

    def layout(self):
        W, H, p = self.width, self.height, 8
        self.goal_btn.frame = (p, 6, W * 0.62 - p, 38)
        self.log_btn.frame = (W * 0.62 + p / 2, 6, W * 0.38 - 1.5 * p, 38)
        self.head.frame = (p + 2, 48, W - 2 * p, 48)
        self.legend.frame = (0, 97, W, 14)
        self.sv.frame = (0, 113, W, max(0, H - 113))
        rects, h = self.tree.plan(W)
        self.tree.frame = (0, 0, W, max(h, self.sv.height))
        self.sv.content_size = (W, h + 20)

    def refresh(self):
        g = self.app.d.get('goal')
        self.best = F.bests(self.app.entries)
        if g:
            self.progress = F.tree_progress(g, self.best)
            pr = self.progress
            self.goal_btn.title = 'Goal: %s ▾' % F.GOAL[g][1]
            nxt = pr['next'][:2]
            self.head.text = '%s\n%d of %d steps mastered\n%s' % (
                F.GOAL[g][3], pr['done'], pr['total'],
                ('Train now: ' + ', '.join(F.NODES[n][0] for n in nxt)) if nxt else 'Goal complete! Pick another.')
        else:
            self.goal_btn.title = 'Choose a goal ▾'
            self.head.text = 'Pick a calisthenics goal to see its skill tree.\nLog sets by tapping each step.'
        self.layout()
        self.tree.set_needs_display()



def _visible(v):
    while v is not None:
        if v.hidden:
            return False
        v = v.superview
    return True


_THUMBS = {}


def thumb_image(anim, size=44):
    """Still frame of a move (its working position) as a cached ui.Image, for list rows."""
    if anim is None:
        return None
    k = (id(anim), size)
    if k not in _THUMBS:
        try:
            with ui.ImageContext(size, size) as ctx:
                moves.draw(anim, moves.key_time(anim), size, size, pad=2, bg=theme.BG, muscles=False)
                _THUMBS[k] = ctx.get_image()
        except Exception:
            _log.exception('thumbnail')
            _THUMBS[k] = None
    return _THUMBS[k]


class MoveView(ui.View):
    """Looping demo of one move: title, the animation (with a faint motion trail and the worked
    muscles glowing), the current phase and rep count, muscles and the coaching cue."""

    def __init__(self):
        super().__init__()
        self.background_color = theme.PANEL
        self.corner_radius = 10
        self.anim = None
        self.title = ''
        self.sub = ''
        self.mus = ''
        self.hi = False
        self.t0 = time.time()
        self.update_interval = 1 / 30.0

    def set(self, nid, hi=False):
        self.set_anim(moves.ANIMS.get(nid), F.NODES[nid][0] if nid in F.NODES else '', hi=hi)

    def set_anim(self, anim, title, hi=False, sub=None):
        self.anim = anim
        self.title = title
        self.sub = sub if sub is not None else (anim.note if anim else '')
        self.mus = moves.muscles_text(anim) if anim else ''
        self.hi = hi
        self.t0 = time.time()
        self.set_needs_display()

    def loops(self):
        if not self.anim or not self.anim.period:
            return 0
        return int((time.time() - self.t0) / self.anim.period)

    def update(self):
        if self.anim is not None and self.on_screen and _visible(self):
            self.set_needs_display()

    def draw(self):
        W, H = self.width, self.height
        if self.hi:
            b = ui.Path.rounded_rect(1, 1, W - 2, H - 2, 10)
            b.line_width = 2
            ui.set_color(theme.AMBER)
            b.stroke()
        ui.draw_string(self.title, rect=(8, 6, W - 16, 30), font=(theme.BOLD, 12),
                       color=theme.AMBER if self.hi else theme.TEXT, alignment=ui.ALIGN_CENTER)
        foot = 58 if self.mus else 44
        if self.anim is not None:
            t = time.time() - self.t0
            with ui.GState():
                ui.concat_ctm(ui.Transform.translation(0, 28))
                moves.draw(self.anim, t, W, H - 28 - foot - 16, pad=8, bg=theme.PANEL, ghost=True)
            ph = self.anim.phase(t)
            y = H - foot - 14
            if ph:
                ui.draw_string(ph, rect=(10, y, W * 0.7, 14), font=(theme.BOLD, 11), color=theme.AMBER)
            if self.anim.period:
                ui.draw_string('rep %d' % (self.loops() + 1), rect=(W * 0.6, y, W * 0.4 - 10, 14),
                               font=(theme.MONO, 10), color=theme.MUTED, alignment=ui.ALIGN_RIGHT)
        if self.mus:
            ui.draw_string('Works: ' + self.mus, rect=(8, H - foot + 2, W - 16, 14), font=(theme.FONT, 10),
                           color='#ff8a66', alignment=ui.ALIGN_CENTER)
        ui.draw_string(self.sub, rect=(8, H - 40, W - 16, 36), font=(theme.FONT, 10), color=theme.MUTED,
                       alignment=ui.ALIGN_CENTER)

    def layout(self):
        self.set_needs_display()


class MoveTile(ui.View):
    """Grid tile in the Moves library: animates only while scrolled into view."""

    def __init__(self, item, scroll, on_tap):
        super().__init__()
        self.item, self.scroll, self.on_tap = item, scroll, on_tap
        self.anim = item[2]
        self.background_color = theme.PANEL
        self.corner_radius = 9
        self.t0 = time.time() - (hash(item[0]) % 97) / 30.0
        self.update_interval = 1 / 15.0

    def in_view(self):
        sv = self.scroll
        oy = sv.content_offset[1]
        return self.y + self.height > oy and self.y < oy + sv.height and _visible(sv)

    def update(self):
        if self.on_screen and self.in_view():
            self.set_needs_display()

    def draw(self):
        W, H = self.width, self.height
        with ui.GState():
            ui.concat_ctm(ui.Transform.translation(0, 2))
            moves.draw(self.anim, time.time() - self.t0, W, H - 26, pad=5, bg=theme.PANEL)
        ui.draw_string(self.item[1], rect=(4, H - 26, W - 8, 24), font=(theme.FONT, 10), color=theme.TEXT,
                       alignment=ui.ALIGN_CENTER)

    def touch_began(self, touch):
        self.down = touch.location

    def touch_ended(self, touch):
        d = getattr(self, 'down', None)
        self.down = None
        if d is not None and abs(touch.location[0] - d[0]) + abs(touch.location[1] - d[1]) < 12:
            self.on_tap(self.item)


FILTERS = [('all', 'All'), ('cardio', 'Cardio'), ('cali', 'Skills'), ('strength', 'Strength'),
           ('mobility', 'Mobility'), ('sports', 'Sports')]


@log.instrument
class LibraryTab(ui.View):
    """Every move the app knows, animated: tap one for the full demo and to log it."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.background_color = theme.BG
        self.filter = app.d.get('lib_filter', 'all')
        self.pills = []
        for key, title in FILTERS:
            b = ui.Button(title=title)
            b.font = (theme.FONT, 12)
            b.corner_radius = 13
            b.name = key
            b.action = self.on_filter
            self.pills.append(b)
            self.add_subview(b)
        self.head = theme.label('', 11, theme.MUTED, align=ui.ALIGN_LEFT)
        self.add_subview(self.head)
        self.sv = ui.ScrollView()
        self.sv.background_color = theme.BG
        self.add_subview(self.sv)
        self.secs = moves.library()
        self.built = None

    def on_filter(self, sender):
        self.filter = sender.name
        self.app.d['lib_filter'] = self.filter
        self.built = None
        self.refresh()

    def refresh(self):
        for b in self.pills:
            on = b.name == self.filter
            b.background_color = theme.AMBER if on else theme.PANEL
            b.tint_color = theme.BG if on else theme.TEXT
        n = sum(len(items) for d, _, items in self.secs if self.filter in ('all', d))
        self.head.text = '%d moves · worked muscles glow · tap one to watch it big and log it' % n
        self.layout()

    def build(self, W):
        for v in list(self.sv.subviews):
            self.sv.remove_subview(v)
        p, cols = 8, 3
        tw = (W - p * (cols + 1)) / float(cols)
        th = tw * 1.08 + 24
        y = 4
        for disc, name, items in self.secs:
            if self.filter not in ('all', disc):
                continue
            if self.filter == 'all':
                lb = theme.label(name.upper(), 11, DISC_COL.get(disc, theme.TEXT), bold=True, align=ui.ALIGN_LEFT)
                lb.frame = (p + 2, y, W, 16)
                self.sv.add_subview(lb)
                y += 20
            for i, it in enumerate(items):
                t = MoveTile(it, self.sv, self.app.open_move)
                t.frame = (p + (i % cols) * (tw + p), y + (i // cols) * (th + p), tw, th)
                self.sv.add_subview(t)
            y += ((len(items) + cols - 1) // cols) * (th + p) + 6
        self.sv.content_size = (W, y + 10)
        self.built = (W, self.filter)

    def layout(self):
        W, H, p = self.width, self.height, 8
        x = p
        bw = (W - p * (len(self.pills) + 1)) / float(len(self.pills))
        for b in self.pills:
            b.frame = (x, 6, bw, 28)
            x += bw + p
        self.head.frame = (p + 2, 38, W - 2 * p, 16)
        self.sv.frame = (0, 58, W, max(0, H - 58))
        if W > 0 and self.built != (W, self.filter):
            self.build(W)


@log.instrument
class MoveDetail(ui.View):
    """One activity or lift: big animation, what it works, your history, and a log button."""

    def __init__(self, app, kind, key, title, anim):
        super().__init__()
        self.app, self.kind, self.key = app, kind, key
        self.name = title
        self.background_color = theme.BG
        self.mv = MoveView()
        self.mv.set_anim(anim, title, hi=True)
        self.info = theme.label('', 12, theme.TEXT, align=ui.ALIGN_LEFT, lines=0)
        self.log_btn = theme.button('+ Log %s' % title, self.on_log, bg=theme.PANEL_HI, fg=theme.AMBER, size=16)
        for v in (self.mv, self.info, self.log_btn):
            self.add_subview(v)
        self.refresh()

    def history(self):
        es = []
        for e in self.app.entries:
            if self.kind == 'act' and e.get('act') == self.key:
                es.append(e)
            elif self.kind == 'lift' and any(x.get('ex') == self.key for x in e.get('sets') or []):
                es.append(e)
        return es

    def refresh(self):
        es = self.history()
        u = self.app.units
        lines = []
        if es:
            last = es[-1]
            lines.append('Logged %d time%s · last %s' % (len(es), '' if len(es) == 1 else 's',
                                                         datetime.fromtimestamp(last['t']).strftime('%a %d %b')))
            if self.kind == 'lift':
                hist = F.lift_history(self.app.entries).get(self.key) or []
                if hist:
                    k = F.KG_PER_LB if u[1] == 'lb' else 1.0
                    lines.append('Best e1RM %.0f %s' % (max(v for t, v, s_ in hist) / k, u[1]))
            else:
                lines.append('Last: ' + F.detail(last, *u))
        else:
            lines.append('Not logged yet.')
        self.info.text = '\n'.join(lines)

    def on_log(self, sender):
        if self.kind == 'lift':
            self.app.log_lift(self.key, self)
        else:
            self.app.log_activity(F.ACT[self.key][2], self.key, self)

    def layout(self):
        W, H, p = self.width, self.height, 8
        ph = min(460.0, max(240.0, H * 0.62))
        self.mv.frame = (p, p, W - 2 * p, ph)
        self.info.frame = (p + 2, p + ph + p, W - 2 * p - 4, max(0, H - ph - 80))
        self.log_btn.frame = (p, H - 52, W - 2 * p, 44)


@log.instrument
class EntryDetail(ui.View):
    """A logged workout: its moves playing in turn, the numbers, and Edit / Delete / Send."""

    def __init__(self, app, e):
        super().__init__()
        self.app, self.e = app, e
        self.name = F.DISC_NAME.get(e['disc'], 'Workout')
        self.background_color = theme.BG
        self.seq = moves.for_entry(e)
        self.i = 0
        self.mv = MoveView()
        self.info = theme.label('', 12, theme.TEXT, align=ui.ALIGN_LEFT, lines=0)
        self.btns = []
        acts = [('Edit', lambda s: self.app.edit_entry(self.e, self)),
                ('Delete', lambda s: self.app.delete_entry(self.e, self))]
        if e.get('src') == 'app' and not e.get('synced'):
            acts.append(('Send to Health', lambda s: self.app.health_send([self.e])))
        for t, a in acts:
            b = theme.button(t, a, bg=theme.PANEL_HI if t == 'Edit' else theme.PANEL,
                             fg=theme.RED if t == 'Delete' else theme.AMBER if t == 'Edit' else theme.TEXT, size=14)
            self.btns.append(b)
        for v in [self.mv, self.info] + self.btns:
            self.add_subview(v)
        self.show(0)
        self.refresh()
        self.update_interval = 0.5 if len(self.seq) > 1 else 0

    def show(self, i):
        self.i = i % len(self.seq)
        ex, anim = self.seq[self.i]
        title = F.NODES[ex][0] if ex in F.NODES else ex if ex else F.ACT.get(self.e['act'], F.ACT['sport'])[1]
        if len(self.seq) > 1:
            title += '  (%d/%d)' % (self.i + 1, len(self.seq))
        self.mv.set_anim(anim, title, hi=True)

    def update(self):
        if self.on_screen and self.mv.anim is not None and self.mv.loops() >= 2:
            self.show(self.i + 1)

    def refresh(self):
        e, u = self.e, self.app.units
        lines = [F.summary(e, *u), F.detail(e, *u)]
        sets = e.get('sets') or []
        if sets:
            lines.append('')
            lines += [F.set_text(x, u[1]) for x in sets[-12:]]
        if e.get('notes'):
            lines += ['', e['notes']]
        self.info.text = '\n'.join(lines)

    def layout(self):
        W, H, p = self.width, self.height, 8
        ph = min(420.0, max(220.0, H * 0.5))
        self.mv.frame = (p, p, W - 2 * p, ph)
        bw = (W - p * (len(self.btns) + 1)) / float(len(self.btns))
        for i, b in enumerate(self.btns):
            b.frame = (p + i * (bw + p), H - 50, bw, 42)
        self.info.frame = (p + 2, p + ph + p, W - 2 * p - 4, max(0, H - ph - 76))


@log.instrument
class SkillDetail(ui.View):
    """One skill: its animation beside an easier or harder step, stats, cue and Log a set."""

    def __init__(self, app, nid):
        super().__init__()
        self.app, self.nid = app, nid
        self.name = F.NODES[nid][0]
        self.background_color = theme.BG
        self.left = MoveView()
        self.right = MoveView()
        self.info = theme.label('', 12, theme.TEXT, align=ui.ALIGN_LEFT, lines=0)
        self.cmp_lbl = theme.label('Compare with:', 11, theme.MUTED, align=ui.ALIGN_LEFT)
        self.chips = ui.ScrollView()
        self.chips.shows_horizontal_scroll_indicator = False
        self.log_btn = theme.button('+ Log a set', lambda s: self.app.log_set_for(self.nid, self),
                                    bg=theme.PANEL_HI, fg=theme.AMBER, size=16)
        for v in (self.left, self.right, self.info, self.cmp_lbl, self.chips, self.log_btn):
            self.add_subview(v)
        easier = list(F.NODES[nid][3])
        harder = [n for n, v in F.NODES.items() if nid in v[3]]
        self.related = [('easier', n) for n in easier] + [('harder', n) for n in harder]
        self.chip_btns = []
        for kind, n in self.related:
            b = ui.Button(title=('◀ ' if kind == 'easier' else '▶ ') + F.NODES[n][0])
            b.font = (theme.FONT, 12)
            b.corner_radius = 13
            b.name = n
            b.action = self.on_chip
            self.chip_btns.append(b)
            self.chips.add_subview(b)
        self.cmp = self.related[0][1] if self.related else None
        self.right.set(nid, hi=True)
        self.refresh()

    def on_chip(self, sender):
        self.cmp = None if self.cmp == sender.name else sender.name
        self.refresh()
        self.layout()

    def refresh(self):
        nid = self.nid
        name, kind, target, req, cue = F.NODES[nid]
        best = F.bests(self.app.entries)
        st = F.node_state(nid, best)
        unit = ' s hold' if kind == 'hold' else ' reps'
        lines = ['%s · target %d%s · your best %d%s' % (
            {'mastered': '✓ Mastered', 'available': 'Train now', 'locked': '🔒 Locked'}[st],
            target, unit, best.get(nid, 0), unit), cue]
        if req:
            lines.append('Builds on: ' + ', '.join('%s%s' % (F.NODES[r][0], ' ✓' if F.node_state(r, best) == 'mastered'
                                                              else '') for r in req))
        if st == 'locked':
            lines.append('You can still log it if you already train it.')
        self.info.text = '\n'.join(lines)
        if self.cmp:
            self.left.set(self.cmp)
        for b in self.chip_btns:
            on = b.name == self.cmp
            b.background_color = theme.AMBER if on else theme.PANEL
            b.tint_color = theme.BG if on else theme.TEXT

    def layout(self):
        W, H, p = self.width, self.height, 8
        ph = min(380.0, max(220.0, H * 0.5))
        if self.cmp:
            half = (W - 3 * p) / 2.0
            self.left.hidden = False
            self.left.frame = (p, p, half, ph)
            self.right.frame = (2 * p + half, p, half, ph)
        else:
            self.left.hidden = True
            self.right.frame = (p, p, W - 2 * p, ph)
        y = p + ph + p
        if self.related:
            self.cmp_lbl.frame = (p + 2, y, W, 14)
            y += 16
            x = p
            for b in self.chip_btns:
                w = len(b.title) * 6.6 + 22
                b.frame = (x, 0, w, 28)
                x += w + 6
            self.chips.frame = (0, y, W, 30)
            self.chips.content_size = (x + p, 30)
            y += 36
        else:
            self.cmp_lbl.frame = self.chips.frame = (0, y, 0, 0)
        self.log_btn.frame = (p, H - 52, W - 2 * p, 44)
        self.info.frame = (p + 2, y, W - 2 * p - 4, max(0, H - 60 - y))


# ---------------------------------------------------------------- health tab
@log.instrument
class HealthTab(ui.View):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.background_color = theme.BG
        mk = lambda t, a, hi=False: theme.button(t, a, bg=theme.PANEL_HI if hi else theme.PANEL,
                                                 fg=theme.AMBER if hi else theme.TEXT, size=14)
        self.pull_btn = mk('⇣ Pull from Health', lambda s: self.app.health_pull(), True)
        self.send_btn = mk('⇡ Send to Health', lambda s: self.app.health_send(), True)
        self.clip_btn = mk('Import clipboard', lambda s: self.app.check_clipboard(manual=True))
        self.copy_btn = mk('Copy setup steps', self.on_copy)
        self.kg_btn = mk('Body weight', lambda s: self.app.set_weight())
        self.dist_sc = ui.SegmentedControl()
        self.dist_sc.segments = ['mi', 'km']
        self.mass_sc = ui.SegmentedControl()
        self.mass_sc.segments = ['lb', 'kg']
        for sc in (self.dist_sc, self.mass_sc):
            sc.tint_color = theme.AMBER
            sc.action = self.on_units
        self.status = theme.label('', 12, theme.TEXT, align=ui.ALIGN_LEFT, lines=0)
        self.tvw = ui.TextView()
        self.tvw.editable = False
        self.tvw.background_color = theme.PANEL
        self.tvw.text_color = theme.TEXT
        self.tvw.font = (theme.MONO, 11)
        self.tvw.corner_radius = 8
        self.tvw.text = F.HEALTH_SETUP
        for v in (self.pull_btn, self.send_btn, self.clip_btn, self.copy_btn, self.kg_btn, self.dist_sc,
                  self.mass_sc, self.status, self.tvw):
            self.add_subview(v)

    def layout(self):
        W, H, p = self.width, self.height, 8
        half = (W - 3 * p) / 2.0
        self.pull_btn.frame = (p, 6, half, 40)
        self.send_btn.frame = (2 * p + half, 6, half, 40)
        self.clip_btn.frame = (p, 52, half, 36)
        self.copy_btn.frame = (2 * p + half, 52, half, 36)
        third = (W - 4 * p) / 3.0
        self.kg_btn.frame = (p, 94, third, 30)
        self.dist_sc.frame = (2 * p + third, 94, third, 30)
        self.mass_sc.frame = (3 * p + 2 * third, 94, third, 30)
        self.status.frame = (p + 2, 130, W - 2 * p, 64)
        self.tvw.frame = (p, 198, W - 2 * p, max(0, H - 206))

    def refresh(self):
        d = self.app.d
        self.dist_sc.selected_index = 0 if self.app.units[0] == 'mi' else 1
        self.mass_sc.selected_index = 0 if self.app.units[1] == 'lb' else 1
        n = len(self.app.unsynced())
        self.send_btn.title = ('⇡ Send %d to Health' % n if n <= 40 else '⇡ Send 40 of %d' % n) if n else '⇡ Send to Health'
        kg = d.get('kg', 70.0)
        h = d.get('health', {})
        lines = ['Body weight %.1f %s (for calorie estimates)' % (
            kg / (F.KG_PER_LB if self.app.units[1] == 'lb' else 1.0), self.app.units[1])]
        lines.append('Last pull: %s' % (time.strftime('%b %d %H:%M', time.localtime(h['pull'])) if h.get('pull') else 'never'))
        lines.append('Last send: %s' % (time.strftime('%b %d %H:%M', time.localtime(h['send'])) if h.get('send') else 'never'))
        if self.app.waiting:
            lines.append('Waiting for Shortcuts… come back to Pythonista when it finishes.')
        elif h.get('note'):
            lines.append(h['note'])
        self.status.text = '\n'.join(lines)

    def on_units(self, sender):
        self.app.d['units'] = ['mi' if self.dist_sc.selected_index == 0 else 'km',
                               'lb' if self.mass_sc.selected_index == 0 else 'kg']
        self.app.changed()

    def on_copy(self, sender):
        clipboard.set(F.HEALTH_SETUP)
        console.hud_alert('Setup steps copied')


# ---------------------------------------------------------------- main view
TABS = [('Overview', 'over'), ('Cardio', 'cardio'), ('Skills', 'cali'), ('Strength', 'strength'),
        ('Mobility', 'mobility'), ('Sports', 'sports'), ('Moves', 'moves'), ('Health', 'health')]


@log.instrument
class FitnessView(ui.View):
    def __init__(self):
        super().__init__()
        self.background_color = theme.BG
        self.d = storage.load(APP, 'log.json') or {}
        self.d.setdefault('entries', [])
        self.d.setdefault('units', ['mi', 'lb'])
        self.d.setdefault('kg', 70.0)
        self.d.setdefault('steps', {})
        self.d.setdefault('health', {})
        self.waiting = None          # ('pull' | 'send', deadline, [ids])
        self.tabs = [OverviewTab(self), CardioTab(self), SkillsTab(self), StrengthTab(self),
                     MobilityTab(self), SportsTab(self), LibraryTab(self), HealthTab(self)]
        self.bar = ui.ScrollView()
        self.bar.shows_horizontal_scroll_indicator = False
        self.tab_btns = []
        for i, (title, _) in enumerate(TABS):
            b = ui.Button(title=title)
            b.font = (theme.BOLD, 13)
            b.corner_radius = 14
            b.name = str(i)
            b.action = lambda s: self.show_tab(int(s.name))
            self.tab_btns.append(b)
            self.bar.add_subview(b)
        self.add_subview(self.bar)
        for t in self.tabs:
            self.add_subview(t)
        self.current = min(self.d.get('tab', 0), len(self.tabs) - 1)
        self.show_tab(self.current)
        self.check_clipboard()

    # ---- state
    @property
    def entries(self):
        return self.d['entries']

    @property
    def units(self):
        return self.d['units']

    def unsynced(self):
        return [e for e in self.entries if e.get('src') == 'app' and not e.get('synced') and e['dur'] > 0]

    def changed(self):
        storage.save(APP, 'log.json', self.d)
        self.tabs[self.current].refresh()

    @on_main_thread
    def _apply(self, fn):
        fn()
        self.changed()

    # ---- layout / tabs
    def layout(self):
        x = 8
        for b in self.tab_btns:
            w = len(b.title) * 7.6 + 24
            b.frame = (x, 6, w, 28)
            x += w + 6
        self.bar.frame = (0, 0, self.width, 40)
        self.bar.content_size = (x + 8, 40)
        for t in self.tabs:
            t.frame = (0, 42, self.width, self.height - 42)

    def show_tab(self, i):
        self.current = i
        for j, t in enumerate(self.tabs):
            t.hidden = j != i
        for j, b in enumerate(self.tab_btns):
            b.background_color = theme.AMBER if j == i else theme.PANEL
            b.tint_color = theme.BG if j == i else theme.TEXT
        self.tabs[i].refresh()
        if self.d.get('tab') != i:
            self.d['tab'] = i
            storage.save(APP, 'log.json', self.d)
        if TABS[i][1] == 'cali' and not self.d.get('goal'):
            self.pick_goal()

    # ---- logging flows (dialogs run off the main thread)
    @log.bg
    def log_any(self):
        names = [n for _, n in F.DISCIPLINES]
        c = dialogs.list_dialog('Log which kind?', names)
        if c is None:
            return
        disc = F.DISCIPLINES[names.index(c)][0]
        if disc == 'cali':
            self.log_cali()
        elif disc == 'strength':
            self.log_lift()
        else:
            self.log_activity(disc)

    @log.bg
    def log_activity(self, disc, act=None, page=None):
        acts = [a for a in F.ACTIVITIES if a[2] == disc]
        if act in F.ACT:
            a = F.ACT[act]
        else:
            c = dialogs.list_dialog('Activity', [a[1] for a in acts])
            if c is None:
                return
            a = [x for x in acts if x[1] == c][0]
        dist, mass = self.units
        fields = [{'type': 'datetime', 'key': 't', 'title': 'Start', 'value': datetime.now()},
                  {'type': 'number', 'key': 'min', 'title': 'Minutes', 'value': '30'}]
        if a[5]:
            fields.append({'type': 'number', 'key': 'dist', 'title': 'Distance (%s)' % dist, 'value': ''})
        if disc == 'cardio':
            fields.append({'type': 'number', 'key': 'hr', 'title': 'Average heart rate (optional)', 'value': ''})
        fields += [{'type': 'number', 'key': 'rpe', 'title': 'Effort RPE 1–10 (optional)', 'value': ''},
                   {'type': 'number', 'key': 'kcal', 'title': 'Calories (blank = estimate)', 'value': ''},
                   {'type': 'text', 'key': 'notes', 'title': 'Notes', 'value': ''},
                   {'type': 'switch', 'key': 'send', 'title': 'Send to Apple Health now', 'value': False}]
        r = dialogs.form_dialog(a[1], fields)
        if not r:
            return
        minutes = _f(r.get('min'), 0) or 0
        if minutes <= 0:
            console.hud_alert('Minutes must be more than 0', 'error')
            return
        km = _f(r.get('dist'))
        if km:
            km *= F.KM_PER_MI if dist == 'mi' else 1.0
        hr = _f(r.get('hr'))
        rpe = _f(r.get('rpe'))
        e = F.entry(a[0], _ts(r.get('t')), minutes, km=km, kcal=_f(r.get('kcal')), hr=int(hr) if hr else None,
                    rpe=rpe, notes=r.get('notes', ''), kg=self.d['kg'])
        _log.info('logged %s %.0f min km=%s', a[0], minutes, km)

        def add():
            self.entries.append(e)
            self.entries.sort(key=lambda x: x['t'])
        self._apply(add)
        self._refresh_page(page)
        haptics.tap(1)
        if r.get('send'):
            self.health_send([e])

    @log.bg
    def log_lift(self, lift=None, page=None):
        mass = self.units[1]
        recent = []
        for e in reversed(self.entries):
            for s in e.get('sets') or []:
                if e['disc'] == 'strength' and s['ex'] not in recent:
                    recent.append(s['ex'])
        names = recent[:8] + [x for x in F.STRENGTH_LIFTS if x not in recent] + ['Other…']
        c = lift or dialogs.list_dialog('Lift', names)
        if c is None:
            return
        if c == 'Other…':
            try:
                c = console.input_alert('Exercise name', '', '', 'OK').strip()
            except KeyboardInterrupt:
                return
            if not c:
                return
        last = None
        for e in reversed(self.entries):
            for s in reversed(e.get('sets') or []):
                if s.get('ex') == c and s.get('kg'):
                    last = s
                    break
            if last:
                break
        k = F.KG_PER_LB if mass == 'lb' else 1.0
        r = dialogs.form_dialog(c, [
            {'type': 'number', 'key': 'w', 'title': 'Weight (%s)' % mass,
             'value': '%g' % round(last['kg'] / k, 1) if last else ''},
            {'type': 'number', 'key': 'reps', 'title': 'Reps', 'value': str(last['reps']) if last else '5'},
            {'type': 'number', 'key': 'sets', 'title': 'Sets', 'value': str(last.get('sets', 1)) if last else '3'}])
        if not r:
            return
        w, reps, sets = _f(r.get('w'), 0), int(_f(r.get('reps'), 0) or 0), int(_f(r.get('sets'), 1) or 1)
        if reps <= 0:
            return
        kg = w * k
        old = F.lift_history(self.entries).get(c)
        old_pr = max(v for t, v, s in old) if old else 0

        def add():
            sess = F.session_for(self.entries, 'strength', kg=self.d['kg'])
            F.add_set(sess, {'ex': c, 'kg': kg, 'reps': reps, 'sets': sets}, self.d['kg'])
        self._apply(add)
        self._refresh_page(page)
        if kg and F.e1rm(kg, reps) > old_pr and old_pr:
            haptics.tap(2)
            console.hud_alert('New %s PR: e1RM %.0f %s' % (c, F.e1rm(kg, reps) / k, mass), 'success', 1.6)
        else:
            haptics.tap(1)

    def _cali_set(self, nid):
        name, kind, target, req, cue = F.NODES[nid]
        unit = 'seconds held' if kind == 'hold' else 'reps'
        try:
            v = console.input_alert(name, 'Best set today (%s). Target %d.' % (unit, target), '', 'Log')
        except KeyboardInterrupt:
            return
        v = _f(v)
        if not v or v <= 0:
            return
        before = F.bests(self.entries)
        g = self.d.get('goal')
        old = F.tree_progress(g, before)['states'] if g else {}

        def add():
            sess = F.session_for(self.entries, 'cali', kg=self.d['kg'])
            s = {'ex': nid}
            s['hold' if kind == 'hold' else 'reps'] = int(v)
            F.add_set(sess, s, self.d['kg'])
        self._apply(add)
        after = F.bests(self.entries)
        if after.get(nid, 0) >= target > before.get(nid, 0):
            new = []
            if g:
                st = F.tree_progress(g, after)['states']
                new = [F.NODES[n][0] for n, s in st.items() if s == 'available' and old.get(n) == 'locked']
            haptics.tap(2)
            console.hud_alert('Mastered %s!%s' % (name, (' Unlocked: ' + ', '.join(new)) if new else ''),
                              'success', 2.0)
        else:
            haptics.tap(1)

    @log.bg
    def log_cali(self):
        g = self.d.get('goal')
        best = F.bests(self.entries)
        if g:
            pr = F.tree_progress(g, best)
            ids = pr['next'] + [n for n, s in pr['states'].items() if s == 'mastered']
        else:
            ids = []
        ids += [n for n in F.NODES if n not in ids]
        labels = ['%s%s' % (F.NODES[n][0], '  ✓' if F.node_state(n, best) == 'mastered' else '') for n in ids]
        c = dialogs.list_dialog('Exercise', labels)
        if c is None:
            return
        self._cali_set(ids[labels.index(c)])

    def push(self, v):
        nav = self.navigation_view
        if nav is not None:
            nav.push_view(v)
        else:
            v.present('sheet')

    def node_menu(self, nid):
        self.push(SkillDetail(self, nid))

    def open_move(self, item):
        key, title, anim, kind = item
        if kind == 'skill':
            self.node_menu(key)
        else:
            self.push(MoveDetail(self, kind, key, title, anim))

    def open_entry(self, e):
        self.push(EntryDetail(self, e))

    @on_main_thread
    def _refresh_page(self, page):
        if page is not None:
            page.refresh()

    @log.bg
    def delete_entry(self, e, page=None):
        try:
            console.alert('Delete this workout?', F.summary(e, *self.units), 'Delete')
        except KeyboardInterrupt:
            return
        if e in self.entries:
            self._apply(lambda: self.entries.remove(e))
        _log.info('deleted %s %s', e['act'], e['id'])
        if page is not None and page.navigation_view is not None:
            on_main_thread(page.navigation_view.pop_view)()

    @log.bg
    def log_set_for(self, nid, detail=None):
        self._cali_set(nid)
        if detail is not None:
            on_main_thread(detail.refresh)()

    @log.bg
    def pick_goal(self):
        best = F.bests(self.entries)
        labels = []
        for gid, name, tiers, blurb in F.GOALS:
            pr = F.tree_progress(gid, best)
            labels.append('%s  (%d/%d)' % (name, pr['done'], pr['total']))
        c = dialogs.list_dialog('Calisthenics goal', labels)
        if c is None:
            return
        gid = F.GOALS[labels.index(c)][0]
        _log.info('goal %s', gid)
        self._apply(lambda: self.d.__setitem__('goal', gid))

    @log.bg
    def edit_entry(self, e, page=None):
        u = self.units
        dist = u[0]
        k = F.KM_PER_MI if dist == 'mi' else 1.0
        fields = [{'type': 'datetime', 'key': 't', 'title': 'Start', 'value': datetime.fromtimestamp(e['t'])},
                  {'type': 'number', 'key': 'min', 'title': 'Minutes', 'value': '%g' % round(e['dur'] / 60.0, 1)},
                  {'type': 'number', 'key': 'kcal', 'title': 'Calories', 'value': '%d' % (e.get('kcal') or 0)}]
        if e.get('km') is not None or F.ACT.get(e['act'], F.ACT['sport'])[5]:
            fields.append({'type': 'number', 'key': 'dist', 'title': 'Distance (%s)' % dist,
                           'value': '%g' % round((e.get('km') or 0) / k, 2)})
        fields.append({'type': 'text', 'key': 'notes', 'title': 'Notes', 'value': e.get('notes', '')})
        r = dialogs.form_dialog('Edit', fields)
        if not r:
            return

        def upd():
            e['t'] = _ts(r.get('t'))
            e['dur'] = (_f(r.get('min'), e['dur'] / 60.0) or 0) * 60.0
            e['kcal'] = _f(r.get('kcal'), e.get('kcal'))
            if 'dist' in r:
                km = _f(r.get('dist'))
                e['km'] = km * k if km else None
            e['notes'] = r.get('notes', '')
            e['synced'] = False if e.get('src') == 'app' else e.get('synced')
            self.entries.sort(key=lambda x: x['t'])
        self._apply(upd)
        self._refresh_page(page)

    @log.bg
    def set_weight(self):
        mass = self.units[1]
        k = F.KG_PER_LB if mass == 'lb' else 1.0
        try:
            v = console.input_alert('Body weight (%s)' % mass, 'Used for calorie estimates', '%g' % round(self.d['kg'] / k, 1),
                                    'Save')
        except KeyboardInterrupt:
            return
        v = _f(v)
        if v and v > 0:
            self._apply(lambda: self.d.__setitem__('kg', v * k))

    # ---- Apple Health via Shortcuts
    def health_send(self, es=None):
        es = es or self.unsynced()
        if not es:
            console.hud_alert('Everything is already in Health')
            return
        es = es[-40:]
        url = F.run_url(F.SC_LOG, F.export_payload(es))
        _log.info('health send %d workouts (%d bytes url)', len(es), len(url))
        self._wait('send', [e['id'] for e in es])
        self._open(url)

    def health_pull(self):
        _log.info('health pull')
        self._wait('pull', [])
        self._open(F.run_url(F.SC_PULL))

    @on_main_thread
    def _open(self, url):
        webbrowser.open(url)

    @on_main_thread
    def _wait(self, kind, ids):
        self.waiting = (kind, time.time() + 300, ids)
        if kind == 'send':
            self.d['health']['pending'] = ids
            storage.save(APP, 'log.json', self.d)
        self.update_interval = 1.0
        if TABS[self.current][1] == 'health':
            self.tabs[self.current].refresh()

    def update(self):
        if not self.waiting:
            self.update_interval = 0
            return
        if time.time() > self.waiting[1]:
            _log.info('health %s: gave up waiting for the clipboard', self.waiting[0])
            self.d['health']['note'] = 'No reply from Shortcuts. Check the shortcut name (%s).' % (
                F.SC_LOG if self.waiting[0] == 'send' else F.SC_PULL)
            self.waiting = None
            self.changed()
            return
        self.check_clipboard()

    def check_clipboard(self, manual=False):
        try:
            text = clipboard.get() or ''
        except Exception:
            text = ''
        head = text.lstrip()[:12]
        if head.startswith(F.OK_MARK):
            ids = set(self.d['health'].get('pending') or [])
            n = 0
            for e in self.entries:
                if e['id'] in ids:
                    e['synced'] = True
                    n += 1
            self.d['health']['pending'] = []
            self.d['health']['send'] = time.time()
            self.d['health']['note'] = 'Sent %d workout%s to Health.' % (n, '' if n == 1 else 's')
            _log.info('health send confirmed: %d', n)
            clipboard.set('')
            self.waiting = None
            self.changed()
            console.hud_alert('Saved %d to Apple Health' % n, 'success')
        elif head.startswith(F.PULL_MARK):
            p = F.parse_pull(text)
            added, matched = F.merge_pull(self.entries, p, self.d['kg'])
            self.d['steps'].update(p['steps'])
            if p['weights']:
                t, kg = max(p['weights'])
                if kg and 25 < kg < 350:
                    self.d['kg'] = kg
            note = 'Pulled %d workout%s (%d new, %d already here), %d days of steps%s.' % (
                len(p['workouts']), '' if len(p['workouts']) == 1 else 's', added, matched, len(p['steps']),
                ', weight' if p['weights'] else '')
            if p['errors']:
                note += ' %d line%s not understood.' % (len(p['errors']), '' if len(p['errors']) == 1 else 's')
                _log.warning('health pull: unparsed lines: %s', p['errors'][:5])
            _log.info('health pull: %s', note)
            self.d['health']['pull'] = time.time()
            self.d['health']['note'] = note
            clipboard.set('')
            self.waiting = None
            self.changed()
            console.hud_alert('Health: %d new workout%s' % (added, '' if added == 1 else 's'), 'success')
        elif manual:
            console.hud_alert('No Health data on the clipboard', 'error')

    def stop(self):
        self.update_interval = 0
        storage.save(APP, 'log.json', self.d)


def make_view():
    return FitnessView()
