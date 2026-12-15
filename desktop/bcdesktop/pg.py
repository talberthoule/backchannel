"""Lifecycle management for the bundled zonky.io PostgreSQL binaries."""

import ctypes
import os
import re
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

from bcdesktop.private_files import write_private


def _windows_creation_flags() -> int:
    if sys.platform != "win32":
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _windows_tools() -> tuple[Path, str]:
    # Use the OS system directory and the SID of our process identity.
    system = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetSystemDirectoryW(system, len(system))
    if not 0 < size < len(system):
        raise OSError("Cannot locate the Windows system directory")
    directory = Path(system.value)
    user = subprocess.run(
        [str(directory / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
        capture_output=True, check=True, creationflags=_windows_creation_flags(),
    )
    sid = re.search(rb'"(S-1-[0-9]+(?:-[0-9]+)+)"\s*$', user.stdout)
    if not sid:
        raise OSError("Cannot determine the current Windows account SID")
    return directory / "icacls.exe", sid.group(1).decode("ascii")


class EmbeddedPostgres:
    def __init__(self, pg_dir: Path, data_dir: Path):
        self.root = Path(data_dir)
        self.bin = Path(pg_dir) / "bin"
        self.pgdata = Path(data_dir) / "pgdata"
        self.pwfile = Path(data_dir) / "pgpassword"
        self.log = Path(data_dir) / "postgres.log"
        self.pg_ctl_log = Path(data_dir) / "pg_ctl.log"
        # Postmaster spawned by THIS process; stop() refuses to touch any
        # other postmaster on the shared pgdata (e.g. one started by a
        # newer instance while this one lingered in the tray).
        self.started_pid = None

    def _postmaster_pid(self):
        try:
            pidfile = self.pgdata / "postmaster.pid"
            return int(pidfile.read_text().splitlines()[0].strip())
        except (OSError, ValueError, IndexError):
            return None

    def password(self) -> str:
        if not self.pwfile.exists():
            write_private(self.pwfile, secrets.token_hex(16))
        elif os.name == "posix" and not self.pwfile.is_symlink():
            self.pwfile.chmod(0o600)
        return self.pwfile.read_text().strip()

    def _run(self, cmd: list) -> None:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            creationflags=_windows_creation_flags(),
        )
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip() or (proc.stdout or "").strip()
            raise RuntimeError(
                f"{cmd[0]} failed (exit {proc.returncode}): {detail}"
            )

    def _grant_windows_acl(self) -> None:
        # ponytail: GH runners / admin users - postgres re-execs with a
        # restricted token (Administrators becomes deny-only), so the data
        # dir needs an explicit ACE for the plain user SID.
        if sys.platform != "win32":
            return
        tool, sid = _windows_tools()
        subprocess.run(
            [str(tool), str(self.root), "/grant", f"*{sid}:(OI)(CI)F", "/T", "/Q"],
            capture_output=True, check=True,
            creationflags=_windows_creation_flags(),
        )

    def ensure_initdb(self) -> None:
        if (self.pgdata / "PG_VERSION").exists():
            return
        if self.pgdata.exists():
            # A pgdata dir without PG_VERSION was never a valid cluster
            # (e.g. initdb crashed or was killed mid-run). initdb refuses
            # to write into a non-empty directory, so clear it first.
            shutil.rmtree(self.pgdata)
        self.password()
        self._grant_windows_acl()
        self._run([
            str(self.bin / "initdb"),
            "-D", str(self.pgdata),
            "-U", "backchannel",
            "-A", "scram-sha-256",
            "--pwfile", str(self.pwfile),
            "--no-locale",
            "-E", "UTF8",
        ])

    def recover_stale(self) -> None:
        # A postmaster.pid left by a crash blocks the next start. pg_ctl
        # status exits non-zero when no server is actually running.
        pidfile = self.pgdata / "postmaster.pid"
        if not pidfile.exists():
            return
        status = subprocess.run(
            [str(self.bin / "pg_ctl"), "-D", str(self.pgdata), "status"],
            capture_output=True,
            creationflags=_windows_creation_flags(),
        )
        if status.returncode != 0:
            pidfile.unlink()

    def start(self, port: int) -> None:
        # No pipes for stdin/stdout: the detached postmaster inherits them
        # and subprocess.run would block forever waiting for EOF. Server
        # output goes to self.log via -l anyway. pg_ctl's own stderr (its
        # exit diagnostics, not the postmaster's) goes to a real file
        # instead of DEVNULL so start failures are debuggable; a file
        # handle doesn't block on child inheritance either.
        pre_start_pid = self._postmaster_pid()
        with open(self.pg_ctl_log, "w") as err:
            proc = subprocess.run(
                [
                    str(self.bin / "pg_ctl"),
                    "-D", str(self.pgdata),
                    "-o", f"-p {port} -c listen_addresses=127.0.0.1",
                    "-l", str(self.log),
                    "-w",
                    "start",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err,
                creationflags=_windows_creation_flags(),
            )
        # Record the postmaster this attempt spawned - even on failure a
        # half-started postmaster may be up (pg_ctl -w timeout) and must
        # remain stoppable, while a pre-existing foreign pid stays foreign.
        post_start_pid = self._postmaster_pid()
        if post_start_pid is not None and post_start_pid != pre_start_pid:
            self.started_pid = post_start_pid
        if proc.returncode != 0:
            tail = ""
            try:
                lines = self.pg_ctl_log.read_text(errors="replace").splitlines()
                tail = "\n".join(lines[-20:])
            except OSError:
                pass
            raise RuntimeError(
                f"pg_ctl start failed (exit {proc.returncode}): {tail}"
            )

    def stop(self) -> None:
        if not (self.pgdata / "postmaster.pid").exists():
            return
        if self.started_pid is None:
            # This process never spawned a postmaster; whatever owns the
            # pidfile belongs to another instance.
            return
        current = self._postmaster_pid()
        if current is not None and current != self.started_pid:
            # Another instance's postmaster took over the cluster after
            # ours went away; stopping it would yank its database away.
            return
        self._run([
            str(self.bin / "pg_ctl"),
            "-D", str(self.pgdata),
            "-m", "fast",
            "-w",
            "stop",
        ])

    def database_url(self, port: int) -> str:
        # token_hex passwords are URL-safe by construction.
        return (
            f"postgresql+asyncpg://backchannel:{self.password()}"
            f"@127.0.0.1:{port}/postgres"
        )
