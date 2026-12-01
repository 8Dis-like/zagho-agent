"""Narrow, safe local maintenance operations.

These helpers intentionally operate on diagnostics only.  The SQLite ledger is
the durable source of habit evidence and must never be cleared by a routine
log-maintenance action.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class MonitorOutputClearResult:
    """The outcome of clearing one monitor stdout window."""

    path: Path
    existed: bool
    previous_bytes: int = 0


def clear_monitor_output_log(data_dir: Path) -> MonitorOutputClearResult:
    """Truncate ``monitor.out.log`` without replacing its active inode.

    launchd keeps the monitor's stdout file descriptor open for the lifetime
    of the worker.  Renaming or deleting the path would leave that worker
    writing to the old file.  ``ftruncate`` instead preserves the inode, so a
    stdout descriptor opened with append semantics continues writing to the
    fresh monitoring window.  Only a regular, non-symlinked file is accepted.
    """

    log_path = data_dir / "monitor.out.log"
    try:
        entry = os.lstat(log_path)
    except FileNotFoundError:
        return MonitorOutputClearResult(path=log_path, existed=False)
    if not stat.S_ISREG(entry.st_mode):
        raise ValueError("Refusing to clear a non-regular monitor output log: %s" % log_path)

    flags = os.O_WRONLY
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    try:
        descriptor = os.open(log_path, flags)
    except FileNotFoundError:
        # The log disappeared after lstat, which is equivalent to an absent
        # monitor output window.  Do not recreate it from the maintenance job.
        return MonitorOutputClearResult(path=log_path, existed=False)
    except OSError as error:
        raise ValueError("Refusing to open monitor output log safely: %s" % log_path) from error

    try:
        opened = os.fstat(descriptor)
        current = os.lstat(log_path)
        if (
            not stat.S_ISREG(opened.st_mode)
            or not stat.S_ISREG(current.st_mode)
            or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)
        ):
            raise ValueError("Monitor output log changed during maintenance: %s" % log_path)
        previous_bytes = opened.st_size
        os.ftruncate(descriptor, 0)
    finally:
        os.close(descriptor)

    return MonitorOutputClearResult(
        path=log_path,
        existed=True,
        previous_bytes=previous_bytes,
    )
