"""The cross-game opt-in saves separately from reward ordering."""

import pytest

from tests.javascript_helpers import NODE
from tests.test_telegram_frontend import run_javascript


@pytest.mark.skipif(NODE is None, reason="Node.js required")
def test_cross_game_controls_serialize_only_enabled_choice_and_restore_failures():
    run_javascript(
        ["renderCrossGameRewards", "onCrossGameRewardsChange", "acceptsSettingsRevision"],
        r"""
const assert = require('node:assert/strict');
const boxes = ['BADGE','EMOTE','UNKNOWN'].map(value => ({value, nextElementSibling:{}}));
const group = {querySelectorAll:()=>boxes,setAttribute(key,value){this[key]=value;}};
const nodes = {'cross-game-rewards':group};
const document = {getElementById:id => nodes[id] ??= {}};
const rewardLabelKeys = {BADGE:'badge', EMOTE:'emote', UNKNOWN:'other'};
const state = {settings:{}, translations:{gui:{
    inventory:{filters:{badge:'<b>Badge</b>', emote:'Emote', other:'Other'}},
    settings:{cross_game_rewards_title:'Outside list', cross_game_rewards_help:'Use selected rewards',
              cross_game_rewards_error:'Translated failure'}
}}};
const requests=[];
let reply;
async function fetch(url, options) {
    requests.push(JSON.parse(options.body));
    assert.equal(group.disabled, false, 'do not discard keyboard focus during a save');
    assert.equal(group['aria-busy'], 'true');
    return reply;
}
function renderChannels() {}
function renderWantedOrderInfo() {}
function showToast() {}
(async()=>{
    renderCrossGameRewards();
    assert.equal(group.disabled,true);
    assert.equal(nodes['cross-game-rewards-title'].textContent,'Outside list');
    assert.equal(boxes[0].nextElementSibling.textContent,'<b>Badge</b>');
    state.settings={priority_list_only:true,cross_game_rewards:['EMOTE'],cross_game_rewards_revision:1,
                    mining_benefits:{BADGE:true,EMOTE:true,UNKNOWN:false}};
    renderCrossGameRewards();
    assert.equal(group.disabled,false);
    assert.deepEqual(boxes.map(box=>box.checked),[false,true,false]);
    assert.equal(boxes[2].disabled,true);
    boxes[0].checked=true;
    reply={ok:false};
    await onCrossGameRewardsChange();
    assert.deepEqual(requests,[{cross_game_rewards:['BADGE','EMOTE']}]);
    assert.equal(group['aria-busy'],'false');
    assert.deepEqual(boxes.map(box=>box.checked),[false,true,false]);
    assert.equal(nodes['cross-game-rewards-error'].textContent,'Translated failure');
    boxes[0].checked=true;
    reply={ok:true,json:async()=>({success:true,settings:{cross_game_rewards:['BADGE','EMOTE'],cross_game_rewards_revision:2}})};
    await onCrossGameRewardsChange();
    assert.equal(nodes['cross-game-rewards-error'].hidden,true);
    assert.deepEqual(state.settings.cross_game_rewards,['BADGE','EMOTE']);
    state.settings.priority_list_only=false;
    renderCrossGameRewards();
    assert.equal(group.disabled,true);
    assert.deepEqual(boxes.map(box=>box.checked),[true,true,false]);
})().catch(error=>{console.error(error);process.exit(1)});
""",
    )
