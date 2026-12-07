"""Build and validate a self-contained QGIS plugin ZIP in dist/geosync_studio.zip."""

from __future__ import annotations

import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_SRC = REPO_ROOT / "qgis_plugin" / "geosync_studio"
CORE_SRC = REPO_ROOT / "geosync_core"
LICENSE_SRC = REPO_ROOT / "LICENSE"
DIST_DIR = REPO_ROOT / "dist"
ZIP_PATH = DIST_DIR / "geosync_studio.zip"

_EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".git", ".vscode"}
_EXCLUDED_EXTS = {".pyc", ".pyo", ".bak"}
_REQUIRED_ARCHIVE_FILES = {
    "geosync_studio/metadata.txt",
    "geosync_studio/__init__.py",
    "geosync_studio/LICENSE",
    "geosync_studio/resources/icon.svg",
    "geosync_studio/geosync_core/__init__.py",
}
_FORBIDDEN_TEXT_PATTERNS = ("LENOVO", "C:\\Users", "localhost:8083")


def _should_skip(path: Path) -> bool:
    if any(part in _EXCLUDED_DIRS for part in path.parts):
        return True
    return path.suffix.lower() in _EXCLUDED_EXTS


def build_plugin_zip(output_zip: Path = ZIP_PATH) -> Path:
    if not PLUGIN_SRC.is_dir():
        raise FileNotFoundError(f"Plugin source directory missing: {PLUGIN_SRC}")
    if not CORE_SRC.is_dir():
        raise FileNotFoundError(f"Core library directory missing: {CORE_SRC}")

    output_zip.parent.mkdir(parents=True, exist_ok=True)
    if output_zip.exists():
        output_zip.unlink()

    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(PLUGIN_SRC.rglob("*")):
            if file_path.is_file() and not _should_skip(file_path):
                rel = file_path.relative_to(PLUGIN_SRC)
                zf.write(file_path, Path("geosync_studio") / rel)

        for file_path in sorted(CORE_SRC.rglob("*")):
            if file_path.is_file() and not _should_skip(file_path):
                rel = file_path.relative_to(CORE_SRC)
                zf.write(file_path, Path("geosync_studio") / "geosync_core" / rel)

        if LICENSE_SRC.is_file():
            zf.write(LICENSE_SRC, "geosync_studio/LICENSE")

    return output_zip


def validate_plugin_zip(zip_path: Path = ZIP_PATH) -> list[str]:
    """Validate QGIS Official Plugins Repository packaging rules; return warnings/errors."""
    errors: list[str] = []
    if not zip_path.is_file():
        return [f"ZIP absent : {zip_path}"]

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        for req in sorted(_REQUIRED_ARCHIVE_FILES):
            if req not in names:
                errors.append(f"Fichier requis manquant dans le ZIP : {req}")

        for name in sorted(names):
            if "__pycache__" in name or name.endswith(".pyc"):
                errors.append(f"Fichier binaire/cache interdit : {name}")
            if name.lower().endswith((".py", ".txt", ".js", ".html", ".css")):
                text = zf.read(name).decode("utf-8", errors="replace")
                for bad in _FORBIDDEN_TEXT_PATTERNS:
                    if bad in text:
                        errors.append(f"Motif privé '{bad}' détecté dans {name}")

    return errors


if __name__ == "__main__":
    out = build_plugin_zip()
    issues = validate_plugin_zip(out)
    if issues:
        for issue in issues:
            print(f"VALIDATION ERROR: {issue}")
        raise SystemExit(1)
    print(f"Built & validated self-contained QGIS plugin ZIP: {out} ({out.stat().st_size} bytes)")
