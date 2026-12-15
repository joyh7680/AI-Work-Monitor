import json
import runpy
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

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
            (folder / "settings.json").write_text(json.dumps({"pet": False, "notify": False}))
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
            event = SimpleNamespace(x=app.px(390), y=app.px(78), x_root=0, y_root=0)
            with patch.object(app.menu, "tk_popup") as popup:
                app.tab_menu(SimpleNamespace(x=app.px(270), y=event.y))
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


class HideWindowTest(unittest.TestCase):
    def make(self, settings=None):
        self.dashboard = dashboard = runpy.run_path(str(Path(__file__).with_name("dashboard.pyw")))
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        (folder / "settings.json").write_text(json.dumps(settings or {"pet": False, "notify": False}))
        with patch("threading.Thread.start"), patch.dict(dashboard["Dashboard"].__init__.__globals__, {
                "HiddenTasks": lambda: HiddenTasks(folder / "hidden.json"),
                "Settings": lambda: Settings(folder / "settings.json"), "MENU": False,
                "APP_DATA": folder, "PID_FILE": folder / "pid", "SHOW_REQUEST": folder / "show",
                "STATE_FILE": folder / "state.json"}):
            app = dashboard["Dashboard"](root)
        self.globals = dashboard["Dashboard"].__init__.__globals__
        app.loading = False
        app.root = MagicMock()
        app.root.state.return_value = "normal"
        return app

    def button(self, app, label):
        app.render()
        return next(b for b in app.buttons if b[4] == label)

    def test_header_buttons_do_not_overlap(self):
        app = self.make()
        for width in (380, 464, 900):
            for small in (False, True):
                app.width, app.small = width, small
                app.render()
                header = sorted(b[:4] for b in app.buttons if b[1] == 14 and b[4] != "settings")
                self.assertEqual(len(header), 3)
                self.assertGreaterEqual(header[0][0], 143 + 45 + 4)  # Right of the widest status text.
                for left, right in zip(header, header[1:]):
                    self.assertLess(left[2], right[0])
                self.assertLessEqual(header[-1][2], width - 15)
        self.assertEqual([b[4] for b in sorted(app.buttons) if b[1] == 14 and b[4] != "settings"],
                         [app.hide_window, app.toggle_pin, app.toggle_size])

    def test_hide_and_bring_back(self):
        app = self.make()
        app.pet = MagicMock()
        app.pet.reachable.return_value = True
        with patch.object(self.globals["macwindow"], "activate") as activate, \
                patch.object(self.globals["macwindow"], "float_window") as float_window, \
                patch.dict(self.globals, {"messagebox": MagicMock()}):
            app.hide_window()
            app.root.withdraw.assert_called_once()
            self.assertTrue(app.window_hidden)
            app.root.state.return_value = "withdrawn"
            app.tick()
            app.root.deiconify.assert_not_called()  # The pet can still bring it back.
            app.pet_command("dashboard", "")
            app.root.deiconify.assert_called_once()
            app.root.focus_force.assert_called_once()
            self.assertFalse(app.window_hidden)
            if self.globals["MAC"]:
                activate.assert_called_once_with(self.globals["TITLE"])
                float_window.assert_called_once_with(self.globals["TITLE"], True)  # Pinned: float again.
            app.hide_window()
            app.pet_command("still", "1")
            self.assertTrue(app.settings["pet_still"])
            app.bring_front(self.globals["TABS"]["attention"] if app.attention() else None)
            self.assertEqual(app.root.deiconify.call_count, 2)
            self.globals["messagebox"].showinfo.assert_not_called()

    def test_pet_click_brings_dashboard_forward(self):
        app = self.make()
        made = {}

        def fake_pet(root, on_click, **kwargs):
            made.update(kwargs, on_click=on_click)
            return MagicMock()
        fake = MagicMock(Pet=fake_pet)
        with patch.dict("sys.modules", {"pet": fake}):
            app.toggle_pet(True)
        self.assertIn("still", made["config"])
        app.hide_window()
        app.root.state.return_value = "withdrawn"
        with patch.object(self.globals["macwindow"], "activate"), patch.object(self.globals["macwindow"], "float_window"):
            made["on_click"]()
        app.root.deiconify.assert_called_once()
        app.root.lift.assert_called()

    def test_hide_refused_without_pet_or_menu(self):
        app = self.make()
        box = MagicMock()
        with patch.dict(self.globals, {"messagebox": box}):
            app.pet = None
            app.hide_window()
            app.pet = MagicMock()
            app.pet.reachable.return_value = False  # The helper failed to build or start.
            app.hide_window()
        app.root.withdraw.assert_not_called()
        self.assertEqual(box.showinfo.call_count, 2)
        self.assertFalse(app.window_hidden)

    def test_hidden_window_returns_when_helper_dies(self):
        app = self.make()
        app.pet = MagicMock()
        app.pet.reachable.return_value = True
        app.hide_window()
        app.pet.reachable.return_value = False
        with patch.object(self.globals["macwindow"], "activate"), patch.object(self.globals["macwindow"], "float_window"):
            app.tick()
        app.root.deiconify.assert_called_once()
        self.assertFalse(app.window_hidden)
