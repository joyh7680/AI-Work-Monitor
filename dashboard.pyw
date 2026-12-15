"""Codex and Claude Code task monitor for Windows and macOS."""
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import font, messagebox
from functools import lru_cache

from monitor import HiddenTasks, Monitor, THREAD

TITLE = "AI 작업 현황 | Codex · Claude Code"
MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
TODO_TAB = -1
UNDO_KEY = "⌘Z" if MAC else "Ctrl+Z"
BG, PAPER, INK, MUTED = "#F1F4F8", "#FFFFFF", "#172439", "#5C6C80"
LINE, TEAL, AMBER, BLUE = "#DDE5ED", "#007968", "#A64E0E", "#285AB1"
LABELS = {
    "active": ("진행 중", TEAL, "#DDF6EF"),
    "waiting": ("입력 대기", AMBER, "#FFF0D9"),
    "stale": ("상태 확인", AMBER, "#FFF0D9"),
    "done": ("응답 완료", BLUE, "#E8F0FF"),
    "stopped": ("중단", MUTED, "#EBEFF4"),
}
GROUP = {"active": 1, "waiting": 2, "stale": 2, "done": 3, "stopped": 3}


def elapsed(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}시간 {minutes}분"
    return f"{minutes}분 {seconds:02}초" if minutes else f"{seconds}초"


def watch(results, stop):
    monitor = Monitor()
    while not stop.is_set():
        try:
            tasks, warning = monitor.poll()
        except FileNotFoundError:
            tasks, warning = None, "Codex와 Claude Code의 기록을 찾지 못했습니다."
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
        self.tasks = []
        self.hidden = HiddenTasks()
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
        root.title(TITLE)
        root.configure(bg=BG)
        root.attributes("-topmost", True)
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
        for widget, handler in ((self.canvas, self.tab_menu), (self.listing, self.card_menu)):
            widget.bind("<Button-3>", handler)
            if MAC:
                widget.bind("<Button-2>", handler)
                widget.bind("<Control-Button-1>", handler)
        root.bind("<Command-z>" if MAC else "<Control-z>", lambda e: self.undo())
        root.bind("<MouseWheel>", lambda e: self.scroll(-e.delta * (12 if MAC else 0.5)))
        for key, amount in (("Down", 60), ("Up", -60), ("Next", 280), ("Prior", -280), ("Home", -100000)):
            root.bind("<"+key+">", lambda e, d=amount: None if isinstance(e.widget, tk.Entry) else self.scroll(d))
        root.bind("<Control-m>", lambda e: self.toggle_size())
        root.bind("<Command-p>" if MAC else "<Control-p>", lambda e: self.toggle_pin())
        if MAC:
            root.createcommand("tk::mac::Quit", self.close)
            root.bind("<Command-w>", lambda e: self.close())
        root.protocol("WM_DELETE_WINDOW", self.close)
        threading.Thread(target=watch, args=(self.results, self.stop), daemon=True).start()
        self.tick()

    def close(self):
        self.stop.set()
        self.root.destroy()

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
        self.render()

    def toggle_size(self):
        self.small = not self.small
        if self.small:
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
        if fn:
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

    def card_click(self, e):
        key = self.card_at(e)
        if key and key.startswith("claude:"):
            self.claude_resume(key)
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

    def claude_resume(self, key):
        session = key.removeprefix("claude:")
        if THREAD.fullmatch(session) and messagebox.askokcancel(
                "Claude Code", "대화를 이어서 작업할 명령을 복사할까요?\n"
                "원래 프로젝트의 터미널에 붙여넣어 실행할 수 있습니다.\n\n"
                f"claude --resume {session}", parent=self.root):
            self.root.clipboard_clear()
            self.root.clipboard_append("claude --resume " + session)

    def card_menu(self, e):
        key = self.card_at(e)
        task = next((t for t in self.tasks if t.key == key), None)
        if task is None:
            return
        self.menu.delete(0, "end")
        self.menu.add_command(label="목록에서 삭제", command=lambda: self.change_hidden([task]))
        self.show_menu(e)

    def tab_menu(self, e):
        left, top, right, bottom = self.finished_bounds
        if not (left <= e.x/self.scale <= right and top <= e.y/self.scale <= bottom):
            return
        # Keep the menu count and the deletion target fixed while new events arrive.
        finished = self.finished
        self.menu.delete(0, "end")
        self.menu.add_command(label=f"종료 목록 모두 삭제 ({len(finished)}건)",
                              state="normal" if finished else "disabled",
                              command=lambda: self.change_hidden(finished))
        self.show_menu(e)

    def show_menu(self, e):
        if self.hidden.last_hidden(self.tasks):
            self.menu.add_command(label="삭제 실행 취소", accelerator="Command-Z" if MAC else UNDO_KEY, command=self.undo_hidden)
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def undo(self):
        if self.tab == TODO_TAB and not self.small:
            self.todos.undo()
            return
        self.undo_hidden()

    def undo_hidden(self):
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
        self.flash = {k:v for k,v in self.flash.items() if v > time.time()}
        self.render()
        self.root.after(300 if self.loading else 1000, self.tick)

    def render(self):
        now = time.time()
        c, w, h = self.canvas, self.width, self.height
        c.delete("all")
        self.buttons.clear()
        rows = [(task, task.status(now)) for task in self.tasks if task.fingerprint not in self.hidden.entries]
        self.finished = [t for t,s in rows if GROUP[s] == 3]
        rows.sort(key=lambda pair: (GROUP[pair[1]], -pair[0].start if pair[1]=="active" else -pair[0].last))
        counts = [len(rows)] + [sum(GROUP[s] == i for _,s in rows) for i in (1,2,3)]
        self.box(c, 16, 14, 48, 46, "#103E43", 9)
        for i, bar in enumerate((8, 18, 12)):
            self.box(c, 23+i*7, 30-bar/2, 27+i*7, 30+bar/2, "#63E2C4", 2)
        self.text(c, 58, 29, "AI 작업", 19, INK, True)
        color = AMBER if self.warning else (MUTED if self.loading else TEAL)
        self.dot(c, 133, 31, 4, color)
        self.text(c, 143, 30, "확인 필요" if self.warning else ("연결 중" if self.loading else "실시간"), 12, color, True)
        for x, label, action, on in (
            (w-165, "고정 중" if self.pinned else "창 고정", self.toggle_pin, self.pinned),
            (w-87, "펼치기" if self.small else "작게 보기", self.toggle_size, False)):
            self.box(c, x, 14, x+71, 46, "#D7EEE9" if on else PAPER, 8, "" if on else LINE)
            self.text(c, x+35, 30, label, 12, TEAL if on else MUTED, True, "center")
            self.buttons.append((x,14,x+71,46,action))
        self.box(c, 15, 58, w-15, 99, "#E3E9F0", 10)
        start = 18
        if self.todos:
            end = start + min(114, (w-36)*0.25)
            if self.tab == TODO_TAB:
                self.box(c,start,61,end,96,PAPER,8,LINE)
            self.text(c,(start+end)/2,78,"오늘의 할 일",12 if w<440 else 13,TEAL,True,"center")
            self.buttons.append((start,58,end,99,lambda: self.select(TODO_TAB)))
            start = end
        step = (w-18-start)/4
        for i, label in enumerate(("전체", "진행 중", "확인 필요", "종료")):
            x = start + step*i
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
            if self.tab == TODO_TAB and not self.small:
                self.listing.place_forget()
                self.todos.show(w,h)
                return
            self.todos.hide()
        if self.small:
            self.listing.place_forget()
            return
        height = max(1, h-151)
        self.listing.place(x=0, y=self.px(110), width=self.px(w), height=self.px(height))
        rows = [(t,s) for t,s in rows if not self.tab or GROUP[s]==self.tab]
        self.draw_rows(rows, height, now)
        update = time.strftime("%H:%M:%S", time.localtime(self.checked))
        footer = self.warning or ("기록을 읽고 있습니다." if self.loading else f"최근 24시간  ·  {update} 갱신")
        self.text(c, 17, h-20, footer, 12, AMBER if self.warning else MUTED, width=w-146)
        if self.hidden.last_hidden(self.tasks):
            self.box(c,w-144,h-34,w-15,h-6,"#E3ECFF",7)
            self.text(c,w-80,h-20,"삭제 취소  " + UNDO_KEY,12,BLUE,True,"center")
            self.buttons.append((w-144,h-34,w-15,h-6,self.undo))
        else:
            self.text(c, w-17, h-20, "우클릭으로 목록 삭제", 12, MUTED, anchor="e")

    def draw_rows(self, rows, height, now):
        c, w = self.listing, self.width
        c.delete("all")
        self.cards.clear()
        if not rows:
            msg = ("최근 24시간 내 작업이 없습니다.", "진행 중인 작업이 없습니다.",
                   "확인이 필요한 작업이 없습니다.", "최근에 종료된 작업이 없습니다.")[self.tab]
            if self.loading:
                msg = "작업을 불러오고 있습니다."
            elif not self.tab and self.hidden.last_hidden(self.tasks):
                msg = "모든 작업을 목록에서 삭제했습니다."
            self.text(c,w/2,height/2,self.warning or msg,14,MUTED,True,"center")
            return
        sizes = [115 if GROUP[s] != 3 else 88 for _,s in rows]
        total = sum(sizes) - 9
        self.offset = min(self.offset, max(0, total-height))
        y = -self.offset
        for (task, state), size in zip(rows, sizes):
            if y >= height:
                break
            bottom = y+size-9
            if bottom > 0:
                self.cards.append((y, bottom, task.key))
                self.draw_card(c, task, state, now, y, bottom)
            y += size
        if total > height:
            thumb = max(24,height*height/total)
            top = (height-thumb)*self.offset/(total-height)
            self.box(c,w-9,top,w-5,top+thumb,"#B3C0CF",2)

    def draw_card(self, c, task, state, now, y, bottom):
        w = self.width
        label, color, tint = LABELS[state]
        new = state=="done" and task.key in self.flash
        highlight = self.hover == task.key or new
        self.box(c,15,y+1,w-15,bottom-1,"#F9FCFF" if highlight else PAPER,12,color if highlight else LINE)
        self.box(c,29,y+13,105,y+36,tint,7)
        self.text(c,67,y+24,label,12,color,True,"center")
        source = "Claude Code" if task.claude else "Codex"
        x = 115 + (85 if task.claude else 49)
        self.text(c,115,y+24,source,12,"#A14D26" if task.claude else "#24695E",True)
        self.text(c,x,y+24,task.project,12,MUTED,width=max(0,w-x-143))
        if state == "active":
            stamp = elapsed(now-task.start) + " 경과"
        elif state in ("waiting", "stale"):
            stamp = elapsed(now-task.last) + " 전"
        else:
            fmt = "%H:%M" if time.localtime(now)[:3] == time.localtime(task.last)[:3] else "어제 %H:%M"
            stamp = "방금 완료" if new else time.strftime(fmt, time.localtime(task.last))
        self.text(c,w-30,y+24,stamp,12,color if new else MUTED,new,"e")
        self.text(c,30,y+55,task.title,16,INK,True,width=w-90)
        self.text(c,w-30,y+54,"›",21,color if highlight else "#8798AB",False,"e")
        if state == "active":
            note = task.note or "요청을 처리하고 있습니다."
        elif state == "waiting":
            note = "대화에서 질문이나 승인 요청을 확인해 주세요."
        elif state == "stale":
            note = "5분 이상 새 기록이 없습니다. 대화에서 상태를 확인하세요."
        else:
            return
        self.text(c,30,y+82,note,13,MUTED if state=="active" else AMBER,width=w-61)


def main():
    if WINDOWS:
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
        existing = ctypes.windll.user32.FindWindowW("TkTopLevel", TITLE)
        if existing:
            ctypes.windll.user32.ShowWindow(existing, 9)
            ctypes.windll.user32.SetForegroundWindow(existing)
            return
    app = tk.Tk()
    dashboard = Dashboard(app)
    if dashboard.todos and "--todos" in sys.argv:
        dashboard.select(TODO_TAB)
    app.mainloop()


if __name__ == "__main__":
    main()
