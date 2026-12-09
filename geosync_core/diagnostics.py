"""Pre-flight project diagnostics and auto-fix recommendations."""

from __future__ import annotations

from collections import Counter

from .exceptions import GeoSyncError
from .geoserver_client import GeoServerClient
from .models import DiagnosticIssue, GeoServerConfig, LayerSpec, PostGISConfig
from .postgis_inspector import PostGISInspector, sanitize_identifier, validate_pg_name


class ProjectDiagnostics:
    """Validates GeoServer, PostGIS, and layer readiness prior to publishing."""

    def run(
        self,
        gs_config: GeoServerConfig,
        layers: list[LayerSpec],
        mode: str = "geopackage",
        pg_config: PostGISConfig | None = None,
        gs_client: GeoServerClient | None = None,
        pg_inspector: PostGISInspector | None = None,
        check_remote: bool = True,
    ) -> list[DiagnosticIssue]:
        issues: list[DiagnosticIssue] = []

        # 1. GeoServer configuration & remote connectivity
        if not gs_config.normalized_url():
            issues.append(
                DiagnosticIssue(
                    severity="error",
                    code="missing_geoserver_url",
                    message="URL GeoServer manquante.",
                    fix_hint="Saisissez l'URL de votre GeoServer (ex. http://localhost:8080/geoserver).",
                )
            )
        elif check_remote:
            owns_client = gs_client is None
            client = gs_client or GeoServerClient(gs_config)
            try:
                ver = client.test_connection()
                gs_ver = ver.get("geoserver") or "OK"
                issues.append(
                    DiagnosticIssue(
                        severity="ok",
                        code="geoserver_ok",
                        message=f"Connexion GeoServer réussie (GeoServer {gs_ver}).",
                    )
                )
                ws = (gs_config.workspace or "").strip()
                if ws:
                    if client.workspace_exists(ws):
                        issues.append(
                            DiagnosticIssue(
                                severity="ok",
                                code="workspace_exists",
                                message=f"Workspace '{ws}' existant (mise à jour non destructive).",
                            )
                        )
                    else:
                        issues.append(
                            DiagnosticIssue(
                                severity="ok",
                                code="workspace_will_be_created",
                                message=f"Workspace '{ws}' sera créé automatiquement.",
                            )
                        )
            except GeoSyncError as exc:
                issues.append(
                    DiagnosticIssue(
                        severity="error",
                        code="geoserver_unreachable",
                        message=f"Connexion GeoServer impossible : {exc}",
                        fix_hint="Vérifiez que GeoServer est démarré, l'URL et les identifiants.",
                    )
                )
            finally:
                if owns_client:
                    client.close()

        # 2. Workspace validity
        ws_name = (gs_config.workspace or "").strip()
        if not ws_name:
            issues.append(
                DiagnosticIssue(
                    severity="error",
                    code="missing_workspace",
                    message="Aucun workspace cible sélectionné.",
                    fix_hint="Choisissez un workspace existant ou saisissez un nouveau nom.",
                )
            )
        elif ws_name != sanitize_identifier(ws_name, fallback=ws_name):
            issues.append(
                DiagnosticIssue(
                    severity="warning",
                    code="workspace_name_chars",
                    message=f"Le nom de workspace '{ws_name}' contient des caractères non standards.",
                    fix_hint=f"Recommandation : '{sanitize_identifier(ws_name)}'.",
                )
            )

        # 3. PostGIS checks if mode == "postgis"
        if mode == "postgis":
            if pg_config is None or not pg_config.database:
                issues.append(
                    DiagnosticIssue(
                        severity="error",
                        code="missing_postgis_config",
                        message="Mode PostGIS activé mais aucune base PostgreSQL sélectionnée.",
                        fix_hint="Sélectionnez une connexion PostgreSQL ou passez en mode GeoPackage automatique.",
                    )
                )
            else:
                db_problems = validate_pg_name(pg_config.database)
                if db_problems:
                    issues.append(
                        DiagnosticIssue(
                            severity="warning",
                            code="pg_database_name_warning",
                            message=(
                                f"La base PostgreSQL '{pg_config.database}' présente des "
                                f"particularités ({'; '.join(db_problems)})."
                            ),
                            fix_hint="Préférez des noms sans espaces ni accents.",
                        )
                    )
                if check_remote:
                    inspector = pg_inspector or PostGISInspector()
                    try:
                        info = inspector.test_connection(pg_config)
                        pg_note = "PostGIS actif" if info.get("postgis_version") else "Extension PostGIS non détectée"
                        issues.append(
                            DiagnosticIssue(
                                severity="ok" if info.get("postgis_version") else "warning",
                                code="postgis_ok" if info.get("postgis_version") else "postgis_extension_missing",
                                message=f"Connexion PostgreSQL '{pg_config.database}' OK ({pg_note}).",
                            )
                        )
                    except GeoSyncError as exc:
                        issues.append(
                            DiagnosticIssue(
                                severity="error",
                                code="postgis_unreachable",
                                message=f"Connexion PostGIS '{pg_config.database}' échouée : {exc}",
                                fix_hint="Vérifiez PostgreSQL, les identifiants ou basculez en mode GeoPackage.",
                            )
                        )

        # 4. Selected layers checks
        selected_layers = [lyr for lyr in layers if lyr.selected]
        if not selected_layers:
            issues.append(
                DiagnosticIssue(
                    severity="error",
                    code="no_layers_selected",
                    message="Aucune couche sélectionnée pour la publication.",
                    fix_hint="Cochez au moins une couche dans le tableau.",
                )
            )
            return issues

        pub_names = [lyr.published_name for lyr in selected_layers if lyr.published_name]
        name_counts = Counter(pub_names)

        for lyr in selected_layers:
            if not lyr.crs_authid:
                issues.append(
                    DiagnosticIssue(
                        severity="error",
                        code="missing_crs",
                        layer_id=lyr.layer_id,
                        layer_name=lyr.name,
                        message=f"Couche '{lyr.name}' : aucun SCR (système de coordonnées) défini.",
                        fix_hint="Attribuer le SCR du projet QGIS à cette couche.",
                        fixable=True,
                        fix_action="assign_project_crs",
                    )
                )

            sanitized = sanitize_identifier(lyr.published_name or lyr.name)
            if not lyr.published_name or lyr.published_name != sanitized:
                issues.append(
                    DiagnosticIssue(
                        severity="warning",
                        code="invalid_layer_name",
                        layer_id=lyr.layer_id,
                        layer_name=lyr.name,
                        message=(
                            f"Nom publié '{lyr.published_name or lyr.name}' pour '{lyr.name}' "
                            f"contient des espaces/accents/majuscules (recommandé : '{sanitized}')."
                        ),
                        fix_hint=f"Renommer le nom publié en '{sanitized}'.",
                        fixable=True,
                        fix_action="sanitize_name",
                    )
                )

            if lyr.published_name and name_counts[lyr.published_name] > 1:
                issues.append(
                    DiagnosticIssue(
                        severity="error",
                        code="duplicate_name",
                        layer_id=lyr.layer_id,
                        layer_name=lyr.name,
                        message=f"Nom publié en double '{lyr.published_name}' sur la couche '{lyr.name}'.",
                        fix_hint="Ajouter un suffixe unique automatiquement.",
                        fixable=True,
                        fix_action="deduplicate_names",
                    )
                )

            if lyr.source_type != "raster" and lyr.feature_count == 0:
                issues.append(
                    DiagnosticIssue(
                        severity="warning",
                        code="empty_layer",
                        layer_id=lyr.layer_id,
                        layer_name=lyr.name,
                        message=f"La couche '{lyr.name}' ne contient aucune entité (0 objet).",
                        fix_hint="GeoServer peut refuser ou afficher une emprise vide.",
                    )
                )

            if mode == "postgis":
                if lyr.is_postgis:
                    tbl_problems = validate_pg_name(lyr.pg_table)
                    if tbl_problems:
                        issues.append(
                            DiagnosticIssue(
                                severity="warning",
                                code="pg_table_name_chars",
                                layer_id=lyr.layer_id,
                                layer_name=lyr.name,
                                message=(
                                    f"Table PostGIS '{lyr.pg_table}' : {'; '.join(tbl_problems)}"
                                ),
                                fix_hint=f"Le nom publié '{sanitized}' restera propre côté GeoServer.",
                            )
                        )
                    if pg_config and lyr.pg_database and lyr.pg_database != pg_config.database:
                        issues.append(
                            DiagnosticIssue(
                                severity="warning",
                                code="postgis_db_mismatch",
                                layer_id=lyr.layer_id,
                                layer_name=lyr.name,
                                message=(
                                    f"Couche '{lyr.name}' provient de la base '{lyr.pg_database}' "
                                    f"(différente de '{pg_config.database}')."
                                ),
                                fix_hint="Un datastore dédié sera créé automatiquement pour sa base.",
                            )
                        )
                else:
                    issues.append(
                        DiagnosticIssue(
                            severity="ok",
                            code="local_layer_in_postgis_mode",
                            layer_id=lyr.layer_id,
                            layer_name=lyr.name,
                            message=(
                                f"Couche locale '{lyr.name}' : sera publiée via GeoPackage "
                                "(ou importée dans PostGIS si l'option est cochée)."
                            ),
                        )
                    )

        return issues
