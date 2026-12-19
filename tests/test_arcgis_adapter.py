"""Unit tests for ArcGIS Pro CIM adapter (arcgis_pro/arcgis_adapter.py) and Toolbox (.pyt)."""

from __future__ import annotations

import ast
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
ARCGIS_DIR = REPO_ROOT / "arcgis_pro"
for _p in (str(REPO_ROOT), str(ARCGIS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import arcgis_adapter  # noqa: E402


def _rgb(r: float, g: float, b: float, a: float = 100.0):
    return SimpleNamespace(values=[r, g, b, a])


class CIMGrayColor(SimpleNamespace):
    pass


class CIMHSVColor(SimpleNamespace):
    pass


class CIMCMYKColor(SimpleNamespace):
    pass


class CIMSolidFill(SimpleNamespace):
    pass


class CIMSolidStroke(SimpleNamespace):
    pass


class CIMHatchFill(SimpleNamespace):
    pass


class CIMVectorMarker(SimpleNamespace):
    pass


class CIMGeometricEffectDashes(SimpleNamespace):
    pass


class CIMPolygonSymbol(SimpleNamespace):
    pass


class CIMLineSymbol(SimpleNamespace):
    pass


class CIMSimpleRenderer(SimpleNamespace):
    pass


class CIMUniqueValueRenderer(SimpleNamespace):
    pass


class CIMClassBreaksRenderer(SimpleNamespace):
    pass


class CIMLABColor(SimpleNamespace):
    pass


class CIMLinearContinuousColorRamp(SimpleNamespace):
    pass


class CIMMultipartColorRamp(SimpleNamespace):
    pass


class CIMPolarContinuousColorRamp(SimpleNamespace):
    pass


class CIMRasterUniqueValueColorizer(SimpleNamespace):
    pass


class CIMRasterClassifyColorizer(SimpleNamespace):
    pass


class CIMRasterStretchColorizer(SimpleNamespace):
    pass


class TestArcGISAdapter(unittest.TestCase):
    def test_cim_color_conversions(self) -> None:
        self.assertEqual(arcgis_adapter.cim_color_to_hex_opacity(_rgb(37, 99, 235, 100)), ("#2563EB", 1.0))
        self.assertEqual(arcgis_adapter.cim_color_to_hex_opacity(_rgb(0, 0, 0, 0)), ("#000000", 0.0))
        gray_hex, gray_op = arcgis_adapter.cim_color_to_hex_opacity(CIMGrayColor(values=[128, 50]))
        self.assertEqual(gray_hex, "#808080")
        self.assertAlmostEqual(gray_op, 0.5, places=2)
        hsv_hex, hsv_op = arcgis_adapter.cim_color_to_hex_opacity(CIMHSVColor(values=[0, 100, 100, 80]))
        self.assertEqual(hsv_hex, "#FF0000")
        self.assertAlmostEqual(hsv_op, 0.8, places=2)
        cmyk_hex, cmyk_op = arcgis_adapter.cim_color_to_hex_opacity(CIMCMYKColor(values=[100, 0, 0, 0, 100]))
        self.assertEqual(cmyk_hex, "#00FFFF")
        self.assertEqual(cmyk_op, 1.0)

    def test_extract_label_field_variants(self) -> None:
        self.assertEqual(arcgis_adapter.extract_label_field("$feature.NOM_COMMUN"), "NOM_COMMUN")
        self.assertEqual(arcgis_adapter.extract_label_field('$feature["arrondissement"]'), "arrondissement")
        self.assertEqual(arcgis_adapter.extract_label_field("[NOM]"), "NOM")
        self.assertEqual(arcgis_adapter.extract_label_field("REGION"), "REGION")

    def test_hollow_polygon_and_hatch_extract_from_cim(self) -> None:
        hollow_cim = SimpleNamespace(
            renderer=CIMSimpleRenderer(
                symbol=SimpleNamespace(
                    symbol=CIMPolygonSymbol(
                        symbolLayers=[
                            CIMSolidStroke(enable=True, width=1.6, color=_rgb(56, 189, 248, 100)),
                            CIMSolidFill(enable=True, color=_rgb(0, 0, 0, 0)),
                        ]
                    )
                )
            ),
            labelVisibility=True,
            labelClasses=[
                SimpleNamespace(
                    visibility=True,
                    expression="$feature.NOM_ARR",
                    textSymbol=SimpleNamespace(
                        height=10.0,
                        fontFamilyName="Times New Roman",
                        fontStyleName="Bold",
                        symbol=CIMPolygonSymbol(symbolLayers=[CIMSolidFill(enable=True, color=_rgb(15, 23, 42, 100))]),
                        haloSize=1.5,
                        haloSymbol=CIMPolygonSymbol(symbolLayers=[CIMSolidFill(enable=True, color=_rgb(255, 255, 255, 100))]),
                    ),
                )
            ],
        )
        style = arcgis_adapter.extract_layer_style_from_cim(hollow_cim, "polygon")
        self.assertEqual(style["renderer"], "single")
        self.assertFalse(style["symbol"]["has_fill"])
        self.assertEqual(style["symbol"]["fill_opacity"], 0.0)
        self.assertTrue(style["symbol"]["has_stroke"])
        self.assertEqual(style["symbol"]["stroke_color"], "#38BDF8")
        self.assertTrue(style["labels"]["enabled"])
        self.assertEqual(style["labels"]["field"], "NOM_ARR")
        self.assertTrue(style["labels"]["bold"])
        self.assertEqual(style["labels"]["halo_color"], "#FFFFFF")

    def test_unique_value_and_class_breaks_and_sld_generation(self) -> None:
        uv_cim = SimpleNamespace(
            renderer=CIMUniqueValueRenderer(
                fields=["fonction"],
                groups=[
                    SimpleNamespace(
                        classes=[
                            SimpleNamespace(
                                label="Route nationale",
                                values=[SimpleNamespace(fieldValues=["RN1"])],
                                symbol=SimpleNamespace(
                                    symbol=CIMLineSymbol(
                                        symbolLayers=[
                                            CIMSolidStroke(
                                                enable=True,
                                                width=2.4,
                                                color=_rgb(180, 83, 9, 100),
                                                effects=[CIMGeometricEffectDashes(dashTemplate=[4, 2])],
                                            )
                                        ]
                                    )
                                ),
                            )
                        ]
                    )
                ],
            ),
            labelVisibility=False,
        )
        uv_style = arcgis_adapter.extract_layer_style_from_cim(uv_cim, "line")
        self.assertEqual(uv_style["renderer"], "categorized")
        self.assertEqual(uv_style["field"], "fonction")
        self.assertEqual(uv_style["categories"][0]["value"], "RN1")
        self.assertEqual(uv_style["categories"][0]["symbol"]["line_dash"], [4.0, 2.0])

        sld_xml = arcgis_adapter.style_dict_to_sld(uv_style, "routes", "line", opacity=0.9)
        root = ET.fromstring(sld_xml)
        self.assertIn("StyledLayerDescriptor", root.tag)
        self.assertIn("RN1", sld_xml)
        self.assertIn("stroke-dasharray", sld_xml)

        cb_cim = SimpleNamespace(
            renderer=CIMClassBreaksRenderer(
                field="score",
                minimumBreak=0.0,
                breaks=[
                    SimpleNamespace(
                        upperBound=50.0,
                        label="Faible",
                        symbol=SimpleNamespace(
                            symbol=CIMPolygonSymbol(symbolLayers=[CIMSolidFill(enable=True, color=_rgb(239, 68, 68, 80))])
                        ),
                    ),
                    SimpleNamespace(
                        upperBound=100.0,
                        label="Fort",
                        symbol=SimpleNamespace(
                            symbol=CIMPolygonSymbol(symbolLayers=[CIMSolidFill(enable=True, color=_rgb(16, 185, 129, 80))])
                        ),
                    ),
                ],
            ),
            labelVisibility=False,
        )
        cb_style = arcgis_adapter.extract_layer_style_from_cim(cb_cim, "polygon")
        self.assertEqual(cb_style["renderer"], "graduated")
        self.assertEqual(len(cb_style["ranges"]), 2)
        self.assertEqual(cb_style["ranges"][0]["lower"], 0.0)
        self.assertEqual(cb_style["ranges"][1]["lower"], 50.0)
        cb_sld = arcgis_adapter.style_dict_to_sld(cb_style, "aptitude", "polygon")
        ET.fromstring(cb_sld)

    def test_pyt_toolbox_valid_python_syntax_and_defines_5_tools(self) -> None:
        pyt_path = ARCGIS_DIR / "GeoSyncStudio.pyt"
        src = pyt_path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(pyt_path))
        cls_names = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
        for expected in (
            "Toolbox",
            "ExportWebGISZip",
            "DeployCloudflareWebGIS",
            "LocalWifiPreview",
            "PublishToGeoServer",
            "PublishToGeoNode",
        ):
            self.assertIn(expected, cls_names)

    def test_cim_lab_and_achromatic_hsv_colors(self) -> None:
        black_hex, black_op = arcgis_adapter.cim_color_to_hex_opacity(CIMHSVColor(values=[-1, 0, 0, 100]))
        self.assertEqual(black_hex, "#000000")
        self.assertEqual(black_op, 1.0)
        white_hex, white_op = arcgis_adapter.cim_color_to_hex_opacity(CIMHSVColor(values=[-1, 0, 100, 100]))
        self.assertEqual(white_hex, "#FFFFFF")
        self.assertEqual(white_op, 1.0)
        lab_red, lab_op = arcgis_adapter.cim_color_to_hex_opacity(CIMLABColor(values=[53.24, 80.09, 67.20, 90.0]))
        self.assertTrue(lab_red.startswith("#F"))
        self.assertAlmostEqual(lab_op, 0.9, places=2)

    def test_raster_unique_classify_stretch_colorizers_and_png_encoding(self) -> None:
        uv_cim = SimpleNamespace(
            colorizer=CIMRasterUniqueValueColorizer(
                groups=[
                    SimpleNamespace(
                        classes=[
                            SimpleNamespace(label="1 - Faible", values=["1"], color=_rgb(255, 0, 0, 100), visible=True),
                            SimpleNamespace(label="2 - Elevée", values=["2"], color=_rgb(38, 115, 0, 100), visible=True),
                        ]
                    )
                ]
            )
        )
        uv_spec = arcgis_adapter.extract_raster_colorizer_from_cim(uv_cim)
        self.assertEqual(uv_spec["kind"], "unique")
        arr_u8 = np.array([[1, 255], [2, 1]], dtype=np.uint8)
        rgba_u, style_u = arcgis_adapter.colorize_raster_array(arr_u8, uv_spec, nodata_value=255)
        self.assertEqual(tuple(rgba_u[0, 0]), (255, 0, 0, 255))
        self.assertEqual(tuple(rgba_u[0, 1]), (0, 0, 0, 0))
        self.assertEqual(tuple(rgba_u[1, 0]), (38, 115, 0, 255))
        self.assertEqual(style_u["renderer"], "raster")
        self.assertEqual(len(style_u["classes"]), 2)

        cb_cim = SimpleNamespace(
            colorizer=CIMRasterClassifyColorizer(
                classBreaks=[
                    SimpleNamespace(upperBound=10.0, label="Bas", color=_rgb(255, 255, 0, 100)),
                    SimpleNamespace(upperBound=20.0, label="Haut", color=_rgb(0, 128, 0, 100)),
                ]
            )
        )
        cb_spec = arcgis_adapter.extract_raster_colorizer_from_cim(cb_cim)
        self.assertEqual(cb_spec["kind"], "classify")
        arr_f = np.array([[5.0, float("nan")], [15.0, 20.0]], dtype=np.float32)
        rgba_c, style_c = arcgis_adapter.colorize_raster_array(arr_f, cb_spec)
        self.assertEqual(tuple(rgba_c[0, 0]), (255, 255, 0, 255))
        self.assertEqual(tuple(rgba_c[0, 1]), (0, 0, 0, 0))
        self.assertEqual(tuple(rgba_c[1, 0]), (0, 128, 0, 255))
        self.assertEqual(len(style_c["classes"]), 2)

        st_cim = SimpleNamespace(
            colorizer=CIMRasterStretchColorizer(
                stretchType="PercentMinimumMaximum",
                minPercent=0.5,
                maxPercent=0.5,
                invert=False,
                colorRamp=CIMMultipartColorRamp(
                    colorRamps=[
                        CIMLinearContinuousColorRamp(
                            fromColor=CIMHSVColor(values=[-1, 0, 0, 100]),
                            toColor=_rgb(120, 200, 80, 100),
                        ),
                        CIMPolarContinuousColorRamp(
                            fromColor=_rgb(120, 200, 80, 100),
                            toColor=CIMHSVColor(values=[-1, 0, 100, 100]),
                            interpolationSpace="HSV",
                        ),
                    ]
                ),
            )
        )
        st_spec = arcgis_adapter.extract_raster_colorizer_from_cim(st_cim)
        self.assertEqual(st_spec["kind"], "stretch")
        arr_s = np.array([[1.0, float("nan")], [5.0, 10.0]], dtype=np.float32)
        rgba_s, style_s = arcgis_adapter.colorize_raster_array(arr_s, st_spec)
        self.assertEqual(tuple(rgba_s[0, 0]), (0, 0, 0, 255))
        self.assertEqual(tuple(rgba_s[0, 1]), (0, 0, 0, 0))
        self.assertEqual(tuple(rgba_s[1, 1]), (255, 255, 255, 255))
        self.assertEqual(style_s["renderer"], "raster")
        self.assertGreaterEqual(len(style_s["gradient"]), 3)

        with tempfile.TemporaryDirectory() as tmp_dir:
            png_out = arcgis_adapter.encode_rgba_png(rgba_u, Path(tmp_dir) / "test.png")
            data = png_out.read_bytes()
            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertGreater(len(data), 30)

    def test_resolve_layers_grouped_longname_and_pyt_gpstring_datatype(self) -> None:
        pyt_src = (ARCGIS_DIR / "GeoSyncStudio.pyt").read_text(encoding="utf-8")
        self.assertIn('datatype=["GPLayer", "GPString"]', pyt_src)
        self.assertNotIn('datatype="GPFeatureLayer"', pyt_src)

        vec_lyr = SimpleNamespace(
            name="Limite de la commune",
            longName="Limite de la commune",
            isGroupLayer=False,
            isBasemapLayer=False,
            isFeatureLayer=True,
            isRasterLayer=False,
            visible=False,
        )
        ras_lyr = SimpleNamespace(
            name="Aptitude au maraîchage",
            longName=r"1 - Résultat final et scores\Aptitude au maraîchage",
            isGroupLayer=False,
            isBasemapLayer=False,
            isFeatureLayer=False,
            isRasterLayer=True,
            visible=True,
        )
        fake_map = SimpleNamespace(listLayers=lambda: [vec_lyr, ras_lyr])

        got_long = arcgis_adapter.resolve_layers(
            [r"1 - Résultat final et scores\Aptitude au maraîchage", "Limite de la commune"],
            map_obj=fake_map,
            include_rasters=True,
        )
        self.assertEqual([l.name for l in got_long], ["Aptitude au maraîchage", "Limite de la commune"])

        got_quoted_semicolon = arcgis_adapter.resolve_layers(
            [r"'1 - Résultat final et scores\Aptitude au maraîchage';'Limite de la commune'"],
            map_obj=fake_map,
            include_rasters=True,
        )
        self.assertEqual([l.name for l in got_quoted_semicolon], ["Aptitude au maraîchage", "Limite de la commune"])

        got_short = arcgis_adapter.resolve_layers(
            ["Aptitude au maraîchage"],
            map_obj=fake_map,
            include_rasters=True,
        )
        self.assertEqual([l.name for l in got_short], ["Aptitude au maraîchage"])

    def test_exact_stretch_toc_labels_and_simple_renderer_label(self) -> None:
        sr_cim = SimpleNamespace(
            renderer=CIMSimpleRenderer(
                label="Commune cible",
                symbol=SimpleNamespace(
                    symbol=CIMPolygonSymbol(symbolLayers=[CIMSolidStroke(enable=True, width=2.0, color=_rgb(15, 23, 42, 100))])
                ),
            ),
            labelVisibility=False,
        )
        vec_style = arcgis_adapter.extract_layer_style_from_cim(sr_cim, "polygon")
        self.assertEqual(vec_style["symbol"]["label"], "Commune cible")

        st_cim = SimpleNamespace(
            colorizer=CIMRasterStretchColorizer(
                stretchType="PercentMinimumMaximum",
                minPercent=0.5,
                maxPercent=0.5,
                invert=False,
                stretchStats=SimpleNamespace(min=0.00230616, max=16.5732, mean=1.7, standardDeviation=None),
                stretchClasses=[
                    SimpleNamespace(label="0,00230616"),
                    SimpleNamespace(label=""),
                    SimpleNamespace(label="16,5732"),
                ],
                colorRamp=CIMLinearContinuousColorRamp(
                    fromColor=_rgb(255, 0, 0, 100),
                    toColor=_rgb(0, 255, 0, 100),
                ),
            )
        )
        spec = arcgis_adapter.extract_raster_colorizer_from_cim(st_cim)
        arr = np.linspace(0.2, 6.6, 100, dtype=np.float32).reshape(10, 10)
        rgba, style = arcgis_adapter.colorize_raster_array(arr, spec)
        self.assertEqual(rgba.shape, (10, 10, 4))
        self.assertEqual(style["min_label"], "0,00230616")
        self.assertEqual(style["max_label"], "16,5732")

    def test_graduated_heading_non_overlapping_sld_and_raster_sld(self) -> None:
        cb_cim = SimpleNamespace(
            renderer=CIMClassBreaksRenderer(
                field="S_Volume",
                heading="S_Volume",
                minimumBreak=0.0,
                breaks=[
                    SimpleNamespace(
                        upperBound=0.0,
                        label="0,000000",
                        symbol=SimpleNamespace(
                            symbol=CIMPolygonSymbol(symbolLayers=[CIMSolidFill(enable=True, color=_rgb(0, 92, 230, 100))])
                        ),
                    ),
                    SimpleNamespace(
                        upperBound=910233.0,
                        label="0,000001 - 910233,000000",
                        symbol=SimpleNamespace(
                            symbol=CIMPolygonSymbol(symbolLayers=[CIMSolidFill(enable=True, color=_rgb(0, 92, 230, 100))])
                        ),
                    ),
                ],
                defaultSymbol=SimpleNamespace(
                    symbol=CIMPolygonSymbol(symbolLayers=[CIMSolidFill(enable=True, color=_rgb(130, 130, 130, 100))])
                ),
            ),
            labelVisibility=False,
        )
        st = arcgis_adapter.extract_layer_style_from_cim(cb_cim, "polygon")
        self.assertEqual(st["heading"], "S_Volume")
        sld_xml = arcgis_adapter.style_dict_to_sld(st, "citernes", "polygon")
        ET.fromstring(sld_xml)
        self.assertIn("<ogc:PropertyIsGreaterThan>", sld_xml)
        self.assertIn("<ogc:PropertyIsLessThanOrEqualTo>", sld_xml)
        self.assertIn("<se:ElseFilter/>", sld_xml)
        self.assertIn("<se:Description><se:Title>", sld_xml)

        uv_ras_sld = arcgis_adapter.raster_colorizer_to_sld(
            {"kind": "unique", "value_map": {"1": (189, 190, 190, 255), "2": (255, 97, 27, 255)}, "classes": [{"label": "1", "color": "#BDBEBE"}, {"label": "2", "color": "#FF611B"}]},
            "zi_citernes",
            opacity=0.85,
        )
        ET.fromstring(uv_ras_sld)
        self.assertIn("<se:RasterSymbolizer>", uv_ras_sld)
        self.assertIn('type="values"', uv_ras_sld)
        self.assertIn("<se:Opacity>0.85</se:Opacity>", uv_ras_sld)

    def test_cim_line_markers_extract_and_emit_graphic_stroke_sld(self) -> None:
        line_cim = SimpleNamespace(
            renderer=CIMSimpleRenderer(
                symbol=SimpleNamespace(
                    symbol=SimpleNamespace(
                        symbolLayers=[
                            SimpleNamespace(
                                __class__=type("CIMSolidStroke", (), {}),
                            )
                        ]
                    )
                )
            )
        )
        # Use concrete CIM marker class with markerPlacement along line
        CIMVectorMarker = type("CIMVectorMarker", (), {})
        CIMPlacement = type("CIMMarkerPlacementAlongLineSameSize", (), {})
        CIMSolidStroke = type("CIMSolidStroke", (), {})
        vm = CIMVectorMarker()
        vm.enable = True
        vm.size = 6.0
        vm.rotation = 0.0
        vm.markerPlacement = CIMPlacement()
        vm.markerPlacement.placementTemplate = [10.0]
        vm.markerPlacement.offset = 0.0
        vm.markerPlacement.angleToLine = True
        mg_geom = SimpleNamespace(paths=[[[0, -3], [0, 3]]])
        mg_sl = CIMSolidStroke()
        mg_sl.enable = True
        mg_sl.width = 1.0
        mg_sl.color = _rgb(0, 0, 0, 100)
        mg_sym = SimpleNamespace(symbolLayers=[mg_sl])
        vm.markerGraphics = [SimpleNamespace(geometry=mg_geom, symbol=mg_sym)]
        base_stroke = CIMSolidStroke()
        base_stroke.enable = True
        base_stroke.width = 1.0
        base_stroke.color = _rgb(0, 0, 0, 100)
        line_sym = SimpleNamespace(symbolLayers=[vm, base_stroke])
        sym_dict = arcgis_adapter.extract_cim_symbol_dict(line_sym, "line")
        self.assertEqual(len(sym_dict["line_markers"]), 1)
        self.assertEqual(sym_dict["line_markers"][0]["shape"], "line")
        sld_xml = arcgis_adapter.style_dict_to_sld({"renderer": "single", "symbol": sym_dict}, "rail", "line")
        ET.fromstring(sld_xml)
        self.assertIn("<se:GraphicStroke>", sld_xml)
        self.assertIn("shape://vertline", sld_xml)
        self.assertIn('name="stroke-dasharray"', sld_xml)


if __name__ == "__main__":
    unittest.main()
