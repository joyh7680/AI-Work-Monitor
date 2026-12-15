"""A desktop pet that walks along the bottom of the screen and reports AI work.

The pet is a folder under pets/ with pet.json and PNG frames. Each state lists its
right-facing frames; a frame named walk_0.png may have a mirrored walk_0_left.png.
States: idle (nothing runs), walk (work in progress), alert (a task needs the user),
done (a task just ended). Missing states fall back to idle. A Deskling-style skin
(one picture per pose, see load_skin) works too.

It dozes when nothing runs, walks while work is in progress, and hops with an
exclamation mark when a task needs the user. A click brings the dashboard forward,
and the pet can be dragged around.

On macOS the window is a small AppKit program (pet_mac.swift, built once with the
Xcode command line tools), because Tk 9 paints a transparent window black as soon
as it moves or redraws. Elsewhere the pet is a Tk window. On Windows a notification
area icon (tray_win.ps1, run by PowerShell) carries the controls of the macOS menu
bar icon.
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
from fractions import Fraction
from pathlib import Path
from tkinter import font

from monitor import APP_DATA, Settings

MAC = sys.platform == "darwin"
WINDOWS = sys.platform == "win32"
CLEAR = "#010203"
HERE = Path(__file__).resolve().parent
PETS = HERE / "pets"
HELPER_SOURCE = HERE / "pet_mac.swift"
TRAY_SCRIPT = HERE / "tray_win.ps1"
SKINS = APP_DATA / "skins"  # The user's own pets; the menu bar icon opens this folder.
DESKLING_SKINS = Path.home() / "Library" / "Application Support" / "Deskling" / "skins"
W = 260  # The narrowest pet window, wide enough for a speech bubble.
TICK = 40
# A skin's poses and the pet states they play, as in pet_mac.swift.
POSES = (("idle", ("idle",)), ("walk", ("walk", "working")), ("alert", ("waiting",)), ("done", ("done",)))


def scaled(image, ratio):
    """Resize by about ratio; Tk photos only zoom and subsample by whole numbers."""
    step = Fraction(ratio).limit_denominator(8)
    if step == 1 or step <= 0:
        return image
    if step < 1:  # Shrink first so a large picture is never blown up in memory.
        image = image.subsample(step.denominator)
        return image.zoom(step.numerator) if step.numerator > 1 else image
    image = image.zoom(step.numerator)
    return image.subsample(step.denominator) if step.denominator > 1 else image


def mirror(image):
    """A left-facing copy: Tk flips a photo when it is copied with a negative subsample."""
    return image.subsample(-1, 1)


def load(root, folder, size=1.0):
    if not (folder / "pet.json").is_file():
        return load_skin(root, folder, size)
    spec = json.loads((folder / "pet.json").read_text(encoding="utf-8"))
    states = {}
    for name, state in spec["states"].items():
        right = [scaled(tk.PhotoImage(master=root, file=str(folder / f)), size) for f in state["frames"]]
        left = []
        for f in state["frames"]:
            mirrored = folder / (Path(f).stem + "_left.png")
            left.append(scaled(tk.PhotoImage(master=root, file=str(mirrored)), size) if mirrored.exists() else None)
        states[name] = {"right": right, "left": left if all(left) else right,
                        "ms": int(state.get("ms", 120)), "speed": float(state.get("speed", 0))}
    return spec, states


def frames(root, path):
    """Every frame of a GIF; a PNG gives its first picture, since Tk does not play APNG."""
    if path.suffix.lower() != ".gif":
        return [tk.PhotoImage(master=root, file=str(path))]
    found = []
    while len(found) < 240:
        try:
            found.append(tk.PhotoImage(master=root, file=str(path), format=f"gif -index {len(found)}"))
        except tk.TclError:
            break
    return found


def load_skin(root, folder, size=1.0):
    """A Deskling-style skin: idle, walk or working, waiting, done as .png or .gif, and an
    optional skin.json {"name", "height"}. Pictures are shown height points tall times size."""
    try:
        spec = json.loads((folder / "skin.json").read_text(encoding="utf-8"))
        height = min(max(float(spec.get("height") or 96), 16), 512)
    except (OSError, ValueError, TypeError, AttributeError):
        spec, height = {}, 96
    pictures = sorted(p for p in folder.iterdir() if p.suffix.lower() in (".png", ".gif"))
    states = {}
    for state, names in POSES:
        for path in (p for name in names for p in pictures if p.stem.lower() == name):
            try:
                right = [scaled(f, height * size / f.height()) for f in frames(root, path) if f.height()]
            except tk.TclError:
                continue
            if right:
                states[state] = {"right": right, "left": [mirror(f) for f in right], "ms": 100,
                                 "speed": 1.4 if state == "walk" else 0}
                break
    if "idle" not in states:
        raise KeyError("idle")
    return {"name": spec.get("name") or folder.name, "states": dict.fromkeys(states, {})}, states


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

    On macOS the pet also puts an icon in the menu bar, and on Windows in the
    notification area. Their choices come back through on_command(word, argument):
    dashboard, settings, quit, open <task key>, size <scale>, bubbles 0|1, visible 0|1,
    still 0|1, pet <folder>.
    """
    if MAC:
        return MacPet(root, on_click, name, on_command, config)
    if WINDOWS:
        return WinPet(root, on_click, name, on_command, config)
    config = config or {}
    return TkPet(root, on_click, name, config.get("size", 1.0), config.get("bubbles", True), config.get("still", False))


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


class Helper:
    """A helper program driven over pipes: JSON lines in, one word per line out.

    Messages sent before the program runs are kept, the latest of each kind, and
    the words it prints reach on_command on Tk's thread.
    """
    on_click = None

    def __init__(self, root, on_command=None, config=None):
        self.root, self.on_command = root, on_command
        self.proc, self.closed = None, False
        self.pending = {"config": {"config": config}} if config else {}
        self.lock = threading.Lock()
        self.clicks = queue.Queue()
        threading.Thread(target=self.start, daemon=True).start()
        self.job = root.after(100, self.poll)

    def command(self):
        """The program and its arguments, or None when it cannot run here."""
        return None

    def start(self):
        args = self.command()
        if not args:
            return  # The dashboard works without the helper.
        with self.lock:
            if self.closed:
                return
            try:
                self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1,
                                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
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
            if word == "click" and self.on_click:
                self.on_click()
            elif self.on_command:
                self.on_command(word, argument)
        self.job = self.root.after(100, self.poll)

    def running(self):
        """Whether the helper program is up, so its menu can bring the dashboard back."""
        return bool(self.proc and self.proc.poll() is None)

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
                self.pending[kind] = message  # Keep the latest until the helper is running.

    def tasks(self, summary, items):
        """The menu's task list: items are dicts with key, title and state."""
        self.send("tasks", {"tasks": {"summary": summary, "items": items}})

    def destroy(self):
        self.root.after_cancel(self.job)
        with self.lock:
            self.closed = True
            if self.proc:
                try:
                    self.proc.stdin.close()  # The helper quits when its input closes.
                except OSError:
                    pass
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()


class MacPet(Helper):
    """Runs the AppKit pet and passes it the dashboard's mood and messages."""

    def __init__(self, root, on_click, name=None, on_command=None, config=None):
        self.on_click = on_click
        self.folder = folder_for(name, skin=True)
        super().__init__(root, on_command, config)

    def command(self):
        helper = mac_helper()
        if not helper:
            return None  # No Xcode command line tools.
        folders = [self.folder, SKINS, PETS] + ([DESKLING_SKINS] if DESKLING_SKINS.is_dir() else [])
        return [str(helper), *map(str, folders)]

    def mood(self, state):
        self.send("mood", {"mood": state})

    def say(self, text, alert=False, done=False):
        self.send("say", {"say": text, "alert": alert, "done": done})

    def show(self, on):
        self.send("visible", {"config": {"visible": bool(on)}})

    def reachable(self):
        """Whether the user can open a hidden dashboard again: the pet and the menu bar icon live in the helper."""
        return self.running()


class WinTray(Helper):
    """The notification area icon on Windows: tray_win.ps1, which speaks the AppKit helper's
    protocol but leaves the pet itself to TkPet. It reads only config and tasks."""

    def __init__(self, root, on_command, folder, config=None):
        self.folder = folder
        super().__init__(root, on_command, config)

    def command(self):
        if not TRAY_SCRIPT.is_file():
            return None
        folders = [self.folder, SKINS, PETS] + ([DESKLING_SKINS] if DESKLING_SKINS.is_dir() else [])
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-Sta", "-WindowStyle", "Hidden", "-File", str(TRAY_SCRIPT), *map(str, folders)]

    def config(self, **values):
        for key, value in values.items():
            self.send(key, {"config": {key: value}})


class WinPet:
    """The Tk pet with a tray icon on Windows. Like the AppKit helper, it applies the tray's
    pet choices itself and then passes them to the dashboard to be saved. Hiding the pet
    keeps the tray icon."""

    def __init__(self, root, on_click, name=None, on_command=None, config=None):
        config = config or {}
        self.root, self.on_click, self.on_command = root, on_click, on_command
        self.folder = folder_for(name, skin=True)
        self.size, self.bubbles = config.get("size", 1.0), config.get("bubbles", True)
        self.still = config.get("still", False)
        self.pet = None
        self.tray = WinTray(root, self.command, self.folder, config)
        self.show(config.get("visible", True))

    def show(self, on):
        if on and not self.pet:
            try:
                self.pet = TkPet(self.root, self.on_click, str(self.folder), self.size, self.bubbles, self.still)
            except (IndexError, OSError, ValueError, KeyError, TypeError, tk.TclError):
                self.pet = None  # Unreadable pictures: the tray and dashboard still work.
        if self.pet:
            self.pet.show(on)
        self.tray.config(visible=bool(on))

    def command(self, word, argument):
        if word == "size":
            try:
                size = float(argument)
            except ValueError:
                return
            if size not in Settings.PET_SIZES:
                return
            self.size = size
            if self.pet and not self.relook(self.pet.folder, size):
                return
        elif word == "bubbles":
            self.bubbles = argument == "1"
            if self.pet:
                self.pet.bubbles = self.bubbles
        elif word == "still":
            self.still = argument == "1"
            if self.pet:
                self.pet.still = self.still
        elif word == "pet":
            folder = Path(argument)
            if not folder.is_absolute() or not is_pet(folder):
                return
            if self.pet and not self.relook(folder, self.size):
                return
            self.folder = folder
        if self.on_command:
            self.on_command(word, argument)

    def relook(self, folder, size):
        try:
            self.pet.look(folder, size)
        except (IndexError, OSError, ValueError, KeyError, TypeError, tk.TclError):
            return False
        return True

    def reachable(self):
        """Whether the user can open a hidden dashboard again, from the tray icon or the pet."""
        return self.tray.running() or bool(self.pet and self.pet.visible)

    def mood(self, state):
        if self.pet:
            self.pet.mood(state)

    def say(self, text, alert=False, done=False):
        if self.pet:
            self.pet.say(text, alert, done)

    def tasks(self, summary, items):
        self.tray.tasks(summary, items)

    def destroy(self):
        self.tray.destroy()
        if self.pet:
            self.pet.destroy()


class TkPet:
    def __init__(self, root, on_click, name=None, size=1.0, bubbles=True, still=False):
        self.root, self.on_click = root, on_click
        self.folder, self.size, self.bubbles, self.visible = folder_for(name, skin=True), size, bubbles, True
        self.still = still  # Stay in place: no wandering, and work without walking while busy.
        self.spec, self.states = load(root, self.folder, size)
        self.top = top = tk.Toplevel(root)
        top.attributes("-topmost", True)
        top.attributes("-transparentcolor", CLEAR)
        top.config(bg=CLEAR)
        top.overrideredirect(True)
        self.canvas = tk.Canvas(top, bg=CLEAR, highlightthickness=0)
        self.canvas.pack()
        self.font = font.Font(family="Malgun Gothic", size=-13, weight="bold")
        self.screen = root.winfo_screenwidth()
        self.x = self.screen - W - 120
        self.fit()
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

    def fit(self):
        """Size the window to the largest picture, with room above it for the badge and bubble."""
        pictures = [image for state in self.states.values() for image in state["right"]]
        self.W = max(W, max(image.width() for image in pictures) + 30)
        self.H = max(image.height() for image in pictures) + 90
        self.canvas.config(width=self.W, height=self.H)
        self.y = self.root.winfo_screenheight() - self.H - 46
        self.x = max(0, min(self.screen - self.W, self.x))

    def look(self, folder, size):
        """Change the pet or its size; the current pet stays when the new one cannot be read."""
        self.spec, self.states = load(self.root, folder, size)
        self.folder, self.size = folder, size
        self.fit()

    def show(self, on):
        self.visible = bool(on)
        if on:
            self.top.deiconify()
            self.top.attributes("-topmost", True)
        else:
            self.top.withdraw()

    def reachable(self):
        return self.visible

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
                self.x = max(0, min(self.screen - self.W, x + e.x_root - start))
                self.place()

    def up(self, e):
        moved = self.press and self.press[2]
        self.press = None
        if not moved:
            self.bubble_until = 0
            self.on_click()

    def place(self):
        self.top.geometry(f"{self.W}x{self.H}+{int(self.x)}+{int(self.y)}")

    def current(self):
        if self.time < self.done_until and "done" in self.states:
            return "done"
        if self.mode == "alert":
            return "alert" if "alert" in self.states else "idle"
        if self.press:
            return "idle"
        if self.mode == "busy" or (not self.still and self.rest <= 0):
            return "walk"
        return "sleep" if "sleep" in self.states and self.rest > 1500 else "idle"

    def step(self):
        if not self.visible:
            self.job = self.root.after(500, self.step)  # Nothing to draw while hidden.
            return
        self.time += TICK
        state = self.current()
        if state == "walk" and not self.still:
            speed = self.states["walk"]["speed"] or 1.6
            self.x += self.dir * speed * (1.5 if self.mode == "busy" else 1)
            if self.x <= 0 or self.x >= self.screen - self.W or random.random() < 0.003:
                self.dir *= -1
                self.x = max(0, min(self.screen - self.W, self.x))
            if self.mode != "busy" and self.rest <= 0:
                self.rest -= TICK
                if self.rest < -random.randint(6000, 16000):
                    self.rest = random.randint(6000, 20000)
        elif self.mode == "idle":
            self.rest -= TICK
            if self.still and self.rest <= 0:
                self.rest = random.randint(6000, 20000)  # Rest again instead of setting off on a walk.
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
        bottom = self.H - 4 - hop
        mid = self.W / 2
        c.create_image(mid, bottom, image=image, anchor="s")
        top = bottom - image.height()
        if self.mode == "alert":
            c.create_oval(mid - 12, top - 26, mid + 12, top - 2, fill="#E8455A", outline="#FFFFFF", width=2)
            c.create_text(mid, top - 14, text="!", fill="#FFFFFF", font=self.font)
            top -= 28
        if self.bubbles and self.bubble and self.time < self.bubble_until:
            self.draw_bubble(mid, top - 6)

    def draw_bubble(self, mid, bottom):
        c = self.canvas
        item = c.create_text(mid, 0, text=self.bubble, width=self.W - 28, font=self.font,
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
