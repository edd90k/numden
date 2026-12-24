"""GitHub release update checker and in-app Flatpak installer for NumDen."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPOSITORY = "edd90k/numden"
RELEASES_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
DEFAULT_CHECK_INTERVAL_SECONDS = 24 * 60 * 60
STATE_FILENAME = "update_state.json"
MAX_UPDATE_BYTES = 1024 * 1024 * 1024


def current_architecture() -> str:
    machine = platform.machine().strip().lower()
    return {
        "amd64": "x86_64",
        "x64": "x86_64",
        "arm64": "aarch64",
    }.get(machine, machine)


def validate_update_asset_name(asset_name: str) -> str:
    safe_name = Path(str(asset_name or "NumDen-update.flatpak")).name
    if not safe_name.endswith(".flatpak"):
        safe_name += ".flatpak"
    arch = current_architecture()
    tokens = set(re.findall(r"[a-z0-9_]+", safe_name.lower()))
    known_arches = {"x86_64", "amd64", "aarch64", "arm64", "armv7", "i686"}
    found = tokens & known_arches
    if not found:
        raise ValueError(
            f"Update asset {safe_name!r} does not declare a supported architecture."
        )
    if not ({arch, *({"amd64", "x86_64"} if arch == "x86_64" else set()), *({"arm64", "aarch64"} if arch == "aarch64" else set())} & found):
        raise ValueError(
            f"Update asset {safe_name!r} does not match this machine's architecture ({arch})."
        )
    return safe_name


def version_tuple(value: str | None) -> tuple[int, ...]:
    text = str(value or "").strip().lstrip("vV")
    match = re.match(r"(\d+(?:\.\d+)*)", text)
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer_version(latest: str | None, current: str | None) -> bool:
    latest_parts = version_tuple(latest)
    current_parts = version_tuple(current)
    if not latest_parts or not current_parts:
        return False
    length = max(len(latest_parts), len(current_parts))
    latest_padded = latest_parts + (0,) * (length - len(latest_parts))
    current_padded = current_parts + (0,) * (length - len(current_parts))
    return latest_padded > current_padded


def state_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / STATE_FILENAME


def read_update_state(data_dir: str | Path) -> dict:
    path = state_path(data_dir)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_update_state(data_dir: str | Path, state: dict) -> None:
    path = state_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temp, path)


def auto_update_enabled(data_dir: str | Path) -> bool:
    """Read the auto_update_check setting; default on if unset/unreadable."""
    try:
        conn = sqlite3.connect(Path(data_dir) / "ledger.db", timeout=5)
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'auto_update_check'"
            ).fetchone()
        finally:
            conn.close()
    except Exception:
        return True
    if not row:
        return True
    return str(row[0] or "1").strip().lower() not in ("0", "false", "no", "off")


def fetch_latest_release(timeout: float = 10.0) -> dict:
    request = urllib.request.Request(
        RELEASES_URL,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "NumDen-update-checker",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("GitHub returned an unexpected release response.")
    return data


def _select_release_assets(release: dict, latest_version: str) -> tuple[dict | None, dict | None]:
    assets = release.get("assets") or []
    flatpaks = [
        asset
        for asset in assets
        if isinstance(asset, dict)
        and str(asset.get("name") or "").lower().endswith(".flatpak")
    ]
    preferred = [
        asset
        for asset in flatpaks
        if f"-{latest_version}-" in str(asset.get("name") or "")
    ]
    selected = (preferred or flatpaks or [None])[0]
    if not selected:
        return None, None
    sha256_asset = next(
        (
            asset
            for asset in assets
            if isinstance(asset, dict)
            and asset.get("name") == f"{selected.get('name')}.sha256"
        ),
        None,
    )
    return selected, sha256_asset


def check_for_update(
    data_dir: str | Path,
    current_version: str,
    *,
    fetch=None,
    force: bool = False,
    now: float | None = None,
    interval_seconds: int = DEFAULT_CHECK_INTERVAL_SECONDS,
) -> dict:
    """Check GitHub once per interval and return cached/update state."""
    now_ts = time.time() if now is None else float(now)
    previous = read_update_state(data_dir)
    last_checked = previous.get("last_checked_epoch")
    if (
        not force
        and isinstance(last_checked, (int, float))
        and now_ts - last_checked < max(1, interval_seconds)
    ):
        previous["current_version"] = current_version
        return previous

    state = {
        **previous,
        "current_version": current_version,
        "last_checked_epoch": now_ts,
        "last_checked": datetime.fromtimestamp(
            now_ts, tz=timezone.utc
        ).isoformat(timespec="seconds"),
        "last_error": "",
        "checking": False,
    }
    try:
        release = (fetch or fetch_latest_release)()
        raw_tag = str(release.get("tag_name") or "").strip()
        latest_version = raw_tag.lstrip("vV")
        asset, sha256_asset = _select_release_assets(release, latest_version)
        available = is_newer_version(latest_version, current_version)
        state.update(
            {
                "available": available,
                "latest_version": latest_version,
                "tag": raw_tag,
                "name": str(release.get("name") or f"NumDen {latest_version}")[:200],
                "body": str(release.get("body") or "")[:8000],
                "html_url": str(release.get("html_url") or ""),
                "published_at": str(release.get("published_at") or ""),
                "asset_name": str(asset.get("name") or "") if asset else "",
                "asset_url": str(asset.get("browser_download_url") or "") if asset else "",
                "asset_size": int(asset.get("size") or 0) if asset else 0,
                "sha256_url": (
                    str(sha256_asset.get("browser_download_url") or "")
                    if sha256_asset
                    else ""
                ),
            }
        )
    except Exception as exc:  # network/API errors should never break the app
        state["last_error"] = str(exc)[:300]
        state.setdefault("available", False)
    write_update_state(data_dir, state)
    return state


def dismiss_update(data_dir: str | Path, version: str) -> dict:
    state = read_update_state(data_dir)
    state["dismissed_version"] = str(version or "")[:60]
    state["dismissed_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    write_update_state(data_dir, state)
    return state


def _download_file(url: str, destination: Path, timeout: float = 60.0) -> None:
    request = urllib.request.Request(
        url, headers={"User-Agent": "NumDen-updater"}
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with urllib.request.urlopen(request, timeout=timeout) as response:
        try:
            declared = int(response.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            declared = 0
        if declared > MAX_UPDATE_BYTES:
            raise ValueError("The update download is larger than the allowed limit.")
        with open(destination, "wb") as handle:
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPDATE_BYTES:
                    raise ValueError("The update download is larger than the allowed limit.")
                handle.write(chunk)


def fetch_sha256(url: str, timeout: float = 20.0) -> str:
    request = urllib.request.Request(
        url, headers={"User-Agent": "NumDen-updater"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = response.read(4096).decode("utf-8", errors="replace")
    match = re.search(r"\b([0-9a-fA-F]{64})\b", text)
    if not match:
        raise ValueError("Could not read the update checksum.")
    return match.group(1).lower()


def is_flatpak_environment() -> bool:
    return bool(os.environ.get("FLATPAK_ID")) or Path("/.flatpak-info").exists()


def download_and_install_update(
    data_dir: str | Path,
    asset_url: str,
    asset_name: str,
    sha256_url: str = "",
    *,
    expected_size: int | None = None,
    install_command: list[str] | None = None,
    timeout: float = 180.0,
) -> dict:
    """Download, verify and install a Flatpak update bundle."""
    if not asset_url:
        raise ValueError("No update download URL is available.")
    if not sha256_url:
        raise ValueError("No SHA-256 checksum URL was provided for the update.")
    safe_name = validate_update_asset_name(asset_name)
    if expected_size is not None and int(expected_size) > 0:
        expected_size = int(expected_size)
        if expected_size > MAX_UPDATE_BYTES:
            raise ValueError("The update asset is larger than the allowed limit.")
    else:
        expected_size = None
    updates_dir = Path(data_dir) / "updates"
    updates_dir.mkdir(parents=True, exist_ok=True)
    target = updates_dir / safe_name
    temp = updates_dir / (safe_name + ".part")

    expected_sha = fetch_sha256(sha256_url) if sha256_url else ""
    try:
        _download_file(asset_url, temp)
        actual_size = temp.stat().st_size
        if actual_size > MAX_UPDATE_BYTES:
            raise ValueError("The update download is larger than the allowed limit.")
        if expected_size is not None and actual_size != expected_size:
            raise ValueError(
                "Downloaded update size did not match the release asset size and was not installed."
            )
        digest = hashlib.sha256()
        with open(temp, "rb") as handle:
            for chunk in iter(lambda: handle.read(64 * 1024), b""):
                digest.update(chunk)
        actual_sha = digest.hexdigest().lower()
        if expected_sha and actual_sha != expected_sha:
            raise ValueError(
                "Downloaded update failed its SHA-256 checksum check and was not installed."
            )
        os.replace(temp, target)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass

    if install_command is not None:
        command = [*install_command, str(target)]
    elif is_flatpak_environment():
        command = [
            "flatpak-spawn",
            "--host",
            "flatpak",
            "install",
            "-y",
            "--user",
            "--reinstall",
            "--bundle",
            str(target),
        ]
    else:
        command = None
    if command is None:
        return {
            "ok": True,
            "installed": False,
            "downloaded_path": str(target),
            "message": (
                f"Update downloaded to {target}. Install it with: "
                f'flatpak install --user --reinstall --bundle "{target}"'
            ),
        }

    # The Flatpak process normally runs from /app/share/numden, which does
    # not exist on the host. flatpak-spawn forwards the caller's working
    # directory to the portal, so use a host-valid cwd for the host install.
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        cwd="/",
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            "Could not install the update"
            + (f": {detail[:500]}" if detail else ".")
        )
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
    return {
        "ok": True,
        "installed": True,
        "message": "Update installed. Restart NumDen to use the new version.",
    }


class UpdateChecker(threading.Thread):
    """Daemon thread checking GitHub at startup and once per interval."""

    def __init__(
        self,
        data_dir: str | Path,
        current_version: str,
        interval_seconds: int = DEFAULT_CHECK_INTERVAL_SECONDS,
    ):
        super().__init__(name="numden-update-checker", daemon=True)
        self.data_dir = Path(data_dir)
        self.current_version = current_version
        self.interval_seconds = max(1, int(interval_seconds))
        self.stop_event = threading.Event()

    def run(self) -> None:
        while not self.stop_event.is_set():
            if auto_update_enabled(self.data_dir):
                try:
                    check_for_update(
                        self.data_dir,
                        self.current_version,
                        interval_seconds=self.interval_seconds,
                    )
                except Exception:
                    pass
            if self.stop_event.wait(self.interval_seconds):
                break

    def stop(self) -> None:
        self.stop_event.set()
