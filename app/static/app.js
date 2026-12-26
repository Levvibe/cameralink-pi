"use strict";

const state = {
  pin: localStorage.getItem("cameralink_pin") || "",
  status: null,
  controls: {},
  presets: [],
  configPaths: [],
  liveTimer: null,
  statusTimer: null,
  currentFrameUrl: null,
  doubleOverlayName: null,
  bannerTimer: null,
  activeActions: new Set(),
  bulbHold: { pressed: false, starting: false, startPromise: null },
  aiReference: { name: null, dataURL: null, ready: false },
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (state.pin) headers.set("X-CameraLink-PIN", state.pin);
  if (options.body && !(options.body instanceof FormData)) headers.set("Content-Type", "application/json");
  const response = await fetch(path, { ...options, headers, cache: "no-store" });
  if (response.status === 401) {
    $("#pin-dialog").showModal();
    throw new Error("CameraLink is locked.");
  }
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try { message = (await response.json()).detail || message; } catch (_) {}
    throw new Error(message);
  }
  const type = response.headers.get("content-type") || "";
  return type.includes("application/json") ? response.json() : response;
}

function toast(message, error = false) {
  const item = document.createElement("div");
  item.className = `toast${error ? " error" : ""}`;
  item.textContent = message;
  $("#toast-region").append(item);
  setTimeout(() => item.remove(), 4800);
}

function formatError(error) {
  return error instanceof Error ? error.message : String(error);
}

function setActionBanner(message, type = "working", holdMs = 0) {
  clearTimeout(state.bannerTimer);
  const banner = $("#action-banner");
  banner.className = `action-banner ${type}`;
  $("#action-banner-text").textContent = message;
  if (holdMs) {
    state.bannerTimer = setTimeout(() => {
      banner.className = "action-banner";
      $("#action-banner-text").textContent = "Ready";
    }, holdMs);
  }
}

function setButtonFeedback(button, status) {
  if (!button) return;
  button.classList.remove("is-working", "is-success", "is-error");
  if (status) button.classList.add(`is-${status}`);
  button.setAttribute("aria-busy", status === "working" ? "true" : "false");
}

async function runAction(key, button, workingMessage, operation, successMessage = "Done") {
  if (state.activeActions.has(key)) return null;
  state.activeActions.add(key);
  const wasDisabled = Boolean(button?.disabled);
  if (button) button.disabled = true;
  setButtonFeedback(button, "working");
  setActionBanner(workingMessage, "working");
  try {
    const result = await operation();
    setButtonFeedback(button, "success");
    setActionBanner(successMessage, "success", 1600);
    setTimeout(() => setButtonFeedback(button, null), 800);
    return result;
  } catch (error) {
    const message = formatError(error);
    setButtonFeedback(button, "error");
    setActionBanner(message, "error", 5000);
    toast(message, true);
    setTimeout(() => setButtonFeedback(button, null), 1000);
    throw error;
  } finally {
    state.activeActions.delete(key);
    if (button) button.disabled = wasDisabled;
  }
}

function initPressedFeedback() {
  document.addEventListener("pointerdown", (event) => {
    const button = event.target.closest("button");
    if (button && !button.disabled) button.classList.add("is-pressed");
  });
  const clear = (event) => {
    const button = event.target?.closest?.("button");
    button?.classList.remove("is-pressed");
  };
  document.addEventListener("pointerup", clear);
  document.addEventListener("pointercancel", clear);
  document.addEventListener("pointerleave", clear, true);
}

function initNavigation() {
  $$(".nav-button").forEach((button) => button.addEventListener("click", async () => {
    const target = button.dataset.target;
    $$(".nav-button").forEach((item) => item.classList.toggle("active", item === button));
    $$(".view").forEach((view) => view.classList.toggle("active", view.dataset.view === target));
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (target === "presets") await Promise.all([loadPresets(), loadControls(false, true)]);
    if (target === "sequences") await loadGallery();
    if (target === "system" && !state.configPaths.length) await loadConfigPaths();
  }));
  $("#camera-status").addEventListener("click", () => $(".nav-button[data-target='system']").click());
}

async function loadStatus() {
  try {
    const connected = state.status?.camera.connected;
    state.status = await api("/api/status");
    if (connected === false && state.status.camera.connected) void loadControls(false, true);
    if (!state.status.camera.connected && connected !== false) {
      state.controls = {};
      renderControls();
    }
    const camera = state.status.camera;
    const statusPill = $("#camera-status");
    const busy = state.status.bulb.active || state.status.liveview.active || state.status.intervalometer.active || state.status.movie?.active;
    statusPill.classList.toggle("connected", camera.connected && !busy);
    statusPill.classList.toggle("busy", camera.connected && busy);
    statusPill.classList.toggle("disconnected", !camera.connected);
    $("#camera-status-text").textContent = camera.connected ? (busy ? "Camera busy" : "Connected") : "Disconnected";
    updateBulbUI(state.status.bulb);
    updateIntervalUI(state.status.intervalometer);
    updateLiveUI(state.status.liveview);
    updateDoubleUI(state.status.double_exposure);
    updateMovieUI(state.status.movie);
    updateAwake(state.status.awake);
  } catch (_) {
    $("#camera-status-text").textContent = "Unavailable";
  }
}

async function loadControls(showToast = false, force = false) {
  try {
    state.controls = await api(`/api/controls?force=${force ? "true" : "false"}`);
    renderControls();
    if (showToast) toast("Camera controls refreshed.");
  } catch (error) {
    toast(formatError(error), true);
  }
}

function renderControls() {
  const primaryNames = ["iso", "shutterspeed", "aperture"];
  const secondaryNames = ["autoexposuremode", "whitebalance", "imageformat", "capturetarget", "focusmode", "drivemode", "exposurecompensation", "picturestyle", "meteringmode", "battery"];
  renderControlGroup($("#primary-controls"), primaryNames);
  renderControlGroup($("#secondary-controls"), secondaryNames);
}

function updatePullButtons() {
  const ready = state.status?.liveview.active || (state.status?.movie.active && !state.status.movie.starting);
  $("#pull-speed").disabled = state.activeActions.has("pull");
  for (const id of ["#pull-near", "#pull-far"]) {
    $(id).disabled = !ready || state.activeActions.has("pull");
  }
}

async function pullFocus(direction, button) {
  try {
    const note = $("#pull-note");
    note.textContent = direction === "near" ? "Pulling closer..." : "Pulling farther...";
    await runAction("pull", button, note.textContent, () => {
      updatePullButtons();
      return api("/api/manual-focus", {
        method: "POST", body: JSON.stringify({ direction, step: $("#pull-speed").value }),
      });
    }, "Focus pull complete");
    note.textContent = "Focus pull complete";
  } catch (error) {
    $("#pull-note").textContent = formatError(error);
  } finally {
    updatePullButtons();
  }
}

function updateMovieUI(movie) {
  updatePullButtons();
  if (!movie) return;
  const button = $("#movie-toggle");
  const seconds = Math.floor(movie.elapsed_seconds || 0);
  $("#movie-clock").textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
  button.textContent = movie.starting ? "Starting…" : movie.active ? "Stop Recording" : "Start Recording";
  button.disabled = state.activeActions.has("movie") || movie.starting || (!movie.active && !state.status.camera.connected);
  $("#movie-status").textContent = movie.error || (movie.active
    ? "Recording to SD. Exposure changes depend on the camera mode."
    : "Ready. USB preview pauses during recording.");
  for (const selector of ["#capture", "#live-toggle", "#autofocus", "#focus-near", "#focus-far", "#focus-closest", "#focus-furthest", "#bulb-hold", "#bulb-timed", "#refresh-controls"]) {
    const control = $(selector);
    if (movie.active && !control.disabled) {
      control.disabled = true;
      control.dataset.movieDisabled = "true";
    } else if (!movie.active && control.dataset.movieDisabled) {
      control.disabled = false;
      delete control.dataset.movieDisabled;
    }
  }
}

async function toggleMovie() {
  const active = Boolean(state.status?.movie?.active);
  const button = $("#movie-toggle");
  try {
    await runAction("movie", button, active ? "Stopping recording…" : "Starting recording…",
      () => api(`/api/movie/${active ? "stop" : "start"}`, { method: "POST" }),
      active ? "Movie stopped; check the camera SD card." : "Recording command accepted");
  } catch (_) {
    // runAction already displays the camera error.
  } finally {
    await loadStatus();
  }
}

function renderControlGroup(container, names) {
  container.replaceChildren();
  let rendered = 0;
  names.forEach((name) => {
    const config = state.controls[name];
    if (!config) return;
    rendered += 1;
    const label = document.createElement("label");
    label.className = "field";
    label.dataset.field = name;
    const title = document.createElement("span");
    title.textContent = config.label || name;
    label.append(title);

    let input;
    if (config.readonly) {
      input = document.createElement("input");
      input.value = config.current || "—";
      input.disabled = true;
    } else if (config.choices?.length) {
      input = document.createElement("select");
      config.choices.forEach((choice) => input.add(new Option(choice, choice, false, choice === config.current)));
    } else if (config.type === "RANGE") {
      input = document.createElement("input");
      input.type = "number";
      input.min = config.bottom ?? "";
      input.max = config.top ?? "";
      input.step = config.step ?? "any";
      input.value = config.current;
    } else {
      input = document.createElement("input");
      input.value = config.current;
    }
    input.dataset.control = name;
    input.addEventListener("change", () => updateControl(name, input.value, input, label));
    label.append(input);
    container.append(label);
  });
  if (!rendered) container.innerHTML = '<div class="empty-state">No controls are available in the camera’s current physical mode.</div>';
}

async function updateControl(name, value, element, field) {
  const previous = state.controls[name]?.current;
  element.disabled = true;
  field.classList.add("is-updating");
  setActionBanner(`Applying ${state.controls[name]?.label || name}…`, "working");
  try {
    const updated = await api(`/api/controls/${encodeURIComponent(name)}`, {
      method: "POST",
      body: JSON.stringify({ value }),
    });
    state.controls[name] = updated;
    element.value = updated.current;
    field.classList.add("is-success");
    setTimeout(() => field.classList.remove("is-success"), 800);
    setActionBanner(`${updated.label || name}: ${updated.current}`, "success", 1700);
    toast(`${updated.label || name}: ${updated.current}`);
  } catch (error) {
    element.value = previous ?? element.value;
    setActionBanner(formatError(error), "error", 5000);
    toast(formatError(error), true);
    await loadControls(false, true);
  } finally {
    field.classList.remove("is-updating");
    element.disabled = false;
  }
}

async function capturePhoto() {
  const button = $("#capture");
  try {
    const backup = $("#capture-mode").value === "backup";
    const result = await runAction("capture", button, "Capturing photo…", () => api("/api/capture", {
      method: "POST",
      body: JSON.stringify({ backup_to_pi: backup }),
    }), backup ? "Saved to SD + Pi" : "Saved to SD card");
    if (result?.saved?.length) await loadGallery();
  } catch (_) {}
}

async function toggleLiveView() {
  const button = $("#live-toggle");
  const active = Boolean(state.status?.liveview?.active);
  try {
    await runAction("liveview", button, active ? "Stopping Live View…" : "Starting USB preview…", async () => {
      await api(active ? "/api/liveview/stop" : "/api/liveview/start", { method: "POST" });
      await loadStatus();
    }, active ? "Live View stopped" : "Live View started");
    if (!active) startFramePolling(); else stopFramePolling();
  } catch (_) {}
}

function updateLiveUI(live) {
  const active = Boolean(live?.active);
  $("#live-toggle").textContent = active ? "Stop" : "Start";
  $("#live-badge").hidden = !active;
  $("#live-caption").textContent = active
    ? (live.error || "Continuous USB preview — no photos are being saved.")
    : "Off — camera remains free for normal use.";
  if (active) startFramePolling(); else stopFramePolling(false);
}

function startFramePolling() {
  if (state.liveTimer) return;
  fetchFrame();
  state.liveTimer = setInterval(fetchFrame, 145);
}

function stopFramePolling(clear = true) {
  clearInterval(state.liveTimer);
  state.liveTimer = null;
  if (clear) {
    $("#live-frame").hidden = true;
    $("#live-placeholder").hidden = false;
  }
}

async function fetchFrame() {
  if (state.fetchingFrame || document.hidden) return;
  state.fetchingFrame = true;
  try {
    const response = await api(`/api/liveview/frame?t=${Date.now()}`);
    const blob = await response.blob();
    if (state.currentFrameUrl) URL.revokeObjectURL(state.currentFrameUrl);
    state.currentFrameUrl = URL.createObjectURL(blob);
    $("#live-frame").src = state.currentFrameUrl;
    $("#live-frame").hidden = false;
    $("#live-placeholder").hidden = true;
    if (!$("#double-preview-shell").hidden) {
      $("#double-live-frame").src = state.currentFrameUrl;
    }
  } catch (_) {} finally { state.fetchingFrame = false; }
}

async function autofocus() {
  const button = $("#autofocus");
  try {
    await runAction("autofocus", button, "Autofocusing…", () => api("/api/autofocus", { method: "POST" }), "Autofocus sent");
  } catch (_) {}
}

async function focusLimit(direction, button) {
  const controls = ["#focus-near", "#focus-far", "#focus-closest", "#focus-furthest", "#autofocus"].map($);
  if (controls.some(control => control.disabled)) return;
  const target = direction === "near" ? "closest" : "furthest";
  try {
    controls.forEach(control => control.disabled = true);
    await runAction("focus-limit", button, "Moving to " + target + " focus...", () => api("/api/manual-focus", {
      method: "POST",
      body: JSON.stringify({ direction, step: "limit" }),
    }), "Focus sweep complete");
  } catch (_) {
    // runAction displays the camera error.
  } finally {
    controls.forEach(control => control.disabled = false);
    if (state.status?.movie) updateMovieUI(state.status.movie);
  }
}

async function manualFocus(direction) {
  const button = direction === "near" ? $("#focus-near") : $("#focus-far");
  try {
    await runAction(`focus-${direction}`, button, `Moving focus ${direction}…`, () => api("/api/manual-focus", {
      method: "POST",
      body: JSON.stringify({ direction, step: "small" }),
    }), `Focus moved ${direction}`);
  } catch (_) {}
}

function initBulbHold() {
  const button = $("#bulb-hold");
  button.addEventListener("contextmenu", (event) => event.preventDefault());

  button.addEventListener("pointerdown", async (event) => {
    if (state.bulbHold.pressed || state.bulbHold.starting || state.status?.bulb?.active) return;
    event.preventDefault();
    state.bulbHold.pressed = true;
    state.bulbHold.starting = true;
    button.setPointerCapture?.(event.pointerId);
    button.classList.add("active", "starting");
    button.querySelector(".hold-main").textContent = "Opening shutter…";
    setActionBanner("Opening Bulb shutter…", "working");

    const startPromise = api("/api/bulb/start", {
      method: "POST",
      body: JSON.stringify({ safety_seconds: null, strategy: $("#bulb-strategy").value }),
    });
    state.bulbHold.startPromise = startPromise;

    try {
      const bulb = await startPromise;
      state.status = state.status || {};
      state.status.bulb = bulb;
      state.bulbHold.starting = false;
      button.classList.remove("starting");
      button.querySelector(".hold-main").textContent = "Shutter open";
      setActionBanner(`Bulb open via ${bulb.method || "camera control"}`, "working");
      updateBulbUI(bulb);
      // If the finger came up while the network request was still starting, close immediately.
      if (!state.bulbHold.pressed) await stopBulb(false);
    } catch (error) {
      state.bulbHold.pressed = false;
      state.bulbHold.starting = false;
      button.classList.remove("active", "starting");
      button.querySelector(".hold-main").textContent = "Press & hold";
      setActionBanner(formatError(error), "error", 6000);
      toast(formatError(error), true);
    } finally {
      state.bulbHold.startPromise = null;
    }
  });

  const release = async () => {
    if (!state.bulbHold.pressed && !state.bulbHold.starting) return;
    state.bulbHold.pressed = false;
    try {
      if (state.bulbHold.startPromise) await state.bulbHold.startPromise.catch(() => null);
      if (state.status?.bulb?.active) await stopBulb(false);
    } finally {
      button.classList.remove("active", "starting");
      button.querySelector(".hold-main").textContent = "Press & hold";
    }
  };

  button.addEventListener("pointerup", release);
  button.addEventListener("pointercancel", release);
  document.addEventListener("visibilitychange", () => { if (document.hidden) release(); });
  window.addEventListener("blur", release);
}

async function startTimedBulb() {
  const seconds = Number($("#bulb-seconds").value);
  if (!Number.isFinite(seconds) || seconds < .5) return toast("Enter a Bulb duration of at least 0.5 seconds.", true);
  const button = $("#bulb-timed");
  try {
    const bulb = await runAction("bulb-timed", button, `Starting ${seconds}s Bulb exposure…`, () => api("/api/bulb/timed", {
      method: "POST",
      body: JSON.stringify({ seconds, strategy: $("#bulb-strategy").value }),
    }), "Bulb timer running");
    state.status = state.status || {};
    state.status.bulb = bulb;
    updateBulbUI(bulb);
  } catch (_) {}
}

async function stopBulb(showToast = true) {
  const button = $("#bulb-stop");
  try {
    const bulb = await runAction("bulb-stop", button, "Closing Bulb shutter…", () => api("/api/bulb/stop", { method: "POST" }), "Bulb shutter closed");
    state.status = state.status || {};
    state.status.bulb = bulb;
    updateBulbUI(bulb);
    if (showToast) toast("Bulb shutter closed.");
    return bulb;
  } catch (error) {
    throw error;
  }
}

function updateBulbUI(bulb) {
  $("#bulb-clock").textContent = `${Number(bulb?.elapsed_seconds || 0).toFixed(1)}s`;
  $("#bulb-stop").disabled = !bulb?.active;
  $("#bulb-timed").disabled = Boolean(bulb?.active);
  const method = bulb?.method ? `Control method: ${bulb.method}` : "Control method: not tested yet";
  $("#bulb-method").textContent = method;
  if (!state.bulbHold.pressed && !state.bulbHold.starting) {
    $("#bulb-hold").classList.toggle("active", Boolean(bulb?.active));
    $("#bulb-hold").querySelector(".hold-main").textContent = bulb?.active ? "Shutter open" : "Press & hold";
  }
}

async function loadPresets() {
  try {
    state.presets = (await api("/api/presets")).presets;
    renderPresets();
  } catch (error) { toast(formatError(error), true); }
}

function renderPresets() {
  const grid = $("#preset-grid");
  grid.replaceChildren();
  state.presets.forEach((preset) => {
    const card = document.createElement("article");
    card.className = "preset-card";
    card.dataset.presetId = preset.id;
    const values = Object.entries(preset.values || {}).map(([key, value]) => `<span>${escapeHtml(key)} ${escapeHtml(String(value))}</span>`).join("");
    card.innerHTML = `
      <div class="preset-top"><div class="preset-icon">${escapeHtml(preset.icon || "◇")}</div><div class="mode-badge">Dial: ${escapeHtml(preset.required_mode || "M")}</div></div>
      <div><h3>${escapeHtml(preset.name)}</h3><p>${escapeHtml(preset.description || "")}</p></div>
      <div class="preset-values">${values}</div>
      <div class="preset-source">${escapeHtml(preset.source || "")}</div>
      <div class="preset-actions"><button class="button primary apply-preset" type="button">Apply</button>${preset.builtin ? "" : '<button class="button danger delete-preset" type="button">Delete</button>'}</div>`;
    card.querySelector(".apply-preset").addEventListener("click", () => applyPreset(preset, card));
    card.querySelector(".delete-preset")?.addEventListener("click", () => deletePreset(preset.id));
    grid.append(card);
  });
}

async function applyPreset(preset, card) {
  const button = card.querySelector(".apply-preset");
  $$(".preset-card").forEach((item) => item.classList.remove("applied"));
  card.classList.add("applying");
  try {
    const result = await runAction(`preset-${preset.id}`, button, `Applying ${preset.name}…`, () => api("/api/presets/apply", {
      method: "POST",
      body: JSON.stringify({ preset_id: preset.id }),
    }), `${preset.name} applied`);
    await loadControls();
    card.classList.remove("applying");
    card.classList.add("applied");
    const skipped = Object.keys(result.skipped || {}).length;
    const message = `${preset.name} applied${skipped ? `; ${skipped} setting${skipped === 1 ? " was" : "s were"} unsupported` : ""}. Set the physical dial to ${preset.required_mode}.`;
    toast(message, Boolean(skipped));
  } catch (_) {
    card.classList.remove("applying");
  }
}

async function deletePreset(id) {
  if (!confirm("Delete this custom preset?")) return;
  try {
    await runAction(`delete-${id}`, null, "Deleting preset…", () => api(`/api/presets/${encodeURIComponent(id)}`, { method: "DELETE" }), "Preset deleted");
    await loadPresets();
  } catch (_) {}
}

function openPresetDialog() {
  $("#preset-name").value = "";
  $("#preset-description").value = "";
  $("#preset-dialog").showModal();
}

async function saveCurrentPreset(event) {
  event.preventDefault();
  if (event.submitter?.value === "cancel") {
    $("#preset-dialog").close();
    return;
  }
  const name = $("#preset-name").value.trim();
  if (!name) return;
  const values = {};
  Object.entries(state.controls).forEach(([key, config]) => {
    if (config && !config.readonly && config.current !== "") values[key] = config.current;
  });
  try {
    await runAction("save-preset", event.submitter, "Saving preset…", () => api("/api/presets", {
      method: "POST",
      body: JSON.stringify({
        name,
        description: $("#preset-description").value.trim(),
        required_mode: $("#preset-mode").value.trim() || "M",
        values,
        notes: [],
      }),
    }), "Preset saved");
    $("#preset-dialog").close();
    await loadPresets();
  } catch (_) {}
}

// ---------- External AI bridge ----------

function collectAICameraData() {
  const supported = {};
  const current = {};
  Object.entries(state.controls || {}).forEach(([name, config]) => {
    if (!config) return;
    if (movieMode() && !["iso", "aperture", "shutterspeed", "whitebalance"].includes(name)) return;
    if (config.current !== undefined && config.current !== null && config.current !== "") {
      current[name] = config.current;
    }
    if (!config.readonly) {
      supported[name] = config.choices?.length ? config.choices : {
        type: config.type || "TEXT",
        bottom: config.bottom ?? null,
        top: config.top ?? null,
        step: config.step ?? null,
      };
    }
  });
  return { current, supported };
}

function movieMode() {
  return state.status?.movie?.active || state.controls.autoexposuremode?.current === "Movie";
}

function buildAIPromptFromState() {
  const { current, supported } = collectAICameraData();
  if (!Object.keys(current).length || !Object.keys(supported).length) {
    throw new Error("Camera settings are not loaded yet. Refresh camera controls, then copy the AI prompt again.");
  }
  const exampleSettings = {};
  ["iso", "aperture", "shutterspeed", "whitebalance"].forEach((name) => {
    if (Object.prototype.hasOwnProperty.call(supported, name) && Object.prototype.hasOwnProperty.call(current, name)) {
      exampleSettings[name] = current[name];
    }
  });
  if (!Object.keys(exampleSettings).length) {
    const first = Object.keys(supported).find((name) => Object.prototype.hasOwnProperty.call(current, name));
    if (first) exampleSettings[first] = current[first];
  }
  const schema = {
    mode_dial: movieMode() ? "Movie" : "M",
    settings: exampleSettings,
    reasoning_summary: "One short sentence explaining the exposure choices.",
    warnings: ["Optional practical warning, such as use a tripod."],
  };
  return [
    "Choose Canon EOS 60D settings for the attached Canon reference. If I also supply a phone photo, use it for scene context. Return only valid JSON matching the schema below. Use exact listed values for writable settings only. Explain any limitations in warnings.",
    movieMode() ? "Movie mode. Use the preview frame as an exposure guide. Keep the dial on Movie. Consider motion blur and flicker. Only suggest ISO, shutter speed, aperture and white balance. Ask for manual movie exposure in warnings if needed." : "Still photo. Recommend the physical mode dial separately.",
    "Creative goal: " + ($("#ai-goal").value.trim() || "Natural exposure and color with preserved highlights."),
    `CURRENT SETTINGS (live values read from the camera):
${JSON.stringify(current, null, 2)}`,
    `SUPPORTED WRITABLE VALUES (choose exact values only):
${JSON.stringify(supported, null, 2)}`,
    `REQUIRED JSON SHAPE (example values are current camera values, not mandatory recommendations):
${JSON.stringify(schema, null, 2)}`,
  ].join("\n\n");
}

function legacyCopyText(text) {
  const temporary = document.createElement("textarea");
  temporary.value = text;
  temporary.setAttribute("readonly", "");
  temporary.style.position = "fixed";
  temporary.style.left = "-9999px";
  temporary.style.top = "0";
  temporary.style.opacity = "0.01";
  temporary.style.fontSize = "16px";
  document.body.append(temporary);
  temporary.focus({ preventScroll: true });
  temporary.select();
  temporary.setSelectionRange(0, temporary.value.length);
  let copied = false;
  try { copied = document.execCommand("copy"); } catch (_) { copied = false; }
  temporary.remove();
  return copied;
}

function copyTextFromClick(text) {
  // CameraLink normally runs on plain HTTP at a private Pi address, where the
  // modern Clipboard API is often unavailable. execCommand must run directly
  // inside the user's tap/click, before any network await, especially on iOS.
  if (legacyCopyText(text)) return Promise.resolve(true);
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    return navigator.clipboard.writeText(text).then(() => true).catch(() => false);
  }
  return Promise.resolve(false);
}

async function ensureAIPromptReady(button) {
  const before = collectAICameraData();
  if (!Object.keys(before.current).length || !Object.keys(before.supported).length) {
    setButtonFeedback(button, "working");
    setActionBanner("Loading live camera settings for the AI prompt…", "working");
    state.controls = await api("/api/controls?force=true");
    renderControls();
  }
  const prompt = buildAIPromptFromState();
  $("#ai-prompt").value = prompt;
  return prompt;
}

function blobToDataURL(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error || new Error("Could not prepare the reference image."));
    reader.readAsDataURL(blob);
  });
}

async function shareReferenceImage() {
  const button = $("#ai-copy-image");
  const ref = state.aiReference;
  if (!ref.ready || !ref.url) {
    toast("The Canon reference image is still being prepared.", true);
    return;
  }

  setButtonFeedback(button, "working");

  // Image-only clipboard writes from a plain HTTP page are unreliable on iOS:
  // Safari may copy only the <img> alt text or URL. Prefer the native share
  // sheet when file sharing is supported, with an instant full-image fallback.
  try {
    if (ref.file && navigator.share && navigator.canShare?.({ files: [ref.file] })) {
      await navigator.share({
        files: [ref.file],
        title: "Canon EOS 60D reference",
        text: "IMAGE 2 — Canon EOS 60D reference capture",
      });
      setButtonFeedback(button, "success");
      setActionBanner("Reference image shared", "success", 2200);
      toast("Reference image shared. Add it to ChatGPT as image 2.");
      return;
    }
  } catch (error) {
    if (error?.name === "AbortError") {
      setButtonFeedback(button, null);
      return;
    }
    // Fall through to the image viewer when iOS blocks Web Share on HTTP.
  }

  // Open the already-downloaded JPEG bytes, not the protected /api URL.
  // A newly opened tab cannot send CameraLink's PIN header, so the old URL
  // could return JSON/401 and appear to load forever. A blob URL contains the
  // real image data and opens instantly without another request.
  const objectURL = URL.createObjectURL(ref.file);
  const opened = window.open(objectURL, "_blank");
  if (opened) {
    setTimeout(() => URL.revokeObjectURL(objectURL), 300000);
    setButtonFeedback(button, "success");
    setActionBanner("Reference opened — use Share or press and hold", "success", 4500);
    toast("Image opened. Use Share to send it to ChatGPT, or press and hold to copy/save it.");
  } else {
    URL.revokeObjectURL(objectURL);
    setButtonFeedback(button, "error");
    setActionBanner("Could not open the reference image. Allow pop-ups and try again.", "error", 5000);
    toast("Could not open the image. Allow pop-ups, then try again.", true);
  }
  setTimeout(() => setButtonFeedback(button, null), 900);
}

async function captureReferenceAfterPromptCopy(button) {
  try {
    state.aiReference = { name: null, dataURL: null, url: null, file: null, ready: false };
    $("#ai-reference-actions").hidden = false;
    $("#ai-copy-image").disabled = true;
    $("#ai-reference-status").textContent = "Taking a fresh Canon reference photo…";
    setActionBanner("Prompt copied. Taking the Canon reference photo…", "working");

    let name = "Canon-movie-frame.jpg";
    let response;
    if (movieMode()) {
      $("#ai-reference-status").textContent = "Getting a Canon preview frame...";
      response = await api("/api/ai/frame", { method: "POST" });
    } else {
      const capture = await api("/api/capture", {
        method: "POST", body: JSON.stringify({ backup_to_pi: true }),
      });
      const photo = capture.saved?.find(file => /[.]jpe?g$/i.test(file));
      if (!photo) throw new Error("Select JPEG or RAW + JPEG for a shareable reference photo.");
      name = photo.split("/").pop();
      response = await api("/api/captures/" + encodeURIComponent(name));
    }
    const imageBlob = await response.blob();
    const imageDataURL = await blobToDataURL(imageBlob);
    const imageURL = imageDataURL;
    const imageType = imageBlob.type || "image/jpeg";
    const imageFile = new File([imageBlob], name, { type: imageType });

    // Decode it now rather than at copy time, so the second button feels instant.
    await new Promise((resolve, reject) => {
      const preload = new Image();
      preload.onload = resolve;
      preload.onerror = () => reject(new Error("Could not prepare the reference image for copying."));
      preload.src = imageDataURL;
    });

    state.aiReference = { name, dataURL: imageDataURL, url: imageURL, file: imageFile, ready: true };
    $("#ai-copy-image").disabled = false;
    $("#ai-reference-status").textContent = "Ready. Paste the prompt into ChatGPT, return here, then tap Share / Open Reference Image.";
    setButtonFeedback(button, "success");
    setActionBanner("Prompt copied and Canon reference ready", "success", 3500);
    toast("Prompt copied. The reference image is ready for the second tap.");
    if (!movieMode()) await loadGallery();
  } catch (error) {
    $("#ai-copy-image").disabled = true;
    $("#ai-reference-status").textContent = formatError(error);
    setButtonFeedback(button, "error");
    setActionBanner(formatError(error), "error", 6500);
    toast(formatError(error), true);
  } finally {
    button.disabled = false;
    setTimeout(() => setButtonFeedback(button, null), 1200);
  }
}

function copyPromptThenCaptureReference() {
  const button = $("#ai-copy-prompt");
  try {
    // This must remain synchronous until after copyTextFromClick is called;
    // otherwise iOS drops the user gesture and blocks clipboard access.
    const data = collectAICameraData();
    if (!Object.keys(data.current).length || !Object.keys(data.supported).length) {
      throw new Error("Camera settings are not loaded yet. Tap Refresh Controls, then try again.");
    }
    const prompt = buildAIPromptFromState();
    $("#ai-prompt").value = prompt;
    const copied = legacyCopyText(prompt);
    if (!copied) {
      $("#ai-prompt-details").open = true;
      $("#ai-prompt").select();
      toast("Copy the selected prompt manually.");
    }
    button.disabled = true;
    setButtonFeedback(button, "working");
    void captureReferenceAfterPromptCopy(button);
  } catch (error) {
    setButtonFeedback(button, "error");
    setActionBanner(formatError(error), "error", 5000);
    toast(formatError(error), true);
    $("#ai-prompt-details").open = true;
    setTimeout(() => setButtonFeedback(button, null), 900);
  }
}

async function loadAIPrompt(copy = false) {
  if (copy) return copyPromptThenCaptureReference();
  const button = $("#ai-show-prompt");
  try {
    setButtonFeedback(button, "working");
    setActionBanner("Building AI prompt from live camera settings…", "working");
    await ensureAIPromptReady(button);
    $("#ai-prompt-details").open = true;
    setButtonFeedback(button, "success");
    setActionBanner("AI prompt ready", "success", 1600);
  } catch (error) {
    setButtonFeedback(button, "error");
    setActionBanner(formatError(error), "error", 5000);
    toast(`AI prompt not created: ${formatError(error)}`, true);
  } finally {
    setTimeout(() => setButtonFeedback(button, null), 900);
  }
}

async function applyAIResponse() {
  const raw = $("#ai-response").value.trim();
  const panel = $("#ai-result");
  panel.hidden = true;
  if (!raw) return toast("Paste the AI's JSON response first.", true);
  const button = $("#ai-apply");
  try {
    const result = await runAction("ai-apply", button, "Validating AI JSON against camera-supported values…", () => api("/api/ai/apply", {
      method: "POST",
      body: JSON.stringify({ response: raw }),
    }), "AI settings applied");
    await loadControls();
    const applied = Object.entries(result.applied || {}).map(([name, config]) => `${name}: ${config.current}`);
    const skipped = Object.entries(result.skipped || {}).map(([name, reason]) => `${name}: ${reason}`);
    if (skipped.length) setActionBanner("Some settings were skipped. See results below.", "error", 5000);
    panel.className = `result-panel${skipped.length ? " error" : ""}`;
    panel.innerHTML = `
      <strong>Physical dial: ${escapeHtml(result.recommendation.mode_dial || "M")}</strong><br>
      ${escapeHtml(result.recommendation.reasoning_summary || "Settings validated.")}<br>
      <b>Applied:</b> ${escapeHtml(applied.join(", ") || "none")}<br>
      ${skipped.length ? `<b>Skipped:</b> ${escapeHtml(skipped.join(" | "))}<br>` : ""}
      ${(result.recommendation.warnings || []).length ? `<b>Warnings:</b> ${escapeHtml(result.recommendation.warnings.join(" | "))}` : ""}`;
    panel.hidden = false;
  } catch (error) {
    panel.className = "result-panel error";
    panel.textContent = formatError(error);
    panel.hidden = false;
  }
}

// ---------- Double exposure ----------

function updateDoubleUI(workflow) {
  const active = Boolean(workflow?.active);
  const hasOverlay = active && Boolean(workflow?.overlay);
  $("#double-first").disabled = active;
  $("#double-second").disabled = !active;
  $("#double-cancel").disabled = !active;
  $("#double-status").textContent = active ? "Align second frame" : (workflow?.composite ? "Composite ready" : "Ready");
  $("#double-preview-shell").hidden = !hasOverlay;

  if (hasOverlay) {
    if (state.doubleOverlayName !== workflow.overlay) {
      state.doubleOverlayName = workflow.overlay;
      $("#double-overlay-frame").src = `/api/double-exposure/overlay?t=${Date.now()}`;
    }
    startFramePolling();
  } else {
    state.doubleOverlayName = null;
    $("#double-overlay-frame").removeAttribute("src");
    $("#double-live-frame").removeAttribute("src");
  }
  if (workflow?.composite) showDoubleResult(workflow);
}

async function captureDoubleFirst() {
  const button = $("#double-first");
  try {
    const result = await runAction("double-first", button, "Capturing first double-exposure frame…", () => api("/api/double-exposure/first", { method: "POST" }), "First frame captured");
    state.status = state.status || {};
    state.status.double_exposure = result;
    updateDoubleUI(result);
    $("#double-result").hidden = true;
    await loadGallery();
  } catch (_) {}
}

async function captureDoubleSecond() {
  const button = $("#double-second");
  const mode = $("#double-mode").value;
  try {
    const result = await runAction("double-second", button, "Capturing second frame and creating composite…", () => api("/api/double-exposure/complete", {
      method: "POST",
      body: JSON.stringify({ mode }),
    }), "Double exposure created");
    state.status = state.status || {};
    state.status.double_exposure = result;
    updateDoubleUI(result);
    showDoubleResult(result);
    await loadGallery();
  } catch (_) {}
}

function showDoubleResult(result) {
  const panel = $("#double-result");
  if (!result?.composite) return;
  panel.className = "result-panel";
  panel.innerHTML = `<strong>Composite created:</strong> ${escapeHtml(result.composite)}<br><span>Blend: ${escapeHtml(result.mode || "screen")}. Both source originals remain on the camera SD card.</span>`;
  panel.hidden = false;
}

async function cancelDouble() {
  const button = $("#double-cancel");
  try {
    const result = await runAction("double-cancel", button, "Cancelling double-exposure workflow…", () => api("/api/double-exposure/cancel", { method: "POST" }), "Workflow cancelled");
    state.status = state.status || {};
    state.status.double_exposure = result;
    updateDoubleUI(result);
    $("#double-result").hidden = true;
  } catch (_) {}
}

// ---------- Intervalometer / gallery ----------

async function startInterval() {
  const payload = {
    interval_seconds: Number($("#interval-seconds").value),
    shots: Number($("#interval-shots").value),
    start_delay_seconds: Number($("#interval-delay").value),
    backup_to_pi: $("#interval-backup").checked,
  };
  try {
    await runAction("interval-start", $("#interval-start"), "Starting intervalometer…", () => api("/api/intervalometer/start", {
      method: "POST",
      body: JSON.stringify(payload),
    }), "Intervalometer started");
    await loadStatus();
  } catch (_) {}
}

async function stopInterval() {
  try {
    await runAction("interval-stop", $("#interval-stop"), "Stopping intervalometer…", () => api("/api/intervalometer/stop", { method: "POST" }), "Intervalometer stopped");
    await loadStatus();
  } catch (_) {}
}

function updateIntervalUI(sequence) {
  const active = Boolean(sequence?.active);
  $("#interval-progress").textContent = active ? `${sequence.completed_shots}/${sequence.requested_shots}` : (sequence?.last_error ? "Error" : "Idle");
  $("#interval-start").disabled = active;
  $("#interval-stop").disabled = !active;
}

async function loadGallery() {
  try {
    const files = (await api("/api/captures")).captures;
    const gallery = $("#gallery");
    gallery.replaceChildren();
    gallery.classList.toggle("empty-state", !files.length);
    if (!files.length) {
      gallery.textContent = "No Pi backups yet.";
      return;
    }
    files.forEach((file) => {
      const item = document.createElement("div");
      item.className = "gallery-item";
      item.innerHTML = `<div><strong>${escapeHtml(file.name)}</strong><span>${formatBytes(file.size)} · ${new Date(file.modified * 1000).toLocaleString()}</span></div><button class="button ghost compact" type="button">Download</button>`;
      item.querySelector("button").addEventListener("click", () => downloadCapture(file.name));
      gallery.append(item);
    });
  } catch (error) { toast(formatError(error), true); }
}

async function downloadCapture(name) {
  try {
    const response = await api(`/api/captures/${encodeURIComponent(name)}`);
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { toast(formatError(error), true); }
}

async function releaseCamera() {
  try {
    await runAction("release", $("#release-camera"), "Stopping camera jobs and releasing USB…", () => api("/api/release-camera", { method: "POST" }), "Camera released safely");
    stopFramePolling();
    await loadStatus();
  } catch (_) {}
}

async function recoverCamera() {
  const button = $("#recover-camera");
  try {
    await runAction("recover-camera", button, "Stopping stale camera processes and releasing USB…", () => api("/api/system/recover-camera", { method: "POST" }), "Camera USB connection recovered");
    stopFramePolling();
    await new Promise((resolve) => setTimeout(resolve, 1200));
    await loadStatus();
    await loadControls(false, true);
    toast("Recovery finished. Try the camera action again.");
  } catch (_) {}
}

async function powerOffPi() {
  const confirmed = window.confirm("Power off the Raspberry Pi now? CameraLink will disconnect. Wait at least 30 seconds before removing battery power.");
  if (!confirmed) return;
  const button = $("#poweroff-pi");
  try {
    const result = await runAction("poweroff", button, "Releasing the camera and starting a clean shutdown…", () => api("/api/system/poweroff", { method: "POST" }), "Pi is shutting down");
    clearInterval(state.statusTimer);
    stopFramePolling();
    setActionBanner(result?.message || "Pi is shutting down — wait 30 seconds before removing power.", "success");
    toast("Shutdown started. The CameraLink Wi-Fi will disappear when the Pi turns off.");
    $$("button").forEach((item) => { item.disabled = true; });
  } catch (_) {}
}

async function runDiagnostics() {
  const button = $("#run-diagnostics");
  try {
    const result = await runAction("diagnostics", button, "Reading camera diagnostics…", () => api("/api/diagnostics"), "Diagnostics complete");
    $("#diagnostics").textContent = JSON.stringify(result, null, 2);
  } catch (error) {
    $("#diagnostics").textContent = formatError(error);
  }
}

async function loadConfigPaths() {
  try {
    state.configPaths = (await api("/api/config/paths")).paths;
    renderConfigPaths();
  } catch (error) { toast(formatError(error), true); }
}

function renderConfigPaths() {
  const query = $("#config-search").value.trim().toLowerCase();
  const select = $("#config-path");
  select.replaceChildren();
  state.configPaths.filter((path) => !query || path.toLowerCase().includes(query)).forEach((path) => select.add(new Option(path, path)));
}

async function loadAdvancedConfig() {
  const path = $("#config-path").value;
  if (!path) return;
  try {
    const config = await api(`/api/config?path=${encodeURIComponent(path)}`);
    renderAdvancedEditor(config);
  } catch (error) { toast(formatError(error), true); }
}

function renderAdvancedEditor(config) {
  const editor = $("#advanced-editor");
  editor.classList.remove("empty-state");
  editor.replaceChildren();
  const label = document.createElement("label");
  label.className = "field full-field";
  label.innerHTML = `<span>${escapeHtml(config.label || config.path)} · ${escapeHtml(config.type)}${config.readonly ? " · read-only" : ""}</span>`;
  let input;
  if (config.choices?.length) {
    input = document.createElement("select");
    config.choices.forEach((choice) => input.add(new Option(choice, choice, false, choice === config.current)));
  } else {
    input = document.createElement("input");
    input.value = config.current;
    if (config.type === "RANGE") {
      input.type = "number";
      input.min = config.bottom ?? "";
      input.max = config.top ?? "";
      input.step = config.step ?? "any";
    }
  }
  input.disabled = config.readonly;
  label.append(input);
  editor.append(label);
  if (!config.readonly) {
    const button = document.createElement("button");
    button.className = "button secondary full-width";
    button.type = "button";
    button.textContent = "Apply Advanced Value";
    button.addEventListener("click", async () => {
      try {
        const updated = await runAction(`advanced-${config.path}`, button, `Applying ${config.label || config.path}…`, () => api("/api/config", {
          method: "POST",
          body: JSON.stringify({ path: config.path, value: input.value }),
        }), "Advanced value applied");
        input.value = updated.current;
      } catch (_) {}
    });
    editor.append(button);
  }
}

async function setupAuth() {
  const auth = await fetch("/api/auth/status", { cache: "no-store" }).then((response) => response.json());
  const needsPin = auth.required && !state.pin;
  if (needsPin) $("#pin-dialog").showModal();
  $("#pin-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const pin = $("#pin-input").value;
    try {
      const response = await fetch("/api/auth/unlock", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ pin }),
      });
      if (!response.ok) throw new Error((await response.json()).detail || "Incorrect PIN.");
      state.pin = pin;
      localStorage.setItem("cameralink_pin", pin);
      $("#pin-dialog").close();
      await bootstrapData();
    } catch (error) { toast(formatError(error), true); }
  });
  return !needsPin;
}

async function bootstrapData() {
  await Promise.all([loadStatus(), loadPresets()]);
  if (state.status?.camera.connected) await loadControls();
  clearInterval(state.statusTimer);
  state.statusTimer = setInterval(loadStatus, 1000);
}

function updateAwake(awake) {
  const seconds = Math.ceil(awake.remaining);
  $("#awake-time").textContent = seconds ? Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0") : "Off";
  $("#awake-start").textContent = seconds ? "Restart" : "Start";
  $("#awake-stop").disabled = !seconds;
  $("#awake-note").textContent = awake.error || "The Pi keeps the camera awake even if you close this page.";
}

async function setAwake(minutes) {
  try {
    updateAwake(await api("/api/awake", { method: "POST", body: JSON.stringify({ minutes }) }));
  } catch (error) {
    toast(formatError(error), true);
  }
}

function bindEvents() {
  $("#pull-near").addEventListener("click", event => pullFocus("near", event.currentTarget));
  $("#pull-far").addEventListener("click", event => pullFocus("far", event.currentTarget));
  $("#awake-form").addEventListener("submit", event => {
    event.preventDefault();
    setAwake($("#awake-minutes").valueAsNumber);
  });
  $("#awake-stop").addEventListener("click", () => setAwake(0));
  $("#refresh-controls").addEventListener("click", async () => {
    try {
      await runAction("refresh-controls", $("#refresh-controls"), "Refreshing camera controls…", () => loadControls(false, true), "Controls refreshed");
    } catch (_) {}
  });
  $("#capture").addEventListener("click", capturePhoto);
    $("#movie-toggle").addEventListener("click", toggleMovie);
  $("#live-toggle").addEventListener("click", toggleLiveView);
  $("#autofocus").addEventListener("click", autofocus);
  $("#focus-closest").addEventListener("click", event => focusLimit("near", event.currentTarget));
  $("#focus-furthest").addEventListener("click", event => focusLimit("far", event.currentTarget));
  $("#focus-near").addEventListener("click", () => manualFocus("near"));
  $("#focus-far").addEventListener("click", () => manualFocus("far"));
  $("#bulb-timed").addEventListener("click", startTimedBulb);
  $("#bulb-stop").addEventListener("click", () => stopBulb(true));
  $("#save-preset").addEventListener("click", openPresetDialog);
  $("#preset-form").addEventListener("submit", saveCurrentPreset);
  $("#ai-copy-prompt").addEventListener("click", () => loadAIPrompt(true));
  $("#ai-copy-image").addEventListener("click", shareReferenceImage);
  $("#ai-show-prompt").addEventListener("click", () => loadAIPrompt(false));
  $("#ai-apply").addEventListener("click", applyAIResponse);
  $("#double-first").addEventListener("click", captureDoubleFirst);
  $("#double-second").addEventListener("click", captureDoubleSecond);
  $("#double-cancel").addEventListener("click", cancelDouble);
  $("#overlay-opacity").addEventListener("input", (event) => {
    const value = Number(event.target.value);
    $("#double-overlay-frame").style.opacity = String(value / 100);
    $("#overlay-opacity-value").textContent = `${value}%`;
  });
  $("#interval-start").addEventListener("click", startInterval);
  $("#interval-stop").addEventListener("click", stopInterval);
  $("#refresh-gallery").addEventListener("click", loadGallery);
  $("#recover-camera").addEventListener("click", recoverCamera);
  $("#release-camera").addEventListener("click", releaseCamera);
  $("#poweroff-pi").addEventListener("click", powerOffPi);
  $("#run-diagnostics").addEventListener("click", runDiagnostics);
  $("#config-search").addEventListener("input", renderConfigPaths);
  $("#config-path").addEventListener("change", loadAdvancedConfig);
  initBulbHold();
}

function escapeHtml(value) {
  return String(value).replace(/[&<>'"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" }[character]));
}

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}

window.addEventListener("DOMContentLoaded", async () => {
  initPressedFeedback();
  initNavigation();
  bindEvents();
  const ready = await setupAuth();
  if (ready) await bootstrapData();
  if ("serviceWorker" in navigator && location.protocol === "https:") navigator.serviceWorker.register("/sw.js").catch(() => {});
});
