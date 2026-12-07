"""PostgreSQL / PostGIS inspection helpers with zero QGIS dependency."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from .exceptions import PostGISConnectionError, decode_pg_error
from .models import PostGISConfig


def sanitize_identifier(name: str, fallback: str = "layer") -> str:
    """Convert any layer/database name into a clean lowercase GeoServer/PostGIS identifier.

    - Normalizes Unicode accents (e.g. 'Échantillon' -> 'echantillon').
    - Replaces whitespace and non-[a-zA-Z0-9_] characters with '_'.
    - Collapses consecutive underscores and strips leading/trailing underscores.
    - Prepends 'l_' if the identifier starts with a digit.
    """
    text = (name or "").strip()
    if not text:
        return fallback
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", ascii_text)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_").lower()
    if not cleaned:
        return fallback
    if cleaned[0].isdigit():
        cleaned = f"l_{cleaned}"
    return cleaned


def validate_pg_name(name: str) -> list[str]:
    """Detect problematic characters (spaces, accents, quotes, etc.) in PG identifiers."""
    issues: list[str] = []
    if not name:
        issues.append("Nom vide.")
        return issues
    if any(ch.isspace() for ch in name):
        issues.append("Contient des espaces.")
    if any(ord(ch) > 127 for ch in name):
        issues.append("Contient des caractères accentués ou non-ASCII.")
    if any(ch in ('"', "'", ";", ".", "\\", "/") for ch in name):
        issues.append("Contient des caractères spéciaux réservés.")
    if name[0].isdigit():
        issues.append("Commence par un chiffre.")
    return issues


class PostGISInspector:
    """Inspects PostgreSQL/PostGIS databases using psycopg2 (lazy-imported)."""

    @staticmethod
    def _import_psycopg2():
        try:
            import psycopg2  # type: ignore

            return psycopg2
        except ImportError as exc:
            raise PostGISConnectionError(
                "Le module Python 'psycopg2' est requis pour inspecter PostgreSQL/PostGIS."
            ) from exc

    def _connect(self, pg_config: PostGISConfig, timeout: int = 8) -> Any:
        psycopg2 = self._import_psycopg2()
        try:
            return psycopg2.connect(
                host=pg_config.host or "localhost",
                port=int(pg_config.port or 5432),
                dbname=pg_config.database,
                user=pg_config.username,
                password=pg_config.password,
                sslmode=pg_config.sslmode or "prefer",
                connect_timeout=timeout,
            )
        except Exception as exc:
            raise PostGISConnectionError(decode_pg_error(exc)) from exc

    def test_connection(self, pg_config: PostGISConfig) -> dict[str, str]:
        """Verify PostgreSQL connectivity and PostGIS availability."""
        if not pg_config.database:
            raise PostGISConnectionError("Nom de base de données PostgreSQL manquant.")

        conn = self._connect(pg_config)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT version();")
                pg_version = cur.fetchone()[0]
                postgis_version = ""
                try:
                    cur.execute("SELECT PostGIS_Version();")
                    row = cur.fetchone()
                    postgis_version = row[0] if row else ""
                except Exception:
                    conn.rollback()
                    postgis_version = ""
            return {
                "pg_version": str(pg_version),
                "postgis_version": str(postgis_version),
            }
        except Exception as exc:
            raise PostGISConnectionError(decode_pg_error(exc)) from exc
        finally:
            conn.close()

    def list_spatial_tables(
        self,
        pg_config: PostGISConfig,
        schema: str | None = None,
    ) -> list[dict[str, Any]]:
        """List spatial tables registered in geometry_columns and geography_columns."""
        conn = self._connect(pg_config)
        tables: list[dict[str, Any]] = []
        try:
            with conn.cursor() as cur:
                if schema:
                    cur.execute(
                        """
                        SELECT f_table_schema, f_table_name, f_geometry_column, srid, type
                        FROM geometry_columns
                        WHERE f_table_schema = %s
                        ORDER BY f_table_schema, f_table_name;
                        """,
                        (schema,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT f_table_schema, f_table_name, f_geometry_column, srid, type
                        FROM geometry_columns
                        ORDER BY f_table_schema, f_table_name;
                        """
                    )
                for row in cur.fetchall():
                    tables.append(
                        {
                            "schema": row[0],
                            "table": row[1],
                            "geom_column": row[2],
                            "srid": int(row[3]) if row[3] is not None else 0,
                            "geometry_type": str(row[4] or ""),
                        }
                    )

                try:
                    if schema:
                        cur.execute(
                            """
                            SELECT f_table_schema, f_table_name, f_geography_column, srid, type
                            FROM geography_columns
                            WHERE f_table_schema = %s
                            ORDER BY f_table_schema, f_table_name;
                            """,
                            (schema,),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT f_table_schema, f_table_name, f_geography_column, srid, type
                            FROM geography_columns
                            ORDER BY f_table_schema, f_table_name;
                            """
                        )
                    seen = {(t["schema"], t["table"], t["geom_column"]) for t in tables}
                    for row in cur.fetchall():
                        key = (row[0], row[1], row[2])
                        if key not in seen:
                            tables.append(
                                {
                                    "schema": row[0],
                                    "table": row[1],
                                    "geom_column": row[2],
                                    "srid": int(row[3]) if row[3] is not None else 4326,
                                    "geometry_type": str(row[4] or ""),
                                }
                            )
                except Exception:
                    conn.rollback()
            return tables
        except Exception as exc:
            raise PostGISConnectionError(decode_pg_error(exc)) from exc
        finally:
            conn.close()

    def table_exists(
        self,
        pg_config: PostGISConfig,
        schema: str,
        table_name: str,
    ) -> bool:
        """Check whether a table exists in the given schema."""
        conn = self._connect(pg_config)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM information_schema.tables
                        WHERE table_schema = %s AND table_name = %s
                    );
                    """,
                    (schema, table_name),
                )
                row = cur.fetchone()
                return bool(row and row[0])
        except Exception as exc:
            raise PostGISConnectionError(decode_pg_error(exc)) from exc
        finally:
            conn.close()

    def inspect_table(
        self,
        pg_config: PostGISConfig,
        schema: str,
        table_name: str,
    ) -> dict[str, Any]:
        """Return geometry column, SRID, primary key, and row count estimate for a table."""
        conn = self._connect(pg_config)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM information_schema.tables
                        WHERE table_schema = %s AND table_name = %s
                    );
                    """,
                    (schema, table_name),
                )
                exists = bool(cur.fetchone()[0])
                if not exists:
                    return {
                        "exists": False,
                        "schema": schema,
                        "table": table_name,
                        "geom_column": "",
                        "srid": 0,
                        "geometry_type": "",
                        "pk_column": "",
                        "row_count": 0,
                    }

                cur.execute(
                    """
                    SELECT f_geometry_column, srid, type
                    FROM geometry_columns
                    WHERE f_table_schema = %s AND f_table_name = %s
                    LIMIT 1;
                    """,
                    (schema, table_name),
                )
                geom_row = cur.fetchone()
                geom_col = geom_row[0] if geom_row else ""
                srid = int(geom_row[1]) if geom_row and geom_row[1] is not None else 0
                geom_type = str(geom_row[2]) if geom_row and geom_row[2] else ""

                cur.execute(
                    """
                    SELECT a.attname
                    FROM pg_index i
                    JOIN pg_attribute a
                      ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
                    JOIN pg_class c ON c.oid = i.indrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = %s AND c.relname = %s AND i.indisprimary
                    LIMIT 1;
                    """,
                    (schema, table_name),
                )
                pk_row = cur.fetchone()
                pk_col = str(pk_row[0]) if pk_row else ""

                cur.execute(
                    """
                    SELECT reltuples::bigint
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = %s AND c.relname = %s;
                    """,
                    (schema, table_name),
                )
                cnt_row = cur.fetchone()
                row_count = int(cnt_row[0]) if cnt_row and cnt_row[0] is not None else -1

                return {
                    "exists": True,
                    "schema": schema,
                    "table": table_name,
                    "geom_column": geom_col,
                    "srid": srid,
                    "geometry_type": geom_type,
                    "pk_column": pk_col,
                    "row_count": row_count,
                }
        except Exception as exc:
            raise PostGISConnectionError(decode_pg_error(exc)) from exc
        finally:
            conn.close()
