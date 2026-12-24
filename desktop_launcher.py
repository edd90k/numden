#!/usr/bin/env python3
"""Desktop launcher for NumDen.

Starts the local Flask/Gunicorn server on a free 127.0.0.1 port and opens it
inside its own native window with pywebview. Closing the window stops the
server. Data lives outside the app package:
  - Flatpak / default: $XDG_DATA_HOME/numden (or ~/.local/share/numden)
  - --portable: <folder containing the AppImage or launcher>/numden-data
"""

from __future__ import annotations

import argparse
import fcntl
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent


def default_data_dir(portable: bool = False) -> Path:
    if portable:
        appimage = os.environ.get("APPIMAGE")
        if appimage:
            base = Path(appimage).resolve().parent
        else:
            base = APP_DIR
        return base / "numden-data"
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        base = Path(xdg).expanduser()
        if not base.is_absolute():
            base = (Path.home() / ".local" / "share").resolve()
        else:
            base = base.resolve()
    else:
        base = Path.home() / ".local" / "share"
    return base / "numden"


def pick_port(preferred: int, data_dir: Path | None = None) -> int:
    try:
        preferred = int(preferred)
    except (TypeError, ValueError):
        preferred = 0
    if preferred == 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])
    if not 1 <= preferred <= 65535:
        preferred = 0
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])
    candidates = [preferred] + [p for p in range(8787, 8810) if p != preferred]
    for port in candidates:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except (OSError, OverflowError):
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def health_ok(port: int, timeout: float = 0.6) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/healthz", timeout=timeout
        ) as response:
            return response.status == 200
    except Exception:
        return False


def wait_health(port: int, timeout: float, proc: subprocess.Popen | None = None) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        if health_ok(port, 0.5):
            return True
        time.sleep(0.2)
    return False


def setup_mode(port: int) -> bool:
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        conn.request("GET", "/")
        response = conn.getresponse()
        location = response.getheader("Location") or ""
        conn.close()
        return response.status in (301, 302, 303, 307, 308) and "/setup" in location
    except Exception:
        return False


def read_runtime(data_dir: Path) -> dict:
    try:
        return json.loads((data_dir / "runtime.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_runtime(data_dir: Path, payload: dict) -> None:
    tmp = data_dir / "runtime.json.tmp"
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    os.replace(tmp, data_dir / "runtime.json")


def tail_file(path: Path, lines: int = 20) -> str:
    try:
        content = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(content[-lines:])
    except OSError:
        return ""


def try_lock(data_dir: Path):
    lock_path = data_dir / "launcher.lock"
    handle = open(lock_path, "w", encoding="utf-8")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def show_window(url: str, title: str, width: int = 1280, height: int = 900) -> int:
    try:
        import webview
    except Exception as exc:  # pragma: no cover - depends on desktop runtime
        print(f"Could not load the desktop webview: {exc}", file=sys.stderr)
        return 1
    webview.create_window(
        title,
        url,
        width=width,
        height=height,
        min_size=(960, 640),
        background_color="#0a0a0b",
    )
    webview.start(gui="gtk")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NumDen desktop launcher")
    parser.add_argument(
        "--port", type=int, default=8787, help="Preferred localhost port (default 8787)"
    )
    parser.add_argument("--data-dir", help="Override the data directory")
    parser.add_argument(
        "--portable", action="store_true", help="Store data beside the AppImage"
    )
    parser.add_argument(
        "--server-only",
        action="store_true",
        help="Run the local server without opening a window (development/testing)",
    )
    args = parser.parse_args(argv)

    data_dir = (
        Path(args.data_dir).expanduser().resolve()
        if args.data_dir
        else default_data_dir(args.portable)
    )
    (data_dir / "uploads").mkdir(parents=True, exist_ok=True)
    (data_dir / "backups").mkdir(parents=True, exist_ok=True)

    lock = try_lock(data_dir)
    if lock is None:
        # Another instance owns this data folder.
        existing = read_runtime(data_dir)
        port = existing.get("port")
        if isinstance(port, int) and wait_health(port, 8):
            url = existing.get("url") or f"http://127.0.0.1:{port}/"
            if args.server_only:
                print(url, flush=True)
                return 0
            return show_window(url, "NumDen")
        print("NumDen is already starting in another window.", file=sys.stderr)
        return 1

    log_path = data_dir / "app.log"
    log_handle = open(log_path, "ab", buffering=0)
    proc: subprocess.Popen | None = None
    try:
        port = pick_port(args.port, data_dir)
        env = os.environ.copy()
        env["DATA_DIR"] = str(data_dir)
        env["PYTHONUNBUFFERED"] = "1"
        cmd = [
            sys.executable,
            "-m",
            "gunicorn",
            "--bind",
            f"127.0.0.1:{port}",
            "--workers",
            "1",
            "--worker-class",
            "gthread",
            "--threads",
            "4",
            "--timeout",
            "60",
            "--graceful-timeout",
            "15",
            "--access-logfile",
            "-",
            "--error-logfile",
            "-",
            "wsgi:app",
        ]
        proc = subprocess.Popen(
            cmd,
            cwd=str(APP_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_handle,
            stderr=log_handle,
        )

        if not wait_health(port, 25, proc):
            print(
                "NumDen did not start. Recent log output:\n"
                + tail_file(log_path),
                file=sys.stderr,
            )
            return 1

        is_setup = setup_mode(port)
        path = "/setup" if is_setup else "/"
        url = f"http://127.0.0.1:{port}{path}"
        write_runtime(
            data_dir,
            {"pid": os.getpid(), "server_pid": proc.pid, "port": port, "url": url},
        )

        if args.server_only:
            print(f"NumDen running at {url} (data: {data_dir})", flush=True)

            def _stop(_signum=None, _frame=None):
                if proc.poll() is None:
                    proc.terminate()

            signal.signal(signal.SIGTERM, _stop)
            signal.signal(signal.SIGINT, _stop)
            while proc.poll() is None:
                time.sleep(0.4)
            return 0

        title = "NumDen — Setup" if is_setup else "NumDen"
        return show_window(url, title)
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        try:
            (data_dir / "runtime.json").unlink()
        except FileNotFoundError:
            pass
        log_handle.close()
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
