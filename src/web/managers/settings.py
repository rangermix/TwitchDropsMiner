"""Settings manager for application configuration."""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from src.config.reward_priority import CrossGameRewards, RewardPriority
from src.config.settings import (
    AutoClaimPolicy,
    ChannelLoginSettings,
    IgnoredCampaigns,
    InventoryFilterSettings,
    MiningHoursSettings,
    NotificationEventSettings,
    PredictionPolicy,
    Settings,
    default_settings,
)
from src.i18n.translator import _
from src.models.game import Game
from src.services.discord_service import DiscordNotifier
from src.utils import PASSWORD_MASK, DropIgnorePolicy, mask_url_password


logger = logging.getLogger("TwitchDrops")

# Value returned to web clients in place of the stored Telegram bot token.
# Never echo the real credential through the unauthenticated web API/socket.
TELEGRAM_TOKEN_MASK = "••••••••"
DISCORD_WEBHOOK_MASK = "••••••••"


def _format_mining_hours(value: Any) -> str:
    """Return a console-friendly summary that hides times outside range mode."""
    if isinstance(value, dict) and value.get("mode") == "range":
        return f"{value.get('start')}-{value.get('end')}"
    return "always"


if TYPE_CHECKING:
    from src.web.managers.broadcaster import WebSocketBroadcaster
    from src.web.managers.console import ConsoleOutputManager


class SettingsManager:
    """Manages application settings in the web interface.

    Provides access to and modification of user preferences including
    game priorities, proxy configuration, and UI preferences.
    """

    def __init__(
        self,
        broadcaster: WebSocketBroadcaster,
        settings: Settings,
        console: ConsoleOutputManager,
        on_change: Callable[[], None] | None = None,
        on_games_change: Callable[[], None] | None = None,
        on_policy_refresh: Callable[[set[str] | None, bool], None] | None = None,
        on_idle_change: Callable[[], None] | None = None,
        instance_id: str | None = None,
        current_user: Callable[[], int | None] | None = None,
    ):
        self._broadcaster = broadcaster
        self._settings = settings
        self._console = console
        self._on_change = on_change
        self._on_games_change = on_games_change
        self._on_policy_refresh = on_policy_refresh
        self._on_idle_change = on_idle_change
        self._instance_id = instance_id
        self._current_user = current_user
        self._available_games: list[str] = []
        # Console lines and side effects of applied fields, run only after a successful save.
        self._pending_effects: list[Callable[[], None]] = []

    def get_settings(self, legacy_show_not_linked: bool | None = None) -> dict[str, Any]:
        """Get current settings for display.

        Args:
            legacy_show_not_linked: Request-scoped value echoed only in the
                immediate settings POST response for a legacy frontend. It is
                never persisted, mapped to ``link_status``, or returned
                by a later GET/page reload.

        Returns:
            Dictionary containing all user-configurable settings
        """
        settings = vars(self._settings).copy()
        if isinstance(self._instance_id, str):
            settings["idle_instance_id"] = self._instance_id
        if "predictions" in settings:
            # Never expose a previous account, or show its consent as the current user's.
            saved = settings["predictions"]
            user_id = self._current_user() if self._current_user else None
            settings["predictions"] = {
                **saved, "user_id": user_id or 0, "instance_id": self._instance_id,
                "enabled": saved["enabled"] and saved["user_id"] == user_id,
            }
        settings.pop("last_notified_releases", None)
        settings["games_available"] = self._available_games
        configured_webhook = bool(settings.get("discord_webhook_url"))
        settings["discord_configured"] = configured_webhook
        settings["discord_webhook_url"] = DISCORD_WEBHOOK_MASK if configured_webhook else ""
        # Never expose the real Telegram bot token to web clients. The token
        # stays server-side; clients only see a configured flag and a mask.
        configured_token = bool(settings.get("telegram_bot_token"))
        settings["telegram_configured"] = configured_token
        settings["telegram_bot_token"] = TELEGRAM_TOKEN_MASK if configured_token else ""
        settings["proxy"] = mask_url_password(settings.get("proxy") or "")
        # TODO(remove in 1.3.x): Retain this POST-only echo long enough for stale
        # pre-versioned frontends to age out; it never survives a page reload.
        if legacy_show_not_linked is not None:
            inventory_filters = copy.deepcopy(dict(self._settings.inventory_filters))
            inventory_filters["show_not_linked"] = legacy_show_not_linked
            settings["inventory_filters"] = inventory_filters
        return settings

    def resolve_proxy(self, submitted: str) -> str:
        """Return the stored proxy when a client submits its masked form unchanged.

        An edited URL that still carries the mask must not reuse the stored password,
        which could then reach another host, nor save the mask itself as a password.
        """
        stored = getattr(self._settings, "proxy", "") or ""
        if stored and submitted == mask_url_password(stored):
            return stored
        if PASSWORD_MASK in submitted:
            raise ValueError("proxy_password_required")
        return submitted

    def get_languages(self) -> dict[str, Any]:
        """Get available languages and current selection.

        Returns:
            Dictionary with available languages and current language
        """
        return {
            "available": _.get_languages(),
            "current": _.current_language,
        }

    def _log_change(self, message: str):
        """Log setting change to both console and system logger."""
        self._console.print(message)

    def update_settings(self, settings_data: dict[str, Any]) -> dict[str, Any]:
        """Update settings from user input.

        Every field is validated before any is written, so a ValueError leaves
        settings, console output and persistence untouched. A failed save restores
        every field, and change lines and side effects run only after saving.

        Args:
            settings_data: Dictionary of settings to update
        """
        previous_reward_priority = getattr(self._settings, "reward_priority", [])
        requested_reward_priority = settings_data.get("reward_priority")
        if requested_reward_priority is not None:
            requested_reward_priority = RewardPriority.normalize(requested_reward_priority)
        cross_game_rewards = settings_data.get("cross_game_rewards")
        if cross_game_rewards is not None:
            cross_game_rewards = CrossGameRewards.normalize(cross_game_rewards)
        previous_priority_list_only = getattr(self._settings, "priority_list_only", True)
        requested_priority_list_only = settings_data.get("priority_list_only")
        priority_mode_changed = (
            isinstance(requested_priority_list_only, bool)
            and requested_priority_list_only != previous_priority_list_only
        )
        requested_hours = settings_data.get("mining_hours")
        if requested_hours is not None:
            requested_hours = MiningHoursSettings.normalize(requested_hours)
        auto_claim = None
        if "auto_claim" in settings_data:
            auto_claim = AutoClaimPolicy.merge(settings_data["auto_claim"], self._settings.auto_claim)
        notification_events = settings_data.get("notification_events")
        if notification_events is not None:
            notification_events = NotificationEventSettings.normalize(
                notification_events, self._settings.notification_events
            )
        previous_webhook = getattr(self._settings, "discord_webhook_url", "")
        new_webhook = previous_webhook
        if settings_data.get("discord_remove_webhook") is True:
            new_webhook = ""
        elif "discord_webhook_url" in settings_data:
            requested_webhook = settings_data.get("discord_webhook_url")
            if requested_webhook is not None and not isinstance(requested_webhook, str):
                raise ValueError("invalid_discord_webhook")
            requested_webhook = (requested_webhook or "").strip()
            if requested_webhook and requested_webhook != DISCORD_WEBHOOK_MASK:
                if not DiscordNotifier.is_valid_webhook(requested_webhook):
                    raise ValueError("invalid_discord_webhook")
                new_webhook = requested_webhook
        new_proxy = None
        if "proxy" in settings_data:
            proxy_value = settings_data["proxy"]
            new_proxy = self.resolve_proxy(str(proxy_value).strip()) if proxy_value else ""
        inventory_filters = settings_data.get("inventory_filters")
        legacy_show_not_linked = None
        if inventory_filters is not None:
            InventoryFilterSettings.validate_update(inventory_filters)
            legacy_value = inventory_filters.get("show_not_linked")
            if isinstance(legacy_value, bool):
                legacy_show_not_linked = legacy_value
            inventory_filters = self._normalize_inventory_filters(inventory_filters)
        prefer_followed = settings_data.get("prefer_followed_channels")
        if prefer_followed is not None and not isinstance(prefer_followed, bool):
            raise ValueError("invalid_prefer_followed_channels")
        prefer_small = settings_data.get("prefer_small_streamers")
        if prefer_small is not None and not isinstance(prefer_small, bool):
            raise ValueError("invalid_prefer_small_streamers")
        ignored_campaigns = settings_data.get("ignored_campaigns")
        if ignored_campaigns is not None:
            ignored_campaigns = IgnoredCampaigns.normalize(ignored_campaigns)
        language = settings_data.get("language")
        if language is not None and language not in _.get_languages():
            raise ValueError("invalid_language")
        drop_name_blacklist = settings_data.get("drop_name_blacklist")
        if drop_name_blacklist is not None:
            drop_name_blacklist = DropIgnorePolicy.normalize_keywords(
                drop_name_blacklist
            )
        channels = settings_data.get("preferred_channels")
        if channels is not None:
            channels = ChannelLoginSettings.normalize(channels)
        stream_tags = settings_data.get("preferred_stream_tags")
        if stream_tags is not None:
            stream_tags = DropIgnorePolicy.normalize_keywords(stream_tags)
        excluded_games = settings_data.get("excluded_games")
        if excluded_games is not None:
            excluded_games = DropIgnorePolicy.normalize_keywords(excluded_games)
        idle_channels = settings_data.get("idle_channels")
        if idle_channels is not None:
            idle_channels = ChannelLoginSettings.normalize(idle_channels)
        if "idle_instance_id" in settings_data and settings_data["idle_instance_id"] != self._instance_id:
            raise ValueError("stale_idle_settings")
        idle_actions = ("join_chat", "join_raids")
        for key in idle_actions:
            if key in settings_data and not isinstance(settings_data[key], bool):
                raise ValueError(f"invalid_{key}")
        predictions = None
        if "predictions" in settings_data:
            submitted = settings_data["predictions"]
            # A restored backup can repeat an old revision on a different server run.
            if (not isinstance(submitted, dict) or not self._instance_id
                    or submitted.get("instance_id") != self._instance_id):
                raise ValueError("stale_predictions")
            predictions = PredictionPolicy.validate({
                key: value for key, value in submitted.items() if key != "instance_id"
            })
            user_id = self._current_user() if self._current_user else None
            if (not user_id or predictions["user_id"] != user_id
                    or predictions["revision"] != self._settings.predictions["revision"]):
                raise ValueError("stale_predictions")
            predictions["revision"] += 1
            if predictions["enabled"] and not Settings.valid_revision(predictions["revision"]):
                raise ValueError("invalid_predictions")

        snapshot = {
            key: copy.deepcopy(value)
            for key, value in vars(self._settings).items()
            if key in default_settings
        }
        self._pending_effects = []
        should_trigger_update = False
        idle_changed = False
        previous_allow_unlinked = getattr(self._settings, "allow_unlinked_campaigns", False)
        requested_allow_unlinked = settings_data.get("allow_unlinked_campaigns")
        override_changed = (
            isinstance(requested_allow_unlinked, bool)
            and requested_allow_unlinked != previous_allow_unlinked
        )
        should_trigger_update |= self.check_and_update_setting(
            "games_to_watch", settings_data.get("games_to_watch"), True,
            lambda _games: self._on_games_change() if self._on_games_change else None,
        )
        should_trigger_update |= self.check_and_update_setting(
            "drop_name_blacklist", drop_name_blacklist, True
        )
        for key, values in (("preferred_channels", channels), ("preferred_stream_tags", stream_tags)):
            if self.check_and_update_setting(key, values, True, log_formatter=lambda items: str(len(items))):
                revision = f"{key}_revision"
                setattr(self._settings, revision, getattr(self._settings, revision, 0) + 1)
                should_trigger_update = True
        if self.check_and_update_setting("excluded_games", excluded_games, True):
            self._settings.excluded_games_revision += 1
            should_trigger_update = True
        if self.check_and_update_setting(
            "idle_channels", idle_channels, True,
            log_formatter=lambda logins: f"{len(logins)} listed",  # Names stay out of the log.
        ):
            self._settings.idle_channels_revision += 1
            idle_changed = True
            should_trigger_update = True
        for key in idle_actions:
            if self.check_and_update_setting(key, settings_data.get(key), True):
                revision = f"{key}_revision"
                setattr(self._settings, revision, getattr(self._settings, revision) + 1)
                idle_changed = True
        ignored_changed = self.check_and_update_setting(
            "ignored_campaigns", ignored_campaigns, True, log_formatter=lambda ids: str(len(ids))
        )
        should_trigger_update |= ignored_changed
        should_trigger_update |= self.check_and_update_setting(
            "dark_mode", settings_data.get("dark_mode")
        )
        follows_changed = self.check_and_update_setting(
            "prefer_followed_channels", prefer_followed, True
        )
        should_trigger_update |= follows_changed
        small_changed = self.check_and_update_setting(
            "prefer_small_streamers", prefer_small, True
        )
        should_trigger_update |= small_changed
        should_trigger_update |= self.check_and_update_setting(
            "language", language, False, self._set_language
        )
        should_trigger_update |= self.check_and_update_setting(
            "connection_quality", settings_data.get("connection_quality")
        )
        if new_proxy is not None:
            proxy_changed = self.check_and_update_setting(
                "proxy",
                new_proxy,
                True,
                lambda proxy: self._log_change("Proxy cleared") if proxy == "" else None,
                mask_url_password,
            )
            idle_changed |= proxy_changed
            should_trigger_update |= proxy_changed
        should_trigger_update |= self.check_and_update_setting(
            "minimum_refresh_interval_minutes",
            settings_data.get("minimum_refresh_interval_minutes"),
        )
        if "telegram_bot_token" in settings_data:
            new_token = str(settings_data.get("telegram_bot_token") or "").strip()
            if new_token and new_token != TELEGRAM_TOKEN_MASK:
                self.check_and_update_setting(
                    "telegram_bot_token", new_token
                )
        if "telegram_chat_id" in settings_data:
            self.check_and_update_setting(
                "telegram_chat_id", settings_data.get("telegram_chat_id") or ""
            )
        if notification_events is not None and notification_events != self._settings.notification_events:
            self.check_and_update_setting("notification_events", notification_events)
            self._settings.notification_events_revision += 1
        should_trigger_update |= self.check_and_update_setting("inventory_filters", inventory_filters)
        should_trigger_update |= self.check_and_update_setting(
            "inventory_list_view", settings_data.get("inventory_list_view")
        )
        # Track ordering across dashboards without restarting the miner for a display change.
        grouping = settings_data.get("inventory_group_by_game")
        if isinstance(grouping, bool) and grouping != self._settings.inventory_group_by_game:
            self.check_and_update_setting("inventory_group_by_game", grouping)
            self._settings.inventory_group_by_game_revision += 1
        should_trigger_update |= self.check_and_update_setting(
            "mining_benefits", settings_data.get("mining_benefits"), True
        )
        if self.check_and_update_setting("cross_game_rewards", cross_game_rewards, True):
            self._settings.cross_game_rewards_revision += 1
            should_trigger_update = True
        should_trigger_update |= self.check_and_update_setting(
            "mining_hours",
            requested_hours,
            True,
            log_formatter=_format_mining_hours,
        )

        if override_changed and isinstance(requested_allow_unlinked, bool):
            self._settings.allow_unlinked_campaigns = requested_allow_unlinked
        if override_changed or follows_changed or small_changed:
            self._settings.mining_opt_ins_revision = getattr(
                self._settings, "mining_opt_ins_revision", 0
            ) + 1
        if priority_mode_changed and isinstance(requested_priority_list_only, bool):
            self._settings.priority_list_only = requested_priority_list_only
        if requested_reward_priority is not None:
            self._settings.reward_priority = requested_reward_priority
        auto_claim_changed = auto_claim is not None and auto_claim != self._settings.auto_claim
        if auto_claim_changed:
            assert auto_claim is not None
            self._settings.auto_claim = auto_claim
            self._settings.auto_claim_revision += 1
            should_trigger_update = True
        self._settings.discord_webhook_url = new_webhook
        if predictions is not None:
            self._settings.predictions = predictions
            idle_changed = True
        try:
            self._settings.save()
        except Exception:
            # A rejected save must leave no in-memory change for a later save to persist.
            for key, value in snapshot.items():
                setattr(self._settings, key, value)
            self._pending_effects = []
            raise
        effects, self._pending_effects = self._pending_effects, []
        for effect in effects:
            effect()
        if new_webhook != previous_webhook:
            self._log_change(f"Setting changed: discord_webhook_url = {DISCORD_WEBHOOK_MASK}")
        if override_changed:
            self._log_change(
                f"Setting changed: allow_unlinked_campaigns = {requested_allow_unlinked}"
            )
            should_trigger_update = True
        if priority_mode_changed:
            self._log_change(
                f"Setting changed: priority_list_only = {requested_priority_list_only}"
            )
            should_trigger_update = True
        if requested_reward_priority is not None and requested_reward_priority != previous_reward_priority:
            should_trigger_update = True
        response_settings = self.get_settings(legacy_show_not_linked)
        asyncio.create_task(self._broadcaster.emit("settings_updated", response_settings))

        if should_trigger_update and self._on_change:
            self._on_change()
        if idle_changed and self._on_idle_change:
            self._on_idle_change()
        if should_trigger_update and self._on_policy_refresh:
            changed_ids = (set(snapshot["ignored_campaigns"]) ^ set(self._settings.ignored_campaigns)
                           if ignored_changed else None)
            self._on_policy_refresh(changed_ids, auto_claim_changed)

        return response_settings

    def set_campaign_ignored(self, campaign_id: str, ignored: bool) -> dict[str, Any]:
        """Add or remove one campaign ID atomically on the server; raise ValueError if invalid."""
        if not IgnoredCampaigns.valid_id(campaign_id):
            raise ValueError("invalid_campaign_id")
        # Read, modify and save without yielding to another request. Never edit the
        # stored list in place: a failed save must restore the previous choices.
        current = self._settings.ignored_campaigns
        if ignored == (campaign_id in current):
            return self.get_settings()
        if ignored:
            updated = [*current, campaign_id][-IgnoredCampaigns.MAX_ENTRIES:]
        else:
            updated = [entry for entry in current if entry != campaign_id]
        return self.update_settings({"ignored_campaigns": updated})

    def _normalize_inventory_filters(self, updates: dict[str, Any]) -> dict[str, Any]:
        """Merge partial filter updates and discard legacy or unknown keys."""
        return dict(InventoryFilterSettings.normalize(updates, self._settings.inventory_filters))

    def check_and_update_setting(
        self,
        key: str,
        new_value: Any,
        should_trigger_update: bool = False,
        action: Callable[[Any], None] = lambda x: None,
        log_formatter: Callable[[Any], str] | None = None,
    ):
        if new_value is None or getattr(self._settings, key, None) == new_value:
            return False
        setattr(self._settings, key, new_value)
        log_value = TELEGRAM_TOKEN_MASK if key in {"telegram_bot_token", "discord_webhook_url"} else (
            log_formatter(new_value) if log_formatter else new_value
        )

        def effect() -> None:
            self._log_change(f"Setting changed: {key} = {log_value}")
            action(new_value)

        self._pending_effects.append(effect)
        return should_trigger_update

    def _set_language(self, language: str):
        _.set_language(language)
        # Notify clients that translations need to be reloaded
        asyncio.create_task(self._broadcaster.emit("language_changed", {"language": language}))

    def set_games(self, games: set[Game]):
        """Update the list of available games for settings panel.

        Args:
            games: Set of Game objects discovered from campaigns
        """
        # Store and broadcast available games for settings panel
        game_names = sorted([g.name for g in games])
        self._available_games = game_names
        asyncio.create_task(self._broadcaster.emit("games_available", {"games": game_names}))
