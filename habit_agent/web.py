"""Small authenticated HTTP inbox for Shortcuts and future chat adapters."""

from __future__ import annotations

import hmac
import json
import os
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from .domain import Activity
from .service import HabitAgent


class HabitInboxServer(ThreadingHTTPServer):
    def __init__(
        self,
        server_address,
        handler_class,
        agent: HabitAgent,
        shared_secret: str,
        *,
        lprm_event_processor: Optional["LprmEventQueue"] = None,
        event_verification_token: str = "",
    ) -> None:
        self.agent = agent
        self.shared_secret = shared_secret
        self.lprm_event_processor = lprm_event_processor
        self.event_verification_token = event_verification_token
        super().__init__(server_address, handler_class)


class HabitInboxHandler(BaseHTTPRequestHandler):
    server: HabitInboxServer
    server_version = "HabitAgent/0.1"

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._respond(HTTPStatus.OK, {"ok": True})
            return
        self._respond(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/v1/feishu/events":
            self._handle_feishu_event()
            return
        if self.path != "/v1/log":
            self._respond(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        if not self.server.shared_secret:
            self._respond(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "inbox secret is not configured"})
            return
        supplied = self.headers.get("X-Habit-Agent-Token", "")
        if not hmac.compare_digest(supplied, self.server.shared_secret):
            self._respond(HTTPStatus.UNAUTHORIZED, {"error": "invalid inbox token"})
            return
        try:
            payload = self._read_json()
            activity = self._ingest(payload)
        except ValueError as error:
            self._respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        except Exception as error:  # Keep response safe while preserving diagnostics locally.
            self.log_error("ingest failed: %s", error)
            self._respond(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "could not save activity"})
            return
        self._respond(
            HTTPStatus.CREATED,
            {
                "event_id": activity.event_id,
                "title": activity.title,
                "duration_minutes": activity.duration_minutes,
                "category": activity.category,
            },
        )

    def _handle_feishu_event(self) -> None:
        processor = self.server.lprm_event_processor
        if processor is None:
            self._respond(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        try:
            payload = self._read_json()
        except ValueError as error:
            self._respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        status, body = process_feishu_event(
            payload,
            processor=processor,
            verification_token=self.server.event_verification_token,
        )
        self._respond(status, body)

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("invalid Content-Length") from error
        if length <= 0 or length > 64_000:
            raise ValueError("body must be between 1 and 64000 bytes")
        try:
            value = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("body must be valid UTF-8 JSON") from error
        if not isinstance(value, dict):
            raise ValueError("body must be a JSON object")
        return value

    def _ingest(self, payload: Dict[str, Any]) -> Activity:
        return ingest_payload(self.server.agent, payload)

    def _respond(self, status: HTTPStatus, body: Dict[str, Any]) -> None:
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, format: str, *args) -> None:  # noqa: A003
        # Avoid including activity content in normal logs (it may be personal).
        return


def _optional_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def process_feishu_event(
    payload: Dict[str, Any],
    *,
    processor: Any,
    verification_token: str,
) -> tuple[HTTPStatus, Dict[str, Any]]:
    """Validate the Feishu webhook envelope and queue only this LPRM's edits."""

    header = payload.get("header", {})
    if not isinstance(header, dict):
        header = {}
    supplied_token = str(payload.get("token", header.get("token", "")))
    if verification_token and not hmac.compare_digest(supplied_token, verification_token):
        return HTTPStatus.UNAUTHORIZED, {"error": "invalid Feishu event token"}
    if payload.get("type") == "url_verification":
        challenge = payload.get("challenge")
        if not isinstance(challenge, str) or not challenge:
            return HTTPStatus.BAD_REQUEST, {"error": "missing challenge"}
        return HTTPStatus.OK, {"challenge": challenge}

    event = payload.get("event", {})
    if not isinstance(event, dict):
        return HTTPStatus.BAD_REQUEST, {"error": "invalid Feishu event"}
    event_type = str(header.get("event_type", payload.get("event_type", "")))
    event_id = str(header.get("event_id", event.get("event_id", "")))
    file_value = event.get("file", {})
    file = file_value if isinstance(file_value, dict) else {}
    file_token = str(event.get("file_token", file.get("file_token", "")))
    file_type = str(event.get("file_type", file.get("file_type", "")))
    if event_type != "drive.file.edit_v1" or file_type != "sheet":
        return HTTPStatus.OK, {}
    if file_token != processor.file_token:
        return HTTPStatus.OK, {}
    if not event_id:
        return HTTPStatus.BAD_REQUEST, {"error": "missing Feishu event ID"}
    processor.enqueue(event_id)
    return HTTPStatus.OK, {}


def _parse_timestamp(raw: Any, agent: HabitAgent) -> datetime:
    if raw is None:
        return datetime.now(agent.timezone)
    if not isinstance(raw, str):
        raise ValueError("occurred_at must be an ISO-8601 string")
    try:
        result = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError("occurred_at must be ISO-8601") from error
    return result.replace(tzinfo=agent.timezone) if result.tzinfo is None else result


def ingest_payload(agent: HabitAgent, payload: Dict[str, Any]) -> Activity:
    """Save a validated HTTP/chat payload; usable by other event adapters too."""

    message = payload.get("message")
    if isinstance(message, str) and message.strip():
        return agent.ingest_text(message, source=str(payload.get("source", "inbox")))

    values = {
        "occurred_at": _parse_timestamp(payload.get("occurred_at"), agent),
        "duration_minutes": int(payload["duration_minutes"]),
        "title": str(payload["title"]),
        "url": _optional_text(payload.get("url")),
        "category": str(payload.get("category", agent.settings.default_category)),
        "device": str(payload.get("device", agent.settings.default_device)),
        "notes": _optional_text(payload.get("notes")),
        "source": str(payload.get("source", "inbox")),
        "external_id": _optional_text(payload.get("external_id")),
    }
    event_id = _optional_text(payload.get("event_id"))
    if event_id:
        values["event_id"] = event_id
    activity = Activity(**values)
    inserted = agent.ingest(activity)
    if inserted:
        return activity
    return (
        agent.store.get(activity.event_id)
        or (agent.store.get_by_external_id(activity.external_id) if activity.external_id else None)
        or activity
    )


class LprmEventQueue:
    """Durably queue a Feishu edit wake-up without scanning in the web process.

    The continuous monitor worker is the single reconciler. Keeping the HTTP
    receiver to a small SQLite insert lets Feishu receive its fast 200 response
    while preventing concurrent stale snapshot scans.
    """

    def __init__(self, agent: HabitAgent, file_token: str) -> None:
        self.agent = agent
        self.file_token = file_token

    def enqueue(self, event_id: str) -> bool:
        return self.agent.store.record_lprm_event(
            event_id,
            self.file_token,
            datetime.now(self.agent.timezone),
        )


def run_inbox(agent: HabitAgent, host: str, port: int) -> None:
    secret = os.environ.get(agent.settings.inbox.shared_secret_env, "")
    if not secret:
        raise RuntimeError(
            "Set %s before exposing the inbox." % agent.settings.inbox.shared_secret_env
        )
    processor: Optional[LprmEventQueue] = None
    event_token = ""
    if agent.settings.monitor.enabled and agent.settings.monitor.event_webhook_enabled:
        if agent.settings.sheet.layout != "daily_grid":
            raise RuntimeError("Feishu LPRM events require sheet.layout=daily_grid.")
        event_token = os.environ.get(agent.settings.monitor.event_verification_token_env, "")
        if not event_token:
            raise RuntimeError(
                "Set %s before enabling Feishu LPRM events."
                % agent.settings.monitor.event_verification_token_env
            )
        processor = LprmEventQueue(agent, agent.settings.sheet.spreadsheet_token)
    server = HabitInboxServer(
        (host, port),
        HabitInboxHandler,
        agent,
        secret,
        lprm_event_processor=processor,
        event_verification_token=event_token,
    )
    print("Habit inbox listening on http://%s:%s" % (host, port))
    try:
        server.serve_forever()
    finally:
        server.server_close()
