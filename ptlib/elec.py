"""Electrical math: wire sizing (voltage drop + ampacity), fuses, Ohm's law.

Pure Python, no UI, so it can be tested off-device.

Wire sizing, the usual way:
1. Current: I = P / V (or measured).
2. Voltage-drop size: CM = K * I * (2L) / Vdrop. 2L because current goes out
   and back. K is the resistivity of the conductor in ohm-circular-mil per
   foot: ~10.8 copper, ~17.0 aluminium (near room temperature; hot wire is
   worse, ~12.9 Cu at 75 C).
3. Ampacity size: from a table (no formula). The wire must carry the fuse
   rating, since the fuse is what protects the wire.
4. Use whichever is thicker. At 12 V, voltage drop nearly always decides.

AWG: d(mils) = 5 * 92 ** ((36 - n) / 39), CM = d**2. n = 0, -1, -2, -3 are
1/0, 2/0, 3/0, 4/0. Anchors: 10 AWG ~ 1 mOhm/ft copper; resistance doubles
every 3 gauges.
"""
import math

K = {'copper': 10.8, 'aluminum': 17.0}

# Sizes people can actually buy, thin -> thick.
SIZES = [22, 20, 18, 16, 14, 12, 10, 8, 6, 4, 3, 2, 1, 0, -1, -2, -3]

# Single conductor in free air (chassis wiring). Optimistic for harness bundles
# and hot engine bays: apply a derate.
CHASSIS_CU = {22: 7, 20: 11, 18: 16, 16: 22, 14: 32, 12: 41, 10: 55, 8: 73, 6: 101,
              4: 135, 3: 158, 2: 181, 1: 211, 0: 245, -1: 283, -2: 328, -3: 380}

# NEC Table 310.16, 75 C column, with the 240.4(D) small-conductor limits
# (14 Cu 15 A, 12 Cu 20 A, 10 Cu 30 A; 12 Al 15 A, 10 Al 25 A). 18/16 AWG
# aren't building branch-circuit sizes, so they're absent.
NEC75_CU = {14: 15, 12: 20, 10: 30, 8: 50, 6: 65, 4: 85, 3: 100, 2: 115, 1: 130,
            0: 150, -1: 175, -2: 200, -3: 230}
NEC75_AL = {12: 15, 10: 25, 8: 40, 6: 50, 4: 65, 3: 75, 2: 90, 1: 100,
            0: 120, -1: 135, -2: 155, -3: 180}

TABLES = {
    'chassis': ('Chassis (free air)', {'copper': CHASSIS_CU,
                                       # no common published Al chassis table: ~78% of Cu
                                       'aluminum': dict((n, int(a * 0.78)) for n, a in CHASSIS_CU.items())}),
    'nec': ('NEC 310.16 75°C', {'copper': NEC75_CU, 'aluminum': NEC75_AL}),
}

# Blade (ATO/mini) then MAXI / bolt-down sizes.
FUSES = [1, 2, 3, 4, 5, 7.5, 10, 15, 20, 25, 30, 35, 40, 50, 60, 70, 80, 100, 125,
         150, 175, 200, 225, 250, 300, 350, 400]


def label(n):
    return '%d/0' % (1 - n) if n <= 0 else str(n)


def diameter_mils(n):
    return 5.0 * 92 ** ((36 - n) / 39.0)


def cmils(n):
    return diameter_mils(n) ** 2


def awg_from_cm(cm):
    """Fractional AWG for a circular-mil area (36 - 39*log92(d/5))."""
    return 36 - 39 * math.log(math.sqrt(cm) / 5.0, 92)


def ohms_per_ft(n, material='copper'):
    return K[material] / cmils(n)


def drop(current, one_way_ft, n, material='copper'):
    """Volts lost in the round trip (2L) of gauge n."""
    return current * ohms_per_ft(n, material) * 2 * one_way_ft


def required_cm(current, one_way_ft, vdrop, material='copper'):
    return K[material] * current * 2 * one_way_ft / vdrop


def size_for_cm(cm):
    """Thinnest buyable size with at least cm circular mils (None: thicker than 4/0)."""
    for n in SIZES:
        if cmils(n) >= cm:
            return n
    return None


def ampacity(n, table='chassis', material='copper', derate=1.0):
    a = TABLES[table][1][material].get(n)
    return None if a is None else a * derate


def size_for_amps(amps, table='chassis', material='copper', derate=1.0):
    for n in SIZES:
        a = ampacity(n, table, material, derate)
        if a is not None and a >= amps:
            return n
    return None


def fuse_for(current, factor=1.25):
    need = current * factor
    for f in FUSES:
        if f >= need - 1e-9:
            return f
    return None


def thicker(a, b):
    """Thicker of two gauges (smaller AWG number); None means 'beyond the table'."""
    if a is None or b is None:
        return None
    return min(a, b)


def size_wire(volts, one_way_ft, drop_pct, current=None, watts=None, material='copper',
              table='chassis', derate=1.0, fuse_factor=1.25):
    """Everything needed to pick a wire. Pass current or watts."""
    if current is None:
        if not watts or not volts:
            raise ValueError('need current, or watts and volts')
        current = watts / float(volts)
    if current <= 0 or volts <= 0 or one_way_ft <= 0 or drop_pct <= 0:
        raise ValueError('current, volts, length and drop % must be positive')
    vdrop = volts * drop_pct / 100.0
    cm = required_cm(current, one_way_ft, vdrop, material)
    by_drop = size_for_cm(cm)
    fuse = fuse_for(current, fuse_factor)
    by_amps = size_for_amps(fuse if fuse else current, table, material, derate)
    pick = thicker(by_drop, by_amps)
    if by_drop is None or by_amps is None:
        decides = 'beyond 4/0: split the run or raise the voltage'
    elif by_drop == by_amps:
        decides = 'both limits agree'
    elif pick == by_drop:
        decides = 'voltage drop decides'
    else:
        decides = 'ampacity decides'
    return {'current': current, 'watts': current * volts, 'volts': volts, 'one_way_ft': one_way_ft,
            'drop_pct': drop_pct, 'vdrop_max': vdrop, 'cm_needed': cm, 'awg_exact': awg_from_cm(cm),
            'by_drop': by_drop, 'fuse': fuse, 'by_amps': by_amps, 'pick': pick, 'decides': decides,
            'material': material, 'table': table, 'derate': derate}


def gauge_rows(r, span=3):
    """Comparison rows around the pick: a few thinner and a few thicker sizes."""
    ref = r['pick'] if r['pick'] is not None else SIZES[-1]
    i = SIZES.index(ref)
    out = []
    for n in SIZES[max(0, i - span):i + span]:
        v = drop(r['current'], r['one_way_ft'], n, r['material'])
        amp = ampacity(n, r['table'], r['material'], r['derate'])
        out.append({'awg': n, 'cm': cmils(n), 'mohm_ft': 1000 * ohms_per_ft(n, r['material']),
                    'vdrop': v, 'pct': 100 * v / r['volts'], 'v_load': r['volts'] - v,
                    'loss_w': v * r['current'], 'amp': amp,
                    'amp_ok': amp is not None and r['fuse'] is not None and amp >= r['fuse'],
                    'drop_ok': v <= r['vdrop_max'] + 1e-9, 'pick': n == r['pick']})
    return out


def ohms_law(v=None, i=None, r=None, p=None):
    """Give exactly two of V, I, R, P; returns all four."""
    given = dict((k, x) for k, x in (('v', v), ('i', i), ('r', r), ('p', p)) if x is not None)
    if len(given) != 2:
        raise ValueError('enter exactly two of V, I, R, P')
    if any(x < 0 for x in given.values()):
        raise ValueError('values must be positive')
    k = ''.join(sorted(given))
    if k == 'iv':
        v, i = given['v'], given['i']
        r, p = (v / i if i else float('inf')), v * i
    elif k == 'rv':
        v, r = given['v'], given['r']
        i = v / r
        p = v * i
    elif k == 'pv':
        v, p = given['v'], given['p']
        i = p / v
        r = v / i if i else float('inf')
    elif k == 'ir':
        i, r = given['i'], given['r']
        v = i * r
        p = v * i
    elif k == 'ip':
        i, p = given['i'], given['p']
        v = p / i
        r = v / i
    else:  # 'pr'
        p, r = given['p'], given['r']
        i = math.sqrt(p / r)
        v = i * r
    return {'v': v, 'i': i, 'r': r, 'p': p}


def meter(clamp_amps, loops=1, v_battery=None, v_load=None, one_way_ft=None, inrush_amps=None,
          material='copper'):
    """Turn clamp-meter and voltmeter readings into wiring facts."""
    if loops < 1:
        raise ValueError('loops must be 1 or more')
    i = clamp_amps / float(loops)
    out = {'current': i, 'loops': loops}
    if inrush_amps is not None:
        out['inrush'] = inrush_amps / float(loops)
        out['inrush_ratio'] = out['inrush'] / i if i else None
    if v_battery is not None and v_load is not None:
        d = v_battery - v_load
        out['vdrop'] = d
        out['pct'] = 100 * d / v_battery if v_battery else None
        out['load_watts'] = v_load * i
        out['loss_w'] = d * i
        if i > 0 and d > 0:
            rt = d / i
            out['r_circuit'] = rt
            if one_way_ft:
                per_ft = rt / (2 * one_way_ft)
                out['mohm_ft'] = per_ft * 1000
                out['awg_equiv'] = awg_from_cm(K[material] / per_ft)
    return out


# ================================================================ general circuits
# Values are SI (ohms, farads, henries, volts, amps, hertz) unless noted.
_SI = {'p': 1e-12, 'n': 1e-9, 'u': 1e-6, 'µ': 1e-6, 'μ': 1e-6, 'm': 1e-3, '': 1.0,
       'k': 1e3, 'K': 1e3, 'M': 1e6, 'G': 1e9, 'R': 1.0}
_UNITS = ('ohms', 'ohm', 'Ω', 'F', 'H', 'V', 'A', 'W', 'Hz', 'hz', 's', 'Ah', 'ah')


def parse_si(s, default_mult=1.0):
    """'4.7k', '4k7', '100n', '22u', '2.2M', '470R', '1e-6', '10 mH' -> float (None if blank).
    A bare number is multiplied by default_mult (e.g. 1e-6 for a field labelled µF)."""
    import re
    s = (s or '').strip().replace(',', '.').replace(' ', '')
    if not s:
        return None
    for u in _UNITS:
        if s.endswith(u) and len(s) > len(u):
            s = s[:-len(u)]
            break
    m = re.match(r'^([-+]?\d+)([pnuµμmkKMGR])(\d+)$', s)  # 4k7 style
    if m:
        return float('%s.%s' % (m.group(1), m.group(3))) * _SI[m.group(2)]
    m = re.match(r'^([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)([pnuµμmkKMGR]?)$', s)
    if not m:
        raise ValueError('"%s" is not a number' % s)
    x = float(m.group(1))
    return x * (_SI[m.group(2)] if m.group(2) else default_mult)


def fmt_si(x, unit='', digits=3):
    """Engineering notation: 4700 -> '4.70 k', 2.2e-6 -> '2.20 µ'."""
    if x is None:
        return '-'
    if x == 0:
        return '0 ' + unit
    if math.isinf(x):
        return '∞ ' + unit
    prefixes = [(1e9, 'G'), (1e6, 'M'), (1e3, 'k'), (1, ''), (1e-3, 'm'), (1e-6, 'µ'), (1e-9, 'n'), (1e-12, 'p')]
    a = abs(x)
    for mult, p in prefixes:
        if a >= mult * 0.9995:
            break
    v = x / mult
    nd = max(0, digits - 1 - int(math.floor(math.log10(abs(v))))) if v else 0
    return ('%.*f %s%s' % (nd, v, p, unit)).strip()


E12 = [1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2]
E24 = [1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0, 3.3, 3.6, 3.9, 4.3, 4.7, 5.1,
       5.6, 6.2, 6.8, 7.5, 8.2, 9.1]
E96 = [round(10 ** (i / 96.0), 2) for i in range(96)]
# the published E96 table differs from the formula in a few places
for _i, _v in ((25, 1.82), (49, 3.24), (50, 3.32), (51, 3.40), (52, 3.48), (53, 3.57), (54, 3.65),
               (55, 3.74), (56, 3.83), (57, 3.92), (58, 4.02), (59, 4.12), (60, 4.22), (61, 4.32),
               (62, 4.42), (63, 4.53), (64, 4.64), (65, 4.75), (66, 4.87), (67, 4.99), (68, 5.11),
               (69, 5.23), (70, 5.36), (71, 5.49), (72, 5.62), (73, 5.76), (74, 5.90), (75, 6.04),
               (76, 6.19), (77, 6.34), (78, 6.49), (79, 6.65), (80, 6.81), (81, 6.98), (82, 7.15),
               (83, 7.32), (84, 7.50), (85, 7.68), (86, 7.87), (87, 8.06), (88, 8.25), (89, 8.45),
               (90, 8.66), (91, 8.87), (92, 9.09), (93, 9.31), (94, 9.53), (95, 9.76)):
    E96[_i] = _v
SERIES = {'E12': E12, 'E24': E24, 'E96': E96}


def standard_values(x, series='E24'):
    """(below, nearest, above) standard values around x."""
    if x <= 0:
        raise ValueError('value must be positive')
    vals = SERIES[series]
    dec = 10 ** math.floor(math.log10(x))
    cands = sorted(set(round(v * dec * k, 12) for k in (0.1, 1, 10) for v in vals))
    below = max([c for c in cands if c <= x * (1 + 1e-9)] or [cands[0]])
    above = min([c for c in cands if c >= x * (1 - 1e-9)] or [cands[-1]])
    nearest = min((below, above), key=lambda c: abs(math.log(c / x)))
    return below, nearest, above


COLOURS = ['black', 'brown', 'red', 'orange', 'yellow', 'green', 'blue', 'violet', 'grey', 'white']
TOLERANCE = {1: 'brown', 2: 'red', 0.5: 'green', 0.25: 'blue', 0.1: 'violet', 5: 'gold', 10: 'silver'}


def colour_bands(ohms, bands=4, tolerance=5):
    """Colour-code bands for a resistor. 4 band: 2 digits + multiplier + tolerance; 5 band: 3 digits."""
    if ohms <= 0:
        raise ValueError('resistance must be positive')
    digits = 2 if bands == 4 else 3
    exp = int(math.floor(math.log10(ohms))) - (digits - 1)
    sig = int(round(ohms / 10 ** exp))
    if sig >= 10 ** digits:
        sig //= 10
        exp += 1
    if exp < -2 or exp > 9:
        raise ValueError('out of colour-code range')
    ds = [int(c) for c in str(sig).zfill(digits)]
    mult = {-2: 'silver', -1: 'gold'}.get(exp) or COLOURS[exp]
    return {'bands': [COLOURS[d] for d in ds] + [mult, TOLERANCE.get(tolerance, 'gold')],
            'value': sig * 10 ** exp, 'digits': ds, 'exp': exp}


def combine(values, mode='series'):
    vals = [v for v in values if v is not None]
    if not vals:
        raise ValueError('enter at least one value')
    if any(v <= 0 for v in vals):
        raise ValueError('values must be positive')
    if mode == 'series':
        return sum(vals)
    return 1.0 / sum(1.0 / v for v in vals)


def network(values, mode='series', volts=None):
    """Per-resistor voltage, current and power for a series or parallel set across `volts`."""
    total = combine(values, mode)
    rows = []
    if volts is not None:
        i_total = volts / total
        for r in values:
            if mode == 'series':
                rows.append({'r': r, 'v': i_total * r, 'i': i_total, 'p': i_total ** 2 * r})
            else:
                rows.append({'r': r, 'v': volts, 'i': volts / r, 'p': volts ** 2 / r})
    else:
        i_total = None
        rows = [{'r': r} for r in values]
    return {'total': total, 'i': i_total, 'rows': rows, 'mode': mode,
            'p': None if volts is None else volts * i_total}


def parallel(a, b):
    if a is None:
        return b
    if b is None:
        return a
    return a * b / (a + b)


def divider(vin, r1, r2, rload=None):
    if r1 <= 0 or r2 <= 0:
        raise ValueError('R1 and R2 must be positive')
    vout = vin * r2 / (r1 + r2)
    r2e = parallel(r2, rload) if rload else r2
    vl = vin * r2e / (r1 + r2e)
    i = vin / (r1 + r2e)
    return {'vout': vout, 'v_loaded': vl, 'i': i, 'p1': i * i * r1, 'p2': vl * vl / r2,
            'i_load': (vl / rload) if rload else 0.0, 'rth': parallel(r1, r2), 'ratio': r2 / (r1 + r2),
            'sag_pct': 100 * (vout - vl) / vout if vout else 0.0}


def divider_for(vin, vout, r_total=10e3, series='E24'):
    """Pick standard R1/R2 for a target ratio."""
    if not 0 < vout < vin:
        raise ValueError('need 0 < Vout < Vin')
    best = None
    for r2 in (v * 10 ** d for d in range(1, 7) for v in SERIES[series]):
        r1_exact = r2 * (vin / vout - 1)
        r1 = standard_values(r1_exact, series)[1]
        err = abs(vin * r2 / (r1 + r2) - vout)
        score = (round(err, 6), abs(math.log((r1 + r2) / r_total)))
        if best is None or score < best[0]:
            best = (score, r1, r2)
    _, r1, r2 = best
    return {'r1': r1, 'r2': r2, 'vout': vin * r2 / (r1 + r2)}


def rc(r, c, volts=None):
    if r <= 0 or c <= 0:
        raise ValueError('R and C must be positive')
    tau = r * c
    out = {'tau': tau, 'fc': 1 / (2 * math.pi * tau), 't63': tau, 't95': 3 * tau, 't99': 5 * tau,
           'kind': 'rc'}
    if volts is not None:
        out.update(i0=volts / r, energy=0.5 * c * volts ** 2, q=c * volts)
    return out


def rl(r, l, volts=None):
    if r <= 0 or l <= 0:
        raise ValueError('R and L must be positive')
    tau = l / r
    out = {'tau': tau, 'fc': r / (2 * math.pi * l), 't63': tau, 't95': 3 * tau, 't99': 5 * tau,
           'kind': 'rl'}
    if volts is not None:
        i = volts / r
        out.update(i_final=i, energy=0.5 * l * i ** 2)
    return out


def step(t, tau):
    """Charging fraction 1 - e^(-t/tau)."""
    return 1 - math.exp(-t / tau)


def first_order(f, fc, kind='low'):
    """|H| (dB) and phase (deg) of a first-order low/high-pass at f."""
    x = f / fc
    if kind == 'low':
        mag, ph = 1 / math.sqrt(1 + x * x), -math.degrees(math.atan(x))
    else:
        mag, ph = x / math.sqrt(1 + x * x), 90 - math.degrees(math.atan(x))
    return 20 * math.log10(mag), ph


def rlc(r, l, c, f, volts=1.0, mode='series'):
    """Series or parallel RLC at frequency f (any of R/L/C may be None to leave it out)."""
    if f <= 0:
        raise ValueError('frequency must be positive')
    w = 2 * math.pi * f
    xl = w * l if l else 0.0
    xc = 1 / (w * c) if c else float('inf')
    out = {'w': w, 'xl': xl, 'xc': xc, 'mode': mode, 'f': f, 'volts': volts}
    if l and c:
        out['f0'] = 1 / (2 * math.pi * math.sqrt(l * c))
    if mode == 'series':
        rr = r or 0.0
        x = xl - (xc if c else 0.0)
        z = complex(rr, x)
        if abs(z) == 0:
            raise ValueError('zero impedance')
        i = volts / abs(z)
        out.update(z=abs(z), phase=math.degrees(math.atan2(z.imag, z.real)), i=i,
                   vr=i * rr, vl=i * xl, vc=i * xc if c else 0.0)
        if l and c and r:
            out['q'] = math.sqrt(l / c) / r
            out['bw'] = out['f0'] / out['q']
    else:
        y = complex(1 / r if r else 0.0, (1 / xc if c else 0.0) - (1 / xl if l else 0.0))
        if abs(y) == 0:
            raise ValueError('infinite impedance')
        z = 1 / y
        out.update(z=abs(z), phase=math.degrees(math.atan2(z.imag, z.real)), i=volts * abs(y),
                   ir=volts / r if r else 0.0, il=volts / xl if l else 0.0, ic=volts / xc if c else 0.0)
        if l and c and r:
            out['q'] = r * math.sqrt(c / l)
            out['bw'] = out['f0'] / out['q']
    return out


def ac_power(volts, amps, pf=1.0, phases=1, leading=False, f=60.0, target_pf=0.95):
    """Single or three phase (volts line-to-line) real/reactive/apparent power and PF correction."""
    if volts <= 0 or amps < 0:
        raise ValueError('volts must be positive')
    if not 0 < pf <= 1:
        raise ValueError('power factor must be in (0, 1]')
    s = volts * amps * (math.sqrt(3) if phases == 3 else 1.0)
    phi = math.acos(pf) * (-1 if leading else 1)
    p, q = s * pf, s * math.sin(phi)
    out = {'s': s, 'p': p, 'q': q, 'phi': math.degrees(phi), 'pf': pf, 'phases': phases,
           'v_peak': volts * math.sqrt(2), 'v_pp': 2 * volts * math.sqrt(2), 'i_peak': amps * math.sqrt(2),
           'f': f, 'leading': leading}
    if not leading and pf < target_pf and f > 0:
        qc = p * (math.tan(math.acos(pf)) - math.tan(math.acos(target_pf)))
        vph = volts  # capacitor bank across the supply (delta for 3-phase)
        c = qc / ((3 if phases == 3 else 1) * 2 * math.pi * f * vph ** 2)
        out.update(qc=qc, c_corr=c, target_pf=target_pf,
                   amps_after=p / (target_pf * volts * (math.sqrt(3) if phases == 3 else 1.0)))
    return out


def battery(ah, volts, load_a=None, load_w=None, dod=0.8, peukert=1.0, eff=1.0, rated_h=20.0):
    """Runtime with Peukert's law: t = H (C / (I H))^k, times usable depth of discharge."""
    if ah <= 0 or volts <= 0:
        raise ValueError('capacity and volts must be positive')
    if load_a is None:
        if not load_w:
            raise ValueError('enter the load in A or W')
        load_a = load_w / (volts * eff)
    if load_a <= 0:
        raise ValueError('load must be positive')
    t_ideal = ah * dod / load_a
    t = rated_h * (ah / (load_a * rated_h)) ** peukert * dod
    return {'hours': t, 'ideal_hours': t_ideal, 'amps': load_a, 'watts': load_a * volts,
            'wh': ah * volts * dod, 'eff_ah': t * load_a, 'c_rate': load_a / ah}


def runtime_at(ah, amps, dod=0.8, peukert=1.0, rated_h=20.0):
    return rated_h * (ah / (amps * rated_h)) ** peukert * dod


def led(vs, vf, ma, n=1, strings=1, series='E24'):
    """Series resistor for n LEDs per string."""
    i = ma / 1000.0
    vr = vs - n * vf
    if i <= 0:
        raise ValueError('current must be positive')
    if vr <= 0:
        raise ValueError('supply %.2f V is below %d × %.2f V' % (vs, n, vf))
    r = vr / i
    below, near, above = standard_values(r, series)
    r_pick = above  # never more current than asked
    i_act = vr / r_pick
    p = i_act ** 2 * r_pick
    rating = next((w for w in (0.125, 0.25, 0.5, 1, 2, 3, 5, 10) if w >= 2 * p), None)
    return {'r': r, 'r_pick': r_pick, 'r_near': near, 'i': i_act, 'p_r': p, 'rating': rating,
            'p_led': n * vf * i_act, 'eff': n * vf / vs, 'i_total': strings * i_act, 'vr': vr}
