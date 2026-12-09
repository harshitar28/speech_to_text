// ---------- helpers ----------
const $ = (id) => document.getElementById(id);
const api = async (path, opts = {}) => {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  return res.status === 204 ? null : res.json();
};
const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const wordCount = (s) => (s.trim().match(/\S+/g) || []).length;
const fmtDur = (sec) => (sec ? `${Math.floor(sec / 60)}:${String(Math.round(sec % 60)).padStart(2, "0")}` : "—");
const msg = (text, err = false) => { $("msg").textContent = text; $("msg").className = "msg" + (err ? " err" : ""); };

// ---------- state ----------
let finalText = "", interimText = "", recording = false, startedAt = 0, timerId = null;
let ws = null, audioCtx = null, stream = null, worklet = null, recognizer = null;
let page = 0; const PAGE = 10;

function render() {
  $("finalText").textContent = finalText;
  $("interimText").textContent = interimText ? (finalText ? " " : "") + interimText : "";
  $("placeholder").style.display = finalText || interimText ? "none" : "";
  $("saveBtn").disabled = recording || !finalText.trim();
}
const appendFinal = (t) => { t = t.trim(); if (t) finalText = finalText ? finalText + " " + t : t; };

// ---------- health ----------
api("/api/health").then((h) => {
  const s = $("status");
  if (h.gemini_configured) { s.textContent = "Gemini Live ready · " + h.model; s.className = "pill ok"; }
  else { s.textContent = "No Gemini key — using browser engine"; s.className = "pill warn"; $("engine").value = "browser"; }
}).catch(() => { $("status").textContent = "server offline"; });

// ---------- recording ----------
$("recBtn").onclick = () => (recording ? stop() : start());

async function start() {
  msg("");
  interimText = "";
  try {
    if ($("engine").value === "gemini") await startGemini();
    else startBrowser();
  } catch (e) { msg(e.message, true); await cleanup(); return; }
  recording = true; startedAt = Date.now();
  $("recBtn").textContent = "■ Stop"; $("recBtn").classList.add("on");
  timerId = setInterval(() => {
    const s = Math.floor((Date.now() - startedAt) / 1000);
    $("timer").textContent = `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  }, 250);
  render();
}

async function stop() {
  recording = false;
  clearInterval(timerId);
  $("recBtn").textContent = "● Start"; $("recBtn").classList.remove("on");
  if (ws && ws.readyState === WebSocket.OPEN) ws.send("stop"); // server flushes final text then closes
  if (recognizer) recognizer.stop();
  await cleanup(false);
  render();
}

async function cleanup(closeWs = true) {
  if (worklet) { worklet.disconnect(); worklet = null; }
  if (stream) { stream.getTracks().forEach((t) => t.stop()); stream = null; }
  if (audioCtx) { await audioCtx.close().catch(() => {}); audioCtx = null; }
  if (closeWs && ws) { ws.close(); ws = null; }
  $("level").style.width = "0";
}

// Engine 1: stream PCM to our server, which relays to Gemini Live
async function startGemini() {
  stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  audioCtx = new AudioContext();
  await audioCtx.audioWorklet.addModule("/static/pcm-worklet.js");
  const src = audioCtx.createMediaStreamSource(stream);
  worklet = new AudioWorkletNode(audioCtx, "pcm-downsampler");
  src.connect(worklet);

  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/transcribe?lang=${encodeURIComponent($("lang").value)}`);
  ws.binaryType = "arraybuffer";
  let ready = false;
  worklet.port.onmessage = (e) => {
    if (e.data.level !== undefined) { $("level").style.width = Math.min(100, e.data.level * 400) + "%"; return; }
    if (ready && ws.readyState === WebSocket.OPEN) ws.send(e.data);
  };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "ready") { ready = true; msg("Listening… (" + m.model + ")"); }
    else if (m.type === "interim") { interimText = m.text; render(); }
    else if (m.type === "final") { appendFinal(m.text); interimText = ""; render(); }
    else if (m.type === "error") { msg(m.message, true); if (recording) stop(); }
    else if (m.type === "closed") { if (interimText) { appendFinal(interimText); interimText = ""; } render(); msg(finalText ? "Done — review and Save." : ""); }
  };
  ws.onclose = () => { if (recording) { msg("Connection closed", true); stop(); } };
}

// Engine 2: browser's built-in Web Speech API (Chrome/Edge) — no server key needed
function startBrowser() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) throw new Error("This browser has no Web Speech API. Use Chrome/Edge or the Gemini engine.");
  recognizer = new SR();
  const l = $("lang").value;
  recognizer.lang = l === "en-IN" ? "en-IN" : "hi-IN"; // hi-IN handles Hinglish code-switching best
  recognizer.continuous = true;
  recognizer.interimResults = true;
  recognizer.onresult = (e) => {
    let interim = "";
    for (let i = e.resultIndex; i < e.results.length; i++) {
      const r = e.results[i];
      if (r.isFinal) appendFinal(r[0].transcript); else interim += r[0].transcript;
    }
    interimText = interim; render();
  };
  recognizer.onerror = (e) => msg("Speech error: " + e.error, true);
  recognizer.onend = () => { if (recording) recognizer.start(); else recognizer = null; }; // keep alive across pauses
  recognizer.start();
  msg("Listening… (browser engine)");
}

// ---------- save / clear / speak ----------
$("saveBtn").onclick = async () => {
  try {
    const dur = startedAt ? Math.round((Date.now() - startedAt) / 100) / 10 : 0;
    await api("/api/transcriptions", { method: "POST", body: JSON.stringify({
      text: finalText.trim(),
      title: $("title").value.trim() || finalText.trim().slice(0, 40),
      language: $("lang").value,
      engine: $("engine").value === "gemini" ? "gemini-live" : "web-speech",
      duration_seconds: dur,
    }) });
    finalText = ""; interimText = ""; $("title").value = ""; startedAt = 0; $("timer").textContent = "00:00";
    render(); msg("Saved ✓"); page = 0; loadHistory();
  } catch (e) { msg(e.message, true); }
};
$("clearBtn").onclick = () => { finalText = ""; interimText = ""; render(); msg(""); };

function speak(text) {
  if (!("speechSynthesis" in window)) return msg("Text-to-speech not supported in this browser", true);
  speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.lang = /[ऀ-ॿ]/.test(text) ? "hi-IN" : "en-IN";
  speechSynthesis.speak(u);
}
$("speakBtn").onclick = () => finalText && speak(finalText);

// ---------- history (CRUD) ----------
let searchTimer;
$("search").oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { page = 0; loadHistory(); }, 300); };
$("exportBtn").onclick = () => {
  const q = $("search").value.trim();
  location.href = "/api/transcriptions/export.csv" + (q ? "?q=" + encodeURIComponent(q) : "");
};
$("prev").onclick = () => { if (page > 0) { page--; loadHistory(); } };
$("next").onclick = () => { page++; loadHistory(); };

async function loadHistory() {
  const q = $("search").value.trim();
  const data = await api(`/api/transcriptions?limit=${PAGE}&offset=${page * PAGE}${q ? "&q=" + encodeURIComponent(q) : ""}`);
  if (!data.items.length && page > 0) { page--; return loadHistory(); }
  $("rows").innerHTML = data.items.map((t) => `
    <tr data-id="${t.id}">
      <td>${esc(t.title)}</td>
      <td class="text">${esc(t.text)}</td>
      <td>${wordCount(t.text)}</td>
      <td>${fmtDur(t.duration_seconds)}</td>
      <td>${esc(t.language)}</td>
      <td>${esc(t.engine)}</td>
      <td>${new Date(t.created_at).toLocaleString()}</td>
      <td class="actions">
        <button class="ghost" data-act="speak">🔊</button>
        <button class="ghost" data-act="edit">Edit</button>
        <button class="ghost" data-act="del">Delete</button>
      </td>
    </tr>`).join("") || `<tr><td colspan="8" class="muted">No transcriptions yet.</td></tr>`;
  const words = data.items.reduce((n, t) => n + wordCount(t.text), 0);
  $("count").textContent = `${data.total} total · ${words} words on this page · page ${page + 1} of ${Math.max(1, Math.ceil(data.total / PAGE))}`;
  $("prev").disabled = page === 0;
  $("next").disabled = (page + 1) * PAGE >= data.total;
}

$("rows").onclick = async (e) => {
  const btn = e.target.closest("button"); if (!btn) return;
  const id = btn.closest("tr").dataset.id;
  const t = await api(`/api/transcriptions/${id}`);
  if (btn.dataset.act === "speak") speak(t.text);
  if (btn.dataset.act === "del" && confirm("Delete this transcription?")) {
    await api(`/api/transcriptions/${id}`, { method: "DELETE" }); loadHistory();
  }
  if (btn.dataset.act === "edit") {
    $("editTitle").value = t.title; $("editText").value = t.text; $("editDlg").dataset.id = id;
    $("editDlg").showModal();
  }
};
$("editDlg").onclose = async () => {
  if ($("editDlg").returnValue !== "save") return;
  try {
    await api(`/api/transcriptions/${$("editDlg").dataset.id}`, { method: "PUT",
      body: JSON.stringify({ title: $("editTitle").value.trim() || "Untitled", text: $("editText").value.trim() }) });
    loadHistory(); msg("Updated ✓");
  } catch (err) { msg(err.message, true); }
};

render();
loadHistory();
