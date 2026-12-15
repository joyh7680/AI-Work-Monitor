import hashlib
import json
import os
import runpy
import sqlite3
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import opener
import sources
from monitor import Monitor, Task

NOW = time.time()
WORKTREE = "/work/app"


def orca_output(state="working", agent="claude", name="제목", pane="tab1:leaf1", interrupted=False):
    agent_row = {"paneKey": pane, "orcaSessionId": "s1", "state": state, "agentType": agent,
                 "conversationName": name, "prompt": "PRIVATE PROMPT", "lastAssistantMessage": "PRIVATE ANSWER",
                 "interrupted": interrupted, "stateStartedAt": int((NOW - 30) * 1000),
                 "updatedAt": int((NOW - 5) * 1000), "activity": {"title": name}}
    return json.dumps({"ok": True, "result": {"worktrees": [
        {"path": WORKTREE, "isArchived": False, "agents": [agent_row]},
        {"path": "/old", "isArchived": True, "agents": [dict(agent_row, paneKey="x:y")]}]}})


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def touch(self, path, text="", age=0):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        os.utime(path, (NOW - age, NOW - age))
        return path


class PathsTest(unittest.TestCase):
    def test_windows_and_mac_locations(self):
        win = sources.paths("win32", {"APPDATA": r"C:\Users\u\AppData\Roaming"}, Path("C:/Users/u"))
        self.assertEqual(win["cursor_db"].parts[-4:], ("Cursor", "User", "globalStorage", "state.vscdb"))
        self.assertIn("Roaming", str(win["cursor_db"]))
        self.assertIn("Roaming", str(win["vscode_workspaces"]))
        self.assertEqual(win["copilot"], Path("C:/Users/u") / ".copilot" / "session-state")
        mac = sources.paths("darwin", {"COPILOT_HOME": "/c"}, Path("/Users/u"))
        self.assertEqual(mac["cursor_db"], Path("/Users/u/Library/Application Support/Cursor/User/globalStorage/state.vscdb"))
        self.assertEqual(mac["copilot"], Path("/c/session-state"))
        self.assertEqual(mac["opencode"], Path("/Users/u/.local/share/opencode"))

    def test_folder_from_uri(self):
        self.assertEqual(sources.uri_path("file:///Users/u/My%20App"), "/Users/u/My App")
        with patch.object(sources.sys, "platform", "darwin"):
            self.assertEqual(sources.uri_path("file:///c%3A/Work/app"), "c:/Work/app")
        self.assertEqual(sources.uri_path("vscode-remote://x"), "")
        self.assertTrue(sources.inside(r"C:\Work\App\sub", "c:/work/app"))
        self.assertFalse(sources.inside("/work/application", "/work/app"))


class OrcaTest(unittest.TestCase):
    def read(self, known, **kwargs):
        calls = []
        def run(args):
            calls.append(args)
            return orca_output(**kwargs)
        reader = sources.Orca(run=run, find=lambda: "/bin/orca")
        found = sources.Sources([reader]).poll(known, NOW)
        self.assertEqual(calls, [["/bin/orca", "worktree", "ps", "--json"]])
        return found

    def test_any_agent_becomes_task_without_prompt(self):
        with patch.object(sources.sys, "platform", "darwin"):
            t, = self.read([], agent="gemini", state="blocked")
        self.assertEqual((t.kind, t.cwd, t.title, t.status(NOW)), ("orca", WORKTREE, "제목", "waiting"))
        self.assertEqual(t.origin, {"orca": "tab1:leaf1", "bundle": sources.ORCA_BUNDLE})
        self.assertNotIn("PRIVATE", repr(t))
        self.assertEqual(self.read([], state="done", agent="cursor")[0].state, "done")
        self.assertEqual(self.read([], state="idle", agent="x")[0].state, "done")
        self.assertEqual(self.read([], interrupted=True, agent="x")[0].state, "stopped")
        self.assertEqual(self.read([], state="working", agent="x")[0].status(NOW), "active")
        self.assertEqual(self.read([], state="mystery", agent="x"), [])

    def test_merges_into_claude_task(self):
        claude = Task("claude:abc", state="active", cwd=WORKTREE + "/sub", title="제목", last=NOW, start=NOW)
        self.assertEqual(self.read([claude], state="blocked"), [])
        self.assertEqual(claude.origin["orca"], "tab1:leaf1")
        self.assertEqual(claude.status(NOW), "waiting")
        # A finished log task stays finished even when Orca still says working.
        done = Task("claude:def", state="done", cwd=WORKTREE, title="다른 제목", last=NOW - 60, origin={"bundle": "b"})
        self.assertEqual(self.read([done], state="working", name="새 이름"), [])
        self.assertEqual((done.state, done.origin), ("done", {"orca": "tab1:leaf1", "bundle": "b"}))
        # Two candidates and no matching title: keep Orca's own row rather than guess.
        two = [Task(f"claude:{n}", state="done", cwd=WORKTREE, title=str(n), last=NOW) for n in range(2)]
        self.assertEqual(len(self.read(two)), 1)
        codex = Task("00000000-0000-0000-0000-000000000001", state="active", cwd=WORKTREE, title="제목", last=NOW)
        self.assertEqual(self.read([codex], agent="claude")[0].kind, "orca")  # Other family: not merged.

    def test_missing_or_failing_cli(self):
        reader = sources.Orca(find=lambda: None)
        self.assertEqual(reader.poll([], NOW), [])
        self.assertGreaterEqual(reader.next, NOW + sources.BACKOFF)
        def fail(args):
            raise subprocess.TimeoutExpired(args, 3)
        reader = sources.Orca(run=fail, find=lambda: "/bin/orca")
        self.assertEqual(reader.poll([], NOW), [])
        reader = sources.Orca(run=lambda a: "not json", find=lambda: "/bin/orca")
        self.assertEqual(reader.poll([], NOW), [])

    def test_throttled(self):
        calls = []
        reader = sources.Orca(run=lambda a: calls.append(a) or orca_output(agent="x"), find=lambda: "/bin/orca")
        reader.poll([], NOW)
        reader.poll([], NOW + 1)
        self.assertEqual(len(calls), 1)
        reader.poll([], NOW + sources.INTERVAL)
        self.assertEqual(len(calls), 2)


class HerdrTest(unittest.TestCase):
    def poll(self, json_out=None, text_out=None, known=()):
        def run(args):
            if "--json" in args:
                if json_out is None:
                    raise subprocess.CalledProcessError(2, args)
                return json_out
            return text_out or ""
        return sources.Sources([sources.Herdr(run=run, find=lambda: "herdr")]).poll(list(known), NOW)

    def test_json_and_text(self):
        rows = json.dumps({"agents": [{"id": "p1", "agent": "aider", "state": "blocked", "cwd": "/w"},
                                      {"id": "p2", "agent": "codex", "state": "done", "cwd": "/w"},
                                      {"id": "p3", "agent": "x", "state": "unknown"}]})
        a, b = self.poll(rows)
        self.assertEqual((a.key, a.kind, a.status(NOW), a.cwd), ("herdr:p1", "herdr", "waiting", "/w"))
        self.assertEqual(b.state, "done")
        text = "PANE  AGENT   STATE    CWD\n1     claude  working  /w/my app\n"
        t, = self.poll(None, text)
        self.assertEqual((t.key, t.state, t.cwd), ("herdr:1", "active", "/w/my app"))
        self.assertEqual(self.poll(None, "no columns here\n1 2 3"), [])

    def test_merge_and_missing(self):
        claude = Task("claude:a", state="active", cwd="/w", title="claude", last=NOW)
        rows = json.dumps([{"pane": "1", "agent": "claude", "state": "blocked", "cwd": "/w"}])
        self.assertEqual(self.poll(rows, known=[claude]), [])
        self.assertIn("herdr", claude.waiting)
        self.assertEqual(sources.Herdr(find=lambda: None).poll([], NOW), [])


class CursorTest(Base):
    def make(self, updated=NOW, blocking=False, status="completed", generating=(), archived=0):
        db = self.dir / "globalStorage" / "state.vscdb"
        db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE IF NOT EXISTS composerHeaders (composerId TEXT PRIMARY KEY, workspaceId TEXT,"
                    " createdAt INTEGER, lastUpdatedAt INTEGER, isArchived INTEGER, isSubagent INTEGER, value TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS cursorDiskKV (key TEXT PRIMARY KEY, value BLOB)")
        head = {"name": "커서 작업", "hasBlockingPendingActions": blocking}
        con.execute("INSERT OR REPLACE INTO composerHeaders VALUES ('c1','ws1',?,?,?,0,?)",
                    (int((NOW - 100) * 1000), int(updated * 1000), archived, json.dumps(head)))
        con.execute("INSERT OR REPLACE INTO composerHeaders VALUES ('sub','ws1',0,?,0,1,'{}')", (int(NOW * 1000),))
        data = {"status": status, "generatingBubbleIds": list(generating), "name": "x"}
        con.execute("INSERT OR REPLACE INTO cursorDiskKV VALUES ('composerData:c1', ?)", (json.dumps(data).encode(),))
        con.commit()
        con.close()
        self.touch(self.dir / "workspaceStorage" / "ws1" / "workspace.json",
                   json.dumps({"folder": "file:///Users/u/My%20App"}))
        return sources.Cursor(db, self.dir / "workspaceStorage")

    def test_states_folder_and_click_target(self):
        t, = self.make().read([], NOW)
        self.assertEqual((t.key, t.kind, t.title, t.cwd, t.state), ("cursor:c1", "cursor", "커서 작업", "/Users/u/My App", "done"))
        self.assertEqual(t.origin, {"bundle": sources.CURSOR_BUNDLE, "exe": "cursor.exe"})
        self.assertEqual(self.make(blocking=True).read([], NOW)[0].status(NOW), "waiting")
        self.assertEqual(self.make(generating=["b"]).read([], NOW)[0].status(NOW), "active")
        self.assertEqual(self.make(status="aborted").read([], NOW)[0].state, "stopped")
        self.assertEqual(self.make(updated=NOW - 2 * sources.DAY).read([], NOW), [])
        self.assertEqual(self.make(archived=1).read([], NOW), [])

    def test_read_only_and_absent(self):
        reader = self.make()
        db = reader.db
        before = db.read_bytes()
        reader.read([], NOW)
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(sources.Cursor(self.dir / "none.vscdb", self.dir).poll([], NOW), [])
        self.touch(self.dir / "bad.vscdb", "not a database")
        self.assertEqual(sources.Cursor(self.dir / "bad.vscdb", self.dir).poll([], NOW), [])


class CursorAgentTest(Base):
    def test_meta_name_and_recent_write(self):
        db = self.dir / "chats" / "h" / "chat1" / "store.db"
        db.parent.mkdir(parents=True)
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE meta (key TEXT, value TEXT)")
        meta = json.dumps({"agentId": "a", "name": "CLI 작업", "createdAt": int((NOW - 50) * 1000)})
        con.execute("INSERT INTO meta VALUES ('0', ?)", (meta.encode().hex(),))
        con.commit()
        con.close()
        os.utime(db, (NOW - 5, NOW - 5))
        t, = sources.CursorAgent(self.dir / "chats").read([], NOW)
        self.assertEqual((t.key, t.kind, t.title, t.state), ("cursor-agent:chat1", "cursor-agent", "CLI 작업", "active"))
        os.utime(db, (NOW - 600, NOW - 600))
        self.assertEqual(sources.CursorAgent(self.dir / "chats").read([], NOW)[0].state, "done")


class CopilotTest(Base):
    def test_cli_turns(self):
        events = [{"type": "session.start", "data": {"context": {"cwd": "/w/proj"}}},
                  {"type": "user.message", "data": {"content": "PRIVATE"}, "timestamp": "2026-12-01T00:00:00Z"},
                  {"type": "assistant.turn_start", "timestamp": "2026-12-01T00:00:01Z"}]
        log = self.touch(self.dir / "s" / "sess1" / "events.jsonl", "\n".join(map(json.dumps, events)) + "\n")
        t, = sources.CopilotCli(self.dir / "s").read([], NOW)
        self.assertEqual((t.key, t.kind, t.cwd, t.title, t.state), ("copilot:sess1", "copilot", "/w/proj", "proj", "active"))
        self.assertNotIn("PRIVATE", repr(t))
        with log.open("a") as f:
            f.write(json.dumps({"type": "assistant.turn_end"}) + "\n")
        os.utime(log, (NOW, NOW + 1))
        self.assertEqual(sources.CopilotCli(self.dir / "s").read([], NOW)[0].state, "done")

    def test_vscode_chat_sessions(self):
        ws = self.dir / "ws" / "abc"
        self.touch(ws / "workspace.json", json.dumps({"folder": "file:///w/site"}))
        self.touch(ws / "chatSessions" / "one.json", json.dumps({"customTitle": "정리 작업", "requests": []}), age=5)
        self.touch(ws / "chatSessions" / "two.jsonl", json.dumps({"kind": 0, "v": {}}) + "\n", age=900)
        a, b = sources.CopilotVscode(self.dir / "ws").read([], NOW)
        self.assertEqual((a.title, a.cwd, a.state, a.kind), ("정리 작업", "/w/site", "active", "copilot-vscode"))
        self.assertEqual((b.title, b.state), ("site", "done"))
        self.assertEqual(a.origin, {"bundle": sources.VSCODE_BUNDLE, "exe": "code.exe"})


class GeminiTest(Base):
    def test_hash_folder_and_states(self):
        folder = "/w/gem"
        chats = self.dir / "tmp" / hashlib.sha256(folder.encode()).hexdigest() / "chats"
        session = {"sessionId": "1", "startTime": "2026-12-01T00:00:00Z", "lastUpdated": "2026-12-01T00:01:00Z",
                   "messages": [{"type": "user", "content": "PRIVATE"},
                                {"type": "gemini", "toolCalls": [{"status": "awaiting_approval"}]}]}
        path = self.touch(chats / "session-a.json", json.dumps(session))
        known = [Task("claude:x", cwd=folder)]
        t, = sources.Gemini(self.dir / "tmp").read(known, NOW)
        self.assertEqual((t.cwd, t.title, t.status(NOW)), (folder, "gem", "waiting"))
        self.assertNotIn("PRIVATE", repr(t))
        session["messages"][-1]["toolCalls"] = [{"status": "success"}]
        path.write_text(json.dumps(session))
        os.utime(path, (NOW, NOW + 1))
        t, = sources.Gemini(self.dir / "tmp").read([], NOW)
        self.assertEqual((t.cwd, t.title, t.state), ("", "Gemini 작업", "done"))


class OpencodeTest(Base):
    def test_database_and_json_files(self):
        db = self.dir / "oc" / "opencode.db"
        db.parent.mkdir()
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE session (id TEXT, title TEXT, directory TEXT, time_created INTEGER, time_updated INTEGER)")
        con.execute("INSERT INTO session VALUES ('s1','오픈 작업','/w/oc',?,?)", (int((NOW - 50) * 1000), int((NOW - 5) * 1000)))
        con.execute("INSERT INTO session VALUES ('s2','옛 작업','/w/oc',0,?)", (int((NOW - 900) * 1000),))
        con.commit()
        con.close()
        a, b = sources.Opencode(self.dir / "oc").read([], NOW)
        self.assertEqual((a.key, a.title, a.cwd, a.state, b.state), ("opencode:s1", "오픈 작업", "/w/oc", "active", "done"))
        legacy = self.dir / "legacy"
        self.touch(legacy / "storage" / "session" / "p" / "s3.json",
                   json.dumps({"id": "s3", "title": "파일 작업", "directory": "/w/x",
                               "time": {"created": 1, "updated": int((NOW - 10) * 1000)}}))
        t, = sources.Opencode(legacy).read([], NOW)
        self.assertEqual((t.key, t.title, t.state), ("opencode:s3", "파일 작업", "active"))


class AiderTest(Base):
    def test_only_known_folders(self):
        known_dir, worktree, unknown = self.dir / "a", self.dir / "b", self.dir / "c"
        for folder, age in ((known_dir, 5), (worktree, 900), (unknown, 5)):
            self.touch(folder / ".aider.chat.history.md", "PRIVATE", age)
        reader = sources.Aider(lambda: [str(worktree)])
        a, b = reader.read([Task("claude:x", cwd=str(known_dir))], NOW)
        self.assertEqual((a.project, a.state, b.project, b.state), ("a", "active", "b", "done"))


class MonitorTest(Base):
    def test_sources_alone_and_failing_reader(self):
        class Broken(sources.Reader):
            def read(self, known, now):
                raise RuntimeError("boom")
        class One(sources.Reader):
            def read(self, known, now):
                return [sources.task("x:1", "gemini", "/w", "t", "done", now, now)]
        monitor = Monitor(self.dir / "none", self.dir / "none2", sources=sources.Sources([Broken(), One()]))
        tasks, warning = monitor.poll()
        self.assertEqual(([t.key for t in tasks], warning), (["x:1"], ""))
        with self.assertRaises(FileNotFoundError):
            Monitor(self.dir / "none", self.dir / "none2", sources=sources.Sources([Broken()])).poll()


class ClickTest(unittest.TestCase):
    def setUp(self):
        self.board = runpy.run_path(str(Path(__file__).with_name("dashboard.pyw")))["Dashboard"]

    def click(self, task, result=True):
        shown = []
        fake = SimpleNamespace(tasks=[task], root=SimpleNamespace(after=lambda ms, f: f()), flash={})
        fake.open_other = lambda t: self.board.open_other(fake, t)
        class Now:
            def __init__(self, target, daemon):
                self.target = target
            def start(self):
                self.target()
        globs = self.board.open_task.__globals__
        with patch.dict(globs, {"threading": SimpleNamespace(Thread=Now)}), \
                patch.object(globs["messagebox"], "showinfo", lambda *a, **k: shown.append(a)), \
                patch.object(opener, "open_session", return_value=result) as open_session:
            self.board.open_task(fake, task.key)
        return open_session, shown

    def test_routes_by_source(self):
        orca = sources.task("orca:1", "orca", "/w", "t", origin={"orca": "a:b", "bundle": sources.ORCA_BUNDLE})
        call, shown = self.click(orca)
        call.assert_called_once_with(orca.origin, "/w", title="t")
        self.assertEqual(shown, [])
        cursor = sources.task("cursor:1", "cursor", "/w", "t", origin=sources.editor_origin(sources.CURSOR_BUNDLE, "cursor.exe"))
        call, _ = self.click(cursor)
        self.assertEqual(call.call_args[0][0]["bundle"], sources.CURSOR_BUNDLE)
        call, shown = self.click(cursor, result=False)
        self.assertEqual(len(shown), 1)
        herdr = sources.task("herdr:1", "herdr", "/w", "t")
        call, shown = self.click(herdr)
        call.assert_not_called()  # Nothing recorded to jump to: say so instead.
        self.assertIn("Herdr", shown[0][1])

    def test_opener_uses_editor_and_orca_origin(self):
        calls = []
        run = lambda args, timeout=5: calls.append(args) or ""
        with patch.object(opener, "MAC", True), patch.object(opener, "WINDOWS", False), \
                tempfile.TemporaryDirectory() as folder:
            self.assertTrue(opener.open_session(sources.editor_origin(sources.CURSOR_BUNDLE, "cursor.exe"), folder, run=run))
        self.assertEqual(calls, [["/usr/bin/open", "-b", sources.CURSOR_BUNDLE, folder]])


if __name__ == "__main__":
    unittest.main()
