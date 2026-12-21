"""Self-contained dashboard page served by GET /dashboard.

The page exposes the data-testid attributes documented in spec stage 2. No
external resources: one inline stylesheet and one inline script, served with a
single document. The fleet values are only fetched after the ops token in
`dashboard-token` is read by `dashboard-open` — nothing is shown before that.
"""
from __future__ import annotations

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Exposure dashboard</title>
<style>
  * { box-sizing: border-box; }
  body { font-family: system-ui, sans-serif; margin: 2rem; max-width: 62rem; }
  h1 { margin: 0 0 0.5rem; }
  .muted { color: #6b7280; font-size: 0.9rem; }
  .controls { display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center; margin: 1rem 0; }
  input[type="text"] { padding: 0.4rem 0.5rem; font-family: ui-monospace, monospace; width: 30rem; font-size: 0.9rem; }
  button { padding: 0.45rem 1rem; font-size: 0.95rem; cursor: pointer; }
  #dashboard-error { color: #b00020; background: #fff0f1; border: 1px solid #b00020; padding: 0.55rem 0.8rem; border-radius: 0.25rem; margin: 0.5rem 0; }
  #summary-wrap { background: #f7f8fa; border: 1px solid #e2e4e9; border-radius: 0.35rem; padding: 0.7rem 1rem; margin-bottom: 1rem; }
  #summary-wrap div { display: inline-block; margin-right: 1.6rem; vertical-align: top; }
  #summary-wrap dt { font-size: 0.7rem; text-transform: uppercase; color: #6b7280; letter-spacing: 0.06em; }
  #summary-wrap dd { margin: 0.1rem 0 0; font-weight: 600; font-size: 1.3rem; }
  label.ecosystem-filter { font-size: 0.9rem; }
  select { padding: 0.35rem 0.5rem; font-size: 0.95rem; }
  #exposures { }
  .exposure-row { border: 1px solid #e2e4e9; border-radius: 0.3rem; padding: 0.45rem 0.7rem; margin: 0.3rem 0; font-family: ui-monospace, monospace; display: flex; gap: 1rem; flex-wrap: wrap; }
  .exposure-row span { white-space: nowrap; }
</style>
</head>
<body>
  <h1>Exposure dashboard</h1>
  <p class="muted">Enter the ops token and press <strong>Open</strong> — the token is never stored.</p>
  <div class="controls">
    <input type="text" data-testid="dashboard-token" placeholder="ops token" autocomplete="off">
    <button data-testid="dashboard-open" type="button">Open</button>
    <button data-testid="dashboard-refresh" type="button">Refresh</button>
  </div>
  <div data-testid="dashboard-error" hidden></div>
  <div id="summary-wrap" hidden>
    <div><dt>Day</dt><dd data-testid="summary-day"></dd></div>
    <div><dt>Open exposures</dt><dd data-testid="summary-open-exposures"></dd></div>
    <div><dt>Overdue</dt><dd data-testid="summary-overdue"></dd></div>
    <div><dt>Exploited open</dt><dd data-testid="summary-exploited-open"></dd></div>
    <div><dt>Risk</dt><dd data-testid="summary-risk"></dd></div>
  </div>
  <label class="ecosystem-filter">Ecosystem
    <select data-testid="exposures-ecosystem">
      <option value="">Every ecosystem</option>
      <option value="plain">plain</option>
      <option value="wren">wren</option>
      <option value="heron">heron</option>
      <option value="crane">crane</option>
    </select>
  </label>
  <div data-testid="exposures" hidden></div>
  <script>
    const el = (id) => document.querySelector(`[data-testid='${id}']`);
    function esc(text) {
      return String(text).replace(/[&<>"]/g, (c) =>
        ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    }
    async function loadFleet() {
      const token = el("dashboard-token").value;
      const errEl = el("dashboard-error");
      const summaryWrap = document.getElementById("summary-wrap");
      const exposuresWrap = el("exposures");
      const ecosystem = el("exposures-ecosystem").value;
      const url = ecosystem ? "/exposures?ecosystem=" + encodeURIComponent(ecosystem) : "/exposures";
      try {
        const [sumRes, expRes] = await Promise.all([
          fetch("/summary", { headers: { "Authorization": "Bearer " + token } }),
          fetch(url, { headers: { "Authorization": "Bearer " + token } }),
        ]);
        if (!sumRes.ok || !expRes.ok) {
          const errBody = await sumRes.json().catch(() => null);
          const msg = errBody && errBody.error ? errBody.error.message : "Token rejected (" + sumRes.status + ")";
          errEl.textContent = msg;
          errEl.hidden = false;
          summaryWrap.hidden = true;
          exposuresWrap.hidden = true;
          return;
        }
        const sum = await sumRes.json();
        const exp = await expRes.json();
        errEl.hidden = true;
        summaryWrap.hidden = false;
        el("summary-day").textContent = String(sum.day);
        el("summary-open-exposures").textContent = String(sum.open_exposures);
        el("summary-overdue").textContent = String(sum.overdue);
        el("summary-exploited-open").textContent = String(sum.exploited_open);
        el("summary-risk").textContent = String(sum.risk);
        const rows = Array.isArray(exp.exposures) ? exp.exposures.slice(0, 50) : [];
        exposuresWrap.hidden = false;
        exposuresWrap.innerHTML = "";
        for (const row of rows) {
          const slug = "exposure-" + row.deployment_id + "/" + row.advisory_id;
          const state = row.exploited ? "exploited" : (row.overdue ? "overdue" : "open");
          const div = document.createElement("div");
          div.className = "exposure-row";
          div.setAttribute("data-testid", slug);
          div.innerHTML =
            '<span data-testid="' + esc(slug) + '-package">' + esc(row.ecosystem + " " + row.package) + "</span>" +
            '<span data-testid="' + esc(slug) + '-version">' + esc(row.version) + "</span>" +
            '<span data-testid="' + esc(slug) + '-due">' + esc(row.fix_by) + "</span>" +
            '<span data-testid="' + esc(slug) + '-state">' + esc(state) + "</span>";
          exposuresWrap.appendChild(div);
        }
      } catch (err) {
        errEl.textContent = "Cannot reach the fleet.";
        errEl.hidden = false;
        summaryWrap.hidden = true;
        exposuresWrap.hidden = true;
      }
    }
    document.getElementById("summary-wrap").hidden = true;
    el("exposures").hidden = true;
    el("dashboard-open").addEventListener("click", () => loadFleet());
    el("dashboard-refresh").addEventListener("click", () => loadFleet());
    el("exposures-ecosystem").addEventListener("change", () => loadFleet());
  </script>
</body>
</html>
"""
