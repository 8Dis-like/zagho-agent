"""Command-line entry point for local use and schedulers."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from . import color_guide
from .adapters import project_activity
from .config import AgentSettings, example_configuration
from .domain import Activity
from .feishu import DryRunSheetWriter, FeishuDailyGridWriter, FeishuLprmReader, FeishuSheetsWriter
from .maintenance import clear_monitor_output_log
from .memory import (
    current_month,
    export_monthly_evidence,
    known_months,
    render_collector_status,
    save_markdown_if_changed,
    validate_month,
)
from .notifications import FeishuWebhookNotifier
from .service import HabitAgent
from .web import run_inbox


def _config_path(value: Optional[str]) -> Path:
    return Path(value or os.environ.get("HABIT_AGENT_CONFIG", "config/habit-agent.json"))


def _parse_datetime(raw: Optional[str], agent: HabitAgent) -> datetime:
    if not raw:
        return datetime.now(agent.timezone)
    value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return value.replace(tzinfo=agent.timezone) if value.tzinfo is None else value


def _parse_date(raw: Optional[str]) -> Optional[date]:
    return date.fromisoformat(raw) if raw else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="habit-agent",
        description="A local-first journal for reading and watching habits.",
    )
    parser.add_argument("--config", help="Path to habit-agent JSON configuration")
    subcommands = parser.add_subparsers(dest="command", required=True)
    color_guide.add_parser(subcommands)

    init = subcommands.add_parser("init", help="Create a safe starter configuration")
    init.add_argument("--force", action="store_true", help="Replace an existing config")

    log = subcommands.add_parser("log", help="Log a quick message or structured activity")
    log.add_argument("message", nargs="?", help="Example: '25m an article https://… #reading on iPad'")
    log.add_argument("--minutes", type=int)
    log.add_argument("--title")
    log.add_argument("--url")
    log.add_argument("--category")
    log.add_argument("--device")
    log.add_argument("--notes")
    log.add_argument("--at", help="ISO-8601 timestamp; defaults to now")
    log.add_argument("--event-id", help="Optional source ID for safe retries")

    digest = subcommands.add_parser("digest", help="Render the daily time-spent summary")
    digest.add_argument("--date", help="Local ISO date, e.g. 2026-11-28")
    digest.add_argument("--send", action="store_true", help="Send through configured Feishu webhook")

    sync = subcommands.add_parser("sync", help="Sync pending activities to Feishu Sheets")
    sync.add_argument("--dry-run", action="store_true", help="Print rows without contacting Feishu")

    monitor = subcommands.add_parser("monitor", help="Reconcile direct LPRM Sheet edits as observations")
    monitor_actions = monitor.add_mutually_exclusive_group()
    monitor_actions.add_argument(
        "--subscribe-events",
        action="store_true",
        help="Subscribe the configured LPRM workbook to Feishu edit events",
    )
    monitor_actions.add_argument(
        "--subscription-status",
        action="store_true",
        help="Verify that the configured LPRM event subscription is readable",
    )
    monitor.add_argument(
        "--send",
        action="store_true",
        help="Send a privacy-preserving change count through the configured Feishu webhook",
    )
    monitor.add_argument(
        "--loop",
        action="store_true",
        help="Run the periodic reconciliation worker using monitor.poll_interval_seconds",
    )

    enrich = subcommands.add_parser(
        "enrich",
        help="Safely classify linked LPRM resource types in a separate local worker",
    )
    enrich_actions = enrich.add_subparsers(dest="enrich_command", required=True)
    enrich_run = enrich_actions.add_parser(
        "run",
        help="Process a bounded batch of pending local link classifications",
    )
    enrich_run.add_argument("--month", help="Optional local month in YYYY-MM")
    enrich_run.add_argument("--limit", type=int, help="Lower the configured batch limit")
    enrich_run.add_argument(
        "--dry-run",
        action="store_true",
        help="Show a bounded candidate count without opening a link or writing the ledger",
    )
    enrich_status = enrich_actions.add_parser(
        "status",
        help="Show local queue and privacy-safe rate-limit status",
    )
    enrich_status.add_argument("--month", help="Optional local month in YYYY-MM")
    enrich_summary = enrich_actions.add_parser(
        "summary",
        help="Show aggregate linked-resource types and their local palette",
    )
    enrich_summary.add_argument("--month", help="Optional local month in YYYY-MM")
    enrich_purge = enrich_actions.add_parser(
        "purge",
        help="Remove expired derived classifications without touching LPRM observations",
    )
    enrich_purge.add_argument("--all", action="store_true", help="Remove every derived classification")
    enrich_purge.add_argument(
        "--blocked",
        action="store_true",
        help="Re-queue only entries blocked by the previous host policy",
    )
    enrich_purge.add_argument(
        "--confirm",
        action="store_true",
        help="Required together with --all",
    )

    memory = subcommands.add_parser(
        "memory",
        help="Export privacy-preserving aggregate evidence for long-lived learning",
    )
    memory_actions = memory.add_subparsers(dest="memory_command", required=True)
    memory_export = memory_actions.add_parser(
        "export",
        help="Write one deterministic, aggregate-only monthly evidence file",
    )
    memory_export.add_argument(
        "--month",
        help="Local calendar month in YYYY-MM; defaults to the configured current month",
    )
    memory_export.add_argument(
        "--all",
        action="store_true",
        help="Export every month with retained aggregate evidence, plus the current month",
    )
    memory_export.add_argument(
        "--output-dir",
        default="memory",
        help="Working-directory-relative directory for evidence files (default: memory)",
    )
    memory_export.add_argument(
        "--check",
        action="store_true",
        help="Report whether the export would change without writing it",
    )
    memory_export.add_argument(
        "--collector-status",
        action="store_true",
        help="Also export the last successful LPRM scan coverage to COLLECTOR.md",
    )

    maintenance = subcommands.add_parser(
        "maintenance",
        help="Perform narrowly scoped local upkeep without touching the habit ledger",
    )
    maintenance_actions = maintenance.add_subparsers(dest="maintenance_command", required=True)
    clear_monitor_output = maintenance_actions.add_parser(
        "clear-monitor-output",
        help="Clear the completed monitor stdout window in place",
    )
    clear_monitor_output.add_argument(
        "--after-hlens-check-in",
        action="store_true",
        help="Required acknowledgement that the weekly HLens report has already been prepared",
    )

    serve = subcommands.add_parser("serve", help="Start the authenticated mobile/automation inbox")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", default=8787, type=int)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    config_path = _config_path(args.config)
    if args.command == "init":
        return _init_config(config_path, args.force)
    try:
        settings = AgentSettings.load(config_path)
        if args.command == "maintenance":
            return _maintenance(settings, args)
        agent = HabitAgent(settings)
        if args.command == "colors":
            try:
                return color_guide.run(agent, args)
            finally:
                agent.store.close()
        if args.command == "log":
            return _log(agent, args)
        if args.command == "digest":
            return _digest(agent, args)
        if args.command == "sync":
            return _sync(agent, args)
        if args.command == "monitor":
            return _monitor(agent, args)
        if args.command == "enrich":
            return _enrich(agent, args)
        if args.command == "memory":
            return _memory(agent, args)
        if args.command == "serve":
            run_inbox(agent, args.host, args.port)
            return 0
        raise AssertionError("unhandled command")
    except (OSError, ValueError, RuntimeError) as error:
        print("Error: %s" % error, file=sys.stderr)
        return 2


def _init_config(config_path: Path, force: bool) -> int:
    if config_path.exists() and not force:
        print("Refusing to overwrite %s (use --force)." % config_path, file=sys.stderr)
        return 2
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(example_configuration(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Created %s" % config_path)
    return 0


def _log(agent: HabitAgent, args: argparse.Namespace) -> int:
    occurred_at = _parse_datetime(args.at, agent)
    if args.message:
        activity = agent.ingest_text(args.message, occurred_at=occurred_at, source="cli")
    else:
        if args.minutes is None or not args.title:
            raise ValueError("Provide a quick message, or both --minutes and --title.")
        activity_values = {
            "occurred_at": occurred_at,
            "duration_minutes": args.minutes,
            "title": args.title,
            "url": args.url,
            "category": args.category or agent.settings.default_category,
            "device": args.device or agent.settings.default_device,
            "notes": args.notes,
            "source": "cli",
        }
        if args.event_id:
            activity_values["event_id"] = args.event_id
        activity = Activity(**activity_values)
        agent.ingest(activity)
    print(json.dumps({"event_id": activity.event_id, "title": activity.title, "minutes": activity.duration_minutes}, ensure_ascii=False))
    return 0


def _digest(agent: HabitAgent, args: argparse.Namespace) -> int:
    local_day = _parse_date(args.date)
    message = agent.render_digest(local_day)
    if args.send:
        webhook_url = os.environ.get(agent.settings.notifications.feishu_webhook_url_env, "")
        if not webhook_url:
            raise RuntimeError(
                "Set %s before sending a digest."
                % agent.settings.notifications.feishu_webhook_url_env
            )
        webhook_secret = os.environ.get(agent.settings.notifications.feishu_webhook_secret_env, "")
        agent.send_digest(FeishuWebhookNotifier(webhook_url, webhook_secret), local_day)
    print(message)
    return 0


def _sync(agent: HabitAgent, args: argparse.Namespace) -> int:
    if agent.settings.sheet.layout == "daily_grid":
        writer = FeishuDailyGridWriter(agent.settings.sheet, timezone=agent.timezone)
        if args.dry_run:
            previews = []
            for activity in agent.store.undelivered(writer.destination):
                category = agent.settings.categories[activity.category]
                previews.append(
                    writer.preview(
                        project_activity(
                            activity,
                            category_display_name=category.display_name,
                            category_color=category.color,
                        )
                    )
                )
            print(json.dumps(previews, ensure_ascii=False, indent=2))
            return 0
        if not agent.settings.sheet.enabled:
            raise RuntimeError("Enable sheet.enabled in the configuration before live syncing.")
        result = agent.sync_sheet(writer)
        print("Synced %s activit%s; %s pending." % (result.delivered, "y" if result.delivered == 1 else "ies", result.pending))
        return 0

    if args.dry_run:
        writer = DryRunSheetWriter()
        destination = (
            "feishu_sheets:%s:%s" % (agent.settings.sheet.spreadsheet_token, agent.settings.sheet.sheet_id)
        )
        for activity in agent.store.undelivered(destination):
            category = agent.settings.categories[activity.category]
            writer.append(
                project_activity(
                    activity,
                    category_display_name=category.display_name,
                    category_color=category.color,
                )
            )
        print(json.dumps([row.values for row in writer.rows], ensure_ascii=False, indent=2))
        return 0
    if not agent.settings.sheet.enabled:
        raise RuntimeError("Enable sheet.enabled in the configuration before live syncing.")
    result = agent.sync_sheet(FeishuSheetsWriter(agent.settings.sheet))
    print("Synced %s activit%s; %s pending." % (result.delivered, "y" if result.delivered == 1 else "ies", result.pending))
    return 0


def _memory(agent: HabitAgent, args: argparse.Namespace) -> int:
    if args.memory_command != "export":
        raise AssertionError("unhandled memory command")
    if args.month and args.all:
        raise ValueError("Use either --month or --all, not both.")
    coverage = None
    if args.collector_status:
        reader = FeishuLprmReader(agent.settings.sheet)
        coverage = agent.store.last_lprm_coverage_at(
            tuple(reader.source_for_sheet(sheet_id) for sheet_id in reader.sheet_ids())
        )
    current = current_month(agent.timezone)
    months = (
        known_months(agent.store, agent.timezone, include=current)
        if args.all
        else (validate_month(args.month) if args.month else current,)
    )
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = Path.cwd() / output_dir
    results = tuple(
        export_monthly_evidence(
            agent.store,
            timezone=agent.timezone,
            timezone_name=agent.settings.timezone,
            month=month,
            output_dir=output_dir,
            write=not args.check,
        )
        for month in months
    )
    receipt = {
        "changed": any(result.changed for result in results),
        "files": [str(result.path) for result in results],
        "months": [result.month for result in results],
        "activities": sum(result.activity_count for result in results),
        "lprm_observations": sum(result.lprm_observations for result in results),
        "privacy": "aggregate_only",
    }
    if args.collector_status:
        status_path = output_dir / "COLLECTOR.md"
        status = render_collector_status(
            coverage, agent.timezone, agent.settings.monitor.poll_interval_seconds
        )
        status_changed = save_markdown_if_changed(status_path, status, write=not args.check)
        receipt["files"].append(str(status_path))
        receipt["changed"] = receipt["changed"] or status_changed
        receipt["last_lprm_coverage_at"] = coverage.isoformat() if coverage is not None else None
    print(json.dumps(receipt, ensure_ascii=False))
    return 1 if args.check and receipt["changed"] else 0


def _enrich(agent: HabitAgent, args: argparse.Namespace) -> int:
    month = validate_month(args.month) if getattr(args, "month", None) else None
    now = datetime.now(agent.timezone)
    settings = agent.settings.enrichment
    if args.enrich_command == "run":
        result = agent.enrich_lprm_links(
            limit=args.limit,
            month=month,
            dry_run=args.dry_run,
        )
        print(
            json.dumps(
                {
                    "operation": "link_enrichment",
                    "privacy": "local_only_no_sheet_writes",
                    "candidates": result.candidates,
                    "attempted": result.attempted,
                    "classified": result.classified,
                    "unknown": result.unknown,
                    "blocked": result.blocked,
                    "failed": result.failed,
                    "deferred_by_daily_limit": result.deferred_by_daily_limit,
                    "dry_run": result.dry_run,
                },
                ensure_ascii=False,
            )
        )
        return 0
    if args.enrich_command == "status":
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        attempted_today = agent.store.lprm_link_enrichment_attempts_since(day_start)
        pending = agent.store.pending_lprm_link_enrichment_count(
            classifier_version=settings.classifier_version,
            now=now,
            month=month,
        )
        print(
            json.dumps(
                {
                    "enabled": settings.enabled,
                    "network_allowlist_hosts": len(settings.allowed_hosts),
                    "pending": pending,
                    "attempted_today": attempted_today,
                    "daily_limit": settings.max_items_per_day,
                    "privacy": "local_only_no_sheet_writes",
                },
                ensure_ascii=False,
            )
        )
        return 0
    if args.enrich_command == "summary":
        summary = agent.store.lprm_link_enrichment_summary(
            classifier_version=settings.classifier_version,
            now=now,
            month=month,
        )
        print(
            json.dumps(
                {
                    "month": month,
                    "privacy": "local_aggregate_only",
                    "meaning": "inferred linked resource type, not time spent or consumption",
                    "classifications": [
                        {
                            "status": item.status,
                            "resource_type": item.resource_type,
                            "color": item.color,
                            "confidence": item.confidence,
                            "method": item.method,
                            "observations": item.observation_count,
                        }
                        for item in summary
                    ],
                },
                ensure_ascii=False,
            )
        )
        return 0
    if args.enrich_command == "purge":
        if args.all and not args.confirm:
            raise ValueError("Use enrich purge --all --confirm to remove every derived classification.")
        if args.all and args.blocked:
            raise ValueError("Use either enrich purge --all or enrich purge --blocked, not both.")
        removed = agent.purge_lprm_link_enrichments(
            all_rows=args.all, blocked_only=args.blocked
        )
        print(
            json.dumps(
                {
                    "operation": "purge_link_enrichment",
                    "scope": (
                        "all_derived_labels"
                        if args.all
                        else "blocked_derived_labels"
                        if args.blocked
                        else "expired_or_inactive_derived_labels"
                    ),
                    "removed": removed,
                    "privacy": "did_not_touch_lprm_or_activities",
                },
                ensure_ascii=False,
            )
        )
        return 0
    raise AssertionError("unhandled enrichment command")


def _maintenance(settings: AgentSettings, args: argparse.Namespace) -> int:
    if args.maintenance_command != "clear-monitor-output":
        raise AssertionError("unhandled maintenance command")
    if not args.after_hlens_check_in:
        raise ValueError("Use --after-hlens-check-in only after the weekly HLens report is prepared.")

    result = clear_monitor_output_log(settings.config_path.parent / ".data")
    print(
        json.dumps(
            {
                "operation": "clear_monitor_output",
                "status": "cleared" if result.existed else "absent",
                "path": str(result.path),
                "previous_bytes": result.previous_bytes,
                "scope": "diagnostic_stdout_only",
            },
            ensure_ascii=False,
        )
    )
    return 0


def _monitor(agent: HabitAgent, args: argparse.Namespace) -> int:
    if not agent.settings.monitor.enabled:
        raise RuntimeError("Enable monitor.enabled in the configuration before monitoring LPRM.")
    if not agent.settings.sheet.enabled:
        raise RuntimeError("Enable sheet.enabled in the configuration before monitoring LPRM.")
    if agent.settings.sheet.layout != "daily_grid":
        raise RuntimeError("LPRM monitoring currently requires sheet.layout=daily_grid.")

    reader = FeishuLprmReader(agent.settings.sheet)
    if args.subscribe_events:
        if not agent.settings.monitor.event_webhook_enabled:
            raise RuntimeError(
                "Enable monitor.event_webhook_enabled only after configuring the public Feishu event endpoint."
            )
        reader.subscribe_to_edit_events()
        print("Subscribed the configured LPRM workbook to Feishu edit events.")
        return 0
    if args.subscription_status:
        subscription = reader.edit_event_subscription()
        if not bool(subscription.get("is_subscribe", False)):
            raise RuntimeError(
                "The configured LPRM workbook is not subscribed to Feishu edit events. "
                "Run monitor --subscribe-events after configuring the public event endpoint."
            )
        print("The configured LPRM event subscription is readable.")
        return 0
    return _run_monitor(agent, reader, args)


def _run_monitor(agent: HabitAgent, reader: FeishuLprmReader, args: argparse.Namespace) -> int:
    """Run one pass or a resilient event-woken polling worker."""

    next_scan_at = time.monotonic()
    scan_retry_seconds = 5
    next_notification_attempt_at = 0.0
    notification_retry_seconds = 5

    while True:
        now = datetime.now(agent.timezone)
        monotonic_now = time.monotonic()
        queued_events = agent.store.pending_lprm_events(reader.file_token)
        event_wait_seconds = None
        event_ids = ()
        if queued_events:
            latest_received_at = queued_events[-1][1]
            if latest_received_at.tzinfo is None:
                latest_received_at = latest_received_at.replace(tzinfo=agent.timezone)
            event_wait_seconds = max(
                0.0,
                (latest_received_at + timedelta(seconds=agent.settings.monitor.event_debounce_seconds) - now).total_seconds(),
            )
            if event_wait_seconds == 0:
                event_ids = tuple(event_id for event_id, _received_at in queued_events)

        should_scan = monotonic_now >= next_scan_at or bool(event_ids)
        if should_scan:
            try:
                result = agent.reconcile_lprm(reader, event_ids=event_ids)
            except Exception as error:
                if not args.loop:
                    raise
                print(
                    "LPRM monitor pass failed; retrying in %ss: %s" % (scan_retry_seconds, error),
                    file=sys.stderr,
                )
                next_scan_at = time.monotonic() + scan_retry_seconds
                scan_retry_seconds = min(scan_retry_seconds * 2, 300)
            else:
                print(agent.render_lprm_monitor_update(result))
                scan_retry_seconds = 5
                next_scan_at = time.monotonic() + agent.settings.monitor.poll_interval_seconds

        if args.send and time.monotonic() >= next_notification_attempt_at:
            sent = _flush_lprm_notifications(agent)
            if sent:
                notification_retry_seconds = 5
                next_notification_attempt_at = 0.0
            elif not args.loop:
                raise RuntimeError("LPRM alert delivery failed; the update remains queued for retry.")
            else:
                next_notification_attempt_at = time.monotonic() + notification_retry_seconds
                notification_retry_seconds = min(notification_retry_seconds * 2, 300)

        if not args.loop:
            return 0

        sleep_candidates = [15.0, max(1.0, next_scan_at - time.monotonic())]
        if event_wait_seconds is not None:
            sleep_candidates.append(max(1.0, event_wait_seconds))
        if args.send and agent.store.pending_lprm_notifications():
            sleep_candidates.append(max(1.0, next_notification_attempt_at - time.monotonic()))
        time.sleep(min(sleep_candidates))


def _flush_lprm_notifications(agent: HabitAgent) -> bool:
    """Deliver queued aggregate alerts; failures stay durable for the next pass."""

    notifications = agent.store.pending_lprm_notifications()
    if not notifications:
        return True
    webhook_url = os.environ.get(agent.settings.notifications.feishu_webhook_url_env, "")
    if not webhook_url:
        print(
            "LPRM changes are queued locally; no monitoring alert was sent because %s is unset."
            % agent.settings.notifications.feishu_webhook_url_env,
            file=sys.stderr,
        )
        return False
    webhook_secret = os.environ.get(agent.settings.notifications.feishu_webhook_secret_env, "")
    notifier = FeishuWebhookNotifier(webhook_url, webhook_secret)
    for notification in notifications:
        attempted_at = datetime.now(agent.timezone)
        try:
            notifier.send(agent.render_lprm_monitor_update(notification.result))
        except Exception as error:
            agent.store.record_lprm_notification_failure(
                notification.notification_id, attempted_at, str(error)
            )
            print(
                "LPRM alert is queued for retry; delivery failed: %s" % error,
                file=sys.stderr,
            )
            return False
        agent.store.mark_lprm_notification_delivered(notification.notification_id, attempted_at)
    return True
