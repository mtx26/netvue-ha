const STYLE = `
  :host { display:block }
  ha-card { padding:16px }
  .filters { display:flex; flex-wrap:wrap; gap:8px; margin:12px 0 }
  label { display:grid; gap:4px; flex:1 1 130px }
  input, select, button { font:inherit; min-width:0 }
  .grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(min(100%,230px),1fr)); gap:12px }
  article { border:1px solid var(--divider-color,#888); border-radius:8px; overflow:hidden }
  video { display:block; width:100%; aspect-ratio:16/9; background:#111 }
  .details { padding:10px; display:grid; gap:6px; overflow-wrap:anywhere }
  .actions { display:flex; flex-wrap:wrap; gap:8px }
`;

function node(tag, parent, text) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  parent.appendChild(element);
  return element;
}

export function filterProtected(items, filters) {
  return items.filter((item) => {
    const time = new Date(item.covered_start);
    const day = Number.isFinite(time.getTime())
      ? `${time.getFullYear()}-${String(time.getMonth() + 1).padStart(2, "0")}-${String(time.getDate()).padStart(2, "0")}`
      : "";
    return (!filters.camera || item.camera_host === filters.camera)
      && (!filters.date || day === filters.date);
  });
}

export class NetvueProtectedCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._items = [];
    this._cameras = [];
    this._generation = 0;
    this._renderGeneration = 0;
  }

  setConfig(config) {
    this._config = config;
    this._build();
    if (this._hass) this._load();
  }

  set hass(hass) {
    this._hass = hass;
    const cameras = Object.values(hass.states || {})
      .filter((state) => state.entity_id?.startsWith("camera.") && state.attributes?.netvue_entry_id)
      .map((state) => ({
        entry: state.attributes.netvue_entry_id,
        host: state.attributes.netvue_host,
        name: state.attributes.friendly_name || state.entity_id,
      }));
    const key = JSON.stringify(cameras);
    if (key !== this._cameraKey) {
      this._cameraKey = key;
      this._cameras = cameras;
      if (this._config) this._load();
    }
  }

  _build() {
    this.shadowRoot.replaceChildren();
    node("style", this.shadowRoot, STYLE);
    const card = node("ha-card", this.shadowRoot);
    node("h2", card, "Vidéos protégées");
    const filters = node("div", card);
    filters.className = "filters";
    this._filters = {};
    for (const [key, label, type] of [["camera", "Caméra", "select"], ["date", "Date", "date"]]) {
      const wrapper = node("label", filters);
      node("span", wrapper, label);
      const input = node(type === "select" ? "select" : "input", wrapper);
      if (type !== "select") input.type = type;
      input.addEventListener("change", () => this._renderItems());
      this._filters[key] = input;
    }
    const refresh = node("button", filters, "Actualiser");
    refresh.type = "button";
    refresh.addEventListener("click", () => this._load());
    this._message = node("p", card);
    this._message.setAttribute("role", "status");
    this._health = node("p", card);
    this._health.setAttribute("role", "status");
    this._grid = node("div", card);
    this._grid.className = "grid";
  }

  _options(select, choices) {
    const old = select.value;
    select.replaceChildren();
    for (const [value, title] of choices) {
      const option = node("option", select, title);
      option.value = value;
    }
    select.value = choices.some(([value]) => value === old) ? old : "";
  }

  async _load() {
    const generation = ++this._generation;
    ++this._renderGeneration;
    this._items = [];
    this._grid.replaceChildren();
    this._health.textContent = "";
    const camera = this._cameras?.[0];
    if (!camera) {
      this._message.textContent = "Aucune caméra Netvue disponible.";
      return;
    }
    this._message.textContent = "Chargement…";
    this._loadHealth(generation);
    try {
      let result;
      for (const candidate of this._cameras) {
        try {
          result = await this._hass.callApi("GET", `netvue_local/protected/${encodeURIComponent(candidate.entry)}`);
          this._indexCamera = candidate;
          break;
        } catch {
          if (generation !== this._generation) return;
        }
      }
      if (generation !== this._generation) return;
      if (!Array.isArray(result?.protected)) throw new Error("Réponse invalide");
      this._items = result.protected.filter((item) =>
        item && typeof item.id === "string" && /^[0-9a-f]{32}$/.test(item.id));
      this._options(this._filters.camera, [
        ["", "Toutes"], ...this._cameras.filter((item) => item.host).map((item) => [item.host, item.name]),
      ]);
      this._renderItems();
    } catch {
      if (generation === this._generation) this._message.textContent = "Bibliothèque indisponible.";
    }
  }

  async _loadHealth(generation) {
    let health;
    try {
      health = await this._hass.callApi("GET", "netvue_local/protected-health");
    } catch (error) {
      health = error?.body?.storage;
    }
    if (generation !== this._generation) return;
    if (!health || !Number.isFinite(health.free_bytes) || typeof health.healthy !== "boolean") {
      this._health.textContent = "État du stockage indisponible.";
      return;
    }
    const free = (health.free_bytes / 1073741824).toFixed(1);
    this._health.textContent = `Stockage ${health.healthy ? "disponible" : "insuffisant"} : ${free} Gio libres.`;
  }

  async _renderItems() {
    const generation = ++this._renderGeneration;
    const filters = Object.fromEntries(Object.entries(this._filters).map(([key, input]) => [key, input.value]));
    const items = filterProtected(this._items, filters).sort((a, b) =>
      Date.parse(b.covered_start) - Date.parse(a.covered_start));
    this._grid.replaceChildren();
    this._message.textContent = items.length ? `${items.length} vidéo(s)` : "Aucune vidéo protégée.";
    for (const item of items) {
      const camera = this._indexCamera;
      const path = `/api/netvue_local/protected/${encodeURIComponent(camera.entry)}/${item.id}`;
      const article = node("article", this._grid);
      const video = node("video", article);
      video.controls = true;
      video.preload = "metadata";
      video.setAttribute("playsinline", "");
      const details = node("div", article);
      details.className = "details";
      node("strong", details, item.title || "Vidéo protégée");
      const cameraName = this._cameras.find((value) => value.host === item.camera_host)?.name
        || item.camera_host || "Caméra inconnue";
      node("span", details, `${cameraName} · ${new Date(item.covered_start).toLocaleString()}`);
      const seconds = Math.max(0, (Date.parse(item.covered_end) - Date.parse(item.covered_start)) / 1000);
      node("span", details, `${Math.round(seconds)} s · ${(Number(item.size || 0) / 1048576).toFixed(1)} Mo`);
      const actions = node("div", details);
      actions.className = "actions";
      const download = node("a", actions, "Télécharger");
      download.setAttribute("download", `netvue-${item.id}.mp4`);
      const remove = node("button", actions, "Supprimer");
      remove.type = "button";
      remove.addEventListener("click", async () => {
        if (!window.confirm("Supprimer définitivement cette vidéo protégée ?")) return;
        remove.disabled = true;
        try {
          await this._hass.callApi("DELETE", `netvue_local/protected/${encodeURIComponent(camera.entry)}/${item.id}`);
          this._items = this._items.filter((value) => value.id !== item.id);
          this._renderItems();
        } catch {
          this._message.textContent = "Suppression impossible.";
          remove.disabled = false;
        }
      });
      try {
        const [play, save] = await Promise.all([
          this._hass.callWS({ type: "auth/sign_path", path }),
          this._hass.callWS({ type: "auth/sign_path", path: `${path}?download=1` }),
        ]);
        if (generation !== this._renderGeneration) return;
        video.src = `${play.path}#t=0.1`;
        download.href = save.path;
      } catch {
        if (generation === this._renderGeneration) {
          this._message.textContent = "Impossible d'autoriser la lecture.";
          download.hidden = true;
        }
      }
    }
  }

  getCardSize() { return 4; }
}

if (!customElements.get("netvue-protected-card")) {
  customElements.define("netvue-protected-card", NetvueProtectedCard);
}
window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "netvue-protected-card")) {
  window.customCards.push({ type: "netvue-protected-card", name: "Netvue - Vidéos protégées" });
}
