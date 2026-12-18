"""Package the sources that run on Windows with the user's own Python (install.ps1 unpacks this)."""
from pathlib import Path
import zipfile


ROOT = Path(__file__).resolve().parent
FOLDER = "AI Work Monitor"
# Keep in step with the [Files] section of windows/AI-Work-Monitor.iss.
SOURCES = ("dashboard.pyw", "monitor.py", "claude_hooks.py", "monitor_hook.py", "opener.py", "sources.py",
           "macwindow.py", "pet.py", "tray_win.ps1", "win_entry.py", "win_todos.py", "Codex-실행.cmd", "LICENSE")


def files():
    pets = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "pets").rglob("*")
                  if p.is_file() and p.suffix in (".png", ".json"))
    return list(SOURCES) + pets


def build(destination):
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in files():
            archive.write(ROOT / name, f"{FOLDER}/{name}")


if __name__ == "__main__":
    build(ROOT / "AI-Work-Monitor-Windows.zip")
