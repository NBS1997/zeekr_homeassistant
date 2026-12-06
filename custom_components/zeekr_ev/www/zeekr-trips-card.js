/*
 * Zeekr Trips Card — a custom Lovelace card for the Zeekr EV integration.
 *
 * A dedicated trips page: a filterable / sortable table of every stored trip
 * and a Leaflet map that overlays a selected trip's cached route.
 *
 * Ships inside the Zeekr EV integration and is auto-registered as a frontend
 * module when the integration loads — install/update the integration from the
 * Marketplace and the card is available; no www/ copy or dashboard resource.
 * It needs owner credentials set, and uses these services:
 *   - zeekr_ev.get_journey_trips  (all stored trips, no phone bump)
 *   - zeekr_ev.get_routes         (cached routes, no phone bump)
 *   - zeekr_ev.pull_owner_routes  (batch-pull every route; one phone bump)
 *
 * Add it to a dashboard view:
 *   type: custom:zeekr-trips-card
 *   vin: L6TZA1S52TN047090   # optional; defaults to the first vehicle
 *   title: Zeekr Trips        # optional
 */

const LEAFLET_VERSION = "1.9.4";
const LEAFLET_CSS = `https://unpkg.com/leaflet@${LEAFLET_VERSION}/dist/leaflet.css`;
const LEAFLET_JS = `https://unpkg.com/leaflet@${LEAFLET_VERSION}/dist/leaflet.js`;

function loadLeaflet() {
  if (window.__zeekrLeaflet) return window.__zeekrLeaflet;
  window.__zeekrLeaflet = new Promise((resolve, reject) => {
    if (window.L) return resolve(window.L);
    if (!document.querySelector(`link[href="${LEAFLET_CSS}"]`)) {
      const css = document.createElement("link");
      css.rel = "stylesheet";
      css.href = LEAFLET_CSS;
      document.head.appendChild(css);
    }
    const js = document.createElement("script");
    js.src = LEAFLET_JS;
    js.onload = () => resolve(window.L);
    js.onerror = () => reject(new Error("Failed to load Leaflet"));
    document.head.appendChild(js);
  });
  return window.__zeekrLeaflet;
}

const num = (v) => {
  const n = parseFloat(v);
  return Number.isFinite(n) ? n : null;
};
const tDist = (t) => num(t.traveledDistance ?? t.distance ?? t.mileage);
const tSpeed = (t) => num(t.avgSpeed ?? t.averageSpeed);
const tCons = (t) => num(t.electricConsumption ?? t.energyConsumption);
const tStart = (t) => num(t.startTime);
const tEnd = (t) => num(t.endTime);
const tId = (t) => t.tripId ?? t.id ?? t.trip_id;
const tReport = (t) => t.reportTime ?? t.report_time;
// Zeekr's tripId restarts at 1 each day, so a trip is (reportTime, tripId).
// Must match coordinator.route_key() on the backend.
const routeKey = (reportTime, tripId) => `${reportTime}_${tripId}`;
const tDur = (t) => {
  const s = tStart(t);
  const e = tEnd(t);
  return s && e && e > s ? Math.round((e - s) / 60000) : null;
};
// Date/time display follows the user's Home Assistant profile settings
// (Profile → Language / Date format / Time format / Time zone), like HA's own
// pages: hass.locale is copied here by the card whenever hass updates.
let ZTC_LOCALE = {};
let ZTC_SERVER_TZ;

const fmtDate = (ms) => {
  if (!ms) return "";
  const d = new Date(ms);
  const loc = ZTC_LOCALE || {};
  const tz = loc.time_zone === "server" ? ZTC_SERVER_TZ : undefined;
  const lang = (setting) =>
    setting === "system" ? undefined : loc.language || undefined;
  const hour12 =
    loc.time_format === "12" ? true : loc.time_format === "24" ? false : undefined;
  const time = d.toLocaleTimeString(lang(loc.time_format), {
    hour: "numeric",
    minute: "2-digit",
    hour12,
    timeZone: tz,
  });
  let date;
  if (["DMY", "MDY", "YMD"].includes(loc.date_format)) {
    const parts = new Intl.DateTimeFormat("en-GB", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      timeZone: tz,
    }).formatToParts(d);
    const get = (type) => parts.find((p) => p.type === type).value;
    const [dd, mm, yyyy] = [get("day"), get("month"), get("year")];
    date =
      loc.date_format === "DMY"
        ? `${dd}/${mm}/${yyyy}`
        : loc.date_format === "MDY"
          ? `${mm}/${dd}/${yyyy}`
          : `${yyyy}-${mm}-${dd}`;
  } else {
    date = d.toLocaleDateString(lang(loc.date_format), { timeZone: tz });
  }
  return `${date}, ${time}`;
};
const fmtDur = (min) => {
  if (min == null) return "";
  const h = Math.floor(min / 60);
  const m = min % 60;
  return h ? `${h}h ${m}m` : `${m}m`;
};
const n1 = (v) => (v == null ? "" : v.toFixed(1));

const haversineKm = (a, b) => {
  const R = 6371;
  const rad = (x) => (x * Math.PI) / 180;
  const dLat = rad(b.lat - a.lat);
  const dLon = rad(b.lon - a.lon);
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(rad(a.lat)) * Math.cos(rad(b.lat)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
};
const routeKm = (route) => {
  const pts = ((route && route.points) || []).filter(
    (p) => p && p.lat != null && p.lon != null
  );
  let km = 0;
  for (let i = 1; i < pts.length; i++) km += haversineKm(pts[i - 1], pts[i]);
  return pts.length > 1 ? km : null;
};

// Energy used per trip, estimated. Zeekr gives only whole-number kWh/100 km
// and whole-number km, and no energy figure. The car's km is the ground
// truth; the GPS route length refines it only within the car's rounding
// (±0.5 km), because sparse GPS points under-count short trips.
const tripKwh = (t, route) => {
  const cons = tCons(t);
  const carKm = tDist(t);
  if (cons == null || carKm == null) return null;
  let km = carKm;
  const gps = routeKm(route);
  if (gps != null) km = Math.min(Math.max(gps, carKm - 0.5), carKm + 0.5);
  return (cons * Math.max(km, 0)) / 100;
};
const tKwh = (t) => (t.__ztcKwh === undefined ? null : t.__ztcKwh);

const COLUMNS = [
  { key: "start", label: "Start", get: tStart, cell: (t) => fmtDate(tStart(t)) },
  { key: "dist", label: "km", get: tDist, cell: (t) => n1(tDist(t)) },
  { key: "dur", label: "Duration", get: tDur, cell: (t) => fmtDur(tDur(t)) },
  { key: "speed", label: "Avg km/h", get: tSpeed, cell: (t) => n1(tSpeed(t)) },
  // The car reports kWh/100 km as a whole number; shown to one decimal.
  { key: "cons", label: "Avg kWh/100", get: tCons, cell: (t) => n1(tCons(t)) },
  { key: "kwh", label: "kWh used", get: tKwh, cell: (t) => n1(tKwh(t)) },
];

class ZeekrTripsCard extends HTMLElement {
  setConfig(config) {
    this._config = config || {};
    this._vin = this._config.vin || null;
    this._trips = [];
    this._routes = {};
    this._selected = null;
    this._sortKey = "start";
    this._sortDir = -1;
    this._f = { q: "", minKm: "", from: "", to: "" };
    this._built = false;
    this._busy = false;
  }

  set hass(hass) {
    this._hass = hass;
    const locale = hass.locale || {};
    const localeKey = JSON.stringify(locale) + (hass.config && hass.config.time_zone);
    if (localeKey !== this._localeKey) {
      this._localeKey = localeKey;
      ZTC_LOCALE = locale;
      ZTC_SERVER_TZ = hass.config && hass.config.time_zone;
      // Re-render if the user changes their profile date/time settings.
      if (this._els && this._trips.length) this._renderTable();
    }
    if (!this._built) {
      this._built = true;
      this._build();
    }
  }

  getCardSize() {
    return 14;
  }

  async _call(service, data, withResponse) {
    const res = await this._hass.callService(
      "zeekr_ev",
      service,
      data,
      undefined,
      false,
      !!withResponse
    );
    return withResponse && res ? res.response : res;
  }

  async _build() {
    const card = document.createElement("ha-card");
    const headed = this._config.title !== false;
    if (headed) card.header = this._config.title || "Zeekr Trips";
    const style = document.createElement("style");
    style.textContent = `
      .ztc { padding: ${headed ? "0 16px 16px" : "16px"}; }
      .ztc-bar { display:flex; flex-wrap:wrap; gap:8px; align-items:center;
        margin-bottom:12px; }
      .ztc-bar input { padding:6px 8px; border-radius:6px;
        border:1px solid var(--divider-color); background:var(--card-background-color);
        color:var(--primary-text-color); font-size:13px; }
      .ztc-bar input[type=search]{ flex:1; min-width:140px; }
      .ztc-btn { padding:7px 12px; border:none; border-radius:8px; cursor:pointer;
        background:var(--primary-color); color:var(--text-primary-color,#fff);
        font-size:13px; font-weight:500; }
      .ztc-btn[disabled]{ opacity:.6; cursor:default; }
      .ztc-map { width:100%; height:${this._config.map_height || "340px"};
        border-radius:10px; overflow:hidden; margin-bottom:12px;
        background:var(--secondary-background-color); z-index:0; }
      .ztc-tablewrap { max-height:${this._config.table_height || "420px"};
        overflow:auto; border-radius:10px; border:1px solid var(--divider-color); }
      table.ztc-table { width:100%; border-collapse:collapse; font-size:13px; }
      .ztc-table th { position:sticky; top:0; background:var(--card-background-color);
        text-align:right; padding:8px 10px; cursor:pointer; user-select:none;
        border-bottom:1px solid var(--divider-color); white-space:nowrap;
        color:var(--secondary-text-color); font-weight:600; }
      .ztc-table th:first-child, .ztc-table td:first-child { text-align:left; }
      .ztc-table td { padding:7px 10px; text-align:right; white-space:nowrap;
        border-bottom:1px solid var(--divider-color); }
      .ztc-table tbody tr { cursor:pointer; }
      .ztc-table tbody tr:hover { background:var(--secondary-background-color); }
      .ztc-table tbody tr.sel { background:var(--primary-color);
        color:var(--text-primary-color,#fff); }
      .ztc-dot { display:inline-block; width:8px; height:8px; border-radius:50%;
        margin-right:6px; vertical-align:middle; }
      .ztc-status { margin-top:10px; font-size:12px; color:var(--secondary-text-color); }
      .leaflet-container { font: inherit; }
    `;
    card.appendChild(style);

    const root = document.createElement("div");
    root.className = "ztc";
    root.innerHTML = `
      <div class="ztc-bar">
        <input type="search" class="ztc-q" placeholder="Search date…">
        <input type="number" class="ztc-min" placeholder="min km" style="width:80px">
        <input type="date" class="ztc-from" title="From">
        <input type="date" class="ztc-to" title="To">
        <button class="ztc-btn ztc-pull">Pull All Routes</button>
      </div>
      <div class="ztc-map"></div>
      <div class="ztc-tablewrap"><table class="ztc-table">
        <thead></thead><tbody></tbody></table></div>
      <div class="ztc-status">Loading…</div>
    `;
    card.appendChild(root);
    this.innerHTML = "";
    this.appendChild(card);

    this._els = {
      map: root.querySelector(".ztc-map"),
      thead: root.querySelector("thead"),
      tbody: root.querySelector("tbody"),
      status: root.querySelector(".ztc-status"),
      pull: root.querySelector(".ztc-pull"),
      q: root.querySelector(".ztc-q"),
      min: root.querySelector(".ztc-min"),
      from: root.querySelector(".ztc-from"),
      to: root.querySelector(".ztc-to"),
    };

    this._els.q.addEventListener("input", (e) => {
      this._f.q = e.target.value.toLowerCase();
      this._renderTable();
    });
    this._els.min.addEventListener("input", (e) => {
      this._f.minKm = e.target.value;
      this._renderTable();
    });
    this._els.from.addEventListener("input", (e) => {
      this._f.from = e.target.value;
      this._renderTable();
    });
    this._els.to.addEventListener("input", (e) => {
      this._f.to = e.target.value;
      this._renderTable();
    });
    this._els.pull.addEventListener("click", () => this._pullAll());

    this._renderHead();

    try {
      // Leaflet's stylesheet has to live next to the map: Home Assistant
      // renders cards and panels inside shadow roots, which a stylesheet in
      // <head> can't reach (tiles then scatter across the map). Load it here
      // and only build the map once it has applied.
      await Promise.all([loadLeaflet(), this._loadScopedLeafletCss(card)]);
      this._initMap();
    } catch (err) {
      this._els.status.textContent = "Map failed to load: " + err.message;
    }
    await this._loadData();
  }

  _loadScopedLeafletCss(container) {
    return new Promise((resolve) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = LEAFLET_CSS;
      link.onload = () => resolve();
      link.onerror = () => resolve(); // map still works, just unstyled
      container.prepend(link);
      setTimeout(resolve, 5000); // never hang the card on a slow CDN
    });
  }

  _homeView() {
    // Start on the car's last known position; fall back to Melbourne.
    const vin = (this._vin || "").toLowerCase();
    const states = (this._hass && this._hass.states) || {};
    for (const s of Object.values(states)) {
      const a = s.attributes || {};
      if (
        s.entity_id.startsWith("device_tracker.") &&
        (!vin || s.entity_id.includes(vin)) &&
        s.entity_id.includes("zeekr") &&
        Number.isFinite(a.latitude) &&
        Number.isFinite(a.longitude)
      ) {
        return [[a.latitude, a.longitude], 12];
      }
    }
    return [[-37.8, 144.9], 10];
  }

  _initMap() {
    const L = window.L;
    if (!L || this._map) return;
    const [center, zoom] = this._homeView();
    this._map = L.map(this._els.map).setView(center, zoom);
    this._map.attributionControl.setPrefix(false);
    // OpenStreetMap's tile policy requires a Referer and visible attribution.
    // Home Assistant pages use `Referrer-Policy: same-origin`, which strips the
    // Referer from cross-origin tile requests (OSM then answers 403 "Access
    // blocked"), so set an explicit per-layer referrer policy.
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      referrerPolicy: "strict-origin-when-cross-origin",
      attribution:
        '&copy; <a href="https://www.openstreetmap.org/copyright">' +
        "OpenStreetMap</a> contributors",
    }).addTo(this._map);
    // Leaflet needs a size recalc once the card is laid out.
    setTimeout(() => this._map && this._map.invalidateSize(), 200);
  }

  async _loadData() {
    try {
      const tripsResp = await this._call(
        "get_journey_trips",
        this._vin ? { vin: this._vin } : {},
        true
      );
      const byVin = (tripsResp && tripsResp.trips_by_vin) || {};
      if (!this._vin) this._vin = Object.keys(byVin)[0] || null;
      this._trips = (this._vin && byVin[this._vin]) || [];

      const routesResp = this._vin
        ? await this._call("get_routes", { vin: this._vin }, true)
        : { routes: [] };
      this._routes = {};
      for (const r of (routesResp && routesResp.routes) || []) {
        if (r && r.trip_id != null) {
          this._routes[routeKey(r.trip_report_time, r.trip_id)] = r;
        }
      }
      for (const t of this._trips) {
        t.__ztcKwh = tripKwh(t, this._routes[routeKey(tReport(t), tId(t))]);
      }
    } catch (err) {
      this._els.status.textContent = "Failed to load trips: " + err.message;
      return;
    }
    this._renderTable();
  }

  _renderHead() {
    this._els.thead.innerHTML =
      "<tr>" +
      COLUMNS.map((c) => {
        const arrow =
          this._sortKey === c.key ? (this._sortDir < 0 ? " ▼" : " ▲") : "";
        return `<th data-k="${c.key}">${c.label}${arrow}</th>`;
      }).join("") +
      "</tr>";
    this._els.thead.querySelectorAll("th").forEach((th) => {
      th.addEventListener("click", () => {
        const k = th.dataset.k;
        if (this._sortKey === k) this._sortDir *= -1;
        else {
          this._sortKey = k;
          this._sortDir = -1;
        }
        this._renderHead();
        this._renderTable();
      });
    });
  }

  _filtered() {
    const minKm = parseFloat(this._f.minKm);
    const from = this._f.from ? new Date(this._f.from).getTime() : null;
    const to = this._f.to ? new Date(this._f.to).getTime() + 86400000 : null;
    let rows = this._trips.filter((t) => {
      if (this._f.q && !fmtDate(tStart(t)).toLowerCase().includes(this._f.q))
        return false;
      if (Number.isFinite(minKm) && (tDist(t) || 0) < minKm) return false;
      const s = tStart(t);
      if (from && s && s < from) return false;
      if (to && s && s > to) return false;
      return true;
    });
    const col = COLUMNS.find((c) => c.key === this._sortKey) || COLUMNS[0];
    rows.sort((a, b) => {
      const va = col.get(a);
      const vb = col.get(b);
      if (va == null) return 1;
      if (vb == null) return -1;
      return (va - vb) * this._sortDir;
    });
    return rows;
  }

  _renderTable() {
    const rows = this._filtered();
    this._els.tbody.innerHTML = rows
      .map((t) => {
        const id = routeKey(tReport(t), tId(t));
        const has = this._routes[id];
        const dot = `<span class="ztc-dot" style="background:${
          has ? "var(--success-color,#43a047)" : "var(--divider-color)"
        }" title="${has ? "route cached" : "no route yet"}"></span>`;
        const sel = this._selected === id ? " class='sel'" : "";
        return (
          `<tr data-id="${id}"${sel}>` +
          `<td>${dot}${COLUMNS[0].cell(t)}</td>` +
          COLUMNS.slice(1)
            .map((c) => `<td>${c.cell(t)}</td>`)
            .join("") +
          "</tr>"
        );
      })
      .join("");
    this._els.tbody.querySelectorAll("tr").forEach((tr) => {
      tr.addEventListener("click", () => this._selectTrip(tr.dataset.id));
    });
    const cached = Object.keys(this._routes).length;
    const totalKm = rows.reduce((s, t) => s + (tDist(t) || 0), 0);
    const totalKwh = rows.reduce((s, t) => s + (tKwh(t) || 0), 0);
    this._els.status.textContent =
      `${rows.length} of ${this._trips.length} trips` +
      ` · ${Math.round(totalKm).toLocaleString()} km` +
      ` · ≈${totalKwh.toFixed(1)} kWh used` +
      ` · ${cached} routes cached` +
      (this._vin ? ` · ${this._vin}` : "");
  }

  _selectTrip(id) {
    this._selected = id;
    this._renderTable();
    const route = this._routes[id];
    if (!this._map) return;
    if (this._line) {
      this._map.removeLayer(this._line);
      this._line = null;
    }
    if (!route) {
      this._els.status.textContent =
        "This trip has no cached route yet — run \"Pull All Routes\".";
      return;
    }
    const latlngs = (route.points || [])
      .filter((p) => p && p.lat != null && p.lon != null)
      .map((p) => [p.lat, p.lon]);
    if (!latlngs.length && route.geojson && route.geojson.coordinates) {
      for (const c of route.geojson.coordinates) latlngs.push([c[1], c[0]]);
    }
    if (!latlngs.length) return;
    const L = window.L;
    // A feature group holds the route plus its start (green) and end (red)
    // markers, so one removeLayer() clears all three.
    const line = L.polyline(latlngs, {
      color: "#03a9f4",
      weight: 4,
      opacity: 0.85,
    });
    const start = L.circleMarker(latlngs[0], {
      radius: 6,
      color: "#fff",
      weight: 2,
      fillColor: "#43a047",
      fillOpacity: 1,
    });
    const end = L.circleMarker(latlngs[latlngs.length - 1], {
      radius: 6,
      color: "#fff",
      weight: 2,
      fillColor: "#e53935",
      fillOpacity: 1,
    });
    this._line = L.featureGroup([line, start, end]).addTo(this._map);
    // The layout may have changed since the map was built (panel resize,
    // sidebar toggle); re-measure so the route and both markers fit.
    this._map.invalidateSize();
    this._map.fitBounds(this._line.getBounds(), { padding: [30, 30] });
  }

  async _pullAll() {
    if (this._busy || !this._vin) return;
    this._busy = true;
    this._els.pull.disabled = true;
    this._els.pull.textContent = "Pulling… (signs your phone out)";
    try {
      const resp = await this._call(
        "pull_owner_routes",
        { vin: this._vin },
        true
      );
      const r = (resp && resp.results && resp.results[0]) || {};
      this._els.status.textContent =
        `Pulled ${r.fetched ?? 0} new route(s)` +
        (r.failed ? `, ${r.failed} failed` : "") +
        `. ${r.cached_total ?? 0} cached total. Sign back into the app.`;
      await this._loadData();
    } catch (err) {
      this._els.status.textContent = "Pull failed: " + err.message;
    } finally {
      this._busy = false;
      this._els.pull.disabled = false;
      this._els.pull.textContent = "Pull All Routes";
    }
  }
}

/*
 * Sidebar page ("Zeekr Trips"), registered by the integration as a custom
 * panel. Home Assistant sets `hass`, `narrow` and `panel` on it; it wraps the
 * card full-height with the usual header and a sidebar toggle for mobile.
 */
class ZeekrTripsPanel extends HTMLElement {
  set hass(hass) {
    this._hass = hass;
    this._ensure();
    if (this._menu) this._menu.hass = hass;
    if (this._card) this._card.hass = hass;
  }

  set narrow(narrow) {
    this._narrow = narrow;
    if (this._menu) this._menu.narrow = narrow;
  }

  set panel(panel) {
    this._panel = panel;
  }

  _ensure() {
    if (this._card) return;
    const cfg = (this._panel && this._panel.config) || {};
    this.innerHTML = `
      <style>
        :host, zeekr-trips-panel { display:block; height:100%;
          background:var(--primary-background-color); }
        .ztp-top { display:flex; align-items:center; gap:4px; height:56px;
          padding:0 12px; box-sizing:border-box;
          background:var(--app-header-background-color, var(--primary-color));
          color:var(--app-header-text-color, var(--text-primary-color, #fff));
          border-bottom:var(--app-header-border-bottom, none); }
        .ztp-title { font-size:20px; font-weight:400; margin-left:8px; }
        .ztp-body { padding:16px; max-width:1400px; margin:0 auto;
          box-sizing:border-box; }
      </style>
      <div class="ztp-top"><ha-menu-button></ha-menu-button>
        <div class="ztp-title">Zeekr Trips</div></div>
      <div class="ztp-body"></div>`;
    this._menu = this.querySelector("ha-menu-button");
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    const card = document.createElement("zeekr-trips-card");
    card.setConfig({
      title: false,
      vin: cfg.vin,
      map_height: "45vh",
      table_height: "calc(100vh - 45vh - 260px)",
    });
    this.querySelector(".ztp-body").appendChild(card);
    this._card = card;
  }
}

// Guard against double-loading (e.g. the bundled auto-registered copy plus an
// older manually-added /local/ resource): define() throws on a duplicate.
if (!customElements.get("zeekr-trips-card")) {
  customElements.define("zeekr-trips-card", ZeekrTripsCard);
}
if (!customElements.get("zeekr-trips-panel")) {
  customElements.define("zeekr-trips-panel", ZeekrTripsPanel);
}
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "zeekr-trips-card")) {
  window.customCards.push({
    type: "zeekr-trips-card",
    name: "Zeekr Trips",
    description: "Filterable trip list with a map that overlays cached routes.",
  });
}
