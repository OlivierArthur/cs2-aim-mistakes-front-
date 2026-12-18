const FACEIT_ROOM_RE = /\/(?:cs2|csgo)\/room\/(1-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i;

let activeBackendUrl = "http://127.0.0.1:8765";
let activeFaceitTab = null;
let activeFaceitMatchId = null;

const serverPill = document.getElementById("server-pill");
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

async function pollActiveJobsInPopup() {
  try {
    const res = await fetch(`${activeBackendUrl}/api/jobs`);
    if (!res.ok) return;
    const jobs = await res.json();
    const running = jobs.find((j) => j.status === "queued" || j.status === "running");
    if (running) {
      const pct = Math.max(5, Number(running.progress_pct || 5));
      const elap = Number(running.elapsed_seconds || 0).toFixed(0);
      activeJobCard.classList.remove("hidden");
      popupJobTitle.textContent = `WORKING · ${pct}% (${elap}s)`;
      popupJobBar.style.width = `${pct}%`;
      popupJobStage.textContent = running.current_stage || running.batch_name;
    } else {
      activeJobCard.classList.add("hidden");
    }
  } catch {
    activeJobCard.classList.add("hidden");
  }
}

async function checkStatus() {
  const stored = await chrome.storage.local.get(["backendUrl"]);
  if (stored.backendUrl) {
    activeBackendUrl = stored.backendUrl;
    urlInput.value = activeBackendUrl;
  }

  chrome.runtime.sendMessage({ type: "CS2_GET_STATUS" }, (resp) => {
    if (resp && resp.ok && resp.status) {
      const ver = resp.status.active_model_version || "ready";
      const busy = resp.status.active_jobs > 0 ? " · WORKING" : "";
      serverPill.textContent = `ONLINE · ${ver}${busy}`;
      serverPill.className = "pill pill-ok";
      pollActiveJobsInPopup();
    } else {
      serverPill.textContent = "OFFLINE";
      serverPill.className = "pill pill-muted";
    }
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

btnSendFaceit.addEventListener("click", () => {
  if (!activeFaceitTab) return;
  btnSendFaceit.textContent = "Triggered on FACEIT tab...";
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
      btnArmWatch.textContent = "Armed! Click 'Watch Demo' on FACEIT";
    }
  );
});

fileInput.addEventListener("change", async () => {
  const file = fileInput.files && fileInput.files[0];
  if (!file) return;
  // Per-match single upload via the Chrome add-on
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
