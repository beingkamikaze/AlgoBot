from app.signals import autoscan


def sig(strategy, symbol, side, conf, t, fresh=False, r=None, trades=200, version="1"):
    return {"strategy_id": strategy, "strategy_version": version, "symbol": symbol, "side": side, "created_at": t, "fresh": fresh,
            "explanation": {"confidence": conf, "evidence": [] if r is None else [{"expectancy_r": r, "trades": trades}]}}


def test_repeats_collapse_to_the_latest():
    out = autoscan.rank([sig("vwap", "TCS", "buy", "low", "2026-10-30T10:00"), sig("vwap", "TCS", "buy", "low", "2026-10-30T11:00"),
                         sig("vwap", "TCS", "sell", "low", "2026-10-30T10:30")])
    buy = next(i for i in out if i["side"] == "buy")
    assert len(out) == 2 and len(buy["signals"]) == 1 and buy["best"]["created_at"] == "2026-10-30T11:00"
    assert buy["conflict"] and next(i for i in out if i["side"] == "sell")["conflict"]


def test_ideas_ranked_by_confidence_then_agreement_then_fresh_then_evidence():
    out = autoscan.rank([
        sig("orb", "A", "buy", "low", "2026-10-30T10:00", fresh=True, r=0.5),
        sig("orb", "B", "buy", "medium", "2026-10-30T09:45", r=0.05),
        sig("orb", "C", "sell", "low", "2026-10-30T10:00", r=0.2),
        sig("supertrend", "C", "sell", "low", "2026-10-30T10:15", r=-0.1),
        sig("orb", "D", "buy", "low", "2026-10-30T10:00", r=0.9),
        sig("orb", "E", "buy", "no track record", "2026-10-30T11:00", fresh=True),
    ])
    assert [i["symbol"] for i in out] == ["B", "C", "A", "D", "E"]       # medium; 2 agree; fresh; better evidence; none
    c = out[1]
    assert c["strategies"] == ["orb", "supertrend"] and c["best"]["strategy_id"] == "orb" and len(c["signals"]) == 2
    assert out[0]["rank"] == 1 and not c["conflict"]


def test_lab_versions_are_scanned_but_never_tuned(monkeypatch):
    class D:
        def select(self, *a, **k):
            return [{"strategy_id": "orb", "version": "1+min_range_pct=0.5", "params": {"min_range_pct": 0.5, "or_minutes": 15}, "status": "paper"},
                    {"strategy_id": "orb", "version": "1+target_r=1.5", "params": {"target_r": 1.5}, "status": "retired"}]
    monkeypatch.setattr(autoscan, "db", lambda: D())
    p = autoscan.plan("u1")
    orb = [x for x in p if x["strategy"] == "orb"]
    assert {(x["version"], x["universe"]) for x in orb} == {("1", "NIFTY100"), ("1", "INDEXFUT"),
                                                            ("1+min_range_pct=0.5", "NIFTY100"), ("1+min_range_pct=0.5", "INDEXFUT")}
    assert [x["params"] for x in orb if x["label"] == "lab"][0] == {"min_range_pct": 0.5}   # only what differs from defaults
    assert not any(x["strategy"] in ("orb_option_buy", "iron_fly_intraday") for x in p)
    assert len(autoscan.plan(None)) == 10                               # signed out: 5 scanned strategies x 2 universes, defaults only
    assert not any(x["strategy"] == "intraday_momentum" for x in autoscan.plan(None))   # research only


def test_ideas_say_whether_futures_and_options_exist(monkeypatch):
    import app.signals.fno_plan as F
    monkeypatch.setattr(F.fno, "is_fno", lambda s: s == "TITAN")
    out = autoscan.rank([sig("orb", "TITAN", "buy", "low", "t1"), sig("orb", "IRCTCX", "buy", "low", "t1"), sig("orb", "NIFTY-FUT", "sell", "low", "t1")])
    by = {i["symbol"]: i for i in out}
    assert by["TITAN"]["fno"] and not by["IRCTCX"]["fno"] and by["NIFTY-FUT"]["fno"]
    assert by["NIFTY-FUT"]["segment"] == "index" and by["TITAN"]["segment"] == "stock"


def test_ideas_you_already_hold_are_marked(monkeypatch):
    from app.signals import autoscan as A
    from .fakes import FakeDB
    fdb = FakeDB()
    monkeypatch.setattr(A, "db", lambda: fdb)
    fdb.insert("trades", {"user_id": "u", "mode": "paper", "symbol": "BANKNIFTY 29DEC LONG CALL", "side": "buy", "exit_ts": None,
                          "entry_context": {"kind": "option", "underlying": "BANKNIFTY", "template": "long_call"}})
    fdb.insert("trades", {"user_id": "u", "mode": "paper", "symbol": "RELIANCE26DECFUT", "side": "sell", "exit_ts": None,
                          "entry_context": {"kind": "future", "data_symbol": "RELIANCE26DECFUT", "proxy_symbol": "RELIANCE"}})
    fdb.insert("trades", {"user_id": "u", "mode": "paper", "symbol": "TCS", "side": "buy", "exit_ts": "2026-11-30T05:00:00+00:00",
                          "entry_context": {"kind": "equity"}})                                        # closed: not held
    fdb.insert("orders", {"user_id": "u", "mode": "paper", "state": "working",
                          "params": {"leg": "entry", "kind": "future", "app_symbol": "NIFTY-FUT", "symbol": "NIFTY26DECFUT", "side": "buy"}})
    ideas = [{"symbol": s, "side": d} for s, d in [("BANKNIFTY-FUT", "buy"), ("BANKNIFTY-FUT", "sell"), ("RELIANCE", "sell"),
                                                   ("TCS", "buy"), ("NIFTY-FUT", "buy"), ("INFY", "buy")]]
    out = {(i["symbol"], i["side"]): i["held"] for i in A.mark_held({"ideas": ideas}, "u")["ideas"]}
    assert out[("BANKNIFTY-FUT", "buy")] and out[("RELIANCE", "sell")] and out[("NIFTY-FUT", "buy")]
    assert out[("BANKNIFTY-FUT", "sell")] is None and out[("TCS", "buy")] is None and out[("INFY", "buy")] is None


def _sig(side, entry, stop, target, now):
    return {"side": side, "now": {"price": now, "t": 0}, "explanation": {"plan": {"entry": entry, "stop": stop, "target": target}}}


def test_entering_now_keeps_the_levels_and_reprices_the_reward():
    e = autoscan.entering_now(_sig("sell", 164.41, 165.93, 161.36, 163.77))        # TATASTEEL, 11:00 signal seen at 12:15
    assert e["rr"] == 1.12 and e["moved"] == 0.21 and e["state"] == "ok"
    assert autoscan.entering_now(_sig("buy", 189.58, 188.67, 190.95, 189.85))["state"] == "worse"      # GAIL: 0.93
    assert autoscan.entering_now(_sig("buy", 100, 98, 104, 103))["state"] == "late"
    assert autoscan.entering_now(_sig("buy", 100, 98, 104, 104.5))["state"] == "done"
    assert autoscan.entering_now(_sig("sell", 100, 102, 96, 102.5))["state"] == "failed"
    assert autoscan.entering_now({"side": "buy", "now": None, "explanation": {"plan": {}}}) is None
