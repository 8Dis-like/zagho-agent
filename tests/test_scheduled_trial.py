"""Offline checks for the one-shot Codex Cloud trial."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

from deploy.cloud import scheduled_trial as trial


class ScheduledTrialTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve() / "state"
        self.state.mkdir(mode=0o700)
        self.now = datetime.now(trial.SHANGHAI)
        self.month = self.now.strftime("%Y-%m")
        self.last_month = (self.now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        routing = {"spreadsheet_token": "private-book",
                   "monthly_sheet_ids": {self.month: "a", self.last_month: "b"}}
        env = patch.dict(os.environ, {
            "FEISHU_APP_ID": "fixture", "FEISHU_APP_SECRET": "private-secret",
            "FEISHU_ACCESS_TOKEN": "expired", "ZAGHO_LPRM_ROUTING": json.dumps(routing),
            "HABIT_AGENT_CONFIG": "/wrong-config", "HABIT_AGENT_EVIDENCE_REMOTE": "wrong-remote",
        })
        env.start()
        self.addCleanup(env.stop)

    def test_wall_clock_from_utc_including_midnight_rollover(self):
        for hour in range(24):
            local = datetime(2026, 12, 14, hour, tzinfo=trial.SHANGHAI)
            expected = local.replace(hour=hour // 6 * 6)
            self.assertEqual(trial.slot(local.astimezone(timezone.utc)), expected)
            if hour % 6 == 0:
                self.assertEqual(trial.slot(local - timedelta(seconds=1)), expected - timedelta(hours=6))
        with self.assertRaises(ValueError):
            trial.slot(datetime(2026, 12, 14))

    def test_real_reconciliation_with_synthetic_tabs(self):
        requests = []

        def read(reader, method, path):
            self.assertEqual(method, "GET")
            self.assertNotIn("FEISHU_ACCESS_TOKEN", reader._environ)
            requests.append(path)
            return {"valueRange": {"values": [["1", "", "private-title"]]}}

        output = StringIO()
        with patch.object(trial.TrialReader, "_request", read), redirect_stdout(output):
            trial.scan_once(self.state)
            trial.scan_once(self.state)
        self.assertEqual(len(requests), 4)
        self.assertEqual(len(set(requests)), 2)
        self.assertIn("new baseline", output.getvalue())
        self.assertIn("reused ledger", output.getvalue())
        self.assertNotIn("private-", output.getvalue())
        self.assertNotIn("private-secret", (self.state / "habit-agent.json").read_text())
        self.assertFalse((self.state / "publish-trial-evidence").exists())

    def test_bad_or_incomplete_tabs_do_not_publish_or_disclose(self):
        good = {"valueRange": {"values": [["1", "", "private-title"]]}}
        with redirect_stdout(StringIO()), patch.object(trial.TrialReader, "_request", return_value=good):
            trial.scan_once(self.state)
        for error in ({}, RuntimeError("private-book"), {"valueRange": {"values": [[]]}}):
            stderr = StringIO()
            with patch.object(trial.TrialReader, "_request", side_effect=[good, error]), \
                    patch.object(trial, "publish_once") as publish, redirect_stderr(stderr), \
                    patch.object(sys, "argv", ["trial", "--state-dir", str(self.state), "--publish"]):
                mask = os.umask(0o077)
                try:
                    self.assertEqual(trial.main(), 1)
                finally:
                    os.umask(mask)
            self.assertNotIn("private-", stderr.getvalue())
            publish.assert_not_called()

    def test_previous_remote_slot_and_readback_are_required(self):
        old = self.now - timedelta(hours=6)
        marker = self.state / "publish-trial-evidence"

        def export(cmd, **kwargs):
            self.assertFalse(marker.exists())
            temporary_marker = Path(cmd[cmd.index("--state-dir") + 1]) / marker.name
            self.assertTrue(temporary_marker.is_file())
            self.assertEqual(temporary_marker.stat().st_mode & 0o777, 0o600)
            self.assertIn("--trial", cmd)
            self.assertIn(trial.slot(self.now).isoformat(), cmd)
            self.assertFalse(any(k.startswith(("FEISHU_", "ZAGHO_", "HABIT_AGENT_")) for k in kwargs["env"]))

        with patch.object(trial.subprocess, "run", side_effect=export) as run, redirect_stdout(StringIO()):
            with patch.object(trial, "remote_scan", return_value=self.now):
                trial.publish_once(self.state, self.now)
                run.assert_not_called()
            with patch.object(trial, "remote_scan", return_value=old), self.assertRaises(ValueError):
                trial.publish_once(self.state, self.now)
            self.assertFalse(marker.exists())
            with patch.object(trial, "remote_scan", side_effect=[old, self.now]):
                trial.publish_once(self.state, self.now)
            self.assertEqual(run.call_count, 2)
            self.assertFalse(marker.exists())
            run.side_effect = subprocess.CalledProcessError(1, ["git", "push"])
            with patch.object(trial, "remote_scan", side_effect=[None, self.now]):
                trial.publish_once(self.state, self.now)
            self.assertEqual(list(self.state.iterdir()), [])

    def test_only_new_months_can_be_added_to_existing_state(self):
        good = {"valueRange": {"values": [["1", "", "private-title"]]}}
        with redirect_stdout(StringIO()), patch.object(trial.TrialReader, "_request", return_value=good):
            trial.scan_once(self.state)
            routing = json.loads(os.environ["ZAGHO_LPRM_ROUTING"])
            tabs = routing["monthly_sheet_ids"]
            next_month = (self.now.replace(day=1) + timedelta(days=32)).strftime("%Y-%m")
            tabs[next_month] = "c"
            os.environ["ZAGHO_LPRM_ROUTING"] = json.dumps(routing)
            trial.scan_once(self.state)
            old = (self.state / "habit-agent.json").read_bytes()
            for bad_tabs in ({self.month: "a"}, dict(tabs, **{self.month: "changed"})):
                os.environ["ZAGHO_LPRM_ROUTING"] = json.dumps(dict(routing, monthly_sheet_ids=bad_tabs))
                with self.assertRaises(subprocess.CalledProcessError):
                    trial.scan_once(self.state)
                self.assertEqual((self.state / "habit-agent.json").read_bytes(), old)

    def test_remote_missing_vs_inaccessible_or_invalid(self):
        for code, message in ((1, "HTTP 404"), (1, "HTTP 403"), (0, "")):
            result = subprocess.CompletedProcess(["gh"], code, "corrupt", message)
            with patch.object(trial.subprocess, "run", return_value=result):
                if "404" in message:
                    self.assertIsNone(trial.remote_scan())
                else:
                    with self.assertRaises((ValueError, subprocess.CalledProcessError)):
                        trial.remote_scan()
