import json
import runpy
import tempfile
import time
import tkinter as tk
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from monitor import HiddenTasks, PinnedTasks, Settings, Task, TaskOrder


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
                "PinnedTasks": lambda: PinnedTasks(folder / "pinned.json"), "MENU": False,
                "TaskOrder": lambda: TaskOrder(folder / "order.json"),
                "APP_DATA": folder, "PID_FILE": folder / "pid", "SHOW_REQUEST": folder / "show",
                "STATE_FILE": folder / "state.json"}):
            app = cls(root)
        app.loading = False
        return app

    def test_card_body_opens_task_and_keeps_it_visible(self):
        with tempfile.TemporaryDirectory() as folder:
            app = self.make_app(Path(folder) / "hidden.json")
            task = Task("first", state="done", last=time.time())
            app.tasks = [task]
            app.render()
            top, _, _ = app.cards[0]
            with patch.object(app, "open_task") as opened:
                app.card_click(SimpleNamespace(x=0, y=0))
                opened.assert_not_called()
                app.card_click(SimpleNamespace(x=app.px(50), y=app.px(top + 50)))
                opened.assert_called_once_with(task.key)
            self.assertEqual(app.visible(), [task])
            self.assertFalse(app.hidden.entries)

    def test_delete_button_hides_only_selected_turn(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "hidden.json"
            app = self.make_app(path)
            now = time.time()
            first = Task("first", state="done", turn="one", last=now)
            second = Task("second", state="done", last=now)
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
                self.assertFalse(app.delete_spots)  # 열기 and 삭제 appear only on the hovered row.
                app.set_hover(first.key)
                left, top, right, bottom = app.delete_spots[0]
                x, y = app.px((left + right) / 2), app.px((top + bottom) / 2)
                for stamp in (1000, 1100):
                    app.listing.event_generate("<Button-1>", x=x, y=y, time=stamp)
                    app.listing.event_generate("<ButtonRelease-1>", x=x, y=y, time=stamp+10)
                opened.assert_not_called()
            self.assertEqual(app.finished, [second])
            self.assertFalse(app.flash)
            app.hidden = HiddenTasks(path)
            self.assertEqual(app.visible(), [second])
            app.undo()
            self.assertEqual(app.visible(), [first, second])

            first.state, first.last = "active", time.time()
            app.select(1)
            with patch.object(app, "open_task") as opened:
                app.set_hover(first.key)
                left, top, right, bottom = app.delete_spots[0]
                app.card_click(SimpleNamespace(x=app.px((left + right) / 2), y=app.px((top + bottom) / 2)))
                opened.assert_not_called()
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
                self.assertNotIn(app.undo, [button[4] for button in app.buttons])
                top, bottom, _ = app.cards[0]
                app.card_menu(SimpleNamespace(x=app.px(50), y=app.px((top+bottom)/2), x_root=0, y_root=0))
                self.assertEqual([app.menu.entrycget(i, "label") for i in range(app.menu.index("end")+1)
                                  if app.menu.type(i) != "separator"], ["작업 열기", "위에 고정", "목록에서 삭제"])
                app.hidden = HiddenTasks(path)
                app.undo()
                self.assertEqual(app.hidden.entries, {previous.fingerprint})
                app.select(3)
                app.toggle_size()
                left, top, right, bottom = app.finished_bounds  # The 종료 count on the one-line bar.
                event = SimpleNamespace(x=app.px((left+right)/2), y=app.px((top+bottom)/2), x_root=0, y_root=0)
                app.tab_menu(event)
                app.menu.invoke(0)
                app.tab_menu(event)
                self.assertEqual(app.menu.entrycget(0, "state"), "disabled")
                self.assertEqual(app.menu.index("end"), 0)
                app.undo()
                self.assertEqual(len(app.finished), 44)
                app.undo()
                self.assertFalse(app.hidden.entries)


class HeaderTestCase(unittest.TestCase):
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


class HideWindowTest(HeaderTestCase):
    def test_header_buttons_do_not_overlap(self):
        app = self.make()
        for width in (380, 464, 900):
            for small in (False, True):
                app.width, app.small = width, small
                app.render()
                header = sorted(app.tips)
                self.assertEqual([name for *_, name in header],
                                 ["숨기기", "창 고정 켜짐", "펼치기"] if small else ["설정", "편집", "숨기기", "창 고정 켜짐", "작게 보기"])
                self.assertGreaterEqual(header[0][0], 200 if small else 144)  # Room for the counts or the status.
                for left, top, right, bottom, _ in header:
                    self.assertEqual((right-left, bottom-top), (28, 28))
                    self.assertEqual((top+bottom)/2, 26 if small else 32)
                for left, right in zip(header, header[1:]):
                    self.assertEqual(right[0] - left[2], 4)
                self.assertLessEqual(header[-1][2], width - 10)
        app.small = False
        app.render()
        actions = {b[:4]: b[4] for b in app.buttons}
        self.assertEqual([actions[t[:4]] for t in sorted(app.tips)],
                         ["settings", app.toggle_edit, app.hide_window, app.toggle_pin, app.toggle_size])

    def test_window_icon_state_and_click(self):
        app = self.make()
        app.render()
        left, top, right, bottom, _ = app.tips[3]
        event = SimpleNamespace(x=app.px(left+14), y=app.px(top+14))
        for pinned, name, color in ((True, "창 고정 켜짐", "TEAL"), (False, "창 고정", "ICON")):
            self.assertEqual(app.tips[3][-1], name)
            items = app.canvas.find_overlapping(*map(app.px, (left, top, right, bottom)))
            if tk.TkVersion >= 9 and not self.globals["MAC"]:
                icon = app.icon_images["window", self.globals[color], app.px(16)]
                self.assertEqual((icon.width(), icon.height()), (app.px(16), app.px(16)))
                self.assertEqual([app.canvas.itemcget(i, "image") for i in items], [str(icon)])
            else:
                self.assertEqual([app.canvas.type(i) for i in items], ["line", "line"])
                for item in items:
                    self.assertEqual(app.canvas.itemcget(item, "fill"), self.globals[color])
                    self.assertAlmostEqual(float(app.canvas.itemcget(item, "width")), 1.5 * app.scale)
            with patch.object(self.globals["macwindow"], "float_over_full_screen"):
                app.button_click(event)
            app.root.attributes.assert_called_with("-topmost", not pinned)

    def test_icon_buttons_show_their_names(self):
        app = self.make()
        for small in (False, True):
            app.small = small
            app.render()
            for left, top, right, bottom, name in list(app.tips):
                app.button_hover(SimpleNamespace(x=app.px((left+right)/2), y=app.px((top+bottom)/2)))
                self.assertEqual(app.tip, name)
                labels = [i for i in app.canvas.find_all() if app.canvas.type(i) == "text"
                          and app.canvas.itemcget(i, "text") == name]
                self.assertEqual(len(labels), 1)
                x1, y1, x2, y2 = app.canvas.bbox(labels[0])
                self.assertTrue(0 <= x1 and x2 <= app.px(app.width))
                if not small:
                    self.assertGreater(y1, app.px(bottom))  # Under the button, inside the window.
            app.button_hover(SimpleNamespace(x=0, y=app.px(200)))
            self.assertIsNone(app.tip)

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


class BannerAndPlaceTest(HeaderTestCase):
    def banner_buttons(self, app):
        return [b for b in app.buttons if 97 <= b[1] < 97 + self.globals["BANNER"]]

    def test_banner_suggests_the_hook_then_a_new_version(self):
        app = self.make()
        app.root.geometry.return_value = "464x630+10+20"
        app.render()
        self.assertFalse(self.banner_buttons(app))
        app.hook_tip = True
        app.updates.put("v9.0.0")
        app.tick()
        self.assertEqual(app.banner()[1], "연결")
        self.banner_buttons(app)[1][4]()  # The x keeps it away for good.
        self.assertFalse(app.settings["hook_tip"])
        self.assertEqual(app.banner()[1], "업데이트")
        with patch.object(self.globals["messagebox"], "askokcancel", return_value=True), \
                patch.object(self.globals["updates"], "install_command", return_value="명령"):
            self.banner_buttons(app)[0][4]()
        app.root.clipboard_append.assert_called_with("명령")
        with patch.object(self.globals["webbrowser"], "open") as browser:  # Run from a source folder.
            self.banner_buttons(app)[0][4]()
            browser.assert_called_once()
        app.editing = True
        self.assertIsNone(app.banner())
        app.editing = False
        self.banner_buttons(app)[1][4]()
        app.updates.put("v9.0.0")  # Found again the next day.
        app.tick()
        self.assertFalse(self.banner_buttons(app))

    def test_short_turns_claude_starts_itself_do_not_notify(self):
        app = self.make({"pet": False, "notify": True})
        app.seen = {}
        now = time.time()
        for resumed, seconds, ago, expected in ((False, 5, 0, 1), (True, 5, 60, 0), (True, 90, 60, 1), (True, 5, 1800, 1)):
            app.finished_at = {"claude:a": now - ago}
            app.seen = {"claude:a": "active"}
            with patch.dict(self.globals, notify=MagicMock()):
                app.announce([Task("claude:a", state="done", start=now-seconds, last=now, resumed=resumed)])
                self.assertEqual(self.globals["notify"].call_count, expected)

    def test_update_check_retries_without_a_connection(self):
        self.make()
        found, stop, clock = MagicMock(), MagicMock(), [1000.0]
        stop.is_set.side_effect = lambda: clock[0] > 1000 + 700
        stop.wait.side_effect = lambda s: clock.__setitem__(0, clock[0] + s)
        with patch.object(self.globals["updates"], "check", side_effect=[None, "v9", AssertionError]) as check, \
                patch.object(self.globals["time"], "time", side_effect=lambda: clock[0]):
            self.dashboard["watch_updates"](found, stop, lambda: True)
        self.assertEqual(check.call_count, 2)
        found.put.assert_called_once_with("v9")

    def test_place_is_kept_and_checked(self):
        app = self.make()
        app.root.geometry.return_value = "500x640+-900+80"
        app.remember_place()
        self.assertEqual(app.settings["window"], "")  # Still moving, perhaps.
        app.remember_place()
        self.assertEqual(app.settings["window"], "500x640+-900+80")
        app.small, app.normal_size = True, "500x640"
        app.root.geometry.return_value = "500x52+10+20"
        app.remember_place()
        app.remember_place()
        self.assertEqual(app.settings["window"], "500x640+10+20")
        with patch.object(self.globals["desktop"], "on_screen", return_value=True):
            self.assertEqual(app.saved_place(), "500x640+10+20")
        with patch.object(self.globals["desktop"], "on_screen", return_value=False):
            self.assertIsNone(app.saved_place())


class TaskListTestCase(unittest.TestCase):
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
                "TaskOrder": lambda: TaskOrder(folder / "order.json"),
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


class BulkDeleteTest(TaskListTestCase):
    def setUp(self):
        self.app = app = self.make()
        self.now = datetime(2026, 1, 1, 0, 1).timestamp()
        clock = patch("time.time", return_value=self.now)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.today = Task("today", state="done", last=self.now)
        self.yesterday = Task("yesterday", state="done", last=self.now-61)
        self.stopped = Task("stopped", state="stopped", last=self.now-120)
        self.active = Task("active", state="active", start=self.now-100, last=self.now-70)
        self.pinned = Task("pinned", state="done", last=self.now-180)
        app.pins.toggle(self.pinned.key)
        app.tasks = [self.yesterday, self.today, self.stopped, self.active, self.pinned]
        app.height = 800
        app.render()

    def click(self, label):
        app = self.app
        spot = next((t for t in app.tips if t[4] == label), None)  # Icon buttons go by their names.
        if spot:
            x, y = app.px((spot[0] + spot[2]) / 2), app.px((spot[1] + spot[3]) / 2)
        else:
            item = next(i for i in app.canvas.find_all() if app.canvas.type(i) == "text"
                        and app.canvas.itemcget(i, "text") == label)
            x, y = app.canvas.coords(item)
        app.button_click(SimpleNamespace(x=x, y=y))

    def click_card(self, task):
        app = self.app
        top, bottom, _ = next(row for row in app.cards if row[2] == task.key)
        app.card_click(SimpleNamespace(x=app.px(37), y=app.px((top+bottom)/2)))

    def test_yesterday_across_new_year_and_undo(self):
        app = self.app
        labels = [app.listing.itemcget(i, "text") for i in app.listing.find_all() if app.listing.type(i) == "text"]
        self.assertTrue({"고정  1", "오늘  1", "어제  3"} <= set(labels))
        self.assertEqual([key for _, _, key in app.cards], ["pinned", "today", "active", "yesterday", "stopped"])
        self.click("편집")
        self.click("선택 삭제")
        self.assertTrue(app.editing)
        self.assertFalse(app.hidden.entries)
        self.click("어제 항목 2개 선택")
        expected = {self.yesterday.fingerprint, self.stopped.fingerprint}
        self.assertEqual(set(app.selected), expected)
        self.click("선택 삭제")
        self.assertFalse(app.editing)
        self.assertEqual(app.hidden.entries, expected)
        self.assertEqual(app.notice, "2개 항목을 삭제했습니다.")
        self.assertEqual(len(app.hidden.history), 1)
        app.undo()
        self.assertFalse(app.hidden.entries)
        self.assertFalse(app.notice)

    def test_manual_selection_and_exclusions(self):
        app = self.app
        self.click("편집")
        self.assertFalse(app.delete_spots)
        with patch.object(app, "open_task") as opened, patch.object(app.menu, "tk_popup") as popup:
            self.click("전체 선택")
            self.assertEqual(set(app.selected), {t.fingerprint for t in (self.today, self.yesterday, self.stopped)})
            self.click("전체 선택")
            self.assertFalse(app.selected)
            self.click("어제 항목 2개 선택")
            self.click_card(self.yesterday)
            self.click_card(self.pinned)
            self.click_card(self.active)
            app.card_menu(SimpleNamespace(x=app.px(37), y=app.px(50)))
            popup.assert_not_called()
            opened.assert_not_called()
            self.assertIn(self.pinned.key, app.pins)
            self.click("선택 삭제")
        self.assertEqual(app.visible(), [self.yesterday, self.today])
        app.undo()
        self.assertEqual(app.visible(), app.tasks)

    def test_finished_menu_skips_pinned_and_notice_expires(self):
        app = self.app
        left, _, right, _ = app.finished_bounds
        event = SimpleNamespace(x=app.px((left+right)/2), y=app.px(78), x_root=0, y_root=0)
        with patch.object(app.menu, "tk_popup"), patch.object(app.root, "after") as timer:
            app.tab_menu(event)
            self.assertIn("3건", app.menu.entrycget(0, "label"))
            app.menu.invoke(0)
            self.assertEqual(app.visible(), [self.active, self.pinned])
            self.assertEqual(app.notice, "3개 항목을 삭제했습니다.")
            timer.assert_called_once_with(2000, app.clear_notice)
            timer.call_args.args[1]()
            self.assertFalse(app.notice)

    def test_refresh_and_new_turn_do_not_expand_selection(self):
        app = self.app
        self.click("편집")
        self.click("어제 항목 2개 선택")
        app.tasks.append(Task("late", state="done", last=self.now-90))
        self.yesterday.turn = "new"
        app.render()
        self.assertEqual(set(app.selected), {self.stopped.fingerprint})
        self.stopped.state = "active"
        app.delete_selected()
        self.assertFalse(app.selected)
        self.assertFalse(app.hidden.entries)
        self.click("어제 항목 2개 선택")
        self.assertEqual(len(app.selected), 2)
        self.clock.return_value = self.now + 86400
        app.render()
        self.assertFalse(app.selected)

    def test_tab_scope_and_exit(self):
        app = self.app
        self.click("편집")
        self.click_card(self.pinned)
        app.select(1)
        self.assertFalse(app.selected)
        self.click("전체 선택")
        self.assertFalse(app.selected)
        self.click_card(self.active)
        self.click("완료")
        self.assertFalse(app.selected)
        self.assertFalse(app.editing)
        self.assertEqual(app.visible(), app.tasks)
        app.select(3)
        self.click("편집")
        self.click("전체 선택")
        app.toggle_size()
        self.assertFalse(app.editing)
        self.assertFalse(app.selected)

    def test_offscreen_selection_and_save_failure(self):
        app = self.app
        app.width, app.height = 380, 310
        app.render()
        self.click("편집")
        self.assertLess(len(app.cards), len(app.tasks))
        self.click("어제 항목 2개 선택")
        app.scroll(1000)
        with patch.object(app.hidden, "save", side_effect=OSError), patch("tkinter.messagebox.showerror") as error:
            self.click("선택 삭제")
            error.assert_called_once()
        self.assertTrue(app.editing)
        self.assertEqual(len(app.selected), 2)
        self.assertFalse(app.notice)
        self.click("선택 삭제")
        self.assertEqual(app.visible(), [self.today, self.active, self.pinned])


class PinTaskTest(TaskListTestCase):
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
        event = SimpleNamespace(x=app.px(200), y=app.px(top + 30), x_root=0, y_root=0)
        with patch.object(app.menu, "tk_popup"):
            app.card_menu(event)
            self.assertEqual(app.menu.entrycget(1, "label"), "위에 고정")
            app.menu.invoke(1)
            self.assertIn(key, app.pins)
            app.card_menu(event)
            self.assertEqual(app.menu.entrycget(1, "label"), "고정 해제")
            app.menu.invoke(1)
            self.assertNotIn(key, app.pins)
            with patch.object(app, "open_task") as open_task:
                app.card_menu(event)
                app.menu.invoke(0)
                open_task.assert_called_once_with(key)

        def spot(key):
            return next(s for s in app.pin_spots if s[4] == key)

        with patch.object(app, "open_task") as open_task:
            for width in (380, 464):
                app.width = width
                for key in [k for _, _, k in sorted(app.cards)]:
                    app.set_hover(key)  # The pointer is on the row before it reaches the pin.
                    left, ptop, right, pbottom, _ = spot(key)
                    app.card_click(SimpleNamespace(x=app.px((left + right) / 2), y=app.px((ptop + pbottom) / 2)))
                    self.assertIn(key, app.pins)
                    app.set_hover(key)
                    left, ptop, right, pbottom, _ = spot(key)
                    app.card_click(SimpleNamespace(x=app.px((left + right) / 2), y=app.px((ptop + pbottom) / 2)))
                    self.assertNotIn(key, app.pins)
                    open_task.assert_not_called()
                # No text on a row reaches into the pin, resting or hovered.
                for hover in [None] + [k for _, _, k in app.cards]:
                    app.hover = hover
                    app.render()
                    for left, ptop, right, pbottom, _ in app.pin_spots:
                        for item in app.listing.find_overlapping(*map(app.px, (left, ptop, right, pbottom))):
                            if app.listing.type(item) == "text":
                                x1, _, x2, _ = app.listing.bbox(item)
                                self.assertTrue(x2 <= app.px(left) + 2 or x1 >= app.px(right) - 2,
                                                (width, app.listing.itemcget(item, "text")))
            app.card_click(SimpleNamespace(x=app.px(60), y=app.px(ptop + 20)))
            open_task.assert_called_once()
        app.small = True
        app.render()
        self.assertFalse(app.listing.place_info())

    def test_hovered_row_offers_open_and_delete(self):
        app = self.make()
        app.width = 380
        app.render()
        self.assertFalse(app.open_spots or app.delete_spots)
        top, bottom, key = sorted(app.cards)[0]
        app.card_hover(SimpleNamespace(x=app.px(100), y=app.px(top + 30)))
        self.assertEqual(app.hover, key)
        texts = {app.listing.itemcget(i, "text") for i in app.listing.find_all() if app.listing.type(i) == "text"}
        self.assertTrue({"열기", "삭제"} <= texts)
        (open_spot,), (delete_spot,) = app.open_spots, app.delete_spots
        for left, ptop, right, pbottom in (open_spot, delete_spot):
            self.assertTrue(top <= ptop and pbottom <= bottom and right <= app.width - 16)
        self.assertLess(open_spot[2], delete_spot[0])
        pin = next(s for s in app.pin_spots if s[4] == key)
        self.assertLessEqual(pin[2], open_spot[0] + 2)  # The pin stays beside the buttons.
        middle = lambda s: SimpleNamespace(x=app.px((s[0]+s[2])/2), y=app.px((s[1]+s[3])/2))
        with patch.object(app, "open_task") as open_task:
            app.card_click(middle(open_spot))
            open_task.assert_called_once_with(key)
            app.card_click(middle(delete_spot))
            open_task.assert_called_once()
        self.assertNotIn(key, [t.key for t in app.visible()])
        app.card_hover(SimpleNamespace(x=app.px(100), y=app.px(2000)))
        self.assertIsNone(app.hover)
        self.assertFalse(app.delete_spots)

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


class ReorderTest(TaskListTestCase):
    def setUp(self):
        self.app = app = self.make()
        now = time.time()
        app.tasks = [Task(key, title=key, state="done", last=now - i) for i, key in enumerate("abcd")]
        app.root.attributes("-alpha", 0)
        app.root.deiconify()
        app.root.update()

    def keys(self):
        self.app.render()
        return [key for _, _, key in sorted(self.app.cards)]

    def drag(self, key, target):
        """Press a card's handle, move it onto another card's middle and let go."""
        app = self.app
        app.render()
        left, top, right, bottom, _, _ = next(s for s in app.handle_spots if s[4] == key)
        x, y = app.px((left + right) / 2), app.px((top + bottom) / 2)
        goal = next((t + b) / 2 for t, b, k in app.cards if k == target) - 10
        end = y + app.px(goal - (top + bottom) / 2)
        app.listing.event_generate("<Button-1>", x=x, y=y)
        for step in (1, 2, 3):
            app.listing.event_generate("<B1-Motion>", x=x, y=y + (end - y) * step // 3)
        app.listing.event_generate("<ButtonRelease-1>", x=x, y=end)

    def test_drag_reorders_within_section_and_keeps_it(self):
        app = self.app
        self.assertEqual(self.keys(), list("abcd"))
        app.toggle_edit()
        self.drag("a", "c")
        self.assertIsNone(app.drag)
        self.assertEqual(self.keys(), list("bcad"))
        self.assertFalse(app.selected)  # Dragging by the handle does not select the card.
        self.assertEqual(TaskOrder(self.folder / "order.json").ranks, {"b": 0, "c": 1, "a": 2, "d": 3})
        app.toggle_edit()
        self.assertEqual(self.keys(), list("bcad"))  # The order holds outside edit mode too.
        # A task without a rank comes first in the usual order, ahead of ranked ones.
        app.tasks.append(Task("e", title="e", state="done", last=time.time() - 10))
        self.assertEqual(self.keys(), list("ebcad"))
        # The card body still selects in edit mode, and a drop in place saves nothing.
        app.toggle_edit()
        top, bottom, _ = sorted(app.cards)[1]
        app.card_click(SimpleNamespace(x=app.px(100), y=app.px(top + 20)))
        self.assertEqual(len(app.selected), 1)
        with patch.object(app.order, "arrange") as arrange:
            self.drag("b", "b")
            arrange.assert_not_called()

    def test_drag_stays_in_section_and_reorders_pins(self):
        app = self.app
        for key in "cd":
            app.toggle_task_pin(key)
        self.assertEqual(self.keys(), list("cdab"))
        app.toggle_edit()
        self.drag("c", "b")  # Past the end of the pinned section: it stops at the last pin.
        self.assertEqual(self.keys(), list("dcab"))
        pins = PinnedTasks(self.folder / "pinned.json")
        self.assertLess(pins.order("d"), pins.order("c"))
        self.assertFalse((self.folder / "order.json").exists())
        self.drag("b", "c")
        self.assertEqual(self.keys(), list("dcba"))
        app.toggle_edit()
        app.pet = MagicMock()
        app.tasks = [Task(k, title=k, state="active", last=time.time()) for k in "abcd"]
        with patch.dict(self.globals, {"MENU": True}):
            app.announce(app.tasks)
        self.assertEqual([row["key"] for row in app.pet.tasks.call_args[0][1]], list("dcba"))
