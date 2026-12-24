"""PointsHistory: recording rules, bounds, account change, saving and damaged files."""

import itertools
import json
import logging

import pytest

from src.services import points_history as mod
from src.services.points_history import (
    CHANNELS_KEPT,
    KEEP_SECONDS,
    RECENT_SECONDS,
    PointsHistory,
    category,
)


def make(path=None, account=7, now=1000.0):
    history = PointsHistory(path)
    history.use_account(account)
    clock = {"wall": now, "mono": 0.0}
    history._now = lambda: clock["wall"]
    history._monotonic = lambda: clock["mono"]
    return history, clock


def test_samples_append_skip_unchanged_and_replace_within_five_minutes():
    h, clock = make()
    h.sample(1, "a", 100)
    h.sample(1, "a", 100)  # unchanged
    clock["wall"] += 1000
    h.sample(1, "a", 100)  # unchanged, long after: still no new sample
    assert h.channels[1]["samples"] == [[1000, 100]]
    clock["wall"] -= 1000
    clock["wall"] += 199  # 1199 is the last second of the slot 900..1199
    h.sample(1, "a", 150)  # updates the sample, keeps its time
    assert h.channels[1]["samples"] == [[1000, 150]]
    clock["wall"] += 1
    h.sample(1, "a", 160)  # next slot: appends
    assert h.channels[1]["samples"] == [[1000, 150], [1200, 160]]


@pytest.mark.parametrize("gap", [60, 240, 299, 301])
def test_a_steady_stream_of_changes_gives_one_sample_per_slot(gap):
    h, clock = make()
    start, balance = clock["wall"], 0
    while clock["wall"] - start < 4 * 3600:
        balance += 10
        h.sample(1, "a", balance)
        clock["wall"] += gap
    samples = h.channels[1]["samples"]
    slots = [t // mod.SAMPLE_MERGE_SECONDS for t, _ in samples]
    assert len(set(slots)) == len(slots) and slots == sorted(slots)
    if gap < mod.SAMPLE_MERGE_SECONDS:  # no slot with changes is skipped
        assert all(b - a == 1 for a, b in itertools.pairwise(slots))
    assert len(samples) > 20


def test_a_clock_set_back_merges_into_the_last_sample():
    h, clock = make(now=100_000.0)
    h.sample(1, "a", 100)
    clock["wall"] += 600
    h.sample(1, "a", 200)
    clock["wall"] = 100_060.0
    h.sample(1, "a", 300)
    assert h.channels[1]["samples"] == [[100_000, 100], [100_600, 300]]


def test_samples_older_than_a_day_keep_one_per_hour():
    now = 10 * 86400
    samples = [[t, t] for t in range(now - 3 * 86400, now + 1, 300)]
    thinned = PointsHistory._thin(samples, now)
    recent = [s for s in thinned if s[0] >= now - RECENT_SECONDS]
    assert recent == [s for s in samples if s[0] >= now - RECENT_SECONDS]
    old = [s for s in thinned if s[0] < now - RECENT_SECONDS]
    assert len({s[0] // 3600 for s in old}) == len(old) == 48
    assert all(s[0] % 3600 == 3300 for s in old)  # the last sample of each hour


def test_samples_older_than_30_days_are_dropped():
    now = 100 * 86400
    assert PointsHistory._thin([[0, 1], [now - KEEP_SECONDS - 1, 2], [now, 3]], now) == [[now, 3]]
    assert PointsHistory._thin([[now - KEEP_SECONDS, 2], [now, 3]], now) == [[now - KEEP_SECONDS, 2], [now, 3]]


def test_the_newest_sample_is_kept_however_old():
    now = 100 * 86400
    assert PointsHistory._thin([[now - 40 * 86400, 5]], now) == [[now - 40 * 86400, 5]]
    assert PointsHistory._thin([], now) == []


def test_a_sample_from_a_clock_set_ahead_does_not_cut_the_history():
    day = 86400
    real = 100 * day
    h, clock = make(now=real)
    h.sample(1, "a", 0)
    older = [[real - d * day, 100 - d] for d in range(40, 0, -1)]
    # a sample stamped 40 days ahead by a wrong clock, as a saved file can hold it
    h.channels[1]["samples"][:] = [*older, [real + 40 * day, 99]]
    h.sample(1, "a", 100)  # the clock is right again: merges into the newest sample
    assert h.channels[1]["samples"] == [*older[10:], [real + 40 * day, 100]]


def test_unsorted_samples_are_sorted_first():
    now = 10 * 86400
    assert PointsHistory._thin([[now, 2], [now - 7200, 1]], now) == [[now - 7200, 1], [now, 2]]


def test_since_is_set_once_and_survives_thinning(tmp_path):
    path = tmp_path / "h.json"
    h, clock = make(path, now=1_000_000.0)
    t0 = int(clock["wall"])
    for day in range(40):
        clock["wall"] = t0 + day * 86400
        h.sample(1, "a", day + 1)
    assert h.channels[1]["since"] == t0
    assert h.channels[1]["samples"][0][0] > t0  # the first sample is thinned away, since stays
    h.save({"a"}, force=True)
    assert json.loads(path.read_text())["channels"]["1"]["since"] == t0
    assert PointsHistory(path).channels[1]["since"] == t0


@pytest.mark.parametrize("since", [None, "x", -1, True, 1.5])
def test_an_old_file_without_a_valid_since_has_no_since(tmp_path, since):
    path = tmp_path / "h.json"
    entry = {**GOOD} if since is None else {**GOOD, "since": since}
    path.write_text(json.dumps({"version": 1, "user_id": 7, "channels": {"1": entry}}), encoding="utf8")
    h = PointsHistory(path)
    assert "since" not in h.channels[1]
    h._now = lambda: 1000.0
    h.sample(1, "a", 9)
    assert "since" not in h.channels[1]  # the counters are older than the samples
    h.save({"a"}, force=True)
    assert "since" not in json.loads(path.read_text())["channels"]["1"]


def test_old_file_loads_and_is_thinned(tmp_path, monkeypatch):
    now = 1_000_000 * 3600  # hour-aligned: the older day spans exactly 24 hour buckets
    monkeypatch.setattr(mod.time, "time", lambda: float(now))
    samples = [[now - (287 - i) * 600, i + 1] for i in range(288)]
    path = tmp_path / "h.json"
    entry = {**GOOD, "samples": samples}
    path.write_text(json.dumps({"version": 1, "user_id": 7, "channels": {"1": entry}}), encoding="utf8")
    loaded = PointsHistory(path).channels[1]["samples"]
    assert loaded[-1] == samples[-1]
    assert [s for s in loaded if s[0] >= now - RECENT_SECONDS] == [s for s in samples if s[0] >= now - RECENT_SECONDS]
    assert len([s for s in loaded if s[0] < now - RECENT_SECONDS]) == 24


def test_channels_are_capped_and_unlisted_ones_dropped_at_the_next_save():
    h, _ = make()
    for i in range(CHANNELS_KEPT + 3):
        h.sample(i, f"c{i}", 10)
    assert len(h.channels) == CHANNELS_KEPT and CHANNELS_KEPT not in h.channels
    h.save({"c0", "c1"})
    assert sorted(h.channels) == [0, 1]


@pytest.mark.parametrize(("reason", "expected"), [
    ("WATCH", "watch"), ("WATCH_BONUS", "watch"), ("CLAIM", "bonus"), ("RAID", "raid"),
    ("WATCH_STREAK", "streak"), ("SOMETHING_NEW", "other"), ("", "other"),
])
def test_gain_categories(reason, expected):
    assert category(reason) == expected
    h, _ = make()
    h.gain(1, "a", reason, 7)
    assert h.channels[1]["gains"][expected] == 7
    assert sum(h.channels[1]["gains"].values()) == 7


def test_bets_count_results_and_the_bet_gains_hold_the_net():
    h, _ = make()
    h.bet(1, "a", "WIN", 120, 50)  # +70
    h.bet(1, "a", "LOSE", 0, 30)  # -30
    h.bet(1, "a", "REFUND", 0, 40)  # 0
    h.bet(1, "a", "DRAW", 0, 99)
    assert h.channels[1]["bets"] == {"won": 1, "lost": 1, "refunded": 1, "points_won": 120}
    assert h.channels[1]["gains"]["bet"] == 40


@pytest.mark.parametrize(("result", "won", "stake", "net"), [
    ("WIN", 300, 100, 200), ("WIN", 100, 100, 0), ("LOSE", 0, 100, -100), ("REFUND", 0, 100, 0),
])
def test_one_bet_result_and_its_net(result, won, stake, net):
    h, _ = make()
    h.bet(1, "a", result, won, stake)
    assert h.channels[1]["gains"]["bet"] == net


@pytest.mark.parametrize("reason", ["PREDICTION", "PREDICTION_WIN", "PREDICTION_REFUND", "XPREDICTIONX"])
def test_a_prediction_payout_in_points_earned_is_not_a_gain(reason):
    h, _ = make()
    h.sample(1, "a", 5)
    h.gain(1, "a", reason, 500)
    assert all(v == 0 for v in h.channels[1]["gains"].values())


def test_a_negative_bet_net_is_saved_and_loads_back(tmp_path):
    path = tmp_path / "h.json"
    h, _ = make(path)
    h.bet(1, "a", "LOSE", 0, 250)
    assert h.save({"a"})
    loaded = PointsHistory(path)
    assert loaded.channels[1]["gains"]["bet"] == -250 and loaded.channels[1]["bets"]["lost"] == 1


def test_another_account_starts_empty_and_replaces_the_file(tmp_path):
    path = tmp_path / "h.json"
    h, _ = make(path)
    h.sample(1, "a", 5)
    assert h.save({"a"})
    assert json.loads(path.read_text())["user_id"] == 7
    again = PointsHistory(path)
    assert again.use_account(7) is False and 1 in again.channels
    assert again.use_account(8) is True and again.channels == {}
    again.save({"a"})
    assert json.loads(path.read_text()) == {"version": 1, "user_id": 8, "channels": {}}


def test_save_only_when_changed_and_at_most_every_five_minutes(tmp_path):
    path = tmp_path / "h.json"
    h, clock = make(path)
    h.sample(1, "a", 5)
    assert h.save({"a"})
    first = path.read_text()
    path.write_text("marker")
    assert h.save({"a"})  # unchanged: no write
    assert path.read_text() == "marker"
    clock["wall"] += 400
    h.sample(1, "a", 6)
    clock["mono"] += 299
    assert h.save({"a"}) is False and path.read_text() == "marker"  # too soon
    clock["mono"] += 1
    assert h.save({"a"}) and path.read_text() != "marker" and path.read_text() != first


def test_a_failed_write_warns_once_and_is_retried(tmp_path, monkeypatch, caplog):
    h, clock = make(tmp_path / "h.json")
    h.sample(1, "a", 5)
    calls = []

    def boom(path, payload):
        calls.append(1)
        raise PermissionError("secret path")

    monkeypatch.setattr(mod, "json_save", boom)
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        assert h.save({"a"}) is False
        clock["mono"] += 300
        assert h.save({"a"}) is False
    assert len(calls) == 2
    warnings = [r.getMessage() for r in caplog.records]
    assert warnings == ["Points history could not be saved (PermissionError)"]
    monkeypatch.undo()
    clock["mono"] += 300
    assert h.save({"a"}) is True and (tmp_path / "h.json").exists()


GOOD = {"login": "a", "samples": [[1, 2]], "gains": {"watch": 3}, "bets": {"won": 1}}
SECRET = "SECRETCONTENT"


@pytest.mark.parametrize("content", [
    "{not json " + SECRET,
    json.dumps([SECRET]),
    json.dumps({"version": 2, "user_id": 7, "channels": {}, "x": SECRET}),
    json.dumps({"version": 1, "user_id": SECRET, "channels": {}}),
    json.dumps({"version": 1, "user_id": True, "channels": {}}),
    json.dumps({"version": 1, "user_id": 7, "channels": SECRET}),
    json.dumps({"version": 1, "channels": {}}),
])
def test_a_damaged_file_is_kept_unchanged_and_never_logged(tmp_path, caplog, content):
    path = tmp_path / "h.json"
    path.write_text(content, encoding="utf8")
    before = path.read_bytes()
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        h = PointsHistory(path)
    h.use_account(7)
    h.sample(1, "a", 5)
    assert h.channels[1]["samples"]  # recorded in memory
    h._monotonic = lambda: 10_000.0
    assert h.save({"a"}) is False
    assert h.save({"a"}, force=True) is False  # also not at a stop or at shutdown
    assert path.read_bytes() == before
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    assert SECRET not in caplog.text


def test_bad_channel_entries_are_skipped_with_a_count_and_the_rest_kept(tmp_path, caplog):
    path = tmp_path / "h.json"
    channels = {
        "1": GOOD,
        "x": GOOD,
        "2": "nope",
        "3": {**GOOD, "samples": [[1, "2"]]},
        "4": {**GOOD, "gains": {"mystery": 1}},
        "7": {**GOOD, "gains": {"watch": -1}},  # only the bet net may be negative
        "5": {**GOOD, "bets": {"won": -1}},
        "6": {**GOOD, "login": 5},
    }
    path.write_text(json.dumps({"version": 1, "user_id": 7, "channels": channels}), encoding="utf8")
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        h = PointsHistory(path)
    assert list(h.channels) == [1] and h.account == 7
    assert h.channels[1]["gains"]["watch"] == 3 and h.channels[1]["bets"]["won"] == 1
    assert [r.getMessage() for r in caplog.records] == ["Points history file: 7 invalid entries skipped"]


def test_a_missing_file_is_empty_and_a_saved_file_loads_back(tmp_path):
    path = tmp_path / "h.json"
    h, _ = make(path)
    assert h.channels == {} and not h._load_failed
    h.sample(1, "a", 5)
    h.gain(1, "a", "RAID", 4)
    h.save({"a"})
    again = PointsHistory(path)
    assert again.account == 7 and again.channels == h.channels


def test_a_forced_save_writes_within_the_interval(tmp_path):
    path = tmp_path / "h.json"
    h, clock = make(path)
    h.sample(1, "a", 5)
    assert h.save({"a"})
    clock["wall"] += 400
    clock["mono"] += 10
    h.sample(1, "a", 6)
    assert h.save({"a"}) is False  # the interval has not passed
    assert h.save({"a"}, force=True)
    assert json.loads(path.read_text())["channels"]["1"]["samples"][-1][1] == 6
