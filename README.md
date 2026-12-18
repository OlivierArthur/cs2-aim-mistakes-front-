# CS2 Duel Win Prob Estimate — Localhost Dashboard & Chrome Add-on

Localhost web frontend and Google Chrome Manifest V3 add-on for the **CS2 Duel Win Probability & Mechanical Aim Rating** model bundles (`v5`, and automatically future `v6`, `v7`, … releases following the sequential `vN` naming convention).

---

## Features

1. **Automatic `vN` Model Discovery (`v5` → `v6` → …):**
   - Queries Hugging Face (`OliverArt5500/cs2-aim-mistakes-models`) for the highest integer `vN` git tag (`^v([1-9]\d*)$`, sorted numerically so `v10 > v9 > v5`), with automatic fallback to local bundles (`../cs2 duel win prob estimate/data/models/vN` or backend-private `.models_cache/versions/vN`).
   - One-click **Check Newer vN** button in the top bar upgrades the active bundle when a newer `vN` model is published.
2. **Strict Model Weight Isolation:**
   - Model binaries (`*.joblib`), `metadata.json`, `pruning_report.json`, calibration anchors, EBM lookup tables, and local filesystem paths remain **exclusively inside backend Python memory/storage**.
   - Only `src/cs2_duel_front/static/` is mounted over HTTP, OpenAPI/docs routes are disabled, weight paths/extensions are blocked with `403`, and every API response passes through whitelisted Pydantic v2 schemas (`schemas.py`).
3. **Drag-and-Drop Single Match & Batch Mode:**
   - Drop a single `.dem`, `.dem.zst`, `.dem.gz`, `.dem.bz2`, or `.zip` file for **Single Match Mode**.
   - Toggle **Batch Mode** (or drop 2+ demo archives at once) to create or append to a multi-match batch.
4. **Batch Player Averages + Per-Match & Per-Duel Telemetry:**
   - **Batch Player Averages View:** Aggregated player statistics across all matches in the batch — matches played, total & per-match duels, duel-weighted & match-mean $\mathcal{N}(50, 15^2)$ `aim_rating_100`, actual vs. expected duel win rate $\bar{P}(\text{win})$, overperformance, total & per-match `DWAE`, all 12 physical `mechanical_stats` (`pre_aim_error_deg`, `flick_lock_error_deg`, `reaction_onset_ms`, `flick_closing_speed_deg_s`, `flick_overshoot_deg`, `angle_distance_u`, `angle_distance_advantage_u`, `counter_strafe_pct`, `shot_hit_pct`, `headshot_of_hits_pct`, `horizontal_aim_error_deg`, `recoil_error_deg`), rolled-up coaching issues, and clickable per-match history.
   - **Per-Match View:** Individual match tabs inside any batch (or standalone single match) with full per-player match tables and expandable **per-duel $P(\text{win})$ & counterfactual coaching logs**.
5. **Google Chrome Add-on (Single Match & Armed Batch Mode):**
   - Injects a compact widget onto FACEIT CS2 matchroom pages (`https://www.faceit.com/*/cs2/room/1-*`) with **Send Match** (single) and **Arm Batch** mode.
   - **Armed Batch Download Queue:** Awaits up to `CS2_ARMED_BATCH_SIZE` FACEIT **Watch Demo** downloads (default `8`), queues them chronologically, processes them **one by one** into a single batch using an event-driven async queue worker (no constant status polling), and provides **End Batch Early** in both the Chrome add-on and localhost dashboard.
   - Includes a toolbar popup displaying live batch queue progress, active FACEIT matchroom actions, and collapsible manual `.dem`/`.dem.zst` upload + endpoint settings.

---

## Quick Start (Windows Localhost)

### 1. Start the Localhost Server

Double-click `run_localhost.bat` or run from PowerShell:

```powershell
.\.venv\Scripts\python.exe -m cs2_duel_front
```

Then open **http://127.0.0.1:8765** in your browser.

*(Optional)* Copy `.env.example` to `.env` if you want to customize `CS2_FRONT_PORT`, `CS2_ARMED_BATCH_SIZE` (default `8`), `HF_TOKEN`, `HF_MODEL_REPO`, or `CS2_PINNED_MODEL_VERSION` (by default it automatically reads `HF_TOKEN` and local `v5` models/map caches from the sibling `../cs2 duel win prob estimate` repository).

### 2. Install the Google Chrome Add-on

1. Open `chrome://extensions` in Google Chrome.
2. Enable **Developer mode** (top-right toggle).
3. Click **Load unpacked** and select the `chrome_extension` directory inside this repository.
4. Visit any finished FACEIT CS2 matchroom (`https://www.faceit.com/.../cs2/room/1-...`) and click **Send Match to Localhost** (or click the extension icon in Chrome's toolbar).

---

## Running Tests & Linting

```powershell
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe -m ruff check src tests
```
