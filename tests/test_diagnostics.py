"""Unit tests for geosync_core.diagnostics."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.diagnostics import ProjectDiagnostics
from geosync_core.models import GeoServerConfig, LayerSpec, PostGISConfig


class TestProjectDiagnostics(unittest.TestCase):
    def test_detects_missing_crs_invalid_name_duplicates_and_empty(self) -> None:
        gs = GeoServerConfig(url="http://localhost:8083/geoserver", workspace="ws_test")
        layers = [
            LayerSpec(
                layer_id="1",
                name="Zone Échantillon",
                published_name="Zone Échantillon",
                source_type="memory",
                crs_authid="",
                feature_count=0,
                selected=True,
            ),
            LayerSpec(
                layer_id="2",
                name="Points A",
                published_name="points",
                source_type="vector_file",
                crs_authid="EPSG:4326",
                feature_count=5,
                selected=True,
            ),
            LayerSpec(
                layer_id="3",
                name="Points B",
                published_name="points",
                source_type="vector_file",
                crs_authid="EPSG:4326",
                feature_count=3,
                selected=True,
            ),
        ]
        issues = ProjectDiagnostics().run(gs, layers, mode="geopackage", check_remote=False)
        codes = {i.code for i in issues}
        self.assertIn("missing_crs", codes)
        self.assertIn("invalid_layer_name", codes)
        self.assertIn("duplicate_name", codes)
        self.assertIn("empty_layer", codes)

    def test_detects_postgis_db_mismatch(self) -> None:
        gs = GeoServerConfig(url="http://localhost:8083/geoserver", workspace="ws_test")
        pg = PostGISConfig(name="bd_sante_senegal", database="bd_sante_senegal")
        layers = [
            LayerSpec(
                layer_id="1",
                name="forages",
                published_name="forages",
                source_type="postgis",
                crs_authid="EPSG:32628",
                feature_count=10,
                is_postgis=True,
                pg_database="bd_forages_thies",
                pg_table="forages",
                selected=True,
            )
        ]
        issues = ProjectDiagnostics().run(gs, layers, mode="postgis", pg_config=pg, check_remote=False)
        codes = {i.code for i in issues}
        self.assertIn("postgis_db_mismatch", codes)


if __name__ == "__main__":
    unittest.main()
