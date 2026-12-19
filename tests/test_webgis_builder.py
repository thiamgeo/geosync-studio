"""Unit tests for geosync_core.webgis_builder."""

from __future__ import annotations

import base64
import gzip
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.models import WebGISLayerConfig, WebGISProjectConfig
from geosync_core.webgis_builder import WebGISBuilder


class TestWebGISBuilder(unittest.TestCase):
    def test_build_standalone_bundle_copies_geojson_and_writes_assets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            src_gj = tmp / "sample_pts.geojson"
            src_gj.write_text(
                json.dumps(
                    {
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "geometry": {"type": "Point", "coordinates": [-17.44, 14.69]},
                                "properties": {"nom": "Hopital Principal", "type": "CHU"},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            out_dir = tmp / "dist"
            cfg = WebGISProjectConfig(
                title="Atlas Sante Dakar",
                subtitle="1 couche",
                mode="standalone",
                default_basemap="positron",
                bounds=[-17.5, 14.6, -17.3, 14.8],
                layers=[
                    WebGISLayerConfig(
                        id="l1",
                        name="Hopitaux Dakar",
                        published_name="Hopitaux Dakar",
                        mode="geojson",
                        geometry_type="point",
                        group_path=["Sante"],
                        bounds=[-17.5, 14.6, -17.3, 14.8],
                        style={
                            "renderer": "categorized",
                            "field": "type",
                            "categories": [
                                {"value": "CHU", "label": "CHU", "symbol": {"fill_color": "#EF4444"}}
                            ],
                            "labels": {"enabled": True, "field": "nom", "size": 12},
                        },
                        fields=["nom", "type"],
                    )
                ],
                enable_live_reload=False,
            )

            builder = WebGISBuilder()
            built = builder.build(cfg, out_dir, geojson_sources={"hopitaux_dakar": src_gj})

            self.assertTrue((built / "index.html").is_file())
            self.assertTrue((built / "style.css").is_file())
            self.assertTrue((built / "app.js").is_file())
            self.assertTrue((built / "config.js").is_file())
            self.assertTrue((built / ".nojekyll").is_file())
            self.assertTrue((built / "data" / "hopitaux_dakar.geojson").is_file())
            self.assertTrue((built / "data" / "hopitaux_dakar.js").is_file())

            html_txt = (built / "index.html").read_text(encoding="utf-8")
            self.assertIn("maplibre-gl", html_txt)
            self.assertIn("Atlas Sante Dakar", html_txt)
            self.assertIn('<script src="config.js"></script>', html_txt)
            self.assertIn('<script src="data/hopitaux_dakar.js"></script>', html_txt)
            self.assertNotIn("btn-share", html_txt)
            self.assertNotIn("share-modal", html_txt)
            self.assertIn("geosync-footer", html_txt)
            self.assertIn("© GeoSync Studio", html_txt)
            self.assertIn("btn-about-docs", html_txt)
            self.assertIn("https://thiamgeo.github.io/geosync-studio/", html_txt)
            app_js_txt = (built / "app.js").read_text(encoding="utf-8")
            self.assertNotIn("btn-share", app_js_txt)
            self.assertNotIn("share-modal", app_js_txt)

            cfg_js = (built / "config.js").read_text(encoding="utf-8")
            self.assertTrue(cfg_js.startswith("window.__GEOSYNC_CONFIG__ = "))
            data_js = (built / "data" / "hopitaux_dakar.js").read_text(encoding="utf-8")
            self.assertIn('window.__GEOSYNC_DATA__["hopitaux_dakar"]', data_js)

            parsed_cfg = json.loads((built / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed_cfg["mode"], "standalone")
            self.assertEqual(parsed_cfg["layers"][0]["data_url"], "data/hopitaux_dakar.geojson")
            self.assertEqual(parsed_cfg["layers"][0]["style"]["renderer"], "categorized")
            self.assertIn("glyphs_url", parsed_cfg)

    def test_build_geoserver_mode_enables_live_reload_and_wms_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg = WebGISProjectConfig(
                title="Projet GeoServer",
                mode="geoserver",
                enable_live_reload=True,
                geoserver_base_url="http://localhost:8083/geoserver",
                workspace="ws_demo",
                layers=[
                    WebGISLayerConfig(
                        id="l2",
                        name="Regions",
                        published_name="regions",
                        mode="wms",
                        geometry_type="polygon",
                        wms_url="geoserver/ws_demo/wms",
                        wms_layer="ws_demo:regions",
                        legend_url="geoserver/ws_demo/wms?REQUEST=GetLegendGraphic&LAYER=ws_demo:regions",
                    )
                ],
            )
            out_dir = WebGISBuilder().build(cfg, tmp_dir)
            parsed = json.loads((out_dir / "config.json").read_text(encoding="utf-8"))
            self.assertTrue(parsed["enable_live_reload"])
            self.assertEqual(parsed["layers"][0]["mode"], "wms")
            self.assertEqual(parsed["layers"][0]["wms_layer"], "ws_demo:regions")

    def test_build_in_place_geojson_source_does_not_fail_on_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = Path(tmp_dir)
            data_dir = out_dir / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            in_place_gj = data_dir / "parcelles.geojson"
            in_place_gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")

            cfg = WebGISProjectConfig(
                title="Test InPlace",
                mode="standalone",
                layers=[
                    WebGISLayerConfig(
                        id="p1",
                        name="Parcelles",
                        published_name="parcelles",
                        mode="geojson",
                        geometry_type="polygon",
                    )
                ],
            )
            built = WebGISBuilder().build(cfg, out_dir, geojson_sources={"parcelles": in_place_gj})
            self.assertTrue((built / "data" / "parcelles.geojson").is_file())

    def test_build_purges_stale_geojson_files_from_data_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            out_dir = Path(tmp_dir)
            data_dir = out_dir / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            stale_gj = data_dir / "classification_2020.geojson"
            stale_gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
            active_gj = data_dir / "ecoles.geojson"
            active_gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")

            cfg = WebGISProjectConfig(
                title="Test Purge",
                mode="standalone",
                layers=[
                    WebGISLayerConfig(
                        id="e1",
                        name="Ecoles",
                        published_name="ecoles",
                        mode="geojson",
                        geometry_type="point",
                    )
                ],
            )
            WebGISBuilder().build(cfg, out_dir, geojson_sources={"ecoles": active_gj})
            self.assertTrue(active_gj.is_file())
            self.assertTrue((data_dir / "ecoles.js").is_file())
            self.assertFalse(stale_gj.exists())

            # Lean deploy (embed_offline_js=False) omits and removes data/*.js
            WebGISBuilder().build(
                cfg,
                out_dir,
                geojson_sources={"ecoles": active_gj},
                embed_offline_js=False,
            )
            self.assertTrue(active_gj.is_file())
            self.assertFalse((data_dir / "ecoles.js").exists())

    def test_basemaps_zero_api_key_responsive_css_and_single_polygon_labels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            cfg = WebGISProjectConfig(title="Responsive & Labels", mode="standalone")
            out_dir = WebGISBuilder().build(cfg, tmp_dir)

            app_js = (out_dir / "app.js").read_text(encoding="utf-8")
            self.assertNotIn("cartocdn.com", app_js)
            self.assertNotIn("tile.openstreetmap.fr/osmfr", app_js)
            self.assertIn("https://tile.openstreetmap.org/{z}/{x}/{y}.png", app_js)
            self.assertIn("https://tile.openstreetmap.de/{z}/{x}/{y}.png", app_js)
            self.assertIn("World_Street_Map", app_js)
            self.assertIn("World_Light_Gray_Base", app_js)
            self.assertIn("World_Dark_Gray_Base", app_js)
            self.assertIn("World_Topo_Map", app_js)
            self.assertIn("World_Imagery", app_js)
            self.assertIn("Noto Sans Regular", app_js)
            self.assertIn("buildPolygonLabelPoints", app_js)
            self.assertIn("window.__GEOSYNC_CONFIG__", app_js)
            self.assertIn("window.__GEOSYNC_DATA__", app_js)
            self.assertIn("config.json?_v=", app_js)
            self.assertIn("Number(config.build_version)", app_js)
            self.assertIn("window.location.reload()", app_js)
            self.assertIn("map.loaded() || map.isStyleLoaded()", app_js)
            self.assertIn("loadGeoJsonLayersProgressively", app_js)
            self.assertIn("setLayerStatus", app_js)

            parsed_cfg = json.loads((out_dir / "config.json").read_text(encoding="utf-8"))
            self.assertTrue(parsed_cfg.get("build_version"))

            css = (out_dir / "style.css").read_text(encoding="utf-8")
            self.assertIn("100dvh", css)
            self.assertIn("@media (max-width: 768px)", css)
            self.assertIn(".mobile-search-bar", css)

            html_txt = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("style.css?v=", html_txt)
            self.assertIn("app.js?v=", html_txt)
            self.assertIn("basemap-select-mobile", html_txt)
            self.assertIn("btn-mobile-search-toggle", html_txt)
            self.assertIn("sidebar-backdrop", html_txt)
            self.assertIn("strict-origin-when-cross-origin", html_txt)

    def test_export_zip_packages_complete_offline_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            src_gj = tmp / "parcelles.geojson"
            src_gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
            cfg = WebGISProjectConfig(
                title="ZIP Export",
                mode="standalone",
                layers=[
                    WebGISLayerConfig(
                        id="p1",
                        name="Parcelles",
                        published_name="parcelles",
                        mode="geojson",
                        geometry_type="polygon",
                    )
                ],
            )
            out_zip = WebGISBuilder().export_zip(
                cfg,
                tmp / "export" / "carte_autonome.zip",
                geojson_sources={"parcelles": src_gj},
            )
            self.assertTrue(out_zip.is_file())
            with zipfile.ZipFile(out_zip, "r") as zf:
                names = set(zf.namelist())
            for expected in (
                "index.html",
                "style.css",
                "app.js",
                "config.json",
                "config.js",
                ".nojekyll",
                "data/parcelles.geojson",
                "data/parcelles.js",
            ):
                self.assertIn(expected, names)

    def test_large_geojson_compresses_and_shards_under_max_asset_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            features = [
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [
                            [
                                [-17.4 + i * 0.001, 14.6],
                                [-17.39 + i * 0.001, 14.6],
                                [-17.39 + i * 0.001, 14.61],
                                [-17.4 + i * 0.001, 14.61],
                                [-17.4 + i * 0.001, 14.6],
                            ]
                        ],
                    },
                    "properties": {"id": i, "classe": f"Zone_Classification_{i}_detail_attribute_value"},
                }
                for i in range(600)
            ]
            src_gj = tmp / "classification_2020.geojson"
            src_gj.write_text(
                json.dumps({"type": "FeatureCollection", "features": features}),
                encoding="utf-8",
            )
            raw_size = src_gj.stat().st_size

            # 1. Single-file gzip compression when gzipped fits below limit
            single_dir = tmp / "single_gz"
            cfg = WebGISProjectConfig(
                title="Compression Simple",
                mode="standalone",
                layers=[
                    WebGISLayerConfig(
                        id="c1",
                        name="classification_2020",
                        published_name="classification_2020",
                        mode="geojson",
                        geometry_type="polygon",
                    )
                ],
            )
            WebGISBuilder().build(
                cfg,
                single_dir,
                geojson_sources={"classification_2020": src_gj},
                embed_offline_js=False,
                max_asset_bytes=raw_size - 1024,
            )
            self.assertFalse((single_dir / "data" / "classification_2020.geojson").exists())
            gz_single = single_dir / "data" / "classification_2020.geojson.gz"
            self.assertTrue(gz_single.is_file())
            self.assertLessEqual(gz_single.stat().st_size, raw_size - 1024)

            # 2. Multi-part gzip sharding when even single gzip exceeds max_asset_bytes
            shard_dir = tmp / "sharded_gz"
            max_part = 2500
            WebGISBuilder().build(
                cfg,
                shard_dir,
                geojson_sources={"classification_2020": src_gj},
                embed_offline_js=False,
                max_asset_bytes=max_part,
            )
            self.assertFalse((shard_dir / "data" / "classification_2020.geojson").exists())
            parsed_cfg = json.loads((shard_dir / "config.json").read_text(encoding="utf-8"))
            urls = parsed_cfg["layers"][0]["data_urls"]
            self.assertGreater(len(urls), 1)

            recovered = []
            for rel_u in urls:
                part_file = shard_dir / rel_u
                self.assertTrue(part_file.is_file())
                self.assertLessEqual(part_file.stat().st_size, max_part)
                fc_part = json.loads(gzip.decompress(part_file.read_bytes()).decode("utf-8"))
                recovered.extend(fc_part["features"])
            self.assertEqual(len(recovered), len(features))
            self.assertEqual(recovered[0]["properties"]["id"], 0)
            self.assertEqual(recovered[-1]["properties"]["id"], 599)

            app_js = (shard_dir / "app.js").read_text(encoding="utf-8")
            self.assertIn('DecompressionStream("gzip")', app_js)
            self.assertIn("legend-toggle-btn", app_js)
            self.assertIn("refreshCoordsBar", app_js)
            self.assertIn("applyLayerOrder", app_js)
            self.assertIn("moveLayerInOrder", app_js)
            self.assertIn("map.moveLayer", app_js)
            self.assertIn("computeWmsViewport", app_js)
            self.assertIn("updateImage", app_js)
            self.assertIn('type: "image"', app_js)

            html_txt = (shard_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("loading-bar", html_txt)
            self.assertIn("sidebar-subbar", html_txt)
            self.assertIn("<svg", html_txt)

            css_txt = (shard_dir / "style.css").read_text(encoding="utf-8")
            self.assertIn("backdrop-filter", css_txt)
            self.assertIn("white-space: nowrap", css_txt)
            self.assertIn(".layer-drag-handle", css_txt)
            self.assertIn(".layer-order-btn", css_txt)

            # 3. Deterministic gzip (mtime=0): two identical builds yield byte-for-byte identical shards
            shard_dir_2 = tmp / "sharded_gz_2"
            src_gj_2 = tmp / "classification_2020_copy.geojson"
            src_gj_2.write_text(src_gj.read_text(encoding="utf-8"), encoding="utf-8")
            WebGISBuilder().build(
                cfg,
                shard_dir_2,
                geojson_sources={"classification_2020": src_gj_2},
                embed_offline_js=False,
                max_asset_bytes=max_part,
            )
            for rel_u in urls:
                self.assertEqual(
                    (shard_dir / rel_u).read_bytes(),
                    (shard_dir_2 / rel_u).read_bytes(),
                )

    def test_symbology_hollow_dashed_pattern_and_legend_swatch_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            poly_gj = tmp / "aires.geojson"
            poly_gj.write_text(
                json.dumps(
                    {
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "geometry": {
                                    "type": "Polygon",
                                    "coordinates": [[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 0.0]]],
                                },
                                "properties": {"cat": "A"},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            cfg = WebGISProjectConfig(
                title="Symbology Test",
                mode="standalone",
                layers=[
                    WebGISLayerConfig(
                        id="a1",
                        name="Aires protegees",
                        published_name="aires",
                        mode="geojson",
                        geometry_type="polygon",
                        style={
                            "renderer": "single",
                            "opacity": 1.0,
                            "symbol": {
                                "fill_color": "#e41a1c",
                                "fill_opacity": 0.0,
                                "has_fill": False,
                                "stroke_color": "#e41a1c",
                                "stroke_width": 3.36,
                                "stroke_opacity": 1.0,
                                "has_stroke": True,
                                "line_dash": [5.0, 2.5],
                                "fill_pattern": "b_diagonal",
                                "pattern_color": "#e41a1c",
                                "pattern_opacity": 1.0,
                                "legend_icon": "data:image/png;base64,iVBORw0KGgo=",
                            },
                        },
                    )
                ],
            )
            out_dir = WebGISBuilder().build(cfg, tmp / "dist", geojson_sources={"aires": poly_gj})
            parsed = json.loads((out_dir / "config.json").read_text(encoding="utf-8"))
            sym = parsed["layers"][0]["style"]["symbol"]
            self.assertFalse(sym["has_fill"])
            self.assertEqual(sym["fill_opacity"], 0.0)
            self.assertEqual(sym["stroke_width"], 3.36)
            self.assertEqual(sym["line_dash"], [5.0, 2.5])
            self.assertEqual(sym["fill_pattern"], "b_diagonal")

            app_js = (out_dir / "app.js").read_text(encoding="utf-8")
            for token in (
                "numExprForLayer",
                "ensureFillPatternImage",
                "ensureMarkerIconImage",
                "preloadStyleImages",
                "decodeDataUriToRgba",
                "qpat_",
                "qmkr_",
                "strokeLayerBaseOp",
                "addStrokeLayers",
                "line-dasharray",
                "circle-stroke-opacity",
                "legend-symbol-img",
                "renderSwatchHtml",
            ):
                self.assertIn(token, app_js)

    def test_native_pattern_tile_marker_icon_and_stroke_layers_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            gj = tmp / "multi.geojson"
            gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
            cfg = WebGISProjectConfig(
                title="Native Tiles",
                mode="standalone",
                layers=[
                    WebGISLayerConfig(
                        id="m1",
                        name="CrossHatch",
                        published_name="crosshatch",
                        mode="geojson",
                        geometry_type="polygon",
                        style={
                            "renderer": "single",
                            "opacity": 1.0,
                            "symbol": {
                                "fill_color": "#000000",
                                "fill_opacity": 0.0,
                                "has_fill": False,
                                "stroke_color": "#000000",
                                "stroke_width": 1.61,
                                "stroke_opacity": 1.0,
                                "has_stroke": True,
                                "fill_pattern_tile": "data:image/png;base64,iVBORw0KGgo=",
                                "fill_pattern_tile_w": 32,
                                "fill_pattern_tile_h": 32,
                                "marker_icon": "data:image/png;base64,iVBORw0KGgo=",
                                "marker_icon_pixel_ratio": 2,
                                "stroke_layers": [
                                    {"color": "#000000", "opacity": 1.0, "width": 3.0, "dash": None, "cap": "round", "join": "round", "offset": 0.0},
                                    {"color": "#ffffff", "opacity": 1.0, "width": 1.2, "dash": [4.0, 2.0], "cap": "round", "join": "round", "offset": 0.0},
                                ],
                            },
                        },
                    )
                ],
            )
            out_dir = WebGISBuilder().build(cfg, tmp / "dist", geojson_sources={"crosshatch": gj})
            parsed = json.loads((out_dir / "config.json").read_text(encoding="utf-8"))
            sym = parsed["layers"][0]["style"]["symbol"]
            self.assertEqual(sym["fill_pattern_tile"], "data:image/png;base64,iVBORw0KGgo=")
            self.assertEqual(sym["marker_icon"], "data:image/png;base64,iVBORw0KGgo=")
            self.assertEqual(sym["marker_icon_pixel_ratio"], 2)
            self.assertEqual(len(sym["stroke_layers"]), 2)

    def test_rule_based_styles_and_qgis_map_themes_rendered_in_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            gj = tmp / "zones.geojson"
            gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
            cfg = WebGISProjectConfig(
                title="Themes & Rules",
                mode="standalone",
                themes=[{"name": "Vue Routes", "visible_layers": ["zones"]}],
                layers=[
                    WebGISLayerConfig(
                        id="z1",
                        name="Zones",
                        published_name="zones",
                        mode="geojson",
                        geometry_type="polygon",
                        style={
                            "renderer": "rule_based",
                            "default_symbol": {"fill_opacity": 0.0, "has_fill": False, "stroke_opacity": 0.0},
                            "rules": [
                                {
                                    "label": "Grandes",
                                    "filter": ["all", ["has", "area"], [">=", ["to-number", ["get", "area"]], 100.0]],
                                    "is_else": False,
                                    "symbol": {"fill_color": "#16a34a", "fill_opacity": 0.8, "has_fill": True, "stroke_color": "#14532d"},
                                }
                            ],
                            "symbol": {"fill_color": "#16a34a", "fill_opacity": 0.8, "has_fill": True},
                        },
                    )
                ],
            )
            out_dir = WebGISBuilder().build(cfg, tmp / "dist", geojson_sources={"zones": gj})
            parsed = json.loads((out_dir / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed["themes"], [{"name": "Vue Routes", "visible_layers": ["zones"]}])
            self.assertEqual(parsed["layers"][0]["style"]["renderer"], "rule_based")

            html_txt = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("theme-select", html_txt)
            app_js = (out_dir / "app.js").read_text(encoding="utf-8")
            self.assertIn("applyMapTheme", app_js)
            self.assertIn("renderThemeSelector", app_js)
            self.assertIn("() => zoomToAll(false)", app_js)
            self.assertIn('st.renderer === "rule_based"', app_js)

    def test_custom_ui_ux_options_and_maplibre_upgrades(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            gj = tmp / "routes.geojson"
            gj.write_text(
                json.dumps(
                    {
                        "type": "FeatureCollection",
                        "features": [
                            {
                                "type": "Feature",
                                "geometry": {"type": "LineString", "coordinates": [[-17.45, 14.70], [-17.43, 14.72]]},
                                "properties": {"fonction": "Route principale à 4 voies", "longueur": 14509.601265},
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            cfg = WebGISProjectConfig(
                title="Atlas Routier",
                mode="standalone",
                engine="maplibre",
                ui_theme="floating",
                accent_color="#059669",
                font_scale="large",
                popup_mode="panel",
                sidebar_position="right",
                description="Réseau routier national",
                author="Direction SIG",
                project_crs="EPSG:32628",
                layers=[
                    WebGISLayerConfig(
                        id="r1",
                        name="Routes",
                        published_name="routes",
                        mode="geojson",
                        geometry_type="line",
                        style={"renderer": "single", "symbol": {"stroke_color": "#059669", "stroke_width": 3.0}},
                    )
                ],
            )
            out_dir = WebGISBuilder().build(cfg, tmp / "dist", geojson_sources={"routes": gj})
            parsed = json.loads((out_dir / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed["engine"], "maplibre")
            self.assertEqual(parsed["ui_theme"], "floating")
            self.assertEqual(parsed["accent_color"], "#059669")
            self.assertEqual(parsed["font_scale"], "large")
            self.assertEqual(parsed["popup_mode"], "panel")
            self.assertEqual(parsed["sidebar_position"], "right")
            self.assertEqual(parsed["description"], "Réseau routier national")
            self.assertEqual(parsed["author"], "Direction SIG")
            self.assertEqual(parsed["project_crs"], "EPSG:32628")

            html_txt = (out_dir / "index.html").read_text(encoding="utf-8")
            for token in (
                'data-theme="floating"',
                'data-font-scale="large"',
                'data-sidebar-pos="right"',
                'data-engine="maplibre"',
                "--primary:#059669;",
                "inspector-panel",
                "attr-drawer",
                "basemap-gallery",
                "Plan Rues (Esri)",
                "Clair (Esri)",
                "Sombre (Esri)",
                "Topographique (Esri)",
                "Satellite (Esri)",
                "btn-export-png",
                "btn-export-layout",
                "btn-export-raw",
                "btn-tilt-3d",
                "btn-theme-toggle",
                "btn-project-info",
                "info-close",
                "btn-attr-table-mobile",
                "btn-export-layout-mobile",
                "sidebar-resizer",
                "attr-resizer",
                "attr-expand",
                "Direction SIG",
            ):
                self.assertIn(token, html_txt)

            css_txt = (out_dir / "style.css").read_text(encoding="utf-8")
            self.assertIn("@media (max-width: 1120px)", css_txt)
            self.assertIn("leaflet-gs-div-label", css_txt)
            self.assertIn("--sidebar-w: 380px;", css_txt)
            self.assertIn("--attr-h: 290px;", css_txt)
            self.assertIn(".sidebar-resizer", css_txt)
            self.assertIn(".attr-resizer", css_txt)

            app_js = (out_dir / "app.js").read_text(encoding="utf-8")
            for token in (
                "preserveDrawingBuffer: true",
                "highlight-src",
                "pickFeatureTitle",
                "formatAttrValueHtml",
                "openInspectorPanel",
                "openAttributeTable",
                "toggleCategoryFilter",
                "wirePanelResizers",
                "__GEOSYNC_EXPORT_LAYOUT__",
                "computeVisibleLayersBounds",
                "const padFactor = isLayout ? 1.06 : 1.0;",
                "Times New Roman",
                "Légende",
                "Projection : ",
                "const W = isLayout ? 2480 : 1800;",
                "const H = isLayout ? 1754 : 1200;",
                "const swatchX = titleX + 26;",
                "const xTicks = 4;",
                "const yTicks = 4;",
                "let titlePx = 68;",
                "bold 56px ",
                "bold 44px ",
                "bold 38px ",
                "strokeRect(1752, 232, 664, 1392)",
                'ctx.fillText("O", cx - 50, cy);',
                'ctx.fillText("E", cx + 50, cy);',
                'ctx.fillText("S", cx, cy + 46);',
                "isGroup: true",
            ):
                self.assertIn(token, app_js)
            self.assertNotIn("if (b.isGroup)", app_js)
            self.assertNotIn('authorRaw + ", " + yearStr', app_js)

    def test_leaflet_engine_generates_complete_self_contained_viewer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            gj = tmp / "ecoles.geojson"
            gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
            cfg = WebGISProjectConfig(
                title="Carte Leaflet",
                mode="standalone",
                engine="leaflet",
                ui_theme="dark",
                layers=[
                    WebGISLayerConfig(
                        id="e1",
                        name="Ecoles",
                        published_name="ecoles",
                        mode="geojson",
                        geometry_type="point",
                    )
                ],
            )
            out_dir = WebGISBuilder().build(cfg, tmp / "dist", geojson_sources={"ecoles": gj})
            html_txt = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("leaflet@1.9.4", html_txt)
            self.assertIn('class="dark-mode"', html_txt)
            self.assertIn('data-engine="leaflet"', html_txt)
            self.assertIn("btn-export-layout", html_txt)
            self.assertIn("btn-export-raw", html_txt)
            self.assertNotIn("btn-tilt-3d", html_txt)
            self.assertNotIn("btn-share", html_txt)
            self.assertNotIn("share-modal", html_txt)

            app_js = (out_dir / "app.js").read_text(encoding="utf-8")
            for token in (
                "L.map(",
                "preferCanvas: true",
                "refreshLeafletLabels",
                "L.geoJSON(",
                "L.tileLayer.wms(",
                "buildPopupDom",
                "openAttributeTable",
                'DecompressionStream("gzip")',
                "wirePanelResizers",
                "__GEOSYNC_EXPORT_LAYOUT__",
                "computeVisibleLayersBounds",
                "const padFactor = isLayout ? 1.06 : 1.0;",
                "Times New Roman",
                "Projection : ",
            ):
                self.assertIn(token, app_js)
            self.assertNotIn('authorRaw + ", " + yearStr', app_js)
            self.assertNotIn("btn-share", app_js)
            self.assertNotIn("share-modal", app_js)

    def test_image_raster_layer_maplibre_leaflet_and_layout_export(self) -> None:
        tiny_png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            src_png = tmp / "aptitude.png"
            src_png.write_bytes(tiny_png)

            layers = [
                WebGISLayerConfig(
                    id="r1",
                    name="Aptitude maraîchage",
                    published_name="aptitude",
                    mode="image",
                    geometry_type="raster",
                    bounds=[-17.30, 14.70, -17.15, 14.85],
                    style={
                        "renderer": "raster",
                        "kind": "unique",
                        "classes": [
                            {"label": "1 - Très faible", "color": "#FF0000", "opacity": 1.0},
                            {"label": "5 - Très élevée", "color": "#267300", "opacity": 1.0},
                        ],
                    },
                ),
                WebGISLayerConfig(
                    id="r2",
                    name="Pente (%)",
                    published_name="pente",
                    mode="image",
                    geometry_type="raster",
                    bounds=[-17.30, 14.70, -17.15, 14.85],
                    style={
                        "renderer": "raster",
                        "kind": "stretch",
                        "gradient": ["#000000", "#FFFFFF"],
                        "min_label": "0",
                        "max_label": "42",
                    },
                ),
            ]
            imgs = {"aptitude": src_png, "pente": src_png}

            ml_cfg = WebGISProjectConfig(
                title="Raster Test MapLibre",
                mode="standalone",
                engine="maplibre",
                bounds=[-17.30, 14.70, -17.15, 14.85],
                layers=layers,
            )
            ml_dir = WebGISBuilder().build(ml_cfg, tmp / "ml", image_sources=imgs)
            self.assertTrue((ml_dir / "data" / "aptitude.png").is_file())
            self.assertTrue((ml_dir / "data" / "aptitude.png.js").is_file())
            self.assertIn("window.__GEOSYNC_IMAGES__", (ml_dir / "data" / "aptitude.png.js").read_text(encoding="utf-8"))
            ml_html = (ml_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn('<script src="data/aptitude.png.js"></script>', ml_html)
            ml_app = (ml_dir / "app.js").read_text(encoding="utf-8")
            for token in (
                'layer.mode === "image"',
                "resolveImageLayerUrl",
                'st.renderer === "raster"',
                "row.isGradient",
            ):
                self.assertIn(token, ml_app)

            lf_cfg = WebGISProjectConfig(
                title="Raster Test Leaflet",
                mode="standalone",
                engine="leaflet",
                bounds=[-17.30, 14.70, -17.15, 14.85],
                layers=layers,
            )
            lf_dir = WebGISBuilder().build(lf_cfg, tmp / "lf", image_sources=imgs)
            lf_app = (lf_dir / "app.js").read_text(encoding="utf-8")
            for token in (
                'layer.mode === "image"',
                "L.imageOverlay(",
                "resolveLeafletImageUrl",
                'st.renderer === "raster"',
            ):
                self.assertIn(token, lf_app)

            zip_path = WebGISBuilder().export_zip(ml_cfg, tmp / "out_raster.zip", image_sources=imgs)
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("data/aptitude.png", names)
                self.assertIn("data/aptitude.png.js", names)
                self.assertIn("data/pente.png", names)

    def test_graduated_proportional_point_legend_and_heading_in_both_engines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            gj = tmp / "citernes.geojson"
            gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
            layers = [
                WebGISLayerConfig(
                    id="c1",
                    name="Citernes",
                    published_name="citernes",
                    mode="geojson",
                    geometry_type="point",
                    style={
                        "renderer": "graduated",
                        "field": "S_Volume",
                        "heading": "S_Volume",
                        "ranges": [
                            {"lower": 0, "upper": 0, "label": "0,000000", "symbol": {"marker_shape": "circle", "radius": 3.9, "fill_color": "#005CE6", "stroke_color": "#FFFFFF", "stroke_width": 0.9}},
                            {"lower": 0, "upper": 2946200, "label": "0,000001 - 2946200", "symbol": {"marker_shape": "circle", "radius": 16.9, "fill_color": "#005CE6", "stroke_color": "#FFFFFF", "stroke_width": 0.9}},
                        ],
                        "symbol": {"marker_shape": "circle", "radius": 3.9, "fill_color": "#005CE6", "stroke_color": "#FFFFFF", "stroke_width": 0.9},
                    },
                )
            ]
            for engine_name in ("maplibre", "leaflet"):
                cfg = WebGISProjectConfig(title="Proportional Points", mode="standalone", engine=engine_name, layers=layers)
                out_dir = WebGISBuilder().build(cfg, tmp / engine_name, geojson_sources={"citernes": gj})
                app_js = (out_dir / "app.js").read_text(encoding="utf-8")
                self.assertIn("computePointLegendMetrics", app_js)
                self.assertIn("renderPointSvgHtml", app_js)
                self.assertIn("renderLineSvgHtml", app_js)
                self.assertIn("legend-heading", app_js)
                self.assertIn("maxPointRadius", app_js)
                self.assertIn("calcBlockPointScale", app_js)

    def test_line_markers_wave_and_per_signature_dash_support(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            gj = tmp / "routes.geojson"
            gj.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
            layers = [
                WebGISLayerConfig(
                    id="r1",
                    name="Routes",
                    published_name="routes",
                    mode="geojson",
                    geometry_type="line",
                    style={
                        "renderer": "categorized",
                        "field": "fonction",
                        "categories": [
                            {
                                "value": "Chemin de fer",
                                "label": "Chemin de fer",
                                "symbol": {
                                    "stroke_layers": [{"color": "#000000", "width": 1.4, "opacity": 1.0, "dash": None, "cap": "round", "join": "round", "offset": 0.0}],
                                    "line_markers": [{"kind": "marker", "shape": "line", "size": 8.4, "spacing": 11.3, "rotate": True, "angle": 0.0, "color": "#000000", "stroke_color": "#000000", "stroke_width": 1.0, "opacity": 1.0, "icon": "", "pixel_ratio": 2}],
                                    "line_wave": False,
                                },
                            },
                            {
                                "value": "Digues",
                                "label": "Digues",
                                "symbol": {
                                    "stroke_color": "#0C64FF",
                                    "stroke_width": 1.3,
                                    "stroke_opacity": 1.0,
                                    "line_wave": True,
                                    "wave_wavelength": 14.0,
                                    "wave_amplitude": 2.4,
                                },
                            },
                        ],
                        "symbol": {"stroke_color": "#000000", "stroke_width": 1.4, "stroke_opacity": 1.0},
                    },
                )
            ]
            ml_dir = WebGISBuilder().build(
                WebGISProjectConfig(title="Rail & Wave ML", mode="standalone", engine="maplibre", layers=layers),
                tmp / "ml",
                geojson_sources={"routes": gj},
            )
            ml_app = (ml_dir / "app.js").read_text(encoding="utf-8")
            for tok in ("ensureLineMarkerIconImage", "collectRendererBranches", "addLineMarkerSymbolLayers", "markerLayerBaseOp", "symbol-placement"):
                self.assertIn(tok, ml_app)

            lf_dir = WebGISBuilder().build(
                WebGISProjectConfig(title="Rail & Wave LF", mode="standalone", engine="leaflet", layers=layers),
                tmp / "lf",
                geojson_sources={"routes": gj},
            )
            lf_app = (lf_dir / "app.js").read_text(encoding="utf-8")
            for tok in ("drawLeafletLineDecorations", "walkScreenPolyline", "scheduleDecorationRedraw", "_geosyncPassIdx"):
                self.assertIn(tok, lf_app)


if __name__ == "__main__":
    unittest.main()
