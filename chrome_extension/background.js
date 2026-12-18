/**
 * Background Service Worker — CS2 Duel Win Prob Chrome Add-on (Per-Match Uploader)
 * Communicates with localhost backend (default http://127.0.0.1:8765) and captures
 * user-initiated FACEIT demo downloads when armed.
 */

const DEFAULT_BACKEND_URL = "http://127.0.0.1:8765";

// Armed state when waiting for user to click FACEIT's own "Watch Demo" button
let armedCapture = null; // { faceitMatchId, faceitMatchUrl, mapName, teamA, teamB, expiresAt, tabId }

async function getBackendUrl() {
  const stored = await chrome.storage.local.get(["backendUrl"]);
  const raw = (stored.backendUrl || DEFAULT_BACKEND_URL).trim().replace(/\/+$/, "");
  return raw || DEFAULT_BACKEND_URL;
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

// Intercept FACEIT demo download ONLY when explicitly armed by the user
chrome.downloads.onCreated.addListener(async (downloadItem) => {
  if (!armedCapture || Date.now() > armedCapture.expiresAt) {
    armedCapture = null;
    return;
  }
  const targetUrl = downloadItem.finalUrl || downloadItem.url || "";
  if (!targetUrl.startsWith("https://") || !isDemoDownloadUrl(targetUrl)) {
    return;
  }

  const captured = { ...armedCapture };
  armedCapture = null;

  // Cancel redundant browser file save since localhost streams & decompresses it directly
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
    if (captured.tabId) {
      chrome.tabs.sendMessage(captured.tabId, {
        type: "CS2_JOB_STARTED",
        job,
        backendUrl,
      }).catch(() => {});
    }
  } catch (err) {
    if (captured.tabId) {
      chrome.tabs.sendMessage(captured.tabId, {
        type: "CS2_JOB_ERROR",
        error: err.message || "Failed sending demo URL to localhost",
      }).catch(() => {});
    }
  }
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    const backendUrl = await getBackendUrl();

    if (msg.type === "CS2_GET_STATUS") {
      try {
        const res = await fetch(`${backendUrl}/api/status`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const status = await res.json();
        sendResponse({
          ok: true,
          backendUrl,
          status,
          armed: Boolean(armedCapture && Date.now() < armedCapture.expiresAt),
        });
      } catch (err) {
        sendResponse({
          ok: false,
          backendUrl,
          error: err.message || "Localhost server unreachable",
        });
      }
      return;
    }

    if (msg.type === "CS2_INGEST_FACEIT_URL") {
      try {
        const res = await fetch(`${backendUrl}/api/ingest/faceit`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(msg.payload),
        });
        const data = await res.json();
        if (!res.ok) {
          throw new Error(data.detail || `HTTP ${res.status}`);
        }
        armedCapture = null;
        sendResponse({ ok: true, backendUrl, job: data });
      } catch (err) {
        sendResponse({ ok: false, backendUrl, error: err.message });
      }
      return;
    }

    if (msg.type === "CS2_ARM_WATCH_DEMO_CAPTURE") {
      const tabId = msg.tabId || (sender.tab ? sender.tab.id : null);
      armedCapture = {
        faceitMatchId: msg.faceitMatchId || "faceit_match",
        faceitMatchUrl: msg.faceitMatchUrl || null,
        mapName: msg.mapName || null,
        teamA: msg.teamA || null,
        teamB: msg.teamB || null,
        tabId,
        expiresAt: Date.now() + 3 * 60 * 1000,
      };
      sendResponse({ ok: true, armed: true, expiresInSec: 180 });
      return;
    }

    if (msg.type === "CS2_POLL_JOB") {
      try {
        const res = await fetch(`${backendUrl}/api/jobs/${encodeURIComponent(msg.jobId)}`);
        const job = await res.json();
        if (!res.ok) throw new Error(job.detail || `HTTP ${res.status}`);
        sendResponse({ ok: true, backendUrl, job });
      } catch (err) {
        sendResponse({ ok: false, error: err.message });
      }
      return;
    }
  })();

  return true; // keep async message channel open
});
