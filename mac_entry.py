"""Multiline macOS text field for the checklist, with the same interface as win_entry.WindowsEntry."""
from collections import deque
import ctypes as ct
import tkinter as tk

import macwindow

MARKED = "IMEmarkedtext"  # Tk's own tag on the syllable still being composed.
SHIFT, COMMAND = 1 << 17, 1 << 20  # NSEventModifierFlags
returns = deque(maxlen=8)  # Return presses that ended a composition; True with Shift held.
_hook = None


def catch_returns():
    """Notice a Return that ends a Korean composition.

    Tk hands that key to the input method, which commits the syllable and passes the
    key back as insertNewline:. Tk then drops it, so Return would need a second press.
    An input method that uses Return itself, to choose a candidate, does not pass it back.
    """
    global _hook
    objc = macwindow._runtime()
    if _hook or not objc:
        return
    view = objc.objc_getClass(b"TKContentView")
    command, newline = (objc.sel_registerName(name) for name in (b"doCommandBySelector:", b"insertNewline:"))
    objc.class_getInstanceMethod.restype = objc.method_setImplementation.restype = ct.c_void_p
    objc.class_getInstanceMethod.argtypes = objc.method_setImplementation.argtypes = [ct.c_void_p, ct.c_void_p]
    method = objc.class_getInstanceMethod(view, command) if view else None
    if not method:
        return
    kind = ct.CFUNCTYPE(None, ct.c_void_p, ct.c_void_p, ct.c_void_p)

    def on_command(target, selector, action):
        original(target, selector, action)
        if action == newline:
            event = macwindow._send(objc, macwindow._app(objc), b"currentEvent")
            flags = macwindow._send(objc, event, b"modifierFlags", restype=ct.c_ulong) if event else 0
            returns.append(bool(flags & SHIFT))

    objc.method_getImplementation.restype = ct.c_void_p
    objc.method_getImplementation.argtypes = [ct.c_void_p]
    original = kind(objc.method_getImplementation(method))
    _hook = kind(on_command), original
    objc.method_setImplementation(method, ct.cast(_hook[0], ct.c_void_p))


def command_down():
    objc = macwindow._runtime()
    return bool(objc and macwindow._send(objc, objc.objc_getClass(b"NSEvent"), b"modifierFlags",
                                         restype=ct.c_ulong) & COMMAND)


def end_composition():
    """Make the input method and Tk forget the composition, leaving the field's text alone."""
    objc = macwindow._runtime()
    window = objc and macwindow._send(objc, macwindow._app(objc), b"keyWindow")
    view = window and macwindow._send(objc, window, b"contentView")
    if not view or not macwindow._send(objc, view, b"respondsToSelector:", objc.sel_registerName(b"cancelComposingText"),
                                       restype=ct.c_bool, argtypes=(ct.c_void_p,)):
        return
    context = macwindow._send(objc, view, b"inputContext")
    if context:
        macwindow._send(objc, context, b"discardMarkedText")
    macwindow._send(objc, view, b"cancelComposingText")


def korean_shortcut(event):
    """The character of a shortcut that Tk could not name: with a Korean input source its keysym is "??"."""
    if event.keysym != "??":
        return ""
    # Control leaves no character, but Tk keeps the physical key in the top byte; 46 is M.
    return event.char.lower() or ("m" if event.keycode >> 24 == 46 else "")


def touchpad_delta(event):
    """Vertical pixels of a Tk 9 <TouchpadScroll>, packed in the low 16 bits; positive scrolls up."""
    low = event.delta & 0xFFFF
    return low if low < 0x8000 else low - 0x10000


class MacEntry(tk.Frame):
    MAX_LINES = 5

    def __init__(self, parent, app, submit, *, cancel=None, initial="", on_lines_changed=None):
        super().__init__(parent, bg="white", borderwidth=0, highlightthickness=0)
        self.app, self.submit, self.cancel = app, submit, cancel
        self.select_initial = bool(initial)
        self.on_lines_changed = on_lines_changed
        self.lines = 1
        self.timer = None
        font = app.typeface(14, False)
        self.line_height = font.metrics("linespace")
        self.text = tk.Text(self, font=font, wrap="word", undo=True, width=1, height=1, bg="white", fg="#1C1C1E",
                            insertbackground="#1C1C1E", selectbackground="#CFE6DC", selectforeground="#1C1C1E",
                            borderwidth=0, highlightthickness=0, padx=0, pady=0)
        catch_returns()
        if initial:
            self.replace_text(initial)
        for key in ("<Return>", "<KP_Enter>"):
            self.text.bind(key, self.on_return)
        self.text.bind("<Shift-Return>", self.newline)
        self.text.bind("<Command-z>", self.undo)
        self.text.bind("<Command-a>", self.select_all)
        self.text.bind("<Command-Key>", self.on_command)
        self.text.bind("<Tab>", lambda e: "break")
        self.text.bind("<<TkClearIMEMarkedText>>", lambda e: None if self.composing else "break")
        self.text.bind("<FocusOut>", lambda e: self.finish_composition())
        self.text.bind("<Button-1>", lambda e: self.finish_composition())
        self.text.bind("<MouseWheel>", lambda e: self.on_wheel(e.delta / (4 if tk.TkVersion >= 9 else 0.1)))
        if tk.TkVersion >= 9:
            self.text.bind("<TouchpadScroll>", lambda e: self.on_wheel(touchpad_delta(e)))
        if cancel:
            self.text.bind("<Escape>", self.on_escape)
        self.bind("<Configure>", self.resize)
        self.bind("<Map>", self.mapped)
        self.bind("<Unmap>", self.unmapped)

    @property
    def composing(self):
        return bool(self.text.tag_ranges(MARKED))

    def mapped(self, event):
        if self.timer is None:
            self.timer = self.after(25, self.dispatch)

    def unmapped(self, event):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None

    def destroy(self):
        self.unmapped(None)
        super().destroy()

    def dispatch(self):
        # Native callbacks only leave a note in `returns`; Tk is called here, on its own event loop.
        self.timer = self.after(25, self.dispatch)
        if returns and self.focus_get() is self.text:
            shift = returns.popleft()
            returns.clear()
            self.newline() if shift else self.submit()
            if not self.winfo_exists():
                return
        if self.composing and command_down():
            self.finish_composition()  # Tk gives a shortcut to the input method while a syllable is open.
        lines = min(self.MAX_LINES, self.count_lines())
        if lines != self.lines:
            self.lines = lines
            if self.on_lines_changed:
                self.on_lines_changed()
            self.text.see("insert")

    def count_lines(self):
        """Lines as shown, counting wrapped ones."""
        if self.text.winfo_width() <= 1:
            return 1
        return int(self.text.tk.call(self.text, "count", "-displaylines", "1.0", "end-1c") or 0) + 1

    def resize(self, event):
        y = max(0, (self.app.px(30)-self.line_height)//2)
        self.text.place(x=0, y=y, width=event.width, height=event.height-2*y)
        self.text.see("insert")

    def focus_set(self):
        self.text.focus_set()
        if self.select_initial:
            self.select_initial = False
            self.select_all()

    def on_return(self, event):
        self.submit()
        return "break"

    def newline(self, event=None):
        self.text.tk.call("tk::TextInsert", self.text, "\n")
        self.text.see("insert")
        return "break"

    def on_escape(self, event):
        if not self.composing:
            self.cancel()
        return "break"

    def undo(self, event):
        self.finish_composition()
        if self.get():
            self.text.event_generate("<<Undo>>")
        elif self.cancel is None:
            self.app.undo()
        return "break"

    def on_command(self, event):
        """The usual shortcuts while a Korean input source is on."""
        letter = korean_shortcut(event)
        if letter == "z":
            return self.undo(event)
        if letter == "a":
            return self.select_all()
        if letter in ("c", "x", "v"):
            self.finish_composition()
            self.text.event_generate({"c": "<<Copy>>", "x": "<<Cut>>", "v": "<<Paste>>"}[letter])
            return "break"
        return None

    def select_all(self, event=None):
        self.text.tag_add("sel", "1.0", "end-1c")
        return "break"

    def on_wheel(self, up):
        if self.count_lines() <= self.MAX_LINES:
            return None  # Nothing to scroll here, so the wheel moves the list below instead.
        self.text.yview_scroll(round(-up), "pixels")
        return "break"

    def finish_composition(self):
        if self.composing:
            self.text.tag_remove(MARKED, "1.0", "end")  # Keeps the syllable when Tk clears its marked text.
            end_composition()

    def get(self):
        return self.text.get("1.0", "end-1c")

    def replace_text(self, value, enabled=True):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", value.replace("\r\n", "\n"))
        self.text.edit_reset()
        self.text.mark_set("insert", "end-1c")
        self.text.see("insert")
        if not enabled:
            self.text.configure(state="disabled")
