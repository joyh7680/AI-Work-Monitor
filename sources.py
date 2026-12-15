"""Read sessions of other AI coding tools as dashboard tasks.

Every reader is optional: a tool that is not installed, or whose data cannot be read,
adds nothing and raises nothing. Readers run at most every few seconds, read only files
that changed, open databases read-only and keep only the short title the dashboard
shows, never prompts or answers.

Verified on a Mac with real data: Orca (`orca worktree ps --json`) and the Cursor editor
(state.vscdb). The rest follows the tools' documentation and is best effort, Herdr most
of all: its command line output is not documented.
"""
from dataclasses import replace
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time

from monitor import DAY, Task, clean, project_name

INTERVAL = 5       # Seconds between two reads of the same tool.
CLI_TIMEOUT = 3    # Seconds an external command may take.
BACKOFF = 60       # Seconds to wait after a command failed or was missing.
RECENT = 60        # A file written this recently means the tool is still working.
LIMIT = 30         # Sessions read per tool and poll.
TAIL = 65536       # Bytes read from the end of an event log.
ORCA_APP = "/Applications/Orca.app/Contents/Resources/bin/orca"
ORCA_BUNDLE = "com.stablyai.orca"
CURSOR_BUNDLE = "com.todesktop.230313mzl4w4u92"
VSCODE_BUNDLE = "com.microsoft.VSCode"
# Badge text and colour for each source.
LABELS = {
    "claude": ("Claude Code", "#A14D26"), "codex": ("Codex", "#24695E"), "cursor": ("Cursor", "#3B4A63"),
    "cursor-agent": ("Cursor CLI", "#3B4A63"), "copilot": ("Copilot", "#5B3FA6"),
    "copilot-vscode": ("Copilot", "#5B3FA6"), "gemini": ("Gemini", "#2A5DB0"), "opencode": ("opencode", "#4D5B2B"),
    "aider": ("Aider", "#2F6B45"), "orca": ("Orca", "#7A4A12"), "herdr": ("Herdr", "#6B3B5A"),
}
# Which tasks an Orca or Herdr agent type may describe.
FAMILY = {"claude": {"claude"}, "codex": {"codex"}, "cursor": {"cursor", "cursor-agent"},
          "gemini": {"gemini"}, "copilot": {"copilot", "copilot-vscode"}, "opencode": {"opencode"},
          "aider": {"aider"}}


def paths(platform=None, env=None, home=None):
    """Where each tool keeps its data on this system."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    home = Path(home or Path.home())
    if platform == "win32":
        roaming = Path(env.get("APPDATA") or home / "AppData" / "Roaming")
        cursor, code = roaming / "Cursor" / "User", roaming / "Code" / "User"
    elif platform == "darwin":
        support = home / "Library" / "Application Support"
        cursor, code = support / "Cursor" / "User", support / "Code" / "User"
    else:
        config = Path(env.get("XDG_CONFIG_HOME") or home / ".config")
        cursor, code = config / "Cursor" / "User", config / "Code" / "User"
    data = Path(env.get("XDG_DATA_HOME") or home / ".local" / "share")
    return {
        "cursor_db": cursor / "globalStorage" / "state.vscdb",
        "cursor_workspaces": cursor / "workspaceStorage",
        "cursor_chats": home / ".cursor" / "chats",
        "vscode_workspaces": code / "workspaceStorage",
        "copilot": Path(env.get("COPILOT_HOME") or home / ".copilot") / "session-state",
        "gemini": home / ".gemini" / "tmp",
        "opencode": Path(env.get("OPENCODE_DATA_DIR") or data / "opencode"),
    }


def ms(value):
    """Seconds from a millisecond (or second) timestamp; 0 when it is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return value / 1000 if value > 1e11 else float(value)


def iso(value):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0


def norm(path):
    path = str(path or "").replace("\\", "/").rstrip("/")
    return path.lower() if re.match(r"^[A-Za-z]:/", path) else path


def inside(cwd, root):
    cwd, root = norm(cwd), norm(root)
    return bool(cwd and root) and (cwd == root or cwd.startswith(root + "/"))


def uri_path(uri):
    """A folder from a file:// address as VS Code and Cursor store it."""
    if not isinstance(uri, str) or not uri.startswith("file:"):
        return ""
    parts = urlsplit(uri)
    path = unquote(parts.path)
    if re.match(r"^/[A-Za-z]:", path):
        return url2pathname(parts.path) if sys.platform == "win32" else path[1:]
    return path


def mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def task(key, source, cwd="", title="", state="done", start=0, last=0, origin=None):
    return Task(key, project=project_name(cwd) if cwd else "", title=clean(title), state=state,
                start=start or last, last=last or start, cwd=cwd, origin=origin or {}, source=source)


def editor_origin(bundle, exe):
    """How opener.open_session opens a folder in an editor on both systems."""
    return {"bundle": bundle, "exe": exe}


def cli(name, mac_app=""):
    found = shutil.which(name)
    if found:
        return found
    return mac_app if mac_app and sys.platform == "darwin" and os.path.exists(mac_app) else None


def command(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=CLI_TIMEOUT, check=True,
                          stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


class Reader:
    """Throttle one tool: read at most every INTERVAL seconds, keep the last result between."""
    name = ""

    def __init__(self):
        self.next = 0
        self.tasks = []

    def poll(self, known, now):
        if now < self.next:
            return self.tasks
        self.next = now + INTERVAL
        try:
            self.tasks = [t for t in self.read(known, now) if now - t.last <= DAY]
        except Exception:
            self.tasks = []  # Unreadable or changed format: show nothing rather than fail.
            self.next = now + BACKOFF
        return self.tasks

    def read(self, known, now):
        return []


class Orca(Reader):
    """Every agent Orca knows about, from `orca worktree ps --json` (verified on macOS).

    Orca states: working, blocked or waiting (a question or permission prompt), done, idle.
    Agents also found in their own logs (Claude Code, Codex...) are merged into those
    tasks instead of being listed twice.
    """
    name = "orca"
    WAITING = {"blocked", "waiting", "permission", "needs_input"}

    def __init__(self, run=command, find=lambda: cli("orca", ORCA_APP)):
        super().__init__()
        self.run, self.find = run, find
        self.worktrees = []
        self.agents = {}  # Task key -> agent type, for merging with the tool's own tasks.

    def read(self, known, now):
        exe = self.find()
        if not exe:
            self.next = now + BACKOFF
            return []
        result = json.loads(self.run([exe, "worktree", "ps", "--json"]))
        worktrees = result.get("result", result).get("worktrees", [])
        self.worktrees = [w.get("path") for w in worktrees if isinstance(w, dict) and w.get("path")]
        tasks = []
        for w in worktrees:
            if not isinstance(w, dict) or w.get("isArchived"):
                continue
            for a in w.get("agents") or []:
                if isinstance(a, dict):
                    t = self.agent(w, a)
                    if t:
                        tasks.append(t)
        return tasks

    def agent(self, w, a):
        pane, state = str(a.get("paneKey") or ""), str(a.get("state") or "")
        if ":" not in pane:
            return None
        activity = a.get("activity") if isinstance(a.get("activity"), dict) else {}
        # Only names, never the prompt or the last answer that Orca also reports.
        title = a.get("conversationName") or activity.get("title") or a.get("taskTitle") or a.get("displayName") or ""
        start, last = ms(a.get("stateStartedAt")), ms(a.get("updatedAt")) or ms(a.get("stateStartedAt"))
        origin = {"orca": pane}
        if sys.platform == "darwin":
            origin["bundle"] = ORCA_BUNDLE
        t = task("orca:" + str(a.get("orcaSessionId") or pane), "orca", str(w.get("path") or ""), title,
                 "active", start, last, origin)
        t.turn = str(a.get("stateStartedAt") or "")
        if a.get("interrupted"):
            t.state = "stopped"
        elif state in self.WAITING:
            t.waiting.add("orca")
        elif state in ("done", "idle"):
            t.state = "done"
        elif state != "working":
            return None
        self.agents[t.key] = str(a.get("agentType") or "")
        return t


def merge(found, agent, known):
    """Fold an Orca or Herdr agent into the task already read from the tool's own log.

    The log is richer, so it wins; the multiplexer adds where the session runs and a
    question that the log cannot show. Returns True when the agent was merged.
    """
    family = FAMILY.get(str(agent or "").lower())
    if not family:
        return False
    same = [t for t in known if t.kind in family and inside(t.cwd, found.cwd)]
    pane = found.origin.get("orca")
    match = [t for t in known if pane and t.origin.get("orca") == pane]
    match = match or [t for t in same if found.title and t.title == found.title]
    if not match:
        close = [t for t in same if abs(t.last - found.last) < 600]
        match = close if len(close) == 1 else []
    if not match:
        return False
    for t in match:
        if pane and not t.origin.get("orca"):
            t.origin = {**found.origin, **t.origin}
        if found.waiting and t.state == "active":
            t.waiting.add(found.source)
    return True


class Herdr(Reader):
    """Agents in Herdr panes (best effort, unverified: the output format is not documented).

    Tries `herdr agent list --json`, then the plain listing as columns under a header.
    Herdr has no command to focus a pane, so a click cannot jump there.
    """
    name = "herdr"
    STATES = {"working": "active", "blocked": "waiting", "done": "done", "idle": "done"}

    def __init__(self, run=command, find=lambda: cli("herdr")):
        super().__init__()
        self.run, self.find = run, find
        self.agents = {}

    def read(self, known, now):
        exe = self.find()
        if not exe:
            self.next = now + BACKOFF
            return []
        rows = None
        try:
            rows = self.parse_json(self.run([exe, "agent", "list", "--json"]))
        except (ValueError, subprocess.SubprocessError, OSError):
            pass
        if rows is None:
            rows = self.parse_text(self.run([exe, "agent", "list"]))
        tasks = []
        for i, row in enumerate(rows[:LIMIT]):
            state = self.STATES.get(str(self.pick(row, "state", "status")).lower())
            if not state:
                continue
            agent = str(self.pick(row, "agent", "agentType", "agent_type", "kind", "name"))
            ident = str(self.pick(row, "id", "pane", "pane_id", "paneId") or f"{agent}-{i}")
            cwd = str(self.pick(row, "cwd", "path", "directory", "dir", "worktree"))
            t = task("herdr:" + ident, "herdr", cwd, self.pick(row, "title", "name") or agent,
                     "done" if state == "done" else "active", now, now)
            if state == "waiting":
                t.waiting.add("herdr")
            self.agents[t.key] = agent
            tasks.append(t)
        return tasks

    @staticmethod
    def pick(row, *names):
        lower = {str(k).lower(): v for k, v in row.items()}
        return next((lower[n.lower()] for n in names if lower.get(n.lower()) not in (None, "")), "")

    @staticmethod
    def parse_json(text):
        data = json.loads(text)
        if isinstance(data, dict):
            data = next((v for k in ("agents", "result", "items", "data") for v in [data.get(k)]
                         if isinstance(v, (list, dict))), data)
            if isinstance(data, dict):
                data = data.get("agents", [data])
        if not isinstance(data, list):
            return None
        return [row for row in data if isinstance(row, dict)]

    @staticmethod
    def parse_text(text):
        lines = [line for line in text.splitlines() if line.strip()]
        if not lines:
            return []
        header = [h.lower() for h in lines[0].split()]
        if "state" not in header and "status" not in header:
            return []
        return [dict(zip(header, line.split(None, len(header) - 1))) for line in lines[1:]]


class Cursor(Reader):
    """Agent chats in the Cursor editor (verified on macOS with Cursor's state.vscdb).

    The database can be gigabytes, so only the small header table is queried for the
    last day, and each chat's status is read inside SQLite with json_extract.
    """
    name = "cursor"

    def __init__(self, db=None, workspaces=None):
        super().__init__()
        p = paths()
        self.db, self.workspaces = Path(db or p["cursor_db"]), Path(workspaces or p["cursor_workspaces"])
        self.version = None
        self.folders = {}

    def read(self, known, now):
        version = (mtime(self.db), mtime(self.db.with_name(self.db.name + "-wal")))
        if not version[0]:
            self.next = now + BACKOFF
            return []
        if version == self.version:
            return self.tasks
        uri = self.db.resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=0.2)
        try:
            rows = con.execute(
                "SELECT composerId, workspaceId, createdAt, lastUpdatedAt, value FROM composerHeaders"
                " WHERE lastUpdatedAt > ? AND isArchived = 0 AND isSubagent = 0"
                " ORDER BY lastUpdatedAt DESC LIMIT ?", ((now - DAY) * 1000, LIMIT)).fetchall()
            tasks = []
            for cid, workspace, created, updated, value in rows:
                head = json.loads(value) if value else {}
                head = head if isinstance(head, dict) else {}
                if head.get("isDraft"):
                    continue
                status, generating, name = self.details(con, cid)
                cwd = self.folder(head, workspace)
                t = task("cursor:" + str(cid), "cursor", cwd, head.get("name") or name or "Cursor 작업",
                         "done", ms(created), ms(updated), editor_origin(CURSOR_BUNDLE, "cursor.exe"))
                if head.get("hasBlockingPendingActions"):
                    t.state = "active"
                    t.waiting.add("cursor")
                elif generating:
                    t.state = "active"
                elif status == "aborted":
                    t.state = "stopped"
                tasks.append(t)
        finally:
            con.close()
        self.version = version
        return tasks

    @staticmethod
    def details(con, cid):
        try:
            row = con.execute(
                "SELECT json_extract(CAST(value AS TEXT), '$.status'),"
                " json_array_length(json_extract(CAST(value AS TEXT), '$.generatingBubbleIds')),"
                " json_extract(CAST(value AS TEXT), '$.name') FROM cursorDiskKV WHERE key = ?",
                ("composerData:" + str(cid),)).fetchone()
        except sqlite3.Error:
            row = None
        return row or ("", 0, "")

    def folder(self, head, workspace):
        ident = head.get("workspaceIdentifier")
        uri = ident.get("uri") if isinstance(ident, dict) else None
        if isinstance(uri, dict) and isinstance(uri.get("fsPath"), str):
            return uri["fsPath"]
        if not workspace:
            return ""
        if workspace not in self.folders:
            try:
                data = json.loads((self.workspaces / str(workspace) / "workspace.json").read_text(encoding="utf-8"))
                self.folders[workspace] = uri_path(data.get("folder"))
            except (OSError, ValueError, AttributeError):
                self.folders[workspace] = ""
        return self.folders[workspace]


class CursorAgent(Reader):
    """cursor-agent CLI chats in ~/.cursor/chats/<hash>/<chat>/store.db (docs only, unverified).

    The store has no status, so a database written in the last minute means the agent
    is working; otherwise the chat is done.
    """
    name = "cursor-agent"

    def __init__(self, root=None):
        super().__init__()
        self.root = Path(root or paths()["cursor_chats"])
        self.meta = {}

    def read(self, known, now):
        if not self.root.is_dir():
            self.next = now + BACKOFF
            return []
        found = []
        for db in self.root.glob("*/*/store.db"):
            written = max(mtime(db), mtime(db.with_name("store.db-wal")))
            if now - written <= DAY:
                found.append((written, db))
        tasks = []
        for written, db in sorted(found, reverse=True)[:LIMIT]:
            if db not in self.meta:
                self.meta[db] = self.name_of(db)
            name, created = self.meta[db]
            tasks.append(task("cursor-agent:" + db.parent.name, "cursor-agent", "", name or "Cursor CLI 작업",
                              "active" if now - written < RECENT else "done", created or written, written))
        return tasks

    @staticmethod
    def name_of(db):
        try:
            con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
            try:
                row = con.execute("SELECT value FROM meta WHERE key = '0'").fetchone()
            finally:
                con.close()
            value = row[0] if row else ""
            value = value.decode() if isinstance(value, bytes) else str(value)
            data = json.loads(bytes.fromhex(value).decode("utf-8"))
            return str(data.get("name") or ""), ms(data.get("createdAt"))
        except (sqlite3.Error, ValueError, AttributeError, UnicodeDecodeError):
            return "", 0


def tail(path, size=TAIL):
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        end = stream.tell()
        stream.seek(max(0, end - size))
        data = stream.read()
    lines = data.split(b"\n")
    return lines[1:] if end > size else lines


class CopilotCli(Reader):
    """GitHub Copilot CLI sessions from session-state/<id>/events.jsonl (docs only, unverified).

    assistant.turn_start means working, assistant.turn_end means done. Permission prompts
    do not appear in the log, so waiting cannot be shown.
    """
    name = "copilot"

    def __init__(self, root=None):
        super().__init__()
        self.root = Path(root or paths()["copilot"])
        self.cache = {}

    def read(self, known, now):
        if not self.root.is_dir():
            self.next = now + BACKOFF
            return []
        logs = [(mtime(p), p) for p in self.root.glob("*/events.jsonl")]
        tasks, cache = [], {}
        for written, path in sorted((x for x in logs if now - x[0] <= DAY), reverse=True)[:LIMIT]:
            entry = self.cache.get(path)
            if not entry or entry[0] != written:
                entry = (written, self.parse(path, written))
            cache[path] = entry
            state, start, last, cwd = entry[1]
            if state:
                tasks.append(task("copilot:" + path.parent.name, "copilot", cwd, project_name(cwd) if cwd else
                                  "Copilot CLI 작업", state, start, last))
        self.cache = cache
        return tasks

    @staticmethod
    def parse(path, written):
        state, start, last, cwd = "", 0, written, ""
        with path.open("rb") as stream:
            head = stream.read(16384)
        match = re.search(rb'"cwd"\s*:\s*"((?:[^"\\]|\\.)*)"', head)
        if match:
            cwd = json.loads(b'"' + match[1] + b'"')
        for line in tail(path):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            kind = str(row.get("type") or "")
            stamp = iso(row.get("timestamp")) or written
            if kind in ("assistant.turn_start", "user.message"):
                if state != "active":
                    start = stamp
                state, last = "active", stamp
            elif kind == "assistant.turn_end":
                state, last = "done", stamp
            elif kind in ("abort", "session.abort", "assistant.turn_abort"):
                state, last = "stopped", stamp
        return state, start or last, last, cwd


class CopilotVscode(Reader):
    """GitHub Copilot chats in VS Code workspaceStorage/<id>/chatSessions (docs only, unverified).

    Field names vary between versions, so only the file's time and a custom title are
    used: written in the last minute means working, otherwise done.
    """
    name = "copilot-vscode"
    TITLE = re.compile(rb'"customTitle"\s*:\s*"((?:[^"\\]|\\.){1,300})"')

    def __init__(self, root=None):
        super().__init__()
        self.root = Path(root or paths()["vscode_workspaces"])
        self.cache = {}

    def read(self, known, now):
        if not self.root.is_dir():
            self.next = now + BACKOFF
            return []
        files = [(mtime(p), p) for pattern in ("*/chatSessions/*.json", "*/chatSessions/*.jsonl")
                 for p in self.root.glob(pattern)]
        tasks, cache = [], {}
        for written, path in sorted((x for x in files if now - x[0] <= DAY), reverse=True)[:LIMIT]:
            entry = self.cache.get(path)
            if not entry or entry[0] != written:
                entry = (written, self.title(path), self.folder(path.parent.parent))
            cache[path] = entry
            _, title, cwd = entry
            tasks.append(task("copilot-vscode:" + path.stem, "copilot-vscode", cwd,
                              title or project_name(cwd) if cwd or title else "Copilot 채팅",
                              "active" if now - written < RECENT else "done", written, written,
                              editor_origin(VSCODE_BUNDLE, "code.exe")))
        self.cache = cache
        return tasks

    def title(self, path):
        try:
            matches = self.TITLE.findall(b"\n".join(tail(path, 1 << 20)))
            return json.loads(b'"' + matches[-1] + b'"') if matches else ""
        except (OSError, ValueError):
            return ""

    @staticmethod
    def folder(workspace):
        try:
            return uri_path(json.loads((workspace / "workspace.json").read_text(encoding="utf-8")).get("folder"))
        except (OSError, ValueError, AttributeError):
            return ""


class Gemini(Reader):
    """Gemini CLI chats in ~/.gemini/tmp/<project>/chats (docs only, unverified).

    The project folder is a SHA-256 of its path, so it is matched against folders other
    tasks know; a folder named after the project or a .project_root file also works.
    """
    name = "gemini"
    BUSY = {"executing", "scheduled", "validating"}

    def __init__(self, root=None):
        super().__init__()
        self.root = Path(root or paths()["gemini"])
        self.cache = {}

    def read(self, known, now):
        if not self.root.is_dir():
            self.next = now + BACKOFF
            return []
        hashes = {hashlib.sha256(t.cwd.encode()).hexdigest(): t.cwd for t in known if t.cwd}
        files = [(mtime(p), p) for pattern in ("*/chats/session-*.json", "*/chats/session-*.jsonl")
                 for p in self.root.glob(pattern)]
        tasks, cache = [], {}
        for written, path in sorted((x for x in files if now - x[0] <= DAY), reverse=True)[:LIMIT]:
            entry = self.cache.get(path)
            if not entry or entry[0] != written:
                entry = (written, self.parse(path, written))
            cache[path] = entry
            state, waiting, start, last, summary = entry[1]
            if not state:
                continue
            project = path.parent.parent
            cwd = hashes.get(project.name, "")
            if not cwd:
                try:
                    cwd = (project / ".project_root").read_text(encoding="utf-8").strip()
                except OSError:
                    cwd = "" if re.fullmatch("[0-9a-f]{64}", project.name) else project.name
            t = task("gemini:" + path.stem, "gemini", cwd, summary or (project_name(cwd) if cwd else "Gemini 작업"),
                     state, start, last)
            if waiting:
                t.waiting.add("gemini")
            tasks.append(t)
        self.cache = cache
        return tasks

    def parse(self, path, written):
        if path.suffix == ".jsonl":
            rows = []
            for line in tail(path, 1 << 20):
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
            session = next((r for r in rows if isinstance(r, dict) and "sessionId" in r), {})
            messages = [r for r in rows if isinstance(r, dict) and r.get("type")]
        else:
            if path.stat().st_size > 8 << 20:
                return "done", False, written, written, ""
            session = json.loads(path.read_text(encoding="utf-8"))
            messages = session.get("messages") if isinstance(session.get("messages"), list) else []
        start = iso(session.get("startTime")) or written
        last = iso(session.get("lastUpdated")) or written
        summary = clean(session.get("summary"))[:80]
        state, waiting = "done", False
        final = next((m for m in reversed(messages) if isinstance(m, dict) and m.get("type") in ("user", "gemini")), None)
        if final is None:
            return "", False, start, last, summary
        if final.get("type") == "user":
            state = "active"
        else:
            calls = [c for c in final.get("toolCalls") or [] if isinstance(c, dict)]
            if any(c.get("status") in ("awaiting_approval", "awaiting-approval") for c in calls):
                state, waiting = "active", True
            elif any(c.get("status") in self.BUSY for c in calls):
                state = "active"
        return state, waiting, start, last, summary


class Opencode(Reader):
    """opencode sessions (docs only, unverified): the SQLite store, else the older JSON files.

    Columns are looked up by name because they differ between versions. A session
    updated in the last minute means working, otherwise done.
    """
    name = "opencode"

    def __init__(self, root=None):
        super().__init__()
        self.root = Path(root or paths()["opencode"])

    def read(self, known, now):
        if not self.root.is_dir():
            self.next = now + BACKOFF
            return []
        rows = []
        for db in sorted(self.root.glob("opencode*.db"))[:3]:
            rows += self.from_db(db, now)
        if not rows:
            rows = self.from_files(now)
        tasks = []
        for ident, title, cwd, created, updated in sorted(rows, key=lambda r: -r[4])[:LIMIT]:
            if now - updated > DAY:
                continue
            tasks.append(task("opencode:" + str(ident), "opencode", cwd, title or (project_name(cwd) if cwd else
                              "opencode 작업"), "active" if now - updated < RECENT else "done", created, updated))
        return tasks

    @staticmethod
    def from_db(db, now):
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.2)
        try:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            table = next((t for t in ("session", "session_v2") if t in tables), None)
            if not table:
                return []
            columns = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            def col(*names):
                return next((n for n in names if n in columns), "NULL")
            updated = col("time_updated", "updated_at", "updated")
            if updated == "NULL":
                return []
            query = (f"SELECT {col('id')}, {col('title')}, {col('directory', 'cwd', 'path')}, "
                     f"{col('time_created', 'created_at', 'created')}, {updated} FROM {table} "
                     f"ORDER BY {updated} DESC LIMIT {LIMIT}")
            return [(i, t or "", d or "", ms(c), ms(u)) for i, t, d, c, u in con.execute(query) if i]
        except sqlite3.Error:
            return []
        finally:
            con.close()

    def from_files(self, now):
        rows = []
        files = [(mtime(p), p) for p in (self.root / "storage" / "session").glob("*/*.json")]
        for written, path in sorted((x for x in files if now - x[0] <= DAY), reverse=True)[:LIMIT]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            times = data.get("time") if isinstance(data.get("time"), dict) else {}
            rows.append((data.get("id") or path.stem, data.get("title") or "", data.get("directory") or "",
                         ms(times.get("created")) or written, ms(times.get("updated")) or written))
        return rows


class Aider(Reader):
    """Aider writes .aider.chat.history.md into the project, so only folders that other
    tasks or Orca worktrees already know are checked; the disk is never searched."""
    name = "aider"

    def __init__(self, folders=lambda: []):
        super().__init__()
        self.extra = folders

    def read(self, known, now):
        folders = list(dict.fromkeys([t.cwd for t in known if t.cwd] + list(self.extra())))[:50]
        tasks = []
        for folder in folders:
            written = mtime(Path(folder) / ".aider.chat.history.md")
            if written and now - written <= DAY:
                key = "aider:" + hashlib.sha256(norm(folder).encode()).hexdigest()[:16]
                tasks.append(task(key, "aider", folder, project_name(folder),
                                  "active" if now - written < RECENT else "done", written, written))
        return tasks


class Sources:
    """All optional readers. poll() returns new tasks and adds Orca details to known ones."""

    def __init__(self, readers=None):
        if readers is None:
            orca = Orca()
            readers = [Cursor(), CursorAgent(), CopilotCli(), CopilotVscode(), Gemini(), Opencode(),
                       Aider(lambda: orca.worktrees), orca, Herdr()]
        self.readers = readers

    def poll(self, known, now=None):
        now = time.time() if now is None else now
        found = []
        # Merging needs the tools' own tasks first, so Orca and Herdr come last.
        for reader in self.readers:
            agents = getattr(reader, "agents", {})
            for t in reader.poll(known + found, now):
                copy = replace(t, waiting=t.waiting.copy(), running=dict(t.running), origin=dict(t.origin))
                if not merge(copy, agents.get(t.key), known + found):
                    found.append(copy)
        return found
