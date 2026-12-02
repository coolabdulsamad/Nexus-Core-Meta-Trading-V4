"""
config/settings.py
Single source of truth for Nexus Core Meta (V4) - the MetaTrader 5 edition.
Secrets come ONLY from environment / .env - never hardcode credentials here.

Lineage
-------
V4 carries over every evidence-calibrated constant from the Alpaca edition
(Nexus Core v3.6.5): the 1-hour brain, the measured quality distribution
(max q ever observed live = 0.480, so STRONG = 0.45), the memory-depth
scaling, the tolerance-mode confirmations, the rebuilt exit stack and the
loss cooldowns. What changes is the broker layer (MetaTrader 5) and the
asset universe (forex + crypto + metals instead of US stocks).

What V4 adds on top of the Alpaca edition
------------------------------------------
1. PORTFOLIO RISK ENGINE. Forex pairs share currencies: long EURUSD +
   long GBPUSD is a doubled USD-short. V4 tracks NET RISK PER CURRENCY
   across all open positions and refuses entries that push a currency
   past its cap, plus a hard cap on TOTAL open risk.
2. COST-AWARE EDGES. MT5 gives us the real spread on every bar. Entries
   are refused when the spread is abnormally wide, and a trade is only
   allowed when the TP distance is many multiples of the current spread
   (the Alpaca edition proved an edge the size of your costs is a
   guaranteed loss). Backtests charge spread + commission + swap.
3. SESSION INTELLIGENCE. Forex has no single "market open": there are
   Tokyo / London / New York sessions, a daily rollover (spread spikes,
   swap charged), and a weekend gap. V4 blackouts the rollover window,
   can refuse the dead hours per pair class, and optionally flattens
   forex before the weekend.
4. PER-ASSET-CLASS MEMORY. Forex, crypto and metals get separate Qdrant
   collections - a JPY carry unwind looks nothing like a BTC breakout,
   so the brain never recalls crypto states to judge a forex setup.
5. TRADE JOURNAL. Every position is journalled to Postgres with its
   full "why" (quality, regime, sentiment, memory depth) so weekly
   calibration (the v3.6.3 method) is a SQL query, not log archaeology.
6. NO TA-LIB. Indicators are pure pandas/numpy - Windows install is
   `pip install -r requirements.txt` and nothing else.
"""
import os
from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv()


class DatabaseSettings(BaseModel):
    # DATABASE_URL (if set) is used verbatim; otherwise the DB_* parts are
    # passed to psycopg2 as SEPARATE keyword arguments - a password that
    # contains @ : / % would corrupt a composed URL without percent-encoding.
    url: str = os.getenv("DATABASE_URL", "")
    host: str = os.getenv("DB_HOST", "localhost")
    port: int = int(os.getenv("DB_PORT", "5544"))  # 5432 belongs to the Alpaca edition
    user: str = os.getenv("DB_USER", "nexus")
    password: str = os.getenv("DB_PASSWORD", "change_me_strong_password")
    name: str = os.getenv("DB_NAME", "nexus_mt5")


class QdrantSettings(BaseModel):
    host: str = os.getenv("QDRANT_HOST", "localhost")
    port: int = int(os.getenv("QDRANT_PORT", "6644"))  # 6333 belongs to the Alpaca edition
    url: str = os.getenv("QDRANT_URL", "")          # set for remote/cloud Qdrant
    api_key: str = os.getenv("QDRANT_API_KEY", "")


class MT5Settings(BaseModel):
    # Leave login/password/server empty to use the account already logged
    # in inside the running MT5 terminal (recommended on your own machine).
    login: int = int(os.getenv("MT5_LOGIN", "0") or 0)
    password: str = os.getenv("MT5_PASSWORD", "")
    server: str = os.getenv("MT5_SERVER", "")
    terminal_path: str = os.getenv("MT5_TERMINAL_PATH", "")  # optional explicit terminal64.exe path
    # portable mode keeps the terminal's data inside its own install folder -
    # REQUIRED for >1 Python-driven terminal per machine (2026-12-02 fix:
    # without it only the first instance connects). Set "0" to opt out.
    terminal_portable: bool = os.getenv("MT5_TERMINAL_PORTABLE", "1") != "0"


class GlobalConfig:
    database = DatabaseSettings()
    qdrant = QdrantSettings()
    mt5 = MT5Settings()

    # ----- Data / timeframe -----
    # V4 keeps the 1-hour brain (the Alpaca edition proved 5-min recall has
    # no edge after costs - PF 0.41-0.74 - and hourly bars fixed it).
    BAR_MINUTES = 60
    BAR_SUFFIX = "_1h"
    LIVE_BARS_WINDOW = 300            # bars fetched per cycle (200 SMA + indicator warm-up)
    HISTORY_YEARS = 3                 # default backfill depth (MT5 gives deep H1 history for free)

    # ----- Universe (canonical names; broker suffixes auto-resolved) -----
    # MT5 brokers rename symbols (EURUSD.pro, EURUSDm, XAUUSD.a ...). The
    # connector discovers the real broker names at startup - you only ever
    # edit these canonical lists.
    FOREX_POOL = [
        # majors
        "EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD",
        # JPY crosses
        "EURJPY", "GBPJPY", "AUDJPY", "CADJPY", "CHFJPY", "NZDJPY",
        # EUR/GBP crosses
        "EURGBP", "EURAUD", "EURCAD", "EURNZD", "EURCHF",
        "GBPAUD", "GBPCAD", "GBPNZD", "GBPCHF",
        # commodity-bloc crosses
        "AUDCAD", "AUDCHF", "AUDNZD", "CADCHF", "NZDCAD", "NZDCHF",
    ]
    METALS_POOL = ["XAUUSD", "XAGUSD"]
    CRYPTO_POOL = ["BTCUSD", "ETHUSD", "SOLUSD", "XRPUSD",
                   "LTCUSD", "BCHUSD", "ADAUSD", "DOGEUSD"]
    INDICES_POOL: list = []           # e.g. ["US30", "NAS100", "SPX500"] - enable deliberately

    # ----- Trade allowlist (LIVE TRADING only) -----
    # Empty = trade every pool symbol. Non-empty = trade ONLY these.
    # Data pump / backfill / memory keep running for ALL pools either way,
    # so paused symbols keep learning and can be re-admitted later.
    #
    # 2026-11-01 decision, FULL live record (7 weeks, 123 deduped closes):
    #   BTCUSD        17 trades, 14 wins, +$1,482.13  <- the only durable edge
    #   EVERYTHING else: 106 trades, 51 wins, -$3,718.82
    # October autopsy: the Oct-04 4-symbol allowlist stopped the random
    # bleeding, but the 3 forex crosses flipped negative hard
    # (NZDCAD -$295, EURAUD -$227, AUDUSD -$177 in Oct) while BTCUSD made
    # +$631.87 the same month. Their September "+$169 combined" was never
    # a real edge. Concentrate on the one symbol that pays.
    # Override in .env as a comma list, e.g. TRADE_ALLOWLIST=BTCUSD,AUDUSD
    # or TRADE_ALLOWLIST= (empty = back to all pools).
    TRADE_ALLOWLIST = [s.strip().upper()
                       for s in os.getenv(
                           "TRADE_ALLOWLIST",
                           "BTCUSD").split(",")
                       if s.strip()]

    # ----- Broker naming aliases -----
    # Some brokers rename instruments ENTIRELY (not just suffixes):
    # XM calls gold "GOLD" and silver "SILVER". The resolver tries the
    # canonical name first, then each alias in order, then suffix-stripped
    # fuzzy matching. Keys are canonical pool names.
    SYMBOL_ALIASES = {
        "XAUUSD": ["GOLD", "XAU/USD", "XAUUSD_i"],
        "XAGUSD": ["SILVER", "XAG/USD", "XAGUSD_i"],
    }

    # ----- Universe management -----
    UNIVERSE_MODE = os.getenv("UNIVERSE_MODE", "manual")  # 'manual' = watch ALL active | 'auto' = daily top-N
    TOP_N_SYMBOLS = 6
    SELECTOR_ATR_PCT_MIN = 0.0008     # forex is less volatile than stocks; wider acceptance band
    SELECTOR_ATR_PCT_MAX = 0.030

    # ----- Brain (case-based memory) -----
    FORWARD_HORIZON_HOURS = 4         # prediction target: 4 x 1h bars ahead
    MEMORY_NEIGHBORS = 100            # k nearest states retrieved
    MEMORY_MIN_AGE_MINUTES = (FORWARD_HORIZON_HOURS + 1) * 60  # look-ahead guard

    # Multi-horizon labels (Phase 4c). The memory stores one forward return
    # per horizon; BRAIN_LABEL_HORIZON picks which label verdicts use.
    # The look-ahead guard SCALES with the label: a 24h outcome is only
    # knowable 24h later, so horizon h excludes neighbors younger than
    # (bars(h) + 1) hours relative to decision time. Never shorten this.
    BRAIN_LABEL_HORIZONS = ("4h", "12h", "24h")   # labels stored in memory
    BRAIN_LABEL_HORIZON = "4h"                     # label the brain trades on
    BRAIN_LABEL_BARS = {"4h": FORWARD_HORIZON_HOURS, "12h": 12, "24h": 24}
    BRAIN_LABEL_PAYLOAD_KEY = {"4h": "fwd", "12h": "fwd_12h", "24h": "fwd_24h"}

    MIN_NEIGHBOR_SIMILARITY = 0.50    # cosine floor
    MIN_NEIGHBOR_AGREEMENT = 0.55     # weighted majority (0.5 = coin flip)
    REGIME_FILTER_ENABLED = True
    BUY_THRESHOLD = 0.52              # HOLD zone between 0.48 and 0.52
    SELL_THRESHOLD = 0.48
    PCA_COMPONENTS = 64
    # V4: one memory collection per asset class (market_memory_60m_forex,
    # market_memory_60m_crypto, ...). A BTC breakout is not evidence for EURUSD.
    MEMORY_PER_ASSET_CLASS = True

    # ----- Sentiment -----
    USE_REAL_SENTIMENT = True         # FinBERT on real headlines (live only)
    SENTIMENT_BIAS = 0.05
    SENTIMENT_IN_BACKTEST = False     # keep bias OFF in backtests (honesty)
    # Symbols whose sentiment NewsAPI can actually find (crypto majors, gold).
    # Forex pairs rarely produce usable headlines -> sentiment stays 0.0 and
    # the sentiment vetoes simply don't engage on them (by design).
    SENTIMENT_KEYWORDS = {            # canonical symbol -> news query
        "BTCUSD": "bitcoin", "ETHUSD": "ethereum", "SOLUSD": "solana",
        "XRPUSD": "ripple xrp", "XAUUSD": "gold price", "XAGUSD": "silver price",
    }

    # ----- Entry quality gate (v3.6.3-calibrated on 39,570 live readings) -----
    ENTRY_CONVICTION_MARGIN = 0.015   # min |prob - 0.5|
    MIN_SIGNAL_QUALITY = 0.35         # the 0.20-0.24 "weak" band had no edge
    QUALITY_MEMORY_REF_N = 80         # quality scaled by min(1, n/this)
    QUALITY_STRONG = 0.45             # ~p95 of the observed live range
    QUALITY_MEDIUM = 0.35
    CRYPTO_MIN_SIGNAL_QUALITY = 0.25  # crypto quality runs structurally lower

    # ----- Signal-strength position sizing -----
    RISK_PCT_STRONG = 0.020           # % of per-symbol slice risked to the stop
    RISK_PCT_MEDIUM = 0.010
    RISK_PCT_WEAK = 0.005
    NOTIONAL_CAP_PCT = 3.0            # max notional per position, x slice (was
                                      # 0.75 - it strangled tight-stop forex to
                                      # ~$20 R while crypto carried full risk)
    NOTIONAL_CAP_ABS = 75000          # absolute $ cap per position

    # ----- LIVE position sizing (2026-12-02: 2%, user-approved) -----
    # Live entries size directly in % of EQUITY via live_risk_pct() (the
    # backtester keeps the per-symbol slice ladder above for comparability).
    # History: 2026-11-02 set 1% after the slice ladder gave only ~0.4% on
    # the $10k account. After November's proof (9 trades, 7W/2L, +2.24R,
    # worst drawdown -0.40R) the user approved doubling to 2%: one +1R win
    # = $200 = 2x the $100 daily target, two -1R losses = the $400 daily
    # loss limit (2:1 day ratio intact). This is the sane ceiling - do NOT
    # raise past this without a much larger live sample.
    LIVE_RISK_PCT_STRONG = float(os.getenv("LIVE_RISK_PCT_STRONG", "0.02"))
    LIVE_RISK_PCT_MEDIUM = 0.01
    LIVE_RISK_PCT_WEAK = 0.005
    MAX_TRADE_RISK_PCT_OF_EQUITY = float(os.getenv(
        "MAX_TRADE_RISK_PCT_OF_EQUITY", "0.02"))  # hard ceiling: one trade
                                      # never risks more than 2% of equity,
                                      # any class (0.5% -> 1% -> 2%, raised
                                      # with the live equity ladder above)

    # ----- Entry analysis gates (the Alpaca edition's post-mortems) -----
    SENTIMENT_VETO_LONG = -0.60       # sent <= this -> no LONG (extreme fear)
    SENTIMENT_VETO_SHORT = 0.60       # sent >= this -> no SHORT (extreme euphoria)
    TOXIC_REGIME_SENT = -0.30         # trend_down AND sent <= this -> veto LONG at ANY quality
    TREND_REGIME_MIN_QUALITY = 0.45   # counter-regime entries must be STRONG
    CRYPTO_MOMENTUM_GATE = True       # crypto LONG needs price > sma200 AND 24h return > 0

    # ----- Entry confirmation layer (tape must agree; tolerance mode) -----
    ENTRY_BAR_CONFIRM_ENABLED = True
    ENTRY_BAR_CONFIRM_TOLERANCE_ATR = 0.5   # only a STRONG counter-bar blocks
    ENTRY_VWAP_CONFIRM_ENABLED = True
    ENTRY_VWAP_CONFIRM_TOLERANCE_ATR = 0.5  # only block when DEEPLY wrong side of VWAP
    ENTRY_NO_CHASE_ENABLED = True
    ENTRY_NO_CHASE_MAX_RANGE_ATR = 1.5
    ENTRY_ADX_MIN = 20.0              # with-trend entries need a real trend (0 = off)
    # Execution-time placement (LIVE ONLY - the backtest fills at next bar
    # open by construction; live fills at a tick 20-60s after the signal
    # bar, and the market can run away in that minute):
    ENTRY_MAX_SIGNAL_DRIFT_ATR = 0.30 # skip if the live price moved more than
                                      # this from the signal bar's close, either
                                      # way (chasing a runaway OR tape already
                                      # contradicting the fresh signal)
    ENTRY_LIVE_SPREAD_MAX_MULT = 2.0  # skip if the LIVE spread > 2x the bar's
                                      # 20-bar median (hour-boundary spikes)

    # ----- Cost guards (NEW - forex edge lives or dies here) -----
    SPREAD_FILTER_ENABLED = True
    SPREAD_MAX_MULT_OF_MEDIAN = 2.5   # refuse entries while spread > 2.5x its own 20-bar median
    MIN_TP_TO_SPREAD_MULT = 6.0       # TP distance must be >= 6x current spread, else skip
    DEFAULT_COMMISSION_PER_LOT = 0.0  # per side, account currency; set to your broker's (e.g. 3.5)
    SWAP_MODEL_IN_BACKTEST = True     # charge triple-swap Wednesday, approximated from config below
    ASSUMED_SWAP_POINTS_PER_DAY = -2.0  # conservative default when the broker spec is unavailable

    # ----- Forex session intelligence (NEW; all hours UTC) -----
    SESSION_FILTER_ENABLED = True
    # Dead zone: after NY close, before Tokyo wakes. Spreads widen, moves fade.
    DEAD_HOURS_UTC = (21, 24)         # no new entries 21:00-24:00 UTC
    ASIAN_THIN_HOURS_UTC = (0, 7)     # non-Asia pairs (no JPY/AUD/NZD) skip 00:00-07:00 UTC
    ROLLOVER_BLACKOUT_MINUTES = 20    # around 21:00 UTC (5pm ET): spread spike + swap
    WEEKEND_FLAT_ENABLED = True       # forex/metals: no fresh entries late Friday ...
    FRIDAY_NO_ENTRY_UTC_HOUR = 17     # ... after this hour Friday ...
    FRIDAY_FLATTEN_UTC_HOUR = 20      # ... and open forex/metal positions are closed at this hour
    SUNDAY_OPEN_BLACKOUT_MINUTES = 30 # spread chaos at the weekly reopen

    # ----- Loss cooldowns (the ETH 3-stops-in-7h fix) -----
    COOLDOWN_AFTER_CLOSE_BARS = 3
    LOSS_COOLDOWN_HOURS = 24          # after a STOP_LOSS, symbol banned this long
    REPEAT_LOSS_WINDOW_DAYS = 7       # 2 stop-outs inside this window ...
    REPEAT_LOSS_COOLDOWN_HOURS = 72   # ... bans the symbol this long

    # ----- Symbol performance gate (LIVE-ONLY overlay, not in backtests) -----
    # Rolling per-symbol R scorecard: a symbol that keeps losing real money
    # is paused until its in-window record recovers, instead of being re-fed
    # every cooldown. Sep 12-27 evidence: BTCUSD/ETHUSD went 10/10 (+$1,234)
    # while LTCUSD/XAGUSD/ADAUSD went 0/4 (-$1,327) - the brain clearly has
    # per-symbol skill, so let realized performance vote on the universe.
    SYMBOL_PERF_GATE_ENABLED = True
    SYMBOL_PERF_WINDOW_DAYS = 14      # rolling scorecard window
    SYMBOL_PERF_MIN_TRADES = 3        # need at least this many closes in-window ...
    SYMBOL_PERF_BLOCK_R = -1.5        # ... with total R at/below this -> paused

    # ----- Trade structure (1h recalibration) -----
    STOP_ATR_MULT = 2.0               # stop distance = 2 x ATR(1h)
    REWARD_RISK_RATIO = 1.5           # TP = 1.5R (3 x ATR)
    SLIPPAGE_BPS = 0.5                # basis points per fill (0.5bp = 0.005%); costs.py divides by 10000
    TIME_LIMIT_BARS = 16              # TP needs 3 ATR - give it 16h
    COOLDOWN_BARS = 3
    ORDER_FILL_RETRIES = 3            # MT5 requotes happen; retry with fresh price
    DEVIATION_POINTS = 20             # max slippage on market orders

    # ----- SMA exit (DISABLED - structurally guaranteed-loss) -----
    SMA_EXIT_ENABLED = False
    SMA_EXIT_BUFFER_ATR = 0.25
    SMA_EXIT_CONFIRM_BARS = 2

    # ----- Profit locking (exit stack v2, 2026-09-12 retune) -----
    # Week-1 demo evidence: with the old ladder (ratchet +1.5 -> +0.5,
    # trailing armed at +2.5 trailing 2.5 behind while the TP sits at +3.0)
    # the trailing stop could NEVER beat the TP - it fired 0 times in 53
    # trades, and 0 breakeven locks happened. Trades routinely round-tripped
    # +1 ATR back to the full -2 ATR stop. The v2 ladder engages protection
    # from +1 ATR onward so a trade that was meaningfully right can no
    # longer come back to a full loss.
    ENABLE_PROFIT_DRAWDOWN_PROTECTION = True
    BREAKEVEN_LOCK_ARM_ATR = 1.0      # peak >= +1 ATR -> stop to entry + PLUS
    BREAKEVEN_LOCK_PLUS_ATR = 0.10    # lock a hair above entry (covers costs)
    RETRACEMENT_ARM_ATR = 1.5         # arm the lock after +1.5 ATR peak (was 2.0)
    RETRACEMENT_KEEP_PCT = 0.50       # exit if profit falls below 50% of peak
    PROFIT_RATCHET_ATR = 1.5          # rung 1: at +1.5 ATR lock entry + 0.5 ATR
    RATCHET_LOCK_ATR = 0.50
    PROFIT_RATCHET_2_ATR = 2.0        # rung 2: at +2.0 ATR lock entry + 1.0 ATR
    RATCHET_2_LOCK_ATR = 1.00
    TRAILING_STOP_ACTIVATE_ATR = 1.75 # hard trailing starts at +1.75 ATR (was
                                      # 2.5 - unreachable before the +3 ATR TP)
    TRAILING_STOP_DISTANCE_ATR = 0.75 # trail 0.75 ATR behind the peak (was 2.5,
                                      # which trailed at breakeven = useless)
    SCALE_OUT_ENABLED = True          # sell 1/3 at +1 ATR and 1/3 at +2 ATR, trail the rest
    SCALE_OUT_1_ATR = 1.0
    SCALE_OUT_2_ATR = 2.0
    SCALE_OUT_PCT = 0.33
    # In-trade re-analysis: the brain re-judges every open position each cycle
    FLIP_EXIT_PROFIT_ATR = 0.25       # brain flips against + profit >= this -> exit NOW
    FLIP_TIGHTEN_UNDERWATER = True    # brain flips against while underwater -> tighten stop
    FLIP_TIGHTEN_STOP_ATR = 0.75      # ... to this ATR distance (was hardcoded 1.0)
    ENABLE_TIME_PARTIAL = True
    TIME_PARTIAL_BARS = 12
    TIME_PARTIAL_PROFIT_ATR = 0.5

    # ----- Portfolio risk engine (NEW) -----
    MAX_POSITIONS = 5
    SLICE_PCT_OF_EQUITY = 0.20        # per-symbol slice = equity x this (5 slots x 0.20 = 100%)
    CAPITAL_PER_SYMBOL = 100000.0     # absolute slice cap
    BUYING_POWER_USAGE_CAP = 0.95
    TOTAL_OPEN_RISK_PCT = 0.05        # sum of (qty x stop distance) over ALL positions <= 5% equity
    CURRENCY_RISK_CAP_PCT = 0.025     # net risk per single CURRENCY (EUR, USD, JPY...) <= 2.5% equity
    CORRELATION_CAP_ENABLED = True    # block entries that stack same-direction correlated risk

    # ----- Position adoption & honest sizing -----
    ADOPT_BROKER_POSITIONS = True     # adopt positions found at startup/restart (by magic OR orphan)
    ADOPTED_TIME_LIMIT_ENABLED = True
    MAGIC_BASE = 860001               # our orders carry magic MAGIC_BASE + stable symbol code
    ADOPT_FOREIGN_POSITIONS = False   # positions with magic=0/manual: alert, don't adopt (default)

    # ----- Daily guards (account-wide, not per-symbol - forex book is one book) -----
    DAILY_LOSS_LIMIT_PCT = 0.05       # stop opening after -5% day (backstop)
    DAILY_PROFIT_TARGET_PCT = 0.02    # +2% day -> stop opening new trades (0 = disabled)
    DAILY_TARGET_LOCK_BREAKEVEN = True
    # USD guards (the ones the operator actually sets; env-overridable).
    # Measured on EQUITY vs the day's start equity, so floating profit counts.
    # 2026-11-01: target lowered 200 -> 100 (operator preference: bank small,
    # CONSISTENT green days rather than swinging for bigger ones; on the
    # BTCUSD-only book a +$100 day is the common case, hit 6x in October).
    DAILY_PROFIT_TARGET_USD = float(os.getenv("DAILY_PROFIT_TARGET_USD", "100"))
    DAILY_TARGET_CLOSE_ALL = True     # target hit -> CLOSE EVERYTHING, done for the day
    # ... but if the close-out LANDS below the target (slippage between the
    # floating trigger and the fills: Sep 28 triggered at +$200.81, banked
    # +$161.33), release the lock and keep trading until +target is actually
    # banked - otherwise the day ends short AND locked, the worst of both
    DAILY_TARGET_RECHECK_AFTER_CLOSE = True
    # 2026-11-01: 400 -> 200 to keep the day-level ratio sane against the
    # $100 target: one bad day costs 2 good days, not 4. BTCUSD's worst
    # observed days were -$227 / -$268, so $200 still caps real damage.
    DAILY_LOSS_LIMIT_USD = float(os.getenv("DAILY_LOSS_LIMIT_USD", "400"))  # 0 = off
                                      # 2026-12-02: 200 -> 400 with the move
                                      # to 2% risk/trade (two -1R losses =
                                      # the daily limit; still 2x target)
    # loss limit hit -> CLOSE EVERYTHING too: the day is capped at the limit
    # instead of bleeding on with entries blocked (Sep 14 evidence: positions
    # kept open after the limit lost another -$260; day ended -$745)
    DAILY_LOSS_CLOSE_ALL = True

    # ----- Circuit breakers -----
    MAX_DRAWDOWN_PCT = 0.10
    VOLATILITY_FILTER_ENABLED = True
    VOLATILITY_RATIO_MAX = 3.0        # ATR vs its 50-bar average

    # ----- Live observability -----
    POSITION_HEARTBEAT_BARS = 4       # Telegram status card every N bars per open trade
    TRAIL_ALERT_STEP_ATR = 0.25       # alert each time the trail ratchets meaningfully
    TELEGRAM_HEARTBEAT_CYCLES = 6     # equity heartbeat every N cycles (~30 min at 300s)
    TELEGRAM_EOD_REPORT = True

    # ----- Data freshness -----
    MAX_DATA_AGE_SECONDS = 7200       # 1h bars: accept up to 2h old
    DATA_FETCH_TIMEOUT = 30

    # ----- Daily self-maintenance -----
    DAILY_MAINTENANCE_ENABLED = True  # trader auto-runs pump + Qdrant outcome sync
    DAILY_MAINTENANCE_UTC_HOUR = 22   # after NY close / rollover, before Asia
    MAINTENANCE_SYNC_DAYS = 10        # incremental outcome sync window
    MAINTENANCE_TIMEOUT_SECONDS = 3600

    # ----- Backtesting -----
    BACKTEST_INITIAL_CAPITAL = 10000.0
    WALK_FORWARD_ENABLED = True       # memory is rebuilt as-of each fold (no future leakage)

    # ----- Notifications -----
    TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
    TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

    # ----- Live trading (Phase 5) -----
    # DRY_RUN is the master safety switch. It is ON unless the env var is
    # literally "false" - any other value (empty, "true", "1", typo) keeps
    # order sending OFF. The live trader journals every decision either way.
    DRY_RUN = os.getenv("DRY_RUN", "true").strip().lower() != "false"
    LIVE_STATE_PATH = os.getenv("LIVE_STATE_PATH", "state/live_state.json")
    # Multi-account (2026-12-02): scripts/run_accounts.py spawns one bot
    # instance per funded account. Each instance gets its own name (shown
    # in Telegram + logs), state file and log dir via env overrides.
    ACCOUNT_NAME = os.getenv("ACCOUNT_NAME", "")
    # Fleet visibility (2026-12-02): how often the multi-account runner
    # sends ONE combined Telegram digest covering every account (minutes,
    # 0 = off), and the local dashboard bind. Both are read-only features -
    # they watch state files, they never touch trading.
    FLEET_DIGEST_MINUTES = float(os.getenv("FLEET_DIGEST_MINUTES", "60"))
    DASHBOARD_HOST = os.getenv("NEXUS_DASH_HOST", "127.0.0.1")
    DASHBOARD_PORT = int(os.getenv("NEXUS_DASH_PORT", "8090"))
    LIVE_MANAGE_EVERY_SECONDS = 15    # position-management cadence (tick-based
                                      # exits); 2026-12-02: 60 -> 15 so trails,
                                      # flip-exits and retracement exits react
                                      # within seconds, not a minute (user ask)
    # daily guards (equity-based) are re-evaluated THIS often - a fast crypto
    # move can cross the USD target/limit inside one 60s manage cycle, and
    # the operator asked guards to act immediately, not "within a minute"
    GUARD_CHECK_SECONDS = 15
    LIVE_ENTRY_DELAY_SECONDS = 20     # after the hour: let the broker finalize the closed bar
    HEARTBEAT_SECONDS = TELEGRAM_HEARTBEAT_CYCLES * 300  # ~30 min at the old 300s cadence

    # ----- Misc -----
    WIN_RATE_WINDOW = 20


config = GlobalConfig()
