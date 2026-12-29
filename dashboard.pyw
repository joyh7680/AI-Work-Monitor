"""Codex and Claude Code task monitor for Windows and macOS."""
import base64
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import font, messagebox
from datetime import date, timedelta
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import claude_hooks
import desktop
import macwindow
import opener
import updates
from monitor import APP_DATA, STALE_CHOICES, HiddenTasks, Monitor, PinnedTasks, Settings, TaskOrder, THREAD
from sources import LABELS as SOURCES, Sources

TITLE = "AI 작업 현황 | Codex · Claude Code"
MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
MENU = MAC or WINDOWS  # A menu bar or tray icon carries the pet's controls and the task list.
TODO_TAB = -1
BG = PAPER = "#FFFFFF"
INK = "#1C1C1E"
# Malgun Gothic renders thin, so Windows greys go one step darker.
MUTED = "#6B6B70" if WINDOWS else "#7A7A80"
FAINT = "#6B6B70" if WINDOWS else "#8A8A8F"
LINE, EDGE, HOVER = "#ECEBE7", "#DDDCD7", "#F6F5F1"
TEAL, MINT, AMBER, BLUE = "#1F7A5C", "#EDF5F1", "#C26410", "#2D5BA8"
WARN = "#9A4A06"  # Warning notes, darker than the amber dot.
RED = "#B3261E"  # Pinned section and deleting.
PIN = "#D93A3A"
ICON = "#6B6B70"
UNDO = ("⌘Z" if MAC else "Ctrl+Z") + " 마지막 삭제 되돌리기"
LABELS = {
    "active": ("진행 중", TEAL),
    "running": ("실행 중", BLUE),
    "waiting": ("입력 대기", AMBER),
    "stale": ("상태 확인", AMBER),
    "done": ("응답 완료", "#A3A3A8"),
    "stopped": ("중단", "#6B6B70"),
}
GROUP = {"active": 1, "running": 1, "waiting": 2, "stale": 2, "done": 3, "stopped": 3}
SMALL, TABS_TOP, TABS_BOTTOM = 52, 56, 96  # Small bar height; the tab row under the header.
BANNER = 44  # A suggestion above the list: connect the hook, or a new version.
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


def watch_updates(found, stop, wanted):
    """Look for a new version now and once a day, while the setting is on."""
    due = 0
    while not stop.is_set():
        if not wanted():
            due = 0  # Look right away once it is turned on.
        elif time.time() >= due:
            tag = updates.check()
            if tag:
                found.put(tag)
            due = time.time() + (300 if tag is None else 24 * 3600)  # Soon again without a connection.
        stop.wait(20)


def gear():
    """Outline of a six-toothed wheel on the 16px icon grid."""
    points = []
    for tooth in range(6):
        for angle, radius in ((-19, 4.9), (-13, 7.1), (13, 7.1), (19, 4.9)):
            turn = math.radians(tooth * 60 + 30 + angle)
            points.append((round(8 + radius*math.cos(turn), 2), round(8 + radius*math.sin(turn), 2)))
    hub = [(round(8 + 2.2*math.cos(math.radians(a)), 2), round(8 + 2.2*math.sin(math.radians(a)), 2))
           for a in range(0, 361, 30)]
    return tuple(points + points[:1]), tuple(hub)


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
        self.updates = queue.SimpleQueue()
        self.update = None  # Tag of a newer release.
        self.dismissed = None  # The release whose suggestion was closed.
        self.finished_at = {}  # Task key -> when it last ended, to tell a repeating check from a result.
        self.hook_tip = False  # Suggest connecting the Claude Code hook; main() decides.
        self.placed = None  # Window position of the last second, saved once it stays the same.
        self.stop = threading.Event()
        self.width, self.height = 484 if WINDOWS else 464, 630  # Malgun Gothic runs wider.
        self.fonts = {}
        self.icon_images = {}
        self.buttons = []
        self.tips = []  # Names shown under the icon buttons on hover.
        self.tip = None
        self.cards = []
        self.pin_spots = []
        self.delete_spots = []
        self.open_spots = []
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
        root.geometry(self.saved_place() or
                      f"{width}x{height}+{max(0,root.winfo_screenwidth()-width-self.px(36))}+{self.px(64)}")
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
        if MAC or WINDOWS:
            from todos import TodoPanel
            self.todos = TodoPanel(self)
        self.canvas.bind("<Configure>", self.resize)
        self.canvas.bind("<Button-1>", self.button_click)
        self.canvas.bind("<Motion>", self.button_hover)
        self.canvas.bind("<Leave>", lambda e: self.set_tip(None))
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
        # Tk 9 reports a Mac wheel in steps of 120 like Windows, and touchpads through an event of their own.
        root.bind("<MouseWheel>", lambda e: self.scroll(-e.delta * (12 if MAC and tk.TkVersion < 9 else 0.5)))
        if MAC and tk.TkVersion >= 9:
            from mac_entry import touchpad_delta
            root.bind("<TouchpadScroll>", lambda e: self.scroll(-touchpad_delta(e)))
        for key, amount in (("Down", 60), ("Up", -60), ("Next", 280), ("Prior", -280), ("Home", -100000)):
            root.bind("<"+key+">", lambda e, d=amount: None if isinstance(e.widget, (tk.Entry, tk.Text)) else self.scroll(d))
        root.bind("<Control-m>", lambda e: self.toggle_size())
        root.bind("<Command-p>" if MAC else "<Control-p>", lambda e: self.toggle_pin())
        if MAC:
            root.createcommand("tk::mac::Quit", self.close)
            root.createcommand("::tk::mac::LaunchURL", self.open_url)
            root.bind("<Command-w>", lambda e: self.close())
            root.bind("<Command-comma>", lambda e: self.settings_menu(None))
            root.bind("<Command-Key>", self.korean_shortcut)
            root.bind("<Control-Key>", lambda e: self.korean_shortcut(e, {"m": self.toggle_size}))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.claim_instance()
        if self.settings["pet"] or MENU:
            self.toggle_pet(True)
        threading.Thread(target=watch, args=(self.results, self.stop, self.pins), daemon=True).start()
        self.tick()

    def saved_place(self):
        """Where the window was last time, if that is still on a screen."""
        match = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", str(self.settings["window"]))
        if not match:
            return None
        w, h, x, y = map(int, match.groups())
        w, h = max(w, self.px(380)), max(h, self.px(310))
        # The middle of the title bar must be reachable.
        return f"{w}x{h}+{x}+{y}" if desktop.on_screen(x + w/2, y + self.px(12)) else None

    def remember_place(self):
        """Called every second: save the place once the user stopped moving or resizing the window."""
        if self.window_hidden or self.root.state() != "normal":
            return
        place = self.root.geometry()
        if self.small:
            place = self.normal_size + place[place.index("+"):]
        if place == self.placed and place != self.settings["window"]:
            try:
                self.settings.set("window", place)
            except OSError:
                pass
        self.placed = place

    def korean_shortcut(self, e, actions=None):
        from mac_entry import korean_shortcut
        actions = actions or {"z": self.undo, "p": self.toggle_pin, "w": self.close,
                              ",": lambda: self.settings_menu(None)}
        action = actions.get(korean_shortcut(e))
        if action:
            action()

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

    def quiet(self, task):
        """How long without a record made this task worth a look; running tool calls get an hour."""
        return "1시간" if task.running else f"{self.settings['stale_minutes']}분"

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
                           ("export_titles", "상태 파일에 작업 제목 포함"), ("update_check", "새 버전 알리기")):
            if key == "notify" and not MENU:
                continue
            var = tk.BooleanVar(value=self.settings[key])
            setattr(self, "var_" + key, var)
            menu.add_checkbutton(label=label, variable=var, command=lambda k=key, v=var: self.change(k, v.get()))
        if MENU:
            self.var_login = tk.BooleanVar(value=desktop.starts_at_login())
            menu.add_checkbutton(label="로그인할 때 자동으로 실행", variable=self.var_login,
                                 command=lambda: self.set_login(self.var_login.get()))
        menu.add_separator()
        if self.update:
            menu.add_command(label=f"새 버전 {self.update} 설치 방법", command=self.show_update)
        if claude_hooks.installed():
            menu.add_command(label="Claude Code 훅 연결 해제", command=lambda: self.hooks(False))
        else:
            menu.add_command(label="Claude Code 훅 연결하기", command=lambda: self.hooks(True))
        menu.add_separator()
        menu.add_command(label=f"버전 {updates.VERSION}", state="disabled")
        x, y = (e.x_root, e.y_root) if e else (self.root.winfo_rootx() + self.px(20), self.root.winfo_rooty() + self.px(50))
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def set_login(self, on):
        try:
            desktop.start_at_login(on)
        except OSError:
            messagebox.showerror(TITLE, "자동 실행 설정을 바꾸지 못했습니다.", parent=self.root)

    def show_update(self):
        command = updates.install_command(self.update)
        if not command:  # Run from a folder or set up by the installer: let the user pick the file.
            webbrowser.open(updates.PAGE)
            return
        place = "터미널" if MAC else "PowerShell"
        if messagebox.askokcancel(TITLE, f"새 버전 {self.update}이 나왔습니다. (지금 버전 {updates.VERSION})\n\n"
                                  f"설치 명령을 복사할까요? {place}에 붙여 넣으면 앱을 새 버전으로 바꾸고 다시 엽니다.",
                                  parent=self.root):
            self.root.clipboard_clear()
            self.root.clipboard_append(command)

    def dismiss_update(self):
        self.dismissed, self.update = self.update, None  # Suggested again the next time the app starts.
        self.render()

    def dismiss_hook_tip(self):
        self.hook_tip = False
        self.change("hook_tip", False)

    def banner(self):
        """The one suggestion to show above the list, as text, button, action and dismissal."""
        if self.tab == TODO_TAB or self.editing or self.small:
            return None
        if self.hook_tip:
            return ("훅을 연결하면 승인 대기를 정확히 알려 줍니다.", "연결", lambda: self.hooks(True), self.dismiss_hook_tip)
        if self.update and self.settings["update_check"]:
            return f"새 버전 {self.update}이 나왔습니다.", "업데이트", self.show_update, self.dismiss_update
        return None

    def draw_banner(self, text, label, action, dismiss):
        c, w, top = self.canvas, self.width, TABS_BOTTOM + 1
        mid = top + BANNER/2
        c.create_rectangle(0, self.px(top), self.px(w), self.px(top+BANNER), fill=MINT, outline="")
        width = self.typeface(12, True).measure(label) / self.scale + 22
        left = w - 42 - width
        self.text(c, 20, mid, text, 12.5, INK, width=left-30)
        self.box(c, left, mid-13, left+width, mid+13, TEAL, 7)
        self.text(c, left+width/2, mid, label, 12, PAPER, True, "center")
        c.create_line(*map(self.px, (w-28, mid-4, w-20, mid+4)), fill=MUTED, width=self.px(1.5))
        c.create_line(*map(self.px, (w-28, mid+4, w-20, mid-4)), fill=MUTED, width=self.px(1.5))
        self.buttons.append((left, mid-13, left+width, mid+13, action))
        self.buttons.append((w-36, mid-14, w-10, mid+14, dismiss))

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
        self.hook_tip = False
        self.render()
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
                if state == "done":
                    ended, self.finished_at[key] = self.finished_at.get(key, 0), now
                    if task.resumed and task.last - task.start < 60 and now - ended < 600:
                        continue  # A session that checks on something every minute would never stop talking.
                name = task.project or task.title
                if state == "waiting":
                    message = "승인이나 답변을 기다리고 있습니다"
                elif state == "stale" and before in ("active", "running"):
                    message = f"{self.quiet(task)} 넘게 새 기록이 없습니다"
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
            self.root.minsize(self.px(380), self.px(SMALL))
            self.root.maxsize(self.root.winfo_screenwidth(), self.px(SMALL))
            self.root.geometry(f"{self.px(self.width)}x{self.px(SMALL)}")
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
        x, y = e.x / self.scale, e.y / self.scale
        self.set_tip(next((name for l,t,r,b,name in self.tips if l<=x<=r and t<=y<=b), None))

    def set_tip(self, name):
        if name != self.tip:
            self.tip = name
            self.render()

    def button_click(self, e):
        fn = self.button_at(e)
        if fn == "settings":
            self.settings_menu(e)
        elif fn:
            fn()

    def card_at(self, e):
        return next((key for top,bottom,key in self.cards
                     if top <= e.y/self.scale <= bottom and 0 <= e.x/self.scale <= self.width), None)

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
        self.set_hover(self.card_at(e))  # Lays out the row's pin, 열기 and 삭제 under the pointer.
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
        self.menu.add_command(label="작업 열기", command=lambda: self.open_task(task.key))
        self.menu.add_command(label="고정 해제" if task.key in self.pins else "위에 고정",
                              command=lambda: self.toggle_task_pin(task.key))
        if task.claude:
            self.menu.add_command(label="이어서 작업할 명령 복사", command=lambda: self.copy_resume(task.key))
        self.menu.add_separator()
        self.menu.add_command(label="목록에서 삭제", foreground=RED, command=lambda: self.change_hidden([task]))
        self.show_menu(e)

    def tab_menu(self, e):
        left, top, right, bottom = self.finished_bounds
        inside = left <= e.x/self.scale <= right and top <= e.y/self.scale <= bottom
        if not inside and (self.small or e.y / self.scale < TABS_TOP):
            self.settings_menu(e)
            return
        if self.editing or not inside:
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
        while not self.updates.empty():
            tag = self.updates.get()
            self.update = None if tag == self.dismissed else tag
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
        self.remember_place()
        if self.window_hidden and not self.can_hide():
            self.bring_front()  # The pet and the menu are gone, so nothing else could show the window.
        self.render()
        self.root.after(300 if self.loading else 1000, self.tick)

    def render(self):
        self.paint()
        self.draw_tip()

    def paint(self):
        now = time.time()
        today = date.fromtimestamp(now)
        c, w, h = self.canvas, self.width, self.height
        c.delete("all")
        self.buttons.clear()
        self.tips.clear()
        rows = [(task, self.status(task, now)) for task in self.visible()]
        self.finished = [t for t,s in rows if GROUP[s] == 3]
        counts = [len(rows)] + [sum(GROUP[s] == i for _,s in rows) for i in (1,2,3)]
        if self.small or not self.editing:
            self.drag = None
        if self.small:
            if self.todos:
                self.todos.hide()
            self.listing.place_forget()
            self.draw_small(counts)
            return
        self.draw_header()
        self.draw_tabs(counts)
        if self.todos:
            if self.tab == TODO_TAB:
                self.listing.place_forget()
                self.todos.show(w,h)
                return
            self.todos.hide()
        rows = [(t,s) for t,s in rows if not self.tab or GROUP[s]==self.tab]
        top, footer_height = (TABS_BOTTOM+44, 62) if self.editing else (TABS_BOTTOM, 38)
        banner = self.banner()
        if banner:
            self.draw_banner(*banner)
            top += BANNER
        height = max(1, h-top-footer_height)
        self.listing.place(x=0, y=self.px(top+1), width=self.px(w), height=self.px(height-1))
        if self.editing:
            self.draw_edit_controls(rows, today)
        self.draw_rows(rows, height-1, now, today)
        if self.editing:
            return
        c.create_line(0, self.px(h-38), self.px(w), self.px(h-38), fill=LINE)
        update = time.strftime("%H:%M:%S", time.localtime(self.checked))
        footer = self.notice or self.warning or ("기록을 읽고 있습니다." if self.loading else f"최근 24시간 · {update} 갱신")
        hint = self.typeface(11.5, False).measure(UNDO) / self.scale
        self.text(c, w-20, h-19, UNDO, 11.5, FAINT, anchor="e")
        self.text(c, 20, h-19, footer, 11.5, TEAL if self.notice else WARN if self.warning else MUTED,
                  bool(self.notice), width=w-52-hint)

    def draw_header(self):
        c, w = self.canvas, self.width
        if self.editing:
            self.text(c, 20, 32, "작업 편집", 18, INK, True)
            self.box(c, w-72, 16, w-14, 48, MINT, 8)
            self.text(c, w-43, 32, "완료", 13, TEAL, True, "center")
            self.buttons.append((w-72, 16, w-14, 48, self.toggle_edit))
            return
        self.text(c, 20, 32, "AI 작업", 18, INK, True)
        title = 20 + self.typeface(18, True).measure("AI 작업") / self.scale
        self.buttons.append((14, 12, title+4, 52, "settings"))
        icons = [("설정", "settings", "gear", False)]
        if self.tab != TODO_TAB:
            icons.append(("편집", self.toggle_edit, "edit", False))
        icons += [("숨기기", self.hide_window, "hide", False),
                  ("창 고정 켜짐" if self.pinned else "창 고정", self.toggle_pin, "window", self.pinned),
                  ("작게 보기", self.toggle_size, "shrink", False)]
        x = first = w - 14 - 32*len(icons) + 4
        for name, action, kind, on in icons:
            self.icon_button(c, x, 18, name, action, kind, on)
            x += 32
        color = AMBER if self.warning else (FAINT if self.loading else TEAL)
        self.dot(c, title+14, 33, 3, color)
        if first - title > 40:
            self.text(c, title+21, 32, "확인 필요" if self.warning else ("연결 중" if self.loading else "실시간"),
                      12, color, True, width=first-title-29)

    # 16px line icons centered in 28px targets, with 4px between targets.
    ICONS = {
        "gear": gear(),
        "edit": (((2,14),(3,10),(10.8,2.2),(12,1.8),(13,2.3),(13.7,3),(14.2,4),(13.8,5.2),(6,13),(2,14)),
                 ((9,4),(12,7))),
        "hide": (((2,2),(14,14)), ((4.5,4.5),(2.5,6),(1,8),(2.5,10),(4.5,11.5),(6.2,12.3),
                   (8,12.5),(9.8,12.3),(11.5,11.5)), ((7,3.6),(8,3.5),(9.8,3.7),(11.5,4.5),(13.5,6),(15,8),(13.5,10)),
                 ((6,6.5),(5.6,8),(6.3,9.7),(8,10.4),(9.5,10))),
        "window": (((6,12),(3.5,12),(2.2,11.7),(1.3,10.8),(1,9.5),(1,4.5),(1.3,3.2),(2.2,2.3),
                    (3.5,2),(10.5,2),(11.8,2.3),(12.7,3.2),(13,4.5),(13,6)),
                   ((10.5,9),(13.5,9),(14.6,9.4),(15,10.5),(15,12.5),(14.6,13.6),(13.5,14),
                    (10.5,14),(9.4,13.6),(9,12.5),(9,10.5),(9.4,9.4),(10.5,9))),
        "shrink": (((2,10),(6,10),(6,14)), ((14,6),(10,6),(10,2)), ((10,6),(14,2)), ((2,14),(6,10))),
        "expand": (((10,2),(14,2),(14,6)), ((6,14),(2,14),(2,10)), ((14,2),(9,7)), ((2,14),(7,9))),
    }

    def icon_button(self, c, x, y, name, action, kind, on):
        color = TEAL if on else ICON
        if self.tip == name:
            color = "#103E43" if on else INK
        # SVG keeps fractional strokes smooth on Windows. A Mac canvas already draws at the full
        # resolution of a Retina screen, where a 16px picture would look soft.
        if tk.TkVersion >= 9 and not MAC:
            size = self.px(16)
            key = kind, color, size
            if key not in self.icon_images:
                paths = "".join("M" + " ".join(f"{u},{v}" for u, v in path) for path in self.ICONS[kind])
                svg = (f'<svg width="{size}" height="{size}" viewBox="0 0 16 16">'
                       f'<path d="{paths}" fill="none" stroke="{color}" stroke-width="1.5" '
                       'stroke-linecap="round" stroke-linejoin="round"/></svg>')
                self.icon_images[key] = tk.PhotoImage(master=c, data=svg, format="svg")
            c.create_image(self.px(x+14), self.px(y+14), image=self.icon_images[key])
        else:
            for path in self.ICONS[kind]:
                points = [n * self.scale for u, v in path for n in (x+6+u, y+6+v)]
                c.create_line(*points, fill=color, width=1.5*self.scale, capstyle="round", joinstyle="round")
        bounds = (x, y, x+28, y+28)
        self.buttons.append(bounds + (action,))
        self.tips.append(bounds + (name,))

    def draw_tip(self):
        """The hovered icon button's name in a small dark label, since an icon alone can be unclear."""
        spot = next((s for s in self.tips if s[4] == self.tip), None)
        if spot is None:
            return
        c, (left, top, right, bottom, name) = self.canvas, spot
        width = self.typeface(11.5, True).measure(name) / self.scale + 16
        if self.small:  # Below would fall outside the one-line window, so it goes left of the icons.
            x1, y1 = min(t[0] for t in self.tips) - 6 - width, (top + bottom) / 2 - 11
        else:
            x1, y1 = min(max(6, (left + right - width) / 2), self.width - 6 - width), bottom + 6
        self.box(c, x1, y1, x1+width, y1+22, "#2B2B2E", 6)
        self.text(c, x1+width/2, y1+11, name, 11.5, PAPER, True, "center")

    def draw_tabs(self, counts):
        c, w = self.canvas, self.width
        todo = "오늘의 할 일" if self.todos else None
        for size in (13.5, 12.5, 11.5):
            parts = []
            for i, name in enumerate(("전체", "진행 중", "확인 필요", "종료")):
                count = " " + ("·" if self.loading else str(counts[i]))
                parts.append((name, count, self.typeface(size, i == self.tab).measure(name) / self.scale,
                              self.typeface(size, False).measure(count) / self.scale))
            todo_width = self.typeface(size, self.tab == TODO_TAB).measure(todo) / self.scale + 16 if todo else 0
            gap = min(20, (w - 40 - todo_width - sum(p[2] + p[3] for p in parts)) / 3)
            if gap >= 10:
                break
        mid = (TABS_TOP + TABS_BOTTOM) / 2
        c.create_line(0, self.px(TABS_BOTTOM), self.px(w), self.px(TABS_BOTTOM), fill=LINE)
        x = 20
        for i, (name, count, name_width, count_width) in enumerate(parts):
            active = i == self.tab
            self.text(c, x, mid, name, size, INK if active else "#6B6B70", active)
            self.text(c, x+name_width, mid, count, size, AMBER if i == 2 and counts[2] and not self.loading else "#9A9AA0")
            end = x + name_width + count_width
            if active:
                c.create_rectangle(*map(self.px, (x, TABS_BOTTOM-2, end, TABS_BOTTOM)), fill=INK, outline="")
            bounds = (x - gap/2, TABS_TOP, end + gap/2, TABS_BOTTOM)
            if i == 3:
                self.finished_bounds = bounds
                if self.flash:
                    self.dot(c, end+5, mid-7, 3, BLUE)
            self.buttons.append(bounds + (lambda index=i: self.select(index),))
            x = end + gap
        if todo:
            start, active = w - 20 - todo_width + 16, self.tab == TODO_TAB
            self.text(c, start, mid, todo, size, TEAL, active)
            if active:
                c.create_rectangle(*map(self.px, (start, TABS_BOTTOM-2, w-20, TABS_BOTTOM)), fill=TEAL, outline="")
            self.buttons.append((max(start-8, x-gap/2), TABS_TOP, w-12, TABS_BOTTOM, lambda: self.select(TODO_TAB)))

    def draw_small(self, counts):
        """The one-line bar: counts that open their tab, then hide, window pin and expand."""
        c, w, mid = self.canvas, self.width, SMALL / 2
        x = 18
        for tab, word, dot, color, bold in ((1, "진행", BLUE, INK, True), (2, "확인", AMBER, WARN, True),
                                            (3, "종료", "#B5B5BA", "#6B6B70", False)):
            label = f"{word} {'·' if self.loading else counts[tab]}"
            width = self.typeface(13, bold).measure(label) / self.scale
            self.dot(c, x+4, mid, 4, AMBER if tab == 1 and self.warning else dot)
            self.text(c, x+14, mid, label, 13, color, bold)
            bounds = (x-6, 8, x+20+width, SMALL-8)
            self.buttons.append(bounds + (lambda t=tab: self.select(t),))
            if tab == 3:
                self.finished_bounds = bounds
            x += 28 + width
        icons = (("숨기기", self.hide_window, "hide", False),
                 ("창 고정 켜짐" if self.pinned else "창 고정", self.toggle_pin, "window", self.pinned),
                 ("펼치기", self.toggle_size, "expand", False))
        for i, (name, action, kind, on) in enumerate(icons):
            self.icon_button(c, w - 10 - 32*(3-i) + 4, mid-14, name, action, kind, on)

    def checkbox(self, c, x, y, checked, partial=False, enabled=True):
        fill = TEAL if checked or partial else PAPER
        self.box(c, x-8, y-8, x+8, y+8, fill, 4, "" if checked or partial else "#B5B5BA" if enabled else LINE)
        if checked:
            c.create_line(*map(self.px, (x-4.5, y, x-1.5, y+3, x+4.5, y-3.5)), fill=PAPER,
                          width=max(1, self.px(2)), capstyle="round", joinstyle="round")
        elif partial:
            c.create_line(*map(self.px, (x-4, y, x+4, y)), fill=PAPER, width=max(1, self.px(2)), capstyle="round")

    def draw_edit_controls(self, rows, today):
        c, w, h = self.canvas, self.width, self.height
        top = TABS_BOTTOM
        eligible, yesterday = self.sync_selection(rows, today)
        checked = bool(eligible) and eligible <= self.selected.keys()
        self.checkbox(c, 28, top+22, checked, bool(eligible & self.selected.keys()), bool(eligible))
        self.text(c, 46, top+22, "전체 선택", 13, INK if eligible else FAINT, True)
        if eligible:
            self.buttons.append((14, top+4, 52+self.typeface(13, True).measure("전체 선택")/self.scale, top+40,
                                 lambda: self.select_many(eligible, "all")))
        label = f"어제 항목 {len(yesterday)}개 선택"
        width = self.typeface(12, True).measure(label) / self.scale + 22
        self.box(c, w-16-width, top+8, w-16, top+36, PAPER if yesterday else HOVER, 14, EDGE)
        self.text(c, w-16-width/2, top+22, label, 12, BLUE if yesterday else FAINT, True, "center")
        if yesterday:
            self.buttons.append((w-16-width, top+8, w-16, top+36, lambda: self.select_many(yesterday, "yesterday")))
        c.create_line(0, self.px(top+44), self.px(w), self.px(top+44), fill=LINE)
        c.create_line(0, self.px(h-62), self.px(w), self.px(h-62), fill=LINE)
        self.text(c, 20, h-41, f"{len(self.selected)}개 선택됨", 14, INK if self.selected else FAINT, True)
        self.text(c, 20, h-21, "고정한 작업과 진행 중인 작업은 직접 선택하세요.", 11.5, MUTED, width=w-138)
        self.box(c, w-110, h-49, w-14, h-13, RED if self.selected else LINE, 9)
        self.text(c, w-62, h-31, "선택 삭제", 13.5, PAPER if self.selected else FAINT, True, "center")
        if self.selected:
            self.buttons.append((w-110, h-49, w-14, h-13, self.delete_selected))

    def row_height(self, state):
        return 60 if self.editing or GROUP[state] == 3 else 78

    def draw_rows(self, rows, height, now, today):
        c, w = self.listing, self.width
        c.delete("all")
        self.cards.clear()
        self.pin_spots.clear()
        self.delete_spots.clear()
        self.open_spots.clear()
        self.handle_spots.clear()
        if not rows:
            self.offset = 0
            msg = ("최근 24시간 내 작업이 없습니다.", "진행 중인 작업이 없습니다.",
                   "확인이 필요한 작업이 없습니다.", "최근에 종료된 작업이 없습니다.")[self.tab]
            if self.loading:
                msg = "작업을 불러오고 있습니다."
            elif not self.tab and self.hidden.last_hidden(self.tasks):
                msg = "모든 작업을 목록에서 삭제했습니다."
            self.text(c, w/2, height/2, self.warning or msg, 13.5, WARN if self.warning else FAINT, False,
                      "center", width=w-40)
            return

        def section(row):
            task = row[0]
            return None if task.key in self.pins else date.fromtimestamp(task.last)

        def sort_key(row):
            task, state = row
            day = date.fromtimestamp(task.last)
            stamp = task.start if state == "active" else task.last
            return self.pins.order(task.key), -day.toordinal(), self.order.order(task.key), GROUP[state], -stamp

        head = 34
        rows.sort(key=sort_key)
        groups = [(day, list(items)) for day, items in groupby(rows, section)]
        headings = {None: "고정", today: "오늘", today - timedelta(days=1): "어제"}
        total = head * len(groups) + sum(self.row_height(s) for _,s in rows) + 8
        self.offset = min(self.offset, max(0, total-height))
        y = -self.offset
        drag = self.drag
        lifted = None
        for day, items in groups:
            if drag and day == drag["section"] and any(t.key == drag["key"] for t, _ in items):
                # Slot the dragged row where its middle now is; the rest of the section closes up.
                lifted = next(row for row in items if row[0].key == drag["key"])
                others = [row for row in items if row is not lifted]
                middle = drag["y"] - drag["grab"] + self.row_height(lifted[1]) / 2
                index, top = 0, y + head
                for row in others:
                    bottom = top + self.row_height(row[1])
                    if (top + bottom) / 2 < middle:
                        index += 1
                    top = bottom
                drag.setdefault("start", [t.key for t, _ in items])
                items = others[:index] + [lifted] + others[index:]
                drag["order"] = [t.key for t, _ in items]
            if y >= height:
                break
            if y+head > 0:
                name = headings.get(day) or day.strftime("%m월 %d일")
                self.text(c, 20, y+23, f"{name}  {len(items)}", 11.5, RED if day is None else FAINT, True)
            y += head
            for task, state in items:
                if y >= height:
                    break
                bottom = y + self.row_height(state)
                if bottom > 0:
                    self.cards.append((y, bottom, task.key))
                    if lifted and task.key == lifted[0].key:
                        self.box(c, 8, y+2, w-8, bottom-2, HOVER, 8)  # The slot it will drop into.
                    else:
                        self.draw_card(c, task, state, now, y, bottom, day)
                y = bottom
        if lifted:
            top = drag["y"] - drag["grab"]
            bottom = top + self.row_height(lifted[1])
            self.box(c, 10, top+3, w-6, bottom+3, "#E4E3DE", 10)
            self.box(c, 8, top, w-8, bottom, PAPER, 10, EDGE)
            self.draw_card(c, *lifted, now, top, bottom, drag["section"], True)
        if total > height:
            thumb = max(24,height*height/total)
            top = (height-thumb)*self.offset/(total-height)
            self.box(c,w-6,top,w-3,top+thumb,"#D5D4CF",1.5)

    # A push pin standing upright around (0, 0): cap, body, flared collar, then the needle.
    PIN = ((-3.4,-7.5), (3.4,-7.5), (3.4,-6), (2.1,-6), (2.1,-1.2), (4.8,1.8), (-4.8,1.8), (-2.1,-1.2), (-2.1,-6), (-3.4,-6))

    def draw_pin(self, c, x, y, on, hover):
        """The push pin tilted 45 degrees, head to the upper right; red and filled when pinned."""
        color = PIN if on else ("#8A8A8F" if hover else "#C4C4C8")
        turn = lambda u, v: (self.px(x + (u - v) * 0.7071), self.px(y + (u + v) * 0.7071))
        c.create_line(*turn(0, 1.8), *turn(0, 8), fill=color, width=max(1, self.px(1.4)), capstyle="round")
        points = [n for u, v in self.PIN for n in turn(u, v)]
        c.create_polygon(*points, fill=color if on else "", outline=color, width=max(1, self.px(1.3)), joinstyle="round")

    def draw_handle(self, c, x, y, color):
        """Six dots a row is dragged by in edit mode."""
        for dx in (-3, 3):
            for dy in (-6, 0, 6):
                self.dot(c, x+dx, y+dy, 1.6, color)

    def meta(self, c, x, y, parts, right):
        """Status, source and project on one line, the later parts giving way first."""
        for i, (text, color, bold) in enumerate(p for p in parts if p[0]):
            if i:
                text = "  ·  " + text
            if right - x < 24:
                return
            self.text(c, x, y, text, 12, color, bold, width=right-x)
            x += self.typeface(12, bold).measure(text) / self.scale

    def draw_card(self, c, task, state, now, y, bottom, section=None, lifted=False):
        w = self.width
        label, color = LABELS[state]
        new = state=="done" and task.key in self.flash
        selected = task.fingerprint in self.selected
        hovered = self.hover == task.key and not self.editing and not lifted
        pinned = task.key in self.pins
        if not lifted and (selected or hovered or new):
            fill = "#F1F7F4" if selected else HOVER if hovered else "#F2F5FB"
            c.create_rectangle(0, self.px(y), self.px(w), self.px(bottom), fill=fill, outline="")
        if state == "active":
            stamp = elapsed(now-task.start) + " 경과"
        elif state == "running":
            stamp = elapsed(now-task.run_started) + "째"
        elif state in ("waiting", "stale"):
            stamp = elapsed(now-task.last) + " 전"
        else:
            fmt = "%m/%d %H:%M" if pinned and date.fromtimestamp(now) != date.fromtimestamp(task.last) else "%H:%M"
            stamp = "방금 완료" if new else time.strftime(fmt, time.localtime(task.last))
        source = SOURCES.get(task.kind, (task.kind,))[0]
        if self.editing:
            middle = (y + bottom) / 2
            dragged = bool(self.drag and self.drag["key"] == task.key)
            self.checkbox(c, 28, middle, selected)
            self.text(c, 50, middle-10, task.title, 14.5, INK, True, width=w-104)
            self.meta(c, 50, middle+11, ((label, color, True), (task.project, MUTED, False), (stamp, MUTED, False)), w-54)
            self.draw_handle(c, w-28, middle, TEAL if dragged else "#A8A8AD")
            self.handle_spots.append((w-52, middle-20, w-4, middle+20, task.key, section))
            return
        self.dot(c, 24, y+21, 4, color)
        # The right column holds the time, or 열기 and 삭제 on the hovered row; the pin stays beside it.
        stamp_width = self.typeface(12, new).measure(stamp) / self.scale
        buttons = [(word, self.typeface(12, False).measure(word) / self.scale + 18) for word in ("열기", "삭제")]
        column = max(stamp_width, sum(b for _, b in buttons) + 4)
        text_right = w - 16 - column - 30
        pin = w - 16 - (sum(b for _, b in buttons) + 4 if hovered else stamp_width) - 14
        self.draw_pin(c, pin, y+20, pinned, hovered)
        self.pin_spots.append((pin-12, y+7, pin+12, y+33, task.key))
        if hovered:
            right = w - 16
            for word, width in reversed(buttons):
                left = right - width
                self.box(c, left, y+9, right, y+33, PAPER, 6, EDGE)
                self.text(c, (left+right)/2, y+21, word, 12, RED if word == "삭제" else "#3A3A3E", False, "center")
                (self.delete_spots if word == "삭제" else self.open_spots).append((left, y+9, right, y+33))
                right = left - 4
        else:
            self.text(c, w-16, y+20, stamp, 12, BLUE if new else FAINT, new, "e")
        self.text(c, 42, y+20, task.title, 14.5, INK, True, width=text_right-42)
        self.meta(c, 42, y+40, ((label, color, True), (source, MUTED, False), (task.project, MUTED, False)), text_right)
        if state == "active":
            note = task.note or "요청을 처리하고 있습니다."
        elif state == "running":
            tool = task.run_tool
            note = TOOLS.get(tool, f"{tool or '도구'} 실행 중입니다") + ". 끝나면 자동으로 이어집니다."
        elif state == "waiting":
            note = "대화에서 질문이나 승인 요청을 확인해 주세요."
        elif state == "stale":
            note = f"{self.quiet(task)} 이상 새 기록이 없습니다. 대화에서 상태를 확인하세요."
        else:
            return
        self.text(c, 42, y+59, note, 12, MUTED if state in ("active", "running") else WARN, width=w-58)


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
    for refresh in (claude_hooks.refresh, desktop.refresh_login):
        try:
            refresh()
        except Exception:
            pass  # Neither may keep the dashboard from starting.
    app = tk.Tk()
    dashboard = Dashboard(app)
    dashboard.hook_tip = (dashboard.settings["hook_tip"] and claude_hooks.CLAUDE_HOME.is_dir()
                          and not claude_hooks.installed())
    threading.Thread(target=watch_updates, args=(dashboard.updates, dashboard.stop,
                                                 lambda: dashboard.settings["update_check"]), daemon=True).start()
    if dashboard.todos and "--todos" in sys.argv:
        dashboard.select(TODO_TAB)
    if tab is not None:
        dashboard.open_url(*sys.argv[1:])
    app.mainloop()


if __name__ == "__main__":
    main()
