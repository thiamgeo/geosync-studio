"""QGIS Plugin entry point for GeoSync Studio."""

from __future__ import annotations

import sys
from pathlib import Path


def _ensure_core_on_path() -> None:
    """Locate geosync_core whether bundled inside the plugin ZIP or in repo dev layout."""
    plugin_dir = Path(__file__).resolve().parent
    for candidate in (plugin_dir, *plugin_dir.parents[:4]):
        if (candidate / "geosync_core" / "__init__.py").is_file():
            cand_str = str(candidate)
            if cand_str not in sys.path:
                sys.path.insert(0, cand_str)
            return


def _clear_stale_core_modules() -> None:
    """Clear cached geosync_core modules on plugin reload so new versions load cleanly."""
    for mod_name in list(sys.modules):
        if mod_name == "geosync_core" or mod_name.startswith("geosync_core."):
            del sys.modules[mod_name]


_ensure_core_on_path()
_clear_stale_core_modules()


def classFactory(iface):  # noqa: N802 (QGIS plugin API name)
    """Instantiate the GeoSync Studio QGIS plugin."""
    _ensure_core_on_path()
    from .plugin import GeoSyncStudioPlugin

    return GeoSyncStudioPlugin(iface)
