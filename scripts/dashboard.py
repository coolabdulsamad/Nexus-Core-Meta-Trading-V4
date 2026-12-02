"""
scripts/dashboard.py — local fleet dashboard (read-only, 2026-12-02).

A self-refreshing web page showing the whole fleet at a glance: per-account
equity, day PnL, open positions, guard states and freshness, plus totals.

It reads ONLY the state/*.json files the live instances already write -
it never connects to MT5 and never writes anything, so it can be left
running next to the bots with zero risk to trading.

Run:    python scripts/dashboard.py
Then:   open http://127.0.0.1:8090  (auto-refreshes every 10s)

Env:    NEXUS_DASH_PORT (default 8090)
        NEXUS_DASH_HOST (default 127.0.0.1 - localhost only; only change
        this if the machine is on a trusted/firewalled network, the page
        has no login)
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.live.fleet import collect_fleet          # noqa: E402

HOST = os.getenv("NEXUS_DASH_HOST", "127.0.0.1")
PORT = int(os.getenv("NEXUS_DASH_PORT", "8090"))

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Nexus V4 - Fleet</title>
<style>
  :root { --bg:#0d1117; --card:#161b22; --line:#30363d; --txt:#e6edf3;
          --dim:#8b949e; --up:#3fb950; --dn:#f85149; --warn:#d29922; }
  * { box-sizing:border-box; margin:0; padding:0; }
  body { background:var(--bg); color:var(--txt); font:14px/1.45 -apple-system,
         "Segoe UI", Roboto, Helvetica, Arial, sans-serif; padding:18px; }
  h1 { font-size:18px; letter-spacing:.5px; }
  h1 .sub { color:var(--dim); font-weight:400; font-size:12px; margin-left:8px; }
  #totals { display:flex; flex-wrap:wrap; gap:14px; margin:14px 0 18px;
            padding:12px 16px; background:var(--card); border:1px solid var(--line);
            border-radius:10px; }
  #totals .t { min-width:130px; }
  #totals .k { color:var(--dim); font-size:11px; text-transform:uppercase;
               letter-spacing:.6px; }
  #totals .v { font-size:20px; font-weight:600; }
  #cards { display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr));
           gap:14px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px;
          padding:14px 16px; }
  .card h2 { font-size:15px; display:flex; align-items:center; gap:8px; }
  .dot { width:9px; height:9px; border-radius:50%; display:inline-block; }
  .dot.ok { background:var(--up); } .dot.warn { background:var(--warn); }
  .dot.bad { background:var(--dn); }
  .login { color:var(--dim); font-size:12px; font-weight:400; }
  .eq { font-size:26px; font-weight:700; margin:8px 0 2px; }
  .row { display:flex; justify-content:space-between; color:var(--dim);
         margin-top:4px; }
  .row b { color:var(--txt); font-weight:600; }
  .up { color:var(--up); } .dn { color:var(--dn); }
  .badges { margin-top:10px; display:flex; flex-wrap:wrap; gap:6px; }
  .badge { font-size:11px; padding:2px 8px; border-radius:20px;
           border:1px solid var(--line); color:var(--dim); }
  .badge.lock { color:var(--up); border-color:var(--up); }
  .badge.halt { color:var(--dn); border-color:var(--dn); }
  .badge.stale { color:var(--warn); border-color:var(--warn); }
  table { width:100%; margin-top:10px; border-collapse:collapse; font-size:12px; }
  th { text-align:left; color:var(--dim); font-weight:500; padding:3px 4px;
       border-bottom:1px solid var(--line); }
  td { padding:3px 4px; border-bottom:1px solid #21262d; }
  #foot { color:var(--dim); font-size:11px; margin-top:16px; }
  #err { color:var(--dn); margin:10px 0; display:none; }
</style>
</head>
<body>
<h1>NEXUS V4 <span class="sub">fleet dashboard - read-only</span></h1>
<div id="err"></div>
<div id="totals"></div>
<div id="cards"></div>
<div id="foot"></div>
<script>
const fmt$ = v => '$' + Number(v||0).toLocaleString(undefined,{maximumFractionDigits:0});
const fmt2 = v => (v>=0?'+':'') + Number(v||0).toFixed(2);
const cls  = v => v>0 ? 'up' : (v<0 ? 'dn' : '');

function ageTxt(s){
  if (s === null || s === undefined) return 'no data yet';
  if (s < 90)  return Math.round(s) + 's ago';
  if (s < 5400) return Math.round(s/60) + ' min ago';
  return Math.round(s/3600) + ' h ago';
}
function dotCls(a){
  if (a.stale) return 'bad';
  if (a.loss_halt || a.dd_halt) return 'warn';
  return 'ok';
}

function render(d){
  const accts = d.accounts || [];
  const tEq  = accts.reduce((s,a)=>s+(a.equity||0),0);
  const tPnl = accts.reduce((s,a)=>s+(a.day_pnl||0),0);
  const tOpen= accts.reduce((s,a)=>s+(a.open_count||0),0);
  const tCl  = accts.reduce((s,a)=>s+(a.closed_today||0),0);
  document.getElementById('totals').innerHTML = `
    <div class="t"><div class="k">Fleet equity</div><div class="v">${fmt$(tEq)}</div></div>
    <div class="t"><div class="k">Day PnL</div><div class="v ${cls(tPnl)}">${fmt2(tPnl)}</div></div>
    <div class="t"><div class="k">Open positions</div><div class="v">${tOpen}</div></div>
    <div class="t"><div class="k">Closed today</div><div class="v">${tCl}</div></div>
    <div class="t"><div class="k">Accounts</div><div class="v">${accts.length}</div></div>`;

  document.getElementById('cards').innerHTML = accts.map(a=>{
    const badges = [];
    if (a.profit_lock) badges.push('<span class="badge lock">TARGET LOCKED</span>');
    if (a.loss_halt)   badges.push('<span class="badge halt">LOSS HALT</span>');
    if (a.dd_halt)     badges.push('<span class="badge halt">DD HALT</span>');
    if (a.stale)       badges.push('<span class="badge stale">STALE - instance down?</span>');
    const pos = (a.positions||[]).map(p=>
      `<tr><td>${p.symbol||''}</td><td>${p.side||''}</td>
       <td>${p.volume??''}</td><td>${p.entry_price??''}</td></tr>`).join('');
    const posTbl = pos ? `<table><tr><th>Symbol</th><th>Side</th><th>Vol</th><th>Entry</th></tr>${pos}</table>` : '';
    return `<div class="card">
      <h2><span class="dot ${dotCls(a)}"></span>${a.name}
          <span class="login">${a.login ? '@ '+a.login : ''}</span></h2>
      <div class="eq">${fmt$(a.equity)} <span style="font-size:13px;color:var(--dim)">${a.currency||''}</span></div>
      <div class="row"><span>Day PnL</span><b class="${cls(a.day_pnl)}">${fmt2(a.day_pnl)}</b></div>
      <div class="row"><span>Open / closed today</span><b>${a.open_count} / ${a.closed_today}</b></div>
      <div class="row"><span>Updated</span><b>${ageTxt(a.updated_age_s)}</b></div>
      ${badges.length ? '<div class="badges">'+badges.join('')+'</div>' : ''}
      ${posTbl}
    </div>`;
  }).join('') || '<div class="card">No state files found yet - start the bots.</div>';

  document.getElementById('foot').textContent =
    'auto-refresh 10s | page generated ' + new Date().toLocaleTimeString();
}

async function tick(){
  try {
    const r = await fetch('/api/fleet', {cache:'no-store'});
    if (!r.ok) throw new Error('HTTP '+r.status);
    document.getElementById('err').style.display = 'none';
    render(await r.json());
  } catch(e) {
    const el = document.getElementById('err');
    el.style.display = 'block';
    el.textContent = 'dashboard feed error: ' + e.message + ' (retrying)';
  }
}
setInterval(tick, 10000); tick();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/api/fleet"):
            fleet = collect_fleet(ROOT / "state")
            self._send(200, json.dumps({"accounts": fleet}, default=str),
                       "application/json")
        elif self.path in ("/", "/index.html"):
            self._send(200, PAGE, "text/html; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain")

    def log_message(self, *args):       # keep the console quiet
        pass


def main() -> int:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"[dashboard] fleet view on http://{HOST}:{PORT}  (Ctrl+C to stop)")
    print("[dashboard] read-only: it watches state files, trading untouched")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    print("[dashboard] stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
