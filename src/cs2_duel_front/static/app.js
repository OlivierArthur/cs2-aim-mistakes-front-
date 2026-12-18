/**
 * CS2 Duel Win Prob Estimate — Localhost Dashboard Client
 * Supports Single-Match & Batch Drag-and-Drop, Live Job Polling,
 * Batch Player Average Statistics, and Per-Match / Per-Duel Drilldowns.
 */

const BASE_DOC_TITLE = "CS2 Duel Win Prob Estimate — Dashboard";

const state = {
  uploadMode: "single", // "single" | "batch"
  batches: [],
  activeBatchId: null,
  activeBatch: null,
  activeView: "averages", // "averages" | match record_id
  selectedBatchPlayerId: null,
  selectedMatchPlayerId: null,
  playerSearch: "",
  batchSort: { key: "duel_weighted_aim_rating_100", dir: "desc" },
  matchSort: { key: "aim_rating_100", dir: "desc" },
  trackedJobIds: new Set(),
  watchingJobIds: new Set(),
  dismissedBannerJobIds: new Set(),
  latestJobs: [],
  uploadingState: null, // { count, pct }
  activeJobAnchor: null, // { jobId, baseElapsed, syncedAtMs }
  lastFocusCheckMs: 0,
  tickTimer: null,
};

const el = {
  globalOverlay: document.getElementById("global-drop-overlay"),
  modelBadge: document.getElementById("model-badge"),
  engineActivityBadge: document.getElementById("engine-activity-badge"),
  engineActivityText: document.getElementById("engine-activity-text"),
  liveActivityBanner: document.getElementById("live-activity-banner"),
  btnRefreshModel: document.getElementById("btn-refresh-model"),
  btnExtHelp: document.getElementById("btn-ext-help"),
  extModal: document.getElementById("ext-modal"),
  btnCloseModal: document.getElementById("btn-close-modal"),
  modeSingle: document.getElementById("mode-single"),
  modeBatch: document.getElementById("mode-batch"),
  batchOptions: document.getElementById("batch-options"),
  batchNameInput: document.getElementById("batch-name-input"),
  appendBatchWrap: document.getElementById("append-batch-wrap"),
  appendBatchCheckbox: document.getElementById("append-batch-checkbox"),
  dropzone: document.getElementById("dropzone"),
  dropzoneTitle: document.getElementById("dropzone-title"),
  fileInput: document.getElementById("file-input"),
  uploadProgressWrap: document.getElementById("upload-progress-wrap"),
  uploadProgressText: document.getElementById("upload-progress-text"),
  uploadProgressPct: document.getElementById("upload-progress-pct"),
  uploadProgressBar: document.getElementById("upload-progress-bar"),
  jobsContainer: document.getElementById("jobs-container"),
  batchesCount: document.getElementById("batches-count"),
  batchesList: document.getElementById("batches-list"),
  emptyDashboard: document.getElementById("empty-dashboard"),
  batchDashboard: document.getElementById("batch-dashboard"),
  activeBatchModeBadge: document.getElementById("active-batch-mode-badge"),
  activeBatchModelBadge: document.getElementById("active-batch-model-badge"),
  activeBatchDate: document.getElementById("active-batch-date"),
  activeBatchTitle: document.getElementById("active-batch-title"),
  batchKpiStrip: document.getElementById("batch-kpi-strip"),
  viewTabs: document.getElementById("view-tabs"),
  playerSearchInput: document.getElementById("player-search-input"),
  batchAveragesSection: document.getElementById("batch-averages-section"),
  batchPlayersTbody: document.getElementById("batch-players-tbody"),
  batchPlayerDrawer: document.getElementById("batch-player-drawer"),
  singleMatchSection: document.getElementById("single-match-section"),
  matchMetaBanner: document.getElementById("match-meta-banner"),
  matchPlayersTbody: document.getElementById("match-players-tbody"),
  matchPlayerDrawer: document.getElementById("match-player-drawer"),
};

function esc(val) {
  const s = String(val ?? "");
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtNum(val, digits = 1, suffix = "") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  return `${Number(val).toFixed(digits)}${suffix}`;
}

function fmtPct(rate0to1, digits = 1) {
  if (rate0to1 === null || rate0to1 === undefined || Number.isNaN(Number(rate0to1))) return "—";
  return `${(Number(rate0to1) * 100).toFixed(digits)}%`;
}

function fmtSigned(val, digits = 2, suffix = "") {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return "—";
  const n = Number(val);
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}${suffix}`;
}

function signedClass(val) {
  if (val === null || val === undefined) return "";
  const n = Number(val);
  if (n > 0.0001) return "val-pos";
  if (n < -0.0001) return "val-neg";
  return "";
}

function ratingPillHtml(score) {
  if (score === null || score === undefined || Number.isNaN(Number(score))) {
    return `<span class="rating-pill rating-low">—</span>`;
  }
  const n = Number(score);
  let cls = "rating-low";
  if (n >= 75) cls = "rating-elite";
  else if (n >= 62) cls = "rating-strong";
  else if (n >= 48) cls = "rating-mid";
  return `<span class="rating-pill ${cls}">${n.toFixed(1)}</span>`;
}

function humanIssueName(issueType) {
  return String(issueType || "")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function formatLocalTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString([], {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function shortMapName(mapName) {
  if (!mapName || String(mapName).toLowerCase() === "unknown") return null;
  return String(mapName)
    .replace(/^(de_|cs_)/i, "")
    .replace(/_/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function formatQueueItemLabel(item) {
  const m = shortMapName(item.map_name);
  if (m && item.display_label && !item.display_label.toLowerCase().includes(m.toLowerCase())) {
    return `${m} · ${item.display_label}`;
  }
  if (item.display_label) return item.display_label;
  if (m) return m;
  const fname = String(item.filename || "");
  if (fname.length > 22) return `${fname.slice(0, 12)}…`;
  return fname || "Match";
}

function isJobActive(job) {
  return Boolean(job && (job.awaiting_more || job.status === "queued" || job.status === "running"));
}

/* API Helpers */
async function apiJson(url, opts = {}) {
  const res = await fetch(url, opts);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      if (err && err.detail) detail = err.detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail);
  }
  return res.json();
}

async function refreshServerStatus() {
  try {
    const st = await apiJson("/api/status");
    if (st.model_loaded && st.active_model_version) {
      el.modelBadge.textContent = `MODEL ${st.active_model_version} · READY`;
      el.modelBadge.className = "badge badge-ok";
    } else {
      el.modelBadge.textContent = st.active_model_version
        ? `MODEL ${st.active_model_version}`
        : "MODEL OFFLINE";
      el.modelBadge.className = "badge badge-neutral";
    }
  } catch {
    el.modelBadge.textContent = "SERVER DISCONNECTED";
    el.modelBadge.className = "badge badge-neutral";
  }
}

/* Upload Mode & Drag-and-Drop */
function setUploadMode(mode) {
  state.uploadMode = mode;
  const isBatch = mode === "batch";
  el.modeSingle.classList.toggle("active", !isBatch);
  el.modeBatch.classList.toggle("active", isBatch);
  el.fileInput.multiple = isBatch;
  el.batchOptions.classList.toggle("hidden", !isBatch);
  el.dropzoneTitle.textContent = isBatch
    ? "Drag & drop multiple match demos"
    : "Drag & drop a match demo";
  updateAppendCheckboxVisibility();
}

function updateAppendCheckboxVisibility() {
  const canAppend = state.uploadMode === "batch" && Boolean(state.activeBatchId);
  el.appendBatchWrap.classList.toggle("hidden", !canAppend);
  if (!canAppend) el.appendBatchCheckbox.checked = false;
}

function uploadFiles(fileList) {
  const files = Array.from(fileList || []);
  if (files.length === 0) return;

  if (files.length > 1 && state.uploadMode !== "batch") {
    setUploadMode("batch");
  }

  const effectiveMode = files.length > 1 ? "batch" : state.uploadMode;
  const formData = new FormData();
  for (const f of files) {
    formData.append("files", f, f.name);
  }
  formData.append("mode", effectiveMode);

  const customName = el.batchNameInput.value.trim();
  if (customName) {
    formData.append("batch_name", customName);
  }
  if (effectiveMode === "batch" && el.appendBatchCheckbox.checked && state.activeBatchId) {
    formData.append("existing_batch_id", state.activeBatchId);
  }

  el.uploadProgressWrap.classList.remove("hidden");
  el.uploadProgressText.textContent = `Uploading ${files.length} file${files.length > 1 ? "s" : ""}...`;
  el.uploadProgressPct.textContent = "0%";
  el.uploadProgressBar.style.width = "0%";
  state.uploadingState = { count: files.length, pct: 0 };
  renderLiveActivityUI();

  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/ingest/upload");

  xhr.upload.addEventListener("progress", (ev) => {
    if (ev.lengthComputable) {
      const pct = Math.round((ev.loaded / ev.total) * 100);
      el.uploadProgressPct.textContent = `${pct}%`;
      el.uploadProgressBar.style.width = `${pct}%`;
      state.uploadingState = { count: files.length, pct };
      renderLiveActivityUI();
    }
  });

  xhr.addEventListener("load", async () => {
    state.uploadingState = null;
    el.uploadProgressWrap.classList.add("hidden");
    el.fileInput.value = "";
    if (xhr.status >= 200 && xhr.status < 300) {
      const job = JSON.parse(xhr.responseText);
      el.batchNameInput.value = "";
      state.trackedJobIds.add(job.job_id);
      state.dismissedBannerJobIds.delete(job.job_id);
      state.latestJobs = [job, ...state.latestJobs.filter((j) => j.job_id !== job.job_id)];
      syncJobElapsedAnchor(job);
      ensureElapsedTicker();
      renderLiveActivityUI();
      await loadBatchesList();
      await selectBatch(job.batch_id);
      watchJobFilesChronologically(job.job_id);
    } else {
      renderLiveActivityUI();
      let msg = `Upload failed (HTTP ${xhr.status})`;
      try {
        const err = JSON.parse(xhr.responseText);
        if (err.detail) msg = err.detail;
      } catch {
        /* ignore */
      }
      alert(msg);
    }
  });

  xhr.addEventListener("error", () => {
    state.uploadingState = null;
    el.uploadProgressWrap.classList.add("hidden");
    renderLiveActivityUI();
    alert("Network error while uploading demo files to localhost.");
  });

  xhr.send(formData);
}

/* Event-Driven Chronological Async Queue Watcher (zero setInterval status polling) */
function syncJobElapsedAnchor(job) {
  if (!job) {
    state.activeJobAnchor = null;
    return;
  }
  state.activeJobAnchor = {
    jobId: job.job_id,
    baseElapsed: Number(job.elapsed_seconds || 0),
    syncedAtMs: Date.now(),
    running: job.status === "running",
  };
}

function getLiveElapsedSeconds(job) {
  if (!job) return 0;
  if (
    state.activeJobAnchor &&
    state.activeJobAnchor.jobId === job.job_id &&
    state.activeJobAnchor.running
  ) {
    const delta = Math.max(0, (Date.now() - state.activeJobAnchor.syncedAtMs) / 1000);
    return state.activeJobAnchor.baseElapsed + delta;
  }
  return Number(job.elapsed_seconds || 0);
}

function stopElapsedTicker() {
  if (state.tickTimer) {
    clearInterval(state.tickTimer);
    state.tickTimer = null;
  }
}

function ensureElapsedTicker() {
  const hasRunning =
    Boolean(state.uploadingState) || state.latestJobs.some((j) => j.status === "running");
  if (!hasRunning) {
    stopElapsedTicker();
    return;
  }
  if (!state.tickTimer) {
    state.tickTimer = setInterval(() => {
      if (
        !state.uploadingState &&
        !state.latestJobs.some((j) => j.status === "running")
      ) {
        stopElapsedTicker();
        return;
      }
      renderLiveActivityUI();
    }, 500);
  }
}

function upsertJobLocal(job) {
  const idx = state.latestJobs.findIndex((j) => j.job_id === job.job_id);
  if (idx >= 0) {
    state.latestJobs[idx] = job;
  } else {
    state.latestJobs.unshift(job);
  }
}

async function checkActiveJobsOnce() {
  try {
    const jobs = await apiJson("/api/jobs");
    state.latestJobs = jobs;
    const activeJobs = jobs.filter(isJobActive);
    for (const aj of activeJobs) {
      state.trackedJobIds.add(aj.job_id);
      syncJobElapsedAnchor(aj);
    }

    const visibleJobs = jobs.filter(
      (j) => isJobActive(j) || state.trackedJobIds.has(j.job_id)
    );
    renderJobs(visibleJobs.slice(0, 4));
    renderLiveActivityUI();
    ensureElapsedTicker();

    if (activeJobs.length > 0 && !state.activeBatchId && activeJobs[0].total_count > 0) {
      await selectBatch(activeJobs[0].batch_id);
    } else if (activeJobs.length > 0) {
      await loadBatchesList();
    }

    for (const aj of activeJobs) {
      watchJobFilesChronologically(aj.job_id);
    }
  } catch {
    /* ignore transient connection errors */
  }
}

async function watchJobFilesChronologically(jobId) {
  if (!jobId || state.watchingJobIds.has(jobId)) return;
  state.watchingJobIds.add(jobId);

  try {
    const existing = state.latestJobs.find((j) => j.job_id === jobId);
    let sinceVersion = existing ? Number(existing.state_version || 0) : 0;
    let prevCompleted = existing ? Number(existing.completed_count || 0) : -1;
    let prevTotal = existing ? Number(existing.total_count || 0) : -1;
    let prevStatus = existing ? existing.status : "";
    let fileIdx = 0;

    while (true) {
      let job;
      try {
        job = await apiJson(
          `/api/jobs/${encodeURIComponent(jobId)}/wait?since_version=${encodeURIComponent(sinceVersion)}&timeout=15`
        );
      } catch {
        return;
      }

      sinceVersion = Number(job.state_version || sinceVersion);
      upsertJobLocal(job);
      if (isJobActive(job)) {
        state.trackedJobIds.add(job.job_id);
        syncJobElapsedAnchor(job);
      }

      const visibleJobs = state.latestJobs.filter(
        (j) => isJobActive(j) || state.trackedJobIds.has(j.job_id)
      );
      renderJobs(visibleJobs.slice(0, 4));
      renderLiveActivityUI();
      ensureElapsedTicker();

      const countsChanged =
        job.completed_count !== prevCompleted ||
        job.total_count !== prevTotal ||
        job.status !== prevStatus;
      prevCompleted = job.completed_count;
      prevTotal = job.total_count;
      prevStatus = job.status;

      if (countsChanged) {
        const deletedEmpty = !job.awaiting_more && job.total_count === 0 && job.status === "completed";
        if (deletedEmpty && state.activeBatchId === job.batch_id) {
          state.activeBatchId = null;
          state.activeBatch = null;
        }
        await loadBatchesList();
        if (deletedEmpty) {
          if (state.batches.length > 0) {
            await selectBatch(state.batches[0].batch_id);
          } else {
            renderDashboard();
          }
        } else if (state.activeBatchId === job.batch_id) {
          await reloadActiveBatchSilent();
        } else if (!state.activeBatchId && job.total_count > 0) {
          await selectBatch(job.batch_id);
        }
      }

      const items = Array.isArray(job.items) ? job.items : [];
      while (
        fileIdx < items.length &&
        (items[fileIdx].status === "done" || items[fileIdx].status === "error")
      ) {
        fileIdx += 1;
      }

      const isTerminal = ["completed", "partial_error", "failed"].includes(job.status);
      if (!job.awaiting_more && isTerminal) {
        await refreshServerStatus();
        ensureElapsedTicker();
        return;
      }
    }
  } finally {
    state.watchingJobIds.delete(jobId);
  }
}

async function endArmedBatchEarly(jobId) {
  try {
    const job = await apiJson(
      `/api/ingest/armed-batch/${encodeURIComponent(jobId)}/end`,
      { method: "POST" }
    );
    upsertJobLocal(job);
    if (job.total_count === 0) {
      state.dismissedBannerJobIds.add(jobId);
      if (state.activeBatchId === job.batch_id) {
        state.activeBatchId = null;
        state.activeBatch = null;
      }
      await loadBatchesList();
      if (state.batches.length > 0) {
        await selectBatch(state.batches[0].batch_id);
      } else {
        renderDashboard();
      }
    }
    renderLiveActivityUI();
    renderJobs(
      state.latestJobs
        .filter((j) => isJobActive(j) || state.trackedJobIds.has(j.job_id))
        .slice(0, 4)
    );
  } catch (err) {
    alert(`Could not end armed batch: ${err.message}`);
  }
}

function renderLiveActivityUI() {
  if (state.uploadingState) {
    const { count, pct } = state.uploadingState;
    el.engineActivityBadge.className = "badge badge-working";
    el.engineActivityText.textContent = `UPLOADING · ${pct}%`;
    document.title = `⬆ Uploading ${pct}% — CS2 Duel Win Prob`;
    el.liveActivityBanner.className = "activity-banner";
    el.liveActivityBanner.innerHTML = `
      <div class="activity-top">
        <div class="activity-title-wrap">
          <div class="spinner"></div>
          <div>
            <div class="activity-headline">Uploading ${count} Demo File${count > 1 ? "s" : ""} to Localhost...</div>
            <div class="activity-stage">Streaming demo archive bytes (${pct}%)</div>
          </div>
        </div>
        <div class="activity-meta-right">
          <span class="badge badge-working">${pct}%</span>
        </div>
      </div>
      <div class="activity-bar-track">
        <div class="activity-bar-fill" style="width: ${Math.max(4, pct)}%"></div>
      </div>
    `;
    return;
  }

  const activeJob = state.latestJobs.find(isJobActive);
  if (activeJob) {
    const isArmed = Boolean(activeJob.awaiting_more);
    const items = Array.isArray(activeJob.items) ? activeJob.items : [];
    const targetCount = Number(activeJob.target_count || items.length || 1);
    const pct = Math.max(items.length > 0 ? 4 : 0, Math.min(99, Number(activeJob.progress_pct || 0)));
    const elapsed = getLiveElapsedSeconds(activeJob).toFixed(0);

    el.engineActivityBadge.className = "badge badge-working";
    el.engineActivityText.textContent = isArmed
      ? `ARMED · ${items.length}/${targetCount}`
      : `WORKING · ${pct}% (${elapsed}s)`;
    document.title = isArmed
      ? `⏳ Armed ${items.length}/${targetCount} — CS2 Duel Win Prob`
      : `⏳ ${pct}% (${elapsed}s) — CS2 Duel Win Prob`;

    const slotCards = [];
    for (let idx = 0; idx < items.length; idx++) {
      const it = items[idx];
      const cls =
        it.status === "done"
          ? "slot-done"
          : it.status === "error"
          ? "slot-error"
          : it.status === "analyzing" || it.status === "downloading"
          ? "slot-active"
          : "";
      const statusText =
        it.status === "done"
          ? `✓ ${it.valid_duels ?? ""}d`.trim()
          : it.status === "error"
          ? "✕ Failed"
          : it.status === "analyzing" || it.status === "downloading"
          ? `⟳ ${it.progress_pct || 0}%`
          : "Queued";
      slotCards.push(`
        <div class="queue-slot ${cls}" title="${esc(it.filename)} — ${esc(it.stage_label || "")}">
          <div class="queue-slot-top">
            <span class="queue-slot-num">#${idx + 1}</span>
            <span class="queue-slot-badge">${esc(statusText)}</span>
          </div>
          <div class="queue-slot-name">${esc(formatQueueItemLabel(it))}</div>
        </div>
      `);
    }

    if (isArmed && targetCount > items.length) {
      const visibleEmptyCap = Math.min(targetCount, 12);
      for (let slotIdx = items.length; slotIdx < visibleEmptyCap; slotIdx++) {
        slotCards.push(`
          <div class="queue-slot slot-empty">
            <div class="queue-slot-top">
              <span class="queue-slot-num">#${slotIdx + 1}</span>
              <span class="queue-slot-badge">Awaiting…</span>
            </div>
          </div>
        `);
      }
      if (targetCount > visibleEmptyCap) {
        slotCards.push(`
          <div class="queue-slot slot-empty">
            <div class="queue-slot-name">+${targetCount - visibleEmptyCap} more slots</div>
          </div>
        `);
      }
    }

    const headline = isArmed
      ? `Armed Batch Capture (${items.length} / ${targetCount} Replays Queued · ${activeJob.completed_count} Scored)`
      : `Analyzing ${activeJob.batch_name} (${activeJob.completed_count}/${activeJob.total_count} finished)`;
    const endBtnHtml = isArmed
      ? `<button class="btn btn-danger btn-sm" data-end-armed-job="${esc(activeJob.job_id)}" type="button">${items.length === 0 ? "Cancel Armed Batch" : "End Batch Early"}</button>`
      : "";

    el.liveActivityBanner.className = "activity-banner";
    el.liveActivityBanner.innerHTML = `
      <div class="activity-top">
        <div class="activity-title-wrap">
          <div class="spinner"></div>
          <div>
            <div class="activity-headline">${esc(headline)}</div>
            <div class="activity-stage">${esc(activeJob.current_stage || "Working...")}</div>
          </div>
        </div>
        <div class="activity-meta-right">
          ${activeJob.status === "running" ? `<span>Elapsed: <strong>${elapsed}s</strong></span>` : ""}
          <span class="badge badge-working">${isArmed ? `ARMED &middot; ${items.length}/${targetCount}` : `WORKING &middot; ${pct}%`}</span>
          ${endBtnHtml}
        </div>
      </div>
      <div class="activity-bar-track">
        <div class="activity-bar-fill" style="width: ${Math.max(isArmed && items.length === 0 ? 4 : pct, 4)}%"></div>
      </div>
      <div class="activity-queue-grid">${slotCards.join("")}</div>
    `;
    return;
  }

  // Idle state — reset topbar pill and tab title
  el.engineActivityBadge.className = "badge badge-idle";
  el.engineActivityText.textContent = "IDLE";
  document.title = BASE_DOC_TITLE;

  const recentFinished = state.latestJobs.find(
    (j) => state.trackedJobIds.has(j.job_id) && !state.dismissedBannerJobIds.has(j.job_id)
  );
  if (!recentFinished) {
    el.liveActivityBanner.classList.add("hidden");
    return;
  }

  const isErr = recentFinished.status === "failed" || recentFinished.status === "partial_error";
  el.liveActivityBanner.className = `activity-banner ${isErr ? "banner-error" : "banner-done"}`;
  el.liveActivityBanner.innerHTML = `
    <div class="activity-top">
      <div class="activity-title-wrap">
        <div>
          <div class="activity-headline">${isErr ? "Analysis Finished with Errors" : "✓ Analysis Complete"} &mdash; ${esc(recentFinished.batch_name)}</div>
          <div class="activity-stage">${esc(recentFinished.current_stage || "")}</div>
        </div>
      </div>
      <div class="activity-meta-right">
        <button class="btn btn-ghost btn-sm" data-dismiss-job="${esc(recentFinished.job_id)}" type="button">Dismiss &times;</button>
      </div>
    </div>
  `;
}

function renderJobs(jobs) {
  if (!jobs.length) {
    el.jobsContainer.innerHTML = "";
    return;
  }
  el.jobsContainer.innerHTML = jobs
    .map((j) => {
      const isArmed = Boolean(j.awaiting_more);
      const isRun = isJobActive(j);
      const badgeCls =
        j.status === "completed"
          ? "badge-ok"
          : j.status === "failed"
          ? "badge-neutral"
          : "badge-working";
      const countText = isArmed
        ? `${j.total_count}/${j.target_count || j.total_count} queued`
        : `${j.completed_count}/${j.total_count} · ${isRun ? `${j.progress_pct || 0}%` : j.status}`;
      const actionHtml = isArmed
        ? `<div class="job-card-actions"><button class="btn btn-danger btn-sm" style="width:100%" data-end-armed-job="${esc(j.job_id)}" type="button">${j.total_count === 0 ? "Cancel Batch" : "End Batch Early"}</button></div>`
        : "";
      return `
        <div class="job-card" data-open-batch="${esc(j.batch_id)}" style="cursor:pointer">
          <div class="job-card-top">
            <span class="job-card-title" title="${esc(j.batch_name)}">${esc(j.batch_name)}</span>
            <span class="badge ${badgeCls}">${esc(countText)}</span>
          </div>
          <div class="job-card-stage" title="${esc(j.current_stage || "")}">${esc(j.error || j.current_stage || j.status)}</div>
          ${actionHtml}
        </div>
      `;
    })
    .join("");
}

/* Batches Sidebar */
async function loadBatchesList() {
  const list = await apiJson("/api/batches");
  state.batches = list;
  el.batchesCount.textContent = String(list.length);

  if (list.length === 0) {
    el.batchesList.innerHTML = `<div class="empty-hint">No matches analyzed yet.</div>`;
    return;
  }

  el.batchesList.innerHTML = list
    .map((b) => {
      const isAct = b.batch_id === state.activeBatchId;
      const modeLabel =
        b.mode === "chrome_extension"
          ? "CHROME EXT"
          : b.match_count > 1 || b.mode === "batch"
          ? `BATCH · ${b.match_count}`
          : "SINGLE";
      const modeBadge =
        b.mode === "chrome_extension"
          ? "badge-blue"
          : b.match_count > 1 || b.mode === "batch"
          ? "badge-accent"
          : "badge-neutral";
      const mapsStr = b.maps && b.maps.length ? b.maps.join(", ") : "processing...";
      return `
        <div class="batch-item ${isAct ? "active" : ""}" data-batch-id="${esc(b.batch_id)}">
          <div class="batch-item-top">
            <div class="batch-item-name">${esc(b.name)}</div>
            <button class="batch-delete-btn" data-del-batch="${esc(b.batch_id)}" title="Delete">&times;</button>
          </div>
          <div class="batch-item-meta">
            <span class="badge ${modeBadge}">${esc(modeLabel)}</span>
            <span class="badge badge-neutral">${esc(b.model_version)}</span>
            <span>${esc(mapsStr)}</span>
            <span>&middot; ${b.total_valid_duels} duels</span>
          </div>
        </div>
      `;
    })
    .join("");
}

async function selectBatch(batchId, preferredView = null) {
  state.activeBatchId = batchId;
  state.selectedBatchPlayerId = null;
  state.selectedMatchPlayerId = null;
  updateAppendCheckboxVisibility();

  const detail = await apiJson(`/api/batches/${encodeURIComponent(batchId)}`);
  state.activeBatch = detail;

  const url = new URL(window.location.href);
  url.searchParams.set("batch", batchId);
  window.history.replaceState({}, "", url);

  if (preferredView) {
    state.activeView = preferredView;
  } else if (detail.matches.length === 1 && detail.mode !== "batch") {
    state.activeView = detail.matches[0].record_id;
  } else {
    state.activeView = "averages";
  }

  await loadBatchesList();
  renderDashboard();
}

async function reloadActiveBatchSilent() {
  if (!state.activeBatchId) return;
  const prevCount = state.activeBatch ? state.activeBatch.matches.length : 0;
  const detail = await apiJson(`/api/batches/${encodeURIComponent(state.activeBatchId)}`);
  state.activeBatch = detail;
  if (
    prevCount === 0 &&
    detail.matches.length === 1 &&
    detail.mode !== "batch" &&
    state.activeView === "averages"
  ) {
    state.activeView = detail.matches[0].record_id;
  }
  renderDashboard();
}

/* Main Dashboard Rendering */
function renderDashboard() {
  const b = state.activeBatch;
  if (!b) {
    el.emptyDashboard.classList.remove("hidden");
    el.batchDashboard.classList.add("hidden");
    return;
  }

  el.emptyDashboard.classList.add("hidden");
  el.batchDashboard.classList.remove("hidden");

  const isMulti = b.matches.length > 1 || b.mode === "batch";
  el.activeBatchModeBadge.textContent =
    b.mode === "chrome_extension"
      ? "CHROME ADD-ON MATCH"
      : isMulti
      ? `BATCH (${b.match_count} MATCHES)`
      : "SINGLE MATCH";
  el.activeBatchModeBadge.className =
    b.mode === "chrome_extension" ? "badge badge-blue" : "badge badge-accent";
  el.activeBatchModelBadge.textContent = `Model ${b.model_version}`;
  el.activeBatchDate.textContent = formatLocalTime(b.created_at_utc);
  el.activeBatchTitle.textContent = b.name;

  const shortMaps = (b.maps || []).map((m) => shortMapName(m) || m);
  const mapsDisplay =
    shortMaps.length === 0
      ? "—"
      : shortMaps.length <= 3
      ? shortMaps.join(", ")
      : `${shortMaps.length} maps`;
  const mapsTooltip = shortMaps.join(", ");

  el.batchKpiStrip.innerHTML = `
    <div class="kpi-box">
      <div class="kpi-label">Matches</div>
      <div class="kpi-val">${b.match_count}</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-label">Players</div>
      <div class="kpi-val">${b.batch_player_averages.length}</div>
    </div>
    <div class="kpi-box">
      <div class="kpi-label">Valid Aim Duels</div>
      <div class="kpi-val">${b.total_valid_duels}</div>
    </div>
    <div class="kpi-box" title="${esc(mapsTooltip)}">
      <div class="kpi-label">Maps</div>
      <div class="kpi-val" style="font-size:13px">${esc(mapsDisplay)}</div>
    </div>
  `;

  renderViewTabs(b);

  if (b.matches.length === 0) {
    el.batchAveragesSection.classList.remove("hidden");
    el.singleMatchSection.classList.add("hidden");
    el.batchPlayersTbody.innerHTML = `<tr><td colspan="14" class="empty-hint">Analyzing demo telemetry... results will appear automatically.</td></tr>`;
    el.batchPlayerDrawer.classList.add("hidden");
    return;
  }

  if (state.activeView === "averages") {
    el.batchAveragesSection.classList.remove("hidden");
    el.singleMatchSection.classList.add("hidden");
    renderBatchAveragesTable(b);
  } else {
    const match = b.matches.find((m) => m.record_id === state.activeView) || b.matches[0];
    state.activeView = match.record_id;
    el.batchAveragesSection.classList.add("hidden");
    el.singleMatchSection.classList.remove("hidden");
    renderSingleMatchView(match);
  }
}

function renderViewTabs(batch) {
  const avgBtn = `
    <button class="tab-btn ${state.activeView === "averages" ? "active" : ""}" data-view="averages" type="button">
      Batch Averages (${batch.batch_player_averages.length})
    </button>
  `;

  const matchBtns = batch.matches
    .map((m, idx) => {
      const mShort = shortMapName(m.match_meta.map_name) || m.match_meta.map_name;
      const label = `#${idx + 1} ${mShort} · ${m.valid_aim_duels}`;
      const isAct = state.activeView === m.record_id;
      return `
        <button class="tab-btn ${isAct ? "active" : ""}" data-view="${esc(m.record_id)}" title="${esc(m.match_meta.demo_filename || m.match_meta.match_id)} (${m.valid_aim_duels} duels)" type="button">
          ${esc(label)}
        </button>
      `;
    })
    .join("");

  let quickSelectHtml = "";
  if (batch.matches.length >= 5) {
    const opts = [
      `<option value="averages" ${state.activeView === "averages" ? "selected" : ""}>Jump: Batch Averages</option>`,
      ...batch.matches.map((m, idx) => {
        const mShort = shortMapName(m.match_meta.map_name) || m.match_meta.map_name;
        const sel = state.activeView === m.record_id ? "selected" : "";
        return `<option value="${esc(m.record_id)}" ${sel}>#${idx + 1} ${esc(mShort)} (${m.valid_aim_duels} duels)</option>`;
      }),
    ].join("");
    quickSelectHtml = `<select id="match-quick-select" class="match-quick-select" aria-label="Jump to match">${opts}</select>`;
  }

  el.viewTabs.innerHTML = `${avgBtn}<div class="match-tabs-strip">${matchBtns}</div>${quickSelectHtml}`;
}

function getSortValue(row, key) {
  if (key in row) return row[key];
  if (row.mechanical_stats && key in row.mechanical_stats) return row.mechanical_stats[key];
  return null;
}

function sortRows(rows, sortSpec) {
  const { key, dir } = sortSpec;
  const mult = dir === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    const va = getSortValue(a, key);
    const vb = getSortValue(b, key);
    if (va === null || va === undefined) return 1;
    if (vb === null || vb === undefined) return -1;
    if (typeof va === "string" || typeof vb === "string") {
      return String(va).localeCompare(String(vb)) * mult;
    }
    return (Number(va) - Number(vb)) * mult;
  });
}

function filterPlayers(rows) {
  const q = state.playerSearch.trim().toLowerCase();
  if (!q) return rows;
  return rows.filter(
    (r) =>
      String(r.player_name || "").toLowerCase().includes(q) ||
      String(r.player_steamid || "").toLowerCase().includes(q)
  );
}

/* VIEW A: Batch Player Averages */
function renderBatchAveragesTable(batch) {
  const filtered = sortRows(filterPlayers(batch.batch_player_averages), state.batchSort);
  if (!filtered.length) {
    el.batchPlayersTbody.innerHTML = `<tr><td colspan="14" class="empty-hint">No players match the current filter.</td></tr>`;
    el.batchPlayerDrawer.classList.add("hidden");
    return;
  }

  el.batchPlayersTbody.innerHTML = filtered
    .map((p) => {
      const ms = p.mechanical_stats || {};
      const selected = p.player_steamid === state.selectedBatchPlayerId;
      return `
        <tr class="${selected ? "selected-row" : ""}" data-bplayer="${esc(p.player_steamid)}">
          <td>
            <div class="player-cell-name">${esc(p.player_name)}</div>
            <div class="player-cell-sub">${esc(p.player_steamid)}</div>
          </td>
          <td class="num">${p.matches_played}</td>
          <td class="num">${p.total_duels} <span class="muted-text">(${p.duels_won}-${p.duels_lost})</span></td>
          <td class="num">${ratingPillHtml(p.duel_weighted_aim_rating_100)}</td>
          <td class="num">${fmtPct(p.actual_duel_win_rate)}</td>
          <td class="num">${fmtPct(p.expected_duel_win_rate)}</td>
          <td class="num ${signedClass(p.overperformance)}">${fmtSigned(p.overperformance * 100, 1, " pp")}</td>
          <td class="num ${signedClass(p.avg_dwae_per_match)}">${fmtSigned(p.avg_dwae_per_match, 2)}</td>
          <td class="num ${signedClass(p.total_duel_wins_above_expected)}">${fmtSigned(p.total_duel_wins_above_expected, 2)}</td>
          <td class="num">${fmtNum(ms.pre_aim_error_deg, 2, "°")}</td>
          <td class="num">${fmtNum(ms.reaction_onset_ms, 0, " ms")}</td>
          <td class="num">${fmtNum(ms.counter_strafe_pct, 1, "%")}</td>
          <td class="num">${fmtNum(ms.headshot_of_hits_pct, 1, "%")}</td>
          <td class="num">${fmtNum(ms.recoil_error_deg, 2, "°")}</td>
        </tr>
      `;
    })
    .join("");

  if (state.selectedBatchPlayerId) {
    const p = batch.batch_player_averages.find(
      (x) => x.player_steamid === state.selectedBatchPlayerId
    );
    if (p) renderBatchPlayerDrawer(p);
    else el.batchPlayerDrawer.classList.add("hidden");
  } else {
    el.batchPlayerDrawer.classList.add("hidden");
  }
}

function renderMechanicalCardsHtml(ms, extraCards = []) {
  const cards = [
    ...extraCards,
    ["Pre-Aim Error", fmtNum(ms.pre_aim_error_deg, 2, "°")],
    ["Flick Lock Error", fmtNum(ms.flick_lock_error_deg, 2, "°")],
    ["Reaction Onset", fmtNum(ms.reaction_onset_ms, 1, " ms")],
    ["Flick Closing Speed", fmtNum(ms.flick_closing_speed_deg_s, 1, " °/s")],
    ["Flick Overshoot", fmtNum(ms.flick_overshoot_deg, 2, "°")],
    ["Corner Distance", fmtNum(ms.angle_distance_u, 1, " u")],
    ["Corner Advantage", fmtSigned(ms.angle_distance_advantage_u, 1, " u")],
    ["Counter-Strafe (<=34%)", fmtNum(ms.counter_strafe_pct, 1, "%")],
    ["Duel Shot Hit %", fmtNum(ms.shot_hit_pct, 1, "%")],
    ["Headshot of Hits %", fmtNum(ms.headshot_of_hits_pct, 1, "%")],
    ["Horizontal Aim Err", fmtNum(ms.horizontal_aim_error_deg, 2, "°")],
    ["Recoil Bullet Err", fmtNum(ms.recoil_error_deg, 2, "°")],
  ];
  return `
    <div class="mech-grid">
      ${cards
        .map(
          ([label, val]) => `
        <div class="mech-card">
          <div class="mech-label">${esc(label)}</div>
          <div class="mech-value">${esc(val)}</div>
        </div>`
        )
        .join("")}
    </div>
  `;
}

function renderIssuesGridHtml(issues) {
  if (!issues || !issues.length) {
    return `<div class="empty-hint">No statistically significant aiming mistakes flagged above threshold.</div>`;
  }
  return `
    <div class="issues-grid">
      ${issues
        .map(
          (iss) => `
        <div class="issue-card">
          <div class="issue-top">
            <span>${esc(humanIssueName(iss.issue_type))}</span>
            <span>${iss.duels_affected} duels &middot; -${fmtNum(iss.mean_prob_drop_pp, 1, " pp")}</span>
          </div>
          <div class="issue-comment">${esc(iss.example_comment || "")}</div>
        </div>`
        )
        .join("")}
    </div>
  `;
}

function renderBatchPlayerDrawer(player) {
  el.batchPlayerDrawer.classList.remove("hidden");
  const ms = player.mechanical_stats || {};
  const extra = [
    ["Pre-LoS Mean P(win)", fmtPct(player.mean_pre_los_p_win)],
    ["In-Duel Mean P(win)", fmtPct(player.mean_in_duel_p_win)],
    ["Neutral vs Benchmark", fmtPct(player.avg_p_win_vs_benchmark)],
    ["Avg Duels / Match", fmtNum(player.avg_duels_per_match, 1)],
  ];

  const histRows = (player.match_history || [])
    .map(
      (mh) => `
      <tr data-jump-match="${esc(mh.record_id)}" data-jump-player="${esc(player.player_steamid)}">
        <td><strong>${esc(mh.map_name)}</strong> <span class="muted-text">${esc(mh.demo_filename || mh.match_id)}</span></td>
        <td class="num">${mh.n_duels} (${mh.duels_won}-${mh.n_duels - mh.duels_won})</td>
        <td class="num">${ratingPillHtml(mh.aim_rating_100)}</td>
        <td class="num">${fmtPct(mh.actual_duel_win_rate)}</td>
        <td class="num">${fmtPct(mh.expected_duel_win_rate)}</td>
        <td class="num ${signedClass(mh.duel_wins_above_expected)}">${fmtSigned(mh.duel_wins_above_expected, 2)}</td>
      </tr>`
    )
    .join("");

  el.batchPlayerDrawer.innerHTML = `
    <div class="drawer-header">
      <h3>${esc(player.player_name)} &mdash; Batch Average Profile (${player.matches_played} match${player.matches_played > 1 ? "es" : ""}, ${player.total_duels} duels)</h3>
      <span class="badge badge-accent">Duel-Weighted Rating: ${fmtNum(player.duel_weighted_aim_rating_100, 1)} &middot; Match Avg: ${fmtNum(player.avg_aim_rating_100, 1)}</span>
    </div>
    ${renderMechanicalCardsHtml(ms, extra)}
    <div>
      <h4 style="margin:0 0 8px 0;font-size:13px;color:var(--text-secondary)">Top Recurring Coaching Issues Across Batch</h4>
      ${renderIssuesGridHtml(player.top_issues)}
    </div>
    <div>
      <h4 style="margin:0 0 8px 0;font-size:13px;color:var(--text-secondary)">Per-Match Breakdown in This Batch (click row to inspect match duels)</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>Match / Map</th>
              <th class="num">Duels</th>
              <th class="num">Aim Rating</th>
              <th class="num">Actual WR</th>
              <th class="num">Exp P(win)</th>
              <th class="num">DWAE</th>
            </tr>
          </thead>
          <tbody>${histRows}</tbody>
        </table>
      </div>
    </div>
  `;
}

/* VIEW B: Per-Match Stats & Per-Duel Breakdown */
function renderSingleMatchView(match) {
  const meta = match.match_meta;
  const faceitLink = match.faceit_match_url
    ? `<a href="${esc(match.faceit_match_url)}" target="_blank" rel="noopener noreferrer" class="badge badge-blue" style="text-decoration:none">FACEIT Matchroom &#8599;</a>`
    : "";

  el.matchMetaBanner.innerHTML = `
    <div class="match-meta-title">
      <h2>${esc(meta.map_name)}</h2>
      <span class="badge badge-neutral">${esc(meta.source.toUpperCase())}</span>
      <span class="badge badge-neutral">${meta.rounds_parsed} rounds</span>
      <span class="badge badge-ok">${match.valid_aim_duels} valid duels / ${match.total_engagements} engagements</span>
      ${faceitLink}
    </div>
    <div class="muted-text">${esc(meta.demo_filename || meta.match_id)}</div>
  `;

  const filtered = sortRows(filterPlayers(match.player_ratings), state.matchSort);
  if (!filtered.length) {
    el.matchPlayersTbody.innerHTML = `<tr><td colspan="14" class="empty-hint">No players match the current filter.</td></tr>`;
    el.matchPlayerDrawer.classList.add("hidden");
    return;
  }

  el.matchPlayersTbody.innerHTML = filtered
    .map((p) => {
      const ms = p.mechanical_stats || {};
      const selected = p.player_steamid === state.selectedMatchPlayerId;
      return `
        <tr class="${selected ? "selected-row" : ""}" data-mplayer="${esc(p.player_steamid)}">
          <td>
            <div class="player-cell-name">${esc(p.player_name)}</div>
            <div class="player-cell-sub">${esc(p.player_steamid)}</div>
          </td>
          <td class="num">${p.n_duels} <span class="muted-text">(${p.duels_won}-${p.duels_lost})</span></td>
          <td class="num">${ratingPillHtml(p.aim_rating_100)}</td>
          <td class="num">${fmtPct(p.actual_duel_win_rate)}</td>
          <td class="num">${fmtPct(p.expected_duel_win_rate)}</td>
          <td class="num ${signedClass(p.overperformance)}">${fmtSigned(p.overperformance * 100, 1, " pp")}</td>
          <td class="num ${signedClass(p.duel_wins_above_expected)}">${fmtSigned(p.duel_wins_above_expected, 2)}</td>
          <td class="num">${fmtNum(ms.pre_aim_error_deg, 2, "°")}</td>
          <td class="num">${fmtNum(ms.flick_lock_error_deg, 2, "°")}</td>
          <td class="num">${fmtNum(ms.reaction_onset_ms, 0, " ms")}</td>
          <td class="num">${fmtNum(ms.counter_strafe_pct, 1, "%")}</td>
          <td class="num">${fmtNum(ms.shot_hit_pct, 1, "%")}</td>
          <td class="num">${fmtNum(ms.headshot_of_hits_pct, 1, "%")}</td>
          <td class="num">${fmtNum(ms.recoil_error_deg, 2, "°")}</td>
        </tr>
      `;
    })
    .join("");

  if (state.selectedMatchPlayerId) {
    const p = match.player_ratings.find((x) => x.player_steamid === state.selectedMatchPlayerId);
    if (p) renderMatchPlayerDrawer(match, p);
    else el.matchPlayerDrawer.classList.add("hidden");
  } else {
    el.matchPlayerDrawer.classList.add("hidden");
  }
}

function renderMatchPlayerDrawer(match, player) {
  el.matchPlayerDrawer.classList.remove("hidden");
  const ms = player.mechanical_stats || {};
  const extra = [
    ["Pre-LoS Mean P(win)", fmtPct(player.mean_pre_los_p_win)],
    ["In-Duel Mean P(win)", fmtPct(player.mean_in_duel_p_win)],
    ["Neutral vs Benchmark", fmtPct(player.p_win_vs_benchmark)],
    ["Duel Shots Fired", String(ms.n_duel_shots ?? 0)],
  ];

  const playerDuels = (match.duel_scores || [])
    .filter((d) => d.player_steamid === player.player_steamid)
    .sort((a, b) => a.round_num - b.round_num);

  const duelRows = playerDuels
    .map((d) => {
      const dwae = d.duel_won - d.performance_score;
      const issueText =
        d.issues && d.issues.length
          ? d.issues
              .map((i) => `${humanIssueName(i.issue_type)} (-${fmtNum(i.prob_drop_pp, 1, "pp")}): ${i.comment}`)
              .join(" | ")
          : "—";
      return `
        <tr>
          <td class="num">R${d.round_num}</td>
          <td>${esc(d.opp_name || d.opp_steamid)}</td>
          <td class="${d.duel_won ? "outcome-win" : "outcome-loss"}">${d.duel_won ? "WON" : "LOST"}</td>
          <td class="num">${fmtPct(d.performance_score)}</td>
          <td class="num">${fmtPct(d.pre_los_mean_p_win)}</td>
          <td class="num">${fmtPct(d.in_duel_mean_p_win)}</td>
          <td class="num ${signedClass(dwae)}">${fmtSigned(dwae, 2)}</td>
          <td class="num">${ratingPillHtml(d.aim_rating_100)}</td>
          <td style="white-space:normal;max-width:420px;color:var(--text-secondary)">${esc(issueText)}</td>
        </tr>`;
    })
    .join("");

  el.matchPlayerDrawer.innerHTML = `
    <div class="drawer-header">
      <h3>${esc(player.player_name)} &mdash; Match Telemetry (${esc(match.match_meta.map_name)} &middot; ${player.n_duels} duels)</h3>
      <span class="badge badge-accent">Aim Rating: ${fmtNum(player.aim_rating_100, 1)} &middot; DWAE: ${fmtSigned(player.duel_wins_above_expected, 2)}</span>
    </div>
    ${renderMechanicalCardsHtml(ms, extra)}
    <div>
      <h4 style="margin:0 0 8px 0;font-size:13px;color:var(--text-secondary)">Top Match Coaching Issues</h4>
      ${renderIssuesGridHtml(player.top_issues)}
    </div>
    <div>
      <h4 style="margin:0 0 8px 0;font-size:13px;color:var(--text-secondary)">Per-Duel Win Probability &amp; Coaching Log (${playerDuels.length} valid duels)</h4>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th class="num">Rnd</th>
              <th>Opponent</th>
              <th>Result</th>
              <th class="num">Exp P(win)</th>
              <th class="num">Pre-LoS</th>
              <th class="num">In-Duel</th>
              <th class="num">DWAE</th>
              <th class="num">Duel Rating</th>
              <th>Counterfactual Coaching Feedback</th>
            </tr>
          </thead>
          <tbody>${duelRows}</tbody>
        </table>
      </div>
    </div>
  `;
}

/* Event Listeners */
function bindEvents() {
  el.modeSingle.addEventListener("click", () => setUploadMode("single"));
  el.modeBatch.addEventListener("click", () => setUploadMode("batch"));

  el.dropzone.addEventListener("click", () => el.fileInput.click());
  el.dropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      el.fileInput.click();
    }
  });
  el.fileInput.addEventListener("change", () => {
    if (el.fileInput.files && el.fileInput.files.length > 0) {
      uploadFiles(el.fileInput.files);
    }
  });

  // Global & dropzone drag-and-drop
  let dragDepth = 0;
  window.addEventListener("dragenter", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files")) {
      e.preventDefault();
      dragDepth += 1;
      el.globalOverlay.classList.remove("hidden");
      el.dropzone.classList.add("drag-active");
    }
  });
  window.addEventListener("dragover", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files")) {
      e.preventDefault();
    }
  });
  window.addEventListener("dragleave", (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types).includes("Files")) {
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) {
        el.globalOverlay.classList.add("hidden");
        el.dropzone.classList.remove("drag-active");
      }
    }
  });
  window.addEventListener("drop", (e) => {
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      e.preventDefault();
      dragDepth = 0;
      el.globalOverlay.classList.add("hidden");
      el.dropzone.classList.remove("drag-active");
      uploadFiles(e.dataTransfer.files);
    }
  });

  // Sidebar batch click / delete
  el.batchesList.addEventListener("click", async (e) => {
    const delBtn = e.target.closest("[data-del-batch]");
    if (delBtn) {
      e.stopPropagation();
      const bid = delBtn.getAttribute("data-del-batch");
      if (!confirm("Delete this match/batch from local dashboard history?")) return;
      await apiJson(`/api/batches/${encodeURIComponent(bid)}`, { method: "DELETE" });
      if (state.activeBatchId === bid) {
        state.activeBatchId = null;
        state.activeBatch = null;
      }
      await loadBatchesList();
      if (!state.activeBatchId && state.batches.length > 0) {
        await selectBatch(state.batches[0].batch_id);
      } else {
        renderDashboard();
      }
      return;
    }
    const card = e.target.closest("[data-batch-id]");
    if (card) {
      await selectBatch(card.getAttribute("data-batch-id"));
    }
  });

  // View tabs & quick-jump select for large batches
  el.viewTabs.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-view]");
    if (!btn) return;
    state.activeView = btn.getAttribute("data-view");
    renderDashboard();
  });
  el.viewTabs.addEventListener("change", (e) => {
    if (e.target && e.target.id === "match-quick-select") {
      state.activeView = e.target.value;
      renderDashboard();
    }
  });

  // Search filter
  el.playerSearchInput.addEventListener("input", () => {
    state.playerSearch = el.playerSearchInput.value;
    renderDashboard();
  });

  // Sorting headers
  document.getElementById("batch-players-table").querySelector("thead").addEventListener("click", (e) => {
    const th = e.target.closest("[data-sort]");
    if (!th) return;
    const key = th.getAttribute("data-sort");
    if (state.batchSort.key === key) {
      state.batchSort.dir = state.batchSort.dir === "desc" ? "asc" : "desc";
    } else {
      state.batchSort = { key, dir: key === "player_name" || key.endsWith("_deg") || key.endsWith("_ms") ? "asc" : "desc" };
    }
    renderDashboard();
  });

  document.getElementById("match-players-table").querySelector("thead").addEventListener("click", (e) => {
    const th = e.target.closest("[data-msort]");
    if (!th) return;
    const key = th.getAttribute("data-msort");
    if (state.matchSort.key === key) {
      state.matchSort.dir = state.matchSort.dir === "desc" ? "asc" : "desc";
    } else {
      state.matchSort = { key, dir: key === "player_name" || key.endsWith("_deg") || key.endsWith("_ms") ? "asc" : "desc" };
    }
    renderDashboard();
  });

  // Row selection & drilldowns
  el.batchPlayersTbody.addEventListener("click", (e) => {
    const tr = e.target.closest("[data-bplayer]");
    if (!tr) return;
    const sid = tr.getAttribute("data-bplayer");
    state.selectedBatchPlayerId = state.selectedBatchPlayerId === sid ? null : sid;
    renderDashboard();
  });

  el.batchPlayerDrawer.addEventListener("click", (e) => {
    const tr = e.target.closest("[data-jump-match]");
    if (!tr) return;
    state.activeView = tr.getAttribute("data-jump-match");
    state.selectedMatchPlayerId = tr.getAttribute("data-jump-player");
    renderDashboard();
  });

  el.matchPlayersTbody.addEventListener("click", (e) => {
    const tr = e.target.closest("[data-mplayer]");
    if (!tr) return;
    const sid = tr.getAttribute("data-mplayer");
    state.selectedMatchPlayerId = state.selectedMatchPlayerId === sid ? null : sid;
    renderDashboard();
  });

  // Refresh vN model
  el.btnRefreshModel.addEventListener("click", async () => {
    el.btnRefreshModel.disabled = true;
    el.btnRefreshModel.textContent = "Checking...";
    try {
      const st = await apiJson("/api/models/refresh", { method: "POST" });
      await refreshServerStatus();
      alert(`Active model bundle: ${st.active_model_version}`);
    } catch (err) {
      alert(`Model refresh check failed: ${err.message}`);
    } finally {
      el.btnRefreshModel.disabled = false;
      el.btnRefreshModel.textContent = "Check Newer vN";
    }
  });

  // Dismiss completed live banner / End armed batch early
  el.liveActivityBanner.addEventListener("click", async (e) => {
    const endBtn = e.target.closest("[data-end-armed-job]");
    if (endBtn) {
      endBtn.disabled = true;
      await endArmedBatchEarly(endBtn.getAttribute("data-end-armed-job"));
      return;
    }
    const btn = e.target.closest("[data-dismiss-job]");
    if (!btn) return;
    state.dismissedBannerJobIds.add(btn.getAttribute("data-dismiss-job"));
    renderLiveActivityUI();
  });

  // Sidebar job cards: End armed batch early or open batch view
  el.jobsContainer.addEventListener("click", async (e) => {
    const endBtn = e.target.closest("[data-end-armed-job]");
    if (endBtn) {
      e.stopPropagation();
      endBtn.disabled = true;
      await endArmedBatchEarly(endBtn.getAttribute("data-end-armed-job"));
      return;
    }
    const card = e.target.closest("[data-open-batch]");
    if (card) {
      const bid = card.getAttribute("data-open-batch");
      if (state.batches.some((b) => b.batch_id === bid)) {
        await selectBatch(bid);
      }
    }
  });

  // Re-check for newly started Chrome extension jobs only when user returns to this tab
  window.addEventListener("focus", () => {
    const now = Date.now();
    if (now - state.lastFocusCheckMs < 2000) return;
    state.lastFocusCheckMs = now;
    checkActiveJobsOnce();
  });

  // Chrome Add-on modal
  el.btnExtHelp.addEventListener("click", () => el.extModal.classList.remove("hidden"));
  el.btnCloseModal.addEventListener("click", () => el.extModal.classList.add("hidden"));
  el.extModal.addEventListener("click", (e) => {
    if (e.target === el.extModal) el.extModal.classList.add("hidden");
  });
}

async function init() {
  bindEvents();
  await refreshServerStatus();
  await loadBatchesList();

  const params = new URLSearchParams(window.location.search);
  const urlBatch = params.get("batch");
  if (urlBatch && state.batches.some((b) => b.batch_id === urlBatch)) {
    await selectBatch(urlBatch);
  } else if (state.batches.length > 0) {
    await selectBatch(state.batches[0].batch_id);
  } else {
    renderDashboard();
  }

  state.lastFocusCheckMs = Date.now();
  await checkActiveJobsOnce();
}

init();
