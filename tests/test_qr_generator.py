"""Unit tests for pure-Python ISO 18004 QR Code SVG generator."""

from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.qr_generator import (
    encode_qr_matrix,
    qr_to_data_uri,
    qr_to_svg,
    qr_to_svg_bytes,
)


class TestQRGenerator(unittest.TestCase):
    def test_encode_matrix_finder_and_dark_module_invariants(self) -> None:
        matrix = encode_qr_matrix("https://carte.pages.dev/")
        n = len(matrix)
        self.assertGreaterEqual(n, 21)
        self.assertTrue(all(len(row) == n for row in matrix))

        # Top-left, top-right, bottom-left 7x7 finder outer borders must be dark
        for r in range(7):
            self.assertTrue(matrix[r][0])
            self.assertTrue(matrix[r][6])
            self.assertTrue(matrix[r][n - 7])
            self.assertTrue(matrix[r][n - 1])
            self.assertTrue(matrix[n - 7 + r][0])
            self.assertTrue(matrix[n - 7 + r][6])

        # Center 3x3 of top-left finder must be dark
        for r in range(2, 5):
            for c in range(2, 5):
                self.assertTrue(matrix[r][c])

    def test_long_url_triggers_version_7_plus_version_info(self) -> None:
        long_url = "https://geosync-studio-atlas-senegal.pages.dev/?" + ("q=12345&" * 24)
        matrix = encode_qr_matrix(long_url)
        n = len(matrix)
        version = (n - 17) // 4
        self.assertGreaterEqual(version, 7)
        self.assertLessEqual(version, 10)

    def test_svg_xml_well_formed_and_data_uri(self) -> None:
        svg = qr_to_svg("http://192.168.1.25:8765/", module_size=4, quiet_zone=2)
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))
        svg_bytes = qr_to_svg_bytes("https://demo.pages.dev")
        self.assertIn(b"<svg", svg_bytes)

        uri = qr_to_data_uri("https://demo.pages.dev")
        self.assertTrue(uri.startswith("data:image/svg+xml;base64,"))

    def test_empty_or_overlong_input_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            encode_qr_matrix("")
        with self.assertRaises(ValueError):
            encode_qr_matrix("a" * 300)


if __name__ == "__main__":
    unittest.main()
