import io
from pathlib import Path
import plistlib
import runpy
import sys
import unittest
from unittest.mock import ANY, Mock, patch
import zipfile

import build_macos
from monitor import Task, project_name


ROOT = Path(__file__).resolve().parent


class MacTest(unittest.TestCase):
    def test_bundle(self):
        output = io.BytesIO()
        build_macos.build(output)
        with zipfile.ZipFile(output) as archive:
            self.assertIsNone(archive.testzip())
            base = build_macos.APP
            info = plistlib.loads(archive.read(f"{base}/Info.plist"))
            launcher = f"{base}/MacOS/{info['CFBundleExecutable']}"
            self.assertEqual(archive.getinfo(launcher).create_system, 3)
            self.assertEqual(archive.getinfo(launcher).external_attr >> 16, 0o100755)
            self.assertTrue(archive.read(launcher).startswith(b"#!/bin/sh\n"))
            self.assertNotIn(b"\r", archive.read(launcher))
            icon = archive.read(f"{base}/Resources/{info['CFBundleIconFile']}")
            self.assertEqual(icon[:4], b"icns")
            self.assertEqual(int.from_bytes(icon[4:8], "big"), len(icon))
            self.assertIn("⌘Z", archive.read("사용 안내.txt").decode())
            pets = [n for n in archive.namelist() if n.startswith(f"{base}/Resources/pets/")]
            self.assertEqual(len(archive.namelist()), 5 + len(build_macos.SOURCES) + len(pets))
            self.assertEqual(archive.read(f"{base}/Resources/LICENSE").decode(),
                             (ROOT / "LICENSE").read_text(encoding="utf8"))
            self.assertEqual(info["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["aiworkmonitor"])
            for name in build_macos.SOURCES:
                source = archive.read(f"{base}/Resources/{name}")
                self.assertEqual(source.decode(), (ROOT / name).read_text(encoding="utf8"))
                if name.endswith((".py", ".pyw")):
                    compile(source, name, "exec")

    def test_bundle_has_every_local_module(self):
        """Every repo module the Mac app imports must be copied into the bundle."""
        import ast
        pending, seen = ["dashboard.pyw"], set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            for node in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf8"))):
                modules = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
                for module in modules:
                    if (ROOT / f"{module}.py").exists() and not module.startswith("win_"):
                        pending.append(f"{module}.py")
        self.assertLessEqual(seen, set(build_macos.SOURCES))

    def test_float_over_full_screen_order(self):
        import macwindow
        calls = []
        root = Mock()
        root.withdraw.side_effect = lambda: calls.append("withdraw")
        root.deiconify.side_effect = lambda: calls.append("deiconify")
        root.after.side_effect = lambda ms, fn: fn()
        root.title.return_value = "AI 작업 현황"
        with patch.object(sys, "platform", "darwin"), \
                patch.object(macwindow, "set_accessory", side_effect=lambda on: calls.append(("policy", on))), \
                patch.object(macwindow, "float_window", side_effect=lambda t, on: calls.append(("float", t, on))):
            macwindow.float_over_full_screen(root, True)
        # The Dock policy changes while the window is hidden, the Space behaviour after it shows.
        self.assertEqual(calls, ["withdraw", ("policy", True), "deiconify", ("float", "AI 작업 현황", True)])
        with patch.object(sys, "platform", "win32"):
            self.assertIsNone(macwindow.float_over_full_screen(Mock(), True))

    def test_mac_paths_and_open(self):
        with patch.object(sys, "platform", "darwin"):
            monitor = runpy.run_path(str(ROOT / "monitor.py"))
            dashboard = runpy.run_path(str(ROOT / "dashboard.pyw"))
        self.assertEqual(monitor["PREFERENCES"], Path.home() / "Library/Application Support/AIWorkMonitor/hidden.json")
        self.assertEqual(project_name("/Users/me/work/영업 자료/"), "영업 자료")
        view = Mock(editing=False)
        key = "00000000-0000-0000-0000-000000000001"
        view.pin_at.return_value = None
        view.task_at.return_value = Task(key)
        view.delete_at.return_value = False
        view.open_task.side_effect = lambda k: dashboard["Dashboard"].open_task(view, k)
        with patch("subprocess.run") as launch:
            dashboard["Dashboard"].card_click(view, None)
            launch.assert_called_once_with(["/usr/bin/open", "codex://threads/" + key], check=True, timeout=5)
            view.change_hidden.assert_not_called()
            view.task_at.return_value = Task("wrong-id")
            dashboard["Dashboard"].card_click(view, None)
            self.assertEqual(launch.call_count, 1)

    def test_mac_bindings(self):
        with patch.object(sys, "platform", "darwin"):
            dashboard = runpy.run_path(str(ROOT / "dashboard.pyw"))
        root = Mock()
        root.winfo_screenheight.return_value = 900
        root.winfo_screenwidth.return_value = 1440
        cls = dashboard["Dashboard"]
        settings = Mock()
        settings.__getitem__ = Mock(return_value=False)
        with patch.dict(sys.modules, {"todos": Mock()}), \
                patch.dict(cls.__init__.__globals__, {"tk": Mock(TkVersion=8.6), "macwindow": Mock(), "HiddenTasks": Mock(),
                                                   "Settings": Mock(return_value=settings),
                                                   "PID_FILE": Mock(), "SHOW_REQUEST": Mock()}), \
                patch("threading.Thread.start"), patch.object(cls, "tick"):
            app = cls(root)
            root.bind.assert_any_call("<Command-z>", ANY)
            app.canvas.bind.assert_any_call("<Control-Button-1>", app.tab_menu)
            app.listing.bind.assert_any_call("<Button-2>", app.card_menu)
            app.listing.bind.assert_any_call("<Button-3>", app.card_menu)
            self.assertEqual(app.scale, 1)
