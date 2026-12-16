import json
import runpy
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from monitor import HiddenTasks, PinnedTasks, Settings, Task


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


class PinTaskTest(unittest.TestCase):
    def make(self):
        dashboard = runpy.run_path(str(Path(__file__).with_name("dashboard.pyw")))
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = folder = Path(temp.name)
        (folder / "settings.json").write_text(json.dumps({"pet": False, "notify": False}))
        with patch("threading.Thread.start"), patch.dict(dashboard["Dashboard"].__init__.__globals__, {
                "HiddenTasks": lambda: HiddenTasks(folder / "hidden.json"),
                "PinnedTasks": lambda: PinnedTasks(folder / "pinned.json"),
                "Settings": lambda: Settings(folder / "settings.json"), "MENU": False,
                "APP_DATA": folder, "PID_FILE": folder / "pid", "SHOW_REQUEST": folder / "show",
                "STATE_FILE": folder / "state.json"}):
            app = dashboard["Dashboard"](root)
        self.globals = dashboard["Dashboard"].__init__.__globals__
        app.loading = False
        now = time.time()
        app.tasks = [Task("claude:a", project="긴 프로젝트 이름" * 4, title="새 작업", state="done", last=now - 60),
                     Task("b", project="p", title="진행", state="active", start=now - 45000, last=now),
                     Task("c", project="p", title="질문", state="active", waiting={"q"}, last=now - 30)]
        return app

    def keys(self, app):
        app.render()
        return [key for _, _, key in sorted(app.cards)]

    def test_pinned_first_in_every_tab(self):
        app = self.make()
        self.assertEqual(self.keys(app), ["b", "c", "claude:a"])
        app.toggle_task_pin("claude:a")
        app.toggle_task_pin("c")
        self.assertEqual(self.keys(app), ["claude:a", "c", "b"])
        app.select(3)
        self.assertEqual(self.keys(app), ["claude:a"])
        app.select(2)
        self.assertEqual(self.keys(app), ["c"])
        app.select(0)
        # A pinned task whose conversation is gone leaves no card, but the pin is kept.
        app.tasks = [t for t in app.tasks if t.key != "claude:a"]
        self.assertEqual(self.keys(app), ["c", "b"])
        self.assertIn("claude:a", PinnedTasks(self.folder / "pinned.json"))

    def test_menu_click_and_layout(self):
        app = self.make()
        app.render()
        top, bottom, key = sorted(app.cards)[0]
        event = SimpleNamespace(x=app.px(200), y=app.px(top + 50), x_root=0, y_root=0)
        with patch.object(app.menu, "tk_popup"):
            app.card_menu(event)
            self.assertEqual(app.menu.entrycget(0, "label"), "위에 고정")
            app.menu.invoke(0)
            self.assertIn(key, app.pins)
            app.card_menu(event)
            self.assertEqual(app.menu.entrycget(0, "label"), "고정 해제")
            app.menu.invoke(0)
        self.assertNotIn(key, app.pins)
        with patch.object(app, "open_task") as open_task:
            for width in (380, 464):
                app.width = width
                for index in range(3):
                    app.render()
                    left, ptop, right, pbottom, pkey = app.pin_spots[index]
                    click = SimpleNamespace(x=app.px((left + right) / 2), y=app.px((ptop + pbottom) / 2))
                    app.card_click(click)
                    self.assertIn(pkey, app.pins)
                    left, ptop, right, pbottom, _ = next(s for s in app.pin_spots if s[4] == pkey)
                    app.card_click(SimpleNamespace(x=app.px((left + right) / 2), y=app.px((ptop + pbottom) / 2)))
                    self.assertNotIn(pkey, app.pins)
                    open_task.assert_not_called()
                # No text on a card's top row reaches into the pin.
                app.render()
                for left, ptop, right, pbottom, _ in app.pin_spots:
                    for item in app.listing.find_overlapping(*map(app.px, (left, ptop, right, pbottom))):
                        if app.listing.type(item) == "text":
                            x1, _, x2, _ = app.listing.bbox(item)
                            self.assertTrue(x2 <= app.px(left) + 2 or x1 >= app.px(right) - 2,
                                            (width, app.listing.itemcget(item, "text")))
            app.card_click(SimpleNamespace(x=app.px(60), y=app.px(ptop + 40)))
            open_task.assert_called_once()
        app.small = True
        app.render()
        self.assertFalse(app.listing.place_info())

    def test_menu_bar_lists_pinned_first(self):
        app = self.make()
        app.toggle_task_pin("c")
        app.pet = MagicMock()
        with patch.dict(self.globals, {"MENU": True}):
            app.announce(app.tasks)
        self.assertEqual([row["key"] for row in app.pet.tasks.call_args[0][1]], ["c", "b"])

    def test_export_marks_pinned(self):
        app = self.make()
        app.toggle_task_pin("b")
        with patch.dict(self.globals, {"APP_DATA": self.folder, "STATE_FILE": self.folder / "state.json"}):
            app.export()
        rows = json.loads((self.folder / "state.json").read_text())["tasks"]
        self.assertEqual({r["id"]: r["pinned"] for r in rows}, {"b": True, "c": False, "claude:a": False})
