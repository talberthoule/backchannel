"""Operator-only local consent. No HTTP grant management or updater secrets."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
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


def create(label: str, session: UUID | None, reveal: bool) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9 ._-]{0,59}", label):
        raise ValueError("Use a 1-60 character client label starting with a letter or digit")
    grant = Grant(uuid4(), label, session, reveal, datetime.now(timezone.utc).isoformat())
    secret = secrets.token_urlsafe(32)
    record = dict(asdict(grant), digest=hashlib.sha256(secret.encode()).hexdigest())
    directory().mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory() / f"{grant.id}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump(record, file, default=str)
    return f"bc1.{grant.id}.{secret}"


def _read(grant_id: UUID) -> tuple[Grant, str]:
    record = json.loads((directory() / f"{grant_id}.json").read_text(encoding="utf-8"))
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
    scope = add.add_mutually_exclusive_group(required=True)
    scope.add_argument("--session", type=UUID)
    scope.add_argument("--all-sessions", action="store_true", help="Include future meetings")
    add.add_argument("--allow-reveal", action="store_true", help="Permit explicit on-device PII reveals")
    commands.add_parser("list")
    commands.add_parser("revoke").add_argument("id", type=UUID)
    args = parser.parse_args()
    try:
        if args.command == "grant":
            print("Allowing", args.label, "to read", args.session or "ALL present and future sessions",
                  "with on-device reveal." if args.allow_reveal else "as stored (can include personal data).",
                  "Save the secret securely. It is shown only once.", file=sys.stderr)
            print(create(args.label, args.session, args.allow_reveal))
        elif args.command == "revoke":
            revoke(args.id)
        else:
            for path in sorted(directory().glob("*.json")):
                grant, _ = _read(UUID(path.stem))
                print(json.dumps(asdict(grant), default=str))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f"Grant operation failed ({type(exc).__name__}). Check label, ID and data directory.\n")


if __name__ == "__main__":
    main()
