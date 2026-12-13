"""Only for a disposable, English-language AOSP emulator. No models or cloud."""
import asyncio
from contextlib import AsyncExitStack
from io import BytesIO
import re
from pathlib import Path
import struct
import subprocess
import sys
import time
import wave
import xml.etree.ElementTree as ET

from adbutils import AdbClient
from artemis.drivers.android.adb_driver import AndroidAdbDriver

from player_probe import PLAYER, check_audio, playing, start_player

APP = "page.backchannel.spike"


async def screen(driver):
    xml = await driver.execute_shell("uiautomator dump /data/local/tmp/bc-ui.xml >/dev/null && cat /data/local/tmp/bc-ui.xml")
    if "<hierarchy" not in xml:
        return []
    return [node.attrib for node in ET.fromstring(xml[xml.index("<hierarchy"):]).iter("node")]


async def find(driver, pattern, packages=(APP,), timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for node in await screen(driver):
            if node.get("package") in packages and re.fullmatch(pattern, node.get("text", ""), re.I):
                return node
        await asyncio.sleep(0.4)
    raise RuntimeError(f"Could not find {pattern} in the expected app")


async def tap(driver, label, packages=(APP,)):
    node = await find(driver, label, packages)
    left, top, right, bottom = map(int, re.findall(r"\d+", node["bounds"]))
    if not await driver.tap((left + right) // 2, (top + bottom) // 2):
        raise RuntimeError("Artemis could not tap " + label)


async def capture(driver, serial, label, mode, expected_hz, player_mode):
    uid, start = await playing(driver, player_mode)
    await tap(driver, label)
    # Only on this clean emulator, only for our synthetic tone source.
    await tap(driver, "Start now|Start recording|Share screen", ("com.android.systemui", "android"))
    outcome = await find(driver, rf"({re.escape(mode)} · .*|Capture failed.*|Capture unavailable.*)", timeout=40)
    print(outcome["text"], flush=True)
    if not outcome["text"].startswith(mode):
        raise RuntimeError("Capture could not run")
    raw = subprocess.check_output(["adb", "-s", serial, "exec-out", "run-as", APP, "cat", "files/probe.wav"])
    with wave.open(BytesIO(raw)) as data:
        frames = data.getnframes()
        if (data.getnchannels(), data.getsampwidth(), data.getframerate()) != (1, 2, 48000):
            raise RuntimeError("Unexpected recording format")
        if not 6 * 48000 <= frames <= 8 * 48000:
            raise RuntimeError("Unexpected recording duration")
        pcm = data.readframes(frames)
        if len(pcm) != frames * 2:
            raise RuntimeError("Truncated WAV")
        peak = check_audio([v[0] for v in struct.iter_unpack("<h", pcm)], expected_hz)
    final_uid, end = await playing(driver, player_mode)
    if final_uid != uid or end - start < 4 * 48000:
        raise RuntimeError("Independent playback stopped during the recording")
    print(f"{mode} WAV · {frames} frames · peak {peak}", flush=True)


async def probe(serial, apk, player):
    if not re.fullmatch(r"emulator-\d+", serial):
        raise RuntimeError("Only an Android emulator is permitted")
    driver = AndroidAdbDriver(serial, AdbClient())
    await driver.connect()
    async with AsyncExitStack() as cleanup:
        cleanup.push_async_callback(driver.disconnect)
        if (await driver.execute_shell("getprop ro.kernel.qemu")).strip() != "1":
            raise RuntimeError("Refusing to run on a physical device")
        # The runner provisions a new AVD, with no accounts or meetings.
        for prop in ("ro.product.model", "ro.build.version.release", "ro.build.version.sdk"):
            print(prop, await driver.execute_shell("getprop " + prop), flush=True)
        for package, path in ((APP, apk), (PLAYER, player)):
            if "package:" in await driver.execute_shell(f"pm path {package} 2>/dev/null || true"):
                raise RuntimeError("A fresh AVD with no existing probes is required")
            subprocess.run(["adb", "-s", serial, "install", "-g", str(path)], check=True)
            cleanup.callback(subprocess.run, ["adb", "-s", serial, "uninstall", package], check=True)
        await driver.launch_app(APP)
        await tap(driver, "Test Nano")
        nano = await find(driver, "Nano (unavailable|requires download|downloading|finished.*|error.*|status unknown)", timeout=70)
        print(nano["text"], flush=True)
        if nano["text"].startswith(("Nano error", "Nano status unknown")):
            raise RuntimeError("Inconclusive Nano availability")
        uid, _ = await start_player(driver, "allowed")
        own_uid = int((await driver.execute_shell(f"run-as {APP} id -u")).strip())
        if own_uid == uid:
            raise RuntimeError("Independent playback must use a separate UID")
        print("Confirmed distinct playback and probe UIDs", flush=True)
        label = r"Record test player 0\.1"
        await capture(driver, serial, label, PLAYER, 660, "allowed")
        await capture(driver, serial, "Record test tone", "tone", 440, "allowed")
        await capture(driver, serial, "Test blocked audio", "blocked", None, "allowed")
        await start_player(driver, "blocked")
        await capture(driver, serial, label, PLAYER, None, "blocked")
        await tap(driver, "Erase local probe data")
        await find(driver, "Ready")
        if (await driver.execute_shell(f"run-as {APP} ls files")).strip():
            raise RuntimeError("Probe files remained after erasure")


if __name__ == "__main__":
    asyncio.run(probe(sys.argv[1], Path(sys.argv[2]).resolve(strict=True), Path(sys.argv[3]).resolve(strict=True)))
