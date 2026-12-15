"""Bring a Claude Code session back to the front, wherever it runs.

The hook records where each session runs. This module tries the most precise way first:
a terminal tab (Orca, tmux, iTerm2, Terminal), then the project folder in an editor
(VS Code family, JetBrains, Zed), then the app itself. When nothing fits it returns False
and the dashboard offers the resume command instead.
"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MAC = sys.platform == "darwin"
BUNDLE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
UUID = re.compile(r"[0-9A-F]{8}(?:-[0-9A-F]{4}){3}-[0-9A-F]{12}", re.I)
ORCA_BUNDLE = "com.stablyai.orca"
ORCA_APP = "/Applications/Orca.app/Contents/Resources/bin/orca"
# Editors whose window is found by opening the project folder.
EDITORS = ("com.microsoft.VSCode", "com.microsoft.VSCodeInsiders", "com.vscodium", "com.todesktop.",
           "com.exafunction.windsurf", "dev.zed.Zed", "com.jetbrains.", "com.google.android.studio",
           "com.trae.app", "com.kiro.")


def run(args, timeout=5):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=True).stdout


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
    folder = cwd.rstrip("/")
    def inside(t):
        root = (t.get("worktreePath") or "").rstrip("/")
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


def open_session(origin, cwd="", run=run, title=""):
    """Return True when the session's window was brought forward."""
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
