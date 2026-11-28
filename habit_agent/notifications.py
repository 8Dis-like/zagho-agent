"""Outbound messaging adapters."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from urllib.request import Request, urlopen


class FeishuWebhookNotifier:
    """Posts concise plain-text updates to a Feishu custom-bot webhook."""

    def __init__(
        self, webhook_url: str, webhook_secret: str = "", timeout_seconds: float = 10
    ) -> None:
        if not webhook_url.startswith("https://"):
            raise ValueError("A Feishu webhook URL must use HTTPS")
        self.webhook_url = webhook_url
        self.webhook_secret = webhook_secret
        self.timeout_seconds = timeout_seconds

    def send(self, text: str) -> None:
        payload_dict = {"msg_type": "text", "content": {"text": text}}
        if self.webhook_secret:
            timestamp = str(int(time.time()))
            signing_key = (timestamp + "\n" + self.webhook_secret).encode("utf-8")
            payload_dict["timestamp"] = timestamp
            payload_dict["sign"] = base64.b64encode(
                hmac.new(signing_key, b"", hashlib.sha256).digest()
            ).decode("ascii")
        payload = json.dumps(payload_dict, ensure_ascii=False).encode("utf-8")
        request = Request(
            self.webhook_url,
            data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urlopen(request, timeout=self.timeout_seconds) as response:
            if response.status < 200 or response.status >= 300:
                raise RuntimeError("Feishu webhook returned HTTP %s" % response.status)
            response_body = response.read().decode("utf-8")
        try:
            result = json.loads(response_body)
        except json.JSONDecodeError:
            return
        status_code = result.get("code", result.get("StatusCode", 0))
        if status_code not in (0, "0", None):
            raise RuntimeError("Feishu webhook rejected the message: %s" % result)
