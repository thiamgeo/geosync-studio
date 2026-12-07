"""Unit tests for geosync_core.cloudflare_deployer (pure-Python BLAKE3 + Direct Upload)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.cloudflare_deployer import (
    CloudflarePagesDeployer,
    _blake3_hash_numpy,
    _blake3_hash_py,
    blake3_hash,
    compute_cf_asset_hash,
    sanitize_project_name,
)


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> dict:
        return self._payload


class _FakeCFSession:
    def __init__(self) -> None:
        self.requests_log: list[tuple[str, str, dict]] = []

    def get(self, url: str, **kwargs):
        self.requests_log.append(("GET", url, kwargs))
        if url.endswith("/user/tokens/verify"):
            return _FakeResponse(200, {"success": True, "result": {"status": "active"}})
        if url.endswith("/accounts"):
            return _FakeResponse(200, {"success": True, "result": [{"id": "acc_123", "name": "Demo Account"}]})
        if "/pages/projects/" in url and url.endswith("/upload-token"):
            return _FakeResponse(200, {"success": True, "result": {"jwt": "jwt_tok_abc"}})
        if url.endswith("/pages/projects"):
            return _FakeResponse(200, {"success": True, "result": []})
        if "/pages/projects/" in url:
            return _FakeResponse(404, {"success": False, "errors": [{"message": "not found"}]})
        return _FakeResponse(404, {"success": False, "errors": []})

    def post(self, url: str, **kwargs):
        self.requests_log.append(("POST", url, kwargs))
        if url.endswith("/pages/projects"):
            name = kwargs["json"]["name"]
            return _FakeResponse(200, {"success": True, "result": {"name": name, "subdomain": f"{name}.pages.dev"}})
        if url.endswith("/pages/assets/check-missing"):
            hashes = kwargs["json"]["hashes"]
            return _FakeResponse(200, {"success": True, "result": hashes})
        if url.endswith("/pages/assets/upload"):
            return _FakeResponse(200, {"success": True, "result": True})
        if url.endswith("/pages/assets/upsert-hashes"):
            return _FakeResponse(200, {"success": True, "result": True})
        if url.endswith("/deployments"):
            # Verify multipart form-data format with files={"manifest": (None, json_str)}
            assert "files" in kwargs and "manifest" in kwargs["files"]
            assert "data" not in kwargs or kwargs["data"] is None
            return _FakeResponse(
                200,
                {
                    "success": True,
                    "result": {"id": "dep_999", "url": "https://abc123.carte-demo.pages.dev"},
                },
            )
        return _FakeResponse(404, {"success": False, "errors": []})


class TestCloudflareDeployer(unittest.TestCase):
    def test_pure_python_blake3_official_vectors(self) -> None:
        # Empty input
        self.assertEqual(
            blake3_hash(b"").hex(),
            "af1349b9f5f9a1a6a0404dea36dcc9499bcb25c9adc112b7cc9a93cae41f3262",
        )
        # 3-byte input
        self.assertEqual(
            blake3_hash(b"\x00\x01\x02").hex(),
            "e1be4d7a8ab5560aa4199eea339849ba8e293d55ca0a81006726d184519e647f",
        )
        # Multi-chunk boundary (1025 bytes of i % 251)
        payload_1025 = bytes(i % 251 for i in range(1025))
        self.assertEqual(
            blake3_hash(payload_1025).hex(),
            "d00278ae47eb27b34faecf67b4fe263f82d5412916c1ffd97c8cb7fb814b8444",
        )

    def test_cf_asset_hash_and_project_slug(self) -> None:
        h = compute_cf_asset_hash(b"<h1>hello</h1>", "html")
        self.assertEqual(len(h), 32)
        self.assertEqual(sanitize_project_name("Mon Projet_SIG 2026!"), "mon-projet-sig-2026")
        self.assertEqual(sanitize_project_name("a"), "geosync-carte")

    def test_credentials_with_explicit_account_id_when_accounts_list_empty(self) -> None:
        session = _FakeCFSession()
        orig_get = session.get

        def _empty_accounts_get(url: str, **kwargs):
            if url.endswith("/accounts"):
                return _FakeResponse(200, {"success": True, "result": []})
            return orig_get(url, **kwargs)

        session.get = _empty_accounts_get  # type: ignore[method-assign]

        # Without account_id, prompt clearly to paste Account ID or add Account Settings: Read
        d_no_id = CloudflarePagesDeployer(api_token="tok_secret", account_id="", session=session)
        ok_no, msg_no, acc_no = d_no_id.test_credentials()
        self.assertFalse(ok_no)
        self.assertEqual(acc_no, "")
        self.assertIn("Account ID", msg_no)

        # With explicit account_id, test_credentials passes without needing /accounts
        d_with_id = CloudflarePagesDeployer(
            api_token="tok_secret",
            account_id="0123456789abcdef0123456789abcdef",
            session=session,
        )
        ok_yes, msg_yes, acc_yes = d_with_id.test_credentials()
        self.assertTrue(ok_yes)
        self.assertEqual(acc_yes, "0123456789abcdef0123456789abcdef")
        self.assertIn("Connecté", msg_yes)

    def test_full_direct_upload_workflow_with_mocked_api(self) -> None:
        session = _FakeCFSession()
        deployer = CloudflarePagesDeployer(api_token="tok_secret", account_id="", session=session)
        ok, msg, acc_id = deployer.test_credentials()
        self.assertTrue(ok)
        self.assertEqual(acc_id, "acc_123")
        self.assertIn("Demo Account", msg)

        with tempfile.TemporaryDirectory() as tmp_dir:
            dist = Path(tmp_dir)
            (dist / "index.html").write_text("<html><body>Map</body></html>", encoding="utf-8")
            (dist / "data").mkdir()
            (dist / "data" / "pts.geojson").write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")

            res = deployer.deploy_directory("Carte Demo 01", dist)
            self.assertEqual(res.project_name, "carte-demo-01")
            self.assertEqual(res.production_url, "https://carte-demo-01.pages.dev")
            self.assertEqual(res.files_total, 2)
            self.assertEqual(res.files_uploaded, 2)
            self.assertEqual(res.deployment_id, "dep_999")

    def test_numpy_blake3_matches_pure_python_and_hash_cache_reuses(self) -> None:
        for size in (4096, 5000, 10000, 131072):
            payload = bytes((i * 7) % 251 for i in range(size))
            self.assertEqual(_blake3_hash_numpy(payload), _blake3_hash_py(payload))
            self.assertEqual(blake3_hash(payload), _blake3_hash_py(payload))

        session = _FakeCFSession()
        deployer = CloudflarePagesDeployer(api_token="tok_secret", account_id="acc_123", session=session)
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            dist = tmp / "dist"
            dist.mkdir()
            (dist / "index.html").write_text("<html><body>Map</body></html>", encoding="utf-8")
            (dist / "big.txt").write_bytes(b"z" * 8192)
            cache_file = tmp / ".cf_hashes.json"

            res1 = deployer.deploy_directory("Carte Cache", dist, hash_cache_path=cache_file)
            self.assertTrue(cache_file.is_file())
            self.assertEqual(res1.files_total, 2)

            # Second deploy with untouched files must reuse cached hashes cleanly without re-hashing
            from unittest.mock import patch

            with patch("geosync_core.cloudflare_deployer.compute_cf_asset_hash", side_effect=AssertionError("should use cache")):
                res2 = deployer.deploy_directory("Carte Cache", dist, hash_cache_path=cache_file)
            self.assertEqual(res2.files_total, 2)


if __name__ == "__main__":
    unittest.main()
