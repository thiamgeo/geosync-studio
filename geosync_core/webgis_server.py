"""Local WebGIS HTTP server with CORS-safe GeoServer proxy, SSE live reload, and optional cloudflared tunnel."""

from __future__ import annotations

import json
import logging
import mimetypes
import queue
import re
import shutil
import socket
import subprocess  # nosec B404
import threading
import time

_logger = logging.getLogger(__name__)
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit

import requests

from .models import GeoServerConfig

_HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-encoding",
    "content-length",
}

_CACHE_HEADERS = {
    "cache-control",
    "etag",
    "expires",
    "last-modified",
    "pragma",
}


def get_lan_ip() -> str:
    """Detect the primary LAN IPv4 address (with offline Wi-Fi fallback)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(0.5)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith(("127.", "169.254.")):
            return ip
    except OSError as exc:
        _logger.debug("UDP probe for LAN IP failed: %s", exc)
    finally:
        try:
            sock.close()
        except OSError as exc:
            _logger.debug("UDP probe socket close note: %s", exc)

    # Offline LAN fallback: scan local IPv4 addresses bound to hostname
    candidates: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0] or "").strip()
            if ip and not ip.startswith(("127.", "169.254.")):
                candidates.append(ip)
    except OSError as exc:
        _logger.debug("Hostname IPv4 lookup failed: %s", exc)

    def _lan_priority(addr: str) -> tuple[int, str]:
        if addr.startswith("192.168."):
            return (0, addr)
        if addr.startswith("10."):
            return (1, addr)
        parts = addr.split(".")
        if len(parts) == 4 and parts[0] == "172" and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return (2, addr)
        return (3, addr)

    if candidates:
        candidates.sort(key=_lan_priority)
        return candidates[0]
    return "127.0.0.1"


class WebGISServer:
    """Lightweight threaded HTTP server for local/LAN WebGIS preview, WMS proxy, and SSE sync."""

    def __init__(
        self,
        dist_dir: str | Path,
        host: str = "",
        port: int = 8765,
        geoserver_config: GeoServerConfig | None = None,
    ) -> None:
        self.dist_dir = Path(dist_dir).resolve()
        self.host = host
        self._requested_port = int(port)
        self._bound_port = int(port)
        self._geoserver_config = geoserver_config
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._sse_clients: list[queue.Queue[str]] = []
        self._proxy_session = requests.Session()

    @property
    def port(self) -> int:
        return self._bound_port

    @property
    def is_running(self) -> bool:
        return self._httpd is not None and not self._stop_event.is_set()

    @property
    def local_url(self) -> str:
        suffix = "" if self._bound_port == 80 else f":{self._bound_port}"
        return f"http://127.0.0.1{suffix}/"

    @property
    def lan_url(self) -> str:
        suffix = "" if self._bound_port == 80 else f":{self._bound_port}"
        return f"http://{get_lan_ip()}{suffix}/"

    def update_geoserver_config(self, gs_config: GeoServerConfig | None) -> None:
        with self._lock:
            self._geoserver_config = gs_config

    def _get_geoserver_config(self) -> GeoServerConfig | None:
        with self._lock:
            return self._geoserver_config

    def register_sse_client(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=32)
        with self._lock:
            self._sse_clients.append(q)
        return q

    def unregister_sse_client(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self._sse_clients:
                self._sse_clients.remove(q)

    def broadcast_sync(
        self,
        sync_version: int,
        updated_layers: list[str] | None = None,
        reload_required: bool = False,
    ) -> int:
        """Broadcast an SSE sync event to all open WebGIS tabs and return notified count."""
        payload = json.dumps(
            {
                "sync_version": int(sync_version),
                "updated_layers": list(updated_layers or []),
                "reload_required": bool(reload_required),
                "timestamp": time.time(),
            },
            ensure_ascii=False,
        )
        msg = f"event: sync\ndata: {payload}\n\n"
        notified = 0
        with self._lock:
            for q in list(self._sse_clients):
                try:
                    q.put_nowait(msg)
                    notified += 1
                except queue.Full:
                    pass
        return notified

    def start(self) -> str:
        """Start the background HTTP server and return its LAN URL."""
        if self.is_running:
            return self.lan_url

        if not self.dist_dir.is_dir():
            raise FileNotFoundError(f"Dossier WebGIS introuvable : {self.dist_dir}")

        self._stop_event.clear()
        httpd = self._bind_http_server()
        self._httpd = httpd
        self._bound_port = int(httpd.server_address[1])

        self._thread = threading.Thread(
            target=httpd.serve_forever,
            name="GeoSyncWebGISServer",
            daemon=True,
        )
        self._thread.start()
        return self.lan_url

    def stop(self) -> None:
        """Stop the HTTP server and wake all SSE handlers cleanly."""
        self._stop_event.set()
        with self._lock:
            for q in list(self._sse_clients):
                try:
                    q.put_nowait("")
                except queue.Full:
                    pass
            self._sse_clients.clear()

        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception as exc:
                _logger.debug("HTTP server shutdown note: %s", exc)
            try:
                httpd.server_close()
            except Exception as exc:
                _logger.debug("HTTP server close note: %s", exc)

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        self._thread = None

        try:
            self._proxy_session.close()
        except Exception as exc:
            _logger.debug("Proxy session close note: %s", exc)
        self._proxy_session = requests.Session()

    def _bind_http_server(self) -> ThreadingHTTPServer:
        handler_cls = self._make_handler_class()
        candidates = (
            [0]
            if self._requested_port <= 0
            else list(range(self._requested_port, self._requested_port + 10)) + [0]
        )
        last_exc: OSError | None = None
        for port in candidates:
            try:
                server = _ReusableThreadingHTTPServer((self.host, port), handler_cls)
                return server
            except OSError as exc:
                last_exc = exc
        raise RuntimeError(f"Impossible de démarrer le serveur WebGIS : {last_exc}")

    def _make_handler_class(self):
        owner = self

        class _WebGISRequestHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 15

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

            def _send_cors_headers(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
                self.send_header("Access-Control-Allow-Private-Network", "true")

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(HTTPStatus.NO_CONTENT)
                self._send_cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_HEAD(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                self._serve_static(parsed.path, send_body=False)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                path = parsed.path
                if path == "/events":
                    self._handle_sse()
                    return
                if path == "/geoserver" or path.startswith("/geoserver/"):
                    self._handle_geoserver_proxy("GET", parsed)
                    return
                self._serve_static(path, send_body=True)

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlsplit(self.path)
                if parsed.path == "/geoserver" or parsed.path.startswith("/geoserver/"):
                    self._handle_geoserver_proxy("POST", parsed)
                    return
                self.send_error(HTTPStatus.NOT_FOUND, "Endpoint not found")

            def _serve_static(self, raw_path: str, send_body: bool = True) -> None:
                rel = unquote(raw_path).lstrip("/")
                if not rel or raw_path.endswith("/"):
                    rel = "index.html"

                target = (owner.dist_dir / rel).resolve()
                try:
                    target.relative_to(owner.dist_dir)
                except ValueError:
                    self.send_error(HTTPStatus.FORBIDDEN, "Access denied")
                    return

                if target.is_dir():
                    target = (target / "index.html").resolve()
                if not target.is_file():
                    if rel == "favicon.ico":
                        self.send_response(HTTPStatus.NO_CONTENT)
                        self._send_cors_headers()
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_error(HTTPStatus.NOT_FOUND, "File not found")
                    return

                ctype, _ = mimetypes.guess_type(str(target))
                ext = target.suffix.lower()
                if ext == ".gz":
                    ctype = "application/octet-stream"
                elif ext == ".geojson":
                    ctype = "application/geo+json; charset=utf-8"
                elif ext == ".js":
                    ctype = "application/javascript; charset=utf-8"
                elif ext == ".css":
                    ctype = "text/css; charset=utf-8"
                elif ext == ".json":
                    ctype = "application/json; charset=utf-8"
                elif ext in (".html", ".htm"):
                    ctype = "text/html; charset=utf-8"
                elif not ctype:
                    ctype = "application/octet-stream"

                data = target.read_bytes()
                self.send_response(HTTPStatus.OK)
                self._send_cors_headers()
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                if target.name in ("index.html", "config.json", "config.js") or ext in (".geojson", ".gz", ".js", ".css"):
                    self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.end_headers()
                if send_body:
                    try:
                        self.wfile.write(data)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass

            def _handle_sse(self) -> None:
                self.close_connection = True
                self.send_response(HTTPStatus.OK)
                self._send_cors_headers()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()

                client_q = owner.register_sse_client()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while not owner._stop_event.is_set():
                        try:
                            msg = client_q.get(timeout=1.0)
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            continue
                        if not msg or owner._stop_event.is_set():
                            break
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    owner.unregister_sse_client(client_q)

            def _handle_geoserver_proxy(self, method: str, parsed) -> None:
                gs_cfg = owner._get_geoserver_config()
                if gs_cfg is None or not gs_cfg.normalized_url():
                    body = b"GeoServer not configured for proxy"
                    self.send_response(HTTPStatus.BAD_GATEWAY)
                    self._send_cors_headers()
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                suffix = parsed.path[len("/geoserver") :]
                target_url = gs_cfg.normalized_url() + suffix
                if parsed.query:
                    target_url += f"?{parsed.query}"

                req_body = None
                if method == "POST":
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    if length > 0:
                        req_body = self.rfile.read(length)

                fwd_headers = {}
                if self.headers.get("Content-Type"):
                    fwd_headers["Content-Type"] = self.headers["Content-Type"]
                if self.headers.get("Accept"):
                    fwd_headers["Accept"] = self.headers["Accept"]

                auth = (gs_cfg.username, gs_cfg.password) if gs_cfg.username else None
                try:
                    resp = owner._proxy_session.request(
                        method=method,
                        url=target_url,
                        data=req_body,
                        headers=fwd_headers,
                        auth=auth,
                        timeout=30,
                    )
                    content = resp.content
                    self.send_response(resp.status_code)
                    self._send_cors_headers()
                    for k, v in resp.headers.items():
                        kl = k.lower()
                        if kl in _HOP_BY_HOP_HEADERS or kl in _CACHE_HEADERS or kl.startswith("access-control-"):
                            continue
                        self.send_header(k, v)
                    self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                    self.send_header("Content-Length", str(len(content)))
                    self.end_headers()
                    self.wfile.write(content)
                except Exception as exc:
                    err = f"Proxy GeoServer error: {exc}".encode("utf-8")
                    self.send_response(HTTPStatus.BAD_GATEWAY)
                    self._send_cors_headers()
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)

        return _WebGISRequestHandler


class _ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64


class CloudflaredTunnel:
    """Optional one-click HTTPS quick tunnel using cloudflared CLI when installed."""

    _URL_RE = re.compile(r"(https://[a-zA-Z0-9.-]+\.trycloudflare\.com)")

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._public_url: str = ""
        self._reader_thread: threading.Thread | None = None

    @staticmethod
    def is_available() -> bool:
        return bool(shutil.which("cloudflared"))

    @property
    def public_url(self) -> str:
        return self._public_url

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(
        self,
        local_url: str,
        timeout_s: float = 15.0,
        on_url: Callable[[str], None] | None = None,
    ) -> str:
        """Start cloudflared quick tunnel and wait briefly for the public trycloudflare.com URL."""
        exe = shutil.which("cloudflared")
        if not exe:
            raise FileNotFoundError(
                "L'outil 'cloudflared' n'est pas installé sur ce PC. "
                "Utilisez Cloudflare Pages (24h/24) ou l'URL réseau local (LAN)."
            )
        self.stop()
        self._public_url = ""
        url_ready = threading.Event()

        if not str(local_url or "").startswith(("http://127.0.0.1:", "http://localhost:")):
            raise ValueError("URL locale invalide pour le tunnel cloudflared.")
        self._proc = subprocess.Popen(  # nosec B603
            [exe, "tunnel", "--no-autoupdate", "--url", local_url],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            shell=False,
        )

        def _watch_output() -> None:
            if self._proc is None or self._proc.stdout is None:
                return
            for line in self._proc.stdout:
                m = self._URL_RE.search(line)
                if m:
                    self._public_url = m.group(1)
                    url_ready.set()
                    if on_url:
                        on_url(self._public_url)

        self._reader_thread = threading.Thread(
            target=_watch_output,
            name="GeoSyncCloudflaredWatcher",
            daemon=True,
        )
        self._reader_thread.start()

        if not url_ready.wait(timeout=timeout_s):
            if not self.is_running:
                self.stop()
                raise RuntimeError("Le tunnel cloudflared s'est fermé avant de fournir une URL.")
        return self._public_url

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        self._public_url = ""
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception as exc:
                    _logger.debug("Unable to kill cloudflared process: %s", exc)
