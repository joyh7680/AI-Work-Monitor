from datetime import timedelta
import json
from pathlib import Path
import runpy
import sys
import tempfile
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from monitor import HiddenTasks, PinnedTasks, Settings, Task, TaskOrder


MAC = sys.platform == "darwin"
windows = unittest.skipUnless(sys.platform == "win32", "Windows native text field")
mac = unittest.skipUnless(MAC, "macOS text field")


@unittest.skipUnless(MAC or sys.platform == "win32", "Windows and macOS only")
class TodoTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        module = runpy.run_path(str(Path(__file__).with_name("dashboard.pyw")))
        folder = Path(self.folder.name)
        (folder / "settings.json").write_text(json.dumps({"pet": False, "notify": False}))
        # Never touch the real lists or the files of a dashboard that is running.
        context = patch.dict(module["Dashboard"].__init__.__globals__, {
            "HiddenTasks": lambda: HiddenTasks(folder / "hidden.json"),
            "PinnedTasks": lambda: PinnedTasks(folder / "pinned.json"),
            "TaskOrder": lambda: TaskOrder(folder / "order.json"),
            "Settings": lambda: Settings(folder / "settings.json"), "MENU": False, "APP_DATA": folder,
            "PID_FILE": folder / "pid", "SHOW_REQUEST": folder / "show", "STATE_FILE": folder / "state.json"})
        context.start()
        self.addCleanup(context.stop)
        with patch("threading.Thread.start"), patch.object(module["macwindow"], "set_accessory"), \
                patch.object(self.root, "after"):
            self.app = module["Dashboard"](self.root)
        self.panel = self.app.todos
        self.panel.folder = Path(self.folder.name)
        self.app.tasks = [Task("ai", state="done")]
        self.app.render()
        left, top, right, bottom, _ = [b for b in self.app.buttons if b[1] == 56][-1]
        self.app.button_click(SimpleNamespace(x=self.app.px((left+right)/2), y=self.app.px(75)))
        self.assertEqual(self.app.tab, module["TODO_TAB"])

    def test_todo_tab_follows_finished(self):
        app = self.app
        for width in (380, 464, 640):
            app.width = width
            app.render()
            tabs = [b for b in app.buttons if b[1] == 56]
            self.assertEqual(len(tabs), 5)
            for (left, _, right, _, _), expected in zip(tabs, (0, 1, 2, 3, -1)):
                event = SimpleNamespace(x=app.px((left+right)/2), y=app.px(78), x_root=0, y_root=0)
                app.button_click(event)
                self.assertEqual(app.tab, expected)
                with patch.object(app.menu, "tk_popup") as popup:
                    app.tab_menu(event)
                    self.assertEqual(popup.called, expected == 3)

    def test_input_check_reopen_and_edit(self):
        p = self.panel
        p.entry.replace_text("   ")
        p.add()
        self.assertEqual(p.items, [])
        p.entry.replace_text("다음 주 발표 준비")
        self.app.render()
        p.add()
        self.assertEqual(p.items, [{"text":"다음 주 발표 준비","done":False}])
        p.row_click(SimpleNamespace(x=self.app.px(38),y=self.app.px(25)))
        p.change_day(p.day)
        self.assertTrue(p.items[0]["done"])
        with patch("todos.TodoEditDialog") as dialog:
            dialog.return_value.result = "자료 수정"
            p.edit(0)
            dialog.assert_not_called()
            p.toggle(0)
            p.edit(0)
        self.assertEqual(p.items[0]["text"],"자료 수정")
        self.app.undo()
        self.assertEqual(p.items[0]["text"],"다음 주 발표 준비")
        self.assertEqual(len(self.app.finished),1)

    @windows
    def test_native_return_waits_for_composition(self):
        from win_entry import WM_CHAR
        p = self.panel
        entry = p.entry
        entry.replace_text("한글 입력 준비")
        entry.composing = True
        with patch("win_entry.key_state", return_value=0), \
                patch("win_entry.context", return_value=1), \
                patch("win_entry.commit", side_effect=lambda *args: entry.replace_text("한글 입력 준비 중")), \
                patch("win_entry.release") as release:
            entry.on_message(entry.hwnd, WM_CHAR, 13, 0, 1, 0)
            self.assertFalse(p.items)
            entry.dispatch()
            release.assert_called_once_with(entry.hwnd, 1)
        self.assertEqual(p.items, [{"text":"한글 입력 준비 중", "done":False}])
        self.assertFalse(entry.get())
        entry.unmapped(None)

    @windows
    def test_multiline_input_display_and_reload(self):
        from win_entry import WM_CHAR, send
        p = self.panel
        entry = p.entry
        entry.resize(SimpleNamespace(width=self.app.px(300), height=self.app.px(30)))
        entry.replace_text("첫 줄")
        with patch("win_entry.key_state", side_effect=lambda vk: -1 if vk == 0x10 else 0):
            send(entry.hwnd, WM_CHAR, 13, 0)
        self.assertFalse(entry.pending)
        self.assertEqual(entry.get(), "첫 줄\n")
        entry.replace_text("  첫 줄\r\n둘째 줄\r\n\r\n마지막 줄\r\n")
        viewport = p.viewport
        entry.dispatch()
        self.assertLess(p.viewport, viewport)
        entry.unmapped(None)
        with patch("win_entry.key_state", return_value=0):
            send(entry.hwnd, WM_CHAR, 13, 0)
        entry.dispatch()
        entry.unmapped(None)
        p.change_day(p.day)
        self.assertEqual(p.items, [{"text":"  첫 줄\n둘째 줄\n\n마지막 줄\n", "done":False}])
        self.assertEqual(p.viewport, viewport)
        top, bottom, _ = p.bounds[0]
        self.assertGreaterEqual(bottom-top, 5*entry.line_height)

    @windows
    def test_long_input_wraps_without_inserting_line_breaks(self):
        entry = self.panel.entry
        entry.resize(SimpleNamespace(width=self.app.px(250), height=self.app.px(30)))
        text = "긴 문장 " * 60 + "끝"
        entry.replace_text(text)
        entry.dispatch()
        entry.unmapped(None)
        self.assertEqual(entry.lines, 5)
        self.panel.add()
        self.assertEqual(self.panel.items[0]["text"], text)

    @windows
    def test_edit_keeps_multiline_and_long_text(self):
        from win_entry import WindowsEntry, WM_CHAR
        from todos import TodoEditDialog
        from tkinter import simpledialog

        def init_hidden(dialog, parent, title):
            tk.Toplevel.__init__(dialog, parent)
            dialog.withdraw()
            dialog.body(tk.Frame(dialog))

        original = "첫 줄\n" + "긴 한글 입력 확인 " * 12
        with patch.object(simpledialog.Dialog, "__init__", init_hidden):
            dialog = TodoEditDialog(self.app, original)
        entry = dialog.entry
        self.assertIsInstance(entry, WindowsEntry)
        self.assertEqual(entry.line_height, self.panel.entry.line_height)
        self.assertEqual(entry.get(), original)
        entry.replace_text("  ")
        self.assertFalse(dialog.validate())
        entry.replace_text(original + "끝")
        self.assertTrue(dialog.validate())
        dialog.apply()
        self.assertEqual(dialog.result, original + "끝")
        entry.on_message(entry.hwnd, WM_CHAR, 27, 0, 1, 0)
        self.assertEqual(entry.pending.pop(), dialog.cancel)
        dialog.destroy()

    def test_day_switch_scroll_and_deletion(self):
        p = self.panel
        p.entry.replace_text("아직 작성 중")
        self.app.select(0)
        self.app.select(-1)
        p.change_day(p.day+timedelta(days=1))
        self.assertFalse(p.entry.get())
        p.change_day(p.day-timedelta(days=1))
        self.assertEqual(p.entry.get(),"아직 작성 중")
        p.add()
        p.save(p.items+[{"text":"긴 문장 "*40,"done":False} for i in range(8)])
        self.app.scroll(10000)
        self.assertGreater(p.offset,0)
        self.app.scroll(-10000)
        with patch.object(p.menu,"tk_popup"):
            p.row_menu(SimpleNamespace(x=self.app.px(90),y=self.app.px(27),x_root=0,y_root=0))
            p.menu.invoke(1)
        self.assertEqual(len(p.items),8)
        self.app.undo()
        self.assertEqual(len(p.items),9)

    def test_midnight_moves_on_and_takes_the_draft_along(self):
        import todos
        p, day = self.panel, self.panel.day

        class Tomorrow(todos.date):
            @classmethod
            def today(cls):
                return day + timedelta(days=1)

        p.entry.replace_text("쓰던 글")
        with patch.object(todos, "date", Tomorrow):
            p.dialog = True  # Editing a task: wait until it is saved.
            self.app.render()
            self.assertEqual(p.day, day)
            p.dialog = False
            self.app.render()
            self.assertEqual((p.day, p.entry.get()), (day + timedelta(days=1), "쓰던 글"))
            p.add()
            p.change_day(day)
        self.assertEqual((p.items, p.entry.get()), ([], ""))

    def test_unreadable_list_is_reported_once(self):
        import todos
        p = self.panel
        path = p.folder / f"{p.day}.json"
        path.write_text("{broken")
        p.loaded, p.size = False, None
        # The dashboard keeps drawing every second while the message is open.
        with patch.object(todos.messagebox, "showerror", side_effect=lambda *a, **k: self.app.render()) as error:
            self.app.render()
            error.assert_called_once()
        self.assertFalse(p.save([]))
        self.assertEqual(path.read_text(), "{broken")

    def test_unfinished_tasks_are_offered_once(self):
        p, today = self.panel, self.panel.day
        old = today - timedelta(days=3)
        p.write(old, [{"text":"남은 일", "done":False}, {"text":"끝낸 일", "done":True}])
        p.load(today)
        p.draw()
        p.save([{"text":"오늘 일", "done":False}])
        p.carry()
        self.assertEqual([i["text"] for i in p.items], ["남은 일", "오늘 일"])
        self.assertIsNone(p.leftover)
        p.load(today)
        self.assertIsNone(p.leftover)
        self.assertEqual(len(p.read(old)), 2)  # The old day keeps its list.
        p.write(old, [{"text":"남은 일", "done":False}])
        p.load(today)
        p.carry()
        p.undo()
        self.assertEqual(len(p.items), 2)
        self.assertEqual(p.leftover[0], old)  # Undone, so offered again.
        p.carry(False)
        self.assertEqual((len(p.items), p.leftover), (2, None))

    def test_drag_reorders_and_click_still_works(self):
        p, px = self.panel, self.app.px
        p.save([{"text":t, "done":False} for t in "가나다"])
        at = lambda y: SimpleNamespace(x=px(90), y=px(y), x_root=0, y_root=0)
        p.row_press(at(20))
        p.row_drag(at(23))
        self.assertIsNone(p.drag)  # A slight tremble is still a click.
        with patch.object(p, "edit") as edit:
            p.row_release(at(23))
            edit.assert_called_once_with(0)
        p.row_press(at(20))
        p.row_drag(at(70))
        p.row_release(at(70))
        self.assertEqual([i["text"] for i in p.items], ["나", "가", "다"])
        p.row_press(at(140))
        p.row_drag(at(1))
        p.row_release(at(1))
        self.assertEqual([i["text"] for i in p.items], ["다", "나", "가"])
        self.app.undo()
        self.assertEqual([i["text"] for i in p.items], ["나", "가", "다"])

    def test_undo_while_dragging_loses_nothing(self):
        p, px = self.panel, self.app.px
        p.save([{"text":t, "done":False} for t in "가나다라"])
        p.save(p.items[:3])
        at = lambda y: SimpleNamespace(x=px(90), y=px(y), x_root=0, y_root=0)
        p.row_press(at(20))
        p.row_drag(at(70))
        self.app.undo()
        p.row_drag(at(80))
        p.row_release(at(80))
        self.assertEqual("".join(i["text"] for i in p.read(p.day)), "가나다라")

    def test_midnight_keeps_both_drafts(self):
        import todos
        p, day = self.panel, self.panel.day
        next_day = day + timedelta(days=1)
        for broken in (False, True):
            p.load(day)
            p.today, p.drafts = day, {next_day: "" if broken else "내일 것"}
            p.entry.replace_text("쓰던 글")
            if broken:
                (p.folder / f"{next_day}.json").write_text("{")
            with patch.object(todos, "date", SimpleNamespace(today=lambda: next_day)), \
                    patch.object(todos.messagebox, "showerror"):
                self.app.render()
            self.assertEqual(p.entry.get(), "쓰던 글" if broken else "내일 것\n쓰던 글")

    def test_carry_is_not_offered_twice_when_the_old_day_cannot_be_written(self):
        p, today = self.panel, self.panel.day
        old = today - timedelta(days=1)
        p.write(old, [{"text":"남은 일", "done":False}])
        p.load(today)
        write = p.write
        def refuse(day, items):
            if day == old:
                raise OSError
            write(day, items)
        with patch.object(p, "write", refuse):
            p.carry()
        self.assertEqual((len(p.items), p.leftover), (1, None))

    def show(self):
        """Map the window unseen, as only a mapped text field lays out its lines."""
        self.root.attributes("-alpha", 0)
        self.root.deiconify()
        self.root.update()

    @mac
    def test_mac_return_adds_and_shift_return_breaks_the_line(self):
        p = self.panel
        self.show()
        p.entry.replace_text("첫 줄")
        p.entry.newline()
        self.assertEqual(p.entry.get(), "첫 줄\n")
        viewport = p.viewport
        p.entry.replace_text("  첫 줄\r\n둘째 줄\r\n\r\n마지막 줄\r\n")
        self.root.update()
        p.entry.dispatch()
        self.assertEqual(p.entry.lines, 5)
        self.assertLess(p.viewport, viewport)
        self.assertEqual(p.entry.on_return(None), "break")
        p.entry.dispatch()
        self.assertEqual(p.items, [{"text":"  첫 줄\n둘째 줄\n\n마지막 줄\n", "done":False}])
        self.assertEqual(p.viewport, viewport)
        p.entry.unmapped(None)

    @mac
    def test_mac_long_input_wraps_to_five_lines(self):
        entry = self.panel.entry
        self.show()
        text = "긴 문장 " * 60 + "끝"
        entry.replace_text(text)
        self.root.update()
        entry.dispatch()
        entry.unmapped(None)
        self.assertEqual(entry.lines, 5)
        self.panel.add()
        self.assertEqual(self.panel.items[0]["text"], text)

    @mac
    def test_mac_return_during_composition_adds_once(self):
        import mac_entry
        p, entry = self.panel, self.panel.entry
        entry.replace_text("한글 입")
        entry.text.insert("insert", "력", mac_entry.MARKED)
        self.assertTrue(entry.composing)
        with patch.object(entry, "focus_get", return_value=entry.text), patch.object(mac_entry, "end_composition") as end:
            mac_entry.returns.append(True)  # Shift+Return
            entry.dispatch()
            self.assertEqual(p.items, [])
            mac_entry.returns.append(False)
            entry.dispatch()
            entry.dispatch()
            end.assert_called_once()
            entry.text.insert("insert", "글", mac_entry.MARKED)
            with patch.object(mac_entry, "command_down", return_value=True):
                entry.dispatch()
            self.assertEqual((entry.composing, entry.get()), (False, "글"))
            entry.replace_text("")
        entry.unmapped(None)
        self.assertEqual([i["text"] for i in p.items], ["한글 입력\n"])
        self.assertFalse(entry.get())

    @mac
    def test_mac_undo_belongs_to_the_text_until_it_is_empty(self):
        p, entry = self.panel, self.panel.entry
        entry.replace_text("첫 일")
        p.add()
        entry.text.insert("insert", "작성 중")
        entry.undo(None)
        self.root.update()
        self.assertEqual((entry.get(), len(p.items)), ("", 1))
        # With a Korean input source on, Tk names the key "??" and only the character tells.
        entry.on_command(SimpleNamespace(keysym="??", char="z"))
        self.assertEqual(p.items, [])
        with patch.object(self.app, "toggle_pin") as pin:
            self.assertIsNone(entry.on_command(SimpleNamespace(keysym="??", char="p")))
            self.app.korean_shortcut(SimpleNamespace(keysym="??", char="p"))
            self.app.korean_shortcut(SimpleNamespace(keysym="p", char="p"))
            pin.assert_called_once()

    @mac
    def test_mac_edit_dialog_keeps_text(self):
        from todos import TodoEditDialog
        original = "첫 줄\n" + "긴 한글 입력 확인 " * 12

        def act(dialog, window):
            self.assertEqual(dialog.entry.get(), original)
            dialog.entry.replace_text("  ")
            self.assertFalse(dialog.validate())
            dialog.entry.replace_text(original + "끝")
            dialog.ok()

        self.show()
        with patch.object(TodoEditDialog, "wait_window", act), patch.object(TodoEditDialog, "grab_set"):
            self.assertEqual(TodoEditDialog(self.app, original).result, original + "끝")
