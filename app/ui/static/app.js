/* AfroPlay Clipper: the interface. No libraries, nothing loaded from the internet. */
"use strict";

const view = document.getElementById("view");
let timers = [];
const later = (fn, ms) => { const t = setInterval(fn, ms); timers.push(t); return t; };
let cleanups = [];
const onCleanup = fn => cleanups.push(fn);
const stopTimers = () => { timers.forEach(clearInterval); timers = []; cleanups.forEach(f => f()); cleanups = []; };

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const mmss = s => { s = Math.max(0, Math.round(s || 0)); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(x).padStart(2, "0"); };
const ago = ts => {
  const d = (Date.now() / 1000 - ts);
  if (d < 90) return "just now"; if (d < 3600) return Math.round(d / 60) + " min ago";
  if (d < 86400) return Math.round(d / 3600) + " h ago";
  return new Date(ts * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
};
const IS_MAC = /Mac/.test(navigator.platform), BIN = IS_MAC ? "Trash" : "Recycle Bin";
/* fonts that only come with Windows, and what the Mac version uses instead (same list as src/mac.py) */
const MAC_FONTS = { "Segoe UI Black": "Arial Black", "Segoe UI": "Helvetica Neue", "Bahnschrift": "DIN Alternate", "Consolas": "Menlo" };
const fontHere = f => IS_MAC ? MAC_FONTS[f] || f : f;
const STATUS = { queued: "Waiting", running: "Working", done: "Finished", failed: "Stopped", cancelled: "Cancelled",
  interrupted: "Interrupted", imported: "Finished" };

function toast(msg, kind) {
  const t = document.createElement("div");
  t.className = "toast" + (kind ? " " + kind : ""); t.textContent = msg;
  document.getElementById("toasts").append(t);
  setTimeout(() => t.remove(), 7000);
}

async function api(path, opts = {}) {
  let r;
  opts.headers = { "X-Clipper": "1", ...(opts.headers || {}) };
  try { r = await fetch(path, opts); } catch { throw new Error("The app isn't responding. Is the Clipper window still open?"); }
  if (!r.ok) {
    let m = r.statusText;
    try { m = (await r.json()).detail || m; } catch { /* keep status text */ }
    throw new Error(m);
  }
  return r.json();
}
/* A send runs in the background on the server. This starts it and fills a progress bar until it ends. */
async function sendWithBar(url, body, out) {
  out.innerHTML = `<div class="sendbar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
    <div class="bar"><span></span></div><p class="muted sendmsg">Starting…</p></div>`;
  const bar = out.querySelector(".bar > span"), msg = out.querySelector(".sendmsg"), box = out.firstElementChild;
  const { job } = await post(url, body);
  for (;;) {
    await new Promise(r => setTimeout(r, 350));
    const j = await api("/api/publishing/jobs/" + job);
    const pct = Math.round((j.frac || 0) * 100);
    bar.style.width = Math.max(pct, 3) + "%"; box.setAttribute("aria-valuenow", pct); msg.textContent = `${j.msg} · ${pct}%`;
    if (j.state === "done") { out.innerHTML = ""; return j.result; }
    if (j.state === "error") { out.innerHTML = ""; throw new Error(j.error); }
  }
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

/* ------------------------------------------------------------------ routing */
const routes = [
  [/^#\/new$/, () => viewNew(), "new"],
  [/^#\/episodes$/, () => viewEpisodes(), "episodes"],
  [/^#\/models$/, () => viewModels(), "models"],
  [/^#\/welcome$/, () => viewWelcome(), "welcome"],
  [/^#\/feedback$/, () => viewFeedback(), "feedback"],
  [/^#\/styles$/, () => viewStyles(), "styles"],
  [/^#\/style\/(new|draft|[a-z0-9-]+)$/, m => viewStyle(m[1]), "styles"],
  [/^#\/music$/, () => viewMusic(), "music"],
  [/^#\/publishing$/, () => viewPublishing(), "publishing"],
  [/^#\/job\/(.+)$/, m => viewJob(decodeURIComponent(m[1])), "episodes"],
  [/^#\/episode\/(.+)$/, m => viewEpisode(decodeURIComponent(m[1])), "episodes"],
];
function route() {
  stopTimers();
  const hash = location.hash || "#/new";
  for (const [re, fn, nav] of routes) {
    const m = hash.match(re);
    if (!m) continue;
    document.querySelectorAll("[data-nav]").forEach(a => { if (a.dataset.nav === nav) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current"); });
    window.scrollTo(0, 0);
    Promise.resolve(fn(m)).catch(e => { view.innerHTML = `<div class="notice err"><strong>Couldn't open this page.</strong><pre>${esc(e.message)}</pre></div>`; });
    return;
  }
  location.hash = "#/new";
}
addEventListener("hashchange", route);

/* ------------------------------------------------------------------ sidebar: what is running */
async function refreshRun() {
  try {
    const eps = await api("/api/episodes");
    const live = eps.filter(e => e.status === "running" || e.status === "queued");
    const el = document.getElementById("runstate");
    if (!live.length) { el.innerHTML = ""; return; }
    const first = live.find(e => e.status === "running") || live[0];
    let pct = "";
    if (first.status === "running") { try { pct = (await api("/api/jobs/" + encodeURIComponent(first.id))).percent + "%"; } catch { /* ignore */ } }
    el.innerHTML = `<a class="run-chip" href="#/job/${encodeURIComponent(first.id)}"><strong>${esc(first.title)}</strong>
      <small>${first.status === "running" ? "Working " + pct : "Waiting"}${live.length > 1 ? " · " + (live.length - 1) + " more in line" : ""}</small></a>`;
  } catch { /* the app may be restarting */ }
}
refreshRun(); setInterval(refreshRun, 4000);

/* ------------------------------------------------------------------ offline / online switch */
let SETTINGS = null;
function renderMode() {
  const el = document.getElementById("modeswitch");
  if (!el || !SETTINGS) return;
  const s = SETTINGS;
  el.innerHTML = `<div class="seg" role="group" aria-label="Where the language model runs">
      <button type="button" data-m="offline" aria-pressed="${s.mode === "offline"}">Offline</button>
      <button type="button" data-m="online" aria-pressed="${s.mode === "online"}">Online</button></div>
    <p class="seg-note">${esc(s.label)}</p>`;
  el.querySelectorAll("button").forEach(b => b.onclick = () => setMode(b.dataset.m));
}
async function loadSettings() { try { SETTINGS = await api("/api/settings"); renderMode(); } catch { /* app restarting */ } }
async function setMode(m) {
  if (SETTINGS && m === SETTINGS.mode) return;
  if (m === "online" && SETTINGS && !SETTINGS.online_ready) {
    toast("Online needs a model and its key first. Choose one on this page.");
    location.hash = "#/models";
    return;
  }
  try { SETTINGS = await post("/api/settings/mode", { mode: m }); renderMode(); window.dispatchEvent(new Event("modechange")); }
  catch (e) { toast(e.message); }
}
async function refreshModelsBadge() {
  try {
    const v = await api("/api/models");
    const a = document.querySelector('[data-nav="models"]');
    const label = a.querySelector("span:not(.badge-new)");
    a.querySelectorAll(".badge-new").forEach(x => x.remove());
    if (v.counts.new && label) label.insertAdjacentHTML("afterend", ` <span class="badge-new">${v.counts.new} new</span>`);
  } catch { /* ignore */ }
}
loadSettings(); refreshModelsBadge(); setInterval(refreshModelsBadge, 60000);

/* Shows "Restart needed" when the app's code on disk is newer than the copy that is running. */
async function checkVersion() {
  try {
    const v = await api("/api/version");
    document.getElementById("stale").hidden = !v.restart_needed;
    document.getElementById("stale-busy").hidden = !v.busy;
  } catch { /* the app isn't answering: the other screens already say so */ }
}
/* Public test version: days left and the Feedback button. The owner's copy never shows this. */
let EDITION = { public: false };
async function checkEdition() {
  try { EDITION = await api("/api/edition"); } catch { return; }
  const box = document.getElementById("testbox");
  box.hidden = !EDITION.public;
  if (!EDITION.public) return;
  box.classList.toggle("over", EDITION.over);
  box.innerHTML = `<strong>${EDITION.over ? "Your test is over" : `Free test: ${EDITION.left} ${EDITION.left === 1 ? "day" : "days"} left`}</strong>
    <p>${EDITION.over ? "Your clips are still here." : "Tell us what works and what doesn't."}</p><a class="btn small" href="#/feedback">Give feedback</a>
    ${EDITION.updates ? `<p class="ver">Version ${esc(EDITION.version)} · <button type="button" class="linkbtn" id="upcheck">Check for updates</button></p>` : ""}`;
  const b = document.getElementById("upcheck");
  if (b) b.onclick = async () => {
    b.disabled = true; b.textContent = "Checking…";
    const u = await checkUpdate(true);
    b.disabled = false; b.textContent = "Check for updates";
    if (u && !u.available) toast(u.error || "You have the newest version.", u.error ? "" : "ok");
  };
}
checkEdition().then(() => { if (EDITION.public && !EDITION.setup_done && !location.hash.startsWith("#/welcome")) location.hash = "#/welcome"; });
setInterval(checkEdition, 600000);
/* One-click updates (public version). The bar shows only when a newer, signed version is waiting. */
let updateHidden = false, updating = false;
async function checkUpdate(force) {
  if (updating) return null;
  let u;
  try { u = force ? await post("/api/update/check") : await api("/api/update"); } catch (e) { if (force) toast(e.message); return null; }
  if (!u.on) return u;
  if (u.result && u.result.phase === "done") toast(`Updated to version ${u.result.version}.`, "ok");
  if (u.result && u.result.phase === "failed") toast(`The update didn't work, so you're still on version ${u.version}. Your clips and settings are unchanged.`);
  if (force) updateHidden = false;
  const bar = document.getElementById("updatebar");
  bar.hidden = !u.available || updateHidden;
  if (u.available && !updateHidden) {
    bar.innerHTML = `<div><strong>Version ${esc(u.available.version)} is ready</strong>${u.available.notes.length ? `<ul>${u.available.notes.map(n => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}
      <p class="muted">${u.available.libraries ? "Takes a few minutes, because it also downloads new parts." : "Takes less than a minute."} Your clips, settings and keys stay.</p></div>
      <div class="ub-act"><button class="btn primary" id="ubgo">Update now</button><button class="btn" id="ublater">Later</button></div>`;
    document.getElementById("ublater").onclick = () => { updateHidden = true; bar.hidden = true; };
    document.getElementById("ubgo").onclick = () => runUpdate(u.version);
  }
  if (u.checking) setTimeout(checkUpdate, 3000);
  return u;
}
async function runUpdate(from) {
  try { await post("/api/update/install"); } catch (e) { toast(e.message); return; }
  updating = true;
  const d = document.createElement("dialog");
  d.className = "updating"; d.setAttribute("aria-label", "Updating");
  d.innerHTML = `<h2>Updating</h2><p id="upmsg" aria-live="polite">Downloading the new version…</p><div class="bar"><span id="upbar" style="width:3%"></span></div>
    <p class="muted">Keep this window open. It comes back by itself.</p>`;
  d.addEventListener("cancel", e => e.preventDefault());
  document.body.append(d); d.showModal();
  const msg = d.querySelector("#upmsg"), bar = d.querySelector("#upbar"), t0 = Date.now();
  let away = false;
  for (;;) {
    await new Promise(r => setTimeout(r, 700));
    let u = null;
    try { u = await api("/api/update"); } catch { /* closed while the files are swapped */ }
    if (!u) {
      away = true; msg.textContent = "Installing and starting again…"; bar.style.width = "85%";
      if (Date.now() - t0 > 15 * 60000) { msg.textContent = "This is taking too long. Close this window and open AfroPlay Clipper again."; return; }
      continue;
    }
    if (away || u.version !== from) { if (u.result) sessionStorage.setItem("updateResult", JSON.stringify(u.result)); location.reload(); return; }
    if (u.stage === "idle") { updating = false; d.close(); d.remove(); toast(u.error || "The update couldn't be installed. Nothing was changed."); return; }
    if (u.stage === "downloading") bar.style.width = Math.max(3, Math.round(u.frac * 60)) + "%";
    else { msg.textContent = "Installing and starting again…"; bar.style.width = "75%"; }
  }
}
try {                                        // the page was reloaded by an update: say how it went
  const r = JSON.parse(sessionStorage.getItem("updateResult") || "null"); sessionStorage.removeItem("updateResult");
  if (r && r.phase === "done") toast(`Updated to version ${r.version}.`, "ok");
  if (r && r.phase === "failed") toast("The update didn't work, so the version you had is back. Your clips and settings are unchanged.");
} catch { /* nothing to say */ }
checkUpdate(); setInterval(checkUpdate, 1800000);
checkVersion(); setInterval(checkVersion, 20000); window.addEventListener("hashchange", checkVersion);

/* ------------------------------------------------------------------ new episode */
function upload(file, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("PUT", "/api/upload?name=" + encodeURIComponent(file.name));
    x.setRequestHeader("X-Clipper", "1");
    x.upload.onprogress = e => e.lengthComputable && onProgress(e.loaded / e.total);
    x.onload = () => {
      let j = {}; try { j = JSON.parse(x.responseText); } catch { /* ignore */ }
      x.status < 300 ? resolve(j.path) : reject(new Error(j.detail || "The upload failed."));
    };
    x.onerror = () => reject(new Error("The upload failed."));
    x.send(file);
  });
}

async function viewNew() {
  view.innerHTML = `
  <header class="page-h"><h1>New video</h1>
    <p class="lead">Choose a video and a Style. The app finds the best moments, cuts and captions them, and writes the posts. The video stays on this computer.</p></header>
  <div class="cols">
    <form id="f" class="stack" novalidate>
      <section class="card"><h2><span class="n">1</span> Video</h2>
        <div class="drop" id="drop" tabindex="0" role="button" aria-label="Drop a video here or press Enter to choose one">
          <p><strong>Drop the video here</strong></p><p class="muted">or</p>
          <button type="button" class="btn" id="pick">Choose a file…</button>
        </div>
        <div class="bar" id="upbar" hidden><span></span></div>
        <label class="field"><span>…or paste the file's full path</span>
          <input id="path" type="text" placeholder="${IS_MAC ? "/Users/you/Movies/episode.mp4" : "C:\\Users\\you\\Videos\\episode.mp4"}" autocomplete="off" spellcheck="false"></label>
        <div class="info" id="info" hidden></div>
      </section>
      <section class="card"><h2><span class="n">2</span> Style</h2>
        <div class="stylepick" id="spick" role="radiogroup" aria-label="Style"><p class="muted">Loading…</p></div>
        <p class="muted" style="margin-top:10px;font-size:13px">A Style decides what to look for, how the captions look and how the posts sound. <a href="#/styles">Make your own</a></p>
      </section>
      <section class="card"><h2><span class="n">3</span> <span id="who-h">Who is in it</span></h2>
        <div class="grid2">
          <label class="field" style="margin-top:0"><span>Name</span><input id="guest" type="text" placeholder="As it should appear" autocomplete="off"></label>
          <label class="field" style="margin-top:0"><span>Title</span><input id="gtitle" type="text" placeholder="Exact job title" autocomplete="off"></label>
        </div>
        <div id="sidebox" hidden><p class="field-l" id="side-l">If two people are on screen, where is this person?</p>
          <div class="seg sidepick" role="group" aria-labelledby="side-l"><button type="button" data-side="left" aria-pressed="false">On the left</button><button type="button" data-side="right" aria-pressed="false">On the right</button></div>
          <p class="muted" id="side-n" style="margin-top:8px;font-size:13px"></p></div>
        <p class="muted" style="margin-top:10px;font-size:13px">Used for the name tag on screen and in the posts. Leave empty and the guest is not named. Check the spelling: it is copied exactly.</p>
        <div id="tagbox"><h3 class="subh">Tag in the posts (optional)</h3>
        <div class="grid2">
          <label class="field" style="margin-top:0" data-tagx><span data-who="X"></span><input id="tg-guest-x" type="text" placeholder="@handle" autocomplete="off" spellcheck="false"></label>
          <label class="field" style="margin-top:0" data-tagli><span data-who="LinkedIn"></span><input id="tg-guest-li" type="text" placeholder="Name as on LinkedIn" autocomplete="off"></label>
          <label class="field" style="margin-top:0" data-tagx><span data-proj="X"></span><input id="tg-proj-x" type="text" placeholder="@project" autocomplete="off" spellcheck="false"></label>
          <label class="field" style="margin-top:0" data-tagli><span data-proj="LinkedIn"></span><input id="tg-proj-li" type="text" placeholder="Project or company page name" autocomplete="off"></label>
        </div>
        <p class="muted" style="margin-top:10px;font-size:13px">Written at the end of those posts. Leave a box empty to tag nobody there.</p></div>
      </section>
      <details class="card"><summary>More options</summary>
        <label class="field" style="margin-top:0"><span>Episode name</span><input id="title" type="text" placeholder="Defaults to the file name" autocomplete="off"></label>
        <div class="grid2">
          <label class="field"><span>Most clips to make</span><input id="clips" type="number" min="1" max="30"></label>
        </div>
        <label class="check"><input type="checkbox" id="fv" checked><span>Vertical video<small>1080×1920 for TikTok and Instagram</small></span></label>
        <label class="check"><input type="checkbox" id="fl" checked><span>Landscape video<small>1920×1080 for X and LinkedIn</small></span></label>
        <label class="check"><input type="checkbox" id="burned"><span>The video already has captions at the bottom<small>Cuts them off so ours don't stack on top</small></span></label>
        <label class="check"><input type="checkbox" id="nocap"><span>No captions at all</span></label>
      </details>
      <p class="muted rights">Clipping someone else's video? Check that they allow it. Platforms can remove reposted clips or stop them earning.</p>
      <div class="actions"><button class="btn primary" id="go" disabled>Start</button><span class="muted" id="hint">Choose a video to begin.</span><p class="muted sends" id="sends" hidden></p></div>
    </form>
    <aside class="card" aria-label="System check"><h2>System check</h2><div id="check" class="muted">Checking…</div></aside>
  </div>`;
  const $ = id => document.getElementById(id);
  let source = null, health = null, style = null;

  /* Style choice: remembered from last time, else the default */
  api("/api/styles").then(d => {
    let last = ""; try { last = localStorage.getItem("laststyle") || ""; } catch { /* nothing remembered */ }
    const start = d.styles.find(s => s.id === last) || d.styles.find(s => s.id === d.default) || d.styles[0];
    $("spick").innerHTML = d.styles.map(s => `<label class="sopt"><input type="radio" name="style" value="${esc(s.id)}" ${s === start ? "checked" : ""}>
      ${captionSample(s.look)}<strong>${esc(s.name)}</strong><small>${esc(s.description)}</small></label>`).join("");
    const pick = id => {
      style = d.styles.find(s => s.id === id);
      const on = p => style.platforms.includes(p);
      document.querySelectorAll("[data-who]").forEach(e => { e.textContent = `${style.person_label} on ${e.dataset.who}`; });
      document.querySelectorAll("[data-proj]").forEach(e => { e.textContent = `${style.project_label} on ${e.dataset.proj}`; });
      document.querySelectorAll("[data-tagx]").forEach(e => { e.hidden = !on("x"); if (e.hidden) e.querySelector("input").value = ""; });
      document.querySelectorAll("[data-tagli]").forEach(e => { e.hidden = !on("linkedin"); if (e.hidden) e.querySelector("input").value = ""; });
      $("tagbox").hidden = !on("x") && !on("linkedin");
      $("clips").placeholder = style.content.max_clips;
      try { localStorage.setItem("laststyle", id); } catch { /* not remembered */ }
    };
    $("spick").querySelectorAll("input").forEach(i => i.onchange = () => pick(i.value));
    pick(start.id);
  }).catch(e => { $("spick").innerHTML = `<div class="notice err">${esc(e.message)}</div>`; });

  const updateGo = () => {
    const ok = source && health && !EDITION.over && health.ffmpeg && health.llm.ok && ($("fv").checked || $("fl").checked);
    $("go").disabled = !ok;
    $("go").textContent = health && health.running ? "Add to queue" : "Start";
    $("hint").textContent = EDITION.over ? "Your free test is over, so new clips can't be made." : !source ? "Choose a video to begin."
      : !health ? "Checking this computer…"
      : !health.llm.ok ? "The language model isn't running yet. See the system check."
      : !health.ffmpeg ? "FFmpeg is missing. See the system check."
      : !($("fv").checked || $("fl").checked) ? "Pick at least one video format."
      : health.running ? "Another episode is being worked on. This one waits for its turn." : "";
  };

  async function setSource(path) {
    path = (path || "").trim().replace(/^"|"$/g, "");
    if (!path) return;
    try {
      const i = await api("/api/probe?path=" + encodeURIComponent(path));
      source = i.path; $("path").value = i.path;
      $("info").hidden = false;
      $("info").innerHTML = `<strong>${esc(i.name)}</strong><span>${mmss(i.duration)} long</span><span>${i.width}×${i.height}</span><span>${i.size_mb.toLocaleString()} MB</span>` +
        (i.audio ? "" : `<span style="color:var(--err)">No audio found</span>`);
      if (!$("title").value) $("title").placeholder = i.name.replace(/\.[^.]+$/, "");
    } catch (e) { source = null; $("info").hidden = true; toast(e.message); }
    updateGo();
  }

  $("pick").onclick = async () => {
    $("pick").disabled = true; $("pick").textContent = "Waiting for the file window…";
    try { const r = await post("/api/pick-file"); if (r.path) await setSource(r.path); }
    catch (e) { toast(e.message); }
    $("pick").disabled = false; $("pick").textContent = "Choose a file…";
  };
  $("drop").onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("pick").click(); } };
  $("path").onchange = () => setSource($("path").value);
  $("path").onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); setSource($("path").value); } };
  ["dragenter", "dragover"].forEach(ev => $("drop").addEventListener(ev, e => { e.preventDefault(); $("drop").classList.add("over"); }));
  ["dragleave", "drop"].forEach(ev => $("drop").addEventListener(ev, e => { e.preventDefault(); $("drop").classList.remove("over"); }));
  $("drop").addEventListener("drop", async e => {
    const f = e.dataTransfer.files[0]; if (!f) return;
    $("upbar").hidden = false;
    try {
      const p = await upload(f, r => { $("upbar").firstElementChild.style.width = Math.round(r * 100) + "%"; $("hint").textContent = "Copying the video… " + Math.round(r * 100) + "%"; });
      await setSource(p);
    } catch (err) { toast(err.message); }
    $("upbar").hidden = true; updateGo();
  });
  ["fv", "fl"].forEach(id => $(id).onchange = updateGo);

  let side = "";
  const drawSide = () => {
    $("sidebox").hidden = !$("guest").value.trim();
    view.querySelectorAll("[data-side]").forEach(b => b.setAttribute("aria-pressed", b.dataset.side === side));
    $("side-n").textContent = side ? "The name tag shows only while this person is on screen." : "Until you pick a side, videos with two people get no name tag. With one person it always shows.";
  };
  view.querySelectorAll("[data-side]").forEach(b => b.onclick = () => { side = side === b.dataset.side ? "" : b.dataset.side; drawSide(); });
  $("guest").addEventListener("input", drawSide); drawSide();

  $("f").onsubmit = async e => {
    e.preventDefault();
    if ($("go").disabled) return;
    $("go").disabled = true;
    try {
      const tags = { guest_x: $("tg-guest-x").value, guest_linkedin: $("tg-guest-li").value,
        project_x: $("tg-proj-x").value, project_linkedin: $("tg-proj-li").value };
      const j = await post("/api/jobs", {
        tags, style: style && style.id, video: source, title: $("title").value, guest: $("guest").value, guest_title: $("gtitle").value, guest_side: side,
        max_clips: $("clips").value, crop_bottom: $("burned").checked ? 0.17 : 0, no_captions: $("nocap").checked,
        formats: [$("fv").checked && "vertical", $("fl").checked && "landscape"].filter(Boolean),
      });
      location.hash = "#/job/" + encodeURIComponent(j.id);
    } catch (err) { toast(err.message); updateGo(); }
  };

  const draw = h => {
    $("sends").hidden = !h.llm.ok;
    $("sends").innerHTML = h.mode === "online"
      ? `Start sends the transcript, any names and X tags above and your Style's instructions to <strong>${esc(h.provider || "the AI service you chose")}</strong>. Your video and its sound are not sent to it. <a href="#/models">More about this</a>`
      : `The AI model runs on this computer, so nothing from this video is sent to an AI service.`;
    const row = (cls, sym, text, sub) => `<li class="${cls}"><span class="s" aria-hidden="true">${sym}</span><span>${text}${sub ? `<small>${sub}</small>` : ""}</span></li>`;
    $("check").classList.remove("muted");
    $("check").innerHTML = `<ul class="checks">` +
      row(h.ffmpeg ? "ok" : "bad", h.ffmpeg ? "✓" : "✕", "FFmpeg (video tools)", h.ffmpeg ? "" : "Not found. Install it, then reopen the app.") +
      (h.mode === "online"
        ? (h.llm.ok ? row("ok", "✓", "Online model: " + esc(h.model.replace(/^Online: /, "")), "Your text goes to this service, not your video or its sound.")
          : row("bad", "✕", "Online model isn't ready", `${esc(h.llm.error || "")} <a href="#/models">Open Models</a>`))
        : (h.llm.ok ? row("ok", "✓", "Offline model ready", esc(h.model.replace(/^Offline: /, "")) + ". The transcript stays on this computer.")
          : row("bad", "✕", "Language model not running", "Open Ollama from the Start menu, wait a few seconds, then check again."))) +
      (h.gpu ? row(h.gpu.free_gb >= 9 ? "ok" : "meh", h.gpu.free_gb >= 9 ? "✓" : "!", esc(h.gpu.name),
          `${h.gpu.free_gb} of ${h.gpu.total_gb} GB free` + (h.gpu.free_gb < 9 ? ". Close other apps that use the graphics card." : ""))
        : row(h.light ? "ok" : "meh", h.light ? "✓" : "!", "No NVIDIA graphics card", h.light ? "Lighter PC mode is on." : `Turn on <a href="#/models">Lighter PC</a> so it can cope.`)) +
      (h.light && h.gpu ? row("ok", "✓", "Lighter PC mode is on", "Smaller speech model, no generated pictures.") : "") +
      row(h.disk_free_gb >= 20 ? "ok" : "meh", h.disk_free_gb >= 20 ? "✓" : "!", `${h.disk_free_gb} GB free disk space`) +
      row("ok", "✓", "Music", h.music ? `Made for each clip, or your ${h.music} tracks` : "Made for each clip") +
      `</ul><div class="actions"><button type="button" class="btn" id="recheck">Check again</button></div>`;
    $("recheck").onclick = check;
  };
  async function check() {
    try { health = await api("/api/health"); if (!$("check")) return; draw(health); } catch (e) { if (!$("check")) return; $("check").textContent = e.message; }
    updateGo();
  }
  check();
  const again = () => { $("check").textContent = "Checking…"; check(); };
  window.addEventListener("modechange", again);               // the switch in the sidebar changed
  onCleanup(() => window.removeEventListener("modechange", again));
}

/* ------------------------------------------------------------------ styles: the look, what to look for, the voice */
/* One caption drawn the way the video draws it, with fonts that come with the computer, so it matches. */
function captionSample(l, words = ["this", "is", "crazy"], big = false) {
  const n = Math.min(words.length, Math.max(1, l.words_per_line)), show = words.slice(0, n), hot = Math.min(1, n - 1);
  const px = (big ? 30 : 17) * ({ small: .8, medium: 1, large: 1.25 }[l.caption_size] || 1);
  const box = l.caption_style === "box" ? `background:${l.dark};padding:.12em .4em;border-radius:.12em;` : `-webkit-text-stroke:${(px / 6).toFixed(1)}px ${l.dark};paint-order:stroke fill;`;
  return `<span class="capsample" aria-hidden="true"><span style="font-family:'${esc(fontHere(l.font))}',sans-serif;font-weight:700;font-size:${px}px;color:${l.text};${box}${l.uppercase ? "text-transform:uppercase;" : ""}">` +
    show.map((w, i) => `<span style="${l.word_highlight && i === hot ? `color:${l.accent}` : ""}">${esc(w)}</span>`).join(" ") + `</span></span>`;
}
let STYLE_DRAFT = null;                         // a Style the model filled in, waiting to be reviewed

async function viewStyles() {
  let d = await api("/api/styles");
  view.innerHTML = `
  <header class="page-h"><h1>Styles</h1>
    <p class="lead">A Style is a recipe for clips: what to look for, how the captions look and how the posts sound. Use a ready-made one, or make it yours.</p></header>
  <section class="card describe"><h2>Describe the clips you want</h2>
    <p class="muted">Say it in your own words. The app fills in a Style, and you check it before saving.</p>
    <form id="dform"><label class="sr" for="dtext">Describe your Style</label>
      <textarea id="dtext" rows="2" maxlength="600" placeholder="Funny gaming moments and rage, big yellow captions, 15 to 30 seconds, for TikTok and YouTube"></textarea>
      <div class="actions" style="margin-top:12px"><button class="btn primary" id="dgo">Fill it in for me</button><a class="btn" href="#/style/new">Start from blank</a>
        <button type="button" class="btn" id="dimp">Add from a file</button><input type="file" id="dfile" accept=".json,application/json" hidden></div></form>
    <div id="dmsg" role="status"></div></section>
  <div id="slists"></div>`;
  const $ = id => document.getElementById(id);
  const PN = { tiktok: "TikTok", instagram: "Instagram", x: "X", linkedin: "LinkedIn", youtube: "YouTube" };
  function draw() {
    const card = s => `<article class="card stylecard">
      <div class="stage">${captionSample(s.look, ["wait", "what", "happened"], true)}</div>
      <div class="sc-b"><h3>${esc(s.name)} ${s.id === d.default ? `<span class="chip ok">Default</span>` : ""}</h3>
        <p class="muted">${esc(s.description)}</p>
        <p class="chips"><span class="chip">${s.content.min_len} to ${s.content.max_len} s</span>${s.platforms.map(p => `<span class="chip">${PN[p]}</span>`).join("")}${s.content.loud_moments ? `<span class="chip">Loud moments</span>` : ""}</p>
        <div class="actions" style="margin-top:12px">
          ${s.builtin ? (s.locked_wording ? "" : `<a class="btn small" href="#/style/${s.id}">Copy and edit</a>`) : `<a class="btn small" href="#/style/${s.id}">Edit</a><button type="button" class="btn small" data-share="${s.id}">Save as a file</button>`}
          ${s.id === d.default ? "" : `<button type="button" class="btn small" data-def="${s.id}">Make default</button>`}
          ${s.builtin ? "" : `<button type="button" class="btn small danger" data-del="${s.id}">Delete</button>`}</div></div></article>`;
    const mine = d.styles.filter(s => !s.builtin), ready = d.styles.filter(s => s.builtin);
    $("slists").innerHTML = (mine.length ? `<h2 class="sec">Yours</h2><div class="stylegrid">${mine.map(card).join("")}</div>` : "") +
      `<h2 class="sec">Ready-made</h2><div class="stylegrid">${ready.map(card).join("")}</div>`;
    document.querySelectorAll("[data-def]").forEach(b => b.onclick = async () => { try { d = await post("/api/styles/default", { id: b.dataset.def }); draw(); toast("Default Style changed.", "ok"); } catch (e) { toast(e.message); } });
    document.querySelectorAll("[data-del]").forEach(b => b.onclick = async () => {
      const s = d.styles.find(x => x.id === b.dataset.del);
      if (!confirm(`Delete the Style "${s.name}"? Clips already made with it are not affected.`)) return;
      try { d = await api("/api/styles/" + s.id, { method: "DELETE" }); draw(); } catch (e) { toast(e.message); }
    });
    document.querySelectorAll("[data-share]").forEach(b => b.onclick = () => {
      const { id, builtin, person_label, project_label, locked_wording, ...s } = d.styles.find(x => x.id === b.dataset.share);
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([JSON.stringify(s, null, 1)], { type: "application/json" }));
      a.download = s.name.replace(/[^\w -]+/g, "").trim().replace(/\s+/g, "-").toLowerCase() + ".style.json"; a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 5000);
    });
  }
  $("dform").onsubmit = async e => {
    e.preventDefault();
    const text = $("dtext").value.trim(); if (text.length < 5) { toast("Describe what you want in a sentence or two."); return; }
    $("dgo").disabled = true; $("dgo").textContent = "Thinking…"; $("dmsg").innerHTML = `<p class="muted" style="margin-top:12px">The language model is filling it in. This can take a minute.</p>`;
    try { STYLE_DRAFT = (await post("/api/styles/draft", { text })).style; location.hash = "#/style/draft"; }
    catch (err) { if ($("dmsg")) { $("dmsg").innerHTML = `<div class="notice err">${esc(err.message)}</div>`; $("dgo").disabled = false; $("dgo").textContent = "Fill it in for me"; } }
  };
  $("dimp").onclick = () => $("dfile").click();
  $("dfile").onchange = async () => {
    const f = $("dfile").files[0]; if (!f) return;
    try {
      if (f.size > 100000) throw new Error("That file is too big to be a Style.");
      let j; try { j = JSON.parse(await f.text()); } catch { throw new Error("That isn't a Style file."); }
      if (!j || typeof j.look !== "object") throw new Error("That isn't a Style file.");
      STYLE_DRAFT = (await post("/api/styles/check", { style: j })).style; location.hash = "#/style/draft";       // reviewed in the editor before it is saved
    } catch (e) { toast(e.message); }
    $("dfile").value = "";
  };
  draw();
}

async function viewStyle(id) {
  const d = await api("/api/styles");
  const found = d.styles.find(s => s.id === id);
  if (id === "draft" && !STYLE_DRAFT) { location.hash = "#/styles"; return; }
  if (!["new", "draft"].includes(id) && !found) { location.hash = "#/styles"; return; }
  const src = id === "draft" ? STYLE_DRAFT : found || d.blank, B = d.blank;
  const s = { ...B, ...src, look: { ...B.look, ...src.look }, content: { ...B.content, ...src.content }, voice: { ...B.voice, ...src.voice } };
  const mine = found && !found.builtin;
  if (found && found.builtin) s.name = "My " + found.name.toLowerCase();
  if (id === "new") s.name = "";
  const f = (path, label, extra = "", hint = "") => { const [a, k] = path.split("."); return `<label class="field"><span>${label}</span><input type="text" data-f="${path}" value="${esc(k ? s[a][k] : s[a])}" ${extra}>${hint ? `<small>${hint}</small>` : ""}</label>`; };
  const area = (path, label, rows, ph) => { const [a, k] = path.split("."); return `<label class="field"><span>${label}</span><textarea rows="${rows}" data-f="${path}" placeholder="${esc(ph)}">${esc(s[a][k])}</textarea></label>`; };
  const num = (path, label, lo, hi) => { const [a, k] = path.split("."); return `<label class="field"><span>${label}</span><input type="number" min="${lo}" max="${hi}" data-n="${path}" value="${s[a][k]}"></label>`; };
  const seg = (path, opts) => { const [a, k] = path.split("."); return `<div class="seg" role="group" style="grid-template-columns:repeat(${opts.length},1fr)" data-seg="${path}">${opts.map(([v, t]) => `<button type="button" data-v="${v}" aria-pressed="${s[a][k] === v}">${t}</button>`).join("")}</div>`; };
  const tick = (path, label, hint = "") => { const [a, k] = path.split("."); return `<label class="check"><input type="checkbox" data-c="${path}" ${s[a][k] ? "checked" : ""}><span>${label}${hint ? `<small>${hint}</small>` : ""}</span></label>`; };
  const colour = (k, label) => `<label class="field colour"><span>${label}</span><span class="crow"><input type="color" data-col="${k}" value="${esc(s.look[k])}"><input type="text" data-hex="${k}" value="${esc(s.look[k])}" maxlength="7" aria-label="${label} code"></span></label>`;

  view.innerHTML = `
  <header class="page-h"><h1>${mine ? "Edit Style" : "New Style"}</h1>
    <p class="lead">${id === "draft" ? "Here is what the app filled in. Check it, change anything, then save." : "The picture on the right shows your captions as you change them."}</p></header>
  <div class="cols styleedit"><div class="stack">
    <section class="card"><h2>Name</h2>${f("name", "Style name", 'maxlength="40" placeholder="Rage clips"')}${f("description", "Short description", 'maxlength="160"')}</section>
    <section class="card"><h2>Look</h2>
      <div class="grid3">${colour("text", "Captions")}${colour("accent", "Highlight")}${colour("dark", "Outline or box")}</div>
      <div class="grid2"><label class="field"><span>Font</span><select data-f="look.font">${d.fonts.map(x => `<option ${x === s.look.font ? "selected" : ""} style="font-family:'${esc(fontHere(x))}'">${esc(x)}</option>`).join("")}</select></label>
        ${num("look.words_per_line", "Words on screen at once", 1, 6)}</div>
      <div class="grid3" style="margin-top:14px"><div class="field" style="margin:0"><span>Size</span>${seg("look.caption_size", [["small", "Small"], ["medium", "Medium"], ["large", "Large"]])}</div>
        <div class="field" style="margin:0"><span>Position</span>${seg("look.caption_position", [["bottom", "Bottom"], ["middle", "Middle"]])}</div>
        <div class="field" style="margin:0"><span>Background</span>${seg("look.caption_style", [["outline", "Outline"], ["box", "Box"]])}</div></div>
      <div class="grid2 ticks">${tick("look.uppercase", "Capital letters")}${tick("look.word_highlight", "Highlight the spoken word")}${tick("look.popups", "Keyword pop-ups")}${tick("look.progress_bar", "Progress bar")}
        ${tick("look.name_tag", "Name tag", "Only when you type a name")}${tick("look.teaser", "Teaser at the start", "A second of the best line first")}${tick("look.sound_effects", "Sound effects")}${SETTINGS && SETTINGS.light && !SETTINGS.light.pictures ? "" : tick("look.broll", "Generated pictures", "Needs an NVIDIA card with about 8 GB")}</div>
      <hr class="rule"><h3>Music</h3>
      ${tick("look.music", "Quiet background music")}
      <div class="grid2" id="s-mus"><label class="field"><span>Where it comes from</span><select data-f="look.music_source">
          <option value="made" ${s.look.music_source === "made" ? "selected" : ""}>Made for each clip</option><option value="tracks" ${s.look.music_source === "tracks" ? "selected" : ""}>My tracks (Music page)</option></select></label>
        <label class="field"><span>Mood</span><select data-f="look.music_mood">${[["match", "Match each clip"], ["calm", "Calm"], ["uplifting", "Uplifting"], ["emotional", "Emotional"], ["playful", "Playful"], ["energetic", "Energetic"], ["tense", "Tense"]].map(([v, n]) => `<option value="${v}" ${s.look.music_mood === v ? "selected" : ""}>${n}</option>`).join("")}</select></label></div></section>
    <section class="card"><h2>What to look for</h2>
      ${f("content.about", "What the videos are", 'maxlength="300" placeholder="Live streams of someone playing football games"')}
      ${area("content.look_for", "Moments worth clipping, one per line", 5, "- Shouting or laughing\n- A bet and how it ends")}
      ${area("content.avoid", "Leave out", 3, "- Reading donations\n- Loading screens")}
      <div class="grid3">${num("content.min_len", "Shortest (seconds)", 8, 120)}${num("content.typical_max", "Usual longest", 10, 180)}${num("content.max_len", "Never longer than", 15, 180)}</div>
      <div class="grid3">${num("content.max_clips", "Clips per video", 1, 30)}</div>
      ${tick("content.loud_moments", "Listen for loud moments", "Points the app at shouting, laughter and cheering. Good for streams, sport and comedy.")}</section>
    <section class="card"><h2>Posts</h2>
      <div class="field" style="margin-top:0"><span>Write posts for</span><div class="chipset">${[["tiktok", "TikTok"], ["instagram", "Instagram"], ["x", "X"], ["linkedin", "LinkedIn"], ["youtube", "YouTube"]].map(([p, n]) => `<label class="chipcheck"><input type="checkbox" data-p="${p}" ${s.platforms.includes(p) ? "checked" : ""}><span>${n}</span></label>`).join("")}</div></div>
      ${f("voice.tone", "How they should sound", 'maxlength="400" placeholder="Fast and playful, the way fans talk"')}
      <div class="grid2">${f("voice.brand", "Your channel or brand (optional)", 'maxlength="60"')}${f("voice.x_handle", "Your X handle (optional)", 'maxlength="31" placeholder="@you"')}
        ${f("voice.show", "Show name (optional)", 'maxlength="60"')}${f("voice.host", "Host (optional)", 'maxlength="60"')}
        ${f("voice.language", "Language", 'maxlength="60" placeholder="Same as the video"')}${f("voice.signoff", "Sign-off on X (optional)", 'maxlength="60"')}</div>
      <label class="field"><span>Hashtags to always use (up to 5)</span><input type="text" id="s-tags" value="${esc((s.voice.hashtags || []).map(t => "#" + String(t).replace(/^#/, "")).join(" "))}" placeholder="#clips"></label>
      ${tick("voice.emoji", "Allow emoji")}${tick("voice.strict_claims", "Strict facts", "Removes claims such as “first”, “biggest” or “backed by” unless they are said in the clip. Good for business and news.")}</section>
    <div class="actions stickyact"><button type="button" class="btn primary" id="s-save">${mine ? "Save changes" : "Save Style"}</button><a class="btn" href="#/styles">Cancel</a><span id="s-msg" class="muted" role="status"></span></div>
  </div>
  <aside class="previewcol"><div class="phone" id="phone" aria-label="Caption preview"></div><p class="muted" style="font-size:13px;margin-top:10px">A guide to the look. The finished video uses the same fonts and colours.</p></aside></div>`;

  const $ = i => document.getElementById(i), all = q => [...view.querySelectorAll(q)];
  const set = (path, v) => { const [a, k] = path.split("."); if (k) s[a][k] = v; else s[a] = v; };
  const LINE = "wait wait what just happened there no way he actually did it".split(" "); let at = 0;
  function paint() {
    const l = s.look, n = Math.max(1, Math.min(6, l.words_per_line || 1)), g = Math.floor(at / n) * n, words = LINE.slice(g, g + n), hot = at - g;
    const px = 25 * ({ small: .8, medium: 1, large: 1.25 }[l.caption_size] || 1);
    const cap = l.caption_style === "box" ? `background:${l.dark};padding:.14em .4em;` : `-webkit-text-stroke:${(px / 6).toFixed(1)}px ${l.dark};paint-order:stroke fill;`;
    $("phone").innerHTML = `<div class="ph-face"></div>
      ${l.progress_bar ? `<div class="ph-bar" style="background:${l.accent};width:${Math.round(100 * (at + 1) / LINE.length)}%"></div>` : ""}
      ${l.popups && at >= 4 && at <= 8 ? `<div class="ph-pop" style="background:${l.accent};color:${l.dark};font-family:'${esc(fontHere(l.font))}'">NO WAY</div>` : ""}
      ${l.name_tag ? `<div class="ph-name"><b style="background:${l.accent};color:${l.dark};font-family:'${esc(fontHere(l.font))}'">THEIR NAME</b></div>` : ""}
      <div class="ph-cap ${l.caption_position}"><span style="font-family:'${esc(fontHere(l.font))}',sans-serif;font-weight:700;font-size:${px}px;color:${l.text};${cap}${l.uppercase ? "text-transform:uppercase;" : ""}">${words.map((w, i) => `<span style="${l.word_highlight && i === hot ? `color:${l.accent}` : ""}">${w}</span>`).join(" ")}</span></div>`;
  }
  paint(); later(() => { at = (at + 1) % LINE.length; paint(); }, 420);

  all("[data-f]").forEach(e => { e.oninput = () => { set(e.dataset.f, e.value); paint(); }; });
  all("[data-n]").forEach(e => { e.oninput = () => { set(e.dataset.n, +e.value || 0); paint(); }; });
  all("[data-c]").forEach(e => { e.onchange = () => { set(e.dataset.c, e.checked); paint(); }; });
  all("[data-seg] button").forEach(b => b.onclick = () => { const g = b.parentElement; set(g.dataset.seg, b.dataset.v); g.querySelectorAll("button").forEach(x => x.setAttribute("aria-pressed", x === b)); paint(); });
  all("[data-col]").forEach(e => { e.oninput = () => { s.look[e.dataset.col] = e.value; view.querySelector(`[data-hex="${e.dataset.col}"]`).value = e.value.toUpperCase(); paint(); }; });
  all("[data-hex]").forEach(e => { e.oninput = () => { if (/^#[0-9a-f]{6}$/i.test(e.value)) { s.look[e.dataset.hex] = e.value; view.querySelector(`[data-col="${e.dataset.hex}"]`).value = e.value; paint(); } }; });
  $("s-save").onclick = async () => {
    s.platforms = all("[data-p]:checked").map(e => e.dataset.p);
    s.voice.hashtags = $("s-tags").value;
    if (!s.name.trim()) { toast("Give your Style a name."); view.querySelector('[data-f="name"]').focus(); return; }
    if (!s.platforms.length) { toast("Pick at least one platform."); return; }
    if (s.content.min_len >= s.content.max_len) { toast("The shortest length must be below the longest."); return; }
    $("s-save").disabled = true;
    try {
      const r = await post("/api/styles", { style: s, id: mine ? id : "" });
      STYLE_DRAFT = null; try { localStorage.setItem("laststyle", r.saved); } catch { /* not remembered */ }
      toast("Style saved. It's ready to pick on New video.", "ok"); location.hash = "#/styles";
    } catch (e) { toast(e.message); $("s-save").disabled = false; }
  };
}

/* ------------------------------------------------------------------ music: made for each clip, your tracks, the free library */
async function viewMusic() {
  let d = await api("/api/music"), found = null, note = "";
  view.innerHTML = `
  <header class="page-h"><h1>Music</h1>
    <p class="lead">Music plays quietly under the voice. The app can make a new piece for every clip, or use tracks you choose. Each Style says which.</p></header>
  <div class="stack">
    <section class="card"><h2>Made for each clip</h2>
      <p class="muted">Composed on this computer to fit the clip's mood and length. No two clips share a piece, and there is nobody to credit. Press a mood to hear an example, and press it again for a different one.</p>
      <div class="moodgrid">${Object.entries(d.moods).map(([k, n]) => `<button type="button" class="btn" data-mood="${k}" aria-pressed="false"><span aria-hidden="true">▶</span> ${esc(n)}</button>`).join("")}</div>
      <p class="actions" style="margin-top:12px"><button type="button" class="btn small" id="mstop">Stop</button><span class="muted" id="mnow" role="status"></span></p></section>
    <section class="card"><h2>Your tracks</h2>
      <p class="muted">Used by Styles set to “My tracks”. The app picks by mood and avoids repeats. If a track needs a credit, write it here and it goes into every post.</p>
      <div class="tracks" id="mine"></div>
      <p class="actions"><button type="button" class="btn" id="madd">Add a file</button><input type="file" id="mfile" accept=".mp3,.wav,.m4a,.ogg,.flac" hidden></p></section>
    <section class="card"><h2>Free library</h2>
      <p class="muted">Openly licensed music you may use in edited and commercial videos. Only your search words are sent. Without an account it allows about 10 searches a day; past searches are kept.</p>
      <form class="findrow" id="lform"><label class="sr" for="lq">Search the free library</label><input id="lq" type="text" maxlength="80" placeholder="piano, ambient, hip hop" autocomplete="off"><button class="btn primary" id="lgo">Search</button></form>
      <label class="check"><input type="checkbox" id="lfree"><span>Only tracks that need no credit<small>There are far fewer of these</small></span></label>
      <div id="lout" role="status"></div>
      <p class="muted" style="margin-top:12px;font-size:13px">A free licence doesn't stop someone else from claiming a track. If a platform flags one, its licence is your proof.</p></section>
  </div>`;
  const $ = i => document.getElementById(i), audio = new Audio();
  onCleanup(() => { audio.pause(); audio.src = ""; });
  let playing = null;
  const mark = () => { view.querySelectorAll("[data-play]").forEach(b => { const on = b.dataset.play === playing; b.classList.toggle("on", on); b.textContent = on ? "■" : "▶"; b.setAttribute("aria-label", on ? "Stop" : "Play"); });
    view.querySelectorAll("[data-mood]").forEach(b => b.setAttribute("aria-pressed", "mood:" + b.dataset.mood === playing)); };
  const stop = () => { audio.pause(); playing = null; $("mnow").textContent = ""; mark(); };
  const play = (id, url) => { audio.src = url; playing = id; mark(); return audio.play().catch(() => { if (playing === id) { toast("That couldn't be played."); stop(); } }); };
  audio.onended = stop;
  $("mstop").onclick = stop;
  view.querySelectorAll("[data-mood]").forEach(b => b.onclick = async () => {
    const id = "mood:" + b.dataset.mood; $("mnow").textContent = "Composing…";
    await play(id, `/api/music/sample?mood=${b.dataset.mood}&seed=${Math.floor(Math.random() * 1e9)}`);
    if (playing === id) $("mnow").textContent = `Playing: ${d.moods[b.dataset.mood]}. In a clip it is much quieter.`;
  });
  const wirePlay = box => box.querySelectorAll("[data-play]").forEach(b => b.onclick = () => playing === b.dataset.play ? stop() : play(b.dataset.play, b.dataset.url));
  const moodSel = (cur, attr) => `<select ${attr} aria-label="Mood">${Object.entries(d.moods).map(([k, n]) => `<option value="${k}" ${k === cur ? "selected" : ""}>${esc(n)}</option>`).join("")}</select>`;

  function drawMine() {
    $("mine").innerHTML = d.tracks.length ? d.tracks.map((t, i) => `<div class="trk ${t.on ? "" : "off"}">
      <button type="button" class="playb" data-play="t${i}" data-url="/api/music/file/${encodeURIComponent(t.file)}" aria-label="Play">▶</button>
      <div><strong>${esc(t.title)}</strong><small>${esc([t.artist, t.note].filter(Boolean).join(" · ") || t.file)}</small></div>
      ${moodSel(t.mood, `data-tm="${i}"`)}
      <div class="acts"><label class="check" style="margin:0"><input type="checkbox" data-ton="${i}" ${t.on ? "checked" : ""}><span>Use</span></label>
        <button type="button" class="iconbtn del" data-tdel="${i}" aria-label="Delete ${esc(t.title)}" title="Delete"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/></svg></button></div>
      <label class="cr"><small>Credit to add to posts (leave empty if none is needed)</small><input type="text" data-tcr="${i}" maxlength="200" value="${esc(t.credit)}" placeholder="No credit"></label></div>`).join("")
      : `<p class="muted">No tracks yet. Styles set to “My tracks” use made music until you add some.</p>`;
    const save = async (i, ch) => { try { d = await post("/api/music/track", { file: d.tracks[i].file, ...ch }); } catch (e) { toast(e.message); } };
    const all = q => $("mine").querySelectorAll(q);
    all("[data-tm]").forEach(e => { e.onchange = () => save(+e.dataset.tm, { mood: e.value }); });
    all("[data-tcr]").forEach(e => { e.onchange = async () => { await save(+e.dataset.tcr, { credit: e.value }); toast("Credit saved.", "ok"); }; });
    all("[data-ton]").forEach(e => { e.onchange = async () => { await save(+e.dataset.ton, { on: e.checked }); e.closest(".trk").classList.toggle("off", !e.checked); }; });
    all("[data-tdel]").forEach(b => b.onclick = async () => {
      const t = d.tracks[+b.dataset.tdel];
      if (!confirm(`Delete "${t.title}"? The file goes to the ${BIN}. Finished clips keep their music.`)) return;
      stop(); try { d = await api("/api/music/file/" + encodeURIComponent(t.file), { method: "DELETE" }); drawMine(); } catch (e) { toast(e.message); }
    });
    wirePlay($("mine"));
  }
  function drawFound() {
    if (!found) return;
    const have = new Set(d.tracks.map(t => t.source).filter(Boolean));
    $("lout").innerHTML = `<p class="muted" style="margin-top:14px">${found.length ? `${found.length} ${found.length === 1 ? "track" : "tracks"}` : "Nothing found. Try one simpler word."}${note}</p>
      <div class="tracks">${found.map((r, i) => `<div class="trk"><button type="button" class="playb" data-play="l${i}" data-url="${esc(r.url)}" aria-label="Play">▶</button>
        <div><strong>${esc(r.title)}</strong><small>${esc(r.artist)} · ${mmss(r.secs)} · ${esc(r.licence)}${r.credit ? " · credit added for you" : " · no credit needed"}${r.page ? ` · <a href="${esc(r.page)}" target="_blank" rel="noopener noreferrer">page</a>` : ""}</small></div>
        ${moodSel("calm", `data-lm="${i}"`)}<div class="acts"><button type="button" class="btn small" data-ladd="${i}" ${have.has(r.id) ? "disabled" : ""}>${have.has(r.id) ? "Added" : "Add"}</button></div></div>`).join("")}</div>`;
    wirePlay($("lout"));
    $("lout").querySelectorAll("[data-ladd]").forEach(b => b.onclick = async () => {
      b.disabled = true; b.textContent = "Adding…";
      try { d = await post("/api/music/library/add", { id: found[+b.dataset.ladd].id, mood: $("lout").querySelector(`[data-lm="${b.dataset.ladd}"]`).value }); b.textContent = "Added"; drawMine(); toast("Added to your tracks.", "ok"); }
      catch (e) { toast(e.message); b.disabled = false; b.textContent = "Add"; }
    });
  }
  $("lform").onsubmit = async e => {
    e.preventDefault(); const q = $("lq").value.trim(); if (q.length < 2) { toast("Type what you're after, for example piano."); return; }
    $("lgo").disabled = true; $("lout").innerHTML = `<p class="muted" style="margin-top:14px">Searching…</p>`;
    try { const r = await api(`/api/music/library?q=${encodeURIComponent(q)}&free=${$("lfree").checked}`); found = r.results;
      note = r.saved ? " · from a past search" : r.left != null ? ` · ${r.left} searches left today` : ""; drawFound(); }
    catch (err) { found = null; $("lout").innerHTML = `<div class="notice err">${esc(err.message)}</div>`; }
    $("lgo").disabled = false;
  };
  $("madd").onclick = () => $("mfile").click();
  $("mfile").onchange = async () => {
    const f = $("mfile").files[0]; if (!f) return;
    try { d = await api("/api/music/upload?name=" + encodeURIComponent(f.name), { method: "PUT", body: f }); drawMine(); toast("Track added. Check its mood and credit.", "ok"); } catch (e) { toast(e.message); }
    $("mfile").value = "";
  };
  drawMine();
}

/* ------------------------------------------------------------------ public test version: first-time setup and feedback */
async function viewWelcome() {
  view.innerHTML = `
  <header class="page-h"><h1>Let's get you ready</h1><p class="lead">Three quick steps, once. After that you drop in a video and get clips.</p></header>
  <div class="stack" id="wsteps"><p class="muted">Checking this computer…</p></div>`;
  const box = document.getElementById("wsteps");
  let h, s;
  const strong = () => !!(h.gpu && h.gpu.total_gb >= 4);
  async function load() { [h, s] = await Promise.all([api("/api/health"), api("/api/settings")]); }
  await load();
  let first = true;
  try { first = !localStorage.getItem("pcchecked"); } catch { /* ask again next time */ }
  if (first && !strong() && !s.light.on) s = await post("/api/settings/light", { on: true });   // no strong card: choose the mode that copes
  try { localStorage.setItem("pcchecked", "1"); } catch { /* not remembered */ }
  function draw() {
    const l = s.light, ai = h.llm.ok, ready = l.ready && ai;
    const step = (n, ok, title, body) => `<section class="card wstep ${ok ? "done" : ""}"><h2><span class="n">${ok ? "✓" : n}</span> ${title}</h2>${body}</section>`;
    box.innerHTML =
      step(1, l.ready, "This computer", `
        <p>${h.gpu ? `${esc(h.gpu.name)} found. ` : "No NVIDIA graphics card found. "}${l.on ? "<strong>Lighter PC</strong> is on, so the app won't overload it. Long videos take a while." : "It can run at full quality."}</p>
        ${l.ready ? `<p class="muted">Speech recognition is ready.</p>` : `<p class="muted" style="margin-top:6px">To write captions, the app needs its speech model: ${esc(l.size)}, downloaded once. After that, listening to your video happens on this computer.</p>
        <div class="actions"><button type="button" class="btn primary" id="wdl" ${l.downloading ? "disabled" : ""}>${l.downloading ? "Downloading…" : "Download it"}</button>${l.downloading ? `<span class="muted">This can take several minutes. You can do step 2 meanwhile.</span>` : ""}</div>`}
        ${l.error ? `<div class="notice err">${esc(l.error)}</div>` : ""}`) +
      step(2, ai, "A free AI to pick the moments", ai ? `<p>${esc(h.model)} is ready.</p>` : `
        <p>The app uses an AI model to choose clips and write posts. Several companies offer one free. You sign up on their site, copy a key and paste it here, about 3 minutes.</p>
        <p class="muted" style="margin-top:6px">After you press Start on a video, the app turns the speech into text here, then sends that text to the AI service you chose. It also sends any name, title or X tag you typed in, and your Style's instructions. Your video and its sound are never sent to it. Your key is saved on this computer and used only with that service.</p>
        <div class="actions"><a class="btn primary" href="#/models">Choose a free AI</a></div>`) +
      step(3, false, "Make your first clips", `<p>Start with a video of 5 to 20 minutes, so you see results quickly.</p>
        <div class="actions"><button type="button" class="btn primary" id="wgo" ${ready ? "" : "disabled"}>Start clipping</button><button type="button" class="btn" id="wskip">Skip for now</button>${ready ? "" : `<span class="muted">Finish steps 1 and 2 first.</span>`}</div>`);
    const $ = i => document.getElementById(i);
    if ($("wdl")) $("wdl").onclick = async () => { try { s = await post("/api/settings/light/download"); draw(); } catch (e) { toast(e.message); } };
    const done = async () => { try { EDITION = await post("/api/edition/setup", { done: true }); } catch { /* shown again next time */ } location.hash = "#/new"; };
    $("wgo").onclick = done; $("wskip").onclick = done;
  }
  draw();
  later(async () => { try { const was = JSON.stringify([s.light, h.llm.ok]); await load(); if (document.getElementById("wsteps") && JSON.stringify([s.light, h.llm.ok]) !== was) draw(); } catch { /* try again */ } }, 4000);
}

async function viewFeedback() {
  await checkEdition();
  if (!EDITION.public) { location.hash = "#/new"; return; }
  const text = Object.entries(EDITION.details).map(([k, v]) => `${k}: ${v}`).join("\n");
  view.innerHTML = `
  <header class="page-h"><h1>Give feedback</h1><p class="lead">You're one of the first people to try this. A few honest sentences help more than you'd think.</p></header>
  <div class="stack">
    <section class="card"><h2>What helps most</h2><ul class="plain"><li>What kind of video did you try, and how long was it?</li><li>Did it pick good moments? What did it miss?</li><li>What confused you or didn't work?</li><li>Would you keep using it? Would you pay for it?</li></ul>
      <div class="actions">${EDITION.feedback ? `<a class="btn primary" href="${esc(EDITION.feedback)}" target="_blank" rel="noopener noreferrer">Open the feedback form</a>` : `<span class="muted">The feedback form isn't set up in this version.</span>`}</div></section>
    <section class="card"><h2>Something broke?</h2><p class="muted">Copy these details into the form. They're not sent on their own, and they don't include your videos, clips or keys.</p>
      <pre class="log" style="margin-top:12px">${esc(text)}</pre><div class="actions"><button type="button" class="btn" id="fcopy">Copy details</button></div></section></div>`;
  document.getElementById("fcopy").onclick = e => copyText(text, e.currentTarget);
}

/* ------------------------------------------------------------------ episodes list */
async function viewEpisodes() {
  const eps = await api("/api/episodes");
  view.innerHTML = `<header class="page-h row"><div><h1>Episodes</h1><p class="lead">Everything the app has made, newest first.</p></div>
    <a class="btn primary" href="#/new" style="text-decoration:none">New episode</a></header><div class="list" id="list"></div>`;
  if (!eps.length) {
    document.getElementById("list").innerHTML = `<div class="card empty"><h2>No episodes yet</h2><p>Start with an episode video.</p><a class="btn primary" href="#/new" style="text-decoration:none;display:inline-block">New episode</a></div>`;
    return;
  }
  const list = document.getElementById("list");
  list.innerHTML = eps.map(e => {
    const live = ["running", "queued", "failed", "cancelled", "interrupted"].includes(e.status);
    const busy = ["running", "queued"].includes(e.status);
    return `<article class="item">
      <a class="t" href="#/${live ? "job" : "episode"}/${encodeURIComponent(e.id)}">${esc(e.title)}</a>
      <span class="pill ${esc(e.status)}">${esc(STATUS[e.status] || e.status)}</span>
      <span class="m">${e.clips ? e.clips + (e.clips === 1 ? " clip" : " clips") + " · " : ""}${ago(e.created)}${e.job ? "" : " · opened from your library"}</span>
      <button type="button" class="iconbtn del" data-del="${esc(e.id)}" ${busy ? 'disabled title="Cancel it first to delete it"' : `title="Delete this episode"`} aria-label="Delete ${esc(e.title)}">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/></svg></button></article>`;
  }).join("");
  list.querySelectorAll("[data-del]").forEach(b => b.onclick = async () => {
    const e = eps.find(x => x.id === b.dataset.del);
    const what = e.clips ? `${e.clips} ${e.clips === 1 ? "clip" : "clips"}` : "its files";
    const lib = e.job ? "" : "\n\nThis one is a folder from your library, not made by this app. Only that episode's folder is removed.";
    if (!confirm(`Delete "${e.title}"?\n\nIts folder with ${what} goes to the ${BIN}, so you can still restore it from there.\nPosts already in Buffer are not changed.${lib}`)) return;
    b.disabled = true;
    try {
      await api("/api/episodes/" + encodeURIComponent(e.id), { method: "DELETE" });
      b.closest(".item").remove();
      toast(`Moved to the ${BIN}.`, "ok");
      if (!list.children.length) viewEpisodes();
    } catch (err) { b.disabled = false; toast(err.message); }
  });
}

/* ------------------------------------------------------------------ job progress */
async function viewJob(id) {
  view.innerHTML = `
  <header class="page-h row"><div><h1 id="jt"></h1><p class="muted" id="jsub"></p></div><span class="pill" id="jstatus"></span></header>
  <section class="card">
    <div class="overall"><div class="big" id="jpct">0%</div><div class="bar" role="progressbar" aria-label="Overall progress" aria-valuemin="0" aria-valuemax="100" id="jbarwrap"><span id="jbar"></span></div></div>
    <p class="msg" id="jmsg" aria-live="polite"></p>
    <ol class="stages" id="jstages"></ol>
    <div id="jnote"></div>
    <div class="actions" id="jactions"></div>
  </section>
  <section class="card" style="margin-top:16px"><h2>Activity</h2><pre class="log" id="jlog" tabindex="0"></pre></section>`;
  const $ = i => document.getElementById(i);
  let last = null, finishedShown = false;

  async function tick() {
    const j = await api("/api/jobs/" + encodeURIComponent(id));
    last = j;
    $("jt").textContent = j.title;
    $("jstatus").textContent = STATUS[j.status] || j.status; $("jstatus").className = "pill " + j.status;
    const end = j.finished || Date.now() / 1000;
    $("jsub").textContent = (j.started ? (j.status === "running" ? "Running for " : "Took ") + mmss(end - j.started) : (j.status === "queued" ? "Waiting for the current job to finish" : "")) +
      (j.model_label ? " · " + j.model_label : "");
    $("jpct").textContent = j.percent + "%"; $("jbar").style.width = j.percent + "%"; $("jbarwrap").setAttribute("aria-valuenow", j.percent);
    $("jmsg").textContent = j.message || "";
    $("jstages").innerHTML = j.stage_list.map(s => {
      const sub = s.state === "active" && s.n ? (s.key === "transcribe" ? Math.round(100 * (s.i || 0) / s.n) + "%" : `${s.i || 0} of ${s.n}`)
        : s.state === "done" && s.secs != null ? mmss(s.secs) : (s.state === "skipped" ? "not needed" : "");
      const sym = s.state === "done" ? "✓" : s.state === "skipped" ? "–" : s.state === "failed" ? "✕" : "";
      return `<li class="stage ${s.state}"><span class="ic" aria-hidden="true">${sym}</span><span class="lbl">${esc(s.label)}</span><span class="sub">${esc(sub)}</span></li>`;
    }).join("");
    const log = $("jlog"), atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.textContent = j.log.join("\n"); if (atEnd) log.scrollTop = log.scrollHeight;

    const running = j.status === "running" || j.status === "queued";
    $("jactions").innerHTML = running ? `<button class="btn danger" id="cancel">Cancel</button>`
      : j.status === "done" ? `<a class="btn primary" style="text-decoration:none" href="#/episode/${encodeURIComponent(j.episode || id)}">View the clips</a>`
      : j.episode ? `<a class="btn" style="text-decoration:none" href="#/episode/${encodeURIComponent(j.episode)}">Back to the episode</a>`
      : `<button class="btn${j.status === "failed" && !j.problem ? "" : " primary"}" id="again">Try again</button>
         ${j.problem ? `<a class="btn" style="text-decoration:none" href="#/models">Choose another model</a>` : ""}
         <a class="btn" style="text-decoration:none" href="#/new">Start a new episode</a>`;
    if ($("again")) $("again").onclick = async () => {
      $("again").disabled = true;
      try { await post("/api/jobs/" + encodeURIComponent(id) + "/retry"); viewJob(id); } catch (e) { toast(e.message); $("again").disabled = false; }
    };
    if (running) $("cancel").onclick = async () => {
      if (!confirm("Stop this episode? Work done so far is kept, but the clips won't be finished.")) return;
      try { await post("/api/jobs/" + encodeURIComponent(id) + "/cancel"); tick(); } catch (e) { toast(e.message); }
    };
    $("jnote").innerHTML = j.status === "failed" && j.problem ? `<div class="notice err"><strong>${esc(j.message)}</strong><p style="margin:6px 0 0">${esc(j.error || "")}</p><p style="margin:6px 0 0">${j.stages.transcribe && j.stages.transcribe.state === "done" ? "The app has saved what was said in your video, so trying again skips the listening. " : ""}Try again uses the model chosen on the Models page.</p></div>`
      : j.status === "failed" ? `<div class="notice err"><strong>The run stopped.</strong> This is what it said last:<pre>${esc(j.error || "")}</pre></div>`
      : j.status === "cancelled" ? `<div class="notice warn">Cancelled. The language model's memory is released.</div>`
      : j.status === "interrupted" ? `<div class="notice warn">The app was closed while this was running, so it did not finish.</div>`
      : j.status === "done" ? `<div class="notice ok"><strong>Done.</strong> Your clips and posts are ready.${EDITION.public ? ` When you've watched them, <a href="#/feedback">tell us how they turned out</a>.` : ""}</div>` : "";
    if (!running) stopTimers();
  }
  await tick();
  if (last && (last.status === "running" || last.status === "queued")) later(() => tick().catch(() => { }), 1000);
}

/* ------------------------------------------------------------------ episode results */
async function viewEpisode(id) {
  const e = await api("/api/episodes/" + encodeURIComponent(id));
  const clips = e.clip_list;
  view.innerHTML = `
  <header class="page-h row"><div><h1>${esc(e.title)}</h1>
    <p class="muted">${clips.length} ${clips.length === 1 ? "clip" : "clips"}${e.layout ? " · " + esc({ streamyard: "StreamYard layout", wide: "One camera, two people", single: "One camera, one person" }[e.layout] || e.layout) : ""} · ${ago(e.created)}${e.style ? " · " + esc(e.style) + " style" : ""}${e.job && e.job.model_label ? " · " + esc(e.job.model_label) : ""}</p></div>
    <button class="btn" id="open">Open folder</button></header>
  <section class="card find" aria-label="Find a moment">
    <h2>Find a moment</h2>
    <p class="muted">Type a word or phrase said in the episode. Separate several with commas, for example <code>money, first job</code>.</p>
    <form id="findf" class="findrow"><label class="sr" for="findq">Word or phrase</label>
      <input id="findq" type="text" placeholder="Keyword or phrase" autocomplete="off" maxlength="200">
      <button type="submit" class="btn primary">Search</button></form>
    <div id="findout" role="status"></div>
  </section>
  <div id="clips"></div>
  <dialog id="mshare" class="share" aria-label="Share this clip"></dialog>
  <dialog id="mpick" class="pick" aria-label="Highlight the conversation to clip"></dialog>`;
  document.getElementById("open").onclick = () => post("/api/episodes/" + encodeURIComponent(id) + "/open").catch(err => toast(err.message));
  wireFind(id);
  const box = document.getElementById("clips");
  if (!clips.length) { box.innerHTML = `<div class="card empty"><h2>No clips here</h2><p>This run didn't produce any clips.</p></div>`; return; }
  const url = f => `/media/${encodeURIComponent(id)}/${encodeURIComponent(f)}`;
  box.innerHTML = clips.map(c => {
    const kinds = Object.keys(c.files);
    const first = kinds.includes("vertical") ? "vertical" : kinds[0];
    return `<article class="card clip${first === "landscape" ? " wide" : ""}" data-n="${c.n}">
      <div class="media">
        ${kinds.length > 1 ? `<div class="tabs" role="group" aria-label="Video format">${kinds.map(k => `<button type="button" class="btn" data-k="${k}" aria-pressed="${k === first}">${k === "vertical" ? "Vertical" : "Landscape"}</button>`).join("")}</div>` : ""}
        ${first ? `<video class="player ${first === "vertical" ? "v" : "l"}" controls preload="metadata" src="${url(c.files[first])}"></video>` : `<p class="muted">Video not found.</p>`}
      </div>
      <div class="info-col">
        <h3>${c.n}. ${esc(c.title)}</h3>
        <div class="meta"><span class="pill score" title="How strong the model rates this moment, out of 10">${Math.round(c.score)}/10</span>
          <span>${mmss(c.start)} – ${mmss(c.end)} · ${mmss(c.end - c.start)}</span>
          ${c.clip_type ? `<span class="chip">${esc(c.type_label || c.clip_type)}</span>` : ""}
          ${c.audience_labels.map(a => `<span class="chip">${esc(a)}</span>`).join("")}</div>
        ${c.hook ? `<div class="hook"><small>Opening line${c.hook_type ? " · " + esc(c.hook_type.replace("_", " ")) : ""}</small>${esc(c.hook)}</div>` : ""}
        ${c.reason ? `<p class="muted">${esc(c.reason)}</p>` : ""}
        ${c.warnings.map(w => `<div class="notice warn" style="margin-top:10px">${esc(w)}</div>`).join("")}
        ${c.music ? `<p class="muted" style="margin-top:10px;font-size:13px">Music: ${esc(c.music)}${c.music_credit ? `. <strong>Needs a credit</strong>, added to the posts in Share.` : ""}</p>` : ""}
        ${c.broll.length ? `<p class="muted" style="margin-top:10px;font-size:13px">B-roll: ${c.broll.map(b => esc(b.prompt)).join(" · ")}</p>` : ""}
        <div class="actions" style="margin-top:14px"><button type="button" class="btn primary" data-share="1">Share…</button></div>
        ${c.copy ? `<details><summary>Post copy and checklist</summary><div class="copybox">${esc(c.copy)}</div></details>` : ""}
      </div></article>`;
  }).join("");
  box.querySelectorAll(".clip").forEach(card => {
    const c = clips[+card.dataset.n - 1];
    card.querySelector("[data-share]").onclick = () => openShare(id, c);
    card.querySelectorAll(".tabs button").forEach(b => b.onclick = () => {
      const v = card.querySelector("video"), t = v.currentTime;
      card.querySelectorAll(".tabs button").forEach(x => x.setAttribute("aria-pressed", x === b));
      v.className = "player " + (b.dataset.k === "vertical" ? "v" : "l");
      card.classList.toggle("wide", b.dataset.k === "landscape");  // give the 16:9 picture room
      v.src = url(c.files[b.dataset.k]);
      v.addEventListener("loadedmetadata", () => { v.currentTime = Math.min(t, v.duration || t); }, { once: true });
    });
  });
}

/* ------------------------------------------------------------------ keyword clips: search the transcript, then cut around the chosen mentions */
function wireFind(id) {
  const $ = i => document.getElementById(i);
  const hi = (text, found) => {          // escape first, then mark the words that matched
    let h = esc(text);
    [...found].sort((a, b) => b.length - a.length).forEach(f => {
      const pat = esc(f).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      if (pat) h = h.replace(new RegExp(`(?<![\\w>])(${pat})(?![\\w<])`, "gi"), "<mark>$1</mark>");
    });
    return h;
  };
  let transcript = null;
  $("findf").onsubmit = async e => {
    e.preventDefault();
    const q = $("findq").value.trim(), out = $("findout");
    if (q.length < 2) { toast("Type a word or phrase of at least two letters."); return; }
    out.innerHTML = `<p class="muted">Searching…</p>`;
    let r;
    try { r = await api(`/api/episodes/${encodeURIComponent(id)}/search?q=${encodeURIComponent(q)}`); }
    catch (err) { out.innerHTML = `<div class="notice err">${esc(err.message)}</div>`; return; }
    if (!r.mentions.length) {
      out.innerHTML = `<div class="notice warn">"${esc(q)}" wasn't found. Speech-to-text can mishear names, so try another spelling or a shorter part of the word.</div>`;
      return;
    }
    out.innerHTML = `
      <p class="muted">${r.total} ${r.total === 1 ? "place" : "places"}${r.total > r.mentions.length ? `, showing the first ${r.mentions.length}` : ""}. Tick up to ${r.max}.</p>
      <ul class="hits">${r.mentions.map((m, i) => `<li data-li="${i}"><label class="check"><input type="checkbox" data-h="${i}">
        <span><span class="hit-top"><strong>${mmss(m.time)}</strong>
          ${m.count > 1 ? `<span class="chip">said ${m.count} times</span>` : ""}
          ${m.exact ? "" : `<span class="chip warn">close spelling: ${esc(m.found.join(", "))}</span>`}
          ${m.clip ? `<span class="chip ok">already in clip ${m.clip}</span>` : ""}</span>
          <span class="hit-text"><span class="muted">${esc(m.before)}</span> ${hi(m.line, m.found)} <span class="muted">${esc(m.after)}</span></span></span></label>
        <div class="cut" data-cut="${i}"></div></li>`).join("")}</ul>
      ${r.video_ok ? "" : `<div class="notice warn">The app doesn't know where this episode's video is. <button type="button" class="btn" id="findvid">Choose the video…</button> <span id="findvidname" class="muted"></span></div>`}
      <p class="pf-actions"><button type="button" class="btn primary" id="findgo" aria-disabled="true">Make clips</button>
        <span class="muted">Each tick becomes one clip, added after your existing clips. Highlight a conversation to cut exactly that; otherwise the app chooses the start and end.</span></p>`;
    const custom = {};                      // mention index -> [start, end] highlighted by hand
    const picked = () => [...out.querySelectorAll("[data-h]:checked")].map(x => +x.dataset.h);
    const drawCut = i => {
      const el = out.querySelector(`[data-cut="${i}"]`), c = custom[i];
      el.innerHTML = c ? `<span class="chip cutchip">Your cut ${mmss(c[0])} – ${mmss(c[1])} · ${Math.round(c[1] - c[0])} s</span>
          <button type="button" class="btn small" data-edit>Change</button><button type="button" class="btn small" data-clear>Let the app choose</button>`
        : `<button type="button" class="btn small" data-edit>✎ Highlight the conversation</button>`;
      el.querySelector("[data-edit]").onclick = () => openPicker(i);
      if (c) el.querySelector("[data-clear]").onclick = () => { delete custom[i]; drawCut(i); };
      el.closest("li").classList.toggle("has-cut", !!c);
    };
    async function openPicker(i) {
      try { transcript = transcript || (await api(`/api/episodes/${encodeURIComponent(id)}/transcript`)).lines; }
      catch (err) { toast(err.message); return; }
      pickRange(id, transcript, r, r.mentions[i], custom[i], hi, range => {
        custom[i] = range; drawCut(i);
        const cb = out.querySelector(`[data-h="${i}"]`);
        if (!cb.checked) { cb.checked = true; cb.onchange(); }
      });
    }
    const sync = () => {
      const n = picked().length;
      $("findgo").textContent = n ? `Make ${n} ${n === 1 ? "clip" : "clips"}` : "Make clips";
      $("findgo").setAttribute("aria-disabled", n && n <= r.max ? "false" : "true");
    };
    r.mentions.forEach((_, i) => drawCut(i));
    out.querySelectorAll("[data-h]").forEach(cb => cb.onchange = () => {
      if (picked().length > r.max) { cb.checked = false; toast(`Choose up to ${r.max} at a time.`); }
      sync();
    });
    if ($("findvid")) $("findvid").onclick = async () => {
      try {
        const p = await post("/api/pick-file"); if (!p.path) return;
        await post(`/api/episodes/${encodeURIComponent(id)}/source`, { path: p.path });
        r.video_ok = true; $("findvidname").textContent = p.path;
      } catch (err) { toast(err.message); }
    };
    $("findgo").onclick = async () => {
      const ticks = picked();
      if (!ticks.length) { toast("Tick at least one place."); return; }
      if (!r.video_ok) { toast("Choose the episode video first."); return; }
      const times = ticks.filter(i => !custom[i]).map(i => r.mentions[i].time);
      const ranges = ticks.filter(i => custom[i]).map(i => custom[i]);
      $("findgo").setAttribute("aria-disabled", "true"); $("findgo").textContent = "Starting…";
      try {
        const j = await post(`/api/episodes/${encodeURIComponent(id)}/keyword`, { q, times, ranges });
        location.hash = "#/job/" + encodeURIComponent(j.id);
      } catch (err) { toast(err.message); sync(); }
    };
  };
}

/* ---- highlight a conversation: drag across transcript lines (or click the first and last), listen, use it */
function pickRange(id, lines, r, mention, current, hi, done) {
  const dlg = document.getElementById("mpick");
  const at = t => { let k = 0; while (k < lines.length - 1 && lines[k + 1].s <= t + 0.5) k++; return k; };
  const endAt = t => { let k = lines.findIndex(l => l.e >= t - 0.5); return k < 0 ? lines.length - 1 : k; };
  const start = current || mention.suggest || [mention.time, mention.time];
  let a = at(start[0]), b = Math.max(a, endAt(start[1])), mode = "start", drag = null, stopAt = null;
  let from = Math.min(at(Math.max(mention.time - 120, 0)), a), to = Math.max(at(mention.time + 120), b);
  const key = at(mention.time);

  dlg.innerHTML = `
    <div class="dlg-h"><div><h2>Highlight the conversation</h2>
      <p class="muted">Drag from the first line to the last. Or click a line to set the start, then click another to set the end.</p></div>
      <button type="button" class="btn" id="p-close" aria-label="Close without saving">Close</button></div>
    <div class="pick-media" id="p-media"></div>
    <div class="pick-tools"><div class="seg" role="group" aria-label="What a click sets">
        <button type="button" data-set="start" aria-pressed="true">Click sets start</button>
        <button type="button" data-set="end" aria-pressed="false">Click sets end</button></div></div>
    <button type="button" class="btn small" id="p-more-up">Show earlier lines</button>
    <ol class="plines" id="p-lines"></ol>
    <button type="button" class="btn small" id="p-more-down">Show later lines</button>
    <div class="pick-foot"><div><strong id="p-range"></strong><span id="p-note" role="status"></span></div>
      <button type="button" class="btn primary" id="p-use">Use this selection</button></div>`;
  const $ = i => dlg.querySelector("#" + i);
  const list = $("p-lines");

  function draw() {
    list.innerHTML = lines.slice(from, to + 1).map((l, n) => {
      const k = from + n;
      return `<li><button type="button" data-k="${k}"><span class="t">${mmss(l.s)}</span><span>${k === key || mention.found.some(f => l.t.toLowerCase().includes(f.toLowerCase())) ? hi(l.t, mention.found) : esc(l.t)}</span></button></li>`;
    }).join("");
    $("p-more-up").hidden = from === 0; $("p-more-down").hidden = to === lines.length - 1;
    paint();
  }
  function paint() {
    list.querySelectorAll("[data-k]").forEach(el => {
      const k = +el.dataset.k, on = k >= a && k <= b;
      el.classList.toggle("on", on); el.classList.toggle("first", k === a); el.classList.toggle("last", k === b);
      el.setAttribute("aria-pressed", on);
    });
    const s = lines[a].s, e = lines[b].e, len = e - s;
    const bad = len > r.max_len + 0.5 ? `Too long. The most is ${r.max_len} seconds.` : len < r.shortest ? `Too short. Highlight at least ${r.shortest} seconds.` : "";
    const warn = !bad && len < r.min_len ? `Shorter than your usual ${r.min_len} seconds.` : "";
    const outside = !bad && (mention.time < s || mention.time > e) ? " The keyword is outside this selection." : "";
    $("p-range").textContent = `${mmss(s)} – ${mmss(e)} · ${Math.round(len)} s`;
    $("p-note").textContent = bad || (warn + outside).trim() || "Good length.";
    $("p-note").className = bad ? "t-bad" : warn || outside ? "t-warn" : "t-ok";
    $("p-use").setAttribute("aria-disabled", bad ? "true" : "false");
    dlg.querySelectorAll("[data-set]").forEach(x => x.setAttribute("aria-pressed", x.dataset.set === mode));
  }
  function click(k) {                                  // a single click or Enter moves one end
    if (mode === "start") { a = k; if (b < a) b = a; mode = "end"; }
    else { b = k; if (a > b) a = b; }
    paint();
  }

  list.onpointerdown = e => {
    const el = e.target.closest("[data-k]"); if (!el || e.button !== 0) return;
    drag = { k: +el.dataset.k, moved: false };
    if (e.pointerType !== "touch") e.preventDefault();   // no text selection while dragging
    if (el.hasPointerCapture && el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId);
  };
  list.onpointerover = e => {
    const el = e.target.closest("[data-k]"); if (!drag || !el) return;
    const k = +el.dataset.k; if (k === drag.k && !drag.moved) return;
    drag.moved = true; a = Math.min(k, drag.k); b = Math.max(k, drag.k); paint();
  };
  dlg.onpointerup = e => {
    if (!drag) return;
    const d = drag; drag = null;
    if (d.moved) { mode = "end"; paint(); return; }
    if (!e.target.closest(`[data-k="${d.k}"]`)) return;
    if (e.shiftKey) { if (d.k < a) a = d.k; else if (d.k > b) b = d.k; else if (d.k - a < b - d.k) a = d.k; else b = d.k; paint(); } else click(d.k);
  };
  dlg.onpointercancel = () => { drag = null; };
  list.onclick = e => { const el = e.target.closest("[data-k]"); if (el && e.detail === 0) click(+el.dataset.k); };  // keyboard

  /* preview: play just the highlighted stretch */
  function media() {
    const box = $("p-media");
    if (!r.video_ok) {
      box.innerHTML = `<p class="muted">To listen before you cut, <button type="button" class="btn small" id="p-vid">choose the episode video</button></p>`;
      $("p-vid").onclick = async () => {
        try { const p = await post("/api/pick-file"); if (!p.path) return; await post(`/api/episodes/${encodeURIComponent(id)}/source`, { path: p.path }); r.video_ok = true; media(); }
        catch (err) { toast(err.message); }
      };
      return;
    }
    box.innerHTML = `<video id="p-video" controls preload="metadata" src="/api/episodes/${encodeURIComponent(id)}/source"></video>
      <div class="pick-play"><button type="button" class="btn" id="p-play">▶ Play selection</button>
        <button type="button" class="btn" id="p-tail">▶ Hear the ending</button>
        <button type="button" class="btn" id="p-stop">Stop</button></div>`;
    const v = $("p-video");
    const play = (s, e) => { v.currentTime = s; stopAt = e; v.play().catch(() => toast("This video can't be played here.")); };
    $("p-play").onclick = () => play(lines[a].s, lines[b].e);
    $("p-tail").onclick = () => play(Math.max(lines[a].s, lines[b].e - 6), lines[b].e);
    $("p-stop").onclick = () => { stopAt = null; v.pause(); };
    v.ontimeupdate = () => {
      if (stopAt != null && v.currentTime >= stopAt) { v.pause(); stopAt = null; }
      list.querySelectorAll("[data-k]").forEach(el => { const l = lines[+el.dataset.k]; el.classList.toggle("now", !v.paused && v.currentTime >= l.s && v.currentTime < l.e); });
    };
    v.onerror = () => { box.innerHTML = `<p class="muted">This video format can't be played in the browser. Highlighting still works.</p>`; };
  }

  dlg.querySelectorAll("[data-set]").forEach(x => x.onclick = () => { mode = x.dataset.set; paint(); });
  $("p-more-up").onclick = () => { const old = list.scrollHeight; from = at(Math.max(lines[from].s - 150, 0)); draw(); list.scrollTop += list.scrollHeight - old; };
  $("p-more-down").onclick = () => { to = Math.max(at(lines[to].s + 150), Math.min(to + 1, lines.length - 1)); draw(); };
  $("p-use").onclick = () => {
    if ($("p-use").getAttribute("aria-disabled") === "true") { toast($("p-note").textContent); return; }
    done([lines[a].s, lines[b].e]); dlg.close();
  };
  $("p-close").onclick = () => dlg.close();
  dlg.onclose = () => { const v = dlg.querySelector("video"); if (v) { v.pause(); v.removeAttribute("src"); v.load(); } };
  media(); draw(); dlg.showModal();
  const first = list.querySelector(".first"); if (first) list.scrollTop = Math.max(first.offsetTop - list.offsetTop - 60, 0);
}

/* ------------------------------------------------------------------ share: copy the text, get the video, open the platform */
const SHARE_PLATFORMS = [
  { id: "tiktok", name: "TikTok", video: "vertical", open: "TikTok Studio", url: () => "https://www.tiktok.com/tiktokstudio/upload",
    how: "Opens TikTok Studio. Choose the video, then paste the caption." },
  { id: "instagram", name: "Instagram Reels", video: "vertical", open: "Instagram", url: () => "https://www.instagram.com/",
    how: "Press Create (+), choose Reel, pick the video, then paste the caption." },
  { id: "x", name: "X", video: "landscape", open: "X", url: t => "https://x.com/intent/post?text=" + encodeURIComponent(t),
    how: "Opens the X composer with the text already filled in. Attach the video yourself." },
  { id: "linkedin", name: "LinkedIn", video: "landscape", open: "LinkedIn", url: () => "https://www.linkedin.com/feed/",
    how: "Switch to your page if you post as one, press Start a post, add the video and paste the text. Then add the first comment below." },
  { id: "youtube", name: "YouTube Shorts", video: "vertical", open: "YouTube", url: () => "https://www.youtube.com/upload",
    how: "Opens YouTube upload. Choose the video, then paste the title and the description." },
];

async function copyText(text, btn) {
  let ok = false;
  try { await navigator.clipboard.writeText(text); ok = true; }
  catch {
    const t = document.createElement("textarea");
    t.value = text; t.style.cssText = "position:fixed;opacity:0"; document.body.append(t); t.select();
    try { ok = document.execCommand("copy"); } catch { ok = false; }
    t.remove();
  }
  if (btn) { const old = btn.textContent; btn.textContent = ok ? "Copied ✓" : "Couldn't copy"; setTimeout(() => { btn.textContent = old; }, 1600); }
  return ok;
}

const ICONS = {
  tiktok: '<path d="M14 4v10.5a3.5 3.5 0 1 1-3.5-3.5"/><path d="M14 4c.4 2.8 2.2 4.4 5 4.6"/>',
  instagram: '<rect x="4" y="4" width="16" height="16" rx="5"/><circle cx="12" cy="12" r="3.6"/><path d="M16.8 7.2h.01"/>',
  x: '<path d="M4.5 4h4l11 16h-4z"/><path d="M19.5 4 13.4 10.6M10.6 13.4 4.5 20"/>',
  linkedin: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M8 11v6M8 7.8v.01M12 17v-6M12 13.5c0-3.4 4.5-3.6 4.5 0V17"/>',
  youtube: '<rect x="3" y="6" width="18" height="12" rx="4"/><path d="M10.5 9.5v5l4.5-2.5z"/>',
  schedule: '<rect x="4" y="5" width="16" height="15" rx="3"/><path d="M4 10h16M8.5 3v4M15.5 3v4M12 13v3l2 1"/>',
};
const icon = id => `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[id]}</svg>`;

function openShare(eid, c) {
  const dlg = document.getElementById("mshare"), s = c.share, lim = s.limits;
  const $d = id => dlg.querySelector("#" + id);
  const lsGet = k => { try { return localStorage.getItem(k) || ""; } catch { return ""; } };
  const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch { /* not saved: still works */ } };
  let epLink = lsGet("episodeLink");
  const fileFor = want => c.files[want] ? [want, c.files[want]] : (Object.entries(c.files)[0] || [null, null]);
  const xs = [...s.x]; let xi = 0;
  const mediaUrl = f => `/media/${encodeURIComponent(eid)}/${encodeURIComponent(f)}`;
  const counter = (max) => `<span class="cnt" data-max="${max}"></span>`;
  const on = id => (s.platforms || []).includes(id);
  const NETS = [["tiktok", "TikTok", "vertical"], ["instagram", "Instagram Reels", "vertical"], ["x", "X", "landscape"]].filter(n => on(n[0]));
  const TABS = [["tiktok", "TikTok"], ["instagram", "Instagram"], ["x", "X"], ["linkedin", "LinkedIn"], ["youtube", "YouTube"]].filter(t => on(t[0]))
    .concat(NETS.length ? [["schedule", "Schedule"]] : []);
  const PREFIX = { tiktok: /^TikTok/i, instagram: /^Instagram/i, x: /^X\b/, linkedin: /^LinkedIn/i, youtube: /^YouTube/i };
  const warningsFor = id => s.warnings.filter(w => PREFIX[id] && PREFIX[id].test(w));
  const general = s.warnings.filter(w => !Object.values(PREFIX).some(p => p.test(w)));

  function panel(p) {
    const [vt, vf] = fileFor(p.video);
    const derived = s.derived.includes(p.id);
    let body = "";
    if (p.id === "x") {
      body = xs.length ? `<div class="seg xopts" role="group" aria-label="Which X option">${xs.map((_, i) => `<button type="button" data-x="${i}" aria-pressed="${i === 0}">Option ${i + 1}</button>`).join("")}</div>
        <textarea id="t-x" rows="7" data-max="${lim.x}" aria-label="X post">${esc(xs[0])}</textarea>${counter(lim.x)}` : `<p class="muted">No X text was found for this clip.</p>`;
    } else if (p.id === "youtube") {
      body = `<label class="sr" for="t-yt-title">YouTube title</label>
        <input id="t-yt-title" type="text" data-max="${lim.youtube_title}" value="${esc(s.youtube.title)}" placeholder="Title">${counter(lim.youtube_title)}
        <label class="sr" for="t-yt-desc">YouTube description</label>
        <textarea id="t-yt-desc" rows="7" data-max="${lim.youtube_description}">${esc(s.youtube.description)}</textarea>${counter(lim.youtube_description)}`;
    } else {
      const text = s[p.id] || "";
      body = text || p.id !== "linkedin" ? `<textarea id="t-${p.id}" rows="${p.id === "linkedin" ? 8 : 7}" data-max="${lim[p.id]}" aria-label="${esc(p.name)} text">${esc(text)}</textarea>${counter(lim[p.id])}`
        : `<p class="muted">No text was found for this platform.</p>`;
    }
    const copies = p.id === "youtube"
      ? `<button type="button" class="btn" data-copy="t-yt-title">Copy title</button><button type="button" class="btn" data-copy="t-yt-desc">Copy description</button>`
      : (body.includes("<textarea") ? `<button type="button" class="btn" data-copy="t-${p.id}">Copy ${p.id === "x" ? "post" : "caption"}</button>` : "");
    const video = vf ? `<button type="button" class="btn" data-reveal="${esc(vf)}">Show video in folder</button>
        <a class="btn" href="${mediaUrl(vf)}" download="${esc(vf)}">Download video</a>` : `<span class="muted">No video file found.</span>`;
    const buffer = NETS.some(n => n[0] === p.id);
    return `<section class="sbox pf" data-p="${p.id}" role="tabpanel" id="panel-${p.id}" aria-labelledby="tab-${p.id}" hidden>
      <div class="pf-h"><h3>${esc(p.name)}</h3>
        <span class="chip">${vt ? (vt === "vertical" ? "Vertical video" : "Landscape video") : "No video"}</span>
        ${vt && vt !== p.video ? `<span class="chip warn">${p.video} version wasn't rendered</span>` : ""}</div>
      ${warningsFor(p.id).map(w => `<div class="notice warn" style="margin:0 0 10px">${esc(w)}</div>`).join("")}
      ${derived ? `<div class="notice warn" style="margin:0 0 10px">This text was copied from the TikTok caption and the clip title, because this clip's copy was written before ${p.name} had its own. Edit it to suit.</div>` : ""}
      ${body}
      ${p.id === "linkedin" ? `<label class="field"><span>Full episode link, for the first comment (saved on this computer)</span>
          <input id="slink" type="text" value="${esc(epLink)}" placeholder="https://youtube.com/..." autocomplete="off"></label>
        <div class="fc"><strong>First comment</strong><span class="muted" id="fc-text"></span><button type="button" class="btn" id="fc-copy">Copy link</button></div>` : ""}
      <div class="pf-actions">${copies}${video}</div>
      <div class="pf-actions pf-go">${buffer ? `<button type="button" class="btn primary" data-sched="${p.id}">Schedule with Buffer</button>` : ""}
        <button type="button" class="btn ${buffer ? "" : "primary"}" data-open="${p.id}">Open ${esc(p.open)}</button></div>
      <p class="muted pf-how">${esc(p.how)}</p></section>`;
  }

  dlg.innerHTML = `
    <div class="dlg-h share-h"><div class="share-top"><div><h2>Share: ${esc(c.title)}</h2>
        <p class="muted">Pick a platform to see its post. Post it yourself, or send it through Buffer.</p></div>
        <button type="button" class="btn" id="sclose" aria-label="Close this window">Close</button></div>
      <div class="tabbar" role="tablist" aria-label="Platforms">${TABS.map(([id, name]) => `<button type="button" role="tab" id="tab-${id}" data-tab="${id}" aria-controls="panel-${id}" aria-selected="false">
        ${icon(id)}<span>${name}</span>${warningsFor(id).length ? `<i class="dot" title="Something to check"></i>` : ""}</button>`).join("")}</div></div>
    ${c.copy ? "" : `<div class="notice warn" style="margin-top:0">No post copy was found for this clip, so the text boxes are empty.</div>`}
    ${general.map(w => `<div class="notice warn" style="margin:0 0 10px">${esc(w)}</div>`).join("")}
    ${SHARE_PLATFORMS.filter(p => on(p.id)).map(panel).join("")}
    <section class="sbox" id="panel-schedule" role="tabpanel" aria-labelledby="tab-schedule" hidden><h3>Schedule in Buffer</h3>
      <div id="spub-body" class="muted">Loading…</div></section>`;

  function show(id) {
    if (!TABS.some(t => t[0] === id)) id = TABS[0][0];
    TABS.forEach(([t]) => { dlg.querySelector(`#panel-${t}`).hidden = t !== id; dlg.querySelector(`#tab-${t}`).setAttribute("aria-selected", t === id); });
    lsSet("sharetab", id); dlg.scrollTop = 0;
  }
  dlg.querySelectorAll("[data-tab]").forEach(b => {
    b.onclick = () => show(b.dataset.tab);
    b.onkeydown = e => {                                     // arrow keys move between tabs
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      const i = TABS.findIndex(t => t[0] === b.dataset.tab), n = TABS[(i + (e.key === "ArrowRight" ? 1 : TABS.length - 1)) % TABS.length][0];
      show(n); dlg.querySelector(`#tab-${n}`).focus();
    };
  });

  /* ---- Buffer: save as draft, add to the channel's next slot, or pick a time */
  const pad = n => String(n).padStart(2, "0");
  const localInput = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const whenText = iso => { try { return new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); } catch { return iso; } };
  const sentText = w => w.draft ? "Draft in Buffer" : w.due_at ? "Scheduled " + whenText(w.due_at) : "In Buffer queue";
  const MODES = {
    draft: ["Save drafts in Buffer", "Drafts wait in Buffer so you can look at them there. Nothing is posted."],
    queue: ["Add to Buffer queue", "Each post takes that channel's next open time slot in Buffer. Set those slots (Buffer suggests good times) under the channel's posting schedule in Buffer."],
    schedule: ["Schedule in Buffer", "Buffer posts at the time you pick. The free plan holds 10 scheduled posts per channel."],
  };
  let wantOnly = null;                                       // set when a platform tab's button sends you here
  function tickOnly() {
    if (!wantOnly) return;
    dlg.querySelectorAll("[data-pn]").forEach(cb => { if (!cb.disabled) cb.checked = cb.dataset.pn === wantOnly; });
  }
  function markSent(past) {
    NETS.forEach(([id]) => dlg.querySelector(`#tab-${id}`).classList.toggle("sent", !!(past[id] && past[id].ok)));
  }

  async function loadPublish() {
    const box = $d("spub-body");
    let pv, rec;
    try { [pv, rec] = await Promise.all([api("/api/publishing"), api(`/api/episodes/${encodeURIComponent(eid)}/publishing`)]); }
    catch (e) { box.textContent = e.message; return; }
    const past = rec[`clip_${pad(c.n)}`] || {};
    markSent(past);
    if (!pv.buffer.connected || !pv.r2.configured) {
      box.innerHTML = `<p>Scheduling isn't set up yet. ${pv.buffer.connected ? "" : "Buffer isn't connected. "}${pv.r2.configured ? "" : "Video hosting isn't set up. "}</p>
        <p><a class="btn primary" href="#/publishing" id="spub-go">Open the Publishing page</a></p>`;
      $d("spub-go").onclick = () => dlg.close();
      return;
    }
    const tomorrow = new Date(Date.now() + 864e5); tomorrow.setHours(9, 0, 0, 0);
    let mode = MODES[lsGet("pubmode")] ? lsGet("pubmode") : "draft";
    box.className = "";
    box.innerHTML = `
      <p class="muted">Uses the text on each platform's tab. Times use this computer's time zone (${esc(Intl.DateTimeFormat().resolvedOptions().timeZone)}).</p>
      <div class="pub-rows">${NETS.map(([id, name, kind]) => {
        const ready = pv.ready[id], was = past[id];
        const have = k => !!c.files[k];
        const saved = lsGet("pubvid:" + id);
        const pick = [saved, kind, kind === "vertical" ? "landscape" : "vertical"].find(k => (k === "vertical" || k === "landscape") && have(k)) || kind;
        const seg = ["vertical", "landscape"].map(k => `<button type="button" data-vid="${k}" aria-pressed="${k === pick}" ${have(k) ? "" : `disabled title="This version wasn't rendered"`}>${k === "vertical" ? "Vertical" : "Landscape"}</button>`).join("");
        return `<div class="pub-line" data-net="${id}"><label class="check pub-row"><input type="checkbox" data-pn="${id}" ${ready ? "checked" : "disabled"}>
          <span class="net-ic ${id}">${icon(id)}</span><span><strong>${name}</strong> ${was && was.ok ? `<span class="chip ok">${esc(sentText(was))}</span>` : ""}
          ${ready ? "" : `<span class="muted"> Choose a ${name} channel on the Publishing page first.</span>`}</span></label>
          <div class="seg vsel" role="group" aria-label="${name} video shape">${seg}</div></div>`;
      }).join("")}</div>
      <div class="seg three" role="group" aria-label="When to post" style="margin:12px 0">
        <button type="button" data-pm="draft">Save as draft</button>
        <button type="button" data-pm="queue">Next best slot</button>
        <button type="button" data-pm="schedule">Pick a time</button></div>
      <p class="muted" id="pm-help" style="margin:0 0 8px"></p>
      <div id="pm-when" hidden><label for="pdue" class="muted">Post at</label>
        <input id="pdue" type="datetime-local" value="${localInput(tomorrow)}"></div>
      <p style="margin-top:12px"><button type="button" class="btn primary" id="spub-send"></button></p>
      <div id="spub-out" role="status"></div>
      ${Object.values(past).some(p => p.ok) ? `<p class="muted" style="font-size:13px">Sending again makes a new post. Delete the older one in Buffer if you don't want both.</p>` : ""}`;
    tickOnly();
    box.querySelectorAll("[data-vid]").forEach(b => b.onclick = () => {
      const line = b.closest(".pub-line");
      line.querySelectorAll("[data-vid]").forEach(x => x.setAttribute("aria-pressed", x === b));
      lsSet("pubvid:" + line.dataset.net, b.dataset.vid);
    });
    function setMode(m) {
      mode = m; lsSet("pubmode", m);
      box.querySelectorAll("[data-pm]").forEach(x => x.setAttribute("aria-pressed", x.dataset.pm === m));
      $d("pm-when").hidden = m !== "schedule";
      $d("pm-help").textContent = MODES[m][1];
      $d("spub-send").textContent = MODES[m][0];
    }
    box.querySelectorAll("[data-pm]").forEach(b => b.onclick = () => setMode(b.dataset.pm));
    setMode(mode);
    $d("spub-send").onclick = async () => {
      const picks = [...box.querySelectorAll("[data-pn]:checked")].map(x => x.dataset.pn);
      if (!picks.length) { toast("Choose at least one platform."); return; }
      let due = null;
      if (mode === "schedule") {
        const d = new Date($d("pdue").value);
        if (isNaN(d)) { toast("Pick a date and time."); return; }
        due = d.toISOString();
      }
      const shape = n => (box.querySelector(`[data-net="${n}"] [data-vid][aria-pressed="true"]`) || {}).dataset?.vid;
      const items = picks.map(n => ({ network: n, mode, due_at: due, video: shape(n), text: ($d("t-" + n) || {}).value || "" }));
      const btn = $d("spub-send"); btn.setAttribute("aria-disabled", "true"); btn.textContent = "Sending…";
      const out = $d("spub-out"); out.innerHTML = "";
      try {
        const res = await sendWithBar(`/api/episodes/${encodeURIComponent(eid)}/publish`, { clip: c.n, items }, out);
        out.innerHTML = Object.entries(res).map(([n, r]) => {
          const nm = (NETS.find(x => x[0] === n) || [n, n])[1];
          const what = r.draft ? "saved as a draft in Buffer." : r.queued ? (r.due_at ? "queued for " + esc(whenText(r.due_at)) + "." : "added to the Buffer queue.") : "scheduled for " + esc(whenText(r.due_at)) + ".";
          return r.ok ? `<div class="notice ok">✓ ${nm}: ${what}</div>` : `<div class="notice err">✕ ${nm}: ${esc(r.error)}</div>`;
        }).join("");
        refreshSent();
      } catch (e) { out.innerHTML = `<div class="notice err">${esc(e.message)}</div>`; }
      btn.textContent = MODES[mode][0]; btn.removeAttribute("aria-disabled");
    };
  }
  async function refreshSent() {   // update the "already sent" chips and tab ticks without wiping the result messages
    try {
      const rec = await api(`/api/episodes/${encodeURIComponent(eid)}/publishing`);
      const past = rec[`clip_${pad(c.n)}`] || {};
      markSent(past);
      dlg.querySelectorAll("[data-pn]").forEach(cb => {
        const lab = cb.closest("label"); lab.querySelectorAll(".chip.ok").forEach(x => x.remove());
        const was = past[cb.dataset.pn];
        if (was && was.ok) lab.querySelector("strong").insertAdjacentHTML("afterend", ` <span class="chip ok">${esc(sentText(was))}</span>`);
      });
    } catch { /* the messages above already say what happened */ }
  }

  const linkText = () => { if ($d("fc-text")) $d("fc-text").textContent = epLink ? " " + epLink : " Add the episode link above, then copy it here."; };
  const count = el => {
    const out = el.nextElementSibling; if (!out || !out.classList.contains("cnt")) return;
    const max = +el.dataset.max, n = el.value.length;
    out.textContent = `${n} / ${max}`; out.classList.toggle("over", n > max);
  };

  if ($d("slink")) $d("slink").oninput = e => { epLink = e.target.value.trim(); lsSet("episodeLink", epLink); linkText(); };
  dlg.querySelectorAll("textarea[data-max], input[data-max]").forEach(el => { count(el); el.addEventListener("input", () => { count(el); if (el.id === "t-x") xs[xi] = el.value; }); });
  dlg.querySelectorAll("[data-x]").forEach(b => b.onclick = () => {
    xi = +b.dataset.x; $d("t-x").value = xs[xi]; count($d("t-x"));
    dlg.querySelectorAll("[data-x]").forEach(x => x.setAttribute("aria-pressed", x === b));
  });
  dlg.querySelectorAll("[data-copy]").forEach(b => b.onclick = () => copyText($d(b.dataset.copy).value, b));
  const fc = $d("fc-copy"); if (fc) fc.onclick = () => epLink ? copyText(epLink, fc) : toast("Add the episode link first.");
  dlg.querySelectorAll("[data-reveal]").forEach(b => b.onclick = async () => {
    try { await post(`/api/episodes/${encodeURIComponent(eid)}/reveal`, { file: b.dataset.reveal }); } catch (e) { toast(e.message); }
  });
  dlg.querySelectorAll("[data-open]").forEach(b => b.onclick = () => {
    const p = SHARE_PLATFORMS.find(x => x.id === b.dataset.open);
    window.open(p.url(p.id === "x" && $d("t-x") ? $d("t-x").value : ""), "_blank", "noopener,noreferrer");
  });
  dlg.querySelectorAll("[data-sched]").forEach(b => b.onclick = () => { wantOnly = b.dataset.sched; tickOnly(); show("schedule"); });
  if (NETS.length) dlg.querySelector("#tab-schedule").addEventListener("click", () => { wantOnly = null; });
  $d("sclose").onclick = () => dlg.close();
  dlg.onclick = e => { if (e.target === dlg) dlg.close(); };
  linkText();
  show(lsGet("sharetab") || "tiktok");
  dlg.showModal();
  if (NETS.length) loadPublish();
}

/* ------------------------------------------------------------------ publishing: connect Buffer and video hosting */
async function viewPublishing() {
  const ALL = [["x", "X"], ["instagram", "Instagram"], ["tiktok", "TikTok"]];
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  let pv = await api("/api/publishing");

  function draw() {
    const b = pv.buffer, r = pv.r2, done = b.connected && r.configured;
    const chosen = ALL.filter(([n]) => pv.ready[n]).length;
    const ps = (ok, name, text) => `<div class="ps ${ok ? "ok" : ""}"><i aria-hidden="true">${ok ? "✓" : "•"}</i><span><strong>${name}</strong><small>${text}</small></span></div>`;
    view.innerHTML = `
    <header class="page-h"><h1>Publishing</h1>
      <p class="lead">Send clips to Buffer as drafts, or schedule them. LinkedIn and YouTube stay on the Share window. Times use this computer's time zone (${esc(tz)}).</p></header>
    <div class="pstrip" aria-label="Setup status">
      ${ps(b.connected, "Buffer", b.connected ? "Connected" : "Not connected")}
      ${ps(r.configured, "Video hosting", r.configured ? "Cloudflare R2 ready" : "Not set up")}
      ${ps(chosen === 3, "Channels", chosen + " of 3 chosen")}
    </div>
    <div class="pstack ${done ? "ready" : ""}">

    <details class="sbox setup" ${b.connected && chosen === 3 ? "" : "open"}><summary><h3>1. Connect Buffer ${b.connected ? `<span class="chip ok">Connected</span>` : `<span class="chip">Not connected</span>`}</h3></summary>
      ${b.connected ? `
        <p class="muted">Account: <strong>${esc(b.organization.name || "")}</strong>. Key ending ${esc(b.key_tail)}, saved only on this computer.</p>
        <h4 style="margin:12px 0 6px">Which Buffer channel is each platform?</h4>
        <div class="map-rows">${ALL.map(([n, name]) => {
          const opts = b.channels.filter(c => c.network === n);
          return `<label class="map-row"><span>${name}</span><select data-map="${n}">
            <option value="">${opts.length ? "Choose a channel" : "No " + name + " channel in Buffer"}</option>
            ${opts.map(c => `<option value="${esc(c.id)}" ${b.mapping[n] === c.id ? "selected" : ""} ${c.usable ? "" : "disabled"}>${esc(c.label)}${c.usable ? "" : " (disconnected)"}</option>`).join("")}</select></label>`;
        }).join("")}</div>
        <p class="pf-actions" style="margin-top:12px"><button class="btn primary" id="pmap">Save channels</button>
          <button class="btn" id="pbuf-new">Use a different key</button>
          <button class="btn" id="pbuf-off">Disconnect Buffer</button></p>`
      : `<ol class="how">
          <li>In Buffer, connect your X, Instagram and TikTok channels. Instagram must be a Business or Creator account.</li>
          <li>Open <a href="https://publish.buffer.com/settings/api" target="_blank" rel="noopener noreferrer">Buffer, Settings, API</a> and create a key.</li>
          <li>Paste it here once. It's checked with Buffer, then saved only on this computer.</li></ol>
        <div class="field"><label for="bkey">Buffer key</label>
          <input id="bkey" type="password" autocomplete="off" spellcheck="false" placeholder="Paste the key"></div>
        <p><button class="btn primary" id="bconnect">Connect Buffer</button></p>`}
      <div id="bmsg" role="status"></div></details>

    <details class="sbox setup" ${r.configured ? "" : "open"}><summary><h3>2. Video hosting (Cloudflare R2) ${r.configured ? `<span class="chip ok">Set up</span>` : `<span class="chip">Not set up</span>`}</h3></summary>
      <p class="muted">Buffer can't take a file from this computer. It downloads each video from a link, so the clip is copied to your own Cloudflare R2 bucket first. Only clips you send are uploaded.</p>
      <details ${r.configured ? "" : "open"}><summary>How to set it up in Cloudflare</summary>
        <ol class="how">
          <li>In Cloudflare, open <strong>R2 object storage</strong> and subscribe (the free allowance is 10 GB).</li>
          <li>Create a bucket, for example <code>my-clips</code>.</li>
          <li>Open the bucket, Settings, and switch on the <strong>Public development URL</strong> (testing) or connect a custom domain you own (better for regular use). Copy that https link.</li>
          <li>On the R2 overview page, copy your <strong>Account ID</strong>, then press <strong>Manage API tokens</strong>, create a token with <strong>Object Read &amp; Write</strong> for this bucket, and copy the <strong>Access Key ID</strong> and <strong>Secret Access Key</strong> (shown once).</li>
        </ol></details>
      <div class="grid2">
        <div class="field"><label for="r-acc">Account ID</label><input id="r-acc" value="${esc(r.account_id)}" autocomplete="off"></div>
        <div class="field"><label for="r-bucket">Bucket name</label><input id="r-bucket" value="${esc(r.bucket)}" autocomplete="off"></div>
        <div class="field wide"><label for="r-pub">Public link of the bucket</label><input id="r-pub" value="${esc(r.public_base)}" placeholder="https://pub-xxxx.r2.dev" autocomplete="off"></div>
        <div class="field"><label for="r-key">Access Key ID</label><input id="r-key" autocomplete="off" placeholder="${r.access_key_id_tail ? "Saved, ending " + esc(r.access_key_id_tail) + ". Leave blank to keep." : ""}"></div>
        <div class="field"><label for="r-sec">Secret Access Key</label><input id="r-sec" type="password" autocomplete="off" placeholder="${r.secret_saved ? "Saved. Leave blank to keep." : ""}"></div>
      </div>
      <p class="pf-actions" style="margin-top:12px"><button class="btn primary" id="r-save">Save hosting</button>
        <button class="btn" id="r-test" ${r.configured ? "" : 'aria-disabled="true"'}>Test hosting</button>
        ${r.configured ? `<button class="btn" id="r-off">Remove hosting</button>` : ""}</p>
      <div id="rmsg" role="status"></div></details>

    <section class="sbox own" id="own"><h3>${done ? "Post a video from this computer" : "3. Post a video from this computer"}</h3>
      ${!(b.connected && r.configured) ? `<p class="muted">Finish steps 1 and 2 first.</p>` : `
      <p class="muted">Any MP4 or MOV, not only the app's clips. It goes through the same hosting and Buffer.</p>
      <p class="pf-actions"><button class="btn" id="o-pick">Choose a video…</button><span id="o-info" class="muted"></span></p>
      <div id="o-form" hidden>
        <div class="pub-rows">${ALL.slice().reverse().map(([n, name]) => `
          <div class="own-net"><label class="check"><input type="checkbox" data-on="${n}" ${pv.ready[n] ? "checked" : "disabled"}>
            <span><strong>${name}</strong>${pv.ready[n] ? "" : ` <span class="muted">Choose a ${name} channel in step 1.</span>`}</span></label>
            <textarea rows="3" data-ot="${n}" aria-label="${name} text" placeholder="Text for ${name}" ${pv.ready[n] ? "" : "disabled"}></textarea></div>`).join("")}</div>
        <div class="seg three" role="group" aria-label="When to post" style="margin:10px 0">
          <button type="button" data-om="draft" aria-pressed="true">Save as draft</button>
          <button type="button" data-om="queue" aria-pressed="false">Next best slot</button>
          <button type="button" data-om="schedule" aria-pressed="false">Pick a time</button></div>
        <div id="o-when" hidden><label for="o-due" class="muted">Post at</label> <input id="o-due" type="datetime-local" style="max-width:260px"></div>
        <label class="check" style="margin-top:10px"><input type="checkbox" id="o-ok"><span>I checked the text. Any numbers, titles or claims in it are true.</span></label>
        <p style="margin-top:12px"><button class="btn primary" id="o-send">Send to Buffer</button></p>
        <div id="o-out" role="status"></div></div>`}</section>

    <section class="sbox info-box"><h3>What happens when you send a clip</h3>
      <ul class="plain"><li>Drafts appear in Buffer for you to check. Nothing posts.</li>
        <li><strong>Next best slot</strong> uses each channel's posting schedule in Buffer.</li>
        <li>X takes up to 140 seconds, Instagram Reels and TikTok accept the vertical video.</li>
        <li>Buffer's free plan holds 10 scheduled posts per channel.</li></ul></section>
    </div>`;
    wire();
  }

  const busy = (btn, text, fn) => async () => {
    const old = btn.textContent; btn.setAttribute("aria-disabled", "true"); btn.textContent = text;
    try { await fn(); } finally { btn.textContent = old; btn.removeAttribute("aria-disabled"); }
  };
  const msg = (id, kind, html) => { const el = document.getElementById(id); if (el) el.innerHTML = html ? `<div class="notice ${kind}">${html}</div>` : ""; };

  function wire() {
    const $ = id => document.getElementById(id);
    if ($("bconnect")) $("bconnect").onclick = busy($("bconnect"), "Checking with Buffer…", async () => {
      try { pv = await post("/api/publishing/buffer", { key: $("bkey").value }); draw(); msg("bmsg", "ok", "Connected. Now choose which channel is which."); }
      catch (e) { msg("bmsg", "err", esc(e.message)); }
    });
    if ($("pmap")) $("pmap").onclick = busy($("pmap"), "Saving…", async () => {
      const m = {}; document.querySelectorAll("[data-map]").forEach(s => { if (s.value) m[s.dataset.map] = s.value; });
      try { pv = await post("/api/publishing/buffer/map", m); draw(); msg("bmsg", "ok", "Channels saved."); } catch (e) { msg("bmsg", "err", esc(e.message)); }
    });
    if ($("pbuf-off")) $("pbuf-off").onclick = async () => {
      if (!confirm("Disconnect Buffer? The saved key is removed from this computer.")) return;
      pv = await post("/api/publishing/forget", { what: "buffer" }); draw();
    };
    if ($("pbuf-new")) $("pbuf-new").onclick = async () => { pv = await post("/api/publishing/forget", { what: "buffer" }); draw(); };
    $("r-save").onclick = busy($("r-save"), "Saving…", async () => {
      try {
        pv = await post("/api/publishing/r2", { account_id: $("r-acc").value, bucket: $("r-bucket").value, public_base: $("r-pub").value,
                                                 access_key_id: $("r-key").value, secret_access_key: $("r-sec").value });
        draw(); msg("rmsg", "ok", "Saved. Press Test hosting to check it.");
      } catch (e) { msg("rmsg", "err", esc(e.message)); }
    });
    $("r-test").onclick = busy($("r-test"), "Testing…", async () => {
      if (!pv.r2.configured) { msg("rmsg", "warn", "Fill in every field and press Save hosting first."); return; }
      try {
        const t = await post("/api/publishing/r2/test");
        msg("rmsg", t.ok ? "ok" : "err", t.steps.map(s => `${s.ok ? "✓" : "✕"} ${esc(s.step)}${s.detail ? ": " + esc(s.detail) : ""}`).join("<br>") + (t.ok ? "<br><strong>Hosting works.</strong>" : ""));
      } catch (e) { msg("rmsg", "err", esc(e.message)); }
    });
    if ($("r-off")) $("r-off").onclick = async () => {
      if (!confirm("Remove hosting? The saved Cloudflare keys are deleted from this computer.")) return;
      pv = await post("/api/publishing/forget", { what: "r2" }); draw();
    };
    wireOwn();
  }

  /* ---- post a video picked from this computer */
  function wireOwn() {
    const $ = id => document.getElementById(id);
    if (!$("o-pick")) return;
    let path = null, mode = "draft";
    const pad = n => String(n).padStart(2, "0");
    const t = new Date(Date.now() + 864e5); t.setHours(9, 0, 0, 0);
    $("o-due").value = `${t.getFullYear()}-${pad(t.getMonth() + 1)}-${pad(t.getDate())}T${pad(t.getHours())}:${pad(t.getMinutes())}`;
    $("o-pick").onclick = busy($("o-pick"), "Waiting for the file window…", async () => {
      try {
        const r = await post("/api/pick-file"); if (!r.path) return;
        const i = await api("/api/probe?path=" + encodeURIComponent(r.path));
        if (!/\.(mp4|mov)$/i.test(i.name)) { toast("Buffer takes MP4 or MOV videos. Convert this one first."); return; }
        path = i.path;
        const tall = i.height > i.width;
        $("o-info").textContent = ` ${i.name} · ${Math.round(i.duration)} s · ${i.width}×${i.height} · ${i.size_mb} MB` +
          (i.duration > 140 ? ". Too long for X (140 s max)" : "") + (!tall ? ". Landscape: TikTok and Instagram Reels work best with vertical" : "");
        $("o-form").hidden = false;
      } catch (e) { toast(e.message); }
    });
    document.querySelectorAll("[data-om]").forEach(b => b.onclick = () => {
      mode = b.dataset.om;
      document.querySelectorAll("[data-om]").forEach(x => x.setAttribute("aria-pressed", x === b));
      $("o-when").hidden = mode !== "schedule";
    });
    $("o-send").onclick = busy($("o-send"), "Sending…", async () => {
      if (!$("o-ok").checked) { toast("Tick the box to confirm the text is checked."); return; }
      const picks = [...document.querySelectorAll("[data-on]:checked")].map(x => x.dataset.on);
      if (!picks.length) { toast("Choose at least one platform."); return; }
      let due = null;
      if (mode === "schedule") { const d = new Date($("o-due").value); if (isNaN(d)) { toast("Pick a date and time."); return; } due = d.toISOString(); }
      const items = picks.map(n => ({ network: n, mode, due_at: due, text: document.querySelector(`[data-ot="${n}"]`).value }));
      try {
        const res = await sendWithBar("/api/publishing/post", { path, items, confirmed: true }, $("o-out"));
        $("o-out").innerHTML = Object.entries(res).map(([n, r]) => {
          const nm = (ALL.find(x => x[0] === n) || [n, n])[1];
          return r.ok ? `<div class="notice ok">✓ ${nm}: ${r.draft ? "saved as a draft in Buffer." : r.due_at ? "set for " + esc(new Date(r.due_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })) + "." : "added to the Buffer queue."}</div>` : `<div class="notice err">✕ ${nm}: ${esc(r.error)}</div>`;
        }).join("");
      } catch (e) { $("o-out").innerHTML = `<div class="notice err">${esc(e.message)}</div>`; }
    });
  }
  draw();
}

/* ------------------------------------------------------------------ models: choose a free online model, add its key */
const FIT = { good: "Good fit", ok: "Usable, with caveats", no: "Not usable here" };

async function viewModels() {
  view.innerHTML = `
  <header class="page-h"><h1>Models</h1>
    <p class="lead">Choose where the language part of the work runs: your own model on this computer, or a free online model service. Everything else (speech to text, video, images) always stays on this computer.</p></header>
  <div class="stack">
    <section class="card" id="mcur"></section>
    <section class="card" id="mlight"></section>
    <section class="card" id="mnote"></section>
    <section id="msug"></section>
    <section id="mlist"></section>
  </div>
  <dialog id="msetup" aria-label="Set up a model"></dialog>`;
  const $ = id => document.getElementById(id);
  let data = null, q = "", usableOnly = true;

/* Lighter PC: one switch, plus the one-time download it needs */
  function drawLight(l) {
    $("mlight").innerHTML = `<h2>This computer</h2>
      <div class="modes" role="radiogroup" aria-label="How hard this computer works">
        <label class="mode ${l.on ? "" : "on"}"><input type="radio" name="ml" value="" ${l.on ? "" : "checked"}><span><strong>Full quality</strong><small>Best speech recognition${l.pictures ? " and generated pictures" : ""}. ${l.pictures ? "Needs an NVIDIA card with about 8 GB or more." : "Needs an NVIDIA card with about 4 GB or more."}</small></span></label>
        <label class="mode ${l.on ? "on" : ""}"><input type="radio" name="ml" value="1" ${l.on ? "checked" : ""}><span><strong>Lighter PC</strong><small>For computers without a strong graphics card. Smaller speech model${l.pictures ? ", no generated pictures" : ""}. Long videos take a while.</small></span></label></div>
      ${!l.ready ? `<div class="notice warn">The speech model isn't on this computer yet: ${esc(l.size)} from Hugging Face. You download it once.
        <div class="actions" style="margin-top:10px"><button type="button" class="btn" id="ldl" ${l.downloading ? "disabled" : ""}>${l.downloading ? "Downloading…" : "Download"}</button></div></div>` : ""}
      ${l.error ? `<div class="notice err">${esc(l.error)}</div>` : ""}
      ${l.on ? `<p class="muted" style="margin-top:12px;font-size:14px">Tip: an Online model does the thinking elsewhere, which helps a lot on a small computer.</p>` : ""}`;
    $("mlight").querySelectorAll("[name=ml]").forEach(r => r.onchange = async () => {
      try { drawLight((await post("/api/settings/light", { on: !!r.value })).light); window.dispatchEvent(new Event("modechange")); } catch (e) { toast(e.message); }
    });
    const wait = () => later(async () => { try { const n = (await api("/api/settings")).light; if (!n.downloading && $("mlight")) { stopTimers(); drawLight(n); } } catch { /* try again */ } }, 3000);
    if (l.downloading && !drawLight.waiting) { drawLight.waiting = true; onCleanup(() => { drawLight.waiting = false; }); wait(); }
    if ($("ldl")) $("ldl").onclick = async () => { try { drawLight((await post("/api/settings/light/download")).light); } catch (e) { toast(e.message); } };
  }

  async function load(refresh) {
    data = refresh ? await post("/api/models/refresh") : await api("/api/models");
    await loadSettings();
    draw();
  }

  function draw() {
    const s = SETTINGS, d = data, hide = s.prefs.hide_training;
    const o = s.online;
    drawLight(s.light);
    if (EDITION.public) $("msug").after($("mlight"));      // newcomers need the free models first
    $("mcur").innerHTML = `
      <h2>Where it runs</h2>
      <div class="modes" role="radiogroup" aria-label="Where the language model runs">
        <label class="mode ${s.mode === "offline" ? "on" : ""}"><input type="radio" name="mm" value="offline" ${s.mode === "offline" ? "checked" : ""}>
          <span><strong>Offline</strong><small>Your own model on this computer (${esc(s.local_model)}). Your video, its transcript and your posts stay here, unless you send a clip yourself. The app still goes online to check for free models${EDITION.updates ? " and updates" : ""}.</small></span></label>
        <label class="mode ${s.mode === "online" ? "on" : ""}"><input type="radio" name="mm" value="online" ${s.mode === "online" ? "checked" : ""}>
          <span><strong>Online</strong><small>${s.online_ready
            ? `${esc(o.display || o.model)} on ${esc(o.provider)}. Your text goes to that service. Your video and its sound stay here.`
            : "A free model service. Choose a model below and add its key first."}</small></span></label>
      </div>
      <hr class="rule">
      <div class="row" style="align-items:center">
        <p class="muted" style="font-size:14px">${d.fetched
          ? `List checked ${ago(d.fetched)} · ${d.counts.models} models from ${d.counts.providers} providers · ${d.counts.usable} work with this app`
          : "The list hasn't been checked yet."}</p>
        <button type="button" class="btn" id="mcheck">Check now</button>
      </div>
      ${d.error ? `<div class="notice warn">${esc(d.error)}</div>` : ""}
      ${d.diff && d.diff.added && d.diff.added.length ? `<div class="notice ok"><strong>New since the last check:</strong> ${d.diff.added.slice(0, 8).map(a => `<span class="chip">${esc(a.name)} · ${esc(a.provider)}</span>`).join(" ")}${d.diff.added.length > 8 ? ` and ${d.diff.added.length - 8} more` : ""}</div>` : ""}
      ${d.first_check ? `<p class="muted" style="margin-top:10px;font-size:13px">This is the first check, so nothing is marked new. From now on, anything that appears gets a NEW tag.</p>` : ""}
      <label class="check"><input type="checkbox" id="pauto" ${s.prefs.auto_check ? "checked" : ""}><span>Check for new models automatically<small>When the app opens and every 12 hours. It only downloads a public list from free.alplab.co. Nothing about you, your videos or your keys is sent.</small></span></label>
      <label class="check"><input type="checkbox" id="phide" ${hide ? "checked" : ""}><span>Hide providers that may train on my text<small>The list flags some free services as using what you send to improve their products.</small></span></label>`;
    $("mnote").innerHTML = `<h2>What goes online</h2>
      <p class="muted">If you use an online model, the <strong style="color:var(--text)">text</strong> of your video goes to that service after you press Start and the speech has been turned into text on this computer. It goes in pieces, once to pick moments and again for each chosen clip. Any guest name, title or X tag you typed in and your Style's instructions go too, and so do the words you search for or use to describe a new Style. The service's own privacy terms apply to that text.</p>
      <p class="muted" style="margin-top:8px">Your video and its sound are never sent to it. A clip is uploaded only when you send it to Buffer yourself. The app also goes online to check for free models${EDITION.updates ? " and updates" : ""}.</p>
      <p class="muted" style="margin-top:8px"> Free keys are personal: keep them to yourself. They are saved only on this PC and are never shown again in full.</p>`;

    document.querySelectorAll('input[name="mm"]').forEach(r => r.onchange = async () => { await setMode(r.value); await load(false); });
    $("mcheck").onclick = async () => { $("mcheck").disabled = true; $("mcheck").textContent = "Checking…"; try { await load(true); } catch (e) { toast(e.message); } };
    $("pauto").onchange = async e => { await post("/api/settings/prefs", { auto_check: e.target.checked }); await load(false); };
    $("phide").onchange = async e => { await post("/api/settings/prefs", { hide_training: e.target.checked }); await load(false); };

    const byKey = {};
    d.providers.forEach(p => p.models.forEach(m => { byKey[m.key] = [p, m]; }));
    $("msug").innerHTML = d.suggested.length ? `<h2 class="sec">${EDITION.public ? "Good free models to start with" : "Worth testing against your " + esc(s.local_model)}</h2>
      ${EDITION.public ? `<p style="margin:-6px 0 8px">Press Set up on one of these. The app shows you where to get its free key. ${EDITION.setup_done ? "" : `When it says it works, <a href="#/welcome">go back to setup</a>.`}</p>` : ""}
      <p class="muted" style="margin:${EDITION.public ? "0" : "-6px"} 0 12px;font-size:14px">Picked by name, release date and size only. The list has no quality scores, so test a model on a real episode before trusting it.</p>
      <div class="sug">${d.suggested.map(x => `<div class="card sug-i"><strong>${esc(x.name)}</strong><span class="muted">${esc(x.provider)}${x.context ? " · " + esc(x.context) + " context" : ""}</span>
        <span class="muted" style="font-size:13px">${EDITION.public ? (x.released ? "Released " + esc(x.released) : "") : esc(x.why)}</span><button type="button" class="btn" data-k="${esc(x.key)}">Set up</button></div>`).join("")}</div>` : "";

    let hidden = 0;
    const rows = d.providers.map(p => {
      const training = p.flags.some(f => f.flag === "training");
      if (hide && training) { hidden++; return ""; }
      const ms = p.models.filter(m => (!usableOnly || m.fit.level !== "no") && (!q || (m.name + " " + p.name).toLowerCase().includes(q)));
      if (!ms.length) return "";
      return `<details class="card prov" ${q ? "open" : ""}><summary>
          <span class="pname">${esc(p.name)}</span>
          <span class="muted pnote">${esc(p.limit_note)}</span>
          <span class="flags">${p.flags.map(f => `<span class="flag" title="${esc(f.text)}">${esc(f.label)}</span>`).join("")}
            <span class="flag ${p.has_key ? "keyed" : ""}">${p.has_key ? "Key saved ✓" : "No key yet"}</span></span></summary>
        <p class="muted" style="font-size:13.5px;margin-top:10px;margin-bottom:4px">${esc(p.limits_detail)}</p>
        ${p.trusted ? "" : `<div class="notice warn">${esc(p.trust_note)}</div>`}
        <div class="mrows">${ms.map(m => `<div class="mrow"><div class="mname"><strong>${esc(m.name)}</strong>${m.new ? ` <span class="badge-new">NEW</span>` : ""}
            <small>${m.context ? esc(m.context) + " context" : ""}${m.released ? " · released " + esc(m.released) : ""}${m.caps.map(c => ` <span class="chip">${esc(c)}</span>`).join("")}</small></div>
          <div class="mfit"><span class="pill fit-${m.fit.level}">${FIT[m.fit.level]}</span>${m.fit.notes.length ? `<small>${m.fit.notes.map(esc).join(" · ")}</small>` : ""}</div>
          <button type="button" class="btn" data-k="${esc(m.key)}" ${m.fit.level === "no" ? "disabled" : ""}>Choose</button></div>`).join("")}</div></details>`;
    }).join("");
    $("mlist").innerHTML = `<h2 class="sec">All free models</h2>
      <div class="filters"><label class="sr" for="mq">Search</label><input id="mq" type="text" placeholder="Search models or providers" value="${esc(q)}" autocomplete="off">
        <label class="check" style="margin:0"><input type="checkbox" id="mus" ${usableOnly ? "checked" : ""}><span>Only models this app can use</span></label></div>
      ${rows || `<div class="card empty"><h2>${d.providers.length ? "Nothing matches" : "No list yet"}</h2><p>${d.providers.length ? "Try a different search." : "Press Check now to download the list."}</p></div>`}
      ${hidden ? `<p class="muted" style="margin-top:12px;font-size:13.5px">${hidden} provider${hidden > 1 ? "s are" : " is"} hidden because ${hidden > 1 ? "they" : "it"} may train on your text. Turn that setting off above to show ${hidden > 1 ? "them" : "it"}.</p>` : ""}`;
    $("mq").oninput = e => { q = e.target.value.trim().toLowerCase(); const pos = e.target.selectionStart; draw(); $("mq").focus(); $("mq").setSelectionRange(pos, pos); };
    $("mus").onchange = e => { usableOnly = e.target.checked; draw(); };
    view.querySelectorAll("button[data-k]").forEach(b => b.onclick = () => { const [p, m] = byKey[b.dataset.k] || []; if (p) openSetup(p, m); });
  }

  /* the setup window: get a key, paste it, find the exact ID, test, use */
  function openSetup(p, m) {
    const dlg = $("msetup");
    const host = u => { try { return new URL(u).host; } catch { return ""; } };
    const saved = SETTINGS.online.provider === p.name && SETTINGS.online.display === m.name ? SETTINGS.online.model : "";
    dlg.innerHTML = `
      <div class="dlg-h"><div><h2>${esc(m.name)}</h2><p class="muted">on ${esc(p.name)} · ${esc(p.limit_note)}</p></div>
        <button type="button" class="btn" id="dclose" aria-label="Close this window">Close</button></div>
      ${p.flags.length ? `<div class="notice warn" style="margin-top:0">${p.flags.map(f => `<div>${esc(f.text)}</div>`).join("")}</div>` : ""}
      <ol class="how">
        <li><h3>1. Get a free key</h3>
          <p class="muted">${esc(p.key_hint)}</p>
          ${p.key_url ? `<a class="btn" href="${esc(p.key_url)}" target="_blank" rel="noopener noreferrer">Open ${esc(host(p.key_url))}</a>
            <small class="muted"> Opens the provider's own site in a new tab. Come back here when you have the key.</small>` : ""}</li>
        <li><h3>2. Paste your key here</h3><div id="keyzone"></div></li>
        <li><h3>3. Model ID</h3>
          <p class="muted">The exact name the provider uses. Press the button and the app looks it up for you.</p>
          <div class="idrow"><input id="mid" type="text" value="${esc(saved || m.name)}" autocomplete="off" spellcheck="false" aria-label="Model ID">
            <button type="button" class="btn" id="findid">Find the exact ID</button></div><div id="idres" class="muted" style="font-size:13.5px;margin-top:8px"></div></li>
        <li><h3>4. Test it</h3>
          <p class="muted">Sends one made-up test message. Nothing of yours is sent.</p>
          <button type="button" class="btn" id="mtest">Test connection</button><p id="mtestres" role="status" style="margin-top:8px"></p></li>
        <li><h3>5. Use it</h3>
          <label class="check" style="margin-top:0"><input type="checkbox" id="mgo" checked><span>Switch to Online now</span></label>
          <div class="actions"><button type="button" class="btn primary" id="muse">Use this model</button></div></li>
      </ol>`;
    const $d = id => dlg.querySelector("#" + id);
    const prov = () => data.providers.find(x => x.name === p.name);

    function keyZone(edit) {
      const pv = prov();
      if (pv.has_key && !edit) {
        $d("keyzone").innerHTML = `<p><span class="flag keyed">Key saved ✓</span> <span class="muted">ends in ${esc(pv.key_last4)}</span></p>
          <button type="button" class="btn" id="krep">Replace</button> <button type="button" class="btn danger" id="kdel">Remove</button>`;
        $d("krep").onclick = () => keyZone(true);
        $d("kdel").onclick = async () => {
          if (!confirm("Remove the saved key for " + p.name + "?")) return;
          try { await post("/api/settings/key/delete", { provider: p.name }); await load(false); keyZone(); } catch (e) { toast(e.message); }
        };
      } else {
        $d("keyzone").innerHTML = `<div class="idrow"><input id="kin" type="password" autocomplete="off" spellcheck="false" placeholder="Paste the key" aria-label="API key">
          <button type="button" class="btn" id="ksave">Save key</button></div>
          <small class="muted">Saved only on this computer. It is never shown again in full.</small>`;
        $d("ksave").onclick = async () => {
          const key = $d("kin").value;
          $d("ksave").disabled = true;
          try { await post("/api/settings/key", { provider: p.name, key }); await load(false); keyZone(); toast("Key saved.", "ok"); findId(); }
          catch (e) { toast(e.message); $d("ksave").disabled = false; }
        };
        $d("kin").onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); $d("ksave").click(); } };
        $d("kin").focus();
      }
    }

    async function findId() {
      if (!prov().has_key) { $d("idres").textContent = "Save your key first, then I can look the ID up."; return; }
      $d("idres").textContent = "Looking it up…";
      try {
        const r = await post("/api/models/resolve", { provider: p.name, name: m.name });
        if (r.matches.length) {
          $d("mid").value = r.matches[0];
          $d("idres").innerHTML = (r.matches.length > 1 ? "Other matches: " : "Found it. ") +
            r.matches.slice(1).map(i => `<button type="button" class="chip idpick" data-id="${esc(i)}">${esc(i)}</button>`).join(" ");
        } else {
          $d("idres").innerHTML = `No exact match among ${r.total} models. Pick one or type it: ` +
            r.all.map(i => `<button type="button" class="chip idpick" data-id="${esc(i)}">${esc(i)}</button>`).join(" ");
        }
        dlg.querySelectorAll(".idpick").forEach(b => b.onclick = () => { $d("mid").value = b.dataset.id; });
      } catch (e) { $d("idres").textContent = e.message; }
    }

    $d("dclose").onclick = () => dlg.close();
    $d("findid").onclick = findId;
    $d("mtest").onclick = async () => {
      const out = $d("mtestres"); out.className = "muted"; out.textContent = "Testing…"; $d("mtest").disabled = true;
      try {
        const r = await post("/api/models/test", { provider: p.name, model: $d("mid").value.trim() });
        out.className = r.ok ? "t-ok" : "t-bad";
        out.textContent = r.ok ? `✓ ${r.message} (${r.seconds}s)` : "✕ " + r.message;
      } catch (e) { out.className = "t-bad"; out.textContent = "✕ " + e.message; }
      $d("mtest").disabled = false;
    };
    $d("muse").onclick = async () => {
      const id = $d("mid").value.trim();
      if (!prov().has_key) { toast("Save your key first."); return; }
      if (!id) { toast("Enter the model ID first."); return; }
      try {
        await post("/api/settings/online", { provider: p.name, model: id, display: m.name });
        if ($d("mgo").checked) await post("/api/settings/mode", { mode: "online" });
        await load(false);
        window.dispatchEvent(new Event("modechange"));
        dlg.close();
        toast(`Using ${m.name} on ${p.name}${$d("mgo").checked ? "" : " when you switch to Online"}.`, "ok");
      } catch (e) { toast(e.message); }
    };
    dlg.onclick = e => { if (e.target === dlg) dlg.close(); };   // click outside to close
    keyZone();
    dlg.showModal();
  }

  await load(false);
  if (!data.fetched && !data.error) { try { await load(true); } catch { /* shown by the page */ } }   // first visit: fetch the list
}

route();
