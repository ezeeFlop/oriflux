"""Alert delivery: Slack webhook + email via Resend (ClipHaven pattern).

Each channel gets 3 attempts with backoff; a channel that still fails is
logged (and never takes the evaluator down). Webhook URLs are re-validated
against SSRF at send time (defense in depth — they were validated at rule
creation too); `allow_private_webhooks` exists for dev/test sinks only.
"""

import logging
import time
from collections.abc import Callable

import requests

from oriflux.config import Settings
from oriflux.db.models import AlertCondition, AlertRule
from oriflux.security.ssrf import post_public_json

logger = logging.getLogger(__name__)

_RESEND_URL = "https://api.resend.com/emails"


def _message(rule: AlertRule, kind: str, value: float, extra: str = "") -> str:
    symbol = ">" if rule.condition == AlertCondition.gt else "<"
    state = "ALERT" if kind == "firing" else "TEST" if kind == "test" else "RESOLVED"
    base = (
        f"[oriflux] {state} — {rule.name}: {rule.metric} = {value} "
        f"(threshold {symbol} {rule.threshold}, {rule.window_minutes} min window)"
    )
    return f"{base}\n{extra}" if extra else base


class AlertNotifier:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _with_retry(self, send: Callable[[], None], channel: str, rule: AlertRule) -> bool:
        for attempt in range(3):
            try:
                send()
                return True
            except Exception:  # noqa: BLE001
                if attempt == 2:
                    logger.error("%s delivery failed after 3 attempts (rule %s)", channel, rule.id)
                else:
                    time.sleep(2**attempt)
        return False

    def notify(
        self, rule: AlertRule, *, kind: str, value: float, extra: str = ""
    ) -> dict[str, str]:
        text = _message(rule, kind, value, extra)
        results: dict[str, str] = {}
        if rule.slack_webhook_url:
            url = rule.slack_webhook_url

            def send() -> None:
                if self._settings.allow_private_webhooks:
                    requests.post(
                        url, json={"text": text}, timeout=5, allow_redirects=False
                    ).raise_for_status()
                else:
                    post_public_json(url, {"text": text})

            results["webhook"] = "sent" if self._with_retry(send, "slack", rule) else "failed"
        if rule.email:
            results["email"] = (
                "disabled"
                if not self._settings.resend_api_key
                else "sent"
                if self._with_retry(lambda: self._send_email(rule, text), "email", rule)
                else "failed"
            )
        return results

    def _send_email(self, rule: AlertRule, text: str) -> None:
        response = requests.post(
            _RESEND_URL,
            headers={"Authorization": f"Bearer {self._settings.resend_api_key}"},
            json={
                "from": self._settings.alert_email_from,
                "to": [rule.email],
                "subject": text.split("—")[0].strip(),
                "text": text,
            },
            timeout=10,
        )
        response.raise_for_status()
