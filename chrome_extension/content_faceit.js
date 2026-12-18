/**
 * Content Script on https://www.faceit.com/*
 * Detects FACEIT CS2 matchroom pages (`/cs2/room/1-...`), resolves the match demo URL
 * using the user's logged-in FACEIT session (or arms Watch Demo capture if FACEIT requires
 * user interaction), and uploads the single match to localhost.
 */

const FACEIT_ROOM_RE = /\/(?:cs2|csgo)\/room\/(1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i;

let currentMatchId = null;
let pollInterval = null;

function extractMatchIdFromUrl(url) {
  const m = String(url || "").match(FACEIT_ROOM_RE);
  return m ? m[1].toLowerCase() : null;
}

function findFaceitAuthToken() {
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (!k) continue;
      const v = localStorage.getItem(k) || "";
      if (k.toLowerCase().includes("token") && v.length > 20 && !v.startsWith("{")) {
        return v.replace(/^"|"$/g, "");
      }
    }
  } catch {
    /* ignore storage restrictions */
  }
  return null;
}

async function fetchFaceitMatchMetadata(matchId) {
  const headers = { Accept: "application/json" };
  const token = findFaceitAuthToken();
  if (token) headers.Authorization = `Bearer ${token}`;

  const endpoints = [
    `https://www.faceit.com/api/match/v2/match/${matchId}`,
    `https://api.faceit.com/match/v2/match/${matchId}`,
  ];

  for (const ep of endpoints) {
    try {
      const res = await fetch(ep, { credentials: "include", headers });
      if (!res.ok) continue;
      const json = await res.json();
      const payload = json.payload || json;
      const demoUrls = payload.demoURLs || payload.demo_urls || [];
      const teamA = payload.teams?.faction1?.name || null;
      const teamB = payload.teams?.faction2?.name || null;
      const mapPick = payload.voting?.map?.pick?.[0] || null;
      return {
        rawDemoUrl: demoUrls.length > 0 ? demoUrls[0] : null,
        teamA,
        teamB,
        mapName: mapPick,
        status: payload.status || null,
      };
    } catch {
      /* try next */
    }
  }
  return { rawDemoUrl: null, teamA: null, teamB: null, mapName: null, status: null };
}

async function tryResolveSignedDemoUrl(rawDemoUrl) {
  if (!rawDemoUrl) return null;
  const headers = {
    "Content-Type": "application/json",
    Accept: "application/json",
  };
  const token = findFaceitAuthToken();
  if (token) headers.Authorization = `Bearer ${token}`;

  const signEndpoints = [
    "https://www.faceit.com/api/download/v2/demos/download",
    "https://api.faceit.com/download/v2/demos/download",
  ];

  for (const ep of signEndpoints) {
    try {
      const res = await fetch(ep, {
        method: "POST",
        credentials: "include",
        headers,
        body: JSON.stringify({ resource_url: rawDemoUrl }),
      });
      if (!res.ok) continue;
      const json = await res.json();
      const signed = json?.payload?.download_url || json?.download_url;
      if (signed && signed.startsWith("https://")) {
        return signed;
      }
    } catch {
      /* fall through to Watch Demo capture */
    }
  }
  return null;
}

function setWidgetStatus(text, linkUrl = null, linkLabel = "Open on Localhost Dashboard ↗") {
  const statusEl = document.getElementById("cs2-duel-status");
  const linkWrap = document.getElementById("cs2-duel-link-wrap");
  if (statusEl) statusEl.textContent = text;
  if (linkWrap) {
    linkWrap.innerHTML = linkUrl
      ? `<a class="cs2-open-link" href="${linkUrl}" target="_blank" rel="noopener noreferrer">${linkLabel}</a>`
      : "";
  }
}

function setWidgetProgress(pct) {
  const wrap = document.getElementById("cs2-duel-prog-wrap");
  const fill = document.getElementById("cs2-duel-prog-fill");
  if (!wrap || !fill) return;
  if (pct === null || pct === undefined) {
    wrap.classList.add("cs2-hidden");
  } else {
    wrap.classList.remove("cs2-hidden");
    fill.style.width = `${Math.max(4, Math.min(100, Number(pct)))}%`;
  }
}

function startPollingJob(jobId, batchId, backendUrl) {
  if (pollInterval) clearInterval(pollInterval);
  const dashLink = `${backendUrl}/?batch=${encodeURIComponent(batchId)}`;
  setWidgetProgress(6);
  setWidgetStatus("Working (6%) — Queued on localhost...", dashLink);

  pollInterval = setInterval(() => {
    chrome.runtime.sendMessage({ type: "CS2_POLL_JOB", jobId }, (resp) => {
      if (!resp || !resp.ok) return;
      const job = resp.job;
      const pct = Number(job.progress_pct || 8);
      const elapsed = Number(job.elapsed_seconds || 0).toFixed(0);
      const stageText = job.current_stage || job.items?.[0]?.stage_label || job.status;
      if (job.status === "completed") {
        clearInterval(pollInterval);
        pollInterval = null;
        setWidgetProgress(100);
        const btn = document.getElementById("cs2-duel-send-btn");
        if (btn) {
          btn.disabled = false;
          btn.textContent = "Re-send Match to Localhost";
        }
        setWidgetStatus(
          `✓ Done in ${elapsed}s (${job.model_version || "latest"} · ${job.items?.[0]?.map_name || "scored"})!`,
          dashLink
        );
      } else if (job.status === "failed") {
        clearInterval(pollInterval);
        pollInterval = null;
        setWidgetProgress(null);
        const btn = document.getElementById("cs2-duel-send-btn");
        if (btn) {
          btn.disabled = false;
          btn.textContent = "Retry Send to Localhost";
        }
        setWidgetStatus(`Error: ${job.error || "Failed analyzing demo"}`);
      } else {
        setWidgetProgress(pct);
        setWidgetStatus(`[${pct}% · ${elapsed}s] ${stageText}`, dashLink);
      }
    });
  }, 1200);
}

async function handleSendMatchClick() {
  const matchId = extractMatchIdFromUrl(window.location.href);
  if (!matchId) return;

  const btn = document.getElementById("cs2-duel-send-btn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Resolving FACEIT Demo...";
  }
  setWidgetStatus("Checking localhost server...");

  const statusResp = await new Promise((resolve) =>
    chrome.runtime.sendMessage({ type: "CS2_GET_STATUS" }, resolve)
  );
  if (!statusResp || !statusResp.ok) {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Send Match to Localhost";
    }
    setWidgetStatus("Localhost server offline. Start `run_localhost.bat` first.");
    return;
  }

  setWidgetStatus("Fetching match metadata from FACEIT...");
  const meta = await fetchFaceitMatchMetadata(matchId);

  if (meta.rawDemoUrl) {
    setWidgetStatus("Requesting signed demo URL...");
    const signedUrl = await tryResolveSignedDemoUrl(meta.rawDemoUrl);
    if (signedUrl) {
      setWidgetStatus("Sending match to localhost...");
      const ingestResp = await new Promise((resolve) =>
        chrome.runtime.sendMessage(
          {
            type: "CS2_INGEST_FACEIT_URL",
            payload: {
              faceit_match_id: matchId,
              demo_download_url: signedUrl,
              faceit_match_url: window.location.href,
              map_name: meta.mapName,
              team_a_name: meta.teamA,
              team_b_name: meta.teamB,
            },
          },
          resolve
        )
      );
      if (ingestResp && ingestResp.ok) {
        startPollingJob(ingestResp.job.job_id, ingestResp.job.batch_id, ingestResp.backendUrl);
        return;
      }
    }
  }

  // Fallback: arm Watch Demo listener so clicking FACEIT's own "Watch Demo" button forwards cleanly
  await new Promise((resolve) =>
    chrome.runtime.sendMessage(
      {
        type: "CS2_ARM_WATCH_DEMO_CAPTURE",
        faceitMatchId: matchId,
        faceitMatchUrl: window.location.href,
        mapName: meta.mapName,
        teamA: meta.teamA,
        teamB: meta.teamB,
      },
      resolve
    )
  );

  if (btn) {
    btn.disabled = false;
    btn.textContent = "Armed — Click FACEIT 'Watch Demo'";
  }
  setWidgetStatus(
    "Armed! Click FACEIT's 'Watch Demo' button on this page — the add-on will catch the demo link and send this match straight to localhost."
  );
}

function mountOrUpdateWidget() {
  const matchId = extractMatchIdFromUrl(window.location.href);
  const existing = document.getElementById("cs2-duel-prob-widget");

  if (!matchId) {
    currentMatchId = null;
    if (existing) existing.remove();
    return;
  }

  if (existing && currentMatchId === matchId) {
    return;
  }

  currentMatchId = matchId;
  if (existing) existing.remove();

  const widget = document.createElement("div");
  widget.id = "cs2-duel-prob-widget";
  widget.innerHTML = `
    <div class="cs2-row">
      <span class="cs2-tag">CS2</span>
      <span class="cs2-title">Duel Win Prob Estimate</span>
    </div>
    <button id="cs2-duel-send-btn" class="cs2-send-btn" type="button">
      Send Match to Localhost
    </button>
    <div id="cs2-duel-prog-wrap" class="cs2-prog-track cs2-hidden">
      <div id="cs2-duel-prog-fill" class="cs2-prog-fill" style="width: 6%"></div>
    </div>
    <div id="cs2-duel-status" class="cs2-status">Match ${matchId.slice(0, 10)}... ready</div>
    <div id="cs2-duel-link-wrap"></div>
  `;
  document.body.appendChild(widget);

  document
    .getElementById("cs2-duel-send-btn")
    .addEventListener("click", handleSendMatchClick);
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "CS2_TRIGGER_FROM_POPUP") {
    mountOrUpdateWidget();
    handleSendMatchClick();
    sendResponse({ ok: true });
    return;
  }
  if (msg.type === "CS2_JOB_STARTED" && msg.job) {
    startPollingJob(msg.job.job_id, msg.job.batch_id, msg.backendUrl);
  }
  if (msg.type === "CS2_JOB_ERROR") {
    setWidgetStatus(`Error: ${msg.error}`);
  }
});

// Watch SPA URL navigation on FACEIT
mountOrUpdateWidget();
let lastHref = window.location.href;
setInterval(() => {
  if (window.location.href !== lastHref) {
    lastHref = window.location.href;
    mountOrUpdateWidget();
  }
}, 1000);
