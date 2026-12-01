"use strict";

const $ = id => document.getElementById(id);
const player = $("player");
const token = document.querySelector('meta[name="studio-token"]').content;
const MIN_CLIP = 0.08;
const MIN_CUE = 0.01;
const state = {
  ready: false,
  busy: false,
  nativePicker: false,
  nativePickerFailed: false,
  transcriptionAvailable: false,
  projects: [],
  project: null,
  media: null,
  clips: [],
  selectedId: null,
  dirty: false,
  proxy: null,
  preview: null,
  mode: "source",
  playing: false,
  playerReady: false,
  playbackError: false,
  pendingPlayer: null,
  playhead: 0,
  trim: null
};

const limit = (value, min, max) => Math.min(max, Math.max(min, value));
const roundTime = value => Math.round(value * 1000) / 1000;
const durationOf = clip => roundTime(clip.end - clip.start);
const selected = () => state.clips.find(clip => clip.id === state.selectedId);
const selectedPreview = () => state.preview?.clipId === state.selectedId ? state.preview : null;
const id = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");

function timeCode(seconds, precise = true) {
  const ms = Math.max(0, Math.round(seconds * 1000) || 0);
  const hours = Math.floor(ms / 3600000);
  const minutes = String(Math.floor(ms / 60000) % 60).padStart(2, "0");
  const whole = String(Math.floor(ms / 1000) % 60).padStart(2, "0");
  const remainder = String(ms % 1000).padStart(3, "0");
  return (hours ? String(hours).padStart(2, "0") + ":" : "") + minutes + ":" + whole + (precise ? "." + remainder : "");
}

function inputTime(input, value) {
  input.value = Number(value).toFixed(3);
}

function announce(message, error = false) {
  if ($("status").textContent !== message) $("status").textContent = message;
  $("status").classList.toggle("is-error", error);
}

function refreshProjectLabel() {
  let label = state.project?.name || "Projeto sem título";
  if (state.dirty) label += " · alterações pendentes";
  $("project-label").textContent = label;
}

function edited() {
  state.dirty = true;
  refreshProjectLabel();
}

function confirmReplacement() {
  return !state.dirty || window.confirm("Descartar as alterações pendentes deste projeto?");
}

async function readResponse(response) {
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new Error(data?.error || "Falha na comunicação com o estúdio (" + response.status + ").");
  }
  return data;
}

async function request(path, body) {
  const post = body !== undefined;
  return readResponse(await fetch(path, post ? {
    method: "POST",
    headers: {"Content-Type": "application/json", "X-Studio-Token": token},
    body: JSON.stringify(body)
  } : {cache: "no-store"}));
}

function setProgress(percent, message) {
  if (message) announce(message);
  const value = Number(percent);
  $("job-progress").hidden = false;
  if (percent === null || !Number.isFinite(value)) {
    $("progress-bar").removeAttribute("value");
    $("progress-value").textContent = "";
    return;
  }
  $("progress-bar").value = limit(value, 0, 100);
  $("progress-value").textContent = Math.round(value) + "%";
}

async function operation(message, task, showProgress = false) {
  if (state.busy) return;
  state.busy = true;
  updateControls();
  announce(message);
  if (showProgress) setProgress(null);
  try {
    return await task();
  } catch (error) {
    announce(error.message || "Não foi possível concluir a operação.", true);
  } finally {
    state.busy = false;
    $("job-progress").hidden = true;
    updateControls();
  }
}

async function runJob(kind, clip) {
  const {jobId} = await request("/api/jobs", {kind, mediaId: state.media.id, clip});
  for (;;) {
    const job = await request("/api/jobs/" + encodeURIComponent(jobId));
    if (job.status === "done") return job.result;
    if (job.status === "error") throw new Error(job.error || "O processamento falhou.");
    setProgress(job.progress, job.message);
    await new Promise(resolve => setTimeout(resolve, 650));
  }
}

function updateControls() {
  const clip = selected();
  const hasMedia = Boolean(state.media);
  const locked = state.busy || !state.ready;
  $("projects-button").disabled = locked;
  $("open-button").disabled = $("stage-open").disabled = locked;
  $("media-file").disabled = locked;
  $("save-button").disabled = locked || !hasMedia;
  $("analyse-button").disabled = locked || !hasMedia;
  $("new-clip").disabled = locked || !hasMedia || state.media.duration < MIN_CLIP;
  $("source-button").disabled = !hasMedia;
  $("preview-tab").disabled = !selectedPreview();
  $("play-button").disabled = $("back-button").disabled = $("forward-button").disabled = !state.playerReady;
  $("mute-button").disabled = !state.playerReady;
  $("proxy-button").disabled = locked || !hasMedia;
  $("scrubber").disabled = !hasMedia;
  for (const list of ["clip-list", "project-list"]) {
    for (const button of $(list).querySelectorAll("button")) button.disabled = locked;
  }
  for (const input of $("inspector").querySelectorAll("button, input, textarea")) {
    input.disabled = locked || !hasMedia;
  }
  $("handle-start").disabled = $("handle-end").disabled = locked || !clip || !hasMedia;
  $("transcribe-button").disabled = locked || !clip || !state.media?.has_audio || !state.transcriptionAvailable;
  $("caption-help").textContent = !state.media?.has_audio && hasMedia
    ? "A fonte não tem áudio. Adicione legendas manualmente ou importe um SRT."
    : state.transcriptionAvailable
      ? "Os tempos das legendas começam no início do corte."
      : "Os tempos começam no início do corte. A transcrição requer um modelo local do Whisper.";
}

function updateStage() {
  const sourceMissing = Boolean(state.project && !state.media);
  const useError = state.playbackError && state.mode === "source";
  $("source-button").setAttribute("aria-pressed", String(state.mode === "source"));
  $("preview-tab").setAttribute("aria-pressed", String(state.mode === "preview"));
  $("source-meta").textContent = state.media
    ? state.media.name + " · " + state.media.width + "×" + state.media.height
    : sourceMissing ? "Vídeo desconectado · " + state.project.sourceName : "Nenhum vídeo carregado";
  $("source-meta").title = $("source-meta").textContent;
  $("stage-empty").hidden = Boolean(state.media) && !state.playbackError;
  player.hidden = !$("stage-empty").hidden;
  $("stage-title").textContent = state.playbackError
    ? "Reprodução indisponível"
    : sourceMissing ? "Reconecte a gameplay" : "Abra uma gameplay";
  let description = sourceMissing ? "Selecione o vídeo original deste projeto." : "Selecione um vídeo ou solte o arquivo aqui.";
  if (state.playbackError) {
    if (!useError) description = "Volte ao vídeo original e tente gerar a prévia novamente.";
    else if (state.proxy) description = "Ajuste os tempos do corte na linha do tempo ou gere uma prévia.";
    else description = "Prepare uma versão compatível para editar a partir do monitor.";
  }
  $("stage-description").textContent = description;
  $("stage-open").textContent = sourceMissing ? "Reconectar vídeo" : "Abrir vídeo";
  $("open-button").textContent = $("stage-open").textContent;
  $("stage-open").hidden = Boolean(state.media);
  $("proxy-button").hidden = !useError || Boolean(state.proxy);
  drawFrame();
}

function drawFrame() {
  const frame = $("frame-overlay");
  const clip = selected();
  frame.hidden = !clip || !state.playerReady || state.mode !== "source" || state.playbackError;
  if (frame.hidden) return;
  const width = player.videoWidth;
  const height = player.videoHeight;
  const bounds = player.getBoundingClientRect();
  const scale = Math.min(bounds.width / width, bounds.height / height);
  const sourceWidth = width * scale;
  const sourceHeight = height * scale;
  const cropWidth = Math.min(sourceWidth, sourceHeight * 9 / 16);
  const cropHeight = Math.min(sourceHeight, sourceWidth * 16 / 9);
  if (!Number.isFinite(cropWidth) || !Number.isFinite(cropHeight)) return;
  frame.style.width = cropWidth + "px";
  frame.style.height = cropHeight + "px";
  frame.style.left = ((bounds.width - sourceWidth) / 2 + (sourceWidth - cropWidth) * clip.pan) + "px";
  frame.style.top = ((bounds.height - sourceHeight) / 2 + (sourceHeight - cropHeight) / 2) + "px";
}

function loadPlayer(mode, position = 0) {
  state.mode = mode;
  state.playhead = position;
  state.playerReady = false;
  state.playbackError = false;
  state.pendingPlayer = null;
  player.pause();
  const url = mode === "preview" ? state.preview?.url : state.proxy || state.media?.url;
  if (url) {
    state.pendingPlayer = {position};
    player.src = url;
  } else {
    player.removeAttribute("src");
  }
  player.load();
  updateStage();
  updateTransport();
  updateControls();
}

function updateTransport() {
  const onPreview = state.mode === "preview" && state.preview;
  const current = onPreview ? state.playhead - state.preview.start : state.playhead;
  const total = onPreview ? state.preview.end - state.preview.start : state.media?.duration || 0;
  $("player-time").textContent = timeCode(current);
  $("player-total").textContent = timeCode(total);
  $("play-button").setAttribute("aria-label", state.playing ? "Pausar" : "Reproduzir");
  $("play-button").dataset.playing = state.playing;
  $("mute-button").setAttribute("aria-pressed", String(player.muted));
  $("mute-button").textContent = player.muted ? "Ativar som" : "Silenciar";
  $("scrubber").value = state.playhead;
  const playhead = $("playhead");
  playhead.hidden = !state.media;
  if (!playhead.hidden) playhead.style.left = (state.playhead / state.media.duration * 100) + "%";
}

function seekAbsolute(position) {
  if (!state.media) return;
  state.playhead = limit(position, 0, state.media.duration);
  if (state.mode === "preview") {
    if (state.playhead < state.preview.start || state.playhead > state.preview.end) {
      loadPlayer("source", state.playhead);
      return;
    }
  }
  if (state.playerReady) {
    const offset = state.mode === "preview" ? state.preview.start : 0;
    player.currentTime = limit(state.playhead - offset, 0, player.duration);
  } else if (state.pendingPlayer) {
    state.pendingPlayer.position = state.playhead;
  }
  updateTransport();
}

function invalidatePreview(clip) {
  if (state.preview?.clipId !== clip.id) return;
  state.preview = null;
  if (state.mode === "preview") loadPlayer("source", state.playhead);
  updateControls();
}

function updateRuler() {
  const ruler = $("ruler");
  ruler.replaceChildren();
  if (!state.media) return;
  const marks = ruler.clientWidth > 540 ? 8 : 4;
  for (let index = 0; index <= marks; index++) {
    const mark = document.createElement("span");
    const fraction = index / marks;
    mark.style.left = (fraction * 100) + "%";
    mark.textContent = timeCode(state.media.duration * fraction, state.media.duration < marks);
    ruler.append(mark);
  }
}

function renderTimeline(bounds = selected()) {
  const clip = selected();
  const show = Boolean(bounds && clip && state.media);
  $("track-selection").hidden = $("handle-start").hidden = $("handle-end").hidden = !show;
  const hasPeak = show && Number.isFinite(clip.peak) && clip.peak >= bounds.start && clip.peak <= bounds.end;
  $("track-peak").hidden = !hasPeak;
  $("selection-duration").textContent = show ? timeCode(bounds.end - bounds.start) + " selecionados" : "Nenhum corte em edição";
  if (!show) return;
  const scale = 100 / state.media.duration;
  $("track-title").textContent = clip.title;
  $("track-selection").style.left = (bounds.start * scale) + "%";
  $("track-selection").style.width = ((bounds.end - bounds.start) * scale) + "%";
  $("handle-start").style.left = (bounds.start * scale) + "%";
  $("handle-end").style.left = (bounds.end * scale) + "%";
  $("handle-start").setAttribute("aria-label", "Ajustar início do corte em " + timeCode(bounds.start));
  $("handle-end").setAttribute("aria-label", "Ajustar fim do corte em " + timeCode(bounds.end));
  if (hasPeak) $("track-peak").style.left = (clip.peak * scale) + "%";
}

function renderClipList() {
  const list = $("clip-list");
  list.replaceChildren();
  $("clip-count").textContent = state.clips.length;
  $("clip-empty").hidden = state.clips.length > 0;
  $("clip-empty").textContent = state.media
    ? "Identifique os destaques ou crie um corte manual."
    : "Importe um vídeo para identificar os destaques ou marcar um corte manual.";
  for (const clip of state.clips) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "clip-item";
    button.setAttribute("aria-current", String(clip.id === state.selectedId));
    const heading = document.createElement("span");
    heading.className = "clip-heading";
    const title = document.createElement("strong");
    title.textContent = clip.title;
    heading.append(title);
    if (Number.isFinite(clip.score)) {
      const score = document.createElement("span");
      score.className = "clip-score";
      score.textContent = Math.round(clip.score) + "/100";
      score.title = "Pontuação de atividade";
      heading.append(score);
    }
    const timing = document.createElement("small");
    timing.textContent = timeCode(clip.start, false) + " → " + timeCode(clip.end, false);
    button.append(heading, timing);
    button.addEventListener("click", () => selectClip(clip.id, true));
    list.append(button);
  }
}

function renderInspector() {
  const clip = selected();
  $("inspector-empty").hidden = Boolean(clip);
  $("inspector").hidden = !clip;
  if (!clip) return;
  $("clip-title").value = clip.title;
  inputTime($("start"), clip.start);
  inputTime($("end"), clip.end);
  $("start").max = $("end").max = state.media?.duration || Math.max(clip.end, 0);
  $("pan").value = clip.pan * 100;
  $("clip-reason").textContent = clip.reason || "";
  $("clip-beats").replaceChildren();
  const beats = [["setup", "Início"], ["climax", "Pico"], ["resolution", "Desfecho"]];
  for (const [key, label] of beats) {
    const marker = clip.beats?.[key];
    if (!Number.isFinite(marker) || (key === "climax" && (marker < clip.start || marker > clip.end))) continue;
    const item = document.createElement("div");
    const term = document.createElement("dt");
    const value = document.createElement("dd");
    term.textContent = label;
    value.textContent = timeCode(limit(marker, clip.start, clip.end), false);
    item.append(term, value);
    $("clip-beats").append(item);
  }
  $("clip-context").hidden = !clip.reason && !$("clip-beats").childElementCount;
  renderCaptions();
}

function refreshEditor() {
  renderClipList();
  renderInspector();
  renderTimeline();
  drawFrame();
  updateControls();
}

function selectClip(clipId, movePlayhead) {
  state.selectedId = clipId;
  const clip = selected();
  if (state.mode === "preview" && state.preview.clipId !== clip?.id) {
    loadPlayer("source", clip?.start ?? state.playhead);
  }
  if (clip && movePlayhead) seekAbsolute(clip.start);
  refreshEditor();
  if (movePlayhead) {
    const active = Array.from($("clip-list").children).find(button => button.getAttribute("aria-current") === "true");
    active?.focus({preventScroll: true});
  }
}

function replaceMedia(media) {
  state.media = media;
  state.proxy = null;
  state.preview = null;
  $("scrubber").max = media?.duration || 0;
  loadPlayer("source", selected()?.start || 0);
  updateRuler();
}

function loadProject(project) {
  state.project = project;
  state.clips = project.clips || [];
  state.selectedId = state.clips.some(clip => clip.id === project.selectedId)
    ? project.selectedId : state.clips[0]?.id || null;
  state.dirty = false;
  replaceMedia(project.media);
  refreshProjectLabel();
  refreshEditor();
  announce(project.media ? "Projeto aberto." : "Selecione o vídeo original para continuar a edição.");
}

async function useMedia(media) {
  if (!media) {
    announce("Seleção de vídeo cancelada.");
    return;
  }
  if (state.project && !state.media) {
    const result = await request("/api/projects/" + encodeURIComponent(state.project.id) + "/relink", {mediaId: media.id});
    loadProject(result.project);
    announce("Vídeo reconectado.");
    return;
  }
  state.project = null;
  state.clips = [];
  state.selectedId = null;
  state.dirty = false;
  replaceMedia(media);
  refreshProjectLabel();
  refreshEditor();
  announce("Vídeo carregado. Identifique os destaques ou crie um corte manual.");
}

function uploadMedia(file) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/upload");
    xhr.responseType = "json";
    xhr.setRequestHeader("X-Studio-Token", token);
    xhr.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
    xhr.upload.onprogress = event => {
      if (event.lengthComputable) setProgress(100 * event.loaded / event.total, "Copiando vídeo para armazenamento local…");
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300 && xhr.response?.media) resolve(xhr.response.media);
      else reject(new Error(xhr.response?.error || "Não foi possível importar o vídeo (" + xhr.status + ")."));
    };
    xhr.onerror = () => reject(new Error("A transferência local do vídeo foi interrompida."));
    xhr.send(file);
  });
}

function openMedia() {
  if (state.busy || !state.ready) return;
  if (!state.nativePicker || state.nativePickerFailed) {
    $("media-file").click();
    return;
  }
  if (!confirmReplacement()) return;
  void operation("Selecione um vídeo no explorador de arquivos…", async () => {
    let result;
    try {
      result = await request("/api/pick", {});
    } catch (error) {
      if (!error.message.includes("O seletor não abriu")) throw error;
      state.nativePickerFailed = true;
      announce("O seletor nativo está indisponível. Use o botão de vídeo para escolher um arquivo pelo navegador.", true);
      return;
    }
    await useMedia(result.media);
  });
}

function useFile(file) {
  if (!file || state.busy || !state.ready || !confirmReplacement()) return;
  void operation("Importando vídeo para armazenamento local…", async () => {
    await useMedia(await uploadMedia(file));
  }, true);
}

function setPane(pane) {
  for (const name of ["bounds", "captions"]) {
    const active = pane === name;
    $(name + "-tab").setAttribute("aria-pressed", String(active));
    $(name + "-pane").hidden = !active;
  }
}

function applyBounds(clip, start, end) {
  const max = state.media.duration;
  const nextStart = limit(roundTime(start), 0, max);
  const nextEnd = limit(roundTime(end), 0, max);
  if (!Number.isFinite(nextStart) || !Number.isFinite(nextEnd) || roundTime(nextEnd - nextStart) < MIN_CLIP) {
    inputTime($("start"), clip.start);
    inputTime($("end"), clip.end);
    announce("O fim deve ficar pelo menos 0,08 s depois do início.", true);
    return;
  }
  if (clip.start === nextStart && clip.end === nextEnd) return;
  const shift = clip.start - nextStart;
  const duration = roundTime(nextEnd - nextStart);
  clip.captions = clip.captions.flatMap(cue => {
    const start = limit(roundTime(cue.start + shift), 0, duration);
    const end = limit(roundTime(cue.end + shift), 0, duration);
    if (roundTime(end - start) < MIN_CUE) return [];
    const words = (cue.words || []).flatMap(word => {
      const a = limit(roundTime(word.start + shift), start, end);
      const b = limit(roundTime(word.end + shift), start, end);
      return b > a ? [{...word, start: a, end: b}] : [];
    });
    const text = words.length && words.length < (cue.words || []).length
      ? words.map(word => word.text.trim()).join(" ")
      : cue.text;
    return [{...cue, start, end, words, text}];
  });
  clip.start = nextStart;
  clip.end = nextEnd;
  invalidatePreview(clip);
  edited();
  refreshEditor();
}

function markBound(edge, value = state.playhead) {
  const clip = selected();
  if (!clip || !state.media || state.busy) return;
  applyBounds(clip, edge === "start" ? value : clip.start, edge === "end" ? value : clip.end);
}

function bindTrim(edge) {
  const handle = $("handle-" + edge);
  handle.addEventListener("pointerdown", event => {
    const clip = selected();
    if (!clip || !state.media || state.busy || event.button !== 0) return;
    player.pause();
    state.trim = {pointer: event.pointerId, clip, changed: false, start: clip.start, end: clip.end};
    handle.setPointerCapture(event.pointerId);
  });
  handle.addEventListener("pointermove", event => {
    const trim = state.trim;
    if (!trim || trim.pointer !== event.pointerId) return;
    const rect = $("track").getBoundingClientRect();
    const time = (event.clientX - rect.left) / rect.width * state.media.duration;
    const min = edge === "start" ? 0 : trim.start + MIN_CLIP;
    const max = edge === "start" ? trim.end - MIN_CLIP : state.media.duration;
    trim[edge] = roundTime(limit(time, min, max));
    trim.changed = true;
    inputTime($(edge), trim[edge]);
    renderTimeline(trim);
    seekAbsolute(trim[edge]);
  });
  function finish(event, commit) {
    const trim = state.trim;
    if (!trim || trim.pointer !== event.pointerId) return;
    state.trim = null;
    if (commit && trim.changed) applyBounds(trim.clip, trim.start, trim.end);
    else {
      inputTime($(edge), trim.clip[edge]);
      renderTimeline();
    }
  }
  handle.addEventListener("pointerup", event => finish(event, true));
  handle.addEventListener("pointercancel", event => finish(event, false));
  handle.addEventListener("lostpointercapture", event => finish(event, false));
  handle.addEventListener("keydown", event => {
    const direction = {ArrowLeft: -1, ArrowRight: 1, ArrowDown: -1, ArrowUp: 1}[event.key];
    if (!direction) return;
    const clip = selected();
    if (!clip || !state.media) return;
    event.preventDefault();
    const min = edge === "start" ? 0 : clip.start + MIN_CLIP;
    const max = edge === "start" ? clip.end - MIN_CLIP : state.media.duration;
    const target = limit(clip[edge] + direction * (event.shiftKey ? 1 : .1), min, max);
    markBound(edge, target);
    seekAbsolute(target);
  });
}

function createClip() {
  const total = state.media.duration;
  const span = Math.min(15, total);
  let start = limit(roundTime(state.playhead), 0, total - MIN_CLIP);
  if (total - start < Math.min(2, span)) start = roundTime(total - span);
  const clip = {
    id: id(), title: "Corte manual " + (state.clips.length + 1),
    start, end: limit(roundTime(start + span), MIN_CLIP, total),
    peak: null, score: null, reason: "", pan: .5, captions: []
  };
  state.clips.push(clip);
  edited();
  setPane("bounds");
  selectClip(clip.id, true);
  announce("Corte manual adicionado.");
}

function isRepeat(candidate) {
  return state.clips.some(clip => {
    const shared = Math.min(clip.end, candidate.end) - Math.max(clip.start, candidate.start);
    return shared > .55 * Math.max(durationOf(clip), durationOf(candidate));
  });
}

function analyse() {
  void operation("Identificando destaques na gameplay…", async () => {
    const result = await runJob("analysis");
    let first = null;
    let added = 0;
    for (const clip of result.clips) {
      if (!isRepeat(clip)) {
        state.clips.push(clip);
        first ||= clip;
        added += 1;
      }
    }
    if (!added) {
      announce(result.clips.length ? "As sugestões já estão representadas nos cortes atuais." : "Nenhum destaque passou pelo critério de seleção. Você pode marcar um corte manual.");
      return;
    }
    edited();
    if (!selected()) selectClip(first.id, true);
    else refreshEditor();
    announce(added === 1 ? "1 destaque adicionado para revisão." : added + " destaques adicionados para revisão.");
  }, true);
}

function captionChanged(clip, refresh = false) {
  invalidatePreview(clip);
  edited();
  if (refresh) {
    renderCaptions();
    updateControls();
  }
}

function renderCaptions() {
  const list = $("caption-list");
  list.replaceChildren();
  const clip = selected();
  if (!clip) return;
  for (const [index, cue] of clip.captions.entries()) {
    const row = document.createElement("div");
    row.className = "caption-row";
    row.innerHTML = '<div class="field-grid"><label class="field">De (s)<input type="number" step="0.001" min="0"></label><label class="field">Até (s)<input type="number" step="0.001" min="0"></label></div><label class="field">Texto<textarea rows="2" maxlength="500" placeholder="Digite a legenda"></textarea></label><button class="text-button delete-button" type="button">Remover legenda</button>';
    const inputs = row.querySelectorAll("input");
    const text = row.querySelector("textarea");
    const remove = row.querySelector("button");
    text.value = cue.text;
    text.setAttribute("aria-label", "Texto da legenda " + (index + 1));
    for (const [field, edge] of [[inputs[0], "start"], [inputs[1], "end"]]) {
      inputTime(field, cue[edge]);
      field.max = durationOf(clip);
      field.addEventListener("change", () => {
        const next = roundTime(field.valueAsNumber);
        const start = edge === "start" ? next : cue.start;
        const end = edge === "end" ? next : cue.end;
        if (!Number.isFinite(next) || start < 0 || end > durationOf(clip) || roundTime(end - start) < MIN_CUE) {
          inputTime(field, cue[edge]);
          announce("A legenda deve ficar dentro do corte e durar pelo menos 0,01 s.", true);
          return;
        }
        const scale = (end - start) / (cue.end - cue.start);
        cue.words = (cue.words || []).flatMap(word => {
          const a = limit(roundTime(start + (word.start - cue.start) * scale), start, end);
          const b = limit(roundTime(start + (word.end - cue.start) * scale), start, end);
          return b > a ? [{...word, start: a, end: b}] : [];
        });
        cue.start = start;
        cue.end = end;
        captionChanged(clip);
      });
    }
    let timedWords = cue.words || [];
    text.addEventListener("focus", () => { timedWords = cue.words || []; });
    text.addEventListener("input", () => {
      const tokens = text.value.trim().split(/\s+/);
      cue.words = tokens.length === timedWords.length && tokens.every(Boolean)
        ? timedWords.map((word, index) => ({...word, text: tokens[index]}))
        : [];
      cue.text = text.value;
      captionChanged(clip);
    });
    remove.setAttribute("aria-label", "Remover legenda " + (index + 1));
    remove.addEventListener("click", () => {
      clip.captions = clip.captions.filter(item => item.id !== cue.id);
      captionChanged(clip, true);
    });
    list.append(row);
  }
}

function addCaption() {
  const clip = selected();
  const duration = durationOf(clip);
  const previous = clip.captions.at(-1);
  const offset = limit(roundTime(state.playhead - clip.start), 0, Math.max(0, duration - 2.5));
  const start = previous && duration - previous.end >= .5 ? Math.max(previous.end, offset) : offset;
  const end = roundTime(Math.min(duration, start + 2.5));
  clip.captions.push({id: id(), start, end, text: "", words: []});
  captionChanged(clip, true);
  $("caption-list").lastElementChild.querySelector("textarea").focus();
}

function replaceCaptions(clip, captions) {
  clip.captions = captions;
  captionChanged(clip, true);
  announce(captions.length === 1 ? "1 legenda adicionada." : captions.length + " legendas adicionadas.");
}

function importSrt(file) {
  const clip = selected();
  if (!file || !clip) return;
  if (file.size > 1024 * 1024) {
    announce("Selecione um SRT de até 1 MiB.", true);
    return;
  }
  if (clip.captions.length && !window.confirm("Substituir as legendas atuais pelas legendas do arquivo SRT?")) return;
  void operation("Importando legendas…", async () => {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let text;
    if (bytes[0] === 0xff && bytes[1] === 0xfe) text = new TextDecoder("utf-16le").decode(bytes);
    else if (bytes[0] === 0xfe && bytes[1] === 0xff) text = new TextDecoder("utf-16be").decode(bytes);
    else {
      try {
        text = new TextDecoder("utf-8", {fatal: true}).decode(bytes);
      } catch {
        text = new TextDecoder("windows-1252").decode(bytes);
      }
    }
    const result = await request("/api/captions/srt", {text, duration: durationOf(clip)});
    replaceCaptions(clip, result.captions);
  });
}

function transcribe() {
  const clip = selected();
  if (clip.captions.length && !window.confirm("Substituir as legendas atuais pela transcrição local?")) return;
  void operation("Transcrevendo o áudio do corte…", async () => {
    const result = await runJob("transcribe", {...clip, captions: []});
    replaceCaptions(clip, result.captions);
  }, true);
}

function validCaptions(clips) {
  const incomplete = clips.find(clip => clip.captions.some(cue => !cue.text.trim()));
  if (!incomplete) return true;
  selectClip(incomplete.id, false);
  setPane("captions");
  announce("Preencha ou remova as legendas vazias.", true);
  $("caption-list").querySelector("textarea:placeholder-shown")?.focus();
  return false;
}

function renderSelection(kind) {
  const clip = selected();
  if (!clip || !validCaptions([clip])) return;
  player.pause();
  void operation(kind === "preview" ? "Gerando a prévia vertical…" : "Exportando MP4 em 1080p…", async () => {
    const result = await runJob(kind, clip);
    if (kind === "preview") {
      state.preview = {clipId: clip.id, start: clip.start, end: clip.end, url: result.url};
      loadPlayer("preview", clip.start);
      announce("Prévia pronta. Use o monitor para revisar o corte.");
      return;
    }
    const link = document.createElement("a");
    link.href = result.url;
    link.download = result.filename || "corte.mp4";
    document.body.append(link);
    link.click();
    link.remove();
    const encoder = result.encoder === "h264_nvenc" ? " Codificado por NVIDIA NVENC."
      : result.encoder === "libx264" ? " Codificado por CPU (x264)." : "";
    announce("MP4 1080 × 1920 pronto para baixar." + encoder);
  }, true);
}

function projectDate(value) {
  const date = new Date(value);
  return Number.isFinite(date.valueOf()) ? new Intl.DateTimeFormat("pt-BR", {dateStyle: "short", timeStyle: "short"}).format(date) : "";
}

function renderProjects() {
  $("project-list").replaceChildren();
  const projects = state.projects;
  $("projects-empty").hidden = Boolean(projects.length);
  for (const project of projects) {
    const button = document.createElement("button");
    button.className = "button";
    button.type = "button";
    const name = document.createElement("strong");
    const date = document.createElement("span");
    name.textContent = project.name;
    date.className = "detail";
    date.textContent = projectDate(project.updated);
    button.append(name, date);
    button.addEventListener("click", () => {
      if (!confirmReplacement()) return;
      $("projects-dialog").close();
      void operation("Abrindo projeto…", async () => {
        const result = await request("/api/projects/" + encodeURIComponent(project.id));
        loadProject(result.project);
      });
    });
    $("project-list").append(button);
  }
}

async function fetchState() {
  const remote = await request("/api/state");
  state.projects = remote.projects;
  state.nativePicker = remote.nativePicker;
  state.transcriptionAvailable = remote.transcriptionAvailable;
  renderProjects();
}

function openSave() {
  if (!state.media || state.busy) return;
  $("save-name").value = state.project?.name || state.media.name.replace(/\.[^.]+$/, "");
  $("save-dialog").showModal();
  $("save-name").select();
}

function saveProject(event) {
  event.preventDefault();
  const name = $("save-name").value.trim();
  if (!name) {
    $("save-name").value = "";
    $("save-name").reportValidity();
    return;
  }
  $("save-dialog").close();
  void operation("Salvando projeto…", async () => {
    const {project} = await request("/api/projects", {
      id: state.project?.id, name, mediaId: state.media.id,
      clips: state.clips, selectedId: state.selectedId
    });
    state.project = project;
    state.dirty = false;
    refreshProjectLabel();
    const summary = {id: project.id, name: project.name, updated: project.updated};
    state.projects = [summary, ...state.projects.filter(item => item.id !== summary.id)];
    renderProjects();
    announce("Projeto salvo neste computador.");
  });
}

function togglePlayback() {
  if (!state.playerReady) return;
  if (player.paused) {
    void player.play().catch(() => announce("Não foi possível reproduzir o vídeo.", true));
  } else {
    player.pause();
  }
}

for (const event of ["play", "pause", "ended"]) {
  player.addEventListener(event, () => {
    state.playing = !player.paused && !player.ended;
    updateTransport();
  });
}
function initializePlayer() {
  state.playerReady = Number.isFinite(player.duration) && player.duration > 0;
  state.playbackError = !state.playerReady;
  updateStage();
  updateControls();
  if (!state.playerReady) return;
  const {position} = state.pendingPlayer || {position: state.playhead};
  state.pendingPlayer = null;
  seekAbsolute(position);
}

player.addEventListener("loadedmetadata", initializePlayer);
player.addEventListener("durationchange", () => {
  if (state.playbackError && player.readyState >= HTMLMediaElement.HAVE_METADATA &&
      Number.isFinite(player.duration) && player.duration > 0) initializePlayer();
});
player.addEventListener("timeupdate", () => {
  if (!state.playerReady || state.trim) return;
  const offset = state.mode === "preview" ? state.preview.start : 0;
  state.playhead = limit(player.currentTime + offset, 0, state.media.duration);
  updateTransport();
});
player.addEventListener("error", () => {
  if (!state.media || !player.getAttribute("src")) return;
  state.playerReady = false;
  state.playbackError = true;
  updateStage();
  updateControls();
});

for (const button of ["open-button", "stage-open"]) $(button).addEventListener("click", openMedia);
$("media-file").addEventListener("change", event => {
  useFile(event.target.files[0]);
  event.target.value = "";
});
$("stage").addEventListener("dragover", event => {
  if (!event.dataTransfer.types.includes("Files")) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = state.busy ? "none" : "copy";
  if (!state.busy) $("stage").classList.add("is-dragging");
});
$("stage").addEventListener("dragleave", event => {
  if (!$("stage").contains(event.relatedTarget)) $("stage").classList.remove("is-dragging");
});
$("stage").addEventListener("drop", event => {
  event.preventDefault();
  $("stage").classList.remove("is-dragging");
  useFile(event.dataTransfer.files[0]);
});
$("proxy-button").addEventListener("click", () => {
  void operation("Preparando uma versão leve para reprodução…", async () => {
    state.proxy = (await runJob("proxy")).url;
    loadPlayer("source", state.playhead);
    announce("Versão de reprodução pronta. A exportação continua usando o arquivo original.");
  }, true);
});
$("source-button").addEventListener("click", () => {
  if (state.mode !== "source") loadPlayer("source", state.playhead);
});
$("preview-tab").addEventListener("click", () => {
  const preview = selectedPreview();
  if (state.mode !== "preview" && preview) loadPlayer("preview", preview.start);
});
$("play-button").addEventListener("click", togglePlayback);
$("back-button").addEventListener("click", () => seekAbsolute(state.playhead - 5));
$("forward-button").addEventListener("click", () => seekAbsolute(state.playhead + 5));
$("mute-button").addEventListener("click", () => {
  player.muted = !player.muted;
  updateTransport();
});
$("scrubber").addEventListener("input", event => seekAbsolute(Number(event.target.value)));
$("analyse-button").addEventListener("click", analyse);
$("new-clip").addEventListener("click", createClip);
$("inspector").addEventListener("submit", event => event.preventDefault());
$("clip-title").addEventListener("change", event => {
  const clip = selected();
  const title = event.target.value.trim();
  if (!title) event.target.value = clip.title;
  else if (clip.title !== title) {
    clip.title = title;
    edited();
    renderClipList();
    renderTimeline();
    updateControls();
  }
});
for (const edge of ["start", "end"]) {
  $(edge).addEventListener("change", event => markBound(edge, event.target.valueAsNumber));
  $("mark-" + edge).addEventListener("click", () => markBound(edge));
  bindTrim(edge);
}
$("pan").addEventListener("input", event => {
  const clip = selected();
  clip.pan = Number(event.target.value) / 100;
  invalidatePreview(clip);
  edited();
  drawFrame();
});
$("center-pan").addEventListener("click", () => {
  $("pan").value = 50;
  $("pan").dispatchEvent(new Event("input"));
});
$("bounds-tab").addEventListener("click", () => setPane("bounds"));
$("captions-tab").addEventListener("click", () => setPane("captions"));
$("add-caption").addEventListener("click", addCaption);
$("import-srt").addEventListener("click", () => $("srt-file").click());
$("srt-file").addEventListener("change", event => {
  importSrt(event.target.files[0]);
  event.target.value = "";
});
$("transcribe-button").addEventListener("click", transcribe);
$("render-preview").addEventListener("click", () => renderSelection("preview"));
$("export-button").addEventListener("click", () => renderSelection("export"));
$("delete-clip").addEventListener("click", () => {
  const clip = selected();
  if (!window.confirm("Excluir o corte “" + clip.title + "”?")) return;
  invalidatePreview(clip);
  state.clips = state.clips.filter(item => item.id !== clip.id);
  edited();
  selectClip(state.clips[0]?.id || null, false);
  announce("Corte excluído.");
});
$("projects-button").addEventListener("click", () => {
  void operation("Consultando projetos salvos…", async () => {
    await fetchState();
    $("projects-dialog").showModal();
    announce("Projetos salvos neste computador.");
  });
});
$("save-button").addEventListener("click", openSave);
$("save-form").addEventListener("submit", saveProject);
for (const button of ["close-save", "cancel-save"]) {
  $(button).addEventListener("click", () => $("save-dialog").close());
}
document.addEventListener("keydown", event => {
  if (event.key.toLowerCase() === "s" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    if (!$("save-dialog").open && !$("projects-dialog").open) openSave();
    return;
  }
  if (event.altKey || event.ctrlKey || event.metaKey || event.repeat || event.target.closest("input, textarea, button, dialog")) return;
  if (event.code === "Space" && state.playerReady) {
    event.preventDefault();
    togglePlayback();
  }
  if (event.key.toLowerCase() === "i") markBound("start");
  if (event.key.toLowerCase() === "o") markBound("end");
});
window.addEventListener("beforeunload", event => {
  if (state.dirty) {
    event.preventDefault();
    event.returnValue = true;
  }
});
new ResizeObserver(drawFrame).observe($("stage"));
new ResizeObserver(updateRuler).observe($("ruler"));

void operation("Abrindo o estúdio…", async () => {
  await fetchState();
  state.ready = true;
  announce("Pronto para abrir um vídeo.");
});
