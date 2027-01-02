"""Main web GUI manager coordinating all UI components."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from src.models.game import Game
from src.services.stream_selector import StreamSelector
from src.web.managers.broadcaster import WebSocketBroadcaster
from src.web.managers.cache import ImageCache
from src.web.managers.campaigns import CampaignProgressManager
from src.web.managers.channels import ChannelListManager
from src.web.managers.console import ConsoleOutputManager
from src.web.managers.inventory import InventoryManager
from src.web.managers.login import LoginFormManager
from src.web.managers.settings import SettingsManager
from src.web.managers.status import StatusManager, WebsocketStatusManager


if TYPE_CHECKING:
    from socketio import AsyncServer

    from src.core.client import Twitch
    from src.models import TimedDrop


logger = logging.getLogger("TwitchDrops")


class WebGUIManager:
    """Web-based GUI manager coordinating all UI components.

    This class serves as the main coordinator for the web-based interface,
    managing all component managers and providing the same interface as the
    desktop GUIManager for compatibility with the core application logic.

    The WebGUIManager uses Socket.IO for real-time bidirectional communication
    with browser clients, enabling live updates of drop progress, channel lists,
    and other dynamic content.
    """

    def __init__(self, twitch: Twitch):
        self._twitch: Twitch = twitch
        self._broadcaster = WebSocketBroadcaster()

        # Create component managers
        self.status = StatusManager(self._broadcaster)
        self.websockets = WebsocketStatusManager(self._broadcaster)
        self.output = ConsoleOutputManager(self._broadcaster)
        self.progress = CampaignProgressManager(self._broadcaster)
        self.channels = ChannelListManager(self._broadcaster, self)
        self.inv = InventoryManager(self._broadcaster, ImageCache(self))
        self.login = LoginFormManager(self._broadcaster, self)
        self.inv = InventoryManager(self._broadcaster, ImageCache(self))
        self.login = LoginFormManager(self._broadcaster, self)

        # Callback to trigger game update when relevant settings change
        def on_settings_change() -> None:
            self._twitch.request_games_update()

        self.settings = SettingsManager(
            self._broadcaster, twitch.settings, self.output, on_change=on_settings_change,
            # A changed saved Mining list becomes the new default order.
            on_games_change=lambda: self._twitch.clear_game_order(),
            on_auto_claim_change=self._refresh_claim_policy_while_paused,
            on_ignored_campaigns_change=self._refresh_ignored_campaigns,
            on_idle_change=lambda: self._twitch._watch_service.idle.wake(),
            current_user=self._prediction_user,
        )

        # Selected channel tracking (set by web client)
        self._selected_channel_id: int | None = None
        self._stream_selector = StreamSelector()

        # Start message
        logger.info("Web GUI Manager initialized")

    def _refresh_ignored_campaigns(self, changed_ids: set[str]) -> None:
        # A pause can defer the queued mining update indefinitely. Keep the dashboard
        # snapshot current as part of the save, including any ID evicted at the limit.
        self.inv.refresh_campaigns(self._twitch.inventory, changed_ids=changed_ids)
        self.broadcast_wanted_items()

    def _prediction_user(self) -> int | None:
        auth = getattr(self._twitch, "_auth_state", None)
        if auth is None or auth.logged_in is not True or self._twitch._changing_auth:
            return None
        return auth.user_id

    def _refresh_claim_policy_while_paused(self) -> None:
        if not self._twitch.is_mining_time():
            self.inv.refresh_campaigns(self._twitch.inventory)
            self.broadcast_wanted_items()

    def notify_session_change(self) -> None:
        status = {**self._twitch.session_controller.status(),
                  "browser": self._twitch.login_browser.status(),
                  "helper": self._twitch.helper.status(),
                  "logged_in": self._twitch._auth_state._logged_in.is_set()}
        asyncio.create_task(self._broadcaster.emit("session_status", status))

    def set_socketio(self, sio: AsyncServer):
        """Set the Socket.IO instance for real-time communication.

        Called by webapp during initialization to connect the broadcaster
        to the Socket.IO server.

        Args:
            sio: The Socket.IO AsyncServer instance
        """
        self._broadcaster.set_socketio(sio)

    def print(self, message: str, *, collapse_key: str | None = None) -> None:
        """Print message to console output.

        Args:
            message: Message to display in console
            collapse_key: Suppress a consecutive identical keyed message
        """
        self.output.print(message, collapse_key=collapse_key)

    def set_games(self, games: set[Game]):
        """Set available games for settings panel.

        Args:
            games: Set of Game objects from discovered campaigns
        """
        self.settings.set_games(games)

    def display_drop(self, drop: TimedDrop, *, countdown: bool = True, subone: bool = False):
        """Display drop mining progress with countdown.

        Args:
            drop: The drop currently being mined
            countdown: Whether to show countdown timer
            subone: Subtract one minute from remaining time
        """
        remaining = drop.remaining_minutes * 60  # Convert to seconds
        if subone:
            remaining -= 60
        self.progress.update(drop, remaining)

    def clear_drop(self):
        """Clear the drop progress display."""
        self.progress.stop_timer()

    def grab_attention(self, *, sound: bool = True):
        """Get user's attention via notification.

        Args:
            sound: Whether to play notification sound
        """
        asyncio.create_task(self._broadcaster.emit("attention_required", {"sound": sound}))

    def select_channel(self, channel_id: int):
        """Select a channel (called by webapp when user clicks channel).

        Args:
            channel_id: Twitch channel ID to select
        """
        self._selected_channel_id = channel_id

    def has_channel_selection(self) -> bool:
        """Check for a pending dashboard pick without consuming it."""
        return self._selected_channel_id is not None

    def get_selected_channel_id(self) -> int | None:
        """Get the currently selected channel ID and clear the selection.

        Returns:
            Channel ID if one was selected, None otherwise
        """
        result = self._selected_channel_id
        self._selected_channel_id = None  # Clear after reading
        return result

    def clear_channel_selection(self) -> None:
        """Discard a pending channel selection."""
        self._selected_channel_id = None

    def apply_theme(self, dark_mode: bool):
        """Apply UI theme (handled client-side in web mode).

        Args:
            dark_mode: Whether to use dark theme
        """
        asyncio.create_task(self._broadcaster.emit("theme_change", {"dark_mode": dark_mode}))

    def broadcast_manual_mode_change(self, manual_mode_info: dict):
        """Broadcast manual mode status change to connected clients.

        Args:
            manual_mode_info: Manual mode status from get_manual_mode_info()
        """
        asyncio.create_task(self._broadcaster.emit("manual_mode_update", manual_mode_info))

    def broadcast_paused(self, pause_info: dict) -> None:
        """Broadcast pause state from Twitch.pause_info() to connected clients."""
        asyncio.create_task(self._broadcaster.emit("paused_update", pause_info))

    def broadcast_game_order(self, order_info: dict) -> None:
        """Broadcast the temporary queue order from TemporaryGameOrder.info()."""
        asyncio.create_task(self._broadcaster.emit("game_order_update", order_info))

    def get_wanted_game_tree(self) -> list[dict]:
        return self._stream_selector.get_wanted_game_tree(
            self._twitch.settings, self._twitch.inventory, getattr(self._twitch, "game_order", None)
        )

    async def broadcast_wanted_items_now(self) -> None:
        """Broadcast wanted items and wait until the Socket.IO emit completes."""
        tree = self.get_wanted_game_tree()
        try:
            await self._broadcaster.emit("wanted_items_update", tree)
        except Exception:
            logger.exception("Failed to broadcast wanted items update")

    def broadcast_wanted_items(self) -> None:
        """Schedule a wanted-items broadcast using the stable synchronous API."""
        asyncio.create_task(self.broadcast_wanted_items_now())


# Type aliases for backwards compatibility with code that imports from gui
LoginForm = LoginFormManager
ChannelList = ChannelListManager
WebsocketStatus = WebsocketStatusManager
GUIManager = WebGUIManager
