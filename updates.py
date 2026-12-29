"""Look for a newer release on GitHub. Only a plain download of the public release list; nothing is sent."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

VERSION = "1.2.0-beta.2"
REPO = "joyh7680/AI-Work-Monitor"
RELEASES = f"https://api.github.com/repos/{REPO}/releases?per_page=10"
PAGE = f"https://github.com/{REPO}/releases"
RAW = f"https://raw.githubusercontent.com/{REPO}/main"


def install_command(tag, script=Path(__file__).resolve(), windows=sys.platform == "win32"):
    """The command that replaces this copy, or None when the install script did not put it here.

    It would then add a second copy, or break the uninstaller of the setup program."""
    if windows:
        home = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "AI Work Monitor"
        if script.parent != home or (home / "unins000.exe").exists():
            return None
        return f"$env:AIWM_VERSION='{tag}'; irm {RAW}/install.ps1 | iex"
    app = next((p for p in script.parents if p.suffix == ".app"), None)
    if app not in [root / "Applications" / "AI Work Monitor.app" for root in (Path("/"), Path.home())]:
        return None
    return f"curl -fsSL {RAW}/install.sh | AIWM_VERSION={tag} bash"


def parse(version):
    """A sortable form of 1.2.0 or 1.2.0-beta.3 (a beta comes before its release); None for anything else."""
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)(?:-beta\.(\d+))?", str(version))
    return match and (*map(int, match.groups()[:3]), int(match[4]) if match[4] else float("inf"))


def newest(releases):
    found = [r["tag_name"] for r in releases if isinstance(r, dict) and not r.get("draft") and parse(r.get("tag_name"))]
    return max(found, key=parse, default=None)


def check(current=VERSION):
    """The tag of a newer release, "" when there is none, or None when it could not be found out."""
    curl = shutil.which("curl")  # Comes with macOS and Windows 10, and brings its own certificates.
    if not curl:
        return None
    try:
        out = subprocess.run([curl, "-fsSL", "--max-time", "10", RELEASES], capture_output=True, timeout=15, check=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        tag = newest(json.loads(out))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return None
    return tag if tag and parse(tag) > parse(current) else ""
