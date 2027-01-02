"""Stick-figure exercise animations for the fitness app.

A pose is hip position + torso angle + hand/foot targets; elbows and knees come from two-bone
inverse kinematics (or from explicit limb angles for moves like curls), so keyframes stay simple
and limbs keep their length. Keyframes are eased, optionally through a Catmull-Rom spline for
flowing moves; gaits (running, cycling, swimming…) are procedural. World units are metres,
y up, the floor at y = 0; figures mostly face right.

Registries:  ANIMS[skill node id] · ACT_ANIMS[activity key] · LIFT_ANIMS[lift name]
             for_activity(key) · for_lift(name) · for_entry(entry) · library()
draw(anim, t, W, H, …) renders frame t (seconds) into the current ui drawing context.
Pose maths is pure Python; only draw() needs ui.
"""
import math

TOR, NECK, HEAD = 0.52, 0.07, 0.11
UA, FA, TH, SH = 0.28, 0.31, 0.44, 0.44
ARM, LEG = UA + FA, TH + SH
BAR = 2.25          # pull-up bar height
PB = 1.15           # parallel bar / dip station height
PLATE = 0.225       # barbell plate radius
ANGLE_X = ('cl', 'rot')   # pose extras that are angles (interpolated the short way round)


def dv(a):
    r = math.radians(a)
    return math.cos(r), math.sin(r)


def add(p, a, l):
    c, s = dv(a)
    return (p[0] + c * l, p[1] + s * l)


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def mid(a, b):
    return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)


def ang(a, b):
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def P(hip, t, hands, feet, eb=(-1, -1), kb=(1, 1), head=0.0, grip=None, face=1, arm_ang=None, leg_ang=None,
      **extra):
    """hip (x, y); t = torso angle (hip→shoulder, degrees); hands / feet = [near, far] targets;
    eb / kb = elbow / knee bend side (+1 = counter-clockwise of the shoulder→hand line).
    face = +1 chest on the clockwise side of the spine (upright, facing right), −1 the other way.
    arm_ang / leg_ang = [(upper, lower), (upper, lower)] absolute limb angles instead of IK.
    extra = numbers / points that move with the pose (ball, club angle, fade …)."""
    p = {'hip': hip, 't': t, 'hands': list(hands), 'feet': list(feet), 'eb': eb, 'kb': kb, 'head': head,
         'face': face, 'x': dict(extra)}
    if arm_ang:
        p['arm_ang'] = [tuple(a) for a in arm_ang]
    if leg_ang:
        p['leg_ang'] = [tuple(a) for a in leg_ang]
    return p


def shoulder(p):
    return add(p['hip'], p['t'], TOR)


def body_from_feet(foot, ang_):
    """Straight body line from the feet at `ang_` degrees: (hip, torso angle)."""
    return add(foot, ang_, LEG), ang_


def _l(a, b, u):
    return a + (b - a) * u


def _lp(a, b, u):
    return (_l(a[0], b[0], u), _l(a[1], b[1], u))


def _mix(a, b, u):
    if isinstance(a, tuple):
        return _lp(a, b, u)
    return _l(a, b, u)


def lerp(p, q, u):
    dt = ((q['t'] - p['t'] + 180) % 360) - 180
    t = p['t'] + dt * u
    hip = _lp(p['hip'], q['hip'], u)
    if p.get('pivot') and p.get('pivot') == q.get('pivot'):
        hip = add(p['pivot'], t, LEG)      # rigid body turning about the feet (push-ups)
    r = {'hip': hip, 't': t, 'pivot': p.get('pivot'),
         'hands': [_lp(a, b, u) for a, b in zip(p['hands'], q['hands'])],
         'feet': [_lp(a, b, u) for a, b in zip(p['feet'], q['feet'])],
         'eb': q['eb'] if u > 0.5 else p['eb'], 'kb': q['kb'] if u > 0.5 else p['kb'],
         'head': _l(p['head'], q['head'], u), 'face': q.get('face', 1) if u > 0.5 else p.get('face', 1)}
    px, qx = p.get('x') or {}, q.get('x') or {}
    r['x'] = dict((k, _mix(px[k], qx[k], u) if k not in ANGLE_X else
                   px[k] + ((((qx[k] - px[k]) + 180) % 360) - 180) * u) for k in px if k in qx)
    for k in ('arm_ang', 'leg_ang'):
        if p.get(k) and q.get(k):
            r[k] = [_lp(a, b, u) for a, b in zip(p[k], q[k])]
        elif p.get(k) and u < 0.5 or q.get(k) and u >= 0.5:
            pass                           # one side IK, other FK: fall back to IK targets
    return r


def _cr(w, vals):
    return sum(a * b for a, b in zip(w, vals))


def spline(ps, u):
    """Catmull-Rom blend of four poses (p1 → p2 as u goes 0 → 1)."""
    w = (-0.5 * u ** 3 + u * u - 0.5 * u, 1.5 * u ** 3 - 2.5 * u * u + 1,
         -1.5 * u ** 3 + 2 * u * u + 0.5 * u, 0.5 * u ** 3 - 0.5 * u * u)
    base = lerp(ps[1], ps[2], 0.5 - 0.5 * math.cos(math.pi * u))   # discrete fields + fallbacks

    def pt(get):
        vs = [get(p) for p in ps]
        return (_cr(w, [v[0] for v in vs]), _cr(w, [v[1] for v in vs]))
    t1 = ps[1]['t']
    ts = [t1 + (((p['t'] - t1 + 180) % 360) - 180) for p in ps]
    base['t'] = _cr(w, ts)
    base['hip'] = pt(lambda p: p['hip'])
    base['hands'] = [pt(lambda p, i=i: p['hands'][i]) for i in range(2)]
    base['feet'] = [pt(lambda p, i=i: p['feet'][i]) for i in range(2)]
    base['head'] = _cr(w, [p['head'] for p in ps])
    for k in list(base['x']):
        if all(k in (p.get('x') or {}) for p in ps):
            v = [p['x'][k] for p in ps]
            base['x'][k] = (_cr(w, [a[0] for a in v]), _cr(w, [a[1] for a in v])) if isinstance(v[0], tuple) \
                else _cr(w, v)
    for k in ('arm_ang', 'leg_ang'):
        if all(p.get(k) for p in ps):
            base[k] = [(_cr(w, [p[k][i][0] for p in ps]), _cr(w, [p[k][i][1] for p in ps])) for i in range(2)]
    return base


class Anim(object):
    """Keyframed loop. keys = [(pose, hold s, move s to the next key[, phase label])]."""

    def __init__(self, props, keys, note='', muscles=(), smooth=False, view='side'):
        self.props = props          # static tuples or callables f(t, joints, pose) -> primitives
        self.keys = keys
        self.note = note
        self.muscles = list(muscles)
        self.smooth = smooth
        self.view = view
        self.period = sum(k[1] + k[2] for k in keys)

    def _seg(self, t):
        t = t % self.period if self.period else 0
        n = len(self.keys)
        for i, k in enumerate(self.keys):
            if t < k[1]:
                return i, None, 0.0
            t -= k[1]
            if t < k[2]:
                return i, (i + 1) % n, t / k[2]
            t -= k[2]
        return 0, None, 0.0

    def pose(self, t):
        i, j, u = self._seg(t)
        if j is None:
            return self.keys[i][0]
        if self.smooth and len(self.keys) > 2:
            n = len(self.keys)
            return spline([self.keys[(i + d) % n][0] for d in (-1, 0, 1, 2)], u)
        return lerp(self.keys[i][0], self.keys[j][0], 0.5 - 0.5 * math.cos(math.pi * u))

    def phase(self, t):
        """What the move is doing now: a key's label covers its hold and the move out of it;
        a (hold, move) pair labels the two separately."""
        i, j, u = self._seg(t)
        k = self.keys[i]
        lab = k[3] if len(k) > 3 else ''
        if isinstance(lab, tuple):
            return lab[0] if j is None else lab[1]
        return lab

    def samples(self, n=12):
        return [k[0] for k in self.keys]


class Proc(Anim):
    """Procedural loop: fn(u) -> pose for u in [0, 1)."""

    def __init__(self, props, fn, period, note='', muscles=(), labels=None, view='side'):
        Anim.__init__(self, props, [], note, muscles, view=view)
        self.fn = fn
        self.period = period
        self.labels = labels          # [(u_start, label), …]

    def pose(self, t):
        return self.fn((t % self.period) / self.period)

    def phase(self, t):
        if not self.labels:
            return ''
        u = (t % self.period) / self.period
        lab = self.labels[-1][1]
        for u0, l in self.labels:
            if u >= u0:
                lab = l
        return lab

    def samples(self, n=12):
        return [self.fn(i / float(n)) for i in range(n)]


def ik(a, b, l1, l2, sign):
    """Joint and end point of a two-bone limb from a towards b (straight if out of reach)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    d = math.hypot(dx, dy)
    base = math.atan2(dy, dx)
    if d >= l1 + l2 - 1e-6:
        j = (a[0] + math.cos(base) * l1, a[1] + math.sin(base) * l1)
        return j, (a[0] + math.cos(base) * (l1 + l2), a[1] + math.sin(base) * (l1 + l2))
    d = max(d, abs(l1 - l2) + 1e-4)
    c = (l1 * l1 + d * d - l2 * l2) / (2 * l1 * d)
    al = math.acos(max(-1.0, min(1.0, c)))
    a_ = base + sign * al
    j = (a[0] + math.cos(a_) * l1, a[1] + math.sin(a_) * l1)
    return j, b


def fk(a, a1, a2, l1, l2):
    j = add(a, a1, l1)
    return j, add(j, a2, l2)


def joints(p):
    """Skeleton points: hip, shoulder, neck, head centre, elbows/hands, knees/feet (near, far)."""
    hip = p['hip']
    sh = shoulder(p)
    neck = add(sh, p['t'] + p['head'], NECK)
    head = add(neck, p['t'] + p['head'], HEAD)
    if p.get('arm_ang'):
        arms = [fk(sh, a1, a2, UA, FA) for a1, a2 in p['arm_ang']]
    else:
        arms = [ik(sh, h, UA, FA, s) for h, s in zip(p['hands'], p['eb'])]
    if p.get('leg_ang'):
        legs = [fk(hip, a1, a2, TH, SH) for a1, a2 in p['leg_ang']]
    else:
        legs = [ik(hip, f, TH, SH, s) for f, s in zip(p['feet'], p['kb'])]
    return {'hip': hip, 'sh': sh, 'neck': neck, 'head': head, 'arms': arms, 'legs': legs}


# ---------------------------------------------------------------- building blocks
FLOOR = ('floor',)


def loop(*keys):
    return list(keys)


def pushup(hand, foot, top, bot, far_hand=None, props=(FLOOR,), tempo=(0.5, 0.9, 0.3, 0.9), note='', eb=-1):
    """Straight-body press: body angle `top` → `bot` with the hands fixed."""
    fh = far_hand or hand
    h1, t1 = body_from_feet(foot, top)
    h2, t2 = body_from_feet(foot, bot)
    a = P(h1, t1, [hand, fh], [foot, foot], eb=(eb, eb))
    b = P(h2, t2, [hand, fh], [foot, foot], eb=(eb, eb))
    a['pivot'] = b['pivot'] = foot
    return Anim(list(props), [(a, tempo[0], tempo[1], ('top', 'lower')), (b, tempo[2], tempo[3], ('bottom', 'press'))], note)


def hold(p, props, note='', breathe=0.015, period=1.6):
    """A static hold with a small breathing sway."""
    q = dict(p)
    q['hip'] = (p['hip'][0], p['hip'][1] + breathe)
    return Anim(props, [(p, 0.2, period / 2, 'hold, breathe'), (q, 0.2, period / 2, 'hold, breathe')], note)


def hang_pose(shy=BAR - ARM + 0.02, x=0.0, t=90, feet_fwd=0.06, one_arm=False, far=None, eb=(-1, -1), kb=(1, 1)):
    sh = (x, shy)
    hip = add(sh, t + 180, TOR)
    foot = (hip[0] + feet_fwd, hip[1] - LEG + 0.02)
    near = (0.0, BAR)
    farh = far if far is not None else ((0.0, BAR) if not one_arm else (hip[0] + 0.12, hip[1] + 0.15))
    return P(hip, t, [near, farh], [foot, (foot[0] - 0.03, foot[1])], eb=eb, kb=kb)


def pull(top_shy=BAR - 0.16, top_x=-0.05, tempo=(0.4, 0.9, 0.3, 1.0), one_arm=False, far_top=None,
         far_bot=None, note='', props=None, t_top=96):
    bot = hang_pose(one_arm=one_arm, far=far_bot)
    top = hang_pose(shy=top_shy, x=top_x, t=t_top, feet_fwd=0.18, one_arm=one_arm, far=far_top)
    return Anim(props or [('bar', 0.0, BAR)], [(bot, tempo[0], tempo[1], ('hang', 'pull')), (top, tempo[2], tempo[3], ('top', 'lower'))],
                note)


def stand(x=0.0, t=90, arms='down'):
    hip = (x, LEG - 0.01)
    sh = add(hip, t, TOR)
    if arms == 'down':
        hands = [(sh[0] + 0.03, sh[1] - ARM + 0.02)] * 2
    else:
        hands = [(sh[0] + ARM - 0.02, sh[1])] * 2
    return P(hip, t, hands, [(x, 0.0), (x - 0.02, 0.0)], eb=(1, 1))


def squat_pose(hip, t, feet, arms_fwd=True, kb=(1, 1), hands=None):
    sh = add(hip, t, TOR)
    h = hands or ([(sh[0] + ARM - 0.03, sh[1] - 0.02)] * 2 if arms_fwd else [(sh[0] + 0.02, sh[1] - ARM + 0.03)] * 2)
    return P(hip, t, h, feet, eb=(1, 1), kb=kb)


def lever(hip_x, shx, shy, t=0, legs='straight', far_legs=None, props=None):
    """Front lever family: hands on the bar, arms straight, body horizontal to the left."""
    sh = (shx, shy)
    hip = add(sh, t + 180, TOR)
    if legs == 'tuck':
        # thighs toward the chest (knee up-right of the hip), shins folded back
        f = (hip[0] - 0.03, hip[1] + 0.08)
        kb = (-1, -1)
    elif legs == 'adv':
        f = (hip[0] - 0.30, hip[1] - 0.30)
        kb = (1, 1)
    else:
        f = add(hip, t + 180, LEG)
        kb = (1, 1)
    ff = far_legs if far_legs is not None else f
    return P(hip, t, [(0.0, BAR), (0.0, BAR)], [f, ff], eb=(1, 1), kb=kb)


def planche_pose(legs, hand=(0.0, 0.0), lean=0.22, height=0.50):
    sh = (hand[0] + lean, hand[1] + height)
    hip = (sh[0] - TOR, sh[1] + 0.02)
    if legs == 'tuck':
        f = (hip[0] + 0.12, hip[1] - 0.05)
        kb = (-1, -1)
        hip = (sh[0] - TOR * 0.93, sh[1] + 0.12)
    elif legs == 'adv':
        f = (hip[0] - 0.30, hip[1] - 0.22)
        kb = (1, 1)
    else:
        f = (hip[0] - LEG, hip[1] + 0.02)
        kb = (1, 1)
    t = math.degrees(math.atan2(sh[1] - hip[1], sh[0] - hip[0]))
    return P(hip, t, [hand, hand], [f, (f[0] + (0.0 if legs != 'straddle' else 0.05), f[1] - (0.0 if legs != 'straddle' else 0.06))],
             eb=(1, 1), kb=kb)


def support_pose(x=0.0, lean=84, legs='bent', h=PB, hand=None):
    hand = hand or (x, h)
    sh = (hand[0] + 0.03, hand[1] + ARM - 0.02)
    hip = add(sh, lean + 180, TOR)
    if legs == 'bent':
        f = (hip[0] - 0.32, hip[1] - 0.30)
        kb = (1, 1)
    else:
        f = (hip[0] + 0.05, hip[1] - LEG + 0.01)
        kb = (1, 1)
    return P(hip, lean, [hand, hand], [f, f], eb=(-1, -1), kb=kb)


def dip_bottom(lean=68, h=PB, hand=None):
    hand = hand or (0.0, h)
    sh = (hand[0] + 0.08, hand[1] + 0.22)
    hip = add(sh, lean + 180, TOR)
    f = (hip[0] - 0.34, hip[1] - 0.28)
    return P(hip, lean, [hand, hand], [f, f], eb=(-1, -1), kb=(1, 1))


def hs_pose(sh, hip_dx=0.0, feet_dx=0.0, hand=(0.0, 0.0), eb=(-1, -1)):
    """Inverted: shoulder at `sh`, hips above (shifted hip_dx), straight legs up."""
    hip = (sh[0] + hip_dx, sh[1] + TOR)
    t = math.degrees(math.atan2(sh[1] - hip[1], sh[0] - hip[0]))
    f = (hip[0] + feet_dx, hip[1] + LEG)
    return P(hip, t, [hand, hand], [f, (f[0] - 0.02, f[1])], eb=eb, kb=(1, 1))


def sit_pose(legs, lean=90, hand_y=0.0, hip_y=0.07, props_bars=False):
    hip = (0.0, hip_y)
    sh = add(hip, lean, TOR)
    hand = (sh[0] + 0.02, hand_y)
    if legs == 'tuck':
        f = (hip[0] + 0.24, hip[1] + 0.02)
        kb = (1, 1)
    elif legs == 'one':
        f = (hip[0] + LEG, hip[1])
        kb = (1, 1)
    elif legs == 'v':
        f = add(hip, 48, LEG)
        kb = (1, 1)
    else:
        f = (hip[0] + LEG, hip[1] + 0.01)
        kb = (1, 1)
    far = f if legs != 'one' else (hip[0] + 0.24, hip[1] + 0.02)
    return P(hip, lean, [hand, hand], [f, far], eb=(-1, -1), kb=kb)


def flag_pose(legs, lift=0.0, pole_x=0.0):
    """Front view: top hand pulls high on the pole, bottom hand pushes; body out to the right."""
    top, bot = (pole_x, 1.95), (pole_x, 1.30)
    if legs == 'vertical':
        sh = (pole_x + 0.22, 1.62)
        hip = (sh[0] + 0.02, sh[1] + TOR)
        t = -88
        f = (hip[0] + 0.02, hip[1] + LEG)
        return P(hip, t, [top, bot], [f, f], eb=(1, -1), kb=(1, 1))
    sh = (pole_x + 0.24, 1.72 + lift)
    hip = (sh[0] + TOR, sh[1] + 0.02)
    t = 180 - math.degrees(math.atan2(0.02, TOR))
    if legs == 'tuck':
        f = (hip[0] - 0.10, hip[1] - 0.06)
        kb = (1, 1)
        ff = f
    elif legs == 'straddle':
        f = add(hip, 14, LEG)
        ff = add(hip, -14, LEG)
        kb = (1, 1)
    else:
        f = (hip[0] + LEG, hip[1] + 0.02)
        ff = f
        kb = (1, 1)
    return P(hip, t, [top, bot], [f, ff], eb=(-1, 1), kb=kb)


# ---------------------------------------------------------------- the animations
def _build():
    A = {}
    floor = [FLOOR]

    # pushing (floor, facing right: feet at x=0)
    A['push_up'] = pushup((1.31, 0.0), (0.0, 0.0), 24.5, 7.0, note='Body in one straight line, chest to the floor')
    A['incline_pu'] = pushup((1.12, 0.46), (0.0, 0.0), 46, 29, props=[FLOOR, ('box', 0.96, 1.42, 0.46)],
                             note='Hands on a bench: less of your weight to press')
    A['diamond'] = pushup((1.27, 0.0), (0.0, 0.0), 24.5, 7.0, note='Hands together under the chest, elbows in')
    A['archer_pu'] = pushup((1.31, 0.0), (0.0, 0.0), 24.5, 8.0, far_hand=(1.62, 0.0),
                            note='One arm bends, the other stays straight out wide')
    A['incline_oap'] = pushup((1.12, 0.46), (0.0, 0.0), 46, 30, far_hand=None,
                              props=[FLOOR, ('box', 0.96, 1.42, 0.46)], note='One hand on the bench, other behind your back')
    A['oap'] = pushup((1.31, 0.0), (0.0, 0.0), 24.5, 8.0, note='One hand; feet wide for balance')
    for k in ('incline_oap', 'oap'):
        for k_ in A[k].keys:
            p = k_[0]
            hip = p['hip']
            p['hands'][1] = (hip[0] + 0.06, hip[1] + 0.10)
            p['eb'] = (-1, 1)
    A['pp_pu'] = pushup((1.05, 0.0), (0.0, 0.0), 19.5, 6.5,
                        note='Hands back by the waist, shoulders lean far past them')

    # pike / handstand pushing
    k1 = P((0.42, 0.78), -60, [(1.02, 0.0)] * 2, [(0.0, 0.0)] * 2, eb=(1, 1), kb=(-1, -1))
    k2 = P((0.50, 0.70), -40, [(1.02, 0.0)] * 2, [(0.0, 0.0)] * 2, eb=(1, 1), kb=(-1, -1))
    A['pike_pu'] = Anim(floor, [(k1, 0.5, 1.0), (k2, 0.3, 1.0)], 'Hips high: head lowers in front of the hands')
    k1 = P((0.34, 1.06), -80, [(0.52, 0.0)] * 2, [(0.08, 0.50)] * 2, eb=(1, 1), kb=(-1, -1))
    k2 = P((0.42, 0.87), -70, [(0.52, 0.0)] * 2, [(0.08, 0.50)] * 2, eb=(1, 1), kb=(-1, -1))
    A['el_pike'] = Anim([FLOOR, ('box', -0.18, 0.28, 0.50)], [(k1, 0.5, 1.0), (k2, 0.3, 1.0)],
                        'Feet on a box: more weight over the hands')
    wall = ('wall', 0.32)
    top = hs_pose((0.05, ARM - 0.02), hip_dx=0.06, feet_dx=0.10)
    top2 = hs_pose((0.05, ARM - 0.02), hip_dx=0.08, feet_dx=0.10)
    A['wall_hs'] = Anim([FLOOR, wall], [(top, 0.3, 0.9), (top2, 0.3, 0.9)], 'Chest facing the wall, body straight')
    low = hs_pose((0.10, 0.24), hip_dx=0.07, feet_dx=0.08)
    A['hs_neg'] = Anim([FLOOR, wall], [(top, 0.5, 4.0), (low, 0.2, 0.6)], 'Lower slowly (4–5 s), reset, repeat')
    A['wall_hspu'] = Anim([FLOOR, wall], [(top, 0.4, 1.0), (low, 0.2, 1.0)], 'Head to the floor and press back up')
    f1 = hs_pose((0.0, ARM - 0.01), hip_dx=0.0, feet_dx=0.03)
    f2 = hs_pose((0.0, ARM - 0.01), hip_dx=0.02, feet_dx=-0.03)
    A['free_hs'] = Anim(floor, [(f1, 0.3, 1.1), (f2, 0.3, 1.1)], 'Balance with the fingers, everything stacked')
    fl = hs_pose((0.05, 0.24), hip_dx=-0.03, feet_dx=-0.02)
    A['hspu'] = Anim(floor, [(f1, 0.5, 1.1), (fl, 0.2, 1.1)], 'Freestanding: keep the stack as you lower')

    # core / floor holds
    sh = add(body_from_feet((0.0, 0.0), 12.4)[0], 12.4, TOR)
    pl = P(body_from_feet((0.0, 0.0), 12.4)[0], 12.4, [(sh[0] + 0.28, 0.02)] * 2, [(0, 0)] * 2, eb=(-1, -1))
    A['plank'] = hold(pl, floor, 'Forearms down, one straight line', breathe=0.012)
    hip = (0.0, 0.10)
    sh = add(hip, 166, TOR)
    hol = P(hip, 166, [add(sh, 172, ARM)] * 2, [add(hip, 13, LEG)] * 2, eb=(1, 1), kb=(1, 1), head=-8)
    hol2 = P(hip, 164, [add(add(hip, 164, TOR), 170, ARM)] * 2, [add(hip, 15, LEG)] * 2, eb=(1, 1), kb=(1, 1), head=-8)
    A['hollow'] = Anim(floor, [(hol, 0.4, 0.8), (hol2, 0.4, 0.8)], 'Lower back glued to the floor')
    h0, t0 = body_from_feet((0.0, 0.0), 17)
    s0 = add(h0, t0, TOR)
    sp = P(h0, t0, [(s0[0] + 0.02, 0.03), add(s0, 95, ARM)], [(0, 0)] * 2, eb=(-1, 1))
    A['side_plank'] = hold(sp, floor, 'Side view: hips up, top arm to the sky', breathe=0.015)
    A['support'] = hold(support_pose(legs='bent'), [FLOOR, ('pbar', 0.0, PB)], 'Straight arms, shoulders pushed down')
    A['tuck_lsit'] = hold(sit_pose('tuck', hip_y=0.10), floor, 'Push the floor away, knees to the chest')
    A['one_leg_lsit'] = hold(sit_pose('one', hip_y=0.10), floor, 'One leg straight out, swap each set')
    A['lsit'] = hold(sit_pose('straight', hip_y=0.10), floor, 'Legs straight at hip height')
    A['vsit'] = hold(sit_pose('v', lean=100, hip_y=0.12), floor, 'Lean back, lift the legs above level')

    # legs
    up = stand(arms='fwd')
    dn = squat_pose((-0.30, 0.40), 58, [(0.0, 0.0), (-0.02, 0.0)])
    A['squat'] = Anim(floor, [(up, 0.3, 0.9), (dn, 0.2, 0.9)], 'Hips below the knees, heels down')
    a = P((0.0, 0.84), 90, [(0.05, 0.58)] * 2, [(0.38, 0.0), (-0.46, 0.04)], eb=(1, 1), kb=(1, -1))
    b = P((-0.02, 0.44), 90, [(0.03, 0.30)] * 2, [(0.38, 0.0), (-0.46, 0.04)], eb=(1, 1), kb=(1, -1))
    A['split_sq'] = Anim(floor, [(a, 0.3, 1.0), (b, 0.2, 1.0)], 'Back knee down to the floor')
    box = ('box', -0.62, -0.20, 0.45)
    a = squat_pose((0.0, 0.86), 88, [(0.0, 0.0), (0.55, 0.30)], arms_fwd=True)
    b = squat_pose((-0.34, 0.50), 64, [(0.0, 0.0), (0.50, 0.42)], arms_fwd=True)
    A['box_pistol'] = Anim([FLOOR, box], [(a, 0.3, 1.2), (b, 0.5, 1.2)], 'Sit back to the box on one leg')
    pole = ('pole', 0.62, 0.0, 1.9)
    a = squat_pose((0.0, 0.86), 88, [(0.0, 0.0), (0.55, 0.30)], hands=[(0.62, 1.05)] * 2)
    b = squat_pose((-0.26, 0.30), 60, [(0.0, 0.0), (0.66, 0.30)], hands=[(0.62, 0.78)] * 2)
    A['assist_pistol'] = Anim([FLOOR, pole], [(a, 0.3, 1.3), (b, 0.3, 1.3)], 'Hold a post lightly, one leg does the work')
    a = squat_pose((0.0, 0.86), 88, [(0.0, 0.0), (0.55, 0.30)])
    b = squat_pose((-0.24, 0.27), 54, [(0.0, 0.0), (0.70, 0.27)])
    A['pistol'] = Anim(floor, [(a, 0.3, 1.3), (b, 0.3, 1.3)], 'All the way down, free leg straight ahead')
    a = P((0.0, 0.86), 88, [(-0.36, 0.64)] * 2, [(0.0, 0.0), (-0.34, 0.60)], eb=(-1, -1), kb=(1, -1))
    b = P((-0.10, 0.44), 62, [(-0.36, 0.20)] * 2, [(0.0, 0.0), (-0.40, 0.18)], eb=(-1, -1), kb=(1, -1))
    A['shrimp'] = Anim(floor, [(a, 0.3, 1.3), (b, 0.3, 1.3)], 'Hold the back foot, knee touches the floor')

    # pulling
    barp = [('bar', 0.0, BAR)]
    hang = hang_pose()
    hang2 = hang_pose(feet_fwd=0.02)
    A['dead_hang'] = Anim(barp, [(hang, 0.5, 1.2), (hang2, 0.5, 1.2)], 'Full grip, arms straight, relax the legs')
    act = hang_pose(shy=BAR - ARM + 0.09)
    A['scap_pull'] = Anim(barp, [(hang, 0.4, 0.7), (act, 0.5, 0.7)], 'Arms stay straight: only the shoulders pull down')
    top = hang_pose(shy=BAR - 0.16, x=-0.05, t=96, feet_fwd=0.18)
    A['neg_pull'] = Anim(barp, [(top, 0.5, 5.0), (hang, 0.3, 0.7)], 'Start at the top, lower over 5 seconds')
    A['pull_up'] = pull(note='Dead hang to chin over the bar')
    A['pull_up12'] = pull(tempo=(0.25, 0.8, 0.2, 0.8), note='Same strict rep, twelve of them')
    A['c2b'] = pull(top_shy=BAR - 0.02, top_x=-0.16, t_top=104, note='Pull until the bar touches the chest')
    hp = hang_pose(shy=BAR + 0.18, x=0.10, t=82, feet_fwd=0.0, eb=(1, 1))
    A['high_pull'] = Anim(barp, [(hang, 0.6, 0.45), (hp, 0.15, 0.9)], 'Explode: bar to the waist')
    A['archer_pull'] = pull(top_x=-0.02, far_top=(0.62, BAR), far_bot=(0.34, BAR),
                            note='Pull to one hand, the other arm slides out straight')
    towel = ('towel', -0.02, BAR, 1.86)
    A['oapu_assist'] = pull(one_arm=True, far_bot=(-0.02, 1.86), far_top=(-0.02, 1.86),
                            props=[('bar', 0.0, BAR), towel], note='Second hand low on a towel, helping a little')
    A['oapu_neg'] = Anim(barp, [(hang_pose(shy=BAR - 0.16, x=-0.05, t=96, feet_fwd=0.18, one_arm=True), 0.5, 5.0),
                               (hang_pose(one_arm=True), 0.3, 0.7)], 'One arm, lower over 5 seconds')
    A['oapu'] = pull(one_arm=True, note='Dead hang to chin over bar on one arm')

    # dips / muscle-up
    pb = [FLOOR, ('pbar', 0.0, PB)]
    A['dip'] = Anim(pb, [(support_pose(), 0.4, 1.0), (dip_bottom(), 0.2, 1.0)], 'Shoulders below the elbows, then lock out')
    sb = [FLOOR, ('bar', 0.0, PB)]
    A['sb_dip'] = Anim(sb, [(support_pose(lean=80, hand=(0.0, PB)), 0.4, 1.0), (dip_bottom(lean=58, hand=(0.0, PB)), 0.2, 1.0)],
                       'Lean over the bar, elbows back')
    low = hang_pose(feet_fwd=0.1)
    pull_hi = hang_pose(shy=BAR - 0.05, x=-0.22, t=110, feet_fwd=0.35)
    trans = P((-0.05, BAR - 0.05), 60, [(0.0, BAR)] * 2, [(-0.15, BAR - 0.9), (-0.15, BAR - 0.9)], eb=(-1, -1))
    trans['hip'] = (-0.12, BAR - 0.14)
    bottom_dip = dip_bottom(lean=62, hand=(0.0, BAR))
    topmu = support_pose(lean=86, legs='straight', hand=(0.0, BAR))
    A['muscle_up'] = Anim([('bar', 0.0, BAR)], [(low, 0.5, 0.5), (pull_hi, 0.0, 0.35), (bottom_dip, 0.1, 0.6),
                                                  (topmu, 0.8, 1.2)], 'Pull hard, wrists over fast, press out')
    A['muscle_up5'] = Anim([('bar', 0.0, BAR)], [(low, 0.2, 0.45), (pull_hi, 0.0, 0.3), (bottom_dip, 0.05, 0.5),
                                                   (topmu, 0.3, 1.0)], 'Five clean muscle-ups in a row')
    A['neg_mu'] = Anim([('bar', 0.0, BAR)], [(topmu, 0.5, 1.5), (bottom_dip, 0.2, 1.8), (pull_hi, 0.2, 1.5),
                                               (low, 0.3, 1.0)], 'Start on top, lower slowly through the transition')

    # front lever (hands on the bar at x=0, body out to the left)
    sx, sy = -0.33, BAR - 0.48
    tuck = lever(None, sx, sy, legs='tuck')
    A['tuck_fl'] = Anim(barp, [(hang, 0.5, 1.0), (tuck, 2.0, 1.0)], 'Straight arms, back flat, knees to chest')
    adv = lever(None, sx, sy, legs='adv')
    A['adv_tuck_fl'] = Anim(barp, [(hang, 0.4, 1.0), (adv, 2.0, 1.0)], 'Flat back, hips at 90°')
    A['fl_raise'] = Anim(barp, [(hang, 0.2, 1.0), (tuck, 0.3, 1.0)], 'Raise from hang to tuck lever, arms straight')
    hip = add((sx, sy), 180, TOR)
    one = lever(None, sx, sy, legs='straight', far_legs=(hip[0] - 0.03, hip[1] + 0.08))
    one['kb'] = (1, -1)
    A['one_leg_fl'] = Anim(barp, [(hang, 0.4, 1.0), (one, 2.0, 1.0)], 'One leg straight, the other tucked')
    strad = lever(None, sx, sy, legs='straight', far_legs=add(hip, 190, LEG))
    A['straddle_fl'] = Anim(barp, [(hang, 0.4, 1.0), (strad, 2.0, 1.0)], 'Legs wide and straight (seen from the side)')
    full = lever(None, sx, sy, legs='straight')
    A['front_lever'] = Anim(barp, [(hang, 0.4, 1.0), (full, 2.0, 1.0)], 'Shoulders to toes horizontal')

    # planche (hands at x=0)
    pre = P((-0.30, 0.18), 30, [(0.0, 0.0)] * 2, [(-0.52, 0.0)] * 2, eb=(1, 1), kb=(1, 1))
    frog = P((-0.20, 0.55), -20, [(0.0, 0.0)] * 2, [(-0.38, 0.28)] * 2, eb=(1, 1), kb=(1, 1))
    frog['hip'] = (-0.18, 0.62)
    frog['t'] = -28
    A['frog'] = Anim(floor, [(pre, 0.5, 1.0), (frog, 2.0, 0.8)], 'Knees on the elbows, lean until the feet float')
    A['tuck_pl'] = Anim(floor, [(pre, 0.5, 1.0), (planche_pose('tuck'), 2.0, 0.8)], 'Straight arms, rounded back, knees in')
    A['adv_tuck_pl'] = Anim(floor, [(pre, 0.5, 1.0), (planche_pose('adv'), 2.0, 0.8)], 'Back flat, hips level with shoulders')
    A['straddle_pl'] = Anim(floor, [(pre, 0.5, 1.0), (planche_pose('straddle'), 2.0, 0.8)], 'Legs wide, lean and protract')
    A['planche'] = Anim(floor, [(pre, 0.5, 1.0), (planche_pose('straight'), 2.0, 0.8)], 'Body parallel to the floor')

    # human flag (front view, pole at x = 0)
    fp = [FLOOR, ('pole', 0.0, 0.0, 2.3)]
    ground = P((0.30, 0.88), 92, [(0.0, 1.95), (0.0, 1.30)], [(0.40, 0.0), (0.44, 0.0)], eb=(-1, 1))
    A['vert_flag'] = Anim(fp, [(ground, 0.5, 1.0), (flag_pose('vertical'), 2.0, 1.0)],
                          'Hands wide on the pole; push the bottom, pull the top')
    A['tuck_flag'] = Anim(fp, [(ground, 0.5, 1.0), (flag_pose('tuck'), 2.0, 1.0)], 'Knees tucked, body sideways')
    A['straddle_flag'] = Anim(fp, [(ground, 0.5, 1.0), (flag_pose('straddle'), 2.0, 1.0)], 'Legs wide, body horizontal')
    A['flag'] = Anim(fp, [(ground, 0.5, 1.0), (flag_pose('straight'), 2.0, 1.0)], 'Legs together, horizontal')
    return A


ANIMS = _build()




# ---------------------------------------------------------------- props that move with the pose
def _u(t, anim):
    return (t % anim.period) / anim.period if anim.period else 0.0


def front(fn):
    """Mark a prop callable to be drawn over the figure."""
    fn.front = True
    return fn


def barbell(key=None):
    def f(t, j, p, anim):
        c = p['x'][key] if key else mid(j['arms'][0][1], j['arms'][1][1])
        return [('disc', c, PLATE, ('plate', 0.42)), ('ring', c, PLATE * 0.97, 0.018, 'prop2'),
                ('ring', c, PLATE * 0.7, 0.01, ('prop2', 0.6)), ('disc', c, 0.035, 'prop2')]
    return front(f)


def dumbbells(both=True, r=0.075):
    def f(t, j, p, anim):
        hs = [j['arms'][0][1], j['arms'][1][1]] if both else [j['arms'][0][1]]
        out = []
        for h in hs:
            out += [('disc', h, r, 'plate'), ('disc', h, r * 0.35, 'prop2')]
        return out
    return front(f)


def kettlebell():
    def f(t, j, p, anim):
        e, h = j['arms'][0]
        a = ang(e, h)
        c = add(h, a, 0.11)
        return [('ring', add(h, a, 0.03), 0.045, 0.02, 'plate'), ('disc', c, 0.1, 'plate')]
    return front(f)


def held(kind):
    """Racket / paddle / club / bat from the near hand, along the forearm turned by x['ra'] degrees
    (or at the absolute angle x['cl'] when given)."""
    def f(t, j, p, anim):
        e, h = j['arms'][0]
        x = p.get('x') or {}
        a = x['cl'] if 'cl' in x else ang(e, h) + x.get('ra', 0.0)
        if kind == 'racket':
            n = add(h, a, 0.30)
            c = add(h, a, 0.43)
            return [('line', h, n, 0.025, 'prop2'), ('ring', c, 0.13, 0.018, 'accent')]
        if kind == 'paddle':
            n = add(h, a, 0.13)
            return [('line', h, n, 0.03, 'prop2'), ('disc', add(h, a, 0.24), 0.11, 'accent')]
        if kind == 'club':
            tip = add(h, a, 1.0)
            return [('line', h, tip, 0.018, 'prop2'), ('line', tip, add(tip, a + 90, 0.07), 0.04, 'accent')]
        if kind == 'pole':
            return [('line', h, (h[0] + 0.12, 0.0), 0.02, 'prop2')]
        return []
    return front(f)


def ball(r=0.11, col='ball'):
    def f(t, j, p, anim):
        x = p.get('x') or {}
        if 'ball' not in x:
            return []
        a = max(0.0, min(1.0, x.get('ba', 1.0)))
        if a <= 0.02:
            return []
        return [('disc', x['ball'], r, (col, a))]
    return front(f)


def treadmill(spacing, speed_per_cycle, y=0.0, span=(-1.4, 1.4)):
    """Ground dashes sliding backwards: speed_per_cycle metres per loop (kept seamless)."""
    def f(t, j, p, anim):
        off = (_u(t, anim) * speed_per_cycle) % spacing
        out, x = [], span[1] + spacing - off
        while x > span[0]:
            out.append(('line', (x, y - 0.03), (x - spacing * 0.35, y - 0.03), 0.018, 'prop'))
            x -= spacing
        return out
    f.nobounds = True
    return f


# ---------------------------------------------------------------- procedural gaits
def gait(run=True, speed=1.0, pack=False, pole=False, lean=None):
    stride = 0.30 if run else 0.27
    lift = 0.26 if run else 0.09
    duty = 0.38 if run else 0.62
    base = 0.80 if run else 0.845
    lean_ = lean if lean is not None else (80 if run else 87)

    def fn(u):
        bob = (0.05 if run else 0.018) * (0.5 + 0.5 * math.cos(4 * math.pi * (u - (0.19 if run else 0.0))))
        hip = (0.0, base + bob - (0.025 if run else 0.0))
        feet = []
        for k in (0.0, 0.5):
            v = (u + k) % 1.0
            if v < duty:
                s = v / duty
                feet.append((stride * (1 - 2 * s), 0.0))
            else:
                s = (v - duty) / (1 - duty)
                fx = -stride + 2 * stride * (0.5 - 0.5 * math.cos(math.pi * s))
                fy = lift * math.sin(math.pi * s) ** (0.8 if run else 1.0)
                if run:                                    # heel kicks up behind early in the swing
                    fy += 0.16 * math.sin(math.pi * min(1.0, s * 1.6)) * (1 - s)
                feet.append((fx, fy))
        sh = add(hip, lean_, TOR)
        arms = []
        for k in (0.5, 0.0):
            a = -math.cos(2 * math.pi * (u + k))
            up = -90 + (42 if run else 24) * a
            fo = up + (95 if run else 22) + (10 * a if run else 0)
            arms.append((up, fo))
        p = P(hip, lean_, [sh, sh], feet, kb=(1, 1), arm_ang=arms, head=-3 if run else 0)
        return p
    cyc = 2 * stride / duty
    props = [FLOOR, treadmill(cyc / 3.0, cyc * speed)]
    return props, fn


def _hike_props():
    def f(t, j, p, anim):
        sh, hip = j['sh'], j['hip']
        a = p['t']
        back = add(mid(sh, hip), a + 90, 0.13)
        pts = [add(back, a, 0.22), add(back, a, -0.2), add(add(back, a, -0.2), a + 90, 0.13),
               add(add(back, a, 0.22), a + 90, 0.13)]
        return [('poly', pts, 'prop2')]
    return f


def mountains(t, j, p, anim):
    return [('poly', [(-1.6, 0.0), (-0.9, 1.1), (-0.4, 0.55), (0.3, 1.45), (1.0, 0.6), (1.6, 0.95), (1.6, 0.0)],
             'bgprop')]


mountains.nobounds = True


def bike(t, j, p, anim):
    u = _u(t, anim)
    out = []
    rear, frnt, crank = (-0.58, 0.34), (0.66, 0.34), (0.04, 0.33)
    seat, head_t = (-0.27, 0.93), (0.50, 0.90)
    for c in (rear, frnt):
        out.append(('ring', c, 0.33, 0.025, 'prop2'))
        for k in range(3):
            a = -360 * u * 2 + k * 60
            out.append(('line', add(c, a, 0.31), add(c, a + 180, 0.31), 0.006, 'prop'))
    out += [('line', rear, crank, 0.025, 'accent'), ('line', crank, seat, 0.028, 'accent'),
            ('line', seat, head_t, 0.028, 'accent'), ('line', rear, seat, 0.022, 'accent'),
            ('line', crank, head_t, 0.028, 'accent'), ('line', head_t, frnt, 0.028, 'accent'),
            ('line', head_t, (0.56, 1.03), 0.025, 'prop2'), ('line', (0.56, 1.03), (0.70, 1.03), 0.03, 'prop2'),
            ('line', (-0.38, 0.97), (-0.16, 0.97), 0.05, 'prop2')]
    a = -360 * u
    out += [('line', crank, add(crank, a, 0.17), 0.02, 'prop2'), ('disc', crank, 0.05, 'prop2')]
    return out


def _bike_fn(u):
    crank = (0.04, 0.33)
    a = -360 * u
    feet = [add(crank, a, 0.17), add(crank, a + 180, 0.17)]
    hip = (-0.27, 1.01)
    t = 38
    return P(hip, t, [(0.68, 1.06), (0.68, 1.06)], feet, eb=(1, 1), kb=(1, 1), head=20)


def _swim_fn(u):
    hip = (-0.55, -0.05 + 0.02 * math.sin(4 * math.pi * u))
    t = 2 + 3 * math.sin(2 * math.pi * u)
    sh = add(hip, t, TOR)
    hands = []
    for k in (0.0, 0.5):
        a = 100 - 360 * ((u + k) % 1.0)
        r = ARM * (0.97 if math.sin(math.radians(a)) > 0 else 0.86)
        hands.append(add(sh, a, r))
    feet = [add(hip, 180 + 4 * math.sin(4 * math.pi * u + k), LEG) for k in (0.0, math.pi)]
    feet = [(f[0], f[1] + 0.07 * math.sin(4 * math.pi * u + k)) for f, k in zip(feet, (0.0, math.pi))]
    return P(hip, t, hands, feet, eb=(1, 1), kb=(-1, -1), head=-6)


def water(t, j, p, anim):
    u = _u(t, anim)
    pts = [(-1.7, -0.7)]
    for i in range(0, 35):
        x = -1.7 + i * 0.1
        pts.append((x, 0.02 + 0.025 * math.sin(x * 6 + u * 2 * math.pi * 2)))
    pts.append((1.7, -0.7))
    return [('poly', pts, 'water')]


water.nobounds = True


def _rower_props():
    def f(t, j, p, anim):
        hx = mid(j['arms'][0][1], j['arms'][1][1])
        hip = j['hip']
        return [('line', (-0.75, 0.30), (0.75, 0.30), 0.04, 'prop2'), ('line', (-0.75, 0.30), (-0.75, 0.0), 0.03, 'prop'),
                ('line', (1.02, 0.5), (1.02, 0.0), 0.04, 'prop'), ('ring', (1.02, 0.55), 0.2, 0.03, 'prop2'),
                ('line', (0.60, 0.30), (0.70, 0.55), 0.05, 'prop2'), ('line', (0.9, 0.62), hx, 0.008, 'accent'),
                ('line', (hip[0] - 0.14, hip[1] - 0.06), (hip[0] + 0.14, hip[1] - 0.06), 0.06, 'prop2')]
    return f


def _elliptical_fn(u):
    c = (0.08, 0.30)
    a = -360 * u
    feet = [(c[0] + 0.30 * math.cos(math.radians(a)), c[1] + 0.09 * math.sin(math.radians(a))),
            (c[0] + 0.30 * math.cos(math.radians(a + 180)), c[1] + 0.09 * math.sin(math.radians(a + 180)))]
    hip = (0.0, 1.05 + 0.02 * math.sin(math.radians(2 * a)))
    hands = [(0.40 + 0.14 * math.cos(math.radians(a + 180)), 1.22), (0.40 + 0.14 * math.cos(math.radians(a)), 1.22)]
    return P(hip, 86, hands, feet, eb=(-1, -1), kb=(1, 1))


def elliptical(t, j, p, anim):
    out = [('line', (-0.6, 0.06), (0.95, 0.06), 0.06, 'prop2'), ('line', (0.75, 0.06), (0.80, 1.35), 0.05, 'prop')]
    for k in (0, 1):
        h = j['arms'][k][1]
        f = j['legs'][k][1]
        col = 'prop2' if k == 0 else 'prop'
        out += [('line', h, (0.62, 0.55), 0.03, col), ('line', f, (0.62, 0.55), 0.025, col),
                ('line', (f[0] - 0.12, f[1] - 0.03), (f[0] + 0.14, f[1] - 0.03), 0.04, col)]
    return out


def _stairs_fn(u):
    feet = []
    for k in (0.0, 0.5):
        v = (u + k) % 1.0
        if v < 0.5:
            s = v / 0.5
            feet.append((0.14, 0.40 - 0.22 * s))
        else:
            s = (v - 0.5) / 0.5
            feet.append((0.14 - 0.10 * math.sin(math.pi * s), 0.18 + 0.22 * s + 0.12 * math.sin(math.pi * s)))
    hip = (0.0, 1.02 + 0.02 * math.cos(4 * math.pi * u))
    return P(hip, 84, [(0.42, 1.08), (0.42, 1.08)], feet, eb=(-1, -1), kb=(1, 1))


def stairs(t, j, p, anim):
    u = _u(t, anim)
    out = [('line', (0.42, 1.08), (0.60, 0.0), 0.03, 'prop'), ('line', (0.42, 1.08), (0.30, 1.08), 0.03, 'prop2'),
           ('line', (0.50, 0.0), (0.50, 0.14), 0.05, 'prop')]
    off = (u * 0.44) % 0.22
    for i in range(-1, 4):
        y = 0.18 + i * 0.22 - off
        if 0.12 <= y <= 0.66:
            out += [('line', (-0.04, y - 0.02), (0.36, y - 0.02), 0.035, 'prop2'),
                    ('line', (-0.04, y - 0.02), (-0.04, y - 0.2), 0.02, 'prop')]
    return out


def _rope_fn(u):
    hop = 0.08 * max(0.0, math.sin(2 * math.pi * u)) ** 1.5
    hip = (0.0, LEG - 0.04 + hop)
    feet = [(0.05, hop), (0.02, hop)]
    a = math.radians(-360 * u)
    hands = [(0.20 + 0.04 * math.cos(a), 0.90 + hop + 0.04 * math.sin(a)),
             (0.16 + 0.04 * math.cos(a), 0.90 + hop + 0.04 * math.sin(a))]
    p = P(hip, 88, hands, feet, eb=(-1, -1), kb=(1, 1))
    p['x']['rope'] = u
    return p


def rope(t, j, p, anim):
    """The loop seen from the side: an arc round the body from the hands to the rope's far point,
    which travels over the head from behind, then under the feet."""
    u = p['x'].get('rope', 0.0)
    h = j['arms'][0][1]
    c = (j['hip'][0] + 0.02, 0.98)
    rx, ry = 0.36, 1.02
    a0 = math.atan2((h[1] - c[1]) / ry, (h[0] - c[0]) / rx)
    tip = -2 * math.pi * u
    d = ((tip - a0 + math.pi) % (2 * math.pi)) - math.pi
    pts = [h]
    for i in range(1, 17):
        a = a0 + d * i / 16.0
        pts.append((c[0] + rx * math.cos(a), max(-0.01, c[1] + ry * math.sin(a))))
    return [('line', pts[i], pts[i + 1], 0.012, 'accent') for i in range(len(pts) - 1)]


def _jacks_fn(u):
    s = 0.5 - 0.5 * math.cos(2 * math.pi * u)
    hop = 0.07 * math.sin(math.pi * ((2 * u) % 1.0))
    hip = (0.0, LEG - 0.02 + hop)
    sh = add(hip, 90, TOR)
    spread = 0.08 + 0.24 * s
    feet = [(spread, hop), (-spread, hop)]
    a = -75 + 235 * s
    hands = [add(sh, a, ARM - 0.02), add(sh, 180 - a, ARM - 0.02)]
    return P(hip, 90, hands, feet, eb=(-1, 1), kb=(1, -1))


def _climb_fn(u):
    s = 0.5 - 0.5 * math.cos(2 * math.pi * u)
    hip = (0.02, 0.95 + 0.10 * s)
    t = 80
    hands = [(0.34, 1.95 - 0.35 * s + 0.15), (0.34, 1.55 + 0.35 * s + 0.15)]
    feet = [(0.30, 0.45 + 0.25 * (1 - s)), (0.30, 0.45 + 0.25 * s)]
    return P(hip, t, hands, feet, eb=(-1, -1), kb=(1, 1), head=10)


def climb_wall(t, j, p, anim):
    u = _u(t, anim)
    out = [('poly', [(0.40, -0.1), (0.40, 2.6), (0.55, 2.6), (0.55, -0.1)], 'prop')]
    off = (u * 0.5) % 0.5
    cols = ['accent', 'ball', 'prop2']
    for i in range(-1, 7):
        y = i * 0.40 + 0.15 - off * 0.8
        if -0.05 < y < 2.55:
            out.append(('disc', (0.38, y), 0.045, cols[i % 3]))
    return out


def _legswing_fn(u):
    a = -90 + 48 * math.sin(2 * math.pi * u)
    hip = (0.0, LEG - 0.01)
    p = P(hip, 90, [(0.34, 1.05), (0.34, 1.05)], [add(hip, a, LEG), (-0.02, 0.0)], eb=(1, 1), kb=(1, 1))
    return p


def _hundred_fn(u):
    hip = (0.0, 0.08)
    t = 24
    sh = add(hip, t, TOR)
    pump = 0.05 * math.sin(2 * math.pi * u * 2)
    hands = [(sh[0] - 0.52, sh[1] - 0.06 + pump), (sh[0] - 0.52, sh[1] - 0.06 + pump)]
    feet = [add(hip, 140, LEG), add(hip, 140, LEG)]
    return P(hip, t, hands, feet, eb=(1, 1), kb=(1, 1), face=-1, head=8)


def roller(t, j, p, anim):
    x = p['x'].get('roll', -0.40)
    a = p['x'].get('rot', 0.0)
    c = (x, 0.085)
    return [('disc', c, 0.085, 'accent'), ('line', add(c, a, 0.07), add(c, a + 180, 0.07), 0.01, 'prop')]


# ---------------------------------------------------------------- scenery
def net(t, j, p, anim):
    return [('line', (0.90, 0.0), (0.90, 2.24), 0.03, 'prop'), ('poly', [(0.88, 1.24), (0.88, 2.24), (0.92, 2.24),
                                                                        (0.92, 1.24)], 'prop2')]


def hoop(t, j, p, anim):
    return [('line', (1.85, 0.0), (1.85, 3.3), 0.05, 'prop'), ('line', (1.80, 2.9), (1.80, 3.45), 0.03, 'prop2'),
            ('line', (1.42, 3.05), (1.80, 3.05), 0.025, 'ball')]


def court_net(t, j, p, anim):
    return [('line', (1.35, 0.0), (1.35, 0.91), 0.025, 'prop'), ('line', (1.33, 0.91), (1.37, 0.91), 0.04, 'prop2')]


def goal(t, j, p, anim):
    return [('line', (1.55, 0.0), (1.55, 1.3), 0.04, 'prop2'), ('line', (1.55, 1.3), (1.85, 1.3), 0.04, 'prop2')]


def _stand_hands(sh, dx=0.03):
    return [(sh[0] + dx, sh[1] - ARM + 0.02), (sh[0] + dx - 0.02, sh[1] - ARM + 0.02)]


def st(x=0.0, t=90, hands=None, feet=None, hip_y=None, **kw):
    """Standing pose builder."""
    hip = (x, hip_y if hip_y is not None else LEG - 0.01)
    sh = add(hip, t, TOR)
    return P(hip, t, hands or _stand_hands(sh), feet or [(x + 0.02, 0.0), (x - 0.02, 0.0)], **kw)


def _shp(hip, t):
    return add(hip, t, TOR)


# ---------------------------------------------------------------- activities
def _build_acts():
    A = {}
    props, fn = gait(run=True)
    A['run'] = Proc(props, fn, 0.72, 'Tall posture, land under the hips, arms swing front to back',
                    ['quads', 'hams', 'glutes', 'calves', 'heart'])
    props, fn = gait(run=False)
    A['walk'] = Proc(props, fn, 1.1, 'Heel to toe, relaxed arm swing', ['quads', 'glutes', 'calves', 'heart'])
    props, fn = gait(run=False, lean=84)
    A['hike'] = Proc([mountains] + props + [_hike_props(), held('pole')], fn, 1.25,
                     'Steady steps, pack snug, poles for the climbs', ['quads', 'glutes', 'calves', 'heart'])
    props, fn = gait(run=True, speed=0.8)
    A['sport'] = Proc(props, fn, 0.85, 'Any other sport: stay light on your feet', ['legs', 'heart'])
    A['cycle'] = Proc([FLOOR, treadmill(0.7, 2.1), bike], _bike_fn, 0.9,
                      'Push through the whole circle, knees track over the pedals',
                      ['quads', 'glutes', 'calves', 'heart'], labels=[(0.0, 'push down'), (0.5, 'other leg')])
    A['swim'] = Proc([front(water)], _swim_fn, 1.5, 'Long reach, pull under the body, steady flutter kick',
                     ['lats', 'shoulders', 'core', 'heart'])
    # row
    fp = (0.62, 0.42)
    catch = P((0.12, 0.40), 62, [(0.90, 0.62)] * 2, [fp, fp], eb=(1, 1), kb=(1, 1))
    legs = P((-0.20, 0.40), 74, [(0.60, 0.70)] * 2, [fp, fp], eb=(1, 1), kb=(1, 1))
    fin = P((-0.26, 0.40), 112, [(-0.26, 0.78)] * 2, [fp, fp], eb=(-1, -1), kb=(1, 1))
    rec = P((-0.22, 0.40), 66, [(0.55, 0.66)] * 2, [fp, fp], eb=(1, 1), kb=(1, 1))
    A['row'] = Anim([FLOOR, _rower_props()], [(catch, 0.1, 0.45, ('catch', 'drive: legs')), (legs, 0.0, 0.45, 'drive: back, arms'),
                                             (fin, 0.15, 0.6, ('finish', 'recover: arms')), (rec, 0.0, 0.8, 'recover: slide in')],
                    'Legs, then back, then arms — reverse it on the way back', ['quads', 'glutes', 'back', 'biceps', 'heart'])
    A['elliptical'] = Proc([FLOOR, elliptical], _elliptical_fn, 1.2, 'Upright, push and pull the handles',
                           ['quads', 'glutes', 'shoulders', 'heart'])
    A['stairs'] = Proc([FLOOR, stairs], _stairs_fn, 1.3, 'Full step, stay tall, light hands on the rails',
                       ['quads', 'glutes', 'calves', 'heart'])
    A['rope'] = Proc([FLOOR, front(rope)], _rope_fn, 0.5, 'Small hops on the balls of the feet, wrists turn the rope',
                     ['calves', 'shoulders', 'heart'])
    A['cardio'] = Proc([FLOOR], _jacks_fn, 0.9, 'Jumping jacks (front view): arms and feet out together',
                       ['calves', 'shoulders', 'heart'], view='front')
    # HIIT: burpee
    s0 = st(hands=None)
    sq = squat_pose((-0.22, 0.42), 30, [(0.0, 0.0), (-0.02, 0.0)], hands=[(0.36, 0.0)] * 2)
    h1, t1 = body_from_feet((-0.92, 0.0), 24.5)
    pl = P(h1, t1, [(0.36, 0.0)] * 2, [(-0.92, 0.0)] * 2, eb=(-1, -1))
    jp = st(hip_y=LEG + 0.20, feet=[(0.02, 0.22), (-0.02, 0.22)])
    jp['hands'] = [add(_shp(jp['hip'], 90), 92, ARM)] * 2
    A['hiit'] = Anim([FLOOR], [(s0, 0.15, 0.35, 'squat down'), (sq, 0.0, 0.3, 'jump back'), (pl, 0.15, 0.3, ('plank', 'feet in')),
                              (sq, 0.0, 0.35, 'jump!'), (jp, 0.0, 0.35, 'land')],
                     'Burpee: squat, kick back to plank, feet in, jump', ['quads', 'chest', 'core', 'heart'])
    # mobility
    up = st()
    up['hands'] = [add(_shp(up['hip'], 90), 88, ARM)] * 2
    fold = P((-0.10, 0.86), -70, [(0.18, 0.02)] * 2, [(0.0, 0.0), (-0.02, 0.0)], head=-20)
    h1, t1 = body_from_feet((-1.0, 0.0), 24.5)
    plank = P(h1, t1, [(0.19, 0.0)] * 2, [(-1.0, 0.0)] * 2, eb=(-1, -1))
    dog = P((-0.52, 0.28), 38, [(0.19, 0.0)] * 2, [(-1.36, 0.02)] * 2, eb=(1, 1), head=25)
    down = P((-0.45, 0.88), -48, [(0.19, 0.0)] * 2, [(-0.95, 0.0)] * 2, eb=(1, 1), head=-10)
    A['yoga'] = Anim([FLOOR], [(up, 0.5, 0.9, ('reach up', 'fold, breathe out')), (fold, 0.4, 0.9, ('forward fold', 'step back')),
                              (plank, 0.3, 0.8, ('plank', 'lower, lift the chest')),
                              (dog, 0.6, 0.9, ('upward dog', 'hips up and back')),
                              (down, 0.8, 0.9, ('downward dog', 'walk in')), (fold, 0.3, 0.9, ('forward fold', 'rise up'))],
                     'Sun salutation: breathe in to reach, out to fold', ['hams', 'shoulders', 'core'], smooth=False)
    sit_up = P((0.0, 0.10), 92, [add(add((0.0, 0.10), 92, TOR), 85, ARM)] * 2, [(LEG, 0.05)] * 2)
    sit_fd = P((0.0, 0.10), 28, [(0.86, 0.10)] * 2, [(LEG, 0.05)] * 2, head=-10)
    A['stretch'] = Anim([FLOOR], [(sit_up, 0.6, 2.0, ('breathe in', 'fold, breathe out')), (sit_fd, 2.2, 1.6, ('hold the fold', 'rise, breathe in'))],
                        'Seated forward fold: long spine, reach for the toes', ['hams', 'back'])
    A['pilates'] = Proc([FLOOR], _hundred_fn, 1.0, 'The Hundred: legs up, head up, pump the arms',
                        ['core'])
    hip0 = (0.18, 0.27)
    r1 = P(hip0, 180, [(-0.60, 0.40), (-0.58, 0.40)], [(0.62, 0.0), (0.60, 0.0)], eb=(-1, -1), kb=(1, 1), face=1,
           roll=-0.30, rot=0.0)
    r2 = P((-0.05, 0.26), 180, [(-0.83, 0.39), (-0.81, 0.39)], [(0.62, 0.0), (0.60, 0.0)], eb=(-1, -1), kb=(1, 1),
           face=1, roll=-0.42, rot=130.0)
    A['roll'] = Anim([FLOOR, roller], [(r1, 0.2, 1.2, 'roll down the back'), (r2, 0.2, 1.2, 'roll back up')],
                     'Roller under the upper back, hips up, roll slowly', ['back'])
    A['mobdrill'] = Proc([FLOOR, ('pole', 0.34, 0.0, 1.9)], _legswing_fn, 1.4,
                         'Leg swings: hold on, swing front to back, stay tall', ['hips', 'hams', 'glutes'])
    # sports
    k0 = st(x=-0.55, t=86, feet=[(-0.72, 0.0), (-0.42, 0.0)], ball=(0.35, 0.11), ba=1.0)
    k1 = st(x=-0.08, t=82, feet=[(-0.50, 0.22), (0.12, 0.0)], ball=(0.35, 0.11), ba=1.0)
    k1['hands'] = [(-0.38, 1.05), (0.30, 1.0)]
    kc = st(x=0.0, t=80, feet=[(0.28, 0.10), (0.12, 0.0)], ball=(0.38, 0.11), ba=1.0)
    kc['hands'] = [(-0.30, 1.02), (0.36, 1.02)]
    k2 = st(x=0.05, t=78, feet=[(0.60, 0.48), (0.12, 0.0)], ball=(0.95, 0.42), ba=1.0)
    k2['hands'] = [(-0.35, 1.0), (0.35, 1.05)]
    k3 = st(x=0.10, t=84, feet=[(0.35, 0.05), (0.12, 0.0)], ball=(1.55, 0.75), ba=0.0)
    A['soccer'] = Anim([FLOOR, goal, ball(0.11)], [(k0, 0.3, 0.5, 'approach'), (k1, 0.0, 0.22, 'plant, swing'),
                                                  (kc, 0.0, 0.08, 'strike'), (k2, 0.05, 0.5, 'follow through'),
                                                  (k3, 0.3, 0.6, 'reset')],
                       'Plant beside the ball, strike with the laces', ['quads', 'hips', 'core', 'heart'])
    d1 = st(x=0.0, t=80, hip_y=0.80, feet=[(0.15, 0.0), (-0.18, 0.0)], ball=(0.42, 0.62), ba=1.0)
    d1['hands'] = [(0.38, 0.72), (0.0, 0.65)]
    d2 = st(x=0.0, t=80, hip_y=0.80, feet=[(0.15, 0.0), (-0.18, 0.0)], ball=(0.42, 0.11), ba=1.0)
    d2['hands'] = [(0.36, 0.58), (0.0, 0.65)]
    s1 = st(x=0.0, t=86, hip_y=0.72, feet=[(0.12, 0.0), (-0.10, 0.0)], ball=(0.20, 1.35), ba=1.0)
    s1['hands'] = [(0.18, 1.3), (0.14, 1.32)]
    s2 = st(x=0.0, t=90, hip_y=LEG + 0.30, feet=[(0.06, 0.30), (-0.04, 0.32)], ball=(0.30, 2.38), ba=1.0)
    s2['hands'] = [(0.28, 2.30), (0.22, 2.30)]
    s3 = st(x=0.0, t=90, hip_y=LEG + 0.22, feet=[(0.06, 0.22), (-0.04, 0.24)], ball=(1.60, 3.2), ba=1.0)
    s3['hands'] = [(0.45, 2.22), (0.40, 2.22)]
    s4 = st(x=0.0, t=90, ball=(1.61, 2.6), ba=0.0)
    A['basketball'] = Anim([FLOOR, hoop, ball(0.12)], [(d1, 0.0, 0.25, 'dribble'), (d2, 0.0, 0.25, 'dribble'),
                                                       (d1, 0.0, 0.3, 'gather'), (s1, 0.1, 0.35, 'jump'),
                                                       (s2, 0.05, 0.25, 'shoot'), (s3, 0.15, 0.5, 'land'),
                                                       (s4, 0.2, 0.5, 'reset')],
                           'Dribble, gather, jump shot — elbow under the ball', ['quads', 'calves', 'shoulders', 'heart'])
    v0 = st(x=-0.5, t=78, hip_y=0.72, feet=[(-0.35, 0.0), (-0.62, 0.0)], ball=(0.55, 3.2), ba=1.0)
    v0['hands'] = [(-0.95, 0.85), (-0.92, 0.88)]
    v1 = st(x=0.2, t=88, hip_y=LEG + 0.55, feet=[(0.18, 0.55), (0.12, 0.6)], ball=(0.6, 2.95), ba=1.0)
    v1['hands'] = [(0.0, 2.35), (0.55, 2.4)]
    v2 = st(x=0.25, t=80, hip_y=LEG + 0.50, feet=[(0.22, 0.5), (0.15, 0.55)], ball=(0.62, 2.70), ba=1.0)
    v2['hands'] = [(0.58, 2.62), (0.25, 1.6)]
    v3 = st(x=0.25, t=84, hip_y=0.78, feet=[(0.32, 0.0), (0.12, 0.0)], ball=(2.6, 0.15), ba=0.0)
    v3['hands'] = [(0.45, 0.9), (0.2, 1.0)]
    A['volleyball'] = Anim([FLOOR, net, ball(0.11)], [(v0, 0.2, 0.35, ('arms back', 'jump')), (v1, 0.0, 0.2, 'swing'),
                                                     (v2, 0.0, 0.35, 'land'), (v3, 0.3, 0.6, 'reset')],
                           'Spike: arms back, jump, high elbow, snap through the ball',
                           ['quads', 'calves', 'shoulders', 'core'])

    def swing(kind, lo=False):
        y0 = 0.75 if lo else 1.0
        base = dict(x=0.0, t=84, hip_y=0.80, feet=[(0.25, 0.0), (-0.25, 0.0)])
        a0 = st(ball=(1.9, y0 + 0.3), ba=0.0, cl=140.0, **base)
        a0['hands'] = [(0.10, 1.05), (0.24, 1.15)]
        a1 = st(ball=(1.25, y0 + 0.15), ba=1.0, cl=185.0, **base)
        a1['hands'] = [(-0.42, y0 + 0.08), (0.30, 1.15)]
        a1b = st(ball=(0.95, y0 + 0.05), ba=1.0, cl=250.0, **base)
        a1b['hands'] = [(-0.20, y0 - 0.12), (0.25, 1.1)]
        a2 = st(ball=(0.72, y0), ba=1.0, cl=5.0, **dict(base, x=0.05, t=86))
        a2['hands'] = [(0.36, y0), (0.05, 1.05)]
        a3 = st(ball=(1.9, y0 + 0.5), ba=0.0, cl=125.0, **dict(base, x=0.05, t=88, hip_y=0.82))
        a3['hands'] = [(0.02, y0 + 0.60), (-0.1, 1.2)]
        return [(a0, 0.25, 0.45, ('ready', 'take back')), (a1, 0.05, 0.22, 'drop the racket'), (a1b, 0.0, 0.12, 'swing'),
                (a2, 0.0, 0.25, 'follow through'), (a3, 0.35, 0.6, ('finish', 'recover'))]
    A['tennis'] = Anim([FLOOR, court_net, held('racket'), ball(0.045, 'ballalt')], swing('racket'),
                       'Forehand: turn, low to high, finish over the shoulder', ['shoulders', 'core', 'forearms'])
    A['pickleball'] = Anim([FLOOR, court_net, held('paddle'), ball(0.05, 'ballalt')], swing('paddle', lo=True),
                           'Soft hands, short swing, paddle out in front', ['shoulders', 'forearms', 'quads'])
    A['climb'] = Proc([climb_wall], _climb_fn, 2.4, 'Hips close to the wall, push with the legs',
                      ['lats', 'forearms', 'quads', 'core'])
    g = [(0.22, 1.45), (0.14, 1.45)]
    m0 = st(x=0.0, t=86, feet=[(0.28, 0.0), (-0.28, 0.0)], hip_y=0.82)
    m0['hands'] = g
    m1 = st(x=-0.05, t=92, feet=[(0.30, 0.55), (-0.28, 0.0)], hip_y=0.84)
    m1['hands'] = g
    m1['kb'] = (1, 1)
    m2 = st(x=-0.10, t=100, feet=[(0.88, 1.0), (-0.30, 0.0)], hip_y=0.86)
    m2['hands'] = [(0.18, 1.40), (0.08, 1.40)]
    A['martial'] = Anim([FLOOR], [(m0, 0.3, 0.3, ('guard', 'chamber')), (m1, 0.0, 0.18, 'kick!'), (m2, 0.25, 0.2, ('kick!', 'retract')),
                                 (m1, 0.0, 0.3, 'back to guard')],
                        'Front kick: knee up, snap the foot out, pull it back', ['quads', 'hips', 'core'])
    b0 = st(x=0.0, t=84, feet=[(0.28, 0.0), (-0.26, 0.0)], hip_y=0.82)
    b0['hands'] = [(0.24, 1.40), (0.16, 1.43)]
    b1 = st(x=0.04, t=82, feet=[(0.28, 0.0), (-0.26, 0.0)], hip_y=0.82)
    b1['hands'] = [(0.66, 1.40), (0.16, 1.43)]
    b2 = st(x=0.08, t=78, feet=[(0.28, 0.0), (-0.24, 0.02)], hip_y=0.81)
    b2['hands'] = [(0.22, 1.40), (0.70, 1.38)]
    A['boxing'] = Anim([FLOOR], [(b0, 0.15, 0.12, ('guard', 'jab')), (b1, 0.05, 0.15, ('jab', 'back to guard')), (b0, 0.1, 0.15, ('guard', 'cross')),
                                (b2, 0.05, 0.2, ('cross', 'back to guard')), (b0, 0.3, 0.2, 'guard')],
                       'Jab, cross: hands back to the chin each time', ['shoulders', 'core', 'calves', 'heart'])
    addr = st(x=-0.12, t=56, hip_y=0.82, feet=[(-0.05, 0.0), (-0.12, 0.0)], cl=-62.0, ball=(0.58, 0.04), ba=1.0)
    addr['hands'] = [(0.12, 0.62), (0.10, 0.63)]
    top = st(x=-0.12, t=62, hip_y=0.83, feet=[(-0.05, 0.0), (-0.12, 0.0)], cl=165.0, ball=(0.58, 0.04), ba=1.0)
    top['hands'] = [(-0.30, 1.35), (-0.30, 1.37)]
    imp = st(x=-0.10, t=58, hip_y=0.82, feet=[(-0.05, 0.0), (-0.12, 0.02)], cl=-64.0, ball=(0.58, 0.04), ba=1.0)
    imp['hands'] = [(0.14, 0.62), (0.12, 0.63)]
    thr = st(x=-0.08, t=66, hip_y=0.84, feet=[(-0.05, 0.0), (-0.12, 0.04)], cl=25.0, ball=(1.3, 0.6), ba=0.7)
    thr['hands'] = [(0.40, 0.95), (0.38, 0.96)]
    fin = st(x=-0.06, t=84, hip_y=0.86, feet=[(-0.05, 0.0), (-0.14, 0.06)], cl=155.0, ball=(2.2, 1.6), ba=0.0)
    fin['hands'] = [(0.02, 1.55), (0.0, 1.55)]
    A['golf'] = Anim([FLOOR, held('club'), ball(0.045, 'ballalt')],
                     [(addr, 0.4, 0.9, ('address', 'backswing')), (top, 0.2, 0.35, ('top', 'downswing')), (imp, 0.0, 0.12, 'impact'),
                      (thr, 0.0, 0.25, 'follow through'),
                      (fin, 0.6, 0.9, ('finish', 'reset'))],
                     'Slow back, turn through, finish tall', ['core', 'shoulders', 'glutes'])
    return A


# ---------------------------------------------------------------- strength lifts
def _build_lifts():
    L = {}

    def rack(p, dx=-0.06, dy=0.03):
        sh = shoulder(p)
        b = (sh[0] + dx, sh[1] + dy)
        p['hands'] = [(b[0] + 0.03, b[1] - 0.02), (b[0] + 0.01, b[1] - 0.02)]
        p['eb'] = (1, 1) if dx < 0 else (-1, -1)
        p['x']['bar'] = b
        return p
    up = rack(st(t=90))
    dn = rack(P((-0.30, 0.44), 50, [(0, 0)] * 2, [(0.0, 0.0), (-0.02, 0.0)]))
    L['Back squat'] = Anim([FLOOR, barbell('bar')], [(up, 0.4, 1.3, 'lower'), (dn, 0.15, 0.9, 'drive up')],
                           'Bar on the upper back, chest up, hips below the knees', ['quads', 'glutes', 'core'])
    up = rack(st(t=90), dx=0.12, dy=0.0)
    dn = rack(P((-0.24, 0.42), 68, [(0, 0)] * 2, [(0.0, 0.0), (-0.02, 0.0)]), dx=0.12, dy=0.0)
    for p in (up, dn):
        p['eb'] = (1, 1)
    L['Front squat'] = Anim([FLOOR, barbell('bar')], [(up, 0.4, 1.3, 'lower'), (dn, 0.15, 0.9, 'drive up')],
                            'Bar on the front of the shoulders, elbows high, torso upright', ['quads', 'glutes', 'core'])
    bench = ('box', -0.62, 0.30, 0.42)
    lie = (-0.36, 0.52)
    sh = add(lie, 0, TOR)
    top = P(lie, 0, [(sh[0] - 0.02, sh[1] + ARM - 0.01)] * 2, [(-0.72, 0.0), (-0.70, 0.0)], eb=(1, 1), kb=(1, 1),
            face=-1)
    bot = P(lie, 0, [(sh[0] - 0.09, sh[1] + 0.15)] * 2, [(-0.72, 0.0), (-0.70, 0.0)], eb=(1, 1), kb=(1, 1),
            face=-1)
    L['Bench press'] = Anim([FLOOR, bench, barbell()], [(top, 0.3, 1.2, 'lower'), (bot, 0.1, 0.8, 'press')],
                            'Shoulder blades pinched, bar to the lower chest', ['chest', 'triceps', 'shoulders'])
    hip = (-0.30, 0.56)
    t = 38
    sh = add(hip, t, TOR)
    itop = P(hip, t, [(sh[0] + 0.04, sh[1] + ARM - 0.01)] * 2, [(-0.62, 0.0), (-0.60, 0.0)], eb=(1, 1), kb=(1, 1),
             face=-1)
    ibot = P(hip, t, [(sh[0] - 0.02, sh[1] + 0.14)] * 2, [(-0.62, 0.0), (-0.60, 0.0)], eb=(1, 1), kb=(1, 1), face=-1)

    def incline(t_, j, p, anim):
        return [('poly', [(-0.50, 0.40), (0.20, 0.95), (0.27, 0.86), (-0.43, 0.32)], 'prop'),
                ('line', (-0.40, 0.36), (-0.40, 0.0), 0.04, 'prop'), ('line', (0.05, 0.75), (0.05, 0.0), 0.04, 'prop')]
    L['Incline bench press'] = Anim([FLOOR, incline, barbell()], [(itop, 0.3, 1.2, 'lower'), (ibot, 0.1, 0.8, 'press')],
                                    'Bench at ~30–45°, bar to the upper chest', ['chest', 'shoulders', 'triceps'])
    bar0 = (0.10, PLATE)
    lo = P((-0.30, 0.56), 30, [(bar0[0], bar0[1] + 0.02), (bar0[0] - 0.02, bar0[1] + 0.02)], [(0.02, 0.0), (0.0, 0.0)],
           eb=(1, 1), kb=(1, 1), head=20)
    hi = st(t=90)
    hi['hands'] = [(0.06, 0.82), (0.04, 0.82)]
    hi['eb'] = (1, 1)
    L['Deadlift'] = Anim([FLOOR, barbell()], [(lo, 0.4, 1.0, 'pull'), (hi, 0.4, 1.1, 'lower')],
                         'Flat back, bar close to the legs, push the floor away', ['hams', 'glutes', 'back', 'grip'])
    rlo = P((-0.26, 0.80), 18, [(0.26, 0.45), (0.24, 0.45)], [(0.02, 0.0), (0.0, 0.0)], eb=(1, 1), kb=(1, 1), head=25)
    L['Romanian deadlift'] = Anim([FLOOR, barbell()], [(hi, 0.3, 1.4, 'hinge back'), (rlo, 0.2, 1.0, 'hips through')],
                                  'Soft knees, push the hips back, feel the hamstrings', ['hams', 'glutes', 'back'])
    o = st(t=90)
    sh = shoulder(o)
    o['hands'] = [(sh[0] + 0.12, sh[1] - 0.02)] * 2
    o['eb'] = (-1, -1)
    o2 = st(t=90)
    o2['hands'] = [(sh[0] - 0.01, sh[1] + ARM - 0.01)] * 2
    L['Overhead press'] = Anim([FLOOR, barbell()], [(o, 0.3, 0.9, 'press'), (o2, 0.3, 1.2, 'lower')],
                               'Squeeze glutes, press straight up, head through at the top',
                               ['shoulders', 'triceps', 'core'])
    hip = (-0.22, 0.80)
    sh = add(hip, 24, TOR)
    r1 = P(hip, 24, [(sh[0] + 0.02, sh[1] - ARM + 0.02)] * 2, [(0.05, 0.0), (0.03, 0.0)], eb=(1, 1), kb=(1, 1),
           head=20)
    r2 = P(hip, 24, [(sh[0] - 0.18, sh[1] - 0.18)] * 2, [(0.05, 0.0), (0.03, 0.0)], eb=(1, 1), kb=(1, 1), head=20)
    L['Barbell row'] = Anim([FLOOR, barbell()], [(r1, 0.2, 0.7, 'row'), (r2, 0.2, 1.1, 'lower')],
                            'Hinge to ~45°, pull the bar to the belly button', ['back', 'lats', 'biceps', 'grip'])
    shb = (-0.45, 0.50)
    hlo = (0.02, 0.22)
    hhi = (shb[0] + TOR, 0.52)
    t_lo = ang(hlo, shb)
    h1 = P(hlo, t_lo, [(hlo[0] - 0.02, hlo[1] + 0.12)] * 2, [(0.45, 0.0), (0.43, 0.0)], eb=(1, 1), kb=(1, 1), face=-1,
           bar=(hlo[0], hlo[1] + 0.13))
    h2 = P(hhi, 180.0 + 0.0001, [(hhi[0] - 0.02, hhi[1] + 0.12)] * 2, [(0.45, 0.0), (0.43, 0.0)], eb=(1, 1),
           kb=(1, 1), face=-1, bar=(hhi[0], hhi[1] + 0.13))
    L['Hip thrust'] = Anim([FLOOR, ('box', -1.05, -0.40, 0.42), barbell('bar')],
                           [(h1, 0.2, 0.8, 'drive hips up'), (h2, 0.5, 1.0, 'lower')],
                           'Upper back on the bench, chin tucked, squeeze at the top', ['glutes', 'hams'])
    hip = (0.0, 0.56)
    sh = add(hip, 98, TOR)
    lp1 = P(hip, 98, [(sh[0] + 0.02, sh[1] + ARM - 0.02)] * 2, [(0.42, 0.0), (0.40, 0.0)], eb=(1, 1), kb=(1, 1))
    lp2 = P(hip, 104, [(add(hip, 104, TOR)[0] + 0.16, add(hip, 104, TOR)[1] - 0.06)] * 2, [(0.42, 0.0), (0.40, 0.0)],
            eb=(-1, -1), kb=(1, 1))

    def pulldown(t_, j, p, anim):
        hm = mid(j['arms'][0][1], j['arms'][1][1])
        return [('line', (-0.16, 0.50), (0.18, 0.50), 0.06, 'prop2'), ('line', (0.0, 0.50), (0.0, 0.0), 0.04, 'prop'),
                ('line', (0.22, 0.78), (0.40, 0.78), 0.06, 'prop2'), ('line', (0.55, 0.0), (0.55, 2.35), 0.05, 'prop'),
                ('line', (0.55, 2.35), (0.0, 2.35), 0.04, 'prop'), ('line', (0.02, 2.35), hm, 0.01, 'accent'),
                ('line', (hm[0] - 0.30, hm[1]), (hm[0] + 0.30, hm[1]), 0.03, 'prop2')]
    L['Lat pulldown'] = Anim([FLOOR, pulldown], [(lp1, 0.3, 0.8, 'pull'), (lp2, 0.2, 1.1, 'return')],
                             'Lean back slightly, pull the bar to the upper chest', ['lats', 'biceps', 'back'])
    hip = (0.0, 0.42)
    f_out = add(hip, 42, LEG - 0.04)
    f_in = add(hip, 42, 0.46)
    q1 = P(hip, 128, [(0.05, 0.42)] * 2, [f_out, f_out], eb=(1, 1), kb=(1, 1), sled=f_out)
    q2 = P(hip, 128, [(0.05, 0.42)] * 2, [f_in, f_in], eb=(1, 1), kb=(1, 1), sled=f_in)

    def legpress(t_, j, p, anim):
        s = p['x'].get('sled', f_out)
        return [('line', (-0.52, 0.30), (0.08, 0.30), 0.06, 'prop2'), ('line', (-0.10, 0.34), (-0.62, 0.90), 0.06, 'prop2'),
                ('line', (0.20, 0.40), (1.15, 1.35), 0.03, 'prop'), ('line', add(s, 132, 0.28), add(s, -48, 0.28), 0.06, 'accent'),
                ('disc', add(s, 42, 0.18), PLATE * 0.8, 'plate')]
    L['Leg press'] = Anim([FLOOR, legpress], [(q1, 0.3, 1.2, 'lower'), (q2, 0.15, 0.9, 'press')],
                          'Lower until the knees reach the chest, press through the heels', ['quads', 'glutes'])
    c1 = st()
    c1['arm_ang'] = [(-88, -80), (-90, -82)]
    c2 = st()
    c2['arm_ang'] = [(-84, 70), (-90, -82)]
    c3 = st()
    c3['arm_ang'] = [(-88, -80), (-86, 70)]
    L['Dumbbell curl'] = Anim([FLOOR, dumbbells()], [(c1, 0.2, 0.7, 'curl'), (c2, 0.2, 1.0, 'lower'),
                                                   (c1, 0.2, 0.7, 'curl'), (c3, 0.2, 1.0, 'lower')],
                              'Elbows pinned to your sides, no swinging', ['biceps', 'forearms'])
    e1 = st()
    e1['arm_ang'] = [(100, -95), (102, -95)]
    e2 = st()
    e2['arm_ang'] = [(98, 96), (100, 96)]

    def one_db(t_, j, p, anim):
        h = mid(j['arms'][0][1], j['arms'][1][1])
        return [('disc', h, 0.085, 'plate'), ('disc', h, 0.03, 'prop2')]
    L['Triceps extension'] = Anim([FLOOR, front(one_db)], [(e1, 0.2, 0.8, 'extend'), (e2, 0.3, 1.1, 'lower')],
                                  'Upper arms still by the ears, only the elbows move', ['triceps'])
    l0 = st(feet=[(0.02, 0.0), (-0.02, 0.0)])
    l1 = P((0.12, 0.52), 88, [(0.15, 0.0)] * 2, [(0.62, 0.0), (-0.42, 0.04)], kb=(1, 1))
    l1['hands'] = _stand_hands(add((0.12, 0.52), 88, TOR))
    l0['kb'] = l1['kb'] = (1, -1)
    L['Lunge'] = Anim([FLOOR, dumbbells()], [(l0, 0.3, 0.9, 'step & lower'), (l1, 0.2, 0.9, 'push back')],
                      'Long step, back knee to just above the floor', ['quads', 'glutes'])
    k0 = P((-0.26, 0.80), 30, [(0.02, 0.38), (0.0, 0.38)], [(0.08, 0.0), (0.06, 0.0)], eb=(1, 1), kb=(1, 1), head=20)
    k1 = st(t=92)
    k1['hands'] = [(0.58, 1.38), (0.56, 1.38)]
    L['Kettlebell swing'] = Anim([FLOOR, kettlebell()], [(k0, 0.1, 0.45, 'hips snap'), (k1, 0.15, 0.55, 'float, hinge')],
                                 'Hinge, then snap the hips — the arms just guide the bell',
                                 ['glutes', 'hams', 'core', 'grip'])
    return L


MUSCLE_NAMES = {'quads': 'Quads', 'hams': 'Hamstrings', 'glutes': 'Glutes', 'calves': 'Calves', 'core': 'Core',
                'chest': 'Chest', 'back': 'Back', 'lats': 'Lats', 'shoulders': 'Shoulders', 'biceps': 'Biceps',
                'triceps': 'Triceps', 'forearms': 'Forearms', 'grip': 'Grip', 'hips': 'Hips',
                'heart': 'Heart & lungs', 'legs': 'Legs'}
MUSCLE_SEGS = {'quads': ['thigh'], 'hams': ['thigh'], 'glutes': ['hip'], 'calves': ['shin'], 'core': ['torso_lo'],
               'chest': ['torso_up'], 'back': ['torso_up'], 'lats': ['torso_up'], 'shoulders': ['shoulder'],
               'biceps': ['uarm'], 'triceps': ['uarm'], 'forearms': ['farm'], 'grip': ['farm'], 'hips': ['hip'],
               'legs': ['thigh', 'shin'], 'heart': []}

SKILL_MUSCLES = [
    (('push_up', 'incline_pu', 'diamond', 'archer_pu', 'incline_oap', 'oap', 'pp_pu'), ['chest', 'triceps', 'core']),
    (('pike_pu', 'el_pike', 'wall_hspu', 'hs_neg', 'hspu'), ['shoulders', 'triceps']),
    (('wall_hs', 'free_hs'), ['shoulders', 'core']),
    (('plank', 'hollow', 'side_plank'), ['core']),
    (('support', 'tuck_lsit', 'one_leg_lsit', 'lsit', 'vsit'), ['core', 'triceps', 'hips']),
    (('squat', 'split_sq', 'box_pistol', 'assist_pistol', 'pistol', 'shrimp'), ['quads', 'glutes']),
    (('dead_hang', 'scap_pull'), ['grip', 'lats']),
    (('neg_pull', 'pull_up', 'pull_up12', 'c2b', 'high_pull', 'archer_pull', 'oapu_assist', 'oapu_neg', 'oapu'),
     ['lats', 'biceps', 'grip']),
    (('dip', 'sb_dip'), ['chest', 'triceps', 'shoulders']),
    (('muscle_up', 'muscle_up5', 'neg_mu'), ['lats', 'chest', 'triceps', 'grip']),
    (('tuck_fl', 'adv_tuck_fl', 'fl_raise', 'one_leg_fl', 'straddle_fl', 'front_lever'), ['lats', 'core']),
    (('frog', 'tuck_pl', 'adv_tuck_pl', 'straddle_pl', 'planche'), ['shoulders', 'core', 'forearms']),
    (('vert_flag', 'tuck_flag', 'straddle_flag', 'flag'), ['lats', 'shoulders', 'core']),
]
for _ids, _m in SKILL_MUSCLES:
    for _i in _ids:
        if _i in ANIMS:
            ANIMS[_i].muscles = list(_m)

ACT_ANIMS = _build_acts()
LIFT_ANIMS = _build_lifts()
ACT_ANIMS['cali'] = ANIMS['pull_up']
ACT_ANIMS['strength'] = LIFT_ANIMS['Back squat']

_LIFT_WORDS = [('front squat', 'Front squat'), ('squat', 'Back squat'), ('incline', 'Incline bench press'),
               ('bench', 'Bench press'), ('chest', 'Bench press'), ('fly', 'Bench press'),
               ('romanian', 'Romanian deadlift'), ('rdl', 'Romanian deadlift'), ('dead', 'Deadlift'),
               ('thrust', 'Hip thrust'), ('bridge', 'Hip thrust'), ('pulldown', 'Lat pulldown'),
               ('pull', 'Lat pulldown'), ('leg press', 'Leg press'), ('row', 'Barbell row'),
               ('overhead', 'Overhead press'), ('shoulder', 'Overhead press'), ('ohp', 'Overhead press'),
               ('press', 'Overhead press'), ('curl', 'Dumbbell curl'), ('bicep', 'Dumbbell curl'),
               ('tricep', 'Triceps extension'), ('extension', 'Triceps extension'), ('lunge', 'Lunge'),
               ('split', 'Lunge'), ('step', 'Lunge'), ('swing', 'Kettlebell swing'), ('kettle', 'Kettlebell swing')]


def for_activity(key):
    return ACT_ANIMS.get(key) or ACT_ANIMS['sport']


def for_lift(name):
    if name in LIFT_ANIMS:
        return LIFT_ANIMS[name]
    n = (name or '').lower()
    for w, k in _LIFT_WORDS:
        if w in n:
            return LIFT_ANIMS[k]
    return LIFT_ANIMS['Dumbbell curl']


def for_set(ex):
    """Animation for a logged set: a skill node id or a lift name."""
    return ANIMS.get(ex) or for_lift(ex)


def for_entry(e):
    """[(label, anim)] for an entry: each distinct exercise in a session, else the activity."""
    out, seen = [], set()
    for s in e.get('sets') or []:
        ex = s.get('ex')
        if ex and ex not in seen:
            seen.add(ex)
            out.append((ex, for_set(ex)))
    return out or [(None, for_activity(e.get('act')))]


def muscles_text(anim):
    return ' · '.join(MUSCLE_NAMES.get(m, m) for m in anim.muscles)




def library():
    """[(section, [(id, title, anim, kind)])] for the Moves browser; kind in 'skill' / 'act' / 'lift'."""
    from ptlib import fitness as F
    secs = []
    for disc, name in F.DISCIPLINES:
        items = []
        if disc == 'cali':
            for nid, v in F.NODES.items():
                items.append((nid, v[0], ANIMS[nid], 'skill'))
        elif disc == 'strength':
            for lift in F.STRENGTH_LIFTS:
                items.append((lift, lift, for_lift(lift), 'lift'))
        else:
            for a in F.ACTIVITIES:
                if a[2] == disc:
                    items.append((a[0], a[1], for_activity(a[0]), 'act'))
        secs.append((disc, name, items))
    return secs


# ---------------------------------------------------------------- geometry of a frame
def _static_prims(pr, box):
    x0, y0, x1, y1 = box
    k = pr[0]
    if k == 'floor':
        return [('line', (x0 - 0.5, 0.0), (x1 + 0.5, 0.0), -2, 'prop')]
    if k == 'bar':
        out = [('disc', (pr[1], pr[2]), 0.045, 'prop2')]
        if pr[2] < 1.6:
            out.append(('line', (pr[1], pr[2]), (pr[1], 0.0), -2, 'prop'))
        else:
            out.append(('line', (pr[1] - 0.35, pr[2] + 0.02), (pr[1] + 0.35, pr[2] + 0.02), -2, 'prop'))
        return out
    if k == 'pbar':
        return [('line', (pr[1] - 0.25, pr[2]), (pr[1] + 0.25, pr[2]), -5, 'prop2'),
                ('line', (pr[1] - 0.18, pr[2]), (pr[1] - 0.18, 0.0), -2, 'prop'),
                ('line', (pr[1] + 0.18, pr[2]), (pr[1] + 0.18, 0.0), -2, 'prop')]
    if k == 'box':
        return [('poly', [(pr[1], 0.0), (pr[1], pr[3]), (pr[2], pr[3]), (pr[2], 0.0)], 'prop')]
    if k == 'wall':
        return [('poly', [(pr[1], 0.0), (pr[1], y1 + 0.3), (pr[1] + 0.05, y1 + 0.3), (pr[1] + 0.05, 0.0)], 'prop')]
    if k == 'pole':
        return [('line', (pr[1], pr[2]), (pr[1], pr[3]), 0.05, 'prop')]
    if k == 'towel':
        return [('line', (pr[1], pr[2]), (pr[1], pr[3]), -3, '#c9a227')]
    return []


def _prim_pts(pr):
    k = pr[0]
    if k == 'line':
        return [pr[1], pr[2]]
    if k in ('disc', 'ring'):
        c, r = pr[1], pr[2]
        return [(c[0] - r, c[1] - r), (c[0] + r, c[1] + r)]
    if k == 'poly':
        return list(pr[1])
    if k == 'curve':
        return [pr[1], pr[4]]
    return []


def _figure_pts(j):
    return ([j['hip'], j['sh'], j['neck']] + [x for a in j['arms'] for x in a] + [x for l in j['legs'] for x in l] +
            [(j['head'][0] - HEAD, j['head'][1] - HEAD), (j['head'][0] + HEAD, j['head'][1] + HEAD)])


def bounds(anim):
    if getattr(anim, '_bounds', None):
        return anim._bounds
    pts = []
    n = 12
    for i in range(n):
        t = anim.period * i / float(n) if anim.period else 0.0
        p = anim.pose(t)
        j = joints(p)
        pts += _figure_pts(j)
        for pr in anim.props:
            if callable(pr) and not getattr(pr, 'nobounds', False):
                for q in pr(t, j, p, anim):
                    pts += _prim_pts(q)
    for p in anim.samples():
        pts += _figure_pts(joints(p))
    for pr in anim.props:
        if not callable(pr):
            if pr[0] == 'floor':
                pts.append((pts[0][0], 0.0))
            elif pr[0] in ('bar', 'pbar'):
                pts += [(pr[1] - 0.2, pr[2] + 0.05), (pr[1] + 0.2, pr[2])]
            elif pr[0] == 'box':
                pts += [(pr[1], 0.0), (pr[2], pr[3])]
            elif pr[0] == 'wall':
                pts.append((pr[1] + 0.05, pts[0][1]))
            elif pr[0] in ('pole', 'towel'):
                pts += [(pr[1], pr[2]), (pr[1], pr[3])]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    anim._bounds = (min(xs), min(ys), max(xs), max(ys))
    return anim._bounds


# ---------------------------------------------------------------- drawing (Pythonista ui)
PALETTE = {'fg': '#e8e8e8', 'far': '#6b7580', 'prop': '#4a5562', 'prop2': '#76818e', 'accent': '#ffb000',
           'plate': '#56606c', 'ball': '#ff8c42', 'ballalt': '#d7f542', 'water': (0.25, 0.55, 0.95, 0.22),
           'bgprop': '#20272f', 'muscle': (1.0, 0.36, 0.22), 'bg': '#1a1f26'}


def _rgba(c, pal):
    a = 1.0
    if isinstance(c, tuple) and len(c) == 2 and isinstance(c[0], str):
        c, a = c
    c = pal.get(c, c) if isinstance(c, str) else c
    if isinstance(c, str):
        h = c.lstrip('#')
        c = (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0)
    if len(c) == 3:
        c = tuple(c) + (1.0,)
    return (c[0], c[1], c[2], c[3] * a)


def draw(anim, t, W, H, fg=None, far=None, prop=None, accent=None, pad=10, bg=None, ghost=False, muscles=True,
         shadow=True, palette=None):
    import ui
    pal = dict(PALETTE)
    if palette:
        pal.update(palette)
    for k, v in (('fg', fg), ('far', far), ('prop', prop), ('accent', accent), ('bg', bg)):
        if v is not None:
            pal[k] = v
    x0, y0, x1, y1 = bounds(anim)
    box = (x0, y0, x1, y1)
    x0 -= 0.12
    x1 += 0.12
    y1 += 0.08
    y0 = min(y0, 0.0) - 0.04
    # cap the zoom so short poses (L-sit, planks) keep a person-sized figure next to tall ones
    sc = min((W - 2 * pad) / (x1 - x0), (H - 2 * pad) / (y1 - y0), (H - 2 * pad) / 1.55, (W - 2 * pad) / 1.9)
    ox = pad + ((W - 2 * pad) - (x1 - x0) * sc) / 2.0 - x0 * sc
    oy = H - pad - ((H - 2 * pad) - (y1 - y0) * sc) / 2.0 + y0 * sc
    small = sc < 45

    def S(p):
        return ox + p[0] * sc, oy - p[1] * sc

    def col(c):
        ui.set_color(_rgba(c, pal))

    def prim(pr):
        k = pr[0]
        if k == 'line':
            a, b = S(pr[1]), S(pr[2])
            path = ui.Path()
            path.move_to(*a)
            path.line_to(*b)
            path.line_width = -pr[3] if pr[3] < 0 else max(1.0, pr[3] * sc)
            path.line_cap_style = ui.LINE_CAP_ROUND
            col(pr[4])
            path.stroke()
        elif k == 'disc':
            c = S(pr[1])
            r = max(1.2, pr[2] * sc)
            col(pr[3])
            ui.Path.oval(c[0] - r, c[1] - r, 2 * r, 2 * r).fill()
        elif k == 'ring':
            c = S(pr[1])
            r = max(1.5, pr[2] * sc)
            path = ui.Path.oval(c[0] - r, c[1] - r, 2 * r, 2 * r)
            path.line_width = max(1.0, pr[3] * sc)
            col(pr[4])
            path.stroke()
        elif k == 'poly':
            pts = [S(q) for q in pr[1]]
            path = ui.Path()
            path.move_to(*pts[0])
            for q in pts[1:]:
                path.line_to(*q)
            path.close()
            col(pr[2])
            path.fill()
        elif k == 'curve':
            a, c1, c2, b = [S(q) for q in pr[1:5]]
            path = ui.Path()
            path.move_to(*a)
            path.add_curve(b[0], b[1], c1[0], c1[1], c2[0], c2[1])
            path.line_width = max(1.0, pr[5] * sc)
            col(pr[6])
            path.stroke()

    def capsule(a, b, r1, r2, c, edge=0.0, glow=0.0):
        pa, pb = S(a), S(b)
        dx, dy = pb[0] - pa[0], pb[1] - pa[1]
        d = math.hypot(dx, dy) or 1e-6
        nx, ny = -dy / d, dx / d
        for pass_, extra, cc in ((0, edge, 'bg'), (1, 0.0, c), (2, 0.0, None)):
            if pass_ == 0 and edge <= 0:
                continue
            if pass_ == 2 and glow <= 0:
                continue
            q1, q2 = max(0.9, r1 * sc) + extra, max(0.8, r2 * sc) + extra
            path = ui.Path()
            path.move_to(pa[0] + nx * q1, pa[1] + ny * q1)
            path.line_to(pb[0] + nx * q2, pb[1] + ny * q2)
            path.line_to(pb[0] - nx * q2, pb[1] - ny * q2)
            path.line_to(pa[0] - nx * q1, pa[1] - ny * q1)
            path.close()
            path.append_path(ui.Path.oval(pa[0] - q1, pa[1] - q1, 2 * q1, 2 * q1))
            path.append_path(ui.Path.oval(pb[0] - q2, pb[1] - q2, 2 * q2, 2 * q2))
            if pass_ == 2:
                m = _rgba('muscle', pal)
                ui.set_color((m[0], m[1], m[2], glow))
            else:
                col(cc)
            path.fill()

    p = anim.pose(t)
    j = joints(p)
    face = p.get('face', 1)
    front_view = anim.view == 'front'
    dyn_back, dyn_front = [], []
    for pr in anim.props:
        if callable(pr):
            (dyn_front if getattr(pr, 'front', False) else dyn_back).append(pr(t, j, p, anim))
    for pr in anim.props:
        if not callable(pr):
            for q in _static_prims(pr, box):
                prim(q)
    for lst in dyn_back:
        for q in lst:
            prim(q)
    # ground shadow
    if shadow and any(not callable(pr) and pr[0] == 'floor' for pr in anim.props):
        fx = [f[1][0] for f in j['legs']] + [j['hip'][0]]
        lo = min(f[1][1] for f in j['legs'])
        if lo < 1.2:
            w = 0.62 * (1.0 - min(0.6, max(0.0, lo) * 0.9))
            c = S((sum(fx) / len(fx), 0.0))
            ui.set_color((0, 0, 0, 0.32 * (1.0 - min(0.7, max(0.0, lo)))))
            ui.Path.oval(c[0] - w * sc / 2, c[1] - 0.03 * sc, w * sc, 0.06 * sc).fill()
    # motion trail
    if ghost and anim.period:
        for dt_, a_ in ((0.12, 0.05), (0.06, 0.09)):
            q = joints(anim.pose(t - dt_))
            if math.hypot(q['hip'][0] - j['hip'][0], q['hip'][1] - j['hip'][1]) + \
                    math.hypot(q['arms'][0][1][0] - j['arms'][0][1][0], q['arms'][0][1][1] - j['arms'][0][1][1]) + \
                    math.hypot(q['legs'][0][1][0] - j['legs'][0][1][0], q['legs'][0][1][1] - j['legs'][0][1][1]) < 0.03:
                continue
            f = _rgba('fg', pal)
            ui.set_color((f[0], f[1], f[2], a_))
            for a, b in ((q['hip'], q['sh']), (q['sh'], q['arms'][0][0]), q['arms'][0], (q['hip'], q['legs'][0][0]),
                         q['legs'][0]):
                path = ui.Path()
                path.move_to(*S(a))
                path.line_to(*S(b))
                path.line_width = max(2.0, 0.07 * sc)
                path.line_cap_style = ui.LINE_CAP_ROUND
                path.stroke()
    # which body parts glow (muscles worked), pulsing once per loop
    segs = set()
    if muscles:
        for m in anim.muscles:
            segs.update(MUSCLE_SEGS.get(m, []))
    pulse = 0.5 + 0.5 * math.sin(2 * math.pi * (t / max(0.8, anim.period or 1.0)))
    gl = (0.16 + 0.20 * pulse) if segs else 0.0

    def g(name, k=1.0):
        return gl * k if name in segs else 0.0
    edge = 0.0 if small else 1.3

    def foot(k, c, e, glow):
        kn, an = j['legs'][k]
        if front_view:
            return
        sa = ang(kn, an)
        on = an[1] < 0.07
        fa = sa + 90 * face * (1.0 if on else 0.45)
        capsule(an, add(an, fa, 0.15), 0.033, 0.026, c, e, glow)

    # far limbs (dim)
    (ej, hj), (kj, fj) = j['arms'][1], j['legs'][1]
    capsule(j['hip'], kj, 0.066, 0.05, 'far', 0, g('thigh', 0.6))
    capsule(kj, fj, 0.05, 0.034, 'far', 0, g('shin', 0.6))
    foot(1, 'far', 0, 0)
    capsule(j['sh'], ej, 0.043, 0.037, 'far', 0, g('uarm', 0.6))
    capsule(ej, hj, 0.037, 0.03, 'far', 0, g('farm', 0.6))
    # torso, neck
    mid_t = mid(j['hip'], j['sh'])
    capsule(j['hip'], j['sh'], 0.085, 0.095, 'fg', edge, 0)
    if g('torso_lo'):
        capsule(j['hip'], mid_t, 0.085, 0.09, 'fg', 0, g('torso_lo'))
    if g('torso_up'):
        capsule(mid_t, j['sh'], 0.09, 0.095, 'fg', 0, g('torso_up'))
    capsule(j['sh'], j['neck'], 0.04, 0.035, 'fg', 0, 0)
    if g('hip'):
        c = S(j['hip'])
        r = 0.11 * sc
        m = _rgba('muscle', pal)
        ui.set_color((m[0], m[1], m[2], g('hip')))
        ui.Path.oval(c[0] - r, c[1] - r, 2 * r, 2 * r).fill()
    # near leg
    kj, fj = j['legs'][0]
    capsule(j['hip'], kj, 0.07, 0.052, 'fg', edge, g('thigh'))
    capsule(kj, fj, 0.052, 0.036, 'fg', edge, g('shin'))
    foot(0, 'fg', edge, 0)
    # head
    c = S(j['head'])
    r = HEAD * sc
    if edge:
        col('bg')
        ui.Path.oval(c[0] - r - edge, c[1] - r - edge, 2 * (r + edge), 2 * (r + edge)).fill()
    col('fg')
    ui.Path.oval(c[0] - r, c[1] - r, 2 * r, 2 * r).fill()
    if not front_view and not small:
        up = p['t'] + p['head']
        e = add(add(j['head'], up - 90 * face, HEAD * 0.5), up, HEAD * 0.12)
        ec = S(e)
        er = max(1.0, HEAD * 0.16 * sc)
        col('bg')
        ui.Path.oval(ec[0] - er, ec[1] - er, 2 * er, 2 * er).fill()
    if g('shoulder'):
        s_ = S(j['sh'])
        rr = 0.09 * sc
        m = _rgba('muscle', pal)
        ui.set_color((m[0], m[1], m[2], g('shoulder')))
        ui.Path.oval(s_[0] - rr, s_[1] - rr, 2 * rr, 2 * rr).fill()
    # near arm, hands
    ej, hj = j['arms'][0]
    capsule(j['sh'], ej, 0.046, 0.039, 'fg', edge, g('uarm'))
    capsule(ej, hj, 0.039, 0.031, 'fg', edge, g('farm'))
    for pt in (j['arms'][1][1], hj):
        q = S(pt)
        rr = max(1.3, 0.035 * sc)
        col('accent')
        ui.Path.oval(q[0] - rr, q[1] - rr, 2 * rr, 2 * rr).fill()
    for lst in dyn_front:
        for q in lst:
            prim(q)


def key_time(anim, i=1):
    """A moment inside key i's hold (the 'working' position of most moves)."""
    if not anim.keys:
        return anim.period * 0.3
    i = min(i, len(anim.keys) - 1)
    t = sum(k[1] + k[2] for k in anim.keys[:i])
    return t + anim.keys[i][1] * 0.5
