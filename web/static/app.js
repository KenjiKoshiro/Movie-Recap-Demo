/* Recap Studio — Interactive SPA for the 6-Stage recap-skill Pipeline */

const urlApiOverride = new URLSearchParams(window.location.search).get("api");
if (urlApiOverride !== null) {
  localStorage.setItem("recap_api_base", urlApiOverride.trim().replace(/\/+$/, ""));
}

const state = {
  health: null,
  jobs: [],
  activeJobId: null,
  activeJob: null,
  activeStage: 1,
  scriptDraft: null,
  manifest: null,
  consent: {
    blur: null,
    subs: null,
  },
  pollTimer: null,
  logSource: null,
  apiBase: (localStorage.getItem("recap_api_base") || window.RECAP_API_BASE || "").trim().replace(/\/+$/, ""),
  accessToken: localStorage.getItem("recap_access_token") || "",
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function apiUrl(path) {
  if (/^https?:\/\//i.test(path)) return path;
  return state.apiBase ? `${state.apiBase}${path}` : path;
}

function toast(message, type = "ok") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  $("#toast-container").appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

function authHeaders(extra = {}) {
  const headers = { ...extra };
  if (state.accessToken) headers["X-Access-Token"] = state.accessToken;
  return headers;
}

function mediaUrl(path) {
  const full = apiUrl(path);
  if (!state.accessToken) return full;
  const sep = full.includes("?") ? "&" : "?";
  return `${full}${sep}token=${encodeURIComponent(state.accessToken)}`;
}

async function api(path, options = {}) {
  const res = await fetch(apiUrl(path), {
    ...options,
    headers: authHeaders(options.headers || {}),
  });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!res.ok) {
    throw new Error(data?.detail || `Request failed (${res.status})`);
  }
  return data;
}

function fmtTime(sec) {
  const s = Math.max(0, Number(sec) || 0);
  const m = Math.floor(s / 60);
  const rem = (s % 60).toFixed(1).padStart(4, "0");
  return `${m}:${rem}`;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

// --- Boot & Health ---
async function loadHealth() {
  try {
    const data = await api("/api/health");
    state.health = data;
    const c = data.checks || {};
    const pills = [
      { label: "FFmpeg", ok: c.ffmpeg },
      { label: "Whisper", ok: c.faster_whisper },
      { label: "Edge-TTS", ok: c.edge_tts },
      { label: "UVR Vocal Removal", ok: c.onnxruntime },
      { label: c.gemini_api_configured ? "Gemini API Ready" : "Gemini Key Optional", ok: c.gemini_api_configured },
    ];
    $("#env-pills").innerHTML = pills
      .map((p) => `<span class="env-pill ${p.ok ? "ok" : "warn"}">● ${escapeHtml(p.label)}</span>`)
      .join("");

    $("#max-upload-label").textContent = `Up to ${data.defaults?.max_upload_mb || 1024} MB`;
    $("#s2-key-status").textContent = c.gemini_api_configured
      ? "(server key configured)"
      : "(enter key or use Copy Prompt)";

    if (c.auth_required) {
      $("#auth-box").classList.remove("hidden");
      $("#access-token-input").value = state.accessToken;
    }

    if (data.defaults?.whisper_model) $("#s1-whisper-model").value = data.defaults.whisper_model;
    if (data.defaults?.whisper_device) $("#s1-device").value = data.defaults.whisper_device;
    if (data.defaults?.gemini_model && $("#s2-model").querySelector(`option[value="${data.defaults.gemini_model}"]`)) {
      $("#s2-model").value = data.defaults.gemini_model;
    }
    $("#backend-banner").classList.add("hidden");
  } catch (err) {
    $("#env-pills").innerHTML = `<span class="env-pill warn">● Backend Disconnected</span>`;
    $("#backend-banner").classList.remove("hidden");
    toast(`Backend unreachable: ${err.message}`, "err");
  }
}

async function loadJobs(preserveSelection = true) {
  try {
    const data = await api("/api/jobs");
    state.jobs = data.jobs || [];
    renderJobsList();
    if (preserveSelection && state.activeJobId) {
      const stillExists = state.jobs.find((j) => j.id === state.activeJobId);
      if (stillExists) {
        await selectJob(state.activeJobId, false);
      } else {
        state.activeJobId = null;
        state.activeJob = null;
        $("#studio-view").classList.add("hidden");
        $("#welcome-view").classList.remove("hidden");
      }
    }
  } catch (err) {
    if (err.message.includes("token")) {
      toast("Enter the server Access Token in the top-right bar.", "err");
    }
  }
}

function renderJobsList() {
  const container = $("#jobs-list");
  if (!state.jobs.length) {
    container.innerHTML = `<div class="empty-state small">No recap projects yet. Upload a video to start.</div>`;
    return;
  }
  container.innerHTML = state.jobs
    .map((job) => {
      const active = job.id === state.activeJobId ? "active" : "";
      const doneCount = Object.values(job.stages || {}).filter((s) => s === "done").length;
      const lang = job.artifacts?.transcript_summary?.detected_language;
      const dur = job.artifacts?.metadata?.duration;
      return `
        <div class="job-item ${active}" data-job-id="${escapeHtml(job.id)}">
          <div class="job-item-top">
            <div class="job-item-title">${escapeHtml(job.title)}</div>
            <span class="meta-pill ${job.status === "done" ? "good" : job.status === "running" ? "warn" : ""}">${escapeHtml(job.status)}</span>
          </div>
          <div class="job-item-meta">
            <span>${doneCount}/6 stages</span>
            ${lang ? `<span>Lang: ${escapeHtml(lang.toUpperCase())}</span>` : ""}
            ${dur ? `<span>${fmtTime(dur)}</span>` : ""}
          </div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".job-item").forEach((el) => {
    el.addEventListener("click", () => selectJob(el.dataset.jobId, true));
  });
}

// --- Chunked Upload Handling (works reliably even for >100 MB videos over Cloudflare Tunnel) ---
const UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024; // 8 MB chunks

async function uploadVideoFile(file) {
  const errBox = $("#upload-error-box");
  errBox.classList.add("hidden");
  errBox.textContent = "";

  const ext = (file.name.includes(".") ? file.name.slice(file.name.lastIndexOf(".")) : "").toLowerCase();
  const allowed = [".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"];
  if (!allowed.includes(ext)) {
    const msg = `Unsupported video format "${ext || "unknown"}". Please import MP4, MKV, MOV, WEBM, AVI, or M4V.`;
    errBox.textContent = msg;
    errBox.classList.remove("hidden");
    toast(msg, "err");
    return;
  }

  const progWrap = $("#upload-progress-wrap");
  const totalMb = (file.size / (1024 * 1024)).toFixed(1);
  progWrap.classList.remove("hidden");
  $("#upload-filename").textContent = `Importing ${file.name} (${totalMb} MB)...`;
  $("#upload-pct").textContent = "0%";
  $("#upload-bar-fill").style.width = "0%";

  let createdJobId = null;
  try {
    // 1. Initialize chunked upload session
    const initRes = await api("/api/jobs/upload/init", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        filename: file.name,
        total_size: file.size,
      }),
    });
    createdJobId = initRes.job_id;

    // 2. Upload file in 8 MB slices
    let offset = 0;
    while (offset < file.size) {
      const end = Math.min(file.size, offset + UPLOAD_CHUNK_BYTES);
      const slice = file.slice(offset, end);
      const form = new FormData();
      form.append("chunk", slice, "chunk.bin");

      await api(`/api/jobs/upload/${encodeURIComponent(createdJobId)}/chunk?offset=${offset}`, {
        method: "POST",
        body: form,
      });

      offset = end;
      const pct = Math.min(99, Math.round((offset / file.size) * 100));
      const sentMb = (offset / (1024 * 1024)).toFixed(1);
      $("#upload-filename").textContent = `${file.name} (${sentMb} / ${totalMb} MB)`;
      $("#upload-pct").textContent = `${pct}%`;
      $("#upload-bar-fill").style.width = `${pct}%`;
    }

    // 3. Finalize upload
    const doneRes = await api(`/api/jobs/upload/${encodeURIComponent(createdJobId)}/complete`, {
      method: "POST",
    });
    $("#upload-pct").textContent = "100%";
    $("#upload-bar-fill").style.width = "100%";

    toast(`Imported ${file.name}`);
    await loadJobs(false);
    await selectJob(doneRes.job.id, true);
    setStage(1);

    if ($("#auto-start-stage1")?.checked) {
      await triggerStage1();
    }
  } catch (err) {
    if (createdJobId) {
      api(`/api/jobs/${encodeURIComponent(createdJobId)}`, { method: "DELETE" }).catch(() => {});
    }
    const msg = `Import failed: ${err.message}`;
    errBox.textContent = msg;
    errBox.classList.remove("hidden");
    toast(msg, "err");
  } finally {
    setTimeout(() => progWrap.classList.add("hidden"), 600);
  }
}

async function triggerStage1() {
  if (!state.activeJobId) return;
  try {
    const data = await api(`/api/jobs/${state.activeJobId}/stage1`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        whisper_model: $("#s1-whisper-model").value,
        device: $("#s1-device").value,
        max_keyframes: Number($("#s1-keyframes").value) || 12,
        skip_asr: $("#s1-skip-asr").checked,
      }),
    });
    state.activeJob = data.job;
    renderJobState();
    toast("Stage 1 analysis started...");
  } catch (err) {
    toast(err.message, "err");
  }
}

// --- Job Selection & Live Updates ---
async function selectJob(jobId, reconnectLogs = true) {
  state.activeJobId = jobId;
  const data = await api(`/api/jobs/${jobId}`);
  state.activeJob = data.job;

  $("#welcome-view").classList.add("hidden");
  $("#studio-view").classList.remove("hidden");
  renderJobsList();

  // Initialize consent from saved job settings
  state.consent.blur = state.activeJob.settings?.blur_subtitles ?? null;
  state.consent.subs = state.activeJob.settings?.add_burmese_subtitles ?? null;

  renderJobState();
  await hydrateJobArtifacts();

  if (reconnectLogs) {
    connectLogStream(jobId);
  }
  ensurePolling();
}

function ensurePolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = setInterval(async () => {
    if (!state.activeJobId) return;
    if (!state.activeJob?.running && state.activeJob?.status !== "running") return;
    try {
      const data = await api(`/api/jobs/${state.activeJobId}`);
      const wasRunning = state.activeJob?.running;
      state.activeJob = data.job;
      renderJobState();
      if (wasRunning && !state.activeJob.running) {
        await hydrateJobArtifacts();
        await loadJobs(false);
        if (state.activeJob.status === "error") {
          toast("Stage encountered an error. Check logs below.", "err");
        } else {
          toast("Stage completed!");
        }
      }
    } catch {}
  }, 2000);
}

function connectLogStream(jobId) {
  if (state.logSource) {
    state.logSource.close();
    state.logSource = null;
  }
  const logEl = $("#logs-output");
  logEl.textContent = "";

  const src = new EventSource(mediaUrl(`/api/jobs/${jobId}/logs/stream`));
  src.onmessage = (ev) => {
    try {
      const { line } = JSON.parse(ev.data);
      logEl.textContent += (logEl.textContent ? "\n" : "") + line;
      logEl.scrollTop = logEl.scrollHeight;
    } catch {}
  };
  state.logSource = src;
}

function setStage(stageNum) {
  state.activeStage = Number(stageNum);
  $$(".step-tab").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.stage) === state.activeStage);
  });
  for (let i = 1; i <= 6; i++) {
    $(`#stage-panel-${i}`).classList.toggle("hidden", i !== state.activeStage);
  }
}

function renderJobState() {
  const job = state.activeJob;
  if (!job) return;

  $("#job-title").textContent = job.title;

  const meta = job.artifacts?.metadata;
  const tr = job.artifacts?.transcript_summary;
  const mf = job.artifacts?.manifest_summary;
  const pills = [`ID: ${job.id}`, `Source: ${job.source_filename}`];
  if (meta) pills.push(`${meta.width}×${meta.height}`, `${fmtTime(meta.duration)}`);
  if (tr) pills.push(`Lang: ${String(tr.detected_language || "unknown").toUpperCase()} (${Math.round((tr.language_probability || 0) * 100)}%)`);
  if (mf) pills.push(`Clips: ${mf.segment_count} (Overflows: ${mf.overflow_count})`);

  $("#job-meta-pills").innerHTML = pills
    .map((p) => `<span class="meta-pill">${escapeHtml(p)}</span>`)
    .join("");

  const badge = $("#job-status-badge");
  badge.textContent = job.running ? `Running ${job.active_stage || ""}` : job.status;
  badge.className = `status-pill ${job.running ? "running" : job.status}`;

  const errBanner = $("#job-error-banner");
  if (job.error) {
    errBanner.textContent = `Error: ${job.error}`;
    errBanner.classList.remove("hidden");
  } else {
    errBanner.classList.add("hidden");
  }

  // Update stepper dots
  Object.entries(job.stages || {}).forEach(([k, v]) => {
    const dot = $(`.step-dot[data-dot="${k}"]`);
    if (dot) dot.className = `step-dot ${v}`;
  });

  // Sync voice & settings
  if (job.settings?.voice) {
    $("#s2-voice").value = job.settings.voice;
    $("#s3-voice").value = job.settings.voice;
  }
  if (job.settings?.blur_box && !$("#s5-blur-box").value) {
    $("#s5-blur-box").value = job.settings.blur_box;
  }

  // Disable action buttons while running
  const busy = Boolean(job.running);
  $("#run-stage1-btn").disabled = busy;
  $("#run-stage2-btn").disabled = busy || !job.artifacts?.has_transcript;
  $("#copy-prompt-btn").disabled = !job.artifacts?.has_transcript;
  $("#run-stage3-btn").disabled = busy || !job.artifacts?.has_script;
  $("#run-stage4-btn").disabled = busy || !job.artifacts?.has_manifest;
  $("#generate-blur-preview-btn").disabled = busy;
  $("#delete-job-btn").disabled = busy;

  renderConsentUI();
}

async function hydrateJobArtifacts() {
  const job = state.activeJob;
  if (!job) return;
  const art = job.artifacts || {};

  // Source video preview in Stage 1
  const srcWrap = $("#s1-source-wrap");
  const srcVideo = $("#s1-source-video");
  if (srcWrap && srcVideo) {
    const nextSrc = mediaUrl(`/api/jobs/${job.id}/source`);
    srcWrap.classList.remove("hidden");
    if (srcVideo.dataset.jobId !== job.id) {
      srcVideo.dataset.jobId = job.id;
      srcVideo.src = nextSrc;
    }
  }

  // Stage 1 artifacts
  if (art.has_transcript) {
    try {
      const data = await api(`/api/jobs/${job.id}/transcript`);
      renderStage1Results(data.transcript, data.keyframe_urls || []);
    } catch {}
  } else {
    $("#s1-results").classList.add("hidden");
  }

  // Stage 2 script
  if (art.has_script) {
    try {
      const data = await api(`/api/jobs/${job.id}/script`);
      state.scriptDraft = data.script;
      renderScriptEditor();
    } catch {}
  } else {
    state.scriptDraft = null;
    renderScriptEditor();
  }

  // Stage 3 manifest
  if (art.has_manifest) {
    try {
      const data = await api(`/api/jobs/${job.id}/manifest`);
      state.manifest = data.manifest;
      renderStage3Results(data.manifest);
    } catch {}
  } else {
    state.manifest = null;
    $("#s3-results").classList.add("hidden");
  }

  // Stage 4 audio
  if (art.has_audio_final) {
    $("#s4-results").classList.remove("hidden");
    $("#s4-audio-player").src = mediaUrl(`/api/jobs/${job.id}/audio-final?t=${Date.now()}`);
  } else {
    $("#s4-results").classList.add("hidden");
  }

  // Stage 5 blur preview
  if (art.has_blur_preview) {
    $("#blur-preview-img-wrap").classList.remove("hidden");
    $("#blur-preview-img").src = mediaUrl(`/api/jobs/${job.id}/blur-preview?t=${Date.now()}`);
    $("#blur-box-caption").textContent = job.settings?.blur_box
      ? `Active blur box: ${job.settings.blur_box}`
      : "Auto-detected blur preview";
  } else {
    $("#blur-preview-img-wrap").classList.add("hidden");
  }

  // Stage 6 output video
  if (art.has_output) {
    $("#s6-results").classList.remove("hidden");
    const vidUrl = mediaUrl(`/api/jobs/${job.id}/output?t=${Date.now()}`);
    $("#s6-video-player").src = vidUrl;
    $("#download-mp4-btn").href = mediaUrl(`/api/jobs/${job.id}/output?download=1`);
    $("#s6-output-meta").textContent = `${art.output_filename || "recap.mp4"} • ${art.output_size_mb || "?"} MB`;

    if (art.verify_frames?.length) {
      $("#s6-verify-wrap").classList.remove("hidden");
      $("#s6-verify-grid").innerHTML = art.verify_frames
        .map((name) => `<img src="${mediaUrl(`/api/jobs/${job.id}/verify-frames/${encodeURIComponent(name)}?t=${Date.now()}`)}" alt="${escapeHtml(name)}" />`)
        .join("");
    } else {
      $("#s6-verify-wrap").classList.add("hidden");
    }
  } else {
    $("#s6-results").classList.add("hidden");
  }
}

function renderStage1Results(transcript, keyframeUrls) {
  $("#s1-results").classList.remove("hidden");
  const stats = [
    { k: "Language", v: String(transcript.detected_language || "unknown").toUpperCase() },
    { k: "Confidence", v: `${Math.round((transcript.language_probability || 0) * 100)}%` },
    { k: "Duration", v: fmtTime(transcript.duration) },
    { k: "Resolution", v: `${transcript.width}×${transcript.height}` },
    { k: "Segments", v: String((transcript.segments || []).length) },
  ];
  $("#s1-stats").innerHTML = stats
    .map((s) => `<div class="stat-chip"><div class="k">${s.k}</div><div class="v">${escapeHtml(s.v)}</div></div>`)
    .join("");

  $("#s1-keyframes-grid").innerHTML = keyframeUrls
    .map((url, idx) => {
      const name = url.split("/").pop();
      return `<div class="keyframe-card"><img src="${mediaUrl(url)}" alt="Keyframe ${idx + 1}" loading="lazy" /><div class="keyframe-cap">${escapeHtml(name)}</div></div>`;
    })
    .join("");

  const segs = transcript.segments || [];
  $("#s1-transcript-preview").innerHTML = segs.length
    ? segs
        .map(
          (s) => `
          <div class="transcript-row">
            <span class="ts-badge">${fmtTime(s.start)} – ${fmtTime(s.end)}</span>
            <span>${escapeHtml(s.text)}</span>
          </div>`
        )
        .join("")
    : `<div class="empty-state small">No speech segments detected (silent or music-only video).</div>`;
}

// --- Stage 2 Interactive Script Editor ---
function renderScriptEditor() {
  const container = $("#script-editor-list");
  const segs = state.scriptDraft?.segments || [];
  $("#s2-seg-count").textContent = String(segs.length);

  if (!segs.length) {
    container.innerHTML = `<div class="empty-state">Run Gemini Auto-Translate, import a <code>recap_script.json</code>, or click "+ Add Segment".</div>`;
    return;
  }

  const overflowIds = new Set(
    (state.manifest?.segments || []).filter((s) => !s.fits_window).map((s) => Number(s.id))
  );

  container.innerHTML = segs
    .map((seg, idx) => {
      const dur = Math.max(0, Number(seg.end) - Number(seg.start)).toFixed(2);
      const isOverflow = overflowIds.has(Number(seg.id));
      return `
        <div class="seg-card ${isOverflow ? "overflow" : ""}" data-idx="${idx}">
          <div class="seg-top">
            <div class="seg-times">
              <span class="badge badge-skill">#${idx + 1}</span>
              <label class="small muted">Start</label>
              <input type="number" step="0.1" min="0" class="seg-start" value="${Number(seg.start).toFixed(2)}" />
              <label class="small muted">End</label>
              <input type="number" step="0.1" min="0" class="seg-end" value="${Number(seg.end).toFixed(2)}" />
              <span class="meta-pill">${dur}s window</span>
              ${isOverflow ? `<span class="meta-pill warn">⚠ Voiceover overflow — tighten phrasing</span>` : ""}
            </div>
            <button type="button" class="btn btn-xs btn-danger-ghost remove-seg-btn">Remove</button>
          </div>
          ${seg.source_text ? `<div class="seg-source"><strong>Source:</strong> ${escapeHtml(seg.source_text)}</div>` : ""}
          <div class="seg-inputs">
            <div class="field">
              <label class="field-label">Burmese Narration (Voiceover)</label>
              <textarea class="seg-narration">${escapeHtml(seg.burmese_narration || "")}</textarea>
            </div>
            <div class="field">
              <label class="field-label">Burmese Subtitle Overlay (1–2 short lines)</label>
              <textarea class="seg-subtitle">${escapeHtml(seg.subtitle_text || seg.burmese_narration || "")}</textarea>
            </div>
          </div>
        </div>
      `;
    })
    .join("");

  container.querySelectorAll(".seg-card").forEach((card) => {
    const idx = Number(card.dataset.idx);
    card.querySelector(".seg-start").addEventListener("change", (e) => {
      state.scriptDraft.segments[idx].start = Number(e.target.value);
    });
    card.querySelector(".seg-end").addEventListener("change", (e) => {
      state.scriptDraft.segments[idx].end = Number(e.target.value);
    });
    card.querySelector(".seg-narration").addEventListener("input", (e) => {
      state.scriptDraft.segments[idx].burmese_narration = e.target.value;
    });
    card.querySelector(".seg-subtitle").addEventListener("input", (e) => {
      state.scriptDraft.segments[idx].subtitle_text = e.target.value;
    });
    card.querySelector(".remove-seg-btn").addEventListener("click", () => {
      state.scriptDraft.segments.splice(idx, 1);
      renderScriptEditor();
    });
  });
}

function renderStage3Results(manifest) {
  $("#s3-results").classList.remove("hidden");
  const overflows = Number(manifest.overflow_count || 0);
  const total = (manifest.segments || []).length;
  $("#s3-summary").innerHTML = `
    <span class="meta-pill good">Voice: ${escapeHtml(manifest.voice)}</span>
    <span class="meta-pill">Clips: ${total}</span>
    <span class="meta-pill ${overflows === 0 ? "good" : "warn"}">Overflows: ${overflows}</span>
  `;

  $("#s3-clips-list").innerHTML = (manifest.segments || [])
    .map((s) => {
      const fits = Boolean(s.fits_window);
      return `
        <div class="clip-row ${fits ? "" : "overflow"}">
          <div class="ts-badge">#${s.id} • ${fmtTime(s.start)}–${fmtTime(s.end)}</div>
          <div>
            <div>${escapeHtml(s.burmese_narration)}</div>
            <div class="muted small">Clip: ${s.clip_duration}s / Window: ${s.window_duration}s • Rate ${escapeHtml(s.tts_rate)} • atempo ${s.atempo_applied}x</div>
          </div>
          ${s.clip_url ? `<audio controls preload="none" src="${mediaUrl(s.clip_url)}"></audio>` : "<span></span>"}
          <div>
            ${
              fits
                ? `<span class="meta-pill good">Fits</span>`
                : `<button class="btn btn-xs btn-secondary" data-jump-stage="2">Tighten in Stage 2</button>`
            }
          </div>
        </div>
      `;
    })
    .join("");
}

// --- Stage 5 Consent Gate ---
function renderConsentUI() {
  $$(".choice-btn").forEach((btn) => {
    const key = btn.dataset.consent;
    const val = btn.dataset.val === "true";
    btn.classList.toggle("selected", state.consent[key] === val);
  });

  $("#blur-preview-studio").classList.toggle("hidden", state.consent.blur !== true);

  const bothAnswered = state.consent.blur !== null && state.consent.subs !== null;
  const hasAudio = Boolean(state.activeJob?.artifacts?.has_audio_final);
  const busy = Boolean(state.activeJob?.running);

  $("#confirm-stage5-btn").disabled = !bothAnswered;
  $("#run-stage6-btn").disabled = !bothAnswered || !hasAudio || busy;

  const blurLabel =
    state.consent.blur === null
      ? "Not confirmed yet (Go to Stage 5)"
      : state.consent.blur
      ? `YES — Blur original subtitles (${$("#s5-blur-box").value.trim() || "auto-detect"})`
      : "NO — Leave original frames unmodified";
  const subsLabel =
    state.consent.subs === null
      ? "Not confirmed yet (Go to Stage 5)"
      : state.consent.subs
      ? "YES — Render lower-third Burmese subtitles"
      : "NO — Audio narration only";

  $("#s6-consent-summary").innerHTML = `
    <div class="stat-chip">
      <div class="k">Stage 5 — Original Subtitle Blur</div>
      <div class="v" style="font-size:0.9rem">${escapeHtml(blurLabel)}</div>
    </div>
    <div class="stat-chip">
      <div class="k">Stage 5 — Burmese Subtitles</div>
      <div class="v" style="font-size:0.9rem">${escapeHtml(subsLabel)}</div>
    </div>
  `;
}

// --- Wire Events ---
function wireEvents() {
  // Backend Server Modal (for Vercel split frontend + Docker backend)
  const openBackendModal = () => {
    $("#backend-url-input").value = state.apiBase;
    $("#backend-token-input").value = state.accessToken;
    $("#backend-modal").classList.remove("hidden");
  };
  const closeBackendModal = () => $("#backend-modal").classList.add("hidden");
  $("#open-backend-btn").addEventListener("click", openBackendModal);
  $("#banner-backend-btn").addEventListener("click", openBackendModal);
  $("#close-backend-btn").addEventListener("click", closeBackendModal);
  $("#reset-backend-btn").addEventListener("click", async () => {
    state.apiBase = "";
    localStorage.removeItem("recap_api_base");
    closeBackendModal();
    toast("Switched to same-origin backend");
    await loadHealth();
    await loadJobs(false);
  });
  $("#save-backend-btn").addEventListener("click", async () => {
    state.apiBase = $("#backend-url-input").value.trim().replace(/\/+$/, "");
    state.accessToken = $("#backend-token-input").value.trim();
    if (state.apiBase) localStorage.setItem("recap_api_base", state.apiBase);
    else localStorage.removeItem("recap_api_base");
    if (state.accessToken) localStorage.setItem("recap_access_token", state.accessToken);
    else localStorage.removeItem("recap_access_token");
    closeBackendModal();
    toast("Backend settings saved");
    await loadHealth();
    await loadJobs(false);
  });

  // Access token
  $("#save-token-btn").addEventListener("click", async () => {
    state.accessToken = $("#access-token-input").value.trim();
    localStorage.setItem("recap_access_token", state.accessToken);
    toast("Access token saved");
    await loadJobs(false);
  });

  // Upload dropzone (import video only)
  const dz = $("#dropzone");
  const fileInput = $("#video-file-input");
  const browseBtn = $("#browse-video-btn");
  dz.addEventListener("click", () => fileInput.click());
  browseBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    fileInput.click();
  });
  dz.addEventListener("dragover", (e) => {
    e.preventDefault();
    dz.classList.add("dragover");
  });
  dz.addEventListener("dragleave", () => dz.classList.remove("dragover"));
  dz.addEventListener("drop", (e) => {
    e.preventDefault();
    dz.classList.remove("dragover");
    const file = e.dataTransfer?.files?.[0];
    if (file) uploadVideoFile(file);
  });
  fileInput.addEventListener("change", () => {
    const file = fileInput.files?.[0];
    if (file) uploadVideoFile(file);
    fileInput.value = "";
  });

  $("#refresh-jobs-btn").addEventListener("click", () => loadJobs(true));

  // Stepper & jump buttons
  $$(".step-tab").forEach((btn) => btn.addEventListener("click", () => setStage(btn.dataset.stage)));
  document.addEventListener("click", (e) => {
    const jump = e.target.closest("[data-jump-stage]");
    if (jump) setStage(jump.dataset.jumpStage);
  });

  // Delete job
  $("#delete-job-btn").addEventListener("click", async () => {
    if (!state.activeJobId) return;
    if (!confirm(`Delete project "${state.activeJob?.title}" and all intermediate files?`)) return;
    try {
      await api(`/api/jobs/${state.activeJobId}`, { method: "DELETE" });
      toast("Project deleted");
      state.activeJobId = null;
      state.activeJob = null;
      $("#studio-view").classList.add("hidden");
      $("#welcome-view").classList.remove("hidden");
      await loadJobs(false);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Stage 1
  $("#run-stage1-btn").addEventListener("click", () => triggerStage1());

  // Stage 2: Gemini Auto-Translate
  $("#run-stage2-btn").addEventListener("click", async () => {
    if (!state.activeJobId) return;
    try {
      const data = await api(`/api/jobs/${state.activeJobId}/stage2/translate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          voice: $("#s2-voice").value,
          model: $("#s2-model").value,
          api_key: $("#s2-api-key").value.trim() || null,
          include_keyframes: $("#s2-include-keyframes").checked,
          custom_instructions: $("#s2-custom-instructions").value.trim(),
        }),
      });
      state.activeJob = data.job;
      renderJobState();
      toast("Stage 2 Gemini translation started...");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Stage 2: Copy Prompt Fallback
  $("#copy-prompt-btn").addEventListener("click", async () => {
    if (!state.activeJobId) return;
    try {
      const q = new URLSearchParams({
        voice: $("#s2-voice").value,
        custom_instructions: $("#s2-custom-instructions").value.trim(),
      });
      const data = await api(`/api/jobs/${state.activeJobId}/stage2/prompt?${q}`);
      await navigator.clipboard.writeText(data.prompt);
      toast("Copied full recap-skill prompt! Paste into any LLM, then use Import JSON.");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Stage 2: Import JSON Modal
  const closeImport = () => $("#import-modal").classList.add("hidden");
  $("#open-import-btn").addEventListener("click", () => $("#import-modal").classList.remove("hidden"));
  $("#close-import-btn").addEventListener("click", closeImport);
  $("#cancel-import-btn").addEventListener("click", closeImport);
  $("#confirm-import-btn").addEventListener("click", async () => {
    try {
      const parsed = JSON.parse($("#import-json-textarea").value.trim());
      const payload = Array.isArray(parsed) ? { segments: parsed, voice: $("#s2-voice").value } : parsed;
      const res = await api(`/api/jobs/${state.activeJobId}/script`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ script: payload }),
      });
      state.scriptDraft = res.script;
      state.activeJob = res.job;
      renderScriptEditor();
      renderJobState();
      closeImport();
      toast(`Imported ${res.script.segments.length} Burmese segments!`);
    } catch (err) {
      toast(`Import error: ${err.message}`, "err");
    }
  });

  // Stage 2: Add & Save segments
  $("#add-segment-btn").addEventListener("click", () => {
    if (!state.scriptDraft) {
      state.scriptDraft = {
        video_path: state.activeJob?.video_path || "",
        source_language: state.activeJob?.artifacts?.transcript_summary?.detected_language || "unknown",
        target_language: "my",
        voice: $("#s2-voice").value,
        segments: [],
      };
    }
    const segs = state.scriptDraft.segments;
    const prevEnd = segs.length ? Number(segs[segs.length - 1].end) : 0;
    segs.push({
      id: segs.length + 1,
      start: Number(prevEnd.toFixed(2)),
      end: Number((prevEnd + 3.0).toFixed(2)),
      source_text: "",
      burmese_narration: "",
      subtitle_text: "",
    });
    renderScriptEditor();
  });

  $("#save-script-btn").addEventListener("click", async () => {
    if (!state.activeJobId || !state.scriptDraft) return;
    const msgEl = $("#s2-validation-msg");
    try {
      state.scriptDraft.voice = $("#s2-voice").value;
      const res = await api(`/api/jobs/${state.activeJobId}/script`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ script: state.scriptDraft }),
      });
      state.scriptDraft = res.script;
      state.activeJob = res.job;
      renderScriptEditor();
      renderJobState();
      msgEl.className = `alert ${res.warnings?.length ? "alert-warn" : "alert-ok"}`;
      msgEl.textContent = res.warnings?.length
        ? `Saved with notices: ${res.warnings.join(" | ")}`
        : `Validated & saved ${res.script.segments.length} Burmese segments!`;
      msgEl.classList.remove("hidden");
      toast("Burmese script saved!");
    } catch (err) {
      msgEl.className = "alert alert-error";
      msgEl.textContent = err.message;
      msgEl.classList.remove("hidden");
      toast(err.message, "err");
    }
  });

  // Stage 3
  $("#run-stage3-btn").addEventListener("click", async () => {
    if (!state.activeJobId) return;
    try {
      const data = await api(`/api/jobs/${state.activeJobId}/stage3`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          voice: $("#s3-voice").value,
          base_rate: Number($("#s3-base-rate").value) || 4,
          max_atempo: Number($("#s3-max-atempo").value) || 1.28,
          force: $("#s3-force").checked,
        }),
      });
      state.activeJob = data.job;
      renderJobState();
      toast("Stage 3 voiceover synthesis started...");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Stage 4 sliders & run
  $("#s4-bg-vol").addEventListener("input", (e) => ($("#s4-bg-vol-val").textContent = e.target.value));
  $("#s4-bg-idle").addEventListener("input", (e) => ($("#s4-bg-idle-val").textContent = e.target.value));
  $("#s4-vo-gain").addEventListener("input", (e) => ($("#s4-vo-gain-val").textContent = e.target.value));

  $("#run-stage4-btn").addEventListener("click", async () => {
    if (!state.activeJobId) return;
    try {
      const data = await api(`/api/jobs/${state.activeJobId}/stage4`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          bg_mode: $("#s4-bg-mode").value,
          bg_volume: Number($("#s4-bg-vol").value),
          bg_idle_volume: Number($("#s4-bg-idle").value),
          vo_gain: Number($("#s4-vo-gain").value),
        }),
      });
      state.activeJob = data.job;
      renderJobState();
      toast("Stage 4 audio sync & vocal removal started...");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Stage 5 Consent Gate & Blur Preview
  $$(".choice-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.consent[btn.dataset.consent] = btn.dataset.val === "true";
      renderConsentUI();
    });
  });

  $("#s5-blur-sigma").addEventListener("input", (e) => ($("#s5-sigma-val").textContent = e.target.value));
  $("#s5-blur-box").addEventListener("input", () => renderConsentUI());

  $("#generate-blur-preview-btn").addEventListener("click", async () => {
    if (!state.activeJobId) return;
    const btn = $("#generate-blur-preview-btn");
    btn.disabled = true;
    btn.textContent = "Detecting...";
    try {
      const res = await api(`/api/jobs/${state.activeJobId}/stage5/blur-preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          blur_box: $("#s5-blur-box").value.trim() || null,
          blur_sigma: Number($("#s5-blur-sigma").value) || 18,
        }),
      });
      if (res.blur_box_str) $("#s5-blur-box").value = res.blur_box_str;
      $("#blur-preview-img-wrap").classList.remove("hidden");
      $("#blur-preview-img").src = mediaUrl(res.preview_url);
      $("#blur-box-caption").textContent = `Detected/Applied blur box: ${res.blur_box_str || "auto"}`;
      renderConsentUI();
      toast("Blur preview generated!");
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "Generate Blur Preview";
    }
  });

  $("#confirm-stage5-btn").addEventListener("click", () => setStage(6));

  // Stage 6 Render
  $("#run-stage6-btn").addEventListener("click", async () => {
    if (!state.activeJobId) return;
    if (state.consent.blur === null || state.consent.subs === null) {
      toast("Please answer both Stage 5 subtitle questions first.", "err");
      setStage(5);
      return;
    }
    try {
      const data = await api(`/api/jobs/${state.activeJobId}/stage6`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          blur_subtitles: state.consent.blur,
          add_burmese_subtitles: state.consent.subs,
          blur_box: state.consent.blur ? $("#s5-blur-box").value.trim() || null : null,
          blur_sigma: Number($("#s5-blur-sigma").value) || 18,
        }),
      });
      state.activeJob = data.job;
      renderJobState();
      toast("Stage 6 final MP4 rendering started...");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#clear-logs-view-btn").addEventListener("click", () => {
    $("#logs-output").textContent = "";
  });
}

// --- Initialize ---
(async function init() {
  wireEvents();
  await loadHealth();
  await loadJobs(false);
})();
