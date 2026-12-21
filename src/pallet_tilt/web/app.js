(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const GROUP_TITLES = {
    image_lighting: "Image & Lighting",
    color: "Color & White Balance",
    acquisition: "Acquisition & Trigger",
    camera_status: "Status Kamera",
  };
  const GROUP_NOTES = {
    image_lighting: "Exposure, gain, auto functions, gamma",
    color: "White balance, color adjustment, dan color matrix",
    acquisition: "Format, ukuran, ROI, dan trigger (read-only)",
    camera_status: "Status device dan suhu",
  };
  const VERDICT_CLASS = {
    OK: "ok",
    NG: "ng",
    NO_DETECTION: "no_detection",
    FAILSAFE: "failsafe",
  };

  const state = {
    page: "dashboard",
    ws: null,
    wsPending: false,
    wsReconnect: null,
    lastSeq: 0,
    stream: null,
    trend: [],
    status: null,
    settingsAvailable: false,
    settingsLoaded: false,
    settings: null,
    schema: {},
    values: {},
    mode: "live",
    generation: 0,
    activeProfile: null,
    profiles: {},
    edited: new Map(),
    applying: false,
    manualPending: false,
    pendingTimer: null,
    level: "default",
    captureBusy: false,
    profileBusy: false,
  };

  function setText(id, text) {
    const element = $(id);
    if (element) element.textContent = text;
  }

  function escapeHtml(value) {
    return String(value === null || value === undefined ? "" : value)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  async function readJson(response) {
    try {
      return await response.json();
    } catch (error) {
      return {};
    }
  }

  async function api(path, options = {}) {
    const response = await fetch(path, options);
    const data = await readJson(response);
    if (!response.ok) {
      const error = new Error(data.error || `HTTP ${response.status}`);
      error.status = response.status;
      error.data = data;
      throw error;
    }
    return data;
  }

  function tickClock() {
    const now = new Date();
    const dateText = now.toLocaleDateString("id-ID", {
      weekday: "short",
      day: "2-digit",
      month: "short",
      year: "numeric",
    });
    const timeText = now.toLocaleTimeString("id-ID", { hour12: false });
    setText("clock-date", dateText);
    setText("clock-zone", `WIB · ${timeText}`);
  }

  function showPage(page) {
    state.page = page;
    document.querySelectorAll(".page").forEach((section) => {
      section.classList.toggle("active", section.id === page);
    });
    document.querySelectorAll(".nav-btn").forEach((button) => {
      button.classList.toggle("active", button.dataset.page === page);
    });
    if (page === "logs") refreshEvents();
    if (page === "settings") {
      if (!state.settingsLoaded) loadSettings();
      else refreshProfiles();
    }
    if (page === "dashboard") {
      refreshStatus();
      refreshEvents();
    }
  }

  function connectWs() {
    const protocol = window.location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${protocol}://${window.location.host}/ws`);
    ws.binaryType = "arraybuffer";
    state.ws = ws;
    ws.onopen = () => {
      state.wsPending = false;
    };
    ws.onmessage = (event) => {
      state.wsPending = false;
      if (!(event.data instanceof ArrayBuffer) || event.data.byteLength <= 16) return;
      const view = new DataView(event.data);
      const seq = Number(view.getBigUint64(0, false));
      if (!seq || seq === state.lastSeq) return;
      const bytes = new Uint8Array(event.data, 16);
      const blob = new Blob([bytes], { type: "image/jpeg" });
      renderFrame(blob).then(() => {
        state.lastSeq = seq;
        setText("settings-preview-seq", `seq ${seq}`);
        setText("settings-cam-tag", `CAM · ${seq}`);
        setText("cam-tag", `CAM · ${seq}`);
      }).catch(() => {});
    };
    ws.onerror = () => {
      state.wsPending = false;
    };
    ws.onclose = () => {
      state.wsPending = false;
      if (state.ws === ws) {
        clearTimeout(state.wsReconnect);
        state.wsReconnect = setTimeout(connectWs, 1000);
      }
    };
  }

  function ensureStream() {
    if (state.stream) return;
    const canvas = $("frame-buffer");
    if (!canvas || typeof canvas.captureStream !== "function") return;
    try {
      state.stream = canvas.captureStream(15);
    } catch (error) {
      return;
    }
    [$("stream"), $("settings-stream")].forEach((video) => {
      if (!video) return;
      video.srcObject = state.stream;
      const playResult = video.play();
      if (playResult && typeof playResult.catch === "function") playResult.catch(() => {});
    });
  }

  function drawBitmap(bitmap) {
    const canvas = $("frame-buffer");
    if (!canvas) return;
    const context = canvas.getContext("2d");
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  }

  function renderFrame(blob) {
    return new Promise((resolve, reject) => {
      if (typeof window.createImageBitmap === "function") {
        window.createImageBitmap(blob).then((bitmap) => {
          drawBitmap(bitmap);
          if (typeof bitmap.close === "function") bitmap.close();
          ensureStream();
          ["feed-placeholder", "settings-preview-placeholder"].forEach((id) => {
            const placeholder = $(id);
            if (placeholder) placeholder.classList.add("hidden");
          });
          resolve();
        }).catch(reject);
        return;
      }
      const image = new Image();
      const url = URL.createObjectURL(blob);
      image.onload = () => {
        drawBitmap(image);
        URL.revokeObjectURL(url);
        ensureStream();
        resolve();
      };
      image.onerror = () => {
        URL.revokeObjectURL(url);
        reject(new Error("frame decode failed"));
      };
      image.src = url;
    });
  }

  function requestFrames() {
    if (document.visibilityState !== "visible") return;
    if (state.page !== "dashboard" && state.page !== "settings") return;
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN || state.wsPending) return;
    state.wsPending = true;
    state.ws.send(new Uint8Array([0x6e]));
  }

  function formatNumber(value, digits = 2) {
    if (value === null || value === undefined || Number.isNaN(Number(value))) return "--";
    return Number(value).toFixed(digits);
  }

  function setClasses(element, classes, active) {
    if (!element) return;
    classes.forEach((name) => element.classList.toggle(name, name === active));
  }

  async function refreshStatus() {
    let data;
    try {
      data = await api("/status");
    } catch (error) {
      setText("online-label", "System Offline");
      setText("online-detail", error.message);
      $("system-online")?.classList.add("offline");
      return;
    }
    state.status = data;
    const online = Boolean(data.rt_alive && data.camera_connected);
    $("system-online")?.classList.toggle("offline", !online);
    setText("online-label", online ? "System Online" : "System Degraded");
    setText("online-detail", online ? "Real-Time Monitoring" : `State: ${data.state || "NO_DATA"}`);
    setText("sys-state", data.state || "--");
    setText("sys-camera", data.camera_connected ? "Connected" : "Disconnected");
    $("sys-camera")?.classList.toggle("ok", Boolean(data.camera_connected));
    $("sys-camera")?.classList.toggle("bad", !data.camera_connected);
    setText("sys-processing", data.rt_alive ? (data.rt_state || "RUNNING") : "OFFLINE");
    $("sys-processing")?.classList.toggle("ok", Boolean(data.rt_alive));
    $("sys-processing")?.classList.toggle("bad", !data.rt_alive);
    setText("sys-fps", `${formatNumber(data.fps, 1)} FPS`);
    setText("feed-meta", `${formatNumber(data.fps, 1)} FPS`);
    setText("sys-latency", data.latency_ms === null || data.latency_ms === undefined ? "--" : `${formatNumber(data.latency_ms, 1)} ms`);
    setText("sys-age", data.age_ms === null || data.age_ms === undefined ? "--" : `${formatNumber(data.age_ms, 0)} ms`);

    const result = data.result || "NO_DATA";
    const statusClass = VERDICT_CLASS[result] || "";
    const card = $("status-card");
    if (card) {
      card.className = "status-card";
      if (statusClass) card.classList.add(statusClass);
    }
    const ring = $("verdict-ring");
    if (ring) {
      ring.textContent = result === "OK" ? "✓" : result === "NG" ? "✕" : result === "NO_DETECTION" ? "!" : result === "FAILSAFE" ? "⚠" : "?";
    }
    setText("verdict-label", result === "NO_DATA" ? "NO DATA" : result);
    setText("verdict-sub", result === "OK" ? "Pallet dalam batas" : result === "NG" ? "Pallet di luar batas" : result === "NO_DETECTION" ? "Pallet tidak terdeteksi" : result === "FAILSAFE" ? "Sistem failsafe" : "Menunggu keputusan RT");

    const thresholds = data.thresholds || {};
    const maxTilt = Number(thresholds.max_tilt_deg);
    const maxOffset = Number(thresholds.max_offset_px);
    const tilt = data.tilt_deg;
    const offset = Array.isArray(data.offset_px) ? data.offset_px : null;
    setText("metric-tilt", tilt === null || tilt === undefined ? "--" : `${formatNumber(tilt, 2)}°`);
    setText("limit-tilt", Number.isFinite(maxTilt) ? `● ≤ ${formatNumber(maxTilt, 2)}°` : "● --");
    if ($("limit-tilt")) $("limit-tilt").classList.toggle("bad", tilt !== null && tilt !== undefined && Number.isFinite(maxTilt) && Math.abs(Number(tilt)) > maxTilt);

    const offsetX = offset ? offset[0] : null;
    const offsetY = offset ? offset[1] : null;
    setText("metric-offset-x", offsetX === null ? "--" : `${formatNumber(offsetX, 1)} px`);
    setText("metric-offset-y", offsetY === null ? "--" : `${formatNumber(offsetY, 1)} px`);
    setText("limit-offset", Number.isFinite(maxOffset) ? `● ≤ ${formatNumber(maxOffset, 1)} px` : "● --");
    setText("limit-offset-y", Number.isFinite(maxOffset) ? `● ≤ ${formatNumber(maxOffset, 1)} px` : "● --");
    const offsetBad = offset ? (Number.isFinite(maxOffset) && (Math.abs(Number(offset[0])) > maxOffset || Math.abs(Number(offset[1])) > maxOffset)) : false;
    if ($("limit-offset")) $("limit-offset").classList.toggle("bad", offsetBad);
    if ($("limit-offset-y")) $("limit-offset-y").classList.toggle("bad", offsetBad);
    setText("angle-tag", tilt === null || tilt === undefined ? "TILT --" : `TILT ${formatNumber(tilt, 2)}°`);

    if (tilt !== null && tilt !== undefined && offset) {
      state.trend.push({ tilt: Number(tilt), x: Number(offset[0]), y: Number(offset[1]) });
      if (state.trend.length > 300) state.trend.shift();
      drawTrend();
    }
  }

  function drawTrend() {
    const canvas = $("trend-chart");
    if (!canvas) return;
    const width = Math.max(220, canvas.clientWidth || 320);
    const height = 140;
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const context = canvas.getContext("2d");
    context.clearRect(0, 0, width, height);
    context.fillStyle = "#0a131d";
    context.fillRect(0, 0, width, height);
    context.strokeStyle = "#1b2b3a";
    context.lineWidth = 1;
    for (let i = 0; i <= 4; i += 1) {
      const y = 14 + i * ((height - 28) / 4);
      context.beginPath();
      context.moveTo(8, y);
      context.lineTo(width - 8, y);
      context.stroke();
    }
    const samples = state.trend;
    if (samples.length < 2) {
      context.fillStyle = "#738596";
      context.font = "11px system-ui, sans-serif";
      context.fillText("Menunggu data tren...", 14, height / 2);
      return;
    }
    const values = samples.flatMap((sample) => [sample.tilt, sample.x, sample.y]).map((value) => Math.abs(value));
    const scale = Math.max(1, ...values) * 1.15;
    const plot = (key, color) => {
      context.beginPath();
      context.strokeStyle = color;
      context.lineWidth = 1.5;
      const step = (width - 16) / Math.max(1, samples.length - 1);
      samples.forEach((sample, index) => {
        const x = 8 + index * step;
        const y = height / 2 - (sample[key] / scale) * ((height - 28) / 2);
        if (index === 0) context.moveTo(x, y);
        else context.lineTo(x, y);
      });
      context.stroke();
    };
    plot("tilt", "#ffd21e");
    plot("x", "#38a5ff");
    plot("y", "#e94b55");
  }

  function formatTime(value) {
    if (value === null || value === undefined) return "--:--:--";
    let date;
    if (typeof value === "number") {
      date = new Date(value > 1e14 ? value / 1e6 : value * 1000);
    } else {
      date = new Date(value);
    }
    if (Number.isNaN(date.getTime())) return String(value).slice(0, 19);
    return date.toLocaleTimeString("id-ID", { hour12: false });
  }

  function normalizeEvent(record) {
    const numericVerdict = { 0: "OK", 1: "NG", 2: "NO_DETECTION", 3: "FAILSAFE" };
    let result = record.result || record.verdict_name || record.verdict || "UNKNOWN";
    if (typeof result === "number") result = numericVerdict[result] || String(result);
    const offset = Array.isArray(record.offset_px) ? record.offset_px : null;
    const offsetX = offset ? offset[0] : record.offset_x_px;
    const offsetY = offset ? offset[1] : record.offset_y_px;
    const tilt = record.tilt_deg;
    const timestamp = record.timestamp || record.ts_wall || record.ts_iso || record.ts_decision_ns || record.ts_ns || record.seq;
    const reason = record.reason_text || record.reason || record.message || record.state_name || "";
    return {
      result: String(result),
      tilt: tilt === null || tilt === undefined ? "--" : `${formatNumber(tilt, 2)}°`,
      offsetX: offsetX === null || offsetX === undefined ? "--" : `${formatNumber(offsetX, 1)} px`,
      offsetY: offsetY === null || offsetY === undefined ? "--" : `${formatNumber(offsetY, 1)} px`,
      time: formatTime(timestamp),
      reason: String(reason),
      state: String(record.state_name || record.state || "--"),
    };
  }

  function badgeHtml(result) {
    const normalized = String(result);
    const cls = VERDICT_CLASS[normalized] || "";
    return `<span class="badge ${cls}">${escapeHtml(normalized)}</span>`;
  }

  async function refreshEvents() {
    let payload;
    try {
      payload = await api("/api/events?limit=100");
    } catch (error) {
      return;
    }
    const events = (payload.events || []).map(normalizeEvent);
    const recent = events.slice(-4).reverse();
    const recentElement = $("recent-events");
    if (recentElement) {
      if (!recent.length) {
        recentElement.innerHTML = '<div class="empty-row">Belum ada event.</div>';
      } else {
        recentElement.innerHTML = recent.map((event) => `
          <div class="event-item">
            <span class="event-time">${escapeHtml(event.time)}</span>
            <div class="event-copy">
              <strong>${badgeHtml(event.result)} Tilt ${escapeHtml(event.tilt)}</strong>
              <small>${escapeHtml(event.reason || `Offset X ${event.offsetX} · Y ${event.offsetY}`)}</small>
            </div>
          </div>`).join("");
      }
    }
    const logsBody = $("logs-body");
    if (logsBody) {
      if (!events.length) {
        logsBody.innerHTML = '<tr><td colspan="7" class="empty-row">Belum ada log.</td></tr>';
      } else {
        logsBody.innerHTML = events.slice().reverse().map((event) => `
          <tr>
            <td>${escapeHtml(event.time)}</td>
            <td>${badgeHtml(event.result)}</td>
            <td>${escapeHtml(event.tilt)}</td>
            <td>${escapeHtml(event.offsetX)}</td>
            <td>${escapeHtml(event.offsetY)}</td>
            <td class="reason">${escapeHtml(event.reason || "--")}</td>
            <td>${escapeHtml(event.state)}</td>
          </tr>`).join("");
      }
    }
    setText("logs-meta", `${events.length} event ditampilkan`);
  }

  function setSettingsState(message, kind) {
    const element = $("settings-state");
    if (!element) return;
    element.textContent = message;
    element.className = `settings-state ${kind || ""}`.trim();
  }

  function showResync(show) {
    const button = $("settings-resync-btn");
    if (button) button.hidden = !show;
  }

  function updateSettingsButtons() {
    const modeButton = $("mode-btn");
    const live = state.mode === "live";
    if (modeButton) {
      modeButton.textContent = live ? "Mode: Live" : "Mode: Tuning";
      modeButton.classList.toggle("tuning", !live);
      modeButton.disabled = state.applying || !state.settingsAvailable;
    }
    const saveButton = $("profile-save-btn");
    const loadButton = $("profile-load-btn");
    const revertButton = $("profile-revert-btn");
    const defaultButton = $("profile-default-btn");
    if (saveButton) saveButton.disabled = state.applying || state.profileBusy || !state.settingsAvailable || !live;
    if (loadButton) loadButton.disabled = state.applying || state.profileBusy || !state.settingsAvailable || !live || !$("profile-select")?.options.length;
    if (revertButton) revertButton.disabled = state.applying || state.profileBusy || !state.settingsAvailable || !live;
    if (defaultButton) defaultButton.disabled = state.applying || state.profileBusy || !state.settingsAvailable || !live;
    const applyButton = $("advanced-apply-btn");
    if (applyButton) applyButton.hidden = !state.manualPending || state.applying;
    const autoButton = $("auto-calibration-btn");
    if (autoButton) {
      autoButton.hidden = live;
      autoButton.disabled = state.applying || state.profileBusy || !state.settingsAvailable;
    }
    const levelButtons = document.querySelectorAll(".level-btn");
    levelButtons.forEach((button) => button.classList.toggle("active", button.dataset.level === state.level));
  }

  function scheduleApply() {
    clearTimeout(state.pendingTimer);
    state.pendingTimer = setTimeout(() => {
      state.pendingTimer = null;
      applyEdited();
    }, 220);
  }

  function waitForFrameAfter(seqBefore, timeoutMs) {
    if (!seqBefore) return Promise.resolve(null);
    const started = performance.now();
    return new Promise((resolve) => {
      const check = () => {
        if (state.lastSeq > seqBefore) {
          resolve(state.lastSeq);
          return;
        }
        if (performance.now() - started >= timeoutMs) {
          resolve(null);
          return;
        }
        setTimeout(check, 50);
      };
      check();
    });
  }

  async function postApply(changes) {
    const response = await fetch("/api/settings/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ changes }),
    });
    const data = await readJson(response);
    if (!response.ok) {
      const error = new Error(data.error || `HTTP ${response.status}`);
      error.status = response.status;
      error.data = data;
      throw error;
    }
    return data;
  }

  async function applyEdited() {
    if (state.applying || !state.edited.size) return;
    clearTimeout(state.pendingTimer);
    state.pendingTimer = null;
    const changes = Array.from(state.edited.values());
    const seqBefore = state.lastSeq;
    state.applying = true;
    state.manualPending = false;
    showResync(false);
    setSettingsState("Applying...", "busy");
    updateSettingsButtons();
    let lastPayload = null;
    try {
      for (let offset = 0; offset < changes.length; offset += 4) {
        const chunk = changes.slice(offset, offset + 4);
        const payload = await postApply(chunk);
        lastPayload = payload;
        if (payload.values) state.values = payload.values;
        chunk.forEach((change) => state.edited.delete(`${change.key}|${change.selector}`));
      }
      state.applying = false;
      const newSeq = await waitForFrameAfter(seqBefore, 1000);
      setSettingsState(newSeq ? `Applied · frame seq ${newSeq}` : "Applied · menunggu frame baru", "ok");
      renderSettings();
      refreshProfiles();
    } catch (error) {
      state.applying = false;
      state.manualPending = state.edited.size > 0;
      const message = error.status === 504 ? "Apply timeout — RT belum mengonfirmasi. Gunakan Resync." : `Apply gagal: ${error.message}`;
      setSettingsState(message, "error");
      showResync(true);
    }
    updateSettingsButtons();
  }

  function controlValue(key, selector, fallback) {
    if (state.values[key] && Object.prototype.hasOwnProperty.call(state.values[key], selector)) {
      return state.values[key][selector];
    }
    return fallback;
  }

  function riskBadge(spec) {
    if (spec.risk === "structural") return '<span class="risk read-only">READ-ONLY</span>';
    if (spec.risk === "read_only") return '<span class="risk read-only">READ-ONLY</span>';
    if (spec.risk === "tuning_only") return '<span class="risk tuning">TUNING ONLY</span>';
    return '<span class="risk">LIVE-SAFE</span>';
  }

  function controlHint(spec, disabled) {
    if (!disabled) return "";
    if (spec.risk === "structural" || spec.risk === "read_only") return "Read-only di v1";
    if (spec.risk === "tuning_only" && state.mode === "live") return "Production lock · aktifkan Mode Tuning";
    return "Disabled";
  }

  function onControlChange(key, selector, value, spec) {
    state.values[key] = state.values[key] || {};
    state.values[key][selector] = value;
    state.edited.set(`${key}|${selector}`, { key, selector, value });
    const auto = spec.risk === "live_safe" && spec.level === "default" && state.mode === "live";
    if (auto) {
      scheduleApply();
    } else {
      state.manualPending = true;
      setSettingsState("Perubahan siap diterapkan. Tekan Apply perubahan.", "");
      updateSettingsButtons();
    }
  }

  function makeControlInput(spec, key, selector, disabled, current) {
    const inputWrap = document.createElement("div");
    inputWrap.className = "control-input";
    if (spec.kind === 3) {
      const select = document.createElement("select");
      select.dataset.key = key;
      select.dataset.selector = selector;
      [["false", "Off"], ["true", "On"]].forEach(([value, label]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        select.appendChild(option);
      });
      select.value = current ? "true" : "false";
      select.disabled = disabled;
      select.addEventListener("change", () => {
        onControlChange(key, selector, select.value === "true", spec);
      });
      inputWrap.appendChild(select);
      return inputWrap;
    }
    if (spec.kind === 4) {
      const select = document.createElement("select");
      select.dataset.key = key;
      select.dataset.selector = selector;
      (spec.enum || []).forEach((optionValue) => {
        const option = document.createElement("option");
        option.value = String(optionValue);
        option.textContent = String(optionValue);
        select.appendChild(option);
      });
      select.value = String(current);
      select.disabled = disabled;
      select.addEventListener("change", () => {
        onControlChange(key, selector, select.value, spec);
      });
      inputWrap.appendChild(select);
      return inputWrap;
    }
    const numeric = Number(current);
    const value = Number.isFinite(numeric) ? numeric : Number(spec.default || 0);
    const min = Number(spec.min);
    const max = Number(spec.max);
    const isFloat = spec.kind === 1;
    const step = Number(spec.increment) > 0 ? Number(spec.increment) : isFloat ? 0.01 : 1;
    const range = document.createElement("input");
    range.type = "range";
    range.min = String(min);
    range.max = String(max);
    range.step = String(step);
    range.value = String(value);
    range.disabled = disabled;
    const number = document.createElement("input");
    number.type = "number";
    number.min = String(min);
    number.max = String(max);
    number.step = String(step);
    number.value = isFloat ? String(Number(value.toFixed(4))) : String(Math.round(value));
    number.disabled = disabled;
    const emit = (raw) => {
      const parsed = isFloat ? Number(raw) : parseInt(raw, 10);
      if (!Number.isFinite(parsed)) return;
      onControlChange(key, selector, parsed, spec);
    };
    range.addEventListener("input", () => {
      number.value = range.value;
      emit(range.value);
    });
    number.addEventListener("change", () => {
      if (number.value === "") return;
      range.value = number.value;
      emit(number.value);
    });
    inputWrap.appendChild(range);
    inputWrap.appendChild(number);
    return inputWrap;
  }

  function renderSettings() {
    const groupsElement = $("settings-groups");
    if (!groupsElement) return;
    if (!state.settingsAvailable) {
      groupsElement.innerHTML = '<div class="settings-group"><div class="settings-group-body empty-row">Settings read-only: RT atau mailbox settings tidak tersedia.</div></div>';
      return;
    }
    groupsElement.innerHTML = "";
    const fields = Object.values(state.schema || {}).sort((a, b) => Number(a.field_id) - Number(b.field_id));
    const groups = [];
    fields.forEach((spec) => {
      if (spec.level !== state.level) return;
      if (!groups.includes(spec.group)) groups.push(spec.group);
    });
    if (!groups.length) {
      groupsElement.innerHTML = '<div class="settings-group"><div class="settings-group-body empty-row">Tidak ada kontrol pada level ini.</div></div>';
      return;
    }
    groups.forEach((groupId) => {
      const groupFields = fields.filter((spec) => spec.group === groupId && spec.level === state.level);
      const group = document.createElement("section");
      group.className = "settings-group";
      group.dataset.group = groupId;
      const heading = document.createElement("div");
      heading.className = "settings-group-head";
      heading.innerHTML = `<h3>${escapeHtml(GROUP_TITLES[groupId] || groupId)}</h3><span>${escapeHtml(GROUP_NOTES[groupId] || "Camera parameters")}</span>`;
      group.appendChild(heading);
      groupFields.forEach((spec) => {
        const selectors = Array.isArray(spec.selectors) && spec.selectors.length ? spec.selectors : ["none"];
        selectors.forEach((selector) => {
          const row = document.createElement("div");
          row.className = "control-row";
          row.dataset.key = spec.key;
          row.dataset.selector = selector;
          if (selectors.length > 1) row.classList.add("is-selector");
          const readOnly = spec.risk === "structural" || spec.risk === "read_only";
          const tuningLocked = spec.risk === "tuning_only" && state.mode === "live";
          const disabled = readOnly || tuningLocked || !state.settingsAvailable;
          const current = controlValue(spec.key, selector, spec.default);
          const label = document.createElement("div");
          label.className = "control-label";
          const labelText = selectors.length > 1 ? `${spec.node} · ${selector}` : spec.node;
          label.innerHTML = `<label>${escapeHtml(labelText)}</label><small>${escapeHtml(spec.key)}${spec.unit ? ` (${escapeHtml(spec.unit)})` : ""}</small>`;
          const hint = controlHint(spec, disabled);
          if (hint) {
            const small = document.createElement("small");
            small.className = "control-disabled-reason";
            small.textContent = hint;
            label.appendChild(small);
          }
          const input = makeControlInput(spec, spec.key, selector, disabled, current);
          const valueBox = document.createElement("div");
          valueBox.className = "control-value";
          const displayValue = spec.kind === 3 ? (current ? "On" : "Off") : String(current);
          valueBox.innerHTML = `<span class="value-text">${escapeHtml(displayValue)}</span>${riskBadge(spec)}`;
          const updateDisplay = () => {
            if (spec.kind === 3) valueBox.querySelector(".value-text").textContent = state.values[spec.key]?.[selector] ? "On" : "Off";
            else if (spec.kind === 4) valueBox.querySelector(".value-text").textContent = String(controlValue(spec.key, selector, spec.default));
            else valueBox.querySelector(".value-text").textContent = String(controlValue(spec.key, selector, spec.default));
          };
          const originalChange = input.querySelector("select, input");
          if (originalChange) {
            originalChange.addEventListener("input", updateDisplay);
            originalChange.addEventListener("change", updateDisplay);
          }
          row.appendChild(label);
          row.appendChild(input);
          row.appendChild(valueBox);
          group.appendChild(row);
        });
      });
      groupsElement.appendChild(group);
    });
  }

  async function loadSettings() {
    let response;
    try {
      response = await fetch("/api/settings");
    } catch (error) {
      state.settingsAvailable = false;
      state.settingsLoaded = true;
      const banner = $("settings-readonly-banner");
      if (banner) banner.hidden = false;
      setSettingsState(`Settings tidak tersedia: ${error.message}`, "error");
      renderSettings();
      updateSettingsButtons();
      return;
    }
    const data = await readJson(response);
    state.settingsLoaded = true;
    if (!response.ok) {
      state.settingsAvailable = false;
      state.settings = null;
      state.schema = {};
      state.values = {};
      state.edited.clear();
      state.manualPending = false;
      const banner = $("settings-readonly-banner");
      if (banner) banner.hidden = false;
      setSettingsState(response.status === 503 ? "RT settings belum siap; kontrol read-only." : (data.error || `HTTP ${response.status}`), "error");
      renderSettings();
      updateSettingsButtons();
      return;
    }
    state.settingsAvailable = true;
    state.settings = data;
    state.schema = data.schema || {};
    state.values = data.values || {};
    state.mode = data.mode || "live";
    state.generation = data.generation || 0;
    state.activeProfile = data.active_profile || null;
    state.edited.clear();
    state.manualPending = false;
    const banner = $("settings-readonly-banner");
    if (banner) banner.hidden = true;
    const tuningBanner = $("tuning-banner");
    if (tuningBanner) tuningBanner.hidden = state.mode !== "tuning";
    const activeLabel = state.activeProfile
      ? `${state.activeProfile.profile_id} · rev ${state.activeProfile.revision} · ${String(state.activeProfile.sha256 || "").slice(0, 8)}`
      : "Belum ada profil aktif";
    setText("active-profile-label", activeLabel);
    setSettingsState(`Sinkron · generation ${state.generation} · seq ${data.snapshot_seq ?? "--"}`, "ok");
    renderSettings();
    updateSettingsButtons();
    refreshProfiles();
  }

  function populateProfileSelect() {
    const select = $("profile-select");
    if (!select) return;
    const previous = select.value;
    select.innerHTML = "";
    Object.keys(state.profiles || {}).sort().forEach((profileId) => {
      (state.profiles[profileId] || []).forEach((revision) => {
        const option = document.createElement("option");
        option.value = `${profileId}:${revision}`;
        option.dataset.profile = profileId;
        option.dataset.revision = String(revision);
        option.textContent = `${profileId} · rev ${revision}`;
        select.appendChild(option);
      });
    });
    if (previous && Array.from(select.options).some((option) => option.value === previous)) {
      select.value = previous;
    }
  }

  async function refreshProfiles() {
    try {
      const payload = await api("/api/profiles");
      state.profiles = payload.profiles || {};
      const active = payload.active || null;
      setText("active-profile-label", active ? `${active.profile_id} · rev ${active.revision} · ${String(active.sha256 || "").slice(0, 8)}` : "Belum ada profil aktif");
      populateProfileSelect();
      updateSettingsButtons();
    } catch (error) {
      setText("profile-msg", `Profil tidak tersedia: ${error.message}`);
    }
  }

  async function withProfileAction(action) {
    if (state.profileBusy) return;
    state.profileBusy = true;
    updateSettingsButtons();
    try {
      await action();
    } catch (error) {
      setText("profile-msg", error.message || "Aksi profil gagal.");
    } finally {
      state.profileBusy = false;
      updateSettingsButtons();
    }
  }

  async function saveProfile() {
    await withProfileAction(async () => {
      const profileId = ($("profile-id-input")?.value || "production").trim() || "production";
      setText("profile-msg", "Menyimpan profil...");
      const payload = await api("/api/profiles/save", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile_id: profileId }),
      });
      setText("profile-msg", `Profil tersimpan: ${payload.active.profile_id} rev ${payload.active.revision}`);
      state.activeProfile = payload.active;
      await loadSettings();
    });
  }

  async function loadProfile() {
    await withProfileAction(async () => {
      const select = $("profile-select");
      const option = select?.selectedOptions?.[0];
      if (!option) throw new Error("Pilih profil terlebih dahulu.");
      setText("profile-msg", "Memuat profil...");
      const payload = await api("/api/profiles/load", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile_id: option.dataset.profile, revision: Number(option.dataset.revision) }),
      });
      state.activeProfile = payload.active;
      setText("profile-msg", `Profil dimuat: ${payload.profile_id} rev ${payload.revision}`);
      await loadSettings();
    });
  }

  async function revertProfile() {
    await withProfileAction(async () => {
      if (!window.confirm("Pulihkan profil terakhir yang berhasil (last_good)?")) return;
      setText("profile-msg", "Memulihkan last_good...");
      const payload = await api("/api/profiles/revert", { method: "POST" });
      state.activeProfile = payload.active;
      setText("profile-msg", `last_good dipulihkan: ${payload.active.profile_id} rev ${payload.active.revision}`);
      await loadSettings();
    });
  }

  async function loadDefaultProfile() {
    await withProfileAction(async () => {
      if (!window.confirm("Muat profil default hasil setup 1:1 dengan view asli?")) return;
      setText("profile-msg", "Memuat profil default...");
      const payload = await api("/api/profiles/load", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile_id: "default" }),
      });
      state.activeProfile = payload.active;
      setText("profile-msg", `Default dimuat: ${payload.profile_id} rev ${payload.revision}`);
      await loadSettings();
    });
  }

  async function runAutoCalibration() {
    if (state.applying || state.profileBusy || !state.settingsAvailable || state.mode !== "tuning") return;
    if (!window.confirm("Run Auto Calibration now? Make sure the camera sees a stable scene/reference target.")) return;
    state.applying = true;
    state.manualPending = false;
    showResync(false);
    setSettingsState("Auto Calibration berjalan...", "busy");
    updateSettingsButtons();
    try {
      const payload = await api("/api/profiles/auto-calibrate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settle_s: 3 }),
      });
      if (payload.values) state.values = payload.values;
      state.applying = false;
      await loadSettings();
      refreshProfiles();
      setSettingsState("Auto Calibration selesai · nilai diterapkan sementara di Mode Tuning.", "ok");
      const saveDefault = window.confirm(
        "You used Auto Calibration. Do you want to save this to the default profile?"
      );
      if (saveDefault) {
        const saved = await api("/api/profiles/auto-calibrate", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ commit: true }),
        });
        state.activeProfile = saved.active;
        setText("profile-msg", `Default tersimpan: ${saved.active.profile_id} rev ${saved.active.revision}`);
        setSettingsState("Auto Calibration tersimpan ke default profile.", "ok");
        refreshProfiles();
      } else {
        setText("profile-msg", "Auto Calibration diterapkan untuk sesi Tuning ini saja (tidak disimpan).");
      }
    } catch (error) {
      state.applying = false;
      const message = error.status === 504 ? "Auto Calibration timeout — RT belum mengonfirmasi." : `Auto Calibration gagal: ${error.message}`;
      setSettingsState(message, "error");
      showResync(true);
    }
    updateSettingsButtons();
  }

  async function toggleMode() {
    if (state.applying) return;
    const nextMode = state.mode === "live" ? "tuning" : "live";
    if (nextMode === "tuning" && !window.confirm("Masuk mode Tuning? Perubahan auto function hanya berlaku untuk sesi ini dan tidak disimpan ke profil produksi.")) return;
    try {
      await api("/api/settings/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: nextMode }),
      });
      await loadSettings();
    } catch (error) {
      setSettingsState(`Mode gagal diubah: ${error.message}`, "error");
      showResync(true);
    }
  }

  async function capturePhoto() {
    if (state.captureBusy) return;
    state.captureBusy = true;
    const button = $("capture-btn");
    const message = $("capture-msg");
    if (button) button.disabled = true;
    if (message) message.textContent = "Mengambil foto...";
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 6000);
    try {
      const response = await fetch('/capture', { method: "POST", signal: controller.signal });
      const data = await readJson(response);
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
      if (message) {
        message.textContent = "Tersimpan: ";
        const link = document.createElement("a");
        link.href = data.url;
        link.textContent = data.filename;
        link.target = "_blank";
        link.rel = "noopener";
        message.appendChild(link);
      }
    } catch (error) {
      if (message) message.textContent = `Capture gagal: ${error.message}`;
    } finally {
      clearTimeout(timer);
      state.captureBusy = false;
      if (button) button.disabled = false;
    }
  }

  function bindEvents() {
    document.querySelectorAll(".nav-btn").forEach((button) => {
      button.addEventListener("click", () => showPage(button.dataset.page));
    });
    $("top-settings-btn")?.addEventListener("click", () => showPage("settings"));
    $("view-logs-btn")?.addEventListener("click", () => showPage("logs"));
    $("capture-btn")?.addEventListener("click", capturePhoto);
    $("mode-btn")?.addEventListener("click", toggleMode);
    $("auto-calibration-btn")?.addEventListener("click", runAutoCalibration);
    $("profile-save-btn")?.addEventListener("click", saveProfile);
    $("profile-load-btn")?.addEventListener("click", loadProfile);
    $("profile-revert-btn")?.addEventListener("click", revertProfile);
    $("profile-default-btn")?.addEventListener("click", loadDefaultProfile);
    document.querySelectorAll(".level-btn").forEach((button) => {
      button.addEventListener("click", () => {
        if (state.level === button.dataset.level) return;
        state.level = button.dataset.level;
        renderSettings();
        updateSettingsButtons();
      });
    });
    $("advanced-apply-btn")?.addEventListener("click", applyEdited);
    $("settings-revert-btn")?.addEventListener("click", () => {
      state.edited.clear();
      state.manualPending = false;
      state.pendingTimer && clearTimeout(state.pendingTimer);
      state.pendingTimer = null;
      showResync(false);
      loadSettings();
    });
    $("settings-resync-btn")?.addEventListener("click", () => {
      showResync(false);
      loadSettings();
    });
    window.addEventListener("resize", drawTrend);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        refreshStatus();
        refreshEvents();
      }
    });
  }

  function init() {
    bindEvents();
    tickClock();
    connectWs();
    setInterval(requestFrames, 66);
    refreshStatus();
    refreshEvents();
    setInterval(refreshStatus, 1000);
    setInterval(refreshEvents, 2000);
    setInterval(tickClock, 1000);
    drawTrend();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
