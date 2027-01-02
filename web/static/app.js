// Twitch Drops Miner Web Client
// Socket.IO and API communication

// Global state
const state = {
    connected: false,
    channels: {},
    campaigns: {},
    settings: {},
    currentDrop: null,
    countdownTimer: null,  // Track the active countdown timer
    translations: {},  // Store current translations
    previewEnabled: false,  // Explicit opt-in for this page only
    paused: false,
    pauseRevision: 0,
    pauseServerRevision: null,
    pauseInstance: null,
    pauseEpoch: 0
};

// ==================== UI Utilities ====================

function showToast(message, type = 'info') {
    let toastContainer = document.getElementById('toast-container');
    if (!toastContainer) {
        toastContainer = document.createElement('div');
        toastContainer.id = 'toast-container';
        document.body.appendChild(toastContainer);
    }
    
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;
    toast.setAttribute('role', type === 'error' ? 'alert' : 'status');
    toast.textContent = message;
    
    toastContainer.appendChild(toast);
    
    // Animate in
    requestAnimationFrame(() => {
        toast.style.opacity = '1';
        toast.style.transform = 'translateY(0)';
    });

    // Remove after 5 seconds
    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateY(10px)';
        setTimeout(() => toast.remove(), 300);
    }, 5000);
}

function reportSettingsError(element, message) {
    if (element) element.textContent = message;
    const panel = element?.closest?.('.settings-panel');
    const tab = element?.closest?.('.tab-content');
    if (message && (!element || panel?.hidden || tab?.classList?.contains('active') === false
        || element.closest?.('details')?.open === false)) {
        showToast(message, 'error');
    }
}

function showConfirmModal(message, onConfirm, choice = null) {
    if (document.querySelector('.modal-overlay')) return;
    const previousFocus = document.activeElement;
    const overlay = document.createElement('div');
    overlay.className = 'modal-overlay';
    const modal = document.createElement('div');
    modal.className = 'modal-box';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-labelledby', 'confirmation-message');
    const text = document.createElement('div');
    text.id = 'confirmation-message';
    text.className = 'modal-text';
    text.textContent = message;
    const btnContainer = document.createElement('div');
    btnContainer.className = 'modal-buttons';
    const t = state.translations;
    const cancelBtn = document.createElement('button');
    cancelBtn.className = 'secondary-btn';
    cancelBtn.textContent = t.gui?.settings?.cancel_btn || 'Cancel';
    const confirmBtn = document.createElement('button');
    confirmBtn.className = 'primary-btn';
    confirmBtn.textContent = choice?.typed || t.gui?.settings?.confirm_btn || 'Confirm';
    const buttons = [cancelBtn, confirmBtn];
    if (choice) {
        modal.className += ' game-choice';
        const matchBtn = document.createElement('button');
        matchBtn.className = confirmBtn.className = 'small-btn';
        matchBtn.textContent = choice.match;
        matchBtn.onclick = () => close(choice.onMatch);
        buttons.push(matchBtn);
    }
    buttons.forEach(button => btnContainer.appendChild(button));
    modal.appendChild(text);
    modal.appendChild(btnContainer);
    overlay.appendChild(modal);
    document.body.appendChild(overlay);
    cancelBtn.focus();
    requestAnimationFrame(() => {
        overlay.style.opacity = '1';
        modal.style.transform = 'scale(1)';
    });
    let closed = false;
    const close = (action = null) => {
        if (closed) return;
        closed = true;
        overlay.remove();
        if (previousFocus?.isConnected) previousFocus.focus();
        if (action) action();
    };
    cancelBtn.onclick = () => close();
    confirmBtn.onclick = () => close(onConfirm);
    overlay.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            event.preventDefault();
            close();
        } else if (event.key === 'Tab') {
            event.preventDefault();
            const current = buttons.indexOf(document.activeElement);
            const step = event.shiftKey ? -1 : 1;
            buttons[(current + step + buttons.length) % buttons.length].focus();
        }
    });
}

// ==================== Version Checking ====================

async function fetchAndDisplayVersion() {
    try {
        const response = await fetch('/api/version');
        if (!response.ok) throw new Error('Failed to fetch version');

        const data = await response.json();
        const versionElement = document.getElementById('current-version');
        if (versionElement) {
            let versionText = data.current_version;
            // Add (latest) indicator if we know the latest version and it matches
            if (data.latest_version && data.current_version === data.latest_version) {
                versionText += ' (latest)';
            }
            versionElement.textContent = versionText;

            // Translate footer version text
            const footerVersionText = document.getElementById('footer-version-text');
            if (footerVersionText && state.translations.gui?.footer) {
                const versionLabel = state.translations.gui.footer.version || 'Version:';
                // Preserve the span inside
                const span = footerVersionText.querySelector('span');
                footerVersionText.textContent = versionLabel + ' ';
                footerVersionText.appendChild(span);
            }
        }

        // Display update notification if available
        if (data.update_available && data.latest_version) {
            const updateIndicator = document.getElementById('footer-update-indicator');
            const latestVersionSpan = document.getElementById('latest-version');
            const updateLink = document.getElementById('footer-update-link');

            if (updateIndicator && latestVersionSpan && updateLink) {
                latestVersionSpan.textContent = data.latest_version;
                updateLink.href = data.download_url;
                updateIndicator.style.display = 'inline-block';

                // Translate update message
                if (state.translations.gui?.footer) {
                    const updateLabel = state.translations.gui.footer.update_available || 'Update Available:';
                    const linkText = document.createTextNode(` ⚠ ${updateLabel} `);
                    // Clear existing text nodes but keep the span
                    const span = updateLink.querySelector('span'); // latest-version span
                    updateLink.textContent = '';
                    updateLink.appendChild(linkText);
                    updateLink.appendChild(span);
                }

                // Log to console
                console.log(`Update available: ${data.latest_version} (current: ${data.current_version})`);
            }
        }
    } catch (error) {
        console.warn('Could not fetch version information:', error);
        // Set placeholder text if fetch fails
        const versionElement = document.getElementById('current-version');
        const loadingText = state.translations.gui?.footer?.loading || 'Loading...';
        if (versionElement && versionElement.textContent === loadingText) {
            versionElement.textContent = 'Unknown';
        }
    }
}

// Initialize Socket.IO connection
const socket = io({
    transports: ['websocket', 'polling'],
    reconnection: true,
    reconnectionDelay: 1000,
    reconnectionDelayMax: 5000,
    reconnectionAttempts: Infinity
});

// ==================== Socket.IO Event Handlers ====================

socket.on('connect', () => {
    console.log('Connected to server');
    state.connected = true;
    globalThis.browserLoginPanel?.load();
    const connText = state.translations.gui?.websocket?.connected || 'Connected';
    document.getElementById('connection-indicator').textContent = '● ' + connText;
    document.getElementById('connection-indicator').className = 'connected';
});

socket.on('disconnect', () => {
    console.log('Disconnected from server');
    state.connected = false;
    resetDiscordDraft();
    const disconnText = state.translations.gui?.websocket?.disconnected || 'Disconnected';
    document.getElementById('connection-indicator').textContent = '● ' + disconnText;
    document.getElementById('connection-indicator').className = 'disconnected';
});

socket.on('initial_state', (data) => {
    console.log('Received initial state', data);
    if (data.login) resetDiscordDraft();
    if (data.status) updateStatus(data.status);

    // Reconnect state is a complete snapshot, including an empty channel list.
    if (data.channels) {
        replaceChannels(data.channels);
    }

    // Reconnect replaces missed inventory events, including a now-empty inventory.
    if (data.campaigns) {
        // updateSettingsUI below redraws both inventory and game badges with new filters.
        replaceCampaigns(data.campaigns, !data.settings);
    }

    // Batch update console logs
    if (data.console) {
        const consoleEl = document.getElementById('console-output');
        const fragment = document.createDocumentFragment();
        data.console.forEach(line => {
            const div = document.createElement('div');
            div.textContent = line;
            fragment.appendChild(div);
        });
        consoleEl.appendChild(fragment);
        consoleEl.scrollTop = consoleEl.scrollHeight;
        while (consoleEl.children.length > 1000) {
            consoleEl.removeChild(consoleEl.firstChild);
        }
    }

    // A restored backup may have lower settings revisions in the new miner process.
    updatePauseUI(data.pause === undefined ? false : data.pause?.paused, data.pause?.revision, true, data.pause?.instance_id);
    if (data.settings?.predictions) acceptPredictionServer(data.settings.predictions);
    if (data.settings) updateSettingsUI(data.settings, true);
    if (data.login) updateLoginStatus(data.login);
    if (data.manual_mode) updateManualModeUI(data.manual_mode);
    // Restore current drop progress if it exists
    if (data.current_drop) {
        updateDropProgress(data.current_drop);
    } else {
        clearDropProgress();
    }

    if (data.game_order) {
        updateGameOrder(data.game_order);
    }
    if (data.wanted_items) {
        renderWantedItems(data.wanted_items);
    }
});

socket.on('status_update', (data) => {
    updateStatus(data.status);
});

socket.on('console_output', (data) => {
    addConsoleLine(data.message);
});

socket.on('channel_add', (data) => {
    updateChannel(data);
});

socket.on('channel_update', (data) => {
    updateChannel(data);
});

socket.on('channel_viewers', (data) => {
    updateViewers(data);
});

socket.on('channel_remove', (data) => {
    removeChannel(data.id);
});

socket.on('channels_clear', () => {
    clearChannels();
});

socket.on('channels_batch_update', (data) => {
    replaceChannels(data.channels);
});

socket.on('channel_watching', (data) => {
    setWatchingChannel(data.id);
});

socket.on('channel_watching_clear', () => {
    clearWatchingChannel();
});

socket.on('drop_progress', (data) => {
    updateDropProgress(data);
});

socket.on('drop_progress_stop', () => {
    clearDropProgress();
});

socket.on('campaign_add', (data) => {
    addCampaign(data);
});

socket.on('inventory_clear', () => {
    replaceCampaigns([]);
});

socket.on('inventory_batch_update', (data) => {
    replaceCampaigns(data.campaigns);
});

socket.on('drop_update', (data) => {
    updateDrop(data.campaign_id, data.drop, data.campaign, data.drops);
    updateWantedDropProgress(data.drops || [data.drop]);
});

socket.on('login_status', (data) => {
    if (!data.user_id || data.user_id !== state.login?.user_id) resetDiscordDraft();
    updateLoginStatus(data);
});

socket.on('session_status', (data) => {
    globalThis.browserLoginPanel?.updateStatus(data);
});

socket.on('settings_updated', (data) => {
    updateSettingsUI(data, true);
});

socket.on('games_available', (data) => {
    state.availableGames = data.games;
});

socket.on('theme_change', (data) => {
    if (data.dark_mode) {
        document.body.classList.add('dark-mode');
    } else {
        document.body.classList.remove('dark-mode');
    }
});

socket.on('notification', (data) => {
    if ('Notification' in window && Notification.permission === 'granted') {
        new Notification(data.title, {
            body: data.message,
            icon: '/static/icon.png'
        });
    }
});

socket.on('attention_required', (data) => {
    if (data.sound) {
        // Play notification sound
        const audio = new Audio('/static/notification.mp3');
        audio.play().catch(() => { });
    }
    // Flash title
    flashTitle();
});

socket.on('manual_mode_update', (data) => {
    updateManualModeUI(data);
});

socket.on('paused_update', (data) => {
    updatePauseUI(data.paused, data.revision, false, data.instance_id);
});

socket.on('language_changed', (data) => {
    console.log('Language changed to:', data.language);
    fetchAndApplyTranslations();
});

socket.on('wanted_items_update', (data) => {
    renderWantedItems(data);
});

socket.on('game_order_update', (data) => {
    updateGameOrder(data);
});

// ==================== UI Update Functions ====================

function updateStatus(status) {
    document.getElementById('status-text').textContent = status;

    // Loading overlay disabled - UI remains responsive during backend operations
    // Backend now uses batch updates to prevent flickering
}

function addConsoleLine(message) {
    addConsoleLineRaw(message);
}

function addConsoleLineRaw(line) {
    const console = document.getElementById('console-output');
    const div = document.createElement('div');
    div.textContent = line;
    console.appendChild(div);
    // Auto-scroll to bottom
    console.scrollTop = console.scrollHeight;
    // Limit lines
    while (console.children.length > 1000) {
        console.removeChild(console.firstChild);
    }
}

function updateChannel(channelData) {
    state.channels[channelData.id] = channelData;
    renderChannels();
}

function updateViewers(viewers) {
    for (const [id, count] of Object.entries(viewers)) {
        if (state.channels[id]) state.channels[id].viewers = count;
    }
    renderChannels();
}

function removeChannel(channelId) {
    delete state.channels[channelId];
    renderChannels();
}

function replaceChannels(channels) {
    state.channels = Object.fromEntries(channels.map(channel => [channel.id, channel]));
    renderChannels();
}

function clearChannels() {
    replaceChannels([]);
}

function setWatchingChannel(channelId) {
    Object.values(state.channels).forEach(ch => ch.watching = false);
    if (state.channels[channelId]) {
        state.channels[channelId].watching = true;
    }
    renderChannels();
}

function clearWatchingChannel() {
    Object.values(state.channels).forEach(ch => ch.watching = false);
    renderChannels();
}

function channelMatchesGameFilter(channel, gamesToWatchSet) {
    return channel.watching ||
        gamesToWatchSet.size === 0 ||
        Boolean(channel.game && gamesToWatchSet.has(channel.game.toLowerCase()));
}

function twitchChannelUrl(channel) {
    const url = channel?.url;
    const match = typeof url === 'string' && /^https:\/\/(?:www\.)?twitch\.tv\/([a-z0-9_]+)\/?$/i.exec(url);
    return match && typeof channel.login === 'string' && match[1].toLowerCase() === channel.login.toLowerCase()
        ? url : null;
}

function updateNowWatching() {
    const card = document.getElementById('now-watching');
    if (!card) return;
    const channel = Object.values(state.channels).find(ch => ch.watching);
    const t = state.translations.gui?.channels || {};
    const img = document.getElementById('now-watching-img');
    const preview = document.getElementById('now-watching-preview');
    const button = document.getElementById('now-watching-toggle');
    if (!channel) state.previewEnabled = false;
    const enabled = state.previewEnabled && Boolean(channel?.login);
    preview.hidden = !enabled;
    button.disabled = !channel?.login;
    button.setAttribute('aria-pressed', String(Boolean(enabled)));
    button.textContent = enabled ? (t.hide_preview || 'Hide thumbnail') : (t.show_preview || 'Show thumbnail');
    button.title = t.preview_help || 'Loads Twitch thumbnails and uses extra bandwidth. Off on each page load.';
    document.getElementById('now-watching-title').textContent = t.now_watching || 'Now Watching';
    document.getElementById('now-watching-live').textContent = t.online || 'Online';
    document.getElementById('now-watching-off').textContent = t.preview_off || 'Thumbnail is off';
    document.getElementById('now-watching-off').hidden = enabled;
    if (!enabled) {
        img.style.backgroundImage = '';
        delete img.dataset.src;
    }
    // Keep the same anchor focused across channel and viewer updates.
    const name = document.getElementById('now-watching-channel');
    const twitchUrl = twitchChannelUrl(channel);
    name.textContent = channel?.name || channel?.login || '';
    if (twitchUrl) name.setAttribute('href', twitchUrl);
    else name.removeAttribute('href');
    document.getElementById('now-watching-viewers').textContent = channel?.viewers != null
        ? ` | ${Number(channel.viewers).toLocaleString()} ${t.viewers || 'viewers'}`
        : '';
    if (!channel) {
        card.classList.add('hidden');
        return;
    }
    card.classList.remove('hidden');
    if (enabled) {
        const login = String(channel.login).toLowerCase();
        // Only opted-in pages load thumbnails; channel events refresh at most once per minute.
        const url = `https://static-cdn.jtvnw.net/previews-ttv/live_user_${encodeURIComponent(login)}-440x248.jpg?t=${Math.floor(Date.now() / 60000)}`;
        if (img.dataset.src !== url) {
            img.dataset.src = url;
            img.style.backgroundImage = `url("${url}")`;
        }
    }
}

function toggleNowWatchingPreview() {
    state.previewEnabled = !state.previewEnabled;
    updateNowWatching();
}

function renderChannels() {
    updateNowWatching();
    const container = document.getElementById('channels-list');
    container.innerHTML = '';

    const t = state.translations;
    const channels = Object.values(state.channels);
    if (channels.length === 0) {
        const emptyMsg = t.gui?.channels?.no_channels || 'No channels tracked yet...';
        container.replaceChildren(
            makeElement('p', { class: 'empty-message' }, emptyMsg),
        );
        return;
    }

    // Get the games to watch list from settings
    const gamesToWatch = state.settings.games_to_watch || [];
    const gamesToWatchSet = new Set(gamesToWatch.map(g => g.toLowerCase()));
    if (state.settings.cross_game_rewards?.length) {
        for (const game of lastWantedTree) gamesToWatchSet.add(game.game_name.toLowerCase());
    }

    // Only an explicit opt-in exposes fallback games. Keep the watched channel
    // visible while a settings update changes the selected-game filter.
    const filteredChannels = channels.filter(
        channel => state.settings.priority_list_only === false ||
            channelMatchesGameFilter(channel, gamesToWatchSet)
    );

    if (filteredChannels.length === 0) {
        const emptyMsg = t.gui?.channels?.no_channels_for_games || 'No channels found for selected games...';
        container.replaceChildren(
            makeElement('p', { class: 'empty-message' }, emptyMsg),
        );
        return;
    }

    // Flat list: watching first, then online, then by viewers
    const sortedChannels = [...filteredChannels].sort((a, b) => {
        if (Boolean(a.watching) !== Boolean(b.watching)) return b.watching ? 1 : -1;
        if (Boolean(a.online) !== Boolean(b.online)) return b.online ? 1 : -1;
        return (b.viewers || 0) - (a.viewers || 0);
    });

    const formatViewers = n => {
        if (n >= 1e6) return `${+(n / 1e6).toFixed(2)}M`;
        if (n >= 1e3) return `${+(n / 1e3).toFixed(2)}K`;
        return String(n);
    };

    sortedChannels.forEach(channel => {
        const div = document.createElement('div');
        div.className = 'channel-item';
        if (channel.watching) div.classList.add('watching');
        div.classList.add(channel.online ? 'online' : 'offline');

        const name = String(channel.name || '?');
        let hue = 0;
        for (const ch of name) hue = (hue * 31 + ch.charCodeAt(0)) % 360;
        const avatar = makeElement('span', { class: 'channel-avatar' }, name[0].toUpperCase());
        avatar.style.background = `hsl(${hue}, 45%, 38%)`;

        const nameDiv = makeElement('div', { class: 'channel-name' }, name, el => {
            if (channel.drops_enabled) {
                el.appendChild(document.createTextNode(' '));
                el.appendChild(makeElement('span', { class: 'channel-badge drops' }, 'DROPS'));
            }
            if (channel.acl_based) {
                el.appendChild(document.createTextNode(' '));
                el.appendChild(makeElement('span', { class: 'channel-badge acl' }, 'ACL'));
            }
        });
        const stateDiv = makeElement('div', { class: 'channel-info' }, channel.online ? t.gui?.channels?.online : t.gui?.channels?.offline, el => {
            if (channel.game) {
                el.appendChild(makeElement('span', { class: 'channel-game' }, ` · ${channel.game}`));
            }
        });
        const textDiv = makeElement('div', { class: 'channel-text' }, '', el => {
            el.appendChild(nameDiv);
            el.appendChild(stateDiv);
        });

        const viewersDiv = makeElement('span', { class: 'channel-viewers' },
            channel.viewers !== null && channel.viewers !== undefined ? formatViewers(channel.viewers) : '');
        const link = makeElement('a', {
            class: 'channel-ext',
            href: channel.url,
            target: '_blank',
            rel: 'noopener noreferrer',
            title: name,
            'aria-label': name,
        });
        link.addEventListener('click', e => e.stopPropagation());

        div.replaceChildren(avatar, textDiv, viewersDiv, link);
        div.onclick = () => selectChannel(channel.id);
        container.appendChild(div);
    });
}

function updateDropArt() {
    const art = document.getElementById('drop-art');
    if (!art) return;
    const drop = state.currentDrop;
    const campaign = drop && (state.campaigns[drop.campaign_id] ||
        Object.values(state.campaigns).find(c => c.game_name === drop.game_name));
    const raw = campaign?.game_box_art_url;
    if (!raw) {
        art.classList.add('hidden');
        return;
    }
    const url = raw.replace('{width}', '285').replace('{height}', '380');
    if (art.dataset.src !== url) {
        art.dataset.src = url;
        art.querySelector('.drop-art-bg').style.backgroundImage = `url("${url}")`;
        art.querySelector('.drop-art-poster').src = url;
    }
    art.querySelector('.drop-art-poster').alt = drop.game_name || '';
    art.classList.remove('hidden');
}

function updateDropProgress(data) {
    // Check if this is a new drop or if remaining seconds changed significantly
    const isNewDrop = !state.currentDrop || state.currentDrop.drop_id !== data.drop_id;

    // Store old remaining seconds before updating state
    const oldRemaining = state.currentDrop ? state.currentDrop.remaining_seconds : null;

    // Update state with new data
    state.currentDrop = data;

    document.getElementById('no-drop-message').style.display = 'none';
    document.getElementById('drop-info').style.display = 'block';

    document.getElementById('drop-name').textContent = data.drop_name;
    updateDropArt();

    // Make campaign name clickable with link to Twitch
    const dropGameEl = document.getElementById('drop-game');
    if (data.campaign_id) {
        const campaignUrl = `https://www.twitch.tv/drops/campaigns?dropID=${data.campaign_id}`;
        dropGameEl.replaceChildren(
            makeElement('a', { href: campaignUrl, target: '_blank', rel: 'noopener noreferrer', class: 'drop-campaign-link' }, data.campaign_name),
            document.createTextNode(` (${data.game_name})`),
        );
    } else {
        dropGameEl.textContent = `${data.campaign_name} (${data.game_name})`;
    }

    const progress = data.progress * 100;
    const fill = document.getElementById('progress-fill');
    fill.style.width = `${progress}%`;
    fill.textContent = `${Math.round(progress)}%`;

    document.getElementById('progress-text').textContent =
        `${data.current_minutes} / ${data.required_minutes} minutes`;

    // Only reset the timer if it's a new drop or if backend time differs by more than 2 seconds
    // This prevents constant timer resets from periodic backend updates
    const shouldResetTimer = isNewDrop || oldRemaining === null || Math.abs(oldRemaining - data.remaining_seconds) > 2;

    if (shouldResetTimer) {
        // Cancel any existing countdown timer before starting a new one
        if (state.countdownTimer !== null) {
            clearTimeout(state.countdownTimer);
            state.countdownTimer = null;
        }

        // Start countdown with the new value from backend
        updateRemainingTime(data.remaining_seconds);
    }
    // Otherwise, let the existing timer continue counting down smoothly
}

function updateRemainingTime(seconds) {
    const minutes = Math.floor(seconds / 60);
    const secs = seconds % 60;
    document.getElementById('progress-time').textContent =
        `Time remaining: ${minutes}:${secs.toString().padStart(2, '0')}`;

    if (seconds > 0) {
        // Store the timer ID so we can cancel it if needed
        state.countdownTimer = setTimeout(() => updateRemainingTime(seconds - 1), 1000);
    } else {
        state.countdownTimer = null;
    }
}

function clearDropProgress() {
    state.currentDrop = null;

    // Cancel any active countdown timer
    if (state.countdownTimer !== null) {
        clearTimeout(state.countdownTimer);
        state.countdownTimer = null;
    }

    document.getElementById('no-drop-message').style.display = 'block';
    document.getElementById('drop-info').style.display = 'none';
}

function addCampaign(campaignData) {
    state.campaigns[campaignData.id] = campaignData;
    renderInventory();
    refreshGamesIfLinkStatusChanged();
}

function replaceCampaigns(campaigns, redraw = true) {
    state.campaigns = Object.fromEntries(campaigns.map(campaign => [campaign.id, campaign]));
    if (redraw) {
        renderInventory();
        refreshGamesIfLinkStatusChanged();
    }
}

function updateDrop(campaignId, dropData, campaignData = {}, dropsData = null) {
    const campaign = state.campaigns[campaignId];
    if (campaign) {
        Object.assign(campaign, campaignData);
        if (Array.isArray(dropsData)) {
            campaign.drops = dropsData;
            renderInventory();
            return;
        }
        const drops = campaign.drops;
        const index = drops.findIndex(d => d.id === dropData.id);
        if (index !== -1) {
            drops[index] = dropData;
            renderInventory();
        }
    }
}

// ==================== Inventory Filtering ====================

function getInventoryFilters() {
    // Get filter state from UI checkboxes and selected games array
    return {
        show_active: document.getElementById('filter-active')?.checked || false,
        link_status: document.getElementById('filter-link-status')?.value || 'all',
        show_upcoming: document.getElementById('filter-upcoming')?.checked || false,
        show_expired: document.getElementById('filter-expired')?.checked || false,
        show_finished: document.getElementById('filter-finished')?.checked || false,
        game_name_search: [...selectedInventoryGames],  // Array of selected game names
        // Benefit type filters (default to true if checkbox doesn't exist)
        show_benefit_item: document.getElementById('filter-benefit-item')?.checked !== false,
        show_benefit_badge: document.getElementById('filter-benefit-badge')?.checked !== false,
        show_benefit_emote: document.getElementById('filter-benefit-emote')?.checked !== false,
        show_benefit_other: document.getElementById('filter-benefit-other')?.checked !== false
    };
}


function campaignMatchesFilters(campaign, filters) {
    const isFinished = campaign.mining_finished ??
        (campaign.total_drops > 0 && campaign.claimed_drops === campaign.total_drops);

    const hasGameFilter = filters.game_name_search && filters.game_name_search.length > 0;

    // Mining may have stopped, but the user still needs to undo an ignore or claim a reward.
    // On undo the saved flag can arrive before the refreshed drop reasons.
    if (!filters.show_finished && isFinished && campaign.ignored !== true
        && !campaign.drops?.some(drop => drop.claim_held === true || drop.ignored_reason === 'campaign')) return false;

    // Link state narrows the status result instead of joining its OR group.
    if (filters.link_status === 'linked' && campaign.linked !== true) return false;
    if (filters.link_status === 'not_linked' && campaign.linked !== false) return false;

    // Active, upcoming, and expired remain OR-based status filters.
    const hasStatusFilters = filters.show_active || filters.show_upcoming || filters.show_expired;

    if (hasStatusFilters) {
        const statusMatch = (filters.show_active && campaign.active) ||
            (filters.show_upcoming && campaign.upcoming) ||
            (filters.show_expired && campaign.expired);
        if (!statusMatch) return false;
    }

    // Check game name filter (AND logic with status filters, OR logic among selected games)
    if (hasGameFilter) {
        const gameName = campaign.game_name;
        // Campaign must match at least ONE of the selected games
        const gameMatch = filters.game_name_search.includes(gameName);
        if (!gameMatch) {
            return false;
        }
    }

    // Check benefit type filter - campaign must have at least one drop with a matching benefit type
    // Only filter if at least one benefit type is UNCHECKED (otherwise show all)
    const allBenefitsEnabled = filters.show_benefit_item && filters.show_benefit_badge &&
        filters.show_benefit_emote && filters.show_benefit_other;

    if (!allBenefitsEnabled && campaign.drops) {
        let benefitMatch = false;
        for (const drop of campaign.drops) {
            if (drop.benefits && drop.benefits.length > 0) {
                for (const benefit of drop.benefits) {
                    const benefitType = (benefit.type || '').toUpperCase();
                    // Map filter checkboxes to actual API benefit types
                    if (filters.show_benefit_item && benefitType === 'DIRECT_ENTITLEMENT') benefitMatch = true;
                    if (filters.show_benefit_badge && benefitType === 'BADGE') benefitMatch = true;
                    if (filters.show_benefit_emote && benefitType === 'EMOTE') benefitMatch = true;
                    if (filters.show_benefit_other && benefitType === 'UNKNOWN') benefitMatch = true;
                }
            }
        }
        if (!benefitMatch) {
            return false;
        }
    }


    return true;
}


function onInventoryFilterChange() {
    // Saving also re-renders the inventory
    saveSettings();
}

function clearInventoryFilters() {
    // Uncheck all filter checkboxes
    document.getElementById('filter-active').checked = false;
    document.getElementById('filter-link-status').value = 'all';
    document.getElementById('filter-upcoming').checked = false;
    document.getElementById('filter-expired').checked = false;
    document.getElementById('filter-finished').checked = false;
    document.getElementById('inventory-game-search').value = '';

    // Reset benefit type filters to checked (show all)
    if (document.getElementById('filter-benefit-item')) document.getElementById('filter-benefit-item').checked = true;
    if (document.getElementById('filter-benefit-badge')) document.getElementById('filter-benefit-badge').checked = true;
    if (document.getElementById('filter-benefit-emote')) document.getElementById('filter-benefit-emote').checked = true;
    if (document.getElementById('filter-benefit-other')) document.getElementById('filter-benefit-other').checked = true;

    // Clear selected games
    selectedInventoryGames = [];
    updateGameTagsDisplay();

    saveSettings();
}


// ==================== Game Dropdown & Tags ====================

// Track selected games for inventory filter
let selectedInventoryGames = [];
let gameDropdownFocusedIndex = -1;
let gameDropdownVisible = false;

function getAvailableGamesForDropdown() {
    // Combine games from campaigns and availableGames Set
    const gamesFromCampaigns = Object.values(state.campaigns).map(c => c.game_name);
    const gamesFromSettings = Array.from(availableGames || []);

    // Merge and deduplicate
    const allGames = [...new Set([...gamesFromCampaigns, ...gamesFromSettings])];

    // Sort alphabetically
    return allGames.sort((a, b) => a.localeCompare(b));
}

function renderGameDropdown(searchTerm = '') {
    const dropdown = document.getElementById('game-dropdown-list');
    const allGames = getAvailableGamesForDropdown();

    // Filter games by search term (case-insensitive)
    const searchLower = searchTerm.toLowerCase().trim();
    const filteredGames = searchLower
        ? allGames.filter(game => game.toLowerCase().includes(searchLower))
        : allGames;

    dropdown.innerHTML = '';

    if (filteredGames.length === 0) {
        dropdown.replaceChildren(makeElement('div', { class: 'dropdown-item no-results' }, 'No games found'));
        gameDropdownFocusedIndex = -1;
        return;
    }

    filteredGames.forEach((gameName, index) => {
        const isSelected = selectedInventoryGames.includes(gameName);
        const isFocused = index === gameDropdownFocusedIndex;

        const item = document.createElement('div');
        item.className = 'dropdown-item' + (isFocused ? ' focused' : '');
        item.dataset.gameName = gameName;
        item.dataset.index = index;

        const checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.checked = isSelected;
        checkbox.id = `game-dropdown-${index}`;

        const label = document.createElement('label');
        label.setAttribute('for', `game-dropdown-${index}`);
        label.textContent = gameName;

        item.appendChild(checkbox);
        item.appendChild(label);

        // Click handler for the entire item
        item.addEventListener('click', (e) => {
            e.stopPropagation();
            toggleGameSelection(gameName);
        });

        dropdown.appendChild(item);
    });
}

function toggleGameSelection(gameName) {
    const index = selectedInventoryGames.indexOf(gameName);
    if (index >= 0) {
        // Remove game
        selectedInventoryGames.splice(index, 1);
    } else {
        // Add game
        selectedInventoryGames.push(gameName);
    }

    updateGameTagsDisplay();
    renderGameDropdown(document.getElementById('inventory-game-search').value);
    saveSettings();
}

function removeGameTag(gameName) {
    const index = selectedInventoryGames.indexOf(gameName);
    if (index >= 0) {
        selectedInventoryGames.splice(index, 1);
        updateGameTagsDisplay();
        renderGameDropdown(document.getElementById('inventory-game-search').value);
        saveSettings();
    }
}

function updateGameTagsDisplay() {
    const container = document.getElementById('selected-game-tags');
    container.innerHTML = '';

    selectedInventoryGames.forEach(gameName => {
        const tag = document.createElement('div');
        tag.className = 'game-tag';

        const nameSpan = document.createElement('span');
        nameSpan.className = 'game-tag-name';
        nameSpan.textContent = gameName;

        const removeBtn = document.createElement('button');
        removeBtn.className = 'game-tag-remove';
        removeBtn.textContent = '×';
        removeBtn.setAttribute('aria-label', `Remove ${gameName}`);
        removeBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            removeGameTag(gameName);
        });

        tag.appendChild(nameSpan);
        tag.appendChild(removeBtn);
        container.appendChild(tag);
    });
}

function showGameDropdown() {
    const dropdown = document.getElementById('game-dropdown-list');
    dropdown.style.display = 'block';
    gameDropdownVisible = true;
    gameDropdownFocusedIndex = -1;
    renderGameDropdown(document.getElementById('inventory-game-search').value);
}

function closeGameDropdown() {
    const dropdown = document.getElementById('game-dropdown-list');
    dropdown.style.display = 'none';
    gameDropdownVisible = false;
    gameDropdownFocusedIndex = -1;
}

function handleGameSearchKeydown(event) {
    if (!gameDropdownVisible) {
        return;
    }

    const dropdown = document.getElementById('game-dropdown-list');
    const items = dropdown.querySelectorAll('.dropdown-item:not(.no-results)');
    const maxIndex = items.length - 1;

    if (event.key === 'ArrowDown') {
        event.preventDefault();
        gameDropdownFocusedIndex = Math.min(gameDropdownFocusedIndex + 1, maxIndex);
        renderGameDropdown(document.getElementById('inventory-game-search').value);

        // Scroll focused item into view
        const focusedItem = dropdown.querySelector('.dropdown-item.focused');
        if (focusedItem) {
            focusedItem.scrollIntoView({ block: 'nearest' });
        }
    } else if (event.key === 'ArrowUp') {
        event.preventDefault();
        gameDropdownFocusedIndex = Math.max(gameDropdownFocusedIndex - 1, 0);
        renderGameDropdown(document.getElementById('inventory-game-search').value);

        // Scroll focused item into view
        const focusedItem = dropdown.querySelector('.dropdown-item.focused');
        if (focusedItem) {
            focusedItem.scrollIntoView({ block: 'nearest' });
        }
    } else if (event.key === 'Enter') {
        event.preventDefault();
        if (gameDropdownFocusedIndex >= 0 && gameDropdownFocusedIndex <= maxIndex) {
            const focusedItem = items[gameDropdownFocusedIndex];
            const gameName = focusedItem.dataset.gameName;
            if (gameName) {
                toggleGameSelection(gameName);
            }
        }
    } else if (event.key === 'Escape') {
        event.preventDefault();
        closeGameDropdown();
        document.getElementById('inventory-game-search').blur();
    }
}

// Cards stay in fixed columns, so opening one only pushes down the cards below it.
function inventoryColumnCount(container) {
    if (container.classList.contains('list-view')) return 1;
    const style = getComputedStyle(container);
    const min = parseFloat(style.getPropertyValue('--inventory-card-min')) || 350;
    const gap = parseFloat(style.columnGap) || 0;
    return Math.max(1, Math.floor((container.clientWidth + gap) / (min + gap)));
}

function applyInventoryViewMode(listView) {
    const grid = document.getElementById('inventory-grid');
    grid.classList.toggle('list-view', listView);
    if (grid.dataset.columns && String(inventoryColumnCount(grid)) !== grid.dataset.columns) renderInventory();
    document.getElementById('inventory-view-cards')?.setAttribute('aria-pressed', String(!listView));
    document.getElementById('inventory-view-list')?.setAttribute('aria-pressed', String(listView));
    const group = document.getElementById('inventory-group-by-game');
    if (group) {
        group.disabled = typeof state.settings?.inventory_group_by_game !== 'boolean';
        group.setAttribute('aria-pressed', String(inventoryGroupingEnabled()));
    }
}

function inventoryGroupingEnabled() {
    return (state.inventoryGroupDraft ?? state.settings?.inventory_group_by_game) === true;
}

function setInventoryGroupMode(groupByGame) {
    if (typeof state.settings.inventory_group_by_game !== 'boolean' || inventoryGroupingEnabled() === groupByGame) return;
    // Keep rapid clicks in order. Display the latest choice until its own save settles.
    state.inventoryGroupDraft = groupByGame;
    applyInventoryViewMode(state.settings.inventory_list_view === true);
    renderInventory();
    const save = (state.inventoryGroupSave || Promise.resolve()).then(async () => {
        try {
            const response = await fetch('/api/settings', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({inventory_group_by_game: groupByGame})
            });
            if (!response.ok) throw new Error('settings_save_failed');
            const data = await response.json();
            if (data.success !== true || data.settings?.inventory_group_by_game !== groupByGame) {
                throw new Error('settings_save_failed');
            }
            Object.assign(state.settings, acceptInventoryGrouping(data.settings, true));
        } catch {
            reportSettingsError(null, state.translations?.gui?.auth?.request_failed || 'Request failed. Try again.');
        } finally {
            if (state.inventoryGroupSave === save) {
                state.inventoryGroupSave = null;
                state.inventoryGroupDraft = undefined;
                if (inventoryGroupingEnabled() !== groupByGame) {
                    applyInventoryViewMode(state.settings.inventory_list_view === true);
                    renderInventory();
                }
            }
        }
    });
    state.inventoryGroupSave = save;
    return save;
}

function setInventoryViewMode(listView) {
    if ((state.settings.inventory_list_view === true) === listView) return;
    state.settings.inventory_list_view = listView;
    applyInventoryViewMode(listView);
    // Saving before the first settings load would persist empty defaults (e.g. the Mining list).
    if (Array.isArray(state.settings.games_to_watch)) saveSettings();
}

const expandedInventoryCampaigns = new Set();
const expandedInventoryGroups = new Set();
// Groups the user closed on purpose; they stay closed until the user opens them again.
const collapsedInventoryGroups = new Set();
// Each game's visible toggle in grouped mode (its group's or its single card's), by inventoryGameKey().
const inventoryGameToggles = new Map();
let inventoryWatchSavePending = false;
let inventoryWatchPendingGame = null;
const gameWatchWrites = { confirmed: null, draft: null, pending: [], tail: Promise.resolve(), revision: 0 };

function applyGameWatchEdit(edit, current) {
    const key = name => name.toLowerCase();
    const unique = games => {
        const seen = new Set();
        return games.filter(name => {
            if (seen.has(key(name))) return false;
            seen.add(key(name));
            return true;
        });
    };
    if (edit.append) return current.some(name => key(name) === key(edit.append))
        ? [...current] : [...current, edit.append];
    const known = new Set(edit.before.map(key));
    const existing = new Set(current.map(key));
    return unique([
        ...edit.after.filter(name => known.has(key(name)) && existing.has(key(name))),
        ...current.filter(name => !known.has(key(name))),
        ...edit.after.filter(name => !known.has(key(name)))
    ]);
}

function reconcileGameWatchSettings(settings) {
    if (!Array.isArray(settings.games_to_watch)) return settings;
    if (JSON.stringify(gameWatchWrites.confirmed) !== JSON.stringify(settings.games_to_watch)) gameWatchWrites.revision++;
    gameWatchWrites.confirmed = [...settings.games_to_watch];
    gameWatchWrites.draft = gameWatchWrites.pending.reduce(
        (games, pending) => applyGameWatchEdit(pending, games), gameWatchWrites.confirmed);
    return gameWatchWrites.pending.length && JSON.stringify(gameWatchWrites.draft) !== JSON.stringify(settings.games_to_watch)
        ? { ...settings, games_to_watch: [...gameWatchWrites.draft] } : settings;
}

function queueSettingsWrite(settings, appendGame = null) {
    // Before the first settings load the controls hold defaults. Saving them would clear the Mining list.
    if (gameWatchWrites.confirmed === null) {
        renderGamesToWatch();
        renderChannels();
        renderInventory();
        throw new Error('settings_not_loaded');
    }
    const edit = { before: [...gameWatchWrites.draft],
        after: [...(settings.games_to_watch || gameWatchWrites.draft)], append: appendGame };
    gameWatchWrites.pending.push(edit);
    const refresh = edited => {
        gameWatchWrites.draft = gameWatchWrites.pending.reduce(
            (games, pending) => applyGameWatchEdit(pending, games), gameWatchWrites.confirmed);
        const changed = JSON.stringify(state.settings.games_to_watch) !== JSON.stringify(gameWatchWrites.draft);
        if (!edited && !changed) return; // the edit itself is already shown
        if (changed) state.settings.games_to_watch = [...gameWatchWrites.draft];
        renderGamesToWatch();
        renderChannels();
        renderInventory();
    };
    refresh(true);
    const operation = gameWatchWrites.tail.then(async () => {
        try {
            const games = applyGameWatchEdit(edit, gameWatchWrites.confirmed);
            const revision = gameWatchWrites.revision;
            if (appendGame && gameWatchWrites.confirmed.some(name => name.toLowerCase() === appendGame.toLowerCase())) return;
            const response = await fetch('/api/settings', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ...settings, games_to_watch: games })
            });
            if (!response.ok) throw new Error('settings_save_failed');
            const data = await response.json();
            if (data.success !== true || !Array.isArray(data.settings?.games_to_watch)
                || (appendGame && !data.settings.games_to_watch.includes(appendGame))) throw new Error('settings_save_failed');
            if (gameWatchWrites.revision === revision
                || JSON.stringify(gameWatchWrites.confirmed) === JSON.stringify(games)) {
                gameWatchWrites.confirmed = [...data.settings.games_to_watch];
            }
            return data;
        } finally {
            gameWatchWrites.pending.splice(gameWatchWrites.pending.indexOf(edit), 1);
            refresh();
        }
    });
    gameWatchWrites.tail = operation.catch(() => {});
    return operation;
}

const pendingAutoClaimPatches = [];

function displayedAutoClaim() {
    const policy = state.settings.auto_claim;
    const displayed = {
        enabled: policy.enabled,
        games: Object.assign(Object.create(null), policy.games),
        campaigns: Object.assign(Object.create(null), policy.campaigns),
    };
    for (const patch of pendingAutoClaimPatches) {
        if (typeof patch.enabled === 'boolean') displayed.enabled = patch.enabled;
        for (const scope of ['games', 'campaigns']) {
            for (const [id, value] of Object.entries(patch[scope] || {})) {
                if (value === null) delete displayed[scope][id];
                else displayed[scope][id] = value;
            }
        }
    }
    return displayed;
}

function updateAutoClaimControl() {
    const input = document.getElementById('auto-claim-global');
    if (!input) return;
    input.disabled = !state.settings.auto_claim;
    input.checked = input.disabled || displayedAutoClaim().enabled;
}

function acceptAutoClaimSettings(settings) {
    const current = state.settings;
    if (settings.auto_claim && Number.isSafeInteger(settings.auto_claim_revision)
        && settings.auto_claim_revision >= (current.auto_claim_revision ?? 0)) {
        return {auto_claim: settings.auto_claim, auto_claim_revision: settings.auto_claim_revision};
    }
    return {auto_claim: current.auto_claim, auto_claim_revision: current.auto_claim_revision};
}

async function saveAutoClaimSettings(scope, id, value) {
    if (!state.settings.auto_claim) return;
    const patch = scope === 'global' ? {enabled: value} : {[scope]: {[id]: value}};
    pendingAutoClaimPatches.push(patch);
    updateAutoClaimControl();
    renderInventory();

    const operation = gameWatchWrites.tail.then(async () => {
        const response = await fetch('/api/settings', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({auto_claim: patch})
        });
        if (!response.ok) throw new Error('settings_save_failed');
        const data = await response.json();
        const saved = data.settings?.auto_claim;
        const savedValue = scope === 'global' ? saved?.enabled
            : saved?.[scope] && Object.hasOwn(saved[scope], id) ? saved[scope][id] : null;
        if (data.success !== true || !saved || savedValue !== value
            || !Number.isSafeInteger(data.settings.auto_claim_revision)) {
            throw new Error('settings_save_failed');
        }
        Object.assign(state.settings, acceptAutoClaimSettings(data.settings));
    });
    gameWatchWrites.tail = operation.catch(() => {});
    try {
        await operation;
    } catch (_) {
        reportSettingsError(null, state.translations.gui?.auto_claim?.save_error || 'Could not save claim settings. Try again.');
    } finally {
        pendingAutoClaimPatches.splice(pendingAutoClaimPatches.indexOf(patch), 1);
        updateAutoClaimControl();
        renderInventory();
    }
}

function makeClaimModeSelect(campaign, scope, policy) {
    const t = state.translations.gui?.auto_claim || {};
    const isGame = scope === 'games';
    const id = isGame ? campaign.game_id : campaign.id;
    const override = Object.hasOwn(policy[scope], id) ? policy[scope][id] : undefined;
    const gameMode = Object.hasOwn(policy.games, campaign.game_id) ? policy.games[campaign.game_id] : policy.enabled;
    const inheritedMode = isGame ? policy.enabled : gameMode;
    const automatic = t.automatic || 'Auto-claim';
    const manual = t.manual || 'Claim manually';
    const inherited = (t.inherit || 'Inherit ({mode})').replace('{mode}', () => inheritedMode ? automatic : manual);
    const name = isGame ? (t.game || 'Game claim mode') : (t.campaign || 'Campaign claim mode');
    const selectId = `inventory-claim-mode-${scope}-${encodeURIComponent(campaign.id)}`;
    const select = makeElement('select', {id: selectId, ...(override === undefined ? {title: inherited} : {})});
    for (const [value, label] of [['inherit', inherited], ['automatic', automatic], ['manual', manual]]) {
        select.appendChild(makeElement('option', {value}, label));
    }
    select.value = override === undefined ? 'inherit' : override ? 'automatic' : 'manual';
    select.addEventListener('change', () => {
        const value = select.value === 'inherit' ? null : select.value === 'automatic';
        saveAutoClaimSettings(scope, id, value);
    });
    const label = makeElement('label', {'for': selectId});
    label.appendChild(makeElement('span', {}, name));
    label.appendChild(select);
    return label;
}

function inventoryLinkAllowsMining(campaign) {
    // Open rewards (null) do not require a linked game account.
    return campaign?.linked === null || campaign?.linked === true || state.settings.allow_unlinked_campaigns === true;
}

function canAddInventoryGame(campaign) {
    return inventoryLinkAllowsMining(campaign) && typeof campaign?.game_name === 'string'
        && campaign.game_name.trim().length > 0
        && Array.isArray(state.settings.games_to_watch)
        && !state.settings.games_to_watch.some(
            game => game.toLowerCase() === campaign.game_name.toLowerCase());
}

// The campaign's game is being added to the Mining list, so its add button shows "Adding…".
function isInventoryAddPending(campaign) {
    return inventoryWatchPendingGame !== null
        && inventoryLinkAllowsMining(campaign)
        && campaign.game_name === inventoryWatchPendingGame;
}

async function addInventoryGame(campaignId, button) {
    const campaign = state.campaigns[campaignId];
    if (inventoryWatchSavePending || !canAddInventoryGame(campaign)) return;
    const hadFocus = document.activeElement === button;
    inventoryWatchSavePending = true;
    inventoryWatchPendingGame = campaign.game_name;
    const t = state.translations.gui?.inventory || {};
    document.querySelectorAll('.inventory-add-game').forEach(control => { control.disabled = true; });
    button.textContent = t.adding_game || 'Adding…';
    button.setAttribute('aria-busy', 'true');
    try {
        await queueSettingsWrite({}, campaign.game_name);
    } catch (_) {
        showToast(t.add_game_error || 'Could not save mining list. Try again.', 'error');
    } finally {
        const restoreFocus = hadFocus && (document.activeElement === button || document.activeElement === document.body);
        inventoryWatchSavePending = false;
        inventoryWatchPendingGame = null;
        renderInventory();
        if (restoreFocus) {
            // A group-header button returns focus to its own header; a card button to its card. If that
            // header or card went away during the save, focus stays with the game's visible toggle.
            const groupKey = button.id?.startsWith('inventory-group-add-') ? button.id.slice('inventory-group-add-'.length) : null;
            const target = (groupKey
                ? document.getElementById(button.id) || document.getElementById(`inventory-group-toggle-${groupKey}`)
                : document.getElementById(`inventory-add-${encodeURIComponent(campaignId)}`)
                    || document.getElementById(`inventory-toggle-${encodeURIComponent(campaignId)}`))
                || document.getElementById(inventoryGameToggles.get(inventoryGameKey(campaign)) ?? '');
            target?.focus();
        }
    }
}

// Stop or resume mining one campaign; the server adds/removes its ID atomically.
async function toggleCampaignIgnored(campaignId, button) {
    const campaign = state.campaigns[campaignId];
    const pending = state.ignoringCampaigns ??= new Set();
    if (!campaign || pending.has(campaignId)) return;
    const hadFocus = document.activeElement === button;
    const requested = campaign.ignored !== true;
    const t = state.translations.gui?.inventory || {};
    pending.add(campaignId);
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    try {
        const response = await fetch('/api/campaigns/ignore', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ campaign_id: campaignId, ignored: requested })
        });
        if (!response.ok) throw new Error('ignore_failed');
        const data = await response.json();
        if (data.success !== true || !Array.isArray(data.ignored_campaigns)
            || data.ignored_campaigns.includes(campaignId) !== requested) throw new Error('ignore_failed');
        // The drops' ignore state follows with the next inventory update from the server.
        campaign.ignored = requested;
    } catch (_) {
        showToast(t.ignore_campaign_error || 'Could not update the ignored campaign. Try again.', 'error');
    } finally {
        const restoreFocus = hadFocus && (document.activeElement === button || document.activeElement === document.body);
        pending.delete(campaignId);
        renderInventory();
        if (restoreFocus) {
            const target = document.getElementById(button.id) || document.getElementById(`inventory-toggle-${encodeURIComponent(campaignId)}`);
            const visible = target && !target.closest('[hidden]') ? target
                : document.getElementById(inventoryGameToggles.get(inventoryGameKey(campaign)) ?? '');
            visible?.focus({ preventScroll: true });
        }
    }
}

function renderInventory() {
    updateDropArt();
    const container = document.getElementById('inventory-grid');
    const focusedId = container.contains(document.activeElement) ? document.activeElement.id : null;
    // The game of the focused control's outer card, so focus can stay with that game.
    const focusedGame = focusedId === null ? null
        : document.activeElement.closest('[data-game-key]')?.getAttribute('data-game-key') ?? null;
    container.replaceChildren();
    inventoryGameToggles.clear();

    const t = state.translations;
    const claimPolicy = state.settings?.auto_claim && displayedAutoClaim();
    const allCampaigns = Object.values(state.campaigns);

    // Apply filters
    const filters = getInventoryFilters();
    const campaigns = allCampaigns.filter(campaign => campaignMatchesFilters(campaign, filters));

    if (allCampaigns.length === 0) {
        const emptyMsg = t.gui?.inventory?.no_campaigns || 'No campaigns loaded yet...';
        container.replaceChildren(makeElement('p', { class: 'empty-message' }, emptyMsg));
        return;
    }

    if (campaigns.length === 0) {
        container.replaceChildren(makeElement('p', { class: 'empty-message' },
            t.gui?.inventory?.no_matching_campaigns || 'No campaigns match the current filters.'));
        return;
    }

    const columnCount = inventoryColumnCount(container);
    container.dataset.columns = String(columnCount);
    const columns = Array.from({ length: columnCount }, () => makeElement('div', { class: 'inventory-column' }));
    container.replaceChildren(...columns);

    const grouped = inventoryGroupingEnabled();
    const entries = grouped ? groupCampaignsByGame(campaigns) : campaigns.map(campaign => [campaign]);
    entries.forEach((group, index) => {
        const card = group.length > 1
            ? buildCampaignGroupCard(group, t, claimPolicy, focusedId)
            : buildCampaignCard(group[0], t, claimPolicy);
        if (grouped) {
            const gameKey = inventoryGameKey(group[0]);
            card.setAttribute('data-game-key', gameKey);
            inventoryGameToggles.set(gameKey, group.length > 1 ? `inventory-group-toggle-${gameKey}`
                : `inventory-toggle-${encodeURIComponent(group[0].id)}`);
        }
        columns[index % columnCount].appendChild(card);
    });
    if (focusedId) {
        const groupPrefix = ['inventory-group-link-', 'inventory-group-add-'].find(value => focusedId.startsWith(value));
        const prefix = ['inventory-add-', 'inventory-ignore-', 'inventory-link-', 'inventory-campaign-',
            'inventory-claim-mode-games-', 'inventory-claim-mode-campaigns-', 'inventory-held-']
            .find(value => focusedId.startsWith(value));
        let target = document.getElementById(focusedId)
            || (groupPrefix ? document.getElementById('inventory-group-toggle-' + focusedId.slice(groupPrefix.length)) : null)
            || (prefix ? document.getElementById('inventory-toggle-' + focusedId.slice(prefix.length).split(':')[0]) : null)
            // The control's campaign or group is gone, e.g. a group shrank to one card: stay with its game.
            || (inventoryGameToggles.has(focusedGame) ? document.getElementById(inventoryGameToggles.get(focusedGame)) : null);
        // A control inside a collapsed group cannot take focus; fall back to that group's toggle.
        let hiddenAncestor = target;
        while (hiddenAncestor && !hiddenAncestor.hidden) hiddenAncestor = hiddenAncestor.parentElement;
        if (hiddenAncestor?.id?.startsWith('inventory-group-items-')) {
            target = document.getElementById('inventory-group-toggle-' + hiddenAncestor.id.slice('inventory-group-items-'.length)) || target;
        }
        target?.focus({ preventScroll: true });
    }
}

// Groups keep the order of their first campaign, so the backend's mining priority still decides
// which game comes first.
function groupCampaignsByGame(campaigns) {
    const groups = new Map();
    for (const campaign of campaigns) {
        const key = campaign.game_id || campaign.game_name;
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(campaign);
    }
    return [...groups.values()];
}

// The id-safe key of a campaign's game, shared by its group and its outer card.
function inventoryGameKey(campaign) {
    return encodeURIComponent(campaign.game_id || campaign.game_name);
}

// A campaign's ids end in its encoded id, optionally followed by ':<drop id>'.
function idBelongsToCampaign(id, campaignId) {
    const encoded = encodeURIComponent(campaignId);
    return typeof id === 'string' && (id.endsWith('-' + encoded) || id.includes('-' + encoded + ':'));
}

function buildCampaignGroupCard(group, t, claimPolicy, focusedId = null) {
    const inv = t.gui?.inventory || {};
    const labels = inv.filters || {};
    const first = group[0];
    const key = inventoryGameKey(first);
    // Open the group when one of its campaigns is open or focused, e.g. when a second campaign for
    // that game turns a single card into a group, unless the user closed this group on purpose;
    // focus inside a closed group then falls back to its toggle.
    if (!collapsedInventoryGroups.has(key)
        && group.some(c => expandedInventoryCampaigns.has(c.id) || idBelongsToCampaign(focusedId, c.id))) {
        expandedInventoryGroups.add(key);
    }
    const expanded = expandedInventoryGroups.has(key);
    const contentId = `inventory-group-items-${key}`;
    const card = makeElement('div', { class: 'campaign-card campaign-group' });

    const gameDiv = makeElement('span', { class: 'campaign-game' }, '', el => {
        if (first.game_box_art_url) {
            const iconUrl = first.game_box_art_url.replace('{width}', '52').replace('{height}', '70');
            el.appendChild(makeImageElement(iconUrl, first.game_name, 'game-icon'));
        }
        const titles = makeElement('span', { class: 'campaign-titles' });
        titles.appendChild(makeElement('strong', { class: 'campaign-game-name', title: first.game_name }, first.game_name));
        titles.appendChild(makeElement('span', { class: 'campaign-subtitle campaign-group-count' },
            (inv.group_campaigns || '{count} campaigns').replace('{count}', String(group.length))));
        el.appendChild(titles);
    });

    // Second row: how many campaigns per status, and the soonest end of an active one.
    const summary = makeElement('span', { class: 'campaign-date-range campaign-group-summary' });
    const counts = [
        [group.filter(c => c.active).length, labels.active || 'Active'],
        [group.filter(c => c.upcoming).length, labels.upcoming || 'Upcoming'],
        [group.filter(c => c.expired).length, labels.expired || 'Expired'],
    ].filter(([count]) => count > 0).map(([count, label]) => `${label}: ${count}`);
    if (counts.length) summary.appendChild(makeElement('span', {}, counts.join(' · ')));
    const soonestEnd = group.filter(c => c.active && c.ends_at)
        .map(c => new Date(c.ends_at)).filter(d => !Number.isNaN(d.getTime()))
        .sort((a, b) => a - b)[0];
    if (soonestEnd) {
        const label = inv.ends || 'Ends: {time}';
        summary.appendChild(makeElement('time', { datetime: soonestEnd.toISOString(), title: label.replace('{time}', soonestEnd.toLocaleString()) },
            label.replace('{time}', soonestEnd.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }))));
    }

    // Open rewards count toward the group but do not report game account linking.
    const knownLinks = group.filter(c => typeof c.linked === 'boolean');
    const unlinked = knownLinks.filter(c => !c.linked);

    const toggle = makeElement('button', { type: 'button', class: 'campaign-toggle',
        id: `inventory-group-toggle-${key}`, 'aria-expanded': expanded, 'aria-controls': contentId });
    toggle.setAttribute('aria-label', `${first.game_name} — ${(inv.group_campaigns || '{count} campaigns').replace('{count}', String(group.length))}`);
    toggle.appendChild(makeElement('span', { class: 'campaign-chevron', 'aria-hidden': 'true' }));
    const controls = makeElement('div', { class: 'campaign-controls' });
    if (knownLinks.length) {
        const badgeText = unlinked.length === 0 ? (labels.linked || 'Linked')
            : unlinked.length === knownLinks.length ? (labels.not_linked || 'Not Linked')
                : `${labels.not_linked || 'Not Linked'} (${unlinked.length}/${knownLinks.length})`;
        controls.appendChild(makeElement('span', {
            class: `campaign-badge ${unlinked.length ? 'not-linked' : 'linked'}`
        }, badgeText));
    }
    controls.appendChild(toggle);

    const addLabel = inv.add_game || 'Add to mining list';
    const linkLabel = inv.link_account || 'Link account';
    const actions = makeElement('div', {
        class: 'campaign-actions', 'data-add-label': addLabel, 'data-link-label': linkLabel,
    });
    const addTarget = group.find(c => canAddInventoryGame(c) || isInventoryAddPending(c));
    if (addTarget) {
        const add = makeElement('button', { type: 'button', class: 'inventory-add-game', id: `inventory-group-add-${key}` },
            isInventoryAddPending(addTarget) ? (inv.adding_game || 'Adding…') : addLabel);
        add.disabled = inventoryWatchSavePending;
        add.addEventListener('click', () => addInventoryGame(addTarget.id, add));
        actions.appendChild(add);
    }
    const linkTarget = unlinked.find(c => c.link_url);
    if (linkTarget) {
        actions.appendChild(makeElement('a', { id: `inventory-group-link-${key}`, href: linkTarget.link_url,
            target: '_blank', rel: 'noopener noreferrer', class: 'link-account-btn' }, linkLabel));
    }

    const overview = makeElement('div', { class: 'campaign-overview' });
    overview.append(gameDiv, summary, controls, actions);

    const content = makeElement('div', { class: 'campaign-content campaign-group-items', id: contentId });
    content.hidden = !expanded;
    group.forEach(campaign => content.appendChild(buildCampaignCard(campaign, t, claimPolicy)));

    toggle.addEventListener('click', () => {
        const open = toggle.getAttribute('aria-expanded') !== 'true';
        if (open) {
            expandedInventoryGroups.add(key);
            collapsedInventoryGroups.delete(key);
        } else {
            expandedInventoryGroups.delete(key);
            collapsedInventoryGroups.add(key);
        }
        toggle.setAttribute('aria-expanded', String(open));
        content.hidden = !open;
    });
    overview.addEventListener('click', event => {
        if (!event.target.closest('a, button, .campaign-badge') && !getSelection()?.toString()) toggle.click();
    });
    card.replaceChildren(overview, content);
    return card;
}

function buildCampaignCard(campaign, t, claimPolicy) {
    const card = document.createElement('div');
    card.className = 'campaign-card';
    const expanded = expandedInventoryCampaigns.has(campaign.id);
    const contentId = `inventory-rewards-${encodeURIComponent(campaign.id)}`;

    let statusClass = '';
    let statusText = '';
    if (campaign.active) {
        statusClass = 'active';
        statusText = t.gui?.inventory?.status?.active || 'Active';
    } else if (campaign.upcoming) {
        statusClass = 'upcoming';
        statusText = t.gui?.inventory?.status?.upcoming || 'Upcoming';
    } else if (campaign.expired) {
        statusClass = 'expired';
        statusText = t.gui?.inventory?.status?.expired || 'Expired';
    }

    const claimedText = t.gui?.inventory?.status?.claimed || 'Claimed';
    const ignoredText = t.gui?.inventory?.status?.ignored || 'Ignored';
    const skippedText = t.gui?.inventory?.status?.skipped || 'Skipped';
    const claimedCountText = t.gui?.inventory?.claimed_drops || 'claimed';

    // Build drops elements
    const dropsEl = makeElement('div', { class: 'campaign-drops' });
    campaign.drops.forEach(drop => {
        let policyClass = '';
        let policyStatus = '';
        let policyReason = '';
        if (drop.is_ignored && !drop.claim_held) {
            policyClass = ' ignored';
            policyStatus = `⊘ ${ignoredText}`;
            if (drop.ignored_reason === 'keyword') {
                const template = t.gui?.inventory?.ignored_keyword_reason || 'Ignored by keyword: {keyword}';
                policyReason = template.replace('{keyword}', drop.ignored_keyword || '');
            } else if (drop.ignored_reason === 'precondition') {
                const template = t.gui?.inventory?.ignored_precondition_reason || 'Ignored because it depends on {drop}';
                policyReason = template.replace('{drop}', drop.ignored_precondition || '');
            } else if (drop.ignored_reason === 'campaign') {
                policyReason = t.gui?.inventory?.ignored_campaign_reason || 'Ignored because you ignored this campaign';
            }
        } else if (drop.is_skipped && !drop.claim_held) {
            policyClass = ' skipped';
            policyStatus = `⊘ ${skippedText}`;
            policyReason = t.gui?.inventory?.skipped_branch_reason || 'Skipped because no mineable reward depends on this drop.';
        }

        const dropItem = makeElement('div', {
            class: `drop-item${drop.is_claimed ? ' claimed' : ''}${drop.can_claim ? ' active' : ''}${policyClass}`,
            ...(policyReason ? { title: policyReason } : {}),
        });
        if (drop.name !== campaign.name) {
            dropItem.appendChild(makeElement('div', { class: 'drop-item-header' }, null, header =>
                header.appendChild(makeElement('strong', { class: 'drop-item-info' }, drop.name))));
        }
        const benefitsList = makeElement('div', { class: 'benefits-list' });
        if (drop.benefits && drop.benefits.length > 0) {
            drop.benefits.forEach(benefit => {
                benefitsList.appendChild(
                    makeElement('div', { class: 'benefit-item' }, '', el => {
                        if (benefit.image_url) {
                            el.appendChild(makeImageElement(benefit.image_url, benefit.name, 'benefit-icon'));
                        }
                        el.appendChild(makeElement('div', { class: 'benefit-info' }, '', el2 => {
                            el2.appendChild(makeElement('span', { class: 'benefit-name' }, benefit.name));
                            const labels = t.gui?.inventory?.filters || {};
                            const benefitLabel = { DIRECT_ENTITLEMENT: labels.item, BADGE: labels.badge,
                                EMOTE: labels.emote, UNKNOWN: labels.other }[benefit.type] || labels.other || 'Other';
                            el2.appendChild(makeElement('span', { class: 'benefit-type' }, benefitLabel));
                        }));
                    })
                );
            });
        }
        dropItem.appendChild(benefitsList);
        dropItem.appendChild(makeDropProgressBar(drop));
        dropItem.appendChild(makeElement('div', {}, `${drop.current_minutes} / ${drop.required_minutes} minutes (${dropPercent(drop)}%)`));
        if (Number.isInteger(drop.reward_grants)) {
            const grantsTemplate = t.gui?.inventory?.reward_grants || 'Times earned: {count}';
            dropItem.appendChild(makeElement('div', { class: 'drop-reward-grants' },
                grantsTemplate.replace('{count}', String(drop.reward_grants))));
        }
        if (drop.is_claimed) {
            dropItem.appendChild(makeElement('div', {}, `✓ ${claimedText}`));
        } else if (drop.claim_held) {
            dropItem.appendChild(makeElement('a', {
                id: `inventory-held-${encodeURIComponent(campaign.id)}:${encodeURIComponent(drop.id)}`,
                href: 'https://www.twitch.tv/drops/inventory', target: '_blank', rel: 'noopener noreferrer',
                class: 'drop-claim-link',
            }, t.gui?.auto_claim?.held || 'Ready to claim on Twitch'));
        } else if (drop.waiting_for_claim) {
            dropItem.appendChild(makeElement('div', {class: 'drop-policy-status'},
                t.gui?.auto_claim?.waiting || 'Waiting for a prerequisite to be claimed'));
        } else if (policyStatus) {
            dropItem.appendChild(makeElement('div', { class: 'drop-policy-status' }, policyStatus));
        }
        dropsEl.appendChild(dropItem);
    });

    // Campaign name link
    const campaignNameLink = makeElement('a', { id: `inventory-campaign-${encodeURIComponent(campaign.id)}`, href: campaign.campaign_url, target: '_blank', rel: 'noopener noreferrer', class: 'campaign-name-link', title: campaign.name }, '', el => {
        el.appendChild(makeElement('span', { class: 'campaign-name-text' }, campaign.name));
        el.appendChild(makeElement('span', { class: 'external-link-icon' }, '🔗'));
    });

    const campaignGameDiv = makeElement('span', { class: 'campaign-game' }, '', el => {
        if (campaign.game_box_art_url) {
            const iconUrl = campaign.game_box_art_url.replace('{width}', '52').replace('{height}', '70');
            el.appendChild(makeImageElement(iconUrl, campaign.game_name, 'game-icon'));
        }
        const titles = makeElement('span', { class: 'campaign-titles' });
        titles.appendChild(makeElement('strong', { class: 'campaign-game-name', title: campaign.game_name }, campaign.game_name));
        campaignNameLink.className += ' campaign-subtitle';
        titles.appendChild(campaignNameLink);
        el.appendChild(titles);
    });

    const overview = makeElement('div', { class: 'campaign-overview' });
    const toggle = makeElement('button', { type: 'button', class: 'campaign-toggle',
        id: `inventory-toggle-${encodeURIComponent(campaign.id)}`,
        'aria-expanded': expanded, 'aria-controls': contentId });
    toggle.setAttribute('aria-label', `${campaign.game_name} — ${campaign.name}`);
    overview.appendChild(campaignGameDiv);
    const dates = makeElement('span', { class: 'campaign-date-range' });
    for (const [field, key, fallback] of [['starts_at', 'starts', 'Starts: {time}'], ['ends_at', 'ends', 'Ends: {time}']]) {
        const date = new Date(campaign[field]);
        if (!campaign[field] || Number.isNaN(date.getTime())) continue;
        const label = t.gui?.inventory?.[key] || fallback;
        dates.appendChild(makeElement('time', { datetime: campaign[field], title: label.replace('{time}', date.toLocaleString()) },
            label.replace('{time}', date.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }))));
    }
    if (campaign.active || campaign.upcoming || campaign.ignored === true) {
        const ignored = campaign.ignored === true;
        const ignore = makeElement('button', {
            type: 'button', class: `inventory-ignore-campaign${ignored ? ' ignored' : ''}`,
            id: `inventory-ignore-${encodeURIComponent(campaign.id)}`,
        }, ignored ? (t.gui?.inventory?.unignore_campaign || 'Mine this campaign')
            : (t.gui?.inventory?.ignore_campaign || 'Ignore campaign'));
        ignore.setAttribute('aria-label', `${ignore.textContent} — ${campaign.name}`);
        ignore.disabled = state.ignoringCampaigns?.has(campaign.id) === true;
        if (ignore.disabled) ignore.setAttribute('aria-busy', 'true');
        ignore.addEventListener('click', () => toggleCampaignIgnored(campaign.id, ignore));
        dates.appendChild(ignore);
    }
    overview.appendChild(dates);
    toggle.appendChild(makeElement('span', { class: 'campaign-chevron', 'aria-hidden': 'true' }));
    const controls = makeElement('div', { class: 'campaign-controls' });
    if (typeof campaign.linked === 'boolean') {
        controls.appendChild(makeElement('span', {
            class: `campaign-badge ${campaign.linked ? 'linked' : 'not-linked'}`
        }, campaign.linked ? (t.gui?.inventory?.filters?.linked || 'Linked')
            : (t.gui?.inventory?.filters?.not_linked || 'Not Linked')));
    }
    controls.appendChild(toggle);
    overview.appendChild(controls);
    const addLabel = t.gui?.inventory?.add_game || 'Add to mining list';
    const linkLabel = t.gui?.inventory?.link_account || 'Link account';
    const actions = makeElement('div', {
        class: 'campaign-actions', 'data-add-label': addLabel, 'data-link-label': linkLabel,
    });
    if (canAddInventoryGame(campaign) || isInventoryAddPending(campaign)) {
        const add = makeElement('button', { type: 'button', class: 'inventory-add-game' },
            isInventoryAddPending(campaign) ? (t.gui?.inventory?.adding_game || 'Adding…')
                : addLabel);
        add.disabled = inventoryWatchSavePending;
        add.id = `inventory-add-${encodeURIComponent(campaign.id)}`;
        add.addEventListener('click', () => addInventoryGame(campaign.id, add));
        actions.appendChild(add);
    }
    if (campaign.linked === false && campaign.link_url) {
        const link = makeElement('a', { id: `inventory-link-${encodeURIComponent(campaign.id)}`, href: campaign.link_url, target: '_blank', rel: 'noopener noreferrer', class: 'link-account-btn' },
            linkLabel);
        actions.appendChild(link);
    }
    overview.appendChild(actions);

    const campaignStatus = makeElement('div', { class: 'campaign-status' }, '', el => {
        el.appendChild(makeElement('span', {}, statusText));
        let countText = `${campaign.claimed_drops} / ${campaign.total_drops} ${claimedCountText}`;
        if (campaign.ignored_drops > 0) {
            const ignoredCount = t.gui?.inventory?.ignored_drops || '{count} ignored';
            countText += ` · ${ignoredCount.replace('{count}', campaign.ignored_drops)}`;
        }
        if (campaign.skipped_drops > 0) {
            const skippedCount = t.gui?.inventory?.skipped_drops || '{count} skipped';
            countText += ` · ${skippedCount.replace('{count}', campaign.skipped_drops)}`;
        }
        el.appendChild(makeElement('span', {}, countText));
    });

    const campaignInfo = makeElement('div', { class: 'campaign-info' });
    campaignInfo.appendChild(campaignStatus);

    const content = makeElement('div', { class: 'campaign-content', id: contentId });
    content.hidden = !expanded;
    content.appendChild(campaignInfo);
    if (claimPolicy && typeof campaign.game_id === 'string') {
        const modes = makeElement('div', {class: 'campaign-claim-modes'});
        modes.appendChild(makeClaimModeSelect(campaign, 'games', claimPolicy));
        modes.appendChild(makeClaimModeSelect(campaign, 'campaigns', claimPolicy));
        content.appendChild(modes);
    }
    content.appendChild(dropsEl);
    toggle.addEventListener('click', () => {
        const open = toggle.getAttribute('aria-expanded') !== 'true';
        if (open) expandedInventoryCampaigns.add(campaign.id);
        else expandedInventoryCampaigns.delete(campaign.id);
        toggle.setAttribute('aria-expanded', String(open));
        content.hidden = !open;
    });
    // The whole overview opens the card; its links and buttons keep their own actions.
    overview.addEventListener('click', event => {
        if (!event.target.closest('a, button, .campaign-badge') && !getSelection()?.toString()) toggle.click();
    });
    card.replaceChildren(overview, content);
    return card;
}

function updateLoginStatus(data) {
    state.login = data;
    if (state.predictions) syncPredictionUser();
    const statusEl = document.getElementById('login-status');
    const t = state.translations;
    if (data.user_id) {
        const userIdLabel = t.gui?.login?.user_id_label || 'User ID:';
        const loggedIn = t.login?.status?.logged_in || 'Logged in';
        statusEl.textContent = `${loggedIn} (${userIdLabel} ${data.user_id})`;
        statusEl.style.color = 'var(--success-color)';
    } else {
        statusEl.textContent = t.login?.status?.required || 'Login required';
        statusEl.style.color = 'var(--text-secondary)';
    }
    statusEl.title = statusEl.textContent;
    const avatarEl = document.getElementById('user-avatar');
    if (avatarEl) {
        const avatarUrl = data.avatar_url;
        if (typeof avatarUrl === 'string' && avatarUrl.startsWith('https://')) {
            avatarEl.textContent = '';
            avatarEl.style.backgroundImage = `url("${avatarUrl}")`;
        } else {
            const displayName = data.username || data.user_name || data.name || '';
            avatarEl.textContent = displayName ? String(displayName)[0].toUpperCase() : '';
            avatarEl.style.backgroundImage = '';
        }
        avatarEl.classList.toggle('logged-in', Boolean(data.user_id));
        avatarEl.classList.toggle('avatar-image', Boolean(data.user_id) && typeof avatarUrl === 'string' && avatarUrl.startsWith('https://'));
    }
    globalThis.browserLoginPanel?.updateLogin(data);
}

function reconcileNotificationEvents(settings) {
    // A full settings update or POST response can arrive after a newer save.
    const revision = state.settings.notification_events_revision ?? -1;
    if ((settings.notification_events_revision ?? -1) < revision) {
        return {
            ...settings,
            notification_events: state.settings.notification_events,
            notification_events_revision: revision,
        };
    }
    return settings;
}

function renderNotificationEvents() {
    const events = state.settings.notification_events;
    const drop = document.getElementById('notify-drop_claimed');
    const release = document.getElementById('notify-new_release');
    if (drop && !drop.disabled) drop.checked = events?.drop_claimed !== false;
    if (release && !release.disabled) release.checked = events?.new_release === true;
    const ending = document.getElementById('notify-campaign_ending');
    if (ending && !ending.disabled) ending.checked = events?.campaign_ending === true;
    const problems = document.getElementById('notify-mining_problems');
    if (problems && !problems.disabled) problems.checked = events?.mining_problems === true;
}

function reconcileMiningOptIns(settings, authoritative, changedFields) {
    const revision = state.settings.mining_opt_ins_revision ?? -1;
    const incoming = settings.mining_opt_ins_revision;
    const keys = ['allow_unlinked_campaigns', 'prefer_followed_channels', 'prefer_small_streamers'];
    if (Number.isSafeInteger(incoming) && incoming >= 0 && incoming >= revision
        && keys.every(key => typeof settings[key] === 'boolean')) {
        return settings;
    }
    const next = {...settings, mining_opt_ins_revision: state.settings.mining_opt_ins_revision};
    for (const key of keys) {
        // Older servers did not attach a revision. Trust only their explicit writes
        // and complete settings updates until a versioned snapshot arrives.
        const acceptLegacy = revision < 0 && incoming === undefined
            && (authoritative || changedFields.includes(key)) && typeof settings[key] === 'boolean';
        if (!acceptLegacy) next[key] = state.settings[key];
    }
    return next;
}

// Only initial state, socket updates and a field's own POST can confirm its value.
function acceptsSettingsRevision(settings, key, authoritative, restarted = false) {
    const revision = settings[key];
    return authoritative && (Number.isSafeInteger(revision)
        ? revision >= (restarted ? 0 : state.settings[key] ?? 0)
        : revision === undefined && state.settings[key] === undefined);
}

function acceptInventoryGrouping(settings, authoritative) {
    const source = acceptsSettingsRevision(settings, 'inventory_group_by_game_revision', authoritative)
        && typeof settings.inventory_group_by_game === 'boolean' ? settings : state.settings;
    return {
        inventory_group_by_game: source.inventory_group_by_game,
        inventory_group_by_game_revision: source.inventory_group_by_game_revision,
    };
}

// A list setting with its own text box (`excluded_games` in #excluded-games) and revision.
function acceptListSetting(key, settings, authoritative) {
    const current = state.settings;
    const revisionKey = `${key}_revision`;
    const instance = state.pauseInstance ?? null;
    const restarted = (state[`${key}_instance`] ?? null) !== instance;
    if ((settings.idle_instance_id ?? null) === instance && Array.isArray(settings[key])
        && acceptsSettingsRevision(settings, revisionKey, authoritative, restarted)) {
        if (restarted) {
            // A restored miner may have lower revisions. Detach writes queued for the old miner.
            state[`${key}_instance`] = instance;
            state[`${key}_save`] = null;
        }
        const box = document.getElementById(key.replaceAll('_', '-'));
        if (box && !state[`${key}_save`]) {
            // Focus alone is not an edit. Reconnects must replace a pristine list.
            if (restarted || !current[key] || box.value === current[key].join('\n')) {
                box.value = settings[key].join('\n');
            }
            box.disabled = false;
        }
        return {[key]: settings[key], [revisionKey]: settings[revisionKey]};
    }
    return {[key]: current[key], [revisionKey]: current[revisionKey]};
}

function acceptAdvancedSetting(key, settings, authoritative) {
    const revision = `${key}_revision`;
    const instance = state.pauseInstance ?? null;
    const restarted = state[`${key}_instance`] !== instance;
    if (restarted) {
        state[`${key}_instance`] = instance;
        state[`${key}_saving`] = false;
    }
    const accept = authoritative && (settings.idle_instance_id ?? null) === instance
        && Number.isSafeInteger(settings[revision]) && settings[revision] >= 0
        && typeof settings[key] === 'boolean'
        && (restarted || settings[revision] >= (state.settings[revision] ?? 0));
    const source = accept ? settings : restarted ? {} : state.settings;
    const input = document.getElementById(key.replaceAll('_', '-'));
    if (input && !state[`${key}_saving`]) {
        input.disabled = typeof source[key] !== 'boolean';
        input.checked = source[key] === true;
    }
    return {[key]: source[key], [revision]: source[revision]};
}

function updateSettingsUI(settings, authoritative = false, changedFields = []) {
    if (authoritative && settings.predictions) renderPredictions(settings.predictions);
    // Initial loads/socket updates own the watch list; unrelated partial-save replies do not.
    if (!authoritative && Array.isArray(state.settings.games_to_watch)) {
        settings = { ...settings, games_to_watch: state.settings.games_to_watch };
    } else {
        settings = reconcileGameWatchSettings(settings);
    }
    // Unrelated saves may return snapshots older than a completed priority write.
    if (!authoritative && !changedFields.includes('reward_priority') && Array.isArray(state.settings.reward_priority)) {
        settings = {...settings, reward_priority: state.settings.reward_priority};
    }
    // Reward-type checkboxes update state optimistically; only authoritative updates replace them.
    if (!authoritative && !changedFields.includes('mining_benefits') && state.settings.mining_benefits) {
        settings = {...settings, mining_benefits: state.settings.mining_benefits};
    }
    settings = reconcileMiningOptIns(settings, authoritative, changedFields);
    settings = {...settings, ...acceptAdvancedSetting('join_chat', settings, authoritative),
        ...acceptAdvancedSetting('join_raids', settings, authoritative)};
    if (!acceptsSettingsRevision(settings, 'cross_game_rewards_revision', authoritative)
        || !Array.isArray(settings.cross_game_rewards)) {
        settings = {...settings, cross_game_rewards:state.settings.cross_game_rewards,
            cross_game_rewards_revision:state.settings.cross_game_rewards_revision};
    }
    settings = {...settings, ...acceptInventoryGrouping(settings, authoritative)};
    for (const key of ['excluded_games', 'idle_channels', 'preferred_channels', 'preferred_stream_tags']) {
        Object.assign(settings, acceptListSetting(key, settings, authoritative));
    }
    if (settings.auto_claim || state.settings.auto_claim) {
        settings = {...settings, ...acceptAutoClaimSettings(settings)};
    }
    state.settings = reconcileNotificationEvents(settings);
    if (state.settings.auto_claim) updateAutoClaimControl();
    const allowUnlinked = document.getElementById('allow-unlinked-campaigns');
    if (allowUnlinked && !allowUnlinked.disabled) allowUnlinked.checked = settings.allow_unlinked_campaigns === true;
    const preferFollowed = document.getElementById('prefer-followed-channels');
    if (preferFollowed && !preferFollowed.disabled) preferFollowed.checked = settings.prefer_followed_channels === true;
    const preferSmall = document.getElementById('prefer-small-streamers');
    if (preferSmall && !preferSmall.disabled) preferSmall.checked = settings.prefer_small_streamers === true;
    renderNotificationEvents();
    document.getElementById('dark-mode').checked = settings.dark_mode || false;
    document.getElementById('priority-list-only').checked = settings.priority_list_only !== false;
    applyInventoryViewMode(settings.inventory_list_view || false);
    document.getElementById('connection-quality').value = settings.connection_quality || 1;
    document.getElementById('minimum-refresh-interval').value = settings.minimum_refresh_interval_minutes || 30;

    const miningHours = settings.mining_hours || { mode: 'always', start: '08:00', end: '22:00' };
    const rangeMode = miningHours.mode === 'range';
    document.getElementById('mining-hours-always').checked = !rangeMode;
    document.getElementById('mining-hours-range').checked = rangeMode;
    document.getElementById('mining-hours-start').value = miningHours.start || '08:00';
    document.getElementById('mining-hours-end').value = miningHours.end || '22:00';
    toggleMiningHoursRange(rangeMode);

    const dropBlacklist = document.getElementById('drop-name-blacklist');
    if (dropBlacklist) {
        dropBlacklist.value = Array.isArray(settings.drop_name_blacklist)
            ? settings.drop_name_blacklist.join('\n')
            : '';
    }

    // Update proxy settings and indicator
    const proxyUrl = settings.proxy || '';
    const proxyInput = document.getElementById('proxy-url');
    if (proxyInput) proxyInput.value = proxyUrl;

    const proxyIndicator = document.getElementById('proxy-indicator');
    if (proxyIndicator) {
        proxyIndicator.style.display = proxyUrl ? 'inline-flex' : 'none';
        proxyIndicator.title = proxyUrl ? `Proxy active: ${proxyUrl}` : 'Proxy disabled';
    }

    const discordWebhookInput = document.getElementById('discord-webhook-url');
    if (discordWebhookInput) {
        // Snapshots contain a mask, not the destination currently being edited.
        discordWebhookInput.placeholder = settings.discord_configured
            ? '••••••••' : 'https://discord.com/api/webhooks/ID/TOKEN';
    }

    // Populate Telegram fields if present in settings (the server never
    // echoes the stored bot token; it returns a mask placeholder instead).
    const botTokenInput = document.getElementById('telegram-bot-token');
    const chatIdInput = document.getElementById('telegram-chat-id');
    if (botTokenInput) {
        botTokenInput.value = '';
        if (settings.telegram_configured) {
            botTokenInput.placeholder = '••••••••';
        }
    }
    if (chatIdInput) chatIdInput.value = settings.telegram_chat_id || '';

    // Update language dropdown if we have the current language
    if (settings.language) {
        const languageSelect = document.getElementById('language');
        if (languageSelect) {
            languageSelect.value = settings.language;
        }
    }

    if (settings.dark_mode) {
        document.body.classList.add('dark-mode');
    } else {
        document.body.classList.remove('dark-mode');
    }

    // Update available games if provided in settings
    if (settings.games_available) {
        availableGames = new Set(settings.games_available);
    }

    // Restore inventory filters from settings
    if (settings.inventory_filters) {
        document.getElementById('filter-active').checked = settings.inventory_filters.show_active || false;
        document.getElementById('filter-link-status').value = settings.inventory_filters.link_status || 'all';
        document.getElementById('filter-upcoming').checked = settings.inventory_filters.show_upcoming || false;
        document.getElementById('filter-expired').checked = settings.inventory_filters.show_expired || false;
        document.getElementById('filter-finished').checked = settings.inventory_filters.show_finished || false;

        // Restore selected games array
        selectedInventoryGames = Array.isArray(settings.inventory_filters.game_name_search)
            ? [...settings.inventory_filters.game_name_search]
            : [];  // Handle old string format gracefully
        updateGameTagsDisplay();

        // Restore benefit type filters (default to true if not set)
        if (document.getElementById('filter-benefit-item')) document.getElementById('filter-benefit-item').checked = settings.inventory_filters.show_benefit_item !== false;
        if (document.getElementById('filter-benefit-badge')) document.getElementById('filter-benefit-badge').checked = settings.inventory_filters.show_benefit_badge !== false;
        if (document.getElementById('filter-benefit-emote')) document.getElementById('filter-benefit-emote').checked = settings.inventory_filters.show_benefit_emote !== false;
        if (document.getElementById('filter-benefit-other')) document.getElementById('filter-benefit-other').checked = settings.inventory_filters.show_benefit_other !== false;
    }

    // Reward types: mined checkboxes and optional preferred order
    if (typeof renderRewardPriority === 'function') renderRewardPriority(settings.reward_priority || []);


    // Update games to watch lists
    renderGamesToWatch();

    // Re-render channels list to apply filter based on updated games to watch
    renderChannels();

    // Re-render inventory to apply filters
    renderInventory();
    renderWantedOrderInfo();
}

function showManualGames(games) {
    const picker = document.getElementById('manual-picker');
    const game = document.getElementById('manual-game');
    const t = state.translations.gui?.channels || {};
    state.manualGames = [...games];
    picker.hidden = !games.length || state.paused === true;
    document.getElementById('manual-label').textContent = t.manual_excluded || 'Watch an excluded game once';
    game.replaceChildren(new Option(state.translations.gui?.history?.game || 'Game', ''),
        ...games.map(item => new Option(item.name, item.id)));
    game.disabled = false;
    document.getElementById('manual-choice').hidden = true;
    document.getElementById('manual-channel').setAttribute('aria-label', t.name || 'Channels');
    document.getElementById('manual-watch').textContent = t.manual_watch || 'Watch';
    document.getElementById('manual-result').textContent = '';
}

async function requestManualChannels(pick) {
    const game = document.getElementById('manual-game');
    const channel = document.getElementById('manual-channel');
    const choice = document.getElementById('manual-choice');
    const message = document.getElementById('manual-result');
    const t = state.translations.gui?.channels || {};
    const games = state.manualGames;
    if (game.disabled) return;
    const body = {game_id: Number(game.value)};
    if (pick) body.channel_id = Number(channel.value);
    choice.hidden = true;
    message.textContent = '';
    if (!game.value) return;
    game.disabled = true;
    message.textContent = '…';
    try {
        const response = await fetch('/api/channels/manual', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(body)
        });
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (games !== state.manualGames) return;
        message.textContent = '';
        if (pick) {
            game.value = '';
        } else if (data.channels.length) {
            channel.replaceChildren(...data.channels.map(item => new Option(item.name, item.id)));
            choice.hidden = false;
        } else {
            game.value = '';
            message.textContent = t.no_channels_for_games || 'No channels found for selected games...';
        }
    } catch {
        if (games !== state.manualGames) return;
        game.value = '';
        message.textContent = t.manual_unavailable || 'Channel unavailable. Check mining hours and pause, then retry.';
    } finally {
        if (games === state.manualGames) game.disabled = false;
    }
}

function updateManualModeUI(manualModeInfo) {
    showManualGames(manualModeInfo.excluded_games || []);
    const manualBadge = document.getElementById('manual-mode-badge');
    const autoBadge = document.getElementById('auto-mode-badge');
    const manualGameName = document.getElementById('manual-game-name');
    const manualControls = document.getElementById('manual-mode-controls');
    const manualModeGame = document.getElementById('manual-mode-game');

    if (manualModeInfo.active) {
        // Show manual mode badge, hide auto badge
        manualBadge.classList.remove('hidden');
        autoBadge.classList.add('hidden');
        manualGameName.textContent = manualModeInfo.game_name || '';

        // Show manual mode controls in drop progress section
        if (manualControls) {
            manualControls.classList.remove('hidden');
            if (manualModeGame) {
                manualModeGame.textContent = manualModeInfo.game_name || '';
            }
        }
    } else {
        // Hide manual mode badge, show auto badge
        manualBadge.classList.add('hidden');
        autoBadge.classList.remove('hidden');

        // Hide manual mode controls
        if (manualControls) {
            manualControls.classList.add('hidden');
        }
    }
}

// ==================== mining list Management ====================

let availableGames = new Set(); // All games from campaigns
let draggedElement = null;

socket.on('games_available', (data) => {
    availableGames = new Set(data.games || []);
    renderGamesToWatch();
});

// Account linking is per game, so a game counts as linked if any of its campaigns is.
// Skip campaigns that supply no account-link information.
function getGameLinkStatus() {
    const status = new Map();
    Object.values(state.campaigns).forEach(campaign => {
        if (!campaign.game_name || typeof campaign.linked !== 'boolean') return;
        const key = campaign.game_name.toLowerCase();
        status.set(key, status.get(key) === true || campaign.linked === true);
    });
    return status;
}

function linkStatusSignature(linkStatus) {
    const shown = new Set([...availableGames, ...(state.settings.games_to_watch || [])]
        .map(game => game.toLowerCase()));
    return Array.from(linkStatus.entries()).filter(([game]) => shown.has(game)).sort().join('|');
}

// Inventory updates arrive often while mining; rebuilding the lists would interrupt
// a drag or a priority edit, so only re-render when a game's link status changed.
let renderedLinkSignature = null;
function refreshGamesIfLinkStatusChanged() {
    if (linkStatusSignature(getGameLinkStatus()) !== renderedLinkSignature) {
        renderGamesToWatch();
    }
}

function makeGameLinkBadge(linkStatus, game) {
    const linked = linkStatus.get(game.toLowerCase());
    if (linked === undefined) return null;
    const t = state.translations.gui?.settings;
    return linked
        ? makeElement('span', { class: 'game-link-badge linked', title: t?.game_linked_title || 'Account is linked' }, t?.game_linked || 'LINKED')
        : makeElement('span', { class: 'game-link-badge not-linked', title: t?.game_not_linked_title || 'Account is not linked' }, t?.game_not_linked || 'NOT LINKED');
}

function selectLinkedGames() {
    const linkStatus = getGameLinkStatus();
    const existing = state.settings.games_to_watch || [];
    const selected = new Set(existing.map(game => game.toLowerCase()));
    const newGames = Array.from(availableGames).sort((a, b) => a.localeCompare(b)).filter(game => {
        const key = game.toLowerCase();
        if (selected.has(key) || linkStatus.get(key) !== true) return false;
        selected.add(key);
        return true;
    });
    if (newGames.length === 0) return;

    state.settings.games_to_watch = [...existing, ...newGames];
    saveSettings();
}

function renderGamesToWatch() {
    const focused = document.activeElement?.id;
    const selectedGames = state.settings.games_to_watch || [];
    const filterText = document.getElementById('games-filter')?.value.toLowerCase() || '';
    const linkFilter = document.getElementById('games-link-filter')?.value || 'all';
    const linkStatus = getGameLinkStatus();
    renderedLinkSignature = linkStatusSignature(linkStatus);

    // Render selected games (sortable)
    renderSelectedGames(selectedGames, linkStatus);

    // Render available games (checkboxes for unselected games)
    const selectedKeys = new Set(selectedGames.map(game => game.toLowerCase()));
    const unselectedGames = Array.from(availableGames)
        .filter(game => !selectedKeys.has(game.toLowerCase()))
        .filter(game => game.toLowerCase().includes(filterText))
        .filter(game => {
            const linked = linkStatus.get(game.toLowerCase());
            if (linkFilter === 'linked') return linked === true;
            if (linkFilter === 'not_linked') return linked === false;
            return true;
        })
        // Linked games first, then the rest; alphabetical within each group
        .sort((a, b) => {
            const aLinked = linkStatus.get(a.toLowerCase()) === true;
            const bLinked = linkStatus.get(b.toLowerCase()) === true;
            return (bLinked - aLinked) || a.localeCompare(b);
        });

    renderAvailableGames(unselectedGames, filterText, linkStatus, linkFilter);
    const control = focused && document.activeElement?.id !== focused ? document.getElementById(focused) : null;
    if (control && !control.disabled) control.focus();
}

function renderSelectedGames(games, linkStatus = getGameLinkStatus()) {
    const container = document.getElementById('selected-games-list');
    if (!container) return;

    const t = state.translations;
    container.innerHTML = '';

    if (games.length === 0) {
        const emptyMsg = t.gui?.settings?.no_games_selected || 'No games selected. Check games below to add them.';
        container.replaceChildren(makeElement('p', { class: 'empty-message' }, emptyMsg));
        return;
    }

    games.forEach((game, index) => {
        const div = document.createElement('div');
        div.className = 'sortable-item';
        div.draggable = true;
        div.dataset.game = game;
        const priorityInput = makeElement('input', {
            type: 'number',
            id: `game-priority-${encodeURIComponent(game)}`,
            class: 'priority-input',
            value: String(index + 1),
            min: '1',
            max: String(games.length),
            'aria-label': (t.gui?.settings?.game_priority || 'Priority for {game}').replace('{game}', game)
        });

        div.replaceChildren(
            makeElement('span', { class: 'drag-handle' }, '☰'),
            priorityInput,
            makeElement('span', { class: 'game-name' }, game),
            ...[makeGameLinkBadge(linkStatus, game)].filter(Boolean),
            makeElement('button', {
                class: 'remove-btn',
                id: `game-remove-${encodeURIComponent(game)}`,
                title: (t.gui?.settings?.remove_game || 'Remove {game}').replace('{game}', game),
                'aria-label': (t.gui?.settings?.remove_game || 'Remove {game}').replace('{game}', game)
            }, '✕')
        );

        // Event listener for priority change
        priorityInput.addEventListener('change', (e) => {
            const priority = Number(e.target.value);
            if (e.target.value.trim() && Number.isInteger(priority)) {
                changeGamePriority(game, priority - 1);
            } else {
                e.target.value = String(index + 1); // Reset on invalid
            }
        });

        // Event listener for the delete button
        const removeBtn = div.querySelector('.remove-btn');
        removeBtn.addEventListener('click', () => removeGameFromWatch(game));

        // Drag event handlers
        div.addEventListener('dragstart', handleDragStart);
        div.addEventListener('dragover', handleDragOver);
        div.addEventListener('drop', handleDrop);
        div.addEventListener('dragend', handleDragEnd);

        container.appendChild(div);
    });
}

function renderAvailableGames(games, filterText, linkStatus = getGameLinkStatus(), linkFilter = 'all') {
    const container = document.getElementById('available-games-list');
    if (!container) return;

    const t = state.translations;
    container.innerHTML = '';

    if (games.length === 0) {
        if (filterText || linkFilter !== 'all') {
            const emptyMsg = t.gui?.settings?.no_games_match || 'No games match your search.';
            const addHint = filterText
                ? (t.gui?.settings?.add_game_hint || ' Click "Add Game" to add it manually.')
                : '';
            container.replaceChildren(makeElement('p', { class: 'empty-message' }, `${emptyMsg}${addHint}`));
        } else {
            const emptyMsg = t.gui?.settings?.all_games_selected || 'All games are selected or no games available.';
            container.replaceChildren(makeElement('p', { class: 'empty-message' }, emptyMsg));
        }
        return;
    }

    games.forEach(game => {
        const label = document.createElement('label');
        label.className = 'game-checkbox';
        label.replaceChildren(
            makeElement('input', { type: 'checkbox', value: game, id: `game-available-${encodeURIComponent(game)}` }),
            makeElement('span', {}, game),
            ...[makeGameLinkBadge(linkStatus, game)].filter(Boolean),
        );

        const checkbox = label.querySelector('input[type="checkbox"]');
        checkbox.addEventListener('change', (e) => toggleGameWatch(game, e.target.checked));

        container.appendChild(label);
    });
}

// Drag and drop handlers
function handleDragStart(e) {
    draggedElement = e.target;
    e.target.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/html', e.target.innerHTML);
}

function handleDragOver(e) {
    return dragOverRows(e, '.sortable-item');
}

function handleWantedDragOver(e) {
    return dragOverRows(e, '.wanted-game-group');
}

function dragOverRows(e, selector) {
    // Links or images dragged from elsewhere on the page must not move rows.
    if (!draggedElement || draggedElement.closest(selector) !== draggedElement) return false;
    if (e.preventDefault) {
        e.preventDefault();
    }
    e.dataTransfer.dropEffect = 'move';

    const target = e.target.closest(selector);
    // Rows only move within their own list (Mining list, reward types or wanted queue).
    if (target && target !== draggedElement && target.parentNode === draggedElement?.parentNode) {
        const container = target.parentNode;
        const allItems = [...container.querySelectorAll(selector)];
        const draggedIndex = allItems.indexOf(draggedElement);
        const targetIndex = allItems.indexOf(target);
        if (!pointerPastMiddle(e, target, draggedIndex < targetIndex)) return false;

        if (draggedIndex < targetIndex) {
            target.parentNode.insertBefore(draggedElement, target.nextSibling);
        } else {
            target.parentNode.insertBefore(draggedElement, target);
        }
    }
    return false;
}

// Move only once the pointer crosses the target's middle in the direction of travel.
// Rows of different heights would otherwise swap back and forth under a still pointer.
function pointerPastMiddle(e, target, forward) {
    const rect = target.getBoundingClientRect?.();
    const from = draggedElement.getBoundingClientRect?.();
    if (!rect || !from || typeof e.clientX !== 'number' || typeof e.clientY !== 'number') return true;
    const sameRow = Math.abs(rect.top - from.top) < Math.min(rect.height, from.height) / 2;
    const position = sameRow ? e.clientX : e.clientY;
    const middle = sameRow ? rect.left + rect.width / 2 : rect.top + rect.height / 2;
    return forward ? position > middle : position < middle;
}

function handleDrop(e) {
    if (e.stopPropagation) {
        e.stopPropagation();
    }
    if (e.preventDefault) {
        e.preventDefault(); // never let the browser open a dropped link
    }
    return false;
}

function handleDragEnd(e) {
    e.target.classList.remove('dragging');
    draggedElement = null;

    // Update the order in state
    const container = document.getElementById('selected-games-list');
    const items = container.querySelectorAll('.sortable-item');
    const newOrder = Array.from(items).map(item => item.dataset.game);

    state.settings.games_to_watch = newOrder;

    saveSettings();
}

function toggleGameWatch(gameName, checked) {
    const games = state.settings.games_to_watch || [];

    if (checked && !games.includes(gameName)) {
        games.push(gameName);
    } else if (!checked) {
        const index = games.indexOf(gameName);
        if (index > -1) {
            games.splice(index, 1);
        }
    }

    state.settings.games_to_watch = games;
    saveSettings();
}

function changeGamePriority(gameName, newIndex) {
    if (!Number.isInteger(newIndex)) return;
    const games = [...(state.settings.games_to_watch || [])];
    const currentIndex = games.indexOf(gameName);

    if (currentIndex > -1) {
        games.splice(currentIndex, 1);

        // Ensure newIndex is within bounds
        newIndex = Math.max(0, Math.min(newIndex, games.length));
        games.splice(newIndex, 0, gameName);

        state.settings.games_to_watch = games;
        saveSettings();
    }
}

function removeGameFromWatch(gameName) {
    const games = state.settings.games_to_watch || [];
    const index = games.indexOf(gameName);
    if (index > -1) {
        games.splice(index, 1);
        state.settings.games_to_watch = games;
        saveSettings();
    }
}

function selectAllGames() {
    const existing = state.settings.games_to_watch || [];
    const selected = new Set(existing.map(game => game.toLowerCase()));
    const newGames = Array.from(availableGames).sort().filter(game => {
        const key = game.toLowerCase();
        if (selected.has(key)) return false;
        selected.add(key);
        return true;
    });
    
    state.settings.games_to_watch = [...existing, ...newGames];
    saveSettings();
}

function deselectAllGames() {
    if (!state.settings.games_to_watch || state.settings.games_to_watch.length === 0) {
        return;
    }
    
    const t = state.translations;
    const msg = t.gui?.settings?.deselect_all_warning || 'Are you sure you want to remove all games from your watch list?';
    
    showConfirmModal(msg, () => {
        state.settings.games_to_watch = [];
        saveSettings();
    });
}

function addGameFromSearch() {
    const searchInput = document.getElementById('games-filter');
    const searchLower = searchInput.value.trim().toLowerCase();

    if (!searchLower) {
        return;
    }

    let gameToAdd = searchInput.value.trim();
    let isManualAdd = true;
    let longerTitle = null;
    const matches = Array.from(availableGames).filter(g => g.toLowerCase().includes(searchLower));
    const exactMatch = matches.find(g => g.toLowerCase() === searchLower);

    if (exactMatch) {
        gameToAdd = exactMatch;
        isManualAdd = false;
    } else if (matches.length === 1) {
        // A whole title may also start a sequel or edition name. Never silently
        // substitute that longer title; ordinary fragments still resolve directly.
        const name = matches[0].toLowerCase();
        if (name.startsWith(searchLower) && /^[\s:–—-]/u.test(name.slice(searchLower.length))) {
            longerTitle = matches[0];
        } else {
            gameToAdd = matches[0];
            isManualAdd = false;
        }
    } else if (matches.length > 1) {
        // Multiple matches found and no exact match. Don't add to avoid ambiguity.
        const t = state.translations;
        const msg = t.gui?.settings?.multiple_games_found || 'Multiple games found for your search. Please be more specific.';
        showToast(msg, 'warning');
        return;
    }

    const games = state.settings.games_to_watch || [];
    
    // Check if already selected (case-insensitive)
    if (games.some(g => g.toLowerCase() === gameToAdd.toLowerCase())) {
        searchInput.value = ''; // Clear input if already added
        renderGamesToWatch(); // Just re-render to clear any filtering state if needed
        return;
    }

    const finishAdding = (gameName) => {
        // Confirmation can outlive a settings update; append to the current list.
        const current = state.settings.games_to_watch || [];
        if (current.some(game => game.toLowerCase() === gameName.toLowerCase())) return;
        state.settings.games_to_watch = [...current, gameName];

        // Add to available games set so it shows up in lists
        availableGames.add(gameName);

        // Clear search and update UI
        searchInput.value = '';
        saveSettings();
    };

    // Warn if adding manually
    if (isManualAdd) {
        const t = state.translations;
        let msg = t.gui?.settings?.manual_game_warning || '\"{game}\" is not in the available campaign list. Add it to mining list anyway?';
        msg = msg.replace('{game}', () => gameToAdd);
        const offerMatch = longerTitle && !games.some(game => game.toLowerCase() === longerTitle.toLowerCase());
        showConfirmModal(msg, () => finishAdding(gameToAdd), offerMatch ? {
            typed: gameToAdd,
            match: longerTitle,
            onMatch: () => finishAdding(longerTitle),
        } : null);
    } else {
        finishAdding(gameToAdd);
    }
}

function flashTitle() {
    const originalTitle = document.title;
    let count = 0;
    const interval = setInterval(() => {
        document.title = count % 2 === 0 ? '🔔 Attention!' : originalTitle;
        count++;
        if (count >= 10) {
            document.title = originalTitle;
            clearInterval(interval);
        }
    }, 1000);
}

// ==================== API Functions ====================

async function selectChannel(channelId) {
    try {
        const response = await fetch('/api/channels/select', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ channel_id: channelId })
        });

        if (!response.ok) {
            const errorData = await response.json();
            console.error('Failed to select channel:', errorData.detail || 'Unknown error');
            addConsoleLine(`Error selecting channel: ${errorData.detail || 'Unknown error'}`);
        }
    } catch (error) {
        console.error('Failed to select channel:', error);
        addConsoleLine(`Error selecting channel: ${error.message}`);
    }
}

function setPauseMenuOpen(open) {
    document.getElementById('pause-menu').hidden = !open;
    if (!state.paused) document.getElementById('pause-btn').setAttribute('aria-expanded', String(open));
}

function isPauseRevision(revision) {
    return Number.isSafeInteger(revision) && revision >= 0;
}

function isPauseInstance(instance) {
    return typeof instance === 'string' && /^[a-f0-9]{32}$/.test(instance);
}

function updatePauseUI(paused, revision, initial = false, instance) {
    if (typeof paused !== 'boolean' || (revision !== undefined && !isPauseRevision(revision))
        || (instance !== undefined && (!isPauseInstance(instance) || !isPauseRevision(revision)))) return;
    if (instance !== undefined) {
        if (state.pauseInstance !== instance) {
            if (state.pauseInstance != null) {
                if (!initial) return;
                state.pauseEpoch = (state.pauseEpoch || 0) + 1;
            }
            state.pauseServerRevision = null;
            state.pauseInstance = instance;
        }
    } else if (initial) {
        state.pauseEpoch = (state.pauseEpoch || 0) + 1;
        state.pauseServerRevision = null;
        state.pauseInstance = null;
    } else if (state.pauseInstance != null) {
        return;
    }
    if (isPauseRevision(revision)) {
        if (state.pauseServerRevision != null && revision <= state.pauseServerRevision) return;
        state.pauseServerRevision = revision;
    } else if (state.pauseServerRevision != null) {
        return;
    }
    state.pauseRevision = (state.pauseRevision || 0) + 1;
    state.paused = paused;
    if (state.manualGames?.length) showManualGames(state.manualGames);
    const button = document.getElementById('pause-btn');
    const t = state.translations.gui?.status || {};
    button.textContent = paused ? (t.resume || 'Resume') : `${t.pause || 'Pause'} ▾`;
    button.classList.toggle('paused', paused);
    setPauseMenuOpen(false);
    // Resume acts directly, so it is not a menu button.
    for (const [name, value] of [['aria-haspopup', 'menu'], ['aria-controls', 'pause-menu']]) {
        if (paused) button.removeAttribute(name);
        else button.setAttribute(name, value);
    }
    if (paused) button.removeAttribute('aria-expanded');
}

// Resume immediately when paused; otherwise open the duration menu.
function onPauseButton() {
    if (state.paused) {
        requestPause(false);
        return;
    }
    const menu = document.getElementById('pause-menu');
    setPauseMenuOpen(menu.hidden);
    if (!menu.hidden) menu.querySelector('[role="menuitem"]').focus();
}

function onPauseKeydown(event) {
    const button = document.getElementById('pause-btn');
    const menu = document.getElementById('pause-menu');
    if (button.disabled || state.paused) return;
    if (event.key === 'Escape' || event.key === 'Tab') {
        if (!menu.hidden) {
            if (event.key === 'Escape') event.preventDefault();
            setPauseMenuOpen(false);
            button.focus();
        }
        return;
    }
    const fromButton = event.target === button;
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)
        || (fromButton && !['ArrowDown', 'ArrowUp'].includes(event.key))) return;
    event.preventDefault();
    setPauseMenuOpen(true);
    const items = [...menu.querySelectorAll('[role="menuitem"]')];
    let index = items.indexOf(document.activeElement);
    if (event.key === 'Home' || (fromButton && event.key === 'ArrowDown')) index = 0;
    else if (event.key === 'End' || (fromButton && event.key === 'ArrowUp')) index = items.length - 1;
    else index = (index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
    items[index]?.focus();
}

async function requestPause(paused, duration = null) {
    const button = document.getElementById('pause-btn');
    if (button.disabled) return;
    const menu = document.getElementById('pause-menu');
    const restoreFocus = document.activeElement === button || menu.contains(document.activeElement);
    const localRevision = state.pauseRevision || 0;
    const epoch = state.pauseEpoch || 0;
    // Close first so menu items can't resubmit while the request is in flight.
    setPauseMenuOpen(false);
    button.disabled = true;
    let focusMoved = false;
    const onFocus = event => { if (event.target !== button) focusMoved = true; };
    const onPointer = () => { focusMoved = true; };
    const onKey = event => { if (event.key === 'Tab') focusMoved = true; };
    document.addEventListener('focusin', onFocus, true);
    document.addEventListener('pointerdown', onPointer, true);
    document.addEventListener('keydown', onKey, true);
    try {
        const response = await fetch('/api/pause', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ paused, duration })
        });
        if (!response.ok) throw new Error();
        const result = await response.json();
        if ((state.pauseEpoch || 0) !== epoch) return;
        if (result?.success !== true || typeof result.paused !== 'boolean'
            || (result.revision !== undefined && !isPauseRevision(result.revision))
            || (result.instance_id !== undefined && (!isPauseInstance(result.instance_id)
                || !isPauseRevision(result.revision)))) throw new Error();
        if (isPauseRevision(result.revision) || (state.pauseRevision || 0) === localRevision) {
            updatePauseUI(result.paused, result.revision, false, result.instance_id);
        }
    } catch {
        if ((state.pauseEpoch || 0) === epoch) {
            const message = state.translations.gui?.status?.pause_error || 'Failed to change pause state. Please try again.';
            addConsoleLine(message);
            showToast(message, 'error');
        }
    } finally {
        document.removeEventListener('focusin', onFocus, true);
        document.removeEventListener('pointerdown', onPointer, true);
        document.removeEventListener('keydown', onKey, true);
        button.disabled = false;
        if (restoreFocus && !focusMoved) button.focus();
    }
}

async function exitManualMode() {
    try {
        const response = await fetch('/api/mode/exit-manual', {
            method: 'POST'
        });

        const result = await response.json();
        if (!result.success) {
            console.log('Exit manual mode:', result.message || 'Already in automatic mode');
        }
    } catch (error) {
        console.error('Failed to exit manual mode:', error);
        addConsoleLine(`Error exiting manual mode: ${error.message}`);
    }
}

async function verifyProxy() {
    const proxyInput = document.getElementById('proxy-url');
    const proxyUrl = proxyInput ? proxyInput.value.trim() : '';
    const resultDiv = document.getElementById('proxy-verify-result');

    if (!resultDiv) return;

    // Reset display
    resultDiv.style.display = 'block';
    resultDiv.className = 'verify-result loading';
    resultDiv.textContent = 'Verifying connection...';

    if (!proxyUrl) {
        resultDiv.className = 'verify-result error';
        reportSettingsError(resultDiv, 'Please enter a proxy URL first.');
        return;
    }

    try {
        const response = await fetch('/api/settings/verify-proxy', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ proxy: proxyUrl })
        });

        const data = await response.json();

        if (data.success) {
            resultDiv.className = 'verify-result success';
            resultDiv.textContent = `✓ ${data.message}`;
        } else {
            resultDiv.className = 'verify-result error';
            reportSettingsError(resultDiv, `✗ ${data.message}`);
        }
    } catch (error) {
        resultDiv.className = 'verify-result error';
        reportSettingsError(resultDiv, `Error: ${error.message}`);
    }
}

function resetDiscordDraft() {
    state.discordActionPending?.abort();
    const input = document.getElementById('discord-webhook-url');
    if (input) input.value = '';
    const result = document.getElementById('discord-test-result');
    if (result) {
        result.style.display = 'none';
        result.textContent = '';
    }
}

async function saveDiscordSettings(webhookUrl, removeWebhook, signal) {
    const dc = state.translations.gui?.settings?.discord || {};
    try {
        const response = await fetch('/api/settings', {
            method: 'POST',
            signal,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ discord_webhook_url: webhookUrl, discord_remove_webhook: removeWebhook })
        });
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (data.success !== true || !data.settings) throw new Error();
        if (!signal.aborted) updateSettingsUI(data.settings);
    } catch (error) {
        throw new Error(dc.save_error || 'Failed to save Discord settings.');
    }
}

async function updateDiscordSettings(action) {
    if (state.discordActionPending) return;
    const input = document.getElementById('discord-webhook-url');
    const result = document.getElementById('discord-test-result');
    if (!result) return;
    const dc = state.translations.gui?.settings?.discord || {};
    const draft = input?.value;
    const webhookUrl = draft?.trim() || '';
    result.style.display = 'block';
    if (action !== 'remove' && !webhookUrl && !state.settings.discord_configured) {
        result.className = 'verify-result error';
        reportSettingsError(result, dc.missing_credentials || 'Please enter a Discord Webhook URL.');
        return;
    }
    state.discordActionPending = new AbortController();
    const {signal} = state.discordActionPending;
    const current = () => {
        if (!signal.aborted && input?.value === draft) return true;
        result.style.display = 'none';
        return false;
    };
    const controls = ['save-discord-btn', 'test-discord-btn', 'remove-discord-btn', 'discord-webhook-url']
        .map(id => document.getElementById(id)).filter(Boolean);
    controls.forEach(control => { control.disabled = true; });
    result.className = 'verify-result loading';
    result.textContent = `${action === 'test' ? (dc.test_connection || 'Test Connection') : (dc.save_settings || 'Save Settings')}…`;
    let saving = false;
    try {
        if (action === 'test') {
            const response = await fetch('/api/settings/test-discord', {
                method: 'POST',
                signal,
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ discord_webhook_url: webhookUrl })
            });
            if (!response.ok || (await response.json()).success !== true) throw new Error();
            if (!current()) return;
        }
        saving = true;
        await saveDiscordSettings(action === 'remove' ? '' : webhookUrl, action === 'remove', signal);
        if (!current()) return;
        if (input) input.value = '';
        result.className = 'verify-result success';
        result.textContent = action === 'test' ? (dc.success || 'Discord connection successful!')
            : action === 'remove' ? (dc.removed || 'Webhook removed. Discord notifications are disabled.')
            : (dc.saved || 'Settings saved successfully!');
    } catch (error) {
        if (!current()) return;
        result.className = 'verify-result error';
        reportSettingsError(result, saving ? (dc.save_error || 'Failed to save Discord settings.')
            : (dc.error || 'Failed to connect to Discord. Please check your Webhook URL.'));
    } finally {
        state.discordActionPending = null;
        controls.forEach(control => { control.disabled = false; });
    }
}

async function testTelegramConnection() {
    const botTokenInput = document.getElementById('telegram-bot-token');
    const chatIdInput = document.getElementById('telegram-chat-id');
    const resultDiv = document.getElementById('telegram-test-result');

    if (!resultDiv) return;

    const botToken = botTokenInput ? botTokenInput.value.trim() : '';
    const chatId = chatIdInput ? chatIdInput.value.trim() : '';
    const tg = state.translations.gui?.settings?.telegram || {};

    // Reset display
    resultDiv.style.display = 'block';
    resultDiv.className = 'verify-result loading';
    resultDiv.textContent = `${tg.test_connection || 'Test Connection'}…`;

    if ((!botToken && !state.settings.telegram_configured) || !chatId) {
        resultDiv.className = 'verify-result error';
        reportSettingsError(resultDiv, tg.missing_credentials || 'Please enter a bot token and chat ID.');
        return;
    }

    try {
        const response = await fetch('/api/settings/test-telegram', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ telegram_bot_token: botToken, telegram_chat_id: chatId })
        });

        if (!response.ok) {
            throw new Error(`${tg.error || 'Telegram connection failed.'} (HTTP ${response.status})`);
        }
        const data = await response.json();

        if (data.success) {
            // A successful test does not guarantee that settings were saved.
            await saveTelegramSettings(botToken, chatId);
            resultDiv.className = 'verify-result success';
            resultDiv.textContent = tg.success || '✓ Telegram connection successful!';
        } else {
            resultDiv.className = 'verify-result error';
            reportSettingsError(resultDiv, tg.error || 'Telegram connection failed.');
        }
    } catch (error) {
        resultDiv.className = 'verify-result error';
        reportSettingsError(resultDiv, error.message || tg.error || 'Telegram connection failed.');
    }
}

async function saveTelegramSettings(botToken, chatId) {
    const settings = {
        telegram_bot_token: botToken,
        telegram_chat_id: chatId
    };

    const tg = state.translations.gui?.settings?.telegram || {};
    const failureMessage = tg.save_error || 'Failed to save Telegram settings.';
    let response;
    let data;
    try {
        response = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(settings)
        });
        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }
        data = await response.json();
        if (!data.success || !data.settings) {
            throw new Error(failureMessage);
        }
    } catch (error) {
        const status = response && !response.ok ? ` (HTTP ${response.status})` : '';
        throw new Error(`${failureMessage}${status}`);
    }
    updateSettingsUI(data.settings);
}

async function handleSaveTelegramClick() {
    const botTokenInput = document.getElementById('telegram-bot-token');
    const chatIdInput = document.getElementById('telegram-chat-id');
    const resultDiv = document.getElementById('telegram-test-result');

    if (!resultDiv) return;

    const botToken = botTokenInput ? botTokenInput.value.trim() : '';
    const chatId = chatIdInput ? chatIdInput.value.trim() : '';
    const tg = state.translations.gui?.settings?.telegram || {};

    // Reset display
    resultDiv.style.display = 'block';
    resultDiv.className = 'verify-result loading';
    resultDiv.textContent = `${tg.save_settings || 'Save Settings'}…`;

    // A blank token keeps the stored credential. Clearing the chat ID disables alerts.
    if (!state.settings.telegram_configured && (!botToken || !chatId)) {
        resultDiv.className = 'verify-result error';
        reportSettingsError(resultDiv, tg.missing_credentials || 'Please enter a bot token and chat ID.');
        return;
    }

    try {
        await saveTelegramSettings(botToken, chatId);
        resultDiv.className = 'verify-result success';
        resultDiv.textContent = tg.saved || '✓ Settings saved successfully!';
    } catch (error) {
        resultDiv.className = 'verify-result error';
        reportSettingsError(resultDiv, error.message || tg.save_error || 'Failed to save Telegram settings.');
    }
}

function parseDropNameBlacklist(value) {
    return String(value || '')
        .split(/\r?\n/)
        .map(keyword => keyword.trim())
        .filter(Boolean);
}

const rewardTypes = ['BADGE', 'EMOTE', 'DIRECT_ENTITLEMENT', 'UNKNOWN'];
const rewardLabelKeys = {BADGE: 'badge', EMOTE: 'emote', DIRECT_ENTITLEMENT: 'item', UNKNOWN: 'other'};
let rewardPrioritySaving = false;
function renderCrossGameRewards() {
    const group = document.getElementById('cross-game-rewards');
    const settings = state.settings;
    const t = state.translations.gui?.settings || {};
    const labels = state.translations.gui?.inventory?.filters || {};
    document.getElementById('cross-game-rewards-title').textContent = t.cross_game_rewards_title || '';
    document.getElementById('cross-game-rewards-help').textContent = t.cross_game_rewards_help || '';
    const error = document.getElementById('cross-game-rewards-error');
    if (!error.hidden && t.cross_game_rewards_error) error.textContent = t.cross_game_rewards_error;
    group.disabled = !Array.isArray(settings.cross_game_rewards) || settings.priority_list_only === false;
    group.setAttribute('aria-busy', String(state.crossGameSaving === true));
    for (const box of group.querySelectorAll('input')) {
        box.nextElementSibling.textContent = labels[rewardLabelKeys[box.value]] || box.value;
        box.disabled = settings.mining_benefits?.[box.value] !== true;
        if (!state.crossGameSaving) box.checked = settings.cross_game_rewards?.includes(box.value) === true;
    }
}

async function onCrossGameRewardsChange() {
    const group = document.getElementById('cross-game-rewards');
    if (group.disabled || state.crossGameSaving) return;
    const requested = [...group.querySelectorAll('input')].filter(box => box.checked).map(box => box.value);
    const error = document.getElementById('cross-game-rewards-error');
    error.hidden = true;
    state.crossGameSaving = true;
    group.setAttribute('aria-busy', 'true');
    try {
        const response = await fetch('/api/settings', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({cross_game_rewards: requested}),
        });
        if (!response.ok) throw new Error();
        const {success, settings} = await response.json();
        if (success !== true || JSON.stringify(settings?.cross_game_rewards) !== JSON.stringify(requested)) {
            throw new Error();
        }
        if (acceptsSettingsRevision(settings, 'cross_game_rewards_revision', true)) {
            state.settings.cross_game_rewards = settings.cross_game_rewards;
            state.settings.cross_game_rewards_revision = settings.cross_game_rewards_revision;
            renderChannels();
            renderWantedOrderInfo();
        }
    } catch {
        reportSettingsError(error, state.translations.gui?.settings?.cross_game_rewards_error ||
            'Could not save rewards outside the Mining list. Try again.');
        error.hidden = false;
    } finally {
        state.crossGameSaving = false;
        renderCrossGameRewards();
    }
}

function displayedRewardOrder() {
    const order = state.settings.reward_priority || [];
    return order.length ? [...order] : [...rewardTypes];
}
function renderRewardPriority(order = state.settings.reward_priority || []) {
    const t = state.translations.gui?.settings || {};
    const labels = state.translations.gui?.inventory?.filters || {};
    const enabled = document.getElementById('reward-priority-enabled');
    if (!enabled) return;
    if (typeof renderCrossGameRewards === 'function') renderCrossGameRewards();
    enabled.checked = order.length > 0;
    enabled.disabled = rewardPrioritySaving;
    for (const [id, key] of Object.entries({'reward-priority-title': 'reward_priority_title',
        'reward-priority-help': 'reward_priority_help', 'reward-priority-enable-label': 'reward_priority_enable'}))
        document.getElementById(id).textContent = t[key] || '';
    const benefits = state.settings.mining_benefits || {};
    const list = document.getElementById('reward-priority-order');
    const focused = document.activeElement?.closest('.reward-type-row')?.parentNode === list
        ? document.activeElement.id : null;
    list.classList.toggle('ordered', enabled.checked);
    list.replaceChildren();
    for (const [index, type] of (order.length ? order : rewardTypes).entries()) {
        const name = labels[rewardLabelKeys[type]] || type;
        const row = makeElement('div', { class: 'sortable-item reward-type-row' });
        row.dataset.rewardType = type;
        row.draggable = enabled.checked && !rewardPrioritySaving;
        const rank = makeElement('input', { type: 'number', class: 'priority-input', id: `reward-rank-${type}`,
            value: String(index + 1), min: '1', max: String(rewardTypes.length),
            'aria-label': (t.reward_priority_rank || 'Position of {type}').replace('{type}', name) });
        rank.disabled = !enabled.checked || rewardPrioritySaving;
        rank.addEventListener('change', () => {
            const position = Number(rank.value);
            if (!rank.value.trim() || !Number.isInteger(position)) {
                rank.value = String(index + 1); // Reset on invalid, like the Mining list
                return;
            }
            const next = displayedRewardOrder().filter(item => item !== type);
            next.splice(Math.max(0, Math.min(position - 1, next.length)), 0, type);
            setTimeout(() => saveRewardPriority(next), 0);
        });
        const checkbox = makeElement('input', { type: 'checkbox', id: `reward-mined-${type}` });
        checkbox.checked = benefits[type] === true;
        checkbox.disabled = !state.settings.mining_benefits; // A save before load would store a partial set
        const status = makeElement('span', { class: 'reward-type-excluded' },
            checkbox.checked || checkbox.disabled ? '' : (t.reward_priority_not_mined || 'Not mined'));
        checkbox.addEventListener('change', () => {
            // Keep re-renders consistent while the generic settings save is queued.
            state.settings.mining_benefits = { ...state.settings.mining_benefits, [type]: checkbox.checked };
            if (typeof renderCrossGameRewards === 'function') renderCrossGameRewards();
            status.textContent = checkbox.checked ? '' : (t.reward_priority_not_mined || 'Not mined');
            row.classList.toggle('excluded', !checkbox.checked);
            saveSettings();
        });
        const label = makeElement('label', { class: 'reward-type-label' });
        label.appendChild(checkbox);
        label.appendChild(makeElement('span', {}, name));
        row.replaceChildren(makeElement('span', { class: 'drag-handle', 'aria-hidden': 'true' }, '☰'), rank, label, status);
        row.classList.toggle('excluded', !checkbox.checked);
        row.addEventListener('dragstart', handleDragStart);
        row.addEventListener('dragover', handleDragOver);
        row.addEventListener('drop', handleDrop);
        row.addEventListener('dragend', event => {
            event.target.classList.remove('dragging');
            draggedElement = null;
            if (!list.classList.contains('ordered')) return;
            saveRewardPriority([...list.children].map(item => item.dataset.rewardType));
        });
        list.appendChild(row);
    }
    const control = focused ? document.getElementById(focused) : null;
    if (control && !control.disabled) control.focus();
}
async function saveRewardPriority(order) {
    if (rewardPrioritySaving) return;
    if (JSON.stringify(order) === JSON.stringify(state.settings.reward_priority || [])) {
        renderRewardPriority();
        return;
    }
    const error = document.getElementById('reward-priority-error');
    error.hidden = true;
    const focused = document.activeElement?.id;
    rewardPrioritySaving = true;
    renderRewardPriority(order);
    let restoreFocus = Boolean(focused);
    const focusEvents = ['focusin', 'pointerdown', 'keydown'];
    const onFocusMove = event => {
        if (event.type !== 'keydown' || event.key === 'Tab') restoreFocus = false;
    };
    if (focused) {
        for (const type of focusEvents) document.addEventListener(type, onFocusMove, true);
    }
    try {
        if (!state.settings.reward_priority) throw new Error('settings_not_loaded'); // the controls still hold page defaults
        const response = await fetch('/api/settings', {method:'POST', headers:{'Content-Type':'application/json'},
            body:JSON.stringify({reward_priority:order})});
        if (!response.ok) throw new Error();
        const data = await response.json();
        if (data.success !== true || JSON.stringify(data.settings?.reward_priority) !== JSON.stringify(order)) throw new Error();
        updateSettingsUI(data.settings, false, ['reward_priority']);
    } catch (_) {
        reportSettingsError(error, state.translations.gui?.settings?.reward_priority_error ||
            'Could not save the reward order. Try again.');
        error.hidden = false;
    } finally {
        if (focused) {
            for (const type of focusEvents) document.removeEventListener(type, onFocusMove, true);
        }
        rewardPrioritySaving = false;
        renderRewardPriority();
        const control = restoreFocus ? document.getElementById(focused) : null;
        if (control && !control.disabled) control.focus();
    }
}

function toggleMiningHoursRange(enabled) {
    const container = document.getElementById('mining-hours-range-inputs');
    if (container) container.style.display = enabled ? '' : 'none';
}

async function onMiningHoursChange() {
    const always = document.getElementById('mining-hours-always');
    const range = document.getElementById('mining-hours-range');
    const start = document.getElementById('mining-hours-start');
    const end = document.getElementById('mining-hours-end');
    const error = document.getElementById('mining-hours-error');
    const controls = [always, range, start, end];
    const previous = state.settings.mining_hours || { mode: 'always', start: '08:00', end: '22:00' };
    error.hidden = true;
    error.textContent = '';
    toggleMiningHoursRange(range.checked);
    if (range.checked && (!start.reportValidity() || !end.reportValidity())) return;
    const requested = {
        mode: range.checked ? 'range' : 'always',
        start: start.value || previous.start,
        end: end.value || previous.end
    };
    const message = state.translations.gui?.settings?.mining_hours_save_error ||
        'Could not save mining hours. Please try again.';
    controls.forEach(control => { control.disabled = true; });
    try {
        if (!state.settings.mining_hours) throw new Error('settings_not_loaded'); // the controls still hold page defaults
        const response = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ mining_hours: requested })
        });
        if (!response.ok) throw new Error(message);
        const data = await response.json();
        const saved = data.settings?.mining_hours;
        if (data.success !== true || !saved ||
            ['mode', 'start', 'end'].some(key => saved[key] !== requested[key])) throw new Error(message);
        updateSettingsUI(data.settings);
    } catch (failure) {
        always.checked = previous.mode !== 'range';
        range.checked = previous.mode === 'range';
        start.value = previous.start;
        end.value = previous.end;
        toggleMiningHoursRange(range.checked);
        reportSettingsError(error, message);
        error.hidden = false;
    } finally {
        controls.forEach(control => { control.disabled = false; });
    }
}

async function saveSettings() {
    function readBoundedInteger(id) {
        const input = document.getElementById(id);
        const value = Number(input.value);
        if (input.value === '' || !Number.isFinite(value)) return null;

        const bounded = Math.min(Math.max(Math.trunc(value), Number(input.min)), Number(input.max));
        const normalized = String(bounded);
        if (input.value !== normalized) input.value = normalized;
        return bounded;
    }

    const settings = {
        dark_mode: document.getElementById('dark-mode').checked,
        inventory_list_view: state.settings.inventory_list_view === true,
        language: document.getElementById('language').value,
        connection_quality: readBoundedInteger('connection-quality'),
        minimum_refresh_interval_minutes: readBoundedInteger('minimum-refresh-interval'),
        games_to_watch: state.settings.games_to_watch || [],
        drop_name_blacklist: parseDropNameBlacklist(
            document.getElementById('drop-name-blacklist')?.value
        ),
        inventory_filters: getInventoryFilters(),
        // Omitted until settings load, so an early save cannot overwrite the saved types.
        mining_benefits: state.settings.mining_benefits,
    };

    try {
        await queueSettingsWrite(settings);
        console.log('Settings saved automatically');
    } catch (error) {
        console.error('Failed to save settings:', error);
        reportSettingsError(null, state.translations?.gui?.auth?.request_failed || 'Request failed. Try again.');
    }
}

// Serialize just this field. The Mining list may have changed on another dashboard.
async function saveListSetting(key) {
    const box = document.getElementById(key.replaceAll('_', '-'));
    if (!Array.isArray(state.settings[key])) return;
    const draft = box.value;
    const instance = state[`${key}_instance`] ?? null;
    const isCurrent = () => (state.pauseInstance ?? null) === instance;
    const save = (state[`${key}_save`] || Promise.resolve()).then(async () => {
        if (!isCurrent()) return;
        let invalid = false;
        try {
            const response = await fetch('/api/settings', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({[key]: parseDropNameBlacklist(draft), idle_instance_id: instance ?? undefined})
            });
            if (!isCurrent()) return;
            if (response.status === 422 && key === 'preferred_channels') {
                reportSettingsError(null, state.translations.gui.settings.preferred_channels_invalid);
                return;
            }
            invalid = response.status === 422;
            if (!response.ok) throw new Error('settings_save_failed');
            const data = await response.json();
            if (!isCurrent()) return;
            if (data.success !== true || !Array.isArray(data.settings?.[key])
                || (data.settings.idle_instance_id ?? null) !== instance) {
                throw new Error('settings_save_failed');
            }
            Object.assign(state.settings, acceptListSetting(key, data.settings, true));
        } catch (error) {
            if (!isCurrent()) return;
            console.error(`Failed to save ${key}:`, error);
            reportSettingsError(null, (invalid && state.translations?.gui?.settings?.[`${key}_save_error`])
                || state.translations?.gui?.auth?.request_failed || 'Request failed. Try again.');
        } finally {
            if (isCurrent() && state[`${key}_save`] === save) {
                state[`${key}_save`] = null;
                // Show the normalized result or roll back. Never erase newer typing or a typo to correct.
                if (box.value === draft && !invalid) box.value = state.settings[key].join('\n');
            }
        }
    });
    state[`${key}_save`] = save;
    return save;
}

/* The proxy saves alone: a rejected value must not block or partially apply autosaves. */
async function saveProxy() {
    const button = document.getElementById('set-proxy-btn');
    const proxyInput = document.getElementById('proxy-url');
    const resultDiv = document.getElementById('proxy-verify-result');
    const newValue = proxyInput ? proxyInput.value.trim() : '';
    if (button.disabled || newValue === (state.settings.proxy || '')) return;
    const message = state.translations.gui?.settings?.proxy_save_error ||
        'Could not save the proxy. Re-enter its password and try again.';
    button.disabled = true;
    try {
        const response = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ proxy: newValue })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success !== true) throw new Error('proxy_save_failed');
        state.settings.proxy = data.settings?.proxy ?? newValue;
        if (proxyInput) proxyInput.value = state.settings.proxy;
        resultDiv.style.display = 'none';
    } catch (error) {
        if (proxyInput) proxyInput.value = state.settings.proxy || '';
        resultDiv.className = 'verify-result error';
        reportSettingsError(resultDiv, message);
        resultDiv.style.display = 'block';
    } finally {
        button.disabled = false;
    }
}

async function onPriorityModeChange() {
    const input = document.getElementById('priority-list-only');
    if (input.disabled) return;
    const requested = input.checked;
    const message = state.translations.gui?.settings?.priority_list_only_save_error ||
        'Could not save the game priority option. Please try again.';
    input.disabled = true;
    try {
        const response = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ priority_list_only: requested })
        });
        if (!response.ok) throw new Error(message);
        const data = await response.json();
        if (data.success !== true || data.settings?.priority_list_only !== requested) throw new Error(message);
        updateSettingsUI(data.settings);
    } catch (failure) {
        input.checked = state.settings.priority_list_only !== false;
        renderChannels();
        showToast(message, 'error');
    } finally {
        input.disabled = false;
    }
}

// Save one opt-in checkbox alone; a failure restores the confirmed value and shows `message`.
async function saveBooleanSetting(key, inputId, errorId, message, onSaved, idleInstance) {
    const input = document.getElementById(inputId);
    const error = document.getElementById(errorId);
    const requested = input.checked;
    const current = () => idleInstance === undefined || (state.pauseInstance ?? null) === idleInstance;
    input.disabled = true;
    error.hidden = true;
    error.textContent = '';
    try {
        const response = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ [key]: requested, idle_instance_id: idleInstance ?? undefined })
        });
        if (!response.ok) throw new Error(message);
        const data = await response.json();
        if (!current()) return;
        if (data.success !== true || data.settings?.[key] !== requested) throw new Error(message);
        if (onSaved) return onSaved(data.settings);
        updateSettingsUI({
            ...state.settings,
            allow_unlinked_campaigns: data.settings.allow_unlinked_campaigns,
            prefer_followed_channels: data.settings.prefer_followed_channels,
            prefer_small_streamers: data.settings.prefer_small_streamers,
            mining_opt_ins_revision: data.settings.mining_opt_ins_revision,
        }, false, [key]);
    } catch (failure) {
        if (!current()) return;
        reportSettingsError(error, message);
        error.hidden = false;
    } finally {
        if (current()) {
            input.disabled = false;
            input.checked = state.settings[key] === true;
        }
    }
}

async function saveAdvancedSetting(key) {
    if (state[`${key}_saving`] || typeof state.settings[key] !== 'boolean') return;
    const id = key.replaceAll('_', '-');
    const instance = state.pauseInstance ?? null;
    state[`${key}_saving`] = true;
    try {
        await saveBooleanSetting(key, id, `${id}-error`, state.translations.gui?.settings?.advanced_save_error ||
            'Could not save this setting. Try again.', settings => {
                const revision = settings[`${key}_revision`];
                if ((settings.idle_instance_id ?? null) !== instance || !Number.isSafeInteger(revision)
                    || revision < 0) throw new Error('invalid_revision');
                Object.assign(state.settings, acceptAdvancedSetting(key, settings, true));
            }, instance);
    } finally {
        if ((state.pauseInstance ?? null) === instance) state[`${key}_saving`] = false;
    }
}

function onUnlinkedMiningChange() {
    return saveBooleanSetting('allow_unlinked_campaigns', 'allow-unlinked-campaigns', 'allow-unlinked-error',
        state.translations.gui?.settings?.allow_unlinked_campaigns_save_error ||
        'Could not save the account-link mining option. Please try again.');
}

function onPreferFollowedChange() {
    return saveBooleanSetting('prefer_followed_channels', 'prefer-followed-channels', 'prefer-followed-error',
        state.translations.gui?.settings?.prefer_followed_channels_save_error ||
        'Could not save the followed channels option. Please try again.');
}

function onPreferSmallChange() {
    return saveBooleanSetting('prefer_small_streamers', 'prefer-small-streamers', 'prefer-small-error',
        state.translations.gui?.settings?.prefer_small_streamers_save_error ||
        'Could not save the small streamers option. Please try again.');
}

function acceptPredictionServer(snapshot) {
    // Only the reconnect snapshot can replace the server that owns the current revision.
    if (state.predictions?.instance_id !== snapshot.instance_id) {
        state.predictions = snapshot;
        state.predictionSaving = null;
    }
}

function renderPredictions(snapshot) {
    const previous = state.predictions;
    const user = state.login?.user_id;
    if (snapshot && (!previous || snapshot.instance_id === previous.instance_id)
        && (!user || user === snapshot.user_id)
        && (!previous || previous.user_id !== user || snapshot.revision > previous.revision)) {
        state.predictions = snapshot;
    }
    const saved = state.predictions;
    const group = document.getElementById('prediction-settings');
    const toggle = document.getElementById('predictions-enabled');
    const activeUser = user && saved?.user_id === user;
    group.disabled = !activeUser || Boolean(state.predictionSaving);
    toggle.checked = Boolean(activeUser && saved.enabled);
    if (!activeUser) return;
    // Keep unsaved limits while off, even if another tab saves an unrelated setting.
    const version = `${saved.instance_id}-${user}-${saved.revision}`;
    for (const key of ['strategy', 'percent', 'maximum']) {
        const input = document.getElementById(`prediction-${key}`);
        if (group.dataset.version !== version) input.value = saved[key];
        input.disabled = saved.enabled;
    }
    if (group.dataset.version !== version) {
        group.dataset.version = version;
        document.getElementById('prediction-error').hidden = true;
        toggle.indeterminate = false;
    }
    toggle.disabled = toggle.indeterminate;
}

async function syncPredictionUser() {
    renderPredictions();
    const user = state.login?.user_id;
    if (!user || state.predictions.user_id === user) return;
    try {
        const response = await fetch('/api/settings');
        if (!response.ok) throw new Error();
        const snapshot = (await response.json()).predictions;
        if (!snapshot || snapshot.user_id !== user) throw new Error();
        if (state.login?.user_id === user) renderPredictions(snapshot);
    } catch {
        if (state.login?.user_id === user && state.predictions.user_id !== user) predictionError();
    }
}

function predictionError() {
    const error = document.getElementById('prediction-error');
    error.hidden = false;
    reportSettingsError(error, state.translations.gui?.settings?.predictions?.save_error ||
        'Could not confirm your prediction settings. Reload and check before trying again.');
}

async function savePredictions() {
    const toggle = document.getElementById('predictions-enabled');
    const saved = state.predictions;
    if (!saved || state.predictionSaving || !state.login?.user_id || saved.user_id !== state.login.user_id) return;
    const next = {...saved, enabled: toggle.checked};
    if (next.enabled) {
        next.strategy = document.getElementById('prediction-strategy').value;
        for (const key of ['percent', 'maximum']) {
            const input = document.getElementById(`prediction-${key}`);
            if (!input.reportValidity() || !Number.isSafeInteger(input.valueAsNumber)) {
                toggle.checked = false;
                return;
            }
            next[key] = input.valueAsNumber;
        }
    }
    state.predictionSaving = next;
    document.getElementById('prediction-settings').disabled = true;
    document.getElementById('prediction-error').hidden = true;
    try {
        const response = await fetch('/api/settings', {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({predictions: next})
        });
        if (!response.ok) throw new Error();
        const data = await response.json();
        const received = data.settings?.predictions;
        if (data.success !== true || received?.revision !== saved.revision + 1 ||
            Object.keys(next).some(key => key !== 'revision' && received[key] !== next[key])) throw new Error();
        renderPredictions(received);
    } catch {
        if (saved === state.predictions && state.login?.user_id === saved.user_id) {
            // A lost reply might still have enabled spending. Do not display a confirmed "off".
            toggle.indeterminate = true;
            predictionError();
        }
    } finally {
        if (state.predictionSaving === next) {
            state.predictionSaving = null;
            renderPredictions();
        }
    }
}

async function onNotificationEventChange(event) {
    const input = event.target;
    const requested = input.checked;
    const error = document.getElementById('notification-events-error');
    const message = state.translations.gui?.settings?.notification_events?.save_error ||
        'Could not save notification choices. Please try again.';
    input.disabled = true;
    error.hidden = true;
    error.textContent = '';
    try {
        const response = await fetch('/api/settings', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ notification_events: { [input.value]: requested } })
        });
        if (!response.ok) throw new Error(message);
        const data = await response.json();
        if (data.success !== true || data.settings?.notification_events?.[input.value] !== requested) {
            throw new Error(message);
        }
        state.settings = reconcileNotificationEvents({
            ...state.settings,
            notification_events: data.settings.notification_events,
            notification_events_revision: data.settings.notification_events_revision,
        });
    } catch (failure) {
        reportSettingsError(error, message);
        error.hidden = false;
    } finally {
        input.disabled = false;
        renderNotificationEvents();
    }
}

async function fetchAndPopulateLanguages() {
    try {
        const response = await fetch('/api/languages');
        const data = await response.json();

        const languageSelect = document.getElementById('language');
        if (!languageSelect) {
            console.warn('Language select element not found');
            return;
        }

        // Clear existing options
        languageSelect.innerHTML = '';

        // Populate with available languages
        data.available.forEach(lang => {
            const option = document.createElement('option');
            option.value = lang;
            option.textContent = lang;
            languageSelect.appendChild(option);
        });

        // Set current language
        if (data.current) {
            languageSelect.value = data.current;
        }
    } catch (error) {
        console.error('Failed to fetch languages:', error);
        const languageSelect = document.getElementById('language');
        if (languageSelect) {
            languageSelect.replaceChildren(makeElement('option', { value: '' }, 'Failed to load languages'));
        }
        addConsoleLine('Error: Unable to fetch available languages. Please check your connection or try again later.');
    }
}

async function fetchAndApplyTranslations() {
    try {
        const response = await fetch('/api/translations');
        const data = await response.json();

        state.translations = data;
        applyTranslations(data);
        console.log('Translations applied for language:', data.language_name);
    } catch (error) {
        console.error('Failed to fetch translations:', error);
    }
}

function applyTranslations(t) {
    globalThis.browserLoginPanel?.render();
    translateHistory();
    // Update tab buttons
    const tabButtons = {
        'main': document.querySelector('[data-tab="main"]'),
        'inventory': document.querySelector('[data-tab="inventory"]'),
        'history': document.querySelector('[data-tab="history"]'),
        'settings': document.querySelector('[data-tab="settings"]'),
        'help': document.querySelector('[data-tab="help"]')
    };

    if (tabButtons.main && t.gui?.tabs) tabButtons.main.textContent = t.gui.tabs.main;
    if (tabButtons.inventory && t.gui?.tabs) tabButtons.inventory.textContent = t.gui.tabs.inventory;
    if (tabButtons.history && t.gui?.tabs) tabButtons.history.textContent = t.gui.tabs.history;
    if (tabButtons.settings && t.gui?.tabs) tabButtons.settings.textContent = t.gui.tabs.settings;
    if (tabButtons.help && t.gui?.tabs) tabButtons.help.textContent = t.gui.tabs.help;

    // Update Main tab - Login section
    const mainTab = document.getElementById('main-tab');
    if (mainTab && t.gui?.login) {
        const loginHeader = mainTab.querySelector('.login-panel h2');
        if (loginHeader) loginHeader.textContent = t.gui.login.name;

        if (state.login) updateLoginStatus(state.login);
    }

    // Update Progress section
    if (mainTab && t.gui?.progress) {
        // ID: progress-header
        const progressHeader = document.getElementById('progress-header');
        if (progressHeader) progressHeader.textContent = t.gui.progress.name;

        const noDropMsg = document.getElementById('no-drop-message');
        if (noDropMsg) noDropMsg.textContent = t.gui.progress.no_drop;

        const exitManualBtn = document.getElementById('exit-manual-btn');
        if (exitManualBtn) exitManualBtn.textContent = t.gui.progress.return_to_auto;
    }

    // Update Console section
    if (mainTab && t.gui) {
        // ID: console-header
        const consoleHeader = document.getElementById('console-header');
        if (consoleHeader) consoleHeader.textContent = t.gui.output;
    }

    // Update Channels section
    if (mainTab && t.gui?.channels) {
        // ID: channels-header
        const channelsHeader = document.getElementById('channels-header');
        if (channelsHeader) channelsHeader.textContent = t.gui.channels.name;
        if (state.manualGames) showManualGames(state.manualGames);
        // Channel list will re-render with translated empty messages
        renderChannels();
    }

    // Update Inventory tab
    const inventoryTab = document.getElementById('inventory-tab');
    if (inventoryTab && t.gui?.inventory) {
        // Inventory will re-render with translated status and empty messages
        renderInventory();
    }

    // Update Settings tab
    const settingsTab = document.getElementById('settings-tab');
    if (settingsTab && t.gui?.settings) {
        // Use IDs for robust selection
        const generalHeader = document.getElementById('settings-general-header');
        if (generalHeader) generalHeader.textContent = t.gui.settings.general.name;
        const settingsTabLabels = {
            general: t.gui.settings.general?.name, mining: t.gui.settings.tab_mining,
            games: t.gui.settings.tab_games, notifications: t.gui.settings.tab_notifications,
            account: t.gui.settings.tab_account
        };
        for (const [name, label] of Object.entries(settingsTabLabels)) {
            const button = document.getElementById(`settings-tab-${name}`);
            if (button && label) button.textContent = label;
        }

        const allowUnlinkedLabel = document.getElementById('allow-unlinked-label');
        if (allowUnlinkedLabel) allowUnlinkedLabel.textContent = t.gui.settings.allow_unlinked_campaigns;
        const allowUnlinkedWarning = document.getElementById('allow-unlinked-warning');
        if (allowUnlinkedWarning) allowUnlinkedWarning.textContent = t.gui.settings.allow_unlinked_campaigns_warning;
        const allowUnlinkedError = document.getElementById('allow-unlinked-error');
        if (allowUnlinkedError && !allowUnlinkedError.hidden) allowUnlinkedError.textContent = t.gui.settings.allow_unlinked_campaigns_save_error;
        for (const key of ['preferred_channels', 'preferred_stream_tags']) {
            const id = key.replaceAll('_', '-');
            const label = document.getElementById(id + '-label');
            const help = document.getElementById(id + '-help');
            if (label) label.textContent = t.gui.settings[key];
            if (help) help.textContent = t.gui.settings[key + '_help'];
        }
        const preferFollowedLabel = document.getElementById('prefer-followed-label');
        if (preferFollowedLabel) preferFollowedLabel.textContent = t.gui.settings.prefer_followed_channels;
        const preferFollowedHelp = document.getElementById('prefer-followed-help');
        if (preferFollowedHelp) preferFollowedHelp.textContent = t.gui.settings.prefer_followed_channels_help;
        const preferFollowedError = document.getElementById('prefer-followed-error');
        if (preferFollowedError && !preferFollowedError.hidden) preferFollowedError.textContent = t.gui.settings.prefer_followed_channels_save_error;
        const preferSmallLabel = document.getElementById('prefer-small-label');
        if (preferSmallLabel) preferSmallLabel.textContent = t.gui.settings.prefer_small_streamers;
        const preferSmallHelp = document.getElementById('prefer-small-help');
        if (preferSmallHelp) preferSmallHelp.textContent = t.gui.settings.prefer_small_streamers_help;
        const preferSmallError = document.getElementById('prefer-small-error');
        if (preferSmallError && !preferSmallError.hidden) preferSmallError.textContent = t.gui.settings.prefer_small_streamers_save_error;
        if (typeof renderRewardPriority === 'function') renderRewardPriority();

        const dropBlacklistHeader = document.getElementById('settings-drop-blacklist-header');
        if (dropBlacklistHeader) dropBlacklistHeader.textContent = t.gui.settings.drop_name_blacklist;

        const dropBlacklistHelp = document.getElementById('settings-drop-blacklist-help');
        if (dropBlacklistHelp) dropBlacklistHelp.textContent = t.gui.settings.drop_name_blacklist_help;

        const dropBlacklistInput = document.getElementById('drop-name-blacklist');
        if (dropBlacklistInput) dropBlacklistInput.placeholder = t.gui.settings.drop_name_blacklist_placeholder;

        const excludedGamesHeader = document.getElementById('settings-excluded-games-header');
        if (excludedGamesHeader) excludedGamesHeader.textContent = t.gui.settings.excluded_games;
        const excludedGamesHelp = document.getElementById('settings-excluded-games-help');
        if (excludedGamesHelp) excludedGamesHelp.textContent = t.gui.settings.excluded_games_help;

        const idleChannelsHeader = document.getElementById('settings-idle-channels-header');
        if (idleChannelsHeader) idleChannelsHeader.textContent = t.gui.settings.idle_channels;
        const idleChannelsHelp = document.getElementById('settings-idle-channels-help');
        if (idleChannelsHelp) idleChannelsHelp.textContent = t.gui.settings.idle_channels_help;
        const advanced = document.getElementById('settings-advanced-header');
        const predictions = t.gui.settings.predictions;
        if (predictions) {
            for (const key of ['title', 'warning', 'users', 'points', 'enable', 'strategy', 'percent', 'maximum']) {
                const suffix = ['strategy', 'percent', 'maximum'].includes(key) ? '-label' : '';
                const element = document.getElementById(`prediction-${key}${suffix}`);
                if (element) element.textContent = predictions[key];
            }
            const error = document.getElementById('prediction-error');
            if (error && !error.hidden) error.textContent = predictions.save_error;
        }
        if (advanced) advanced.textContent = t.gui.settings.advanced;
        for (const key of ['join_chat', 'join_raids']) {
            const id = key.replaceAll('_', '-');
            const label = document.getElementById(`${id}-label`);
            if (label) label.textContent = t.gui.settings[key];
            const help = document.getElementById(`${id}-help`);
            if (help) help.textContent = t.gui.settings[`${key}_help`];
            const error = document.getElementById(`${id}-error`);
            if (error && !error.hidden) error.textContent = t.gui.settings.advanced_save_error;
        }

        const gamesHeader = document.getElementById('settings-games-header');
        if (gamesHeader) gamesHeader.textContent = t.gui.settings.games_to_watch;

        const actionsHeader = document.getElementById('settings-actions-header');
        if (actionsHeader) actionsHeader.textContent = t.gui.settings.actions;

        const darkModeLabel = settingsTab.querySelector('label:has(#dark-mode)');
        if (darkModeLabel) {
            const checkbox = darkModeLabel.querySelector('input');
            darkModeLabel.textContent = '';
            darkModeLabel.appendChild(checkbox);
            darkModeLabel.appendChild(document.createTextNode(' ' + t.gui.settings.general.dark_mode));
        }

        const priorityListOnlyLabel = settingsTab.querySelector('label:has(#priority-list-only)');
        if (priorityListOnlyLabel && t.gui.settings.priority_list_only) {
            const checkbox = priorityListOnlyLabel.querySelector('input');
            priorityListOnlyLabel.textContent = '';
            priorityListOnlyLabel.appendChild(checkbox);
            priorityListOnlyLabel.appendChild(document.createTextNode(' ' + t.gui.settings.priority_list_only));
        }

        const connQualityLabel = settingsTab.querySelector('label:has(#connection-quality)');
        if (connQualityLabel) {
            const input = connQualityLabel.querySelector('input');
            connQualityLabel.textContent = t.gui.settings.connection_quality + ' ';
            connQualityLabel.appendChild(input);
        }

        const refreshLabel = settingsTab.querySelector('label:has(#minimum-refresh-interval)');
        if (refreshLabel) {
            const input = refreshLabel.querySelector('input');
            refreshLabel.textContent = t.gui.settings.minimum_refresh + ' ';
            refreshLabel.appendChild(input);
        }


        const hoursHeader = document.getElementById('settings-hours-header');
        if (hoursHeader && t.gui.settings.mining_hours) hoursHeader.textContent = t.gui.settings.mining_hours;

        const hoursHelp = document.getElementById('settings-hours-help');
        if (hoursHelp && t.gui.settings.mining_hours_help) hoursHelp.textContent = t.gui.settings.mining_hours_help;

        const hoursAlwaysLabel = document.getElementById('settings-hours-always-label');
        if (hoursAlwaysLabel && t.gui.settings.mining_hours_always) hoursAlwaysLabel.textContent = t.gui.settings.mining_hours_always;

        const hoursRangeLabel = document.getElementById('settings-hours-range-label');
        if (hoursRangeLabel && t.gui.settings.mining_hours_range) hoursRangeLabel.textContent = t.gui.settings.mining_hours_range;

        const hoursStartLabel = document.getElementById('settings-hours-start-label');
        if (hoursStartLabel && t.gui.settings.mining_hours_start) hoursStartLabel.textContent = t.gui.settings.mining_hours_start + ' ';

        const hoursEndLabel = document.getElementById('settings-hours-end-label');
        if (hoursEndLabel && t.gui.settings.mining_hours_end) hoursEndLabel.textContent = t.gui.settings.mining_hours_end + ' ';

        const autoClaimLabel = document.getElementById('auto-claim-global-label');
        const autoClaimHelp = document.getElementById('auto-claim-global-help');
        if (autoClaimLabel && t.gui.auto_claim?.global) autoClaimLabel.textContent = t.gui.auto_claim.global;
        if (autoClaimHelp && t.gui.auto_claim?.global_help) autoClaimHelp.textContent = t.gui.auto_claim.global_help;

        const gamesHelp = document.getElementById('settings-games-help');
        if (gamesHelp) gamesHelp.textContent = t.gui.settings.games_help;

        const searchInput = document.getElementById('games-filter');
        if (searchInput) searchInput.placeholder = t.gui.settings.search_games;

        const selectLinkedBtn = document.getElementById('select-linked-btn');
        if (selectLinkedBtn && t.gui.settings.select_linked) selectLinkedBtn.textContent = t.gui.settings.select_linked;

        const gamesLinkFilter = document.getElementById('games-link-filter');
        if (gamesLinkFilter && t.gui.inventory?.filters) {
            const f = t.gui.inventory.filters;
            gamesLinkFilter.querySelector('[value="all"]').textContent = f.all;
            gamesLinkFilter.querySelector('[value="linked"]').textContent = f.linked;
            gamesLinkFilter.querySelector('[value="not_linked"]').textContent = f.not_linked;
            if (f.account_link) gamesLinkFilter.setAttribute('aria-label', f.account_link);
        }

        const selectAllBtn = document.getElementById('select-all-btn');
        if (selectAllBtn) selectAllBtn.textContent = t.gui.settings.select_all;

        const deselectAllBtn = document.getElementById('deselect-all-btn');
        if (deselectAllBtn) deselectAllBtn.textContent = t.gui.settings.deselect_all;

        const addGameBtn = document.getElementById('add-game-btn');
        if (addGameBtn && t.gui.settings.add_game) addGameBtn.textContent = t.gui.settings.add_game;

        const selectedGamesHeader = settingsTab.querySelector('.selected-games h3');
        if (selectedGamesHeader) selectedGamesHeader.textContent = t.gui.settings.selected_games;

        const availableGamesHeader = settingsTab.querySelector('.available-games h3');
        if (availableGamesHeader) availableGamesHeader.textContent = t.gui.settings.available_games;

        for (const id of ['inventory-reload-label', 'games-reload-label']) {
            const label = document.getElementById(id);
            if (label) label.textContent = t.gui.settings.reload_campaigns;
        }

        const eventsTrans = t.gui?.settings?.notification_events;
        if (eventsTrans) {
            const labels = {
                'settings-notification-events-header': 'header', 'settings-notification-events-help': 'help',
                'settings-notify-drop-claimed-label': 'drop_claimed', 'settings-notify-new-release-label': 'new_release',
                'settings-notify-campaign-ending-label': 'campaign_ending',
                'settings-notify-mining-problems-label': 'mining_problems'
            };
            for (const [id, key] of Object.entries(labels)) {
                const element = document.getElementById(id);
                if (element) element.textContent = eventsTrans[key];
            }
        }

        const discordTrans = t.gui?.settings?.discord;
        if (discordTrans) {
            const labels = {
                'settings-discord-header': 'name', 'settings-discord-help': 'description',
                'settings-discord-webhook-url-label': 'webhook_url',
                'settings-discord-webhook-url-hint': 'webhook_url_hint',
                'settings-discord-credentials-help': 'credentials_help',
                'save-discord-btn': 'save_settings', 'test-discord-btn': 'test_connection',
                'remove-discord-btn': 'remove_webhook'
            };
            for (const [id, key] of Object.entries(labels)) {
                const element = document.getElementById(id);
                if (element) element.textContent = discordTrans[key];
            }
        }

        // Update Telegram Notifications section.
        const tgTrans = (t.settings && t.settings.telegram) || (t.gui && t.gui.settings && t.gui.settings.telegram) || null;
        if (tgTrans) {
            const telegramSection = settingsTab.querySelector('.settings-section:has(#telegram-bot-token)');
            if (telegramSection) {
                const heading = telegramSection.querySelector('h2');
                if (heading) heading.textContent = tgTrans.name || heading.textContent;

                const description = telegramSection.querySelector('.help-text');
                if (description) description.textContent = tgTrans.description || description.textContent;

                const botTokenLabel = document.getElementById('settings-telegram-bot-token-label');
                if (botTokenLabel) botTokenLabel.textContent = tgTrans.bot_token || botTokenLabel.textContent;

                const chatIdLabel = document.getElementById('settings-telegram-chat-id-label');
                if (chatIdLabel) chatIdLabel.textContent = tgTrans.chat_id || chatIdLabel.textContent;

                const yourUserId = document.getElementById('settings-telegram-your-user-id');
                if (yourUserId) yourUserId.textContent = tgTrans.your_user_id || yourUserId.textContent;

                const fromBotFather = document.getElementById('settings-telegram-get-from-botfather');
                if (fromBotFather) fromBotFather.textContent = tgTrans.get_from_botfather || fromBotFather.textContent;

                const saveTelegramBtn = document.getElementById('save-telegram-btn');
                if (saveTelegramBtn) saveTelegramBtn.textContent = tgTrans.save_settings || saveTelegramBtn.textContent;

                const testTelegramBtn = document.getElementById('test-telegram-btn');
                if (testTelegramBtn) testTelegramBtn.textContent = tgTrans.test_connection || testTelegramBtn.textContent;

                const credentialsHelp = document.getElementById('settings-telegram-credentials-help');
                if (credentialsHelp) credentialsHelp.textContent = tgTrans.credentials_help || credentialsHelp.textContent;
            }
        }

        const clearCacheBtn = document.getElementById('clear-cache-btn');
        if (clearCacheBtn) clearCacheBtn.textContent = t.gui.settings.clear_all_cache;

        const clearCacheHelp = document.getElementById('clear-cache-help');
        if (clearCacheHelp) clearCacheHelp.textContent = t.gui.settings.clear_all_cache_help;
        const diagnosticsButton = document.getElementById('dump-diagnostics-btn');
        if (diagnosticsButton) diagnosticsButton.textContent = t.gui.settings.dump_diagnostics;
        const diagnosticsHelp = document.getElementById('diagnostics-help');
        if (diagnosticsHelp) diagnosticsHelp.textContent = t.gui.settings.diagnostics_help;

        // Re-render games to watch with translated empty messages
        renderGamesToWatch();
    }

    // Update Help tab
    const helpTab = document.getElementById('help-tab');
    if (helpTab && t.gui?.help) {
        // Robust ID selection for Help tab headers
        const aboutHeader = document.getElementById('help-about-header');
        if (aboutHeader) aboutHeader.textContent = t.gui.help.about || 'About Twitch Drops Miner';

        const howtoHeader = document.getElementById('help-howto-header');
        if (howtoHeader) howtoHeader.textContent = t.gui.help.how_to_use || 'How to Use';

        const featuresHeader = document.getElementById('help-features-header');
        if (featuresHeader) featuresHeader.textContent = t.gui.help.features || 'Features';

        const notesHeader = document.getElementById('help-notes-header');
        if (notesHeader) notesHeader.textContent = t.gui.help.important_notes || 'Important Notes';

        // Build translated lists and allowlisted links with DOM nodes.
        const helpContent = helpTab.querySelector('.help-content');
        if (helpContent) {
            const howToItems = t.gui.help.how_to_use_items || [
                'Login using your Twitch account (OAuth device code flow)',
                'Link your accounts at <a href="https://www.twitch.tv/drops/campaigns" target="_blank">twitch.tv/drops/campaigns</a>',
                'The miner will automatically discover campaigns and start mining',
                'Configure priority games in Settings to focus on what you want',
                'Monitor progress in the Main and Inventory tabs'
            ];
            const featuresItems = t.gui.help.features_items || [
                'Stream-less drop mining - saves bandwidth',
                'Game priority and exclusion lists',
                'Tracks up to 199 channels simultaneously',
                'Automatic channel switching',
                'Real-time progress tracking'
            ];
            const notesItems = t.gui.help.important_notes_items || [
                'Do not watch streams on the same account while mining',
                'Keep your cookies.jar file secure',
                'Requires linked game accounts for drops'
            ];

            helpContent.replaceChildren(
                makeElement('h2', { id: 'help-about-header' }, t.gui.help.about || 'About Twitch Drops Miner'),
                makeElement('p', {}, t.gui.help.about_text || 'This application automatically mines timed Twitch drops without downloading stream data.'),
                makeElement('h3', { id: 'help-howto-header' }, t.gui.help.how_to_use || 'How to Use'),
                makeHelpList('ol', howToItems),
                makeElement('h3', { id: 'help-features-header' }, t.gui.help.features || 'Features'),
                makeHelpList('ul', featuresItems),
                makeElement('h3', { id: 'help-notes-header' }, t.gui.help.important_notes || 'Important Notes'),
                makeHelpList('ul', notesItems),
                ...(function () {
                    const tg = tgHelpSetup(t);
                    return tg
                        ? [makeElement('h3', { id: 'help-telegram-header' }, tg.title),
                           makeElement('p', {}, tg.description),
                           makeHelpList('ol', tg.steps)]
                        : [];
                })(),
                ...(function () {
                    const dc = t.gui?.settings?.discord;
                    return dc ? [makeElement('h3', { id: 'help-discord-header' }, dc.name),
                        makeElement('p', {}, dc.description), makeHelpList('ol', dc.setup_steps)] : [];
                })(),
                makeElement('div', { class: 'help-links' }, '', el =>
                    el.appendChild(makeElement('a', { href: 'https://github.com/rangermix/TwitchDropsMiner', target: '_blank', rel: 'noopener noreferrer' }, t.gui.help.github_repo || 'GitHub Repository'))
                ),
            );
        }
    }

    // Update Footer
    if (t.gui?.footer) {
        const loadingText = t.gui.footer.loading || 'Loading...';
        const currentVersionEl = document.getElementById('current-version');
        // Only update if it's the specific "Loading..." text to avoid overwriting the fetched version
        if (currentVersionEl && currentVersionEl.textContent === 'Loading...') {
            currentVersionEl.textContent = loadingText;
        }

        const footerVersionText = document.getElementById('footer-version-text');
        if (footerVersionText) {
            const versionLabel = t.gui.footer.version || 'Version:';
            const span = document.getElementById('current-version'); // Need to re-fetch or preserve
            footerVersionText.textContent = versionLabel + ' ';
            // Re-finding the span because textContent wiped it from parent
            if (span) footerVersionText.appendChild(span);
        }
    }

    // Update Badges tooltips
    if (t.gui?.badges) {
        const manualBadge = document.getElementById('manual-mode-badge');
        if (manualBadge && t.gui.badges.manual) manualBadge.title = t.gui.badges.manual.title;

        const autoBadge = document.getElementById('auto-mode-badge');
        if (autoBadge && t.gui.badges.auto) autoBadge.title = t.gui.badges.auto.title;

        const proxyBadge = document.getElementById('proxy-indicator');
        if (proxyBadge && t.gui.badges.proxy) proxyBadge.title = t.gui.badges.proxy.title; // Note: append logic in updateSettingsUI overrides this
    }

    // Update Wanted Drops Panel
    if (mainTab && t.gui?.wanted) {
        // ID: wanted-header
        const wantedHeader = document.getElementById('wanted-header');
        if (wantedHeader) wantedHeader.textContent = t.gui.wanted.name;
        updateGameOrder(gameOrder);
        renderWantedItems(lastWantedTree);
        // Re-render wanted items to update empty message
        // Since we don't store wanted items in state globally (only receives them), we rely on updateWantedItems triggering render
    }

    // Update Inventory Filters (re-using existing inventoryTab variable if available, or just querying)
    // Note: inventoryTab was declared above in "Update Inventory Status" section
    // But since that might be in a different block or not, let's be safe and just query element directly without const redeclaration if it conflicts.
    // However, looking at the code, the previous declaration was likely in the same function scope.
    // Simplest fix: use the existing element or re-query without 'const' if needed, but best to just use the one we have.
    // Actually, looking at the view_file, there was 'const inventoryTab' around line 1639.
    // So I should just reuse that variable or use a different name.

    if (inventoryTab && t.gui?.inventory?.filters) {
        const f = t.gui.inventory.filters;
        const updateLabel = (id, text) => {
            const el = document.getElementById(id)?.parentElement.querySelector('span');
            if (el) el.textContent = text;
        };
        updateLabel('filter-active', f.active);
        document.getElementById('filter-link-status-label').textContent = f.account_link;
        for (const [id, text] of [['filter-status-heading', f.status_heading], ['filter-rewards-heading', f.rewards_heading]]) {
            const heading = document.getElementById(id);
            if (heading && text) heading.textContent = text;
        }
        const linkStatus = document.getElementById('filter-link-status');
        linkStatus.querySelector('[value="all"]').textContent = f.all;
        linkStatus.querySelector('[value="linked"]').textContent = f.linked;
        linkStatus.querySelector('[value="not_linked"]').textContent = f.not_linked;
        updateLabel('filter-upcoming', f.upcoming);
        updateLabel('filter-expired', f.expired);
        updateLabel('filter-finished', f.finished);
        updateLabel('filter-benefit-item', f.item);
        updateLabel('filter-benefit-badge', f.badge);
        updateLabel('filter-benefit-emote', f.emote);
        updateLabel('filter-benefit-other', f.other);

        const clearBtn = document.getElementById('clear-filters-btn');
        if (clearBtn) clearBtn.textContent = f.clear;
        for (const [id, key] of [['inventory-view-cards', 'card_view'], ['inventory-view-list', 'list_view'], ['inventory-group-by-game', 'group_by_game']]) {
            const label = t.gui?.inventory?.[key];
            if (label) document.getElementById(id)?.setAttribute('aria-label', label);
            if (label) document.getElementById(id)?.setAttribute('title', label);
        }

        const searchInput = document.getElementById('inventory-game-search');
        if (searchInput) searchInput.placeholder = f.search_placeholder;

    }

    // Update header elements
    if (t.gui?.header) {
        const languageLabel = document.querySelector('.language-selector span');
        if (languageLabel) languageLabel.textContent = t.gui.header.language;

        const pauseBtn = document.getElementById('pause-btn');
        if (pauseBtn && t.gui.status) {
            pauseBtn.textContent = state.paused ? t.gui.status.resume : `${t.gui.status.pause} ▾`;
            document.querySelectorAll('[data-pause-duration]').forEach(item => {
                item.textContent = t.gui.status[item.dataset.pauseKey];
            });
        }

        const statusText = document.getElementById('status-text');
        if (statusText && statusText.textContent === 'Initializing...') {
            statusText.textContent = t.gui.header.initializing;
        }

        // Update connection indicator
        const connIndicator = document.getElementById('connection-indicator');
        if (connIndicator) {
            if (state.connected) {
                connIndicator.textContent = '● ' + (t.gui.websocket.connected || 'Connected');
            } else {
                connIndicator.textContent = '● ' + (t.gui.websocket.disconnected || 'Disconnected');
            }
        }
    }
}

async function requestCampaignRefresh(endpoint, button, actionName) {
    if (button) button.disabled = true;

    try {
        const response = await fetch(endpoint, { method: 'POST' });
        if (!response.ok) {
            throw new Error(`${actionName} failed with HTTP ${response.status}`);
        }
        // Status will update via Socket.IO when backend starts operation
    } catch (error) {
        console.error(`Failed to ${actionName}:`, error);
    } finally {
        if (button) button.disabled = false;
    }
}

// Inventory and the Mining list share one reload; every reload button waits for it.
function reloadButtons() {
    return [...document.querySelectorAll('.reload-campaigns-btn')];
}

async function reloadCampaigns() {
    const buttons = reloadButtons();
    if (buttons.some(button => button.disabled)) return;
    buttons.forEach(button => { button.disabled = true; button.setAttribute('aria-busy', 'true'); });
    try {
        await requestCampaignRefresh('/api/reload', null, 'reload campaigns');
    } finally {
        buttons.forEach(button => { button.disabled = false; button.removeAttribute('aria-busy'); });
    }
}

async function clearAllCache() {
    const button = document.getElementById('clear-cache-btn');
    await requestCampaignRefresh('/api/cache/clear', button, 'clear cache');
}

async function dumpDiagnostics() {
    const button = document.getElementById('dump-diagnostics-btn');
    const result = document.getElementById('diagnostics-result');
    if (!button || !result || button.disabled) return;
    const t = state.translations?.gui?.settings;
    if (!t) return;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    result.textContent = t.diagnostics_saving;
    result.className = 'help-text';
    const agent = navigator.userAgent || '';
    const browser = /Edg\//.test(agent) ? 'Edge' : /Firefox\//.test(agent) ? 'Firefox'
        : /Chrome\//.test(agent) ? 'Chrome' : /Safari\//.test(agent) ? 'Safari' : 'Other';
    const platform = /Android/.test(agent) ? 'Android' : /iPhone|iPad/.test(agent) ? 'iOS'
        : /Windows/.test(agent) ? 'Windows' : /Macintosh/.test(agent) ? 'macOS'
        : /Linux/.test(agent) ? 'Linux' : 'Other';
    try {
        const response = await fetch('/api/diagnostics', {
            method: 'POST', headers: { 'Content-Type': 'application/json', 'X-TDM-Request': '1' },
            body: JSON.stringify({ browser: {
                width: Math.min(32000, Math.max(0, Math.round(window.innerWidth))),
                height: Math.min(32000, Math.max(0, Math.round(window.innerHeight))),
                browser, platform, tab: 'settings', online: Boolean(navigator.onLine),
                socket_connected: Boolean(socket && socket.connected)
            } })
        });
        const data = await response.json();
        if (!response.ok || data.success !== true || typeof data.file !== 'string') {
            reportSettingsError(result, response.status === 429 ? t.diagnostics_busy : t.diagnostics_error);
            result.className = 'help-text error';
            return;
        }
        result.textContent = t.diagnostics_saved.replace('{path}', `data/${data.file}`);
        result.className = 'help-text success';
    } catch (_) {
        reportSettingsError(result, t.diagnostics_error);
        result.className = 'help-text error';
    } finally {
        button.disabled = false;
        button.removeAttribute('aria-busy');
    }
}


// ==================== Tab Management ====================

function switchTab(tabName) {
    // Hide all tabs
    document.querySelectorAll('.tab-content').forEach(tab => {
        tab.classList.remove('active');
    });
    document.querySelectorAll('.tab-button').forEach(btn => {
        btn.classList.remove('active');
    });

    // Show selected tab
    document.getElementById(`${tabName}-tab`).classList.add('active');
    document.querySelector(`[data-tab="${tabName}"]`).classList.add('active');

    // Lazy-load history data each time the History tab is opened
    if (tabName === 'history') {
        loadHistory();
    }
}

function switchSettingsTab(name) {
    const buttons = [...document.querySelectorAll('[data-settings-tab]')];
    if (!buttons.some(button => button.dataset.settingsTab === name)) return;
    buttons.forEach(button => {
        const active = button.dataset.settingsTab === name;
        button.classList.toggle('active', active);
        button.setAttribute('aria-selected', String(active));
        button.setAttribute('tabindex', active ? '0' : '-1');
    });
    document.querySelectorAll('.settings-panel').forEach(panel => {
        panel.hidden = panel.id !== `settings-panel-${name}`;
    });
}

function handleSettingsTabKeydown(event) {
    const buttons = [...document.querySelectorAll('[data-settings-tab]')];
    const current = buttons.indexOf(event.currentTarget);
    if (current < 0) return;
    const positions = {ArrowRight: (current + 1) % buttons.length,
        ArrowLeft: (current + buttons.length - 1) % buttons.length,
        Home: 0, End: buttons.length - 1};
    if (!(event.key in positions)) return;
    event.preventDefault();
    const next = buttons[positions[event.key]];
    switchSettingsTab(next.dataset.settingsTab);
    next.focus();
}

function initializeSettingsTabs() {
    document.querySelectorAll('[data-settings-tab]').forEach(button => {
        button.addEventListener('click', () => switchSettingsTab(button.dataset.settingsTab));
        button.addEventListener('keydown', handleSettingsTabKeydown);
    });
}

// ==================== Event Listeners ====================

document.addEventListener('DOMContentLoaded', () => {
    window.addEventListener('pagehide', resetDiscordDraft);
    document.getElementById('now-watching-toggle').addEventListener('click', toggleNowWatchingPreview);
    // Fetch and display version information
    fetchAndDisplayVersion();

    // Tab switching
    document.querySelectorAll('.tab-button').forEach(button => {
        button.addEventListener('click', () => {
            switchTab(button.dataset.tab);
        });
    });
    initializeSettingsTabs();

    // Settings - auto-save on change
    document.getElementById('dark-mode').addEventListener('change', (e) => {
        // Apply dark mode immediately for instant feedback
        if (e.target.checked) {
            document.body.classList.add('dark-mode');
        } else {
            document.body.classList.remove('dark-mode');
        }
        // Then save settings
        saveSettings();
    });

    // Re-render when the column count changes (resizes, or the Inventory tab becoming visible).
    new ResizeObserver(() => {
        const grid = document.getElementById('inventory-grid');
        // Next frame: re-rendering inside the callback would trigger a ResizeObserver loop warning.
        if (grid.dataset.columns && String(inventoryColumnCount(grid)) !== grid.dataset.columns) requestAnimationFrame(renderInventory);
    }).observe(document.getElementById('inventory-grid'));
    document.getElementById('inventory-view-cards').addEventListener('click', () => setInventoryViewMode(false));
    document.getElementById('inventory-view-list').addEventListener('click', () => setInventoryViewMode(true));
    document.getElementById('inventory-group-by-game').addEventListener('click', () =>
        setInventoryGroupMode(!inventoryGroupingEnabled()));
    document.getElementById('reward-priority-enabled').addEventListener('change', event =>
        saveRewardPriority(event.target.checked ? displayedRewardOrder() : []));
    const crossGameRewards = document.getElementById('cross-game-rewards');
    // Prevent a second toggle during the write without disabling the focused control.
    crossGameRewards.addEventListener('click', event => {
        if (state.crossGameSaving) event.preventDefault();
    });
    crossGameRewards.addEventListener('change', onCrossGameRewardsChange);
    document.getElementById('priority-list-only').addEventListener('change', onPriorityModeChange);
    document.getElementById('language').addEventListener('change', saveSettings);
    document.getElementById('connection-quality').addEventListener('change', saveSettings);
    document.getElementById('minimum-refresh-interval').addEventListener('change', saveSettings);
    ['mining-hours-always', 'mining-hours-range', 'mining-hours-start', 'mining-hours-end']
        .forEach(id => document.getElementById(id).addEventListener('change', onMiningHoursChange));
    document.getElementById('drop-name-blacklist').addEventListener('change', saveSettings);
    for (const key of ['excluded_games', 'idle_channels', 'preferred_channels', 'preferred_stream_tags']) {
        document.getElementById(key.replaceAll('_', '-')).addEventListener('change', () => saveListSetting(key));
    }
    document.getElementById('auto-claim-global')?.addEventListener('change', event =>
        saveAutoClaimSettings('global', null, event.target.checked));
    document.getElementById('allow-unlinked-campaigns').addEventListener('change', onUnlinkedMiningChange);
    document.getElementById('prefer-followed-channels').addEventListener('change', onPreferFollowedChange);
    document.getElementById('join-chat').addEventListener('change', () => saveAdvancedSetting('join_chat'));
    document.getElementById('join-raids').addEventListener('change', () => saveAdvancedSetting('join_raids'));
    document.getElementById('predictions-enabled').addEventListener('change', savePredictions);
    document.getElementById('prefer-small-streamers').addEventListener('change', onPreferSmallChange);
    document.querySelectorAll('.notification-event')
        .forEach(input => input.addEventListener('change', onNotificationEventChange));
    // Proxy uses a manual "Set Proxy" button instead of auto-save
    document.getElementById('set-proxy-btn').addEventListener('click', saveProxy);
    document.getElementById('wanted-order-reset')?.addEventListener('click', () => saveWantedOrder([]));
    document.getElementById('wanted-order-info-btn')?.addEventListener('click', toggleWantedOrderInfo);
    document.getElementById('verify-proxy-btn').addEventListener('click', verifyProxy);
    document.getElementById('test-discord-btn').addEventListener('click', () => updateDiscordSettings('test'));
    document.getElementById('discord-webhook-url').addEventListener('input', () => {
        document.getElementById('discord-test-result').style.display = 'none';
    });
    document.getElementById('save-discord-btn').addEventListener('click', () => updateDiscordSettings('save'));
    document.getElementById('remove-discord-btn').addEventListener('click', () => updateDiscordSettings('remove'));
    document.getElementById('test-telegram-btn').addEventListener('click', testTelegramConnection);
    document.getElementById('save-telegram-btn').addEventListener('click', handleSaveTelegramClick);
    reloadButtons().forEach(button => button.addEventListener('click', reloadCampaigns));
    document.getElementById('clear-cache-btn').addEventListener('click', clearAllCache);
    document.getElementById('dump-diagnostics-btn').addEventListener('click', dumpDiagnostics);

    // History tab
    document.getElementById('history-btn-filter')?.addEventListener('click', () => {
        historyCurrentPage = 0;
        loadHistory();
    });
    document.getElementById('history-btn-export')?.addEventListener('click', exportHistoryCSV);
    document.getElementById('history-btn-stats')?.addEventListener('click', toggleHistoryStats);
    document.getElementById('history-btn-clear')?.addEventListener('click', clearHistory);
    document.getElementById('history-filter-game')?.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            historyCurrentPage = 0;
            loadHistory();
        }
    });


    // Games to watch management
    document.getElementById('select-linked-btn').addEventListener('click', selectLinkedGames);
    document.getElementById('games-link-filter').addEventListener('change', renderGamesToWatch);
    document.getElementById('select-all-btn').addEventListener('click', selectAllGames);
    document.getElementById('deselect-all-btn').addEventListener('click', deselectAllGames);
    document.getElementById('add-game-btn').addEventListener('click', addGameFromSearch);
    document.getElementById('games-filter').addEventListener('input', renderGamesToWatch);
    document.getElementById('games-filter').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            e.preventDefault();
            addGameFromSearch();
        }
    });

    // Inventory filters
    document.getElementById('filter-active').addEventListener('change', onInventoryFilterChange);
    document.getElementById('filter-link-status').addEventListener('change', onInventoryFilterChange);
    document.getElementById('filter-upcoming').addEventListener('change', onInventoryFilterChange);
    document.getElementById('filter-expired').addEventListener('change', onInventoryFilterChange);
    document.getElementById('filter-finished').addEventListener('change', onInventoryFilterChange);
    // Benefit type filters
    document.getElementById('filter-benefit-item').addEventListener('change', onInventoryFilterChange);
    document.getElementById('filter-benefit-badge').addEventListener('change', onInventoryFilterChange);
    document.getElementById('filter-benefit-emote').addEventListener('change', onInventoryFilterChange);
    document.getElementById('filter-benefit-other').addEventListener('change', onInventoryFilterChange);
    document.getElementById('clear-filters-btn').addEventListener('click', clearInventoryFilters);


    // Inventory game search dropdown
    const gameSearchInput = document.getElementById('inventory-game-search');
    gameSearchInput.addEventListener('focus', () => {
        showGameDropdown();
    });
    gameSearchInput.addEventListener('input', (e) => {
        renderGameDropdown(e.target.value);
    });
    gameSearchInput.addEventListener('keydown', handleGameSearchKeydown);

    // Click outside to close dropdown
    document.addEventListener('click', (e) => {
        const container = document.querySelector('.game-dropdown-container');
        if (container && !container.contains(e.target) && gameDropdownVisible) {
            closeGameDropdown();
        }
    });

    // Manual mode controls
    document.getElementById('manual-game').addEventListener('change', () => requestManualChannels(false));
    document.getElementById('manual-watch').addEventListener('click', () => requestManualChannels(true));
    const exitManualBtn = document.getElementById('exit-manual-btn');
    if (exitManualBtn) {
        exitManualBtn.addEventListener('click', exitManualMode);
    }
    document.getElementById('pause-btn').addEventListener('click', onPauseButton);
    document.getElementById('pause-btn').addEventListener('keydown', onPauseKeydown);
    document.getElementById('pause-menu').addEventListener('keydown', onPauseKeydown);
    document.querySelectorAll('[data-pause-duration]').forEach(item => {
        item.addEventListener('click', () => requestPause(true, item.dataset.pauseDuration || null));
    });
    document.addEventListener('click', (e) => {
        if (!e.target.closest('.pause-control')) setPauseMenuOpen(false);
    });

    // Fetch and populate available languages
    fetchAndPopulateLanguages();

    // Fetch and apply translations for the current language
    fetchAndApplyTranslations();

    // Request notification permission
    if ('Notification' in window && Notification.permission === 'default') {
        Notification.requestPermission();
    }
});


// ==================== Wanted Items Rendering ====================

// The queue order set here is temporary (until restart); Settings holds the default.
let lastWantedTree = [];
let pendingWantedTree = null;
let wantedDragActive = false;
let wantedOrderBusy = false;
let gameOrder = { active: false, games: [] };

function wantedText(key, fallback) {
    return state.translations.gui?.wanted?.[key] || fallback;
}

function updateGameOrder(info) {
    gameOrder = { active: info?.active === true, games: Array.isArray(info?.games) ? info.games : [] };
    const note = document.getElementById('wanted-order-note');
    const reset = document.getElementById('wanted-order-reset');
    if (note) {
        note.textContent = gameOrder.active
            ? wantedText('temporary', 'Temporary order until restart.')
            : wantedText('drag_hint', 'Drag games to change the order until restart. The Mining list in Settings stays the default.');
    }
    if (reset) {
        reset.textContent = wantedText('reset', 'Reset to Mining list order');
        reset.hidden = !gameOrder.active;
        reset.disabled = wantedOrderBusy;
    }
    renderWantedOrderInfo();
}

// The ⓘ panel names the rules the server sorts the queue by (stream_selector.py).
function renderWantedOrderInfo() {
    const button = document.getElementById('wanted-order-info-btn');
    const panel = document.getElementById('wanted-order-info');
    if (button) {
        const label = wantedText('order_info', 'Why is the queue in this order?');
        button.title = label;
        button.setAttribute('aria-label', label);
    }
    if (!panel) return;
    const settings = state.settings || {};
    const lines = [];
    if (gameOrder.active) {
        lines.push(wantedText('order_temporary', 'Games in the temporary order come first. Other games use the rules below.'));
    }
    lines.push(Array.isArray(settings.reward_priority) && settings.reward_priority.length
        ? wantedText('order_reward_types', 'Games in your Mining list are sorted by reward type, then by the earliest deadline for that type, then by saved list order. Change this in Settings → Mining → Reward types.')
        : wantedText('order_mining_list', 'Games in your Mining list follow its saved order.'));
    if (settings.priority_list_only === false || settings.cross_game_rewards?.length) {
        lines.push(wantedText('order_fallback', 'Other eligible games are placed after Mining list games in the default order.'));
    }
    panel.replaceChildren(...lines.map(text => makeElement('p', {}, text)));
}

function toggleWantedOrderInfo() {
    const button = document.getElementById('wanted-order-info-btn');
    const panel = document.getElementById('wanted-order-info');
    if (!button || !panel) return;
    panel.hidden = !panel.hidden;
    button.setAttribute('aria-expanded', String(!panel.hidden));
    renderWantedOrderInfo();
}

function setWantedOrderError(visible) {
    const error = document.getElementById('wanted-order-error');
    if (!error) return;
    error.textContent = visible ? wantedText('save_error', 'Could not change the queue order. Please try again.') : '';
    error.hidden = !visible;
}

async function saveWantedOrder(games) {
    if (wantedOrderBusy) return false;
    const previous = lastWantedTree;
    let optimistic = null;
    if (games.length) {
        // Show the new order at once; the server broadcast confirms it.
        const rank = new Map(games.map((name, index) => [name.toLowerCase(), index]));
        const reordered = [...previous].sort((a, b) =>
            (rank.get(a.game_name.toLowerCase()) ?? games.length) - (rank.get(b.game_name.toLowerCase()) ?? games.length));
        renderWantedItems(reordered);
        optimistic = lastWantedTree;
    }
    wantedOrderBusy = true;
    updateGameOrder(gameOrder);
    try {
        const response = await fetch('/api/wanted-order', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ games })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.success !== true) throw new Error('wanted_order_failed');
        setWantedOrderError(false);
        updateGameOrder(data);
        return true;
    } catch (error) {
        setWantedOrderError(true);
        // Undo only our own optimistic view; the server may have applied the order
        // anyway (lost reply), so fetch the real queue rather than trusting a snapshot.
        if (optimistic === null || lastWantedTree === optimistic) renderWantedItems(previous);
        if (typeof socket !== 'undefined') socket.emit('get_wanted_items');
        return false;
    } finally {
        wantedOrderBusy = false;
        updateGameOrder(gameOrder);
    }
}

function handleWantedDragStart(e) {
    // Only the game row moves; links and artwork inside it must not start a drag.
    // A phone's native long-press drag must not compete with our touch hold.
    if (e.target !== e.currentTarget || wantedOrderBusy || wantedTouch) {
        e.preventDefault();
        return;
    }
    wantedDragActive = true;
    handleDragStart(e);
}

function handleWantedDragEnd(e) {
    e.target.classList.remove('dragging');
    wantedDragActive = false;
    draggedElement = null;
    const container = document.getElementById('wanted-items-list');
    const order = Array.from(container.querySelectorAll('.wanted-game-group')).map(group => group.dataset.game);
    const changed = order.some((game, index) => game !== lastWantedTree[index]?.game_name);
    const pending = pendingWantedTree;
    pendingWantedTree = null;
    if (changed) {
        saveWantedOrder(order);
    } else if (pending) {
        renderWantedItems(pending);
    }
}

// Touch screens have no native drag-and-drop: press and hold a card, then drag it.
// Moving before the hold ends is an ordinary scroll.
const WANTED_TOUCH_HOLD_MS = 350;
let wantedTouch = null;

function flushPendingWantedItems() {
    const pending = pendingWantedTree;
    pendingWantedTree = null;
    if (pending !== null) renderWantedItems(pending);
}

function handleWantedTouchStart(e) {
    if (wantedOrderBusy || wantedDragActive || wantedTouch || e.touches.length !== 1 || e.target.closest('a')) return;
    const row = e.currentTarget;
    const touch = e.touches[0];
    const gesture = { row, x: touch.clientX, y: touch.clientY, active: false, timer: null };
    wantedTouch = gesture;
    gesture.timer = setTimeout(() => {
        // A cancelled hold must not restart or activate a newer gesture.
        if (wantedTouch !== gesture) return;
        if (row.parentNode !== document.getElementById('wanted-items-list')) {
            wantedTouch = null;
            flushPendingWantedItems();
            return;
        }
        gesture.active = true;
        wantedDragActive = true;
        draggedElement = row;
        row.classList.add('dragging');
    }, WANTED_TOUCH_HOLD_MS);
}

function handleWantedTouchMove(e) {
    if (!wantedTouch) return;
    const touch = e.touches[0];
    if (!wantedTouch.active) {
        if (Math.hypot(touch.clientX - wantedTouch.x, touch.clientY - wantedTouch.y) > 10) {
            clearTimeout(wantedTouch.timer);
            wantedTouch = null;
            flushPendingWantedItems();
        }
        return;
    }
    e.preventDefault(); // keep the page still while a card is held
    // Near the screen edge, scroll so a long queue can be reordered end to end.
    const edge = 60;
    if (touch.clientY < edge) window.scrollBy(0, -12);
    else if (touch.clientY > window.innerHeight - edge) window.scrollBy(0, 12);
    const target = document.elementFromPoint(touch.clientX, touch.clientY);
    if (target) {
        dragOverRows({ target, clientX: touch.clientX, clientY: touch.clientY, dataTransfer: {} }, '.wanted-game-group');
    }
}

function handleWantedTouchEnd(e) {
    if (!wantedTouch) return;
    clearTimeout(wantedTouch.timer);
    const { row, active } = wantedTouch;
    wantedTouch = null;
    if (!active) {
        flushPendingWantedItems();
        return;
    }
    e.preventDefault();
    if (e.type === 'touchcancel') {
        // An interrupted hold restores the order shown before it started.
        row.classList.remove('dragging');
        wantedDragActive = false;
        draggedElement = null;
        const pending = pendingWantedTree;
        pendingWantedTree = null;
        renderWantedItems(pending || lastWantedTree);
        return;
    }
    handleWantedDragEnd({ target: row });
}

function updateWantedDropProgress(drops) {
    const byId = new Map(drops.filter(Boolean).map(drop => [drop.id, drop]));
    const patched = new Map();
    // Patch both the shown and any deferred tree in place; never re-render under a drag.
    [lastWantedTree, pendingWantedTree || []].forEach(tree => tree.forEach(game => game.campaigns.forEach(campaign =>
        campaign.drops.forEach(drop => {
            const update = byId.get(drop.id);
            if (update && (update.current_minutes !== drop.current_minutes || update.progress !== drop.progress)) {
                drop.current_minutes = update.current_minutes;
                drop.progress = update.progress;
                patched.set(drop.id, drop);
            }
        }))));
    if (patched.size === 0) return;
    // Patch the shown rows in place: no rebuild, so focus and drags are untouched.
    document.getElementById('wanted-items-list')?.querySelectorAll('.wanted-drop-item').forEach(row => {
        const drop = patched.get(row.dataset.dropId);
        const bar = row.querySelectorAll('.inventory-drop-progress')[0];
        if (!drop || !bar) return;
        bar.setAttribute('aria-valuenow', dropPercent(drop));
        bar.children[0].style.width = `${dropPercent(drop)}%`;
        row.querySelectorAll('.wanted-drop-minutes')[0].textContent = wantedMinutesText(drop);
    });
}

function wantedMinutesText(drop) {
    return `${drop.current_minutes} / ${drop.required_minutes} · ${dropPercent(drop)}%`;
}

function renderWantedItems(tree) {
    const container = document.getElementById('wanted-items-list');
    if (!container) return;
    if (wantedDragActive || wantedTouch) {
        // Preserve the touch source from the initial hold through the active drag.
        pendingWantedTree = tree;
        return;
    }
    lastWantedTree = Array.isArray(tree) ? tree : [];
    if (state.settings?.cross_game_rewards?.length) renderChannels();

    container.innerHTML = '';

    if (lastWantedTree.length === 0) {
        const emptyMsg = state.translations.gui?.wanted?.none || 'No wanted drops queued...';
        container.replaceChildren(makeElement('p', { class: 'empty-message-small' }, emptyMsg));
        return;
    }

    lastWantedTree.forEach((gameGroup, index) => {
        const groupEl = document.createElement('div');
        groupEl.className = 'wanted-game-group';
        groupEl.draggable = true;
        groupEl.dataset.game = gameGroup.game_name;
        groupEl.title = wantedText('drag_hint', '');

        // Game Icon
        let iconUrl = gameGroup.game_icon;
        if (iconUrl) {
            iconUrl = iconUrl.replace('{width}', '144').replace('{height}', '192');
        }

        const headerChildren = [makeElement('span', { class: 'wanted-game-index' }, `#${index + 1}`)];
        if (iconUrl) {
            const icon = makeImageElement(iconUrl, gameGroup.game_name, 'wanted-game-icon');
            icon.draggable = false;
            headerChildren.push(icon);
        }
        headerChildren.push(makeElement('span', { class: 'wanted-game-title' }, gameGroup.game_name));
        // Same drag cue as the Mining list; the whole card is the drag target.
        headerChildren.push(makeElement('span', { class: 'drag-handle wanted-drag-handle', 'aria-hidden': 'true' }, '☰'));

        const headerEl = makeElement('div', { class: 'wanted-game-header' }, '', el => {
            headerChildren.forEach(child => el.appendChild(child));
        });
        groupEl.appendChild(headerEl);

        const campaignListEl = document.createElement('div');
        campaignListEl.className = 'wanted-campaign-list';

        gameGroup.campaigns.forEach(campaign => {
            const dropContainer = makeElement('div', {});
            const cardEl = makeElement('div', { class: 'wanted-card' }, '', el => {
                el.appendChild(makeElement('div', { class: 'wanted-card-header' }, '', h =>
                    h.appendChild(makeElement('a', { href: campaign.url, target: '_blank', rel: 'noopener noreferrer', class: 'wanted-card-campaign-link', title: campaign.name, draggable: 'false' }, campaign.name))
                ));
                el.appendChild(makeElement('div', { class: 'wanted-card-body' }, '', b =>
                    b.appendChild(dropContainer)
                ));
            });

            campaign.drops.forEach(drop => {
                const dropEl = makeElement('div', { class: 'wanted-drop-item' }, '', el => {
                    if (drop.image_url) {
                        const icon = makeImageElement(drop.image_url, '', 'wanted-drop-icon');
                        icon.draggable = false;
                        el.appendChild(icon);
                    }
                    el.appendChild(makeElement('div', { class: 'wanted-drop-info' }, '', info => {
                        info.appendChild(makeElement('span', { class: 'wanted-drop-name', title: drop.name }, drop.name));
                        // Only list rewards whose name adds something beyond the drop name.
                        drop.benefits.filter(benefit => benefit !== drop.name).forEach(benefit => {
                            info.appendChild(makeElement('span', { class: 'wanted-benefit-pill' }, benefit));
                        });
                        if (drop.required_minutes > 0) {
                            info.appendChild(makeDropProgressBar(drop));
                            info.appendChild(makeElement('span', { class: 'wanted-drop-minutes' },
                                wantedMinutesText(drop)));
                        }
                    }));
                });
                dropEl.dataset.dropId = drop.id;
                dropContainer.appendChild(dropEl);
            });

            campaignListEl.appendChild(cardEl);
        });

        groupEl.appendChild(campaignListEl);
        groupEl.addEventListener('dragstart', handleWantedDragStart);
        groupEl.addEventListener('dragover', handleWantedDragOver);
        groupEl.addEventListener('drop', handleDrop);
        groupEl.addEventListener('dragend', handleWantedDragEnd);
        groupEl.addEventListener('touchstart', handleWantedTouchStart, { passive: true });
        groupEl.addEventListener('touchmove', handleWantedTouchMove, { passive: false });
        groupEl.addEventListener('touchend', handleWantedTouchEnd);
        groupEl.addEventListener('touchcancel', handleWantedTouchEnd);
        groupEl.addEventListener('contextmenu', e => { if (wantedTouch?.active) e.preventDefault(); });
        container.appendChild(groupEl);
    });
}

// ==================== Drop History ====================

const HISTORY_PAGE_SIZE = 50;
let historyAllEntries = [];
let historyCurrentPage = 0;
let historyStatsVisible = false;
let historyTotal = null;
let historyStatsData = null;
let historyMessage = {key: 'loading', values: {}};
let historyRequestId = 0;

function historyText(key, values = {}) {
    let text = state.translations.gui?.history?.[key] || key;
    Object.entries(values).forEach(([name, value]) => {
        text = text.replaceAll('{' + name + '}', String(value));
    });
    return text;
}

function translateHistory() {
    document.querySelectorAll('[data-history-key]').forEach(element => {
        element.textContent = historyText(element.dataset.historyKey);
    });
    document.querySelectorAll('[data-history-placeholder]').forEach(element => {
        const label = historyText(element.dataset.historyPlaceholder);
        element.placeholder = label;
        element.setAttribute('aria-label', label);
    });
    if (historyTotal !== null) updateHistoryCount(historyTotal, historyAllEntries.length);
    if (historyMessage) setHistoryTbodyMessage(historyMessage.key, historyMessage.values);
    else renderHistoryPage(historyCurrentPage);
    renderHistoryPagination();
    if (historyStatsData) renderHistoryStats(historyStatsData);
}

async function loadHistory() {
    const requestId = ++historyRequestId;
    const game = document.getElementById('history-filter-game')?.value.trim() || '';
    const since = document.getElementById('history-filter-since')?.value || '';

    const params = new URLSearchParams();
    if (game) params.set('game', game);
    if (since) params.set('since', since);
    params.set('limit', '5000');

    try {
        const res = await fetch(`/api/history?${params.toString()}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();

        if (requestId !== historyRequestId) return;
        historyAllEntries = data.entries || [];
        historyTotal = data.total;
        historyCurrentPage = Math.min(historyCurrentPage, Math.max(0, Math.ceil(historyAllEntries.length / HISTORY_PAGE_SIZE) - 1));
        updateHistoryCount(data.total, historyAllEntries.length);
        renderHistoryPage(historyCurrentPage);
        renderHistoryPagination();
    } catch (err) {
        if (requestId !== historyRequestId) return;
        historyAllEntries = [];
        historyTotal = null;
        const count = document.getElementById('history-count');
        if (count) count.textContent = '';
        renderHistoryPagination();
        setHistoryTbodyMessage('load_error', {error: err.message});
    }
}

function renderHistoryPage(page) {
    const tbody = document.getElementById('history-tbody');
    if (!tbody) return;

    const start = page * HISTORY_PAGE_SIZE;
    const slice = historyAllEntries.slice(start, start + HISTORY_PAGE_SIZE);

    if (slice.length === 0) {
        setHistoryTbodyMessage('empty');
        return;
    }

    while (tbody.firstChild) tbody.removeChild(tbody.firstChild);

    historyMessage = null;
    slice.forEach((entry, idx) => {
        const tr = document.createElement('tr');
        tr.style.cssText =
            'border-bottom: 1px solid var(--border-color, #333);' +
            (idx % 2 === 0
                ? 'background: var(--bg-row-even, transparent);'
                : 'background: var(--bg-row-odd, rgba(255,255,255,0.02));');

        const claimedAt = new Date(entry.claimed_at);
        const dateStr = isNaN(claimedAt) ? entry.claimed_at : claimedAt.toLocaleString();

        appendHistoryCell(tr, dateStr, 'white-space:nowrap');
        appendHistoryCell(tr, entry.game, 'font-weight:600');
        appendHistoryCell(tr, entry.campaign);
        appendHistoryCell(tr, entry.drop_name);
        appendHistoryCell(
            tr,
            Array.isArray(entry.benefits) ? entry.benefits.join(', ') : entry.benefits,
            'color:var(--text-muted,#888); font-size:0.85em'
        );
        appendHistoryCell(tr, String(entry.required_minutes), 'text-align:right');

        tbody.appendChild(tr);
    });
}

function appendHistoryCell(tr, text, extraStyle) {
    const td = document.createElement('td');
    td.style.cssText = 'padding: 8px 12px;' + (extraStyle || '');
    td.textContent = text;
    tr.appendChild(td);
}

function setHistoryTbodyMessage(key, values = {}) {
    historyMessage = {key, values};
    const tbody = document.getElementById('history-tbody');
    if (!tbody) return;
    while (tbody.firstChild) tbody.removeChild(tbody.firstChild);

    const tr = document.createElement('tr');
    const td = document.createElement('td');
    td.colSpan = 6;
    td.style.cssText = 'padding:24px; text-align:center; color:var(--text-muted,#888)';
    td.textContent = historyText(key, values);
    tr.appendChild(td);
    tbody.appendChild(tr);
}

function updateHistoryCount(total, returned) {
    const el = document.getElementById('history-count');
    if (!el) return;
    el.textContent = returned < total
        ? historyText('filtered_count', {shown: returned, total})
        : historyText('count', {total});
}

function renderHistoryPagination() {
    const container = document.getElementById('history-pagination');
    if (!container) return;
    while (container.firstChild) container.removeChild(container.firstChild);

    const totalPages = Math.ceil(historyAllEntries.length / HISTORY_PAGE_SIZE);
    if (totalPages <= 1) return;

    if (historyCurrentPage > 0) {
        container.appendChild(makeHistoryPageBtn(historyText('previous'), () => {
            historyCurrentPage--;
            renderHistoryPage(historyCurrentPage);
            renderHistoryPagination();
            scrollHistoryToTable();
        }));
    }

    historyPageRange(historyCurrentPage, totalPages).forEach((p) => {
        if (p === '…') {
            const span = document.createElement('span');
            span.textContent = '…';
            span.style.padding = '5px 8px';
            container.appendChild(span);
        } else {
            const btn = makeHistoryPageBtn(String(p + 1), () => {
                historyCurrentPage = p;
                renderHistoryPage(historyCurrentPage);
                renderHistoryPagination();
                scrollHistoryToTable();
            });
            if (p === historyCurrentPage) {
                btn.style.background = 'var(--accent,#7287fd)';
                btn.style.color = '#fff';
            }
            container.appendChild(btn);
        }
    });

    if (historyCurrentPage < totalPages - 1) {
        container.appendChild(makeHistoryPageBtn(historyText('next'), () => {
            historyCurrentPage++;
            renderHistoryPage(historyCurrentPage);
            renderHistoryPagination();
            scrollHistoryToTable();
        }));
    }
}

function makeHistoryPageBtn(label, onClick) {
    const btn = document.createElement('button');
    btn.textContent = label;
    btn.style.cssText =
        'padding:5px 12px; border-radius:6px; border:1px solid var(--border-color,#444);' +
        'background:var(--bg-button,#313244); color:var(--text-primary,#cdd6f4); cursor:pointer;';
    btn.addEventListener('click', onClick);
    return btn;
}

function historyPageRange(current, total) {
    if (total <= 7) return Array.from({ length: total }, (_, i) => i);

    const pages = [];
    if (current <= 3) {
        pages.push(0, 1, 2, 3, 4, '…', total - 1);
    } else if (current >= total - 4) {
        pages.push(0, '…', total - 5, total - 4, total - 3, total - 2, total - 1);
    } else {
        pages.push(0, '…', current - 1, current, current + 1, '…', total - 1);
    }
    return pages;
}

function scrollHistoryToTable() {
    document.getElementById('history-table')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function exportHistoryCSV() {
    const game = document.getElementById('history-filter-game')?.value.trim() || '';
    const since = document.getElementById('history-filter-since')?.value || '';

    const params = new URLSearchParams();
    if (game) params.set('game', game);
    if (since) params.set('since', since);

    const url = `/api/history/export.csv?${params.toString()}`;

    const a = document.createElement('a');
    a.href = url;
    a.download = game ? `drop_history_${game}.csv` : 'drop_history.csv';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
}

async function toggleHistoryStats() {
    const panel = document.getElementById('history-stats-panel');
    if (!panel) return;

    historyStatsVisible = !historyStatsVisible;
    panel.style.display = historyStatsVisible ? 'block' : 'none';

    if (!historyStatsVisible) return;

    try {
        const res = await fetch('/api/history/stats');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        historyStatsData = data;
        document.getElementById('history-stats-error').textContent = '';
        renderHistoryStats(data);
    } catch (err) {
        document.getElementById('history-stats-error').textContent = historyText('stats_error', {error: err.message});
    }
}

function renderHistoryStats(data) {
    const totalEl = document.getElementById('stats-total');
    if (totalEl) totalEl.textContent = data.total_drops;

    const gameEl = document.getElementById('stats-by-game');
    if (gameEl) {
        while (gameEl.firstChild) gameEl.removeChild(gameEl.firstChild);

        const label = makeElement('div', {
            style: 'font-size:0.75rem; color:var(--text-muted,#888); margin-bottom:6px; text-transform:uppercase; letter-spacing:0.05em;'
        }, historyText('by_game'));
        gameEl.appendChild(label);

        Object.entries(data.by_game || {}).slice(0, 10).forEach(([game, count]) => {
            const row = makeElement('div', {
                style: 'display:flex; justify-content:space-between; gap:16px; padding:2px 0;'
            });
            row.appendChild(makeElement('span', {}, game));
            row.appendChild(makeElement('span', {
                style: 'font-weight:700; color:var(--accent,#7287fd)'
            }, count));
            gameEl.appendChild(row);
        });
    }

    const monthEl = document.getElementById('stats-by-month');
    if (monthEl) {
        while (monthEl.firstChild) monthEl.removeChild(monthEl.firstChild);

        const label = makeElement('div', {
            style: 'font-size:0.75rem; color:var(--text-muted,#888); margin-bottom:6px; text-transform:uppercase; letter-spacing:0.05em;'
        }, historyText('by_month'));
        monthEl.appendChild(label);

        Object.entries(data.by_month || {}).reverse().slice(0, 6).forEach(([month, count]) => {
            const row = makeElement('div', {
                style: 'display:flex; justify-content:space-between; gap:16px; padding:2px 0;'
            });
            row.appendChild(makeElement('span', {}, month));
            row.appendChild(makeElement('span', {
                style: 'font-weight:700; color:var(--accent,#7287fd)'
            }, count));
            monthEl.appendChild(row);
        });
    }
}

async function clearHistory() {
    const confirmed = window.confirm(
        historyText('clear_confirm')
    );
    if (!confirmed) return;

    try {
        const res = await fetch('/api/history', {
            method: 'DELETE',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ confirm: true }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);

        historyRequestId++;
        historyAllEntries = [];
        historyTotal = 0;
        historyStatsData = {total_drops: 0, by_game: {}, by_month: {}};
        historyCurrentPage = 0;
        updateHistoryCount(0, 0);
        setHistoryTbodyMessage('cleared');
        renderHistoryPagination();

        if (historyStatsVisible) {
            const totalEl = document.getElementById('stats-total');
            if (totalEl) totalEl.textContent = '0';

            ['stats-by-game', 'stats-by-month'].forEach((id) => {
                const el = document.getElementById(id);
                if (el) while (el.firstChild) el.removeChild(el.firstChild);
            });
        }
    } catch (err) {
        alert(historyText('clear_error', {error: err.message}));
    }
}

// ==================== DOM Utilities ====================

const TRUSTED_HELP_LINKS = new Set(['https://www.twitch.tv/drops/campaigns',
    'https://support.discord.com/hc/en-us/articles/228383668-Intro-to-Webhooks', 'https://t.me/BotFather']);

function tgHelpSetup(t) {
    const tg = (t.settings && t.settings.telegram) || (t.gui && t.gui.settings && t.gui.settings.telegram) || null;
    if (!tg) return null;
    return {
        title: tg.name || 'Telegram Notifications',
        description: tg.description || 'Receive instant notifications on Telegram when you claim drops. Setup instructions:',
        steps: tg.setup_steps || [
            'Go to @BotFather on Telegram',
            'Create a new bot with /newbot command',
            'Save the bot token you receive',
            'Start your new bot by searching for it and clicking /start (or send any message)',
            'Get your Chat ID by opening this URL in browser (replace TOKEN): https://api.telegram.org/botTOKEN/getUpdates',
            'Find your user ID in the response - it is the number in "from": {"id": YOUR_ID}',
            'Enter the token and Chat ID in Settings and click Test Connection'
        ]
    };
}

/**
 * @param {string} tag
 * @param {Record<string, string|number|boolean>} attrs
 * @param {string|number|null} text
 * @param {(el: HTMLElement) => void|null} callback
 */
function makeElement(tag, attrs = {}, text = null, callback = null) {
    const el = document.createElement(tag);
    Object.entries(attrs).forEach(([key, value]) => el.setAttribute(key, String(value)));
    if (text !== null && text !== undefined) {
        el.textContent = String(text);
    }
    if (callback) {
        callback(el);
    }
    return el;
}

function dropPercent(drop) {
    return Number.isFinite(drop.progress) ? Math.max(0, Math.min(100, Math.round(drop.progress * 100))) : 0;
}

function makeDropProgressBar(drop) {
    const percent = dropPercent(drop);
    const progress = makeElement('div', { class: 'inventory-drop-progress', role: 'progressbar',
        'aria-label': drop.name, 'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': percent });
    const fill = makeElement('span');
    fill.style.width = `${percent}%`;
    progress.appendChild(fill);
    return progress;
}

function makeImageElement(src, alt, className) {
    const image = makeElement('img', { src, alt, class: className });
    image.onerror = () => {
        image.style.display = 'none';
    };
    return image;
}

function makeHelpList(tag, items) {
    return makeElement(tag, {}, null, list => {
        items.forEach(item => {
            list.appendChild(makeElement('li', {}, null, li => appendTrustedHelpContent(li, item)));
        });
    });
}

function appendTrustedHelpContent(parent, text) {
    const source = String(text);
    const linkPattern = /<a\b[^>]*\bhref=(["'])(https:\/\/support\.discord\.com\/hc\/en-us\/articles\/228383668-Intro-to-Webhooks|https:\/\/www\.twitch\.tv\/drops\/campaigns|https:\/\/t\.me\/BotFather)\1[^>]*>(.*?)<\/a>/gi;
    let lastIndex = 0;
    let match;
    let matched = false;

    while ((match = linkPattern.exec(source)) !== null) {
        matched = true;
        if (match.index > lastIndex) {
            parent.appendChild(document.createTextNode(source.slice(lastIndex, match.index)));
        }
        const href = match[2];
        if (TRUSTED_HELP_LINKS.has(href)) {
            parent.appendChild(makeElement('a', { href, target: '_blank', rel: 'noopener noreferrer' }, match[3]));
        } else {
            parent.appendChild(document.createTextNode(match[0]));
        }
        lastIndex = linkPattern.lastIndex;
    }

    if (!matched) {
        parent.textContent = source;
        return;
    }

    if (lastIndex < source.length) {
        parent.appendChild(document.createTextNode(source.slice(lastIndex)));
    }
}
