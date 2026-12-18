const FACEIT_ROOM_RE = /\/(?:cs2|csgo)\/room\/(1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i;

let activeBackendUrl = "http://127.0.0.1:8765";
let configuredBatchSize = 8;
let currentArmedBatch = null;
let currentActiveJob = null;
let activeFaceitTab = null;
let activeFaceitMatchId = null;

const serverPill = document.getElementById("server-pill");
const batchStatePill = document.getElementById("batch-state-pill");
const batchQueueCard = document.getElementById("batch-queue-card");
const batchIdleBody = document.getElementById("batch-idle-body");
const batchActiveBody = document.getElementById("batch-active-body");
const batchSizeLabel = document.getElementById("batch-size-label");
const batchIdleError = document.getElementById("batch-idle-error");
const btnStartBatch = document.getElementById("btn-start-batch");
const batchProgBar = document.getElementById("batch-prog-bar");
const batchStageText = document.getElementById("batch-stage-text");
const batchItemsList = document.getElementById("batch-items-list");
const btnEndBatch = document.getElementById("btn-end-batch");
const btnOpenBatch = document.getElementById("btn-open-batch");
const btnDismissBatch = document.getElementById("btn-dismiss-batch");

const faceitCard = document.getElementById("faceit-card");
const faceitMatchEl = document.getElementById("faceit-match-id");
const btnSendFaceit = document.getElementById("btn-send-faceit");
const btnArmWatch = document.getElementById("btn-arm-watch");
const fileInput = document.getElementById("popup-file-input");
const uploadStatus = document.getElementById("popup-upload-status");
const urlInput = document.getElementById("backend-url-input");
const btnSaveUrl = document.getElementById("btn-save-url");
const btnOpenDash = document.getElementById("btn-open-dashboard");
const activeJobCard = document.getElementById("active-job-card");
const popupJobTitle = document.getElementById("popup-job-title");
const popupJobBar = document.getElementById("popup-job-bar");
const popupJobStage = document.getElementById("popup-job-stage");

function esc(val) {
  return String(val ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function shortMap(mapName) {
  if (!mapName || String(mapName).toLowerCase() === "unknown") return null;
  return String(mapName)
    .replace(/^(de_|cs_)/i, "")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function shortItemLabel(item) {
  const m = shortMap(item.map_name);
  if (m && item.display_label && !item.display_label.toLowerCase().includes(m.toLowerCase())) {
    return `${m} · ${item.display_label}`;
  }
  return item.display_label || m || item.filename;
}

function renderBatchQueueCard() {
  batchSizeLabel.textContent = String(configuredBatchSize);
  btnStartBatch.textContent = `Arm Batch Download (${configuredBatchSize} Replays)`;

  const ab = currentArmedBatch;
  if (!ab) {
    batchQueueCard.classList.remove("card-working");
    batchIdleBody.classList.remove("hidden");
    batchActiveBody.classList.add("hidden");
    batchStatePill.textContent = `Size: ${configuredBatchSize}`;
    batchStatePill.className = "pill pill-muted";
    return;
  }

  batchIdleBody.classList.add("hidden");
  batchActiveBody.classList.remove("hidden");

  const job = ab.jobSnapshot || {};
  const tgt = Number(ab.targetSize || job.target_count || configuredBatchSize);
  const items = Array.isArray(job.items) ? job.items : [];
  const queued = items.length;
  const doneCount = items.filter((it) => it.status === "done").length;
  const pct = Math.max(queued > 0 ? 4 : 0, Number(job.progress_pct || 0));
  const isTerminal = ["completed", "partial_error", "failed"].includes(job.status);

  if (ab.isArmed) {
    batchQueueCard.classList.add("card-working");
    batchStatePill.textContent = `ARMED · ${queued}/${tgt}`;
    batchStatePill.className = "pill pill-armed";
    btnEndBatch.classList.remove("hidden");
    btnEndBatch.disabled = false;
    btnEndBatch.textContent =
      queued === 0 ? "Cancel Armed Batch" : `End Batch Early (${queued})`;
    btnDismissBatch.classList.add("hidden");
  } else if (!isTerminal) {
    batchQueueCard.classList.add("card-working");
    batchStatePill.textContent = `FINISHING · ${doneCount}/${queued}`;
    batchStatePill.className = "pill pill-armed";
    btnEndBatch.classList.add("hidden");
    btnDismissBatch.classList.add("hidden");
  } else {
    batchQueueCard.classList.remove("card-working");
    batchStatePill.textContent = `${job.status === "completed" ? "DONE" : "FINISHED"} · ${doneCount}/${queued}`;
    batchStatePill.className = `pill ${job.status === "completed" ? "pill-ok" : "pill-muted"}`;
    btnEndBatch.classList.add("hidden");
    btnDismissBatch.classList.remove("hidden");
  }

  batchProgBar.style.width = `${isTerminal ? 100 : pct}%`;
  batchStageText.textContent = String(
    job.current_stage ||
      (ab.isArmed ? `Waiting for download ${queued + 1}/${tgt}...` : "Processing queue...")
  );

  if (items.length === 0) {
    batchItemsList.innerHTML = `<div class="sub-hint">No downloads captured yet. Click FACEIT's <strong>Watch Demo</strong> button on any finished matchroom.</div>`;
  } else {
    batchItemsList.innerHTML = items
      .map((it, idx) => {
        const cls =
          it.status === "done"
            ? "done"
            : it.status === "error"
            ? "error"
            : it.status === "analyzing" || it.status === "downloading"
            ? "active"
            : "";
        const stLabel =
          it.status === "done"
            ? "✓ Done"
            : it.status === "error"
            ? "✕ Err"
            : it.status === "analyzing" || it.status === "downloading"
            ? `${it.progress_pct || 0}%`
            : "Queued";
        return `
          <div class="queue-row" title="${esc(it.filename)}">
            <span class="queue-row-label"><span class="queue-idx">#${idx + 1}</span>${esc(shortItemLabel(it))}</span>
            <span class="queue-status ${cls}">${esc(stLabel)}</span>
          </div>`;
      })
      .join("");
  }
}

function renderActiveSingleJobCard() {
  const job = currentActiveJob;
  if (
    !job ||
    (currentArmedBatch && currentArmedBatch.jobId === job.job_id) ||
    ["completed", "partial_error", "failed"].includes(job.status)
  ) {
    activeJobCard.classList.add("hidden");
    return;
  }
  const pct = Math.max(5, Number(job.progress_pct || 5));
  const elap = Number(job.elapsed_seconds || 0).toFixed(0);
  activeJobCard.classList.remove("hidden");
  popupJobTitle.textContent = `WORKING · ${pct}% (${elap}s)`;
  popupJobBar.style.width = `${pct}%`;
  popupJobStage.textContent = job.current_stage || job.batch_name;
}

async function checkStatus() {
  const stored = await chrome.storage.local.get(["backendUrl"]);
  if (stored.backendUrl) {
    activeBackendUrl = stored.backendUrl;
    urlInput.value = activeBackendUrl;
  }

  chrome.runtime.sendMessage({ type: "CS2_GET_STATUS" }, (resp) => {
    if (resp && resp.ok && resp.status) {
      configuredBatchSize = Number(resp.status.armed_batch_size || 8);
      currentArmedBatch = resp.armedBatch || null;
      currentActiveJob = resp.activeJob || null;

      const ver = resp.status.active_model_version || "ready";
      const busy = resp.status.active_jobs > 0 ? " · ACTIVE" : "";
      serverPill.textContent = `ONLINE · ${ver}${busy}`;
      serverPill.className = "pill pill-ok";
      btnStartBatch.disabled = false;
    } else {
      currentArmedBatch = resp?.armedBatch || null;
      serverPill.textContent = "OFFLINE";
      serverPill.className = "pill pill-muted";
      btnStartBatch.disabled = true;
    }
    renderBatchQueueCard();
    renderActiveSingleJobCard();
  });
}

async function detectActiveFaceitTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  const tab = tabs[0];
  if (!tab || !tab.url) return;
  const m = tab.url.match(FACEIT_ROOM_RE);
  if (m) {
    activeFaceitTab = tab;
    activeFaceitMatchId = m[1].toLowerCase();
    faceitMatchEl.textContent = activeFaceitMatchId;
    faceitCard.classList.remove("hidden");
  }
}

// Subscribe to push broadcasts from background async queue worker (zero polling!)
chrome.runtime.onMessage.addListener((msg) => {
  if (msg.type === "CS2_STATE_BROADCAST") {
    if (msg.backendUrl) activeBackendUrl = msg.backendUrl;
    if ("armedBatch" in msg) currentArmedBatch = msg.armedBatch;
    if ("activeJob" in msg) currentActiveJob = msg.activeJob;
    renderBatchQueueCard();
    renderActiveSingleJobCard();
  }
});

btnStartBatch.addEventListener("click", () => {
  batchIdleError.classList.add("hidden");
  btnStartBatch.disabled = true;
  btnStartBatch.textContent = "Arming...";
  chrome.runtime.sendMessage({ type: "CS2_START_ARMED_BATCH" }, (resp) => {
    btnStartBatch.disabled = false;
    if (resp && resp.ok) {
      currentArmedBatch = resp.armedBatch;
      renderBatchQueueCard();
    } else {
      renderBatchQueueCard();
      batchIdleError.textContent = resp?.error || "Failed to start armed batch.";
      batchIdleError.classList.remove("hidden");
      batchStatePill.textContent = "ERROR";
      batchStatePill.className = "pill pill-muted";
    }
  });
});

btnEndBatch.addEventListener("click", () => {
  btnEndBatch.disabled = true;
  btnEndBatch.textContent = "Closing...";
  chrome.runtime.sendMessage({ type: "CS2_END_ARMED_BATCH" }, (resp) => {
    if (resp && resp.ok) {
      currentArmedBatch = resp.armedBatch || null;
      renderBatchQueueCard();
    }
  });
});

btnOpenBatch.addEventListener("click", () => {
  if (currentArmedBatch && currentArmedBatch.batchId) {
    chrome.tabs.create({
      url: `${activeBackendUrl}/?batch=${encodeURIComponent(currentArmedBatch.batchId)}`,
    });
  }
});

btnDismissBatch.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "CS2_DISMISS_BATCH_CARD" }, () => {
    currentArmedBatch = null;
    renderBatchQueueCard();
  });
});

btnSendFaceit.addEventListener("click", () => {
  if (!activeFaceitTab) return;
  btnSendFaceit.textContent = "Triggered...";
  chrome.tabs.sendMessage(activeFaceitTab.id, { type: "CS2_TRIGGER_FROM_POPUP" });
});

btnArmWatch.addEventListener("click", () => {
  if (!activeFaceitTab || !activeFaceitMatchId) return;
  chrome.runtime.sendMessage(
    {
      type: "CS2_ARM_WATCH_DEMO_CAPTURE",
      tabId: activeFaceitTab.id,
      faceitMatchId: activeFaceitMatchId,
      faceitMatchUrl: activeFaceitTab.url,
    },
    () => {
      btnArmWatch.textContent = "Armed!";
    }
  );
});

fileInput.addEventListener("change", async () => {
  const file = fileInput.files && fileInput.files[0];
  if (!file) return;
  uploadStatus.textContent = `Uploading ${file.name}...`;
  const formData = new FormData();
  formData.append("files", file, file.name);
  formData.append("mode", "chrome_extension");

  try {
    const res = await fetch(`${activeBackendUrl}/api/ingest/upload`, {
      method: "POST",
      body: formData,
    });
    const job = await res.json();
    if (!res.ok) throw new Error(job.detail || `HTTP ${res.status}`);
    uploadStatus.textContent = `Uploaded! Analyzing on ${job.model_version || "latest"}...`;
    chrome.tabs.create({
      url: `${activeBackendUrl}/?batch=${encodeURIComponent(job.batch_id)}`,
    });
  } catch (err) {
    uploadStatus.textContent = `Upload failed: ${err.message}`;
  } finally {
    fileInput.value = "";
  }
});

btnSaveUrl.addEventListener("click", async () => {
  const val = urlInput.value.trim().replace(/\/+$/, "");
  if (!val) return;
  activeBackendUrl = val;
  await chrome.storage.local.set({ backendUrl: val });
  await checkStatus();
});

btnOpenDash.addEventListener("click", () => {
  chrome.tabs.create({ url: activeBackendUrl });
});

checkStatus();
detectActiveFaceitTab();
