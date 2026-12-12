"""Exercise a packaged application in a temporary profile with public German audio.

Requires httpx, websockets and soundfile. Only aggregate results are printed.
The script uses the app's first-run downloads and never opens an existing profile.
"""

import argparse
import asyncio
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import time
from urllib.request import urlopen

import httpx
import soundfile as sf
import websockets

from smoke_test import stop_process, wait_for_health

# Google FLEURS, German test set, CC BY 4.0. Stream only up to this example.
SAMPLE = "10243976286554101786.wav"
DIGEST = "d202053a0385cd44a3fab0d5d7b8df0d9eb8a3518f2e5fdde73d1eedc0c2ba3a"
DATASET = (
    "https://huggingface.co/datasets/google/fleurs/resolve/"
    "70bb2e84b976b7e960aa89f1c648e09c59f894dd/data/de_de/audio/test.tar.gz"
)
WORDS = {"kanadas", "zweisprachige", "hauptstadt", "reihe", "kunstgalerien",
         "museen", "vergangenheit", "gegenwart", "zeichnet", "durch"}
V3 = "local-parakeet-tdt-0.6b-v3"
LIVE = "local-parakeet-v3-live"
TURBO = "local-whisper-large-v3-turbo"


def german_clip():
    with urlopen(DATASET, timeout=90) as response, tarfile.open(fileobj=response, mode="r|gz") as tar:
        for entry in tar:
            if entry.isfile() and Path(entry.name).name == SAMPLE:
                raw = tar.extractfile(entry).read(1_000_000)
                if hashlib.sha256(raw).hexdigest() != DIGEST:
                    raise ValueError("Unexpected FLEURS sample")
                audio, rate = sf.read(io.BytesIO(raw), dtype="float32")
                if rate != 16000 or audio.ndim != 1:
                    raise ValueError("Expected mono 16 kHz audio")
                output = io.BytesIO()
                sf.write(output, audio, rate, format="WAV", subtype="PCM_16")
                pcm, _ = sf.read(io.BytesIO(output.getvalue()), dtype="int16")
                return output.getvalue(), pcm.tobytes()
    raise ValueError("Missing FLEURS example")


def matched(lines):
    return len(set(re.findall(r"\w+", " ".join(lines).casefold())) & WORDS)


def fresh_env(folder):
    allowed = {
        # PostgreSQL on Windows grants a temporary profile ACL to USERNAME
        # before it re-executes under a restricted token on hosted runners.
        "SYSTEMROOT", "SYSTEMDRIVE", "USERNAME", "USERPROFILE", "LOCALAPPDATA", "WINDIR",
        "PROGRAMDATA", "COMSPEC", "APPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "TEMP", "TMP", "TMPDIR", "PATH", "PATHEXT", "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE", "HOME", "USER", "LANG",
    }
    return {
        **{k: v for k, v in os.environ.items() if k.upper() in allowed},
        "BACKCHANNEL_HEADLESS": "1", "BACKCHANNEL_DATA_DIR": str(folder),
        "HF_HOME": str(folder / "hf"), "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1", "HF_HUB_DISABLE_XET": "1",
    }


async def live(port, session, pcm):
    captions = []
    origin = f"http://127.0.0.1:{port}"
    async with websockets.connect(f"ws://127.0.0.1:{port}/ws/{session}", origin=origin) as ws:
        async def listen():
            async for message in ws:
                event = json.loads(message)
                if event.get("type") == "interim_transcript":
                    captions.append(event["data"]["text"])
                if event.get("type") == "status" and event["data"].get("state") == "completed":
                    return

        reader = asyncio.create_task(listen())
        try:
            await ws.send(json.dumps({"type": "track_state", "track": 1, "active": False}))
            frames = pcm + bytes(64000)
            for start in range(0, len(frames), 3200):
                await ws.send(b"\x00" + frames[start:start + 3200])
                await asyncio.sleep(0.1)
            await asyncio.sleep(5)
            await ws.send(json.dumps({"type": "stop", "drain": "minimal"}))
            await asyncio.wait_for(reader, 90)
        finally:
            reader.cancel()
    return captions


def check_session(request, path, label):
    lines = request("GET", path + "/transcripts")
    usage = request("GET", path + "/token-usage")
    count = matched([entry["text"] for entry in lines])
    print(f"{label} saved {len(lines)} entries with {count} German reference words", flush=True)
    if count < 3 or usage["total_tokens"]:
        raise RuntimeError("Expected German text and zero billed tokens")


def warm_up(request, model, wav):
    request("PATCH", "/diagnostics/transcription/config", json={
        "batch_model_id": model, "live_preview_model_id": LIVE, "language": "de",
    })
    path = "/sessions/" + request("POST", "/sessions", json={"name": "Public speech check"})["id"]
    request("POST", path + "/import/audio", files={"file": ("sample.wav", wav, "audio/wav")})
    deadline = time.monotonic() + 420
    while time.monotonic() < deadline:
        job = request("GET", path + "/import/audio/status")
        if job["status"] == "completed":
            break
        if job["status"] not in ("queued", "running"):
            raise RuntimeError(f"{model} import failed")
        time.sleep(2)
    else:
        raise TimeoutError("Speech import timeout")
    downloads = request("GET", "/model-downloads")["downloads"]
    if not any(d["key"] == "asr:" + model and d["state"] == "installed" and d["downloaded"] > 0
               for d in downloads):
        raise RuntimeError(f"Missing first-run download status for {model}")
    check_session(request, path, model)


def verify(port, wav, pcm):
    origin = f"http://127.0.0.1:{port}"
    with httpx.Client(base_url=origin + "/api", headers={"Origin": origin, "Connection": "close"}, timeout=60, trust_env=False) as client:
        def request(method, path, **kwargs):
            response = client.request(method, path, **kwargs)
            if not response.is_success:
                raise RuntimeError(f"{method} {path.split('/')[-1]} returned {response.status_code}")
            return response.json()

        if not request("PUT", "/privacy", json={"local_only": True})["local_only"]:
            raise RuntimeError("Privacy First unavailable")
        if not request("PUT", "/pii-shield", json={"enabled": True, "ner": False})["settings"]["enabled"]:
            raise RuntimeError("PII Shield unavailable")
        warm_up(request, V3, wav)
        session = request("POST", "/sessions", json={"name": "Public German replay"})["id"]
        path = "/sessions/" + session
        request("PATCH", path, json={"state": "active"})
        captions = asyncio.run(live(port, session, pcm))
        if matched(captions) < 2:
            raise RuntimeError("No German interim captions")
        print(f"Received {len(captions)} interim captions", flush=True)
        check_session(request, path, "Parakeet v3 live call")
        warm_up(request, TURBO, wav)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    exe = parser.parse_args().executable.resolve(strict=True)
    wav, pcm = german_clip()
    with tempfile.TemporaryDirectory(prefix="backchannel-speech-") as tmp:
        folder = Path(tmp)
        with subprocess.Popen([str(exe)], cwd=exe.parent, env=fresh_env(folder),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
            try:
                port = wait_for_health(proc, folder / "launcher.json", time.monotonic() + 240)
                if port is None:
                    raise RuntimeError(f"Packaged app failed to start (exit {proc.poll()})")
                verify(port, wav, pcm)
            finally:
                if not stop_process(proc, folder / "stop", 90):
                    proc.kill()
            if proc.returncode:
                raise RuntimeError("Packaged app exited with an error")


if __name__ == "__main__":
    main()
