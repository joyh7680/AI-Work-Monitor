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
PREFERENCES = DATA_ROOT / "AIWorkMonitor" / "hidden.json"
STALE = 300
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
    waiting: set = field(default_factory=set)

    @property
    def claude(self):
        return self.key.startswith("claude:")

    @property
    def fingerprint(self):
        identity = f"{self.key}/{self.turn or self.start}"
        return hashlib.sha256(identity.encode()).hexdigest()

    def status(self, now):
        if self.state == "active":
            if self.waiting:
                return "waiting"
            if now - self.last >= STALE:
                return "stale"
        return self.state

    def consume(self, obj, stamp):
        p = obj["payload"]
        typ = p.get("type")
        if obj["type"] == "event_msg":
            if typ == "task_started":
                self.state = "active"
                self.start = stamp
                self.turn = p.get("turn_id")
                self.waiting.clear()
                self.note = ""
            elif typ in ("task_complete", "turn_aborted", "task_aborted"):
                if self.turn and p.get("turn_id") and self.turn != p["turn_id"]:
                    return
                self.state = "done" if typ == "task_complete" else "stopped"
                self.waiting.clear()
                self.note = ""
            elif typ == "agent_message" and p.get("phase") == "commentary":
                self.note = clean(p.get("message"))
        elif obj["type"] == "response_item" and self.state == "active":
            if typ == "message" and p.get("role") == "assistant" and p.get("phase") == "commentary":
                self.note = clean(" ".join(item.get("text", "") for item in p.get("content", [])))
            elif typ == "function_call" and p.get("name") == "request_user_input":
                self.waiting.add(p.get("call_id"))
            elif typ == "function_call_output":
                self.waiting.discard(p.get("call_id"))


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
                self.task.project = project_name(p.get("cwd") or "")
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
        if b'"function_call_output"' in head and not self.task.waiting:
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
            t.project = project_name(row["cwd"])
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
                if t.state == "active":
                    t.last = stamp
                    t.note = ""
                return
            prompt = clean(" ".join(b.get("text", "") for b in blocks if b.get("type") == "text"))
            if prompt.startswith("[Request interrupted by user"):
                if t.state == "active":
                    t.state, t.last = "stopped", stamp
                    t.waiting.clear()
                return
            if row.get("isCompactSummary") or prompt.startswith(("<local-command-", "<command-name>", "<task-notification>")):
                return
            if not prompt and not any(b.get("type") in ("image", "document") for b in blocks):
                return
            t.turn = row.get("uuid")
            t.title = self.custom_title or prompt or "첨부 파일 작업"
            t.state, t.start, t.last, t.note = "active", stamp, stamp, ""
            t.waiting.clear()
            return
        if t.state != "active":
            return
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
                    t.note = {"Read":"파일을 읽고 있습니다.", "Edit":"파일을 수정하고 있습니다.",
                              "Write":"파일을 작성하고 있습니다.", "Bash":"명령을 실행하고 있습니다.",
                              "Grep":"파일 내용을 검색하고 있습니다."}.get(name, "도구를 사용하고 있습니다.")
        if t.state != "active":
            t.waiting.clear()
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


class Monitor:
    def __init__(self, home=HOME, claude_home=CLAUDE_HOME):
        self.root = home / "sessions"
        self.claude_root = claude_home / "projects"
        self.index = home / "session_index.jsonl"
        self.titles = {}
        self.version = None
        self.readers = {}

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
            raise FileNotFoundError(self.root)
        warning = ""
        if self.root.is_dir():
            try:
                self.refresh_titles()
            except OSError:
                warning = "Codex 제목을 읽지 못했습니다."
        readers = {}
        tasks = []
        now = time.time()
        sources = ((p, Reader) for p in self.root.rglob("rollout-*.jsonl") if THREAD.fullmatch(p.stem[-36:]))
        claude = ((p, ClaudeReader) for p in self.claude_root.glob("*/*.jsonl") if THREAD.fullmatch(p.stem))
        for path, reader_type in itertools.chain(sources, claude):
            reader = self.readers.get(path) or reader_type(path)
            try:
                reader.update(path, path.stat())
            except OSError:
                warning = "일부 기록을 읽지 못했습니다."
                continue
            readers[path] = reader
            if reader.bad:
                warning = "일부 기록을 해석하지 못했습니다."
            t = reader.task
            if reader.skip or not t.state or (t.status(now) != "active" and now - t.last > DAY):
                continue
            title = t.title or self.titles.get(t.key) or t.project or "새 작업"
            tasks.append(replace(t, title=title, waiting=t.waiting.copy()))
        self.readers = readers
        return tasks, warning
