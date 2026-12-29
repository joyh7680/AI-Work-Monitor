"""Package the shared sources for Finder, preserving Unix modes on any build host."""
from pathlib import Path
import plistlib
import stat
import struct
import zipfile
import zlib


ROOT = Path(__file__).resolve().parent
APP = "AI Work Monitor.app/Contents"
EXECUTABLE = "AIWorkMonitor"
INFO = {
    "CFBundleDevelopmentRegion": "ko",
    "CFBundleExecutable": EXECUTABLE,
    "CFBundleDisplayName": "AI 작업 현황",
    "CFBundleName": "AI Work Monitor",
    "CFBundleIdentifier": "local.aiworkmonitor.dashboard",
    "CFBundlePackageType": "APPL",
    "CFBundleInfoDictionaryVersion": "6.0",
    "CFBundleShortVersionString": "1.2.0",
    "CFBundleVersion": "4",
    "CFBundleIconFile": "Monitor.icns",
    "NSHighResolutionCapable": True,
    # Other apps open the dashboard with aiworkmonitor://show?tab=attention.
    "CFBundleURLTypes": [{"CFBundleURLName": "AI Work Monitor", "CFBundleURLSchemes": ["aiworkmonitor"]}],
}
SOURCES = ("dashboard.pyw", "monitor.py", "claude_hooks.py", "monitor_hook.py", "opener.py", "pet.py",
           "pet_mac.swift", "sources.py", "macwindow.py", "mac_entry.py", "todos.py", "desktop.py", "updates.py")


def uint(value):
    return struct.pack(">I", value)


def png_chunk(kind, data):
    return uint(len(data)) + kind + data + uint(zlib.crc32(kind + data))


def icon_png(size):
    # Draw the dashboard's three bars at the target icon resolution.
    scale = size / 32
    lines = bytearray()
    for j in range(size):
        lines.append(0)
        y = abs((j + .5) / scale - 16)
        for i in range(size):
            x = (i + .5) / scale
            corner = max(0, abs(x-16)-8)**2 + max(0, y-8)**2
            if corner > 36:
                lines.extend((0, 0, 0, 0))
            elif (7 <= x < 11 and y < 4) or (14 <= x < 18 and y < 10) or (21 <= x < 25 and y < 6.5):
                lines.extend((99, 226, 196, 255))
            else:
                lines.extend((16, 62, 67, 255))
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header)
            + png_chunk(b"IDAT", zlib.compress(lines)) + png_chunk(b"IEND", b""))


def app_icon():
    icons = bytearray()
    for kind, size in [(b"icp4",16), (b"icp5",32), (b"icp6",64), (b"ic07",128),
                       (b"ic08",256), (b"ic09",512), (b"ic10",1024)]:
        data = icon_png(size)
        icons.extend(kind + uint(len(data)+8) + data)
    return b"icns" + uint(len(icons)+8) + icons


def ico():
    """The same picture as a Windows .ico, for the shortcuts."""
    images = [(size, icon_png(size)) for size in (16, 24, 32, 48, 256)]
    header, offset = struct.pack("<HHH", 0, 1, len(images)), 6 + 16*len(images)
    for size, data in images:
        header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return header + b"".join(data for _, data in images)


def build(destination):
    def source(name):
        return (ROOT / name).read_text(encoding="utf-8").encode("utf-8")

    with zipfile.ZipFile(destination, "w") as archive:
        def add(name, data, mode=0o644):
            item = zipfile.ZipInfo(name)
            item.create_system = 3
            item.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(item, data, compress_type=zipfile.ZIP_DEFLATED)

        add(f"{APP}/Info.plist", plistlib.dumps(INFO))
        add(f"{APP}/MacOS/{EXECUTABLE}", source("macos/AIWorkMonitor"), 0o755)
        add(f"{APP}/Resources/Monitor.icns", app_icon())
        for name in SOURCES + ("LICENSE",):
            add(f"{APP}/Resources/{name}", source(name))
        for path in sorted((ROOT / "pets").rglob("*")):
            if path.is_file() and path.suffix in (".png", ".json", ".txt", ".md"):
                add(f"{APP}/Resources/{path.relative_to(ROOT).as_posix()}", path.read_bytes())
        add("사용 안내.txt", source("macos/사용 안내.txt"))


if __name__ == "__main__":
    build(ROOT / "AI-Work-Monitor-macOS.zip")
