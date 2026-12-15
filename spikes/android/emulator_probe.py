"""Artemis UI checks on a disposable, English-language Android emulator."""
import argparse
import asyncio
from contextlib import AsyncExitStack
from io import BytesIO
import json
import re
from pathlib import Path
from statistics import median
import struct
import subprocess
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


async def report_services(driver):
    # Observe the system image independently of ML Kit's feature status.
    for pkg in ("com.android.vending", "com.google.android.gms", "com.google.android.aicore"):
        installed = await driver.execute_shell(f"pm list packages {pkg}")
        present = "package:" + pkg in installed.splitlines()
        print(pkg, "installed" if present else "absent", flush=True)


def sample_counters(rows):
    # Only accept numeric telemetry. A model name or response is not a metric.
    for row in rows:
        for field in ("generation_ms", "input_tokens", "total_token_limit"):
            value = row.get(field)
            if value is not None and (type(value) is not int or not 0 <= value <= 2**31 - 1):
                raise RuntimeError("Invalid Nano measurement")
        count, limit = row.get("input_tokens"), row.get("total_token_limit")
        skipped = row.get("no_output_space") is True
        if limit == 0 or skipped != (count is not None and limit is not None and count >= limit):
            raise RuntimeError("Inconsistent Nano token limit")
        if skipped and ("generation_ms" in row or "schema_valid" in row):
            raise RuntimeError("Unexpected generation for skipped request")
    limits = {row["total_token_limit"] for row in rows if row.get("total_token_limit") is not None}
    if len(limits) > 1:
        raise RuntimeError("Nano token limit changed during the sweep")
    valid = [r for r in rows if r.get("schema_valid") is True]
    inputs = [r["input_tokens"] for r in valid if r.get("input_tokens") is not None]
    times = [r["generation_ms"] for r in valid if r.get("generation_ms") is not None]
    return (f"total token limit {next(iter(limits), 'unknown')}, "
            f"skipped for length {sum(r.get('no_output_space') is True for r in rows)}, "
            f"largest valid input in tokens {max(inputs, default='unknown')}, "
            f"median valid generation in ms {median(times) if times else 'unknown'}")


def summarize_synthetic(raw, status):
    # Print only counters, never a generated answer, transcript or an arbitrary field.
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if not rows or len(rows) > 21 or any(not isinstance(row, dict) or row.get("private") is not False
                                         for row in rows):
        raise RuntimeError("Missing or non-synthetic Nano report")
    if any(type(row.get("fixture")) is not int for row in rows) or {row["fixture"] for row in rows} != {1, 2, 3}:
        raise RuntimeError("Incomplete Nano fixture set")
    valid = sum(row.get("schema_valid") is True for row in rows)
    if not status.endswith(f" {valid} of {len(rows)} schema valid"):
        raise RuntimeError("Nano totals disagree with the UI")
    print("Synthetic Nano", sample_counters(rows), flush=True)
    matches = sum(row.get("schema_valid") is True and row.get("expected_detection") is True for row in rows)
    positive = [row for row in rows if row["fixture"] in (1, 2)]
    buyer = sum(row.get("schema_valid") is True and row.get("buyer_attributed") is True for row in positive)
    print(f"Synthetic detection matches {matches}/{len(rows)}, buyer attribution {buyer}/{len(positive)}",
          flush=True)


def feature_statuses(raw):
    expected = ("speech_basic", "speech_advanced", "conversation_summary", "structured_output")
    states = ("unavailable", "downloadable", "downloading", "available", "timeout", "unknown", "error")
    result = json.loads(raw)
    if not isinstance(result, dict) or result.keys() != set(expected):
        raise RuntimeError("Unexpected capability report")
    if result["structured_output"] in ("downloadable", "downloading"):
        raise RuntimeError("Invalid structured output capability")
    if not all(result[key] in states for key in expected):
        raise RuntimeError("Invalid capability status")
    return ", ".join(f"{key}={result[key]}" for key in expected)


async def check_nano(driver, nano_only):
    await tap(driver, "Test Nano")
    result = await find(driver, r"Nano (unavailable|requires download|downloading|finished.*|error.*|status unknown)",
                        timeout=1600 if nano_only else 100)
    status = result["text"]
    if not re.fullmatch(r"Nano (unavailable|requires download|downloading|finished . [0-9]{1,2} of [0-9]{1,2} schema valid)", status):
        raise RuntimeError("Inconclusive Nano availability")
    print(status, flush=True)
    features = await driver.execute_shell(f"run-as {APP} cat files/features.json")
    print("ML Kit features", feature_statuses(features), flush=True)
    if status.startswith("Nano finished"):
        raw = await driver.execute_shell(f"run-as {APP} cat files/nano.jsonl")
        summarize_synthetic(raw, status)
    return status


async def erase(driver):
    # All fixture paths belong to this freshly installed emulator-only probe.
    # A nonempty directory makes one deletion fail without changing permissions.
    await driver.execute_shell(f"run-as {APP} mkdir files/1.txt files/1.txt/child")
    await driver.execute_shell(f"run-as {APP} touch files/2.txt files/3.txt")
    await tap(driver, "Erase local probe data")
    await find(driver, r"Erase incomplete\. Retry or clear app storage\.")
    listing = f"run-as {APP} ls -A files"
    if (await driver.execute_shell(listing)).strip() != "1.txt":
        raise RuntimeError("Erasure did not isolate the blocked fixture")
    await driver.execute_shell(f"run-as {APP} rmdir files/1.txt/child")
    await tap(driver, "Erase local probe data")
    await find(driver, "Ready")
    if (await driver.execute_shell(listing)).strip():
        raise RuntimeError("Probe files remained after erasure")
    print("Verified incomplete erasure warning, retry and empty probe directory", flush=True)


async def install(driver, serial, apk, player, cleanup):
    nano_only = player is None
    packages = [(APP, apk)] if nano_only else [(APP, apk), (PLAYER, player)]
    for package, path in packages:
        if "package:" in await driver.execute_shell(f"pm path {package} 2>/dev/null || true"):
            raise RuntimeError("A fresh AVD with no existing probes is required")
        # A model-only check needs no audio, projection or notification grant.
        flags = [] if nano_only else ["-g"]
        subprocess.run(["adb", "-s", serial, "install", *flags, str(path)], check=True)
        cleanup.callback(subprocess.run, ["adb", "-s", serial, "uninstall", package], check=True)


async def playback_checks(driver, serial):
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
        for prop in ("ro.product.model", "ro.build.version.release", "ro.build.version.sdk", "ro.product.cpu.abi"):
            print(prop, await driver.execute_shell("getprop " + prop), flush=True)
        await report_services(driver)
        await install(driver, serial, apk, player, cleanup)
        await driver.launch_app(APP)
        status = await check_nano(driver, player is None)
        if player is not None:
            await playback_checks(driver, serial)
        elif status == "Nano unavailable":
            # A fresh device can initially lack its AICore configuration.
            await asyncio.sleep(45)
            await driver.execute_shell(f"am force-stop {APP}")
            await driver.launch_app(APP)
            await check_nano(driver, True)
        await erase(driver)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serial")
    parser.add_argument("apk", type=Path)
    parser.add_argument("player", type=Path, nargs="?")
    parser.add_argument("--nano-only", action="store_true")
    args = parser.parse_args()
    if args.nano_only != (args.player is None):
        parser.error("provide either the test player APK or --nano-only")
    player = args.player.resolve(strict=True) if args.player else None
    asyncio.run(probe(args.serial, args.apk.resolve(strict=True), player))
