"""Selection order against a plain reference built from repeated stable sorts.

The generated cases use a fixed seed and small value pools, so ties are common.
"""

import random
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import MAX_INT
from src.config.reward_priority import RewardPriority
from src.models.channel import Channel, Stream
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
            starts = rng.choice((-2, -1, 1, 2))
            ends = rng.choice((3, 4) if starts > 0 else (3, 4, -0.5))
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
    twitch.settings.games_to_watch = selected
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


def channel_reference(specs, names, order, small, prefer):
    def priority(s):
        game_index = names.index(s.game) if s.game in names else MAX_INT
        if not order:
            return (game_index,)
        progresses = s.game in names and s.drops_enabled and not s.banned
        return (rank(order, s.game) if progresses else len(order), game_index)

    def viewers(s):
        return s.viewers if s.game else -1  # offline channels have no viewer count

    best = list(specs)
    if small:
        best.sort(key=lambda s: (s.game is None, viewers(s)))
    else:
        best.sort(key=viewers, reverse=True)
    best.sort(key=lambda s: not s.acl_based)
    best.sort(key=priority)
    if prefer:
        # Followed first, only among channels that are otherwise interchangeable.
        ties = {}
        for index, s in enumerate(best):
            if s.game in names and s.drops_enabled and not s.banned:
                ties.setdefault((priority(s), s.acl_based, s.game), []).append(index)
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
    twitch.inventory = [
        make_campaign(twitch, name, game=game) for name, game in GAMES.items()
    ]
    games = [campaign.game for campaign in twitch.inventory]
    service = ChannelService(twitch)

    for case in range(200):
        small = twitch.settings.prefer_small_streamers = rng.random() < 0.4
        prefer = twitch.settings.prefer_followed_channels = rng.random() < 0.6
        order = random_order(rng, sorted(GAMES))
        twitch.game_order.set(order)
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
                specs, names, order, small, prefer
            ), case
            mutate(rng, wanted, games)
