"""Unit tests for geosync_core.geoserver_client."""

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

from geosync_core.exceptions import GeoServerAPIError, GeoServerAuthError
from geosync_core.geoserver_client import GeoServerClient
from geosync_core.models import GeoServerConfig, PostGISConfig


def _mock_response(status_code: int = 200, json_data=None, text: str = ""):
    resp = MagicMock()
    resp.status_code = status_code
    if json_data is not None:
        import json

        resp.text = json.dumps(json_data)
        resp.json.return_value = json_data
    else:
        resp.text = text
        resp.json.side_effect = ValueError("No JSON")
    return resp


class TestGeoServerClient(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = GeoServerConfig(
            url="http://localhost:8083/geoserver/",
            username="admin",
            password="geoserver",
            workspace="test_ws",
        )
        self.client = GeoServerClient(self.cfg)
        self.client.session = MagicMock()

    def test_normalized_url(self) -> None:
        cfg = GeoServerConfig(url="http://localhost:8083/geoserver/rest/")
        self.assertEqual(cfg.normalized_url(), "http://localhost:8083/geoserver")

    def test_test_connection_parses_versions(self) -> None:
        self.client.session.request.return_value = _mock_response(
            200,
            {
                "about": {
                    "resource": [
                        {"@name": "GeoServer", "Version": "2.28.5"},
                        {"@name": "GeoTools", "Version": "34.5"},
                        {"@name": "GeoWebCache", "Version": "1.28.5"},
                    ]
                }
            },
        )
        info = self.client.test_connection()
        self.assertEqual(info["geoserver"], "2.28.5")
        self.assertEqual(info["geowebcache"], "1.28.5")

    def test_list_workspaces_empty_and_filled(self) -> None:
        self.client.session.request.return_value = _mock_response(200, {"workspaces": ""})
        self.assertEqual(self.client.list_workspaces(), [])

        self.client.session.request.return_value = _mock_response(
            200, {"workspaces": {"workspace": [{"name": "bd_sante_senegal"}, {"name": "sf"}]}}
        )
        self.assertEqual(self.client.list_workspaces(), ["bd_sante_senegal", "sf"])

    def test_ensure_workspace_non_destructive(self) -> None:
        # Already exists -> returns False and does not POST
        self.client.session.request.return_value = _mock_response(200, {"workspace": {"name": "test_ws"}})
        created = self.client.ensure_workspace("test_ws")
        self.assertFalse(created)
        self.assertEqual(self.client.session.request.call_count, 1)

        # Missing -> GET 404 then POST 201
        self.client.session.request.reset_mock()
        self.client.session.request.side_effect = [
            _mock_response(404, text="Not found"),
            _mock_response(201, text=""),
        ]
        created = self.client.ensure_workspace("new_ws")
        self.assertTrue(created)
        self.assertEqual(self.client.session.request.call_count, 2)
        self.assertEqual(self.client.session.request.call_args_list[1].kwargs["method"], "POST")

    def test_auth_error_raises(self) -> None:
        self.client.session.request.return_value = _mock_response(401, text="Unauthorized")
        with self.assertRaises(GeoServerAuthError):
            self.client.test_connection()

    def test_api_error_415_raises(self) -> None:
        self.client.session.request.return_value = _mock_response(415, text="Unsupported Media Type")
        with self.assertRaises(GeoServerAPIError) as ctx:
            self.client.list_workspaces()
        self.assertEqual(ctx.exception.status_code, 415)

    def test_ensure_postgis_datastore_create_and_update(self) -> None:
        pg = PostGISConfig(name="bd", host="localhost", port=5432, database="bd_sante", username="postgres", password="pw")
        self.client.session.request.side_effect = [
            _mock_response(200, {"namespace": {"uri": "https://example.org/ws"}}),
            _mock_response(404),
            _mock_response(201),
        ]
        self.assertEqual(self.client.ensure_postgis_datastore("ws", "pg_bd", pg), "created")
        post_body = self.client.session.request.call_args_list[2].kwargs["json"]["dataStore"]
        ns_entry = next(e for e in post_body["connectionParameters"]["entry"] if e["@key"] == "namespace")
        self.assertEqual(ns_entry["$"], "https://example.org/ws")

        self.client.session.request.side_effect = [
            _mock_response(404),  # namespace fallback
            _mock_response(200, {"dataStore": {"name": "pg_bd"}}),
            _mock_response(200),
        ]
        self.assertEqual(self.client.ensure_postgis_datastore("ws", "pg_bd", pg), "updated")

    def test_coveragestore_exists(self) -> None:
        self.client.session.request.return_value = _mock_response(200, {"coverageStore": {"name": "ras"}})
        self.assertTrue(self.client.coveragestore_exists("ws", "ras"))
        self.client.session.request.return_value = _mock_response(404)
        self.assertFalse(self.client.coveragestore_exists("ws", "ras"))

    def test_publish_style_zip_and_truncate_gwc(self) -> None:
        self.client.session.request.side_effect = [
            _mock_response(404),  # style_exists -> False
            _mock_response(201),  # POST application/zip
        ]
        res = self.client.publish_style_zip("s_zip", b"PK\x03\x04zip", workspace="ws")
        self.assertEqual(res, "created")
        post_kw = self.client.session.request.call_args_list[1].kwargs
        self.assertEqual(post_kw["headers"]["Content-Type"], "application/zip")
        self.assertEqual(post_kw["params"], {"name": "s_zip"})

        self.client.session.request.reset_mock()
        self.client.session.request.side_effect = None
        self.client.session.request.return_value = _mock_response(200, text="OK")
        self.assertTrue(self.client.truncate_gwc_layer("ws", "communes"))
        gwc_kw = self.client.session.request.call_args.kwargs
        self.assertEqual(gwc_kw["headers"]["Content-Type"], "text/xml")
        self.assertIn("ws:communes", gwc_kw["data"].decode("utf-8"))

    def test_publish_postgis_table_separates_name_and_native_name(self) -> None:
        self.client.session.request.side_effect = [
            _mock_response(404),
            _mock_response(201),
        ]
        res = self.client.publish_postgis_table(
            workspace="ws",
            store_name="pg_bd",
            native_table="Ma Table Source",
            published_name="ma_table_source",
            srs="EPSG:32628",
        )
        self.assertEqual(res, "created")
        post_call = self.client.session.request.call_args_list[1]
        body = post_call.kwargs["json"]["featureType"]
        self.assertEqual(body["name"], "ma_table_source")
        self.assertEqual(body["nativeName"], "Ma Table Source")
        self.assertEqual(body["srs"], "EPSG:32628")

    def test_upload_geopackage_sets_octet_stream(self) -> None:
        with tempfile.NamedTemporaryFile(suffix=".gpkg", delete=False) as tmp:
            tmp.write(b"SQLite format 3\x00dummy")
            tmp_path = tmp.name
        try:
            self.client.session.request.return_value = _mock_response(201)
            self.client.upload_geopackage("ws", "gpkg_test", tmp_path)
            call_kw = self.client.session.request.call_args.kwargs
            self.assertEqual(call_kw["method"], "PUT")
            self.assertEqual(call_kw["headers"]["Content-Type"], "application/octet-stream")
            self.assertEqual(call_kw["params"], {"configure": "all", "update": "overwrite"})
        finally:
            os.remove(tmp_path)

    def test_publish_style_sld_11_and_10_with_raw_fallback(self) -> None:
        sld_11 = '<StyledLayerDescriptor version="1.1.0" xmlns:se="http://www.opengis.net/se"></StyledLayerDescriptor>'
        self.client.session.request.side_effect = [
            _mock_response(404),  # style_exists -> False
            _mock_response(400, text="Strict SLD validation failed"),  # POST strict fails
            _mock_response(201),  # POST raw=true succeeds
        ]
        res = self.client.publish_style("mon_style", sld_11, workspace="ws", sld_version="1.1.0")
        self.assertEqual(res, "created")
        post_raw = self.client.session.request.call_args_list[2].kwargs
        self.assertEqual(post_raw["method"], "POST")
        self.assertEqual(post_raw["headers"]["Content-Type"], "application/vnd.ogc.se+xml")
        self.assertEqual(post_raw["params"], {"name": "mon_style", "raw": "true"})

        sld_10 = '<StyledLayerDescriptor version="1.0.0"></StyledLayerDescriptor>'
        self.client.session.request.reset_mock()
        self.client.session.request.side_effect = [
            _mock_response(200),  # style_exists -> True
            _mock_response(200),  # PUT succeeds
        ]
        res2 = self.client.publish_style("mon_style", sld_10, workspace="ws", sld_version="1.0.0")
        self.assertEqual(res2, "updated")
        put_10 = self.client.session.request.call_args_list[1].kwargs
        self.assertEqual(put_10["headers"]["Content-Type"], "application/vnd.ogc.sld+xml")

    def test_get_featuretype_info_parses_attributes_and_bbox(self) -> None:
        self.client.session.request.return_value = _mock_response(
            200,
            {
                "featureType": {
                    "name": "localites",
                    "latLonBoundingBox": {"minx": -17.4, "maxx": -11.3, "miny": 12.3, "maxy": 16.6},
                    "attributes": {
                        "attribute": [
                            {"name": "qc_id", "binding": "java.lang.Integer"},
                            {"name": "nom", "binding": "java.lang.String"},
                        ]
                    },
                }
            },
        )
        info = self.client.get_featuretype_info("new_test", "localites")
        self.assertEqual(info["attributes"], ["qc_id", "nom"])
        self.assertEqual(info["bbox"], (-17.4, 12.3, -11.3, 16.6))

        self.client.session.request.return_value = _mock_response(404)
        self.assertEqual(self.client.get_featuretype_info("new_test", "absent"), {})

    def test_check_layer_renders_detects_service_exception(self) -> None:
        ok = MagicMock()
        ok.headers = {"Content-Type": "image/png"}
        ok.text = ""
        self.client.session.get.return_value = ok
        self.assertEqual(self.client.check_layer_renders("new_test", "hydrographie"), "")

        bad = MagicMock()
        bad.headers = {"Content-Type": "application/vnd.ogc.se_xml;charset=UTF-8"}
        bad.text = (
            '<?xml version="1.0"?><ServiceExceptionReport version="1.1.1"><ServiceException>\n'
            "  The requested Style can not be used with this layer.  The style specifies an "
            "attribute named &apos;NOM&apos;, not found in the &apos;new_test:localites&apos; layer\n"
            "</ServiceException></ServiceExceptionReport>"
        )
        self.client.session.get.return_value = bad
        msg = self.client.check_layer_renders("new_test", "localites")
        self.assertIn("attribute named 'NOM'", msg)
        self.assertNotIn("<", msg)

        self.client.session.get.side_effect = RuntimeError("offline")
        self.assertEqual(self.client.check_layer_renders("new_test", "localites"), "")

    def test_ensure_layer_group(self) -> None:
        self.client.session.request.side_effect = [
            _mock_response(404),
            _mock_response(201),
        ]
        res = self.client.ensure_layer_group("ws", "grp", ["fond", "points"])
        self.assertEqual(res, "created")
        body = self.client.session.request.call_args_list[1].kwargs["json"]["layerGroup"]
        self.assertEqual(
            [p["name"] for p in body["publishables"]["published"]],
            ["ws:fond", "ws:points"],
        )


if __name__ == "__main__":
    unittest.main()
