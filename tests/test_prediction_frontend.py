"""Atomic, account-bound opt-in controls with no live browser requests."""

from pathlib import Path

import pytest

from tests.javascript_helpers import NODE
from tests.test_telegram_frontend import run_javascript


ROOT = Path(__file__).resolve().parents[1]
FUNCTIONS = ["acceptPredictionServer", "renderPredictions", "syncPredictionUser", "savePredictions", "predictionError"]
SETUP = r"""
const assert = require('node:assert/strict');
const elements = {};
const document = {getElementById(id) {
    return elements[id] ??= {
        dataset:{}, disabled:false, hidden:true, indeterminate:false, checked:false, value:'',
        reportValidity() {return Number(this.value)>0;},
        get valueAsNumber() {return Number(this.value);}
    };
}};
const find=id=>document.getElementById(id);
const state = {login:{user_id:42},translations:{gui:{settings:{predictions:{save_error:'Verify settings'}}}}};
const toggle=find('predictions-enabled'), percent=find('prediction-percent'), maximum=find('prediction-maximum');
const initial={enabled:false, strategy:'most_voted', percent:1, maximum:100, revision:0, user_id:42, instance_id:'A'};
renderPredictions(initial);
assert.equal(toggle.checked,false);
assert.equal(percent.value,1);
const writes=[];
const replies=[];
const fetch=async (url,options={})=>{
    assert.equal(url,'/api/settings');
    if (options.method === 'POST') writes.push(JSON.parse(options.body));
    return await new Promise(resolve=>replies.push(data=>resolve({ok:Boolean(data),json:async()=>data})));
};
"""


def test_notice_and_limits_precede_opt_in():
    markup = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    advanced = markup.split('id="advanced-settings"', 1)[1].split("</details>", 1)[0]
    assert advanced.index('id="prediction-warning"') < advanced.index('id="predictions-enabled"')
    assert 'id="prediction-settings" disabled' in advanced
    assert 'id="prediction-percent" min="1" max="100" step="1"' in advanced
    assert 'id="prediction-maximum" min="10" max="250000" step="1"' in advanced
    assert 'id="predictions-enabled" aria-describedby="prediction-warning"' in advanced


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_one_write_preserves_draft_and_ignores_late_or_failed_updates():
    run_javascript(FUNCTIONS, SETUP + r"""
(async()=>{
    percent.value=1.5;toggle.checked=true;
    await savePredictions();
    assert.equal(writes.length,0);
    assert.equal(toggle.checked,false);
    percent.value=5;maximum.value=75;
    find('prediction-strategy').value='most_points';
    renderPredictions({...initial});
    assert.equal(percent.value,5);
    toggle.checked=true;
    const pending=savePredictions();
    await savePredictions();
    const chosen={...initial,enabled:true,percent:5,maximum:75,strategy:'most_points'};
    assert.deepEqual(writes,[{predictions:chosen}]);
    assert.equal(find('prediction-settings').disabled,true);
    const newer={...chosen,revision:2,enabled:false};
    renderPredictions(newer);
    replies[0]({success:true,settings:{predictions:{...chosen,revision:1}}});
    await pending;
    assert.equal(state.predictions.revision,2);
    assert.equal(toggle.checked,false);
    toggle.checked=true;
    const failed=savePredictions();
    replies[1](null);
    await failed;
    assert.ok(toggle.indeterminate && toggle.disabled);
    assert.equal(find('prediction-error').textContent,'Verify settings');
    renderPredictions({...chosen,revision:3});
    assert.ok(toggle.checked && !toggle.disabled && !toggle.indeterminate && maximum.disabled);
    toggle.checked=false;
    const stop=savePredictions();
    replies[2]({success:true,settings:{predictions:{...newer,revision:4}}});
    await stop;
    assert.ok(!toggle.checked && !maximum.disabled && !find('prediction-settings').disabled);
    assert.deepEqual(writes[2],{predictions:{...newer,revision:3}});
})().catch(error=>{console.error(error);process.exitCode=1;});
""")


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_replacement_account_never_inherits_settings_or_late_success():
    run_javascript(FUNCTIONS, SETUP + r"""
(async()=>{
    toggle.checked=true;
    const pending=savePredictions();
    state.login={user_id:43};
    const refresh=syncPredictionUser();
    assert.ok(find('prediction-settings').disabled && !toggle.checked);
    replies[1]({predictions:{...initial,user_id:43}});
    await refresh;
    replies[0]({success:true,settings:{predictions:{...initial,revision:1,enabled:true}}});
    await pending;
    assert.ok(!toggle.checked && !find('prediction-settings').disabled);
    assert.equal(state.predictions.user_id,43);
    state.login={user_id:null};
    await syncPredictionUser();
    assert.ok(!toggle.checked && find('prediction-settings').disabled);
})().catch(error=>{console.error(error);process.exitCode=1;});
""")


@pytest.mark.skipif(NODE is None, reason="Node.js is required for frontend tests")
def test_restore_with_lower_revision_replaces_screen_and_blocks_old_response():
    run_javascript(FUNCTIONS, SETUP + r"""
(async()=>{
    renderPredictions({...initial,revision:4});
    toggle.checked=true;
    const stale=savePredictions();
    const restored={...initial,instance_id:'B',revision:1,enabled:true,percent:9};
    acceptPredictionServer(restored);
    renderPredictions(restored);
    assert.ok(toggle.checked && percent.disabled && percent.value===9);
    toggle.checked=false;
    const stop=savePredictions();
    replies[0]({success:true,settings:{predictions:{...initial,enabled:true,revision:5}}});
    await stale;
    assert.equal(state.predictions.instance_id,'B');
    assert.ok(find('prediction-settings').disabled);
    replies[1]({success:true,settings:{predictions:{...restored,enabled:false,revision:2}}});
    await stop;
    assert.ok(!toggle.checked && !percent.disabled && !find('prediction-settings').disabled);
})().catch(error=>{console.error(error);process.exitCode=1;});
""")
