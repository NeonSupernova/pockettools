"""What the 3D view of a twin shows, as plain primitives (no SceneKit here).

scene_spec() turns a space and a layer into boxes and spheres in room
metres (x = width, z = depth, y = up). The same evidence rules as the 2D
views apply, so the 3D view never looks more certain than the data:

- measured walls: solid panels, as tall as the measured ceiling (else 2.4 m,
  marked estimated); sides only estimated from the floor: faint panels;
  unknown sides: left open. A hand-entered grid gets a low kerb instead.
- the layer: one bar per cell, height = value; measured bars solid,
  conflicted amber, estimated (interpolated) bars translucent; unknown cells
  get no bar, so gaps stay visible.
- candidate sources: translucent volumes over their region, more opaque when
  corroborated by a different modality.
- AR-positioned samples: small spheres where they were taken.
"""
import math

from ptlib import twin

DEFAULT_HEIGHT = 2.4   # m, used (and labelled estimated) when the ceiling was never seen
BAR_MAX = 1.2          # m: the tallest bar
BAR_MIN = 0.04


def _box(name, x, y, z, sx, sy, sz, color, alpha=1.0, yaw=0.0):
    return {'kind': 'box', 'name': name, 'pos': (x, y, z), 'size': (sx, sy, sz), 'yaw': yaw,
            'color': color, 'alpha': alpha}


def object_prims(space, colors, labels=True):
    """Objects placed in 3D: a marker sphere at the hit point plus a thin stem to the floor."""
    out = []
    for ob in twin.objects(space):
        if not ob.get('placed'):
            continue
        x, y, z = ob['pos']
        col = colors['ble'] if ob['electronic'] else colors['geo']
        p = {'kind': 'sphere', 'name': 'object %s' % ob['name'], 'pos': (x, y, z), 'size': (0.045, 0.045, 0.045),
             'yaw': 0.0, 'color': col, 'alpha': 0.95}
        if labels:
            p['label'] = ob['name'] + ('?' if not ob.get('corrected') and ob['labels'] and ob['labels'][0][1] < 0.5 else '')
            p['label_color'] = colors['text']
        out.append(p)
        if y > 0.08:
            out.append(_box('object %s stem' % ob['name'], x, y / 2.0, z, 0.008, y, 0.008, col, 0.5))
    return out


def scene_spec(space, layer, colors, ble_uid=None, walls=True, samples=True):
    """{'prims': [...], 'center', 'extent', 'notes': [str], 'scale': (lo, hi, unit) or None}."""
    w, d, cm = space['w'], space['d'], space['cell']
    geo = space.get('geo')
    height = (geo or {}).get('height') or DEFAULT_HEIGHT
    prims, notes = [], []
    prims.append(_box('floor', w / 2.0, -0.01, d / 2.0, w, 0.02, d, colors['panel']))

    # ---- walls ----
    if walls and geo:
        for i, wall in enumerate(geo['walls']):
            (ax, az), (bx, bz) = wall['a'], wall['b']
            length = math.hypot(bx - ax, bz - az)
            yaw = -math.atan2(bz - az, bx - ax)  # SceneKit yaw: rotation about +y
            inner = wall['side'] == 'inner'
            prims.append(_box('wall %d (%s)' % (i, wall['side']), (ax + bx) / 2.0, height / 2.0, (az + bz) / 2.0,
                              length, height, 0.05, colors['muted'] if inner else colors['text'],
                              0.55 if inner else 0.85, yaw))
        edges = {'N': (w / 2.0, 0.0, w, 0.0), 'S': (w / 2.0, d, w, 0.0),
                 'W': (0.0, d / 2.0, d, 1.5707963), 'E': (w, d / 2.0, d, 1.5707963)}
        for side, state in sorted(geo['sides'].items()):
            if state == 'estimated':
                x, z, length, yaw = edges[side]
                prims.append(_box('side %s (estimated)' % side, x, height / 2.0, z, length, height, 0.02,
                                  colors['muted'], 0.12, yaw))
        open_sides = [k for k, v in sorted(geo['sides'].items()) if v == 'unknown']
        notes.append('Walls: measured by ARKit%s%s.' % (
            '; faint panels: sides only estimated from the floor' if 'estimated' in geo['sides'].values() else '',
            '; open: %s never seen' % ', '.join(open_sides) if open_sides else ''))
        notes.append('Height %.2f m %s.' % (height, 'measured' if geo.get('height') else 'assumed (ceiling not seen)'))
    elif walls:
        for name, x, z, sx, sz in (('kerb N', w / 2.0, 0, w, 0.03), ('kerb S', w / 2.0, d, w, 0.03),
                                   ('kerb W', 0, d / 2.0, 0.03, d), ('kerb E', w, d / 2.0, 0.03, d)):
            prims.append(_box(name, x, 0.05, z, sx, 0.1, sz, colors['muted'], 0.6))
        notes.append('Grid entered by hand: no walls were measured (scan the room for walls).')

    # ---- the layer as bars ----
    key = 'ble:' + ble_uid if (layer == 'ble' and ble_uid) else layer
    scale = None
    if key in ('mag', 'snd', 'lux', 'arl') or key.startswith('ble:'):
        g = twin.grid(space, key)
        vals = [v['value'] for v in g.values() if v['status'] in ('measured', 'conflicted')]
        if vals:
            lo, hi = twin.display_range(key, vals)  # noise in a uniform room stays flat
            spec = twin.LAYERS['ble' if key.startswith('ble:') else key]
            scale = (spec['fmt'] % min(vals), spec['fmt'] % max(vals), spec['unit'])
            col = colors.get('ble' if key.startswith('ble:') else key, colors['geo'])
            for (c, r), v in g.items():
                if v['status'] == 'unknown' or v['value'] is None:
                    continue
                f = 0.5 if hi == lo else (v['value'] - lo) / (hi - lo)
                h = BAR_MIN + BAR_MAX * max(0.0, min(1.0, f))
                tint, alpha = col, 0.95
                if v['status'] == 'estimated':
                    alpha = 0.28
                elif v['status'] == 'conflicted':
                    tint = colors['warn']
                prims.append(_box('%s %s %s' % (twin.cell_name((c, r)), v['status'], spec['fmt'] % v['value']),
                                  (c + 0.5) * cm, h / 2.0, (r + 0.5) * cm, cm * 0.82, h, cm * 0.82, tint, alpha))
        notes.append('Bars: height = value; solid measured, translucent estimated, amber conflicted, none = unknown.')
    elif key == 'coverage':
        counts = {}
        for o in space['obs']:
            counts[tuple(o['cell'])] = counts.get(tuple(o['cell']), 0) + 1
        top = max(counts.values()) if counts else 1
        for (c, r), n in counts.items():
            h = BAR_MIN + BAR_MAX * 0.5 * n / float(top)
            prims.append(_box('%s %d samples' % (twin.cell_name((c, r)), n), (c + 0.5) * cm, h / 2.0, (r + 0.5) * cm,
                              cm * 0.82, h, cm * 0.82, colors['geo'], 0.9))
        scale = ('1', str(top), 'samples') if counts else None
        notes.append('Bars: samples per cell; empty floor was never measured.')
    elif key == 'evidence':
        for (c, r), v in twin.grid(space, 'mag').items():
            if v['status'] == 'unknown':
                continue
            prims.append(_box('%s %s' % (twin.cell_name((c, r)), v['status']), (c + 0.5) * cm, 0.05, (r + 0.5) * cm,
                              cm * 0.82, 0.1, cm * 0.82, colors[{'measured': 'geo', 'conflicted': 'warn'}.get(
                                  v['status'], 'geo')], 0.95 if v['status'] != 'estimated' else 0.3))
        notes.append('Tiles: evidence for the magnetic layer; candidate volumes show their status.')

    # ---- candidate sources ----
    kinds = {'mag': ('mag',), 'snd': ('snd',), 'ble': ('ble',), 'evidence': ('mag', 'ble', 'snd')}.get(layer, ())
    for reg in twin.candidates(space):
        if reg['kind'] not in kinds or (layer == 'ble' and reg.get('uid') != ble_uid):
            continue
        c0, r0, c1, r1 = reg['bbox']
        sx, sz = (c1 - c0 + 1) * cm, (r1 - r0 + 1) * cm
        corroborated = reg['status'] == 'corroborated'
        prims.append(_box('%s (%s)' % (reg['label'], reg['status']), c0 * cm + sx / 2.0, BAR_MAX * 0.75,
                          r0 * cm + sz / 2.0, sx, BAR_MAX * 1.5, sz,
                          colors.get(reg['kind'], colors['warn']), 0.3 if corroborated else 0.15))
    if any(p['name'].endswith('(corroborated)') or p['name'].endswith('(hypothesized)') for p in prims):
        notes.append('Volumes: candidate sources (where, not what); stronger tint = corroborated.')

    # ---- samples placed by AR tracking ----
    if samples:
        pts = [o for o in space['obs'] if o.get('pos')]
        for o in pts:
            prims.append({'kind': 'sphere', 'name': 'sample %s' % twin.cell_name(tuple(o['cell'])),
                          'pos': (o['pos'][0], BAR_MAX + 0.15, o['pos'][1]), 'size': (0.06, 0.06, 0.06),
                          'yaw': 0.0, 'color': colors['text'], 'alpha': 1.0})
        if pts:
            notes.append('Spheres: where AR tracking placed each sample.')
    objs = object_prims(space, colors, labels=False)
    if objs:
        prims.extend(objs)
        notes.append('Coloured spheres on stems: objects you tagged (orange = electronics); positions estimated.')
    return {'prims': prims, 'center': (w / 2.0, 0.0, d / 2.0), 'extent': max(w, d, 1.0), 'height': height,
            'notes': notes, 'scale': scale}


# ---- in the camera view: the twin overlaid on the real floor ----
TILE_H = 0.008     # m: floor tiles are flat, so they read as paint on the floor, not objects


def ar_spec(space, layer, colors, ble_uid=None, suggested=None, outline_only=False):
    """Primitives for the AR overlay, in room metres with y = 0 on the floor.

    Kept sparse so the room stays visible: walls as lines on the floor, the layer as
    flat tiles (alpha grows with the value; estimated cells faint; unknown cells
    bare), candidate sources as low translucent volumes, the suggested next spot as
    a thin post. outline_only: just the walls (to check a proposed placement)."""
    w, d, cm = space['w'], space['d'], space['cell']
    geo = space.get('geo')
    prims = []
    line = lambda name, ax, az, bx, bz, col, alpha: prims.append(_box(
        name, (ax + bx) / 2.0, 0.012, (az + bz) / 2.0, math.hypot(bx - ax, bz - az), 0.02, 0.03, col, alpha,
        -math.atan2(bz - az, bx - ax)))
    if geo:
        for i, wall in enumerate(geo['walls']):
            (ax, az), (bx, bz) = wall['a'], wall['b']
            line('wall %d' % i, ax, az, bx, bz, colors['text'], 0.9 if wall['side'] != 'inner' else 0.5)
        edges = {'N': (0, 0, w, 0), 'S': (0, d, w, d), 'W': (0, 0, 0, d), 'E': (w, 0, w, d)}
        for side, state in sorted(geo['sides'].items()):
            if state != 'measured':
                line('side %s (%s)' % (side, state), *(edges[side] + (colors['muted'], 0.45)))
    else:
        for side, e in (('N', (0, 0, w, 0)), ('S', (0, d, w, d)), ('W', (0, 0, 0, d)), ('E', (w, 0, w, d))):
            line('grid edge %s' % side, *(e + (colors['muted'], 0.6)))
    if outline_only:
        return {'prims': prims, 'notes': ['Saved room outline at the proposed placement.']}
    notes = []
    key = 'ble:' + ble_uid if (layer == 'ble' and ble_uid) else layer
    if key in ('mag', 'snd', 'lux', 'arl') or key.startswith('ble:'):
        g = twin.grid(space, key)
        vals = [v['value'] for v in g.values() if v['status'] in ('measured', 'conflicted')]
        col = colors.get('ble' if key.startswith('ble:') else key, colors['geo'])
        if vals:
            lo, hi = twin.display_range(key, vals)
            for (c, r), v in g.items():
                if v['status'] == 'unknown' or v['value'] is None:
                    continue
                f = 0.5 if hi == lo else max(0.0, min(1.0, (v['value'] - lo) / (hi - lo)))
                tint = colors['warn'] if v['status'] == 'conflicted' else col
                alpha = 0.12 if v['status'] == 'estimated' else 0.25 + 0.55 * f
                prims.append(_box('%s %s' % (twin.cell_name((c, r)), v['status']), (c + 0.5) * cm, TILE_H / 2,
                                  (r + 0.5) * cm, cm * 0.9, TILE_H, cm * 0.9, tint, alpha))
            notes.append('Tiles: stronger = higher; faint = estimated; bare floor = unknown.')
    elif key == 'coverage':
        done = set(tuple(o['cell']) for o in space['obs'])
        for (c, r) in done:
            prims.append(_box('%s sampled' % twin.cell_name((c, r)), (c + 0.5) * cm, TILE_H / 2, (r + 0.5) * cm,
                              cm * 0.9, TILE_H, cm * 0.9, colors['geo'], 0.45))
        notes.append('Tiles: sampled cells; bare floor was never measured.')
    kinds = {'mag': ('mag',), 'snd': ('snd',), 'ble': ('ble',), 'evidence': ('mag', 'ble', 'snd')}.get(layer, ())
    for reg in twin.candidates(space):
        if reg['kind'] not in kinds or (layer == 'ble' and reg.get('uid') != ble_uid):
            continue
        c0, r0, c1, r1 = reg['bbox']
        sx, sz = (c1 - c0 + 1) * cm, (r1 - r0 + 1) * cm
        prims.append(_box('%s (%s)' % (reg['label'], reg['status']), c0 * cm + sx / 2.0, 0.3, r0 * cm + sz / 2.0,
                          sx, 0.6, sz, colors.get(reg['kind'], colors['warn']),
                          0.3 if reg['status'] == 'corroborated' else 0.15))
    if suggested is not None:
        c, r = suggested
        prims.append(_box('next %s' % twin.cell_name(suggested), (c + 0.5) * cm, 0.5, (r + 0.5) * cm,
                          0.04, 1.0, 0.04, colors['geo'], 0.9))
        prims.append(_box('next %s tile' % twin.cell_name(suggested), (c + 0.5) * cm, TILE_H, (r + 0.5) * cm,
                          cm * 0.9, TILE_H, cm * 0.9, colors['geo'], 0.25))
    prims.extend(object_prims(space, colors))
    return {'prims': prims, 'notes': notes}


def room_to_world(tf):
    """(x, z, yaw) placing the room frame in AR world space: world = yaw-rotated room + (x, z).

    tf maps world -> room (roomgeo: room = rot(world, -theta) - origin), so the room's
    origin sits at rot(origin, theta) and SceneKit's yaw is -theta."""
    c, s = math.cos(tf['theta']), math.sin(tf['theta'])
    return (tf['ox'] * c - tf['oz'] * s, tf['ox'] * s + tf['oz'] * c, -tf['theta'])


def nav_hint(pos, direction, target):
    """Arrow, distance and turn to a world (x, z) target from the camera: ('↗', 1.8, 'ahead-right')."""
    vx, vz = target[0] - pos[0], target[1] - pos[2]
    dist = math.hypot(vx, vz)
    hx, hz = direction[0], direction[2]
    n = math.hypot(hx, hz)
    if n < 0.2 or dist < 1e-6:     # phone pointing at the floor or ceiling: no heading
        return '•', dist, 'point the phone ahead'
    hx, hz = hx / n, hz / n
    ang = math.degrees(math.atan2(hx * vz - hz * vx, hx * vx + hz * vz))  # + = to the right
    arrows = ['↑', '↗', '→', '↘', '↓', '↙', '←', '↖']
    words = ['ahead', 'ahead-right', 'right', 'behind-right', 'behind', 'behind-left', 'left', 'ahead-left']
    i = int(((ang + 22.5) % 360) // 45)
    return arrows[i], dist, words[i]
