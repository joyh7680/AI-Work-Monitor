"""Read local Codex and Claude Code sessions without modifying their logs."""
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
import hashlib
import itertools
import json
import os
import re
import sys
import time


HOME = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
DATA_ROOT = (Path.home() / "Library" / "Application Support" if sys.platform == "darwin"
             else Path(os.environ.get("LOCALAPPDATA") or Path.home()))
APP_DATA = DATA_ROOT / "AIWorkMonitor"
PREFERENCES = APP_DATA / "hidden.json"
PINS = APP_DATA / "pinned.json"
ORDER = APP_DATA / "order.json"
SETTINGS = APP_DATA / "settings.json"
HOOK_STATES = APP_DATA / "hooks"
STALE = 300
RUN_STALE = 3600  # Even a tool call that is still running deserves a look after an hour without a record.
STALE_CHOICES = (1, 3, 5, 10, 15, 30)
DAY = 24 * 3600
THREAD = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
EVENT = re.compile(rb'"type"\s*:\s*"(task_started|task_complete|turn_aborted|task_aborted|user_message|agent_message|message|function_call|function_call_output|session_meta)"')


def clean(value):
    return " ".join(str(value or "").split())[:350]


def project_name(cwd):
    return (PurePosixPath(cwd) if cwd.startswith("/") else PureWindowsPath(cwd)).name


@dataclass
class Task:
    key: str
    project: str = ""
    title: str = ""
    state: str = ""
    start: float = 0
    last: float = 0
    note: str = ""
    turn: str = ""
    cwd: str = ""
    waiting: set = field(default_factory=set)
    # Tool calls that started and have no result yet: id -> (tool name, start time).
    running: dict = field(default_factory=dict)
    origin: dict = field(default_factory=dict)
    # Which tool the task comes from when it is neither Codex nor Claude Code (see sources.py).
    source: str = ""
    resumed: bool = False  # Claude started this turn by itself, without a prompt.

    @property
    def claude(self):
        return self.key.startswith("claude:")

    @property
    def kind(self):
        return "claude" if self.claude else self.source or "codex"

    @property
    def fingerprint(self):
        identity = f"{self.key}/{self.turn or self.start}"
        return hashlib.sha256(identity.encode()).hexdigest()

    def status(self, now, stale=STALE):
        """stale is the quiet period in seconds before asking for a check; 0 turns it off."""
        if self.state == "active":
            if self.waiting:
                return "waiting"
            if self.running and not (stale and now - self.last >= max(stale, RUN_STALE)):
                return "running"
            if stale and now - self.last >= stale:
                return "stale"
        return self.state

    @property
    def run_started(self):
        return min((stamp for _, stamp in self.running.values()), default=self.last)

    @property
    def run_tool(self):
        return max(self.running.values(), key=lambda item: item[1], default=("", 0))[0]

    def consume(self, obj, stamp):
        p = obj["payload"]
        typ = p.get("type")
        if obj["type"] == "event_msg":
            if typ == "task_started":
                self.state = "active"
                self.start = stamp
                self.turn = p.get("turn_id")
                self.waiting.clear()
                self.running.clear()
                self.note = ""
            elif typ in ("task_complete", "turn_aborted", "task_aborted"):
                if self.turn and p.get("turn_id") and self.turn != p["turn_id"]:
                    return
                self.state = "done" if typ == "task_complete" else "stopped"
                self.waiting.clear()
                self.running.clear()
                self.note = ""
            elif typ == "agent_message" and p.get("phase") == "commentary":
                self.note = clean(p.get("message"))
        elif obj["type"] == "response_item" and self.state == "active":
            if typ == "message" and p.get("role") == "assistant" and p.get("phase") == "commentary":
                self.note = clean(" ".join(item.get("text", "") for item in p.get("content", [])))
            elif typ == "function_call" and p.get("name") == "request_user_input":
                self.waiting.add(p.get("call_id"))
            elif typ == "function_call":
                self.running[p.get("call_id")] = (str(p.get("name") or ""), stamp)
            elif typ == "function_call_output":
                self.waiting.discard(p.get("call_id"))
                self.running.pop(p.get("call_id"), None)


class Reader:
    def __init__(self, path):
        self.task = Task(path.stem[-36:])
        self.offset = self.size = 0
        self.skip = False
        self.modified = None
        self.bad = False

    def update(self, path, stat):
        if self.size == stat.st_size and self.modified == stat.st_mtime_ns:
            return
        if stat.st_size <= self.size:
            self.__init__(path)
        if self.skip:
            return
        with path.open("rb") as stream:
            stream.seek(self.offset)
            while stream.tell() < stat.st_size:
                line = stream.readline()
                if not line.endswith(b"\n"):
                    break  # The writer can split one record across polls.
                self.offset = stream.tell()
                try:
                    self.read_line(line)
                except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
                    self.bad = True
                if self.skip:
                    break
        self.modified, self.size = stat.st_mtime_ns, stat.st_size

    def read_line(self, line):
        # Only decode records that affect the display. Ignore tool output and reasoning.
        head = line[:300]
        if not head.strip():
            return
        if b'"session_meta"' in head:
            meta = json.loads(line)
            if meta.get("type") == "session_meta":
                p = meta["payload"]
                if p.get("thread_source") not in (None, "user") or isinstance(p.get("source"), dict):
                    self.skip = True
                    return
                self.task.cwd = str(p.get("cwd") or "")
                self.task.project = project_name(self.task.cwd)
                return
        if b'"event_msg"' not in head and b'"response_item"' not in head:
            return
        match = re.search(rb'"timestamp"\s*:\s*"([^"]+)"', head)
        if not match:
            return
        stamp = datetime.fromisoformat(match[1].decode()).timestamp()
        if self.task.state == "active":
            self.task.last = max(stamp, self.task.last)
        if not EVENT.search(head):
            return
        if b'"message"' in head and b'"assistant"' not in head and b'"response_item"' in head:
            return
        if b'"function_call_output"' in head and not self.task.waiting and not self.task.running:
            return
        obj = json.loads(line)
        self.task.consume(obj, stamp)
        if obj["payload"].get("type") in ("task_started", "task_complete", "turn_aborted", "task_aborted"):
            if not self.task.turn or obj["payload"].get("turn_id") in (None, self.task.turn):
                self.task.last = stamp


class ClaudeReader(Reader):
    def __init__(self, path):
        super().__init__(path)
        self.task.key = "claude:" + path.stem
        self.custom_title = ""

    def read_line(self, line):
        if not line.strip():
            return
        row = json.loads(line)
        kind = row.get("type")
        if row.get("isSidechain") or row.get("isMeta"):
            return
        t = self.task
        if kind == "custom-title":
            self.custom_title = clean(row.get("customTitle"))
            t.title = self.custom_title
            return
        if kind == "ai-title" and not self.custom_title:
            t.title = clean(row.get("aiTitle")) or t.title
            return
        if kind not in ("user", "assistant", "system", "progress") or not row.get("timestamp"):
            return
        stamp = datetime.fromisoformat(row["timestamp"]).timestamp()
        if row.get("cwd"):
            t.cwd = str(row["cwd"])
            t.project = project_name(t.cwd)
        message = row.get("message") or {}
        content = message.get("content", []) if isinstance(message, dict) else []
        if isinstance(content, str):
            content = [{"type":"text", "text":content}]
        blocks = [b for b in content if isinstance(b, dict)]
        if kind == "user":
            results = [b for b in blocks if b.get("type") == "tool_result"]
            if results:
                for block in results:
                    t.waiting.discard(block.get("tool_use_id"))
                    t.running.pop(block.get("tool_use_id"), None)
                if t.state == "active":
                    t.last = stamp
                    t.note = ""
                return
            prompt = clean(" ".join(b.get("text", "") for b in blocks if b.get("type") == "text"))
            if prompt.startswith("[Request interrupted by user"):
                if t.state == "active":
                    t.state, t.last = "stopped", stamp
                    t.waiting.clear()
                    t.running.clear()
                return
            if row.get("isCompactSummary") or prompt.startswith(("<local-command-", "<command-name>", "<task-notification>")):
                return
            if not prompt and not any(b.get("type") in ("image", "document") for b in blocks):
                return
            t.turn = row.get("uuid")
            t.title = self.custom_title or prompt or "첨부 파일 작업"
            t.state, t.start, t.last, t.note, t.resumed = "active", stamp, stamp, "", False
            t.waiting.clear()
            t.running.clear()
            return
        if t.state != "active":
            if kind != "assistant" or not any(b.get("type") == "tool_use" for b in blocks):
                return
            # Claude went back to work by itself, for example when a background task ended.
            # The turn stays the same, so an item the user deleted stays deleted until a new request.
            t.turn = t.turn or row.get("uuid")
            t.state, t.start, t.note, t.resumed = "active", stamp, "", True
        t.last = stamp
        if kind == "system" and row.get("subtype") == "turn_duration":
            t.state = "done"
        elif kind == "assistant":
            reason = message.get("stop_reason")
            if row.get("isApiErrorMessage") or reason in ("refusal", "max_tokens", "model_context_window_exceeded"):
                t.state = "stopped"
            elif reason in ("end_turn", "stop_sequence"):
                t.state = "done"
            else:
                for block in blocks:
                    if block.get("type") != "tool_use":
                        continue
                    name = block.get("name")
                    if name in ("AskUserQuestion", "ExitPlanMode"):
                        t.waiting.add(block.get("id"))
                    else:
                        t.running[block.get("id")] = (str(name or ""), stamp)
                    t.note = {"Read":"파일을 읽고 있습니다.", "Edit":"파일을 수정하고 있습니다.",
                              "Write":"파일을 작성하고 있습니다.", "Bash":"명령을 실행하고 있습니다.",
                              "Grep":"파일 내용을 검색하고 있습니다."}.get(name, "도구를 사용하고 있습니다.")
        if t.state != "active":
            t.waiting.clear()
            t.running.clear()
            t.note = ""


class HiddenTasks:
    """Remember individual turns, not whole conversations or their contents."""
    def __init__(self, path=PREFERENCES):
        self.path = path
        self.history = []
        self.entries = set()
        try:
            entries = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(entries, list):
                for group in entries:
                    # Older versions saved a single hash for each deletion.
                    keys = group if isinstance(group, list) else [group]
                    valid = [k for k in keys if isinstance(k, str) and re.fullmatch("[0-9a-f]{64}", k)]
                    if valid:
                        self.history.append(valid)
                        self.entries.update(valid)
        except (OSError, ValueError):
            pass

    def save(self, history):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(history), encoding="utf-8")
        temp.replace(self.path)
        self.history = history
        self.entries = set(itertools.chain.from_iterable(history))

    def hide(self, task):
        self.hide_many([task])

    def hide_many(self, tasks):
        keys = [t.fingerprint for t in tasks if t.fingerprint not in self.entries]
        if keys:
            self.save([*self.history, keys])

    def last_hidden(self, tasks):
        available = {t.fingerprint: t for t in tasks}
        return next((available[k] for batch in reversed(self.history) for k in batch if k in available), None)

    def restore(self, task):
        key = task.fingerprint
        self.save([batch for batch in self.history if key not in batch])


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value), encoding="utf-8")
    temp.replace(path)


class PinnedTasks:
    """Tasks the user keeps at the top of the list: task key -> time it was pinned."""
    def __init__(self, path=PINS):
        self.path = path
        self.times = {}
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if isinstance(saved, dict):
            self.times = {k: float(v) for k, v in saved.items()
                          if isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool)}
        self.keys = frozenset(self.times)

    def __contains__(self, key):
        return key in self.keys

    def order(self, key):
        """Pinned tasks first, the earliest pinned on top; others keep their own order."""
        return (0, self.times[key]) if key in self.keys else (1, 0)

    def toggle(self, key):
        times = dict(self.times)
        if times.pop(key, None) is None:
            times[key] = time.time()
        save_json(self.path, times)
        self.times = times
        self.keys = frozenset(times)  # Replaced whole, so the reading thread never sees a half change.

    def reorder(self, keys):
        """Give the pinned keys, in their new order, the same pin times sorted."""
        keys = [k for k in keys if k in self.keys]
        times = dict(self.times)
        times.update(zip(keys, sorted(times[k] for k in keys)))
        save_json(self.path, times)
        self.times = times


class TaskOrder:
    """Order the user set by dragging cards: task key -> rank within its date section.

    Tasks without a rank come first in the usual order, so new work shows on top;
    ranked tasks follow in the order they were dragged into.
    """
    def __init__(self, path=ORDER):
        self.path = path
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.ranks = {k: float(v) for k, v in saved.items()
                      if isinstance(k, str) and k and isinstance(v, (int, float)) and not isinstance(v, bool)
                      } if isinstance(saved, dict) else {}

    def order(self, key):
        rank = self.ranks.get(key)
        return (0, 0.0) if rank is None else (1, rank)

    def arrange(self, keys, known=None):
        """Rank keys in the given order; ranks of tasks no longer in known are dropped."""
        ranks = {k: v for k, v in self.ranks.items() if known is None or k in known}
        ranks.update((key, float(index)) for index, key in enumerate(keys))
        save_json(self.path, ranks)
        self.ranks = ranks


class Settings:
    """User choices that change how tasks are judged and shown."""
    DEFAULTS = {"stale_minutes": 5, "notify": True, "export_titles": False, "pet": True,
                "pet_size": 1.0, "pet_bubbles": True, "pet_still": False, "pet_path": "",
                "update_check": True, "hook_tip": True, "window": ""}
    PET_SIZES = (0.75, 1.0, 1.25, 1.5)

    def __init__(self, path=SETTINGS):
        self.path = path
        self.values = dict(self.DEFAULTS)
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if isinstance(saved, dict):
            minutes = saved.get("stale_minutes")
            if minutes == 0 or minutes in STALE_CHOICES:
                self.values["stale_minutes"] = minutes
            for key in ("notify", "export_titles", "pet", "pet_bubbles", "pet_still", "update_check", "hook_tip"):
                if isinstance(saved.get(key), bool):
                    self.values[key] = saved[key]
            for key in ("pet_path", "window"):
                if isinstance(saved.get(key), str):
                    self.values[key] = saved[key]
            if saved.get("pet_size") in self.PET_SIZES and not isinstance(saved.get("pet_size"), bool):
                self.values["pet_size"] = float(saved["pet_size"])

    def __getitem__(self, key):
        return self.values[key]

    @property
    def stale(self):
        return self.values["stale_minutes"] * 60

    def set(self, key, value):
        self.values[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.values), encoding="utf-8")
        temp.replace(self.path)


class HookStates:
    """Read the small files that the Claude Code hook writes for each session.

    The hook reports what the log cannot show: a permission prompt that waits for the
    user, the end of a turn whose record is missing, and where the session runs.
    """
    STATES = {"active", "waiting", "done", "stopped"}

    def __init__(self, folder=HOOK_STATES):
        self.folder = folder
        self.cache = {}

    def load(self):
        states, cache = {}, {}
        try:
            paths = list(self.folder.glob("*.json"))
        except OSError:
            paths = []
        for path in paths:
            if not THREAD.fullmatch(path.stem):
                continue
            try:
                version = path.stat().st_mtime_ns
            except OSError:
                continue
            entry = self.cache.get(path)
            if not entry or entry[0] != version:
                try:
                    row = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(row, dict) or row.get("state") not in self.STATES:
                    continue
                if not isinstance(row.get("at"), (int, float)):
                    continue
                origin = row.get("origin") if isinstance(row.get("origin"), dict) else {}
                row["origin"] = {k: v for k, v in origin.items() if isinstance(k, str) and isinstance(v, str)}
                entry = (version, row)
            cache[path] = entry
            states[path.stem] = entry[1]
        self.cache = cache
        return states

    @staticmethod
    def apply(task, hook):
        """Combine one session's hook report with what its log says."""
        if not hook:
            return task
        task.origin = hook["origin"]
        at = hook["at"]
        if task.state != "active" or at < task.start - 1:
            return task  # The report belongs to an earlier turn.
        if hook["state"] in ("done", "stopped"):
            task.state = hook["state"]
            task.last = max(task.last, at)
            task.waiting.clear()
            task.running.clear()
            task.note = ""
        elif hook["state"] == "waiting" and task.last <= at + 2:
            # A newer log record means the prompt was answered.
            task.waiting.add("hook:" + hook.get("event", ""))
        return task


def alive(pid):
    if sys.platform == "win32":  # os.kill would end the process there.
        import opener
        return bool(opener.process_name(pid))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    return True


class LiveSessions:
    """Claude Code keeps sessions/<pid>.json while a session runs. A session is reported as ended only
    when its process is gone, or when its file was there before; older versions write no such files."""

    def __init__(self, folder):
        self.folder = folder
        self.cache = {}
        self.seen = set()
        self.gone = {}

    def ended(self, now=None):
        """Sessions whose Claude Code process is known to be gone: id -> when that was noticed.

        A record written after that moment proves the session lives on elsewhere, for example
        in a container whose process numbers mean nothing here."""
        cache, live, dead = {}, set(), set()
        try:
            paths = list(self.folder.glob("*.json"))
        except OSError:
            return {}
        for path in paths:
            try:
                version = path.stat().st_mtime_ns
                entry = self.cache.get(path)
                if not entry or entry[0] != version:
                    row = json.loads(path.read_text(encoding="utf-8"))
                    entry = version, int(row["pid"]), str(row["sessionId"])
            except (OSError, ValueError, TypeError, KeyError):
                entry = self.cache.get(path)  # Being rewritten: keep what it said.
                if not entry:
                    continue
            cache[path] = entry
            (live if alive(entry[1]) else dead).add(entry[2])
        self.cache = cache
        self.seen |= live
        now = time.time() if now is None else now
        self.gone = {key: self.gone.get(key, now) for key in (dead | self.seen) - live}
        return self.gone


class Monitor:
    def __init__(self, home=HOME, claude_home=CLAUDE_HOME, hooks=None, sources=None, pins=None):
        self.live = LiveSessions(claude_home / "sessions")
        self.root = home / "sessions"
        self.claude_root = claude_home / "projects"
        self.index = home / "session_index.jsonl"
        self.titles = {}
        self.version = None
        self.readers = {}
        self.hooks = hooks if hooks is not None else HookStates()
        # Other AI tools (sources.Sources); the dashboard turns them on, tests leave them off.
        self.sources = sources
        # PinnedTasks: pinned conversations stay listed after a day without new records.
        self.pins = pins

    def refresh_titles(self):
        stat = self.index.stat()
        version = stat.st_size, stat.st_mtime_ns
        if version != self.version:
            titles = {}
            with self.index.open("rb") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        titles[row["id"]] = clean(row["thread_name"])
                    except (ValueError, TypeError, KeyError):
                        continue
            self.titles, self.version = titles, version

    def poll(self):
        if not self.root.is_dir() and not self.claude_root.is_dir():
            others = self.sources.poll([]) if self.sources else []
            if not others:
                raise FileNotFoundError(self.root)
            return others, ""
        warning = ""
        if self.root.is_dir():
            try:
                self.refresh_titles()
            except OSError:
                warning = "Codex 제목을 읽지 못했습니다."
        readers = {}
        tasks = []
        now = time.time()
        hooks = self.hooks.load()
        ended = self.live.ended()
        pinned = self.pins.keys if self.pins else frozenset()
        sources = ((p, Reader) for p in self.root.rglob("rollout-*.jsonl") if THREAD.fullmatch(p.stem[-36:]))
        claude = ((p, ClaudeReader) for p in self.claude_root.glob("*/*.jsonl") if THREAD.fullmatch(p.stem))
        for path, reader_type in itertools.chain(sources, claude):
            reader = self.readers.get(path)
            try:
                stat = path.stat()
                key = "claude:" + path.stem if reader_type is ClaudeReader else path.stem[-36:]
                if reader is None and stat.st_mtime < now - DAY and key not in pinned:
                    continue  # Untouched for a day: nothing in it would be shown.
                reader = reader or reader_type(path)
                reader.update(path, stat)
            except OSError:
                warning = "일부 기록을 읽지 못했습니다."
                continue
            readers[path] = reader
            if reader.bad:
                warning = "일부 기록을 해석하지 못했습니다."
            if reader.skip or not reader.task.state:
                continue
            t = replace(reader.task, waiting=reader.task.waiting.copy(), running=dict(reader.task.running))
            if t.claude:
                HookStates.apply(t, hooks.get(t.key.removeprefix("claude:")))
                if t.state == "active" and t.last <= ended.get(t.key.removeprefix("claude:"), 0):
                    t.state, t.note = "stopped", ""  # The terminal was closed while Claude worked.
                    t.waiting.clear()
                    t.running.clear()
            if now - t.last > DAY and t.key not in pinned:
                continue
            t.title = t.title or self.titles.get(t.key) or t.project or "새 작업"
            tasks.append(t)
        self.readers = readers
        if self.sources:
            tasks += self.sources.poll(tasks, now)
        return tasks, warning
