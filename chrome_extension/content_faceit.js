/**
 * Content Script on https://www.faceit.com/*
 * Detects FACEIT CS2 matchroom pages (`/cs2/room/1-...`), caches room metadata for
 * Watch Demo download captures, and renders a compact, readable widget supporting both
 * single-match sends and Armed Batch Mode (zero setInterval status polling).
 */

const FACEIT_ROOM_RE = /\/(?:cs2|csgo)\/room\/(1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i;

let currentMatchId = null;
let cachedRoomMeta = null;
let lastState = {
  backendUrl: "http://127.0.0.1:8765",
  configuredBatchSize: 8,
  armedSingle: false,
  armedBatch: null,
  activeJob: null,
};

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

function setWidgetStatus(text, stageText = "", linkUrl = null, linkLabel = "Open Dashboard ↗") {
  const statusEl = document.getElementById("cs2-duel-status");
  const stageEl = document.getElementById("cs2-duel-stage");
  const linkWrap = document.getElementById("cs2-duel-link-wrap");
  if (statusEl) statusEl.textContent = text;
  if (stageEl) {
    stageEl.textContent = stageText;
    stageEl.classList.toggle("cs2-hidden", !stageText);
  }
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

function isMatchAlreadyInBatch(matchId, armedBatch) {
  if (!matchId || !armedBatch?.jobSnapshot?.items) return false;
  return armedBatch.jobSnapshot.items.some(
    (it) => String(it.match_id || "").toLowerCase() === matchId.toLowerCase()
  );
}

function renderWidgetFromState() {
  const pill = document.getElementById("cs2-duel-pill");
  const btnPrimary = document.getElementById("cs2-duel-send-btn");
  const btnSecondary = document.getElementById("cs2-duel-batch-btn");
  if (!pill || !btnPrimary || !btnSecondary) return;

  const ab = lastState.armedBatch;
  const backendUrl = lastState.backendUrl || "http://127.0.0.1:8765";

  if (ab && (ab.isArmed || (ab.jobSnapshot && !["completed", "partial_error", "failed"].includes(ab.jobSnapshot.status)))) {
    const job = ab.jobSnapshot || {};
    const tgt = Number(ab.targetSize || job.target_count || lastState.configuredBatchSize || 8);
    const queued = Number(job.total_count ?? ab.capturedCount ?? 0);
    const done = Number(job.completed_count ?? 0);
    const pct = Number(job.progress_pct || 0);
    const dashLink = `${backendUrl}/?batch=${encodeURIComponent(ab.batchId)}`;
    const alreadyQueued = isMatchAlreadyInBatch(currentMatchId, ab);

    if (ab.isArmed) {
      pill.textContent = `BATCH ${queued}/${tgt}`;
      pill.className = "cs2-pill cs2-pill-armed";
      btnPrimary.disabled = alreadyQueued;
      btnPrimary.className = "cs2-btn cs2-send-btn";
      btnPrimary.textContent = alreadyQueued ? "✓ Match Queued" : "Queue via API";

      btnSecondary.disabled = false;
      btnSecondary.className = "cs2-btn cs2-btn-danger";
      btnSecondary.textContent = queued === 0 ? "Cancel Batch" : `End Early (${queued})`;

      setWidgetProgress(queued > 0 ? pct : null);
      setWidgetStatus(
        `Armed Batch: ${queued}/${tgt} queued (${done} scored). Click FACEIT 'Watch Demo' to queue match #${queued + 1}.`,
        queued > 0 ? String(job.current_stage || "") : "",
        dashLink,
        "Open Batch on Dashboard ↗"
      );
    } else {
      pill.textContent = `WORKING ${done}/${queued}`;
      pill.className = "cs2-pill cs2-pill-armed";
      btnPrimary.disabled = true;
      btnPrimary.className = "cs2-btn cs2-send-btn";
      btnPrimary.textContent = "Finishing Queue...";

      btnSecondary.disabled = true;
      btnSecondary.className = "cs2-btn";
      btnSecondary.textContent = "Closed";

      setWidgetProgress(pct);
      setWidgetStatus(
        `Processing remaining batch matches (${done}/${queued} done)...`,
        String(job.current_stage || ""),
        dashLink,
        "Open Batch on Dashboard ↗"
      );
    }
    return;
  }

  // Recent single job or finished batch
  const activeJob = lastState.activeJob;
  if (activeJob && !["completed", "partial_error", "failed"].includes(activeJob.status)) {
    const pct = Number(activeJob.progress_pct || 6);
    const dashLink = `${backendUrl}/?batch=${encodeURIComponent(activeJob.batch_id)}`;
    pill.textContent = `${pct}%`;
    pill.className = "cs2-pill cs2-pill-armed";
    btnPrimary.disabled = true;
    btnPrimary.className = "cs2-btn cs2-send-btn";
    btnPrimary.textContent = "Analyzing...";
    btnSecondary.disabled = false;
    btnSecondary.className = "cs2-btn cs2-btn-batch";
    btnSecondary.textContent = `Arm Batch (${lastState.configuredBatchSize})`;
    setWidgetProgress(pct);
    setWidgetStatus(
      "Processing match on localhost...",
      String(activeJob.current_stage || ""),
      dashLink
    );
    return;
  }

  const finishedJob = ab?.jobSnapshot || activeJob;
  if (finishedJob && finishedJob.status === "completed") {
    const dashLink = `${backendUrl}/?batch=${encodeURIComponent(finishedJob.batch_id)}`;
    pill.textContent = "DONE";
    pill.className = "cs2-pill cs2-pill-ok";
    setWidgetProgress(100);
    setWidgetStatus(
      String(finishedJob.current_stage || "Analysis complete!"),
      "",
      dashLink,
      finishedJob.total_count > 1 ? "Open Batch on Dashboard ↗" : "Open Dashboard ↗"
    );
  } else if (lastState.armedSingle) {
    pill.textContent = "ARMED";
    pill.className = "cs2-pill cs2-pill-armed";
    setWidgetProgress(null);
    setWidgetStatus("Armed! Click FACEIT's 'Watch Demo' button on this page.");
  } else {
    pill.textContent = "IDLE";
    pill.className = "cs2-pill";
    setWidgetProgress(null);
    setWidgetStatus(
      currentMatchId ? `Match ${currentMatchId.slice(0, 10)}... ready` : "Ready"
    );
  }

  btnPrimary.disabled = false;
  btnPrimary.className = "cs2-btn cs2-send-btn";
  btnPrimary.textContent = "Send Match";
  btnSecondary.disabled = false;
  btnSecondary.className = "cs2-btn cs2-btn-batch";
  btnSecondary.textContent = `Arm Batch (${lastState.configuredBatchSize})`;
}

async function handleSendMatchClick() {
  const matchId = extractMatchIdFromUrl(window.location.href);
  if (!matchId) return;

  const btn = document.getElementById("cs2-duel-send-btn");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Resolving...";
  }
  setWidgetStatus("Checking localhost server...");

  const statusResp = await new Promise((resolve) =>
    chrome.runtime.sendMessage({ type: "CS2_GET_STATUS" }, resolve)
  );
  if (!statusResp || !statusResp.ok) {
    setWidgetStatus("Localhost server offline. Start run_localhost.bat first.");
    if (btn) {
      btn.disabled = false;
      btn.textContent = "Send Match";
    }
    return;
  }

  lastState.backendUrl = statusResp.backendUrl || lastState.backendUrl;
  lastState.configuredBatchSize = Number(statusResp.status?.armed_batch_size || 8);
  lastState.armedBatch = statusResp.armedBatch || null;

  const meta = cachedRoomMeta || (await fetchFaceitMatchMetadata(matchId));
  cachedRoomMeta = meta;

  if (meta.rawDemoUrl) {
    setWidgetStatus("Requesting signed demo URL...");
    const signedUrl = await tryResolveSignedDemoUrl(meta.rawDemoUrl);
    if (signedUrl) {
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
        if (ingestResp.enqueuedIntoBatch && ingestResp.armedBatch) {
          lastState.armedBatch = ingestResp.armedBatch;
        } else {
          lastState.activeJob = ingestResp.job;
        }
        renderWidgetFromState();
        return;
      }
    }
  }

  if (lastState.armedBatch && lastState.armedBatch.isArmed) {
    renderWidgetFromState();
    setWidgetStatus(
      "API signing unavailable — click FACEIT's 'Watch Demo' button to add this match to your Armed Batch."
    );
    return;
  }

  // Fallback: arm single-match Watch Demo capture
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
  lastState.armedSingle = true;
  renderWidgetFromState();
}

async function handleBatchButtonClick() {
  const ab = lastState.armedBatch;
  if (ab && ab.isArmed) {
    const resp = await new Promise((resolve) =>
      chrome.runtime.sendMessage({ type: "CS2_END_ARMED_BATCH" }, resolve)
    );
    if (resp && resp.ok) {
      lastState.armedBatch = resp.armedBatch || null;
      renderWidgetFromState();
    } else {
      setWidgetStatus(`Error ending batch: ${resp?.error || "unknown"}`);
    }
    return;
  }

  const resp = await new Promise((resolve) =>
    chrome.runtime.sendMessage({ type: "CS2_START_ARMED_BATCH" }, resolve)
  );
  if (resp && resp.ok) {
    lastState.armedBatch = resp.armedBatch;
    lastState.armedSingle = false;
    renderWidgetFromState();
  } else {
    setWidgetStatus(`Could not start batch: ${resp?.error || "Localhost offline"}`);
  }
}

function hydrateStateAndRoomMeta(matchId) {
  chrome.runtime.sendMessage({ type: "CS2_GET_STATUS" }, (resp) => {
    if (resp && resp.ok) {
      lastState.backendUrl = resp.backendUrl || lastState.backendUrl;
      lastState.configuredBatchSize = Number(resp.status?.armed_batch_size || 8);
      lastState.armedSingle = Boolean(resp.armedSingle);
      lastState.armedBatch = resp.armedBatch || null;
      lastState.activeJob = resp.activeJob || null;
      renderWidgetFromState();
    }
  });

  fetchFaceitMatchMetadata(matchId).then((meta) => {
    cachedRoomMeta = meta;
    chrome.runtime.sendMessage({
      type: "CS2_CACHE_MATCH_META",
      matchId,
      faceitMatchUrl: window.location.href,
      mapName: meta.mapName,
      teamA: meta.teamA,
      teamB: meta.teamB,
    }).catch(() => {});
  });
}

function mountOrUpdateWidget() {
  const matchId = extractMatchIdFromUrl(window.location.href);
  const existing = document.getElementById("cs2-duel-prob-widget");

  if (!matchId) {
    currentMatchId = null;
    cachedRoomMeta = null;
    if (existing) existing.remove();
    return;
  }

  if (existing && currentMatchId === matchId) {
    return;
  }

  currentMatchId = matchId;
  cachedRoomMeta = null;
  if (existing) existing.remove();

  const widget = document.createElement("div");
  widget.id = "cs2-duel-prob-widget";
  widget.innerHTML = `
    <div class="cs2-row">
      <div class="cs2-brand-wrap">
        <span class="cs2-tag">CS2</span>
        <span class="cs2-title">Duel Win Prob</span>
      </div>
      <span id="cs2-duel-pill" class="cs2-pill">IDLE</span>
    </div>
    <div class="cs2-btn-row">
      <button id="cs2-duel-send-btn" class="cs2-btn cs2-send-btn" type="button">Send Match</button>
      <button id="cs2-duel-batch-btn" class="cs2-btn cs2-btn-batch" type="button">Arm Batch (8)</button>
    </div>
    <div id="cs2-duel-prog-wrap" class="cs2-prog-track cs2-hidden">
      <div id="cs2-duel-prog-fill" class="cs2-prog-fill" style="width: 6%"></div>
    </div>
    <div id="cs2-duel-status" class="cs2-status">Match ${matchId.slice(0, 10)}... ready</div>
    <div id="cs2-duel-stage" class="cs2-stage cs2-hidden"></div>
    <div id="cs2-duel-link-wrap"></div>
  `;
  document.body.appendChild(widget);

  document.getElementById("cs2-duel-send-btn").addEventListener("click", handleSendMatchClick);
  document.getElementById("cs2-duel-batch-btn").addEventListener("click", handleBatchButtonClick);

  hydrateStateAndRoomMeta(matchId);
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg.type === "CS2_TRIGGER_FROM_POPUP") {
    mountOrUpdateWidget();
    handleSendMatchClick();
    sendResponse({ ok: true });
    return;
  }
  if (msg.type === "CS2_STATE_BROADCAST") {
    if (msg.backendUrl) lastState.backendUrl = msg.backendUrl;
    if (typeof msg.armedSingle === "boolean") lastState.armedSingle = msg.armedSingle;
    if ("armedBatch" in msg) lastState.armedBatch = msg.armedBatch;
    if ("activeJob" in msg && msg.activeJob) lastState.activeJob = msg.activeJob;
    if (msg.error) {
      setWidgetStatus(`Error: ${msg.error}`);
    } else {
      renderWidgetFromState();
    }
  }
});

// Watch SPA URL navigation on FACEIT (route detection only, zero status polling)
mountOrUpdateWidget();
let lastHref = window.location.href;
setInterval(() => {
  if (window.location.href !== lastHref) {
    lastHref = window.location.href;
    mountOrUpdateWidget();
  }
}, 1000);
