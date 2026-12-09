"""History > Channel points: the SVG balance chart, the channel select, the gains and bets tables."""

import json
import re
from pathlib import Path

import pytest

from tests.javascript_helpers import NODE
from tests.test_reward_priority_frontend import REWARD_DOM
from tests.test_telegram_frontend import run_javascript


ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
CSS = (ROOT / "web" / "static" / "styles.css").read_text(encoding="utf-8")
APP_JS = (ROOT / "web" / "static" / "app.js").read_text(encoding="utf-8")
ENGLISH = json.loads((ROOT / "lang" / "English.json").read_text(encoding="utf-8"))["gui"]["points"]
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")

CONSTANTS = APP_JS[APP_JS.index("const HISTORY_CATEGORY_LABELS"):APP_JS.index("let pointsHistoryChannel = '';") + len("let pointsHistoryChannel = '';")]
FUNCTIONS = ["makeElement", "updatePointsHistory", "formatHistoryTime", "buildHistoryChart", "renderPointsHistory",
             "onPointsHistoryChannelChange", "onPointsHistoryRangeChange", "rangeSamples", "onPointsChartResize"]

DOM = REWARD_DOM + CONSTANTS + r"""
document.createElementNS = (ns, tag) => { const node = new Node(tag); node.ns = ns; return node; };
for (const [id, tag] of [['points-history-channel', 'select'], ['points-history-select', 'label'],
        ['points-history-range', 'select'], ['points-history-range-select', 'label'],
        ['points-history-empty', 'p'], ['points-history-body', 'div'], ['points-history-chart', 'div'],
        ['points-history-gains', 'tbody'], ['points-history-bets', 'tbody']])
    root.appendChild(Object.assign(new Node(tag), {id}));
Object.assign(state.translations.gui, {points: {reasons: {watch: 'Watching', claim: 'Bonus claim',
    watch_streak: 'Watch streak', raid: 'Raid', prediction: 'Prediction', other: 'Other'},
    history_chart: 'Balance of {channel} from {from} to {to}, between {min} and {max} points',
    history_range_day: '24 h', history_range_week: '7 d', history_range_month: '30 d'}});
const el = id => document.getElementById(id);
const all = node => walk(node);
const localeCalls = [];
Date.prototype.toLocaleString = function (...args) { localeCalls.push(args); return 'T' + this.getTime(); };
const NOW = Math.floor(Date.now() / 1000);
const sample = (a, b) => ({
    '1': {login: 'alpha', samples: [[NOW - 2000, 100], [NOW - 1000, 400], [NOW, 250]],
          gains: {watch: 30, bonus: 50, raid: 0, streak: 0, bet: 120, other: 1}, bets: {won: 1, lost: 2, refunded: 3, points_won: 120}},
    '2': {login: 'beta', samples: [[NOW, 7]], gains: {}, bets: {}},
    '3': {login: 'nodata', samples: [], gains: {}, bets: {}},
});
"""


def run(body: str) -> None:
    run_javascript(FUNCTIONS, DOM + "(async () => {\n" + body + "\n})().catch(e => { console.error(e); process.exit(1); });")


def test_markup_strings_and_no_inner_html():
    for element in ("points-history-channel", "points-history-chart", "points-history-gains", "points-history-bets"):
        assert f'id="{element}"' in HTML
    for key in ("history_header", "history_empty", "history_chart", "history_bet_points_won"):
        assert key in ENGLISH
    assert "points-history-chart" in CSS and "var(--accent-color)" in CSS
    section = APP_JS[APP_JS.index("function buildHistoryChart"):APP_JS.index("function onPointsHistoryChannelChange")]
    assert "innerHTML" not in section and "createElementNS" in section
    assert re.search(r"points_history", APP_JS)


def test_chart_renders_the_samples_with_a_text_range_and_locale_labels():
    run(r"""
updatePointsHistory({channels: sample()});
const svg = el('points-history-chart').children[0];
assert.equal(svg.tag, 'svg');
assert.equal(svg.ns, 'http://www.w3.org/2000/svg');
assert.equal(svg.attrs.role, 'img');
const expected = `Balance of alpha from T${(NOW - 2000) * 1000} to T${NOW * 1000}, between 100 and 400 points`;
assert.equal(svg.attrs['aria-label'], expected);
const title = svg.children.find(c => c.tag === 'title');
assert.equal(title.textContent, expected);
const line = svg.children.find(c => c.tag === 'polyline');
assert.equal(line.attrs.points.split(' ').length, 3);
const texts = svg.children.filter(c => c.tag === 'text').map(c => c.textContent);
assert.deepEqual(texts, ['400', '100', `T${(NOW - 2000) * 1000}`, `T${NOW * 1000}`]);
// axis times go through the viewer's locale formatter
assert.ok(localeCalls.length > 0 && localeCalls.every(args => args[0] === undefined && args[1].hour === '2-digit'));
assert.equal(el('points-history-empty').hidden, true);
assert.equal(el('points-history-body').hidden, false);
""")


def test_gains_and_bets_tables_show_the_labels_and_numbers():
    run(r"""
updatePointsHistory({channels: sample()});
const rows = el('points-history-gains').children.map(r => r.children.map(c => c.textContent));
assert.deepEqual(rows, [['Watching', '30'], ['Bonus claim', '50'], ['Raid', '0'], ['Watch streak', '0'],
    ['Prediction', '120'], ['Other', '1']]);
assert.deepEqual(el('points-history-bets').children[0].children.map(c => c.textContent), ['1', '2', '3', '120']);
""")


def test_the_select_lists_channels_with_data_and_switches_the_chart():
    run(r"""
updatePointsHistory({channels: sample()});
const select = el('points-history-channel');
assert.deepEqual(select.children.map(o => o.textContent), ['alpha', 'beta']);
select.value = '2';
select.events.change = undefined;
onPointsHistoryChannelChange({target: select});
const svg = el('points-history-chart').children[0];
assert.ok(svg.attrs['aria-label'].startsWith('Balance of beta'));
// one sample: a dot and one time label, no crash on a flat range
assert.ok(svg.children.some(c => c.tag === 'circle'));
assert.equal(svg.children.filter(c => c.tag === 'text').length, 3);
assert.deepEqual(el('points-history-bets').children[0].children.map(c => c.textContent), ['0', '0', '0', '0']);
// a channel that disappears falls back to the first one with data
updatePointsHistory({channels: {'1': sample()['1']}});
assert.equal(select.value, '1');
""")


def test_empty_state_and_bad_messages():
    run(r"""
updatePointsHistory({channels: {}});
assert.equal(el('points-history-empty').hidden, false);
assert.equal(el('points-history-body').hidden, true);
assert.equal(el('points-history-select').hidden, true);
updatePointsHistory({channels: {'3': {login: 'x', samples: [], gains: {}, bets: {}}}});
assert.equal(el('points-history-body').hidden, true);
updatePointsHistory({channels: {'1': sample()['1']}});
assert.equal(el('points-history-body').hidden, false);
// a malformed message changes nothing
updatePointsHistory(null);
updatePointsHistory({channels: []});
assert.equal(el('points-history-body').hidden, false);
// malformed sample pairs are ignored: the one valid old sample is drawn as a flat line from the range start to now
updatePointsHistory({channels: {'1': {login: 'a', samples: [[1, 2], 'x', [3, null]], gains: {}, bets: {}}}});
assert.equal(el('points-history-chart').children[0].children.find(c => c.tag === 'polyline').attrs.points.split(' ').length, 2);
""")


def test_a_negative_bet_net_is_shown_with_its_sign():
    run(r"""
const channels = sample();
channels['1'].gains.bet = -250;
updatePointsHistory({channels});
const rows = el('points-history-gains').children.map(r => r.children.map(c => c.textContent));
assert.deepEqual(rows.find(r => r[0] === 'Prediction'), ['Prediction', (-250).toLocaleString()]);
assert.ok(rows.find(r => r[0] === 'Prediction')[1].includes('250') && /^[-−]/.test((-250).toLocaleString()));
""")


def test_the_chart_is_drawn_at_its_element_width_so_the_text_keeps_its_size():
    run(r"""
el('points-history-chart').clientWidth = 900;
updatePointsHistory({channels: sample()});
let svg = el('points-history-chart').children[0];
assert.equal(svg.attrs.viewBox, `0 0 900 ${HISTORY_CHART.height}`);
const times = () => el('points-history-chart').children[0].children.filter(c => c.tag === 'text').slice(2);
assert.deepEqual(times().map(c => [c.attrs.x, c.attrs['text-anchor']]),
    [[String(HISTORY_CHART.left), 'start'], [String(900 - HISTORY_CHART.right), 'end']]);
// a narrow chart starts the first time under the value labels, clear of the last one
el('points-history-chart').clientWidth = 300;
updatePointsHistory({channels: sample()});
assert.equal(el('points-history-chart').children[0].attrs.viewBox, `0 0 300 ${HISTORY_CHART.height}`);
assert.equal(times()[0].attrs.x, '0');
// a hidden chart has no width yet: the default size until it is shown
el('points-history-chart').clientWidth = 0;
updatePointsHistory({channels: sample()});
assert.equal(el('points-history-chart').children[0].attrs.viewBox, `0 0 ${HISTORY_CHART.width} ${HISTORY_CHART.height}`);
assert.equal(pointsHistoryWidth, 0, 'the next real width draws it again');
""")


def test_a_resize_redraws_the_chart_only_at_a_new_real_width():
    run(r"""
const chart = el('points-history-chart');
chart.clientWidth = 900;
updatePointsHistory({channels: sample()});
const first = chart.children[0];
onPointsChartResize();
assert.equal(chart.children[0], first, 'the same width is not drawn again');
chart.clientWidth = 0;
onPointsChartResize();
assert.equal(chart.children[0], first, 'a hidden chart (width 0) keeps its drawing');
chart.clientWidth = 500;
onPointsChartResize();
assert.notEqual(chart.children[0], first);
assert.equal(chart.children[0].attrs.viewBox, `0 0 500 ${HISTORY_CHART.height}`);
""")


def test_the_range_selector_limits_the_chart():
    run(r"""
// one sample per hour (at :30) for 3 days, the newest 30 minutes old
const samples = Array.from({length: 72}, (_, k) => [NOW - k * 3600 - 1800, 1000 - k]).reverse();
updatePointsHistory({channels: {'1': {login: 'alpha', samples, gains: {}, bets: {}}}});
const points = () => el('points-history-chart').children[0].children.find(c => c.tag === 'polyline').attrs.points.split(' ').length;
const range = el('points-history-range');
assert.deepEqual(range.children.map(o => [o.value, o.textContent]), [['day', '24 h'], ['week', '7 d'], ['month', '30 d']]);
assert.equal(range.value, 'day');
// 24 samples in range, the one before moved to the range start, the last balance repeated at now
assert.equal(points(), 26);
range.value = 'week';
onPointsHistoryRangeChange({target: range});
assert.equal(points(), 73);
range.value = 'month';
onPointsHistoryRangeChange({target: range});
assert.equal(points(), 73);
range.value = 'nonsense';
onPointsHistoryRangeChange({target: range});
assert.equal(range.value, 'month', 'an unknown range changes nothing');
""")


def test_a_steady_balance_still_draws_in_the_24_h_range():
    run(r"""
assert.deepEqual(rangeSamples([[NOW - 3 * 86400, 50]], NOW - 86400, NOW), [[NOW - 86400, 50], [NOW, 50]]);
assert.deepEqual(rangeSamples([[NOW - 100, 50], [NOW, 60]], NOW - 86400, NOW), [[NOW - 100, 50], [NOW, 60]]);
assert.deepEqual(rangeSamples([[NOW - 86400, 5], [NOW - 10, 6]], NOW - 86400, NOW), [[NOW - 86400, 5], [NOW - 10, 6], [NOW, 6]]);
assert.deepEqual(rangeSamples([], NOW - 86400, NOW), []);
updatePointsHistory({channels: {'1': {login: 'steady', samples: [[NOW - 3 * 86400, 50]], gains: {}, bets: {}}}});
const svg = el('points-history-chart').children[0];
assert.equal(svg.children.find(c => c.tag === 'polyline').attrs.points.split(' ').length, 2);
const texts = svg.children.filter(c => c.tag === 'text').map(c => c.textContent);
assert.ok(!svg.attrs['aria-label'].includes('Infinity') && texts.every(t => !t.includes('Infinity')));
assert.equal(svg.attrs['aria-label'], `Balance of steady from T${(NOW - 86400) * 1000} to T${NOW * 1000}, between 50 and 50 points`);
""")
