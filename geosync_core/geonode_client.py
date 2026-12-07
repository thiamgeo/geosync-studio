"""Pure-Python GeoNode REST API v2 connector (datasets, uploads, SLD, metadata)."""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import requests

from .models import GeoNodeConfig, GeoNodeUploadResult

_logger = logging.getLogger(__name__)


class GeoNodeClient:
    """Lightweight GeoNode v2 client supporting Basic auth or Bearer token."""

    def __init__(
        self,
        config: GeoNodeConfig,
        session: requests.Session | None = None,
    ) -> None:
        self.config = config
        self.base_url = config.normalized_url()
        self.timeout = max(5, int(config.timeout or 45))
        self.session = session or requests.Session()

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if self.config.api_token:
            headers["Authorization"] = f"Bearer {self.config.api_token.strip()}"
        return headers

    def _auth(self) -> tuple[str, str] | None:
        if self.config.api_token:
            return None
        if self.config.username:
            return (self.config.username, self.config.password)
        return None

    @staticmethod
    def _extract_error(resp: requests.Response) -> str:
        try:
            payload = resp.json()
            for key in ("detail", "message", "error"):
                if payload.get(key):
                    return str(payload[key])
            if isinstance(payload.get("errors"), list) and payload["errors"]:
                return "; ".join(str(x) for x in payload["errors"])
        except Exception as exc:
            _logger.debug("GeoNode error response JSON parse skipped: %s", exc)
        return resp.text[:250] or f"HTTP {resp.status_code}"

    def test_connection(self) -> tuple[bool, str]:
        """Check reachability and credentials against /api/v2/datasets/."""
        if not self.base_url:
            return False, "URL GeoNode requise."
        try:
            resp = self.session.get(
                f"{self.base_url}/api/v2/datasets/",
                params={"page_size": 1},
                headers=self._headers(),
                auth=self._auth(),
                timeout=self.timeout,
            )
            if resp.status_code in (401, 403):
                return False, f"Authentification GeoNode refusée ({self._extract_error(resp)})."
            if not resp.ok:
                return False, f"Erreur GeoNode ({resp.status_code}) : {self._extract_error(resp)}"
            data = resp.json()
            total = data.get("total")
            if total is None and isinstance(data.get("datasets"), list):
                total = len(data["datasets"])
            count_txt = f"{total} jeu(x) de données" if total is not None else "API v2 active"
            return True, f"Connecté ({count_txt})"
        except Exception as exc:
            return False, f"Connexion GeoNode impossible : {exc}"

    def list_datasets(self, page_size: int = 20) -> list[dict]:
        """List available datasets from GeoNode API v2."""
        if not self.base_url:
            raise ValueError("URL GeoNode requise.")
        resp = self.session.get(
            f"{self.base_url}/api/v2/datasets/",
            params={"page_size": int(page_size)},
            headers=self._headers(),
            auth=self._auth(),
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(f"Lecture datasets GeoNode échouée : {self._extract_error(resp)}")
        data = resp.json()
        return list(data.get("datasets") or data.get("results") or [])

    def upload_dataset(
        self,
        file_path: str | Path,
        title: str = "",
        sld_xml: str = "",
        abstract: str = "",
        skip_existing: bool = True,
        poll_timeout_s: float = 0.0,
    ) -> GeoNodeUploadResult:
        """Upload a GeoPackage/GeoTIFF/vector file and optional SLD to GeoNode v2."""
        t0 = time.monotonic()
        src = Path(file_path)
        if not src.is_file():
            raise FileNotFoundError(f"Fichier introuvable pour GeoNode : {src}")
        if not self.base_url:
            raise ValueError("URL GeoNode requise.")

        layer_title = (title or src.stem).strip()
        ctype = (
            "image/tiff"
            if src.suffix.lower() in (".tif", ".tiff")
            else "application/geopackage+sqlite"
        )
        payload = {
            "action": "upload",
            "layer_title": layer_title,
            "charset": "UTF-8",
            "skip_existing_layers": "true" if skip_existing else "false",
        }
        if abstract:
            payload["abstract"] = abstract

        with src.open("rb") as fh:
            files = [("base_file", (src.name, fh, ctype))]
            if sld_xml:
                files.append(
                    (
                        "sld_file",
                        (
                            f"{src.stem}.sld",
                            sld_xml.encode("utf-8"),
                            "application/vnd.ogc.sld+xml",
                        ),
                    )
                )
            resp = self.session.post(
                f"{self.base_url}/api/v2/uploads/upload/",
                data=payload,
                files=files,
                headers=self._headers(),
                auth=self._auth(),
                timeout=max(self.timeout, 90),
            )

        if not resp.ok:
            raise RuntimeError(
                f"Upload GeoNode échoué ({resp.status_code}) : {self._extract_error(resp)}"
            )

        data = resp.json() if resp.content else {}
        exec_id = str(
            data.get("execution_id")
            or data.get("id")
            or data.get("upload_id")
            or ""
        )
        dataset_url = str(data.get("url") or data.get("redirect_to") or "")
        if dataset_url.startswith("/"):
            dataset_url = f"{self.base_url}{dataset_url}"

        status = "uploaded"
        msg = "Upload accepté par GeoNode"

        if exec_id and poll_timeout_s > 0:
            deadline = time.monotonic() + float(poll_timeout_s)
            while time.monotonic() < deadline:
                st_resp = self.session.get(
                    f"{self.base_url}/api/v2/executionrequest/{exec_id}/",
                    headers=self._headers(),
                    auth=self._auth(),
                    timeout=self.timeout,
                )
                if st_resp.ok:
                    req_obj = st_resp.json().get("request") or st_resp.json()
                    req_status = str(req_obj.get("status") or "").lower()
                    if req_status in ("finished", "processed", "complete"):
                        status = "processed"
                        msg = "Traitement terminé sur GeoNode"
                        break
                    if req_status in ("failed", "error"):
                        raise RuntimeError(
                            f"Traitement GeoNode échoué : {req_obj.get('log') or req_status}"
                        )
                time.sleep(0.25)

        return GeoNodeUploadResult(
            layer_name=layer_title,
            status=status,
            execution_id=exec_id,
            dataset_url=dataset_url,
            message=msg,
            elapsed_s=round(time.monotonic() - t0, 3),
        )

    def update_dataset_metadata(
        self,
        dataset_pk: int,
        title: str = "",
        abstract: str = "",
        keywords: list[str] | None = None,
    ) -> dict:
        """Update dataset metadata on GeoNode API v2 via PATCH /api/v2/datasets/{pk}/."""
        if not self.base_url:
            raise ValueError("URL GeoNode requise.")
        body: dict = {}
        if title:
            body["title"] = title
        if abstract:
            body["abstract"] = abstract
        if keywords is not None:
            body["keywords"] = list(keywords)
        resp = self.session.patch(
            f"{self.base_url}/api/v2/datasets/{int(dataset_pk)}/",
            data=json.dumps(body),
            headers={**self._headers(), "Content-Type": "application/json"},
            auth=self._auth(),
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(
                f"Mise à jour métadonnées GeoNode échouée : {self._extract_error(resp)}"
            )
        return resp.json() if resp.content else {}
