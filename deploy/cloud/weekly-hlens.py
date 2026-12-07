"""Dispatch the weekly HLens check-in from an active Cloud instance."""

import argparse
from datetime import datetime, time as wall_time, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from zoneinfo import ZoneInfo


SHANGHAI = ZoneInfo("Asia/Shanghai")
BRIEF = (
    "Run the weekly HLens check-in for 8Dis-like/zagho-agent. Follow "
    "memory/CLOUD_REFLECTION.md using only the private repository's aggregate "
    "evidence. Read memory/COLLECTOR.md if present and report evidence freshness. "
    "Give the concise result in this task. Only update memory/HLENS.md if "
    "warranted. Do not push, access Feishu, or open private ledgers."
)


def next_sunday(now):
    local = now.astimezone(SHANGHAI)
    sunday = local.date() + timedelta(days=(6 - local.weekday()) % 7)
    due = datetime.combine(sunday, wall_time(23), SHANGHAI)
    return due if due > local else due + timedelta(weeks=1)


def save(path, state):
    temporary = path.with_suffix(".new")
    temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def run_cli(args, timeout):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("FEISHU_", "ZAGHO_", "HABIT_AGENT_"))}
    # The CLI may write an error.log on a failed network request.
    with tempfile.TemporaryDirectory(prefix="hlens-cli-") as directory:
        return subprocess.run(
            ["codex", "cloud", *args], cwd=directory, env=env, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout,
        )


def check_service(environment):
    try:
        check = run_cli(["list", "--env", environment, "--limit", "1", "--json"], 30)
        return check.returncode == 0 and isinstance(json.loads(check.stdout), (dict, list))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def dispatch(path, state, now):
    due = datetime.fromisoformat(state["next_due"])
    if now < due:
        return
    if not check_service(state["environment"]):
        state.update(status="waiting_for_codex_access", service_access="unverified", last_attempt=now.isoformat())
        save(path, state)
        return

    # Reserve the occurrence before submitting. An interrupted request might
    # already have created a task. Replaying it could duplicate the check-in.
    branch = "codex/cloud-lprm-evidence" if (path.parent / "publish-trial-evidence").is_file() else "main"
    state.update(next_due=next_sunday(now).isoformat(), status="submission_unconfirmed", service_access="verified",
                 last_attempt=now.isoformat(), last_branch=branch)
    save(path, state)
    try:
        result = run_cli(["exec", "--env", state["environment"], "--branch", branch, BRIEF], 120)
    except (OSError, subprocess.TimeoutExpired):
        return
    if result.returncode == 0:
        state.update(status="submitted", last_submission=now.isoformat())
        links = re.findall(r"https://chatgpt\.com/(?:codex/)?[\w/-]+", result.stdout)
        if links:
            state["last_task_url"] = links[-1]
        save(path, state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--environment", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    state_dir = args.state_dir.resolve()
    path = state_dir / "hlens-schedule.json"
    with (state_dir / "hlens.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.exists():
            state = json.loads(path.read_text(encoding="utf-8"))
            if state["environment"] != args.environment:
                parser.error("Existing schedule selects a different Cloud environment.")
        else:
            state = {"environment": args.environment, "timezone": "Asia/Shanghai",
                     "next_due": next_sunday(datetime.now(SHANGHAI)).isoformat(),
                     "status": "scheduled"}
        state["service_access"] = "verified" if check_service(args.environment) else "unverified"
        state["last_service_check"] = datetime.now(SHANGHAI).isoformat()
        save(path, state)
        while True:
            now = datetime.now(SHANGHAI)
            dispatch(path, state, now)
            seconds = (datetime.fromisoformat(state["next_due"]) - now).total_seconds()
            time.sleep(min(60, seconds) if seconds > 0 else 900)


if __name__ == "__main__":
    main()
