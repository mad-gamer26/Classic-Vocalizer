# The ctypes binding for classicVocalizer.dll.

import ctypes
import os

DLL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "classicVocalizer.dll")

CVAudioCallback = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int16), ctypes.c_size_t
)
CVMarkerCallback = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p)

_lib = None


def load():
    global _lib
    if _lib is not None:
        return _lib
    lib = ctypes.CDLL(DLL)
    lib.cv_engine_create_dirs.restype = ctypes.c_void_p
    lib.cv_engine_create_dirs.argtypes = [ctypes.c_char_p] * 6 + [ctypes.c_char_p, ctypes.c_size_t]
    lib.cv_engine_destroy.argtypes = [ctypes.c_void_p]
    for name in ("cv_engine_voice_name", "cv_engine_language_name", "cv_engine_last_error"):
        fn = getattr(lib, name)
        fn.restype = ctypes.c_char_p
        fn.argtypes = [ctypes.c_void_p]
    lib.cv_engine_sample_rate.restype = ctypes.c_int
    lib.cv_engine_sample_rate.argtypes = [ctypes.c_void_p]
    lib.cv_engine_set_prosody_scaled.restype = ctypes.c_int
    lib.cv_engine_set_prosody_scaled.argtypes = [
        ctypes.c_void_p, ctypes.c_double, ctypes.c_double, ctypes.c_int
    ]
    lib.cv_engine_speak.restype = ctypes.c_int
    lib.cv_engine_speak.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint16), ctypes.c_size_t,
        CVAudioCallback, CVMarkerCallback, ctypes.c_void_p,
    ]
    _lib = lib
    return lib


def available():
    return os.path.isfile(DLL)
