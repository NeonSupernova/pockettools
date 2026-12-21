"""A SceneKit view for Pythonista: draws scene_spec() primitives, with orbit/pan/zoom.

SCNView.allowsCameraControl gives one-finger orbit, two-finger pan and pinch
zoom for free. Positions and rotations are passed *in* as SCNVector3 (three
floats: a homogeneous float aggregate, which ctypes passes correctly on
arm64) with explicit argtypes; nothing here receives a struct return, which is
where objc_util crashes (see ptlib/arkit.py). No blocks, no delegates.
"""
import logging
import math
from ctypes import Structure, c_float

from objc_util import ObjCClass, load_framework, on_main_thread

_log = logging.getLogger('pt.scene3d')


class SCNVector3(Structure):
    _fields_ = [('x', c_float), ('y', c_float), ('z', c_float)]


def available():
    try:
        load_framework('SceneKit')
        ObjCClass('SCNView')
        return True
    except Exception as e:
        _log.info('SceneKit unavailable: %s', e)
        return False


def _color(hexcolor, alpha=1.0):
    h = hexcolor.lstrip('#')
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    return ObjCClass('UIColor').colorWithRed_green_blue_alpha_(r, g, b, alpha)


def _set_pos(node, x, y, z):
    node.setPosition_(SCNVector3(x, y, z), argtypes=[SCNVector3], restype=None)


def _set_euler(node, x, y, z):
    node.setEulerAngles_(SCNVector3(x, y, z), argtypes=[SCNVector3], restype=None)


class Scene3D(object):
    def __init__(self, host, background='#101419'):
        self.host = host
        self.background = background
        self.view = self.content = None
        self.error = None
        self.count = 0

    @on_main_thread
    def start(self):
        if self.view is not None:
            return True
        try:
            load_framework('SceneKit')
            host = self.host.objc_instance
            v = ObjCClass('SCNView').alloc().initWithFrame_options_(host.bounds(), None)
            v.setAutoresizingMask_(18)
            v.setAllowsCameraControl_(True)
            v.setAutoenablesDefaultLighting_(True)
            v.setBackgroundColor_(_color(self.background))
            v.setScene_(ObjCClass('SCNScene').scene())
            host.addSubview_(v)
            self.view = v
            return True
        except Exception as e:
            self.error = str(e)
            _log.warning('SceneKit start failed: %s', e)
            return False

    @on_main_thread
    def render(self, spec):
        """Replace the scene's content with spec['prims'] and frame the camera on it."""
        if self.view is None:
            return
        root = self.view.scene().rootNode()
        if self.content is not None:
            self.content.removeFromParentNode()
        Node, Box, Sphere = ObjCClass('SCNNode'), ObjCClass('SCNBox'), ObjCClass('SCNSphere')
        content = Node.node()
        for p in spec['prims']:
            sx, sy, sz = p['size']
            if p['kind'] == 'sphere':
                geom = Sphere.sphereWithRadius_(sx)
            else:
                geom = Box.boxWithWidth_height_length_chamferRadius_(sx, sy, sz, 0.0)
            mat = geom.firstMaterial()
            mat.diffuse().setContents_(_color(p['color']))
            if p['alpha'] < 1.0:
                mat.setTransparency_(p['alpha'])
                mat.setDoubleSided_(True)
            node = Node.nodeWithGeometry_(geom)
            node.setName_(p['name'])
            _set_pos(node, *p['pos'])
            if p.get('yaw'):
                _set_euler(node, 0.0, p['yaw'], 0.0)
            content.addChildNode_(node)
        # camera: above and in front of the room, pitched down at its centre
        cx, _, cz = spec['center']
        e = spec['extent']
        height, dist = e * 1.05, e * 1.25
        cam = Node.node()
        cam.setCamera_(ObjCClass('SCNCamera').camera())
        cam.camera().setZFar_(200.0)
        _set_pos(cam, cx, height, cz + dist)
        _set_euler(cam, -math.atan2(height, dist), 0.0, 0.0)
        content.addChildNode_(cam)
        root.addChildNode_(content)
        self.view.setPointOfView_(cam)
        self.content = content
        self.count = len(spec['prims'])

    @on_main_thread
    def stop(self):
        v, self.view, self.content = self.view, None, None
        if v is not None:
            try:
                v.setScene_(None)
                v.removeFromSuperview()
            except Exception:
                _log.exception('SceneKit stop failed')
