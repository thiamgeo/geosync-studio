"""Unit tests for geosync_core.postgis_inspector and Windows French error decoding."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.exceptions import decode_pg_error
from geosync_core.postgis_inspector import sanitize_identifier, validate_pg_name


class FakePgError(Exception):
    def __init__(self, pgerror=None, *args):
        self.pgerror = pgerror
        super().__init__(*args)


class TestPostGISInspector(unittest.TestCase):
    def test_decode_pg_error_cp1252_french(self) -> None:
        msg = "FATAL:  la base de données « inexistante » n'existe pas"
        err = FakePgError(pgerror=msg.encode("cp1252"))
        decoded = decode_pg_error(err)
        self.assertIn("données", decoded)
        self.assertIn("inexistante", decoded)

    def test_decode_pg_error_utf8_bytes_in_args(self) -> None:
        msg = "ERREUR:  la relation « ma_table » existe déjà"
        err = FakePgError(None, msg.encode("utf-8"))
        decoded = decode_pg_error(err)
        self.assertEqual(decoded, msg)

    def test_sanitize_identifier(self) -> None:
        self.assertEqual(sanitize_identifier("Zone Test Échantillon"), "zone_test_echantillon")
        self.assertEqual(sanitize_identifier("123 Routes Sénégal"), "l_123_routes_senegal")
        self.assertEqual(sanitize_identifier("   "), "layer")
        self.assertEqual(sanitize_identifier("commune_dakar1"), "commune_dakar1")

    def test_validate_pg_name(self) -> None:
        self.assertEqual(validate_pg_name("bd_sante_senegal"), [])
        probs = validate_pg_name("TP SERV CARTO")
        self.assertTrue(any("espaces" in p for p in probs))
        probs_acc = validate_pg_name("données_été")
        self.assertTrue(any("accentués" in p for p in probs_acc))


if __name__ == "__main__":
    unittest.main()
