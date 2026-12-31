"""Figures for the Electrical app, drawn with ui.Path.

Figure(spec) draws one dict spec; kinds:
  xy        line plot: series, hlines, vlines, points, optional log x
  wheel     Ohm's law / power wheel, lighting the formulas in use
  phasor    phasor circle; with animate=True the vectors turn and trace their sine waves
  triangle  power triangle P, Q, S with the angle
  bars      stacked horizontal budget bars
  resistor  a resistor with colour bands
  network   series chain or parallel ladder of resistors with per-resistor labels
"""
import math
import time

import ui

from ptlib import theme, elec

FONT = theme.FONT
MONO = theme.MONO
TAU = 2 * math.pi


def _alpha(hexcol, a):
    h = hexcol.lstrip('#')
    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0, a)


def _text(s, x, y, w, h, size=10, color=theme.MUTED, align=ui.ALIGN_LEFT, font=FONT):
    ui.draw_string(s, rect=(x, y, w, h), font=(font, size), color=color, alignment=align)


def _line(x0, y0, x1, y1, color, w=1.0, dash=None):
    p = ui.Path()
    p.move_to(x0, y0)
    p.line_to(x1, y1)
    p.line_width = w
    if dash:
        p.set_line_dash(dash)
    ui.set_color(color)
    p.stroke()


def _panel(W, H, title):
    ui.set_color(theme.PANEL)
    ui.Path.rounded_rect(0, 0, W, H, 10).fill()
    if title:
        _text(title, 10, 5, W - 20, 16, 12, theme.TEXT, font=theme.BOLD)


def nice_ticks(lo, hi, n=5):
    span = hi - lo
    if span <= 0:
        return [lo]
    raw = span / float(n)
    mag = 10 ** math.floor(math.log10(raw))
    step = min((m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw), default=10 * mag)
    first = math.ceil(lo / step - 1e-9) * step
    out, v = [], first
    while v <= hi + step * 1e-6:
        out.append(0.0 if abs(v) < step * 1e-9 else v)
        v += step
    return out


def _fmt(v, unit=''):
    if unit:
        return elec.fmt_si(v, unit, 2).replace(' ', '')
    a = abs(v)
    if a >= 1000 or (a and a < 0.01):
        return elec.fmt_si(v, '', 2).replace(' ', '')
    return '%g' % round(v, 3)


# ---------------------------------------------------------------- xy
def draw_xy(W, H, s):
    _panel(W, H, s.get('title'))
    L, R, T, B = 46, 12, 26, 28
    pw, ph = W - L - R, H - T - B
    logx = s.get('logx', False)
    series = [se for se in s.get('series', []) if len(se.get('pts', [])) > 1]
    xs = [x for se in series for x, _ in se['pts']] + [v[0] for v in s.get('vlines', [])] + \
        [p[0] for p in s.get('points', [])]
    ys = [y for se in series for _, y in se['pts']] + [h[0] for h in s.get('hlines', [])] + \
        [p[1] for p in s.get('points', [])]
    if not xs or not ys:
        _text('no data', 0, H / 2 - 8, W, 16, 11, align=ui.ALIGN_CENTER)
        return
    x0, x1 = s.get('xlim') or (min(xs), max(xs))
    y0, y1 = s.get('ylim') or (min(ys), max(ys))
    if s.get('y0') is not None:
        y0 = min(y0, s['y0'])
    if y1 - y0 <= 0:
        y1 = y0 + (abs(y0) or 1.0)
    pad = (y1 - y0) * 0.06
    if not s.get('ylim'):
        y1 += pad
        if s.get('y0') is None:
            y0 -= pad
    if logx:
        x0, x1 = max(x0, 1e-15), max(x1, x0 * 10)
        lx0, lx1 = math.log10(x0), math.log10(x1)

        def X(x):
            return L + (math.log10(max(x, 1e-15)) - lx0) / (lx1 - lx0) * pw
    else:
        if x1 - x0 <= 0:
            x1 = x0 + 1

        def X(x):
            return L + (x - x0) / (x1 - x0) * pw

    def Y(y):
        return T + ph - (y - y0) / (y1 - y0) * ph

    # grid + tick labels
    xu, yu = s.get('xunit', ''), s.get('yunit', '')
    for v in nice_ticks(y0, y1, 4):
        y = Y(v)
        _line(L, y, L + pw, y, theme.PANEL_HI, 0.5)
        _text(_fmt(v, yu), 0, y - 7, L - 5, 14, 9, align=ui.ALIGN_RIGHT)
    if logx:
        d = int(math.floor(lx0))
        while d <= lx1 + 1e-9:
            for m in range(1, 10):
                v = m * 10 ** d
                if v < x0 * 0.999 or v > x1 * 1.001:
                    continue
                x = X(v)
                _line(x, T, x, T + ph, theme.PANEL_HI, 0.8 if m == 1 else 0.3)
                if m == 1:
                    _text(_fmt(v, xu), x - 30, T + ph + 3, 60, 12, 9, align=ui.ALIGN_CENTER)
            d += 1
    else:
        for v in nice_ticks(x0, x1, 5):
            x = X(v)
            _line(x, T, x, T + ph, theme.PANEL_HI, 0.5)
            _text(_fmt(v, xu), x - 30, T + ph + 3, 60, 12, 9, align=ui.ALIGN_CENTER)
    _text(s.get('xlabel', ''), L, H - 13, pw, 12, 9, align=ui.ALIGN_CENTER)
    _text(s.get('ylabel', ''), L + 4, T, pw, 12, 9)
    # clip region
    with ui.GState():
        ui.Path.rect(L, T, pw, ph).add_clip()
        for h in s.get('hlines', []):
            y = Y(h[0])
            col = h[2] if len(h) > 2 else theme.RED
            _line(L, y, L + pw, y, col, 1.0, [4, 3])
        for v in s.get('vlines', []):
            x = X(v[0])
            col = v[2] if len(v) > 2 else theme.MUTED
            _line(x, T, x, T + ph, col, 1.0, [4, 3])
        for se in series:
            p = ui.Path()
            for i, (x, y) in enumerate(se['pts']):
                (p.move_to if i == 0 else p.line_to)(X(x), Y(y))
            p.line_width = se.get('w', 1.6)
            if se.get('dash'):
                p.set_line_dash(se['dash'])
            ui.set_color(se.get('color', theme.CYAN))
            p.stroke()
        for pt in s.get('points', []):
            x, y = X(pt[0]), Y(pt[1])
            col = pt[3] if len(pt) > 3 else theme.AMBER
            ui.set_color(col)
            ui.Path.oval(x - 4, y - 4, 8, 8).fill()
    # labels outside the clip so they stay readable
    for h in s.get('hlines', []):
        if len(h) > 1 and h[1]:
            col = h[2] if len(h) > 2 else theme.RED
            _text(h[1], L + 4, Y(h[0]) - 13, pw - 8, 12, 9, col, ui.ALIGN_RIGHT)
    for v in s.get('vlines', []):
        if len(v) > 1 and v[1]:
            col = v[2] if len(v) > 2 else theme.MUTED
            x = X(v[0])
            right = x < L + pw * 0.7
            _text(v[1], x + 3 if right else x - 123, T + 2, 120, 12, 9, col,
                  ui.ALIGN_LEFT if right else ui.ALIGN_RIGHT)
    for pt in s.get('points', []):
        if len(pt) > 2 and pt[2]:
            x, y = X(pt[0]), Y(pt[1])
            right = x < L + pw * 0.6
            _text(pt[2], x + 7 if right else x - 157, y - 15, 150, 12, 9, theme.TEXT,
                  ui.ALIGN_LEFT if right else ui.ALIGN_RIGHT)
    # legend
    names = [(se['label'], se.get('color', theme.CYAN)) for se in series if se.get('label')]
    x = W - 10
    for name, col in reversed(names):
        tw = len(name) * 5.6 + 4
        x -= tw + 12
        if x < 10 + len(s.get('title') or '') * 7:
            break
        ui.set_color(col)
        ui.Path.rect(x, 10, 8, 8).fill()
        _text(name, x + 10, 7, tw + 2, 14, 9)


# ---------------------------------------------------------------- Ohm's law wheel
WHEEL = {
    # quantity: (centre-angle in ui degrees (clockwise from 3 o'clock), unit, [(formula, inputs)])
    'p': (225, 'W', [('V·I', 'iv'), ('I²·R', 'ir'), ('V²/R', 'rv')]),
    'v': (315, 'V', [('I·R', 'ir'), ('P/I', 'ip'), ('√(P·R)', 'pr')]),
    'i': (45, 'A', [('V/R', 'rv'), ('P/V', 'pv'), ('√(P/R)', 'pr')]),
    'r': (135, 'Ω', [('V/I', 'iv'), ('V²/P', 'pv'), ('P/I²', 'ip')]),
}


def _sector(cx, cy, r0, r1, a0, a1):
    p = ui.Path()
    p.move_to(cx + r0 * math.cos(a0), cy + r0 * math.sin(a0))
    p.add_arc(cx, cy, r1, a0, a1, True)
    p.add_arc(cx, cy, r0, a1, a0, False)
    p.close()
    return p


def draw_wheel(W, H, s):
    _panel(W, H, s.get('title'))
    cx, cy = W / 2.0, H / 2.0 + 8
    R1 = min(W, H - 30) / 2.0 - 4
    R0 = R1 * 0.42
    given = ''.join(sorted(s.get('given', '')))
    vals = s.get('values', {})
    for q, (mid, unit, formulas) in WHEEL.items():
        a0, a1 = math.radians(mid - 45), math.radians(mid + 45)
        is_in = q in given
        known = vals.get(q) is not None
        col = theme.CYAN if is_in else (theme.AMBER if known else theme.MUTED)
        ui.set_color(_alpha(col, 0.30 if known else 0.10))
        _sector(cx, cy, 0.001, R0, a0, a1).fill()
        # three formulas
        for k, (f, needs) in enumerate(formulas):
            b0 = a0 + (a1 - a0) * k / 3.0
            b1 = a0 + (a1 - a0) * (k + 1) / 3.0
            used = given == needs and not is_in
            p = _sector(cx, cy, R0 + 2, R1, b0 + 0.01, b1 - 0.01)
            ui.set_color(_alpha(theme.AMBER, 0.55) if used else theme.PANEL_HI)
            p.fill()
            bm, rm = (b0 + b1) / 2.0, (R0 + R1) / 2.0 + 2
            tx, ty = cx + rm * math.cos(bm), cy + rm * math.sin(bm)
            _text(f, tx - 30, ty - 7, 60, 14, 11 if len(f) < 6 else 10,
                  theme.BG if used else theme.TEXT, ui.ALIGN_CENTER, MONO)
        # centre quadrant: letter + value
        rm = R0 * 0.55
        mx, my = cx + rm * math.cos(math.radians(mid)), cy + rm * math.sin(math.radians(mid))
        _text(q.upper(), mx - 20, my - 17, 40, 20, 17, col, ui.ALIGN_CENTER, theme.BOLD)
        v = vals.get(q)
        _text(elec.fmt_si(v, unit, 3) if v is not None else '?', mx - 34, my + 2, 68, 12, 9,
              theme.TEXT if v is not None else theme.MUTED, ui.ALIGN_CENTER, MONO)
    ring = ui.Path.oval(cx - R1, cy - R1, 2 * R1, 2 * R1)
    ring.line_width = 1.0
    ui.set_color(theme.MUTED)
    ring.stroke()
    _line(cx - R1, cy, cx + R1, cy, theme.BG, 2)
    _line(cx, cy - R1, cx, cy + R1, theme.BG, 2)
    _text('cyan = given   amber = formula used', 10, H - 16, W - 20, 12, 9, align=ui.ALIGN_RIGHT)


# ---------------------------------------------------------------- phasors
def _arrow(x0, y0, x1, y1, color, w=2.0):
    _line(x0, y0, x1, y1, color, w)
    a = math.atan2(y1 - y0, x1 - x0)
    L = 8
    p = ui.Path()
    p.move_to(x1, y1)
    p.line_to(x1 - L * math.cos(a - 0.4), y1 - L * math.sin(a - 0.4))
    p.line_to(x1 - L * math.cos(a + 0.4), y1 - L * math.sin(a + 0.4))
    p.close()
    ui.set_color(color)
    p.fill()


def draw_phasor(W, H, s, t=0.0):
    """vectors: [(magnitude 0..1, angle deg (ccw, maths convention), color, label)]."""
    _panel(W, H, s.get('title'))
    vecs = s.get('vectors', [])
    waves = s.get('waves', True)
    side = min(H - 34, W * (0.48 if waves else 1.0))
    R = side / 2.0 - 6
    cx, cy = (10 + R + 6) if waves else W / 2.0, 28 + side / 2.0
    spin = TAU * 0.25 * t if s.get('animate') else 0.0  # quarter turn a second
    # axes + circle
    for f in (1.0, 0.5):
        c = ui.Path.oval(cx - R * f, cy - R * f, 2 * R * f, 2 * R * f)
        c.line_width = 0.6
        ui.set_color(theme.PANEL_HI)
        c.stroke()
    _line(cx - R, cy, cx + R, cy, theme.PANEL_HI, 0.6)
    _line(cx, cy - R, cx, cy + R, theme.PANEL_HI, 0.6)
    tips = []
    for mag, ang, col, lab in vecs:
        a = math.radians(ang) + spin
        x, y = cx + R * mag * math.cos(a), cy - R * mag * math.sin(a)
        _arrow(cx, cy, x, y, col, 2.2)
        tips.append((x, y, mag, math.radians(ang), col, lab))
        if not s.get('animate'):
            _text(lab, x + (4 if x >= cx else -64), y - (14 if y < cy else -2), 60, 12, 9, col,
                  ui.ALIGN_LEFT if x >= cx else ui.ALIGN_RIGHT)
    if s.get('angle_label'):
        _text(s['angle_label'], cx - R, cy + R + 2, 2 * R, 12, 9, theme.TEXT, ui.ALIGN_CENTER)
    if not waves:
        return
    # waves: each vector's vertical projection traced to the right (time runs leftward history)
    wx0, wx1 = cx + R + 14, W - 10
    _line(wx0, cy, wx1, cy, theme.PANEL_HI, 0.6)
    _line(wx0, cy - R, wx0, cy + R, theme.PANEL_HI, 0.6)
    cycles = 1.5
    n = 90
    for x, y, mag, a0, col, lab in tips:
        p = ui.Path()
        for k in range(n + 1):
            u = k / float(n)
            ph = a0 + spin - TAU * cycles * u
            px, py = wx0 + (wx1 - wx0) * u, cy - R * mag * math.sin(ph)
            (p.move_to if k == 0 else p.line_to)(px, py)
        p.line_width = 1.6
        ui.set_color(col)
        p.stroke()
        if s.get('animate'):
            _line(x, y, wx0, y, _alpha(col, 0.5), 0.8, [2, 3])
            ui.set_color(col)
            ui.Path.oval(wx0 - 3, y - 3, 6, 6).fill()
    # legend
    lx = wx0
    for x, y, mag, a0, col, lab in tips:
        ui.set_color(col)
        ui.Path.rect(lx, H - 14, 8, 8).fill()
        _text(lab, lx + 10, H - 17, 90, 12, 9)
        lx += 12 + len(lab) * 5.6 + 8


# ---------------------------------------------------------------- power triangle
def draw_triangle(W, H, s):
    _panel(W, H, s.get('title'))
    P, Q, S = s['p'], s['q'], s['s']
    if S <= 0:
        return
    L, T, Rm, B = 20, 28, 20, 22
    scale = min((W - L - Rm - 110) / max(P, 1e-9), (H - T - B) / max(abs(Q), S * 0.05))
    x0 = L
    y0 = T + (abs(Q) * scale if Q > 0 else 0) + 4
    xp, yq = x0 + P * scale, y0 - Q * scale
    fill = ui.Path()
    fill.move_to(x0, y0)
    fill.line_to(xp, y0)
    fill.line_to(xp, yq)
    fill.close()
    ui.set_color(_alpha(theme.AMBER, 0.12))
    fill.fill()
    _line(x0, y0, xp, y0, theme.GREEN, 2.5)
    _line(xp, y0, xp, yq, theme.CYAN, 2.5)
    _line(x0, y0, xp, yq, theme.AMBER, 2.5)
    unit = s.get('unit', '')
    _text('P %s' % elec.fmt_si(P, 'W', 3), x0, y0 + 3 if Q >= 0 else y0 - 15, xp - x0, 12, 9, theme.GREEN,
          ui.ALIGN_CENTER)
    _text('Q %s' % elec.fmt_si(Q, 'var', 3), xp + 6, (y0 + yq) / 2 - 6, 100, 12, 9, theme.CYAN)
    _text('S %s' % elec.fmt_si(S, 'VA', 3), x0 + (xp - x0) * 0.25 - 60, (y0 + yq) / 2 - 16, 120, 12, 9,
          theme.AMBER, ui.ALIGN_CENTER)
    arc = ui.Path()
    a = math.atan2(-(yq - y0), xp - x0)
    r = 26
    arc.move_to(x0 + r, y0)
    arc.add_arc(x0, y0, r, 0, -a, a < 0) if a else None
    arc.line_width = 1
    ui.set_color(theme.TEXT)
    arc.stroke()
    _text('φ %.1f°%s' % (math.degrees(a), unit), x0 + r + 4, y0 - (16 if Q > 0 else -2), 90, 12, 9, theme.TEXT)


# ---------------------------------------------------------------- bars
def draw_bars(W, H, s):
    _panel(W, H, s.get('title'))
    rows = s.get('rows', [])
    if not rows:
        return
    L, Rm, T = 70, 10, 26
    rh = min(34, (H - T - 6) / float(len(rows)))
    for k, row in enumerate(rows):
        y = T + k * rh
        total = sum(v for v, _, _ in row['parts']) or 1.0
        _text(row['label'], 8, y + rh / 2 - 7, L - 12, 14, 10, theme.TEXT)
        x = L
        bw = W - L - Rm
        for v, col, name in row['parts']:
            w = bw * v / total
            ui.set_color(col)
            ui.Path.rect(x, y + 4, max(0.5, w - 1), rh - 10).fill()
            if w > 46:
                _text(name, x + 4, y + rh / 2 - 7, w - 8, 14, 9, theme.BG, ui.ALIGN_LEFT, theme.BOLD)
            x += w


# ---------------------------------------------------------------- resistor
BAND_RGB = {'black': '#151515', 'brown': '#7a4a1e', 'red': '#d63030', 'orange': '#f08a1c',
            'yellow': '#f2d21b', 'green': '#2f9e44', 'blue': '#2f6fe0', 'violet': '#8e44c8',
            'grey': '#8a8a8a', 'white': '#f2f2f2', 'gold': '#c9a227', 'silver': '#c4c4c4'}


def draw_resistor(W, H, s):
    _panel(W, H, s.get('title'))
    bands = s.get('bands', [])
    cy = 28 + (H - 60) / 2.0
    bw, bh = W * 0.74, min(56, H - 70)
    x0 = (W - bw) / 2.0
    _line(14, cy, x0 + 4, cy, '#b8b8b8', 3)
    _line(x0 + bw - 4, cy, W - 14, cy, '#b8b8b8', 3)
    ui.set_color('#d9c49a')
    ui.Path.rounded_rect(x0, cy - bh / 2, bw, bh, bh * 0.35).fill()
    ui.set_color('#c8b183')
    ui.Path.rounded_rect(x0 + bw * 0.12, cy - bh / 2 + 3, bw * 0.76, bh - 6, 6).fill()
    n = len(bands)
    if not n:
        return
    gaps = [0.17 + 0.13 * i for i in range(n - 1)] + [0.84]
    names = s.get('names') or [''] * n
    for i, b in enumerate(bands):
        x = x0 + bw * gaps[i]
        ui.set_color(BAND_RGB.get(b, '#000000'))
        ui.Path.rect(x - 5, cy - bh / 2 + (0 if i in (0, n - 1) else 3), 10,
                     bh - (0 if i in (0, n - 1) else 6)).fill()
        _text(b, x - 24, cy + bh / 2 + 4, 48, 12, 8, theme.TEXT, ui.ALIGN_CENTER)
        _text(names[i], x - 24, cy + bh / 2 + 15, 48, 12, 8, theme.MUTED, ui.ALIGN_CENTER)
    if s.get('value'):
        _text(s['value'], 0, cy - bh / 2 - 22, W, 18, 15, theme.AMBER, ui.ALIGN_CENTER, theme.BOLD)


# ---------------------------------------------------------------- network
def _zig(x0, y0, x1, y1, color, w=1.6, teeth=6, amp=5):
    """A zig-zag resistor between two points with short leads."""
    dx, dy = x1 - x0, y1 - y0
    L = math.hypot(dx, dy)
    if L == 0:
        return
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux
    lead = L * 0.22
    p = ui.Path()
    p.move_to(x0, y0)
    p.line_to(x0 + ux * lead, y0 + uy * lead)
    body = L - 2 * lead
    for k in range(teeth * 2):
        t = lead + body * (k + 0.5) / (teeth * 2)
        sgn = 1 if k % 2 == 0 else -1
        p.line_to(x0 + ux * t + nx * amp * sgn, y0 + uy * t + ny * amp * sgn)
    p.line_to(x0 + ux * (L - lead), y0 + uy * (L - lead))
    p.line_to(x1, y1)
    p.line_width = w
    ui.set_color(color)
    p.stroke()


def draw_network(W, H, s):
    _panel(W, H, s.get('title'))
    rows = s.get('rows', [])[:8]
    if not rows:
        return
    wire = theme.MUTED
    cols = theme.SERIES
    if s.get('mode') == 'series':
        y = 28 + (H - 60) / 2.0
        x0, x1 = 26, W - 26
        n = len(rows)
        seg = (x1 - x0) / float(n)
        for k, r in enumerate(rows):
            a, b = x0 + k * seg, x0 + (k + 1) * seg
            _zig(a, y, b, y, cols[k % len(cols)])
            _text(elec.fmt_si(r['r'], 'Ω', 3), a, y - 24, seg, 12, 9, theme.TEXT, ui.ALIGN_CENTER, MONO)
            if 'v' in r:
                _text(elec.fmt_si(r['v'], 'V', 3), a, y + 10, seg, 12, 9, cols[k % len(cols)],
                      ui.ALIGN_CENTER, MONO)
        yb = H - 18
        _line(x0, y, x0, yb, wire)
        _line(x1, y, x1, yb, wire)
        _line(x0, yb, W / 2 - 8, yb, wire)
        _line(W / 2 + 8, yb, x1, yb, wire)
        _line(W / 2 - 8, yb - 9, W / 2 - 8, yb + 9, theme.TEXT, 2)  # battery
        _line(W / 2 + 8, yb - 5, W / 2 + 8, yb + 5, theme.TEXT, 3)
        if s.get('volts') is not None:
            _text('%s   I = %s' % (elec.fmt_si(s['volts'], 'V', 3), elec.fmt_si(s.get('i') or 0, 'A', 3)),
                  W / 2 + 16, yb - 16, W / 2 - 40, 12, 9, theme.AMBER, font=MONO)
    else:
        n = len(rows)
        xl, xr = 30, W - 10
        top, bot = 34, H - 14
        gap = (xr - xl) / float(n)
        _line(xl - 14, top, xr, top, wire)
        _line(xl - 14, bot, xr, bot, wire)
        for k, r in enumerate(rows):
            x = xl + gap * (k + 0.25)
            _zig(x, top, x, bot, cols[k % len(cols)], amp=4)
            _text(elec.fmt_si(r['r'], 'Ω', 3), x + 7, (top + bot) / 2 - 14, gap - 9, 12, 8, theme.TEXT,
                  ui.ALIGN_LEFT, MONO)
            if 'i' in r:
                _text(elec.fmt_si(r['i'], 'A', 3), x + 7, (top + bot) / 2 + 2, gap - 9, 12, 8,
                      cols[k % len(cols)], ui.ALIGN_LEFT, MONO)
        _line(xl - 14, top, xl - 14, (top + bot) / 2 - 8, wire)
        _line(xl - 14, (top + bot) / 2 + 8, xl - 14, bot, wire)
        _line(xl - 23, (top + bot) / 2 - 8, xl - 5, (top + bot) / 2 - 8, theme.TEXT, 2)
        _line(xl - 19, (top + bot) / 2 + 8, xl - 9, (top + bot) / 2 + 8, theme.TEXT, 3)


# ---------------------------------------------------------------- stacked columns
def draw_columns(W, H, s):
    """cats: x labels; stacks: [(name, color, [values per cat])]; yunit; empty: text when all zero."""
    _panel(W, H, s.get('title'))
    cats = s.get('cats', [])
    stacks = [st for st in s.get('stacks', []) if any(st[2])]
    n = len(cats)
    if not n:
        return
    L, R, T, B = 34, 10, 40, 18
    pw, ph = W - L - R, H - T - B
    totals = [sum(st[2][i] for st in stacks) for i in range(n)]
    top = max(totals + [0])
    if top <= 0:
        _text(s.get('empty', 'nothing logged yet'), 0, T + ph / 2 - 8, W, 16, 11, align=ui.ALIGN_CENTER)
    ticks = nice_ticks(0, top * 1.08 if top > 0 else 1, 3)
    ymax = max(ticks[-1], top) if ticks else 1

    def Y(v):
        return T + ph - v / ymax * ph

    for v in ticks:
        y = Y(v)
        _line(L, y, L + pw, y, theme.PANEL_HI, 0.5)
        _text(_fmt(v), 0, y - 7, L - 4, 14, 9, align=ui.ALIGN_RIGHT)
    bw = pw / float(n)
    hi = s.get('highlight')
    for i in range(n):
        base = 0.0
        x = L + i * bw + max(1.0, bw * 0.15)
        w = max(1.0, bw * 0.7)
        for name, col, vals in stacks:
            v = vals[i]
            if v > 0:
                ui.set_color(col)
                ui.Path.rect(x, Y(base + v), w, Y(base) - Y(base + v)).fill()
                base += v
        if n <= 31 and (n <= 14 or i % 2 == (n - 1) % 2):
            _text(cats[i], L + i * bw - 4, H - 15, bw + 8, 12, 8, theme.TEXT if i == hi else theme.MUTED,
                  ui.ALIGN_CENTER)
    x = 10
    for name, col, vals in stacks[:8]:
        tw = len(name) * 5.4 + 4
        if x + tw + 12 > W - 6:
            break
        ui.set_color(col)
        ui.Path.rect(x, 25, 8, 8).fill()
        _text(name, x + 10, 22, tw + 2, 14, 9)
        x += tw + 18


DRAW = {'xy': draw_xy, 'wheel': draw_wheel, 'phasor': draw_phasor, 'triangle': draw_triangle,
        'bars': draw_bars, 'columns': draw_columns, 'resistor': draw_resistor, 'network': draw_network}


class Figure(ui.View):
    def __init__(self, spec=None):
        super().__init__()
        self.background_color = None
        self.spec = spec or {}
        self.t0 = time.time()

    def set_spec(self, spec):
        self.spec = spec or {}
        self.update_interval = 1 / 30.0 if self.spec.get('animate') else 0
        self.set_needs_display()

    def update(self):
        self.set_needs_display()

    def draw(self):
        fn = DRAW.get(self.spec.get('kind'))
        if fn is None:
            return
        if fn is draw_phasor:
            fn(self.width, self.height, self.spec, time.time() - self.t0)
        else:
            fn(self.width, self.height, self.spec)
