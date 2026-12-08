// Lovelace card: video, camera sound and push-to-talk on ONE WebRTC connection through HA (go2rtc).

import { createSignalling } from "./signalling.js";
import { NetvueSession } from "./session.js";
import { KEYBOARD, PressOwner } from "./press-owner.js";
import { translator } from "./i18n.js";
import "./netvue-camera-wall-card.js";
import "./netvue-camera-status-card.js";
import "./card-editors.js";

const HIDDEN_PAUSE_MS = 60000;
const ERROR_TOAST_MS = 4000;
const ENTITY_RE = /^camera\.[a-z0-9_]+$/;
const IDLE_PTT = { pressed: false, phase: "idle" };

const STYLE = `
:host { display: block; }
:host([css-fullscreen]) { position: fixed; inset: 0; z-index: 2147483647; width: 100vw; height: 100vh; height: 100dvh; }
ha-card { overflow: hidden; position: relative; }
.wrap { position: relative; container-type: inline-size; background: #000; line-height: 0; }
video { display: block; width: 100%; max-height: 80vh; background: #000; object-fit: contain; }
.wrap[data-fullscreen], :host([wall-active]) .wrap {
  width: 100vw; height: 100vh; height: 100dvh; display: flex; align-items: center; justify-content: center;
}
.wrap[data-fullscreen] video, :host([wall-active]) video {
  width: 100%; height: 100%; max-height: 100vh; max-height: 100dvh;
}
.overlay { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center;
  justify-content: center; gap: 12px; color: #fff; background: rgba(0,0,0,.55); line-height: 1.4; }
.overlay[hidden], .toast[hidden], button[hidden] { display: none; }
.bar { position: absolute; left: 0; right: 0; bottom: 0; display: flex; align-items: center; gap: 4px;
  padding: 8px; background: linear-gradient(transparent, rgba(0,0,0,.6)); line-height: 1.4; }
.status { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  color: #fff; font-size: 14px; }
button { font: inherit; color: #fff; background: rgba(0,0,0,.8); border: 1px solid rgba(255,255,255,.5);
  border-radius: 20px; padding: 8px 14px; cursor: pointer; min-height: 40px; }
.bar button {
  box-sizing: border-box; width: 44px; height: 44px; min-height: 44px; padding: 0; border: 0;
  border-radius: 50%; background: transparent; color: #fff; cursor: pointer;
  display: inline-flex; align-items: center; justify-content: center; flex: 0 0 44px; }
.bar button[hidden] { display: none; }
.bar button:hover, .bar button:focus-visible { background: rgba(0,0,0,.8); }
.volume-control { position: relative; z-index: 1; display: flex; align-items: center;
  flex: 0 0 auto; border-radius: 24px; }
.volume-control:hover, .volume-control:focus-within { background: rgba(0,0,0,.8); }
.volume-range { box-sizing: border-box; flex: 0 0 0; width: 0; height: 44px; min-width: 0;
  margin: 0; padding: 0; border-radius: 22px 0 0 22px; background: rgba(0,0,0,.8);
  opacity: 0; pointer-events: none; appearance: none; -webkit-appearance: none;
  transition: flex-basis .15s, width .15s, opacity .15s; }
.volume-control:hover .volume-range, .volume-control:focus-within .volume-range {
  flex-basis: 78px; width: 78px; padding: 0 6px; opacity: 1; pointer-events: auto;
}
@container (max-width: 334px) {
  .volume-control { flex: 0 0 44px; }
  .volume-range { position: absolute; right: 0; bottom: 44px; }
}
.volume-range::-webkit-slider-runnable-track { height: 4px; border-radius: 2px; background: #bbb; }
.volume-range::-moz-range-track { height: 4px; border-radius: 2px; background: #bbb; }
.volume-range::-webkit-slider-thumb { width: 12px; height: 12px; margin-top: -4px; border: 0;
  border-radius: 50%; background: #fff; appearance: none; -webkit-appearance: none; }
.volume-range::-moz-range-thumb { width: 12px; height: 12px; border: 0; border-radius: 50%; background: #fff; }
.volume-range:focus-visible { outline: 2px solid #fff; outline-offset: -2px; }
.bar .mute svg path:first-child { fill: currentColor; stroke: none; }
.bar button svg { width: 20px; height: 20px; fill: none; stroke: currentColor; stroke-width: 1.8;
  stroke-linecap: round; stroke-linejoin: round; }
.navigate { position: absolute; top: 50%; transform: translateY(-50%); z-index: 1;
  width: 44px; height: 44px; padding: 0; border-radius: 50%; font-size: 30px; line-height: 1; }
.previous { left: 8px; }
.next { right: 8px; }
button:focus-visible { outline: 3px solid var(--primary-color, #03a9f4); outline-offset: 2px; }
button[disabled] { color: rgba(255,255,255,.65); cursor: default; }
.ptt { touch-action: none; user-select: none; -webkit-user-select: none; -webkit-touch-callout: none; }
.bar .ptt[aria-pressed="true"] { background: var(--error-color, #db4437); }
.toast { position: absolute; left: 8px; right: 8px; top: 8px; padding: 8px 12px; border-radius: 8px;
  color: #fff; background: rgba(176,0,32,.9); line-height: 1.4; font-size: 14px; }
.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
`;

function el(tag, attrs = {}, parent) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    node.setAttribute(key, value);
  }
  if (parent) {
    parent.appendChild(node);
  }
  return node;
}

function setIcon(button, icon) {
  button.innerHTML = icon;
}

const ICONS = {
  mic: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M6.5 10.5v1a5.5 5.5 0 0 0 11 0v-1M12 17v4M8.5 21h7"/></svg>',
  muted: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 5 7 9H3v6h4l4 4z"/><path d="m16 9 5 6M21 9l-5 6"/></svg>',
  speaker: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 5 7 9H3v6h4l4 4z"/><path d="M15 9a5 5 0 0 1 0 6M18 6a9 9 0 0 1 0 12"/></svg>',
  fullscreen: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 3H3v5M16 3h5v5M21 16v5h-5M3 16v5h5"/></svg>',
  exitFullscreen: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 8h5V3M21 8h-5V3M21 16h-5v5M3 16h5v5"/></svg>',
  settings: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8z"/><path d="m19.4 15 .1.1 1.4 1.1-1.6 2.8-1.7-.5a8 8 0 0 1-1.8 1l-.4 1.7h-3.2l-.4-1.7a8 8 0 0 1-1.8-1l-1.7.5-1.6-2.8 1.4-1.1a8 8 0 0 1 0-2l-1.4-1.1 1.6-2.8 1.7.5a8 8 0 0 1 1.8-1l.4-1.7h3.2l.4 1.7a8 8 0 0 1 1.8 1l1.7-.5 1.6 2.8-1.4 1.1a8 8 0 0 1 0 2z" transform="translate(-1.6 -2.1)"/></svg>',
};

export class NetvueCameraCard extends HTMLElement {
  static getConfigElement() {
    return document.createElement("netvue-camera-card-editor");
  }

  static getStubConfig(hass, entities) {
    const cameras = (entities || Object.keys((hass && hass.states) || {})).filter((id) =>
      id.startsWith("camera."),
    );
    const netvue = cameras.find((id) => hass && hass.states[id]?.attributes?.brand === "Netvue");
    return { type: "custom:netvue-camera-card", entity: netvue || cameras[0] || "camera.netvue" };
  }

  constructor() {
    super();
    this._config = null;
    this._hass = null;
    this._session = null;
    this._ptt = null;
    this._pttSnapshot = IDLE_PTT;
    this._view = { state: "stopped" };
    this._muted = true;
    this._volume = 1;
    this._toastKey = null;
    this._toastTimer = null;
    this._hiddenTimer = null;
    this._owner = new PressOwner();
    this._built = false;
    this._connected = false;
    this._paused = false;
    this._wall = null;
    this._cssFullscreen = false;
    this._onRelease = () => this._releasePtt();
    this._onVisibility = () => this._visibilityChanged();
    this._onWindowPointer = (event) => this._pointerEnded(event);
    this._onFullscreenChange = () => this._render();
    this._onKeyDown = (event) => {
      if (event.key === "Escape" && this._cssFullscreen) {
        event.preventDefault();
        this._cssFullscreen = false;
        this._render();
      }
    };
  }

  setConfig(config) {
    if (!config || typeof config.entity !== "string" || !ENTITY_RE.test(config.entity)) {
      throw new Error("entity: a camera entity (camera.xxx) is required");
    }
    if (config.name !== undefined && typeof config.name !== "string") {
      throw new Error("name must be a string");
    }
    const changed = this._config && this._config.entity !== config.entity;
    this._config = { ...config };
    if (this._built) {
      this._render();
    }
    if (changed && this._connected) {
      this._restart();
    }
  }

  set hass(hass) {
    this._hass = hass;
    if (this._connected) {
      this._sync();
    }
    if (this._built) {
      this._render();
    }
  }

  get hass() {
    return this._hass;
  }

  getCardSize() {
    return 4;
  }

  connectedCallback() {
    this._build();
    this._connected = true;
    window.addEventListener("blur", this._onRelease);
    window.addEventListener("pagehide", this._onRelease);
    window.addEventListener("pointerup", this._onWindowPointer);
    window.addEventListener("pointercancel", this._onWindowPointer);
    document.addEventListener("visibilitychange", this._onVisibility);
    document.addEventListener("fullscreenchange", this._onFullscreenChange);
    document.addEventListener("webkitfullscreenchange", this._onFullscreenChange);
    document.addEventListener("keydown", this._onKeyDown);
    this._sync();
  }

  disconnectedCallback() {
    this._connected = false;
    this._releasePtt();
    window.removeEventListener("blur", this._onRelease);
    window.removeEventListener("pagehide", this._onRelease);
    window.removeEventListener("pointerup", this._onWindowPointer);
    window.removeEventListener("pointercancel", this._onWindowPointer);
    document.removeEventListener("visibilitychange", this._onVisibility);
    document.removeEventListener("fullscreenchange", this._onFullscreenChange);
    document.removeEventListener("webkitfullscreenchange", this._onFullscreenChange);
    document.removeEventListener("keydown", this._onKeyDown);
    this._clearTimer("_hiddenTimer");
    this._clearTimer("_toastTimer");
    this._cssFullscreen = false;
    this.removeAttribute("css-fullscreen");
    this._paused = false;
    this._stopSession();
    this._video.srcObject = null;
  }

  _entityState() {
    return this._hass && this._config ? this._hass.states[this._config.entity] : undefined;
  }

  _available() {
    const state = this._entityState();
    return Boolean(state) && state.state !== "unavailable";
  }

  _reconnecting() {
    const entryId = this._entryId();
    if (!entryId) return false;
    return Object.entries(this._hass?.states || {}).some(([id, state]) =>
      id.startsWith("sensor.") && state.attributes?.netvue_entry_id === entryId
      && ["degraded", "reconnecting", "connection_unavailable", "recovered"].includes(state.state)
      && typeof state.attributes?.connection_state === "string"
    );
  }

  // Start or stop the session so that it matches the entity availability.
  _sync() {
    if (!this._config || !this._hass || this._paused) {
      return;
    }
    if (!this._available()) {
      if (this._session && this._session.active) {
        this._stopSession();
      }
      this._view = { state: this._reconnecting() ? "reconnecting" : "unavailable" };
    } else if (!this._session || (!this._session.active && this._view.state === "unavailable")) {
      this._startSession();
    }
  }

  _startSession() {
    this._stopSession();
    this._session = new NetvueSession({
      entity: this._config.entity,
      signalling: createSignalling(() => this._hass),
      timers: window,
      isHidden: () => document.hidden,
      getVideoProgress: () => {
        const video = this._video;
        try {
          if (typeof video.getVideoPlaybackQuality === "function") {
            const quality = video.getVideoPlaybackQuality();
            if (Number.isFinite(quality.totalVideoFrames) && Number.isFinite(quality.droppedVideoFrames)) {
              return quality.totalVideoFrames - quality.droppedVideoFrames;
            }
          }
        } catch {
          // Keep the existing playback-time watchdog when frame counters are unavailable.
        }
        return video.currentTime;
      },
      onState: (view) => {
        this._view = view;
        this._render();
      },
      onStream: (stream) => this._setStream(stream),
      onPtt: (ptt) => {
        this._ptt = ptt;
        this._setPttSnapshot(ptt ? ptt.snapshot : IDLE_PTT);
      },
      onPttChange: (snapshot) => {
        if (!snapshot.pressed) {
          // The press ended (microphone error, connection closed): a later keyup/pointerup may never reach us.
          this._owner.clear();
        }
        this._setPttSnapshot(snapshot);
      },
      onPttError: (code) => this._showToast(code),
    });
    this._session.start();
  }

  _stopSession() {
    if (this._session) {
      this._session.stop();
      this._session = null;
    }
    this._ptt = null;
    this._pttSnapshot = IDLE_PTT;
  }

  _setPttSnapshot(snapshot) {
    this._pttSnapshot = snapshot;
    this._applyMuted();
    this._render();
  }

  // The camera sound is muted locally while talking, so the microphone does not pick it up.
  _applyMuted() {
    this._video.muted = this._muted || this._pttSnapshot.pressed;
  }

  _restart() {
    this._stopSession();
    this._view = { state: "stopped" };
    this._sync();
  }

  _setStream(stream) {
    const video = this._video;
    if (!stream) {
      video.srcObject = null;
      return;
    }
    this._applyMuted();
    video.srcObject = stream;
    this._play();
  }

  _play() {
    const video = this._video;
    const result = video.play();
    if (result && result.catch) {
      result.catch(() => {
        // Autoplay policy: fall back to muted playback.
        if (!video.muted) {
          this._muted = true;
          video.muted = true;
          video.play().catch(() => {});
          this._render();
        }
      });
    }
  }

  _toggleMute() {
    this._muted = !this._muted;
    this._applyMuted();
    if (!this._muted) {
      this._play();
    }
    this._render();
  }

  _setVolume(value) {
    const wasMuted = this._muted;
    if (value > 0) this._volume = value;
    this._muted = value === 0;
    this._video.volume = this._volume;
    this._applyMuted();
    if (wasMuted && !this._muted) this._play();
    this._render();
  }

  async _toggleFullscreen() {
    if (this._cssFullscreen) {
      this._cssFullscreen = false;
      this._render();
      return;
    }
    try {
      if (this._isFullscreen()) {
        const webkit = this._nativeFullscreen("webkitFullscreenElement")
          && !this._nativeFullscreen("fullscreenElement");
        const exit = webkit
          ? document.webkitExitFullscreen || document.exitFullscreen
          : document.exitFullscreen || document.webkitExitFullscreen;
        if (!exit) throw new Error("Fullscreen exit unavailable");
        await exit.call(document);
      } else if (this._wall && typeof this._wall._grid.requestFullscreen === "function"
          && typeof document.exitFullscreen === "function") {
        await this._wall._openFullscreen(this);
      } else {
        const request = this._wrap.requestFullscreen || this._wrap.webkitRequestFullscreen;
        const exit = document.exitFullscreen || document.webkitExitFullscreen;
        if (request && exit) {
          await request.call(this._wrap);
        } else {
          this._cssFullscreen = true;
          this._render();
        }
      }
    } catch {
      if (this._isFullscreen()) {
        this._showFullscreenError();
      } else {
        if (this._wall) this._wall._activeCard = null;
        this._cssFullscreen = true;
        this._render();
      }
    }
  }

  _isFullscreen() {
    return this._cssFullscreen
      || (this._wall && this._wall._isFullscreen() && this._wall._activeCard === this)
      || this._nativeFullscreen("fullscreenElement")
      || this._nativeFullscreen("webkitFullscreenElement");
  }

  _nativeFullscreen(property) {
    return this.shadowRoot[property] === this._wrap
      || this._wall?.shadowRoot?.[property] === this
      || document[property] === this;
  }

  _showFullscreenError() {
    this._showToast("fullscreenFailed");
  }

  _showToast(key) {
    this._toastKey = key;
    this._clearTimer("_toastTimer");
    this._toastTimer = setTimeout(() => {
      this._toastTimer = null;
      this._toastKey = null;
      this._render();
    }, ERROR_TOAST_MS);
    this._render();
  }

  _clearTimer(name) {
    if (this[name] !== null) {
      clearTimeout(this[name]);
      this[name] = null;
    }
  }

  _releasePtt() {
    this._owner.clear();
    if (this._ptt) {
      this._ptt.release();
    }
  }

  _visibilityChanged() {
    if (document.hidden) {
      this._releasePtt();
      this._clearTimer("_hiddenTimer");
      this._hiddenTimer = setTimeout(() => {
        this._hiddenTimer = null;
        this._paused = true;
        this._stopSession();
        this._view = { state: "paused" };
        this._render();
      }, HIDDEN_PAUSE_MS);
    } else {
      this._clearTimer("_hiddenTimer");
      if (this._paused) {
        this._paused = false;
        this._view = { state: "stopped" };
        this._sync();
      }
    }
  }

  _beginPress(owner) {
    if (!this._owner.begin(owner)) {
      return false;
    }
    if (this._view.state !== "live" || !this._ptt || !this._ptt.press()) {
      this._owner.end(owner);
    }
    return true;
  }

  _endPress(owner) {
    if (this._owner.end(owner)) {
      this._releasePtt();
    }
  }

  _pointerEnded(event) {
    this._endPress(event.pointerId);
  }

  _build() {
    if (this._built) {
      return;
    }
    this._built = true;
    const root = this.attachShadow({ mode: "open" });
    el("style", {}, root).textContent = STYLE;
    const card = el("ha-card", {}, root);
    const wrap = el("div", { class: "wrap" }, card);
    this._wrap = wrap;
    const video = (this._video = el("video", { playsinline: "", autoplay: "" }, wrap));
    video.muted = true;
    this._overlay = el("div", { class: "overlay" }, wrap);
    this._overlayText = el("div", {}, this._overlay);
    this._retry = el("button", { type: "button" }, this._overlay);
    this._retry.addEventListener("click", () => this._retryClicked());
    this._toast = el("div", { class: "toast", role: "alert" }, wrap);
    this._previousButton = el("button", { type: "button", class: "navigate previous" }, wrap);
    this._previousButton.textContent = "‹";
    this._previousButton.addEventListener("click", () => this._wall?._navigate(-1));
    this._nextButton = el("button", { type: "button", class: "navigate next" }, wrap);
    this._nextButton.textContent = "›";
    this._nextButton.addEventListener("click", () => this._wall?._navigate(1));
    const bar = el("div", { class: "bar" }, wrap);
    this._status = el("div", { class: "status" }, bar);
    this._settingsButton = el("button", { type: "button", class: "settings" }, bar);
    this._settingsButton.addEventListener("click", () => this._openSettings());
    this._pttButton = el("button", { type: "button", class: "ptt" }, bar);
    this._bindPtt(this._pttButton);
    const volumeControl = el("div", { class: "volume-control" }, bar);
    this._volumeRange = el("input", {
      class: "volume-range", type: "range", min: "0", max: "1", step: "0.01",
    }, volumeControl);
    this._volumeRange.addEventListener("input", () => this._setVolume(Number(this._volumeRange.value)));
    this._muteButton = el("button", { type: "button", class: "mute" }, volumeControl);
    this._muteButton.addEventListener("click", () => this._toggleMute());
    this._fullscreenButton = el("button", { type: "button", class: "fullscreen" }, bar);
    this._fullscreenButton.addEventListener("click", () => this._toggleFullscreen());
    this._live = el("div", { class: "sr", role: "status", "aria-live": "polite" }, wrap);
    this._render();
  }

  _retryClicked() {
    this._paused = false;
    this._view = { state: "connecting" };
    if (this._session) {
      this._session.retry();
    } else {
      this._sync();
    }
  }

  _bindPtt(button) {
    button.addEventListener("contextmenu", (event) => event.preventDefault());
    button.addEventListener("pointerdown", (event) => {
      if (event.pointerType === "mouse" && event.button !== 0) {
        return;
      }
      event.preventDefault();
      if (this._owner.active) {
        return;
      }
      try {
        button.setPointerCapture(event.pointerId);
      } catch {
        // The window listeners still end the press.
      }
      this._beginPress(event.pointerId);
    });
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
      button.addEventListener(type, (event) => this._pointerEnded(event));
    }
    button.addEventListener("keydown", (event) => {
      if (event.key !== " " && event.key !== "Enter" && event.key !== "Spacebar") {
        return;
      }
      event.preventDefault();
      if (!event.repeat) {
        this._beginPress(KEYBOARD);
      }
    });
    button.addEventListener("keyup", (event) => {
      if (event.key === " " || event.key === "Enter" || event.key === "Spacebar") {
        event.preventDefault();
        this._endPress(KEYBOARD);
      }
    });
    button.addEventListener("blur", () => this._releasePtt());
  }

  _entryId() {
    const state = this._entityState();
    return state?.attributes?.netvue_entry_id || null;
  }

  _isAdmin() {
    return this._hass?.user?.is_admin === true;
  }

  async _openSettings() {
    const entryId = this._entryId();
    if (!entryId || !this._isAdmin()) return;
    this._releasePtt();
    if (this._isFullscreen()) await this._toggleFullscreen();
    if (entryId !== this._entryId()) return;
    window.history.pushState(null, "", `/netvue-settings?config_entry=${encodeURIComponent(entryId)}`);
    window.dispatchEvent(new CustomEvent("location-changed", { detail: { replace: false } }));
  }

  _label() {
    const t = this._t;
    const { state } = this._view;
    const ptt = this._pttSnapshot;
    if (state === "unavailable") return t("unavailable");
    if (state === "paused") return t("paused");
    if (state === "connecting") return t("connecting");
    if (state === "reconnecting") return t("reconnecting");
    if (state === "error") return t("error");
    if (state === "live") {
      if (ptt.pressed) return t(ptt.phase === "speaking" ? "speaking" : "opening");
      return this._muted ? t("live") : t("listening");
    }
    return "";
  }

  _render() {
    if (!this._built) {
      return;
    }
    const t = (this._t = translator(this._hass && (this._hass.locale?.language || this._hass.language)));
    const { state } = this._view;
    const ptt = this._pttSnapshot;
    const label = this._label();
    const busy = state === "connecting" || state === "reconnecting";
    const failed = state === "error" || state === "unavailable" || state === "paused";
    this._overlay.hidden = !(busy || failed);
    this._overlayText.textContent = busy || failed ? label : "";
    this._retry.hidden = state !== "error";
    this._retry.textContent = t("retry");
    this._toast.hidden = !this._toastKey;
    this._toast.textContent = this._toastKey ? t(this._toastKey) : "";
    const talking = state === "live" && ptt.pressed;
    this._status.textContent = talking && ptt.phase === "speaking" ? `${label} — ${t("halfDuplex")}` : label;
    this._live.textContent = this._toastKey ? t(this._toastKey) : label;
    setIcon(this._muteButton, this._muted ? ICONS.muted : ICONS.speaker);
    this._muteButton.setAttribute("aria-label", this._muted ? t("unmute") : t("mute"));
    this._muteButton.setAttribute("aria-pressed", String(!this._muted));
    this._muteButton.title = this._muted ? t("unmute") : t("mute");
    this._volumeRange.value = String(this._muted ? 0 : this._volume);
    this._volumeRange.setAttribute("aria-label", t("volume"));
    const fullscreen = this._isFullscreen();
    this.toggleAttribute("css-fullscreen", this._cssFullscreen);
    this._wrap.toggleAttribute("data-fullscreen", Boolean(fullscreen));
    const navigation = fullscreen && this._wall && this._wall._isFullscreen()
      && this._wall._cards.length > 1;
    this._previousButton.hidden = !navigation;
    this._nextButton.hidden = !navigation;
    this._previousButton.setAttribute("aria-label", t("previousCamera"));
    this._nextButton.setAttribute("aria-label", t("nextCamera"));
    this._previousButton.title = t("previousCamera");
    this._nextButton.title = t("nextCamera");
    const fullscreenLabel = fullscreen ? t("exitFullscreen") : t("fullscreen");
    setIcon(this._fullscreenButton, fullscreen ? ICONS.exitFullscreen : ICONS.fullscreen);
    this._fullscreenButton.setAttribute("aria-label", fullscreenLabel);
    this._fullscreenButton.setAttribute("aria-pressed", String(fullscreen));
    this._fullscreenButton.title = fullscreenLabel;
    setIcon(this._pttButton, ICONS.mic);
    const available = state === "live" && this._ptt !== null;
    this._pttButton.disabled = !available && !ptt.pressed;
    this._pttButton.setAttribute("aria-pressed", String(ptt.pressed));
    this._pttButton.setAttribute("aria-label", available || ptt.pressed ? t("talk") : t("talkNotReady"));
    this._pttButton.title = this._pttButton.getAttribute("aria-label");
    setIcon(this._settingsButton, ICONS.settings);
    this._settingsButton.disabled = !this._entryId();
    this._settingsButton.hidden = !this._isAdmin();
    this._settingsButton.setAttribute("aria-label", t("cameraSettings"));
    this._settingsButton.title = t("cameraSettings");
    const name = this._config && (this._config.name || this._entityState()?.attributes?.friendly_name);
    this._video.setAttribute("aria-label", name || "");
  }
}

if (!customElements.get("netvue-camera-card")) {
  customElements.define("netvue-camera-card", NetvueCameraCard);
}
window.customCards = window.customCards || [];
window.customCards.push({
  type: "netvue-camera-card",
  name: "Netvue Camera",
  description: "Live video and camera sound with push-to-talk",
});
