"""
src/live/fleet.py
================================================================
Read-only fleet view across every account's state file (state/*.json).

Used by scripts/dashboard.py (local web page) and scripts/run_accounts.py
(master Telegram digest). It NEVER writes anything and NEVER touches MT5 -
it only reads the state files the live instances already save each cycle,
so it cannot interfere with trading even if it crashes.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

# an account whose last state write is older than this is flagged STALE in
# the digest/dashboard (the live loop saves every manage cycle, ~15s)
STALE_AFTER_SECONDS = 300


def _read_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _parse_ts(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def account_summary(path, now: datetime | None = None) -> dict:
    """One account's summary, built from its state file."""
    now = now or datetime.now(timezone.utc)
    path = Path(path)
    st = _read_state(path)
    day = st.get("day") or {}
    snap = st.get("snapshot") or {}
    name = path.stem
    if name == "live_state":            # legacy single-account state file
        name = os.getenv("ACCOUNT_NAME") or "main"

    pos_list = []
    for p in (st.get("positions") or {}).values():
        if isinstance(p, dict):
            pos_list.append({
                "symbol": p.get("symbol"),
                "side": p.get("side"),
                "volume": p.get("volume"),
                "entry_price": p.get("entry_price"),
                "entry_time": p.get("entry_time"),
            })

    fresh_ts = _parse_ts(snap.get("ts")) or _parse_ts(st.get("last_heartbeat"))
    age_s = (now - fresh_ts).total_seconds() if fresh_ts else None
    start_eq = float(day.get("start_equity") or 0.0)
    equity = float(snap.get("equity") or 0.0)
    # day PnL: live (equity - day start) when we have a fresh snapshot,
    # else fall back to the realized counter
    if equity and start_eq:
        day_pnl = equity - start_eq
    else:
        day_pnl = float(day.get("realized_pnl") or 0.0)

    return {
        "name": name,
        "login": snap.get("login") or day.get("login"),
        "equity": equity,
        "balance": float(snap.get("balance") or 0.0),
        "currency": snap.get("currency") or "",
        "day_start_equity": start_eq,
        "day_pnl": day_pnl,
        "closed_today": int(day.get("closed_count") or 0),
        "open_count": len(pos_list),
        "positions": pos_list,
        "profit_lock": bool(day.get("profit_lock")),
        "loss_halt": bool(day.get("halted_loss")),
        "dd_halt": bool(st.get("halted_drawdown")),
        "updated_age_s": age_s,
        "stale": age_s is None or age_s > STALE_AFTER_SECONDS,
    }


def collect_fleet(state_dir, now: datetime | None = None) -> list:
    """Summaries for every state file in state_dir, sorted by name."""
    out = []
    state_dir = Path(state_dir)
    if not state_dir.is_dir():
        return out
    for path in sorted(state_dir.glob("*.json")):
        if path.name.startswith("."):   # skip atomic-write tmp files
            continue
        out.append(account_summary(path, now))
    return out


def format_digest(fleet: list, now: datetime | None = None) -> str:
    """The master Telegram digest: one message, every account, plus totals."""
    now = now or datetime.now(timezone.utc)
    lines = [f"FLEET DIGEST {now:%Y-%m-%d %H:%M} UTC"]
    tot_eq = tot_pnl = 0.0
    tot_open = 0
    for a in fleet:
        flags = []
        if a["profit_lock"]:
            flags.append("TARGET LOCKED")
        if a["loss_halt"]:
            flags.append("LOSS HALT")
        if a["dd_halt"]:
            flags.append("DD HALT")
        if a["stale"]:
            flags.append("STALE - instance down?")
        lines.append(
            f"[{a['name']}] eq ${a['equity']:,.0f} | day {a['day_pnl']:+.2f} | "
            f"open {a['open_count']} | closed {a['closed_today']}"
            + (f" | {' | '.join(flags)}" if flags else ""))
        tot_eq += a["equity"]
        tot_pnl += a["day_pnl"]
        tot_open += a["open_count"]
    lines.append(f"TOTAL eq ${tot_eq:,.0f} | day {tot_pnl:+.2f} | "
                 f"open {tot_open} across {len(fleet)} account(s)")
    return "\n".join(lines)
