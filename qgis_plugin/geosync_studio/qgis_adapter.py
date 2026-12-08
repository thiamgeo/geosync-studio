"""QGIS adapter bridging PyQGIS (projects, layers, auth, export) with geosync_core."""

from __future__ import annotations

import base64
import logging
import os
import tempfile
from pathlib import Path
from typing import Iterable

_logger = logging.getLogger(__name__)

from qgis.core import (
    QgsApplication,
    QgsAuthMethodConfig,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsDataSourceUri,
    QgsFillSymbol,
    QgsGraduatedSymbolRenderer,
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsLineSymbol,
    QgsMapLayer,
    QgsMarkerSymbol,
    QgsProject,
    QgsProviderRegistry,
    QgsRasterLayer,
    QgsRuleBasedRenderer,
    QgsSingleSymbolRenderer,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsVectorLayerExporter,
    QgsVectorLayerSimpleLabeling,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QBuffer, QIODevice, QSettings, QSize

from geosync_core.models import (
    CloudflareConfig,
    DiagnosticIssue,
    GeoNodeConfig,
    GeoServerConfig,
    LayerSpec,
    PostGISConfig,
)
from geosync_core.postgis_inspector import PostGISInspector, sanitize_identifier


SETTINGS_PREFIX = "GeoSyncStudio"
_MEM_PASSWORD_CACHE: dict[str, str] = {}


def save_geoserver_settings(gs_config: GeoServerConfig) -> None:
    """Persist GeoServer URL, username, workspace, and password safely."""
    settings = QSettings()
    settings.setValue(f"{SETTINGS_PREFIX}/geoserver_url", gs_config.normalized_url())
    settings.setValue(f"{SETTINGS_PREFIX}/geoserver_user", gs_config.username)
    settings.setValue(f"{SETTINGS_PREFIX}/geoserver_workspace", gs_config.workspace)
    settings.setValue(f"{SETTINGS_PREFIX}/non_destructive", bool(gs_config.non_destructive))

    auth_id = str(settings.value(f"{SETTINGS_PREFIX}/geoserver_authcfg", "") or "")
    if gs_config.password:
        _MEM_PASSWORD_CACHE["geoserver"] = gs_config.password
        stored_id = _store_password_in_auth_manager(
            auth_id=auth_id,
            name="GeoSync Studio GeoServer",
            username=gs_config.username,
            password=gs_config.password,
        )
        if stored_id:
            settings.setValue(f"{SETTINGS_PREFIX}/geoserver_authcfg", stored_id)


def load_geoserver_settings() -> GeoServerConfig:
    """Load saved GeoServer settings without triggering blocking auth dialogs."""
    settings = QSettings()
    url = str(settings.value(f"{SETTINGS_PREFIX}/geoserver_url", "http://localhost:8080/geoserver") or "http://localhost:8080/geoserver")
    user = str(settings.value(f"{SETTINGS_PREFIX}/geoserver_user", "admin") or "admin")
    ws = str(settings.value(f"{SETTINGS_PREFIX}/geoserver_workspace", "") or "")
    non_destr = str(settings.value(f"{SETTINGS_PREFIX}/non_destructive", "true")).lower() != "false"
    auth_id = str(settings.value(f"{SETTINGS_PREFIX}/geoserver_authcfg", "") or "")

    password = _MEM_PASSWORD_CACHE.get("geoserver", "")
    if not password and auth_id:
        _, resolved_pw = resolve_authcfg(auth_id)
        if resolved_pw:
            password = resolved_pw

    return GeoServerConfig(
        url=url,
        username=user,
        password=password,
        workspace=ws,
        non_destructive=non_destr,
    )


def save_data_mode_settings(mode: str, pg_conn_name: str, import_local: bool) -> None:
    settings = QSettings()
    settings.setValue(f"{SETTINGS_PREFIX}/data_mode", mode)
    settings.setValue(f"{SETTINGS_PREFIX}/pg_conn_name", pg_conn_name)
    settings.setValue(f"{SETTINGS_PREFIX}/import_local_to_postgis", bool(import_local))


def load_data_mode_settings() -> tuple[str, str, bool]:
    settings = QSettings()
    mode = str(settings.value(f"{SETTINGS_PREFIX}/data_mode", "geopackage") or "geopackage")
    pg_conn = str(settings.value(f"{SETTINGS_PREFIX}/pg_conn_name", "") or "")
    import_local = str(settings.value(f"{SETTINGS_PREFIX}/import_local_to_postgis", "false")).lower() == "true"
    return mode, pg_conn, import_local


def _store_password_in_auth_manager(
    auth_id: str,
    name: str,
    username: str,
    password: str,
) -> str:
    """Store Basic auth credentials in QgsAuthManager when unlocked; never prompt modally."""
    try:
        auth_mgr = QgsApplication.authManager()
        if auth_mgr is None or auth_mgr.isDisabled():
            return ""
        # Avoid forcing a blocking master password dialog if not already unlocked
        if not auth_mgr.masterPasswordIsSet():
            return ""
        cfg = QgsAuthMethodConfig("Basic")
        cfg.setName(name)
        cfg.setConfig("username", username)
        cfg.setConfig("password", password)
        if auth_id and auth_mgr.configIds() and auth_id in auth_mgr.configIds():
            cfg.setId(auth_id)
            if auth_mgr.updateAuthenticationConfig(cfg):
                return cfg.id()
        if auth_mgr.storeAuthenticationConfig(cfg):
            return cfg.id()
    except Exception:
        return ""
    return ""


def resolve_authcfg(authcfg_id: str, interactive: bool = False) -> tuple[str, str]:
    """Resolve (username, password) from a QGIS QgsAuthManager config ID.

    When interactive=False (startup / background refresh), returns ("", "") if
    the master password is not already unlocked in memory so QGIS never pops up
    a blocking modal dialog.
    """
    if not authcfg_id:
        return "", ""
    try:
        auth_mgr = QgsApplication.authManager()
        if auth_mgr is None or auth_mgr.isDisabled():
            return "", ""
        if not auth_mgr.masterPasswordIsSet():
            if not interactive:
                return "", ""
            if not auth_mgr.setMasterPassword(False):
                return "", ""
        existing_ids = set(auth_mgr.configIds() or [])
        if authcfg_id not in existing_ids:
            return "", ""
        cfg = QgsAuthMethodConfig()
        ok = auth_mgr.loadAuthenticationConfig(authcfg_id, cfg, True)
        if not ok:
            return "", ""
        return str(cfg.config("username") or ""), str(cfg.config("password") or "")
    except Exception:
        return "", ""


def list_qgis_postgres_connections(
    resolve_passwords: bool = False,
    interactive: bool = False,
) -> list[PostGISConfig]:
    """Return all PostgreSQL connections configured in QGIS Browser/QSettings."""
    results: list[PostGISConfig] = []
    try:
        md = QgsProviderRegistry.instance().providerMetadata("postgres")
        if md is None:
            return results
        conns = md.connections()
    except Exception:
        return results

    for conn_name, conn in conns.items():
        try:
            uri = QgsDataSourceUri(conn.uri())
            authcfg_id = str(uri.authConfigId() or "")
            username = str(uri.username() or "")
            password = str(uri.password() or "")
            if resolve_passwords and authcfg_id:
                res_user, res_pw = resolve_authcfg(authcfg_id, interactive=interactive)
                if res_user and not username:
                    username = res_user
                if res_pw and not password:
                    password = res_pw

            port_str = str(uri.port() or "5432")
            port = int(port_str) if port_str.isdigit() else 5432
            results.append(
                PostGISConfig(
                    name=str(conn_name),
                    host=str(uri.host() or "localhost"),
                    port=port,
                    database=str(uri.database() or ""),
                    schema=str(uri.schema() or "public"),
                    username=username,
                    password=password,
                    authcfg_id=authcfg_id,
                )
            )
        except Exception as exc:
            _logger.debug("Skipping PostgreSQL connection %s: %s", conn_name, exc)
            continue
    return results


def detect_project_postgis_connections() -> list[dict]:
    """Inspect active QGIS project layers and group PostGIS layers by database."""
    saved_conns = list_qgis_postgres_connections(resolve_passwords=False)
    by_db: dict[tuple[str, int, str], dict] = {}

    for layer in QgsProject.instance().mapLayers().values():
        if not isinstance(layer, QgsVectorLayer) or layer.providerType() != "postgres":
            continue
        uri = QgsDataSourceUri(layer.source())
        host = str(uri.host() or "localhost")
        port_str = str(uri.port() or "5432")
        port = int(port_str) if port_str.isdigit() else 5432
        db = str(uri.database() or "")
        key = (host, port, db)
        if key not in by_db:
            matching_conn = next(
                (
                    c.name
                    for c in saved_conns
                    if c.database == db and (c.host or "localhost") == host and int(c.port) == port
                ),
                "",
            )
            by_db[key] = {
                "host": host,
                "port": port,
                "database": db,
                "layer_count": 0,
                "connection_name": matching_conn,
            }
        by_db[key]["layer_count"] += 1

    return list(by_db.values())


def _iter_tree_layers(node, group_path: list[str]) -> Iterable[tuple[QgsMapLayer, list[str], bool]]:
    for child in node.children():
        if isinstance(child, QgsLayerTreeGroup):
            yield from _iter_tree_layers(child, group_path + [child.name()])
        elif isinstance(child, QgsLayerTreeLayer):
            layer = child.layer()
            if layer is not None:
                yield layer, group_path, bool(child.isVisible())


def get_qgis_svg_paths() -> list[str]:
    """Return QGIS SVG symbol search directories."""
    try:
        return [str(p) for p in QgsApplication.svgPaths() if p]
    except Exception:
        return []


def get_history_dir() -> str:
    """Return persistent directory for GeoSync Studio SLD revision history."""
    try:
        base = QgsApplication.qgisSettingsDirPath()
        if base:
            return str(Path(base) / "geosync_studio" / "history")
    except Exception as exc:
        _logger.debug("Unable to resolve qgisSettingsDirPath for history: %s", exc)
    return str(Path(tempfile.gettempdir()) / "geosync_studio" / "history")


def get_layer_opacity(layer_id: str) -> float:
    """Return current opacity [0.0..1.0] for a QGIS layer."""
    try:
        layer = QgsProject.instance().mapLayer(layer_id)
        if layer is not None and layer.isValid():
            return float(layer.opacity())
    except Exception as exc:
        _logger.debug("Unable to read opacity for layer %s: %s", layer_id, exc)
    return 1.0


def extract_project_layers() -> list[LayerSpec]:
    """Extract publishable vector & raster layers from the active QGIS project in visual order."""
    specs: list[LayerSpec] = []
    root = QgsProject.instance().layerTreeRoot()

    for layer, group_path, visible in _iter_tree_layers(root, []):
        if not layer.isValid():
            continue
        crs_authid = layer.crs().authid() if layer.crs().isValid() else ""
        pub_name = sanitize_identifier(layer.name())
        opacity = 1.0
        try:
            opacity = float(layer.opacity())
        except Exception:
            opacity = 1.0

        if isinstance(layer, QgsVectorLayer):
            provider = layer.providerType()
            geom_type = QgsWkbTypes.displayString(layer.wkbType())
            feat_count = int(layer.featureCount())

            if provider == "postgres":
                uri = QgsDataSourceUri(layer.source())
                port_str = str(uri.port() or "5432")
                specs.append(
                    LayerSpec(
                        layer_id=layer.id(),
                        name=layer.name(),
                        published_name=pub_name,
                        source_type="postgis",
                        crs_authid=crs_authid,
                        geometry_type=geom_type,
                        feature_count=feat_count,
                        is_postgis=True,
                        pg_host=str(uri.host() or "localhost"),
                        pg_port=int(port_str) if port_str.isdigit() else 5432,
                        pg_database=str(uri.database() or ""),
                        pg_schema=str(uri.schema() or "public"),
                        pg_table=str(uri.table() or ""),
                        pg_geom_column=str(uri.geometryColumn() or "geom"),
                        pg_pk_column=str(uri.keyColumn() or ""),
                        pg_authcfg=str(uri.authConfigId() or ""),
                        opacity=opacity,
                        group_path=list(group_path),
                        visible=visible,
                        selected=visible,
                    )
                )
            else:
                src_type = "memory" if provider == "memory" else "vector_file"
                local_path = layer.source().split("|")[0] if provider != "memory" else ""
                specs.append(
                    LayerSpec(
                        layer_id=layer.id(),
                        name=layer.name(),
                        published_name=pub_name,
                        source_type=src_type,
                        crs_authid=crs_authid,
                        geometry_type=geom_type,
                        feature_count=feat_count,
                        is_postgis=False,
                        local_path=local_path,
                        opacity=opacity,
                        group_path=list(group_path),
                        visible=visible,
                        selected=visible,
                    )
                )

        elif isinstance(layer, QgsRasterLayer):
            # Skip remote web tile/WMS layers (xyz, wms, arcgismapserver, etc.)
            provider = layer.providerType()
            if provider != "gdal":
                continue
            local_path = layer.source().split("|")[0]
            if not os.path.isfile(local_path):
                continue
            specs.append(
                LayerSpec(
                    layer_id=layer.id(),
                    name=layer.name(),
                    published_name=pub_name,
                    source_type="raster",
                    crs_authid=crs_authid,
                    geometry_type="Raster",
                    feature_count=-1,
                    is_postgis=False,
                    local_path=local_path,
                    opacity=opacity,
                    group_path=list(group_path),
                    visible=visible,
                    selected=visible,
                )
            )

    return specs


def export_layer_sld(layer_id: str) -> tuple[str, str]:
    """Export a QGIS layer's symbology/labels as SLD XML and detect version."""
    layer = QgsProject.instance().mapLayer(layer_id)
    if layer is None:
        return "", "1.1.0"

    fd, tmp_path = tempfile.mkstemp(suffix=".sld", prefix="geosync_sld_")
    os.close(fd)
    try:
        err_msg, ok = layer.saveSldStyle(tmp_path)
        if not ok or not os.path.isfile(tmp_path):
            return "", "1.1.0"
        with open(tmp_path, "r", encoding="utf-8", errors="replace") as fh:
            xml = fh.read()
        sld_version = "1.1.0" if ('version="1.1.0"' in xml or "http://www.opengis.net/se" in xml) else "1.0.0"
        return xml, sld_version
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def export_layer_to_geopackage(layer_id: str, out_dir: str, table_name: str) -> str:
    """Export a QGIS vector layer to a clean UTF-8 GeoPackage file."""
    layer = QgsProject.instance().mapLayer(layer_id)
    if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
        raise ValueError(f"Couche vectorielle introuvable ou invalide pour export GeoPackage : {layer_id}")

    safe_table = sanitize_identifier(table_name)
    gpkg_path = os.path.join(out_dir, f"{safe_table}.gpkg")

    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = safe_table
    options.fileEncoding = "UTF-8"
    options.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile

    res = QgsVectorFileWriter.writeAsVectorFormatV3(
        layer,
        gpkg_path,
        QgsProject.instance().transformContext(),
        options,
    )
    err_code = res[0]
    err_msg = res[1] if len(res) > 1 else ""
    if err_code != QgsVectorFileWriter.WriterError.NoError:
        raise RuntimeError(f"Échec export GeoPackage ({safe_table}) : {err_msg}")
    return gpkg_path


def import_local_layer_to_postgis(
    layer_id: str,
    pg_config: PostGISConfig,
    table_name: str,
) -> None:
    """Import a non-PostGIS vector layer into PostGIS safely (no blind overwrite)."""
    layer = QgsProject.instance().mapLayer(layer_id)
    if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
        raise ValueError(f"Couche vectorielle introuvable ou invalide pour import PostGIS : {layer_id}")

    safe_table = sanitize_identifier(table_name)
    schema = pg_config.schema or "public"
    if PostGISInspector().table_exists(pg_config, schema, safe_table):
        raise RuntimeError(
            f"La table '{schema}.{safe_table}' existe déjà dans '{pg_config.database}'. "
            "Import annulé pour éviter toute perte de données."
        )

    uri = QgsDataSourceUri()
    uri.setConnection(
        pg_config.host or "localhost",
        str(pg_config.port or 5432),
        pg_config.database,
        pg_config.username,
        pg_config.password,
    )
    uri.setDataSource(schema, safe_table, "geom", "", "")

    err, err_msg = QgsVectorLayerExporter.exportLayer(
        layer,
        uri.uri(False),
        "postgres",
        layer.crs(),
        False,
        {"overwrite": False},
    )
    if err != QgsVectorLayerExporter.ExportError.NoError:
        raise RuntimeError(f"Import PostGIS échoué pour '{safe_table}' : {err_msg}")


def apply_diagnostic_fix(
    issue: DiagnosticIssue,
    layers: list[LayerSpec],
) -> tuple[bool, str]:
    """Apply an automatic fix for a fixable DiagnosticIssue."""
    if issue.fix_action == "assign_project_crs":
        proj_crs = QgsProject.instance().crs()
        if not proj_crs.isValid():
            proj_crs = QgsCoordinateReferenceSystem("EPSG:4326")
        layer = QgsProject.instance().mapLayer(issue.layer_id)
        if layer is None:
            return False, "Couche introuvable dans le projet."
        layer.setCrs(proj_crs)
        for spec in layers:
            if spec.layer_id == issue.layer_id:
                spec.crs_authid = proj_crs.authid()
        return True, f"SCR {proj_crs.authid()} attribué à '{layer.name()}'."

    if issue.fix_action == "sanitize_name":
        for spec in layers:
            if spec.layer_id == issue.layer_id:
                spec.published_name = sanitize_identifier(spec.published_name or spec.name)
                return True, f"Nom publié sanitisé en '{spec.published_name}'."
        return False, "Couche introuvable."

    if issue.fix_action == "deduplicate_names":
        seen: dict[str, int] = {}
        changed = False
        for spec in layers:
            if not spec.selected:
                continue
            base = sanitize_identifier(spec.published_name or spec.name)
            if base in seen:
                seen[base] += 1
                spec.published_name = f"{base}_{seen[base]}"
                changed = True
            else:
                seen[base] = 1
                spec.published_name = base
        return changed, "Noms en double dédupliqués." if changed else "Aucun doublon détecté."

    return False, "Action de correction non prise en charge."


def save_cloudflare_settings(cfg: CloudflareConfig) -> None:
    """Persist Cloudflare Pages credentials without forcing blocking auth popups."""
    settings = QSettings()
    settings.setValue(f"{SETTINGS_PREFIX}/cf_account_id", (cfg.account_id or "").strip())
    settings.setValue(f"{SETTINGS_PREFIX}/cf_project_name", (cfg.project_name or "").strip())

    auth_id = str(settings.value(f"{SETTINGS_PREFIX}/cf_authcfg", "") or "")
    token = (cfg.api_token or "").strip()
    if token:
        _MEM_PASSWORD_CACHE["cloudflare_token"] = token
        stored_id = _store_password_in_auth_manager(
            auth_id=auth_id,
            name="GeoSync Studio Cloudflare",
            username="cloudflare_api_token",
            password=token,
        )
        if stored_id:
            settings.setValue(f"{SETTINGS_PREFIX}/cf_authcfg", stored_id)


def load_cloudflare_settings() -> CloudflareConfig:
    """Load saved Cloudflare Pages settings cleanly."""
    settings = QSettings()
    account_id = str(settings.value(f"{SETTINGS_PREFIX}/cf_account_id", "") or "")
    project_name = str(settings.value(f"{SETTINGS_PREFIX}/cf_project_name", "") or "")
    auth_id = str(settings.value(f"{SETTINGS_PREFIX}/cf_authcfg", "") or "")

    token = _MEM_PASSWORD_CACHE.get("cloudflare_token", "")
    if not token and auth_id:
        _, resolved = resolve_authcfg(auth_id, interactive=False)
        if resolved:
            token = resolved

    return CloudflareConfig(
        api_token=token,
        account_id=account_id,
        project_name=project_name,
    )


def save_cloudflare_last_url(url: str) -> None:
    """Persist the last deployed Cloudflare Pages URL across sessions and mode switches."""
    settings = QSettings()
    settings.setValue(f"{SETTINGS_PREFIX}/cf_last_url", (url or "").strip())


def load_cloudflare_last_url() -> str:
    """Return the last persisted Cloudflare Pages URL, if any."""
    return str(QSettings().value(f"{SETTINGS_PREFIX}/cf_last_url", "") or "").strip()


def get_webgis_build_dir() -> str:
    """Return persistent local directory for building and serving WebGIS bundles."""
    try:
        base = QgsApplication.qgisSettingsDirPath()
        if base:
            out = Path(base) / "geosync_studio" / "webgis_dist"
            out.mkdir(parents=True, exist_ok=True)
            return str(out)
    except Exception as exc:
        _logger.debug("Unable to resolve qgisSettingsDirPath for WebGIS build dir: %s", exc)
    out = Path(tempfile.gettempdir()) / "geosync_studio" / "webgis_dist"
    out.mkdir(parents=True, exist_ok=True)
    return str(out)


def get_project_title() -> str:
    """Return human-friendly active QGIS project title or filename stem."""
    proj = QgsProject.instance()
    title = (proj.title() or "").strip()
    if title:
        return title
    base = (proj.baseName() or "").strip()
    return base or "Carte Interactive QGIS"


def get_layer_wgs84_bounds(layer_id: str) -> list[float] | None:
    """Return [minx, miny, maxx, maxy] in EPSG:4326 clamped to WebMercator bounds."""
    layer = QgsProject.instance().mapLayer(layer_id)
    if layer is None or not layer.isValid():
        return None
    extent = layer.extent()
    if extent.isEmpty() or extent.isNull():
        return None
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")
    src_crs = layer.crs()
    if src_crs.isValid() and src_crs != wgs84:
        try:
            xform = QgsCoordinateTransform(src_crs, wgs84, QgsProject.instance())
            extent = xform.transformBoundingBox(extent)
        except Exception:
            return None

    minx = max(-180.0, min(180.0, float(extent.xMinimum())))
    miny = max(-85.0, min(85.0, float(extent.yMinimum())))
    maxx = max(-180.0, min(180.0, float(extent.xMaximum())))
    maxy = max(-85.0, min(85.0, float(extent.yMaximum())))
    if minx > maxx or miny > maxy:
        return None
    return [round(minx, 6), round(miny, 6), round(maxx, 6), round(maxy, 6)]


def get_layer_field_names(layer_id: str) -> list[str]:
    """Return attribute field names for a vector layer without running a file export."""
    layer = QgsProject.instance().mapLayer(layer_id)
    if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
        return []
    return [f.name() for f in layer.fields()]


def export_layer_to_geojson(
    layer_id: str,
    out_path: str,
    precision: int = 5,
) -> tuple[str, list[float] | None, list[str]]:
    """Export a QGIS vector layer reprojected to EPSG:4326 GeoJSON.

    Returns (out_path, wgs84_bounds, field_names).
    """
    layer = QgsProject.instance().mapLayer(layer_id)
    if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
        raise ValueError(f"Couche vectorielle introuvable ou invalide pour GeoJSON : {layer_id}")

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")

    eff_precision = int(precision)
    if eff_precision >= 5:
        try:
            if layer.featureCount() > 50000:
                eff_precision = 4
        except Exception as exc:
            _logger.debug("Unable to read featureCount for %s: %s", layer_id, exc)

    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GeoJSON"
    options.fileEncoding = "UTF-8"
    options.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile
    options.layerOptions = [f"COORDINATE_PRECISION={eff_precision}", "RFC7946=YES"]
    options.ct = QgsCoordinateTransform(layer.crs(), wgs84, QgsProject.instance())

    res = QgsVectorFileWriter.writeAsVectorFormatV3(
        layer,
        str(dest),
        QgsProject.instance().transformContext(),
        options,
    )
    err_code = res[0]
    err_msg = res[1] if len(res) > 1 else ""
    if err_code != QgsVectorFileWriter.WriterError.NoError:
        raise RuntimeError(f"Échec export GeoJSON ({layer.name()}) : {err_msg}")

    bounds = get_layer_wgs84_bounds(layer_id)
    fields = [f.name() for f in layer.fields()]
    return str(dest), bounds, fields


_HATCH_BRUSH_STYLES = {
    "horizontal",
    "vertical",
    "cross",
    "b_diagonal",
    "f_diagonal",
    "diagonal_x",
    "dense1",
    "dense2",
    "dense3",
    "dense4",
    "dense5",
    "dense6",
    "dense7",
}

_MARKER_NAME_MAP = {
    "circle": "circle",
    "square": "square",
    "rectangle": "square",
    "diamond": "diamond",
    "triangle": "triangle",
    "equilateral_triangle": "triangle",
    "star": "star",
    "cross": "cross",
    "cross_fill": "cross",
    "cross2": "x",
    "pentagon": "pentagon",
    "hexagon": "hexagon",
}

_HOLLOW_MARKER_NAMES = {"cross", "cross2", "line"}


def _qgis_width_to_px(width_val: object, unit: str = "MM", min_px: float = 0.0) -> float:
    """Convert a QGIS size/width measurement to MapLibre CSS pixels."""
    try:
        val = float(width_val or 0.0)
    except (TypeError, ValueError):
        return 0.0 if min_px <= 0.0 else min_px
    if val <= 0.0:
        return 0.0 if min_px <= 0.0 else min_px
    u = str(unit or "MM").strip().lower()
    if u in ("pixel", "px"):
        px = val
    elif u in ("point", "pt"):
        px = val * 1.333
    elif u in ("inch", "in"):
        px = val * 96.0
    elif "meter" in u:
        px = max(1.5, min(6.0, val))
    else:
        px = val * 3.5
    return round(max(min_px, px), 2)


def _parse_qgis_color(raw: object, fallback_hex: str = "#3B82F6") -> tuple[str, float]:
    """Parse a QGIS color string ('r,g,b,a,...' or '#rrggbb') or QColor into (hex, alpha)."""
    if raw is None:
        return fallback_hex, 1.0
    if hasattr(raw, "isValid"):
        try:
            if raw.isValid():
                return raw.name(), round(float(raw.alphaF()), 3)
        except Exception as exc:
            _logger.debug("Unable to read QColor object: %s", exc)
        return fallback_hex, 1.0
    text = str(raw).strip()
    if not text:
        return fallback_hex, 1.0
    if text.startswith("#"):
        if len(text) == 9:
            try:
                alpha = round(int(text[7:9], 16) / 255.0, 3)
                return text[:7], alpha
            except ValueError:
                return fallback_hex, 1.0
        return text[:7], 1.0
    parts = [p.strip() for p in text.split(",")]
    if len(parts) >= 3:
        try:
            r = max(0, min(255, int(float(parts[0]))))
            g = max(0, min(255, int(float(parts[1]))))
            b = max(0, min(255, int(float(parts[2]))))
            a = max(0, min(255, int(float(parts[3])))) if len(parts) >= 4 else 255
            return f"#{r:02x}{g:02x}{b:02x}", round(a / 255.0, 3)
        except (TypeError, ValueError) as exc:
            _logger.debug("Unable to parse numeric QGIS color '%s': %s", text, exc)
    return fallback_hex, 1.0


def _qgis_dash_array(
    style_name: object,
    use_custom_dash: object = "0",
    custom_dash: object = "",
    stroke_width_px: float = 1.5,
) -> list[float] | None:
    """Map QGIS pen dash style / customdash into a MapLibre line-dasharray list."""
    if str(use_custom_dash or "0").strip() in ("1", "true", "True") and custom_dash:
        segs: list[float] = []
        denom = max(1.0, float(stroke_width_px or 1.5))
        for tok in str(custom_dash).split(";"):
            try:
                val_mm = float(tok.strip())
                if val_mm > 0.0:
                    segs.append(max(0.5, round((val_mm * 3.5) / denom, 2)))
            except (TypeError, ValueError):
                continue
        if len(segs) >= 2 and any(x > 0.0 for x in segs):
            return segs

    s = str(style_name or "solid").strip().lower().replace("_", " ")
    mapping = {
        "dash": [5.0, 2.5],
        "dash line": [5.0, 2.5],
        "dot": [1.2, 2.2],
        "dot line": [1.2, 2.2],
        "dash dot": [5.0, 2.2, 1.2, 2.2],
        "dash dot line": [5.0, 2.2, 1.2, 2.2],
        "dash dot dot": [5.0, 2.2, 1.2, 2.2, 1.2, 2.2],
        "dash dot dot line": [5.0, 2.2, 1.2, 2.2, 1.2, 2.2],
    }
    return mapping.get(s)


def _qgis_cap_join(props: dict) -> tuple[str, str]:
    """Extract MapLibre line-cap and line-join strings from symbol layer properties."""
    raw_cap = str(props.get("capstyle", "round") or "round").strip().lower()
    raw_join = str(props.get("joinstyle", "round") or "round").strip().lower()
    cap = {"flat": "butt", "square": "square"}.get(raw_cap, "round")
    join = {"bevel": "bevel", "miter": "miter"}.get(raw_join, "round")
    return cap, join


def _render_symbol_legend_icon(symbol) -> str:
    """Render QGIS native 36x24 symbol preview image into a compact base64 PNG data URI."""
    try:
        if symbol is None or not hasattr(symbol, "asImage"):
            return ""
        img = symbol.asImage(QSize(36, 24))
        if img is None or img.isNull():
            return ""
        buf = QBuffer()
        open_mode_enum = getattr(QIODevice, "OpenModeFlag", QIODevice)
        write_only = getattr(open_mode_enum, "WriteOnly")
        if not buf.open(write_only):
            return ""
        ok = img.save(buf, "PNG")
        raw = bytes(buf.data())
        buf.close()
        if not ok or not raw:
            return ""
        return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    except Exception as exc:
        _logger.debug("Unable to render legend icon for symbol: %s", exc)
        return ""


def _read_symbol_layer_color(sl, prop_keys: tuple[str, ...], fallback_hex: str, accessor: str = "color") -> tuple[str, float]:
    """Read color + alpha from either symbol layer accessor method or properties dict."""
    try:
        fn = getattr(sl, accessor, None)
        if callable(fn):
            qcol = fn()
            if qcol is not None and qcol.isValid():
                return qcol.name(), round(float(qcol.alphaF()), 3)
    except Exception as exc:
        _logger.debug("Unable to call symbol layer %s(): %s", accessor, exc)
    try:
        props = sl.properties() if hasattr(sl, "properties") else {}
        for key in prop_keys:
            if key in props and props[key]:
                return _parse_qgis_color(props[key], fallback_hex)
    except Exception as exc:
        _logger.debug("Unable to read color property %s: %s", prop_keys, exc)
    return fallback_hex, 1.0


def _symbol_to_maplibre_dict(symbol) -> dict:
    """Extract faithful fill/stroke/dash/pattern/marker/legend-icon spec from a QgsSymbol."""
    defaults: dict = {
        "fill_color": "#3B82F6",
        "fill_opacity": 0.78,
        "has_fill": True,
        "stroke_color": "#1E3A8A",
        "stroke_width": 1.4,
        "stroke_opacity": 1.0,
        "has_stroke": True,
        "line_dash": None,
        "line_cap": "round",
        "line_join": "round",
        "fill_pattern": "",
        "pattern_color": "#3B82F6",
        "pattern_opacity": 1.0,
        "pattern_angle": 45.0,
        "pattern_spacing": 8.0,
        "pattern_width": 1.5,
        "marker_shape": "circle",
        "radius": 6.0,
        "legend_icon": "",
    }
    if symbol is None:
        return defaults

    try:
        sym_op = float(symbol.opacity())
    except Exception as exc:
        _logger.debug("Unable to read symbol opacity: %s", exc)
        sym_op = 1.0

    enabled_layers = []
    try:
        cnt = int(symbol.symbolLayerCount()) if hasattr(symbol, "symbolLayerCount") else 0
        for idx in range(cnt):
            sl = symbol.symbolLayer(idx)
            if sl is None:
                continue
            if hasattr(sl, "enabled") and not sl.enabled():
                continue
            enabled_layers.append(sl)
    except Exception as exc:
        _logger.debug("Unable to enumerate symbol layers: %s", exc)

    try:
        is_line = isinstance(symbol, QgsLineSymbol)
        is_marker = isinstance(symbol, QgsMarkerSymbol)
        if not is_line and not is_marker and hasattr(symbol, "type"):
            sym_type = int(symbol.type())
            is_marker = sym_type == 0
            is_line = sym_type == 1
    except Exception as exc:
        _logger.debug("Unable to detect symbol type: %s", exc)
        is_line = False
        is_marker = False

    if is_line:
        defaults["has_fill"] = False
        defaults["fill_opacity"] = 0.0
        try:
            base_hex = symbol.color().name()
            base_alpha = float(symbol.color().alphaF())
        except Exception as exc:
            _logger.debug("Unable to read line symbol base color: %s", exc)
            base_hex, base_alpha = "#1E3A8A", 1.0

        defaults["stroke_color"] = base_hex
        defaults["fill_color"] = base_hex
        defaults["stroke_opacity"] = round(base_alpha * sym_op, 3)

        best_stroke = None
        for sl in enabled_layers:
            ltype = str(sl.layerType() if hasattr(sl, "layerType") else "")
            props = sl.properties() if hasattr(sl, "properties") else {}
            if ltype in ("SimpleLine", "MarkerLine", "HashedLine") or not enabled_layers:
                ln_style = str(props.get("line_style", "solid") or "solid").strip().lower()
                if ln_style == "no":
                    continue
                col_hex, col_alpha = _read_symbol_layer_color(sl, ("line_color", "color"), base_hex, "color")
                raw_w = props.get("line_width")
                if raw_w is None and hasattr(sl, "width"):
                    raw_w = sl.width()
                unit = str(props.get("line_width_unit", "MM") or "MM")
                w_px = _qgis_width_to_px(raw_w if raw_w is not None else 0.5, unit, min_px=1.0)
                cap, join = _qgis_cap_join(props)
                dash = _qgis_dash_array(
                    ln_style,
                    props.get("use_custom_dash", "0"),
                    props.get("customdash", ""),
                    stroke_width_px=w_px,
                )
                if ltype == "MarkerLine" and dash is None:
                    dash = [1.5, 2.5]
                best_stroke = (col_hex, col_alpha, w_px, dash, cap, join)

        if best_stroke is not None:
            col_hex, col_alpha, w_px, dash, cap, join = best_stroke
            defaults["stroke_color"] = col_hex
            defaults["fill_color"] = col_hex
            defaults["stroke_opacity"] = round(col_alpha * sym_op, 3)
            defaults["stroke_width"] = w_px
            defaults["line_dash"] = dash
            defaults["line_cap"] = cap
            defaults["line_join"] = join
            defaults["has_stroke"] = defaults["stroke_opacity"] > 0.0 and w_px > 0.0
        elif enabled_layers:
            # All line layers had line_style == "no"
            defaults["has_stroke"] = False
            defaults["stroke_opacity"] = 0.0
            defaults["stroke_width"] = 0.0

        defaults["legend_icon"] = _render_symbol_legend_icon(symbol)
        return defaults

    if is_marker:
        defaults["has_fill"] = False
        defaults["fill_opacity"] = 0.0
        defaults["has_stroke"] = False
        defaults["stroke_opacity"] = 0.0
        defaults["stroke_width"] = 0.0
        if not enabled_layers:
            try:
                c = symbol.color()
                defaults["fill_color"] = c.name()
                defaults["fill_opacity"] = round(float(c.alphaF()) * sym_op, 3)
                defaults["has_fill"] = defaults["fill_opacity"] > 0.0
            except Exception as exc:
                _logger.debug("Fallback marker color failed: %s", exc)
            defaults["legend_icon"] = _render_symbol_legend_icon(symbol)
            return defaults

        for sl in enabled_layers:
            ltype = str(sl.layerType() if hasattr(sl, "layerType") else "")
            props = sl.properties() if hasattr(sl, "properties") else {}
            if ltype == "SimpleMarker":
                raw_name = str(props.get("name", "circle") or "circle").strip().lower()
                defaults["marker_shape"] = _MARKER_NAME_MAP.get(raw_name, "circle")
                sz_px = _qgis_width_to_px(props.get("size", 2.0), str(props.get("size_unit", "MM")), min_px=6.0)
                defaults["radius"] = round(max(3.0, min(20.0, sz_px / 2.0)), 2)

                fill_hex, fill_alpha = _read_symbol_layer_color(sl, ("color",), "#3B82F6", "color")
                if raw_name in _HOLLOW_MARKER_NAMES:
                    defaults["has_fill"] = False
                    defaults["fill_opacity"] = 0.0
                    defaults["fill_color"] = fill_hex
                elif fill_alpha > 0.0:
                    defaults["has_fill"] = True
                    defaults["fill_color"] = fill_hex
                    defaults["fill_opacity"] = round(fill_alpha * sym_op, 3)

                out_style = str(props.get("outline_style", "solid") or "solid").strip().lower()
                out_w = float(props.get("outline_width", 0.2) or 0.0)
                out_unit = str(props.get("outline_width_unit", "MM") or "MM")
                if raw_name in _HOLLOW_MARKER_NAMES or (out_style != "no" and out_w > 0.0):
                    s_hex, s_alpha = _read_symbol_layer_color(
                        sl, ("outline_color", "line_color", "color"), fill_hex, "strokeColor"
                    )
                    if raw_name in _HOLLOW_MARKER_NAMES and s_alpha == 0.0:
                        s_hex, s_alpha = fill_hex, fill_alpha
                    w_px = _qgis_width_to_px(out_w if out_w > 0.0 else 0.4, out_unit, min_px=0.8)
                    defaults["has_stroke"] = s_alpha > 0.0 and w_px > 0.0
                    defaults["stroke_color"] = s_hex
                    defaults["stroke_opacity"] = round(s_alpha * sym_op, 3)
                    defaults["stroke_width"] = w_px if defaults["has_stroke"] else 0.0
            else:
                col_hex, col_alpha = _read_symbol_layer_color(sl, ("color",), "#3B82F6", "color")
                if col_alpha > 0.0:
                    defaults["has_fill"] = True
                    defaults["fill_color"] = col_hex
                    defaults["fill_opacity"] = round(col_alpha * sym_op, 3)
                if hasattr(sl, "size"):
                    try:
                        sz_px = _qgis_width_to_px(float(sl.size()), "MM", min_px=6.0)
                        defaults["radius"] = round(max(3.0, min(20.0, sz_px / 2.0)), 2)
                    except Exception as exc:
                        _logger.debug("Unable to read marker layer size: %s", exc)

        defaults["legend_icon"] = _render_symbol_legend_icon(symbol)
        return defaults

    # Polygon / Fill symbols: inspect every enabled symbol layer carefully.
    # Crucially, a QgsFillSymbol containing SimpleLine ("Outline: Simple Line") or SimpleFill
    # with style == "no" MUST remain hollow (has_fill=False, fill_opacity=0.0).
    defaults["has_fill"] = False
    defaults["fill_opacity"] = 0.0
    defaults["has_stroke"] = False
    defaults["stroke_opacity"] = 0.0
    defaults["stroke_width"] = 0.0
    fill_color_explicit = False
    stroke_color_explicit = False

    if not enabled_layers:
        try:
            c = symbol.color()
            defaults["fill_color"] = c.name()
            defaults["fill_opacity"] = round(float(c.alphaF()) * sym_op, 3)
            defaults["has_fill"] = defaults["fill_opacity"] > 0.0
        except Exception as exc:
            _logger.debug("Fallback polygon color failed: %s", exc)
        defaults["legend_icon"] = _render_symbol_legend_icon(symbol)
        return defaults

    for sl in enabled_layers:
        ltype = str(sl.layerType() if hasattr(sl, "layerType") else "")
        props = sl.properties() if hasattr(sl, "properties") else {}

        if ltype == "SimpleFill":
            brush = str(props.get("style", "solid") or "solid").strip().lower()
            fill_hex, fill_alpha = _read_symbol_layer_color(sl, ("color",), defaults["fill_color"], "color")
            if brush == "no":
                pass
            elif brush in _HATCH_BRUSH_STYLES:
                defaults["fill_pattern"] = brush
                defaults["pattern_color"] = fill_hex
                defaults["pattern_opacity"] = round(fill_alpha * sym_op, 3)
                if not fill_color_explicit:
                    defaults["fill_color"] = fill_hex
            else:
                # "solid" or any standard filled brush
                if fill_alpha > 0.0:
                    defaults["has_fill"] = True
                    defaults["fill_color"] = fill_hex
                    defaults["fill_opacity"] = round(fill_alpha * sym_op, 3)
                    fill_color_explicit = True

            out_style = str(props.get("outline_style", "solid") or "solid").strip().lower()
            raw_out_w = props.get("outline_width", 0.26)
            out_unit = str(props.get("outline_width_unit", "MM") or "MM")
            out_w_px = _qgis_width_to_px(raw_out_w, out_unit, min_px=0.0)
            if out_style != "no" and out_w_px > 0.0:
                s_hex, s_alpha = _read_symbol_layer_color(
                    sl, ("outline_color",), defaults["stroke_color"], "strokeColor"
                )
                if s_alpha > 0.0:
                    defaults["has_stroke"] = True
                    defaults["stroke_color"] = s_hex
                    defaults["stroke_opacity"] = round(s_alpha * sym_op, 3)
                    defaults["stroke_width"] = max(0.8, out_w_px)
                    defaults["line_dash"] = _qgis_dash_array(out_style, stroke_width_px=defaults["stroke_width"])
                    cap, join = _qgis_cap_join(props)
                    defaults["line_cap"] = cap
                    defaults["line_join"] = join
                    stroke_color_explicit = True

        elif ltype == "SimpleLine":
            # Outline-only polygon symbol layer ("Outline: Simple Line")
            ln_style = str(props.get("line_style", "solid") or "solid").strip().lower()
            raw_w = props.get("line_width")
            if raw_w is None and hasattr(sl, "width"):
                raw_w = sl.width()
            ln_unit = str(props.get("line_width_unit", "MM") or "MM")
            w_px = _qgis_width_to_px(raw_w if raw_w is not None else 0.26, ln_unit, min_px=0.0)
            if ln_style != "no" and w_px > 0.0:
                ln_hex, ln_alpha = _read_symbol_layer_color(sl, ("line_color", "color"), defaults["stroke_color"], "color")
                if ln_alpha > 0.0:
                    defaults["has_stroke"] = True
                    defaults["stroke_color"] = ln_hex
                    defaults["stroke_opacity"] = round(ln_alpha * sym_op, 3)
                    defaults["stroke_width"] = max(1.0, w_px)
                    defaults["line_dash"] = _qgis_dash_array(
                        ln_style,
                        props.get("use_custom_dash", "0"),
                        props.get("customdash", ""),
                        stroke_width_px=defaults["stroke_width"],
                    )
                    cap, join = _qgis_cap_join(props)
                    defaults["line_cap"] = cap
                    defaults["line_join"] = join
                    stroke_color_explicit = True

        elif ltype == "LinePatternFill":
            pat_hex, pat_alpha = _read_symbol_layer_color(sl, ("color",), "#3B82F6", "color")
            try:
                sub = sl.subSymbol() if hasattr(sl, "subSymbol") else None
                if sub is not None:
                    sc = sub.color()
                    if sc.isValid():
                        pat_hex = sc.name()
                        pat_alpha = round(float(sc.alphaF()), 3)
            except Exception as exc:
                _logger.debug("Unable to read LinePatternFill subSymbol color: %s", exc)
            defaults["fill_pattern"] = "line_pattern"
            defaults["pattern_color"] = pat_hex
            defaults["pattern_opacity"] = round(pat_alpha * sym_op, 3)
            defaults["pattern_angle"] = float(props.get("angle", 45.0) or 45.0)
            defaults["pattern_spacing"] = _qgis_width_to_px(
                props.get("distance", 5.0), str(props.get("distance_unit", "MM")), min_px=4.0
            )
            defaults["pattern_width"] = _qgis_width_to_px(
                props.get("line_width", 0.5), str(props.get("line_width_unit", "MM")), min_px=1.0
            )
            if not fill_color_explicit:
                defaults["fill_color"] = pat_hex

        elif ltype == "PointPatternFill":
            pat_hex, pat_alpha = _read_symbol_layer_color(sl, ("color",), "#3B82F6", "color")
            try:
                sub = sl.subSymbol() if hasattr(sl, "subSymbol") else None
                if sub is not None:
                    sc = sub.color()
                    if sc.isValid():
                        pat_hex = sc.name()
                        pat_alpha = round(float(sc.alphaF()), 3)
            except Exception as exc:
                _logger.debug("Unable to read PointPatternFill subSymbol color: %s", exc)
            defaults["fill_pattern"] = "dots"
            defaults["pattern_color"] = pat_hex
            defaults["pattern_opacity"] = round(pat_alpha * sym_op, 3)
            defaults["pattern_spacing"] = _qgis_width_to_px(
                props.get("distance_x", 5.0), str(props.get("distance_x_unit", "MM")), min_px=5.0
            )
            if not fill_color_explicit:
                defaults["fill_color"] = pat_hex

        elif ltype in ("MarkerLine", "HashedLine"):
            ln_hex, ln_alpha = _read_symbol_layer_color(sl, ("line_color", "color"), defaults["stroke_color"], "color")
            try:
                sub = sl.subSymbol() if hasattr(sl, "subSymbol") else None
                if sub is not None and sub.color().isValid():
                    ln_hex = sub.color().name()
                    ln_alpha = round(float(sub.color().alphaF()), 3)
            except Exception as exc:
                _logger.debug("Unable to read %s subSymbol: %s", ltype, exc)
            if ln_alpha > 0.0:
                defaults["has_stroke"] = True
                defaults["stroke_color"] = ln_hex
                defaults["stroke_opacity"] = round(ln_alpha * sym_op, 3)
                defaults["stroke_width"] = max(1.5, defaults["stroke_width"])
                if ltype == "MarkerLine" and defaults["line_dash"] is None:
                    defaults["line_dash"] = [1.5, 2.5]
                stroke_color_explicit = True

        else:
            fill_hex, fill_alpha = _read_symbol_layer_color(sl, ("color", "color1"), defaults["fill_color"], "color")
            if fill_alpha > 0.0:
                defaults["has_fill"] = True
                defaults["fill_color"] = fill_hex
                defaults["fill_opacity"] = round(fill_alpha * sym_op, 3)
                fill_color_explicit = True

    if not fill_color_explicit and stroke_color_explicit and not defaults["fill_pattern"]:
        defaults["fill_color"] = defaults["stroke_color"]

    defaults["legend_icon"] = _render_symbol_legend_icon(symbol)
    return defaults


def _extract_rule_fallback_symbol(renderer) -> dict:
    """Extract a representative symbol from a QgsRuleBasedRenderer root rule tree."""
    try:
        root = renderer.rootRule()
        if root is not None:
            for rule in root.children():
                if rule is not None and rule.active() and rule.symbol() is not None:
                    return _symbol_to_maplibre_dict(rule.symbol())
            if root.symbol() is not None:
                return _symbol_to_maplibre_dict(root.symbol())
    except Exception as exc:
        _logger.debug("Unable to inspect QgsRuleBasedRenderer rules: %s", exc)
    return _symbol_to_maplibre_dict(None)


def extract_layer_maplibre_style(layer_id: str) -> dict:
    """Convert QGIS vector renderer + labels into a MapLibre-compatible style spec."""
    layer = QgsProject.instance().mapLayer(layer_id)
    if not isinstance(layer, QgsVectorLayer) or not layer.isValid():
        return {"renderer": "single", "opacity": 1.0, "symbol": _symbol_to_maplibre_dict(None)}

    style: dict = {
        "renderer": "single",
        "opacity": round(float(layer.opacity()), 3),
        "symbol": _symbol_to_maplibre_dict(None),
    }

    renderer = layer.renderer()
    if isinstance(renderer, QgsSingleSymbolRenderer):
        style["renderer"] = "single"
        style["symbol"] = _symbol_to_maplibre_dict(renderer.symbol())
    elif isinstance(renderer, QgsCategorizedSymbolRenderer):
        style["renderer"] = "categorized"
        style["field"] = str(renderer.classAttribute() or "")
        cats = []
        default_sym = None
        for cat in renderer.categories():
            if hasattr(cat, "renderState") and not cat.renderState():
                continue
            sym_d = _symbol_to_maplibre_dict(cat.symbol())
            val = cat.value()
            if val in (None, ""):
                default_sym = sym_d
            else:
                cats.append(
                    {
                        "value": str(val),
                        "label": str(cat.label() or val),
                        "symbol": sym_d,
                    }
                )
        style["categories"] = cats
        style["default_symbol"] = default_sym or (cats[0]["symbol"] if cats else _symbol_to_maplibre_dict(None))
        style["symbol"] = style["default_symbol"]
    elif isinstance(renderer, QgsGraduatedSymbolRenderer):
        style["renderer"] = "graduated"
        style["field"] = str(renderer.classAttribute() or "")
        ranges = []
        for rng in renderer.ranges():
            if hasattr(rng, "renderState") and not rng.renderState():
                continue
            ranges.append(
                {
                    "lower": float(rng.lowerValue()),
                    "upper": float(rng.upperValue()),
                    "label": str(rng.label() or f"{rng.lowerValue()} - {rng.upperValue()}"),
                    "symbol": _symbol_to_maplibre_dict(rng.symbol()),
                }
            )
        style["ranges"] = ranges
        style["default_symbol"] = ranges[0]["symbol"] if ranges else _symbol_to_maplibre_dict(None)
        style["symbol"] = style["default_symbol"]
    elif isinstance(renderer, QgsRuleBasedRenderer):
        style["symbol"] = _extract_rule_fallback_symbol(renderer)
    else:
        try:
            style["symbol"] = _symbol_to_maplibre_dict(renderer.symbol())
        except Exception as exc:
            _logger.debug("Fallback single symbol extraction for %s: %s", layer_id, exc)

    # Extract simple labels if enabled
    try:
        if layer.labelsEnabled():
            labeling = layer.labeling()
            if isinstance(labeling, QgsVectorLayerSimpleLabeling):
                pal = labeling.settings()
                field_name = str(pal.fieldName or "").strip()
                if field_name:
                    fmt = pal.format()
                    lbl_color = fmt.color().name()
                    lbl_size = max(8, min(24, int(round(fmt.size() or 10))))
                    buf = fmt.buffer()
                    halo_col = buf.color().name() if buf.enabled() else "#FFFFFF"
                    halo_w = round(float(buf.size()), 2) if buf.enabled() else 0.0
                    style["labels"] = {
                        "enabled": True,
                        "field": field_name,
                        "color": lbl_color,
                        "size": lbl_size,
                        "halo_color": halo_col,
                        "halo_width": halo_w,
                    }
    except Exception as exc:
        _logger.debug("Label extraction skipped for %s: %s", layer_id, exc)

    return style


def save_geonode_settings(cfg: GeoNodeConfig) -> None:
    """Persist GeoNode portal URL & username; protect secrets via QgsAuthManager."""
    settings = QSettings()
    settings.setValue(f"{SETTINGS_PREFIX}/geonode_url", cfg.normalized_url())
    settings.setValue(f"{SETTINGS_PREFIX}/geonode_user", (cfg.username or "").strip())

    auth_id = str(settings.value(f"{SETTINGS_PREFIX}/geonode_authcfg", "") or "")
    secret = (cfg.api_token or cfg.password or "").strip()
    is_token = bool(cfg.api_token)
    settings.setValue(f"{SETTINGS_PREFIX}/geonode_is_token", is_token)
    if secret:
        _MEM_PASSWORD_CACHE["geonode_secret"] = secret
        stored_id = _store_password_in_auth_manager(
            auth_id=auth_id,
            name="GeoSync Studio GeoNode",
            username=(cfg.username or "token").strip(),
            password=secret,
        )
        if stored_id:
            settings.setValue(f"{SETTINGS_PREFIX}/geonode_authcfg", stored_id)


def load_geonode_settings() -> GeoNodeConfig:
    """Load saved GeoNode settings without triggering blocking auth popups."""
    settings = QSettings()
    url = str(settings.value(f"{SETTINGS_PREFIX}/geonode_url", "") or "")
    user = str(settings.value(f"{SETTINGS_PREFIX}/geonode_user", "") or "")
    is_token = str(settings.value(f"{SETTINGS_PREFIX}/geonode_is_token", "false")).lower() == "true"
    auth_id = str(settings.value(f"{SETTINGS_PREFIX}/geonode_authcfg", "") or "")

    secret = _MEM_PASSWORD_CACHE.get("geonode_secret", "")
    if not secret and auth_id:
        _, resolved = resolve_authcfg(auth_id, interactive=False)
        if resolved:
            secret = resolved

    return GeoNodeConfig(
        url=url,
        username=user,
        password="" if is_token else secret,
        api_token=secret if is_token else "",
    )
