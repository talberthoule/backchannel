import importlib.util
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from unittest import mock

# Import by file path: inside the Docker image a site-packages "scripts"
# package (pulled in by NeMo dependencies) shadows backend/scripts.
_spec = importlib.util.spec_from_file_location(
    "install_sortformer_under_test",
    Path(__file__).resolve().parents[1] / "scripts" / "install_sortformer.py",
)
_install_sortformer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_install_sortformer)
CUDA_TORCH_INDEX_URL = _install_sortformer.CUDA_TORCH_INDEX_URL
CPU_TORCH_INDEX_URL = _install_sortformer.CPU_TORCH_INDEX_URL
resolve_torch_index_url = _install_sortformer.resolve_torch_index_url


class FakeDb:
    async def commit(self):
        pass


class TorchIndexUrlTests(unittest.TestCase):
    def test_shorthand_channel_maps_to_pytorch_index(self):
        self.assertEqual("https://download.pytorch.org/whl/cpu", resolve_torch_index_url("cpu"))
        self.assertEqual("https://download.pytorch.org/whl/rocm6.4", resolve_torch_index_url("rocm6.4"))

    def test_full_url_passes_through(self):
        url = "https://download.pytorch.org/whl/cu130"
        self.assertEqual(url, resolve_torch_index_url(url))

    def test_auto_uses_cuda_when_nvidia_gpu_present(self):
        with mock.patch.object(_install_sortformer, "nvidia_gpu_present", lambda: True):
            self.assertEqual(CUDA_TORCH_INDEX_URL, resolve_torch_index_url("auto"))
            self.assertEqual(CUDA_TORCH_INDEX_URL, resolve_torch_index_url(""))

    def test_auto_uses_cpu_without_nvidia_gpu(self):
        with mock.patch.object(_install_sortformer, "nvidia_gpu_present", lambda: False):
            self.assertEqual(CPU_TORCH_INDEX_URL, resolve_torch_index_url("auto"))
            self.assertEqual(CPU_TORCH_INDEX_URL, resolve_torch_index_url(""))


class FingerprintTests(unittest.TestCase):
    def test_installation_bound_and_separate_from_legacy_digests(self):
        from app.services import secrets
        with mock.patch.object(secrets, "derive_subkey", return_value=b"a" * 32) as derive:
            first = secrets.key_fingerprint("test-key")
            derive.assert_called_once_with(b"backchannel/provider-test/v2")
            self.assertTrue(first.startswith("v2:"))
            self.assertEqual(first, secrets.key_fingerprint("test-key"))
            self.assertNotEqual(first, secrets.key_fingerprint("new-key"))
        with mock.patch.object(secrets, "derive_subkey", return_value=b"b" * 32):
            self.assertNotEqual(first, secrets.key_fingerprint("test-key"))

    def test_parallel_checks_share_one_slow_derivation_and_cache_only_digests(self):
        from app.services import secrets

        secret = "temporary-secret-for-test"
        with (
            mock.patch.object(secrets, "derive_subkey", return_value=b"c" * 32),
            mock.patch.object(secrets.hashlib, "pbkdf2_hmac", wraps=secrets.hashlib.pbkdf2_hmac) as slow,
            ThreadPoolExecutor(max_workers=4) as pool,
        ):
            values = list(pool.map(secrets.key_fingerprint, [secret] * 8))
            self.assertEqual(len(set(values)), 1)
            self.assertEqual(slow.call_count, 1)
            self.assertEqual(slow.call_args.args[-1], 600_000)
            self.assertNotIn(secret, repr(secrets._fingerprints))
            self.assertTrue(all(len(digest) == 32 for digest in secrets._fingerprints))

    def test_cache_does_not_keep_failed_computations(self):
        from app.services import secrets

        with (
            mock.patch.object(secrets, "derive_subkey", return_value=b"d" * 32),
            mock.patch.object(secrets.hashlib, "pbkdf2_hmac", side_effect=[ValueError, b"result"]),
        ):
            with self.assertRaises(ValueError):
                secrets.key_fingerprint("retry")
            self.assertTrue(secrets.key_fingerprint("retry").startswith("v2:"))

    def test_missing_master_key_keeps_environment_status_process_local(self):
        from app.services import secrets
        with mock.patch.object(secrets, "derive_subkey", side_effect=secrets.MasterKeyUnavailable("missing")):
            self.assertEqual("", secrets.key_fingerprint(""))
            self.assertEqual(secrets.key_fingerprint("test-key"), secrets.key_fingerprint("test-key"))


class ProviderHealthTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.services import provider_health

        self.health = provider_health
        self.settings_store: dict[str, str] = {}
        self.secrets_store: dict[str, str] = {}
        self.db = FakeDb()

        async def fake_get_setting(db, key, default=""):
            return self.settings_store.get(key, default)

        async def fake_set_setting(db, key, value):
            self.settings_store[key] = value

        async def fake_get_secret(db, key):
            return self.secrets_store.get(key, "")

        self.patches = [
            mock.patch.object(provider_health, "get_app_setting", fake_get_setting),
            mock.patch.object(provider_health, "set_app_setting", fake_set_setting),
            mock.patch.object(provider_health, "get_secret", fake_get_secret),
            mock.patch.object(provider_health, "env_provider_key", lambda provider: ""),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    async def test_provider_list_parallelizes_fingerprints_preserving_provider_order(self):
        providers = self.health.PROVIDERS
        barrier = threading.Barrier(len(providers), timeout=5)
        for provider in providers:
            self.settings_store[self.health._status_key(provider)] = "verified"
            self.secrets_store[f"credentials.{provider}.api_key"] = f"example-{provider}"

        def fingerprint(_key):
            barrier.wait()
            return "verified"

        with mock.patch.object(self.health, "key_fingerprint", side_effect=fingerprint):
            result = await self.health.provider_statuses(self.db)
        self.assertEqual(providers, [row["provider"] for row in result])
        self.assertTrue(all(row["connected"] for row in result))

    async def test_no_key_is_unavailable_and_disconnected(self):
        status = await self.health.get_provider_status(self.db, "google")
        self.assertFalse(status["key_available"])
        self.assertFalse(status["connected"])
        self.assertFalse(status["configured"])

    async def test_untested_key_is_available_but_not_connected(self):
        self.secrets_store["credentials.google.api_key"] = "stored-key-12345"
        status = await self.health.get_provider_status(self.db, "google")
        self.assertTrue(status["key_available"])
        self.assertFalse(status["connected"])

    async def test_unverified_keys_do_not_pay_for_a_fingerprint(self):
        self.secrets_store["credentials.google.api_key"] = "stored-key-12345"
        with mock.patch.object(self.health, "key_fingerprint") as derive:
            status = await self.health.get_provider_status(self.db, "google")
            derive.assert_not_called()
        self.assertFalse(status["connected"])

    async def test_legacy_fingerprint_needs_a_fresh_test(self):
        self.secrets_store["credentials.google.api_key"] = "stored-key-12345"
        self.settings_store[self.health._status_key("google")] = "v1:" + "a" * 64
        status = await self.health.get_provider_status(self.db, "google")
        self.assertFalse(status["connected"])
        self.assertTrue(status["key_available"])

    async def test_passing_test_marks_connected(self):
        self.secrets_store["credentials.google.api_key"] = "stored-key-12345"
        await self.health.record_test_outcome(self.db, "google", "stored-key-12345", True)
        status = await self.health.get_provider_status(self.db, "google")
        self.assertTrue(status["connected"])
        self.assertTrue(status["key_available"])

    async def test_failing_test_locks_provider(self):
        self.secrets_store["credentials.google.api_key"] = "stored-key-12345"
        await self.health.record_test_outcome(self.db, "google", "stored-key-12345", False)
        status = await self.health.get_provider_status(self.db, "google")
        self.assertFalse(status["connected"])
        self.assertFalse(status["key_available"])

    async def test_replacing_a_failed_key_resets_to_untested_available(self):
        self.secrets_store["credentials.google.api_key"] = "bad-key-1234567"
        await self.health.record_test_outcome(self.db, "google", "bad-key-1234567", False)
        self.secrets_store["credentials.google.api_key"] = "new-key-1234567"
        status = await self.health.get_provider_status(self.db, "google")
        self.assertTrue(status["key_available"])
        self.assertFalse(status["connected"])

    async def test_env_fallback_reported(self):
        with mock.patch.object(self.health, "env_provider_key", lambda provider: "env-key-1234567"):
            status = await self.health.get_provider_status(self.db, "openai")
        self.assertTrue(status["env_fallback"])
        self.assertFalse(status["configured"])
        self.assertTrue(status["key_available"])


if __name__ == "__main__":
    unittest.main()
