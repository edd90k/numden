from __future__ import annotations

import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import updater  # noqa: E402


SAMPLE_RELEASE = {
    "tag_name": "v0.3.0",
    "name": "NumDen 0.3.0",
    "body": "Release notes here",
    "html_url": "https://github.com/edd90k/numden/releases/tag/v0.3.0",
    "published_at": "2026-12-23T10:00:00Z",
    "assets": [
        {
            "name": "NumDen-0.3.0-x86_64.flatpak",
            "browser_download_url": "https://example.test/NumDen-0.3.0-x86_64.flatpak",
            "size": 12345,
        },
        {
            "name": "NumDen-0.3.0-x86_64.flatpak.sha256",
            "browser_download_url": "https://example.test/NumDen-0.3.0-x86_64.flatpak.sha256",
            "size": 90,
        },
    ],
}


class UpdaterTestCase(unittest.TestCase):
    def test_version_comparison(self):
        self.assertTrue(updater.is_newer_version("v0.2.0", "0.1.9"))
        self.assertTrue(updater.is_newer_version("0.1.10", "0.1.9"))
        self.assertFalse(updater.is_newer_version("v0.1.9", "0.1.9"))
        self.assertFalse(updater.is_newer_version("0.1.8", "0.1.9"))
        self.assertFalse(updater.is_newer_version("not-a-version", "0.1.9"))

    def test_check_for_update_detects_release_and_caches_for_a_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []

            def fake_fetch():
                calls.append(1)
                return SAMPLE_RELEASE

            state = updater.check_for_update(
                tmp, "0.1.9", fetch=fake_fetch, now=1000
            )
            self.assertTrue(state["available"])
            self.assertEqual(state["latest_version"], "0.3.0")
            self.assertEqual(state["tag"], "v0.3.0")
            self.assertEqual(state["asset_name"], "NumDen-0.3.0-x86_64.flatpak")
            self.assertEqual(
                state["asset_url"], "https://example.test/NumDen-0.3.0-x86_64.flatpak"
            )
            self.assertTrue(state["sha256_url"].endswith(".sha256"))
            self.assertEqual(len(calls), 1)

            # Same day: return cached state without checking GitHub again.
            cached = updater.check_for_update(
                tmp, "0.1.9", fetch=fake_fetch, now=2000
            )
            self.assertEqual(len(calls), 1)
            self.assertTrue(cached["available"])

            # After 24 hours: check again.
            updater.check_for_update(
                tmp,
                "0.1.9",
                fetch=fake_fetch,
                now=1000 + 24 * 60 * 60 + 1,
            )
            self.assertEqual(len(calls), 2)

    def test_check_for_update_errors_do_not_break_and_dismissal_persists(self):
        with tempfile.TemporaryDirectory() as tmp:
            def failing_fetch():
                raise OSError("offline")

            state = updater.check_for_update(tmp, "0.1.9", fetch=failing_fetch, now=1000)
            self.assertFalse(state["available"])
            self.assertIn("offline", state["last_error"])

            updater.check_for_update(
                tmp, "0.1.9", fetch=lambda: SAMPLE_RELEASE, now=2000
            )
            updater.dismiss_update(tmp, "0.3.0")
            saved = json.loads((Path(tmp) / updater.STATE_FILENAME).read_text())
            self.assertEqual(saved["dismissed_version"], "0.3.0")

            # Cached state keeps the dismissed version after the next refresh.
            refreshed = updater.check_for_update(
                tmp,
                "0.1.9",
                fetch=lambda: SAMPLE_RELEASE,
                now=2000 + 24 * 60 * 60 + 1,
            )
            self.assertEqual(refreshed["dismissed_version"], "0.3.0")
            self.assertTrue(refreshed["available"])

    def test_download_and_install_verifies_checksum_and_runs_flatpak_command(self):
        payload = b"fake-flatpak-bundle"
        expected = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            def fake_download(url, destination, timeout=60.0):
                destination.write_bytes(payload)

            completed = mock.Mock(returncode=0, stdout="", stderr="")
            with mock.patch("updater._download_file", side_effect=fake_download), \
                 mock.patch("updater.fetch_sha256", return_value=expected), \
                 mock.patch("updater.subprocess.run", return_value=completed) as run:
                result = updater.download_and_install_update(
                    tmp,
                    "https://example.test/NumDen-0.3.0-x86_64.flatpak",
                    "NumDen-0.3.0-x86_64.flatpak",
                    "https://example.test/NumDen-0.3.0-x86_64.flatpak.sha256",
                    install_command=[
                        "flatpak-spawn",
                        "--host",
                        "flatpak",
                        "install",
                        "-y",
                        "--user",
                        "--reinstall",
                        "--bundle",
                    ],
                )
            self.assertTrue(result["ok"])
            self.assertTrue(result["installed"])
            self.assertIn("Restart NumDen", result["message"])
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-1], str(Path(tmp) / "updates" / "NumDen-0.3.0-x86_64.flatpak"))
            self.assertEqual(run.call_args.kwargs.get("cwd"), "/")

    def test_download_rejects_bad_checksum(self):
        payload = b"tampered"
        with tempfile.TemporaryDirectory() as tmp:
            def fake_download(url, destination, timeout=60.0):
                destination.write_bytes(payload)

            with mock.patch("updater._download_file", side_effect=fake_download), \
                 mock.patch("updater.fetch_sha256", return_value="0" * 64), \
                 mock.patch("updater.subprocess.run") as run:
                with self.assertRaises(ValueError):
                    updater.download_and_install_update(
                        tmp,
                        "https://example.test/NumDen-0.3.0-x86_64.flatpak",
                        "NumDen-0.3.0-x86_64.flatpak",
                        "https://example.test/NumDen-0.3.0-x86_64.flatpak.sha256",
                    )
            run.assert_not_called()
            self.assertFalse((Path(tmp) / "updates" / "NumDen-0.3.0-x86_64.flatpak").exists())

    def test_auto_update_setting_read_from_database(self):
        import sqlite3

        with tempfile.TemporaryDirectory() as tmp:
            # Missing DB or setting defaults to enabled.
            self.assertTrue(updater.auto_update_enabled(tmp))
            conn = sqlite3.connect(Path(tmp) / "ledger.db")
            conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute(
                "INSERT INTO settings (key, value) VALUES ('auto_update_check', '0')"
            )
            conn.commit()
            self.assertFalse(updater.auto_update_enabled(tmp))
            conn.execute(
                "UPDATE settings SET value = '1' WHERE key = 'auto_update_check'"
            )
            conn.commit()
            conn.close()
            self.assertTrue(updater.auto_update_enabled(tmp))

    def test_source_run_downloads_without_installing(self):
        payload = b"fake-flatpak-bundle"
        expected = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            def fake_download(url, destination, timeout=60.0):
                destination.write_bytes(payload)

            with mock.patch("updater._download_file", side_effect=fake_download), \
                 mock.patch("updater.fetch_sha256", return_value=expected), \
                 mock.patch("updater.is_flatpak_environment", return_value=False):
                result = updater.download_and_install_update(
                    tmp,
                    "https://example.test/NumDen-0.3.0-x86_64.flatpak",
                    "NumDen-0.3.0-x86_64.flatpak",
                    "https://example.test/NumDen-0.3.0-x86_64.flatpak.sha256",
                )
            self.assertTrue(result["ok"])
            self.assertFalse(result["installed"])
            self.assertTrue(Path(result["downloaded_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
