"""Evidence for the optional local CLI backup gate."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from adhd_hub.backlog.journal import OperationError

_KEY = "backlog_last_durable_export"


def _signature(info):
    # A write followed by restoring the mtime still changes the inode's ctime.
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def record_encrypted_export(db_path, archive, cutoff, file_info):
    artifact = archive.resolve(strict=True)
    signature = _signature(file_info)
    if _signature(artifact.stat()) != signature:
        raise OSError("Encrypted backup changed before its receipt could be recorded")
    receipt = {
        "encrypted": True, "path": str(artifact), "signature": signature, "cutoff": cutoff,
    }
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(
            """INSERT INTO meta (key,value) VALUES (?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (_KEY, json.dumps(receipt)),
        )


def require_export(conn, verified_at):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (_KEY,)).fetchone()
    if row:
        try:
            receipt = json.loads(row["value"])
            if (
                isinstance(receipt, dict)
                and receipt.get("encrypted") is True
                and datetime.fromisoformat(receipt["cutoff"]) > datetime.fromisoformat(verified_at)
                and _signature(Path(receipt["path"]).stat()) == receipt["signature"]
            ):
                return
        except (OSError, ValueError, TypeError, KeyError):
            pass
    raise OperationError("backlog_backup_required", status="failed_permanent")


def policy_needs_export(db_path):
    if not db_path.is_file():
        return False
    with closing(sqlite3.connect(db_path)) as conn:
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='backlog_policies'"
        ).fetchone():
            return False
        return conn.execute(
            "SELECT 1 FROM backlog_policies WHERE json_extract(policy,'$.remote.require_backup')=1"
        ).fetchone() is not None
