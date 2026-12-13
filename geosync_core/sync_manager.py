"""Non-destructive project publishing, hash-diff Live Sync, and style rollback."""

from __future__ import annotations

import logging
import os
import tempfile
import time
from typing import Callable

from .geoserver_client import GeoServerClient
from .models import (
    LayerSpec,
    PostGISConfig,
    ProjectPublishReport,
    PublishResult,
    SyncDiffReport,
)
from .postgis_inspector import PostGISInspector, sanitize_identifier
from .style_engine import PreparedStyle, StyleEngine, StyleHistoryStore, StyleRevision

_logger = logging.getLogger(__name__)


class SyncManager:
    """Coordinates non-destructive publishing, fast hash-diff Live Sync, and rollback."""

    def __init__(
        self,
        gs_client: GeoServerClient,
        pg_inspector: PostGISInspector | None = None,
        style_engine: StyleEngine | None = None,
        history_store: StyleHistoryStore | None = None,
        on_sync_event: Callable[[int, list[str]], None] | None = None,
    ) -> None:
        self.gs_client = gs_client
        self.pg_inspector = pg_inspector
        self.style_engine = style_engine or StyleEngine()
        self.history_store = history_store
        self.on_sync_event = on_sync_event
        self._sync_version = 0
        self._attr_cache: dict[tuple[str, str], list[str]] = {}

    def _layer_attributes(
        self,
        workspace: str,
        pub_name: str,
        refresh: bool = False,
    ) -> list[str]:
        """Real attribute names published in GeoServer (cached); [] when unavailable."""
        key = (workspace, pub_name)
        if not refresh and key in self._attr_cache:
            return self._attr_cache[key]
        attrs: list[str] = []
        try:
            info = self.gs_client.get_featuretype_info(workspace, pub_name)
            if isinstance(info, dict):
                raw_attrs = info.get("attributes") or []
                if isinstance(raw_attrs, (list, tuple)):
                    attrs = [str(a) for a in raw_attrs]
        except Exception:
            attrs = []
        self._attr_cache[key] = attrs
        return attrs

    def _validate_style_or_fallback(self, workspace: str, pub_name: str) -> str:
        """Check that WMS can render the layer; on failure switch to the generic style.

        Returns the GeoServer error message, or "" when the layer renders correctly.
        """
        try:
            err = self.gs_client.check_layer_renders(workspace, pub_name)
        except Exception:
            return ""
        if not isinstance(err, str) or not err:
            return ""
        try:
            self.gs_client.assign_layer_style(workspace, pub_name, "generic")
        except Exception as exc:
            _logger.debug(
                "Fallback to generic style failed for %s:%s: %s",
                workspace,
                pub_name,
                exc,
            )
        return err

    def _upload_prepared_style(
        self,
        workspace: str,
        pub_name: str,
        prepared: PreparedStyle,
    ) -> str:
        """Upload prepared style (as ZIP if SVG assets exist, else raw/validated SLD)."""
        if prepared.svg_assets:
            zip_bytes = self.style_engine.build_style_zip(
                style_name=prepared.style_name,
                sld_xml=prepared.sld_xml,
                svg_assets=prepared.svg_assets,
            )
            self.gs_client.publish_style_zip(
                style_name=prepared.style_name,
                zip_bytes=zip_bytes,
                workspace=workspace,
            )
        else:
            self.gs_client.publish_style(
                style_name=prepared.style_name,
                sld_xml=prepared.sld_xml,
                workspace=workspace,
                sld_version=prepared.sld_version,
            )

        self.gs_client.assign_layer_style(
            workspace=workspace,
            layer_name=pub_name,
            style_name=prepared.style_name,
            style_workspace=workspace,
        )
        return prepared.style_name

    def publish_project(
        self,
        layers: list[LayerSpec],
        workspace: str,
        mode: str = "geopackage",
        pg_config: PostGISConfig | None = None,
        pg_configs_by_db: dict[str, PostGISConfig] | None = None,
        gpkg_exporter: Callable[[LayerSpec, str], str] | None = None,
        postgis_importer: Callable[[LayerSpec, PostGISConfig], None] | None = None,
        import_local_to_postgis: bool = False,
        create_layer_group: bool = False,
        layer_group_name: str = "",
        on_progress: Callable[[int, int, str], None] | None = None,
        svg_search_paths: list[str] | None = None,
    ) -> ProjectPublishReport:
        """Publish selected layers non-destructively to GeoServer."""
        t_start = time.monotonic()
        selected = [lyr for lyr in layers if lyr.selected]
        results: list[PublishResult] = []
        published_for_group: list[str] = []

        self.gs_client.ensure_workspace(workspace)

        ensured_stores: dict[str, str] = {}
        total = len(selected)

        with tempfile.TemporaryDirectory(prefix="geosync_") as tmp_dir:
            for idx, layer in enumerate(selected, start=1):
                if on_progress:
                    on_progress(idx, total, f"Publication de '{layer.name}' ({idx}/{total})...")

                layer_t0 = time.monotonic()
                pub_name = sanitize_identifier(layer.published_name or layer.name)

                try:
                    status = "updated"
                    store_name = ""

                    if layer.source_type == "raster":
                        if not layer.local_path or not os.path.isfile(layer.local_path):
                            raise ValueError(
                                f"Chemin raster introuvable pour '{layer.name}' : {layer.local_path}"
                            )
                        store_name = f"raster_{pub_name}"
                        existed = self.gs_client.coveragestore_exists(workspace, store_name)
                        self.gs_client.upload_geotiff(
                            workspace=workspace,
                            store_name=store_name,
                            tif_path=layer.local_path,
                            coverage_name=pub_name,
                        )
                        status = "updated" if existed else "created"

                    elif mode == "postgis" and layer.is_postgis:
                        target_pg = self._resolve_layer_pg_config(layer, pg_config, pg_configs_by_db)
                        if target_pg is None:
                            raise ValueError(
                                f"Aucune configuration PostGIS trouvée pour la couche '{layer.name}'."
                            )
                        store_name = f"pg_{sanitize_identifier(target_pg.database, 'postgis')}"
                        if store_name not in ensured_stores:
                            self.gs_client.ensure_postgis_datastore(workspace, store_name, target_pg)
                            ensured_stores[store_name] = "ok"

                        status = self.gs_client.publish_postgis_table(
                            workspace=workspace,
                            store_name=store_name,
                            native_table=layer.pg_table,
                            published_name=pub_name,
                            title=layer.name,
                            srs=layer.crs_authid or None,
                        )

                    elif mode == "postgis" and import_local_to_postgis and pg_config is not None:
                        if postgis_importer is None:
                            raise ValueError(
                                "Import PostGIS demandé mais aucun exportateur PostGIS fourni."
                            )
                        postgis_importer(layer, pg_config)
                        store_name = f"pg_{sanitize_identifier(pg_config.database, 'postgis')}"
                        if store_name not in ensured_stores:
                            self.gs_client.ensure_postgis_datastore(workspace, store_name, pg_config)
                            ensured_stores[store_name] = "ok"

                        status = self.gs_client.publish_postgis_table(
                            workspace=workspace,
                            store_name=store_name,
                            native_table=pub_name,
                            published_name=pub_name,
                            title=layer.name,
                            srs=layer.crs_authid or None,
                        )

                    else:
                        if gpkg_exporter is None:
                            raise ValueError(
                                "Export GeoPackage requis mais aucun exportateur fourni."
                            )
                        gpkg_path = gpkg_exporter(layer, tmp_dir)
                        store_name = f"gpkg_{pub_name}"
                        existed = self.gs_client.datastore_exists(workspace, store_name)
                        self.gs_client.upload_geopackage(
                            workspace=workspace,
                            store_name=store_name,
                            gpkg_path=gpkg_path,
                            configure="all",
                            update="overwrite",
                        )
                        status = "updated" if existed else "created"

                    # High-fidelity SLD style upload (SVG ZIP + opacity + labels + history)
                    style_name = ""
                    extra_msg = ""
                    if layer.style_sld:
                        try:
                            prepared = self.style_engine.prepare_sld(
                                raw_sld_xml=layer.style_sld,
                                published_name=pub_name,
                                sld_version=layer.sld_version,
                                layer_opacity=layer.opacity,
                                svg_search_paths=svg_search_paths,
                                layer_attributes=self._layer_attributes(
                                    workspace, pub_name, refresh=True
                                ),
                            )
                            style_name = self._upload_prepared_style(workspace, pub_name, prepared)
                            layer.style_hash = prepared.style_hash
                            layer.svg_assets = dict(prepared.svg_assets)
                            if self.history_store is not None:
                                self.history_store.record(
                                    workspace,
                                    pub_name,
                                    prepared,
                                    note="Publication",
                                )
                            self.gs_client.truncate_gwc_layer(workspace, pub_name)
                            render_err = self._validate_style_or_fallback(workspace, pub_name)
                            if render_err:
                                style_name = "generic"
                                extra_msg = (
                                    "Donnée publiée, mais le style SLD est refusé par GeoServer "
                                    f"({render_err}) ; style par défaut appliqué."
                                )
                        except Exception as style_exc:
                            style_name = ""
                            extra_msg = f"Donnée publiée, mais style SLD ignoré ({style_exc})"

                    preview_url = self.gs_client.get_wms_preview_url(
                        workspace=workspace,
                        layer_name=pub_name,
                        srs=layer.crs_authid or "EPSG:4326",
                    )
                    results.append(
                        PublishResult(
                            layer_id=layer.layer_id,
                            layer_name=layer.name,
                            published_name=pub_name,
                            status=status,
                            datastore=store_name,
                            style_name=style_name,
                            wms_preview_url=preview_url,
                            message=extra_msg or "Publiée avec succès",
                            elapsed_s=round(time.monotonic() - layer_t0, 3),
                        )
                    )
                    published_for_group.append(pub_name)

                except Exception as exc:
                    results.append(
                        PublishResult(
                            layer_id=layer.layer_id,
                            layer_name=layer.name,
                            published_name=pub_name,
                            status="error",
                            message=str(exc),
                            elapsed_s=round(time.monotonic() - layer_t0, 3),
                        )
                    )

        group_name_out = ""
        group_preview_url = ""
        if create_layer_group and published_for_group:
            grp_id = sanitize_identifier(layer_group_name or f"{workspace}_group", "project_group")
            if grp_id in published_for_group:
                grp_id = f"{grp_id}_group"
            ordered_bottom_to_top = list(reversed(published_for_group))
            self.gs_client.ensure_layer_group(
                workspace=workspace,
                group_name=grp_id,
                layer_names=ordered_bottom_to_top,
                title=layer_group_name or grp_id,
            )
            group_name_out = grp_id
            group_preview_url = self.gs_client.get_wms_preview_url(workspace, grp_id)

        if published_for_group:
            self._sync_version += 1
            if self.on_sync_event:
                self.on_sync_event(self._sync_version, published_for_group)

        return ProjectPublishReport(
            workspace=workspace,
            results=results,
            layer_group_name=group_name_out,
            layer_group_preview_url=group_preview_url,
            wms_capabilities_url=self.gs_client.get_wms_capabilities_url(workspace),
            elapsed_s=round(time.monotonic() - t_start, 3),
        )

    def quick_sync_styles(
        self,
        layers: list[LayerSpec],
        workspace: str,
        last_hashes: dict[str, str] | None = None,
        force: bool = False,
        layer_group_name: str = "",
        previous_layer_order: list[str] | None = None,
        svg_search_paths: list[str] | None = None,
    ) -> SyncDiffReport:
        """Fast incremental sync (< 1s): updates only layers whose style hash changed."""
        t_start = time.monotonic()
        selected = [lyr for lyr in layers if lyr.selected]
        updated_styles: list[str] = []
        skipped_unchanged: list[str] = []
        gwc_purged: list[str] = []
        errors: dict[str, str] = {}
        current_order: list[str] = []

        for layer in selected:
            pub_name = sanitize_identifier(layer.published_name or layer.name)
            current_order.append(pub_name)

            if layer.source_type == "raster" or not layer.style_sld:
                skipped_unchanged.append(pub_name)
                continue

            try:
                prepared = self.style_engine.prepare_sld(
                    raw_sld_xml=layer.style_sld,
                    published_name=pub_name,
                    sld_version=layer.sld_version,
                    layer_opacity=layer.opacity,
                    svg_search_paths=svg_search_paths,
                    layer_attributes=self._layer_attributes(workspace, pub_name),
                )
                prev_hash = ""
                if last_hashes and pub_name in last_hashes:
                    prev_hash = last_hashes[pub_name]
                elif self.history_store is not None:
                    prev_hash = self.history_store.get_latest_hash(workspace, pub_name)

                if not force and prev_hash and prev_hash == prepared.style_hash:
                    skipped_unchanged.append(pub_name)
                    continue

                self._upload_prepared_style(workspace, pub_name, prepared)
                layer.style_hash = prepared.style_hash
                layer.svg_assets = dict(prepared.svg_assets)
                if last_hashes is not None:
                    last_hashes[pub_name] = prepared.style_hash
                if self.history_store is not None:
                    self.history_store.record(workspace, pub_name, prepared, note="Live Sync")

                if self.gs_client.truncate_gwc_layer(workspace, pub_name):
                    gwc_purged.append(pub_name)
                updated_styles.append(pub_name)
                render_err = self._validate_style_or_fallback(workspace, pub_name)
                if render_err:
                    errors[pub_name] = (
                        f"Style refusé par GeoServer ({render_err}) ; style par défaut appliqué."
                    )
            except Exception as exc:
                errors[pub_name] = str(exc)

        layer_group_updated = False
        if (
            layer_group_name
            and current_order
            and previous_layer_order is not None
            and current_order != previous_layer_order
        ):
            grp_id = sanitize_identifier(layer_group_name, "project_group")
            if grp_id in current_order:
                grp_id = f"{grp_id}_group"
            self.gs_client.ensure_layer_group(
                workspace=workspace,
                group_name=grp_id,
                layer_names=list(reversed(current_order)),
                title=layer_group_name,
            )
            layer_group_updated = True

        if updated_styles or layer_group_updated:
            self._sync_version += 1
            if self.on_sync_event:
                self.on_sync_event(self._sync_version, updated_styles)

        return SyncDiffReport(
            workspace=workspace,
            updated_styles=updated_styles,
            skipped_unchanged=skipped_unchanged,
            gwc_purged=gwc_purged,
            layer_group_updated=layer_group_updated,
            errors=errors,
            elapsed_s=round(time.monotonic() - t_start, 3),
            sync_version=self._sync_version,
        )

    def rollback_style(
        self,
        workspace: str,
        published_name: str,
        revision_id: str,
    ) -> StyleRevision:
        """Restore an earlier SLD revision from StyleHistoryStore onto GeoServer."""
        if self.history_store is None:
            raise ValueError("Aucun historique de styles configuré.")
        pub_name = sanitize_identifier(published_name)
        rev = self.history_store.get_revision(workspace, pub_name, revision_id)
        if rev is None:
            raise ValueError(f"Révision '{revision_id}' introuvable pour '{pub_name}'.")

        prepared = PreparedStyle(
            style_name=f"{pub_name}_style",
            sld_xml=rev.sld_xml,
            sld_version=rev.sld_version,
            style_hash=rev.style_hash,
            svg_assets=dict(rev.svg_assets),
        )
        self._upload_prepared_style(workspace, pub_name, prepared)
        self.gs_client.truncate_gwc_layer(workspace, pub_name)
        recorded = self.history_store.record(
            workspace,
            pub_name,
            prepared,
            note=f"Rollback {revision_id[:8]}",
        )
        self._sync_version += 1
        if self.on_sync_event:
            self.on_sync_event(self._sync_version, [pub_name])
        return recorded

    @staticmethod
    def _resolve_layer_pg_config(
        layer: LayerSpec,
        default_pg: PostGISConfig | None,
        pg_configs_by_db: dict[str, PostGISConfig] | None,
    ) -> PostGISConfig | None:
        if pg_configs_by_db and layer.pg_database and layer.pg_database in pg_configs_by_db:
            cfg = pg_configs_by_db[layer.pg_database]
            if layer.pg_schema and layer.pg_schema != cfg.schema:
                return PostGISConfig(
                    name=cfg.name,
                    host=cfg.host,
                    port=cfg.port,
                    database=cfg.database,
                    schema=layer.pg_schema,
                    username=cfg.username,
                    password=cfg.password,
                    sslmode=cfg.sslmode,
                    authcfg_id=cfg.authcfg_id,
                )
            return cfg
        if default_pg is not None:
            if layer.pg_database and default_pg.database == layer.pg_database:
                if layer.pg_schema and layer.pg_schema != default_pg.schema:
                    return PostGISConfig(
                        name=default_pg.name,
                        host=default_pg.host,
                        port=default_pg.port,
                        database=default_pg.database,
                        schema=layer.pg_schema,
                        username=default_pg.username,
                        password=default_pg.password,
                        sslmode=default_pg.sslmode,
                        authcfg_id=default_pg.authcfg_id,
                    )
                return default_pg
            if not layer.pg_database:
                return default_pg
        return default_pg
