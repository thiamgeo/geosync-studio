"""Unit tests for secret-free team profile (.geosync.json) I/O."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.profile_io import (
    PROFILE_SCHEMA_VERSION,
    export_profile,
    import_profile,
    sanitize_profile_dict,
)


class TestProfileIO(unittest.TestCase):
    def test_sanitize_profile_dict_strips_all_secrets_recursively(self) -> None:
        raw = {
            "geoserver": {
                "url": "https://sig.example.org/geoserver",
                "username": "admin",
                "password": "super_secret_password",
                "authcfg_id": "auth123",
            },
            "postgis": {
                "database": "bd_tp",
                "pg_password": "pg_secret",
            },
            "cloudflare": {
                "project_name": "carte-tp",
                "api_token": "cf_tok_123",
                "custom_token": "xyz",
            },
            "nested": [{"secret": "abc", "workspace": "ws_demo"}],
        }
        cleaned = sanitize_profile_dict(raw)
        self.assertNotIn("password", cleaned["geoserver"])
        self.assertNotIn("authcfg_id", cleaned["geoserver"])
        self.assertNotIn("pg_password", cleaned["postgis"])
        self.assertNotIn("api_token", cleaned["cloudflare"])
        self.assertNotIn("custom_token", cleaned["cloudflare"])
        self.assertEqual(cleaned["nested"][0], {"workspace": "ws_demo"})

    def test_export_and_import_round_trip_without_leaking_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            profile_path = Path(tmp_dir) / "tp_carto.geosync.json"
            payload = {
                "geoserver": {
                    "url": "https://geo.univ.sn/geoserver",
                    "workspace": "tp_master",
                    "password": "DO_NOT_SAVE_ME",
                },
                "webgis": {"title": "TP Cartographie", "basemap": "osm"},
            }
            export_profile(profile_path, payload)
            raw_text = profile_path.read_text(encoding="utf-8")
            self.assertNotIn("DO_NOT_SAVE_ME", raw_text)

            loaded = import_profile(profile_path)
            self.assertEqual(loaded["schema_version"], PROFILE_SCHEMA_VERSION)
            self.assertEqual(loaded["geoserver"]["workspace"], "tp_master")
            self.assertEqual(loaded["webgis"]["title"], "TP Cartographie")

            # Invalid schema or bad JSON should raise
            bad_path = Path(tmp_dir) / "bad.geosync.json"
            bad_path.write_text(json.dumps({"schema_version": 0}), encoding="utf-8")
            with self.assertRaises(ValueError):
                import_profile(bad_path)


if __name__ == "__main__":
    unittest.main()
