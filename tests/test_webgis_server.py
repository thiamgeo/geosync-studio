"""Unit tests for geosync_core.webgis_server (static, CORS WMS proxy, SSE broadcast)."""

from __future__ import annotations

import gzip
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import requests

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from geosync_core.models import GeoServerConfig
from geosync_core.webgis_server import WebGISServer


class _StubGeoServerHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        if "GetCapabilities" in self.path:
            body = b"<WMS_Capabilities><Service><Name>WMS</Name></Service></WMS_Capabilities>"
            self.send_response(200)
            self.send_header("Content-Type", "application/xml")
            self.send_header("Cache-Control", "max-age=3600")
            self.send_header("ETag", '"stale-tag"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404, "Not found")


class TestWebGISServer(unittest.TestCase):
    def test_static_serving_proxy_and_sse_broadcast(self) -> None:
        stub_httpd = HTTPServer(("127.0.0.1", 0), _StubGeoServerHandler)
        stub_port = stub_httpd.server_address[1]
        stub_thread = threading.Thread(target=stub_httpd.serve_forever, daemon=True)
        stub_thread.start()

        with tempfile.TemporaryDirectory() as tmp_dir:
            dist = Path(tmp_dir)
            (dist / "index.html").write_text("<h1>GeoSync WebGIS</h1>", encoding="utf-8")
            (dist / "data").mkdir()
            (dist / "data" / "layer.geojson").write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")

            gs_cfg = GeoServerConfig(
                url=f"http://127.0.0.1:{stub_port}/geoserver",
                username="admin",
                password="geoserver",
                workspace="ws_test",
            )
            server = WebGISServer(dist_dir=dist, host="127.0.0.1", port=0, geoserver_config=gs_cfg)
            try:
                server.start()
                base = server.local_url.rstrip("/")

                # 1. Static HTML, HEAD, favicon, private-network header & path traversal protection
                r_idx = requests.get(f"{base}/", timeout=5)
                self.assertEqual(r_idx.status_code, 200)
                self.assertIn("GeoSync WebGIS", r_idx.text)
                self.assertEqual(r_idx.headers.get("Access-Control-Allow-Private-Network"), "true")

                r_head = requests.head(f"{base}/", timeout=5)
                self.assertEqual(r_head.status_code, 200)
                self.assertEqual(r_head.text, "")
                self.assertEqual(r_head.headers.get("Access-Control-Allow-Private-Network"), "true")

                r_fav = requests.get(f"{base}/favicon.ico", timeout=5)
                self.assertEqual(r_fav.status_code, 204)

                self.assertGreaterEqual(server._httpd.request_queue_size, 64)

                (dist / "style.css").write_text("body { margin: 0; }", encoding="utf-8")
                r_css = requests.get(f"{base}/style.css", timeout=5)
                self.assertEqual(r_css.status_code, 200)
                self.assertIn("no-cache", r_css.headers.get("Cache-Control", ""))

                r_gj = requests.get(f"{base}/data/layer.geojson", timeout=5)
                self.assertEqual(r_gj.status_code, 200)
                self.assertIn("geo+json", r_gj.headers.get("Content-Type", ""))

                gz_payload = gzip.compress(b'{"type":"FeatureCollection","features":[]}')
                (dist / "data" / "layer.geojson.gz").write_bytes(gz_payload)
                r_gz = requests.get(f"{base}/data/layer.geojson.gz", timeout=5)
                self.assertEqual(r_gz.status_code, 200)
                self.assertEqual(r_gz.headers.get("Content-Type"), "application/octet-stream")
                self.assertIsNone(r_gz.headers.get("Content-Encoding"))
                self.assertEqual(r_gz.content, gz_payload)

                r_trav = requests.get(f"{base}/../secret.txt", timeout=5)
                self.assertIn(r_trav.status_code, (403, 404))

                # 2. CORS-safe GeoServer WMS Proxy + strict no-cache (strips upstream ETag/Cache-Control)
                r_wms = requests.get(f"{base}/geoserver/ws_test/wms?request=GetCapabilities", timeout=5)
                self.assertEqual(r_wms.status_code, 200)
                self.assertEqual(r_wms.headers.get("Access-Control-Allow-Origin"), "*")
                self.assertIn("no-cache", r_wms.headers.get("Cache-Control", ""))
                self.assertIsNone(r_wms.headers.get("ETag"))
                self.assertIn("WMS_Capabilities", r_wms.text)

                # 3. SSE live sync event reception
                received_lines: list[str] = []
                sse_ready = threading.Event()

                def _listen_sse() -> None:
                    with requests.get(f"{base}/events", stream=True, timeout=5) as resp:
                        for raw in resp.iter_lines(chunk_size=1, decode_unicode=True):
                            if raw is None:
                                continue
                            received_lines.append(raw)
                            if raw.startswith(": connected"):
                                sse_ready.set()
                            if raw.startswith("data:"):
                                break

                t = threading.Thread(target=_listen_sse, daemon=True)
                t.start()
                self.assertTrue(sse_ready.wait(timeout=3.0))
                notified = server.broadcast_sync(42, ["routes", "ecoles"], reload_required=True)
                self.assertGreaterEqual(notified, 1)
                t.join(timeout=3.0)

                data_line = next((ln for ln in received_lines if ln.startswith("data:")), "")
                self.assertTrue(data_line)
                payload = json.loads(data_line[len("data:") :].strip())
                self.assertEqual(payload["sync_version"], 42)
                self.assertEqual(payload["updated_layers"], ["routes", "ecoles"])
                self.assertTrue(payload["reload_required"])
            finally:
                server.stop()
                stub_httpd.shutdown()
                stub_httpd.server_close()

    def test_get_lan_ip_prefers_private_wifi_ipv4_without_internet(self) -> None:
        from unittest.mock import MagicMock, patch
        from geosync_core.webgis_server import get_lan_ip

        mock_sock = MagicMock()
        mock_sock.connect.side_effect = OSError("No route to host")
        fake_addrs = [
            (2, 1, 6, "", ("127.0.0.1", 0)),
            (2, 1, 6, "", ("169.254.10.2", 0)),
            (2, 1, 6, "", ("10.0.0.5", 0)),
            (2, 1, 6, "", ("192.168.1.42", 0)),
        ]
        with (
            patch("geosync_core.webgis_server.socket.socket", return_value=mock_sock),
            patch("geosync_core.webgis_server.socket.getaddrinfo", return_value=fake_addrs),
        ):
            ip = get_lan_ip()
        self.assertEqual(ip, "192.168.1.42")


if __name__ == "__main__":
    unittest.main()
