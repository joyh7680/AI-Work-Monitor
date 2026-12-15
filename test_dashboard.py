import json
import runpy
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from monitor import HiddenTasks, Settings, Task


class FinishedMenuTest(unittest.TestCase):
    def test_clear_and_undo(self):
        dashboard = runpy.run_path(str(Path(__file__).with_name("dashboard.pyw")))
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch("threading.Thread.start"), tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "hidden.json"
            previous = Task("previous", state="done")
            path.write_text(json.dumps([previous.fingerprint]))
            folder = Path(folder)
            (folder / "settings.json").write_text(json.dumps({"notify": False}))
            with patch.dict(dashboard["Dashboard"].__init__.__globals__, {
                    "HiddenTasks": lambda: HiddenTasks(path), "Settings": lambda: Settings(folder / "settings.json"),
                    "APP_DATA": folder, "PID_FILE": folder / "pid", "SHOW_REQUEST": folder / "show",
                    "STATE_FILE": folder / "state.json"}):
                app = dashboard["Dashboard"](root)
            app.loading = False
            now = time.time()
            tasks = [Task(str(n), state="done", last=now) for n in range(42)]
            tasks.append(Task("claude:test", state="stopped", last=now))
            app.tasks = tasks + [previous, Task("running", state="active", last=now),
                                 Task("waiting", state="active", waiting={"question"}, last=now)]
            app.flash = {"1": now + 60}
            app.render()
            left, _, right, _ = app.finished_bounds
            event = SimpleNamespace(x=app.px((left+right)/2), y=app.px(78), x_root=0, y_root=0)
            with patch.object(app.menu, "tk_popup") as popup:
                app.tab_menu(SimpleNamespace(x=app.px(left-25), y=event.y))
                popup.assert_not_called()
                app.tab_menu(event)
                popup.assert_called_once()
                self.assertIn("43", app.menu.entrycget(0, "label"))
                late = Task("late", state="done", last=now)
                app.tasks.append(late)
                app.render()
                app.menu.invoke(0)
                self.assertEqual(app.finished, [late])
                self.assertFalse(app.flash)
                self.assertEqual(app.hidden.entries, {t.fingerprint for t in tasks + [previous]})
                app.hidden = HiddenTasks(path)
                app.undo()
                self.assertEqual(app.hidden.entries, {previous.fingerprint})
                app.select(3)
                app.toggle_size()
                app.tab_menu(event)
                app.menu.invoke(0)
                app.tab_menu(event)
                self.assertEqual(app.menu.entrycget(0, "state"), "disabled")
                app.menu.invoke(1)
                self.assertEqual(len(app.finished), 44)
                app.undo()
                self.assertFalse(app.hidden.entries)
