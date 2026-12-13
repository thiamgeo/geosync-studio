"""Pure-Python interactive MapLibre GL JS WebGIS bundle generator.

Produces a complete, self-contained static web application (index.html, app.js,
style.css, config.json, and optional data/*.geojson) supporting both:
- Standalone zero-GeoServer mode (24/7 static hosting on Cloudflare Pages / LAN)
- GeoServer Live mode (WMS + GetFeatureInfo + GetLegendGraphic + SSE auto-refresh)
"""

from __future__ import annotations

import gzip
import html
import json
import math
import shutil
import tempfile
import time
import zipfile
from dataclasses import asdict
from pathlib import Path

from .models import WebGISProjectConfig
from .postgis_inspector import sanitize_identifier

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
    ) -> Path:
        """Build the complete WebGIS bundle in output_dir and return its Path."""
        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        data_dir = out_path / "data"

        if geojson_sources or any(getattr(layer, "data_urls", None) for layer in config.layers):
            data_dir.mkdir(parents=True, exist_ok=True)

        normalized_layers: list[dict] = []
        expected_geojson_names: set[str] = set()
        expected_gz_names: set[str] = set()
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

            normalized_layers.append(layer_dict)

        # Remove any stale .geojson, .geojson.gz or .js left behind by deleted/unchecked layers or compressed swaps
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
            for stale_js in data_dir.glob("*.js"):
                if not embed_offline_js or stale_js.name not in expected_js_names:
                    try:
                        stale_js.unlink()
                    except OSError:
                        pass

        build_version = str(int(time.time() * 1000))
        config_payload = {
            "title": config.title or "Carte Interactive WebGIS",
            "subtitle": config.subtitle or "",
            "mode": config.mode,
            "build_version": build_version,
            "default_basemap": config.default_basemap or "osm",
            "bounds": config.bounds,
            "enable_live_reload": bool(config.enable_live_reload),
            "enable_search": bool(config.enable_search),
            "enable_measure": bool(config.enable_measure),
            "enable_geolocation": bool(config.enable_geolocation),
            "geoserver_base_url": config.geoserver_base_url,
            "workspace": config.workspace,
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
        (out_path / "app.js").write_text(self._render_js(), encoding="utf-8")
        (out_path / ".nojekyll").write_text("", encoding="utf-8")

        return out_path

    def export_zip(
        self,
        config: WebGISProjectConfig,
        zip_path: str | Path,
        geojson_sources: dict[str, str | Path] | None = None,
        embed_offline_js: bool = True,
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
        safe_docs_url = html.escape((config.docs_url or DOCS_URL).strip() or DOCS_URL, quote=True)
        subtitle_html = f'<span class="brand-sub">{safe_sub}</span>' if safe_sub else ""

        basemap_options = (
            '<option value="osm">OSM Standard</option>'
            '<option value="streets">Plan Rues (Esri)</option>'
            '<option value="positron">Clair (Esri)</option>'
            '<option value="dark">Sombre (Esri)</option>'
            '<option value="topo">Topographique (Esri)</option>'
            '<option value="satellite">Satellite (Esri)</option>'
            '<option value="none">Aucun fond</option>'
        )

        svg_menu = '<svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M2.5 4h11M2.5 8h11M2.5 12h11"/></svg>'
        svg_search = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="7" cy="7" r="4.3"/><path d="M10.2 10.2L13.5 13.5"/></svg>'
        svg_close = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M3.5 3.5l9 9M12.5 3.5l-9 9"/></svg>'
        svg_ruler = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2 11.5L11.5 2 14 4.5 4.5 14 2 11.5z"/><path d="M6.2 7.3l1.3 1.3M8.5 5l1.3 1.3"/></svg>'
        svg_area = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><polygon points="3,4 12.5,2.5 13.5,12.5 4,13"/><circle cx="3" cy="4" r="1.2" fill="currentColor"/><circle cx="12.5" cy="2.5" r="1.2" fill="currentColor"/><circle cx="13.5" cy="12.5" r="1.2" fill="currentColor"/><circle cx="4" cy="13" r="1.2" fill="currentColor"/></svg>'
        svg_target = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="8" cy="8" r="4.5"/><path d="M8 1.5v2M8 12.5v2M1.5 8h2M12.5 8h2"/></svg>'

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
        mobile_measure_btns = (
            f'<button type="button" class="tool-btn mobile-measure-btn" id="btn-measure-line-mobile">{svg_ruler}<span>Distance</span></button>'
            f'<button type="button" class="tool-btn mobile-measure-btn" id="btn-measure-area-mobile">{svg_area}<span>Surface</span></button>'
            if config.enable_measure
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
<html lang="fr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="referrer" content="strict-origin-when-cross-origin" />
  <title>{safe_title}</title>
  <link rel="stylesheet" href="{MAPLIBRE_CSS_URL}" />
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
    </div>

    <div class="topbar-center">
      {search_html}
    </div>

    <div class="topbar-right">
      {measure_html}
      <select id="basemap-select" class="basemap-select" title="Fond de carte">
        {basemap_options}
      </select>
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
        <span>Couches &amp; Légende</span>
        <div class="sidebar-header-actions">
          <span class="badge-mode" id="mode-badge">—</span>
          <button type="button" id="sidebar-close" class="icon-btn mobile-only" aria-label="Fermer le panneau">{svg_close}</button>
        </div>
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
          <button type="button" class="tool-btn" id="btn-zoom-all-drawer">{svg_target}<span>Emprise</span></button>
        </div>
      </div>
      <div class="sidebar-body" id="layer-tree"></div>
    </aside>

    <section class="map-wrap">
      <div id="map"></div>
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
    </section>
  </main>

  <script src="config.js"></script>{embedded_scripts_html}
  <script src="{MAPLIBRE_JS_URL}"></script>
  <script src="app.js{v_qs}"></script>
</body>
</html>
"""

    @staticmethod
    def _render_css() -> str:
        return """:root {
  --bg: #F1F5F9;
  --surface: #FFFFFF;
  --border: #E2E8F0;
  --text: #0F172A;
  --muted: #64748B;
  --primary: #1E40AF;
  --primary-hover: #1D4ED8;
  --emerald: #10B981;
  --shadow: 0 4px 16px rgba(15, 23, 42, 0.08);
}

* { box-sizing: border-box; }
html, body {
  margin: 0;
  padding: 0;
  height: 100%;
  height: 100dvh;
  font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
  color: var(--text);
  background: var(--bg);
}

body {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.hidden { display: none !important; }
.mobile-only { display: none !important; }

.topbar {
  height: 54px;
  min-height: 54px;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  border-top: 3px solid var(--primary);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 0 12px;
  z-index: 30;
}

.topbar-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}

.topbar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.topbar-center {
  flex: 1;
  max-width: 380px;
  min-width: 140px;
}

.brand-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.brand-dot {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: linear-gradient(135deg, #1D4ED8, #10B981);
  flex-shrink: 0;
}

.brand-titles {
  min-width: 0;
}

.brand-titles h1 {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  line-height: 1.2;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.brand-sub {
  display: block;
  font-size: 11px;
  color: var(--muted);
}

.icon-btn, .tool-btn, .primary-btn, .basemap-select {
  height: 32px;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  border: 1px solid #CBD5E1;
  background: var(--surface);
  color: var(--text);
  padding: 0 10px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  transition: background-color 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease;
}

.icon-btn {
  width: 32px;
  padding: 0;
}

.tool-btn:hover, .icon-btn:hover { background: #F8FAFC; border-color: #94A3B8; }
.tool-btn.active {
  background: #EFF6FF;
  border-color: var(--primary);
  color: var(--primary);
}

.primary-btn {
  background: var(--primary);
  border-color: #1E3A8A;
  color: #FFFFFF;
}
.primary-btn:hover { background: var(--primary-hover); }

.loading-bar {
  height: 3px;
  width: 100%;
  background: #E2E8F0;
  position: relative;
  overflow: hidden;
  z-index: 31;
}
.loading-bar-fill {
  height: 100%;
  width: 0%;
  background: linear-gradient(90deg, #1D4ED8, #10B981);
  transition: width 0.25s ease;
}

.tool-group {
  display: flex;
  align-items: center;
  gap: 4px;
}

.search-box {
  position: relative;
  width: 100%;
}

.search-icon {
  position: absolute;
  left: 9px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--muted);
  display: inline-flex;
  pointer-events: none;
}

.search-box input {
  width: 100%;
  height: 32px;
  border: 1px solid #CBD5E1;
  border-radius: 7px;
  padding: 0 10px 0 29px;
  font-size: 12px;
  outline: none;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}
.search-box input:focus {
  border-color: var(--primary);
  box-shadow: 0 0 0 3px rgba(30, 64, 175, 0.14);
}

.search-results {
  position: absolute;
  top: 36px;
  left: 0;
  right: 0;
  max-height: 240px;
  overflow-y: auto;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 6px;
  box-shadow: var(--shadow);
  z-index: 40;
}

.search-item {
  padding: 7px 10px;
  font-size: 12px;
  cursor: pointer;
  border-bottom: 1px solid #F1F5F9;
}
.search-item:hover { background: #EFF6FF; }
.search-item small { display: block; color: var(--muted); font-size: 11px; }

.layer-status-pill {
  font-size: 10px;
  font-weight: 600;
  color: var(--primary);
  background: #EFF6FF;
  border: 1px solid #BFDBFE;
  border-radius: 99px;
  padding: 1px 6px;
  margin-left: 4px;
  flex-shrink: 0;
}

.workspace {
  flex: 1;
  display: flex;
  min-height: 0;
  position: relative;
}

.sidebar {
  width: 300px;
  min-width: 260px;
  max-width: 85vw;
  background: var(--surface);
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  z-index: 25;
  transition: transform 0.22s ease, margin-left 0.22s ease;
}

.sidebar.collapsed { margin-left: -300px; }

.sidebar-backdrop {
  position: absolute;
  inset: 0;
  background: rgba(15, 23, 42, 0.36);
  z-index: 22;
}

.sidebar-header {
  padding: 10px 12px;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
  font-weight: 700;
}

.sidebar-header > span { white-space: nowrap; }

.sidebar-header-actions {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.sidebar-subbar {
  padding: 5px 12px;
  background: #F8FAFC;
  border-bottom: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.sidebar-subbar-hint {
  font-size: 10.5px;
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
  background: #F8FAFC;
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
  height: 34px;
  border-radius: 6px;
  border: 1px solid #CBD5E1;
  background: var(--surface);
  color: var(--text);
  padding: 0 10px;
  font-size: 12.5px;
  font-weight: 600;
}

.mobile-tool-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.mobile-tool-row .tool-btn {
  flex: 1 1 auto;
  min-height: 32px;
}

.measure-close-btn {
  border: 1px solid rgba(255, 255, 255, 0.3);
  background: rgba(255, 255, 255, 0.14);
  color: #FFFFFF;
  border-radius: 99px;
  width: 22px;
  height: 22px;
  padding: 0;
  cursor: pointer;
  font-size: 11px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.sidebar-action-btn {
  font-size: 10.5px;
  font-weight: 600;
  color: var(--primary);
  background: transparent;
  border: 1px solid transparent;
  border-radius: 4px;
  padding: 2px 6px;
  cursor: pointer;
}
.sidebar-action-btn:hover { background: #EFF6FF; border-color: #BFDBFE; }

.sidebar-theme-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
  border-bottom: 1px solid var(--border);
  background: #F8FAFC;
}
.sidebar-theme-lbl {
  font-size: 11px;
  font-weight: 700;
  color: var(--muted);
  white-space: nowrap;
}
.theme-select {
  flex: 1;
  min-width: 0;
  height: 28px;
  border-radius: 5px;
  border: 1px solid #CBD5E1;
  background: var(--surface);
  color: var(--text);
  font-size: 12px;
  font-weight: 600;
  padding: 0 8px;
}

.badge-mode {
  font-size: 10.5px;
  font-weight: 600;
  padding: 3px 9px;
  border-radius: 99px;
  background: #EFF6FF;
  color: var(--primary);
  border: 1px solid #BFDBFE;
  white-space: nowrap;
  flex-shrink: 0;
  line-height: 1.3;
}

.sidebar-body {
  flex: 1;
  overflow-y: auto;
  padding: 10px;
  background: #F8FAFC;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.group-header {
  font-size: 11px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  color: var(--muted);
  margin-top: 6px;
}

.layer-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 9px 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
  transition: border-color 0.15s ease, opacity 0.15s ease;
}
.layer-card:hover { border-color: #CBD5E1; }
.layer-card.dragging {
  opacity: 0.45;
  border-style: dashed;
  border-color: var(--primary);
}
.layer-card.drag-over-top { box-shadow: inset 0 3px 0 0 var(--primary); }
.layer-card.drag-over-bottom { box-shadow: inset 0 -3px 0 0 var(--primary); }

.layer-drag-handle {
  cursor: grab;
  color: #94A3B8;
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  padding: 2px 1px;
}
.layer-drag-handle:hover { color: #475569; }
.layer-drag-handle:active { cursor: grabbing; }

.layer-actions {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex-shrink: 0;
}

.layer-order-btn {
  border: 1px solid #CBD5E1;
  background: #FFFFFF;
  border-radius: 4px;
  width: 22px;
  height: 22px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  color: #475569;
}
.layer-order-btn:hover:not(:disabled) {
  background: #EFF6FF;
  color: var(--primary);
  border-color: #93C5FD;
}
.layer-order-btn:disabled {
  opacity: 0.35;
  cursor: default;
}

.layer-count-pill {
  font-size: 10px;
  font-weight: 600;
  color: var(--muted);
  background: #F1F5F9;
  border-radius: 99px;
  padding: 1px 6px;
  flex-shrink: 0;
}

.legend-toggle-btn {
  align-self: flex-start;
  background: transparent;
  border: none;
  color: var(--primary);
  font-size: 11px;
  font-weight: 600;
  padding: 2px 0;
  cursor: pointer;
}
.legend-toggle-btn:hover { text-decoration: underline; }

.layer-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.layer-check {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  flex: 1;
  min-width: 0;
}

.layer-check span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.layer-zoom-btn {
  border: 1px solid #CBD5E1;
  background: #FFFFFF;
  border-radius: 4px;
  font-size: 11px;
  padding: 2px 6px;
  cursor: pointer;
  color: var(--primary);
}
.layer-zoom-btn:hover { background: #EFF6FF; }

.opacity-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: var(--muted);
}
.opacity-row input[type="range"] { flex: 1; accent-color: var(--primary); }

.legend-box {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding-top: 4px;
  border-top: 1px dashed var(--border);
}

.legend-item {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 11px;
  color: #334155;
}

.legend-swatch {
  width: 16px;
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

.legend-img {
  max-width: 100%;
  height: auto;
  align-self: flex-start;
  border-radius: 3px;
}

.map-wrap {
  flex: 1;
  position: relative;
  min-width: 0;
}

#map {
  width: 100%;
  height: 100%;
  background: #E2E8F0;
}

.measure-banner {
  position: absolute;
  top: 12px;
  left: 50%;
  transform: translateX(-50%);
  background: rgba(15, 23, 42, 0.9);
  color: #FFFFFF;
  padding: 7px 14px;
  border-radius: 99px;
  font-size: 12px;
  font-weight: 600;
  display: flex;
  align-items: center;
  gap: 8px;
  z-index: 12;
}
.measure-hint { font-weight: 400; color: #CBD5E1; font-size: 11px; }

.sync-toast {
  position: absolute;
  top: 12px;
  right: 12px;
  background: #ECFDF5;
  color: #065F46;
  border: 1px solid #6EE7B7;
  border-radius: 6px;
  padding: 6px 12px;
  font-size: 12px;
  font-weight: 600;
  box-shadow: var(--shadow);
  z-index: 12;
}

.coords-bar {
  position: absolute;
  bottom: 10px;
  left: 10px;
  background: rgba(255, 255, 255, 0.86);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  border: 1px solid rgba(203, 213, 225, 0.9);
  border-radius: 7px;
  padding: 4px 10px;
  font-size: 11px;
  font-family: Consolas, monospace;
  color: #334155;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08);
  z-index: 10;
}
.geosync-footer {
  position: absolute;
  bottom: 10px;
  left: 50%;
  transform: translateX(-50%);
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: rgba(255, 255, 255, 0.88);
  backdrop-filter: blur(8px);
  -webkit-backdrop-filter: blur(8px);
  border: 1px solid rgba(203, 213, 225, 0.9);
  border-radius: 7px;
  padding: 4px 10px;
  font-size: 11px;
  color: #334155;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.08);
  z-index: 10;
  white-space: nowrap;
}
.geosync-footer .footer-sep { color: #94A3B8; }
.geosync-footer a {
  color: var(--primary);
  font-weight: 600;
  text-decoration: none;
}
.geosync-footer a:hover { text-decoration: underline; }

.maplibregl-popup-content {
  border-radius: 10px;
  padding: 10px 12px;
  box-shadow: 0 10px 25px rgba(15, 23, 42, 0.16);
  border: 1px solid var(--border);
}

.popup-wrap { max-width: min(270px, 80vw); }
.popup-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding-bottom: 6px;
  margin-bottom: 6px;
  border-bottom: 1px solid var(--border);
}
.popup-title { font-size: 12.5px; font-weight: 700; color: var(--primary); }
.popup-pager { display: flex; align-items: center; gap: 4px; font-size: 11px; }
.popup-pager button {
  border: 1px solid #CBD5E1;
  background: #FFF;
  border-radius: 4px;
  cursor: pointer;
  padding: 1px 6px;
}
.popup-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 11.5px;
  max-height: 200px;
  display: block;
  overflow-y: auto;
}
.popup-table tr:nth-child(even) { background: #F8FAFC; }
.popup-table th, .popup-table td {
  text-align: left;
  padding: 3px 6px;
  border-bottom: 1px solid #F1F5F9;
  vertical-align: top;
  word-break: break-word;
}
.popup-table th { color: var(--muted); font-weight: 600; width: 42%; }

@media (max-width: 768px) {
  .mobile-only { display: flex !important; }
  .icon-btn.mobile-only { display: inline-flex !important; }
  .topbar {
    height: 50px;
    min-height: 50px;
    padding: 0 8px;
    gap: 6px;
  }
  .topbar-right { gap: 5px; }
  .brand-sub { display: none; }
  .brand-titles h1 { font-size: 13.5px; }
  .topbar-center, .tool-group, #basemap-select, #btn-zoom-all { display: none !important; }
  .sidebar {
    position: absolute;
    top: 0;
    bottom: 0;
    left: 0;
    width: min(300px, 84vw);
    min-width: 0;
    margin-left: 0 !important;
    box-shadow: var(--shadow);
    transform: translateX(0);
  }
  .sidebar.collapsed {
    transform: translateX(-105%);
    margin-left: 0 !important;
  }
  .measure-banner {
    max-width: calc(100vw - 24px);
    padding: 6px 10px;
    font-size: 11.5px;
    border-radius: 10px;
  }
  .measure-hint { display: none; }
  .popup-table { max-height: 150px; }
}

@media (max-width: 820px) {
  .geosync-footer { left: 10px; bottom: 40px; transform: none; }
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
  let currentBasemap = config.default_basemap || "osm";

  const modeBadge = document.getElementById("mode-badge");
  modeBadge.textContent = config.mode === "geoserver" ? "GeoServer Live" : "Autonome";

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

  const map = new maplibregl.Map({
    container: "map",
    style: buildInitialStyle(),
    center: [0, 14],
    zoom: 2,
    attributionControl: true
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
      for (const rng of st.ranges) {
        const col = (rng.symbol && rng.symbol[propKey]) || fallback;
        expr.push(["all", ["has", st.field], [">=", valExpr, Number(rng.lower)], ["<=", valExpr, Number(rng.upper)]], col);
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
      for (const rng of st.ranges) {
        const v = resolveNum(rng.symbol);
        vals.push(v);
        expr.push(["all", ["has", st.field], [">=", valExpr, Number(rng.lower)], ["<=", valExpr, Number(rng.upper)]], v);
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
    const radius = Math.max(3, Math.min(20, Number(s.radius || 6)));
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
      for (const rng of st.ranges) {
        expr.push(
          ["all", ["has", st.field], [">=", valExpr, Number(rng.lower)], ["<=", valExpr, Number(rng.upper)]],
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

  function addStrokeLayers(baseId, srcId, filterExpr, vis, opacity, layer, strokeCol, strokeWidthExpr, strokeOpExpr, dashArr, lineCap, lineJoin, createdIds) {
    const st = layer.style || {};
    const sym = st.symbol || {};
    if (st.renderer === "single" && Array.isArray(sym.stroke_layers) && sym.stroke_layers.length > 1) {
      sym.stroke_layers.forEach((sl, sIdx) => {
        const sId = sym.stroke_layers.length > 1 ? (baseId + "_s" + sIdx) : baseId;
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
        if (filterExpr) cfg.filter = filterExpr;
        map.addLayer(cfg);
        strokeLayerBaseOp.set(sId, baseOp);
        createdIds.push(sId);
      });
      return;
    }
    const allSyms = collectLayerSymbols(layer);
    const maxPasses = Math.min(3, allSyms.reduce((acc, s) => Math.max(acc, Array.isArray(s && s.stroke_layers) ? s.stroke_layers.length : 0), 0));
    if (st.renderer !== "single" && maxPasses > 1) {
      for (let pIdx = 0; pIdx < maxPasses; pIdx++) {
        const pId = baseId + "_p" + pIdx;
        const pColor = symExprForLayer(layer, (s) => {
          const sl = strokePassLayerEntry(s, pIdx);
          return sl ? (sl.color || "#0F172A") : ((s && s.stroke_color) || "#0F172A");
        }, "#0F172A");
        const pWidth = symExprForLayer(layer, (s) => {
          const sl = strokePassLayerEntry(s, pIdx);
          return sl && typeof sl.width === "number" ? sl.width : 0;
        }, 0);
        const pOp = strokePassOpacityExpr(layer, pIdx, opacity);
        const cfg = {
          id: pId,
          type: "line",
          source: srcId,
          layout: { visibility: vis, "line-join": lineJoin, "line-cap": lineCap },
          paint: { "line-color": pColor, "line-width": pWidth, "line-opacity": pOp }
        };
        if (filterExpr) cfg.filter = filterExpr;
        map.addLayer(cfg);
        strokeLayerPassMap.set(pId, pIdx);
        createdIds.push(pId);
      }
      return;
    }
    const paint = {
      "line-color": strokeCol,
      "line-width": strokeWidthExpr,
      "line-opacity": strokeOpExpr
    };
    if (dashArr) paint["line-dasharray"] = dashArr;
    const cfg = {
      id: baseId,
      type: "line",
      source: srcId,
      layout: { visibility: vis, "line-join": lineJoin, "line-cap": lineCap },
      paint: paint
    };
    if (filterExpr) cfg.filter = filterExpr;
    map.addLayer(cfg);
    createdIds.push(baseId);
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
          "text-halo-width": Number(st.labels.halo_width || 1.5)
        }
      });
      createdIds.push(tId);
    }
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

    function renderSwatchHtml(sym) {
      const s = sym || {};
      if (typeof s.legend_icon === "string" && s.legend_icon.startsWith("data:image/png;base64,")) {
        return '<img class="legend-symbol-img" src="' + escapeHtml(s.legend_icon) + '" alt="" />';
      }
      if (gType.includes("line")) {
        const sc = s.stroke_color || "#1E3A8A";
        const sw = Math.max(2, Math.min(5, Math.round(typeof s.stroke_width === "number" ? s.stroke_width : 2)));
        const isDashed = Array.isArray(s.line_dash) && s.line_dash.length >= 2;
        const css = isDashed
          ? "background:transparent;height:0;border-top:" + sw + "px dashed " + sc + ";"
          : "background:" + sc + ";height:" + sw + "px;border:none;";
        return '<span class="legend-swatch line" style="' + css + '"></span>';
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
    if (st.renderer === "categorized" && Array.isArray(st.categories)) {
      for (const cat of st.categories) {
        items.push(
          '<div class="legend-item">' +
          renderSwatchHtml(cat.symbol) + "<span>" + escapeHtml(cat.label || cat.value) + "</span></div>"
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
    } else {
      items.push(
        '<div class="legend-item">' +
        renderSwatchHtml(st.symbol) + "<span>" + escapeHtml(layer.name) + "</span></div>"
      );
    }
    const collapsedLegend = items.length > 4;
    if (collapsedLegend) {
      return (
        '<div class="legend-wrap">' +
        '<button type="button" class="legend-toggle-btn" data-count="' + items.length + '">Légende (' + items.length + ') ▾</button>' +
        '<div class="legend-box hidden">' + items.join("") + "</div>" +
        "</div>"
      );
    }
    return '<div class="legend-box">' + items.join("") + "</div>";
  }

  function applyLayerOrder() {
    const beforeMeasureId = map.getLayer("measure-fill") ? "measure-fill" : undefined;
    const orderedBottomToTop = [...(config.layers || [])].reverse();
    for (const layer of orderedBottomToTop) {
      const ids = layerMapIds.get(layer.published_name) || [];
      for (const id of ids) {
        if (map.getLayer(id)) {
          map.moveLayer(id, beforeMeasureId);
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

  function renderSidebar() {
    renderThemeSelector();
    const container = document.getElementById("layer-tree");
    container.innerHTML = "";
    let lastGroupKey = "";
    const allLayers = config.layers || [];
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
    const canReorder = allLayers.length > 1;
    let draggedIndex = -1;

    allLayers.forEach((layer, idx) => {
      const grpKey = Array.isArray(layer.group_path) && layer.group_path.length ? layer.group_path.join(" / ") : "";
      if (grpKey && grpKey !== lastGroupKey) {
        const gh = document.createElement("div");
        gh.className = "group-header";
        gh.textContent = grpKey;
        container.appendChild(gh);
        lastGroupKey = grpKey;
      }

      const featBadge =
        typeof layer.feature_count === "number" && layer.feature_count > 0
          ? '<span class="layer-count-pill">' + Number(layer.feature_count).toLocaleString("fr-FR") + "</span>"
          : "";
      const cachedStatus = layerStatusText.get(layer.published_name) || "";
      const statusHtml =
        '<span class="layer-status-pill' +
        (cachedStatus ? "" : " hidden") +
        '" data-status-layer="' +
        escapeHtml(layer.published_name) +
        '">' +
        escapeHtml(cachedStatus) +
        "</span>";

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

      const card = document.createElement("div");
      card.className = "layer-card";
      card.dataset.layerIndex = String(idx);
      if (canReorder) card.draggable = true;

      card.innerHTML =
        '<div class="layer-row">' +
        gripHtml +
        '  <label class="layer-check">' +
        '    <input type="checkbox" ' + (layer.visible !== false ? "checked" : "") + " />" +
        '    <span title="' + escapeHtml(layer.name) + '">' + escapeHtml(layer.name) + "</span>" +
        featBadge +
        statusHtml +
        "  </label>" +
        '  <div class="layer-actions">' +
        orderBtnsHtml +
        '    <button type="button" class="layer-zoom-btn" title="Zoomer sur cette couche" aria-label="Zoomer sur cette couche">' + svgZoom + "</button>" +
        "  </div>" +
        "</div>" +
        '<div class="opacity-row">' +
        "  <span>Opacité</span>" +
        '  <input type="range" min="0" max="100" value="' + Math.round((layer.opacity ?? 1) * 100) + '" draggable="false" />' +
        '  <span class="op-val">' + Math.round((layer.opacity ?? 1) * 100) + "%</span>" +
        "</div>" +
        buildLegendHtml(layer);

      const chk = card.querySelector('input[type="checkbox"]');
      chk.addEventListener("change", () => {
        applyLayerVisibility(layer, chk.checked);
        syncToggleAllLabel();
      });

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
    zoomToAll(true);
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

  // --- Basemap switching (desktop + mobile drawer synced) ---
  function switchBasemap(key) {
    currentBasemap = key;
    if (basemapSel && basemapSel.value !== key) basemapSel.value = key;
    if (basemapSelMobile && basemapSelMobile.value !== key) basemapSelMobile.value = key;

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

  // --- Identify Popups (GeoJSON + WMS GetFeatureInfo) ---
  function buildPopupDom(records) {
    let idx = 0;
    const root = document.createElement("div");
    root.className = "popup-wrap";

    function render() {
      const rec = records[idx];
      const rows = Object.entries(rec.properties || {})
        .filter(([k]) => !k.startsWith("_"))
        .slice(0, 24)
        .map(([k, v]) => "<tr><th>" + escapeHtml(k) + "</th><td>" + escapeHtml(v) + "</td></tr>")
        .join("");

      root.innerHTML =
        '<div class="popup-head">' +
        '  <span class="popup-title">' + escapeHtml(rec.layerName) + "</span>" +
        (records.length > 1
          ? '<div class="popup-pager"><button type="button" class="p-prev">‹</button><span>' +
            (idx + 1) + "/" + records.length +
            '</span><button type="button" class="p-next">›</button></div>'
          : "") +
        "</div>" +
        '<table class="popup-table">' + (rows || "<tr><td>Aucun attribut</td></tr>") + "</table>";

      if (records.length > 1) {
        root.querySelector(".p-prev").addEventListener("click", () => {
          idx = (idx - 1 + records.length) % records.length;
          render();
        });
        root.querySelector(".p-next").addEventListener("click", () => {
          idx = (idx + 1) % records.length;
          render();
        });
      }
    }

    render();
    return root;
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
        records.push({ layerName: owner ? owner.name : f.layer.id, properties: f.properties || {} });
      }
    }

    const wmsLayers = (config.layers || []).filter((l) => l.mode === "wms" && l.visible !== false);
    for (const wl of wmsLayers) {
      const wmsRecs = await queryWmsFeatureInfo(wl, e.lngLat, e.point);
      records.push(...wmsRecs);
    }

    if (records.length > 0) {
      new maplibregl.Popup({ maxWidth: "min(290px, 86vw)" })
        .setLngLat(e.lngLat)
        .setDOMContent(buildPopupDom(records))
        .addTo(map);
    }
  });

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
            if (m.center) {
              map.flyTo({ center: m.center, zoom: Math.max(map.getZoom(), 13), duration: 700 });
              new maplibregl.Popup({ maxWidth: "min(290px, 86vw)" })
                .setLngLat(m.center)
                .setDOMContent(buildPopupDom([{ layerName: m.layerName, properties: m.properties }]))
                .addTo(map);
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

  // --- UI Buttons, Mobile Drawer & Share Modal ---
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

  if (window.innerWidth <= 768 && sidebarEl) {
    sidebarEl.classList.add("collapsed");
  }
  syncSidebarBackdrop();
  window.addEventListener("resize", syncSidebarBackdrop);

  document.getElementById("sidebar-toggle").addEventListener("click", () => {
    sidebarEl.classList.toggle("collapsed");
    syncSidebarBackdrop();
    setTimeout(() => map.resize(), 220);
  });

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
          toast.textContent = "Mise à jour QGIS (v" + syncVersion + ")...";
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
