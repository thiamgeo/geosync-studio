"""Secret-free team/lab profile (.geosync.json) serialization & validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PROFILE_SCHEMA_VERSION = 1
FORBIDDEN_SECRET_KEYS = frozenset(
    {
        "password",
        "api_token",
        "token",
        "secret",
        "authcfg_id",
        "pg_authcfg",
        "cf_authcfg",
        "geonode_authcfg",
    }
)


def sanitize_profile_dict(value: Any) -> Any:
    """Recursively strip all secret/credential fields from a profile payload."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in FORBIDDEN_SECRET_KEYS or kl.endswith("_password") or kl.endswith("_token"):
                continue
            cleaned[str(k)] = sanitize_profile_dict(v)
        return cleaned
    if isinstance(value, list):
        return [sanitize_profile_dict(item) for item in value]
    return value


def export_profile(path: str | Path, profile: dict[str, Any]) -> Path:
    """Write a sanitized .geosync.json team profile to disk (never stores secrets)."""
    if not isinstance(profile, dict):
        raise ValueError("Le profil doit être un dictionnaire JSON.")
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    sanitized = sanitize_profile_dict(profile)
    sanitized["schema_version"] = PROFILE_SCHEMA_VERSION
    dest.write_text(
        json.dumps(sanitized, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return dest


def import_profile(path: str | Path) -> dict[str, Any]:
    """Load and validate a .geosync.json profile, stripping any forbidden keys."""
    src = Path(path)
    if not src.is_file():
        raise FileNotFoundError(f"Fichier profil introuvable : {src}")
    raw = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Format .geosync.json invalide : objet JSON attendu.")
    version = raw.get("schema_version", 1)
    if not isinstance(version, int) or version < 1:
        raise ValueError(f"Version de schéma .geosync.json invalide : {version}")
    return sanitize_profile_dict(raw)
