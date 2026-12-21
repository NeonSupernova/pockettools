"""OmniTwin Lite: the digital-twin model and its analysis (no UI, no sensors).

A space is a floor-plan grid (width x depth metres, square cells). Each
observation is a short multi-sensor sample taken by someone standing on one
cell. Everything else is derived from observations, never stored as fact:

- per-cell values for each layer, with an evidence status:
    measured     at least one good sample on this cell (repeat visits agree)
    conflicted   repeat visits on this cell disagree beyond the layer's tolerance
    estimated    no sample here, interpolated from >= 2 measured neighbours
    unknown      nothing measured close enough
- candidate sources (magnetic anomaly, strongest Bluetooth region, loud
  region): bounded regions, never points, status 'hypothesized', or
  'corroborated' when a *different* modality points at the same place
  (e.g. a magnetic anomaly where a photo shows a monitor). Several readings
  from the same sensor never corroborate each other.
- insights (answers to the questions a user would ask), next-sample guidance,
  and scan-to-scan comparison that separates change from noise and from
  missing coverage.

Layers: 'mag' (|B| in uT, orientation-invariant), 'snd' (relative dBFS, not
calibrated SPL), 'lux' (EV100 from camera exposure), 'ble:<uid>' (RSSI dBm),
plus derived 'coverage', 'evidence', 'objects'.
"""
import math
import time
import uuid

LAYERS = {
    'mag': {'name': 'Magnetic field', 'unit': 'uT', 'tol': 3.0, 'abs': 10.0, 'fmt': '%.1f'},
    'snd': {'name': 'Sound level', 'unit': 'dBFS', 'tol': 6.0, 'abs': 6.0, 'fmt': '%.0f'},
    'lux': {'name': 'Illumination', 'unit': 'EV', 'tol': 1.5, 'abs': 2.0, 'fmt': '%.1f'},
    # ARKit's own ambient estimate (lumens, 1000 = neutral): a different quantity from EV, never mixed
    'arl': {'name': 'Light (ARKit estimate)', 'unit': 'lm', 'tol': 250.0, 'abs': 300.0, 'fmt': '%.0f'},
    'ble': {'name': 'Bluetooth', 'unit': 'dBm', 'tol': 8.0, 'abs': 4.0, 'fmt': '%.0f'},
    # echo test: reverberation time from a speaker chirp (phone speaker/mic, so a rough figure)
    'rt': {'name': 'Reverberation (RT60)', 'unit': 's', 'tol': 0.15, 'abs': 0.2, 'fmt': '%.2f'},
}
STATUSES = ('measured', 'corroborated', 'estimated', 'hypothesized', 'conflicted', 'unknown')
ELECTRONIC = ('computer', 'laptop', 'monitor', 'screen', 'display', 'television', 'tv', 'keyboard',
              'mouse', 'printer', 'electronic', 'speaker', 'headphone', 'microwave', 'refrigerator',
              'router', 'appliance', 'phone', 'tablet', 'console', 'projector', 'camera', 'fan', 'heater',
              'washing', 'dishwasher', 'oven', 'stove', 'radio', 'amplifier', 'power strip', 'charger')
REPEAT_GAP = 60.0  # seconds between samples for them to count as separate visits


# ---- space / observations ----
def new_space(name, width_m, depth_m, cell_m=0.5):
    cols = max(1, int(math.ceil(width_m / cell_m - 1e-6)))
    rows = max(1, int(math.ceil(depth_m / cell_m - 1e-6)))
    return {'id': uuid.uuid4().hex[:12], 'name': name, 'w': cols * cell_m, 'd': rows * cell_m,
            'cell': cell_m, 'cols': cols, 'rows': rows, 'created': time.time(),
            'sessions': [], 'obs': [], 'notes': [], 'devices': {}, 'version': 1}


def new_session(space, caps):
    s = {'id': uuid.uuid4().hex[:8], 'start': time.time(), 'end': None, 'caps': caps}
    space['sessions'].append(s)
    return s


def add_observation(space, session, cell, sample):
    """sample: {'mag', 'snd', 'lux', 'ble', 'still', 'flat', 'photo', 'labels'} (any may be None)."""
    o = dict(sample, id=uuid.uuid4().hex[:8], session=session['id'], t=sample.get('t') or time.time(),
             cell=[int(cell[0]), int(cell[1])])
    space['obs'].append(o)
    return o


def cells(space):
    return [(c, r) for r in range(space['rows']) for c in range(space['cols'])]


def _sessions(space, which):
    return None if which is None else set([which] if isinstance(which, str) else which)


def _value(o, layer):
    """Scalar reading of one observation for a layer, or None."""
    if layer.startswith('ble:'):
        d = (o.get('ble') or {}).get(layer[4:])
        return d['rssi'] if d else None
    v = o.get(layer)
    if not v:
        return None
    return {'mag': v.get('b'), 'snd': v.get('avg'), 'lux': v.get('ev'), 'arl': v.get('lm'),
            'rt': v.get('rt60')}.get(layer)


def _ok(o):
    """Good posture: still, and flat unless flatness did not apply (None: AR mode, phone upright)."""
    return o.get('still', True) is not False and o.get('flat', True) is not False


def _spec(layer):
    return LAYERS['ble' if layer.startswith('ble:') else layer]


# ---- per-cell statistics and evidence ----
def cell_stats(space, layer, sessions=None):
    """{(c, r): {'mean', 'sd', 'n', 'visits', 'status', 'quality', 'obs', 'session'}} for measured cells.

    sessions=None is the twin's current state: per cell, the most recent scan that measured
    it (older scans still fill cells not re-measured). A difference between scans is a change,
    not a conflict; only repeat visits within one scan can conflict."""
    want = _sessions(space, sessions)
    order = dict((s['id'], i) for i, s in enumerate(space['sessions']))
    by = {}
    for o in space['obs']:
        if want is not None and o['session'] not in want:
            continue
        v = _value(o, layer)
        if v is None:
            continue
        by.setdefault(tuple(o['cell']), []).append((o, v))
    if want is None:
        for key, items in by.items():
            latest = max(order.get(o['session'], -1) for o, _ in items)
            by[key] = [(o, v) for o, v in items if order.get(o['session'], -1) == latest]
    tol = _spec(layer)['tol']
    out = {}
    for key, items in by.items():
        vals = [v for _, v in items]
        good = [v for o, v in items if _ok(o)] or vals
        mean = sum(good) / len(good)
        between = math.sqrt(sum((v - mean) ** 2 for v in good) / len(good)) if len(good) > 1 else 0.0
        within = [(o.get(layer) or {}).get('sd') for o, _ in items] if not layer.startswith('ble:') else []
        within = [w for w in within if w is not None]
        # uncertainty = scatter between visits and the scatter inside each sample
        sd = math.sqrt(between ** 2 + (sum(within) / len(within)) ** 2) if within else between
        times = sorted(o['t'] for o, _ in items)
        visits = 1 + sum(1 for a, b in zip(times, times[1:]) if b - a >= REPEAT_GAP)
        spread = max(vals) - min(vals)
        status = 'conflicted' if (len(vals) > 1 and spread > tol) else 'measured'
        quality = 'good' if len(good) == len(vals) else 'mixed'
        if not any(_ok(o) for o, _ in items):
            quality = 'low'
        out[key] = {'mean': mean, 'sd': sd, 'n': len(vals), 'visits': visits, 'status': status,
                    'quality': quality, 'spread': spread, 'obs': [o['id'] for o, _ in items],
                    'session': items[-1][0]['session'], 't': max(o['t'] for o, _ in items)}
    return out


def display_range(layer, values):
    """(lo, hi) for colour scales and bar heights, never narrower than a meaningful span for
    the layer, so sensor noise in a uniform room is not drawn as structure."""
    if not values:
        return None, None
    lo, hi = min(values), max(values)
    spec = _spec(layer)
    span = max(spec['abs'], 2 * spec['tol'])
    if hi - lo < span:
        mid = (hi + lo) / 2.0
        lo, hi = mid - span / 2.0, mid + span / 2.0
    return lo, hi


def estimate(stats, cell, radius=2.0):
    """Inverse-distance estimate for an unmeasured cell from measured neighbours, or None."""
    near = []
    for (c, r), s in stats.items():
        d = math.hypot(c - cell[0], r - cell[1])
        if 0 < d <= radius:
            near.append((d, s['mean']))
    if len(near) < 2:
        return None
    w = [1.0 / d ** 2 for d, _ in near]
    return sum(wi * v for wi, (_, v) in zip(w, near)) / sum(w)


def grid(space, layer, sessions=None):
    """Every cell: {'value', 'status', ...} including estimated and unknown cells."""
    stats = cell_stats(space, layer, sessions)
    out = {}
    for key in cells(space):
        if key in stats:
            out[key] = dict(stats[key], value=stats[key]['mean'])
        else:
            e = estimate(stats, key)
            out[key] = {'value': e, 'status': 'estimated' if e is not None else 'unknown', 'n': 0}
    return out


def coverage(space, sessions=None):
    want = _sessions(space, sessions)
    seen = set(tuple(o['cell']) for o in space['obs'] if want is None or o['session'] in want)
    return len(seen) / float(space['cols'] * space['rows'])


def layers_present(space):
    have = set()
    for o in space['obs']:
        for k in ('mag', 'snd', 'lux', 'arl', 'ble', 'rt', 'flash', 'baro'):
            if o.get(k):
                have.add(k)
        if o.get('photo') or o.get('labels'):
            have.add('objects')
    if space.get('objects'):
        have.add('objects')
    return [k for k in ('mag', 'ble', 'snd', 'lux', 'arl', 'rt', 'flash', 'baro', 'objects') if k in have]


def ble_devices(space, sessions=None):
    """[(uid, info, cells_seen, best_rssi)], most widely observed first."""
    want = _sessions(space, sessions)
    seen = {}
    for o in space['obs']:
        if want is not None and o['session'] not in want:
            continue
        for uid, d in (o.get('ble') or {}).items():
            s = seen.setdefault(uid, [set(), -999])
            s[0].add(tuple(o['cell']))
            s[1] = max(s[1], d['rssi'])
    rows = [(uid, space['devices'].get(uid, {}), len(c), best) for uid, (c, best) in seen.items()]
    return sorted(rows, key=lambda t: (-t[2], -t[3]))


def device_label(space, uid):
    d = space['devices'].get(uid, {})
    return d.get('name') or ('%s device %s' % (d['company'], uid[:4]) if d.get('company') else 'Device %s' % uid[:6])


# ---- candidate sources ----
def _components(cellset):
    left, groups = set(cellset), []
    while left:
        stack = [left.pop()]
        group = set(stack)
        while stack:
            c, r = stack.pop()
            for dc in (-1, 0, 1):
                for dr in (-1, 0, 1):
                    n = (c + dc, r + dr)
                    if n in left:
                        left.remove(n)
                        group.add(n)
                        stack.append(n)
        groups.append(group)
    return groups


def _region(space, group, kind, label, peak, detail, stats):
    cs = [c for c, _ in group]
    rs = [r for _, r in group]
    bbox = [min(cs), min(rs), max(cs), max(rs)]
    sampled = set(stats)
    open_edge = any((c + dc, r + dr) not in sampled and 0 <= c + dc < space['cols'] and 0 <= r + dr < space['rows']
                    for c, r in group for dc in (-1, 0, 1) for dr in (-1, 0, 1))
    return {'kind': kind, 'label': label, 'cells': sorted(group), 'bbox': bbox, 'peak': peak,
            'detail': detail, 'open': open_edge, 'status': 'hypothesized', 'support': [kind]}


def magnetic_anomalies(space, sessions=None):
    stats = cell_stats(space, 'mag', sessions)
    if len(stats) < 3:
        return []
    vals = sorted(s['mean'] for s in stats.values())
    med = vals[len(vals) // 2]
    mad = sorted(abs(v - med) for v in vals)[len(vals) // 2] * 1.4826
    thr = max(LAYERS['mag']['abs'], 4 * mad)
    hot = set(k for k, s in stats.items() if abs(s['mean'] - med) > thr and s['quality'] != 'low')
    out = []
    for g in _components(hot):
        peak = max(g, key=lambda k: abs(stats[k]['mean'] - med))
        dv = stats[peak]['mean'] - med
        out.append(_region(space, g, 'mag', 'Magnetic anomaly', peak,
                           '%+.0f uT from the room baseline %.0f uT (peak %.0f uT)' % (dv, med, stats[peak]['mean']),
                           stats))
    return out


def ble_regions(space, sessions=None, min_cells=3):
    out = []
    for uid, info, n, best in ble_devices(space, sessions):
        if n < min_cells:
            continue
        stats = cell_stats(space, 'ble:' + uid, sessions)
        best = max(s['mean'] for s in stats.values())
        if best - min(s['mean'] for s in stats.values()) < 10:  # no real gradient: noise, not location
            continue
        near = set(k for k, s in stats.items() if s['mean'] >= best - LAYERS['ble']['abs'])
        if len(near) >= len(stats):
            continue
        g = max(_components(near), key=len)
        peak = max(g, key=lambda k: stats[k]['mean'])
        r = _region(space, g, 'ble', 'Strongest %s' % device_label(space, uid), peak,
                    'RSSI %.0f dBm here vs %.0f dBm weakest; signal strength is not distance' % (
                        best, min(s['mean'] for s in stats.values())), stats)
        r['uid'] = uid
        out.append(r)
    return out


def loud_regions(space, sessions=None):
    stats = cell_stats(space, 'snd', sessions)
    if len(stats) < 3:
        return []
    vals = sorted(s['mean'] for s in stats.values())
    med = vals[len(vals) // 2]
    hot = set(k for k, s in stats.items() if s['mean'] - med >= LAYERS['snd']['abs'])
    out = []
    for g in _components(hot):
        peak = max(g, key=lambda k: stats[k]['mean'])
        out.append(_region(space, g, 'snd', 'Loud region', peak,
                           '%+.0f dB above the room median (relative level, not calibrated SPL)' % (
                               stats[peak]['mean'] - med), stats))
    return out


def _electronic(labels):
    return [l for l in labels if any(w in l.lower() for w in ELECTRONIC)]


def add_object(space, session, label, labels, pos, cell, how, dist, photo=None, floor_known=True):
    """A visible object placed in 3D: pos (x, height, z) in room metres, from an AR hit test.

    label: what the person chose (may differ from the classifier's best guess, which stays
    in labels: a correction never overwrites the evidence)."""
    ob = {'id': uuid.uuid4().hex[:8], 'session': session['id'], 't': time.time(), 'label': label,
          'labels': labels, 'pos': [round(v, 3) for v in pos], 'cell': [int(cell[0]), int(cell[1])],
          'how': how, 'dist': round(dist, 2), 'photo': photo, 'floor_known': floor_known}
    space.setdefault('objects', []).append(ob)
    return ob


def objects(space, sessions=None):
    """Visual identifications: [{'cell', 'labels', 'electronic', 'photo', 'obs', 'name', 'pos'}].

    Both photos tagged to a cell and objects placed in 3D (pos set, 'placed' True)."""
    want = _sessions(space, sessions)
    out = []
    for o in space['obs']:
        if (want is None or o['session'] in want) and o.get('labels'):
            labels = [l for l, _ in o['labels']]
            out.append({'cell': tuple(o['cell']), 'labels': o['labels'], 'electronic': _electronic(labels),
                        'photo': o.get('photo'), 'obs': o['id'], 'name': labels[0], 'pos': None, 'placed': False})
    for ob in space.get('objects', []):
        if want is None or ob['session'] in want:
            names = [ob['label']] if ob['label'] else [l for l, _ in ob['labels']]
            out.append({'cell': tuple(ob['cell']), 'labels': ob['labels'], 'electronic': _electronic(names),
                        'photo': ob.get('photo'), 'obs': ob['id'], 'name': ob['label'] or 'object',
                        'pos': ob['pos'], 'placed': True, 'how': ob['how'], 'dist': ob['dist'],
                        'corrected': bool(ob['labels']) and ob['label'] != ob['labels'][0][0],
                        'floor_known': ob.get('floor_known', True), 't': ob['t']})
    return out


def object_evidence(space, ob):
    """What is known about one object, split into observed facts and inferred associations."""
    facts, inferred = [], []
    guess = ', '.join('%s %d%%' % (l, round(c * 100)) for l, c in ob['labels'][:3]) or 'nothing recognised'
    if ob.get('corrected'):
        facts.append('Named by you: %s (the on-device classifier said: %s)' % (ob['name'], guess))
    else:
        facts.append('Identified visually as %s (on-device classifier; editable)' % guess)
    if ob.get('placed'):
        x, y, z = ob['pos']
        err = 0.03 + 0.03 * (ob.get('dist') or 1.0)
        facts.append('Position: %.2f m across, %.2f m deep, %.2f m up%s, from an ARKit hit test on a %s %.1f m '
                     'from the phone (ESTIMATED, about ±%.0f cm)' % (
                         x, z, y, '' if ob.get('floor_known', True) else ' (floor height assumed)',
                         ob.get('how', 'surface'), ob.get('dist') or 0, err * 100))
    else:
        facts.append('Position: somewhere in cell %s (photo tagged to the cell you stood on)' % _cname(ob['cell']))
    for layer in ('mag', 'snd'):
        g = grid(space, layer).get(ob['cell'])
        if g and g['status'] != 'unknown' and g['value'] is not None:
            facts.append('%s at its cell: %s %s (%s)' % (LAYERS[layer]['name'], LAYERS[layer]['fmt'] % g['value'],
                                                          LAYERS[layer]['unit'], g['status']))
    near = [reg for reg in candidates(space) if _near(ob['cell'], reg) and reg.get('tight', True)]
    kinds = set()
    for reg in near:
        kinds.add(reg['kind'])
        inferred.append('%s nearby (%s): association ESTIMATED from co-location, not proof of identity'
                        % (reg['label'], reg['status']))
    if 'ble' not in kinds:
        inferred.append('Wireless association: unknown (no localized Bluetooth region near it)')
    if not near:
        inferred.append('No candidate source near it: either nothing detectable, or the cells around it '
                        'are not sampled yet')
    sampled = set(tuple(o['cell']) for o in space['obs'])
    ring = [(ob['cell'][0] + a, ob['cell'][1] + b) for a in (-1, 0, 1) for b in (-1, 0, 1)]
    todo = [k for k in ring if 0 <= k[0] < space['cols'] and 0 <= k[1] < space['rows'] and k not in sampled]
    verify = ('sample %s around it' % ', '.join(_cname(k) for k in todo[:4])) if todo else \
        'observe it from another position, or switch it off and resample to see what changes'
    return {'facts': facts, 'inferred': inferred, 'verify': 'Suggested verification: ' + verify}


def _seg_dist(p, a, b):
    ax, az = a
    bx, bz = b
    dx, dz = bx - ax, bz - az
    L2 = dx * dx + dz * dz
    t = 0.0 if L2 == 0 else max(-0.15, min(1.15, ((p[0] - ax) * dx + (p[1] - az) * dz) / L2))
    return math.hypot(p[0] - ax - t * dx, p[1] - az - t * dz)


def echo_check(space, ob):
    """Compare an echo test's reflections with the room geometry around where it was run.

    -> [{'dist', 'level', 'match': surface name or None, 'surface_dist', 'status'}]. A reflection
    that matches a measured surface's distance is corroborated (two independent modalities);
    anything else is a hypothesis (furniture, an unmeasured surface, or a spurious peak)."""
    e = ob.get('rt') or {}
    geo = space.get('geo') or {}
    surf = []
    pos, h = ob.get('pos'), e.get('h')
    if pos:
        for w in geo.get('walls', []):
            surf.append(('wall %s' % w.get('side', '?'), _seg_dist(pos, w['a'], w['b'])))
        if h:
            surf.append(('floor', h))
            if geo.get('height'):
                surf.append(('ceiling', geo['height'] - h))
    out = []
    for dist, level in e.get('refl', []):
        best = min(surf, key=lambda s: abs(s[1] - dist)) if surf else None
        ok = best is not None and abs(best[1] - dist) <= max(0.2, 0.1 * dist)
        out.append({'dist': dist, 'level': level, 'match': best[0] if ok else None,
                    'surface_dist': round(best[1], 2) if ok else None,
                    'status': 'corroborated' if ok else 'hypothesized'})
    return out


def echo_lines(space, ob):
    """Readable summary of one echo test (inspector / insights)."""
    e = ob.get('rt') or {}
    out = []
    if e.get('rt60') is not None:
        out.append('Reverberation RT60 %.2f s (%s, speaker chirp; ESTIMATED: phone speaker and mic are not '
                   'calibrated)' % (e['rt60'], e.get('rt_how', '')))
    else:
        out.append('Reverberation: not measurable (%s)' % (e.get('rt_how') or 'no decay'))
    for r in echo_check(space, ob):
        if r['match']:
            out.append('Reflection at %.2f m (%+.0f dB): matches the %s at %.2f m from where you stood: CORROBORATED'
                       % (r['dist'], r['level'], r['match'], r['surface_dist']))
        else:
            out.append('Reflection at %.2f m (%+.0f dB): no measured surface there: HYPOTHESIZED (furniture, '
                       'an unmeasured surface, or noise)' % (r['dist'], r['level']))
    if not e.get('refl'):
        out.append('No distinct reflection between 0.3 and 6 m (absorbent or open space, or masked by reverberation)')
    if not ob.get('pos'):
        out.append('No AR position: reflections could not be compared with the room geometry')
    return out


def _near(cell, region, pad=1):
    c0, r0, c1, r1 = region['bbox']
    return c0 - pad <= cell[0] <= c1 + pad and r0 - pad <= cell[1] <= r1 + pad


def candidates(space, sessions=None):
    """All candidate source regions, cross-checked between modalities."""
    regions = magnetic_anomalies(space, sessions) + ble_regions(space, sessions) + loud_regions(space, sessions)
    elec = [ob for ob in objects(space, sessions) if ob['electronic']]
    sampled = max(1, len(set(tuple(o['cell']) for o in space['obs'])))
    tight = lambda reg: len(reg['cells']) <= max(2, sampled // 4)  # a room-wide region locates nothing
    for reg in regions:
        reg['tight'] = tight(reg)
        if not reg['tight']:
            continue
        for other in regions:
            if (other is not reg and other['kind'] != reg['kind'] and tight(other)
                    and any(_near(c, reg, 0) for c in other['cells'])):
                reg['support'].append(other['kind'])
        seen = [ob for ob in elec if _near(ob['cell'], reg)]
        if seen:
            reg['support'].append('visual')
            reg['objects'] = sorted(set(l for ob in seen for l in ob['electronic']))
        reg['support'] = sorted(set(reg['support']))
        reg['status'] = 'corroborated' if len(reg['support']) >= 2 else 'hypothesized'
    return regions


# ---- guidance ----
def suggest(space, session=None, last_cell=None):
    """(cell, message) for the next most useful sample, or (None, message)."""
    sampled = set(tuple(o['cell']) for o in space['obs'])
    allc = cells(space)
    if not sampled:
        return (0, space['rows'] - 1), 'Start in any corner: stand there and tap its cell.'
    for reg in candidates(space):
        if reg['open']:
            c0, r0, c1, r1 = reg['bbox']
            ring = [k for k in allc if k not in sampled and c0 - 1 <= k[0] <= c1 + 1 and r0 - 1 <= k[1] <= r1 + 1]
            if ring:
                return ring[0], '%s is not bounded yet: sample next to it to see where it ends.' % reg['label']
    for layer in ('mag', 'snd', 'lux'):
        for k, s in cell_stats(space, layer).items():
            if s['status'] == 'conflicted':
                return k, 'Readings here disagree (%s): sample this cell again, holding still.' % LAYERS[layer]['name']
    gaps = [k for k in allc if k not in sampled]
    if not gaps:
        return None, 'Every cell has a sample. Revisit hotspots later to check they repeat.'
    ref = last_cell or max(sampled)
    # prefer a gap with no sampled neighbour (largest unknown area), closest to where you are
    lonely = [k for k in gaps if not any((k[0] + a, k[1] + b) in sampled for a in (-1, 0, 1) for b in (-1, 0, 1))]
    pick = min(lonely or gaps, key=lambda k: math.hypot(k[0] - ref[0], k[1] - ref[1]))
    return pick, '%d%% covered. Next: the nearest unexplored area.' % round(100 * coverage(space))


# ---- comparison ----
def compare(space, old, new, layer):
    """{cell: {'delta', 'status'}}: changed / same / not comparable (only one scan covered it)."""
    a, b = cell_stats(space, layer, old), cell_stats(space, layer, new)
    tol = _spec(layer)['tol']
    out = {}
    for key in set(a) | set(b):
        if key in a and key in b:
            d = b[key]['mean'] - a[key]['mean']
            noise = 3 * math.sqrt(a[key]['sd'] ** 2 + b[key]['sd'] ** 2)
            out[key] = {'delta': d, 'status': 'changed' if abs(d) > max(tol, noise) else 'same'}
        else:
            out[key] = {'delta': None, 'status': 'not comparable', 'only': 'old' if key in a else 'new'}
    return out


def device_changes(space, old, new):
    a = set(u for u, _, _, _ in ble_devices(space, old))
    b = set(u for u, _, _, _ in ble_devices(space, new))
    return sorted(b - a), sorted(a - b)


# ---- insights ("queries") ----
def insights(space):
    """[{'title', 'detail', 'cells', 'status'}]: answers to the questions people ask of a twin."""
    out = []
    n_obs, cov = len(space['obs']), coverage(space)
    out.append({'title': 'Coverage %d%%' % round(cov * 100),
                'detail': '%d samples over %d of %d cells; unsampled cells are unknown, not empty.' % (
                    n_obs, round(cov * space['cols'] * space['rows']), space['cols'] * space['rows']),
                'cells': [k for k in cells(space) if k not in set(tuple(o['cell']) for o in space['obs'])],
                'status': 'unknown' if cov < 1 else 'measured'})
    elec = [ob for ob in objects(space) if ob['electronic']]
    out.append({'title': 'Electronics identified visually: %d' % len(elec),
                'detail': '; '.join('%s at %s' % (', '.join(ob['electronic']), _cname(ob['cell'])) for ob in elec)
                or 'None yet. Tag equipment while surveying (on-device recognition, can be wrong).',
                'cells': [ob['cell'] for ob in elec], 'status': 'estimated' if elec else 'unknown'})
    for reg in candidates(space):
        extra = (' Seen nearby: %s.' % ', '.join(reg['objects'])) if reg.get('objects') else ''
        out.append({'title': '%s near %s' % (reg['label'], _cname(reg['peak'])),
                    'detail': reg['detail'] + '.' + extra + (' Not bounded yet: may extend into unsampled cells.'
                                                              if reg['open'] else '')
                    + ' Evidence: %s.' % ', '.join(reg['support']),
                    'cells': reg['cells'], 'status': reg['status']})
    echoes = [o for o in space['obs'] if o.get('rt')]
    if echoes:
        rts = sorted(o['rt']['rt60'] for o in echoes if o['rt'].get('rt60') is not None)
        checks = [r for o in echoes for r in echo_check(space, o)]
        good = sum(1 for r in checks if r['status'] == 'corroborated')
        out.append({'title': 'Acoustics: %d echo test%s' % (len(echoes), 's' * (len(echoes) > 1)),
                    'detail': ('RT60 %s s%s. ' % ('%.2f' % rts[len(rts) // 2] if rts else '?',
                                                ' (median, range %.2f–%.2f)' % (rts[0], rts[-1]) if len(rts) > 1 else '')
                               if rts else 'Reverberation not measurable. ') +
                    '%d of %d reflections match measured surfaces; the rest are hypotheses.' % (good, len(checks)),
                    'cells': [tuple(o['cell']) for o in echoes], 'status': 'corroborated' if good else 'estimated'})
    flashes = [o for o in space['obs'] if o.get('flash')]
    if flashes:
        out.append({'title': 'Flashlight response: %d test%s' % (len(flashes), 's' * (len(flashes) > 1)),
                    'detail': '; '.join('%s: +%d lm (%s)' % (_cname(o['cell']), o['flash']['gain'],
                                                             'reliable' if o['flash']['reliable'] else 'room light drifted')
                                        for o in flashes) +
                    '. Strong response: near or bright surfaces, or a dark room. Relative only.',
                    'cells': [tuple(o['cell']) for o in flashes], 'status': 'estimated'})
    baro = [o['baro'] for o in space['obs'] if o.get('baro')]
    if baro:
        span = max(b['rel'] for b in baro) - min(b['rel'] for b in baro)
        out.append({'title': 'Elevation: %s' % ('one level' if span < 1.5 else 'samples span %.1f m' % span),
                    'detail': 'Barometer: %d sample(s), %.2f kPa mean, relative height range %.2f m. Pressure drifts '
                              'with the weather; only changes within one survey mean anything.' % (
                                  len(baro), sum(b['kpa'] for b in baro) / len(baro), span),
                    'cells': [], 'status': 'measured' if span < 1.5 else 'estimated'})
    for layer in ('mag', 'snd', 'lux', 'arl'):
        bad = [k for k, s in cell_stats(space, layer).items() if s['status'] == 'conflicted']
        if bad:
            out.append({'title': '%s: %d conflicting cell%s' % (LAYERS[layer]['name'], len(bad), 's' * (len(bad) > 1)),
                        'detail': 'Repeat readings disagree; disagreement is a result, not an error. Re-measure.',
                        'cells': bad, 'status': 'conflicted'})
    sess = [s['id'] for s in space['sessions'] if any(o['session'] == s['id'] for o in space['obs'])]
    if len(sess) >= 2:
        nc = set()
        for layer in ('mag', 'snd', 'lux', 'arl'):
            diff = compare(space, sess[-2], sess[-1], layer)
            ch = [k for k, d in diff.items() if d['status'] == 'changed']
            nc |= set(k for k, d in diff.items() if d['status'] == 'not comparable')
            if ch:
                out.append({'title': '%s changed since the previous scan in %d cell%s' % (
                                LAYERS[layer]['name'], len(ch), 's' * (len(ch) > 1)),
                            'detail': 'Beyond both the layer tolerance and 3x the combined measurement noise.',
                            'cells': ch, 'status': 'measured'})
        if nc:
            out.append({'title': '%d cells cannot be compared between the last two scans' % len(nc),
                        'detail': 'Only one of the two scans covered them: no conclusion either way.',
                        'cells': sorted(nc), 'status': 'unknown'})
        new, gone = device_changes(space, sess[-2], sess[-1])
        if new or gone:
            out.append({'title': 'Bluetooth: %d new, %d not seen again' % (len(new), len(gone)),
                        'detail': 'Devices advertise intermittently and rotate identifiers, so "not seen" '
                                  'does not mean removed.', 'cells': [], 'status': 'estimated'})
    return out


def _cname(cell):
    """Spreadsheet-style cell name: column letter, row number (A1 = top left)."""
    c, r = cell
    s = ''
    c += 1
    while c:
        c, m = divmod(c - 1, 26)
        s = chr(65 + m) + s
    return '%s%d' % (s, r + 1)


cell_name = _cname


# ---- export ----
def export(space, include_photos=False):
    """Everything, plus the derived evidence, as plain data."""
    obs = [dict(o) for o in space['obs']]
    if not include_photos:
        for o in obs:
            o.pop('photo', None)
    derived = {
        'coverage': coverage(space),
        'layers': layers_present(space),
        'candidates': [dict(r, cells=[list(c) for c in r['cells']], peak=list(r['peak'])) for r in candidates(space)],
        'cells': dict((layer, dict(('%d,%d' % k, {'value': v['value'], 'status': v['status'], 'n': v['n']})
                                   for k, v in grid(space, layer).items() if v['status'] != 'unknown'))
                      for layer in ('mag', 'snd', 'lux', 'arl', 'rt')),
        'echo': [dict(obs=o['id'], cell=o['cell'], checks=echo_check(space, o)) for o in space['obs'] if o.get('rt')],
    }
    return {'format': 'omnitwin-lite/1', 'exported': time.time(),
            'note': 'Echo (rt), flashlight (flash) and barometer (baro) readings are phone-speaker/mic, torch and '
                    'pressure-sensor estimates, not calibrated measurements. Geometry is the floor grid, sized by hand or from ARKit wall/floor planes (see '
                    'geometry: measured walls vs estimated sides). Values are partial '
                    'observations; estimated cells are interpolated; unknown cells were not measured.',
            'space': dict((k, space[k]) for k in ('id', 'name', 'w', 'd', 'cell', 'cols', 'rows', 'created')),
            'geometry': space.get('geo'),
            'sessions': space['sessions'], 'devices': space['devices'], 'notes': space['notes'],
            'objects': space.get('objects', []),
            'observations': obs, 'derived': derived}


def export_csv(space):
    cols = ['time', 'session', 'cell', 'x_m', 'y_m', 'mag_uT', 'mag_x', 'mag_y', 'mag_z', 'mag_acc', 'sound_dBFS',
            'sound_peak_dBFS', 'ev100', 'ble_devices', 'still', 'flat', 'labels']
    rows = [','.join(cols)]
    for o in space['obs']:
        m, s, l = o.get('mag') or {}, o.get('snd') or {}, o.get('lux') or {}
        v = m.get('v') or [None] * 3
        x, y = (o['cell'][0] + 0.5) * space['cell'], (o['cell'][1] + 0.5) * space['cell']
        vals = [time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(o['t'])), o['session'], _cname(o['cell']),
                '%.2f' % x, '%.2f' % y, m.get('b'), v[0], v[1], v[2], m.get('acc'), s.get('avg'), s.get('peak'),
                l.get('ev'), len(o.get('ble') or {}), o.get('still'), o.get('flat'),
                '|'.join(lb for lb, _ in o.get('labels') or [])]
        rows.append(','.join('' if x is None else ('"%s"' % x if isinstance(x, str) and ',' in x else
                                                   ('%.3f' % x if isinstance(x, float) else str(x))) for x in vals))
    return '\n'.join(rows) + '\n'
