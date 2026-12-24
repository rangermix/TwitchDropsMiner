"""History > Channel points: the SVG balance chart, the channel select, the gains and bets tables."""

import json
import re
from pathlib import Path

import pytest

from tests.javascript_helpers import NODE
from tests.test_points_frontend import socket_blocks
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
             "onPointsHistoryChannelChange", "onPointsHistoryRangeChange", "rangeSamples", "onPointsChartResize",
             "formatSignedPoints", "buildBetRow", "updatePointsBet", "onPointsHistoryBetMore", "updatePointsState"]

DOM = REWARD_DOM + CONSTANTS + r"""
document.createElementNS = (ns, tag) => { const node = new Node(tag); node.ns = ns; return node; };
for (const [id, tag] of [['points-history-channel', 'select'], ['points-history-select', 'label'],
        ['points-history-range', 'select'], ['points-history-range-select', 'label'],
        ['points-history-empty', 'p'], ['points-history-body', 'div'], ['points-history-chart', 'div'],
        ['points-history-gains', 'tbody'], ['points-history-bets', 'tbody'], ['points-history-since', 'p'],
        ['points-history-bet-list', 'div'], ['points-history-bet-none', 'p'], ['points-history-bet-more', 'button']])
    root.appendChild(Object.assign(new Node(tag), {id}));
Object.assign(state.translations.gui, {points: {reasons: {watch: 'Watching', claim: 'Bonus claim',
    watch_streak: 'Watch streak', raid: 'Raid', prediction: 'Prediction', other: 'Other'},
    history_chart: 'Balance of {channel} from {from} to {to}, between {min} and {max} points',
    history_range_day: '24 h', history_range_week: '7 d', history_range_month: '30 d', history_total: 'Total',
    history_since: 'Since {date}', history_all_channels: 'All channels'}});
state.points = {channels: [{login: 'alpha'}, {login: 'beta'}, {login: 'gamma'}]};
function renderPoints() {}
const el = id => document.getElementById(id);
const all = node => walk(node);
const localeCalls = [];
Date.prototype.toLocaleString = function (...args) { localeCalls.push(args); return 'T' + this.getTime(); };
const NOW = Math.floor(Date.now() / 1000);
Date.now = () => NOW * 1000;  // a second that ticks over would add a point to the chart
const sample = (a, b) => ({
    '1': {login: 'alpha', samples: [[NOW - 2000, 100], [NOW - 1000, 400], [NOW, 250]],
          gains: {watch: 30, bonus: 50, raid: 0, streak: 0, bet: 120, other: 1}, bets: {won: 1, lost: 2, refunded: 3, points_won: 120}},
    '2': {login: 'beta', samples: [[NOW, 7]], gains: {}, bets: {}},
    '3': {login: 'nodata', samples: [], gains: {}, bets: {}},
});
const bet = (id, login, channel_id, placed_at, extra = {}) => ({event_id: id, channel_id, login, channel: login.toUpperCase(),
    title: 'Q ' + id, outcome: 'Yes', stake: 100, odds: 2.5, status: 'placed', placed_at,
    result: null, points_won: null, net: null, ended_at: null, ...extra});
const betRows = () => el('points-history-bet-list').children.filter(n => n.tag === 'details');
const summary = d => d.children.find(c => c.tag === 'summary').textContent;
const field = (d, name) => walk(d).find(n => n.attrs['data-field'] === name).textContent;
const choose = value => { el('points-history-channel').value = value; onPointsHistoryChannelChange({target: el('points-history-channel')}); };
const gainRows = () => el('points-history-gains').children.map(r => r.children.map(c => c.textContent));
const betCells = () => el('points-history-bets').children[0].children.map(c => c.textContent);
"""


def run(body: str) -> None:
    run_javascript(FUNCTIONS, DOM + "(async () => {\n" + body + "\n})().catch(e => { console.error(e); process.exit(1); });")


def test_markup_strings_and_no_inner_html():
    for element in ("points-history-channel", "points-history-chart", "points-history-gains", "points-history-bets"):
        assert f'id="{element}"' in HTML
    for element in ("points-history-since", "points-history-bet-list", "points-history-bet-none", "points-history-bet-more"):
        assert f'id="{element}"' in HTML
    for key in ("history_header", "history_empty", "history_chart", "history_total", "history_bet_net", "history_bet_list",
                "history_bet_more", "bet_result_won", "bet_field_net"):
        assert key in ENGLISH
    assert "history_bet_points_won" not in ENGLISH and "history_bet_points_won" not in HTML + APP_JS
    assert 'data-points-text="history_bet_net"' in HTML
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
assert.deepEqual(gainRows(), [['Watching', '30'], ['Bonus claim', '50'], ['Raid', '0'], ['Watch streak', '0'],
    ['Prediction', '120'], ['Other', '1'], ['Total', '201']]);
// the counters and the net of the bets (gains.bet), not the gross payout
assert.deepEqual(betCells(), ['1', '2', '3', '+120']);
""")


def test_the_select_lists_channels_with_data_and_switches_the_chart():
    run(r"""
updatePointsHistory({channels: sample()});
const select = el('points-history-channel');
assert.deepEqual(select.children.map(o => o.textContent), ['alpha', 'beta', 'All channels']);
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


def run_with_sockets(body: str) -> None:
    handlers = "const socketHandlers = {}; const socket = {on: (name, callback) => { socketHandlers[name] = callback; }};\n"
    run(handlers + socket_blocks("points_bets", "points_bet") + "\n" + body)


def test_total_row_sums_every_category():
    run(r"""
updatePointsHistory({channels: {'1': {login: 'alpha', samples: [[NOW, 1]],
    gains: {watch: 10, bonus: 5, raid: 0, streak: 0, bet: -3, other: 0}, bets: {}}}});
assert.deepEqual(gainRows().at(-1), ['Total', '12']);
assert.deepEqual(gainRows().find(r => r[0] === 'Prediction'), ['Prediction', (-3).toLocaleString()]);
assert.ok(el('points-history-gains').children.at(-1).classes.has('points-history-total'));
""")


def test_bets_line_uses_the_stored_counters_and_the_net():
    run(r"""
updatePointsHistory({channels: {'1': {login: 'alpha', samples: [[NOW, 1]], gains: {bet: 420},
    bets: {won: 3, lost: 2, refunded: 1, points_won: 900}}}});
assert.deepEqual(betCells(), ['3', '2', '1', '+420']);
assert.equal(el('points-history-bet-none').hidden, false);
assert.equal(betRows().length, 0);
""")


def test_the_period_label_is_the_channels_since_date():
    run(r"""
const channels = {
    '1': {login: 'alpha', since: NOW - 5 * 86400, samples: [[NOW - 1000, 1]], gains: {}, bets: {}},
    '2': {login: 'beta', since: NOW - 9 * 86400, samples: [[NOW, 2]], gains: {}, bets: {}},
};
updatePointsHistory({channels});
assert.equal(el('points-history-since').textContent, `Since T${(NOW - 5 * 86400) * 1000}`);
choose('all');
assert.equal(el('points-history-since').textContent, `Since T${(NOW - 9 * 86400) * 1000}`, 'the earliest since');
// an entry from before since existed: its counters are older than its samples
delete channels['2'].since;
updatePointsHistory({channels});
assert.equal(el('points-history-since').textContent, 'Since the points history began');
choose('2');
assert.equal(el('points-history-since').textContent, 'Since the points history began');
""")


def test_the_bet_list_shows_listed_channels_only():
    run(r"""
pointsBets = [bet('e1', 'alpha', 1, NOW - 50), bet('e2', 'zeta', 8, NOW - 40), bet('e3', 'gamma', 9, NOW - 30)];
updatePointsHistory({channels: {'1': sample()['1']}});
assert.deepEqual(betRows().map(d => d.attrs['data-event']), ['e1']);
// a listed channel with bets but no history samples can be selected; an unlisted one is not offered
const select = el('points-history-channel');
assert.deepEqual(select.children.map(o => [o.value, o.textContent]), [['1', 'alpha'], ['9', 'gamma'], ['all', 'All channels']]);
choose('9');
assert.deepEqual(betRows().map(d => d.attrs['data-event']), ['e3']);
assert.equal(el('points-history-chart').hidden, true);
assert.deepEqual(gainRows().at(-1), ['Total', '0']);
// only bets: the tab is not empty
updatePointsHistory({channels: {}});
assert.equal(el('points-history-body').hidden, false);
assert.equal(el('points-history-empty').hidden, true);
""")


def test_all_channels_sums_every_channel():
    run(r"""
pointsBets = [bet('a1', 'alpha', 1, NOW - 50), bet('b1', 'beta', 2, NOW - 40)];
updatePointsHistory({channels: {
    '1': {login: 'alpha', samples: [[NOW, 1]], gains: {watch: 10, bet: 5}, bets: {won: 1, lost: 2, refunded: 0}},
    '2': {login: 'beta', samples: [[NOW, 2]], gains: {watch: 7, bet: -20}, bets: {won: 0, lost: 1, refunded: 4}},
}});
assert.equal(el('points-history-chart').hidden, false);
choose('all');
assert.deepEqual(gainRows().find(r => r[0] === 'Watching'), ['Watching', '17']);
assert.deepEqual(gainRows().at(-1), ['Total', '2']);
assert.deepEqual(betCells(), ['1', '3', '4', (-15).toLocaleString()]);
assert.equal(el('points-history-chart').hidden, true);
assert.equal(el('points-history-range-select').hidden, true);
assert.deepEqual(betRows().map(d => d.attrs['data-event']), ['b1', 'a1']);
// the channel is named in the row when several channels are shown
assert.ok(summary(betRows()[0]).includes('BETA'));
""")


def test_bet_list_shows_the_selected_channels_bets_newest_first_as_details_rows():
    run(r"""
pointsBets = [bet('old', 'alpha', 1, NOW - 900), bet('other', 'beta', 2, NOW - 10), bet('new', 'alpha', 1, NOW - 100)];
updatePointsHistory({channels: sample()});
assert.deepEqual(betRows().map(d => d.attrs['data-event']), ['new', 'old']);
assert.ok(betRows().every(d => d.children[0].tag === 'summary' && d.open !== true));
const row = betRows()[0];
assert.ok(summary(row).includes(`T${(NOW - 100) * 1000}`) && summary(row).includes('Q new'));
assert.ok(!summary(row).includes('ALPHA'));
assert.equal(field(row, 'outcome'), 'Yes');
assert.equal(field(row, 'stake'), '100');
assert.equal(field(row, 'odds'), (2.5).toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2}));
assert.equal(field(row, 'placed'), `T${(NOW - 100) * 1000}`);
""")


def test_an_open_bet_row_stays_open_after_a_history_update():
    run(r"""
pointsBets = [bet('e1', 'alpha', 1, NOW - 100), bet('e2', 'alpha', 1, NOW - 200)];
updatePointsHistory({channels: sample()});
const first = betRows()[0];
first.open = true;
first.events.toggle();
updatePointsHistory({channels: sample()});
assert.notEqual(betRows()[0], first, 'the list was drawn again');
assert.deepEqual(betRows().map(d => d.open === true), [true, false]);
// a channel switch and back keeps it too; closing it forgets it
choose('2');
choose('1');
assert.equal(betRows()[0].open, true);
betRows()[0].open = false;
betRows()[0].events.toggle();
updatePointsHistory({channels: sample()});
assert.equal(betRows()[0].open === true, false);
""")


def test_bet_title_is_text():
    run(r"""
pointsBets = [bet('e1', 'alpha', 1, NOW - 100, {title: '<b>x</b>', outcome: '<i>y</i>'})];
updatePointsHistory({channels: sample()});
const row = betRows()[0];
assert.ok(summary(row).includes('<b>x</b>'));
assert.equal(field(row, 'outcome'), '<i>y</i>');
assert.ok(!walk(row).some(n => n.tag === 'b' || n.tag === 'i'));
""")


def test_results_pending_no_result_and_unconfirmed():
    run(r"""
pointsBets = [
    bet('won', 'alpha', 1, NOW - 50, {result: 'WIN', points_won: 280, net: 180, ended_at: NOW - 10}),
    bet('lost', 'alpha', 1, NOW - 60, {result: 'LOSE', points_won: 0, net: -100, ended_at: NOW - 20}),
    bet('refunded', 'alpha', 1, NOW - 70, {result: 'REFUND', points_won: 100, net: 0, ended_at: NOW - 30}),
    bet('pending', 'alpha', 1, NOW - 100),
    bet('sending', 'alpha', 1, NOW - 200, {status: 'sending'}),
    bet('stale', 'alpha', 1, NOW - 90000, {odds: null}),
];
updatePointsHistory({channels: sample()});
const row = id => betRows().find(d => d.attrs['data-event'] === id);
assert.ok(summary(row('won')).includes('Won') && summary(row('won')).includes('+180'));
assert.equal(field(row('won'), 'paid'), '280');
assert.equal(field(row('won'), 'net'), '+180');
assert.equal(field(row('won'), 'ended'), `T${(NOW - 10) * 1000}`);
assert.ok(summary(row('lost')).includes('Lost') && summary(row('lost')).includes((-100).toLocaleString()));
assert.ok(summary(row('refunded')).includes('Refunded'));
assert.equal(field(row('refunded'), 'net'), '0');
assert.ok(summary(row('pending')).includes('Pending') && !summary(row('pending')).includes('unconfirmed'));
assert.equal(field(row('pending'), 'net'), '');
assert.equal(field(row('pending'), 'paid'), '');
assert.equal(field(row('pending'), 'ended'), '');
assert.ok(summary(row('sending')).includes('Pending') && summary(row('sending')).includes('(unconfirmed)'));
assert.ok(summary(row('stale')).includes('No result'));
assert.equal(field(row('stale'), 'odds'), '');
""")


def test_one_changed_bet_replaces_its_row_and_a_refused_bet_leaves_the_list():
    run_with_sockets(r"""
updatePointsHistory({channels: sample()});
socketHandlers.points_bets({bets: [bet('e1', 'alpha', 1, NOW - 100), bet('e0', 'alpha', 1, NOW - 300)]});
assert.equal(betRows().length, 2);
socketHandlers.points_bet({bet: bet('e1', 'alpha', 1, NOW - 100, {result: 'WIN', points_won: 150, net: 50, ended_at: NOW})});
assert.equal(betRows().length, 2);
assert.ok(summary(betRows()[0]).includes('Won'));
// a new id is inserted in time order
socketHandlers.points_bet({bet: bet('e2', 'alpha', 1, NOW - 200)});
assert.deepEqual(betRows().map(d => d.attrs['data-event']), ['e1', 'e2', 'e0']);
socketHandlers.points_bet({bet: {...bet('e1', 'alpha', 1, NOW - 100), status: 'refused'}});
assert.deepEqual(betRows().map(d => d.attrs['data-event']), ['e2', 'e0']);
// malformed messages change nothing
socketHandlers.points_bet(null);
socketHandlers.points_bet({bet: {title: 'no id'}});
socketHandlers.points_bets({bets: 'x'});
assert.equal(betRows().length, 2);
// an account change sends the new account's whole list
socketHandlers.points_bets({bets: []});
assert.equal(betRows().length, 0);
assert.equal(el('points-history-bet-none').hidden, false);
""")


def test_the_initial_state_carries_the_bets():
    run(r"""
updatePointsState({channels: [{login: 'alpha'}], history: {channels: {'1': sample()['1']}},
    bets: [bet('e1', 'alpha', 1, NOW - 100)]});
assert.deepEqual(betRows().map(d => d.attrs['data-event']), ['e1']);
// a points update without history or bets keeps the list
updatePointsState({channels: [{login: 'alpha'}]});
assert.equal(betRows().length, 1);
// the channel leaves the list: its bets leave the bet list
updatePointsState({channels: [{login: 'beta'}]});
assert.equal(betRows().length, 0);
""")


def test_the_list_shows_20_rows_then_show_20_more():
    run(r"""
pointsBets = Array.from({length: 45}, (_, k) => bet('e' + k, 'alpha', 1, NOW - k));
updatePointsHistory({channels: sample()});
const more = el('points-history-bet-more');
assert.equal(betRows().length, 20);
assert.equal(more.hidden, false);
onPointsHistoryBetMore();
assert.equal(betRows().length, 40);
onPointsHistoryBetMore();
assert.equal(betRows().length, 45);
assert.equal(more.hidden, true);
// a history update keeps the rows shown; another channel starts at 20 again
updatePointsHistory({channels: sample()});
assert.equal(betRows().length, 45);
choose('all');
assert.equal(betRows().length, 20);
""")
