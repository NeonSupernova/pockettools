"""Ambient light from the camera's auto-exposure, as EV100, via AVFoundation.

A photo's pixels can't measure light: auto-exposure normalises them. The
exposure the camera chose can: EV100 = log2(N^2 / t) - log2(ISO / 100), with
N the aperture, t the shutter time and ISO the gain. +1 EV is twice the
light. It describes what the lens sees, so readings are only comparable with
the phone held the same way; the survey uses the front camera with the phone
flat, screen up (facing the ceiling and lights).

No ObjC blocks and no sample-buffer delegate: a capture session with an
input and an idle video output is enough for auto-exposure to run, and the
values are read as properties. Struct and float returns pass explicit
restypes (a wrong guess is a hard crash, see launcher.py). iOS shows its
green camera-in-use dot while this runs, which is the point: active sensing
must be visible.
"""
import logging
import math
import threading
import time
from ctypes import Structure, c_float, c_int32, c_int64, c_uint32

from objc_util import ObjCClass, load_framework

_log = logging.getLogger('pt.camlight')
FRONT, BACK = 2, 1


class CMTime(Structure):
    _fields_ = [('value', c_int64), ('timescale', c_int32), ('flags', c_uint32), ('epoch', c_int64)]


def ev100(aperture, seconds, iso):
    if aperture <= 0 or seconds <= 0 or iso <= 0:
        return None
    return math.log2(aperture * aperture / seconds) - math.log2(iso / 100.0)


_graveyard = []        # stopped capture sessions are kept, not freed: see stop()
_last_stop = [0.0]
_global = threading.Lock()  # one camera session starting or stopping at a time, app-wide


class LightMeter(object):
    def __init__(self, position=FRONT):
        self.position = position
        self.session = self.device = None
        self.error = None
        self._lock = threading.Lock()

    @property
    def running(self):
        return self.session is not None

    def start(self):
        """Blocking (startRunning takes a moment): call from a background thread."""
        wait = 1.5 - (time.time() - _last_stop[0])
        if wait > 0:   # the previous survey's session may still be winding down
            time.sleep(wait)
        with self._lock, _global:
            if self.session is not None:
                return True
            try:
                load_framework('AVFoundation')
                Dev = ObjCClass('AVCaptureDevice')
                dev = Dev.defaultDeviceWithDeviceType_mediaType_position_(
                    'AVCaptureDeviceTypeBuiltInWideAngleCamera', 'vide', self.position)
                if dev is None:
                    dev = Dev.defaultDeviceWithMediaType_('vide')
                if dev is None:
                    raise RuntimeError('no camera')
                inp = ObjCClass('AVCaptureDeviceInput').deviceInputWithDevice_error_(dev, None)
                if inp is None:
                    raise RuntimeError('camera access denied or camera in use')
                sess = ObjCClass('AVCaptureSession').alloc().init()
                sess.setSessionPreset_('AVCaptureSessionPresetLow')
                if not sess.canAddInput_(inp):
                    raise RuntimeError('camera input refused')
                sess.addInput_(inp)
                out = ObjCClass('AVCaptureVideoDataOutput').alloc().init()
                if sess.canAddOutput_(out):
                    sess.addOutput_(out)
                _log.info('light meter: startRunning')
                sess.startRunning()
                self.session, self.device, self.error = sess, dev, None
                return True
            except Exception as e:
                self.error = str(e)
                _log.warning('light meter unavailable: %s', e)
                return False

    def read(self):
        """{'ev', 'iso', 'exp', 'f'} or None."""
        d = self.device
        if d is None:
            return None
        try:
            t = d.exposureDuration(restype=CMTime, argtypes=[])
            secs = t.value / float(t.timescale) if t.timescale else 0.0
            iso = float(d.ISO(restype=c_float, argtypes=[]))
            n = float(d.lensAperture(restype=c_float, argtypes=[]))
        except Exception as e:
            self.error = str(e)
            _log.warning('light meter read failed: %s', e)
            return None
        ev = ev100(n, secs, iso)
        return None if ev is None else {'ev': round(ev, 2), 'iso': round(iso), 'exp': secs, 'f': n}

    def stop(self):
        with self._lock:
            s, self.session, self.device = self.session, None, None
        if s is not None:
            with _global:
                try:
                    _log.info('light meter: stopRunning')
                    s.stopRunning()
                except Exception:
                    _log.exception('stopRunning failed')
                _graveyard.append(s)   # freeing it while AVFoundation winds down can crash natively
                _last_stop[0] = time.time()
