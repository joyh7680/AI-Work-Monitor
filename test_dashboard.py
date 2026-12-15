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


class DashboardTest(unittest.TestCase):
    def make_app(self, path):
        dashboard = runpy.run_path(str(Path(__file__).with_name("dashboard.pyw")))
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        folder = path.parent
        (folder / "settings.json").write_text(json.dumps({"pet": False, "notify": False}))
        cls = dashboard["Dashboard"]
        with patch("threading.Thread.start"), patch.object(root, "after"), patch.dict(cls.__init__.__globals__, {
                "HiddenTasks": lambda: HiddenTasks(path), "Settings": lambda: Settings(folder / "settings.json"),
                "APP_DATA": folder, "PID_FILE": folder / "pid", "SHOW_REQUEST": folder / "show",
                "STATE_FILE": folder / "state.json"}):
            app = cls(root)
        app.loading = False
        return app

    def test_click_hides_only_selected_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "hidden.json"
            app = self.make_app(path)
            first = Task("first", state="done", turn="one")
            second = Task("second", state="done")
            app.tasks = [first, second]
            app.flash = {first.key: time.time() + 60}
            app.render()
            # Tk dispatches generated mouse events only to mapped widgets.
            app.root.attributes("-alpha", 0)
            app.root.deiconify()
            app.root.update()
            with patch.object(app, "open_task") as opened:
                app.card_click(SimpleNamespace(x=0, y=0))
                opened.assert_not_called()
                self.assertFalse(app.hidden.entries)
                for stamp in (1000, 1100):
                    app.listing.event_generate("<Button-1>", x=app.px(50), y=app.px(25), time=stamp)
                    app.listing.event_generate("<ButtonRelease-1>", x=app.px(50), y=app.px(25), time=stamp+10)
                opened.assert_called_once_with(first.key)
            self.assertEqual(app.finished, [second])
            self.assertFalse(app.flash)
            app.hidden = HiddenTasks(path)
            self.assertEqual(app.visible(), [second])
            app.undo()
            self.assertEqual(app.visible(), [first, second])

            first.state, first.last = "active", time.time()
            app.select(1)
            with patch.object(app, "open_task"):
                app.card_click(SimpleNamespace(x=app.px(50), y=app.px(25)))
            self.assertEqual(app.visible(), [second])
            first.turn = "two"
            self.assertEqual(app.visible(), [first, second])

    def test_clear_and_undo(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "hidden.json"
            previous = Task("previous", state="done")
            path.write_text(json.dumps([previous.fingerprint]))
            app = self.make_app(path)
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
