from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING
from urllib.parse import urlsplit


if TYPE_CHECKING:
    from src.config.constants import JsonType, URLType


class BenefitType(Enum):
    """Type of drop benefit (reward)."""

    UNKNOWN = "UNKNOWN"
    BADGE = "BADGE"
    EMOTE = "EMOTE"
    DIRECT_ENTITLEMENT = "DIRECT_ENTITLEMENT"

    def is_badge_or_emote(self) -> bool:
        return self in (BenefitType.BADGE, BenefitType.EMOTE)


class Benefit:
    """Represents a reward/benefit from a completed drop."""

    __slots__ = ("id", "name", "type", "image_url")

    def __init__(self, data: JsonType):
        benefit_data: JsonType = data["benefit"]
        self.id: str = benefit_data["id"]
        name = benefit_data.get("name")
        self.name: str = name if isinstance(name, str) else ""
        self.type: BenefitType = (
            BenefitType(benefit_data["distributionType"])
            if benefit_data["distributionType"] in BenefitType.__members__
            else BenefitType.UNKNOWN
        )
        self.image_url: URLType = benefit_data["imageAssetURL"]

    @staticmethod
    def public_image_url(value: object) -> str | None:
        """Accept only public Twitch artwork, not relative, credentialed or signed URLs."""
        if not isinstance(value, str) or len(value) > 2048 or any(
            ord(char) < 33 or 127 <= ord(char) <= 159 for char in value
        ):
            return None
        try:
            url = urlsplit(value)
            if (url.scheme == "https" and url.netloc.lower() in (
                "static-cdn.jtvnw.net", "static-cdn.jtvnw.net:443",
            ) and not url.query and not url.fragment and url.path.startswith("/")):
                return value
        except ValueError:
            pass
        return None

    def is_wanted(self, allowed_benefits: dict[str, bool]) -> bool:
        return allowed_benefits.get(self.type.name, False)
