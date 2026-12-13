"""Pure-Python GeoServer REST API client (explicit Content-Type, non-destructive)."""

from __future__ import annotations

import html
import os
import re
from typing import Any
from urllib.parse import quote, urlencode

import requests

from .exceptions import (
    GeoServerAPIError,
    GeoServerAuthError,
    GeoServerConnectionError,
)
from .models import GeoServerConfig, PostGISConfig


def _format_connection_error(base_url: str, exc: requests.RequestException) -> str:
    """Turn verbose urllib3/requests connection exceptions into clean readable messages."""
    raw = str(exc or "")
    low = raw.lower()
    if isinstance(exc, requests.Timeout) or "timed out" in low or "timeout" in low:
        return (
            f"Délai dépassé pour joindre GeoServer ({base_url}). "
            "Vérifiez que le serveur répond."
        )
    if isinstance(exc, requests.exceptions.SSLError) or "ssl" in low or "certificate" in low:
        return (
            f"Erreur SSL/TLS lors de la connexion à GeoServer ({base_url}). "
            "Vérifiez le certificat HTTPS."
        )
    if (
        "connection aborted" in low
        or "remotedisconnected" in low
        or "remote end closed" in low
    ):
        return (
            f"Impossible de joindre GeoServer ({base_url}) : le serveur a fermé la connexion sans réponse valide. "
            "Vérifiez que GeoServer tourne bien sur ce port."
        )
    if (
        "10061" in raw
        or "connection refused" in low
        or "actively refused" in low
        or "expressément refusée" in low
        or "newconnectionerror" in low
        or "max retries exceeded" in low
    ):
        return (
            f"Impossible de joindre GeoServer ({base_url}) : connexion refusée. "
            "Vérifiez que le serveur est démarré et que le port est correct."
        )
    if "nameresolutionerror" in low or "getaddrinfo" in low or "failed to resolve" in low:
        return (
            f"Impossible de joindre GeoServer ({base_url}) : adresse introuvable. "
            "Vérifiez l'URL saisie."
        )
    cleaned = re.sub(r"<[^>]+object at 0x[0-9a-fA-F]+>:\s*", "", raw).strip()
    if len(cleaned) > 160:
        cleaned = cleaned[:157].rstrip() + "..."
    return f"Impossible de joindre GeoServer ({base_url}) : {cleaned}"


class GeoServerClient:
    """Robust REST API client for GeoServer 2.x."""

    def __init__(self, config: GeoServerConfig) -> None:
        self.config = config
        self.base_url = config.normalized_url()
        self.rest_url = f"{self.base_url}/rest"
        self.session = requests.Session()
        if config.username or config.password:
            self.session.auth = (config.username, config.password)

    def close(self) -> None:
        """Close the underlying HTTP session."""
        self.session.close()

    def __enter__(self) -> "GeoServerClient":
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        data: Any = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        allow_404: bool = False,
    ) -> requests.Response:
        url = path if path.startswith("http") else f"{self.rest_url}/{path.lstrip('/')}"
        req_headers: dict[str, str] = {"Accept": "application/json"}
        if json_body is not None:
            req_headers["Content-Type"] = "application/json"
        if headers:
            req_headers.update(headers)

        try:
            resp = self.session.request(
                method=method.upper(),
                url=url,
                json=json_body,
                data=data,
                headers=req_headers,
                params=params,
                timeout=self.config.timeout,
            )
        except requests.RequestException as exc:
            raise GeoServerConnectionError(_format_connection_error(self.base_url, exc)) from exc

        if resp.status_code in (401, 403):
            raise GeoServerAuthError(
                f"Authentification ou droits insuffisants sur GeoServer (HTTP {resp.status_code})."
            )
        if allow_404 and resp.status_code == 404:
            return resp
        if resp.status_code >= 400:
            raise GeoServerAPIError(
                status_code=resp.status_code,
                url=url,
                response_text=resp.text,
            )
        return resp

    @staticmethod
    def _safe_json(resp: requests.Response) -> dict[str, Any]:
        if not resp.text or not resp.text.strip():
            return {}
        try:
            parsed = resp.json()
            return parsed if isinstance(parsed, dict) else {}
        except ValueError:
            return {}

    # ------------------------------------------------------------------
    # Server info & Workspaces
    # ------------------------------------------------------------------

    def test_connection(self) -> dict[str, str]:
        """Verify GeoServer connectivity and return component versions."""
        resp = self._request("GET", "about/version.json")
        payload = self._safe_json(resp)
        resources = payload.get("about", {}).get("resource", [])
        if isinstance(resources, dict):
            resources = [resources]
        info: dict[str, str] = {"geoserver": "", "geotools": "", "geowebcache": ""}
        for item in resources:
            name = str(item.get("@name", "")).lower()
            ver = str(item.get("Version", ""))
            if name in info:
                info[name] = ver
        return info

    def list_workspaces(self) -> list[str]:
        """Return all workspace names in GeoServer."""
        resp = self._request("GET", "workspaces.json")
        payload = self._safe_json(resp)
        workspaces_obj = payload.get("workspaces")
        if not isinstance(workspaces_obj, dict):
            return []
        raw_list = workspaces_obj.get("workspace", [])
        if isinstance(raw_list, dict):
            raw_list = [raw_list]
        return [str(ws.get("name")) for ws in raw_list if ws.get("name")]

    def workspace_exists(self, name: str) -> bool:
        """Check whether a workspace exists."""
        resp = self._request("GET", f"workspaces/{quote(name)}.json", allow_404=True)
        return resp.status_code == 200

    def ensure_workspace(self, name: str, isolated: bool = False) -> bool:
        """Create workspace only if missing (non-destructive). Returns True if created."""
        if not name or not name.strip():
            raise ValueError("Le nom du workspace GeoServer ne peut pas être vide.")
        if self.workspace_exists(name):
            return False
        self._request(
            "POST",
            "workspaces",
            json_body={"workspace": {"name": name, "isolated": isolated}},
        )
        return True

    def delete_workspace(self, name: str, recurse: bool = False) -> None:
        """Delete a workspace (intended for cleanup/tests only)."""
        params = {"recurse": "true"} if recurse else None
        self._request("DELETE", f"workspaces/{quote(name)}", params=params, allow_404=True)

    # ------------------------------------------------------------------
    # Datastores (PostGIS & GeoPackage) & Coveragestores (GeoTIFF)
    # ------------------------------------------------------------------

    def list_datastores(self, workspace: str) -> list[str]:
        """List datastores inside a workspace."""
        resp = self._request(
            "GET",
            f"workspaces/{quote(workspace)}/datastores.json",
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        payload = self._safe_json(resp)
        ds_obj = payload.get("dataStores")
        if not isinstance(ds_obj, dict):
            return []
        raw_list = ds_obj.get("dataStore", [])
        if isinstance(raw_list, dict):
            raw_list = [raw_list]
        return [str(ds.get("name")) for ds in raw_list if ds.get("name")]

    def datastore_exists(self, workspace: str, store_name: str) -> bool:
        """Check if a datastore exists in the given workspace."""
        resp = self._request(
            "GET",
            f"workspaces/{quote(workspace)}/datastores/{quote(store_name)}.json",
            allow_404=True,
        )
        return resp.status_code == 200

    def coveragestore_exists(self, workspace: str, store_name: str) -> bool:
        """Check if a coveragestore exists in the given workspace."""
        resp = self._request(
            "GET",
            f"workspaces/{quote(workspace)}/coveragestores/{quote(store_name)}.json",
            allow_404=True,
        )
        return resp.status_code == 200

    def get_namespace_uri(self, workspace: str) -> str:
        """Return the real GeoServer namespace URI for a workspace, with safe fallback."""
        resp = self._request(
            "GET",
            f"namespaces/{quote(workspace)}.json",
            allow_404=True,
        )
        if resp.status_code == 200:
            payload = self._safe_json(resp)
            uri = payload.get("namespace", {}).get("uri")
            if isinstance(uri, str) and uri.strip():
                return uri.strip()
        return f"http://{workspace}"

    def ensure_postgis_datastore(
        self,
        workspace: str,
        store_name: str,
        pg_config: PostGISConfig,
    ) -> str:
        """Create or update a PostGIS datastore without dropping existing layers."""
        namespace_uri = self.get_namespace_uri(workspace)
        entries = [
            {"@key": "dbtype", "$": "postgis"},
            {"@key": "host", "$": pg_config.host or "localhost"},
            {"@key": "port", "$": str(pg_config.port or 5432)},
            {"@key": "database", "$": pg_config.database},
            {"@key": "schema", "$": pg_config.schema or "public"},
            {"@key": "user", "$": pg_config.username},
            {"@key": "passwd", "$": pg_config.password},
            {"@key": "Expose primary keys", "$": "true"},
            {"@key": "validate connections", "$": "true"},
            {"@key": "Loose bbox", "$": "true"},
            {"@key": "Estimated extends", "$": "true"},
            {"@key": "namespace", "$": namespace_uri},
        ]
        body = {
            "dataStore": {
                "name": store_name,
                "type": "PostGIS",
                "enabled": True,
                "connectionParameters": {"entry": entries},
            }
        }
        if self.datastore_exists(workspace, store_name):
            self._request(
                "PUT",
                f"workspaces/{quote(workspace)}/datastores/{quote(store_name)}",
                json_body=body,
            )
            return "updated"

        self._request(
            "POST",
            f"workspaces/{quote(workspace)}/datastores",
            json_body=body,
        )
        return "created"

    def upload_geopackage(
        self,
        workspace: str,
        store_name: str,
        gpkg_path: str,
        configure: str = "all",
        update: str = "overwrite",
    ) -> None:
        """Upload a GeoPackage file to a GeoServer datastore and publish its layers."""
        if not os.path.isfile(gpkg_path):
            raise FileNotFoundError(f"Fichier GeoPackage introuvable : {gpkg_path}")
        with open(gpkg_path, "rb") as fh:
            payload = fh.read()
        self._request(
            "PUT",
            f"workspaces/{quote(workspace)}/datastores/{quote(store_name)}/file.gpkg",
            data=payload,
            headers={"Content-Type": "application/octet-stream"},
            params={"configure": configure, "update": update},
        )

    def upload_geotiff(
        self,
        workspace: str,
        store_name: str,
        tif_path: str,
        coverage_name: str | None = None,
    ) -> None:
        """Upload a GeoTIFF raster file to a GeoServer coveragestore."""
        if not os.path.isfile(tif_path):
            raise FileNotFoundError(f"Fichier GeoTIFF introuvable : {tif_path}")
        with open(tif_path, "rb") as fh:
            payload = fh.read()
        params: dict[str, Any] = {"configure": "first"}
        if coverage_name:
            params["coverageName"] = coverage_name
        self._request(
            "PUT",
            f"workspaces/{quote(workspace)}/coveragestores/{quote(store_name)}/file.geotiff",
            data=payload,
            headers={"Content-Type": "image/tiff"},
            params=params,
        )

    # ------------------------------------------------------------------
    # FeatureTypes & Layers
    # ------------------------------------------------------------------

    def list_featuretypes(self, workspace: str, store_name: str) -> list[str]:
        """List published featureTypes inside a datastore."""
        resp = self._request(
            "GET",
            f"workspaces/{quote(workspace)}/datastores/{quote(store_name)}/featuretypes.json",
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        payload = self._safe_json(resp)
        ft_obj = payload.get("featureTypes")
        if not isinstance(ft_obj, dict):
            return []
        raw_list = ft_obj.get("featureType", [])
        if isinstance(raw_list, dict):
            raw_list = [raw_list]
        return [str(ft.get("name")) for ft in raw_list if ft.get("name")]

    def featuretype_exists(self, workspace: str, store_name: str, name: str) -> bool:
        """Check whether a featureType already exists in the datastore."""
        resp = self._request(
            "GET",
            f"workspaces/{quote(workspace)}/datastores/{quote(store_name)}/featuretypes/{quote(name)}.json",
            allow_404=True,
        )
        return resp.status_code == 200

    def publish_postgis_table(
        self,
        workspace: str,
        store_name: str,
        native_table: str,
        published_name: str | None = None,
        title: str | None = None,
        srs: str | None = None,
    ) -> str:
        """Publish or update a PostGIS table as a GeoServer FeatureType.

        Keeps `name` (sanitized published name) separate from `nativeName`
        (the exact PostgreSQL table name), preventing `db_source.table` / HTTP 415 bugs.
        """
        pub_name = published_name or native_table
        ft_payload: dict[str, Any] = {
            "name": pub_name,
            "nativeName": native_table,
            "title": title or pub_name,
            "enabled": True,
        }
        if srs:
            ft_payload["srs"] = srs

        body = {"featureType": ft_payload}
        if self.featuretype_exists(workspace, store_name, pub_name):
            self._request(
                "PUT",
                f"workspaces/{quote(workspace)}/datastores/{quote(store_name)}/featuretypes/{quote(pub_name)}",
                json_body=body,
                params={"recalculate": "nativebbox,latlonbbox"},
            )
            return "updated"

        self._request(
            "POST",
            f"workspaces/{quote(workspace)}/datastores/{quote(store_name)}/featuretypes",
            json_body=body,
        )
        return "created"

    def get_featuretype_info(self, workspace: str, layer_name: str) -> dict[str, Any]:
        """Return real attribute names and lat/lon bbox of a published vector layer ({} if unknown)."""
        resp = self._request(
            "GET",
            f"workspaces/{quote(workspace)}/featuretypes/{quote(layer_name)}.json",
            allow_404=True,
        )
        if resp.status_code == 404:
            return {}
        payload = self._safe_json(resp)
        ft = payload.get("featureType")
        if not isinstance(ft, dict):
            return {}

        attrs_obj = ft.get("attributes")
        raw_attrs: Any = []
        if isinstance(attrs_obj, dict):
            raw_attrs = attrs_obj.get("attribute", [])
        if isinstance(raw_attrs, dict):
            raw_attrs = [raw_attrs]
        attributes = [
            str(a.get("name"))
            for a in raw_attrs
            if isinstance(a, dict) and a.get("name")
        ]

        bbox: tuple[float, float, float, float] | None = None
        ll = ft.get("latLonBoundingBox")
        if isinstance(ll, dict):
            try:
                bbox = (
                    float(ll["minx"]),
                    float(ll["miny"]),
                    float(ll["maxx"]),
                    float(ll["maxy"]),
                )
            except (KeyError, TypeError, ValueError):
                bbox = None
        return {"attributes": attributes, "bbox": bbox}

    def check_layer_renders(
        self,
        workspace: str,
        layer_name: str,
        bbox: tuple[float, float, float, float] | None = None,
    ) -> str:
        """Request a tiny WMS GetMap; return "" when an image is produced, else the GeoServer error text."""
        if bbox is None:
            bbox = (-180.0, -90.0, 180.0, 90.0)
        params = {
            "service": "WMS",
            "version": "1.1.1",
            "request": "GetMap",
            "layers": f"{workspace}:{layer_name}",
            "styles": "",
            "bbox": ",".join(f"{v:.8f}" for v in bbox),
            "width": "64",
            "height": "64",
            "srs": "EPSG:4326",
            "format": "image/png",
        }
        try:
            resp = self.session.get(
                f"{self.base_url}/{quote(workspace)}/wms",
                params=params,
                timeout=self.config.timeout,
            )
        except Exception:
            return ""
        ctype = str(resp.headers.get("Content-Type", "")).lower()
        if ctype.startswith("image/"):
            return ""
        text = resp.text or ""
        match = re.search(r"<ServiceException[^>]*>(.*?)</ServiceException>", text, re.S)
        raw_msg = match.group(1) if match else text
        msg = html.unescape(re.sub(r"<[^>]+>", " ", raw_msg))
        msg = re.sub(r"\s+", " ", msg).strip()
        if len(msg) > 300:
            msg = msg[:297].rstrip() + "..."
        return msg or f"Réponse WMS inattendue ({ctype or 'type inconnu'})"

    def list_layers(self, workspace: str) -> list[str]:
        """List all layer names belonging to a workspace."""
        resp = self._request(
            "GET",
            f"workspaces/{quote(workspace)}/layers.json",
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        payload = self._safe_json(resp)
        layers_obj = payload.get("layers")
        if not isinstance(layers_obj, dict):
            return []
        raw_list = layers_obj.get("layer", [])
        if isinstance(raw_list, dict):
            raw_list = [raw_list]
        return [str(item.get("name")) for item in raw_list if item.get("name")]

    # ------------------------------------------------------------------
    # Styles (SLD 1.0 / 1.1)
    # ------------------------------------------------------------------

    def style_exists(self, style_name: str, workspace: str | None = None) -> bool:
        """Check whether an SLD style exists globally or in a workspace."""
        prefix = f"workspaces/{quote(workspace)}/" if workspace else ""
        resp = self._request("GET", f"{prefix}styles/{quote(style_name)}.json", allow_404=True)
        return resp.status_code == 200

    @staticmethod
    def _detect_sld_content_type(sld_xml: str, sld_version: str) -> str:
        is_11 = (
            sld_version == "1.1.0"
            or 'version="1.1.0"' in sld_xml
            or "http://www.opengis.net/se" in sld_xml
        )
        return "application/vnd.ogc.se+xml" if is_11 else "application/vnd.ogc.sld+xml"

    def publish_style(
        self,
        style_name: str,
        sld_xml: str,
        workspace: str | None = None,
        sld_version: str = "1.1.0",
    ) -> str:
        """Create or update an SLD style in GeoServer with automatic raw fallback."""
        prefix = f"workspaces/{quote(workspace)}/" if workspace else ""
        existed = self.style_exists(style_name, workspace=workspace)
        content_type = self._detect_sld_content_type(sld_xml, sld_version)
        sld_bytes = sld_xml.encode("utf-8")

        if not existed:
            try:
                self._request(
                    "POST",
                    f"{prefix}styles",
                    data=sld_bytes,
                    headers={"Content-Type": content_type},
                    params={"name": style_name},
                )
            except GeoServerAPIError:
                self._request(
                    "POST",
                    f"{prefix}styles",
                    data=sld_bytes,
                    headers={"Content-Type": content_type},
                    params={"name": style_name, "raw": "true"},
                )
            return "created"

        try:
            self._request(
                "PUT",
                f"{prefix}styles/{quote(style_name)}",
                data=sld_bytes,
                headers={"Content-Type": content_type},
            )
        except GeoServerAPIError:
            # QGIS SLD exports may contain vendor tags rejected by strict validation;
            # retry with raw=true so the SLD is still stored cleanly.
            self._request(
                "PUT",
                f"{prefix}styles/{quote(style_name)}",
                data=sld_bytes,
                headers={"Content-Type": content_type},
                params={"raw": "true"},
            )

        return "updated"

    def publish_style_zip(
        self,
        style_name: str,
        zip_bytes: bytes,
        workspace: str | None = None,
    ) -> str:
        """Create or update a GeoServer style package (SLD + embedded SVG icons) as ZIP."""
        prefix = f"workspaces/{quote(workspace)}/" if workspace else ""
        existed = self.style_exists(style_name, workspace=workspace)

        if not existed:
            try:
                self._request(
                    "POST",
                    f"{prefix}styles",
                    data=zip_bytes,
                    headers={"Content-Type": "application/zip"},
                    params={"name": style_name},
                )
            except GeoServerAPIError:
                self._request(
                    "POST",
                    f"{prefix}styles",
                    data=zip_bytes,
                    headers={"Content-Type": "application/zip"},
                    params={"name": style_name, "raw": "true"},
                )
            return "created"

        try:
            self._request(
                "PUT",
                f"{prefix}styles/{quote(style_name)}",
                data=zip_bytes,
                headers={"Content-Type": "application/zip"},
            )
        except GeoServerAPIError:
            self._request(
                "PUT",
                f"{prefix}styles/{quote(style_name)}",
                data=zip_bytes,
                headers={"Content-Type": "application/zip"},
                params={"raw": "true"},
            )
        return "updated"

    def truncate_gwc_layer(self, workspace: str, layer_name: str) -> bool:
        """Purge GeoWebCache tiles for a layer; returns False gracefully if unavailable."""
        url = f"{self.base_url}/gwc/rest/masstruncate"
        body = f"<truncateLayer><layerName>{workspace}:{layer_name}</layerName></truncateLayer>"
        try:
            self._request(
                "POST",
                url,
                data=body.encode("utf-8"),
                headers={"Content-Type": "text/xml", "Accept": "*/*"},
                allow_404=True,
            )
            return True
        except Exception:
            return False

    def assign_layer_style(
        self,
        workspace: str,
        layer_name: str,
        style_name: str,
        style_workspace: str | None = None,
    ) -> None:
        """Set defaultStyle of a published layer."""
        default_style: dict[str, Any] = {"name": style_name}
        if style_workspace:
            default_style["workspace"] = style_workspace
        self._request(
            "PUT",
            f"layers/{quote(workspace)}:{quote(layer_name)}",
            json_body={"layer": {"defaultStyle": default_style}},
        )

    # ------------------------------------------------------------------
    # Layer Groups & URL Helpers
    # ------------------------------------------------------------------

    def layer_group_exists(self, workspace: str, group_name: str) -> bool:
        """Check whether a layer group exists inside a workspace."""
        resp = self._request(
            "GET",
            f"workspaces/{quote(workspace)}/layergroups/{quote(group_name)}.json",
            allow_404=True,
        )
        return resp.status_code == 200

    def ensure_layer_group(
        self,
        workspace: str,
        group_name: str,
        layer_names: list[str],
        title: str | None = None,
    ) -> str:
        """Create or update a workspace LayerGroup preserving the given bottom-to-top order."""
        published_entries = [
            {"@type": "layer", "name": f"{workspace}:{name}"}
            for name in layer_names
        ]
        styles_entries = [{"@type": "style", "name": ""} for _ in layer_names]
        body = {
            "layerGroup": {
                "name": group_name,
                "title": title or group_name,
                "mode": "SINGLE",
                "workspace": {"name": workspace},
                "publishables": {"published": published_entries},
                "styles": {"style": styles_entries},
            }
        }
        if self.layer_group_exists(workspace, group_name):
            self._request(
                "PUT",
                f"workspaces/{quote(workspace)}/layergroups/{quote(group_name)}",
                json_body=body,
            )
            return "updated"

        self._request(
            "POST",
            f"workspaces/{quote(workspace)}/layergroups",
            json_body=body,
        )
        return "created"

    def get_wms_capabilities_url(self, workspace: str) -> str:
        """Return WMS GetCapabilities URL scoped to the target workspace."""
        return (
            f"{self.base_url}/{quote(workspace)}/wms"
            "?service=WMS&version=1.3.0&request=GetCapabilities"
        )

    def get_wms_preview_url(
        self,
        workspace: str,
        layer_name: str,
        bbox: str | None = None,
        srs: str = "EPSG:4326",
    ) -> str:
        """Return GeoServer OpenLayers WMS preview URL using /wms/reflect."""
        params: dict[str, str] = {
            "layers": f"{workspace}:{layer_name}",
            "format": "application/openlayers",
        }
        if bbox:
            params["bbox"] = bbox
            params["srs"] = srs
        return f"{self.base_url}/{quote(workspace)}/wms/reflect?{urlencode(params)}"
