"""Run six-hour aggregate exports for this Cloud trial."""
import argparse
from datetime import datetime, timedelta
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import time
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[2]
SHANGHAI = ZoneInfo("Asia/Shanghai")


def next_run(finished, succeeded):
    if not succeeded:
        return finished + timedelta(minutes=5)
    hour = finished.replace(minute=0, second=0, microsecond=0)
    return hour + timedelta(hours=6 - hour.hour % 6)


def export(state_dir):
    env = os.environ.copy()
    env.pop("HABIT_AGENT_EVIDENCE_REMOTE", None)
    try:
        result = subprocess.run(
            [
                sys.executable, str(ROOT / "deploy/cloud/export-memory.py"),
                "--trial", "--state-dir", str(state_dir), "--config", str(state_dir / "habit-agent.json"),
            ],
            cwd=ROOT,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=600,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, type=Path)
    state_dir = parser.parse_args().state_dir.resolve()
    os.umask(0o077)
    with (state_dir / "trial-export.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("A trial export scheduler already holds the lock.", file=sys.stderr)
            return 1
        while True:
            succeeded = export(state_dir)
            now = datetime.now(SHANGHAI)
            print(now.isoformat(timespec="seconds"), "success" if succeeded else "failure", flush=True)
            due = next_run(now, succeeded)
            while (delay := (due - datetime.now(SHANGHAI)).total_seconds()) > 0:
                time.sleep(min(60, delay))


if __name__ == "__main__":
    sys.exit(main())
