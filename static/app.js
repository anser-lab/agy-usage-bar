const $ = (id) => document.getElementById(id);

const SVG_NS = "http://www.w3.org/2000/svg";
const THEME_KEY = "agy_viewer_theme";
const VALID_THEMES = new Set(["antigravity", "cyberpunk", "ocean", "traffic", "mono"]);

const TREND_METRICS = [
  { key: "ctx_used_pct", label: "CONTEXT USED (%)", cls: "spark-ctx" },
  { key: "quota_5h_remaining_pct", label: "5H REMAINING (%)", cls: "spark-5h" },
  { key: "quota_7d_remaining_pct", label: "7D REMAINING (%)", cls: "spark-7d" },
];

const headers = () => {
  const h = { "Content-Type": "application/json" };
  const k = $("apiKey").value.trim();
  if (k) h["X-API-Key"] = k;
  return h;
};

function clearEl(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
}

function makeBadge(text, cls) {
  const span = document.createElement("span");
  span.className = "badge " + (cls || "muted");
  span.textContent = text;
  return span;
}

function quotaClass(remainingPct) {
  if (remainingPct == null) return "muted";
  if (remainingPct <= 15) return "crit";
  if (remainingPct <= 40) return "warn";
  return "ok";
}

function formatCountdownShort(isoStr) {
  if (!isoStr) return "";
  const ms = Date.parse(isoStr) - Date.now();
  if (Number.isNaN(ms) || ms <= 0) return " (now)";
  const totalMins = Math.floor(ms / 60000);
  const days = Math.floor(totalMins / 1440);
  const hours = Math.floor((totalMins % 1440) / 60);
  const mins = totalMins % 60;
  if (days > 0) return ` (${days}d${hours}h)`;
  if (hours > 0) return ` (${hours}h${String(mins).padStart(2, "0")}m)`;
  return ` (${mins}m)`;
}

function applyTheme(theme) {
  const chosen = VALID_THEMES.has(theme) ? theme : "antigravity";
  document.documentElement.setAttribute("data-theme", chosen);
  const select = $("themeSelect");
  if (select && select.value !== chosen) {
    select.value = chosen;
  }
  try {
    window.localStorage.setItem(THEME_KEY, chosen);
  } catch (_err) {
    // Ignore storage errors in restricted contexts.
  }
}

function initTheme() {
  let saved = "antigravity";
  try {
    const raw = window.localStorage.getItem(THEME_KEY);
    if (raw && VALID_THEMES.has(raw)) saved = raw;
  } catch (_err) {
    saved = "antigravity";
  }
  applyTheme(saved);
  const select = $("themeSelect");
  if (select) {
    select.addEventListener("change", (ev) => {
      applyTheme(ev.target.value);
    });
  }
}

function svgEl(tag, attrs) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    el.setAttribute(k, String(v));
  }
  return el;
}

function pctToY(pct) {
  const clamped = Math.max(0, Math.min(100, pct));
  return 60 - (clamped / 100) * 52;
}

function buildSparklineSvg(values, metricLabel, metricCls) {
  const svg = svgEl("svg", {
    class: `sparkline ${metricCls}`,
    viewBox: "0 0 280 64",
    role: "img",
    "aria-label": `${metricLabel} sparkline`,
  });

  svg.append(
    svgEl("line", { class: "spark-grid", x1: 0, y1: 32, x2: 280, y2: 32 }),
    svgEl("line", { class: "spark-grid", x1: 0, y1: 60, x2: 280, y2: 60 })
  );

  if (values.length === 0) {
    const emptyText = svgEl("text", {
      class: "spark-empty",
      x: 140,
      y: 36,
      "text-anchor": "middle",
    });
    emptyText.textContent = "NO SAMPLES";
    svg.append(emptyText);
    return svg;
  }

  if (values.length === 1) {
    const y = pctToY(values[0]).toFixed(1);
    svg.append(
      svgEl("polyline", { class: "spark-line", points: `4,${y} 276,${y}` }),
      svgEl("circle", { class: "spark-dot", cx: 140, cy: y, r: 3.5 })
    );
    return svg;
  }

  const coords = values.map((val, idx) => {
    const x = (4 + (idx / (values.length - 1)) * 272).toFixed(1);
    const y = pctToY(val).toFixed(1);
    return [x, y];
  });
  const linePoints = coords.map(([x, y]) => `${x},${y}`).join(" ");
  const areaPoints = `4,60 ${linePoints} 276,60`;
  const [lastX, lastY] = coords[coords.length - 1];

  svg.append(
    svgEl("polygon", { class: "spark-area", points: areaPoints }),
    svgEl("polyline", { class: "spark-line", points: linePoints }),
    svgEl("circle", { class: "spark-dot", cx: lastX, cy: lastY, r: 3 })
  );
  return svg;
}

function renderTrends(snaps) {
  const grid = $("trendsGrid");
  if (!grid) return;
  clearEl(grid);

  const chrono = [...snaps].reverse();
  const winEl = $("trendsWindow");
  if (winEl) winEl.textContent = `${chrono.length} SAMPLES`;

  for (const metric of TREND_METRICS) {
    const vals = [];
    for (const s of chrono) {
      const raw = s[metric.key];
      if (raw != null && Number.isFinite(Number(raw))) {
        vals.push(Number(raw));
      }
    }

    const card = document.createElement("div");
    card.className = "trend-card";

    const head = document.createElement("div");
    head.className = "trend-head";

    const title = document.createElement("span");
    title.className = "trend-title";
    title.textContent = metric.label;

    const latestSpan = document.createElement("span");
    latestSpan.className = "trend-latest mono";
    const latestVal = vals.length ? vals[vals.length - 1] : null;
    latestSpan.textContent = latestVal != null ? `${latestVal.toFixed(0)}%` : "--";
    head.append(title, latestSpan);

    const svg = buildSparklineSvg(vals, metric.label, metric.cls);

    const stats = document.createElement("div");
    stats.className = "trend-stats mono";
    const minSpan = document.createElement("span");
    const maxSpan = document.createElement("span");
    const curSpan = document.createElement("span");
    if (vals.length) {
      const minVal = Math.min(...vals);
      const maxVal = Math.max(...vals);
      minSpan.textContent = `MIN ${minVal.toFixed(0)}%`;
      maxSpan.textContent = `MAX ${maxVal.toFixed(0)}%`;
      curSpan.textContent = `LATEST ${latestVal.toFixed(0)}%`;
    } else {
      minSpan.textContent = "MIN --";
      maxSpan.textContent = "MAX --";
      curSpan.textContent = "LATEST --";
    }
    stats.append(minSpan, maxSpan, curSpan);

    card.append(head, svg, stats);
    grid.appendChild(card);
  }
}

function renderWorkspaces(workspaces) {
  const box = $("workspacesBox");
  if (!box) return;
  clearEl(box);

  const countEl = $("workspacesCount");
  if (countEl) countEl.textContent = `${workspaces.length} WORKSPACES`;

  if (!workspaces.length) {
    const empty = document.createElement("div");
    empty.className = "empty-note";
    empty.textContent = "No workspace rollups recorded yet.";
    box.appendChild(empty);
    return;
  }

  for (const w of workspaces) {
    const card = document.createElement("div");
    card.className = "workspace-card";

    const title = document.createElement("div");
    title.className = "workspace-title";
    title.textContent = w.workspace_name || "global";

    const meta = document.createElement("div");
    meta.className = "card-meta";
    if (w.git_branch) {
      meta.append(makeBadge(w.git_branch, "muted"));
    }
    meta.append(
      makeBadge(w.model_name || "Antigravity", "muted"),
      makeBadge(`${w.snapshot_count} SNAPS`, "muted")
    );
    if (w.latest_quota_5h_remaining_pct != null) {
      meta.append(
        makeBadge(
          `5H ${Number(w.latest_quota_5h_remaining_pct).toFixed(0)}%`,
          quotaClass(w.latest_quota_5h_remaining_pct)
        )
      );
    }
    if (w.latest_quota_7d_remaining_pct != null) {
      meta.append(
        makeBadge(
          `7D ${Number(w.latest_quota_7d_remaining_pct).toFixed(0)}%`,
          quotaClass(w.latest_quota_7d_remaining_pct)
        )
      );
    }

    const body = document.createElement("div");
    body.className = "card-body mono";
    const latestCtx = w.latest_ctx_used_pct != null ? `${Number(w.latest_ctx_used_pct).toFixed(0)}%` : "--";
    const avgCtx = w.avg_ctx_used_pct != null ? `${Number(w.avg_ctx_used_pct).toFixed(0)}%` : "--";
    body.textContent = `ctx latest ${latestCtx} | avg ${avgCtx} | ${w.last_recorded_at || "--"}`;

    card.append(title, meta, body);
    box.appendChild(card);
  }
}

function updateClock() {
  $("utcClock").textContent = new Date().toISOString().slice(11, 19) + "Z";
}
updateClock();
setInterval(updateClock, 1000);
initTheme();
renderTrends([]);

async function refreshUsage() {
  try {
    const reqHeaders = headers();
    const [histRes, wsRes] = await Promise.all([
      fetch("/usage/history?limit=30", { headers: reqHeaders }),
      fetch("/usage/workspaces?limit=50", { headers: reqHeaders }),
    ]);

    if (!histRes.ok || !wsRes.ok) {
      const code = !histRes.ok ? histRes.status : wsRes.status;
      $("syncState").textContent = `ERR ${code}`;
      return;
    }

    const [histData, wsData] = await Promise.all([histRes.json(), wsRes.json()]);
    const snaps = histData.snapshots || [];
    const workspaces = wsData.workspaces || [];

    $("syncState").textContent = "LIVE";
    $("historyCount").textContent = `${snaps.length} RECORDS`;

    if (snaps.length > 0) {
      const s = snaps[0];
      const ws = s.workspace_name ? (s.git_branch ? `${s.workspace_name}:${s.git_branch}` : s.workspace_name) : "GLOBAL";
      $("cliWorkspace").textContent = `${ws} // ${s.model_name || "Antigravity"}`;
      const modeBits = [s.plan_tier, s.effort, s.mode].filter(Boolean);
      $("cliMode").textContent = modeBits.length ? modeBits.join(" · ") : "--";
      $("cliContext").textContent = s.ctx_used_pct != null ? `${Number(s.ctx_used_pct).toFixed(0)}%` : "--";
      const q5 = s.quota_5h_remaining_pct != null ? `${Number(s.quota_5h_remaining_pct).toFixed(0)}%${formatCountdownShort(s.quota_5h_reset_at)}` : "N/A";
      const q7 = s.quota_7d_remaining_pct != null ? `${Number(s.quota_7d_remaining_pct).toFixed(0)}%${formatCountdownShort(s.quota_7d_reset_at)}` : "N/A";
      $("cliQuotas").textContent = `${q5} / ${q7}`;
    }

    renderTrends(snaps);
    renderWorkspaces(workspaces);

    const box = $("historyBox");
    clearEl(box);
    if (!snaps.length) {
      const empty = document.createElement("div");
      empty.className = "empty-note";
      empty.textContent = "No CLI snapshots recorded yet. Set AGY_USAGE_SYNC_URL=http://127.0.0.1:8000/usage/snapshots to stream live.";
      box.appendChild(empty);
      return;
    }

    for (const s of snaps) {
      const card = document.createElement("div");
      card.className = "card";
      const meta = document.createElement("div");
      meta.className = "card-meta";
      const wsLabel = s.workspace_name ? (s.git_branch ? `${s.workspace_name}:${s.git_branch}` : s.workspace_name) : "global";
      meta.append(
        makeBadge(s.model_name || "Antigravity", "muted"),
        makeBadge(wsLabel, "muted")
      );
      if (s.effort || s.mode) {
        meta.append(makeBadge([s.effort, s.mode].filter(Boolean).join(" · "), "muted"));
      }
      if (s.quota_5h_remaining_pct != null) {
        meta.append(makeBadge(`5H ${Number(s.quota_5h_remaining_pct).toFixed(0)}%`, quotaClass(s.quota_5h_remaining_pct)));
      }
      if (s.quota_7d_remaining_pct != null) {
        meta.append(makeBadge(`7D ${Number(s.quota_7d_remaining_pct).toFixed(0)}%`, quotaClass(s.quota_7d_remaining_pct)));
      }

      const body = document.createElement("div");
      body.className = "card-body mono";
      const ctxPart = s.ctx_used_pct != null ? `ctx ${Number(s.ctx_used_pct).toFixed(0)}%` : "ctx --";
      body.textContent = `${s.recorded_at} | ${ctxPart}`;
      card.append(meta, body);
      box.appendChild(card);
    }
  } catch (_err) {
    $("syncState").textContent = "OFFLINE";
  }
}

$("refreshBtn").addEventListener("click", refreshUsage);
refreshUsage();
setInterval(refreshUsage, 10000);
