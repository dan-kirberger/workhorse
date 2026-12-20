"""The status page at /: what the GPU is doing, plus pause/resume. Plain HTML, no build step."""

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
  h1 { font-size:20px; margin:0 0 16px; display:flex; align-items:center; gap:10px; }
  .dot { width:12px; height:12px; border-radius:50%; background:var(--muted); }
  .card { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; margin-bottom:12px; }
  .state { font-size:22px; font-weight:600; }
  .sub { color:var(--muted); }
  .row { display:flex; justify-content:space-between; gap:12px; padding:4px 0; }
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
  <h1><span class="dot" id="dot"></span> workhorse</h1>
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
    <div class="row sub"><span>Queue</span><span id="queue">–</span></div>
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
