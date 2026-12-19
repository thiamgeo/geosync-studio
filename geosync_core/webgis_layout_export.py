"""Shared high-resolution cartographic layout & raw PNG exporter (MapLibre + Leaflet).

Renders a complete print-ready cartographic plate onto an off-screen HTML5
Canvas with explicit serif cartographic typography, neatline border, coordinate
grid ticks, split North arrow, graphic metric scale bar, vector legend, title,
optional author/year, projection caption, high-DPI QGIS symbology, and labels.
"""

from __future__ import annotations


def render_layout_export_js() -> str:
    """Return the shared JS helper assigning window.__GEOSYNC_EXPORT_LAYOUT__."""
    return r"""/* GeoSync Studio — Cartographic Layout & Raw PNG Exporter */
(function () {
  "use strict";

  const CART_FONT = '"Times New Roman", Georgia, "Liberation Serif", serif';
  const EARTH_HALF = 20037508.342789244;

  function lngLatToMerc(lng, lat) {
    const clLng = Math.max(-180, Math.min(180, Number(lng) || 0));
    const clLat = Math.max(-85.05112878, Math.min(85.05112878, Number(lat) || 0));
    const x = (clLng * EARTH_HALF) / 180.0;
    const rad = (clLat * Math.PI) / 180.0;
    const y = (Math.log(Math.tan(Math.PI / 4 + rad / 2)) * EARTH_HALF) / Math.PI;
    return [x, y];
  }

  function mercToLngLat(mx, my) {
    const lng = (mx / EARTH_HALF) * 180.0;
    const lat = (2 * Math.atan(Math.exp((my / EARTH_HALF) * Math.PI)) - Math.PI / 2) * (180.0 / Math.PI);
    return [lng, lat];
  }

  function evalOp(op, feat) {
    if (!Array.isArray(op)) return op;
    const fn = op[0];
    const props = (feat && feat.properties) || {};
    if (fn === "get") return props[op[1]];
    if (fn === "coalesce") {
      for (let i = 1; i < op.length; i++) {
        const v = evalOp(op[i], feat);
        if (v !== null && v !== undefined) return v;
      }
      return null;
    }
    if (fn === "to-string") return String(evalOp(op[1], feat) ?? "");
    if (fn === "to-number") return Number(evalOp(op[1], feat));
    if (fn === "has") return Object.prototype.hasOwnProperty.call(props, op[1]) && props[op[1]] !== null && props[op[1]] !== undefined;
    if (fn === "geometry-type") return feat && feat.geometry ? feat.geometry.type : "";
    return evalExpr(op, feat);
  }

  function evalExpr(expr, feat) {
    if (!Array.isArray(expr) || expr.length === 0) return true;
    const fn = expr[0];
    if (fn === "all") return expr.slice(1).every((s) => Boolean(evalExpr(s, feat)));
    if (fn === "any") return expr.slice(1).some((s) => Boolean(evalExpr(s, feat)));
    if (fn === "!") return !Boolean(evalExpr(expr[1], feat));
    if (fn === "has") return Boolean(evalOp(expr, feat));
    if (fn === "==") return evalOp(expr[1], feat) == evalOp(expr[2], feat); // eslint-disable-line eqeqeq
    if (fn === "!=") return evalOp(expr[1], feat) != evalOp(expr[2], feat); // eslint-disable-line eqeqeq
    if (fn === ">") return Number(evalOp(expr[1], feat)) > Number(evalOp(expr[2], feat));
    if (fn === ">=") return Number(evalOp(expr[1], feat)) >= Number(evalOp(expr[2], feat));
    if (fn === "<") return Number(evalOp(expr[1], feat)) < Number(evalOp(expr[2], feat));
    if (fn === "<=") return Number(evalOp(expr[1], feat)) <= Number(evalOp(expr[2], feat));
    if (fn === "in") {
      const needle = evalOp(expr[1], feat);
      const hay = evalOp(expr[2], feat);
      if (Array.isArray(hay)) return hay.includes(needle);
      return expr.slice(2).map((x) => evalOp(x, feat)).includes(needle);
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
        } else if (evalExpr(rule.filter, feat)) {
          return Object.assign({}, defSym, rule.symbol || {});
        }
      }
      return elseSym;
    }
    return st.symbol || defSym;
  }

  function loadImageCors(url) {
    return new Promise((resolve) => {
      try {
        const img = new Image();
        img.crossOrigin = "anonymous";
        const timer = setTimeout(() => resolve(null), 6500);
        img.onload = () => { clearTimeout(timer); resolve(img); };
        img.onerror = () => { clearTimeout(timer); resolve(null); };
        img.src = url;
      } catch (_err) {
        resolve(null);
      }
    });
  }

  function loadDataImage(dataUri) {
    return new Promise((resolve) => {
      if (!dataUri || typeof dataUri !== "string") { resolve(null); return; }
      try {
        const img = new Image();
        img.onload = () => resolve(img);
        img.onerror = () => resolve(null);
        img.src = dataUri;
      } catch (_err) {
        resolve(null);
      }
    });
  }

  function buildHatchTileCanvas(sym) {
    const s = sym || {};
    const pat = String(s.fill_pattern || "").trim().toLowerCase();
    if (!pat) return null;
    const col = String(s.pattern_color || s.fill_color || "#3B82F6");
    const spacing = Math.max(8, Math.min(36, Math.round(Number(s.pattern_spacing || 10) * 1.4)));
    const lw = Math.max(1.2, Math.min(6, Number(s.pattern_width || 1.6) * 1.3));
    const angle = Number(s.pattern_angle || 45);
    const size = pat === "dots" ? spacing : (pat.startsWith("dense") ? 14 : Math.max(16, spacing * 2));
    const half = size / 2;
    const cv = document.createElement("canvas");
    cv.width = size;
    cv.height = size;
    const c = cv.getContext("2d");
    c.strokeStyle = col;
    c.fillStyle = col;
    c.lineWidth = lw;
    c.lineCap = "square";

    if (pat === "horizontal") {
      c.beginPath(); c.moveTo(0, half); c.lineTo(size, half); c.stroke();
    } else if (pat === "vertical") {
      c.beginPath(); c.moveTo(half, 0); c.lineTo(half, size); c.stroke();
    } else if (pat === "cross") {
      c.beginPath(); c.moveTo(0, half); c.lineTo(size, half); c.moveTo(half, 0); c.lineTo(half, size); c.stroke();
    } else if (pat === "b_diagonal") {
      for (let off = -size; off <= size; off += half) { c.beginPath(); c.moveTo(off, 0); c.lineTo(off + size, size); c.stroke(); }
    } else if (pat === "f_diagonal") {
      for (let off = 0; off <= size * 2; off += half) { c.beginPath(); c.moveTo(off, 0); c.lineTo(off - size, size); c.stroke(); }
    } else if (pat === "diagonal_x") {
      for (let off = -size; off <= size * 2; off += half) {
        c.beginPath(); c.moveTo(off, 0); c.lineTo(off + size, size);
        c.moveTo(off, 0); c.lineTo(off - size, size); c.stroke();
      }
    } else if (pat === "line_pattern") {
      const rad = (angle * Math.PI) / 180;
      const step = Math.max(6, spacing);
      c.save();
      c.translate(size / 2, size / 2);
      c.rotate(-rad);
      for (let y = -size * 2; y <= size * 2; y += step) { c.beginPath(); c.moveTo(-size * 2, y); c.lineTo(size * 2, y); c.stroke(); }
      c.restore();
    } else if (pat === "dots") {
      c.beginPath(); c.arc(size / 2, size / 2, Math.max(1.5, lw * 1.1), 0, Math.PI * 2); c.fill();
    } else if (pat.startsWith("dense")) {
      const lvl = Math.max(1, Math.min(7, parseInt(pat.replace("dense", ""), 10) || 4));
      const step = Math.max(3, 10 - lvl);
      for (let y = 1; y < size; y += step) {
        for (let x = (y % 2) ? 1 : 2; x < size; x += step) c.fillRect(x, y, 1.6, 1.6);
      }
    }
    return cv;
  }

  function hexToRgba(hexCol, alpha) {
    const clean = String(hexCol || "#3B82F6").replace("#", "");
    const a = typeof alpha === "number" ? Math.max(0, Math.min(1, alpha)) : 1;
    if (clean.length === 6) {
      const r = parseInt(clean.slice(0, 2), 16) || 0;
      const g = parseInt(clean.slice(2, 4), 16) || 0;
      const b = parseInt(clean.slice(4, 6), 16) || 0;
      return "rgba(" + r + "," + g + "," + b + "," + a + ")";
    }
    return hexCol || "#3B82F6";
  }

  function polyInteriorLngLat(geom) {
    if (!geom || !geom.coordinates) return null;
    let rings = null;
    if (geom.type === "Polygon") rings = geom.coordinates;
    else if (geom.type === "MultiPolygon" && geom.coordinates.length) {
      let bestArea = -1;
      for (const poly of geom.coordinates) {
        if (!Array.isArray(poly) || !poly.length) continue;
        let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
        for (const p of poly[0]) {
          if (p[0] < minX) minX = p[0]; if (p[1] < minY) minY = p[1];
          if (p[0] > maxX) maxX = p[0]; if (p[1] > maxY) maxY = p[1];
        }
        const a = (maxX - minX) * (maxY - minY);
        if (a > bestArea) { bestArea = a; rings = poly; }
      }
    }
    if (!rings || !rings.length || !rings[0].length) return null;
    const ring = rings[0];
    let sx = 0, sy = 0;
    for (const p of ring) { sx += p[0]; sy += p[1]; }
    return [sx / ring.length, sy / ring.length];
  }

  function geomLabelAnchorLngLat(geom) {
    if (!geom) return null;
    if (geom.type === "Point") return geom.coordinates;
    if (geom.type === "MultiPoint" && geom.coordinates.length) return geom.coordinates[0];
    if (geom.type === "LineString" && geom.coordinates.length) {
      return geom.coordinates[Math.floor(geom.coordinates.length / 2)];
    }
    if (geom.type === "MultiLineString" && geom.coordinates.length && geom.coordinates[0].length) {
      const line = geom.coordinates[0];
      return line[Math.floor(line.length / 2)];
    }
    return polyInteriorLngLat(geom);
  }

  function drawPointMarker(ctx, x, y, sym, opacityScale, imgCache) {
    if (typeof sym.marker_icon === "string" && imgCache.has(sym.marker_icon)) {
      const img = imgCache.get(sym.marker_icon);
      if (img) {
        const size = Math.max(14, Math.min(48, Number(sym.radius || 7) * 3.2));
        ctx.save();
        ctx.globalAlpha = opacityScale;
        ctx.drawImage(img, x - size / 2, y - size / 2, size, size);
        ctx.restore();
        return;
      }
    }
    const shape = String(sym.marker_shape || "circle").toLowerCase();
    const r = Math.max(4, Math.min(36, Number(sym.radius || 6) * 1.45));
    const hasFill = sym.has_fill !== false && Number(sym.fill_opacity ?? 1.0) > 0.001;
    const hasStroke = sym.has_stroke !== false && Number(sym.stroke_opacity ?? 1.0) > 0.001 && Number(sym.stroke_width ?? 1.5) > 0;
    const fillCol = hexToRgba(sym.fill_color || "#3B82F6", Number(sym.fill_opacity ?? 1.0) * opacityScale);
    const strokeCol = hexToRgba(sym.stroke_color || "#FFFFFF", Number(sym.stroke_opacity ?? 1.0) * opacityScale);
    const sw = hasStroke ? Math.max(1.2, Number(sym.stroke_width ?? 1.5) * 1.4) : 0;

    ctx.beginPath();
    if (shape === "square") {
      ctx.rect(x - r, y - r, r * 2, r * 2);
    } else if (shape === "diamond") {
      ctx.moveTo(x, y - r); ctx.lineTo(x + r, y); ctx.lineTo(x, y + r); ctx.lineTo(x - r, y); ctx.closePath();
    } else if (shape === "triangle") {
      ctx.moveTo(x, y - r); ctx.lineTo(x + r * 0.9, y + r * 0.8); ctx.lineTo(x - r * 0.9, y + r * 0.8); ctx.closePath();
    } else if (shape === "star") {
      for (let i = 0; i < 10; i++) {
        const rad = i % 2 === 0 ? r : r * 0.45;
        const a = -Math.PI / 2 + (i * Math.PI) / 5;
        if (i === 0) ctx.moveTo(x + Math.cos(a) * rad, y + Math.sin(a) * rad);
        else ctx.lineTo(x + Math.cos(a) * rad, y + Math.sin(a) * rad);
      }
      ctx.closePath();
    } else if (shape === "cross") {
      ctx.moveTo(x - r, y); ctx.lineTo(x + r, y); ctx.moveTo(x, y - r); ctx.lineTo(x, y + r);
    } else if (shape === "x") {
      const d = r * 0.78;
      ctx.moveTo(x - d, y - d); ctx.lineTo(x + d, y + d); ctx.moveTo(x + d, y - d); ctx.lineTo(x - d, y + d);
    } else {
      ctx.arc(x, y, r, 0, Math.PI * 2);
    }
    if (hasFill && shape !== "cross" && shape !== "x") {
      ctx.fillStyle = fillCol;
      ctx.fill();
    }
    if (sw > 0 || shape === "cross" || shape === "x") {
      ctx.strokeStyle = strokeCol;
      ctx.lineWidth = Math.max(1.5, sw);
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.stroke();
    }
  }

  function formatCoordLabel(val, isLng) {
    const absVal = Math.abs(val);
    const hemi = isLng ? (val >= 0 ? "E" : "O") : (val >= 0 ? "N" : "S");
    return absVal.toFixed(3) + "°" + hemi;
  }

  function pickNiceScaleMeters(targetMeters) {
    const steps = [10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000, 20000, 25000, 50000, 100000, 200000, 500000, 1000000];
    let best = steps[0];
    for (const s of steps) {
      if (s <= targetMeters * 1.15) best = s;
    }
    return best;
  }

  function drawNorthArrow(ctx, cx, cy) {
    ctx.save();
    // Subtle outer compass ring
    ctx.beginPath();
    ctx.arc(cx, cy, 42, 0, Math.PI * 2);
    ctx.strokeStyle = "#CBD5E1";
    ctx.lineWidth = 1.6;
    ctx.stroke();

    function drawPointer(tipX, tipY, lX, lY, rX, rY, flipShade) {
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(tipX, tipY);
      ctx.lineTo(lX, lY);
      ctx.closePath();
      ctx.fillStyle = flipShade ? "#FFFFFF" : "#0F172A";
      ctx.fill();
      ctx.strokeStyle = "#0F172A";
      ctx.lineWidth = 1.6;
      ctx.stroke();

      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(tipX, tipY);
      ctx.lineTo(rX, rY);
      ctx.closePath();
      ctx.fillStyle = flipShade ? "#0F172A" : "#FFFFFF";
      ctx.fill();
      ctx.stroke();
    }

    // Balanced shorter South, East, West pointers
    drawPointer(cx + 38, cy, cx + 10, cy - 10, cx + 10, cy + 10, false);
    drawPointer(cx - 38, cy, cx - 10, cy + 10, cx - 10, cy - 10, false);
    drawPointer(cx, cy + 38, cx + 10, cy + 10, cx - 10, cy + 10, false);
    // Prominent North pointer
    drawPointer(cx, cy - 58, cx - 15, cy - 12, cx + 15, cy - 12, false);

    // Bold N and clear cardinal labels (S / O / E)
    ctx.fillStyle = "#0F172A";
    ctx.font = "bold 42px " + CART_FONT;
    ctx.textAlign = "center";
    ctx.textBaseline = "bottom";
    ctx.fillText("N", cx, cy - 62);

    ctx.fillStyle = "#334155";
    ctx.font = "bold 28px " + CART_FONT;
    ctx.textBaseline = "top";
    ctx.fillText("S", cx, cy + 46);
    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    ctx.fillText("O", cx - 50, cy);
    ctx.textAlign = "left";
    ctx.fillText("E", cx + 50, cy);
    ctx.restore();
  }

  function drawScaleBar(ctx, centerX, y, metersPerPx, maxBarPx) {
    const capPx = maxBarPx || 480;
    const rawMeters = metersPerPx * (capPx * 0.88);
    const totalMeters = pickNiceScaleMeters(Math.max(10, rawMeters));
    const barPx = Math.max(200, Math.min(capPx, totalMeters / metersPerPx));
    const isKm = totalMeters >= 1000;
    const maxVal = isKm ? totalMeters / 1000 : totalMeters;
    const unit = isKm ? "Km" : "m";
    const segs = 4;
    const segW = barPx / segs;
    const barH = 26;

    ctx.save();
    ctx.font = "bold 38px " + CART_FONT;
    const unitW = ctx.measureText(unit).width;
    const totalW = barPx + 16 + unitW;
    const x = Math.round(centerX - totalW * 0.5);

    const fmtTick = (v) => (Math.abs(v - Math.round(v)) < 1e-6 ? String(Math.round(v)) : v.toFixed(1));
    ctx.fillStyle = "#111827";
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    ctx.fillText(unit, x + barPx + 16, y + barH * 0.5);

    ctx.strokeStyle = "#111827";
    ctx.lineWidth = 2.2;
    for (let i = 0; i < segs; i++) {
      ctx.fillStyle = i % 2 === 0 ? "#111827" : "#FFFFFF";
      ctx.fillRect(x + i * segW, y, segW, barH);
      ctx.strokeRect(x + i * segW, y, segW, barH);
    }

    ctx.fillStyle = "#111827";
    ctx.font = "bold 38px " + CART_FONT;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText("0", x, y + barH + 12);
    if (segW >= 54) {
      ctx.fillText(fmtTick(maxVal * 0.25), x + segW, y + barH + 12);
    }
    ctx.fillText(fmtTick(maxVal * 0.5), x + segW * 2, y + barH + 12);
    ctx.fillText(fmtTick(maxVal), x + barPx, y + barH + 12);
    ctx.restore();
  }

  function drawLegendSwatch(ctx, x, y, w, h, sym, gType, imgCache, swatchOpts) {
    const s = sym || {};
    if (typeof s.legend_icon === "string" && imgCache.has(s.legend_icon)) {
      const img = imgCache.get(s.legend_icon);
      if (img) {
        const iw = img.naturalWidth || img.width || 24;
        const ih = img.naturalHeight || img.height || 18;
        const sc = Math.min(w / iw, h / ih);
        const dw = iw * sc;
        const dh = ih * sc;
        ctx.drawImage(img, x + (w - dw) / 2, y + (h - dh) / 2, dw, dh);
        return;
      }
    }
    if (gType.includes("line")) {
      if (s.line_wave) {
        ctx.save();
        ctx.strokeStyle = hexToRgba(s.stroke_color || "#0C64FF", Number(s.stroke_opacity ?? 1.0));
        ctx.lineWidth = Math.max(1.8, Math.min(5, Number(s.stroke_width || 1.6) * 1.4));
        ctx.lineCap = "round";
        ctx.beginPath();
        for (let sx = 0; sx <= w - 4; sx += 2) {
          const wy = y + h / 2 + Math.sin((sx / Math.max(12, w / 3)) * Math.PI * 2) * (h * 0.24);
          if (sx === 0) ctx.moveTo(x + 2 + sx, wy);
          else ctx.lineTo(x + 2 + sx, wy);
        }
        ctx.stroke();
        ctx.restore();
        return;
      }
      const passes = Array.isArray(s.stroke_layers) && s.stroke_layers.length
        ? s.stroke_layers
        : (s.has_stroke !== false ? [{ color: s.stroke_color || "#1E3A8A", width: s.stroke_width ?? 2.5, opacity: s.stroke_opacity ?? 1.0, dash: s.line_dash, cap: s.line_cap, join: s.line_join }] : []);
      for (const sl of passes) {
        const op = Number(sl.opacity ?? 1.0);
        if (op <= 0.001) continue;
        ctx.save();
        ctx.strokeStyle = hexToRgba(sl.color || "#1E3A8A", op);
        ctx.lineWidth = Math.max(1.4, Math.min(10, Number(sl.width ?? 2.5) * 1.25));
        ctx.lineCap = sl.cap || "round";
        ctx.lineJoin = sl.join || "round";
        if (Array.isArray(sl.dash) && sl.dash.length >= 2) {
          ctx.setLineDash(sl.dash.map((v) => Math.max(3, v * 3)));
        }
        ctx.beginPath();
        ctx.moveTo(x + 2, y + h / 2);
        ctx.lineTo(x + w - 2, y + h / 2);
        ctx.stroke();
        ctx.restore();
      }
      for (const lm of Array.isArray(s.line_markers) ? s.line_markers : []) {
        const col = lm.stroke_color || lm.color || "#0F172A";
        ctx.save();
        ctx.strokeStyle = col;
        ctx.fillStyle = col;
        ctx.lineWidth = Math.max(1.6, Number(lm.stroke_width || 1.4));
        ctx.lineCap = "round";
        const ticks = [0.22, 0.5, 0.78];
        for (const frac of ticks) {
          const tx = x + 2 + (w - 4) * frac;
          if (lm.shape === "line" || lm.kind === "hash") {
            ctx.beginPath(); ctx.moveTo(tx, y + h * 0.22); ctx.lineTo(tx, y + h * 0.78); ctx.stroke();
          } else {
            ctx.beginPath(); ctx.arc(tx, y + h / 2, 4.5, 0, Math.PI * 2); ctx.fill();
          }
        }
        ctx.restore();
      }
      return;
    }
    if (gType.includes("point")) {
      const rDraw = (swatchOpts && typeof swatchOpts.drawR === "number")
        ? swatchOpts.drawR
        : Math.max(5, Math.min(34, Number(s.radius || 6) * 1.45));
      drawPointMarker(ctx, x + w / 2, y + h / 2, Object.assign({}, s, { radius: rDraw / 1.45 }), 1.0, imgCache);
      return;
    }
    const isHollow = s.has_fill === false || (typeof s.fill_opacity === "number" && s.fill_opacity <= 0.001);
    const isNoStroke = s.has_stroke === false || (typeof s.stroke_opacity === "number" && s.stroke_opacity <= 0.001) || (typeof s.stroke_width === "number" && s.stroke_width <= 0);
    ctx.save();
    if (!isHollow) {
      ctx.fillStyle = hexToRgba(s.fill_color || "#3B82F6", Number(s.fill_opacity ?? 0.85));
      ctx.fillRect(x, y, w, h);
    } else if (s.fill_pattern) {
      const patCv = buildHatchTileCanvas(s);
      if (patCv) {
        const pat = ctx.createPattern(patCv, "repeat");
        if (pat) { ctx.fillStyle = pat; ctx.fillRect(x, y, w, h); }
      }
    }
    if (!isNoStroke) {
      ctx.strokeStyle = s.stroke_color || "#111827";
      ctx.lineWidth = Math.max(1.2, Math.min(3.5, Number(s.stroke_width || 1.6)));
      if (Array.isArray(s.line_dash) && s.line_dash.length >= 2) {
        ctx.setLineDash(s.line_dash.map((v) => Math.max(3, v * 2.5)));
      }
      ctx.strokeRect(x, y, w, h);
    }
    ctx.restore();
  }

  function buildLegendEntries(layers) {
    const blocks = [];
    for (const lyr of layers) {
      if (lyr.visible === false) continue;
      const st = lyr.style || {};
      const gType = String(lyr.geometry_type || "polygon").toLowerCase();
      const rows = [];
      if (st.renderer === "categorized" && Array.isArray(st.categories)) {
        for (const cat of st.categories.slice(0, 20)) {
          rows.push({ label: String(cat.label || cat.value || ""), sym: cat.symbol || st.symbol || {} });
        }
      } else if (st.renderer === "graduated" && Array.isArray(st.ranges)) {
        for (const rng of st.ranges.slice(0, 16)) {
          rows.push({ label: String(rng.label || (rng.lower + " - " + rng.upper)), sym: rng.symbol || st.symbol || {} });
        }
      } else if (st.renderer === "rule_based" && Array.isArray(st.rules)) {
        for (const r of st.rules.slice(0, 16)) {
          rows.push({ label: String(r.label || "Règle"), sym: r.symbol || st.symbol || {} });
        }
      } else if (st.renderer === "raster") {
        if (Array.isArray(st.classes) && st.classes.length) {
          for (const cls of st.classes.slice(0, 20)) {
            rows.push({
              label: String(cls.label || ""),
              sym: {
                has_fill: true,
                fill_color: cls.color || "#64748B",
                fill_opacity: typeof cls.opacity === "number" ? cls.opacity : 1.0,
                has_stroke: true,
                stroke_color: "#334155",
                stroke_width: 1.0
              }
            });
          }
        } else if (Array.isArray(st.gradient) && st.gradient.length >= 2) {
          rows.push({
            isGradient: true,
            gradient: st.gradient,
            minLabel: String(st.min_label || ""),
            maxLabel: String(st.max_label || "")
          });
        } else {
          rows.push({ label: String(lyr.name), sym: st.symbol || {} });
        }
      } else {
        rows.push({ label: String((st.symbol && st.symbol.label) || lyr.name), sym: st.symbol || {} });
      }
      const heading = String(st.heading || "").trim();
      const showHeading = heading && heading !== lyr.name && (st.renderer === "categorized" || st.renderer === "graduated");
      let maxPointRadius = 0;
      if (gType.includes("point")) {
        for (const r of rows) {
          const rr = Number((r.sym && r.sym.radius) || 6);
          if (Number.isFinite(rr) && rr > maxPointRadius) maxPointRadius = rr;
        }
      }
      blocks.push({ title: lyr.name, heading: showHeading ? heading : "", isGroup: true, gType, maxPointRadius, rows });
    }
    return blocks;
  }

  function extendBoundsFromCoords(coords, bbox) {
    if (!Array.isArray(coords) || coords.length === 0) return;
    if (typeof coords[0] === "number" && typeof coords[1] === "number") {
      const lng = coords[0];
      const lat = coords[1];
      if (Number.isFinite(lng) && Number.isFinite(lat)) {
        if (lng < bbox[0]) bbox[0] = lng;
        if (lat < bbox[1]) bbox[1] = lat;
        if (lng > bbox[2]) bbox[2] = lng;
        if (lat > bbox[3]) bbox[3] = lat;
      }
      return;
    }
    for (const sub of coords) extendBoundsFromCoords(sub, bbox);
  }

  function extendBoundsFromGeom(geom, bbox) {
    if (!geom) return;
    if (geom.type === "GeometryCollection" && Array.isArray(geom.geometries)) {
      for (const g of geom.geometries) extendBoundsFromGeom(g, bbox);
    } else if (geom.coordinates) {
      extendBoundsFromCoords(geom.coordinates, bbox);
    }
  }

  function computeVisibleLayersBounds(layers, geojsonCache, activeFilters) {
    const bbox = [Infinity, Infinity, -Infinity, -Infinity];
    for (const lyr of layers || []) {
      if (lyr.visible === false) continue;
      const gj = geojsonCache && geojsonCache.get(lyr.published_name);
      if (gj && Array.isArray(gj.features) && gj.features.length > 0) {
        const st = lyr.style || {};
        const selectedCats = activeFilters && activeFilters.get(lyr.published_name);
        let usedFeature = false;
        for (const feat of gj.features) {
          if (selectedCats && selectedCats.size > 0 && st.field) {
            const val = String((feat.properties && feat.properties[st.field]) ?? "");
            if (!selectedCats.has(val)) continue;
          }
          if (feat && feat.geometry) {
            extendBoundsFromGeom(feat.geometry, bbox);
            usedFeature = true;
          }
        }
        if (usedFeature) continue;
      }
      if (Array.isArray(lyr.bounds) && lyr.bounds.length === 4) {
        const lb = lyr.bounds.map(Number);
        if (lb.every(Number.isFinite)) {
          if (lb[0] < bbox[0]) bbox[0] = lb[0];
          if (lb[1] < bbox[1]) bbox[1] = lb[1];
          if (lb[2] > bbox[2]) bbox[2] = lb[2];
          if (lb[3] > bbox[3]) bbox[3] = lb[3];
        }
      }
    }
    if (bbox.every(Number.isFinite) && bbox[0] <= bbox[2] && bbox[1] <= bbox[3]) {
      return bbox;
    }
    return null;
  }

  async function exportCartographicPng(opts) {
    const config = opts.config || {};
    const mode = opts.mode === "raw" ? "raw" : "layout";
    const currentBasemap = opts.currentBasemap || "none";
    const BASEMAPS = opts.BASEMAPS || {};
    const geojsonCache = opts.geojsonCache;
    const activeFilters = opts.activeCategoryFilters;
    const bounds = opts.bounds; // [west, south, east, north]
    const zoom = Number(opts.zoom || 12);
    const syncVersion = opts.syncVersion || Date.now();
    const slug = String(config.title || "carte_geosync")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_|_$/g, "") || "carte_geosync";

    if (mode === "raw" && opts.webglCanvas) {
      try {
        const directUrl = opts.webglCanvas.toDataURL("image/png");
        window.__GEOSYNC_LAST_EXPORT_DATA_URL__ = directUrl;
        const a = document.createElement("a");
        a.href = directUrl;
        a.download = slug + "_capture.png";
        a.click();
        return { ok: true, mode: "raw", dataUrl: directUrl };
      } catch (_err) {
        /* fallback to offscreen canvas compositor if CORS tainted WebGL canvas */
      }
    }

    const isLayout = mode === "layout";
    const W = isLayout ? 2480 : 1800;
    const H = isLayout ? 1754 : 1200;
    const mx = isLayout ? 158 : 0;
    const my = isLayout ? 232 : 0;
    const mw = isLayout ? 1480 : W;
    const mh = isLayout ? 1392 : H;

    const canvas = document.createElement("canvas");
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, W, H);

    // Frame to visible layers ("Zoom to Layer") with tight 3% cartographic margin in layout mode
    const fallbackBounds = (Array.isArray(config.bounds) && config.bounds.length === 4) ? config.bounds : bounds;
    const targetBounds = isLayout
      ? (computeVisibleLayersBounds(config.layers || [], geojsonCache, activeFilters) || fallbackBounds)
      : bounds;
    const swM = lngLatToMerc(targetBounds[0], targetBounds[1]);
    const neM = lngLatToMerc(targetBounds[2], targetBounds[3]);
    let minMx = swM[0], maxMx = neM[0], minMy = swM[1], maxMy = neM[1];
    if (maxMx <= minMx) { minMx -= 500; maxMx += 500; }
    if (maxMy <= minMy) { minMy -= 500; maxMy += 500; }

    const padFactor = isLayout ? 1.06 : 1.0;
    const dataSpanX = maxMx - minMx;
    const dataSpanY = maxMy - minMy;
    const scale = Math.min(mw / (dataSpanX * padFactor), mh / (dataSpanY * padFactor));
    const centerMx = (minMx + maxMx) * 0.5;
    const centerMy = (minMy + maxMy) * 0.5;
    const viewSpanX = mw / scale;
    const viewSpanY = mh / scale;
    const vMinMx = centerMx - viewSpanX * 0.5;
    const vMaxMx = centerMx + viewSpanX * 0.5;
    const vMinMy = centerMy - viewSpanY * 0.5;
    const vMaxMy = centerMy + viewSpanY * 0.5;

    function projectLngLat(lng, lat) {
      const m = lngLatToMerc(lng, lat);
      const px = mx + ((m[0] - vMinMx) / (vMaxMx - vMinMx)) * mw;
      const py = my + ((vMaxMy - m[1]) / (vMaxMy - vMinMy)) * mh;
      return [px, py];
    }

    // Preload any data-URI icons/pattern tiles used by visible layers
    const imgCache = new Map();
    const imgPromises = [];
    for (const lyr of config.layers || []) {
      const st = lyr.style || {};
      const syms = [st.symbol, st.default_symbol];
      if (Array.isArray(st.categories)) for (const c of st.categories) syms.push(c && c.symbol);
      if (Array.isArray(st.ranges)) for (const r of st.ranges) syms.push(r && r.symbol);
      if (Array.isArray(st.rules)) for (const r of st.rules) syms.push(r && r.symbol);
      for (const s of syms) {
        if (!s) continue;
        for (const uri of [s.marker_icon, s.fill_pattern_tile, s.legend_icon]) {
          if (typeof uri === "string" && uri.startsWith("data:image/") && !imgCache.has(uri)) {
            imgCache.set(uri, null);
            imgPromises.push(loadDataImage(uri).then((im) => { imgCache.set(uri, im); }));
          }
        }
        if (Array.isArray(s.line_markers)) {
          for (const lm of s.line_markers) {
            const lmUri = lm && lm.icon;
            if (typeof lmUri === "string" && lmUri.startsWith("data:image/") && !imgCache.has(lmUri)) {
              imgCache.set(lmUri, null);
              imgPromises.push(loadDataImage(lmUri).then((im) => { imgCache.set(lmUri, im); }));
            }
          }
        }
      }
    }
    if (imgPromises.length) await Promise.all(imgPromises);

    ctx.save();
    ctx.beginPath();
    ctx.rect(mx, my, mw, mh);
    ctx.clip();

    // 1. Basemap tiles (only if currentBasemap !== "none")
    const bm = currentBasemap && currentBasemap !== "none" ? BASEMAPS[currentBasemap] : null;
    const hasBasemap = Boolean(bm && Array.isArray(bm.tiles) && bm.tiles.length);
    if (hasBasemap) {
      const swDeg = mercToLngLat(vMinMx, vMinMy);
      const neDeg = mercToLngLat(vMaxMx, vMaxMy);
      const plateZoom = Math.log2((mw / viewSpanX) * ((2 * EARTH_HALF) / 256));
      let tileZoom = Math.max(1, Math.min(18, Math.round(Number.isFinite(plateZoom) ? plateZoom : (zoom + 0.6))));
      const lngToTileX = (ln, nT) => Math.floor(((ln + 180) / 360) * nT);
      const latToTileY = (lt, nT) => {
        const r = (Math.max(-85.05, Math.min(85.05, lt)) * Math.PI) / 180;
        return Math.floor(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * nT);
      };
      let nTiles = Math.pow(2, tileZoom);
      let x0 = Math.max(0, lngToTileX(swDeg[0], nTiles));
      let x1 = Math.min(nTiles - 1, lngToTileX(neDeg[0], nTiles));
      let y0 = Math.max(0, latToTileY(neDeg[1], nTiles));
      let y1 = Math.min(nTiles - 1, latToTileY(swDeg[1], nTiles));
      let totalTiles = (x1 - x0 + 1) * (y1 - y0 + 1);
      while (totalTiles > 80 && tileZoom > 1) {
        tileZoom -= 1;
        nTiles = Math.pow(2, tileZoom);
        x0 = Math.max(0, lngToTileX(swDeg[0], nTiles));
        x1 = Math.min(nTiles - 1, lngToTileX(neDeg[0], nTiles));
        y0 = Math.max(0, latToTileY(neDeg[1], nTiles));
        y1 = Math.min(nTiles - 1, latToTileY(swDeg[1], nTiles));
        totalTiles = (x1 - x0 + 1) * (y1 - y0 + 1);
      }
      const tileXToMerc = (tx) => ((tx / nTiles) * 2 - 1) * EARTH_HALF;
      const tileYToMerc = (ty) => (1 - (ty / nTiles) * 2) * EARTH_HALF;

      if (totalTiles > 0 && totalTiles <= 80) {
        const tileUrlsList = [bm.tiles[0]];
        if (Array.isArray(bm.refTiles) && bm.refTiles.length) tileUrlsList.push(bm.refTiles[0]);
        for (const tpl of tileUrlsList) {
          const jobs = [];
          for (let ty = y0; ty <= y1; ty++) {
            for (let tx = x0; tx <= x1; tx++) {
              const url = tpl.replace("{z}", String(tileZoom)).replace("{x}", String(tx)).replace("{y}", String(ty));
              jobs.push(loadImageCors(url).then((img) => ({ img, tx, ty })));
            }
          }
          const loaded = await Promise.all(jobs);
          for (const t of loaded) {
            if (!t.img) continue;
            const tMinX = tileXToMerc(t.tx);
            const tMaxX = tileXToMerc(t.tx + 1);
            const tMaxY = tileYToMerc(t.ty);
            const tMinY = tileYToMerc(t.ty + 1);
            const dx = mx + ((tMinX - vMinMx) / (vMaxMx - vMinMx)) * mw;
            const dy = my + ((vMaxMy - tMaxY) / (vMaxMy - vMinMy)) * mh;
            const dw = ((tMaxX - tMinX) / (vMaxMx - vMinMx)) * mw;
            const dh = ((tMaxY - tMinY) / (vMaxMy - vMinMy)) * mh;
            ctx.drawImage(t.img, dx, dy, dw + 0.6, dh + 0.6);
          }
        }
      }
    }

    // 2. Layers bottom-to-top
    const orderedLayers = [...(config.layers || [])].reverse();
    const labelQueue = [];

    for (const layer of orderedLayers) {
      if (layer.visible === false) continue;
      const layerOp = typeof layer.opacity === "number" ? layer.opacity : 1.0;

      if (layer.mode === "wms" && layer.wms_url) {
        const sep = layer.wms_url.includes("?") ? "&" : "?";
        const wmsUrl =
          layer.wms_url + sep +
          "SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap" +
          "&LAYERS=" + encodeURIComponent(layer.wms_layer) +
          "&STYLES=&FORMAT=image/png&TRANSPARENT=true&SRS=EPSG:3857" +
          "&WIDTH=" + Math.round(mw) +
          "&HEIGHT=" + Math.round(mh) +
          "&BBOX=" + [vMinMx, vMinMy, vMaxMx, vMaxMy].join(",") +
          "&_v=" + syncVersion;
        const wmsImg = await loadImageCors(wmsUrl);
        if (wmsImg) {
          ctx.save();
          ctx.globalAlpha = layerOp;
          ctx.drawImage(wmsImg, mx, my, mw, mh);
          ctx.restore();
        }
        continue;
      }

      if (layer.mode === "image" && Array.isArray(layer.bounds) && layer.bounds.length === 4) {
        const b = layer.bounds.map(Number);
        if (b.every(Number.isFinite)) {
          const inlineImgs = window.__GEOSYNC_IMAGES__ || {};
          const imgSrc =
            window.location.protocol === "file:" && inlineImgs[layer.published_name]
              ? inlineImgs[layer.published_name]
              : (layer.data_url ? layer.data_url + (layer.data_url.includes("?") ? "&" : "?") + "_v=" + syncVersion : "");
          let rImg = imgSrc.startsWith("data:image/") ? await loadDataImage(imgSrc) : await loadImageCors(imgSrc);
          if (!rImg && inlineImgs[layer.published_name]) {
            rImg = await loadDataImage(inlineImgs[layer.published_name]);
          }
          if (rImg) {
            const tl = projectLngLat(b[0], b[3]);
            const br = projectLngLat(b[2], b[1]);
            ctx.save();
            ctx.globalAlpha = layerOp;
            ctx.drawImage(rImg, tl[0], tl[1], br[0] - tl[0], br[1] - tl[1]);
            ctx.restore();
          }
        }
        continue;
      }

      const gj = geojsonCache && geojsonCache.get(layer.published_name);
      if (!gj || !Array.isArray(gj.features)) continue;
      const st = layer.style || {};
      const selectedCats = activeFilters && activeFilters.get(layer.published_name);

      for (const feat of gj.features) {
        if (selectedCats && selectedCats.size > 0 && st.field) {
          const val = String((feat.properties && feat.properties[st.field]) ?? "");
          if (!selectedCats.has(val)) continue;
        }
        const geom = feat.geometry;
        if (!geom || !geom.coordinates) continue;
        const sym = resolveFeatureSymbol(layer, feat);
        const gType = String(geom.type || "").toLowerCase();

        if (gType === "point") {
          const pt = projectLngLat(geom.coordinates[0], geom.coordinates[1]);
          drawPointMarker(ctx, pt[0], pt[1], sym, layerOp, imgCache);
        } else if (gType === "multipoint") {
          for (const c of geom.coordinates) {
            const pt = projectLngLat(c[0], c[1]);
            drawPointMarker(ctx, pt[0], pt[1], sym, layerOp, imgCache);
          }
        } else if (gType === "linestring" || gType === "multilinestring") {
          const lines = gType === "linestring" ? [geom.coordinates] : geom.coordinates;
          if (sym.line_wave) {
            const wl = Math.max(10, Number(sym.wave_wavelength || 14) * 1.4);
            const amp = Math.max(1.8, Number(sym.wave_amplitude || 2.4) * 1.4);
            ctx.save();
            ctx.strokeStyle = hexToRgba(sym.stroke_color || "#0C64FF", Number(sym.stroke_opacity ?? 1.0) * layerOp);
            ctx.lineWidth = Math.max(1.3, Number(sym.stroke_width || 1.4) * 1.35);
            ctx.lineCap = "round";
            ctx.lineJoin = "round";
            for (const line of lines) {
              const pts = line.map((c) => projectLngLat(c[0], c[1]));
              if (pts.length < 2) continue;
              ctx.beginPath();
              ctx.moveTo(pts[0][0], pts[0][1]);
              let dist = 0;
              for (let i = 1; i < pts.length; i++) {
                const x0 = pts[i - 1][0], y0 = pts[i - 1][1];
                const x1 = pts[i][0], y1 = pts[i][1];
                const seg = Math.hypot(x1 - x0, y1 - y0);
                if (seg < 0.5) continue;
                const nx = -(y1 - y0) / seg, ny = (x1 - x0) / seg;
                const steps = Math.max(1, Math.ceil(seg / 3));
                for (let s = 1; s <= steps; s++) {
                  const t = s / steps;
                  const off = Math.sin(((dist + seg * t) / wl) * Math.PI * 2) * amp;
                  ctx.lineTo(x0 + (x1 - x0) * t + nx * off, y0 + (y1 - y0) * t + ny * off);
                }
                dist += seg;
              }
              ctx.stroke();
            }
            ctx.restore();
          } else {
            const passes = Array.isArray(sym.stroke_layers) && sym.stroke_layers.length
              ? sym.stroke_layers
              : (sym.has_stroke !== false ? [{ color: sym.stroke_color || "#1E3A8A", width: sym.stroke_width ?? 2.0, opacity: sym.stroke_opacity ?? 1.0, dash: sym.line_dash, cap: sym.line_cap, join: sym.line_join }] : []);
            for (const sl of passes) {
              const op = Number(sl.opacity ?? 1.0) * layerOp;
              if (op <= 0.001) continue;
              ctx.save();
              ctx.strokeStyle = hexToRgba(sl.color || "#1E3A8A", op);
              ctx.lineWidth = Math.max(0.8, Number(sl.width ?? 2.0) * 1.35);
              ctx.lineCap = sl.cap || "round";
              ctx.lineJoin = sl.join || "round";
              if (Array.isArray(sl.dash) && sl.dash.length >= 2) {
                ctx.setLineDash(sl.dash.map((v) => Math.max(3, v * 3.5)));
              }
              ctx.beginPath();
              for (const line of lines) {
                line.forEach((coord, i) => {
                  const p = projectLngLat(coord[0], coord[1]);
                  if (i === 0) ctx.moveTo(p[0], p[1]);
                  else ctx.lineTo(p[0], p[1]);
                });
              }
              ctx.stroke();
              ctx.restore();
            }
          }
          if (Array.isArray(sym.line_markers) && sym.line_markers.length > 0) {
            for (const line of lines) {
              const pts = line.map((c) => projectLngLat(c[0], c[1]));
              if (pts.length < 2) continue;
              for (const lm of sym.line_markers) {
                const spacing = Math.max(8, Number(lm.spacing || 12) * 1.4);
                const sz = Math.max(5, Number(lm.size || 8) * 1.4);
                const op = Number(lm.opacity ?? 1.0) * layerOp;
                const col = lm.stroke_color || lm.color || "#0F172A";
                const sw = Math.max(1.2, Number(lm.stroke_width || 1.2) * 1.35);
                const mImg = lm.icon ? imgCache.get(lm.icon) : null;
                const pr = Math.max(1, Number(lm.pixel_ratio || 2));
                const extraRot = (Number(lm.angle || 0) * Math.PI) / 180;
                let carry = spacing * 0.5;
                for (let i = 1; i < pts.length; i++) {
                  const x0 = pts[i - 1][0], y0 = pts[i - 1][1];
                  const x1 = pts[i][0], y1 = pts[i][1];
                  const dx = x1 - x0, dy = y1 - y0;
                  const segLen = Math.hypot(dx, dy);
                  if (segLen < 0.5) continue;
                  const ang = Math.atan2(dy, dx);
                  let d = carry;
                  while (d <= segLen) {
                    const t = d / segLen;
                    const px = x0 + dx * t, py = y0 + dy * t;
                    ctx.save();
                    ctx.globalAlpha = op;
                    ctx.translate(px, py);
                    if (lm.rotate !== false) ctx.rotate(ang);
                    if (mImg) {
                      const iw = (mImg.naturalWidth || mImg.width) / pr * 1.35;
                      const ih = (mImg.naturalHeight || mImg.height) / pr * 1.35;
                      ctx.drawImage(mImg, -iw / 2, -ih / 2, iw, ih);
                    } else {
                      if (extraRot) ctx.rotate(extraRot);
                      ctx.strokeStyle = col;
                      ctx.fillStyle = lm.color || col;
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
                    d += spacing;
                  }
                  carry = d - segLen;
                }
              }
            }
          }
        } else if (gType === "polygon" || gType === "multipolygon") {
          const polys = gType === "polygon" ? [geom.coordinates] : geom.coordinates;
          ctx.save();
          ctx.beginPath();
          for (const poly of polys) {
            for (const ring of poly) {
              ring.forEach((coord, i) => {
                const p = projectLngLat(coord[0], coord[1]);
                if (i === 0) ctx.moveTo(p[0], p[1]);
                else ctx.lineTo(p[0], p[1]);
              });
              ctx.closePath();
            }
          }
          const hasFill = sym.has_fill !== false && Number(sym.fill_opacity ?? 0.78) > 0.001;
          if (hasFill) {
            ctx.fillStyle = hexToRgba(sym.fill_color || "#3B82F6", Number(sym.fill_opacity ?? 0.78) * layerOp);
            ctx.fill("evenodd");
          }
          if (typeof sym.fill_pattern_tile === "string" && imgCache.has(sym.fill_pattern_tile) && imgCache.get(sym.fill_pattern_tile)) {
            const pat = ctx.createPattern(imgCache.get(sym.fill_pattern_tile), "repeat");
            if (pat) {
              ctx.globalAlpha = Number(sym.pattern_opacity ?? 1.0) * layerOp;
              ctx.fillStyle = pat;
              ctx.fill("evenodd");
              ctx.globalAlpha = 1.0;
            }
          } else if (sym.fill_pattern) {
            const hCv = buildHatchTileCanvas(sym);
            if (hCv) {
              const pat = ctx.createPattern(hCv, "repeat");
              if (pat) {
                ctx.globalAlpha = Number(sym.pattern_opacity ?? 1.0) * layerOp;
                ctx.fillStyle = pat;
                ctx.fill("evenodd");
                ctx.globalAlpha = 1.0;
              }
            }
          }
          const hasStroke = sym.has_stroke !== false && Number(sym.stroke_opacity ?? 1.0) > 0.001 && Number(sym.stroke_width ?? 1.5) > 0;
          if (hasStroke) {
            const passes = Array.isArray(sym.stroke_layers) && sym.stroke_layers.length
              ? sym.stroke_layers
              : [{ color: sym.stroke_color || "#0F172A", width: sym.stroke_width ?? 1.5, opacity: sym.stroke_opacity ?? 1.0, dash: sym.line_dash, cap: sym.line_cap, join: sym.line_join }];
            for (const sl of passes) {
              ctx.strokeStyle = hexToRgba(sl.color || "#0F172A", Number(sl.opacity ?? 1.0) * layerOp);
              ctx.lineWidth = Math.max(0.7, Number(sl.width ?? 1.5) * 1.3);
              ctx.lineCap = sl.cap || "round";
              ctx.lineJoin = sl.join || "round";
              if (Array.isArray(sl.dash) && sl.dash.length >= 2) {
                ctx.setLineDash(sl.dash.map((v) => Math.max(3, v * 3.5)));
              } else {
                ctx.setLineDash([]);
              }
              ctx.stroke();
            }
          }
          if (Array.isArray(sym.line_markers) && sym.line_markers.length > 0) {
            for (const poly of polys) {
              for (const ring of poly) {
                const pts = ring.map((c) => projectLngLat(c[0], c[1]));
                if (pts.length < 2) continue;
                for (const lm of sym.line_markers) {
                  const spacing = Math.max(8, Number(lm.spacing || 12) * 1.4);
                  const sz = Math.max(5, Number(lm.size || 8) * 1.4);
                  const op = Number(lm.opacity ?? 1.0) * layerOp;
                  const col = lm.stroke_color || lm.color || "#0F172A";
                  const sw = Math.max(1.2, Number(lm.stroke_width || 1.2) * 1.35);
                  const mImg = lm.icon ? imgCache.get(lm.icon) : null;
                  const pr = Math.max(1, Number(lm.pixel_ratio || 2));
                  const extraRot = (Number(lm.angle || 0) * Math.PI) / 180;
                  let carry = spacing * 0.5;
                  for (let i = 1; i < pts.length; i++) {
                    const x0 = pts[i - 1][0], y0 = pts[i - 1][1];
                    const x1 = pts[i][0], y1 = pts[i][1];
                    const dx = x1 - x0, dy = y1 - y0;
                    const segLen = Math.hypot(dx, dy);
                    if (segLen < 0.5) continue;
                    const ang = Math.atan2(dy, dx);
                    let d = carry;
                    while (d <= segLen) {
                      const t = d / segLen;
                      ctx.save();
                      ctx.globalAlpha = op;
                      ctx.translate(x0 + dx * t, y0 + dy * t);
                      if (lm.rotate !== false) ctx.rotate(ang);
                      if (mImg) {
                        const iw = (mImg.naturalWidth || mImg.width) / pr * 1.35;
                        const ih = (mImg.naturalHeight || mImg.height) / pr * 1.35;
                        ctx.drawImage(mImg, -iw / 2, -ih / 2, iw, ih);
                      } else {
                        if (extraRot) ctx.rotate(extraRot);
                        ctx.strokeStyle = col;
                        ctx.fillStyle = lm.color || col;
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
                      d += spacing;
                    }
                    carry = d - segLen;
                  }
                }
              }
            }
          }
          ctx.restore();
        }

        if (st.labels && st.labels.enabled && st.labels.field && feat.properties) {
          const rawLbl = feat.properties[st.labels.field];
          if (rawLbl !== null && rawLbl !== undefined && String(rawLbl).trim() !== "") {
            const anchorLL = geomLabelAnchorLngLat(geom);
            if (anchorLL) {
              const anchorPx = projectLngLat(anchorLL[0], anchorLL[1]);
              labelQueue.push({
                text: String(rawLbl).trim(),
                x: anchorPx[0],
                y: anchorPx[1],
                size: Math.max(20, Math.min(38, Math.round(Number(st.labels.size || 12) * 1.85))),
                color: st.labels.color || "#111827",
                bold: st.labels.bold !== false,
                italic: Boolean(st.labels.italic),
                halo: st.labels.halo_color || "#FFFFFF",
                haloWidth: typeof st.labels.halo_width === "number" ? st.labels.halo_width : 1.5,
                isPoint: gType.includes("point")
              });
            }
          }
        }
      }
    }

    // 3. Draw collision-checked labels with serif typography & halo
    const placedBoxes = [];
    for (const lbl of labelQueue) {
      const stylePrefix = (lbl.italic ? "italic " : "") + (lbl.bold !== false ? "bold " : "");
      ctx.font = stylePrefix + lbl.size + "px " + CART_FONT;
      const tw = ctx.measureText(lbl.text).width;
      const th = lbl.size * 1.15;
      const lx = lbl.x;
      const ly = lbl.isPoint ? lbl.y - 14 : lbl.y;
      const box = [lx - tw * 0.5 - 4, ly - th * 0.5 - 3, lx + tw * 0.5 + 4, ly + th * 0.5 + 3];
      if (box[0] < mx + 8 || box[2] > mx + mw - 8 || box[1] < my + 8 || box[3] > my + mh - 8) continue;
      if (placedBoxes.some((b) => !(box[2] < b[0] || box[0] > b[2] || box[3] < b[1] || box[1] > b[3]))) {
        continue;
      }
      placedBoxes.push(box);
      ctx.save();
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.lineJoin = "round";
      if (lbl.haloWidth > 0) {
        ctx.strokeStyle = lbl.halo;
        ctx.lineWidth = Math.max(3.2, lbl.haloWidth * 3.2);
        ctx.strokeText(lbl.text, lx, ly);
      }
      ctx.fillStyle = lbl.color;
      ctx.fillText(lbl.text, lx, ly);
      ctx.restore();
    }

    ctx.restore(); // end map clip

    // 4. Atlas-grade diptych cartographic plate dressing
    if (isLayout) {
      ctx.save();

      // Outer double institutional cartographic frame
      ctx.strokeStyle = "#0F172A";
      ctx.lineWidth = 2.6;
      ctx.strokeRect(28, 28, 2424, 1698);
      ctx.strokeStyle = "#94A3B8";
      ctx.lineWidth = 1.0;
      ctx.strokeRect(38, 38, 2404, 1678);

      // Zone 1: Institutional Top Title Banner (x = 38..2442, y = 38..152)
      ctx.fillStyle = "#F8FAFC";
      ctx.fillRect(39, 39, 2402, 113);
      ctx.beginPath();
      ctx.strokeStyle = "#1E293B";
      ctx.lineWidth = 1.8;
      ctx.moveTo(38, 152); ctx.lineTo(2442, 152);
      ctx.stroke();

      const mapTitle = (config.title || "Carte Interactive").trim();
      if (mapTitle) {
        ctx.save();
        let titlePx = 68;
        ctx.font = "bold " + titlePx + "px " + CART_FONT;
        while (titlePx > 34 && ctx.measureText(mapTitle).width > 2300) {
          titlePx -= 2;
          ctx.font = "bold " + titlePx + "px " + CART_FONT;
        }
        const titleW = Math.min(ctx.measureText(mapTitle).width, 2300);
        const tx = 1240;
        const ty = 93;
        ctx.fillStyle = "#0F172A";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(mapTitle, tx, ty, 2300);
        ctx.beginPath();
        ctx.strokeStyle = "#0F172A";
        ctx.lineWidth = 3.0;
        ctx.moveTo(tx - titleW * 0.5, 132);
        ctx.lineTo(tx + titleW * 0.5, 132);
        ctx.stroke();
        ctx.restore();
      }

      // Zone 2A: Pure Map Frame (mx=158, my=232, mw=1480, mh=1392) + 4-sided Coordinates (4 ticks per axis)
      ctx.strokeStyle = "#0F172A";
      ctx.lineWidth = 2.6;
      ctx.strokeRect(mx, my, mw, mh);

      const xTicks = 4;
      const yTicks = 4;
      ctx.fillStyle = "#111827";
      ctx.font = "bold 44px " + CART_FONT;
      ctx.lineWidth = 2.6;

      for (let i = 0; i < xTicks; i++) {
        const frac = (i + 0.5) / xTicks;
        const px = mx + mw * frac;
        const mercX = vMinMx + (vMaxMx - vMinMx) * frac;
        const deg = mercToLngLat(mercX, centerMy)[0];
        const txt = formatCoordLabel(deg, true);
        // Top tick & label
        ctx.beginPath(); ctx.moveTo(px, my); ctx.lineTo(px, my - 14); ctx.stroke();
        ctx.textAlign = "center"; ctx.textBaseline = "bottom";
        ctx.fillText(txt, px, my - 20);
        // Bottom tick & label
        ctx.beginPath(); ctx.moveTo(px, my + mh); ctx.lineTo(px, my + mh + 14); ctx.stroke();
        ctx.textAlign = "center"; ctx.textBaseline = "top";
        ctx.fillText(txt, px, my + mh + 20);
      }

      for (let j = 0; j < yTicks; j++) {
        const frac = (j + 0.5) / yTicks;
        const py = my + mh * frac;
        const mercY = vMaxMy - (vMaxMy - vMinMy) * frac;
        const deg = mercToLngLat(centerMx, mercY)[1];
        const txt = formatCoordLabel(deg, false);
        // Left tick & rotated label
        ctx.beginPath(); ctx.moveTo(mx, py); ctx.lineTo(mx - 14, py); ctx.stroke();
        ctx.save();
        ctx.translate(mx - 22, py);
        ctx.rotate(-Math.PI / 2);
        ctx.textAlign = "center"; ctx.textBaseline = "bottom";
        ctx.fillText(txt, 0, 0);
        ctx.restore();
        // Right tick & rotated label (clean 48px gutter before right column at x=1752)
        ctx.beginPath(); ctx.moveTo(mx + mw, py); ctx.lineTo(mx + mw + 14, py); ctx.stroke();
        ctx.save();
        ctx.translate(mx + mw + 22, py);
        ctx.rotate(-Math.PI / 2);
        ctx.textAlign = "center"; ctx.textBaseline = "top";
        ctx.fillText(txt, 0, 0);
        ctx.restore();
      }

      // Zone 2B: Framed Right Cartographic Column aligned strictly to map (1752, 232, 664, 1392)
      // Compartment 1 — Orientation (y = 232..412)
      ctx.fillStyle = "#F8FAFC";
      ctx.fillRect(1752, 232, 664, 180);
      drawNorthArrow(ctx, 2084, 332);
      ctx.beginPath();
      ctx.strokeStyle = "#CBD5E1";
      ctx.lineWidth = 1.6;
      ctx.moveTo(1752, 412); ctx.lineTo(2416, 412);
      ctx.stroke();

      // Compartment 2 — Enlarged Dedicated Legend (y = 412..1300)
      ctx.fillStyle = "#FFFFFF";
      ctx.fillRect(1752, 412, 664, 888);
      const blocks = buildLegendEntries(config.layers || []);
      if (blocks.length > 0) {
        ctx.save();
        ctx.beginPath();
        ctx.rect(1756, 416, 656, 880);
        ctx.clip();

        ctx.fillStyle = "#0F172A";
        ctx.font = "bold 56px " + CART_FONT;
        ctx.textAlign = "left";
        ctx.textBaseline = "top";
        ctx.fillText("Légende", 1784, 424);

        ctx.beginPath();
        ctx.strokeStyle = "#CBD5E1";
        ctx.lineWidth = 1.8;
        ctx.moveTo(1784, 492); ctx.lineTo(2384, 492);
        ctx.stroke();

        const startY = 510;
        const maxLegY = 1288;
        const availH = maxLegY - startY;
        const baseSwatchW = 78;
        const calcBlockPointScale = (b, swW) => {
          if (!b.gType.includes("point") || !b.maxPointRadius) return 1.0;
          const naturalMaxR = b.maxPointRadius * 1.45;
          const capR = Math.min(swW * 0.44, 34);
          return naturalMaxR > capR ? (capR / naturalMaxR) : 1.0;
        };
        let neededH = 0;
        blocks.forEach((b, idx) => {
          const ptSc = calcBlockPointScale(b, baseSwatchW);
          const headH = b.heading ? 44 : 0;
          const rowsH = b.rows.reduce((acc, r) => {
            if (r.isGradient) return acc + 106;
            if (b.gType.includes("point")) {
              const rawR = Math.max(3.5, Number((r.sym && r.sym.radius) || 6));
              const dR = Math.max(5.5, Math.min(34, rawR * 1.45 * ptSc));
              return acc + Math.max(62, Math.ceil(dR * 2 + 12));
            }
            return acc + 62;
          }, 0);
          neededH += 64 + headH + rowsH + (idx < blocks.length - 1 ? 38 : 0);
        });
        const k = neededH > availH
          ? Math.max(0.46, (availH - 12) / neededH)
          : (neededH < availH * 0.68 ? Math.min(1.16, (availH * 0.74) / Math.max(1, neededH)) : 1.0);

        const grpFont = Math.round(46 * Math.min(1.12, k));
        const headFont = Math.round(32 * Math.min(1.08, k));
        const rowFont = Math.round(40 * Math.min(1.12, k));
        const grpStep = Math.round(64 * k);
        const headStep = Math.round(44 * k);
        const rowStep = Math.round(62 * k);
        const grpGap = Math.round(38 * k);
        const swatchW = Math.round(baseSwatchW * Math.max(0.78, Math.min(1.12, k)));
        const swatchH = Math.round(42 * Math.max(0.78, Math.min(1.12, k)));
        const titleX = 1784;
        const swatchX = titleX + 26;
        const textX = swatchX + swatchW + 20;
        const maxTitleW = 2384 - titleX;
        const maxRowTextW = 2384 - textX;

        let curY = startY;
        let omittedCount = 0;
        let overflowed = false;

        for (let bIdx = 0; bIdx < blocks.length; bIdx++) {
          const b = blocks[bIdx];
          if (overflowed) {
            omittedCount += b.rows.length;
            continue;
          }
          if (curY + grpStep + rowStep > maxLegY) {
            overflowed = true;
            omittedCount += b.rows.length;
            continue;
          }
          // Bold un-indented layer title
          ctx.fillStyle = "#0F172A";
          ctx.font = "bold " + grpFont + "px " + CART_FONT;
          ctx.textAlign = "left";
          ctx.textBaseline = "top";
          let gTitle = String(b.title || "");
          while (gTitle.length > 4 && ctx.measureText(gTitle).width > maxTitleW) {
            gTitle = gTitle.slice(0, -2) + "…";
          }
          ctx.fillText(gTitle, titleX, curY);
          curY += grpStep;

          if (b.heading) {
            ctx.fillStyle = "#475569";
            ctx.font = "italic " + headFont + "px " + CART_FONT;
            ctx.textAlign = "left";
            ctx.textBaseline = "top";
            ctx.fillText(String(b.heading), swatchX, curY);
            curY += headStep;
          }

          const ptScale = calcBlockPointScale(b, swatchW);

          // Indented symbology rows underneath
          for (let rIdx = 0; rIdx < b.rows.length; rIdx++) {
            const row = b.rows[rIdx];
            let drawR = null;
            if (!row.isGradient && b.gType.includes("point")) {
              const rawR = Math.max(3.5, Number((row.sym && row.sym.radius) || 6));
              drawR = Math.max(4.5, Math.min(34, rawR * 1.45 * ptScale * Math.min(1.0, k)));
            }
            const thisStep = row.isGradient
              ? Math.round(106 * k)
              : (drawR !== null ? Math.max(rowStep, Math.ceil(drawR * 2 + Math.round(10 * k))) : rowStep);
            if (curY + thisStep > maxLegY) {
              overflowed = true;
              omittedCount += (b.rows.length - rIdx);
              break;
            }
            if (row.isGradient && Array.isArray(row.gradient) && row.gradient.length >= 2) {
              const barW = Math.min(550, 2384 - swatchX);
              const barH = Math.round(38 * Math.max(0.78, Math.min(1.12, k)));
              const barY = curY + 4;
              const grad = ctx.createLinearGradient(swatchX, 0, swatchX + barW, 0);
              const nSt = row.gradient.length;
              row.gradient.forEach((colHex, gIdx) => {
                grad.addColorStop(nSt > 1 ? gIdx / (nSt - 1) : 0, String(colHex || "#64748B"));
              });
              ctx.save();
              ctx.fillStyle = grad;
              ctx.fillRect(swatchX, barY, barW, barH);
              ctx.strokeStyle = "#334155";
              ctx.lineWidth = 1.4;
              ctx.strokeRect(swatchX, barY, barW, barH);
              ctx.fillStyle = "#1E293B";
              ctx.font = "bold " + Math.max(30, Math.round(rowFont * 0.88)) + "px " + CART_FONT;
              ctx.textBaseline = "top";
              ctx.textAlign = "left";
              ctx.fillText(String(row.minLabel || ""), swatchX, barY + barH + 8);
              ctx.textAlign = "right";
              ctx.fillText(String(row.maxLabel || ""), swatchX + barW, barY + barH + 8);
              ctx.restore();
              curY += thisStep;
              continue;
            }
            const swDrawH = drawR !== null ? thisStep : swatchH;
            const sy = drawR !== null ? curY : (curY + Math.round((thisStep - swatchH) / 2));
            drawLegendSwatch(ctx, swatchX, sy, swatchW, swDrawH, row.sym, b.gType, imgCache, drawR !== null ? { drawR } : null);
            ctx.fillStyle = "#1E293B";
            ctx.font = rowFont + "px " + CART_FONT;
            ctx.textAlign = "left";
            ctx.textBaseline = "middle";
            let lbl = String(row.label || "");
            while (lbl.length > 4 && ctx.measureText(lbl).width > maxRowTextW) {
              lbl = lbl.slice(0, -2) + "…";
            }
            ctx.fillText(lbl, textX, curY + thisStep * 0.5);
            curY += thisStep;
          }
          if (!overflowed && bIdx < blocks.length - 1) {
            const sepY = Math.round(curY + grpGap * 0.5);
            ctx.beginPath();
            ctx.strokeStyle = "#F1F5F9";
            ctx.lineWidth = 1.2;
            ctx.moveTo(1784, sepY); ctx.lineTo(2384, sepY);
            ctx.stroke();
            curY += grpGap;
          }
        }

        if (overflowed && omittedCount > 0) {
          ctx.fillStyle = "#475569";
          ctx.font = "italic " + Math.max(24, rowFont - 4) + "px " + CART_FONT;
          ctx.textAlign = "left";
          ctx.textBaseline = "top";
          ctx.fillText("+ " + omittedCount + " autres…", swatchX, Math.min(curY + 4, maxLegY - 28));
        }
        ctx.restore();
      }

      // Compartment 3 — Scale Bar & Metadata Cartouche (y = 1300..1624)
      ctx.fillStyle = "#F8FAFC";
      ctx.fillRect(1752, 1300, 664, 324);
      ctx.beginPath();
      ctx.strokeStyle = "#1E293B";
      ctx.lineWidth = 1.8;
      ctx.moveTo(1752, 1300); ctx.lineTo(2416, 1300);
      ctx.stroke();

      const centerLatRad = (mercToLngLat(centerMx, centerMy)[1] * Math.PI) / 180;
      const metersPerPx = (1 / scale) * Math.cos(centerLatRad);
      drawScaleBar(ctx, 2084, 1338, metersPerPx, 480);

      ctx.beginPath();
      ctx.strokeStyle = "#CBD5E1";
      ctx.lineWidth = 1.2;
      ctx.moveTo(1788, 1438); ctx.lineTo(2380, 1438);
      ctx.stroke();

      const authorRaw = (config.author || "").trim();
      const projTxt = "Projection : " + ((config.project_crs || "").trim() || "WGS 84 / EPSG:3857");

      ctx.save();
      let projPx = 40;
      ctx.font = "bold " + projPx + "px " + CART_FONT;
      while (projPx > 24 && ctx.measureText(projTxt).width > 604) {
        projPx -= 1;
        ctx.font = "bold " + projPx + "px " + CART_FONT;
      }
      ctx.fillStyle = "#1E293B";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(projTxt, 2084, authorRaw ? 1492 : 1532, 604);
      ctx.restore();

      if (authorRaw) {
        ctx.save();
        let authPx = 46;
        ctx.font = "bold " + authPx + "px " + CART_FONT;
        while (authPx > 26 && ctx.measureText(authorRaw).width > 604) {
          authPx -= 1;
          ctx.font = "bold " + authPx + "px " + CART_FONT;
        }
        ctx.fillStyle = "#0F172A";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(authorRaw, 2084, 1568, 604);
        ctx.restore();
      }

      // Outer crisp frame of Right Column drawn LAST for razor-sharp corners
      ctx.strokeStyle = "#0F172A";
      ctx.lineWidth = 2.6;
      ctx.strokeRect(1752, 232, 664, 1392);

      ctx.restore();
    }

    const dataUrl = canvas.toDataURL("image/png");
    window.__GEOSYNC_LAST_EXPORT_DATA_URL__ = dataUrl;
    const dlName = slug + (isLayout ? "_mise_en_page.png" : "_capture.png");
    const a = document.createElement("a");
    a.href = dataUrl;
    a.download = dlName;
    a.click();
    return { ok: true, mode: mode, dataUrl: dataUrl, fileName: dlName };
  }

  window.__GEOSYNC_EXPORT_LAYOUT__ = exportCartographicPng;
})();
"""
