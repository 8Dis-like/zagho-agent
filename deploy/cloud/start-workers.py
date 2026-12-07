"""Start the monitor and local export scheduler on the current Linux Cloud instance."""

import argparse
import fcntl
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
SCHEDULER = ROOT / "deploy/cloud/export_scheduler.py"
# Adopt a running scheduler from the original trial without starting a second one.
LEGACY_SCHEDULER = "/tmp/zagho-cloud-trial-tools/export_scheduler.py"


def command(role, state, environment=None):
    if role == "monitor":
        return ["-m", "habit_agent", "--config", str(state / "habit-agent.json"), "monitor", "--loop"]
    if role == "hlens":
        return [str(SCHEDULER.with_name("weekly-hlens.py")), "--state-dir", str(state),
                "--environment", environment]
    return [str(SCHEDULER), "--state-dir", str(state)]


def matches(pid, role, state, environment=None):
    proc = Path("/proc") / str(pid)
    try:
        if proc.stat().st_uid != os.geteuid():
            return False
        argv = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
        try:
            executable = (proc / "exe").readlink()
        except PermissionError:
            # A managed task can hide these symlinks from a later shell while
            # still exposing the same user's command line and absolute config.
            executable = Path(os.fsdecode(argv[0]))
            if not executable.is_absolute():
                return False
        if not re.fullmatch(r"python(?:3(?:\.\d+)?)?", executable.name):
            return False
        args = [os.fsdecode(arg) for arg in argv[1:]]
        if args[:1] == ["-u"]:
            args = args[1:]
        if role == "hlens":
            return args == command(role, state, environment)
        if role == "monitor":
            if args != command(role, state):
                return False
            try:
                return (proc / "cwd").readlink().resolve() == ROOT
            except PermissionError:
                return True
        return args in [
            command(role, state),
            [LEGACY_SCHEDULER, "--repo", str(ROOT), "--state-dir", str(state)],
        ]
    except (FileNotFoundError, PermissionError, ProcessLookupError):
        return False


def ensure_worker(role, state, environment=None):
    pid_file = state / (role + ".pid")
    try:
        pid = int(pid_file.read_text())
    except (FileNotFoundError, ValueError):
        pid = None
    # Recover a launched process if the prior launcher exited before recording
    # its PID, or a reboot reused a recorded PID for a different command.
    if pid is None or pid <= 0 or not matches(pid, role, state, environment):
        running = [
            int(proc.name) for proc in Path("/proc").iterdir()
            if proc.name.isdecimal() and matches(int(proc.name), role, state, environment)
        ]
        if len(running) > 1:
            raise RuntimeError("Multiple %s workers already use this trial state." % role)
        pid = running[0] if running else None

    if pid is None:
        env = os.environ.copy()
        env.pop("HABIT_AGENT_EVIDENCE_REMOTE", None)
        if role == "monitor":
            env.pop("FEISHU_ACCESS_TOKEN", None)
        if role == "hlens":
            env = {k: v for k, v in env.items()
                   if not k.startswith(("FEISHU_", "ZAGHO_", "HABIT_AGENT_"))}
        if role == "export":
            # Keep the managed GitHub credentials, proxy and trust settings
            # available to the optional private publisher.
            keep = {
                "PATH", "HOME", "LANG", "LC_ALL", "TZ", "XDG_CONFIG_HOME",
                "GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR", "SSL_CERT_FILE",
                "SSL_CERT_DIR", "GIT_SSL_CAINFO", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            }
            env = {key: value for key, value in env.items() if key.upper() in keep}
        with (state / (role + ".log")).open("ab") as log:
            worker = subprocess.Popen(
                [sys.executable, "-u", *command(role, state, environment)],
                cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=log, start_new_session=True,
            )
        try:
            worker.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            pid = worker.pid
        else:
            raise RuntimeError("%s worker exited at startup. Check its private log." % role)
        action = "started"
    else:
        action = "running"

    # The launcher holds an exclusive lock across lookup, launch and rename.
    tmp = pid_file.with_suffix(".pid.new")
    tmp.write_text("%d\n" % pid)
    tmp.replace(pid_file)
    print("%s %s (PID %d)" % (role, action, pid), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--hlens-environment", help="Include weekly check-ins for this Codex Cloud environment")
    args = parser.parse_args()
    state = args.state_dir.resolve()
    if not (state / "habit-agent.json").is_file():
        parser.error("The state directory needs a prepared habit-agent.json.")
    if not Path("/proc/self/cmdline").exists():
        parser.error("This launcher needs Linux procfs.")
    os.umask(0o077)
    with (state / "trial-start-workers.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for role in ("monitor", "export"):
            ensure_worker(role, state)
        if args.hlens_environment:
            ensure_worker("hlens", state, args.hlens_environment)


if __name__ == "__main__":
    main()
