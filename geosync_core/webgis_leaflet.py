"""Pure-Python interactive Leaflet WebGIS client generator.

Shares the exact HTML shell, CSS theme system, popup inspector, attribute table,
legend interactivity, and SSE live-reload protocol with WebGISBuilder while
rendering layers via Leaflet 1.9.4.
"""

from __future__ import annotations

LEAFLET_VERSION = "1.9.4"
LEAFLET_CSS_URL = f"https://unpkg.com/leaflet@{LEAFLET_VERSION}/dist/leaflet.css"
LEAFLET_JS_URL = f"https://unpkg.com/leaflet@{LEAFLET_VERSION}/dist/leaflet.js"


def render_leaflet_js() -> str:
    """Return the self-contained Leaflet 1.9.4 WebGIS runtime JavaScript."""
    return r"""/* GeoSync Studio — Interactive Leaflet WebGIS Client */
(async function () {
  "use strict";

  const isFileProtocol = window.location.protocol === "file:";
  const BASEMAPS = {
    osm: {
      name: "OSM Standard",
      tiles: [
        isFileProtocol
          ? "https://tile.openstreetmap.de/{z}/{x}/{y}.png"
          : "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
      ],
      attribution: "© OpenStreetMap contributors"
    },
    streets: {
      name: "Plan Rues (Esri)",
      tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}"],
      attribution: "Tiles © Esri"
    },
    positron: {
      name: "Clair (Esri)",
      tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}"],
      refTiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Reference/MapServer/tile/{z}/{y}/{x}"],
      attribution: "Tiles © Esri"
    },
    dark: {
      name: "Sombre (Esri)",
      tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}"],
      refTiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Reference/MapServer/tile/{z}/{y}/{x}"],
      attribution: "Tiles © Esri"
    },
    topo: {
      name: "Topographique (Esri)",
      tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}"],
      attribution: "Tiles © Esri"
    },
    satellite: {
      name: "Satellite (Esri)",
      tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"],
      attribution: "Tiles © Esri"
    },
    none: null
  };

  let config;
  try {
    if (window.location.protocol === "file:" && window.__GEOSYNC_CONFIG__) {
      config = window.__GEOSYNC_CONFIG__;
    } else {
      const resp = await fetch("config.json?_v=" + Date.now(), { cache: "no-store" });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      config = await resp.json();
    }
  } catch (err) {
    if (window.__GEOSYNC_CONFIG__) {
      config = window.__GEOSYNC_CONFIG__;
    } else {
      document.getElementById("layer-tree").innerHTML =
        '<div class="layer-card">Erreur chargement config.json : ' + String(err) + "</div>";
      return;
    }
  }

  let syncVersion = Number(config.build_version) || Date.now();
  const geojsonCache = new Map();
  const leafletLayerGroups = new Map(); // pub -> { paneName, parts: L.GeoJSON[], wms: L.TileLayer.WMS | null }
  const layerStatusText = new Map();
  const activeCategoryFilters = new Map(); // pub -> Set<string>
  const expandedOpacity = new Set();
  const collapsedGroups = new Set();
  let currentBasemap = config.default_basemap || "osm";
  let currentPopup = null;

  function applyAccentColor(hexCol) {
    const clean = String(hexCol || "").trim();
    if (!/^#[0-9a-fA-F]{6}$/.test(clean)) return;
    const rootStyle = document.documentElement.style;
    rootStyle.setProperty("--primary", clean);
    rootStyle.setProperty("--primary-hover", clean);
    const r = parseInt(clean.slice(1, 3), 16);
    const g = parseInt(clean.slice(3, 5), 16);
    const b = parseInt(clean.slice(5, 7), 16);
    rootStyle.setProperty("--primary-soft", "rgba(" + r + "," + g + "," + b + ",0.12)");
    rootStyle.setProperty("--primary-ring", "rgba(" + r + "," + g + "," + b + ",0.22)");
  }

  function applyUiPreferences() {
    const htmlEl = document.documentElement;
    const theme = config.ui_theme || "modern";
    htmlEl.setAttribute("data-theme", theme);
    htmlEl.setAttribute("data-font-scale", config.font_scale || "normal");
    htmlEl.setAttribute("data-sidebar-pos", config.sidebar_position || "left");
    htmlEl.setAttribute("data-engine", "leaflet");
    if (theme === "dark") htmlEl.classList.add("dark-mode");
    applyAccentColor(config.accent_color || "#2563EB");
  }
  applyUiPreferences();

  const modeBadge = document.getElementById("mode-badge");
  if (modeBadge) {
    modeBadge.textContent = config.mode === "geoserver" ? "GeoServer Live" : "Autonome";
  }

  const basemapSel = document.getElementById("basemap-select");
  const basemapSelMobile = document.getElementById("basemap-select-mobile");
  const initialBm = BASEMAPS[currentBasemap] !== undefined ? currentBasemap : "osm";
  currentBasemap = initialBm;
  if (basemapSel) basemapSel.value = initialBm;
  if (basemapSelMobile) basemapSelMobile.value = initialBm;

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg, durationMs) {
    const toast = document.getElementById("sync-toast");
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.remove("hidden");
    clearTimeout(window.__geosyncToastTimer);
    window.__geosyncToastTimer = setTimeout(() => toast.classList.add("hidden"), durationMs || 2600);
  }

  // --- Map initialization (preferCanvas for smooth rendering of large vector datasets) ---
  const map = L.map("map", {
    center: [14, 0],
    zoom: 3,
    zoomControl: false,
    preferCanvas: true
  });
  L.control.zoom({ position: "topright" }).addTo(map);
  L.control.scale({ metric: true, imperial: false, position: "bottomright" }).addTo(map);

  const labelPane = map.createPane("label-pane");
  labelPane.style.zIndex = "620";
  labelPane.style.pointerEvents = "none";
  const highlightPane = map.createPane("highlight-pane");
  highlightPane.style.zIndex = "640";
  const measurePane = map.createPane("measure-pane");
  measurePane.style.zIndex = "650";
  const highlightRenderer = L.canvas({ pane: "highlight-pane", padding: 0.5 });
  const labelCandidates = new Map(); // pub -> [{ latlng, text, style }]
  const leafletLabelLayer = L.layerGroup().addTo(map);

  let basemapLayer = null;
  let basemapRefLayer = null;

  function applyLeafletBasemap(key) {
    if (basemapLayer) { map.removeLayer(basemapLayer); basemapLayer = null; }
    if (basemapRefLayer) { map.removeLayer(basemapRefLayer); basemapRefLayer = null; }
    const bm = BASEMAPS[key];
    if (bm && Array.isArray(bm.tiles) && bm.tiles.length) {
      basemapLayer = L.tileLayer(bm.tiles[0], { attribution: bm.attribution || "", maxZoom: 20, crossOrigin: "anonymous" }).addTo(map);
      if (Array.isArray(bm.refTiles) && bm.refTiles.length) {
        basemapRefLayer = L.tileLayer(bm.refTiles[0], { attribution: bm.attribution || "", maxZoom: 20, crossOrigin: "anonymous" }).addTo(map);
      }
    }
  }
  applyLeafletBasemap(currentBasemap);

  // Hash state (#z/lat/lng)
  function parseInitialHash() {
    try {
      const h = (window.location.hash || "").replace(/^#/, "");
      const parts = h.split("/");
      if (parts.length === 3) {
        const z = Number(parts[0]), lat = Number(parts[1]), lng = Number(parts[2]);
        if (Number.isFinite(z) && Number.isFinite(lat) && Number.isFinite(lng) && z >= 0 && z <= 22) {
          return { center: [lat, lng], zoom: z };
        }
      }
    } catch (_err) {
      /* ignore invalid hash */
    }
    return null;
  }
  const initialHashView = parseInitialHash();
  if (initialHashView) {
    map.setView(initialHashView.center, initialHashView.zoom);
  }
  let hashTimer = null;
  map.on("moveend", () => {
    clearTimeout(hashTimer);
    hashTimer = setTimeout(() => {
      if (window.location.protocol === "file:") return;
      try {
        const c = map.getCenter();
        const nextHash = "#" + map.getZoom().toFixed(2) + "/" + c.lat.toFixed(5) + "/" + c.lng.toFixed(5);
        if (window.location.hash !== nextHash) {
          history.replaceState(null, "", nextHash);
        }
      } catch (_err) {
        /* ignore history errors */
      }
    }, 350);
  });

  // Coords bar
  let lastPointerLng = null;
  let lastPointerLat = null;
  function refreshCoordsBar() {
    const coordsEl = document.getElementById("coords-bar");
    if (!coordsEl) return;
    const zTxt = "Z " + map.getZoom().toFixed(1);
    if (lastPointerLng !== null && lastPointerLat !== null) {
      coordsEl.textContent = "Lon: " + lastPointerLng + " · Lat: " + lastPointerLat + " · " + zTxt;
    } else {
      coordsEl.textContent = "Lon: — · Lat: — · " + zTxt;
    }
  }
  map.on("mousemove", (e) => {
    lastPointerLng = e.latlng.lng.toFixed(5);
    lastPointerLat = e.latlng.lat.toFixed(5);
    refreshCoordsBar();
  });
  map.on("zoomend", refreshCoordsBar);

  // --- Feature Highlight ---
  const highlightLayer = L.geoJSON(null, {
    pane: "highlight-pane",
    renderer: highlightRenderer,
    style: () => ({
      color: "#F59E0B",
      weight: 3.5,
      opacity: 1,
      fillColor: "#F59E0B",
      fillOpacity: 0.28
    }),
    pointToLayer: (_feat, latlng) => L.circleMarker(latlng, {
      pane: "highlight-pane",
      renderer: highlightRenderer,
      radius: 9,
      color: "#FFFFFF",
      weight: 2.5,
      fillColor: "#F59E0B",
      fillOpacity: 0.9
    })
  }).addTo(map);

  function clearHighlight() {
    highlightLayer.clearLayers();
  }

  function highlightFeatureGeometry(geom) {
    highlightLayer.clearLayers();
    if (!geom || !geom.type) return;
    try {
      highlightLayer.addData({ type: "Feature", geometry: geom, properties: {} });
    } catch (_err) {
      /* ignore malformed geometry */
    }
  }

  // --- Symbology & MapLibre Filter Expression Evaluator ---
  function evalFilterOperand(op, feat) {
    if (!Array.isArray(op)) return op;
    const fn = op[0];
    const props = (feat && feat.properties) || {};
    if (fn === "get") return props[op[1]];
    if (fn === "coalesce") {
      for (let i = 1; i < op.length; i++) {
        const v = evalFilterOperand(op[i], feat);
        if (v !== null && v !== undefined) return v;
      }
      return null;
    }
    if (fn === "to-string") return String(evalFilterOperand(op[1], feat) ?? "");
    if (fn === "to-number") return Number(evalFilterOperand(op[1], feat));
    if (fn === "has") return Object.prototype.hasOwnProperty.call(props, op[1]) && props[op[1]] !== null && props[op[1]] !== undefined;
    if (fn === "geometry-type") return feat && feat.geometry ? feat.geometry.type : "";
    return evalFilterExpr(op, feat);
  }

  function evalFilterExpr(expr, feat) {
    if (!Array.isArray(expr) || expr.length === 0) return true;
    const fn = expr[0];
    if (fn === "all") return expr.slice(1).every((sub) => Boolean(evalFilterExpr(sub, feat)));
    if (fn === "any") return expr.slice(1).some((sub) => Boolean(evalFilterExpr(sub, feat)));
    if (fn === "!") return !Boolean(evalFilterExpr(expr[1], feat));
    if (fn === "has") return Boolean(evalFilterOperand(expr, feat));
    if (fn === "==") return evalFilterOperand(expr[1], feat) == evalFilterOperand(expr[2], feat); // eslint-disable-line eqeqeq
    if (fn === "!=") return evalFilterOperand(expr[1], feat) != evalFilterOperand(expr[2], feat); // eslint-disable-line eqeqeq
    if (fn === ">") return Number(evalFilterOperand(expr[1], feat)) > Number(evalFilterOperand(expr[2], feat));
    if (fn === ">=") return Number(evalFilterOperand(expr[1], feat)) >= Number(evalFilterOperand(expr[2], feat));
    if (fn === "<") return Number(evalFilterOperand(expr[1], feat)) < Number(evalFilterOperand(expr[2], feat));
    if (fn === "<=") return Number(evalFilterOperand(expr[1], feat)) <= Number(evalFilterOperand(expr[2], feat));
    if (fn === "in") {
      const needle = evalFilterOperand(expr[1], feat);
      const hay = evalFilterOperand(expr[2], feat);
      if (Array.isArray(hay)) return hay.includes(needle);
      return expr.slice(2).map((x) => evalFilterOperand(x, feat)).includes(needle);
    }
    return true;
  }

  function resolveFeatureSymbol(layer, feat) {
    const st = layer.style || {};
    const defSym = st.default_symbol || st.symbol || {};
    const props = (feat && feat.properties) || {};
    if (st.renderer === "categorized" && st.field && Array.isArray(st.categories)) {
      const raw = String(props[st.field] ?? "");
      for (const cat of st.categories) {
        if (String(cat.value ?? "") === raw) {
          return Object.assign({}, defSym, cat.symbol || {});
        }
      }
      return defSym;
    }
    if (st.renderer === "graduated" && st.field && Array.isArray(st.ranges)) {
      const num = Number(props[st.field]);
      if (Number.isFinite(num)) {
        for (let rIdx = 0; rIdx < st.ranges.length; rIdx++) {
          const rng = st.ranges[rIdx];
          const lo = Number(rng.lower);
          const hi = Number(rng.upper);
          if ((rIdx === 0 ? num >= lo : num > lo) && num <= hi) {
            return Object.assign({}, defSym, rng.symbol || {});
          }
        }
      }
      return defSym;
    }
    if (st.renderer === "rule_based" && Array.isArray(st.rules)) {
      let elseSym = defSym;
      for (const rule of st.rules) {
        if (rule.is_else || !Array.isArray(rule.filter)) {
          elseSym = Object.assign({}, defSym, rule.symbol || {});
        } else if (evalFilterExpr(rule.filter, feat)) {
          return Object.assign({}, defSym, rule.symbol || {});
        }
      }
      return elseSym;
    }
    return st.symbol || defSym;
  }

  function featureMatchesActiveLegendFilter(layer, feat) {
    const st = layer.style || {};
    const selected = activeCategoryFilters.get(layer.published_name);
    if (!selected || selected.size === 0 || !st.field) return true;
    const props = (feat && feat.properties) || {};
    return selected.has(String(props[st.field] ?? ""));
  }

  function buildLeafletStyleForFeature(layer, feat, passIdx) {
    const sym = resolveFeatureSymbol(layer, feat);
    if (sym && sym.line_wave && String(layer.geometry_type || "").toLowerCase().includes("line")) {
      return { color: sym.stroke_color || "#0C64FF", weight: 1, opacity: 0, fillOpacity: 0 };
    }
    const layerOp = typeof layer.opacity === "number" ? layer.opacity : 1.0;
    const passes = Array.isArray(sym.stroke_layers) ? sym.stroke_layers : [];
    const hasFill = sym.has_fill !== false && Number(sym.fill_opacity ?? 0.78) > 0.001;
    const fillOp = (passIdx && passIdx > 0) ? 0 : (hasFill ? Math.max(0, Math.min(1, Number(sym.fill_opacity ?? 0.78) * layerOp)) : 0);
    if (typeof passIdx === "number" && passes.length > 0) {
      if (passIdx >= passes.length) {
        return { opacity: 0, weight: 0, fillOpacity: fillOp, fillColor: sym.fill_color || "#3B82F6" };
      }
      const sl = passes[passIdx];
      const op = Math.max(0, Math.min(1, Number(sl.opacity ?? 1.0) * layerOp));
      const dash = Array.isArray(sl.dash) && sl.dash.length >= 2 ? sl.dash.map((n) => Math.max(1, Math.round(n * 3))).join(" ") : null;
      return {
        color: sl.color || "#1E3A8A",
        weight: Math.max(0.5, Number(sl.width ?? 1.5)),
        opacity: op,
        fillColor: sym.fill_color || "#3B82F6",
        fillOpacity: fillOp,
        dashArray: dash,
        lineCap: sl.cap || "round",
        lineJoin: sl.join || "round"
      };
    }
    const hasStroke = sym.has_stroke !== false && Number(sym.stroke_opacity ?? 1.0) > 0.001 && Number(sym.stroke_width ?? 1.5) > 0;
    const strokeOp = hasStroke ? Math.max(0, Math.min(1, Number(sym.stroke_opacity ?? 1.0) * layerOp)) : 0;
    const dash = Array.isArray(sym.line_dash) && sym.line_dash.length >= 2 ? sym.line_dash.map((n) => Math.max(1, Math.round(n * 3))).join(" ") : null;
    return {
      color: sym.stroke_color || "#1E3A8A",
      weight: hasStroke ? Math.max(0.5, Number(sym.stroke_width ?? 1.5)) : 0,
      opacity: strokeOp,
      fillColor: sym.fill_color || "#3B82F6",
      fillOpacity: fillOp,
      dashArray: dash,
      lineCap: sym.line_cap || "round",
      lineJoin: sym.line_join || "round"
    };
  }

  // --- Geometry & feature helpers ---
  function computeFeatureCenter(geom) {
    if (!geom) return null;
    if (geom.type === "Point") return geom.coordinates;
    const flat = [];
    function walk(arr) {
      if (!Array.isArray(arr) || arr.length === 0) return;
      if (typeof arr[0] === "number") flat.push(arr);
      else for (const sub of arr) walk(sub);
    }
    walk(geom.coordinates);
    if (!flat.length) return null;
    let sx = 0, sy = 0;
    for (const c of flat) { sx += c[0]; sy += c[1]; }
    return [sx / flat.length, sy / flat.length];
  }

  function computeFeatureBounds(geom) {
    if (!geom) return null;
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    function walk(arr) {
      if (!Array.isArray(arr) || arr.length === 0) return;
      if (typeof arr[0] === "number") {
        if (arr[0] < minX) minX = arr[0];
        if (arr[1] < minY) minY = arr[1];
        if (arr[0] > maxX) maxX = arr[0];
        if (arr[1] > maxY) maxY = arr[1];
      } else {
        for (const sub of arr) walk(sub);
      }
    }
    walk(geom.coordinates);
    if (!Number.isFinite(minX)) return null;
    return [minX, minY, maxX, maxY];
  }

  function flyToGeometry(geom) {
    if (!geom) return;
    const b = computeFeatureBounds(geom);
    if (b && (Math.abs(b[2] - b[0]) > 1e-5 || Math.abs(b[3] - b[1]) > 1e-5)) {
      map.fitBounds([[b[1], b[0]], [b[3], b[2]]], { padding: [54, 54], maxZoom: 17 });
      return;
    }
    const c = computeFeatureCenter(geom);
    if (c) map.flyTo([c[1], c[0]], Math.max(map.getZoom(), 15), { duration: 0.65 });
  }

  // --- Add layers & panes ---
  function layerUrlsFor(layer) {
    if (Array.isArray(layer.data_urls) && layer.data_urls.length) return layer.data_urls;
    if (layer.data_url) return [layer.data_url];
    return [];
  }

  function applyLayerOrder() {
    const orderedBottomToTop = [...(config.layers || [])].reverse();
    orderedBottomToTop.forEach((layer, idx) => {
      const entry = leafletLayerGroups.get(layer.published_name);
      if (!entry) return;
      const pane = map.getPane(entry.paneName);
      if (pane) pane.style.zIndex = String(410 + idx * 5);
    });
  }

  function ringSignedArea(ring) {
    if (!Array.isArray(ring) || ring.length < 3) return 0;
    let sum = 0;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const xi = Number(ring[i][0]) || 0;
      const yi = Number(ring[i][1]) || 0;
      const xj = Number(ring[j][0]) || 0;
      const yj = Number(ring[j][1]) || 0;
      sum += xj * yi - xi * yj;
    }
    return sum * 0.5;
  }

  function pointInRing(pt, ring) {
    const x = pt[0], y = pt[1];
    let inside = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const xi = ring[i][0], yi = ring[i][1];
      const xj = ring[j][0], yj = ring[j][1];
      const intersects = ((yi > y) !== (yj > y)) && (x < ((xj - xi) * (y - yi)) / ((yj - yi) || 1e-15) + xi);
      if (intersects) inside = !inside;
    }
    return inside;
  }

  function findInteriorPoint(ring) {
    if (!Array.isArray(ring) || ring.length === 0) return null;
    if (ring.length < 3) return ring[0];
    let areaAcc = 0, cx = 0, cy = 0;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const xi = Number(ring[i][0]), yi = Number(ring[i][1]);
      const xj = Number(ring[j][0]), yj = Number(ring[j][1]);
      if (!Number.isFinite(xi) || !Number.isFinite(yi) || !Number.isFinite(xj) || !Number.isFinite(yj)) continue;
      const f = xj * yi - xi * yj;
      areaAcc += f; cx += (xj + xi) * f; cy += (yj + yi) * f;
    }
    if (Math.abs(areaAcc) >= 1e-12) {
      const cand = [cx / (3 * areaAcc), cy / (3 * areaAcc)];
      if (Number.isFinite(cand[0]) && Number.isFinite(cand[1]) && pointInRing(cand, ring)) return cand;
    }
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const p of ring) {
      if (p[0] < minX) minX = p[0]; if (p[1] < minY) minY = p[1];
      if (p[0] > maxX) maxX = p[0]; if (p[1] > maxY) maxY = p[1];
    }
    for (const frac of [0.5, 0.25, 0.75]) {
      const sy = minY + (maxY - minY) * frac;
      const xs = [];
      for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        const xi = ring[i][0], yi = ring[i][1], xj = ring[j][0], yj = ring[j][1];
        if ((yi <= sy && yj > sy) || (yj <= sy && yi > sy)) xs.push(xi + ((sy - yi) * (xj - xi)) / (yj - yi));
      }
      xs.sort((a, b) => a - b);
      let bestMid = null, bestSpan = -1;
      for (let k = 0; k + 1 < xs.length; k += 2) {
        const span = xs[k + 1] - xs[k];
        if (span > bestSpan) { bestSpan = span; bestMid = (xs[k] + xs[k + 1]) * 0.5; }
      }
      if (bestMid !== null && pointInRing([bestMid, sy], ring)) return [bestMid, sy];
    }
    return [(minX + maxX) * 0.5, (minY + maxY) * 0.5];
  }

  function computeFeatureLabelAnchor(geom) {
    if (!geom || !geom.coordinates) return null;
    if (geom.type === "Point") return geom.coordinates;
    if (geom.type === "MultiPoint" && geom.coordinates.length) return geom.coordinates[0];
    if (geom.type === "LineString" && geom.coordinates.length) return geom.coordinates[Math.floor(geom.coordinates.length / 2)];
    if (geom.type === "MultiLineString" && geom.coordinates.length && geom.coordinates[0].length) {
      const l = geom.coordinates[0];
      return l[Math.floor(l.length / 2)];
    }
    if (geom.type === "Polygon") return findInteriorPoint(geom.coordinates[0]);
    if (geom.type === "MultiPolygon") {
      let bestRing = null, bestArea = -1;
      for (const poly of geom.coordinates) {
        if (!Array.isArray(poly) || !poly.length) continue;
        const a = Math.abs(ringSignedArea(poly[0]));
        if (a > bestArea) { bestArea = a; bestRing = poly[0]; }
      }
      return bestRing ? findInteriorPoint(bestRing) : null;
    }
    return null;
  }

  function buildHaloTextShadow(haloCol, haloW) {
    if (!(haloW > 0)) return "none";
    const c = escapeHtml(haloCol || "#FFFFFF");
    const r = Math.max(1, Math.min(3, Math.round(haloW)));
    const pts = [];
    for (let dx = -r; dx <= r; dx++) {
      for (let dy = -r; dy <= r; dy++) {
        if (dx !== 0 || dy !== 0) pts.push(dx + "px " + dy + "px 0 " + c);
      }
    }
    return pts.join(",");
  }

  let labelRefreshTimer = null;
  function refreshLeafletLabels() {
    leafletLabelLayer.clearLayers();
    const viewBounds = map.getBounds().pad(0.08);
    const placedBoxes = [];

    for (const layer of config.layers || []) {
      if (layer.visible === false || layer.mode !== "geojson") continue;
      const st = layer.style || {};
      if (!st.labels || !st.labels.enabled || !st.labels.field) continue;
      const cands = labelCandidates.get(layer.published_name) || [];
      if (!cands.length) continue;

      const lblSize = Math.max(9, Math.min(24, Number(st.labels.size || 11)));
      const lblCol = escapeHtml(st.labels.color || "#0F172A");
      const fontFamily = st.labels.font_family ? escapeHtml(st.labels.font_family) + ",sans-serif" : "inherit";
      const fontWeight = st.labels.bold ? "700" : "600";
      const fontStyle = st.labels.italic ? "italic" : "normal";
      const haloW = typeof st.labels.halo_width === "number" ? st.labels.halo_width : 1.5;
      const shadowCss = buildHaloTextShadow(st.labels.halo_color || "#FFFFFF", haloW);
      const selectedCats = activeCategoryFilters.get(layer.published_name);

      for (const item of cands) {
        if (!viewBounds.contains(item.latlng)) continue;
        if (selectedCats && selectedCats.size > 0 && st.field && !selectedCats.has(item.catVal)) continue;

        const pt = map.latLngToLayerPoint(item.latlng);
        const halfW = item.text.length * lblSize * 0.34 + 6;
        const halfH = lblSize * 0.72 + 4;
        const box = [pt.x - halfW, pt.y - halfH, pt.x + halfW, pt.y + halfH];
        if (placedBoxes.some((b) => !(box[2] < b[0] || box[0] > b[2] || box[3] < b[1] || box[1] > b[3]))) {
          continue;
        }
        placedBoxes.push(box);

        const css =
          "color:" + lblCol +
          ";font-size:" + lblSize + "px" +
          ";font-family:" + fontFamily +
          ";font-weight:" + fontWeight +
          ";font-style:" + fontStyle +
          ";text-shadow:" + shadowCss + ";";

        L.marker(item.latlng, {
          pane: "label-pane",
          interactive: false,
          icon: L.divIcon({
            className: "leaflet-gs-div-label",
            html: '<span style="' + css + '">' + escapeHtml(item.text) + "</span>",
            iconSize: null
          })
        }).addTo(leafletLabelLayer);
      }
    }
  }

  function scheduleLeafletLabels() {
    clearTimeout(labelRefreshTimer);
    labelRefreshTimer = setTimeout(refreshLeafletLabels, 70);
  }
  map.on("moveend", scheduleLeafletLabels);
  map.on("zoomend", scheduleLeafletLabels);

  function applyLayerVisibility(layer, visible) {
    layer.visible = visible;
    const entry = leafletLayerGroups.get(layer.published_name);
    if (!entry) return;
    for (const part of entry.parts) {
      if (visible && !map.hasLayer(part)) part.addTo(map);
      else if (!visible && map.hasLayer(part)) map.removeLayer(part);
    }
    if (entry.wms) {
      if (visible && !map.hasLayer(entry.wms)) entry.wms.addTo(map);
      else if (!visible && map.hasLayer(entry.wms)) map.removeLayer(entry.wms);
    }
    if (entry.image) {
      if (visible && !map.hasLayer(entry.image)) entry.image.addTo(map);
      else if (!visible && map.hasLayer(entry.image)) map.removeLayer(entry.image);
    }
    scheduleLeafletLabels();
    scheduleDecorationRedraw();
  }

  function applyLayerOpacity(layer, opacity) {
    layer.opacity = opacity;
    const entry = leafletLayerGroups.get(layer.published_name);
    if (!entry) return;
    if (entry.wms && typeof entry.wms.setOpacity === "function") {
      entry.wms.setOpacity(opacity);
    }
    if (entry.image && typeof entry.image.setOpacity === "function") {
      entry.image.setOpacity(opacity);
    }
    for (const part of entry.parts) {
      if (typeof part.eachLayer === "function") {
        part.eachLayer((sub) => {
          if (typeof sub.eachLayer === "function") {
            sub.eachLayer((leaf) => {
              if (typeof leaf.setOpacity === "function") {
                leaf.setOpacity(opacity);
              } else if (typeof leaf.setStyle === "function" && leaf.feature) {
                leaf.setStyle(buildLeafletStyleForFeature(layer, leaf.feature, leaf._geosyncPassIdx));
              }
            });
          } else if (typeof sub.setOpacity === "function") {
            sub.setOpacity(opacity);
          } else if (typeof sub.setStyle === "function" && sub.feature) {
            sub.setStyle(buildLeafletStyleForFeature(layer, sub.feature, sub._geosyncPassIdx));
          }
        });
      }
    }
    scheduleDecorationRedraw();
  }

  function toggleCategoryFilter(layer, catVal) {
    const pub = layer.published_name;
    let set = activeCategoryFilters.get(pub);
    if (!set) {
      set = new Set();
      activeCategoryFilters.set(pub, set);
    }
    const key = String(catVal ?? "");
    if (set.has(key)) set.delete(key);
    else set.add(key);
    if (set.size === 0) activeCategoryFilters.delete(pub);

    const entry = leafletLayerGroups.get(pub);
    if (entry) {
      for (const part of entry.parts) {
        part.eachLayer((sub) => {
          if (!sub.feature && typeof sub.eachLayer !== "function") return;
          const applyOne = (leaf) => {
            if (!leaf.feature) return;
            const visible = featureMatchesActiveLegendFilter(layer, leaf.feature);
            if (typeof leaf.setStyle === "function") {
              const st = buildLeafletStyleForFeature(layer, leaf.feature, leaf._geosyncPassIdx);
              leaf.setStyle(visible ? st : { opacity: 0, fillOpacity: 0 });
            } else if (typeof leaf.setOpacity === "function") {
              leaf.setOpacity(visible ? (typeof layer.opacity === "number" ? layer.opacity : 1) : 0);
            }
          };
          if (typeof sub.eachLayer === "function") sub.eachLayer(applyOne);
          else applyOne(sub);
        });
      }
    }
    renderSidebar();
    scheduleLeafletLabels();
    scheduleDecorationRedraw();
  }

  function moveLayerInOrder(fromIdx, toIdx) {
    const arr = config.layers || [];
    if (fromIdx < 0 || fromIdx >= arr.length || toIdx < 0 || toIdx >= arr.length || fromIdx === toIdx) return;
    const [moved] = arr.splice(fromIdx, 1);
    arr.splice(toIdx, 0, moved);
    applyLayerOrder();
    renderSidebar();
  }

  let pendingClickRecords = [];
  let clickFlushScheduled = false;

  function queueClickedFeature(latlng, record) {
    if (measureMode) {
      measurePts.push([latlng.lng, latlng.lat]);
      updateMeasureDisplay();
      return;
    }
    pendingClickRecords.push(record);
    if (!clickFlushScheduled) {
      clickFlushScheduled = true;
      setTimeout(() => {
        const batch = pendingClickRecords.slice();
        pendingClickRecords = [];
        clickFlushScheduled = false;
        if (batch.length > 0) {
          openFeatureInfo([latlng.lng, latlng.lat], batch);
        }
      }, 20);
    }
  }

  function buildGeoJsonPartLayer(layer, gj, paneName, canvasRenderer) {
    const st = layer.style || {};
    const layerOp = typeof layer.opacity === "number" ? layer.opacity : 1.0;
    const cands = labelCandidates.get(layer.published_name) || [];

    const part = L.geoJSON(gj, {
      pane: paneName,
      renderer: canvasRenderer,
      style: (feat) => buildLeafletStyleForFeature(layer, feat),
      pointToLayer: (feat, latlng) => {
        const sym = resolveFeatureSymbol(layer, feat);
        if (typeof sym.marker_icon === "string" && sym.marker_icon.startsWith("data:image/png;base64,")) {
          const rad = Math.max(8, Math.min(36, Number(sym.radius || 7) * 2.4));
          return L.marker(latlng, {
            pane: paneName,
            opacity: layerOp,
            icon: L.icon({
              iconUrl: sym.marker_icon,
              iconSize: [rad, rad],
              iconAnchor: [rad / 2, rad / 2]
            })
          });
        }
        const shape = String(sym.marker_shape || "circle").toLowerCase();
        if (shape !== "circle") {
          const r = Math.max(4, Math.min(28, Number(sym.radius || 6)));
          const sw = (sym.has_stroke === false || Number(sym.stroke_opacity ?? 1) <= 0.001 || Number(sym.stroke_width ?? 1.2) <= 0)
            ? 0
            : Math.max(0.8, Math.min(4, Number(sym.stroke_width ?? 1.2)));
          const dim = Math.ceil((r + sw + 2) * 2);
          const cx = dim / 2;
          const cy = dim / 2;
          const hasFill = sym.has_fill !== false && Number(sym.fill_opacity ?? 1) > 0.001 && shape !== "cross" && shape !== "x";
          const fillAttr = hasFill ? ('fill="' + escapeHtml(sym.fill_color || "#3B82F6") + '" fill-opacity="' + (Math.max(0, Math.min(1, Number(sym.fill_opacity ?? 1))) * layerOp).toFixed(2) + '"') : 'fill="none"';
          const effSw = (shape === "cross" || shape === "x") ? Math.max(1.8, sw || 1.8) : sw;
          const strokeAttr = effSw > 0
            ? ('stroke="' + escapeHtml(sym.stroke_color || "#FFFFFF") + '" stroke-width="' + effSw.toFixed(2) + '" stroke-opacity="' + (Math.max(0, Math.min(1, Number(sym.stroke_opacity ?? 1))) * layerOp).toFixed(2) + '" stroke-linejoin="round" stroke-linecap="round"')
            : 'stroke="none"';
          let svgShape = "";
          if (shape === "square") {
            svgShape = '<rect x="' + (cx - r).toFixed(1) + '" y="' + (cy - r).toFixed(1) + '" width="' + (r * 2).toFixed(1) + '" height="' + (r * 2).toFixed(1) + '" ' + fillAttr + ' ' + strokeAttr + '/>';
          } else if (shape === "diamond") {
            svgShape = '<polygon points="' + cx.toFixed(1) + ',' + (cy - r).toFixed(1) + ' ' + (cx + r).toFixed(1) + ',' + cy.toFixed(1) + ' ' + cx.toFixed(1) + ',' + (cy + r).toFixed(1) + ' ' + (cx - r).toFixed(1) + ',' + cy.toFixed(1) + '" ' + fillAttr + ' ' + strokeAttr + '/>';
          } else if (shape === "triangle") {
            svgShape = '<polygon points="' + cx.toFixed(1) + ',' + (cy - r).toFixed(1) + ' ' + (cx + r * 0.92).toFixed(1) + ',' + (cy + r * 0.82).toFixed(1) + ' ' + (cx - r * 0.92).toFixed(1) + ',' + (cy + r * 0.82).toFixed(1) + '" ' + fillAttr + ' ' + strokeAttr + '/>';
          } else if (shape === "star") {
            const pts = [];
            for (let i = 0; i < 10; i++) {
              const rad = i % 2 === 0 ? r : r * 0.45;
              const a = -Math.PI / 2 + (i * Math.PI) / 5;
              pts.push((cx + Math.cos(a) * rad).toFixed(1) + "," + (cy + Math.sin(a) * rad).toFixed(1));
            }
            svgShape = '<polygon points="' + pts.join(" ") + '" ' + fillAttr + ' ' + strokeAttr + '/>';
          } else if (shape === "cross") {
            svgShape = '<path d="M' + (cx - r).toFixed(1) + ',' + cy.toFixed(1) + ' H' + (cx + r).toFixed(1) + ' M' + cx.toFixed(1) + ',' + (cy - r).toFixed(1) + ' V' + (cy + r).toFixed(1) + '" fill="none" ' + strokeAttr + '/>';
          } else if (shape === "x") {
            const d = r * 0.78;
            svgShape = '<path d="M' + (cx - d).toFixed(1) + ',' + (cy - d).toFixed(1) + ' L' + (cx + d).toFixed(1) + ',' + (cy + d).toFixed(1) + ' M' + (cx + d).toFixed(1) + ',' + (cy - d).toFixed(1) + ' L' + (cx - d).toFixed(1) + ',' + (cy + d).toFixed(1) + '" fill="none" ' + strokeAttr + '/>';
          }
          return L.marker(latlng, {
            pane: paneName,
            icon: L.divIcon({
              className: "geosync-svg-marker",
              html: '<svg width="' + dim + '" height="' + dim + '" viewBox="0 0 ' + dim + ' ' + dim + '">' + svgShape + '</svg>',
              iconSize: [dim, dim],
              iconAnchor: [dim / 2, dim / 2]
            })
          });
        }
        const s = buildLeafletStyleForFeature(layer, feat);
        return L.circleMarker(latlng, Object.assign(s, {
          pane: paneName,
          renderer: canvasRenderer,
          radius: Math.max(3, Number(sym.radius || 6))
        }));
      },
      onEachFeature: (feat, leafletSub) => {
        if (st.labels && st.labels.enabled && st.labels.field) {
          const lblVal = feat && feat.properties ? feat.properties[st.labels.field] : "";
          if (lblVal !== null && lblVal !== undefined && String(lblVal).trim() !== "") {
            const anchorLL = computeFeatureLabelAnchor(feat.geometry);
            if (anchorLL) {
              cands.push({
                latlng: L.latLng(anchorLL[1], anchorLL[0]),
                text: String(lblVal).trim(),
                catVal: st.field && feat.properties ? String(feat.properties[st.field] ?? "") : ""
              });
            }
          }
        }
        leafletSub.on("click", (ev) => {
          L.DomEvent.stopPropagation(ev);
          if (!featureMatchesActiveLegendFilter(layer, feat)) return;
          queueClickedFeature(ev.latlng, {
            layerName: layer.name,
            layerObj: layer,
            geometry: feat.geometry,
            properties: feat.properties || {}
          });
        });
      }
    });
    const grp = L.layerGroup();
    const baseSt = layer.style || {};
    const allSyms = [baseSt.symbol, baseSt.default_symbol];
    if (Array.isArray(baseSt.categories)) for (const c of baseSt.categories) allSyms.push(c && c.symbol);
    if (Array.isArray(baseSt.ranges)) for (const r of baseSt.ranges) allSyms.push(r && r.symbol);
    if (Array.isArray(baseSt.rules)) for (const r of baseSt.rules) allSyms.push(r && r.symbol);
    const maxPasses = Math.min(4, Math.max(1, allSyms.reduce((acc, s) => Math.max(acc, Array.isArray(s && s.stroke_layers) ? s.stroke_layers.length : 0), 0)));

    if (maxPasses > 1 && !String(layer.geometry_type || "").toLowerCase().includes("point")) {
      for (let pIdx = 0; pIdx < maxPasses - 1; pIdx++) {
        const bgPass = L.geoJSON(gj, {
          pane: paneName,
          renderer: canvasRenderer,
          interactive: false,
          style: (feat) => buildLeafletStyleForFeature(layer, feat, pIdx),
        });
        bgPass.eachLayer((leaf) => { leaf._geosyncPassIdx = pIdx; });
        grp.addLayer(bgPass);
      }
      part.eachLayer((leaf) => {
        leaf._geosyncPassIdx = maxPasses - 1;
        if (leaf.feature && typeof leaf.setStyle === "function") {
          leaf.setStyle(buildLeafletStyleForFeature(layer, leaf.feature, maxPasses - 1));
        }
      });
    }
    grp.addLayer(part);
    labelCandidates.set(layer.published_name, cands);
    scheduleDecorationRedraw();
    return grp;
  }

  // --- Leaflet Canvas Decoration Overlay (line markers, railway ticks, waves, polygon hatches) ---
  const decoImgCache = new Map();
  let decoCanvasEl = null;
  let decoRafId = null;

  function ensureDecoImage(uri) {
    if (!uri || typeof uri !== "string" || !uri.startsWith("data:image/")) return null;
    if (decoImgCache.has(uri)) return decoImgCache.get(uri);
    const img = new Image();
    img.onload = () => { scheduleDecorationRedraw(); };
    img.src = uri;
    decoImgCache.set(uri, img);
    return null;
  }

  function ensureDecoCanvas() {
    if (decoCanvasEl) return decoCanvasEl;
    const pName = "geosync_deco_pane";
    const pane = map.getPane(pName) || map.createPane(pName);
    pane.style.zIndex = "590";
    pane.style.pointerEvents = "none";
    const cv = document.createElement("canvas");
    cv.style.position = "absolute";
    cv.style.top = "0";
    cv.style.left = "0";
    cv.style.pointerEvents = "none";
    pane.appendChild(cv);
    decoCanvasEl = cv;
    map.on("moveend zoomend resize", scheduleDecorationRedraw);
    return cv;
  }

  function walkScreenPolyline(pts, spacing, cb) {
    let carry = spacing * 0.5;
    for (let i = 1; i < pts.length; i++) {
      const x0 = pts[i - 1][0], y0 = pts[i - 1][1];
      const x1 = pts[i][0], y1 = pts[i][1];
      const dx = x1 - x0, dy = y1 - y0;
      const segLen = Math.hypot(dx, dy);
      if (segLen < 0.5) continue;
      const angle = Math.atan2(dy, dx);
      let d = carry;
      while (d <= segLen) {
        const t = d / segLen;
        cb(x0 + dx * t, y0 + dy * t, angle);
        d += spacing;
      }
      carry = d - segLen;
    }
  }

  function drawLeafletLineDecorations() {
    const cv = ensureDecoCanvas();
    const size = map.getSize();
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const topLeft = map.containerPointToLayerPoint([0, 0]);
    L.DomUtil.setPosition(cv, topLeft);
    if (cv.width !== Math.round(size.x * dpr) || cv.height !== Math.round(size.y * dpr)) {
      cv.width = Math.round(size.x * dpr);
      cv.height = Math.round(size.y * dpr);
      cv.style.width = size.x + "px";
      cv.style.height = size.y + "px";
    }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, size.x, size.y);

    const ordered = [...(config.layers || [])].reverse();
    for (const layer of ordered) {
      if (layer.visible === false || layer.mode !== "geojson") continue;
      const gj = geojsonCache.get(layer.published_name);
      if (!gj || !Array.isArray(gj.features)) continue;
      const layerOp = typeof layer.opacity === "number" ? layer.opacity : 1.0;
      if (layerOp <= 0.001) continue;

      const projPt = (c) => {
        const cp = map.latLngToContainerPoint([c[1], c[0]]);
        return [cp.x, cp.y];
      };
      for (const feat of gj.features) {
        if (!featureMatchesActiveLegendFilter(layer, feat)) continue;
        const geom = feat.geometry;
        if (!geom || !geom.coordinates) continue;
        const sym = resolveFeatureSymbol(layer, feat);
        const hasWave = Boolean(sym.line_wave);
        const markers = Array.isArray(sym.line_markers) ? sym.line_markers : [];
        const hasTile = typeof sym.fill_pattern_tile === "string" && sym.fill_pattern_tile.startsWith("data:image/");
        if (!hasWave && markers.length === 0 && !hasTile) continue;

        const gt = String(geom.type || "").toLowerCase();
        if ((gt === "polygon" || gt === "multipolygon") && hasTile) {
          const img = ensureDecoImage(sym.fill_pattern_tile);
          if (img && img.complete && img.naturalWidth > 0) {
            const pat = ctx.createPattern(img, "repeat");
            if (pat) {
              const polys = gt === "polygon" ? [geom.coordinates] : geom.coordinates;
              ctx.save();
              ctx.globalAlpha = Number(sym.pattern_opacity ?? 1.0) * layerOp;
              ctx.beginPath();
              for (const poly of polys) {
                for (const ring of poly) {
                  ring.forEach((c, i) => {
                    const p = projPt(c);
                    if (i === 0) ctx.moveTo(p[0], p[1]);
                    else ctx.lineTo(p[0], p[1]);
                  });
                  ctx.closePath();
                }
              }
              ctx.fillStyle = pat;
              ctx.fill("evenodd");
              ctx.restore();
            }
          }
        }

        let lines = [];
        if (gt === "linestring") lines = [geom.coordinates];
        else if (gt === "multilinestring") lines = geom.coordinates;
        else if (gt === "polygon") lines = geom.coordinates;
        else if (gt === "multipolygon") for (const poly of geom.coordinates) for (const ring of poly) lines.push(ring);

        for (const rawLine of lines) {
          if (!Array.isArray(rawLine) || rawLine.length < 2) continue;
          const pts = rawLine.map(projPt);
          let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
          for (const p of pts) {
            if (p[0] < minX) minX = p[0]; if (p[1] < minY) minY = p[1];
            if (p[0] > maxX) maxX = p[0]; if (p[1] > maxY) maxY = p[1];
          }
          if (maxX < -40 || minX > size.x + 40 || maxY < -40 || minY > size.y + 40) continue;

          if (hasWave) {
            const wl = Math.max(8, Number(sym.wave_wavelength || 14));
            const amp = Math.max(1.2, Number(sym.wave_amplitude || 2.2));
            ctx.save();
            ctx.strokeStyle = sym.stroke_color || "#0C64FF";
            ctx.globalAlpha = Number(sym.stroke_opacity ?? 1.0) * layerOp;
            ctx.lineWidth = Math.max(1.0, Number(sym.stroke_width || 1.4));
            ctx.lineCap = "round";
            ctx.lineJoin = "round";
            ctx.beginPath();
            let dist = 0;
            ctx.moveTo(pts[0][0], pts[0][1]);
            for (let i = 1; i < pts.length; i++) {
              const x0 = pts[i - 1][0], y0 = pts[i - 1][1];
              const x1 = pts[i][0], y1 = pts[i][1];
              const seg = Math.hypot(x1 - x0, y1 - y0);
              if (seg < 0.5) continue;
              const nx = -(y1 - y0) / seg, ny = (x1 - x0) / seg;
              const steps = Math.max(1, Math.ceil(seg / 3));
              for (let s = 1; s <= steps; s++) {
                const t = s / steps;
                const d = dist + seg * t;
                const off = Math.sin((d / wl) * Math.PI * 2) * amp;
                ctx.lineTo(x0 + (x1 - x0) * t + nx * off, y0 + (y1 - y0) * t + ny * off);
              }
              dist += seg;
            }
            ctx.stroke();
            ctx.restore();
          }

          for (const lm of markers) {
            const spacing = Math.max(5, Number(lm.spacing || 12));
            const sz = Math.max(4, Number(lm.size || 8));
            const op = Number(lm.opacity ?? 1.0) * layerOp;
            const col = lm.stroke_color || lm.color || "#0F172A";
            const fillCol = lm.color || col;
            const sw = Math.max(0.8, Number(lm.stroke_width || 1.1));
            const img = lm.icon ? ensureDecoImage(lm.icon) : null;
            const useImg = img && img.complete && img.naturalWidth > 0;
            const pr = Math.max(1, Number(lm.pixel_ratio || 2));
            const extraRot = (Number(lm.angle || 0) * Math.PI) / 180;
            walkScreenPolyline(pts, spacing, (px, py, ang) => {
              if (px < -30 || px > size.x + 30 || py < -30 || py > size.y + 30) return;
              ctx.save();
              ctx.globalAlpha = op;
              ctx.translate(px, py);
              if (lm.rotate !== false) ctx.rotate(ang);
              if (useImg) {
                const iw = img.naturalWidth / pr;
                const ih = img.naturalHeight / pr;
                ctx.drawImage(img, -iw / 2, -ih / 2, iw, ih);
              } else {
                if (extraRot) ctx.rotate(extraRot);
                ctx.strokeStyle = col;
                ctx.fillStyle = fillCol;
                ctx.lineWidth = sw;
                ctx.lineCap = "round";
                if (lm.shape === "line" || lm.kind === "hash") {
                  ctx.beginPath(); ctx.moveTo(0, -sz / 2); ctx.lineTo(0, sz / 2); ctx.stroke();
                } else if (lm.shape === "arrow") {
                  ctx.beginPath(); ctx.moveTo(-sz * 0.4, -sz * 0.35); ctx.lineTo(sz * 0.4, 0); ctx.lineTo(-sz * 0.4, sz * 0.35); ctx.closePath(); ctx.fill();
                } else {
                  ctx.beginPath(); ctx.arc(0, 0, sz / 2.2, 0, Math.PI * 2); ctx.fill();
                }
              }
              ctx.restore();
            });
          }
        }
      }
    }
  }

  function scheduleDecorationRedraw() {
    if (decoRafId !== null) return;
    decoRafId = requestAnimationFrame(() => {
      decoRafId = null;
      drawLeafletLineDecorations();
    });
  }

  function resolveLeafletImageUrl(layer) {
    const inlineImgs = window.__GEOSYNC_IMAGES__ || {};
    if (window.location.protocol === "file:" && inlineImgs[layer.published_name]) {
      return inlineImgs[layer.published_name];
    }
    if (layer.data_url) {
      const sep = layer.data_url.includes("?") ? "&" : "?";
      return layer.data_url + sep + "_v=" + encodeURIComponent(config.build_version || syncVersion);
    }
    return inlineImgs[layer.published_name] || "";
  }

  function addDataLayersToMap() {
    const orderedBottomToTop = [...(config.layers || [])].reverse();
    orderedBottomToTop.forEach((layer, idx) => {
      const paneName = "pane_" + layer.published_name;
      const pane = map.getPane(paneName) || map.createPane(paneName);
      pane.style.zIndex = String(410 + idx * 5);
      const vis = layer.visible !== false;
      const opacity = typeof layer.opacity === "number" ? layer.opacity : 1.0;

      if (layer.mode === "wms") {
        const wmsLyr = L.tileLayer.wms(layer.wms_url, {
          layers: layer.wms_layer,
          format: "image/png",
          transparent: true,
          opacity: opacity,
          pane: paneName
        });
        if (vis) wmsLyr.addTo(map);
        leafletLayerGroups.set(layer.published_name, { paneName, renderer: null, parts: [], wms: wmsLyr, image: null });
      } else if (layer.mode === "image") {
        const b = Array.isArray(layer.bounds) && layer.bounds.length === 4 ? layer.bounds.map(Number) : null;
        if (b && b.every(Number.isFinite)) {
          const imgUrl = resolveLeafletImageUrl(layer);
          const imgLyr = L.imageOverlay(imgUrl, [[b[1], b[0]], [b[3], b[2]]], {
            opacity: opacity,
            pane: paneName,
            crossOrigin: "anonymous"
          });
          if (vis) imgLyr.addTo(map);
          leafletLayerGroups.set(layer.published_name, { paneName, renderer: null, parts: [], wms: null, image: imgLyr });
        } else {
          leafletLayerGroups.set(layer.published_name, { paneName, renderer: null, parts: [], wms: null, image: null });
        }
      } else {
        const renderer = L.canvas({ pane: paneName, padding: 0.5, tolerance: 6 });
        leafletLayerGroups.set(layer.published_name, { paneName, renderer, parts: [], wms: null, image: null });
      }
    });
  }

  // --- Progressive GeoJSON loader ---
  function setLayerStatus(pub, text) {
    if (text) layerStatusText.set(pub, text);
    else layerStatusText.delete(pub);
    const pill = document.querySelector('[data-status-layer="' + pub + '"]');
    if (!pill) return;
    if (text) {
      pill.textContent = text;
      pill.classList.remove("hidden");
    } else {
      pill.textContent = "";
      pill.classList.add("hidden");
    }
  }

  async function fetchGeoJsonResource(url, ver) {
    const sep = url.includes("?") ? "&" : "?";
    const resp = await fetch(url + sep + "_v=" + ver, { cache: "no-store" });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    if (url.toLowerCase().endsWith(".gz") && typeof DecompressionStream !== "undefined" && resp.body) {
      const ds = new DecompressionStream("gzip");
      const txt = await new Response(resp.body.pipeThrough(ds)).text();
      return JSON.parse(txt);
    }
    return await resp.json();
  }

  const embeddedData = window.__GEOSYNC_DATA__ || {};
  const dataVer = encodeURIComponent(config.build_version || Date.now());

  function attachGeoJsonPart(layer, gj) {
    const entry = leafletLayerGroups.get(layer.published_name);
    if (!entry) return;
    const partLayer = buildGeoJsonPartLayer(layer, gj, entry.paneName, entry.renderer);
    entry.parts.push(partLayer);
    if (layer.visible !== false) partLayer.addTo(map);
    scheduleLeafletLabels();
    scheduleDecorationRedraw();
  }

  function loadGeoJsonLayersProgressively() {
    const vecLayers = (config.layers || []).filter((l) => l.mode === "geojson" && layerUrlsFor(l).length > 0);
    const loadingBar = document.getElementById("loading-bar");
    const loadingFill = document.getElementById("loading-bar-fill");
    const totalParts = vecLayers.reduce((acc, l) => acc + layerUrlsFor(l).length, 0);
    let doneParts = 0;

    function tickProgress() {
      doneParts += 1;
      if (loadingBar && loadingFill && totalParts > 0) {
        const pct = Math.min(100, Math.round((doneParts / totalParts) * 100));
        loadingFill.style.width = pct + "%";
        if (doneParts >= totalParts) {
          setTimeout(() => loadingBar.classList.add("hidden"), 350);
        }
      }
    }

    if (loadingBar && loadingFill && totalParts > 0) {
      loadingFill.style.width = "6%";
      loadingBar.classList.remove("hidden");
    }

    for (const layer of vecLayers) {
      (async () => {
        const urls = layerUrlsFor(layer);
        if (window.location.protocol === "file:" && embeddedData[layer.published_name]) {
          const emb = embeddedData[layer.published_name];
          geojsonCache.set(layer.published_name, emb);
          attachGeoJsonPart(layer, emb);
          setLayerStatus(layer.published_name, "");
          for (let k = 0; k < urls.length; k++) tickProgress();
          return;
        }
        const partCount = urls.length;
        setLayerStatus(layer.published_name, partCount > 1 ? "0/" + partCount : "...");
        const allFeatures = [];
        try {
          for (let pIdx = 0; pIdx < partCount; pIdx++) {
            const gj = await fetchGeoJsonResource(urls[pIdx], dataVer);
            attachGeoJsonPart(layer, gj);
            if (partCount === 1) {
              geojsonCache.set(layer.published_name, gj);
            } else if (gj && Array.isArray(gj.features)) {
              allFeatures.push(...gj.features);
              geojsonCache.set(layer.published_name, { type: "FeatureCollection", features: allFeatures });
            }
            if (partCount > 1) setLayerStatus(layer.published_name, (pIdx + 1) + "/" + partCount);
            tickProgress();
          }
          setLayerStatus(layer.published_name, "");
        } catch (_err) {
          if (embeddedData[layer.published_name]) {
            const emb = embeddedData[layer.published_name];
            geojsonCache.set(layer.published_name, emb);
            attachGeoJsonPart(layer, emb);
            setLayerStatus(layer.published_name, "");
          } else {
            setLayerStatus(layer.published_name, "Erreur");
          }
          for (let k = 0; k < partCount; k++) tickProgress();
        }
      })();
    }
  }

  // --- Shared UI: Popups, Inspector, Attribute Table, Sidebar, Gallery, Measure, Search ---
  const HERO_TITLE_KEYS = [
    "nom", "name", "libelle", "libellé", "title", "titre", "designation", "désignation",
    "fonction", "type", "classe", "categorie", "catégorie", "commune", "localite",
    "localité", "label", "intitule", "intitulé", "code"
  ];

  function pickFeatureTitle(props, layerName) {
    if (!props || typeof props !== "object") return layerName;
    const entries = Object.entries(props).filter(([k]) => !k.startsWith("_"));
    for (const candidateKey of HERO_TITLE_KEYS) {
      const hit = entries.find(([k, v]) => k.toLowerCase() === candidateKey && v !== null && v !== undefined && String(v).trim() !== "");
      if (hit) return String(hit[1]).trim();
    }
    const firstStr = entries.find(([, v]) => typeof v === "string" && v.trim() !== "" && !/^https?:\/\//i.test(v));
    if (firstStr) return firstStr[1].trim();
    return layerName;
  }

  function formatAttrValueHtml(val) {
    if (val === null || val === undefined || String(val).trim() === "") {
      return '<span class="attr-empty">—</span>';
    }
    const s = String(val).trim();
    if (/^https?:\/\/\S+\.(png|jpe?g|gif|webp|svg)(\?\S*)?$/i.test(s)) {
      const safeUrl = escapeHtml(s);
      return '<a class="attr-link" href="' + safeUrl + '" target="_blank" rel="noopener noreferrer">' +
        '<img class="attr-thumb" src="' + safeUrl + '" alt="Aperçu" loading="lazy" /></a>';
    }
    if (/^https?:\/\/\S+$/i.test(s)) {
      const safeUrl = escapeHtml(s);
      return '<a class="attr-link" href="' + safeUrl + '" target="_blank" rel="noopener noreferrer">Ouvrir le lien ↗</a>';
    }
    if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(s)) {
      return '<a class="attr-link" href="mailto:' + escapeHtml(s) + '">' + escapeHtml(s) + "</a>";
    }
    if (typeof val === "number" || (/^-?\d+(\.\d+)?$/.test(s) && s.includes("."))) {
      const num = Number(val);
      if (Number.isFinite(num)) {
        const isFloat = Math.abs(num - Math.round(num)) > 1e-6;
        const fmt = isFloat
          ? num.toLocaleString("fr-FR", { maximumFractionDigits: 2 })
          : Math.round(num).toLocaleString("fr-FR");
        return '<span class="attr-num">' + escapeHtml(fmt) + "</span>";
      }
    }
    return escapeHtml(s);
  }

  function buildPopupDom(records, opts) {
    const options = opts || {};
    let idx = 0;
    let showEmpty = false;
    const root = document.createElement("div");
    root.className = "popup-wrap" + (options.inPanel ? " popup-in-panel" : "");

    const svgPrev = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M10 3L5 8l5 5"/></svg>';
    const svgNext = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M6 3l5 5-5 5"/></svg>';
    const svgPin = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="8" cy="8" r="4.5"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2"/></svg>';
    const svgCopy = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="5" y="5" width="8" height="9" rx="1.5"/><path d="M3 11V3.5A1.5 1.5 0 0 1 4.5 2H11"/></svg>';
    const svgDock = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><rect x="2" y="2.5" width="12" height="11" rx="1.5"/><path d="M10 2.5v11"/></svg>';

    function render() {
      const rec = records[idx];
      if (rec.geometry) highlightFeatureGeometry(rec.geometry);
      const heroTitle = pickFeatureTitle(rec.properties, rec.layerName);
      const allEntries = Object.entries(rec.properties || {}).filter(([k]) => !k.startsWith("_"));
      const nonEmpty = allEntries.filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== "" && String(v).trim() !== "0");
      const emptyCount = allEntries.length - nonEmpty.length;
      const visibleEntries = (showEmpty || nonEmpty.length === 0 ? allEntries : nonEmpty).slice(0, 40);

      const rows = visibleEntries
        .map(([k, v]) => "<tr><th>" + escapeHtml(k) + "</th><td>" + formatAttrValueHtml(v) + "</td></tr>")
        .join("");

      const emptyToggleHtml = emptyCount > 0 && nonEmpty.length > 0
        ? '<button type="button" class="popup-empty-toggle">' +
          (showEmpty ? "Masquer les champs vides" : "Afficher " + emptyCount + " autre(s) champ(s)") +
          "</button>"
        : "";

      const pagerHtml = records.length > 1
        ? '<div class="popup-pager">' +
          '<button type="button" class="p-prev" title="Entité précédente">' + svgPrev + "</button>" +
          "<span>" + (idx + 1) + " / " + records.length + "</span>" +
          '<button type="button" class="p-next" title="Entité suivante">' + svgNext + "</button>" +
          "</div>"
        : "";

      const dockBtnHtml = !options.inPanel
        ? '<button type="button" class="popup-foot-btn p-dock" title="Ouvrir dans le panneau latéral">' + svgDock + "<span>Panneau</span></button>"
        : "";

      const zoomBtnHtml = rec.geometry
        ? '<button type="button" class="popup-foot-btn p-zoom" title="Zoomer sur cet objet">' + svgPin + "<span>Zoom</span></button>"
        : "";

      root.innerHTML =
        '<div class="popup-head">' +
        '  <span class="popup-layer-pill">' + escapeHtml(rec.layerName) + "</span>" +
        '  <div class="popup-hero-title">' + escapeHtml(heroTitle) + "</div>" +
        "</div>" +
        '<div class="popup-body">' +
        '  <table class="popup-table">' + (rows || '<tr><td colspan="2">Aucun attribut disponible</td></tr>') + "</table>" +
        emptyToggleHtml +
        "</div>" +
        '<div class="popup-footer">' +
        pagerHtml +
        '  <div class="popup-foot-actions">' +
        zoomBtnHtml +
        '    <button type="button" class="popup-foot-btn p-copy" title="Copier les attributs">' + svgCopy + "<span>Copier</span></button>" +
        dockBtnHtml +
        "  </div>" +
        "</div>";

      if (records.length > 1) {
        root.querySelector(".p-prev").addEventListener("click", (ev) => {
          ev.stopPropagation();
          idx = (idx - 1 + records.length) % records.length;
          render();
        });
        root.querySelector(".p-next").addEventListener("click", (ev) => {
          ev.stopPropagation();
          idx = (idx + 1) % records.length;
          render();
        });
      }
      const emptyBtn = root.querySelector(".popup-empty-toggle");
      if (emptyBtn) {
        emptyBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          showEmpty = !showEmpty;
          render();
        });
      }
      const zoomBtn = root.querySelector(".p-zoom");
      if (zoomBtn && rec.geometry) {
        zoomBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          flyToGeometry(rec.geometry);
        });
      }
      const copyBtn = root.querySelector(".p-copy");
      if (copyBtn) {
        copyBtn.addEventListener("click", async (ev) => {
          ev.stopPropagation();
          const lines = [rec.layerName + " — " + heroTitle];
          for (const [k, v] of allEntries) lines.push(k + ": " + String(v ?? ""));
          try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
              await navigator.clipboard.writeText(lines.join("\n"));
            }
            copyBtn.querySelector("span").textContent = "Copié";
            setTimeout(() => { if (copyBtn.querySelector("span")) copyBtn.querySelector("span").textContent = "Copier"; }, 1400);
          } catch (_e) {
            showToast("Copie impossible dans ce navigateur");
          }
        });
      }
      const dockBtn = root.querySelector(".p-dock");
      if (dockBtn) {
        dockBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          if (currentPopup) { map.closePopup(currentPopup); currentPopup = null; }
          openInspectorPanel(records, idx);
        });
      }
    }

    render();
    return root;
  }

  function openInspectorPanel(records, startIdx) {
    const panel = document.getElementById("inspector-panel");
    const body = document.getElementById("inspector-body");
    if (!panel || !body) return;
    body.innerHTML = "";
    const ordered = typeof startIdx === "number" && startIdx > 0
      ? [records[startIdx], ...records.filter((_, i) => i !== startIdx)]
      : records;
    body.appendChild(buildPopupDom(ordered, { inPanel: true }));
    panel.classList.remove("hidden");
  }

  const inspectorCloseBtn = document.getElementById("inspector-close");
  if (inspectorCloseBtn) {
    inspectorCloseBtn.addEventListener("click", () => {
      const panel = document.getElementById("inspector-panel");
      if (panel) panel.classList.add("hidden");
      clearHighlight();
    });
  }

  function openFeatureInfo(lngLatArr, records) {
    if (!records || !records.length) return;
    if (config.popup_mode === "panel") {
      if (currentPopup) { map.closePopup(currentPopup); currentPopup = null; }
      openInspectorPanel(records, 0);
      return;
    }
    const insp = document.getElementById("inspector-panel");
    if (insp && !insp.classList.contains("hidden")) {
      openInspectorPanel(records, 0);
      return;
    }
    if (currentPopup) map.closePopup(currentPopup);
    currentPopup = L.popup({ maxWidth: 370, className: "gs-leaflet-popup" })
      .setLatLng([lngLatArr[1], lngLatArr[0]])
      .setContent(buildPopupDom(records, { inPanel: false }))
      .openOn(map);
    currentPopup.on("remove", () => {
      if (insp && insp.classList.contains("hidden")) clearHighlight();
    });
  }

  async function queryWmsFeatureInfo(layer, latlng, containerPoint) {
    const size = map.getSize();
    const b = map.getBounds();
    const sw = L.CRS.EPSG3857.project(b.getSouthWest());
    const ne = L.CRS.EPSG3857.project(b.getNorthEast());
    const sep = layer.wms_url.includes("?") ? "&" : "?";
    const url =
      layer.wms_url + sep +
      "SERVICE=WMS&VERSION=1.1.1&REQUEST=GetFeatureInfo" +
      "&LAYERS=" + encodeURIComponent(layer.wms_layer) +
      "&QUERY_LAYERS=" + encodeURIComponent(layer.wms_layer) +
      "&INFO_FORMAT=application/json&FEATURE_COUNT=5&SRS=EPSG:3857" +
      "&WIDTH=" + Math.round(size.x) +
      "&HEIGHT=" + Math.round(size.y) +
      "&X=" + Math.round(containerPoint.x) +
      "&Y=" + Math.round(containerPoint.y) +
      "&BBOX=" + [sw.x, sw.y, ne.x, ne.y].join(",");
    try {
      const r = await fetch(url);
      if (!r.ok) return [];
      const data = await r.json();
      return (data.features || []).map((f) => ({
        layerName: layer.name,
        geometry: f.geometry || null,
        properties: f.properties || {}
      }));
    } catch (_err) {
      return [];
    }
  }

  map.on("click", async (e) => {
    if (measureMode) {
      measurePts.push([e.latlng.lng, e.latlng.lat]);
      updateMeasureDisplay();
      return;
    }
    const wmsLayers = (config.layers || []).filter((l) => l.mode === "wms" && l.visible !== false);
    if (!wmsLayers.length) return;
    const records = [];
    for (const wl of wmsLayers) {
      const wmsRecs = await queryWmsFeatureInfo(wl, e.latlng, e.containerPoint);
      records.push(...wmsRecs);
    }
    if (records.length > 0) {
      openFeatureInfo([e.latlng.lng, e.latlng.lat], records);
    }
  });

  // --- Legend & Sidebar rendering ---
  function buildLegendHtml(layer) {
    if (layer.mode === "wms" && layer.legend_url) {
      const sep = layer.legend_url.includes("?") ? "&" : "?";
      return (
        '<div class="legend-box">' +
        '<img class="legend-img" data-legend-layer="' + escapeHtml(layer.published_name) + '" ' +
        'src="' + escapeHtml(layer.legend_url + sep + "_v=" + syncVersion) + '" alt="Légende" />' +
        "</div>"
      );
    }

    const st = layer.style || {};
    const gType = String(layer.geometry_type || "polygon").toLowerCase();
    const swatchClass = gType.includes("point") ? "point" : gType.includes("line") ? "line" : "polygon";
    const activeSet = activeCategoryFilters.get(layer.published_name);

    function computePointLegendMetrics(symList) {
      let maxR = 0;
      for (const itemSym of symList) {
        const rr = Number((itemSym && itemSym.radius) || 6);
        if (Number.isFinite(rr) && rr > maxR) maxR = rr;
      }
      if (maxR <= 0) maxR = 6;
      const scale = maxR > 14 ? (14 / maxR) : (maxR < 5 ? (5 / maxR) : 1);
      const slotW = Math.max(24, Math.min(36, Math.ceil(maxR * scale * 2 + 6)));
      return { scale, slotW };
    }

    function renderPointSvgHtml(s, metrics) {
      const scale = (metrics && metrics.scale) || 1;
      const slotW = (metrics && metrics.slotW) || 26;
      const rawR = Math.max(2.5, Number(s.radius || 6));
      const r = Math.max(3.2, Math.min(15, rawR * scale));
      const sw = (s.has_stroke === false || Number(s.stroke_opacity ?? 1) <= 0.001 || Number(s.stroke_width ?? 1.2) <= 0)
        ? 0
        : Math.max(0.8, Math.min(2.6, Number(s.stroke_width ?? 1.2)));
      const slotH = Math.max(16, Math.ceil(r * 2 + sw * 2 + 2));
      const cx = slotW / 2;
      const cy = slotH / 2;
      const shape = String(s.marker_shape || "circle").toLowerCase();
      const hasFill = s.has_fill !== false && Number(s.fill_opacity ?? 1) > 0.001 && shape !== "cross" && shape !== "x";
      const fillAttr = hasFill ? ('fill="' + escapeHtml(s.fill_color || "#3B82F6") + '" fill-opacity="' + Math.max(0, Math.min(1, Number(s.fill_opacity ?? 1))).toFixed(2) + '"') : 'fill="none"';
      const effSw = (shape === "cross" || shape === "x") ? Math.max(1.6, sw || 1.6) : sw;
      const strokeAttr = effSw > 0
        ? ('stroke="' + escapeHtml(s.stroke_color || "#0F172A") + '" stroke-width="' + effSw.toFixed(2) + '" stroke-opacity="' + Math.max(0, Math.min(1, Number(s.stroke_opacity ?? 1))).toFixed(2) + '" stroke-linejoin="round" stroke-linecap="round"')
        : 'stroke="none"';
      let body = "";
      if (shape === "square") {
        body = '<rect x="' + (cx - r).toFixed(1) + '" y="' + (cy - r).toFixed(1) + '" width="' + (r * 2).toFixed(1) + '" height="' + (r * 2).toFixed(1) + '" ' + fillAttr + ' ' + strokeAttr + '/>';
      } else if (shape === "diamond") {
        body = '<polygon points="' + cx.toFixed(1) + ',' + (cy - r).toFixed(1) + ' ' + (cx + r).toFixed(1) + ',' + cy.toFixed(1) + ' ' + cx.toFixed(1) + ',' + (cy + r).toFixed(1) + ' ' + (cx - r).toFixed(1) + ',' + cy.toFixed(1) + '" ' + fillAttr + ' ' + strokeAttr + '/>';
      } else if (shape === "triangle") {
        body = '<polygon points="' + cx.toFixed(1) + ',' + (cy - r).toFixed(1) + ' ' + (cx + r * 0.92).toFixed(1) + ',' + (cy + r * 0.82).toFixed(1) + ' ' + (cx - r * 0.92).toFixed(1) + ',' + (cy + r * 0.82).toFixed(1) + '" ' + fillAttr + ' ' + strokeAttr + '/>';
      } else if (shape === "star") {
        const pts = [];
        for (let i = 0; i < 10; i++) {
          const rad = i % 2 === 0 ? r : r * 0.45;
          const a = -Math.PI / 2 + (i * Math.PI) / 5;
          pts.push((cx + Math.cos(a) * rad).toFixed(1) + "," + (cy + Math.sin(a) * rad).toFixed(1));
        }
        body = '<polygon points="' + pts.join(" ") + '" ' + fillAttr + ' ' + strokeAttr + '/>';
      } else if (shape === "cross") {
        body = '<path d="M' + (cx - r).toFixed(1) + ',' + cy.toFixed(1) + ' H' + (cx + r).toFixed(1) + ' M' + cx.toFixed(1) + ',' + (cy - r).toFixed(1) + ' V' + (cy + r).toFixed(1) + '" fill="none" ' + strokeAttr + '/>';
      } else if (shape === "x") {
        const d = r * 0.78;
        body = '<path d="M' + (cx - d).toFixed(1) + ',' + (cy - d).toFixed(1) + ' L' + (cx + d).toFixed(1) + ',' + (cy + d).toFixed(1) + ' M' + (cx + d).toFixed(1) + ',' + (cy - d).toFixed(1) + ' L' + (cx - d).toFixed(1) + ',' + (cy + d).toFixed(1) + '" fill="none" ' + strokeAttr + '/>';
      } else {
        body = '<circle cx="' + cx.toFixed(1) + '" cy="' + cy.toFixed(1) + '" r="' + r.toFixed(1) + '" ' + fillAttr + ' ' + strokeAttr + '/>';
      }
      return '<span class="legend-svg-slot" style="width:' + slotW + 'px;"><svg width="' + slotW + '" height="' + slotH + '" viewBox="0 0 ' + slotW + ' ' + slotH + '" aria-hidden="true">' + body + '</svg></span>';
    }

    function renderLineSvgHtml(s) {
      if (s.line_wave) {
        const col = escapeHtml(s.stroke_color || "#0C64FF");
        const sw = Math.max(1.2, Math.min(3.5, Number(s.stroke_width || 1.5)));
        return '<span class="legend-svg-slot" style="width:26px;"><svg width="26" height="14" viewBox="0 0 26 14" aria-hidden="true"><path d="M1,7 Q4,2 7,7 T13,7 T19,7 T25,7" fill="none" stroke="' + col + '" stroke-width="' + sw.toFixed(1) + '" stroke-linecap="round"/></svg></span>';
      }
      const passes = Array.isArray(s.stroke_layers) && s.stroke_layers.length
        ? s.stroke_layers
        : (s.has_stroke !== false ? [{ color: s.stroke_color || "#1E3A8A", width: s.stroke_width ?? 2, opacity: s.stroke_opacity ?? 1, dash: s.line_dash, cap: s.line_cap }] : []);
      const segs = passes.map((sl) => {
        const op = Math.max(0, Math.min(1, Number(sl.opacity ?? 1)));
        if (op <= 0.001) return "";
        const sw = Math.max(1.2, Math.min(8, Number(sl.width ?? 2)));
        const dashAttr = Array.isArray(sl.dash) && sl.dash.length >= 2
          ? (' stroke-dasharray="' + sl.dash.map((v) => Math.max(1.5, Number(v) * 2)).join(" ") + '"')
          : "";
        return '<line x1="1" y1="7" x2="25" y2="7" stroke="' + escapeHtml(sl.color || "#1E3A8A") + '" stroke-width="' + sw.toFixed(1) + '" stroke-opacity="' + op.toFixed(2) + '" stroke-linecap="' + escapeHtml(sl.cap || "round") + '"' + dashAttr + '/>';
      }).join("");
      const lmSegs = (Array.isArray(s.line_markers) ? s.line_markers : []).map((lm) => {
        const col = escapeHtml(lm.stroke_color || lm.color || "#0F172A");
        const sw = Math.max(1.0, Math.min(2.5, Number(lm.stroke_width || 1.2)));
        if (lm.shape === "line" || lm.kind === "hash") {
          return [6, 13, 20].map((tx) => '<line x1="' + tx + '" y1="3" x2="' + tx + '" y2="11" stroke="' + col + '" stroke-width="' + sw.toFixed(1) + '" stroke-linecap="round"/>').join("");
        }
        return [7, 19].map((tx) => '<circle cx="' + tx + '" cy="7" r="2.2" fill="' + col + '"/>').join("");
      }).join("");
      return '<span class="legend-svg-slot" style="width:26px;"><svg width="26" height="14" viewBox="0 0 26 14" aria-hidden="true">' + segs + lmSegs + '</svg></span>';
    }

    const layerSyms = [];
    if (st.renderer === "categorized" && Array.isArray(st.categories)) {
      for (const c of st.categories) layerSyms.push(c.symbol || st.symbol || {});
    } else if (st.renderer === "graduated" && Array.isArray(st.ranges)) {
      for (const r of st.ranges) layerSyms.push(r.symbol || st.symbol || {});
    } else if (st.renderer === "rule_based" && Array.isArray(st.rules)) {
      for (const r of st.rules) layerSyms.push(r.symbol || st.symbol || {});
    } else {
      layerSyms.push(st.symbol || {});
    }
    const pointMetrics = gType.includes("point") ? computePointLegendMetrics(layerSyms) : null;

    function renderSwatchHtml(sym) {
      const s = sym || {};
      if (typeof s.legend_icon === "string" && s.legend_icon.startsWith("data:image/png;base64,")) {
        return '<img class="legend-symbol-img" src="' + escapeHtml(s.legend_icon) + '" alt="" />';
      }
      if (gType.includes("line")) {
        return renderLineSvgHtml(s);
      }
      if (gType.includes("point")) {
        return renderPointSvgHtml(s, pointMetrics);
      }
      const isHollow = s.has_fill === false || (typeof s.fill_opacity === "number" && s.fill_opacity <= 0.001);
      const isNoStroke = s.has_stroke === false || (typeof s.stroke_opacity === "number" && s.stroke_opacity <= 0.001) || (typeof s.stroke_width === "number" && s.stroke_width <= 0);
      const isDashed = Array.isArray(s.line_dash) && s.line_dash.length >= 2;
      const bdW = Math.max(1, Math.min(3, Math.round(typeof s.stroke_width === "number" ? s.stroke_width : 1.5)));
      const bdCol = s.stroke_color || "#0F172A";
      const bdStyle = isNoStroke ? "border:none;" : "border:" + bdW + "px " + (isDashed ? "dashed" : "solid") + " " + bdCol + ";";
      let bgStyle = "background:" + (s.fill_color || "#3B82F6") + ";";
      if (isHollow && s.fill_pattern) {
        const patCol = s.pattern_color || s.fill_color || "#3B82F6";
        bgStyle = "background:repeating-linear-gradient(45deg," + patCol + "," + patCol + " 2px,transparent 2px,transparent 5px);";
      } else if (isHollow) {
        bgStyle = "background:transparent;";
      }
      return '<span class="legend-swatch ' + swatchClass + '" style="' + bgStyle + bdStyle + '"></span>';
    }

    const items = [];
    const headingTxt = String(st.heading || "").trim();
    const headingHtml = (headingTxt && headingTxt !== layer.name && (st.renderer === "categorized" || st.renderer === "graduated"))
      ? '<div class="legend-heading">' + escapeHtml(headingTxt) + "</div>"
      : "";
    if (st.renderer === "categorized" && Array.isArray(st.categories)) {
      for (const cat of st.categories) {
        const keyStr = String(cat.value ?? "");
        const isActive = activeSet && activeSet.has(keyStr);
        const isDimmed = activeSet && activeSet.size > 0 && !isActive;
        items.push(
          '<button type="button" class="legend-item legend-filterable' +
          (isActive ? " active" : "") + (isDimmed ? " dimmed" : "") +
          '" data-cat-val="' + escapeHtml(keyStr) + '" title="Cliquer pour filtrer cette catégorie">' +
          renderSwatchHtml(cat.symbol) + "<span>" + escapeHtml(cat.label || cat.value) + "</span></button>"
        );
      }
    } else if (st.renderer === "graduated" && Array.isArray(st.ranges)) {
      for (const rng of st.ranges) {
        items.push(
          '<div class="legend-item">' +
          renderSwatchHtml(rng.symbol) + "<span>" + escapeHtml(rng.label || (rng.lower + " - " + rng.upper)) + "</span></div>"
        );
      }
    } else if (st.renderer === "rule_based" && Array.isArray(st.rules)) {
      for (const rule of st.rules) {
        items.push(
          '<div class="legend-item">' +
          renderSwatchHtml(rule.symbol) + "<span>" + escapeHtml(rule.label || "Règle") + "</span></div>"
        );
      }
    } else if (st.renderer === "raster") {
      if (Array.isArray(st.classes) && st.classes.length) {
        for (const cls of st.classes) {
          const cHex = escapeHtml(cls.color || "#64748B");
          items.push(
            '<div class="legend-item">' +
            '<span class="legend-swatch polygon" style="background:' + cHex + ';border:1px solid rgba(15,23,42,0.22);"></span>' +
            "<span>" + escapeHtml(cls.label || "") + "</span></div>"
          );
        }
      } else if (Array.isArray(st.gradient) && st.gradient.length >= 2) {
        const stopsCss = st.gradient.map((c) => escapeHtml(c)).join(", ");
        items.push(
          '<div class="legend-raster-ramp">' +
          '<div class="legend-ramp-bar" style="background:linear-gradient(to right, ' + stopsCss + ');"></div>' +
          '<div class="legend-ramp-labels"><span>' + escapeHtml(st.min_label || "") + "</span><span>" + escapeHtml(st.max_label || "") + "</span></div>" +
          "</div>"
        );
      } else {
        items.push(
          '<div class="legend-item">' +
          renderSwatchHtml(st.symbol) + "<span>" + escapeHtml(layer.name) + "</span></div>"
        );
      }
    } else {
      items.push(
        '<div class="legend-item">' +
        renderSwatchHtml(st.symbol) + "<span>" + escapeHtml(layer.name) + "</span></div>"
      );
    }

    const resetBtn = activeSet && activeSet.size > 0
      ? '<button type="button" class="legend-reset-filter">Réinitialiser filtre</button>'
      : "";
    const collapsedLegend = items.length > 5 && !(activeSet && activeSet.size > 0);
    if (collapsedLegend) {
      return (
        '<div class="legend-wrap">' +
        '<div class="legend-bar-head"><button type="button" class="legend-toggle-btn" data-count="' + items.length + '">Légende (' + items.length + ') ▾</button>' + resetBtn + "</div>" +
        '<div class="legend-box hidden">' + headingHtml + items.join("") + "</div>" +
        "</div>"
      );
    }
    return '<div class="legend-box">' + (resetBtn ? '<div class="legend-bar-head">' + resetBtn + "</div>" : "") + headingHtml + items.join("") + "</div>";
  }

  function applyMapTheme(themeName) {
    const themes = Array.isArray(config.themes) ? config.themes : [];
    const found = themes.find((t) => t && t.name === themeName);
    if (!found) return;
    const visSet = new Set(Array.isArray(found.visible_layers) ? found.visible_layers : []);
    for (const lyr of config.layers || []) {
      applyLayerVisibility(lyr, visSet.has(lyr.published_name));
    }
    renderSidebar();
  }

  function renderThemeSelector() {
    const bar = document.getElementById("sidebar-theme-bar");
    const sel = document.getElementById("theme-select");
    const themes = Array.isArray(config.themes) ? config.themes : [];
    if (!bar || !sel) return;
    if (!themes.length) {
      bar.classList.add("hidden");
      return;
    }
    const prevVal = sel.value || "";
    sel.innerHTML = '<option value="">Vue du projet</option>';
    for (const t of themes) {
      if (!t || !t.name) continue;
      const opt = document.createElement("option");
      opt.value = t.name;
      opt.textContent = t.name;
      sel.appendChild(opt);
    }
    if (prevVal && themes.some((t) => t && t.name === prevVal)) sel.value = prevVal;
    bar.classList.remove("hidden");
    if (!sel.dataset.wired) {
      sel.dataset.wired = "1";
      sel.addEventListener("change", () => { if (sel.value) applyMapTheme(sel.value); });
    }
  }

  let layerFilterQuery = "";
  const layerFilterBar = document.getElementById("sidebar-filter-bar");
  const layerFilterInput = document.getElementById("layer-filter-input");
  if (layerFilterInput) {
    layerFilterInput.addEventListener("input", () => {
      layerFilterQuery = layerFilterInput.value.trim().toLowerCase();
      renderSidebar();
    });
  }

  function renderSidebar() {
    renderThemeSelector();
    const container = document.getElementById("layer-tree");
    container.innerHTML = "";
    const allLayers = config.layers || [];
    const cntPill = document.getElementById("sidebar-layer-count");
    if (cntPill) cntPill.textContent = String(allLayers.length);
    if (layerFilterBar) layerFilterBar.classList.toggle("hidden", allLayers.length < 4);

    const subbar = document.getElementById("sidebar-subbar");
    const btnToggleAll = document.getElementById("btn-toggle-all-layers");
    if (subbar) subbar.classList.toggle("hidden", allLayers.length <= 1);
    function syncToggleAllLabel() {
      if (!btnToggleAll || allLayers.length <= 1) return;
      const anyVisible = allLayers.some((l) => l.visible !== false);
      btnToggleAll.textContent = anyVisible ? "Tout masquer" : "Tout afficher";
    }
    syncToggleAllLabel();

    if (btnToggleAll && !btnToggleAll.dataset.wired) {
      btnToggleAll.dataset.wired = "1";
      btnToggleAll.addEventListener("click", () => {
        const anyVisible = (config.layers || []).some((l) => l.visible !== false);
        const nextVis = !anyVisible;
        for (const l of config.layers || []) applyLayerVisibility(l, nextVis);
        for (const cb of container.querySelectorAll('input[type="checkbox"]')) cb.checked = nextVis;
        syncToggleAllLabel();
      });
    }

    const svgGrip = '<svg width="11" height="14" viewBox="0 0 12 16" fill="currentColor" aria-hidden="true"><circle cx="3.5" cy="3.5" r="1.2"/><circle cx="8.5" cy="3.5" r="1.2"/><circle cx="3.5" cy="8" r="1.2"/><circle cx="8.5" cy="8" r="1.2"/><circle cx="3.5" cy="12.5" r="1.2"/><circle cx="8.5" cy="12.5" r="1.2"/></svg>';
    const svgUp = '<svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 10l4-4 4 4"/></svg>';
    const svgDown = '<svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6l4 4 4-4"/></svg>';
    const svgZoom = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="8" cy="8" r="4.5"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2"/></svg>';
    const svgOpacity = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7"><path d="M8 2.2C5.2 6 3.5 8.2 3.5 10.2a4.5 4.5 0 0 0 9 0C12.5 8.2 10.8 6 8 2.2z"/></svg>';
    const svgTable = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="2" y="3" width="12" height="10" rx="1.5"/><path d="M2 6.5h12M6.5 6.5v6.5"/></svg>';
    const canReorder = allLayers.length > 1;
    let draggedIndex = -1;
    let lastGroupKey = "";

    allLayers.forEach((layer, idx) => {
      if (layerFilterQuery && !String(layer.name || "").toLowerCase().includes(layerFilterQuery)) {
        return;
      }
      const grpKey = Array.isArray(layer.group_path) && layer.group_path.length ? layer.group_path.join(" / ") : "";
      if (grpKey && grpKey !== lastGroupKey) {
        const gh = document.createElement("button");
        gh.type = "button";
        gh.className = "group-header" + (collapsedGroups.has(grpKey) ? " is-collapsed" : "");
        gh.innerHTML = '<span>' + escapeHtml(grpKey) + '</span><span class="group-caret">' + (collapsedGroups.has(grpKey) ? "▸" : "▾") + "</span>";
        gh.addEventListener("click", () => {
          if (collapsedGroups.has(grpKey)) collapsedGroups.delete(grpKey);
          else collapsedGroups.add(grpKey);
          renderSidebar();
        });
        container.appendChild(gh);
        lastGroupKey = grpKey;
      }
      if (grpKey && collapsedGroups.has(grpKey)) return;

      const featBadge =
        layer.mode === "image"
          ? '<span class="layer-count-pill">Raster</span>'
          : (typeof layer.feature_count === "number" && layer.feature_count > 0
              ? '<span class="layer-count-pill">' + Number(layer.feature_count).toLocaleString("fr-FR") + "</span>"
              : "");
      const cachedStatus = layerStatusText.get(layer.published_name) || "";
      const statusHtml =
        '<span class="layer-status-pill' +
        (cachedStatus ? "" : " hidden") +
        '" data-status-layer="' +
        escapeHtml(layer.published_name) +
        '">' +
        escapeHtml(cachedStatus) +
        "</span>";

      const opPct = Math.round((layer.opacity ?? 1) * 100);
      const opVisible = expandedOpacity.has(layer.published_name) || opPct < 100;
      const gripHtml = canReorder
        ? '<span class="layer-drag-handle" title="Glisser pour déplacer">' + svgGrip + "</span>"
        : "";
      const orderBtnsHtml = canReorder
        ? '<button type="button" class="layer-order-btn layer-up-btn" title="Monter la couche" aria-label="Monter la couche"' +
          (idx === 0 ? " disabled" : "") + ">" + svgUp + "</button>" +
          '<button type="button" class="layer-order-btn layer-down-btn" title="Descendre la couche" aria-label="Descendre la couche"' +
          (idx === allLayers.length - 1 ? " disabled" : "") + ">" + svgDown + "</button>"
        : "";
      const tableBtnHtml = layer.mode === "geojson" && config.enable_attribute_table !== false
        ? '<button type="button" class="layer-card-btn layer-table-btn" title="Ouvrir la table attributaire" aria-label="Table attributaire">' + svgTable + "</button>"
        : "";

      const card = document.createElement("div");
      card.className = "layer-card" + (layer.visible === false ? " is-hidden-layer" : "");
      card.dataset.layerIndex = String(idx);
      if (canReorder) card.draggable = true;

      card.innerHTML =
        '<div class="layer-row">' +
        gripHtml +
        '  <label class="layer-check">' +
        '    <span class="layer-switch"><input type="checkbox" ' + (layer.visible !== false ? "checked" : "") + ' /><span class="layer-switch-track"></span></span>' +
        '    <span class="layer-name-txt" title="' + escapeHtml(layer.name) + '">' + escapeHtml(layer.name) + "</span>" +
        featBadge +
        statusHtml +
        "  </label>" +
        '  <div class="layer-actions">' +
        '    <button type="button" class="layer-card-btn layer-op-toggle' + (opVisible ? " active" : "") + '" title="Régler l\'opacité" aria-label="Régler l\'opacité">' + svgOpacity + "</button>" +
        tableBtnHtml +
        orderBtnsHtml +
        '    <button type="button" class="layer-zoom-btn" title="Zoomer sur cette couche" aria-label="Zoomer sur cette couche">' + svgZoom + "</button>" +
        "  </div>" +
        "</div>" +
        '<div class="opacity-row' + (opVisible ? "" : " hidden") + '">' +
        "  <span>Opacité</span>" +
        '  <input type="range" min="0" max="100" value="' + opPct + '" draggable="false" />' +
        '  <span class="op-val">' + opPct + "%</span>" +
        "</div>" +
        buildLegendHtml(layer);

      const chk = card.querySelector('input[type="checkbox"]');
      chk.addEventListener("change", () => {
        applyLayerVisibility(layer, chk.checked);
        card.classList.toggle("is-hidden-layer", !chk.checked);
        syncToggleAllLabel();
      });

      const opRow = card.querySelector(".opacity-row");
      const opToggle = card.querySelector(".layer-op-toggle");
      if (opToggle && opRow) {
        opToggle.addEventListener("click", () => {
          const open = opRow.classList.toggle("hidden");
          opToggle.classList.toggle("active", !open);
          if (!open) expandedOpacity.add(layer.published_name);
          else expandedOpacity.delete(layer.published_name);
        });
      }

      const tblBtn = card.querySelector(".layer-table-btn");
      if (tblBtn) {
        tblBtn.addEventListener("click", () => openAttributeTable(layer.published_name));
      }

      const slider = card.querySelector('input[type="range"]');
      const opVal = card.querySelector(".op-val");
      slider.addEventListener("input", () => {
        opVal.textContent = slider.value + "%";
        applyLayerOpacity(layer, Number(slider.value) / 100);
      });

      if (canReorder) {
        const disableDrag = () => { card.draggable = false; };
        const enableDrag = () => { card.draggable = true; };
        slider.addEventListener("mousedown", disableDrag);
        slider.addEventListener("pointerdown", disableDrag);
        slider.addEventListener("mouseup", enableDrag);
        slider.addEventListener("pointerup", enableDrag);
        slider.addEventListener("mouseleave", enableDrag);

        const upBtn = card.querySelector(".layer-up-btn");
        if (upBtn) upBtn.addEventListener("click", () => moveLayerInOrder(idx, idx - 1));
        const downBtn = card.querySelector(".layer-down-btn");
        if (downBtn) downBtn.addEventListener("click", () => moveLayerInOrder(idx, idx + 1));

        card.addEventListener("dragstart", (ev) => {
          if (ev.target && ev.target.closest("input, button")) { ev.preventDefault(); return; }
          draggedIndex = idx;
          card.classList.add("dragging");
          if (ev.dataTransfer) { ev.dataTransfer.effectAllowed = "move"; ev.dataTransfer.setData("text/plain", String(idx)); }
        });
        card.addEventListener("dragover", (ev) => {
          ev.preventDefault();
          const from = draggedIndex >= 0 ? draggedIndex : Number(ev.dataTransfer && ev.dataTransfer.getData("text/plain"));
          if (!Number.isInteger(from) || from === idx) return;
          const rect = card.getBoundingClientRect();
          const above = ev.clientY < rect.top + rect.height * 0.5;
          card.classList.toggle("drag-over-top", above);
          card.classList.toggle("drag-over-bottom", !above);
        });
        card.addEventListener("dragleave", () => card.classList.remove("drag-over-top", "drag-over-bottom"));
        card.addEventListener("drop", (ev) => {
          ev.preventDefault();
          const rect = card.getBoundingClientRect();
          const above = ev.clientY < rect.top + rect.height * 0.5;
          card.classList.remove("drag-over-top", "drag-over-bottom");
          const from = draggedIndex >= 0 ? draggedIndex : Number(ev.dataTransfer && ev.dataTransfer.getData("text/plain"));
          draggedIndex = -1;
          if (!Number.isInteger(from) || from < 0 || from === idx) return;
          let targetIdx = above ? idx : idx + 1;
          if (from < targetIdx) targetIdx -= 1;
          moveLayerInOrder(from, Math.max(0, Math.min(allLayers.length - 1, targetIdx)));
        });
        card.addEventListener("dragend", () => {
          draggedIndex = -1;
          for (const c of container.querySelectorAll(".layer-card")) {
            c.classList.remove("dragging", "drag-over-top", "drag-over-bottom");
          }
        });
      }

      const zoomBtn = card.querySelector(".layer-zoom-btn");
      zoomBtn.addEventListener("click", () => {
        zoomToLayer(layer);
        closeSidebarOnMobile();
      });

      const legToggle = card.querySelector(".legend-toggle-btn");
      const legBox = card.querySelector(".legend-box");
      if (legToggle && legBox) {
        legToggle.addEventListener("click", () => {
          const isHidden = legBox.classList.toggle("hidden");
          const cnt = legToggle.getAttribute("data-count") || "";
          legToggle.textContent = isHidden ? "Légende (" + cnt + ") ▾" : "Légende (" + cnt + ") ▴";
        });
      }

      for (const catBtn of card.querySelectorAll(".legend-filterable")) {
        catBtn.addEventListener("click", () => toggleCategoryFilter(layer, catBtn.getAttribute("data-cat-val") || ""));
      }
      const resetBtn = card.querySelector(".legend-reset-filter");
      if (resetBtn) {
        resetBtn.addEventListener("click", () => {
          activeCategoryFilters.delete(layer.published_name);
          const entry = leafletLayerGroups.get(layer.published_name);
          if (entry) {
            for (const part of entry.parts) {
              part.eachLayer((sub) => {
                if (sub.feature && typeof sub.setStyle === "function") {
                  sub.setStyle(buildLeafletStyleForFeature(layer, sub.feature));
                } else if (typeof sub.setOpacity === "function") {
                  sub.setOpacity(typeof layer.opacity === "number" ? layer.opacity : 1);
                }
              });
            }
          }
          renderSidebar();
        });
      }

      container.appendChild(card);
    });
  }

  function zoomToLayer(layer) {
    if (Array.isArray(layer.bounds) && layer.bounds.length === 4) {
      map.fitBounds([[layer.bounds[1], layer.bounds[0]], [layer.bounds[3], layer.bounds[2]]], { padding: [36, 36] });
      return;
    }
    zoomToAll(false);
  }

  function zoomToAll(instant) {
    if (Array.isArray(config.bounds) && config.bounds.length === 4) {
      map.fitBounds([[config.bounds[1], config.bounds[0]], [config.bounds[3], config.bounds[2]]], {
        padding: [36, 36],
        animate: !instant
      });
    }
  }

  addDataLayersToMap();
  if (!initialHashView) zoomToAll(true);
  loadGeoJsonLayersProgressively();
  renderSidebar();

  // --- Basemap switching & visual gallery ---
  function switchBasemap(key) {
    if (BASEMAPS[key] === undefined) return;
    currentBasemap = key;
    if (basemapSel && basemapSel.value !== key) basemapSel.value = key;
    if (basemapSelMobile && basemapSelMobile.value !== key) basemapSelMobile.value = key;
    for (const card of document.querySelectorAll(".bm-card")) {
      card.classList.toggle("active", card.getAttribute("data-bm") === key);
    }
    applyLeafletBasemap(key);
  }

  if (basemapSel) basemapSel.addEventListener("change", () => switchBasemap(basemapSel.value));
  if (basemapSelMobile) basemapSelMobile.addEventListener("change", () => switchBasemap(basemapSelMobile.value));

  const bmPickerBtn = document.getElementById("btn-basemap-picker");
  const bmGallery = document.getElementById("basemap-gallery");
  if (bmPickerBtn && bmGallery) {
    for (const card of bmGallery.querySelectorAll(".bm-card")) {
      card.classList.toggle("active", card.getAttribute("data-bm") === currentBasemap);
      card.addEventListener("click", () => {
        switchBasemap(card.getAttribute("data-bm") || "osm");
        bmGallery.classList.add("hidden");
      });
    }
    bmPickerBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      bmGallery.classList.toggle("hidden");
    });
    document.addEventListener("click", (ev) => {
      if (!ev.target.closest("#basemap-gallery") && !ev.target.closest("#btn-basemap-picker")) {
        bmGallery.classList.add("hidden");
      }
    });
  }

  // --- Measurement tools ---
  let measureMode = null;
  let measurePts = [];
  const measureGroup = L.layerGroup().addTo(map);

  function haversineMeters(a, b) {
    const R = 6371008.8;
    const toRad = Math.PI / 180;
    const dLat = (b[1] - a[1]) * toRad;
    const dLon = (b[0] - a[0]) * toRad;
    const lat1 = a[1] * toRad;
    const lat2 = b[1] * toRad;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(lat1) * Math.cos(lat2) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h));
  }

  function sphericalAreaSqMeters(ring) {
    if (ring.length < 3) return 0;
    const R = 6378137.0;
    const toRad = Math.PI / 180;
    let total = 0;
    for (let i = 0; i < ring.length; i++) {
      const p1 = ring[i];
      const p2 = ring[(i + 1) % ring.length];
      total += (p2[0] - p1[0]) * toRad * (2 + Math.sin(p1[1] * toRad) + Math.sin(p2[1] * toRad));
    }
    return Math.abs((total * R * R) / 2);
  }

  function updateMeasureDisplay() {
    measureGroup.clearLayers();
    const valEl = document.getElementById("measure-value");
    const latLngs = measurePts.map((p) => [p[1], p[0]]);

    if (measureMode === "line" && measurePts.length >= 2) {
      L.polyline(latLngs, { pane: "measure-pane", color: "#059669", weight: 2.8 }).addTo(measureGroup);
      let dist = 0;
      for (let i = 1; i < measurePts.length; i++) dist += haversineMeters(measurePts[i - 1], measurePts[i]);
      valEl.textContent = dist >= 1000 ? "Distance : " + (dist / 1000).toFixed(2) + " km" : "Distance : " + Math.round(dist) + " m";
    } else if (measureMode === "area" && measurePts.length >= 3) {
      L.polygon(latLngs, { pane: "measure-pane", color: "#059669", weight: 2.5, fillColor: "#10B981", fillOpacity: 0.24 }).addTo(measureGroup);
      const area = sphericalAreaSqMeters(measurePts);
      if (area >= 1e6) valEl.textContent = "Surface : " + (area / 1e6).toFixed(3) + " km²";
      else if (area >= 1e4) valEl.textContent = "Surface : " + (area / 1e4).toFixed(2) + " ha";
      else valEl.textContent = "Surface : " + Math.round(area) + " m²";
    } else if (measurePts.length === 1) {
      valEl.textContent = "Point 1 placé — continuez à cliquer...";
    } else {
      valEl.textContent = "Cliquez sur la carte pour commencer la mesure...";
    }
    for (const ll of latLngs) {
      L.circleMarker(ll, { pane: "measure-pane", radius: 5, color: "#059669", weight: 2, fillColor: "#FFFFFF", fillOpacity: 1 }).addTo(measureGroup);
    }
  }

  const btnLine = document.getElementById("btn-measure-line");
  const btnArea = document.getElementById("btn-measure-area");
  const btnLineMobile = document.getElementById("btn-measure-line-mobile");
  const btnAreaMobile = document.getElementById("btn-measure-area-mobile");
  const btnClear = document.getElementById("btn-measure-clear");
  const btnMeasureBannerClose = document.getElementById("btn-measure-banner-close");
  const mBanner = document.getElementById("measure-banner");

  function setMeasureMode(mode) {
    measureMode = measureMode === mode ? null : mode;
    measurePts = [];
    if (btnLine) btnLine.classList.toggle("active", measureMode === "line");
    if (btnArea) btnArea.classList.toggle("active", measureMode === "area");
    if (btnLineMobile) btnLineMobile.classList.toggle("active", measureMode === "line");
    if (btnAreaMobile) btnAreaMobile.classList.toggle("active", measureMode === "area");
    if (btnClear) btnClear.classList.toggle("hidden", !measureMode);
    if (mBanner) mBanner.classList.toggle("hidden", !measureMode);
    document.getElementById("map").style.cursor = measureMode ? "crosshair" : "";
    updateMeasureDisplay();
  }

  if (btnLine) btnLine.addEventListener("click", () => setMeasureMode("line"));
  if (btnArea) btnArea.addEventListener("click", () => setMeasureMode("area"));
  if (btnLineMobile) btnLineMobile.addEventListener("click", () => { setMeasureMode("line"); closeSidebarOnMobile(); });
  if (btnAreaMobile) btnAreaMobile.addEventListener("click", () => { setMeasureMode("area"); closeSidebarOnMobile(); });
  if (btnClear) btnClear.addEventListener("click", () => setMeasureMode(null));
  if (btnMeasureBannerClose) btnMeasureBannerClose.addEventListener("click", () => setMeasureMode(null));

  map.on("dblclick", (e) => {
    if (measureMode) {
      L.DomEvent.preventDefault(e);
      measureMode = null;
      document.getElementById("map").style.cursor = "";
      if (btnLine) btnLine.classList.remove("active");
      if (btnArea) btnArea.classList.remove("active");
      if (btnLineMobile) btnLineMobile.classList.remove("active");
      if (btnAreaMobile) btnAreaMobile.classList.remove("active");
    }
  });

  // --- Attribute Table Drawer ---
  const attrDrawer = document.getElementById("attr-drawer");
  const attrLayerSel = document.getElementById("attr-layer-select");
  const attrSearchInput = document.getElementById("attr-search-input");
  const attrCountLbl = document.getElementById("attr-count-lbl");
  const attrHead = document.getElementById("attr-table-head");
  const attrBody = document.getElementById("attr-table-body");
  let attrSortCol = "";
  let attrSortAsc = true;

  function renderAttributeTable() {
    if (!attrLayerSel || !attrHead || !attrBody) return;
    const pub = attrLayerSel.value;
    const layer = (config.layers || []).find((l) => l.published_name === pub);
    const gj = geojsonCache.get(pub);
    if (!layer || !gj || !Array.isArray(gj.features)) {
      attrHead.innerHTML = "";
      attrBody.innerHTML = '<tr><td class="attr-empty-msg">Chargement des données en cours ou couche sans attributs.</td></tr>';
      if (attrCountLbl) attrCountLbl.textContent = "0 entité";
      return;
    }

    const q = (attrSearchInput ? attrSearchInput.value : "").trim().toLowerCase();
    const colsSet = new Set();
    for (const feat of gj.features.slice(0, 50)) {
      for (const k of Object.keys(feat.properties || {})) {
        if (!k.startsWith("_")) colsSet.add(k);
      }
    }
    const cols = Array.from(colsSet);
    let rows = gj.features.filter((f) => {
      if (!q) return true;
      return Object.values(f.properties || {}).some((v) => v !== null && v !== undefined && String(v).toLowerCase().includes(q));
    });

    if (attrSortCol) {
      rows = [...rows].sort((a, b) => {
        const va = (a.properties || {})[attrSortCol];
        const vb = (b.properties || {})[attrSortCol];
        const na = Number(va), nb = Number(vb);
        if (Number.isFinite(na) && Number.isFinite(nb) && va !== "" && vb !== "") {
          return attrSortAsc ? na - nb : nb - na;
        }
        return attrSortAsc
          ? String(va ?? "").localeCompare(String(vb ?? ""), "fr")
          : String(vb ?? "").localeCompare(String(va ?? ""), "fr");
      });
    }

    if (attrCountLbl) {
      attrCountLbl.textContent = rows.length + " entité" + (rows.length > 1 ? "s" : "");
    }
    attrHead.innerHTML =
      "<tr>" +
      cols.map((c) => {
        const arrow = attrSortCol === c ? (attrSortAsc ? " ▲" : " ▼") : "";
        return '<th data-col="' + escapeHtml(c) + '">' + escapeHtml(c) + arrow + "</th>";
      }).join("") +
      "</tr>";
    for (const th of attrHead.querySelectorAll("th")) {
      th.addEventListener("click", () => {
        const c = th.getAttribute("data-col") || "";
        if (attrSortCol === c) attrSortAsc = !attrSortAsc;
        else { attrSortCol = c; attrSortAsc = true; }
        renderAttributeTable();
      });
    }

    const capped = rows.slice(0, 300);
    attrBody.innerHTML = "";
    for (const feat of capped) {
      const tr = document.createElement("tr");
      const props = feat.properties || {};
      tr.innerHTML = cols.map((c) => "<td>" + formatAttrValueHtml(props[c]) + "</td>").join("");
      tr.addEventListener("click", () => {
        if (feat.geometry) {
          flyToGeometry(feat.geometry);
          highlightFeatureGeometry(feat.geometry);
          const center = computeFeatureCenter(feat.geometry);
          if (center) {
            openFeatureInfo(center, [{ layerName: layer.name, geometry: feat.geometry, properties: props }]);
          }
        }
      });
      attrBody.appendChild(tr);
    }
    if (rows.length > capped.length) {
      const infoTr = document.createElement("tr");
      infoTr.innerHTML = '<td colspan="' + Math.max(1, cols.length) + '" class="attr-empty-msg">Affichage limité aux 300 premières lignes — utilisez le filtre ci-dessus.</td>';
      attrBody.appendChild(infoTr);
    }
  }

  function openAttributeTable(preferPub) {
    if (!attrDrawer || !attrLayerSel) return;
    const vecLayers = (config.layers || []).filter((l) => l.mode === "geojson");
    if (!vecLayers.length) {
      showToast("Aucune couche GeoJSON disponible pour la table attributaire.");
      return;
    }
    attrLayerSel.innerHTML = "";
    for (const l of vecLayers) {
      const opt = document.createElement("option");
      opt.value = l.published_name;
      opt.textContent = l.name;
      attrLayerSel.appendChild(opt);
    }
    if (preferPub && vecLayers.some((l) => l.published_name === preferPub)) {
      attrLayerSel.value = preferPub;
    }
    attrDrawer.classList.remove("hidden");
    map.invalidateSize();
    renderAttributeTable();
    setTimeout(() => map.invalidateSize(), 200);
  }

  const btnAttrTable = document.getElementById("btn-attr-table");
  if (btnAttrTable) {
    btnAttrTable.addEventListener("click", () => {
      if (attrDrawer && !attrDrawer.classList.contains("hidden")) {
        attrDrawer.classList.add("hidden");
        setTimeout(() => map.invalidateSize(), 200);
      } else {
        openAttributeTable();
      }
    });
  }
  const attrCloseBtn = document.getElementById("attr-close");
  if (attrCloseBtn && attrDrawer) {
    attrCloseBtn.addEventListener("click", () => {
      attrDrawer.classList.add("hidden");
      setTimeout(() => map.invalidateSize(), 200);
    });
  }
  if (attrLayerSel) attrLayerSel.addEventListener("change", () => { attrSortCol = ""; renderAttributeTable(); });
  if (attrSearchInput) attrSearchInput.addEventListener("input", renderAttributeTable);

  const attrCsvBtn = document.getElementById("attr-export-csv");
  if (attrCsvBtn && attrLayerSel) {
    attrCsvBtn.addEventListener("click", () => {
      const pub = attrLayerSel.value;
      const gj = geojsonCache.get(pub);
      if (!gj || !Array.isArray(gj.features) || !gj.features.length) return;
      const cols = Array.from(new Set(gj.features.slice(0, 50).flatMap((f) => Object.keys(f.properties || {}).filter((k) => !k.startsWith("_")))));
      const escCsv = (v) => '"' + String(v ?? "").replace(/"/g, '""') + '"';
      const lines = [cols.map(escCsv).join(";")];
      for (const f of gj.features) {
        const p = f.properties || {};
        lines.push(cols.map((c) => escCsv(p[c])).join(";"));
      }
      const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = (pub || "donnees") + ".csv";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1500);
    });
  }

  // --- Toolbar extras: Dark Toggle, Fullscreen, PNG Export, Project Info ---
  const themeToggleBtn = document.getElementById("btn-theme-toggle");
  if (themeToggleBtn) {
    themeToggleBtn.addEventListener("click", () => {
      const isDark = document.documentElement.classList.toggle("dark-mode");
      document.documentElement.setAttribute("data-theme", isDark ? "dark" : (config.ui_theme === "dark" ? "modern" : (config.ui_theme || "modern")));
      themeToggleBtn.classList.toggle("active", isDark);
      if (isDark && currentBasemap === "positron") switchBasemap("dark");
      else if (!isDark && currentBasemap === "dark") switchBasemap("positron");
    });
  }

  const fullscreenBtn = document.getElementById("btn-fullscreen");
  if (fullscreenBtn) {
    fullscreenBtn.addEventListener("click", () => {
      if (!document.fullscreenElement) {
        document.documentElement.requestFullscreen().catch(() => {});
      } else {
        document.exitFullscreen().catch(() => {});
      }
    });
  }

  const exportPngBtn = document.getElementById("btn-export-png");
  const exportMenu = document.getElementById("export-menu");
  const exportLayoutBtn = document.getElementById("btn-export-layout");
  const exportRawBtn = document.getElementById("btn-export-raw");

  async function runMapExport(exportMode) {
    if (exportMenu) exportMenu.classList.add("hidden");
    if (typeof window.__GEOSYNC_EXPORT_LAYOUT__ !== "function") {
      showToast("Module d'export indisponible.", 2500);
      return;
    }
    showToast(exportMode === "layout" ? "Génération de la mise en page..." : "Capture de la carte...", 3500);
    try {
      const b = map.getBounds();
      const res = await window.__GEOSYNC_EXPORT_LAYOUT__({
        mode: exportMode,
        config: config,
        currentBasemap: currentBasemap,
        BASEMAPS: BASEMAPS,
        geojsonCache: geojsonCache,
        activeCategoryFilters: activeCategoryFilters,
        bounds: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()],
        zoom: map.getZoom(),
        syncVersion: syncVersion
      });
      if (res && res.ok) {
        showToast(exportMode === "layout" ? "Mise en page PNG téléchargée" : "Capture PNG téléchargée");
      }
    } catch (_err) {
      showToast("Erreur lors de l'export PNG (CORS fond de carte).", 3200);
    }
  }

  if (exportPngBtn && exportMenu) {
    exportPngBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      exportMenu.classList.toggle("hidden");
    });
    document.addEventListener("click", (ev) => {
      if (!ev.target.closest("#export-menu") && !ev.target.closest("#btn-export-png")) {
        exportMenu.classList.add("hidden");
      }
    });
  }
  if (exportLayoutBtn) exportLayoutBtn.addEventListener("click", () => runMapExport("layout"));
  if (exportRawBtn) exportRawBtn.addEventListener("click", () => runMapExport("raw"));

  const infoBtn = document.getElementById("btn-project-info");
  const infoPopover = document.getElementById("info-popover");
  const infoCloseBtn = document.getElementById("info-close");
  if (infoBtn && infoPopover) {
    infoBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      infoPopover.classList.toggle("hidden");
    });
    if (infoCloseBtn) {
      infoCloseBtn.addEventListener("click", () => infoPopover.classList.add("hidden"));
    }
    document.addEventListener("click", (ev) => {
      if (!ev.target.closest("#info-popover") && !ev.target.closest("#btn-project-info")) {
        infoPopover.classList.add("hidden");
      }
    });
  }

  const btnAttrMobile = document.getElementById("btn-attr-table-mobile");
  if (btnAttrMobile) {
    btnAttrMobile.addEventListener("click", () => {
      closeSidebarOnMobile();
      openAttributeTable();
    });
  }
  const btnExportLayoutMobile = document.getElementById("btn-export-layout-mobile");
  if (btnExportLayoutMobile) {
    btnExportLayoutMobile.addEventListener("click", () => {
      closeSidebarOnMobile();
      runMapExport("layout");
    });
  }

  // --- Search ---
  function wireSearchBox(inputEl, resultsEl, boxSelector, onPick) {
    if (!inputEl || !resultsEl) return;
    let searchSeq = 0;
    inputEl.addEventListener("input", async () => {
      const mySeq = ++searchSeq;
      const q = inputEl.value.trim().toLowerCase();
      if (q.length < 2) {
        resultsEl.classList.add("hidden");
        resultsEl.innerHTML = "";
        return;
      }
      const matches = [];
      for (const layer of config.layers || []) {
        const gj = geojsonCache.get(layer.published_name);
        if (!gj || !Array.isArray(gj.features)) continue;
        for (const feat of gj.features) {
          const props = feat.properties || {};
          for (const [k, v] of Object.entries(props)) {
            if (v !== null && v !== undefined && String(v).toLowerCase().includes(q)) {
              matches.push({
                layerName: layer.name,
                label: String(v),
                field: k,
                geometry: feat.geometry,
                properties: props,
                center: computeFeatureCenter(feat.geometry)
              });
              break;
            }
          }
          if (matches.length >= 12) break;
        }
        if (matches.length >= 12) break;
      }
      if (mySeq !== searchSeq) return;
      if (!matches.length) {
        resultsEl.innerHTML = '<div class="search-item">Aucun résultat trouvé</div>';
      } else {
        resultsEl.innerHTML = "";
        for (const m of matches) {
          const item = document.createElement("div");
          item.className = "search-item";
          item.innerHTML = "<strong>" + escapeHtml(m.label) + "</strong><small>" + escapeHtml(m.layerName) + " • " + escapeHtml(m.field) + "</small>";
          item.addEventListener("click", () => {
            resultsEl.classList.add("hidden");
            if (onPick) onPick();
            if (m.geometry) highlightFeatureGeometry(m.geometry);
            if (m.center) {
              flyToGeometry(m.geometry || { type: "Point", coordinates: m.center });
              openFeatureInfo(m.center, [{ layerName: m.layerName, geometry: m.geometry, properties: m.properties }]);
            }
          });
          resultsEl.appendChild(item);
        }
      }
      resultsEl.classList.remove("hidden");
    });
    document.addEventListener("click", (ev) => {
      if (!ev.target.closest(boxSelector)) resultsEl.classList.add("hidden");
    });
  }

  wireSearchBox(document.getElementById("search-input"), document.getElementById("search-results"), "#search-box");
  const mobileSearchBar = document.getElementById("mobile-search-bar");
  const mobileSearchInput = document.getElementById("search-input-mobile");
  wireSearchBox(
    mobileSearchInput,
    document.getElementById("search-results-mobile"),
    "#search-box-mobile",
    () => { if (mobileSearchBar) mobileSearchBar.classList.add("hidden"); }
  );

  const btnMobileSearchToggle = document.getElementById("btn-mobile-search-toggle");
  const btnMobileSearchClose = document.getElementById("btn-mobile-search-close");
  if (btnMobileSearchToggle && mobileSearchBar) {
    btnMobileSearchToggle.addEventListener("click", () => {
      const opening = mobileSearchBar.classList.contains("hidden");
      mobileSearchBar.classList.toggle("hidden");
      if (opening && mobileSearchInput) mobileSearchInput.focus();
    });
  }
  if (btnMobileSearchClose && mobileSearchBar) {
    btnMobileSearchClose.addEventListener("click", () => mobileSearchBar.classList.add("hidden"));
  }

  // --- Sidebar drawer & zoom buttons ---
  const sidebarEl = document.getElementById("sidebar");
  const backdropEl = document.getElementById("sidebar-backdrop");

  function syncSidebarBackdrop() {
    if (!sidebarEl || !backdropEl) return;
    const isMobile = window.innerWidth <= 768;
    const isOpen = !sidebarEl.classList.contains("collapsed");
    backdropEl.classList.toggle("hidden", !(isMobile && isOpen));
  }

  function closeSidebarOnMobile() {
    if (window.innerWidth <= 768 && sidebarEl) {
      sidebarEl.classList.add("collapsed");
      syncSidebarBackdrop();
      setTimeout(() => map.invalidateSize(), 220);
    }
  }

  if ((window.innerWidth <= 768 || config.sidebar_position === "collapsed") && sidebarEl) {
    sidebarEl.classList.add("collapsed");
  }
  syncSidebarBackdrop();
  window.addEventListener("resize", syncSidebarBackdrop);

  document.getElementById("sidebar-toggle").addEventListener("click", () => {
    sidebarEl.classList.toggle("collapsed");
    syncSidebarBackdrop();
    setTimeout(() => map.invalidateSize(), 220);
  });

  function wirePanelResizers(onMapResize) {
    const sbResizer = document.getElementById("sidebar-resizer");
    if (sbResizer && sidebarEl) {
      sbResizer.addEventListener("pointerdown", (ev) => {
        if (window.innerWidth <= 768) return;
        ev.preventDefault();
        sbResizer.classList.add("dragging");
        sidebarEl.classList.add("resizing");
        try { sbResizer.setPointerCapture(ev.pointerId); } catch (_e) {}
        const startX = ev.clientX;
        const startW = sidebarEl.getBoundingClientRect().width;
        const isRight = document.documentElement.getAttribute("data-sidebar-pos") === "right";
        const onMove = (mev) => {
          const dx = isRight ? (startX - mev.clientX) : (mev.clientX - startX);
          const maxW = Math.min(640, Math.floor(window.innerWidth * 0.55));
          const nextW = Math.max(240, Math.min(maxW, Math.round(startW + dx)));
          document.documentElement.style.setProperty("--sidebar-w", nextW + "px");
          if (onMapResize) onMapResize();
        };
        const onUp = (uev) => {
          sbResizer.classList.remove("dragging");
          sidebarEl.classList.remove("resizing");
          try { sbResizer.releasePointerCapture(uev.pointerId); } catch (_e) {}
          sbResizer.removeEventListener("pointermove", onMove);
          sbResizer.removeEventListener("pointerup", onUp);
          sbResizer.removeEventListener("pointercancel", onUp);
          if (onMapResize) setTimeout(onMapResize, 60);
        };
        sbResizer.addEventListener("pointermove", onMove);
        sbResizer.addEventListener("pointerup", onUp);
        sbResizer.addEventListener("pointercancel", onUp);
      });
      sbResizer.addEventListener("dblclick", () => {
        document.documentElement.style.setProperty("--sidebar-w", "380px");
        if (onMapResize) setTimeout(onMapResize, 60);
      });
    }

    const attrDrawerEl = document.getElementById("attr-drawer");
    const attrResizerEl = document.getElementById("attr-resizer");
    const attrExpandBtn = document.getElementById("attr-expand");
    let attrExpanded = false;
    function toggleAttrDrawerHeight() {
      if (!attrDrawerEl) return;
      attrExpanded = !attrExpanded;
      const nextH = attrExpanded ? Math.round(window.innerHeight * 0.72) : 290;
      document.documentElement.style.setProperty("--attr-h", nextH + "px");
      if (onMapResize) setTimeout(onMapResize, 60);
    }
    if (attrResizerEl && attrDrawerEl) {
      attrResizerEl.addEventListener("pointerdown", (ev) => {
        ev.preventDefault();
        attrResizerEl.classList.add("dragging");
        attrDrawerEl.classList.add("resizing");
        try { attrResizerEl.setPointerCapture(ev.pointerId); } catch (_e) {}
        const startY = ev.clientY;
        const startH = attrDrawerEl.getBoundingClientRect().height;
        const onMove = (mev) => {
          const dy = startY - mev.clientY;
          const maxH = Math.max(240, Math.floor(window.innerHeight * 0.84));
          const nextH = Math.max(150, Math.min(maxH, Math.round(startH + dy)));
          document.documentElement.style.setProperty("--attr-h", nextH + "px");
          if (onMapResize) onMapResize();
        };
        const onUp = (uev) => {
          attrResizerEl.classList.remove("dragging");
          attrDrawerEl.classList.remove("resizing");
          try { attrResizerEl.releasePointerCapture(uev.pointerId); } catch (_e) {}
          attrResizerEl.removeEventListener("pointermove", onMove);
          attrResizerEl.removeEventListener("pointerup", onUp);
          attrResizerEl.removeEventListener("pointercancel", onUp);
          if (onMapResize) setTimeout(onMapResize, 60);
        };
        attrResizerEl.addEventListener("pointermove", onMove);
        attrResizerEl.addEventListener("pointerup", onUp);
        attrResizerEl.addEventListener("pointercancel", onUp);
      });
      attrResizerEl.addEventListener("dblclick", toggleAttrDrawerHeight);
    }
    if (attrExpandBtn) attrExpandBtn.addEventListener("click", toggleAttrDrawerHeight);
  }
  wirePanelResizers(() => map.invalidateSize());

  const sidebarCloseBtn = document.getElementById("sidebar-close");
  if (sidebarCloseBtn) sidebarCloseBtn.addEventListener("click", closeSidebarOnMobile);
  if (backdropEl) backdropEl.addEventListener("click", closeSidebarOnMobile);

  document.getElementById("btn-zoom-all").addEventListener("click", () => zoomToAll(false));
  const btnZoomMobile = document.getElementById("btn-zoom-all-mobile");
  if (btnZoomMobile) btnZoomMobile.addEventListener("click", () => zoomToAll(false));
  const btnZoomDrawer = document.getElementById("btn-zoom-all-drawer");
  if (btnZoomDrawer) btnZoomDrawer.addEventListener("click", () => { zoomToAll(false); closeSidebarOnMobile(); });

  // --- Live Auto-Refresh via SSE (/events) ---
  if (config.enable_live_reload && typeof EventSource !== "undefined") {
    const es = new EventSource("events");
    es.addEventListener("sync", async (ev) => {
      let reloadRequired = false;
      try {
        const payload = JSON.parse(ev.data || "{}");
        syncVersion = payload.sync_version || syncVersion + 1;
        reloadRequired = Boolean(payload.reload_required);
      } catch (_e) {
        syncVersion += 1;
      }
      if (reloadRequired) {
        showToast("Synchronisation de la carte (v" + syncVersion + ")...", 1500);
        setTimeout(() => window.location.reload(), 250);
        return;
      }
      try {
        const cfgResp = await fetch("config.json?_v=" + encodeURIComponent(syncVersion), { cache: "no-store" });
        if (cfgResp.ok) {
          const nextCfg = await cfgResp.json();
          const byPub = new Map((nextCfg.layers || []).map((l) => [l.published_name, l]));
          for (const layer of config.layers || []) {
            const nl = byPub.get(layer.published_name);
            if (!nl) continue;
            if (typeof nl.opacity === "number") applyLayerOpacity(layer, nl.opacity);
            if (typeof nl.visible === "boolean") applyLayerVisibility(layer, nl.visible);
          }
          if (Array.isArray(nextCfg.themes)) config.themes = nextCfg.themes;
          renderSidebar();
        }
      } catch (_cfgErr) {
        /* ignore transient config fetch */
      }
      for (const layer of config.layers || []) {
        if (layer.mode === "wms") {
          const entry = leafletLayerGroups.get(layer.published_name);
          if (entry && entry.wms) entry.wms.setParams({ _v: syncVersion });
          if (layer.legend_url) {
            const img = document.querySelector('img[data-legend-layer="' + layer.published_name + '"]');
            if (img) {
              const sep = layer.legend_url.includes("?") ? "&" : "?";
              img.src = layer.legend_url + sep + "_v=" + syncVersion;
            }
          }
        }
      }
      showToast("Styles mis à jour (v" + syncVersion + ")", 2500);
    });
  }
})();
"""
