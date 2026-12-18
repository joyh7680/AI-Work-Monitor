from datetime import timedelta
from pathlib import Path
import runpy
import sys
import tempfile
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from monitor import Task


@unittest.skipUnless(sys.platform == "win32", "Windows-only preview")
class TodoTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        module = runpy.run_path(str(Path(__file__).with_name("dashboard.pyw")))
        with patch("threading.Thread.start"):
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
        with patch("win_todos.TodoEditDialog") as dialog:
            dialog.return_value.result = "자료 수정"
            p.edit(0)
            dialog.assert_not_called()
            p.toggle(0)
            p.edit(0)
        self.assertEqual(p.items[0]["text"],"자료 수정")
        self.app.undo()
        self.assertEqual(p.items[0]["text"],"다음 주 발표 준비")
        self.assertEqual(len(self.app.finished),1)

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

    def test_edit_uses_single_line_entry_and_keeps_long_text(self):
        from win_entry import WindowsEntry, WM_CHAR
        from win_todos import TodoEditDialog
        from tkinter import simpledialog

        def init_hidden(dialog, parent, title):
            tk.Toplevel.__init__(dialog, parent)
            dialog.withdraw()
            dialog.body(tk.Frame(dialog))

        original = "긴 한글 입력 확인 " * 12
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
