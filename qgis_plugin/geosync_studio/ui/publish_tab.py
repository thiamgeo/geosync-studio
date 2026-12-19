"""Step 3 — Non-Destructive Publishing, Fast Hash-Diff Live Sync & Style Rollback Tab."""

from __future__ import annotations

import logging
import shutil
import tempfile

_logger = logging.getLogger(__name__)

from qgis.PyQt.QtCore import QThread, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from geosync_core.geonode_client import GeoNodeClient
from geosync_core.geoserver_client import GeoServerClient
from geosync_core.models import (
    GeoNodeConfig,
    LayerSpec,
    PostGISConfig,
    ProjectPublishReport,
    SyncDiffReport,
)
from geosync_core.postgis_inspector import PostGISInspector, sanitize_identifier
from geosync_core.style_engine import StyleEngine, StyleHistoryStore
from geosync_core.sync_manager import SyncManager

from .. import qgis_adapter
from ..i18n import tr
from ..live_sync import AutoSyncController
from .styles import (
    QT_ALIGN_CENTER,
    QT_ALIGN_LEFT,
    QT_ALIGN_VCENTER,
    QT_ELIDE_RIGHT,
    QT_HEADER_RESIZE_TO_CONTENTS,
    QT_HEADER_STRETCH,
    QT_NO_FOCUS,
    QT_NO_FRAME,
    QT_PASSWORD_ECHO,
    QT_PLAIN_TEXT,
    QT_POINTING_HAND,
    QT_RICH_TEXT,
    QT_SCROLLBAR_ALWAYS_OFF,
    QT_SELECT_ROWS,
    CardFrame,
    CollapsibleGuideBox,
    FieldLabel,
    StatusBadge,
    attach_password_toggle,
    load_svg_icon,
    safe_html,
)


class _GeoNodeUploadWorker(QThread):
    """Background worker uploading GeoPackage/GeoTIFF + SLD assets to GeoNode API v2."""

    progress_changed = pyqtSignal(int, str)
    layer_finished = pyqtSignal(int, int, object)
    finished_all = pyqtSignal(list, str)

    def __init__(self, config: GeoNodeConfig, jobs: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.jobs = list(jobs)

    def run(self) -> None:
        results = []
        client = GeoNodeClient(self.config)
        total = max(len(self.jobs), 1)
        try:
            for idx, job in enumerate(self.jobs, start=1):
                if self.isInterruptionRequested():
                    self.finished_all.emit(results, tr("Envoi GeoNode annulé."))
                    return
                base_pct = 30.0 + ((idx - 1) / total) * 69.0
                span_pct = 69.0 / total
                title = str(job["title"])
                poll_ticks = 0

                def _on_phase(phase: str, i=idx, tot=total, nm=title, b=base_pct, sp=span_pct) -> None:
                    nonlocal poll_ticks
                    if phase == "upload":
                        pct = int(b + sp * 0.20)
                        msg = tr("GeoNode ({idx}/{total}) : envoi de '{name}'...", idx=i, total=tot, name=nm)
                    elif phase == "processing":
                        poll_ticks += 1
                        frac = min(0.80, 0.40 + poll_ticks * 0.03)
                        pct = int(b + sp * frac)
                        msg = tr("GeoNode ({idx}/{total}) : traitement de '{name}'...", idx=i, total=tot, name=nm)
                    elif phase == "style":
                        pct = int(b + sp * 0.85)
                        msg = tr("GeoNode ({idx}/{total}) : application du style '{name}'...", idx=i, total=tot, name=nm)
                    else:
                        pct = int(b + sp)
                        msg = tr("GeoNode ({idx}/{total}) : '{name}' terminé.", idx=i, total=tot, name=nm)
                    self.progress_changed.emit(max(30, min(99, pct)), msg)

                res = client.upload_dataset(
                    file_path=job["file_path"],
                    title=title,
                    sld_xml=job["sld_xml"],
                    abstract=job["abstract"],
                    poll_timeout_s=45.0,
                    on_progress=_on_phase,
                )
                results.append(res)
                self.layer_finished.emit(idx, total, res)

            self.finished_all.emit(results, "")
        except Exception as exc:
            self.finished_all.emit(results, str(exc))


class PublishTab(QWidget):
    """Handles project publication, fast hash-diff Live Sync, Auto-Sync, and SLD Rollback."""

    published = pyqtSignal(object)  # Emits ProjectPublishReport
    auto_sync_toggled = pyqtSignal(bool)
    synced = pyqtSignal(int, list)  # Emits (sync_version, updated_layer_names)

    def __init__(self, connection_tab, layers_tab, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.connection_tab = connection_tab
        self.layers_tab = layers_tab
        self._last_report: ProjectPublishReport | None = None
        self._log_visible = False
        self._history_visible = False

        # Phase 2 Live Sync state
        self.style_engine = StyleEngine()
        self.history_store = StyleHistoryStore(qgis_adapter.get_history_dir(), max_revisions=5)
        self.auto_sync = AutoSyncController(self, debounce_ms=1800)
        self.auto_sync.sync_triggered.connect(self._on_auto_sync_triggered)
        self._published_layer_ids: set[str] = set()
        self._last_style_hashes: dict[str, str] = {}
        self._last_layer_order: list[str] = []
        self._last_workspace: str = ""
        self._last_group_name: str = ""
        self._is_syncing = False
        self._geonode_visible = False
        self._gn_worker: _GeoNodeUploadWorker | None = None
        self._gn_tmp_dir: str = ""

        self._build_ui()
        self._load_geonode_settings()
        self.update_summary()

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
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        self.guide_box = CollapsibleGuideBox(
            tr("Étape 3 — Publication & Live Sync"),
            tr(
                "1. Cliquez sur <b>Publier sur GeoServer</b> pour envoyer données, SVG, étiquettes et opacité.<br/>"
                "2. Utilisez <b>Actualiser (Ctrl+Alt+S)</b> ou activez <b>Sync Auto</b> pour pousser uniquement les styles modifiés en &lt; 1s."
            ),
            collapsed=False,
        )
        layout.addWidget(self.guide_box)

        # --- Card 1: Summary, Actions & Auto-Sync ---
        summary_card = CardFrame(
            tr("Publication & Live Sync"),
            tr("Mise à jour non destructive • styles SLD 1.1 + SVG"),
        )
        self.status_badge = StatusBadge(tr("Prêt"), "neutral", compact=True)
        summary_card.header_layout.addWidget(self.status_badge, 0)

        self.publish_detail_badge = StatusBadge("", "neutral", compact=False)
        self.publish_detail_badge.setVisible(False)
        summary_card.body_layout.addWidget(self.publish_detail_badge)

        info_grid = QGridLayout()
        info_grid.setHorizontalSpacing(8)
        info_grid.setVerticalSpacing(8)
        info_grid.setColumnStretch(0, 1)
        info_grid.setColumnStretch(1, 1)

        def _make_metric_tile(title: str) -> tuple[QWidget, QLabel]:
            tile = QWidget()
            tile.setStyleSheet(
                "QWidget { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 5px; }"
            )
            t_l = QVBoxLayout(tile)
            t_l.setContentsMargins(9, 6, 9, 6)
            t_l.setSpacing(2)
            cap = FieldLabel(title)
            cap.setStyleSheet("border: none; background: transparent;")
            t_l.addWidget(cap)
            val = QLabel("—")
            val.setTextFormat(QT_PLAIN_TEXT)
            val.setWordWrap(False)
            val.setStyleSheet(
                "color: #0F172A; font-size: 11px; font-weight: 600; border: none; background: transparent;"
            )
            t_l.addWidget(val)
            return tile, val

        t_srv, self.sum_server_lbl = _make_metric_tile(tr("Serveur"))
        t_ws, self.sum_ws_lbl = _make_metric_tile(tr("Workspace"))
        t_mode, self.sum_mode_lbl = _make_metric_tile(tr("Mode"))
        t_cnt, self.sum_count_lbl = _make_metric_tile(tr("Couches"))
        info_grid.addWidget(t_srv, 0, 0)
        info_grid.addWidget(t_ws, 0, 1)
        info_grid.addWidget(t_mode, 1, 0)
        info_grid.addWidget(t_cnt, 1, 1)
        summary_card.body_layout.addLayout(info_grid)

        grp_row = QHBoxLayout()
        grp_row.setSpacing(6)
        self.create_group_chk = QCheckBox(tr("Layer Group :"))
        self.create_group_chk.setToolTip(
            tr("Regroupe toutes les couches publiées en une seule couche WMS composite dans GeoServer, dans l'ordre QGIS")
        )
        grp_row.addWidget(self.create_group_chk)
        self.group_name_edit = QLineEdit()
        self.group_name_edit.setPlaceholderText(tr("ex. carte_projet"))
        grp_row.addWidget(self.group_name_edit, 1)
        summary_card.body_layout.addLayout(grp_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.publish_btn = QPushButton(tr("Publier sur GeoServer"))
        self.publish_btn.setObjectName("PrimaryBtn")
        self.publish_btn.setFocusPolicy(QT_NO_FOCUS)
        self.publish_btn.setIcon(load_svg_icon("upload-white.svg"))
        self.publish_btn.setCursor(QT_POINTING_HAND)
        self.publish_btn.clicked.connect(lambda _chk=False: self.publish_now())
        btn_row.addWidget(self.publish_btn, 1)

        self.refresh_pub_btn = QPushButton(tr("Actualiser"))
        self.refresh_pub_btn.setObjectName("SecondaryBtn")
        self.refresh_pub_btn.setFocusPolicy(QT_NO_FOCUS)
        self.refresh_pub_btn.setIcon(load_svg_icon("refresh.svg"))
        self.refresh_pub_btn.setCursor(QT_POINTING_HAND)
        self.refresh_pub_btn.setToolTip(tr("Met à jour uniquement les styles SLD modifiés en < 1s (Ctrl+Alt+S)"))
        self.refresh_pub_btn.clicked.connect(lambda _chk=False: self.quick_sync_now())
        btn_row.addWidget(self.refresh_pub_btn, 0)
        summary_card.body_layout.addLayout(btn_row)

        # Auto-Sync bar
        sync_row = QHBoxLayout()
        sync_row.setSpacing(8)
        self.auto_sync_chk = QCheckBox(tr("Sync Auto (styles en direct)"))
        self.auto_sync_chk.setToolTip(
            tr("Synchronise automatiquement styles, étiquettes, opacité et ordre dès que vous modifiez QGIS (délai anti-rebond 1,8s)")
        )
        self.auto_sync_chk.toggled.connect(self._on_auto_sync_checkbox_toggled)
        sync_row.addWidget(self.auto_sync_chk, 1)

        self.auto_sync_badge = StatusBadge(tr("Inactif"), "neutral", compact=True)
        sync_row.addWidget(self.auto_sync_badge, 0)
        summary_card.body_layout.addLayout(sync_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        summary_card.body_layout.addWidget(self.progress)

        layout.addWidget(summary_card)

        # --- Card 2: Results, Collapsible History Rollback & Log ---
        results_card = CardFrame(
            tr("Résultats & Historique"),
            tr("Couches publiées, rollback SLD et journal"),
        )

        self.history_toggle_btn = QPushButton(tr("Historique ▸"))
        self.history_toggle_btn.setObjectName("GhostBtn")
        self.history_toggle_btn.setFocusPolicy(QT_NO_FOCUS)
        self.history_toggle_btn.setCursor(QT_POINTING_HAND)
        self.history_toggle_btn.clicked.connect(lambda: self._toggle_history())
        results_card.header_layout.addWidget(self.history_toggle_btn, 0)

        self.log_toggle_btn = QPushButton(tr("Journal ▸"))
        self.log_toggle_btn.setObjectName("GhostBtn")
        self.log_toggle_btn.setFocusPolicy(QT_NO_FOCUS)
        self.log_toggle_btn.setCursor(QT_POINTING_HAND)
        self.log_toggle_btn.clicked.connect(lambda: self._toggle_log())
        results_card.header_layout.addWidget(self.log_toggle_btn, 0)

        self.results_empty_lbl = QLabel(
            tr("Aucune couche publiée pour l'instant — cliquez sur « Publier sur GeoServer » ci-dessus.")
        )
        self.results_empty_lbl.setObjectName("EmptyState")
        self.results_empty_lbl.setAlignment(QT_ALIGN_CENTER)
        self.results_empty_lbl.setWordWrap(True)
        results_card.body_layout.addWidget(self.results_empty_lbl)

        self.results_table = QTableWidget(0, 4)
        self.results_table.setHorizontalHeaderLabels(
            [tr("Couche"), tr("Statut"), tr("Entrepôt"), tr("Aperçu")]
        )
        self.results_table.setSelectionBehavior(QT_SELECT_ROWS)
        self.results_table.setAlternatingRowColors(True)
        self.results_table.setTextElideMode(QT_ELIDE_RIGHT)
        self.results_table.verticalHeader().setVisible(False)
        self.results_table.verticalHeader().setDefaultSectionSize(30)
        self.results_table.setMinimumHeight(120)
        self.results_table.setVisible(False)

        header = self.results_table.horizontalHeader()
        header.setDefaultAlignment(QT_ALIGN_LEFT | QT_ALIGN_VCENTER)
        header.setSectionResizeMode(0, QT_HEADER_STRETCH)
        header.setSectionResizeMode(1, QT_HEADER_RESIZE_TO_CONTENTS)
        header.setSectionResizeMode(2, QT_HEADER_RESIZE_TO_CONTENTS)
        header.setSectionResizeMode(3, QT_HEADER_STRETCH)
        results_card.body_layout.addWidget(self.results_table)

        # Collapsible SLD History & Rollback section
        self.history_widget = QWidget()
        hist_l = QVBoxLayout(self.history_widget)
        hist_l.setContentsMargins(0, 4, 0, 2)
        hist_l.setSpacing(6)

        hist_grid = QGridLayout()
        hist_grid.setHorizontalSpacing(6)
        hist_grid.setVerticalSpacing(4)
        hist_grid.setColumnStretch(0, 1)
        hist_grid.setColumnStretch(1, 2)

        hist_grid.addWidget(FieldLabel(tr("Couche")), 0, 0)
        hist_grid.addWidget(FieldLabel(tr("Révision SLD (5 dernières)")), 0, 1)

        self.hist_layer_combo = QComboBox()
        self.hist_layer_combo.currentIndexChanged.connect(self._on_hist_layer_changed)
        hist_grid.addWidget(self.hist_layer_combo, 1, 0)

        self.hist_rev_combo = QComboBox()
        hist_grid.addWidget(self.hist_rev_combo, 1, 1)
        hist_l.addLayout(hist_grid)

        hist_btn_row = QHBoxLayout()
        hist_btn_row.addStretch(1)
        self.rollback_btn = QPushButton(tr("Restaurer ce style"))
        self.rollback_btn.setObjectName("SecondaryBtn")
        self.rollback_btn.setFocusPolicy(QT_NO_FOCUS)
        self.rollback_btn.setCursor(QT_POINTING_HAND)
        self.rollback_btn.clicked.connect(lambda _chk=False: self.rollback_selected_style())
        hist_btn_row.addWidget(self.rollback_btn, 0)
        hist_l.addLayout(hist_btn_row)

        self.history_widget.setVisible(False)
        results_card.body_layout.addWidget(self.history_widget)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMaximumHeight(110)
        self.log_box.setPlaceholderText(tr("Journal détaillé de publication et de Live Sync..."))
        self.log_box.setVisible(False)
        results_card.body_layout.addWidget(self.log_box)

        layout.addWidget(results_card)

        # --- Card 3: Collapsible GeoNode Connector (API v2) ---
        self.geonode_card = CardFrame(
            tr("Connecteur GeoNode (API v2)"),
            tr("Publication directe des données et styles SLD vers un portail GeoNode"),
        )
        self.gn_status_badge = StatusBadge(tr("Non testé"), "neutral", compact=True)
        self.geonode_card.header_layout.addWidget(self.gn_status_badge, 0)

        self.gn_toggle_btn = QPushButton(tr("Afficher ▸"))
        self.gn_toggle_btn.setObjectName("GhostBtn")
        self.gn_toggle_btn.setFocusPolicy(QT_NO_FOCUS)
        self.gn_toggle_btn.setCursor(QT_POINTING_HAND)
        self.gn_toggle_btn.clicked.connect(lambda: self._toggle_geonode())
        self.geonode_card.header_layout.addWidget(self.gn_toggle_btn, 0)

        self.gn_body_widget = QWidget()
        gn_l = QVBoxLayout(self.gn_body_widget)
        gn_l.setContentsMargins(0, 2, 0, 0)
        gn_l.setSpacing(6)

        self.gn_detail_badge = StatusBadge("", "neutral", compact=False)
        self.gn_detail_badge.setVisible(False)
        gn_l.addWidget(self.gn_detail_badge)

        gn_l.addWidget(FieldLabel(tr("URL GeoNode")))
        self.gn_url_edit = QLineEdit()
        self.gn_url_edit.setPlaceholderText("https://mon-portail-geonode.org")
        gn_l.addWidget(self.gn_url_edit)

        gn_grid = QGridLayout()
        gn_grid.setHorizontalSpacing(8)
        gn_grid.setVerticalSpacing(4)
        gn_grid.setColumnStretch(0, 1)
        gn_grid.setColumnStretch(1, 1)
        gn_grid.addWidget(FieldLabel(tr("Utilisateur")), 0, 0)
        gn_grid.addWidget(FieldLabel(tr("Mot de passe ou Token API")), 0, 1)

        self.gn_user_edit = QLineEdit()
        self.gn_user_edit.setPlaceholderText("admin")
        gn_grid.addWidget(self.gn_user_edit, 1, 0)

        self.gn_secret_edit = QLineEdit()
        self.gn_secret_edit.setEchoMode(QT_PASSWORD_ECHO)
        self.gn_secret_edit.setPlaceholderText(tr("Mot de passe ou Bearer token"))
        attach_password_toggle(self.gn_secret_edit)
        gn_grid.addWidget(self.gn_secret_edit, 1, 1)
        gn_l.addLayout(gn_grid)

        self.gn_token_chk = QCheckBox(tr("Utiliser le secret comme Bearer Token OAuth2/API"))
        gn_l.addWidget(self.gn_token_chk)

        gn_l.addWidget(FieldLabel(tr("Résumé (métadonnées)")))
        self.gn_abstract_edit = QLineEdit()
        self.gn_abstract_edit.setPlaceholderText(tr("Description courte ajoutée aux datasets publiés"))
        gn_l.addWidget(self.gn_abstract_edit)

        gn_btns = QHBoxLayout()
        gn_btns.setSpacing(6)
        self.gn_test_btn = QPushButton(tr("Tester GeoNode"))
        self.gn_test_btn.setObjectName("SecondaryBtn")
        self.gn_test_btn.setFocusPolicy(QT_NO_FOCUS)
        self.gn_test_btn.setCursor(QT_POINTING_HAND)
        self.gn_test_btn.clicked.connect(lambda _chk=False: self.test_geonode_connection())
        gn_btns.addWidget(self.gn_test_btn, 0)

        self.gn_publish_btn = QPushButton(tr("Publier vers GeoNode"))
        self.gn_publish_btn.setObjectName("PrimaryBtn")
        self.gn_publish_btn.setFocusPolicy(QT_NO_FOCUS)
        self.gn_publish_btn.setIcon(load_svg_icon("upload-white.svg"))
        self.gn_publish_btn.setCursor(QT_POINTING_HAND)
        self.gn_publish_btn.clicked.connect(lambda _chk=False: self.publish_to_geonode())
        gn_btns.addWidget(self.gn_publish_btn, 1)
        gn_l.addLayout(gn_btns)

        self.gn_progress = QProgressBar()
        self.gn_progress.setRange(0, 100)
        self.gn_progress.setValue(0)
        self.gn_progress.setTextVisible(True)
        self.gn_progress.setFormat("%p%")
        self.gn_progress.setVisible(False)
        gn_l.addWidget(self.gn_progress)

        self.gn_progress_lbl = QLabel("")
        self.gn_progress_lbl.setObjectName("MutedText")
        self.gn_progress_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.gn_progress_lbl.setWordWrap(True)
        self.gn_progress_lbl.setVisible(False)
        gn_l.addWidget(self.gn_progress_lbl)

        self.gn_body_widget.setVisible(False)
        self.geonode_card.body_layout.addWidget(self.gn_body_widget)
        layout.addWidget(self.geonode_card)

        layout.addStretch(1)

    def _toggle_geonode(self, force_visible: bool | None = None) -> None:
        self._geonode_visible = (
            (not self._geonode_visible) if force_visible is None else force_visible
        )
        self.gn_body_widget.setVisible(self._geonode_visible)
        self.gn_toggle_btn.setText(tr("Masquer ▾") if self._geonode_visible else tr("Afficher ▸"))

    def _load_geonode_settings(self) -> None:
        cfg = qgis_adapter.load_geonode_settings()
        self.gn_url_edit.setText(cfg.url)
        self.gn_user_edit.setText(cfg.username)
        if cfg.api_token:
            self.gn_token_chk.setChecked(True)
            self.gn_secret_edit.setText(cfg.api_token)
        elif cfg.password:
            self.gn_token_chk.setChecked(False)
            self.gn_secret_edit.setText(cfg.password)

    def get_geonode_config(self) -> GeoNodeConfig:
        secret = self.gn_secret_edit.text().strip()
        use_token = self.gn_token_chk.isChecked()
        return GeoNodeConfig(
            url=self.gn_url_edit.text().strip(),
            username=self.gn_user_edit.text().strip(),
            password="" if use_token else secret,
            api_token=secret if use_token else "",
        )

    def apply_geonode_profile(self, data: dict) -> None:
        """Apply non-secret GeoNode URL/username/abstract fields from a .geosync.json profile."""
        if not isinstance(data, dict):
            return
        if "url" in data:
            self.gn_url_edit.setText(str(data.get("url") or ""))
        if "username" in data:
            self.gn_user_edit.setText(str(data.get("username") or ""))
        if "use_token" in data:
            self.gn_token_chk.setChecked(bool(data.get("use_token")))
        if "abstract" in data:
            self.gn_abstract_edit.setText(str(data.get("abstract") or ""))

    def _set_publish_status(self, state: str, short_badge: str, detail: str = "") -> None:
        self.status_badge.set_state(state, short_badge)
        if detail:
            self.publish_detail_badge.set_state(state, detail)
            self.publish_detail_badge.setVisible(True)
        else:
            self.publish_detail_badge.setVisible(False)

    def _set_gn_status(self, state: str, short_badge: str, detail: str = "") -> None:
        self.gn_status_badge.set_state(state, short_badge)
        if detail:
            self.gn_detail_badge.set_state(state, detail)
            self.gn_detail_badge.setVisible(True)
        else:
            self.gn_detail_badge.setVisible(False)

    def test_geonode_connection(self) -> bool:
        cfg = self.get_geonode_config()
        qgis_adapter.save_geonode_settings(cfg)
        self._set_gn_status("neutral", tr("Test..."))
        QApplication.processEvents()
        ok, msg = GeoNodeClient(cfg).test_connection()
        if ok:
            self._set_gn_status("ok", tr("Connecté"), msg)
        else:
            self._set_gn_status("error", tr("Erreur"), msg)
        return ok

    def _cleanup_gn_tmp_dir(self) -> None:
        if self._gn_tmp_dir:
            try:
                shutil.rmtree(self._gn_tmp_dir, ignore_errors=True)
            except OSError as exc:
                _logger.debug("Temp GeoNode export dir cleanup failed: %s", exc)
            self._gn_tmp_dir = ""

    def cleanup_workers(self) -> None:
        """Stop background GeoNode worker safely on plugin unload."""
        worker = self._gn_worker
        if worker is not None:
            try:
                if worker.isRunning():
                    worker.requestInterruption()
                    worker.wait(5000)
            except RuntimeError:
                pass
            self._gn_worker = None
        self._cleanup_gn_tmp_dir()

    def _on_gn_progress(self, pct: int, msg: str) -> None:
        self.gn_progress.setValue(max(0, min(100, int(pct))))
        self.gn_progress_lbl.setText(msg)

    def _on_gn_layer_finished(self, idx: int, total: int, res) -> None:
        self._log(
            f"[GeoNode {idx}/{total}] {res.layer_name} → {res.status} ({res.message})"
            + (f" — {res.dataset_url}" if res.dataset_url else "")
        )

    def _on_gn_finished(self, results: list, err_msg: str) -> None:
        worker = self._gn_worker
        self._gn_worker = None
        if worker is not None:
            worker.deleteLater()
        self._cleanup_gn_tmp_dir()
        self.gn_publish_btn.setEnabled(True)
        self.gn_test_btn.setEnabled(True)

        if err_msg:
            self._toggle_log(True)
            self._log(f"ERREUR GeoNode : {err_msg}")
            self.gn_progress_lbl.setText(tr("Erreur : {exc}", exc=err_msg))
            self._set_gn_status("error", tr("Erreur"), tr("Erreur : {exc}", exc=err_msg))
            return

        self.gn_progress.setValue(100)
        self.gn_progress_lbl.setText(
            tr("{count} couche(s) publiée(s) sur GeoNode", count=len(results))
        )
        self._set_gn_status(
            "ok",
            tr("{count} publiée(s)", count=len(results)),
            tr("{count} publiée(s) sur GeoNode", count=len(results)),
        )

    def publish_to_geonode(self) -> list:
        """Export selected QGIS layers + SLD and upload them asynchronously to GeoNode API v2."""
        if self._gn_worker is not None and self._gn_worker.isRunning():
            return []

        cfg = self.get_geonode_config()
        if not cfg.normalized_url():
            self._set_gn_status("error", tr("Erreur"), tr("URL GeoNode requise"))
            return []
        qgis_adapter.save_geonode_settings(cfg)

        layers = self.layers_tab.get_selected_layers()
        if not layers:
            self._set_gn_status("warning", tr("Aucune couche cochée"))
            return []

        self.gn_publish_btn.setEnabled(False)
        self.gn_test_btn.setEnabled(False)
        self.gn_progress.setValue(5)
        self.gn_progress.setVisible(True)
        self.gn_progress_lbl.setText(tr("Préparation de l'export local..."))
        self.gn_progress_lbl.setVisible(True)
        self._set_gn_status("neutral", tr("Export local..."))
        QApplication.processEvents()

        self._cleanup_gn_tmp_dir()
        tmp_dir = tempfile.mkdtemp(prefix="geosync_gn_")
        self._gn_tmp_dir = tmp_dir
        abstract = self.gn_abstract_edit.text().strip()
        total = max(len(layers), 1)
        jobs: list[dict] = []

        try:
            for idx, lyr in enumerate(layers, start=1):
                self.gn_progress_lbl.setText(
                    tr("Export local ({idx}/{total}) : {name}...", idx=idx, total=total, name=lyr.name)
                )
                self.gn_progress.setValue(int(5 + (idx - 0.5) / total * 25))
                QApplication.processEvents()

                pub = sanitize_identifier(lyr.published_name or lyr.name)
                sld_xml = ""
                if lyr.source_type == "raster":
                    upload_path = lyr.local_path
                    raw_sld, sld_ver = qgis_adapter.export_layer_sld(lyr.layer_id)
                    if raw_sld:
                        sld_xml = self.style_engine.prepare_sld(
                            raw_sld_xml=raw_sld,
                            published_name=pub,
                            sld_version=sld_ver,
                            layer_opacity=lyr.opacity,
                            standalone_sld=True,
                        ).sld_xml
                else:
                    upload_path = qgis_adapter.export_layer_to_geopackage(
                        lyr.layer_id, tmp_dir, pub
                    )
                    raw_sld, sld_ver = qgis_adapter.export_layer_sld(lyr.layer_id)
                    if raw_sld:
                        sld_xml = self.style_engine.prepare_sld(
                            raw_sld_xml=raw_sld,
                            published_name=pub,
                            sld_version=sld_ver,
                            layer_opacity=lyr.opacity,
                            svg_search_paths=qgis_adapter.get_qgis_svg_paths(),
                            layer_attributes=qgis_adapter.get_layer_field_names(lyr.layer_id),
                            standalone_sld=True,
                        ).sld_xml

                jobs.append(
                    {
                        "file_path": upload_path,
                        "title": lyr.name,
                        "sld_xml": sld_xml,
                        "abstract": abstract,
                    }
                )
        except Exception as exc:
            self._cleanup_gn_tmp_dir()
            self.gn_publish_btn.setEnabled(True)
            self.gn_test_btn.setEnabled(True)
            self.gn_progress_lbl.setText(tr("Erreur : {exc}", exc=exc))
            self._toggle_log(True)
            self._log(f"ERREUR GeoNode : {exc}")
            self._set_gn_status("error", tr("Erreur"), tr("Erreur : {exc}", exc=exc))
            return []

        self.gn_progress.setValue(30)
        self.gn_progress_lbl.setText(tr("Envoi vers GeoNode en arrière-plan..."))
        self._set_gn_status("neutral", tr("Publication..."))

        worker = _GeoNodeUploadWorker(cfg, jobs, parent=self)
        self._gn_worker = worker
        worker.progress_changed.connect(self._on_gn_progress)
        worker.layer_finished.connect(self._on_gn_layer_finished)
        worker.finished_all.connect(self._on_gn_finished)
        worker.start()
        return []

    def _toggle_log(self, force_visible: bool | None = None) -> None:
        self._log_visible = (not self._log_visible) if force_visible is None else force_visible
        self.log_box.setVisible(self._log_visible)
        self.log_toggle_btn.setText(tr("Masquer journal ▾") if self._log_visible else tr("Journal ▸"))

    def _toggle_history(self, force_visible: bool | None = None) -> None:
        self._history_visible = (
            (not self._history_visible) if force_visible is None else force_visible
        )
        self.history_widget.setVisible(self._history_visible)
        self.history_toggle_btn.setText(
            tr("Masquer historique ▾") if self._history_visible else tr("Historique ▸")
        )
        if self._history_visible:
            self.refresh_history_choices()

    def set_auto_sync_enabled(self, enabled: bool) -> None:
        """Set Auto-Sync state programmatically (used by toolbar/menu action)."""
        if self.auto_sync_chk.isChecked() != bool(enabled):
            self.auto_sync_chk.setChecked(bool(enabled))

    def stop_auto_sync(self) -> None:
        self.auto_sync.stop()
        if self.auto_sync_chk.isChecked():
            self.auto_sync_chk.blockSignals(True)
            self.auto_sync_chk.setChecked(False)
            self.auto_sync_chk.blockSignals(False)
        self.auto_sync_badge.set_state("neutral", tr("Inactif"))

    def _on_auto_sync_checkbox_toggled(self, checked: bool) -> None:
        tracked = [lyr.layer_id for lyr in self.layers_tab.get_selected_layers()]
        self.auto_sync.set_enabled(checked, tracked)
        if checked:
            self.auto_sync_badge.set_state("ok", tr("Actif ({count} couche(s))", count=len(tracked)))
        else:
            self.auto_sync_badge.set_state("neutral", tr("Inactif"))
        self.auto_sync_toggled.emit(bool(checked))

    def _on_auto_sync_triggered(self, _dirty_ids: list, _order_changed: bool) -> None:
        if not self._is_syncing:
            self.quick_sync_now()

    def update_summary(self) -> None:
        gs_cfg = self.connection_tab.get_geoserver_config()
        mode = self.connection_tab.get_data_mode()
        pg_cfg = self.connection_tab.get_postgis_config()
        selected = self.layers_tab.get_selected_layers()

        mode_txt = tr("GeoPackage auto")
        if mode == "postgis":
            db = pg_cfg.database if pg_cfg else "?"
            mode_txt = f"PostGIS ({db})"
            if self.connection_tab.import_local_to_postgis_enabled():
                mode_txt += " " + tr("+ import local")

        full_url = gs_cfg.normalized_url() or "—"
        short_url = full_url
        for scheme in ("https://", "http://"):
            if short_url.lower().startswith(scheme) and len(short_url) > 26:
                short_url = short_url[len(scheme):]
                break
        self.sum_server_lbl.setText(short_url)
        self.sum_server_lbl.setToolTip(full_url)
        self.sum_ws_lbl.setText(gs_cfg.workspace or tr("non défini"))
        self.sum_ws_lbl.setToolTip(gs_cfg.workspace or tr("non défini"))
        self.sum_mode_lbl.setText(mode_txt)
        self.sum_mode_lbl.setToolTip(mode_txt)
        self.sum_count_lbl.setText(tr("{count} sélectionnée(s)", count=len(selected)))
        if not self.group_name_edit.text().strip() and gs_cfg.workspace:
            self.group_name_edit.setPlaceholderText(f"{sanitize_identifier(gs_cfg.workspace)}_groupe")

        if self.auto_sync.enabled:
            tracked = [lyr.layer_id for lyr in selected]
            self.auto_sync.update_tracked_layers(tracked)
            self.auto_sync_badge.set_state("ok", tr("Actif ({count} couche(s))", count=len(tracked)))

        self.refresh_history_choices()

    def _emit_sync_event(self, sync_version: int, updated_layers: list[str]) -> None:
        self.synced.emit(int(sync_version), list(updated_layers))

    def _log(self, text: str) -> None:
        self.log_box.append(text)
        QApplication.processEvents()

    @staticmethod
    def _export_styles_for_layers(layers: list[LayerSpec]) -> None:
        for lyr in layers:
            lyr.opacity = qgis_adapter.get_layer_opacity(lyr.layer_id)
            if lyr.source_type != "raster":
                sld_xml, sld_ver = qgis_adapter.export_layer_sld(lyr.layer_id)
                lyr.style_sld = sld_xml
                lyr.sld_version = sld_ver

    def publish_now(self) -> ProjectPublishReport | None:
        """Execute full non-destructive publication using SyncManager and qgis_adapter."""
        if self._is_syncing:
            return None
        self.connection_tab.save_settings()
        gs_cfg = self.connection_tab.get_geoserver_config()
        if not gs_cfg.normalized_url() or not gs_cfg.workspace:
            self._set_publish_status("error", tr("Erreur"), tr("URL GeoServer et workspace requis"))
            return None

        layers = self.layers_tab.get_selected_layers()
        if not layers:
            self._set_publish_status("warning", tr("Aucune couche cochée"))
            return None

        self._is_syncing = True
        self.publish_btn.setEnabled(False)
        self.refresh_pub_btn.setEnabled(False)
        self.log_box.clear()
        self.progress.setValue(0)
        self._set_publish_status("neutral", tr("Publication..."))

        try:
            self._export_styles_for_layers(layers)
            svg_paths = qgis_adapter.get_qgis_svg_paths()

            with GeoServerClient(gs_cfg) as client:
                mode = self.connection_tab.get_data_mode()
                pg_cfg = (
                    self.connection_tab.ensure_postgis_credentials_resolved(interactive=True)
                    if mode == "postgis"
                    else None
                )
                pg_by_db = self.connection_tab.get_all_resolved_postgis_configs()
                if mode == "postgis":
                    for cfg in pg_by_db.values():
                        if cfg.authcfg_id and (not cfg.username or not cfg.password):
                            u, p = qgis_adapter.resolve_authcfg(cfg.authcfg_id, interactive=True)
                            if u and not cfg.username:
                                cfg.username = u
                            if p and not cfg.password:
                                cfg.password = p
                import_local = self.connection_tab.import_local_to_postgis_enabled()

                manager = SyncManager(
                    gs_client=client,
                    pg_inspector=PostGISInspector() if mode == "postgis" else None,
                    style_engine=self.style_engine,
                    history_store=self.history_store,
                    on_sync_event=self._emit_sync_event,
                )

                def on_progress(idx: int, total: int, msg: str) -> None:
                    pct = int((idx / max(total, 1)) * 95)
                    self.progress.setValue(pct)
                    self._log(msg)

                def gpkg_exporter(spec: LayerSpec, out_dir: str) -> str:
                    return qgis_adapter.export_layer_to_geopackage(
                        spec.layer_id,
                        out_dir,
                        spec.published_name or spec.name,
                    )

                def pg_importer(spec: LayerSpec, target_pg: PostGISConfig) -> None:
                    qgis_adapter.import_local_layer_to_postgis(
                        spec.layer_id,
                        target_pg,
                        spec.published_name or spec.name,
                    )

                report = manager.publish_project(
                    layers=layers,
                    workspace=gs_cfg.workspace,
                    mode=mode,
                    pg_config=pg_cfg,
                    pg_configs_by_db=pg_by_db,
                    gpkg_exporter=gpkg_exporter,
                    postgis_importer=pg_importer,
                    import_local_to_postgis=import_local,
                    create_layer_group=self.create_group_chk.isChecked(),
                    layer_group_name=self.group_name_edit.text().strip(),
                    on_progress=on_progress,
                    svg_search_paths=svg_paths,
                )

            self._last_report = report
            self._last_workspace = gs_cfg.workspace
            self._last_group_name = report.layer_group_name
            self._last_layer_order = [
                r.published_name for r in report.results if r.status != "error"
            ]
            for res_item in report.results:
                if res_item.status != "error":
                    self._published_layer_ids.add(res_item.layer_id)
            for lyr in layers:
                if lyr.style_hash:
                    pub = sanitize_identifier(lyr.published_name or lyr.name)
                    self._last_style_hashes[pub] = lyr.style_hash

            self.progress.setValue(100)
            self._populate_results(report)
            self.refresh_history_choices()

            if report.has_errors:
                self._toggle_log(True)
                first_err = next((r.message for r in report.results if r.status == "error" and r.message), "")
                self._set_publish_status(
                    "warning" if report.success_count > 0 else "error",
                    tr(
                        "{ok} OK • {err} err ({elapsed}s)",
                        ok=report.success_count,
                        err=report.error_count,
                        elapsed=report.elapsed_s,
                    ),
                    first_err,
                )
            else:
                self._set_publish_status(
                    "ok",
                    tr("{ok} publiée(s) ({elapsed}s)", ok=report.success_count, elapsed=report.elapsed_s),
                )

            if report.layer_group_name:
                self._log(
                    f"Layer Group '{report.layer_group_name}' prêt : {report.layer_group_preview_url}"
                )
            self.published.emit(report)
            return report

        except Exception as exc:
            self._toggle_log(True)
            self._set_publish_status("error", tr("Erreur"), tr("Erreur : {exc}", exc=exc))
            self._log(f"ERREUR : {exc}")
            return None
        finally:
            self._is_syncing = False
            self.publish_btn.setEnabled(True)
            self.refresh_pub_btn.setEnabled(True)

    def quick_sync_now(self) -> SyncDiffReport | ProjectPublishReport | None:
        """Fast hash-diff Live Sync (< 1s): updates only changed styles & layer order."""
        if self._is_syncing:
            return None
        gs_cfg = self.connection_tab.get_geoserver_config()
        if not gs_cfg.normalized_url() or not gs_cfg.workspace:
            self._set_publish_status("error", tr("Erreur"), tr("URL GeoServer et workspace requis"))
            return None

        layers = self.layers_tab.get_selected_layers()
        if not layers:
            self._set_publish_status("warning", tr("Aucune couche cochée"))
            return None

        # If workspace changed or any selected layer hasn't been published yet in this session,
        # run full non-destructive publish_now() so data/datastores exist first.
        if (
            self._last_workspace != gs_cfg.workspace
            or any(lyr.layer_id not in self._published_layer_ids for lyr in layers)
        ):
            return self.publish_now()

        self._is_syncing = True
        self.publish_btn.setEnabled(False)
        self.refresh_pub_btn.setEnabled(False)
        self.progress.setValue(30)
        self._set_publish_status("neutral", tr("Actualisation SLD..."))

        try:
            self._export_styles_for_layers(layers)
            with GeoServerClient(gs_cfg) as client:
                manager = SyncManager(
                    gs_client=client,
                    style_engine=self.style_engine,
                    history_store=self.history_store,
                    on_sync_event=self._emit_sync_event,
                )
                group_name = (
                    self.group_name_edit.text().strip() or self._last_group_name
                    if self.create_group_chk.isChecked()
                    else ""
                )
                diff = manager.quick_sync_styles(
                    layers=layers,
                    workspace=gs_cfg.workspace,
                    last_hashes=self._last_style_hashes,
                    layer_group_name=group_name,
                    previous_layer_order=self._last_layer_order,
                    svg_search_paths=qgis_adapter.get_qgis_svg_paths(),
                )
            if diff.layer_group_updated:
                self._last_layer_order = [
                    sanitize_identifier(lyr.published_name or lyr.name) for lyr in layers
                ]
            self.progress.setValue(100)
            self.refresh_history_choices()

            if diff.has_errors:
                self._toggle_log(True)
                for lyr_name, err_msg in diff.errors.items():
                    self._log(f"[Erreur Sync] {lyr_name} : {err_msg}")
                first_sync_err = next(iter(diff.errors.values()), "")
                self._set_publish_status(
                    "warning" if diff.updated_count > 0 else "error",
                    tr("{updated} MAJ • {err} err", updated=diff.updated_count, err=len(diff.errors)),
                    first_sync_err,
                )
            elif diff.updated_count > 0 or diff.layer_group_updated:
                self._log(
                    f"[Live Sync v{diff.sync_version}] {diff.updated_count} style(s) mis à jour, "
                    f"{len(diff.skipped_unchanged)} inchangé(s) ({diff.elapsed_s}s)"
                )
                self._set_publish_status(
                    "ok",
                    tr("Actualisé ({updated} MAJ • {elapsed}s)", updated=diff.updated_count, elapsed=diff.elapsed_s),
                )
            else:
                self._log(f"[Live Sync] Aucun changement détecté ({diff.elapsed_s}s)")
                self._set_publish_status("ok", tr("Déjà à jour ({elapsed}s)", elapsed=diff.elapsed_s))
            return diff
        except Exception as exc:
            self._toggle_log(True)
            self._set_publish_status("error", tr("Erreur"), tr("Erreur sync : {exc}", exc=exc))
            self._log(f"ERREUR Live Sync : {exc}")
            return None
        finally:
            self._is_syncing = False
            self.publish_btn.setEnabled(True)
            self.refresh_pub_btn.setEnabled(True)

    def refresh_history_choices(self) -> None:
        """Populate layer & revision dropdowns from StyleHistoryStore."""
        ws = self.connection_tab.get_geoserver_config().workspace
        layers = self.layers_tab.get_layers()
        current_pub = self.hist_layer_combo.currentData()

        self.hist_layer_combo.blockSignals(True)
        self.hist_layer_combo.clear()
        for lyr in layers:
            if lyr.source_type == "raster":
                continue
            pub = sanitize_identifier(lyr.published_name or lyr.name)
            revs = self.history_store.list_revisions(ws, pub) if ws else []
            if revs:
                self.hist_layer_combo.addItem(f"{pub} ({len(revs)})", pub)

        if current_pub:
            idx = self.hist_layer_combo.findData(current_pub)
            if idx >= 0:
                self.hist_layer_combo.setCurrentIndex(idx)
        self.hist_layer_combo.blockSignals(False)
        self._on_hist_layer_changed()

    def _on_hist_layer_changed(self) -> None:
        ws = self.connection_tab.get_geoserver_config().workspace
        pub = str(self.hist_layer_combo.currentData() or "")
        self.hist_rev_combo.clear()
        if not ws or not pub:
            self.rollback_btn.setEnabled(False)
            return
        revs = self.history_store.list_revisions(ws, pub)
        for idx, rev in enumerate(revs):
            ts_short = rev.timestamp.replace("T", " ").replace("+00:00", "Z")
            tag = tr("actuel") if idx == 0 else f"v-{idx}"
            note = f" • {rev.note}" if rev.note else ""
            label = f"[{tag}] {ts_short} • #{rev.style_hash[:7]}{note}"
            self.hist_rev_combo.addItem(label, rev.revision_id)
        self.rollback_btn.setEnabled(len(revs) > 0)

    def rollback_selected_style(self) -> bool:
        """Restore the chosen historical SLD revision onto GeoServer."""
        gs_cfg = self.connection_tab.get_geoserver_config()
        pub = str(self.hist_layer_combo.currentData() or "")
        rev_id = str(self.hist_rev_combo.currentData() or "")
        if not gs_cfg.workspace or not pub or not rev_id:
            return False

        try:
            with GeoServerClient(gs_cfg) as client:
                manager = SyncManager(
                    gs_client=client,
                    style_engine=self.style_engine,
                    history_store=self.history_store,
                    on_sync_event=self._emit_sync_event,
                )
                restored = manager.rollback_style(gs_cfg.workspace, pub, rev_id)
            self._last_style_hashes[pub] = restored.style_hash
            self.refresh_history_choices()
            self._log(f"[Rollback] Style '{pub}' restauré vers #{restored.style_hash[:7]}")
            self._set_publish_status("ok", tr("Style '{pub}' restauré", pub=pub))
            return True
        except Exception as exc:
            self._toggle_log(True)
            self._log(f"ERREUR Rollback : {exc}")
            self._set_publish_status("error", tr("Erreur"), tr("Erreur rollback : {exc}", exc=exc))
            return False

    def _populate_results(self, report: ProjectPublishReport) -> None:
        has_rows = len(report.results) > 0
        self.results_empty_lbl.setVisible(not has_rows)
        self.results_table.setVisible(has_rows)
        self.results_table.clearContents()
        self.results_table.setRowCount(0)
        self.results_table.setRowCount(len(report.results))
        for row, res in enumerate(report.results):
            self.results_table.setItem(row, 0, QTableWidgetItem(res.published_name))
            status_fr = {
                "created": tr("Créée"),
                "updated": tr("Mise à jour"),
                "skipped": tr("Ignorée"),
                "error": tr("Erreur"),
            }.get(res.status, res.status)
            self.results_table.setItem(row, 1, QTableWidgetItem(status_fr))
            self.results_table.setItem(row, 2, QTableWidgetItem(res.datastore or "—"))

            if res.wms_preview_url:
                safe_url = safe_html(res.wms_preview_url)
                link_lbl = QLabel(f"<a href='{safe_url}'>{safe_html(tr('Ouvrir WMS'))}</a>")
                link_lbl.setTextFormat(QT_RICH_TEXT)
                link_lbl.setStyleSheet("padding-left: 6px; color: #1D4ED8;")
                link_lbl.setOpenExternalLinks(True)
                self.results_table.setCellWidget(row, 3, link_lbl)
            else:
                err_item = QTableWidgetItem(res.message)
                err_item.setToolTip(res.message)
                self.results_table.setItem(row, 3, err_item)

            self._log(f"[{status_fr}] {res.published_name} — {res.message}")
