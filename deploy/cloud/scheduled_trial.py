"""Run one Cloud trial scan, optionally publishing the latest Shanghai export slot."""

from __future__ import annotations

import argparse
from datetime import datetime
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from habit_agent.config import AgentSettings
from habit_agent.feishu import FeishuLprmReader
from habit_agent.service import HabitAgent
from habit_agent.store import ActivityStore


SHANGHAI = ZoneInfo("Asia/Shanghai")
REQUIRED = ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "ZAGHO_LPRM_ROUTING")
TRIAL_MARKER_API = (
    "repos/8Dis-like/zagho-agent/contents/memory/COLLECTOR.md?ref=codex%2Fcloud-lprm-evidence"
)


def slot(when: datetime) -> datetime:
    if when.tzinfo is None:
        raise ValueError("Coverage must have a timezone.")
    local = when.astimezone(SHANGHAI)
    return local.replace(hour=local.hour // 6 * 6, minute=0, second=0, microsecond=0)


def child_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items()
            if not k.startswith(("FEISHU_", "ZAGHO_", "HABIT_AGENT_"))}


def remote_scan() -> datetime | None:
    result = subprocess.run(
        ["gh", "api", "--hostname", "github.com", "-H", "Accept: application/vnd.github.raw+json",
         TRIAL_MARKER_API],
        capture_output=True, text=True, env=child_env(), cwd=ROOT, timeout=30,
    )
    if result.returncode and "HTTP 404" in result.stderr:
        # The exporter independently verifies the private repository and
        # checks for an existing branch before bootstrapping a missing one.
        return None
    result.check_returncode()
    match = re.search(r"last scanned at or after [*]{2}([^*]+)[*]{2}", result.stdout)
    if not match:
        raise ValueError("Missing remote coverage.")
    stamp = datetime.fromisoformat(match[1])
    if stamp.tzinfo is None or stamp > datetime.now(SHANGHAI):
        raise ValueError("Invalid remote coverage.")
    return stamp.astimezone(SHANGHAI)


class TrialReader(FeishuLprmReader):
    """Reject missing responses and incorrect month routes before reconciliation."""

    def scan(self):
        snapshots = super().scan()
        for month, sheet in self.sheet.monthly_sheet_ids.items():
            if any(cell.local_date[:7] != month for cell in snapshots[sheet]):
                raise ValueError("Unexpected month in a configured tab.")
        if not any(snapshots.values()):
            raise ValueError("Empty trial workbook. Review the routing.")
        return snapshots

    def _get_daily_grid(self, sheet_id):
        rows, first = super()._get_daily_grid(sheet_id)
        if not any(rows):
            raise ValueError("Missing grid in a configured tab.")
        return rows, first


def scan_once(state: Path) -> datetime:
    env = child_env()
    env["ZAGHO_LPRM_ROUTING"] = os.environ["ZAGHO_LPRM_ROUTING"]
    subprocess.run([sys.executable, str(HERE / "prepare-pilot.py"), "--extend-months", str(state)],
                   check=True, capture_output=True, cwd=ROOT, timeout=30, env=env)
    settings = AgentSettings.load(state / "habit-agent.json")
    if not settings.database_path.is_relative_to(state):
        raise ValueError("Expected a private trial database.")
    routes = settings.sheet.monthly_sheet_ids
    if datetime.now(SHANGHAI).strftime("%Y-%m") not in routes or len(set(routes.values())) != len(routes):
        raise ValueError("Check monthly tab routing.")
    reader = TrialReader(settings.sheet, environ={key: os.environ[key] for key in REQUIRED[:2]})
    sources = tuple(reader.source_for_sheet(tab) for tab in reader.sheet_ids())
    with ActivityStore(settings.database_path) as store:
        baseline = store.last_lprm_coverage_at(sources) is None
        result = HabitAgent(settings, store).reconcile_lprm(reader)
        scan = store.last_lprm_coverage_at(sources)
        if scan is None or scan != result.observed_at:
            raise ValueError("This pass did not cover every tab.")
    print("Full scan", scan.isoformat(timespec="seconds"), "new baseline" if baseline else "reused ledger",
          flush=True)
    return scan


def publish_once(state: Path, scan: datetime) -> None:
    # Read the branch even on a cold start. The exporter checks the same slot
    # again inside the fresh clone, then uses a normal fast-forward push.
    previous = remote_scan()
    if previous is not None and slot(previous) >= slot(scan):
        print("Trial slot already published.", flush=True)
        return
    # Scope opt-in to this invocation. Even a hard kill cannot leave a marker
    # on the ledger that enables a different worker to publish.
    with tempfile.TemporaryDirectory(prefix="slot-", dir=state) as output:
        (Path(output) / "publish-trial-evidence").touch(mode=0o600, exist_ok=False)
        try:
            subprocess.run(
                [sys.executable, str(HERE / "export-memory.py"), "--trial",
                 "--trial-slot-start", slot(scan).isoformat(), "--state-dir", output,
                 "--config", str(state / "habit-agent.json")],
                env=child_env(), cwd=ROOT, timeout=600, capture_output=True, check=True,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            # A competing push or a lost response can still mean the slot is covered.
            pass
    published = remote_scan()
    if published is None or slot(published) < slot(scan):
        raise ValueError("Remote slot unconfirmed.")
    print("Confirmed trial coverage on GitHub", published.isoformat(timespec="seconds"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--publish", action="store_true", help="Publish to codex/cloud-lprm-evidence only.")
    args = parser.parse_args()
    missing = [key for key in REQUIRED if not os.environ.get(key, "").strip()]
    if missing:
        parser.error("Missing Cloud runtime bindings: " + ", ".join(missing))
    os.umask(0o077)
    state = args.state_dir.resolve()
    if state.is_relative_to(ROOT) or args.state_dir.is_symlink():
        parser.error("Use a dedicated private state directory outside the checkout.")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.stat().st_uid != os.geteuid() or state.stat().st_mode & 0o077:
        parser.error("The trial state directory must be owner-only.")
    with (state / "scheduled-trial.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("A Cloud trial pass is already running.", file=sys.stderr)
            return 75
        if any((state / name).exists() for name in ("monitor.pid", "export.pid", "publish-trial-evidence")):
            parser.error("Use dedicated scheduled state. Check for existing workers or a leftover marker.")
        stage = "configuration or Feishu scan"
        try:
            scan = scan_once(state)
            if args.publish:
                stage = "trial GitHub publication or verification"
                publish_once(state, scan)
        except Exception:
            # Feishu errors can include URLs and raw response bodies.
            print("Cloud trial failed during " + stage + ".", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
