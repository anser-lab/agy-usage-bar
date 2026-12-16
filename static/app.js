const $ = (id) => document.getElementById(id);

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

function updateClock() {
  $("utcClock").textContent = new Date().toISOString().slice(11, 19) + "Z";
}
updateClock();
setInterval(updateClock, 1000);

async function refreshUsage() {
  try {
    const res = await fetch("/usage/history?limit=30", { headers: headers() });
    if (!res.ok) {
      $("syncState").textContent = `ERR ${res.status}`;
      return;
    }
    const data = await res.json();
    const snaps = data.snapshots || [];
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
