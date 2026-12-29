"""The day's checklist, stored separately from AI sessions."""
from datetime import date, timedelta
import json
import sys
import tkinter as tk
from tkinter import messagebox, simpledialog

from monitor import PREFERENCES

MAC = sys.platform == "darwin"
if MAC:
    from mac_entry import MacEntry as TaskEntry
else:
    from win_entry import WindowsEntry as TaskEntry

BG, PAPER, INK, MUTED = "#FFFFFF", "#FFFFFF", "#1C1C1E", "#6B6B70"
LINE, TEAL = "#ECEBE7", "#1F7A5C"


class TodoEditDialog(simpledialog.Dialog):
    """Use the same native control for creating and editing tasks."""
    def __init__(self, app, text):
        self.app = app
        self.original = text
        if MAC:  # Tk 9.1 dropped a command that tkinter's dialogs still call.
            app.root.tk.eval("if {[info commands ::tk::unsupported::MacWindowStyle] eq {}} "
                             "{namespace eval ::tk::unsupported {proc MacWindowStyle args {}}}")
        super().__init__(app.root, "할 일 수정")

    def body(self, master):
        px = self.app.px
        self.resizable(False, False)
        self.configure(bg=BG)
        master.configure(bg=BG, padx=px(12), pady=px(8))
        tk.Label(master, text="할 일   ·   Shift+Enter로 줄바꿈", font=self.app.typeface(13, True),
                 bg=BG, fg=INK).pack(anchor="w", pady=(0,px(6)))
        border = tk.Frame(master, bg=TEAL)  # Shows as a one-pixel line around the white field.
        border.pack(fill="x")
        field = tk.Frame(border, bg=PAPER)
        field.pack(fill="x", padx=1, pady=1)
        self.entry = TaskEntry(field, self.app, self.ok, cancel=self.cancel, initial=self.original)
        self.entry.configure(width=px(302), height=px(30)+(self.entry.MAX_LINES-1)*self.entry.line_height)
        self.entry.pack(padx=px(10), pady=px(5))
        return self.entry

    def buttonbox(self):
        px = self.app.px
        buttons = tk.Frame(self, bg=BG)
        buttons.pack(anchor="e", padx=px(17), pady=(0,px(14)))
        for label, action, bg, fg in (("취소", self.cancel, PAPER, MUTED),
                                      ("저장", self.ok, TEAL, PAPER)):
            if MAC:  # Aqua buttons ignore these colors, so draw the same button.
                button = tk.Canvas(buttons, width=px(66), height=px(32), bg=BG, highlightthickness=0, cursor="hand2")
                self.app.box(button, 1, 1, 65, 31, bg, 8, LINE if bg == PAPER else "")
                self.app.text(button, 33, 16, label, 13, fg, True, "center")
                button.bind("<Button-1>", lambda e, run=action: run())
                button.pack(side="left", padx=(px(8),0))
                continue
            tk.Button(buttons, text=label, command=action, font=self.app.typeface(13, True),
                      bg=bg, fg=fg, activebackground=bg, activeforeground=fg,
                      width=7, pady=px(5), relief="flat", cursor="hand2").pack(side="left", padx=(px(8),0))
        self.bind("<Escape>", self.cancel)
        self.bind("<Return>", self.ok)

    def validate(self):
        self.entry.finish_composition()
        self.value = self.entry.get()
        return bool(self.value.strip())

    def apply(self):
        self.result = self.value


class TodoPanel:
    def __init__(self, dashboard, folder=None):
        self.app = dashboard
        self.folder = folder or PREFERENCES.parent / "todos"
        self.day = self.today = date.today()
        self.items = []
        self.history = []
        self.drafts = {}
        self.offset = 0
        self.size = None
        self.loaded = False
        self.locked = False
        self.dialog = False
        self.leftover = None  # (day, path, items) of the latest earlier day with unfinished tasks.
        self.press = self.drag = None
        self.panel = tk.Canvas(dashboard.canvas, bg=BG, highlightthickness=0)
        self.rows = tk.Canvas(self.panel, bg=BG, highlightthickness=0)
        self.entry = TaskEntry(self.panel, dashboard, self.add, on_lines_changed=self.draw)
        self.strike = dashboard.typeface(14,False).copy()
        self.strike.configure(overstrike=True)
        self.menu = tk.Menu(self.panel, tearoff=False)
        self.panel.bind("<Button-1>", self.click)
        self.panel.bind("<Motion>", lambda e: self.panel.config(cursor="hand2" if self.hit(e) else ""))
        self.rows.bind("<Button-1>", self.row_press)
        self.rows.bind("<B1-Motion>", self.row_drag)
        self.rows.bind("<ButtonRelease-1>", self.row_release)
        for button in ("<Button-3>", "<Button-2>", "<Control-Button-1>") if MAC else ("<Button-3>",):
            self.rows.bind(button, self.row_menu)
        self.rows.bind("<Motion>", lambda e: self.rows.config(cursor="hand2" if self.row_at(e) is not None else ""))

    def show(self, width, height):
        now = date.today()
        if not self.loaded:
            self.load(now)
            self.today = now
        elif now != self.today and not (self.entry.composing or self.dialog or self.press):
            if self.day == self.today:  # Midnight passed: move on, and take along what is being typed.
                draft = self.entry.get()
                self.load(now)
                self.drafts.pop(self.today, None)
                if draft:
                    waiting = self.entry.get()  # Something typed ahead for the new day.
                    self.entry.replace_text(f"{waiting}\n{draft}" if waiting else draft, enabled=not self.locked)
            self.today = now
            self.size = None
        if self.size != (width, height):
            self.size = width, height
            self.panel.place(x=0, y=self.app.px(97), relwidth=1, height=self.app.px(height-97))
            self.draw()

    def hide(self):
        if self.size:
            self.entry.finish_composition()
            self.panel.place_forget()
            self.size = None

    def read(self, day):
        """The saved items of a day; raises OSError or ValueError when the file cannot be used."""
        try:
            items = json.loads((self.folder / (day.isoformat() + ".json")).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        if not isinstance(items,list) or not all(
                isinstance(i,dict) and isinstance(i.get("text"),str) and isinstance(i.get("done"),bool)
                for i in items):
            raise ValueError
        return items

    def write(self, day, items):
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / (day.isoformat() + ".json")
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(items,ensure_ascii=False),encoding="utf-8")
        temp.replace(path)

    @staticmethod
    def unfinished(items):
        """Tasks still open that were not carried over (or declined) before."""
        return [i for i in items if not i["done"] and not i.get("carried")]

    def find_leftover(self):
        """The latest of the last two weeks' days that has unfinished tasks."""
        for back in range(1, 15):
            day = self.day - timedelta(days=back)
            try:
                items = self.read(day)
            except (OSError, ValueError):
                continue
            if self.unfinished(items):
                return day, items
        return None

    def carry(self, take=True):
        """Copy the unfinished tasks to today, or (take=False) stop offering them. They stay in the
        old day's list, marked so that they are offered only once."""
        day, items = self.leftover
        marked = [{**i, "carried":True} if i in self.unfinished(items) else i for i in items]
        new = [{"text":i["text"], "done":False} for i in self.unfinished(items)]
        if take and not self.save([*new, *self.items], also=(day, items)):
            return
        try:
            self.write(day, marked)
            self.leftover = self.find_leftover()
        except OSError:
            self.leftover = None  # Not again now, or a second click would add them twice.
        self.draw()

    def load(self, day):
        try:
            items = self.read(day)
        except (OSError, ValueError):
            items = None
        if self.loaded:
            self.entry.finish_composition()
            self.drafts[self.day] = self.entry.get()
        self.day, self.loaded = day, True
        self.press = self.drag = None
        self.items, self.history, self.offset = items or [], [], 0
        self.locked = items is None
        self.leftover = self.find_leftover() if day == date.today() and not self.locked else None
        self.entry.replace_text(self.drafts.get(day,""), enabled=not self.locked)
        if self.locked:
            # Last, because the dashboard keeps drawing while the message is open.
            messagebox.showerror("오늘의 할 일", "저장한 목록을 읽지 못했습니다. 원본 파일은 그대로 유지됩니다.",
                                 parent=self.app.root)

    def change_day(self, day):
        self.load(day)
        self.draw()
        self.entry.focus_set()

    def save(self, items, undo=False, also=None):
        """also is a (day, items) to put back when this change is undone."""
        if self.locked:
            return False
        try:
            if undo and also:
                self.write(*also)
            self.write(self.day, items)
        except OSError:
            messagebox.showerror("오늘의 할 일","변경 사항을 저장하지 못했습니다.",parent=self.app.root)
            return False
        self.press = self.drag = None  # A row being dragged may no longer be there.
        if undo:
            self.history.pop()
        else:
            self.history = self.history[-29:] + [(self.items, also)]
        self.items = items
        self.draw()
        return True

    def undo(self):
        if self.history:
            items, also = self.history[-1]
            if self.save(items, undo=True, also=also) and also:
                self.leftover = self.find_leftover()
                self.draw()

    def add(self, event=None):
        self.entry.finish_composition()
        value = self.entry.get()
        if value.strip() and self.save([*self.items, {"text":value, "done":False}]):
            self.entry.replace_text("")
            self.scroll(self.total)
        self.entry.focus_set()
        return "break"

    def toggle(self, index):
        items = self.items.copy()
        items[index] = {**items[index], "done":not items[index]["done"]}
        self.save(items)

    def edit(self, index):
        if self.items[index]["done"]:
            return
        day = self.day
        self.dialog = True
        try:
            value = TodoEditDialog(self.app, self.items[index]["text"]).result
        finally:
            self.dialog = False
        if day == self.day and value and value.strip():
            items = self.items.copy()
            items[index] = {**items[index], "text":value}
            self.save(items)

    def hit(self, event):
        x,y = event.x/self.app.scale, event.y/self.app.scale
        return next((fn for l,t,r,b,fn in self.actions if l<=x<=r and t<=y<=b), None)

    def click(self, event):
        fn = self.hit(event)
        if fn:
            fn()

    def row_at(self, event):
        if not 15 <= event.x/self.app.scale <= self.size[0]-15:
            return None
        return next((i for top,bottom,i in self.bounds if top<=event.y<=bottom),None)

    def row_press(self, event):
        i = self.row_at(event)
        self.press = None if i is None else (i, event)

    def row_drag(self, event):
        """Dragging a row moves it; the others close up around the place it would take."""
        if not self.press:
            return
        i, start = self.press
        if not self.drag:
            if abs(event.y - start.y) <= self.app.px(5) or len(self.items) < 2:
                return
            top = next(top for top,_,index in self.bounds if index == i)
            self.drag = {"index":i, "grab":start.y-top, "y":event.y, "order":None,
                         "heights":{i:(b-t)/self.app.scale for t,b,i in self.bounds}}
        self.drag["y"] = event.y
        edge = self.app.px(24)
        if event.y < edge or event.y > self.app.px(self.viewport) - edge:
            self.offset = max(0, self.offset + (-14 if event.y < edge else 14))
        self.draw_rows()

    def row_release(self, event):
        press, drag, self.press, self.drag = self.press, self.drag, None, None
        if drag:
            order = drag["order"]
            if order and order != list(range(len(self.items))):
                if self.save([self.items[i] for i in order]):
                    return
            self.draw_rows()
        elif press and self.row_at(event) == press[0]:
            self.row_click(press[1])

    def row_click(self, event):
        i = self.row_at(event)
        if i is None:
            return
        if event.x <= self.app.px(61):
            self.toggle(i)
        elif event.x >= self.app.px(self.size[0]-57):
            self.row_menu(event)
        elif not self.items[i]["done"]:
            self.edit(i)

    def row_menu(self,event):
        i = self.row_at(event)
        if i is None:
            return
        self.menu.delete(0,"end")
        self.menu.add_command(label="수정", state="disabled" if self.items[i]["done"] else "normal",
                              command=lambda: self.edit(i))
        self.menu.add_command(label="목록에서 삭제", command=lambda: self.save(self.items[:i]+self.items[i+1:]))
        try:
            self.menu.tk_popup(event.x_root,event.y_root)
        finally:
            self.menu.grab_release()

    def draw(self):
        if not self.size:
            return
        app, c = self.app, self.panel
        w,h = self.size
        h -= 97
        px = app.px
        c.delete("all")
        self.actions = []
        def button(x,y,width,label,fn,bg=PAPER,fg=INK):
            app.box(c,x,y,x+width,y+32,bg,8,LINE if bg==PAPER else "")
            app.text(c,x+width/2,y+16,label,13,fg,True,"center")
            self.actions.append((x,y,x+width,y+32,fn))
        d = self.day
        button(16,6,30,"‹",lambda: self.change_day(d-timedelta(days=1)))
        label = f"{d.month}월 {d.day}일 ({'월화수목금토일'[d.weekday()]})"
        app.text(c,104,21,label,14,INK,True,"center")
        button(162,6,30,"›",lambda: self.change_day(d+timedelta(days=1)))
        if d != date.today():
            button(198,6,44,"오늘",lambda: self.change_day(date.today()),"#DDF6EF",TEAL)
        done = sum(i["done"] for i in self.items)
        count = len(self.items)
        app.text(c,w-17,22,f"{done} / {count} 완료",13,TEAL,True,"e")
        app.box(c,16,48,w-16,53,LINE,2)
        if done:
            app.box(c,16,48,16+(w-32)*done/count,53,TEAL,2)
        # Leave room for at least one task in short windows.
        extra = min((self.entry.lines-1)*self.entry.line_height/app.scale, max(0,h-210))
        offer = 40 if self.leftover and h-160-extra >= 100 else 0
        app.box(c,16,66,w-99,108+extra,PAPER,9,"#B7CEC9")
        self.entry.place(x=px(28),y=px(72),height=px(30+extra),width=px(w-142))
        button(w-90,71+extra/2,74,"＋ 추가",self.add,TEAL,PAPER)
        if offer:
            self.draw_offer(116+extra)
        self.viewport = h-160-extra-offer
        self.rows.place(x=0,y=px(120+extra+offer),width=px(w),height=px(self.viewport))
        app.text(c,17,h-20,"Enter로 추가  ·  Shift+Enter로 줄바꿈",12,MUTED)
        if self.history:
            app.text(c,w-17,h-20,"실행 취소  ⌘Z" if MAC else "실행 취소  Ctrl+Z",12,TEAL,True,"e")
            self.actions.append((w-145,h-37,w-10,h,self.undo))
        self.draw_rows()

    def draw_offer(self, y):
        """One line above the list: unfinished tasks of an earlier day, to take over or leave."""
        app, c, w = self.app, self.panel, self.size[0]
        day, items = self.leftover
        name = "어제" if day == self.day-timedelta(days=1) else f"{day.month}월 {day.day}일에"
        app.box(c,16,y,w-16,y+34,"#EDF5F1",8)
        app.text(c,28,y+17,f"{name} 못 끝낸 일 {len(self.unfinished(items))}개",13,INK)
        app.text(c,w-58,y+17,"가져오기",13,TEAL,True,"e")
        app.text(c,w-34,y+17,"×",15,MUTED,False,"center")
        self.actions.append((w-122,y,w-50,y+34,self.carry))
        self.actions.append((w-48,y,w-18,y+34,lambda: self.carry(False)))

    def scroll(self, delta):
        self.offset = max(0,min(self.offset+delta,self.total-self.viewport))
        self.draw_rows()

    def draw_rows(self):
        app, c = self.app, self.rows
        px, w = app.px, self.size[0]
        c.delete("all")
        self.bounds = []
        order = list(range(len(self.items)))
        if self.drag:
            index, heights = self.drag["index"], self.drag["heights"]
            order.remove(index)
            top = (self.drag["y"]-self.drag["grab"])/app.scale + self.offset
            middle, place, edge = top+heights[index]/2, 0, 0
            for i in order:
                if edge+heights[i]/2 < middle:
                    place += 1
                edge += heights[i]+8
            order.insert(place,index)
            self.drag["order"] = order
        y = 0
        for i in order:
            item = self.items[i]
            if self.drag and i == index:
                app.box(c,15,y+1,w-15,y+heights[i],"#F1F3F2",10)  # The slot it will drop into.
                self.bounds.append((px(y),px(y+heights[i]),i))
                y += heights[i]+8
                continue
            y = self.draw_row(i,item,y)
        self.total = y
        self.offset = min(self.offset,max(0,y-self.viewport))
        c.move("all",0,-px(self.offset))
        self.bounds = [(l-px(self.offset),r-px(self.offset),i) for l,r,i in self.bounds]
        if self.drag:
            self.draw_row(index,self.items[index],(self.drag["y"]-self.drag["grab"])/app.scale)
            self.bounds.pop()  # Its place in the list is the slot above.
        if not self.items:
            mid = self.viewport/2
            app.text(c,w/2,mid-11,"목록을 읽지 못했습니다." if self.locked else "등록한 할 일이 없습니다.",
                     15,INK,True,"center")
            if not self.locked:
                app.text(c,w/2,mid+16,"위 입력란에 할 일을 적고 Enter를 누르세요.",13,MUTED,False,"center")
        if y > self.viewport:
            thumb = max(20,self.viewport**2/y)
            top = (self.viewport-thumb)*self.offset/(y-self.viewport)
            app.box(c,w-9,top,w-5,top+thumb,"#B3C0CF",2)

    def draw_row(self, i, item, y):
        """Draw one task at y and return where the next one starts."""
        app, c, px, w = self.app, self.rows, self.app.px, self.size[0]
        done = item["done"]
        text = c.create_text(px(61),0,text=item["text"],anchor="nw",width=px(w-122),
                             font=self.strike if done else app.typeface(14,False),
                             fill="#81909C" if done else INK)
        rect = c.bbox(text)
        height = max(50,(rect[3]-rect[1])/app.scale+26)
        cy = y+height/2
        app.box(c,15,y+1,w-15,y+height,"#EAF0F3" if done else PAPER,10,LINE)
        c.move(text,0,px(cy)-(rect[3]+rect[1])/2)
        c.tag_raise(text)
        app.box(c,29,cy-10,49,cy+10,TEAL if done else PAPER,5,TEAL if done else "#8B9CAF")
        if done:
            c.create_line(*map(px,(33,cy,38,cy+5,46,cy-5)),fill=PAPER,width=px(2))
        app.text(c,w-37,cy-3,"…",17,MUTED,True,"center")
        self.bounds.append((px(y),px(y+height),i))
        return y+height+8
