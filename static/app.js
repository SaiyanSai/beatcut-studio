/* BeatCut Studio — Frontend Controller */

const PRAGYA_17_URLS = `1. https://www.instagram.com/reel/DhNT-1dA0a5/
2. https://www.instagram.com/reel/DGCuKVFiObP/
3. https://www.instagram.com/reel/DMKJw7HxeX_/
4. https://www.instagram.com/p/DWyr22fj_Mh/
5. https://www.instagram.com/reel/DThR_HbiF5k/
6. https://www.instagram.com/reel/C_7gdAWSxUr/
7. https://www.instagram.com/reel/DZ2B2RSgpYP/
8. https://www.instagram.com/reel/DF2YqYyy-n6/
9. https://www.instagram.com/reel/Dg7ztdtoZ_j/
10. https://www.instagram.com/reel/DNzixFzUpdE/
11. https://www.instagram.com/reel/DXtdL7kgXjF/
12. https://www.instagram.com/reel/DaFsbYiziwM/
13. https://www.instagram.com/reel/DT7umbdk7sQ/
14. https://www.instagram.com/reel/DWJfUYAE4BF/
15. https://www.instagram.com/reel/DY9jjdXobrS/
16. https://www.instagram.com/reel/DWvrPdxAozW/
17. https://www.instagram.com/p/DfJ0FL3oRl9/`;

const state = {
  sourceMode: "urls", // "urls" | "person"
  selectedSong: null, // { title, artist, album, artwork, preview_url, uploaded_audio_path }
  discoveredItems: [], // [{ url, platform, id, title, checked }]
  captionStory: [], // [{ index, beat_label, t_start, t_end, text }]
  captionVariation: 0,
  ytHasCookies: false,
  cachedVideoFiles: {}, // jobId -> File (for instant synchronous iOS navigator.share)
  jobs: [],
  activeJobId: null,
  pollTimer: null,
  playingPreviewUrl: null,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/* ---------------- Soundtrack Search & Preview ---------------- */

async function loadCuratedSongs() {
  try {
    const res = await fetch("/api/curated-songs");
    const data = await res.json();
    const wrap = $("curatedChips");
    wrap.innerHTML = "";
    (data.picks || []).forEach((p) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip";
      btn.textContent = p.label;
      btn.addEventListener("click", () => {
        $("songSearchInput").value = p.query;
        runSongSearch(p.query, true);
      });
      wrap.appendChild(btn);
    });
  } catch (e) {
    console.error("Failed to load curated songs", e);
  }
}

async function safeFetchJson(url, options = {}) {
  const res = await fetch(url, options);
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    if (!res.ok) throw new Error(`HTTP ${res.status}: ${text.slice(0, 140) || res.statusText}`);
    throw new Error("Server returned non-JSON response");
  }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

async function runSongSearch(query, autoSelectFirst = false) {
  const q = (query || $("songSearchInput").value).trim();
  if (!q) return;
  const btn = $("songSearchBtn");
  btn.disabled = true;
  btn.textContent = "Searching...";
  try {
    const data = await safeFetchJson(`/api/songs/search?q=${encodeURIComponent(q)}&limit=8`);
    renderSongResults(data.results || []);
    if (autoSelectFirst && data.results && data.results.length > 0) {
      selectSong(data.results[0]);
    }
  } catch (err) {
    showFormError(`Song search failed: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Search Song";
  }
}

function formatTrackDuration(ms) {
  const s = Math.round((ms || 0) / 1000);
  if (!s) return "";
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function renderSongResults(results) {
  const box = $("songResults");
  if (!results.length) {
    box.classList.remove("hidden");
    box.innerHTML = `<div class="helper-note">No matches found. Try another song name or upload MP3/WAV.</div>`;
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = "";
  results.forEach((song) => {
    const card = document.createElement("div");
    card.className = "song-card";
    if (state.selectedSong && state.selectedSong.track_id === song.track_id) {
      card.classList.add("selected");
    }
    const durStr = formatTrackDuration(song.duration_ms);
    const kindTag = song.is_full ? (durStr ? `${durStr} · Full` : "Full") : "0:30 · Preview";
    card.innerHTML = `
      <img class="song-art" src="${escapeHtml(song.artwork)}" alt="" loading="lazy" />
      <div class="song-info">
        <div class="song-title">${escapeHtml(song.title)}</div>
        <div class="song-artist">${escapeHtml(song.artist)} · ${escapeHtml(kindTag)}</div>
      </div>
      ${song.preview_url ? '<button class="play-mini" type="button" title="Preview audio">&#9654;</button>' : ""}
    `;
    const playBtn = card.querySelector(".play-mini");
    if (playBtn) {
      playBtn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        toggleAudioPreview(song.preview_url, playBtn);
      });
    }
    card.addEventListener("click", () => {
      selectSong(song);
      box.querySelectorAll(".song-card").forEach((el) => el.classList.remove("selected"));
      card.classList.add("selected");
    });
    box.appendChild(card);
  });
}

function selectSong(song) {
  state.selectedSong = song;
  $("selectedTrackBar").classList.remove("hidden");
  $("selectedTrackTitle").textContent = song.title || "Selected Track";
  const durStr = formatTrackDuration(song.duration_ms);
  const tag = song.is_full && durStr ? ` · ${durStr} full song` : "";
  $("selectedTrackArtist").textContent = (song.artist || song.album || "Ready for beat detection") + tag;
  const art = $("selectedTrackArt");
  if (song.artwork) {
    art.src = song.artwork;
    art.classList.remove("hidden");
  } else {
    art.classList.add("hidden");
  }
  $("previewSelectedBtn").classList.toggle("hidden", !song.preview_url);
  updateRenderSummary();
}

function toggleAudioPreview(url, triggerBtn) {
  const player = $("audioPreviewPlayer");
  if (state.playingPreviewUrl === url && !player.paused) {
    player.pause();
    state.playingPreviewUrl = null;
    if (triggerBtn) triggerBtn.innerHTML = "&#9654;";
    $("previewSelectedBtn").textContent = "Preview";
    return;
  }
  player.src = url;
  player.play().catch(() => {});
  state.playingPreviewUrl = url;
  document.querySelectorAll(".play-mini").forEach((b) => (b.innerHTML = "&#9654;"));
  if (triggerBtn && triggerBtn.classList.contains("play-mini")) {
    triggerBtn.innerHTML = "&#9632;";
  }
  $("previewSelectedBtn").textContent = state.selectedSong?.preview_url === url ? "Stop" : "Preview";
}

async function handleAudioUpload(ev) {
  const file = ev.target.files?.[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  try {
    const data = await safeFetchJson("/api/songs/upload", { method: "POST", body: fd });
    selectSong({
      title: data.title,
      artist: `Uploaded Audio (${data.size_mb} MB)`,
      uploaded_audio_path: data.uploaded_audio_path,
      preview_url: "",
      artwork: "",
    });
  } catch (err) {
    showFormError(`Audio upload error: ${err.message}`);
  } finally {
    ev.target.value = "";
  }
}

/* ---------------- Media Source Modes & Discovery ---------------- */

function switchSourceMode(mode) {
  state.sourceMode = mode;
  $("tabUrls").classList.toggle("active", mode === "urls");
  $("tabPerson").classList.toggle("active", mode === "person");
  $("paneUrls").classList.toggle("hidden", mode !== "urls");
  $("panePerson").classList.toggle("hidden", mode !== "person");
  updateRenderSummary();
}

function countUrlsInTextarea() {
  const txt = $("urlsTextarea").value;
  const igMatches = txt.match(/instagram\.com\/(?:reel|p)\/[A-Za-z0-9_-]{6,20}/gi) || [];
  const ytMatches = txt.match(/(?:youtube\.com\/(?:watch\?v=|shorts\/)|youtu\.be\/)[A-Za-z0-9_-]{11}/gi) || [];
  const total = new Set([...igMatches.map((s) => s.toLowerCase()), ...ytMatches]).size;
  $("urlCountLabel").textContent = `${total} link${total === 1 ? "" : "s"} detected (${igMatches.length} IG · ${ytMatches.length} YT)`;
  updateRenderSummary();
  return total;
}

async function runAsyncApiTask(startUrl, payload, timeoutMs = 45000) {
  const started = await safeFetchJson(startUrl, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const taskId = started.task_id;
  if (!taskId) throw new Error("Failed to start background task.");
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 650));
    const st = await safeFetchJson(`/api/tasks/${encodeURIComponent(taskId)}`);
    if (st.status === "done") return st.result;
    if (st.status === "error") throw new Error(st.error || "Task failed.");
  }
  throw new Error("Request timed out waiting for results.");
}

async function runPersonDiscovery() {
  const name = $("personNameInput").value.trim();
  if (!name) {
    showFormError("Enter a person's name to discover reels and videos.");
    return;
  }
  const platforms = [];
  if ($("platInstagram").checked) platforms.push("instagram");
  if ($("platYoutube").checked) platforms.push("youtube");
  if (!platforms.length) {
    showFormError("Select at least one platform (Instagram or YouTube).");
    return;
  }

  hideFormError();
  const btn = $("discoverBtn");
  btn.disabled = true;
  btn.textContent = "Finding new...";
  $("discoverStatus").textContent = `Searching ${platforms.join(" & ")} for fresh unseen clips of "${name}"...`;

  try {
    const data = await runAsyncApiTask("/api/discover/start", {
      person_name: name,
      platforms,
      max_items: parseInt($("discoverCountSelect").value, 10) || 12,
      exclude_ids: state.discoveredItems.map((i) => i.id),
      fresh: true,
    });

    state.discoveredItems = (data.items || []).map((it) => ({ ...it, checked: true }));
    renderDiscoveredList();
    const seenNote = data.seen_total ? ` · ${data.seen_total} tracked in history` : "";
    const wrapNote = data.wrapped ? " (cycled back through refreshed pool)" : "";
    $("discoverStatus").textContent = state.discoveredItems.length
      ? `Found ${state.discoveredItems.length} fresh clips for "${name}"${seenNote}${wrapNote}. Click again for another new batch.`
      : `No new clips found for "${name}". Click Reset Seen or paste direct URLs.`;
    $("resetSeenBtn")?.classList.toggle("hidden", !(data.seen_total > 0));
    btn.textContent = "Find New Clips";
    updateRenderSummary();
  } catch (err) {
    $("discoverStatus").textContent = `Discovery error: ${err.message}`;
    btn.textContent = "Discover Clips";
  } finally {
    btn.disabled = false;
  }
}

async function resetSeenDiscovery() {
  const name = $("personNameInput").value.trim();
  try {
    await safeFetchJson("/api/discover/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ person_name: name }),
    });
    state.discoveredItems = [];
    renderDiscoveredList();
    $("resetSeenBtn")?.classList.add("hidden");
    $("discoverStatus").textContent = name
      ? `Cleared seen history for "${name}". Tap Discover Clips to search fresh.`
      : "Cleared seen clip history.";
    $("discoverBtn").textContent = "Discover Clips";
  } catch (err) {
    showFormError(err.message);
  }
}

function renderDiscoveredList() {
  const box = $("discoveredList");
  if (!state.discoveredItems.length) {
    box.classList.add("hidden");
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = "";
  state.discoveredItems.forEach((item, idx) => {
    const row = document.createElement("label");
    row.className = "discovered-item";
    const badgeCls = item.platform === "instagram" ? "ig" : "yt";
    const badgeTxt = item.platform === "instagram" ? "IG" : "YT";
    row.innerHTML = `
      <input type="checkbox" ${item.checked ? "checked" : ""} />
      <span class="platform-badge ${badgeCls}">${badgeTxt}</span>
      <span class="discovered-title">${escapeHtml(item.title)}</span>
      <a class="discovered-link" href="${escapeHtml(item.url)}" target="_blank" rel="noopener">open</a>
    `;
    const cb = row.querySelector("input");
    cb.addEventListener("change", () => {
      state.discoveredItems[idx].checked = cb.checked;
      updateRenderSummary();
    });
    box.appendChild(row);
  });
}

function updateRenderSummary() {
  const songName = state.selectedSong?.title || $("songSearchInput").value.trim();
  const pastedCount = ($("urlsTextarea").value.match(/https?:\/\/\S+/gi) || []).length;
  const checkedDisc = state.discoveredItems.filter((x) => x.checked).length;
  const personName = $("personNameInput").value.trim();

  const parts = [];
  parts.push(songName ? `Track: <strong>${escapeHtml(songName)}</strong>` : "No song chosen");
  if (state.sourceMode === "urls") {
    parts.push(`<strong>${pastedCount}</strong> pasted URL${pastedCount === 1 ? "" : "s"}`);
  } else if (checkedDisc > 0) {
    parts.push(`<strong>${checkedDisc}</strong> discovered clip${checkedDisc === 1 ? "" : "s"}`);
  } else if (personName) {
    parts.push(`Auto-discover <strong>${escapeHtml(personName)}</strong>`);
  } else {
    parts.push("No media source");
  }
  $("renderSummary").innerHTML = parts.join(" &nbsp;·&nbsp; ");
}

function showFormError(msg) {
  const el = $("formError");
  el.textContent = msg;
  el.classList.remove("hidden");
}

function hideFormError() {
  $("formError").classList.add("hidden");
}

/* ---------------- Create & Poll Jobs ---------------- */

async function submitJob() {
  hideFormError();
  const songQuery = $("songSearchInput").value.trim();
  if (!state.selectedSong && !songQuery) {
    showFormError("Enter a song name, pick a track from search, or upload custom audio.");
    return;
  }

  let urls = [];
  let personName = "";
  const platforms = [];
  if ($("platInstagram").checked) platforms.push("instagram");
  if ($("platYoutube").checked) platforms.push("youtube");

  if (state.sourceMode === "urls") {
    const raw = $("urlsTextarea").value.trim();
    if (!raw) {
      showFormError("Paste at least one Instagram or YouTube URL (or switch to Find by Person).");
      return;
    }
    urls = raw.split(/\r?\n/).filter(Boolean);
  } else {
    const picked = state.discoveredItems.filter((i) => i.checked).map((i) => i.url);
    if (picked.length > 0) {
      urls = picked;
    } else {
      personName = $("personNameInput").value.trim();
      if (!personName) {
        showFormError("Enter a person's name or click Discover Clips first.");
        return;
      }
    }
  }

  const enableCaptions = $("enableCaptionsToggle")?.checked || false;
  const sampleCaption = $("sampleCaptionInput")?.value.trim() || "";
  if (enableCaptions && !sampleCaption && !state.captionStory.length) {
    showFormError("Enter a sample caption (or disable 'Burn onto reel').");
    return;
  }

  const timeLimitMins = Math.min(5, Math.max(0.25, parseFloat($("timeLimitMinutesInput")?.value) || 0.5));

  const payload = {
    title: $("reelTitleInput").value.trim(),
    song_query: songQuery,
    song_preview_url: state.selectedSong?.preview_url || "",
    song_full_url: state.selectedSong?.full_url || "",
    song_title: state.selectedSong?.title || "",
    song_artist: state.selectedSong?.artist || "",
    song_album: state.selectedSong?.album || "",
    song_artwork: state.selectedSong?.artwork || "",
    uploaded_audio_path: state.selectedSong?.uploaded_audio_path || "",
    urls,
    person_name: personName,
    platforms: platforms.length ? platforms : ["instagram"],
    max_items: parseInt($("discoverCountSelect").value, 10) || 12,
    time_limit_minutes: timeLimitMins,
    pacing: $("pacingSelect").value,
    grade: $("gradeSelect").value,
    pace_seconds: parseInt($("paceSecondsInput").value, 10) || 10,
    max_retries: parseInt($("maxRetriesInput").value, 10) || 5,
    same_person_lock: $("samePersonLockToggle")?.checked ?? true,
    enable_captions: enableCaptions,
    sample_caption: sampleCaption,
    caption_language: $("captionLangSelect")?.value || "auto",
    caption_style: $("captionStyleSelect")?.value || "cinema",
    custom_captions: enableCaptions ? state.captionStory : [],
  };

  const btn = $("generateReelBtn");
  btn.disabled = true;
  btn.textContent = "Launching...";
  try {
    const data = await safeFetchJson("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    await refreshJobs(data.job_id);
    switchDetailTab("queue");
    setMobileView("screening");
  } catch (err) {
    showFormError(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Generate Beat-Synced Reel";
  }
}

function setMobileView(view) {
  document.body.classList.toggle("mobile-view-compose", view === "compose");
  document.body.classList.toggle("mobile-view-screening", view === "screening");
  $("mobileNavCompose")?.classList.toggle("active", view === "compose");
  $("mobileNavScreening")?.classList.toggle("active", view === "screening");
  if (window.innerWidth <= 768) {
    window.scrollTo({ top: 0, behavior: "smooth" });
  }
}

async function refreshJobs(selectId = null) {
  try {
    const res = await fetch("/api/jobs");
    const data = await res.json();
    state.jobs = data.jobs || [];
    if (selectId) {
      state.activeJobId = selectId;
    } else if (!state.activeJobId && state.jobs.length > 0) {
      state.activeJobId = state.jobs[0].id;
    }
    renderJobsStrip();
    const active = state.jobs.find((j) => j.id === state.activeJobId);
    if (active) renderActiveJob(active);

    // Keep polling while any job is running
    const anyRunning = state.jobs.some((j) => j.status === "running" || j.status === "queued");
    const dockDot = $("mobileDockDot");
    if (dockDot) {
      dockDot.className = "status-dot " + (anyRunning ? "running" : "done");
    }
    if (anyRunning && !state.pollTimer) {
      state.pollTimer = setInterval(() => refreshJobs(), 2000);
    } else if (!anyRunning && state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  } catch (e) {
    console.error("Failed to fetch jobs", e);
  }
}

function renderJobsStrip() {
  const strip = $("jobsStrip");
  strip.innerHTML = "";
  state.jobs.forEach((job) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "job-pill" + (job.id === state.activeJobId ? " active" : "");
    const dotCls = job.status === "done" ? "done" : job.status === "error" ? "error" : "running";
    btn.innerHTML = `<span class="status-dot ${dotCls}"></span><span>${escapeHtml(job.title)}</span>`;
    btn.addEventListener("click", () => {
      state.activeJobId = job.id;
      renderJobsStrip();
      renderActiveJob(job);
    });
    strip.appendChild(btn);
  });
}

function renderActiveJob(job) {
  $("activeJobTitle").textContent = job.title || "Untitled Reel";
  const songTxt = job.song?.title ? `${job.song.title}${job.song.artist ? " · " + job.song.artist : ""}` : "Preparing soundtrack";
  $("activeJobSub").textContent = songTxt;
  $("activeStageBadge").textContent = (job.stage || job.status || "ready").replace(/_/g, " ").toUpperCase();

  const errBanner = $("jobErrorBanner");
  if (job.error) {
    errBanner.textContent = job.error;
    errBanner.classList.remove("hidden");
  } else {
    errBanner.classList.add("hidden");
  }

  const player = $("reelPlayer");
  const overlay = $("progressOverlay");
  const actions = $("videoActions");

  if (job.status === "done" && job.result?.video_url) {
    overlay.classList.add("hidden");
    player.classList.remove("hidden");
    actions.classList.remove("hidden");
    if (player.dataset.jobId !== job.id) {
      player.src = job.result.video_url;
      player.dataset.jobId = job.id;
      if ($("savePhotosBtn")) $("savePhotosBtn").textContent = "Save to iPhone Photos";
      $("savePhotosHint")?.classList.add("hidden");
    }
    const dl = $("downloadReelLink");
    dl.href = job.result.video_url;
    dl.download = `${job.id}.mp4`;
  } else {
    player.classList.add("hidden");
    actions.classList.add("hidden");
    overlay.classList.remove("hidden");
    $("progressStageLabel").textContent = (job.stage || "queued").replace(/_/g, " ").toUpperCase();
    $("progressPct").textContent = `${Math.round(job.progress || 0)}%`;
    $("progressFill").style.width = `${Math.min(100, Math.max(0, job.progress || 0))}%`;
  }

  // Metrics
  $("mBpm").textContent = job.beats?.tempo_bpm ? `${Math.round(job.beats.tempo_bpm)} BPM` : "—";
  $("mCuts").textContent = job.result?.cuts ? `${job.result.cuts}` : "—";
  $("mDur").textContent = job.result?.duration ? `${job.result.duration}s` : (job.beats?.duration ? `${job.beats.duration.toFixed(1)}s` : "—");
  $("mSize").textContent = job.result?.size_mb ? `${job.result.size_mb} MB` : "—";

  // Beat Waveform
  if (job.beats && job.beats.waveform && job.beats.waveform.length) {
    $("waveformBox").classList.remove("hidden");
    const drops = (job.beats.drops || []).map((d) => `${Number(d).toFixed(1)}s`).join(" · ");
    $("dropsLabel").textContent = drops ? `Drops: ${drops}` : `${job.beats.beat_count || 0} beats`;
    drawWaveform(job.beats);
  } else {
    $("waveformBox").classList.add("hidden");
  }

  // Queue & Retry Telemetry
  const qList = $("queueList");
  if (job.items && job.items.length) {
    qList.innerHTML = job.items
      .map(
        (it) => `
        <div class="queue-row">
          <div style="display:flex;align-items:center;gap:7px;min-width:0;flex:1;">
            <span class="platform-badge ${it.platform === "instagram" ? "ig" : "yt"}">${it.platform === "instagram" ? "IG" : "YT"}</span>
            <span style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(it.id)}</span>
          </div>
          <span class="queue-status ${escapeHtml(it.status)}" title="${escapeHtml(it.detail)}">${escapeHtml(it.detail)}</span>
        </div>`
      )
      .join("");
  } else {
    qList.innerHTML = `<div class="helper-note">${
      job.status === "done"
        ? `Built from ${job.result?.sources_used || 17} source posts.`
        : "Waiting for URL discovery / download queue..."
    }</div>`;
  }

  // Storyboard
  const sbImg = $("storyboardImg");
  const sbEmpty = $("storyboardEmpty");
  if (job.status === "done" && job.result?.storyboard_url) {
    if (sbImg.dataset.jobId !== job.id) {
      sbImg.src = job.result.storyboard_url;
      sbImg.dataset.jobId = job.id;
    }
    sbImg.classList.remove("hidden");
    sbEmpty.classList.add("hidden");
  } else {
    sbImg.classList.add("hidden");
    sbEmpty.classList.remove("hidden");
  }

  // Logs
  const logBox = $("logBox");
  logBox.innerHTML = (job.logs || [])
    .map(
      (l) =>
        `<div class="log-line ${escapeHtml(l.level)}">[${escapeHtml(l.ts)}] ${escapeHtml(l.msg)}</div>`
    )
    .join("");
  logBox.scrollTop = logBox.scrollHeight;
}

function drawWaveform(beats) {
  const canvas = $("beatCanvas");
  const ctx = canvas.getContext("2d");
  const w = canvas.width;
  const h = canvas.height;
  ctx.clearRect(0, 0, w, h);

  const wf = beats.waveform || [];
  if (!wf.length) return;
  const dur = beats.duration || 30.0;
  const barW = w / wf.length;

  // Draw RMS energy bars
  wf.forEach((v, i) => {
    const bh = Math.max(4, v * (h - 14));
    const x = i * barW;
    const y = h - bh;
    ctx.fillStyle = "rgba(244, 241, 234, 0.28)";
    ctx.fillRect(x + 1, y, Math.max(1.5, barW - 2), bh);
  });

  // Draw beat tick marks along bottom
  ctx.fillStyle = "rgba(230, 162, 60, 0.45)";
  (beats.beat_times || []).forEach((bt) => {
    const x = (bt / dur) * w;
    ctx.fillRect(x, h - 6, 1.5, 6);
  });

  // Highlight major musical drops
  (beats.drops || []).forEach((dt) => {
    const x = (dt / dur) * w;
    ctx.strokeStyle = "#f4bd62";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, h);
    ctx.stroke();

    ctx.fillStyle = "#f4bd62";
    ctx.beginPath();
    ctx.arc(x, 6, 4, 0, Math.PI * 2);
    ctx.fill();
  });
}

function switchDetailTab(which) {
  $("detailTabQueue").classList.toggle("active", which === "queue");
  $("detailTabStoryboard").classList.toggle("active", which === "storyboard");
  $("detailTabLogs").classList.toggle("active", which === "logs");
  $("detailQueue").classList.toggle("hidden", which !== "queue");
  $("detailStoryboard").classList.toggle("hidden", which !== "storyboard");
  $("detailLogs").classList.toggle("hidden", which !== "logs");
}

/* ---------------- Story Captions & YouTube Cookies ---------------- */

async function loadYoutubeStatus() {
  try {
    const data = await safeFetchJson("/api/youtube/status");
    state.ytHasCookies = Boolean(data.has_cookies);
    updateYoutubeCookiesUi();
  } catch {
    // ignore
  }
}

function updateYoutubeCookiesUi() {
  const status = $("ytCookiesStatus");
  const clearBtn = $("ytCookiesClearBtn");
  const ytCb = $("platYoutube");
  if (!status) return;
  if (state.ytHasCookies) {
    status.textContent = "YouTube cookies.txt active — YouTube Shorts & Video downloads enabled.";
    status.style.color = "var(--sage)";
    clearBtn?.classList.remove("hidden");
    if (ytCb) ytCb.checked = true;
  } else {
    status.textContent = "YouTube on cloud IPs needs cookies.txt (or run locally). Auto-backfills IG if blocked.";
    status.style.color = "";
    clearBtn?.classList.add("hidden");
  }
}

async function handleYtCookiesUpload(ev) {
  const file = ev.target.files?.[0];
  if (!file) return;
  const fd = new FormData();
  fd.append("file", file);
  try {
    await safeFetchJson("/api/youtube/cookies", { method: "POST", body: fd });
    state.ytHasCookies = true;
    updateYoutubeCookiesUi();
  } catch (err) {
    showFormError(`YouTube cookies upload failed: ${err.message}`);
  } finally {
    ev.target.value = "";
  }
}

async function handleYtCookiesClear() {
  try {
    await safeFetchJson("/api/youtube/cookies", { method: "DELETE" });
    state.ytHasCookies = false;
    updateYoutubeCookiesUi();
  } catch (err) {
    showFormError(err.message);
  }
}

async function loadLlmStatus() {
  try {
    const data = await safeFetchJson("/api/llm/status");
    updateLlmStatusUi(data);
  } catch {
    // ignore
  }
}

function updateLlmStatusUi(data) {
  const txt = $("llmStatusText");
  const clearBtn = $("llmKeyClearBtn");
  if (!txt) return;
  if (data.configured) {
    txt.textContent = `AI Engine: ${String(data.provider || "cloud").toUpperCase()} API key active (English & Tanglish ready)`;
    txt.style.color = "var(--sage)";
    clearBtn?.classList.remove("hidden");
  } else {
    txt.textContent = "AI Engine: Pollinations (free keyless) · Paste a free Gemini / Groq / OpenRouter key for unlimited Tanglish";
    txt.style.color = "";
    clearBtn?.classList.add("hidden");
  }
}

async function handleSaveLlmKey() {
  const key = $("llmKeyInput")?.value.trim() || "";
  if (!key) {
    showFormError("Paste a free Gemini (AIza...), Groq (gsk_...), or OpenRouter (sk-or-...) API key first.");
    return;
  }
  hideFormError();
  try {
    const data = await safeFetchJson("/api/llm/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: key }),
    });
    $("llmKeyInput").value = "";
    updateLlmStatusUi(data);
  } catch (err) {
    showFormError(`Failed to save API key: ${err.message}`);
  }
}

async function handleClearLlmKey() {
  try {
    const data = await safeFetchJson("/api/llm/config", { method: "DELETE" });
    updateLlmStatusUi(data);
  } catch (err) {
    showFormError(err.message);
  }
}

async function generateStoryPreview(incrementVariation = false) {
  const sample = $("sampleCaptionInput").value.trim();
  if (!sample) {
    showFormError("Type a sample caption first to generate a matching story.");
    return;
  }
  hideFormError();
  const toggle = $("enableCaptionsToggle");
  if (toggle && !toggle.checked) toggle.checked = true;

  if (incrementVariation) state.captionVariation += 1;
  else state.captionVariation = 0;

  const btn = $("generateCaptionsBtn");
  btn.disabled = true;
  btn.textContent = "Writing...";
  const noticeEl = $("captionNotice");
  noticeEl?.classList.add("hidden");

  try {
    const mins = Math.min(5, Math.max(0.25, parseFloat($("timeLimitMinutesInput")?.value) || 0.5));
    const langMode = $("captionLangSelect")?.value || "auto";
    const data = await runAsyncApiTask("/api/captions/start", {
      sample_caption: sample,
      person_name: $("personNameInput")?.value.trim() || "",
      song_title: state.selectedSong?.title || $("songSearchInput")?.value.trim() || "",
      language_mode: langMode,
      time_limit_minutes: mins,
      variation: state.captionVariation,
    });
    const captions = data.captions || [];
    const badge = $("captionToneBadge");
    if (badge) {
      const langLbl = (data.style?.language || langMode).toUpperCase();
      const provLbl = data.provider || "LLM";
      badge.textContent = data.ok === false ? `UNAVAILABLE · ${provLbl}` : `${langLbl} · ${provLbl}`;
      badge.classList.remove("hidden");
    }
    if (data.notice && noticeEl) {
      noticeEl.textContent = data.notice;
      noticeEl.classList.remove("hidden");
    }
    if (captions.length > 0) {
      state.captionStory = captions;
      $("regenCaptionsBtn")?.classList.remove("hidden");
      renderCaptionStoryEditor();
    } else if (data.ok === false) {
      state.captionStory = [];
      renderCaptionStoryEditor();
      $("regenCaptionsBtn")?.classList.remove("hidden");
    }
  } catch (err) {
    showFormError(`Caption generator error: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "Generate Story";
  }
}

function renderCaptionStoryEditor() {
  const list = $("captionStoryList");
  if (!list) return;
  if (!state.captionStory.length) {
    list.classList.add("hidden");
    return;
  }
  list.classList.remove("hidden");
  list.innerHTML = "";
  state.captionStory.forEach((cap, idx) => {
    const row = document.createElement("div");
    row.className = "caption-line-row";
    row.innerHTML = `
      <span class="caption-beat-tag">${escapeHtml(cap.beat_label)}</span>
      <input type="text" value="${escapeHtml(cap.text)}" aria-label="Caption line ${idx + 1}" />
    `;
    const inp = row.querySelector("input");
    inp.addEventListener("input", () => {
      state.captionStory[idx].text = inp.value;
    });
    list.appendChild(row);
  });
}

/* ---------------- Save Directly to iPhone Photos (Web Share API Level 2) ---------------- */

async function saveActiveReelToPhotos() {
  const job = state.jobs.find((j) => j.id === state.activeJobId);
  if (!job || !job.result?.video_url) return;

  const btn = $("savePhotosBtn");
  const hint = $("savePhotosHint");
  const filename = `${(job.title || job.id).replace(/[^a-zA-Z0-9_-]+/g, "_").slice(0, 40)}.mp4`;

  // Helper to trigger native iOS Share Sheet ("Save Video" -> iPhone Photos Camera Roll)
  const triggerShare = async (fileObj) => {
    if (navigator.canShare && navigator.canShare({ files: [fileObj] })) {
      await navigator.share({
        files: [fileObj],
        title: job.title || "BeatCut Reel",
      });
      if (hint) {
        hint.textContent = "Opened iOS Share Sheet — tap 'Save Video' to save directly to Photos.";
        hint.classList.remove("hidden");
      }
      btn.textContent = "Save to iPhone Photos";
      return true;
    }
    return false;
  };

  // Fast path: already cached in memory -> invoke navigator.share synchronously in click gesture!
  if (state.cachedVideoFiles[job.id]) {
    try {
      const shared = await triggerShare(state.cachedVideoFiles[job.id]);
      if (shared) return;
    } catch (err) {
      if (err && err.name === "AbortError") return;
    }
  }

  // Fetch MP4 blob with live percentage indicator
  btn.disabled = true;
  btn.textContent = "Loading video...";
  if (hint) hint.classList.add("hidden");

  try {
    const res = await fetch(job.result.video_url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const total = parseInt(res.headers.get("content-length") || "0", 10);
    let blob;
    if (res.body && total > 0) {
      const reader = res.body.getReader();
      const chunks = [];
      let received = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        chunks.push(value);
        received += value.length;
        btn.textContent = `Preparing ${Math.min(99, Math.round((received / total) * 100))}%`;
      }
      blob = new Blob(chunks, { type: "video/mp4" });
    } else {
      blob = await res.blob();
    }

    const fileObj = new File([blob], filename, { type: "video/mp4" });
    state.cachedVideoFiles[job.id] = fileObj;

    // Try opening iOS Share Sheet immediately; if iOS expired the tap gesture during download,
    // prompt a single instant tap (now cached in RAM -> opens Share Sheet in <1ms!)
    if (navigator.canShare && navigator.canShare({ files: [fileObj] })) {
      try {
        await triggerShare(fileObj);
        return;
      } catch (err) {
        if (err && err.name === "AbortError") {
          btn.textContent = "Save to iPhone Photos";
          return;
        }
        btn.textContent = "Tap Again to Save to Photos";
        if (hint) {
          hint.textContent = "Video is ready in memory — tap once more to open 'Save Video' for iPhone Photos.";
          hint.classList.remove("hidden");
        }
        return;
      }
    }

    // Desktop fallback: trigger standard MP4 file download
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    btn.textContent = "Downloaded MP4";
    if (hint) {
      hint.textContent = "Desktop browser detected — downloaded MP4 directly. On iPhone Safari this opens Save Video to Photos.";
      hint.classList.remove("hidden");
    }
  } catch (err) {
    btn.textContent = "Save to iPhone Photos";
    if (hint) {
      hint.textContent = `Save failed (${err.message}). Use Download MP4 instead.`;
      hint.classList.remove("hidden");
    }
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- Wire Event Listeners ---------------- */

document.addEventListener("DOMContentLoaded", () => {
  loadCuratedSongs();
  loadYoutubeStatus();
  loadLlmStatus();
  refreshJobs();

  $("songSearchBtn").addEventListener("click", () => runSongSearch());
  $("songSearchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runSongSearch();
    }
  });
  $("songSearchInput").addEventListener("input", updateRenderSummary);
  $("audioUploadInput").addEventListener("change", handleAudioUpload);

  $("previewSelectedBtn").addEventListener("click", () => {
    if (state.selectedSong?.preview_url) {
      toggleAudioPreview(state.selectedSong.preview_url, $("previewSelectedBtn"));
    }
  });
  $("clearTrackBtn").addEventListener("click", () => {
    state.selectedSong = null;
    $("selectedTrackBar").classList.add("hidden");
    $("audioPreviewPlayer").pause();
    document.querySelectorAll(".song-card").forEach((el) => el.classList.remove("selected"));
    updateRenderSummary();
  });

  $("tabUrls").addEventListener("click", () => switchSourceMode("urls"));
  $("tabPerson").addEventListener("click", () => switchSourceMode("person"));

  $("urlsTextarea").addEventListener("input", countUrlsInTextarea);
  $("loadPragyaPresetBtn").addEventListener("click", () => {
    $("urlsTextarea").value = PRAGYA_17_URLS;
    countUrlsInTextarea();
  });
  $("clearUrlsBtn").addEventListener("click", () => {
    $("urlsTextarea").value = "";
    countUrlsInTextarea();
  });

  $("discoverBtn").addEventListener("click", runPersonDiscovery);
  $("resetSeenBtn")?.addEventListener("click", resetSeenDiscovery);
  $("personNameInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      runPersonDiscovery();
    }
  });
  $("personNameInput").addEventListener("input", updateRenderSummary);

  $("ytCookiesUpload")?.addEventListener("change", handleYtCookiesUpload);
  $("ytCookiesClearBtn")?.addEventListener("click", handleYtCookiesClear);
  $("llmKeySaveBtn")?.addEventListener("click", handleSaveLlmKey);
  $("llmKeyClearBtn")?.addEventListener("click", handleClearLlmKey);

  // Story caption quick-tap presets & generation
  document.querySelectorAll(".caption-preset-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("sampleCaptionInput").value = btn.dataset.sample || "";
      if (btn.dataset.lang && $("captionLangSelect")) {
        $("captionLangSelect").value = btn.dataset.lang;
      }
      generateStoryPreview(false);
    });
  });
  $("sampleCaptionInput")?.addEventListener("input", () => {
    if ($("sampleCaptionInput").value.trim() && $("enableCaptionsToggle")) {
      $("enableCaptionsToggle").checked = true;
    }
  });
  $("generateCaptionsBtn")?.addEventListener("click", () => generateStoryPreview(false));
  $("regenCaptionsBtn")?.addEventListener("click", () => generateStoryPreview(true));
  $("sampleCaptionInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      generateStoryPreview(false);
    }
  });

  // Reel time limit minute chips
  document.querySelectorAll(".time-preset-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      if ($("timeLimitMinutesInput")) {
        $("timeLimitMinutesInput").value = btn.dataset.mins || "0.5";
      }
      if ($("sampleCaptionInput")?.value.trim() && state.captionStory.length) {
        generateStoryPreview(false);
      }
    });
  });

  $("generateReelBtn").addEventListener("click", submitJob);
  $("savePhotosBtn")?.addEventListener("click", saveActiveReelToPhotos);

  $("detailTabQueue").addEventListener("click", () => switchDetailTab("queue"));
  $("detailTabStoryboard").addEventListener("click", () => switchDetailTab("storyboard"));
  $("detailTabLogs").addEventListener("click", () => switchDetailTab("logs"));
  $("viewStoryboardJumpBtn").addEventListener("click", () => switchDetailTab("storyboard"));

  setMobileView("compose");
  $("mobileNavCompose")?.addEventListener("click", () => setMobileView("compose"));
  $("mobileNavScreening")?.addEventListener("click", () => setMobileView("screening"));
});
