import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from monitor import DAY, STALE, HiddenTasks, Monitor, PinnedTasks, TaskOrder


class MonitorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.key = "00000000-0000-0000-0000-000000000001"
        self.log = self.home / "sessions" / "2026" / "12" / "01" / f"rollout-date-{self.key}.jsonl"
        self.log.parent.mkdir(parents=True)
        self.index = self.home / "session_index.jsonl"
        self.title("작업 제목")
        self.claude = self.home / "claude"
        self.clog = self.claude / "projects" / "C-Projects" / f"{self.key}.jsonl"
        self.monitor = Monitor(self.home, self.claude)
        self.now = time.time()

    def title(self, name):
        with self.index.open("a", encoding="utf8") as f:
            print(json.dumps({"id": self.key, "thread_name": name}), file=f)

    def write(self, kind, family="event_msg", age=0, complete=True, **kwargs):
        stamp = datetime.fromtimestamp(self.now - age, timezone.utc).isoformat()
        row = {"timestamp":stamp, "type":family, "payload":{"type":kind, **kwargs}}
        with self.log.open("ab") as f:
            f.write(json.dumps(row).encode() + (b"\n" if complete else b""))

    def read(self):
        tasks, warning = self.monitor.poll()
        self.assertFalse(warning)
        return tasks

    def test_lifecycle(self):
        self.write("meta","session_meta",cwd=r"C:\Projects\예제",thread_source="user")
        self.write("task_started",turn_id="t1")
        self.write("message","response_item",role="user",content=[{"text":"private"}])
        self.write("message","response_item",role="assistant",phase="commentary",content=[{"text":"안내"}])
        self.write("message","response_item",role="assistant",phase="final_answer",content=[{"text":"final"}])
        task, = self.read()
        self.assertEqual((task.project, task.title, task.note, task.state),("예제", "작업 제목", "안내", "active"))
        self.write("task_complete",turn_id="t1",complete=False)
        self.assertEqual(self.read()[0].state, "active")
        with self.log.open("ab") as f:
            f.write(b"\n")
        self.assertEqual(self.read()[0].state, "done")
        self.write("task_started",turn_id="t2")
        self.title("바뀐 이름")
        self.write("task_complete",turn_id="t1")
        other, = self.read()
        self.assertEqual((other.title,other.note,other.state),("바뀐 이름","","active"))
        self.write("turn_aborted",turn_id="t2")
        self.assertEqual(self.read()[0].state,"stopped")
        self.log.unlink()
        self.assertFalse(self.read())

    def test_old_active_and_input(self):
        self.write("task_started",age=DAY*3)
        self.assertFalse(self.read())
        self.write("custom_tool_call","response_item",age=STALE+1)
        self.assertEqual(self.read()[0].status(self.now),"stale")
        self.write("function_call","response_item",name="request_user_input",call_id="1")
        self.assertEqual(self.read()[0].status(self.now),"waiting")
        self.write("function_call_output","response_item",call_id="1")
        self.assertEqual(self.read()[0].status(self.now),"active")
        self.write("task_complete")
        with patch("monitor.time.time",return_value=self.now+DAY+1):
            self.assertFalse(self.read())

    def test_review_ignored(self):
        self.write("meta","session_meta",thread_source="guardian_review")
        self.write("task_started")
        self.assertFalse(self.read())

    def test_truncation_and_missing_index(self):
        self.write("task_started")
        self.write("task_complete")
        self.read()
        self.log.write_bytes(b"")
        self.assertFalse(self.read())
        self.write("task_started")
        self.index.unlink()
        tasks, warning = self.monitor.poll()
        self.assertTrue(warning)
        self.assertEqual(tasks[0].state,"active")

    def claude_row(self, kind, content=None, **fields):
        self.clog.parent.mkdir(parents=True, exist_ok=True)
        row = dict(type=kind, cwd=r"C:\Projects\팀", timestamp=datetime.now(timezone.utc).isoformat(), **fields)
        if content is not None:
            row["message"] = {"content":content}
        with self.clog.open("a", encoding="utf-8") as f:
            print(json.dumps(row, ensure_ascii=False),file=f)

    def test_claude_only(self):
        self.monitor = Monitor(self.home / "absent", self.claude)
        self.claude_row("user", "보고서 검토", uuid="a")
        self.claude_row("assistant", [{"type":"tool_use","name":"AskUserQuestion","id":"ask"}])
        task, = self.read()
        self.assertTrue(task.claude)
        self.assertEqual((task.project, task.title, task.status(self.now)), ("팀","보고서 검토","waiting"))
        self.claude_row("user", [{"type":"tool_result","tool_use_id":"ask","content":"private"}])
        task, = self.read()
        self.assertEqual((task.turn,task.status(self.now)), ("a","active"))
        self.claude_row("assistant", message={"content":[],"stop_reason":"end_turn"})
        self.assertEqual(self.read()[0].state,"done")
        self.claude_row("custom-title",customTitle="새 제목")
        self.claude_row("user", "계속",uuid="b")
        self.claude_row("user", "[Request interrupted by user for tool use]")
        task, = self.read()
        self.assertEqual((task.turn,task.title,task.state),("b","새 제목","stopped"))

    def test_persistent_hide_and_new_turn(self):
        path = self.home / "preferences" / "hidden.json"
        self.write("task_started", turn_id="same")
        self.claude_row("user","private",uuid="same")
        codex, claude = self.read()
        hidden = HiddenTasks(path)
        hidden.hide(codex)
        self.assertNotIn(claude.fingerprint,hidden.entries)
        hidden.hide(claude)
        self.assertNotIn("private",path.read_text())
        self.write("task_complete",turn_id="same")
        self.claude_row("system",subtype="turn_duration")
        hidden = HiddenTasks(path)
        tasks = self.read()
        self.assertTrue(all(t.fingerprint in hidden.entries for t in tasks))
        self.assertEqual(hidden.last_hidden(tasks).key,claude.key)
        hidden.restore(claude)
        self.assertEqual(hidden.last_hidden(tasks).key,codex.key)
        self.write("task_started",turn_id="next")
        self.assertIsNone(hidden.last_hidden(self.read()))
        self.assertIn("private",self.clog.read_text(encoding="utf8"))

    def test_task_order_store(self):
        path = self.home / "preferences" / "order.json"
        path.parent.mkdir(exist_ok=True)
        for broken in ("{", "[1]", '{"a": "x", "": 1, "b": true, "c": 2}'):
            path.write_text(broken)
            self.assertEqual(TaskOrder(path).ranks, {"c": 2.0} if "c" in broken else {})
        order = TaskOrder(path)
        self.assertLess(order.order("new"), order.order("c"))  # Unranked tasks come first.
        order.arrange(["b", "a"], known={"a", "b"})
        self.assertEqual(TaskOrder(path).ranks, {"b": 0.0, "a": 1.0})  # "c" is gone, so its rank goes.
        self.assertLess(order.order("b"), order.order("a"))

    def test_pinned_store_and_age(self):
        path = self.home / "preferences" / "pinned.json"
        for broken in ("{", "[1, 2]", '{"a": "x", "": 1, "b": true, "c": 2}'):
            path.parent.mkdir(exist_ok=True)
            path.write_text(broken)
            self.assertEqual(PinnedTasks(path).times, {"c": 2.0} if "c" in broken else {})
        path.unlink()
        pins = PinnedTasks(path)
        self.assertFalse(pins.keys)
        pins.toggle("b")
        pins.toggle(self.key)
        self.assertEqual(sorted(PinnedTasks(path).keys), sorted(["b", self.key]))
        self.assertLess(pins.order("b"), pins.order(self.key))
        self.assertLess(pins.order(self.key), pins.order("other"))
        pins.reorder([self.key, "b", "gone"])
        self.assertLess(PinnedTasks(path).order(self.key), PinnedTasks(path).order("b"))
        self.assertEqual(sorted(PinnedTasks(path).keys), sorted(["b", self.key]))
        PinnedTasks(path).toggle("b")
        self.assertEqual(PinnedTasks(path).keys, {self.key})
        # A pinned conversation stays listed after a day without new records.
        self.write("task_complete", age=DAY*3)
        self.assertFalse(self.read())
        self.monitor = Monitor(self.home, self.claude, pins=PinnedTasks(path))
        self.assertEqual([t.key for t in self.read()], [self.key])
        self.log.unlink()
        self.assertFalse(self.read())
        self.assertIn(self.key, PinnedTasks(path))


if __name__ == "__main__":
    unittest.main()
