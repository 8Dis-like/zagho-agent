"""Run the Mac's single, timezone-stable aggregate evidence publisher.

The private SQLite ledger stays under ``config/.data``.  This process only
starts ``deploy/cloud/export-memory.py``, whose publication step copies the
approved aggregate evidence into a fresh temporary clone.  One LaunchAgent
keeps this scheduler alive; a private advisory lock prevents a manual run or
a stale second process from exporting concurrently.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[2]
SHANGHAI = ZoneInfo("Asia/Shanghai")
SLOT_STATE = "last-successful-slot"
LOCK_NAME = "export.lock"


def current_slot(now: datetime) -> datetime:
    """Return the most recent 00:00, 06:00, 12:00, or 18:00 Shanghai slot."""

    local = now.astimezone(SHANGHAI)
    return local.replace(hour=local.hour - local.hour % 6, minute=0, second=0, microsecond=0)


def read_last_slot(state_dir: Path) -> datetime | None:
    path = state_dir / SLOT_STATE
    if not path.exists():
        return None
    try:
        value = path.read_text(encoding="utf-8").strip()
        slot = datetime.fromisoformat(value)
    except (OSError, ValueError):
        return None
    return slot.astimezone(SHANGHAI) if slot.tzinfo else None


def write_last_slot(state_dir: Path, slot: datetime) -> None:
    target = state_dir / SLOT_STATE
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=state_dir, delete=False) as handle:
        os.chmod(handle.name, 0o600)
        handle.write(slot.isoformat(timespec="seconds") + "\n")
        temporary = Path(handle.name)
    temporary.replace(target)


def export(state_dir: Path, config: Path) -> bool:
    command = [
        sys.executable,
        "-u",
        str(ROOT / "deploy/cloud/export-memory.py"),
        "--state-dir",
        str(state_dir),
        "--config",
        str(config),
    ]
    try:
        return subprocess.run(command, cwd=ROOT, check=False).returncode == 0
    except OSError as error:
        print(f"Unable to start aggregate export: {error}", file=sys.stderr, flush=True)
        return False


def sleep_until(target: datetime) -> None:
    while (remaining := (target - datetime.now(SHANGHAI)).total_seconds()) > 0:
        time.sleep(min(60, remaining))


def run_once(state_dir: Path, config: Path) -> int:
    slot = current_slot(datetime.now(SHANGHAI))
    succeeded = export(state_dir, config)
    if succeeded:
        write_last_slot(state_dir, slot)
        print(f"{datetime.now(SHANGHAI).isoformat(timespec='seconds')} published slot {slot.isoformat(timespec='seconds')}", flush=True)
        return 0
    print(f"{datetime.now(SHANGHAI).isoformat(timespec='seconds')} export failed", file=sys.stderr, flush=True)
    return 1


def serve(state_dir: Path, config: Path) -> int:
    """Publish missed slots on restart, then exactly on Shanghai six-hour marks."""

    while True:
        now = datetime.now(SHANGHAI)
        slot = current_slot(now)
        previous = read_last_slot(state_dir)
        if previous is None or previous < slot:
            if run_once(state_dir, config) != 0:
                time.sleep(300)
            continue
        sleep_until(slot + timedelta(hours=6))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--once", action="store_true", help="Export immediately, then exit.")
    args = parser.parse_args()

    state_dir = args.state_dir.resolve()
    config = args.config.resolve()
    if not config.is_file():
        parser.error("The private collector configuration is missing.")
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state_dir, 0o700)
    os.umask(0o077)

    with (state_dir / LOCK_NAME).open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another memory publisher already owns the private export lock.", file=sys.stderr)
            return 75
        return run_once(state_dir, config) if args.once else serve(state_dir, config)


if __name__ == "__main__":
    raise SystemExit(main())
