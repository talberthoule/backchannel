"""Check Android playback isolation using a synthetic source at a separate UID."""
import asyncio
import math
import re
import time

PLAYER = "page.backchannel.tone"


async def start_player(driver, mode):
    if mode not in ("allowed", "blocked"):
        raise ValueError("Unexpected test player mode")
    await driver.execute_shell(f"am force-stop {PLAYER}")
    await driver.execute_shell(f"am instrument -e mode {mode} {PLAYER}/.Player")
    return await playing(driver, mode)


async def playing(driver, mode):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        status = await driver.execute_shell(f"run-as {PLAYER} cat files/playing 2>/dev/null || true")
        match = re.fullmatch(rf"{mode} (\d+) (\d+)", status.strip())
        if match:
            return int(match[1]), int(match[2])
        await asyncio.sleep(0.3)
    raise RuntimeError("Independent test player did not report playback")


def amplitude(samples, hz):
    # Project a central second onto the two known tones, away from startup jitter.
    start = (len(samples) - 48000) // 2
    window = samples[start:start + 48000]
    step = 2 * math.pi * hz / 48000
    real = sum(value * math.cos(step * i) for i, value in enumerate(window))
    imag = sum(value * math.sin(step * i) for i, value in enumerate(window))
    return 2 * math.hypot(real, imag) / len(window)


def check_audio(samples, expected_hz):
    peak = max(abs(s) for s in samples)
    if expected_hz is None:
        if peak > 1:
            raise RuntimeError("Blocked audio appeared in the WAV")
        return peak
    wanted = amplitude(samples, expected_hz)
    other = amplitude(samples, 660 if expected_hz == 440 else 440)
    print(f"{expected_hz} Hz amplitude {wanted:.1f}, other source {other:.1f}", flush=True)
    if wanted < 100 or other > 0.05 * wanted:
        raise RuntimeError("Wrong source or mixed audio in the WAV")
    return peak
