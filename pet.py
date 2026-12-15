"""A desktop pet that walks along the bottom of the screen and reports AI work.

The pet is a folder under pets/ with pet.json and PNG frames. Each state lists its
right-facing frames; a frame named walk_0.png may have a mirrored walk_0_left.png.
States: idle (nothing runs), walk (work in progress), alert (a task needs the user),
done (a task just ended). Missing states fall back to idle.

It dozes when nothing runs, walks while work is in progress, and hops with an
exclamation mark when a task needs the user. A click brings the dashboard forward,
and the pet can be dragged around.

On macOS the window is a small AppKit program (pet_mac.swift, built once with the
Xcode command line tools), because Tk 9 paints a transparent window black as soon
as it moves or redraws. Elsewhere the pet is a Tk window.
"""
import hashlib
import json
import queue
import random
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import font

from monitor import APP_DATA

MAC = sys.platform == "darwin"
CLEAR = "#010203"
HERE = Path(__file__).resolve().parent
PETS = HERE / "pets"
HELPER_SOURCE = HERE / "pet_mac.swift"
SKINS = APP_DATA / "skins"  # The user's own pets; the menu bar icon opens this folder.
DESKLING_SKINS = Path.home() / "Library" / "Application Support" / "Deskling" / "skins"
W, H = 260, 230
TICK = 40


def load(root, folder):
    spec = json.loads((folder / "pet.json").read_text(encoding="utf-8"))
    states = {}
    for name, state in spec["states"].items():
        right = [tk.PhotoImage(master=root, file=str(folder / f)) for f in state["frames"]]
        left = []
        for f in state["frames"]:
            mirrored = folder / (Path(f).stem + "_left.png")
            left.append(tk.PhotoImage(master=root, file=str(mirrored)) if mirrored.exists() else None)
        states[name] = {"right": right, "left": left if all(left) else right,
                        "ms": int(state.get("ms", 120)), "speed": float(state.get("speed", 0))}
    return spec, states


def available():
    return sorted(p.parent.name for p in PETS.glob("*/pet.json"))


def is_pet(folder, skin=True):
    """A pet.json pet, or (when skin) a Deskling-style skin with an idle picture."""
    folder = Path(folder)
    return (folder / "pet.json").is_file() or skin and any(
        (folder / f"idle.{ext}").is_file() for ext in ("png", "gif", "PNG", "GIF"))


def folder_for(name, skin=False):
    """The chosen pet: a folder path or a built-in pet's name, else the first built-in pet."""
    if name and Path(name).is_absolute() and is_pet(name, skin):
        return Path(name)
    names = available()
    return PETS / (name if name in names else names[0])


def Pet(root, on_click, name=None, on_command=None, config=None):
    """The pet for this platform; raises IndexError when no pet is installed.

    On macOS the pet also puts an icon in the menu bar. Its choices come back through
    on_command(word, argument): dashboard, settings, quit, open <task key>,
    size <scale>, bubbles 0|1, visible 0|1.
    """
    if MAC:
        return MacPet(root, on_click, name, on_command, config)
    return TkPet(root, on_click, name)


def mac_helper():
    """Path of the built AppKit pet, building it once per source version; None if it cannot be built."""
    try:
        source = HELPER_SOURCE.read_bytes()
    except OSError:
        return None
    target = APP_DATA / f"pet-helper-{hashlib.sha256(source).hexdigest()[:12]}"
    if target.exists():
        return target
    if not shutil.which("xcrun"):
        return None
    APP_DATA.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".building")
    try:
        result = subprocess.run(["xcrun", "swiftc", "-O", str(HELPER_SOURCE), "-o", str(partial)],
                                capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode or not partial.exists():
        return None
    partial.replace(target)
    for old in APP_DATA.glob("pet-helper-*"):
        if old != target:
            old.unlink(missing_ok=True)
    return target


class MacPet:
    """Runs the AppKit pet and passes it the dashboard's mood and messages."""

    def __init__(self, root, on_click, name=None, on_command=None, config=None):
        self.root, self.on_click, self.on_command = root, on_click, on_command
        self.folder = folder_for(name, skin=True)
        self.proc, self.closed = None, False
        self.pending = {"config": {"config": config}} if config else {}
        self.lock = threading.Lock()
        self.clicks = queue.Queue()
        threading.Thread(target=self.start, daemon=True).start()
        self.job = root.after(100, self.poll)

    def start(self):
        helper = mac_helper()
        if not helper:
            return  # No Xcode command line tools: the dashboard works without the pet.
        with self.lock:
            if self.closed:
                return
            try:
                folders = [self.folder, SKINS, PETS] + ([DESKLING_SKINS] if DESKLING_SKINS.is_dir() else [])
                self.proc = subprocess.Popen([str(helper), *map(str, folders)], stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1)
            except OSError:
                return
            for message in self.pending.values():
                self.write(message)
            self.pending.clear()
        for line in self.proc.stdout:
            word, _, argument = line.strip().partition(" ")
            if word:
                self.clicks.put((word, argument))

    def poll(self):
        while not self.clicks.empty():
            word, argument = self.clicks.get()
            if word == "click":
                self.on_click()
            elif self.on_command:
                self.on_command(word, argument)
        self.job = self.root.after(100, self.poll)

    def write(self, message):
        try:
            self.proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def send(self, kind, message):
        with self.lock:
            if self.proc:
                self.write(message)
            else:
                self.pending[kind] = message  # Keep the latest until the pet is running.

    def mood(self, state):
        self.send("mood", {"mood": state})

    def say(self, text, alert=False, done=False):
        self.send("say", {"say": text, "alert": alert, "done": done})

    def show(self, on):
        self.send("visible", {"config": {"visible": bool(on)}})

    def tasks(self, summary, items):
        """The menu bar list: items are dicts with key, title and state."""
        self.send("tasks", {"tasks": {"summary": summary, "items": items}})

    def destroy(self):
        self.root.after_cancel(self.job)
        with self.lock:
            self.closed = True
            if self.proc:
                try:
                    self.proc.stdin.close()  # The pet quits when its input closes.
                except OSError:
                    pass
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()


class TkPet:
    def __init__(self, root, on_click, name=None):
        self.root, self.on_click = root, on_click
        self.spec, self.states = load(root, folder_for(name))
        self.top = top = tk.Toplevel(root)
        top.attributes("-topmost", True)
        top.attributes("-transparentcolor", CLEAR)
        top.config(bg=CLEAR)
        top.overrideredirect(True)
        self.canvas = tk.Canvas(top, width=W, height=H, bg=CLEAR, highlightthickness=0)
        self.canvas.pack()
        self.font = font.Font(family="Malgun Gothic", size=-13, weight="bold")
        self.screen = root.winfo_screenwidth()
        self.y = root.winfo_screenheight() - H - 46
        self.x = self.screen - W - 120
        self.dir, self.time, self.mode = -1, 0, "idle"
        self.rest = 3000
        self.bubble, self.bubble_until, self.bubble_alert = "", 0, False
        self.done_until = 0
        self.press = None
        for event, handler in (("<ButtonPress-1>", self.down), ("<B1-Motion>", self.drag),
                               ("<ButtonRelease-1>", self.up)):
            self.canvas.bind(event, handler)
        self.canvas.config(cursor="hand2")
        self.job = None
        self.step()

    def destroy(self):
        if self.job:
            self.root.after_cancel(self.job)
        self.top.destroy()

    def mood(self, state):
        """idle, busy or alert, from the dashboard's overall state."""
        self.mode = state

    def say(self, text, alert=False, done=False):
        self.bubble, self.bubble_alert = text, alert
        self.bubble_until = self.time + 7000
        if done:
            self.done_until = self.time + 2500

    def down(self, e):
        self.press = (e.x_root, self.x, False)

    def drag(self, e):
        if self.press:
            start, x, _ = self.press
            if abs(e.x_root - start) > 4:
                self.press = (start, x, True)
                self.x = max(0, min(self.screen - W, x + e.x_root - start))
                self.place()

    def up(self, e):
        moved = self.press and self.press[2]
        self.press = None
        if not moved:
            self.bubble_until = 0
            self.on_click()

    def place(self):
        self.top.geometry(f"{W}x{H}+{int(self.x)}+{int(self.y)}")

    def current(self):
        if self.time < self.done_until and "done" in self.states:
            return "done"
        if self.mode == "alert":
            return "alert" if "alert" in self.states else "idle"
        if self.press:
            return "idle"
        if self.mode == "busy" or self.rest <= 0:
            return "walk"
        return "sleep" if "sleep" in self.states and self.rest > 1500 else "idle"

    def step(self):
        self.time += TICK
        state = self.current()
        if state == "walk":
            speed = self.states["walk"]["speed"] or 1.6
            self.x += self.dir * speed * (1.5 if self.mode == "busy" else 1)
            if self.x <= 0 or self.x >= self.screen - W or random.random() < 0.003:
                self.dir *= -1
                self.x = max(0, min(self.screen - W, self.x))
            if self.mode != "busy" and self.rest <= 0:
                self.rest -= TICK
                if self.rest < -random.randint(6000, 16000):
                    self.rest = random.randint(6000, 20000)
        elif self.mode == "idle":
            self.rest -= TICK
        self.place()
        self.draw(state)
        self.job = self.root.after(TICK, self.step)

    def draw(self, state):
        c = self.canvas
        c.delete("all")
        info = self.states.get(state) or self.states["idle"]
        frames = info["left"] if self.dir < 0 else info["right"]
        image = frames[(self.time // info["ms"]) % len(frames)]
        hop = 0
        if state == "alert" and "alert" not in self.spec["states"]:
            hop = abs(((self.time // 60) % 8) - 4) * 2
        bottom = H - 4 - hop
        mid = W / 2
        c.create_image(mid, bottom, image=image, anchor="s")
        top = bottom - image.height()
        if self.mode == "alert":
            c.create_oval(mid - 12, top - 26, mid + 12, top - 2, fill="#E8455A", outline="#FFFFFF", width=2)
            c.create_text(mid, top - 14, text="!", fill="#FFFFFF", font=self.font)
            top -= 28
        if self.bubble and self.time < self.bubble_until:
            self.draw_bubble(mid, top - 6)

    def draw_bubble(self, mid, bottom):
        c = self.canvas
        item = c.create_text(mid, 0, text=self.bubble, width=W - 28, font=self.font,
                             fill="#7A1426" if self.bubble_alert else "#14283F", justify="center", anchor="s")
        left, top, right, low = c.bbox(item)
        height, half = low - top, (right - left) / 2
        y = max(height + 10, bottom - 10)
        c.coords(item, mid, y)
        x1, y1, x2, y2, r = mid - half - 9, y - height - 8, mid + half + 9, y + 6, 10
        pts = (x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2,
               mid + 7, y2, mid, y2 + 9, mid - 7, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1)
        shape = c.create_polygon(*pts, smooth=True, splinesteps=12, fill="#FFFFFF",
                                 outline="#E8455A" if self.bubble_alert else "#14283F", width=2)
        c.tag_lower(shape, item)
