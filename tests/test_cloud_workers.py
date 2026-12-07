import importlib.util
import os
from datetime import datetime, timedelta
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from unittest import skipUnless, TestCase
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CLOUD = ROOT / "deploy/cloud"


@skipUnless(sys.platform.startswith("linux"), "Worker identification uses Linux procfs")
class CloudWorkerTests(TestCase):
    def test_weekly_check_in_waits_for_access_and_reserves_before_dispatch(self):
        spec = importlib.util.spec_from_file_location("hlens", CLOUD / "weekly-hlens.py")
        weekly = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(weekly)
        sunday = datetime(2026, 12, 13, 23, tzinfo=weekly.SHANGHAI)
        self.assertEqual(weekly.next_sunday(sunday - timedelta(seconds=1)), sunday)
        self.assertEqual(weekly.next_sunday(sunday), sunday + timedelta(weeks=1))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "schedule.json"
            state = {"environment": "fixture", "next_due": sunday.isoformat()}
            with patch.object(weekly, "check_service", return_value=False):
                weekly.dispatch(path, state, sunday)
            self.assertEqual(state["next_due"], sunday.isoformat())
            self.assertEqual(state["status"], "waiting_for_codex_access")
            with patch.object(weekly, "check_service", return_value=True), patch.object(
                weekly, "run_cli", side_effect=subprocess.TimeoutExpired("codex", 120)
            ) as submit:
                weekly.dispatch(path, state, sunday)
                weekly.dispatch(path, state, sunday + timedelta(minutes=1))
                self.assertEqual(submit.call_count, 1)
            self.assertEqual(state["next_due"], (sunday + timedelta(weeks=1)).isoformat())
            self.assertEqual(state["status"], "submission_unconfirmed")
            (path.parent / "publish-trial-evidence").touch(mode=0o600)
            accepted = subprocess.CompletedProcess([], 0, stdout="https://chatgpt.com/codex/tasks/task_fixture")
            with patch.object(weekly, "check_service", return_value=True), patch.object(
                weekly, "run_cli", return_value=accepted
            ) as submit:
                weekly.dispatch(path, state, sunday + timedelta(weeks=1))
            self.assertIn("codex/cloud-lprm-evidence", submit.call_args.args[0])
            self.assertEqual(state["last_task_url"], accepted.stdout)
            self.assertEqual(state["status"], "submitted")

    def test_concurrent_launch_stale_pid_and_restart_share_one_worker_per_role(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "deploy/cloud"
            scripts.mkdir(parents=True)
            launcher = scripts / "start-workers.py"
            shutil.copyfile(CLOUD / "start-workers.py", launcher)
            state = root / "state"
            state.mkdir()
            (state / "habit-agent.json").write_text("{}")
            module = root / "habit_agent.py"
            scheduler = scripts / "export_scheduler.py"
            # These synthetic workers record every start and then wait. They
            # use neither the actual collector module nor a Feishu credential.
            for program, role in [(module, "monitor"), (scheduler, "export")]:
                program.write_text(
                    "import os, time\nfrom pathlib import Path\n"
                    "with Path(%r).open('a') as f: print(os.getpid(), file=f)\n"
                    "time.sleep(20)\n" % str(state / (role + ".starts"))
                )
            cmd = [sys.executable, str(launcher), "--state-dir", str(state)]
            env = {"PATH": os.defpath}
            def worker_pids(role):
                file = state / (role + ".starts")
                return list(map(int, file.read_text().split())) if file.exists() else []

            try:
                launches = [
                    subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    for _ in range(2)
                ]
                for launcher_process in launches:
                    _, error = launcher_process.communicate(timeout=10)
                    self.assertEqual(launcher_process.returncode, 0, error)
                [monitor] = worker_pids("monitor")
                [exporter] = worker_pids("export")
                spec = importlib.util.spec_from_file_location("worker_launcher", launcher)
                worker_launcher = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(worker_launcher)
                with patch.object(Path, "readlink", side_effect=PermissionError):
                    self.assertTrue(worker_launcher.matches(monitor, "monitor", state))
                    self.assertTrue(worker_launcher.matches(exporter, "export", state))
                    self.assertFalse(worker_launcher.matches(exporter, "monitor", state))
                (state / "monitor.pid").write_text(str(os.getpid()))
                (state / "export.pid").write_text("unreadable")
                subprocess.run(cmd, check=True, env=env, capture_output=True)
                self.assertEqual(int((state / "monitor.pid").read_text()), monitor)
                self.assertEqual(int((state / "export.pid").read_text()), exporter)
                os.kill(monitor, signal.SIGTERM)
                for _ in range(100):
                    proc = Path("/proc") / str(monitor) / "cmdline"
                    try:
                        if not proc.read_bytes():
                            break
                    except FileNotFoundError:
                        break
                    time.sleep(0.01)
                subprocess.run(cmd, check=True, env=env, capture_output=True)
                self.assertEqual(len(worker_pids("monitor")), 2)
                self.assertEqual(worker_pids("export"), [exporter])
            finally:
                for role in ("monitor", "export"):
                    for pid in worker_pids(role):
                        try:
                            if (Path("/proc") / str(pid) / "cwd").resolve(strict=True) == root:
                                os.kill(pid, signal.SIGTERM)
                        except (FileNotFoundError, ProcessLookupError):
                            pass

    def test_six_hour_schedule_retries_locally(self):
        spec = importlib.util.spec_from_file_location("export_scheduler", CLOUD / "export_scheduler.py")
        scheduler = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(scheduler)
        when = datetime(2026, 12, 6, 23, 59, tzinfo=scheduler.SHANGHAI)
        self.assertEqual(scheduler.next_run(when, True), when + timedelta(minutes=1))
        self.assertEqual(scheduler.next_run(when, False), when + timedelta(minutes=5))
        with patch.dict(os.environ, {"HABIT_AGENT_EVIDENCE_REMOTE": "synthetic-remote"}):
            with patch.object(scheduler.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertTrue(scheduler.export(Path("/private/trial")))
            self.assertNotIn("HABIT_AGENT_EVIDENCE_REMOTE", run.call_args.kwargs["env"])
            self.assertIn("--trial", run.call_args.args[0])
