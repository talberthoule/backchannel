import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bcdesktop.pg import EmbeddedPostgres, _windows_creation_flags


class EmbeddedPostgresTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data_dir = Path(tmp.name)
        self.pg = EmbeddedPostgres(Path("/fake/pgsql"), self.data_dir)
        self.tool = self.data_dir / "System32" / "icacls.exe"
        self.enterContext(mock.patch("bcdesktop.pg._windows_tools", return_value=(self.tool, "S-1-5-21-42")))

    def test_password_is_generated_once_and_stable(self):
        first = self.pg.password()
        self.assertEqual(first, self.pg.password())
        self.assertGreaterEqual(len(first), 32)

    def test_password_file_permissions_restricted(self):
        with mock.patch("bcdesktop.private_files.os.replace", wraps=os.replace) as replace:
            self.pg.password()
        self.assertEqual(replace.call_count, 1)
        self.assertFalse(Path(replace.call_args.args[0]).exists())
        if os.name == "posix":
            self.assertEqual(self.pg.pwfile.stat().st_mode & 0o777, 0o600)

    def test_initdb_runs_with_password_auth(self):
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.pg.ensure_initdb()
        cmd = run.call_args.args[0]
        self.assertIn("initdb", str(cmd[0]))
        self.assertIn("-A", cmd)
        self.assertIn("scram-sha-256", cmd)
        self.assertIn("backchannel", cmd)
        self.assertIn("--no-locale", cmd)

    def test_initdb_grants_windows_acl_first(self):
        with mock.patch("bcdesktop.pg.sys.platform", "win32"), \
                mock.patch.dict("os.environ", {"USERNAME": "tester"}), \
                mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.pg.ensure_initdb()
        first_cmd = run.call_args_list[0].args[0]
        self.assertEqual(first_cmd[0], str(self.tool))
        self.assertIn("*S-1-5-21-42:(OI)(CI)F", first_cmd)
        last_cmd = run.call_args_list[-1].args[0]
        self.assertIn("initdb", str(last_cmd[0]))

    def test_initdb_skips_acl_grant_off_windows(self):
        with mock.patch("bcdesktop.pg.sys.platform", "linux"), \
                mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.pg.ensure_initdb()
        self.assertNotIn(
            str(self.tool), [call.args[0][0] for call in run.call_args_list]
        )

    def test_initdb_skipped_when_cluster_exists(self):
        (self.data_dir / "pgdata").mkdir(parents=True)
        (self.data_dir / "pgdata" / "PG_VERSION").write_text("16")
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            self.pg.ensure_initdb()
        run.assert_not_called()

    def test_initdb_wipes_wedged_pgdata_without_pg_version(self):
        pgdata = self.data_dir / "pgdata"
        pgdata.mkdir(parents=True)
        (pgdata / "stray.txt").write_text("leftover from a crashed initdb")
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.pg.ensure_initdb()
        # rmtree removed the wedged dir entirely; nothing recreated it
        # since subprocess.run (initdb) is mocked out.
        self.assertFalse(pgdata.exists())
        cmd = run.call_args.args[0]
        self.assertIn("initdb", str(cmd[0]))

    def test_start_binds_localhost_only_on_given_port(self):
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.pg.start(54321)
        cmd = run.call_args.args[0]
        self.assertIn("pg_ctl", str(cmd[0]))
        opts = cmd[cmd.index("-o") + 1]
        self.assertIn("-p 54321", opts)
        self.assertIn("listen_addresses=127.0.0.1", opts)

    def test_windows_helpers_request_no_console_window(self):
        with mock.patch("bcdesktop.pg.sys.platform", "win32"), \
                mock.patch.object(
                    __import__("subprocess"),
                    "CREATE_NO_WINDOW",
                    0x08000000,
                    create=True,
                ):
            self.assertEqual(0x08000000, _windows_creation_flags())

    def test_windows_start_hides_pg_ctl_console(self):
        with mock.patch("bcdesktop.pg.sys.platform", "win32"), \
                mock.patch.object(
                    __import__("subprocess"),
                    "CREATE_NO_WINDOW",
                    0x08000000,
                    create=True,
                ), \
                mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.pg.start(54321)

        self.assertEqual(0x08000000, run.call_args.kwargs["creationflags"])

    def test_start_raises_with_pg_ctl_log_tail_on_failure(self):
        def fake_run(cmd, **kwargs):
            kwargs["stderr"].write("FATAL: could not bind IPv4 address\n")
            return mock.Mock(returncode=1)

        with mock.patch("bcdesktop.pg.subprocess.run", side_effect=fake_run):
            with self.assertRaises(RuntimeError) as ctx:
                self.pg.start(54321)
        self.assertIn("pg_ctl", str(ctx.exception))
        self.assertIn("could not bind IPv4 address", str(ctx.exception))

    def test_stop_is_noop_without_pidfile(self):
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            self.pg.stop()
        run.assert_not_called()

    def _write_pidfile(self, pid: int) -> Path:
        pgdata = self.data_dir / "pgdata"
        pgdata.mkdir(parents=True, exist_ok=True)
        pidfile = pgdata / "postmaster.pid"
        pidfile.write_text(f"{pid}\n{pgdata}\n")
        return pidfile

    def test_stop_skips_foreign_postmaster_when_never_started(self):
        # A lingering instance quitting must not stop a postmaster that a
        # newer instance started on the shared pgdata.
        self._write_pidfile(4242)
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            self.pg.stop()
        run.assert_not_called()

    def test_stop_skips_when_another_postmaster_took_over(self):
        self.pg.started_pid = 111
        self._write_pidfile(222)
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            self.pg.stop()
        run.assert_not_called()

    def test_stop_stops_the_postmaster_it_started(self):
        self.pg.started_pid = 333
        self._write_pidfile(333)
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0)
            self.pg.stop()
        cmd = run.call_args.args[0]
        self.assertIn("pg_ctl", str(cmd[0]))
        self.assertIn("stop", cmd)

    def test_start_records_spawned_postmaster_pid(self):
        def fake_run(cmd, **kwargs):
            self._write_pidfile(4321)
            return mock.Mock(returncode=0)

        with mock.patch("bcdesktop.pg.subprocess.run", side_effect=fake_run):
            self.pg.start(54321)
        self.assertEqual(4321, self.pg.started_pid)

    def test_failed_start_still_records_half_started_postmaster(self):
        # pg_ctl -w can time out while the postmaster it spawned lives on;
        # cleanup must remain able to stop it.
        def fake_run(cmd, **kwargs):
            self._write_pidfile(5555)
            kwargs["stderr"].write("server did not start in time\n")
            return mock.Mock(returncode=1)

        with mock.patch("bcdesktop.pg.subprocess.run", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                self.pg.start(54321)
        self.assertEqual(5555, self.pg.started_pid)

    def test_failed_start_never_claims_a_preexisting_postmaster(self):
        self._write_pidfile(7777)

        def fake_run(cmd, **kwargs):
            kwargs["stderr"].write("lock file exists\n")
            return mock.Mock(returncode=1)

        with mock.patch("bcdesktop.pg.subprocess.run", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                self.pg.start(54321)
        self.assertIsNone(self.pg.started_pid)

    def test_recover_stale_removes_pidfile_when_not_running(self):
        pgdata = self.data_dir / "pgdata"
        pgdata.mkdir(parents=True)
        pidfile = pgdata / "postmaster.pid"
        pidfile.write_text("99999")
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=3)  # pg_ctl status: not running
            self.pg.recover_stale()
        self.assertFalse(pidfile.exists())

    def test_recover_stale_keeps_pidfile_when_running(self):
        pgdata = self.data_dir / "pgdata"
        pgdata.mkdir(parents=True)
        pidfile = pgdata / "postmaster.pid"
        pidfile.write_text("1234")
        with mock.patch("bcdesktop.pg.subprocess.run") as run:
            run.return_value = mock.Mock(returncode=0)  # pg_ctl status: running
            self.pg.recover_stale()
        self.assertTrue(pidfile.exists())

    def test_database_url_shape(self):
        url = self.pg.database_url(54321)
        self.assertTrue(url.startswith("postgresql+asyncpg://backchannel:"))
        self.assertIn("@127.0.0.1:54321/postgres", url)


if __name__ == "__main__":
    unittest.main()
