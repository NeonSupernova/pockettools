"""ARKit world tracking and plane detection for Pythonista, polled, without simd or blocks.

objc_util cannot safely return ARKit's simd types (simd_float4x4 comes back in
vector registers, which ctypes does not model: a guaranteed hard crash). So
nothing here touches a simd return:

- the AR view is an ARSCNView; its SceneKit camera node (pointOfView) and the
  nodes it keeps for each anchor (nodeForAnchor:) expose worldTransform as
  SCNMatrix4, 16 plain floats returned through memory, which ctypes handles;
- a plane's outline comes from ARPlaneGeometry.boundaryVertices, a pointer
  to simd_float3 values (16-byte stride) read straight from memory;
- light comes from ARLightEstimate.ambientIntensity (a CGFloat).

Everything is polled from the main thread (session.currentFrame), so no
delegates or blocks are needed. The camera feed is shown in the host view,
which is also how iOS makes it obvious that the camera is in use.

Coordinates: ARKit world space, metres, y up. SCNMatrix4 is row-vector
(translation in m41..m43), so world = local * M.
"""
import logging
from ctypes import POINTER, Structure, c_double, c_float, c_long, c_ulong, c_void_p, cast

from objc_util import ObjCClass, load_framework, ns, on_main_thread

_log = logging.getLogger('pt.arkit')
TRACKING = {0: 'not available', 1: 'limited', 2: 'normal'}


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
            pts = [_apply(m, raw[4 * k], raw[4 * k + 1], raw[4 * k + 2]) for k in range(n)]
            align = 'v' if int(a.alignment(restype=c_long, argtypes=[])) == 1 else 'h'
            out.append({'id': str(a.identifier().UUIDString()), 'align': align, 'pts': pts})
        return out
