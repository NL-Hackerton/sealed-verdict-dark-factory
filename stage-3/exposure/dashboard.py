"""Self-contained operations dashboard page (R-47..R-49)."""
from __future__ import annotations

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Exposure — Operations Dashboard</title>
<style>
  :root {
    color-scheme: light;
    --bg: #f4f6f8;
    --surface: #ffffff;
    --ink: #17212b;
    --muted: #52606d;
    --line: #d7dde3;
    --accent: #1f5f8b;
    --accent-ink: #ffffff;
    --danger-bg: #fdecec;
    --danger-ink: #9b1c1c;
    --danger-line: #e7a3a3;
    --ok: #17643a;
    --warn: #8a4b00;
    --radius: 10px;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--ink);
    font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    font-size: 16px;
    line-height: 1.45;
  }
  main { max-width: 1100px; margin: 0 auto; padding: 20px 16px 48px; }
  h1 { font-size: 1.5rem; margin: 0 0 4px; letter-spacing: -0.01em; }
  .subtitle { color: var(--muted); margin: 0 0 20px; }
  .panel {
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: var(--radius);
    padding: 16px;
    margin-bottom: 16px;
  }
  .controls { display: flex; flex-wrap: wrap; gap: 12px; align-items: end; }
  .field { display: flex; flex-direction: column; gap: 6px; flex: 1 1 240px; min-width: 0; }
  .field label { font-size: 0.875rem; font-weight: 600; color: var(--muted); }
  input[type="text"], select {
    width: 100%;
    min-height: 40px;
    padding: 8px 10px;
    border: 1px solid var(--line);
    border-radius: 8px;
    background: var(--surface);
    color: var(--ink);
    font: inherit;
  }
  .actions { display: flex; flex-wrap: wrap; gap: 8px; }
  button {
    min-height: 40px;
    padding: 8px 16px;
    border: 1px solid transparent;
    border-radius: 8px;
    font: inherit;
    font-weight: 600;
    cursor: pointer;
    background: var(--accent);
    color: var(--accent-ink);
  }
  button.secondary { background: var(--surface); color: var(--accent); border-color: var(--accent); }
  button:hover { filter: brightness(1.05); }
  input:focus-visible, select:focus-visible, button:focus-visible {
    outline: 3px solid #7fb3d5;
    outline-offset: 2px;
  }
  .error {
    background: var(--danger-bg);
    border: 1px solid var(--danger-line);
    color: var(--danger-ink);
    border-radius: var(--radius);
    padding: 12px 16px;
    margin-bottom: 16px;
    font-weight: 600;
  }
  [hidden] { display: none !important; }
  .summary-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 12px;
  }
  .stat {
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 12px;
    background: var(--bg);
  }
  .stat-label { display: block; font-size: 0.8125rem; color: var(--muted); }
  .stat-value { display: block; font-size: 1.375rem; font-weight: 700; margin-top: 2px; }
  .exposures-head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; flex-wrap: wrap; }
  .exposures-head h2 { font-size: 1.125rem; margin: 0 0 12px; }
  .hint { color: var(--muted); font-size: 0.875rem; margin: 0 0 12px; }
  .table-wrap { overflow-x: auto; }
  .exposure-grid { display: grid; gap: 8px; min-width: 620px; }
  .exposure-row {
    display: grid;
    grid-template-columns: minmax(180px, 1.4fr) minmax(120px, 1fr) minmax(90px, 0.7fr) minmax(100px, 0.7fr);
    gap: 12px;
    align-items: center;
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 10px 12px;
    background: var(--surface);
  }
  .exposure-head { font-size: 0.8125rem; color: var(--muted); font-weight: 600; border: 0; padding: 0 12px; background: transparent; }
  .cell { overflow-wrap: anywhere; }
  .state { font-weight: 700; text-transform: lowercase; }
  @media (max-width: 620px) {
    main { padding: 14px 10px 36px; }
    .exposure-grid { min-width: 0; }
    .exposure-row { grid-template-columns: 1fr; gap: 4px; }
    .exposure-row .cell { display: flex; justify-content: space-between; gap: 12px; }
    .exposure-row .cell::before { content: attr(data-label); color: var(--muted); font-size: 0.8125rem; font-weight: 600; }
    .exposure-head { display: none; }
  }
</style>
</head>
<body>
<main>
  <h1>Exposure — Operations</h1>
  <p class="subtitle">Read the fleet summary and the open exposures for an ecosystem.</p>

  <section class="panel" aria-label="Fleet controls">
    <div class="controls">
      <div class="field">
        <label for="dashboard-token">Operations token</label>
        <input id="dashboard-token" data-testid="dashboard-token" type="text"
               autocomplete="off" spellcheck="false" placeholder="Enter the ops bearer token">
      </div>
      <div class="field" style="flex: 0 1 190px;">
        <label for="exposures-ecosystem">Ecosystem</label>
        <select id="exposures-ecosystem" data-testid="exposures-ecosystem">
          <option value="">All ecosystems</option>
          <option value="plain">plain</option>
          <option value="wren">wren</option>
          <option value="heron">heron</option>
          <option value="crane">crane</option>
        </select>
      </div>
      <div class="actions">
        <button id="dashboard-open" data-testid="dashboard-open" type="button">Open dashboard</button>
        <button id="dashboard-refresh" data-testid="dashboard-refresh" type="button" class="secondary">Refresh</button>
      </div>
    </div>
  </section>

  <div id="dashboard-error" data-testid="dashboard-error" class="error" role="alert" hidden></div>

  <section id="fleet" hidden>
    <div class="panel" aria-label="Summary">
      <div class="summary-grid">
        <div class="stat"><span class="stat-label">Day</span><span class="stat-value" data-testid="summary-day">0</span></div>
        <div class="stat"><span class="stat-label">Open exposures</span><span class="stat-value" data-testid="summary-open-exposures">0</span></div>
        <div class="stat"><span class="stat-label">Overdue</span><span class="stat-value" data-testid="summary-overdue">0</span></div>
        <div class="stat"><span class="stat-label">Exploited open</span><span class="stat-value" data-testid="summary-exploited-open">0</span></div>
        <div class="stat"><span class="stat-label">Risk</span><span class="stat-value" data-testid="summary-risk">0</span></div>
      </div>
    </div>

    <div class="panel" aria-label="Open exposures">
      <div class="exposures-head"><h2>Open exposures</h2></div>
      <p class="hint">First 50 exposures in deployment then advisory order.</p>
      <div class="table-wrap">
        <div class="exposure-grid" aria-label="Exposure table">
          <div class="exposure-row exposure-head">
            <span>Package</span><span>Version</span><span>Fix by</span><span>State</span>
          </div>
        </div>
      </div>
      <div id="exposures" data-testid="exposures" class="exposure-grid"></div>
    </div>
  </section>
</main>
<script>
(function () {
  "use strict";
  var tokenInput = document.getElementById("dashboard-token");
  var select = document.getElementById("exposures-ecosystem");
  var openButton = document.getElementById("dashboard-open");
  var refreshButton = document.getElementById("dashboard-refresh");
  var errorBox = document.getElementById("dashboard-error");
  var fleet = document.getElementById("fleet");
  var exposuresBox = document.getElementById("exposures");
  var lastToken = null;
  var loaded = false;
  var requestId = 0;

  var summaryKeys = [
    ["summary-day", "day"],
    ["summary-open-exposures", "open_exposures"],
    ["summary-overdue", "overdue"],
    ["summary-exploited-open", "exploited_open"],
    ["summary-risk", "risk"]
  ];

  function hideFleet() {
    fleet.hidden = true;
    exposuresBox.replaceChildren();
  }

  function showError(message) {
    loaded = false;
    lastToken = null;
    hideFleet();
    errorBox.textContent = message || "Could not read the fleet.";
    errorBox.hidden = false;
  }

  function clearError() {
    errorBox.hidden = true;
    errorBox.textContent = "";
  }

  function fleetUrl(ecosystem) {
    var url = "/dashboard";
    if (ecosystem) {
      url += "?ecosystem=" + encodeURIComponent(ecosystem);
    }
    return url;
  }

  async function readFleet(token, ecosystem) {
    var response = await fetch(fleetUrl(ecosystem), {
      headers: {
        "Authorization": "Bearer " + token,
        "Accept": "application/json",
        "X-Dashboard-Fleet": "1"
      },
      cache: "no-store"
    });
    if (!response.ok) {
      throw new Error("Request failed with status " + response.status + ".");
    }
    var data = await response.json();
    if (!data || !data.ok) {
      var message = data && data.error && data.error.message
        ? data.error.message
        : "Could not read the fleet.";
      throw new Error(message);
    }
    return data;
  }

  function renderSummary(summary) {
    for (var i = 0; i < summaryKeys.length; i += 1) {
      var testId = summaryKeys[i][0];
      var field = summaryKeys[i][1];
      var element = document.querySelector('[data-testid="' + testId + '"]');
      if (element) {
        element.textContent = String(summary[field]);
      }
    }
  }

  function makeField(row, suffix, label, text, className) {
    var cell = document.createElement("span");
    cell.className = "cell" + (className ? " " + className : "");
    cell.setAttribute("data-label", label);
    cell.setAttribute("data-testid",
      "exposure-" + row.deployment_id + "/" + row.advisory_id + "-" + suffix);
    cell.textContent = text;
    return cell;
  }

  function renderExposures(rows) {
    var fragment = document.createDocumentFragment();
    for (var i = 0; i < rows.length; i += 1) {
      var row = rows[i];
      var element = document.createElement("div");
      element.className = "exposure-row";
      element.setAttribute("data-testid",
        "exposure-" + row.deployment_id + "/" + row.advisory_id);
      var ecosystem = row.ecosystem || "plain";
      var state = row.exploited ? "exploited" : (row.overdue ? "overdue" : "open");
      element.appendChild(makeField(row, "package", "Package",
        ecosystem + " " + row.package, ""));
      element.appendChild(makeField(row, "version", "Version",
        String(row.version), ""));
      element.appendChild(makeField(row, "due", "Fix by",
        String(row.fix_by), ""));
      element.appendChild(makeField(row, "state", "State",
        state, "state"));
      fragment.appendChild(element);
    }
    exposuresBox.replaceChildren(fragment);
  }

  async function loadFleet(keepOnErrorControls) {
    var token = tokenInput.value;
    var ecosystem = select.value;
    var current = ++requestId;
    try {
      var result = await readFleet(token, ecosystem);
      if (current !== requestId) {
        return;
      }
      renderSummary(result.summary);
      renderExposures(result.exposures || []);
      clearError();
      fleet.hidden = false;
      lastToken = token;
      loaded = true;
    } catch (error) {
      if (current !== requestId) {
        return;
      }
      showError(error && error.message ? error.message : "Could not read the fleet.");
    }
  }

  async function reloadExposures() {
    if (!loaded || lastToken === null) {
      return;
    }
    var ecosystem = select.value;
    var current = ++requestId;
    try {
      var data = await readFleet(lastToken, ecosystem);
      if (current !== requestId) {
        return;
      }
      renderExposures(data.exposures || []);
      clearError();
      fleet.hidden = false;
    } catch (error) {
      if (current !== requestId) {
        return;
      }
      showError(error && error.message ? error.message : "Could not read the fleet.");
    }
  }

  openButton.addEventListener("click", function () {
    loadFleet(true);
  });
  refreshButton.addEventListener("click", function () {
    loadFleet(true);
  });
  select.addEventListener("change", function () {
    reloadExposures();
  });
})();
</script>
</body>
</html>
"""
