"""ARKit world tracking and plane detection for Pythonista, polled, without simd or blocks.

objc_util cannot safely return ARKit's simd types (simd_float4x4 comes back in
vector registers, which ctypes does not model: a guaranteed hard crash). So
nothing here touches a simd return:

- the AR view is an ARSCNView; its SceneKit camera node (pointOfView) and the
  nodes it keeps for each anchor (nodeForAnchor:) expose worldTransform as
  SCNMatrix4, 16 plain floats returned through memory, which ctypes handles;
- a plane's outline comes from ARPlaneGeometry.boundaryVertices, a pointer
  to simd_float3 values (16-byte stride) read straight from memory;
- light comes from ARLightEstimate.ambientIntensity (a CGFloat);
- what the crosshair points at comes from ARSCNView hitTest:types: as a distance
  (CGFloat) along the camera's view axis, never the result's simd transform.

Everything is polled from the main thread (session.currentFrame), so no
delegates or blocks are needed. The camera feed is shown in the host view,
which is also how iOS makes it obvious that the camera is in use.

Coordinates: ARKit world space, metres, y up. SCNMatrix4 is row-vector
(translation in m41..m43), so world = local * M.
"""
import logging
import math
from ctypes import POINTER, Structure, c_double, c_float, c_long, c_ulong, c_void_p, cast, string_at

from objc_util import CGPoint, ObjCClass, ObjCInstance, load_framework, ns, on_main_thread

_log = logging.getLogger('pt.arkit')
TRACKING = {0: 'not available', 1: 'limited', 2: 'normal'}
REASON = {1: 'initializing: move the phone slowly side to side', 2: 'moving too fast',
          3: 'too few details in view: more light, or aim at things with texture',
          4: 'relocalizing: go back to where you started'}
# ARHitTestResultType: featurePoint 1, estimatedHorizontalPlane 2, estimatedVerticalPlane 4,
# existingPlane 8, existingPlaneUsingExtent 16, existingPlaneUsingGeometry 32
HIT_FLOOR = 1 | 2 | 16
HIT_OBJECT = 1 | 2 | 4 | 8 | 16   # anything: feature points first, then planes
MAX_PTS = 24      # boundary points kept per plane
HIT_KIND = {1: 'feature point', 2: 'estimated surface', 4: 'estimated wall', 8: 'plane', 16: 'plane', 32: 'plane'}


class SCNMatrix4(Structure):
    _fields_ = [('m%d%d' % (i, j), c_float) for i in range(1, 5) for j in range(1, 5)]


def _load():
    load_framework('ARKit')
    load_framework('SceneKit')
    load_framework('AVFoundation')


def supported():
    try:
        _load()
        return bool(ObjCClass('ARWorldTrackingConfiguration').isSupported())
    except Exception as e:
        _log.info('ARKit unavailable: %s', e)
        return False


def _apply(m, x, y, z):
    return (x * m.m11 + y * m.m21 + z * m.m31 + m.m41,
            x * m.m12 + y * m.m22 + z * m.m32 + m.m42,
            x * m.m13 + y * m.m23 + z * m.m33 + m.m43)


class ARScanner(object):
    """Owns one AR session drawn into a ui.View. All methods run on the main thread."""

    def __init__(self, host):
        self.host = host          # ui.View that shows the camera
        self.view = None
        self.error = None

    @on_main_thread
    def start(self):
        if self.view is not None:
            return True
        try:
            _load()
            host = self.host.objc_instance
            v = ObjCClass('ARSCNView').alloc().initWithFrame_(host.bounds())
            v.setAutoresizingMask_(18)  # flexible width and height
            host.addSubview_(v)
            cfg = ObjCClass('ARWorldTrackingConfiguration').alloc().init()
            cfg.setPlaneDetection_(3)   # horizontal | vertical
            try:  # ARKit's tracked feature points as yellow dots: shows where it can see detail
                v.setDebugOptions_(1 << 30, argtypes=[c_ulong], restype=None)
            except Exception:
                _log.info('AR: feature point display unavailable')
            _log.info('AR: runWithConfiguration')
            v.session().runWithConfiguration_(cfg)
            self.view = v
            return True
        except Exception as e:
            self.error = str(e)
            _log.warning('AR start failed: %s', e)
            return False

    @on_main_thread
    def stop(self):
        v, self.view = self.view, None
        if v is not None:
            try:
                v.session().pause()
                v.removeFromSuperview()
            except Exception:
                _log.exception('AR stop failed')

    @on_main_thread
    def camera_permission(self):
        """'authorized' / 'denied' / 'restricted' / 'not determined' for the camera."""
        try:
            n = int(ObjCClass('AVCaptureDevice').authorizationStatusForMediaType_(ns('vide'), restype=c_long,
                                                                                 argtypes=[c_void_p]))
        except Exception as e:
            return 'unknown (%s)' % e
        return {0: 'not determined', 1: 'restricted', 2: 'denied', 3: 'authorized'}.get(n, str(n))

    def _frame(self):
        if self.view is None:
            return None
        return self.view.session().currentFrame()

    @on_main_thread
    def tracking(self):
        f = self._frame()
        if f is None:
            return 'starting'
        return TRACKING.get(int(f.camera().trackingState(restype=c_long, argtypes=[])), 'unknown')

    @on_main_thread
    def snapshot(self):
        """Everything the survey needs each tick, in ONE trip to the main thread:
        {'tracking', 'reason', 'pos': (x, y, z) or None, 'dir': unit view direction or None}."""
        out = {'tracking': 'starting', 'reason': '', 'pos': None, 'dir': None}
        if self.view is None:
            return out
        f = self.view.session().currentFrame()
        if f is not None:
            cam = f.camera()
            out['tracking'] = TRACKING.get(int(cam.trackingState(restype=c_long, argtypes=[])), 'unknown')
            if out['tracking'] == 'limited':
                out['reason'] = REASON.get(int(cam.trackingStateReason(restype=c_long, argtypes=[])), '')
        node = self.view.pointOfView()
        if node is not None:
            m = node.worldTransform(restype=SCNMatrix4, argtypes=[])
            d = (-m.m31, -m.m32, -m.m33)
            n = (d[0] ** 2 + d[1] ** 2 + d[2] ** 2) ** 0.5 or 1.0
            out['pos'], out['dir'] = (m.m41, m.m42, m.m43), (d[0] / n, d[1] / n, d[2] / n)
        return out

    @on_main_thread
    def show_marks(self, corners, floor_y, closed, color=(0.35, 0.85, 0.9)):
        """Draw marked corners (spheres) and the walls between them (lines on the floor) in the
        camera view, in AR world coordinates. Replaces what was drawn before."""
        if self.view is None:
            return
        from ptlib.scene3d import SCNVector3
        old = getattr(self, '_marks', None)
        if old is not None:
            old.removeFromParentNode()
            self._marks = None
        if not corners or floor_y is None:
            return
        Node, Box, Sphere = ObjCClass('SCNNode'), ObjCClass('SCNBox'), ObjCClass('SCNSphere')
        col = ObjCClass('UIColor').colorWithRed_green_blue_alpha_(color[0], color[1], color[2], 1.0)
        group = Node.node()

        def add(geom, x, y, z, yaw=0.0):
            geom.firstMaterial().diffuse().setContents_(col)
            nd = Node.nodeWithGeometry_(geom)
            nd.setPosition_(SCNVector3(x, y, z), argtypes=[SCNVector3], restype=None)
            if yaw:
                nd.setEulerAngles_(SCNVector3(0.0, yaw, 0.0), argtypes=[SCNVector3], restype=None)
            group.addChildNode_(nd)
        for x, z in corners:
            add(Sphere.sphereWithRadius_(0.035), x, floor_y + 0.03, z)
        pairs = list(zip(corners, corners[1:])) + ([(corners[-1], corners[0])] if closed else [])
        for (ax, az), (bx, bz) in pairs:
            length = math.hypot(bx - ax, bz - az)
            if length > 0.05:
                add(Box.boxWithWidth_height_length_chamferRadius_(length, 0.012, 0.025, 0.0),
                    (ax + bx) / 2.0, floor_y + 0.01, (az + bz) / 2.0, -math.atan2(bz - az, bx - ax))
        self.view.scene().rootNode().addChildNode_(group)
        self._marks = group

    @on_main_thread
    def show_prims(self, key, prims, place, floor_y):
        """Draw twin3d primitives (room metres, y up from the floor) into the camera view.

        place: (x, z, yaw) of the room frame in AR world (twin3d.room_to_world). One group
        node per key; calling again replaces that group, prims=None just removes it."""
        if self.view is None:
            return 0
        from ptlib.scene3d import SCNVector3, _color
        groups = self.__dict__.setdefault('_groups', {})
        old = groups.pop(key, None)
        if old is not None:
            old.removeFromParentNode()
        if not prims or place is None or floor_y is None:
            return 0
        Node, Box, Sphere = ObjCClass('SCNNode'), ObjCClass('SCNBox'), ObjCClass('SCNSphere')
        group = Node.node()
        group.setPosition_(SCNVector3(place[0], floor_y, place[1]), argtypes=[SCNVector3], restype=None)
        group.setEulerAngles_(SCNVector3(0.0, place[2], 0.0), argtypes=[SCNVector3], restype=None)
        for p in prims:
            sx, sy, sz = p['size']
            geom = Sphere.sphereWithRadius_(sx) if p['kind'] == 'sphere' else \
                Box.boxWithWidth_height_length_chamferRadius_(sx, sy, sz, 0.0)
            mat = geom.firstMaterial()
            mat.diffuse().setContents_(_color(p['color']))
            mat.setLightingModelName_(ns('constant'))  # flat colour: paint, not shaded objects
            if p['alpha'] < 1.0:
                mat.setTransparency_(p['alpha'])
                mat.setDoubleSided_(True)
                mat.setWritesToDepthBuffer_(False)
            nd = Node.nodeWithGeometry_(geom)
            x, y, z = p['pos']
            nd.setPosition_(SCNVector3(x, y, z), argtypes=[SCNVector3], restype=None)
            if p.get('yaw'):
                nd.setEulerAngles_(SCNVector3(0.0, p['yaw'], 0.0), argtypes=[SCNVector3], restype=None)
            if p.get('label'):
                nd.addChildNode_(self._label(p['label'], p.get('label_color', '#E9EFF3'), sy / 2.0 + 0.06))
            group.addChildNode_(nd)
        self.view.scene().rootNode().addChildNode_(group)
        groups[key] = group
        return len(prims)

    def _label(self, text, color, lift):
        """A small text label above a primitive that always faces the camera."""
        from ptlib.scene3d import SCNVector3, _color
        t = ObjCClass('SCNText').textWithString_extrusionDepth_(ns(text), 0.0)
        t.setFont_(ObjCClass('UIFont').boldSystemFontOfSize_(10.0))
        t.firstMaterial().diffuse().setContents_(_color(color))
        t.firstMaterial().setLightingModelName_(ns('constant'))
        t.firstMaterial().setDoubleSided_(True)
        nd = ObjCClass('SCNNode').nodeWithGeometry_(t)
        k = 0.006  # 10 pt text -> about 6 cm tall
        nd.setScale_(SCNVector3(k, k, k), argtypes=[SCNVector3], restype=None)
        nd.setPosition_(SCNVector3(-len(text) * 2.9 * k, 0.0, 0.0), argtypes=[SCNVector3],
                        restype=None)  # roughly centred over the holder
        holder = ObjCClass('SCNNode').node()
        holder.setPosition_(SCNVector3(0.0, lift, 0.0), argtypes=[SCNVector3], restype=None)
        holder.addChildNode_(nd)
        bb = ObjCClass('SCNBillboardConstraint').billboardConstraint()
        bb.setFreeAxes_(2, argtypes=[c_ulong], restype=None)  # turn about the vertical only: stays upright
        holder.setConstraints_(ns([bb]))
        return holder

    @on_main_thread
    def reason(self):
        """Why tracking is limited, in words ('' when it is not)."""
        f = self._frame()
        if f is None:
            return ''
        return REASON.get(int(f.camera().trackingStateReason(restype=c_long, argtypes=[])), '')

    @on_main_thread
    def ray(self):
        """((x, y, z), (dx, dy, dz)): camera position and unit view direction, or None."""
        node = self.view.pointOfView() if self.view is not None else None
        if node is None:
            return None
        m = node.worldTransform(restype=SCNMatrix4, argtypes=[])
        d = (-m.m31, -m.m32, -m.m33)
        n = (d[0] ** 2 + d[1] ** 2 + d[2] ** 2) ** 0.5 or 1.0
        return (m.m41, m.m42, m.m43), (d[0] / n, d[1] / n, d[2] / n)

    @on_main_thread
    def snapshot_jpeg(self, quality=0.85):
        """JPEG bytes of the camera image as shown, without our overlay or feature points; or None."""
        if self.view is None:
            return None
        v = self.view
        hidden = [g for g in list(self.__dict__.get('_groups', {}).values()) + [getattr(self, '_marks', None)]
                  if g is not None]
        for g in hidden:
            g.setHidden_(True)
        v.setDebugOptions_(0, argtypes=[c_ulong], restype=None)
        try:
            img = v.snapshot()
        finally:
            v.setDebugOptions_(1 << 30, argtypes=[c_ulong], restype=None)
            for g in hidden:
                g.setHidden_(False)
        if img is None:
            return None
        from objc_util import c
        fn = c.UIImageJPEGRepresentation
        fn.restype, fn.argtypes = c_void_p, [c_void_p, c_double]
        ptr = fn(img.ptr, quality)
        if not ptr:
            return None
        data = ObjCInstance(ptr)
        n = int(data.length(restype=c_ulong, argtypes=[]))
        buf = data.bytes(restype=c_void_p, argtypes=[])
        return string_at(buf, n) if buf and n else None

    @on_main_thread
    def hit(self, types=HIT_FLOOR):
        """(distance in m, kind) of the nearest thing ARKit finds under the view centre, or None."""
        if self.view is None:
            return None
        b = self.view.bounds()
        ptr = self.view.hitTest_types_(CGPoint(b.size.width / 2.0, b.size.height / 2.0), types,
                                       restype=c_void_p, argtypes=[CGPoint, c_ulong])
        if not ptr:
            return None
        res = ObjCInstance(ptr)
        if not res.count():
            return None
        r = res.objectAtIndex_(0)
        kind = int(r.type(restype=c_ulong, argtypes=[]))
        return float(r.distance(restype=c_double, argtypes=[])), HIT_KIND.get(kind, 'surface')

    @on_main_thread
    def pose(self):
        """(x, y, z, forward_x, forward_z) of the phone in world space, or None."""
        if self.view is None:
            return None
        node = self.view.pointOfView()
        if node is None:
            return None
        m = node.worldTransform(restype=SCNMatrix4, argtypes=[])
        return (m.m41, m.m42, m.m43, -m.m31, -m.m33)  # the camera looks down its -z axis

    @on_main_thread
    def light(self):
        """ARKit's ambient light estimate in lumens (1000 is neutral), or None."""
        f = self._frame()
        est = f.lightEstimate() if f is not None else None
        if est is None:
            return None
        return float(est.ambientIntensity(restype=c_double, argtypes=[]))

    @on_main_thread
    def planes(self):
        """[{'id', 'align': 'h'|'v', 'pts': [(x, y, z), ...]}] in world space."""
        f = self._frame()
        if f is None:
            return []
        Plane = ObjCClass('ARPlaneAnchor')
        anchors = f.anchors()
        out = []
        for i in range(anchors.count()):
            a = anchors.objectAtIndex_(i)
            if not a.isKindOfClass_(Plane):
                continue
            node = self.view.nodeForAnchor_(a)
            geo = a.geometry()
            if node is None or geo is None:
                continue
            n = int(geo.boundaryVertexCount(restype=c_ulong, argtypes=[]))
            ptr = geo.boundaryVertices(restype=c_void_p, argtypes=[])
            if not n or not ptr:
                continue
            raw = cast(ptr, POINTER(c_float * (4 * n))).contents  # simd_float3: x, y, z, padding
            m = node.worldTransform(restype=SCNMatrix4, argtypes=[])
            step = max(1, n // MAX_PTS)  # outlines can have hundreds of points: keep this call short
            pts = [_apply(m, raw[4 * k], raw[4 * k + 1], raw[4 * k + 2]) for k in range(0, n, step)]
            align = 'v' if int(a.alignment(restype=c_long, argtypes=[])) == 1 else 'h'
            out.append({'id': str(a.identifier().UUIDString()), 'align': align, 'pts': pts})
        return out
