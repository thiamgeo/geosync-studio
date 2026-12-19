"""Unit tests for geosync_core.geonode_client (API v2)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.geonode_client import GeoNodeClient
from geosync_core.models import GeoNodeConfig


class _FakeGNResponse:
    def __init__(self, status_code: int, payload: dict) -> None:
        self.status_code = status_code
        self._payload = payload
        self.content = json.dumps(payload).encode("utf-8")
        self.text = json.dumps(payload)

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> dict:
        return self._payload


class _FakeGNSession:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def get(self, url: str, **kwargs):
        self.calls.append(("GET", url, kwargs))
        if url.endswith("/api/v2/datasets/"):
            return _FakeGNResponse(200, {"total": 4, "datasets": [{"pk": 10, "title": "Communes"}]})
        if "/api/v2/executionrequest/" in url:
            return _FakeGNResponse(200, {"request": {"status": "finished"}})
        if url.endswith("/api/v2/datasets/10/"):
            return _FakeGNResponse(
                200,
                {
                    "dataset": {
                        "alternate": "geonode:communes",
                        "attribute_set": [{"attribute": "fid"}, {"attribute": "nom"}],
                    }
                },
            )
        return _FakeGNResponse(404, {"detail": "not found"})

    def post(self, url: str, **kwargs):
        self.calls.append(("POST", url, kwargs))
        if url.endswith("/api/v2/uploads/upload/"):
            return _FakeGNResponse(
                201,
                {
                    "execution_id": "exec_77",
                    "url": "/catalogue/#/dataset/10",
                },
            )
        return _FakeGNResponse(404, {"detail": "not found"})

    def patch(self, url: str, **kwargs):
        self.calls.append(("PATCH", url, kwargs))
        return _FakeGNResponse(200, {"dataset": {"pk": 10, "title": "Updated"}})


class TestGeoNodeClient(unittest.TestCase):
    def test_connection_upload_with_sld_poll_and_metadata_patch(self) -> None:
        session = _FakeGNSession()
        cfg = GeoNodeConfig(url="https://geonode.example.org/api/v2/", api_token="gn_bearer_123")
        client = GeoNodeClient(cfg, session=session)

        ok, msg = client.test_connection()
        self.assertTrue(ok)
        self.assertIn("4", msg)
        datasets = client.list_datasets()
        self.assertEqual(len(datasets), 1)

        with tempfile.TemporaryDirectory() as tmp_dir:
            gpkg = Path(tmp_dir) / "communes.gpkg"
            gpkg.write_bytes(b"SQLite format 3\x00")
            res = client.upload_dataset(
                file_path=gpkg,
                title="Communes Senegal",
                sld_xml="<StyledLayerDescriptor/>",
                abstract="Limites administratives",
                poll_timeout_s=2.0,
            )
            self.assertEqual(res.status, "processed")
            self.assertEqual(res.execution_id, "exec_77")
            self.assertEqual(res.dataset_url, "https://geonode.example.org/catalogue/#/dataset/10")

            # Ensure Bearer header was sent and 2-step SLD upload ran for GeoPackage
            post_calls = [c for c in session.calls if c[0] == "POST"]
            self.assertGreaterEqual(len(post_calls), 2)
            self.assertEqual(post_calls[0][2]["headers"]["Authorization"], "Bearer gn_bearer_123")
            gpkg_sld_tuple = next(f for f in post_calls[0][2]["files"] if f[0] == "sld_file")
            self.assertEqual(gpkg_sld_tuple[1][2], "application/xml")
            style_call = post_calls[1][2]
            self.assertEqual(style_call["data"]["action"], "resource_style_upload")
            self.assertEqual(style_call["data"]["resource_pk"], "10")
            style_fields = {f[0]: f[1] for f in style_call["files"]}
            self.assertIn("base_file", style_fields)
            self.assertIn("sld_file", style_fields)
            self.assertEqual(style_fields["base_file"][2], "application/xml")
            self.assertEqual(style_fields["sld_file"][2], "application/xml")
            self.assertIn("style SLD appliqué", res.message)

        patched = client.update_dataset_metadata(10, title="Updated", keywords=["sig", "senegal"])
        self.assertEqual(patched["dataset"]["title"], "Updated")


if __name__ == "__main__":
    unittest.main()
