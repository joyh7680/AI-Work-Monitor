"""Starting at login, and finding out whether a saved window position is still on a screen."""
import ctypes as ct
from pathlib import Path
import plistlib
import sys

MAC = sys.platform == "darwin"
LABEL = "local.aiworkmonitor.dashboard"
AGENT = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "AIWorkMonitor"
SCRIPT = Path(__file__).resolve().with_name("dashboard.pyw")


def login_command(script=SCRIPT, python=None):
    """What to run at login: the Mac app itself when bundled, otherwise Python with the dashboard."""
    app = next((p for p in script.parents if p.suffix == ".app"), None)
    if MAC and app:
        return ["/usr/bin/open", str(app)]
    python = Path(python or sys.executable)
    if not MAC and python.with_name("pythonw.exe").exists():
        python = python.with_name("pythonw.exe")  # No console window.
    return [str(python), str(script)]


def starts_at_login():
    if MAC:
        return AGENT.is_file()
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, RUN_NAME)[0])
    except OSError:
        return False


def start_at_login(on):
    """Takes effect at the next login, for this user only."""
    if MAC:
        if on:
            AGENT.parent.mkdir(parents=True, exist_ok=True)
            AGENT.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": login_command(), "RunAtLoad": True}))
        else:
            AGENT.unlink(missing_ok=True)
        return
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, " ".join(f'"{part}"' for part in login_command()))
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def refresh_login():
    """Point the login entry at this copy when the one it named was moved or deleted."""
    if not starts_at_login():
        return
    if MAC:
        command = plistlib.loads(AGENT.read_bytes())["ProgramArguments"]
    else:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            command = winreg.QueryValueEx(key, RUN_NAME)[0].split('"')[1::2]
    if not all(Path(part).exists() for part in command):
        start_at_login(True)


def on_screen(x, y):
    """Whether a point is on a connected screen; a monitor may have been unplugged since."""
    try:
        if MAC:
            class Point(ct.Structure):
                _fields_ = [("x", ct.c_double), ("y", ct.c_double)]

            graphics = ct.cdll.LoadLibrary("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
            find = graphics.CGGetDisplaysWithPoint
            find.argtypes = [Point, ct.c_uint32, ct.c_void_p, ct.POINTER(ct.c_uint32)]
            count = ct.c_uint32()
            return find(Point(x, y), 0, None, ct.byref(count)) == 0 and count.value > 0
        from ctypes import wintypes as wt
        find = ct.WinDLL("user32").MonitorFromPoint
        find.restype, find.argtypes = wt.HANDLE, [wt.POINT, wt.DWORD]
        return bool(find(wt.POINT(int(x), int(y)), 0))  # MONITOR_DEFAULTTONULL
    except (OSError, AttributeError):
        return False
