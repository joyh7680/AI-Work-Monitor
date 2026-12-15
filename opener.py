"""Bring a Claude Code session back to the front, wherever it runs.

The hook records where each session runs. This module tries the most precise way first:
a terminal tab (Orca, tmux, iTerm2, Terminal), then the project folder in an editor
(VS Code family, JetBrains, Zed), then the app itself. When nothing fits it returns False
and the dashboard offers the resume command instead.

On Windows the hook records the process that owns the session's window instead, so
after Orca this module raises that window and, for editors, opens the project folder
with the editor's command line.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
BUNDLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
SAFE = re.compile(r"[^A-Za-z0-9._:/@%+=,-]")  # What the hook keeps of a name (monitor_hook.SAFE).
UUID = re.compile(r"[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}", re.I)
ORCA_BUNDLE = "com.stablyai.orca"
ORCA_APP = "/Applications/Orca.app/Contents/Resources/bin/orca"
# Editors whose window is found by opening the project folder.
EDITORS = ("com.microsoft.VSCode", "com.microsoft.VSCodeInsiders", "com.vscodium", "com.todesktop.",
           "com.exafunction.windsurf", "dev.zed.Zed", "com.jetbrains.", "com.google.android.studio",
           "com.trae.app", "com.kiro.")
# Windows editors by executable name (as the hook stores it, spaces removed) and their command line.
WIN_EDITORS = {"code.exe": "code", "code-insiders.exe": "code-insiders", "cursor.exe": "cursor",
               "windsurf.exe": "windsurf", "vscodium.exe": "codium", "trae.exe": "trae", "kiro.exe": "kiro",
               "zed.exe": "zed"}
# Characters cmd.exe would interpret when an editor's command line is a .cmd script.
CMD_META = re.compile(r'["%&|<>^!\r\n]')


def run(args, timeout=5):
    # CREATE_NO_WINDOW keeps console tools such as the Orca CLI from flashing a window on Windows.
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def start(args):
    """Launch without waiting, for an editor that may stay running when it was closed before."""
    subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def script(lines, run=run):
    return run(["/usr/bin/osascript", "-e", "\n".join(lines)]).strip() == "ok"


def orca(pane, run=run):
    cli = shutil.which("orca") or (ORCA_APP if os.path.exists(ORCA_APP) else None)
    if not cli or ":" not in pane:
        return False
    terminals = json.loads(run([cli, "terminal", "list", "--json"], timeout=8))["result"]["terminals"]
    tab, leaf = pane.split(":", 1)
    handle = next((t.get("handle") for t in terminals if t.get("tabId") == tab and t.get("leafId") == leaf), None)
    if not handle:
        return False
    run([cli, "terminal", "switch", "--terminal", handle], timeout=8)
    return True


def orca_guess(cwd, title, run=run):
    """Without a hook record, find the Orca terminal by the session's folder and title.

    Claude Code names its terminal after the session's title, so among the Claude
    terminals open in that folder the one with the same title is the session. Returns
    False rather than guess when the choice is not clear.
    """
    cli = shutil.which("orca") or (ORCA_APP if os.path.exists(ORCA_APP) else None)
    if not cli or not cwd:
        return False
    terminals = json.loads(run([cli, "terminal", "list", "--json"], timeout=8))["result"]["terminals"]
    def norm(path):
        # Windows paths may use either slash and ignore case.
        return path.replace("\\", "/").rstrip("/").lower() if WINDOWS else path.rstrip("/")
    folder = norm(cwd)
    def inside(t):
        root = norm(t.get("worktreePath") or "")
        return bool(root) and (folder == root or folder.startswith(root + "/"))
    found = [t for t in terminals if t.get("connected") and t.get("agentIdentity") == "claude" and inside(t)]
    name = title.strip()
    if name:
        named = [t for t in found if (t.get("title") or "").lstrip("✳ ").strip() == name]
        found = named or (found if len(found) == 1 else [])
    if len(found) != 1 or not found[0].get("handle"):
        return False
    run([cli, "terminal", "switch", "--terminal", found[0]["handle"]], timeout=8)
    return True


def tmux(socket, pane, run=run):
    if not re.fullmatch(r"%\d+", pane) or not shutil.which("tmux"):
        return False
    base = ["tmux"] + (["-S", socket] if socket else [])
    run(base + ["select-window", "-t", pane])
    run(base + ["select-pane", "-t", pane])
    return True


def iterm(session, run=run):
    uid = session.split(":", 1)[-1]
    if not UUID.fullmatch(uid):
        return False
    return script([
        'tell application "iTerm2"',
        ' repeat with w in windows', '  repeat with t in tabs of w', '   repeat with s in sessions of t',
        f'    if unique id of s is "{uid}" then',
        '     select w', '     tell t to select', '     tell s to select', '     activate', '     return "ok"',
        '    end if', '   end repeat', '  end repeat', ' end repeat', 'end tell', 'return "none"'], run)


def terminal(device, run=run):
    if not re.fullmatch(r"/dev/ttys?\d+", device):
        return False
    return script([
        'tell application "Terminal"',
        ' repeat with w in windows', '  repeat with t in tabs of w',
        f'   if tty of t is "{device}" then',
        '    set selected of t to true', '    set index of w to 1', '    activate', '    return "ok"',
        '   end if', '  end repeat', ' end repeat', 'end tell', 'return "none"'], run)


def editor(bundle, origin):
    return (bundle.startswith(EDITORS) or origin.get("term") == "vscode"
            or origin.get("jetbrains", "").startswith("JetBrains"))


def user32():
    import ctypes
    from ctypes import wintypes as wt
    user = ctypes.WinDLL("user32")
    for name, args in (("IsWindowVisible", [wt.HWND]), ("IsIconic", [wt.HWND]), ("ShowWindow", [wt.HWND, ctypes.c_int]),
                       ("SetForegroundWindow", [wt.HWND]), ("BringWindowToTop", [wt.HWND]),
                       ("GetWindow", [wt.HWND, wt.UINT]), ("GetWindowTextLengthW", [wt.HWND]),
                       ("GetWindowTextW", [wt.HWND, wt.LPWSTR, ctypes.c_int]),
                       ("GetWindowThreadProcessId", [wt.HWND, ctypes.POINTER(wt.DWORD)]),
                       ("AttachThreadInput", [wt.DWORD, wt.DWORD, wt.BOOL])):
        getattr(user, name).argtypes = args
    user.GetForegroundWindow.restype = user.GetWindow.restype = wt.HWND
    return user


def process_name(pid):
    """The executable name of a running process, "" when it is gone or cannot be read."""
    import ctypes
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wt.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return ""
        return path.value.replace("/", "\\").rsplit("\\", 1)[-1]
    finally:
        kernel.CloseHandle(handle)


def windows_of(pid, user, folder=""):
    """Visible top-level windows of a process, front first; one titled with the folder's name leads."""
    import ctypes
    from ctypes import wintypes as wt
    found = []
    owner = wt.DWORD()

    @getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, _):
        owner.value = 0
        user.GetWindowThreadProcessId(hwnd, ctypes.pointer(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd) and not user.GetWindow(hwnd, 4):  # GW_OWNER
            size = user.GetWindowTextLengthW(hwnd)
            text = ctypes.create_unicode_buffer(size + 1)
            user.GetWindowTextW(hwnd, text, size + 1)
            found.append((hwnd, text.value))
        return True

    user.EnumWindows(visit, 0)
    name = Path(folder.replace("\\", "/")).name.lower() if folder else ""
    found.sort(key=lambda w: not (name and name in w[1].lower()))
    return [hwnd for hwnd, _ in found]


def raise_window(hwnd, user):
    """Restore and focus a window. Windows refuses focus to a background app unless it borrows
    the foreground thread's input or a key was just pressed, so both are tried before giving up."""
    import ctypes
    if user.IsIconic(hwnd):
        user.ShowWindow(hwnd, 9)  # SW_RESTORE
    if user.SetForegroundWindow(hwnd):
        return True
    front = user.GetForegroundWindow()
    thread = user.GetWindowThreadProcessId(front, None) if front else 0
    me = ctypes.windll.kernel32.GetCurrentThreadId() if hasattr(ctypes, "windll") else 0
    attached = bool(thread and me and thread != me and user.AttachThreadInput(me, thread, True))
    try:
        user.keybd_event(0x12, 0, 0, 0)  # Alt down counts as user input and lifts the focus lock.
        user.BringWindowToTop(hwnd)
        done = bool(user.SetForegroundWindow(hwnd))
        user.keybd_event(0x12, 0, 2, 0)  # Alt up
    finally:
        if attached:
            user.AttachThreadInput(me, thread, False)
    return done


def win_editor(exe, cwd):
    """Open the project folder with the editor's command line, which focuses its window."""
    exe = exe.lower()
    name = WIN_EDITORS.get(exe) or (exe[:-6] if exe.endswith("64.exe") else "")  # JetBrains: idea64.exe
    cli = shutil.which(name) if name else None
    if not cli or not cwd or not Path(cwd).is_dir():
        return False
    if cli.lower().endswith((".cmd", ".bat")) and CMD_META.search(cwd):
        return False  # cmd.exe would read these characters in the folder name as commands.
    start([cli, cwd])
    return True


def open_windows(origin, cwd, run, title, user=None):
    steps = []
    if origin.get("orca"):
        steps.append(lambda: orca(origin["orca"], run))
    exe = origin.get("exe", "")
    if not origin.get("orca") and exe.lower() in ("", "orca.exe"):
        steps.append(lambda: orca_guess(cwd, title, run))
    if origin.get("window", "").isdigit():
        def front():
            pid = int(origin["window"])
            # The terminal may have closed and its process number gone to another program since.
            if exe and SAFE.sub("", process_name(pid)).lower() != exe.lower():
                return False
            api = user or user32()
            return any(raise_window(hwnd, api) for hwnd in windows_of(pid, api, cwd)[:1])
        steps.append(front)
    if exe:
        steps.append(lambda: win_editor(exe, cwd))
    for step in steps:
        try:
            if step():
                return True
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError):
            continue
    return False


def open_session(origin, cwd="", run=run, title="", user=None):
    """Return True when the session's window was brought forward."""
    if WINDOWS:
        return open_windows(origin or {}, cwd, run, title, user)
    if not MAC:
        return False
    origin = origin or {}
    bundle = origin.get("bundle", "")
    bundle = bundle if BUNDLE.fullmatch(bundle) else ""
    steps = []
    if origin.get("orca"):
        steps.append(lambda: orca(origin["orca"], run))
    if origin.get("tmux_pane"):
        steps.append(lambda: tmux(origin.get("tmux", "").split(",")[0], origin["tmux_pane"], run))
    if origin.get("iterm") and bundle in ("", "com.googlecode.iterm2"):
        steps.append(lambda: iterm(origin["iterm"], run))
    if origin.get("tty") and bundle == "com.apple.Terminal":
        steps.append(lambda: terminal(origin["tty"], run))
    if not origin.get("orca") and bundle in ("", ORCA_BUNDLE):
        steps.append(lambda: orca_guess(cwd, title, run) and (bundle or ORCA_BUNDLE))
    for step in steps:
        try:
            found = step()
            if found:
                front = found if isinstance(found, str) else bundle
                if front:
                    run(["/usr/bin/open", "-b", front])
                return True
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            continue
    if not bundle:
        return False
    args = ["/usr/bin/open", "-b", bundle]
    if editor(bundle, origin) and cwd and Path(cwd).is_dir():
        args.append(cwd)
    try:
        run(args)
    except (OSError, subprocess.SubprocessError):
        return False
    return True
