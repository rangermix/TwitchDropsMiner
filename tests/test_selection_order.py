"""Selection order against a plain reference built from repeated stable sorts.

The generated cases use a fixed seed and small value pools, so ties are common.
"""

import random
from math import inf
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import MAX_INT
from src.config.reward_priority import RewardPriority
from src.models.channel import Channel, Stream
from src.models.game import Game
from src.services.channel_service import ChannelService
from tests.test_inventory_publish_batch import make_campaign, make_miner, publish


GAMES = {name: (number, name) for number, name in enumerate(("Alpha", "Beta", "Gamma", "Delta"), 1)}
# Special Events and IRL campaigns progress on an allowed channel whatever it streams.
SPECIAL = {"Events": (509663, "Events"), "IRL": (509672, "IRL")}
BENEFITS = ("BADGE", "EMOTE", "DIRECT_ENTITLEMENT")


def rank(order, name):
    """Position in the temporary dashboard order; unlisted games share the last place."""
    return order.index(name) if name in order else len(order)


def random_order(rng, names):
    return rng.sample(names, rng.randint(0, len(names))) if rng.random() < 0.6 else []


def any_case(rng, names):
    """Saved game names match whatever their letter case."""
    return [rng.choice((name, name.lower(), name.upper())) for name in names]


def mutate(rng, wanted, games):
    """Change the wanted list in place, as a running miner may see it happen."""
    action = rng.choice(("reverse", "drop", "add"))
    if action == "reverse":
        wanted.reverse()
    elif action == "drop" and wanted:
        wanted.pop(rng.randrange(len(wanted)))
    elif missing := [game for game in games if game not in wanted]:
        wanted.insert(rng.randint(0, len(wanted)), rng.choice(missing))


@pytest.mark.asyncio
async def test_published_inventory_order():
    rng = random.Random(1)
    miner = make_miner()
    for case in range(60):
        miner.twitch.settings.allow_unlinked_campaigns = rng.random() < 0.2
        specs = []
        for index in range(rng.randint(2, 10)):
            starts = rng.choice((-2, -1, 1, 3))
            ends = rng.choice([end for end in (-0.5, 3, 4) if end > starts])
            spec = SimpleNamespace(
                id=f"{case}-{index}", starts=starts, ends=ends,
                valid=rng.random() < 0.9, linked=rng.random() < 0.6,
                benefit=rng.choice(("BADGE", "DIRECT_ENTITLEMENT", "DIRECT_ENTITLEMENT")),
            )
            spec.active = spec.valid and starts < 0 < ends
            spec.upcoming = spec.valid and starts > 0
            spec.eligible = (
                spec.linked or spec.benefit == "BADGE"
                or miner.twitch.settings.allow_unlinked_campaigns
            )
            specs.append(spec)
        campaigns = [
            make_campaign(
                miner.twitch, spec.id, starts=spec.starts, ends=spec.ends, linked=spec.linked,
                benefits=(spec.benefit,), status="ACTIVE" if spec.valid else "EXPIRED",
            )
            for spec in specs
        ]

        await publish(miner, campaigns)

        expected = list(specs)
        expected.sort(key=lambda s: s.active, reverse=True)
        expected.sort(key=lambda s: s.starts if s.upcoming else s.ends)
        expected.sort(key=lambda s: s.eligible, reverse=True)
        assert [c.id for c in miner.twitch.inventory] == [s.id for s in expected], case


def make_channel(twitch, channel_id, game, *, viewers=5, drops_enabled=True, acl_based=False,
                 banned=False):
    channel = Channel(twitch, id=channel_id, login=f"channel{channel_id}", acl_based=acl_based)
    if game is not None:
        channel._stream = Stream(
            channel, id=channel_id, viewers=viewers, title="Live",
            game={"id": str(game[0]), "name": game[1]},
        )
        channel._stream.drops_enabled = drops_enabled
    channel._banned = banned
    return channel


def active_campaign_case(rng, miner, case):
    """Several campaigns that compete for one channel streaming Alpha."""
    twitch = miner.twitch
    games = {**GAMES, **SPECIAL}
    priority = rng.sample(RewardPriority.TYPES, 4) if rng.random() < 0.5 else []
    selected = rng.sample(sorted(games), rng.randint(0, 3))
    order = random_order(rng, sorted(games))
    twitch.settings.reward_priority = priority
    twitch.settings.games_to_watch = any_case(rng, selected)
    twitch.game_order.set(order)
    channel = make_channel(twitch, 7, GAMES["Alpha"])
    twitch.watching_channel.set(channel)

    specs = []
    for index in range(rng.randint(1, 8)):
        name = rng.choice(("Alpha", "Alpha", "Beta", "Events", "IRL"))
        spec = SimpleNamespace(
            id=f"{case}-{index}", name=name, ends=rng.choice((3, 4)),
            minutes=tuple(rng.choice((30, 60)) for _ in range(rng.randint(1, 2))),
            earnable=name != "Beta",  # the channel streams another game and Beta has no ACL
        )
        spec.benefits = tuple(rng.choice(BENEFITS) for _ in spec.minutes)
        specs.append(spec)
    twitch.inventory = [
        make_campaign(
            twitch, spec.id, game=games[spec.name], ends=spec.ends, minutes=spec.minutes,
            benefits=spec.benefits, acl=(7,) if spec.name in SPECIAL else (),
        )
        for spec in specs
    ]
    game_objects = {campaign.game.name: campaign.game for campaign in twitch.inventory}
    wanted = rng.sample(list(game_objects.values()), rng.randint(1, len(game_objects)))
    twitch.wanted_games = wanted

    def expected():
        names = [game.name for game in wanted]
        best = [s for s in specs if s.name in names and s.earnable]
        best.sort(key=lambda s: max(s.minutes))
        if priority:
            best.sort(key=lambda s: names.index(s.name))
            best.sort(key=lambda s: s.ends)
            best.sort(key=lambda s: min(priority.index(benefit) for benefit in s.benefits))
            best.sort(key=lambda s: s.name not in selected)
        if order:
            best.sort(key=lambda s: rank(order, s.name))
        return best[0].id if best else None

    return expected, wanted, list(game_objects.values())


@pytest.mark.asyncio
async def test_active_campaign_order():
    rng = random.Random(2)
    miner = make_miner()
    for case in range(200):
        expected, wanted, games = active_campaign_case(rng, miner, case)
        for _ in range(3):
            chosen = miner.service.get_active_campaign()
            assert (chosen.id if chosen else None) == expected(), case
            mutate(rng, wanted, games)


async def follow(miner, service, channels, followed):
    """Load the follow list the way discovery does; every channel is already tracked."""
    miner.twitch.gql_request = AsyncMock(return_value={"data": {"currentUser": {
        "followedLiveUsers": {"edges": [
            {"node": {"id": str(channel_id), "login": f"channel{channel_id}"}}
            for channel_id in followed
        ]},
    }}})
    await service.get_followed_live_channels({channel.id for channel in channels})


def earns(campaign, channel):
    """Whether the channel counts for this (active, linked) campaign at all."""
    if channel.game is None or (campaign.acl and channel.id not in campaign.acl):
        return False
    return campaign.game == channel.game or (campaign.game in SPECIAL and bool(campaign.acl))


def channel_reference(specs, campaigns, names, rules):
    def progressing(s):
        """Wanted campaigns that advance while this channel is watched."""
        if s.banned:
            return []
        return [
            c for c in campaigns
            if c.game in names and earns(c, s) and (c.game in SPECIAL or s.drops_enabled)
        ]

    def priority(s):
        game_index = names.index(s.game) if s.game in names else MAX_INT
        usable = progressing(s)
        saved = [c for c in usable if c.game in rules.selected]
        # Without the saved-list restriction, channels for saved games still come first.
        tier = 1 if rules.fallback and not saved else 0
        if rules.reward:
            reward, deadline = min(
                ((min(map(rules.reward.index, c.benefits)), c.ends) for c in saved or usable),
                default=(4, inf),
            )
            key = (tier, reward, deadline, game_index)
        else:
            key = (tier, game_index)
        if rules.order:
            manual = min((rank(rules.order, c.game) for c in usable), default=len(rules.order))
            key = (manual, *key)
        return key

    def viewers(s):
        return s.viewers if s.game else -1  # offline channels have no viewer count

    best = list(specs)
    if rules.small:
        best.sort(key=lambda s: (s.game is None, viewers(s)))
    else:
        best.sort(key=viewers, reverse=True)
    best.sort(key=lambda s: not s.acl_based)
    best.sort(key=priority)
    if rules.prefer:
        # Followed first, only among channels that offer the same drops at the same priority.
        ties = {}
        for index, s in enumerate(best):
            if drops := frozenset(c.id for c in progressing(s)):
                ties.setdefault((priority(s), s.acl_based, drops), []).append(index)
        for positions in ties.values():
            ranked = sorted((best[i] for i in positions), key=lambda s: not s.followed)
            for index, s in zip(positions, ranked, strict=True):
                best[index] = s
    return [s.id for s in best]


@pytest.mark.asyncio
async def test_channel_selection_order():
    rng = random.Random(3)
    miner = make_miner()
    twitch = miner.twitch
    every_game = {**GAMES, **SPECIAL}
    games = [Game({"id": str(number), "name": name}) for number, name in every_game.values()]
    service = ChannelService(twitch)

    for case in range(300):
        rules = SimpleNamespace(
            small=rng.random() < 0.4, prefer=rng.random() < 0.6, fallback=rng.random() < 0.3,
            reward=rng.sample(RewardPriority.TYPES, 4) if rng.random() < 0.5 else [],
            order=random_order(rng, sorted(every_game)),
            selected=rng.sample(sorted(every_game), rng.randint(0, 3)),
        )
        twitch.settings.prefer_small_streamers = rules.small
        twitch.settings.prefer_followed_channels = rules.prefer
        twitch.settings.priority_list_only = not rules.fallback
        twitch.settings.reward_priority = rules.reward
        twitch.settings.games_to_watch = any_case(rng, rules.selected)
        twitch.game_order.set(rules.order)
        wanted = twitch.wanted_games = rng.sample(games, rng.randint(1, len(games)))
        specs = [
            SimpleNamespace(
                id=100 * case + index + 1,
                game=None if rng.random() < 0.15 else rng.choice(sorted(GAMES)),
                viewers=rng.choice((1, 5, 9)), drops_enabled=rng.random() < 0.8,
                acl_based=rng.random() < 0.3, banned=rng.random() < 0.1,
                followed=rng.random() < 0.4,
            )
            for index in range(rng.randint(2, 12))
        ]
        ids = [s.id for s in specs]
        campaigns = []
        for index in range(rng.randint(2, 8)):
            name = rng.choice(sorted(every_game))
            restricted = rng.random() < (0.9 if name in SPECIAL else 0.25)
            campaigns.append(SimpleNamespace(
                id=f"{case}-{index}", game=name, ends=rng.choice((1, 2)),
                benefits=tuple(rng.choice(BENEFITS) for _ in range(rng.randint(1, 2))),
                acl=tuple(rng.sample(ids, rng.randint(1, len(ids)))) if restricted else (),
            ))
        twitch.inventory = [
            make_campaign(
                twitch, c.id, game=every_game[c.game], ends=c.ends, acl=c.acl,
                minutes=(30,) * len(c.benefits), benefits=c.benefits,
            )
            for c in campaigns
        ]
        channels = [
            make_channel(
                twitch, s.id, GAMES.get(s.game), viewers=s.viewers,
                drops_enabled=s.drops_enabled, acl_based=s.acl_based, banned=s.banned,
            )
            for s in specs
        ]
        await follow(miner, service, channels, [s.id for s in specs if s.followed])

        for _ in range(3):
            names = [game.name for game in wanted]
            assert [c.id for c in service.order_for_selection(channels)] == channel_reference(
                specs, campaigns, names, rules
            ), case
            mutate(rng, wanted, games)
