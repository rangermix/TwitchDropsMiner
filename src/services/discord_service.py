"""Discord notification service for drop claims."""

from __future__ import annotations

import logging
import re
from datetime import UTC
from typing import TYPE_CHECKING

import aiohttp

from src.version import __version__


if TYPE_CHECKING:
    from src.diagnostics import Diagnostics
    from src.models.campaign import DropsCampaign
    from src.models.drop import BaseDrop


logger = logging.getLogger("TwitchDrops")

# Twitch purple (#9146FF) as used in the browser interface.
EMBED_COLOR = 0x9146FF

# Discord markdown characters that need a backslash escape to render literally.
_MARKDOWN_CHARS = "\\*_~|`[]()"


def _escape_markdown(text: str) -> str:
    """Escape Discord markdown special characters in dynamic values.

    Embed field values are interpreted as markdown, so names coming from Twitch
    must be escaped to avoid e.g. bold/italic/strikethrough/spoiler formatting or
    inline code injection. ``@everyone`` and ``@here`` are neutralized because
    webhooks are not allowed to ping by default, and echoes of mention attempts
    should never become real pings.
    """
    escaped = ""
    for char in text:
        if char in _MARKDOWN_CHARS:
            escaped += f"\\{char}"
        else:
            escaped += char
    return (
        escaped.replace("@everyone", "@\u200beveryone")
        .replace("@here", "@\u200bhere")
        .replace("<@", "<@\u200b")
    )


def _truncate(text: str, limit: int = 1024) -> str:
    """Truncate a value to Discord's per-field limit (1024 chars)."""
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1].rstrip()}…"


class DiscordNotifier:
    """Service for sending drop claim notifications via a Discord webhook."""

    def __init__(self, webhook_url: str | None = None, *, diagnostics: Diagnostics | None = None):
        """
        Initialize Discord notifier.

        Args:
            webhook_url: Discord webhook URL (e.g.,
                https://discord.com/api/webhooks/ID/TOKEN)
        """
        self.webhook_url = webhook_url if self.is_valid_webhook(webhook_url) else None
        self.enabled = bool(self.webhook_url)
        self.diagnostics = diagnostics

    @staticmethod
    def is_valid_webhook(value: object) -> bool:
        """Allow only Discord's HTTPS endpoint and an optional existing thread."""
        if not isinstance(value, str):
            return False
        match = re.fullmatch(
            r"https://discord\.com/api/webhooks/[0-9]{1,30}/[A-Za-z0-9_-]{1,200}"
            r"(?:\?thread_id=(?P<thread>[1-9][0-9]{0,19}))?", value,
        )
        if match is None:
            return False
        # Discord snowflakes are unsigned 64-bit IDs.
        thread = match["thread"]
        return thread is None or int(thread) < 2**64

    @staticmethod
    def reward_image(drop: BaseDrop) -> str | None:
        """Select public Twitch artwork; never forward credentials or signed URLs."""
        # Importing models at module load would re-enter this notifier through BaseDrop.
        from src.models.benefit import Benefit

        for benefit in drop.benefits:
            if image := Benefit.public_image_url(getattr(benefit, "image_url", None)):
                return image
        return None

    async def notify_drop_claimed(self, drop: BaseDrop) -> bool:
        """
        Send an embed notification when a drop is claimed.

        Args:
            drop: The drop that was claimed

        Returns:
            True if notification was sent successfully, False otherwise
        """
        if not self.enabled:
            return False

        try:
            campaign = drop.campaign
            benefits_text = ", ".join(b.name for b in drop.benefits if b.name) or "Unknown"

            fields = [
                {"name": "Campaign", "value": campaign.name, "inline": True},
                {"name": "Game", "value": campaign.game.name, "inline": True},
                {"name": "Drop", "value": drop.name or "Unknown", "inline": True},
                {"name": "Reward", "value": benefits_text, "inline": False},
            ]

            embed = {
                "title": "🎁 Drop Claimed!",
                "color": EMBED_COLOR,
                "fields": fields,
                "footer": {"text": "TwitchDropsMiner Bot"},
            }
            image_url = self.reward_image(drop)
            if image_url is not None:
                embed["image"] = {"url": image_url}

            return await self._send_embed(embed)
        except Exception:
            logger.warning("Failed to send Discord notification")
            return False

    async def notify_campaign_ending(self, campaign: DropsCampaign, *, drops_left: int) -> bool:
        """Send an embed notification that a wanted campaign with unclaimed drops ends soon."""
        if not self.enabled:
            return False
        ends_at = campaign.ends_at.astimezone(UTC)
        embed = {
            "title": "⏰ Campaign ending soon!",
            "color": EMBED_COLOR,
            "fields": [
                # _send_embed escapes and truncates every field.
                {"name": "Campaign", "value": campaign.name, "inline": True},
                {"name": "Game", "value": campaign.game.name, "inline": True},
                {"name": "Ends", "value": f"{ends_at:%Y-%m-%d %H:%M} UTC", "inline": True},
                {"name": "Drops left", "value": str(drops_left), "inline": True},
            ],
            "footer": {"text": "TwitchDropsMiner Bot"},
        }
        return await self._send_embed(embed)

    async def notify_health(self, message: str, *, resolved: bool) -> bool:
        """Send a fixed miner health message (a problem, or its recovery)."""
        if not self.enabled:
            return False
        embed = {
            "title": "✅ TwitchDropsMiner recovered" if resolved else "⚠️ TwitchDropsMiner problem",
            "description": message,  # _send_embed escapes it
            "color": 0x2ECC71 if resolved else 0xE67E22,
            "footer": {"text": "TwitchDropsMiner Bot"},
        }
        return await self._send_embed(embed)

    async def notify_new_release(self, version: str, url: str) -> bool:
        """Send an embed notification when a newer application version is published."""
        if not self.enabled:
            return False

        embed = {
            "title": "🚀 New TwitchDropsMiner version!",
            "url": url,
            "color": EMBED_COLOR,
            "fields": [
                {"name": "Version", "value": version, "inline": True},
                {"name": "Installed", "value": __version__, "inline": True},
            ],
            "footer": {"text": "TwitchDropsMiner Bot"},
        }
        return await self._send_embed(embed)

    async def test_connection(self) -> bool:
        """
        Test Discord webhook connection.

        Returns:
            True if the webhook is reachable and accepts messages, False otherwise
        """
        if not self.enabled:
            return False

        try:
            embed = {
                "title": "✅ Discord connection test successful!",
                "color": EMBED_COLOR,
                "description": "You will receive notifications here when drops are claimed.",
                "footer": {"text": "TwitchDropsMiner Bot"},
            }
            return await self._send_embed(embed)
        except Exception:
            logger.warning("Discord connection test failed")
            return False

    async def _send_embed(self, embed: dict) -> bool:
        """Send an embed payload to the Discord webhook URL.

        Args:
            embed: Discord embed object

        Returns:
            True if the webhook accepted the message
        """
        if not self.webhook_url:
            return False

        embed = _escape_embed(embed)
        payload = {"embeds": [embed], "allowed_mentions": {"parse": []}}
        try:
            async with aiohttp.ClientSession() as session, session.post(
                self.webhook_url,
                json=payload,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if self.diagnostics is not None:
                    self.diagnostics.record("discord", status=response.status)
                if response.status in (200, 204):
                    logger.debug("Discord notification sent successfully")
                    return True
                logger.warning("Discord notification rejected")
                return False
        except TimeoutError:
            if self.diagnostics is not None:
                self.diagnostics.record("discord", outcome="timeout")
            logger.warning("Discord notification timeout")
            return False
        except Exception:
            if self.diagnostics is not None:
                self.diagnostics.record("discord", outcome="connection")
            logger.warning("Discord notification connection failed")
            return False


def _escape_embed(embed: dict) -> dict:
    """Return a copy of an embed with dynamic string values escaped/truncated.

    Only the free-text fields (title, description, field names/values, footer
    text) are touched; structural values such as ``color`` pass through.
    """
    escaped = dict(embed)
    escaped["title"] = _escape_markdown(str(embed["title"]))
    if "description" in embed:
        escaped["description"] = _escape_markdown(str(embed["description"]))
    if "footer" in embed and "text" in embed["footer"]:
        escaped["footer"] = {
            **embed["footer"],
            "text": _escape_markdown(str(embed["footer"]["text"])),
        }
    if "fields" in embed:
        escaped["fields"] = [
            {
                **field,
                "name": _truncate(_escape_markdown(str(field.get("name", "")))),
                "value": _truncate(_escape_markdown(str(field.get("value", "")))),
            }
            for field in embed["fields"]
        ]
    return escaped
