"""An edit draws the lists once; the reply to it draws them again only when it changes the Mining list."""

import json
import subprocess

import pytest

from tests.javascript_helpers import APP_JS, NODE, extract_javascript_function


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
@pytest.mark.parametrize(
    "ok, expected",
    [(True, [["A", "B"]]), (False, [["A", "B"], ["A"]])],
    ids=["saved", "refused"],
)
def test_adding_a_game_draws_the_lists_once_unless_it_is_undone(ok, expected):
    app = APP_JS.read_text(encoding="utf-8")
    functions = "\n".join(
        extract_javascript_function(app, name)
        for name in ("applyGameWatchEdit", "queueSettingsWrite", "toggleGameWatch")
    )
    script = f"""
const state = {{settings: {{games_to_watch: ['A']}}}};
const gameWatchWrites = {{confirmed: ['A'], draft: ['A'], pending: [], revision: 0, tail: Promise.resolve()}};
const drawn = {{games: [], channels: [], inventory: []}};
const draw = name => () => drawn[name].push([...state.settings.games_to_watch]);
const renderGamesToWatch = draw('games'), renderChannels = draw('channels'), renderInventory = draw('inventory');
const fetch = async (_url, options) => ({{ok: {json.dumps(ok)},
    json: async () => ({{success: true, settings: JSON.parse(options.body)}})}});
let saved;
function saveSettings() {{ saved = queueSettingsWrite({{games_to_watch: state.settings.games_to_watch}}); }}
{functions}
toggleGameWatch('B', true);
saved.catch(() => {{}}).then(() => process.stdout.write(JSON.stringify(drawn)));
"""
    done = subprocess.run([NODE, "-"], check=True, capture_output=True, input=script, text=True)
    assert json.loads(done.stdout) == {
        "games": expected, "channels": expected, "inventory": expected,
    }
