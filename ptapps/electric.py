"""Electrical workbench: wire gauge, Ohm's law wheel, clamp meter, resistors, dividers,
colour codes, RC/RL, AC power, RLC, battery runtime and LED resistors, each with graphs.

Wire: enter power or current, system voltage, one-way run length and the
allowed drop. It sizes for voltage drop (CM = K*I*2L/Vdrop) and for ampacity
(the wire must carry the fuse, fuse = next standard size >= 1.25 x current),
recommends the thicker of the two, and lists neighbouring gauges with their
drop, voltage at the load, heat lost and ampacity. Presets cover common
12 V loads (blower motor on high/low, truck blower, fuel pump, lights) and a
120 V branch circuit.

Ohm: fill any two of V, I, R, P.

Meter: clamp reading (and loops through the jaws), battery and load
voltages, run length: gives the real current, how much the existing wiring
drops, its resistance and what gauge it behaves like.

Resistors, divider, colour code, RC/RL, AC, RLC, battery and LED tabs accept SI suffixes
(4k7, 100n, 22u, 2.2M). Every tab draws figures (ptlib/eplot.py) above its readout; the AC
and RLC phasor circles turn and trace their sine waves while the tab is showing.

All maths lives in ptlib/elec.py. Fields autosave.
"""
import math
import ui
import console
import dialogs
import clipboard
from objc_util import on_main_thread

from ptlib import theme, storage, log, elec, eplot

_log = log.get('electric')
TITLE = 'Electrical'
APP = 'electric'

PRESETS = [
    ('Car blower motor, high (15 A, 10 ft)', {'watts': '', 'amps': '15', 'volts': '12', 'feet': '10', 'drop': '3'}),
    ('Car blower motor, low (5 A)', {'watts': '', 'amps': '5', 'volts': '12', 'feet': '10', 'drop': '3'}),
    ('Truck/SUV blower, high (25 A)', {'watts': '', 'amps': '25', 'volts': '12', 'feet': '10', 'drop': '3'}),
    ('Electric fuel pump (8 A, 15 ft)', {'watts': '', 'amps': '8', 'volts': '12', 'feet': '15', 'drop': '3'}),
    ('Headlights 2 × 55 W (8 ft)', {'watts': '110', 'amps': '', 'volts': '12', 'feet': '8', 'drop': '3'}),
    ('Radiator fan (25 A, 6 ft)', {'watts': '', 'amps': '25', 'volts': '12', 'feet': '6', 'drop': '3'}),
    ('120 V 15 A circuit, 50 ft (NEC)', {'watts': '', 'amps': '15', 'volts': '120', 'feet': '50', 'drop': '3',
                                         'table': 1}),
]

WIRE_NOTES = """
Notes
• Size for running current. Inrush (2–3× for motors)
  lasts milliseconds: use a slow-blow fuse, not
  thicker wire.
• Chassis ratings assume one wire in free air. In a
  bundle or a hot engine bay, set derate to ~70%.
• K = 10.8 Cu / 17.0 Al is near room temperature;
  hot wire has ~20% more resistance.
• At 12 V, 3% is 0.36 V; motors tolerate ~5%,
  lights and electronics want ≤ 3%."""

METER_NOTES = """
Clamp meter checklist
• Needs DC current (Hall-effect). AC-only clamps
  read nothing on DC.
• Zero it with the jaws closed, then clamp ONE
  conductor; both wires cancel to ~0.
• Engine running; read each fan speed. MAX/INRUSH
  mode catches start-up current.
• Low currents: loop the wire N times through the
  jaws and enter N.
• Volts at the battery and at the motor (on high)
  show what the existing wiring drops."""


def _num(s):
    s = (s or '').strip().replace(',', '.')
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        raise ValueError('"%s" is not a number' % s)


def _fmt(x, nd=2):
    if x is None:
        return '-'
    if x == float('inf'):
        return '∞'
    return ('%.' + str(nd) + 'f') % x


class _FieldDelegate(object):
    def __init__(self, cb):
        self.cb = cb

    def textfield_did_change(self, tf):
        self.cb()

    def textfield_should_return(self, tf):
        tf.end_editing()
        return True


KB = {'dec': ui.KEYBOARD_DECIMAL_PAD, 'si': getattr(ui, 'KEYBOARD_NUMBERS', ui.KEYBOARD_DECIMAL_PAD),
      'text': getattr(ui, 'KEYBOARD_NUMBERS', ui.KEYBOARD_DECIMAL_PAD)}


@log.instrument
class FormTab(ui.View):
    """Grid of fields + segmented controls over a scrolling body: figures, then the readout.
    compute(tab) returns text, or (text, [figure specs]); a spec's 'h' sets its height."""

    def __init__(self, key, fields, segs, compute, state):
        super().__init__()
        self.key, self.compute, self.state = key, compute, state
        saved = state.setdefault(key, {})
        self.background_color = theme.BG
        self.delegate = _FieldDelegate(self.changed)
        self.fields, self.labels, self.segs = {}, {}, {}
        for f in fields:
            fkey, title, placeholder = f[:3]
            kb = f[3] if len(f) > 3 else 'dec'
            lb = theme.label(title, 11, theme.MUTED, align=ui.ALIGN_LEFT)
            tf = ui.TextField()
            tf.text = saved.get(fkey, '')
            tf.placeholder = placeholder
            tf.keyboard_type = KB[kb]
            tf.autocorrection_type = False
            tf.autocapitalization_type = ui.AUTOCAPITALIZE_NONE
            tf.clear_button_mode = 'while_editing'
            tf.background_color = theme.PANEL
            tf.text_color = theme.TEXT
            tf.tint_color = theme.AMBER
            tf.font = (theme.MONO, 16)
            tf.bordered = False
            tf.corner_radius = 8
            tf.delegate = self.delegate
            self.fields[fkey], self.labels[fkey] = tf, lb
            self.add_subview(lb)
            self.add_subview(tf)
        self.order = [f[0] for f in fields]
        for skey, options in segs:
            sc = ui.SegmentedControl()
            sc.segments = options
            sc.selected_index = min(saved.get(skey, 0), len(options) - 1)
            sc.tint_color = theme.AMBER
            sc.action = lambda s: self.changed()
            self.segs[skey] = sc
            self.add_subview(sc)
        self.seg_order = [s[0] for s in segs]
        self.body = ui.ScrollView()
        self.body.background_color = theme.BG
        self.body.shows_vertical_scroll_indicator = True
        self.add_subview(self.body)
        self.figs = []
        self.specs = []
        self.out = ui.TextView()
        self.out.editable = False
        self.out.scroll_enabled = False
        self.out.font = (theme.MONO, 12)
        self.out.text_color = theme.TEXT
        self.out.background_color = theme.BG
        self.body.add_subview(self.out)
        self.active = False
        self.recompute()

    def layout(self):
        W, p = self.width, 8
        col = (W - 3 * p) / 2.0
        y = p
        for i, k in enumerate(self.order):
            c = i % 2
            if i and c == 0:
                y += 52
            x = p + c * (col + p)
            self.labels[k].frame = (x + 2, y, col - 4, 14)
            self.fields[k].frame = (x, y + 15, col, 33)
        y += 52 + 2
        for k in self.seg_order:
            self.segs[k].frame = (p, y, W - 2 * p, 29)
            y += 29 + 6
        self.body.frame = (0, y, W, max(0, self.height - y))
        self.place_body()

    def place_body(self):
        W, p = self.width, 8
        y = 4
        for f, spec in zip(self.figs, self.specs):
            h = spec.get('h', 200)
            f.frame = (p, y, W - 2 * p, h)
            y += h + p
        lines = sum(1 + len(ln) // 50 for ln in (self.out.text or '').split('\n'))
        th = lines * 15.0 + 24
        self.out.frame = (p - 4, y, W - 2 * p + 8, th)
        self.body.content_size = (W, y + th + 8)

    def values(self):
        return dict((k, tf.text) for k, tf in self.fields.items())

    def seg(self, k):
        return self.segs[k].selected_index

    def apply(self, vals):
        for k, v in vals.items():
            if k in self.fields:
                self.fields[k].text = v
            elif k in self.segs:
                self.segs[k].selected_index = v
        self.changed()

    def end_editing(self):
        for tf in self.fields.values():
            tf.end_editing()

    def set_active(self, on):
        self.active = on
        for f in self.figs:
            f.update_interval = (1 / 30.0) if (on and f.spec.get('animate')) else 0

    def changed(self):
        saved = self.state[self.key]
        saved.update(self.values())
        for k in self.segs:
            saved[k] = self.seg(k)
        storage.save(APP, 'state.json', self.state)
        self.recompute()

    def recompute(self):
        specs = []
        try:
            r = self.compute(self)
            text, specs = (r, []) if isinstance(r, str) else r
        except ValueError as e:
            text = 'Check inputs: %s' % e
        except ZeroDivisionError:
            text = 'Check inputs: division by zero'
        except OverflowError:
            text = 'Check inputs: a value is out of range'
        self.out.text = text
        self.specs = [sp for sp in specs if sp]
        while len(self.figs) < len(self.specs):
            f = eplot.Figure()
            self.figs.append(f)
            self.body.add_subview(f)
        while len(self.figs) > len(self.specs):
            self.body.remove_subview(self.figs.pop())
        for f, sp in zip(self.figs, self.specs):
            f.set_spec(sp)
        self.set_active(self.active)
        self.place_body()


def _field_num(self, k, mult=1.0):
    """Field k as a float, accepting SI suffixes; a bare number is scaled by mult.
    Bad input raises ValueError, shown in the readout. Attached after the class so
    log.instrument does not log a traceback for every half-typed value."""
    return elec.parse_si(self.fields[k].text, mult)


FormTab.num = _field_num


# ---- calculators ----
def wire_text(t):
    v = t.values()
    watts, amps = _num(v['watts']), _num(v['amps'])
    volts, feet, pct = _num(v['volts']), _num(v['feet']), _num(v['drop'])
    derate = (_num(v['derate']) or 100.0) / 100.0
    if volts is None or feet is None or pct is None or (watts is None and amps is None):
        return ('Enter power OR current, plus volts, one-way length\n'
                'and allowed drop %. Presets: top right.\n' + WIRE_NOTES)
    material = ('copper', 'aluminum')[t.seg('material')]
    table = ('chassis', 'nec')[t.seg('table')]
    r = elec.size_wire(volts, feet, pct, current=amps, watts=None if amps is not None else watts,
                       material=material, table=table, derate=derate)
    src = '  (%s W / %s V)' % (_fmt(watts, 0), _fmt(volts, 1)) if amps is None else '  (%s W)' % _fmt(r['watts'], 0)
    tname = elec.TABLES[table][0]
    lines = [
        'Current   %s A%s' % (_fmt(r['current']), src),
        'Max drop  %s V  (%s%% of %s V)' % (_fmt(r['vdrop_max'], 3), _fmt(pct, 1), _fmt(volts, 1)),
        'Wire run  %s ft round trip (2 × %s ft)' % (_fmt(2 * feet, 0), _fmt(feet, 0)),
        'By drop   %s CM = %s AWG → %s' % (format(int(round(r['cm_needed'])), ','), _fmt(r['awg_exact'], 1),
                                           elec.label(r['by_drop']) + ' AWG' if r['by_drop'] is not None else '> 4/0'),
        'Fuse      %s A  (≥ 1.25 × %s A)' % (_fmt(r['fuse'], 1).rstrip('0').rstrip('.') if r['fuse'] else '> 400',
                                             _fmt(r['current'], 1)),
        'By amps   carry %s A → %s' % (_fmt(r['fuse'] or r['current'], 0),
                                       elec.label(r['by_amps']) + ' AWG' if r['by_amps'] is not None else 'none in table'),
        '          %s%s' % (tname, ', derated %d%%' % round(derate * 100) if derate != 1 else ''),
        '─' * 44,
        ('USE  %s AWG %s' % (elec.label(r['pick']), material)) if r['pick'] is not None else 'USE  thicker than 4/0',
        '     %s' % r['decides'],
        '─' * 44,
        'AWG  mΩ/ft  drop V    %   V@load  loss W  amps',
    ]
    for row in elec.gauge_rows(r):
        amp = '-' if row['amp'] is None else '%d' % row['amp']
        lines.append('%s%-4s %5.2f  %6.3f %5.1f%s %6.2f  %6.1f  %4s%s' % (
            '►' if row['pick'] else ' ', elec.label(row['awg']), row['mohm_ft'], row['vdrop'], row['pct'],
            ' ' if row['drop_ok'] else '!', row['v_load'], row['loss_w'], amp, '✓' if row['amp_ok'] else '✗'))
    lines.append('! = over the allowed drop   ✗ = below fuse rating')
    return '\n'.join(lines) + '\n' + WIRE_NOTES


def ohm_text(t):
    v = t.values()
    vals = dict((k, _num(v[k])) for k in ('v', 'i', 'r', 'p'))
    filled = [k for k, x in vals.items() if x is not None]
    if len(filled) != 2:
        return ('Fill exactly two of V, I, R, P (%d filled).\n\n'
                'V = I·R    P = V·I = I²·R = V²/R\n'
                'Example: 180 W blower at 12 V → 15 A, 0.8 Ω.' % len(filled))
    r = elec.ohms_law(**vals)
    return '\n'.join([
        'Voltage     %s V' % _fmt(r['v'], 3),
        'Current     %s A' % _fmt(r['i'], 3),
        'Resistance  %s Ω  (%s mΩ)' % (_fmt(r['r'], 4), _fmt(r['r'] * 1000 if r['r'] != float('inf') else None, 1)),
        'Power       %s W' % _fmt(r['p'], 2),
        '',
        'from %s' % ' and '.join(k.upper() for k in sorted(filled)),
    ])


def meter_text(t):
    v = t.values()
    clamp = _num(v['clamp'])
    if clamp is None:
        return 'Enter the clamp reading (A).\n' + METER_NOTES
    loops = int(_num(v['loops']) or 1)
    material = ('copper', 'aluminum')[t.seg('material')]
    m = elec.meter(clamp, loops, _num(v['vbat']), _num(v['vload']), _num(v['feet']), _num(v['inrush']), material)
    lines = ['Current      %s A%s' % (_fmt(m['current']), '  (%s ÷ %d loops)' % (_fmt(clamp, 2), loops) if loops > 1 else '')]
    if 'inrush' in m:
        lines.append('Inrush       %s A  = %s× running' % (_fmt(m['inrush'], 1), _fmt(m['inrush_ratio'], 1)))
    if 'vdrop' in m:
        lines += [
            'Wiring drop  %s V  (%s%%)' % (_fmt(m['vdrop'], 3), _fmt(m['pct'], 1)),
            'Load power   %s W at the motor' % _fmt(m['load_watts'], 1),
            'Lost in wire %s W' % _fmt(m['loss_w'], 1),
        ]
        if 'r_circuit' in m:
            lines.append('Circuit R    %s mΩ (wire+connectors+switch)' % _fmt(m['r_circuit'] * 1000, 1))
        if 'mohm_ft' in m:
            lines.append('Per foot     %s mΩ/ft → behaves like %s AWG' % (_fmt(m['mohm_ft'], 2), _fmt(m['awg_equiv'], 1)))
        if m.get('pct') is not None and m['pct'] > 5:
            lines.append('\nOver 5%: look for a corroded ground, tired connector or resistor pack before blaming wire size.')
        elif m.get('vdrop') is not None and m['vdrop'] <= 0:
            lines.append('\nNo drop measured: check meter leads / readings.')
    else:
        lines.append('\nAdd battery and motor volts to see the wiring drop.')
    return '\n'.join(lines) + '\n' + METER_NOTES


# ---- figures for the original tabs ----
def wire_tab(t):
    text = wire_text(t)
    v = t.values()
    try:
        watts, amps = _num(v['watts']), _num(v['amps'])
        volts, feet, pct = _num(v['volts']), _num(v['feet']), _num(v['drop'])
        if volts is None or feet is None or pct is None or (watts is None and amps is None):
            return text
        derate = (_num(v['derate']) or 100.0) / 100.0
        material = ('copper', 'aluminum')[t.seg('material')]
        table = ('chassis', 'nec')[t.seg('table')]
        r = elec.size_wire(volts, feet, pct, current=amps, watts=None if amps is not None else watts,
                           material=material, table=table, derate=derate)
    except (ValueError, ZeroDivisionError):
        return text
    xmax = max(2 * feet, 1.0)
    xs = [xmax * k / 40.0 for k in range(41)]
    series = []
    for k, row in enumerate(elec.gauge_rows(r)):
        pts = [(x, 100 * elec.drop(r['current'], x, row['awg'], material) / volts) for x in xs]
        series.append({'pts': pts, 'label': elec.label(row['awg']), 'w': 3.2 if row['pick'] else 1.3,
                       'color': theme.SERIES[k % len(theme.SERIES)]})
    drop_fig = {'kind': 'xy', 'h': 220, 'title': 'Drop vs run length (AWG)', 'series': series,
                'xlabel': 'one-way length (ft)', 'ylabel': 'drop %', 'ylim': (0, pct * 2.5),
                'hlines': [(pct, 'allowed %g%%' % pct, theme.RED)],
                'vlines': [(feet, 'run %g ft' % feet, theme.TEXT)]}
    # voltage at the load vs current for the picked gauge
    pick = r['pick'] if r['pick'] is not None else elec.SIZES[-1]
    imax = max(r['current'] * 2, 1.0)
    curve = [(imax * k / 40.0, volts - elec.drop(imax * k / 40.0, feet, pick, material)) for k in range(41)]
    vl = volts - elec.drop(r['current'], feet, pick, material)
    load_fig = {'kind': 'xy', 'h': 170, 'title': 'Volts at the load, %s AWG' % elec.label(pick),
                'series': [{'pts': curve, 'color': theme.CYAN}], 'xlabel': 'current (A)', 'ylabel': 'V',
                'hlines': [(volts * (1 - pct / 100.0), 'limit', theme.RED)],
                'points': [(r['current'], vl, '%.2f V at %.1f A' % (vl, r['current']))]}
    return text, [drop_fig, load_fig]


def ohm_tab(t):
    text = ohm_text(t)
    v = t.values()
    vals = dict((k, _num(v[k])) for k in ('v', 'i', 'r', 'p'))
    filled = ''.join(sorted(k for k, x in vals.items() if x is not None))
    res = {}
    if len(filled) == 2:
        try:
            res = elec.ohms_law(**vals)
        except (ValueError, ZeroDivisionError):
            res = {}
    wheel = {'kind': 'wheel', 'h': 300, 'title': "Ohm's law & power wheel", 'given': filled if res else '',
             'values': res if res else vals}
    figs = [wheel]
    if res and res['r'] not in (0, float('inf')) and res['i'] > 0:
        R, I = res['r'], res['i']
        pts = [(2 * I * k / 40.0, (2 * I * k / 40.0) ** 2 * R) for k in range(41)]
        vpts = [(2 * I * k / 40.0, 2 * I * k / 40.0 * R) for k in range(41)]
        figs.append({'kind': 'xy', 'h': 180, 'title': 'At R = %s' % elec.fmt_si(R, 'Ω'),
                     'series': [{'pts': pts, 'color': theme.AMBER}], 'yunit': 'W',
                     'xlabel': 'current (A)', 'ylabel': 'power P = I²R', 'y0': 0,
                     'points': [(I, res['p'], '%s at %s' % (elec.fmt_si(res['p'], 'W'), elec.fmt_si(I, 'A')))]})
        figs.append({'kind': 'xy', 'h': 160, 'title': 'I–V line (slope 1/R)',
                     'series': [{'pts': [(y, x) for x, y in vpts], 'color': theme.CYAN}], 'yunit': 'A',
                     'xlabel': 'voltage (V)', 'y0': 0,
                     'points': [(res['v'], I, '%s, %s' % (elec.fmt_si(res['v'], 'V'), elec.fmt_si(I, 'A')),
                                 theme.CYAN)]})
    return text, figs


def meter_tab(t):
    text = meter_text(t)
    v = t.values()
    try:
        clamp = _num(v['clamp'])
        if clamp is None:
            return text
        loops = int(_num(v['loops']) or 1)
        material = ('copper', 'aluminum')[t.seg('material')]
        m = elec.meter(clamp, loops, _num(v['vbat']), _num(v['vload']), _num(v['feet']), _num(v['inrush']),
                       material)
    except (ValueError, ZeroDivisionError):
        return text
    rows = []
    if 'vdrop' in m and m['vdrop'] > 0:
        rows.append({'label': 'Volts', 'parts': [(m['load_watts'] / m['current'] if m['current'] else 0, theme.GREEN,
                                                  'load %.2f V' % (m['load_watts'] / m['current'] if m['current'] else 0)),
                                                 (m['vdrop'], theme.RED, 'wire %.2f V' % m['vdrop'])]})
        rows.append({'label': 'Power', 'parts': [(m['load_watts'], theme.GREEN, 'load %.0f W' % m['load_watts']),
                                                 (m['loss_w'], theme.RED, 'lost %.0f W' % m['loss_w'])]})
    if 'inrush' in m and m['inrush'] > m['current']:
        rows.append({'label': 'Current', 'parts': [(m['current'], theme.CYAN, 'run %.1f A' % m['current']),
                                                   (m['inrush'] - m['current'], theme.AMBER,
                                                    'inrush %.0f A' % m['inrush'])]})
    if not rows:
        return text
    return text, [{'kind': 'bars', 'h': 34 + 34 * len(rows), 'title': 'Where the volts and watts go',
                   'rows': rows}]


# ---- new tabs ----
def _si(x, unit, d=3):
    return elec.fmt_si(x, unit, d)


def res_tab(t):
    raw = (t.fields['vals'].text or '').replace(';', ',').replace(' ', ',')
    vals = [elec.parse_si(x) for x in raw.split(',') if x.strip()]
    if not vals:
        return 'Enter resistor values separated by commas, e.g. 100, 220, 4k7.'
    mode = ('series', 'parallel')[t.seg('mode')]
    volts = t.num('v')
    n = elec.network(vals, mode, volts)
    lines = ['Total       %s  (%s of %d)' % (_si(n['total'], 'Ω', 4), mode, len(vals))]
    near = elec.standard_values(n['total'], 'E24')
    lines.append('Nearest E24 %s' % _si(near[1], 'Ω'))
    if volts is not None:
        lines += ['Current     %s' % _si(n['i'], 'A'), 'Power       %s total' % _si(n['p'], 'W'), '',
                  '  #  R          V          I          P']
        for k, row in enumerate(n['rows']):
            lines.append('%3d  %-10s %-10s %-10s %s' % (k + 1, _si(row['r'], 'Ω'), _si(row['v'], 'V'),
                                                          _si(row['i'], 'A'), _si(row['p'], 'W')))
    if mode == 'parallel':
        lines.append('\nParallel is always less than the smallest resistor.')
    else:
        lines.append('\nSeries current is the same through every resistor;\nthe biggest one drops the most.')
    fig = {'kind': 'network', 'h': 170 if mode == 'series' else 200, 'mode': mode, 'rows': n['rows'],
           'volts': volts, 'i': n['i'], 'title': '%s network' % mode.capitalize()}
    return '\n'.join(lines), [fig]


def div_tab(t):
    vin, r1, r2, rl = t.num('vin'), t.num('r1'), t.num('r2'), t.num('rload')
    target = t.num('vout')
    series = ('E12', 'E24', 'E96')[t.seg('series')]
    lines, figs = [], []
    if target is not None and vin:
        d = elec.divider_for(vin, target, series=series)
        lines += ['Design for %s from %s (%s):' % (_si(target, 'V'), _si(vin, 'V'), series),
                  '  R1 = %s   R2 = %s  →  %s' % (_si(d['r1'], 'Ω'), _si(d['r2'], 'Ω'), _si(d['vout'], 'V', 4)), '']
        if r1 is None or r2 is None:
            r1, r2 = d['r1'], d['r2']
    if vin is None or r1 is None or r2 is None:
        return ('Enter Vin, R1 (top) and R2 (bottom); optional load.\nOr enter a target Vout to design one.\n\n'
                'Vout = Vin · R2 / (R1 + R2)')
    d = elec.divider(vin, r1, r2, rl)
    lines += ['Vout (open)   %s   ratio %.4f' % (_si(d['vout'], 'V', 4), d['ratio']),
              'Source R      %s  (R1 ∥ R2)' % _si(d['rth'], 'Ω')]
    if rl:
        lines += ['Vout loaded   %s   (%.1f%% sag)' % (_si(d['v_loaded'], 'V', 4), d['sag_pct']),
                  'Load current  %s' % _si(d['i_load'], 'A')]
    lines += ['Divider I     %s' % _si(d['i'], 'A'),
              'P in R1, R2   %s, %s' % (_si(d['p1'], 'W'), _si(d['p2'], 'W')), '',
              'Keep the load ≥ 10 × the source R for < ~10% sag.']
    lo, hi = d['rth'] / 30.0, d['rth'] * 1000
    pts = []
    for k in range(61):
        x = lo * (hi / lo) ** (k / 60.0)
        pts.append((x, elec.divider(vin, r1, r2, x)['v_loaded']))
    fig = {'kind': 'xy', 'h': 210, 'logx': True, 'title': 'Output vs load resistance',
           'series': [{'pts': pts, 'color': theme.CYAN}], 'xlabel': 'load (Ω)', 'xunit': 'Ω', 'ylabel': 'Vout',
           'y0': 0, 'hlines': [(d['vout'], 'open %s' % _si(d['vout'], 'V'), theme.AMBER)],
           'vlines': [(d['rth'] * 10, '10 × source', theme.MUTED)]}
    if rl:
        fig['points'] = [(rl, d['v_loaded'], '%s' % _si(d['v_loaded'], 'V'))]
    figs.append(fig)
    return '\n'.join(lines), figs


TOLS = [5, 10, 2, 1, 0.5]
BAND_NAMES4 = ['digit', 'digit', '× mult', 'tol']
BAND_NAMES5 = ['digit', 'digit', 'digit', '× mult', 'tol']


def colour_tab(t):
    ohms = t.num('ohms')
    if ohms is None:
        return 'Enter a resistance (e.g. 4k7, 220, 1M).'
    nb = (4, 5)[t.seg('bands')]
    tol = TOLS[t.seg('tol')]
    c = elec.colour_bands(ohms, nb, tol)
    lines = ['Bands   %s' % '  '.join(c['bands']),
             'Reads   %s ±%g%%' % (_si(c['value'], 'Ω', 4 if nb == 5 else 3), tol),
             '        %s … %s' % (_si(c['value'] * (1 - tol / 100.0), 'Ω'), _si(c['value'] * (1 + tol / 100.0), 'Ω')),
             '']
    for ser in ('E12', 'E24', 'E96'):
        b, n, a = elec.standard_values(ohms, ser)
        tag = '  ✓ std' if abs(n - ohms) / ohms < 1e-6 else ''
        lines.append('%-4s nearest %-9s (%s / %s)%s' % (ser, _si(n, 'Ω'), _si(b, 'Ω'), _si(a, 'Ω'), tag))
    lines += ['', 'Digits: black 0 brown 1 red 2 orange 3 yellow 4', '        green 5 blue 6 violet 7 grey 8 white 9',
              'Multiplier gold ×0.1, silver ×0.01.',
              'Read from the band nearest an end; tolerance band is', 'spaced apart (gold 5%, silver 10%, brown 1%).']
    fig = {'kind': 'resistor', 'h': 150, 'bands': c['bands'], 'title': '%d-band colour code' % nb,
           'value': '%s ±%g%%' % (_si(c['value'], 'Ω', 4 if nb == 5 else 3), tol),
           'names': BAND_NAMES4 if nb == 4 else BAND_NAMES5}
    return '\n'.join(lines), [fig]


def rc_tab(t):
    kind = ('rc', 'rl')[t.seg('kind')]
    t.labels['x'].text = 'C (µF)' if kind == 'rc' else 'L (mH)'
    r = t.num('r')
    x = t.num('x', 1e-6 if kind == 'rc' else 1e-3)
    volts, f = t.num('v'), t.num('f')
    if r is None or x is None:
        return 'Enter R and %s. Suffixes work: 10k, 100n, 22u.' % ('C' if kind == 'rc' else 'L')
    d = elec.rc(r, x, volts) if kind == 'rc' else elec.rl(r, x, volts)
    lines = ['τ (tau)     %s   (%s)' % (_si(d['tau'], 's'), 'R·C' if kind == 'rc' else 'L/R'),
             'Cutoff fc   %s   (1 / 2πτ)' % _si(d['fc'], 'Hz'),
             '63%% at %s   95%% at %s   99%% at %s' % (_si(d['t63'], 's'), _si(d['t95'], 's'), _si(d['t99'], 's'))]
    if volts is not None:
        if kind == 'rc':
            lines += ['Inrush I    %s   (V/R at t=0)' % _si(d['i0'], 'A'),
                      'Charge      %s   Energy %s' % (_si(d['q'], 'C'), _si(d['energy'], 'J'))]
        else:
            lines += ['Final I     %s   Energy %s' % (_si(d['i_final'], 'A'), _si(d['energy'], 'J'))]
    if f:
        lp = elec.first_order(f, d['fc'], 'low')
        hp = elec.first_order(f, d['fc'], 'high')
        lines.append('At %s:  low-pass %.1f dB %.0f°, high-pass %.1f dB %.0f°' % (_si(f, 'Hz'), lp[0], lp[1],
                                                                              hp[0], hp[1]))
    tau = d['tau']
    top = volts if volts is not None else 1.0
    ys = 'V across C' if kind == 'rc' else 'current'
    if kind == 'rl':
        top = (volts / r) if volts is not None else 1.0
    pts_c = [(5 * tau * k / 60.0, top * elec.step(5 * tau * k / 60.0, tau)) for k in range(61)]
    pts_d = [(xx, top - yy) for xx, yy in pts_c]
    unit = ('V' if kind == 'rc' else 'A') if volts is not None else ''
    step_fig = {'kind': 'xy', 'h': 200, 'title': 'Step response', 'xunit': 's', 'yunit': unit,
                'series': [{'pts': pts_c, 'color': theme.CYAN, 'label': 'charge'},
                           {'pts': pts_d, 'color': theme.AMBER, 'label': 'discharge', 'dash': [5, 3]}],
                'xlabel': 'time', 'ylabel': ys, 'y0': 0,
                'vlines': [(tau, 'τ', theme.MUTED), (3 * tau, '3τ', theme.MUTED)],
                'points': [(tau, top * 0.632, '63%')]}
    fc = d['fc']
    fs = [fc / 100.0 * (1e4) ** (k / 80.0) for k in range(81)]
    bode = {'kind': 'xy', 'h': 200, 'logx': True, 'title': 'Frequency response', 'xunit': 'Hz',
            'series': [{'pts': [(ff, elec.first_order(ff, fc, 'low')[0]) for ff in fs], 'color': theme.CYAN,
                        'label': 'low-pass'},
                       {'pts': [(ff, elec.first_order(ff, fc, 'high')[0]) for ff in fs], 'color': theme.AMBER,
                        'label': 'high-pass'}],
            'xlabel': 'frequency', 'ylabel': 'dB', 'ylim': (-40, 3),
            'hlines': [(-3, '-3 dB', theme.RED)], 'vlines': [(fc, 'fc %s' % _si(fc, 'Hz'), theme.TEXT)]}
    if f:
        bode['vlines'].append((f, 'f', theme.GREEN))
    return '\n'.join(lines), [step_fig, bode]


def ac_tab(t):
    volts, amps, pf, f = t.num('v'), t.num('i'), t.num('pf'), t.num('f')
    phases = (1, 3)[t.seg('phase')]
    leading = t.seg('lead') == 1
    if volts is None or amps is None:
        return ('Enter RMS volts and amps (line-to-line for 3-phase),\npower factor (default 1) and frequency.')
    pf = 1.0 if pf is None else (pf / 100.0 if pf > 1 else pf)
    d = elec.ac_power(volts, amps, pf, phases, leading, f or 60.0)
    lines = ['Apparent S   %s' % _si(d['s'], 'VA'),
             'Real     P   %s' % _si(d['p'], 'W'),
             'Reactive Q   %s  (%s)' % (_si(d['q'], 'var'), 'leading' if leading else 'lagging'),
             'Angle    φ   %.1f°   PF %.3f' % (d['phi'], pf),
             'Peak V %s   p-p %s   peak I %s' % (_si(d['v_peak'], 'V'), _si(d['v_pp'], 'V'), _si(d['i_peak'], 'A'))]
    if phases == 3:
        lines.append('Phase V      %s  (line ÷ √3, wye)' % _si(volts / math.sqrt(3), 'V'))
    if 'c_corr' in d:
        lines += ['', 'Correct to PF %.2f:' % d['target_pf'],
                  '  capacitor bank %s (%s%s)' % (_si(d['qc'], 'var'), _si(d['c_corr'], 'F'),
                                                 ' per phase, delta' if phases == 3 else ''),
                  '  line current %s → %s' % (_si(amps, 'A'), _si(d['amps_after'], 'A'))]
    phi = d['phi']
    if phases == 1:
        vecs = [(1.0, 0, theme.AMBER, 'V'), (0.72, -phi, theme.CYAN, 'I')]
    else:
        vecs = [(1.0, 0, theme.AMBER, 'Va'), (1.0, -120, theme.GREEN, 'Vb'), (1.0, 120, '#c77dff', 'Vc'),
                (0.72, -phi, theme.CYAN, 'Ia')]
    ph = {'kind': 'phasor', 'h': 200, 'animate': True, 'vectors': vecs, 'waves': True,
          'title': 'Phasors (I %s V by %.0f°)' % ('leads' if leading else 'lags', abs(phi))}
    tri = {'kind': 'triangle', 'h': 140, 'p': d['p'], 'q': d['q'], 's': d['s'], 'title': 'Power triangle'}
    return '\n'.join(lines), [ph, tri]


def rlc_tab(t):
    r, l, c = t.num('r'), t.num('l', 1e-3), t.num('c', 1e-6)
    volts, f = t.num('v'), t.num('f')
    mode = ('series', 'parallel')[t.seg('mode')]
    if not any((r, l, c)):
        return 'Enter any of R, L (mH), C (µF), plus volts and frequency.'
    volts = volts or 1.0
    f0 = 1 / (2 * math.pi * math.sqrt(l * c)) if (l and c) else None
    f = f or f0 or 60.0
    d = elec.rlc(r, l, c, f, volts, mode)
    lines = ['At %s (%s):' % (_si(f, 'Hz'), mode),
             '  XL %s   XC %s' % (_si(d['xl'], 'Ω'), _si(d['xc'], 'Ω')),
             '  |Z| %s at %+.1f°  (%s)' % (_si(d['z'], 'Ω'), d['phase'],
                                         'inductive' if d['phase'] > 0.5 else ('capacitive' if d['phase'] < -0.5 else 'resistive')),
             '  I %s' % _si(d['i'], 'A')]
    if mode == 'series':
        lines.append('  VR %s  VL %s  VC %s' % (_si(d['vr'], 'V'), _si(d['vl'], 'V'), _si(d['vc'], 'V')))
    else:
        lines.append('  IR %s  IL %s  IC %s' % (_si(d['ir'], 'A'), _si(d['il'], 'A'), _si(d['ic'], 'A')))
    if f0:
        lines.append('Resonance f0 %s' % _si(f0, 'Hz'))
    if 'q' in d:
        lines.append('Q %.2f   bandwidth %s' % (d['q'], _si(d['bw'], 'Hz')))
    if mode == 'series' and 'q' in d and d['q'] > 1:
        lines.append('At resonance VL and VC are Q × V: %s each!' % _si(volts * d['q'], 'V'))
    if mode == 'series':
        parts = [(d['vr'], 0, theme.GREEN, 'VR'), (d['vl'], 90, theme.CYAN, 'VL'),
                 (d['vc'], -90, '#c77dff', 'VC'), (volts, d['phase'], theme.AMBER, 'V')]
    else:
        parts = [(d['ir'], 0, theme.GREEN, 'IR'), (d['il'], -90, theme.CYAN, 'IL'),
                 (d['ic'], 90, '#c77dff', 'IC'), (d['i'], -d['phase'], theme.AMBER, 'I')]
    top = max(p[0] for p in parts) or 1.0
    vecs = [(m / top, a, col, lab) for m, a, col, lab in parts if m > 0]
    ph = {'kind': 'phasor', 'h': 200, 'animate': True, 'vectors': vecs, 'waves': True,
          'title': 'Phasors (%s reference)' % ('current' if mode == 'series' else 'voltage')}
    centre = f0 or f
    fs = [centre / 30.0 * 900 ** (k / 120.0) for k in range(121)]
    if mode == 'series':
        pts = [(ff, elec.rlc(r, l, c, ff, volts, mode)['i']) for ff in fs]
        sweep = {'kind': 'xy', 'h': 200, 'logx': True, 'title': 'Current vs frequency', 'xunit': 'Hz',
                 'yunit': 'A', 'series': [{'pts': pts, 'color': theme.CYAN}], 'xlabel': 'frequency', 'y0': 0}
    else:
        pts = [(ff, min(elec.rlc(r, l, c, ff, volts, mode)['z'], 1e12)) for ff in fs]
        sweep = {'kind': 'xy', 'h': 200, 'logx': True, 'title': '|Z| vs frequency', 'xunit': 'Hz',
                 'yunit': 'Ω', 'series': [{'pts': pts, 'color': theme.CYAN}], 'xlabel': 'frequency', 'y0': 0}
    sweep['vlines'] = [(f, 'f', theme.GREEN)] + ([(f0, 'f0 %s' % _si(f0, 'Hz'), theme.AMBER)] if f0 else [])
    return '\n'.join(lines), [ph, sweep]


CHEM = [('Lead-acid / AGM', 50, 1.25), ('LiFePO4', 90, 1.05), ('Li-ion', 80, 1.05)]


def batt_tab(t):
    ah, volts = t.num('ah'), t.num('volts')
    amps, watts = t.num('amps'), t.num('watts')
    name, dod_def, k_def = CHEM[t.seg('chem')]
    dod = t.num('dod')
    k = t.num('peukert')
    eff = t.num('eff')
    dod = dod_def if dod is None else dod
    k = k_def if k is None else k
    eff = 100.0 if eff is None else eff
    if ah is None or volts is None or (amps is None and watts is None):
        return ('Enter capacity (Ah), battery volts and the load in A or W.\nBlank DoD/Peukert use %s '
                'defaults (%d%%, %.2f).' % (name, dod_def, k_def))
    d = elec.battery(ah, volts, amps, None if amps is not None else watts, dod / 100.0, k, eff / 100.0)
    h = d['hours']
    lines = ['Runtime   %d h %02d min   (%s, %g%% DoD, k %.2f)' % (int(h), int(round((h % 1) * 60)) % 60, name, dod, k),
             'Ideal     %.2f h without Peukert' % d['ideal_hours'],
             'Load      %s = %s   (%.2f C)' % (_si(d['amps'], 'A'), _si(d['watts'], 'W'), d['c_rate']),
             'Usable    %s   of %s stored' % (_si(d['wh'], 'Wh'), _si(ah * volts, 'Wh'))]
    if eff < 100 and amps is None:
        lines.append('Inverter  %g%% efficient: draws %s from the battery' % (eff, _si(d['amps'], 'A')))
    lines += ['', 'Peukert: heavier loads get less than the label Ah.',
              'Lead-acid ~1.1–1.3, lithium ~1.02–1.1.']
    imax = max(d['amps'] * 3, ah / 5.0)
    xs = [imax * (k2 + 1) / 60.0 for k2 in range(60)]
    peuk = [(x, elec.runtime_at(ah, x, dod / 100.0, k)) for x in xs]
    ideal = [(x, ah * dod / 100.0 / x) for x in xs]
    cap = min(max(ideal[-1][1] * 6, h * 3), peuk[0][1])
    fig = {'kind': 'xy', 'h': 210, 'title': 'Runtime vs load', 'xunit': 'A', 'ylabel': 'hours',
           'series': [{'pts': peuk, 'color': theme.CYAN, 'label': 'Peukert'},
                      {'pts': ideal, 'color': theme.MUTED, 'label': 'ideal', 'dash': [4, 3]}],
           'xlabel': 'load current', 'ylim': (0, cap),
           'points': [(d['amps'], h, '%.1f h at %s' % (h, _si(d['amps'], 'A')))]}
    return '\n'.join(lines), [fig]


def led_tab(t):
    vs, vf, ma = t.num('vs'), t.num('vf'), t.num('ma')
    n = int(t.num('n') or 1)
    strings = int(t.num('strings') or 1)
    series = ('E12', 'E24')[t.seg('series')]
    if vs is None or vf is None or ma is None:
        return 'Enter supply V, LED forward V and current (mA).\nRed ~2.0 V, white/blue ~3.0–3.3 V.'
    d = elec.led(vs, vf, ma, n, strings, series)
    lines = ['Resistor   %s exact → use %s (%s, next up)' % (_si(d['r'], 'Ω'), _si(d['r_pick'], 'Ω'), series),
             'Current    %s per string' % _si(d['i'], 'A'),
             'Resistor P %s → use a %s W part' % (_si(d['p_r'], 'W'), ('%g' % d['rating']) if d['rating'] else '>10'),
             'LED power  %s per string, %d%% efficient' % (_si(d['p_led'], 'W'), round(d['eff'] * 100)),
             'Total      %s for %d string%s' % (_si(d['i_total'], 'A'), strings, '' if strings == 1 else 's')]
    if vs < 15 and vs > 11:
        lines.append('\nCar supply runs 12.0–14.7 V: check the current at 14.7 V below.')
    lo, hi = max(n * vf, vs * 0.75), vs * 1.25
    pts = [(lo + (hi - lo) * k / 50.0, 1000 * max(0.0, lo + (hi - lo) * k / 50.0 - n * vf) / d['r_pick'])
           for k in range(51)]
    fig = {'kind': 'xy', 'h': 200, 'title': 'LED current vs supply (%s)' % _si(d['r_pick'], 'Ω'),
           'series': [{'pts': pts, 'color': theme.CYAN}], 'xlabel': 'supply (V)', 'ylabel': 'mA', 'y0': 0,
           'hlines': [(ma, 'target %g mA' % ma, theme.AMBER)],
           'points': [(vs, d['i'] * 1000, '%.1f mA' % (d['i'] * 1000))]}
    if 11 < vs < 15:
        fig['vlines'] = [(14.7, '14.7 V charging', theme.RED)]
    return '\n'.join(lines), [fig]


TABS = [
    ('wire', 'Wire', [('watts', 'Power (W)', 'or current'), ('amps', 'Current (A)', 'or power'),
                      ('volts', 'System volts', '12'), ('feet', 'Length one way (ft)', '10'),
                      ('drop', 'Allowed drop (%)', '3'), ('derate', 'Ampacity derate (%)', '100')],
     [('material', ['Copper', 'Aluminum']), ('table', ['Chassis / auto', 'NEC 310.16 75°C'])], wire_tab),
    ('ohm', "Ohm's law", [('v', 'Voltage V', ''), ('i', 'Current I (A)', ''),
                           ('r', 'Resistance R (Ω)', ''), ('p', 'Power P (W)', '')], [], ohm_tab),
    ('meter', 'Clamp meter', [('clamp', 'Clamp reading (A)', ''), ('loops', 'Loops through jaws', '1'),
                              ('vbat', 'Volts at battery', '14.2'), ('vload', 'Volts at motor', '13.5'),
                              ('feet', 'Length one way (ft)', '10'), ('inrush', 'Inrush / MAX (A)', 'optional')],
     [('material', ['Copper', 'Aluminum'])], meter_tab),
    ('res', 'Resistors', [('vals', 'Values (Ω), comma list', '100, 220, 4k7', 'text'),
                          ('v', 'Supply V (optional)', '12', 'si')],
     [('mode', ['Series', 'Parallel'])], res_tab),
    ('div', 'Divider', [('vin', 'Vin (V)', '12', 'si'), ('vout', 'Target Vout (design)', 'optional', 'si'),
                        ('r1', 'R1 top (Ω)', '10k', 'si'), ('r2', 'R2 bottom (Ω)', '4k7', 'si'),
                        ('rload', 'Load (Ω, optional)', '100k', 'si')],
     [('series', ['E12', 'E24', 'E96'])], div_tab),
    ('colour', 'Colour code', [('ohms', 'Resistance (Ω)', '4k7', 'si')],
     [('bands', ['4 band', '5 band']), ('tol', ['5%', '10%', '2%', '1%', '0.5%'])], colour_tab),
    ('rc', 'RC · RL', [('r', 'R (Ω)', '10k', 'si'), ('x', 'C (µF)', '100', 'si'),
                       ('v', 'Supply V (optional)', '5', 'si'), ('f', 'Signal f (Hz, optional)', '', 'si')],
     [('kind', ['RC', 'RL'])], rc_tab),
    ('ac', 'AC power', [('v', 'Volts RMS', '120', 'si'), ('i', 'Amps RMS', '10', 'si'),
                        ('pf', 'Power factor', '0.8', 'si'), ('f', 'Frequency (Hz)', '60', 'si')],
     [('phase', ['Single phase', 'Three phase']), ('lead', ['Lagging (motors)', 'Leading (capacitive)'])], ac_tab),
    ('rlc', 'RLC', [('r', 'R (Ω)', '10', 'si'), ('l', 'L (mH)', '10', 'si'), ('c', 'C (µF)', '10', 'si'),
                    ('v', 'Volts', '10', 'si'), ('f', 'Frequency (Hz)', 'blank = f0', 'si')],
     [('mode', ['Series', 'Parallel'])], rlc_tab),
    ('batt', 'Battery', [('ah', 'Capacity (Ah)', '100', 'si'), ('volts', 'Battery V', '12', 'si'),
                         ('amps', 'Load (A)', 'or watts', 'si'), ('watts', 'Load (W)', 'or amps', 'si'),
                         ('dod', 'Usable DoD (%)', 'auto', 'si'), ('peukert', 'Peukert k', 'auto', 'si'),
                         ('eff', 'Inverter eff. (%)', '100', 'si')],
     [('chem', [c[0] for c in CHEM])], batt_tab),
    ('led', 'LED', [('vs', 'Supply V', '12', 'si'), ('vf', 'LED Vf (V)', '2.0', 'si'),
                    ('ma', 'Current (mA)', '20', 'si'), ('n', 'LEDs in series', '1', 'si'),
                    ('strings', 'Strings', '1', 'si')],
     [('series', ['E12', 'E24'])], led_tab),
]

DEFAULTS = {
    'wire': {'volts': '12', 'feet': '10', 'drop': '3', 'derate': '100', 'amps': '15'},
    'ohm': {'v': '12', 'i': '15'},
    'meter': {'clamp': '15', 'loops': '1', 'vbat': '14.2', 'vload': '13.5', 'feet': '10', 'inrush': '38'},
    'res': {'vals': '100, 220, 470', 'v': '12'},
    'div': {'vin': '12', 'r1': '10k', 'r2': '4k7', 'rload': '100k'},
    'colour': {'ohms': '4k7'},
    'rc': {'r': '10k', 'x': '100', 'v': '5'},
    'ac': {'v': '120', 'i': '10', 'pf': '0.8', 'f': '60'},
    'rlc': {'r': '10', 'l': '10', 'c': '10', 'v': '10'},
    'batt': {'ah': '100', 'volts': '12', 'watts': '120', 'eff': '90'},
    'led': {'vs': '12', 'vf': '2.0', 'ma': '20', 'n': '3', 'strings': '1'},
}


@log.instrument
class ElectricView(ui.View):
    def __init__(self):
        super().__init__()
        self.background_color = theme.BG
        self.state = storage.load(APP, 'state.json') or {}
        for k, v in DEFAULTS.items():
            if not any((self.state.get(k) or {}).get(f) for f in v):
                self.state.setdefault(k, {}).update(v)
        self.tabs = [FormTab(key, fields, segs, fn, self.state) for key, _, fields, segs, fn in TABS]
        self.bar = ui.ScrollView()
        self.bar.shows_horizontal_scroll_indicator = False
        self.bar.background_color = theme.BG
        self.tab_btns = []
        for i, (key, title, _, _, _) in enumerate(TABS):
            b = ui.Button(title=title)
            b.font = (theme.BOLD, 13)
            b.corner_radius = 14
            b.action = self.on_tab
            b.name = str(i)
            self.tab_btns.append(b)
            self.bar.add_subview(b)
        self.add_subview(self.bar)
        for t in self.tabs:
            self.add_subview(t)
        self.right_button_items = [ui.ButtonItem(title='Presets', action=self.on_presets),
                                   ui.ButtonItem(title='Copy', action=self.on_copy),
                                   ui.ButtonItem(title='⌨︎↓', action=self.on_hide_kb)]
        self.current = min(self.state.get('tab', 0), len(self.tabs) - 1)
        self.show_tab(self.current)

    def layout(self):
        p = 8
        x = p
        for b in self.tab_btns:
            w = len(b.title) * 7.6 + 24
            b.frame = (x, 6, w, 28)
            x += w + 6
        self.bar.frame = (0, 0, self.width, 40)
        self.bar.content_size = (x + p, 40)
        for t in self.tabs:
            t.frame = (0, 42, self.width, self.height - 42)

    def on_tab(self, sender):
        self.show_tab(int(sender.name))

    def show_tab(self, i):
        self.current = i
        for j, t in enumerate(self.tabs):
            t.hidden = j != i
            t.set_active(j == i)
            if j != i:
                t.end_editing()
        for j, b in enumerate(self.tab_btns):
            on = j == i
            b.background_color = theme.AMBER if on else theme.PANEL
            b.tint_color = theme.BG if on else theme.TEXT
        if self.state.get('tab') != i:
            self.state['tab'] = i
            storage.save(APP, 'state.json', self.state)

    def on_hide_kb(self, sender):
        for t in self.tabs:
            t.end_editing()

    def on_copy(self, sender):
        clipboard.set(self.tabs[self.current].out.text)
        console.hud_alert('Copied')

    @log.bg
    def on_presets(self, sender):
        names = [n for n, _ in PRESETS]
        choice = dialogs.list_dialog('Wire presets', names)
        if choice is None:
            return
        vals = dict(PRESETS[names.index(choice)][1])
        vals.setdefault('table', 0)
        self._apply_preset(vals)

    @on_main_thread
    def _apply_preset(self, vals):
        self.show_tab(0)
        self.tabs[0].apply(vals)

    def stop(self):
        for t in self.tabs:
            t.set_active(False)


def make_view():
    return ElectricView()
