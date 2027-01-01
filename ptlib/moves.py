"""Stick-figure exercise animations for the calisthenics skill tree.

A pose is hip position + torso angle + hand/foot targets; elbows and knees come from two-bone
inverse kinematics, so keyframes stay simple and the limbs keep their length. Poses are eased
between keyframes. World units are metres, y up, the floor at y = 0; figures mostly face right.

ANIMS[node_id] -> Anim(props, keys, note). draw(anim, t, W, H) renders frame t (seconds) into
the current ui drawing context. Pose maths is pure Python; only draw() needs ui.
"""
import math

TOR, NECK, HEAD = 0.52, 0.07, 0.11
UA, FA, TH, SH = 0.28, 0.31, 0.44, 0.44
ARM, LEG = UA + FA, TH + SH
BAR = 2.25          # pull-up bar height
PB = 1.15           # parallel bar / dip station height


def dv(a):
    r = math.radians(a)
    return math.cos(r), math.sin(r)


def add(p, a, l):
    c, s = dv(a)
    return (p[0] + c * l, p[1] + s * l)


def sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def P(hip, t, hands, feet, eb=(-1, -1), kb=(1, 1), head=0.0, grip=None):
    """hip (x, y); t = torso angle (hip→shoulder, degrees); hands / feet = [near, far] targets;
    eb / kb = elbow / knee bend side (+1 = counter-clockwise of the shoulder→hand line)."""
    return {'hip': hip, 't': t, 'hands': list(hands), 'feet': list(feet), 'eb': eb, 'kb': kb, 'head': head}


def shoulder(p):
    return add(p['hip'], p['t'], TOR)


def body_from_feet(foot, ang):
    """Straight body line from the feet at `ang` degrees: (hip, torso angle)."""
    return add(foot, ang, LEG), ang


class Anim(object):
    def __init__(self, props, keys, note=''):
        self.props = props          # [('floor',), ('bar', x, y), ('pbar', x, y), ('box', x0, x1, h), ...]
        self.keys = keys            # [(pose, hold seconds, move seconds to the next key)]
        self.note = note
        self.period = sum(h + m for _, h, m in keys)

    def pose(self, t):
        t = t % self.period if self.period else 0
        for i, (p, hold, move) in enumerate(self.keys):
            if t < hold:
                return p
            t -= hold
            if t < move:
                q = self.keys[(i + 1) % len(self.keys)][0]
                u = t / move
                return lerp(p, q, 0.5 - 0.5 * math.cos(math.pi * u))
            t -= move
        return self.keys[0][0]


def _l(a, b, u):
    return a + (b - a) * u


def _lp(a, b, u):
    return (_l(a[0], b[0], u), _l(a[1], b[1], u))


def lerp(p, q, u):
    dt = ((q['t'] - p['t'] + 180) % 360) - 180
    t = p['t'] + dt * u
    hip = _lp(p['hip'], q['hip'], u)
    if p.get('pivot') and p.get('pivot') == q.get('pivot'):
        hip = add(p['pivot'], t, LEG)      # rigid body turning about the feet (push-ups)
    return {'hip': hip, 't': t, 'pivot': p.get('pivot'),
            'hands': [_lp(a, b, u) for a, b in zip(p['hands'], q['hands'])],
            'feet': [_lp(a, b, u) for a, b in zip(p['feet'], q['feet'])],
            'eb': q['eb'] if u > 0.5 else p['eb'], 'kb': q['kb'] if u > 0.5 else p['kb'],
            'head': _l(p['head'], q['head'], u)}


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
    ang = base + sign * al
    j = (a[0] + math.cos(ang) * l1, a[1] + math.sin(ang) * l1)
    return j, b


def joints(p):
    """Skeleton points: hip, shoulder, neck, head centre, elbows/hands, knees/feet (near, far)."""
    hip = p['hip']
    sh = shoulder(p)
    neck = add(sh, p['t'] + p['head'], NECK)
    head = add(neck, p['t'] + p['head'], HEAD)
    arms = [ik(sh, h, UA, FA, s) for h, s in zip(p['hands'], p['eb'])]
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
    return Anim(list(props), [(a, tempo[0], tempo[1]), (b, tempo[2], tempo[3])], note)


def hold(p, props, note='', breathe=0.015, period=1.6):
    """A static hold with a small breathing sway."""
    q = dict(p)
    q['hip'] = (p['hip'][0], p['hip'][1] + breathe)
    return Anim(props, [(p, 0.2, period / 2), (q, 0.2, period / 2)], note)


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
    return Anim(props or [('bar', 0.0, BAR)], [(bot, tempo[0], tempo[1]), (top, tempo[2], tempo[3])], note)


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
        for p, _, _ in A[k].keys:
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


def bounds(anim):
    xs, ys = [], []
    for p, _, _ in anim.keys:
        for q in (p, lerp(p, p, 0)):
            j = joints(q)
            pts = [j['hip'], j['sh'], j['neck']] + [x for a in j['arms'] for x in a] + [x for l in j['legs'] for x in l]
            xs += [x for x, _ in pts] + [j['head'][0] - HEAD, j['head'][0] + HEAD]
            ys += [y for _, y in pts] + [j['head'][1] - HEAD, j['head'][1] + HEAD]
    for pr in anim.props:
        if pr[0] == 'floor':
            ys.append(0.0)
        elif pr[0] in ('bar', 'pbar'):
            xs += [pr[1] - 0.2, pr[1] + 0.2]
            ys += [pr[2] + 0.05]
        elif pr[0] == 'box':
            xs += [pr[1], pr[2]]
            ys += [0.0, pr[3]]
        elif pr[0] == 'wall':
            xs.append(pr[1] + 0.05)
        elif pr[0] in ('pole', 'towel'):
            xs.append(pr[1])
            ys += [pr[2], pr[3]]
    return min(xs), min(ys), max(xs), max(ys)


# ---------------------------------------------------------------- drawing (Pythonista ui)
def draw(anim, t, W, H, fg='#e8e8e8', far='#6b7580', prop='#4a5562', accent='#ffb000', pad=10):
    import ui
    x0, y0, x1, y1 = getattr(anim, '_bounds', None) or bounds(anim)
    anim._bounds = (x0, y0, x1, y1)
    x0 -= 0.12
    x1 += 0.12
    y1 += 0.08
    y0 = min(y0, 0.0) - 0.04
    # cap the zoom so short poses (L-sit, planks) keep a person-sized figure next to tall ones
    sc = min((W - 2 * pad) / (x1 - x0), (H - 2 * pad) / (y1 - y0), (H - 2 * pad) / 1.55, (W - 2 * pad) / 1.9)
    ox = pad + ((W - 2 * pad) - (x1 - x0) * sc) / 2.0 - x0 * sc
    oy = H - pad - ((H - 2 * pad) - (y1 - y0) * sc) / 2.0 + y0 * sc

    def S(p):
        return ox + p[0] * sc, oy - p[1] * sc

    def seg(a, b, col, w):
        pa, pb = S(a), S(b)
        path = ui.Path()
        path.move_to(*pa)
        path.line_to(*pb)
        path.line_width = w
        path.line_cap_style = ui.LINE_CAP_ROUND
        ui.set_color(col)
        path.stroke()

    # props
    for pr in anim.props:
        k = pr[0]
        if k == 'floor':
            seg((x0, 0.0), (x1, 0.0), prop, 2)
        elif k == 'bar':
            c = S((pr[1], pr[2]))
            r = max(3.5, 0.045 * sc)
            ui.set_color('#8b949e')
            ui.Path.oval(c[0] - r, c[1] - r, 2 * r, 2 * r).fill()
            if pr[2] < 1.6:
                seg((pr[1], pr[2]), (pr[1], 0.0), prop, 2)
            else:   # a frame so it reads as a pull-up bar
                seg((pr[1] - 0.35, pr[2] + 0.02), (pr[1] + 0.35, pr[2] + 0.02), prop, 2)
        elif k == 'pbar':
            seg((pr[1] - 0.25, pr[2]), (pr[1] + 0.25, pr[2]), prop, 5)
            seg((pr[1] - 0.18, pr[2]), (pr[1] - 0.18, 0.0), prop, 2)
            seg((pr[1] + 0.18, pr[2]), (pr[1] + 0.18, 0.0), prop, 2)
        elif k == 'box':
            a, b = S((pr[1], pr[3])), S((pr[2], 0.0))
            ui.set_color(prop)
            ui.Path.rounded_rect(a[0], a[1], b[0] - a[0], b[1] - a[1], 3).fill()
        elif k == 'wall':
            a, b = S((pr[1], y1)), S((pr[1] + 0.05, 0.0))
            ui.set_color(prop)
            ui.Path.rect(a[0], a[1], b[0] - a[0], b[1] - a[1]).fill()
        elif k == 'pole':
            seg((pr[1], pr[2]), (pr[1], pr[3]), prop, 5)
        elif k == 'towel':
            seg((pr[1], pr[2]), (pr[1], pr[3]), '#c9a227', 3)
    p = anim.pose(t)
    j = joints(p)
    lw = max(2.5, 0.055 * sc)
    # far limbs first, dimmer
    (ej, hj), (kj, fj) = j['arms'][1], j['legs'][1]
    for a, b in ((j['sh'], ej), (ej, hj), (j['hip'], kj), (kj, fj)):
        seg(a, b, far, lw * 0.9)
    seg(j['hip'], j['sh'], fg, lw * 1.15)
    seg(j['sh'], j['neck'], fg, lw)
    (ej, hj), (kj, fj) = j['legs'][0], j['legs'][0]
    kj, fj = j['legs'][0]
    seg(j['hip'], kj, fg, lw)
    seg(kj, fj, fg, lw)
    ej, hj = j['arms'][0]
    seg(j['sh'], ej, fg, lw)
    seg(ej, hj, fg, lw)
    c = S(j['head'])
    r = HEAD * sc
    ui.set_color(fg)
    ui.Path.oval(c[0] - r, c[1] - r, 2 * r, 2 * r).fill()
    for pt in (hj, j['arms'][1][1]):
        q = S(pt)
        ui.set_color(accent)
        ui.Path.oval(q[0] - lw * 0.45, q[1] - lw * 0.45, lw * 0.9, lw * 0.9).fill()


def key_time(anim, i=1):
    """A moment inside key i's hold (the 'working' position of most moves)."""
    i = min(i, len(anim.keys) - 1)
    t = sum(h + m for _, h, m in anim.keys[:i])
    return t + anim.keys[i][1] * 0.5
