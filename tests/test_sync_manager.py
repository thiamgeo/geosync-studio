"""Unit tests for geosync_core.sync_manager."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.models import LayerSpec, PostGISConfig
from geosync_core.style_engine import StyleHistoryStore
from geosync_core.sync_manager import SyncManager


class TestSyncManager(unittest.TestCase):
    def test_publish_mixed_postgis_and_gpkg_with_reversed_layer_group(self) -> None:
        gs = MagicMock()
        gs.datastore_exists.return_value = False
        gs.publish_postgis_table.return_value = "created"
        gs.get_wms_preview_url.side_effect = (
            lambda workspace, layer_name, srs="EPSG:4326": f"http://gs/{workspace}/{layer_name}"
        )
        gs.get_wms_capabilities_url.return_value = "http://gs/ws/wms?GetCapabilities"

        pg_cfg = PostGISConfig(name="bd_sante_senegal", database="bd_sante_senegal", username="postgres", password="pw")

        # Layer order in QGIS: top="Zone Test Échantillon", bottom="commune_dakar1"
        layers = [
            LayerSpec(
                layer_id="mem1",
                name="Zone Test Échantillon",
                published_name="Zone Test Échantillon",
                source_type="memory",
                crs_authid="EPSG:4326",
                style_sld="<StyledLayerDescriptor version='1.1.0'/>",
                selected=True,
            ),
            LayerSpec(
                layer_id="pg1",
                name="commune_dakar1",
                published_name="commune_dakar1",
                source_type="postgis",
                crs_authid="EPSG:32628",
                is_postgis=True,
                pg_database="bd_sante_senegal",
                pg_table="commune_dakar1",
                style_sld="<StyledLayerDescriptor version='1.1.0'/>",
                selected=True,
            ),
        ]

        def fake_gpkg_exporter(layer: LayerSpec, out_dir: str) -> str:
            p = os.path.join(out_dir, f"{layer.published_name}.gpkg")
            with open(p, "wb") as fh:
                fh.write(b"gpkg")
            return p

        mgr = SyncManager(gs_client=gs)
        report = mgr.publish_project(
            layers=layers,
            workspace="geosync_test",
            mode="postgis",
            pg_config=pg_cfg,
            gpkg_exporter=fake_gpkg_exporter,
            create_layer_group=True,
            layer_group_name="carte_test",
        )

        self.assertEqual(report.success_count, 2)
        self.assertEqual(report.error_count, 0)
        gs.ensure_workspace.assert_called_once_with("geosync_test")
        gs.upload_geopackage.assert_called_once()
        gs.publish_postgis_table.assert_called_once()

        # GeoServer LayerGroup must receive bottom-to-top order (reversed QGIS visual order)
        gs.ensure_layer_group.assert_called_once_with(
            workspace="geosync_test",
            group_name="carte_test",
            layer_names=["commune_dakar1", "zone_test_echantillon"],
            title="carte_test",
        )

    def test_style_failure_does_not_fail_layer_data_publish(self) -> None:
        gs = MagicMock()
        gs.publish_postgis_table.return_value = "updated"
        gs.publish_style.side_effect = RuntimeError("SLD error")
        gs.get_wms_preview_url.return_value = "http://gs/ws/lyr"
        gs.get_wms_capabilities_url.return_value = "http://gs/ws/wms"

        pg_cfg = PostGISConfig(name="bd", database="bd")
        layers = [
            LayerSpec(
                layer_id="pg1",
                name="commune",
                published_name="commune",
                source_type="postgis",
                crs_authid="EPSG:4326",
                is_postgis=True,
                pg_database="bd",
                pg_table="commune",
                style_sld="<bad/>",
                selected=True,
            )
        ]

        report = SyncManager(gs).publish_project(layers=layers, workspace="ws", mode="postgis", pg_config=pg_cfg)
        self.assertEqual(report.success_count, 1)
        self.assertEqual(report.error_count, 0)
        self.assertIn("style SLD ignoré", report.results[0].message)

    def test_layer_group_name_collision_adds_suffix(self) -> None:
        gs = MagicMock()
        gs.publish_postgis_table.return_value = "created"
        gs.get_wms_preview_url.return_value = "http://gs/ws/lyr"
        gs.get_wms_capabilities_url.return_value = "http://gs/ws/wms"

        pg_cfg = PostGISConfig(name="bd", database="bd")
        layers = [
            LayerSpec(
                layer_id="pg1",
                name="carte",
                published_name="carte",
                source_type="postgis",
                crs_authid="EPSG:4326",
                is_postgis=True,
                pg_database="bd",
                pg_table="carte",
                selected=True,
            )
        ]

        report = SyncManager(gs).publish_project(
            layers=layers,
            workspace="ws",
            mode="postgis",
            pg_config=pg_cfg,
            create_layer_group=True,
            layer_group_name="carte",
        )
        self.assertEqual(report.layer_group_name, "carte_group")
        gs.ensure_layer_group.assert_called_once_with(
            workspace="ws",
            group_name="carte_group",
            layer_names=["carte"],
            title="carte",
        )

    def test_publish_aligns_sld_attributes_and_falls_back_when_style_rejected(self) -> None:
        sld = (
            '<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" '
            'xmlns:se="http://www.opengis.net/se" xmlns:ogc="http://www.opengis.net/ogc" version="1.1.0">'
            "<NamedLayer><se:Name>x</se:Name><UserStyle><se:FeatureTypeStyle><se:Rule>"
            "<se:TextSymbolizer><se:Label><ogc:PropertyName>NOM</ogc:PropertyName></se:Label>"
            "</se:TextSymbolizer></se:Rule></se:FeatureTypeStyle></UserStyle></NamedLayer>"
            "</StyledLayerDescriptor>"
        )
        pg_cfg = PostGISConfig(name="bd", database="bd")

        def make_layers() -> list[LayerSpec]:
            return [
                LayerSpec(
                    layer_id="pg1",
                    name="localites",
                    published_name="localites",
                    source_type="postgis",
                    crs_authid="EPSG:4326",
                    is_postgis=True,
                    pg_database="bd",
                    pg_table="localites",
                    style_sld=sld,
                    selected=True,
                )
            ]

        # 1) Attribute names are aligned to the real column before upload; render check passes
        gs = MagicMock()
        gs.publish_postgis_table.return_value = "created"
        gs.get_wms_preview_url.return_value = "http://gs/ws/localites"
        gs.get_wms_capabilities_url.return_value = "http://gs/ws/wms"
        gs.get_featuretype_info.return_value = {"attributes": ["qc_id", "nom"], "bbox": None}
        gs.check_layer_renders.return_value = ""
        report = SyncManager(gs).publish_project(
            layers=make_layers(), workspace="ws", mode="postgis", pg_config=pg_cfg
        )
        self.assertEqual(report.error_count, 0)
        uploaded = gs.publish_style.call_args.kwargs["sld_xml"]
        self.assertIn(">nom</ogc:PropertyName>", uploaded)
        self.assertNotIn(">NOM</ogc:PropertyName>", uploaded)
        self.assertEqual(report.results[0].message, "Publiée avec succès")
        gs.assign_layer_style.assert_called_once()

        # 2) GeoServer still refuses the style -> generic fallback and explicit message
        gs2 = MagicMock()
        gs2.publish_postgis_table.return_value = "created"
        gs2.get_wms_preview_url.return_value = "http://gs/ws/localites"
        gs2.get_wms_capabilities_url.return_value = "http://gs/ws/wms"
        gs2.get_featuretype_info.return_value = {"attributes": ["qc_id", "nom"], "bbox": None}
        gs2.check_layer_renders.return_value = "The style specifies an attribute named 'X'"
        report2 = SyncManager(gs2).publish_project(
            layers=make_layers(), workspace="ws", mode="postgis", pg_config=pg_cfg
        )
        self.assertEqual(report2.error_count, 0)
        self.assertEqual(report2.results[0].style_name, "generic")
        self.assertIn("refusé par GeoServer", report2.results[0].message)
        self.assertEqual(gs2.assign_layer_style.call_args_list[-1].args[2], "generic")

    def test_quick_sync_hash_diff_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            gs = MagicMock()
            gs.truncate_gwc_layer.return_value = True
            store = StyleHistoryStore(tmp_dir, max_revisions=5)
            mgr = SyncManager(gs_client=gs, history_store=store)

            sld_v1 = '<StyledLayerDescriptor xmlns="http://www.opengis.net/sld" xmlns:se="http://www.opengis.net/se" version="1.1.0"><NamedLayer><se:Name>c</se:Name><UserStyle><se:FeatureTypeStyle><se:Rule><se:PointSymbolizer><se:Graphic><se:Mark><se:Fill><se:SvgParameter name="fill">#111111</se:SvgParameter></se:Fill></se:Mark></se:Graphic></se:PointSymbolizer></se:Rule></se:FeatureTypeStyle></UserStyle></NamedLayer></StyledLayerDescriptor>'
            sld_v2 = sld_v1.replace("#111111", "#222222")

            lyr = LayerSpec(
                layer_id="1",
                name="communes",
                published_name="communes",
                source_type="postgis",
                crs_authid="EPSG:4326",
                style_sld=sld_v1,
                selected=True,
            )
            hashes: dict[str, str] = {}

            # First quick sync -> updates style
            rep1 = mgr.quick_sync_styles([lyr], workspace="ws", last_hashes=hashes)
            self.assertEqual(rep1.updated_styles, ["communes"])
            self.assertEqual(rep1.skipped_unchanged, [])
            self.assertEqual(rep1.gwc_purged, ["communes"])

            # Second quick sync with unchanged style -> skipped (0 publish calls)
            gs.publish_style.reset_mock()
            rep2 = mgr.quick_sync_styles([lyr], workspace="ws", last_hashes=hashes)
            self.assertEqual(rep2.updated_styles, [])
            self.assertEqual(rep2.skipped_unchanged, ["communes"])
            gs.publish_style.assert_not_called()

            # Third quick sync with changed color -> updates style
            lyr.style_sld = sld_v2
            rep3 = mgr.quick_sync_styles([lyr], workspace="ws", last_hashes=hashes)
            self.assertEqual(rep3.updated_styles, ["communes"])

            revs = store.list_revisions("ws", "communes")
            self.assertEqual(len(revs), 2)
            older_rev = revs[1]

            # Rollback to older revision (#111111)
            gs.publish_style.reset_mock()
            restored = mgr.rollback_style("ws", "communes", older_rev.revision_id)
            self.assertEqual(restored.style_hash, older_rev.style_hash)
            gs.publish_style.assert_called_once()
            self.assertIn("#111111", gs.publish_style.call_args.kwargs["sld_xml"])


if __name__ == "__main__":
    unittest.main()
