"""Bet log of idle watching: data/bets.jsonl, one record per prediction bet with its outcome."""

import builtins
import json
import logging

import pytest

import src.services.bet_log as bet_log_mod
from src.services.bet_log import BET_ENTRIES_SENT, BET_LOG_DAYS, PENDING_SECONDS, BetLog


T0 = 1_800_000_000.0
DAY = 86400


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


def bet(log, event_id="e", stake=100, user_id=1, **fields):
    return log.sending(**({
        "event_id": event_id, "user_id": user_id, "channel_id": 7, "login": "chan", "channel": "Chan",
        "title": "Who wins?", "outcome": "Yes", "stake": stake, "odds": 2.5,
    } | fields))


def kinds(path):
    return [json.loads(line)["type"] for line in path.read_text(encoding="utf8").splitlines()]


def sending_line(event_id="e", placed_at=T0, user_id=1, stake=100):
    return json.dumps({
        "type": "sending", "event_id": event_id, "user_id": user_id, "channel_id": 7, "login": "chan",
        "channel": "Chan", "title": "Who wins?", "outcome": "Yes", "stake": stake, "odds": 2.5,
        "placed_at": placed_at,
    })


def failing_open(fail_mode="a", partial=None):
    """An open() that raises OSError for fail_mode, after writing `partial` to the file."""
    real = builtins.open

    def fake(file, mode="r", *args, **kwargs):
        if mode == fail_mode:
            if partial is not None:
                with real(file, mode, *args, **kwargs) as handle:
                    handle.write(partial)
            raise PermissionError("denied")
        return real(file, mode, *args, **kwargs)

    return fake


def test_sending_placed_then_won_gives_a_record_with_net(tmp_path):
    path = tmp_path / "bets.jsonl"
    log = BetLog(path, now=Clock())
    record = bet(log)
    assert record["status"] == "sending" and record["result"] is None and record["net"] is None
    assert "user_id" not in record
    assert log.confirmed("e")["status"] == "placed"
    rec = log.ended("e", 1, "WIN", 250)
    assert rec["status"] == "placed" and rec["result"] == "WIN" and rec["points_won"] == 250 and rec["net"] == 150
    assert rec["ended_at"] == T0
    assert kinds(path) == ["sending", "placed", "result"]


@pytest.mark.parametrize(("result", "won", "net"), [("LOSE", 0, -100), ("REFUND", 100, 0)])
def test_lose_and_refund_nets(tmp_path, result, won, net):
    log = BetLog(tmp_path / "bets.jsonl", now=Clock())
    bet(log)
    assert log.ended("e", 1, result, won)["net"] == net


def test_result_after_restart_is_counted_once(tmp_path):
    path = tmp_path / "bets.jsonl"
    log = BetLog(path, now=Clock())
    bet(log)
    log.confirmed("e")
    again = BetLog(path, now=Clock())
    assert again.has_pending(1)
    assert again.ended("e", 1, "LOSE", 0)["net"] == -100
    assert again.ended("e", 1, "LOSE", 0) is None
    assert BetLog(path, now=Clock()).ended("e", 1, "WIN", 300) is None


def test_a_logged_event_is_not_sent_twice(tmp_path):
    path = tmp_path / "bets.jsonl"
    log = BetLog(path, now=Clock())
    assert bet(log, stake=100) is not None and bet(log, stake=999) is None
    assert BetLog(path, now=Clock()).entries(1)[0]["stake"] == 100
    assert kinds(path) == ["sending"]


def test_a_second_sending_line_for_a_known_id_is_ignored(tmp_path):
    path = tmp_path / "bets.jsonl"
    path.write_text(sending_line(stake=100) + "\n" + sending_line(stake=999) + "\n", encoding="utf8")
    log = BetLog(path, now=Clock())
    assert [r["stake"] for r in log.entries(1)] == [100]


@pytest.mark.parametrize("write_fails", [False, True])
def test_a_withdrawn_bet_leaves_no_record_and_can_be_sent_again(tmp_path, monkeypatch, write_fails):
    path = tmp_path / "bets.jsonl"
    log = BetLog(path)
    bet(log, "other")
    bet(log)
    if write_fails:
        monkeypatch.setattr(log, "_replace", lambda *_: (_ for _ in ()).throw(PermissionError("denied")))
    gone = log.withdrawn("e")
    assert gone["status"] == "refused" and "user_id" not in gone
    assert not log.has("e") and log.has("other")
    monkeypatch.undo()
    assert log.withdrawn("e") is None
    assert bet(log) is not None
    assert [r["event_id"] for r in BetLog(path).entries(1)] == [r["event_id"] for r in log.entries(1)]
    assert len(log.entries(1)) == 2


def test_refused_is_hidden_but_blocks_and_a_late_result_counts(tmp_path):
    path = tmp_path / "bets.jsonl"
    log = BetLog(path, now=Clock())
    bet(log)
    assert log.refused("e")["status"] == "refused"
    assert log.entries(1) == [] and log.has("e") and not log.has_pending(1)
    rec = log.ended("e", 1, "WIN", 50)
    assert rec["status"] == "placed" and rec["net"] == -50
    reloaded = BetLog(path, now=Clock())
    assert reloaded.entries(1)[0]["status"] == "placed" and reloaded.entries(1)[0]["result"] == "WIN"


def test_unknown_ids_and_other_accounts(tmp_path):
    log = BetLog(tmp_path / "bets.jsonl", now=Clock())
    assert log.confirmed("x") is None and log.refused("x") is None and log.ended("x", 1, "WIN", 5) is None
    bet(log, user_id=2)
    assert log.ended("e", 1, "WIN", 5) is None  # held by another account
    assert log.has_pending(2)


def test_a_cut_off_last_line_is_skipped_and_the_file_repaired(tmp_path, caplog):
    path = tmp_path / "bets.jsonl"
    path.write_text(sending_line() + '\n{"type": "res', encoding="utf8")
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        log = BetLog(path, now=Clock())
    assert log.has("e") and len(log.entries(1)) == 1
    assert "Bet log: 1 invalid lines skipped" in caplog.text and '"res' not in caplog.text
    assert [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()] == [json.loads(sending_line())]
    assert path.read_text(encoding="utf8").endswith("}\n")
    assert not (tmp_path / "bets.jsonl.bad").exists()


def test_blank_lines_are_no_damage(tmp_path, caplog):
    path = tmp_path / "bets.jsonl"
    path.write_text("\n" + sending_line() + "\n\n \r\n", encoding="utf8")
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        log = BetLog(path, now=Clock())
    assert log.has("e") and "invalid" not in caplog.text
    assert not (tmp_path / "bets.jsonl.bad").exists()


@pytest.mark.parametrize(("last", "copied"), [
    ('{"type": "res', False),  # no newline: a cut-off write
    ('{"type": "res\n', True),  # complete but invalid: damage like a middle line
    ("[]\n", True),
])
def test_only_a_last_part_without_newline_counts_as_cut_off(tmp_path, last, copied):
    path = tmp_path / "bets.jsonl"
    original = sending_line() + "\n" + last
    path.write_text(original, encoding="utf8")
    log = BetLog(path, now=Clock())
    assert log.has("e") and kinds(path) == ["sending"]
    bad = tmp_path / "bets.jsonl.bad"
    assert bad.exists() is copied
    if copied:
        assert bad.read_text(encoding="utf8") == original


def test_a_last_line_without_newline_is_completed(tmp_path):
    path = tmp_path / "bets.jsonl"
    path.write_text(sending_line(), encoding="utf8")
    log = BetLog(path, now=Clock())
    assert path.read_text(encoding="utf8").endswith("\n")
    bet(log, event_id="f")
    reloaded = BetLog(path, now=Clock())
    assert reloaded.has("e") and reloaded.has("f") and kinds(path) == ["sending", "sending"]


def test_a_damaged_middle_line_is_kept_aside_and_the_file_rewritten(tmp_path, caplog):
    path = tmp_path / "bets.jsonl"
    original = "not json at all\n" + sending_line() + "\n"
    path.write_text(original, encoding="utf8")
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        log = BetLog(path, now=Clock())
    assert (tmp_path / "bets.jsonl.bad").read_text(encoding="utf8") == original
    assert kinds(path) == ["sending"] and log.has("e")
    assert "1 invalid lines skipped" in caplog.text and "not json" not in caplog.text
    assert bet(log, event_id="f") is not None
    assert kinds(path) == ["sending", "sending"]


def test_a_bad_byte_costs_one_line(tmp_path):
    path = tmp_path / "bets.jsonl"
    raw = (sending_line("a") + "\n").encode() + b'{"type": "\xff\xfe"}\n' + (sending_line("b") + "\n").encode()
    path.write_bytes(raw)
    log = BetLog(path, now=Clock())
    assert log.has("a") and log.has("b")
    assert (tmp_path / "bets.jsonl.bad").read_bytes() == raw


def test_an_unreadable_file_refuses_new_records(tmp_path, monkeypatch, caplog):
    path = tmp_path / "bets.jsonl"
    path.write_text(sending_line() + "\n", encoding="utf8")

    def denied(self):
        raise PermissionError("denied")

    monkeypatch.setattr(type(path), "read_bytes", denied)
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        log = BetLog(path, now=Clock())
    monkeypatch.undo()
    assert "PermissionError" in caplog.text
    assert bet(log, event_id="f") is None and not log.has("f")
    assert path.read_text(encoding="utf8") == sending_line() + "\n"


def test_a_damaged_file_whose_copy_fails_is_left_alone_and_refuses_new_records(tmp_path, monkeypatch, caplog):
    path = tmp_path / "bets.jsonl"
    original = "broken\n" + sending_line() + "\n"
    path.write_text(original, encoding="utf8")
    real = bet_log_mod.os.replace

    def replace(src, dst):
        if str(dst).endswith(".bad"):
            raise PermissionError("denied")
        return real(src, dst)

    monkeypatch.setattr(bet_log_mod.os, "replace", replace)
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        log = BetLog(path, now=Clock())
    assert "PermissionError" in caplog.text
    assert path.read_text(encoding="utf8") == original
    assert log.has("e") and bet(log, event_id="f") is None
    # a result is kept in memory only: the damaged file is never written
    assert log.ended("e", 1, "WIN", 300)["net"] == 200
    assert path.read_text(encoding="utf8") == original


def test_a_failed_sending_append_is_followed_by_a_rewrite(tmp_path, monkeypatch):
    path = tmp_path / "bets.jsonl"
    log = BetLog(path, now=Clock())
    monkeypatch.setattr(bet_log_mod, "open", failing_open(partial='{"type": "sen'), raising=False)
    assert bet(log, event_id="e") is None and not log.has("e")
    monkeypatch.undo()
    assert bet(log, event_id="f") is not None
    reloaded = BetLog(path, now=Clock())
    assert [r["event_id"] for r in reloaded.entries(1)] == ["f"]
    assert kinds(path) == ["sending"] and not (tmp_path / "bets.jsonl.bad").exists()


def test_a_failed_write_refuses_the_bet(tmp_path, monkeypatch):
    path = tmp_path / "bets.jsonl"
    log = BetLog(path, now=Clock())
    monkeypatch.setattr(bet_log_mod, "open", failing_open(), raising=False)
    assert bet(log) is None
    assert not log.has("e") and log.entries(1) == [] and not log.has_pending(1)


def test_schema_invalid_lines_and_orphan_results_are_skipped_and_counted(tmp_path, caplog):
    path = tmp_path / "bets.jsonl"
    no_stake = json.loads(sending_line("x"))
    del no_stake["stake"]
    bool_stake = json.loads(sending_line("y")) | {"stake": True}
    lines = [
        json.dumps(no_stake), json.dumps(bool_stake), sending_line("e"),
        json.dumps({"type": "result", "event_id": "unknown", "result": "WIN", "points_won": 5, "ended_at": T0}),
        json.dumps({"type": "result", "event_id": "e", "result": "DRAW", "points_won": 5, "ended_at": T0}),
        json.dumps({"type": "placed", "event_id": "nobody"}),
        json.dumps({"type": "other", "event_id": "e"}),
        "[]",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf8")
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        log = BetLog(path, now=Clock())
    assert "Bet log: 7 invalid lines skipped" in caplog.text
    assert not log.has("x") and not log.has("y") and log.has("e")
    assert log.entries(1)[0]["result"] is None


def test_records_older_than_90_days_are_dropped_and_the_file_rewritten(tmp_path):
    path = tmp_path / "bets.jsonl"
    old = T0 - (BET_LOG_DAYS + 1) * DAY
    path.write_text(sending_line("old", placed_at=old) + "\n" + sending_line("new") + "\n", encoding="utf8")
    log = BetLog(path, now=Clock())
    assert not log.has("old") and log.has("new")
    assert [json.loads(line)["event_id"] for line in path.read_text(encoding="utf8").splitlines()] == ["new"]
    assert not (tmp_path / "bets.jsonl.bad").exists()


def test_entries_filter_by_age_while_running(tmp_path):
    clock = Clock()
    log = BetLog(tmp_path / "bets.jsonl", now=clock)
    bet(log)
    clock.now = T0 + (BET_LOG_DAYS + 1) * DAY
    assert log.entries(1) == []


def test_entries_are_per_account(tmp_path):
    clock = Clock()
    log = BetLog(tmp_path / "bets.jsonl", now=clock)
    bet(log, "a1", user_id=1)
    clock.now += 10
    bet(log, "b", user_id=2)
    clock.now += 10
    bet(log, "a2", user_id=1)
    assert [r["event_id"] for r in log.entries(1)] == ["a2", "a1"]
    assert all("user_id" not in r for r in log.entries(1))
    assert log.entries(None) == []


def test_entries_are_capped(tmp_path):
    clock = Clock()
    log = BetLog(None, now=clock)
    for i in range(BET_ENTRIES_SENT + 3):
        clock.now += 1
        bet(log, f"e{i}")
    entries = log.entries(1)
    assert len(entries) == BET_ENTRIES_SENT and entries[0]["event_id"] == f"e{BET_ENTRIES_SENT + 2}"


def test_a_failed_status_append_is_written_with_the_next_write(tmp_path, monkeypatch, caplog):
    path = tmp_path / "bets.jsonl"
    log = BetLog(path, now=Clock())
    bet(log)
    bet(log, "f")
    monkeypatch.setattr(bet_log_mod, "open", failing_open(), raising=False)
    with caplog.at_level(logging.WARNING, logger="TwitchDrops"):
        assert log.confirmed("e")["status"] == "placed"
        assert log.confirmed("f")["status"] == "placed"
    assert caplog.text.count("Bet log could not be written (PermissionError)") == 1
    assert {r["event_id"]: r["status"] for r in log.entries(1)} == {"e": "placed", "f": "placed"}
    monkeypatch.undo()
    log.ended("e", 1, "WIN", 300)
    reloaded = BetLog(path, now=Clock())
    assert {r["event_id"]: (r["status"], r["result"]) for r in reloaded.entries(1)} == {
        "e": ("placed", "WIN"), "f": ("placed", None),
    }


def test_has_pending_ignores_other_accounts_refused_and_old_records(tmp_path):
    clock = Clock()
    log = BetLog(tmp_path / "bets.jsonl", now=clock)
    assert not log.has_pending(None)
    bet(log, user_id=2)
    assert not log.has_pending(1) and log.has_pending(2) and not log.has_pending(None)
    bet(log, "r", user_id=1)
    log.refused("r")
    assert not log.has_pending(1)
    bet(log, "p", user_id=1)
    assert log.has_pending(1)
    clock.now = T0 + PENDING_SECONDS
    assert not log.has_pending(1)


def test_without_a_path_records_stay_in_memory():
    log = BetLog(None, now=Clock())
    assert bet(log) is not None and log.has("e") and log.confirmed("e")["status"] == "placed"
