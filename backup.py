"""Backup helpers for NumDen.

A backup is a .tar.gz containing a consistent SQLite snapshot, every uploaded
file, and a small manifest. Archives are written atomically and old ones are
pruned so the backup folder stays small.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

ARCHIVE_PREFIX = "numden-"
_DATA_LOCK = threading.RLock()


@contextmanager
def data_lock():
    """Coordinate snapshotting with upload-file writes and deletes.

    Backup and restore hold this lock while copying or replacing the database
    and uploads directory. The app's upload helpers also take it around file
    creation and deletion, so a backup cannot capture an attachment row whose
    file is deleted halfway through the snapshot.
    """
    with _DATA_LOCK:
        yield
# Backups created by the previous SolBook app name remain restorable/downloadable.
LEGACY_ARCHIVE_PREFIXES = ("solbook-",)


def backup_interval_days() -> int:
    try:
        value = int(os.environ.get("BACKUP_INTERVAL_DAYS", "30"))
    except ValueError:
        value = 30
    return max(1, value)


def backup_keep_count() -> int:
    try:
        value = int(os.environ.get("BACKUP_KEEP", "12"))
    except ValueError:
        value = 12
    return max(1, value)


def backup_check_seconds() -> int:
    try:
        value = int(os.environ.get("BACKUP_CHECK_SECONDS", "1800"))
    except ValueError:
        value = 1800
    return max(5, value)


def list_backups(backup_dir: Path) -> list[dict]:
    """Return existing archives, newest first."""
    backup_dir = Path(backup_dir)
    if not backup_dir.is_dir():
        return []
    entries = []
    archive_paths = []
    for prefix in (ARCHIVE_PREFIX, *LEGACY_ARCHIVE_PREFIXES):
        archive_paths.extend(backup_dir.glob(f"{prefix}*.tar.gz"))
    for path in archive_paths:
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        entries.append(
            {
                "name": path.name,
                "path": path,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).astimezone(),
                "mtime_ts": stat.st_mtime,
                "mtime_ns": stat.st_mtime_ns,
            }
        )
    entries.sort(key=lambda item: (item["mtime_ns"], item["name"]), reverse=True)
    return entries


def latest_backup(backup_dir: Path) -> dict | None:
    entries = list_backups(backup_dir)
    return entries[0] if entries else None


def backup_due(backup_dir: Path, interval_days: int | None = None) -> bool:
    interval_days = interval_days or backup_interval_days()
    latest = latest_backup(backup_dir)
    if latest is None:
        return True
    # A corrupt or truncated archive is not a usable recovery point; treat it
    # as no backup so the next launch creates a fresh one.
    try:
        if not tarfile.is_tarfile(latest["path"]):
            return True
    except (OSError, tarfile.TarError):
        return True
    return (time.time() - latest["mtime_ts"]) >= interval_days * 86400


def create_backup(
    db_path: Path,
    upload_dir: Path,
    backup_dir: Path,
    keep: int | None = None,
) -> Path:
    """Create one backup archive and prune older archives beyond ``keep``."""
    db_path = Path(db_path)
    upload_dir = Path(upload_dir)
    backup_dir = Path(backup_dir)
    keep = keep or backup_keep_count()

    backup_dir.mkdir(parents=True, exist_ok=True)
    lock_path = backup_dir / ".backup.lock"

    with open(lock_path, "w", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            with data_lock():
                return _create_backup_locked(db_path, upload_dir, backup_dir, keep)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _create_backup_locked(
    db_path: Path, upload_dir: Path, backup_dir: Path, keep: int
) -> Path:
    if not db_path.is_file():
        raise FileNotFoundError(f"Database not found: {db_path}")

    now = datetime.now().astimezone()
    stamp = now.strftime("%Y%m%d-%H%M%S")
    base_name = f"{ARCHIVE_PREFIX}{stamp}"
    archive_path = backup_dir / f"{base_name}.tar.gz"
    counter = 2
    while archive_path.exists():
        archive_path = backup_dir / f"{base_name}-{counter}.tar.gz"
        counter += 1

    work_dir = Path(tempfile.mkdtemp(prefix=".backup-work-", dir=backup_dir))
    temp_archive = backup_dir / f".{archive_path.name}.tmp"
    try:
        snapshot_path = work_dir / "ledger.db"

        # sqlite3's backup API gives a consistent snapshot even while the app
        # is writing and the database is in WAL mode.
        source = sqlite3.connect(str(db_path))
        try:
            target = sqlite3.connect(str(snapshot_path))
            try:
                source.backup(target)
            finally:
                target.close()
        finally:
            source.close()

        uploads_snapshot = work_dir / "uploads"
        uploads_snapshot.mkdir(parents=True, exist_ok=True)
        if upload_dir.is_dir():
            for item in upload_dir.iterdir():
                if item.is_file() and not item.is_symlink():
                    shutil.copy2(item, uploads_snapshot / item.name)

        check = sqlite3.connect(str(snapshot_path))
        try:
            counts = {}
            for table in ("orders", "expenses", "notes", "attachments", "payments"):
                try:
                    counts[table] = check.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                except sqlite3.OperationalError:
                    continue
        finally:
            check.close()

        manifest = {
            "app": "numden",
            "format": 1,
            "created_at": now.isoformat(timespec="seconds"),
            "counts": counts,
            "files": sorted(
                p.name for p in uploads_snapshot.iterdir() if p.is_file()
            ),
        }
        (work_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )

        with tarfile.open(temp_archive, "w:gz") as tar:
            for name in ("ledger.db", "manifest.json"):
                tar.add(work_dir / name, arcname=name)
            tar.add(uploads_snapshot, arcname="uploads")

        os.replace(temp_archive, archive_path)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        try:
            temp_archive.unlink()
        except FileNotFoundError:
            pass

    # Prune after a successful write. Keep the newest ``keep`` archives.
    for old in list_backups(backup_dir)[keep:]:
        try:
            old["path"].unlink()
        except FileNotFoundError:
            pass

    return archive_path


def database_has_data(db_path: Path) -> bool:
    """True when there is anything worth backing up."""
    if not Path(db_path).is_file():
        return False
    conn = sqlite3.connect(str(db_path))
    try:
        for table in ("orders", "expenses", "notes", "attachments", "payments"):
            try:
                if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    return True
            except sqlite3.OperationalError:
                continue
        return False
    finally:
        conn.close()


def maybe_backup(
    db_path: Path,
    upload_dir: Path,
    backup_dir: Path,
    *,
    force: bool = False,
    interval_days: int | None = None,
    keep: int | None = None,
) -> Path | None:
    """Back up when forced or due. Returns the new archive, or None if skipped."""
    interval_days = interval_days or backup_interval_days()
    if not force:
        if not backup_due(backup_dir, interval_days):
            return None
        if not database_has_data(db_path):
            return None
    return create_backup(db_path, upload_dir, backup_dir, keep=keep)


class BackupScheduler:
    """Tiny daemon thread that checks whether a backup is due."""

    def __init__(self, app) -> None:
        self.app = app
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name="numden-backup", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        check_seconds = backup_check_seconds()
        # Run promptly on startup, then check on a fixed interval.
        while not self._stop.is_set():
            try:
                self._check_once()
            except Exception:  # keep the scheduler alive on unexpected errors
                self.app.logger.exception("Weekly backup check failed")
            self._stop.wait(check_seconds)

    def _check_once(self) -> None:
        config = self.app.config
        archive = maybe_backup(
            config["DB_PATH"],
            config["UPLOAD_DIR"],
            config["BACKUP_DIR"],
            force=False,
        )
        if archive is not None:
            self.app.logger.info("Weekly backup created: %s", archive.name)
        else:
            self.app.logger.debug("Backup check: not due or no data yet")


def _main() -> None:
    base = Path(__file__).resolve().parent
    data_dir = Path(os.environ.get("DATA_DIR", str(base / "data"))).resolve()
    archive = create_backup(
        data_dir / "ledger.db", data_dir / "uploads", data_dir / "backups"
    )
    print(archive)


if __name__ == "__main__":
    _main()
