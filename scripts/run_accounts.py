"""
scripts/run_accounts.py — multi-account runner (2026-12-02, user-approved).

Spawns ONE live-trader instance per funded account listed in
`accounts.json` (repo root, git-ignored — it holds passwords). Every
instance runs the SAME brain, SAME rules, SAME risk % — profit scales
with the number of accounts, risk per account never changes.

accounts.json format:
{
  "accounts": [
    {
      "name": "acc1",                       # unique, shown in Telegram/logs
      "login": 12345678,
      "password": "secret",
      "server": "XMGlobal-MT5 6",
      "terminal_path": "C:\\MT5\\acc1\\terminal64.exe",   # optional but
                                          # REQUIRED when >1 account: each
                                          # instance needs its own terminal
      "enabled": true,
      "env": {"EXTRA": "optional per-account env overrides"}
    }
  ]
}

Each child gets: ACCOUNT_NAME, MT5_LOGIN/PASSWORD/SERVER/TERMINAL_PATH,
LIVE_STATE_PATH=state/<name>.json, NEXUS_LOG_DIR=logs/<name>.

Dead children are relaunched with backoff (5s -> 300s max). Ctrl+C stops
all children cleanly. Run:  python scripts/run_accounts.py
"""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
ACCOUNTS_FILE = ROOT / "accounts.json"
BACKOFF_START = 5
BACKOFF_MAX = 300
# Master Telegram digest: ONE combined message covering every account, so
# you see the whole fleet without scanning per-account heartbeats.
# Minutes between digests; 0 disables. First digest ~2 min after start.
FLEET_DIGEST_MINUTES = float(os.getenv("FLEET_DIGEST_MINUTES", "60"))


def _send_digest() -> None:
    """Send the fleet digest. Lazy imports: a digest problem must NEVER
    take down process supervision."""
    try:
        from src.live.fleet import collect_fleet, format_digest
        from src.utils.telegram import send_telegram
        fleet = collect_fleet(ROOT / "state")
        if fleet:
            send_telegram(format_digest(fleet), "report")
            print("[runner] fleet digest sent", flush=True)
    except Exception as exc:
        print(f"[runner] digest failed (supervision unaffected): {exc}",
              flush=True)


def load_accounts(path):
    """Parse + validate accounts.json. Returns a list of enabled account
    dicts. Raises ValueError on structural problems (better to refuse than
    to trade the wrong account)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    raw = data.get("accounts")
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path}: 'accounts' must be a non-empty list")
    seen = set()
    out = []
    for i, acc in enumerate(raw):
        if not isinstance(acc, dict):
            raise ValueError(f"accounts[{i}]: must be an object")
        name = str(acc.get("name") or "").strip()
        if not name:
            raise ValueError(f"accounts[{i}]: missing 'name'")
        if name in seen:
            raise ValueError(f"duplicate account name '{name}'")
        seen.add(name)
        if not acc.get("enabled", True):
            continue
        if not (acc.get("login") and acc.get("server")):
            raise ValueError(f"account '{name}': 'login' and 'server' are "
                             f"required (password too, unless the terminal "
                             f"is already logged in)")
        out.append(acc)
    if not out:
        raise ValueError(f"{path}: every account is disabled")
    if len(out) > 1:
        missing = [a["name"] for a in out if not a.get("terminal_path")]
        if missing:
            raise ValueError(
                f"multi-account needs one MT5 terminal per instance; set "
                f"'terminal_path' for: {', '.join(missing)} (install MT5 "
                f"once per account, e.g. C:\\MT5\\acc1\\terminal64.exe)")
    return out


def child_env(account, base_env=None):
    """Environment for one account's bot instance."""
    env = dict(base_env if base_env is not None else os.environ)
    name = str(account["name"])
    env["ACCOUNT_NAME"] = name
    env["MT5_LOGIN"] = str(account.get("login") or "")
    env["MT5_PASSWORD"] = str(account.get("password") or "")
    env["MT5_SERVER"] = str(account.get("server") or "")
    if account.get("terminal_path"):
        env["MT5_TERMINAL_PATH"] = str(account["terminal_path"])
    env["LIVE_STATE_PATH"] = str(Path("state") / f"{name}.json")
    env["NEXUS_LOG_DIR"] = str(Path("logs") / name)
    env["PYTHONUNBUFFERED"] = "1"
    for k, v in (account.get("env") or {}).items():
        env[str(k)] = str(v)
    return env


def _tail_log(name: str, lines: int = 6) -> None:
    """Print the last lines of a dead child's log so the cause is visible
    in the runner console without opening files (2026-12-02)."""
    log = ROOT / "logs" / name / "live.log"
    try:
        tail = log.read_text(encoding="utf-8", errors="replace").splitlines()
        for ln in tail[-lines:]:
            print(f"[runner]   {name}| {ln[:200]}", flush=True)
    except OSError:
        print(f"[runner]   {name}: no log at {log}", flush=True)


def launch(account):
    env = child_env(account)
    proc = subprocess.Popen(
        [sys.executable, "-m", "src.live.live_trader"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL,   # children log to their own files;
        stderr=subprocess.DEVNULL,   # console stays readable (Windows-safe)
    )
    print(f"[runner] started {account['name']} (pid {proc.pid})", flush=True)
    return proc


def main():
    if not ACCOUNTS_FILE.exists():
        print(f"[runner] {ACCOUNTS_FILE} not found - copy "
              f"accounts.example.json, fill in your accounts, retry.")
        return 2
    try:
        accounts = load_accounts(ACCOUNTS_FILE)
    except (ValueError, json.JSONDecodeError) as exc:
        print(f"[runner] BAD CONFIG: {exc}")
        return 2

    procs = {}        # name -> Popen
    backoff = {}      # name -> seconds to wait before relaunch
    dead_at = {}      # name -> timestamp when it died (backoff anchor)
    stopping = False

    def _stop_all(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, _stop_all)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop_all)

    for acc in accounts:
        procs[acc["name"]] = launch(acc)
        backoff[acc["name"]] = BACKOFF_START

    print(f"[runner] {len(accounts)} account instance(s) running; "
          f"Ctrl+C stops everything.", flush=True)
    if FLEET_DIGEST_MINUTES > 0:
        print(f"[runner] fleet digest every {FLEET_DIGEST_MINUTES:.0f} min",
              flush=True)
    next_digest = time.time() + 120     # let instances write state first
    try:
        while not stopping:
            time.sleep(2)
            for acc in accounts:
                name = acc["name"]
                proc = procs[name]
                if proc.poll() is None:
                    continue
                if name not in dead_at:
                    dead_at[name] = time.time()
                    print(f"[runner] {name} exited (code {proc.returncode}); "
                          f"relaunch in {backoff[name]}s", flush=True)
                    _tail_log(name)
                if time.time() - dead_at[name] >= backoff[name]:
                    procs[name] = launch(acc)
                    backoff[name] = min(backoff[name] * 2, BACKOFF_MAX)
                    dead_at.pop(name, None)
            if FLEET_DIGEST_MINUTES > 0 and time.time() >= next_digest:
                next_digest = time.time() + FLEET_DIGEST_MINUTES * 60
                _send_digest()
    finally:
        print("[runner] stopping all instances...", flush=True)
        for proc in procs.values():
            if proc.poll() is None:
                proc.terminate()
        deadline = time.time() + 10
        for proc in procs.values():
            try:
                proc.wait(timeout=max(0.1, deadline - time.time()))
            except subprocess.TimeoutExpired:
                proc.kill()
        print("[runner] all stopped.", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
