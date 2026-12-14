import json
import subprocess

import pytest

from src.config.settings import default_settings
from tests.javascript_helpers import APP_JS, NODE, extract_javascript_function


def test_group_by_game_defaults_to_off():
    assert default_settings["inventory_group_by_game"] is False


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_campaigns_group_by_game_in_first_seen_order():
    source = APP_JS.read_text(encoding="utf-8")
    campaigns = [
        {"id": "a1", "game_id": "1", "game_name": "Teamfight Tactics"},
        {"id": "b1", "game_id": "2", "game_name": "Rust"},
        {"id": "a2", "game_id": "1", "game_name": "Teamfight Tactics"},
        {"id": "c1", "game_id": "", "game_name": "No ID Game"},
        {"id": "a3", "game_id": "1", "game_name": "Teamfight Tactics"},
        {"id": "c2", "game_id": "", "game_name": "No ID Game"},
    ]
    script = f"""
{extract_javascript_function(source, "groupCampaignsByGame")}
const groups = groupCampaignsByGame({json.dumps(campaigns)});
process.stdout.write(JSON.stringify(groups.map(group => group.map(campaign => campaign.id))));
"""
    completed = subprocess.run(
        [NODE, "-"], check=True, capture_output=True, input=script, text=True
    )

    # The backend's mining order decides which game comes first; campaigns keep their order inside a game.
    assert json.loads(completed.stdout) == [["a1", "a2", "a3"], ["b1"], ["c1", "c2"]]


def test_empty_filter_message_is_translated():
    source = APP_JS.read_text(encoding="utf-8")
    assert "t.gui?.inventory?.no_matching_campaigns" in source
