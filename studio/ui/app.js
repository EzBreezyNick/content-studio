// Content Studio UI: talks to the local agent at /api.
const $ = (s) => document.querySelector(s);
const api = async (path, opts = {}) => {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
};
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const gb = (b) => (b / 1e9).toFixed(b > 1e11 ? 0 : 1) + " GB";
const dur = (s) => { if (!s) return ""; s = Math.round(s); const m = Math.floor(s / 60); return `${m}:${String(s % 60).padStart(2, "0")}`; };
const hours = (s) => (s / 3600).toFixed(1) + " h";
const outUrl = (p) => "/api/output?path=" + encodeURIComponent(p);

// ---- navigation ------------------------------------------------------------
function show(view) {
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === "view-" + view));
  document.querySelectorAll(".nav a").forEach((a) => a.classList.toggle("active", a.dataset.view === view));
  ({ dashboard: loadDashboard, library: () => loadLibrary(true), edits: loadProjects, sources: loadSources }[view] || (() => {}))();
}
window.addEventListener("hashchange", () => show(location.hash.slice(1) || "dashboard"));

// ---- background job indicator ---------------------------------------------
let lastRunning = false;
async function pollJob() {
  try {
    const j = await api("/api/job");
    const box = $("#jobBox");
    if (j.running) {
      box.innerHTML = `<b>${esc(j.kind)}…</b><div class="bar"><div style="width:100%;opacity:.5"></div></div>${esc(j.detail)}<br><button id="cancelJob">Cancel</button>`;
      $("#cancelJob").onclick = () => api("/api/job/cancel", { method: "POST" });
    } else if (j.kind) {
      box.innerHTML = j.error ? `<span class="warn">Last ${esc(j.kind)} failed:</span> ${esc(j.error).slice(0, 300)}` : `<span class="ok">Last ${esc(j.kind)} finished.</span>`;
      if (lastRunning) show(location.hash.slice(1) || "dashboard");
    }
    lastRunning = j.running;
    document.querySelectorAll("#demoBtn, #addSrc, .buildBtn, .scanBtn").forEach((b) => (b.disabled = j.running));
  } catch (e) { $("#jobBox").textContent = "Agent not reachable"; }
  setTimeout(pollJob, lastRunning ? 1000 : 3000);
}

// ---- dashboard -------------------------------------------------------------
async function loadDashboard() {
  const s = await api("/api/status");
  const L = s.library;
  $("#stats").innerHTML = [
    [L.total || 0, "files cataloged"], [L.videos || 0, "videos"], [hours(L.seconds || 0), "of footage"],
    [L.cloud_only || 0, "cloud-only (not downloaded)"], [gb(L.bytes || 0), "library size"], [gb(s.disk.free), "free in data folder"],
  ].map(([v, l]) => `<div class="stat"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join("");
  const t = s.tools;
  $("#toolsCard").innerHTML = `<h2>System</h2>
    <div>FFmpeg: ${t.ffmpeg ? `<span class="ok">found</span> <code>${esc(t.ffmpeg)}</code>` : '<span class="warn">not found. Run setup.ps1 again.</span>'}</div>
    <div>Data folder: <code>${esc(s.data_dir)}</code></div><div class="muted">Version ${esc(s.version)}</div>`;
}
$("#demoBtn").onclick = async () => {
  try { await api("/api/demo", { method: "POST" }); lastRunning = true; pollJob(); } catch (e) { alertBox(e.message); }
};
function alertBox(msg) { $("#jobBox").innerHTML = `<span class="warn">${esc(msg)}</span>`; }

// ---- library ---------------------------------------------------------------
let libOffset = 0;
async function loadLibrary(reset) {
  if (reset) { libOffset = 0; $("#grid").innerHTML = ""; }
  const p = new URLSearchParams({ q: $("#q").value, media_type: $("#fType").value, availability: $("#fAvail").value,
    orientation: $("#fOrient").value, sort: $("#fSort").value, limit: 100, offset: libOffset });
  const r = await api("/api/media?" + p);
  $("#libCount").textContent = `${r.total} items`;
  $("#grid").insertAdjacentHTML("beforeend", r.items.map(tile).join(""));
  libOffset += r.items.length;
  $("#more").style.display = libOffset < r.total ? "" : "none";
}
function tile(m) {
  const thumb = m.thumb_path ? `style="background-image:url('/api/media/${m.id}/thumb')"` : "";
  const label = m.availability === "cloud_only" ? "In the cloud" : m.media_type === "image" ? "Photo" : m.probe_error ? "Unreadable" : "";
  const when = (m.recorded_at || "").slice(0, 10) || new Date(m.mtime * 1000).toISOString().slice(0, 10);
  return `<div class="tile" data-id="${m.id}" data-avail="${m.availability}" data-type="${m.media_type}" data-name="${esc(m.filename)}">
    <div class="thumb" ${thumb}>${thumb ? "" : esc(label)}
      ${m.availability === "cloud_only" ? '<span class="badge cloud">☁ cloud only</span>' : ""}
      ${m.camera ? `<span class="badge cam">${esc(m.camera)}</span>` : ""}
      ${m.duration_s ? `<span class="badge dur">${dur(m.duration_s)}</span>` : ""}</div>
    <div class="meta"><div class="name" title="${esc(m.rel_path)}">${esc(m.filename)}</div>
      <div class="muted">${when}${m.width ? ` · ${m.width}×${m.height}` : ""}${m.fps ? ` · ${Math.round(m.fps)}fps` : ""}</div></div></div>`;
}
$("#grid").onclick = (e) => {
  const t = e.target.closest(".tile"); if (!t) return;
  if (t.dataset.avail === "cloud_only") return alertBox("That file is cloud-only. Make it available offline in Dropbox/iCloud to preview it.");
  if (t.dataset.type !== "video") return;
  openPlayer(`/api/media/${t.dataset.id}/file`, t.dataset.name);
};
let qTimer;
$("#q").oninput = () => { clearTimeout(qTimer); qTimer = setTimeout(() => loadLibrary(true), 250); };
["#fType", "#fAvail", "#fOrient", "#fSort"].forEach((s) => ($(s).onchange = () => loadLibrary(true)));
$("#more").onclick = () => loadLibrary(false);

function openPlayer(src, info) { $("#video").src = src; $("#playerInfo").textContent = info || ""; $("#player").classList.remove("hidden"); $("#video").play(); }
$("#closePlayer").onclick = () => { $("#video").pause(); $("#video").removeAttribute("src"); $("#player").classList.add("hidden"); };

// ---- projects --------------------------------------------------------------
async function loadProjects() {
  const ps = await api("/api/projects");
  if (!ps.length) { $("#projects").innerHTML = '<div class="card muted">No edits yet. Run the pipeline demo from the Dashboard.</div>'; return; }
  $("#projects").innerHTML = ps.map((p) => {
    const o = p.outputs;
    const vids = o ? o.renders.map((r) => `<div><div class="muted">${esc(r.format)} · rendered in ${r.seconds}s (${esc(r.encoder)})</div>
      <video controls preload="metadata" src="${outUrl(r.file)}" style="${r.format === "vertical" ? "height:420px" : "height:260px"}"></video></div>`).join("") : "";
    const files = o ? Object.entries(o.project_files).map(([k, v]) => `<div>${esc(k)}: <code>${esc(v)}</code></div>`).join("") : "";
    return `<div class="card"><h2>${esc(p.title)} <span class="pill">v${p.version}</span><span class="pill">${esc(p.stage)}</span>
      ${o ? `<span class="pill">${dur(o.duration_s)}</span>` : ""}</h2>
      <div class="row"><button class="buildBtn" data-id="${p.id}">${o ? "Re-render" : "Render"}</button>
      ${o ? `<button class="openBtn" data-path="${esc(o.folder)}">Open folder</button>` : ""}</div>
      <div class="videos">${vids}</div>
      ${o ? `<div class="files"><b>DaVinci Resolve:</b> File → Import → Timeline, choose the .otio file. Captions: import the .srt into the Media Pool and drag it onto the timeline.${files}</div>` : ""}</div>`;
  }).join("");
}
$("#projects").onclick = async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  try {
    if (b.classList.contains("buildBtn")) { await api(`/api/projects/${b.dataset.id}/build`, { method: "POST" }); lastRunning = true; pollJob(); }
    if (b.classList.contains("openBtn")) await api("/api/open-folder?path=" + encodeURIComponent(b.dataset.path), { method: "POST" });
  } catch (err) { alertBox(err.message); }
};

// ---- sources ---------------------------------------------------------------
async function loadSources() {
  const ss = await api("/api/sources");
  $("#srcTable").innerHTML = `<tr><th>Name</th><th>Folder</th><th>Type</th><th>Files</th><th>Cloud only</th><th>Cloud AI</th><th>Last scan</th><th></th></tr>` +
    (ss.length ? ss.map((s) => `<tr><td>${esc(s.label)}</td><td><code>${esc(s.path)}</code></td><td>${esc(s.kind)}</td><td>${s.files || 0}</td>
      <td>${s.cloud_only || 0}</td><td>${s.allow_cloud_ai ? "allowed" : '<span class="warn">blocked</span>'}</td><td>${esc(s.last_scan || "never")}</td>
      <td><button class="scanBtn" data-id="${s.id}">Rescan</button></td></tr>`).join("") : `<tr><td colspan="8" class="muted">No sources yet.</td></tr>`);
  const d = await api("/api/duplicates");
  $("#dups").innerHTML = d.length ? d.map((g) => `<div style="margin-bottom:8px">${g.count} copies · ${gb(g.bytes)}<br>${g.paths.map((p) => `<code>${esc(p)}</code>`).join("<br>")}</div>`).join("")
    : "None found yet.";
}
$("#srcTable").onclick = async (e) => {
  const b = e.target.closest(".scanBtn"); if (!b) return;
  try { await api(`/api/sources/${b.dataset.id}/scan`, { method: "POST" }); lastRunning = true; pollJob(); } catch (err) { alertBox(err.message); }
};
$("#addSrc").onclick = async () => {
  const path = $("#srcPath").value.trim().replace(/^"|"$/g, "");
  if (!path) return;
  try {
    const { id } = await api("/api/sources", { method: "POST", body: JSON.stringify({ path, label: $("#srcLabel").value || null, allow_cloud_ai: !$("#srcNoAI").checked }) });
    await api(`/api/sources/${id}/scan`, { method: "POST" });
    $("#srcMsg").textContent = "Scanning… you can keep browsing."; $("#srcPath").value = ""; lastRunning = true; pollJob(); loadSources();
  } catch (err) { $("#srcMsg").textContent = err.message; }
};

show(location.hash.slice(1) || "dashboard");
pollJob();
