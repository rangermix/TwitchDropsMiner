"""The optional dashboard thumbnail must not load until explicitly enabled."""

import json
import subprocess

import pytest

from tests.javascript_helpers import APP_JS, NODE, extract_javascript_function


HARNESS = r"""
const assert = require('node:assert/strict');
const elements = new Map();
function element(id) {
    const classes = new Set();
    return {dataset: {}, style: {}, hidden: false, textContent: '', disabled: false,
        attributes: {}, classList: {
            add(name) { classes.add(name); }, remove(name) { classes.delete(name); },
            contains(name) { return classes.has(name); }
        }, setAttribute(name, value) { this.attributes[name] = value; },
        removeAttribute(name) { delete this.attributes[name]; }};
}
const document = {getElementById(id) {
    if (!elements.has(id)) elements.set(id, element(id));
    return elements.get(id);
}};
let now = 120000;
Date.now = () => now;
const watching = {id: 7, name: '配信者', login: 'some_streamer', online: true,
    url: 'https://www.twitch.tv/some_streamer', watching: true, viewers: 123};
"""


@pytest.mark.skipif(NODE is None, reason="Node required for DOM behavior tests")
def test_reconnect_replaces_channel_rows_and_hides_now_watching():
    source = APP_JS.read_text(encoding="utf-8")
    handlers = []
    for name in ("initial_state", "channels_batch_update"):
        start = source.index(f"socket.on('{name}'")
        handlers.append(source[start:source.index("\n});", start) + 4])
    functions = "\n".join(
        extract_javascript_function(source, name)
        for name in ("twitchChannelUrl", "updateNowWatching", "replaceChannels")
    )
    script = HARNESS + functions + r"""
const state = {channels: {7: watching}, translations: {}, previewEnabled: true};
const handlers = {};
const socket = {on(name, callback) { handlers[name] = callback; }};
function updatePauseUI() {}
function clearDropProgress() {}
let renders = 0;
function renderChannels() { renders++; updateNowWatching(); }
""" + "\n".join(handlers) + r"""
updateNowWatching();
assert.equal(document.getElementById('now-watching').classList.contains('hidden'), false);
handlers.initial_state({});
assert.equal(renders, 0);
assert.equal(state.channels[7], watching);
handlers.initial_state({channels: []});
assert.deepEqual(state.channels, {});
assert.equal(renders, 1);
assert.equal(document.getElementById('now-watching').classList.contains('hidden'), true);
assert.equal(document.getElementById('now-watching-img').style.backgroundImage, '');
assert.equal(document.getElementById('now-watching-channel').attributes.href, undefined);
assert.equal(document.getElementById('now-watching-viewers').textContent, '');
const next = {...watching, id: 8};
handlers.channels_batch_update({channels: [next]});
assert.deepEqual(state.channels, {8: next});
assert.equal(renders, 2);
assert.equal(document.getElementById('now-watching').classList.contains('hidden'), false);
handlers.initial_state({channels: [{...watching, watching: false}]});
assert.deepEqual(Object.keys(state.channels), ['7']);
assert.equal(renders, 3);
assert.equal(document.getElementById('now-watching').classList.contains('hidden'), true);
"""
    result = subprocess.run([NODE, "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr


def run_preview_script(assertions: str, *, with_toggle: bool = False):
    source = APP_JS.read_text()
    functions = "\n".join(
        extract_javascript_function(source, name)
        for name in ("twitchChannelUrl", "updateNowWatching")
    )
    if with_toggle:
        functions += extract_javascript_function(source, "toggleNowWatchingPreview")
    script = HARNESS + source.split("// ==================== UI Utilities")[0] + functions
    script += r"""
state.channels = {7: watching};
state.translations = {gui: {channels: {now_watching: 'Watching', online: 'Online',
    show_preview: 'Show', hide_preview: 'Hide', preview_off: 'Off',
    preview_help: 'Extra bandwidth', viewers: 'viewers'}}};
""" + assertions
    result = subprocess.run([NODE, "-"], input=script, capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(NODE is None, reason="Node required for DOM behavior tests")
def test_preview_is_off_by_default_through_repeated_channel_updates():
    run_preview_script(r"""
for (let i = 0; i < 3; i++) {
    updateNowWatching();
    const img = document.getElementById('now-watching-img');
    assert.ok(!img.style.backgroundImage, 'default must not load a Twitch thumbnail');
    assert.ok(!img.dataset.src);
    assert.equal(document.getElementById('now-watching-preview').hidden, true);
    now += 60000;
}
assert.equal(state.previewEnabled, false);
assert.equal(document.getElementById('now-watching-channel').textContent, '配信者');
assert.equal(document.getElementById('now-watching-viewers').textContent, ' | 123 viewers');
assert.equal(document.getElementById('now-watching-toggle').attributes['aria-pressed'], 'false');
assert.equal(document.getElementById('now-watching-off').hidden, false);
""")


@pytest.mark.skipif(NODE is None, reason="Node required for DOM behavior tests")
def test_now_watching_links_only_the_matching_twitch_channel():
    html = (APP_JS.parents[2] / "web/index.html").read_text()
    assert '<a id="now-watching-channel" target="_blank" rel="noopener noreferrer">' in html
    run_preview_script(r"""
updateNowWatching();
const name = document.getElementById('now-watching-channel');
assert.equal(name.attributes.href, watching.url);
for (const url of [undefined, 'javascript:alert(1)', 'http://www.twitch.tv/some_streamer',
    'https://www.twitch.tv.example.org/some_streamer', 'https://www.twitch.tv@evil.test/some_streamer',
    'https://www.twitch.tv/other', watching.url + '/videos', watching.url + '?next=example.org']) {
    state.channels[7] = {...watching, url};
    updateNowWatching();
    assert.equal(name.attributes.href, undefined);
    assert.equal(name.textContent, watching.name);
}
state.channels[7] = {...watching, login: ''};
updateNowWatching();
assert.equal(name.attributes.href, undefined);
state.channels[7] = {...watching, name: '<b>New</b>', login: 'new', url: 'https://www.twitch.tv/new',
    viewers: null};
updateNowWatching();
assert.equal(name.attributes.href, 'https://www.twitch.tv/new');
assert.equal(name.textContent, '<b>New</b>');
assert.equal(document.getElementById('now-watching-viewers').textContent, '');
assert.equal(state.previewEnabled, false);
""")


@pytest.mark.skipif(NODE is None, reason="Node required for DOM behavior tests")
def test_preview_opt_in_uses_login_and_clears_source_when_disabled_or_no_channel():
    run_preview_script(r"""
updateNowWatching();
toggleNowWatchingPreview();
const img = document.getElementById('now-watching-img');
const button = document.getElementById('now-watching-toggle');
assert.match(img.style.backgroundImage, /live_user_some_streamer-440x248.jpg/);
assert.equal(document.getElementById('now-watching-preview').hidden, false);
assert.equal(button.textContent, 'Hide');
assert.equal(button.attributes['aria-pressed'], 'true');
assert.equal(document.getElementById('now-watching-off').hidden, true);
const firstSource = img.dataset.src;
now += 1000;
updateNowWatching();
assert.equal(img.dataset.src, firstSource);
now += 60000;
updateNowWatching();
assert.notEqual(img.dataset.src, firstSource);
state.channels[7] = {...watching, login: 'other_streamer'};
updateNowWatching();
assert.match(img.dataset.src, /live_user_other_streamer-/);
toggleNowWatchingPreview();
assert.equal(img.style.backgroundImage, '');
assert.ok(!img.dataset.src);
assert.equal(button.textContent, 'Show');
now += 60000;
updateNowWatching();
assert.equal(img.style.backgroundImage, '');
toggleNowWatchingPreview();
assert.match(img.dataset.src, /live_user_other_streamer-/);
state.channels = {};
updateNowWatching();
assert.equal(img.style.backgroundImage, '');
assert.ok(!img.dataset.src);
assert.equal(state.previewEnabled, false);
assert.equal(button.disabled, true);
assert.ok(document.getElementById('now-watching').classList.contains('hidden'));
state.channels = {7: watching};
updateNowWatching();
assert.equal(img.style.backgroundImage, '');
""", with_toggle=True)


@pytest.mark.skipif(NODE is None, reason="Node required for DOM behavior tests")
def test_preview_clears_source_and_disables_toggle_without_canonical_login():
    run_preview_script(r"""
toggleNowWatchingPreview();
const img = document.getElementById('now-watching-img');
assert.ok(img.dataset.src);
state.channels = {7: {...watching, login: ''}};
updateNowWatching();
assert.equal(img.style.backgroundImage, '');
assert.ok(!img.dataset.src);
assert.equal(document.getElementById('now-watching-preview').hidden, true);
assert.equal(document.getElementById('now-watching-toggle').disabled, true);
assert.equal(document.getElementById('now-watching-toggle').attributes['aria-pressed'], 'false');
""", with_toggle=True)


@pytest.mark.skipif(NODE is None, reason="Node required for DOM behavior tests")
def test_preview_updates_translations_without_enabling_it():
    run_preview_script(r"""
updateNowWatching();
state.translations.gui.channels.show_preview = '<b>Afficher</b>';
state.translations.gui.channels.now_watching = 'Chaîne regardée';
updateNowWatching();
assert.equal(document.getElementById('now-watching-toggle').textContent, '<b>Afficher</b>');
assert.equal(document.getElementById('now-watching-title').textContent, 'Chaîne regardée');
assert.ok(!document.getElementById('now-watching-img').style.backgroundImage);
""")


def test_thumbnail_toggle_is_translated_and_accessible():
    root = APP_JS.parents[2]
    html = (root / 'web/index.html').read_text()
    assert 'id="now-watching-toggle"' in html
    assert 'aria-controls="now-watching-preview"' in html
    assert 'aria-pressed="false"' in html
    for locale in (root / 'lang').glob('*.json'):
        channels = json.loads(locale.read_text())['gui']['channels']
        for key in ('show_preview', 'hide_preview', 'preview_off', 'preview_help'):
            assert channels[key].strip(), (locale.name, key)
