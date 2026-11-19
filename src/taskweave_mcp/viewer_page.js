// TaskWeave session viewer and control center page script (served at /page.js).
// Loaded by viewer_page.html; tests/test_viewer_page_script.py parses it with node, because a syntax
// error anywhere here leaves the page blank.
"use strict";
// The server puts the page's settings (mode, and in the control center the per-run token) in a JSON
// data block in the HTML. It is data, not code, so the page needs no inline script and the
// Content-Security-Policy can allow scripts from this server only (script-src 'self').
const BOOT = (() => {
  const node = document.getElementById("taskweave-boot");
  try { return node ? JSON.parse(node.textContent) : {mode: "viewer"}; } catch (e) { return {mode: "viewer"}; }
})();
const CONTROL = BOOT.mode === "control";
const $ = (s, el=document) => el.querySelector(s);
let view = "jobs", jobsProfile = "";
/* Jobs API paths, pointed at the chosen profile's jobs folder in the control center. */
function api(path, query) {
  const p = new URLSearchParams(query || {});
  if (jobsProfile) p.set("profile", jobsProfile);
  const s = p.toString();
  return path + (s ? "?" + s : "");
}
let listData = {count:0, threads:[], jobs_dir:""}, selected = null, focusJob = null, thread = null;
const raw = new Set();      // "<job_id>:<gpt|claude>" shown as raw text instead of formatted
const opened = new Set();   // "<job_id>:<section>" <details> left open across refreshes

function el(tag, props={}, ...kids) {
  const e = document.createElement(tag);
  for (const [k,v] of Object.entries(props)) {
    if (k === "class") e.className = v; else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v); else e.setAttribute(k, v);
  }
  for (const kid of kids) if (kid != null) e.append(kid);
  return e;
}
const fmtTime = iso => { if (!iso) return "—"; const d = new Date(iso); return isNaN(d) ? iso : d.toLocaleString(); };
const fmtBytes = n => n == null ? "" : n < 1024 ? n + " B" : n < 1048576 ? (n/1024).toFixed(1) + " KB" : (n/1048576).toFixed(1) + " MB";
const fmtCost = c => c != null ? "$" + c.toFixed(3) : null;
function fmtDur(a, b) {
  if (!a || !b) return null; const s = (new Date(b) - new Date(a)) / 1000; if (isNaN(s)) return null;
  return s < 60 ? s.toFixed(0) + "s" : Math.floor(s/60) + "m " + Math.round(s%60) + "s";
}
const chip = (k, v) => v == null || v === "" ? null : el("span", {}, k ? k + " " : "", el("b", {text: String(v)}));

/* ---- tiny, safe markdown renderer: everything is escaped first, no raw HTML ----
   Job reports get no links. Only the Help page's guides (files shipped with TaskWeave) pass a link function,
   which decides what each [text](target) becomes; headings then get ids so #section links can scroll. */
const esc = s => s.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
function inline(s, link) {
  s = esc(s);
  const codes = [];
  s = s.replace(/`([^`]+)`/g, (_, c) => { codes.push(c); return "\u0000" + (codes.length-1) + "\u0000"; });
  if (link) s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, text, href) => link(text, href.replace(/&amp;/g, "&")));
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>").replace(/(^|[^*])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
  return s.replace(/\u0000(\d+)\u0000/g, (_, i) => "<code>" + codes[+i] + "</code>");
}
function markdown(src, link) {
  const inl = s => inline(s, link);
  // Heading ids follow the guide checker's slugify (tests/test_guides.py), so README#section links land.
  const ids = new Map();
  const headingId = t => t.replace(/`([^`]*)`/g, "$1").replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").trim().toLowerCase()
    .replace(/[^\p{L}\p{N}_\s-]/gu, "").replace(/\s+/g, "-");
  const lines = src.replace(/\r\n/g, "\n").split("\n"); const out = []; let i = 0;
  while (i < lines.length) {
    const ln = lines[i];
    if (/^\s*```/.test(ln)) {  // a fence may be indented (a code block inside a numbered step)
      const indent = ln.match(/^\s*/)[0].length;
      const buf = []; i++; while (i < lines.length && !/^\s*```/.test(lines[i])) buf.push(lines[i++]); i++;
      const code = buf.map(l => l.slice(Math.min(indent, l.match(/^\s*/)[0].length)));
      out.push("<pre><code>" + esc(code.join("\n")) + "</code></pre>"); continue;
    }
    let m;
    if ((m = ln.match(/^(#{1,4})\s+(.*)$/))) {
      let id = "";
      const base = link ? headingId(m[2]) : "";
      if (base) {  // GitHub-style anchors, numbered when a heading repeats
        const n = ids.get(base) || 0; ids.set(base, n + 1);
        id = ` id="g-${n ? base + "-" + n : base}"`;
      }
      out.push(`<h${m[1].length}${id}>${inl(m[2])}</h${m[1].length}>`); i++; continue;
    }
    if (/^\s*([-*_])\1\1+\s*$/.test(ln)) { out.push("<hr>"); i++; continue; }
    if (/^\s*>/.test(ln)) { const b=[]; while (i<lines.length && /^\s*>/.test(lines[i])) b.push(lines[i++].replace(/^\s*>\s?/,"")); out.push("<blockquote>"+inl(b.join(" "))+"</blockquote>"); continue; }
    if (/^\s*\|.*\|\s*$/.test(ln) && i+1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i+1])) {
      const row = l => l.trim().replace(/^\||\|$/g,"").split("|").map(c => c.trim());
      let t = "<table><thead><tr>" + row(ln).map(c => "<th>"+inl(c)+"</th>").join("") + "</tr></thead><tbody>"; i += 2;
      while (i<lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) t += "<tr>" + row(lines[i++]).map(c => "<td>"+inl(c)+"</td>").join("") + "</tr>";
      out.push(t + "</tbody></table>"); continue;
    }
    if (/^\s*([-*+]|\d+\.)\s+/.test(ln)) {
      const ordered = /^\s*\d+\./.test(ln); const items = [];
      while (i<lines.length && /^\s*([-*+]|\d+\.)\s+/.test(lines[i])) items.push("<li>"+inl(lines[i++].replace(/^\s*([-*+]|\d+\.)\s+/,""))+"</li>");
      const first = ordered ? parseInt(ln.trim(), 10) : 1;  // a list split by a code block keeps its numbering
      out.push((ordered ? (first > 1 ? `<ol start="${first}">` : "<ol>") : "<ul>") + items.join("") + (ordered?"</ol>":"</ul>")); continue;
    }
    if (!ln.trim()) { i++; continue; }
    const p = []; while (i<lines.length && lines[i].trim() && !/^(\s*```|#{1,4}\s|\s*([-*+]|\d+\.)\s|\s*>|\s*\|)/.test(lines[i])) p.push(lines[i++]);
    out.push("<p>" + inl(p.join(" ")) + "</p>");
  }
  return out.join("\n");
}

/* ---- thread list ---- */
async function loadList() {
  const q = $("#q").value.trim();
  const r = await fetch(api("/api/threads", q ? {q} : {}));
  listData = r.ok ? await r.json() : {count: 0, threads: [], jobs_dir: "(this jobs folder is not available)"};
  if (view === "jobs") renderList();
}
/* The list sits under headings (the server's "sections", newest activity first): one per ChatGPT chat when
   conversation linking is on, its threads oldest first and possibly in several folders, and one per folder
   for threads from no known chat, newest first. A server without "sections" sends folder headings only.
   In the control center each thread has a tick box for Group. */
const picked = new Set();   // thread ids ticked for Group (control center only)
function renderList() {
  const box = $("#list"), n = listData.count;
  const head = el("div", {class:"count"}, el("div", {text: `${n} thread${n===1?"":"s"} — ${listData.jobs_dir}`}));
  if (CONTROL && picked.size) {
    const group = el("button", {text: "Group…", title: "Preview joining the ticked threads into one thread per folder",
      onclick: () => previewMove({action: "group", thread_ids: [...picked]})});
    group.disabled = picked.size < 2;
    head.append(el("div", {class:"movebar"}, el("span", {text: `${picked.size} ticked`}), group,
      el("button", {text: "Clear", onclick: () => { picked.clear(); renderList(); }})));
  }
  box.replaceChildren(head);
  const byId = new Map(listData.threads.map(t => [t.thread_id, t]));
  const sections = listData.sections || listData.folders || [{folder: "", thread_ids: listData.threads.map(t => t.thread_id)}];
  for (const sec of sections) {
    const rows = sec.thread_ids.map(id => byId.get(id)).filter(Boolean);
    if (!rows.length) continue;
    const count = rows.length + (rows.length === 1 ? " thread" : " threads");
    if (sec.kind === "conversation") box.append(el("div", {class:"fhead chat", title: "Threads from one ChatGPT chat, in the order the chat started them"},
      el("span", {text: "Chat started " + fmtTime(sec.started_at)}), el("small", {text: [count, ...(sec.folders || [])].join(" · ")})));
    else if (sec.folder) box.append(el("div", {class:"fhead"}, el("span", {text: sec.folder}), el("small", {text: count})));
    for (const t of rows) box.append(threadRow(t));
  }
  if (!listData.threads.length) box.append(el("div", {class:"empty", text:"No matching threads."}));
}
function threadRow(t) {
  const isSel = selected && (t.thread_id === selected || t.job_ids.includes(selected));
  const meta = [t.turns + (t.turns === 1 ? " turn" : " turns"), fmtCost(t.cost_usd)].filter(Boolean).join(" · ");
  const status = el("span", {class:"badge " + t.status, text: t.status});
  const lead = CONTROL ? el("span", {}, pickBox(t.thread_id), status) : status;
  return el("div", {class: "thread" + (isSel ? " sel" : "") + (picked.has(t.thread_id) ? " picked" : ""), onclick: () => select(t.thread_id)},
    el("div", {class:"top"}, lead, el("span", {text: fmtTime(t.updated_at)})),
    el("div", {class:"pv", text: t.title || "(no prompt)"}),
    el("div", {class:"bot"}, el("span", {text: meta}), el("span", {class:"id", text: t.thread_id.slice(0, 8)})));
}

function pickBox(threadId) {
  const tick = el("input", {type: "checkbox", class: "pick", title: "Tick to group with other threads", "aria-label": "Tick for Group"});
  tick.checked = picked.has(threadId);
  tick.addEventListener("click", e => {
    e.stopPropagation();
    if (tick.checked) picked.add(threadId); else picked.delete(threadId);
    renderList();
  });
  return tick;
}

/* ---- Group and Split out (control center only) ----
   The control center previews the move from the job files; the running TaskWeave server checks it again and
   applies it, all or nothing, the way a cancel works. Old thread IDs keep working for clients. */
let movePreview = null;   // {body, data, busy, done, message} while a preview is shown
async function previewMove(body) {
  let r, data = {};
  try { r = await fetch(api("/api/thread-moves/preview"), {method: "POST", headers: authHeaders(), body: JSON.stringify(body)}); data = await r.json(); } catch {}
  if (!r || !r.ok) { alert(data.error || "Could not preview this change."); return; }
  movePreview = {body, data, busy: false, done: false, message: null};
  renderMovePreview();
}
function renderMovePreview() {
  const mv = movePreview, d = mv.data, group = mv.body.action === "group";
  const form = el("div", {class:"form"}, el("h2", {text: group ? "Group threads" : "Split out a turn"}),
    el("div", {class:"help", style:"color:var(--muted)", text: group
      ? "Each folder's jobs become one thread, turns numbered in the order the jobs started. The newest job's thread ID is kept; the other thread IDs keep working, so a client that passes one continues the grouped thread. Only finished jobs move."
      : "The turn becomes turn 1 of a new thread of its own, and the turns left behind are numbered again. Only a finished job moves."}));
  for (const note of d.notes || []) form.append(el("div", {class:"banner warn", text: note}));
  for (const problem of d.problems || []) form.append(el("div", {class:"banner bad", text: problem}));
  for (const th of d.threads || []) {
    const g = el("div", {class:"group"});
    g.append(el("div", {class:"gh"}, el("span", {text: (th.new ? "New thread" : "Thread " + th.thread_id.slice(0, 8)) + " · folder " + th.folder}),
      el("small", {text: th.turns.length + (th.turns.length === 1 ? " turn" : " turns")})));
    for (const turn of th.turns) {
      const renumbered = !turn.moves && turn.from_turn && turn.from_turn !== turn.turn ? ", was turn " + turn.from_turn : "";
      const where = turn.moves ? (turn.from_thread ? "moves from thread " + turn.from_thread.slice(0, 8) : "joins (had no thread)") : "stays" + renumbered;
      const noFolder = turn.folder_recorded ? "" : " · no folder recorded, counted as the workspace";
      g.append(el("div", {class:"ajob"}, el("b", {text: "Turn " + turn.turn}), el("span", {class:"badge " + turn.status, text: turn.status}),
        el("span", {class:"pv", text: turn.preview || "(no prompt)"}), el("span", {class:"id", text: where + noFolder})));
    }
    form.append(g);
  }
  if (d.server_running === false && !mv.done) form.append(el("div", {class:"banner warn",
    text: "TaskWeave does not look like it is running. The change is recorded now and applied, after the same checks, when it next starts."}));
  if (mv.message) form.append(el("div", {class:"banner " + mv.message.kind, text: mv.message.text}));
  const apply = el("button", {class:"primary", text: group ? "Group" : "Split out", onclick: applyMove});
  apply.disabled = mv.busy || mv.done || !!(d.problems && d.problems.length);
  form.append(el("div", {class:"actions"}, apply, el("button", {text: mv.done ? "Close" : "Cancel", onclick: closeMovePreview})));
  $("#detail").replaceChildren(form);
}
function closeMovePreview() {
  movePreview = null;
  if (selected) loadThread(false); else $("#detail").replaceChildren(el("div", {class:"empty", text:"Select a thread on the left."}));
}
async function applyMove() {
  const mv = movePreview;
  mv.busy = true; mv.message = null; renderMovePreview();
  let r, data = {};
  try { r = await fetch(api("/api/thread-moves"), {method: "POST", headers: authHeaders(), body: JSON.stringify(Object.assign({}, mv.body, {selection: mv.data.selection}))}); data = await r.json(); } catch {}
  if (movePreview !== mv) return;
  if (!r || !r.ok) {
    mv.busy = false;
    if (data.preview) mv.data = data.preview;
    mv.message = {kind: "bad", text: data.error || "Could not record the request."};
    renderMovePreview();
    return;
  }
  if (!data.server_running) {
    picked.clear(); mv.busy = false; mv.done = true;
    mv.message = {kind: "ok", text: "Recorded. TaskWeave is not running, so the change applies when it next starts."};
    renderMovePreview(); renderList();
    return;
  }
  mv.message = {kind: "ok", text: "Requested. Waiting for TaskWeave to apply it…"};
  renderMovePreview();
  pollMove(mv, data.request_id, 0);
}
async function pollMove(mv, requestId, tries) {
  let st = {};
  try { const r = await fetch(api("/api/thread-moves/" + requestId), {headers: authHeaders()}); if (r.ok) st = await r.json(); } catch {}
  if (movePreview !== mv) return;
  if (st.state === "applied") {
    picked.clear(); movePreview = null;
    await loadList();
    if (st.threads && st.threads.length) select(st.threads[0]); else closeMovePreview();
    return;
  }
  if (st.state === "rejected") {
    mv.busy = false;
    mv.message = {kind: "bad", text: "TaskWeave did not apply it: " + (st.error || "a check failed.") + " Nothing was moved."};
    renderMovePreview();
    return;
  }
  if (tries >= 20) {
    mv.busy = false; mv.done = true;
    mv.message = {kind: "warn", text: "TaskWeave has not applied it yet. It will on its next check; refresh in a moment."};
    renderMovePreview();
    return;
  }
  setTimeout(() => pollMove(mv, requestId, tries + 1), 500);
}

/* ---- thread detail ---- */
async function select(id) {
  movePreview = null;
  selected = id; focusJob = null; location.hash = id; renderList();
  $("#detail").scrollTop = 0;
  await loadThread(true);
}
async function loadThread(scrollToFocus) {
  if (!selected) return;
  const want = selected;
  const r = await fetch(api("/api/threads/" + want));
  const data = r.ok ? await r.json() : null;
  if (want !== selected || view !== "jobs" || movePreview) return;  // something else is shown now
  if (!data) { thread = null; $("#detail").replaceChildren(el("div", {class:"empty", text:"Thread not found."})); return; }
  thread = data;
  if (thread.focus_job) focusJob = thread.focus_job;
  else if (thread.thread.thread_id !== selected) {   // an old thread ID that Group or Split out left behind
    selected = thread.thread.thread_id; history.replaceState(null, "", "#" + selected); renderList();
  }
  const main = $("#detail"), keep = main.scrollTop;
  renderThread();
  const target = focusJob && document.getElementById("job-" + focusJob);
  if (scrollToFocus && target) target.scrollIntoView({block: "start"}); else main.scrollTop = keep;
}
function copyBtn(getText, label = "Copy") {
  const b = el("button", {text: label});
  b.addEventListener("click", async () => { try { await navigator.clipboard.writeText(getText()); b.textContent = "Copied"; setTimeout(() => b.textContent = label, 1200); } catch { b.textContent = "Failed"; } });
  return b;
}
/* Text the owner pastes into ChatGPT's custom or project instructions, so ChatGPT tags the right folder.
   Names, modes and descriptions only: never a path. */
function chatgptInstructions(values) {
  const modes = ["read_only", "read_write", "full_repository"];
  const cap = modes.indexOf(values.max_permission_mode || "read_only");
  const words = {read_only: "read only", read_write: "read and write", full_repository: "full repository"};
  const details = {};
  for (const line of values.folder_details || []) { const [n, a, d] = line.split("|"); details[(n || "").trim().toLowerCase()] = {aliases: (a || "").trim(), description: (d || "").trim()}; }
  const folders = [["workspace", values.max_permission_mode || "read_only"],
    ...(values.folders || []).map(s => { const [n, m] = s.split("|"); return [n.trim(), modes[Math.min(modes.indexOf(m), cap)] || "read_only"]; })];
  const groups = (values.folder_groups || []).length;
  if (folders.length < 2 && !groups) return "";
  const example = folders.length > 1 ? folders[1][0] : "name";
  const listed = folders.map(([n, m]) => { const d = details[n.toLowerCase()]; return `#${n} (${words[m]}${d && d.description ? ": " + d.description : ""})`; });
  const routing = values.folder_routing === "explicit"
    ? "When you start a TaskWeave task about one of them, pass its name as the folder argument (for example folder=\"" + example + "\")."
    : "When you start a TaskWeave task about one of them, put its #name at the start of the prompt (for example #" + example + ").";
  const grouped = groups ? " Every repository in my TaskWeave folder groups is a folder too, named after its folder." : "";
  return `TaskWeave folders: ${listed.join(", ")}.${grouped} ${routing} Without one, tasks run in #${values.default_folder || "workspace"}. Start a new task, not a follow-up, to switch folders.`;
}
function textBody(key, text, placeholder) {
  if (!text) return el("div", {class:"body placeholder", text: placeholder});
  if (raw.has(key)) return el("pre", {class:"raw", text});
  return Object.assign(el("div", {class:"body md"}), {innerHTML: markdown(text)});
}
function rawToggle(key, text) {
  if (!text) return null;
  return el("button", {text: raw.has(key) ? "Formatted" : "Raw", onclick: () => { raw.has(key) ? raw.delete(key) : raw.add(key); const m = $("#detail"), y = m.scrollTop; renderThread(); m.scrollTop = y; }});
}
function fold(key, label, content, cls) {
  const d = el("details", cls ? {class: cls} : {}, el("summary", {text: label}), content);
  if (opened.has(key)) d.open = true;
  d.addEventListener("toggle", () => d.open ? opened.add(key) : opened.delete(key));
  return d;
}
function fileChips(items, label) {
  return el("div", {class:"files"}, el("span", {class:"id", text: label}),
    ...items.map(f => el("span", {class:"file", title: f.media_type}, f.filename, el("small", {text: fmtBytes(f.size_bytes)}))));
}
/* Control center only: save one artifact, or all of a job's artifacts as one zip. The bytes come from a
   token-guarded route and are saved through a blob URL under the server's file name; nothing is rendered. */
function dispositionName(header) {
  const exact = /filename\*=UTF-8''([^;]+)/i.exec(header || "");
  if (exact) { try { return decodeURIComponent(exact[1]); } catch {} }
  const plain = /filename="([^"]*)"/i.exec(header || "");
  return plain ? plain[1] : "";
}
async function saveDownload(path, fallbackName, button) {
  const label = button.textContent;
  const fail = message => { button.textContent = "Failed"; button.title = message; setTimeout(() => { button.textContent = label; button.title = ""; }, 2500); };
  button.disabled = true;
  try {
    const r = await fetch(api(path), {headers: {"X-TaskWeave-Token": BOOT.token || ""}});
    if (!r.ok) { let message = "Download failed."; try { message = (await r.json()).error || message; } catch {} fail(message); return; }
    saveBlob(await r.blob(), dispositionName(r.headers.get("Content-Disposition")) || fallbackName);
  } catch { fail("Download failed."); } finally { button.disabled = false; }
}
function downloadBtn(jobId, a) {
  if (!CONTROL || !a.artifact_id) return null;
  const b = el("button", {text: "Download", title: `Save ${a.filename}`});
  b.addEventListener("click", () => saveDownload(`/api/jobs/${jobId}/artifacts/${a.artifact_id}/download`, a.filename, b));
  return b;
}
function downloadAllBar(jobId, artifacts) {
  if (!CONTROL || !artifacts.some(a => a.artifact_id)) return null;
  const b = el("button", {text: "Download all (zip)"});
  b.addEventListener("click", () => saveDownload(`/api/jobs/${jobId}/artifacts.zip`, "artifacts.zip", b));
  return el("div", {class: "arttools"}, el("span", {class: "id", text: `${artifacts.length} artifact${artifacts.length === 1 ? "" : "s"}`}), b);
}
/* CSV artifacts show as a table: every cell is plain text (textContent), so nothing in a cell is ever
   run, rendered or evaluated as a formula. The raw toggle shows the file as text. */
const CSV_MAX_ROWS = 2000;
function parseCsv(text, maxRows) {
  const rows = []; let row = [], field = "", quoted = false, i = 0;
  if (text.charCodeAt(0) === 0xfeff) i = 1;
  for (; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"') { if (text[i+1] === '"') { field += '"'; i++; } else quoted = false; }
      else field += c;
    } else if (c === '"' && field === "") quoted = true;
    else if (c === ",") { row.push(field); field = ""; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i+1] === "\n") i++;
      row.push(field); field = ""; rows.push(row); row = [];
      if (rows.length > maxRows) return {rows, more: true};
    } else field += c;
  }
  if (field !== "" || row.length) { row.push(field); rows.push(row); }
  return {rows, more: false};
}
function csvTable(text) {
  const {rows, more} = parseCsv(text, CSV_MAX_ROWS);
  if (!rows.length) return el("div", {class:"body placeholder", text:"This CSV file is empty."});
  const [head, ...rest] = rows.slice(0, CSV_MAX_ROWS + 1);
  const width = Math.max(...rows.map(r => r.length));
  const cells = (tag, r) => el("tr", {}, ...Array.from({length: width}, (_, k) => el(tag, {text: r[k] ?? ""})));
  const table = el("table", {}, el("thead", {}, cells("th", head)), el("tbody", {}, ...rest.map(r => cells("td", r))));
  const wrap = el("div", {class:"csvwrap"}, table);
  return more ? el("div", {}, wrap, el("div", {class:"trunc", text:`Showing the first ${CSV_MAX_ROWS} rows; use Raw or Download for the rest.`})) : wrap;
}
const isCsv = data => /\.csv$/i.test(data.filename) || /^text\/csv\b/i.test(data.media_type || "");
/* Mermaid diagrams (.mmd). Mermaid runs only in /diagram-frame, a sandboxed frame with an opaque origin and no
   network; this page sends it the source and gets back SVG text. That SVG is never put into this page's DOM: it is
   shown only as an <img> from a blob URL, where it runs no script and loads nothing. Artifact .svg and .html files
   stay source-only. On any error, timeout or oversized reply the source is shown instead.
   Design: docs/architecture/diagram-rendering-design.md. */
const DIAGRAM_MAX_SVG = 5000000, DIAGRAM_TIMEOUT_MS = 15000;
const diagramPending = new Map(), diagramCache = new Map();
let diagramFrame = null, diagramReady = null, diagramSeq = 0;
const isDiagram = data => /\.(mmd|mermaid)$/i.test(data.filename) || /^text\/vnd\.mermaid\b/i.test(data.media_type || "");
function diagramFrameReady() {
  if (diagramReady) return diagramReady;
  diagramReady = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error("The diagram renderer did not start.")), DIAGRAM_TIMEOUT_MS);
    diagramFrame = el("iframe", {sandbox: "allow-scripts", src: "/diagram-frame", class: "diagramframe", title: "Diagram renderer", "aria-hidden": "true", tabindex: "-1"});
    diagramFrame.onReady = () => { clearTimeout(timer); resolve(); };
    document.body.append(diagramFrame);
  });
  diagramReady.catch(() => { if (diagramFrame) diagramFrame.remove(); diagramFrame = null; diagramReady = null; });
  return diagramReady;
}
window.addEventListener("message", event => {
  if (!diagramFrame || event.source !== diagramFrame.contentWindow) return;
  const reply = event.data;
  if (!reply || typeof reply !== "object") return;
  if (reply.type === "ready") { if (diagramFrame.onReady) diagramFrame.onReady(); return; }
  const pending = diagramPending.get(reply.id);
  if (!pending) return;
  diagramPending.delete(reply.id); clearTimeout(pending.timer);
  if (reply.type === "svg" && typeof reply.svg === "string" && reply.svg.length <= DIAGRAM_MAX_SVG) {
    pending.resolve({svg: reply.svg, width: Number(reply.width) || 800, height: Number(reply.height) || 600});
  } else {
    pending.reject(new Error(reply.type === "error" && typeof reply.message === "string" ? reply.message : "The renderer sent back something unexpected."));
  }
});
async function renderDiagram(source) {
  await diagramFrameReady();
  const id = "r" + (++diagramSeq);
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { diagramPending.delete(id); reject(new Error("Drawing the diagram took too long.")); }, DIAGRAM_TIMEOUT_MS);
    diagramPending.set(id, {resolve, reject, timer});
    diagramFrame.contentWindow.postMessage({type: "render", id, source}, "*");
  });
}
function saveBlob(blob, name) {
  const url = URL.createObjectURL(blob);
  const link = el("a", {href: url, download: name});
  document.body.append(link); link.click(); link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
async function pngFrom(img, width, height) {
  const scale = 2, canvas = document.createElement("canvas");
  canvas.width = Math.ceil(width * scale); canvas.height = Math.ceil(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#ffffff"; ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve, reject) => canvas.toBlob(b => b ? resolve(b) : reject(new Error("PNG export failed.")), "image/png"));
}
function diagramView(artifactId, data, exports) {
  const view = el("div", {class:"diagram"}, el("div", {class:"body placeholder", text:"Drawing the diagram…"}));
  const base = (data.filename || "diagram").replace(/\.[^.]*$/, "") || "diagram";
  const fallback = message => view.replaceChildren(
    el("div", {class:"trunc", text:`The diagram could not be drawn, so its source is shown. ${message || ""}`.trim()}),
    el("pre", {class:"raw", text: data.text}));
  const show = drawn => {
    const blob = new Blob([drawn.svg], {type: "image/svg+xml"});
    const img = el("img", {alt: `Diagram: ${data.filename}`, width: String(drawn.width)});
    img.onerror = () => fallback("The drawing could not be shown.");
    img.src = URL.createObjectURL(blob);
    view.replaceChildren(img);
    const svgBtn = el("button", {text: "SVG", title: "Save the diagram as SVG"});
    svgBtn.addEventListener("click", () => saveBlob(blob, base + ".svg"));
    const pngBtn = el("button", {text: "PNG", title: "Save the diagram as PNG"});
    pngBtn.addEventListener("click", async () => { try { saveBlob(await pngFrom(img, drawn.width, drawn.height), base + ".png"); } catch { pngBtn.textContent = "Failed"; } });
    exports.replaceChildren(svgBtn, pngBtn);
  };
  const cached = artifactId ? diagramCache.get(artifactId) : null;
  if (cached) { cached.svg ? show(cached) : fallback(cached.error); return view; }
  renderDiagram(data.text).then(drawn => { if (artifactId) diagramCache.set(artifactId, drawn); show(drawn); })
    .catch(error => { const message = error && error.message ? error.message : ""; if (artifactId) diagramCache.set(artifactId, {error: message}); fallback(message); });
  return view;
}
/* Control center only: "Export HTML" saves one turn as a single self-contained HTML file to send to someone. The
   server sends the report and artifact texts already redacted (viewer.export_data: never the prompt, stderr,
   metadata, paths, folders, model or cost). This page draws the diagrams (only a browser can) and writes the file.
   Every text is escaped; Markdown goes through the same escaping renderer as the viewer; diagrams are embedded as
   data: images; and the file's own CSP allows no script at all, so nothing in it can run wherever it is opened. */
const EXPORT_CSV_MAX_ROWS = 5000;
const EXPORT_CSP = "default-src 'none'; img-src data:; style-src 'unsafe-inline'";
const EXPORT_STYLE = `body{margin:0;background:#f6f6f4;color:#1f1f1f;font:15px/1.6 -apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
main{max-width:960px;margin:0 auto;padding:32px 24px 64px;background:#fff;min-height:100vh;box-sizing:border-box}
header{border-bottom:1px solid #ddd;margin-bottom:24px}header p{color:#666;font-size:13px;margin:4px 0 16px}
h1{font-size:1.6em;margin:0 0 4px}h2{font-size:1.25em;margin:1.6em 0 .5em}h3{font-size:1.05em;margin:1.4em 0 .4em}
code{background:#f1f1ef;padding:1px 5px;border-radius:4px;font:13px ui-monospace,Consolas,monospace}
pre{background:#f6f6f4;padding:10px 12px;border-radius:6px;overflow:auto;white-space:pre-wrap;word-break:break-word;font:13px/1.5 ui-monospace,Consolas,monospace}
pre code{background:none;padding:0}blockquote{margin:.5em 0;padding-left:12px;border-left:3px solid #ddd;color:#555}
table{border-collapse:collapse;margin:.6em 0;display:block;overflow:auto;font-size:14px}
th,td{border:1px solid #ddd;padding:4px 10px;text-align:left;vertical-align:top;word-break:normal;overflow-wrap:normal}
th{background:#f6f6f4}figure{margin:12px 0}figure img{max-width:100%;height:auto}
.file{margin-top:28px;border-top:1px solid #eee}.note{color:#8a5a00;font-size:13px}
@media print{body{background:#fff}main{padding:0}}`;
function base64Utf8(text) {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(binary);
}
function exportRow(tag, cells, width) {
  let html = "<tr>";
  for (let k = 0; k < width; k++) html += `<${tag}>` + esc(cells[k] ?? "") + `</${tag}>`;
  return html + "</tr>";
}
function exportCsv(text) {
  const {rows, more} = parseCsv(text, EXPORT_CSV_MAX_ROWS);
  if (!rows.length) return "<p class=\"note\">This CSV file is empty.</p>";
  const width = Math.max(...rows.map(r => r.length));
  const [head, ...rest] = rows.slice(0, EXPORT_CSV_MAX_ROWS + 1);
  const body = rest.map(r => exportRow("td", r, width)).join("");
  return `<table><thead>${exportRow("th", head, width)}</thead><tbody>${body}</tbody></table>`
    + (more ? `<p class="note">Showing the first ${EXPORT_CSV_MAX_ROWS} rows of this file.</p>` : "");
}
function exportArtifact(a, drawn) {
  const head = `<section class="file"><h3>${esc(a.filename)}</h3>`;
  const cut = a.truncated ? `<p class="note">Only the first part of this file is included (it is ${esc(fmtBytes(a.size))}).</p>` : "";
  if (a.kind === "binary") return head + `<p class="note">${esc(fmtBytes(a.size))}; not included in this page. Send it separately.</p></section>`;
  if (a.kind === "diagram" && drawn) {
    const width = Number(drawn.width) || 800, height = Number(drawn.height) || 600;
    const src = "data:image/svg+xml;base64," + base64Utf8(drawn.svg);
    const img = `<img alt="${esc("Diagram: " + a.filename)}" width="${width}" height="${height}" src="${src}">`;
    return head + "<figure>" + img + "</figure>" + cut + "</section>";
  }
  if (a.kind === "csv") return head + exportCsv(a.text) + cut + "</section>";
  if (a.kind === "markdown") return head + markdown(a.text) + cut + "</section>";
  const why = a.kind === "diagram" ? "<p class=\"note\">The diagram could not be drawn, so its source is shown.</p>" : "";
  return head + why + "<pre>" + esc(a.text) + "</pre>" + cut + "</section>";
}
function exportTitle(report) {
  const heading = (report || "").split("\n").find(line => /^#{1,2}\s+\S/.test(line));
  return heading ? heading.replace(/^#{1,2}\s+/, "").replace(/[*`_]/g, "").trim().slice(0, 200) : "Report";
}
function exportBody(report) {
  /* The report without its opening heading when that heading became the page title, so it is not shown twice. */
  const lines = (report || "").split("\n");
  const first = lines.findIndex(line => line.trim());
  return first >= 0 && /^#{1,2}\s+\S/.test(lines[first]) ? lines.slice(first + 1).join("\n") : report || "";
}
function buildExportHtml(data, drawings) {
  const title = exportTitle(data.report);
  const body = exportBody(data.report);
  const when =data.finished_at && !isNaN(new Date(data.finished_at)) ? new Date(data.finished_at).toLocaleDateString(undefined, {year: "numeric", month: "long", day: "numeric"}) : "";
  const files = data.artifacts || [];
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${EXPORT_CSP}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>${esc(title)}</title>
<style>${EXPORT_STYLE}</style></head>
<body><main>
<header><h1>${esc(title)}</h1><p>${when ? esc(when) + " · " : ""}Prepared with TaskWeave</p></header>
<article>${data.report ? markdown(body) : "<p class=\"note\">This job has no report.</p>"}${data.report_truncated ? "<p class=\"note\">Only the first part of the report is included.</p>" : ""}</article>
${files.length ? `<h2>Files</h2>${files.map((a, i) => exportArtifact(a, drawings[i])).join("\n")}` : ""}
</main></body></html>
`;
}
async function exportJob(jobId, button) {
  const label = button.textContent;
  button.disabled = true; button.textContent = "Exporting…";
  try {
    const r = await fetch(api(`/api/jobs/${jobId}/export`), {headers: {"X-TaskWeave-Token": BOOT.token || ""}});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || "Export failed.");
    const data = await r.json();
    const drawings = [];
    for (const a of data.artifacts || []) {
      drawings.push(a.kind === "diagram" && !a.truncated ? await renderDiagram(a.text).catch(() => null) : null);
    }
    const name = exportTitle(data.report).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) || "report";
    saveBlob(new Blob([buildExportHtml(data, drawings)], {type: "text/html"}), `${name}-${jobId.slice(0, 8)}.html`);
    button.textContent = label;
  } catch (error) {
    button.textContent = "Failed"; button.title = error && error.message ? error.message : "Export failed.";
    setTimeout(() => { button.textContent = label; button.title = ""; }, 2500);
  } finally { button.disabled = false; }
}
function exportBtn(jobId) {
  if (!CONTROL) return null;
  const b = el("button", {text: "Export HTML", title: "Save this turn's report and files as one HTML page to send to someone"});
  b.addEventListener("click", () => exportJob(jobId, b));
  return b;
}
/* Artifact contents load when first opened. HTML and SVG are shown as source, never rendered; Mermaid diagrams are
   drawn as images (above). */
const artifactCache = new Map();
function artifactFold(jobId, a) {
  const key = jobId + ":art:" + (a.artifact_id || a.filename);
  const body = el("div", {class:"body placeholder", text:"Loading…"});
  const d = fold(key, `Artifact: ${a.filename}  (${fmtBytes(a.size_bytes)})`, body, "art");
  let started = false;
  const load = async () => {
    if (started) return; started = true;
    let data = a.artifact_id ? artifactCache.get(a.artifact_id) : {error: "This artifact cannot be shown."};
    if (!data) {
      const r = await fetch(api(`/api/jobs/${jobId}/artifacts/${a.artifact_id}`));
      data = r.ok ? await r.json() : {error: r.status === 415 ? (CONTROL ? "Not a text file; use Download to save it." : "Not a text file; open it from the job folder.") : "Could not load this artifact."};
      if (r.ok) artifactCache.set(a.artifact_id, data);
    }
    body.className = "";
    if (data.error) {
      const save = downloadBtn(jobId, a);
      body.replaceChildren(save ? el("div", {class:"arttools"}, el("span", {class:"id", text: a.media_type || ""}), save) : "",
        el("div", {class:"body placeholder", text: data.error}));
      return;
    }
    const render = () => {
      const csv = isCsv(data), diagram = isDiagram(data) && !data.truncated;
      const exports = el("span", {class:"tools"});
      const view = diagram && !raw.has(key) ? diagramView(a.artifact_id, data, exports)
        : csv && !raw.has(key) ? csvTable(data.text)
        : /\.(md|markdown)$/i.test(data.filename) && !csv
        ? Object.assign(el("div", {class:"body md"}), {innerHTML: markdown(data.text)})
        : el("pre", {class:"raw", text: data.text});
      const labels = diagram ? ["Diagram", "Source"] : ["Table", "Raw"];
      const toggle = csv || diagram ? el("button", {text: raw.has(key) ? labels[0] : labels[1], onclick: () => { raw.has(key) ? raw.delete(key) : raw.add(key); render(); }}) : null;
      body.replaceChildren(el("div", {class:"arttools"}, el("span", {class:"id", text: data.media_type}),
        el("span", {class:"tools"}, exports, toggle, copyBtn(() => data.text), downloadBtn(jobId, a))), view);
      if (data.truncated) body.append(el("div", {class:"trunc", text:`Showing the first part only (file is ${fmtBytes(data.size)}).`}));
    };
    render();
  };
  d.addEventListener("toggle", () => { if (d.open) load(); });
  if (d.open) load();
  return d;
}
function prettyJson(text) { try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; } }

/* Control center only: ask the running server to cancel a queued or running job. */
function cancelControl(jobId, requested) {
  if (requested) {
    const stopped = thread && thread.server_running === false;
    return el("span", {class:"id", text: stopped ? "Cancel requested: applies when TaskWeave starts" : "Cancel requested…"});
  }
  return el("button", {text:"Cancel job", onclick: async () => {
    const stopped = thread && thread.server_running === false;
    const note = stopped ? " TaskWeave does not look like it is running, so the job will be cancelled when it starts." : "";
    if (!confirm("Cancel this job? Anything it has not finished will be lost." + note)) return;
    const r = await fetch(api(`/api/jobs/${jobId}/cancel`), {
      method: "POST", headers: {"Content-Type": "application/json", "X-TaskWeave-Token": BOOT.token || ""}, body: "{}"});
    let data = {}; try { data = await r.json(); } catch {}
    if (!r.ok) { alert(data.error || "Could not request the cancel."); return; }
    await loadThread(false);
    setTimeout(() => loadThread(false), 1500);
  }});
}
/* Control center only: the assistant text and tool names of a running streamed job, polled while it runs.
   The server sends nothing else from the stream (never the start-up event, tool results or reasoning). */
const liveState = new Map();   // job id -> {next: byte offset, lines: shown lines, busy, seen}
function liveFold(jobId) {
  const st = liveState.get(jobId) || {next: 0, lines: [], busy: false, seen: false};
  liveState.set(jobId, st);
  const body = el("pre", {class:"raw"});
  const draw = () => { body.textContent = st.lines.length ? st.lines.join("\n") : "Waiting for output…"; };
  const tick = async () => {
    if (!body.isConnected) return;   // the page was redrawn; the new fold polls from here
    if (!st.busy) {
      st.busy = true;
      try {
        const r = await fetch(api(`/api/jobs/${jobId}/live`, {after: st.next}));
        if (r.ok) {
          const data = await r.json();
          for (const it of data.items || []) st.lines.push(it.kind === "tool" ? "[tool: " + it.name + "]" : it.text);
          st.next = data.next || st.next;
          draw();
        }
      } catch {}
      st.busy = false;
    }
    setTimeout(tick, 2000);
  };
  draw();
  if (!st.seen) { st.seen = true; opened.add(jobId + ":live"); }
  setTimeout(tick, 0);
  return fold(jobId + ":live", "Live", body);
}
function renderTurn(t, index) {
  const s = t.summary, id = s.job_id, turnNo = s.turn || index + 1;
  const wrap = el("section", {id: "job-" + id});
  wrap.append(el("div", {class:"turnhead"}, el("b", {text: "Turn " + turnNo}), el("span", {text: fmtTime(s.created_at)})));

  // ChatGPT (client) -> the provider that ran the job
  const agent = s.provider_name || "Claude Code";
  const gptKey = id + ":gpt", ask = t.user_task || "";
  const gpt = el("div", {class:"msg gpt" + (focusJob === id ? " focus" : "")},
    el("div", {class:"mh"}, el("span", {class:"who", text:"ChatGPT → " + agent}),
      el("span", {class:"chips"}, chip("mode", s.mode), threadSourceChip(s.thread_source)),
      el("span", {class:"tools"}, rawToggle(gptKey, ask), ask ? copyBtn(() => ask) : null)),
    textBody(gptKey, ask, "(no prompt recorded)"));
  if (t.files["prompt.txt"]?.truncated) gpt.append(el("div", {class:"trunc", text:`Showing the first part only (prompt is ${fmtBytes(t.files["prompt.txt"].size)}).`}));
  if (t.attachments.length) gpt.append(fileChips(t.attachments, "Attachments:"));
  if (s.data_dirs?.length) gpt.append(el("div", {class:"files"}, el("span", {class:"id", text: "Data folders (read-only):"}),
    ...s.data_dirs.map(d => el("span", {class:"file", text: d}))));
  wrap.append(gpt);

  // The agent's reply
  const waiting = s.status === "waiting_for_files";
  const busy = s.status === "running" || s.status === "queued" || waiting;
  const claudeKey = id + ":claude", report = t.report || "";
  const placeholder = waiting ? "Waiting for the files to be uploaded" + (CONTROL ? ": use Upload files." : " in the control center.")
    : busy ? (s.status === "queued" ? "Waiting in the queue…" : agent + " is working on this…")
    : "No report" + (s.reason ? ` (${s.reason})` : "") + ".";
  const claude = el("div", {class:"msg claude"},
    el("div", {class:"mh"}, el("span", {class:"who", text: agent}), el("span", {class:"badge " + s.status, text: s.status}),
      el("span", {class:"chips"}, chip("", fmtDur(s.started_at, s.finished_at)), chip("", s.models.join(", ")), chip("effort", s.effort),
        chip("", fmtCost(s.cost_usd)), s.return_code != null && s.return_code !== 0 ? chip("exit", s.return_code) : null,
        s.reason && !busy ? chip("reason", s.reason) : null),
      el("span", {class:"tools"}, CONTROL && waiting ? uploadControl(id) : null,
        CONTROL && busy ? cancelControl(id, t.cancel_requested) : null,
        CONTROL && !busy && s.layout === "metadata.json" && thread && thread.turns.length > 1
          ? el("button", {text:"Split out", title:"Move this turn into a new thread of its own", onclick: () => previewMove({action: "split", job_id: id})}) : null,
        rawToggle(claudeKey, report), report ? copyBtn(() => report) : null,
        CONTROL && !busy && !waiting && (report || t.artifacts.length) ? exportBtn(id) : null)),
    textBody(claudeKey, report, placeholder));
  if (!t.envelope_ok && report && !busy) claude.append(el("div", {class:"trunc", text:"Shown from raw output: the provider's result envelope was missing or unreadable."}));
  if (CONTROL && s.status === "running" && t.meta && t.meta.stream_output) claude.append(liveFold(id));
  if (t.artifacts.length) { const all = downloadAllBar(id, t.artifacts); if (all) claude.append(all); }
  for (const a of t.artifacts) claude.append(artifactFold(id, a));
  const stderr = t.files["stderr.txt"]?.text;
  if (stderr) claude.append(fold(id + ":stderr", `stderr (${fmtBytes(t.files["stderr.txt"].size)})`, el("pre", {class:"raw", text: stderr}), "err"));
  const metaName = Object.keys(t.files).find(n => n === "metadata.json" || n === "job.json");
  const det = el("div");
  det.append(el("div", {class:"body chips"}, chip("job", id), chip("thread", s.thread_id), chip("started", fmtTime(s.started_at)), chip("finished", fmtTime(s.finished_at))));
  if (t.prompt && t.prompt !== ask) det.append(el("div", {class:"body id", text:"Full prompt file:"}), el("pre", {class:"raw", text: t.prompt}));
  if (metaName) det.append(el("div", {class:"body id", text: metaName + ":"}), el("pre", {class:"raw", text: prettyJson(t.files[metaName].text)}));
  claude.append(fold(id + ":details", "Job details", det));
  wrap.append(claude);
  return wrap;
}
/* How a turn joined its thread, so a wrong link stands out. */
const THREAD_SOURCES = {argument: "thread_id", alias: "an older thread_id", operator: "you (Group or Split out)"};
function threadSourceChip(source) {
  if (source === "new") return chip("", "new thread");
  return source in THREAD_SOURCES ? chip("joined by", THREAD_SOURCES[source]) : null;
}
function renderThread() {
  const th = thread.thread, root = $("#detail");
  root.replaceChildren();
  const head = el("div", {class:"thead"},
    el("h2", {text: th.title || "(no prompt)"}),
    el("div", {class:"chips"}, chip("thread", th.thread_id.slice(0, 8)), th.conversation_ref ? chip("chat", th.conversation_ref.slice(0, 8)) : null,
      chip("folder", th.folder), chip("turns", th.turns),
      chip("started", fmtTime(th.created_at)), chip("last turn", fmtTime(th.updated_at)), chip("total cost", fmtCost(th.cost_usd))));
  if (!th.grouped) head.append(el("div", {class:"note", text:"Single job with no thread_id (started before threads existed, or by an older client)."}));
  if (th.folder_recorded === false) head.append(el("div", {class:"note", text:"Some turns have no recorded folder (an older version): they ran in the workspace, so they can be grouped only with workspace threads."}));
  root.append(head);
  const tl = el("div", {class:"timeline"});
  thread.turns.forEach((t, i) => tl.append(renderTurn(t, i)));
  root.append(tl);
}

/* ---- jobs waiting for files (control center only) ----
   A client that has files to send (ChatGPT) starts a job with wait_for_files. The control center lists
   every such job in a banner, polled while the page is visible (the poll also tells the server a page is
   open, so it does not open another one). The person picks the files once; the server starts the job as
   soon as they are saved. Files are checked again by the control center and by the server. */
const UPLOAD_TYPES = {txt: "text/plain", md: "text/markdown", markdown: "text/markdown", csv: "text/csv",
  pdf: "application/pdf", png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp", gif: "image/gif"};
let waitingJobs = [], uploadFor = null, uploadBusy = false, uploadDone = null;
let pendingUpload = (location.hash.match(/^#upload\/([0-9a-f]{32})$/) || [])[1] || null;
function uploadUrl(job) {
  const p = new URLSearchParams();
  if (job.profile) p.set("profile", job.profile);
  const s = p.toString();
  return `/api/jobs/${job.job_id}/files` + (s ? "?" + s : "");
}
function mediaTypeOf(name) {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? null : UPLOAD_TYPES[name.slice(dot + 1).toLowerCase()] || null;
}
function readBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => { const s = String(reader.result || ""); resolve(s.slice(s.indexOf(",") + 1)); };
    reader.onerror = () => reject(reader.error || new Error("could not read the file"));
    reader.readAsDataURL(file);
  });
}
async function loadWaiting() {
  if (document.hidden) return;
  let data = null;
  try { const r = await fetch("/api/uploads"); if (r.ok) data = await r.json(); } catch {}
  waitingJobs = data && Array.isArray(data.waiting) ? data.waiting : [];
  renderWaitingBanner();
  if (pendingUpload) {
    const job = waitingJobs.find(j => j.job_id === pendingUpload);
    if (job) { pendingUpload = null; history.replaceState(null, "", "#" + job.job_id); openUpload(job); }
  }
  if (uploadFor && !uploadBusy && !waitingJobs.some(j => j.job_id === uploadFor.job_id)) closeUpload();
}
/* The Upload files button on a waiting turn. */
function uploadControl(jobId) {
  return el("button", {class: "primary", text: "Upload files", onclick: async () => {
    await loadWaiting();
    const job = waitingJobs.find(j => j.job_id === jobId);
    if (job) openUpload(job); else alert("This job is no longer waiting for files.");
  }});
}
function renderWaitingBanner() {
  let box = document.getElementById("upload-banner");
  if (!waitingJobs.length && !uploadDone) { if (box) box.remove(); return; }
  if (!box) { box = el("div", {id: "upload-banner"}); document.querySelector("header").after(box); }
  box.replaceChildren();
  if (uploadDone) box.append(el("div", {class: "banner ok", text: uploadDone}));
  for (const job of waitingJobs) {
    box.append(el("div", {class: "banner warn waitjob"},
      el("span", {class: "pv"}, el("b", {text: "A job is waiting for your files: "}), el("span", {text: job.preview || "(no prompt)"})),
      el("span", {class: "id", text: "until " + fmtTime(job.upload_deadline)}),
      el("button", {class: "primary", text: "Upload files", onclick: () => openUpload(job)})));
  }
}
function closeUpload() {
  uploadFor = null;
  const old = document.getElementById("upload-dialog");
  if (old) old.remove();
}
function openUpload(job) {
  closeUpload();
  uploadFor = job;
  const lim = job.limits || {};
  const chosen = [];
  const list = el("div", {class: "uplist"}), problem = el("div", {class: "uperr"});
  const accept = Object.keys(UPLOAD_TYPES).map(e => "." + e).join(",");
  const input = el("input", {type: "file", multiple: "", accept});
  const startBtn = el("button", {class: "primary", text: "Upload and start"});
  const check = () => {
    const msgs = [];
    if (!chosen.length) msgs.push("Choose at least one file.");
    if (lim.max_attachments != null && chosen.length > lim.max_attachments) msgs.push(`At most ${lim.max_attachments} files.`);
    let total = 0;
    for (const f of chosen) {
      total += f.size;
      if (!mediaTypeOf(f.name)) msgs.push(`${f.name}: not a supported file type.`);
      else if (lim.max_attachment_bytes != null && f.size > lim.max_attachment_bytes) msgs.push(`${f.name}: larger than ${fmtBytes(lim.max_attachment_bytes)}.`);
      else if (!f.size) msgs.push(`${f.name}: the file is empty.`);
    }
    if (lim.max_total_attachment_bytes != null && total > lim.max_total_attachment_bytes) msgs.push(`Together larger than ${fmtBytes(lim.max_total_attachment_bytes)}.`);
    problem.textContent = chosen.length ? msgs.join(" ") : "";
    startBtn.disabled = uploadBusy || msgs.length > 0;
  };
  const draw = () => {
    list.replaceChildren(...chosen.map((f, i) => el("div", {class: "upfile"},
      el("span", {class: "id", text: String(i + 1).padStart(2, "0")}), el("span", {class: "pv", text: f.name}),
      el("span", {class: "id", text: fmtBytes(f.size)}),
      el("button", {text: "Remove", onclick: () => { chosen.splice(i, 1); draw(); }}))));
    check();
  };
  const add = files => { for (const f of files) chosen.push(f); draw(); };
  input.addEventListener("change", () => { add(input.files); input.value = ""; });
  const drop = el("div", {class: "updrop"}, el("div", {text: "Drop files here, or "}), input);
  drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", e => { e.preventDefault(); drop.classList.remove("over"); add(e.dataTransfer.files); });
  startBtn.addEventListener("click", async () => {
    check();
    if (startBtn.disabled) return;
    uploadBusy = true; startBtn.disabled = true; startBtn.textContent = "Uploading…"; problem.textContent = "";
    try {
      const files = [];
      for (const f of chosen) files.push({filename: f.name, media_type: mediaTypeOf(f.name), data_base64: await readBase64(f)});
      const r = await fetch(uploadUrl(job), {method: "POST", headers: authHeaders(), body: JSON.stringify({files})});
      let data = {}; try { data = await r.json(); } catch {}
      if (!r.ok) { problem.textContent = data.error || `The upload failed (${r.status}).`; return; }
      const n = (data.saved || []).length;
      uploadDone = `Saved ${n} file${n === 1 ? "" : "s"}; the job starts now.` +
        (data.server_running === false ? " TaskWeave does not look like it is running, so it starts when TaskWeave starts." : "");
      waitingJobs = waitingJobs.filter(j => j.job_id !== job.job_id);
      closeUpload(); renderWaitingBanner();
      setTimeout(() => { uploadDone = null; renderWaitingBanner(); }, 8000);
      if (view === "jobs" && (job.profile || "") === (jobsProfile || "")) { await loadList(); select(job.job_id); }
    } catch (e) {
      problem.textContent = "Could not read the files: " + (e && e.message ? e.message : e);
    } finally {
      uploadBusy = false; startBtn.textContent = "Upload and start"; check();
    }
  });
  const limits = [lim.max_attachments != null ? `up to ${lim.max_attachments} files` : null,
    lim.max_attachment_bytes != null ? `${fmtBytes(lim.max_attachment_bytes)} each` : null,
    lim.max_total_attachment_bytes != null ? `${fmtBytes(lim.max_total_attachment_bytes)} in total` : null].filter(Boolean).join(", ");
  const box = el("div", {class: "updialog", role: "dialog", "aria-modal": "true", "aria-label": "Upload files for a job"},
    el("h2", {text: "Upload files for this job"}),
    el("div", {class: "uppv", text: job.preview || "(no prompt)"}),
    el("div", {class: "id", text: "Text, Markdown, CSV, PDF, PNG, JPEG, WebP or GIF" + (limits ? "; " + limits : "") +
      ". The job reads them read-only and starts as soon as they are saved. You can upload once."}),
    drop, list, problem,
    el("div", {class: "actions"}, startBtn, el("button", {text: "Close", onclick: closeUpload})));
  document.body.append(el("div", {id: "upload-dialog", class: "upback", onclick: e => { if (e.target.id === "upload-dialog" && !uploadBusy) closeUpload(); }}, box));
  draw();
}

/* ---- settings (control center only) ---- */
let settingsData = null, editing = null, draft = {}, fieldErrors = {}, notice = null, newName = "";
const GROUPS = [
  ["Folders", "Needs a restart of the tunnel client", ["root", "workspace", "data_dirs", "jobs_dir", "claude_bin"]],
  ["Working folders", "Applies to the next job when the server runs with this profile, as the Connect page's launcher does", ["folders", "folder_groups", "folder_details", "default_folder", "default_permission_mode", "folder_routing", "show_folder_paths"]],
  ["Threads", "Applies to the next job when the server runs with this profile, as the Connect page's launcher does", ["conversation_linking"]],
  ["Server limits", "Needs a restart of the tunnel client", ["max_permission_mode", "allow_web", "max_concurrent", "job_timeout_seconds", "retention_days",
    "daily_budget_usd", "monthly_budget_usd"]],
  ["Server behavior", "Needs a restart of the tunnel client", ["tool_names", "viewer_url", "stream_output", "desktop_notify"]],
  ["Providers", "Needs a restart of the tunnel client", ["providers", "provider"]],
  ["Claude Code: models and effort", "Applies to the next job, no restart", ["models", "default_model", "efforts", "default_effort", "max_cost_usd", "fallback_model"]],
  ["Diagnostics", "Needs a restart of the tunnel client; turn it off after the test", ["debug_request_meta"]],
];
const LABELS = {read_only: "Read only", read_write: "Read and write", full_repository: "Full repository",
                low: "Low", medium: "Medium", high: "High", xhigh: "Extra high", max: "Max",
                both: "Both (start_task and start_research_job)", task: "Task names only (start_task ...)",
                research: "Research names only (start_research_job ...)",
                prompt: "From the prompt too (#name tags and full folder paths)", explicit: "Only the client's folder choice"};
async function loadSettings() {
  const r = await fetch("/api/settings");
  settingsData = await r.json();
  for (const p of settingsData.providers || []) LABELS[p.id] = p.name;
  fillFolderPicker();
}
function fillFolderPicker() {
  const sel = $("#folder"), names = Object.keys(settingsData.profiles).sort();
  sel.replaceChildren(el("option", {value: "", text: "Default jobs folder"}),
    ...names.map(n => el("option", {value: n, text: "Profile: " + n})));
  sel.value = names.includes(jobsProfile) ? jobsProfile : "";
  sel.hidden = !names.length;
}
function editProfile(name) {
  editing = name; fieldErrors = {}; notice = null; newName = "";
  draft = name === null ? {} : JSON.parse(JSON.stringify(settingsData.profiles[name] || {}));
  history.replaceState(null, "", "#settings" + (name ? "/" + name : "/new"));
  renderSettings();
}
function renderProfiles() {
  const box = $("#list"), names = Object.keys(settingsData.profiles).sort();
  box.replaceChildren(el("div", {class:"count", text: `${names.length} profile${names.length===1?"":"s"} — ${settingsData.path}`}));
  for (const n of names) {
    const v = settingsData.profiles[n];
    box.append(el("div", {class: "prof" + (editing === n ? " sel" : ""), onclick: () => editProfile(n)},
      el("div", {}, el("b", {text: n})), el("div", {class:"pv", text: v.workspace || "(no workspace)"})));
  }
  box.append(el("div", {class:"prof" + (editing === null ? " sel" : ""), onclick: () => editProfile(null)}, el("b", {text: "+ New profile"})));
}
function field(spec) {
  const key = spec.key, value = draft[key];
  const set = v => { if (v === "" || v == null || (Array.isArray(v) && !v.length)) delete draft[key]; else draft[key] = v; };
  let input;
  if (spec.kind === "bool") {
    const box = el("input", {type:"checkbox"}); box.checked = !!value;
    box.addEventListener("change", e => set(e.target.checked));
    input = el("div", {class:"checks"}, el("label", {}, box, "Allowed"));
  } else if (spec.kind === "choice") {
    input = el("select", {onchange: e => set(e.target.value)}, el("option", {value: "", text: "Not set (default)"}),
      ...spec.options.map(o => el("option", {value: o, text: LABELS[o] || o})));
    input.value = value || "";
  } else if (spec.kind === "choices") {
    const chosen = new Set(value || []);
    input = el("div", {class:"checks"}, ...spec.options.map(o => {
      const box = el("input", {type:"checkbox"}); box.checked = chosen.has(o);
      box.addEventListener("change", e => { e.target.checked ? chosen.add(o) : chosen.delete(o); set(spec.options.filter(x => chosen.has(x))); });
      return el("label", {}, box, LABELS[o] || o);
    }));
  } else if (spec.kind === "paths") {
    input = el("textarea", {rows: "3", placeholder: "One folder per line"});
    input.value = (value || []).join("\n");
    input.addEventListener("input", e => set(e.target.value.split("\n").map(s => s.trim()).filter(Boolean)));
  } else if (spec.kind === "folders") {
    // One row per folder: a name, a path and the highest mode it allows. Stored as "name|mode|path".
    const rows = (value || []).map(s => { const [n, m, ...p] = s.split("|"); return {name: n || "", mode: m || "read_only", path: p.join("|")}; });
    const modes = ["read_only", "read_write", "full_repository"];
    const sync = () => set(rows.filter(r => r.name.trim() && r.path.trim()).map(r => [r.name.trim(), r.mode, r.path.trim()].join("|")));
    const box = el("div", {class: "folders"});
    const draw = () => {
      box.replaceChildren(...rows.map((r, i) => {
        const name = el("input", {type: "text", placeholder: "name (for example nifty)", "aria-label": "Folder name"});
        name.value = r.name; name.addEventListener("input", e => { r.name = e.target.value; sync(); });
        const path = el("input", {type: "text", placeholder: "C:\\path\\to\\folder", "aria-label": "Folder path"});
        path.value = r.path; path.addEventListener("input", e => { r.path = e.target.value; sync(); });
        const mode = el("select", {"aria-label": "Highest permission mode", onchange: e => { r.mode = e.target.value; sync(); }},
          ...modes.map(o => el("option", {value: o, text: LABELS[o] || o})));
        mode.value = r.mode;
        const del = el("button", {type: "button", text: "Remove", onclick: () => { rows.splice(i, 1); sync(); draw(); }});
        return el("div", {class: "checks", style: "gap:6px;margin-bottom:6px"}, name, mode, path, del);
      }), el("button", {type: "button", text: "+ Add folder", onclick: () => { rows.push({name: "", mode: "read_only", path: ""}); draw(); }}));
    };
    draw();
    input = box;
  } else if (spec.kind === "folder_groups") {
    // One row per group: its highest mode, which subfolders count, and the parent folder. Stored as "mode|filter|path".
    const rows = (value || []).map(s => { const [m, f, ...p] = s.split("|"); return {mode: m || "read_only", filter: f || "all", path: p.join("|")}; });
    const modes = ["read_only", "read_write", "full_repository"];
    const sync = () => set(rows.filter(r => r.path.trim()).map(r => [r.mode, r.filter, r.path.trim()].join("|")));
    const box = el("div", {class: "folders"});
    const draw = () => {
      box.replaceChildren(...rows.map((r, i) => {
        const path = el("input", {type: "text", placeholder: "C:\\path\\to\\repositories", "aria-label": "Parent folder"});
        path.value = r.path; path.addEventListener("input", e => { r.path = e.target.value; sync(); });
        const mode = el("select", {"aria-label": "Highest permission mode", onchange: e => { r.mode = e.target.value; sync(); }},
          ...modes.map(o => el("option", {value: o, text: LABELS[o] || o})));
        mode.value = r.mode;
        const filter = el("select", {"aria-label": "Which subfolders", onchange: e => { r.filter = e.target.value; sync(); }},
          el("option", {value: "all", text: "All subfolders"}), el("option", {value: "git", text: "Only git repositories"}));
        filter.value = r.filter;
        const del = el("button", {type: "button", text: "Remove", onclick: () => { rows.splice(i, 1); sync(); draw(); }});
        return el("div", {class: "checks", style: "gap:6px;margin-bottom:6px"}, path, mode, filter, del);
      }), el("button", {type: "button", text: "+ Add group", onclick: () => { rows.push({mode: "read_only", filter: "all", path: ""}); draw(); }}));
    };
    draw();
    input = box;
  } else if (spec.kind === "folder_details") {
    // One line per folder: "name | aliases | description", stored as "name|aliases|description".
    input = el("textarea", {rows: "3", placeholder: "nifty | nse, market | NSE market data scripts"});
    input.value = (value || []).map(s => s.split("|").map(p => p.trim()).join(" | ")).join("\n");
    input.addEventListener("input", e => set(e.target.value.split("\n").map(line => {
      const p = line.split("|").map(x => x.trim());
      return [p[0] || "", p[1] || "", p.slice(2).join(" ").trim()].join("|");
    }).filter(line => line.split("|")[0])));
  } else if (spec.kind === "list") {
    const suggestions = spec.provider ? [] : settingsData.model_suggestions;  // the suggestions are Claude models
    const known = suggestions.map(m => m.id), chosen = new Set(value || []);
    const others = el("input", {type:"text", placeholder:"Other model names, comma-separated"});
    others.value = (value || []).filter(m => !known.includes(m)).join(", ");
    const sync = () => set([...known.filter(m => chosen.has(m)), ...others.value.split(",").map(s => s.trim()).filter(Boolean)]);
    others.addEventListener("input", sync);
    input = el("div", {}, el("div", {class:"checks"}, ...suggestions.map(m => {
      const box = el("input", {type:"checkbox"}); box.checked = chosen.has(m.id);
      box.addEventListener("change", e => { e.target.checked ? chosen.add(m.id) : chosen.delete(m.id); sync(); });
      return el("label", {}, box, m.label);
    })), others);
  } else {
    const numeric = spec.kind === "int" || spec.kind === "number";
    input = el("input", {type: numeric ? "number" : "text", step: spec.kind === "number" ? "0.01" : "1", min: "0"});
    if (key === "default_model" || key === "fallback_model") input.setAttribute("list", "model-ids");
    input.value = value == null ? "" : value;
    input.addEventListener("input", e => { const v = e.target.value.trim(); set(numeric ? (v === "" ? "" : Number(v)) : v); });
  }
  const control = input.matches("input, select, textarea") ? input : null;
  if (control) control.id = "f-" + key;
  return el("div", {class:"row"}, el("label", control ? {text: spec.label, for: "f-" + key} : {text: spec.label}),
    el("div", {}, input, fieldErrors[key] ? el("div", {class:"err", text: fieldErrors[key]}) : null, el("div", {class:"help", text: spec.help})));
}
function renderSettings() {
  renderProfiles();
  const root = $("#detail"), byKey = Object.fromEntries(settingsData.fields.map(f => [f.key, f]));
  const form = el("div", {class:"form"});
  if (settingsData.error) form.append(el("div", {class:"banner bad", text: settingsData.error}));
  if (notice) form.append(el("div", {class: "banner " + notice.kind}, ...notice.lines.map(l => el("div", {text: l}))));
  const nameInput = el("input", {type:"text", placeholder:"nifty"});
  nameInput.value = newName;
  nameInput.addEventListener("input", e => { newName = e.target.value; });
  form.append(editing === null
    ? el("div", {class:"row", style:"padding:0 0 6px"}, el("label", {text:"New profile name"}), el("div", {}, nameInput,
        fieldErrors._name ? el("div", {class:"err", text: fieldErrors._name}) : null,
        el("div", {class:"help", text:"Letters, digits, - and _. Used as: taskweave --profile <name>"})))
    : el("h2", {text: "Profile " + editing}));
  if (fieldErrors._general) form.append(el("div", {class:"banner bad", text: fieldErrors._general}));
  for (const [title, sub, keys] of GROUPS) {
    form.append(el("div", {class:"group"}, el("div", {class:"gh"}, el("span", {text: title}), el("small", {text: sub})),
      ...keys.filter(k => byKey[k]).map(k => field(byKey[k]))));
  }
  for (const p of (settingsData.providers || []).filter(p => p.id !== "claude")) {
    const own = settingsData.fields.filter(f => f.provider === p.id);
    if (own.length) form.append(el("div", {class:"group"}, el("div", {class:"gh"}, el("span", {text: p.name}),
      el("small", {text: "CLI path needs a restart; models and effort apply to the next job"})), ...own.map(field)));
  }
  const gpt = chatgptInstructions(draft);
  if (gpt) form.append(el("div", {class:"banner"},
    el("div", {text: "Paste this into ChatGPT's custom instructions or your project's instructions, so ChatGPT picks the right folder:"}),
    el("code", {class:"cmd", text: gpt}), el("div", {class:"actions", style:"margin:8px 0 0"}, copyBtn(() => chatgptInstructions(draft), "Copy ChatGPT instructions"))));
  form.append(el("datalist", {id:"model-ids"}, ...settingsData.model_suggestions.map(m => el("option", {value: m.id}))));
  const save = el("button", {class:"primary", text: editing === null ? "Create profile" : "Save changes"});
  save.addEventListener("click", () => saveProfile(editing === null ? nameInput.value.trim() : editing));
  const actions = el("div", {class:"actions"}, save);
  if (editing !== null) actions.append(el("button", {class:"danger", text:"Delete profile", onclick: () => deleteProfile(editing)}));
  form.append(actions);
  if (editing !== null && settingsData.launch[editing]) {
    const cmd = settingsData.launch[editing];
    form.append(el("div", {class:"banner"}, el("div", {text: "Start the server with this profile (for example in your tunnel launcher):"}),
      el("code", {class:"cmd", text: cmd}), el("div", {class:"actions", style:"margin:8px 0 0"}, copyBtn(() => cmd))));
  }
  form.append(el("div", {class:"help", style:"color:var(--muted);font-size:12px",
    text: "Environment variables set in a launcher override these values. The HTTP auth token is never stored here."}));
  root.replaceChildren(form);
}
async function writeSettings(method, name, body) {
  const r = await fetch("/api/settings/profiles/" + encodeURIComponent(name), {
    method, headers: {"Content-Type": "application/json", "X-TaskWeave-Token": BOOT.token || ""},
    body: body ? JSON.stringify(body) : undefined});
  let data = {}; try { data = await r.json(); } catch {}
  return {ok: r.ok, data};
}
async function saveProfile(name) {
  fieldErrors = {}; notice = null;
  if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(name)) { fieldErrors._name = "Enter a name: letters, digits, - and _ (up to 40)."; renderSettings(); return; }
  if (editing === null && settingsData.profiles[name]) { fieldErrors._name = "A profile with this name already exists."; renderSettings(); return; }
  const {ok, data} = await writeSettings("PUT", name, {values: draft});
  if (!ok) {
    fieldErrors = data.errors || {};
    notice = {kind: "bad", lines: [data.error || "Saving failed."]};
    renderSettings();
    const first = $("#detail .row .err");
    if (first) first.closest(".row").scrollIntoView({block: "center"}); else $("#detail").scrollTop = 0;
    return;
  }
  settingsData = data; fillFolderPicker();
  editing = name; draft = JSON.parse(JSON.stringify(settingsData.profiles[name]));
  history.replaceState(null, "", "#settings/" + name);
  const restart = data.restart_needed || [];
  const lines = [data.created ? `Profile ${name} created.` : `Profile ${name} saved.`];
  if (restart.length) lines.push(`Changed ${restart.join(", ")}: restart the tunnel client (or the server) to apply.`);
  else if (!data.created) lines.push("Model, effort and working-folder changes apply to the next job of a server started with this profile.");
  notice = {kind: restart.length ? "warn" : "ok", lines};
  renderSettings();
  $("#detail").scrollTop = 0;
}
async function deleteProfile(name) {
  if (!confirm(`Delete profile ${name}? A server started with it will not start again until you pick another profile.`)) return;
  const {ok, data} = await writeSettings("DELETE", name);
  if (!ok) { notice = {kind: "bad", lines: [data.error || "Deleting failed."]}; renderSettings(); return; }
  settingsData = data; fillFolderPicker();
  editProfile(null);
  notice = {kind: "ok", lines: [`Profile ${name} deleted.`]}; renderSettings();
}

/* ---- health (control center only) ---- */
let healthTarget = null, healthData = null, healthSeq = 0;
const STATUS_TEXT = {ok: "OK", warn: "Needs a look", fail: "Problem"};
const ENV_KEY = "-";  // never a profile name: those start with a letter or digit
function renderHealthTargets() {
  const box = $("#list"), names = Object.keys(settingsData.profiles).sort();
  box.replaceChildren(el("div", {class:"count", text: "Choose a setup to check"}));
  const item = (key, title, sub) => box.append(el("div", {class: "prof" + (healthTarget === key ? " sel" : ""), onclick: () => checkHealth(key)},
    el("div", {}, el("b", {text: title})), el("div", {class:"pv", text: sub})));
  for (const n of names) item(n, "Profile " + n, settingsData.profiles[n].workspace || "(no workspace)");
  item(ENV_KEY, "Environment variables", "TASKWEAVE_* variables in the window that started the control center");
}
async function checkHealth(key) {
  healthTarget = key; healthData = null;
  history.replaceState(null, "", "#health/" + encodeURIComponent(key));
  renderHealthTargets();
  const seq = ++healthSeq;
  $("#detail").replaceChildren(el("div", {class:"empty", text:"Checking… This runs the coding CLI and can take a few seconds."}));
  const query = key === ENV_KEY ? "" : "?profile=" + encodeURIComponent(key);
  let data = {}, ok = false;
  try { const r = await fetch("/api/health" + query, {headers: {"X-TaskWeave-Token": BOOT.token || ""}}); ok = r.ok; data = await r.json(); } catch {}
  if (seq !== healthSeq || view !== "health") return;  // another setup was picked meanwhile
  healthData = ok ? data : {error: data.error || "The check could not run."};
  renderHealth();
}
async function copyDiagnostics() {
  // The server builds and scrubs the report (diagnostics.py); the page only copies and shows it.
  const query = "?support=1" + (healthTarget === ENV_KEY ? "" : "&profile=" + encodeURIComponent(healthTarget));
  let text = null;
  try { const r = await fetch("/api/health" + query, {headers: {"X-TaskWeave-Token": BOOT.token || ""}}); if (r.ok) text = (await r.json()).support_text; } catch {}
  const box = document.getElementById("diagnostics") || el("div", {id: "diagnostics", class: "group"});
  if (!text) { box.replaceChildren(el("div", {class: "banner bad", text: "The support report could not be made. Run taskweave doctor --support in a terminal."})); }
  else {
    let copied = false;
    try { await navigator.clipboard.writeText(text); copied = true; } catch {}
    const area = el("textarea", {readonly: "readonly", rows: "14", style: "width:100%;font-family:monospace"});
    area.value = text;
    box.replaceChildren(
      el("div", {class: "banner " + (copied ? "ok" : "warn"), text: (copied ? "Copied. " : "Select the text below and copy it. ") + "Read it before you post it: secrets, home-folder paths, your user name, e-mails and tunnel IDs were removed, but check for anything else private."}),
      area);
  }
  if (!box.isConnected) $("#detail").querySelector(".form")?.prepend(box);
}
function openJob(jobId) {
  jobsProfile = healthTarget === ENV_KEY ? "" : healthTarget;
  $("#folder").value = jobsProfile; selected = null; thread = null;
  showView("jobs", jobId);
}
function healthCard(c) {
  const body = el("div", {class:"hb"}, el("div", {class:"hs", text: c.summary}));
  if (c.details.length) body.append(el("ul", {}, ...c.details.map(t => el("li", {text: t}))));
  if (c.hint) body.append(el("div", {class:"hint", text: "What to do: " + c.hint}));
  return el("div", {class: "group hcheck hc-" + c.status},
    el("div", {class:"gh"}, el("span", {text: c.title}), el("span", {class: "badge st-" + c.status, text: STATUS_TEXT[c.status]})), body);
}
function renderHealth() {
  const root = $("#detail"), d = healthData, form = el("div", {class:"form"});
  form.append(el("div", {class:"actions", style:"margin:0 0 4px;justify-content:space-between"},
    el("h2", {style:"margin:0", text: healthTarget === ENV_KEY ? "Environment variables" : "Profile " + healthTarget}),
    el("span", {class:"actions", style:"margin:0"},
      el("button", {text:"Copy diagnostics", title:"A support report for an issue: secrets, home-folder paths, user name, e-mails and tunnel IDs removed", onclick: copyDiagnostics}),
      el("button", {text:"Check again", onclick: () => checkHealth(healthTarget)}))));
  if (d.error) { form.append(el("div", {class:"banner bad", text: d.error})); root.replaceChildren(form); return; }
  form.append(el("div", {class:"chips"}, chip("checked", fmtTime(d.checked_at)), chip("jobs folder", d.jobs_dir)));
  const worst = d.checks.filter(c => c.status === d.overall).map(c => c.title).join(", ");
  const verdict = d.overall === "ok" ? "Everything checked is ready."
    : d.overall === "warn" ? "Usable; take a look at: " + worst + "." : "Not ready: " + worst + ".";
  form.append(el("div", {class: "banner " + {ok: "ok", warn: "warn", fail: "bad"}[d.overall], text: verdict}));
  for (const c of d.checks) form.append(healthCard(c));
  if (d.active_jobs.length) {
    form.append(el("div", {class:"group"}, el("div", {class:"gh"}, el("span", {text: "Running and queued jobs"})),
      ...d.active_jobs.map(j => el("div", {class:"ajob"},
        el("span", {class: "badge " + j.status, text: j.status}),
        el("span", {class:"pv", text: j.preview || "(no prompt)", title: j.preview || ""}),
        j.process_alive === false ? el("span", {class:"st-warn", text:"process gone"}) : null,
        el("span", {class:"id", text: fmtTime(j.started_at || j.created_at)}),
        el("button", {text:"Open", onclick: () => openJob(j.job_id)})))));
  }
  form.append(el("div", {class:"help", style:"color:var(--muted);font-size:12px", text: healthTarget === ENV_KEY
    ? "Uses the TASKWEAVE_* variables of the window that started the control center, which may differ from your tunnel launcher's."
    : "Uses the profile's values. Variables set in a launcher override them. Whether the tunnel client is running is not checked here."}));
  root.replaceChildren(form);
}

/* ---- first-run setup (control center only) ---- */
const WIZ_STEPS = ["Folders", "Checks", "Test task", "Connect"];
let wiz = null, wizTimer = null;
const authHeaders = () => ({"Content-Type": "application/json", "X-TaskWeave-Token": BOOT.token || ""});
async function wizCall(method, path, body) {
  let data = {}, ok = false;
  try {
    const r = await fetch(path, {method, headers: authHeaders(), body: body ? JSON.stringify(body) : undefined});
    ok = r.ok; data = await r.json();
  } catch {}
  return {ok, data};
}
function wizStart() {
  const sug = settingsData.onboarding;
  const pre = sug.prefill || {};
  wiz = {step: 0, values: {workspace: pre.workspace || sug.suggested_workspace, jobs_dir: pre.jobs_dir || settingsData.default_jobs_dir || "", claude_bin: pre.claude_bin || ""},
         errors: {}, notice: null, picker: null, check: null, busy: false, test: null, name: "taskweave", saved: null, client: "claude",
         claude: null, claudeLoading: false, claudeError: null, claudePath: "", claudePreview: null, claudeResult: null,
         claudeReplace: false, claudeBusy: false};
  renderWizard();
}
function wizValues() {
  const v = {workspace: wiz.values.workspace.trim(), jobs_dir: wiz.values.jobs_dir.trim()};
  if (wiz.values.claude_bin.trim()) v.claude_bin = wiz.values.claude_bin.trim();
  return v;
}
function wizGo(step) { wiz.step = step; wiz.notice = null; renderWizard(); $("#detail").scrollTop = 0; }
function renderWizardSteps() {
  const box = $("#list");
  box.replaceChildren(el("div", {class:"count", text: "First-run setup"}));
  WIZ_STEPS.forEach((title, i) => {
    const done = i < wiz.step;
    box.append(el("div", {class: "prof" + (i === wiz.step ? " sel" : ""), onclick: () => { if (done) wizGo(i); }},
      el("div", {}, el("b", {text: (i + 1) + ". " + title}), done ? el("span", {class:"stepdone", text: "  done"}) : null)));
  });
}
async function wizPick(key, path) {
  const {ok, data} = await wizCall("GET", "/api/onboarding/folders" + (path ? "?path=" + encodeURIComponent(path) : ""));
  wiz.picker = ok ? {key, data} : {key, data: null, error: data.error || "That folder could not be listed."};
  renderWizard();
}
async function wizCreate(key) {
  const path = wiz.values[key].trim();
  if (!path) { wiz.errors[key] = "Type a folder path first."; renderWizard(); return; }
  const {ok, data} = await wizCall("POST", "/api/onboarding/folder", {path});
  if (!ok) { wiz.errors[key] = data.error || "The folder could not be created."; renderWizard(); return; }
  wiz.values[key] = data.path; delete wiz.errors[key];
  wiz.notice = {kind: "ok", lines: ["Folder ready: " + data.path]};
  renderWizard();
}
function joinPath(base, name) {
  const sep = base.includes("\\") ? "\\" : "/";
  return base + (/[\\/]$/.test(base) ? "" : sep) + name;
}
function wizFolderRow(key, label, help) {
  const input = el("input", {type:"text", id: "w-" + key});
  input.value = wiz.values[key];
  input.addEventListener("input", e => { wiz.values[key] = e.target.value; });
  const picker = wiz.picker && wiz.picker.key === key ? wiz.picker : null;
  const browse = el("button", {text:"Browse…", onclick: () => picker ? (wiz.picker = null, renderWizard()) : wizPick(key, wiz.values[key].trim())});
  const parts = [input, wiz.errors[key] ? el("div", {class:"err", text: wiz.errors[key]}) : null, el("div", {class:"help", text: help}),
    el("div", {class:"rowbtns"}, browse, el("button", {text:"Create it for me", onclick: () => wizCreate(key)}))];
  if (picker) {
    const box = el("div", {class:"picker"});
    if (!picker.data) box.append(el("div", {class:"pkh st-fail", text: picker.error}));
    else {
      box.append(el("div", {class:"pkh", text: picker.data.path}));
      if (picker.data.parent) box.append(el("div", {class:"pk", text:".. (up)", onclick: () => wizPick(key, picker.data.parent)}));
      for (const name of picker.data.folders) box.append(el("div", {class:"pk", text: name, onclick: () => wizPick(key, joinPath(picker.data.path, name))}));
      if (!picker.data.folders.length) box.append(el("div", {class:"pkh", text:"No subfolders here."}));
      if (picker.data.truncated) box.append(el("div", {class:"pkh", text:"Only the first folders are shown; type the path instead."}));
    }
    const use = el("button", {text:"Use this folder", onclick: () => { if (picker.data) { wiz.values[key] = picker.data.path; wiz.picker = null; delete wiz.errors[key]; renderWizard(); } }});
    parts.push(box, el("div", {class:"rowbtns"}, use));
  }
  return el("div", {class:"row"}, el("label", {text: label, for: "w-" + key}), el("div", {}, ...parts));
}
function wizFolders() {
  const form = el("div", {class:"form"}, el("h2", {text:"Choose your folders"}),
    el("div", {class:"help", style:"color:var(--muted);margin-bottom:6px", text:"TaskWeave runs the coding agent inside one workspace folder and keeps each job under a jobs folder. Type a path, browse for one, or let TaskWeave create it."}));
  if (wiz.notice) form.append(el("div", {class: "banner " + wiz.notice.kind}, ...wiz.notice.lines.map(l => el("div", {text: l}))));
  if (wiz.errors._general) form.append(el("div", {class:"banner bad", text: wiz.errors._general}));
  form.append(el("div", {class:"group"}, el("div", {class:"gh"}, el("span", {text:"Folders"})),
    wizFolderRow("workspace", "Workspace", "The only folder the agent can read and, if you allow it later, change. A new empty folder is a good start."),
    wizFolderRow("jobs_dir", "Jobs folder", "Where each job keeps its prompt, report and metadata."),
    wizFolderRow("claude_bin", "Claude CLI (optional)", "Leave empty to use the claude command found on this computer.")));
  const next = el("button", {class:"primary", text: wiz.busy ? "Checking…" : "Next: check the setup", onclick: wizRunChecks});
  next.disabled = wiz.busy;
  form.append(el("div", {class:"actions"}, next));
  return form;
}
async function wizRunChecks() {
  if (wiz.busy) return;
  wiz.busy = true; wiz.errors = {}; wiz.notice = null; renderWizard();
  const {ok, data} = await wizCall("POST", "/api/onboarding/check", {values: wizValues()});
  wiz.busy = false;
  if (!ok) {
    wiz.errors = data.errors || {_general: data.error || "The setup could not be checked."};
    wiz.step = 0; renderWizard();
    return;
  }
  wiz.check = data; wiz.step = 1; renderWizard(); $("#detail").scrollTop = 0;
}
function wizChecks() {
  const d = wiz.check, form = el("div", {class:"form"}, el("h2", {text:"Check the setup"}));
  const worst = d.checks.filter(c => c.status === d.overall).map(c => c.title).join(", ");
  form.append(el("div", {class: "banner " + {ok: "ok", warn: "warn", fail: "bad"}[d.overall],
    text: d.overall === "ok" ? "Everything checked is ready." : d.overall === "warn" ? "Usable; take a look at: " + worst + "." : "Not ready: " + worst + "."}));
  for (const c of d.checks) form.append(healthCard(c));
  const again = el("button", {text: wiz.busy ? "Checking…" : "Check again", onclick: wizRunChecks});
  const next = el("button", {class:"primary", text:"Next: test task", onclick: () => { wiz.test = null; wizGo(2); }});
  again.disabled = wiz.busy; next.disabled = d.overall === "fail";
  form.append(el("div", {class:"actions"}, el("button", {text:"Back", onclick: () => wizGo(0)}), again, next));
  if (d.overall === "fail") form.append(el("div", {class:"help", style:"color:var(--muted);font-size:12px", text:"Fix the problems above, then check again."}));
  return form;
}
async function wizStartTest() {
  const {ok, data} = await wizCall("POST", "/api/onboarding/test", {values: wizValues()});
  if (!ok && !(data && data.error === "A test is already running.")) {
    wiz.test = {state: "done", result: {ok: false, retry: false, reason: data.error || "The test could not start.", reply: ""}};
    renderWizard();
    return;
  }
  wiz.test = {state: "running"}; renderWizard(); wizPoll();
}
function wizPoll() {
  clearTimeout(wizTimer);
  wizTimer = setTimeout(async () => {
    if (view !== "setup" || !wiz || wiz.step !== 2) return;
    const {ok, data} = await wizCall("GET", "/api/onboarding/test");
    if (!ok) { wiz.test = {state: "done", result: {ok: false, retry: true, reason: data.error || "Lost contact with the control center.", reply: ""}}; renderWizard(); return; }
    wiz.test = data; renderWizard();
    if (data.state === "running") wizPoll();
  }, 1500);
}
function wizTest() {
  const sug = settingsData.onboarding, t = wiz.test, form = el("div", {class:"form"}, el("h2", {text:"Send a test task"}),
    el("div", {class:"help", style:"color:var(--muted);margin-bottom:6px", text:`This sends one tiny read-only request with no tools to your signed-in coding agent and expects an exact reply. It spends some model usage, usually well under the cap of $${Number(sug.test_cost_usd).toFixed(2)}, and stops after ${sug.test_timeout_seconds} seconds.`}));
  const running = t && t.state === "running", done = t && t.state === "done", r = done ? t.result : null;
  if (running) form.append(el("div", {class:"banner", text:"Running the test… this usually takes under a minute."}));
  if (r && r.ok) form.append(el("div", {class:"banner ok"}, el("div", {text:"Ready: the agent answered the test task."}), r.cli_version ? el("div", {class:"help", text:"Coding CLI " + r.cli_version}) : null));
  if (r && !r.ok) form.append(el("div", {class:"banner bad"}, el("div", {text: r.retry ? "The test did not go through, but this looks temporary. Try again." : "The test failed."}),
    r.reason ? el("div", {class:"help", text: r.reason}) : null));
  const go = el("button", {class: r && r.ok ? "" : "primary", text: running ? "Running…" : r ? "Run the test again" : "Send the test task", onclick: wizStartTest});
  go.disabled = running;
  const actions = el("div", {class:"actions"}, el("button", {text:"Back", onclick: () => wizGo(1)}), go);
  if (r && r.ok) actions.append(el("button", {class:"primary", text:"Next: connect a client", onclick: () => wizGo(3)}));
  else if (r && !r.retry) actions.append(el("button", {text:"Continue without a passing test", onclick: () => wizGo(3)}));
  form.append(actions);
  return form;
}
function wizSnippet() {
  const sug = settingsData.onboarding, name = wiz.saved;
  const custom = settingsData.path !== sug.default_settings_path;
  if (wiz.client === "claude") {
    if (!wiz.claude || !wiz.claude.entry) {
      return ["", "The TaskWeave entry is loading from the control center."];
    }
    return [JSON.stringify({mcpServers: {taskweave: wiz.claude.entry}}, null, 2),
      "This is the same entry the button writes. You can also add it under mcpServers in claude_desktop_config.json (Claude Desktop, Settings, Developer, Edit Config), then restart Claude Desktop."];
  }
  return ["taskweave --profile " + name + (custom ? " --config \"" + settingsData.path + "\"" : "") + " --transport http --port 8080",
    "ChatGPT needs a public HTTPS address for the local endpoint 127.0.0.1:8080/mcp, so it needs a tunnel and a connector that you create yourself, plus TASKWEAVE_AUTH_TOKEN set to a secret of your own. TaskWeave does not automate that part yet; the README walks through it."];
}
async function wizClaudeLoad() {
  if (!wiz.saved || wiz.claudeLoading) return;
  wiz.claudeLoading = true; wiz.claudeError = null; renderWizard();
  const {ok, data} = await wizCall("GET", "/api/claude-desktop?profile=" + encodeURIComponent(wiz.saved));
  wiz.claudeLoading = false;
  if (!ok) { wiz.claudeError = data.error || "The Claude Desktop config could not be read."; renderWizard(); return; }
  wiz.claude = data;
  const list = data.candidates || [];
  if (!wiz.claudePath && list.length) wiz.claudePath = list[0].path;
  if (!data.entry) wiz.claudeError = "Save the profile first, then try again.";
  renderWizard();
}
async function wizClaudePreview() {
  const path = (wiz.claudePath || "").trim();
  if (!path) { wiz.claudeError = "Choose the config file first."; renderWizard(); return; }
  wiz.claudeBusy = true; wiz.claudeError = null; wiz.claudeResult = null; renderWizard();
  const {ok, data} = await wizCall("POST", "/api/claude-desktop/preview", {profile: wiz.saved, path});
  wiz.claudeBusy = false;
  if (!ok) { wiz.claudeError = data.error || "The change could not be previewed."; wiz.claudePreview = null; renderWizard(); return; }
  wiz.claudePreview = data; wiz.claudeReplace = false; renderWizard();
}
async function wizClaudeApply() {
  const p = wiz.claudePreview;
  if (!p) return;
  wiz.claudeBusy = true; wiz.claudeError = null; renderWizard();
  const {ok, data} = await wizCall("POST", "/api/claude-desktop/apply", {
    profile: wiz.saved, path: p.path, config_hash: p.config_hash, confirm: true,
    replace: p.status === "different" && wiz.claudeReplace});
  wiz.claudeBusy = false;
  if (!ok) {
    wiz.claudeError = data.error || "The change could not be applied.";
    if (data.code === "changed") wiz.claudePreview = null;
    renderWizard(); return;
  }
  wiz.claudeResult = data; wiz.claudePreview = null; wiz.claudeError = null; renderWizard();
}
function wizClaudePanel() {
  const box = el("div", {class:"group"}, el("div", {class:"gh"}, el("span", {text:"Add to Claude Desktop"})));
  if (wiz.claudeLoading) { box.append(el("div", {class:"banner", text:"Looking for the Claude Desktop config file..."})); return box; }
  if (wiz.claudeError) {
    box.append(el("div", {class:"banner bad", text: wiz.claudeError}));
    box.append(el("div", {class:"actions"}, el("button", {text:"Try again", onclick: () => { wiz.claudeError = null; wiz.claude = null; renderWizard(); }})));
    return box;
  }
  if (wiz.claudeResult) {
    const r = wiz.claudeResult;
    box.append(el("div", {class:"banner ok"},
      el("div", {text: r.status === "unchanged" ? r.message : "TaskWeave was added to Claude Desktop."}),
      r.backup ? el("div", {class:"help", text:"Backup: " + r.backup}) : null,
      r.restart_required ? el("div", {class:"help", text:"Quit Claude Desktop completely, including from the system tray, then start it again."}) : null));
    if (r.backup) box.append(el("div", {class:"help", text:"To undo, close Claude Desktop and put the backup file back in place of claude_desktop_config.json."}));
    box.append(el("div", {class:"actions"}, el("button", {text:"Check again", onclick: () => { wiz.claudeResult = null; wiz.claude = null; wiz.claudePreview = null; renderWizard(); }})));
    return box;
  }
  if (!wiz.claude) { box.append(el("div", {class:"help", text:"The config file has not been checked yet."})); return box; }
  if (wiz.claude.platform && wiz.claude.platform.indexOf("linux") === 0) {
    box.append(el("div", {class:"help", text:"Claude Desktop is not an official Linux application. Use the snippet above."}));
    return box;
  }
  if (!wiz.claude.entry) { box.append(el("div", {class:"banner bad", text:"Save the profile first, then try again."})); return box; }
  const list = wiz.claude.candidates || [];
  if (!list.length) {
    box.append(el("div", {class:"banner warn", text:"No claude_desktop_config.json was found. Open Claude Desktop, then Settings, Developer, Edit Config. That creates and opens the file. Copy its full path here."}));
    const input = el("input", {type:"text", id:"w-claude-path"});
    input.value = wiz.claudePath;
    input.addEventListener("input", e => { wiz.claudePath = e.target.value; });
    box.append(el("div", {class:"row"}, el("label", {text:"Config file", for:"w-claude-path"}), el("div", {}, input)));
  } else if (list.length === 1) {
    box.append(el("div", {class:"help", text:"Found " + list[0].path}));
  } else {
    const select = el("select");
    for (const candidate of list) {
      const when = candidate.modified ? " (modified " + candidate.modified + ")" : "";
      const option = el("option", {value: candidate.path, text: candidate.path + when + (candidate.has_taskweave ? " (TaskWeave is already there)" : "")});
      if (candidate.path === wiz.claudePath) option.selected = true;
      select.append(option);
    }
    select.addEventListener("change", e => { wiz.claudePath = e.target.value; wiz.claudePreview = null; renderWizard(); });
    box.append(el("div", {class:"row"}, el("label", {text:"Config file"}), el("div", {}, select)));
  }
  if (wiz.claudePreview) {
    const p = wiz.claudePreview;
    box.append(el("div", {class:"banner", text: p.description}));
    if (p.other_servers && p.other_servers.length) box.append(el("div", {class:"help", text:"Other servers in the file: " + p.other_servers.join(", ")}));
    if (p.status === "different" && p.old) {
      box.append(el("div", {class:"help", text:"Current command: " + (p.old.command || "(none)")}));
      box.append(el("div", {class:"help", text:"Current args: " + ((p.old.args || []).join(" ") || "(none)")}));
      box.append(el("div", {class:"help", text:"New command: " + p.entry.command}));
      box.append(el("div", {class:"help", text:"New args: " + ((p.entry.args || []).join(" "))}));
      if (p.old.env_keys && p.old.env_keys.length) box.append(el("div", {class:"help", text:"Current env names: " + p.old.env_keys.join(", ")}));
      const check = el("input", {type:"checkbox", id:"w-claude-replace"});
      check.checked = wiz.claudeReplace;
      check.addEventListener("change", e => { wiz.claudeReplace = e.target.checked; renderWizard(); });
      box.append(el("div", {class:"row"}, el("label", {for:"w-claude-replace", text:"Replace the existing TaskWeave entry"}), check));
    }
    if (p.status !== "unchanged") {
      box.append(el("div", {class:"help", text:"Quit Claude Desktop completely, including from the system tray, before you apply. The file formatting may change; the backup keeps the original."}));
      const can = p.status !== "different" || wiz.claudeReplace;
      const apply = el("button", {class:"primary", text: p.status === "different" ? "Replace the entry" : "Add to Claude Desktop", onclick: wizClaudeApply});
      apply.disabled = !can || wiz.claudeBusy;
      box.append(el("div", {class:"actions"}, apply, el("button", {text:"Preview again", onclick: wizClaudePreview})));
    } else {
      box.append(el("div", {class:"actions"}, el("button", {text:"Check again", onclick: wizClaudePreview})));
    }
    return box;
  }
  const preview = el("button", {class:"primary", text:"Preview the change", onclick: wizClaudePreview});
  preview.disabled = !wiz.claudePath || wiz.claudeBusy;
  box.append(el("div", {class:"actions"}, preview));
  return box;
}
async function wizSave() {
  const name = wiz.name.trim();
  if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(name)) { wiz.errors = {_name: "Use letters, digits, - and _ (up to 40)."}; renderWizard(); return; }
  if (settingsData.profiles[name] && !confirm(`A profile named ${name} already exists. Replace its settings with these?`)) return;
  wiz.errors = {};
  const {ok, data} = await writeSettings("PUT", name, {values: wizValues()});
  if (!ok) { wiz.errors = {_name: data.error || "Saving failed."}; renderWizard(); return; }
  settingsData = data; fillFolderPicker(); wiz.saved = name;
  wiz.claude = null; wiz.claudeError = null; wiz.claudePreview = null; wiz.claudeResult = null; wiz.claudePath = "";
  renderWizard();
}
function wizConnect() {
  const form = el("div", {class:"form"}, el("h2", {text:"Save and connect a client"}));
  if (!wiz.saved) {
    const input = el("input", {type:"text", id:"w-name"});
    input.value = wiz.name;
    input.addEventListener("input", e => { wiz.name = e.target.value; });
    form.append(el("div", {class:"group"}, el("div", {class:"gh"}, el("span", {text:"Profile"})),
      el("div", {class:"row"}, el("label", {text:"Profile name", for:"w-name"}), el("div", {}, input,
        wiz.errors._name ? el("div", {class:"err", text: wiz.errors._name}) : null,
        el("div", {class:"help", text:"Saved to your settings file. You start the server with this name."})))));
    form.append(el("div", {class:"actions"}, el("button", {text:"Back", onclick: () => wizGo(2)}), el("button", {class:"primary", text:"Save the profile", onclick: wizSave})));
    return form;
  }
  const cmd = settingsData.launch[wiz.saved];
  form.append(el("div", {class:"banner ok", text: `Profile ${wiz.saved} is saved.`}),
    el("div", {class:"banner"}, el("div", {text:"Start the server with this command:"}), el("code", {class:"cmd", text: cmd}),
      el("div", {class:"actions", style:"margin:8px 0 0"}, copyBtn(() => cmd))));
  const tabs = el("div", {class:"actions", style:"margin-bottom:0"}, ...[["claude", "Claude Desktop"], ["chatgpt", "ChatGPT"]].map(([id, label]) =>
    el("button", {class: wiz.client === id ? "primary" : "", text: label, onclick: () => { wiz.client = id; renderWizard(); }})));
  const [snippet, note] = wizSnippet();
  form.append(el("div", {class:"group"}, el("div", {class:"gh"}, el("span", {text:"Register TaskWeave with your client"})),
    el("div", {class:"hb", style:"padding:10px 14px"}, tabs, el("pre", {class:"raw", style:"background:var(--code);border-radius:6px;margin-top:8px", text: snippet}),
      el("div", {class:"actions", style:"margin:8px 0"}, copyBtn(() => snippet)), el("div", {class:"help", style:"color:var(--muted);font-size:12.5px", text: note}),
      wiz.client === "chatgpt" ? el("div", {class:"actions"}, el("button", {text:"Open the Connect page", onclick: () => showView("connect")})) : null)));
  if (wiz.client === "claude") {
    if (!wiz.claude && !wiz.claudeLoading && !wiz.claudeError) setTimeout(wizClaudeLoad, 0);
    form.append(wizClaudePanel());
  }
  form.append(el("div", {class:"actions"}, el("button", {class:"primary", text:"Open the control center", onclick: () => showView("jobs")}),
    el("button", {text:"Review in Settings", onclick: () => showView("settings", wiz.saved)})));
  return form;
}
function renderWizard() {
  renderWizardSteps();
  const body = [wizFolders, wizChecks, wizTest, wizConnect][wiz.step]();
  $("#detail").replaceChildren(body);
}
/* ---- connect to ChatGPT through the OpenAI tunnel client (control center only, Windows) ---- */
let conn = null;
async function connStart() {
  if (conn && conn.timer) clearInterval(conn.timer);
  const {ok, data} = await wizCall("GET", "/api/connect");
  if (!ok) { $("#detail").replaceChildren(el("div", {class:"empty", text: data.error || "The Connect page could not load."})); return; }
  const profiles = data.profiles || [];
  conn = {info: data, profile: profiles.includes("taskweave") ? "taskweave" : (profiles[0] || ""), variant: "variables",
          folder: data.folder || "", clientPath: "", busy: "", launcher: null, proof: null, client: null, offline: null, notice: null,
          tp: {tunnelId: (data.tunnel_profile && data.tunnel_profile.tunnel_id) || "", keySource: "env", keyFile: "",
               port: data.tunnel_profile && data.tunnel_profile.port ? String(data.tunnel_profile.port) : "", result: null, script: null},
          watch: {ready: null, since: null, found: null, error: null}, timer: null, ticking: false};
  if (data.windows) conn.timer = setInterval(connTick, 2500);
  renderConnect();
}
function connEnc(v) { return encodeURIComponent(v || ""); }
async function connTick() {
  if (!conn) return;
  if (view !== "connect") { clearInterval(conn.timer); return; }
  if (document.hidden || conn.ticking) return;
  conn.ticking = true;
  try {
    if (conn.info.tunnel_profile) {
      const port = conn.tp.port.trim();
      const r = await wizCall("GET", "/api/connect/ready?folder=" + connEnc(conn.folder) + (port ? "&port=" + connEnc(port) : ""));
      conn.watch.ready = r.ok ? r.data : {state: "error", reason: r.data.error || "The readiness check failed."};
    }
    if (conn.watch.since) {
      const r = await wizCall("GET", "/api/connect/first-job?profile=" + connEnc(conn.profile) + "&folder=" + connEnc(conn.folder) + "&since=" + connEnc(conn.watch.since));
      if (r.ok) { conn.watch.found = r.data; conn.watch.error = null; } else { conn.watch.error = r.data.error || "The jobs folder could not be read."; }
    }
    connPaint();
  } finally { conn.ticking = false; }
}
async function connWatch() {
  const r = await wizCall("GET", "/api/connect/first-job?profile=" + connEnc(conn.profile) + "&folder=" + connEnc(conn.folder));
  if (!r.ok) { conn.watch.error = r.data.error || "Watching could not start."; renderConnect(); return; }
  conn.watch.since = r.data.since; conn.watch.found = r.data; conn.watch.error = null;
  renderConnect();
}
function connReadyView() {
  const w = conn.watch.ready, kids = [];
  if (!w) kids.push(el("div", {class:"help", style:"color:var(--muted)", text:"Create the tunnel profile first; then this light shows whether the tunnel client reports ready."}));
  else if (w.state === "ready") kids.push(el("div", {class:"banner ok", text:"The tunnel client reports ready on port " + w.port + "."}));
  else if (w.state === "down") kids.push(el("div", {class:"banner warn", text: "Not running: " + w.reason}));
  else if (w.state === "not_ready") kids.push(el("div", {class:"banner warn", text:"Not ready yet. " + (w.reason || "") + " After starting the tunnel, wait a moment and retry; a new role can take up to 30 minutes."}));
  else kids.push(el("div", {class:"banner bad", text: w.reason || "The readiness check failed."}));
  return kids;
}
function connJobsView() {
  const w = conn.watch, kids = [];
  if (w.error) kids.push(el("div", {class:"banner bad", text: w.error}));
  if (!w.since) { kids.push(el("div", {class:"help", style:"color:var(--muted)", text:"Not watching yet."})); return kids; }
  const f = w.found || {jobs: [], count: 0};
  kids.push(el("div", {class:"help", style:"color:var(--muted)", text:"Watching for jobs created after " + new Date(w.since).toLocaleTimeString() + ". " + (f.count || 0) + " found."}));
  for (const j of f.jobs || []) kids.push(el("div", {class:"help", text: j.job_id + "  " + j.status + (j.mode ? "  " + j.mode : "") + "  " + new Date(j.created_at).toLocaleTimeString()}));
  if (f.completed) kids.push(el("div", {class:"banner ok", text:"A job was created and completed after you pressed Watch. That shows something submitted a job and TaskWeave ran it. It counts as ChatGPT through the tunnel only if you sent the prompt from ChatGPT."}));
  else if (!(f.jobs || []).length) kids.push(el("div", {class:"help", style:"color:var(--muted)", text:"Waiting for a job. Send the prompt below from ChatGPT."}));
  return kids;
}
function connPaint() {
  const a = $("#conn-ready"), b = $("#conn-jobs");
  if (a) a.replaceChildren(...connReadyView());
  if (b) b.replaceChildren(...connJobsView());
}
function connProfile() {
  const tp = conn.tp, body = {folder: conn.folder, path: conn.clientPath.trim(), tunnel_id: tp.tunnelId.trim(), key_source: tp.keySource};
  if (tp.keySource === "file") body.key_file = tp.keyFile.trim();
  if (tp.port.trim()) body.port = tp.port.trim();
  connRun("profile", "/api/connect/profile", body, (ok, d) => {
    if (!ok) { tp.result = {ok: false, reason: d.reason || d.error || "The profile could not be created.", hint: d.hint, note: d.note}; return; }
    tp.result = Object.assign({message: d.created ? "Profile created in " + d.profile_dir : "The profile was already there and is being reused (" + d.profile_dir + ")."}, d);
    if (d.tunnel_id) tp.tunnelId = d.tunnel_id;
    if (d.port) tp.port = String(d.port);
    conn.info.tunnel_profile = {name: d.profile, port: d.port, tunnel_id: d.tunnel_id, key_reference: d.key_reference};
    tp.script = null;
  });
}
function connScript(preview, overwrite) {
  const body = {folder: conn.folder, path: conn.clientPath.trim(), preview: preview === true, overwrite: overwrite === true};
  connRun(preview ? "scriptpreview" : "script", "/api/connect/start-script", body, (ok, d) => {
    if (ok) { conn.tp.script = {data: d, written: d.written === true}; if (d.written) conn.info.start_script_exists = true; return; }
    if (d && d.written === false && d.ps1_path) { conn.tp.script = {data: d, askReplace: true}; return; }
    conn.tp.script = {error: d.error || "The start script could not be made."};
  });
}
function connSteps() {
  const box = $("#list");
  box.replaceChildren(el("div", {class:"count", text: "Connect to ChatGPT"}));
  for (const [i, title] of ["Prepare on OpenAI", "Launcher", "Tunnel client", "Tunnel profile and start script", "Start and watch"].entries()) {
    box.append(el("div", {class:"prof", onclick: () => { const t = $("#conn-step-" + i); if (t) t.scrollIntoView({block:"start"}); }},
      el("div", {}, el("b", {text: (i + 1) + ". " + title}))));
  }
}
function connResult(r) {
  if (!r) return null;
  if (r.ok) return el("div", {class:"banner ok"}, el("div", {text: r.message || "Passed."}), r.note ? el("div", {class:"help", text: r.note}) : null);
  return el("div", {class:"banner bad"}, el("div", {text: r.reason || r.error || "The check failed."}),
    r.hint ? el("div", {class:"help", style:"color:var(--text)", text: "What to do: " + r.hint}) : null,
    r.note ? el("div", {class:"help", text: r.note}) : null);
}
async function connRun(key, path, body, apply) {
  if (conn.busy) return;
  conn.busy = key; conn.notice = null; renderConnect();
  const {ok, data} = await wizCall("POST", path, body);
  conn.busy = "";
  apply(ok, data);
  renderConnect();
}
function connButton(label, key, onclick, cls) {
  const b = el("button", {class: cls || "", text: conn.busy === key ? "Working…" : label, onclick});
  b.disabled = !!conn.busy;
  return b;
}
function connLauncherBody(extra) {
  return Object.assign({profile: conn.profile, variant: conn.variant, folder: conn.folder}, extra || {});
}
function connPreview() {
  connRun("preview", "/api/connect/launcher", connLauncherBody({preview: true}), (ok, d) => {
    conn.launcher = ok ? {preview: d} : {error: d.error || "The launcher could not be generated."};
  });
}
function connWrite(overwrite) {
  connRun("write", "/api/connect/launcher", connLauncherBody({overwrite: overwrite === true}), (ok, d) => {
    if (ok) { conn.launcher = {preview: d, written: true}; conn.info.launcher_exists = true; conn.proof = null; return; }
    if (d && d.exists !== undefined && d.written === false && d.error) { conn.launcher = {preview: d, askReplace: true}; return; }
    conn.launcher = {error: d.error || "The launcher could not be written."};
  });
}
function connProve() {
  connRun("prove", "/api/connect/prove", {folder: conn.folder}, (ok, d) => {
    conn.proof = ok ? Object.assign({}, d, {message: "The launcher answered like TaskWeave should: two MCP replies and " + (d.tools || 0) + " tools."})
                    : {ok: false, reason: d.error || "The launcher could not be checked."};
  });
}
function connFindClient() {
  connRun("client", "/api/connect/tunnel-client", {path: conn.clientPath.trim()}, (ok, d) => {
    if (!ok) { conn.client = {ok: false, reason: d.error || "The tunnel client could not be checked."}; return; }
    if (!d.found) { conn.client = {ok: false, reason: "tunnel-client was not found on this computer. Download it (step 1) and enter its full path."}; return; }
    if (d.path && !conn.clientPath.trim()) conn.clientPath = d.path;
    conn.client = Object.assign({message: "tunnel-client " + (d.version || "") + " found."}, d, {ok: d.ok && d.supported, reason: d.reason || d.note});
  });
}
function connOffline() {
  connRun("offline", "/api/connect/dev-proxy", {path: conn.clientPath.trim(), folder: conn.folder}, (ok, d) => {
    conn.offline = Object.assign({message: "The tunnel client reached TaskWeave through your launcher, offline."}, ok ? d : {ok: false, reason: d.reason || d.error || "The offline check failed.", hint: d.hint, note: d.note});
  });
}
function connCard(index, title, ...kids) {
  return el("div", {class:"group", id: "conn-step-" + index}, el("div", {class:"gh"}, el("span", {text: (index + 1) + ". " + title})),
    el("div", {class:"hb", style:"padding:10px 14px"}, ...kids));
}
function renderConnect() {
  connSteps();
  const info = conn.info, form = el("div", {class:"form"}, el("h2", {text:"Connect to ChatGPT"}),
    el("div", {class:"help", style:"color:var(--muted);margin-bottom:6px", text:"ChatGPT reaches TaskWeave through the OpenAI tunnel client, which starts TaskWeave itself. This page prepares and checks the part on this computer. It cannot create the tunnel, supply your runtime key or create the connector in ChatGPT, and a green check here does not prove those."}));
  if (!info.windows) {
    form.append(el("div", {class:"banner warn", text:"These steps were verified on Windows only. On macOS and Linux follow the manual steps in the README."}));
    $("#detail").replaceChildren(form);
    return;
  }
  if (!info.taskweave_exe) form.append(el("div", {class:"banner warn", text:"The taskweave command was not found next to this control center, so a launcher cannot be generated. Install TaskWeave in its own virtual environment first."}));
  const m = info.manifest;
  form.append(connCard(0, "Prepare on OpenAI (nothing to check here)",
    el("ul", {style:"margin:0 0 0 18px;padding:0"},
      el("li", {text:"A tunnel in your OpenAI organization, and its tunnel ID."}),
      el("li", {text:"A runtime API key for the tunnel client (never an admin key). It is never typed into this page."}),
      el("li", {text:"The Tunnels Read + Use roles. A new role can take up to 30 minutes to take effect."}),
      el("li", {text:"A ChatGPT plan and workspace that allow custom MCP connectors, with the tunnel associated with that workspace."}))));
  const profile = el("select", {id:"conn-profile", onchange: e => { conn.profile = e.target.value; conn.launcher = null; }},
    ...(info.profiles.length ? info.profiles : [""]).map(p => el("option", {value: p, text: p || "(save a profile in Setup first)"})));
  profile.value = conn.profile;
  const variant = el("select", {id:"conn-variant", onchange: e => { conn.variant = e.target.value; conn.launcher = null; renderConnect(); }},
    el("option", {value:"variables", text:"Settings written into the launcher (most robust)"}),
    el("option", {value:"profile", text:"Use the profile (model and effort changes apply live)"}));
  variant.value = conn.variant;
  const folder = el("input", {type:"text", id:"conn-folder"});
  folder.value = conn.folder;
  folder.addEventListener("input", e => { conn.folder = e.target.value; });
  const launcher = [
    el("div", {class:"row"}, el("label", {text:"Profile", for:"conn-profile"}), el("div", {}, profile)),
    el("div", {class:"row"}, el("label", {text:"Launcher type", for:"conn-variant"}), el("div", {}, variant,
      el("div", {class:"help", text:"The profile type needs a settings file outside %LOCALAPPDATA%, because a tunnel client started from the Microsoft Store PowerShell cannot see that folder."}))),
    el("div", {class:"row"}, el("label", {text:"Folder", for:"conn-folder"}), el("div", {}, folder,
      el("div", {class:"help", text:"Where " + info.launcher_name + " is written. Plain ASCII path; a launcher cannot hold other characters safely."}))),
  ];
  const l = conn.launcher;
  const actions = el("div", {class:"actions"}, connButton("Preview", "preview", connPreview), connButton("Write the launcher", "write", () => connWrite(false), "primary"));
  if (l && l.askReplace) actions.append(connButton("Replace the existing launcher (keeps a .bak)", "write", () => connWrite(true)));
  if (info.launcher_exists) actions.append(connButton("Prove the launcher", "prove", connProve));
  launcher.push(actions);
  if (l && l.error) launcher.push(el("div", {class:"banner bad", text: l.error}));
  if (l && l.askReplace) launcher.push(el("div", {class:"banner warn", text:"A launcher is already there."}));
  if (l && l.preview) {
    for (const w of l.preview.warnings || []) launcher.push(el("div", {class:"banner warn", text: w}));
    if (l.written) launcher.push(el("div", {class:"banner ok", text: "Written: " + l.preview.path}));
    launcher.push(el("pre", {class:"raw", style:"background:var(--code);border-radius:6px", text: l.preview.text}),
      el("div", {class:"help", style:"color:var(--muted)", text:"The tunnel client takes this command (forward slashes are required, because it splits the command like a Unix shell):"}),
      el("code", {class:"cmd", text: l.preview.tunnel_command}), el("div", {class:"actions", style:"margin:8px 0"}, copyBtn(() => l.preview.tunnel_command)));
  }
  const proof = connResult(conn.proof);
  if (proof) launcher.push(proof);
  launcher.push(el("div", {class:"help", style:"color:var(--muted)", text:"Proving starts the launcher exactly as the tunnel client will, with --setup-check, so your real jobs folder is not touched, and expects exactly two MCP replies."}));
  form.append(connCard(1, "Launcher", ...launcher));
  const path = el("input", {type:"text", id:"conn-client", placeholder:"C:\\TaskWeave\\tunnel-client\\tunnel-client.exe"});
  path.value = conn.clientPath;
  path.addEventListener("input", e => { conn.clientPath = e.target.value; });
  const clientKids = [
    el("div", {class:"help", style:"color:var(--muted);margin-bottom:6px", text:"Download the full tunnel-client zip for Windows from the openai/tunnel-client releases page, extract it, and compare its SHA-256 with the one GitHub shows. TaskWeave never downloads or starts it on its own. Checked versions: " + m.verified.join(", ") + "; at least " + m.floor + " is needed."}),
    el("div", {class:"row", style:"padding:0 0 6px"}, el("label", {text:"tunnel-client.exe", for:"conn-client"}), el("div", {}, path)),
    el("div", {class:"actions"}, connButton("Find and check the version", "client", connFindClient),
      connButton("Offline check through the launcher", "offline", connOffline)),
  ];
  const c = connResult(conn.client);
  if (c) clientKids.push(c);
  const o = connResult(conn.offline);
  if (o) clientKids.push(o);
  clientKids.push(el("div", {class:"help", style:"color:var(--muted)", text:"The offline check runs tunnel-client dev proxy: no key, no tunnel and no network."}));
  form.append(connCard(2, "Tunnel client", ...clientKids));
  const tp = conn.tp;
  const tid = el("input", {type:"text", id:"conn-tid", placeholder:"tunnel_ followed by 32 letters or digits", autocomplete:"off"});
  tid.value = tp.tunnelId;
  tid.addEventListener("input", e => { tp.tunnelId = e.target.value; });
  const tport = el("input", {type:"text", id:"conn-port", placeholder:"8080"});
  tport.value = tp.port;
  tport.addEventListener("input", e => { tp.port = e.target.value; });
  const ksrc = el("select", {id:"conn-keysrc", onchange: e => { tp.keySource = e.target.value; renderConnect(); }},
    el("option", {value:"env", text:"Ask me for the key each time I start the tunnel (recommended)"}),
    el("option", {value:"file", text:"The key is in a file I keep (TaskWeave never opens it)"}));
  ksrc.value = tp.keySource;
  const profKids = [
    el("div", {class:"help", style:"color:var(--muted);margin-bottom:6px", text:"Needs tunnel-client 0.0.19 or newer, and a written launcher. The profile is created by the tunnel client itself, in a tunnel-profiles folder next to the launcher. The runtime key is never typed on this page: the start script asks for it in its own window."}),
    el("div", {class:"row"}, el("label", {text:"Tunnel ID", for:"conn-tid"}), el("div", {}, tid,
      el("div", {class:"help", text:"From Tunnels management on the OpenAI Platform. It is not a secret, but keep it private."}))),
    el("div", {class:"row"}, el("label", {text:"Runtime key", for:"conn-keysrc"}), el("div", {}, ksrc)),
  ];
  if (tp.keySource === "file") {
    const kf = el("input", {type:"text", id:"conn-keyfile", placeholder:"C:\\Keys\\tunnel-runtime-key.txt"});
    kf.value = tp.keyFile;
    kf.addEventListener("input", e => { tp.keyFile = e.target.value; });
    profKids.push(el("div", {class:"row"}, el("label", {text:"Key file", for:"conn-keyfile"}), el("div", {}, kf,
      el("div", {class:"help", text:"Only the path is used. If the profile format for a file is not accepted by your tunnel-client version, the check in the start script will say so."}))));
  }
  profKids.push(el("div", {class:"row"}, el("label", {text:"Port", for:"conn-port"}), el("div", {}, tport,
    el("div", {class:"help", text:"The tunnel client health listener, on this computer only. Empty means 8080."}))));
  profKids.push(el("div", {class:"actions"}, connButton("Create the tunnel profile", "profile", connProfile, "primary")));
  const pr = connResult(tp.result);
  if (pr) profKids.push(pr);
  if (info.tunnel_profile) {
    const s = tp.script;
    const acts = el("div", {class:"actions"}, connButton("Preview the start script", "scriptpreview", () => connScript(true)),
      connButton("Write the start script", "script", () => connScript(false), "primary"));
    if (s && s.askReplace) acts.append(connButton("Replace the existing start script (keeps a .bak)", "script", () => connScript(false, true)));
    profKids.push(el("div", {class:"help", style:"color:var(--muted);margin-top:8px", text:"The start script asks for your runtime key, runs the tunnel client check, and then starts the tunnel. It sets MCP_STDIO_FAILURE_POLICY to exit, so a broken launcher stops the tunnel client instead of being restarted silently."}), acts);
    if (s && s.error) profKids.push(el("div", {class:"banner bad", text: s.error}));
    if (s && s.askReplace) profKids.push(el("div", {class:"banner warn", text:"A start script is already there."}));
    if (s && s.data) {
      if (s.written) profKids.push(el("div", {class:"banner ok", text:"Written: " + s.data.cmd_path + " (double-click it, and leave its window open while ChatGPT uses TaskWeave)."}));
      profKids.push(el("pre", {class:"raw", style:"background:var(--code);border-radius:6px", text: s.data.text}));
    }
  }
  profKids.push(el("div", {class:"help", style:"color:var(--muted)", text:"Still done by hand for now: checking that the tunnel is running, and creating the connector in ChatGPT (README Steps 3g to 5)."}));
  form.append(connCard(3, "Tunnel profile and start script", ...profKids));
  const prompts = [
    "List the TaskWeave tools you can use.",
    "Use TaskWeave to start a job with the prompt: Read readme.txt in the workspace and summarize it in one sentence. Do not modify anything. Then check that job until it finishes and show me the result.",
  ];
  const watchKids = [
    el("div", {class:"help", style:"color:var(--muted);margin-bottom:6px", text:"Run taskweave-tunnel.cmd in a window of its own and leave it open. The light below asks the tunnel client health listener on this computer only. It is advisory: it does not check your key, your roles or the connector, and a healthy tunnel does not create the connector. Create it in ChatGPT (README Step 4) while the tunnel is running."}),
    el("div", {id:"conn-ready"}, ...connReadyView()),
    el("div", {class:"actions", style:"margin-top:8px"}, el("button", {text: conn.watch.since ? "Watch again from now" : "Watch for a job", onclick: connWatch})),
    el("div", {id:"conn-jobs"}, ...connJobsView()),
    el("div", {class:"help", style:"color:var(--muted);margin-top:8px", text:"Prompts to send from ChatGPT (read-only):"}),
  ];
  for (const p of prompts) watchKids.push(el("div", {class:"actions"}, el("code", {class:"cmd", text: p}), copyBtn(() => p)));
  watchKids.push(el("div", {class:"help", style:"color:var(--muted)", text:"From tunnel-client 0.0.19 a stopped TaskWeave process is restarted silently unless the start script sets the exit policy, which the generated script does. A job arriving is the only evidence for the key, the roles and the connector."}));
  form.append(connCard(4, "Start and watch", ...watchKids));
  $("#detail").replaceChildren(form);
}

/* ---- help: the user guides, grouped under headings ---- */
let guideData = null, guideSel = null;
const guideText = new Map();
async function loadGuides() {
  if (!guideData) {
    let r = null; try { r = await fetch("/api/guides"); } catch {}
    guideData = r && r.ok ? await r.json() : {groups: []};
  }
  return guideData;
}
const guideSlugs = () => guideData.groups.flatMap(g => g.guides).filter(g => g.available);
function renderGuideList() {
  const list = $("#list");
  list.replaceChildren(el("div", {class:"count helphead", text:"Guides"}));
  for (const g of guideData.groups) {
    const items = g.guides.filter(it => it.available);
    if (!items.length) continue;
    list.append(el("div", {class:"fhead"}, el("span", {text: g.heading})));
    for (const it of items)
      list.append(el("div", {class: "prof" + (it.slug === guideSel ? " sel" : ""), onclick: () => openGuide(it.slug)},
        el("div", {text: it.title}), el("div", {class:"pv", text: it.summary})));
  }
}
/* A guide link: web pages open in a new tab, links to another guide (or a section of one) stay on the Help
   page, and links to files not on the Help page are shown as plain text. */
function guideLinker(path) {
  const bySlug = new Map(guideSlugs().map(g => [g.path, g.slug]));
  const dir = path.split("/").slice(0, -1);
  return (text, href) => {
    if (/^https?:\/\//i.test(href)) return `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${text}</a>`;
    const [file, anchor] = href.split("#");
    let slug = guideSel;
    if (file) {
      const parts = [...dir];
      for (const seg of file.split("/")) { if (seg === "..") parts.pop(); else if (seg && seg !== ".") parts.push(seg); }
      slug = bySlug.get(parts.join("/"));
    }
    if (!slug) return text;
    const target = anchor ? `${slug}/${encodeURIComponent(anchor)}` : slug;
    return '<a href="#help/' + target + '">' + text + "</a>";
  };
}
async function openGuide(slug, anchor) {
  const known = guideSlugs();
  if (!known.some(g => g.slug === slug)) slug = known.length ? known[0].slug : null;
  if (!slug) { $("#detail").replaceChildren(el("div", {class:"empty", text:"No guides are included in this install."})); return; }
  if (!guideText.has(slug)) {
    let r = null; try { r = await fetch("/api/guides/" + slug); } catch {}
    if (!r || !r.ok) { $("#detail").replaceChildren(el("div", {class:"empty", text:"This guide could not be loaded."})); return; }
    guideText.set(slug, await r.json());
  }
  if (view !== "help") return;
  const g = guideText.get(slug), changed = slug !== guideSel;
  guideSel = slug;
  history.replaceState(null, "", "#help/" + slug + (anchor ? "/" + encodeURIComponent(anchor) : ""));
  if (changed || !$("#detail .guide")) {
    renderGuideList();
    $("#detail").replaceChildren(Object.assign(el("article", {class:"guide md"}), {innerHTML: markdown(g.text, guideLinker(g.path))}));
  }
  const target = anchor && document.getElementById("g-" + anchor);
  if (target) target.scrollIntoView(); else if (changed) $("#detail").scrollTop = 0;
}

/* ---- views ---- */
async function showView(v, sub) {
  view = v;
  for (const b of document.querySelectorAll(".navb")) b.classList.toggle("on", b.dataset.view === v);
  $("#jobsbar").hidden = v !== "jobs";
  if (v === "connect") {
    await loadSettings();
    history.replaceState(null, "", "#connect");
    await connStart();
    return;
  }
  if (v === "setup") {
    await loadSettings();
    history.replaceState(null, "", "#setup");
    wizStart();
    return;
  }
  if (v === "help") {
    await loadGuides();
    const [slug, anchor] = (sub || "").split("/");
    guideSel = null;
    await openGuide(slug, anchor && decodeURIComponent(anchor));
    return;
  }
  if (v === "health") {
    await loadSettings();
    const names = Object.keys(settingsData.profiles).sort();
    checkHealth(sub === ENV_KEY || names.includes(sub) ? sub : (names[0] ?? ENV_KEY));
    return;
  }
  if (v === "settings") {
    await loadSettings();
    editProfile(sub && settingsData.profiles[sub] ? sub : (Object.keys(settingsData.profiles).sort()[0] ?? null));
    return;
  }
  $("#detail").replaceChildren(el("div", {class:"empty", text:"Select a thread on the left."}));
  await loadList();
  const pick = sub || (listData.threads[0] && listData.threads[0].thread_id);
  if (pick) select(pick); else history.replaceState(null, "", "#jobs");
}

/* ---- wiring ---- */
let timer; $("#q").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(loadList, 250); });
$("#refresh").addEventListener("click", () => { loadList(); loadThread(false); });
document.addEventListener("keydown", e => { if (e.key === "/" && view === "jobs" && document.activeElement !== $("#q")) { e.preventDefault(); $("#q").focus(); } });
setInterval(() => {
  if (view !== "jobs" || !$("#auto").checked || document.hidden) return;
  loadList();
  if (thread && thread.turns.some(t => ["running","queued","waiting_for_files"].includes(t.summary.status))) loadThread(false);
}, 4000);
const hashId = () => { const h = location.hash.slice(1); return /^[0-9a-f]{32}$/.test(h) ? h : null; };
window.addEventListener("hashchange", () => {
  const up = location.hash.match(/^#upload\/([0-9a-f]{32})$/);
  if (CONTROL && up) { pendingUpload = up[1]; loadWaiting(); return; }
  if (CONTROL && location.hash.startsWith("#connect")) { if (view !== "connect") showView("connect"); return; }
  if (CONTROL && location.hash.startsWith("#setup")) { if (view !== "setup") showView("setup"); return; }
  if (CONTROL && location.hash.startsWith("#settings")) { if (view !== "settings") showView("settings", location.hash.split("/")[1]); return; }
  const help = location.hash.match(/^#help(?:\/([^/]*)(?:\/(.*))?)?$/);
  if (CONTROL && help) {
    if (view !== "help") showView("help", location.hash.slice(6));
    else openGuide(help[1], help[2] && decodeURIComponent(help[2]));
    return;
  }
  if (CONTROL && location.hash.startsWith("#health")) { if (view !== "health") showView("health", decodeURIComponent(location.hash.split("/")[1] || "")); return; }
  const h = hashId();
  if (h && (view !== "jobs" || h !== selected)) { if (view !== "jobs") showView("jobs", h); else select(h); }
});
async function checkForUpdate() {
  // At most one check a day, done by the control center (TASKWEAVE_UPDATE_CHECK=false turns it off).
  let data = null;
  try { const r = await fetch("/api/update", {headers: {"X-TaskWeave-Token": BOOT.token || ""}}); if (r.ok) data = await r.json(); } catch {}
  if (!data || !data.newer) return;
  const note = el("div", {class: "banner ok", id: "update-note"});
  note.append(el("span", {text: "TaskWeave " + data.latest + " is available (this is " + data.current + "). Run "}),
    el("code", {text: "taskweave update"}), el("span", {text: " in a terminal, or download it from the "}),
    el("a", {href: data.download_page, target: "_blank", rel: "noopener", text: "releases page"}), el("span", {text: "."}));
  document.querySelector("header").after(note);
}

if (CONTROL) {
  $("#title").textContent = "TaskWeave";
  loadWaiting();
  setInterval(loadWaiting, 3000);
  checkForUpdate();
  document.title = "TaskWeave Control Center";
  $("#nav").hidden = false;
  for (const b of document.querySelectorAll(".navb")) b.addEventListener("click", () => showView(b.dataset.view));
  $("#folder").addEventListener("change", e => { jobsProfile = e.target.value; selected = null; thread = null; showView("jobs"); });
  const start = location.hash.match(/^#(settings|health|setup|connect|help)(?:\/(.*))?$/);
  // With no profile yet, the first thing to show is the setup wizard.
  loadSettings().then(() => start ? showView(start[1], start[2] && decodeURIComponent(start[2]))
    : (!Object.keys(settingsData.profiles).length && !settingsData.error && !hashId()) ? showView("setup") : showView("jobs", hashId()));
} else {
  loadList().then(() => { const h = hashId(); if (h) select(h); else if (listData.threads.length) select(listData.threads[0].thread_id); });
}
