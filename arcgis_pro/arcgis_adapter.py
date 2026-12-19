"""ArcGIS Pro (ArcPy / CIM v3) adapter for GeoSync Studio.

Translates ArcGIS Pro map layers, CIM renderers, symbols, labels, and vector/raster
datasets into framework-agnostic models consumed by ``geosync_core`` — while keeping
all CIM color, symbol, label, and SLD helpers pure-Python so they can be tested
independently of ArcPy.
"""

from __future__ import annotations

import colorsys
import gc
import html
import json
import logging
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Callable
import struct
import zlib

from geosync_core.models import LayerSpec, WebGISLayerConfig
from geosync_core.postgis_inspector import sanitize_identifier

_logger = logging.getLogger(__name__)

CF_SAFE_ASSET_BYTES = 22 * 1024 * 1024

_BASE_DEFAULT_FILL = "#3B82F6"
_BASE_DEFAULT_STROKE = "#0F172A"

_MARKER_SHAPE_MAP = {
    "circle": "circle",
    "esriSMSCircle": "circle",
    "square": "square",
    "esriSMSSquare": "square",
    "diamond": "diamond",
    "esriSMSDiamond": "diamond",
    "cross": "cross",
    "esriSMSCross": "cross",
    "x": "x",
    "esriSMSX": "x",
    "triangle": "triangle",
    "star": "star",
}


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    ri = int(round(_clamp(r, 0, 255)))
    gi = int(round(_clamp(g, 0, 255)))
    bi = int(round(_clamp(b, 0, 255)))
    return f"#{ri:02X}{gi:02X}{bi:02X}"


def cim_color_to_hex_opacity(color_obj: Any) -> tuple[str, float]:
    """Convert an ArcGIS CIM color object (RGB/Gray/HSV/CMYK/LAB) or value list to (#RRGGBB, alpha 0..1)."""
    if color_obj is None:
        return _BASE_DEFAULT_FILL, 1.0

    if isinstance(color_obj, str):
        cleaned = color_obj.strip()
        if re.fullmatch(r"#[0-9a-fA-F]{6}", cleaned):
            return cleaned.upper(), 1.0
        return _BASE_DEFAULT_FILL, 1.0

    cls_name = type(color_obj).__name__
    values = color_obj if isinstance(color_obj, (list, tuple)) else getattr(color_obj, "values", None)
    if not isinstance(values, (list, tuple)) or not values:
        return _BASE_DEFAULT_FILL, 1.0

    nums = [float(v) for v in values]

    if "LAB" in cls_name or "Lab" in cls_name:
        l_val = nums[0] if len(nums) > 0 else 50.0
        a_val = nums[1] if len(nums) > 1 else 0.0
        b_val = nums[2] if len(nums) > 2 else 0.0
        alpha = _clamp(nums[3] / 100.0 if len(nums) > 3 else 1.0, 0.0, 1.0)
        fy = (l_val + 16.0) / 116.0
        fx = a_val / 500.0 + fy
        fz = fy - b_val / 200.0
        delta = 6.0 / 29.0

        def _f_inv(t: float) -> float:
            return t**3 if t > delta else 3.0 * (delta**2) * (t - 4.0 / 29.0)

        x = 0.95047 * _f_inv(fx)
        y = 1.00000 * _f_inv(fy)
        z = 1.08883 * _f_inv(fz)

        def _lin_to_srgb(u: float) -> float:
            u_c = _clamp(u, 0.0, 1.0)
            return 12.92 * u_c if u_c <= 0.0031308 else 1.055 * (u_c ** (1.0 / 2.4)) - 0.055

        r_srgb = _lin_to_srgb(3.2404542 * x - 1.5371385 * y - 0.4985314 * z)
        g_srgb = _lin_to_srgb(-0.9692660 * x + 1.8760108 * y + 0.0415560 * z)
        b_srgb = _lin_to_srgb(0.0556434 * x - 0.2040259 * y + 1.0572252 * z)
        return _rgb_to_hex(r_srgb * 255.0, g_srgb * 255.0, b_srgb * 255.0), alpha

    if "Gray" in cls_name or len(nums) == 2:
        gray = _clamp(nums[0], 0, 255)
        alpha = _clamp(nums[1] / 100.0 if len(nums) > 1 else 1.0, 0.0, 1.0)
        return _rgb_to_hex(gray, gray, gray), alpha

    if "HSV" in cls_name:
        raw_h = nums[0]
        h = 0.0 if raw_h < 0 else (raw_h % 360.0) / 360.0
        s = 0.0 if raw_h < 0 else _clamp((nums[1] if len(nums) > 1 else 100.0) / 100.0, 0.0, 1.0)
        v = _clamp((nums[2] if len(nums) > 2 else 100.0) / 100.0, 0.0, 1.0)
        alpha = _clamp(nums[3] / 100.0 if len(nums) > 3 else 1.0, 0.0, 1.0)
        r, g, b = colorsys.hsv_to_rgb(h, s, v)
        return _rgb_to_hex(r * 255.0, g * 255.0, b * 255.0), alpha

    if "CMYK" in cls_name or len(nums) >= 5:
        c = _clamp(nums[0] / 100.0, 0.0, 1.0)
        m = _clamp((nums[1] if len(nums) > 1 else 0.0) / 100.0, 0.0, 1.0)
        y = _clamp((nums[2] if len(nums) > 2 else 0.0) / 100.0, 0.0, 1.0)
        k = _clamp((nums[3] if len(nums) > 3 else 0.0) / 100.0, 0.0, 1.0)
        alpha = _clamp(nums[4] / 100.0 if len(nums) > 4 else 1.0, 0.0, 1.0)
        r = 255.0 * (1.0 - c) * (1.0 - k)
        g = 255.0 * (1.0 - m) * (1.0 - k)
        b = 255.0 * (1.0 - y) * (1.0 - k)
        return _rgb_to_hex(r, g, b), alpha

    # Default: CIMRGBColor [R, G, B, Alpha_0_100]
    r = nums[0] if len(nums) > 0 else 59.0
    g = nums[1] if len(nums) > 1 else 130.0
    b = nums[2] if len(nums) > 2 else 246.0
    alpha = _clamp(nums[3] / 100.0 if len(nums) > 3 else 1.0, 0.0, 1.0)
    return _rgb_to_hex(r, g, b), alpha


def _hex_opacity_to_rgba(hex_color: str, opacity: float = 1.0) -> tuple[int, int, int, int]:
    cleaned = hex_color.lstrip("#")
    if len(cleaned) != 6:
        return 59, 130, 246, int(round(_clamp(opacity, 0.0, 1.0) * 255))
    r = int(cleaned[0:2], 16)
    g = int(cleaned[2:4], 16)
    b = int(cleaned[4:6], 16)
    a = int(round(_clamp(opacity, 0.0, 1.0) * 255))
    return r, g, b, a


def _extract_dash_template(symbol_layer: Any) -> list[float] | None:
    effects = getattr(symbol_layer, "effects", None) or []
    for eff in effects:
        if "Dash" in type(eff).__name__:
            tmpl = getattr(eff, "dashTemplate", None) or []
            vals = [max(0.5, float(v)) for v in tmpl if float(v) > 0]
            if vals:
                return vals if len(vals) >= 2 else [vals[0], vals[0]]
    return None


def _hatch_pattern_name(angle: float) -> str:
    norm = abs(angle) % 180.0
    if norm < 15.0 or norm > 165.0:
        return "horizontal"
    if 75.0 <= norm <= 105.0:
        return "vertical"
    return "b_diagonal" if (angle % 180.0) < 90.0 else "f_diagonal"


def _unwrap_symbol(sym_ref_or_sym: Any) -> Any:
    if sym_ref_or_sym is None:
        return None
    # Only unwrap CIMSymbolReference wrappers, never unwrap CIMTextSymbol.symbol (which holds its fill).
    if hasattr(sym_ref_or_sym, "symbolLayers") or hasattr(sym_ref_or_sym, "fontFamilyName"):
        return sym_ref_or_sym
    inner = getattr(sym_ref_or_sym, "symbol", None)
    return inner if inner is not None else sym_ref_or_sym


def extract_cim_symbol_dict(cim_sym: Any, geom_kind: str = "polygon") -> dict[str, Any]:
    """Translate a CIMPolygonSymbol / CIMLineSymbol / CIMPointSymbol into a geosync symbol dict."""
    sym = _unwrap_symbol(cim_sym)
    g_raw = (geom_kind or "polygon").lower()
    if sym is None:
        if "line" in g_raw:
            return {"stroke_color": "#1E3A8A", "stroke_width": 2.0, "stroke_opacity": 1.0}
        if "point" in g_raw:
            return {
                "marker_shape": "circle",
                "radius": 6.0,
                "fill_color": _BASE_DEFAULT_FILL,
                "fill_opacity": 1.0,
                "stroke_color": "#FFFFFF",
                "stroke_width": 1.5,
                "stroke_opacity": 1.0,
            }
        return {
            "has_fill": True,
            "fill_color": _BASE_DEFAULT_FILL,
            "fill_opacity": 0.72,
            "has_stroke": True,
            "stroke_color": _BASE_DEFAULT_STROKE,
            "stroke_width": 1.5,
            "stroke_opacity": 1.0,
        }

    sym_layers = list(getattr(sym, "symbolLayers", None) or [])
    fill_color = _BASE_DEFAULT_FILL
    fill_opacity = 0.0
    has_fill = False
    fill_pattern = ""
    pattern_color = ""
    pattern_angle = 45.0
    pattern_spacing = 8.0
    pattern_width = 1.2

    stroke_layers: list[dict[str, Any]] = []
    line_markers: list[dict[str, Any]] = []
    marker_shape = "circle"
    marker_radius = 6.0
    marker_fill = _BASE_DEFAULT_FILL
    marker_fill_op = 1.0
    marker_stroke = "#FFFFFF"
    marker_stroke_w = 1.2
    marker_stroke_op = 1.0
    found_marker = False

    # CIM symbolLayers are ordered top-to-bottom visually; reverse so base draws first.
    for sl in reversed(sym_layers):
        if not getattr(sl, "enable", True):
            continue
        sl_type = type(sl).__name__

        if "SolidFill" in sl_type:
            col, op = cim_color_to_hex_opacity(getattr(sl, "color", None))
            if op > 0.001:
                fill_color = col
                fill_opacity = op
                has_fill = True

        elif "HatchFill" in sl_type:
            rot = float(getattr(sl, "rotation", 45.0) or 45.0)
            sep = float(getattr(sl, "separation", 8.0) or 8.0)
            line_sym = getattr(sl, "lineSymbol", None)
            line_info = extract_cim_symbol_dict(line_sym, "line") if line_sym else {}
            fill_pattern = _hatch_pattern_name(rot)
            pattern_color = line_info.get("stroke_color", _BASE_DEFAULT_STROKE)
            pattern_angle = rot
            pattern_spacing = sep
            pattern_width = float(line_info.get("stroke_width", 1.2))
            has_fill = True
            if fill_opacity <= 0.0:
                fill_opacity = 0.0

        elif "Stroke" in sl_type:
            w = float(getattr(sl, "width", 1.0) or 0.0)
            col, op = cim_color_to_hex_opacity(getattr(sl, "color", None))
            if w > 0.0 and op > 0.001:
                # ArcGIS Pro width is in points (~1.33px)
                px_w = round(max(0.6, w * 1.25), 2)
                dash = _extract_dash_template(sl)
                cap_raw = str(getattr(sl, "capStyle", "round") or "round").lower()
                join_raw = str(getattr(sl, "joinStyle", "round") or "round").lower()
                stroke_layers.append(
                    {
                        "color": col,
                        "width": px_w,
                        "opacity": op,
                        "dash": dash,
                        "cap": cap_raw if cap_raw in ("butt", "round", "square") else "round",
                        "join": join_raw if join_raw in ("bevel", "round", "miter") else "round",
                    }
                )

        elif "Marker" in sl_type:
            found_marker = True
            pt_size = float(getattr(sl, "size", 8.0) or 8.0)
            marker_radius = round(max(3.5, min(22.0, pt_size * 0.65)), 2)
            local_shape = "circle"
            local_fill = _BASE_DEFAULT_FILL
            local_fill_op = 1.0
            local_stroke = "#FFFFFF"
            local_stroke_w = 1.2
            local_stroke_op = 1.0
            # Inspect nested markerGraphics if VectorMarker
            mg_list = getattr(sl, "markerGraphics", None) or []
            if mg_list and getattr(mg_list[0], "symbol", None) is not None:
                sub = extract_cim_symbol_dict(mg_list[0].symbol, "polygon")
                if sub.get("has_fill"):
                    local_fill = sub.get("fill_color", _BASE_DEFAULT_FILL)
                    local_fill_op = float(sub.get("fill_opacity", 1.0))
                if sub.get("has_stroke"):
                    local_stroke = sub.get("stroke_color", "#FFFFFF")
                    local_stroke_w = float(sub.get("stroke_width", 1.2))
                    local_stroke_op = float(sub.get("stroke_opacity", 1.0))
                geom_obj = getattr(mg_list[0], "geometry", None)
                if geom_obj is not None and len(getattr(geom_obj, "paths", None) or []) > 0:
                    paths = geom_obj.paths
                    if len(paths) == 1 and len(paths[0]) == 2:
                        local_shape = "line"
                    else:
                        local_shape = "cross"
                elif geom_obj is not None and len(getattr(geom_obj, "rings", None) or []) > 0:
                    ring_pts = geom_obj.rings[0]
                    if len(ring_pts) == 5:
                        try:
                            xs = [float(p[0]) for p in ring_pts]
                            ys = [float(p[1]) for p in ring_pts]
                            span_x = max(1e-9, max(xs) - min(xs))
                            span_y = max(1e-9, max(ys) - min(ys))
                            dx = abs(float(ring_pts[1][0]) - float(ring_pts[0][0])) / span_x
                            dy = abs(float(ring_pts[1][1]) - float(ring_pts[0][1])) / span_y
                            if span_x < span_y * 0.25:
                                local_shape = "line"
                            else:
                                local_shape = "diamond" if (dx > 0.15 and dy > 0.15) else "square"
                        except (TypeError, ValueError, IndexError):
                            local_shape = "square"
                    elif len(ring_pts) == 4:
                        local_shape = "triangle"
                    elif len(ring_pts) == 11:
                        local_shape = "star"
            elif "CharacterMarker" in sl_type and getattr(sl, "symbol", None) is not None:
                sub = extract_cim_symbol_dict(sl.symbol, "polygon")
                if sub.get("has_fill"):
                    local_fill = sub.get("fill_color", _BASE_DEFAULT_FILL)
                    local_fill_op = float(sub.get("fill_opacity", 1.0))
                if sub.get("has_stroke"):
                    local_stroke = sub.get("stroke_color", "#FFFFFF")
                    local_stroke_w = float(sub.get("stroke_width", 1.2))
                    local_stroke_op = float(sub.get("stroke_opacity", 1.0))
                local_shape = "circle"
            else:
                col_obj = getattr(sl, "color", None)
                if col_obj is not None:
                    local_fill, local_fill_op = cim_color_to_hex_opacity(col_obj)
                raw_shape = str(getattr(sl, "characterIndex", "") or getattr(sl, "style", "circle")).lower()
                local_shape = _MARKER_SHAPE_MAP.get(raw_shape, "circle")

            placement = getattr(sl, "markerPlacement", None)
            if placement is not None and ("line" in g_raw or "polygon" in g_raw):
                tmpl = list(getattr(placement, "placementTemplate", None) or [])
                spacing_pt = float(tmpl[0]) if tmpl and float(tmpl[0]) > 0 else max(8.0, pt_size * 1.6)
                spacing_px = round(max(6.0, spacing_pt * 1.333), 2)
                off_pt = float(getattr(placement, "offset", 0.0) or 0.0)
                angle_to_line = bool(getattr(placement, "angleToLine", True))
                line_markers.append(
                    {
                        "kind": "marker",
                        "shape": local_shape,
                        "size": round(max(4.0, pt_size * 1.25), 2),
                        "spacing": spacing_px,
                        "offset": round(off_pt * 1.333, 2),
                        "rotate": angle_to_line,
                        "angle": round(float(getattr(sl, "rotation", 0.0) or 0.0), 2),
                        "color": local_stroke if local_shape == "line" else local_fill,
                        "stroke_color": local_stroke,
                        "stroke_width": round(max(0.8, local_stroke_w), 2),
                        "opacity": round(max(local_fill_op if local_shape != "line" else 0.0, local_stroke_op), 3),
                        "icon": "",
                        "pixel_ratio": 2,
                    }
                )
            else:
                marker_shape = local_shape
                marker_fill = local_fill
                marker_fill_op = local_fill_op
                marker_stroke = local_stroke
                marker_stroke_w = local_stroke_w
                marker_stroke_op = local_stroke_op

    if "point" in g_raw or (found_marker and "polygon" not in g_raw and "line" not in g_raw):
        return {
            "marker_shape": marker_shape,
            "radius": marker_radius,
            "has_fill": marker_fill_op > 0.001,
            "fill_color": marker_fill,
            "fill_opacity": marker_fill_op,
            "has_stroke": marker_stroke_op > 0.001 and marker_stroke_w > 0,
            "stroke_color": marker_stroke,
            "stroke_width": marker_stroke_w,
            "stroke_opacity": marker_stroke_op,
        }

    top_stroke = stroke_layers[-1] if stroke_layers else None
    has_stroke = top_stroke is not None
    out: dict[str, Any] = {
        "has_fill": has_fill,
        "fill_color": fill_color,
        "fill_opacity": fill_opacity if has_fill else 0.0,
        "has_stroke": has_stroke,
        "stroke_color": top_stroke["color"] if top_stroke else _BASE_DEFAULT_STROKE,
        "stroke_width": top_stroke["width"] if top_stroke else 0.0,
        "stroke_opacity": top_stroke["opacity"] if top_stroke else 0.0,
    }
    if top_stroke and top_stroke.get("dash"):
        out["line_dash"] = top_stroke["dash"]
    if len(stroke_layers) > 1 or ("line" in g_raw and stroke_layers):
        out["stroke_layers"] = stroke_layers
    if line_markers:
        out["line_markers"] = line_markers
        if not has_stroke:
            out["has_stroke"] = True
    if fill_pattern:
        out["fill_pattern"] = fill_pattern
        out["pattern_color"] = pattern_color
        out["pattern_angle"] = pattern_angle
        out["pattern_spacing"] = pattern_spacing
        out["pattern_width"] = pattern_width
    return out


def extract_label_field(expression: str) -> str:
    """Extract attribute field name from an ArcGIS Pro Arcade/Python/VB label expression."""
    raw = (expression or "").strip()
    if not raw:
        return ""
    for pat in (
        r"\$feature\.([A-Za-z_][A-Za-z0-9_]*)",
        r'\$feature\[\s*["\']([^"\']+)["\']\s*\]',
        r"\[([A-Za-z_][A-Za-z0-9_]*)\]",
    ):
        m = re.search(pat, raw)
        if m:
            return m.group(1).strip()
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", raw):
        return raw
    return ""


def extract_cim_labels(cim_layer: Any) -> dict[str, Any]:
    """Extract WebGIS label configuration dict from a CIMFeatureLayer."""
    disabled = {"enabled": False}
    if cim_layer is None or not bool(getattr(cim_layer, "labelVisibility", False)):
        return disabled
    classes = list(getattr(cim_layer, "labelClasses", None) or [])
    for lc in classes:
        if not getattr(lc, "visibility", True):
            continue
        field = extract_label_field(str(getattr(lc, "expression", "") or ""))
        if not field:
            continue
        tx = _unwrap_symbol(getattr(lc, "textSymbol", None))
        size = 11.5
        color = "#111827"
        font_family = "Arial"
        bold = False
        italic = False
        halo_color = "#FFFFFF"
        halo_width = 0.0
        if tx is not None:
            size = float(getattr(tx, "height", 10.0) or 10.0) * 1.15
            font_family = str(getattr(tx, "fontFamilyName", "Arial") or "Arial")
            fstyle = str(getattr(tx, "fontStyleName", "") or "").lower()
            bold = "bold" in fstyle
            italic = "italic" in fstyle or "oblique" in fstyle
            tx_sym = getattr(tx, "symbol", None)
            if tx_sym is not None:
                sub = extract_cim_symbol_dict(tx_sym, "polygon")
                if sub.get("has_fill"):
                    color = sub.get("fill_color", "#111827")
            halo_sz = float(getattr(tx, "haloSize", 0.0) or 0.0)
            if halo_sz > 0:
                halo_width = round(halo_sz, 2)
                halo_sym = getattr(tx, "haloSymbol", None)
                if halo_sym is not None:
                    h_sub = extract_cim_symbol_dict(halo_sym, "polygon")
                    if h_sub.get("has_fill"):
                        halo_color = h_sub.get("fill_color", "#FFFFFF")
        return {
            "enabled": True,
            "field": field,
            "size": round(max(9.0, min(28.0, size)), 1),
            "color": color,
            "font_family": font_family,
            "bold": bold,
            "italic": italic,
            "halo_color": halo_color,
            "halo_width": halo_width,
        }
    return disabled


def extract_layer_style_from_cim(cim_layer: Any, geom_kind: str = "polygon") -> dict[str, Any]:
    """Build a complete WebGISLayerConfig.style dictionary from an ArcGIS CIM layer definition."""
    labels = extract_cim_labels(cim_layer)
    default_sym = extract_cim_symbol_dict(None, geom_kind)
    renderer = getattr(cim_layer, "renderer", None) if cim_layer is not None else None
    if renderer is None:
        return {"renderer": "single", "symbol": default_sym, "labels": labels}

    r_type = type(renderer).__name__

    if "UniqueValue" in r_type:
        fields = [str(f) for f in (getattr(renderer, "fields", None) or []) if f]
        field_name = fields[0] if fields else ""
        def_sym = extract_cim_symbol_dict(getattr(renderer, "defaultSymbol", None), geom_kind)
        categories: list[dict[str, Any]] = []
        for grp in getattr(renderer, "groups", None) or []:
            for cls in getattr(grp, "classes", None) or []:
                lbl = str(getattr(cls, "label", "") or "")
                sym_dict = extract_cim_symbol_dict(getattr(cls, "symbol", None), geom_kind)
                for val_entry in getattr(cls, "values", None) or []:
                    fvals = getattr(val_entry, "fieldValues", None) or []
                    if not fvals:
                        continue
                    raw_val = str(fvals[0])
                    categories.append(
                        {
                            "value": raw_val,
                            "label": lbl or raw_val,
                            "symbol": sym_dict,
                        }
                    )
        if field_name and categories:
            heading_val = str(getattr(renderer, "heading", "") or "").strip()
            out_cat: dict[str, Any] = {
                "renderer": "categorized",
                "field": field_name,
                "categories": categories,
                "default_symbol": def_sym,
                "symbol": categories[0]["symbol"],
                "labels": labels,
            }
            if heading_val:
                out_cat["heading"] = heading_val
            return out_cat

    if "ClassBreaks" in r_type:
        field_name = str(getattr(renderer, "field", "") or "")
        def_sym = extract_cim_symbol_dict(getattr(renderer, "defaultSymbol", None), geom_kind)
        min_bound = float(getattr(renderer, "minimumBreak", 0.0) or 0.0)
        ranges: list[dict[str, Any]] = []
        prev_lo = min_bound
        for idx, brk in enumerate(getattr(renderer, "breaks", None) or []):
            hi = float(getattr(brk, "upperBound", prev_lo) or prev_lo)
            lo = prev_lo if idx > 0 else min(min_bound, hi)
            sym_dict = extract_cim_symbol_dict(getattr(brk, "symbol", None), geom_kind)
            lbl = str(getattr(brk, "label", "") or f"{lo:g} - {hi:g}")
            ranges.append(
                {
                    "lower": lo,
                    "upper": hi,
                    "label": lbl,
                    "symbol": sym_dict,
                }
            )
            prev_lo = hi
        if field_name and ranges:
            heading_val = str(getattr(renderer, "heading", "") or "").strip()
            out_grad: dict[str, Any] = {
                "renderer": "graduated",
                "field": field_name,
                "ranges": ranges,
                "default_symbol": def_sym,
                "symbol": ranges[0]["symbol"],
                "labels": labels,
            }
            if heading_val:
                out_grad["heading"] = heading_val
            return out_grad

    sym = extract_cim_symbol_dict(getattr(renderer, "symbol", None), geom_kind)
    r_lbl = str(getattr(renderer, "label", "") or "").strip()
    if r_lbl:
        sym["label"] = r_lbl
    return {"renderer": "single", "symbol": sym, "labels": labels}


def extract_layer_style(arcpy_layer: Any, geom_kind: str = "polygon") -> dict[str, Any]:
    """Read CIM definition V3 (or V2) from a live ArcPy layer and translate its style."""
    cim = None
    for ver in ("V3", "V2"):
        try:
            cim = arcpy_layer.getDefinition(ver)
            if cim is not None:
                break
        except Exception as exc:
            _logger.debug("CIM %s definition unavailable for layer: %s", ver, exc)
    return extract_layer_style_from_cim(cim, geom_kind=geom_kind)


def _xe(val: Any) -> str:
    return html.escape(str(val), quote=True)


_SLD_HATCH_ALIAS = {
    "horizontal": "shape://horline",
    "vertical": "shape://vertline",
    "b_diagonal": "shape://slash",
    "f_diagonal": "shape://backslash",
    "cross": "shape://plus",
    "diagonal_x": "shape://times",
    "dots": "shape://dot",
}


def _sld_symbolizer_lines(
    sym: dict[str, Any],
    geom_kind: str,
    layer_opacity: float = 1.0,
) -> list[str]:
    g_raw = (geom_kind or "polygon").lower()
    lines: list[str] = []

    if "point" in g_raw:
        raw_shape = str(sym.get("marker_shape") or "circle").lower()
        rot_deg = None
        if raw_shape == "diamond":
            shape = "square"
            rot_deg = 45
        else:
            shape = _xe(raw_shape)
        sz = f"{max(4.0, float(sym.get('radius', 6.0)) * 2.0):.1f}"
        lines.append("        <se:PointSymbolizer>")
        lines.append("          <se:Graphic>")
        lines.append("            <se:Mark>")
        lines.append(f"              <se:WellKnownName>{shape}</se:WellKnownName>")
        if sym.get("has_fill", True) and raw_shape not in ("cross", "x"):
            f_col = _xe(sym.get("fill_color") or _BASE_DEFAULT_FILL)
            f_op = f"{_clamp(float(sym.get('fill_opacity', 1.0)) * layer_opacity, 0.0, 1.0):.2f}"
            lines.append("              <se:Fill>")
            lines.append(f'                <se:SvgParameter name="fill">{f_col}</se:SvgParameter>')
            lines.append(f'                <se:SvgParameter name="fill-opacity">{f_op}</se:SvgParameter>')
            lines.append("              </se:Fill>")
        if sym.get("has_stroke", True) and float(sym.get("stroke_width", 1.2) or 0) > 0:
            s_col = _xe(sym.get("stroke_color") or "#FFFFFF")
            s_w = f"{max(0.5, float(sym.get('stroke_width', 1.2))):.2f}"
            s_op = f"{_clamp(float(sym.get('stroke_opacity', 1.0)) * layer_opacity, 0.0, 1.0):.2f}"
            lines.append("              <se:Stroke>")
            lines.append(f'                <se:SvgParameter name="stroke">{s_col}</se:SvgParameter>')
            lines.append(f'                <se:SvgParameter name="stroke-width">{s_w}</se:SvgParameter>')
            lines.append(f'                <se:SvgParameter name="stroke-opacity">{s_op}</se:SvgParameter>')
            lines.append("              </se:Stroke>")
        lines.append("            </se:Mark>")
        lines.append(f"            <se:Size>{sz}</se:Size>")
        if rot_deg is not None:
            lines.append(f"            <se:Rotation>{rot_deg}</se:Rotation>")
        lines.append("          </se:Graphic>")
        lines.append("        </se:PointSymbolizer>")
        return lines

    if "line" in g_raw:
        passes = sym.get("stroke_layers")
        if isinstance(passes, list) and passes:
            for sl in passes:
                s_col = _xe(sl.get("color") or "#1E3A8A")
                s_w = f"{max(0.5, float(sl.get('width', 2.0))):.2f}"
                s_op = f"{_clamp(float(sl.get('opacity', 1.0)) * layer_opacity, 0.0, 1.0):.2f}"
                lines.append("        <se:LineSymbolizer>")
                lines.append("          <se:Stroke>")
                lines.append(f'            <se:SvgParameter name="stroke">{s_col}</se:SvgParameter>')
                lines.append(f'            <se:SvgParameter name="stroke-width">{s_w}</se:SvgParameter>')
                lines.append(f'            <se:SvgParameter name="stroke-opacity">{s_op}</se:SvgParameter>')
                if isinstance(sl.get("dash"), list) and len(sl["dash"]) >= 2:
                    dash = " ".join(f"{max(0.5, float(v)):.1f}" for v in sl["dash"])
                    lines.append(f'            <se:SvgParameter name="stroke-dasharray">{dash}</se:SvgParameter>')
                lines.append("          </se:Stroke>")
                lines.append("        </se:LineSymbolizer>")
        elif sym.get("has_stroke", True) and float(sym.get("stroke_width", 2.0) or 0) > 0:
            s_col = _xe(sym.get("stroke_color") or "#1E3A8A")
            s_w = f"{max(0.5, float(sym.get('stroke_width', 2.0))):.2f}"
            s_op = f"{_clamp(float(sym.get('stroke_opacity', 1.0)) * layer_opacity, 0.0, 1.0):.2f}"
            lines.append("        <se:LineSymbolizer>")
            lines.append("          <se:Stroke>")
            lines.append(f'            <se:SvgParameter name="stroke">{s_col}</se:SvgParameter>')
            lines.append(f'            <se:SvgParameter name="stroke-width">{s_w}</se:SvgParameter>')
            lines.append(f'            <se:SvgParameter name="stroke-opacity">{s_op}</se:SvgParameter>')
            if isinstance(sym.get("line_dash"), list) and len(sym["line_dash"]) >= 2:
                dash = " ".join(f"{max(0.5, float(v)):.1f}" for v in sym["line_dash"])
                lines.append(f'            <se:SvgParameter name="stroke-dasharray">{dash}</se:SvgParameter>')
            lines.append("          </se:Stroke>")
            lines.append("        </se:LineSymbolizer>")
        for lm in sym.get("line_markers") or []:
            lm_shape = str(lm.get("shape") or "circle").lower()
            wkn = "shape://vertline" if lm_shape == "line" else ("shape://oarrow" if lm_shape == "arrow" else _xe(lm_shape))
            lm_sz = f"{max(3.0, float(lm.get('size', 8.0))):.1f}"
            lm_sp = f"{max(2.0, float(lm.get('spacing', 12.0))):.1f}"
            lm_col = _xe(lm.get("stroke_color") if lm_shape == "line" else (lm.get("color") or "#0F172A"))
            lm_sw = f"{max(0.5, float(lm.get('stroke_width', 1.0))):.2f}"
            lm_op = f"{_clamp(float(lm.get('opacity', 1.0)) * layer_opacity, 0.0, 1.0):.2f}"
            dash_on = "2" if lm_shape in ("line", "cross", "x") else lm_sz
            lines.append("        <se:LineSymbolizer>")
            lines.append("          <se:Stroke>")
            lines.append("            <se:GraphicStroke>")
            lines.append("              <se:Graphic>")
            lines.append("                <se:Mark>")
            lines.append(f"                  <se:WellKnownName>{wkn}</se:WellKnownName>")
            if lm_shape not in ("line", "arrow", "cross", "x"):
                lines.append("                  <se:Fill>")
                lines.append(f'                    <se:SvgParameter name="fill">{lm_col}</se:SvgParameter>')
                lines.append(f'                    <se:SvgParameter name="fill-opacity">{lm_op}</se:SvgParameter>')
                lines.append("                  </se:Fill>")
            lines.append("                  <se:Stroke>")
            lines.append(f'                    <se:SvgParameter name="stroke">{lm_col}</se:SvgParameter>')
            lines.append(f'                    <se:SvgParameter name="stroke-width">{lm_sw}</se:SvgParameter>')
            lines.append(f'                    <se:SvgParameter name="stroke-opacity">{lm_op}</se:SvgParameter>')
            lines.append("                  </se:Stroke>")
            lines.append("                </se:Mark>")
            lines.append(f"                <se:Size>{lm_sz}</se:Size>")
            lines.append("              </se:Graphic>")
            lines.append("            </se:GraphicStroke>")
            lines.append(f'            <se:SvgParameter name="stroke-dasharray">{dash_on} {lm_sp}</se:SvgParameter>')
            lines.append("          </se:Stroke>")
            lines.append("        </se:LineSymbolizer>")
        return lines

    lines.append("        <se:PolygonSymbolizer>")
    pat_name = str(sym.get("fill_pattern") or "").strip().lower()
    if pat_name and pat_name in _SLD_HATCH_ALIAS:
        p_col = _xe(sym.get("pattern_color") or sym.get("fill_color") or _BASE_DEFAULT_STROKE)
        p_w = f"{max(0.5, float(sym.get('pattern_width', 1.2))):.2f}"
        p_sz = f"{max(6.0, float(sym.get('pattern_spacing', 10.0))):.1f}"
        lines.append("          <se:Fill>")
        lines.append("            <se:GraphicFill>")
        lines.append("              <se:Graphic>")
        lines.append("                <se:Mark>")
        lines.append(f"                  <se:WellKnownName>{_SLD_HATCH_ALIAS[pat_name]}</se:WellKnownName>")
        lines.append("                  <se:Stroke>")
        lines.append(f'                    <se:SvgParameter name="stroke">{p_col}</se:SvgParameter>')
        lines.append(f'                    <se:SvgParameter name="stroke-width">{p_w}</se:SvgParameter>')
        lines.append("                  </se:Stroke>")
        lines.append("                </se:Mark>")
        lines.append(f"                <se:Size>{p_sz}</se:Size>")
        lines.append("              </se:Graphic>")
        lines.append("            </se:GraphicFill>")
        lines.append("          </se:Fill>")
    elif sym.get("has_fill", True) and float(sym.get("fill_opacity", 0.72) or 0) > 0.001:
        f_col = _xe(sym.get("fill_color") or _BASE_DEFAULT_FILL)
        f_op = f"{_clamp(float(sym.get('fill_opacity', 0.72)) * layer_opacity, 0.0, 1.0):.2f}"
        lines.append("          <se:Fill>")
        lines.append(f'            <se:SvgParameter name="fill">{f_col}</se:SvgParameter>')
        lines.append(f'            <se:SvgParameter name="fill-opacity">{f_op}</se:SvgParameter>')
        lines.append("          </se:Fill>")
    if sym.get("has_stroke", True) and float(sym.get("stroke_width", 1.2) or 0) > 0:
        s_col = _xe(sym.get("stroke_color") or _BASE_DEFAULT_STROKE)
        s_w = f"{max(0.5, float(sym.get('stroke_width', 1.2))):.2f}"
        s_op = f"{_clamp(float(sym.get('stroke_opacity', 1.0)) * layer_opacity, 0.0, 1.0):.2f}"
        lines.append("          <se:Stroke>")
        lines.append(f'            <se:SvgParameter name="stroke">{s_col}</se:SvgParameter>')
        lines.append(f'            <se:SvgParameter name="stroke-width">{s_w}</se:SvgParameter>')
        lines.append(f'            <se:SvgParameter name="stroke-opacity">{s_op}</se:SvgParameter>')
        if isinstance(sym.get("line_dash"), list) and len(sym["line_dash"]) >= 2:
            dash = " ".join(f"{max(0.5, float(v)):.1f}" for v in sym["line_dash"])
            lines.append(f'            <se:SvgParameter name="stroke-dasharray">{dash}</se:SvgParameter>')
        lines.append("          </se:Stroke>")
    lines.append("        </se:PolygonSymbolizer>")
    return lines


def style_dict_to_sld(
    style_dict: dict[str, Any],
    layer_name: str,
    geom_kind: str = "polygon",
    opacity: float = 1.0,
) -> str:
    """Serialize a geosync style dictionary into clean GeoServer/GeoNode SLD 1.1.0 XML."""
    safe_layer = _xe(layer_name)
    out: list[str] = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" '
        'xmlns:se="http://www.opengis.net/se" '
        'xmlns:ogc="http://www.opengis.net/ogc" version="1.1.0">',
        "  <NamedLayer>",
        f"    <se:Name>{safe_layer}</se:Name>",
        "    <UserStyle>",
        f"      <se:Name>{safe_layer}</se:Name>",
        "      <se:FeatureTypeStyle>",
    ]

    renderer = str(style_dict.get("renderer") or "single")
    field = str(style_dict.get("field") or "")

    if renderer == "categorized" and field and style_dict.get("categories"):
        safe_field = _xe(field)
        for cat in style_dict["categories"]:
            r_name = _xe(cat.get("label") or cat.get("value") or "")
            lit = _xe(cat.get("value") or "")
            out.append("        <se:Rule>")
            out.append(f"          <se:Name>{r_name}</se:Name>")
            out.append(f"          <se:Description><se:Title>{r_name}</se:Title></se:Description>")
            out.append("          <ogc:Filter>")
            out.append("            <ogc:PropertyIsEqualTo>")
            out.append(f"              <ogc:PropertyName>{safe_field}</ogc:PropertyName>")
            out.append(f"              <ogc:Literal>{lit}</ogc:Literal>")
            out.append("            </ogc:PropertyIsEqualTo>")
            out.append("          </ogc:Filter>")
            out.extend(_sld_symbolizer_lines(cat.get("symbol") or {}, geom_kind, opacity))
            out.append("        </se:Rule>")
        if isinstance(style_dict.get("default_symbol"), dict) and style_dict["default_symbol"]:
            out.append("        <se:Rule>")
            out.append("          <se:Name>default</se:Name>")
            out.append("          <se:ElseFilter/>")
            out.extend(_sld_symbolizer_lines(style_dict["default_symbol"], geom_kind, opacity))
            out.append("        </se:Rule>")
    elif renderer == "graduated" and field and style_dict.get("ranges"):
        safe_field = _xe(field)
        for idx, rng in enumerate(style_dict["ranges"]):
            r_name = _xe(rng.get("label") or "")
            lo = _xe(rng.get("lower", 0))
            hi = _xe(rng.get("upper", 0))
            out.append("        <se:Rule>")
            out.append(f"          <se:Name>{r_name}</se:Name>")
            out.append(f"          <se:Description><se:Title>{r_name}</se:Title></se:Description>")
            out.append("          <ogc:Filter>")
            if idx == 0:
                out.append("            <ogc:PropertyIsBetween>")
                out.append(f"              <ogc:PropertyName>{safe_field}</ogc:PropertyName>")
                out.append(f"              <ogc:LowerBoundary><ogc:Literal>{lo}</ogc:Literal></ogc:LowerBoundary>")
                out.append(f"              <ogc:UpperBoundary><ogc:Literal>{hi}</ogc:Literal></ogc:UpperBoundary>")
                out.append("            </ogc:PropertyIsBetween>")
            else:
                out.append("            <ogc:And>")
                out.append("              <ogc:PropertyIsGreaterThan>")
                out.append(f"                <ogc:PropertyName>{safe_field}</ogc:PropertyName>")
                out.append(f"                <ogc:Literal>{lo}</ogc:Literal>")
                out.append("              </ogc:PropertyIsGreaterThan>")
                out.append("              <ogc:PropertyIsLessThanOrEqualTo>")
                out.append(f"                <ogc:PropertyName>{safe_field}</ogc:PropertyName>")
                out.append(f"                <ogc:Literal>{hi}</ogc:Literal>")
                out.append("              </ogc:PropertyIsLessThanOrEqualTo>")
                out.append("            </ogc:And>")
            out.append("          </ogc:Filter>")
            out.extend(_sld_symbolizer_lines(rng.get("symbol") or {}, geom_kind, opacity))
            out.append("        </se:Rule>")
        if isinstance(style_dict.get("default_symbol"), dict) and style_dict["default_symbol"]:
            out.append("        <se:Rule>")
            out.append("          <se:Name>default</se:Name>")
            out.append("          <se:ElseFilter/>")
            out.extend(_sld_symbolizer_lines(style_dict["default_symbol"], geom_kind, opacity))
            out.append("        </se:Rule>")
    else:
        out.append("        <se:Rule>")
        out.append(f"          <se:Name>{safe_layer}</se:Name>")
        out.extend(_sld_symbolizer_lines(style_dict.get("symbol") or {}, geom_kind, opacity))
        out.append("        </se:Rule>")

    labels = style_dict.get("labels") or {}
    if labels.get("enabled") and labels.get("field"):
        lbl_field = _xe(labels["field"])
        ff = _xe(labels.get("font_family") or "Arial")
        fsz = f"{float(labels.get('size', 11.5)):.1f}"
        fcol = _xe(labels.get("color") or "#111827")
        out.append("        <se:Rule>")
        out.append(f"          <se:Name>{safe_layer}_labels</se:Name>")
        out.append("          <se:TextSymbolizer>")
        out.append(f"            <se:Label><ogc:PropertyName>{lbl_field}</ogc:PropertyName></se:Label>")
        out.append("            <se:Font>")
        out.append(f'              <se:SvgParameter name="font-family">{ff}</se:SvgParameter>')
        out.append(f'              <se:SvgParameter name="font-size">{fsz}</se:SvgParameter>')
        if labels.get("bold"):
            out.append('              <se:SvgParameter name="font-weight">bold</se:SvgParameter>')
        out.append("            </se:Font>")
        if labels.get("halo_width", 0) > 0:
            hr = f"{float(labels['halo_width']):.1f}"
            hc = _xe(labels.get("halo_color") or "#FFFFFF")
            out.append("            <se:Halo>")
            out.append(f"              <se:Radius>{hr}</se:Radius>")
            out.append(f'              <se:Fill><se:SvgParameter name="fill">{hc}</se:SvgParameter></se:Fill>')
            out.append("            </se:Halo>")
        out.append(f'            <se:Fill><se:SvgParameter name="fill">{fcol}</se:SvgParameter></se:Fill>')
        out.append("          </se:TextSymbolizer>")
        out.append("        </se:Rule>")

    out.extend(
        [
            "      </se:FeatureTypeStyle>",
            "    </UserStyle>",
            "  </NamedLayer>",
            "</StyledLayerDescriptor>",
        ]
    )
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# ArcPy runtime integration helpers (imported lazily)
# ---------------------------------------------------------------------------

def get_active_map() -> Any:
    """Return active ArcGIS Pro Map from the CURRENT project."""
    import arcpy  # type: ignore[import-not-found]

    aprx = arcpy.mp.ArcGISProject("CURRENT")
    m = aprx.activeMap
    if m is None:
        maps = aprx.listMaps()
        m = maps[0] if maps else None
    if m is None:
        raise RuntimeError("Aucune carte ouverte dans le projet ArcGIS Pro courant.")
    return m


def get_map_crs_authid(map_obj: Any) -> str:
    """Return EPSG:<code > string from active map spatial reference, defaulting to EPSG:4326."""
    try:
        sr = getattr(map_obj, "spatialReference", None)
        code = int(getattr(sr, "factoryCode", 0) or 0)
        if code > 0:
            return f"EPSG:{code}"
    except Exception as exc:
        _logger.debug("Unable to read ArcGIS map CRS: %s", exc)
    return "EPSG:4326"


def get_layer_crs_authid(arcpy_layer: Any, fallback: str = "EPSG:4326") -> str:
    """Return EPSG:<code> for an ArcPy layer when available."""
    import arcpy  # type: ignore[import-not-found]

    try:
        sr = arcpy.Describe(arcpy_layer).spatialReference
        code = int(getattr(sr, "factoryCode", 0) or 0)
        if code > 0:
            return f"EPSG:{code}"
    except Exception as exc:
        _logger.debug("Unable to read ArcGIS layer CRS: %s", exc)
    return fallback


def get_layer_geometry_kind(arcpy_layer: Any) -> str:
    """Map ArcPy Describe.shapeType to 'point' | 'line' | 'polygon' | 'raster'."""
    import arcpy  # type: ignore[import-not-found]

    if getattr(arcpy_layer, "isRasterLayer", False):
        return "raster"
    try:
        st = str(getattr(arcpy.Describe(arcpy_layer), "shapeType", "") or "").lower()
        if "point" in st:
            return "point"
        if "line" in st or "polyline" in st:
            return "line"
        return "polygon"
    except Exception as exc:
        _logger.debug("Geometry kind inspection note: %s", exc)
        return "polygon"


def list_all_map_layers(map_obj: Any = None, include_rasters: bool = True) -> list[Any]:
    """Return every FeatureLayer (and optionally RasterLayer) in the active map."""
    m = map_obj or get_active_map()
    return [
        lyr
        for lyr in m.listLayers()
        if not getattr(lyr, "isGroupLayer", False)
        and not getattr(lyr, "isBasemapLayer", False)
        and (getattr(lyr, "isFeatureLayer", False) or (include_rasters and getattr(lyr, "isRasterLayer", False)))
    ]


def resolve_layers(
    raw_layer_values: Any = None,
    map_obj: Any = None,
    include_rasters: bool = False,
) -> list[Any]:
    """Resolve user-selected ArcPy layers or default to all visible layers in active map."""
    all_layers = list_all_map_layers(map_obj=map_obj, include_rasters=include_rasters)

    if not raw_layer_values:
        vis = [lyr for lyr in all_layers if getattr(lyr, "visible", True)]
        return vis or all_layers

    if isinstance(raw_layer_values, str):
        items_iter: list[Any] = [raw_layer_values]
    else:
        items_iter = list(raw_layer_values)

    def _norm(val: str) -> str:
        return val.strip().strip("'\"").replace("/", "\\").replace("\\\\", "\\")

    resolved: list[Any] = []
    by_name = {lyr.name: lyr for lyr in all_layers}
    by_long = {getattr(lyr, "longName", lyr.name): lyr for lyr in all_layers}
    by_long_norm = {_norm(k): v for k, v in by_long.items()}
    seen_ids: set[int] = set()

    for item in items_iter:
        if hasattr(item, "isFeatureLayer") or hasattr(item, "isRasterLayer"):
            if id(item) not in seen_ids:
                seen_ids.add(id(item))
                resolved.append(item)
            continue
        raw_str = str(item).strip()
        raw_norm = _norm(raw_str)
        if raw_str in by_long or raw_norm in by_long_norm or raw_norm in by_name:
            parts = [raw_str]
        else:
            parts = [p for p in raw_str.split(";") if p.strip()]
        for part in parts:
            key = _norm(part)
            candidate = by_long.get(key) or by_long_norm.get(key) or by_name.get(key)
            if candidate is not None and id(candidate) not in seen_ids:
                seen_ids.add(id(candidate))
                resolved.append(candidate)
    return resolved


def _esri_geom_to_geojson(esri_geom: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(esri_geom, dict):
        return None
    if "x" in esri_geom and "y" in esri_geom:
        return {"type": "Point", "coordinates": [esri_geom["x"], esri_geom["y"]]}
    if "points" in esri_geom:
        return {"type": "MultiPoint", "coordinates": esri_geom["points"]}
    if "paths" in esri_geom:
        paths = esri_geom["paths"] or []
        if len(paths) == 1:
            return {"type": "LineString", "coordinates": paths[0]}
        return {"type": "MultiLineString", "coordinates": paths}
    if "rings" in esri_geom:
        rings = esri_geom["rings"] or []
        if not rings:
            return None
        return {"type": "Polygon", "coordinates": rings}
    return None


def _compute_geojson_bounds_and_fields(geojson_path: Path) -> tuple[list[float] | None, list[str], int]:
    payload = json.loads(geojson_path.read_text(encoding="utf-8"))
    features = payload.get("features") or []
    min_x, min_y = math.inf, math.inf
    max_x, max_y = -math.inf, -math.inf
    fields: list[str] = []
    seen_fields: set[str] = set()

    def _walk(coords: Any) -> None:
        nonlocal min_x, min_y, max_x, max_y
        if not isinstance(coords, list) or not coords:
            return
        if isinstance(coords[0], (int, float)) and isinstance(coords[1], (int, float)):
            x, y = float(coords[0]), float(coords[1])
            if math.isfinite(x) and math.isfinite(y):
                min_x = min(min_x, x)
                min_y = min(min_y, y)
                max_x = max(max_x, x)
                max_y = max(max_y, y)
            return
        for sub in coords:
            _walk(sub)

    for feat in features:
        geom = (feat or {}).get("geometry") or {}
        if geom.get("coordinates"):
            _walk(geom["coordinates"])
        props = (feat or {}).get("properties") or {}
        for k in props:
            if k not in seen_fields:
                seen_fields.add(k)
                fields.append(str(k))

    bounds = (
        [min_x, min_y, max_x, max_y]
        if all(math.isfinite(v) for v in (min_x, min_y, max_x, max_y))
        else None
    )
    return bounds, fields, len(features)


def raster_colorizer_to_sld(
    colorizer_info: dict[str, Any],
    layer_name: str,
    opacity: float = 1.0,
) -> str:
    """Serialize an ArcGIS CIM raster colorizer spec into valid SLD 1.1.0 RasterSymbolizer XML."""
    safe_layer = _xe(layer_name)
    op_val = f"{_clamp(opacity, 0.0, 1.0):.2f}"
    kind = str((colorizer_info or {}).get("kind") or "stretch").lower()
    if kind == "rgb":
        return ""

    entries: list[str] = []
    cm_type = "ramp"

    if kind == "unique":
        cm_type = "values"
        value_map = (colorizer_info or {}).get("value_map") or {}
        classes = (colorizer_info or {}).get("classes") or []
        label_by_hex = {str(c.get("color", "")).upper(): str(c.get("label", "")) for c in classes}
        parsed_items: list[tuple[float, str, float, str]] = []
        for raw_k, rgba in value_map.items():
            try:
                num_v = float(str(raw_k).replace(",", "."))
            except ValueError:
                continue
            r, g, b, a = rgba
            hx = _rgb_to_hex(r, g, b)
            e_op = _clamp(a / 255.0, 0.0, 1.0)
            lbl = label_by_hex.get(hx.upper(), str(raw_k))
            parsed_items.append((num_v, hx, e_op, lbl))
        parsed_items.sort(key=lambda t: t[0])
        for num_v, hx, e_op, lbl in parsed_items:
            q_str = str(int(round(num_v))) if abs(num_v - round(num_v)) < 1e-6 else f"{num_v:g}"
            entries.append(
                f'            <se:ColorMapEntry color="{_xe(hx)}" quantity="{q_str}" '
                f'opacity="{e_op:.2f}" label="{_xe(lbl)}"/>'
            )
    elif kind == "classify":
        cm_type = "intervals"
        breaks = sorted((colorizer_info or {}).get("breaks") or [], key=lambda b: float(b.get("upper", 0)))
        for brk in breaks:
            up = float(brk.get("upper", 0.0))
            r, g, b, a = brk.get("rgba") or (100, 116, 139, 255)
            hx = _rgb_to_hex(r, g, b)
            e_op = _clamp(a / 255.0, 0.0, 1.0)
            lbl = str(brk.get("label") or f"<= {up:g}")
            entries.append(
                f'            <se:ColorMapEntry color="{_xe(hx)}" quantity="{up:g}" '
                f'opacity="{e_op:.2f}" label="{_xe(lbl)}"/>'
            )
    else:
        cm_type = "ramp"
        stops = (colorizer_info or {}).get("stops") or [(0, 0, 0, 255), (255, 255, 255, 255)]
        use_custom = bool((colorizer_info or {}).get("use_custom", False))
        raw_min = (colorizer_info or {}).get("custom_min") if use_custom else (colorizer_info or {}).get("stats_min")
        raw_max = (colorizer_info or {}).get("custom_max") if use_custom else (colorizer_info or {}).get("stats_max")
        vmin = float(raw_min) if raw_min is not None and math.isfinite(float(raw_min)) else 0.0
        vmax = float(raw_max) if raw_max is not None and math.isfinite(float(raw_max)) else (vmin + 1.0)
        if vmax <= vmin:
            vmax = vmin + 1.0
        n_stops = max(2, len(stops))
        for idx, rgba in enumerate(stops):
            r, g, b, a = rgba
            hx = _rgb_to_hex(r, g, b)
            e_op = _clamp(a / 255.0, 0.0, 1.0)
            q_val = vmin + (vmax - vmin) * (idx / (n_stops - 1))
            lbl = ""
            if idx == 0:
                lbl = str((colorizer_info or {}).get("legend_min_label") or f"{vmin:g}")
            elif idx == n_stops - 1:
                lbl = str((colorizer_info or {}).get("legend_max_label") or f"{vmax:g}")
            lbl_attr = f' label="{_xe(lbl)}"' if lbl else ""
            entries.append(
                f'            <se:ColorMapEntry color="{_xe(hx)}" quantity="{q_val:.6g}" '
                f'opacity="{e_op:.2f}"{lbl_attr}/>'
            )

    if not entries:
        return ""

    out = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" '
        'xmlns:se="http://www.opengis.net/se" version="1.1.0">',
        "  <NamedLayer>",
        f"    <se:Name>{safe_layer}</se:Name>",
        "    <UserStyle>",
        f"      <se:Name>{safe_layer}</se:Name>",
        "      <se:FeatureTypeStyle>",
        "        <se:Rule>",
        f"          <se:Name>{safe_layer}</se:Name>",
        "          <se:RasterSymbolizer>",
        f"            <se:Opacity>{op_val}</se:Opacity>",
        f'            <se:ColorMap type="{cm_type}">',
        *entries,
        "            </se:ColorMap>",
        "          </se:RasterSymbolizer>",
        "        </se:Rule>",
        "      </se:FeatureTypeStyle>",
        "    </UserStyle>",
        "  </NamedLayer>",
        "</StyledLayerDescriptor>",
    ]
    return "\n".join(out) + "\n"


def _make_unselected_source(arcpy_layer: Any) -> tuple[Any, str | None]:
    """Return an unselected layer source when arcpy_layer has an active selection set."""
    import arcpy  # type: ignore[import-not-found]

    if isinstance(arcpy_layer, (str, Path)):
        return str(arcpy_layer), None
    try:
        sel = arcpy_layer.getSelectionSet()
        if not sel:
            return arcpy_layer, None
        ds = str(getattr(arcpy_layer, "dataSource", "") or "")
        if not ds:
            return arcpy_layer, None
        def_q = str(getattr(arcpy_layer, "definitionQuery", "") or "")
        tmp_name = f"geosync_unsel_{os.getpid()}_{abs(id(arcpy_layer)) % 100000}"
        if arcpy.Exists(tmp_name):
            arcpy.management.Delete(tmp_name)
        arcpy.management.MakeFeatureLayer(ds, tmp_name, where_clause=def_q or None)
        return tmp_name, tmp_name
    except Exception as exc:
        _logger.debug("Unselected feature layer fallback skipped: %s", exc)
        return arcpy_layer, None


def export_layer_to_geojson(arcpy_layer: Any, out_geojson_path: str | Path) -> tuple[Path, list[float] | None, list[str], int]:
    """Export an ArcGIS Pro feature layer to WGS 84 GeoJSON and return (path, bounds, fields, count)."""
    import arcpy  # type: ignore[import-not-found]

    out_path = Path(out_geojson_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()

    src_target, tmp_name = _make_unselected_source(arcpy_layer)
    try:
        try:
            arcpy.conversion.FeaturesToJSON(
                in_features=src_target,
                out_json_file=str(out_path),
                format_json="NOT_FORMATTED",
                geoJSON="GEOJSON",
                outputToWGS84="WGS84",
            )
        except Exception as exc:
            _logger.debug("FeaturesToJSON failed, falling back to SearchCursor: %s", exc)
            wgs84 = arcpy.SpatialReference(4326)
            attr_fields = [
                f.name
                for f in arcpy.ListFields(src_target)
                if f.type not in ("Geometry", "Raster", "Blob")
            ]
            feats: list[dict[str, Any]] = []
            with arcpy.da.SearchCursor(src_target, ["SHAPE@JSON"] + attr_fields, spatial_reference=wgs84) as cur:
                for row in cur:
                    g_raw = json.loads(row[0]) if row[0] else None
                    gj_geom = _esri_geom_to_geojson(g_raw) if g_raw else None
                    if gj_geom is None:
                        continue
                    props: dict[str, Any] = {}
                    for col, val in zip(attr_fields, row[1:]):
                        props[col] = val if isinstance(val, (str, int, float, bool)) or val is None else str(val)
                    feats.append({"type": "Feature", "geometry": gj_geom, "properties": props})
            fc = {"type": "FeatureCollection", "features": feats}
            out_path.write_text(json.dumps(fc, ensure_ascii=False), encoding="utf-8")
    finally:
        if tmp_name:
            try:
                arcpy.management.Delete(tmp_name)
            except Exception as exc:
                _logger.debug("Temp unselected layer cleanup note: %s", exc)

    bounds, fields, count = _compute_geojson_bounds_and_fields(out_path)
    return out_path, bounds, fields, count


def export_layer_to_geopackage(arcpy_layer: Any, out_dir: str | Path, published_name: str) -> str:
    """Export an ArcPy vector layer to a clean single-layer GeoPackage for GeoServer/GeoNode."""
    import arcpy  # type: ignore[import-not-found]

    gpkg_path = Path(out_dir) / f"{published_name}.gpkg"
    gpkg_path.parent.mkdir(parents=True, exist_ok=True)
    if gpkg_path.exists():
        gpkg_path.unlink()
    src_target, tmp_name = _make_unselected_source(arcpy_layer)
    try:
        arcpy.management.CreateSQLiteDatabase(str(gpkg_path), "GEOPACKAGE")
        arcpy.conversion.FeatureClassToFeatureClass(src_target, str(gpkg_path), published_name)
    finally:
        if tmp_name:
            try:
                arcpy.management.Delete(tmp_name)
            except Exception as exc:
                _logger.debug("Temp unselected layer cleanup note: %s", exc)
    return str(gpkg_path)


def export_raster_to_geotiff(arcpy_layer: Any, out_dir: str | Path, published_name: str) -> str:
    """Return existing GeoTIFF path or export ArcPy raster layer cleanly to GeoTIFF."""
    import arcpy  # type: ignore[import-not-found]

    try:
        ds = str(getattr(arcpy_layer, "dataSource", "") or "")
        if ds.lower().endswith((".tif", ".tiff")) and os.path.isfile(ds):
            return ds
    except Exception as exc:
        _logger.debug("Raster dataSource probe skipped: %s", exc)
    tif_path = Path(out_dir) / f"{published_name}.tif"
    tif_path.parent.mkdir(parents=True, exist_ok=True)
    arcpy.management.CopyRaster(arcpy_layer, str(tif_path), format="TIFF")
    return str(tif_path)


def extract_cim_color_ramp_stops(color_ramp: Any, invert: bool = False) -> list[tuple[int, int, int, int]]:
    """Extract ordered RGBA stops (0..255) from an ArcGIS CIM color ramp object."""
    stops: list[tuple[int, int, int, int]] = []
    if color_ramp is None:
        stops = [(0, 0, 0, 255), (255, 255, 255, 255)]
        return list(reversed(stops)) if invert else stops

    cls_name = type(color_ramp).__name__
    if "Multipart" in cls_name or hasattr(color_ramp, "colorRamps"):
        for sub in getattr(color_ramp, "colorRamps", None) or []:
            sub_stops = extract_cim_color_ramp_stops(sub, invert=False)
            for st in sub_stops:
                if not stops or stops[-1] != st:
                    stops.append(st)
    elif hasattr(color_ramp, "colors") and (getattr(color_ramp, "colors", None) or []):
        for col in getattr(color_ramp, "colors", None) or []:
            hx, op = cim_color_to_hex_opacity(col)
            stops.append(_hex_opacity_to_rgba(hx, op))
    elif hasattr(color_ramp, "fromColor") and hasattr(color_ramp, "toColor"):
        fc = getattr(color_ramp, "fromColor", None)
        tc = getattr(color_ramp, "toColor", None)
        fh, fo = cim_color_to_hex_opacity(fc)
        th, to = cim_color_to_hex_opacity(tc)
        f_rgba = _hex_opacity_to_rgba(fh, fo)
        t_rgba = _hex_opacity_to_rgba(th, to)
        # If Polar ramp connects two chromatic HSV hues, sample intermediate HSV hues
        if "Polar" in cls_name and str(getattr(color_ramp, "interpolationSpace", "")).upper() == "HSV":
            fhsv = colorsys.rgb_to_hsv(f_rgba[0] / 255.0, f_rgba[1] / 255.0, f_rgba[2] / 255.0)
            thsv = colorsys.rgb_to_hsv(t_rgba[0] / 255.0, t_rgba[1] / 255.0, t_rgba[2] / 255.0)
            if fhsv[1] > 0.08 and thsv[1] > 0.08 and abs(fhsv[0] - thsv[0]) > 0.04:
                dh = thsv[0] - fhsv[0]
                if abs(dh) > 0.5:
                    dh = dh - 1.0 if dh > 0 else dh + 1.0
                steps = 6
                for idx in range(steps + 1):
                    t = idx / steps
                    h = (fhsv[0] + dh * t) % 1.0
                    s = fhsv[1] + (thsv[1] - fhsv[1]) * t
                    v = fhsv[2] + (thsv[2] - fhsv[2]) * t
                    a = int(round(f_rgba[3] + (t_rgba[3] - f_rgba[3]) * t))
                    rr, gg, bb = colorsys.hsv_to_rgb(h, s, v)
                    stops.append((int(round(rr * 255)), int(round(gg * 255)), int(round(bb * 255)), a))
        if not stops:
            stops = [f_rgba, t_rgba]

    if len(stops) < 2:
        stops = [(0, 0, 0, 255), (255, 255, 255, 255)]
    if invert:
        stops = list(reversed(stops))
    return stops


def extract_raster_colorizer_from_cim(cim_layer: Any) -> dict[str, Any]:
    """Translate an ArcGIS CIM raster layer's colorizer into a pure-Python spec dict."""
    col = getattr(cim_layer, "colorizer", None) if cim_layer is not None else None
    if col is None:
        return {"kind": "stretch", "stops": [(0, 0, 0, 255), (255, 255, 255, 255)], "stretch_type": "MinimumMaximum"}

    c_type = type(col).__name__

    if "UniqueValue" in c_type:
        value_map: dict[str, tuple[int, int, int, int]] = {}
        classes: list[dict[str, Any]] = []
        for grp in getattr(col, "groups", None) or []:
            for cls in getattr(grp, "classes", None) or []:
                lbl = str(getattr(cls, "label", "") or "")
                vis = bool(getattr(cls, "visible", True))
                hx, op = cim_color_to_hex_opacity(getattr(cls, "color", None))
                rgba = _hex_opacity_to_rgba(hx, op if vis else 0.0)
                raw_vals = getattr(cls, "values", None) or []
                for v in raw_vals:
                    for token in (v.split(";") if isinstance(v, str) and ";" in v else [v]):
                        key = str(token).strip()
                        if key:
                            value_map[key] = rgba
                if vis:
                    classes.append(
                        {
                            "label": lbl or ", ".join(str(v) for v in raw_vals),
                            "color": hx,
                            "opacity": round(op, 3),
                        }
                    )
        def_rgba = (0, 0, 0, 0)
        if getattr(col, "useDefaultColor", False) and getattr(col, "isDefaultColorVisible", True):
            dh, dop = cim_color_to_hex_opacity(getattr(col, "defaultColor", None))
            def_rgba = _hex_opacity_to_rgba(dh, dop)
        return {
            "kind": "unique",
            "value_map": value_map,
            "default_rgba": def_rgba,
            "classes": classes,
        }

    if "Classify" in c_type:
        breaks: list[dict[str, Any]] = []
        classes = []
        for brk in getattr(col, "classBreaks", None) or []:
            upper = float(getattr(brk, "upperBound", 0.0) or 0.0)
            lbl = str(getattr(brk, "label", "") or f"<= {upper:g}")
            hx, op = cim_color_to_hex_opacity(getattr(brk, "color", None))
            rgba = _hex_opacity_to_rgba(hx, op)
            breaks.append({"upper": upper, "rgba": rgba, "label": lbl})
            classes.append({"label": lbl, "color": hx, "opacity": round(op, 3)})
        breaks.sort(key=lambda item: item["upper"])
        return {"kind": "classify", "breaks": breaks, "classes": classes}

    if "ColorMap" in c_type:
        vals = list(getattr(col, "values", None) or [])
        cols = list(getattr(col, "colors", None) or [])
        lbls = list(getattr(col, "labels", None) or [])
        value_map = {}
        classes = []
        for idx, (val, c_obj) in enumerate(zip(vals, cols)):
            hx, op = cim_color_to_hex_opacity(c_obj)
            rgba = _hex_opacity_to_rgba(hx, op)
            lbl = str(lbls[idx]) if idx < len(lbls) and lbls[idx] else str(val)
            value_map[str(val).strip()] = rgba
            classes.append({"label": lbl, "color": hx, "opacity": round(op, 3)})
        return {"kind": "unique", "value_map": value_map, "default_rgba": (0, 0, 0, 0), "classes": classes}

    if "RGB" in c_type:
        return {
            "kind": "rgb",
            "bands": (
                int(getattr(col, "redBandIndex", 0) or 0),
                int(getattr(col, "greenBandIndex", 1) or 1),
                int(getattr(col, "blueBandIndex", 2) or 2),
            ),
            "stretch_type": str(getattr(col, "stretchType", "PercentMinimumMaximum") or "PercentMinimumMaximum"),
            "min_percent": float(getattr(col, "minPercent", 0.5) or 0.5),
            "max_percent": float(getattr(col, "maxPercent", 0.5) or 0.5),
            "gamma": float(getattr(col, "gammaValue", 1.0) or 1.0) if getattr(col, "useGammaStretch", False) else 1.0,
        }

    # Stretch (default)
    invert = bool(getattr(col, "invert", False))
    stops = extract_cim_color_ramp_stops(getattr(col, "colorRamp", None), invert=invert)
    stats = getattr(col, "stretchStats", None)
    stretch_classes = list(getattr(col, "stretchClasses", None) or [])
    cls_labels = [str(getattr(sc, "label", "") or "").strip() for sc in stretch_classes]
    legend_min_label = cls_labels[0] if cls_labels and cls_labels[0] else ""
    legend_max_label = cls_labels[-1] if len(cls_labels) >= 2 and cls_labels[-1] else ""
    return {
        "kind": "stretch",
        "stops": stops,
        "stretch_type": str(getattr(col, "stretchType", "PercentMinimumMaximum") or "PercentMinimumMaximum"),
        "min_percent": float(getattr(col, "minPercent", 0.5) or 0.5),
        "max_percent": float(getattr(col, "maxPercent", 0.5) or 0.5),
        "use_custom": bool(getattr(col, "useCustomStretchMinMax", False)),
        "custom_min": float(getattr(col, "customStretchMin", 0.0) or 0.0),
        "custom_max": float(getattr(col, "customStretchMax", 1.0) or 1.0),
        "std_dev_param": float(getattr(col, "standardDeviationParam", 2.0) or 2.0),
        "stats_min": getattr(stats, "min", None) if stats is not None else None,
        "stats_max": getattr(stats, "max", None) if stats is not None else None,
        "stats_mean": getattr(stats, "mean", None) if stats is not None else None,
        "stats_std": getattr(stats, "standardDeviation", None) if stats is not None else None,
        "legend_min_label": legend_min_label,
        "legend_max_label": legend_max_label,
        "gamma": float(getattr(col, "gammaValue", 1.0) or 1.0) if getattr(col, "useGammaStretch", False) else 1.0,
    }


def _format_scalar_label(val: float) -> str:
    if not math.isfinite(val):
        return ""
    if abs(val - round(val)) < 1e-4 and abs(val) < 1e9:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def colorize_raster_array(
    arr: Any,
    colorizer_info: dict[str, Any],
    nodata_value: float | int | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Colorize a 2D (H, W) or 3D (B, H, W) numpy raster array into uint8 RGBA + WebGIS style dict."""
    import numpy as np

    raw = np.asarray(arr)
    kind = colorizer_info.get("kind", "stretch")

    if raw.ndim == 3 and kind != "rgb":
        raw2d = raw[0]
    elif raw.ndim == 3:
        raw2d = None
    else:
        raw2d = raw

    if raw2d is not None:
        h, w = raw2d.shape
        if np.issubdtype(raw2d.dtype, np.floating):
            valid = np.isfinite(raw2d) & (np.abs(raw2d) < 1e35)
        else:
            valid = np.ones((h, w), dtype=bool)
        if nodata_value is not None:
            try:
                nd_f = float(nodata_value)
                if math.isfinite(nd_f):
                    valid &= raw2d != nodata_value
            except (TypeError, ValueError):
                pass

        rgba = np.zeros((h, w, 4), dtype=np.uint8)

        if kind == "unique":
            value_map: dict[str, tuple[int, int, int, int]] = colorizer_info.get("value_map") or {}
            default_rgba = colorizer_info.get("default_rgba") or (0, 0, 0, 0)
            if any(c != 0 for c in default_rgba):
                rgba[valid] = default_rgba
            for key_str, col_rgba in value_map.items():
                try:
                    num_val = float(key_str)
                except ValueError:
                    continue
                if np.issubdtype(raw2d.dtype, np.integer) and abs(num_val - round(num_val)) < 1e-6:
                    mask = valid & (raw2d == int(round(num_val)))
                else:
                    mask = valid & np.isclose(raw2d.astype(np.float64), num_val, rtol=0.0, atol=1e-6)
                rgba[mask] = col_rgba
            return rgba, {
                "renderer": "raster",
                "kind": "unique",
                "classes": colorizer_info.get("classes") or [],
            }

        if kind == "classify":
            breaks = colorizer_info.get("breaks") or []
            if breaks:
                uppers = np.array([b["upper"] for b in breaks], dtype=np.float64)
                palette = np.array([b["rgba"] for b in breaks], dtype=np.uint8)
                vals_f = raw2d[valid].astype(np.float64)
                cls_idx = np.searchsorted(uppers, vals_f, side="left")
                cls_idx = np.clip(cls_idx, 0, len(breaks) - 1)
                rgba[valid] = palette[cls_idx]
            return rgba, {
                "renderer": "raster",
                "kind": "classify",
                "classes": colorizer_info.get("classes") or [],
            }

        # Stretch (continuous ramp)
        stops: list[tuple[int, int, int, int]] = colorizer_info.get("stops") or [(0, 0, 0, 255), (255, 255, 255, 255)]
        valid_vals = raw2d[valid].astype(np.float64)
        if valid_vals.size == 0:
            gradient = [_rgb_to_hex(s[0], s[1], s[2]) for s in stops]
            empty_min = str(colorizer_info.get("legend_min_label") or "").strip() or "0"
            empty_max = str(colorizer_info.get("legend_max_label") or "").strip() or "1"
            return rgba, {
                "renderer": "raster",
                "kind": "stretch",
                "gradient": gradient,
                "min_label": empty_min,
                "max_label": empty_max,
            }

        data_min = float(np.min(valid_vals))
        data_max = float(np.max(valid_vals))
        st_type = str(colorizer_info.get("stretch_type") or "")

        c_min = float(colorizer_info.get("custom_min", 0.0))
        c_max = float(colorizer_info.get("custom_max", 0.0))
        if colorizer_info.get("use_custom") and c_max > c_min:
            vmin, vmax = c_min, c_max
        elif "Percent" in st_type and valid_vals.size > 16:
            p_lo = _clamp(float(colorizer_info.get("min_percent", 0.5)), 0.0, 49.0)
            p_hi = 100.0 - _clamp(float(colorizer_info.get("max_percent", 0.5)), 0.0, 49.0)
            vmin, vmax = float(np.percentile(valid_vals, p_lo)), float(np.percentile(valid_vals, p_hi))
        elif "StandardDeviation" in st_type:
            s_mean = colorizer_info.get("stats_mean")
            s_std = colorizer_info.get("stats_std")
            mean = float(s_mean if s_mean is not None else np.mean(valid_vals))
            sd = float(s_std if s_std is not None else np.std(valid_vals))
            k_sd = float(colorizer_info.get("std_dev_param", 2.0) or 2.0)
            vmin = max(data_min, mean - k_sd * sd) if sd > 0 else data_min
            vmax = min(data_max, mean + k_sd * sd) if sd > 0 else data_max
        else:
            s_min = colorizer_info.get("stats_min")
            s_max = colorizer_info.get("stats_max")
            vmin = float(s_min) if s_min is not None and math.isfinite(float(s_min)) else data_min
            vmax = float(s_max) if s_max is not None and math.isfinite(float(s_max)) else data_max

        if not math.isfinite(vmin) or not math.isfinite(vmax) or vmax <= vmin:
            vmin, vmax = data_min, (data_max if data_max > data_min else data_min + 1.0)

        norm = np.clip((valid_vals - vmin) / max(1e-12, vmax - vmin), 0.0, 1.0)
        gamma = float(colorizer_info.get("gamma", 1.0) or 1.0)
        if gamma > 0.0 and abs(gamma - 1.0) > 1e-3:
            norm = np.power(norm, 1.0 / gamma)

        x_stops = np.linspace(0.0, 1.0, len(stops))
        out_px = np.empty((valid_vals.size, 4), dtype=np.uint8)
        for ch in range(4):
            y_stops = np.array([st[ch] for st in stops], dtype=np.float64)
            out_px[:, ch] = np.clip(np.round(np.interp(norm, x_stops, y_stops)), 0, 255).astype(np.uint8)
        rgba[valid] = out_px

        gradient = [_rgb_to_hex(s[0], s[1], s[2]) for s in stops]
        st_min = colorizer_info.get("stats_min")
        st_max = colorizer_info.get("stats_max")
        min_lbl = (
            str(colorizer_info.get("legend_min_label") or "").strip()
            or (_format_scalar_label(float(st_min)) if st_min is not None and math.isfinite(float(st_min)) else "")
            or _format_scalar_label(data_min)
        )
        max_lbl = (
            str(colorizer_info.get("legend_max_label") or "").strip()
            or (_format_scalar_label(float(st_max)) if st_max is not None and math.isfinite(float(st_max)) else "")
            or _format_scalar_label(data_max)
        )
        return rgba, {
            "renderer": "raster",
            "kind": "stretch",
            "gradient": gradient,
            "min_label": min_lbl,
            "max_label": max_lbl,
        }

    # RGB multi-band (3+ bands)
    bands, h, w = raw.shape
    r_idx, g_idx, b_idx = colorizer_info.get("bands", (0, 1, 2))
    r_idx = min(max(0, r_idx), bands - 1)
    g_idx = min(max(0, g_idx), bands - 1)
    b_idx = min(max(0, b_idx), bands - 1)

    rgb_bands = [raw[r_idx], raw[g_idx], raw[b_idx]]
    valid = np.ones((h, w), dtype=bool)
    for bd in rgb_bands:
        if np.issubdtype(bd.dtype, np.floating):
            valid &= np.isfinite(bd) & (np.abs(bd) < 1e35)
        if nodata_value is not None:
            try:
                if math.isfinite(float(nodata_value)):
                    valid &= bd != nodata_value
            except (TypeError, ValueError):
                pass

    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    for out_ch, bd in enumerate(rgb_bands):
        vals_b = bd[valid].astype(np.float64)
        if vals_b.size == 0:
            continue
        if np.issubdtype(bd.dtype, np.uint8):
            rgba[..., out_ch][valid] = vals_b.astype(np.uint8)
        else:
            lo = float(np.percentile(vals_b, float(colorizer_info.get("min_percent", 0.5))))
            hi = float(np.percentile(vals_b, 100.0 - float(colorizer_info.get("max_percent", 0.5))))
            hi = hi if hi > lo else lo + 1.0
            scaled = np.clip((vals_b - lo) / (hi - lo), 0.0, 1.0) * 255.0
            rgba[..., out_ch][valid] = np.round(scaled).astype(np.uint8)
    rgba[..., 3][valid] = 255
    return rgba, {"renderer": "raster", "kind": "rgb"}


def encode_rgba_png(rgba: Any, out_path: str | Path) -> Path:
    """Encode an (H, W, 4) uint8 NumPy RGBA array cleanly to a transparent PNG file."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image  # type: ignore[import-not-found]

        Image.fromarray(rgba, mode="RGBA").save(str(target), format="PNG", optimize=True)
        return target
    except ImportError:
        pass

    import numpy as np

    arr = np.ascontiguousarray(rgba, dtype=np.uint8)
    h, w, _ = arr.shape
    raw_rows = b"".join(b"\x00" + arr[row].tobytes() for row in range(h))
    compressed = zlib.compress(raw_rows, level=6)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", compressed)
        + _chunk(b"IEND", b"")
    )
    target.write_bytes(png_bytes)
    return target


def _mercator_extent_to_wgs84_bounds(ext: Any) -> list[float]:
    earth_half = 20037508.342789244
    w = _clamp((float(ext.XMin) / earth_half) * 180.0, -180.0, 180.0)
    e = _clamp((float(ext.XMax) / earth_half) * 180.0, -180.0, 180.0)
    s_rad = 2.0 * math.atan(math.exp((float(ext.YMin) / earth_half) * math.pi)) - math.pi / 2.0
    n_rad = 2.0 * math.atan(math.exp((float(ext.YMax) / earth_half) * math.pi)) - math.pi / 2.0
    s = _clamp(s_rad * (180.0 / math.pi), -85.05112878, 85.05112878)
    n = _clamp(n_rad * (180.0 / math.pi), -85.05112878, 85.05112878)
    return [w, s, e, n]


def _pick_safe_integer_nodata(pixel_type: str, r_min: float | None, r_max: float | None) -> int | None:
    pt = (pixel_type or "").upper()
    lo = float(r_min) if r_min is not None and math.isfinite(float(r_min)) else 0.0
    hi = float(r_max) if r_max is not None and math.isfinite(float(r_max)) else 0.0
    candidates: list[int] = []
    if pt == "U8":
        candidates = [255, 0]
    elif pt == "S8":
        candidates = [-128, 127]
    elif pt == "U16":
        candidates = [65535, 0]
    elif pt == "S16":
        candidates = [-32768, 32767]
    elif pt in ("U1", "U2", "U4"):
        return None
    elif pt == "U32":
        candidates = [4294967295, 0]
    elif pt == "S32":
        candidates = [-2147483648, 2147483647]
    for cand in candidates:
        if cand < lo or cand > hi:
            return cand
    return None


def export_raster_to_webgis_png(
    arcpy_layer: Any,
    out_png_path: str | Path,
    max_dim: int = 1600,
) -> tuple[Path, list[float] | None, dict[str, Any]]:
    """Reproject an ArcPy raster layer to Web Mercator, apply its CIM colorizer, and save a transparent PNG."""
    import arcpy  # type: ignore[import-not-found]
    import numpy as np

    cim = None
    for ver in ("V3", "V2"):
        try:
            cim = arcpy_layer.getDefinition(ver)
            if cim is not None:
                break
        except Exception as exc:
            _logger.debug("CIM %s definition unavailable for raster: %s", ver, exc)
    colorizer_info = extract_raster_colorizer_from_cim(cim)
    kind = colorizer_info.get("kind", "stretch")

    ds = str(getattr(arcpy_layer, "dataSource", "") or "")
    r_src = arcpy.Raster(ds) if ds else arcpy.Raster(arcpy_layer)
    src_sr = r_src.spatialReference
    src_epsg = int(getattr(src_sr, "factoryCode", 0) or 0) if src_sr else 0
    is_discrete = kind in ("unique", "classify") or bool(r_src.isInteger)
    resampling = "NEAREST" if is_discrete else "BILINEAR"

    with tempfile.TemporaryDirectory(prefix="geosync_raster_", ignore_cleanup_errors=True) as tmp_dir:
        tmp = Path(tmp_dir)
        sr_3857 = arcpy.SpatialReference(3857)
        proj_tif: Path | None = None

        if src_epsg == 3857:
            proj_raster = r_src
        else:
            proj_tif = tmp / "reproj_3857.tif"
            cell_arg = ""
            try:
                ext_src = r_src.extent
                w_px = max(1, int(r_src.width or 1))
                h_px = max(1, int(r_src.height or 1))
                if max(w_px, h_px) > max_dim and src_sr and ext_src:
                    # Estimate 3857 span from projected extent corners via WGS 84 fallback or current units
                    proj_ext = ext_src.projectAs(sr_3857)
                    span_x = max(1.0, float(proj_ext.XMax - proj_ext.XMin))
                    span_y = max(1.0, float(proj_ext.YMax - proj_ext.YMin))
                    cell_sz = max(span_x, span_y) / float(max_dim)
                    cell_arg = f"{cell_sz:.6f} {cell_sz:.6f}"
            except Exception as exc:
                _logger.debug("Cell size estimation skipped: %s", exc)

            # CopyRaster to float/safe TIF first if integer U1/U2/U4 so NoData sentinel fits cleanly
            src_input = ds if ds else arcpy_layer
            arcpy.management.ProjectRaster(
                in_raster=src_input,
                out_raster=str(proj_tif),
                out_coor_system=sr_3857,
                resampling_type=resampling,
                cell_size=cell_arg or "#",
            )
            proj_raster = arcpy.Raster(str(proj_tif))

        proj_epsg = int(getattr(proj_raster.spatialReference, "factoryCode", 0) or 0) if proj_raster.spatialReference else 3857
        ext = proj_raster.extent
        if proj_epsg == 4326:
            bounds = [float(ext.XMin), float(ext.YMin), float(ext.XMax), float(ext.YMax)]
        else:
            bounds = _mercator_extent_to_wgs84_bounds(ext)

        is_int = bool(proj_raster.isInteger)
        nd_prop = proj_raster.noDataValue
        if not is_int:
            nd_to_pass: Any = float("nan")
            nd_filter: float | int | None = None
        else:
            if nd_prop is not None and math.isfinite(float(nd_prop)):
                nd_to_pass = int(nd_prop) if float(nd_prop).is_integer() else float(nd_prop)
                nd_filter = nd_to_pass
            else:
                sentinel = _pick_safe_integer_nodata(
                    str(getattr(proj_raster, "pixelType", "") or ""),
                    getattr(proj_raster, "minimum", None),
                    getattr(proj_raster, "maximum", None),
                )
                if sentinel is not None:
                    nd_to_pass = sentinel
                    nd_filter = sentinel
                else:
                    # Promote safely via temp copy if narrow unsigned integer (U1/U2/U4) lacks explicit NoData
                    nd_to_pass = None
                    nd_filter = None

        arr = arcpy.RasterToNumPyArray(proj_raster, nodata_to_value=nd_to_pass)
        del proj_raster
        del r_src
        gc.collect()
        if proj_tif is not None:
            try:
                arcpy.management.Delete(str(proj_tif))
            except Exception as exc:
                _logger.debug("Temporary projected raster cleanup note: %s", exc)

        # Cap oversized raster cleanly
        arr_h, arr_w = (arr.shape[1], arr.shape[2]) if arr.ndim == 3 else arr.shape
        if max(arr_h, arr_w) > max_dim:
            step = max(2, int(math.ceil(max(arr_h, arr_w) / float(max_dim))))
            arr = arr[:, ::step, ::step] if arr.ndim == 3 else arr[::step, ::step]

        # If float raster contains ArcGIS FGDB nodata mask on an un-marked integer array (very rare), ensure contiguous array
        if arr.ndim == 2 and not np.issubdtype(arr.dtype, np.floating) and colorizer_info.get("kind") == "stretch":
            arr = arr.astype(np.float64)

        rgba, style_dict = colorize_raster_array(arr, colorizer_info, nodata_value=nd_filter)
        target_png = encode_rgba_png(rgba, out_png_path)

    return target_png, bounds, style_dict


def build_webgis_layers_and_sources(
    arcpy_layers: list[Any],
    work_dir: str | Path,
    on_progress: Callable[[int, str], None] | None = None,
) -> tuple[list[WebGISLayerConfig], dict[str, Path], dict[str, Path], list[float] | None]:
    """Export selected ArcPy vector and raster layers and build WebGISLayerConfig objects."""
    work = Path(work_dir)
    src_dir = work / "sources"
    src_dir.mkdir(parents=True, exist_ok=True)

    web_layers: list[WebGISLayerConfig] = []
    geojson_sources: dict[str, Path] = {}
    image_sources: dict[str, Path] = {}
    used_pubs: set[str] = set()
    bounds_all: list[list[float]] = []

    total = max(1, len(arcpy_layers))
    for idx, lyr in enumerate(arcpy_layers):
        geom_kind = get_layer_geometry_kind(lyr)
        is_raster = geom_kind == "raster"
        if on_progress:
            pct = int(10 + ((idx + 0.5) / total) * 60)
            lbl_verb = "Export Raster PNG" if is_raster else "Export GeoJSON"
            on_progress(pct, f"{lbl_verb} : {lyr.name} ({idx + 1}/{total})")

        base_pub = sanitize_identifier(lyr.name, "layer")
        pub = base_pub
        n = 2
        while pub in used_pubs:
            pub = f"{base_pub}_{n}"
            n += 1
        used_pubs.add(pub)

        op_raw = float(getattr(lyr, "transparency", 0.0) or 0.0)
        opacity = _clamp(1.0 - op_raw / 100.0, 0.0, 1.0)

        if is_raster:
            png_path, bounds, style_dict = export_raster_to_webgis_png(lyr, src_dir / f"{pub}.png")
            image_sources[pub] = png_path
            if bounds:
                bounds_all.append(bounds)
            web_layers.append(
                WebGISLayerConfig(
                    id=f"arcpy_{idx}_{pub}",
                    name=lyr.name,
                    published_name=pub,
                    mode="image",
                    geometry_type="raster",
                    visible=True,
                    opacity=opacity,
                    group_path=[],
                    bounds=bounds,
                    data_url=f"data/{pub}.png",
                    style=style_dict,
                    fields=[],
                    feature_count=0,
                )
            )
        else:
            gj_path, bounds, fields, count = export_layer_to_geojson(lyr, src_dir / f"{pub}.geojson")
            geojson_sources[pub] = gj_path
            if bounds:
                bounds_all.append(bounds)

            style_dict = extract_layer_style(lyr, geom_kind=geom_kind)
            web_layers.append(
                WebGISLayerConfig(
                    id=f"arcpy_{idx}_{pub}",
                    name=lyr.name,
                    published_name=pub,
                    mode="geojson",
                    geometry_type=geom_kind,
                    visible=True,
                    opacity=opacity,
                    group_path=[],
                    bounds=bounds,
                    data_url=f"data/{pub}.geojson",
                    style=style_dict,
                    fields=fields,
                    feature_count=count,
                )
            )

    merged: list[float] | None = None
    if bounds_all:
        merged = [
            min(b[0] for b in bounds_all),
            min(b[1] for b in bounds_all),
            max(b[2] for b in bounds_all),
            max(b[3] for b in bounds_all),
        ]
    return web_layers, geojson_sources, image_sources, merged


def build_layer_specs(arcpy_layers: list[Any], fallback_crs: str = "EPSG:4326") -> list[LayerSpec]:
    """Build GeoServer-compatible LayerSpec items with extracted CIM SLD styles."""
    specs: list[LayerSpec] = []
    used_pubs: set[str] = set()
    for idx, lyr in enumerate(arcpy_layers):
        base_pub = sanitize_identifier(lyr.name, "layer")
        pub = base_pub
        n = 2
        while pub in used_pubs:
            pub = f"{base_pub}_{n}"
            n += 1
        used_pubs.add(pub)

        geom_kind = get_layer_geometry_kind(lyr)
        is_raster = geom_kind == "raster"
        crs_authid = get_layer_crs_authid(lyr, fallback=fallback_crs)
        op_raw = float(getattr(lyr, "transparency", 0.0) or 0.0)
        opacity = _clamp(1.0 - op_raw / 100.0, 0.0, 1.0)
        if is_raster:
            cim = None
            for ver in ("V3", "V2"):
                try:
                    cim = lyr.getDefinition(ver)
                    if cim is not None:
                        break
                except Exception as exc:
                    _logger.debug("CIM %s definition unavailable for raster %s: %s", ver, lyr.name, exc)
            colorizer_info = extract_raster_colorizer_from_cim(cim)
            style_dict = {}
            sld_xml = raster_colorizer_to_sld(colorizer_info, pub, opacity=opacity)
        else:
            style_dict = extract_layer_style(lyr, geom_kind=geom_kind)
            sld_xml = style_dict_to_sld(style_dict, pub, geom_kind, opacity=opacity)
        local_path = str(getattr(lyr, "dataSource", "") or "")

        specs.append(
            LayerSpec(
                layer_id=f"arcpy_{idx}_{pub}",
                name=lyr.name,
                published_name=pub,
                source_type="raster" if is_raster else "vector_file",
                crs_authid=crs_authid,
                geometry_type=geom_kind,
                local_path=local_path,
                style_sld=sld_xml,
                sld_version="1.1.0",
                opacity=opacity,
                visible=bool(getattr(lyr, "visible", True)),
                selected=True,
            )
        )
    return specs
