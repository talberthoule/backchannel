"""Offline, unattended scoring for local recognizers. See docs/local-speech.md."""

import argparse
import json
import os
import re
import socket
import sys
import time
import unicodedata
from collections import defaultdict
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def tokens(text, group):
    text = unicodedata.normalize("NFKC", text).casefold().replace("'", "").replace("\u2019", "")
    words = re.findall(r"[^\W_]+", text)
    return list("".join(words)) if group.startswith(("ja", "zh")) else words


def edits(reference, prediction):
    costs = list(range(len(prediction) + 1))
    for i, word in enumerate(reference, 1):
        current = [i]
        for j, candidate in enumerate(prediction):
            current.append(min(costs[j] + (word != candidate), costs[j + 1] + 1, current[-1] + 1))
        costs = current
    return costs[-1]


def summarize(rows):
    seconds = sum(r["duration"] for r in rows)
    count = sum(r["count"] for r in rows)
    return {
        "clips": len(rows),
        "reference_units": count,
        "edits": sum(r["edits"] for r in rows),
        "error_pct": round(100 * sum(r["edits"] for r in rows) / count, 2) if count else None,
        "unexpected_speech": sum(r["unexpected"] for r in rows),
        "rtf": round(sum(r["elapsed"] for r in rows) / seconds, 4),
        "cpu_seconds": round(sum(r["cpu"] for r in rows), 2),
        "p95_seconds": round(float(np.percentile([r["elapsed"] for r in rows], 95)), 3),
    }


def score(manifest, recognize, groups):
    samples = defaultdict(list)
    for row in json.loads(manifest.read_text(encoding="utf-8")):
        group = row["group"]
        if groups and group not in groups:
            continue
        path = (manifest.parent / row["audio"]).resolve()
        if not path.is_relative_to(manifest.parent.resolve()):
            raise ValueError("Audio must be inside the fixture directory")
        data, rate = sf.read(path, dtype="int16")
        if rate != 16000 or data.ndim != 1 or not len(data):
            raise ValueError("Expected nonempty mono 16 kHz audio")
        ref = tokens(row["reference"], group)
        start, cpu = time.perf_counter(), time.process_time()
        result = recognize(data, row.get("language"))
        elapsed, used = time.perf_counter() - start, time.process_time() - cpu
        hyp = tokens(result or "", group)
        samples[group].append({
            "duration": len(data) / rate, "elapsed": elapsed, "cpu": used, "count": len(ref),
            "edits": edits(ref, hyp), "unexpected": int(not ref and bool(hyp)),
        })
    if not samples:
        raise ValueError("No matching fixtures")
    return {group: summarize(rows) for group, rows in samples.items()}


def _offline(*args, **kwargs):
    raise RuntimeError("Network disabled for evaluation. Prefetch the model before scoring.")


def main():
    import asyncio
    import onnxruntime
    from app.services.local_transcriber import LOCAL_MODEL_MAP, LocalTranscriber, _load_model

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("model", choices=sorted(LOCAL_MODEL_MAP))
    parser.add_argument("--groups", nargs="+")
    parser.add_argument("--raw", action="store_true", help="Bypass segment energy and text filters")
    args = parser.parse_args()
    clients = {}
    with (
        asyncio.Runner() as runner,
        patch.object(socket.socket, "connect", _offline),
        patch.object(socket, "getaddrinfo", _offline),
    ):
        start = time.perf_counter()
        engine = _load_model(args.model)
        load = time.perf_counter() - start

        def recognize(data, language):
            if args.raw:
                options = {"language": language} if language and "whisper" in args.model else {}
                return engine.recognize(data.astype(np.float32) / 32768.0, **options)
            if language not in clients:
                clients[language] = LocalTranscriber(args.model, language=language)
            return runner.run(clients[language].transcribe_segment(data.tobytes()))

        print(json.dumps({
            "model": args.model, "runtime": onnxruntime.__version__, "raw": args.raw,
            "load_seconds": round(load, 2), "groups": score(args.manifest, recognize, args.groups),
        }, indent=2))


if __name__ == "__main__":
    os.environ["HF_HUB_OFFLINE"] = "1"
    main()
