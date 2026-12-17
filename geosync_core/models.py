"""Pure-Python data models for GeoSync Studio."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class GeoServerConfig:
    """Connection and publishing configuration for a GeoServer instance."""

    url: str
    username: str = "admin"
    password: str = ""
    workspace: str = ""
    non_destructive: bool = True
    timeout: int = 30

    def normalized_url(self) -> str:
        """Return base GeoServer URL without trailing slash or /rest suffix."""
        cleaned = (self.url or "").strip().rstrip("/")
        if cleaned.lower().endswith("/rest"):
            cleaned = cleaned[:-5].rstrip("/")
        return cleaned


@dataclass
class PostGISConfig:
    """Connection configuration for a PostgreSQL / PostGIS database."""

    name: str
    host: str = "localhost"
    port: int = 5432
    database: str = ""
    schema: str = "public"
    username: str = ""
    password: str = ""
    sslmode: str = "prefer"
    authcfg_id: str = ""


@dataclass
class LayerSpec:
    """Framework-agnostic representation of a GIS layer to publish."""

    layer_id: str
    name: str
    published_name: str
    source_type: str  # "postgis" | "vector_file" | "memory" | "raster"
    crs_authid: str = ""
    geometry_type: str = ""
    feature_count: int = -1
    is_postgis: bool = False
    pg_host: str = ""
    pg_port: int = 5432
    pg_database: str = ""
    pg_schema: str = "public"
    pg_table: str = ""
    pg_geom_column: str = ""
    pg_pk_column: str = ""
    pg_authcfg: str = ""
    local_path: str = ""
    style_sld: str = ""
    sld_version: str = "1.1.0"
    opacity: float = 1.0
    svg_assets: dict[str, bytes] = field(default_factory=dict)
    style_hash: str = ""
    group_path: list[str] = field(default_factory=list)
    visible: bool = True
    selected: bool = True


@dataclass
class DiagnosticIssue:
    """Result of a single pre-flight diagnostic check."""

    severity: str  # "ok" | "warning" | "error"
    code: str
    message: str
    layer_id: str = ""
    layer_name: str = ""
    fix_hint: str = ""
    fixable: bool = False
    fix_action: str = ""


@dataclass
class PublishResult:
    """Outcome of publishing a single layer to GeoServer."""

    layer_id: str
    layer_name: str
    published_name: str
    status: str  # "created" | "updated" | "skipped" | "error"
    datastore: str = ""
    style_name: str = ""
    wms_preview_url: str = ""
    message: str = ""
    elapsed_s: float = 0.0


@dataclass
class ProjectPublishReport:
    """Aggregated outcome of publishing a set of project layers."""

    workspace: str
    results: list[PublishResult] = field(default_factory=list)
    layer_group_name: str = ""
    layer_group_preview_url: str = ""
    wms_capabilities_url: str = ""
    elapsed_s: float = 0.0

    @property
    def success_count(self) -> int:
        return sum(1 for r in self.results if r.status in ("created", "updated"))

    @property
    def error_count(self) -> int:
        return sum(1 for r in self.results if r.status == "error")

    @property
    def has_errors(self) -> bool:
        return self.error_count > 0


@dataclass
class SyncDiffReport:
    """Result of an incremental hash-diff style & layer-order Live Sync pass."""

    workspace: str
    updated_styles: list[str] = field(default_factory=list)
    skipped_unchanged: list[str] = field(default_factory=list)
    gwc_purged: list[str] = field(default_factory=list)
    layer_group_updated: bool = False
    errors: dict[str, str] = field(default_factory=dict)
    elapsed_s: float = 0.0
    sync_version: int = 0

    @property
    def updated_count(self) -> int:
        return len(self.updated_styles)

    @property
    def has_errors(self) -> bool:
        return bool(self.errors)


@dataclass
class WebGISLayerConfig:
    """Framework-agnostic configuration for a single layer in the WebGIS viewer."""

    id: str
    name: str
    published_name: str
    mode: str = "geojson"  # "geojson" | "wms"
    geometry_type: str = "polygon"  # "point" | "line" | "polygon" | "raster"
    visible: bool = True
    opacity: float = 1.0
    group_path: list[str] = field(default_factory=list)
    bounds: list[float] | None = None
    data_url: str = ""
    data_urls: list[str] = field(default_factory=list)
    wms_url: str = ""
    wms_layer: str = ""
    legend_url: str = ""
    style: dict = field(default_factory=dict)
    fields: list[str] = field(default_factory=list)
    feature_count: int = -1


@dataclass
class WebGISProjectConfig:
    """Configuration for building an interactive MapLibre GL JS WebGIS bundle."""

    title: str
    subtitle: str = ""
    mode: str = "standalone"  # "standalone" | "geoserver"
    default_basemap: str = "osm"
    bounds: list[float] | None = None
    layers: list[WebGISLayerConfig] = field(default_factory=list)
    themes: list[dict] = field(default_factory=list)
    enable_live_reload: bool = False
    enable_search: bool = True
    enable_measure: bool = True
    enable_geolocation: bool = True
    geoserver_base_url: str = ""
    workspace: str = ""
    docs_url: str = "https://thiamgeo.github.io/geosync-studio/"
    project_crs: str = ""
    engine: str = "maplibre"  # "maplibre" | "leaflet"
    ui_theme: str = "modern"  # "modern" | "floating" | "dark" | "editorial"
    accent_color: str = "#2563EB"
    font_scale: str = "normal"  # "normal" | "large"
    popup_mode: str = "popup"  # "popup" | "panel"
    sidebar_position: str = "left"  # "left" | "right" | "collapsed"
    description: str = ""
    author: str = ""
    enable_attribute_table: bool = True
    enable_export_png: bool = True
    enable_3d_tilt: bool = True
    enable_theme_toggle: bool = True
    enable_fullscreen: bool = True


@dataclass
class CloudflareConfig:
    """Credentials and project settings for Cloudflare Pages Direct Upload."""

    api_token: str = ""
    account_id: str = ""
    project_name: str = ""


@dataclass
class CloudflareDeployResult:
    """Result returned after a Cloudflare Pages deployment."""

    project_name: str
    deployment_id: str
    url: str
    production_url: str
    files_uploaded: int = 0
    files_total: int = 0
    elapsed_s: float = 0.0


@dataclass
class GeoNodeConfig:
    """Connection settings for an open-source GeoNode portal (API v2)."""

    url: str = ""
    username: str = ""
    password: str = ""
    api_token: str = ""
    timeout: int = 45

    def normalized_url(self) -> str:
        """Return clean GeoNode base URL without trailing slash or /api/v2 suffix."""
        cleaned = (self.url or "").strip().rstrip("/")
        if cleaned.lower().endswith("/api/v2"):
            cleaned = cleaned[:-7].rstrip("/")
        return cleaned


@dataclass
class GeoNodeUploadResult:
    """Outcome of publishing a single dataset + SLD style to GeoNode API v2."""

    layer_name: str
    status: str  # "uploaded" | "processed" | "error"
    execution_id: str = ""
    dataset_url: str = ""
    message: str = ""
    elapsed_s: float = 0.0
