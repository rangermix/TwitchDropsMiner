from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

import socketio
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import (
    BaseModel,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    ValidationInfo,
    field_validator,
)

from src.config.paths import DATA_DIR
from src.config.reward_priority import RewardPriority
from src.config.settings import (
    CONNECTION_QUALITY_RANGE,
    REFRESH_INTERVAL_MINUTES_RANGE,
    ChannelOptionSettings,
    IdleChannelSettings,
    InventoryFilterSettings,
    MiningHoursSettings,
    PointsSettings,
)
from src.services.follow_import import FollowImporter, FollowImportError
from src.services.game_order import TemporaryGameOrder
from src.version import __version__
from src.web.auth import AuthAPI, AuthMiddleware, AuthSocketServer, WebAuth
from src.web.diagnostics_api import DiagnosticsAPI
from src.web.helper_api import HelperAPI
from src.web.session_api import SessionAPI
from src.web.session_viewer import SessionViewer


if TYPE_CHECKING:
    from socket import socket

    from src.core.client import Twitch
    from src.web.gui_manager import WebGUIManager


logger = logging.getLogger("TwitchDrops")

# Create FastAPI app
app = FastAPI(title="Twitch Drops Miner Web", version=__version__)

web_auth = WebAuth(DATA_DIR / "web_auth.json", public_base_url=os.environ.get("PUBLIC_BASE_URL", ""),
                   allowed_hosts=os.environ.get("ALLOWED_HOSTS", ""))
sio = AuthSocketServer(web_auth)
app.include_router(AuthAPI(web_auth, sio).router)
app.add_middleware(AuthMiddleware, auth=web_auth)
# The outer guard covers Engine.IO polling and WebSocket upgrades too.
socket_app = AuthMiddleware(socketio.ASGIApp(sio, app), web_auth)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    if request.url.path.startswith(("/api/auth/", "/api/diagnostics", "/api/settings", "/api/wanted-order",
                                     "/api/points/")):
        return JSONResponse({"detail": "invalid_request"}, status_code=422)
    return await request_validation_exception_handler(request, exc)

# Global references (set by main.py)
gui_manager: WebGUIManager | None = None
twitch_client: Twitch | None = None
_server_instance: uvicorn.Server | None = None

session_api = SessionAPI(web_auth, lambda: twitch_client)
app.include_router(session_api.router)
helper_api = HelperAPI(web_auth, lambda: twitch_client)
app.include_router(helper_api.router)
app.include_router(DiagnosticsAPI(lambda: twitch_client).router)


def set_managers(gui: WebGUIManager, twitch: Twitch):
    """Called by main.py to set up references"""
    global gui_manager, twitch_client
    gui_manager = gui
    twitch_client = twitch
    gui.set_socketio(sio)


# Pydantic models for API
class ChannelSelectRequest(BaseModel):
    channel_id: int


class SettingsUpdate(BaseModel):
    allow_unlinked_campaigns: StrictBool | None = None
    auto_claim: dict | None = None
    games_to_watch: list[str] | None = None
    drop_name_blacklist: list[str] | None = None
    dark_mode: bool | None = None
    language: str | None = None
    priority_list_only: bool | None = None
    prefer_followed_channels: StrictBool | None = None
    prefer_small_streamers: StrictBool | None = None
    reward_priority: list[str] | None = None
    idle_channels: list[str] | None = None
    idle_channel_options: dict | None = None
    claim_channel_points: StrictBool | None = None
    share_watch_streaks: StrictBool | None = None
    idle_priority: str | None = None
    idle_streak_first: StrictBool | None = None
    streak_recovery: StrictBool | None = None
    follow_raids: StrictBool | None = None
    predictions_enabled: StrictBool | None = None
    prediction_strategy: str | None = None
    prediction_percent: StrictInt | None = None
    prediction_max_points: StrictInt | None = None
    prediction_max_pool_percent: StrictInt | None = None
    prediction_min_balance: StrictInt | None = None
    prediction_min_voters: StrictInt | None = None
    prediction_min_odds: StrictInt | StrictFloat | None = None
    prediction_timing: str | None = None
    prediction_delay_seconds: StrictInt | None = None
    prediction_timer_percent: StrictInt | None = None
    prediction_fixed_option: StrictInt | None = None
    claim_moments: StrictBool | None = None
    join_chat: StrictBool | None = None
    watch_slots: StrictInt | None = None
    proxy: str | None = None
    connection_quality: StrictInt | None = Field(
        default=None, ge=CONNECTION_QUALITY_RANGE[0], le=CONNECTION_QUALITY_RANGE[1]
    )
    minimum_refresh_interval_minutes: StrictInt | None = Field(
        default=None, ge=REFRESH_INTERVAL_MINUTES_RANGE[0], le=REFRESH_INTERVAL_MINUTES_RANGE[1]
    )
    discord_webhook_url: str | None = None
    discord_remove_webhook: StrictBool | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    inventory_filters: dict | None = None
    inventory_list_view: bool | None = None
    mining_benefits: dict[str, bool] | None = None
    mining_hours: dict | None = None
    notification_events: dict[str, StrictBool] | None = None

    @field_validator("reward_priority")
    @classmethod
    def validate_reward_priority(cls, value: list[str] | None) -> list[str] | None:
        return RewardPriority.normalize(value) if value is not None else None

    @field_validator("idle_channels")
    @classmethod
    def validate_idle_channels(cls, value: list[str] | None) -> list[str] | None:
        return IdleChannelSettings.normalize(value) if value is not None else None

    @field_validator("idle_channel_options")
    @classmethod
    def validate_idle_channel_options(cls, value: dict | None) -> dict | None:
        return ChannelOptionSettings.normalize(value) if value is not None else None

    @field_validator(*PointsSettings.KEYS)
    @classmethod
    def validate_points_option(cls, value: object, info: ValidationInfo) -> object:
        # field validators always run with a field name
        return PointsSettings.normalize(str(info.field_name), value) if value is not None else None

    @field_validator("mining_hours")
    @classmethod
    def validate_mining_hours(cls, value: dict | None) -> dict | None:
        return MiningHoursSettings.normalize(value) if value is not None else None

    @field_validator("inventory_filters")
    @classmethod
    def validate_link_status(cls, value: dict | None) -> dict | None:
        return InventoryFilterSettings.validate_update(value) if value is not None else None


class WantedOrderRequest(BaseModel):
    games: list[str]

    @field_validator("games")
    @classmethod
    def validate_games(cls, value: list[str]) -> list[str]:
        return TemporaryGameOrder.normalize(value)


class PauseRequest(BaseModel):
    paused: StrictBool
    duration: Literal["10m", "1h", "tomorrow"] | None = None


class PointsPauseRequest(BaseModel):
    paused: StrictBool


class ProxyVerifyRequest(BaseModel):
    proxy: str


class DiscordTestRequest(BaseModel):
    discord_webhook_url: str = ""


class TelegramTestRequest(BaseModel):
    telegram_bot_token: str
    telegram_chat_id: str


# ==================== REST API Endpoints ====================


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    """Serve the main web interface"""
    # Web files are in project_root/web/, we're in project_root/src/web/
    web_dir = Path(__file__).parent.parent.parent / "web"
    index_file = web_dir / "index.html"
    logger.debug(
        f"Looking for web files: __file__={__file__}, web_dir={web_dir}, index_file={index_file}, exists={index_file.exists()}"
    )
    if index_file.exists():
        content = index_file.read_text(encoding="utf-8").replace("__APP_VERSION__", __version__)
        return HTMLResponse(content=content, headers={"Cache-Control": "no-cache"})
    return HTMLResponse(
        content=f"<h1>Twitch Drops Miner</h1><p>Web interface files not found. Please check installation.</p><p>Debug: Looking for {index_file}</p>",
        status_code=500,
    )


@app.get("/api/status")
async def get_status():
    """Get current application status"""
    if not gui_manager or not twitch_client:
        raise HTTPException(status_code=503, detail="GUI not initialized")

    return {
        "status": gui_manager.status.get(),
        "login": gui_manager.login.get_status(),
        "manual_mode": twitch_client.get_manual_mode_info(),
        "pause": twitch_client.pause_info(),
    }


@app.get("/api/channels")
async def get_channels():
    """Get list of tracked channels"""
    if not gui_manager:
        raise HTTPException(status_code=503, detail="GUI not initialized")

    return {"channels": gui_manager.channels.get_channels()}


@app.post("/api/channels/select")
async def select_channel(request: ChannelSelectRequest):
    """Select a channel to watch"""
    if not gui_manager or not twitch_client:
        raise HTTPException(status_code=503, detail="GUI not initialized")

    # Validate channel exists
    channel = twitch_client.channels.get(request.channel_id)
    if not channel:
        raise HTTPException(status_code=404, detail="Channel not found")

    # Validate channel has a game
    if not channel.game:
        raise HTTPException(status_code=400, detail="Channel is not playing any game")

    # Warn if channel has no drops (shouldn't happen if GUI is filtering correctly)
    if not any(campaign.can_earn(channel) for campaign in twitch_client.inventory):
        logger.warning(f"User selected channel {channel.name} but it has no available drops")

    gui_manager.select_channel(request.channel_id)

    # Trigger channel switch to apply the selection
    from src.config import State

    twitch_client.change_state(State.CHANNEL_SWITCH)

    return {"success": True}


@app.get("/api/campaigns")
async def get_campaigns():
    """Get campaign inventory"""
    if not gui_manager:
        raise HTTPException(status_code=503, detail="GUI not initialized")

    return {"campaigns": gui_manager.inv.get_campaigns()}


@app.get("/api/console")
async def get_console_history():
    """Get console output history"""
    if not gui_manager:
        raise HTTPException(status_code=503, detail="GUI not initialized")

    return {"lines": gui_manager.output.get_history()}


@app.get("/api/settings")
async def get_settings():
    """Get current settings"""
    if not gui_manager:
        raise HTTPException(status_code=503, detail="GUI not initialized")

    return gui_manager.settings.get_settings()


@app.get("/api/languages")
async def get_languages():
    """Get available languages"""
    if not gui_manager:
        raise HTTPException(status_code=503, detail="GUI not initialized")

    return gui_manager.settings.get_languages()


@app.get("/api/translations")
async def get_translations():
    """Get translations for current language"""
    from src.i18n.translator import _

    # Return the full Translation object
    return _.t


@app.post("/api/settings")
async def update_settings(settings: SettingsUpdate):
    """Update application settings"""
    if not gui_manager:
        raise HTTPException(status_code=503, detail="GUI not initialized")

    settings_dict = settings.model_dump(exclude_unset=True)
    try:
        updated_settings = gui_manager.settings.update_settings(settings_dict)
    except ValueError:
        raise HTTPException(status_code=422, detail="invalid_settings") from None
    except Exception:
        raise HTTPException(status_code=500, detail="settings_save_failed") from None
    return {"success": True, "settings": updated_settings}


@app.post("/api/settings/verify-proxy")
async def verify_proxy(request: ProxyVerifyRequest):
    """Verify proxy connectivity"""
    import time

    import aiohttp

    proxy_url = request.proxy.strip()
    if gui_manager is not None:
        try:
            proxy_url = gui_manager.settings.resolve_proxy(proxy_url)
        except ValueError:
            return {"success": False, "message": "Re-enter the proxy password"}
    if not proxy_url:
        return {"success": False, "message": "Proxy URL is empty"}
    # Report a URL that server renewal rejects (e.g. SOCKS with a password) instead of testing it.
    from src.auth.server_renewal import BrowserProxy
    from src.auth.session_bundle import SessionError
    from src.utils import proxy_connector, request_proxy

    try:
        BrowserProxy.from_setting(proxy_url)
    except SessionError:
        return {
            "success": False,
            "message": "Use one http:// or https:// proxy URL (host and optional port, no path), "
            "or socks5:// or socks5h:// with a port and no user name or password; "
            "percent-encode special characters in the user name and password",
        }

    try:
        start_time = time.time()
        # Test connection to Twitch
        async with (
            aiohttp.ClientSession(connector=proxy_connector(proxy_url)) as session,
            session.get(
                "https://www.twitch.tv", proxy=request_proxy(proxy_url), timeout=aiohttp.ClientTimeout(total=10)
            ) as response,
        ):
            if twitch_client is not None:
                twitch_client.diagnostics.record_http("GET", "https://www.twitch.tv", response.status)
            # Just checking if we can connect and get a response
            if response.status < 500:
                latency = round((time.time() - start_time) * 1000)
                return {
                    "success": True,
                    "message": f"Connected! ({latency}ms)",
                    "latency": latency,
                }
            else:
                return {
                    "success": False,
                    "message": f"Proxy reachable but returned {response.status}",
                }
    except Exception as e:
        if twitch_client is not None:
            twitch_client.diagnostics.record("twitch_page", outcome="timeout" if isinstance(e, TimeoutError) else "connection")
        # Exception text can reveal internal hosts and ports; keep the reply fixed.
        return {"success": False, "message": "Connection failed"}


@app.post("/api/settings/test-discord")
async def test_discord(request: DiscordTestRequest):
    """Test a supplied or saved webhook without persisting or exposing its token."""
    from src.services.discord_service import DiscordNotifier
    from src.web.managers.settings import DISCORD_WEBHOOK_MASK

    if gui_manager is None:
        raise HTTPException(status_code=503, detail="not_initialized")
    webhook_url = request.discord_webhook_url.strip()
    if not webhook_url or webhook_url == DISCORD_WEBHOOK_MASK:
        webhook_url = gui_manager.settings._settings.discord_webhook_url
    if not DiscordNotifier.is_valid_webhook(webhook_url):
        return {"success": False, "error": "invalid_discord_webhook"}
    try:
        result = await DiscordNotifier(
            webhook_url, diagnostics=getattr(twitch_client, "diagnostics", None)
        ).test_connection()
        return {"success": result}
    except Exception:
        return {"success": False, "error": "discord_connection_failed"}


@app.post("/api/settings/test-telegram")
async def test_telegram(request: TelegramTestRequest):
    """Test Telegram bot connection"""
    # Ensure project root is on sys.path so `src` package can be imported
    import sys
    from pathlib import Path

    project_root = Path(__file__).parent.parent.parent
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from src.services.telegram_service import TelegramNotifier
    from src.web.managers.settings import TELEGRAM_TOKEN_MASK

    # Never trust a masked/empty token from the client: fall back to the
    # stored credential so tests work without echoing the secret back.
    bot_token = (request.telegram_bot_token or "").strip()
    chat_id = (request.telegram_chat_id or "").strip()
    if gui_manager is not None:
        stored_settings = getattr(gui_manager.settings, "_settings", None)
        if not bot_token or bot_token == TELEGRAM_TOKEN_MASK:
            bot_token = str(getattr(stored_settings, "telegram_bot_token", "") or "").strip()
        if not chat_id:
            chat_id = str(getattr(stored_settings, "telegram_chat_id", "") or "").strip()

    if not bot_token or not chat_id:
        return {"success": False, "message": "Bot token and chat ID are required"}

    try:
        notifier = TelegramNotifier(bot_token, chat_id, diagnostics=getattr(twitch_client, "diagnostics", None))
        result = await notifier.test_connection()

        if result:
            return {
                "success": True,
                "message": "✓ Telegram connection successful! You will receive drop notifications."
            }
        else:
            return {
                "success": False,
                "message": "Failed to connect to Telegram. Please check your bot token and chat ID."
            }
    except Exception:
        # Exception text can contain the bot API URL, which embeds the token.
        return {"success": False, "message": "Telegram connection failed."}


@app.get("/api/version")
async def get_version():
    """Get current application version and check for updates"""
    from src.services.release_service import ReleaseService

    release = await ReleaseService.fetch_latest(
        twitch_client.diagnostics if twitch_client is not None else None
    )
    return {
        "current_version": __version__,
        "latest_version": release.version if release else None,
        "update_available": release is not None and ReleaseService.is_newer(release.version),
        "download_url": release.url if release else ReleaseService.RELEASES_URL,
    }


@app.post("/api/reload")
async def trigger_reload():
    """Fetch fresh campaign and inventory data."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    if not twitch_client.request_inventory_refresh():
        raise HTTPException(status_code=409, detail="Twitch client is shutting down")
    return {"success": True}


@app.post("/api/cache/clear")
async def clear_all_cache():
    """Clear local derived miner state and fetch fresh Twitch data."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    if not twitch_client.request_inventory_refresh(clear_cache=True):
        raise HTTPException(status_code=409, detail="Twitch client is shutting down")
    return {"success": True}


@app.get("/api/history")
async def get_history(game: str | None = None, since: str | None = None, limit: int | None = None):
    """Get claimed drop history with optional filters."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    since_dt = _parse_history_since(since)
    limit = min(limit, 5000) if limit else None
    entries = twitch_client.drop_history.get_entries(
        game=game or None, since=since_dt, limit=limit
    )
    return {"total": twitch_client.drop_history.total_count, "entries": entries}


@app.get("/api/history/export.csv")
async def export_history_csv(game: str | None = None, since: str | None = None):
    """Export claimed drop history as CSV (UTF-8 BOM for Excel)."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    since_dt = _parse_history_since(since)
    csv_content = twitch_client.drop_history.to_csv(game=game or None, since=since_dt)
    filename = "drop_history.csv" if not game else f"drop_history_{game}.csv"
    return PlainTextResponse(
        content="\ufeff" + csv_content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": (
                'attachment; filename="drop_history.csv"; '
                f"filename*=UTF-8''{quote(filename, safe='')}"
            )
        },
    )


@app.get("/api/history/stats")
async def get_history_stats():
    """Get aggregated drop history statistics."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    return {
        "total_drops": twitch_client.drop_history.total_count,
        "by_game": twitch_client.drop_history.stats_by_game(),
        "by_month": twitch_client.drop_history.stats_by_month(),
    }


@app.delete("/api/history")
async def clear_history():
    """Delete all claimed drop history."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    if not twitch_client.drop_history.clear():
        raise HTTPException(status_code=500, detail="history_not_saved")
    return {"success": True}


def _parse_history_since(since: str | None) -> datetime | None:
    """Parse the 'since' query parameter (ISO date/date-time) into a UTC datetime."""
    if not since:
        return None
    try:
        # Accept both a bare date (YYYY-MM-DD) and a full ISO timestamp
        parsed = datetime.fromisoformat(since)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    except (ValueError, TypeError):
        return None


@app.post("/api/close")
async def trigger_close():
    """Trigger application shutdown"""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    twitch_client.close()
    return {"success": True}


@app.post("/api/pause")
async def update_paused(request: PauseRequest):
    """Pause mining for a duration or until resumed; a restart always resumes."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    twitch_client.set_paused(request.paused, request.duration)
    return {"success": True, **twitch_client.pause_info()}


@app.post("/api/points/pause")
async def update_points_paused(request: PointsPauseRequest):
    """Pause or resume idle watching and its channel points actions until resumed or restarted."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    twitch_client.idle_watch.set_points_paused(request.paused)
    return {"success": True, "paused": twitch_client.idle_watch.points_paused}


@app.post("/api/points/import-follows")
async def import_follows():
    """Append the channels the account follows to the idle list, up to the cap of 20."""
    if not twitch_client or not gui_manager:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")
    if twitch_client.logged_in_user_id() is None:
        raise HTTPException(status_code=409, detail="not_logged_in")

    importer = FollowImporter(twitch_client)
    try:
        followed = await importer.fetch()
    except FollowImportError:
        raise HTTPException(status_code=502, detail="follows_unavailable") from None
    # merged after the reads: the list may have changed while they ran
    current = list(twitch_client.settings.idle_channels)
    merged, counts = importer.merge(current, followed)
    if merged != current:
        try:
            gui_manager.settings.update_settings({"idle_channels": merged})
        except Exception:
            raise HTTPException(status_code=500, detail="settings_save_failed") from None
    logger.info(
        "Followed channels import: %d added, %d already listed, %d over the limit",
        counts["added"], counts["already_listed"], counts["over_limit"],
    )
    return {"success": True, **counts}


@app.post("/api/wanted-order")
async def update_wanted_order(request: WantedOrderRequest):
    """Temporarily reorder queued games until restart; an empty list restores the default."""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    twitch_client.set_game_order(request.games)
    return {"success": True, **twitch_client.game_order.info()}


@app.post("/api/mode/exit-manual")
async def exit_manual_mode():
    """Exit manual mode and return to automatic channel selection"""
    if not twitch_client:
        raise HTTPException(status_code=503, detail="Twitch client not initialized")

    if not twitch_client.is_manual_mode():
        return {"success": False, "message": "Not in manual mode"}

    twitch_client.exit_manual_mode("User requested")
    return {"success": True}


# ==================== Socket.IO Events ====================


@sio.event
async def connect(sid, environ):
    """Client connected"""
    if not sio.register(sid, environ["asgi.scope"]):
        return False
    logger.info(f"Web client connected: {sid}")

    # Send initial state to new client
    if gui_manager and twitch_client:
        await sio.emit(
            "initial_state",
            {
                "status": gui_manager.status.get(),
                "channels": gui_manager.channels.get_channels(),
                "campaigns": gui_manager.inv.get_campaigns(),
                "console": gui_manager.output.get_history(),
                "settings": gui_manager.settings.get_settings(),
                "login": gui_manager.login.get_status(),
                "manual_mode": twitch_client.get_manual_mode_info(),
                "pause": twitch_client.pause_info(),
                "current_drop": gui_manager.progress.get_current_drop(),
                "wanted_items": gui_manager.get_wanted_game_tree(),
                "game_order": twitch_client.game_order.info(),
                "points": gui_manager.points.get_initial(),
            },
            room=sid,
        )


@sio.event
async def disconnect(sid):
    """Client disconnected"""
    sio.forget(sid)
    logger.info(f"Web client disconnected: {sid}")


@sio.event
async def request_login(sid):
    """Client requested login form submission"""
    if not await sio.authorize(sid):
        return
    logger.info(f"Login request from client: {sid}")
    # The actual login data comes via REST API


@sio.event
async def request_reload(sid):
    """Client requested application reload"""
    if not await sio.authorize(sid):
        return
    if twitch_client:
        twitch_client.request_inventory_refresh()


@sio.event
async def get_wanted_items(sid):
    """Client requested wanted items list"""
    if not await sio.authorize(sid):
        return
    if gui_manager:
        await sio.emit("wanted_items_update", gui_manager.get_wanted_game_tree(), to=sid)


# Mount static files (CSS, JS, images)
# Web files are in project_root/web/, we're in project_root/src/web/
web_dir = Path(__file__).parent.parent.parent / "web"
novnc_dir = Path("/usr/share/novnc")
app.add_api_route("/session-viewer", SessionViewer(novnc_dir).page, methods=["GET"])
if novnc_dir.exists():
    app.mount(SessionViewer.ASSET_PATH, StaticFiles(directory=novnc_dir), name="novnc-login")
    app.mount("/static/novnc", StaticFiles(directory=novnc_dir), name="novnc")
if web_dir.exists():
    static_dir = web_dir / "static"
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=static_dir), name="static")


class DashboardServer(uvicorn.Server):
    async def shutdown(self, sockets: list[socket] | None = None) -> None:
        # Both a signal and a client exit can end Uvicorn's poll just as the
        # miner queues its last console lines. Keep connections open briefly.
        try:
            if not self.force_exit:
                await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            # The miner's shutdown deadline has elapsed. Skip further draining.
            self.force_exit = True
            raise
        finally:
            await super().shutdown(sockets=sockets)


async def run_server(host: str = "0.0.0.0", port: int = 8080):
    """Run the dashboard until the miner or a signal requests shutdown."""
    global _server_instance

    config = uvicorn.Config(socket_app, host=host, port=port, log_level="info", access_log=False)
    server = DashboardServer(config)
    _server_instance = server
    try:
        await server.serve()
    finally:
        _server_instance = None


async def shutdown_server():
    """Request dashboard shutdown. The caller awaits the server task."""
    if _server_instance is not None:
        logger.info("Setting server.should_exit = True")
        _server_instance.should_exit = True


if __name__ == "__main__":
    # For standalone testing
    asyncio.run(run_server())
