from __future__ import annotations

import logging
import re
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from yarl import URL

from src.config import DEFAULT_LANG, SETTINGS_PATH
from src.config.reward_priority import CrossGameRewards, RewardPriority
from src.utils import DropIgnorePolicy, json_load, json_save, merge_json


logger = logging.getLogger("TwitchDrops")

CONNECTION_QUALITY_RANGE = (1, 6)
REFRESH_INTERVAL_MINUTES_RANGE = (1, 1440)


class InventoryFilters(TypedDict):
    game_name_search: list[str]
    show_active: bool
    show_benefit_badge: bool
    show_benefit_emote: bool
    show_benefit_item: bool
    show_benefit_other: bool
    show_expired: bool
    show_finished: bool
    link_status: Literal["all", "linked", "not_linked"]
    show_upcoming: bool


class AutoClaimSettings(TypedDict):
    enabled: bool
    games: dict[str, bool]
    campaigns: dict[str, bool]


DEFAULT_AUTO_CLAIM: AutoClaimSettings = {"enabled": True, "games": {}, "campaigns": {}}


class PredictionPolicy:
    """One explicit opt-in for one Twitch account, including both stake limits."""

    DEFAULT = {
        "enabled": False, "user_id": 0, "revision": 0,
        "strategy": "most_voted", "percent": 1, "maximum": 100,
    }
    STRATEGIES = {"most_voted": "total_users", "most_points": "total_points"}
    MINIMUM = 10

    @classmethod
    def validate(cls, value: Any) -> dict[str, Any]:
        if not (
            isinstance(value, dict) and value.keys() == cls.DEFAULT.keys()
            and type(value["enabled"]) is bool
            and type(value["user_id"]) is int and 0 <= value["user_id"] < 2**53
            and (not value["enabled"] or value["user_id"] > 0)
            and Settings.valid_revision(value["revision"])
            and isinstance(value["strategy"], str) and value["strategy"] in cls.STRATEGIES
            and type(value["percent"]) is int and 1 <= value["percent"] <= 100
            and type(value["maximum"]) is int and cls.MINIMUM <= value["maximum"] <= 250_000
        ):
            raise ValueError("invalid_predictions")
        return value.copy()


default_settings = {
    "allow_unlinked_campaigns": False,
    "auto_claim": DEFAULT_AUTO_CLAIM,
    "auto_claim_revision": 0,
    "connection_quality": 1,
    "dark_mode": False,
    "discord_webhook_url": "",
    "drop_name_blacklist": [],
    "excluded_games": [],
    "excluded_games_revision": 0,
    "games_to_watch": [],
    "idle_channels": [],
    "idle_channels_revision": 0,
    "join_chat": False,
    "join_chat_revision": 0,
    "join_raids": False,
    "join_raids_revision": 0,
    "predictions": PredictionPolicy.DEFAULT,
    "language": DEFAULT_LANG,
    "last_notified_releases": {"telegram": "", "discord": ""},
    "preferred_channels": [],
    "preferred_channels_revision": 0,
    "preferred_stream_tags": [],
    "preferred_stream_tags_revision": 0,
    "prefer_followed_channels": False,
    "prefer_small_streamers": False,
    "ignored_campaigns": [],
    "priority_list_only": True,
    "reward_priority": [],
    "cross_game_rewards": [],
    "cross_game_rewards_revision": 0,
    "inventory_filters": {
        "game_name_search": [],
        "show_active": False,
        "show_benefit_badge": True,
        "show_benefit_emote": True,
        "show_benefit_item": True,
        "show_benefit_other": True,
        "show_expired": False,
        "show_finished": False,
        "link_status": "all",
        "show_upcoming": True,
    },
    "inventory_list_view": False,
    "inventory_group_by_game": False,
    "inventory_group_by_game_revision": 0,
    "minimum_refresh_interval_minutes": 30,
    "mining_benefits": {
        "BADGE": True,
        "DIRECT_ENTITLEMENT": True,
        "EMOTE": True,
        "UNKNOWN": True,
    },
    "mining_hours": {
        "mode": "always",
        "start": "08:00",
        "end": "22:00",
    },
    "mining_opt_ins_revision": 0,
    "notification_events": {
        "drop_claimed": True,
        "new_release": False,
        "campaign_ending": False,
        "mining_problems": False,
    },
    "notification_events_revision": 0,
    "proxy": "",
    "telegram_bot_token": "",
    "telegram_chat_id": "",
}


class AutoClaimPolicy:
    """Resolve persisted claim preferences and apply sparse dashboard updates."""

    @staticmethod
    def merge(update: Any, current: AutoClaimSettings | None = None) -> AutoClaimSettings:
        if not isinstance(update, dict) or set(update) - {"enabled", "games", "campaigns"}:
            raise ValueError("Invalid auto-claim settings")
        if current is None:
            current = DEFAULT_AUTO_CLAIM
        enabled = update.get("enabled", current["enabled"])
        if not isinstance(enabled, bool):
            raise ValueError("Invalid auto-claim setting")

        merged: AutoClaimSettings = {"enabled": enabled, "games": {}, "campaigns": {}}
        for scope in ("games", "campaigns"):
            overrides = update.get(scope, {})
            if not isinstance(overrides, dict):
                raise ValueError("Invalid auto-claim overrides")
            merged[scope] = current[scope].copy()
            for identifier, value in overrides.items():
                if not isinstance(identifier, str) or not identifier.strip():
                    raise ValueError("Invalid auto-claim override ID")
                if value is None:
                    merged[scope].pop(identifier, None)
                elif isinstance(value, bool):
                    merged[scope][identifier] = value
                else:
                    raise ValueError("Invalid auto-claim override")
        return merged

    @staticmethod
    def enabled_for(settings: AutoClaimSettings, game_id: int, campaign_id: str) -> bool:
        return settings["campaigns"].get(
            campaign_id, settings["games"].get(str(game_id), settings["enabled"])
        )


class MiningHoursSettings:
    """Validate the complete daily schedule before it changes live policy."""

    @staticmethod
    def normalize(value: Any) -> dict[str, str]:
        if (
            not isinstance(value, dict)
            or set(value) != {"mode", "start", "end"}
            or value.get("mode") not in ("always", "range")
            or any(
                not isinstance(value.get(key), str)
                or re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value[key]) is None
                for key in ("start", "end")
            )
        ):
            raise ValueError("Invalid mining hours")
        return dict(value)


class ChannelLoginSettings:
    """Validate a single batch of Twitch logins in priority order."""

    MAX_CHANNELS = 20

    @staticmethod
    def valid_login(login: object) -> bool:
        return isinstance(login, str) and re.fullmatch(r"[A-Za-z0-9_]{1,25}", login) is not None

    @classmethod
    def normalize(cls, value: Any) -> list[str]:
        if not isinstance(value, list) or not all(isinstance(login, str) for login in value):
            raise ValueError("Invalid channel list")
        logins = [login.strip() for login in value]
        if any(not cls.valid_login(login) for login in logins):
            raise ValueError("Invalid channel login")
        logins = list(dict.fromkeys(login.lower() for login in logins))
        if len(logins) > cls.MAX_CHANNELS:
            raise ValueError("Too many channels")
        return logins


IdleChannelSettings = ChannelLoginSettings


class IdleActionSettings:
    """Never run an opt-in that the dashboard cannot read or safely change."""

    @staticmethod
    def normalize_opt_in(settings: dict[str, Any], key: str) -> None:
        revision = f"{key}_revision"
        if not isinstance(settings.get(key), bool) or not Settings.valid_revision(settings.get(revision)):
            settings[key] = False
            settings[revision] = 0


class NotificationEventSettings:
    """Validate which events send Discord and Telegram notifications."""

    @staticmethod
    def normalize(value: Any, current: dict[str, bool] | None = None) -> dict[str, bool]:
        """Merge a partial update of known boolean events into the current choices."""
        template = default_settings["notification_events"]
        assert isinstance(template, dict)
        if not isinstance(value, dict) or any(
            key not in template or not isinstance(enabled, bool) for key, enabled in value.items()
        ):
            raise ValueError("Invalid notification events")
        return {**template, **(current or {}), **value}


class IgnoredCampaigns:
    """Validate the IDs of campaigns the user chose not to mine."""

    MAX_ENTRIES = 500
    ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,100}")

    @classmethod
    def valid_id(cls, value: Any) -> bool:
        return isinstance(value, str) and cls.ID_PATTERN.fullmatch(value) is not None

    @classmethod
    def from_saved(cls, value: list[Any]) -> list[str]:
        """Recover the most recent valid choices, even from an oversized settings file."""
        latest: dict[str, None] = {}
        for entry in reversed(value):
            if cls.valid_id(entry):
                latest[entry] = None
                if len(latest) == cls.MAX_ENTRIES:
                    break
        return list(reversed(latest))

    @classmethod
    def normalize(cls, value: Any) -> list[str]:
        """Reject invalid updates before changing the saved choices."""
        if not isinstance(value, list) or len(value) > cls.MAX_ENTRIES or not all(
            cls.valid_id(entry) for entry in value
        ):
            raise ValueError("Invalid ignored campaigns")
        return cls.from_saved(value)


class InventoryFilterSettings:
    """Normalize display filters and migrate the previous restrictive checkbox."""

    LINK_STATUSES = ("all", "linked", "not_linked")

    @classmethod
    def validate_update(cls, updates: Any) -> dict[str, Any]:
        """Reject a filter update that is not an object or names an unknown link mode."""
        if not isinstance(updates, dict) or (
            "link_status" in updates and updates["link_status"] not in cls.LINK_STATUSES
        ):
            raise ValueError("Invalid inventory filters")
        return updates

    @classmethod
    def normalize(
        cls, updates: dict[str, Any], current: InventoryFilters | None = None
    ) -> InventoryFilters:
        values: dict[str, Any] = deepcopy(dict(current or {}))
        if "link_status" not in updates and "show_only_not_linked" in updates:
            values["link_status"] = (
                "not_linked" if updates["show_only_not_linked"] is True else "all"
            )
        values.update(updates)
        if values.get("link_status") not in cls.LINK_STATUSES:
            values["link_status"] = "all"
        template = default_settings["inventory_filters"]
        assert isinstance(template, dict)
        merge_json(values, template)
        return cast(InventoryFilters, values)


@dataclass
class Settings:
    allow_unlinked_campaigns: bool
    auto_claim: AutoClaimSettings
    auto_claim_revision: int
    connection_quality: int
    dark_mode: bool
    discord_webhook_url: str
    drop_name_blacklist: list[str]
    excluded_games: list[str]
    excluded_games_revision: int
    games_to_watch: list[str]
    idle_channels: list[str]
    idle_channels_revision: int
    join_chat: bool
    join_chat_revision: int
    join_raids: bool
    join_raids_revision: int
    predictions: dict[str, Any]
    language: str
    last_notified_releases: dict[str, str]
    reward_priority: list[str]
    cross_game_rewards: list[str]
    cross_game_rewards_revision: int
    preferred_channels: list[str]
    preferred_channels_revision: int
    preferred_stream_tags: list[str]
    preferred_stream_tags_revision: int
    prefer_followed_channels: bool
    prefer_small_streamers: bool
    ignored_campaigns: list[str]
    priority_list_only: bool
    inventory_filters: InventoryFilters
    inventory_list_view: bool
    inventory_group_by_game: bool
    inventory_group_by_game_revision: int
    minimum_refresh_interval_minutes: int
    mining_benefits: dict[str, bool]
    mining_hours: dict[str, str]
    mining_opt_ins_revision: int
    notification_events: dict[str, bool]
    notification_events_revision: int
    proxy: str
    telegram_bot_token: str
    telegram_chat_id: str

    def __init__(self):
        self.load()

    @staticmethod
    def valid_revision(value: object) -> bool:
        """Keep loaded counters within JavaScript's safe range, with room for new writes."""
        return type(value) is int and 0 <= value < 2**52

    @property
    def predictions_enabled(self) -> bool:
        return self.predictions.get("enabled") is True

    def load(self):
        # Migrate filters before the generic merge discards their previous key.
        try:
            settings = json_load(SETTINGS_PATH, deepcopy(default_settings), merge=False)
        except (ValueError, TypeError, KeyError, OverflowError):
            # Never start with a different proxy or claim policy after a failed read.
            raise ValueError(
                "Cannot read settings.json. Restore a valid backup or repair the file before startup."
            ) from None
        filters = settings.get("inventory_filters")
        settings["inventory_filters"] = InventoryFilterSettings.normalize(
            filters if isinstance(filters, dict) else {}
        )
        if "mining_hours" in settings:
            settings["mining_hours"] = MiningHoursSettings.normalize(settings["mining_hours"])
        settings["reward_priority"] = RewardPriority.normalize(settings.get("reward_priority", []))
        settings["cross_game_rewards"] = CrossGameRewards.normalize(settings.get("cross_game_rewards", []))
        auto_claim = AutoClaimPolicy.merge(settings.pop("auto_claim", {}))
        # Early builds stored a single release version. Preserve their announce-once behavior.
        last_notified = settings.pop("last_notified_release", None)
        if isinstance(last_notified, str) and "last_notified_releases" not in settings:
            settings["last_notified_releases"] = {"telegram": last_notified, "discord": last_notified}
        for key, (minimum, maximum) in (
            ("connection_quality", CONNECTION_QUALITY_RANGE),
            ("minimum_refresh_interval_minutes", REFRESH_INTERVAL_MINUTES_RANGE),
        ):
            if key not in settings:
                continue
            value = settings[key]
            if type(value) is not int:
                logger.warning("Invalid type for %s in settings.json. Using the default.", key)
                settings[key] = default_settings[key]
            elif not minimum <= value <= maximum:
                clamped = min(max(value, minimum), maximum)
                logger.warning("Out-of-range %s in settings.json. Using %d.", key, clamped)
                settings[key] = clamped
        try:
            settings["preferred_channels"] = ChannelLoginSettings.normalize(settings.get("preferred_channels", []))
        except ValueError:
            logger.warning("Invalid preferred channels in settings.json. Using the default.")
            settings["preferred_channels"] = []
        settings["preferred_stream_tags"] = DropIgnorePolicy.normalize_keywords(settings.get("preferred_stream_tags"))
        try:
            settings["idle_channels"] = ChannelLoginSettings.normalize(settings.get("idle_channels", []))
        except ValueError:
            logger.warning("Invalid idle_channels in settings.json. Idle watching is off.")
            settings["idle_channels"] = []
        IdleActionSettings.normalize_opt_in(settings, "join_chat")
        IdleActionSettings.normalize_opt_in(settings, "join_raids")
        # Do not fill missing or invalid limits with defaults and leave spending enabled.
        try:
            settings["predictions"] = PredictionPolicy.validate(
                settings.get("predictions", PredictionPolicy.DEFAULT)
            )
        except ValueError:
            logger.warning("Invalid predictions in settings.json. Predictions are off.")
            settings["predictions"] = PredictionPolicy.DEFAULT.copy()
        merge_json(settings, default_settings)
        # Invalid revisions would leave saved lists invisible and disabled in the dashboard.
        for revision in (
            "idle_channels_revision", "preferred_channels_revision", "preferred_stream_tags_revision",
            "excluded_games_revision", "cross_game_rewards_revision",
        ):
            if not self.valid_revision(settings[revision]):
                settings[revision] = 0
        # Generic merging removes unknown dictionary keys, including Twitch IDs.
        settings["auto_claim"] = auto_claim
        settings["ignored_campaigns"] = IgnoredCampaigns.from_saved(
            cast(list[Any], settings["ignored_campaigns"])
        )
        settings.pop("allow_helper_connection", None)
        for key, value in settings.items():
            if value is URL:
                setattr(self, key, str(value))
            else:
                setattr(self, key, value)
        self.drop_name_blacklist = DropIgnorePolicy.normalize_keywords(
            self.drop_name_blacklist
        )
        self.excluded_games = DropIgnorePolicy.normalize_keywords(self.excluded_games)

    def save(self) -> None:
        self.reward_priority = RewardPriority.normalize(self.reward_priority)
        self.cross_game_rewards = CrossGameRewards.normalize(self.cross_game_rewards)
        self.mining_hours = MiningHoursSettings.normalize(self.mining_hours)
        self.drop_name_blacklist = DropIgnorePolicy.normalize_keywords(
            self.drop_name_blacklist
        )
        self.excluded_games = DropIgnorePolicy.normalize_keywords(self.excluded_games)
        values = vars(self).copy()
        json_save(SETTINGS_PATH, values, sort=True)
