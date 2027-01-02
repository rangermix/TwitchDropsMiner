"""Inventory accordion and transactional watch-list shortcuts using an isolated DOM."""

import json
import subprocess
from pathlib import Path

import pytest

from src.i18n.translator import GUIInventory
from tests.javascript_helpers import APP_JS, NODE, extract_javascript_function
from tests.test_telegram_frontend import run_javascript


ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
const assert = require('node:assert/strict');
class Element {
 constructor(tag){this.tag=tag;this.children=[];this.attrs={};this.events={};this.style={};this._text='';this.disabled=false;this.hidden=false;}
 setAttribute(key,value){this.attrs[key]=String(value);if(key==='id')this.id=String(value);if(key==='class')this.className=String(value);}
 getAttribute(key){return this.attrs[key] ?? null;}
 appendChild(child){this.children.push(child);child.parentElement=this;return child;}
 append(...children){children.forEach(child=>this.appendChild(child));}
 replaceChildren(...children){if(this.contains(document.activeElement))document.activeElement=document.body;this.children=[];this._text='';children.forEach(child=>this.appendChild(child));}
 set textContent(value){this._text=String(value);this.children=[];}
 get textContent(){return this._text+this.children.map(child=>child.textContent).join('');}
 addEventListener(type,callback){this.events[type]=callback;}
 contains(target){return this===target || this.children.some(child=>child.contains(target));}
 focus(){if(!this.disabled)document.activeElement=this;}
 click(){this.events.click?.({target:this});}
 closest(selector){const parts=selector.split(',').map(part=>part.trim());let node=this;
  const matches=part=>part.startsWith('.')?(node.className||'').split(' ').includes(part.slice(1))
   :part.startsWith('[')?part.slice(1,-1) in node.attrs:node.tag===part;
  while(node){if(parts.some(matches))return node;node=node.parentElement;}return null;}
}
const body=new Element('body');body.classList={add(){},remove(){}};const grid=new Element('div');grid.id='inventory-grid';grid.classList={toggle(name,on){this[name]=on;},contains(name){return this[name]===true;}};grid.dataset={};grid.clientWidth=0;body.appendChild(grid);
function getComputedStyle(){return {getPropertyValue:name=>name==='--inventory-card-min'?'350px':'',columnGap:'20px'};}
for(const id of ['inventory-view-cards','inventory-view-list','inventory-group-by-game'])body.appendChild(Object.assign(new Element('button'),{id}));
for(const id of ['dark-mode','language','connection-quality','minimum-refresh-interval','drop-name-blacklist',
 'priority-list-only','allow-unlinked-campaigns','prefer-followed-channels','prefer-small-streamers',
 'mining-hours-always','mining-hours-range','mining-hours-start','mining-hours-end',
 'notify-drop_claimed','notify-new_release','notify-campaign_ending','notify-mining_problems',
 'filter-active','filter-upcoming','filter-expired','filter-finished','filter-benefit-item',
 'filter-benefit-badge','filter-benefit-emote','filter-benefit-other','filter-link-status']) {
 const control=new Element('input');control.id=id;control.value=id==='connection-quality'?'1':id==='minimum-refresh-interval'?'30':'';
 if(id==='connection-quality')Object.assign(control,{min:'1',max:'6'});
 if(id==='minimum-refresh-interval')Object.assign(control,{min:'1',max:'1440'});
 body.appendChild(control);
}
body.appendChild(Object.assign(new Element('div'),{id:'allow-unlinked-error',hidden:true}));
body.appendChild(Object.assign(new Element('input'),{id:'auto-claim-global',disabled:true,checked:true}));
function walk(root){return [root,...root.children.flatMap(walk)];}
const document={body,activeElement:body,createElement:tag=>new Element(tag),
 getElementById:id=>walk(body).find(node=>node.id===id) || null,
 querySelectorAll:selector=>walk(body).filter(node=>(node.className||'').split(' ').includes(selector.slice(1)))};
const state={settings:{games_to_watch:['First','Manual']},translations:{gui:{inventory:{
 add_game:'Add to Games to Watch',adding_game:'Adding',add_game_error:'Save failed',
 link_account:'Link account',filters:{linked:'Linked',not_linked:'Not linked',item:'Item'}}}},campaigns:{}};
const expandedInventoryCampaigns=new Set();const expandedInventoryGroups=new Set();const collapsedInventoryGroups=new Set();const inventoryGameToggles=new Map();let inventoryWatchSavePending=false;let inventoryWatchPendingGame=null;
const gameWatchWrites={confirmed:null,draft:null,pending:[],tail:Promise.resolve(),revision:0};
const pendingAutoClaimPatches=[];
const toasts=[];const requests=[];
let responder=async()=>({ok:true,json:async()=>({success:true,settings:{games_to_watch:['First','Manual','Cyberpunk 2077']}})});
async function fetch(url,options){requests.push({url,options});return responder();}
function showToast(...args){toasts.push(args);}
let selectionText='';function getSelection(){return {toString:()=>selectionText};}
function updateDropArt(){}
function getInventoryFilters(){return {};}
function campaignMatchesFilters(){return true;}
function renderGamesToWatch(){} function renderChannels(){}
function updateSettingsUI(settings){state.settings=reconcileGameWatchSettings(settings);renderInventory();}
function renderWantedOrderInfo(){}
function makeImageElement(src,alt,className){return makeElement('img',{src,alt,class:className});}
function campaign(id='one',changes={}){return {id,name:'Quadra Paintjobs',game_name:'Cyberpunk 2077',
 game_box_art_url:'https://example.test/{width}x{height}.jpg',linked:true,active:true,
 campaign_url:'https://www.twitch.tv/drops/campaigns',link_url:'https://example.test/link',
 starts_at:'2026-10-01T00:00:00Z',ends_at:'2026-11-19T09:59:59Z',claimed_drops:0,total_drops:1,
 drops:[{name:'Quadra Paintjobs',current_minutes:10,required_minutes:120,progress:1/12,benefits:[{name:'Short-Fuse Neon',image_url:'https://example.test/car.jpg',type:'DIRECT_ENTITLEMENT'}]}],...changes};}
const buttons=()=>document.querySelectorAll('.inventory-add-game');
const toggle=id=>document.getElementById('inventory-toggle-'+id);
const content=id=>document.getElementById('inventory-rewards-'+id);
"""


def run_inventory(body, with_settings=False):
    source = APP_JS.read_text(encoding='utf-8')
    names = (
        'makeElement', 'dropPercent', 'makeDropProgressBar', 'inventoryLinkAllowsMining',
        'canAddInventoryGame', 'renderInventory', 'applyGameWatchEdit',
        'groupCampaignsByGame', 'buildCampaignGroupCard', 'buildCampaignCard', 'idBelongsToCampaign', 'setInventoryGroupMode',
        'inventoryGameKey', 'isInventoryAddPending',
        'inventoryGroupingEnabled', 'acceptInventoryGrouping', 'acceptsSettingsRevision',
        'reconcileGameWatchSettings', 'queueSettingsWrite', 'parseDropNameBlacklist',
        'applyInventoryViewMode', 'setInventoryViewMode', 'inventoryColumnCount', 'reportSettingsError',
        'displayedAutoClaim', 'updateAutoClaimControl', 'acceptAutoClaimSettings', 'makeClaimModeSelect')
    if with_settings:
        names += (
            'reconcileNotificationEvents', 'renderNotificationEvents', 'reconcileMiningOptIns',
            'acceptListSetting', 'acceptAdvancedSetting', 'updateSettingsUI', 'toggleMiningHoursRange')
    functions = '\n'.join(extract_javascript_function(source, name) for name in names)
    functions += '\nasync ' + extract_javascript_function(source, 'toggleCampaignIgnored')
    functions += '\nasync ' + extract_javascript_function(source, 'addInventoryGame')
    functions += '\nasync ' + extract_javascript_function(source, 'saveSettings')
    functions += '\nasync ' + extract_javascript_function(source, 'saveAutoClaimSettings')
    if with_settings:
        functions += '\nasync ' + extract_javascript_function(source, 'saveBooleanSetting')
        functions += '\n' + extract_javascript_function(source, 'onUnlinkedMiningChange')
    result = subprocess.run([NODE, '-'], input=HARNESS + '\n' + functions + '\n(async()=>{\nreconcileGameWatchSettings(state.settings);\n' + body
        + '\n})().catch(error=>{console.error(error);process.exit(1)});', text=True, capture_output=True)
    assert result.returncode == 0, result.stderr


pytestmark = pytest.mark.skipif(NODE is None, reason='Node.js required for frontend interaction tests')


def test_inventory_distinguishes_empty_and_filtered_campaigns_in_the_selected_language():
    run_inventory(r"""
state.translations.gui.inventory.no_campaigns='Aucune campagne';
state.translations.gui.inventory.no_matching_campaigns='Aucune campagne <active>';
renderInventory();
assert.equal(grid.textContent,'Aucune campagne');
state.campaigns={one:campaign()};
campaignMatchesFilters=()=>false;
renderInventory();
assert.equal(grid.textContent,'Aucune campagne <active>');
assert.equal(grid.children[0].children.length,0);
delete state.translations.gui.inventory.no_matching_campaigns;
renderInventory();
assert.equal(grid.textContent,'No campaigns match the current filters.');
""")


def test_inventory_and_settings_game_search_use_their_own_translations():
    run_javascript(['applyTranslations'], r"""
const assert = require('node:assert/strict');
const fields = {
    'inventory-game-search': {}, 'games-filter': {},
    'inventory-tab': {}, 'settings-tab': {querySelector: () => null},
    'filter-link-status-label': {}, 'filter-link-status': {querySelector: () => ({})}
};
const document = {
    getElementById: id => fields[id] || null, querySelector: () => null, querySelectorAll: () => []
};
function translateHistory() {}
function renderInventory() {}
function renderGamesToWatch() {}
applyTranslations({gui: {
    settings: {search_games: 'Settings search'},
    inventory: {filters: {search_placeholder: 'Inventory search'}}
}});
assert.equal(fields['inventory-game-search'].placeholder, 'Inventory search');
assert.equal(fields['games-filter'].placeholder, 'Settings search');
""")


def test_auto_claim_controls_show_inheritance_and_update_other_cards_for_same_game():
    run_inventory(r"""
const globalToggle=document.getElementById('auto-claim-global');
updateAutoClaimControl();assert.equal(globalToggle.checked,true);assert.equal(globalToggle.disabled,true);
state.settings.auto_claim={enabled:true,games:{},campaigns:{}};
state.settings.auto_claim_revision=0;
state.campaigns={one:campaign('one',{game_id:'123'}),two:campaign('two',{game_id:'123'}),
 three:campaign('three',{game_id:'456',game_name:'Different game'})};
state.translations.gui.auto_claim={inherit:'Inherited <{mode}>',automatic:'Auto',manual:'Manual'};
updateAutoClaimControl();renderInventory();
toggle('one').click();toggle('two').click();toggle('three').click();
assert.equal(globalToggle.disabled,false);
const mode=(scope,id)=>document.getElementById(`inventory-claim-mode-${scope}-${id}`);
const inherited=(scope,id)=>mode(scope,id).children[0].textContent;
assert.equal(mode('campaigns','one').value,'inherit');assert.equal(inherited('campaigns','one'),'Inherited <Auto>');
assert.equal(mode('campaigns','one').attrs.title,'Inherited <Auto>');
assert.equal(mode('games','one').parentElement.attrs.for,mode('games','one').id);
let policy=structuredClone(state.settings.auto_claim),revision=0;
responder=async()=>{
 const patch=JSON.parse(requests.at(-1).options.body).auto_claim;
 if('enabled' in patch)policy.enabled=patch.enabled;
 for(const scope of ['games','campaigns'])for(const [id,value] of Object.entries(patch[scope]||{})){
  if(value===null)delete policy[scope][id];else policy[scope][id]=value;
 }
 return {ok:true,json:async()=>({success:true,settings:{auto_claim:structuredClone(policy),auto_claim_revision:++revision}})};
};
const changeMode=async(scope,id,value)=>{
 const select=mode(scope,id);select.focus();select.value=value;await select.events.change();await gameWatchWrites.tail;
 assert.equal(document.activeElement,mode(scope,id));
};
await saveAutoClaimSettings('global',null,false);
assert.equal(globalToggle.checked,false);assert.equal(inherited('games','one'),'Inherited <Manual>');
assert.equal(inherited('campaigns','one'),'Inherited <Manual>');
await changeMode('games','one','automatic');
assert.equal(mode('games','two').value,'automatic');assert.equal(inherited('campaigns','two'),'Inherited <Auto>');
assert.equal(mode('games','three').value,'inherit');assert.equal(inherited('campaigns','three'),'Inherited <Manual>');
await changeMode('campaigns','one','manual');
assert.equal(mode('campaigns','one').value,'manual');assert.equal(mode('campaigns','two').value,'inherit');
await changeMode('campaigns','one','inherit');
assert.equal(mode('campaigns','one').value,'inherit');assert.equal(inherited('campaigns','one'),'Inherited <Auto>');
assert.deepEqual(requests.map(request=>JSON.parse(request.options.body)),[
 {auto_claim:{enabled:false}},{auto_claim:{games:{123:true}}},
 {auto_claim:{campaigns:{one:false}}},{auto_claim:{campaigns:{one:null}}}
]);
assert.equal(toasts.length,0);
""")


def test_failed_auto_claim_write_rolls_back_only_its_patch_and_saves_next_edit():
    run_inventory(r"""
state.settings.auto_claim={enabled:true,games:{},campaigns:{}};state.settings.auto_claim_revision=0;
state.translations.gui.auto_claim={save_error:'Claim settings failed'};
state.campaigns={one:campaign('one',{game_id:'123'})};
let finish;
responder=()=>new Promise(resolve=>{finish=resolve;});
const first=saveAutoClaimSettings('games','123',false);
const second=saveAutoClaimSettings('campaigns','one',true);
assert.equal(displayedAutoClaim().games['123'],false);
assert.equal(displayedAutoClaim().campaigns.one,true);
await Promise.resolve();assert.equal(requests.length,1);
responder=async()=>({ok:true,json:async()=>({success:true,settings:{
 auto_claim:{enabled:true,games:{},campaigns:{one:true}},auto_claim_revision:1,games_to_watch:['Older']}})});
finish({ok:false});await first;await second;
assert.equal(Object.hasOwn(displayedAutoClaim().games,'123'),false);
assert.equal(displayedAutoClaim().campaigns.one,true);
assert.deepEqual(state.settings.games_to_watch,['First','Manual']);
assert.deepEqual(toasts,[['Claim settings failed','error']]);
""")


def test_auto_claim_save_reply_cannot_replace_newer_settings_snapshot():
    run_inventory(r"""
state.settings.auto_claim={enabled:true,games:{},campaigns:{}};state.settings.auto_claim_revision=0;
let finish;responder=()=>new Promise(resolve=>{finish=resolve;});
const saving=saveAutoClaimSettings('global',null,false);await Promise.resolve();
Object.assign(state.settings,acceptAutoClaimSettings({
 auto_claim:{enabled:true,games:{123:false},campaigns:{}},auto_claim_revision:2}));
finish({ok:true,json:async()=>({success:true,settings:{
 auto_claim:{enabled:false,games:{},campaigns:{}},auto_claim_revision:1}})});
await saving;
assert.equal(document.getElementById('auto-claim-global').checked,true);
assert.deepEqual(state.settings.auto_claim,{enabled:true,games:{123:false},campaigns:{}});
assert.equal(toasts.length,0);
""")


def test_inventory_labels_held_and_blocked_drops_and_links_only_to_twitch():
    run_inventory(r"""
state.translations.gui.auto_claim={held:'<Ready>',waiting:'<Waiting>'};
const sample=campaign('one',{game_id:'123'});const [drop]=sample.drops;
sample.drops=[{...drop,id:'earned',claim_held:true,is_ignored:true,ignored_reason:'campaign'},
 {...drop,id:'after',waiting_for_claim:true},{...drop,id:'claimed',is_claimed:true,claim_held:true}];
state.campaigns={one:sample};renderInventory();
const [held]=document.querySelectorAll('.drop-claim-link');
assert.equal(document.querySelectorAll('.drop-claim-link').length,1);
assert.equal(held.textContent,'<Ready>');assert.equal(held.attrs.href,'https://www.twitch.tv/drops/inventory');
assert.equal(held.attrs.rel,'noopener noreferrer');
assert.ok(!held.parentElement.className.includes('ignored'),'the claim link must not look disabled');
assert.equal(held.parentElement.getAttribute('title'),null);
assert.equal(document.querySelectorAll('.drop-policy-status')[0].textContent,'<Waiting>');
toggle('one').click();held.focus();sample.drops[0].claim_held=false;renderInventory();
assert.equal(document.activeElement,toggle('one'));
""")


def test_shortcut_only_for_linked_unselected_games_and_uses_safe_text():
    run_inventory(r"""
state.campaigns={one:campaign(),two:campaign('two',{linked:false}),three:campaign('three',{game_name:'FIRST'}),
 four:campaign('four',{game_name:'<img onerror=bad()>'}),five:campaign('five',{game_name:''})};
renderInventory();assert.equal(buttons().length,2);
assert.equal(document.querySelectorAll('.campaign-toggle').length,5);
assert.ok(grid.textContent.includes('<img onerror=bad()>'));
assert.equal(walk(grid).filter(node=>node.tag==='img' && node.attrs.onerror).length,0);
assert.ok(grid.textContent.includes('Item'));assert.ok(!grid.textContent.includes('DIRECT_ENTITLEMENT'));
""")


def test_unlinked_shortcut_handles_disappearing_campaign_and_reserves_localized_actions():
    run_inventory(r"""
state.settings.allow_unlinked_campaigns=true;
state.campaigns={one:campaign('one',{linked:false}),two:campaign('two',{game_name:'First'})};
renderInventory();
const actions=document.querySelectorAll('.campaign-actions');
assert.equal(actions[1].children.length,0);
assert.equal(actions[1].getAttribute('data-add-label'),actions[0].children[0].textContent);
assert.equal(actions[1].getAttribute('data-link-label'),actions[0].children[1].textContent);
assert.equal(canAddInventoryGame(null),false);
const button=buttons()[0];delete state.campaigns.one;
await addInventoryGame('one',button);
assert.equal(requests.length,0);
""")
    css = (ROOT / 'web/static/styles.css').read_text(encoding='utf-8')
    assert ':has(.inventory-add-game + .link-account-btn)' in css
    assert 'content: attr(data-add-label)' in css and 'content: attr(data-link-label)' in css


def test_unlinked_shortcut_follows_override_and_saves_only_the_watch_list():
    run_inventory(r"""
state.settings.allow_unlinked_campaigns=true;
state.campaigns={one:campaign('one',{linked:false}),two:campaign('two',{game_name:'Other game',linked:false}),
 three:campaign('three',{linked:false,game_name:'FIRST'}),four:campaign('four',{linked:false,game_name:'  '}),
 five:campaign('five',{linked:false,game_name:''})};
renderInventory();
assert.equal(buttons().length,2);
assert.ok(buttons().every(control=>control.textContent==='Add to Games to Watch'));
assert.equal(document.querySelectorAll('.campaign-badge').filter(node=>node.className==='campaign-badge not-linked').length,5);
assert.equal(document.querySelectorAll('.link-account-btn').length,5);
const button=buttons()[0];button.focus();let release;
responder=()=>new Promise(resolve=>{release=resolve;});
const pending=addInventoryGame('one',button);
await new Promise(resolve=>setImmediate(resolve));
assert.ok(buttons().every(control=>control.disabled));
assert.equal(buttons()[0].textContent,'Adding');
assert.equal(requests.length,1);assert.equal(requests[0].url,'/api/settings');
assert.deepEqual(JSON.parse(requests[0].options.body),{games_to_watch:['First','Manual','Cyberpunk 2077']});
release({ok:true,json:async()=>({success:true,settings:{games_to_watch:['First','Manual','Cyberpunk 2077']}})});
await pending;
assert.equal(buttons().length,1);assert.equal(buttons()[0].id,'inventory-add-two');
assert.deepEqual(state.settings.games_to_watch,['First','Manual','Cyberpunk 2077']);
assert.equal(state.settings.allow_unlinked_campaigns,true);
assert.equal(document.activeElement,toggle('one'));assert.equal(toasts.length,0);
""")


def test_unlinked_shortcut_disappears_when_override_is_turned_off():
    run_inventory(r"""
const unlinked=campaign('one',{linked:false});
state.settings.allow_unlinked_campaigns=true;state.campaigns={one:unlinked};
renderInventory();assert.equal(buttons().length,1);
updateSettingsUI({...state.settings,allow_unlinked_campaigns:false});
assert.equal(buttons().length,0);
assert.equal(document.querySelectorAll('.link-account-btn').length,1);
await addInventoryGame('one',null);assert.equal(requests.length,0);
""")


def test_pending_shortcut_stays_off_unlinked_cards_without_override_or_a_name():
    run_inventory(r"""
state.campaigns={linked:campaign('linked'),unlinked:campaign('unlinked',{linked:false}),
 nameless:campaign('nameless',{linked:true,game_name:null})};
renderInventory();
assert.deepEqual(buttons().map(control=>control.id),['inventory-add-linked']);
let release;
responder=()=>new Promise(resolve=>{release=resolve;});
const pending=addInventoryGame('linked',buttons()[0]);
await new Promise(resolve=>setImmediate(resolve));
assert.equal(requests.length,1);
assert.deepEqual(buttons().map(control=>control.id),['inventory-add-linked']);
assert.equal(buttons()[0].textContent,'Adding');assert.equal(buttons()[0].disabled,true);
assert.equal(document.getElementById('inventory-add-unlinked'),null);
assert.equal(document.getElementById('inventory-add-nameless'),null);
release({ok:true,json:async()=>({success:true,settings:{games_to_watch:['First','Manual','Cyberpunk 2077']}})});
await pending;
assert.equal(buttons().length,0);assert.equal(toasts.length,0);
""")


def test_override_toggle_shows_hides_unlinked_shortcut_and_failed_save_keeps_it_visible():
    run_inventory(r"""
const toggleInput=document.getElementById('allow-unlinked-campaigns');
const toggleError=document.getElementById('allow-unlinked-error');
state.translations.gui.settings={allow_unlinked_campaigns_save_error:'Override save failed'};
state.settings.allow_unlinked_campaigns=false;state.settings.mining_opt_ins_revision=0;
state.campaigns={one:campaign('one',{linked:false})};
renderInventory();assert.equal(buttons().length,0);
let release;
responder=()=>new Promise(resolve=>{release=resolve;});
toggleInput.checked=true;
const enabling=onUnlinkedMiningChange();
assert.equal(toggleInput.disabled,true);assert.equal(requests.length,1);
assert.equal(requests[0].url,'/api/settings');
assert.deepEqual(JSON.parse(requests[0].options.body),{allow_unlinked_campaigns:true});
release({ok:true,json:async()=>({success:true,settings:{allow_unlinked_campaigns:true,
 prefer_followed_channels:false,prefer_small_streamers:false,mining_opt_ins_revision:1}})});
await enabling;
assert.equal(toggleInput.disabled,false,'enable: disabled');assert.equal(toggleInput.checked,true,'enable: checked');
assert.equal(buttons().length,1,'enable: buttons');assert.equal(toggleError.hidden,true,'enable: error hidden');
responder=async()=>({ok:false,json:async()=>({success:false})});
toggleInput.checked=false;
await onUnlinkedMiningChange();
assert.equal(toggleInput.disabled,false,'failure: disabled');assert.equal(toggleInput.checked,true,'failure: checked');
assert.equal(toggleError.hidden,false,'failure: error shown');assert.equal(toggleError.textContent,'Override save failed','failure: error text');
assert.equal(buttons().length,1,'failure: buttons');assert.equal(state.settings.allow_unlinked_campaigns,true,'failure: setting kept');
responder=async()=>({ok:true,json:async()=>({success:true,settings:{allow_unlinked_campaigns:false,
 prefer_followed_channels:false,prefer_small_streamers:false,mining_opt_ins_revision:2}})});
toggleInput.checked=false;
await onUnlinkedMiningChange();
assert.equal(toggleInput.checked,false,'disable: checked');assert.equal(toggleError.hidden,true,'disable: error hidden');
assert.equal(state.settings.allow_unlinked_campaigns,false,'disable: setting');
assert.equal(buttons().length,0,'disable: buttons');
assert.deepEqual(requests.map(request=>JSON.parse(request.options.body)),[
 {allow_unlinked_campaigns:true},{allow_unlinked_campaigns:false},{allow_unlinked_campaigns:false}]);
""", with_settings=True)


def test_rows_expand_and_keep_state_and_focus_through_progress_renders():
    run_inventory(r"""
state.campaigns={one:campaign()};renderInventory();
assert.equal(content('one').hidden,true);assert.equal(toggle('one').getAttribute('aria-expanded'),'false');
toggle('one').focus();toggle('one').events.click();
assert.equal(content('one').hidden,false);assert.equal(toggle('one').getAttribute('aria-expanded'),'true');
state.campaigns.one.drops[0].current_minutes=11;renderInventory();
assert.equal(content('one').hidden,false);assert.equal(document.activeElement,toggle('one'));
assert.equal(toggle('one').getAttribute('aria-controls'),content('one').id);
toggle('one').events.click();assert.equal(content('one').hidden,true);
""")


def test_shortcut_waits_for_saved_games_before_appending():
    run_inventory(r"""
state.campaigns={one:campaign()};state.settings={};renderInventory();
assert.equal(buttons().length,0);
await addInventoryGame('one',null);assert.equal(requests.length,0);
state.settings.games_to_watch=[];renderInventory();assert.equal(buttons().length,1);
""")


def test_add_appends_once_persists_and_updates_all_campaigns_without_toggling():
    run_inventory(r"""
state.campaigns={one:campaign(),two:campaign('two')};renderInventory();toggle('one').events.click();
const button=buttons()[0];button.focus();let release;
responder=()=>new Promise(resolve=>{release=resolve;});
const pending=addInventoryGame('one',button);
await Promise.resolve();
assert.ok(buttons().every(control=>control.disabled));
await addInventoryGame('two',buttons()[1]);assert.equal(requests.length,1);
assert.deepEqual(JSON.parse(requests[0].options.body),{games_to_watch:['First','Manual','Cyberpunk 2077']});
assert.equal(requests[0].url,'/api/settings');
release({ok:true,json:async()=>({success:true,settings:{games_to_watch:['First','Manual','Cyberpunk 2077']}})});
await pending;assert.equal(buttons().length,0);assert.equal(content('one').hidden,false);
assert.deepEqual(state.settings.games_to_watch,['First','Manual','Cyberpunk 2077']);
assert.equal(document.activeElement,toggle('one'));assert.equal(toasts.length,0);
""")


@pytest.mark.parametrize('failure', ['http', 'application', 'missing', 'network', 'json'])
def test_save_failures_leave_priority_unchanged_and_allow_retry(failure):
    run_inventory(r"""
state.campaigns={one:campaign()};renderInventory();
const failure=__FAILURE__;
responder=async()=>{
 if(failure==='network')throw new Error('private transport details');
 return {ok:failure!=='http',json:async()=>{if(failure==='json')throw new Error('private response');
 return failure==='missing'?{success:true,settings:{games_to_watch:[]}}:{success:false};}};
};
await addInventoryGame('one',buttons()[0]);
assert.deepEqual(state.settings.games_to_watch,['First','Manual']);
assert.equal(buttons().length,1);assert.equal(buttons()[0].disabled,false);
assert.deepEqual(toasts,[['Save failed','error']]);
""".replace('__FAILURE__', json.dumps(failure)))


@pytest.mark.parametrize('local_edit', [False, True])
def test_old_save_response_cannot_overwrite_newer_settings(local_edit):
    run_inventory(r"""
state.campaigns={one:campaign()};renderInventory();let release;
responder=()=>new Promise(resolve=>{release=resolve;});
const pending=addInventoryGame('one',buttons()[0]);
await Promise.resolve();
let saved;
if(__LOCAL__){state.settings.games_to_watch=['Newer'];saved=saveSettings();}
else updateSettingsUI({games_to_watch:['Newer'],language:'French'});
release({ok:true,json:async()=>({success:true,settings:{games_to_watch:['First','Manual','Cyberpunk 2077']}})});
if(__LOCAL__)responder=async()=>({ok:true,json:async()=>({success:true,settings:{games_to_watch:['Newer']}})});
await pending;if(saved)await saved;assert.deepEqual(state.settings.games_to_watch,['Newer']);
""".replace('__LOCAL__', json.dumps(local_edit)))


def test_inventory_translation_keys_match_schema_in_every_locale():
    for path in (ROOT / 'lang').glob('*.json'):
        inventory = json.loads(path.read_text())['gui']['inventory']
        assert set(inventory) == set(GUIInventory.__annotations__), path.name
        for key in ('add_game', 'adding_game', 'add_game_error', 'link_account', 'no_matching_campaigns'):
            assert inventory[key].strip(), (path.name, key)


@pytest.mark.parametrize('edit', ['unrelated', 'remove', 'reorder', 'add'])
@pytest.mark.parametrize('inventory_failure', [False, True])
def test_settings_and_inventory_saves_preserve_ordered_intentions_on_server(edit, inventory_failure):
    run_inventory(r"""
let server={games_to_watch:['A','B'],connection_quality:1};
state.campaigns={one:campaign('one',{game_name:'C'})};updateSettingsUI({...server});
const responses=[];
responder=()=>new Promise(resolve=>{
 const payload=JSON.parse(requests.at(-1).options.body);
 responses.push((fail=false)=>{
  if(fail){resolve({ok:false});return;}
  server={...server,...payload};const saved={...server,games_to_watch:[...server.games_to_watch]};
  updateSettingsUI(saved);resolve({ok:true,json:async()=>({success:true,settings:saved})});
 });
});
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const first=addInventoryGame('one',buttons()[0]);await tick();
assert.equal(requests.length,1);assert.deepEqual(JSON.parse(requests[0].options.body),{games_to_watch:['A','B','C']});
const edit=__EDIT__,failed=__FAILED__;
if(edit==='remove')state.settings.games_to_watch=state.settings.games_to_watch.filter(name=>name!=='B');
if(edit==='reorder')state.settings.games_to_watch=['B','A','C'];
if(edit==='add')state.settings.games_to_watch.push('D');
document.getElementById('connection-quality').value='2';
const second=saveSettings();await tick();assert.equal(requests.length,1,'generic save must wait');
responses.shift()(failed);await tick();assert.equal(requests.length,2);
const expected=edit==='remove'?(failed?['A']:['A','C']):edit==='reorder'?(failed?['B','A']:['B','A','C'])
 :edit==='add'?(failed?['A','B','D']:['A','B','C','D']):(failed?['A','B']:['A','B','C']);
assert.deepEqual(JSON.parse(requests[1].options.body).games_to_watch,expected);
assert.equal(JSON.parse(requests[1].options.body).connection_quality,2);
responses.shift()();await Promise.all([first,second]);
assert.deepEqual(server.games_to_watch,expected);assert.deepEqual(state.settings.games_to_watch,expected);
assert.equal(server.connection_quality,2);assert.equal(toasts.length,failed?1:0);
""".replace('__EDIT__', json.dumps(edit)).replace('__FAILED__', json.dumps(inventory_failure)))


def test_inventory_waits_for_earlier_save_and_rechecks_confirmed_games():
    run_inventory(r"""
state.campaigns={one:campaign('one',{game_name:'C'})};updateSettingsUI({games_to_watch:['A','B']});
const button=buttons()[0];let release;
responder=()=>new Promise(resolve=>{release=resolve;});
const first=saveSettings();await new Promise(resolve=>setImmediate(resolve));
const second=addInventoryGame('one',button);await new Promise(resolve=>setImmediate(resolve));
assert.equal(requests.length,1);
// The earlier save's authoritative response already contains C: no duplicate request.
const saved={games_to_watch:['B','A','C']};updateSettingsUI(saved);
release({ok:true,json:async()=>({success:true,settings:saved})});
await Promise.all([first,second]);
assert.equal(requests.length,1);assert.deepEqual(state.settings.games_to_watch,['B','A','C']);
assert.equal(buttons().length,0);
""")


def test_link_badge_is_separate_from_actions_at_overview_top_right():
    run_inventory(r"""
state.campaigns={one:campaign('one',{linked:false})};renderInventory();
const overview=document.querySelectorAll('.campaign-overview')[0];
const badge=document.querySelectorAll('.campaign-badge')[0];
const actions=document.querySelectorAll('.campaign-actions')[0];
assert.equal(badge.parentElement.parentElement,overview);assert.equal(actions.contains(badge),false);
assert.equal(document.querySelectorAll('.link-account-btn').length,1);
""")


def test_campaign_metadata_appears_once_and_disclosure_remains_accessible():
    run_inventory(r"""
state.campaigns={one:campaign()};renderInventory();
assert.equal(walk(grid).filter(node=>node._text==='Quadra Paintjobs').length,1);
assert.equal(document.querySelectorAll('.campaign-date-range').length,1);
assert.equal(document.querySelectorAll('.campaign-timing').length,0);
assert.equal(document.querySelectorAll('.drop-item-header').length,0);
assert.equal(document.querySelectorAll('.campaign-name-link')[0].attrs.href,'https://www.twitch.tv/drops/campaigns');
assert.equal(toggle('one').getAttribute('aria-label'),'Cyberpunk 2077 — Quadra Paintjobs');
assert.ok(toggle('one').parentElement.contains(document.querySelectorAll('.campaign-badge')[0]));
assert.equal(content('one').hidden,true);toggle('one').events.click();assert.equal(content('one').hidden,false);
state.campaigns.one.drops[0].name='A distinct reward';renderInventory();
assert.equal(document.querySelectorAll('.drop-item-header').length,1);
assert.ok(grid.textContent.includes('A distinct reward'));
""")



def test_campaign_and_link_account_focus_survive_progress_and_link_changes():
    run_inventory(r"""
state.campaigns={one:campaign('one',{linked:false})};renderInventory();
const campaignLink=()=>document.getElementById('inventory-campaign-one');
const accountLink=()=>document.getElementById('inventory-link-one');
campaignLink().focus();state.campaigns.one.drops[0].current_minutes=11;renderInventory();
assert.equal(document.activeElement,campaignLink());
accountLink().focus();renderInventory();assert.equal(document.activeElement,accountLink());
state.campaigns.one.linked=true;renderInventory();assert.equal(document.activeElement,toggle('one'));
""")


def test_whole_overview_toggles_card_but_links_and_actions_do_not():
    run_inventory(r"""
state.campaigns={one:campaign('one',{linked:false})};renderInventory();
const overview=document.querySelectorAll('.campaign-overview')[0];
const title=document.querySelectorAll('.campaign-game-name')[0];
overview.events.click({target:title});assert.equal(content('one').hidden,false);
assert.equal(toggle('one').getAttribute('aria-expanded'),'true');
for(const target of [document.getElementById('inventory-link-one'),document.querySelectorAll('.campaign-name-text')[0],toggle('one')]) {
 overview.events.click({target});assert.equal(content('one').hidden,false);
}
overview.events.click({target:document.querySelectorAll('.campaign-badge')[0]});assert.equal(content('one').hidden,false);
selectionText='14 Oct';overview.events.click({target:title});assert.equal(content('one').hidden,false);selectionText='';
overview.events.click({target:document.querySelectorAll('.campaign-date-range')[0]});assert.equal(content('one').hidden,true);
assert.equal(title.attrs.title,'Cyberpunk 2077');
assert.equal(document.querySelectorAll('.campaign-name-link')[0].attrs.title,'Quadra Paintjobs');
""")


def test_inventory_view_buttons_switch_and_persist_mode_once():
    run_inventory(r"""
const cards=document.getElementById('inventory-view-cards');const list=document.getElementById('inventory-view-list');
setInventoryViewMode(true);await gameWatchWrites.tail;
assert.equal(grid.classList['list-view'],true);
assert.equal(list.getAttribute('aria-pressed'),'true');assert.equal(cards.getAttribute('aria-pressed'),'false');
assert.equal(requests.length,1);assert.equal(JSON.parse(requests[0].options.body).inventory_list_view,true);
setInventoryViewMode(true);await gameWatchWrites.tail;assert.equal(requests.length,1);
setInventoryViewMode(false);await gameWatchWrites.tail;
assert.equal(grid.classList['list-view'],false);assert.equal(cards.getAttribute('aria-pressed'),'true');
assert.equal(JSON.parse(requests[1].options.body).inventory_list_view,false);
""")


def test_card_grid_keeps_columns_stable_and_titles_single_line():
    css = (ROOT / 'web/static/styles.css').read_text(encoding='utf-8')
    html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
    grid_rule = css.split('.inventory-grid {', 1)[1].split('}', 1)[0]
    assert 'column-width' not in grid_rule and '--inventory-card-min: 350px' in grid_rule
    assert 'display: flex' in grid_rule and 'align-items: flex-start' in grid_rule
    column_rule = css.split('.inventory-column {', 1)[1].split('}', 1)[0]
    assert 'flex-direction: column' in column_rule and 'min-width: 0' in column_rule
    list_rule = css.split('.inventory-grid.list-view {', 1)[1].split('}', 1)[0]
    assert 'align-items: stretch' in list_rule
    assert '.campaign-game-name, .campaign-name-text { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }' in css
    assert 'id="inventory-list-view"' not in html
    assert 'id="inventory-view-cards"' in html and 'id="inventory-view-list"' in html


def test_campaign_actions_stack_add_above_link_account():
    css = (ROOT / 'web/static/styles.css').read_text(encoding='utf-8')
    actions_rule = css.split('.campaign-actions {', 1)[1].split('}', 1)[0]
    assert 'display: flex' in actions_rule
    assert 'flex-direction: column' in actions_rule
    assert 'align-items: stretch' in actions_rule
    assert 'gap: 6px' in actions_rule
    run_inventory(r"""
state.settings.allow_unlinked_campaigns=true;
state.campaigns={one:campaign('one',{linked:false})};
renderInventory();
const actions=document.querySelectorAll('.campaign-actions')[0];
assert.deepEqual(actions.children.map(node=>node.className),['inventory-add-game','link-account-btn']);
""")


def test_inventory_action_columns_are_bounded_and_labels_wrap():
    css = (ROOT / 'web/static/styles.css').read_text(encoding='utf-8')
    overview_rule = css.split('.campaign-overview {', 1)[1].split('}', 1)[0]
    assert 'grid-template-columns: minmax(0, 1fr) 128px;' in overview_rule
    assert 'max-content' not in overview_rule
    action_item_rule = css.split('.campaign-actions > button, .campaign-actions > a {', 1)[1].split('}', 1)[0]
    assert 'white-space: normal' in action_item_rule
    assert 'overflow-wrap: anywhere' in action_item_rule
    assert 'nowrap' not in action_item_rule
    list_rule = css.split('.inventory-grid.list-view .campaign-overview {', 1)[1].split('}', 1)[0]
    assert 'grid-template-columns: minmax(0, 1fr) auto 180px;' in list_rule
    assert 'max-content' not in list_rule
    compact = css.split('@media (max-width: 900px) {', 1)[1].split('\n}\n', 1)[0]
    assert 'grid-template-columns: minmax(0, 1fr) 128px;' in compact
    assert 'max-content' not in compact


def test_view_button_before_settings_load_applies_without_saving_defaults():
    run_inventory(r"""
state.settings={};setInventoryViewMode(true);await gameWatchWrites.tail;
assert.equal(grid.classList['list-view'],true);assert.equal(requests.length,0);
""")


def test_narrow_cards_keep_badge_top_right_and_allow_two_line_names():
    css = (ROOT / 'web/static/styles.css').read_text(encoding='utf-8')
    narrow = css.split('@media (max-width: 480px) {\n    /* Narrow cards', 1)[1].split('\n}\n', 1)[0]
    assert 'grid-template-columns: minmax(0, 1fr) 104px' in narrow
    assert 'max-content' not in narrow
    assert 'grid-template-rows: minmax(84px, auto) minmax(96px, auto)' in narrow
    assert 'display: contents' not in narrow  # badge and arrow stay together top-right
    assert 'white-space: normal' in narrow.split('.campaign-badge {', 1)[1].split('}', 1)[0]
    assert '-webkit-line-clamp: 2' in narrow


def test_cards_fill_fixed_columns_so_opening_one_never_moves_others():
    run_inventory(r"""
state.campaigns=Object.fromEntries(['a','b','c','d','e'].map(id=>[id,campaign(id)]));
grid.clientWidth=1240;renderInventory();
const columns=()=>grid.children;const ids=column=>column.children.map(card=>card.children[0].children[0].children[1].children[1].id);
assert.equal(columns().length,3);assert.equal(grid.dataset.columns,'3');
const before=columns().map(ids);
assert.deepEqual(before.map(column=>column.length),[2,2,1]);assert.deepEqual(before,[['inventory-campaign-a','inventory-campaign-d'],['inventory-campaign-b','inventory-campaign-e'],['inventory-campaign-c']]);
toggle('a').events.click();renderInventory();
assert.deepEqual(columns().map(ids),before);assert.equal(content('a').hidden,false);
grid.clientWidth=700;applyInventoryViewMode(false);assert.equal(columns().length,1);
grid.clientWidth=1240;applyInventoryViewMode(true);assert.equal(columns().length,1);
applyInventoryViewMode(false);assert.equal(columns().length,3);
""")


def test_filter_bar_groups_chips_under_translated_headings():
    html = (ROOT / 'web/index.html').read_text(encoding='utf-8')
    bar = html[html.index('<div class="inventory-filters">'):html.index('<div class="inventory-grid"')]
    assert bar.index('id="inventory-game-search"') < bar.index('class="filter-checkboxes"')
    for heading, ids in (('filter-status-heading', ['filter-active', 'filter-upcoming', 'filter-expired', 'filter-finished']),
                         ('filter-rewards-heading', ['filter-benefit-item', 'filter-benefit-badge', 'filter-benefit-emote', 'filter-benefit-other'])):
        group = bar.split(f'aria-labelledby="{heading}"', 1)[1].split('</div>', 1)[0]
        assert all(f'id="{control}"' in group for control in ids)
    assert 'filter-separator' not in bar
    css = (ROOT / 'web/static/styles.css').read_text(encoding='utf-8')
    # Chips keep the native checkbox focusable and only restyle the Inventory bar.
    assert '.inventory-filters .filter-checkbox:has(input:focus-visible)' in css
    assert 'opacity: 0;' in css.split('.inventory-filters .filter-checkbox input[type="checkbox"] {', 1)[1].split('}', 1)[0]
    assert css.index('@supports selector(:has(*))') < css.index('.inventory-filters .filter-checkbox input[type="checkbox"] {')
    assert 'content: "✓" / "";' in css
    # The Mining list action row gains a Reload button and must wrap on phones.
    assert 'flex-wrap: wrap;' in css.split('.filter-actions {', 1)[1].split('}', 1)[0]
    for path in (ROOT / 'lang').glob('*.json'):
        filters = json.loads(path.read_text(encoding='utf-8'))['gui']['inventory']['filters']
        assert filters['status_heading'].strip() and filters['rewards_heading'].strip(), path


GROUP_SETUP = r"""
state.settings.inventory_group_by_game=true;
const groupToggle=()=>document.getElementById('inventory-group-toggle-123');
const groupItems=()=>document.getElementById('inventory-group-items-123');
"""


def test_group_only_counts_campaigns_with_known_link_status_and_keeps_open_rewards_mineable():
    run_inventory(GROUP_SETUP + r"""
const game_id='123';
const groupAdd=()=>document.getElementById('inventory-group-add-123');
const groupLink=()=>document.getElementById('inventory-group-link-123');
state.campaigns={one:campaign('one',{game_id,linked:null}),two:campaign('two',{game_id,linked:null})};
renderInventory();
assert.equal(document.querySelectorAll('.campaign-badge').length,0);
assert.equal(document.querySelectorAll('.link-account-btn').length,0);
assert.ok(groupAdd());
state.campaigns.two.linked=false;
state.campaigns.two.link_url='https://example.test/regular';
renderInventory();
assert.equal(groupToggle().parentElement.children[0].textContent,'Not linked');
assert.equal(groupLink().attrs.href,'https://example.test/regular');
assert.ok(groupAdd(),'an open reward is eligible even when a regular campaign is unlinked');
state.campaigns.three=campaign('three',{game_id,linked:true});
renderInventory();
assert.equal(groupToggle().parentElement.children[0].textContent,'Not linked (1/2)');
state.campaigns.two.linked=null;
renderInventory();
assert.equal(groupToggle().parentElement.children[0].textContent,'Linked');
assert.equal(groupLink(),null);
delete state.campaigns.three;
inventoryWatchSavePending=true;inventoryWatchPendingGame=state.campaigns.one.game_name;
state.settings.games_to_watch.push(inventoryWatchPendingGame);
renderInventory();
assert.equal(groupAdd().textContent,'Adding');assert.equal(groupAdd().disabled,true);
""")


def test_group_card_summarizes_link_state_and_keeps_expansion():
    run_inventory(GROUP_SETUP + r"""
state.campaigns={one:campaign('one',{game_id:'123',linked:false,link_url:'https://example.test/one'}),
 other:campaign('other',{game_id:'456',game_name:'Other Game'}),
 two:campaign('two',{game_id:'123',ends_at:'2026-11-01T00:00:00Z'}),
 three:campaign('three',{game_id:'123',linked:false,link_url:'https://example.test/three',active:false,upcoming:true})};
renderInventory();
const columns=grid.children;
assert.equal(columns.flatMap(column=>column.children).length,2,'one group card and one single card');
assert.ok(columns[0].children[0].className.includes('campaign-group'),'game order follows the first campaign');
assert.ok(toggle('other'),'a single campaign keeps the normal card');
const header=groupToggle().parentElement.parentElement;
assert.equal(document.querySelectorAll('.campaign-group-count')[0].textContent,'3 campaigns');
assert.equal(header.children[1].textContent.startsWith('Active: 2 · Upcoming: 1'),true);
assert.equal(header.children[1].children[1].attrs.datetime,'2026-11-01T00:00:00.000Z','soonest active end');
assert.equal(groupToggle().parentElement.children[0].textContent,'Not linked (2/3)');
assert.equal(document.getElementById('inventory-group-link-123').attrs.href,'https://example.test/one');
assert.equal(groupItems().hidden,true);assert.equal(groupToggle().getAttribute('aria-expanded'),'false');
assert.equal(groupToggle().getAttribute('aria-controls'),'inventory-group-items-123');
groupToggle().click();assert.equal(groupItems().hidden,false);
state.campaigns.one.drops[0].current_minutes=20;renderInventory();
assert.equal(groupItems().hidden,false);assert.equal(groupToggle().getAttribute('aria-expanded'),'true');
for(const id of ['one','two','three'])assert.ok(groupItems().contains(toggle(id)));
state.campaigns.one.linked=true;state.campaigns.three.linked=true;renderInventory();
assert.equal(groupToggle().parentElement.children[0].textContent,'Linked');
assert.equal(document.getElementById('inventory-group-link-123'),null);
""")


def test_open_or_focused_campaign_opens_its_new_group():
    run_inventory(GROUP_SETUP + r"""
state.campaigns={one:campaign('one',{game_id:'123'})};renderInventory();
toggle('one').focus();
state.campaigns.two=campaign('two',{game_id:'123'});renderInventory();
assert.equal(groupItems().hidden,false,'the focused campaign stays visible');
assert.equal(document.activeElement,toggle('one'));
groupToggle().focus();groupToggle().click();assert.equal(groupItems().hidden,true);
renderInventory();assert.equal(groupItems().hidden,true,'a collapsed group stays collapsed');
assert.equal(document.activeElement,groupToggle());
""")


def test_explicitly_collapsed_group_stays_closed_through_updates():
    run_inventory(GROUP_SETUP + r"""
state.campaigns={one:campaign('one',{game_id:'123'})};renderInventory();
toggle('one').click();
state.campaigns.two=campaign('two',{game_id:'123'});renderInventory();
assert.equal(groupItems().hidden,false,'the open campaign reveals its new group');
groupToggle().focus();groupToggle().click();assert.equal(groupToggle().getAttribute('aria-expanded'),'false');
state.campaigns.one.drops[0].current_minutes=11;renderInventory();
assert.equal(groupItems().hidden,true,'progress updates keep the group closed');
assert.equal(groupToggle().getAttribute('aria-expanded'),'false');
state.campaigns={...state.campaigns,three:campaign('three',{game_id:'123'})};renderInventory();
assert.equal(groupItems().hidden,true,'batch updates keep the group closed');
groupToggle().click();
assert.equal(groupItems().hidden,false);assert.equal(content('one').hidden,false,'the open campaign is still open');
state.campaigns.one.drops[0].current_minutes=12;renderInventory();
assert.equal(groupItems().hidden,false,'a reopened group stays open');
""")


def test_group_link_focus_falls_back_to_group_toggle():
    run_inventory(GROUP_SETUP + r"""
state.campaigns={one:campaign('one',{game_id:'123',linked:false}),two:campaign('two',{game_id:'123',linked:false})};
renderInventory();
document.getElementById('inventory-group-link-123').focus();renderInventory();
assert.equal(document.activeElement,document.getElementById('inventory-group-link-123'));
state.campaigns.one.linked=true;state.campaigns.two.linked=true;renderInventory();
assert.equal(document.activeElement,groupToggle());
""")


def test_group_header_adds_game_to_mining_list():
    run_inventory(GROUP_SETUP + r"""
state.campaigns={one:campaign('one',{game_id:'123'}),two:campaign('two',{game_id:'123'})};renderInventory();
const add=document.getElementById('inventory-group-add-123');
assert.equal(add.textContent,'Add to Games to Watch');add.focus();
await addInventoryGame('one',add);
assert.deepEqual(JSON.parse(requests[0].options.body),{games_to_watch:['First','Manual','Cyberpunk 2077']});
assert.equal(document.getElementById('inventory-group-add-123'),null);
assert.equal(document.activeElement,groupToggle());assert.equal(groupItems().hidden,true);
""")



def test_group_header_and_nested_card_show_the_same_pending_add():
    run_inventory(GROUP_SETUP + r"""
state.campaigns={one:campaign('one',{game_id:'123'}),two:campaign('two',{game_id:'123'})};renderInventory();
groupToggle().focus();groupToggle().click();
const groupAdd=()=>document.getElementById('inventory-group-add-123');
const cardAdd=()=>document.getElementById('inventory-add-one');
let release;responder=()=>new Promise(resolve=>{release=resolve;});
groupAdd().focus();const pending=addInventoryGame('one',groupAdd());
await Promise.resolve();
assert.equal(groupAdd().textContent,'Adding');assert.equal(cardAdd().textContent,'Adding');
assert.equal(groupAdd().disabled,true);assert.equal(cardAdd().disabled,true);
release({ok:true,json:async()=>({success:true,settings:{games_to_watch:['First','Manual','Cyberpunk 2077']}})});
await pending;assert.equal(groupAdd(),null);assert.equal(cardAdd(),null);
""")


def test_focus_stays_with_its_game_when_a_group_shrinks_or_loses_a_campaign():
    run_inventory(GROUP_SETUP + r"""
// The Finished filter is off, so a finished campaign leaves the list.
campaignMatchesFilters=campaign=>!campaign.mining_finished;
const byId=id=>document.getElementById(id);
const openGroup=()=>{groupToggle().focus();groupToggle().click();};
const check=(name,ids,{prep=()=>{},focus,finish,expected})=>{
 expandedInventoryCampaigns.clear();expandedInventoryGroups.clear();collapsedInventoryGroups.clear();
 document.activeElement=document.body;
 state.campaigns=Object.fromEntries(ids.map(id=>[id,campaign(id,{game_id:'123',linked:false,link_url:`https://example.test/${id}`})]));
 state.campaigns.other=campaign('other',{game_id:'456',game_name:'Other Game'});
 renderInventory();prep();focus().focus();
 for(const id of finish)state.campaigns[id].mining_finished=true;
 renderInventory();
 assert.equal(document.activeElement,expected(),name);
};
// A group that shrinks to one card hands focus to that card's toggle.
check('group toggle',['one','two'],{focus:groupToggle,finish:['two'],expected:()=>toggle('one')});
check('group link',['one','two'],{focus:()=>byId('inventory-group-link-123'),finish:['two'],expected:()=>toggle('one')});
check('group link, first campaign gone',['one','two'],{focus:()=>byId('inventory-group-link-123'),finish:['one'],expected:()=>toggle('two')});
check('open group, open campaign',['one','two'],{prep:()=>{openGroup();toggle('one').click();},focus:groupToggle,finish:['two'],
 expected:()=>toggle('one')});
check('removed campaign toggle',['one','two'],{prep:openGroup,focus:()=>toggle('two'),finish:['two'],expected:()=>toggle('one')});
check('removed campaign link',['one','two'],{prep:openGroup,focus:()=>byId('inventory-link-two'),finish:['two'],expected:()=>toggle('one')});
// A group that keeps several campaigns keeps focus on its own toggle.
check('removed campaign, group remains',['one','two','three'],{prep:openGroup,focus:()=>toggle('three'),finish:['three'],
 expected:groupToggle});
// A game that leaves the list entirely does not pull focus to another game.
check('game gone',['one','two'],{focus:groupToggle,finish:['one','two'],expected:()=>document.body});
state.settings.inventory_group_by_game=false;
state.campaigns={one:campaign('one',{game_id:'123'}),two:campaign('two',{game_id:'123'})};renderInventory();
toggle('two').focus();state.campaigns.two.mining_finished=true;renderInventory();
assert.equal(document.activeElement,document.body,'ungrouped cards keep their existing focus behavior');
""")


def test_collapsed_group_stays_closed_when_inherited_focus_regroups():
    run_inventory(GROUP_SETUP + r"""
campaignMatchesFilters=campaign=>!campaign.mining_finished;
state.campaigns={one:campaign('one',{game_id:'123'}),two:campaign('two',{game_id:'123'})};renderInventory();
groupToggle().focus();groupToggle().click();groupToggle().click();assert.equal(groupItems().hidden,true);
state.campaigns.two.mining_finished=true;renderInventory();
assert.equal(document.activeElement,toggle('one'),'the remaining card inherits focus');
state.campaigns.three=campaign('three',{game_id:'123'});renderInventory();
assert.equal(groupItems().hidden,true,'a collapsed group stays closed when it forms again');
assert.equal(document.activeElement,groupToggle(),'focus falls back to the closed group toggle');
groupToggle().click();assert.equal(groupItems().hidden,false);
state.campaigns.three.drops[0].current_minutes=20;renderInventory();assert.equal(groupItems().hidden,false);
""")


def test_group_add_keeps_focus_with_its_game_when_the_group_shrinks_during_save():
    run_inventory(GROUP_SETUP + r"""
campaignMatchesFilters=campaign=>!campaign.mining_finished;
let run=0;
const addWhileFinishing=async(finish,moveFocus=()=>{})=>{
 // A new game each run, so every add is a real change to the Mining list.
 const game=`Game ${++run}`;requests.length=0;
 expandedInventoryGroups.clear();collapsedInventoryGroups.clear();document.activeElement=document.body;
 state.campaigns={one:campaign('one',{game_id:'123',game_name:game}),two:campaign('two',{game_id:'123',game_name:game}),
  other:campaign('other',{game_id:'456',game_name:'Other Game',linked:false})};
 renderInventory();
 const add=document.getElementById('inventory-group-add-123');add.focus();
 let release;responder=()=>new Promise(resolve=>{release=resolve;});
 const pending=addInventoryGame('one',add);await Promise.resolve();
 // Chrome drops focus from the disabled button while the save is pending.
 document.activeElement=document.body;moveFocus();
 state.campaigns[finish].mining_finished=true;renderInventory();
 release({ok:true,json:async()=>({success:true,settings:{games_to_watch:[...state.settings.games_to_watch,game]}})});
 await pending;assert.equal(requests.length,1);
};
await addWhileFinishing('two');assert.equal(document.activeElement,toggle('one'));
await addWhileFinishing('one');assert.equal(document.activeElement,toggle('two'));
await addWhileFinishing('two',()=>toggle('other').focus());
assert.equal(document.activeElement,toggle('other'),'focus the user moved elsewhere stays there');
""")

def test_group_header_offers_and_shows_pending_add_for_unlinked_games_with_override():
    run_inventory(GROUP_SETUP + r"""
const ids=['one','two'];
state.campaigns=Object.fromEntries(ids.map(id=>[id,campaign(id,{game_id:'123',linked:false,link_url:`https://example.test/${id}`})]));
const groupAdd=()=>document.getElementById('inventory-group-add-123');
const cardAdd=()=>document.getElementById('inventory-add-one');
const groupLink=()=>document.getElementById('inventory-group-link-123');
renderInventory();assert.equal(groupAdd(),null);assert.ok(groupLink());
state.settings.allow_unlinked_campaigns=true;renderInventory();
// Same order and reserved labels as a normal card, which the shared styles rely on.
for(const [add,link] of [[groupAdd(),groupLink()],[cardAdd(),document.getElementById('inventory-link-one')]]){
 const actions=add.parentElement;
 assert.deepEqual(actions.children.map(child=>child.id),[add.id,link.id]);
 assert.equal(actions.getAttribute('data-add-label'),add.textContent);
 assert.equal(actions.getAttribute('data-link-label'),link.textContent);
}
let release;responder=()=>new Promise(resolve=>{release=resolve;});
const pending=addInventoryGame('one',groupAdd());await Promise.resolve();
renderInventory();
assert.equal(groupAdd().textContent,'Adding');assert.equal(cardAdd().textContent,'Adding');
release({ok:true,json:async()=>({success:true,settings:{games_to_watch:['First','Manual','Cyberpunk 2077']}})});
await pending;assert.equal(groupAdd(),null);assert.equal(cardAdd(),null);assert.ok(groupLink());
""")


def test_group_button_switches_and_persists_mode_once():
    run_inventory(r"""
const button=document.getElementById('inventory-group-by-game');
state.settings.inventory_group_by_game=false;
responder=async()=>({ok:true,json:async()=>({success:true,settings:JSON.parse(requests.at(-1).options.body)})});
state.campaigns={one:campaign('one',{game_id:'123'}),two:campaign('two',{game_id:'123'})};renderInventory();
assert.ok(toggle('one'));assert.equal(document.getElementById('inventory-group-toggle-123'),null);
await setInventoryGroupMode(true);
assert.equal(button.getAttribute('aria-pressed'),'true');
assert.ok(document.getElementById('inventory-group-toggle-123'));
assert.equal(requests.length,1);assert.deepEqual(JSON.parse(requests[0].options.body),{inventory_group_by_game:true});
await setInventoryGroupMode(true);assert.equal(requests.length,1);
await setInventoryGroupMode(false);
assert.equal(button.getAttribute('aria-pressed'),'false');
assert.deepEqual(JSON.parse(requests[1].options.body),{inventory_group_by_game:false});
assert.equal(document.getElementById('inventory-group-toggle-123'),null);
responder=async()=>({ok:true,json:async()=>({success:true,settings:state.settings})});
await saveSettings();
assert.equal('inventory_group_by_game' in JSON.parse(requests[2].options.body),false);
""")


def test_group_save_rolls_back_on_errors_and_does_not_replace_other_settings():
    run_inventory(r"""
const button=document.getElementById('inventory-group-by-game');
const snapshot=(value,rev)=>({games_to_watch:['Current'],inventory_group_by_game:value,
 inventory_group_by_game_revision:rev});
state.campaigns={one:campaign('one',{game_id:'123'}),two:campaign('two',{game_id:'123'})};
updateSettingsUI(snapshot(false,0),true);
assert.equal(button.disabled,false);
for(const response of [{ok:false},{ok:true,json:async()=>({success:false})},
 {ok:true,json:async()=>({success:true,settings:{}})},null]){
 responder=async()=>{if(!response) throw new Error('offline'); return response;};
 const save=setInventoryGroupMode(true);
 assert.equal(button.getAttribute('aria-pressed'),'true');
 assert.ok(document.getElementById('inventory-group-toggle-123'));
 await save;
 assert.equal(button.getAttribute('aria-pressed'),'false');
 assert.equal(document.getElementById('inventory-group-toggle-123'),null);
 assert.equal(state.settings.inventory_group_by_game,false);
}
assert.equal(toasts.length,4);
let release;
responder=()=>new Promise(resolve=>{release=resolve;});
const saving=setInventoryGroupMode(true);await Promise.resolve();
updateSettingsUI(snapshot(false,0),true);
assert.equal(button.getAttribute('aria-pressed'),'true','keep pending intent over an older broadcast');
release({ok:true,json:async()=>({success:true,settings:{...snapshot(true,1),games_to_watch:['Old']}})});
await saving;
assert.deepEqual(state.settings.games_to_watch,['Current']);
assert.equal(state.settings.inventory_group_by_game,true);
updateSettingsUI(snapshot(false,2),false);
updateSettingsUI(snapshot(false,0),true);
assert.equal(state.settings.inventory_group_by_game,true,'unrelated HTTP and stale broadcasts cannot overwrite');
const late=setInventoryGroupMode(false);await Promise.resolve();
updateSettingsUI(snapshot(true,3),true);
release({ok:true,json:async()=>({success:true,settings:snapshot(false,2)})});
await late;
assert.equal(button.getAttribute('aria-pressed'),'true');
assert.equal(state.settings.inventory_group_by_game_revision,3);
updateSettingsUI(snapshot(false,4),true);
assert.equal(button.getAttribute('aria-pressed'),'false','a newer reconnect wins');
""", with_settings=True)


def test_group_mode_queues_rapid_changes_and_rolls_back_to_last_success():
    run_inventory(r"""
const button=document.getElementById('inventory-group-by-game');
state.settings.inventory_group_by_game=false;
let release;
responder=()=>new Promise(resolve=>{release=resolve;});
const first=setInventoryGroupMode(true),second=setInventoryGroupMode(false);
await Promise.resolve();
assert.equal(requests.length,1);
assert.equal(button.getAttribute('aria-pressed'),'false');
release({ok:true,json:async()=>({success:true,settings:{inventory_group_by_game:true}})});
await first;
assert.equal(requests.length,2);
assert.equal(button.getAttribute('aria-pressed'),'false');
release({ok:false});await second;
assert.equal(button.getAttribute('aria-pressed'),'true');
assert.equal(toasts.length,1);
""")


def test_group_mode_does_not_save_a_local_mining_list_before_settings_load():
    run_inventory(r"""
gameWatchWrites.confirmed=null;
state.settings={games_to_watch:['Local only']};
applyInventoryViewMode(false);
assert.equal(document.getElementById('inventory-group-by-game').disabled,true);
await setInventoryGroupMode(true);
assert.equal(requests.length,0);
assert.equal(inventoryGroupingEnabled(),false);
""")


@pytest.mark.parametrize("local_edit", ["", "state.settings.games_to_watch=['New'];"])
def test_a_save_before_settings_load_sends_nothing_and_a_later_one_keeps_the_mining_list(local_edit):
    run_inventory(r"""
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const reportSettingsError=()=>{};
const saved=[...state.settings.games_to_watch,'Saved'];
gameWatchWrites.confirmed=null;gameWatchWrites.draft=null;state.settings={};
__EDIT__
await saveSettings();
assert.equal(requests.length,0);
state.settings={games_to_watch:saved};reconcileGameWatchSettings(state.settings);
const later=saveSettings();await tick();
assert.equal(requests.length,1);
assert.deepEqual(JSON.parse(requests[0].options.body).games_to_watch,saved);
""".replace("__EDIT__", local_edit))


def test_campaign_ignore_keeps_group_context_without_stealing_focus():
    run_inventory(r"""
state.settings.inventory_group_by_game=true;
const one=campaign('one',{game_id:'1',linked:null}), two=campaign('two',{game_id:'1',linked:false});
state.campaigns={one,two};
expandedInventoryGroups.add('1');
renderInventory();
const ignore=id=>document.getElementById('inventory-ignore-'+id);
const group=()=>document.getElementById('inventory-group-toggle-1');
assert.equal(document.querySelectorAll('.inventory-ignore-campaign').length,2);
assert.equal(document.getElementById('inventory-link-one'),null);
assert.ok(document.getElementById('inventory-link-two'));
let resolve;
responder=()=>new Promise(done=>{resolve=done});
ignore('one').focus();
const save=toggleCampaignIgnored('one',ignore('one'));
renderInventory();
assert.ok(ignore('one').disabled);
assert.equal(ignore('one').getAttribute('aria-busy'),'true');
await toggleCampaignIgnored('one',ignore('one'));
assert.equal(requests.length,1);
toggle('two').focus();
resolve({ok:true,json:async()=>({success:true,ignored_campaigns:['one']})});
await save;
assert.equal(document.activeElement,toggle('two'));
assert.equal(ignore('one').textContent,'Mine this campaign');
assert.equal(ignore('two').textContent,'Ignore campaign');
ignore('one').focus();
const undo=toggleCampaignIgnored('one',ignore('one'));
group().click();
group().focus();
resolve({ok:false});
await undo;
assert.equal(document.activeElement,group());
assert.equal(group().getAttribute('aria-expanded'),'false');
assert.equal(ignore('one').textContent,'Mine this campaign');
assert.equal(toasts.length,1);
""")
