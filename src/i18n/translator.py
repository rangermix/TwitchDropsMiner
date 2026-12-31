from __future__ import annotations

import json
import logging
from typing import TypedDict, cast

from src.config import DEFAULT_LANG, LANG_PATH


class StatusMessages(TypedDict):
    terminated: str
    watching: str
    idle_watching: str
    idle_watching_points: str
    mining_resumed: str
    goes_online: str
    goes_offline: str
    claimed_drop: str
    no_channel: str
    no_campaign: str


class LoginStatus(TypedDict):
    logged_in: str
    logged_out: str
    logging_in: str
    required: str
    waiting_auth: str


class LoginMessages(TypedDict):
    error_code: str
    unexpected_content: str
    email_code_required: str
    twofa_code_required: str
    incorrect_login_pass: str
    incorrect_email_code: str
    incorrect_twofa_code: str
    headless_renewal: str
    status: LoginStatus


class ErrorMessages(TypedDict):
    captcha: str
    no_connection: str
    site_down: str


class GUIStatus(TypedDict):
    name: str
    idle: str
    ready: str
    exiting: str
    terminated: str
    cleanup: str
    gathering: str
    switching: str
    fetching_inventory: str
    fetching_campaigns: str
    adding_campaigns: str
    paused: str
    pause: str
    resume: str
    paused_until: str
    pause_10m: str
    pause_1h: str
    pause_tomorrow: str
    pause_indefinite: str
    pause_error: str
    outside_hours: str


class GUITabs(TypedDict):
    history: str
    main: str
    inventory: str
    settings: str
    help: str
    points: str


class GUIBrowserLogin(TypedDict):
    token_title: str
    token_help: str
    token_label: str
    token_send: str
    clipboard_title: str
    clipboard_help: str
    clipboard_label: str
    clipboard_send: str
    title: str
    instructions: str
    finish: str
    retry: str
    starting: str
    sign_in: str
    verifying: str
    error: str
    unavailable: str
    viewer_closed: str
    logout: str
    logout_help: str
    logout_confirm: str
    logout_failed: str
    action_failed: str
    renewal_ready: str
    renewal_retry: str
    helper_title: str
    helper_help: str
    helper_downloads: str
    helper_builds_note: str
    helper_cancel: str
    helper_instructions: str
    helper_access_help: str
    helper_url: str
    helper_waiting: str
    helper_connected: str
    helper_verifying: str
    helper_error: str
    helper_expired: str
    helper_windows: str
    helper_linux: str
    helper_macos_arm: str
    helper_macos_intel: str


class GUILoginForm(TypedDict):
    name: str
    user_id_label: str


class GUIWebsocket(TypedDict):
    name: str
    websocket: str
    initializing: str
    connected: str
    disconnected: str
    connecting: str
    disconnecting: str
    reconnecting: str


class GUIProgress(TypedDict):
    name: str
    drop: str
    game: str
    campaign: str
    remaining: str
    drop_progress: str
    campaign_progress: str
    no_drop: str
    return_to_auto: str
    manual_mode_info: str


class GUIChannels(TypedDict):
    name: str
    now_watching: str
    show_preview: str
    hide_preview: str
    preview_off: str
    preview_help: str
    online: str
    pending: str
    offline: str
    no_channels: str
    no_channels_for_games: str
    channel_count: str
    channel_count_plural: str
    viewers: str


class GUIFooter(TypedDict):
    version: str
    loading: str
    update_available: str


class GUIBadgeItem(TypedDict):
    title: str


class GUIBadges(TypedDict):
    manual: GUIBadgeItem
    auto: GUIBadgeItem
    proxy: GUIBadgeItem


class GUIWanted(TypedDict):
    name: str
    none: str
    drag_hint: str
    temporary: str
    reset: str
    save_error: str
    order_info: str
    order_mining_list: str
    order_reward_types: str
    order_fallback: str
    order_temporary: str


class GUIInvFilters(TypedDict):
    account_link: str
    status_heading: str
    rewards_heading: str
    all: str
    linked: str
    active: str
    not_linked: str
    upcoming: str
    expired: str
    finished: str
    item: str
    badge: str
    emote: str
    other: str
    clear: str
    search_placeholder: str


class GUIInvStatus(TypedDict):
    active: str
    expired: str
    upcoming: str
    claimed: str
    ignored: str
    skipped: str


class GUIInventory(TypedDict):
    add_game: str
    adding_game: str
    add_game_error: str
    link_account: str
    card_view: str
    list_view: str
    no_campaigns: str
    no_matching_campaigns: str
    status: GUIInvStatus
    starts: str
    ends: str
    claimed_drops: str
    ignored_drops: str
    skipped_drops: str
    ignored_keyword_reason: str
    ignored_precondition_reason: str
    skipped_branch_reason: str
    reward_grants: str
    filters: GUIInvFilters


class GUISettingsGeneral(TypedDict):
    name: str
    dark_mode: str


class GUIDiscordSettings(TypedDict):
    name: str
    description: str
    webhook_url: str
    webhook_url_hint: str
    setup_steps: list[str]
    success: str
    saved: str
    error: str
    missing_credentials: str
    remove_webhook: str
    removed: str
    credentials_help: str
    save_error: str
    save_settings: str
    test_connection: str


class GUINotificationEventSettings(TypedDict):
    header: str
    help: str
    drop_claimed: str
    new_release: str
    campaign_ending: str
    mining_problems: str
    save_error: str


class GUITelegramSettings(TypedDict):
    name: str
    description: str
    bot_token: str
    chat_id: str
    save_settings: str
    test_connection: str
    how_to_setup: str
    setup_steps: list[str]
    success: str
    saved: str
    error: str
    save_error: str
    credentials_help: str
    missing_credentials: str
    get_from_botfather: str
    your_user_id: str


class GUISettings(TypedDict):
    reward_priority_title: str
    reward_priority_enable: str
    reward_priority_rank: str
    reward_priority_not_mined: str
    reward_priority_error: str
    reward_priority_help: str
    allow_unlinked_campaigns: str
    allow_unlinked_campaigns_warning: str
    allow_unlinked_campaigns_save_error: str
    prefer_followed_channels: str
    prefer_followed_channels_help: str
    prefer_followed_channels_save_error: str
    idle_channels: str
    idle_channels_help: str
    idle_channels_add: str
    idle_channels_remove: str
    idle_channels_up: str
    idle_channels_down: str
    idle_channels_save_error: str
    claim_channel_points: str
    claim_channel_points_help: str
    claim_channel_points_save_error: str
    share_watch_streaks: str
    share_watch_streaks_help: str
    share_watch_streaks_save_error: str
    prefer_small_streamers: str
    prefer_small_streamers_help: str
    prefer_small_streamers_save_error: str
    general: GUISettingsGeneral
    tab_mining: str
    tab_games: str
    tab_notifications: str
    tab_account: str
    discord: GUIDiscordSettings
    notification_events: GUINotificationEventSettings
    telegram: GUITelegramSettings
    reload: str
    reload_campaigns: str
    drop_name_blacklist: str
    drop_name_blacklist_help: str
    drop_name_blacklist_placeholder: str
    clear_all_cache: str
    clear_all_cache_help: str
    dump_diagnostics: str
    diagnostics_help: str
    diagnostics_saving: str
    diagnostics_saved: str
    diagnostics_error: str
    diagnostics_busy: str
    games_to_watch: str
    games_help: str
    priority_list_only: str
    priority_list_only_save_error: str
    search_games: str
    add_game: str
    add_game_hint: str
    select_linked: str
    game_linked: str
    game_not_linked: str
    game_linked_title: str
    game_not_linked_title: str
    select_all: str
    deselect_all: str
    deselect_all_warning: str
    confirm_btn: str
    cancel_btn: str
    selected_games: str
    game_priority: str
    remove_game: str
    available_games: str
    no_games_selected: str
    no_games_match: str
    all_games_selected: str
    multiple_games_found: str
    manual_game_warning: str
    actions: str
    connection_quality: str
    minimum_refresh: str
    mining_hours: str
    mining_hours_help: str
    mining_hours_always: str
    mining_hours_range: str
    mining_hours_start: str
    mining_hours_end: str
    mining_hours_save_error: str
    proxy_save_error: str


class GUIHelp(TypedDict):
    about: str
    about_text: str
    how_to_use: str
    how_to_use_items: list[str]
    features: str
    features_items: list[str]
    important_notes: str
    important_notes_items: list[str]
    github_repo: str


class GUIHeader(TypedDict):
    title: str
    language: str
    initializing: str
    auto_mode: str
    manual_mode: str
    connected: str
    disconnected: str


class GUIAuth(TypedDict):
    title: str
    help: str
    login_title: str
    password: str
    remember: str
    login: str
    logout: str
    current_password: str
    new_password: str
    confirm_password: str
    enable: str
    change: str
    disable: str
    enabled: str
    disabled: str
    invalid_password: str
    password_length: str
    password_mismatch: str
    rate_limited: str
    auth_changed: str
    authentication_required: str
    forbidden: str
    invalid_request: str
    request_failed: str


class GUIHistory(TypedDict):
    title: str
    filter_game: str
    since: str
    apply: str
    export: str
    stats: str
    clear: str
    total: str
    claimed_at: str
    game: str
    campaign: str
    drop: str
    rewards: str
    minutes: str
    loading: str
    empty: str
    count: str
    filtered_count: str
    load_error: str
    previous: str
    next: str
    by_game: str
    by_month: str
    clear_confirm: str
    cleared: str
    clear_error: str
    stats_error: str


class GUIPointsReasons(TypedDict):
    watch: str
    claim: str
    watch_streak: str
    raid: str
    prediction: str
    other: str


class GUIPoints(TypedDict):
    title: str
    status_active: str
    status_paused: str
    status_inactive: str
    pause: str
    resume: str
    pause_error: str
    channels_header: str
    col_channel: str
    col_live: str
    col_balance: str
    col_last_gain: str
    live: str
    offline: str
    no_channels: str
    log_header: str
    save_error: str
    order_header: str
    idle_priority: str
    idle_priority_help: str
    priority_list: str
    priority_points_low: str
    priority_points_high: str
    priority_subscribed: str
    idle_streak_first: str
    idle_streak_first_help: str
    streak_recovery: str
    streak_recovery_help: str
    actions_header: str
    follow_raids: str
    follow_raids_help: str
    claim_moments: str
    claim_moments_help: str
    join_chat: str
    join_chat_help: str
    watch_slots: str
    watch_slots_one: str
    watch_slots_two: str
    watch_slots_help: str
    side_watching: str
    side_idle_status: str
    side_reason_count: str
    side_reason_mining_hours: str
    side_reason_offline: str
    side_reason_banned: str
    side_reason_drop_channel: str
    side_reason_drops_usable: str
    side_reason_campaign: str
    side_reason_check_failed: str
    side_reason_not_checked: str
    side_reason_visited_or_limit: str
    side_reason_none_live: str
    balance_stored: str
    predictions_header: str
    predictions_enabled: str
    predictions_enabled_help: str
    prediction_strategy: str
    prediction_strategy_help: str
    strategy_smart: str
    strategy_most_voted: str
    strategy_high_odds: str
    strategy_favourite: str
    strategy_fixed: str
    prediction_fixed_option: str
    prediction_fixed_option_help: str
    prediction_percent: str
    prediction_percent_help: str
    prediction_max_points: str
    prediction_max_points_help: str
    prediction_max_pool_percent: str
    prediction_max_pool_percent_help: str
    prediction_min_balance: str
    prediction_min_balance_help: str
    prediction_min_voters: str
    prediction_min_voters_help: str
    prediction_min_odds: str
    prediction_min_odds_help: str
    prediction_timing: str
    prediction_timing_help: str
    timing_before_close: str
    timing_after_open: str
    timing_percent: str
    prediction_delay_seconds: str
    prediction_delay_seconds_help: str
    prediction_timer_percent: str
    prediction_timer_percent_help: str
    channel_options: str
    channel_options_marker: str
    channel_options_save_error: str
    option_default_on: str
    option_default_off: str
    option_on: str
    option_off: str
    opt_bonus: str
    opt_raids: str
    opt_moments: str
    opt_predictions: str
    opt_streaks: str
    opt_chat: str
    opt_favorite: str
    opt_streak_only: str
    opt_points_limit: str
    import_follows: str
    import_follows_result: str
    import_follows_error: str
    import_follows_login: str
    history_header: str
    history_channel: str
    history_range: str
    history_range_day: str
    history_range_week: str
    history_range_month: str
    history_empty: str
    history_chart: str
    history_col_source: str
    history_col_points: str
    history_bets: str
    history_bet_won: str
    history_bet_lost: str
    history_bet_refunded: str
    history_bet_net: str
    history_total: str
    history_since: str
    history_since_start: str
    history_all_channels: str
    history_bet_list: str
    history_bet_none: str
    history_bet_more: str
    bet_result_won: str
    bet_result_lost: str
    bet_result_refunded: str
    bet_result_pending: str
    bet_result_no_result: str
    bet_result_unconfirmed: str
    bet_field_outcome: str
    bet_field_stake: str
    bet_field_odds: str
    bet_field_paid: str
    bet_field_net: str
    bet_field_placed: str
    bet_field_ended: str
    reasons: GUIPointsReasons


GUIAutoClaim = TypedDict(
    "GUIAutoClaim",
    {
        "global": str,
        "global_help": str,
        "game": str,
        "campaign": str,
        "inherit": str,
        "automatic": str,
        "manual": str,
        "held": str,
        "waiting": str,
        "save_error": str,
    },
)


class GUIMessages(TypedDict):
    auth: GUIAuth
    auto_claim: GUIAutoClaim
    history: GUIHistory
    output: str
    status: GUIStatus
    tabs: GUITabs
    login: GUILoginForm
    browser_login: GUIBrowserLogin
    websocket: GUIWebsocket
    progress: GUIProgress
    channels: GUIChannels
    inventory: GUIInventory
    settings: GUISettings
    points: GUIPoints
    help: GUIHelp
    header: GUIHeader
    footer: GUIFooter
    badges: GUIBadges
    wanted: GUIWanted


class HelperErrors(TypedDict):
    destination: str
    ca_file: str
    insecure_tls: str
    disabled: str
    expired: str
    busy: str
    chrome_missing: str
    chromium_missing: str
    login_missing: str
    firefox_missing: str
    browser_missing: str
    firefox_version: str
    firefox_login: str
    browser: str
    browser_owner: str
    login_timeout: str
    network: str
    redirect: str
    response: str
    rejected: str
    server_browser: str
    result_unknown: str
    browser_cleanup: str
    profile_cleanup: str
    browser_protocol: str
    capture_timeout: str
    capture_limit: str
    session_expired: str
    session_invalid: str
    sdk: str
    validation: str
    account: str
    twitch_network: str
    failed: str


class HelperMessages(TypedDict):
    errors: HelperErrors
    browser_help: str
    chromium_help: str
    firefox_help: str
    browser_conflict: str
    result_unknown: str
    title: str
    destination_prompt: str
    destination: str
    connecting: str
    login: str
    capturing: str
    sending: str
    success: str
    cancelled: str
    wait_to_close: str
    tdm_help: str
    ca_file_help: str
    ca_file_in_use: str
    chrome_help: str
    language_help: str
    no_pause_help: str
    insecure_help: str
    insecure_warning: str


class PointsLog(TypedDict):
    paused: str
    resumed: str
    gain: str
    bonus_claimed: str
    visit_started: str
    recovery_visit_started: str
    visit_skipped: str
    streak_shared: str
    bet_placed: str
    bet_won: str
    bet_lost: str
    bet_refunded: str
    bet_skipped: str
    bet_failed: str
    bet_unknown: str
    bet_not_recorded: str
    raid_joined: str
    raid_failed: str
    moment_claimed: str
    chat_joined: str
    chat_left: str
    topic_limit: str
    side_stopped: str
    side_idle: str
    side_idle_none_live: str
    side_again: str


class PointsMessages(TypedDict):
    log: PointsLog


class Translation(TypedDict):
    helper: HelperMessages
    language_name: str
    english_name: str
    status: StatusMessages
    login: LoginMessages
    error: ErrorMessages
    gui: GUIMessages
    points: PointsMessages


class Translator:
    def __init__(self) -> None:
        self.logger: logging.Logger = logging.getLogger("TwitchDropsMiner.i18n.Translator")
        self._langs: dict[str, Translation] = {}
        self.current_language: str
        self.t: Translation
        # load available languages from JSON files by reading language_name field
        for filepath in LANG_PATH.glob("*.json"):
            with filepath.open("r", encoding="utf-8") as json_file:
                try:
                    loaded_translation: Translation = json.load(json_file)
                    self._langs[loaded_translation["language_name"]] = loaded_translation
                except Exception as e:
                    # if we can't read the file, skip it
                    self.logger.warning(f"Failed to load language file {filepath}: {e}")
                    continue
        self._langs = dict(sorted(self._langs.items()))
        self.set_language(DEFAULT_LANG)

    def get_languages(self) -> list[str]:
        return list(self._langs.keys())

    def set_language(self, language: str):
        if language not in self._langs:
            raise ValueError(f"Unrecognized language {language}")

        self.current_language = language
        self.t = cast(Translation, self._langs.get(language))


_ = Translator()
