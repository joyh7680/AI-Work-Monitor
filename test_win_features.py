"""Windows features, tested on any platform by standing in for Windows APIs."""
import base64
import ctypes
import io
import json
import os
import queue
import runpy
import struct
import sys
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import claude_hooks
import monitor_hook
import opener
import pet
from monitor import HiddenTasks, PinnedTasks, Settings, Task, TaskOrder

KEY = "00000000-0000-0000-0000-000000000002"
ROOT = Path(__file__).resolve().parent


def gif(frames, width, height):
    """A GIF with one frame per list of palette indexes. Each pixel follows a clear code,
    so every LZW code stays 3 bits wide and no compressor is needed."""
    palette = bytes([255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255])
    data = b"GIF89a" + struct.pack("<HHBBB", width, height, 0xF1, 0, 0) + palette
    for pixels in frames:
        bits, count = 0, 0
        for code in [c for p in pixels for c in (4, p)] + [5]:
            bits |= code << count
            count += 3
        stream = bits.to_bytes((count + 7) // 8, "little")
        data += b"\x21\xf9\x04\x00" + struct.pack("<H", 10) + b"\x00\x00"
        data += b"\x2c" + struct.pack("<HHHHB", 0, 0, width, height, 0) + b"\x02"
        data += bytes([len(stream)]) + stream + b"\x00"
    return data + b";"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class HookWindowTest(Base):
    def test_nearest_ancestor_with_window(self):
        parents = {10: 9, 9: 8, 8: 7, 7: 1, 1: 0}
        self.assertEqual(monitor_hook.nearest_window(parents, {7, 8}, 10), 8)
        self.assertEqual(monitor_hook.nearest_window(parents, {10}, 10), 0)  # The hook itself does not count.
        self.assertEqual(monitor_hook.nearest_window({5: 6, 6: 5}, set(), 5), 0)  # A loop ends.

    def test_record_keeps_window_and_terminal(self):
        env = {"WT_SESSION": "f0a1-22", "TERM_PROGRAM": "vscode", "TERMINAL_EMULATOR": "JetBrains-JediTerm"}
        with patch.object(monitor_hook, "folder", return_value=self.dir), patch.dict(os.environ, env, clear=True), \
                patch.object(monitor_hook, "tty", return_value=""), \
                patch.object(monitor_hook, "window_owner", return_value=(4242, "Code - Insiders.exe")), \
                patch("sys.stdin", io.StringIO(json.dumps({"session_id": KEY, "hook_event_name": "Stop",
                                                           "prompt": "secret plan"}))):
            monitor_hook.main()
        row = json.loads((self.dir / f"{KEY}.json").read_text())
        self.assertEqual(row["origin"], {"wt": "f0a1-22", "term": "vscode", "jetbrains": "JetBrains-JediTerm",
                                         "window": "4242", "exe": "Code-Insiders.exe"})
        self.assertNotIn("secret", json.dumps(row))

    def test_window_lookup_failure_is_silent(self):
        with patch.object(monitor_hook, "window_owner", side_effect=OSError), \
                patch.object(monitor_hook, "tty", return_value=""):
            _, row = monitor_hook.record({"session_id": KEY, "hook_event_name": "Stop"})
        self.assertNotIn("window", row["origin"])
        self.assertEqual(monitor_hook.window_owner() if sys.platform != "win32" else (0, ""), (0, ""))


class FakeUser:
    """user32 with two windows: 11 (minimized, titled "other") and 12 (titled "app"), both of pid 4242."""

    def __init__(self, allow_first=True):
        self.calls, self.allow_first, self.focus_tries = [], allow_first, 0

    def EnumWindows(self, callback, _):
        for hwnd in (11, 12, 13):
            callback(hwnd, 0)

    def GetWindowThreadProcessId(self, hwnd, pid):
        if pid is not None:
            pid.contents.value = 4242 if hwnd in (11, 12) else 1
        return 77

    def IsWindowVisible(self, hwnd):
        return True

    def GetWindow(self, hwnd, kind):
        return None

    def GetWindowTextLengthW(self, hwnd):
        return 10

    def GetWindowTextW(self, hwnd, buffer, size):
        buffer.value = "app - Code" if hwnd == 12 else "other"

    def IsIconic(self, hwnd):
        return True

    def SetForegroundWindow(self, hwnd):
        self.focus_tries += 1
        self.calls.append(("focus", hwnd))
        return self.allow_first or self.focus_tries > 1

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name,) + args) or 1


class OpenerWindowsTest(Base):
    def setUp(self):
        super().setUp()
        for name, value in (("WINDOWS", True), ("MAC", False)):
            patcher = patch.object(opener, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.calls = []

    def run_cmd(self, outputs):
        def run(args, timeout=5):
            self.calls.append(args)
            return next((v for k, v in outputs.items() if k in args), "")
        return run

    def test_orca_comes_first(self):
        terminals = json.dumps({"result": {"terminals": [{"handle": "t1", "tabId": "tab", "leafId": "leaf"}]}})
        user = FakeUser()
        with patch("shutil.which", return_value="C:/orca/orca.cmd"):
            self.assertTrue(opener.open_session({"orca": "tab:leaf", "window": "4242", "exe": "Orca.exe"}, "",
                                                self.run_cmd({"list": terminals}), user=user))
        self.assertEqual(self.calls[-1], ["C:/orca/orca.cmd", "terminal", "switch", "--terminal", "t1"])
        self.assertFalse(user.calls)

    def test_orca_guess_with_windows_paths(self):
        terminals = json.dumps({"result": {"terminals": [
            {"handle": "b", "worktreePath": "C:\\Work\\Repo\\", "title": "✳ 펫", "connected": True,
             "agentIdentity": "claude"}]}})
        with patch("shutil.which", return_value="orca"):
            self.assertTrue(opener.open_session({}, "c:/work/repo/app", self.run_cmd({"list": terminals}),
                                                title="펫", user=FakeUser()))
        self.assertIn(["orca", "terminal", "switch", "--terminal", "b"], self.calls)

    def test_raises_recorded_window_titled_with_folder(self):
        user = FakeUser()
        with patch.object(opener, "process_name", return_value="WindowsTerminal.exe"), \
                patch("shutil.which", return_value=None):
            self.assertTrue(opener.open_session({"window": "4242", "exe": "WindowsTerminal.exe"},
                                                str(self.dir / "app"), self.run_cmd({}), user=user))
        self.assertIn(("ShowWindow", 12, 9), user.calls)
        self.assertEqual([c for c in user.calls if c[0] == "focus"], [("focus", 12)])

    def test_focus_lock_is_lifted_with_alt(self):
        user = FakeUser(allow_first=False)
        kernel32 = SimpleNamespace(GetCurrentThreadId=lambda: 42)
        with patch.object(ctypes, "windll", SimpleNamespace(kernel32=kernel32), create=True):
            self.assertTrue(opener.raise_window(11, user))
        names = [c[0] for c in user.calls]
        self.assertEqual(names[names.index("AttachThreadInput"):],
                         ["AttachThreadInput", "keybd_event", "BringWindowToTop", "focus",
                          "keybd_event", "AttachThreadInput"])
        self.assertIn(("keybd_event", 0x12, 0, 2, 0), user.calls)  # Alt is released again.
        self.assertEqual(user.calls[-1], ("AttachThreadInput", 42, 77, False))

    def test_reused_pid_falls_back_to_editor(self):
        user = FakeUser()
        with patch.object(opener, "process_name", return_value="notepad.exe"), \
                patch("shutil.which", return_value="C:/VS Code/bin/code.cmd"), \
                patch.object(opener, "start") as start:
            self.assertTrue(opener.open_session({"window": "4242", "exe": "Code.exe"}, str(self.dir),
                                                self.run_cmd({}), user=user))
        start.assert_called_once_with(["C:/VS Code/bin/code.cmd", str(self.dir)])
        self.assertFalse(user.calls)

    def test_editor_cli_guards(self):
        odd = self.dir / "a&calc"
        odd.mkdir()
        with patch("shutil.which", side_effect=lambda name: f"C:/bin/{name}.cmd"), \
                patch.object(opener, "start") as start:
            self.assertFalse(opener.win_editor("Code.exe", str(odd)))  # cmd.exe would run calc.
            self.assertFalse(opener.win_editor("Code.exe", str(self.dir / "missing")))
            self.assertFalse(opener.win_editor("notepad.exe", str(self.dir)))
            self.assertTrue(opener.win_editor("pycharm64.exe", str(self.dir)))
        start.assert_called_once_with(["C:/bin/pycharm.cmd", str(self.dir)])

    def test_nothing_known(self):
        self.assertFalse(opener.open_session({}, "", self.run_cmd({}), user=FakeUser()))
        self.assertFalse(opener.open_session({"window": "x1"}, "", self.run_cmd({}), user=FakeUser()))


class DashboardWindowsTest(Base):
    @classmethod
    def setUpClass(cls):
        cls.ns = runpy.run_path(str(ROOT / "dashboard.pyw"))

    def patch_globals(self, **values):
        patcher = patch.dict(self.ns["notify"].__globals__, values)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_toast_text_never_reaches_the_script(self):
        self.patch_globals(WINDOWS=True, MAC=False)
        title = "x'); Remove-Item C:\\ -Recurse; ('"
        with patch("subprocess.Popen") as popen:
            self.ns["notify"](title, "응답을 마쳤습니다\0")
        args, kwargs = popen.call_args
        self.assertEqual(args[0][:2], ["powershell.exe", "-NoProfile"])
        self.assertNotIn(title, " ".join(args[0]))
        self.assertEqual((kwargs["env"]["AIWM_TITLE"], kwargs["env"]["AIWM_BODY"]), (title, "응답을 마쳤습니다"))
        script = base64.b64decode(args[0][args[0].index("-EncodedCommand") + 1]).decode("utf-16-le")
        self.assertIn("$env:AIWM_TITLE", script)
        self.assertNotIn("Remove-Item", script)
        self.assertEqual(kwargs["creationflags"], getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0))

    def test_requested_tab(self):
        tab = self.ns["requested_tab"]
        self.assertEqual(tab(["--todos", "aiworkmonitor://show?tab=attention"]), "attention")
        self.assertEqual(tab(["aiworkmonitor://show/"]), "")
        self.assertIsNone(tab(["aiworkmonitor://other?tab=done", "https://show"]))

    def test_url_protocol_registration(self):
        values = {}

        class Key:
            def __init__(self, path):
                self.path = path

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def query(root, path):
            if path not in values or "" not in values[path]:
                raise FileNotFoundError(path)
            return values[path][""]

        reg = SimpleNamespace(HKEY_CURRENT_USER="HKCU", REG_SZ=1, QueryValue=query,
                              CreateKey=lambda root, path: Key(path),
                              SetValueEx=lambda key, name, _, kind, value: values.setdefault(key.path, {}).update({name: value}))
        python = self.dir / "Python Dir" / "python.exe"
        python.parent.mkdir()
        python.touch()
        (python.parent / "pythonw.exe").touch()
        with patch.dict(sys.modules, {"winreg": reg}), patch.object(sys, "executable", str(python)):
            self.assertTrue(self.ns["register_url"]())
            self.assertFalse(self.ns["register_url"]())  # Already right: nothing is written.
        key = r"Software\Classes\aiworkmonitor"
        self.assertEqual(values[key], {"": "URL:AI Work Monitor", "URL Protocol": ""})
        command = values[key + r"\shell\open\command"][""]
        script = Path(self.ns["register_url"].__globals__["__file__"]).resolve()
        self.assertEqual(command, f'"{python.parent / "pythonw.exe"}" "{script}" "%1"')

    def test_link_goes_to_running_dashboard(self):
        request = self.dir / "show-request"
        self.patch_globals(SHOW_REQUEST=request)
        user = MagicMock()
        user.FindWindowW.return_value = 99
        with patch("ctypes.windll", SimpleNamespace(user32=user), create=True):
            self.assertTrue(self.ns["hand_over"]("attention"))
            self.assertEqual(request.read_text(), "attention")
            self.assertTrue(self.ns["hand_over"](None))
            self.assertEqual(request.read_text(), "")  # A plain relaunch also shows a hidden window.
            self.assertEqual(user.SetForegroundWindow.call_count, 2)
            user.FindWindowW.return_value = 0
            request.unlink()
            self.assertFalse(self.ns["hand_over"]("done"))
        self.assertFalse(request.exists())

    def test_tray_gets_tasks_and_notify_setting(self):
        self.patch_globals(MENU=True)
        Dashboard = self.ns["Dashboard"]
        app = Dashboard.__new__(Dashboard)
        app.hidden, app.settings = HiddenTasks(self.dir / "hidden.json"), Settings(self.dir / "settings.json")
        app.settings.values["notify"] = False
        app.seen, app.pet = None, MagicMock()
        app.pins = PinnedTasks(self.dir / "pinned.json")
        app.order = TaskOrder(self.dir / "order.json")
        now = __import__("time").time()
        app.announce([Task("claude:" + KEY, state="active", project="app", title="펫 만들기", start=now, last=now)])
        summary, items = app.pet.tasks.call_args.args
        self.assertEqual(items, [{"key": "claude:" + KEY, "title": "app", "state": "진행 중"}])
        app.pet.mood.assert_called_with("busy")


class HookCommandTest(Base):
    def test_windows_command_uses_console_python_and_forward_slashes(self):
        script = r"C:\Users\Kim Lee\AppData\Local\AIWorkMonitor\monitor_hook.py"
        with patch("os.path.exists", side_effect=lambda p: str(p) == r"C:\Program Files\Python313\python.exe"):
            command = claude_hooks.command(script, r"C:\Program Files\Python313\pythonw.exe", windows=True)
        self.assertEqual(command, '"C:/Program Files/Python313/python.exe" -I -B '
                                  '"C:/Users/Kim Lee/AppData/Local/AIWorkMonitor/monitor_hook.py"')
        self.assertTrue(claude_hooks.command("C:\\h.py", r"C:\Py\python.exe", windows=True).startswith('"C:/Py/python.exe"'))
        self.assertEqual(claude_hooks.command("/a b/h.py", "/usr/bin/python3", windows=False),
                         '"/usr/bin/python3" -I -B "/a b/h.py"')


class SkinTest(Base):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def test_gif_frames_mirror_and_scale(self):
        skin = self.dir / "skin"
        skin.mkdir()
        (skin / "idle.gif").write_bytes(gif([[0, 1], [1, 0]], 2, 1))
        (skin / "skin.json").write_text(json.dumps({"name": "점박이", "height": 4}))  # Raised to 16, the least.
        spec, states = pet.load(self.root, skin)
        self.assertEqual(spec["name"], "점박이")
        frames = states["idle"]["right"]
        self.assertEqual(len(frames), 2)
        self.assertEqual((frames[0].width(), frames[0].height()), (32, 16))
        self.assertEqual(frames[0].get(0, 0)[:3], (255, 0, 0))
        self.assertEqual(frames[1].get(0, 0)[:3], (0, 255, 0))
        self.assertEqual(states["idle"]["left"][0].get(0, 0)[:3], (0, 255, 0))  # Mirrored.
        self.assertEqual(states["idle"]["left"][0].get(31, 0)[:3], (255, 0, 0))

    def test_png_poses_and_sizes(self):
        skin = self.dir / "skin"
        skin.mkdir()
        picture = tk.PhotoImage(master=self.root, width=40, height=20)
        picture.put("#123456", to=(0, 0, 40, 20))
        for name in ("idle", "Working"):
            picture.write(str(skin / f"{name}.png"), format="png")
        (skin / "skin.json").write_text(json.dumps({"height": 20}))
        _, states = pet.load(self.root, skin, 1.5)
        self.assertEqual(set(states), {"idle", "walk"})
        self.assertEqual(states["walk"]["speed"], 1.4)
        self.assertEqual((states["idle"]["right"][0].width(), states["idle"]["right"][0].height()), (60, 30))
        (skin / "idle.png").unlink()
        with self.assertRaises(KeyError):
            pet.load(self.root, skin)

    def test_built_in_pet_scales(self):
        _, states = pet.load(self.root, pet.PETS / "lamb", 0.75)
        self.assertEqual(states["idle"]["right"][0].height(), 108)

    def test_window_grows_with_size(self):
        tkpet = pet.TkPet.__new__(pet.TkPet)
        tkpet.root, tkpet.screen, tkpet.x = self.root, 1920, 5000
        tkpet.canvas = tk.Canvas(self.root)
        tkpet.look(pet.PETS / "lamb", 1.0)
        small = (tkpet.W, tkpet.H)
        tkpet.look(pet.PETS / "lamb", 1.5)
        self.assertEqual(small, (260, 234))
        self.assertEqual((tkpet.W, tkpet.H), (285, 306))
        self.assertEqual(tkpet.x, 1920 - 285)  # Still on the screen.


class WinTrayTest(Base):
    def make(self, cls, **fields):
        helper = cls.__new__(cls)
        helper.proc, helper.closed, helper.pending = None, False, {}
        helper.lock, helper.clicks = threading.Lock(), queue.Queue()
        helper.root = SimpleNamespace(after=lambda ms, fn: None)
        helper.__dict__.update(fields)
        return helper

    def test_launch_and_messages(self):
        commands = []
        tray = self.make(pet.WinTray, folder=Path("C:/pets/lamb"), on_command=lambda w, a: commands.append((w, a)))
        args = tray.command()
        self.assertEqual(args[:2], ["powershell.exe", "-NoProfile"])
        self.assertEqual(args[args.index("-File") + 1:args.index("-File") + 3], [str(pet.TRAY_SCRIPT), str(Path("C:/pets/lamb"))])
        tray.pending["config"] = {"config": {"size": 1.0, "bubbles": True, "visible": True}}
        tray.config(visible=False)
        tray.tasks("진행 중 1", [{"key": "k", "title": "t", "state": "진행 중"}])
        self.assertEqual(list(tray.pending), ["config", "visible", "tasks"])  # Sent in this order once running.
        self.assertEqual(tray.pending["visible"], {"config": {"visible": False}})
        for word, argument in (("dashboard", ""), ("open", "claude:x"), ("pet", "C:/My Pets/cat")):
            tray.clicks.put((word, argument))
        tray.poll()
        self.assertEqual(commands, [("dashboard", ""), ("open", "claude:x"), ("pet", "C:/My Pets/cat")])

    def test_script_is_utf8_with_bom_and_speaks_the_protocol(self):
        data = pet.TRAY_SCRIPT.read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))  # Windows PowerShell 5.1 needs it for Korean.
        text = data.decode("utf-8-sig")
        for word in ("emit:dashboard", "emit:settings", "emit:quit", "'emit:open '", "'size '", "'pet '",
                     "'bubbles '", "'visible '", "'still '", "'제자리에 있기' 'still'", "$config.still", "ReadLineAsync", "NotifyIcon", "ContextMenuStrip"):
            self.assertIn(word, text)

    def test_win_pet_applies_tray_choices(self):
        made = []

        class FakeTk:
            def __init__(self, root, on_click, name, size, bubbles, still=False):
                self.folder, self.size, self.bubbles, self.still, self.shown = Path(name), size, bubbles, still, None
                self.looks = []
                made.append(self)

            def show(self, on):
                self.shown = on

            def look(self, folder, size):
                if folder.name == "broken":
                    raise KeyError("idle")
                self.looks.append((folder, size))
                self.folder = folder

        forwarded = []
        skin = self.dir / "cat"
        skin.mkdir()
        (skin / "idle.png").write_bytes(b"")
        broken = self.dir / "broken"
        broken.mkdir()
        (broken / "pet.json").write_text("{}")
        with patch.object(pet, "TkPet", FakeTk), patch.object(pet, "WinTray") as tray:
            winpet = pet.WinPet(None, lambda: None, None, lambda w, a: forwarded.append((w, a)),
                                {"size": 1.25, "bubbles": False, "still": True, "visible": False})
            self.assertFalse(made)  # Hidden pets are not loaded.
            tray.return_value.config.assert_called_with(visible=False)
            winpet.show(True)
            self.assertEqual((made[0].size, made[0].bubbles, made[0].still, made[0].shown), (1.25, False, True, True))
            winpet.command("still", "0")
            self.assertFalse(made[0].still)
            self.assertFalse(winpet.still)
            winpet.command("size", "1.5")
            winpet.command("size", "2")
            winpet.command("bubbles", "1")
            winpet.command("pet", str(skin))
            winpet.command("pet", str(broken))
            winpet.command("pet", "relative")
            winpet.command("open", "claude:x")
            winpet.tasks("s", [])
        self.assertEqual(made[0].looks, [(pet.PETS / "lamb", 1.5), (skin, 1.5)])
        self.assertTrue(made[0].bubbles)
        self.assertEqual(winpet.folder, skin)
        self.assertEqual(forwarded, [("still", "0"), ("size", "1.5"), ("bubbles", "1"), ("pet", str(skin)), ("open", "claude:x")])
        tray.return_value.tasks.assert_called_once_with("s", [])


if __name__ == "__main__":
    unittest.main()
