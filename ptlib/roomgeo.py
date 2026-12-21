"""Room geometry from ARKit plane detections (pure maths, no ARKit).

Input: planes as world-space boundary polygons, {'id', 'align': 'h'|'v',
'pts': [(x, y, z), ...]} (ARKit: y is up, metres). Output: a room in its
own frame (x along the room's width, z along its depth, origin at the
min corner), with evidence:

- walls: vertical planes reduced to floor-plan segments (PCA of their
  outline); each is 'measured' and assigned to a side of the room.
- orientation: the dominant wall direction, mod 90 degrees (length-weighted
  circular mean of 4*angle), so slightly skewed walls still agree.
- outline: the bounding rectangle of walls and seen floor in that frame.
  Each side is 'measured' (a wall was detected there), 'estimated' (only
  floor reaches it) or 'unknown'.
- floor area and ceiling height when ARKit saw the floor / ceiling.

Marked corners: plain painted walls give ARKit nothing to track, so on most
phones without LiDAR it finds few or no vertical planes. The person can aim
the crosshair at the floor corners instead; each pair of consecutive corners
becomes a wall (corner_planes), fed through the same code as ARKit's planes.

register(): a later AR session has its own world origin. Re-detected walls
are matched to the stored room over the four 90-degree orientations and the
translations that line walls up; ambiguous matches (e.g. a square, empty
room) are reported as such instead of guessed.
"""
import math

MIN_WALL = 0.4      # m: shorter vertical planes are furniture or noise
SIDE_TOL = 0.35     # m: a wall this close to the outline edge belongs to that side


def _xz(p):
    return (p[0], p[2])


def rot(pt, a):
    c, s = math.cos(a), math.sin(a)
    return (pt[0] * c - pt[1] * s, pt[0] * s + pt[1] * c)


def poly_area(pts):
    n = len(pts)
    return abs(sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n))) / 2.0


def wall_segment(pts3):
    """Vertical plane outline -> ((x, z), (x, z)) floor-plan segment, or None if too short."""
    pts = [_xz(p) for p in pts3]
    if len(pts) < 2:
        return None
    cx = sum(p[0] for p in pts) / len(pts)
    cz = sum(p[1] for p in pts) / len(pts)
    sxx = sum((p[0] - cx) ** 2 for p in pts)
    szz = sum((p[1] - cz) ** 2 for p in pts)
    sxz = sum((p[0] - cx) * (p[1] - cz) for p in pts)
    ang = 0.5 * math.atan2(2 * sxz, sxx - szz)  # principal axis
    d = (math.cos(ang), math.sin(ang))
    proj = [(p[0] - cx) * d[0] + (p[1] - cz) * d[1] for p in pts]
    lo, hi = min(proj), max(proj)
    if hi - lo < MIN_WALL:
        return None
    return ((cx + lo * d[0], cz + lo * d[1]), (cx + hi * d[0], cz + hi * d[1]))


def walls_from(planes):
    out = []
    for pl in planes:
        if pl['align'] == 'v':
            seg = wall_segment(pl['pts'])
            if seg:
                out.append({'id': pl['id'], 'a': seg[0], 'b': seg[1],
                            'len': math.hypot(seg[1][0] - seg[0][0], seg[1][1] - seg[0][1])})
    return out


def dominant_angle(walls, floor_pts=()):
    """Room orientation (radians, in [-pi/4, pi/4)): walls first, else the floor's principal axis."""
    sx = sy = 0.0
    for w in walls:
        a = math.atan2(w['b'][1] - w['a'][1], w['b'][0] - w['a'][0])
        sx += w['len'] * math.cos(4 * a)
        sy += w['len'] * math.sin(4 * a)
    if sx == 0 and sy == 0 and len(floor_pts) >= 3:
        seg = wall_segment([(p[0], 0, p[1]) for p in floor_pts])
        if seg:
            a = math.atan2(seg[1][1] - seg[0][1], seg[1][0] - seg[0][0])
            sx, sy = math.cos(4 * a), math.sin(4 * a)
    if sx == 0 and sy == 0:
        return 0.0
    return math.atan2(sy, sx) / 4.0


def _levels(planes):
    """(floor_y, ceiling_y or None, floor polygons in xz)."""
    hs = []
    for pl in planes:
        if pl['align'] == 'h' and len(pl['pts']) >= 3:
            y = sum(p[1] for p in pl['pts']) / len(pl['pts'])
            hs.append((y, [_xz(p) for p in pl['pts']]))
    if not hs:
        return None, None, []
    hs.sort(key=lambda t: t[0])
    floor_y = hs[0][0]
    floors = [poly for y, poly in hs if abs(y - floor_y) < 0.15]
    ceil = [y for y, _ in hs if y - floor_y > 1.8]
    return floor_y, (max(ceil) if ceil else None), floors


AIM_MAX = 10.0     # m: farther aim points are too imprecise to mark


def aim_point(pos, fwd, floor_y=None, hit=None):
    """Where the crosshair points: (point (x, y, z) or None, how it was found or why not).

    pos, fwd: camera position and unit view direction in world space. With a known
    floor height the ray is intersected with the floor plane (exact, needs nothing in
    view); otherwise ARKit's hit-test distance along the ray is used, if it has one."""
    if floor_y is not None:
        if fwd[1] > -0.05:
            return None, 'aim lower, at the floor'
        t = (floor_y - pos[1]) / fwd[1]
        if 0.1 < t <= AIM_MAX:
            return (pos[0] + t * fwd[0], floor_y, pos[2] + t * fwd[2]), 'floor'
        return None, 'too far away (%.0f m)' % t if t > AIM_MAX else 'aim at the floor'
    if hit:
        d, kind = hit
        if 0.1 < d <= AIM_MAX:
            return (pos[0] + d * fwd[0], pos[1] + d * fwd[1], pos[2] + d * fwd[2]), kind
    return None, 'floor not found yet: point at the floor and move slowly'


def corner_planes(corners, floor_y, closed=None):
    """Marked floor corners [(x, z), ...] -> vertical 'planes' between consecutive corners.

    Three corners are two walls of the room; from four on, the last corner joins the
    first (a fourth corner closes a rectangle, more make any polygon)."""
    y = floor_y if floor_y is not None else 0.0
    pairs = list(zip(corners, corners[1:]))
    if closed if closed is not None else len(corners) >= 4:
        pairs.append((corners[-1], corners[0]))
    return [{'id': 'corner%d' % i, 'align': 'v', 'src': 'corners',
             'pts': [(a[0], y, a[1]), (b[0], y, b[1]), (b[0], y + 1.0, b[1]), (a[0], y + 1.0, a[1])]}
            for i, (a, b) in enumerate(pairs)]


def build_room(planes, floor_y=None):
    """Room description in its own frame, or None if nothing usable was detected.

    floor_y: the floor height remembered from earlier in the scan (ARKit drops and
    merges planes), used for the ceiling height when no floor plane is in the list."""
    walls = walls_from(planes)
    seen_floor, ceil_y, floors = _levels(planes)
    floor_y = min(y for y in (seen_floor, floor_y) if y is not None) if (seen_floor, floor_y) != (None, None) else None
    if ceil_y is not None and floor_y is not None and ceil_y - floor_y < 1.8:
        ceil_y = None
    floor_pts = [p for poly in floors for p in poly]
    if not walls and len(floor_pts) < 3:
        return None
    theta = dominant_angle(walls, floor_pts)
    rw = [dict(w, a=rot(w['a'], -theta), b=rot(w['b'], -theta)) for w in walls]
    rf = [[rot(p, -theta) for p in poly] for poly in floors]
    xs = [x for w in rw for x in (w['a'][0], w['b'][0])] + [p[0] for poly in rf for p in poly]
    zs = [z for w in rw for z in (w['a'][1], w['b'][1])] + [p[1] for poly in rf for p in poly]
    ox, oz = min(xs), min(zs)
    width, depth = max(xs) - ox, max(zs) - oz
    walls_out, sides = [], {'N': 'unknown', 'S': 'unknown', 'W': 'unknown', 'E': 'unknown'}
    for w in rw:
        a, b = (w['a'][0] - ox, w['a'][1] - oz), (w['b'][0] - ox, w['b'][1] - oz)
        horiz = abs(b[0] - a[0]) >= abs(b[1] - a[1])
        off = (a[1] + b[1]) / 2 if horiz else (a[0] + b[0]) / 2
        span = depth if horiz else width
        side = ('N' if off < SIDE_TOL else 'S' if off > span - SIDE_TOL else None) if horiz else \
               ('W' if off < SIDE_TOL else 'E' if off > span - SIDE_TOL else None)
        if side:
            sides[side] = 'measured'
        walls_out.append({'id': w['id'], 'a': a, 'b': b, 'len': w['len'], 'side': side or 'inner',
                          'status': 'measured', 'src': 'corners' if w['id'].startswith('corner') else 'arkit'})
    floor_rf = [[(p[0] - ox, p[1] - oz) for p in poly] for poly in rf]
    for side in sides:
        if sides[side] == 'unknown' and floor_rf:
            edge = {'N': lambda p: p[1] < SIDE_TOL, 'S': lambda p: p[1] > depth - SIDE_TOL,
                    'W': lambda p: p[0] < SIDE_TOL, 'E': lambda p: p[0] > width - SIDE_TOL}[side]
            if any(edge(p) for poly in floor_rf for p in poly):
                sides[side] = 'estimated'  # floor reaches it, no wall seen
    marked = sum(1 for pl in planes if pl.get('src') == 'corners')
    if marked:
        for side in sides:
            if sides[side] == 'unknown':
                sides[side] = 'estimated'  # the marked corners lie on the outline: assumed rectangular
    planes_seen = len(walls) - marked
    source = ' + '.join(x for x in ('marked corners' if marked else '',
                                    'arkit planes' if (planes_seen or floors) else '') if x)
    return {'theta': theta, 'origin': (ox, oz), 'w': width, 'd': depth,
            'height': (ceil_y - floor_y) if (ceil_y is not None and floor_y is not None) else None,
            'floor_area': sum(poly_area(p) for p in floor_rf) if floor_rf else None,
            'walls': walls_out, 'floor': floor_rf, 'sides': sides, 'source': source or 'arkit planes'}


# ---- world <-> room ----
def make_transform(theta, ox, oz):
    return {'theta': theta, 'ox': ox, 'oz': oz}


def to_room(tf, x, z):
    """World (AR session) floor point -> room frame metres."""
    p = rot((x, z), -tf['theta'])
    return (p[0] - tf['ox'], p[1] - tf['oz'])


def cell_of(space, room_xy):
    c, r = int(room_xy[0] // space['cell']), int(room_xy[1] // space['cell'])
    if 0 <= c < space['cols'] and 0 <= r < space['rows']:
        return (c, r)
    return None


def pose_transform(x, z, fx, fz, cell_m):
    """Manual alignment: the user stands at the centre of cell A1 facing along row 1 (+x)."""
    theta = math.atan2(fz, fx)
    p = rot((x, z), -theta)
    return make_transform(theta, p[0] - cell_m / 2.0, p[1] - cell_m / 2.0)


# ---- registration of a new session against a stored room ----
def _axis_walls(walls):
    """Split room-frame walls into ('h', z offset, x0, x1) and ('v', x offset, z0, z1)."""
    out = []
    for w in walls:
        a, b = w['a'], w['b']
        if abs(b[0] - a[0]) >= abs(b[1] - a[1]):
            out.append(('h', (a[1] + b[1]) / 2, min(a[0], b[0]), max(a[0], b[0])))
        else:
            out.append(('v', (a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1])))
    return out


LINE_TOL = 0.25   # m: a re-detected wall within this of a saved wall's line is the same wall
EXTEND = 1.0      # m: saved walls are partial planes; the real wall may run this much further


def _anchors(room):
    """Saved measured walls as lines (orientation, offset, plausible extent)."""
    out = []
    for k, off, lo, hi in _axis_walls(room['walls']):
        span = room['w'] if k == 'h' else room['d']
        out.append((k, off, max(-0.2, lo - EXTEND), min(span + 0.2, hi + EXTEND)))
    return out


def _bounds(room, k):
    """Outline edges that were only estimated: walls may lie on or beyond them."""
    sides = room.get('sides', {})
    if k == 'h':
        return [(0.0, -1) for x in 'N' if sides.get(x) != 'measured'] + \
               [(room['d'], 1) for x in 'S' if sides.get(x) != 'measured']
    return [(0.0, -1) for x in 'W' if sides.get(x) != 'measured'] + \
           [(room['w'], 1) for x in 'E' if sides.get(x) != 'measured']


def _along(room, k):
    """Limits along a wall's direction: just past measured sides, well past estimated ones."""
    sides = room.get('sides', {})
    a, b, span = ('W', 'E', room['w']) if k == 'h' else ('N', 'S', room['d'])
    return (-(0.3 if sides.get(a) == 'measured' else 2.0), span + (0.3 if sides.get(b) == 'measured' else 2.0))


def _score(room, anchors, moved):
    """(confirmed, consistent, contradicted) wall length, and the axes fixed by confirmations.
    Per wall, piece by piece: the part lying on a saved wall's line and extent is confirmed;
    the rest is consistent while it stays inside the room (or runs past a side the first
    scan only estimated) and contradicted where it pokes through a measured side. A wall on
    or beyond an estimated edge is consistent but fixes nothing. Anything else contradicts."""
    conf = cons = contra = 0.0
    pins = set()
    for k, off, lo, hi in moved:
        length = hi - lo
        a0, a1 = _along(room, k)
        outside = max(0.0, a0 - lo) + max(0.0, hi - a1)  # pokes through a measured side
        best = 0.0
        for k2, off2, lo2, hi2 in anchors:
            if k2 == k and abs(off - off2) < LINE_TOL:
                best = max(best, max(0.0, min(hi, hi2) - max(lo, lo2)))
        if best > 0:
            conf += best
            contra += outside
            cons += max(0.0, length - best - outside)
            pins.add(k)
        elif any(0 <= (off - e) * sign <= 2.0 or abs(off - e) < LINE_TOL for e, sign in _bounds(room, k)):
            cons += max(0.0, length - outside)  # beyond a side the first scan only estimated
            contra += outside
        elif _inside(room, k, off):
            cons += max(0.0, length - outside)  # a wall the first scan never saw: furniture, a jog
            contra += outside
        else:
            contra += length                    # through a measured wall: impossible
    return conf, cons, contra, pins


def _inside(room, k, off):
    span = room['d'] if k == 'h' else room['w']
    return LINE_TOL < off < span - LINE_TOL


def register(room, planes):
    """Transform from a new AR session's world frame into the stored room frame.

    Returns {'tf', 'score', 'matched', 'confidence': 'good'|'ambiguous'|'poor', 'note'}."""
    new = walls_from(planes)
    stored = _axis_walls(room['walls'])
    if len(new) < 2 or not stored:
        return {'tf': None, 'candidates': [], 'score': 0, 'matched': len(new), 'confidence': 'poor',
                'note': 'Need at least two walls in view to align (found %d).' % len(new)}
    base = dominant_angle(new)
    total_len = sum(w['len'] for w in new)
    anchors = _anchors(room)
    poses = []
    for k in range(4):
        th = base + k * math.pi / 2
        moved0 = _axis_walls([dict(w, a=rot(w['a'], -th), b=rot(w['b'], -th)) for w in new])
        dxs, dzs = set(), set()
        for kk, off, lo, hi in moved0:
            for k2, off2, _, _ in anchors:
                if kk == k2:
                    (dzs if kk == 'h' else dxs).add(round(off - off2, 3))
            for e, _ in _bounds(room, kk):
                (dzs if kk == 'h' else dxs).add(round(off - e, 3))
        for dx in dxs or [0.0]:
            for dz in dzs or [0.0]:
                moved = [(kk, off - (dz if kk == 'h' else dx), lo - (dx if kk == 'h' else dz),
                          hi - (dx if kk == 'h' else dz)) for kk, off, lo, hi in moved0]
                c1, c2, c3, pins = _score(room, anchors, moved)
                poses.append((c1, c2, c3, pins, th, dx, dz))
    poses.sort(key=lambda r: (r[2], -r[0]))  # least contradicted, then most confirmed
    distinct = []
    for r in poses:
        if all(abs(((r[4] - q[4] + math.pi) % (2 * math.pi)) - math.pi) > 0.1 or
               math.hypot(r[5] - q[5], r[6] - q[6]) > 0.3 for q in distinct):
            distinct.append(r)
        if len(distinct) == 8:
            break
    tf = lambda q: make_transform(q[4], q[5], q[6])
    # The algorithm proposes, the person confirms: with two or three walls in view a wrong
    # placement can genuinely explain them as well as the right one (furniture planes, jogs,
    # symmetric rooms), so every result is shown as "you are at C4?" before it is used.
    consistent = [q for q in distinct if q[2] <= 0.15 * total_len and q[0] > 0]
    pinned = sorted([q for q in consistent if len(q[3]) == 2], key=lambda q: -q[0])
    out = {'matched': len(new), 'score': pinned[0][0] if pinned else 0}
    if not pinned:
        out.update(tf=None, candidates=[], confidence='poor', note=(
            'Position not fixed on both axes: look at a corner where two walls from the first scan meet, '
            'or align manually.' if consistent else 'Detected walls do not fit the saved room.'))
        return out
    best = pinned[0]
    rivals = [q for q in consistent if q is not best and q[0] > best[0] - max(0.8, 0.25 * best[0])]
    out.update(tf=tf(best), candidates=[tf(q) for q in pinned[:4]],
               confidence='ambiguous' if rivals else 'good',
               note=('%d placements fit similarly well: pick the one where you are standing.' % (1 + len(rivals))
                     if rivals else 'Best fit: %.1f m of wall on saved walls. Confirm where you are.' % best[0]))
    return out
