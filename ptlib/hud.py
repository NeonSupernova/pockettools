"""Monochrome sci-fi HUD kit shared by Counter and Countdown.

Three layers:
- ui drawing helpers (y-down, angles clockwise from 12 o'clock) used for textures and ui views;
- ui widgets: HudButton, Gauge (one tile in the strip of all items), Header;
- an animated `scene` base (HudScene): a slowly turning, twinkling starfield, plus building
  blocks for a dial: SegRing (a ring of sprites that light up in sequence), spinning texture
  rings, a radar sweep, shock rings and a value "punch".
Textures are drawn once with ui.ImageContext, so the animation itself is cheap sprite work.
"""
import math
import random

import ui

try:
    import scene
    _Scene = scene.Scene
except Exception:  # not running in Pythonista (tests stub it)
    scene = None
    _Scene = object

BG = '#050708'
INK = (0.86, 0.90, 0.92)
THIN = 'HelveticaNeue-Thin'
LIGHT = 'HelveticaNeue-Light'
MONO = 'Menlo'
TAU = 2 * math.pi
TOP = -math.pi / 2  # 12 o'clock in ui (y-down) drawing


def ink(a):
    return (INK[0], INK[1], INK[2], a)


def spaced(s):
    return ' '.join(str(s).upper())


# ---------------------------------------------------------------- ui drawing helpers
def ring(cx, cy, r, alpha, w=1.0):
    p = ui.Path.oval(cx - r, cy - r, 2 * r, 2 * r)
    p.line_width = w
    ui.set_color(ink(alpha))
    p.stroke()


def arc(cx, cy, r, a0, a1, alpha, w):
    if a1 <= a0:
        return
    p = ui.Path()
    p.move_to(cx + r * math.cos(a0), cy + r * math.sin(a0))
    p.add_arc(cx, cy, r, a0, a1, True)
    p.line_width = w
    ui.set_color(ink(alpha))
    p.stroke()


def ticks(cx, cy, r, n, alpha, short=4.0, long=9.0, every=5, w=0.6):
    p_short, p_long = ui.Path(), ui.Path()
    for i in range(n):
        a = TOP + TAU * i / n
        L, p = (long, p_long) if i % every == 0 else (short, p_short)
        c, s = math.cos(a), math.sin(a)
        p.move_to(cx + r * c, cy + r * s)
        p.line_to(cx + (r - L) * c, cy + (r - L) * s)
    for p, a in ((p_short, alpha * 0.7), (p_long, alpha)):
        p.line_width = w
        ui.set_color(ink(a))
        p.stroke()


def dots(cx, cy, r, n, alpha, size=1.4):
    p = ui.Path()
    for i in range(n):
        a = TOP + TAU * i / n
        p.append_path(ui.Path.oval(cx + r * math.cos(a) - size / 2, cy + r * math.sin(a) - size / 2, size, size))
    ui.set_color(ink(alpha))
    p.fill()


def dashes(cx, cy, r, n, alpha, w=1.0, duty=0.5):
    for i in range(n):
        a0 = TOP + TAU * i / n
        arc(cx, cy, r, a0, a0 + TAU / n * duty, alpha, w)


def polygon(cx, cy, r, sides, rot, alpha, w=0.8):
    p = ui.Path()
    for i in range(sides + 1):
        a = rot + TAU * i / sides
        (p.move_to if i == 0 else p.line_to)(cx + r * math.cos(a), cy + r * math.sin(a))
    p.line_width = w
    ui.set_color(ink(alpha))
    p.stroke()


def wedge(cx, cy, r, a0, a1, alpha):
    if a1 <= a0:
        return
    p = ui.Path()
    p.move_to(cx, cy)
    p.line_to(cx + r * math.cos(a0), cy + r * math.sin(a0))
    p.add_arc(cx, cy, r, a0, a1, True)
    p.close()
    ui.set_color(ink(alpha))
    p.fill()


def disc(cx, cy, r, color):
    ui.set_color(color)
    ui.Path.oval(cx - r, cy - r, 2 * r, 2 * r).fill()


def text(s, x, y, w, h, size, alpha=0.9, font=MONO, align=ui.ALIGN_CENTER):
    ui.draw_string(s, rect=(x, y, w, h), font=(font, size), color=ink(alpha), alignment=align)


def radial_labels(cx, cy, r, labels, size, alpha, offset=0.0):
    """Small labels around a ring, each turned to follow it (like a dial's scale)."""
    n = len(labels)
    for i, s in enumerate(labels):
        a = TOP + offset + TAU * i / n
        with ui.GState():
            ui.concat_ctm(ui.Transform.translation(cx + r * math.cos(a), cy + r * math.sin(a)))
            ui.concat_ctm(ui.Transform.rotation(a + math.pi / 2))
            text(s, -30, -size * 0.7, 60, size * 1.6, size, alpha)


def brackets(x, y, w, h, alpha, L=7.0, lw=1.0):
    p = ui.Path()
    for (px, py, dx, dy) in ((x, y, 1, 1), (x + w, y, -1, 1), (x, y + h, 1, -1), (x + w, y + h, -1, -1)):
        p.move_to(px + dx * L, py)
        p.line_to(px, py)
        p.line_to(px, py + dy * L)
    p.line_width = lw
    ui.set_color(ink(alpha))
    p.stroke()


def image(w, h, fn):
    """Draw with the helpers above into a ui.Image of w x h points."""
    with ui.ImageContext(max(1, w), max(1, h)) as ctx:
        fn()
        return ctx.get_image()


# ---------------------------------------------------------------- ui widgets
class HudButton(ui.View):
    def __init__(self, title, action, size=15, strong=False):
        super().__init__()
        self.background_color = None
        self.title, self.action, self.size, self.strong = title, action, size, strong
        self.down = False

    def touch_began(self, touch):
        self.down = True
        self.set_needs_display()

    def touch_ended(self, touch):
        self.down = False
        self.set_needs_display()
        x, y = touch.location
        if 0 <= x <= self.width and 0 <= y <= self.height:
            self.action(self)

    def draw(self):
        W, H = self.width, self.height
        ui.set_color(ink(0.22 if self.down else (0.08 if self.strong else 0.04)))
        ui.Path.rect(0, 0, W, H).fill()
        r = ui.Path.rect(0.5, 0.5, W - 1, H - 1)
        r.line_width = 0.5
        ui.set_color(ink(0.25))
        r.stroke()
        brackets(0.5, 0.5, W - 1, H - 1, 0.9 if self.strong else 0.6)
        text(self.title, 0, H / 2 - self.size * 0.7, W, self.size * 1.5, self.size, 0.95,
             LIGHT if self.strong else MONO)


class Gauge(ui.View):
    """One tile in the strip of all items. owner.gauge_info(item) -> (value, frac, sub, name);
    item None draws the + NEW tile. Tapping calls owner.select(index)."""

    def __init__(self, owner, index):
        super().__init__()
        self.owner, self.index = owner, index
        self.background_color = None
        self.c = None
        self.selected = False

    def touch_ended(self, touch):
        self.owner.select(self.index)

    def draw(self):
        W, H = self.width, self.height
        brackets(1, 1, W - 2, H - 2, 0.8 if self.selected else 0.3)
        if self.selected:
            ui.set_color(ink(0.07))
            ui.Path.rect(1, 1, W - 2, H - 2).fill()
        cx, cy, r = W / 2.0, H * 0.42, min(W, H) * 0.32
        if self.c is None:
            ring(cx, cy, r, 0.35, 0.8)
            dots(cx, cy, r * 0.8, 24, 0.4)
            text('+', cx - r, cy - r * 0.6, 2 * r, r * 1.2, r * 0.9, 0.9, THIN)
            text('N E W', 0, H - 20, W, 12, 8, 0.7)
            return
        v, f, sub, name = self.owner.gauge_info(self.c)
        ring(cx, cy, r, 0.25, 0.6)
        ticks(cx, cy, r + 4, 40, 0.4, short=2, long=4, every=10, w=0.5)
        arc(cx, cy, r, TOP, TOP + TAU * f, 0.95, 3.0)
        dots(cx, cy, r * 0.8, 30, 0.35)
        size = 15 if len(v) <= 4 else (11 if len(v) <= 7 else 9)
        text(v, cx - r * 1.4, cy - size * 0.7, r * 2.8, size * 1.5, size, 0.95, LIGHT)
        text(sub, 0, cy + r + 4, W, 11, 7, 0.55)
        text(spaced(name)[:14], 0, H - 20, W, 12, 8, 0.8)


class GaugeStrip(ui.View):
    """Horizontally scrolling row of Gauges (a View wrapping a ScrollView: Pythonista only
    allows subclassing ui.View)."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.background_color = None
        self.sv = ui.ScrollView()
        self.sv.background_color = None
        self.sv.shows_horizontal_scroll_indicator = False
        self.add_subview(self.sv)
        self.gauges = []

    def layout(self):
        self.place()

    def sync(self, items, sel):
        n = len(items) + 1
        while len(self.gauges) < n:
            g = Gauge(self.owner, len(self.gauges))
            self.gauges.append(g)
            self.sv.add_subview(g)
        while len(self.gauges) > n:
            self.sv.remove_subview(self.gauges.pop())
        for i, g in enumerate(self.gauges):
            g.index = i
            g.c = items[i] if i < n - 1 else None
            g.selected = i == sel
            g.set_needs_display()
        self.place()

    def place(self):
        gw, p = 92, 8
        gh = max(60, self.height)
        self.sv.frame = (0, 0, self.width, gh)
        for i, g in enumerate(self.gauges):
            g.frame = (p + i * (gw + p), 0, gw, gh)
        self.sv.content_size = (p + len(self.gauges) * (gw + p), gh)

    def redraw(self, pred=None):
        for g in self.gauges:
            if g.c is not None and (pred is None or pred(g.c)):
                g.set_needs_display()


class Header(ui.View):
    def __init__(self, title, sub_fn):
        super().__init__()
        self.background_color = None
        self.title, self.sub_fn = title, sub_fn
        self.touch_enabled = False

    def draw(self):
        W = self.width
        text(spaced(self.title), 0, 2, W, 18, 15, 0.9, LIGHT)
        text(self.sub_fn(), 0, 20, W, 12, 7, 0.5)


# ---------------------------------------------------------------- scene kit
def _timing(name):
    return getattr(scene, name, 0) if scene else 0


def tex(w, h, fn):
    return scene.Texture(image(w, h, fn))


def layer(D, fn):
    """A D x D texture drawn by fn(c) where c is the centre (D/2)."""
    return tex(D, D, lambda: fn(D / 2.0))


def spin(node, period, clockwise=True):
    A = scene.Action
    node.run_action(A.repeat_forever(A.rotate_by(-TAU if clockwise else TAU, period)), 'spin')


class SegRing(object):
    """n sprites round a circle (scene coords, clockwise from 12). set(lit) fades blocks on/off
    in sequence; a fractional `lit` half-lights the boundary block."""

    def __init__(self, parent, r, n, tangent=None, radial=4.0, on=0.85, off=0.10, fill=0.8):
        step = TAU / n
        bw = tangent if tangent is not None else max(1.0, r * step * fill)
        bh = radial
        t = tex(bw, bh, lambda: (ui.set_color('white'), ui.Path.rect(0, 0, bw, bh).fill()))
        self.n, self.on, self.off = n, on, off
        self.nodes, self.want = [], []
        self.lit = 0.0
        for i in range(n):
            a = math.pi / 2 - step * (i + 0.5)
            s = scene.SpriteNode(t, position=(r * math.cos(a), r * math.sin(a)), parent=parent)
            s.rotation = a - math.pi / 2
            s.alpha = off
            self.nodes.append(s)
            self.want.append(off)

    def target(self, i, lit):
        if i < int(lit):
            return self.on
        if i < lit:
            return self.off + (self.on - self.off) * (lit - int(lit))
        return self.off

    def set(self, lit, animate=True, stagger=0.012, dur=0.18):
        lit = max(0.0, min(float(self.n), float(lit)))
        changed = [i for i in range(self.n) if abs(self.want[i] - self.target(i, lit)) > 1e-3]
        if not changed:
            self.lit = lit
            return
        rising = lit >= self.lit
        stagger = min(stagger, 0.45 / max(1, len(changed)))
        A = scene.Action
        order = changed if rising else list(reversed(changed))
        for k, i in enumerate(order):
            w = self.target(i, lit)
            self.want[i] = w
            s = self.nodes[i]
            s.remove_all_actions()
            if animate:
                s.run_action(A.sequence(A.wait(stagger * k), A.fade_to(w, dur)))
            else:
                s.alpha = w
        self.lit = lit

    def blink(self, i, peak=1.0):
        """Flash one block (e.g. the current second) and settle back."""
        if not 0 <= i < self.n:
            return
        A = scene.Action
        s = self.nodes[i]
        s.remove_all_actions()
        s.alpha = peak
        s.run_action(A.fade_to(self.want[i], 0.6))

    def flash_all(self, peak=1.0, dur=0.8):
        A = scene.Action
        for k, s in enumerate(self.nodes):
            s.remove_all_actions()
            s.run_action(A.sequence(A.wait(0.4 * k / self.n), A.fade_to(peak, 0.08),
                                    A.fade_to(self.want[k], dur)))


class HudScene(_Scene):
    """Starfield background + one dial placed with place(cx, cy, d) in ui (view) coords.
    Subclasses implement build_dial(node, R) and may override tick(now) and tapped()."""
    owner = None
    dial = None
    _place = None
    _built_D = 0
    _size = (0, 0)

    def setup(self):
        self.background_color = BG
        self._ready()

    def did_change_size(self):
        self._ready()

    def _ready(self):
        w, h = self.size.w, self.size.h
        if w <= 0 or h <= 0:
            return False
        if (w, h) != self._size:
            self._size = (w, h)
            self._stars(w, h)
            self._apply()
        return True

    # ---- stars
    def _stars(self, w, h):
        old = getattr(self, 'starfield', None)
        if old is not None:
            old.remove_from_parent()
        A = scene.Action
        rnd = random.Random(11)
        field = scene.Node(position=(w / 2.0, h / 2.0), parent=self)
        field.z_position = -10
        self.starfield = field
        small = tex(3, 3, lambda: disc(1.5, 1.5, 1.2, 'white'))

        def glint():
            disc(6, 6, 1.6, 'white')
            disc(6, 6, 3.5, (1, 1, 1, 0.15))
            ui.set_color((1, 1, 1, 0.5))
            ui.Path.rect(5.6, 0, 0.8, 12).fill()
            ui.Path.rect(0, 5.6, 12, 0.8).fill()
        big = tex(12, 12, glint)
        R = math.hypot(w, h) / 2.0 + 10
        for i in range(150):
            ang, dist = rnd.random() * TAU, R * math.sqrt(rnd.random())
            bright = rnd.random() < 0.06
            s = scene.SpriteNode(big if bright else small, parent=field,
                                 position=(dist * math.cos(ang), dist * math.sin(ang)))
            s.scale = (0.5 + rnd.random() * 0.6) if bright else (0.4 + rnd.random() * 0.8)
            lo, hi = 0.05 + rnd.random() * 0.15, 0.25 + rnd.random() * 0.5
            s.alpha = lo
            s.run_action(A.repeat_forever(A.sequence(
                A.wait(rnd.random() * 3), A.fade_to(hi, 1 + rnd.random() * 2.5),
                A.fade_to(lo, 1 + rnd.random() * 2.5))))
        spin(field, 900, clockwise=False)

    # ---- dial
    def place(self, cx, cy, d):
        """Position the dial at (cx, cy) in the SceneView's (ui, y-down) coordinates."""
        self._place = (cx, cy, d)
        self._apply()

    def _apply(self):
        if self._place is None or self._size == (0, 0):
            return
        cx, cy, d = self._place
        if self.dial is None or abs(d - self._built_D) > 0.5:
            if self.dial is not None:
                self.dial.remove_from_parent()
            self.dial = scene.Node(parent=self)
            self._built_D = d
            self.R = d / 2.0 - 4
            self.build_dial(self.dial, self.R)
        self.dial.position = (cx, self._size[1] - cy)

    def build_dial(self, node, R):
        pass

    def update(self):
        if self.dial is None and not self._ready():
            return
        if self.dial is not None:
            self.tick()

    def tick(self):
        pass

    def touch_ended(self, touch):
        if self.dial is None:
            return
        loc, pos = touch.location, self.dial.position
        dx, dy = loc.x - pos.x, loc.y - pos.y
        if math.hypot(dx, dy) <= self.R * 0.95:
            self.tapped()

    def tapped(self):
        pass

    # ---- dial pieces
    def texture_ring(self, node, fn, z=0, period=None, clockwise=True, alpha=1.0):
        D = int(self._built_D)
        s = scene.SpriteNode(layer(D, fn), parent=node)
        s.z_position = z
        s.alpha = alpha
        if period:
            spin(s, period, clockwise)
        return s

    def sweep(self, node, r, span=1.1, z=2, alpha=0.35):
        """A radar wedge: bright leading edge at 12 o'clock, fading trail behind it."""
        steps = 28

        def draw(c):
            for k in range(steps):
                a1 = TOP - span * k / steps
                wedge(c, c, r, a1 - span / steps - 0.005, a1, 0.30 * (1 - k / float(steps)) ** 1.6)
            p = ui.Path()
            p.move_to(c, c)
            p.line_to(c, c - r)
            p.line_width = 1.2
            ui.set_color(ink(0.95))
            p.stroke()
        return self.texture_ring(node, draw, z=z, alpha=alpha)

    def label(self, node, s, size, font=MONO, alpha=0.9, y=0.0, z=5):
        lb = scene.LabelNode(s, font=(font, size), position=(0, y), parent=node)
        lb.z_position = z
        lb.color = INK
        lb.alpha = alpha
        return lb

    def shock(self, r_from=0.5, r_to=1.05, alpha=0.8, dur=0.7, width=2.0):
        """An expanding, fading ring from the dial centre."""
        if self.dial is None:
            return
        A = scene.Action
        R = self.R
        key = ('shock', int(width * 10))
        cache = getattr(self, '_tex_cache', None)
        if cache is None:
            cache = self._tex_cache = {}
        t = cache.get((key, int(self._built_D)))
        if t is None:
            D = int(self._built_D)
            t = cache[(key, D)] = layer(D, lambda c: ring(c, c, R * 0.98, 1.0, width))
        s = scene.SpriteNode(t, parent=self.dial)
        s.z_position = 8
        s.scale = r_from
        s.alpha = alpha
        s.run_action(A.sequence(
            A.group(A.scale_to(r_to, dur, _timing('TIMING_EASE_OUT')), A.fade_to(0, dur)),
            A.remove()))

    @staticmethod
    def punch(node, peak=1.18):
        A = scene.Action
        node.remove_all_actions()
        node.scale = 1.0
        node.run_action(A.sequence(A.scale_to(peak, 0.06),
                                   A.scale_to(1.0, 0.35, _timing('TIMING_EASE_BACK_OUT'))))

    @staticmethod
    def glow(node, peak, rest, dur=0.5):
        A = scene.Action
        node.remove_all_actions()
        node.alpha = peak
        node.run_action(A.fade_to(rest, dur))


def scene_view(scn):
    """A SceneView running scn behind the app's ui controls."""
    sv = scene.SceneView()
    sv.background_color = BG
    sv.frame_interval = 1
    sv.anti_alias = True
    sv.scene = scn
    return sv
