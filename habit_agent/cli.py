"""Command-line entry point for local use and schedulers."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from .adapters import project_activity
from .config import AgentSettings, example_configuration
from .domain import Activity
from .feishu import DryRunSheetWriter, FeishuDailyGridWriter, FeishuSheetsWriter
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
        agent = HabitAgent(settings)
        if args.command == "log":
            return _log(agent, args)
        if args.command == "digest":
            return _digest(agent, args)
        if args.command == "sync":
            return _sync(agent, args)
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
