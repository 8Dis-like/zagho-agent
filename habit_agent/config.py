"""Configuration and validation.

Secrets are intentionally read from environment variables, never this file.
That makes the checked-in example safe to publish.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Mapping, Union


@dataclass(frozen=True)
class CategoryDefinition:
    name: str
    display_name: str
    color: str
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class SheetConfig:
    enabled: bool
    provider: str
    api_base_url: str
    access_token_env: str
    app_id_env: str
    app_secret_env: str
    spreadsheet_token: str
    sheet_id: str
    header_row: int
    first_data_row: int
    columns: Mapping[str, str]
    # ``event_log`` preserves the original one-activity-per-row adapter.
    # ``daily_grid`` matches the LPRM-style journal: one calendar day per row
    # and material entries across that row.
    layout: str = "event_log"
    monthly_sheet_ids: Mapping[str, str] = field(default_factory=dict)
    date_column: str = "A"
    count_column: str = "B"
    material_start_column: str = "C"
    material_end_column: str = "T"
    last_data_row: int = 31
    include_duration: bool = False

    def __post_init__(self) -> None:
        if self.enabled and (not self.spreadsheet_token or not self.sheet_id):
            raise ValueError("An enabled sheet needs spreadsheet_token and sheet_id")
        if self.layout not in {"event_log", "daily_grid"}:
            raise ValueError("sheet.layout must be event_log or daily_grid")
        if self.layout == "event_log" and self.first_data_row <= self.header_row:
            raise ValueError("first_data_row must be after header_row")
        if self.layout == "daily_grid" and self.first_data_row < 1:
            raise ValueError("daily_grid.first_data_row must be at least 1")
        if self.layout == "daily_grid" and self.last_data_row < self.first_data_row:
            raise ValueError("daily_grid.last_data_row must not be before first_data_row")


@dataclass(frozen=True)
class NotificationConfig:
    enabled: bool
    feishu_webhook_url_env: str
    feishu_webhook_secret_env: str


@dataclass(frozen=True)
class InboxConfig:
    shared_secret_env: str


@dataclass(frozen=True)
class MonitorConfig:
    """Settings for observing direct edits to the configured LPRM sheet."""

    enabled: bool
    poll_interval_seconds: int
    event_debounce_seconds: int
    event_webhook_enabled: bool
    event_verification_token_env: str

    def __post_init__(self) -> None:
        if self.poll_interval_seconds < 60:
            raise ValueError("monitor.poll_interval_seconds must be at least 60")
        if self.event_debounce_seconds < 1:
            raise ValueError("monitor.event_debounce_seconds must be at least 1")


@dataclass(frozen=True)
class AgentSettings:
    database_path: Path
    timezone: str
    default_device: str
    default_category: str
    categories: Mapping[str, CategoryDefinition]
    sheet: SheetConfig
    notifications: NotificationConfig
    inbox: InboxConfig
    monitor: MonitorConfig
    config_path: Path
    extra: Mapping[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, config_path: Union[Path, str]) -> "AgentSettings":
        config_path = Path(config_path).expanduser().resolve()
        with config_path.open(encoding="utf-8") as file:
            raw = json.load(file)

        defaults = raw.get("defaults", {})
        raw_categories = raw.get("categories", {})
        categories = {
            name: CategoryDefinition(
                name=name,
                display_name=str(value.get("display_name", name.replace("_", " ").title())),
                color=str(value.get("color", "#94A3B8")),
                keywords=tuple(str(word).lower() for word in value.get("keywords", [])),
            )
            for name, value in raw_categories.items()
        }
        if not categories:
            raise ValueError("At least one category must be configured")

        default_category = str(defaults.get("category", "reading"))
        if default_category not in categories:
            raise ValueError("defaults.category must be a configured category")

        raw_sheet = raw.get("sheet", {})
        layout = str(raw_sheet.get("layout", "event_log"))
        raw_grid = raw_sheet.get("daily_grid", {})
        sheet = SheetConfig(
            enabled=bool(raw_sheet.get("enabled", False)),
            provider=str(raw_sheet.get("provider", "feishu_sheets")),
            api_base_url=str(raw_sheet.get("api_base_url", "https://open.feishu.cn/open-apis")),
            access_token_env=str(raw_sheet.get("access_token_env", "FEISHU_ACCESS_TOKEN")),
            app_id_env=str(raw_sheet.get("app_id_env", "FEISHU_APP_ID")),
            app_secret_env=str(raw_sheet.get("app_secret_env", "FEISHU_APP_SECRET")),
            spreadsheet_token=str(raw_sheet.get("spreadsheet_token", "")),
            sheet_id=str(raw_sheet.get("sheet_id", "")),
            header_row=int(raw_sheet.get("header_row", 0 if layout == "daily_grid" else 1)),
            first_data_row=int(
                raw_grid.get("first_data_row", raw_sheet.get("first_data_row", 1 if layout == "daily_grid" else 2))
            ),
            columns={str(key): str(value) for key, value in raw_sheet.get("columns", {}).items()},
            layout=layout,
            monthly_sheet_ids={
                str(key): str(value)
                for key, value in raw_grid.get("monthly_sheet_ids", raw_sheet.get("monthly_sheet_ids", {})).items()
            },
            date_column=str(raw_grid.get("date_column", "A")),
            count_column=str(raw_grid.get("count_column", "B")),
            material_start_column=str(raw_grid.get("material_start_column", "C")),
            material_end_column=str(raw_grid.get("material_end_column", "T")),
            last_data_row=int(raw_grid.get("last_data_row", 31)),
            include_duration=bool(raw_grid.get("include_duration", False)),
        )
        required_fields = {
            "occurred_at",
            "title",
            "url",
            "duration_minutes",
            "category",
            "device",
            "notes",
            "event_id",
        }
        if sheet.enabled and sheet.layout == "event_log" and not required_fields.issubset(sheet.columns):
            missing = ", ".join(sorted(required_fields - set(sheet.columns)))
            raise ValueError("sheet.columns is missing: %s" % missing)

        raw_notifications = raw.get("notifications", {})
        raw_inbox = raw.get("inbox", {})
        raw_monitor = raw.get("monitor", {})
        database_path = Path(str(raw.get("database_path", ".data/habit-agent.sqlite3")))
        if not database_path.is_absolute():
            database_path = (config_path.parent / database_path).resolve()

        known_keys = {
            "database_path",
            "timezone",
            "defaults",
            "categories",
            "sheet",
            "notifications",
            "inbox",
            "monitor",
        }
        return cls(
            database_path=database_path,
            timezone=str(raw.get("timezone", "UTC")),
            default_device=str(defaults.get("device", "MacBook")),
            default_category=default_category,
            categories=categories,
            sheet=sheet,
            notifications=NotificationConfig(
                enabled=bool(raw_notifications.get("enabled", False)),
                feishu_webhook_url_env=str(
                    raw_notifications.get("feishu_webhook_url_env", "FEISHU_BOT_WEBHOOK_URL")
                ),
                feishu_webhook_secret_env=str(
                    raw_notifications.get("feishu_webhook_secret_env", "FEISHU_BOT_WEBHOOK_SECRET")
                ),
            ),
            inbox=InboxConfig(
                shared_secret_env=str(raw_inbox.get("shared_secret_env", "HABIT_AGENT_INBOX_SECRET"))
            ),
            monitor=MonitorConfig(
                enabled=bool(raw_monitor.get("enabled", False)),
                poll_interval_seconds=int(raw_monitor.get("poll_interval_seconds", 900)),
                event_debounce_seconds=int(raw_monitor.get("event_debounce_seconds", 20)),
                event_webhook_enabled=bool(raw_monitor.get("event_webhook_enabled", False)),
                event_verification_token_env=str(
                    raw_monitor.get("event_verification_token_env", "FEISHU_EVENT_VERIFICATION_TOKEN")
                ),
            ),
            config_path=config_path,
            extra={key: value for key, value in raw.items() if key not in known_keys},
        )


def example_configuration() -> Dict[str, Any]:
    """The same safe defaults used by `habit-agent init`."""

    return {
        "database_path": ".data/habit-agent.sqlite3",
        "timezone": "Asia/Shanghai",
        "defaults": {"device": "MacBook", "category": "reading"},
        "categories": {
            "reading": {
                "display_name": "Reading",
                "color": "#4F8EF7",
                "keywords": ["article", "essay", "book", "paper", "read"],
            },
            "watching": {
                "display_name": "Watching",
                "color": "#A855F7",
                "keywords": ["youtube", "video", "movie", "watch"],
            },
            "listening": {
                "display_name": "Listening",
                "color": "#F59E0B",
                "keywords": ["podcast", "audio", "listen"],
            },
        },
        "sheet": {
            "enabled": False,
            "provider": "feishu_sheets",
            "layout": "daily_grid",
            "api_base_url": "https://open.feishu.cn/open-apis",
            "access_token_env": "FEISHU_ACCESS_TOKEN",
            "app_id_env": "FEISHU_APP_ID",
            "app_secret_env": "FEISHU_APP_SECRET",
            "spreadsheet_token": "YOUR_FEISHU_SPREADSHEET_TOKEN",
            "sheet_id": "YOUR_DEFAULT_SHEET_ID",
            "daily_grid": {
                "monthly_sheet_ids": {
                    "2026-11": "YOUR_NOVEMBER_SHEET_ID"
                },
                "date_column": "A",
                "count_column": "B",
                "material_start_column": "C",
                "material_end_column": "T",
                "first_data_row": 1,
                "last_data_row": 31,
                "include_duration": False,
            },
        },
        "notifications": {
            "enabled": False,
            "feishu_webhook_url_env": "FEISHU_BOT_WEBHOOK_URL",
            "feishu_webhook_secret_env": "FEISHU_BOT_WEBHOOK_SECRET",
        },
        "inbox": {"shared_secret_env": "HABIT_AGENT_INBOX_SECRET"},
        "monitor": {
            "enabled": False,
            "poll_interval_seconds": 900,
            "event_debounce_seconds": 20,
            "event_webhook_enabled": False,
            "event_verification_token_env": "FEISHU_EVENT_VERIFICATION_TOKEN",
        },
    }
