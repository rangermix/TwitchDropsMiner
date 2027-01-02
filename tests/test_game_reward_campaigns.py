"""Game-specific Open Reward Campaigns: for any streamer of the game, or only for a named one."""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import src.models.channel as channel_module
from src.config import MAX_CHANNELS
from src.config.settings import default_settings
from src.exceptions import ExitRequest, GQLException
from src.models import RewardCampaign
from src.models.channel import Channel, Stream
from src.models.game import Game
from src.services.inventory_service import InventoryService
from src.websocket.pool import WebsocketPool
from tests.test_reward_campaigns import (
    CAMPAIGN_ID,
    EMPTY_PROGRESS,
    GROUP_ID,
    GTA,
    OTHER,
    _build,
    _channel,
    _data,
    _drop,
    _gql,
    _group,
    _iso,
    _loop_miner,
    _regular,
    _run_loop,
    _twitch,
)
from tests.test_watched_channel_recovery import LIVE, OFFLINE, _reloading_miner


ANY = "Watch 15 minutes of a streamer live in the Minecraft category to earn the Snow Storm reward!"
NAMED = "While supplies last! Watch 15 minutes of /Vegetta777 streaming Minecraft to earn the reward!"
USER = {"id": "7", "login": "vegetta777", "displayName": "VEGETTA777"}
THUMB = {"image1xURL": "https://static-cdn.jtvnw.net/reward.png"}


def _game_data(summary, campaign_id=CAMPAIGN_ID, *, thumb=THUMB, **group):
    entry = {**_group(**group)}
    entry["rewards"] = [{**entry["rewards"][0], "thumbnailImage": thumb}]
    return {**_data([entry], sitewide=False), "id": campaign_id, "summary": summary}


def _game_campaign(twitch, summary, channels=None):
    return RewardCampaign.from_reward_campaign(twitch, _game_data(summary), {}, "uid", channels=channels)


def _service(*catalog, users=(USER,)):
    """A service whose GQL also answers the login lookup; `lookups` records the logins asked for."""
    twitch, lookups, queries = _twitch(), [], []
    plain = _gql(EMPTY_PROGRESS, campaigns={"data": {"rewardCampaignsAvailableToUser": list(catalog)}})
    state = SimpleNamespace(users=users, lookups=lookups, queries=queries)

    async def request(op):
        if isinstance(op, list) or "RewardChannels" not in op["query"]:
            queries.append(op)
            return await plain(op)
        lookups.append(op["variables"]["logins"])
        if isinstance(state.users, BaseException):
            raise state.users
        return {"data": {"users": state.users if state.users is None else list(state.users)}}

    twitch.gql_request = request
    return InventoryService(twitch), state


@pytest.mark.parametrize(("text", "expected"), [
    (NAMED, ["vegetta777"]),
    ("/a_b, /ccc or /ddd. /CCC", ["a_b", "ccc", "ddd"]),
    ("Watch\u00a0/philza", ["philza"]),
    ("Watch \u201c/philza\u201d live", ["philza"]),
    ("Watch [/philza](https://twitch.tv/philza)", ["philza"]),
    ("Watch **/philza** or <b>/willyrex</b>", ["philza", "willyrex"]),
    ("(/philza) /philza's /philza!", ["philza"]),
    ("/" + "a" * 25, ["a" * 25]),
    ("/" + "a" * 26, []),
    (ANY, []),
    ("Animals/Aquariums/Zoos and/or 24/7 w/ friends", []),
    ("(Bedrock)/Java 100%/free $5+/month 30 /60 minutes /2026", []),
    ("/non-stop /config.json /r/minecraft <br/>", []),
    ("https://example.com/redeem twitch.tv/philza https://www.twitch.tv/drops/inventory", []),
    ("/caf\u00e9stream /\ud55c\uad6d <strong>15</strong>", []),
    ("", []), (None, []), (5, []),
])
def test_named_channels(text, expected):
    assert RewardCampaign.named_channels(text) == expected


def test_any_streamer_campaign_needs_a_drops_enabled_channel_of_the_game():
    twitch = _twitch()
    campaign = _game_campaign(twitch, ANY)
    assert not campaign.sitewide and not campaign.allowed_channels
    flagged, flagless = _channel(twitch, drops_enabled=True), _channel(twitch, channel_id=2)
    assert campaign.can_earn(flagged) and campaign.can_progress_on(flagged)
    assert not campaign.can_progress_on(flagless)
    assert not campaign.can_earn(_channel(twitch, OTHER, drops_enabled=True))


def test_named_campaign_is_earned_only_on_that_channel_without_the_drops_flag():
    twitch = _twitch()
    campaign = _game_campaign(twitch, NAMED, {"vegetta777": USER})
    named, = campaign.allowed_channels
    assert (named.id, named.acl_based, named.name) == (7, True, "VEGETTA777")
    streamer = _channel(twitch, channel_id=7)
    assert campaign.can_earn(streamer) and campaign.can_progress_on(streamer)
    assert not campaign.can_earn(_channel(twitch, drops_enabled=True, channel_id=8))
    assert not campaign.can_earn(_channel(twitch, OTHER, channel_id=7))


@pytest.mark.parametrize("summary", [
    NAMED, "Watch https://www.twitch.tv/philza for 15 minutes", "Watch 15 minutes on Twitch.TV/philza",
    "Watch /philza.Rewards go fast", "Watch /philza/ live", "Watch /philza-Minecraft", "Watch /12345 live",
    "Watch /ow live", "Watch @philza live", "Watch /caf\u00e9stream", "Watch /\ud55c\uad6d", None, 5, ["/philza"],
    "", "   ", "Watch / Vegetta777 live", "观看/Vegetta777 直播",
])
def test_campaign_whose_channel_is_unknown_is_never_opened_to_every_channel(summary):
    assert _game_campaign(_twitch(), summary) is None


@pytest.mark.parametrize("summary", [
    ANY, "Animals/Aquariums and/or 24/7 w/ friends", "<strong>Watch</strong> any streamer<br/>",
    "Watch any streamer. See https://example.com/redeem",
])
def test_campaign_that_names_no_channel_is_open_to_the_game(summary):
    campaign = _game_campaign(_twitch(), summary)
    assert campaign is not None and not campaign.allowed_channels


def test_sitewide_campaign_ignores_the_summary():
    twitch = _twitch()
    campaign = _build(data={**_data(), "summary": NAMED}, twitch=twitch)
    assert campaign.sitewide and not campaign.allowed_channels
    assert campaign.can_progress_on(_channel(twitch))


@pytest.mark.asyncio
async def test_both_kinds_load_next_to_a_sitewide_campaign():
    service, state = _service(_data(), _game_data(ANY, "any"), _game_data(NAMED, "named"))
    built = {c.id: c for c in await service.fetch_reward_campaigns()}
    assert list(built) == [CAMPAIGN_ID, "any", "named"]
    assert [c.id for c in built["named"].allowed_channels] == [7]
    assert state.lookups == [["vegetta777"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("catalog", [
    [_data()],
    [_game_data(ANY)],
    [_game_data(NAMED, subs=1)],
    [_game_data(NAMED, goal=0)],
    [{**_data(), "summary": NAMED}],
    [None, {"isSitewide": False, "summary": NAMED}, {"isSitewide": False, "summary": NAMED, "rewardGroups": [None]}],
])
async def test_no_lookup_without_a_named_watch_reward(catalog):
    service, state = _service(*catalog)
    await service.fetch_reward_campaigns()
    assert state.lookups == []


@pytest.mark.asyncio
async def test_a_resolved_name_is_remembered_until_the_cache_is_cleared():
    service, state = _service(_game_data(NAMED))
    assert len(await service.fetch_reward_campaigns()) == 1
    state.users = GQLException("down")
    assert len(await service.fetch_reward_campaigns()) == 1
    assert len(state.lookups) == 1
    service._reward_channels.clear()
    assert await service.fetch_reward_campaigns() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("users", [
    GQLException("down"), TimeoutError(), None, [None], [{**USER, "id": "x"}], [{**USER, "login": None}],
    [{**USER, "login": ["vegetta777"]}], [{**USER, "login": {}}],
    [{**USER, "login": "someoneelse"}],
])
async def test_an_unresolved_name_skips_only_that_campaign(users):
    service, _state = _service(_data(), _game_data(NAMED, "named"), users=users)
    assert [c.id for c in await service.fetch_reward_campaigns()] == [CAMPAIGN_ID]


@pytest.mark.asyncio
async def test_lookup_propagates_exit():
    service, _state = _service(_game_data(NAMED), users=ExitRequest())
    with pytest.raises(ExitRequest):
        await service.fetch_reward_campaigns()


@pytest.mark.asyncio
@pytest.mark.parametrize(("data", "asked"), [
    (_game_data(ANY, thumb=None), True), (_game_data(ANY), False), (_game_data(ANY, thumb=None, subs=1), False),
])
async def test_artwork_is_asked_only_for_a_watch_reward_without_an_image(data, asked):
    service, state = _service(data)
    await service.fetch_reward_campaigns()
    assert any("RewardCampaignArtwork" in str(op) for op in state.queries) is asked


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", [True, False])
async def test_watch_loop_polls_an_any_streamer_campaign_only_on_a_drops_enabled_channel(flag):
    twitch, _regular_campaign, _sitewide, ops = _loop_miner(flag)
    campaign = _game_campaign(twitch, ANY)
    twitch.inventory[:] = [campaign]
    twitch._campaigns = {campaign.id: campaign}
    await _run_loop(twitch)
    assert any("RewardCampaignProgress" in op.get("query", "") for op in ops) is flag
    assert _drop(campaign).real_current_minutes == (20 if flag else 0)
    assert _drop(campaign).extra_current_minutes == 0


# Channel discovery
def _live(channel_id, game=GTA):
    reply = deepcopy(LIVE)
    user = reply["data"]["user"]
    user["id"] = str(channel_id)
    user["broadcastSettings"]["game"] = {"id": game["id"], "name": game.get("displayName") or game["name"]}
    return reply


def _replies(stream, drops):
    async def request(op):
        if "channelID" not in op["variables"]:
            return deepcopy(stream)
        if isinstance(drops, BaseException):
            raise drops
        return {"data": {"channel": {"viewerDropCampaigns": drops}}}

    return request


def _miner(tmp_path, monkeypatch, *, streamer, campaigns, wanted=(GTA,), found=(2,), followed=False):
    """A miner that watches channel 1, which went offline, and rediscovers channels."""
    client, _watched = _reloading_miner(tmp_path, monkeypatch, discovered=[], stream_status=[])
    client.settings.mining_benefits = default_settings["mining_benefits"].copy()
    client.settings.prefer_followed_channels = followed
    client.wanted_games = [Game(game) for game in wanted]
    client.inventory = campaigns(client)
    client._campaigns = {campaign.id: campaign for campaign in client.inventory}
    client.drops_reply = []
    directories, status_ops = [], []

    async def request(op):
        ops = op if isinstance(op, list) else [op]
        replies = []
        for single in ops:
            if "FollowedLiveChannels" in single.get("query", ""):
                node = {"id": "7", "login": "vegetta777", "displayName": "VEGETTA777"}
                replies.append({"data": {"currentUser": {"id": "9", "followedLiveUsers": {"edges": [{"node": node}]}}}})
                continue
            if "channelID" in single.get("variables", {}):
                if isinstance(client.drops_reply, BaseException):
                    raise client.drops_reply
                replies.append({"data": {"channel": {"viewerDropCampaigns": client.drops_reply}}})
                continue
            if single.get("operationName") != Channel(client, id=1, login="x").stream_gql["operationName"]:
                replies.append({"data": {}})
                continue
            status_ops.append(single["variables"]["channel"])
            replies.append(deepcopy(streamer if single["variables"]["channel"] == "vegetta777" else OFFLINE))
        return replies if isinstance(op, list) else replies[0]

    async def live_streams(game, *, drops_enabled=True, **_):
        directories.append((game.name, drops_enabled))
        return [
            _channel(client, {"id": str(game.id), "name": game.name}, drops_enabled=True, channel_id=number)
            for number in found
        ]

    client.gql_request = request
    client.get_live_streams = live_streams
    return client, directories, status_ops


async def _select(client):
    try:
        await asyncio.wait_for(client._run(), 1)
    finally:
        if client._watching_task is not None:
            client._watching_task.cancel()


def _named(client):
    return _game_campaign(client, NAMED, {"vegetta777": USER})


@pytest.mark.asyncio
async def test_any_streamer_campaign_uses_only_the_drops_enabled_directory(tmp_path, monkeypatch):
    client, directories, _ops = _miner(
        tmp_path, monkeypatch, streamer=OFFLINE, campaigns=lambda c: [_game_campaign(c, ANY)])
    await _select(client)
    assert directories == [("Grand Theft Auto VI", True)]
    assert client.watching_channel.get_with_default(None).id == 2


@pytest.mark.asyncio
async def test_live_named_streamer_is_watched_first_with_one_status_operation(tmp_path, monkeypatch):
    client, directories, ops = _miner(
        tmp_path, monkeypatch, streamer=_live(7), campaigns=lambda c: [_game_campaign(c, ANY), _named(c)])
    await _select(client)
    assert client.watching_channel.get_with_default(None).id == 7
    assert directories == [("Grand Theft Auto VI", True)]
    assert ops.count("vegetta777") == 1


@pytest.mark.asyncio
async def test_offline_named_streamer_is_tracked_while_others_are_mined(tmp_path, monkeypatch):
    client, _directories, _ops = _miner(
        tmp_path, monkeypatch, streamer=OFFLINE, campaigns=lambda c: [_game_campaign(c, ANY), _named(c)])
    await _select(client)
    assert client.watching_channel.get_with_default(None).id == 2
    topics = {str(topic) for topic in client.websocket.add_topics.call_args.args[0]}
    assert {"video-playback-by-id.7", "broadcast-settings-update.7"} <= topics


@pytest.mark.asyncio
async def test_named_streamer_in_another_wanted_game_does_not_displace_its_drops_channels(tmp_path, monkeypatch):
    client, _directories, _ops = _miner(
        tmp_path, monkeypatch, streamer=_live(7, OTHER), wanted=(OTHER, GTA),
        campaigns=lambda c: [_regular(c, OTHER), _named(c)])
    await _select(client)
    assert client.channels[7].online and not client.channels[7].drops_enabled
    assert client.watching_channel.get_with_default(None).id == 2


@pytest.mark.asyncio
async def test_named_streamer_does_not_outrank_drops_channels_of_a_game_with_a_sitewide_reward(tmp_path, monkeypatch):
    client, _directories, _ops = _miner(
        tmp_path, monkeypatch, streamer=_live(7, OTHER), wanted=(OTHER, GTA),
        campaigns=lambda c: [
            _regular(c, OTHER), _build(data=_data([_group(categories=(OTHER,))]), twitch=c), _named(c),
        ])
    await _select(client)
    assert client.can_watch(client.channels[7])
    assert client.watching_channel.get_with_default(None).id == 2


@pytest.mark.asyncio
async def test_directory_confirms_drops_of_a_named_streamer(tmp_path, monkeypatch):
    streamer = _live(7, OTHER)
    client, _directories, _ops = _miner(
        tmp_path, monkeypatch, streamer=streamer, wanted=(OTHER, GTA), found=(7,),
        campaigns=lambda c: [_regular(c, OTHER), _named(c)])
    client.drops_reply = GQLException("down")
    broadcast = int(streamer["data"]["user"]["stream"]["id"])
    lookup = client.get_live_streams

    async def same_broadcast(game, **kwargs):
        channels = await lookup(game, **kwargs)
        channels[0]._stream.broadcast_id = broadcast
        return channels

    client.get_live_streams = same_broadcast
    await _select(client)
    assert client.channels[7].drops_enabled and client.channels[7].acl_based
    assert client.watching_channel.get_with_default(None).id == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("followed", [True, False])
async def test_named_streamer_is_still_mined_for_regular_drops(tmp_path, monkeypatch, followed):
    client, _directories, _ops = _miner(
        tmp_path, monkeypatch, streamer=_live(7, OTHER), wanted=(OTHER, GTA), found=(), followed=followed,
        campaigns=lambda c: [_regular(c, OTHER), _named(c)])
    client.drops_reply = [{"id": "regular"}]
    await _select(client)
    assert client.channels[7].drops_enabled
    new_broadcast = _live(7, OTHER)
    new_broadcast["data"]["user"]["stream"]["id"] = "987654"
    client.gql_request = _replies(new_broadcast, client.drops_reply)
    assert await client.channels[7].refresh_stream() and client.channels[7].drops_enabled
    assert client.watching_channel.get_with_default(None).id == 7


@pytest.mark.asyncio
@pytest.mark.parametrize("reward_first", [True, False])
async def test_a_streamer_of_a_regular_campaign_too_keeps_the_assumed_drops_flag(
    tmp_path, monkeypatch, reward_first,
):
    def campaigns(client):
        regular = _regular(client, GTA)
        regular.allowed_channels = [Channel(client, id=7, login="vegetta777", acl_based=True)]
        both = [_named(client), regular]
        return both if reward_first else both[::-1]

    client, _directories, _ops = _miner(tmp_path, monkeypatch, streamer=_live(7), campaigns=campaigns)
    await _select(client)
    assert client.channels[7].drops_enabled


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [GQLException("down"), TimeoutError(), KeyError("channel")])
async def test_failed_drops_check_keeps_the_named_streamer_online(error):
    twitch = _twitch()
    twitch.on_channel_update = lambda *_: None
    campaign = _named(twitch)
    named, = campaign.allowed_channels
    twitch.gql_request = _replies(_live(7), error)
    assert await named.refresh_stream()
    assert named.online and not named.drops_enabled and campaign.can_earn(named)
    named._stream.drops_enabled = True
    assert await named.refresh_stream() and named.drops_enabled
    # Same broadcast, other game: the flag was confirmed for the old game only.
    twitch.gql_request = _replies(_live(7, OTHER), error)
    assert await named.refresh_stream() and named.online and not named.drops_enabled


@pytest.mark.asyncio
async def test_drops_check_propagates_exit():
    named, = _named(twitch := _twitch()).allowed_channels
    twitch.gql_request = _replies(_live(7), ExitRequest())
    with pytest.raises(ExitRequest):
        await named.get_stream()


def test_a_goal_that_no_longer_fits_is_not_mined():
    data = {**_game_data(ANY, goal=15), "endsAt": _iso(timedelta(minutes=10))}
    campaign = RewardCampaign.from_reward_campaign(_twitch(), data, {}, "uid")
    assert list(campaign.timed_drops) == [GROUP_ID] and not campaign.mineable_drop_ids


@pytest.mark.asyncio
async def test_slow_drops_check_keeps_the_named_streamer_online(monkeypatch):
    monkeypatch.setattr(channel_module, "STREAM_CHECK_TIMEOUT", 0.4)
    twitch = _twitch()
    twitch.on_channel_update = lambda *_: None
    campaign = _named(twitch)
    named, = campaign.allowed_channels

    async def request(op):
        if "channelID" in op["variables"]:
            await asyncio.sleep(3600)  # GQLClient repeats "service timeout" without a cap
        return _live(7)

    twitch.gql_request = request
    await named.refresh_stream()
    assert named.online and campaign.can_earn(named)


@pytest.mark.asyncio
async def test_reload_after_the_named_reward_keeps_the_streamer_for_the_any_streamer_reward(tmp_path, monkeypatch):
    streamer = _live(7)
    client, directories, _ops = _miner(
        tmp_path, monkeypatch, streamer=streamer, found=(7,), campaigns=lambda c: [_game_campaign(c, ANY)])
    broadcast = int(streamer["data"]["user"]["stream"]["id"])
    lookup = client.get_live_streams

    async def same_broadcast(game, **kwargs):
        channels = await lookup(game, **kwargs)
        channels[0]._stream.broadcast_id = broadcast
        return channels

    client.get_live_streams = same_broadcast
    # The channel object of the finished named campaign is still the watched one.
    named, = _named(client).allowed_channels
    named.external_update(streamer["data"]["user"], [])
    client.watching_channel.set(named)
    await _select(client)
    watched = client.watching_channel.get_with_default(None)
    assert client.channels[7].drops_enabled and client.can_watch(client.channels[7])
    assert watched is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("new_broadcast", [False, True])
async def test_empty_drops_answer_keeps_a_flag_confirmed_for_the_same_broadcast(new_broadcast):
    """`AvailableDrops` lists regular campaigns only; the directory also confirms rewards."""
    twitch = _twitch()
    twitch.on_channel_update = lambda *_: None
    channel = _game_campaign(twitch, NAMED, {"vegetta777": USER}).allowed_channels[0]
    channel.external_update(_live(channel.id)["data"]["user"], [])
    channel._stream.drops_enabled = True  # CHANNELS_FETCH found this broadcast in the drops directory
    reply = _live(channel.id)
    reply["data"]["user"]["broadcastSettings"]["title"] = "New title"
    if new_broadcast:
        reply["data"]["user"]["stream"]["id"] = "987654"
    twitch.gql_request = _replies(reply, [])
    assert await channel.refresh_stream()
    assert channel.drops_enabled is not new_broadcast


@pytest.mark.asyncio
async def test_offline_named_streamer_and_watched_channel_survive_the_cap(tmp_path, monkeypatch):
    """Every directory returns up to 20 channels, so eleven wanted games fill the cap."""
    other = [{"id": str(100 + number), "name": f"Game {number}"} for number in range(11)]
    client, _directories, _ops = _miner(
        tmp_path, monkeypatch, streamer=OFFLINE, wanted=(*other, GTA),
        campaigns=lambda c: [*(_regular(c, game) for game in other), _named(c)])

    async def live_streams(game, **_):
        return [
            _channel(client, {"id": str(game.id), "name": game.name}, drops_enabled=True,
                     channel_id=game.id * 100 + number)
            for number in range(20)
        ]

    client.get_live_streams = live_streams
    await _select(client)
    assert len(client.channels) == MAX_CHANNELS and 7 in client.channels
    assert client.watching_channel.get_with_default(None).id in client.channels


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [MAX_CHANNELS, MAX_CHANNELS + 1])
async def test_named_streamers_cannot_exhaust_the_subscriptions(tmp_path, monkeypatch, count):
    def catalog(client):
        users = {f"creator{i}": {"id": str(i + 1000), "login": f"creator{i}"} for i in range(count)}
        return [_game_campaign(client, ANY), _game_campaign(client, " ".join(f"/{u}" for u in users), users)]

    client, _, _ = _miner(tmp_path, monkeypatch, streamer=OFFLINE, campaigns=catalog)
    pool = WebsocketPool(client)
    client.websocket.add_topics = pool.add_topics
    await _select(client)
    assert len(client.channels) == MAX_CHANNELS
    assert client.watching_channel.get_with_default(None).id == 2
    assert 2 in client.channels


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_cap_keeps_current_stream_and_best_eligible_choice(tmp_path, monkeypatch, manual):
    monkeypatch.setattr("src.core.client.MAX_CHANNELS", 2)
    client, _, _ = _miner(
        tmp_path, monkeypatch, streamer=_live(7), wanted=(OTHER, GTA),
        campaigns=lambda c: [_named(c), _regular(c, OTHER), _game_campaign(c, ANY)],
    )
    watched = Channel(client, id=7, login="vegetta777")
    watched.external_update(_live(7)["data"]["user"], [])
    client.watching_channel.set(watched)

    async def directory(game, **_):
        ids = [2] if game == Game(OTHER) else [3, 4]
        return [_channel(client, OTHER if i == 2 else GTA, drops_enabled=True, channel_id=i) for i in ids]

    client.get_live_streams = directory
    if manual:
        client.enter_manual_mode(_channel(client, GTA, drops_enabled=True, channel_id=4))
    await _select(client)
    expected = 4 if manual else 2
    assert set(client.channels) == {7, expected}
    assert client.watching_channel.get_with_default(None) is client.channels[expected]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["same", "game", "broadcast"])
async def test_directory_stream_becoming_named_keeps_only_matching_drops(change):
    twitch = _twitch()
    twitch.on_channel_update = lambda *_: None
    named, = _named(twitch).allowed_channels
    initial = _live(7, GTA)
    named.external_update(initial["data"]["user"], [])
    if change != "same":
        named._stream.drops_enabled = True
    watched = Channel(twitch, id=7, login="vegetta777")
    watched.external_update(initial["data"]["user"], [])
    updated = _live(7, OTHER if change == "game" else GTA)
    if change == "broadcast":
        updated["data"]["user"]["stream"]["id"] = "9999"
    twitch.gql_request = _replies(updated, [])
    assert await watched.refresh_stream()
    named.sync_stream_from(watched)
    assert named.drops_enabled is (change == "same")


@pytest.mark.asyncio
async def test_watched_directory_stream_cannot_carry_drops_to_another_game(tmp_path, monkeypatch):
    client, _, _ = _miner(
        tmp_path, monkeypatch, streamer=_live(7, OTHER), wanted=(OTHER, GTA),
        campaigns=lambda c: [_named(c), _regular(c, OTHER)],
    )
    watched = Channel(client, id=7, login="vegetta777")
    watched.external_update(_live(7, GTA)["data"]["user"], [])
    client.watching_channel.set(watched)
    await _select(client)
    assert client.channels[7].game == Game(OTHER)
    assert not client.can_watch(client.channels[7])
    assert client.watching_channel.get_with_default(None) is client.channels[2]
