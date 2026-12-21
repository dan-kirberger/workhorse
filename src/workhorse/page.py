"""Status pages at / and /activity. Plain inline HTML/CSS/JS, no build step."""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>workhorse</title>
<style>
  :root { --bg:#f6f6f4; --fg:#1d1d1b; --muted:#6b6b66; --card:#fff; --line:#e2e2dd;
          --ok:#2f8f4e; --warn:#c07a12; --stop:#b8372f; --bar:#3b6fd8; }
  @media (prefers-color-scheme: dark) {
    :root { --bg:#151514; --fg:#ececea; --muted:#9a9a94; --card:#1f1f1d; --line:#33332f; --bar:#6b95ef; }
  }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.45 system-ui, sans-serif; }
  main { max-width:560px; margin:0 auto; padding:24px 16px; }
  .top { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:16px; }
  h1 { font-size:20px; margin:0; display:flex; align-items:center; gap:10px; }
  .nav { color:var(--muted); text-decoration:none; font-size:14px; padding:5px 10px; border-radius:8px;
         border:1px solid var(--line); background:var(--card); }
  .nav:hover { color:var(--fg); border-color:var(--muted); }
  .dot { width:12px; height:12px; border-radius:50%; background:var(--muted); }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; margin-bottom:12px; }
  .state { font-size:22px; font-weight:600; }
  .sub { color:var(--muted); }
  .row { display:flex; justify-content:space-between; gap:12px; padding:4px 0; }
  .rowlink { color:inherit; text-decoration:none; border-bottom:1px dashed var(--line); }
  .rowlink:hover { color:var(--fg); border-bottom-color:var(--fg); }
  .meter { height:8px; border-radius:4px; background:var(--line); overflow:hidden; margin:2px 0 8px; }
  .meter > div { height:100%; background:var(--bar); width:0; transition:width .4s; }
  button { font:inherit; padding:10px 16px; border-radius:8px; border:1px solid var(--line);
           background:var(--card); color:var(--fg); cursor:pointer; }
  button.primary { background:var(--fg); color:var(--bg); border-color:var(--fg); }
  .actions { display:flex; gap:8px; flex-wrap:wrap; }
  input { font:inherit; padding:8px; border-radius:8px; border:1px solid var(--line); background:var(--bg);
          color:var(--fg); width:100%; }
  .err { color:var(--stop); min-height:1.4em; }
  details summary { cursor:pointer; color:var(--muted); }
</style>
</head>
<body>
<main>
  <header class="top">
    <h1><span class="dot" id="dot"></span> workhorse</h1>
    <a class="nav" href="activity">Activity &rarr;</a>
  </header>
  <div class="card">
    <div class="state" id="state">…</div>
    <div class="sub" id="detail"></div>
  </div>
  <div class="card">
    <div class="row"><span>GPU</span><span id="util">–</span></div>
    <div class="meter"><div id="utilbar"></div></div>
    <div class="row"><span>VRAM used</span><span id="vram">–</span></div>
    <div class="meter"><div id="vrambar"></div></div>
    <div class="row sub"><span>Loaded models</span><span id="loaded">–</span></div>
    <div class="row sub"><span>Queue</span><a class="rowlink" href="activity" id="queue">–</a></div>
  </div>
  <div class="card">
    <div class="actions">
      <button class="primary" id="toggle">…</button>
      <button id="mode" title="What to do while a game is running">…</button>
    </div>
    <p class="err" id="err"></p>
    <details><summary>Token</summary>
      <p class="sub">Needed for pause/resume when WORKHORSE_TOKEN is set. Saved in this browser.</p>
      <input id="token" type="password" autocomplete="off" placeholder="WORKHORSE_TOKEN">
    </details>
  </div>
  <p class="sub" id="foot"></p>
</main>
<script>
const $ = (id) => document.getElementById(id);
let tok = ""; try { tok = localStorage.getItem("workhorse-token") || ""; } catch {}
$("token").value = tok;
$("token").oninput = (e) => { tok = e.target.value; try { localStorage.setItem("workhorse-token", tok); } catch {} };
let h = null;
const LABEL = { idle: "Idle", working: "Working", paused: "Paused", gaming: "Stepped aside for a game",
                sharing: "Sharing with a game" };
const COLOR = { idle: "var(--ok)", working: "var(--bar)", paused: "var(--stop)", gaming: "var(--warn)",
                sharing: "var(--warn)" };
async function refresh() {
  try {
    h = await (await fetch("health")).json();
  } catch (e) { $("state").textContent = "Unreachable"; $("dot").style.background = "var(--stop)"; return; }
  const L = h.load;
  $("state").textContent = LABEL[h.state] || h.state;
  $("dot").style.background = COLOR[h.state] || "var(--muted)";
  let d = [];
  if (h.paused) d.push("Reason: " + h.paused.reason + ", since " + new Date(h.paused.since * 1000).toLocaleTimeString());
  if (h.game) d.push("Game: " + h.game);
  if (L.running) d.push("Running " + L.running + " for " + L.running_s + " s");
  if (!h.agent || !h.agent.fresh) d.push("Desktop agent not reporting, so games aren't detected");
  $("detail").textContent = d.join(" · ");
  $("util").textContent = L.gpu_util == null ? "–" : L.gpu_util + "% (" + L.level + ")";
  $("utilbar").style.width = (L.gpu_util || 0) + "%";
  if (L.vram_total_gb) {
    $("vram").textContent = L.vram_used_gb + " / " + L.vram_total_gb + " GB (ours " + L.vram_ours_gb + ")";
    $("vrambar").style.width = (100 * L.vram_used_gb / L.vram_total_gb) + "%";
  }
  $("loaded").textContent = h.loaded.length ? h.loaded.join(", ") : "none";
  $("queue").textContent = L.queued + " waiting · " + L.done + " done";
  $("toggle").textContent = h.paused ? "Resume" : "Pause";
  $("mode").textContent = h.mode === "pause" ? "During games: pause" : "During games: share";
  $("foot").textContent = "v" + h.version + " · " + (h.gpu || "no GPU") + " · " + h.capabilities.join(", ");
}
async function post(path) {
  $("err").textContent = "";
  const r = await fetch(path, { method: "POST", headers: { "X-Token": tok } });
  if (!r.ok) $("err").textContent = r.status === 401 ? "Wrong or missing token (see Token below)" : "Failed: " + r.status;
  refresh();
}
$("toggle").onclick = () => post(h && h.paused ? "resume" : "pause?reason=manual");
$("mode").onclick = () => post("mode?on_gaming=" + (h && h.mode === "pause" ? "share" : "pause"));
refresh(); setInterval(refresh, 3000);
</script>
</body>
</html>
"""

ACTIVITY_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>workhorse · Activity</title>
<style>
  :root {
    --bg:#f6f6f4; --fg:#1d1d1b; --muted:#6b6b66; --card:#fff; --line:#e2e2dd; --subtle:#f0f0ec;
    --ok:#2f8f4e; --ok-bg:#e8f5ec;
    --warn:#b36b00; --warn-bg:#fdf3e1;
    --stop:#b8372f; --stop-bg:#fbeaea;
    --bar:#3b6fd8; --bar-bg:#e8f0fc;
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg:#151514; --fg:#ececea; --muted:#9a9a94; --card:#1f1f1d; --line:#33332f; --subtle:#272724;
      --ok:#52c074; --ok-bg:#193222;
      --warn:#e5a54b; --warn-bg:#332613;
      --stop:#eb6c63; --stop-bg:#381c1a;
      --bar:#6b95ef; --bar-bg:#1c2942;
    }
  }
  * { box-sizing: border-box; }
  body { margin:0; background:var(--bg); color:var(--fg); font:14px/1.45 system-ui, sans-serif; }
  main { max-width:980px; margin:0 auto; padding:24px 16px 40px; }
  .top { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; margin-bottom:16px; }
  .brand { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
  h1 { font-size:20px; margin:0; display:flex; align-items:center; gap:10px; }
  .crumb { color:var(--muted); font-weight:400; }
  .dot { width:11px; height:11px; border-radius:50%; background:var(--muted); flex:none; }
  .back { color:var(--muted); text-decoration:none; padding:5px 10px; border-radius:8px;
          border:1px solid var(--line); background:var(--card); }
  .back:hover { color:var(--fg); border-color:var(--muted); }
  .controls { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
  .live-note { color:var(--muted); font-size:12.5px; font-variant-numeric:tabular-nums; }
  button, select, input {
    font:inherit; color:var(--fg); background:var(--card); border:1px solid var(--line);
    border-radius:8px; padding:6px 10px;
  }
  button { cursor:pointer; }
  button:hover { border-color:var(--muted); }
  button.active { background:var(--fg); color:var(--bg); border-color:var(--fg); }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; margin-bottom:14px; }
  .card-head { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; margin-bottom:12px; }
  .card-title { font-weight:600; font-size:15px; margin:0; }
  .sub { color:var(--muted); }
  .mono { font-family:ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-variant-numeric:tabular-nums; }

  /* Visual queue pipeline */
  .pipeline {
    display:grid;
    grid-template-columns:minmax(0, 1fr) 24px minmax(0, 1fr) 24px minmax(0, 1fr);
    gap:10px;
    align-items:stretch;
  }
  .stage {
    background:var(--subtle);
    border:1px solid var(--line);
    border-radius:10px;
    padding:12px;
    display:flex;
    flex-direction:column;
    gap:8px;
    min-height:132px;
  }
  .stage-head { display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:12px;
                text-transform:uppercase; letter-spacing:.04em; color:var(--muted); font-weight:600; }
  .count { font-size:12px; padding:1px 7px; border-radius:999px; background:var(--card);
           border:1px solid var(--line); color:var(--fg); font-variant-numeric:tabular-nums; }
  .arrow { display:flex; align-items:center; justify-content:center; color:var(--muted); font-size:18px; user-select:none; }
  .stack { display:flex; flex-direction:column; gap:7px; flex:1; }
  .empty-box {
    flex:1; display:flex; align-items:center; justify-content:center; text-align:center;
    border:1px dashed var(--line); border-radius:8px; padding:16px 10px; color:var(--muted); font-size:13px;
  }
  .job-card {
    background:var(--card); border:1px solid var(--line); border-radius:8px; padding:9px 10px;
    display:flex; flex-direction:column; gap:4px; position:relative; overflow:hidden;
  }
  .job-card.running { border-color:var(--bar); box-shadow:0 0 0 1px color-mix(in srgb, var(--bar) 30%, transparent); }
  .job-card.running::after {
    content:""; position:absolute; left:0; right:0; bottom:0; height:3px;
    background:linear-gradient(90deg, transparent, var(--bar), transparent);
    background-size:200% 100%; animation:slide 1.5s linear infinite;
  }
  @keyframes slide { 0% { background-position:100% 0; } 100% { background-position:-100% 0; } }
  .job-top { display:flex; align-items:center; justify-content:space-between; gap:8px; }
  .job-id { color:var(--muted); font-size:12px; }
  .job-meta { display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:12.5px; color:var(--muted); }
  .pulse { width:8px; height:8px; border-radius:50%; background:var(--bar); display:inline-block;
           animation:pulse 1.4s ease-in-out infinite; }
  @keyframes pulse { 0%, 100% { opacity:1; transform:scale(1); } 50% { opacity:.35; transform:scale(.85); } }

  /* Badges and pills */
  .pill { display:inline-flex; align-items:center; gap:5px; font-size:12px; font-weight:600;
          padding:2px 8px; border-radius:999px; white-space:nowrap; }
  .task-pill { background:var(--subtle); border:1px solid var(--line); color:var(--fg); font-weight:600; }
  .st-done { background:var(--ok-bg); color:var(--ok); }
  .st-running { background:var(--bar-bg); color:var(--bar); }
  .st-queued { background:var(--subtle); color:var(--muted); border:1px solid var(--line); }
  .st-refused { background:var(--warn-bg); color:var(--warn); }
  .st-error { background:var(--stop-bg); color:var(--stop); }

  /* Summary metrics */
  .stats { display:grid; grid-template-columns:repeat(5, minmax(0, 1fr)); gap:10px; margin-bottom:14px; }
  .stat { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:12px 14px; }
  .stat-k { font-size:12px; color:var(--muted); margin-bottom:2px; }
  .stat-v { font-size:20px; font-weight:600; font-variant-numeric:tabular-nums; }
  .stat-v.ok { color:var(--ok); }
  .stat-v.warn { color:var(--warn); }
  .stat-v.stop { color:var(--stop); }

  /* Filters + Table */
  .filters { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:12px; }
  .seg { display:inline-flex; gap:4px; flex-wrap:wrap; }
  .seg button { padding:5px 10px; font-size:13px; }
  .search { flex:1; min-width:170px; background:var(--bg); }
  .table-wrap { overflow-x:auto; border:1px solid var(--line); border-radius:8px; }
  table { width:100%; border-collapse:collapse; font-size:13.5px; }
  th, td { padding:9px 10px; text-align:left; border-bottom:1px solid var(--line); vertical-align:middle; }
  th { font-size:12px; text-transform:uppercase; letter-spacing:.03em; color:var(--muted);
       background:var(--subtle); font-weight:600; white-space:nowrap; }
  tbody tr:last-child td { border-bottom:none; }
  tbody tr:hover { background:color-mix(in srgb, var(--subtle) 65%, transparent); }
  td.num, th.num { text-align:right; white-space:nowrap; }
  .detail-cell { max-width:280px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; color:var(--muted); }
  .detail-cell.err-txt { color:var(--stop); }
  .detail-cell.warn-txt { color:var(--warn); }
  .empty-row { text-align:center; padding:28px 12px; color:var(--muted); }
  .foot { margin-top:10px; font-size:12.5px; color:var(--muted);
          display:flex; justify-content:space-between; gap:10px; flex-wrap:wrap; }

  @media (max-width: 780px) {
    .pipeline { grid-template-columns:1fr; gap:6px; }
    .arrow { transform:rotate(90deg); height:18px; }
    .stats { grid-template-columns:repeat(2, minmax(0, 1fr)); }
    .detail-cell { max-width:180px; }
  }
</style>
</head>
<body>
<main>
  <header class="top">
    <div class="brand">
      <a class="back" href="./">&larr; Status</a>
      <h1><span class="dot" id="dot"></span> workhorse <span class="crumb">/ Activity</span></h1>
    </div>
    <div class="controls">
      <span class="live-note" id="updated">Connecting…</span>
      <button id="pausePoll" title="Pause or resume automatic 2s refresh">Pause live</button>
      <button id="refreshNow">Refresh</button>
    </div>
  </header>

  <section class="card">
    <div class="card-head">
      <h2 class="card-title">Task queue</h2>
      <span class="pill st-queued" id="stateBadge">…</span>
    </div>
    <div class="pipeline">
      <div class="stage">
        <div class="stage-head"><span>Incoming / Queued</span><span class="count" id="qCount">0</span></div>
        <div class="stack" id="queuedList"><div class="empty-box">No tasks waiting</div></div>
      </div>
      <div class="arrow" aria-hidden="true">&rarr;</div>
      <div class="stage">
        <div class="stage-head"><span>Running on GPU</span><span class="count" id="rCount">0</span></div>
        <div class="stack" id="runningBox"><div class="empty-box">GPU idle</div></div>
      </div>
      <div class="arrow" aria-hidden="true">&rarr;</div>
      <div class="stage">
        <div class="stage-head"><span>Recently finished</span><span class="count" id="fCount">0</span></div>
        <div class="stack" id="recentList"><div class="empty-box">No finished tasks yet</div></div>
      </div>
    </div>
  </section>

  <section class="stats">
    <div class="stat"><div class="stat-k">Completed</div><div class="stat-v ok" id="sDone">0</div></div>
    <div class="stat"><div class="stat-k">Queued</div><div class="stat-v" id="sQueued">0</div></div>
    <div class="stat"><div class="stat-k">Refused</div><div class="stat-v warn" id="sRefused">0</div></div>
    <div class="stat"><div class="stat-k">Errors</div><div class="stat-v stop" id="sError">0</div></div>
    <div class="stat"><div class="stat-k">Avg run (recent)</div><div class="stat-v" id="sAvg">–</div></div>
  </section>

  <section class="card">
    <div class="card-head">
      <h2 class="card-title">Recent history</h2>
      <span class="sub" id="shownNote"></span>
    </div>
    <div class="filters">
      <div class="seg" id="statusSeg">
        <button data-status="all" class="active">All</button>
        <button data-status="done">Done</button>
        <button data-status="refused">Refused</button>
        <button data-status="error">Error</button>
      </div>
      <select id="taskFilter" aria-label="Filter by task">
        <option value="">All tasks</option>
      </select>
      <input id="search" class="search" type="search" placeholder="Filter by #id, task, details…">
    </div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>Task</th>
            <th>Status</th>
            <th>Details</th>
            <th>Queued</th>
            <th class="num">Wait</th>
            <th class="num">Run</th>
            <th class="num">Total</th>
          </tr>
        </thead>
        <tbody id="tbody">
          <tr><td colspan="8" class="empty-row">Loading…</td></tr>
        </tbody>
      </table>
    </div>
    <div class="foot">
      <span id="histLimit">In-memory history (resets on container restart)</span>
      <span id="errNote" style="color:var(--stop)"></span>
    </div>
  </section>
</main>
<script>
const $ = (id) => document.getElementById(id);
const STATE_LABEL = {
  idle: "Idle", working: "Working", paused: "Paused",
  gaming: "Stepped aside for a game", sharing: "Sharing with a game"
};
const STATE_COLOR = {
  idle: "var(--ok)", working: "var(--bar)", paused: "var(--stop)",
  gaming: "var(--warn)", sharing: "var(--warn)"
};
const STATE_CLASS = {
  idle: "st-done", working: "st-running", paused: "st-error",
  gaming: "st-refused", sharing: "st-refused"
};
const WAIT_REASON = {
  slot: "Waiting for GPU slot",
  paused: "Waiting out pause",
  gaming: "Waiting out game",
  vram: "Waiting for VRAM"
};

let lastData = null;
let statusFilter = "all";
let taskFilter = "";
let queryFilter = "";
let live = true;

function esc(v) {
  return String(v ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function fmtDur(sec) {
  if (sec == null) return "–";
  if (sec < 10) return sec.toFixed(2) + "s";
  if (sec < 60) return sec.toFixed(1) + "s";
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return m + "m " + String(s).padStart(2, "0") + "s";
}

function fmtAgo(ts, nowSec) {
  if (ts == null) return "";
  const d = Math.max(0, Math.round(nowSec - ts));
  if (d < 5) return "just now";
  if (d < 60) return d + "s ago";
  if (d < 3600) return Math.floor(d / 60) + "m ago";
  if (d < 86400) return Math.floor(d / 3600) + "h ago";
  return Math.floor(d / 86400) + "d ago";
}

function fmtTime(ts) {
  if (ts == null) return "–";
  return new Date(ts * 1000).toLocaleTimeString([], { hour12: false });
}

function statusBadge(j) {
  const cls = "st-" + j.status;
  let txt = j.status;
  if (j.status === "refused" && j.busy_reason) txt = "refused · " + j.busy_reason;
  return '<span class="pill ' + esc(cls) + '">' + esc(txt) + "</span>";
}

function renderPipeline(data) {
  const nowSec = data.now || Date.now() / 1000;
  $("qCount").textContent = data.queued.length;
  $("rCount").textContent = data.running ? 1 : 0;
  const recent = data.history.slice(0, 5);
  $("fCount").textContent = recent.length;

  if (!data.queued.length) {
    $("queuedList").innerHTML = '<div class="empty-box">No tasks waiting</div>';
  } else {
    $("queuedList").innerHTML = data.queued.map((j) => {
      const why = WAIT_REASON[j.blocked_reason] || "Queued";
      const budget = j.wait_budget_s > 0 ? " (wait <= " + Math.round(j.wait_budget_s) + "s)" : "";
      const info = j.info ? " · " + esc(j.info) : "";
      return '<div class="job-card">' +
        '<div class="job-top">' +
          '<span><span class="pill task-pill">' + esc(j.task) + '</span> <span class="job-id mono">#' + j.id + "</span></span>" +
          '<span class="mono" style="font-size:12.5px">' + fmtDur(j.wait_s) + "</span>" +
        "</div>" +
        '<div class="job-meta"><span>' + esc(why + budget) + info + "</span></div>" +
      "</div>";
    }).join("");
  }

  if (data.running) {
    const j = data.running;
    const waited = j.wait_s >= 0.05 ? "waited " + fmtDur(j.wait_s) : "started immediately";
    const info = j.info ? esc(j.info) + " · " : "";
    $("runningBox").innerHTML =
      '<div class="job-card running">' +
        '<div class="job-top">' +
          '<span><span class="pulse"></span> <span class="pill task-pill">' + esc(j.task) +
          '</span> <span class="job-id mono">#' + j.id + "</span></span>" +
          '<span class="mono" style="font-weight:600;color:var(--bar)">' + fmtDur(j.run_s) + "</span>" +
        "</div>" +
        '<div class="job-meta"><span>' + info + esc(waited) +
        "</span><span>since " + esc(fmtTime(j.started_at)) + "</span></div>" +
      "</div>";
  } else {
    let idleMsg = "GPU idle";
    if (data.paused) idleMsg = "Paused (" + data.paused.reason + ")";
    else if (data.game && data.state === "gaming") idleMsg = "Stepped aside for " + data.game;
    $("runningBox").innerHTML = '<div class="empty-box">' + esc(idleMsg) + "</div>";
  }

  if (!recent.length) {
    $("recentList").innerHTML = '<div class="empty-box">No finished tasks yet</div>';
  } else {
    $("recentList").innerHTML = recent.map((j) => {
      const dur = j.status === "refused" ? fmtDur(j.wait_s) + " wait" : fmtDur(j.run_s);
      const ago = fmtAgo(j.finished_at || j.queued_at, nowSec);
      return '<div class="job-card">' +
        '<div class="job-top">' +
          '<span><span class="pill task-pill">' + esc(j.task) + '</span> <span class="job-id mono">#' + j.id + "</span></span>" +
          statusBadge(j) +
        "</div>" +
        '<div class="job-meta"><span class="mono">' + esc(dur) + "</span><span>" + esc(ago) + "</span></div>" +
      "</div>";
    }).join("");
  }
}

function updateTaskSelect(data) {
  const sel = $("taskFilter");
  const seen = new Set(data.capabilities || []);
  for (const j of data.history) seen.add(j.task);
  if (data.running) seen.add(data.running.task);
  for (const j of data.queued) seen.add(j.task);
  const names = Array.from(seen).sort();
  const prev = sel.value;
  const opts = ['<option value="">All tasks</option>'].concat(
    names.map((n) => '<option value="' + esc(n) + '">' + esc(n) + "</option>")
  );
  sel.innerHTML = opts.join("");
  if (names.includes(prev)) sel.value = prev;
  else { sel.value = ""; taskFilter = ""; }
}

function renderTable(data) {
  const nowSec = data.now || Date.now() / 1000;
  const q = queryFilter.trim().toLowerCase();
  const rows = data.history.filter((j) => {
    if (statusFilter !== "all" && j.status !== statusFilter) return false;
    if (taskFilter && j.task !== taskFilter) return false;
    if (q) {
      const hay = [
        "#" + j.id, j.task, j.status, j.busy_reason || "", j.info || "", j.detail || ""
      ].join(" ").toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  $("shownNote").textContent = rows.length === data.history.length
    ? data.history.length + " recorded"
    : "Showing " + rows.length + " of " + data.history.length;

  if (!rows.length) {
    const msg = data.history.length ? "No tasks match the current filters." : "No finished tasks yet since workhorse started.";
    $("tbody").innerHTML = '<tr><td colspan="8" class="empty-row">' + esc(msg) + "</td></tr>";
    return;
  }

  $("tbody").innerHTML = rows.map((j) => {
    const parts = [];
    if (j.info) parts.push(j.info);
    if (j.detail) parts.push(j.detail);
    const detailText = parts.join(" — ") || "–";
    const detailCls = j.status === "error"
      ? "detail-cell err-txt"
      : j.status === "refused" ? "detail-cell warn-txt" : "detail-cell";
    const fullTime = j.queued_at ? new Date(j.queued_at * 1000).toLocaleString() : "";
    const ago = fmtAgo(j.queued_at, nowSec);
    return "<tr>" +
      '<td class="mono sub">#' + j.id + "</td>" +
      '<td><span class="pill task-pill">' + esc(j.task) + "</span></td>" +
      "<td>" + statusBadge(j) + "</td>" +
      '<td class="' + detailCls + '" title="' + esc(detailText) + '">' + esc(detailText) + "</td>" +
      '<td class="mono" title="' + esc(fullTime) + '">' + esc(fmtTime(j.queued_at)) +
        ' <span class="sub" style="font-family:inherit;font-size:12px">' + esc(ago) + "</span></td>" +
      '<td class="num mono">' + esc(fmtDur(j.wait_s)) + "</td>" +
      '<td class="num mono">' + esc(fmtDur(j.run_s)) + "</td>" +
      '<td class="num mono">' + esc(fmtDur(j.total_s)) + "</td>" +
    "</tr>";
  }).join("");
}

function render(data) {
  lastData = data;
  $("dot").style.background = STATE_COLOR[data.state] || "var(--muted)";
  const sb = $("stateBadge");
  sb.className = "pill " + (STATE_CLASS[data.state] || "st-queued");
  sb.textContent = (STATE_LABEL[data.state] || data.state) + (data.game ? " · " + data.game : "");

  const S = data.summary;
  $("sDone").textContent = S.done;
  $("sQueued").textContent = S.queued;
  $("sRefused").textContent = S.refused;
  $("sError").textContent = S.error;

  const doneRuns = data.history.filter((j) => j.status === "done" && j.run_s != null).map((j) => j.run_s);
  $("sAvg").textContent = doneRuns.length
    ? fmtDur(doneRuns.reduce((a, b) => a + b, 0) / doneRuns.length)
    : "–";

  $("histLimit").textContent = "In-memory history · keeps last " + S.history_limit + " tasks (resets on container restart)";
  renderPipeline(data);
  updateTaskSelect(data);
  renderTable(data);
}

async function refresh() {
  try {
    const r = await fetch("jobs");
    if (!r.ok) throw new Error("HTTP " + r.status);
    const data = await r.json();
    $("errNote").textContent = "";
    $("updated").textContent = (live ? "Live · " : "Paused · ") + new Date().toLocaleTimeString([], { hour12: false });
    render(data);
  } catch (e) {
    $("dot").style.background = "var(--stop)";
    $("errNote").textContent = "Could not load jobs (" + e.message + ")";
  }
}

$("statusSeg").onclick = (e) => {
  const btn = e.target.closest("button[data-status]");
  if (!btn) return;
  statusFilter = btn.dataset.status;
  for (const b of $("statusSeg").querySelectorAll("button")) b.classList.toggle("active", b === btn);
  if (lastData) renderTable(lastData);
};
$("taskFilter").onchange = (e) => { taskFilter = e.target.value; if (lastData) renderTable(lastData); };
$("search").oninput = (e) => { queryFilter = e.target.value; if (lastData) renderTable(lastData); };
$("refreshNow").onclick = () => refresh();
$("pausePoll").onclick = () => {
  live = !live;
  $("pausePoll").textContent = live ? "Pause live" : "Resume live";
  $("pausePoll").classList.toggle("active", !live);
  if (live) refresh();
  else $("updated").textContent = "Live refresh paused";
};

refresh();
setInterval(() => { if (live) refresh(); }, 2000);
</script>
</body>
</html>
"""
