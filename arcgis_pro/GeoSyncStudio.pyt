"""GeoSync Studio — Python Toolbox (.pyt) for ArcGIS Pro 3.x.

Provides 5 integrated tools powered by the pure-Python ``geosync_core`` engine:
1. ExportWebGISZip        — Self-contained offline WebGIS ZIP (MapLibre GL JS / Leaflet Canvas)
2. DeployCloudflareWebGIS — Free 24/7 Direct Upload hosting on Cloudflare Pages
3. LocalWifiPreview       — Live local HTTP & Wi-Fi preview with SVG QR Code
4. PublishToGeoServer     — Non-destructive GeoPackage / GeoTIFF + SLD 1.1 publishing
5. PublishToGeoNode       — Direct upload + SLD 1.1 style sync to GeoNode API v2
"""

from __future__ import annotations

import os
import sys
import tempfile
import webbrowser
from pathlib import Path
from typing import Any

import arcpy  # type: ignore[import-not-found]

_HERE = Path(__file__).resolve().parent
_PARENT = _HERE.parent
for _p in (str(_HERE), str(_PARENT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import arcgis_adapter  # noqa: E402
from geosync_core import __version__  # noqa: E402
from geosync_core.cloudflare_deployer import CloudflarePagesDeployer, sanitize_project_name  # noqa: E402
from geosync_core.geonode_client import GeoNodeClient  # noqa: E402
from geosync_core.geoserver_client import GeoServerClient  # noqa: E402
from geosync_core.models import GeoNodeConfig, GeoServerConfig, WebGISProjectConfig  # noqa: E402
from geosync_core.qr_generator import qr_to_svg  # noqa: E402
from geosync_core.style_engine import StyleEngine  # noqa: E402
from geosync_core.sync_manager import SyncManager  # noqa: E402
from geosync_core.webgis_builder import WebGISBuilder  # noqa: E402
from geosync_core.webgis_server import WebGISServer  # noqa: E402

_ACTIVE_SERVER: WebGISServer | None = None
_SYNC_VERSION: int = 0

_ENGINES = {
    "MapLibre GL JS (WebGL, 3D, Export PNG)": "maplibre",
    "Leaflet Canvas (Léger)": "leaflet",
}
_BASEMAPS = {
    "OSM Standard": "osm",
    "Plan Rues (Esri)": "streets",
    "Clair (Esri)": "positron",
    "Sombre (Esri)": "dark",
    "Topographique (Esri)": "topo",
    "Satellite (Esri)": "satellite",
    "Aucun fond": "none",
}
_THEMES = {
    "Clair moderne": "modern",
    "Flottant (plein écran)": "floating",
    "Sombre Studio": "dark",
    "Institutionnel": "editorial",
}
_ACCENTS = {
    "Bleu Océan": "#2563EB",
    "Émeraude": "#059669",
    "Indigo": "#4F46E5",
    "Ardoise": "#334155",
    "Ambre": "#D97706",
    "Corail": "#E11D48",
}


def _open_folder_or_file(path_str: str) -> None:
    try:
        if hasattr(os, "startfile"):
            os.startfile(path_str)  # type: ignore[attr-defined]
    except OSError as exc:
        arcpy.AddWarning(f"Ouverture automatique impossible : {exc}")


def _common_webgis_params() -> list[arcpy.Parameter]:
    p_layers = arcpy.Parameter(
        displayName="Couches à exporter (vide = couches visibles de la carte active)",
        name="layers",
        datatype=["GPLayer", "GPString"],
        parameterType="Optional",
        direction="Input",
        multiValue=True,
    )
    p_title = arcpy.Parameter(
        displayName="Titre de la carte",
        name="title",
        datatype="GPString",
        parameterType="Optional",
        direction="Input",
    )
    p_engine = arcpy.Parameter(
        displayName="Moteur cartographique",
        name="engine",
        datatype="GPString",
        parameterType="Required",
        direction="Input",
    )
    p_engine.filter.type = "ValueList"
    p_engine.filter.list = list(_ENGINES.keys())
    p_engine.value = "MapLibre GL JS (WebGL, 3D, Export PNG)"

    p_basemap = arcpy.Parameter(
        displayName="Fond de carte",
        name="basemap",
        datatype="GPString",
        parameterType="Required",
        direction="Input",
    )
    p_basemap.filter.type = "ValueList"
    p_basemap.filter.list = list(_BASEMAPS.keys())
    p_basemap.value = "OSM Standard"

    p_theme = arcpy.Parameter(
        displayName="Thème visuel",
        name="ui_theme",
        datatype="GPString",
        parameterType="Required",
        direction="Input",
    )
    p_theme.filter.type = "ValueList"
    p_theme.filter.list = list(_THEMES.keys())
    p_theme.value = "Clair moderne"

    p_accent = arcpy.Parameter(
        displayName="Couleur d'accent",
        name="accent_color",
        datatype="GPString",
        parameterType="Required",
        direction="Input",
    )
    p_accent.filter.type = "ValueList"
    p_accent.filter.list = list(_ACCENTS.keys())
    p_accent.value = "Bleu Océan"

    p_author = arcpy.Parameter(
        displayName="Auteur / organisme (optionnel)",
        name="author",
        datatype="GPString",
        parameterType="Optional",
        direction="Input",
    )
    p_desc = arcpy.Parameter(
        displayName="Description (optionnel)",
        name="description",
        datatype="GPString",
        parameterType="Optional",
        direction="Input",
    )
    return [p_layers, p_title, p_engine, p_basemap, p_theme, p_accent, p_author, p_desc]


def _build_project_config(
    raw_layers: list[Any] | None,
    title: str,
    engine_lbl: str,
    basemap_lbl: str,
    theme_lbl: str,
    accent_lbl: str,
    author: str,
    description: str,
    work_dir: Path,
    enable_live_reload: bool = False,
) -> tuple[WebGISProjectConfig, dict[str, Path], dict[str, Path]]:
    active_map = arcgis_adapter.get_active_map()
    layers = arcgis_adapter.resolve_layers(raw_layers, map_obj=active_map, include_rasters=True)
    if not layers:
        raise ValueError("Aucune couche vecteur ou raster trouvée dans la carte active.")

    def _on_prog(pct: int, msg: str) -> None:
        arcpy.SetProgressorLabel(msg)
        arcpy.SetProgressorPosition(max(0, min(100, int(pct))))

    web_layers, gj_sources, img_sources, merged_bounds = arcgis_adapter.build_webgis_layers_and_sources(
        layers,
        work_dir,
        on_progress=_on_prog,
    )
    map_title = (title or getattr(active_map, "name", "") or "Carte ArcGIS Pro").strip()
    proj_crs = arcgis_adapter.get_map_crs_authid(active_map)
    cfg = WebGISProjectConfig(
        title=map_title,
        subtitle=f"{len(web_layers)} couche(s) • GeoSync Studio {__version__}",
        mode="standalone",
        default_basemap=_BASEMAPS.get(basemap_lbl, "osm"),
        bounds=merged_bounds,
        layers=web_layers,
        enable_live_reload=enable_live_reload,
        project_crs=proj_crs,
        engine=_ENGINES.get(engine_lbl, "maplibre"),
        ui_theme=_THEMES.get(theme_lbl, "modern"),
        accent_color=_ACCENTS.get(accent_lbl, "#2563EB"),
        author=(author or "").strip(),
        description=(description or "").strip(),
    )
    return cfg, gj_sources, img_sources


class Toolbox:
    """ArcGIS Pro Toolbox entrypoint exposing GeoSync Studio tools."""

    def __init__(self) -> None:
        self.label = f"GeoSync Studio (v{__version__})"
        self.alias = "geosync_studio"
        self.tools = [
            ExportWebGISZip,
            DeployCloudflareWebGIS,
            LocalWifiPreview,
            PublishToGeoServer,
            PublishToGeoNode,
        ]


class ExportWebGISZip:
    """Export active map layers into a standalone offline WebGIS ZIP bundle."""

    def __init__(self) -> None:
        self.label = "1. Exporter carte WebGIS (Archive ZIP hors-ligne)"
        self.description = (
            "Exporte vos couches ArcGIS Pro, symbologies CIM et étiquettes vers un site WebGIS "
            "interactif MapLibre GL JS ou Leaflet autonome dans une archive ZIP."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        params = _common_webgis_params()
        p_zip = arcpy.Parameter(
            displayName="Archive ZIP de sortie",
            name="output_zip",
            datatype="DEFile",
            parameterType="Required",
            direction="Output",
        )
        p_zip.filter.list = ["zip"]
        p_open = arcpy.Parameter(
            displayName="Ouvrir le dossier de destination après export",
            name="open_folder",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_open.value = False
        return params + [p_zip, p_open]

    def execute(self, parameters: list[arcpy.Parameter], _messages: Any) -> None:
        raw_layers = parameters[0].values
        title = parameters[1].valueAsText or ""
        engine_lbl = parameters[2].valueAsText or "MapLibre GL JS (WebGL, 3D, Export PNG)"
        basemap_lbl = parameters[3].valueAsText or "OSM Standard"
        theme_lbl = parameters[4].valueAsText or "Clair moderne"
        accent_lbl = parameters[5].valueAsText or "Bleu Océan"
        author = parameters[6].valueAsText or ""
        desc = parameters[7].valueAsText or ""
        out_zip_raw = parameters[8].valueAsText
        open_folder = bool(parameters[9].value)

        out_zip = Path(out_zip_raw)
        if out_zip.suffix.lower() != ".zip":
            out_zip = out_zip.with_suffix(".zip")

        arcpy.SetProgressor("step", "Initialisation de l'export WebGIS GeoSync Studio...", 0, 100, 5)
        try:
            with tempfile.TemporaryDirectory(prefix="geosync_arcgis_") as tmp_dir:
                cfg, gj_sources, img_sources = _build_project_config(
                    raw_layers, title, engine_lbl, basemap_lbl, theme_lbl, accent_lbl, author, desc, Path(tmp_dir)
                )
                arcpy.SetProgressorLabel("Assemblage du site WebGIS et compression ZIP...")
                arcpy.SetProgressorPosition(82)
                built_zip = WebGISBuilder().export_zip(
                    cfg,
                    out_zip,
                    geojson_sources=gj_sources,
                    image_sources=img_sources,
                )
            arcpy.SetProgressorPosition(100)
            arcpy.AddMessage(f"Archive WebGIS créée : {built_zip} ({len(cfg.layers)} couche(s))")
            if open_folder:
                _open_folder_or_file(str(built_zip.parent))
        finally:
            arcpy.ResetProgressor()


class DeployCloudflareWebGIS:
    """Publish active ArcGIS Pro layers live 24/7 on Cloudflare Pages."""

    def __init__(self) -> None:
        self.label = "2. Publier WebGIS en ligne 24h/24 (Cloudflare Pages)"
        self.description = (
            "Déploie directement votre carte WebGIS vers Cloudflare Pages sans serveur ni limite de données."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        params = _common_webgis_params()
        p_proj = arcpy.Parameter(
            displayName="Nom du projet Cloudflare (slug URL)",
            name="project_name",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        p_tok = arcpy.Parameter(
            displayName="Token API Cloudflare (Pages:Edit)",
            name="api_token",
            datatype="GPStringHidden",
            parameterType="Required",
            direction="Input",
        )
        p_acc = arcpy.Parameter(
            displayName="Account ID Cloudflare (optionnel — auto-détecté si vide)",
            name="account_id",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )
        p_open = arcpy.Parameter(
            displayName="Ouvrir la carte en ligne dans le navigateur",
            name="open_browser",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_open.value = True
        return params + [p_proj, p_tok, p_acc, p_open]

    def execute(self, parameters: list[arcpy.Parameter], _messages: Any) -> None:
        raw_layers = parameters[0].values
        title = parameters[1].valueAsText or ""
        engine_lbl = parameters[2].valueAsText or "MapLibre GL JS (WebGL, 3D, Export PNG)"
        basemap_lbl = parameters[3].valueAsText or "OSM Standard"
        theme_lbl = parameters[4].valueAsText or "Clair moderne"
        accent_lbl = parameters[5].valueAsText or "Bleu Océan"
        author = parameters[6].valueAsText or ""
        desc = parameters[7].valueAsText or ""
        project_slug = sanitize_project_name(parameters[8].valueAsText or title or "geosync-arcgis")
        api_token = (parameters[9].valueAsText or "").strip()
        account_id = (parameters[10].valueAsText or "").strip()
        open_browser = bool(parameters[11].value)

        arcpy.SetProgressor("step", "Préparation du déploiement Cloudflare Pages...", 0, 100, 5)
        try:
            with tempfile.TemporaryDirectory(prefix="geosync_cf_") as tmp_dir:
                tmp = Path(tmp_dir)
                dist_dir = tmp / "dist"
                cfg, gj_sources, img_sources = _build_project_config(
                    raw_layers, title, engine_lbl, basemap_lbl, theme_lbl, accent_lbl, author, desc, tmp
                )
                arcpy.SetProgressorLabel("Construction et compression des couches WebGIS...")
                arcpy.SetProgressorPosition(72)
                WebGISBuilder().build(
                    cfg,
                    dist_dir,
                    geojson_sources=gj_sources,
                    embed_offline_js=False,
                    max_asset_bytes=arcgis_adapter.CF_SAFE_ASSET_BYTES,
                    image_sources=img_sources,
                )

                deployer = CloudflarePagesDeployer(api_token=api_token, account_id=account_id)
                res = deployer.deploy_directory(
                    project_name=project_slug,
                    dist_dir=dist_dir,
                    on_progress=lambda pct, msg: (
                        arcpy.SetProgressorLabel(msg),
                        arcpy.SetProgressorPosition(max(75, min(99, int(pct)))),
                    ),
                )
            arcpy.SetProgressorPosition(100)
            arcpy.AddMessage(f"Carte WebGIS en ligne 24h/24 : {res.production_url}")
            arcpy.AddMessage(f"Fichiers envoyés : {res.files_uploaded}/{res.files_total} en {res.elapsed_s:.1f}s")
            if open_browser and res.production_url:
                webbrowser.open(res.production_url)
        finally:
            arcpy.ResetProgressor()


class LocalWifiPreview:
    """Start or stop a live local HTTP + Wi-Fi preview server for ArcGIS Pro."""

    def __init__(self) -> None:
        self.label = "3. Aperçu WebGIS local & Wi-Fi (Démarrer / Arrêter)"
        self.description = (
            "Démarre un serveur HTTP local dans la session ArcGIS Pro pour afficher et partager "
            "votre carte sur PC et smartphone sur le même réseau Wi-Fi (avec QR Code SVG)."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_action = arcpy.Parameter(
            displayName="Action",
            name="action",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        p_action.filter.type = "ValueList"
        p_action.filter.list = ["Démarrer / Actualiser l'aperçu", "Arrêter l'aperçu"]
        p_action.value = "Démarrer / Actualiser l'aperçu"

        base = _common_webgis_params()
        p_port = arcpy.Parameter(
            displayName="Port HTTP local",
            name="port",
            datatype="GPLong",
            parameterType="Required",
            direction="Input",
        )
        p_port.value = 8765

        p_open = arcpy.Parameter(
            displayName="Ouvrir la carte dans le navigateur",
            name="open_browser",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_open.value = True
        return [p_action] + base + [p_port, p_open]

    def execute(self, parameters: list[arcpy.Parameter], _messages: Any) -> None:
        global _ACTIVE_SERVER, _SYNC_VERSION
        action = parameters[0].valueAsText or "Démarrer / Actualiser l'aperçu"
        if "Arrêter" in action:
            if _ACTIVE_SERVER is not None:
                _ACTIVE_SERVER.stop()
                _ACTIVE_SERVER = None
                arcpy.AddMessage("Serveur d'aperçu local arrêté.")
            else:
                arcpy.AddMessage("Aucun serveur d'aperçu local n'est actif.")
            return

        raw_layers = parameters[1].values
        title = parameters[2].valueAsText or ""
        engine_lbl = parameters[3].valueAsText or "MapLibre GL JS (WebGL, 3D, Export PNG)"
        basemap_lbl = parameters[4].valueAsText or "OSM Standard"
        theme_lbl = parameters[5].valueAsText or "Clair moderne"
        accent_lbl = parameters[6].valueAsText or "Bleu Océan"
        author = parameters[7].valueAsText or ""
        desc = parameters[8].valueAsText or ""
        port = int(parameters[9].value or 8765)
        open_browser = bool(parameters[10].value)

        arcpy.SetProgressor("step", "Démarrage de l'aperçu local & Wi-Fi...", 0, 100, 5)
        try:
            serve_root = Path(tempfile.gettempdir()) / "geosync_arcgis_preview"
            serve_dir = serve_root / "site"
            cfg, gj_sources, img_sources = _build_project_config(
                raw_layers,
                title,
                engine_lbl,
                basemap_lbl,
                theme_lbl,
                accent_lbl,
                author,
                desc,
                serve_root,
                enable_live_reload=True,
            )
            arcpy.SetProgressorLabel("Génération de la carte locale...")
            arcpy.SetProgressorPosition(82)
            WebGISBuilder().build(
                cfg,
                serve_dir,
                geojson_sources=gj_sources,
                embed_offline_js=False,
                image_sources=img_sources,
            )

            qr_path = serve_root / "qr_wifi.svg"
            if _ACTIVE_SERVER is not None and _ACTIVE_SERVER.is_running and _ACTIVE_SERVER.port == port:
                lan_url = _ACTIVE_SERVER.lan_url
                if not qr_path.is_file():
                    qr_path.write_text(qr_to_svg(lan_url), encoding="utf-8")
                _SYNC_VERSION += 1
                notified = _ACTIVE_SERVER.broadcast_sync(_SYNC_VERSION, reload_required=True)
                arcpy.AddMessage(f"Synchronisation en direct envoyée (v{_SYNC_VERSION}, {notified} onglet(s) notifié(s)).")
            else:
                if _ACTIVE_SERVER is not None:
                    _ACTIVE_SERVER.stop()
                    _ACTIVE_SERVER = None
                _ACTIVE_SERVER = WebGISServer(dist_dir=serve_dir, port=port)
                lan_url = _ACTIVE_SERVER.start()
                qr_path.write_text(qr_to_svg(lan_url), encoding="utf-8")

            arcpy.SetProgressorPosition(100)
            arcpy.AddMessage(f"URL locale (ce PC) : {_ACTIVE_SERVER.local_url}")
            arcpy.AddMessage(f"URL Wi-Fi (smartphone / autre PC) : {lan_url}")
            arcpy.AddMessage(f"QR Code SVG généré : {qr_path}")
            if open_browser:
                webbrowser.open(_ACTIVE_SERVER.local_url)
        finally:
            arcpy.ResetProgressor()


class PublishToGeoServer:
    """Publish active ArcGIS Pro vector/raster layers non-destructively to GeoServer."""

    def __init__(self) -> None:
        self.label = "4. Publier vers GeoServer (Non destructif + SLD)"
        self.description = (
            "Exporte vos couches ArcGIS Pro en GeoPackage/GeoTIFF et pousse les styles SLD 1.1 "
            "vers GeoServer sans écraser les autres couches du workspace."
        )
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_layers = arcpy.Parameter(
            displayName="Couches à publier (vide = couches visibles de la carte active)",
            name="layers",
            datatype=["GPLayer", "GPString"],
            parameterType="Optional",
            direction="Input",
            multiValue=True,
        )
        p_url = arcpy.Parameter(
            displayName="URL GeoServer (ex. http://localhost:8080/geoserver)",
            name="geoserver_url",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        p_user = arcpy.Parameter(
            displayName="Utilisateur",
            name="username",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        p_user.value = "admin"
        p_pass = arcpy.Parameter(
            displayName="Mot de passe",
            name="password",
            datatype="GPStringHidden",
            parameterType="Required",
            direction="Input",
        )
        p_ws = arcpy.Parameter(
            displayName="Workspace cible",
            name="workspace",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        p_grp = arcpy.Parameter(
            displayName="Créer / mettre à jour un Layer Group",
            name="create_layer_group",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_grp.value = False
        p_grp_name = arcpy.Parameter(
            displayName="Nom du Layer Group (optionnel)",
            name="layer_group_name",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )
        return [p_layers, p_url, p_user, p_pass, p_ws, p_grp, p_grp_name]

    def execute(self, parameters: list[arcpy.Parameter], _messages: Any) -> None:
        active_map = arcgis_adapter.get_active_map()
        layers = arcgis_adapter.resolve_layers(parameters[0].values, map_obj=active_map, include_rasters=True)
        if not layers:
            raise ValueError("Aucune couche trouvée à publier vers GeoServer.")

        gs_cfg = GeoServerConfig(
            url=parameters[1].valueAsText or "",
            username=parameters[2].valueAsText or "admin",
            password=parameters[3].valueAsText or "",
            workspace=(parameters[4].valueAsText or "").strip(),
            non_destructive=True,
        )
        create_grp = bool(parameters[5].value)
        grp_name = (parameters[6].valueAsText or getattr(active_map, "name", "") or "arcgis_group").strip()

        by_id: dict[str, Any] = {}
        fallback_crs = arcgis_adapter.get_map_crs_authid(active_map)
        specs = arcgis_adapter.build_layer_specs(layers, fallback_crs=fallback_crs)
        for spec, lyr in zip(specs, layers):
            by_id[spec.layer_id] = lyr
            if spec.source_type == "raster":
                spec.local_path = arcgis_adapter.export_raster_to_geotiff(lyr, tempfile.gettempdir(), spec.published_name)

        def _gpkg_exporter(spec: Any, tmp_dir: str) -> str:
            return arcgis_adapter.export_layer_to_geopackage(by_id[spec.layer_id], tmp_dir, spec.published_name)

        arcpy.SetProgressor("step", "Publication vers GeoServer...", 0, max(1, len(specs)), 1)
        try:
            with GeoServerClient(gs_cfg) as client:
                mgr = SyncManager(client)
                report = mgr.publish_project(
                    layers=specs,
                    workspace=gs_cfg.workspace,
                    mode="geopackage",
                    gpkg_exporter=_gpkg_exporter,
                    create_layer_group=create_grp,
                    layer_group_name=grp_name,
                    on_progress=lambda idx, _tot, msg: (
                        arcpy.SetProgressorLabel(msg),
                        arcpy.SetProgressorPosition(idx),
                    ),
                )
            for res in report.results:
                if res.status == "error":
                    arcpy.AddWarning(f"[{res.layer_name}] Erreur : {res.message}")
                else:
                    arcpy.AddMessage(f"[{res.layer_name}] {res.status} -> {res.wms_preview_url or res.datastore}")
            arcpy.AddMessage(
                f"Terminé : {report.success_count} publiée(s), {report.error_count} erreur(s) en {report.elapsed_s:.1f}s."
            )
        finally:
            arcpy.ResetProgressor()


class PublishToGeoNode:
    """Publish active ArcGIS Pro layers + SLD 1.1 styles to a GeoNode portal (API v2)."""

    def __init__(self) -> None:
        self.label = "5. Publier vers GeoNode (API v2)"
        self.description = "Envoie vos couches GeoPackage/GeoTIFF et styles SLD vers GeoNode (API v2)."
        self.canRunInBackground = False

    def getParameterInfo(self) -> list[arcpy.Parameter]:
        p_layers = arcpy.Parameter(
            displayName="Couches à publier (vide = couches visibles de la carte active)",
            name="layers",
            datatype=["GPLayer", "GPString"],
            parameterType="Optional",
            direction="Input",
            multiValue=True,
        )
        p_url = arcpy.Parameter(
            displayName="URL GeoNode (ex. https://mon-portail-geonode.org)",
            name="geonode_url",
            datatype="GPString",
            parameterType="Required",
            direction="Input",
        )
        p_user = arcpy.Parameter(
            displayName="Utilisateur",
            name="username",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )
        p_secret = arcpy.Parameter(
            displayName="Mot de passe ou Token API",
            name="secret",
            datatype="GPStringHidden",
            parameterType="Required",
            direction="Input",
        )
        p_bearer = arcpy.Parameter(
            displayName="Utiliser le secret comme Bearer Token OAuth2/API",
            name="use_bearer",
            datatype="GPBoolean",
            parameterType="Optional",
            direction="Input",
        )
        p_bearer.value = False
        p_abs = arcpy.Parameter(
            displayName="Résumé (métadonnées)",
            name="abstract",
            datatype="GPString",
            parameterType="Optional",
            direction="Input",
        )
        return [p_layers, p_url, p_user, p_secret, p_bearer, p_abs]

    def execute(self, parameters: list[arcpy.Parameter], _messages: Any) -> None:
        active_map = arcgis_adapter.get_active_map()
        layers = arcgis_adapter.resolve_layers(parameters[0].values, map_obj=active_map, include_rasters=True)
        if not layers:
            raise ValueError("Aucune couche trouvée à publier vers GeoNode.")

        use_bearer = bool(parameters[4].value)
        secret = (parameters[3].valueAsText or "").strip()
        gn_cfg = GeoNodeConfig(
            url=parameters[1].valueAsText or "",
            username="" if use_bearer else (parameters[2].valueAsText or ""),
            password="" if use_bearer else secret,
            api_token=secret if use_bearer else "",
        )
        abstract = (parameters[5].valueAsText or "").strip()

        specs = arcgis_adapter.build_layer_specs(layers, fallback_crs=arcgis_adapter.get_map_crs_authid(active_map))
        client = GeoNodeClient(gn_cfg)
        ok_conn, conn_msg = client.test_connection()
        if not ok_conn:
            raise RuntimeError(conn_msg)

        arcpy.SetProgressor("step", "Publication vers GeoNode API v2...", 0, len(specs), 1)
        try:
            with tempfile.TemporaryDirectory(prefix="geosync_gn_") as tmp_dir:
                for idx, (spec, lyr) in enumerate(zip(specs, layers), start=1):
                    arcpy.SetProgressorLabel(f"GeoNode : envoi de {spec.name} ({idx}/{len(specs)})...")
                    arcpy.SetProgressorPosition(idx - 1)
                    src_file = (
                        arcgis_adapter.export_raster_to_geotiff(lyr, tmp_dir, spec.published_name)
                        if spec.source_type == "raster"
                        else arcgis_adapter.export_layer_to_geopackage(lyr, tmp_dir, spec.published_name)
                    )
                    sld_to_send = spec.style_sld
                    if sld_to_send:
                        sld_to_send = StyleEngine().prepare_sld(
                            raw_sld_xml=sld_to_send,
                            published_name=spec.published_name,
                            sld_version="1.1.0",
                            layer_opacity=spec.opacity,
                            standalone_sld=True,
                        ).sld_xml
                    res = client.upload_dataset(
                        file_path=src_file,
                        title=spec.name,
                        sld_xml=sld_to_send,
                        abstract=abstract,
                        poll_timeout_s=45.0,
                    )
                    if res.status == "error":
                        arcpy.AddWarning(f"[{spec.name}] Erreur : {res.message}")
                    else:
                        arcpy.AddMessage(f"[{spec.name}] {res.status} -> {res.dataset_url or res.message}")
                    arcpy.SetProgressorPosition(idx)
        finally:
            arcpy.ResetProgressor()
