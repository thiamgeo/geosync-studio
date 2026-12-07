"""geosync_core — Pure-Python GeoServer, PostGIS, GeoNode & WebGIS publishing engine."""

from .cloudflare_deployer import (
    CloudflarePagesDeployer,
    blake3_hash,
    compute_cf_asset_hash,
    sanitize_project_name,
)
from .diagnostics import ProjectDiagnostics
from .exceptions import (
    DiagnosticError,
    GeoServerAPIError,
    GeoServerAuthError,
    GeoServerConnectionError,
    GeoSyncError,
    PostGISConnectionError,
    decode_pg_error,
)
from .geonode_client import GeoNodeClient
from .geoserver_client import GeoServerClient
from .models import (
    CloudflareConfig,
    CloudflareDeployResult,
    DiagnosticIssue,
    GeoNodeConfig,
    GeoNodeUploadResult,
    GeoServerConfig,
    LayerSpec,
    PostGISConfig,
    ProjectPublishReport,
    PublishResult,
    SyncDiffReport,
    WebGISLayerConfig,
    WebGISProjectConfig,
)
from .postgis_inspector import PostGISInspector, sanitize_identifier, validate_pg_name
from .profile_io import (
    PROFILE_SCHEMA_VERSION,
    export_profile,
    import_profile,
    sanitize_profile_dict,
)
from .qr_generator import encode_qr_matrix, qr_to_data_uri, qr_to_svg, qr_to_svg_bytes
from .style_engine import PreparedStyle, StyleEngine, StyleHistoryStore, StyleRevision
from .sync_manager import SyncManager
from .webgis_builder import WebGISBuilder
from .webgis_server import CloudflaredTunnel, WebGISServer, get_lan_ip

__version__ = "1.0.1"

__all__ = [
    "__version__",
    "GeoSyncError",
    "GeoServerConnectionError",
    "GeoServerAuthError",
    "GeoServerAPIError",
    "PostGISConnectionError",
    "DiagnosticError",
    "decode_pg_error",
    "GeoServerConfig",
    "PostGISConfig",
    "LayerSpec",
    "DiagnosticIssue",
    "PublishResult",
    "ProjectPublishReport",
    "SyncDiffReport",
    "WebGISLayerConfig",
    "WebGISProjectConfig",
    "CloudflareConfig",
    "CloudflareDeployResult",
    "GeoNodeConfig",
    "GeoNodeUploadResult",
    "PreparedStyle",
    "StyleRevision",
    "StyleEngine",
    "StyleHistoryStore",
    "GeoServerClient",
    "GeoNodeClient",
    "PostGISInspector",
    "sanitize_identifier",
    "validate_pg_name",
    "ProjectDiagnostics",
    "SyncManager",
    "PROFILE_SCHEMA_VERSION",
    "export_profile",
    "import_profile",
    "sanitize_profile_dict",
    "encode_qr_matrix",
    "qr_to_svg",
    "qr_to_svg_bytes",
    "qr_to_data_uri",
    "WebGISBuilder",
    "CloudflarePagesDeployer",
    "blake3_hash",
    "compute_cf_asset_hash",
    "sanitize_project_name",
    "WebGISServer",
    "CloudflaredTunnel",
    "get_lan_ip",
]
