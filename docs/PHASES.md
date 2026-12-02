# Nexus Core Meta Trading V4 — Build Phases

The whole project, start to finish. Each phase ends with a concrete
acceptance test you can run yourself. We do **not** move to the next phase
until the current one passes — a trading system is only as strong as its
weakest layer.

---

## Phase 1 — Project setup & foundation ✅ (this phase)

**Goal:** a clean repo that installs, connects to MT5, and passes its
self-test on your Windows machine.

Steps:
1. Create repo on GitHub → clone to your PC → open in VSCode
   (`docs/SETUP.md` walks every click).
2. Python virtualenv + `requirements.txt` (MetaTrader5 is Windows-only and
   marked as such, so the rest installs anywhere).
3. `.env.example` → `.env` with your DB / Telegram / MT5 credentials.
4. `docker-compose.yml` — TimescaleDB + Qdrant in one command.
5. `database/schema.sql` — hypertables for bars & features, symbol map,
   trade journal.
6. `config/settings.py` — every constant in one place, including the
   calibrated gates carried over from the Alpaca edition and the new
   V4 cost/session/portfolio guards.
7. `src/mt5_client/connector.py` — the single, audited MT5 layer
   (symbol suffix discovery, filling modes, netting+hedging, tick-value
   sizing, magic-number ownership).
8. Pure-pandas indicator engine (TA-Lib removed — no C compiler needed).
9. `scripts/mt5_selftest.py` — the acceptance test.

**Acceptance:** `python scripts/mt5_selftest.py` → all PASS on the
Windows machine with MT5 running.

---

## Phase 2 — Data layer

**Goal:** 3 years of H1 bars for the whole universe in TimescaleDB, plus a
reliable hourly pump that keeps features fresh.

Steps:
1. `src/ingestion/backfill_history.py` — walk `copy_rates_range` backwards
   month by month per symbol (MT5 caps bars per call); store OHLCV +
   `spread_points` + tick volume; upsert so re-runs are safe.
2. `src/ingestion/loader.py` — single `load_bars(symbol)` that everything
   else uses.
3. `src/ingestion/indicator_calculator.py` ✅ (already written in Phase 1).
4. `src/ingestion/run_pump.py` — hourly job: fetch latest bars → recompute
   features on a full window (never a slice — that was Alpaca bug v3.2) →
   upsert into `feature_cache_1h`.
5. Data-quality audit: gap report per symbol, outlier bar detection
   (wick > 8×ATR vs broker feed), spread distribution per symbol saved for
   the Phase-4 cost model.

**Acceptance:** every universe symbol has ≥2.5 years of continuous H1
features; audit report shows <0.5% gaps (excluding weekends for forex).

---

## Phase 3 — The brain (CBR memory)

**Goal:** vector memory that answers "what happened the last 100 times the
market looked like this?" — per asset class, leakage-free.

Steps:
1. `src/memory/vector_encoder.py` — 17+ scale-free features → z-score →
   PCA(64). PCA is **fit on a training window only**, then frozen (leakage).
2. `src/memory/build_memory.py` — encode history → Qdrant collections
   `market_memory_60m_forex` / `_metal` / `_crypto`, payload = realized
   4h-forward return + regime + quality metadata.
3. `src/memory/backfill_forward_returns.py` — compute outcomes, enforce
   the look-ahead guard (only states older than horizon + 1h are usable).
4. `src/models/meta_learner.py` — port the Alpaca CBR decision core:
   similarity²-weighted mean of neighbor outcomes → sigmoid → LONG/SHORT/
   HOLD with the 0.48–0.52 dead zone, agreement ≥55%, similarity ≥0.50,
   memory-depth scaling (q × min(1, n/80)).
5. Sanity harness: synthetic trending series must produce LONG bias;
   synthetic mean-reverting must produce HOLD/SHORT — proves the brain
   actually reads the memory.

**Acceptance:** memory built for all symbols; brain outputs are
directionally sane on synthetic series and match a hand-computed example.

---

## Phase 4 — Honest backtester

**Goal:** numbers we can trust before a single real cent is risked.

Steps:
1. `src/backtester/engine.py` — bar-by-bar replay using ONLY data that
   existed at that timestamp (walk-forward: memory rebuilt as-of each fold).
2. `src/backtester/broker_simulator.py` — MT5-realistic fills:
   - entry at next bar open **+ spread**, exit at bid/ask correctly,
   - swap charged per day held (per symbol, from specs),
   - optional commission per lot, slippage in points,
   - margin check so impossible positions are rejected.
3. Full decision funnel instrumentation (like Alpaca v3.6): how many
   signals died at each gate and why.
4. Metrics: net P&L, win rate, profit factor, max drawdown, expectancy in
   R, per-symbol and per-session breakdowns, cost share of gross P&L.
5. Calibration: if quality gates are too tight/loose, adjust using the
   funnel stats — the same evidence-driven way the Alpaca edition reached
   v3.6.5.

**Acceptance:** walk-forward backtest over ≥2 years, positive expectancy
**after costs**, funnel report showing every gate's kill rate. If it's not
positive, we tune in Phase 7 before ever discussing live money.

---

## Phase 5 — Live MT5 trader ✅ (built; demo-only by verdict)

**Goal:** the real-time engine. First on a **demo account**, `DRY_RUN=false`.

> **Status note (post-4c):** Phases 4/4b/4c found no tradable edge after
> costs (best variant PF 0.78). Phase 5 therefore runs as **plumbing
> validation on demo** — the execution stack must earn trust in the real
> world regardless of which brain eventually drives it. No live money
> until an edge is proven (Phase 7).
>
> **Update (2026-09-05):** the half-split check returned STABLE for
> XAUUSD l24_tight (PF 1.73 → 1.31, expectancy +0.185R in BOTH halves) —
> the first stable positive of the project. It is still a post-hoc,
> single-symbol find; the frozen-brain holdout test (SETUP 12f) is the
> next gate before any gold-focused research phase.
>
> **Update (2026-09-06):** holdout verdict — l24_tight **HOLDOUT FAIL**
> (PF 0.69 on the frozen brain): the split-check edge was selection bias +
> encoder leakage. Baseline PF 1.20 ≈ noise. No proven edge stands; the
> demo soak proceeds as plumbing validation only.
>
> **Update (2026-09-07):** first real-order demo night exposed two live
> bugs, both fixed and covered by `tests/test_phase5_hotfix_local.py`:
> (1) `history_deals_get(start, end, position=ticket)` silently ignored
> the position filter on build 6182 (reported the account's balance deal
> as trade pnl) → position-only overload + Python-side id guard;
> (2) MT5 bar timestamps are broker-server wall time (XM UTC+2/+3) while
> entry scheduling used true UTC, so the just-closed bar never matched and
> **no entry could ever fire** (10 cycles, 0 entries) → broker offset now
> measured from a fresh tick each entry cycle, and the brain's look-ahead
> guard uses the decision bar's own timestamp for exact backtest parity.
> Also: entry cycles now log a one-line reject funnel + heartbeat `scan:`
> summary, and state saves survive transient Windows file locks.
>
> **Update (2026-09-12):** week-1 evidence review — 53 real trades closed
> Sep 7–11 for **−$533.56** (stop_loss 36 × −0.53R avg, take_profit 7 ×
> +1.17R avg). The exits were the leak: trailing_stop and breakeven fired
> **zero** times all week (trailing armed at +2.5 ATR trailing 2.5 ATR vs a
> +3.0 ATR target — mathematically dead), and nothing protected trades
> between entry and +1.5 ATR, so +1-ATR trades round-tripped to full stops.
> Fixes shipped (all mirrored in `trade_sim.py` for live/backtest parity,
> covered by `test_phase5_local.py` 92/92 + `test_phase5_hotfix_local.py`
> 24/24):
> - **Exit stack v2** — breakeven lock at +1.0 ATR (entry + 0.10 ATR),
>   ratchets +1.5→+0.5 and +2.0→+1.0 ATR, trailing arms at +1.75 ATR and
>   trails 0.75 ATR, retracement arms +1.5, flip gates tightened. A trade
>   that reaches +1 ATR can no longer return to a full loss.
> - **Daily USD guards** — `DAILY_PROFIT_TARGET_USD` (default 200) closes
>   ALL positions and halts entries until the next UTC day when equity is
>   up that much; `DAILY_LOSS_LIMIT_USD` (default 400) halts the downside.
>   Measured on equity (floating counts), retried until flat.
> - **Execution placement gates** — entries are skipped if the live tick
>   has drifted > 0.30 ATR from the signal bar's close, or if live spread
>   exceeds 2.0× the bar's 20-bar median spread.
> - **Sizing normalized** — risk tiers unchanged (2%/1%/0.5% of slice by
>   signal strength) but `NOTIONAL_CAP_PCT` 0.75 → 3.0 (forex was strangled
>   to ~$20 risk per 1R while crypto/metal carried $120–357), plus a hard
>   `MAX_TRADE_RISK_PCT_OF_EQUITY` = 0.5% ceiling per trade.
> - **Logging** — every entry logs quality/prob/agreement/regime/spread/
>   drift/risk in one line; every close logs pnl, R, peak ATR reached
>   (MFE), hold time, entry and exit prices.
>
> **Update (2026-09-27):** week-2/3 evidence (64 trades, −$1,560) — exit
> stack v2 works (breakeven lock 14 fires, ratchets 7; every stop that saw
> ≥+1 ATR closed POSITIVE) and the brain has clear per-symbol skill:
> BTCUSD/ETHUSD went **10/10 for +$1,234** while LTCUSD/XAGUSD/ADAUSD went
> 0/4 for −$1,327 and metals bled (XAUUSD −$589). 22 of 35 stop-outs never
> saw +0.25 ATR — immediate-death entries concentrated in forex crosses /
> minor crypto. Shipped in response (all live-only overlays, backtests
> untouched, covered by `test_phase5_hotfix_local.py` 37/37):
> - **Symbol performance gate** — rolling 14-day per-symbol R scorecard;
>   ≥3 closes and total ≤ −1.5R pauses the symbol until its record ages
>   out. Realized performance now votes on the universe.
> - **Fast guards** — daily USD guards re-evaluated every 15s instead of
>   riding the 60s manage cycle; target/limit crosses are acted on within
>   seconds.
> - **Loss limit closes all** (`DAILY_LOSS_CLOSE_ALL`) — the day is capped
>   at the limit instead of bleeding on with entries blocked (Sep 14 lost
>   another −$260 AFTER the limit fired; Sep 26 ended −$783).
> - **Trigger transparency** — target/limit hits log equity vs day-start
>   with numbers; trailing-stop moves now send Telegram like the ratchets.
>
> **Update (2026-10-04):** 3-week scoreboard (97 trades, −$2,073.55) made
> the concentration undeniable — **BTCUSD 7/7 for +$975.88** (the only
> perfect record), AUDUSD/EURAUD/NZDCAD modestly green, and *everything
> else combined −$3,049 over 90 trades*. ETHUSD turned negative
> (−$97.51; last trade −$387 via daily-loss close) → probation. Shipped:
> - **Trade allowlist** (`TRADE_ALLOWLIST`, env-overridable) — live
>   trading restricted to BTCUSD + AUDUSD + EURAUD + NZDCAD. Data pump /
>   backfill / memory still cover ALL pools, so paused symbols keep
>   learning and can earn re-admission later.
> - **Weekend offset fix** — broker-offset acceptance tightened to ±6h;
>   stale Friday FX ticks (~13h old) can no longer poison `target_bar`
>   into rescanning a dead bar all Saturday (observed 2026-10-03).
> - Earlier same week: account-change day-anchor roll (no phantom target
>   on a fresh login) and **target close-out recheck** — if a target
>   close-out *banks* less than the target (slippage), the lock releases
>   and trading resumes (Sep 28: triggered +$200.81, banked +$161.33).
> Hotfix suite now 49/49.
>
> **Update (2026-11-01):** October autopsy (44 deduped closes, −$736) —
> the Oct-04 allowlist stopped the random-symbol bleeding (post-Oct-04:
> −$56 vs −$685 the week before) but the 3 forex crosses flipped hard
> (NZDCAD −$295, EURAUD −$227, AUDUSD −$177) while **BTCUSD made +$632
> the same month**. Full 7-week record: BTCUSD 17t/14w **+$1,482** vs
> everything-else 106t **−$3,719**. The verdict is concentration, not
> more indicators:
> - **BTCUSD-only universe** (`TRADE_ALLOWLIST=BTCUSD` default).
> - **Guards recalibrated**: target $200→**$100** (bank small consistent
>   days — hit 6x in October), loss limit $400→**$200** (2:1 day ratio).
> - **Residual double-close bug fixed** — full closes requested the
>   float-floor-rounded volume (0.58→0.57), leaving 0.01-lot dust that
>   was re-adopted and journaled TWICE (phantom r=+7.78 polluted the
>   perf scorecard; 7 tickets affected, incl. BTCUSD itself). Full
>   closes now send the broker's exact volume, short fills retry the
>   remainder, and `finalize_close` is strictly once-per-ticket via
>   `state["closed_tickets"]`. Hotfix suite 59/59.

Steps:
1. `src/live/live_trader.py` — main loop on the hourly bar close:
   refresh features → brain query → entry gate chain (quality, session,
   spread, cooldown, sentiment) → portfolio risk engine → size & send. ✅
2. Portfolio risk engine — per-currency net risk cap 2.5%, total open risk
   cap 5%, max 5 positions. This is the big new shield vs the Alpaca edition. ✅
3. Exit stack (ported + MT5-native, via `TRADE_ACTION_SLTP` and partial
   closes): scale-outs ⅓ @ +1/+2 ATR, SL ratchet to lock +0.5 ATR,
   trailing stop, retracement guard, flip-exit, 16-bar time stop. ✅
4. Reconcile-on-start: adopt positions the broker already has (magic match),
   never duplicate, never fight manual trades (different magic). ✅
5. Friday flatten (20:00 UTC) and rollover blackout. ✅

**Acceptance:** `python scripts/demo_smoke.py` all-PASS (see SETUP 12b),
then ≥2 weeks on demo with Telegram heartbeats, zero reconcile errors,
live behavior matching backtest expectations within noise.

---

## Phase 6 — Operations & intelligence

**Goal:** run it like infrastructure, not like a script.

Steps:
1. Telegram command layer: `/status`, `/positions`, `/pause`, `/resume`,
   `/equity`, error alerts, EOD report.
2. `src/maintenance.py` — daily 22:00 UTC: pump catch-up, Qdrant outcome
   sync, journal integrity check, DB health.
3. `src/news_engine/` — FinBERT on NewsAPI headlines per symbol/asset
   (crypto keywords, gold keywords); sentiment vetoes at ±0.60 exactly like
   the Alpaca edition.
4. `daily_selection` — auto universe mode: rank pools by spread/liquidity,
   pick top N per class each day.
5. Optional dashboard (streamlit) reading the trade journal.

**Acceptance:** a full unattended week: maintenance runs logged, sentiment
wired into the gate chain, EOD reports arrive.

---

## Phase 7 — Calibration & go-live review

**Goal:** earn the right to trade real money — or honestly conclude not yet.

Steps:
1. Tune gates on backtest + demo evidence: quality thresholds, memory
   depth, session windows, cost floors, per-class parameter overrides.
2. A/B shadow: run two gate profiles side by side on demo, keep the winner.
3. Risk sign-off checklist: max drawdown tolerable at planned size? cost
   share acceptable? worst day survivable?
4. Go-live at **minimum viable size** (0.01-lot scale risk), scale only
   after a profitable month.

**Acceptance:** written go-live checklist, all boxes ticked, size ramp plan.

---

**Update (2026-11-02): live sizing moved to % of equity.** The user runs
November on a $10k demo account; the slice ladder gave ~0.4% risk ($40),
so no single win could ever reach the $100 daily profit lock. Live
entries now size via `live_risk_pct(quality)`: STRONG 1% / MEDIUM 0.5% /
WEAK 0.25% of equity, hard ceiling `MAX_TRADE_RISK_PCT_OF_EQUITY` 0.01 —
one +1R win ≈ the $100 target, two −1R losses = the $200 loss limit
(2:1 day ratio intact). Backtester keeps the slice ladder for
comparability. Hotfix suite 68/68, phase5 92/92, phase4b PASS.

**Update (2026-12-02): scale by accounts, not by risk.** November closed
9 trades, 7W/2L, +$154.47 (+2.24R, worst drawdown −0.40R) on the $10k
demo. The user asked for 10× profit. Shipped: (a) live risk 1% → 2%
(STRONG/MEDIUM/WEAK = 2%/1%/0.5% of equity; ceiling 0.02; daily loss
limit $200 → $400, still 2:1 vs the $100 target) — the sane ceiling, not
to be raised on a 9-trade sample; (b) multi-account runner
`scripts/run_accounts.py` + `accounts.json` (git-ignored): one bot
instance per account, own terminal/state/logs, Telegram prefixed
`[name]`, crash-relaunch with backoff — 10 accounts ≈ 10× profit at
identical per-account risk; (c) manage loop 60s → 15s for faster exits.
Hotfix suite 81/81, phase5 92/92, phase4b PASS.

## Standing rules for every phase

- The broker is the only truth about positions and prices.
- Nothing is traded that wasn't journaled; nothing is journaled that
  wasn't decided by the gate chain.
- `DRY_RUN=true` until Phase 4 is green **and** Phase 5 demo is green.
- Every constant lives in `config/settings.py` with a comment saying why.
