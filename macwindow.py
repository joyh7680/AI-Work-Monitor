"""Let the pinned dashboard float over full-screen apps on macOS.

Tk's -topmost keeps the window above others only in the current Space. A
full-screen app gets a Space of its own, so the window also has to join every
Space and be allowed beside full-screen windows. Tk has no option for that, so
this sets the AppKit window properties through the Objective-C runtime with
ctypes (no extra packages).
"""
import ctypes
import ctypes.util
import sys

CAN_JOIN_ALL_SPACES = 1 << 0
FULL_SCREEN_AUXILIARY = 1 << 8
FLOATING_LEVEL = 3   # NSFloatingWindowLevel
NORMAL_LEVEL = 0
REGULAR, ACCESSORY = 0, 1  # NSApplicationActivationPolicy


def _runtime():
    path = ctypes.util.find_library("objc")
    if sys.platform != "darwin" or not path:
        return None
    objc = ctypes.cdll.LoadLibrary(path)
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    return objc


def _send(objc, target, selector, *args, restype=ctypes.c_void_p, argtypes=()):
    function = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p, *argtypes)(
        ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value)
    return function(target, objc.sel_registerName(selector), *args)


def _app(objc):
    return _send(objc, objc.objc_getClass(b"NSApplication"), b"sharedApplication")


def set_accessory(on):
    """Hide (on) or show the Dock icon. Call it while the window is withdrawn:
    macOS lets only an accessory app's windows into another app's full-screen
    Space, and only for windows shown after the change."""
    objc = _runtime()
    if objc:
        _send(objc, _app(objc), b"setActivationPolicy:", ACCESSORY if on else REGULAR, argtypes=(ctypes.c_long,))


def float_window(title, on):
    """Let the app's window with this title join every Space beside full-screen apps (on), or not.

    Returns True when the window was found.
    """
    objc = _runtime()
    if not objc:
        return False
    windows = _send(objc, _app(objc), b"windows")
    found = False
    for index in range(_send(objc, windows, b"count", restype=ctypes.c_ulong)):
        window = _send(objc, windows, b"objectAtIndex:", index, argtypes=(ctypes.c_ulong,))
        name = _send(objc, window, b"title")
        text = _send(objc, name, b"UTF8String", restype=ctypes.c_char_p) if name else None
        if (text or b"").decode("utf-8", "replace") != title:
            continue
        behavior = CAN_JOIN_ALL_SPACES | FULL_SCREEN_AUXILIARY if on else 0
        _send(objc, window, b"setCollectionBehavior:", behavior, argtypes=(ctypes.c_ulong,))
        _send(objc, window, b"setLevel:", FLOATING_LEVEL if on else NORMAL_LEVEL, argtypes=(ctypes.c_long,))
        found = True
    return found


def activate(title):
    """Make the app active and its window with this title the key window, in front.

    Tk's focus_force does not activate an accessory app (the pinned dashboard has
    no Dock icon), so this asks AppKit directly. Returns True when the window was found.
    """
    objc = _runtime()
    if not objc:
        return False
    app = _app(objc)
    _send(objc, app, b"activateIgnoringOtherApps:", True, argtypes=(ctypes.c_bool,))
    windows = _send(objc, app, b"windows")
    found = False
    for index in range(_send(objc, windows, b"count", restype=ctypes.c_ulong)):
        window = _send(objc, windows, b"objectAtIndex:", index, argtypes=(ctypes.c_ulong,))
        name = _send(objc, window, b"title")
        text = _send(objc, name, b"UTF8String", restype=ctypes.c_char_p) if name else None
        if (text or b"").decode("utf-8", "replace") == title:
            _send(objc, window, b"makeKeyAndOrderFront:", None, argtypes=(ctypes.c_void_p,))
            found = True
    return found


def float_over_full_screen(root, on, done=None):
    """Pin (on) or unpin a Tk window above full-screen apps; the Dock icon hides while pinned."""
    if sys.platform != "darwin":
        return
    root.withdraw()
    set_accessory(on)

    def show():
        root.deiconify()
        float_window(root.title(), on)
        root.attributes("-topmost", on)
        if done:
            done()
    root.after(150, show)
