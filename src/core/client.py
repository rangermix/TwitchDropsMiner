from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict, abc, deque
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from functools import partial
from time import monotonic, time
from typing import TYPE_CHECKING, Any, Final, Literal, overload
from uuid import uuid4

import aiohttp

from src.api import GQLClient, HTTPClient
from src.auth import _AuthState
from src.auth.container_login import ContainerLogin
from src.auth.helper_connection import HelperConnections
from src.auth.imported_session import ImportedSession, SessionTransport
from src.auth.session_bundle import SessionError
from src.auth.session_controller import SessionController
from src.config import (
    COOKIES_PATH,
    MAX_CHANNELS,
    ClientType,
    State,
    WebsocketTopic,
)
from src.config.constants import MINING_LOOKAHEAD
from src.config.paths import DATA_DIR
from src.diagnostics import Diagnostics
from src.drop_history import DropHistory
from src.exceptions import (
    ExitRequest,
    GQLException,
    RequestException,
)
from src.i18n import _
from src.models.campaign import DropsCampaign
from src.models.channel import Channel
from src.models.drop import DropClaimLedger
from src.models.reward_campaign import RewardCampaign
from src.services.campaign_alert_service import CampaignEndingAlerts
from src.services.channel_service import ChannelService
from src.services.game_order import TemporaryGameOrder
from src.services.health_monitor import HealthMonitor
from src.services.idle_watch import KEEP_EVENTS_STATES, IdleWatchService
from src.services.inventory_service import REWARD_ERRORS, InventoryService
from src.services.maintenance import MaintenanceService
from src.services.message_handlers import MessageHandlerService
from src.services.release_service import ReleaseService
from src.services.stream_selector import StreamSelector
from src.services.watch_service import WatchService
from src.utils import (
    AwaitableValue,
    window_status,
)
from src.websocket import WebsocketPool


if TYPE_CHECKING:
    from src.config import ClientInfo, GQLRequest, JsonType
    from src.config.settings import Settings
    from src.models.channel import Stream
    from src.models.drop import TimedDrop
    from src.models.game import Game
    from src.web.gui_manager import WebGUIManager


logger = logging.getLogger("TwitchDrops")
REWARD_DIRECTORY_TIMEOUT = 5
gql_logger = logging.getLogger("TwitchDrops.gql")


class Twitch:
    # User pause from the dashboard; runtime only, so a restart resumes mining.
    _paused: bool = False
    # Calendar pauses use a UTC instant; fixed durations use elapsed time.
    _resume_at: datetime | None = None
    _pause_deadline: float | None = None
    _pause_revision: int = 0
    PAUSE_DURATIONS: Final[dict[str, timedelta]] = {
        "10m": timedelta(minutes=10),
        "1h": timedelta(hours=1),
    }

    def __init__(self, settings: Settings):
        self.settings: Settings = settings
        self._pause_instance_id = uuid4().hex
        self.diagnostics = Diagnostics(DATA_DIR)
        # State management
        self._state: State = State.IDLE
        self._state_change = asyncio.Event()
        self._games_update_pending = False
        self._inventory_loaded = False
        self._inventory_refresh_pending = False
        self._clear_cache_pending = False
        self.wanted_games: list[Game] = []
        # Runtime-only queue order from the dashboard; the saved Mining list is the default.
        self.game_order = TemporaryGameOrder()
        self.inventory: list[DropsCampaign] = []
        self._drops: dict[str, TimedDrop] = {}
        self.drop_claims = DropClaimLedger()
        self._campaigns: dict[str, DropsCampaign] = {}
        self._mnt_triggers: deque[datetime] = deque()
        # Client type and auth
        self._client_type: ClientInfo = ClientType.ANDROID_APP
        self._browser = ImportedSession(
            DATA_DIR / "imported-session.json", transport=SessionTransport(
                lambda: self.settings.proxy or None, diagnostics=self.diagnostics,
            ),
            bound_user_id=lambda: getattr(self._auth_state, "user_id", None),
            on_identity=lambda identity: self._auth_state.accept_imported_identity(identity),
        )
        self._auth_state: _AuthState = _AuthState(self)
        # GUI (will be set by main.py)
        self.gui: WebGUIManager = None  # type: ignore[assignment]
        # API clients (will be initialized after GUI is set)
        self._http_client: HTTPClient | None = None
        self._gql_client: GQLClient | None = None
        # Storing and watching channels
        self.channels: OrderedDict[int, Channel] = OrderedDict()
        self.watching_channel: AwaitableValue[Channel] = AwaitableValue()
        self._watching_task: asyncio.Task[None] | None = None
        self._channel_tasks: set[asyncio.Task[Any]] = set()
        self._watching_restart = asyncio.Event()
        # Manual mode tracking
        self._manual_target_channel: Channel | None = None
        self._manual_target_game: Game | None = None
        # Websocket
        self.websocket = WebsocketPool(self)
        # Maintenance task
        self._mnt_task: asyncio.Task[None] | None = None
        # Mining-hours schedule task
        self._schedule_task: asyncio.Task[None] | None = None
        self._schedule_changed = asyncio.Event()
        # Services
        self._maintenance_service: MaintenanceService = MaintenanceService(self)
        self._channel_service: ChannelService = ChannelService(self)
        self._message_handler_service: MessageHandlerService = MessageHandlerService(self)
        self._inventory_service: InventoryService = InventoryService(self)
        self._watch_service: WatchService = WatchService(self)
        self.idle_watch: IdleWatchService = IdleWatchService(
            self, DATA_DIR / "idle_visits.json", DATA_DIR / "points_history.json", DATA_DIR / "bets.jsonl",
        )
        self._idle_watch_allowed: bool = False
        # The inventory reload began in IDLE with nothing to mine; a failed one then returns to it.
        self._reload_from_idle_watch: bool = False
        self._stream_selector: StreamSelector = StreamSelector()
        # Drop history
        self.drop_history: DropHistory = DropHistory(DATA_DIR)
        self._campaign_alerts = CampaignEndingAlerts(self, DATA_DIR)
        self._run_task: asyncio.Task | None = None
        self._resume_mining = asyncio.Event()
        self._resume_mining.set()
        self._changing_auth = False
        self.session_controller = SessionController(
            self._browser, activation=self.authentication_change,
            on_change=self._session_changed,
        )
        self.login_browser = ContainerLogin(self.session_controller, on_change=self._session_changed)
        self.helper = HelperConnections(self.session_controller, on_change=self._session_changed)
        self._logout_lock = asyncio.Lock()

    def _session_changed(self) -> None:
        self.login_browser.session_changed()
        self.helper.session_changed()
        if self.gui is not None:
            self.gui.notify_session_change()

    def request_login(self) -> None:
        if not self.helper.selected:
            self.login_browser.request_login()

    async def enable_helper(self, authorized) -> None:
        async with self._logout_lock:
            if self._auth_state._logged_in.is_set():
                raise SessionError("HELPER_STATE")
            await self.helper.cancel()
            await self.login_browser.cancel()
            self.helper.enable(authorized)

    async def cancel_helper(self) -> None:
        async with self._logout_lock:
            await self.helper.cancel()
            if not self._auth_state._logged_in.is_set() and self._browser.status()["state"] != "ready":
                self.login_browser.request_login()

    async def logout(self) -> None:
        async with self._logout_lock:
            await self.helper.cancel()
            await self.login_browser.cancel()

            async def clear_cookies() -> None:
                session = await self.get_session()
                session.cookie_jar.clear()
                COOKIES_PATH.unlink(missing_ok=True)

            try:
                await self.session_controller.logout(clear_cookies)
            finally:
                # A persisted logout wins even if deleting legacy cookies failed.
                if self._browser.logged_out:
                    self.gui.login.update(_.t["login"]["status"]["logged_out"], None)
                    self.login_browser.request_login()

    async def accept_token(self, token: str, authorized) -> None:
        async with self._logout_lock:
            if self._auth_state._logged_in.is_set() or self._browser.status()["state"] == "ready":
                raise SessionError("BROWSER_STATE")
            await self.helper.cancel()
            await self.login_browser.cancel()
            attempt = self.login_browser.attempt
            self.login_browser.change("verifying")
        try:
            await self.session_controller.accept_token(token, authorized=lambda: (
                authorized() and self.login_browser.attempt == attempt
            ))
        except asyncio.CancelledError:
            if self.login_browser.attempt == attempt:
                self.login_browser._needed = True
                self.login_browser.change("error", "BROWSER_STATE")
            raise
        except SessionError as error:
            if self.login_browser.attempt == attempt:
                self.login_browser._needed = True
                self.login_browser.change("error", error.code, diagnostic=error.diagnostic)
            raise
        else:
            if self.login_browser.attempt == attempt:
                self.login_browser.change("idle")

    @asynccontextmanager
    async def authentication_change(self):
        """Drain authenticated work before replacing its identity and derived state."""
        self._changing_auth = True
        self._resume_mining.clear()
        try:
            # The idle loop and its side watcher are their own tasks, not children of _run: drain them too.
            self._idle_watch_allowed = False
            idle_tasks = self.idle_watch.stop_all()
            tasks = [task for task in (self._run_task, self._schedule_task, self._watching_task, self._mnt_task,
                                       *idle_tasks)
                     if task is not None and task is not asyncio.current_task()]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._campaign_alerts.stop()
            self._schedule_task = self._watching_task = self._mnt_task = None
            await self.websocket.stop(clear_topics=True)
            await self._stop_channel_tasks()
            await self.gui.login.stop_avatar()
            yield
        finally:
            self._auth_state.clear()
            self.drop_claims.clear()
            self._channel_service.clear_bans()
            self.diagnostics.clear()
            self._inventory_service.clear_cached_state()
            self._inventory_loaded = False
            if self._state is not State.EXIT:
                self._state = State.IDLE
            self.idle_watch.reset()
            self._changing_auth = False
            self._resume_mining.set()

    async def _stop_channel_tasks(self) -> None:
        """Drain online checks before discarding account-owned state."""
        tasks = tuple(self._channel_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _ensure_api_clients(self) -> None:
        """Ensure API clients are initialized (called after GUI is set)."""
        if self._http_client is None:
            self._http_client = HTTPClient(self.settings, self.gui, self, self._client_type,
                                          diagnostics=self.diagnostics)
        if self._gql_client is None:
            self._gql_client = GQLClient(self._http_client, self._auth_state, self._client_type)

    async def get_session(self):
        """
        Get the HTTP session (for backward compatibility).

        Delegates to HTTPClient.
        """
        self._ensure_api_clients()
        assert self._http_client is not None
        return await self._http_client.get_session()

    def request(self, method: str, url: str | Any, **kwargs):
        """
        Make an HTTP request (for backward compatibility).

        Delegates to HTTPClient.
        """
        self._ensure_api_clients()
        assert self._http_client is not None
        return self._http_client.request(method, url, **kwargs)

    async def shutdown(self) -> None:
        start_time = time()
        # the idle loop saves its points history at most every 5 minutes and may not get to its own stop
        self.idle_watch.save_history()
        self._channel_service.clear_bans()
        self.diagnostics.stop_logs()
        await self.helper.stop()
        await self.login_browser.stop()
        await self.session_controller.stop()
        await self._campaign_alerts.stop()
        self.stop_watching()
        if self._watching_task is not None:
            self._watching_task.cancel()
            self._watching_task = None
        if self._mnt_task is not None:
            self._mnt_task.cancel()
            self._mnt_task = None
        await self._stop_mining_schedule()
        # stop websocket and close HTTP session
        await self.websocket.stop(clear_topics=True)
        await self._stop_channel_tasks()
        await self.gui.login.stop_avatar()
        if self._browser is not None:
            await self._browser.close()
        if self._http_client is not None:
            await self._http_client.close()
        self.drop_claims.clear()
        self._drops.clear()
        self.channels.clear()
        self.inventory.clear()
        self._auth_state.clear()
        self.wanted_games.clear()
        self._mnt_triggers.clear()
        # wait at least half a second + whatever it takes to complete the closing
        # this allows aiohttp to safely close the session
        await asyncio.sleep(start_time + 0.5 - time())

    def logged_in_user_id(self) -> int | None:
        """The account's user id while logged in, otherwise None."""
        if not self._auth_state._logged_in.is_set():
            return None
        return getattr(self._auth_state, "user_id", None)

    def wait_until_login(self) -> abc.Coroutine[Any, Any, Literal[True]]:
        """Wait until the user is logged in."""
        return self._auth_state._logged_in.wait()

    def change_state(self, state: State, *, idle_watch: bool = False) -> None:
        """Change the current state of the miner.

        idle_watch is only honoured for IDLE: it marks "nothing can be mined", so the
        idle service may watch the owner's listed channels (main mode). Any other state
        stops main mode; with watch_slots 2, side mode then runs next to drop mining and
        keeps running across these states.
        """
        if self._state is not State.EXIT:
            # prevent state changing once we switch to exit state
            if state in KEEP_EVENTS_STATES and self._state not in KEEP_EVENTS_STATES:
                # only where a reload starts: a refresh requested during one enters INVENTORY_FETCH again
                self._reload_from_idle_watch = self._idle_watch_allowed
            self._state = state
            self._idle_watch_allowed = idle_watch and state is State.IDLE
            if not self._idle_watch_allowed:
                # the short reload states keep the loop's events and chat (see KEEP_EVENTS_STATES)
                keep = state in KEEP_EVENTS_STATES
                if not (self.idle_watch.active and self.idle_watch.mode == "side"):
                    was_idle_watching = self.idle_watch.active
                    self.idle_watch.stop(keep_events=keep)
                    # The stopped loop leaves its idle channel watched; CHANNELS_FETCH would carry it
                    # as a drop candidate. A channel drops can use stays (the loop's own handover).
                    if (
                        was_idle_watching
                        and (watching := self.watching_channel.get_with_default(None)) is not None
                        and not self.can_watch(watching)
                    ):
                        self.stop_watching()
                # INVENTORY_FETCH never starts side mode, it only keeps one: GAMES_UPDATE pauses side
                # mode seconds later, so a start would only churn the watch, the points read and the chat
                if state is not State.INVENTORY_FETCH or self.idle_watch.active:
                    self._side_watch_step(keep_events=keep)
        self._state_change.set()

    def _side_watch_step(self, *, keep_events: bool = False) -> None:
        """Run idle watching in side mode next to drop mining while it may run (watch_slots 2), else stop side mode."""
        idle = self.idle_watch
        if self._state is not State.EXIT and not self._idle_watch_allowed and idle.side_allowed():
            idle.enter(side=True)
        elif idle.active and idle.mode == "side":
            idle.stop(keep_events=keep_events)

    def idle_channels_changed(self) -> None:
        """Re-run the IDLE step for an edited idle option or the points pause; drop mining needs no games update."""
        self.idle_watch.settings_changed()
        # the points tab lists the idle channels, also while drops are mined
        self.gui.points.refresh()
        # watch_slots and the points pause start or stop side mode next to drop mining
        self._side_watch_step()
        if self._state is State.IDLE:
            self._state_change.set()
            if self.idle_watch.active:
                self.idle_watch.poke()

    def request_games_update(self) -> bool:
        """Queue a mining-policy recalculation without racing the active state step."""
        if self._state is State.EXIT:
            return False
        self._games_update_pending = True
        self._schedule_changed.set()
        self._state_change.set()
        return True

    def _activate_pending_games_update(self) -> None:
        """Prioritize a queued settings recalculation before the next wait."""
        if (
            self._games_update_pending
            and self.is_mining_time()
            and self._inventory_loaded
            and self._state not in (State.INVENTORY_FETCH, State.EXIT)
        ):
            # change_state, not a bare assignment: leaving IDLE must stop idle watching
            self.change_state(State.GAMES_UPDATE)

    def request_inventory_refresh(self, *, clear_cache: bool = False) -> bool:
        """Queue an inventory refresh without racing the active state-machine step.

        Args:
            clear_cache: Clear local derived miner state before fetching fresh data.

        Returns:
            ``True`` when the request was accepted, or ``False`` during shutdown.
        """
        if self._state is State.EXIT:
            return False

        self._inventory_refresh_pending = True
        self._clear_cache_pending = self._clear_cache_pending or clear_cache
        self._state_change.set()
        return True

    def _activate_pending_inventory_refresh(self) -> None:
        """Prioritize a queued refresh over the next normal state transition."""
        if (
            self._inventory_refresh_pending
            and self._state is not State.EXIT
            and self.is_mining_time()
        ):
            # change_state, not a bare assignment: leaving IDLE must stop idle watching
            self.change_state(State.INVENTORY_FETCH)

    def get_change_state_callable(self, state: State) -> abc.Callable[[], None]:
        """Return a callable that changes state when invoked (deferred call for GUI usage)."""
        return partial(self.change_state, state)

    def is_mining_time(self) -> bool:
        """Return whether mining may run now: not paused and inside the mining window."""
        if self._paused:
            return False
        hours = getattr(self.settings, "mining_hours", None)
        if not isinstance(hours, dict) or hours.get("mode") != "range":
            return True
        in_window, _ = window_status(
            hours.get("start", ""), hours.get("end", ""), datetime.now()
        )
        return in_window

    def pause_info(self) -> dict[str, Any]:
        """Pause state for the dashboard; resume_at is an ISO time with offset."""
        resume_time = self._pause_resume_time()
        resume_at = resume_time.astimezone().isoformat() if resume_time else None
        return {
            "paused": self._paused, "resume_at": resume_at,
            "revision": self._pause_revision, "instance_id": self._pause_instance_id,
        }

    def _pause_seconds_remaining(self) -> float | None:
        if not self._paused:
            return None
        if self._pause_deadline is not None:
            return self._pause_deadline - monotonic()
        if self._resume_at is not None:
            return (self._resume_at - datetime.now(UTC)).total_seconds()
        return None

    def _pause_resume_time(self) -> datetime | None:
        if self._pause_deadline is not None:
            remaining = self._pause_seconds_remaining()
            return datetime.now(UTC) + timedelta(seconds=max(0.0, remaining or 0.0))
        return self._resume_at

    def set_paused(self, paused: bool, duration: str | None = None) -> None:
        """Pause for a duration ("10m", "1h", "tomorrow" = next local midnight) or until resumed.

        The schedule loop stops or restarts watching and ends timed pauses.
        """
        resume_at: datetime | None = None
        deadline: float | None = None
        if paused and duration == "tomorrow":
            midnight = datetime.combine(datetime.now().date() + timedelta(days=1), datetime.min.time())
            resume_at = midnight.astimezone(UTC)
        elif paused and duration is not None:
            interval = self.PAUSE_DURATIONS[duration]
            resume_at = datetime.now(UTC) + interval
            deadline = monotonic() + interval.total_seconds()
        if paused == self._paused and resume_at == self._resume_at and deadline == self._pause_deadline:
            return
        self._paused, self._resume_at, self._pause_deadline = paused, resume_at, deadline
        self._pause_revision += 1
        if not paused:
            self.print(_.t["status"]["mining_resumed"])
        elif resume_at is None:
            self.print(_.t["gui"]["status"]["paused"])
        else:
            self.print(_.t["gui"]["status"]["paused_until"].format(time=f"{resume_at.astimezone():%Y-%m-%d %H:%M}"))
        self._schedule_changed.set()
        self.gui.broadcast_paused(self.pause_info())

    def set_game_order(self, names: list[str]) -> None:
        """Set or (with an empty list) clear the temporary queue order until restart."""
        self.game_order.set(names)
        self._game_order_changed()

    def clear_game_order(self) -> None:
        """Return to the saved Mining list order, e.g. after that list changes."""
        if self.game_order.clear():
            self._game_order_changed()

    def _game_order_changed(self) -> None:
        # Recompute wanted games and channel choice; show the new queue at once,
        # even while mining is paused and the update is deferred.
        self.request_games_update()
        self.gui.broadcast_wanted_items()
        self.gui.broadcast_game_order(self.game_order.info())

    def _closed_status(self) -> str:
        """Status text while mining is not allowed to run."""
        status = _.t["gui"]["status"]
        if not self._paused:
            return status["outside_hours"]
        resume_at = self._pause_resume_time()
        if resume_at is None:
            return status["paused"]
        return status["paused_until"].format(time=f"{resume_at.astimezone():%H:%M}")

    async def _stop_mining_schedule(self) -> None:
        task, self._schedule_task = self._schedule_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _mining_schedule_loop(self) -> None:
        """Enforce both boundaries, and recompute immediately after policy edits."""
        was_open = self.is_mining_time()
        while self._state is not State.EXIT:
            pause_remaining = self._pause_seconds_remaining()
            if pause_remaining is not None and pause_remaining <= 0:
                self.set_paused(False)
            self._schedule_changed.clear()
            is_open = self.is_mining_time()
            if not is_open:
                # Clear selection before cancelling so stale playlist batches stop too.
                self.stop_watching()
                self.gui.progress.stop_timer()
                task, self._watching_task = self._watching_task, None
                if task is not None:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                self.gui.status.update(self._closed_status())
                if was_open:
                    self.change_state(State.IDLE)
            else:
                if self._watching_task is None:
                    self._watching_task = asyncio.create_task(self._watch_service.watch_loop())
                if not was_open:
                    self.request_inventory_refresh()
            was_open = is_open
            hours = getattr(self.settings, "mining_hours", None)
            delay = 60.0
            if isinstance(hours, dict) and hours.get("mode") == "range":
                _in_window, delay = window_status(hours.get("start", ""), hours.get("end", ""), datetime.now())
            pause_remaining = self._pause_seconds_remaining()
            if pause_remaining is not None:
                delay = min(delay, pause_remaining)
            # Bound wall-clock/DST resampling; monotonic multi-hour sleeps go stale.
            with suppress(TimeoutError):
                await asyncio.wait_for(self._schedule_changed.wait(), timeout=max(0.01, min(delay, 60)))

    def close(self) -> None:
        """
        Called when the application is requested to close by the user,
        usually by the console or application window being closed.
        """
        self.change_state(State.EXIT)
        self._resume_mining.set()
        self._schedule_changed.set()
        if self._browser is not None:
            self._browser.request_stop()

    def print(self, message: str, *, collapse_key: str | None = None) -> None:
        """Print a message in the GUI."""
        self.gui.print(message, collapse_key=collapse_key)

    def _add_channel_topics(self, channels: abc.Iterable[Channel]) -> None:
        """Subscribe to the stream state and stream updates of channels."""
        topics: list[WebsocketTopic] = []
        for channel in channels:
            topics.append(WebsocketTopic(
                "Channel", "StreamState", channel.id, self._message_handler_service.process_stream_state,
            ))
            topics.append(WebsocketTopic(
                "Channel", "StreamUpdate", channel.id, self._message_handler_service.process_stream_update,
            ))
        if topics:
            self.websocket.add_topics(topics)

    def _remove_channel_topics(self, channels: abc.Iterable[Channel]) -> None:
        """Retire websocket topics and outstanding stream checks for channels."""
        topics_to_remove: list[str] = []
        for channel in channels:
            channel.cancel_online_check()
            topics_to_remove.append(WebsocketTopic.as_str("Channel", "StreamState", channel.id))
            topics_to_remove.append(WebsocketTopic.as_str("Channel", "StreamUpdate", channel.id))
        if topics_to_remove:
            self.websocket.remove_topics(topics_to_remove)

    async def run(self) -> None:
        """Main entry point for the miner - handles exit requests."""
        self.diagnostics.start_logs()
        self.session_controller.start()
        # Account-independent, so authentication changes leave it running.
        release_task = asyncio.create_task(ReleaseService(self).run())
        health_task = asyncio.create_task(HealthMonitor(self).run())
        try:
            while self._state is not State.EXIT:
                await self._resume_mining.wait()
                if self._state is State.EXIT:  # type: ignore[comparison-overlap]  # State can change during the await.
                    break
                self._run_task = asyncio.create_task(self._run())
                try:
                    await self._run_task
                    break
                except asyncio.CancelledError:
                    task = asyncio.current_task()
                    if self._changing_auth and task is not None and not task.cancelling():  # type: ignore[attr-defined]  # Python 3.12 runtime.
                        continue
                    raise
                except ExitRequest:
                    break
                except aiohttp.ContentTypeError as exc:
                    raise RequestException(_.t["login"]["unexpected_content"]) from exc
        finally:
            release_task.cancel()
            health_task.cancel()
            await asyncio.gather(release_task, health_task, return_exceptions=True)
            await self._campaign_alerts.stop()
            await self._stop_mining_schedule()
            self._channel_service.clear_bans()
            self.diagnostics.stop_logs()
            await self.login_browser.stop()
            await self.helper.stop()
            await self.session_controller.stop()

    async def _run(self) -> None:
        """
        Main method that runs the whole client.

        Here, we manage several things, specifically:
        • Fetching the drops inventory to make sure that everything we can claim, is claimed
        • Selecting a stream to watch, and watching it
        • Changing the stream that's being watched if necessary
        """
        # Initialize API clients now that GUI is available
        self._ensure_api_clients()
        auth_state = await self.get_auth()
        # the logged-in account's bet list, also when idle watching does not run
        self.gui.points.refresh_bets()
        await self.websocket.start()
        # NOTE: watch task is explicitly restarted on each new run
        if self._watching_task is not None:
            self._watching_task.cancel()
        self._watching_task = (
            asyncio.create_task(self._watch_service.watch_loop()) if self.is_mining_time() else None
        )
        # Add default topics
        self.websocket.add_topics(
            [
                WebsocketTopic(
                    "User", "Drops", auth_state.user_id, self._message_handler_service.process_drops
                ),
                WebsocketTopic(
                    "User", "CommunityPoints", auth_state.user_id, self.idle_watch.process_points
                ),
                WebsocketTopic(
                    "User",
                    "Notifications",
                    auth_state.user_id,
                    self._message_handler_service.process_notifications,
                ),
            ]
        )
        # Replace and drain the previous account/run's schedule before starting.
        await self._stop_mining_schedule()
        self._schedule_task = asyncio.create_task(self._mining_schedule_loop())
        full_cleanup: bool = False
        channels: Final[OrderedDict[int, Channel]] = self.channels
        self.request_inventory_refresh()
        while True:
            self._activate_pending_inventory_refresh()
            self._activate_pending_games_update()
            if self._state not in (State.EXIT, State.IDLE) and not self.is_mining_time():
                # Defer queued work until reopening without reactivating its event.
                self.stop_watching()
                self.change_state(State.IDLE)
            if self._state is State.IDLE:
                if self.is_mining_time():
                    self.gui.status.update(_.t["gui"]["status"]["idle"])
                else:
                    self.gui.status.update(self._closed_status())
                self._idle_watch_step()
                # clear the flag and wait until it's set again
                self._state_change.clear()
            elif self._state is State.INVENTORY_FETCH:
                self._inventory_refresh_pending = False
                clear_cached_state = self._clear_cache_pending
                self._clear_cache_pending = False
                if clear_cached_state:
                    self._inventory_service.clear_cached_state()
                # ensure the websocket is running
                await self.websocket.start()
                try:
                    await self.fetch_inventory()
                except GQLException:
                    # The maintenance task retries shortly; keep any inventory we already have.
                    logger.warning("Inventory fetch failed; retrying in a few minutes")
                    # A failed refresh must not rerank a user's healthy channel.
                    # Leave selections, offline events and shutdown queued during the read alone.
                    if self._state is State.INVENTORY_FETCH:
                        current = self.watching_channel.get_with_default(None)
                        # Do not immediately issue claims or start discovery against the same
                        # failing service. An offline channel can fail over to a tracked one.
                        if (
                            self._inventory_loaded and self._reload_from_idle_watch
                            and not self.gui.has_channel_selection()
                            and not any(self.can_watch(channel) for channel in channels.values())
                        ):
                            # CHANNEL_SWITCH would end the chat, event topics and armed bets first
                            self.change_state(State.IDLE, idle_watch=True)
                        else:
                            self.change_state(State.CHANNEL_SWITCH if self._inventory_loaded else State.IDLE)
                        if (
                            self._inventory_loaded and current is not None
                            and self.can_keep_watching(current) and not self.gui.has_channel_selection()
                        ):
                            self._show_watching_status(current)
                            self._state_change.clear()
                else:
                    self._inventory_loaded = True
                    self.gui.set_games({campaign.game for campaign in self.inventory})
                    # Broadcast unwanted items (based on settings)
                    self.gui.broadcast_wanted_items()
                    # Save state on every inventory fetch
                    self.change_state(State.GAMES_UPDATE)
            elif self._state is State.GAMES_UPDATE:
                refresh_policy_ui = self._games_update_pending
                self._games_update_pending = False
                # claim drops from expired and active campaigns
                logger.info("Checking for claimable drops")
                logger.debug("Campaigns in inventory: %s", self.inventory)
                for campaign in self.inventory:
                    if not campaign.upcoming:
                        for drop in campaign.drops:
                            if drop.can_auto_claim and await drop.retry_claim():
                                refresh_policy_ui = True
                # figure out which games we want based on selected priorities
                self.wanted_games.clear()
                games_to_watch: list[str] = self.settings.games_to_watch
                next_hour: datetime = datetime.now(UTC) + MINING_LOOKAHEAD
                logger.info("games_to_watch: %s", games_to_watch)
                logger.info("priority_list_only: %s", self.settings.priority_list_only)
                logger.info(
                    "inventory has %d eligible campaigns",
                    sum(1 for c in self.inventory if c.eligible),
                )
                logger.debug("inventories: %s", self.inventory)

                # Log detailed game -> campaigns -> channels mapping
                if logger.isEnabledFor(logging.DEBUG):
                    self._output_campaign_mapping(next_hour)

                logger.info("Building wanted games list")
                # Build wanted_games list preserving selected priority order,
                # optionally appending all other eligible games as fallback.
                self.wanted_games = self._stream_selector.get_wanted_games(
                    self.settings, self.inventory, self.game_order
                )
                logger.info("Wanted games list built")
                self._campaign_alerts.schedule()

                if self.wanted_games:
                    logger.info(
                        "Wanted games: %s", ", ".join(game.name for game in self.wanted_games)
                    )
                else:
                    logger.warning(
                        "No wanted games found! games_to_watch=%s, eligible_campaigns=%d",
                        games_to_watch,
                        sum(
                            1 for c in self.inventory if c.eligible and c.can_earn_within(next_hour)
                        ),
                    )

                # Handle manual mode: check if manual game still has drops
                if self.is_manual_mode():
                    manual_has_drops = any(
                        campaign.can_earn_within(next_hour)
                        and campaign.game == self._manual_target_game
                        for campaign in self.inventory
                    )
                    if not manual_has_drops:
                        self.exit_manual_mode("All drops completed for manual game")
                    elif self._manual_target_game in self.wanted_games:
                        # Move manual game to front of wanted_games for priority
                        self.wanted_games.remove(self._manual_target_game)
                        self.wanted_games.insert(0, self._manual_target_game)
                        logger.info(
                            f"Manual mode: prioritizing game {self._manual_target_game.name}"
                        )

                if refresh_policy_ui:
                    self.gui.inv.refresh_campaigns(self.inventory)
                    self.gui.broadcast_wanted_items()

                full_cleanup = True
                self.restart_watching()
                self.change_state(State.CHANNELS_CLEANUP)
            elif self._state is State.CHANNELS_CLEANUP:
                self.gui.status.update(_.t["gui"]["status"]["cleanup"])
                if not self.wanted_games or full_cleanup:
                    # no games selected or we're doing full cleanup: remove everything
                    to_remove_channels: list[Channel] = list(channels.values())
                else:
                    # remove all channels that:
                    to_remove_channels = [
                        channel
                        for channel in channels.values()
                        if (
                            not channel.acl_based  # aren't ACL-based
                            and (
                                channel.offline  # and are offline
                                # or online but aren't streaming the game we want anymore
                                or (channel.game is None or channel.game not in self.wanted_games)
                            )
                        )
                    ]
                full_cleanup = False
                if to_remove_channels:
                    self._remove_channel_topics(to_remove_channels)
                    for channel in to_remove_channels:
                        del channels[channel.id]
                        # Don't remove from GUI - batch_update in CHANNELS_FETCH will handle it atomically
                    del to_remove_channels
                if self.wanted_games:
                    self.change_state(State.CHANNELS_FETCH)
                else:
                    # with no games available, we switch to IDLE after cleanup;
                    # CHANNELS_FETCH won't run, so clear the dashboard list here
                    self.gui.channels.clear()
                    self.print(
                        _.t["status"]["no_campaign"],
                        collapse_key="status.no_campaign",
                    )
                    self.change_state(State.IDLE, idle_watch=True)
            elif self._state is State.CHANNELS_FETCH:
                self.gui.status.update(_.t["gui"]["status"]["gathering"])
                # start with all current channels, keep them in memory for smooth update
                new_channels: set[Channel] = set(channels.values())
                channels.clear()
                # gather and add ACL channels from campaigns
                # NOTE: we consider only campaigns that can be progressed
                # NOTE: we use another set so that we can set them online separately
                no_acl: set[Game] = set()
                flagless: set[Game] = set()
                acl_channels: set[Channel] = set()
                next_hour = datetime.now(UTC) + MINING_LOOKAHEAD
                for campaign in self.inventory:
                    if campaign.game in self.wanted_games and campaign.can_earn_within(next_hour):
                        if campaign.allowed_channels:
                            acl_channels.update(campaign.allowed_channels)
                        elif isinstance(campaign, RewardCampaign):
                            flagless.add(campaign.game)
                        else:
                            # Only regular campaigns need the drops-enabled lookup.
                            no_acl.add(campaign.game)
                # remove all ACL channels that already exist from the other set
                acl_channels.difference_update(new_channels)
                # use the other set to set them online if possible
                try:
                    await self.bulk_check_online(acl_channels)
                except (RequestException, aiohttp.ClientError, TimeoutError):
                    # A scheduled campaign boundary can coincide with an inventory outage.
                    # Keep tracking these channels for later stream updates.
                    logger.warning("Campaign channel status is temporarily unavailable")
                # finally, add them as new channels
                new_channels.update(acl_channels)
                for game in no_acl:
                    # for every campaign without an ACL, for it's game,
                    # add a list of live channels with drops enabled
                    found = await self._discover_game_channels(game, drops_enabled=True)
                    # A channel kept from a fetch without the drops filter has the same
                    # broadcast: record that drops are enabled, keeping the old object.
                    kept = {channel: channel for channel in new_channels}
                    for channel in found:
                        old = kept.get(channel)
                        if (
                            old is not None and old._stream is not None
                            and old._stream == channel._stream and old._stream.game == game
                        ):
                            old._stream.drops_enabled = True
                    new_channels.update(found)
                for game in flagless:
                    # Reward campaigns progress on any live channel in the category. Added
                    # after the lookup above, so a drops-enabled Channel is kept (set.update
                    # leaves an equal existing element in place).
                    new_channels.update(await self._discover_game_channels(game, drops_enabled=False))
                # Optional: followed channels outside each game's top directory results.
                known_ids = {channel.id for channel in new_channels}
                if (watched := self.watching_channel.get_with_default(None)) is not None:
                    known_ids.add(watched.id)
                new_channels.update(await self._channel_service.get_followed_live_channels(known_ids))
                await self._channel_service.refresh_watched_channel(new_channels)
                # Filter account-specific bans before priority sorting and the tracking cap.
                retained_channels = [channel for channel in (
                    self.watching_channel.get_with_default(None), self._manual_target_channel,
                ) if channel is not None]
                unbanned_channels = await self._channel_service.filter_banned_channels(
                    new_channels, retained_channels=retained_channels,
                )
                banned_channels = [channel for channel in (
                    *new_channels, *retained_channels,
                ) if channel.banned]
                self._remove_channel_topics(set(banned_channels))
                for channel in banned_channels:
                    channel.remove()
                ordered_channels = self._channel_service.order_for_selection(unbanned_channels)
                watching_channel = self.watching_channel.get_with_default(None)
                # with two watch slots, room stays for the listed channels and their event topics
                room = min(MAX_CHANNELS, self.idle_watch.drop_channel_room())
                to_remove_channels = ordered_channels[room:]
                del ordered_channels[room:]
                if watching_channel is not None and ordered_channels:
                    # Keep the currently watched stream subscribed even when it
                    # falls below the cap. Do not promote it in the selection order.
                    for index, candidate in enumerate(to_remove_channels):
                        if candidate.id == watching_channel.id and self.can_keep_watching(candidate):
                            ordered_channels[-1], to_remove_channels[index] = candidate, ordered_channels[-1]
                            break
                if to_remove_channels:
                    # tracked channels and gui were cleared earlier, so no need to do it here
                    # just make sure to unsubscribe from their topics
                    self._remove_channel_topics(to_remove_channels)
                    del to_remove_channels
                # set our new channel list and update GUI in one batch
                for channel in ordered_channels:
                    channels[channel.id] = channel
                # Batch update GUI - prevents flickering from individual adds
                self.gui.channels.batch_update(ordered_channels)
                # subscribe to these channel's state updates
                self._add_channel_topics(channels.values())
                # websocket events reach the tracked object, so the manual target must use it
                if self._manual_target_channel is not None:
                    self._manual_target_channel = channels.get(
                        self._manual_target_channel.id, self._manual_target_channel
                    )
                # relink watching channel after cleanup
                # NOTE: this replaces 'self.watching_channel's internal value with the new object
                # Don't call stop_watching() here - let CHANNEL_SWITCH handle it to avoid clearing drop display
                if watching_channel is not None:
                    new_watching: Channel | None = channels.get(watching_channel.id)
                    if new_watching is not None and self.can_keep_watching(new_watching):
                        self.watch(new_watching, update_status=False)
                    # If channel not found, CHANNEL_SWITCH will handle selecting a new one
                    del new_watching
                # pre-display the active drop with a substracted minute
                for channel in channels.values():
                    # check if there's any channels we can watch first
                    if self.can_watch(channel):
                        if (active_campaign := self.get_active_campaign(channel)) is not None and (
                            active_drop := active_campaign.first_drop
                        ) is not None:
                            active_drop.display(countdown=False, subone=True)
                        break
                self.change_state(State.CHANNEL_SWITCH)
                del (
                    no_acl,
                    acl_channels,
                    new_channels,
                    unbanned_channels,
                    banned_channels,
                    retained_channels,
                    ordered_channels,
                    watching_channel,
                )
            elif self._state is State.CHANNEL_SWITCH:
                self.gui.status.update(_.t["gui"]["status"]["switching"])

                # Determine the best channel to watch
                new_watching: Channel | None = None  # type: ignore[no-redef]
                selected_channel: Channel | None = self.gui.channels.get_selection()
                watching_channel: Channel | None = self.watching_channel.get_with_default(None)  # type: ignore[no-redef]

                # Handle user selection
                if selected_channel is not None and self.can_watch(selected_channel):
                    # An explicit categoryless event pick must not keep the old game's lock.
                    if selected_channel.game is None:
                        self.clear_manual_mode("Selected channel has no category")
                    elif self.is_manual_mode() or (watching_channel and selected_channel.game != watching_channel.game):
                        self.enter_manual_mode(selected_channel)
                    self._channel_service.record_watch(selected_channel, picked=True)
                    new_watching = selected_channel
                # Handle manual mode
                elif self.is_manual_mode():
                    # Try to stay on manual target channel
                    if self._manual_target_channel and self.can_keep_watching(self._manual_target_channel):
                        new_watching = self._manual_target_channel
                    else:
                        # The streamer may have gone offline or changed games.
                        for channel in channels.values():
                            if self.can_keep_watching(channel):
                                new_watching = channel
                                break
                        # No channels available for manual game -> exit manual mode
                        if new_watching is None:
                            self.exit_manual_mode("No channels available for manual game")
                # Auto-select best channel based on priority, also right after manual mode ends
                if new_watching is None and not self.is_manual_mode():
                    ordered = self._channel_service.order_for_selection(channels.values())
                    for channel in ordered:
                        if self.can_watch(channel) and self.should_switch(channel):
                            new_watching = channel
                            break

                if new_watching is not None:
                    # Switch to new channel
                    self.watch(new_watching)
                    # Display the active drop for the new channel
                    if (active_campaign := self.get_active_campaign(new_watching)) is not None and (
                        active_drop := active_campaign.first_drop
                    ) is not None:
                        active_drop.display(countdown=False, subone=True)
                    self._state_change.clear()
                elif watching_channel is not None and self.can_keep_watching(watching_channel):
                    # Continue watching current channel
                    self._show_watching_status(watching_channel)
                    self._state_change.clear()
                else:
                    # No channels available to watch
                    self.print(_.t["status"]["no_channel"])
                    self.change_state(State.IDLE, idle_watch=True)
            elif self._state is State.EXIT:
                self.gui.status.update(_.t["gui"]["status"]["exiting"])
                # we've been requested to exit the application
                break
            # A request can arrive while a state performs asynchronous work or
            # after that state clears the event. Re-apply it before waiting so
            # the request cannot be overwritten by the state's normal transition.
            self._activate_pending_inventory_refresh()
            self._activate_pending_games_update()
            await self._state_change.wait()

    def _idle_watch_step(self) -> None:
        if self._idle_watch_allowed and self.idle_watch.allowed():
            self.idle_watch.enter()
            # a re-run of the IDLE branch just wrote "Idle" over "Idle watching <channel>"
            self.idle_watch.show_status()
        else:
            self.idle_watch.stop()
            self.stop_watching()

    def _show_watching_status(self, channel: Channel) -> None:
        if self.is_manual_mode() and self._manual_target_game:
            status_text = f"🎯 Manual Mode: Watching {channel.name} for {self._manual_target_game.name}"
        else:
            status_text = _.t["status"]["watching"].format(channel=channel.name)
        self.gui.status.update(status_text)

    def can_watch(self, channel: Channel) -> bool:
        """Delegate to WatchService."""
        return self.is_mining_time() and self._watch_service.can_watch(channel)

    def can_keep_watching(self, channel: Channel) -> bool:
        """Automatic retention must honor the selected game, unlike an explicit pick."""
        return (not self.is_manual_mode() or channel.game == self._manual_target_game) and self.can_watch(channel)

    def should_switch(self, channel: Channel) -> bool:
        """Keep live updates within manual targeting before automatic ranking."""
        if self.is_manual_mode():
            if channel.game != self._manual_target_game:
                return False
            watching = self.watching_channel.get_with_default(None)
            # Match CHANNEL_SWITCH: retain a valid manual stream, or fail over
            # within its game. The state machine owns exiting manual mode.
            return watching is None or not self.can_keep_watching(watching)
        return self._watch_service.should_switch(channel)

    def should_switch_on_channel_update(self, channel: Channel) -> bool:
        """Let an already-queued automatic pick rank fresh tracked-channel updates."""
        if (
            self._state is State.CHANNEL_SWITCH and self._state_change.is_set()
            and not self.is_manual_mode()
            and getattr(self.settings, "prefer_small_streamers", False) is True
            and self.channels.get(channel.id) is channel
        ):
            return False
        return self.should_switch(channel)

    def watch(self, channel: Channel, *, update_status: bool = True) -> None:
        """Delegate to WatchService."""
        if self.is_mining_time():
            # A silent relink during discovery is not a new selection.
            if (
                update_status and self.is_manual_mode()
                and channel != self._manual_target_channel and channel.game == self._manual_target_game
            ):
                self.enter_manual_mode(channel)
            self._watch_service.watch(channel, update_status=update_status)

    def stop_watching(self) -> None:
        """Delegate to WatchService."""
        self._watch_service.stop_watching()

    def restart_watching(self) -> None:
        """Delegate to WatchService."""
        self._watch_service.restart_watching()

    def is_manual_mode(self) -> bool:
        """Check if manual mode is currently active."""
        return self._manual_target_channel is not None and self._manual_target_game is not None

    def enter_manual_mode(self, channel: Channel) -> None:
        """
        Enter manual mode for the given channel's game.

        Args:
            channel: The channel that was manually selected by the user
        """
        if channel.game is None:
            logger.warning(f"Cannot enter manual mode: channel {channel.name} has no game")
            return

        self._manual_target_channel = channel
        self._manual_target_game = channel.game
        logger.info(f"Entered manual mode for game: {channel.game.name}, channel: {channel.name}")

        # Broadcast manual mode change to GUI
        self.gui.broadcast_manual_mode_change(self.get_manual_mode_info())

    def clear_manual_mode(self, reason: str = "") -> bool:
        """Clear manual targeting without changing the state machine.

        Returns whether manual mode or a protected channel pick was active.
        """
        picked = self._channel_service.picked_channel_id is not None
        self._channel_service.picked_channel_id = None
        if self._manual_target_channel is None and self._manual_target_game is None:
            return picked

        game_name = self._manual_target_game.name if self._manual_target_game else "Unknown"
        logger.info(
            f"Clearing manual mode for game: {game_name}. Reason: {reason or 'User requested'}"
        )

        self._manual_target_channel = None
        self._manual_target_game = None
        self.gui.broadcast_manual_mode_change(self.get_manual_mode_info())
        return True

    def exit_manual_mode(self, reason: str = "") -> None:
        """
        Exit manual mode and return to automatic channel selection.

        Args:
            reason: Optional reason for exiting manual mode (for logging)
        """
        if not self.clear_manual_mode(reason):
            return

        # Trigger channel switch to select new channel automatically
        self.change_state(State.CHANNEL_SWITCH)

    def get_manual_mode_info(self) -> dict[str, Any]:
        """
        Get current manual mode status information.

        Returns:
            Dictionary with manual mode status including active state and game name
        """
        if self.is_manual_mode():
            return {
                "active": True,
                "game_name": self._manual_target_game.name if self._manual_target_game else "",
                "channel_name": self._manual_target_channel.name
                if self._manual_target_channel
                else "",
            }
        return {"active": False}

    def on_channel_update(
        self, channel: Channel, stream_before: Stream | None, stream_after: Stream | None
    ) -> None:
        """Delegate to MessageHandlerService."""
        self._message_handler_service.on_channel_update(channel, stream_before, stream_after)

    async def get_auth(self) -> _AuthState:
        """Get authentication state (validates token if needed)."""
        await self._auth_state.validate()
        return self._auth_state

    @overload
    async def gql_request(self, ops: GQLRequest) -> JsonType: ...

    @overload
    async def gql_request(self, ops: list[GQLRequest]) -> list[JsonType]: ...

    async def gql_request(self, ops: GQLRequest | list[GQLRequest]) -> JsonType | list[JsonType]:
        """
        Execute GraphQL request(s).

        Delegates to GQLClient for execution.
        """
        self._ensure_api_clients()
        assert self._gql_client is not None
        return await self._gql_client.request(ops)

    async def fetch_campaigns(
        self, campaigns_chunk: list[tuple[str, JsonType]]
    ) -> dict[str, JsonType]:
        """Delegate to InventoryService."""
        return await self._inventory_service.fetch_campaigns(campaigns_chunk)

    async def fetch_inventory(self) -> None:
        """Delegate to InventoryService."""
        await self._inventory_service.fetch_inventory()

    def get_active_campaign(self, channel: Channel | None = None) -> DropsCampaign | None:
        """Delegate to InventoryService."""
        return self._inventory_service.get_active_campaign(channel)

    async def get_live_streams(
        self, game: Game, *, limit: int = 20, drops_enabled: bool = True
    ) -> list[Channel]:
        """Delegate to ChannelService."""
        return await self._channel_service.get_live_streams(
            game, limit=limit, drops_enabled=drops_enabled
        )

    async def _discover_game_channels(self, game: Game, *, drops_enabled: bool) -> list[Channel]:
        """Isolate one failed game directory lookup from the rest of discovery."""
        try:
            lookup = self.get_live_streams(game, drops_enabled=drops_enabled)
            if drops_enabled:
                return await lookup
            return await asyncio.wait_for(lookup, timeout=REWARD_DIRECTORY_TIMEOUT)
        except ExitRequest:
            raise
        except REWARD_ERRORS as exc:
            logger.warning("Channel directory for %r is unavailable (%s)", game.name, type(exc).__name__)
            return []

    async def bulk_check_online(self, channels: abc.Iterable[Channel]):
        """Delegate to ChannelService."""
        await self._channel_service.bulk_check_online(channels)

    def _filter_wanted_campaigns(self, next_hour: datetime) -> list[Game]:
        """
        Filter campaigns to find wanted games based on settings and benefits.
        """
        wanted_games: list[Game] = []
        games_to_watch: list[str] = self.settings.games_to_watch
        mining_benefits: dict[str, bool] = self.settings.mining_benefits

        for game_name in games_to_watch:
            game_name_lower: str = game_name.lower()
            for campaign in self.inventory:
                game: Game = campaign.game
                if (
                    game.name.lower() == game_name_lower
                    and game not in wanted_games
                    and campaign.can_earn_within(next_hour)
                    and campaign.has_wanted_unclaimed_benefits(mining_benefits)
                ):
                    wanted_games.append(game)
                    break
        return wanted_games

    def _output_campaign_mapping(self, next_hour: datetime) -> None:
        logger.info("=== Active Campaigns Mapping ===")
        from collections import defaultdict

        game_campaign_map: dict[str, list[tuple[DropsCampaign, list[str]]]] = defaultdict(list)
        for campaign in self.inventory:
            if campaign.eligible and not campaign.mining_finished:
                logger.info("eligible Campaign: %s - %s", campaign.name, campaign.game.name)
            if campaign.can_earn_within(next_hour):
                channel_names = []
                if campaign.allowed_channels:
                    channel_names = [ch.name for ch in campaign.allowed_channels]
                else:
                    channel_names = ["<directory>"]
                game_campaign_map[campaign.game.name].append((campaign, channel_names))
        for game_name in sorted(game_campaign_map.keys()):
            logger.debug(f"Game: {game_name}")
            for campaign, channel_list in game_campaign_map[game_name]:
                status_info = f"{'ACTIVE' if campaign.active else 'UPCOMING'}"
                ends_info = campaign.ends_at.astimezone().strftime("%Y-%m-%d %H:%M")
                channel_info = (
                    f"{len(channel_list)} channels"
                    if channel_list[0] != "<directory>"
                    else "directory"
                )
                logger.debug(f"  └─ Campaign: {campaign.name} [{status_info}] (ends: {ends_info})")
                logger.debug(f"     Channels: {channel_info}")
                if channel_list[0] != "<directory>" and len(channel_list) <= 10:
                    logger.debug(f"     └─ {', '.join(channel_list)}")
                elif channel_list[0] != "<directory>":
                    logger.debug(
                        f"     └─ {', '.join(channel_list[:10])} ... (+{len(channel_list) - 10} more)"
                    )
        logger.info("=== End Campaigns Mapping ===")
