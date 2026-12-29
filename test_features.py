import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import claude_hooks
import desktop
import monitor
import monitor_hook
import opener
import updates
from monitor import HookStates, Monitor, Settings, Task

KEY = "00000000-0000-0000-0000-000000000002"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)


class RunningTest(Base):
    def row(self, kind, content=None, **fields):
        path = self.dir / "claude" / "projects" / "p" / f"{KEY}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        row = dict(type=kind, cwd="/Users/me/app", timestamp=datetime.now(timezone.utc).isoformat(), **fields)
        if content is not None:
            row["message"] = {"content": content}
        with path.open("a", encoding="utf-8") as f:
            print(json.dumps(row), file=f)

    def read(self):
        tasks, warning = self.monitor.poll()
        self.assertFalse(warning)
        return tasks[0]

    def test_command_is_running_not_stale(self):
        self.monitor = Monitor(self.dir / "absent", self.dir / "claude", HookStates(self.dir / "hooks"))
        self.row("user", "테스트 돌려줘", uuid="a")
        self.row("assistant", [{"type": "tool_use", "name": "Bash", "id": "b1"}])
        task = self.read()
        self.assertEqual(task.cwd, "/Users/me/app")
        later = time.time() + 3600
        self.assertEqual(task.status(later - 60), "running")
        self.assertEqual(task.status(later + 60), "stale")  # Over an hour without a record.
        self.assertEqual(task.status(later + 60, stale=0), "running")
        self.assertEqual(task.run_tool, "Bash")
        self.row("user", [{"type": "tool_result", "tool_use_id": "b1"}])
        task = self.read()
        self.assertEqual(task.status(later), "stale")
        self.assertEqual(task.status(later, stale=0), "active")

    def test_claude_going_back_to_work_by_itself_is_a_new_turn(self):
        self.monitor = Monitor(self.dir / "absent", self.dir / "claude", HookStates(self.dir / "hooks"))
        self.row("user", "빌드해줘", uuid="a")
        self.row("assistant", None, uuid="b", message={"content": [], "stop_reason": "end_turn"})
        done = self.read()
        self.assertEqual(done.state, "done")
        self.row("user", "<task-notification>끝남</task-notification>", uuid="c")
        self.row("assistant", [{"type": "text", "text": "확인했습니다"}], uuid="d")
        self.assertEqual(self.read().state, "done")
        self.row("assistant", [{"type": "tool_use", "name": "Bash", "id": "b1"}], uuid="e")
        task = self.read()
        self.assertEqual((task.status(time.time()), task.title), ("running", "빌드해줘"))
        self.assertEqual(task.fingerprint, done.fingerprint)  # A deleted item stays deleted.
        self.row("user", "하나 더", uuid="f")
        self.assertNotEqual(self.read().fingerprint, done.fingerprint)

    def test_session_whose_process_is_gone_is_stopped(self):
        # Claude Code writes sessions/<pid>.json while it runs.
        folder = self.dir / "claude" / "sessions"
        folder.mkdir(parents=True)
        self.monitor = Monitor(self.dir / "absent", self.dir / "claude", HookStates(self.dir / "hooks"))
        self.row("user", "테스트 돌려줘", uuid="a")
        self.row("assistant", [{"type": "tool_use", "name": "Bash", "id": "b1"}])
        self.assertEqual(self.read().status(time.time()), "running")  # No session file: nothing is known.
        file = folder / "12345.json"
        file.write_text(json.dumps({"pid": 12345, "sessionId": KEY}))
        with patch("monitor.alive", return_value=True):
            self.assertEqual(self.read().state, "active")
            file.write_text("{")  # Caught halfway through a rewrite.
            self.assertEqual(self.read().state, "active")
        with patch("monitor.alive", return_value=False):
            self.assertEqual(self.read().status(time.time()), "stopped")
        file.unlink()
        self.assertEqual(self.read().state, "stopped")
        time.sleep(0.01)
        self.row("assistant", [{"type": "text", "text": "계속"}])  # A later record: it lives on elsewhere.
        self.assertEqual(self.read().state, "active")

    def test_alive(self):
        self.assertTrue(monitor.alive(os.getpid()))
        child = subprocess.Popen([sys.executable, "-c", ""])
        child.wait()
        self.assertFalse(monitor.alive(child.pid))

    def test_hook_waiting_done_and_origin(self):
        hooks = self.dir / "hooks"
        hooks.mkdir()
        self.monitor = Monitor(self.dir / "absent", self.dir / "claude", HookStates(hooks))
        self.row("user", "배포해줘", uuid="a")
        self.row("assistant", [{"type": "tool_use", "name": "Bash", "id": "b1"}])
        state = {"session": KEY, "event": "PermissionRequest", "state": "waiting", "at": time.time() + 1,
                 "origin": {"orca": "tab:leaf", "bad": 3}}
        (hooks / f"{KEY}.json").write_text(json.dumps(state))
        task = self.read()
        self.assertEqual(task.status(time.time()), "waiting")
        self.assertEqual(task.origin, {"orca": "tab:leaf"})
        # A newer log record means the prompt was answered.
        time.sleep(0.01)
        state["at"] = time.time() - 10
        (hooks / f"{KEY}.json").write_text(json.dumps(state))
        os.utime(hooks / f"{KEY}.json", ns=(1, time.time_ns()))
        self.row("user", [{"type": "tool_result", "tool_use_id": "b1"}])
        self.assertEqual(self.read().status(time.time()), "active")
        state.update(state="done", at=time.time() + 2)
        (hooks / f"{KEY}.json").write_text(json.dumps(state))
        os.utime(hooks / f"{KEY}.json", ns=(2, time.time_ns() + 5))
        self.assertEqual(self.read().state, "done")

    def test_old_hook_report_ignored(self):
        task = Task("claude:" + KEY, state="active", start=100, last=100)
        HookStates.apply(task, {"state": "done", "at": 50, "origin": {}})
        self.assertEqual(task.state, "active")


class SettingsTest(Base):
    def test_defaults_and_validation(self):
        path = self.dir / "settings.json"
        path.write_text(json.dumps({"stale_minutes": 7, "notify": "yes", "pet": False}))
        settings = Settings(path)
        self.assertEqual((settings["stale_minutes"], settings["notify"], settings["pet"]), (5, True, False))
        settings.set("stale_minutes", 0)
        self.assertEqual(Settings(path).stale, 0)

    def test_pet_size_and_bubbles(self):
        path = self.dir / "settings.json"
        path.write_text(json.dumps({"pet_size": 3, "pet_bubbles": False}))
        settings = Settings(path)
        self.assertEqual((settings["pet_size"], settings["pet_bubbles"]), (1.0, False))
        settings.set("pet_size", 1.25)
        self.assertEqual(Settings(path)["pet_size"], 1.25)


    def test_pet_still(self):
        path = self.dir / "settings.json"
        self.assertFalse(Settings(path)["pet_still"])
        path.write_text(json.dumps({"pet_still": "yes"}))
        self.assertFalse(Settings(path)["pet_still"])
        path.write_text(json.dumps({"pet_still": True}))
        settings = Settings(path)
        self.assertTrue(settings["pet_still"])
        settings.set("pet_still", False)
        self.assertFalse(Settings(path)["pet_still"])


class PetFolderTest(Base):
    def test_skin_and_pet_folders(self):
        import pet
        skin = self.dir / "skin"
        skin.mkdir()
        (skin / "idle.gif").write_bytes(b"GIF89a")
        self.assertTrue(pet.is_pet(skin))
        self.assertFalse(pet.is_pet(skin, skin=False))
        self.assertEqual(pet.folder_for(str(skin), skin=True), skin)
        self.assertEqual(pet.folder_for(str(skin)).parent, pet.PETS)  # Tk pets need pet.json
        self.assertEqual(pet.folder_for(str(self.dir / "missing"), skin=True).parent, pet.PETS)


class MacPetTest(Base):
    def test_commands_and_pending_messages(self):
        import queue
        import pet
        mac = pet.MacPet.__new__(pet.MacPet)
        mac.proc, mac.closed, mac.pending = None, False, {}
        mac.lock, mac.clicks = __import__("threading").Lock(), queue.Queue()
        clicks, commands = [], []
        mac.on_click, mac.on_command = lambda: clicks.append(1), lambda w, a: commands.append((w, a))
        mac.root = type("Root", (), {"after": lambda self, ms, fn: None})()
        mac.mood("busy")
        mac.mood("alert")
        mac.show(False)
        self.assertEqual(mac.pending["mood"], {"mood": "alert"})
        self.assertEqual(mac.pending["visible"], {"config": {"visible": False}})
        for line in ("click", "open claude:abc", "size 1.25"):
            word, _, argument = line.partition(" ")
            mac.clicks.put((word, argument))
        mac.poll()
        self.assertEqual(clicks, [1])
        self.assertEqual(commands, [("open", "claude:abc"), ("size", "1.25")])
        self.assertFalse(mac.reachable())  # No helper running: the dashboard must not hide.

    def test_initial_config_includes_still(self):
        import pet
        root = type("Root", (), {"after": lambda self, ms, fn: None})()
        with patch.object(pet.MacPet, "command", lambda self: None):
            mac = pet.MacPet(root, lambda: None, config={"size": 1.0, "bubbles": True, "still": True, "visible": True})
        self.assertTrue(mac.pending["config"]["config"]["still"])
        mac.proc = type("Proc", (), {"poll": lambda self: None})()
        self.assertTrue(mac.reachable())
        mac.proc = type("Proc", (), {"poll": lambda self: 1})()
        self.assertFalse(mac.reachable())

    def test_helper_still_word_in_swift(self):
        import pet
        source = pet.HELPER_SOURCE.read_text(encoding="utf-8")
        for word in ('"제자리에 있기"', 'emit("still', 'config["still"]', '"still": false'):
            self.assertIn(word, source)


class HookScriptTest(Base):
    def run_hook(self, event, env=None):
        with patch.object(monitor_hook, "folder", return_value=self.dir), \
                patch.dict(os.environ, env or {}, clear=True), patch.object(monitor_hook, "tty", return_value=""), \
                patch.object(monitor_hook, "window_owner", return_value=(0, "")), \
                patch("sys.stdin", io.StringIO(json.dumps(event))):
            monitor_hook.main()
        path = self.dir / f"{KEY}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_records_state_without_content(self):
        row = self.run_hook({"session_id": KEY, "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                             "tool_input": {"command": "rm -rf secret"}},
                            {"ORCA_PANE_KEY": "tab:leaf", "__CFBundleIdentifier": "com.stablyai.orca",
                             "TERM_PROGRAM": 'x"; rm'})
        self.assertEqual((row["state"], row["event"]), ("waiting", "PermissionRequest"))
        self.assertEqual(row["origin"], {"orca": "tab:leaf", "bundle": "com.stablyai.orca", "term": "xrm"})
        self.assertNotIn("secret", json.dumps(row))
        self.assertEqual(self.run_hook({"session_id": KEY, "hook_event_name": "Stop"})["state"], "done")
        self.run_hook({"session_id": KEY, "hook_event_name": "Notification", "notification_type": "idle_prompt"})
        self.assertEqual(json.loads((self.dir / f"{KEY}.json").read_text())["state"], "done")

    def test_bad_input_is_silent(self):
        with patch.object(monitor_hook, "folder", return_value=self.dir), patch("sys.stdin", io.StringIO("{")):
            monitor_hook.main()
        self.assertIsNone(self.run_hook({"session_id": "../x", "hook_event_name": "Stop"}))


class InstallTest(Base):
    def test_install_keeps_other_hooks(self):
        claude = self.dir / ".claude"
        claude.mkdir()
        other = {"matcher": "*", "hooks": [{"type": "command", "command": "orca-hook.sh"}]}
        (claude / "settings.json").write_text(json.dumps({"model": "x", "hooks": {"Stop": [other]}}))
        target = self.dir / "data" / "monitor_hook.py"
        for _ in range(2):  # Installing twice adds no duplicates.
            claude_hooks.install(claude, target=target, python="/usr/bin/python3")
        data = json.loads((claude / "settings.json").read_text())
        self.assertEqual(data["model"], "x")
        self.assertEqual(data["hooks"]["Stop"][0], other)
        self.assertEqual(len(data["hooks"]["Stop"]), 2)
        self.assertTrue(target.exists())
        self.assertTrue(claude_hooks.installed(claude))
        self.assertIn(target.as_posix(), data["hooks"]["PreToolUse"][0]["hooks"][0]["command"])  # Windows: forward slashes
        self.assertTrue((claude / "settings.json.aiworkmonitor-backup").exists())
        claude_hooks.uninstall(claude)
        data = json.loads((claude / "settings.json").read_text())
        self.assertEqual(data["hooks"], {"Stop": [other]})
        self.assertFalse(claude_hooks.installed(claude))

    def test_refuses_broken_settings(self):
        claude = self.dir / ".claude"
        claude.mkdir()
        (claude / "settings.json").write_text("{broken")
        with self.assertRaises(ValueError):
            claude_hooks.install(claude, target=self.dir / "h.py")
        self.assertEqual((claude / "settings.json").read_text(), "{broken")


class RefreshHookTest(Base):
    def test_app_update_reaches_a_connected_hook_only(self):
        home, target, source = self.dir / "claude", self.dir / "data" / "monitor_hook.py", self.dir / "new.py"
        source.write_text("new")
        claude_hooks.refresh(home, source, target)
        self.assertFalse(target.exists() or home.exists())
        claude_hooks.install(home, source, target, python=sys.executable)
        target.write_text("old")
        before = (home / "settings.json").read_text()
        claude_hooks.refresh(home, source, target)
        self.assertEqual(target.read_text(), "new")
        self.assertEqual((home / "settings.json").read_text(), before)
        claude_hooks.install(home, source, target, python=self.dir / "removed" / "python3")
        claude_hooks.refresh(home, source, target)
        self.assertNotIn("removed", (home / "settings.json").read_text())

    def test_refresh_keeps_other_hooks_and_links(self):
        home, target, source = self.dir / "claude", self.dir / "data" / "monitor_hook.py", self.dir / "new.py"
        source.write_text("new")
        claude_hooks.install(home, source, target, python=self.dir / "removed" / "python3")
        path, real = home / "settings.json", self.dir / "dotfiles.json"
        data = json.loads(path.read_text())
        data["hooks"]["Stop"][0]["hooks"][:0] = [{"type": "command", "command": "mine.sh"}, "odd"]
        del data["hooks"]["Notification"]  # As if an older version had connected.
        real.write_text(json.dumps(data))
        path.unlink()
        try:
            path.symlink_to(real)
        except OSError:
            self.skipTest("links need a privilege on Windows")
        target.unlink()
        target.parent.rmdir()
        claude_hooks.refresh(home, source, target)
        self.assertTrue(path.is_symlink() and target.exists() and claude_hooks.installed(home))
        self.assertIn({"type": "command", "command": "mine.sh"}, json.loads(real.read_text())["hooks"]["Stop"][0]["hooks"])
        self.assertNotIn("removed", real.read_text())


class UpdateTest(unittest.TestCase):
    def test_versions(self):
        tags = [{"tag_name": t} for t in ("v1.2.0-beta.9", "v1.2.0-beta.10", "nightly")]
        self.assertEqual(updates.newest(tags + [{"tag_name": "v9.0.0", "draft": True}]), "v1.2.0-beta.10")
        self.assertGreater(updates.parse("1.2.0"), updates.parse("1.2.0-beta.99"))
        self.assertIsNone(updates.newest([]))
        for tag, expected in (("v1.2.0", "v1.2.0"), ("v1.1.0", ""), ("v1.2.0-beta.3", "")):
            with patch("updates.subprocess.run", return_value=Mock(stdout=json.dumps([{"tag_name": tag}]).encode())), \
                    patch("updates.shutil.which", return_value="curl"):
                self.assertEqual(updates.check("1.2.0-beta.3"), expected)
        with patch("updates.subprocess.run", side_effect=OSError), patch("updates.shutil.which", return_value="curl"):
            self.assertIsNone(updates.check())

    def test_command_only_for_copies_the_script_installed(self):
        inside = "AI Work Monitor.app/Contents/Resources/updates.py"
        self.assertIn("AIWM_VERSION=v9 bash", updates.install_command("v9", Path("/Applications") / inside, False))
        self.assertIsNone(updates.install_command("v9", Path("/Users/me/Downloads") / inside, False))
        self.assertIsNone(updates.install_command("v9", Path("/src/updates.py"), False))
        with tempfile.TemporaryDirectory() as local, patch.dict(os.environ, LOCALAPPDATA=local):
            home = Path(local) / "Programs" / "AI Work Monitor"
            home.mkdir(parents=True)
            self.assertIn("'v9'", updates.install_command("v9", home / "updates.py", True))
            (home / "unins000.exe").touch()
            self.assertIsNone(updates.install_command("v9", home / "updates.py", True))


class LoginTest(Base):
    def test_command(self):
        with patch.object(desktop, "MAC", True):
            app = Path("/Applications/AI Work Monitor.app")
            self.assertEqual(desktop.login_command(app / "Contents/Resources/dashboard.pyw"), ["/usr/bin/open", str(app)])
            self.assertEqual(desktop.login_command(Path("/src/dashboard.pyw"), "/usr/bin/python3"),
                             [str(Path("/usr/bin/python3")), str(Path("/src/dashboard.pyw"))])

    @unittest.skipUnless(sys.platform == "darwin", "LaunchAgent")
    def test_mac_agent(self):
        with patch.object(desktop, "AGENT", self.dir / "agents" / "x.plist"):
            self.assertFalse(desktop.starts_at_login())
            desktop.start_at_login(True)
            self.assertTrue(desktop.starts_at_login())
            self.assertTrue(plistlib.loads(desktop.AGENT.read_bytes())["RunAtLoad"])
            desktop.refresh_login()
            desktop.AGENT.write_bytes(plistlib.dumps({"ProgramArguments": ["/gone/python3", "/gone/dashboard.pyw"]}))
            desktop.refresh_login()  # The app was moved.
            self.assertNotIn(b"/gone", desktop.AGENT.read_bytes())
            desktop.start_at_login(False)
            desktop.start_at_login(False)
            self.assertFalse(desktop.starts_at_login())
        self.assertTrue(desktop.on_screen(5, 5))
        self.assertFalse(desktop.on_screen(-90000, 5))


class OpenerTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.multiple(opener, MAC=True, WINDOWS=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.calls = []

    def run_cmd(self, outputs):
        def run(args, timeout=5):
            self.calls.append(args)
            for key, value in outputs.items():
                if key in args:
                    return value
            return ""
        return run

    def test_orca_tab(self):
        terminals = json.dumps({"result": {"terminals": [{"handle": "term_1", "tabId": "tab", "leafId": "leaf"}]}})
        run = self.run_cmd({"list": terminals})
        with patch("shutil.which", return_value="/bin/orca"):
            self.assertTrue(opener.open_session({"orca": "tab:leaf", "bundle": "com.stablyai.orca"}, "/tmp", run))
        self.assertIn(["/bin/orca", "terminal", "switch", "--terminal", "term_1"], self.calls)
        self.assertEqual(self.calls[-1], ["/usr/bin/open", "-b", "com.stablyai.orca"])

    def test_orca_found_by_folder_and_title_without_hook(self):
        def term(handle, path, title, connected=True):
            return {"handle": handle, "worktreePath": path, "title": title,
                    "connected": connected, "agentIdentity": "claude"}
        terminals = json.dumps({"result": {"terminals": [
            term("a", "/w", "✳ 다른 작업"), term("b", "/w", "✳ 펫 만들기"), term("c", "/w", "펫 만들기", False)]}})
        run = self.run_cmd({"list": terminals})
        with patch("shutil.which", return_value="/bin/orca"):
            self.assertTrue(opener.open_session({}, "/w/app", run, title="펫 만들기"))
            self.assertIn(["/bin/orca", "terminal", "switch", "--terminal", "b"], self.calls)
            self.assertEqual(self.calls[-1], ["/usr/bin/open", "-b", "com.stablyai.orca"])
            self.calls.clear()
            self.assertFalse(opener.open_session({}, "/w", run, title="없는 제목"))
            self.assertFalse(any("switch" in c for c in self.calls))

    def test_editor_opens_folder_and_terminal_app(self):
        run = self.run_cmd({})
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(opener.open_session({"bundle": "com.todesktop.230313mzl4w4u92", "term": "vscode"},
                                                folder, run))
            self.assertEqual(self.calls[-1], ["/usr/bin/open", "-b", "com.todesktop.230313mzl4w4u92", folder])
            self.assertTrue(opener.open_session({"bundle": "com.mitchellh.ghostty"}, folder, run))
            self.assertEqual(self.calls[-1], ["/usr/bin/open", "-b", "com.mitchellh.ghostty"])

    def test_terminal_tab_by_tty_and_fallback(self):
        run = self.run_cmd({"/usr/bin/osascript": "ok"})
        self.assertTrue(opener.open_session({"bundle": "com.apple.Terminal", "tty": "/dev/ttys004"}, "", run))
        self.assertIn('tty of t is "/dev/ttys004"', self.calls[0][2])
        self.assertFalse(opener.open_session({}, "", run))
        self.assertFalse(opener.open_session({"bundle": "bad id;"}, "", run))


if __name__ == "__main__":
    unittest.main()
