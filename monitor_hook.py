"""Claude Code hook for AI Work Monitor.

Claude Code runs this script on its hook events and passes the event as JSON on stdin.
It writes one small file per session with the state the log cannot show and where the
session runs. It never stores prompts, tool input or output, and never blocks Claude:
every failure ends silently with exit code 0, and it prints nothing, so it never makes
a permission decision.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

THREAD = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
SAFE = re.compile(r"[^A-Za-z0-9._:/@%+=,-]")
WAITING = {"permission_prompt", "elicitation_dialog", "elicitation_url_dialog", "agent_needs_input"}
EVENTS = {
    "UserPromptSubmit": "active",
    "PreToolUse": "active",
    "PostToolUse": "active",
    "PostToolUseFailure": "active",
    "PermissionDenied": "active",
    "PermissionRequest": "waiting",
    "Stop": "done",
    "StopFailure": "stopped",
}
# Environment variables that tell the dashboard how to bring the session back.
ORIGIN = {
    "orca": "ORCA_PANE_KEY",
    "iterm": "ITERM_SESSION_ID",
    "term": "TERM_PROGRAM",
    "bundle": "__CFBundleIdentifier",
    "tmux": "TMUX",
    "tmux_pane": "TMUX_PANE",
    "jetbrains": "TERMINAL_EMULATOR",
    "wt": "WT_SESSION",
}


def folder():
    if sys.platform == "darwin":
        root = Path.home() / "Library" / "Application Support"
    else:
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    return root / "AIWorkMonitor" / "hooks"


def tty():
    """The terminal device of Claude Code's shell, which Terminal.app tabs are known by."""
    if sys.platform == "win32":
        return ""
    try:
        out = subprocess.run(["ps", "-o", "tty=", "-p", str(os.getppid())],
                             capture_output=True, text=True, timeout=1).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return "/dev/" + out if re.fullmatch(r"ttys?\d+", out) else ""


def nearest_window(parents, windowed, pid):
    """Walk up from pid to the first ancestor that owns a visible window; 0 if none."""
    seen = set()
    pid = parents.get(pid, 0)
    while pid and pid not in seen and len(seen) < 64:
        if pid in windowed:
            return pid
        seen.add(pid)
        pid = parents.get(pid, 0)
    return 0


def window_owner():
    """On Windows, the terminal or editor process whose window shows this session, as (pid, exe).

    Windows has no tty to look up later, so the hook records the nearest ancestor of
    Claude Code that owns a visible top-level window (Windows Terminal, the console,
    VS Code, a JetBrains IDE). Returns (0, "") elsewhere or when nothing is found.
    """
    if sys.platform != "win32":
        return 0, ""
    import ctypes
    from ctypes import wintypes as wt

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
                    ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", wt.LONG), ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260)]

    kernel, user = ctypes.WinDLL("kernel32"), ctypes.WinDLL("user32")
    kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return 0, ""
    parents, names = {}, {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            parents[entry.th32ProcessID] = entry.th32ParentProcessID
            names[entry.th32ProcessID] = entry.szExeFile
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    windowed = set()
    owner = wt.DWORD()
    user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user.IsWindowVisible.argtypes = [wt.HWND]

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        if user.IsWindowVisible(hwnd) and user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner)):
            windowed.add(owner.value)
        return True

    user.EnumWindows(visit, 0)
    pid = nearest_window(parents, windowed, os.getpid())
    return pid, names.get(pid, "") if pid else ""


def record(event):
    session = str(event.get("session_id") or "")
    name = event.get("hook_event_name")
    if not THREAD.fullmatch(session) or event.get("agent_id"):
        return None, None
    if name == "Notification":
        state = "waiting" if event.get("notification_type") in WAITING else None
    else:
        state = EVENTS.get(name)
    if not state:
        return None, None
    origin = {key: SAFE.sub("", os.environ.get(var, ""))[:200] for key, var in ORIGIN.items()}
    origin["tty"] = tty()
    try:
        pid, exe = window_owner()
    except Exception:
        pid, exe = 0, ""
    if pid:
        origin["window"], origin["exe"] = str(pid), SAFE.sub("", exe)[:80]
    row = {"session": session, "event": name, "state": state, "at": time.time(),
           "origin": {k: v for k, v in origin.items() if v}}
    return session, row


def main():
    try:
        session, row = record(json.load(sys.stdin))
        if not row:
            return
        target = folder()
        target.mkdir(parents=True, exist_ok=True)
        temp = target / f".{session}.{os.getpid()}.tmp"
        temp.write_text(json.dumps(row), encoding="utf-8")
        temp.replace(target / f"{session}.json")
    except Exception:
        pass


if __name__ == "__main__":
    main()
