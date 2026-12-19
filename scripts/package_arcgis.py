"""Build and validate a self-contained ArcGIS Pro Python Toolbox ZIP in dist/geosync_studio_arcgis_pro.zip."""

from __future__ import annotations

import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ARCGIS_SRC = REPO_ROOT / "arcgis_pro"
CORE_SRC = REPO_ROOT / "geosync_core"
LICENSE_SRC = REPO_ROOT / "LICENSE"
DIST_DIR = REPO_ROOT / "dist"
ZIP_PATH = DIST_DIR / "geosync_studio_arcgis_pro.zip"

_EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".git", ".vscode"}
_EXCLUDED_EXTS = {".pyc", ".pyo", ".bak"}
_REQUIRED_FILES = {
    "GeoSyncStudio_ArcGISPro/GeoSyncStudio.pyt",
    "GeoSyncStudio_ArcGISPro/arcgis_adapter.py",
    "GeoSyncStudio_ArcGISPro/README.md",
    "GeoSyncStudio_ArcGISPro/geosync_core/__init__.py",
    "GeoSyncStudio_ArcGISPro/LICENSE",
}


def _should_skip(path: Path) -> bool:
    if any(part in _EXCLUDED_DIRS for part in path.parts):
        return True
    return path.suffix.lower() in _EXCLUDED_EXTS


def build_arcgis_zip(output_zip: Path = ZIP_PATH) -> Path:
    """Package GeoSyncStudio.pyt, arcgis_adapter.py, and geosync_core into one portable ZIP."""
    if not ARCGIS_SRC.is_dir():
        raise FileNotFoundError(f"ArcGIS Pro source directory missing: {ARCGIS_SRC}")
    if not CORE_SRC.is_dir():
        raise FileNotFoundError(f"Core library directory missing: {CORE_SRC}")

    output_zip.parent.mkdir(parents=True, exist_ok=True)
    if output_zip.exists():
        output_zip.unlink()

    root_folder = Path("GeoSyncStudio_ArcGISPro")
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(ARCGIS_SRC.rglob("*")):
            if file_path.is_file() and not _should_skip(file_path):
                rel = file_path.relative_to(ARCGIS_SRC)
                zf.write(file_path, root_folder / rel)

        for file_path in sorted(CORE_SRC.rglob("*")):
            if file_path.is_file() and not _should_skip(file_path):
                rel = file_path.relative_to(CORE_SRC)
                zf.write(file_path, root_folder / "geosync_core" / rel)

        if LICENSE_SRC.is_file():
            zf.write(LICENSE_SRC, root_folder / "LICENSE")

    return output_zip


def validate_arcgis_zip(zip_path: Path = ZIP_PATH) -> list[str]:
    """Validate self-contained ArcGIS Pro ZIP structure and cleanliness."""
    if not zip_path.is_file():
        return [f"ZIP absent : {zip_path}"]
    errors: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        for req in sorted(_REQUIRED_FILES):
            if req not in names:
                errors.append(f"Fichier requis manquant : {req}")
        for name in sorted(names):
            if "__pycache__" in name or name.endswith(".pyc"):
                errors.append(f"Fichier cache interdit : {name}")
    return errors


if __name__ == "__main__":
    out = build_arcgis_zip()
    issues = validate_arcgis_zip(out)
    if issues:
        for issue in issues:
            print(f"VALIDATION ERROR: {issue}")
        raise SystemExit(1)
    print(f"Built & validated self-contained ArcGIS Pro ZIP: {out} ({out.stat().st_size} bytes)")
