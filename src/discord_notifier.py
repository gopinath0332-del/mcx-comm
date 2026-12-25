"""
src/discord_notifier.py
========================
Discord webhook embeds: information, warnings and errors.

All sends are non-blocking via an internal queue + background thread.
"""

from __future__ import annotations

import logging
import queue
import threading
import time as _time
from datetime import datetime
from typing import Any

try:
    import zoneinfo
    IST = zoneinfo.ZoneInfo("Asia/Kolkata")
except Exception:
    import pytz
    IST = pytz.timezone("Asia/Kolkata")

import requests

logger = logging.getLogger(__name__)

# Embed colour constants
_COLOR = {
    "error":  0x8B0000,   # dark red
    "info":   0x888888,   # grey
    "warn":   0xFFBB33,   # amber
}


class DiscordNotifier:
    """
    Formats and delivers Discord webhook embeds asynchronously.
    """

    def __init__(self, webhook_url: str, name: str, live: bool = False) -> None:
        self._name = f"{name} • {'🔴 LIVE' if live else '🟡 PAPER'}"
        self._url  = webhook_url.strip() if webhook_url else ""
        self._q: queue.Queue[dict | None] = queue.Queue(maxsize=500)
        self._session = requests.Session()
        self._worker_thread: threading.Thread | None = None

        if self._url:
            self._worker_thread = threading.Thread(
                target=self._worker, name="DiscordWorker", daemon=True
            )
            self._worker_thread.start()

    # ------------------------------------------------------------------
    # Public notification methods
    # ------------------------------------------------------------------

    def error(self, message: str) -> None:
        self._send_embed(
            title="❌ Crude Oil Mini Error",
            color=_COLOR["error"],
            fields=[("Details", message, False)],
        )

    def warning(self, message: str) -> None:
        self._send_embed(
            title="⚠️ Crude Oil Mini Warning",
            color=_COLOR["warn"],
            fields=[("Warning", message, False)],
        )

    def info(self, message: str) -> None:
        self._send_embed(
            title="ℹ️ Crude Oil Mini",
            color=_COLOR["info"],
            fields=[("Status", message, False)],
        )

    def report(self, title: str, fields: list[tuple[str, str]]) -> None:
        """Discord allows 25 fields of 1,024 characters and 6,000 in total."""
        self._send_embed(title=title, color=_COLOR["info"], fields=[(name, value, False) for name, value in fields])

    def stop(self, wait: float = 0) -> None:
        """Signal the background worker to exit; `wait` seconds for queued messages to go out."""
        if self._worker_thread and self._worker_thread.is_alive():
            self._q.put(None)  # sentinel
            if wait:
                self._worker_thread.join(wait)

    # ------------------------------------------------------------------
    # Internal send helpers
    # ------------------------------------------------------------------

    def _send_embed(
        self,
        title: str,
        color: int,
        fields: list[tuple[str, str, bool]],
    ) -> None:
        """Queue an embed payload for async delivery."""
        if not self._url:
            logger.debug("Discord URL not set; skipping embed: %s", title)
            return

        embed_fields = [
            {"name": name, "value": value, "inline": inline}
            for name, value, inline in fields
        ]
        payload = {
            "embeds": [{
                "title": title,
                "color": color,
                "fields": embed_fields,
                "footer": {
                    "text": f"{self._name} • {datetime.now(tz=IST).strftime('%Y-%m-%d %H:%M IST')}"
                },
            }]
        }
        try:
            self._q.put_nowait(payload)
        except queue.Full:
            logger.warning("Discord queue full; dropping message: %s", title)

    def _worker(self) -> None:
        """Background thread: drain queue and POST to Discord webhook."""
        while True:
            payload = self._q.get()
            if payload is None:
                break  # sentinel — clean shutdown
            try:
                resp = self._session.post(
                    self._url,
                    json=payload,
                    timeout=10,
                )
                if resp.status_code == 429:
                    retry_after = float(resp.json().get("retry_after", 1.0))
                    logger.warning("Discord rate-limited; sleeping %.1fs", retry_after)
                    _time.sleep(retry_after)
                elif resp.status_code not in (200, 204):
                    logger.error("Discord webhook error: %d %s", resp.status_code, resp.text[:200])
            except Exception as exc:
                logger.error("Discord send failed: %s", exc)
            finally:
                _time.sleep(0.5)  # polite rate-limit guard
