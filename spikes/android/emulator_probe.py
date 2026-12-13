"""Only for a disposable, English-language AOSP emulator. No models or cloud."""
import asyncio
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


async def capture(driver, serial, label, mode):
    await tap(driver, label)
    # Only on this clean emulator, only for our synthetic tone source.
    await tap(driver, "Start now|Start recording|Share screen", ("com.android.systemui", "android"))
    outcome = await find(driver, rf"({mode} · .*|Capture failed.*|Capture unavailable.*)", timeout=40)
    print(outcome["text"], flush=True)
    if not outcome["text"].startswith(mode):
        raise RuntimeError("Capture could not run")
    raw = subprocess.check_output(["adb", "-s", serial, "exec-out", "run-as", APP, "cat", "files/probe.wav"])
    with wave.open(BytesIO(raw)) as data:
        frames = data.getnframes()
        assert data.getnchannels() == 1 and data.getsampwidth() == 2 and data.getframerate() == 48000
        assert 6 * 48000 <= frames <= 8 * 48000
        peak = max(abs(v[0]) for v in struct.iter_unpack("<h", data.readframes(frames)))
    print(f"{mode} WAV · {frames} frames · peak {peak}", flush=True)
    return peak


async def probe(serial, apk):
    if not re.fullmatch(r"emulator-\d+", serial):
        raise RuntimeError("Only an Android emulator is permitted")
    driver = AndroidAdbDriver(serial, AdbClient())
    await driver.connect()
    if (await driver.execute_shell("getprop ro.kernel.qemu")).strip() != "1":
        raise RuntimeError("Refusing to run on a physical device")
    # The runner provisions a new AVD, with no accounts or meetings.
    for prop in ("ro.product.model", "ro.build.version.release", "ro.build.version.sdk"):
        print(prop, await driver.execute_shell("getprop " + prop), flush=True)
    subprocess.run(["adb", "-s", serial, "install", "-g", str(apk)], check=True)
    try:
        await driver.launch_app(APP)
        await tap(driver, "Test Nano")
        nano = await find(driver, "Nano (unavailable|requires download|downloading|finished.*|error.*|status unknown)", timeout=70)
        print(nano["text"], flush=True)
        positive = await capture(driver, serial, "Record test tone", "tone")
        blocked = await capture(driver, serial, "Test blocked audio", "blocked")
        await tap(driver, "Erase local probe data")
        await find(driver, "Ready")
        assert positive > 100 and blocked <= 1, "Eligible and blocked playback did not separate"
        assert not nano["text"].startswith(("Nano error", "Nano status unknown")), "Inconclusive availability"
    finally:
        await driver.stop_app(APP)
        await driver.disconnect()


if __name__ == "__main__":
    asyncio.run(probe(sys.argv[1], Path(sys.argv[2]).resolve(strict=True)))
