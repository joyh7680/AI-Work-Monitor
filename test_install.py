import ast
import io
from pathlib import Path
import re
import unittest
import zipfile

import build_windows_zip


ROOT = Path(__file__).resolve().parent


class WindowsZipTest(unittest.TestCase):
    def test_zip_matches_sources(self):
        output = io.BytesIO()
        build_windows_zip.build(output)
        with zipfile.ZipFile(output) as archive:
            self.assertIsNone(archive.testzip())
            names = archive.namelist()
            self.assertEqual(names, [f"AI Work Monitor/{n}" for n in build_windows_zip.files()])
            self.assertIn("AI Work Monitor/pets/lamb/pet.json", names)
            for name in build_windows_zip.SOURCES:
                self.assertEqual(archive.read(f"AI Work Monitor/{name}"), (ROOT / name).read_bytes())

    def test_zip_has_every_local_module(self):
        """Every repo module dashboard.pyw imports on Windows must be in the zip."""
        pending, seen = ["dashboard.pyw"], set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            for node in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf8"))):
                modules = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module] if isinstance(node, ast.ImportFrom) and node.module else []
                pending += [f"{m}.py" for m in modules if (ROOT / f"{m}.py").exists()]
        self.assertLessEqual(seen, set(build_windows_zip.SOURCES))

    def test_zip_matches_windows_installer(self):
        iss = (ROOT / "windows/AI-Work-Monitor.iss").read_text(encoding="utf-8-sig")
        listed = set(re.findall(r'Source: "\.\.\\([^"\\*]+)"', iss))
        self.assertLessEqual(listed, set(build_windows_zip.SOURCES))

    def test_install_scripts_use_release_asset_names(self):
        self.assertIn("AI-Work-Monitor-macOS.zip", (ROOT / "install.sh").read_text(encoding="utf-8"))
        self.assertIn("AI-Work-Monitor-Windows.zip", (ROOT / "install.ps1").read_text(encoding="utf-8"))
