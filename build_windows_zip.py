"""Build the Windows ZIP and stage the same files for the setup executable."""
import os
from pathlib import Path
import shutil
import sys
import sysconfig
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parent
FOLDER = "AI Work Monitor"
SOURCES = ("dashboard.pyw", "monitor.py", "claude_hooks.py", "monitor_hook.py", "opener.py", "sources.py",
           "macwindow.py", "mac_entry.py", "pet.py", "tray_win.ps1", "win_entry.py", "todos.py", "desktop.py", "updates.py", "app.ico",
           "Codex-실행.cmd", "LICENSE")


def files():
    pets = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "pets").rglob("*")
                  if p.is_file() and p.suffix in (".png", ".json"))
    return list(SOURCES) + pets


def runtime_files(python, library):
    required = ("python.exe", "pythonw.exe", f"{library}.dll", "LICENSE.txt",
                "DLLs/_tkinter.pyd", "Lib/encodings/__init__.py", "tcl")
    for name in required:
        if not (python / name).exists():
            raise ValueError(f"Full Windows CPython installation with Tcl/Tk required: missing {name}")

    binaries = [python / name for name in ("python.exe", "pythonw.exe", "LICENSE.txt")]
    binaries.extend(sorted(python.glob("*.dll")))
    yield from binaries
    excluded = {"__pycache__", "site-packages", "test", "tests", "idlelib", "ensurepip"}
    for directory in ("DLLs", "Lib", "tcl"):
        for path in sorted((python / directory).rglob("*")):
            if (path.is_file() and not excluded.intersection(path.relative_to(python).parts)
                    and path.suffix not in {".pyc", ".lib"}):
                yield path


def build(destination, python, library):
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in files():
            archive.write(ROOT / name, f"{FOLDER}/{name}")
        for path in runtime_files(python, library):
            name = path.relative_to(python).as_posix()
            archive.write(path, f"{FOLDER}/runtime/{name}")
        # Use only the bundled standard library and app, even on PCs with Python installed.
        archive.writestr(f"{FOLDER}/runtime/{library}._pth", ".\nDLLs\nLib\n..\n")


def main():
    if sys.platform != "win32" or sys.implementation.name != "cpython":
        raise SystemExit("Build with full Windows CPython 3.11 or newer, including Tcl/Tk.")
    if sys.version_info < (3, 11):
        raise SystemExit("Build with Python 3.11 or newer.")
    if sysconfig.get_platform() != "win-amd64":
        raise SystemExit("Build with 64-bit x86 Windows CPython.")
    import tkinter

    tkinter.Tcl()
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dist) as temporary:
        temp = Path(temporary)
        archive_path = temp / "AI-Work-Monitor-Windows.zip"
        build(archive_path, Path(sys.base_prefix), "python" + sys.winver.replace(".", ""))
        with zipfile.ZipFile(archive_path) as archive:
            archive.extractall(temp / "windows")
        staged = dist / "windows"
        if staged.exists():
            shutil.rmtree(staged)
        (temp / "windows").rename(staged)
        os.replace(archive_path, dist / archive_path.name)


if __name__ == "__main__":
    main()
