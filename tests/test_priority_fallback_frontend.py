"""Exercise priority-only settings and fallback channel rendering without Twitch."""

import json
from pathlib import Path

import pytest

from tests.javascript_helpers import NODE
from tests.test_telegram_frontend import run_javascript


ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")


DOM = r"""
const assert = require('node:assert/strict');
class Element {
    constructor(tag) {
        this.tag = tag; this.children = []; this.attrs = {}; this.style = {};
        this.events = {}; this._text = '';
        this.classList = {add() {}};
    }
    set textContent(value) { this.children = []; this._text = String(value); }
    get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
    set innerHTML(value) { assert.equal(value, '', 'translated HTML must never be injected'); this.replaceChildren(); }
    replaceChildren(...children) { this._text = ''; this.children = children; }
    appendChild(child) { this.children.push(child); return child; }
    setAttribute(name, value) { this.attrs[name] = value; }
    addEventListener(name, handler) { this.events[name] = handler; }
    querySelector(selector) { return selector === 'input' ? this.children.find(child => child.tag === 'input') : null; }
}
"""


def test_strict_default_and_fallback_rendering_preserve_watched_channel_and_saved_games():
    run_javascript(
        ["makeElement", "channelMatchesGameFilter", "renderChannels"],
        DOM + r"""
const container = new Element('div');
const document = {
    getElementById: id => id === 'channels-list' ? container : null,
    createElement: tag => new Element(tag),
    createTextNode: text => ({textContent: String(text)}),
};
function updateNowWatching() {}
function selectChannel() {}
const games = Object.freeze(['rust']);
const state = {
    settings: {games_to_watch: games}, translations: {},
    channels: {
        selected: {id: 'selected', name: 'Selected', game: 'Rust', online: true, viewers: 10},
        watched: {id: 'watched', name: 'Watching', game: 'Another game', watching: true, online: true},
        other: {id: 'other', name: 'Fallback', game: 'Another game', online: true, viewers: 100},
        unknown: {id: 'unknown', name: 'No category', game: null, online: true},
    },
};
function names() { return container.children.map(row => row.children[1].children[0].textContent); }
for (const value of [undefined, true, null, 0]) {
    state.settings.priority_list_only = value;
    renderChannels();
    assert.deepEqual(names(), ['Watching', 'Selected'], 'strict mode must preserve case-insensitive matches and the watched channel');
    assert.equal(state.settings.games_to_watch, games);
}
state.settings.priority_list_only = false;
renderChannels();
assert.deepEqual(names(), ['Watching', 'Fallback', 'Selected', 'No category']);
assert.equal(state.settings.games_to_watch, games, 'fallback must not extend the saved list');
state.settings.priority_list_only = true;
renderChannels();
assert.deepEqual(names(), ['Watching', 'Selected']);
const lastWantedTree = [{game_name:'ANOTHER GAME'}];
state.settings.cross_game_rewards = ['BADGE'];
renderChannels();
assert.deepEqual(names(), ['Watching', 'Fallback', 'Selected']);
assert.deepEqual(games, ['rust']);
state.settings.cross_game_rewards = [];
state.settings.games_to_watch = [];
renderChannels();
assert.equal(container.children.length, 4, 'an empty selected list keeps the existing all-games behavior');
""",
    )


def test_manual_game_preview_requires_explicit_channel_and_ignores_stale_results():
    run_javascript(["showManualGames", "requestManualChannels"], DOM + r"""
const elements = {};
const document = {getElementById: id => elements[id] ||= new Element('select')};
function Option(text, value) { this.textContent = String(text); this.value = String(value); }
const state = {translations: {gui: {channels: {manual_excluded: 'Choose once', manual_unavailable: 'Try again'}}}};
const calls = [];
const games = [{id: 3, name: '<img src=x>'}];
let fetch = async (path, options) => {
    assert.equal(path, '/api/channels/manual');
    calls.push(JSON.parse(options.body));
    return {ok: true, json: async () => ({channels: [{id: 5, name: '<b>Example</b>'}]})};
};
(async () => {
    showManualGames([]);
    assert.equal(elements['manual-picker'].hidden, true);
    showManualGames(games);
    const game = elements['manual-game'], channel = elements['manual-channel'];
    assert.equal(game.children[1].textContent, games[0].name);
    assert.equal(elements['manual-label'].textContent, 'Choose once');
    assert.deepEqual(calls, []);
    game.value = '3';
    await requestManualChannels(false);
    assert.deepEqual(calls, [{game_id: 3}]);
    assert.equal(channel.children[0].textContent, '<b>Example</b>');
    assert.equal(elements['manual-choice'].hidden, false);
    channel.value = '5';
    await requestManualChannels(true);
    assert.deepEqual(calls[1], {game_id: 3, channel_id: 5});
    assert.equal(game.value, '');
    assert.equal(elements['manual-choice'].hidden, true);
    game.value = '3';
    const pending = requestManualChannels(false);
    showManualGames([]);
    await pending;
    assert.equal(elements['manual-picker'].hidden, true);
    assert.equal(elements['manual-choice'].hidden, true);
    showManualGames(games);
    game.value = '3';
    fetch = async () => { throw Error('secret'); };
    await requestManualChannels(false);
    assert.equal(elements['manual-result'].textContent, 'Try again');
    assert.equal(game.disabled, false);
})().catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_autosave_sends_bounded_numbers_and_leaves_empty_fields_alone():
    run_javascript(
        ["saveSettings"],
        r"""
const assert = require('node:assert/strict');
const elements = {
    'dark-mode': {checked: true},
    'language': {value: 'English'},
    'connection-quality': {min: '1', max: '6'},
    'minimum-refresh-interval': {min: '1', max: '1440'},
};
const document = {getElementById: id => elements[id]};
const state = {settings: {}};
const writes = [];
function getInventoryFilters() { return {}; }
function parseDropNameBlacklist() { return []; }
async function queueSettingsWrite(settings) { writes.push(JSON.parse(JSON.stringify(settings))); }

(async () => {
    const quality = elements['connection-quality'];
    const refresh = elements['minimum-refresh-interval'];
    for (const [rawQuality, rawRefresh, savedQuality, savedRefresh] of [
        ['0', '2000', 1, 1440],
        ['7', '-5', 6, 1],
        ['3', '1e3', 3, 1000],
        ['2.9', '1e4', 2, 1440],
        ['', '', null, null],
    ]) {
        quality.value = rawQuality;
        refresh.value = rawRefresh;
        await saveSettings();
        const saved = writes.at(-1);
        assert.deepEqual([saved.connection_quality, saved.minimum_refresh_interval_minutes],
            [savedQuality, savedRefresh]);
        assert.deepEqual([String(quality.value), String(refresh.value)],
            [String(savedQuality ?? ''), String(savedRefresh ?? '')]);
        assert.equal(saved.dark_mode, true);
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


def test_settings_restore_strict_default_and_both_explicit_modes_without_changing_games():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange"],
        r"""
const assert = require('node:assert/strict');
const elements = {};
const document = {
    getElementById(id) { return elements[id] ??= {checked: false, value: '', style: {}}; },
    body: {classList: {add() {}, remove() {}}},
};
const state = {settings: {}};
let availableGames = new Set(), selectedInventoryGames = [];
function applyInventoryViewMode() {}
function renderGamesToWatch() {}
function renderChannels() {}
function renderInventory() {}
function updateGameTagsDisplay() {}
const games = Object.freeze(['Rust', 'Game B']);
for (const [settings, expected] of [
    [{games_to_watch: games}, true],
    [{games_to_watch: games, priority_list_only: false}, false],
    [{games_to_watch: games, priority_list_only: true}, true],
]) {
    updateSettingsUI(settings);
    assert.equal(document.getElementById('priority-list-only').checked, expected);
    assert.equal(state.settings.games_to_watch, games);
}
""",
    )


PRIORITY_SETUP = r"""
const assert = require('node:assert/strict');
const games = Object.freeze(['Game B', 'Rust']);
const elements = {};
const document = {
    getElementById(id) { return elements[id] ??= {checked: false, value: '1', style: {}, disabled: false}; },
    body: {classList: {add() {}, remove() {}}},
};
const state = {
    settings: {games_to_watch: games},
    translations: {gui: {settings: {priority_list_only_save_error: '<img> Could not save priority'}}},
};
const input = document.getElementById('priority-list-only');
let availableGames = new Set(), selectedInventoryGames = [];
let renderedModes = [], toasts = [];
function applyInventoryViewMode() {}
function renderGamesToWatch() {}
function renderChannels() { renderedModes.push(state.settings.priority_list_only !== false); }
function renderInventory() {}
function updateGameTagsDisplay() {}
function getInventoryFilters() { return {}; }
function showToast(...args) { toasts.push(args); }
"""


@pytest.mark.parametrize("strict", [False, True])
def test_priority_save_confirms_explicit_mode_once_and_preserves_selected_order(strict):
    run_javascript(
        ["onPriorityModeChange", "updateSettingsUI", "toggleMiningHoursRange"],
        PRIORITY_SETUP + "\nconst strict = " + json.dumps(strict) + ";\n" + r"""
(async () => {
    state.settings.priority_list_only = !strict;
    input.checked = strict;
    let calls = 0, complete;
    global.fetch = async (url, options) => {
        calls++;
        assert.equal(url, '/api/settings');
        assert.equal(options.method, 'POST');
        assert.deepEqual(JSON.parse(options.body), {priority_list_only: strict});
        return new Promise(resolve => { complete = resolve; });
    };
    const pending = onPriorityModeChange();
    assert.equal(input.disabled, true);
    assert.equal(state.settings.priority_list_only, !strict, 'pending save must not change confirmed mode');
    assert.deepEqual(renderedModes, [], 'pending save must not apply the requested channel filter');
    await onPriorityModeChange();
    assert.equal(calls, 1, 'duplicate saves must be blocked while persistence is pending');
    complete({ok: true, json: async () => ({success: true, settings: {...state.settings, priority_list_only: strict}})});
    await pending;
    assert.equal(calls, 1);
    assert.equal(state.settings.priority_list_only, strict);
    assert.equal(input.checked, strict);
    assert.equal(input.disabled, false);
    assert.deepEqual(renderedModes, [strict]);
    assert.deepEqual(toasts, []);
    assert.deepEqual(state.settings.games_to_watch, ['Game B', 'Rust']);
    assert.equal(state.settings.games_to_watch, games);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


@pytest.mark.parametrize("saved", [False, True, None])
@pytest.mark.parametrize("failure", ["http", "application", "network", "mismatch", "invalid_json"])
def test_failed_priority_save_restores_confirmed_mode_and_shows_translated_error(saved, failure):
    run_javascript(
        ["onPriorityModeChange"],
        PRIORITY_SETUP + "\nconst saved = " + json.dumps(saved) + ";\n"
        + "const failure = " + json.dumps(failure) + ";\n" + r"""
(async () => {
    if (saved !== null) state.settings.priority_list_only = saved;
    const confirmed = saved !== false;
    input.checked = !confirmed;
    let calls = 0;
    global.fetch = async (url, options) => {
        calls++;
        assert.equal(input.disabled, true);
        assert.equal(state.settings.priority_list_only !== false, confirmed);
        assert.deepEqual(JSON.parse(options.body), {priority_list_only: !confirmed});
        if (failure === 'network') throw new Error('offline');
        return {ok: failure !== 'http', json: async () => {
            if (failure === 'invalid_json') throw new Error('invalid response');
            return {success: failure !== 'application', settings: {
                ...state.settings,
                priority_list_only: failure === 'mismatch' ? confirmed : !confirmed,
            }};
        }};
    };
    await onPriorityModeChange();
    assert.equal(calls, 1);
    assert.equal(input.checked, confirmed);
    assert.equal(input.disabled, false);
    assert.equal(state.settings.priority_list_only !== false, confirmed);
    assert.deepEqual(renderedModes, [confirmed]);
    assert.deepEqual(toasts, [['<img> Could not save priority', 'error']]);
    assert.equal(state.settings.games_to_watch, games);
    assert.deepEqual(games, ['Game B', 'Rust']);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


def test_unrelated_autosave_cannot_revert_priority_mode_save_in_flight():
    run_javascript(
        ["saveSettings", "parseDropNameBlacklist", "onPriorityModeChange", "updateSettingsUI", "toggleMiningHoursRange"],
        PRIORITY_SETUP + r"""
(async () => {
    state.settings.priority_list_only = true;
    let completeAutosave, serverMode = true;
    global.fetch = async (url, options) => {
        const update = JSON.parse(options.body);
        if (!Object.hasOwn(update, 'priority_list_only')) {
            assert.deepEqual(update.games_to_watch, ['Game B', 'Rust']);
            return new Promise(resolve => { completeAutosave = () => resolve({ok: true,
                json: async () => ({success: true, settings: {games_to_watch: [...games]}})}); });
        }
        assert.deepEqual(update, {priority_list_only: false});
        serverMode = update.priority_list_only;
        return {ok: true, json: async () => ({success: true, settings: {
            games_to_watch: games, priority_list_only: serverMode,
        }})};
    };
    reconcileGameWatchSettings({games_to_watch: games});  // settings have loaded
    const autosave = saveSettings();
    input.checked = false;
    await onPriorityModeChange();
    completeAutosave();
    await autosave;
    assert.equal(serverMode, false);
    assert.equal(state.settings.priority_list_only, false);
    assert.equal(input.checked, false);
    assert.equal(state.settings.games_to_watch, games);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


def test_priority_label_translates_safely_in_every_locale_and_preserves_checkbox():
    translations = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((ROOT / "lang").glob("*.json"))
    ]
    run_javascript(
        ["applyTranslations"],
        DOM + "\nconst translations = " + json.dumps(translations) + ";\n" + r"""
const checkbox = new Element('input');
checkbox.checked = true;
checkbox.addEventListener('change', () => {});
const listener = checkbox.events.change;
const label = new Element('label');
label.appendChild(checkbox);
const settingsTab = {
    querySelector: selector => selector === 'label:has(#priority-list-only)' ? label : null,
};
const document = {
    getElementById: id => id === 'settings-tab' ? settingsTab : null,
    querySelector: () => null,
    createTextNode: text => ({textContent: String(text)}),
};
const state = {};
function translateHistory() {}
function renderGamesToWatch() {}
for (const translation of [...translations, {gui: {settings: {priority_list_only: '<img src=x onerror=alert(1)>'}}}]) {
    const text = translation.gui.settings.priority_list_only;
    assert.equal(typeof text, 'string', translation.language_name);
    applyTranslations(translation);
    assert.equal(label.textContent, ' ' + text);
    assert.equal(label.children.length, 2, 'language switching must not duplicate the label');
    assert.equal(label.children[0], checkbox);
    assert.equal(checkbox.checked, true);
    assert.equal(checkbox.events.change, listener);
}
""",
    )


def test_priority_checkbox_defaults_checked_before_settings_load():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert 'type="checkbox" id="priority-list-only" checked' in html


def test_late_partial_save_reply_preserves_newer_watch_list():
    run_javascript(
        ['onPriorityModeChange', 'saveSettings', 'parseDropNameBlacklist', 'updateSettingsUI', 'toggleMiningHoursRange'],
        PRIORITY_SETUP + r"""
(async()=>{
 updateSettingsUI({games_to_watch:['A','B'],priority_list_only:true},true);
 let finish;let saved;
 global.fetch=async(url,options)=>{
  const body=JSON.parse(options.body);
  if(Object.hasOwn(body,'priority_list_only'))return new Promise(resolve=>{finish=resolve;});
  saved=body.games_to_watch;
  return {ok:true,json:async()=>({success:true,settings:{games_to_watch:saved}})};
 };
 input.checked=false;const pending=onPriorityModeChange();
 // A confirmed Inventory write/socket update arrives before the old partial response.
 updateSettingsUI({games_to_watch:['A','B','C'],priority_list_only:true},true);
 finish({ok:true,json:async()=>({success:true,settings:{games_to_watch:['A','B'],priority_list_only:false}})});
 await pending;assert.deepEqual(state.settings.games_to_watch,['A','B','C']);
 await saveSettings();assert.deepEqual(saved,['A','B','C']);
})().catch(error=>{console.error(error);process.exitCode=1;});
""",
    )


EXCLUSIONS_SETUP = PRIORITY_SETUP + r"""
const box = document.getElementById('excluded-games');
const snapshot = (names, revision) => ({games_to_watch: [...games], excluded_games: names, excluded_games_revision: revision});
const response = (names, revision) => ({ok:true, json:async()=>({success:true, settings:snapshot(names, revision)})});
const writes = [];
updateSettingsUI(snapshot(['Alpha'], 1), true);
state.translations.gui.auth = {request_failed: '<b>failed</b>'};
"""


@pytest.mark.parametrize("failure", ["http", "network", "rejected", "missing"])
def test_excluded_games_save_alone_roll_back_and_recover_without_socket(failure):
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveListSetting", "parseDropNameBlacklist"],
        EXCLUSIONS_SETUP + "\nconst failure = " + json.dumps(failure) + ";\n" + r"""
global.fetch = async (url, options) => {
    assert.equal(url, '/api/settings');
    writes.push(JSON.parse(options.body));
    if (writes.length > 1) return response(['Alpha', 'Beta: Part 2'], 2);
    if (failure === 'network') throw new Error('offline');
    if (failure === 'http') return {ok:false};
    return {ok:true, json:async()=>({success:failure === 'missing', settings:{}})};
};
(async () => {
    box.value = 'Bad';
    await saveListSetting('excluded_games');
    assert.deepEqual(toasts, [['<b>failed</b>', 'error']]);
    assert.equal(box.value, 'Alpha');
    assert.deepEqual(state.settings.excluded_games, ['Alpha']);
    box.value = ' Alpha \r\n\nBeta: Part 2\nALPHA';
    await saveListSetting('excluded_games');
    assert.deepEqual(writes, [{excluded_games:['Bad']}, {excluded_games:['Alpha', 'Beta: Part 2', 'ALPHA']}]);
    assert.equal(box.value, 'Alpha\nBeta: Part 2');
    assert.deepEqual(state.settings.excluded_games, ['Alpha', 'Beta: Part 2']);
    assert.equal(toasts.length, 1);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


def test_unedited_focused_exclusions_follow_reconnect_and_ignore_old_snapshots():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveListSetting", "parseDropNameBlacklist"],
        EXCLUSIONS_SETUP + r"""
(async () => {
    document.activeElement = box;
    updateSettingsUI(snapshot(['Reconnected'], 2), true);
    assert.equal(box.value, 'Reconnected');
    box.value += '\nMore';
    global.fetch = async (url, options) => {
        writes.push(JSON.parse(options.body));
        updateSettingsUI(snapshot(['Another tab'], 4), true);
        return response(['Reconnected', 'More'], 3); // earlier write arrives after newer socket
    };
    await saveListSetting('excluded_games');
    assert.deepEqual(writes, [{excluded_games:['Reconnected', 'More']}]);
    updateSettingsUI(snapshot(['Reconnected'], 2), true);
    updateSettingsUI(snapshot(['Alpha'], 1));
    assert.deepEqual(state.settings.excluded_games, ['Another tab']);
    assert.equal(box.value, 'Another tab');
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


def test_queued_exclusion_saves_and_newer_drafts_survive_success_and_failure():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveListSetting", "parseDropNameBlacklist"],
        EXCLUSIONS_SETUP + r"""
(async () => {
    let finish;
    global.fetch = async (url, options) => {
        writes.push(JSON.parse(options.body));
        return new Promise(resolve => { finish = resolve; });
    };
    box.value = 'First';
    const first = saveListSetting('excluded_games');
    box.value = 'Second';
    const second = saveListSetting('excluded_games');
    await new Promise(setImmediate);
    assert.deepEqual(writes, [{excluded_games:['First']}]);
    finish(response(['First'], 2));
    await first;
    await new Promise(setImmediate);
    assert.equal(box.value, 'Second');
    assert.deepEqual(writes[1], {excluded_games:['Second']});
    box.value = 'Still typing';
    updateSettingsUI(snapshot(['Remote'], 3), true);
    finish({ok:false});
    await second;
    assert.equal(box.value, 'Still typing');
    assert.deepEqual(state.settings.excluded_games, ['Remote']);
    global.fetch = async () => ({ok:false});
    await saveListSetting('excluded_games');
    assert.equal(box.value, 'Remote', 'a rejected edit restores the newest confirmed list');
    global.fetch = async () => response([], 4);
    box.value = '';
    await saveListSetting('excluded_games');
    assert.deepEqual(state.settings.excluded_games, []);
    assert.equal(box.value, '');
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


def test_settings_update_shows_excluded_games_and_autosave_never_sends_them():
    run_javascript(
        ["updateSettingsUI", "toggleMiningHoursRange", "saveSettings", "parseDropNameBlacklist"],
        PRIORITY_SETUP + r"""
(async () => {
    const box = document.getElementById('excluded-games');
    updateSettingsUI({games_to_watch: [], excluded_games: ['Alpha', 'Beta']}, true);
    assert.equal(box.value, 'Alpha\nBeta');
    updateSettingsUI({games_to_watch: [], excluded_games: ['Alpha']});
    assert.equal(box.value, 'Alpha\nBeta', 'a late reply to another save must not restore an old list');
    assert.deepEqual(state.settings.excluded_games, ['Alpha', 'Beta']);
    let body;
    global.fetch = async (url, options) => {
        body = JSON.parse(options.body);
        return {ok: true, json: async () => ({success: true, settings: {games_to_watch: []}})};
    };
    await saveSettings();
    assert.equal(Object.hasOwn(body, 'excluded_games'), false);
})().catch(error => { console.error(error); process.exitCode = 1; });
""",
    )


def test_unrelated_settings_event_keeps_unsaved_text():
    run_javascript(["updateSettingsUI", "toggleMiningHoursRange"], PRIORITY_SETUP + r"""
const box = document.getElementById('excluded-games');
updateSettingsUI({games_to_watch: [], excluded_games: ['Alpha']}, true);
box.value = 'Alpha\nBeta: Part'; document.activeElement = box; // user is typing
updateSettingsUI({games_to_watch: [], excluded_games: ['Alpha'], dark_mode: true}, true); // another tab
assert.equal(box.value, 'Alpha\nBeta: Part');
""")


def test_saving_before_settings_load_does_not_clear_the_mining_list():
    run_javascript(["parseDropNameBlacklist", "saveListSetting"], r"""
const assert = require('node:assert/strict');
const document = {getElementById: () => ({value: 'Alpha'})};
const state = {settings: {}, translations: {}};
function reportSettingsError() {}
let body;
global.fetch = async (url, options) => { body = JSON.parse(options.body);
    return {ok: true, json: async () => ({success: true, settings: {games_to_watch: body.games_to_watch}})}; };
saveListSetting('excluded_games').then(() => { assert.equal(body, undefined); })
    .catch(error => { console.error(error); process.exitCode = 1; });
""")


def test_a_click_before_settings_load_does_not_lose_saved_excluded_games():
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    locked = " disabled" in html.split('id="excluded-games"')[1].split(">")[0]
    run_javascript(["updateSettingsUI", "toggleMiningHoursRange"], PRIORITY_SETUP + f"""
const box = document.getElementById('excluded-games');
box.value = ''; box.disabled = {json.dumps(locked)};
if (!box.disabled) document.activeElement = box; // a locked box cannot take the focus
updateSettingsUI({{games_to_watch: [], excluded_games: ['Alpha', 'Beta']}}, true);
assert.equal(box.disabled, false);
assert.equal(box.value, 'Alpha\\nBeta', 'the next edit would save the box without the stored games');
""")
