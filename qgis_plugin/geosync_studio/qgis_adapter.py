"""QGIS adapter bridging PyQGIS (projects, layers, auth, export) with geosync_core."""

from __future__ import annotations

import base64
import logging
import math
import os
import tempfile
import unicodedata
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
    QgsExpression,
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
    QgsRenderContext,
    QgsRuleBasedRenderer,
    QgsSimpleFillSymbolLayer,
    QgsSimpleLineSymbolLayer,
    QgsSimpleMarkerSymbolLayer,
    QgsSingleSymbolRenderer,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsVectorLayerExporter,
    QgsVectorLayerSimpleLabeling,
    QgsWkbTypes,
)
from qgis.PyQt.QtCore import QBuffer, QIODevice, QPointF, QSettings, QSize, Qt
from qgis.PyQt.QtGui import QImage, QPainter, QPolygonF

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
    """Return all PostgreSQL connections configured in QGIS QSettings safely."""
    results: list[PostGISConfig] = []
    settings = QSettings()
    settings.sync()
    entries: list[dict[str, object]] = []

    settings.beginGroup("PostgreSQL/connections")
    try:
        for conn_name in sorted(settings.childGroups()):
            host = str(settings.value(f"{conn_name}/host", "") or "localhost").strip() or "localhost"
            port_str = str(settings.value(f"{conn_name}/port", "5432") or "5432").strip()
            port = int(port_str) if port_str.isdigit() else 5432
            database = str(settings.value(f"{conn_name}/database", "") or "").strip()
            service = str(settings.value(f"{conn_name}/service", "") or "").strip()
            if not database and not service:
                continue
            authcfg_id = str(settings.value(f"{conn_name}/authcfg", "") or "").strip()
            username = str(settings.value(f"{conn_name}/username", "") or "").strip()
            save_pw = str(settings.value(f"{conn_name}/savePassword", "false")).lower() == "true"
            password = str(settings.value(f"{conn_name}/password", "") or "") if save_pw else ""
            entries.append(
                {
                    "name": str(conn_name),
                    "host": host,
                    "port": port,
                    "database": database or service,
                    "authcfg_id": authcfg_id,
                    "username": username,
                    "password": password,
                }
            )
    finally:
        settings.endGroup()

    for entry in entries:
        try:
            host = str(entry["host"])
            port = int(entry["port"])
            database = str(entry["database"])
            authcfg_id = str(entry["authcfg_id"])
            username = str(entry["username"])
            password = str(entry["password"])

            if resolve_passwords and authcfg_id:
                res_user, res_pw = resolve_authcfg(authcfg_id, interactive=interactive)
                if res_user and not username:
                    username = res_user
                if res_pw and not password:
                    password = res_pw

            if not password:
                password = _MEM_PASSWORD_CACHE.get(f"pg:{host}:{port}:{database}:{username}", "")
                if not password and not username:
                    password = _MEM_PASSWORD_CACHE.get(f"pg:{host}:{port}:{database}:", "")

            results.append(
                PostGISConfig(
                    name=str(entry["name"]),
                    host=host,
                    port=port,
                    database=database,
                    schema="public",
                    username=username,
                    password=password,
                    authcfg_id=authcfg_id,
                )
            )
        except Exception as exc:
            _logger.debug("Skipping PostgreSQL connection %s: %s", entry.get("name"), exc)
            continue
    return results


def save_qgis_postgres_connection(
    pg_config: PostGISConfig,
    conn_name: str = "",
) -> str:
    """Register or update a PostgreSQL connection in QGIS QSettings without plaintext passwords."""
    target_db = (pg_config.database or "").strip()
    if not target_db:
        return ""

    target_host = (pg_config.host or "localhost").strip() or "localhost"
    target_port = int(pg_config.port or 5432)
    target_user = (pg_config.username or "").strip()
    target_pw = pg_config.password or ""

    if target_pw:
        _MEM_PASSWORD_CACHE[f"pg:{target_host}:{target_port}:{target_db}:{target_user}"] = target_pw

    settings = QSettings()
    settings.sync()

    existing_groups: list[str] = []
    existing_name = ""
    existing_authcfg = ""
    settings.beginGroup("PostgreSQL/connections")
    try:
        existing_groups = list(settings.childGroups())
        for name in existing_groups:
            c_host = str(settings.value(f"{name}/host", "") or "localhost").strip() or "localhost"
            c_port_str = str(settings.value(f"{name}/port", "5432") or "5432").strip()
            c_port = int(c_port_str) if c_port_str.isdigit() else 5432
            c_db = str(settings.value(f"{name}/database", "") or "").strip()
            if (c_host, c_port, c_db) == (target_host, target_port, target_db):
                existing_name = str(name)
                existing_authcfg = str(settings.value(f"{name}/authcfg", "") or "").strip()
                break
    finally:
        settings.endGroup()

    existing_set = set(existing_groups)
    if existing_name:
        final_name = existing_name
    else:
        raw_base = (conn_name or pg_config.name or target_db).strip() or target_db
        base_name = raw_base.replace("/", "_").replace("\\", "_")
        if base_name not in existing_set:
            final_name = base_name
        else:
            safe_host = target_host.replace("/", "_").replace("\\", "_")
            safe_db = target_db.replace("/", "_").replace("\\", "_")
            candidate = f"{safe_db} ({safe_host}:{target_port})"
            if candidate not in existing_set:
                final_name = candidate
            else:
                suffix = 2
                while f"{candidate}_{suffix}" in existing_set:
                    suffix += 1
                final_name = f"{candidate}_{suffix}"

    authcfg_to_use = ""
    cand_auth = (pg_config.authcfg_id or existing_authcfg or "").strip()
    if cand_auth and target_pw:
        cur_user, cur_pw = resolve_authcfg(cand_auth, interactive=False)
        if cur_user == target_user and cur_pw == target_pw:
            authcfg_to_use = cand_auth
        else:
            authcfg_to_use = _store_password_in_auth_manager(
                auth_id=cand_auth,
                name=f"GeoSync PostGIS ({final_name})",
                username=target_user,
                password=target_pw,
            )
    elif not cand_auth and target_pw:
        authcfg_to_use = _store_password_in_auth_manager(
            auth_id="",
            name=f"GeoSync PostGIS ({final_name})",
            username=target_user,
            password=target_pw,
        )
    elif cand_auth and not target_pw:
        authcfg_to_use = cand_auth

    prefix = f"PostgreSQL/connections/{final_name}"
    settings.setValue(f"{prefix}/host", target_host)
    settings.setValue(f"{prefix}/port", str(target_port))
    settings.setValue(f"{prefix}/database", target_db)
    settings.setValue(f"{prefix}/authcfg", authcfg_to_use)
    settings.setValue(f"{prefix}/savePassword", False)
    if authcfg_to_use:
        settings.setValue(f"{prefix}/username", "")
        settings.setValue(f"{prefix}/saveUsername", False)
    else:
        settings.setValue(f"{prefix}/username", target_user)
        settings.setValue(f"{prefix}/saveUsername", bool(target_user))

    if not existing_name:
        settings.setValue(f"{prefix}/service", "")
        settings.setValue(f"{prefix}/sslmode", "SslPrefer")
        settings.setValue(f"{prefix}/publicOnly", False)
        settings.setValue(f"{prefix}/geometryColumnsOnly", False)
        settings.setValue(f"{prefix}/dontResolveType", False)
        settings.setValue(f"{prefix}/allowGeometrylessTables", False)
        settings.setValue(f"{prefix}/estimatedMetadata", False)
        settings.setValue(f"{prefix}/projectsInDatabase", False)
        settings.setValue(f"{prefix}/metadataInDatabase", False)
        settings.setValue(f"{prefix}/session_role", "")
        settings.setValue(f"{prefix}/allowRasterOverviewTables", False)

    settings.sync()
    return final_name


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


def _resolve_layer_field_name(raw_name: str, field_names: list[str]) -> str:
    """Resolve an attribute name against a layer's exact field spelling (case/accent-insensitive)."""
    raw = (raw_name or "").strip()
    if not raw or not field_names:
        return raw
    if raw in field_names:
        return raw

    raw_cf = raw.casefold()
    ci_matches = [f for f in field_names if f.casefold() == raw_cf]
    if len(ci_matches) == 1:
        return ci_matches[0]

    def _fold(val: str) -> str:
        decomposed = unicodedata.normalize("NFKD", val)
        return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()

    raw_folded = _fold(raw)
    folded_matches = [f for f in field_names if _fold(f) == raw_folded]
    if len(folded_matches) == 1:
        return folded_matches[0]
    return raw


def _flatten_enabled_symbol_layers(symbol, max_depth: int = 3) -> list:
    """Return enabled symbol layers, unwrapping GeometryGenerator sub-symbols recursively."""
    if symbol is None or max_depth < 0:
        return []
    layers: list = []
    try:
        cnt = int(symbol.symbolLayerCount()) if hasattr(symbol, "symbolLayerCount") else 0
        for idx in range(cnt):
            sl = symbol.symbolLayer(idx)
            if sl is None:
                continue
            if hasattr(sl, "enabled") and not sl.enabled():
                continue
            ltype = str(sl.layerType() if hasattr(sl, "layerType") else "")
            if ltype == "GeometryGenerator" and hasattr(sl, "subSymbol"):
                sub = sl.subSymbol()
                if sub is not None and max_depth > 0:
                    layers.extend(_flatten_enabled_symbol_layers(sub, max_depth - 1))
                    continue
            layers.append(sl)
    except Exception as exc:
        _logger.debug("Unable to flatten symbol layers: %s", exc)
    return layers


_SLD_INCOMPATIBLE_LAYER_TYPES = {
    "GeometryGenerator",
    "HashedLine",
    "Arrow",
    "InterpolatedLine",
    "VectorField",
    "ShapeburstFill",
    "GradientFill",
    "RandomMarkerFill",
    "RasterFill",
}


def _make_simple_fallback_symbol_layer(symbol, geom_type: int, source_sl=None):
    """Build a standard SLD-safe simple symbol layer matching color/width of source_sl/symbol."""
    col = symbol.color() if symbol is not None else None
    width_val = 0.4
    dash_pattern = None
    if source_sl is not None:
        try:
            props = source_sl.properties() if hasattr(source_sl, "properties") else {}
            if hasattr(source_sl, "color") and source_sl.color().isValid():
                col = source_sl.color()
            raw_w = props.get("line_width", props.get("outline_width"))
            if raw_w is not None:
                width_val = max(0.1, float(raw_w))
            elif hasattr(source_sl, "width"):
                width_val = max(0.1, float(source_sl.width()))
            if str(props.get("line_style", "solid") or "solid").strip().lower() == "dash":
                dash_pattern = [4.0, 2.0]
        except Exception as exc:
            _logger.debug("Fallback symbol property extraction skipped: %s", exc)

    g_int = int(geom_type)
    if g_int == 0:
        sl = QgsSimpleMarkerSymbolLayer()
        if col is not None and col.isValid():
            sl.setColor(col)
        return sl
    if g_int == 1:
        sl = QgsSimpleLineSymbolLayer()
        if col is not None and col.isValid():
            sl.setColor(col)
        sl.setWidth(width_val)
        if dash_pattern:
            sl.setCustomDashVector(dash_pattern)
            sl.setUseCustomDashPattern(True)
        return sl
    sl = QgsSimpleFillSymbolLayer()
    if source_sl is not None:
        try:
            props = source_sl.properties() if hasattr(source_sl, "properties") else {}
            ltype = str(source_sl.layerType() if hasattr(source_sl, "layerType") else "")
            brush_style = str(props.get("style", "solid") or "solid").strip().lower()
            is_hollow = ltype == "SimpleLine" or brush_style == "no"
            if is_hollow:
                sl.setBrushStyle(Qt.BrushStyle.NoBrush if hasattr(Qt, "BrushStyle") else Qt.NoBrush)
                out_col = col
                if out_col is not None and out_col.isValid():
                    sl.setStrokeColor(out_col)
                sl.setStrokeWidth(max(0.2, width_val))
                if dash_pattern:
                    sl.setStrokeStyle(Qt.PenStyle.DashLine if hasattr(Qt, "PenStyle") else Qt.DashLine)
                return sl
        except Exception as exc:
            _logger.debug("Polygon fallback hollow detection skipped: %s", exc)
    if col is not None and col.isValid():
        sl.setColor(col)
    return sl


def _sanitize_symbol_for_sld(symbol, geom_type: int, force_simple: bool = False):
    """Clone a QgsSymbol and replace SLD-unsupported layers (e.g. GeometryGenerator)."""
    if symbol is None:
        return None
    target = symbol.clone()
    cnt = int(target.symbolLayerCount()) if hasattr(target, "symbolLayerCount") else 0
    for idx in range(cnt):
        sl = target.symbolLayer(idx)
        if sl is None:
            continue
        ltype = str(sl.layerType() if hasattr(sl, "layerType") else "")
        if not force_simple and ltype not in _SLD_INCOMPATIBLE_LAYER_TYPES:
            continue

        replacement = None
        if ltype == "GeometryGenerator" and hasattr(sl, "subSymbol"):
            sub = sl.subSymbol()
            if sub is not None and not force_simple:
                sub_layers = _flatten_enabled_symbol_layers(sub)
                for cand in sub_layers:
                    cand_type = str(cand.layerType() if hasattr(cand, "layerType") else "")
                    if cand_type not in _SLD_INCOMPATIBLE_LAYER_TYPES:
                        try:
                            if int(sub.type()) == int(geom_type):
                                replacement = cand.clone()
                                break
                        except Exception as exc:
                            _logger.debug("GeometryGenerator sub-symbol clone skipped: %s", exc)
                if replacement is None:
                    replacement = _make_simple_fallback_symbol_layer(sub, geom_type, sub_layers[0] if sub_layers else None)
        if replacement is None:
            replacement = _make_simple_fallback_symbol_layer(symbol, geom_type, sl)
        target.changeSymbolLayer(idx, replacement)
    return target


def _sanitize_renderer_for_sld(renderer, geom_type: int, field_names: list[str], force_simple: bool = False):
    """Clone a renderer and sanitize its symbols so QgsVectorLayer.saveSldStyle succeeds."""
    if renderer is None:
        return None
    cloned = renderer.clone()
    if isinstance(cloned, QgsSingleSymbolRenderer):
        cloned.setSymbol(_sanitize_symbol_for_sld(cloned.symbol(), geom_type, force_simple))
    elif isinstance(cloned, QgsCategorizedSymbolRenderer):
        cloned.setClassAttribute(_resolve_layer_field_name(cloned.classAttribute(), field_names))
        for idx, cat in enumerate(cloned.categories()):
            if cat.symbol() is not None:
                cloned.updateCategorySymbol(
                    idx, _sanitize_symbol_for_sld(cat.symbol(), geom_type, force_simple)
                )
    elif isinstance(cloned, QgsGraduatedSymbolRenderer):
        cloned.setClassAttribute(_resolve_layer_field_name(cloned.classAttribute(), field_names))
        for idx, rng in enumerate(cloned.ranges()):
            if rng.symbol() is not None:
                cloned.updateRangeSymbol(
                    idx, _sanitize_symbol_for_sld(rng.symbol(), geom_type, force_simple)
                )
    elif isinstance(cloned, QgsRuleBasedRenderer):
        def _walk_sanitize(rule) -> None:
            if rule is None:
                return
            if rule.symbol() is not None:
                rule.setSymbol(_sanitize_symbol_for_sld(rule.symbol(), geom_type, force_simple))
            for child in rule.children():
                _walk_sanitize(child)
        _walk_sanitize(cloned.rootRule())
    return cloned


def _fallback_export_sld(layer: QgsVectorLayer, tmp_path: str, force_simple: bool = False) -> bool:
    """Export SLD using an ephemeral memory layer whose renderer has no SLD-blocking layers."""
    try:
        wkb_name = QgsWkbTypes.displayString(layer.wkbType()) or "Geometry"
        crs_auth = layer.crs().authid() or "EPSG:4326"
        mem = QgsVectorLayer(f"{wkb_name}?crs={crs_auth}", layer.name(), "memory")
        if not mem.isValid():
            return False
        mem.dataProvider().addAttributes(list(layer.fields()))
        mem.updateFields()

        field_names = [f.name() for f in layer.fields()]
        sanitized_renderer = _sanitize_renderer_for_sld(
            layer.renderer(), int(layer.geometryType()), field_names, force_simple=force_simple
        )
        if sanitized_renderer is None:
            return False
        mem.setRenderer(sanitized_renderer)

        if layer.labelsEnabled() and layer.labeling() is not None:
            mem.setLabeling(layer.labeling().clone())
            mem.setLabelsEnabled(True)

        _err, ok = mem.saveSldStyle(tmp_path)
        return bool(ok and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0)
    except Exception as exc:
        _logger.debug("Fallback SLD export failed for %s: %s", layer.name(), exc)
        return False


def _sld_has_empty_or_missing_symbolizers(xml_text: str) -> bool:
    """Return True if an exported SLD lacks symbolizers or has an empty Rule."""
    import xml.etree.ElementTree as ET  # nosec B405

    if not xml_text or not xml_text.strip():
        return True
    try:
        root = ET.fromstring(xml_text)  # nosec B314
    except ET.ParseError:
        return True

    def _lt(tag: str) -> str:
        return tag.split("}", 1)[-1] if "}" in tag else tag

    total_sym = sum(1 for el in root.iter() if _lt(el.tag).endswith("Symbolizer"))
    if total_sym == 0:
        return True
    for rule in root.iter():
        if _lt(rule.tag) != "Rule":
            continue
        if not any(_lt(sub.tag).endswith("Symbolizer") for sub in rule.iter()):
            return True
    return False


def export_layer_sld(layer_id: str) -> tuple[str, str]:
    """Export a QGIS layer's symbology/labels as SLD XML and detect version."""
    layer = QgsProject.instance().mapLayer(layer_id)
    if layer is None:
        return "", "1.1.0"

    fd, tmp_path = tempfile.mkstemp(suffix=".sld", prefix="geosync_sld_")
    os.close(fd)
    try:
        _err_msg, ok = layer.saveSldStyle(tmp_path)
        xml = ""
        if ok and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0:
            with open(tmp_path, "r", encoding="utf-8", errors="replace") as fh:
                xml = fh.read()
        needs_fallback = (
            not ok
            or not xml
            or (isinstance(layer, QgsVectorLayer) and _sld_has_empty_or_missing_symbolizers(xml))
        )
        if needs_fallback and isinstance(layer, QgsVectorLayer):
            fb_ok = _fallback_export_sld(layer, tmp_path, force_simple=False)
            fb_xml = ""
            if fb_ok and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0:
                with open(tmp_path, "r", encoding="utf-8", errors="replace") as fh:
                    fb_xml = fh.read()
            if not fb_ok or _sld_has_empty_or_missing_symbolizers(fb_xml):
                fb_ok = _fallback_export_sld(layer, tmp_path, force_simple=True)
                if fb_ok and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0:
                    with open(tmp_path, "r", encoding="utf-8", errors="replace") as fh:
                        fb_xml = fh.read()
            if fb_xml and not _sld_has_empty_or_missing_symbolizers(fb_xml):
                xml = fb_xml
                ok = True
        if not ok or not xml:
            return "", "1.1.0"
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


def _qimage_to_png_data_uri(img: QImage) -> str:
    """Encode a non-null QImage as a compact PNG data URI (Qt5/Qt6 enum-safe)."""
    try:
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
        _logger.debug("Unable to encode QImage as PNG data URI: %s", exc)
        return ""


def _render_symbol_legend_icon(symbol) -> str:
    """Render QGIS native 36x24 symbol preview image into a compact base64 PNG data URI."""
    try:
        if symbol is None or not hasattr(symbol, "asImage"):
            return ""
        return _qimage_to_png_data_uri(symbol.asImage(QSize(36, 24)))
    except Exception as exc:
        _logger.debug("Unable to render legend icon for symbol: %s", exc)
        return ""


def _qgis_unit_to_mm(val: object, unit: str = "MM") -> float:
    """Convert a QGIS unit length to millimeters (approximate at 96 DPI for px)."""
    try:
        v = float(val or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if v <= 0.0:
        return 0.0
    u = str(unit or "MM").strip().lower()
    if u in ("pixel", "px"):
        return v / 3.779527559
    if u in ("point", "pt"):
        return v * (25.4 / 72.0)
    if u in ("inch", "in"):
        return v * 25.4
    return v


def _render_fill_pattern_tile(symbol) -> tuple[str, int, int]:
    """Render a seamless QGIS fill-pattern tile PNG for complex/hatched/dotted polygon fills."""
    try:
        if symbol is None or not hasattr(symbol, "clone"):
            return "", 0, 0
        fill_sym = symbol.clone()
        for idx in range(fill_sym.symbolLayerCount() - 1, -1, -1):
            sl = fill_sym.symbolLayer(idx)
            if sl is None or (hasattr(sl, "enabled") and not sl.enabled()):
                fill_sym.deleteSymbolLayer(idx)
                continue
            lt = str(sl.layerType() if hasattr(sl, "layerType") else "")
            if lt in ("SimpleLine", "MarkerLine", "HashedLine"):
                fill_sym.deleteSymbolLayer(idx)
                continue
            if lt == "SimpleFill":
                props = sl.properties() if hasattr(sl, "properties") else {}
                brush = str(props.get("style", "solid") or "solid").strip().lower()
                if brush == "no":
                    fill_sym.deleteSymbolLayer(idx)
                    continue
                props["outline_style"] = "no"
                props["outline_width"] = "0"
                fill_sym.changeSymbolLayer(idx, QgsSimpleFillSymbolLayer.create(props))

        cnt = int(fill_sym.symbolLayerCount())
        if cnt == 0:
            return "", 0, 0
        if cnt == 1:
            sl0 = fill_sym.symbolLayer(0)
            lt0 = str(sl0.layerType() if hasattr(sl0, "layerType") else "")
            pr0 = sl0.properties() if hasattr(sl0, "properties") else {}
            br0 = str(pr0.get("style", "solid") or "solid").strip().lower()
            if lt0 == "SimpleFill" and br0 == "solid":
                return "", 0, 0

        px_per_mm = 3.779527559
        req_px: list[float] = []
        req_py: list[float] = []
        for idx in range(cnt):
            sl = fill_sym.symbolLayer(idx)
            lt = str(sl.layerType() if hasattr(sl, "layerType") else "")
            pr = sl.properties() if hasattr(sl, "properties") else {}
            if lt == "LinePatternFill":
                d = max(0.4, _qgis_unit_to_mm(pr.get("distance", 2.0), str(pr.get("distance_unit", "MM"))))
                ang = math.radians(float(pr.get("angle", 45.0) or 45.0))
                s_val = abs(math.sin(ang))
                c_val = abs(math.cos(ang))
                if s_val > 1e-3:
                    req_px.append(d / s_val)
                if c_val > 1e-3:
                    req_py.append(d / c_val)
            elif lt == "PointPatternFill":
                dx = max(0.5, _qgis_unit_to_mm(pr.get("distance_x", 4.0), str(pr.get("distance_x_unit", "MM"))))
                dy = max(0.5, _qgis_unit_to_mm(pr.get("distance_y", 4.0), str(pr.get("distance_y_unit", "MM"))))
                dispx = abs(_qgis_unit_to_mm(pr.get("displacement_x", 0.0), str(pr.get("displacement_x_unit", "MM"))))
                dispy = abs(_qgis_unit_to_mm(pr.get("displacement_y", 0.0), str(pr.get("displacement_y_unit", "MM"))))
                req_px.append(dx * (2.0 if dispy > 1e-3 else 1.0))
                req_py.append(dy * (2.0 if dispx > 1e-3 else 1.0))
            elif lt == "SVGFill":
                w_mm = max(1.0, _qgis_unit_to_mm(pr.get("width", pr.get("patternWidth", 5.0)), str(pr.get("pattern_width_unit", "MM"))))
                req_px.append(w_mm)
                req_py.append(w_mm)

        px_mm = max(req_px) if req_px else 0.0
        py_mm = max(req_py) if req_py else 0.0

        tw, th, eff_scale = 32, 32, px_per_mm
        if px_mm > 0.0 and py_mm > 0.0:
            base_px = max(4, int(round(px_mm * px_per_mm)))
            best_score = 1e9
            for cand_px in range(max(4, base_px - 1), base_px + 3):
                cand_scale = (cand_px + 0.01) / px_mm
                raw_py = py_mm * cand_scale
                cand_py = max(4, int(round(raw_py)))
                err = abs(raw_py - cand_py) + 0.15 * abs(cand_px - px_mm * px_per_mm)
                if err < best_score:
                    best_score = err
                    kx = max(2, min(8, int(round(32.0 / cand_px))))
                    ky = max(2, min(8, int(round(32.0 / cand_py))))
                    tw = max(16, min(128, kx * cand_px))
                    th = max(16, min(128, ky * cand_py))
                    eff_scale = cand_scale
        elif px_mm > 0.0:
            cand_px = max(4, int(round(px_mm * px_per_mm)))
            eff_scale = (cand_px + 0.01) / px_mm
            kx = max(2, min(8, int(round(32.0 / cand_px))))
            tw = max(16, min(128, kx * cand_px))
            th = max(24, min(64, tw))
        elif py_mm > 0.0:
            cand_py = max(4, int(round(py_mm * px_per_mm)))
            eff_scale = (cand_py + 0.01) / py_mm
            ky = max(2, min(8, int(round(32.0 / cand_py))))
            th = max(16, min(128, ky * cand_py))
            tw = max(24, min(64, th))

        fmt_enum = getattr(QImage, "Format", QImage)
        argb_premult = getattr(fmt_enum, "Format_ARGB32_Premultiplied")
        color_enum = getattr(Qt, "GlobalColor", Qt)
        transparent = getattr(color_enum, "transparent")
        hint_enum = getattr(QPainter, "RenderHint", QPainter)
        antialias = getattr(hint_enum, "Antialiasing")

        img = QImage(tw, th, argb_premult)
        img.fill(transparent)
        painter = QPainter(img)
        painter.setRenderHint(antialias, True)
        ctx = QgsRenderContext.fromQPainter(painter)
        ctx.setScaleFactor(eff_scale)
        ctx.setPainter(painter)
        fill_sym.startRender(ctx)
        ring = QPolygonF([
            QPointF(-tw, -th),
            QPointF(2.0 * tw, -th),
            QPointF(2.0 * tw, 2.0 * th),
            QPointF(-tw, 2.0 * th),
            QPointF(-tw, -th),
        ])
        fill_sym.renderPolygon(ring, None, None, ctx)
        fill_sym.stopRender(ctx)
        painter.end()

        uri = _qimage_to_png_data_uri(img)
        return (uri, tw, th) if uri else ("", 0, 0)
    except Exception as exc:
        _logger.debug("Unable to render native QGIS fill tile: %s", exc)
        return "", 0, 0


def _render_marker_icon(symbol, enabled_layers: list) -> tuple[str, int]:
    """Render complex/multi-layer/SVG/shaped point marker at 2x HiDPI via QGIS."""
    try:
        if symbol is None or not enabled_layers:
            return "", 1
        if len(enabled_layers) == 1:
            sl0 = enabled_layers[0]
            lt0 = str(sl0.layerType() if hasattr(sl0, "layerType") else "")
            pr0 = sl0.properties() if hasattr(sl0, "properties") else {}
            name0 = str(pr0.get("name", "circle") or "circle").strip().lower()
            ang0 = float(pr0.get("angle", 0.0) or 0.0)
            off0 = str(pr0.get("offset", "0,0") or "0,0").strip()
            out_style = str(pr0.get("outline_style", "solid") or "solid").strip().lower()
            if (
                lt0 == "SimpleMarker"
                and name0 == "circle"
                and abs(ang0) < 1e-3
                and off0 in ("0,0", "0", "0.0,0.0")
                and out_style in ("solid", "no")
            ):
                return "", 1

        px_scale = 2
        eff_scale = 3.779527559 * px_scale
        try:
            sz_mm = float(symbol.size()) if hasattr(symbol, "size") else 4.0
        except (TypeError, ValueError):
            sz_mm = 4.0
        dim = int(max(48, min(144, math.ceil(sz_mm * eff_scale) + 32)))
        if dim % 2 != 0:
            dim += 1

        fmt_enum = getattr(QImage, "Format", QImage)
        argb_premult = getattr(fmt_enum, "Format_ARGB32_Premultiplied")
        color_enum = getattr(Qt, "GlobalColor", Qt)
        transparent = getattr(color_enum, "transparent")
        hint_enum = getattr(QPainter, "RenderHint", QPainter)
        antialias = getattr(hint_enum, "Antialiasing")

        img = QImage(dim, dim, argb_premult)
        img.fill(transparent)
        painter = QPainter(img)
        painter.setRenderHint(antialias, True)
        ctx = QgsRenderContext.fromQPainter(painter)
        ctx.setScaleFactor(eff_scale)
        ctx.setPainter(painter)
        symbol.startRender(ctx)
        symbol.renderPoint(QPointF(dim / 2.0, dim / 2.0), None, ctx)
        symbol.stopRender(ctx)
        painter.end()

        # Symmetric crop around center so icon anchor stays dead-center
        min_x, min_y, max_x, max_y = dim, dim, -1, -1
        for y in range(dim):
            for x in range(dim):
                if (img.pixel(x, y) >> 24) & 0xFF > 4:
                    if x < min_x:
                        min_x = x
                    if x > max_x:
                        max_x = x
                    if y < min_y:
                        min_y = y
                    if y > max_y:
                        max_y = y
        if max_x >= min_x and max_y >= min_y:
            half_w = int(max(abs(max_x - dim / 2.0), abs(dim / 2.0 - min_x)) + 4)
            half_h = int(max(abs(max_y - dim / 2.0), abs(dim / 2.0 - min_y)) + 4)
            cw = min(dim, max(16, half_w * 2))
            ch = min(dim, max(16, half_h * 2))
            cx0 = max(0, (dim - cw) // 2)
            cy0 = max(0, (dim - ch) // 2)
            img = img.copy(cx0, cy0, cw, ch)

        uri = _qimage_to_png_data_uri(img)
        return (uri, px_scale) if uri else ("", 1)
    except Exception as exc:
        _logger.debug("Unable to render HiDPI marker icon: %s", exc)
        return "", 1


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


def _render_line_marker_icon(sub_symbol) -> tuple[str, int]:
    """Render a QGIS MarkerLine sub-symbol cleanly at 2x HiDPI with centered anchor."""
    try:
        if sub_symbol is None:
            return "", 2
        sub_layers = _flatten_enabled_symbol_layers(sub_symbol)
        if not sub_layers:
            return "", 2
        return _render_marker_icon(sub_symbol, sub_layers)
    except Exception as exc:
        _logger.debug("Unable to render line marker icon: %s", exc)
        return "", 2


def _extract_line_marker_spec(sl, sym_op: float = 1.0) -> dict | None:
    """Extract a MarkerLine, HashedLine, or Arrow symbol layer into a webgis line_marker spec."""
    ltype = str(sl.layerType() if hasattr(sl, "layerType") else "")
    props = sl.properties() if hasattr(sl, "properties") else {}
    spacing_px = _qgis_width_to_px(
        props.get("interval", 5.0),
        str(props.get("interval_unit", "MM") or "MM"),
        min_px=6.0,
    )
    offset_px = _signed_qgis_offset_px(props)
    rotate = str(props.get("rotate", "1") or "1").strip().lower() not in ("0", "false")

    if ltype == "MarkerLine":
        sub = sl.subSymbol() if hasattr(sl, "subSymbol") else None
        shape = "circle"
        size_px = 8.0
        fill_col = "#000000"
        stroke_col = "#000000"
        stroke_w = 1.0
        opacity = sym_op
        if sub is not None:
            try:
                opacity = round(float(sub.opacity()) * sym_op, 3)
            except Exception:
                opacity = sym_op
            sub_layers = _flatten_enabled_symbol_layers(sub)
            if sub_layers:
                s0 = sub_layers[0]
                s0_props = s0.properties() if hasattr(s0, "properties") else {}
                raw_name = str(s0_props.get("name", "circle") or "circle").strip().lower()
                if raw_name in ("line", "vertline"):
                    shape = "line"
                else:
                    shape = _MARKER_NAME_MAP.get(raw_name, "circle")
                size_px = _qgis_width_to_px(
                    s0_props.get("size", 2.4),
                    str(s0_props.get("size_unit", "MM") or "MM"),
                    min_px=4.0,
                )
                fill_col, f_alpha = _read_symbol_layer_color(s0, ("color",), "#000000", "color")
                stroke_col, s_alpha = _read_symbol_layer_color(s0, ("outline_color", "line_color", "color"), fill_col, "strokeColor")
                stroke_w = _qgis_width_to_px(
                    s0_props.get("outline_width", 0.25),
                    str(s0_props.get("outline_width_unit", "MM") or "MM"),
                    min_px=0.8,
                )
                if shape == "line" and s_alpha > 0.0:
                    fill_col = stroke_col
                opacity = round(max(f_alpha if shape != "line" else 0.0, s_alpha) * sym_op, 3)
        icon_uri, px_ratio = _render_line_marker_icon(sub)
        return {
            "kind": "marker",
            "shape": shape,
            "size": round(size_px, 2),
            "spacing": round(spacing_px, 2),
            "offset": offset_px,
            "rotate": rotate,
            "angle": 0.0,
            "color": fill_col,
            "stroke_color": stroke_col,
            "stroke_width": round(stroke_w, 2),
            "opacity": max(0.0, min(1.0, opacity)),
            "icon": icon_uri,
            "pixel_ratio": px_ratio,
        }

    if ltype == "HashedLine":
        hash_len = _qgis_width_to_px(
            props.get("hash_length", 2.5),
            str(props.get("hash_length_unit", "MM") or "MM"),
            min_px=4.0,
        )
        hash_angle = float(props.get("hash_angle", 0.0) or 0.0)
        col_hex, col_alpha = _read_symbol_layer_color(sl, ("line_color", "color"), "#0F172A", "color")
        stroke_w = _qgis_width_to_px(props.get("line_width", 0.26), str(props.get("line_width_unit", "MM") or "MM"), min_px=1.0)
        sub = sl.subSymbol() if hasattr(sl, "subSymbol") else None
        if sub is not None:
            sub_layers = _flatten_enabled_symbol_layers(sub)
            if sub_layers:
                s0 = sub_layers[0]
                s0_props = s0.properties() if hasattr(s0, "properties") else {}
                col_hex, col_alpha = _read_symbol_layer_color(s0, ("line_color", "color"), col_hex, "color")
                stroke_w = _qgis_width_to_px(s0_props.get("line_width", 0.26), str(s0_props.get("line_width_unit", "MM") or "MM"), min_px=1.0)
        return {
            "kind": "hash",
            "shape": "line",
            "size": round(hash_len, 2),
            "spacing": round(spacing_px, 2),
            "offset": offset_px,
            "rotate": rotate,
            "angle": round(hash_angle, 2),
            "color": col_hex,
            "stroke_color": col_hex,
            "stroke_width": round(stroke_w, 2),
            "opacity": round(col_alpha * sym_op, 3),
            "icon": "",
            "pixel_ratio": 2,
        }

    if ltype == "Arrow":
        col_hex, col_alpha = _read_symbol_layer_color(sl, ("color", "line_color"), "#0F172A", "color")
        w_px = _qgis_width_to_px(props.get("arrow_width", 1.0), str(props.get("arrow_width_unit", "MM") or "MM"), min_px=1.5)
        head_len = _qgis_width_to_px(props.get("head_length", 2.0), str(props.get("head_length_unit", "MM") or "MM"), min_px=6.0)
        return {
            "kind": "arrow",
            "shape": "arrow",
            "size": round(head_len, 2),
            "spacing": 42.0,
            "offset": offset_px,
            "rotate": True,
            "angle": 0.0,
            "color": col_hex,
            "stroke_color": col_hex,
            "stroke_width": 1.2,
            "opacity": round(col_alpha * sym_op, 3),
            "icon": "",
            "pixel_ratio": 2,
            "shaft_stroke": {
                "color": col_hex,
                "opacity": round(col_alpha * sym_op, 3),
                "width": round(w_px, 2),
                "dash": None,
                "cap": "round",
                "join": "round",
                "offset": offset_px,
            },
        }

    return None


def export_raster_to_webgis_png(
    layer_id: str,
    out_png_path: str,
    max_dim: int = 1800,
) -> tuple[str, list[float] | None, dict]:
    """Render any QGIS raster layer into a transparent EPSG:3857 PNG with legend metadata."""
    from qgis.core import QgsMapRendererCustomPainterJob, QgsMapSettings

    layer = QgsProject.instance().mapLayer(layer_id)
    if not isinstance(layer, QgsRasterLayer) or not layer.isValid():
        raise ValueError(f"Couche raster introuvable ou invalide : {layer_id}")

    src_crs = layer.crs() if layer.crs().isValid() else QgsCoordinateReferenceSystem("EPSG:4326")
    crs_4326 = QgsCoordinateReferenceSystem("EPSG:4326")
    crs_3857 = QgsCoordinateReferenceSystem("EPSG:3857")
    tx_4326 = QgsCoordinateTransform(src_crs, crs_4326, QgsProject.instance())
    tx_3857 = QgsCoordinateTransform(src_crs, crs_3857, QgsProject.instance())

    ext_src = layer.extent()
    ext_wgs = tx_4326.transformBoundingBox(ext_src)
    ext_merc = tx_3857.transformBoundingBox(ext_src)
    bounds = [float(ext_wgs.xMinimum()), float(ext_wgs.yMinimum()), float(ext_wgs.xMaximum()), float(ext_wgs.yMaximum())]

    span_x = max(1e-6, float(ext_merc.width()))
    span_y = max(1e-6, float(ext_merc.height()))
    if span_x >= span_y:
        w = int(max(64, min(max_dim, max_dim)))
        h = int(max(64, min(max_dim, round(w * span_y / span_x))))
    else:
        h = int(max(64, min(max_dim, max_dim)))
        w = int(max(64, min(max_dim, round(h * span_x / span_y))))

    fmt_enum = getattr(QImage, "Format", QImage)
    argb_premult = getattr(fmt_enum, "Format_ARGB32_Premultiplied")
    color_enum = getattr(Qt, "GlobalColor", Qt)
    transparent = getattr(color_enum, "transparent")

    img = QImage(w, h, argb_premult)
    img.fill(transparent)

    settings = QgsMapSettings()
    settings.setLayers([layer])
    settings.setDestinationCrs(crs_3857)
    settings.setExtent(ext_merc)
    settings.setOutputSize(QSize(w, h))
    settings.setBackgroundColor(transparent)

    painter = QPainter(img)
    job = QgsMapRendererCustomPainterJob(settings, painter)
    job.renderSynchronously()
    painter.end()

    Path(out_png_path).parent.mkdir(parents=True, exist_ok=True)
    if not img.save(out_png_path, "PNG"):
        raise RuntimeError(f"Échec sauvegarde PNG raster : {out_png_path}")

    style_dict: dict = {"renderer": "raster", "kind": "unique", "classes": []}
    try:
        items = []
        r = layer.renderer()
        if r is not None and hasattr(r, "legendSymbologyItems"):
            items = list(r.legendSymbologyItems() or [])
        if not items and hasattr(layer, "legendSymbologyItems"):
            items = list(layer.legendSymbologyItems() or [])
        if items:
            classes = []
            for lbl, qcol in items[:24]:
                if qcol is not None and hasattr(qcol, "name"):
                    classes.append(
                        {
                            "label": str(lbl or ""),
                            "color": qcol.name(),
                            "opacity": round(float(qcol.alphaF()), 3),
                        }
                    )
            if classes:
                style_dict["classes"] = classes
    except Exception as exc:
        _logger.debug("Raster legend extraction skipped for %s: %s", layer.name(), exc)

    return out_png_path, bounds, style_dict


def _signed_qgis_offset_px(props: dict) -> float:
    """Extract signed QGIS line offset in pixels."""
    try:
        raw = float(props.get("offset", 0.0) or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if abs(raw) < 1e-6:
        return 0.0
    u = str(props.get("offset_unit", "MM") or "MM").strip().lower()
    if u in ("pixel", "px"):
        return round(raw, 2)
    if u in ("point", "pt"):
        return round(raw * 1.333, 2)
    if u in ("inch", "in"):
        return round(raw * 96.0, 2)
    return round(raw * 3.5, 2)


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
        "stroke_layers": [],
        "line_markers": [],
        "line_wave": False,
        "wave_wavelength": 14.0,
        "wave_amplitude": 2.2,
        "line_dash": None,
        "line_cap": "round",
        "line_join": "round",
        "fill_pattern": "",
        "fill_pattern_tile": "",
        "fill_pattern_tile_w": 0,
        "fill_pattern_tile_h": 0,
        "pattern_color": "#3B82F6",
        "pattern_opacity": 1.0,
        "pattern_angle": 45.0,
        "pattern_spacing": 8.0,
        "pattern_width": 1.5,
        "marker_shape": "circle",
        "marker_icon": "",
        "marker_icon_pixel_ratio": 2,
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

    enabled_layers = _flatten_enabled_symbol_layers(symbol)

    # Detect GeometryGenerator wavy lines before flattening removed the generator wrapper
    try:
        raw_cnt = int(symbol.symbolLayerCount()) if hasattr(symbol, "symbolLayerCount") else 0
        for r_idx in range(raw_cnt):
            r_sl = symbol.symbolLayer(r_idx)
            if r_sl is None or (hasattr(r_sl, "enabled") and not r_sl.enabled()):
                continue
            if str(r_sl.layerType() if hasattr(r_sl, "layerType") else "") == "GeometryGenerator":
                r_props = r_sl.properties() if hasattr(r_sl, "properties") else {}
                mod_txt = str(r_props.get("geometryModifier", "") or "").lower()
                if "wave" in mod_txt:
                    defaults["line_wave"] = True
                    defaults["wave_wavelength"] = 14.0
                    defaults["wave_amplitude"] = 2.4
    except Exception as exc:
        _logger.debug("Unable to inspect GeometryGenerator modifiers: %s", exc)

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

        stroke_layers: list[dict] = []
        line_markers: list[dict] = []
        best_stroke = None
        for sl in enabled_layers:
            ltype = str(sl.layerType() if hasattr(sl, "layerType") else "")
            props = sl.properties() if hasattr(sl, "properties") else {}
            if ltype in ("MarkerLine", "HashedLine", "Arrow"):
                lm_spec = _extract_line_marker_spec(sl, sym_op)
                if lm_spec is not None:
                    if lm_spec.get("kind") == "arrow" and isinstance(lm_spec.get("shaft_stroke"), dict):
                        sh = lm_spec.pop("shaft_stroke")
                        stroke_layers.append(sh)
                        best_stroke = (sh["color"], sh["opacity"], sh["width"], sh["dash"], sh["cap"], sh["join"])
                    line_markers.append(lm_spec)
                continue
            if ltype == "SimpleLine" or not enabled_layers:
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
                eff_op = round(col_alpha * sym_op, 3)
                if eff_op > 0.0 and w_px > 0.0:
                    stroke_layers.append(
                        {
                            "color": col_hex,
                            "opacity": eff_op,
                            "width": w_px,
                            "dash": dash,
                            "cap": cap,
                            "join": join,
                            "offset": _signed_qgis_offset_px(props),
                        }
                    )
                    best_stroke = (col_hex, col_alpha, w_px, dash, cap, join)

        defaults["stroke_layers"] = stroke_layers
        defaults["line_markers"] = line_markers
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
        elif line_markers:
            lm0 = line_markers[0]
            defaults["stroke_color"] = lm0.get("stroke_color") or lm0.get("color") or base_hex
            defaults["fill_color"] = defaults["stroke_color"]
            defaults["stroke_opacity"] = float(lm0.get("opacity", 1.0))
            defaults["stroke_width"] = 0.0
            defaults["has_stroke"] = True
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

        m_uri, m_ratio = _render_marker_icon(symbol, enabled_layers)
        defaults["marker_icon"] = m_uri
        defaults["marker_icon_pixel_ratio"] = m_ratio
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
    poly_stroke_layers: list[dict] = []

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
                    eff_op = round(s_alpha * sym_op, 3)
                    eff_w = max(0.8, out_w_px)
                    dash = _qgis_dash_array(out_style, stroke_width_px=eff_w)
                    cap, join = _qgis_cap_join(props)
                    poly_stroke_layers.append(
                        {
                            "color": s_hex,
                            "opacity": eff_op,
                            "width": eff_w,
                            "dash": dash,
                            "cap": cap,
                            "join": join,
                            "offset": 0.0,
                        }
                    )
                    defaults["has_stroke"] = True
                    defaults["stroke_color"] = s_hex
                    defaults["stroke_opacity"] = eff_op
                    defaults["stroke_width"] = eff_w
                    defaults["line_dash"] = dash
                    defaults["line_cap"] = cap
                    defaults["line_join"] = join
                    stroke_color_explicit = True

        elif ltype == "SimpleLine":
            ln_style = str(props.get("line_style", "solid") or "solid").strip().lower()
            raw_w = props.get("line_width")
            if raw_w is None and hasattr(sl, "width"):
                raw_w = sl.width()
            ln_unit = str(props.get("line_width_unit", "MM") or "MM")
            w_px = _qgis_width_to_px(raw_w if raw_w is not None else 0.26, ln_unit, min_px=0.0)
            if ln_style != "no" and w_px > 0.0:
                ln_hex, ln_alpha = _read_symbol_layer_color(sl, ("line_color", "color"), defaults["stroke_color"], "color")
                if ln_alpha > 0.0:
                    eff_op = round(ln_alpha * sym_op, 3)
                    eff_w = max(1.0, w_px)
                    dash = _qgis_dash_array(
                        ln_style,
                        props.get("use_custom_dash", "0"),
                        props.get("customdash", ""),
                        stroke_width_px=eff_w,
                    )
                    cap, join = _qgis_cap_join(props)
                    poly_stroke_layers.append(
                        {
                            "color": ln_hex,
                            "opacity": eff_op,
                            "width": eff_w,
                            "dash": dash,
                            "cap": cap,
                            "join": join,
                            "offset": _signed_qgis_offset_px(props),
                        }
                    )
                    defaults["has_stroke"] = True
                    defaults["stroke_color"] = ln_hex
                    defaults["stroke_opacity"] = eff_op
                    defaults["stroke_width"] = eff_w
                    defaults["line_dash"] = dash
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

        elif ltype in ("MarkerLine", "HashedLine", "Arrow"):
            lm_spec = _extract_line_marker_spec(sl, sym_op)
            if lm_spec is not None:
                if lm_spec.get("kind") == "arrow" and isinstance(lm_spec.get("shaft_stroke"), dict):
                    sh = lm_spec.pop("shaft_stroke")
                    poly_stroke_layers.append(sh)
                    defaults["has_stroke"] = True
                    defaults["stroke_color"] = sh["color"]
                    defaults["stroke_opacity"] = sh["opacity"]
                    defaults["stroke_width"] = sh["width"]
                    stroke_color_explicit = True
                defaults["line_markers"].append(lm_spec)
                defaults["has_stroke"] = True
                stroke_color_explicit = True

        else:
            fill_hex, fill_alpha = _read_symbol_layer_color(sl, ("color", "color1"), defaults["fill_color"], "color")
            if fill_alpha > 0.0:
                defaults["has_fill"] = True
                defaults["fill_color"] = fill_hex
                defaults["fill_opacity"] = round(fill_alpha * sym_op, 3)
                fill_color_explicit = True

    defaults["stroke_layers"] = poly_stroke_layers

    # Render exact seamless QGIS fill pattern tile whenever non-trivial fills exist
    tile_uri, tw, th = _render_fill_pattern_tile(symbol)
    if tile_uri:
        defaults["fill_pattern_tile"] = tile_uri
        defaults["fill_pattern_tile_w"] = tw
        defaults["fill_pattern_tile_h"] = th
        defaults["pattern_opacity"] = round(sym_op, 3)
        defaults["has_fill"] = False
        defaults["fill_opacity"] = 0.0

    if not fill_color_explicit and stroke_color_explicit and not defaults["fill_pattern"] and not tile_uri:
        defaults["fill_color"] = defaults["stroke_color"]

    defaults["legend_icon"] = _render_symbol_legend_icon(symbol)
    return defaults


def _hidden_maplibre_symbol() -> dict:
    """Return a completely transparent fallback symbol for unmatched/disabled rules."""
    sym = _symbol_to_maplibre_dict(None)
    sym.update(
        {
            "fill_opacity": 0.0,
            "has_fill": False,
            "stroke_opacity": 0.0,
            "stroke_width": 0.0,
            "has_stroke": False,
            "fill_pattern": "",
            "fill_pattern_tile": "",
            "marker_icon": "",
            "pattern_opacity": 0.0,
            "stroke_layers": [],
        }
    )
    return sym


def _qgis_expr_to_maplibre_filter(expr_str: str, field_names: list[str] | None = None):
    """Compile a subset of QGIS filter expressions into a MapLibre GL JS filter array."""
    txt = (expr_str or "").strip()
    if not txt:
        return None
    try:
        expr = QgsExpression(txt)
        if expr.hasParserError():
            _logger.debug("QGIS rule expression parser error for '%s': %s", txt, expr.parserErrorString())
            return None
        root = expr.rootNode()
        if root is None:
            return None
    except Exception as exc:
        _logger.debug("Unable to parse QGIS rule expression '%s': %s", txt, exc)
        return None

    fields = field_names or []

    def _col_name(node) -> str | None:
        ntype = type(node).__name__
        if "ColumnRef" in ntype and hasattr(node, "name"):
            raw_col = str(node.name() or "").strip()
            return _resolve_layer_field_name(raw_col, fields) if raw_col else None
        return None

    def _lit_val(node):
        ntype = type(node).__name__
        if "Literal" in ntype and hasattr(node, "value"):
            return node.value()
        if "UnaryOperator" in ntype and int(node.op()) == 1 and hasattr(node, "operand"):
            inner = _lit_val(node.operand())
            if isinstance(inner, (int, float)) and not isinstance(inner, bool):
                return -inner
        return _SENTINEL

    _SENTINEL = object()

    def _convert(node):
        if node is None:
            return None
        ntype = type(node).__name__
        if "UnaryOperator" in ntype:
            if int(node.op()) == 0:
                sub = _convert(node.operand())
                return ["!", sub] if sub is not None else None
            return None

        if "InOperator" in ntype:
            col = _col_name(node.node())
            if not col:
                return None
            vals = []
            try:
                for item in node.list().list():
                    v = _lit_val(item)
                    if v is not _SENTINEL and v is not None:
                        vals.append(str(v))
            except Exception as exc:
                _logger.debug("Unable to extract IN list values: %s", exc)
                return None
            if not vals:
                return None
            in_expr = ["in", ["to-string", ["coalesce", ["get", col], ""]], ["literal", vals]]
            return ["!", in_expr] if getattr(node, "isNotIn", lambda: False)() else in_expr

        if "BinaryOperator" in ntype:
            op = int(node.op())
            left = node.opLeft()
            right = node.opRight()
            if op in (0, 1):
                c_left = _convert(left)
                c_right = _convert(right)
                if c_left is not None and c_right is not None:
                    return ["any" if op == 0 else "all", c_left, c_right]
                return c_left if op == 1 else None

            col = _col_name(left)
            lit = _lit_val(right)
            if col is None:
                # Try reversed literal OP column (e.g. 'val' = "col")
                col = _col_name(right)
                lit = _lit_val(left)
                flip_map = {4: 5, 5: 4, 6: 7, 7: 6}
                op = flip_map.get(op, op)
            if not col or lit is _SENTINEL:
                return None

            if op == 13:  # IS
                if lit is None:
                    return ["any", ["!", ["has", col]], ["==", ["get", col], None]]
                return ["==", ["to-string", ["coalesce", ["get", col], ""]], str(lit)]
            if op == 14:  # IS NOT
                if lit is None:
                    return ["all", ["has", col], ["!=", ["get", col], None]]
                return ["!=", ["to-string", ["coalesce", ["get", col], ""]], str(lit)]

            if lit is None:
                if op == 2:
                    return ["any", ["!", ["has", col]], ["==", ["get", col], None]]
                if op == 3:
                    return ["all", ["has", col], ["!=", ["get", col], None]]
                return None

            is_num = isinstance(lit, (int, float)) and not isinstance(lit, bool)
            cmp_map = {2: "==", 3: "!=", 4: "<=", 5: ">=", 6: "<", 7: ">"}
            if op in cmp_map:
                ml_op = cmp_map[op]
                if is_num:
                    return ["all", ["has", col], [ml_op, ["to-number", ["get", col]], float(lit)]]
                return [ml_op, ["to-string", ["coalesce", ["get", col], ""]], str(lit)]

        return None

    return _convert(root)


def _extract_rule_based_style(renderer, field_names: list[str] | None = None) -> dict:
    """Convert a QgsRuleBasedRenderer tree into a flat ordered MapLibre rule_based spec."""
    extracted_rules: list[dict] = []
    first_sym = None
    else_sym = None

    def _walk(rule, parent_filter: str = "") -> None:
        nonlocal first_sym, else_sym
        if rule is None or not rule.active():
            return
        cur_expr = str(rule.filterExpression() or "").strip()
        is_else = bool(rule.isElse()) if hasattr(rule, "isElse") else False
        if parent_filter and cur_expr and not is_else:
            combined = f"({parent_filter}) AND ({cur_expr})"
        else:
            combined = cur_expr or parent_filter

        sym = rule.symbol()
        if sym is not None:
            sym_d = _symbol_to_maplibre_dict(sym)
            if first_sym is None:
                first_sym = sym_d
            if is_else:
                else_sym = sym_d
                extracted_rules.append(
                    {
                        "label": str(rule.label() or "Autre"),
                        "filter": None,
                        "is_else": True,
                        "symbol": sym_d,
                    }
                )
            else:
                ml_filter = _qgis_expr_to_maplibre_filter(combined, field_names=field_names)
                if ml_filter is not None or not combined:
                    extracted_rules.append(
                        {
                            "label": str(rule.label() or combined or "Règle"),
                            "filter": ml_filter,
                            "is_else": False,
                            "symbol": sym_d,
                        }
                    )

        for child in rule.children():
            _walk(child, "" if is_else else combined)

    try:
        root = renderer.rootRule()
        if root is not None:
            for ch in root.children():
                _walk(ch, "")
    except Exception as exc:
        _logger.debug("Unable to inspect QgsRuleBasedRenderer rules: %s", exc)

    if extracted_rules:
        return {
            "renderer": "rule_based",
            "rules": extracted_rules,
            "default_symbol": else_sym or _hidden_maplibre_symbol(),
            "symbol": first_sym or _symbol_to_maplibre_dict(None),
        }
    return {"renderer": "single", "symbol": first_sym or _symbol_to_maplibre_dict(None)}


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

    field_names = [f.name() for f in layer.fields()]
    renderer = layer.renderer()
    # Unwrap wrapper renderers (e.g., InvertedPolygons, PointCluster, PointDisplacement)
    while renderer is not None and hasattr(renderer, "embeddedRenderer") and callable(renderer.embeddedRenderer):
        inner = renderer.embeddedRenderer()
        if inner is None or inner is renderer:
            break
        renderer = inner

    if isinstance(renderer, QgsSingleSymbolRenderer):
        style["renderer"] = "single"
        style["symbol"] = _symbol_to_maplibre_dict(renderer.symbol())
    elif isinstance(renderer, QgsCategorizedSymbolRenderer):
        style["renderer"] = "categorized"
        style["field"] = _resolve_layer_field_name(str(renderer.classAttribute() or ""), field_names)
        cats = []
        default_sym = None
        for cat in renderer.categories():
            if hasattr(cat, "renderState") and not cat.renderState():
                continue
            sym_d = _symbol_to_maplibre_dict(cat.symbol())
            val = cat.value()
            if val in (None, ""):
                default_sym = sym_d
            elif isinstance(val, (list, tuple)):
                lbl = str(cat.label() or ", ".join(str(x) for x in val))
                for sub_val in val:
                    if sub_val not in (None, ""):
                        cats.append({"value": str(sub_val), "label": lbl, "symbol": sym_d})
            else:
                cats.append(
                    {
                        "value": str(val),
                        "label": str(cat.label() or val),
                        "symbol": sym_d,
                    }
                )
        style["categories"] = cats
        style["default_symbol"] = default_sym or _hidden_maplibre_symbol()
        style["symbol"] = cats[0]["symbol"] if cats else (default_sym or _symbol_to_maplibre_dict(None))
    elif isinstance(renderer, QgsGraduatedSymbolRenderer):
        style["renderer"] = "graduated"
        style["field"] = _resolve_layer_field_name(str(renderer.classAttribute() or ""), field_names)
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
        style["default_symbol"] = _hidden_maplibre_symbol()
        style["symbol"] = ranges[0]["symbol"] if ranges else _symbol_to_maplibre_dict(None)
    elif isinstance(renderer, QgsRuleBasedRenderer):
        rule_spec = _extract_rule_based_style(renderer, field_names=field_names)
        style.update(rule_spec)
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
                field_name = _resolve_layer_field_name(str(pal.fieldName or "").strip(), field_names)
                if field_name:
                    fmt = pal.format()
                    qfont = fmt.font()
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
                        "font_family": str(qfont.family() or "").strip(),
                        "bold": bool(qfont.bold()),
                        "italic": bool(qfont.italic()),
                        "halo_color": halo_col,
                        "halo_width": halo_w,
                    }
    except Exception as exc:
        _logger.debug("Label extraction skipped for %s: %s", layer_id, exc)

    return style


def extract_project_map_themes() -> list[dict]:
    """Extract QGIS Map Themes (name + visible published layer names)."""
    themes: list[dict] = []
    try:
        proj = QgsProject.instance()
        mtc = proj.mapThemeCollection() if hasattr(proj, "mapThemeCollection") else None
        if mtc is None:
            return themes
        id_to_pub = {
            lid: sanitize_identifier(lyr.name())
            for lid, lyr in proj.mapLayers().items()
            if lyr is not None and lyr.isValid()
        }
        for theme_name in mtc.mapThemes():
            vis_ids = list(mtc.mapThemeVisibleLayerIds(theme_name) or [])
            vis_pubs = []
            seen = set()
            for lid in vis_ids:
                pub = id_to_pub.get(lid)
                if pub and pub not in seen:
                    seen.add(pub)
                    vis_pubs.append(pub)
            themes.append({"name": str(theme_name), "visible_layers": vis_pubs})
    except Exception as exc:
        _logger.debug("Unable to extract QGIS map themes: %s", exc)
    return themes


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
