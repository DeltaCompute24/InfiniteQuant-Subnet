from sn89_signals import agent_books as ab

D = 86_400_000
MON = 1797638400000 - 5 * D   # a Monday 00:00 UTC before the credit
UNI = {"BTCUSD": "crypto"}


def _ticks(t0, t1, step=3_600_000, px=100.0):
    return [{"a": "BTCUSD", "t": t, "p": px} for t in range(t0, t1, step)]


def test_credit_applies_once_at_its_time(monkeypatch):
    t_c = MON + 2 * D + 5_000
    monkeypatch.setitem(ab.BOOK_CREDITS, "A", ((t_c, 0.05, "test"),))
    ticks = _ticks(MON, MON + 4 * D)
    r = ab.replay_book("A", [], ticks, UNI, start_ms=MON, end_ms=MON + 4 * D)
    assert abs(r["balance"] - 1.05) < 1e-12
    eod = {d["t_ms"]: d["eod_equity"] for d in r["daily"]}
    assert abs(eod[MON + 2 * D] - 1.0) < 1e-12      # day end before the credit
    assert abs(eod[MON + 3 * D] - 1.05) < 1e-12     # first day end after it
    assert r["credits"] == [{"t_ms": t_c, "amount": 0.05, "note": "test"}]


def test_replay_ending_before_credit_is_unchanged(monkeypatch):
    t_c = MON + 3 * D
    monkeypatch.setitem(ab.BOOK_CREDITS, "A", ((t_c, 0.05, "test"),))
    r = ab.replay_book("A", [], _ticks(MON, MON + 2 * D), UNI, start_ms=MON, end_ms=MON + 2 * D)
    assert r["balance"] == 1.0 and "credits" not in r


def test_other_accounts_untouched(monkeypatch):
    monkeypatch.setitem(ab.BOOK_CREDITS, "A", ((MON + D, 0.05, "test"),))
    r = ab.replay_book("B", [], _ticks(MON, MON + 3 * D), UNI, start_ms=MON, end_ms=MON + 3 * D)
    assert r["balance"] == 1.0
