"""Export aggregate evidence locally and optionally publish it to private GitHub."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]


def publish(remote: str, output: Path, files: list[str], state_dir: Path) -> None:
    git_env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    with tempfile.TemporaryDirectory(prefix="memory-publish-", dir=state_dir) as tmp:
        checkout = Path(tmp)
        subprocess.run(
            ["git", "clone", "--quiet", "--depth=1", "--no-tags", "--branch", "main", "--", remote, tmp],
            env=git_env,
            check=True,
        )
        paths = []
        for file in files:
            source = Path(file)
            path = Path("memory") / source.relative_to(output)
            target = checkout / path
            if target.resolve() != target:
                raise ValueError("Refusing a symlink in the evidence checkout")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            paths.append(str(path))
        subprocess.run(["git", "add", "--", *paths], cwd=checkout, check=True)
        diff = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=checkout)
        if diff.returncode == 0:
            print("Published evidence is already current.")
            return
        if diff.returncode != 1:
            diff.check_returncode()
        subprocess.run(["git", "commit", "-m", "chore(memory): export aggregate evidence"], cwd=checkout, check=True)
        subprocess.run(["git", "push", "origin", "HEAD:refs/heads/main"], cwd=checkout, env=git_env, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/zagho-agent"))
    parser.add_argument("--config", type=Path, default=os.environ.get("HABIT_AGENT_CONFIG"))
    args = parser.parse_args()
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
    remote = os.environ.get("HABIT_AGENT_EVIDENCE_REMOTE")
    if not remote:
        return 0

    receipt = json.loads(result.stdout)
    if receipt["last_lprm_coverage_at"] is None:
        print("Local evidence saved. Waiting for a scan of every configured tab before publishing.", file=sys.stderr)
        return 1
    try:
        publish(remote, output, receipt["files"], state_dir)
    except (OSError, ValueError, subprocess.CalledProcessError):
        print("Git publication failed. The local evidence export is available for retry.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
