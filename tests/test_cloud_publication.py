"""Exercise the opt-in trial publisher without reaching GitHub."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("export_memory", ROOT / "deploy/cloud/export-memory.py")
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


def git(*args):
    return subprocess.check_output(["git", *map(str, args)], text=True, stderr=subprocess.PIPE).strip()


class CloudPublicationTests(TestCase):
    def test_opt_in_requires_private_empty_marker_owned_by_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            marker = state / "publish-trial-evidence"
            self.assertFalse(exporter.trial_enabled(state))
            marker.touch(mode=0o600)
            self.assertTrue(exporter.trial_enabled(state))
            marker.chmod(0o644)
            with self.assertRaises(ValueError):
                exporter.trial_enabled(state)
            marker.unlink()
            marker.symlink_to("/dev/null")
            with self.assertRaises(ValueError):
                exporter.trial_enabled(state)

    def test_private_repository_identity_is_required(self):
        info = dict(private=True, full_name=exporter.TRIAL_REPO, id=exporter.TRIAL_REPOSITORY_ID)
        for override in ({"private": False}, {"id": 42}, {"full_name": "other/repo"}, {}):
            git_and_api = [exporter.TRIAL_REMOTE, json.dumps(dict(info, **override))]
            with patch.object(subprocess, "check_output", side_effect=git_and_api):
                if override:
                    with self.assertRaises(ValueError):
                        exporter.verify_private_origin()
                else:
                    exporter.verify_private_origin()

    def test_scan_freshness(self):
        now = datetime.now(timezone.utc)
        self.assertTrue(exporter.recent_coverage((now - timedelta(minutes=10)).isoformat()))
        for timestamp in ("", (now + timedelta(minutes=1)).isoformat(),
                          (now - timedelta(minutes=46)).isoformat(), now.replace(tzinfo=None).isoformat()):
            self.assertFalse(exporter.recent_coverage(timestamp))

    def test_real_git_bootstrap_and_concurrent_update(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }):
            state = Path(tmp)
            seed, remote = state / "seed", state / "bare.git"
            git("init", "-q", "-b", "main", seed)
            (seed / "README").write_text("fixture")
            git("-C", seed, "add", ".")
            git("-C", seed, "commit", "-qm", "seed")
            git("clone", "--bare", seed, remote)
            url = remote.as_uri()
            main = git("-C", remote, "rev-parse", "main")
            output = state / "memory"
            monthly = output / "evidence/2026-12.md"
            monthly.parent.mkdir(parents=True)
            monthly.write_text("Fixture aggregate 51\n")
            status = output / "COLLECTOR.md"
            scan = datetime.now(timezone.utc).isoformat()
            status.write_text("Every configured tab was last scanned at or after **" + scan + "**.")
            files = [str(monthly), str(status)]
            raw = output / "private.db"
            raw.write_text("fixture-private")
            with patch.object(exporter, "TRIAL_REMOTE", url), redirect_stdout(StringIO()):
                with patch.object(exporter, "verify_private_origin"):
                    with self.assertRaises(ValueError):
                        exporter.publish(url, output, files + [str(raw)], state, trial_coverage=scan)
                    exporter.publish(url, output, files, state, trial_coverage=scan)
                    first = git("-C", remote, "rev-parse", exporter.TRIAL_BRANCH)
                    exporter.publish(url, output, files, state, trial_coverage=scan)
                    self.assertEqual(first, git("-C", remote, "rev-parse", exporter.TRIAL_BRANCH))
                    # A second workspace may have checked the slot before the
                    # first push. Even a changed payload must skip this slot.
                    monthly.write_text("Simulated competing scan\n")
                    exporter.publish(url, output, files, state, trial_coverage=scan, trial_slot_start=scan)
                    self.assertEqual(first, git("-C", remote, "rev-parse", exporter.TRIAL_BRANCH))
                    self.assertEqual(
                        set(git("-C", remote, "diff", "--name-only", main, first).splitlines()),
                        {"memory/evidence/2026-12.md", "memory/COLLECTOR.md"},
                    )
                # Advance the branch after the export checkout. Ordinary Git
                # fast-forward checks must preserve that writer's commit.
                checks = []
                def competing_write():
                    checks.append(True)
                    if len(checks) == 2:
                        peer = state / "peer"
                        git("clone", "-q", "-b", exporter.TRIAL_BRANCH, url, peer)
                        (peer / "peer.txt").write_text("concurrent")
                        git("-C", peer, "add", ".")
                        git("-C", peer, "commit", "-qm", "concurrent")
                        git("-C", peer, "push", "origin", exporter.TRIAL_BRANCH)
                monthly.write_text("Fixture aggregate 52\n")
                with patch.object(exporter, "verify_private_origin", side_effect=competing_write):
                    with self.assertRaises(subprocess.CalledProcessError):
                        exporter.publish(url, output, files, state, trial_coverage=scan)
                self.assertEqual(git("-C", remote, "show", exporter.TRIAL_BRANCH + ":peer.txt"), "concurrent")
                self.assertEqual(git("-C", remote, "rev-parse", "main"), main)
