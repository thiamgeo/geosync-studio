"""Custom exceptions and Windows/French PostgreSQL error decoding for geosync_core."""

from __future__ import annotations


class GeoSyncError(Exception):
    """Base exception for all GeoSync Studio errors."""


class GeoServerConnectionError(GeoSyncError):
    """Raised when GeoServer cannot be reached over HTTP/HTTPS."""


class GeoServerAuthError(GeoSyncError):
    """Raised when GeoServer rejects credentials or lacks permissions (401/403)."""


class GeoServerAPIError(GeoSyncError):
    """Raised when GeoServer REST API returns an unexpected HTTP error (>= 400)."""

    def __init__(
        self,
        status_code: int,
        url: str,
        response_text: str = "",
        message: str = "",
    ) -> None:
        self.status_code = status_code
        self.url = url
        self.response_text = response_text
        detail = message or f"GeoServer API error HTTP {status_code} on {url}"
        if response_text:
            snippet = response_text.strip()
            if len(snippet) > 400:
                snippet = snippet[:400] + "..."
            detail = f"{detail}: {snippet}"
        super().__init__(detail)


class PostGISConnectionError(GeoSyncError):
    """Raised when connecting to or querying PostgreSQL/PostGIS fails."""


class DiagnosticError(GeoSyncError):
    """Raised when pre-flight project diagnostics encounter a fatal issue."""


def decode_pg_error(exc: Exception) -> str:
    """Decode PostgreSQL/psycopg2 errors safely on Windows French locales (cp1252/utf-8).

    On Windows with French PostgreSQL installations, libpq/server messages may arrive
    as UTF-8, Windows-1252 (cp1252), or latin-1 bytes, or as strings with replacement
    artifacts. This helper decodes cleanly without raising UnicodeDecodeError.
    """
    raw_bytes: bytes | None = None

    # psycopg2 errors sometimes carry pgerror (str) or args containing bytes
    for attr in ("pgerror",):
        val = getattr(exc, attr, None)
        if isinstance(val, bytes):
            raw_bytes = val
            break
        if isinstance(val, str) and val:
            return val.strip()

    if raw_bytes is None and getattr(exc, "args", None):
        first = exc.args[0]
        if isinstance(first, bytes):
            raw_bytes = first

    if raw_bytes is not None:
        for encoding in ("utf-8", "cp1252", "latin-1"):
            try:
                return raw_bytes.decode(encoding).strip()
            except UnicodeDecodeError:
                continue
        return raw_bytes.decode("utf-8", errors="replace").strip()

    try:
        return str(exc).strip()
    except Exception:
        return repr(exc)
