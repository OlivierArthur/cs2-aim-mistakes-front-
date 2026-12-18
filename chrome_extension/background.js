/**
 * Background Service Worker — CS2 Duel Win Prob Chrome Add-on
 *
 * Supports:
 * - Single-match direct send & armed 'Watch Demo' capture
 * - Armed Batch Mode (awaits N replays configured by backend CS2_ARMED_BATCH_SIZE, default 8)
 * - Chronological FIFO queue monitoring via event-driven async long-wait worker (no status polling)
 * - Premature batch end (closes armed session and finishes queued items cleanly)
 */

const DEFAULT_BACKEND_URL = "http://127.0.0.1:8765";
const DEFAULT_BATCH_SIZE = 8;
const FACEIT_UUID_RE = /(1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i;

let stateLoaded = false;
let armedSingle = null; // { faceitMatchId, faceitMatchUrl, mapName, teamA, teamB, expiresAt, tabId }
let armedBatch = null;  // { jobId, batchId, backendUrl, targetSize, isArmed, capturedCount, stateVersion, jobSnapshot }
let matchMetaCache = {}; // { [matchId]: { faceitMatchUrl, mapName, teamA, teamB, updatedAt } }
let activeJobSnapshot = null; // latest single-match job snapshot for broadcasts

const activeMonitorJobIds = new Set();

async function ensureStateLoaded() {
  if (stateLoaded) return;
  const stored = await chrome.storage.local.get([
    "armedSingle",
    "armedBatch",
    "matchMetaCache",
    "activeJobSnapshot",
  ]);
  armedSingle = stored.armedSingle || null;
  armedBatch = stored.armedBatch || null;
  matchMetaCache = stored.matchMetaCache || {};
  activeJobSnapshot = stored.activeJobSnapshot || null;
  if (armedSingle && Date.now() > armedSingle.expiresAt) {
    armedSingle = null;
  }
  stateLoaded = true;
}

async function persistState() {
  await chrome.storage.local.set({
    armedSingle,
    armedBatch,
    matchMetaCache,
    activeJobSnapshot,
  });
}

async function getBackendUrl() {
  const stored = await chrome.storage.local.get(["backendUrl"]);
  const raw = (stored.backendUrl || DEFAULT_BACKEND_URL).trim().replace(/\/+$/, "");
  return raw || DEFAULT_BACKEND_URL;
}

function extractFaceitMatchId(str) {
  const m = String(str || "").match(FACEIT_UUID_RE);
  return m ? m[1].toLowerCase() : null;
}

function isDemoDownloadUrl(url) {
  const u = String(url || "").toLowerCase();
  return (
    u.includes(".dem.zst") ||
    u.includes(".dem.gz") ||
    u.includes(".dem.bz2") ||
    u.includes("faceit-cdn.net") ||
    u.includes("demos-")
  );
}

function isTerminalStatus(status) {
  return status === "completed" || status === "partial_error" || status === "failed";
}

function pruneMetaCache() {
  const keys = Object.keys(matchMetaCache);
  if (keys.length <= 40) return;
  keys.sort((a, b) => (matchMetaCache[a].updatedAt || 0) - (matchMetaCache[b].updatedAt || 0));
  for (let i = 0; i < keys.length - 40; i++) {
    delete matchMetaCache[keys[i]];
  }
}

async function broadcastState(extra = {}) {
  const backendUrl = await getBackendUrl();
  const payload = {
    type: "CS2_STATE_BROADCAST",
    backendUrl,
    armedSingle: Boolean(armedSingle && Date.now() < armedSingle.expiresAt),
    armedBatch,
    activeJob: activeJobSnapshot,
    ...extra,
  };
  chrome.runtime.sendMessage(payload).catch(() => {});
  try {
    const tabs = await chrome.tabs.query({ url: "https://www.faceit.com/*" });
    for (const tab of tabs) {
      if (tab.id) {
        chrome.tabs.sendMessage(tab.id, payload).catch(() => {});
      }
    }
  } catch {
    /* ignore tab query failures */
  }
}

/**
 * Event-driven async worker that follows a job chronologically from file to file
 * using `/api/jobs/{id}/wait` (condition-variable long-wait, zero setInterval polling),
 * and returns as soon as the queue finishes.
 */
async function runAsyncQueueMonitor(jobId, backendUrl) {
  if (!jobId || activeMonitorJobIds.has(jobId)) return;
  activeMonitorJobIds.add(jobId);

  try {
    let sinceVersion = 0;
    let fileIdx = 0;

    if (armedBatch && armedBatch.jobId === jobId && armedBatch.jobSnapshot) {
      sinceVersion = Number(armedBatch.jobSnapshot.state_version || 0);
    } else if (activeJobSnapshot && activeJobSnapshot.job_id === jobId) {
      sinceVersion = Number(activeJobSnapshot.state_version || 0);
    }

    while (true) {
      const waitUrl =
        `${backendUrl}/api/jobs/${encodeURIComponent(jobId)}/wait` +
        `?since_version=${encodeURIComponent(sinceVersion)}&timeout=15`;
      let res;
      try {
        res = await fetch(waitUrl);
      } catch {
        // Server restarted or temporarily unreachable; exit cleanly without looping forever
        return;
      }
      if (!res.ok) {
        return;
      }

      const job = await res.json();
      sinceVersion = Number(job.state_version || sinceVersion);

      await ensureStateLoaded();
      if (armedBatch && armedBatch.jobId === jobId) {
        armedBatch.jobSnapshot = job;
        armedBatch.stateVersion = sinceVersion;
        armedBatch.capturedCount = Number(job.total_count || 0);
        armedBatch.isArmed = Boolean(job.awaiting_more);
        if (job.target_count) {
          armedBatch.targetSize = Number(job.target_count);
        }
      } else if (job.mode !== "batch") {
        activeJobSnapshot = job;
      } else if (job.total_count === 0 && isTerminalStatus(job.status)) {
        // Cancelled empty armed batch; exit cleanly without overwriting single-job state
        return;
      }

      await persistState();
      await broadcastState({ job });

      // Step chronologically through each completed file in the queue
      const items = Array.isArray(job.items) ? job.items : [];
      while (
        fileIdx < items.length &&
        (items[fileIdx].status === "done" || items[fileIdx].status === "error")
      ) {
        fileIdx += 1;
      }

      // Return cleanly when the queue is closed and all files are processed
      const allProcessed = fileIdx >= items.length;
      if (!job.awaiting_more && (isTerminalStatus(job.status) || allProcessed)) {
        if (isTerminalStatus(job.status)) {
          return;
        }
      }
    }
  } finally {
    activeMonitorJobIds.delete(jobId);
  }
}

async function resolveMatchMetaForDownload(matchId, fallbackTabId) {
  if (matchId && matchMetaCache[matchId]) {
    return { ...matchMetaCache[matchId] };
  }
  let tabUrl = null;
  if (fallbackTabId) {
    try {
      const t = await chrome.tabs.get(fallbackTabId);
      tabUrl = t?.url || null;
    } catch {
      /* ignore */
    }
  } else {
    try {
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
      tabUrl = tabs[0]?.url || null;
    } catch {
      /* ignore */
    }
  }
  const tabMatchId = extractFaceitMatchId(tabUrl);
  if (tabMatchId && matchMetaCache[tabMatchId]) {
    return { ...matchMetaCache[tabMatchId] };
  }
  return {
    faceitMatchUrl: tabUrl && tabUrl.includes("faceit.com") ? tabUrl : null,
    mapName: null,
    teamA: null,
    teamB: null,
  };
}

// Intercept FACEIT demo download ONLY when explicitly armed (Batch or Single)
chrome.downloads.onCreated.addListener(async (downloadItem) => {
  await ensureStateLoaded();
  const targetUrl = downloadItem.finalUrl || downloadItem.url || "";
  if (!targetUrl.startsWith("https://") || !isDemoDownloadUrl(targetUrl)) {
    return;
  }

  // Branch A: Armed Batch Mode
  if (armedBatch && armedBatch.isArmed) {
    try {
      await chrome.downloads.cancel(downloadItem.id);
      await chrome.downloads.erase({ id: downloadItem.id });
    } catch {
      /* ignore if already finished/cancelled */
    }

    const guessedId =
      extractFaceitMatchId(targetUrl) ||
      extractFaceitMatchId(downloadItem.filename || "");
    const meta = await resolveMatchMetaForDownload(guessedId, null);
    const faceitMatchId =
      guessedId ||
      extractFaceitMatchId(meta.faceitMatchUrl) ||
      `batch_match_${armedBatch.capturedCount + 1}`;

    try {
      const res = await fetch(
        `${armedBatch.backendUrl}/api/ingest/armed-batch/${encodeURIComponent(armedBatch.jobId)}/enqueue`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            faceit_match_id: faceitMatchId,
            demo_download_url: targetUrl,
            faceit_match_url: meta.faceitMatchUrl || null,
            map_name: meta.mapName || null,
            team_a_name: meta.teamA || null,
            team_b_name: meta.teamB || null,
          }),
        }
      );
      const job = await res.json();
      if (!res.ok) {
        if (res.status === 409) {
          armedBatch.isArmed = false;
          await persistState();
        }
        throw new Error(job.detail || `HTTP ${res.status}`);
      }

      armedBatch.jobSnapshot = job;
      armedBatch.capturedCount = Number(job.total_count || 0);
      armedBatch.isArmed = Boolean(job.awaiting_more);
      armedBatch.stateVersion = Number(job.state_version || 0);
      if (job.target_count) armedBatch.targetSize = Number(job.target_count);

      await persistState();
      await broadcastState({ job });
      runAsyncQueueMonitor(armedBatch.jobId, armedBatch.backendUrl);
    } catch (err) {
      await broadcastState({ error: err.message || "Failed enqueuing demo into armed batch" });
    }
    return;
  }

  // Branch B: Armed Single Match Mode
  if (!armedSingle || Date.now() > armedSingle.expiresAt) {
    armedSingle = null;
    await persistState();
    return;
  }

  const captured = { ...armedSingle };
  armedSingle = null;
  await persistState();

  try {
    await chrome.downloads.cancel(downloadItem.id);
    await chrome.downloads.erase({ id: downloadItem.id });
  } catch {
    /* ignore if already finished/cancelled */
  }

  try {
    const backendUrl = await getBackendUrl();
    const res = await fetch(`${backendUrl}/api/ingest/faceit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        faceit_match_id: captured.faceitMatchId,
        demo_download_url: targetUrl,
        faceit_match_url: captured.faceitMatchUrl,
        map_name: captured.mapName || null,
        team_a_name: captured.teamA || null,
        team_b_name: captured.teamB || null,
      }),
    });
    const job = await res.json();
    if (!res.ok) {
      throw new Error(job.detail || `HTTP ${res.status}`);
    }
    activeJobSnapshot = job;
    await persistState();
    await broadcastState({ job });
    runAsyncQueueMonitor(job.job_id, backendUrl);
  } catch (err) {
    await broadcastState({ error: err.message || "Failed sending demo URL to localhost" });
  }
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    await ensureStateLoaded();
    const backendUrl = await getBackendUrl();

    if (msg.type === "CS2_CACHE_MATCH_META" && msg.matchId) {
      matchMetaCache[String(msg.matchId).toLowerCase()] = {
        faceitMatchUrl: msg.faceitMatchUrl || null,
        mapName: msg.mapName || null,
        teamA: msg.teamA || null,
        teamB: msg.teamB || null,
        updatedAt: Date.now(),
      };
      pruneMetaCache();
      await persistState();
      sendResponse({ ok: true });
      return;
    }

    if (msg.type === "CS2_GET_STATUS") {
      try {
        const res = await fetch(`${backendUrl}/api/status`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const status = await res.json();

        // Single-shot refresh of stored armedBatch so popup/widget shows up-to-date state
        if (armedBatch && armedBatch.jobId) {
          try {
            const jRes = await fetch(
              `${armedBatch.backendUrl || backendUrl}/api/jobs/${encodeURIComponent(armedBatch.jobId)}`
            );
            if (jRes.ok) {
              const latestJob = await jRes.json();
              armedBatch.jobSnapshot = latestJob;
              armedBatch.capturedCount = Number(latestJob.total_count || 0);
              armedBatch.isArmed = Boolean(latestJob.awaiting_more);
              armedBatch.stateVersion = Number(latestJob.state_version || 0);
              if (latestJob.target_count) armedBatch.targetSize = Number(latestJob.target_count);
              await persistState();
              if (
                latestJob.awaiting_more ||
                latestJob.status === "queued" ||
                latestJob.status === "running"
              ) {
                runAsyncQueueMonitor(armedBatch.jobId, armedBatch.backendUrl || backendUrl);
              }
            } else if (jRes.status === 404) {
              armedBatch = null;
              await persistState();
            }
          } catch {
            /* keep cached snapshot */
          }
        }

        sendResponse({
          ok: true,
          backendUrl,
          status,
          armedSingle: Boolean(armedSingle && Date.now() < armedSingle.expiresAt),
          armedBatch,
          activeJob: activeJobSnapshot,
        });
      } catch (err) {
        sendResponse({
          ok: false,
          backendUrl,
          error: err.message || "Localhost server unreachable",
          armedBatch,
        });
      }
      return;
    }

    if (msg.type === "CS2_START_ARMED_BATCH") {
      try {
        const stRes = await fetch(`${backendUrl}/api/status`);
        if (!stRes.ok) throw new Error(`Localhost offline (HTTP ${stRes.status})`);
        const st = await stRes.json();
        const targetSize = Number(st.armed_batch_size || DEFAULT_BATCH_SIZE);

        const startRes = await fetch(`${backendUrl}/api/ingest/armed-batch/start`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            target_size: targetSize,
            batch_name: msg.batchName || null,
          }),
        });
        const job = await startRes.json();
        if (!startRes.ok) throw new Error(job.detail || `HTTP ${startRes.status}`);

        armedSingle = null;
        armedBatch = {
          jobId: job.job_id,
          batchId: job.batch_id,
          backendUrl,
          targetSize: Number(job.target_count || targetSize),
          isArmed: true,
          capturedCount: 0,
          stateVersion: Number(job.state_version || 1),
          jobSnapshot: job,
        };
        await persistState();
        await broadcastState({ job });
        runAsyncQueueMonitor(job.job_id, backendUrl);
        sendResponse({ ok: true, backendUrl, armedBatch, job });
      } catch (err) {
        sendResponse({ ok: false, error: err.message || "Failed starting armed batch" });
      }
      return;
    }

    if (msg.type === "CS2_END_ARMED_BATCH") {
      if (!armedBatch || !armedBatch.jobId) {
        sendResponse({ ok: true, armedBatch: null });
        return;
      }
      const targetJobId = armedBatch.jobId;
      const targetBackend = armedBatch.backendUrl || backendUrl;
      armedBatch.isArmed = false;
      await persistState();

      try {
        const res = await fetch(
          `${targetBackend}/api/ingest/armed-batch/${encodeURIComponent(targetJobId)}/end`,
          { method: "POST" }
        );
        const job = await res.json();
        if (!res.ok) throw new Error(job.detail || `HTTP ${res.status}`);

        armedBatch.jobSnapshot = job;
        armedBatch.isArmed = false;
        armedBatch.capturedCount = Number(job.total_count || 0);
        armedBatch.stateVersion = Number(job.state_version || armedBatch.stateVersion);
        if (job.total_count === 0) {
          armedBatch = null;
        } else {
          runAsyncQueueMonitor(targetJobId, targetBackend);
        }
        await persistState();
        await broadcastState({ job });
        sendResponse({ ok: true, backendUrl: targetBackend, armedBatch, job });
      } catch (err) {
        await broadcastState({ error: err.message });
        sendResponse({ ok: false, error: err.message });
      }
      return;
    }

    if (msg.type === "CS2_DISMISS_BATCH_CARD") {
      if (armedBatch && !armedBatch.isArmed) {
        const st = armedBatch.jobSnapshot?.status;
        if (!st || isTerminalStatus(st)) {
          armedBatch = null;
          await persistState();
          await broadcastState();
        }
      }
      sendResponse({ ok: true, armedBatch });
      return;
    }

    if (msg.type === "CS2_INGEST_FACEIT_URL") {
      try {
        let url;
        let body;
        let enqueuedIntoBatch = false;

        if (armedBatch && armedBatch.isArmed) {
          enqueuedIntoBatch = true;
          url = `${armedBatch.backendUrl || backendUrl}/api/ingest/armed-batch/${encodeURIComponent(armedBatch.jobId)}/enqueue`;
          body = {
            faceit_match_id: msg.payload.faceit_match_id,
            demo_download_url: msg.payload.demo_download_url,
            faceit_match_url: msg.payload.faceit_match_url || null,
            map_name: msg.payload.map_name || null,
            team_a_name: msg.payload.team_a_name || null,
            team_b_name: msg.payload.team_b_name || null,
          };
        } else {
          url = `${backendUrl}/api/ingest/faceit`;
          body = msg.payload;
        }

        const res = await fetch(url, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const job = await res.json();
        if (!res.ok) {
          throw new Error(job.detail || `HTTP ${res.status}`);
        }

        if (enqueuedIntoBatch && armedBatch) {
          armedBatch.jobSnapshot = job;
          armedBatch.capturedCount = Number(job.total_count || 0);
          armedBatch.isArmed = Boolean(job.awaiting_more);
          armedBatch.stateVersion = Number(job.state_version || 0);
          if (job.target_count) armedBatch.targetSize = Number(job.target_count);
        } else {
          armedSingle = null;
          activeJobSnapshot = job;
        }

        await persistState();
        await broadcastState({ job });
        runAsyncQueueMonitor(job.job_id, enqueuedIntoBatch ? armedBatch.backendUrl : backendUrl);
        sendResponse({ ok: true, backendUrl, job, enqueuedIntoBatch, armedBatch });
      } catch (err) {
        sendResponse({ ok: false, backendUrl, error: err.message });
      }
      return;
    }

    if (msg.type === "CS2_ARM_WATCH_DEMO_CAPTURE") {
      const tabId = msg.tabId || (sender.tab ? sender.tab.id : null);
      armedSingle = {
        faceitMatchId: msg.faceitMatchId || "faceit_match",
        faceitMatchUrl: msg.faceitMatchUrl || null,
        mapName: msg.mapName || null,
        teamA: msg.teamA || null,
        teamB: msg.teamB || null,
        tabId,
        expiresAt: Date.now() + 3 * 60 * 1000,
      };
      await persistState();
      await broadcastState();
      sendResponse({ ok: true, armed: true, expiresInSec: 180 });
      return;
    }
  })();

  return true; // keep async message channel open
});
