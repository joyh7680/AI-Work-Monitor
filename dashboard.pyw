"""Codex and Claude Code task monitor for Windows and macOS."""
import base64
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font, messagebox
from datetime import date, timedelta
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import claude_hooks
import macwindow
import opener
from monitor import APP_DATA, STALE_CHOICES, HiddenTasks, Monitor, PinnedTasks, Settings, TaskOrder, THREAD
from sources import LABELS as SOURCES, Sources

TITLE = "AI 작업 현황 | Codex · Claude Code"
MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
MENU = MAC or WINDOWS  # A menu bar or tray icon carries the pet's controls and the task list.
TODO_TAB = -1
BG, PAPER, INK, MUTED = "#F1F4F8", "#FFFFFF", "#172439", "#5C6C80"
LINE, TEAL, AMBER, BLUE = "#DDE5ED", "#007968", "#A64E0E", "#285AB1"
RED = "#D93A3A"  # Pinned tasks.
LABELS = {
    "active": ("진행 중", TEAL, "#DDF6EF"),
    "running": ("실행 중", TEAL, "#DDF6EF"),
    "waiting": ("입력 대기", AMBER, "#FFF0D9"),
    "stale": ("상태 확인", AMBER, "#FFF0D9"),
    "done": ("응답 완료", BLUE, "#E8F0FF"),
    "stopped": ("중단", MUTED, "#EBEFF4"),
}
GROUP = {"active": 1, "running": 1, "waiting": 2, "stale": 2, "done": 3, "stopped": 3}
TABS = {"all": 0, "active": 1, "attention": 2, "done": 3}
PID_FILE = APP_DATA / "dashboard.pid"
SHOW_REQUEST = APP_DATA / "show-request"
STATE_FILE = APP_DATA / "state.json"
TOOLS = {"Bash": "명령을 실행하고 있습니다", "Agent": "하위 에이전트가 작업하고 있습니다",
         "Task": "하위 에이전트가 작업하고 있습니다", "WebFetch": "웹 페이지를 읽고 있습니다",
         "WebSearch": "웹을 검색하고 있습니다", "shell": "명령을 실행하고 있습니다",
         "exec_command": "명령을 실행하고 있습니다"}


URL_KEY = r"Software\Classes\aiworkmonitor"
# Windows toast from the PowerShell that ships with Windows, under PowerShell's own app ID.
# The text arrives in environment variables, so nothing in it is ever read as script.
TOAST = r"""
[void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
$type = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$xml = $type::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$lines = $xml.GetElementsByTagName('text')
[void]$lines.Item(0).AppendChild($xml.CreateTextNode($env:AIWM_TITLE))
[void]$lines.Item(1).AppendChild($xml.CreateTextNode($env:AIWM_BODY))
$toast = [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType = WindowsRuntime]::new($xml)
$type::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show($toast)
"""


def notify(title, body):
    """Show a macOS notification or a Windows toast without waiting for it."""
    if WINDOWS:
        clean = lambda text: str(text).replace("\0", "")[:200]
        env = {**os.environ, "AIWM_TITLE": clean(title), "AIWM_BODY": clean(body)}
        script = base64.b64encode(TOAST.encode("utf-16-le")).decode("ascii")
        try:
            subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                              "-WindowStyle", "Hidden", "-EncodedCommand", script], env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            pass
        return
    if not MAC:
        return
    quote = lambda text: '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'
    try:
        subprocess.Popen(["/usr/bin/osascript", "-e",
                          f"display notification {quote(body)} with title {quote('AI 작업 현황')} subtitle {quote(title)}"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def requested_tab(args):
    """The tab an aiworkmonitor://show?tab=... link asks for: "" without a tab, None without a link."""
    for url in args:
        parts = urlsplit(str(url))
        if parts.scheme == "aiworkmonitor" and (parts.netloc or parts.path.strip("/")) == "show":
            return parse_qs(parts.query).get("tab", [""])[0]
    return None


def register_url():
    """Let other apps open aiworkmonitor:// links on Windows, for the current user only.

    The key is rewritten only when missing or pointing elsewhere, for example after the
    folder moved. pythonw.exe runs the dashboard without a console window.
    """
    import winreg
    python = Path(sys.executable)
    if python.with_name("pythonw.exe").exists():
        python = python.with_name("pythonw.exe")
    command = f'"{python}" "{Path(__file__).resolve()}" "%1"'
    try:
        if winreg.QueryValue(winreg.HKEY_CURRENT_USER, URL_KEY + r"\shell\open\command") == command:
            return False
    except OSError:
        pass
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, URL_KEY) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, "URL:AI Work Monitor")
        winreg.SetValueEx(key, "URL Protocol", 0, winreg.REG_SZ, "")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, URL_KEY + r"\shell\open\command") as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)
    return True


def hand_over(tab):
    """On Windows, pass a link to the dashboard that is already open; True if there is one.

    The running dashboard reads SHOW_REQUEST within a second and switches to the tab;
    this process, which Windows let take the foreground, raises its window meanwhile.
    """
    import ctypes
    user = ctypes.windll.user32
    existing = user.FindWindowW("TkTopLevel", TITLE)
    if not existing:
        return False
    try:
        # Always ask, so a window hidden with the 숨기기 button also comes back.
        SHOW_REQUEST.write_text(tab or "", encoding="utf-8")
    except OSError:
        pass
    user.ShowWindow(existing, 9)  # SW_RESTORE
    user.SetForegroundWindow(existing)
    return True


def elapsed(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}시간 {minutes}분"
    return f"{minutes}분 {seconds:02}초" if minutes else f"{seconds}초"


def watch(results, stop, pins=None):
    monitor = Monitor(sources=Sources(), pins=pins)
    while not stop.is_set():
        try:
            tasks, warning = monitor.poll()
        except FileNotFoundError:
            tasks, warning = None, "AI 도구의 작업 기록을 찾지 못했습니다."
        except Exception as error:
            tasks, warning = None, f"기록 읽기 실패 ({type(error).__name__})"
        results.put((tasks, warning, time.time()))
        stop.wait(2)


class Dashboard:
    def __init__(self, root):
        self.root = root
        # Tk Aqua already supplies logical display points on Retina screens.
        self.scale = 1.0 if MAC else root.winfo_fpixels("1i") / 96
        self.pinned = True
        self.small = False
        self.tab = self.offset = 0
        self.hover = None
        self.editing = False
        self.selected = {}  # Turn fingerprint -> manual, all, or yesterday.
        self.notice = ""
        self.notice_timer = None
        self.tasks = []
        self.hidden = HiddenTasks()
        self.pins = PinnedTasks()  # Tasks kept at the top of the list; self.pinned is the window.
        self.order = TaskOrder()  # Card order the user set by dragging in edit mode.
        self.drag = None  # The card being dragged by its handle in edit mode.
        self.settings = Settings()
        self.seen = None
        self.exported = None
        self.pet = None
        self.window_hidden = False  # Hidden by the 숨기기 button; the pet or the menu brings it back.
        self.menu = tk.Menu(root, tearoff=False)
        self.flash = {}
        self.checked = 0
        self.warning = ""
        self.loading = True
        self.results = queue.SimpleQueue()
        self.stop = threading.Event()
        self.width, self.height = 464, 630
        self.fonts = {}
        self.buttons = []
        self.cards = []
        self.pin_spots = []
        self.delete_spots = []
        self.handle_spots = []
        root.title(TITLE)
        root.configure(bg=BG)
        root.attributes("-topmost", True)
        if MAC:
            # Start pinned above full-screen apps too: the policy must change before
            # the window first appears, and the Space behaviour once it exists.
            macwindow.set_accessory(True)
            root.after(300, lambda: macwindow.float_window(TITLE, self.pinned))
        root.minsize(self.px(380), self.px(310))
        width = self.px(self.width)
        height = min(self.px(self.height), root.winfo_screenheight() - self.px(150))
        root.geometry(f"{width}x{height}+{max(0,root.winfo_screenwidth()-width-self.px(36))}+{self.px(64)}")
        self.icon = tk.PhotoImage(width=32, height=32)
        self.icon.put("#103E43", to=(0,0,32,32))
        for i, h in enumerate((8, 20, 13)):
            self.icon.put("#63E2C4", to=(7+i*7,16-h//2,11+i*7,16+h//2))
        if not MAC:
            root.iconphoto(True, self.icon)
        self.canvas = tk.Canvas(root, bg=BG, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.listing = tk.Canvas(self.canvas, bg=BG, highlightthickness=0)
        self.todos = None
        if WINDOWS:
            from win_todos import TodoPanel
            self.todos = TodoPanel(self)
        self.canvas.bind("<Configure>", self.resize)
        self.canvas.bind("<Button-1>", self.button_click)
        self.canvas.bind("<Motion>", self.button_hover)
        self.listing.bind("<Motion>", self.card_hover)
        self.listing.bind("<Leave>", lambda e: self.set_hover(None))
        self.listing.bind("<Button-1>", self.card_click)
        self.listing.bind("<B1-Motion>", self.drag_move)
        self.listing.bind("<ButtonRelease-1>", self.drag_drop)
        # A deletion can move the next card under the pointer during a double-click.
        self.listing.bind("<Double-Button-1>", lambda e: "break")
        for widget, handler in ((self.canvas, self.tab_menu), (self.listing, self.card_menu)):
            widget.bind("<Button-3>", handler)
            if MAC:
                widget.bind("<Button-2>", handler)
                widget.bind("<Control-Button-1>", handler)
        root.bind("<Command-z>" if MAC else "<Control-z>", lambda e: self.undo())
        root.bind("<Escape>", lambda e: self.toggle_edit() if self.editing else None)
        root.bind("<MouseWheel>", lambda e: self.scroll(-e.delta * (12 if MAC else 0.5)))
        for key, amount in (("Down", 60), ("Up", -60), ("Next", 280), ("Prior", -280), ("Home", -100000)):
            root.bind("<"+key+">", lambda e, d=amount: None if isinstance(e.widget, tk.Entry) else self.scroll(d))
        root.bind("<Control-m>", lambda e: self.toggle_size())
        root.bind("<Command-p>" if MAC else "<Control-p>", lambda e: self.toggle_pin())
        if MAC:
            root.createcommand("tk::mac::Quit", self.close)
            root.createcommand("::tk::mac::LaunchURL", self.open_url)
            root.bind("<Command-w>", lambda e: self.close())
            root.bind("<Command-comma>", lambda e: self.settings_menu(None))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.claim_instance()
        if self.settings["pet"] or MENU:
            self.toggle_pet(True)
        threading.Thread(target=watch, args=(self.results, self.stop, self.pins), daemon=True).start()
        self.tick()

    def close(self):
        self.stop.set()
        try:
            if PID_FILE.read_text().strip() == str(os.getpid()):
                PID_FILE.unlink()
        except (OSError, ValueError):
            pass
        self.root.destroy()

    def claim_instance(self):
        """Let the Mac launcher and other apps find this window instead of opening a second one."""
        try:
            APP_DATA.mkdir(parents=True, exist_ok=True)
            PID_FILE.write_text(str(os.getpid()))
            SHOW_REQUEST.unlink(missing_ok=True)
        except OSError:
            pass

    def status(self, task, now):
        return task.status(now, self.settings.stale)

    def bring_front(self, tab=None):
        """Show the window in front with focus, even when hidden, minimized or behind other windows."""
        withdrawn = self.window_hidden or self.root.state() == "withdrawn"
        self.window_hidden = False
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        if not self.pinned:
            self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()
        if MAC:
            if withdrawn and self.pinned:
                macwindow.float_window(TITLE, True)  # Float over full-screen apps again.
            # Tk cannot activate an app without a Dock icon (pinned), so ask AppKit.
            macwindow.activate(TITLE)
        if tab is not None:
            self.select(tab)

    def can_hide(self):
        """Hide only while the pet or the menu bar (tray) icon can bring the window back."""
        return bool(self.pet and self.pet.reachable())

    def hide_window(self):
        if not self.can_hide():
            place = "메뉴 막대" if MAC else "알림 영역"
            messagebox.showinfo(TITLE, f"펫과 {place} 아이콘이 없어서 창을 숨기면 다시 열 수 없습니다.\n"
                                "창을 숨기지 않았습니다.", parent=self.root)
            return
        self.window_hidden = True
        self.root.withdraw()

    def open_url(self, *urls):
        """Handle aiworkmonitor://show?tab=attention from other apps."""
        tab = requested_tab(urls)
        if tab is not None:
            self.bring_front(TABS.get(tab))

    def check_show_request(self):
        try:
            tab = SHOW_REQUEST.read_text(encoding="utf-8").strip()
            SHOW_REQUEST.unlink()
        except (OSError, ValueError):
            return
        self.bring_front(TABS.get(tab))

    def settings_menu(self, e):
        menu = tk.Menu(self.root, tearoff=False)
        stale = tk.Menu(menu, tearoff=False)
        self.stale_choice = tk.IntVar(value=self.settings["stale_minutes"])
        for minutes in STALE_CHOICES:
            stale.add_radiobutton(label=f"{minutes}분" + (" (기본)" if minutes == 5 else ""), value=minutes,
                                  variable=self.stale_choice, command=lambda m=minutes: self.change("stale_minutes", m))
        stale.add_radiobutton(label="끄기", value=0, variable=self.stale_choice,
                              command=lambda: self.change("stale_minutes", 0))
        menu.add_cascade(label="오래 조용하면 확인 필요로 표시", menu=stale)
        for key, label in (("notify", "상태가 바뀌면 알림 보내기"), ("pet", "바탕화면 펫 보이기"),
                           ("export_titles", "상태 파일에 작업 제목 포함")):
            if key == "notify" and not MENU:
                continue
            var = tk.BooleanVar(value=self.settings[key])
            setattr(self, "var_" + key, var)
            menu.add_checkbutton(label=label, variable=var, command=lambda k=key, v=var: self.change(k, v.get()))
        menu.add_separator()
        if claude_hooks.installed():
            menu.add_command(label="Claude Code 훅 연결 해제", command=lambda: self.hooks(False))
        else:
            menu.add_command(label="Claude Code 훅 연결하기", command=lambda: self.hooks(True))
        x, y = (e.x_root, e.y_root) if e else (self.root.winfo_rootx() + self.px(20), self.root.winfo_rooty() + self.px(50))
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def change(self, key, value):
        try:
            self.settings.set(key, value)
        except OSError:
            messagebox.showerror(TITLE, "설정을 저장하지 못했습니다.", parent=self.root)
            return
        if key == "pet":
            self.toggle_pet(value)
        self.exported = None
        self.render()

    def hooks(self, on):
        if on and not messagebox.askokcancel(
                "Claude Code 훅", "Claude Code 사용자 설정(settings.json)에 이 앱의 훅을 추가합니다.\n"
                "승인 대기와 응답 종료를 정확하게 알 수 있고, 항목을 누르면 실행 중인 창으로 이동합니다.\n"
                "다른 훅은 그대로 두며, 처음 바꿀 때 settings.json의 백업을 만듭니다.\n\n"
                "이미 실행 중인 Claude Code 세션은 다시 시작해야 적용됩니다.", parent=self.root):
            return
        try:
            claude_hooks.install() if on else claude_hooks.uninstall()
        except (OSError, ValueError) as error:
            messagebox.showerror(TITLE, f"Claude Code 설정을 바꾸지 못했습니다.\n{error}", parent=self.root)
            return
        messagebox.showinfo(TITLE, "훅을 연결했습니다." if on else "훅 연결을 해제했습니다.", parent=self.root)

    def toggle_pet(self, on):
        if MENU and self.pet:
            self.pet.show(on)  # The menu bar or tray icon stays; only the pet hides.
            return
        if (on or MENU) and not self.pet:
            from pet import Pet
            config = {"size": self.settings["pet_size"], "bubbles": self.settings["pet_bubbles"],
                      "still": self.settings["pet_still"], "visible": bool(self.settings["pet"])}
            try:
                self.pet = Pet(self.root, lambda: self.bring_front(TABS["attention"] if self.attention() else None),
                               name=self.settings["pet_path"] or None, on_command=self.pet_command, config=config)
            except (IndexError, OSError, ValueError, KeyError, tk.TclError):
                self.pet = None  # The pet's pictures are missing or unreadable; the dashboard still works.
        elif not on and self.pet:
            self.pet.destroy()
            self.pet = None

    def pet_command(self, word, argument):
        """A choice from the menu bar icon (macOS) or the tray icon (Windows)."""
        if word == "dashboard":
            self.bring_front()
        elif word == "settings":
            self.bring_front()
            self.root.after(150, lambda: self.settings_menu(None))
        elif word == "quit":
            self.close()
        elif word == "open":
            self.open_task(argument)
        elif word == "size":
            try:
                size = float(argument)
            except ValueError:
                return
            if size in Settings.PET_SIZES:
                self.change("pet_size", size)
        elif word == "pet":
            self.change("pet_path", argument)
        elif word in ("bubbles", "still", "visible"):
            self.change({"bubbles": "pet_bubbles", "still": "pet_still", "visible": "pet"}[word], argument == "1")
            if word == "visible" and hasattr(self, "var_pet"):
                self.var_pet.set(argument == "1")

    def attention(self):
        now = time.time()
        return any(GROUP[self.status(t, now)] == 2 for t in self.visible())

    def visible(self):
        return [t for t in self.tasks if t.fingerprint not in self.hidden.entries]

    def announce(self, tasks):
        """Tell the user, by notification and the pet, when a task needs them or ends."""
        now = time.time()
        current = {t.key: (self.status(t, now), t) for t in tasks if t.fingerprint not in self.hidden.entries}
        if self.seen is not None:
            for key, (state, task) in current.items():
                before = self.seen.get(key)
                if before == state or before is None and state != "waiting":
                    continue
                name = task.project or task.title
                if state == "waiting":
                    message = "승인이나 답변을 기다리고 있습니다"
                elif state == "stale" and before in ("active", "running"):
                    message = f"{self.settings['stale_minutes']}분 넘게 새 기록이 없습니다"
                elif state == "done" and before in ("active", "running", "waiting", "stale"):
                    message = "응답을 마쳤습니다"
                else:
                    continue
                if self.settings["notify"]:
                    notify(name, message)
                if self.pet:
                    self.pet.say(f"{name}\n{message}", alert=state != "done", done=state == "done")
        self.seen = {key: state for key, (state, _) in current.items()}
        if self.pet and MENU:
            self.pet.tasks(self.summary(current), [
                {"key": key, "title": (task.project or task.title or "")[:40], "state": LABELS[state][0]}
                for key, (state, task) in sorted(current.items(), key=lambda kv: (
                    self.pins.order(kv[0]), GROUP[kv[1][0]], self.order.order(kv[0]), -kv[1][1].last))
                if GROUP[state] < 3])
        if self.pet:
            states = [s for s, _ in current.values()]
            self.pet.mood("alert" if any(GROUP[s] == 2 for s in states)
                          else "busy" if any(GROUP[s] == 1 for s in states) else "idle")

    def export(self):
        """Write a small summary other apps can read; no prompts unless the user allows titles."""
        now = time.time()
        rows = []
        for t in self.visible():
            state = self.status(t, now)
            row = {"id": t.key, "source": t.kind, "project": t.project,
                   "status": state, "group": ("", "active", "attention", "done")[GROUP[state]],
                   "since": round(t.start), "last": round(t.last), "pinned": t.key in self.pins}
            if self.settings["export_titles"]:
                row["title"] = t.title
            rows.append(row)
        rows.sort(key=lambda r: r["id"])
        counts = {g: sum(r["group"] == g for r in rows) for g in ("active", "attention", "done")}
        body = {"version": 1, "counts": counts, "tasks": rows}
        if body == self.exported:
            return
        try:
            APP_DATA.mkdir(parents=True, exist_ok=True)
            temp = STATE_FILE.with_suffix(".tmp")
            temp.write_text(json.dumps({**body, "updated": round(now)}, ensure_ascii=False), encoding="utf-8")
            temp.replace(STATE_FILE)
            self.exported = body
        except OSError:
            pass

    def px(self, x):
        return round(x * self.scale)

    def typeface(self, size, bold):
        key = size, bold
        if key not in self.fonts:
            self.fonts[key] = font.Font(family="Apple SD Gothic Neo" if MAC else "Malgun Gothic", size=-self.px(size),
                                        weight="bold" if bold else "normal")
        return self.fonts[key]

    @lru_cache(maxsize=512)
    def truncate(self, text, size, bold, width):
        f = self.typeface(size, bold)
        if f.measure(text) <= self.px(width):
            return text
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if f.measure(text[:mid] + "…") <= self.px(width):
                lo = mid
            else:
                hi = mid - 1
        return text[:lo] + "…"

    def text(self, c, x, y, text, size=13, color=INK, bold=False, anchor="w", width=None):
        if width is not None:
            text = self.truncate(text, size, bold, width)
        c.create_text(self.px(x), self.px(y), text=text, anchor=anchor, fill=color,
                      font=self.typeface(size, bold))

    def box(self, c, x, y, x2, y2, fill, radius=8, outline=""):
        r = radius
        pts = (x+r,y, x2-r,y, x2,y, x2,y+r, x2,y2-r, x2,y2, x2-r,y2,
               x+r,y2, x,y2, x,y2-r, x,y+r, x,y)
        c.create_polygon(*map(self.px, pts), smooth=True, splinesteps=16,
                         fill=fill, outline=outline, width=self.px(1))

    def dot(self, c, x, y, r, color):
        c.create_oval(*map(self.px,(x-r,y-r,x+r,y+r)), fill=color, outline="")

    def resize(self, event):
        self.width, self.height = event.width / self.scale, event.height / self.scale
        self.render()

    def toggle_pin(self):
        self.pinned = not self.pinned
        self.root.attributes("-topmost", self.pinned)
        if MAC:
            # Also float over full-screen apps; the Dock icon hides while pinned.
            macwindow.float_over_full_screen(self.root, self.pinned)
        self.render()

    def toggle_size(self):
        self.small = not self.small
        if self.small:
            self.editing = False
            self.selected.clear()
            self.root.focus_set()
            self.normal_size = self.root.geometry().split("+")[0].split("-")[0]
            self.root.minsize(self.px(380), self.px(110))
            self.root.maxsize(self.root.winfo_screenwidth(), self.px(110))
            self.root.geometry(f"{self.px(self.width)}x{self.px(110)}")
        else:
            self.root.maxsize(self.root.winfo_screenwidth(), self.root.winfo_screenheight())
            self.root.minsize(self.px(380), self.px(310))
            self.root.geometry(self.normal_size)
        self.render()

    def select(self, tab):
        if self.small:
            self.toggle_size()
        if self.tab != tab:
            self.selected.clear()
        if tab == TODO_TAB:
            self.editing = False
        self.tab, self.offset, self.hover = tab, 0, None
        self.render()
        if self.tab == TODO_TAB:
            self.todos.entry.focus_set()
        else:
            self.root.focus_set()

    def button_at(self, e):
        x, y = e.x / self.scale, e.y / self.scale
        return next((fn for l,t,r,b,fn in self.buttons if l<=x<=r and t<=y<=b), None)

    def button_hover(self, e):
        self.canvas.config(cursor="hand2" if self.button_at(e) else "")

    def button_click(self, e):
        fn = self.button_at(e)
        if fn == "settings":
            self.settings_menu(e)
        elif fn:
            fn()

    def card_at(self, e):
        return next((key for top,bottom,key in self.cards
                     if top <= e.y/self.scale <= bottom and 14 <= e.x/self.scale <= self.width-14), None)

    def set_hover(self, key):
        if key != self.hover:
            self.hover = key
            self.listing.config(cursor="hand2" if key else "")
            self.render()

    def card_hover(self, e):
        self.set_hover(self.card_at(e))

    @staticmethod
    def summary(current):
        counts = {group: sum(GROUP[s] == group for s, _ in current.values()) for group in (1, 2)}
        parts = [f"진행 중 {counts[1]}"] if counts[1] else []
        if counts[2]:
            parts.append(f"확인 필요 {counts[2]}")
        return " · ".join(parts)

    def pin_at(self, e):
        x, y = e.x/self.scale, e.y/self.scale
        return next((key for left,top,right,bottom,key in self.pin_spots if left <= x <= right and top <= y <= bottom), None)

    def delete_at(self, e):
        x, y = e.x/self.scale, e.y/self.scale
        return any(left <= x <= right and top <= y <= bottom for left, top, right, bottom in self.delete_spots)

    def task_at(self, e):
        key = self.card_at(e)
        return next((t for t in self.tasks if t.key == key), None)

    def card_click(self, e):
        if self.editing:
            x, y = e.x/self.scale, e.y/self.scale
            spot = next((s for s in self.handle_spots if s[0] <= x <= s[2] and s[1] <= y <= s[3]), None)
            if spot:
                key, section = spot[4:]
                top = next(top for top, _, card in self.cards if card == key)
                self.drag = {"key": key, "section": section, "grab": y - top, "y": y, "order": None}
                self.render()
                return
            task = self.task_at(e)
            if task:
                fingerprint = task.fingerprint
                if fingerprint in self.selected:
                    del self.selected[fingerprint]
                else:
                    self.selected[fingerprint] = "manual"
                self.render()
            return
        pin = self.pin_at(e)
        if pin:
            self.toggle_task_pin(pin)
            return
        task = self.task_at(e)
        if task is None:
            return
        if self.delete_at(e):
            self.change_hidden([task])
        else:
            self.open_task(task.key)

    def drag_move(self, e):
        if not self.drag:
            return
        y = e.y / self.scale
        self.drag["y"] = y
        listing = self.listing.winfo_height() / self.scale
        if y < 24:
            self.offset = max(0, self.offset - 14)
        elif y > listing - 24:
            self.offset += 14
        self.render()

    def drag_drop(self, e):
        drag, self.drag = self.drag, None
        if not drag:
            return
        order = drag["order"]
        if order == drag.get("start"):
            order = None  # Dropped where it was: keep the automatic order.
        try:
            if order and drag["section"] is None:
                self.pins.reorder(order)
            elif order:
                self.order.arrange(order, {t.key for t in self.tasks})
        except OSError:
            messagebox.showerror(TITLE, "카드 순서를 저장하지 못했습니다.", parent=self.root)
        self.render()

    def toggle_task_pin(self, key):
        try:
            self.pins.toggle(key)
        except OSError:
            messagebox.showerror(TITLE, "고정 상태를 저장하지 못했습니다.", parent=self.root)
            return
        self.render()

    def open_task(self, key):
        if key and key.startswith("claude:"):
            task = next((t for t in self.tasks if t.key == key), None)
            origin, cwd, title = (task.origin, task.cwd, task.title) if task else ({}, "", "")
            def jump():
                try:
                    done = opener.open_session(origin, cwd, title=title)
                except Exception:
                    done = False
                if not done:
                    self.root.after(0, lambda: self.claude_resume(key))
            threading.Thread(target=jump, daemon=True).start()
            return
        if key and THREAD.fullmatch(key):
            try:
                url = "codex://threads/" + key
                if MAC:
                    subprocess.run(["/usr/bin/open", url], check=True, timeout=5)
                else:
                    os.startfile(url)
                self.flash.pop(key, None)
            except (OSError, subprocess.SubprocessError):
                messagebox.showerror(TITLE, "대화를 열 수 없습니다. Codex 앱의 설치 상태를 확인하세요.", parent=self.root)
            return
        if key and ":" in key:  # Other tools' keys look like "cursor:<id>" (sources.py).
            task = next((t for t in self.tasks if t.key == key), None)
            if task is not None:
                self.open_other(task)

    def open_other(self, task):
        """Orca pane, editor folder or app for tools other than Codex and Claude Code."""
        name = SOURCES.get(task.kind, (task.kind,))[0]
        def jump():
            try:
                done = bool(task.origin) and opener.open_session(task.origin, task.cwd, title=task.title)
            except Exception:
                done = False
            if not done:
                self.root.after(0, lambda: messagebox.showinfo(
                    TITLE, f"이 작업의 화면으로 바로 이동할 수 없습니다.\n{name}에서 작업을 확인하세요.", parent=self.root))
        threading.Thread(target=jump, daemon=True).start()

    def copy_resume(self, key):
        self.root.clipboard_clear()
        self.root.clipboard_append("claude --resume " + key.removeprefix("claude:"))

    def claude_resume(self, key):
        session = key.removeprefix("claude:")
        if THREAD.fullmatch(session) and messagebox.askokcancel(
                "Claude Code", "대화를 이어서 작업할 명령을 복사할까요?\n"
                "원래 프로젝트의 터미널에 붙여넣어 실행할 수 있습니다.\n\n"
                f"claude --resume {session}", parent=self.root):
            self.root.clipboard_clear()
            self.root.clipboard_append("claude --resume " + session)

    def card_menu(self, e):
        if self.editing:
            return
        task = self.task_at(e)
        if task is None:
            return
        self.menu.delete(0, "end")
        self.menu.add_command(label="고정 해제" if task.key in self.pins else "위에 고정",
                              command=lambda: self.toggle_task_pin(task.key))
        self.menu.add_command(label="목록에서 삭제", command=lambda: self.change_hidden([task]))
        if task.claude:
            self.menu.add_command(label="이어서 작업할 명령 복사", command=lambda: self.copy_resume(task.key))
        self.show_menu(e)

    def tab_menu(self, e):
        if e.y / self.scale < 50:
            self.settings_menu(e)
            return
        left, top, right, bottom = self.finished_bounds
        if self.editing or not (left <= e.x/self.scale <= right and top <= e.y/self.scale <= bottom):
            return
        # Keep the menu count and the deletion target fixed while new events arrive.
        finished = [task for task in self.finished if task.key not in self.pins]
        self.menu.delete(0, "end")
        self.menu.add_command(label=f"종료 목록 모두 삭제 ({len(finished)}건)",
                              state="normal" if finished else "disabled",
                              command=lambda: self.change_hidden(finished))
        self.show_menu(e)

    def show_menu(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def toggle_edit(self):
        self.editing = not self.editing
        self.drag = None
        self.selected.clear()
        self.hover = None
        self.render()

    def sync_selection(self, rows, today):
        # Keep the original selection across refreshes, never adding newly arrived turns.
        available, eligible, yesterday = set(), set(), set()
        previous_day = today - timedelta(days=1)
        for task, state in rows:
            key = task.fingerprint
            available.add(key)
            if task.key in self.pins or GROUP[state] == 1:
                continue
            eligible.add(key)
            if date.fromtimestamp(task.last) == previous_day:
                yesterday.add(key)
        valid = {"manual": available, "all": eligible, "yesterday": yesterday}
        self.selected = {key: mode for key, mode in self.selected.items() if key in valid[mode]}
        return eligible, yesterday

    def select_many(self, keys, mode):
        if mode == "yesterday":
            self.selected = dict.fromkeys(keys, mode)
        elif keys <= self.selected.keys():
            self.selected.clear()
        else:
            self.selected.update(dict.fromkeys(keys, mode))
        self.render()

    def delete_selected(self):
        now = time.time()
        rows = [(t, self.status(t, now)) for t in self.visible()]
        rows = [(t, s) for t, s in rows if not self.tab or GROUP[s] == self.tab]
        self.sync_selection(rows, date.fromtimestamp(now))
        tasks = [t for t, _ in rows if t.fingerprint in self.selected]
        if tasks:
            self.change_hidden(tasks)
        else:
            self.render()

    def clear_notice(self):
        self.notice = ""
        self.notice_timer = None
        self.render()

    def undo(self):
        if self.tab == TODO_TAB and not self.small:
            self.todos.undo()
            return
        task = self.hidden.last_hidden(self.tasks)
        if task:
            self.change_hidden([task], restore=True)

    def change_hidden(self, tasks, restore=False):
        try:
            if restore:
                self.hidden.restore(tasks[0])
            else:
                self.hidden.hide_many(tasks)
        except OSError:
            messagebox.showerror(TITLE, "목록 변경 사항을 저장하지 못했습니다.", parent=self.root)
            return
        for task in tasks:
            self.flash.pop(task.key, None)
        if self.notice_timer is not None:
            self.root.after_cancel(self.notice_timer)
        self.notice = "" if restore else f"{len(tasks)}개 항목을 삭제했습니다."
        self.notice_timer = self.root.after(2000, self.clear_notice) if self.notice else None
        if not restore:
            self.editing = False
            self.selected.clear()
        self.hover = None
        self.listing.config(cursor="")
        self.render()

    def scroll(self, delta):
        if not self.small:
            if self.tab == TODO_TAB:
                self.todos.scroll(delta)
                return
            self.offset = max(0, self.offset + delta)
            self.hover = None
            self.render()

    def tick(self):
        while not self.results.empty():
            tasks, self.warning, self.checked = self.results.get()
            self.loading = False
            if tasks is not None:
                old = {t.key: t.state for t in self.tasks}
                for task in tasks:
                    if old.get(task.key) == "active" and task.state == "done" and task.fingerprint not in self.hidden.entries:
                        self.flash[task.key] = time.time() + 60
                self.tasks = tasks
                self.announce(tasks)
                self.export()
        self.flash = {k:v for k,v in self.flash.items() if v > time.time()}
        self.check_show_request()
        if self.window_hidden and not self.can_hide():
            self.bring_front()  # The pet and the menu are gone, so nothing else could show the window.
        self.render()
        self.root.after(300 if self.loading else 1000, self.tick)

    def render(self):
        now = time.time()
        today = date.fromtimestamp(now)
        c, w, h = self.canvas, self.width, self.height
        c.delete("all")
        self.buttons.clear()
        rows = [(task, self.status(task, now)) for task in self.visible()]
        self.finished = [t for t,s in rows if GROUP[s] == 3]
        counts = [len(rows)] + [sum(GROUP[s] == i for _,s in rows) for i in (1,2,3)]
        self.box(c, 16, 14, 48, 46, "#103E43", 9)
        for i, bar in enumerate((8, 18, 12)):
            self.box(c, 23+i*7, 30-bar/2, 27+i*7, 30+bar/2, "#63E2C4", 2)
        self.buttons.append((16, 14, 128, 46, "settings"))
        self.text(c, 58, 29, "AI 작업", 19, INK, True)
        color = AMBER if self.warning else (MUTED if self.loading else TEAL)
        self.dot(c, 133, 31, 4, color)
        header = ((w-184, 46, "숨기기", self.hide_window, False),
                  (w-133, 52, "고정 중" if self.pinned else "창 고정", self.toggle_pin, self.pinned),
                  (w-76, 60, "펼치기" if self.small else "작게 보기", self.toggle_size, False))
        if self.editing:
            header = ((w-96, 80, "편집 완료", self.toggle_edit, True),)
        elif not self.small and self.tab != TODO_TAB:
            header = ((w-231, 42, "편집", self.toggle_edit, False),) + header
        if header[0][0] >= 192:
            self.text(c, 143, 30, "확인 필요" if self.warning else ("연결 중" if self.loading else "실시간"),
                      12, color, True, width=header[0][0]-149)
        for x, width, label, action, on in header:
            self.box(c, x, 14, x+width, 46, "#D7EEE9" if on else PAPER, 8, "" if on else LINE)
            self.text(c, x+width/2, 30, label, 12, TEAL if on else MUTED, True, "center")
            self.buttons.append((x,14,x+width,46,action))
        self.box(c, 15, 58, w-15, 99, "#E3E9F0", 10)
        todo_width = min(114, (w-36)*0.25) if self.todos else 0
        step = (w-36-todo_width)/4
        for i, label in enumerate(("전체", "진행 중", "확인 필요", "종료")):
            x = 18 + step*i
            if i == self.tab:
                self.box(c, x, 61, x+step, 96, PAPER, 8, LINE)
            color = (INK,TEAL,AMBER,BLUE)[i] if counts[i] or i == self.tab else MUTED
            if i == 3:
                self.finished_bounds = (x,58,x+step,99)
                if self.flash:
                    self.dot(c,x+step-8,68,3,BLUE)
            count = "·" if self.loading else str(counts[i])
            size = 11 if step < 74 else (12 if step < 90 else 13)
            if self.typeface(size,True).measure(f"{label} {count}") > self.px(step-6):
                self.text(c,x+step/2,70,label,11,color,True,"center")
                self.text(c,x+step/2,86,count,11,color,True,"center")
            else:
                self.text(c, x+step/2, 78, f"{label} {count}", size, color, True, "center")
            self.buttons.append((x,58,x+step,99,lambda index=i: self.select(index)))
        if self.todos:
            start, end = w-18-todo_width, w-18
            if self.tab == TODO_TAB:
                self.box(c,start,61,end,96,PAPER,8,LINE)
            self.text(c,(start+end)/2,78,"오늘의 할 일",12 if w<440 else 13,TEAL,True,"center")
            self.buttons.append((start,58,end,99,lambda: self.select(TODO_TAB)))
            if self.tab == TODO_TAB and not self.small:
                self.listing.place_forget()
                self.todos.show(w,h)
                return
            self.todos.hide()
        if self.small or not self.editing:
            self.drag = None
        if self.small:
            self.listing.place_forget()
            return
        rows = [(t,s) for t,s in rows if not self.tab or GROUP[s]==self.tab]
        top, footer_height = (146, 54) if self.editing else (106, 41)
        height = max(1, h-top-footer_height)
        self.listing.place(x=0, y=self.px(top), width=self.px(w), height=self.px(height))
        if self.editing:
            self.draw_edit_controls(rows, today)
        self.draw_rows(rows, height, now, today)
        if self.editing:
            return
        update = time.strftime("%H:%M:%S", time.localtime(self.checked))
        footer = self.notice or self.warning or ("기록을 읽고 있습니다." if self.loading else f"최근 24시간  ·  {update} 갱신")
        self.text(c, 17, h-20, footer, 12, TEAL if self.notice else AMBER if self.warning else MUTED, width=w-34)

    def checkbox(self, c, x, y, checked, partial=False, enabled=True):
        fill = TEAL if checked or partial else PAPER
        self.box(c, x-9, y-9, x+9, y+9, fill, 5, "" if checked or partial else "#8798AB" if enabled else LINE)
        if checked or partial:
            points = (x-5,y, x-1,y+4, x+5,y-4) if checked else (x-5,y, x+5,y)
            c.create_line(*map(self.px, points), fill=PAPER, width=self.px(2))

    def draw_edit_controls(self, rows, today):
        c, w, h = self.canvas, self.width, self.height
        eligible, yesterday = self.sync_selection(rows, today)
        checked = bool(eligible) and eligible <= self.selected.keys()
        self.checkbox(c, 37, 124, checked, bool(eligible & self.selected.keys()), bool(eligible))
        self.text(c, 55, 124, "전체 선택", 13, INK if eligible else MUTED, True)
        if eligible:
            self.buttons.append((15,105,120,143,lambda: self.select_many(eligible, "all")))
        self.box(c, w-155, 107, w-15, 141, PAPER if yesterday else BG, 8, LINE)
        self.text(c, w-85, 124, f"어제 항목 선택 ({len(yesterday)})", 12, BLUE if yesterday else MUTED, True, "center")
        if yesterday:
            self.buttons.append((w-155,107,w-15,141,lambda: self.select_many(yesterday, "yesterday")))
        self.text(c, 17, h-27, f"{len(self.selected)}개 선택됨", 14, TEAL if self.selected else MUTED, True)
        self.text(c, 112, h-27, "고정·진행 중은 개별 선택", 11, MUTED, width=w-244)
        self.box(c, w-115, h-45, w-15, h-9, "#C43843" if self.selected else "#E3E9F0", 9)
        self.text(c, w-65, h-27, "선택 삭제", 13, PAPER if self.selected else MUTED, True, "center")
        if self.selected:
            self.buttons.append((w-115,h-45,w-15,h-9,self.delete_selected))

    def draw_rows(self, rows, height, now, today):
        c, w = self.listing, self.width
        c.delete("all")
        self.cards.clear()
        self.pin_spots.clear()
        self.delete_spots.clear()
        self.handle_spots.clear()
        if not rows:
            self.offset = 0
            msg = ("최근 24시간 내 작업이 없습니다.", "진행 중인 작업이 없습니다.",
                   "확인이 필요한 작업이 없습니다.", "최근에 종료된 작업이 없습니다.")[self.tab]
            if self.loading:
                msg = "작업을 불러오고 있습니다."
            elif not self.tab and self.hidden.last_hidden(self.tasks):
                msg = "모든 작업을 목록에서 삭제했습니다."
            self.text(c,w/2,height/2,self.warning or msg,14,MUTED,True,"center")
            return

        def section(row):
            task = row[0]
            return None if task.key in self.pins else date.fromtimestamp(task.last)

        def card_height(state):
            return 106 if GROUP[state] != 3 else 79

        def sort_key(row):
            task, state = row
            day = date.fromtimestamp(task.last)
            stamp = task.start if state == "active" else task.last
            return self.pins.order(task.key), -day.toordinal(), self.order.order(task.key), GROUP[state], -stamp

        rows.sort(key=sort_key)
        groups = [(day, list(items)) for day, items in groupby(rows, section)]
        headings = {None: "고정", today: "오늘", today - timedelta(days=1): "어제"}
        total = 28 * len(groups) + sum(card_height(s) + 9 for _,s in rows) - 9
        self.offset = min(self.offset, max(0, total-height))
        y = -self.offset
        drag = self.drag
        lifted = None
        for day, items in groups:
            if drag and day == drag["section"] and any(t.key == drag["key"] for t, _ in items):
                # Slot the dragged card where its middle now is; the rest of the section closes up.
                lifted = next(row for row in items if row[0].key == drag["key"])
                others = [row for row in items if row is not lifted]
                middle = drag["y"] - drag["grab"] + card_height(lifted[1]) / 2
                index, top = 0, y + 28
                for row in others:
                    bottom = top + card_height(row[1])
                    if (top + bottom) / 2 < middle:
                        index += 1
                    top = bottom + 9
                drag.setdefault("start", [t.key for t, _ in items])
                items = others[:index] + [lifted] + others[index:]
                drag["order"] = [t.key for t, _ in items]
            if y >= height:
                break
            if y+28 > 0:
                name = headings.get(day) or day.strftime("%m월 %d일")
                title = f"{name}  {len(items)}건"
                self.text(c, 17, y+12, title, 12, RED if day is None else MUTED, True)
                left = 28 + self.typeface(12, True).measure(title) / self.scale
                c.create_line(*map(self.px, (left, y+12, w-16, y+12)), fill=LINE)
            y += 28
            for task, state in items:
                if y >= height:
                    break
                bottom = y + card_height(state)
                if bottom > 0:
                    self.cards.append((y, bottom, task.key))
                    if lifted and task.key == lifted[0].key:
                        self.box(c, 15, y+1, w-15, bottom-1, BG, 12, "#B3C0CF")  # The slot it will drop into.
                    else:
                        self.draw_card(c, task, state, now, y, bottom, day)
                y = bottom + 9
        if lifted:
            top = drag["y"] - drag["grab"]
            self.box(c, 18, top+5, w-12, top+card_height(lifted[1])+4, "#C9D3DE", 12)
            self.draw_card(c, *lifted, now, top, top + card_height(lifted[1]), drag["section"])
        if total > height:
            thumb = max(24,height*height/total)
            top = (height-thumb)*self.offset/(total-height)
            self.box(c,w-9,top,w-5,top+thumb,"#B3C0CF",2)

    # A push pin standing upright around (0, 0): cap, body, flared collar, then the needle.
    PIN = ((-3.4,-7.5), (3.4,-7.5), (3.4,-6), (2.1,-6), (2.1,-1.2), (4.8,1.8), (-4.8,1.8), (-2.1,-1.2), (-2.1,-6), (-3.4,-6))

    def draw_pin(self, c, x, y, on, hover):
        """The push pin tilted 45 degrees, head to the upper right; red and filled when pinned."""
        color = RED if on else ("#8798AB" if hover else "#A9B6C4")
        turn = lambda u, v: (self.px(x + (u - v) * 0.7071), self.px(y + (u + v) * 0.7071))
        c.create_line(*turn(0, 1.8), *turn(0, 8), fill=color, width=max(1, self.px(1.4)), capstyle="round")
        points = [n for u, v in self.PIN for n in turn(u, v)]
        c.create_polygon(*points, fill=color if on else "", outline=color, width=max(1, self.px(1.3)), joinstyle="round")

    def draw_handle(self, c, x, y, color):
        """Three short lines a card is dragged by in edit mode."""
        for dy in (-5, 0, 5):
            c.create_line(*map(self.px, (x-7, y+dy, x+7, y+dy)), fill=color, width=max(1, self.px(2)), capstyle="round")

    def draw_card(self, c, task, state, now, y, bottom, section=None):
        w = self.width
        label, color, tint = LABELS[state]
        new = state=="done" and task.key in self.flash
        highlight = self.hover == task.key or new
        selected = task.fingerprint in self.selected
        dragged = bool(self.drag and self.drag["key"] == task.key)
        fill = "#EAF8F5" if selected else "#F9FCFF" if highlight or dragged else PAPER
        self.box(c,15,y+1,w-15,bottom-1,fill,12,TEAL if selected or dragged else color if highlight else LINE)
        pinned = task.key in self.pins
        if pinned:
            self.box(c,17,y+14,21,bottom-14,RED,2)
        inset = 30 if self.editing else 0
        if self.editing:
            self.checkbox(c, 37, y+24, selected)
        self.box(c,29+inset,y+13,105+inset,y+36,tint,7)
        self.text(c,67+inset,y+24,label,12,color,True,"center")
        source, tone = SOURCES.get(task.kind, (task.kind, MUTED))
        x = 115 + inset + self.typeface(12, True).measure(source) / self.scale + 10
        self.text(c,115+inset,y+24,source,12,tone,True)
        if state == "active":
            stamp = elapsed(now-task.start) + " 경과"
        elif state == "running":
            stamp = elapsed(now-task.run_started) + "째"
        elif state in ("waiting", "stale"):
            stamp = elapsed(now-task.last) + " 전"
        else:
            fmt = "%m/%d %H:%M" if pinned and date.fromtimestamp(now) != date.fromtimestamp(task.last) else "%H:%M"
            stamp = "방금 완료" if new else time.strftime(fmt, time.localtime(task.last))
        # The pin sits just left of the time, so the project name gives way at narrow widths.
        pin = w - 30 - self.typeface(12, new).measure(stamp) / self.scale - 16
        if pin-x > 26:
            self.text(c,x,y+24,task.project,12,MUTED,width=pin-x-14)
        if not self.editing or pinned:
            self.draw_pin(c, pin, y+24, pinned, self.hover == task.key)
        if not self.editing:
            self.pin_spots.append((pin-12, y+11, pin+12, y+37, task.key))
        else:
            middle = (y + bottom) / 2
            self.draw_handle(c, w-36, middle, TEAL if dragged else "#8798AB")
            self.handle_spots.append((w-56, middle-18, w-15, middle+18, task.key, section))
        self.text(c,w-30,y+24,stamp,12,color if new else MUTED,new,"e")
        self.text(c,30+inset,y+55,task.title,16,INK,True,width=w-(120 if self.editing else 114))
        if not self.editing:
            left, top, right, lower = w-72, y+42, w-25, y+67
            self.box(c, left, top, right, lower, PAPER, 6, LINE)
            self.text(c, (left+right)/2, (top+lower)/2, "삭제", 11, MUTED, True, "center")
            self.delete_spots.append((left, top, right, lower))
        if state == "active":
            note = task.note or "요청을 처리하고 있습니다."
        elif state == "running":
            tool = task.run_tool
            note = TOOLS.get(tool, f"{tool or '도구'} 실행 중입니다") + ". 끝나면 자동으로 이어집니다."
        elif state == "waiting":
            note = "대화에서 질문이나 승인 요청을 확인해 주세요."
        elif state == "stale":
            minutes = self.settings["stale_minutes"]
            note = f"{minutes}분 이상 새 기록이 없습니다. 대화에서 상태를 확인하세요."
        else:
            return
        self.text(c,30+inset,y+82,note,13,MUTED if state in ("active", "running") else AMBER,width=w-61-inset)


def main():
    tab = requested_tab(sys.argv[1:])
    if WINDOWS:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
        if hand_over(tab):
            return
        try:
            register_url()
        except OSError:
            pass  # Links stay unavailable; everything else works.
    app = tk.Tk()
    dashboard = Dashboard(app)
    if dashboard.todos and "--todos" in sys.argv:
        dashboard.select(TODO_TAB)
    if tab is not None:
        dashboard.open_url(*sys.argv[1:])
    app.mainloop()


if __name__ == "__main__":
    main()
