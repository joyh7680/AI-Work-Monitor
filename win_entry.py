"""Multiline Windows EDIT for the checklist. Windows draws both IME and committed text."""
import ctypes as ct
from collections import deque
from ctypes import wintypes as wt
import tkinter as tk


user = ct.WinDLL("user32", use_last_error=True)
gdi = ct.WinDLL("gdi32", use_last_error=True)
controls = ct.WinDLL("comctl32", use_last_error=True)
imm = ct.WinDLL("imm32", use_last_error=True)
LRESULT = ct.c_ssize_t
UINT_PTR = ct.c_size_t
SUBCLASS = ct.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, UINT_PTR, UINT_PTR)


def api(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = result, args
    return fn


create = api(user, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
             ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, ct.c_void_p)
make_font = api(gdi, "CreateFontW", wt.HANDLE, *([ct.c_int]*5 + [wt.DWORD]*8), wt.LPCWSTR)
free_font = api(gdi, "DeleteObject", wt.BOOL, wt.HANDLE)
send = api(user, "SendMessageW", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
move = api(user, "MoveWindow", wt.BOOL, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.BOOL)
focus = api(user, "SetFocus", wt.HWND, wt.HWND)
key_state = api(user, "GetKeyState", ct.c_short, ct.c_int)
enable = api(user, "EnableWindow", wt.BOOL, wt.HWND, wt.BOOL)
length = api(user, "GetWindowTextLengthW", ct.c_int, wt.HWND)
read = api(user, "GetWindowTextW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
write = api(user, "SetWindowTextW", wt.BOOL, wt.HWND, wt.LPCWSTR)
subclass = api(controls, "SetWindowSubclass", wt.BOOL, wt.HWND, SUBCLASS, UINT_PTR, UINT_PTR)
unsubclass = api(controls, "RemoveWindowSubclass", wt.BOOL, wt.HWND, SUBCLASS, UINT_PTR)
default_proc = api(controls, "DefSubclassProc", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
context = api(imm, "ImmGetContext", wt.HANDLE, wt.HWND)
commit = api(imm, "ImmNotifyIME", wt.BOOL, wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD)
release = api(imm, "ImmReleaseContext", wt.BOOL, wt.HWND, wt.HANDLE)

WM_CHAR, WM_NCDESTROY = 0x102, 0x82
WM_SETFONT, EM_SETSEL, EM_SCROLLCARET = 0x30, 0xB1, 0xB7
EM_GETLINECOUNT = 0xBA
WM_IME_STARTCOMPOSITION, WM_IME_ENDCOMPOSITION = 0x10D, 0x10E


class WindowsEntry(tk.Frame):
    MAX_LINES = 5

    def __init__(self, parent, app, submit, *, cancel=None, initial="", on_lines_changed=None):
        super().__init__(parent, bg="white", borderwidth=0, highlightthickness=0)
        self.app, self.submit = app, submit
        self.cancel = cancel
        self.select_initial = bool(initial)
        self.pending = deque()
        self.composing = False
        self.font = None
        self.line_height = app.typeface(14,False).metrics("linespace")
        self.on_lines_changed = on_lines_changed
        self.lines = 1
        # WS_CHILD | WS_VISIBLE | WS_TABSTOP | ES_MULTILINE | ES_AUTOVSCROLL | ES_WANTRETURN
        self.hwnd = create(0, "EDIT", "", 0x50011044, 0, 0, 1, self.line_height,
                           self.winfo_id(), None, None, None)
        if not self.hwnd:
            raise ct.WinError(ct.get_last_error())
        self.callback = SUBCLASS(self.on_message)
        if not subclass(self.hwnd, self.callback, 1, 0):
            raise ct.WinError(ct.get_last_error())
        self.font = make_font(-app.px(14), 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Malgun Gothic")
        if self.font:
            send(self.hwnd, WM_SETFONT, self.font, 1)
        if initial:
            self.replace_text(initial)
        self.bind("<Configure>", self.resize)
        self.bind("<Map>", self.mapped)
        self.bind("<Unmap>", self.unmapped)
        self.timer = None
        self.need_focus = False

    def mapped(self, event):
        if self.need_focus:
            self.focus_set()
        if self.timer is None:
            self.timer = self.after(25, self.dispatch)

    def unmapped(self, event):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None
        self.pending.clear()

    def destroy(self):
        self.unmapped(None)
        super().destroy()

    def dispatch(self):
        # Only call Tk on its own event loop, never from a native window callback.
        self.timer = self.after(25, self.dispatch)
        while self.pending:
            self.pending.popleft()()
        if self.on_lines_changed and self.hwnd:
            lines = min(self.MAX_LINES, send(self.hwnd, EM_GETLINECOUNT, 0, 0))
            if lines != self.lines:
                self.lines = lines
                self.on_lines_changed()

    def resize(self, event):
        y = max(0, (self.app.px(30)-self.line_height)//2)
        move(self.hwnd, 0, y, event.width, event.height-2*y, True)
        send(self.hwnd, EM_SCROLLCARET, 0, 0)

    def focus_set(self):
        self.need_focus = True
        self.after_idle(self.focus_if_visible)

    def focus_if_visible(self):
        if self.hwnd and self.winfo_ismapped():
            self.need_focus = False
            focus(self.hwnd)
            # The initial EDIT is only one pixel wide until Tk lays out the dialog.
            if self.select_initial:
                self.select_initial = False
                send(self.hwnd, EM_SETSEL, 0, -1)
            send(self.hwnd, EM_SCROLLCARET, 0, 0)

    def finish_composition(self):
        if self.composing:
            handle = context(self.hwnd)
            if handle:
                try:
                    commit(handle, 0x15, 1, 0)  # NI_COMPOSITIONSTR, CPS_COMPLETE
                finally:
                    release(self.hwnd, handle)

    def get(self):
        buf = ct.create_unicode_buffer(length(self.hwnd)+1)
        read(self.hwnd, buf, len(buf))
        return buf.value.replace("\r\n", "\n")

    def replace_text(self, value, enabled=True):
        enable(self.hwnd, True)
        write(self.hwnd, value.replace("\r\n", "\n").replace("\n", "\r\n"))
        end = length(self.hwnd)
        send(self.hwnd, EM_SETSEL, end, end)
        if not enabled:
            enable(self.hwnd, False)

    def on_message(self, hwnd, msg, key, data, ident, ref):
        if msg == WM_NCDESTROY:
            unsubclass(hwnd, self.callback, ident)
            result = default_proc(hwnd, msg, key, data)
            if self.font:
                free_font(self.font)
            self.hwnd = None
            return result
        if msg in (WM_IME_STARTCOMPOSITION, WM_IME_ENDCOMPOSITION):
            self.composing = msg == WM_IME_STARTCOMPOSITION
        if msg == WM_CHAR:
            if key == 13 and key_state(0x10) >= 0:  # Shift+Enter inserts a newline.
                compact = self.cancel is None and key_state(0x11) < 0
                self.pending.append(self.app.toggle_size if compact else self.submit)
                return 0
            if key == 1:  # Ctrl+A
                send(hwnd, EM_SETSEL, 0, -1)
                return 0
            if self.cancel is not None:
                if key == 27 and not self.composing:
                    self.pending.append(self.cancel)
                    return 0
                # Keep dashboard shortcuts out of the modal editing session.
                return default_proc(hwnd, msg, key, data)
            if key == 26 and not length(hwnd):  # Ctrl+Z on an empty field
                self.pending.append(self.app.undo)
                return 0
            if key == 16:  # Ctrl+P
                self.pending.append(self.app.toggle_pin)
                return 0
        return default_proc(hwnd, msg, key, data)
