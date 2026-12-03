/* Áudio para texto — formulário, envio e resultado. Usa os utilitários de app.js. */
"use strict";

const MODE_KEY = "tta:mode:v1";
const STT_KEY = "tta:stt:v1";
const PARAGRAPH_GAP = 2;

const stt = { caps: null, file: null, upload: null, segments: [], current: -1 };

/* ------------------------------------------------------------------ mode */

function setMode(mode) {
  state.mode = mode === "stt" ? "stt" : "tts";
  for (const btn of $$(".mode-switch button")) btn.setAttribute("aria-pressed", String(btn.dataset.mode === state.mode));
  // Both forms stay in the page, so the synthesis draft and preset are kept.
  $("#job-form").hidden = state.mode !== "tts";
  $("#stt-form").hidden = state.mode !== "stt";
  safeStorage(() => localStorage.setItem(MODE_KEY, state.mode));
}

/* ------------------------------------------------------------------ form */

function setSttFile(file) {
  stt.file = file || null;
  $("#stt-file-name").textContent = file ? `${file.name} · ${fmtBytes(file.size)}` : "";
}

function saveSttForm() {
  const data = { language: $("#stt-lang").value, formats: $$("#stt-formats input:checked").map((i) => i.value) };
  safeStorage(() => localStorage.setItem(STT_KEY, JSON.stringify(data)));
}

function updateSttSubmit() {
  $("#stt-submit").disabled = !stt.caps?.available || Boolean(stt.upload);
}

function applyTranscriptionCaps(caps) {
  stt.caps = caps || { available: false, reason: "Este servidor não oferece transcrição. Atualize e reinicie o servidor." };
  const c = stt.caps;
  $("#stt-unavailable").hidden = c.available;
  $("#stt-reason").textContent = c.available ? "" : c.reason;
  $("#stt-hint").textContent = c.hint || "";
  updateSttSubmit();
  if (!c.extensions) return;
  $("#stt-file").accept = c.extensions.join(",");
  const names = c.extensions.map((e) => e.slice(1).toUpperCase()).join(", ");
  $("#stt-file-help").textContent = `${names} · até ${c.limits.max_upload_mb} MB e ${fmtDuration(c.limits.max_seconds)}`;
  const saved = safeStorage(() => JSON.parse(localStorage.getItem(STT_KEY) || "null")) || {};
  const select = $("#stt-lang");
  select.replaceChildren(...c.languages.map((l) => el("option", { value: l.code }, l.label)));
  const wanted = saved.language || c.default_language;
  if (![...select.options].some((o) => o.value === wanted)) select.append(el("option", { value: wanted }, wanted));
  select.value = wanted;
  const chosen = saved.formats?.length ? saved.formats : c.formats;
  $("#stt-formats").replaceChildren(...c.formats.map((f) => el("label", {},
    el("input", { type: "checkbox", value: f, checked: chosen.includes(f) }), f.toUpperCase())));
}

/* ------------------------------------------------------------------ upload */

function endUpload() {
  stt.upload = null;
  $("#upload").hidden = true;
  updateSttSubmit();
}

function submitTranscription() {
  const c = stt.caps;
  if (!c?.available) { toast(c?.reason || "Transcrição indisponível.", "error"); return; }
  if (stt.upload) return;
  const file = stt.file;
  if (!file) { toast("Escolha uma gravação para transcrever.", "error"); return; }
  const ext = `.${file.name.split(".").pop().toLowerCase()}`;
  if (!c.extensions.includes(ext)) { toast(`Formato não suportado: ${ext}`, "error"); return; }
  if (file.size > c.limits.max_upload_mb * 1024 * 1024) {
    toast(`O arquivo tem ${fmtBytes(file.size)}; o limite é ${c.limits.max_upload_mb} MB.`, "error");
    return;
  }
  const formats = $$("#stt-formats input:checked").map((i) => i.value);
  if (!formats.length) { toast("Escolha pelo menos um formato.", "error"); return; }

  const form = new FormData();
  form.append("options", JSON.stringify({ language: $("#stt-lang").value, formats }));
  form.append("file", file);

  // XMLHttpRequest, because fetch does not report upload progress.
  const xhr = new XMLHttpRequest();
  stt.upload = xhr;
  updateSttSubmit();
  const bar = $("#upload-bar");
  bar.value = 0;
  $("#upload").hidden = false;
  $("#upload-status").textContent = "Enviando…";
  xhr.upload.addEventListener("progress", (e) => {
    if (!e.lengthComputable) { bar.removeAttribute("value"); return; }
    bar.value = (e.loaded / e.total) * 100;
    $("#upload-status").textContent = `Enviando… ${fmtBytes(e.loaded)} de ${fmtBytes(e.total)}`;
  });
  xhr.addEventListener("load", () => {
    endUpload();
    let data = null;
    try { data = JSON.parse(xhr.responseText); } catch (_) { /* not json */ }
    if (xhr.status !== 202 || !data) {
      toast(typeof data?.detail === "string" ? data.detail : `Falha no envio (${xhr.status}).`, "error");
      return;
    }
    openJob(data.id, data);
    loadHistory();
    if (matchMedia("(max-width: 960px)").matches) $("#job-card").scrollIntoView({ behavior: "smooth" });
  });
  xhr.addEventListener("error", () => { endUpload(); toast("Falha no envio. Verifique o tamanho do arquivo e o servidor.", "error"); });
  xhr.addEventListener("abort", () => { endUpload(); toast("Envio cancelado."); });
  xhr.open("POST", "/api/transcriptions");
  xhr.send(form);
}

/* ------------------------------------------------------------------ result */

function resetTranscription() {
  const audio = $("#stt-audio");
  audio.pause();
  audio.removeAttribute("src");
  audio.load();
  $("#stt-result").hidden = true;
  $("#stt-text").replaceChildren();
  $("#stt-segments").replaceChildren();
  stt.segments = [];
  stt.current = -1;
}

function readingText(segments) {
  return segments.map((s, i) => (i ? (s.start - segments[i - 1].end >= PARAGRAPH_GAP ? "\n\n" : " ") : "") + s.text).join("");
}

async function showTranscription(job) {
  resetTranscription();
  $("#job-result").hidden = true;
  $("#stt-result").hidden = false;
  const report = job.report || {};
  $("#stt-nospeech").hidden = report.speech_detected !== false;
  $("#stt-content").hidden = report.speech_detected === false;
  $("#stt-copy").disabled = true;
  const language = report.language === "pt" ? "português" : report.language || "não identificado";
  const detected = report.language_requested === "auto" ? " (detectado)" : "";
  $("#stt-meta").textContent = `Idioma: ${language}${detected} · ${fmtDuration(report.duration)}`;
  $("#stt-warnings").textContent = (report.warnings || []).join(" ");
  $("#stt-downloads").replaceChildren(...Object.entries(job.files).map(([kind, name]) =>
    el("li", {}, el("a", { href: fileUrl(job, kind, true), download: name },
      el("span", { class: "kind" }, STT_FILE_LABELS[kind] || kind),
      el("span", { class: "size" }, fmtBytes(job.sizes?.[kind]))))));
  $("#stt-zip").href = `/api/jobs/${job.id}/zip`;
  $("#stt-audio-error").hidden = true;
  $("#stt-audio").hidden = false;
  $("#stt-audio").src = `/api/jobs/${job.id}/audio`;

  let data;
  try {
    data = await api(`/api/jobs/${job.id}/transcript`);
  } catch (err) {
    if (state.job?.id === job.id) toast(`Não foi possível ler a transcrição: ${err.message}`, "error");
    return;
  }
  if (state.job?.id !== job.id) return; // another result was opened meanwhile
  stt.segments = data.segments || [];
  // Recognized text is always inserted as text nodes, never as HTML.
  $("#stt-text").textContent = readingText(stt.segments);
  $("#stt-segments").replaceChildren(...stt.segments.map((s) =>
    el("li", {}, el("button", { type: "button", onclick: () => playFrom(s.start) },
      el("time", {}, fmtTime(s.start)), el("span", {}, s.text)))));
  $("#stt-copy").disabled = !stt.segments.length;
}

function playFrom(seconds) {
  const audio = $("#stt-audio");
  if (!audio.getAttribute("src")) return;
  audio.currentTime = seconds;
  audio.play().catch(() => { /* playback blocked or unsupported: the position is set */ });
}

function followSegment() {
  const t = $("#stt-audio").currentTime;
  let found = -1;
  for (let i = 0; i < stt.segments.length && stt.segments[i].start <= t + 0.01; i++) found = i;
  if (found === stt.current) return;
  const buttons = $$("#stt-segments button");
  buttons[stt.current]?.removeAttribute("aria-current");
  buttons[found]?.setAttribute("aria-current", "true");
  stt.current = found;
}

async function copyTranscription() {
  const text = readingText(stt.segments);
  try {
    await navigator.clipboard.writeText(text);
  } catch (_) {
    // The clipboard API needs HTTPS or localhost.
    const area = el("textarea", { class: "sr-only" });
    area.value = text;
    document.body.append(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    if (!ok) { toast("Não foi possível copiar. Selecione o texto manualmente.", "error"); return; }
  }
  toast("Texto copiado.");
}

/* ------------------------------------------------------------------ boot */

function initTranscription() {
  for (const btn of $$(".mode-switch button")) btn.addEventListener("click", () => setMode(btn.dataset.mode));
  setMode(safeStorage(() => localStorage.getItem(MODE_KEY)) || "tts");
  const zone = $("#stt-dropzone");
  const input = $("#stt-file");
  input.addEventListener("change", () => setSttFile(input.files[0]));
  for (const evt of ["dragenter", "dragover"]) zone.addEventListener(evt, (e) => { e.preventDefault(); zone.classList.add("drag"); });
  for (const evt of ["dragleave", "drop"]) zone.addEventListener(evt, (e) => { e.preventDefault(); zone.classList.remove("drag"); });
  // The drop itself is handled once, by the document listener in app.js.
  $("#stt-form").addEventListener("change", (e) => { if (e.target.id !== "stt-file") saveSttForm(); });
  $("#stt-form").addEventListener("submit", (e) => { e.preventDefault(); submitTranscription(); });
  $("#upload-cancel").addEventListener("click", () => stt.upload?.abort());
  $("#stt-copy").addEventListener("click", copyTranscription);
  $("#stt-audio").addEventListener("timeupdate", followSegment);
  $("#stt-audio").addEventListener("error", () => {
    if (!$("#stt-audio").getAttribute("src")) return;
    $("#stt-audio").hidden = true;
    $("#stt-audio-error").hidden = false;
  });
}
