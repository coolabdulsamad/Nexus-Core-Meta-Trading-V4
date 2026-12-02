"""Phase 5 hotfix tests (2026-09-07) — offline.

Covers the three fixes shipped after the first real demo run:
1. Broker-time frame: MT5 bar/tick timestamps are broker-server wall time
   (XM: UTC+2/+3). The entry cycle must match target_bar in THAT frame, or
   no entry can ever fire (observed: 10h, 10 entry cycles, 0 entries).
2. save_state: transient WinError 5 on os.replace (AV/indexer locks) must be
   retried, with a direct-write fallback; never raise into the trade cycle.
3. Telegram: non-final retry attempts log at WARNING, not ERROR.

Run: python tests/test_phase5_hotfix_local.py
"""
import os, sys, types, logging, json, tempfile, shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path("/mnt/agents/work/mt5v4")
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

# ---------------------------------------------------------------- stubs ---
if "pythonjsonlogger" not in sys.modules:
    pkg = types.ModuleType("pythonjsonlogger")
    sub = types.ModuleType("pythonjsonlogger.jsonlogger")
    class JsonFormatter(logging.Formatter): pass
    sub.JsonFormatter = JsonFormatter
    pkg.jsonlogger = sub
    sys.modules["pythonjsonlogger"] = pkg
    sys.modules["pythonjsonlogger.jsonlogger"] = sub

if "qdrant_client" not in sys.modules:
    qc_pkg = types.ModuleType("qdrant_client")
    qc_models = types.ModuleType("qdrant_client.models")
    class _Bag:
        def __init__(self, **kw): self.__dict__.update(kw)
    for name in ("FieldCondition", "Filter", "QueryRequest", "Range",
                 "Distance", "PayloadSchemaType", "PointStruct", "VectorParams"):
        setattr(qc_models, name, type(name, (_Bag,), {}))
    class QdrantClient:
        def __init__(self, **kw): pass
    qc_pkg.QdrantClient = QdrantClient
    qc_pkg.models = qc_models
    sys.modules["qdrant_client"] = qc_pkg
    sys.modules["qdrant_client.models"] = qc_models

if "psycopg2" not in sys.modules:
    pg = types.ModuleType("psycopg2")
    pg_extras = types.ModuleType("psycopg2.extras")
    pg.extras = pg_extras
    def _no_connect(*a, **k): raise RuntimeError("stub: no DB in sandbox")
    pg.connect = _no_connect
    sys.modules["psycopg2"] = pg
    sys.modules["psycopg2.extras"] = pg_extras

if "MetaTrader5" not in sys.modules:
    mt5 = types.ModuleType("MetaTrader5")
    mt5.TIMEFRAME_H1 = 16385; mt5.TIMEFRAME_M5 = 5
    mt5.POSITION_TYPE_BUY = 0; mt5.POSITION_TYPE_SELL = 1
    mt5.ORDER_TYPE_BUY = 0; mt5.ORDER_TYPE_SELL = 1
    mt5.TRADE_ACTION_DEAL = 1; mt5.TRADE_ACTION_SLTP = 6
    mt5.ORDER_FILLING_IOC = 2; mt5.ORDER_FILLING_RETURN = 0
    mt5.ORDER_TIME_GTC = 0
    mt5.TRADE_RETCODE_DONE = 10009
    mt5.ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 2
    mt5.DEAL_ENTRY_IN = 0; mt5.DEAL_ENTRY_OUT = 1; mt5.DEAL_ENTRY_INOUT = 2
    sys.modules["MetaTrader5"] = mt5

import numpy as np
import pandas as pd

from config.settings import config
import src.live.live_trader as LT
from src.live import state as state_mod
from src.live.state import default_state, save_state, load_state

PASS, FAIL = 0, 0
def check(name, cond):
    global PASS, FAIL
    if cond: PASS += 1; print(f"  ok  {name}")
    else: FAIL += 1; print(f"FAIL  {name}")

NOW = datetime(2026, 9, 7, 12, 0, 25, tzinfo=timezone.utc)

print("\n=== 1. broker-time offset ===")
t = LT.LiveTrader.__new__(LT.LiveTrader)
t._broker_offset_h = 0.0
t.universe = {"EURUSD": {"asset_class": "forex"},
              "BTCUSD": {"asset_class": "crypto"}}

class ConnFresh:
    def get_tick(self, sym):
        # XM server wall clock = UTC+3, tick stamped in that frame
        return SimpleNamespace(time=(NOW + timedelta(hours=3)).timestamp())
t.connector = ConnFresh()
t._refresh_broker_offset(NOW)
check("fresh tick -> +3.0h offset", t._broker_offset_h == 3.0)

class ConnStaleThenFresh:
    def get_tick(self, sym):
        if sym == "EURUSD":   # weekend-stale forex tick (~50h old)
            return SimpleNamespace(time=(NOW - timedelta(hours=50)).timestamp())
        return SimpleNamespace(time=(NOW + timedelta(hours=3)).timestamp())
t._broker_offset_h = 0.0
t.connector = ConnStaleThenFresh()
t._refresh_broker_offset(NOW)
check("stale tick skipped, crypto tick used", t._broker_offset_h == 3.0)

class ConnAllStale:
    def get_tick(self, sym):
        return SimpleNamespace(time=(NOW - timedelta(hours=50)).timestamp())
t._broker_offset_h = 2.0
t.connector = ConnAllStale()
t._refresh_broker_offset(NOW)
check("all stale -> previous offset kept", t._broker_offset_h == 2.0)

class ConnNone:
    def get_tick(self, sym): return None
t._broker_offset_h = 2.0
t.connector = ConnNone()
t._refresh_broker_offset(NOW)
check("no ticks -> previous offset kept", t._broker_offset_h == 2.0)

print("\n=== 2. entry-cycle target bar uses broker frame ===")
# Build a trader whose frames end at the broker-labeled bar 14:00 (== the bar
# that just closed at true 12:00 UTC with a +3h server clock). Pre-fix this
# never matched target_bar (11:00) and every symbol stayed "not_ready".
t = LT.LiveTrader.__new__(LT.LiveTrader)
t.universe = {"BTCUSD": {"asset_class": "crypto"}}
t._brains = {}
t._frame_cache = {}
t._retry_symbols = set()
t._maintenance_proc = None
t._broker_offset_h = 3.0
t._last_scan = ""
t.state = default_state()

broker_now = NOW + timedelta(hours=3)            # 15:00:25 server time
last_bar = broker_now.replace(minute=0, second=0, microsecond=0) \
           - timedelta(hours=1)                  # 14:00 labeled bar

frame_d = pd.DataFrame({
    "timestamp": [last_bar],
    "atr_14": [1.0], "adx_14": [30.0],
    "spread_price": [0.1], "spread_med20": [0.1],
    "open": [100.0], "close": [100.1],
    "dist_vwap": [0.0], "bar_range": [0.5], "spread_pct": [0.001],
    "dist_sma200": [0.01], "ret_12": [0.01], "regime_label": ["trend"],
})
frame_ts = pd.DatetimeIndex(frame_d["timestamp"])

evaluated = []
t._fresh_frame = lambda symbol, now: (frame_d, frame_ts)
t._evaluate_entry = lambda *a, **k: evaluated.append(a[0]) or "conviction"
t._refresh_broker_offset = lambda now: None      # keep the +3.0 set above

class ConnAcct:
    def account(self):
        return {"equity": 100000.0, "balance": 100000.0}
    def symbol_specs(self, sym):
        return {"point": 0.01, "contract_size": 1.0}
t.connector = ConnAcct()
t._entry_cycle(NOW, LT._floor_hour(NOW))
check("bar matched target_bar (symbol evaluated)", evaluated == ["BTCUSD"])
check("nothing left in retry set", t._retry_symbols == set())
check("scan summary recorded", "0/1 passed" in t._last_scan)

# and pre-fix behaviour would have been: frame at 14:00 vs target 11:00 UTC
t2 = LT.LiveTrader.__new__(LT.LiveTrader)
t2.universe = t.universe; t2._brains = {}; t2._frame_cache = {}
t2._retry_symbols = set(); t2._maintenance_proc = None
t2._broker_offset_h = 0.0                        # the bug: true-UTC frame
t2._last_scan = ""
t2.state = default_state()
t2._fresh_frame = t._fresh_frame
t2._evaluate_entry = lambda *a, **k: 1/0         # must never be reached
t2._refresh_broker_offset = lambda now: None
t2.connector = ConnAcct()
t2._entry_cycle(NOW, LT._floor_hour(NOW))
check("offset 0 -> bar never matches (reproduces the bug)",
      t2._retry_symbols == {"BTCUSD"})

print("\n=== 3. save_state resilience ===")
tmpdir = tempfile.mkdtemp()
path = os.path.join(tmpdir, "live_state.json")

orig_replace = os.replace
calls = {"n": 0}
def flaky_replace(a, b):
    calls["n"] += 1
    if calls["n"] <= 2:
        raise PermissionError(5, "Access is denied")
    return orig_replace(a, b)
os.replace = flaky_replace
try:
    ok = save_state(path, default_state())
finally:
    os.replace = orig_replace
check("transient WinError 5 retried -> save succeeds", ok and calls["n"] == 3)
check("state readable after retry", load_state(path)["version"] == 1)

def always_denied(a, b):
    raise PermissionError(5, "Access is denied")
os.replace = always_denied
try:
    ok = save_state(path, default_state())
finally:
    os.replace = orig_replace
check("persistent lock -> direct-write fallback succeeds", ok)
check("fallback content readable", load_state(path)["version"] == 1)

# destination locked for ALL writes -> returns False, never raises
orig_open = state_mod.open if hasattr(state_mod, "open") else open
import builtins
real_open = builtins.open
def denied_open(p, *a, **k):
    if str(p).startswith(tmpdir):
        raise PermissionError(13, "Access is denied")
    return real_open(p, *a, **k)
builtins.open = denied_open
try:
    ok = save_state(path, default_state())
finally:
    builtins.open = real_open
check("total lock -> returns False (no exception into cycle)", ok is False)

print("\n=== 4. telegram retry levels ===")
import src.utils.telegram as tg
records = []
class RecHandler(logging.Handler):
    def emit(self, r): records.append(r)
tg.logger.addHandler(RecHandler())

class FlakySession:
    def __init__(self): self.n = 0
    def post(self, *a, **k):
        self.n += 1
        if self.n < 3:
            raise ConnectionResetError(10054, "reset")
        return SimpleNamespace(status_code=200)
old_session, old_tok, old_chat = tg._session, config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID
old_backoff = tg._BACKOFF
tg._session = FlakySession()
tg._BACKOFF = 0
config.TELEGRAM_BOT_TOKEN = "x"; config.TELEGRAM_CHAT_ID = "y"
records.clear()
try:
    ok = tg.send_telegram("hi", "info")
finally:
    tg._session = old_session; tg._BACKOFF = old_backoff
    config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID = old_tok, old_chat
levels = [r.levelno for r in records if "Telegram error" in r.getMessage()]
check("retry succeeds after 2 resets", ok)
check("non-final retries are WARNING not ERROR",
      levels == [logging.WARNING, logging.WARNING])

class DeadSession:
    def post(self, *a, **k): raise ConnectionResetError(10054, "reset")
tg._session = DeadSession()
tg._BACKOFF = 0
config.TELEGRAM_BOT_TOKEN = "x"; config.TELEGRAM_CHAT_ID = "y"
records.clear()
try:
    ok = tg.send_telegram("hi", "info")
finally:
    tg._session = old_session
    config.TELEGRAM_BOT_TOKEN, config.TELEGRAM_CHAT_ID = old_tok, old_chat
levels = [r.levelno for r in records if "Telegram error" in r.getMessage()]
gave_up = [r for r in records if "gave up" in r.getMessage()]
check("all retries fail -> returns False", ok is False)
check("final attempt still ERROR + gave-up line",
      levels == [logging.WARNING, logging.WARNING, logging.ERROR]
      and len(gave_up) == 1 and gave_up[0].levelno == logging.ERROR)

print("\n=== 5. daily USD guards + close-all-on-target ===")
from src.live.risk_engine import refresh_daily_guards, entries_allowed

st = default_state()
acct = {"equity": 100000.0, "balance": 100000.0}
ev = refresh_daily_guards(st, acct, NOW)
check("new day event", "new_day" in ev)

# equity up $250 >= $200 target -> profit_lock + event
ev = refresh_daily_guards(st, {"equity": 100250.0, "balance": 100000.0}, NOW)
check("USD profit target fires", "daily_profit_target" in ev)
check("profit_lock latched", st["day"]["profit_lock"] is True)
ok, why = entries_allowed(st)
check("entries blocked after target", not ok and "profit" in why)

# equity down $450 <= -$400 -> halted_loss
st2 = default_state()
refresh_daily_guards(st2, acct, NOW)
ev = refresh_daily_guards(st2, {"equity": 99550.0, "balance": 100000.0}, NOW)
check("USD loss limit fires", "daily_loss_limit" in ev)
check("halted_loss latched", st2["day"]["halted_loss"] is True)

# close-all-on-target: every open position gets a CLOSE_ALL through
t3 = LT.LiveTrader.__new__(LT.LiveTrader)
t3.state = default_state()
t3.state["day"]["date"] = NOW.date().isoformat()
from src.live.position_manager import ManagedPosition, CLOSE_ALL as CA
closed = []
class ConnClose:
    def get_latest_price(self, sym, side): return 1.1010
    def symbol_specs(self, sym):
        return {"tick_size": 0.0001, "tick_value": 1.0, "digits": 5}
    def closed_position_summary(self, ticket):
        return {"exit_price": 1.1010, "exit_time": NOW, "profit": 5.0,
                "volume_closed": 0.1, "comment": ""}
t3.connector = ConnClose()
for i, sym in enumerate(("EURUSD", "GBPUSD")):
    p = ManagedPosition(ticket=1000 + i, symbol=sym, asset_class="forex",
                        side="LONG", entry_price=1.1000,
                        entry_time=state_mod.iso(NOW), initial_volume=0.1,
                        volume=0.1, atr=0.001, sl=1.0980, tp=1.1030,
                        peak_price=1.1005, trough_price=1.1000,
                        risk_usd=20.0, dry_run=False)
    t3.state["positions"][str(p.ticket)] = p.to_dict()
t3._apply_actions = lambda pos, price, actions, now: (
    closed.append((pos.symbol, actions[0][2])),
    t3.state["positions"].pop(str(pos.ticket), None))
t3._close_all_for_day(NOW)
check("close-all hits every position with daily_target",
      sorted(sym for sym, _ in closed) == ["EURUSD", "GBPUSD"]
      and all(r == "daily_target" for _, r in closed))

print("\n=== 6. account change re-anchors daily guards ===")
# The 2026-09-12 false-target bug: state file carried over from account A
# (start_equity ~99.9k after a losing week) onto fresh $100k account B.
# usd_up = 100000 - 99900 = 100 >= target -> phantom "daily target reached".
st4 = default_state()
refresh_daily_guards(st4, {"equity": 99900.0, "balance": 100000.0,
                           "login": 1111111111}, NOW)
ev = refresh_daily_guards(st4, {"equity": 100000.0, "balance": 100000.0,
                                "login": 1302124677}, NOW)
check("account change detected", "account_changed" in ev)
check("no phantom profit target on account switch",
      "daily_profit_target" not in ev and not st4["day"]["profit_lock"])
check("anchor re-set to new account equity",
      st4["day"]["start_equity"] == 100000.0
      and st4["day"]["login"] == "1302124677")

# same account, same day -> anchors stay put, guard can still fire for real
ev = refresh_daily_guards(st4, {"equity": 100260.0, "balance": 100000.0,
                                "login": 1302124677}, NOW)
check("same account + real gain -> target fires",
      "daily_profit_target" in ev and "account_changed" not in ev)
check("peak equity re-anchored to new account",
      st4["peak_equity"] == 100260.0)

print("\n=== 7. symbol performance gate + loss-limit close-all ===")
from src.live.risk_engine import symbol_perf_verdict
from src.live.state import iso as _iso

st5 = default_state()
# 3 losing closes in-window, -2.9R total -> blocked
st5["perf"]["LTCUSD"] = [
    [_iso(NOW - timedelta(days=1)), -1.0],
    [_iso(NOW - timedelta(days=2)), -0.9],
    [_iso(NOW - timedelta(days=3)), -1.0],
]
blocked, detail = symbol_perf_verdict(st5, "LTCUSD", NOW)
check("perf gate blocks a repeat loser", blocked and "-2.9R" in detail)

# only 2 trades -> not enough evidence
st5["perf"]["ADAUSD"] = [[_iso(NOW - timedelta(days=1)), -1.0],
                         [_iso(NOW - timedelta(days=2)), -1.0]]
blocked, _ = symbol_perf_verdict(st5, "ADAUSD", NOW)
check("perf gate needs >= 3 trades", not blocked)

# net positive record -> allowed even with losses inside
st5["perf"]["BTCUSD"] = [[_iso(NOW - timedelta(days=1)), -1.0],
                         [_iso(NOW - timedelta(days=2)), +1.2],
                         [_iso(NOW - timedelta(days=3)), +1.1]]
blocked, _ = symbol_perf_verdict(st5, "BTCUSD", NOW)
check("perf gate passes a net winner", not blocked)

# losses older than the window age out -> symbol re-admitted
st5["perf"]["OLDUSD"] = [
    [_iso(NOW - timedelta(days=config.SYMBOL_PERF_WINDOW_DAYS + 1)), -1.0],
    [_iso(NOW - timedelta(days=config.SYMBOL_PERF_WINDOW_DAYS + 2)), -1.0],
    [_iso(NOW - timedelta(days=config.SYMBOL_PERF_WINDOW_DAYS + 3)), -1.0],
]
blocked, _ = symbol_perf_verdict(st5, "OLDUSD", NOW)
check("perf gate window expires old losses", not blocked)

# kill switch
config.SYMBOL_PERF_GATE_ENABLED = False
blocked, _ = symbol_perf_verdict(st5, "LTCUSD", NOW)
check("perf gate disabled -> always allowed", not blocked)
config.SYMBOL_PERF_GATE_ENABLED = True

# finalize_close feeds the scorecard
from src.live.reconciler import finalize_close
st6 = default_state()
p = ManagedPosition(ticket=777, symbol="XAGUSD", asset_class="metal",
                    side="LONG", entry_price=30.0,
                    entry_time=state_mod.iso(NOW), initial_volume=1.0,
                    volume=1.0, atr=0.5, sl=29.0, tp=31.5,
                    peak_price=30.1, trough_price=30.0,
                    risk_usd=100.0, dry_run=True)
st6["positions"]["777"] = p.to_dict()
finalize_close(st6, p, exit_price=29.0, exit_time=NOW,
               reason="stop_loss", pnl=-100.0)
check("finalize_close records perf", st6["perf"]["XAGUSD"][-1][1] == -1.0)
check("777 removed from state", "777" not in st6["positions"])

# loss-limit close-all: positions get CLOSE_ALL with daily_loss_limit
t4 = LT.LiveTrader.__new__(LT.LiveTrader)
t4.state = default_state()
t4.state["day"]["date"] = NOW.date().isoformat()
closed2 = []
t4.connector = ConnClose()
t4._apply_actions = lambda pos, price, actions, now: (
    closed2.append((pos.symbol, actions[0][2])),
    t4.state["positions"].pop(str(pos.ticket), None))
p2 = ManagedPosition(ticket=888, symbol="EURUSD", asset_class="forex",
                     side="LONG", entry_price=1.1000,
                     entry_time=state_mod.iso(NOW), initial_volume=0.1,
                     volume=0.1, atr=0.001, sl=1.0980, tp=1.1030,
                     peak_price=1.1005, trough_price=1.1000,
                     risk_usd=20.0, dry_run=False)
t4.state["positions"]["888"] = p2.to_dict()
t4._close_all_for_day(NOW, reason="daily_loss_limit")
check("loss-limit close-all uses daily_loss_limit reason",
      closed2 == [("EURUSD", "daily_loss_limit")])

print("\n=== 8. target close-out recheck (the +161.33 shortfall) ===")
# Sep 28: triggered at +200.81 floating, banked +161.33, day locked short
# of target and unable to trade. The lock must release when the banked
# amount lands below the target. (Scenario pins the $200 target it
# reproduces; the shipped default is now $100.)
_saved_target = config.DAILY_PROFIT_TARGET_USD
config.DAILY_PROFIT_TARGET_USD = 200.0
t5 = LT.LiveTrader.__new__(LT.LiveTrader)
t5.state = default_state()
t5.state["day"].update(date=NOW.date().isoformat(), login="1302124677",
                       start_balance=98391.43, start_equity=98391.43,
                       profit_lock=True)

# flat + banked < target -> release
released = t5._recheck_target_lock({"equity": 98552.76})   # +161.33 banked
check("short close-out releases the lock", released is True)
check("profit_lock cleared", t5.state["day"]["profit_lock"] is False)
from src.live.risk_engine import entries_allowed as _ea
ok, _ = _ea(t5.state)
check("entries resume after release", ok)

# flat + banked >= target -> stays locked (day really done)
t5.state["day"]["profit_lock"] = True
released = t5._recheck_target_lock({"equity": 98600.00})   # +208.57 banked
check("close-out at target stays locked",
      released is False and t5.state["day"]["profit_lock"] is True)

# still closing positions down -> do NOT release yet (equity != banked)
t5.state["positions"]["999"] = {"ticket": 999}
released = t5._recheck_target_lock({"equity": 98552.76})
check("no release while positions still open", released is False)
t5.state["positions"].clear()

# kill switch off -> never releases
config.DAILY_TARGET_RECHECK_AFTER_CLOSE = False
released = t5._recheck_target_lock({"equity": 98552.76})
check("recheck disabled -> stays locked", released is False)
config.DAILY_TARGET_RECHECK_AFTER_CLOSE = True
config.DAILY_PROFIT_TARGET_USD = _saved_target

print("\n=== 9. trade allowlist + weekend-stale tick bound ===")
# 2026-10-04 decision: 3 weeks of live evidence (97 trades, -$2,073) showed
# BTCUSD 7/7 +$975.88 while everything-else lost -$3,049. TRADE_ALLOWLIST
# restricts the TRADING universe; data feeds keep covering full pools.
from src.mt5_client.connector import MT5Connector

_saved_allow = config.TRADE_ALLOWLIST
try:
    config.TRADE_ALLOWLIST = ["BTCUSD", "AUDUSD", "EURAUD", "NZDCAD"]
    c = MT5Connector.__new__(MT5Connector)
    c._symbol_map = {}
    c.resolve_symbol = lambda s: s          # pretend broker has everything
    uni = c.discover_universe()
    check("allowlist -> exactly the 4 proven symbols",
          set(uni) == {"BTCUSD", "AUDUSD", "EURAUD", "NZDCAD"})
    check("allowlist symbols keep asset classes",
          uni["BTCUSD"]["asset_class"] == "crypto"
          and uni["AUDUSD"]["asset_class"] == "forex")

    config.TRADE_ALLOWLIST = []
    uni_full = c.discover_universe()
    n_pools = (len(config.FOREX_POOL) + len(config.METALS_POOL)
               + len(config.CRYPTO_POOL) + len(config.INDICES_POOL))
    check("empty allowlist -> full pools tradable",
          len(uni_full) == n_pools and "XAUUSD" in uni_full)
finally:
    config.TRADE_ALLOWLIST = _saved_allow

# Weekend-stale tick bound: real broker offsets are tiny (XM +2/+3); the
# 2026-10-03 Saturday log showed stale Friday ticks (~13h old) accepted as
# "broker UTC-13", rescanning a dead bar all day. +-13h must be rejected.
# NB: fresh object - section 2 shadowed t._refresh_broker_offset with a no-op.
t6 = LT.LiveTrader.__new__(LT.LiveTrader)
t6.universe = {"BTCUSD": {"asset_class": "crypto"}}
t6._broker_offset_h = 2.0

class ConnStale13:
    def get_tick(self, sym):
        return SimpleNamespace(time=(NOW - timedelta(hours=13)).timestamp())
t6.connector = ConnStale13()
t6._refresh_broker_offset(NOW)
check("13h-stale weekend tick rejected, offset kept", t6._broker_offset_h == 2.0)

class ConnFuture13:
    def get_tick(self, sym):
        return SimpleNamespace(time=(NOW + timedelta(hours=13)).timestamp())
t6.connector = ConnFuture13()
t6._refresh_broker_offset(NOW)
check("+13h absurd tick rejected too", t6._broker_offset_h == 2.0)

class ConnEdge6:
    def get_tick(self, sym):
        return SimpleNamespace(time=(NOW + timedelta(hours=3)).timestamp())
t6.connector = ConnEdge6()
t6._refresh_broker_offset(NOW)
check("legit +3h XM offset still accepted", t6._broker_offset_h == 3.0)

print("\n=== 10. short-fill residual + double-close idempotency ===")
# 2026-10-19 live bug: BTCUSD flip_exit requested 0.58 lots, broker filled
# 0.57 (IOC short fill), the 0.01 residual was re-adopted and closed AGAIN
# at daily_target -> phantom r=+7.78 polluted the perf scorecard and day
# counters. Two fixes: close_position retries the remainder, and
# finalize_close is strictly once-per-ticket via state["closed_tickets"].
import MetaTrader5 as _mt5stub
_mt5stub.TRADE_RETCODE_PLACED = 10010

def _close_connector(fills, broker_pos):
    """MT5Connector with scripted order_send fills. fills = list of
    (retcode, volume) returned in order."""
    c = MT5Connector.__new__(MT5Connector)
    c.connected = True
    c._hedging = True
    c._filling_cache = {}
    c._symbol_map = {"BTCUSD": "BTCUSD"}
    calls = []
    sent = list(fills)
    class Res:
        def __init__(self, retcode, volume):
            self.retcode, self.volume, self.price = retcode, volume, 100.0
            self.comment = ""
    def order_send(req):
        calls.append(req["volume"])
        rc, v = sent.pop(0) if sent else (_mt5stub.TRADE_RETCODE_DONE, req["volume"])
        return Res(rc, v)
    _mt5stub.order_send = order_send
    _mt5stub.symbol_info_tick = lambda b: SimpleNamespace(bid=99.0, ask=100.0)
    c._require = lambda: _mt5stub
    c.resolve_symbol = lambda s: "BTCUSD"
    c.positions = lambda ours_only=True: list(broker_pos)
    c.symbol_specs = lambda s: {"volume_step": 0.01, "volume_min": 0.01,
                                "volume_max": 100.0}
    c.magic_for = lambda s: 860001
    c._filling_mode = lambda b: _mt5stub.ORDER_FILLING_IOC
    return c, calls

_btc_pos = [{"ticket": 555, "symbol": "BTCUSD", "side": "LONG",
             "volume": 1.0, "entry_price": 90.0, "sl": 80.0, "tp": 110.0,
             "time": NOW}]

# full close must request the broker's exact volume (no floor-round dust)
c, calls = _close_connector([(_mt5stub.TRADE_RETCODE_DONE, 1.0)], _btc_pos)
ok = c.close_position("BTCUSD", ticket=555, comment="flip_exit")
check("full close requests exact position volume", calls == [1.0])

# short fill then remainder succeeds -> True, two order_send calls
c, calls = _close_connector([(_mt5stub.TRADE_RETCODE_DONE, 0.9),
                             (_mt5stub.TRADE_RETCODE_DONE, 0.1)], _btc_pos)
ok = c.close_position("BTCUSD", ticket=555, comment="flip_exit")
check("short fill retried until flat -> True", ok is True)
check("two close requests (1.0 then 0.1)", calls == [1.0, 0.1])

# persistent short fills -> False so the trader keeps state and retries
c, calls = _close_connector([(_mt5stub.TRADE_RETCODE_DONE, 0.01),
                             (_mt5stub.TRADE_RETCODE_DONE, 0.01),
                             (_mt5stub.TRADE_RETCODE_DONE, 0.01)], _btc_pos)
ok = c.close_position("BTCUSD", ticket=555, comment="flip_exit")
check("never flat after 3 attempts -> False (state kept)", ok is False)

# hard failure -> False
c, calls = _close_connector([(10013, 0.0)], _btc_pos)
ok = c.close_position("BTCUSD", ticket=555, comment="flip_exit")
check("order rejected -> False", ok is False)

# finalize_close is strictly once per ticket
st7 = default_state()
pdup = ManagedPosition(ticket=555, symbol="BTCUSD", asset_class="crypto",
                       side="LONG", entry_price=90.0,
                       entry_time=state_mod.iso(NOW), initial_volume=0.58,
                       volume=0.58, atr=5.0, sl=80.0, tp=110.0,
                       peak_price=95.0, trough_price=90.0,
                       risk_usd=100.0, dry_run=False)
st7["positions"]["555"] = pdup.to_dict()
finalize_close(st7, pdup, exit_price=95.0, exit_time=NOW,
               reason="flip_exit", pnl=52.90)
perf_rows_after_first = len(st7["perf"]["BTCUSD"])
# residual re-adopted and closed again -> must NOT double-record
resid = ManagedPosition(ticket=555, symbol="BTCUSD", asset_class="crypto",
                        side="LONG", entry_price=90.0,
                        entry_time=state_mod.iso(NOW), initial_volume=0.01,
                        volume=0.01, atr=5.0, sl=80.0, tp=110.0,
                        peak_price=96.0, trough_price=90.0,
                        risk_usd=2.0, dry_run=False)
st7["positions"]["555"] = resid.to_dict()
finalize_close(st7, resid, exit_price=96.0, exit_time=NOW,
               reason="daily_target", pnl=52.20)
check("ticket recorded in closed_tickets", 555 in st7["closed_tickets"])
check("second finalize adds no perf row",
      len(st7["perf"]["BTCUSD"]) == perf_rows_after_first == 1)
check("day closed_count not double-counted",
      st7["day"]["closed_count"] == 1)
check("day realized_pnl counted once",
      abs(st7["day"]["realized_pnl"] - 52.90) < 0.01)
check("residual still removed from state", "555" not in st7["positions"])

# ---- 11) live sizing ladder (2026-12-02: 2%, user-approved) ---------------
# Live entries size in % of EQUITY via live_risk_pct: STRONG 2% after
# November's proof (9 trades, 7W/2L, +2.24R, worst DD -0.40R); two -1R
# losses = the $400 daily loss limit (2:1 day ratio intact).
print("\n--- 11) live equity sizing ladder ---")
from src.live.risk_engine import live_risk_pct
check("ladder: STRONG = 2% of equity", live_risk_pct(0.60) == 0.02)
check("ladder: MEDIUM = 1% of equity", live_risk_pct(0.40) == 0.01)
check("ladder: WEAK = 0.5% of equity", live_risk_pct(0.26) == 0.005)
check("ladder: STRONG boundary inclusive",
      live_risk_pct(config.QUALITY_STRONG) == config.LIVE_RISK_PCT_STRONG)
check("ladder: MEDIUM boundary inclusive",
      live_risk_pct(config.QUALITY_MEDIUM) == config.LIVE_RISK_PCT_MEDIUM)
check("hard ceiling raised to 2%",
      config.MAX_TRADE_RISK_PCT_OF_EQUITY == 0.02)
# the arithmetic the user approved: on $10k, 1R = $200 = 2x daily target,
# two full losses = $400 = daily loss limit
check("1R on $10k == 2x $100 daily target",
      10000 * live_risk_pct(0.60) == 200.0)
check("-2R on $10k == $400 daily loss limit",
      2 * 10000 * live_risk_pct(0.60) == 400.0
      and config.DAILY_LOSS_LIMIT_USD == 400.0)
check("backtester slice ladder untouched",
      config.RISK_PCT_STRONG == 0.020 and config.SLICE_PCT_OF_EQUITY == 0.20)

# ---- 12) multi-account runner (2026-12-02) --------------------------------
print("\n--- 12) multi-account runner ---")
import scripts.run_accounts as ra
_accs = ra.load_accounts(ROOT / "accounts.example.json")
check("example file parses, only enabled returned",
      [a["name"] for a in _accs] == ["acc1"])
_env = ra.child_env(_accs[0], base_env={"PATH": "x"})
check("child env: account name", _env["ACCOUNT_NAME"] == "acc1")
check("child env: per-account state",
      _env["LIVE_STATE_PATH"].replace("\\", "/") == "state/acc1.json")
check("child env: per-account log dir",
      _env["NEXUS_LOG_DIR"].replace("\\", "/") == "logs/acc1")
check("child env: mt5 login/server propagated",
      _env["MT5_LOGIN"] == "1302124677" and _env["MT5_SERVER"] == "XMGlobal-MT5 6")
check("child env: terminal path propagated",
      _env["MT5_TERMINAL_PATH"].endswith("terminal64.exe"))
import json as _json, tempfile as _tf
def _bad(payload):
    f = _tf.NamedTemporaryFile("w", suffix=".json", delete=False)
    _json.dump(payload, f); f.close()
    try:
        ra.load_accounts(f.name)
        return False
    except ValueError:
        return True
check("runner rejects duplicate names",
      _bad({"accounts": [{"name": "a", "login": 1, "server": "s"},
                         {"name": "a", "login": 2, "server": "s"}]}))
check("runner rejects missing login/server",
      _bad({"accounts": [{"name": "a"}]}))
check("runner rejects >1 account without terminals",
      _bad({"accounts": [{"name": "a", "login": 1, "server": "s"},
                         {"name": "b", "login": 2, "server": "s"}]}))
check("runner rejects all-disabled",
      _bad({"accounts": [{"name": "a", "login": 1, "server": "s",
                          "terminal_path": "t", "enabled": False}]}))
check("accounts.json is git-ignored",
      "accounts.json" in (ROOT / ".gitignore").read_text())
_f = _tf.NamedTemporaryFile("w", suffix=".json", delete=False)
_json.dump({"accounts": [{"name": "solo", "login": 1, "server": "s"}]}, _f)
_f.close()
check("single account may omit terminal_path",
      ra.load_accounts(_f.name)[0]["name"] == "solo")
check("manage loop tightened to 15s", config.LIVE_MANAGE_EVERY_SECONDS == 15)

# ---- 13) portable mode for multi-terminal (2026-12-02) --------------------
# The MetaTrader5 module can drive only ONE terminal per machine unless each
# terminal launches in portable mode; without portable=True the first
# instance connected and the rest failed at initialize (observed live on
# the user's 3-account run: acc1/acc2 exited code 1 "MT5 connection
# failed - cannot start").
print("\n--- 13) portable mode for multi-terminal ---")
import src.mt5_client.connector as conn_mod
c9 = conn_mod.MT5Connector.__new__(conn_mod.MT5Connector)
c9.connected = False; c9._symbol_map = {}; c9._filling_cache = {}; c9._hedging = None
_init_kw = {}
class _MT5Fake:
    ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 0
    @staticmethod
    def initialize(**kw):
        _init_kw.clear(); _init_kw.update(kw); return True
    @staticmethod
    def account_info():
        return SimpleNamespace(margin_mode=0, login=1, server="s")
    @staticmethod
    def terminal_info():
        return SimpleNamespace(build=6230, trade_allowed=True)
_old_mt5, _old_avail = conn_mod.mt5, conn_mod.MT5_AVAILABLE
_old_path, _old_port = config.mt5.terminal_path, config.mt5.terminal_portable
conn_mod.mt5 = _MT5Fake; conn_mod.MT5_AVAILABLE = True
try:
    config.mt5.terminal_path = "C:\\MT5\\acc1\\terminal64.exe"
    config.mt5.terminal_portable = True
    check("connect succeeds with fake mt5", c9.connect(retries=1, wait_s=0))
    check("portable=True passed when terminal_path set",
          _init_kw.get("portable") is True
          and _init_kw.get("path", "").endswith("terminal64.exe"))
    config.mt5.terminal_portable = False
    c9.connected = False
    c9.connect(retries=1, wait_s=0)
    check("portable opt-out respected (MT5_TERMINAL_PORTABLE=0)",
          "portable" not in _init_kw)
    config.mt5.terminal_path = ""
    config.mt5.terminal_portable = True
    c9.connected = False
    c9.connect(retries=1, wait_s=0)
    check("no path -> no portable kwarg (single-account unchanged)",
          "portable" not in _init_kw and "path" not in _init_kw)
finally:
    conn_mod.mt5, conn_mod.MT5_AVAILABLE = _old_mt5, _old_avail
    config.mt5.terminal_path, config.mt5.terminal_portable = _old_path, _old_port

# ======================================================================
print("\n--- 14) fleet visibility: state snapshot, digest, dashboard ---")
from src.live.state import default_state
from src.live import fleet as fleet_mod

check("state schema has a snapshot key (fleet visibility)",
      "snapshot" in default_state())
check("config has fleet knobs",
      config.FLEET_DIGEST_MINUTES == 60.0
      and config.DASHBOARD_PORT == 8090
      and config.DASHBOARD_HOST == "127.0.0.1")

_dashdir = Path(tempfile.mkdtemp(prefix="nexus_fleet_"))
_now = datetime.now(timezone.utc)
_fresh = _now.isoformat()
(_dashdir / "acc1.json").write_text(json.dumps({
    "version": 1,
    "positions": {"123": {"symbol": "BTCUSD", "side": "LONG",
                          "volume": 0.07, "entry_price": 91000.0,
                          "entry_time": _fresh}},
    "day": {"date": "2026-12-02", "login": 111, "start_equity": 10000.0,
            "start_balance": 10000.0, "closed_count": 2,
            "realized_pnl": 55.0, "halted_loss": False,
            "profit_lock": False},
    "peak_equity": 10200.0, "halted_drawdown": False,
    "last_heartbeat": _fresh,
    "snapshot": {"ts": _fresh, "login": 111, "equity": 10150.0,
                 "balance": 10100.0, "currency": "USD"},
}), encoding="utf-8")
(_dashdir / "acc2.json").write_text(json.dumps({
    "version": 1, "positions": {},
    "day": {"date": "2026-12-02", "login": 222, "start_equity": 10000.0,
            "start_balance": 10000.0, "closed_count": 0,
            "realized_pnl": 0.0, "halted_loss": True, "profit_lock": False},
    "peak_equity": 10000.0, "halted_drawdown": False,
    "last_heartbeat": "2020-01-01T00:00:00+00:00",   # ancient -> STALE
    "snapshot": {"ts": "2020-01-01T00:00:00+00:00", "login": 222,
                 "equity": 9600.0, "balance": 9600.0, "currency": "USD"},
}), encoding="utf-8")
(_dashdir / ".hidden.tmp.json").write_text("{}", encoding="utf-8")

_fl = fleet_mod.collect_fleet(_dashdir, _now)
check("collect_fleet finds both accounts, skips tmp files", len(_fl) == 2)
_a1 = next(a for a in _fl if a["name"] == "acc1")
_a2 = next(a for a in _fl if a["name"] == "acc2")
check("acc1 summary: equity + live day pnl + open position",
      _a1["equity"] == 10150.0 and _a1["day_pnl"] == 150.0
      and _a1["open_count"] == 1
      and _a1["positions"][0]["symbol"] == "BTCUSD"
      and not _a1["stale"])
check("acc2 summary: loss halt flag + stale detection",
      _a2["loss_halt"] and _a2["stale"] and _a2["day_pnl"] == -400.0)
check("legacy live_state.json maps to a friendly name",
      fleet_mod.account_summary(_dashdir / "live_state.json")["name"] == "main")

_dg = fleet_mod.format_digest(_fl, _now)
check("digest covers every account + totals",
      "[acc1]" in _dg and "[acc2]" in _dg
      and "TOTAL eq $19,750" in _dg and "day -250.00" in _dg)
check("digest surfaces halt + stale flags",
      "LOSS HALT" in _dg and "STALE" in _dg)

import scripts.dashboard as dash
check("dashboard module imports; default bind is localhost:8090",
      dash.HOST == "127.0.0.1" and dash.PORT == 8090)
check("dashboard page is self-contained (auto-refresh + api fetch)",
      "/api/fleet" in dash.PAGE and "setInterval(tick, 10000)" in dash.PAGE)
check("runner has the fleet digest hook",
      hasattr(ra, "_send_digest") and ra.FLEET_DIGEST_MINUTES == 60.0)
shutil.rmtree(_dashdir, ignore_errors=True)

print("\n============================================================")
print(f"RESULT: {PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
