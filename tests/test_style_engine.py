"""Unit tests for geosync_core.style_engine (SVG ZIP, opacity, hash, rollback)."""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.style_engine import StyleEngine, StyleHistoryStore


class TestStyleEngine(unittest.TestCase):
    def test_prepare_sld_embeds_parametric_svg_applies_opacity_and_detects_labels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            svg_path = Path(tmp_dir) / "hopital.svg"
            svg_path.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
                '<circle cx="8" cy="8" r="6" fill="param(fill) #000" stroke="param(outline)"/>'
                "</svg>",
                encoding="utf-8",
            )
            raw_sld = f"""<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:se="http://www.opengis.net/se" xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1.0">
  <NamedLayer>
    <se:Name>OldName</se:Name>
    <UserStyle>
      <se:FeatureTypeStyle>
        <se:Rule>
          <se:PointSymbolizer>
            <se:Graphic>
              <se:ExternalGraphic>
                <se:OnlineResource xlink:href="{svg_path.as_posix()}?fill=%231d4ed8&amp;outline=%23ffffff" xlink:type="simple"/>
                <se:Format>image/svg+xml</se:Format>
              </se:ExternalGraphic>
              <se:ExternalGraphic>
                <se:OnlineResource xlink:href="hopital.svg" xlink:type="simple"/>
                <se:Format>image/svg+xml</se:Format>
              </se:ExternalGraphic>
              <se:Mark>
                <se:Fill>
                  <se:SvgParameter name="fill">#1d4ed8</se:SvgParameter>
                </se:Fill>
                <se:Stroke>
                  <se:SvgParameter name="stroke">#ffffff</se:SvgParameter>
                  <se:SvgParameter name="stroke-opacity">1</se:SvgParameter>
                </se:Stroke>
              </se:Mark>
            </se:Graphic>
          </se:PointSymbolizer>
          <se:TextSymbolizer>
            <se:Label>nom</se:Label>
          </se:TextSymbolizer>
        </se:Rule>
      </se:FeatureTypeStyle>
    </UserStyle>
  </NamedLayer>
</StyledLayerDescriptor>"""

            engine = StyleEngine()
            prep1 = engine.prepare_sld(
                raw_sld_xml=raw_sld,
                published_name="Structures Santé",
                sld_version="1.1.0",
                layer_opacity=0.5,
            )
            prep2 = engine.prepare_sld(
                raw_sld_xml=raw_sld,
                published_name="Structures Santé",
                sld_version="1.1.0",
                layer_opacity=0.5,
            )

            self.assertTrue(prep1.has_labels)
            self.assertEqual(prep1.style_hash, prep2.style_hash)
            self.assertEqual(len(prep1.svg_assets), 1)
            asset_name, asset_bytes = next(iter(prep1.svg_assets.items()))
            svg_text = asset_bytes.decode("utf-8")
            self.assertIn('fill="#1d4ed8"', svg_text)
            self.assertIn('stroke="#ffffff"', svg_text)
            self.assertIn(asset_name, prep1.sld_xml)
            self.assertNotIn("hopital.svg?fill", prep1.sld_xml)
            self.assertIn("0.5", prep1.sld_xml)
            self.assertIn("<se:Name>structures_sante</se:Name>", prep1.sld_xml)
            self.assertIn('name="partials">false<', prep1.sld_xml)
            self.assertIn('name="group">yes<', prep1.sld_xml)
            self.assertIn('name="labelAllGroup">false<', prep1.sld_xml)

            zip_bytes = engine.build_style_zip(prep1.style_name, prep1.sld_xml, prep1.svg_assets)
            with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
                names = set(zf.namelist())
                self.assertIn(f"{prep1.style_name}.sld", names)
                self.assertIn(asset_name, names)

    def test_prepare_sld_aligns_property_names_to_real_columns(self) -> None:
        """SLD attribute names must follow the exact column names published in GeoServer."""
        raw_sld = """<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" xmlns:se="http://www.opengis.net/se" version="1.1.0">
  <NamedLayer>
    <se:Name>x</se:Name>
    <UserStyle>
      <se:FeatureTypeStyle>
        <se:Rule>
          <ogc:Filter>
            <ogc:PropertyIsEqualTo>
              <ogc:PropertyName>Dept</ogc:PropertyName>
              <ogc:Literal>Dakar</ogc:Literal>
            </ogc:PropertyIsEqualTo>
          </ogc:Filter>
          <se:TextSymbolizer>
            <se:Label><ogc:PropertyName>NOM</ogc:PropertyName></se:Label>
          </se:TextSymbolizer>
          <se:TextSymbolizer>
            <se:Label><ogc:PropertyName>Region</ogc:PropertyName></se:Label>
          </se:TextSymbolizer>
          <se:TextSymbolizer>
            <se:Label><ogc:PropertyName>statut</ogc:PropertyName></se:Label>
          </se:TextSymbolizer>
          <se:TextSymbolizer>
            <se:Label><ogc:PropertyName>inconnu</ogc:PropertyName></se:Label>
          </se:TextSymbolizer>
        </se:Rule>
      </se:FeatureTypeStyle>
    </UserStyle>
  </NamedLayer>
</StyledLayerDescriptor>"""
        engine = StyleEngine()
        attrs = ["qc_id", "dept", "nom", "région", "statut"]

        aligned = engine.prepare_sld(raw_sld, "x", layer_attributes=attrs)
        self.assertIn("<ogc:PropertyName>dept</ogc:PropertyName>", aligned.sld_xml)
        self.assertIn("<ogc:PropertyName>nom</ogc:PropertyName>", aligned.sld_xml)
        self.assertIn("<ogc:PropertyName>région</ogc:PropertyName>", aligned.sld_xml)
        self.assertIn("<ogc:PropertyName>statut</ogc:PropertyName>", aligned.sld_xml)
        self.assertIn("<ogc:PropertyName>inconnu</ogc:PropertyName>", aligned.sld_xml)
        self.assertTrue(any("inconnu" in w for w in aligned.warnings))
        self.assertFalse(any("NOM" in w or "Dept" in w for w in aligned.warnings))

        untouched = engine.prepare_sld(raw_sld, "x")
        self.assertIn("<ogc:PropertyName>NOM</ogc:PropertyName>", untouched.sld_xml)
        self.assertNotEqual(untouched.style_hash, aligned.style_hash)

    def test_history_store_deduplicates_and_caps_at_max_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            store = StyleHistoryStore(tmp_dir, max_revisions=5)
            engine = StyleEngine()

            hashes = []
            for idx in range(7):
                sld = (
                    '<StyledLayerDescriptor version="1.1.0">'
                    f'<NamedLayer><Name>communes</Name><UserStyle><Name>S{idx}</Name></UserStyle></NamedLayer>'
                    '</StyledLayerDescriptor>'
                )
                prep = engine.prepare_sld(sld, "communes")
                rev = store.record("ws_test", "communes", prep, note=f"rev-{idx}")
                # Recording same style twice consecutively should deduplicate
                dup = store.record("ws_test", "communes", prep, note="dup")
                self.assertEqual(rev.revision_id, dup.revision_id)
                hashes.append(prep.style_hash)

            revs = store.list_revisions("ws_test", "communes")
            self.assertEqual(len(revs), 5)
            self.assertEqual(revs[0].style_hash, hashes[-1])
            self.assertEqual(revs[-1].style_hash, hashes[2])
            self.assertEqual(store.get_latest_hash("ws_test", "communes"), hashes[-1])

            picked = store.get_revision("ws_test", "communes", revs[2].revision_id)
            self.assertIsNotNone(picked)
            self.assertEqual(picked.style_hash, revs[2].style_hash)

    def test_prepare_sld_normalizes_qgis_hatches_brushes_and_custom_shapes(self) -> None:
        raw_sld = """<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:se="http://www.opengis.net/se" xmlns:ogc="http://www.opengis.net/ogc" version="1.1.0">
  <NamedLayer>
    <se:Name>aires</se:Name>
    <UserStyle>
      <se:FeatureTypeStyle>
        <se:Rule>
          <se:PolygonSymbolizer>
            <se:Fill>
              <se:GraphicFill>
                <se:Graphic>
                  <se:Mark>
                    <se:WellKnownName>horline</se:WellKnownName>
                    <se:Stroke><se:SvgParameter name="stroke">#000000</se:SvgParameter></se:Stroke>
                  </se:Mark>
                  <se:Size>7</se:Size>
                  <se:Rotation><ogc:Literal>45</ogc:Literal></se:Rotation>
                </se:Graphic>
              </se:GraphicFill>
            </se:Fill>
          </se:PolygonSymbolizer>
          <se:PolygonSymbolizer>
            <se:Fill>
              <se:GraphicFill>
                <se:Graphic>
                  <se:Mark>
                    <se:WellKnownName>horline</se:WellKnownName>
                    <se:Stroke><se:SvgParameter name="stroke">#000000</se:SvgParameter></se:Stroke>
                  </se:Mark>
                  <se:Size>7</se:Size>
                  <se:Rotation><ogc:Literal>135</ogc:Literal></se:Rotation>
                </se:Graphic>
              </se:GraphicFill>
            </se:Fill>
          </se:PolygonSymbolizer>
          <se:PolygonSymbolizer>
            <se:Fill>
              <se:GraphicFill>
                <se:Graphic>
                  <se:Mark>
                    <se:WellKnownName>brush://dense4</se:WellKnownName>
                    <se:Fill><se:SvgParameter name="fill">#16a34a</se:SvgParameter></se:Fill>
                  </se:Mark>
                </se:Graphic>
              </se:GraphicFill>
            </se:Fill>
          </se:PolygonSymbolizer>
          <se:PolygonSymbolizer>
            <se:Fill>
              <se:GraphicFill>
                <se:Graphic>
                  <se:Mark>
                    <se:WellKnownName>x</se:WellKnownName>
                    <se:Stroke><se:SvgParameter name="stroke">#dc2626</se:SvgParameter></se:Stroke>
                  </se:Mark>
                </se:Graphic>
              </se:GraphicFill>
            </se:Fill>
          </se:PolygonSymbolizer>
          <se:PolygonSymbolizer>
            <se:Fill>
              <se:GraphicFill>
                <se:Graphic>
                  <se:Mark>
                    <se:WellKnownName>line</se:WellKnownName>
                    <se:Stroke><se:SvgParameter name="stroke">#4daf4a</se:SvgParameter></se:Stroke>
                  </se:Mark>
                </se:Graphic>
              </se:GraphicFill>
            </se:Fill>
          </se:PolygonSymbolizer>
          <se:PointSymbolizer>
            <se:Graphic>
              <se:Mark>
                <se:WellKnownName>diamond</se:WellKnownName>
                <se:Fill><se:SvgParameter name="fill">#22c55e</se:SvgParameter></se:Fill>
                <se:Stroke><se:SvgParameter name="stroke">#14532d</se:SvgParameter></se:Stroke>
              </se:Mark>
              <se:Size>10</se:Size>
            </se:Graphic>
          </se:PointSymbolizer>
        </se:Rule>
      </se:FeatureTypeStyle>
    </UserStyle>
  </NamedLayer>
</StyledLayerDescriptor>"""

        prep = StyleEngine().prepare_sld(raw_sld, "aires")
        self.assertIn("shape://slash", prep.sld_xml)
        self.assertIn("shape://backslash", prep.sld_xml)
        self.assertIn("<se:Size>9.9</se:Size>", prep.sld_xml)
        self.assertIn("shape://times", prep.sld_xml)
        self.assertIn("shape://vertline", prep.sld_xml)
        self.assertNotIn(">horline<", prep.sld_xml)
        self.assertNotIn("brush://dense4", prep.sld_xml)
        self.assertNotIn(">diamond<", prep.sld_xml)
        dense_assets = [k for k in prep.svg_assets if k.startswith("dense4_")]
        diamond_assets = [k for k in prep.svg_assets if k.startswith("diamond_")]
        self.assertEqual(len(dense_assets), 1)
        self.assertEqual(len(diamond_assets), 1)
        self.assertIn("#16a34a", prep.svg_assets[dense_assets[0]].decode("utf-8"))
        self.assertIn("#22c55e", prep.svg_assets[diamond_assets[0]].decode("utf-8"))

    def test_sanitize_sld_strokes_and_half_shapes(self) -> None:
        raw_sld = """<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:se="http://www.opengis.net/se" version="1.1.0">
  <NamedLayer>
    <se:Name>routes</se:Name>
    <UserStyle>
      <se:FeatureTypeStyle>
        <se:Rule>
          <se:LineSymbolizer>
            <se:Stroke>
              <se:SvgParameter name="stroke">#111827</se:SvgParameter>
              <se:SvgParameter name="stroke-dasharray">5, 0, 2</se:SvgParameter>
            </se:Stroke>
          </se:LineSymbolizer>
          <se:PointSymbolizer>
            <se:Graphic>
              <se:Mark>
                <se:WellKnownName>semi_circle</se:WellKnownName>
                <se:Fill><se:SvgParameter name="fill">#10b981</se:SvgParameter></se:Fill>
              </se:Mark>
            </se:Graphic>
          </se:PointSymbolizer>
        </se:Rule>
      </se:FeatureTypeStyle>
    </UserStyle>
  </NamedLayer>
</StyledLayerDescriptor>"""
        prep = StyleEngine().prepare_sld(raw_sld, "routes")
        self.assertIn(">5 0.5 2<", prep.sld_xml)
        self.assertTrue(any(k.startswith("semi_circle_") for k in prep.svg_assets))

    def test_standalone_sld_replaces_svgs_and_aligns_dataset_schema(self) -> None:
        raw_sld = """<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:se="http://www.opengis.net/se" xmlns:ogc="http://www.opengis.net/ogc" xmlns:xlink="http://www.w3.org/1999/xlink" version="1.1.0">
  <NamedLayer>
    <se:Name>old_name</se:Name>
    <UserStyle>
      <se:FeatureTypeStyle>
        <se:Rule>
          <ogc:Filter>
            <ogc:PropertyIsEqualTo>
              <ogc:PropertyName>NOM_DEPT</ogc:PropertyName>
              <ogc:Literal>Thies</ogc:Literal>
            </ogc:PropertyIsEqualTo>
          </ogc:Filter>
          <se:PointSymbolizer>
            <se:Graphic>
              <se:ExternalGraphic>
                <se:OnlineResource xlink:href="file:///C:/missing/icon.svg?fill=%23dc2626&amp;outline=%23ffffff" xlink:type="simple"/>
                <se:Format>image/svg+xml</se:Format>
              </se:ExternalGraphic>
            </se:Graphic>
          </se:PointSymbolizer>
        </se:Rule>
        <se:Rule>
          <se:Name>empty_rule</se:Name>
        </se:Rule>
      </se:FeatureTypeStyle>
    </UserStyle>
  </NamedLayer>
</StyledLayerDescriptor>"""
        engine = StyleEngine()
        prep = engine.prepare_sld(raw_sld, "sites", standalone_sld=True)
        self.assertNotIn("ExternalGraphic", prep.sld_xml)
        self.assertNotIn("empty_rule", prep.sld_xml)
        self.assertIn("<se:WellKnownName>circle</se:WellKnownName>", prep.sld_xml)
        self.assertIn("#dc2626", prep.sld_xml)
        self.assertEqual(prep.svg_assets, {})

        aligned = engine.align_sld_for_dataset(
            prep.sld_xml,
            dataset_name="geonode:sites_thies",
            attribute_names=["fid", "nom_dept"],
            standalone_sld=True,
        )
        self.assertIn("<se:Name>geonode:sites_thies</se:Name>", aligned)
        self.assertIn("<ogc:PropertyName>nom_dept</ogc:PropertyName>", aligned)

    def test_graphic_stroke_gap_converted_to_dasharray_and_line_fill_stripped(self) -> None:
        raw_sld = """<?xml version="1.0" encoding="UTF-8"?>
<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:se="http://www.opengis.net/se" xmlns:ogc="http://www.opengis.net/ogc" version="1.1.0">
  <NamedLayer>
    <se:Name>routes</se:Name>
    <UserStyle>
      <se:FeatureTypeStyle>
        <se:Rule>
          <se:Name>Chemin de fer</se:Name>
          <se:LineSymbolizer>
            <se:Stroke>
              <se:GraphicStroke>
                <se:Graphic>
                  <se:Mark>
                    <se:WellKnownName>shape://vertline</se:WellKnownName>
                    <se:Fill><se:SvgParameter name="fill">#ff0000</se:SvgParameter></se:Fill>
                    <se:Stroke><se:SvgParameter name="stroke">#000000</se:SvgParameter></se:Stroke>
                  </se:Mark>
                  <se:Size>9</se:Size>
                </se:Graphic>
                <se:Gap><ogc:Literal>11</ogc:Literal></se:Gap>
              </se:GraphicStroke>
            </se:Stroke>
          </se:LineSymbolizer>
        </se:Rule>
      </se:FeatureTypeStyle>
    </UserStyle>
  </NamedLayer>
</StyledLayerDescriptor>"""
        prep = StyleEngine().prepare_sld(raw_sld, "routes")
        self.assertNotIn("<se:Gap>", prep.sld_xml)
        self.assertNotIn("#ff0000", prep.sld_xml)
        self.assertIn('name="stroke-dasharray">2 11<', prep.sld_xml)


if __name__ == "__main__":
    unittest.main()
