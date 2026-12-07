# Cloud collector migration

The polling collector and six-hour exporter can run on one Linux host with a
persistent disk. A Codex Cloud task can test both against an isolated ledger.
Use the published Codex environment for the Sunday 23:00 Asia/Shanghai HLens
reflection and on-demand check-ins.

## Cloud trial

Use the current branch of this repository. Configure a Feishu app that can
read the LPRM workbook. Supply `FEISHU_APP_ID` and `FEISHU_APP_SECRET` through
the runtime's credential settings. Supply the private workbook routing as
`ZAGHO_LPRM_ROUTING`, a JSON object with `spreadsheet_token` and
`monthly_sheet_ids`. Include each monthly tab you want to monitor, keyed by
`YYYY-MM`. The trial uses the Feishu internal-app tenant token endpoint and
reads the spreadsheet through `open.feishu.cn`. Allow HTTPS to that host and
scope `FEISHU_APP_SECRET` to it. Give the app permission to read the target
workbook. Leave `FEISHU_ACCESS_TOKEN` unset so the worker renews its token from
the app credentials. The pilot sets `sheet.app_token_flow` to `tenant_internal`.
Existing configurations default to OAuth at `accounts.feishu.cn`.

```bash
pilot_dir=$(mktemp -d /tmp/zagho-pilot.XXXXXX)
python3 deploy/cloud/prepare-pilot.py "$pilot_dir"
python3 -u -m habit_agent --config "$pilot_dir/habit-agent.json" monitor
python3 deploy/cloud/export-memory.py --state-dir "$pilot_dir"
```

Run `monitor --loop` with the same configuration for a multi-poll trial.
To start both instance-local workers using a prepared trial directory, run
`python3 deploy/cloud/start-workers.py --state-dir "$pilot_dir"`. Reuse the
same directory each time so the monitor keeps its ledger. The launcher adopts
matching workers and starts any missing worker. The exporter runs at startup
and at 00:00, 06:00, 12:00, and 18:00 Asia/Shanghai. It writes its result to
the private `export.log` and aggregate Markdown in the trial directory.
These workers run for the lifetime of this Linux instance.
Check `$pilot_dir/memory/COLLECTOR.md` for the latest coverage across all
configured tabs and `$pilot_dir/memory/evidence/` for the aggregate export.
The trial works from a separate SQLite ledger. Its scheduler saves evidence
locally by default. To enable publication to the private repository's
`codex/cloud-lprm-evidence` branch, run
`install -m 600 /dev/null "$pilot_dir/publish-trial-evidence"` inside the
owner-only trial directory. Run
`python3 deploy/cloud/export-memory.py --trial --state-dir "$pilot_dir"`
to publish immediately. Each scheduled export checks
the marker and verifies the repository's identity, visibility and scan coverage
before publication. Coverage must include every configured tab within the last
45 minutes. Only monthly aggregate reports and `memory/COLLECTOR.md` are staged.
Removing the marker returns the scheduler to local exports. Keep the Mac jobs
running until live coverage and repeated exports have been verified. Remove
the temporary trial state before publishing a reusable Codex environment.

## Continuous polling and export

On a Linux host with systemd, Python 3.9 or newer, Git, and a persistent disk,
put the reviewed checkout in `/srv/zagho-agent`. Use the existing
`zagho-agent` service account or create one with
`/var/lib/zagho-agent` as its home. Give it a private state directory on the
persistent disk and permission to read the checkout.

- Store `habit-agent.json` in `/var/lib/zagho-agent` with its SQLite path
  inside that directory. Set `sheet.enabled` and `monitor.enabled` to
  `true`. Set `monitor.event_webhook_enabled` to `false` and
  `monitor.poll_interval_seconds` to `900`.
- Store read-capable Feishu app credentials in
  `/etc/zagho-agent/learning-monitor.env`, readable only by the service
  manager. Leave `HABIT_AGENT_MONITOR_FLAGS` empty during the trial.
- Keep the polling worker on its own trial ledger. Use one active monitor
  per ledger when promoting it to become the primary collector.

Install the monitor service, export service, and export timer from the
checkout.

```bash
sudo install -m 644 deploy/systemd/zagho-agent-learning-monitor.service /etc/systemd/system/
sudo install -m 644 deploy/systemd/zagho-agent-memory.{service,timer} /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now zagho-agent-learning-monitor.service zagho-agent-memory.timer
sudo systemctl start zagho-agent-memory.service
```

The exporter runs at 00:00, 06:00, 12:00, and 18:00 Asia/Shanghai and
starts once after boot. It writes monthly evidence and `COLLECTOR.md` on the
host before attempting any Git operation. The service retries transient
failures at five-minute intervals.

### Promote after the trial

After the trial passes, pause both collectors and the Mac export job. Make a
SQLite-safe backup of the Mac's private ledger and restore it to the cloud
host's private state directory. Verify a cloud scan and export using that
restored state before retiring the Mac jobs. Keep the Mac jobs available for
rollback during cutover.

Enable Git publication through
`HABIT_AGENT_EVIDENCE_REMOTE` in `/etc/zagho-agent/learning-export.env`.
Use the existing private repository's HTTPS or SSH remote and a scoped
credential available to the exporter service account. Configure that account's
Git author identity. The exporter prepares a fresh checkout for each publish,
stages the generated Markdown paths, and uses a fast-forward push to
`main`. Inspect `memory/COLLECTOR.md` in the private repository to see how
fresh the evidence is, including during periods with few edits.

To resume private Feishu change alerts from the cloud worker, configure the bot
on that host and set `HABIT_AGENT_MONITOR_FLAGS=--send` once it is the only
alert sender. Recreate or restart the monitor service after updating its
credentials.

## Weekly HLens check-in

Use [the existing reflection brief](../../memory/CLOUD_REFLECTION.md) for the
Sunday 23:00 Asia/Shanghai scheduled task. Select the published Codex Cloud
environment and read the current private GitHub evidence at the start of
each run. The brief also works for an on-demand check-in.

On the designated trial instance, add `--hlens-environment zagho-agent`
to the worker launcher to run the weekly dispatcher alongside the monitor and
exporter. It uses the signed-in `codex cloud` CLI, which needs HTTPS access
to `chatgpt.com`. A successful submission creates a new Codex Cloud task.
With trial Git publication enabled, the check-in reads the
`codex/cloud-lprm-evidence` branch. Otherwise it reads `main`.
Inspect `hlens-schedule.json` in the private trial directory for the next due
time, service access, and the most recent submission status. A preflight
failure retries after 15 minutes. If a submission is interrupted, check the
Cloud task list before retrying that occurrence.

This dispatcher can run while the instance is awake. After an interruption,
run the launcher with the same state directory to recover all three workers.
For a native Codex Scheduled task that can wake independently, set the
published environment and Sunday 23:00 Asia/Shanghai in Codex Scheduled.
Use one weekly scheduler after cutover.
