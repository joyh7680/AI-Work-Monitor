"""Add or remove the AI Work Monitor hook in Claude Code's user settings.

Only entries whose command runs monitor_hook.py are touched. Other hooks, such as
those of Orca or a desktop pet, stay exactly as they are.
"""
import json
import os
import shutil
import sys
from pathlib import Path, PureWindowsPath

from monitor import APP_DATA, CLAUDE_HOME

MARKER = "monitor_hook.py"
SOURCE = Path(__file__).resolve().with_name(MARKER)
TARGET = APP_DATA / MARKER
# Events with a matcher get "*" so every tool and notification type reaches the hook.
EVENTS = {
    "UserPromptSubmit": None,
    "PreToolUse": "*",
    "PostToolUse": "*",
    "PostToolUseFailure": "*",
    "PermissionRequest": "*",
    "PermissionDenied": "*",
    "Notification": "*",
    "Stop": None,
    "StopFailure": "*",
}


def settings_path(claude_home=CLAUDE_HOME):
    return claude_home / "settings.json"


def command(script=TARGET, python=None, windows=sys.platform == "win32"):
    """The hook's command line.

    On Windows the dashboard runs under pythonw.exe, which may start without standard
    streams, so the hook uses python.exe beside it to read the event from stdin. Paths
    get forward slashes, which both cmd.exe and Git Bash accept inside double quotes,
    while a backslash could be read as an escape.
    """
    python = str(python or sys.executable)
    if not windows:
        return f'"{python}" -I -B "{script}"'
    exe = PureWindowsPath(python)
    if exe.name.lower() == "pythonw.exe" and os.path.exists(exe.with_name("python.exe")):
        exe = exe.with_name("python.exe")
    return f'"{exe.as_posix()}" -I -B "{PureWindowsPath(script).as_posix()}"'


def read(path):
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict):
        raise ValueError("settings.json is not a JSON object")
    return data


def mine(hook):
    return isinstance(hook, dict) and MARKER in str(hook.get("command", ""))


def ours(entry):
    hooks = entry.get("hooks") if isinstance(entry, dict) else None
    return isinstance(hooks, list) and any(map(mine, hooks))


def installed(claude_home=CLAUDE_HOME):
    try:
        hooks = read(settings_path(claude_home)).get("hooks", {})
    except (OSError, ValueError):
        return False
    return isinstance(hooks, dict) and all(
        any(ours(e) for e in hooks.get(event, []) if isinstance(hooks.get(event), list)) for event in EVENTS)


def write(path, data):
    path = path.resolve()  # settings.json may be a link into a dotfiles folder.
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(path.name + ".aiworkmonitor-backup")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    temp = path.with_name(path.name + ".aiworkmonitor-tmp")
    temp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temp.replace(path)


def strip(hooks):
    """Remove our commands, and the entries and event lists that only held them."""
    for event in list(hooks):
        if isinstance(hooks[event], list):
            kept = []
            for entry in hooks[event]:
                if ours(entry):
                    rest = [h for h in entry["hooks"] if not mine(h)]
                    if not rest:
                        continue
                    entry = {**entry, "hooks": rest}  # Another tool's command shares the entry.
                kept.append(entry)
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]


def install(claude_home=CLAUDE_HOME, source=SOURCE, target=TARGET, python=None):
    """Copy the hook next to the app's data, so moving the app does not break it."""
    path = settings_path(claude_home)
    data = read(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("settings.json hooks is not an object")
    strip(hooks)
    hook = {"type": "command", "command": command(target, python), "timeout": 5}
    for event, matcher in EVENTS.items():
        entry = {"hooks": [hook]}
        if matcher:
            entry = {"matcher": matcher, **entry}
        hooks.setdefault(event, []).append(entry)
    write(path, data)


def refresh(claude_home=CLAUDE_HOME, source=SOURCE, target=TARGET):
    """After an app update, bring a connected hook up to date; an unconnected one is left alone."""
    path = settings_path(claude_home)
    hooks = read(path).get("hooks")
    if not isinstance(hooks, dict):
        return
    commands = [h["command"] for entries in hooks.values() if isinstance(entries, list)
                for entry in entries if ours(entry) for h in entry["hooks"] if mine(h)]
    if not commands:
        return
    def missing(line):
        return line.startswith('"') and not os.path.exists(line.split('"')[1])
    if not installed(claude_home) or any(map(missing, commands)):
        install(claude_home, source, target)  # A new event, or the Python it ran with is gone.
    elif not target.exists() or target.read_bytes() != source.read_bytes():
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".tmp")
        shutil.copyfile(source, temp)
        temp.replace(target)


def uninstall(claude_home=CLAUDE_HOME):
    path = settings_path(claude_home)
    data = read(path)
    hooks = data.get("hooks")
    if isinstance(hooks, dict):
        strip(hooks)
        if not hooks:
            del data["hooks"]
        write(path, data)
