"""Pure-Python SLD high-fidelity preparation, SVG packaging, hash diff, and style rollback."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import re
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse
import xml.etree.ElementTree as ET  # nosec B405

_logger = logging.getLogger(__name__)

from .postgis_inspector import sanitize_identifier

_NS_SLD = "http://www.opengis.net/sld"
_NS_SE = "http://www.opengis.net/se"
_NS_OGC = "http://www.opengis.net/ogc"
_NS_XLINK = "http://www.w3.org/1999/xlink"

ET.register_namespace("", _NS_SLD)
ET.register_namespace("se", _NS_SE)
ET.register_namespace("ogc", _NS_OGC)
ET.register_namespace("xlink", _NS_XLINK)

_PARAM_PATTERN = re.compile(
    r"param\(\s*([a-zA-Z0-9_-]+)\s*\)(?:\s+([^\s\"';<>]+))?"
)


def _fold_name(name: str) -> str:
    """Case- and accent-insensitive key used to match SLD property names to real columns."""
    decomposed = unicodedata.normalize("NFKD", name or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()


@dataclass
class PreparedStyle:
    """Normalized SLD style with embedded SVG assets and deterministic SHA-256 hash."""

    style_name: str
    sld_xml: str
    sld_version: str
    style_hash: str
    svg_assets: dict[str, bytes] = field(default_factory=dict)
    has_labels: bool = False
    warnings: list[str] = field(default_factory=list)


@dataclass
class StyleRevision:
    """Persisted snapshot of a published style for 1-click rollback."""

    revision_id: str
    timestamp: str
    style_hash: str
    sld_xml: str
    sld_version: str
    svg_assets: dict[str, bytes] = field(default_factory=dict)
    note: str = ""


class StyleEngine:
    """Prepares QGIS SLD exports for GeoServer (SVG ZIP, opacity, labels, hash diff)."""

    @staticmethod
    def _local_tag(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    @staticmethod
    def _parse_svg_href(href: str) -> tuple[str, dict[str, str]]:
        raw = (href or "").strip()
        if not raw:
            return "", {}

        query_part = ""
        path_part = raw
        if "?" in raw:
            path_part, query_part = raw.split("?", 1)

        if path_part.lower().startswith("file://"):
            parsed = urlparse(path_part)
            path_part = unquote(parsed.path)
            # Windows file:///C:/... leaves leading slash
            if len(path_part) >= 3 and path_part[0] == "/" and path_part[2] == ":":
                path_part = path_part[1:]
        else:
            path_part = unquote(path_part)

        params: dict[str, str] = {}
        if query_part:
            for key, vals in parse_qs(query_part, keep_blank_values=False).items():
                if vals:
                    params[key] = vals[0]
        return path_part, params

    @staticmethod
    def _resolve_svg_file(path_part: str, svg_search_paths: list[str] | None) -> Path | None:
        if not path_part:
            return None
        norm = path_part.replace("\\", os.sep).replace("/", os.sep)
        direct = Path(norm)
        if direct.is_file():
            return direct

        rel_clean = path_part.lstrip("/\\")
        for base in svg_search_paths or []:
            candidate = Path(base) / rel_clean
            if candidate.is_file():
                return candidate
        return None

    @staticmethod
    def _apply_svg_params(svg_text: str, params: dict[str, str]) -> str:
        """Replace QGIS parametric placeholders `param(fill)` etc. inside SVG markup."""
        if not params and "param(" not in svg_text:
            return svg_text

        defaults = {
            "fill": "#000000",
            "fill-opacity": "1",
            "outline": "#000000",
            "outline-opacity": "1",
            "outline-width": "1",
        }

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1)
            inline_default = match.group(2)
            if key in params:
                return params[key]
            if inline_default:
                return inline_default
            return defaults.get(key, "")

        return _PARAM_PATTERN.sub(_replace, svg_text)

    @staticmethod
    def _unique_svg_filename(src_path: Path, params: dict[str, str], used_names: set[str]) -> str:
        stem = sanitize_identifier(src_path.stem, fallback="symbol")
        if params:
            param_sig = hashlib.sha256(
                json.dumps(params, sort_keys=True).encode("utf-8")
            ).hexdigest()[:6]
            candidate = f"{stem}_{param_sig}.svg"
        else:
            candidate = f"{stem}.svg"
        idx = 2
        while candidate in used_names:
            candidate = f"{stem}_{idx}.svg"
            idx += 1
        used_names.add(candidate)
        return candidate

    def _apply_layer_opacity(self, root: ET.Element, opacity: float) -> None:
        factor = max(0.0, min(1.0, float(opacity)))
        if factor >= 0.999:
            return

        for elem in root.iter():
            tag = self._local_tag(elem.tag)
            if tag not in ("Fill", "Stroke"):
                continue

            ns = elem.tag.split("}", 1)[0][1:] if "}" in elem.tag else _NS_SE
            param_tag = f"{{{ns}}}SvgParameter" if ns == _NS_SE else f"{{{ns}}}CssParameter"
            target_param = "fill-opacity" if tag == "Fill" else "stroke-opacity"

            found = False
            for child in list(elem):
                if self._local_tag(child.tag) in ("SvgParameter", "CssParameter"):
                    if child.attrib.get("name") == target_param:
                        try:
                            cur = float((child.text or "1").strip())
                        except ValueError:
                            cur = 1.0
                        child.text = f"{round(cur * factor, 4):g}"
                        found = True
            if not found:
                new_param = ET.SubElement(elem, param_tag, {"name": target_param})
                new_param.text = f"{round(factor, 4):g}"

    def _enhance_label_vendor_options(self, root: ET.Element) -> None:
        """Inject GeoServer label deduplication VendorOptions inside TextSymbolizers when absent."""
        defaults = (
            ("partials", "false"),
            ("group", "yes"),
            ("labelAllGroup", "false"),
        )
        for ts in root.iter():
            if self._local_tag(ts.tag) != "TextSymbolizer":
                continue
            ns = ts.tag.split("}", 1)[0][1:] if "}" in ts.tag else _NS_SE
            vo_tag = f"{{{ns}}}VendorOption" if ns else "VendorOption"
            existing = {
                ch.attrib.get("name", "")
                for ch in list(ts)
                if self._local_tag(ch.tag) == "VendorOption"
            }
            for opt_name, opt_val in defaults:
                if opt_name not in existing:
                    el = ET.SubElement(ts, vo_tag, {"name": opt_name})
                    el.text = opt_val

    @staticmethod
    def _build_dense_brush_svg(level: int, fill_hex: str, fill_opacity: float) -> str:
        """Build a 12x12 tileable SVG stipple pattern matching Qt Dense1..Dense7."""
        lvl = max(1, min(7, int(level)))
        step = max(2, 9 - lvl)
        op_attr = f' fill-opacity="{round(max(0.0, min(1.0, fill_opacity)), 3):g}"' if fill_opacity < 0.999 else ""
        rects: list[str] = []
        for y in range(0, 12, step):
            x_start = 0 if (y // step) % 2 == 0 else max(1, step // 2)
            for x in range(x_start, 12, step):
                rects.append(f'<rect x="{x}" y="{y}" width="1.5" height="1.5" fill="{fill_hex}"{op_attr}/>')
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
            + "".join(rects)
            + "</svg>"
        )

    @staticmethod
    def _build_shape_marker_svg(
        shape_name: str,
        fill_hex: str,
        fill_opacity: float,
        stroke_hex: str,
        stroke_width: float,
        stroke_opacity: float,
    ) -> str:
        """Build a 24x24 vector SVG for QGIS markers missing from GeoServer SLD."""
        shapes = {
            "diamond": '<polygon points="12,2 22,12 12,22 2,12"',
            "pentagon": '<polygon points="12,2 21.5,9 17.9,20.5 6.1,20.5 2.5,9"',
            "hexagon": '<polygon points="12,2 20.7,7 20.7,17 12,22 3.3,17 3.3,7"',
            "half_square": '<rect x="2" y="2" width="10" height="20"',
            "quarter_square": '<rect x="12" y="2" width="10" height="10"',
            "quarter_circle": '<path d="M12,12 L12,2 A10,10 0 0,1 22,12 Z"',
            "semi_circle": '<path d="M2,12 A10,10 0 0,1 22,12 Z"',
            "right_half_triangle": '<polygon points="12,2 22,20 12,20"',
            "left_half_triangle": '<polygon points="12,2 12,20 2,20"',
            "cross_fill": '<polygon points="9,2 15,2 15,9 22,9 22,15 15,15 15,22 9,22 9,15 2,15 2,9 9,9"',
        }
        geom_tag = shapes.get(shape_name, shapes["diamond"])
        f_op = round(max(0.0, min(1.0, fill_opacity)), 3)
        s_op = round(max(0.0, min(1.0, stroke_opacity)), 3)
        sw = max(0.0, float(stroke_width))
        paint = (
            f' fill="{fill_hex}" fill-opacity="{f_op:g}"'
            f' stroke="{stroke_hex}" stroke-width="{sw:g}" stroke-opacity="{s_op:g}"'
            ' stroke-linejoin="round"/>'
        )
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24">'
            + geom_tag
            + paint
            + "</svg>"
        )

    def _extract_mark_paint(self, mark_elem: ET.Element) -> tuple[str, float, str, float, float]:
        """Extract (fill_hex, fill_opacity, stroke_hex, stroke_width, stroke_opacity) from a Mark."""
        fill_hex, fill_op = "#000000", 1.0
        stroke_hex, stroke_w, stroke_op = "#000000", 1.0, 1.0
        has_fill = False
        has_stroke = False
        for ch in list(mark_elem):
            tag = self._local_tag(ch.tag)
            if tag == "Fill":
                has_fill = True
                for p in list(ch):
                    if self._local_tag(p.tag) in ("SvgParameter", "CssParameter"):
                        pname = p.attrib.get("name", "")
                        if pname == "fill" and p.text:
                            fill_hex = p.text.strip()
                        elif pname == "fill-opacity" and p.text:
                            try:
                                fill_op = float(p.text.strip())
                            except ValueError as exc:
                                _logger.debug("Invalid fill-opacity in Mark: %s", exc)
            elif tag == "Stroke":
                has_stroke = True
                for p in list(ch):
                    if self._local_tag(p.tag) in ("SvgParameter", "CssParameter"):
                        pname = p.attrib.get("name", "")
                        if pname == "stroke" and p.text:
                            stroke_hex = p.text.strip()
                        elif pname == "stroke-width" and p.text:
                            try:
                                stroke_w = float(p.text.strip())
                            except ValueError as exc:
                                _logger.debug("Invalid stroke-width in Mark: %s", exc)
                        elif pname == "stroke-opacity" and p.text:
                            try:
                                stroke_op = float(p.text.strip())
                            except ValueError as exc:
                                _logger.debug("Invalid stroke-opacity in Mark: %s", exc)
        if not has_fill and has_stroke:
            fill_op = 0.0
        if not has_stroke:
            stroke_w = 0.0
            stroke_op = 0.0
        return fill_hex, fill_op, stroke_hex, stroke_w, stroke_op

    def _extract_rotation_deg(self, graphic_elem: ET.Element) -> tuple[ET.Element | None, float | None]:
        """Return (Rotation element, parsed angle in degrees) inside a Graphic element."""
        for ch in list(graphic_elem):
            if self._local_tag(ch.tag) != "Rotation":
                continue
            raw_txt = (ch.text or "").strip()
            if not raw_txt:
                for sub in list(ch):
                    if sub.text and sub.text.strip():
                        raw_txt = sub.text.strip()
                        break
            try:
                return ch, float(raw_txt)
            except (TypeError, ValueError):
                return ch, None
        return None, None

    def _scale_graphic_size(
        self,
        graphic_elem: ET.Element,
        factor: float,
        default_size: float | None = None,
    ) -> None:
        """Scale an existing Graphic/Size by factor or insert a default Size if missing."""
        ns = graphic_elem.tag.split("}", 1)[0][1:] if "}" in graphic_elem.tag else _NS_SE
        size_elem = next(
            (ch for ch in list(graphic_elem) if self._local_tag(ch.tag) == "Size"),
            None,
        )
        if size_elem is not None:
            raw_txt = (size_elem.text or "").strip()
            if raw_txt:
                try:
                    val = float(raw_txt) * float(factor)
                    size_elem.text = f"{round(val, 2):g}"
                    return
                except ValueError as exc:
                    _logger.debug("Unable to scale non-numeric Graphic/Size '%s': %s", raw_txt, exc)
                    return
        elif default_size is not None:
            size_elem = ET.SubElement(graphic_elem, f"{{{ns}}}Size" if ns else "Size")
            size_elem.text = f"{round(float(default_size), 2):g}"

    def _replace_mark_with_svg(
        self,
        graphic_elem: ET.Element,
        mark_elem: ET.Element,
        svg_prefix: str,
        svg_text: str,
        svg_assets: dict[str, bytes],
        used_names: set[str],
        default_size: float = 14.0,
    ) -> None:
        """Embed a synthesized SVG into svg_assets and replace <Mark> with <ExternalGraphic>."""
        ns = graphic_elem.tag.split("}", 1)[0][1:] if "}" in graphic_elem.tag else _NS_SE
        sig = hashlib.sha256(svg_text.encode("utf-8")).hexdigest()[:6]
        fname = f"{sanitize_identifier(svg_prefix)}_{sig}.svg"
        idx = 2
        while fname in used_names and svg_assets.get(fname) != svg_text.encode("utf-8"):
            fname = f"{sanitize_identifier(svg_prefix)}_{sig}_{idx}.svg"
            idx += 1
        used_names.add(fname)
        svg_assets[fname] = svg_text.encode("utf-8")

        children = list(graphic_elem)
        insert_pos = children.index(mark_elem) if mark_elem in children else len(children)
        graphic_elem.remove(mark_elem)

        eg_tag = f"{{{ns}}}ExternalGraphic" if ns else "ExternalGraphic"
        or_tag = f"{{{ns}}}OnlineResource" if ns else "OnlineResource"
        fmt_tag = f"{{{ns}}}Format" if ns else "Format"
        eg = ET.Element(eg_tag)
        ET.SubElement(
            eg,
            or_tag,
            {f"{{{_NS_XLINK}}}type": "simple", f"{{{_NS_XLINK}}}href": fname},
        )
        fmt_el = ET.SubElement(eg, fmt_tag)
        fmt_el.text = "image/svg+xml"
        graphic_elem.insert(insert_pos, eg)
        self._scale_graphic_size(graphic_elem, 1.0, default_size=default_size)

    def _normalize_geoserver_marks(
        self,
        root: ET.Element,
        svg_assets: dict[str, bytes],
        used_names: set[str],
        standalone_sld: bool = False,
    ) -> None:
        """Normalize QGIS WellKnownName hatches, brushes, and shapes for GeoServer/GeoNode SLD."""
        parent_map = {child: parent for parent in root.iter() for child in parent}
        direct_aliases = {
            "slash": "shape://slash",
            "backslash": "shape://backslash",
            "plus": "shape://plus",
            "times": "shape://times",
            "line": "shape://vertline",
            "dot": "shape://dot",
            "arrowhead": "shape://oarrow",
            "filled_arrowhead": "shape://carrow",
            "cross2": "x",
            "equilateral_triangle": "triangle",
            "regular_star": "star",
        }
        standalone_shapes = {
            "diamond": ("square", 45),
            "cross_fill": ("cross", None),
            "pentagon": ("circle", None),
            "hexagon": ("circle", None),
            "semi_circle": ("circle", None),
            "quarter_circle": ("circle", None),
            "half_square": ("square", None),
            "quarter_square": ("square", None),
            "right_half_triangle": ("triangle", None),
            "left_half_triangle": ("triangle", None),
        }
        custom_shapes = set(standalone_shapes.keys())

        for graphic in list(root.iter()):
            if self._local_tag(graphic.tag) != "Graphic":
                continue
            parent_el = parent_map.get(graphic)
            in_graphic_fill = parent_el is not None and self._local_tag(parent_el.tag) == "GraphicFill"
            mark_elem = next((ch for ch in list(graphic) if self._local_tag(ch.tag) == "Mark"), None)
            if mark_elem is None:
                continue
            wkn_elem = next((ch for ch in list(mark_elem) if self._local_tag(ch.tag) == "WellKnownName"), None)
            if wkn_elem is None or not wkn_elem.text:
                continue
            wkn = wkn_elem.text.strip().lower()

            if wkn in ("horline", "shape://horline", "vertline", "shape://vertline"):
                is_horiz = "horline" in wkn
                rot_elem, angle = self._extract_rotation_deg(graphic)
                if angle is not None:
                    ang_mod = angle % 180.0
                    if abs(ang_mod - 45.0) <= 3.0:
                        wkn_elem.text = "shape://slash" if is_horiz else "shape://backslash"
                        if rot_elem is not None:
                            graphic.remove(rot_elem)
                        self._scale_graphic_size(graphic, 1.4142, default_size=10.0)
                    elif abs(ang_mod - 135.0) <= 3.0:
                        wkn_elem.text = "shape://backslash" if is_horiz else "shape://slash"
                        if rot_elem is not None:
                            graphic.remove(rot_elem)
                        self._scale_graphic_size(graphic, 1.4142, default_size=10.0)
                    elif abs(ang_mod - 90.0) <= 3.0:
                        wkn_elem.text = "shape://vertline" if is_horiz else "shape://horline"
                        if rot_elem is not None:
                            graphic.remove(rot_elem)
                    elif ang_mod <= 3.0 or abs(ang_mod - 180.0) <= 3.0:
                        wkn_elem.text = "shape://horline" if is_horiz else "shape://vertline"
                        if rot_elem is not None:
                            graphic.remove(rot_elem)
                    else:
                        wkn_elem.text = "shape://horline" if is_horiz else "shape://vertline"
                else:
                    wkn_elem.text = "shape://horline" if is_horiz else "shape://vertline"
                continue

            if wkn in direct_aliases:
                wkn_elem.text = direct_aliases[wkn]
                continue

            if in_graphic_fill and wkn == "x":
                wkn_elem.text = "shape://times"
                self._scale_graphic_size(graphic, 1.0, default_size=10.0)
                continue

            if in_graphic_fill and wkn == "cross":
                wkn_elem.text = "shape://plus"
                self._scale_graphic_size(graphic, 1.0, default_size=10.0)
                continue

            if wkn.startswith("brush://dense"):
                if standalone_sld:
                    wkn_elem.text = "shape://dot"
                    self._scale_graphic_size(graphic, 1.0, default_size=8.0)
                    continue
                try:
                    lvl = int(wkn.replace("brush://dense", ""))
                except ValueError:
                    lvl = 4
                fill_hex, fill_op, _, _, _ = self._extract_mark_paint(mark_elem)
                svg_txt = self._build_dense_brush_svg(lvl, fill_hex, fill_op)
                self._replace_mark_with_svg(
                    graphic, mark_elem, f"dense{lvl}", svg_txt, svg_assets, used_names, default_size=12.0
                )
                continue

            if wkn in custom_shapes:
                if standalone_sld:
                    mapped_wkn, rot_deg = standalone_shapes[wkn]
                    wkn_elem.text = mapped_wkn
                    if rot_deg is not None:
                        existing_rot, _ = self._extract_rotation_deg(graphic)
                        if existing_rot is None:
                            ns = graphic.tag.split("}", 1)[0][1:] if "}" in graphic.tag else _NS_SE
                            rot_el = ET.SubElement(graphic, f"{{{ns}}}Rotation" if ns else "Rotation")
                            rot_el.text = str(rot_deg)
                    continue
                fill_hex, fill_op, stroke_hex, stroke_w, stroke_op = self._extract_mark_paint(mark_elem)
                svg_txt = self._build_shape_marker_svg(
                    wkn, fill_hex, fill_op, stroke_hex, stroke_w, stroke_op
                )
                self._replace_mark_with_svg(
                    graphic, mark_elem, wkn, svg_txt, svg_assets, used_names, default_size=12.0
                )

    def _replace_external_svg_with_mark(self, graphic: ET.Element, eg: ET.Element, params: dict[str, str]) -> None:
        """Replace an ExternalGraphic SVG reference with a standalone SLD <Mark>."""
        ns = graphic.tag.split("}", 1)[0][1:] if "}" in graphic.tag else _NS_SE
        p_tag = f"{{{ns}}}SvgParameter" if ns == _NS_SE else f"{{{ns}}}CssParameter"
        children = list(graphic)
        insert_pos = children.index(eg) if eg in children else len(children)
        graphic.remove(eg)

        mark = ET.Element(f"{{{ns}}}Mark" if ns else "Mark")
        wkn = ET.SubElement(mark, f"{{{ns}}}WellKnownName" if ns else "WellKnownName")
        wkn.text = "circle"
        fill_col = params.get("fill") or "#3B82F6"
        if re.fullmatch(r"#[0-9a-fA-F]{6}", fill_col):
            fill_el = ET.SubElement(mark, f"{{{ns}}}Fill" if ns else "Fill")
            fp = ET.SubElement(fill_el, p_tag, {"name": "fill"})
            fp.text = fill_col
            if params.get("fill-opacity"):
                fop = ET.SubElement(fill_el, p_tag, {"name": "fill-opacity"})
                fop.text = str(params["fill-opacity"])
        out_col = params.get("outline")
        if out_col and re.fullmatch(r"#[0-9a-fA-F]{6}", out_col):
            st_el = ET.SubElement(mark, f"{{{ns}}}Stroke" if ns else "Stroke")
            sp = ET.SubElement(st_el, p_tag, {"name": "stroke"})
            sp.text = out_col
            sw = ET.SubElement(st_el, p_tag, {"name": "stroke-width"})
            sw.text = str(params.get("outline-width") or "1")
        graphic.insert(insert_pos, mark)
        self._scale_graphic_size(graphic, 1.0, default_size=10.0)

    def _sanitize_sld_strokes(self, root: ET.Element) -> None:
        """Normalize stroke-dasharray/stroke-width, convert GraphicStroke Gap, and drop empty Rules."""
        line_only_marks = {
            "shape://vertline",
            "shape://horline",
            "shape://slash",
            "shape://backslash",
            "shape://plus",
            "shape://times",
        }
        # Normalize GraphicStroke <Gap>/<InitialGap> into GeoServer stroke-dasharray and strip stray <Fill>
        for stroke in root.iter():
            if self._local_tag(stroke.tag) != "Stroke":
                continue
            gs = next((ch for ch in list(stroke) if self._local_tag(ch.tag) == "GraphicStroke"), None)
            if gs is None:
                continue
            ns = stroke.tag.split("}", 1)[0][1:] if "}" in stroke.tag else _NS_SE
            p_tag = f"{{{ns}}}SvgParameter" if ns == _NS_SE else f"{{{ns}}}CssParameter"

            gap_val: float | None = None
            for child in list(gs):
                lt = self._local_tag(child.tag)
                if lt in ("Gap", "InitialGap"):
                    if lt == "Gap":
                        raw_txt = (child.text or "").strip()
                        if not raw_txt:
                            for sub in child.iter():
                                if sub.text and sub.text.strip():
                                    raw_txt = sub.text.strip()
                                    break
                        try:
                            gap_val = float(raw_txt)
                        except (TypeError, ValueError):
                            gap_val = None
                    gs.remove(child)

            wkn_val = ""
            size_val = 6.0
            for el in gs.iter():
                lt = self._local_tag(el.tag)
                if lt == "WellKnownName" and el.text:
                    wkn_val = el.text.strip().lower()
                elif lt == "Size" and el.text:
                    try:
                        size_val = max(1.0, float(el.text.strip()))
                    except (TypeError, ValueError):
                        size_val = 6.0

            if wkn_val in line_only_marks:
                for mark in gs.iter():
                    if self._local_tag(mark.tag) != "Mark":
                        continue
                    for ch in list(mark):
                        if self._local_tag(ch.tag) == "Fill":
                            mark.remove(ch)

            if gap_val is not None and gap_val > 0.0:
                existing_dash = next(
                    (
                        ch
                        for ch in list(stroke)
                        if self._local_tag(ch.tag) in ("SvgParameter", "CssParameter")
                        and ch.attrib.get("name") == "stroke-dasharray"
                    ),
                    None,
                )
                if existing_dash is None:
                    dash_on = 2.0 if wkn_val in ("shape://vertline", "shape://horline") else max(2.0, round(size_val, 2))
                    dash_gap = max(1.0, round(gap_val, 2))
                    dash_el = ET.SubElement(stroke, p_tag, {"name": "stroke-dasharray"})
                    dash_el.text = f"{dash_on:g} {dash_gap:g}"

        for elem in root.iter():
            tag = self._local_tag(elem.tag)
            if tag in ("SvgParameter", "CssParameter"):
                pname = elem.attrib.get("name")
                if pname == "stroke-dasharray" and elem.text:
                    tokens = [t.strip() for t in elem.text.replace(",", " ").split() if t.strip()]
                    cleaned: list[str] = []
                    for tok in tokens:
                        try:
                            val = float(tok)
                            cleaned.append(f"{round(max(0.5, val), 3):g}")
                        except ValueError:
                            cleaned.append("2")
                    if cleaned:
                        elem.text = " ".join(cleaned)
                elif pname == "stroke-width" and elem.text:
                    try:
                        val = float(elem.text.strip())
                        if val < 0.5:
                            elem.text = "0.5"
                    except ValueError as exc:
                        _logger.debug("Skipping non-numeric stroke-width '%s': %s", elem.text, exc)

        # Remove empty <Stroke> elements that have no parameters and remove <Rule> lacking symbolizers
        for parent in root.iter():
            for child in list(parent):
                if self._local_tag(child.tag) == "Stroke" and len(list(child)) == 0:
                    parent.remove(child)
        for parent in root.iter():
            if self._local_tag(parent.tag) != "FeatureTypeStyle":
                continue
            for child in list(parent):
                if self._local_tag(child.tag) != "Rule":
                    continue
                has_sym = any(
                    self._local_tag(sub.tag).endswith("Symbolizer")
                    for sub in child.iter()
                )
                if not has_sym:
                    parent.remove(child)

    def _align_property_names(self, root: ET.Element, attribute_names: list[str]) -> list[str]:
        """Rewrite SLD PropertyName values to the exact column names published in GeoServer.

        GeoServer matches attribute names case-sensitively, whereas QGIS field names
        (e.g. "NOM", "Région") often differ from PostGIS columns ("nom", "région").
        """
        warnings: list[str] = []
        if not attribute_names:
            return warnings

        exact = set(attribute_names)
        by_casefold: dict[str, list[str]] = {}
        by_folded: dict[str, list[str]] = {}
        for name in attribute_names:
            by_casefold.setdefault(name.casefold(), []).append(name)
            by_folded.setdefault(_fold_name(name), []).append(name)

        reported: set[str] = set()
        for elem in root.iter():
            if self._local_tag(elem.tag) != "PropertyName" or not elem.text:
                continue
            raw = elem.text.strip()
            if not raw or any(ch in raw for ch in "@/(:"):
                continue
            if raw in exact:
                continue
            candidates = by_casefold.get(raw.casefold(), [])
            if len(candidates) != 1:
                candidates = by_folded.get(_fold_name(raw), [])
            if len(candidates) == 1:
                elem.text = candidates[0]
            elif raw not in reported:
                reported.add(raw)
                warnings.append(f"Attribut SLD '{raw}' introuvable dans la couche")
        return warnings

    def prepare_sld(
        self,
        raw_sld_xml: str,
        published_name: str,
        sld_version: str = "1.1.0",
        layer_opacity: float = 1.0,
        svg_search_paths: list[str] | None = None,
        layer_attributes: list[str] | None = None,
        standalone_sld: bool = False,
    ) -> PreparedStyle:
        """Normalize SLD XML, embed local parametric SVGs, apply opacity, and compute hash."""
        style_name = f"{sanitize_identifier(published_name)}_style"
        warnings: list[str] = []

        if not raw_sld_xml or not raw_sld_xml.strip():
            empty_hash = hashlib.sha256(b"").hexdigest()
            return PreparedStyle(
                style_name=style_name,
                sld_xml="",
                sld_version=sld_version,
                style_hash=empty_hash,
            )

        try:
            upper_head = raw_sld_xml[:2048].upper()
            if "<!DOCTYPE" in upper_head or "<!ENTITY" in upper_head:
                raise ET.ParseError("XML DTD/Entity declarations are disallowed in SLD input")
            root = ET.fromstring(raw_sld_xml)  # nosec B314
        except ET.ParseError as exc:
            warnings.append(f"SLD XML non parseable ({exc}) ; envoi brut conservé.")
            raw_hash = hashlib.sha256(raw_sld_xml.encode("utf-8")).hexdigest()
            return PreparedStyle(
                style_name=style_name,
                sld_xml=raw_sld_xml,
                sld_version=sld_version,
                style_hash=raw_hash,
                has_labels=("TextSymbolizer" in raw_sld_xml),
                warnings=warnings,
            )

        # Update NamedLayer Name to match published_name
        pub_id = sanitize_identifier(published_name)
        for named_layer in root.iter():
            if self._local_tag(named_layer.tag) == "NamedLayer":
                for child in named_layer:
                    if self._local_tag(child.tag) == "Name":
                        child.text = pub_id
                        break

        # Resolve and embed local SVGs inside Graphic elements
        svg_assets: dict[str, bytes] = {}
        used_names: set[str] = set()
        xlink_href_attr = f"{{{_NS_XLINK}}}href"

        for parent_elem in root.iter():
            if self._local_tag(parent_elem.tag) != "Graphic":
                continue

            ext_graphics = [
                ch for ch in list(parent_elem) if self._local_tag(ch.tag) == "ExternalGraphic"
            ]
            if not ext_graphics:
                continue

            embedded_one = False
            for eg in ext_graphics:
                online = next(
                    (c for c in eg if self._local_tag(c.tag) == "OnlineResource"),
                    None,
                )
                if online is None:
                    continue
                href = online.attrib.get(xlink_href_attr) or online.attrib.get("href") or ""
                if ".svg" not in href.lower():
                    continue

                if embedded_one:
                    # Remove redundant fallback ExternalGraphic once primary SVG is embedded
                    parent_elem.remove(eg)
                    continue

                path_part, params = self._parse_svg_href(href)
                if standalone_sld:
                    if not embedded_one:
                        self._replace_external_svg_with_mark(parent_elem, eg, params)
                        embedded_one = True
                    else:
                        parent_elem.remove(eg)
                    continue
                svg_file = self._resolve_svg_file(path_part, svg_search_paths)
                if svg_file is None:
                    warnings.append(f"Icône SVG introuvable localement : {path_part}")
                    continue

                try:
                    raw_svg = svg_file.read_text(encoding="utf-8", errors="replace")
                    resolved_svg = self._apply_svg_params(raw_svg, params)
                    asset_name = self._unique_svg_filename(svg_file, params, used_names)
                    svg_assets[asset_name] = resolved_svg.encode("utf-8")
                    if xlink_href_attr in online.attrib:
                        online.attrib[xlink_href_attr] = asset_name
                    else:
                        online.attrib["href"] = asset_name
                    embedded_one = True
                except OSError as exc:
                    warnings.append(f"Lecture SVG impossible ({svg_file}) : {exc}")

        # Normalize QGIS WellKnownName hatches, brushes & custom shapes for GeoServer/GeoNode SLD
        self._normalize_geoserver_marks(root, svg_assets, used_names, standalone_sld=standalone_sld)
        self._sanitize_sld_strokes(root)
        if layer_attributes:
            warnings.extend(self._align_property_names(root, list(layer_attributes)))

        # Apply global layer opacity if < 1.0 and clean GeoServer label deduplication options
        self._apply_layer_opacity(root, layer_opacity)
        self._enhance_label_vendor_options(root)

        has_labels = any(self._local_tag(el.tag) == "TextSymbolizer" for el in root.iter())
        normalized_xml = ET.tostring(root, encoding="unicode")
        if not normalized_xml.lstrip().startswith("<?xml"):
            normalized_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + normalized_xml

        # Deterministic SHA-256 hash covering XML + embedded SVG assets + SLD version
        hasher = hashlib.sha256()
        hasher.update(sld_version.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(normalized_xml.encode("utf-8"))
        for fname in sorted(svg_assets):
            hasher.update(b"\x00")
            hasher.update(fname.encode("utf-8"))
            hasher.update(b":")
            hasher.update(svg_assets[fname])

        return PreparedStyle(
            style_name=style_name,
            sld_xml=normalized_xml,
            sld_version=sld_version,
            style_hash=hasher.hexdigest(),
            svg_assets=svg_assets,
            has_labels=has_labels,
            warnings=warnings,
        )

    def align_sld_for_dataset(
        self,
        sld_xml: str,
        dataset_name: str = "",
        attribute_names: list[str] | None = None,
        standalone_sld: bool = False,
    ) -> str:
        """Align NamedLayer Name, PropertyName casing/accents, and SVG marks for a target dataset."""
        if not sld_xml or not sld_xml.strip():
            return sld_xml
        try:
            upper_head = sld_xml[:2048].upper()
            if "<!DOCTYPE" in upper_head or "<!ENTITY" in upper_head:
                return sld_xml
            root = ET.fromstring(sld_xml)  # nosec B314
        except ET.ParseError:
            return sld_xml

        if dataset_name:
            for named_layer in root.iter():
                if self._local_tag(named_layer.tag) == "NamedLayer":
                    for child in named_layer:
                        if self._local_tag(child.tag) == "Name":
                            child.text = dataset_name.strip()
                            break

        if standalone_sld:
            xlink_href_attr = f"{{{_NS_XLINK}}}href"
            for parent_elem in root.iter():
                if self._local_tag(parent_elem.tag) != "Graphic":
                    continue
                ext_graphics = [
                    ch for ch in list(parent_elem) if self._local_tag(ch.tag) == "ExternalGraphic"
                ]
                replaced = False
                for eg in ext_graphics:
                    online = next(
                        (c for c in eg if self._local_tag(c.tag) == "OnlineResource"),
                        None,
                    )
                    href = ""
                    if online is not None:
                        href = online.attrib.get(xlink_href_attr) or online.attrib.get("href") or ""
                    if ".svg" in href.lower() or href.lower().startswith("file:") or (href and "://" not in href):
                        if not replaced:
                            _, params = self._parse_svg_href(href)
                            self._replace_external_svg_with_mark(parent_elem, eg, params)
                            replaced = True
                        else:
                            parent_elem.remove(eg)
            self._normalize_geoserver_marks(root, {}, set(), standalone_sld=True)

        self._sanitize_sld_strokes(root)
        if attribute_names:
            self._align_property_names(root, list(attribute_names))

        out_xml = ET.tostring(root, encoding="unicode")
        if not out_xml.lstrip().startswith("<?xml"):
            out_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + out_xml
        return out_xml

    @staticmethod
    def build_style_zip(
        style_name: str,
        sld_xml: str,
        svg_assets: dict[str, bytes] | None = None,
    ) -> bytes:
        """Build an in-memory GeoServer style ZIP containing the SLD and SVG icons."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f"{style_name}.sld", sld_xml.encode("utf-8"))
            for fname, payload in sorted((svg_assets or {}).items()):
                zf.writestr(fname, payload)
        return buf.getvalue()


class StyleHistoryStore:
    """Persists the last N SLD revisions per (workspace, layer) for 1-click rollback."""

    def __init__(self, storage_dir: str | Path, max_revisions: int = 5) -> None:
        self.storage_dir = Path(storage_dir)
        self.max_revisions = max(1, int(max_revisions))

    def _history_file(self, workspace: str, layer_name: str) -> Path:
        ws_id = sanitize_identifier(workspace, "default")
        lyr_id = sanitize_identifier(layer_name, "layer")
        return self.storage_dir / ws_id / f"{lyr_id}.json"

    def _load_raw(self, workspace: str, layer_name: str) -> list[StyleRevision]:
        path = self._history_file(workspace, layer_name)
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        revisions: list[StyleRevision] = []
        for item in data if isinstance(data, list) else []:
            assets: dict[str, bytes] = {}
            for k, v in (item.get("svg_assets_b64") or {}).items():
                try:
                    assets[str(k)] = base64.b64decode(v.encode("ascii"))
                except Exception as exc:
                    _logger.debug("Skipping invalid base64 SVG asset %s in history: %s", k, exc)
                    continue
            revisions.append(
                StyleRevision(
                    revision_id=str(item.get("revision_id", "")),
                    timestamp=str(item.get("timestamp", "")),
                    style_hash=str(item.get("style_hash", "")),
                    sld_xml=str(item.get("sld_xml", "")),
                    sld_version=str(item.get("sld_version", "1.1.0")),
                    svg_assets=assets,
                    note=str(item.get("note", "")),
                )
            )
        return revisions

    def _save_raw(self, workspace: str, layer_name: str, revisions: list[StyleRevision]) -> None:
        path = self._history_file(workspace, layer_name)
        path.parent.mkdir(parents=True, exist_ok=True)
        serialized = []
        for rev in revisions[: self.max_revisions]:
            serialized.append(
                {
                    "revision_id": rev.revision_id,
                    "timestamp": rev.timestamp,
                    "style_hash": rev.style_hash,
                    "sld_xml": rev.sld_xml,
                    "sld_version": rev.sld_version,
                    "svg_assets_b64": {
                        k: base64.b64encode(v).decode("ascii")
                        for k, v in rev.svg_assets.items()
                    },
                    "note": rev.note,
                }
            )
        path.write_text(json.dumps(serialized, ensure_ascii=False, indent=2), encoding="utf-8")

    def record(
        self,
        workspace: str,
        layer_name: str,
        prepared: PreparedStyle,
        note: str = "",
    ) -> StyleRevision:
        """Record a new style revision (deduplicates consecutive identical hashes)."""
        existing = self._load_raw(workspace, layer_name)
        if existing and existing[0].style_hash == prepared.style_hash:
            return existing[0]

        rev = StyleRevision(
            revision_id=uuid.uuid4().hex[:12],
            timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            style_hash=prepared.style_hash,
            sld_xml=prepared.sld_xml,
            sld_version=prepared.sld_version,
            svg_assets=dict(prepared.svg_assets),
            note=note,
        )
        updated = [rev, *existing][: self.max_revisions]
        self._save_raw(workspace, layer_name, updated)
        return rev

    def list_revisions(self, workspace: str, layer_name: str) -> list[StyleRevision]:
        """Return revisions newest-first."""
        return self._load_raw(workspace, layer_name)

    def get_revision(
        self,
        workspace: str,
        layer_name: str,
        revision_id: str,
    ) -> StyleRevision | None:
        for rev in self._load_raw(workspace, layer_name):
            if rev.revision_id == revision_id:
                return rev
        return None

    def get_latest_hash(self, workspace: str, layer_name: str) -> str:
        revs = self._load_raw(workspace, layer_name)
        return revs[0].style_hash if revs else ""

    def clear_layer(self, workspace: str, layer_name: str) -> None:
        path = self._history_file(workspace, layer_name)
        if path.is_file():
            path.unlink()
