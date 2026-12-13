"""Operator-only local consent. No HTTP grant management or updater secrets."""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from uuid import UUID, uuid4


def app_data() -> Path:
    if path := os.getenv("BACKCHANNEL_DATA_DIR"):
        return Path(path)
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "Backchannel"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Backchannel"
    return Path.home() / ".local/share/backchannel"


def directory() -> Path:
    return Path(os.environ.get("DATA_DIR") or app_data() / "data") / "integration-grants"


@dataclass(frozen=True)
class Grant:
    id: UUID
    label: str
    session: UUID | None
    reveal: bool
    created: str


def _write_new(path: Path, payload: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(payload)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _register(record: dict) -> None:
    grant_id = UUID(record["id"])
    grant, digest = _decode(record, grant_id)
    if not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Invalid grant digest")
    directory().mkdir(mode=0o700, parents=True, exist_ok=True)
    _write_new(directory() / f"{grant_id}.json", json.dumps(dict(asdict(grant), digest=digest), default=str))


def _validate_label(label: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._-]{0,59}", label):
        raise ValueError("Use a 1-60 character client label starting with a letter or digit")


def create(label: str, session: UUID | None, reveal: bool, *,
           output: Path | None = None, docker: bool = False) -> str:
    _validate_label(label)
    grant = Grant(uuid4(), label, session, reveal, datetime.now(timezone.utc).isoformat())
    # Direct script invocation puts the adjacent services/secrets.py ahead of the stdlib.
    secret = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode("ascii")
    record = dict(asdict(grant), id=str(grant.id), session=str(session) if session else None,
                  digest=hashlib.sha256(secret.encode()).hexdigest())
    token = f"bc1.{grant.id}.{secret}"
    # Only activate a CLI grant after its owner has a complete private file.
    if output is not None:
        _write_new(output, token + "\n")
    try:
        if docker:
            # The host retains the only token. Compose receives the verifier record on stdin.
            subprocess.run(
                ["docker", "compose", "exec", "-T", "backend", "python", "-m",
                 "app.services.integration_grants", "register"],
                input=json.dumps(record).encode("ascii"), check=True, timeout=60,
            )
        else:
            _register(record)
    except BaseException:
        if output is not None:
            output.unlink(missing_ok=True)
        raise
    return token


def _read(grant_id: UUID) -> tuple[Grant, str]:
    record = json.loads((directory() / f"{grant_id}.json").read_text(encoding="utf-8"))
    return _decode(record, grant_id)


def _decode(record: dict, grant_id: UUID) -> tuple[Grant, str]:
    _validate_label(record["label"])
    datetime.fromisoformat(record["created"])
    if UUID(record["id"]) != grant_id or not isinstance(record["reveal"], bool):
        raise ValueError("Invalid grant")
    session = record["session"]
    return Grant(grant_id, record["label"], UUID(session) if session is not None else None,
                 record["reveal"], record["created"]), record["digest"]


def authenticate(token: str) -> Grant | None:
    match = re.fullmatch(r"bc1\.([a-f0-9-]{36})\.([a-zA-Z0-9_-]{43})", token)
    if not match:
        return None
    try:
        grant, digest = _read(UUID(match[1]))
        if hmac.compare_digest(digest, hashlib.sha256(match[2].encode()).hexdigest()):
            return grant
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def revoke(grant_id: UUID) -> None:
    (directory() / f"{grant_id}.json").unlink()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("grant", help="Allow a trusted client to read sensitive meeting data")
    add.add_argument("label")
    add.add_argument("--docker", action="store_true", help="Register with the running Compose backend")
    add.add_argument("--output", type=Path, required=True, help="New token file in a private directory")
    scope = add.add_mutually_exclusive_group(required=True)
    scope.add_argument("--session", type=UUID)
    scope.add_argument("--all-sessions", action="store_true", help="Include future meetings")
    add.add_argument("--allow-reveal", action="store_true", help="Permit explicit on-device PII reveals")
    commands.add_parser("register", help="Receive a verifier from the host grant command on stdin")
    commands.add_parser("list")
    commands.add_parser("revoke").add_argument("id", type=UUID)
    args = parser.parse_args()
    try:
        if args.command == "register":
            _register(json.loads(sys.stdin.buffer.read(2048)))
        elif args.command == "grant":
            print("Allowing", args.label, "to read", args.session or "ALL present and future sessions",
                  "with on-device reveal." if args.allow_reveal else "as stored (can include personal data).",
                  "Keep the new token file private.", file=sys.stderr)
            create(args.label, args.session, args.allow_reveal, output=args.output, docker=args.docker)
        elif args.command == "revoke":
            revoke(args.id)
        else:
            for path in sorted(directory().glob("*.json")):
                grant, _ = _read(UUID(path.stem))
                print(json.dumps(asdict(grant), default=str))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Grant operation failed ({type(exc).__name__}). Check label, ID and data directory.\n")


if __name__ == "__main__":
    main()
