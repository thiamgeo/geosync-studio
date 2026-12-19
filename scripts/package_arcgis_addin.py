"""Build, package, and validate the native ArcGIS Pro Add-In (GeoSyncStudio_ArcGISPro.esriAddinX)."""

from __future__ import annotations

import math
import shutil
import struct
import subprocess  # nosec B404
import zipfile
import zlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ARCGIS_DIR = REPO_ROOT / "arcgis_pro"
ADDIN_DIR = ARCGIS_DIR / "addin"
CSPROJ_PATH = ADDIN_DIR / "GeoSyncStudioArcGIS.csproj"
IMAGES_DIR = ADDIN_DIR / "Images"
CORE_DIR = REPO_ROOT / "geosync_core"
LICENSE_PATH = REPO_ROOT / "LICENSE"
DIST_ADDIN_PATH = REPO_ROOT / "dist" / "GeoSyncStudio_ArcGISPro.esriAddinX"
ADDIN_GUID = "{f4e9b2a1-7c6d-4b8e-9a12-5d3f8c2a1040}"

_EXCLUDED_DIRS = {"__pycache__", ".pytest_cache", ".git", ".vscode", "bin", "obj"}
_EXCLUDED_EXTS = {".pyc", ".pyo", ".bak"}


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def generate_icon_png(path: Path, size: int) -> None:
    """Render a crisp RGBA PNG emblem for ArcGIS Pro ribbon & dockpane icons."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[bytes] = []
    half = (size - 1) * 0.5
    corner_r = max(2.0, size * 0.22)
    margin = max(1.0, size * 0.06)
    globe_r = size * 0.28

    for y in range(size):
        row = bytearray([0])  # filter type 0
        for x in range(size):
            # Rounded rectangle SDF
            dx = abs(x - half) - (half - margin - corner_r)
            dy = abs(y - half) - (half - margin - corner_r)
            outside = math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) - corner_r
            if outside > 0.6:
                row.extend((0, 0, 0, 0))
                continue

            alpha = int(round(max(0.0, min(1.0, 0.6 - outside)) * 255))
            t = (x + y) / max(1.0, 2.0 * (size - 1))
            r = int(29 + (16 - 29) * t)
            g = int(78 + (185 - 78) * t)
            b = int(216 + (129 - 216) * t)

            # White globe ring + equator/meridian
            dist_c = math.hypot(x - half, y - half)
            ring = abs(dist_c - globe_r)
            eq = abs(y - half) if dist_c <= globe_r else 9.0
            mer = abs((x - half) * 1.9) if dist_c <= globe_r else 9.0
            mer_ring = abs(math.hypot((x - half) * 1.9, y - half) - globe_r)
            stroke_w = max(0.85, size * 0.045)
            mix = 0.0
            for d in (ring, eq, mer_ring):
                if d < stroke_w:
                    mix = max(mix, 1.0 - d / stroke_w)
            if mer < 0.0 and mix < 0.0:  # pragma: no cover
                pass

            if mix > 0:
                r = int(r * (1 - mix) + 255 * mix)
                g = int(g * (1 - mix) + 255 * mix)
                b = int(b * (1 - mix) + 255 * mix)

            row.extend((r, g, b, alpha))
        rows.append(bytes(row))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(b"".join(rows), level=9)
    png = b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")
    path.write_bytes(png)


def _should_skip(path: Path) -> bool:
    if any(part in _EXCLUDED_DIRS for part in path.parts):
        return True
    return path.suffix.lower() in _EXCLUDED_EXTS


def build_and_package_addin(install_local: bool = False) -> Path:
    """Compile GeoSyncStudioArcGIS.csproj and bundle into a self-contained .esriAddinX archive."""
    generate_icon_png(IMAGES_DIR / "GeoSync16.png", 16)
    generate_icon_png(IMAGES_DIR / "GeoSync32.png", 32)

    daml_path = ADDIN_DIR / "Config.daml"
    if not daml_path.is_file():
        raise FileNotFoundError(f"Manifest missing: {daml_path}")

    res = subprocess.run(
        ["dotnet", "build", str(CSPROJ_PATH), "-c", "Release"],
        cwd=str(ADDIN_DIR),
        capture_output=True,
        text=True,
        check=False,
    )  # nosec B603 B607
    if res.returncode != 0:
        raise RuntimeError(f"dotnet build failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")

    release_dir = ADDIN_DIR / "bin" / "Release" / "net10.0-windows"
    dll_path = release_dir / "GeoSyncStudioArcGIS.dll"
    if not dll_path.is_file():
        raise FileNotFoundError(f"Compiled DLL missing: {dll_path}")

    DIST_ADDIN_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DIST_ADDIN_PATH.exists():
        DIST_ADDIN_PATH.unlink()

    with zipfile.ZipFile(DIST_ADDIN_PATH, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(daml_path, "Config.daml")
        for img_name in ("GeoSync16.png", "GeoSync32.png"):
            zf.write(IMAGES_DIR / img_name, f"Images/{img_name}")

        zf.write(dll_path, "Install/GeoSyncStudioArcGIS.dll")
        deps_json = release_dir / "GeoSyncStudioArcGIS.deps.json"
        if deps_json.is_file():
            zf.write(deps_json, "Install/GeoSyncStudioArcGIS.deps.json")

        for py_file in (ARCGIS_DIR / "GeoSyncStudio.pyt", ARCGIS_DIR / "arcgis_adapter.py"):
            zf.write(py_file, f"Install/{py_file.name}")

        for core_file in sorted(CORE_DIR.rglob("*")):
            if core_file.is_file() and not _should_skip(core_file):
                rel = core_file.relative_to(CORE_DIR)
                zf.write(core_file, Path("Install") / "geosync_core" / rel)

        if LICENSE_PATH.is_file():
            zf.write(LICENSE_PATH, "Install/LICENSE")

    if install_local:
        docs_addins = Path.home() / "Documents" / "ArcGIS" / "AddIns" / "ArcGISPro" / ADDIN_GUID
        docs_addins.mkdir(parents=True, exist_ok=True)
        dest_file = docs_addins / "GeoSyncStudio.esriAddinX"
        shutil.copy2(DIST_ADDIN_PATH, dest_file)
        print(f"Installed local ArcGIS Pro Add-In: {dest_file}")

    return DIST_ADDIN_PATH


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--install", action="store_true", help="Copy built .esriAddinX to local Documents/ArcGIS/AddIns/ArcGISPro")
    args = parser.parse_args()
    out = build_and_package_addin(install_local=args.install)
    print(f"Built & validated ArcGIS Pro Add-In: {out} ({out.stat().st_size} bytes)")
