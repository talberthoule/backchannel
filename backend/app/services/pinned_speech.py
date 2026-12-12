"""Fetch only the reviewed artifacts for optional speech models."""

import hashlib
from pathlib import Path

from app.services.speech_artifacts import ARTIFACTS

FLUID = "local-fluid-speech-pro"
UNIFIED = "local-nemotron-unified-asr"
DIARIZATION = "nemotron-3-diarization"


def is_ready(model_id: str, root: Path) -> bool:
    return all(
        (root / filename).is_file() and (root / filename).stat().st_size == size
        for filename, (size, _) in ARTIFACTS[model_id]["files"].items()
    )


def ensure_files(model_id: str, root: Path) -> None:
    """Resume interrupted downloads. A complete cache never contacts the Hub."""
    from huggingface_hub import hf_hub_download

    info = ARTIFACTS[model_id]
    for filename, (size, digest) in info["files"].items():
        target = root / filename
        if not target.is_file() or target.stat().st_size != size:
            hf_hub_download(
                repo_id=info["repo"], revision=info["revision"], filename=filename, local_dir=root,
            )
        with target.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                raise ValueError(f"Checksum mismatch in {filename}. Remove this model file and retry.")
