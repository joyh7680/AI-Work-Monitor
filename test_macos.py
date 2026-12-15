import io
from pathlib import Path
import plistlib
import runpy
import sys
import unittest
from unittest.mock import ANY, Mock, patch
import zipfile

import build_macos
from monitor import project_name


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
            self.assertEqual(len(archive.namelist()), 7)
            self.assertEqual(archive.read(f"{base}/Resources/LICENSE").decode(),
                             (ROOT / "LICENSE").read_text(encoding="utf8"))
            for name in ("dashboard.pyw", "monitor.py"):
                source = archive.read(f"{base}/Resources/{name}")
                self.assertEqual(source.decode(), (ROOT / name).read_text(encoding="utf8"))
                compile(source, name, "exec")

    def test_mac_paths_and_open(self):
        with patch.object(sys, "platform", "darwin"):
            monitor = runpy.run_path(str(ROOT / "monitor.py"))
            dashboard = runpy.run_path(str(ROOT / "dashboard.pyw"))
        self.assertEqual(monitor["PREFERENCES"], Path.home() / "Library/Application Support/AIWorkMonitor/hidden.json")
        self.assertEqual(project_name("/Users/me/work/영업 자료/"), "영업 자료")
        self.assertEqual(dashboard["UNDO_KEY"], "⌘Z")
        view = Mock()
        key = "00000000-0000-0000-0000-000000000001"
        view.card_at.return_value = key
        with patch("subprocess.run") as launch:
            dashboard["Dashboard"].card_click(view, None)
            launch.assert_called_once_with(["/usr/bin/open", "codex://threads/" + key], check=True, timeout=5)
            view.card_at.return_value = "wrong-id"
            dashboard["Dashboard"].card_click(view, None)
            self.assertEqual(launch.call_count, 1)

    def test_mac_bindings(self):
        with patch.object(sys, "platform", "darwin"):
            dashboard = runpy.run_path(str(ROOT / "dashboard.pyw"))
        root = Mock()
        root.winfo_screenheight.return_value = 900
        root.winfo_screenwidth.return_value = 1440
        cls = dashboard["Dashboard"]
        with patch.dict(cls.__init__.__globals__, {"tk": Mock(), "HiddenTasks": Mock()}), \
                patch("threading.Thread.start"), patch.object(cls, "tick"):
            app = cls(root)
            root.bind.assert_any_call("<Command-z>", ANY)
            app.canvas.bind.assert_any_call("<Control-Button-1>", app.tab_menu)
            app.listing.bind.assert_any_call("<Button-2>", app.card_menu)
            app.listing.bind.assert_any_call("<Button-3>", app.card_menu)
            self.assertEqual(app.scale, 1)
