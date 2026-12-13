"""Step 1 — Unified GeoServer + Optional Auto-Detected PostGIS Connection Tab."""

from __future__ import annotations

import logging

from qgis.core import QgsProviderRegistry

_logger = logging.getLogger(__name__)
from qgis.PyQt.QtCore import QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from geosync_core.exceptions import GeoSyncError
from geosync_core.geoserver_client import GeoServerClient
from geosync_core.models import GeoServerConfig, PostGISConfig
from geosync_core.postgis_inspector import PostGISInspector, sanitize_identifier

from .. import qgis_adapter
from ..i18n import tr
from .styles import (
    QT_NO_FOCUS,
    QT_NO_FRAME,
    QT_NO_INSERT,
    QT_PASSWORD_ECHO,
    QT_PLAIN_TEXT,
    QT_POINTING_HAND,
    QT_RICH_TEXT,
    QT_SCROLLBAR_ALWAYS_OFF,
    CardFrame,
    CollapsibleGuideBox,
    FieldLabel,
    StatusBadge,
    attach_password_toggle,
    load_svg_icon,
    safe_html,
)


class ConnectionTab(QWidget):
    """Unified GeoServer + optional PostGIS connection configuration tab."""

    connection_validated = pyqtSignal(bool)
    next_requested = pyqtSignal()
    mode_changed = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pg_connections: list[PostGISConfig] = []
        self._gs_connected = False
        self._pg_details_visible = False
        self._data_mode: str = "geopackage"
        self._saving_pg_conn = False
        self._pg_refresh_pending = False
        self._pg_provider_md = None
        self._build_ui()
        self._load_initial_state()
        self._connect_pg_provider_signals()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QT_NO_FRAME)
        scroll.setHorizontalScrollBarPolicy(QT_SCROLLBAR_ALWAYS_OFF)
        outer.addWidget(scroll)

        container = QWidget()
        container.setObjectName("ScrollContent")
        scroll.setWidget(container)
        layout = QVBoxLayout(container)
        layout.setSpacing(10)
        layout.setContentsMargins(10, 10, 10, 10)

        # Collapsible guide
        self.guide_box = CollapsibleGuideBox(
            tr("Étape 1 — Connexion unifiée"),
            tr(
                "1. Saisissez votre serveur <b>GeoServer</b> et testez la connexion.<br/>"
                "2. Choisissez un <b>Workspace</b> existant (menu déroulant) ou créez-en un.<br/>"
                "3. Sélectionnez <b>GeoPackage auto</b> (zéro config) ou <b>PostGIS direct</b>."
            ),
            collapsed=False,
        )
        layout.addWidget(self.guide_box)

        # --- Card 1: GeoServer ---
        gs_card = CardFrame(
            tr("Serveur GeoServer"),
            tr("Obligatoire • identifiants protégés"),
        )
        self.gs_status = StatusBadge(tr("Non testé"), "neutral", compact=True)
        gs_card.header_layout.addWidget(self.gs_status, 0)

        self.gs_detail_badge = StatusBadge("", "neutral", compact=False)
        self.gs_detail_badge.setVisible(False)
        gs_card.body_layout.addWidget(self.gs_detail_badge)

        gs_grid = QGridLayout()
        gs_grid.setHorizontalSpacing(8)
        gs_grid.setVerticalSpacing(5)

        gs_grid.addWidget(FieldLabel(tr("URL du serveur")), 0, 0, 1, 2)
        self.gs_url_edit = QLineEdit()
        self.gs_url_edit.setPlaceholderText("http://localhost:8080/geoserver")
        gs_grid.addWidget(self.gs_url_edit, 1, 0, 1, 2)

        gs_grid.addWidget(FieldLabel(tr("Utilisateur")), 2, 0)
        gs_grid.addWidget(FieldLabel(tr("Mot de passe")), 2, 1)

        self.gs_user_edit = QLineEdit()
        self.gs_user_edit.setPlaceholderText(tr("admin (par défaut)"))
        gs_grid.addWidget(self.gs_user_edit, 3, 0)

        self.gs_pass_edit = QLineEdit()
        self.gs_pass_edit.setEchoMode(QT_PASSWORD_ECHO)
        self.gs_pass_edit.setPlaceholderText(tr("geoserver (par défaut)"))
        attach_password_toggle(self.gs_pass_edit)
        gs_grid.addWidget(self.gs_pass_edit, 3, 1)

        gs_grid.addWidget(FieldLabel(tr("Workspace cible")), 4, 0, 1, 2)
        ws_row = QHBoxLayout()
        ws_row.setSpacing(6)
        self.ws_combo = QComboBox()
        self.ws_combo.setEditable(True)
        self.ws_combo.setInsertPolicy(QT_NO_INSERT)
        if self.ws_combo.lineEdit() is not None:
            self.ws_combo.lineEdit().setPlaceholderText(tr("Sélectionnez ou saisissez un workspace"))
        self.ws_combo.setToolTip(tr("Choisissez un workspace existant ou saisissez un nom"))
        ws_row.addWidget(self.ws_combo, 1)

        self.ws_refresh_btn = QPushButton()
        self.ws_refresh_btn.setObjectName("SecondaryBtn")
        self.ws_refresh_btn.setFocusPolicy(QT_NO_FOCUS)
        self.ws_refresh_btn.setIcon(load_svg_icon("refresh.svg"))
        self.ws_refresh_btn.setCursor(QT_POINTING_HAND)
        self.ws_refresh_btn.setToolTip(tr("Rafraîchir la liste des workspaces"))
        self.ws_refresh_btn.setFixedWidth(34)
        self.ws_refresh_btn.clicked.connect(lambda _chk=False: self._refresh_workspaces())
        ws_row.addWidget(self.ws_refresh_btn)

        self.ws_new_btn = QPushButton(tr("Nouveau"))
        self.ws_new_btn.setObjectName("SecondaryBtn")
        self.ws_new_btn.setFocusPolicy(QT_NO_FOCUS)
        self.ws_new_btn.setIcon(load_svg_icon("plus.svg"))
        self.ws_new_btn.setCursor(QT_POINTING_HAND)
        self.ws_new_btn.setToolTip(tr("Créer un nouveau workspace dans GeoServer"))
        self.ws_new_btn.clicked.connect(lambda _chk=False: self._create_workspace_dialog())
        ws_row.addWidget(self.ws_new_btn)
        gs_grid.addLayout(ws_row, 5, 0, 1, 2)

        gs_card.body_layout.addLayout(gs_grid)

        gs_foot = QHBoxLayout()
        gs_foot.setSpacing(6)
        shield_tip = tr(
            "Garantie GeoSync : seules les couches cochées sont créées ou mises à jour, "
            "sans jamais supprimer le reste du workspace."
        )
        shield_icon_lbl = QLabel()
        shield_pix = load_svg_icon("shield-check.svg").pixmap(14, 14)
        if not shield_pix.isNull():
            shield_icon_lbl.setPixmap(shield_pix)
        shield_icon_lbl.setToolTip(shield_tip)
        gs_foot.addWidget(shield_icon_lbl, 0)

        self.safe_note_lbl = QLabel(tr("Protection non destructive active"))
        self.safe_note_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.safe_note_lbl.setStyleSheet("color: #475569; font-size: 11px; font-weight: 500;")
        self.safe_note_lbl.setToolTip(shield_tip)
        gs_foot.addWidget(self.safe_note_lbl, 1)

        self.test_gs_btn = QPushButton(tr("Tester la connexion"))
        self.test_gs_btn.setObjectName("PrimaryBtn")
        self.test_gs_btn.setFocusPolicy(QT_NO_FOCUS)
        self.test_gs_btn.setCursor(QT_POINTING_HAND)
        self.test_gs_btn.clicked.connect(lambda _chk=False: self.test_geoserver_connection())
        gs_foot.addWidget(self.test_gs_btn, 0)
        gs_card.body_layout.addLayout(gs_foot)

        layout.addWidget(gs_card)

        # --- Card 2: Unified Data Source (flat, zero nested boxes) ---
        src_card = CardFrame(
            tr("Source des données"),
            tr("Mode d'envoi des couches vers GeoServer"),
        )

        # Segmented mode switcher (also keeps hidden radio_gpkg/radio_pg synced for API parity)
        self.radio_gpkg = QRadioButton(self)
        self.radio_pg = QRadioButton(self)
        self.radio_gpkg.setAutoExclusive(False)
        self.radio_pg.setAutoExclusive(False)
        self.radio_gpkg.setVisible(False)
        self.radio_pg.setVisible(False)

        seg_frame = QFrame()
        seg_frame.setObjectName("ModeSegment")
        seg_layout = QHBoxLayout(seg_frame)
        seg_layout.setContentsMargins(3, 3, 3, 3)
        seg_layout.setSpacing(3)

        self.seg_gpkg_btn = QPushButton(tr("GeoPackage automatique"))
        self.seg_gpkg_btn.setObjectName("SegmentBtn")
        self.seg_gpkg_btn.setFocusPolicy(QT_NO_FOCUS)
        self.seg_gpkg_btn.setCursor(QT_POINTING_HAND)
        self.seg_gpkg_btn.clicked.connect(lambda: self._set_mode("geopackage", persist=True))

        self.seg_pg_btn = QPushButton(tr("PostGIS direct (QGIS)"))
        self.seg_pg_btn.setObjectName("SegmentBtn")
        self.seg_pg_btn.setFocusPolicy(QT_NO_FOCUS)
        self.seg_pg_btn.setCursor(QT_POINTING_HAND)
        self.seg_pg_btn.clicked.connect(lambda: self._set_mode("postgis", persist=True))

        seg_layout.addWidget(self.seg_gpkg_btn, 1)
        seg_layout.addWidget(self.seg_pg_btn, 1)
        src_card.body_layout.addWidget(seg_frame)

        self.gpkg_hint_lbl = QLabel(
            tr("Exporte et publie automatiquement vos couches vectorielles et rasters sans configuration.")
        )
        self.gpkg_hint_lbl.setObjectName("MutedText")
        self.gpkg_hint_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.gpkg_hint_lbl.setWordWrap(True)
        src_card.body_layout.addWidget(self.gpkg_hint_lbl)

        # PostGIS controls placed directly inside Card 2 (no nested SubPanel/InfoBanner)
        self.pg_panel = QWidget()
        pg_layout = QVBoxLayout(self.pg_panel)
        pg_layout.setContentsMargins(0, 2, 0, 0)
        pg_layout.setSpacing(7)

        self.pg_detect_lbl = QLabel(tr("Analyse des couches PostGIS..."))
        self.pg_detect_lbl.setTextFormat(QT_RICH_TEXT)
        self.pg_detect_lbl.setStyleSheet("color: #3F3F46; font-size: 11px;")
        self.pg_detect_lbl.setWordWrap(True)
        pg_layout.addWidget(self.pg_detect_lbl)

        pg_layout.addWidget(FieldLabel(tr("Connexion PostgreSQL QGIS")))
        conn_row = QHBoxLayout()
        conn_row.setSpacing(6)
        self.pg_conn_combo = QComboBox()
        self.pg_conn_combo.setToolTip(
            tr("Choisissez parmi vos connexions PostgreSQL enregistrées dans QGIS")
        )
        self.pg_conn_combo.currentIndexChanged.connect(
            lambda _idx=0: self._on_pg_conn_selected(update_status=True)
        )
        conn_row.addWidget(self.pg_conn_combo, 1)

        self.pg_detect_btn = QPushButton()
        self.pg_detect_btn.setObjectName("SecondaryBtn")
        self.pg_detect_btn.setFocusPolicy(QT_NO_FOCUS)
        self.pg_detect_btn.setIcon(load_svg_icon("refresh.svg"))
        self.pg_detect_btn.setCursor(QT_POINTING_HAND)
        self.pg_detect_btn.setToolTip(tr("Ré-analyser les connexions PostgreSQL de QGIS"))
        self.pg_detect_btn.setFixedWidth(34)
        self.pg_detect_btn.clicked.connect(
            lambda _chk=False: self.refresh_postgis_connections(preserve_manual=True)
        )
        conn_row.addWidget(self.pg_detect_btn)
        pg_layout.addLayout(conn_row)

        summary_action_row = QHBoxLayout()
        summary_action_row.setSpacing(6)
        self.pg_summary_lbl = QLabel("localhost:5432 • public")
        self.pg_summary_lbl.setObjectName("MutedText")
        self.pg_summary_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.pg_summary_lbl.setWordWrap(True)
        summary_action_row.addWidget(self.pg_summary_lbl, 1)

        self.pg_details_btn = QPushButton(tr("Paramètres ▸"))
        self.pg_details_btn.setObjectName("GhostBtn")
        self.pg_details_btn.setFocusPolicy(QT_NO_FOCUS)
        self.pg_details_btn.setCursor(QT_POINTING_HAND)
        self.pg_details_btn.clicked.connect(lambda _chk=False: self._toggle_pg_details())
        summary_action_row.addWidget(self.pg_details_btn, 0)

        self.test_pg_btn = QPushButton(tr("Tester PostGIS"))
        self.test_pg_btn.setObjectName("SecondaryBtn")
        self.test_pg_btn.setFocusPolicy(QT_NO_FOCUS)
        self.test_pg_btn.setCursor(QT_POINTING_HAND)
        self.test_pg_btn.clicked.connect(lambda _chk=False: self.test_postgis_connection())
        summary_action_row.addWidget(self.test_pg_btn, 0)
        pg_layout.addLayout(summary_action_row)

        self.pg_details_widget = QWidget()
        pg_grid = QGridLayout(self.pg_details_widget)
        pg_grid.setContentsMargins(0, 2, 0, 2)
        pg_grid.setHorizontalSpacing(8)
        pg_grid.setVerticalSpacing(4)

        self.pg_host_edit = QLineEdit()
        self.pg_host_edit.setPlaceholderText("localhost")
        self.pg_port_edit = QLineEdit("5432")
        self.pg_port_edit.setPlaceholderText("5432")
        self.pg_db_edit = QLineEdit()
        self.pg_db_edit.setPlaceholderText(tr("ex. ma_base_sig"))
        self.pg_schema_edit = QLineEdit("public")
        self.pg_schema_edit.setPlaceholderText("public")
        self.pg_user_edit = QLineEdit()
        self.pg_user_edit.setPlaceholderText("postgres")
        self.pg_pass_edit = QLineEdit()
        self.pg_pass_edit.setPlaceholderText(tr("Mot de passe PostgreSQL"))
        self.pg_pass_edit.setEchoMode(QT_PASSWORD_ECHO)
        attach_password_toggle(self.pg_pass_edit)

        for edit in (self.pg_host_edit, self.pg_port_edit, self.pg_schema_edit):
            edit.textChanged.connect(self._update_pg_summary_label)
        self.pg_db_edit.textChanged.connect(self._on_pg_db_text_changed)

        pg_grid.addWidget(FieldLabel(tr("Hôte")), 0, 0)
        pg_grid.addWidget(FieldLabel(tr("Port")), 0, 1)
        pg_grid.addWidget(self.pg_host_edit, 1, 0)
        pg_grid.addWidget(self.pg_port_edit, 1, 1)

        pg_grid.addWidget(FieldLabel(tr("Base")), 2, 0)
        pg_grid.addWidget(FieldLabel(tr("Schéma")), 2, 1)
        pg_grid.addWidget(self.pg_db_edit, 3, 0)
        pg_grid.addWidget(self.pg_schema_edit, 3, 1)

        pg_grid.addWidget(FieldLabel(tr("Utilisateur")), 4, 0)
        pg_grid.addWidget(FieldLabel(tr("Mot de passe")), 4, 1)
        pg_grid.addWidget(self.pg_user_edit, 5, 0)
        pg_grid.addWidget(self.pg_pass_edit, 5, 1)

        self.pg_details_widget.setVisible(False)
        pg_layout.addWidget(self.pg_details_widget)

        self.pg_import_local_chk = QCheckBox(
            tr("Importer aussi dans PostGIS les couches locales (sinon GeoPackage)")
        )
        self.pg_import_local_chk.setToolTip(
            tr(
                "Cochez pour copier aussi vos fichiers locaux (Shapefile, GeoPackage, mémoire) dans PostgreSQL. "
                "Laissez décoché pour publier vos tables PostGIS en direct et vos fichiers locaux via GeoPackage."
            )
        )
        pg_layout.addWidget(self.pg_import_local_chk)

        self.pg_status = StatusBadge(tr("PostGIS : prêt à tester"), "neutral")
        pg_layout.addWidget(self.pg_status)

        src_card.body_layout.addWidget(self.pg_panel)
        layout.addWidget(src_card)
        layout.addStretch(1)

    def _set_mode(self, mode: str, persist: bool = False) -> None:
        is_pg = mode == "postgis"
        self._data_mode = "postgis" if is_pg else "geopackage"
        self.radio_pg.setChecked(is_pg)
        self.radio_gpkg.setChecked(not is_pg)

        self.seg_gpkg_btn.setProperty("active", not is_pg)
        self.seg_pg_btn.setProperty("active", is_pg)
        for btn in (self.seg_gpkg_btn, self.seg_pg_btn):
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        self.gpkg_hint_lbl.setVisible(not is_pg)
        self.pg_panel.setVisible(is_pg)
        if persist:
            self.save_settings()
        self.mode_changed.emit(self._data_mode)

    def _toggle_pg_details(self) -> None:
        self._pg_details_visible = not self._pg_details_visible
        self.pg_details_widget.setVisible(self._pg_details_visible)
        self.pg_details_btn.setText(
            tr("Masquer ▴") if self._pg_details_visible else tr("Paramètres ▸")
        )

    def _update_pg_summary_label(self) -> None:
        host = self.pg_host_edit.text().strip() or "localhost"
        port = self.pg_port_edit.text().strip() or "5432"
        db = self.pg_db_edit.text().strip() or "—"
        schema = self.pg_schema_edit.text().strip() or "public"
        self.pg_summary_lbl.setText(f"{host}:{port} • {db} ({schema})")

    def _on_pg_db_text_changed(self) -> None:
        self._update_pg_summary_label()
        if self.get_data_mode() == "postgis":
            self.mode_changed.emit("postgis")

    def _connect_pg_provider_signals(self) -> None:
        try:
            md = QgsProviderRegistry.instance().providerMetadata("postgres")
            if md is None:
                return
            self._pg_provider_md = md
            for sig_name in ("connectionCreated", "connectionChanged", "connectionDeleted"):
                sig = getattr(md, sig_name, None)
                if sig is not None:
                    sig.connect(self._on_external_pg_connections_changed)
            self.destroyed.connect(self._disconnect_pg_provider_signals)
        except Exception:
            self._pg_provider_md = None

    def _disconnect_pg_provider_signals(self, *_args) -> None:
        md = getattr(self, "_pg_provider_md", None)
        if md is None:
            return
        for sig_name in ("connectionCreated", "connectionChanged", "connectionDeleted"):
            try:
                sig = getattr(md, sig_name, None)
                if sig is not None:
                    sig.disconnect(self._on_external_pg_connections_changed)
            except Exception as exc:
                _logger.debug("Ignoring provider signal disconnect error for %s: %s", sig_name, exc)
        self._pg_provider_md = None

    def _on_external_pg_connections_changed(self, *_args) -> None:
        if self._saving_pg_conn or self._pg_refresh_pending:
            return
        self._pg_refresh_pending = True
        QTimer.singleShot(0, self._run_deferred_pg_refresh)

    def _run_deferred_pg_refresh(self) -> None:
        self._pg_refresh_pending = False
        try:
            _ = self.pg_conn_combo.count()
        except RuntimeError:
            return
        self.refresh_postgis_connections(preserve_manual=True, update_status=False)

    def _load_initial_state(self) -> None:
        gs = qgis_adapter.load_geoserver_settings()
        self.gs_url_edit.setText(gs.url or "http://localhost:8080/geoserver")
        self.gs_user_edit.setText(gs.username or "admin")
        if gs.password:
            self.gs_pass_edit.setText(gs.password)
        if gs.workspace:
            self.ws_combo.setCurrentText(gs.workspace)

        mode, pg_conn_name, import_local = qgis_adapter.load_data_mode_settings()
        self.pg_import_local_chk.setChecked(import_local)
        self.refresh_postgis_connections(preferred_name=pg_conn_name)
        self._set_mode("postgis" if mode == "postgis" else "geopackage")

    def refresh_postgis_connections(
        self,
        preferred_name: str = "",
        preserve_manual: bool = False,
        update_status: bool = True,
    ) -> None:
        """Reload QGIS PostgreSQL connections and inspect active project PostGIS layers."""
        cur_host = self.pg_host_edit.text().strip() or "localhost"
        cur_port_txt = self.pg_port_edit.text().strip()
        cur_port = int(cur_port_txt) if cur_port_txt.isdigit() else 5432
        cur_db = self.pg_db_edit.text().strip()
        prev_conn_name = str(self.pg_conn_combo.currentData() or "")

        detected = qgis_adapter.detect_project_postgis_connections()
        if detected:
            summary = ", ".join(
                f"<b>{safe_html(d['database'])}</b> ({tr('{count} couche(s)', count=d['layer_count'])})"
                for d in detected
            )
            self.pg_detect_lbl.setText(
                tr("<span style='color:#10B981;'>●</span> Auto-détecté dans le projet : {summary}", summary=summary)
            )
        else:
            self.pg_detect_lbl.setText(
                tr("Sélectionnez une connexion PostgreSQL enregistrée dans QGIS.")
            )

        self._pg_connections = qgis_adapter.list_qgis_postgres_connections(
            resolve_passwords=True,
            interactive=False,
        )
        self.pg_conn_combo.blockSignals(True)
        self.pg_conn_combo.clear()
        for conn in self._pg_connections:
            label = f"{conn.name} ({conn.database}@{conn.host}:{conn.port})"
            self.pg_conn_combo.addItem(label, conn.name)

        matched_manual = False
        matched_manual_name = ""
        if preserve_manual and cur_db:
            for conn in self._pg_connections:
                if (conn.host or "localhost") == cur_host and int(conn.port) == cur_port and conn.database == cur_db:
                    matched_manual = True
                    matched_manual_name = conn.name
                    break

        target_name = ""
        if preferred_name and self.pg_conn_combo.findData(preferred_name) >= 0:
            target_name = preferred_name
        elif matched_manual_name:
            target_name = matched_manual_name
        elif preserve_manual and prev_conn_name and self.pg_conn_combo.findData(prev_conn_name) >= 0:
            target_name = prev_conn_name
        elif not preserve_manual and detected and detected[0].get("connection_name"):
            target_name = detected[0]["connection_name"]
        elif prev_conn_name and self.pg_conn_combo.findData(prev_conn_name) >= 0:
            target_name = prev_conn_name

        if target_name:
            idx = self.pg_conn_combo.findData(target_name)
            if idx >= 0:
                self.pg_conn_combo.setCurrentIndex(idx)
        self.pg_conn_combo.blockSignals(False)

        if preserve_manual and cur_db and not matched_manual:
            self._update_pg_summary_label()
            return

        self._on_pg_conn_selected(update_status=update_status)

    def _on_pg_conn_selected(self, update_status: bool = True) -> None:
        idx = self.pg_conn_combo.currentIndex()
        if idx < 0 or idx >= len(self._pg_connections):
            return
        cfg = self._pg_connections[idx]
        self.pg_host_edit.setText(cfg.host)
        self.pg_port_edit.setText(str(cfg.port))
        self.pg_db_edit.blockSignals(True)
        self.pg_db_edit.setText(cfg.database)
        self.pg_db_edit.blockSignals(False)
        self.pg_schema_edit.setText(cfg.schema or "public")
        self.pg_user_edit.setText(cfg.username)
        self.pg_pass_edit.setText(cfg.password)
        self._update_pg_summary_label()
        if update_status:
            if cfg.authcfg_id and not cfg.password:
                self.pg_status.set_state(
                    "neutral",
                    tr("Connexion '{name}' (authcfg) — cliquez sur Tester PostGIS pour déverrouiller.", name=cfg.name),
                )
            elif cfg.username and cfg.password:
                self.pg_status.set_state(
                    "neutral",
                    tr("Identifiants prêts pour '{db}' (tables existantes référencées sans duplication).", db=cfg.database),
                )
        if self.get_data_mode() == "postgis":
            self.mode_changed.emit("postgis")

    def get_geoserver_config(self) -> GeoServerConfig:
        return GeoServerConfig(
            url=self.gs_url_edit.text().strip(),
            username=self.gs_user_edit.text().strip(),
            password=self.gs_pass_edit.text(),
            workspace=self.ws_combo.currentText().strip(),
            non_destructive=True,
        )

    def get_data_mode(self) -> str:
        return self._data_mode

    def get_postgis_config(self) -> PostGISConfig | None:
        if self.get_data_mode() != "postgis":
            return None
        host = self.pg_host_edit.text().strip() or "localhost"
        port_txt = self.pg_port_edit.text().strip()
        port = int(port_txt) if port_txt.isdigit() else 5432
        db = self.pg_db_edit.text().strip()
        schema = self.pg_schema_edit.text().strip() or "public"
        user = self.pg_user_edit.text().strip()
        pw = self.pg_pass_edit.text()

        idx = self.pg_conn_combo.currentIndex()
        selected_cfg = (
            self._pg_connections[idx]
            if 0 <= idx < len(self._pg_connections)
            else None
        )
        matches_selected_db = (
            selected_cfg is not None
            and selected_cfg.database == db
            and (selected_cfg.host or "localhost") == host
            and int(selected_cfg.port) == port
        )
        conn_name = selected_cfg.name if matches_selected_db else db
        if matches_selected_db:
            authcfg_id = selected_cfg.authcfg_id
        elif (
            selected_cfg is not None
            and (selected_cfg.host or "localhost") == host
            and int(selected_cfg.port) == port
            and not user
            and not pw
        ):
            authcfg_id = selected_cfg.authcfg_id
        else:
            authcfg_id = ""

        return PostGISConfig(
            name=conn_name,
            host=host,
            port=port,
            database=db,
            schema=schema,
            username=user,
            password=pw,
            authcfg_id=authcfg_id,
        )

    def get_all_resolved_postgis_configs(self) -> dict[str, PostGISConfig]:
        """Return map {database_name: PostGISConfig} for multi-DB PostGIS projects."""
        mapping: dict[str, PostGISConfig] = {}
        for cfg in self._pg_connections:
            if cfg.database and cfg.database not in mapping:
                mapping[cfg.database] = cfg
        active = self.get_postgis_config()
        if active and active.database:
            mapping[active.database] = active
        return mapping

    def import_local_to_postgis_enabled(self) -> bool:
        return self.get_data_mode() == "postgis" and self.pg_import_local_chk.isChecked()

    def save_settings(self) -> None:
        gs_cfg = self.get_geoserver_config()
        qgis_adapter.save_geoserver_settings(gs_cfg)
        pg_name = str(self.pg_conn_combo.currentData() or "")
        qgis_adapter.save_data_mode_settings(
            mode=self.get_data_mode(),
            pg_conn_name=pg_name,
            import_local=self.pg_import_local_chk.isChecked(),
        )

    def _set_gs_status(self, state: str, short_badge: str, detail: str = "") -> None:
        self.gs_status.set_state(state, short_badge)
        if detail:
            self.gs_detail_badge.set_state(state, detail)
            self.gs_detail_badge.setVisible(True)
        else:
            self.gs_detail_badge.setVisible(False)

    def test_geoserver_connection(self) -> bool:
        cfg = self.get_geoserver_config()
        if not cfg.normalized_url():
            self._set_gs_status("error", tr("Erreur"), tr("URL GeoServer requise"))
            return False
        try:
            with GeoServerClient(cfg) as client:
                info = client.test_connection()
                workspaces = client.list_workspaces()
            self._populate_workspaces(workspaces, cfg.workspace)
            self._gs_connected = True
            self.save_settings()
            ver = info.get("geoserver") or "OK"
            self._set_gs_status(
                "ok",
                tr("Connecté"),
                tr("Connecté • GeoServer {ver} ({count} ws)", ver=ver, count=len(workspaces)),
            )
            self.connection_validated.emit(True)
            return True
        except GeoSyncError as exc:
            self._gs_connected = False
            self._set_gs_status("error", tr("Erreur"), str(exc))
            self.connection_validated.emit(False)
            return False
        except Exception as exc:
            self._gs_connected = False
            self._set_gs_status("error", tr("Erreur"), tr("Erreur inattendue : {exc}", exc=exc))
            self.connection_validated.emit(False)
            return False

    def _populate_workspaces(self, workspaces: list[str], current: str) -> None:
        self.ws_combo.blockSignals(True)
        self.ws_combo.clear()
        for ws in workspaces:
            self.ws_combo.addItem(ws)
        if current:
            idx = self.ws_combo.findText(current)
            if idx >= 0:
                self.ws_combo.setCurrentIndex(idx)
            else:
                self.ws_combo.setCurrentText(current)
        elif workspaces:
            self.ws_combo.setCurrentIndex(0)
        self.ws_combo.blockSignals(False)

    def _refresh_workspaces(self) -> None:
        self.test_geoserver_connection()

    def _create_workspace_dialog(self) -> None:
        raw_name, ok = QInputDialog.getText(
            self,
            tr("Nouveau workspace GeoServer"),
            tr("Nom du nouveau workspace (lettres minuscules, chiffres, _) :"),
        )
        if not ok or not raw_name.strip():
            return
        ws_name = sanitize_identifier(raw_name.strip(), fallback="")
        if not ws_name:
            QMessageBox.warning(self, tr("Nom invalide"), tr("Veuillez saisir un nom valide."))
            return
        cfg = self.get_geoserver_config()
        try:
            with GeoServerClient(cfg) as client:
                created = client.ensure_workspace(ws_name)
                workspaces = client.list_workspaces()
            self._populate_workspaces(workspaces, ws_name)
            msg = (
                tr("Workspace '{ws}' créé", ws=ws_name)
                if created
                else tr("Workspace '{ws}' prêt", ws=ws_name)
            )
            self._set_gs_status("ok", tr("Connecté"), msg)
            self.save_settings()
        except GeoSyncError as exc:
            QMessageBox.critical(self, tr("Erreur GeoServer"), str(exc))
        except Exception as exc:
            QMessageBox.critical(self, tr("Erreur GeoServer"), tr("Erreur inattendue : {exc}", exc=exc))

    def ensure_postgis_credentials_resolved(self, interactive: bool = True) -> PostGISConfig | None:
        """Resolve authcfg credentials for the active PostGIS config if needed."""
        pg_cfg = self.get_postgis_config()
        if pg_cfg is None:
            return None
        if pg_cfg.authcfg_id and (not pg_cfg.username or not pg_cfg.password):
            res_user, res_pw = qgis_adapter.resolve_authcfg(
                pg_cfg.authcfg_id, interactive=interactive
            )
            if res_user and not pg_cfg.username:
                pg_cfg.username = res_user
                self.pg_user_edit.setText(res_user)
            if res_pw and not pg_cfg.password:
                pg_cfg.password = res_pw
                self.pg_pass_edit.setText(res_pw)
        return pg_cfg

    def test_postgis_connection(self) -> bool:
        pg_cfg = self.ensure_postgis_credentials_resolved(interactive=True)
        if pg_cfg is None:
            return False
        was_registered = any(
            (c.host or "localhost") == (pg_cfg.host or "localhost")
            and int(c.port) == int(pg_cfg.port)
            and c.database == pg_cfg.database
            for c in self._pg_connections
        )
        inspector = PostGISInspector()
        try:
            info = inspector.test_connection(pg_cfg)
            tables = inspector.list_spatial_tables(pg_cfg, schema=pg_cfg.schema or None)
            pg_ver = info.get("postgis_version") or tr("PostGIS absent")

            tested_schema = pg_cfg.schema or "public"
            tested_user = pg_cfg.username
            tested_pw = pg_cfg.password

            self._saving_pg_conn = True
            try:
                saved_name = qgis_adapter.save_qgis_postgres_connection(pg_cfg)
            finally:
                self._saving_pg_conn = False

            if saved_name:
                self.refresh_postgis_connections(
                    preferred_name=saved_name,
                    preserve_manual=False,
                    update_status=False,
                )
                self.pg_schema_edit.setText(tested_schema)
                if tested_user and not self.pg_user_edit.text().strip():
                    self.pg_user_edit.setText(tested_user)
                if tested_pw and not self.pg_pass_edit.text():
                    self.pg_pass_edit.setText(tested_pw)
                self._update_pg_summary_label()

            if not was_registered and saved_name:
                status_msg = tr(
                    "Connecté • '{db}' enregistrée dans QGIS ({ver} • {count} table(s))",
                    db=pg_cfg.database,
                    ver=pg_ver,
                    count=len(tables),
                )
            else:
                status_msg = tr(
                    "Connecté • '{db}' ({ver} • {count} table(s))",
                    db=pg_cfg.database,
                    ver=pg_ver,
                    count=len(tables),
                )
            self.pg_status.set_state(
                "ok" if info.get("postgis_version") else "warning",
                status_msg,
            )
            self.save_settings()
            self.mode_changed.emit(self.get_data_mode())
            return True
        except GeoSyncError as exc:
            self.pg_status.set_state("error", str(exc))
            return False
        except Exception as exc:
            self.pg_status.set_state("error", tr("Erreur inattendue : {exc}", exc=exc))
            return False
