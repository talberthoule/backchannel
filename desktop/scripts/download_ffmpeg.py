"""Download a self-contained LGPL ffmpeg build into desktop/ffmpeg.

Windows and Linux desktop bundles ship this binary so audio conversion
(webm voice recordings, mp3/m4a imports) works without a system ffmpeg.
macOS bundles stay ffmpeg-free, matching docs/releasing.md.
"""

import hashlib
import io
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

DEST = Path(__file__).resolve().parent.parent / "ffmpeg"

# Month-end releases have a longer retention window than daily releases.
_RELEASE = "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45"
WINDOWS_URL = f"{_RELEASE}/ffmpeg-N-129410-g7deb6639f9-win64-lgpl.zip"
LINUX_URL = f"{_RELEASE}/ffmpeg-N-129410-g7deb6639f9-linux64-lgpl.tar.xz"
SHA256 = {
    WINDOWS_URL: "b63089a6e0f4f5d15f5e7f84b230277dedbe1d5db23f0ab0b21200589ce58237",
    LINUX_URL: "0b657db17dd40917b19e8cf79a5c8808f15f1d9c21150d731df4fd9bb6ecba8b",
}


def build_url() -> str | None:
    if sys.platform == "win32":
        return WINDOWS_URL
    if sys.platform.startswith("linux"):
        return LINUX_URL
    return None


def binary_name() -> str:
    return "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"


def main() -> None:
    target = DEST / binary_name()
    url = build_url()
    if url is None:
        print("no bundled ffmpeg for this platform; skipping")
        return
    DEST.mkdir(parents=True, exist_ok=True)
    print(f"downloading {url}")
    with urllib.request.urlopen(url, timeout=120) as resp:
        archive = resp.read(200 * 1024 * 1024)
    if hashlib.sha256(archive).hexdigest() != SHA256[url]:
        raise ValueError("FFmpeg archive SHA-256 mismatch")
    payload = io.BytesIO(archive)
    if url.endswith(".zip"):
        with zipfile.ZipFile(payload) as zf:
            binary = next(n for n in zf.namelist() if n.endswith("bin/ffmpeg.exe"))
            target.write_bytes(zf.read(binary))
            license_member = next(
                (n for n in zf.namelist() if n.endswith("LICENSE.txt")), None
            )
            if license_member:
                (DEST / "LICENSE.txt").write_bytes(zf.read(license_member))
    else:
        with tarfile.open(fileobj=payload, mode="r:xz") as tf:
            binary = next(m for m in tf.getmembers() if m.isfile() and m.name.endswith("/bin/ffmpeg"))
            binary.name = binary_name()
            tf.extract(binary, DEST, filter="data")
            license_member = next(
                (m for m in tf.getmembers() if m.isfile() and m.name.endswith("/LICENSE.txt")), None
            )
            if license_member:
                license_member.name = "LICENSE.txt"
                tf.extract(license_member, DEST, filter="data")
    print(f"extracted ffmpeg to {target}")


if __name__ == "__main__":
    main()
