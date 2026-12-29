"""Exercise production and trial publication without reaching GitHub."""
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
                        exporter.verify_origin()
                else:
                    exporter.verify_origin()

    def test_scan_freshness(self):
        now = datetime.now(timezone.utc)
        self.assertTrue(exporter.recent_coverage((now - timedelta(minutes=10)).isoformat()))
        for timestamp in ("", (now + timedelta(minutes=1)).isoformat(),
                          (now - timedelta(minutes=46)).isoformat(), now.replace(tzinfo=None).isoformat()):
            self.assertFalse(exporter.recent_coverage(timestamp))

    def test_main_cannot_replace_evidence_with_a_stale_or_conflicting_scan(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }):
            state = Path(tmp)
            seed, remote = state / "seed", state / "bare.git"
            git("init", "-q", "-b", "main", seed)
            git("-C", seed, "commit", "--allow-empty", "-qm", "seed")
            git("clone", "--bare", seed, remote)
            output = state / "memory"
            monthly = output / "evidence/2026-12.md"
            monthly.parent.mkdir(parents=True)
            status = output / "COLLECTOR.md"
            files = [str(monthly), str(status)]

            def publish(scan, count, paths=None):
                status.write_text(f"Every configured tab was last scanned at or after **{scan}**.")
                monthly.write_text(f"Aggregate {count}\n")
                exporter.publish(remote.as_uri(), output, files if paths is None else paths, state)

            current = "2026-12-17T18:02:15+08:00"
            publish(current, 158)
            first = git("-C", remote, "rev-parse", "main")
            publish(current, 158)
            for scan in ("2026-12-13T13:20:41+08:00", "2026-12-17T10:02:15+00:00",
                         "2026-12-18T13:00:00", "invalid"):
                with self.subTest(scan=scan), self.assertRaises(exporter.CoverageError):
                    publish(scan, 109)
            for paths in (files[:1], files[1:]):
                with self.assertRaises(exporter.CoverageError):
                    publish(current, 109, paths)
            self.assertEqual(git("-C", remote, "rev-parse", "main"), first)
            self.assertEqual(git("-C", remote, "show", "main:memory/evidence/2026-12.md"), "Aggregate 158")

            # A later scan can legitimately reconcile a removed cell.
            publish("2026-12-17T10:02:16+00:00", 157)
            self.assertEqual(git("-C", remote, "rev-parse", "main^"), first)
            self.assertEqual(git("-C", remote, "show", "main:memory/evidence/2026-12.md"), "Aggregate 157")

            # A damaged baseline must not be mistaken for a new repository.
            git("-C", seed, "pull", "--ff-only", remote, "main")
            marker = seed / "memory/COLLECTOR.md"
            marker.write_text("Waiting for a scan.")
            for broken in ("malformed", "missing"):
                if broken == "missing":
                    marker.unlink()
                git("-C", seed, "commit", "-qam", broken)
                git("-C", seed, "push", remote, "main")
                with self.assertRaises(exporter.CoverageError):
                    publish("2026-12-18T10:00:00+08:00", 159)
                self.assertEqual(git("-C", remote, "rev-parse", "main"), git("-C", seed, "rev-parse", "HEAD"))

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
                with patch.object(exporter, "verify_origin"):
                    with self.assertRaises(ValueError):
                        exporter.publish(url, output, files + [str(raw)], state, trial_coverage=scan)
                    with self.assertRaises(exporter.CoverageError):
                        exporter.publish(url, output, files, state,
                                         trial_coverage=(datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat())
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
                def competing_write(**kwargs):
                    checks.append(True)
                    if len(checks) == 2:
                        peer = state / "peer"
                        git("clone", "-q", "-b", exporter.TRIAL_BRANCH, url, peer)
                        (peer / "peer.txt").write_text("concurrent")
                        git("-C", peer, "add", ".")
                        git("-C", peer, "commit", "-qm", "concurrent")
                        git("-C", peer, "push", "origin", exporter.TRIAL_BRANCH)
                monthly.write_text("Fixture aggregate 52\n")
                with patch.object(exporter, "verify_origin", side_effect=competing_write):
                    with self.assertRaises(subprocess.CalledProcessError):
                        exporter.publish(url, output, files, state, trial_coverage=scan)
                self.assertEqual(git("-C", remote, "show", exporter.TRIAL_BRANCH + ":peer.txt"), "concurrent")
                self.assertEqual(git("-C", remote, "rev-parse", "main"), main)


class PublicSummaryTests(TestCase):
    def test_only_total_and_month_survive(self):
        with tempfile.TemporaryDirectory() as root:
            source = Path(root) / "2026-12.md"
            target = Path(root) / "old.md"
            source.write_text("| Active LRPM material observations | 3 |\nsecret")
            self.assertNotIn("secret", exporter.public_summary(source, target))
            target.write_text("| Active LPRM material observations | 4 |")
            with self.assertRaises(exporter.CoverageError):
                exporter.public_summary(source, target)

    def test_ambiguous_total(self):
        with self.assertRaises(exporter.CoverageError):
            exporter.public_count("| Active LRPM material observations | 3 |\n" * 2)
