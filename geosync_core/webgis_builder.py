"""Pure-Python interactive MapLibre GL JS WebGIS bundle generator.

Produces a complete, self-contained static web application (index.html, app.js,
style.css, config.json, and optional data/*.geojson) supporting both:
- Standalone zero-GeoServer mode (24/7 static hosting on Cloudflare Pages / LAN)
- GeoServer Live mode (WMS + GetFeatureInfo + GetLegendGraphic + SSE auto-refresh)
"""

from __future__ import annotations

import base64
import gzip
import html
import json
import math
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import asdict
from pathlib import Path

from .models import WebGISProjectConfig
from .postgis_inspector import sanitize_identifier
from .webgis_layout_export import render_layout_export_js
from .webgis_leaflet import LEAFLET_CSS_URL, LEAFLET_JS_URL, render_leaflet_js

MAPLIBRE_VERSION = "4.7.1"
MAPLIBRE_CSS_URL = f"https://unpkg.com/maplibre-gl@{MAPLIBRE_VERSION}/dist/maplibre-gl.css"
MAPLIBRE_JS_URL = f"https://unpkg.com/maplibre-gl@{MAPLIBRE_VERSION}/dist/maplibre-gl.js"
GLYPHS_URL = "https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf"
DOCS_URL = "https://thiamgeo.github.io/geosync-studio/"
CF_SAFE_ASSET_BYTES = 22 * 1024 * 1024  # 22 MiB headroom below Cloudflare's 25 MiB limit


def _to_safe_inline_js_json(raw_json: str) -> str:
    """Escape closing script sequences so raw JSON embeds safely inside <script> tags."""
    return raw_json.replace("</", "<\\/")


class WebGISBuilder:
    """Generates a ready-to-deploy MapLibre GL JS WebGIS application directory."""

    @staticmethod
    def _compress_and_shard_geojson(
        raw_geojson_path: Path,
        data_dir: Path,
        pub: str,
        max_asset_bytes: int,
    ) -> list[str]:
        """Compress raw GeoJSON with deterministic gzip (mtime=0), sharding if above max_asset_bytes."""
        raw_size = raw_geojson_path.stat().st_size
        gz_single = data_dir / f"{pub}.geojson.gz"
        target_gz = max(512, int(max_asset_bytes * 0.72))

        if raw_size <= max_asset_bytes * 7:
            with raw_geojson_path.open("rb") as f_in, gz_single.open("wb") as raw_out:
                with gzip.GzipFile(
                    filename="",
                    mode="wb",
                    fileobj=raw_out,
                    compresslevel=3,
                    mtime=0,
                ) as f_out:
                    shutil.copyfileobj(f_in, f_out, length=1024 * 1024)

            single_size = gz_single.stat().st_size
            if single_size <= max_asset_bytes:
                try:
                    raw_geojson_path.unlink()
                except OSError:
                    pass
                return [f"data/{gz_single.name}"]

            try:
                gz_single.unlink()
            except OSError:
                pass
            est_parts = max(2, math.ceil(single_size / target_gz))
        else:
            est_parts = max(2, math.ceil(raw_size / (max_asset_bytes * 5)))

        fc = json.loads(raw_geojson_path.read_text(encoding="utf-8"))
        features = fc.get("features") or []
        if not features:
            return []

        step = max(1, math.ceil(len(features) / est_parts))

        part_urls: list[str] = []
        idx = 0
        part_num = 1
        while idx < len(features):
            cur = min(step, len(features) - idx)
            while True:
                chunk_bytes = json.dumps(
                    {"type": "FeatureCollection", "features": features[idx : idx + cur]},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
                gz_bytes = gzip.compress(chunk_bytes, compresslevel=3, mtime=0)
                if len(gz_bytes) <= max_asset_bytes or cur <= 1:
                    break
                cur = max(1, cur // 2)

            part_name = f"{pub}_part{part_num}.geojson.gz"
            (data_dir / part_name).write_bytes(gz_bytes)
            part_urls.append(f"data/{part_name}")
            idx += cur
            part_num += 1

        try:
            raw_geojson_path.unlink()
        except OSError:
            pass
        return part_urls

    def build(
        self,
        config: WebGISProjectConfig,
        output_dir: str | Path,
        geojson_sources: dict[str, str | Path] | None = None,
        embed_offline_js: bool = True,
        max_inline_js_bytes: int = 12 * 1024 * 1024,
        max_asset_bytes: int | None = None,
        image_sources: dict[str, str | Path] | None = None,
    ) -> Path:
        """Build the complete WebGIS bundle in output_dir and return its Path."""
        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        data_dir = out_path / "data"

        if (
            geojson_sources
            or image_sources
            or any(layer.mode == "image" or getattr(layer, "data_urls", None) for layer in config.layers)
        ):
            data_dir.mkdir(parents=True, exist_ok=True)

        normalized_layers: list[dict] = []
        expected_geojson_names: set[str] = set()
        expected_gz_names: set[str] = set()
        expected_png_names: set[str] = set()
        expected_js_names: set[str] = set()
        embedded_js_scripts: list[str] = []

        for layer in config.layers:
            pub = sanitize_identifier(layer.published_name or layer.name, "layer")
            layer_dict = asdict(layer)
            layer_dict["published_name"] = pub

            if layer.mode == "geojson":
                dest_name = f"{pub}.geojson"
                src = None
                if geojson_sources:
                    src = (
                        geojson_sources.get(layer.id)
                        or geojson_sources.get(pub)
                        or geojson_sources.get(layer.published_name)
                    )
                existing_urls = list(layer_dict.get("data_urls") or [])
                reused_shards = bool(
                    src is None
                    and existing_urls
                    and all((out_path / u).is_file() for u in existing_urls)
                )
                if reused_shards:
                    layer_dict["data_url"] = existing_urls[0]
                    layer_dict["data_urls"] = existing_urls
                    for u in existing_urls:
                        if u.lower().endswith(".gz"):
                            expected_gz_names.add(Path(u).name)
                        elif u.lower().endswith(".geojson"):
                            expected_geojson_names.add(Path(u).name)
                else:
                    dest_path = data_dir / dest_name
                    if src is not None:
                        src_path = Path(src)
                        if src_path.is_file():
                            if src_path.resolve() != dest_path.resolve():
                                shutil.copy2(src_path, dest_path)
                            layer_dict["data_url"] = f"data/{dest_name}"
                    if not layer_dict.get("data_url"):
                        layer_dict["data_url"] = f"data/{dest_name}"

                    compressed_urls: list[str] = []
                    if (
                        max_asset_bytes is not None
                        and dest_path.is_file()
                        and dest_path.stat().st_size > max_asset_bytes
                    ):
                        compressed_urls = self._compress_and_shard_geojson(
                            dest_path,
                            data_dir,
                            pub,
                            int(max_asset_bytes),
                        )

                    if compressed_urls:
                        layer_dict["data_url"] = compressed_urls[0]
                        layer_dict["data_urls"] = compressed_urls
                        for u in compressed_urls:
                            expected_gz_names.add(Path(u).name)
                    else:
                        expected_geojson_names.add(dest_name)
                        layer_dict["data_urls"] = [layer_dict["data_url"]]
                        if embed_offline_js and dest_path.is_file():
                            try:
                                if dest_path.stat().st_size <= max_inline_js_bytes:
                                    js_name = f"{pub}.js"
                                    js_path = data_dir / js_name
                                    raw_gj = dest_path.read_text(encoding="utf-8")
                                    js_body = (
                                        "window.__GEOSYNC_DATA__ = window.__GEOSYNC_DATA__ || {};\n"
                                        f"window.__GEOSYNC_DATA__[{json.dumps(pub)}] = "
                                        f"{_to_safe_inline_js_json(raw_gj)};\n"
                                    )
                                    js_path.write_text(js_body, encoding="utf-8")
                                    expected_js_names.add(js_name)
                                    embedded_js_scripts.append(f"data/{js_name}")
                            except OSError:
                                pass

            elif layer.mode == "image":
                dest_name = f"{pub}.png"
                src = None
                if image_sources:
                    src = (
                        image_sources.get(layer.id)
                        or image_sources.get(pub)
                        or image_sources.get(layer.published_name)
                    )
                dest_path = data_dir / dest_name
                if src is not None:
                    src_path = Path(src)
                    if src_path.is_file():
                        if src_path.resolve() != dest_path.resolve():
                            shutil.copy2(src_path, dest_path)
                        layer_dict["data_url"] = f"data/{dest_name}"
                if not layer_dict.get("data_url"):
                    layer_dict["data_url"] = f"data/{dest_name}"
                layer_dict["data_urls"] = [layer_dict["data_url"]]
                expected_png_names.add(dest_name)
                if embed_offline_js and dest_path.is_file():
                    try:
                        if dest_path.stat().st_size <= max_inline_js_bytes:
                            js_name = f"{pub}.png.js"
                            js_path = data_dir / js_name
                            b64_txt = base64.b64encode(dest_path.read_bytes()).decode("ascii")
                            data_uri = f"data:image/png;base64,{b64_txt}"
                            js_body = (
                                "window.__GEOSYNC_IMAGES__ = window.__GEOSYNC_IMAGES__ || {};\n"
                                f"window.__GEOSYNC_IMAGES__[{json.dumps(pub)}] = {json.dumps(data_uri)};\n"
                            )
                            js_path.write_text(js_body, encoding="utf-8")
                            expected_js_names.add(js_name)
                            embedded_js_scripts.append(f"data/{js_name}")
                    except OSError:
                        pass

            normalized_layers.append(layer_dict)

        # Remove any stale .geojson, .geojson.gz, .png or .js left behind by deleted/unchecked layers or compressed swaps
        if data_dir.is_dir():
            for stale_file in data_dir.glob("*.geojson"):
                if stale_file.name not in expected_geojson_names:
                    try:
                        stale_file.unlink()
                    except OSError:
                        pass
            for stale_gz in data_dir.glob("*.geojson.gz"):
                if stale_gz.name not in expected_gz_names:
                    try:
                        stale_gz.unlink()
                    except OSError:
                        pass
            for stale_png in data_dir.glob("*.png"):
                if stale_png.name not in expected_png_names:
                    try:
                        stale_png.unlink()
                    except OSError:
                        pass
            for stale_js in data_dir.glob("*.js"):
                if not embed_offline_js or stale_js.name not in expected_js_names:
                    try:
                        stale_js.unlink()
                    except OSError:
                        pass

        engine_val = str(getattr(config, "engine", "maplibre") or "maplibre").strip().lower()
        if engine_val not in ("maplibre", "leaflet"):
            engine_val = "maplibre"
        ui_theme_val = str(getattr(config, "ui_theme", "modern") or "modern").strip().lower()
        if ui_theme_val not in ("modern", "floating", "dark", "editorial"):
            ui_theme_val = "modern"
        raw_accent = str(getattr(config, "accent_color", "#2563EB") or "#2563EB").strip()
        accent_val = raw_accent if re.fullmatch(r"#[0-9a-fA-F]{6}", raw_accent) else "#2563EB"
        font_scale_val = "large" if str(getattr(config, "font_scale", "normal") or "").strip().lower() == "large" else "normal"
        popup_mode_val = "panel" if str(getattr(config, "popup_mode", "popup") or "").strip().lower() == "panel" else "popup"
        sidebar_pos_val = str(getattr(config, "sidebar_position", "left") or "left").strip().lower()
        if sidebar_pos_val not in ("left", "right", "collapsed"):
            sidebar_pos_val = "left"

        build_version = str(int(time.time() * 1000))
        config_payload = {
            "title": config.title or "Carte Interactive WebGIS",
            "subtitle": config.subtitle or "",
            "description": getattr(config, "description", "") or "",
            "author": getattr(config, "author", "") or "",
            "mode": config.mode,
            "engine": engine_val,
            "ui_theme": ui_theme_val,
            "accent_color": accent_val,
            "font_scale": font_scale_val,
            "popup_mode": popup_mode_val,
            "sidebar_position": sidebar_pos_val,
            "build_version": build_version,
            "default_basemap": config.default_basemap or "osm",
            "bounds": config.bounds,
            "enable_live_reload": bool(config.enable_live_reload),
            "enable_search": bool(config.enable_search),
            "enable_measure": bool(config.enable_measure),
            "enable_geolocation": bool(config.enable_geolocation),
            "enable_attribute_table": bool(getattr(config, "enable_attribute_table", True)),
            "enable_export_png": bool(getattr(config, "enable_export_png", True)),
            "enable_3d_tilt": bool(getattr(config, "enable_3d_tilt", True)),
            "enable_theme_toggle": bool(getattr(config, "enable_theme_toggle", True)),
            "enable_fullscreen": bool(getattr(config, "enable_fullscreen", True)),
            "geoserver_base_url": config.geoserver_base_url,
            "workspace": config.workspace,
            "project_crs": str(getattr(config, "project_crs", "") or "").strip(),
            "docs_url": (config.docs_url or DOCS_URL).strip() or DOCS_URL,
            "glyphs_url": GLYPHS_URL,
            "layers": normalized_layers,
            "themes": list(config.themes or []),
        }

        config_json = json.dumps(config_payload, ensure_ascii=False, indent=2)
        (out_path / "config.json").write_text(config_json, encoding="utf-8")
        (out_path / "config.js").write_text(
            f"window.__GEOSYNC_CONFIG__ = {_to_safe_inline_js_json(config_json)};\n",
            encoding="utf-8",
        )
        (out_path / "index.html").write_text(
            self._render_html(
                config,
                embedded_js_scripts=embedded_js_scripts,
                build_version=build_version,
            ),
            encoding="utf-8",
        )
        (out_path / "style.css").write_text(self._render_css(), encoding="utf-8")
        js_body = render_layout_export_js() + "\n" + (
            render_leaflet_js() if engine_val == "leaflet" else self._render_js()
        )
        (out_path / "app.js").write_text(js_body, encoding="utf-8")
        (out_path / ".nojekyll").write_text("", encoding="utf-8")

        return out_path

    def export_zip(
        self,
        config: WebGISProjectConfig,
        zip_path: str | Path,
        geojson_sources: dict[str, str | Path] | None = None,
        embed_offline_js: bool = True,
        image_sources: dict[str, str | Path] | None = None,
    ) -> Path:
        """Build a standalone WebGIS bundle and package every asset cleanly into a single .zip file."""
        target = Path(zip_path)
        if target.suffix.lower() != ".zip":
            target = target.with_suffix(".zip")
        target.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory() as tmp_dir:
            built_dir = Path(
                self.build(
                    config,
                    tmp_dir,
                    geojson_sources=geojson_sources,
                    embed_offline_js=embed_offline_js,
                    image_sources=image_sources,
                )
            )
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for file_path in sorted(built_dir.rglob("*")):
                    if file_path.is_file():
                        zf.write(file_path, file_path.relative_to(built_dir).as_posix())
        return target

    def _render_html(
        self,
        config: WebGISProjectConfig,
        embedded_js_scripts: list[str] | None = None,
        build_version: str = "",
    ) -> str:
        safe_title = html.escape(config.title or "Carte Interactive — GeoSync Studio", quote=True)
        safe_sub = html.escape(config.subtitle or "", quote=True)
        safe_desc = html.escape(getattr(config, "description", "") or "", quote=True)
        safe_author = html.escape(getattr(config, "author", "") or "", quote=True)
        safe_docs_url = html.escape((config.docs_url or DOCS_URL).strip() or DOCS_URL, quote=True)
        subtitle_html = f'<span class="brand-sub">{safe_sub}</span>' if safe_sub else ""

        engine = str(getattr(config, "engine", "maplibre") or "maplibre").strip().lower()
        is_leaflet = engine == "leaflet"
        ui_theme = str(getattr(config, "ui_theme", "modern") or "modern").strip().lower()
        if ui_theme not in ("modern", "floating", "dark", "editorial"):
            ui_theme = "modern"
        raw_accent = str(getattr(config, "accent_color", "#2563EB") or "#2563EB").strip()
        accent = raw_accent if re.fullmatch(r"#[0-9a-fA-F]{6}", raw_accent) else "#2563EB"
        r_acc, g_acc, b_acc = int(accent[1:3], 16), int(accent[3:5], 16), int(accent[5:7], 16)
        font_scale = "large" if str(getattr(config, "font_scale", "normal") or "").strip().lower() == "large" else "normal"
        sidebar_pos = str(getattr(config, "sidebar_position", "left") or "left").strip().lower()
        if sidebar_pos not in ("left", "right", "collapsed"):
            sidebar_pos = "left"
        html_class = ' class="dark-mode"' if ui_theme == "dark" else ""
        html_style = (
            f"--primary:{accent};--primary-hover:{accent};"
            f"--primary-soft:rgba({r_acc},{g_acc},{b_acc},0.12);"
            f"--primary-ring:rgba({r_acc},{g_acc},{b_acc},0.22);"
        )

        map_css_url = LEAFLET_CSS_URL if is_leaflet else MAPLIBRE_CSS_URL
        map_js_url = LEAFLET_JS_URL if is_leaflet else MAPLIBRE_JS_URL

        basemap_options = (
            '<option value="osm">OSM Standard</option>'
            '<option value="streets">Plan Rues (Esri)</option>'
            '<option value="positron">Clair (Esri)</option>'
            '<option value="dark">Sombre (Esri)</option>'
            '<option value="topo">Topographique (Esri)</option>'
            '<option value="satellite">Satellite (Esri)</option>'
            '<option value="none">Aucun fond</option>'
        )

        basemap_gallery_cards = (
            '<button type="button" class="bm-card" data-bm="osm"><span class="bm-thumb bm-thumb-osm"></span><span>OSM Standard</span></button>'
            '<button type="button" class="bm-card" data-bm="streets"><span class="bm-thumb bm-thumb-streets"></span><span>Plan Rues (Esri)</span></button>'
            '<button type="button" class="bm-card" data-bm="positron"><span class="bm-thumb bm-thumb-positron"></span><span>Clair (Esri)</span></button>'
            '<button type="button" class="bm-card" data-bm="dark"><span class="bm-thumb bm-thumb-dark"></span><span>Sombre (Esri)</span></button>'
            '<button type="button" class="bm-card" data-bm="topo"><span class="bm-thumb bm-thumb-topo"></span><span>Topographique (Esri)</span></button>'
            '<button type="button" class="bm-card" data-bm="satellite"><span class="bm-thumb bm-thumb-sat"></span><span>Satellite (Esri)</span></button>'
            '<button type="button" class="bm-card" data-bm="none"><span class="bm-thumb bm-thumb-none"></span><span>Aucun fond</span></button>'
        )

        svg_menu = '<svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M2.5 4h11M2.5 8h11M2.5 12h11"/></svg>'
        svg_search = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="7" cy="7" r="4.3"/><path d="M10.2 10.2L13.5 13.5"/></svg>'
        svg_close = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg>'
        svg_ruler = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2 11.5L11.5 2 14 4.5 4.5 14 2 11.5z"/><path d="M6.2 7.3l1.3 1.3M8.5 5l1.3 1.3"/></svg>'
        svg_area = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><polygon points="3,4 12.5,2.5 13.5,12.5 4,13"/><circle cx="3" cy="4" r="1.2" fill="currentColor"/><circle cx="12.5" cy="2.5" r="1.2" fill="currentColor"/><circle cx="13.5" cy="12.5" r="1.2" fill="currentColor"/><circle cx="4" cy="13" r="1.2" fill="currentColor"/></svg>'
        svg_target = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="8" cy="8" r="4.5"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2"/></svg>'
        svg_table = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><rect x="2" y="3" width="12" height="10" rx="1.5"/><path d="M2 6.5h12M6.5 6.5v6.5"/></svg>'
        svg_layers = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><path d="M8 2.5L2.5 5.5 8 8.5l5.5-3-5.5-3z"/><path d="M2.5 8.5L8 11.5l5.5-3"/><path d="M2.5 11.2L8 14l5.5-2.8"/></svg>'
        svg_camera = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><path d="M2.5 5.5h2l1.2-1.8h4.6l1.2 1.8h2a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1v-6a1 1 0 0 1 1-1z"/><circle cx="8" cy="9" r="2.2"/></svg>'
        svg_moon = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M13.2 10.2A5.5 5.5 0 0 1 5.8 2.8a5.5 5.5 0 1 0 7.4 7.4z"/></svg>'
        svg_expand = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><path d="M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"/></svg>'
        svg_info = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="8" cy="8" r="5.5"/><path d="M8 7.2v3.6M8 4.8h.01"/></svg>'
        svg_resize_v = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 9l4-4 4 4"/><path d="M16 15l-4 4-4-4"/></svg>'

        safe_crs = html.escape(getattr(config, "project_crs", "") or "", quote=True)
        info_btn_html = (
            f'<button type="button" id="btn-project-info" class="icon-btn" title="Informations sur le projet" aria-label="Informations">{svg_info}</button>'
            if (safe_desc or safe_author)
            else ""
        )
        info_popover_html = (
            '<div class="info-popover hidden" id="info-popover">'
            '<div class="info-popover-head">'
            f'<strong>{safe_title}</strong>'
            f'<button type="button" id="info-close" class="info-close-btn" aria-label="Fermer">{svg_close}</button>'
            '</div>'
            + (f'<p class="info-popover-desc">{safe_desc}</p>' if safe_desc else "")
            + '<div class="info-popover-meta-grid">'
            + (f'<div><span>Auteur</span><strong>{safe_author}</strong></div>' if safe_author else "")
            + (f'<div><span>Projection</span><strong>{safe_crs}</strong></div>' if safe_crs else "")
            + f'<div><span>Couches</span><strong>{len(config.layers or [])}</strong></div>'
            + '</div>'
            + "</div>"
            if (safe_desc or safe_author)
            else ""
        )

        search_html = (
            '<div class="search-box" id="search-box">'
            f'<span class="search-icon" aria-hidden="true">{svg_search}</span>'
            '<input type="search" id="search-input" placeholder="Rechercher un objet ou attribut..." autocomplete="off" />'
            '<div class="search-results hidden" id="search-results"></div>'
            "</div>"
            if config.enable_search
            else ""
        )
        mobile_search_btn_html = (
            '<button type="button" id="btn-mobile-search-toggle" class="icon-btn mobile-only" '
            f'aria-label="Rechercher" title="Rechercher">{svg_search}</button>'
            if config.enable_search
            else ""
        )
        mobile_search_bar_html = (
            '<div class="mobile-search-bar hidden" id="mobile-search-bar">'
            '<div class="search-box" id="search-box-mobile">'
            f'<span class="search-icon" aria-hidden="true">{svg_search}</span>'
            '<input type="search" id="search-input-mobile" placeholder="Rechercher un objet ou attribut..." autocomplete="off" />'
            '<div class="search-results hidden" id="search-results-mobile"></div>'
            "</div>"
            f'<button type="button" id="btn-mobile-search-close" class="icon-btn" aria-label="Fermer la recherche">{svg_close}</button>'
            "</div>"
            if config.enable_search
            else ""
        )
        measure_html = (
            '<div class="tool-group">'
            f'<button type="button" class="tool-btn" id="btn-measure-line" title="Mesurer une distance">{svg_ruler}<span>Distance</span></button>'
            f'<button type="button" class="tool-btn" id="btn-measure-area" title="Mesurer une surface">{svg_area}<span>Surface</span></button>'
            '<button type="button" class="tool-btn hidden" id="btn-measure-clear" title="Effacer la mesure">Effacer</button>'
            "</div>"
            if config.enable_measure
            else ""
        )
        mobile_extra_btns = (
            (
                f'<button type="button" class="tool-btn" id="btn-attr-table-mobile">{svg_table}<span>Table</span></button>'
                if getattr(config, "enable_attribute_table", True)
                else ""
            )
            + (
                f'<button type="button" class="tool-btn" id="btn-export-layout-mobile">{svg_camera}<span>Mise en page PNG</span></button>'
                if getattr(config, "enable_export_png", True)
                else ""
            )
        )
        mobile_measure_btns = (
            f'<button type="button" class="tool-btn mobile-measure-btn" id="btn-measure-line-mobile">{svg_ruler}<span>Distance</span></button>'
            f'<button type="button" class="tool-btn mobile-measure-btn" id="btn-measure-area-mobile">{svg_area}<span>Surface</span></button>'
            if config.enable_measure
            else ""
        )
        attr_table_btn_html = (
            f'<button type="button" class="tool-btn" id="btn-attr-table" title="Ouvrir la table attributaire">{svg_table}<span>Table</span></button>'
            if getattr(config, "enable_attribute_table", True)
            else ""
        )
        tilt_3d_btn_html = (
            '<button type="button" class="tool-btn" id="btn-tilt-3d" title="Basculer l\'inclinaison 3D"><span>3D</span></button>'
            if getattr(config, "enable_3d_tilt", True) and not is_leaflet
            else ""
        )
        export_png_btn_html = (
            '<div class="export-picker-wrap">'
            f'<button type="button" class="icon-btn" id="btn-export-png" title="Exporter une mise en page ou capture PNG" aria-label="Export PNG">{svg_camera}</button>'
            '<div class="export-menu hidden" id="export-menu">'
            '<div class="export-menu-title">Export Image PNG</div>'
            '<button type="button" class="export-menu-item" id="btn-export-layout">'
            '<strong>Mise en page cartographique</strong>'
            '<small>Titre, légende, Nord, échelle, coordonnées, auteur &amp; projection</small>'
            '</button>'
            '<button type="button" class="export-menu-item" id="btn-export-raw">'
            '<strong>Capture rapide de la carte</strong>'
            '<small>Vue carte seule sans marges ni légende</small>'
            '</button>'
            '</div>'
            '</div>'
            if getattr(config, "enable_export_png", True)
            else ""
        )
        theme_toggle_btn_html = (
            f'<button type="button" class="icon-btn" id="btn-theme-toggle" title="Basculer mode clair / sombre" aria-label="Thème clair ou sombre">{svg_moon}</button>'
            if getattr(config, "enable_theme_toggle", True)
            else ""
        )
        fullscreen_btn_html = (
            f'<button type="button" class="icon-btn" id="btn-fullscreen" title="Mode plein écran" aria-label="Plein écran">{svg_expand}</button>'
            if getattr(config, "enable_fullscreen", True)
            else ""
        )

        embedded_scripts_html = "\n".join(
            f'  <script src="{html.escape(src, quote=True)}"></script>'
            for src in (embedded_js_scripts or [])
        )
        if embedded_scripts_html:
            embedded_scripts_html = "\n" + embedded_scripts_html
        v_qs = f"?v={html.escape(build_version, quote=True)}" if build_version else ""

        return f"""<!DOCTYPE html>
<html lang="fr"{html_class} data-theme="{ui_theme}" data-font-scale="{font_scale}" data-sidebar-pos="{sidebar_pos}" data-engine="{engine}" style="{html_style}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="referrer" content="strict-origin-when-cross-origin" />
  <title>{safe_title}</title>
  <link rel="stylesheet" href="{map_css_url}" />
  <link rel="stylesheet" href="style.css{v_qs}" />
</head>
<body>
  <header class="topbar">
    <div class="topbar-left">
      <button type="button" id="sidebar-toggle" class="icon-btn" aria-label="Panneau couches" title="Afficher/Masquer les couches">{svg_menu}</button>
      <div class="brand-wrap">
        <div class="brand-dot"></div>
        <div class="brand-titles">
          <h1 id="map-title">{safe_title}</h1>
          {subtitle_html}
        </div>
      </div>
      {info_btn_html}
    </div>

    <div class="topbar-center">
      {search_html}
    </div>

    <div class="topbar-right">
      {measure_html}
      {attr_table_btn_html}
      <div class="basemap-picker-wrap">
        <button type="button" id="btn-basemap-picker" class="tool-btn" title="Changer le fond de carte">{svg_layers}<span>Fonds</span></button>
        <div class="basemap-gallery hidden" id="basemap-gallery">
          <div class="basemap-gallery-title">Fond de carte</div>
          <div class="basemap-gallery-grid">{basemap_gallery_cards}</div>
        </div>
      </div>
      <select id="basemap-select" class="basemap-select sr-sync" aria-label="Fond de carte" title="Fond de carte">
        {basemap_options}
      </select>
      {tilt_3d_btn_html}
      {export_png_btn_html}
      {theme_toggle_btn_html}
      {fullscreen_btn_html}
      <button type="button" id="btn-zoom-all" class="tool-btn" title="Recentrer sur l'emprise du projet">{svg_target}<span>Emprise</span></button>
      {mobile_search_btn_html}
      <button type="button" id="btn-zoom-all-mobile" class="icon-btn mobile-only" aria-label="Recentrer" title="Recentrer sur l'emprise">{svg_target}</button>
    </div>
  </header>
  <div class="loading-bar hidden" id="loading-bar" aria-hidden="true"><div class="loading-bar-fill" id="loading-bar-fill"></div></div>
  {mobile_search_bar_html}

  <main class="workspace">
    <div class="sidebar-backdrop hidden" id="sidebar-backdrop"></div>
    <aside class="sidebar" id="sidebar">
      <div class="sidebar-header">
        <div class="sidebar-title-group">
          <span>Couches &amp; Légende</span>
          <span class="sidebar-count-badge" id="sidebar-layer-count">0</span>
        </div>
        <div class="sidebar-header-actions">
          <span class="badge-mode" id="mode-badge">—</span>
          <button type="button" id="sidebar-close" class="icon-btn mobile-only" aria-label="Fermer le panneau">{svg_close}</button>
        </div>
      </div>
      <div class="sidebar-filter-bar hidden" id="sidebar-filter-bar">
        <input type="search" id="layer-filter-input" class="layer-filter-input" placeholder="Filtrer les couches..." autocomplete="off" />
      </div>
      <div class="sidebar-subbar hidden" id="sidebar-subbar">
        <span class="sidebar-subbar-hint">Glisser ou ↑↓ pour ordonner</span>
        <button type="button" id="btn-toggle-all-layers" class="sidebar-action-btn" title="Afficher ou masquer toutes les couches">Tout masquer</button>
      </div>
      <div class="sidebar-theme-bar hidden" id="sidebar-theme-bar">
        <label class="sidebar-theme-lbl" for="theme-select">Thème :</label>
        <select id="theme-select" class="theme-select" title="Thèmes cartographiques QGIS"></select>
      </div>
      <div class="mobile-controls-panel mobile-only">
        <label class="mobile-ctrl-label" for="basemap-select-mobile">Fond de carte</label>
        <select id="basemap-select-mobile" class="basemap-select-mobile" title="Fond de carte">
          {basemap_options}
        </select>
        <div class="mobile-tool-row">
          {mobile_measure_btns}
          {mobile_extra_btns}
          <button type="button" class="tool-btn" id="btn-zoom-all-drawer">{svg_target}<span>Emprise</span></button>
        </div>
      </div>
      <div class="sidebar-body" id="layer-tree"></div>
      <div class="sidebar-resizer" id="sidebar-resizer" role="separator" aria-orientation="vertical" title="Glisser pour ajuster la largeur du panneau (double-clic : réinitialiser)"></div>
    </aside>

    <section class="map-wrap">
      <div id="map"></div>
      {info_popover_html}
      <div class="measure-banner hidden" id="measure-banner">
        <span id="measure-value">Cliquez sur la carte pour commencer la mesure...</span>
        <span class="measure-hint">(Double-clic ou × pour terminer)</span>
        <button type="button" id="btn-measure-banner-close" class="measure-close-btn" aria-label="Fermer la mesure" title="Effacer la mesure">{svg_close}</button>
      </div>
      <div class="sync-toast hidden" id="sync-toast">Style synchronisé</div>
      <div class="coords-bar" id="coords-bar">Lon: — · Lat: — · Z 2.0</div>
      <div class="geosync-footer" id="geosync-footer">
        <span>© GeoSync Studio</span>
        <span class="footer-sep" aria-hidden="true">·</span>
        <a id="btn-about-docs" href="{safe_docs_url}" target="_blank" rel="noopener noreferrer" title="Documentation &amp; fonctionnalités GeoSync Studio">En savoir plus ↗</a>
      </div>

      <aside class="inspector-panel hidden" id="inspector-panel" aria-label="Inspecteur d'entité">
        <div class="inspector-top">
          <span class="inspector-top-title">Détails de l'entité</span>
          <button type="button" id="inspector-close" class="icon-btn" aria-label="Fermer l'inspecteur" title="Fermer">{svg_close}</button>
        </div>
        <div class="inspector-body" id="inspector-body"></div>
      </aside>

      <div class="attr-drawer hidden" id="attr-drawer" aria-label="Table attributaire">
        <div class="attr-resizer" id="attr-resizer" role="separator" aria-orientation="horizontal" title="Glisser vers le haut ou le bas pour redimensionner la table (double-clic : agrandir / réduire)"></div>
        <div class="attr-drawer-bar">
          <div class="attr-drawer-left">
            <strong>Table attributaire</strong>
            <select id="attr-layer-select" class="attr-layer-select" aria-label="Couche à afficher"></select>
            <span class="attr-count-lbl" id="attr-count-lbl">0 entité</span>
          </div>
          <div class="attr-drawer-right">
            <input type="search" id="attr-search-input" class="attr-search-input" placeholder="Filtrer les lignes..." autocomplete="off" />
            <button type="button" id="attr-export-csv" class="tool-btn">Exporter CSV</button>
            <button type="button" id="attr-expand" class="icon-btn" aria-label="Agrandir ou réduire la table" title="Agrandir / Réduire la table">{svg_resize_v}</button>
            <button type="button" id="attr-close" class="icon-btn" aria-label="Fermer la table" title="Fermer">{svg_close}</button>
          </div>
        </div>
        <div class="attr-table-wrap">
          <table class="attr-table">
            <thead id="attr-table-head"></thead>
            <tbody id="attr-table-body"></tbody>
          </table>
        </div>
      </div>
    </section>
  </main>

  <script src="config.js"></script>{embedded_scripts_html}
  <script src="{map_js_url}"></script>
  <script src="app.js{v_qs}"></script>
</body>
</html>
"""

    @staticmethod
    def _render_css() -> str:
        return """:root {
  --bg: #F1F5F9;
  --surface: #FFFFFF;
  --surface-subtle: #F8FAFC;
  --surface-glass: rgba(255, 255, 255, 0.90);
  --border: #E2E8F0;
  --border-strong: #CBD5E1;
  --text: #0F172A;
  --text-secondary: #334155;
  --muted: #64748B;
  --primary: #2563EB;
  --primary-hover: #1D4ED8;
  --primary-soft: rgba(37, 99, 235, 0.11);
  --primary-ring: rgba(37, 99, 235, 0.20);
  --emerald: #10B981;
  --shadow: 0 4px 18px rgba(15, 23, 42, 0.08);
  --shadow-lg: 0 14px 34px rgba(15, 23, 42, 0.16);
  --font-scale: 1;
  --sidebar-w: 380px;
  --attr-h: 290px;
}

html[data-font-scale="large"] {
  --font-scale: 1.13;
}

html.dark-mode,
html[data-theme="dark"] {
  --bg: #0B1120;
  --surface: #1E293B;
  --surface-subtle: #0F172A;
  --surface-glass: rgba(30, 41, 59, 0.92);
  --border: #334155;
  --border-strong: #475569;
  --text: #F1F5F9;
  --text-secondary: #CBD5E1;
  --muted: #94A3B8;
  --shadow: 0 4px 20px rgba(0, 0, 0, 0.35);
  --shadow-lg: 0 16px 38px rgba(0, 0, 0, 0.48);
}

html[data-theme="editorial"] .topbar {
  background: linear-gradient(135deg, var(--surface) 0%, var(--surface-subtle) 100%);
  border-top-width: 4px;
}

html[data-sidebar-pos="right"] .workspace {
  flex-direction: row-reverse;
}
html[data-sidebar-pos="right"] .sidebar {
  border-right: none;
  border-left: 1px solid var(--border);
}
html[data-sidebar-pos="right"] .sidebar.collapsed {
  margin-left: 0;
  margin-right: calc(var(--sidebar-w) * -1);
}

html[data-theme="floating"] .topbar {
  position: fixed;
  top: 12px;
  left: 12px;
  right: 12px;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: var(--surface-glass);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  box-shadow: var(--shadow-lg);
}
html[data-theme="floating"] .workspace {
  height: 100%;
}
html[data-theme="floating"] .sidebar {
  position: fixed;
  top: 78px;
  bottom: 14px;
  left: 12px;
  border-radius: 14px;
  border: 1px solid var(--border);
  background: var(--surface-glass);
  backdrop-filter: blur(14px);
  -webkit-backdrop-filter: blur(14px);
  box-shadow: var(--shadow-lg);
  overflow: hidden;
  transition: transform 0.24s ease, opacity 0.2s ease;
}
html[data-theme="floating"][data-sidebar-pos="right"] .sidebar {
  left: auto;
  right: 12px;
}
html[data-theme="floating"] .sidebar.collapsed {
  margin-left: 0;
  margin-right: 0;
  transform: translateX(-110%);
  opacity: 0;
  pointer-events: none;
}
html[data-theme="floating"][data-sidebar-pos="right"] .sidebar.collapsed {
  transform: translateX(110%);
}
html[data-theme="floating"] .maplibregl-ctrl-top-right,
html[data-theme="floating"] .leaflet-top.leaflet-right {
  top: 68px;
}

* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  height: 100%;
  height: 100dvh;
  font-family: "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  font-size: calc(13.5px * var(--font-scale));
  color: var(--text);
  background: var(--bg);
  -webkit-font-smoothing: antialiased;
}

body {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

::-webkit-scrollbar { width: 6px; height: 6px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: var(--border-strong); border-radius: 99px; }
::-webkit-scrollbar-thumb:hover { background: var(--muted); }
* { scrollbar-width: thin; scrollbar-color: var(--border-strong) transparent; }

.hidden { display: none !important; }
.mobile-only { display: none !important; }
.sr-sync { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }

.topbar {
  height: 58px;
  min-height: 58px;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  border-top: 3px solid var(--primary);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 14px;
  z-index: 30;
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.04);
}

.topbar-left {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
  flex: 0 1 auto;
  max-width: 340px;
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.topbar-center {
  flex: 1 1 220px;
  max-width: 440px;
  min-width: 150px;
  margin: 0 auto;
}

.brand-wrap {
  display: flex;
  align-items: center;
  gap: 9px;
  min-width: 0;
}

.brand-dot {
  width: 11px;
  height: 11px;
  border-radius: 50%;
  background: linear-gradient(135deg, var(--primary), var(--emerald));
  box-shadow: 0 0 0 3px var(--primary-soft);
  flex-shrink: 0;
}

.brand-titles { min-width: 0; }

.brand-titles h1 {
  margin: 0;
  font-size: calc(15px * var(--font-scale));
  font-weight: 750;
  line-height: 1.2;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  letter-spacing: -0.01em;
}

.brand-sub {
  display: block;
  font-size: calc(11.5px * var(--font-scale));
  color: var(--muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.icon-btn, .tool-btn, .primary-btn, .basemap-select {
  height: 34px;
  border-radius: 8px;
  font-size: calc(12.5px * var(--font-scale));
  font-weight: 600;
  cursor: pointer;
  border: 1px solid var(--border-strong);
  background: var(--surface);
  color: var(--text);
  padding: 0 11px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  white-space: nowrap;
  transition: background-color 0.15s ease, border-color 0.15s ease, color 0.15s ease, box-shadow 0.15s ease;
}

.icon-btn {
  width: 34px;
  padding: 0;
  flex-shrink: 0;
}

.tool-btn:hover, .icon-btn:hover {
  background: var(--surface-subtle);
  border-color: var(--muted);
}
.tool-btn.active, .icon-btn.active {
  background: var(--primary-soft);
  border-color: var(--primary);
  color: var(--primary);
}

.primary-btn {
  background: var(--primary);
  border-color: var(--primary);
  color: #FFFFFF;
}
.primary-btn:hover { background: var(--primary-hover); }

.loading-bar {
  height: 3px;
  width: 100%;
  background: var(--border);
  position: relative;
  overflow: hidden;
  z-index: 31;
}
.loading-bar-fill {
  height: 100%;
  width: 0%;
  background: linear-gradient(90deg, var(--primary), var(--emerald));
  transition: width 0.25s ease;
}

.tool-group {
  display: flex;
  align-items: center;
  gap: 5px;
}

.search-box {
  position: relative;
  width: 100%;
}

.search-icon {
  position: absolute;
  left: 11px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--muted);
  display: inline-flex;
  pointer-events: none;
}

.search-box input {
  width: 100%;
  height: 34px;
  border: 1px solid var(--border-strong);
  border-radius: 99px;
  background: var(--surface-subtle);
  color: var(--text);
  padding: 0 12px 0 32px;
  font-size: calc(13px * var(--font-scale));
  outline: none;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
}
.search-box input:focus {
  background: var(--surface);
  border-color: var(--primary);
  box-shadow: 0 0 0 3px var(--primary-ring);
}

.search-results {
  position: absolute;
  top: 40px;
  left: 0;
  right: 0;
  max-height: 280px;
  overflow-y: auto;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  box-shadow: var(--shadow-lg);
  z-index: 45;
}

.search-item {
  padding: 9px 12px;
  font-size: calc(13px * var(--font-scale));
  cursor: pointer;
  border-bottom: 1px solid var(--border);
}
.search-item:last-child { border-bottom: none; }
.search-item:hover { background: var(--primary-soft); }
.search-item small { display: block; color: var(--muted); font-size: calc(11.5px * var(--font-scale)); margin-top: 2px; }

.basemap-picker-wrap, .export-picker-wrap { position: relative; }
.export-menu {
  position: absolute;
  top: 42px;
  right: 0;
  width: 276px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 8px;
  box-shadow: var(--shadow-lg);
  z-index: 46;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.export-menu-title {
  font-size: 11px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--muted);
  padding: 2px 4px;
}
.export-menu-item {
  width: 100%;
  text-align: left;
  border: 1px solid var(--border);
  background: var(--surface-subtle);
  color: var(--text);
  border-radius: 8px;
  padding: 8px 10px;
  cursor: pointer;
  display: flex;
  flex-direction: column;
  gap: 2px;
  transition: border-color 0.14s ease, background-color 0.14s ease;
}
.export-menu-item:hover {
  border-color: var(--primary);
  background: var(--primary-soft);
}
.export-menu-item strong { font-size: 12.5px; color: var(--text); }
.export-menu-item small { font-size: 11px; color: var(--muted); line-height: 1.3; }
.basemap-gallery {
  position: absolute;
  top: 42px;
  right: 0;
  width: 312px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 10px;
  box-shadow: var(--shadow-lg);
  z-index: 45;
}
.basemap-gallery-title {
  font-size: 11.5px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--muted);
  margin-bottom: 8px;
}
.basemap-gallery-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 7px;
}
.bm-card {
  border: 1.5px solid var(--border);
  background: var(--surface-subtle);
  color: var(--text);
  border-radius: 8px;
  padding: 5px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  transition: border-color 0.15s ease, transform 0.12s ease;
}
.bm-card:hover { border-color: var(--primary); transform: translateY(-1px); }
.bm-card.active { border-color: var(--primary); background: var(--primary-soft); color: var(--primary); }
.bm-thumb {
  width: 100%;
  height: 30px;
  border-radius: 5px;
  border: 1px solid rgba(15, 23, 42, 0.12);
}
.bm-thumb-osm { background: linear-gradient(135deg, #E0F2FE 0%, #DCFCE7 48%, #FEF3C7 100%); }
.bm-thumb-streets { background: linear-gradient(135deg, #F8FAFC 0%, #FDE68A 55%, #BFDBFE 100%); }
.bm-thumb-positron { background: linear-gradient(135deg, #F8FAFC 0%, #E2E8F0 100%); }
.bm-thumb-dark { background: linear-gradient(135deg, #0F172A 0%, #334155 100%); }
.bm-thumb-topo { background: linear-gradient(135deg, #ECFCCB 0%, #D9F99D 50%, #FDE68A 100%); }
.bm-thumb-sat { background: linear-gradient(135deg, #064E3B 0%, #1E3A8A 60%, #111827 100%); }
.bm-thumb-none { background: repeating-linear-gradient(45deg, #F1F5F9, #F1F5F9 6px, #E2E8F0 6px, #E2E8F0 12px); }

.layer-status-pill {
  font-size: 10.5px;
  font-weight: 700;
  color: var(--primary);
  background: var(--primary-soft);
  border: 1px solid var(--primary-ring);
  border-radius: 99px;
  padding: 1px 7px;
  flex-shrink: 0;
}

.workspace {
  flex: 1;
  display: flex;
  min-height: 0;
  position: relative;
}

.sidebar {
  width: var(--sidebar-w);
  min-width: 240px;
  max-width: min(640px, 88vw);
  position: relative;
  flex-shrink: 0;
  background: var(--surface);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  z-index: 25;
  transition: transform 0.22s ease, margin-left 0.22s ease, margin-right 0.22s ease;
}

.sidebar.collapsed { margin-left: calc(var(--sidebar-w) * -1); }
.sidebar.resizing, .attr-drawer.resizing { transition: none !important; user-select: none; }

.sidebar-resizer {
  position: absolute;
  top: 0;
  bottom: 0;
  right: 0;
  width: 10px;
  cursor: col-resize;
  touch-action: none;
  z-index: 30;
  display: flex;
  align-items: center;
  justify-content: center;
}
html[data-sidebar-pos="right"] .sidebar-resizer { right: auto; left: 0; }
.sidebar-resizer::after {
  content: "";
  width: 4px;
  height: 44px;
  border-radius: 99px;
  background: var(--border-strong);
  transition: background-color 0.14s ease, height 0.14s ease;
}
.sidebar-resizer:hover::after, .sidebar-resizer.dragging::after {
  background: var(--primary);
  height: 64px;
}
.sidebar.collapsed .sidebar-resizer { display: none; }

.sidebar-backdrop {
  position: absolute;
  inset: 0;
  background: rgba(15, 23, 42, 0.42);
  backdrop-filter: blur(2px);
  z-index: 22;
}

.sidebar-header {
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: calc(14px * var(--font-scale));
  font-weight: 750;
}

.sidebar-title-group {
  display: flex;
  align-items: center;
  gap: 7px;
  white-space: nowrap;
}

.sidebar-count-badge {
  font-size: 11px;
  font-weight: 700;
  color: var(--text-secondary);
  background: var(--surface-subtle);
  border: 1px solid var(--border);
  border-radius: 99px;
  padding: 1px 7px;
}

.sidebar-header-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.sidebar-filter-bar {
  padding: 8px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--surface-subtle);
}
.layer-filter-input {
  width: 100%;
  height: 31px;
  border: 1px solid var(--border-strong);
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
  padding: 0 10px;
  font-size: calc(12.5px * var(--font-scale));
  outline: none;
}
.layer-filter-input:focus {
  border-color: var(--primary);
  box-shadow: 0 0 0 2px var(--primary-ring);
}

.sidebar-subbar {
  padding: 6px 12px;
  background: var(--surface-subtle);
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.sidebar-subbar-hint {
  font-size: 11px;
  color: var(--muted);
  white-space: nowrap;
}

.mobile-search-bar {
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  padding: 8px 10px;
  display: flex;
  align-items: center;
  gap: 6px;
  z-index: 29;
}

.mobile-search-bar .search-box { flex: 1; }

.mobile-controls-panel {
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mobile-ctrl-label {
  font-size: 11px;
  font-weight: 700;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.03em;
}

.basemap-select-mobile {
  width: 100%;
  height: 36px;
  border-radius: 8px;
  border: 1px solid var(--border-strong);
  background: var(--surface);
  color: var(--text);
  padding: 0 10px;
  font-size: 13px;
  font-weight: 600;
}

.mobile-tool-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.mobile-tool-row .tool-btn {
  flex: 1 1 auto;
  min-height: 34px;
}

.measure-close-btn {
  border: 1px solid rgba(255, 255, 255, 0.3);
  background: rgba(255, 255, 255, 0.14);
  color: #FFFFFF;
  border-radius: 99px;
  width: 24px;
  height: 24px;
  padding: 0;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.sidebar-action-btn {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--primary);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 3px 8px;
  cursor: pointer;
}
.sidebar-action-btn:hover { background: var(--primary-soft); border-color: var(--primary-ring); }

.sidebar-theme-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--surface-subtle);
}
.sidebar-theme-lbl {
  font-size: 11.5px;
  font-weight: 700;
  color: var(--muted);
  white-space: nowrap;
}
.theme-select {
  flex: 1;
  min-width: 0;
  height: 30px;
  border-radius: 7px;
  border: 1px solid var(--border-strong);
  background: var(--surface);
  color: var(--text);
  font-size: calc(12.5px * var(--font-scale));
  font-weight: 600;
  padding: 0 8px;
}

.badge-mode {
  font-size: 11px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: 99px;
  background: var(--primary-soft);
  color: var(--primary);
  border: 1px solid var(--primary-ring);
  white-space: nowrap;
  flex-shrink: 0;
  line-height: 1.3;
}

.sidebar-body {
  flex: 1;
  overflow-y: auto;
  padding: 10px 11px;
  background: var(--surface-subtle);
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.group-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  background: transparent;
  border: none;
  border-bottom: 1px solid var(--border);
  padding: 6px 4px 4px 4px;
  font-size: 11.5px;
  font-weight: 750;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--muted);
  margin-top: 4px;
  cursor: pointer;
}
.group-header:hover { color: var(--text); }
.group-caret { font-size: 12px; }

.layer-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 11px;
  padding: 10px 11px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
  transition: border-color 0.15s ease, opacity 0.15s ease, box-shadow 0.15s ease;
}
.layer-card:hover {
  border-color: var(--border-strong);
  box-shadow: 0 3px 10px rgba(15, 23, 42, 0.06);
}
.layer-card.is-hidden-layer { opacity: 0.68; }
.layer-card.dragging {
  opacity: 0.45;
  border-style: dashed;
  border-color: var(--primary);
}
.layer-card.drag-over-top { box-shadow: inset 0 3px 0 0 var(--primary); }
.layer-card.drag-over-bottom { box-shadow: inset 0 -3px 0 0 var(--primary); }

.layer-drag-handle {
  cursor: grab;
  color: var(--muted);
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  padding: 2px 1px;
}
.layer-drag-handle:hover { color: var(--text); }
.layer-drag-handle:active { cursor: grabbing; }

.layer-actions {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  flex-shrink: 0;
}

.layer-order-btn, .layer-card-btn, .layer-zoom-btn {
  border: 1px solid var(--border-strong);
  background: var(--surface);
  border-radius: 5px;
  width: 21px;
  height: 21px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: var(--text-secondary);
  transition: background-color 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}
.layer-zoom-btn { color: var(--primary); }
.layer-order-btn:hover:not(:disabled),
.layer-card-btn:hover,
.layer-card-btn.active,
.layer-zoom-btn:hover {
  background: var(--primary-soft);
  color: var(--primary);
  border-color: var(--primary-ring);
}
.layer-order-btn:disabled { opacity: 0.35; cursor: default; }

.layer-count-pill {
  font-size: 10.5px;
  font-weight: 700;
  color: var(--muted);
  background: var(--surface-subtle);
  border: 1px solid var(--border);
  border-radius: 99px;
  padding: 1px 6px;
  flex-shrink: 0;
}

.legend-bar-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.legend-toggle-btn {
  background: transparent;
  border: none;
  color: var(--primary);
  font-size: calc(12px * var(--font-scale));
  font-weight: 600;
  padding: 2px 0;
  cursor: pointer;
}
.legend-toggle-btn:hover { text-decoration: underline; }
.legend-reset-filter {
  background: var(--primary-soft);
  border: 1px solid var(--primary-ring);
  color: var(--primary);
  border-radius: 99px;
  font-size: 10.5px;
  font-weight: 700;
  padding: 2px 8px;
  cursor: pointer;
}

.layer-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.layer-check {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: calc(13.5px * var(--font-scale));
  font-weight: 650;
  cursor: pointer;
  flex: 1;
  min-width: 0;
}

.layer-name-txt {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  line-height: 1.28;
  word-break: normal;
  overflow-wrap: break-word;
}

.layer-switch {
  position: relative;
  display: inline-flex;
  align-items: center;
  width: 30px;
  height: 17px;
  flex-shrink: 0;
}
.layer-switch input {
  position: absolute;
  opacity: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  cursor: pointer;
}
.layer-switch-track {
  width: 30px;
  height: 17px;
  border-radius: 99px;
  background: var(--border-strong);
  transition: background-color 0.16s ease;
  position: relative;
}
.layer-switch-track::after {
  content: "";
  position: absolute;
  top: 2px;
  left: 2px;
  width: 13px;
  height: 13px;
  border-radius: 50%;
  background: #FFFFFF;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.22);
  transition: transform 0.16s ease;
}
.layer-switch input:checked + .layer-switch-track {
  background: var(--primary);
}
.layer-switch input:checked + .layer-switch-track::after {
  transform: translateX(13px);
}

.opacity-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
  color: var(--muted);
  padding: 5px 8px;
  border-radius: 7px;
  background: var(--surface-subtle);
}
.opacity-row input[type="range"] { flex: 1; accent-color: var(--primary); cursor: pointer; }
.op-val { min-width: 34px; text-align: right; font-weight: 600; color: var(--text-secondary); }

.legend-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 6px;
  border-top: 1px dashed var(--border);
}

.legend-item {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: calc(12.2px * var(--font-scale));
  color: var(--text-secondary);
  line-height: 1.3;
}
.legend-filterable {
  width: 100%;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  border-radius: 6px;
  padding: 3px 5px;
  cursor: pointer;
  transition: background-color 0.12s ease, opacity 0.12s ease, border-color 0.12s ease;
}
.legend-filterable:hover { background: var(--surface-subtle); }
.legend-filterable.active {
  background: var(--primary-soft);
  border-color: var(--primary-ring);
  color: var(--primary);
  font-weight: 650;
}
.legend-filterable.dimmed { opacity: 0.45; }

.legend-swatch {
  width: 17px;
  height: 14px;
  border-radius: 3px;
  flex-shrink: 0;
  box-sizing: border-box;
  border: 1px solid rgba(15, 23, 42, 0.25);
}
.legend-swatch.point { border-radius: 50%; width: 13px; height: 13px; }
.legend-swatch.line { height: 4px; border-radius: 2px; border: none; }

.legend-symbol-img {
  width: 22px;
  height: 15px;
  object-fit: contain;
  flex-shrink: 0;
  display: inline-block;
}
.legend-heading {
  font-size: 11px;
  font-weight: 600;
  color: var(--muted);
  margin: 2px 0 3px;
  padding-left: 2px;
}
.legend-svg-slot {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}

.legend-img {
  max-width: 100%;
  height: auto;
  align-self: flex-start;
  border-radius: 4px;
}

.legend-raster-ramp {
  display: flex;
  flex-direction: column;
  gap: 3px;
  padding: 2px 0;
}
.legend-ramp-bar {
  height: 12px;
  width: 100%;
  border-radius: 3px;
  border: 1px solid rgba(15, 23, 42, 0.22);
  box-sizing: border-box;
}
.legend-ramp-labels {
  display: flex;
  justify-content: space-between;
  font-size: calc(11.2px * var(--font-scale));
  color: var(--muted);
}

.map-wrap {
  flex: 1;
  position: relative;
  min-width: 0;
  display: flex;
  flex-direction: column;
}

#map {
  flex: 1;
  width: 100%;
  height: 100%;
  position: relative;
  z-index: 1;
  isolation: isolate;
  background: var(--bg);
}

.leaflet-tooltip.leaflet-gs-label {
  background: transparent !important;
  border: none !important;
  box-shadow: none !important;
  padding: 0 !important;
  margin: 0 !important;
  pointer-events: none;
  white-space: nowrap;
  line-height: 1.1;
}
.leaflet-tooltip.leaflet-gs-label::before { display: none !important; }
.leaflet-gs-div-label {
  background: transparent;
  border: none;
  pointer-events: none;
}
.leaflet-gs-div-label span {
  display: inline-block;
  transform: translate(-50%, -50%);
  white-space: nowrap;
  line-height: 1.15;
}

.measure-banner {
  position: absolute;
  top: 14px;
  left: 50%;
  transform: translateX(-50%);
  background: rgba(15, 23, 42, 0.92);
  color: #FFFFFF;
  padding: 8px 15px;
  border-radius: 99px;
  font-size: 12.5px;
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: 9px;
  box-shadow: var(--shadow-lg);
  z-index: 15;
}
.measure-hint { font-weight: 400; color: #CBD5E1; font-size: 11.5px; }

.sync-toast {
  position: absolute;
  top: 14px;
  right: 54px;
  background: #ECFDF5;
  color: #065F46;
  border: 1px solid #6EE7B7;
  border-radius: 8px;
  padding: 7px 13px;
  font-size: 12.5px;
  font-weight: 600;
  box-shadow: var(--shadow);
  z-index: 20;
}

.info-popover {
  position: absolute;
  top: 12px;
  left: 12px;
  width: min(350px, calc(100vw - 24px));
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 13px 15px;
  box-shadow: var(--shadow-lg);
  z-index: 26;
}
html[data-theme="floating"] .info-popover { top: 76px; }
.info-popover-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  font-size: 14.5px;
  margin-bottom: 8px;
  color: var(--primary);
}
.info-close-btn {
  border: 1px solid var(--border);
  background: var(--surface-subtle);
  color: var(--muted);
  border-radius: 6px;
  width: 24px;
  height: 24px;
  padding: 0;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
}
.info-close-btn:hover { color: var(--primary); border-color: var(--primary); }
.info-popover-desc { margin: 0 0 10px 0; font-size: 13px; line-height: 1.5; color: var(--text-secondary); }
.info-popover-meta-grid {
  display: grid;
  gap: 5px;
  padding-top: 8px;
  border-top: 1px dashed var(--border);
  font-size: 12.5px;
}
.info-popover-meta-grid > div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.info-popover-meta-grid span { color: var(--muted); }
.info-popover-meta-grid strong { color: var(--text); text-align: right; }
.info-popover-meta { font-size: 12px; color: var(--muted); }

.coords-bar {
  position: absolute;
  bottom: 12px;
  left: 12px;
  background: var(--surface-glass);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 5px 11px;
  font-size: 11.5px;
  font-family: Consolas, monospace;
  color: var(--text-secondary);
  box-shadow: var(--shadow);
  z-index: 10;
}

.geosync-footer {
  position: absolute;
  bottom: 12px;
  left: 50%;
  transform: translateX(-50%);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--surface-glass);
  backdrop-filter: blur(10px);
  -webkit-backdrop-filter: blur(10px);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 5px 11px;
  font-size: 11.5px;
  color: var(--text-secondary);
  box-shadow: var(--shadow);
  z-index: 10;
  white-space: nowrap;
}
.geosync-footer .footer-sep { color: var(--muted); }
.geosync-footer a {
  color: var(--primary);
  font-weight: 600;
  text-decoration: none;
}
.geosync-footer a:hover { text-decoration: underline; }

/* --- Redesigned Popups & Inspector --- */
.maplibregl-popup-content,
.gs-leaflet-popup .leaflet-popup-content-wrapper {
  border-radius: 14px;
  padding: 0;
  overflow: hidden;
  background: var(--surface);
  color: var(--text);
  box-shadow: var(--shadow-lg);
  border: 1px solid var(--border);
}
.gs-leaflet-popup .leaflet-popup-content {
  margin: 0;
  width: auto !important;
}
.maplibregl-popup-tip { border-top-color: var(--surface) !important; }
.gs-leaflet-popup .leaflet-popup-tip { background: var(--surface); }

.maplibregl-popup-close-button,
.gs-leaflet-popup .leaflet-popup-close-button {
  position: absolute;
  top: 9px;
  right: 9px;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: var(--surface);
  border: 1px solid var(--border);
  color: var(--muted);
  font-size: 17px;
  line-height: 26px;
  text-align: center;
  padding: 0;
  cursor: pointer;
  z-index: 4;
  transition: background-color 0.12s ease, color 0.12s ease;
}
.maplibregl-popup-close-button:hover,
.gs-leaflet-popup .leaflet-popup-close-button:hover {
  background: var(--primary-soft);
  color: var(--primary);
  border-color: var(--primary-ring);
}

.popup-wrap {
  width: min(350px, 86vw);
  display: flex;
  flex-direction: column;
}
.popup-wrap.popup-in-panel {
  width: 100%;
  height: 100%;
}

.popup-head {
  padding: 12px 44px 10px 14px;
  background: var(--surface-subtle);
  border-bottom: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.popup-layer-pill {
  align-self: flex-start;
  font-size: 10.5px;
  font-weight: 700;
  letter-spacing: 0.03em;
  text-transform: uppercase;
  color: var(--primary);
  background: var(--primary-soft);
  border: 1px solid var(--primary-ring);
  border-radius: 99px;
  padding: 2px 8px;
}

.popup-hero-title {
  font-size: calc(15px * var(--font-scale));
  font-weight: 750;
  line-height: 1.28;
  color: var(--text);
  word-break: break-word;
}

.popup-body {
  padding: 6px 12px 10px 12px;
  max-height: 265px;
  overflow-y: auto;
}
.popup-in-panel .popup-body {
  flex: 1;
  max-height: none;
}

.popup-table {
  width: 100%;
  border-collapse: collapse;
  font-size: calc(13px * var(--font-scale));
  line-height: 1.42;
}
.popup-table tr { border-bottom: 1px solid var(--border); }
.popup-table tr:last-child { border-bottom: none; }
.popup-table th, .popup-table td {
  text-align: left;
  padding: 6px 6px;
  vertical-align: top;
  word-break: break-word;
}
.popup-table th {
  color: var(--muted);
  font-weight: 600;
  width: 40%;
  font-size: calc(12px * var(--font-scale));
}
.popup-table td {
  color: var(--text);
  font-weight: 500;
}

.attr-empty { color: var(--muted); }
.attr-num { font-variant-numeric: tabular-nums; font-weight: 600; }
.attr-link { color: var(--primary); font-weight: 600; text-decoration: none; }
.attr-link:hover { text-decoration: underline; }
.attr-thumb { max-width: 140px; max-height: 90px; border-radius: 6px; border: 1px solid var(--border); display: block; margin-top: 2px; }

.popup-empty-toggle {
  margin-top: 6px;
  background: transparent;
  border: none;
  color: var(--primary);
  font-size: 12px;
  font-weight: 600;
  padding: 3px 4px;
  cursor: pointer;
}
.popup-empty-toggle:hover { text-decoration: underline; }

.popup-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 9px 12px;
  background: var(--surface-subtle);
  border-top: 1px solid var(--border);
}

.popup-pager {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 700;
  color: var(--text-secondary);
}
.popup-pager button {
  width: 26px;
  height: 26px;
  border: 1px solid var(--border-strong);
  background: var(--surface);
  color: var(--text);
  border-radius: 6px;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.popup-pager button:hover { border-color: var(--primary); color: var(--primary); background: var(--primary-soft); }

.popup-foot-actions {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-left: auto;
}
.popup-foot-btn {
  height: 27px;
  border: 1px solid var(--border-strong);
  background: var(--surface);
  color: var(--text-secondary);
  border-radius: 7px;
  padding: 0 8px;
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 4px;
}
.popup-foot-btn:hover {
  border-color: var(--primary);
  color: var(--primary);
  background: var(--primary-soft);
}

/* --- Docked Inspector Panel --- */
.inspector-panel {
  position: absolute;
  top: 12px;
  right: 12px;
  bottom: 12px;
  width: min(350px, 88vw);
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 14px;
  box-shadow: var(--shadow-lg);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  z-index: 24;
}
.inspector-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  background: var(--surface-subtle);
}
.inspector-top-title { font-size: 13px; font-weight: 750; color: var(--text); }
.inspector-body {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

/* --- Bottom Attribute Table Drawer --- */
.attr-drawer {
  height: var(--attr-h);
  min-height: 150px;
  max-height: 84vh;
  flex-shrink: 0;
  position: relative;
  background: var(--surface);
  border-top: 2px solid var(--primary);
  display: flex;
  flex-direction: column;
  z-index: 23;
  box-shadow: 0 -6px 24px rgba(15, 23, 42, 0.12);
}
.attr-resizer {
  height: 12px;
  width: 100%;
  cursor: ns-resize;
  touch-action: none;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--surface-subtle);
  border-bottom: 1px solid var(--border);
  flex-shrink: 0;
}
.attr-resizer::after {
  content: "";
  width: 48px;
  height: 4px;
  border-radius: 99px;
  background: var(--border-strong);
  transition: background-color 0.14s ease, width 0.14s ease;
}
.attr-resizer:hover::after, .attr-resizer.dragging::after {
  background: var(--primary);
  width: 72px;
}
.attr-drawer-bar {
  padding: 8px 12px;
  background: var(--surface-subtle);
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.attr-drawer-left, .attr-drawer-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.attr-layer-select {
  height: 30px;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  background: var(--surface);
  color: var(--text);
  padding: 0 8px;
  font-size: 12.5px;
  font-weight: 600;
}
.attr-count-lbl {
  font-size: 12px;
  color: var(--muted);
  font-weight: 600;
}
.attr-search-input {
  height: 30px;
  width: 210px;
  max-width: 55vw;
  border: 1px solid var(--border-strong);
  border-radius: 7px;
  background: var(--surface);
  color: var(--text);
  padding: 0 10px;
  font-size: 12.5px;
  outline: none;
}
.attr-table-wrap {
  flex: 1;
  overflow: auto;
}
.attr-table {
  width: 100%;
  border-collapse: collapse;
  font-size: calc(12.5px * var(--font-scale));
}
.attr-table th {
  position: sticky;
  top: 0;
  background: var(--surface-subtle);
  color: var(--text-secondary);
  text-align: left;
  padding: 7px 10px;
  border-bottom: 1px solid var(--border);
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
  z-index: 2;
}
.attr-table th:hover { color: var(--primary); }
.attr-table td {
  padding: 6px 10px;
  border-bottom: 1px solid var(--border);
  color: var(--text);
  max-width: 260px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.attr-table tbody tr { cursor: pointer; }
.attr-table tbody tr:hover { background: var(--primary-soft); }
.attr-empty-msg { text-align: center; color: var(--muted); padding: 18px !important; }

@media (max-width: 1120px) {
  .topbar-left { max-width: 220px; }
  .topbar-right .tool-btn span { display: none; }
  .topbar-right .tool-btn { padding: 0 8px; }
}

@media (max-width: 768px) {
  .mobile-only { display: flex !important; }
  .icon-btn.mobile-only { display: inline-flex !important; }
  .topbar {
    height: 52px;
    min-height: 52px;
    padding: 0 8px;
    gap: 6px;
  }
  .topbar-left { max-width: none; flex: 1; }
  .topbar-right { gap: 4px; }
  .brand-sub { display: none; }
  .brand-titles h1 { font-size: 14px; }
  .topbar-center, .tool-group, .basemap-picker-wrap, .export-picker-wrap, #basemap-select, #btn-zoom-all, #btn-attr-table, #btn-tilt-3d, #btn-export-png, #btn-fullscreen { display: none !important; }
  .info-popover { left: 8px; right: 8px; width: auto; }
  .sidebar {
    position: absolute;
    top: 0;
    bottom: 0;
    left: 0;
    width: min(330px, 86vw);
    min-width: 0;
    margin-left: 0 !important;
    margin-right: 0 !important;
    box-shadow: var(--shadow-lg);
    transform: translateX(0);
  }
  .sidebar.collapsed {
    transform: translateX(-105%);
    margin-left: 0 !important;
  }
  .sidebar-resizer { display: none; }
  html[data-sidebar-pos="right"] .sidebar { left: 0; right: auto; border-left: none; }
  html[data-sidebar-pos="right"] .sidebar.collapsed { transform: translateX(-105%); margin-right: 0 !important; }
  .measure-banner {
    max-width: calc(100vw - 24px);
    padding: 6px 10px;
    font-size: 11.5px;
    border-radius: 10px;
  }
  .measure-hint { display: none; }
  .popup-body { max-height: 190px; }
  .inspector-panel { left: 8px; right: 8px; top: auto; bottom: 8px; width: auto; max-height: 62vh; }
}

@media (max-width: 820px) {
  .geosync-footer { left: 10px; bottom: 44px; transform: none; }
}

@media (max-width: 520px) {
  .coords-bar { display: none; }
  .geosync-footer { left: 10px; bottom: 10px; transform: none; }
  .brand-dot { display: none; }
}
"""

    @staticmethod
    def _render_js() -> str:
        return r"""/* GeoSync Studio — Interactive MapLibre GL JS WebGIS Client */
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
  const layerMapIds = new Map();
  const layerStatusText = new Map();
  const layerBaseFilters = new Map();
  const activeCategoryFilters = new Map();
  const expandedOpacity = new Set();
  const collapsedGroups = new Set();
  let currentBasemap = config.default_basemap || "osm";
  let currentPopup = null;

  function applyAccentColor(hexCol) {
    const clean = String(hexCol || "").trim();
    if (!/^#[0-9a-fA-F]{6}$/.test(clean)) return;
    const rs = document.documentElement.style;
    rs.setProperty("--primary", clean);
    rs.setProperty("--primary-hover", clean);
    const r = parseInt(clean.slice(1, 3), 16);
    const g = parseInt(clean.slice(3, 5), 16);
    const b = parseInt(clean.slice(5, 7), 16);
    rs.setProperty("--primary-soft", "rgba(" + r + "," + g + "," + b + ",0.12)");
    rs.setProperty("--primary-ring", "rgba(" + r + "," + g + "," + b + ",0.22)");
  }

  function applyUiPreferences() {
    const htmlEl = document.documentElement;
    const theme = config.ui_theme || "modern";
    htmlEl.setAttribute("data-theme", theme);
    htmlEl.setAttribute("data-font-scale", config.font_scale || "normal");
    htmlEl.setAttribute("data-sidebar-pos", config.sidebar_position || "left");
    htmlEl.setAttribute("data-engine", "maplibre");
    if (theme === "dark") htmlEl.classList.add("dark-mode");
    applyAccentColor(config.accent_color || "#2563EB");
  }
  applyUiPreferences();

  function showToast(msg, durationMs) {
    const toast = document.getElementById("sync-toast");
    if (!toast) return;
    toast.textContent = msg;
    toast.classList.remove("hidden");
    clearTimeout(window.__geosyncToastTimer);
    window.__geosyncToastTimer = setTimeout(() => toast.classList.add("hidden"), durationMs || 2600);
  }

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

  const BLANK_WMS_PNG =
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";

  function lngLatToMercator(lng, lat) {
    const clampedLng = Math.max(-180, Math.min(180, lng));
    const clampedLat = Math.max(-85.05112878, Math.min(85.05112878, lat));
    const x = (clampedLng * 20037508.342789244) / 180.0;
    const rad = (clampedLat * Math.PI) / 180.0;
    const y = (Math.log(Math.tan(Math.PI / 4 + rad / 2)) * 20037508.342789244) / Math.PI;
    return [x, y];
  }

  function computeWmsViewport(layer, ver) {
    const b = map.getBounds();
    const west = Math.max(-180, b.getWest());
    const east = Math.min(180, b.getEast());
    const south = Math.max(-85.05112878, b.getSouth());
    const north = Math.min(85.05112878, b.getNorth());
    const [minx, miny] = lngLatToMercator(west, south);
    const [maxx, maxy] = lngLatToMercator(east, north);
    const canvasEl = map.getCanvas();
    const rawW = (canvasEl && canvasEl.clientWidth) || 1024;
    const width = Math.max(256, Math.min(2048, Math.round(rawW)));
    const ratio = (maxy - miny) / Math.max(1e-6, maxx - minx);
    const height = Math.max(128, Math.min(2048, Math.round(width * ratio)));
    const sep = layer.wms_url.includes("?") ? "&" : "?";
    const url =
      layer.wms_url +
      sep +
      "SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap" +
      "&LAYERS=" + encodeURIComponent(layer.wms_layer) +
      "&STYLES=&FORMAT=image/png&TRANSPARENT=true&SRS=EPSG:3857" +
      "&WIDTH=" + width +
      "&HEIGHT=" + height +
      "&BBOX=" + [minx, miny, maxx, maxy].join(",") +
      "&_v=" + ver;
    return {
      url: url,
      coordinates: [
        [west, north],
        [east, north],
        [east, south],
        [west, south]
      ]
    };
  }

  function refreshAllWmsLayers() {
    for (const layer of config.layers || []) {
      if (layer.mode !== "wms" || layer.visible === false) continue;
      const src = map.getSource("src_" + layer.published_name);
      if (src && typeof src.updateImage === "function") {
        src.updateImage(computeWmsViewport(layer, syncVersion));
      }
    }
  }

  function buildInitialStyle() {
    const sources = {};
    const layers = [];
    const bm = BASEMAPS[currentBasemap];
    if (bm) {
      sources.basemap = {
        type: "raster",
        tiles: bm.tiles,
        tileSize: 256,
        attribution: bm.attribution
      };
      layers.push({ id: "basemap-layer", type: "raster", source: "basemap" });
      if (bm.refTiles) {
        sources["basemap-ref"] = {
          type: "raster",
          tiles: bm.refTiles,
          tileSize: 256,
          attribution: bm.attribution
        };
        layers.push({ id: "basemap-ref-layer", type: "raster", source: "basemap-ref" });
      }
    }
    return {
      version: 8,
      glyphs: config.glyphs_url || "https://demotiles.maplibre.org/font/{fontstack}/{range}.pbf",
      sources: sources,
      layers: layers
    };
  }

  function parseInitialHash() {
    try {
      const h = (window.location.hash || "").replace(/^#/, "");
      const parts = h.split("/");
      if (parts.length === 3) {
        const z = Number(parts[0]), lat = Number(parts[1]), lng = Number(parts[2]);
        if (Number.isFinite(z) && Number.isFinite(lat) && Number.isFinite(lng) && z >= 0 && z <= 22) {
          return { center: [lng, lat], zoom: z };
        }
      }
    } catch (_err) {
      /* ignore invalid hash */
    }
    return null;
  }
  const initialHashView = parseInitialHash();

  const map = new maplibregl.Map({
    container: "map",
    style: buildInitialStyle(),
    center: initialHashView ? initialHashView.center : [0, 14],
    zoom: initialHashView ? initialHashView.zoom : 2,
    attributionControl: true,
    preserveDrawingBuffer: true
  });

  if (initialHashView) {
    // already framed from URL hash
  } else {
    zoomToAll(true);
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

  map.addControl(new maplibregl.NavigationControl(), "top-right");
  map.addControl(new maplibregl.ScaleControl({ maxWidth: 120, unit: "metric" }), "bottom-right");
  if (config.enable_geolocation !== false) {
    map.addControl(
      new maplibregl.GeolocateControl({
        positionOptions: { enableHighAccuracy: true },
        trackUserLocation: false
      }),
      "top-right"
    );
  }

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
    lastPointerLng = e.lngLat.lng.toFixed(5);
    lastPointerLat = e.lngLat.lat.toFixed(5);
    refreshCoordsBar();
  });
  map.on("zoom", refreshCoordsBar);

  // --- Single interior point computation so polygon labels never duplicate across tiles ---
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

  function ringCentroid(ring) {
    if (!Array.isArray(ring) || ring.length === 0) return null;
    if (ring.length < 3) return [ring[0][0], ring[0][1]];
    let areaAcc = 0;
    let cx = 0;
    let cy = 0;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const xi = Number(ring[i][0]);
      const yi = Number(ring[i][1]);
      const xj = Number(ring[j][0]);
      const yj = Number(ring[j][1]);
      if (!Number.isFinite(xi) || !Number.isFinite(yi) || !Number.isFinite(xj) || !Number.isFinite(yj)) continue;
      const f = xj * yi - xi * yj;
      areaAcc += f;
      cx += (xj + xi) * f;
      cy += (yj + yi) * f;
    }
    if (Math.abs(areaAcc) < 1e-12) {
      let sx = 0, sy = 0;
      for (const p of ring) { sx += p[0]; sy += p[1]; }
      return [sx / ring.length, sy / ring.length];
    }
    const denom = 3.0 * areaAcc;
    return [cx / denom, cy / denom];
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
    const cent = ringCentroid(ring);
    if (cent && Number.isFinite(cent[0]) && Number.isFinite(cent[1]) && pointInRing(cent, ring)) {
      return cent;
    }
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    for (const p of ring) {
      if (p[0] < minX) minX = p[0];
      if (p[1] < minY) minY = p[1];
      if (p[0] > maxX) maxX = p[0];
      if (p[1] > maxY) maxY = p[1];
    }
    if (!Number.isFinite(minX)) return cent;
    for (const frac of [0.5, 0.25, 0.75]) {
      const sy = minY + (maxY - minY) * frac;
      const xs = [];
      for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
        const xi = ring[i][0], yi = ring[i][1];
        const xj = ring[j][0], yj = ring[j][1];
        if ((yi <= sy && yj > sy) || (yj <= sy && yi > sy)) {
          xs.push(xi + ((sy - yi) * (xj - xi)) / (yj - yi));
        }
      }
      xs.sort((a, b) => a - b);
      let bestMid = null;
      let bestSpan = -1;
      for (let k = 0; k + 1 < xs.length; k += 2) {
        const span = xs[k + 1] - xs[k];
        if (span > bestSpan) {
          bestSpan = span;
          bestMid = (xs[k] + xs[k + 1]) * 0.5;
        }
      }
      if (bestMid !== null && pointInRing([bestMid, sy], ring)) {
        return [bestMid, sy];
      }
    }
    return [(minX + maxX) * 0.5, (minY + maxY) * 0.5];
  }

  function computePolygonLabelPoint(geom) {
    if (!geom || !geom.coordinates) return null;
    if (geom.type === "Polygon") {
      return findInteriorPoint(geom.coordinates[0]);
    }
    if (geom.type === "MultiPolygon") {
      let bestRing = null;
      let bestArea = -1;
      for (const poly of geom.coordinates) {
        if (!Array.isArray(poly) || !poly.length) continue;
        const a = Math.abs(ringSignedArea(poly[0]));
        if (a > bestArea) {
          bestArea = a;
          bestRing = poly[0];
        }
      }
      return bestRing ? findInteriorPoint(bestRing) : null;
    }
    return null;
  }

  function buildPolygonLabelPoints(fc) {
    const pts = [];
    for (const feat of (fc && fc.features) || []) {
      const coord = computePolygonLabelPoint(feat.geometry);
      if (coord) {
        pts.push({
          type: "Feature",
          geometry: { type: "Point", coordinates: coord },
          properties: feat.properties || {}
        });
      }
    }
    return { type: "FeatureCollection", features: pts };
  }

  function colorExprForLayer(layer, propKey) {
    const st = layer.style || {};
    const defSym = st.symbol || {};
    const fallback = defSym[propKey] || (propKey === "stroke_color" ? "#1E3A8A" : "#3B82F6");

    if (st.renderer === "categorized" && st.field && Array.isArray(st.categories) && st.categories.length > 0) {
      const expr = ["match", ["to-string", ["coalesce", ["get", st.field], ""]]];
      const seen = new Set();
      for (const cat of st.categories) {
        const key = String(cat.value ?? "");
        if (seen.has(key)) continue;
        seen.add(key);
        const col = (cat.symbol && cat.symbol[propKey]) || fallback;
        expr.push(key, col);
      }
      expr.push((st.default_symbol && st.default_symbol[propKey]) || fallback);
      return expr;
    }

    if (st.renderer === "graduated" && st.field && Array.isArray(st.ranges) && st.ranges.length > 0) {
      const expr = ["case"];
      const valExpr = ["to-number", ["get", st.field]];
      for (let rIdx = 0; rIdx < st.ranges.length; rIdx++) {
        const rng = st.ranges[rIdx];
        const col = (rng.symbol && rng.symbol[propKey]) || fallback;
        const loCmp = rIdx === 0 ? [">=", valExpr, Number(rng.lower)] : [">", valExpr, Number(rng.lower)];
        expr.push(["all", ["has", st.field], loCmp, ["<=", valExpr, Number(rng.upper)]], col);
      }
      expr.push((st.default_symbol && st.default_symbol[propKey]) || fallback);
      return expr;
    }

    if (st.renderer === "rule_based" && Array.isArray(st.rules) && st.rules.length > 0) {
      const expr = ["case"];
      let elseCol = (st.default_symbol && st.default_symbol[propKey]) || fallback;
      let branches = 0;
      for (const rule of st.rules) {
        const col = (rule.symbol && rule.symbol[propKey]) || fallback;
        if (rule.is_else || !Array.isArray(rule.filter)) {
          elseCol = col;
        } else {
          expr.push(rule.filter, col);
          branches += 1;
        }
      }
      if (branches === 0) return elseCol;
      expr.push(elseCol);
      return expr;
    }

    return fallback;
  }

  function numExprForLayer(layer, propKey, fallback, multiplier) {
    const mult = typeof multiplier === "number" ? multiplier : 1;
    const st = layer.style || {};
    const defSym = st.symbol || {};
    const baseVal = typeof defSym[propKey] === "number" ? defSym[propKey] : fallback;

    function resolveNum(symObj) {
      const s = symObj || {};
      const raw = typeof s[propKey] === "number" ? s[propKey] : baseVal;
      return Math.max(0, Math.round(raw * mult * 1000) / 1000);
    }

    if (st.renderer === "categorized" && st.field && Array.isArray(st.categories) && st.categories.length > 0) {
      const expr = ["match", ["to-string", ["coalesce", ["get", st.field], ""]]];
      const seen = new Set();
      const vals = [];
      for (const cat of st.categories) {
        const key = String(cat.value ?? "");
        if (seen.has(key)) continue;
        seen.add(key);
        const v = resolveNum(cat.symbol);
        vals.push(v);
        expr.push(key, v);
      }
      const defV = resolveNum(st.default_symbol);
      vals.push(defV);
      if (vals.every((v) => v === defV)) return defV;
      expr.push(defV);
      return expr;
    }

    if (st.renderer === "graduated" && st.field && Array.isArray(st.ranges) && st.ranges.length > 0) {
      const expr = ["case"];
      const valExpr = ["to-number", ["get", st.field]];
      const vals = [];
      for (let rIdx = 0; rIdx < st.ranges.length; rIdx++) {
        const rng = st.ranges[rIdx];
        const v = resolveNum(rng.symbol);
        vals.push(v);
        const loCmp = rIdx === 0 ? [">=", valExpr, Number(rng.lower)] : [">", valExpr, Number(rng.lower)];
        expr.push(["all", ["has", st.field], loCmp, ["<=", valExpr, Number(rng.upper)]], v);
      }
      const defV = resolveNum(st.default_symbol);
      vals.push(defV);
      if (vals.every((v) => v === defV)) return defV;
      expr.push(defV);
      return expr;
    }

    if (st.renderer === "rule_based" && Array.isArray(st.rules) && st.rules.length > 0) {
      const expr = ["case"];
      let defV = resolveNum(st.default_symbol);
      const vals = [];
      let branches = 0;
      for (const rule of st.rules) {
        const v = resolveNum(rule.symbol);
        vals.push(v);
        if (rule.is_else || !Array.isArray(rule.filter)) {
          defV = v;
        } else {
          expr.push(rule.filter, v);
          branches += 1;
        }
      }
      vals.push(defV);
      if (branches === 0 || vals.every((v) => v === defV)) return defV;
      expr.push(defV);
      return expr;
    }

    return resolveNum(defSym);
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

  const strokeLayerBaseOp = new Map();
  const strokeLayerPassMap = new Map();
  const markerLayerBaseOp = new Map();

  function strokePassLayerEntry(sym, passIdx) {
    if (!sym || !Array.isArray(sym.stroke_layers) || sym.stroke_layers.length === 0) {
      if (passIdx === 0 && sym && sym.has_stroke !== false && Number(sym.stroke_opacity ?? 1) > 0) {
        return {
          color: sym.stroke_color || "#0F172A",
          width: typeof sym.stroke_width === "number" ? sym.stroke_width : 1.5,
          opacity: typeof sym.stroke_opacity === "number" ? sym.stroke_opacity : 1.0,
        };
      }
      return null;
    }
    return passIdx < sym.stroke_layers.length ? sym.stroke_layers[passIdx] : null;
  }

  function strokePassOpacityExpr(layer, passIdx, scale) {
    return symExprForLayer(layer, (s) => {
      const sl = strokePassLayerEntry(s, passIdx);
      if (!sl) return 0;
      const op = typeof sl.opacity === "number" ? sl.opacity : 1.0;
      return Math.max(0, Math.round(op * scale * 1000) / 1000);
    }, 0);
  }

  function hashStringKey(str) {
    let h = 2166136261;
    for (let i = 0; i < str.length; i++) {
      h ^= str.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0).toString(16);
  }

  function decodeDataUriToRgba(dataUri) {
    return new Promise((resolve) => {
      try {
        const img = new Image();
        img.onload = () => {
          try {
            const w = img.naturalWidth || img.width;
            const h = img.naturalHeight || img.height;
            if (!w || !h) {
              resolve(null);
              return;
            }
            const cv = document.createElement("canvas");
            cv.width = w;
            cv.height = h;
            const ctx = cv.getContext("2d");
            ctx.drawImage(img, 0, 0);
            const idata = ctx.getImageData(0, 0, w, h);
            resolve({ width: w, height: h, data: new Uint8Array(idata.data.buffer) });
          } catch (_err) {
            resolve(null);
          }
        };
        img.onerror = () => resolve(null);
        img.src = dataUri;
      } catch (_err) {
        resolve(null);
      }
    });
  }

  async function preloadStyleImages() {
    const tasks = [];
    const queued = new Set();
    for (const layer of config.layers || []) {
      for (const s of collectLayerSymbols(layer)) {
        if (!s) continue;
        if (typeof s.fill_pattern_tile === "string" && s.fill_pattern_tile.startsWith("data:image/png;base64,")) {
          const id = "qpat_" + hashStringKey(s.fill_pattern_tile);
          if (!queued.has(id) && !map.hasImage(id)) {
            queued.add(id);
            const uri = s.fill_pattern_tile;
            tasks.push(
              decodeDataUriToRgba(uri).then((rgba) => {
                if (rgba && !map.hasImage(id)) {
                  map.addImage(id, rgba, { pixelRatio: 1 });
                }
              })
            );
          }
        }
        if (typeof s.marker_icon === "string" && s.marker_icon.startsWith("data:image/png;base64,")) {
          const id = "qmkr_" + hashStringKey(s.marker_icon);
          if (!queued.has(id) && !map.hasImage(id)) {
            queued.add(id);
            const uri = s.marker_icon;
            const pr = Math.max(1, Number(s.marker_icon_pixel_ratio || 2));
            tasks.push(
              decodeDataUriToRgba(uri).then((rgba) => {
                if (rgba && !map.hasImage(id)) {
                  map.addImage(id, rgba, { pixelRatio: pr });
                }
              })
            );
          }
        }
        if (Array.isArray(s.line_markers)) {
          for (const lm of s.line_markers) {
            if (lm && typeof lm.icon === "string" && lm.icon.startsWith("data:image/png;base64,")) {
              const id = "qlm_" + hashStringKey(lm.icon);
              if (!queued.has(id) && !map.hasImage(id)) {
                queued.add(id);
                const uri = lm.icon;
                const pr = Math.max(1, Number(lm.pixel_ratio || 2));
                tasks.push(
                  decodeDataUriToRgba(uri).then((rgba) => {
                    if (rgba && !map.hasImage(id)) {
                      map.addImage(id, rgba, { pixelRatio: pr });
                    }
                  })
                );
              }
            }
          }
        }
      }
    }
    if (tasks.length > 0) {
      await Promise.all(tasks);
    }
  }

  function ensureEmptyPatternImage() {
    const emptyId = "__pat_none__";
    if (!map.hasImage(emptyId)) {
      map.addImage(emptyId, { width: 1, height: 1, data: new Uint8Array([0, 0, 0, 0]) }, { pixelRatio: 1 });
    }
    return emptyId;
  }

  function ensureFillPatternImage(sym) {
    const s = sym || {};
    if (typeof s.fill_pattern_tile === "string" && s.fill_pattern_tile.startsWith("data:image/png;base64,")) {
      const tileId = "qpat_" + hashStringKey(s.fill_pattern_tile);
      if (map.hasImage(tileId)) return tileId;
    }
    const pat = String(s.fill_pattern || "").trim().toLowerCase();
    if (!pat) return ensureEmptyPatternImage();
    const col = String(s.pattern_color || s.fill_color || "#3B82F6");
    const spacing = Math.max(6, Math.min(32, Math.round(Number(s.pattern_spacing || 10))));
    const lw = Math.max(1, Math.min(6, Number(s.pattern_width || 1.6)));
    const angle = Number(s.pattern_angle || 45);
    const patId = (
      "pat_" + pat + "_" + col.replace(/[^a-zA-Z0-9]/g, "") +
      "_s" + spacing + "_w" + Math.round(lw * 10) + "_a" + Math.round(angle)
    );
    if (map.hasImage(patId)) return patId;

    const rawSize = pat === "dots" ? spacing : (pat.startsWith("dense") ? 12 : Math.max(12, spacing * 2));
    const size = rawSize % 2 === 0 ? rawSize : rawSize + 1;
    const half = size / 2;
    const canvas = document.createElement("canvas");
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, size, size);
    ctx.strokeStyle = col;
    ctx.fillStyle = col;
    ctx.lineWidth = lw;
    ctx.lineCap = "square";

    if (pat === "horizontal") {
      const mid = Math.floor(size / 2) + 0.5;
      ctx.beginPath();
      ctx.moveTo(0, mid);
      ctx.lineTo(size, mid);
      ctx.stroke();
    } else if (pat === "vertical") {
      const mid = Math.floor(size / 2) + 0.5;
      ctx.beginPath();
      ctx.moveTo(mid, 0);
      ctx.lineTo(mid, size);
      ctx.stroke();
    } else if (pat === "cross") {
      const mid = Math.floor(size / 2) + 0.5;
      ctx.beginPath();
      ctx.moveTo(0, mid);
      ctx.lineTo(size, mid);
      ctx.moveTo(mid, 0);
      ctx.lineTo(mid, size);
      ctx.stroke();
    } else if (pat === "b_diagonal") {
      for (let off = -size; off <= size; off += half) {
        ctx.beginPath();
        ctx.moveTo(off, 0);
        ctx.lineTo(off + size, size);
        ctx.stroke();
      }
    } else if (pat === "f_diagonal") {
      for (let off = 0; off <= size * 2; off += half) {
        ctx.beginPath();
        ctx.moveTo(off, 0);
        ctx.lineTo(off - size, size);
        ctx.stroke();
      }
    } else if (pat === "diagonal_x") {
      for (let off = -size; off <= size * 2; off += half) {
        ctx.beginPath();
        ctx.moveTo(off, 0);
        ctx.lineTo(off + size, size);
        ctx.moveTo(off, 0);
        ctx.lineTo(off - size, size);
        ctx.stroke();
      }
    } else if (pat === "line_pattern") {
      const rad = (angle * Math.PI) / 180;
      const step = Math.max(5, spacing);
      ctx.save();
      ctx.translate(size / 2, size / 2);
      ctx.rotate(-rad);
      for (let y = -size * 2; y <= size * 2; y += step) {
        ctx.beginPath();
        ctx.moveTo(-size * 2, y);
        ctx.lineTo(size * 2, y);
        ctx.stroke();
      }
      ctx.restore();
    } else if (pat === "dots") {
      const r = Math.max(1.2, Math.min(size * 0.28, lw * 1.1));
      ctx.beginPath();
      ctx.arc(size / 2, size / 2, r, 0, Math.PI * 2);
      ctx.fill();
    } else if (pat.startsWith("dense")) {
      const lvl = Math.max(1, Math.min(7, parseInt(pat.replace("dense", ""), 10) || 4));
      const step = Math.max(2, 9 - lvl);
      for (let y = 1; y < size; y += step) {
        for (let x = (y % 2) ? 1 : 2; x < size; x += step) {
          ctx.fillRect(x, y, 1.4, 1.4);
        }
      }
    }

    const imgData = ctx.getImageData(0, 0, size, size);
    map.addImage(patId, { width: size, height: size, data: new Uint8Array(imgData.data.buffer) }, { pixelRatio: 1 });
    return patId;
  }

  function ensureMarkerIconImage(sym) {
    const s = sym || {};
    if (typeof s.marker_icon === "string" && s.marker_icon.startsWith("data:image/png;base64,")) {
      const nativeId = "qmkr_" + hashStringKey(s.marker_icon);
      if (map.hasImage(nativeId)) return nativeId;
    }
    const shape = String(s.marker_shape || "circle").toLowerCase();
    const radius = Math.max(3, Math.min(28, Number(s.radius || 6)));
    const sw = s.has_stroke === false ? 0 : Math.max(0, Number(s.stroke_width || 1.2));
    const fillOp = s.has_fill === false ? 0 : (typeof s.fill_opacity === "number" ? s.fill_opacity : 1.0);
    const strokeOp = s.has_stroke === false ? 0 : (typeof s.stroke_opacity === "number" ? s.stroke_opacity : 1.0);
    const fillCol = String(s.fill_color || "#3B82F6");
    const strokeCol = String(s.stroke_color || "#1E3A8A");
    const iconId = (
      "mkr_" + shape + "_" + fillCol.replace(/[^a-zA-Z0-9]/g, "") + "_" + strokeCol.replace(/[^a-zA-Z0-9]/g, "") +
      "_r" + Math.round(radius * 10) + "_fo" + Math.round(fillOp * 100) + "_sw" + Math.round(sw * 10)
    );
    if (map.hasImage(iconId)) return iconId;

    const pxScale = 2;
    const dim = Math.max(24, Math.ceil((radius + sw + 3) * 2 * pxScale));
    const canvas = document.createElement("canvas");
    canvas.width = dim;
    canvas.height = dim;
    const ctx = canvas.getContext("2d");
    const cx = dim / 2;
    const cy = dim / 2;
    const r = radius * pxScale;
    ctx.clearRect(0, 0, dim, dim);
    ctx.beginPath();

    if (shape === "square") {
      ctx.rect(cx - r, cy - r, r * 2, r * 2);
    } else if (shape === "diamond") {
      ctx.moveTo(cx, cy - r);
      ctx.lineTo(cx + r, cy);
      ctx.lineTo(cx, cy + r);
      ctx.lineTo(cx - r, cy);
      ctx.closePath();
    } else if (shape === "triangle") {
      ctx.moveTo(cx, cy - r);
      ctx.lineTo(cx + r * 0.9, cy + r * 0.8);
      ctx.lineTo(cx - r * 0.9, cy + r * 0.8);
      ctx.closePath();
    } else if (shape === "star") {
      for (let i = 0; i < 10; i++) {
        const rad = i % 2 === 0 ? r : r * 0.45;
        const a = -Math.PI / 2 + (i * Math.PI) / 5;
        const px = cx + Math.cos(a) * rad;
        const py = cy + Math.sin(a) * rad;
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
    } else if (shape === "pentagon" || shape === "hexagon") {
      const sides = shape === "pentagon" ? 5 : 6;
      for (let i = 0; i < sides; i++) {
        const a = -Math.PI / 2 + (i * Math.PI * 2) / sides;
        const px = cx + Math.cos(a) * r;
        const py = cy + Math.sin(a) * r;
        if (i === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      }
      ctx.closePath();
    } else if (shape === "cross") {
      ctx.moveTo(cx - r, cy);
      ctx.lineTo(cx + r, cy);
      ctx.moveTo(cx, cy - r);
      ctx.lineTo(cx, cy + r);
    } else if (shape === "x") {
      const d = r * 0.78;
      ctx.moveTo(cx - d, cy - d);
      ctx.lineTo(cx + d, cy + d);
      ctx.moveTo(cx + d, cy - d);
      ctx.lineTo(cx - d, cy + d);
    } else {
      ctx.arc(cx, cy, r, 0, Math.PI * 2);
    }

    if (fillOp > 0 && shape !== "cross" && shape !== "x") {
      ctx.fillStyle = hexToRgba(fillCol, fillOp);
      ctx.fill();
    }
    if ((sw > 0 && strokeOp > 0) || shape === "cross" || shape === "x") {
      ctx.strokeStyle = hexToRgba(strokeCol, Math.max(0.2, strokeOp || 1));
      ctx.lineWidth = Math.max(1.5, sw * pxScale);
      ctx.lineJoin = "round";
      ctx.lineCap = "round";
      ctx.stroke();
    }

    const imgData = ctx.getImageData(0, 0, dim, dim);
    map.addImage(iconId, { width: dim, height: dim, data: new Uint8Array(imgData.data.buffer) }, { pixelRatio: pxScale });
    return iconId;
  }

  function collectLayerSymbols(layer) {
    const st = layer.style || {};
    const syms = [];
    if (st.symbol) syms.push(st.symbol);
    if (st.default_symbol) syms.push(st.default_symbol);
    if (Array.isArray(st.categories)) {
      for (const c of st.categories) if (c && c.symbol) syms.push(c.symbol);
    }
    if (Array.isArray(st.ranges)) {
      for (const r of st.ranges) if (r && r.symbol) syms.push(r.symbol);
    }
    if (Array.isArray(st.rules)) {
      for (const r of st.rules) if (r && r.symbol) syms.push(r.symbol);
    }
    return syms;
  }

  function symExprForLayer(layer, resolver, fallbackVal) {
    const st = layer.style || {};
    const defVal = resolver(st.default_symbol || st.symbol || {});
    if (st.renderer === "categorized" && st.field && Array.isArray(st.categories) && st.categories.length > 0) {
      const expr = ["match", ["to-string", ["coalesce", ["get", st.field], ""]]];
      const seen = new Set();
      for (const cat of st.categories) {
        const key = String(cat.value ?? "");
        if (seen.has(key)) continue;
        seen.add(key);
        expr.push(key, resolver(cat.symbol || st.symbol || {}));
      }
      expr.push(defVal || fallbackVal);
      return expr;
    }
    if (st.renderer === "graduated" && st.field && Array.isArray(st.ranges) && st.ranges.length > 0) {
      const expr = ["case"];
      const valExpr = ["to-number", ["get", st.field]];
      for (let rIdx = 0; rIdx < st.ranges.length; rIdx++) {
        const rng = st.ranges[rIdx];
        const loCmp = rIdx === 0 ? [">=", valExpr, Number(rng.lower)] : [">", valExpr, Number(rng.lower)];
        expr.push(
          ["all", ["has", st.field], loCmp, ["<=", valExpr, Number(rng.upper)]],
          resolver(rng.symbol || st.symbol || {})
        );
      }
      expr.push(defVal || fallbackVal);
      return expr;
    }
    if (st.renderer === "rule_based" && Array.isArray(st.rules) && st.rules.length > 0) {
      const expr = ["case"];
      let elseVal = defVal || fallbackVal;
      let branches = 0;
      for (const rule of st.rules) {
        const v = resolver(rule.symbol || st.symbol || {});
        if (rule.is_else || !Array.isArray(rule.filter)) {
          elseVal = v;
        } else {
          expr.push(rule.filter, v);
          branches += 1;
        }
      }
      if (branches === 0) return elseVal;
      expr.push(elseVal);
      return expr;
    }
    return resolver(st.symbol || {}) || fallbackVal;
  }

  function layerUrlsFor(layer) {
    if (Array.isArray(layer.data_urls) && layer.data_urls.length) return layer.data_urls;
    if (layer.data_url) return [layer.data_url];
    return [];
  }

  function ensureLineMarkerIconImage(lm) {
    const m = lm || {};
    if (typeof m.icon === "string" && m.icon.startsWith("data:image/png;base64,")) {
      const nativeId = "qlm_" + hashStringKey(m.icon);
      if (map.hasImage(nativeId)) return nativeId;
    }
    const shape = String(m.shape || "line").toLowerCase();
    const sz = Math.max(4, Math.min(28, Number(m.size || 8)));
    const sw = Math.max(1.0, Math.min(5, Number(m.stroke_width || 1.2)));
    const ang = Number(m.angle || 0);
    const col = String(m.stroke_color || m.color || "#0F172A");
    const fillCol = String(m.color || col);
    const iconId = (
      "lwm_" + shape + "_" + fillCol.replace(/[^a-zA-Z0-9]/g, "") + "_" +
      col.replace(/[^a-zA-Z0-9]/g, "") + "_s" + Math.round(sz * 10) +
      "_w" + Math.round(sw * 10) + "_a" + Math.round(ang)
    );
    if (map.hasImage(iconId)) return iconId;

    const pxScale = 2;
    let cw = Math.max(16, Math.ceil((sz + sw + 4) * pxScale));
    let ch = cw;
    if (shape === "wave") {
      const wl = Math.max(10, Math.min(28, Number(m.wavelength || 14)));
      const amp = Math.max(1.5, Math.min(6, Number(m.amplitude || 2.4)));
      cw = Math.ceil(wl * pxScale);
      ch = Math.ceil((amp * 2 + sw + 4) * pxScale);
    }
    const canvas = document.createElement("canvas");
    canvas.width = cw;
    canvas.height = ch;
    const ctx = canvas.getContext("2d");
    const cx = cw / 2;
    const cy = ch / 2;
    const r = (sz / 2) * pxScale;
    ctx.clearRect(0, 0, cw, ch);
    ctx.save();
    ctx.translate(cx, cy);
    if (shape !== "wave" && Math.abs(ang) > 0.1) {
      ctx.rotate((ang * Math.PI) / 180);
    }
    ctx.strokeStyle = col;
    ctx.fillStyle = fillCol;
    ctx.lineWidth = sw * pxScale;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";

    if (shape === "line") {
      ctx.beginPath();
      ctx.moveTo(0, -r);
      ctx.lineTo(0, r);
      ctx.stroke();
    } else if (shape === "wave") {
      const ampPx = Math.max(1.5, Math.min(6, Number(m.amplitude || 2.4))) * pxScale;
      ctx.beginPath();
      for (let x = 0; x <= cw; x += 2) {
        const y = Math.sin((x / cw) * Math.PI * 2) * ampPx;
        if (x === 0) ctx.moveTo(x - cx, y);
        else ctx.lineTo(x - cx, y);
      }
      ctx.stroke();
    } else if (shape === "arrow") {
      ctx.beginPath();
      ctx.moveTo(-r * 0.7, -r * 0.65);
      ctx.lineTo(r * 0.7, 0);
      ctx.lineTo(-r * 0.7, r * 0.65);
      ctx.closePath();
      ctx.fill();
    } else if (shape === "square") {
      ctx.fillRect(-r, -r, r * 2, r * 2);
      ctx.strokeRect(-r, -r, r * 2, r * 2);
    } else if (shape === "diamond") {
      ctx.beginPath();
      ctx.moveTo(0, -r); ctx.lineTo(r, 0); ctx.lineTo(0, r); ctx.lineTo(-r, 0); ctx.closePath();
      ctx.fill(); ctx.stroke();
    } else if (shape === "triangle") {
      ctx.beginPath();
      ctx.moveTo(0, -r); ctx.lineTo(r * 0.9, r * 0.8); ctx.lineTo(-r * 0.9, r * 0.8); ctx.closePath();
      ctx.fill(); ctx.stroke();
    } else if (shape === "cross") {
      ctx.beginPath(); ctx.moveTo(-r, 0); ctx.lineTo(r, 0); ctx.moveTo(0, -r); ctx.lineTo(0, r); ctx.stroke();
    } else if (shape === "x") {
      const d = r * 0.75;
      ctx.beginPath(); ctx.moveTo(-d, -d); ctx.lineTo(d, d); ctx.moveTo(d, -d); ctx.lineTo(-d, d); ctx.stroke();
    } else {
      ctx.beginPath(); ctx.arc(0, 0, r * 0.85, 0, Math.PI * 2); ctx.fill();
    }
    ctx.restore();
    const imgData = ctx.getImageData(0, 0, cw, ch);
    map.addImage(iconId, imgData, { pixelRatio: pxScale });
    return iconId;
  }

  function collectRendererBranches(layer) {
    const st = layer.style || {};
    const defSym = st.default_symbol || st.symbol || {};
    if (st.renderer === "categorized" && st.field && Array.isArray(st.categories) && st.categories.length > 0) {
      const valExpr = ["to-string", ["coalesce", ["get", st.field], ""]];
      return st.categories.map((cat) => ({
        filter: ["==", valExpr, String(cat.value ?? "")],
        sym: cat.symbol || defSym,
      }));
    }
    if (st.renderer === "graduated" && st.field && Array.isArray(st.ranges) && st.ranges.length > 0) {
      const valExpr = ["to-number", ["get", st.field]];
      return st.ranges.map((rng, idx) => ({
        filter: ["all", ["has", st.field], idx === 0 ? [">=", valExpr, Number(rng.lower)] : [">", valExpr, Number(rng.lower)], ["<=", valExpr, Number(rng.upper)]],
        sym: rng.symbol || defSym,
      }));
    }
    if (st.renderer === "rule_based" && Array.isArray(st.rules) && st.rules.length > 0) {
      const nonElse = st.rules.filter((r) => !r.is_else && Array.isArray(r.filter));
      const out = [];
      for (const r of st.rules) {
        if (r.is_else || !Array.isArray(r.filter)) {
          if (nonElse.length > 0) {
            out.push({ filter: ["!", ["any", ...nonElse.map((nr) => nr.filter)]], sym: r.symbol || defSym });
          } else {
            out.push({ filter: null, sym: r.symbol || defSym });
          }
        } else {
          out.push({ filter: r.filter, sym: r.symbol || defSym });
        }
      }
      return out;
    }
    return [{ filter: null, sym: st.symbol || defSym }];
  }

  function combineAndFilter(baseF, extraF) {
    if (!baseF && !extraF) return null;
    if (!baseF) return extraF;
    if (!extraF) return baseF;
    return ["all", baseF, extraF];
  }

  function addLineMarkerSymbolLayers(baseId, srcId, filterExpr, vis, opacity, sym, createdIds, keySuffix) {
    const markers = Array.isArray(sym && sym.line_markers) ? sym.line_markers.slice() : [];
    if (sym && sym.line_wave && markers.length === 0) {
      const wl = Math.max(10, Math.min(28, Number(sym.wave_wavelength || 14)));
      markers.push({
        kind: "wave",
        shape: "wave",
        wavelength: wl,
        amplitude: Number(sym.wave_amplitude || 2.4),
        size: 8,
        spacing: wl,
        rotate: true,
        angle: 0,
        color: sym.stroke_color || "#0C64FF",
        stroke_color: sym.stroke_color || "#0C64FF",
        stroke_width: Math.max(1.0, Math.min(3.5, Number(sym.stroke_width || 1.4))),
        opacity: typeof sym.stroke_opacity === "number" ? sym.stroke_opacity : 1.0,
        icon: "",
        pixel_ratio: 2,
      });
    }
    markers.forEach((lm, mIdx) => {
      const mId = baseId + "_lm" + keySuffix + "_" + mIdx;
      const iconId = ensureLineMarkerIconImage(lm);
      const spacing = Math.max(4, Math.round(Number(lm.spacing || 14)));
      const baseOp = typeof lm.opacity === "number" ? lm.opacity : 1.0;
      const layout = {
        visibility: vis,
        "symbol-placement": "line",
        "symbol-spacing": spacing,
        "icon-image": iconId,
        "icon-rotation-alignment": lm.rotate === false ? "viewport" : "map",
        "icon-pitch-alignment": "map",
        "icon-allow-overlap": true,
        "icon-ignore-placement": true,
      };
      const cfg = {
        id: mId,
        type: "symbol",
        source: srcId,
        layout: layout,
        paint: {
          "icon-opacity": Math.max(0, Math.round(baseOp * opacity * 1000) / 1000),
        },
      };
      if (filterExpr) {
        cfg.filter = filterExpr;
        layerBaseFilters.set(mId, filterExpr);
      }
      map.addLayer(cfg);
      markerLayerBaseOp.set(mId, baseOp);
      createdIds.push(mId);
    });
  }

  function addStrokeLayers(baseId, srcId, filterExpr, vis, opacity, layer, strokeCol, strokeWidthExpr, strokeOpExpr, dashArr, lineCap, lineJoin, createdIds) {
    const st = layer.style || {};
    const sym = st.symbol || {};
    if (st.renderer === "single") {
      const passes = Array.isArray(sym.stroke_layers) && sym.stroke_layers.length
        ? sym.stroke_layers
        : (sym.has_stroke !== false && !sym.line_wave && Number(sym.stroke_width ?? 1.5) > 0
            ? [{ color: sym.stroke_color || "#0F172A", width: typeof sym.stroke_width === "number" ? sym.stroke_width : 1.5, opacity: typeof sym.stroke_opacity === "number" ? sym.stroke_opacity : 1.0, dash: dashArr, cap: lineCap, join: lineJoin, offset: 0 }]
            : []);
      if (!sym.line_wave) {
        passes.forEach((sl, sIdx) => {
          const sId = passes.length > 1 ? (baseId + "_s" + sIdx) : baseId;
          const baseOp = typeof sl.opacity === "number" ? sl.opacity : 1.0;
          const paint = {
            "line-color": sl.color || "#0F172A",
            "line-width": typeof sl.width === "number" ? sl.width : 1.5,
            "line-opacity": Math.max(0, Math.round(baseOp * opacity * 1000) / 1000)
          };
          if (Array.isArray(sl.dash) && sl.dash.length >= 2 && sl.dash.some((v) => v > 0)) {
            paint["line-dasharray"] = sl.dash;
          }
          if (typeof sl.offset === "number" && Math.abs(sl.offset) > 0.01) {
            paint["line-offset"] = sl.offset;
          }
          const cfg = {
            id: sId,
            type: "line",
            source: srcId,
            layout: { visibility: vis, "line-join": sl.join || "round", "line-cap": sl.cap || "round" },
            paint: paint
          };
          if (filterExpr) {
            cfg.filter = filterExpr;
            layerBaseFilters.set(sId, filterExpr);
          }
          map.addLayer(cfg);
          strokeLayerBaseOp.set(sId, baseOp);
          createdIds.push(sId);
        });
      }
      addLineMarkerSymbolLayers(baseId, srcId, filterExpr, vis, opacity, sym, createdIds, "0");
      return;
    }

    // Non-single renderers: group each pass by exact (dash, offset, cap, join) signature
    const branches = collectRendererBranches(layer);
    const maxPasses = Math.min(4, branches.reduce((acc, br) => {
      const s = br.sym || {};
      const cnt = Array.isArray(s.stroke_layers) && s.stroke_layers.length
        ? s.stroke_layers.length
        : (s.has_stroke !== false && Number(s.stroke_width ?? 1.5) > 0 ? 1 : 0);
      return Math.max(acc, cnt);
    }, 0));

    for (let pIdx = 0; pIdx < maxPasses; pIdx++) {
      const groups = new Map();
      for (const br of branches) {
        const s = br.sym || {};
        if (s.line_wave) continue;
        const sl = strokePassLayerEntry(s, pIdx);
        if (!sl || Number(sl.width ?? 0) <= 0 || Number(sl.opacity ?? 1) <= 0.001) continue;
        const dash = Array.isArray(sl.dash) && sl.dash.length >= 2 && sl.dash.some((v) => v > 0) ? sl.dash : null;
        const off = typeof sl.offset === "number" && Math.abs(sl.offset) > 0.01 ? Math.round(sl.offset * 100) / 100 : 0;
        const cap = sl.cap || lineCap || "round";
        const join = sl.join || lineJoin || "round";
        const sig = JSON.stringify([dash, off, cap, join]);
        if (!groups.has(sig)) {
          groups.set(sig, { dash, off, cap, join, items: [] });
        }
        groups.get(sig).items.push({ filter: br.filter, sl });
      }
      let gIdx = 0;
      for (const grp of groups.values()) {
        const subId = baseId + "_p" + pIdx + "_g" + gIdx;
        gIdx += 1;
        const colorExpr = ["case"];
        const widthExpr = ["case"];
        const opExpr = ["case"];
        const allFilters = [];
        for (const it of grp.items) {
          if (it.filter) {
            colorExpr.push(it.filter, it.sl.color || "#0F172A");
            widthExpr.push(it.filter, typeof it.sl.width === "number" ? it.sl.width : 1.5);
            opExpr.push(it.filter, Math.max(0, Math.round(Number(it.sl.opacity ?? 1.0) * opacity * 1000) / 1000));
            allFilters.push(it.filter);
          }
        }
        const firstSl = grp.items[0].sl;
        const paint = {};
        if (allFilters.length === grp.items.length && allFilters.length > 0) {
          colorExpr.push(firstSl.color || "#0F172A");
          widthExpr.push(typeof firstSl.width === "number" ? firstSl.width : 1.5);
          opExpr.push(Math.max(0, Math.round(Number(firstSl.opacity ?? 1.0) * opacity * 1000) / 1000));
          paint["line-color"] = colorExpr;
          paint["line-width"] = widthExpr;
          paint["line-opacity"] = opExpr;
        } else {
          paint["line-color"] = firstSl.color || "#0F172A";
          paint["line-width"] = typeof firstSl.width === "number" ? firstSl.width : 1.5;
          paint["line-opacity"] = Math.max(0, Math.round(Number(firstSl.opacity ?? 1.0) * opacity * 1000) / 1000);
        }
        if (grp.dash) paint["line-dasharray"] = grp.dash;
        if (grp.off !== 0) paint["line-offset"] = grp.off;

        const grpFilter = allFilters.length === 1
          ? allFilters[0]
          : (allFilters.length > 1 ? ["any", ...allFilters] : null);
        const combinedF = combineAndFilter(filterExpr, grpFilter);
        const cfg = {
          id: subId,
          type: "line",
          source: srcId,
          layout: { visibility: vis, "line-join": grp.join, "line-cap": grp.cap },
          paint: paint,
        };
        if (combinedF) {
          cfg.filter = combinedF;
          layerBaseFilters.set(subId, combinedF);
        }
        map.addLayer(cfg);
        strokeLayerPassMap.set(subId, pIdx);
        createdIds.push(subId);
      }
    }

    // Add per-category/range/rule line_markers (e.g. Chemin de fer sleepers) and wave symbols (e.g. Digues)
    branches.forEach((br, bIdx) => {
      const s = br.sym || {};
      if ((Array.isArray(s.line_markers) && s.line_markers.length > 0) || s.line_wave) {
        const combinedF = combineAndFilter(filterExpr, br.filter);
        addLineMarkerSymbolLayers(baseId, srcId, combinedF, vis, opacity, s, createdIds, String(bIdx));
      }
    });
  }

  function addGeoJsonPartToMap(layer, srcId, idSuffix, vis, opacity, createdIds) {
    const emptyFc = { type: "FeatureCollection", features: [] };
    map.addSource(srcId, { type: "geojson", data: emptyFc });
    const st = layer.style || {};
    const sym = st.symbol || {};
    const fillCol = colorExprForLayer(layer, "fill_color");
    const strokeCol = colorExprForLayer(layer, "stroke_color");
    const fillOpExpr = numExprForLayer(layer, "fill_opacity", 0.78, opacity);
    const strokeOpExpr = numExprForLayer(layer, "stroke_opacity", 1.0, opacity);
    const strokeWidthExpr = numExprForLayer(layer, "stroke_width", 1.5, 1);
    const radiusExpr = numExprForLayer(layer, "radius", 6, 1);
    const dashArr = Array.isArray(sym.line_dash) && sym.line_dash.length >= 2 && sym.line_dash.some((v) => v > 0)
      ? sym.line_dash
      : null;
    const lineCap = sym.line_cap || "round";
    const lineJoin = sym.line_join || "round";
    const gType = String(layer.geometry_type || "polygon").toLowerCase();

    if (gType.includes("point")) {
      const pId = "lyr_" + layer.published_name + idSuffix + "_pts";
      const allSyms = collectLayerSymbols(layer);
      const hasCustomMarker = allSyms.some((s) => s && ((typeof s.marker_icon === "string" && s.marker_icon.startsWith("data:image/png;base64,")) || (s.marker_shape && s.marker_shape !== "circle")));
      if (hasCustomMarker) {
        const iconExpr = symExprForLayer(layer, (s) => ensureMarkerIconImage(s), ensureMarkerIconImage(sym));
        map.addLayer({
          id: pId,
          type: "symbol",
          source: srcId,
          layout: {
            visibility: vis,
            "icon-image": iconExpr,
            "icon-allow-overlap": true,
            "icon-ignore-placement": true
          },
          paint: {
            "icon-opacity": opacity
          }
        });
      } else {
        const ptFillOp = numExprForLayer(layer, "fill_opacity", 1.0, opacity);
        map.addLayer({
          id: pId,
          type: "circle",
          source: srcId,
          layout: { visibility: vis },
          paint: {
            "circle-radius": radiusExpr,
            "circle-color": fillCol,
            "circle-opacity": ptFillOp,
            "circle-stroke-color": strokeCol,
            "circle-stroke-width": strokeWidthExpr,
            "circle-stroke-opacity": strokeOpExpr
          }
        });
      }
      createdIds.push(pId);
    } else if (gType.includes("line")) {
      const lId = "lyr_" + layer.published_name + idSuffix + "_line";
      addStrokeLayers(lId, srcId, null, vis, opacity, layer, strokeCol, strokeWidthExpr, strokeOpExpr, dashArr, lineCap, lineJoin, createdIds);
    } else {
      const fId = "lyr_" + layer.published_name + idSuffix + "_fill";
      const oId = "lyr_" + layer.published_name + idSuffix + "_outline";
      const polyFilter = ["==", ["geometry-type"], "Polygon"];
      map.addLayer({
        id: fId,
        type: "fill",
        source: srcId,
        filter: polyFilter,
        layout: { visibility: vis },
        paint: {
          "fill-color": fillCol,
          "fill-opacity": fillOpExpr
        }
      });
      layerBaseFilters.set(fId, polyFilter);
      createdIds.push(fId);

      const allSyms = collectLayerSymbols(layer);
      const hasPattern = allSyms.some((s) => s && (s.fill_pattern || (typeof s.fill_pattern_tile === "string" && s.fill_pattern_tile.startsWith("data:image/png;base64,"))));
      if (hasPattern) {
        const patLyrId = "lyr_" + layer.published_name + idSuffix + "_pattern";
        const patExpr = symExprForLayer(layer, (s) => ensureFillPatternImage(s), ensureEmptyPatternImage());
        const patOpExpr = numExprForLayer(layer, "pattern_opacity", 1.0, opacity);
        map.addLayer({
          id: patLyrId,
          type: "fill",
          source: srcId,
          filter: polyFilter,
          layout: { visibility: vis },
          paint: {
            "fill-pattern": patExpr,
            "fill-opacity": patOpExpr
          }
        });
        layerBaseFilters.set(patLyrId, polyFilter);
        createdIds.push(patLyrId);
      }

      addStrokeLayers(oId, srcId, polyFilter, vis, opacity, layer, strokeCol, strokeWidthExpr, strokeOpExpr, dashArr, lineCap, lineJoin, createdIds);
    }

    if (st.labels && st.labels.enabled && st.labels.field) {
      const tId = "lyr_" + layer.published_name + idSuffix + "_labels";
      const isPoly = !gType.includes("point") && !gType.includes("line");
      let labelSourceId = srcId;
      const labelLayout = {
        visibility: vis,
        "text-field": ["to-string", ["coalesce", ["get", st.labels.field], ""]],
        "text-size": Number(st.labels.size || 11),
        "text-font": ["Noto Sans Regular"],
        "text-allow-overlap": false,
        "text-padding": 6
      };
      if (isPoly) {
        labelSourceId = srcId + "_labels";
        map.addSource(labelSourceId, { type: "geojson", data: emptyFc });
        labelLayout["text-anchor"] = "center";
        labelLayout["text-offset"] = [0, 0];
      } else if (gType.includes("line")) {
        labelLayout["symbol-placement"] = "line";
        labelLayout["symbol-spacing"] = 350;
        labelLayout["text-max-angle"] = 30;
      } else {
        labelLayout["text-anchor"] = "top";
        labelLayout["text-offset"] = [0, 0.9];
      }
      map.addLayer({
        id: tId,
        type: "symbol",
        source: labelSourceId,
        layout: labelLayout,
        paint: {
          "text-color": st.labels.color || "#0F172A",
          "text-halo-color": st.labels.halo_color || "#FFFFFF",
          "text-halo-width": typeof st.labels.halo_width === "number" ? st.labels.halo_width : 1.5
        }
      });
      createdIds.push(tId);
    }
  }

  function resolveImageLayerUrl(layer) {
    const inlineImgs = window.__GEOSYNC_IMAGES__ || {};
    if (window.location.protocol === "file:" && inlineImgs[layer.published_name]) {
      return inlineImgs[layer.published_name];
    }
    if (layer.data_url) {
      const sep = layer.data_url.includes("?") ? "&" : "?";
      return layer.data_url + sep + "_v=" + encodeURIComponent(config.build_version || syncVersion);
    }
    return inlineImgs[layer.published_name] || BLANK_WMS_PNG;
  }

  function addDataLayersToMap() {
    const orderedBottomToTop = [...(config.layers || [])].reverse();
    for (const layer of orderedBottomToTop) {
      const vis = layer.visible !== false ? "visible" : "none";
      const opacity = typeof layer.opacity === "number" ? layer.opacity : 1.0;
      const createdIds = [];

      if (layer.mode === "wms") {
        const srcId = "src_" + layer.published_name;
        const initVp =
          layer.visible !== false
            ? computeWmsViewport(layer, syncVersion)
            : {
                url: BLANK_WMS_PNG,
                coordinates: [
                  [-180, 85],
                  [180, 85],
                  [180, -85],
                  [-180, -85]
                ]
              };
        map.addSource(srcId, {
          type: "image",
          url: initVp.url,
          coordinates: initVp.coordinates
        });
        const rId = "lyr_" + layer.published_name + "_wms";
        map.addLayer({
          id: rId,
          type: "raster",
          source: srcId,
          layout: { visibility: vis },
          paint: { "raster-opacity": opacity, "raster-fade-duration": 0 }
        });
        createdIds.push(rId);
      } else if (layer.mode === "image") {
        const b = Array.isArray(layer.bounds) && layer.bounds.length === 4 ? layer.bounds.map(Number) : null;
        if (b && b.every(Number.isFinite)) {
          const srcId = "src_" + layer.published_name;
          map.addSource(srcId, {
            type: "image",
            url: resolveImageLayerUrl(layer),
            coordinates: [
              [b[0], b[3]],
              [b[2], b[3]],
              [b[2], b[1]],
              [b[0], b[1]]
            ]
          });
          const rId = "lyr_" + layer.published_name + "_img";
          map.addLayer({
            id: rId,
            type: "raster",
            source: srcId,
            layout: { visibility: vis },
            paint: { "raster-opacity": opacity, "raster-fade-duration": 0 }
          });
          createdIds.push(rId);
        }
      } else {
        const urls = layerUrlsFor(layer);
        const partCount = Math.max(1, urls.length);
        for (let pIdx = 0; pIdx < partCount; pIdx++) {
          const idSuffix = partCount === 1 ? "" : ("_p" + pIdx);
          const srcId = "src_" + layer.published_name + idSuffix;
          addGeoJsonPartToMap(layer, srcId, idSuffix, vis, opacity, createdIds);
        }
      }

      layerMapIds.set(layer.published_name, createdIds);
    }

    initMeasureLayers();
    initHighlightLayers();
  }

  function initHighlightLayers() {
    if (!map.getSource("highlight-src")) {
      map.addSource("highlight-src", {
        type: "geojson",
        data: { type: "FeatureCollection", features: [] }
      });
    }
    if (!map.getLayer("highlight-fill")) {
      map.addLayer({
        id: "highlight-fill",
        type: "fill",
        source: "highlight-src",
        filter: ["==", ["geometry-type"], "Polygon"],
        paint: { "fill-color": "#F59E0B", "fill-opacity": 0.25 }
      });
    }
    if (!map.getLayer("highlight-line")) {
      map.addLayer({
        id: "highlight-line",
        type: "line",
        source: "highlight-src",
        paint: { "line-color": "#F59E0B", "line-width": 4, "line-opacity": 0.95 }
      });
    }
    if (!map.getLayer("highlight-pt")) {
      map.addLayer({
        id: "highlight-pt",
        type: "circle",
        source: "highlight-src",
        filter: ["==", ["geometry-type"], "Point"],
        paint: {
          "circle-radius": 9,
          "circle-color": "#F59E0B",
          "circle-opacity": 0.85,
          "circle-stroke-color": "#FFFFFF",
          "circle-stroke-width": 2.5
        }
      });
    }
  }

  function clearHighlight() {
    const src = map.getSource("highlight-src");
    if (src && typeof src.setData === "function") {
      src.setData({ type: "FeatureCollection", features: [] });
    }
  }

  function highlightFeatureGeometry(geom) {
    const src = map.getSource("highlight-src");
    if (!src || typeof src.setData !== "function") return;
    if (!geom || !geom.type) { clearHighlight(); return; }
    src.setData({ type: "FeatureCollection", features: [{ type: "Feature", geometry: geom, properties: {} }] });
  }

  function applyLayerVisibility(layer, visible) {
    layer.visible = visible;
    const ids = layerMapIds.get(layer.published_name) || [];
    for (const id of ids) {
      if (map.getLayer(id)) {
        map.setLayoutProperty(id, "visibility", visible ? "visible" : "none");
      }
    }
    if (visible && layer.mode === "wms") {
      const src = map.getSource("src_" + layer.published_name);
      if (src && typeof src.updateImage === "function") {
        src.updateImage(computeWmsViewport(layer, syncVersion));
      }
    }
  }

  function applyLayerOpacity(layer, opacity) {
    layer.opacity = opacity;
    const ids = layerMapIds.get(layer.published_name) || [];
    for (const id of ids) {
      const mLyr = map.getLayer(id);
      if (!mLyr) continue;
      if (mLyr.type === "raster") {
        map.setPaintProperty(id, "raster-opacity", opacity);
      } else if (mLyr.type === "fill") {
        if (id.endsWith("_pattern")) {
          map.setPaintProperty(id, "fill-opacity", numExprForLayer(layer, "pattern_opacity", 1.0, opacity));
        } else {
          map.setPaintProperty(id, "fill-opacity", numExprForLayer(layer, "fill_opacity", 0.78, opacity));
        }
      } else if (mLyr.type === "line") {
        if (strokeLayerBaseOp.has(id)) {
          map.setPaintProperty(id, "line-opacity", Math.max(0, Math.round(strokeLayerBaseOp.get(id) * opacity * 1000) / 1000));
        } else if (strokeLayerPassMap.has(id)) {
          map.setPaintProperty(id, "line-opacity", strokePassOpacityExpr(layer, strokeLayerPassMap.get(id), opacity));
        } else {
          map.setPaintProperty(id, "line-opacity", numExprForLayer(layer, "stroke_opacity", 1.0, opacity));
        }
      } else if (mLyr.type === "circle") {
        map.setPaintProperty(id, "circle-opacity", numExprForLayer(layer, "fill_opacity", 1.0, opacity));
        map.setPaintProperty(id, "circle-stroke-opacity", numExprForLayer(layer, "stroke_opacity", 1.0, opacity));
      } else if (mLyr.type === "symbol" && markerLayerBaseOp.has(id)) {
        map.setPaintProperty(id, "icon-opacity", Math.max(0, Math.round(markerLayerBaseOp.get(id) * opacity * 1000) / 1000));
      } else if (mLyr.type === "symbol" && id.endsWith("_pts")) {
        map.setPaintProperty(id, "icon-opacity", opacity);
      }
    }
  }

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

  function applyCategoryFilterToMap(layer) {
    const st = layer.style || {};
    const selected = activeCategoryFilters.get(layer.published_name);
    const ids = layerMapIds.get(layer.published_name) || [];
    for (const id of ids) {
      if (!map.getLayer(id) || id.endsWith("_labels")) continue;
      const baseF = layerBaseFilters.get(id) || null;
      if (!selected || selected.size === 0 || !st.field) {
        map.setFilter(id, baseF);
      } else {
        const catMatch = ["in", ["to-string", ["coalesce", ["get", st.field], ""]], ["literal", Array.from(selected)]];
        map.setFilter(id, baseF ? ["all", baseF, catMatch] : catMatch);
      }
    }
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
    applyCategoryFilterToMap(layer);
    renderSidebar();
  }

  function applyLayerOrder() {
    const beforeId = map.getLayer("highlight-fill") ? "highlight-fill" : (map.getLayer("measure-fill") ? "measure-fill" : undefined);
    const orderedBottomToTop = [...(config.layers || [])].reverse();
    for (const layer of orderedBottomToTop) {
      const ids = layerMapIds.get(layer.published_name) || [];
      for (const id of ids) {
        if (map.getLayer(id)) {
          map.moveLayer(id, beforeId);
        }
      }
    }
  }

  function moveLayerInOrder(fromIdx, toIdx) {
    const arr = config.layers || [];
    if (fromIdx < 0 || fromIdx >= arr.length || toIdx < 0 || toIdx >= arr.length || fromIdx === toIdx) {
      return;
    }
    const [moved] = arr.splice(fromIdx, 1);
    arr.splice(toIdx, 0, moved);
    applyLayerOrder();
    renderSidebar();
  }

  function applyMapTheme(themeName) {
    const themes = Array.isArray(config.themes) ? config.themes : [];
    const found = themes.find((t) => t && t.name === themeName);
    if (!found) return;
    const visSet = new Set(Array.isArray(found.visible_layers) ? found.visible_layers : []);
    for (const lyr of config.layers || []) {
      const nextVis = visSet.has(lyr.published_name);
      applyLayerVisibility(lyr, nextVis);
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
    if (prevVal && themes.some((t) => t && t.name === prevVal)) {
      sel.value = prevVal;
    }
    bar.classList.remove("hidden");
    if (!sel.dataset.wired) {
      sel.dataset.wired = "1";
      sel.addEventListener("change", () => {
        if (sel.value) applyMapTheme(sel.value);
      });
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
    let lastGroupKey = "";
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
        for (const cb of container.querySelectorAll('input[type="checkbox"]')) {
          cb.checked = nextVis;
        }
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
          (idx === 0 ? " disabled" : "") +
          ">" +
          svgUp +
          "</button>" +
          '<button type="button" class="layer-order-btn layer-down-btn" title="Descendre la couche" aria-label="Descendre la couche"' +
          (idx === allLayers.length - 1 ? " disabled" : "") +
          ">" +
          svgDown +
          "</button>"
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
          const isHidden = opRow.classList.toggle("hidden");
          opToggle.classList.toggle("active", !isHidden);
          if (!isHidden) expandedOpacity.add(layer.published_name);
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
          if (ev.target && ev.target.closest("input, button")) {
            ev.preventDefault();
            return;
          }
          draggedIndex = idx;
          card.classList.add("dragging");
          if (ev.dataTransfer) {
            ev.dataTransfer.effectAllowed = "move";
            ev.dataTransfer.setData("text/plain", String(idx));
          }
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
        card.addEventListener("dragleave", () => {
          card.classList.remove("drag-over-top", "drag-over-bottom");
        });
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
        if (typeof closeSidebarOnMobile === "function") closeSidebarOnMobile();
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
          applyCategoryFilterToMap(layer);
          renderSidebar();
        });
      }

      container.appendChild(card);
    });
  }

  function zoomToLayer(layer) {
    if (Array.isArray(layer.bounds) && layer.bounds.length === 4) {
      map.fitBounds(
        [[layer.bounds[0], layer.bounds[1]], [layer.bounds[2], layer.bounds[3]]],
        { padding: 36, duration: 700 }
      );
      return;
    }
    if (Array.isArray(config.bounds) && config.bounds.length === 4) {
      map.fitBounds(
        [[config.bounds[0], config.bounds[1]], [config.bounds[2], config.bounds[3]]],
        { padding: 36, duration: 700 }
      );
    }
  }

  function zoomToAll(instant) {
    if (Array.isArray(config.bounds) && config.bounds.length === 4) {
      map.fitBounds(
        [[config.bounds[0], config.bounds[1]], [config.bounds[2], config.bounds[3]]],
        { padding: 36, duration: instant ? 0 : 700 }
      );
    }
  }

  // --- Progressive non-blocking GeoJSON loading (eliminates map.on("load") race) ---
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

  function applyGeoJsonToPart(layer, srcId, gj) {
    const src = map.getSource(srcId);
    if (src && typeof src.setData === "function") {
      src.setData(gj);
    }
    const lblSrc = map.getSource(srcId + "_labels");
    if (lblSrc && typeof lblSrc.setData === "function") {
      lblSrc.setData(buildPolygonLabelPoints(gj));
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
          applyGeoJsonToPart(layer, "src_" + layer.published_name, emb);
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
            const idSuffix = partCount === 1 ? "" : ("_p" + pIdx);
            const srcId = "src_" + layer.published_name + idSuffix;
            applyGeoJsonToPart(layer, srcId, gj);
            if (partCount === 1) {
              geojsonCache.set(layer.published_name, gj);
            } else if (gj && Array.isArray(gj.features)) {
              allFeatures.push(...gj.features);
              geojsonCache.set(layer.published_name, { type: "FeatureCollection", features: allFeatures });
            }
            if (partCount > 1) {
              setLayerStatus(layer.published_name, (pIdx + 1) + "/" + partCount);
            }
            tickProgress();
          }
          setLayerStatus(layer.published_name, "");
        } catch (_err) {
          if (embeddedData[layer.published_name]) {
            const emb = embeddedData[layer.published_name];
            geojsonCache.set(layer.published_name, emb);
            applyGeoJsonToPart(layer, "src_" + layer.published_name, emb);
            setLayerStatus(layer.published_name, "");
          } else {
            setLayerStatus(layer.published_name, "Erreur");
          }
          for (let k = 0; k < partCount; k++) tickProgress();
        }
      })();
    }
  }

  renderSidebar();

  let wmsRefreshTimer = null;
  function scheduleWmsViewportRefresh() {
    clearTimeout(wmsRefreshTimer);
    wmsRefreshTimer = setTimeout(refreshAllWmsLayers, 120);
  }

  async function startWhenMapReady() {
    if (!initialHashView) zoomToAll(true);
    await preloadStyleImages();
    addDataLayersToMap();
    loadGeoJsonLayersProgressively();
    map.on("moveend", scheduleWmsViewportRefresh);
    map.on("resize", scheduleWmsViewportRefresh);
  }

  if (map.loaded() || map.isStyleLoaded()) {
    startWhenMapReady();
  } else {
    map.once("load", startWhenMapReady);
  }

  // --- Basemap switching & Visual Gallery (desktop + mobile drawer synced) ---
  function switchBasemap(key) {
    if (BASEMAPS[key] === undefined) return;
    currentBasemap = key;
    if (basemapSel && basemapSel.value !== key) basemapSel.value = key;
    if (basemapSelMobile && basemapSelMobile.value !== key) basemapSelMobile.value = key;
    for (const card of document.querySelectorAll(".bm-card")) {
      card.classList.toggle("active", card.getAttribute("data-bm") === key);
    }

    const bm = BASEMAPS[currentBasemap];
    if (map.getLayer("basemap-ref-layer")) map.removeLayer("basemap-ref-layer");
    if (map.getLayer("basemap-layer")) map.removeLayer("basemap-layer");
    if (map.getSource("basemap-ref")) map.removeSource("basemap-ref");
    if (map.getSource("basemap")) map.removeSource("basemap");
    if (bm) {
      const styleLayers = (map.getStyle() && map.getStyle().layers) || [];
      const firstId = styleLayers.length ? styleLayers[0].id : undefined;
      map.addSource("basemap", {
        type: "raster",
        tiles: bm.tiles,
        tileSize: 256,
        attribution: bm.attribution
      });
      map.addLayer({ id: "basemap-layer", type: "raster", source: "basemap" }, firstId);
      if (bm.refTiles) {
        map.addSource("basemap-ref", {
          type: "raster",
          tiles: bm.refTiles,
          tileSize: 256,
          attribution: bm.attribution
        });
        map.addLayer({ id: "basemap-ref-layer", type: "raster", source: "basemap-ref" }, firstId);
      }
    }
  }

  if (basemapSel) {
    basemapSel.addEventListener("change", () => switchBasemap(basemapSel.value));
  }
  if (basemapSelMobile) {
    basemapSelMobile.addEventListener("change", () => switchBasemap(basemapSelMobile.value));
  }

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

  // --- Measurement tools (Haversine distance & spherical area) ---
  let measureMode = null; // null | "line" | "area"
  let measurePts = [];

  function initMeasureLayers() {
    if (!map.getSource("measure-src")) {
      map.addSource("measure-src", {
        type: "geojson",
        data: { type: "FeatureCollection", features: [] }
      });
    }
    if (!map.getLayer("measure-fill")) {
      map.addLayer({
        id: "measure-fill",
        type: "fill",
        source: "measure-src",
        filter: ["==", ["geometry-type"], "Polygon"],
        paint: { "fill-color": "#10B981", "fill-opacity": 0.22 }
      });
    }
    if (!map.getLayer("measure-line")) {
      map.addLayer({
        id: "measure-line",
        type: "line",
        source: "measure-src",
        paint: { "line-color": "#059669", "line-width": 2.5 }
      });
    }
    if (!map.getLayer("measure-pts")) {
      map.addLayer({
        id: "measure-pts",
        type: "circle",
        source: "measure-src",
        filter: ["==", ["geometry-type"], "Point"],
        paint: {
          "circle-radius": 5,
          "circle-color": "#FFFFFF",
          "circle-stroke-color": "#059669",
          "circle-stroke-width": 2
        }
      });
    }
  }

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
    const src = map.getSource("measure-src");
    const feats = measurePts.map((p) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: p }
    }));
    const valEl = document.getElementById("measure-value");

    if (measureMode === "line" && measurePts.length >= 2) {
      feats.push({ type: "Feature", geometry: { type: "LineString", coordinates: measurePts } });
      let dist = 0;
      for (let i = 1; i < measurePts.length; i++) dist += haversineMeters(measurePts[i - 1], measurePts[i]);
      valEl.textContent = dist >= 1000 ? "Distance : " + (dist / 1000).toFixed(2) + " km" : "Distance : " + Math.round(dist) + " m";
    } else if (measureMode === "area" && measurePts.length >= 3) {
      const closed = [...measurePts, measurePts[0]];
      feats.push({ type: "Feature", geometry: { type: "Polygon", coordinates: [closed] } });
      const area = sphericalAreaSqMeters(measurePts);
      if (area >= 1e6) valEl.textContent = "Surface : " + (area / 1e6).toFixed(3) + " km²";
      else if (area >= 1e4) valEl.textContent = "Surface : " + (area / 1e4).toFixed(2) + " ha";
      else valEl.textContent = "Surface : " + Math.round(area) + " m²";
    } else if (measurePts.length === 1) {
      valEl.textContent = "Point 1 placé — continuez à cliquer...";
    } else {
      valEl.textContent = "Cliquez sur la carte pour commencer la mesure...";
    }
    if (src) src.setData({ type: "FeatureCollection", features: feats });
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
    map.getCanvas().style.cursor = measureMode ? "crosshair" : "";
    updateMeasureDisplay();
  }

  if (btnLine) btnLine.addEventListener("click", () => setMeasureMode("line"));
  if (btnArea) btnArea.addEventListener("click", () => setMeasureMode("area"));
  if (btnLineMobile) btnLineMobile.addEventListener("click", () => {
    setMeasureMode("line");
    closeSidebarOnMobile();
  });
  if (btnAreaMobile) btnAreaMobile.addEventListener("click", () => {
    setMeasureMode("area");
    closeSidebarOnMobile();
  });
  if (btnClear) btnClear.addEventListener("click", () => setMeasureMode(null));
  if (btnMeasureBannerClose) btnMeasureBannerClose.addEventListener("click", () => setMeasureMode(null));

  map.on("dblclick", (e) => {
    if (measureMode) {
      e.preventDefault();
      measureMode = null;
      map.getCanvas().style.cursor = "";
      if (btnLine) btnLine.classList.remove("active");
      if (btnArea) btnArea.classList.remove("active");
      if (btnLineMobile) btnLineMobile.classList.remove("active");
      if (btnAreaMobile) btnAreaMobile.classList.remove("active");
    }
  });

  // --- Smart Identify Popups, Inspector Panel, Highlight & Attribute Table ---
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
      map.fitBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 60, maxZoom: 17, duration: 650 });
      return;
    }
    const c = computeFeatureCenter(geom);
    if (c) map.flyTo({ center: c, zoom: Math.max(map.getZoom(), 15), duration: 650 });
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
          if (currentPopup) { currentPopup.remove(); currentPopup = null; }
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

  function openFeatureInfo(lngLat, records) {
    if (!records || !records.length) return;
    if (config.popup_mode === "panel") {
      if (currentPopup) { currentPopup.remove(); currentPopup = null; }
      openInspectorPanel(records, 0);
      return;
    }
    const insp = document.getElementById("inspector-panel");
    if (insp && !insp.classList.contains("hidden")) {
      openInspectorPanel(records, 0);
      return;
    }
    if (currentPopup) { currentPopup.remove(); currentPopup = null; }
    currentPopup = new maplibregl.Popup({ maxWidth: "min(370px, 90vw)" })
      .setLngLat(lngLat)
      .setDOMContent(buildPopupDom(records, { inPanel: false }))
      .addTo(map);
    currentPopup.on("close", () => {
      if (insp && insp.classList.contains("hidden")) clearHighlight();
    });
  }

  async function queryWmsFeatureInfo(layer, lngLat, point) {
    const size = map.getCanvas();
    const bounds = map.getBounds();
    const sw = maplibregl.MercatorCoordinate.fromLngLat(bounds.getSouthWest());
    const ne = maplibregl.MercatorCoordinate.fromLngLat(bounds.getNorthEast());
    const earth = 20037508.342789244;
    const minx = (sw.x * 2 - 1) * earth;
    const maxx = (ne.x * 2 - 1) * earth;
    const miny = (1 - sw.y * 2) * earth;
    const maxy = (1 - ne.y * 2) * earth;
    const sep = layer.wms_url.includes("?") ? "&" : "?";
    const url =
      layer.wms_url + sep +
      "SERVICE=WMS&VERSION=1.1.1&REQUEST=GetFeatureInfo" +
      "&LAYERS=" + encodeURIComponent(layer.wms_layer) +
      "&QUERY_LAYERS=" + encodeURIComponent(layer.wms_layer) +
      "&INFO_FORMAT=application/json&FEATURE_COUNT=5&SRS=EPSG:3857" +
      "&WIDTH=" + Math.round(size.clientWidth) +
      "&HEIGHT=" + Math.round(size.clientHeight) +
      "&X=" + Math.round(point.x) +
      "&Y=" + Math.round(point.y) +
      "&BBOX=" + [minx, miny, maxx, maxy].join(",");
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
      measurePts.push([e.lngLat.lng, e.lngLat.lat]);
      updateMeasureDisplay();
      return;
    }

    const records = [];
    const vecLayers = (config.layers || []).filter((l) => l.mode === "geojson" && l.visible !== false);
    const vecLayerIds = vecLayers.flatMap((l) => layerMapIds.get(l.published_name) || []).filter((id) => map.getLayer(id));

    if (vecLayerIds.length > 0) {
      const feats = map.queryRenderedFeatures(e.point, { layers: vecLayerIds });
      for (const f of feats) {
        const owner = vecLayers.find((l) => (layerMapIds.get(l.published_name) || []).includes(f.layer.id));
        records.push({
          layerName: owner ? owner.name : f.layer.id,
          geometry: f.geometry || null,
          properties: f.properties || {}
        });
      }
    }

    const wmsLayers = (config.layers || []).filter((l) => l.mode === "wms" && l.visible !== false);
    for (const wl of wmsLayers) {
      const wmsRecs = await queryWmsFeatureInfo(wl, e.lngLat, e.point);
      records.push(...wmsRecs);
    }

    if (records.length > 0) {
      openFeatureInfo(e.lngLat, records);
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
    map.resize();
    renderAttributeTable();
    setTimeout(() => map.resize(), 200);
  }

  const btnAttrTable = document.getElementById("btn-attr-table");
  if (btnAttrTable) {
    btnAttrTable.addEventListener("click", () => {
      if (attrDrawer && !attrDrawer.classList.contains("hidden")) {
        attrDrawer.classList.add("hidden");
        setTimeout(() => map.resize(), 200);
      } else {
        openAttributeTable();
      }
    });
  }
  const attrCloseBtn = document.getElementById("attr-close");
  if (attrCloseBtn && attrDrawer) {
    attrCloseBtn.addEventListener("click", () => {
      attrDrawer.classList.add("hidden");
      setTimeout(() => map.resize(), 200);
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

  // --- Toolbar extras: 3D Tilt, Export PNG, Dark Toggle, Fullscreen, Project Info ---
  const tiltBtn = document.getElementById("btn-tilt-3d");
  if (tiltBtn) {
    let tilted = false;
    tiltBtn.addEventListener("click", () => {
      tilted = !tilted;
      tiltBtn.classList.toggle("active", tilted);
      map.easeTo({ pitch: tilted ? 50 : 0, bearing: tilted ? -14 : 0, duration: 650 });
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
        syncVersion: syncVersion,
        webglCanvas: exportMode === "raw" ? map.getCanvas() : null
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

  // --- Attribute Search (shared across desktop & mobile inputs) ---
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
                geometry: feat.geometry || null,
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

      // WFS JSON attribute search for GeoServer WMS layers when GeoJSON didn't fill quota
      if (matches.length < 12) {
        for (const layer of (config.layers || []).filter((l) => l.mode === "wms" && l.wms_url && l.wms_layer)) {
          const wfsBase = layer.wms_url.replace(/\/wms\/?$/i, "/wfs");
          const wfsUrl =
            wfsBase +
            (wfsBase.includes("?") ? "&" : "?") +
            "SERVICE=WFS&VERSION=1.0.0&REQUEST=GetFeature&TYPENAME=" +
            encodeURIComponent(layer.wms_layer) +
            "&SRSNAME=EPSG:4326&OUTPUTFORMAT=application/json&MAXFEATURES=60";
          try {
            const resp = await fetch(wfsUrl);
            if (resp.ok) {
              const wfsData = await resp.json();
              for (const feat of wfsData.features || []) {
                const props = feat.properties || {};
                for (const [k, v] of Object.entries(props)) {
                  if (v !== null && v !== undefined && String(v).toLowerCase().includes(q)) {
                    matches.push({
                      layerName: layer.name,
                      label: String(v),
                      field: k,
                      geometry: feat.geometry || null,
                      properties: props,
                      center: computeFeatureCenter(feat.geometry)
                    });
                    break;
                  }
                }
                if (matches.length >= 12) break;
              }
            }
          } catch (_e) {
            /* ignore unreachable WFS */
          }
          if (matches.length >= 12) break;
        }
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

  wireSearchBox(
    document.getElementById("search-input"),
    document.getElementById("search-results"),
    "#search-box"
  );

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
    btnMobileSearchClose.addEventListener("click", () => {
      mobileSearchBar.classList.add("hidden");
    });
  }

  // --- UI Buttons & Mobile Drawer ---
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
      setTimeout(() => map.resize(), 220);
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
    setTimeout(() => map.resize(), 220);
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
  wirePanelResizers(() => map.resize());

  const sidebarCloseBtn = document.getElementById("sidebar-close");
  if (sidebarCloseBtn) sidebarCloseBtn.addEventListener("click", closeSidebarOnMobile);
  if (backdropEl) backdropEl.addEventListener("click", closeSidebarOnMobile);

  document.getElementById("btn-zoom-all").addEventListener("click", () => zoomToAll(false));
  const btnZoomMobile = document.getElementById("btn-zoom-all-mobile");
  if (btnZoomMobile) btnZoomMobile.addEventListener("click", () => zoomToAll(false));
  const btnZoomDrawer = document.getElementById("btn-zoom-all-drawer");
  if (btnZoomDrawer) btnZoomDrawer.addEventListener("click", () => {
    zoomToAll(false);
    closeSidebarOnMobile();
  });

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
        const toast = document.getElementById("sync-toast");
        if (toast) {
          toast.textContent = "Synchronisation de la carte (v" + syncVersion + ")...";
          toast.classList.remove("hidden");
        }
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
        /* ignore transient config fetch note */
      }

      refreshAllWmsLayers();
      for (const layer of config.layers || []) {
        if (layer.mode === "wms") {
          if (layer.legend_url) {
            const img = document.querySelector('img[data-legend-layer="' + layer.published_name + '"]');
            if (img) {
              const sep = layer.legend_url.includes("?") ? "&" : "?";
              img.src = layer.legend_url + sep + "_v=" + syncVersion;
            }
          }
        }
      }

      const toast = document.getElementById("sync-toast");
      if (toast) {
        toast.textContent = "Styles mis à jour (v" + syncVersion + ")";
        toast.classList.remove("hidden");
        clearTimeout(window.__geosyncToastTimer);
        window.__geosyncToastTimer = setTimeout(() => toast.classList.add("hidden"), 2500);
      }
    });
  }
})();
"""
