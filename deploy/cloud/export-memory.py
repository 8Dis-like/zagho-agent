"""Export aggregate evidence locally and optionally publish it to GitHub."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]


TRIAL_REPO = "8Dis-like/zagho-agent"
TRIAL_REMOTE = "https://github.com/8Dis-like/zagho-agent.git"
TRIAL_REPOSITORY_ID = 1476161851
TRIAL_BRANCH = "codex/cloud-lprm-evidence"


class CoverageError(ValueError):
    """A scan conflict that can be reported without exposing private data."""


def read_coverage(marker: Path) -> datetime:
    matches = re.findall(r"last scanned at or after [*]{2}([^*]+)[*]{2}", marker.read_text())
    if len(matches) != 1:
        raise CoverageError("Expected one scan timestamp in COLLECTOR.md.")
    try:
        stamp = datetime.fromisoformat(matches[0])
    except ValueError as exc:
        raise CoverageError("Invalid scan timestamp in COLLECTOR.md.") from exc
    if stamp.tzinfo is None:
        raise CoverageError("The scan timestamp in COLLECTOR.md needs a timezone.")
    return stamp


def trial_enabled(state_dir: Path) -> bool:
    try:
        marker = (state_dir / "publish-trial-evidence").lstat()
    except FileNotFoundError:
        return False
    directory = state_dir.stat()
    if (not stat.S_ISREG(marker.st_mode) or marker.st_uid != os.geteuid()
            or stat.S_IMODE(marker.st_mode) != 0o600 or marker.st_size != 0
            or directory.st_uid != os.geteuid() or directory.st_mode & 0o077):
        raise ValueError("Use an empty owner-only publication marker in a private trial directory.")
    return True


def public_count(body: str) -> int:
    values = re.findall(r"^\| Active (?:LRPM|LPRM) material observations \| ([0-9]+) \|$", body, re.M)
    if len(values) != 1:
        raise CoverageError("Missing or ambiguous material total.")
    return int(values[0])


def public_summary(source: Path, target: Path) -> str:
    # Rebuild from numeric fields only. Never forward generated free text.
    if source.name == "COLLECTOR.md":
        stamp = read_coverage(source).isoformat(timespec="seconds")
        return f"# LRPM collector\n\nEvery configured tab was last scanned at or after **{stamp}**.\n"
    count = public_count(source.read_text())
    if target.exists() and count < public_count(target.read_text()):
        raise CoverageError("Monthly observation count decreased.")
    month = datetime.strptime(source.stem, "%Y-%m").strftime("%Y-%m")
    return (f"# LRPM monthly summary — {month}\n\n"
            "| Signal | Value |\n| --- | ---: |\n"
            f"| Active LRPM material observations | {count} |\n\n"
            "Only monthly material totals are published. See COLLECTOR.md for coverage.\n")


def verify_origin(*, public=False) -> None:
    origin = subprocess.check_output(["git", "remote", "get-url", "origin"], cwd=ROOT, text=True).strip()
    info = json.loads(subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", "repos/" + TRIAL_REPO], text=True,
        cwd=ROOT, timeout=30,
    ))
    if (origin != TRIAL_REMOTE or info.get("private") is not (not public) or info.get("id") != TRIAL_REPOSITORY_ID
            or info.get("full_name") != TRIAL_REPO):
        raise ValueError("The trial requires the designated GitHub repository and expected visibility.")


def recent_coverage(coverage: str) -> bool:
    if not coverage:
        return False
    scan = datetime.fromisoformat(coverage)
    return scan.tzinfo is not None and timedelta(0) <= datetime.now(timezone.utc) - scan <= timedelta(minutes=45)


def safe_path(path: Path, root: Path) -> bool:
    """Accept a regular path contained by ``root`` without rejecting /var aliases.

    macOS commonly exposes a real directory through both ``/var`` and
    ``/private/var``.  Comparing a lexical path to ``resolve()`` mistakes that
    harmless alias for a symlink.  Check the leaf separately, then compare both
    resolved locations to retain the actual containment guarantee.
    """

    try:
        return not path.is_symlink() and path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def publish(remote: str, output: Path, files: list[str], state_dir: Path, *,
            trial_coverage: str = "", trial_slot_start: str = "") -> None:
    public = os.environ.get("HLENS_PUBLIC_MONTHLY") == "1"
    if public and not (trial_slot_start and trial_coverage):
        raise ValueError("Public mode requires a scheduled trial.")
    branch = TRIAL_BRANCH if trial_coverage else "main"
    base = branch
    git_env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    if trial_slot_start and (not trial_coverage or
                             datetime.fromisoformat(trial_coverage) < datetime.fromisoformat(trial_slot_start)):
        raise ValueError("A scheduled trial needs coverage from this slot.")
    if trial_coverage:
        if remote != TRIAL_REMOTE or not recent_coverage(trial_coverage):
            raise ValueError("Waiting for fresh full coverage from the Cloud trial.")
        verify_origin(public=public)
        ref = subprocess.run(
            ["git", "ls-remote", "--exit-code", "--heads", remote, "refs/heads/" + branch],
            env=git_env, stdout=subprocess.DEVNULL,
        )
        if ref.returncode == 2:
            base = "main"
        else:
            ref.check_returncode()
    with tempfile.TemporaryDirectory(prefix="memory-publish-", dir=state_dir) as tmp:
        checkout = Path(tmp)
        checkout_root = checkout.resolve()
        subprocess.run(
            ["git", "clone", "--quiet", "--depth=1", "--no-tags", "--branch", base, "--", remote, tmp],
            env=git_env, check=True,
        )
        # A fast-forward push can still roll back evidence if a worker woke
        # with an old ledger. Compare the two snapshots in this fresh clone.
        marker = checkout / "memory/COLLECTOR.md"
        evidence = checkout / "memory/evidence"
        if not safe_path(marker, checkout_root) or not safe_path(evidence, checkout_root):
            raise ValueError("Refusing a symlink in the evidence checkout.")
        previous = read_coverage(marker) if marker.exists() else None
        if previous is None and any(evidence.glob("????-??.md")):
            raise CoverageError("Existing monthly evidence has no scan timestamp.")
        if (trial_slot_start and base == branch and previous is not None
                and previous >= datetime.fromisoformat(trial_slot_start)):
            print("Another trial pass already published this slot.")
            return
        paths = []
        for file in files:
            source = Path(file)
            rel = source.relative_to(output).as_posix()
            if (not safe_path(source, output)
                    or not re.fullmatch(r"COLLECTOR[.]md|evidence/[0-9]{4}-(?:0[1-9]|1[0-2])[.]md", rel)):
                raise ValueError("Refusing an unexpected evidence file.")
            path = Path("memory") / rel
            target = checkout / path
            if not safe_path(target, checkout_root):
                raise ValueError("Refusing a symlink in the evidence checkout")
            target.parent.mkdir(parents=True, exist_ok=True)
            if public:
                target.write_text(public_summary(source, target))
            else:
                shutil.copyfile(source, target)
            paths.append(str(path))
        if "memory/COLLECTOR.md" not in paths or len(set(paths)) < 2:
            raise CoverageError("Publication needs both monthly evidence and collector coverage.")
        if public and any(str(p.relative_to(checkout)) not in paths for p in evidence.glob("*.md")):
            raise CoverageError("Incomplete public month set.")
        incoming = read_coverage(marker)
        if trial_coverage:
            # The rendered marker has whole seconds, the receipt can have microseconds.
            receipt = datetime.fromisoformat(trial_coverage)
            if incoming.replace(microsecond=0) != receipt.replace(microsecond=0):
                raise CoverageError("The exported scan timestamp differs from the trial receipt.")
        if previous is not None and incoming < previous:
            raise CoverageError("The branch already contains newer scan coverage.")
        subprocess.run(["git", "add", "--", *paths], cwd=checkout, check=True)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=checkout)
        if diff.returncode == 0 and base == branch:
            print("Published evidence is already current.")
            return
        if diff.returncode:
            if diff.returncode != 1:
                diff.check_returncode()
            if not trial_coverage and incoming == previous:
                raise CoverageError("Conflicting evidence for the same scan on main.")
            subprocess.run(["git", "commit", "-m", "chore(memory): export aggregate evidence"], cwd=checkout, check=True)
        if trial_coverage:
            push_url = subprocess.check_output(["git", "remote", "get-url", "--push", "origin"], cwd=checkout, text=True)
            if push_url.strip() != TRIAL_REMOTE or not recent_coverage(trial_coverage):
                raise ValueError("The trial destination or scan freshness has changed.")
            verify_origin(public=public)
        subprocess.run(["git", "push", "origin", "HEAD:refs/heads/" + branch], cwd=checkout, env=git_env, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/zagho-agent"))
    parser.add_argument("--config", type=Path, default=os.environ.get("HABIT_AGENT_CONFIG"))
    parser.add_argument("--trial", action="store_true", help="Use only the private trial publication marker.")
    parser.add_argument("--trial-slot-start", default="", help="Skip a trial slot already published by another pass.")
    args = parser.parse_args()
    if args.trial_slot_start and not args.trial:
        parser.error("--trial-slot-start requires --trial.")
    state_dir = args.state_dir.resolve()
    config = (args.config or state_dir / "habit-agent.json").resolve()
    if not config.is_file():
        parser.error("The private collector configuration is missing.")

    os.umask(0o077)
    output = state_dir / "memory"
    command = [
        sys.executable, "-m", "habit_agent", "--config", str(config),
        "memory", "export", "--all", "--collector-status", "--output-dir", str(output),
    ]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    if result.returncode:
        print("Evidence export failed.", file=sys.stderr)
        return result.returncode

    print(result.stdout.strip(), flush=True)
    remote = None if args.trial else os.environ.get("HABIT_AGENT_EVIDENCE_REMOTE")
    try:
        trial = trial_enabled(state_dir)
        if args.trial_slot_start and not trial:
            raise ValueError("Scheduled trial publication requires a marker.")
        if not remote and not trial:
            return 0
        receipt = json.loads(result.stdout)
        coverage = receipt["last_lprm_coverage_at"]
        if not coverage:
            print("Local evidence saved. Waiting for a scan of every configured tab before publishing.", file=sys.stderr)
            return 1
        if trial:
            publish(TRIAL_REMOTE, output, receipt["files"], state_dir,
                    trial_coverage=coverage, trial_slot_start=args.trial_slot_start)
        else:
            publish(remote, output, receipt["files"], state_dir)
    except CoverageError as error:
        print(f"Publication stopped. {error} Local evidence saved for retry.", file=sys.stderr)
        return 1
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Git publication failed. The local evidence export is available for retry.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
