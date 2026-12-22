from __future__ import annotations

import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import desktop_launcher  # noqa: E402


class DesktopLauncherTestCase(unittest.TestCase):
    def test_default_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmp}):
                self.assertEqual(
                    desktop_launcher.default_data_dir(False), Path(tmp) / "numden"
                )
            with mock.patch.dict(
                os.environ, {"APPIMAGE": str(Path(tmp) / "NumDen-x86_64.AppImage")}
            ):
                self.assertEqual(
                    desktop_launcher.default_data_dir(True),
                    Path(tmp) / "numden-data",
                )

    def test_pick_port_skips_a_busy_port(self):
        busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        taken = busy.getsockname()[1]
        try:
            chosen = desktop_launcher.pick_port(taken)
            self.assertNotEqual(chosen, taken)
            self.assertGreater(chosen, 0)
        finally:
            busy.close()

    def test_runtime_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            payload = {"pid": 123, "server_pid": 456, "port": 8787, "url": "/setup"}
            desktop_launcher.write_runtime(data_dir, payload)
            self.assertEqual(desktop_launcher.read_runtime(data_dir), payload)
            self.assertEqual(desktop_launcher.read_runtime(Path(tmp) / "missing"), {})


if __name__ == "__main__":
    unittest.main()
