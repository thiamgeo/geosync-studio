"""Step 2 — Layer Selection & Smart Pre-flight Diagnostics Tab."""

from __future__ import annotations

from qgis.PyQt.QtCore import pyqtSignal
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from geosync_core.diagnostics import ProjectDiagnostics
from geosync_core.models import DiagnosticIssue, LayerSpec

from .. import qgis_adapter
from ..i18n import tr
from .styles import (
    QT_ALIGN_CENTER,
    QT_ALIGN_LEFT,
    QT_ALIGN_VCENTER,
    QT_ELIDE_RIGHT,
    QT_HEADER_FIXED,
    QT_HEADER_RESIZE_TO_CONTENTS,
    QT_HEADER_STRETCH,
    QT_ITEM_IS_EDITABLE,
    QT_ITEM_IS_ENABLED,
    QT_LEADING_POS,
    QT_NO_FOCUS,
    QT_NO_FRAME,
    QT_PLAIN_TEXT,
    QT_POINTING_HAND,
    QT_RICH_TEXT,
    QT_SCROLLBAR_ALWAYS_OFF,
    QT_SELECT_ROWS,
    QT_USER_ROLE,
    CardFrame,
    CollapsibleGuideBox,
    StatusBadge,
    load_svg_icon,
    safe_html,
)


class LayersTab(QWidget):
    """Layer selection table + live ProjectDiagnostics health check with Fix buttons."""

    next_requested = pyqtSignal()
    layers_changed = pyqtSignal()
    user_selection_changed = pyqtSignal()

    _SOURCE_LABELS = {
        "postgis": "PostGIS",
        "vector_file": "Fichier",
        "memory": "Mémoire",
        "raster": "Raster",
    }

    def __init__(self, connection_tab, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.connection_tab = connection_tab
        self._layers: list[LayerSpec] = []
        self._issues: list[DiagnosticIssue] = []
        self._row_checkboxes: list[QCheckBox] = []
        self._build_ui()
        self.refresh_layers()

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
            tr("Étape 2 — Couches & Santé du projet"),
            tr(
                "1. <b>Cochez</b> les couches à publier (double-cliquez sur <i>Nom publié</i> pour le renommer).<br/>"
                "2. Cliquez sur <b>Vérifier</b> pour contrôler SCR, noms, doublons et connexions."
            ),
            collapsed=False,
        )
        layout.addWidget(self.guide_box)

        # --- Card 1: Project Layers ---
        self.layers_card = CardFrame(
            tr("Couches du projet"),
            tr("Sélection et nommage des couches à publier"),
        )

        filter_bar = QHBoxLayout()
        filter_bar.setContentsMargins(0, 0, 0, 0)
        filter_bar.setSpacing(6)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText(tr("Rechercher une couche..."))
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.addAction(load_svg_icon("search.svg"), QT_LEADING_POS)
        self.filter_edit.textChanged.connect(self._apply_filter)
        filter_bar.addWidget(self.filter_edit, 1)

        self.check_all_btn = QPushButton(tr("Tout"))
        self.check_all_btn.setObjectName("CompactBtn")
        self.check_all_btn.setFocusPolicy(QT_NO_FOCUS)
        self.check_all_btn.setCursor(QT_POINTING_HAND)
        self.check_all_btn.setFixedHeight(28)
        self.check_all_btn.clicked.connect(lambda _chk=False: self._set_all_checked(True))
        filter_bar.addWidget(self.check_all_btn, 0)

        self.uncheck_all_btn = QPushButton(tr("Aucun"))
        self.uncheck_all_btn.setObjectName("CompactBtn")
        self.uncheck_all_btn.setFocusPolicy(QT_NO_FOCUS)
        self.uncheck_all_btn.setCursor(QT_POINTING_HAND)
        self.uncheck_all_btn.setFixedHeight(28)
        self.uncheck_all_btn.clicked.connect(lambda _chk=False: self._set_all_checked(False))
        filter_bar.addWidget(self.uncheck_all_btn, 0)

        self.refresh_btn = QPushButton()
        self.refresh_btn.setObjectName("CompactBtn")
        self.refresh_btn.setFocusPolicy(QT_NO_FOCUS)
        self.refresh_btn.setIcon(load_svg_icon("refresh.svg"))
        self.refresh_btn.setCursor(QT_POINTING_HAND)
        self.refresh_btn.setFixedSize(30, 28)
        self.refresh_btn.setToolTip(tr("Actualiser les couches depuis QGIS"))
        self.refresh_btn.clicked.connect(lambda _chk=False: self.refresh_layers())
        filter_bar.addWidget(self.refresh_btn, 0)

        self.layers_card.body_layout.addLayout(filter_bar)

        self.empty_layers_lbl = QLabel(
            tr("Aucune couche détectée dans le projet QGIS actif.\nAjoutez une couche puis cliquez sur Actualiser.")
        )
        self.empty_layers_lbl.setObjectName("EmptyState")
        self.empty_layers_lbl.setAlignment(QT_ALIGN_CENTER)
        self.empty_layers_lbl.setWordWrap(True)
        self.empty_layers_lbl.setVisible(False)
        self.layers_card.body_layout.addWidget(self.empty_layers_lbl)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ["", tr("Couche"), tr("Source"), tr("SCR"), tr("Nom publié")]
        )
        self.table.setSelectionBehavior(QT_SELECT_ROWS)
        self.table.setAlternatingRowColors(True)
        self.table.setTextElideMode(QT_ELIDE_RIGHT)
        self.table.setHorizontalScrollBarPolicy(QT_SCROLLBAR_ALWAYS_OFF)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.setMinimumHeight(165)

        header = self.table.horizontalHeader()
        header.setMinimumSectionSize(26)
        header.setDefaultAlignment(QT_ALIGN_LEFT | QT_ALIGN_VCENTER)
        header.setSectionResizeMode(0, QT_HEADER_FIXED)
        self.table.setColumnWidth(0, 30)
        header.setSectionResizeMode(1, QT_HEADER_STRETCH)
        header.setSectionResizeMode(2, QT_HEADER_RESIZE_TO_CONTENTS)
        header.setSectionResizeMode(3, QT_HEADER_RESIZE_TO_CONTENTS)
        header.setSectionResizeMode(4, QT_HEADER_STRETCH)
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.table.itemChanged.connect(self._on_table_item_changed)
        self.layers_card.body_layout.addWidget(self.table)
        layout.addWidget(self.layers_card)

        # --- Card 2: Project Health (anti-clipping stacked layout) ---
        diag_card = CardFrame(
            tr("Santé du projet"),
            tr("Pré-vérification intelligente avant publication"),
        )
        self.run_diag_btn = QPushButton(tr("Vérifier"))
        self.run_diag_btn.setObjectName("PrimaryBtn")
        self.run_diag_btn.setFocusPolicy(QT_NO_FOCUS)
        self.run_diag_btn.setCursor(QT_POINTING_HAND)
        self.run_diag_btn.clicked.connect(lambda: self.run_diagnostics(check_remote=True))
        diag_card.header_layout.addWidget(self.run_diag_btn, 0)

        self.diag_summary = StatusBadge(tr("Non vérifié — cliquez sur Vérifier"), "neutral")
        diag_card.body_layout.addWidget(self.diag_summary)

        self.diag_container = QWidget()
        self.diag_list_layout = QVBoxLayout(self.diag_container)
        self.diag_list_layout.setContentsMargins(0, 2, 0, 2)
        self.diag_list_layout.setSpacing(6)
        diag_card.body_layout.addWidget(self.diag_container)

        layout.addWidget(diag_card)
        layout.addStretch(1)

    def refresh_layers(self) -> None:
        """Reload layers from the active QGIS project while preserving manual selections."""
        try:
            prev_selected = {lyr.layer_id: (lyr.selected, lyr.published_name) for lyr in self._layers}
            fresh = qgis_adapter.extract_project_layers()
            for lyr in fresh:
                if lyr.layer_id in prev_selected:
                    sel, custom_pub = prev_selected[lyr.layer_id]
                    lyr.selected = sel
                    if custom_pub:
                        lyr.published_name = custom_pub
            self._layers = fresh
            self._populate_table()
            self._update_card_title()
            self.layers_changed.emit()
        except Exception as exc:
            self.diag_summary.set_state("error", tr("Erreur lecture couches : {exc}", exc=exc))

    def _update_card_title(self) -> None:
        sel = sum(1 for lyr in self._layers if lyr.selected)
        total = len(self._layers)
        self.layers_card.title_lbl.setText(
            tr("Couches du projet ({sel}/{total})", sel=sel, total=total)
        )

    def _geometry_icon(self, lyr: LayerSpec):
        if lyr.source_type == "raster":
            return load_svg_icon("geom-raster.svg")
        g_raw = (lyr.geometry_type or "").lower()
        if "point" in g_raw:
            return load_svg_icon("geom-point.svg")
        if "line" in g_raw:
            return load_svg_icon("geom-line.svg")
        return load_svg_icon("geom-polygon.svg")

    def _apply_filter(self, text: str = "") -> None:
        q = (text if isinstance(text, str) else self.filter_edit.text()).strip().lower()
        for row, lyr in enumerate(self._layers):
            if not q:
                self.table.setRowHidden(row, False)
                continue
            hay = " ".join(
                [
                    lyr.name or "",
                    lyr.published_name or "",
                    lyr.source_type or "",
                    lyr.crs_authid or "",
                ]
            ).lower()
            self.table.setRowHidden(row, q not in hay)

    def _populate_table(self) -> None:
        self.table.blockSignals(True)
        for row in range(self.table.rowCount()):
            old_w = self.table.cellWidget(row, 0)
            if old_w is not None:
                self.table.removeCellWidget(row, 0)
                old_w.hide()
                old_w.setParent(None)
                old_w.deleteLater()
        self.table.clearContents()
        self.table.setRowCount(0)
        self._row_checkboxes = []
        has_layers = len(self._layers) > 0
        self.empty_layers_lbl.setVisible(not has_layers)
        self.table.setVisible(has_layers)
        self.table.setRowCount(len(self._layers))
        for row, lyr in enumerate(self._layers):
            chk_holder = QTableWidgetItem()
            chk_holder.setFlags(QT_ITEM_IS_ENABLED)
            chk_holder.setData(QT_USER_ROLE, lyr.layer_id)
            self.table.setItem(row, 0, chk_holder)

            wrap = QWidget()
            wrap.setMinimumSize(26, 26)
            wrap_l = QHBoxLayout(wrap)
            wrap_l.setContentsMargins(2, 0, 2, 0)
            wrap_l.setAlignment(QT_ALIGN_CENTER)
            chk = QCheckBox()
            chk.setFocusPolicy(QT_NO_FOCUS)
            chk.setCursor(QT_POINTING_HAND)
            chk.setChecked(bool(lyr.selected))
            chk.toggled.connect(lambda state, r=row: self._on_row_checkbox_toggled(r, state))
            wrap_l.addWidget(chk)
            self.table.setCellWidget(row, 0, wrap)
            self._row_checkboxes.append(chk)

            name_item = QTableWidgetItem(lyr.name)
            name_item.setIcon(self._geometry_icon(lyr))
            src_label = tr(self._SOURCE_LABELS.get(lyr.source_type, lyr.source_type))
            tip_parts = [lyr.name, f"{src_label} • {lyr.crs_authid or tr('Manquant')}"]
            if lyr.source_type != "raster" and lyr.feature_count >= 0:
                tip_parts.append(tr("{count} entité(s)", count=lyr.feature_count))
            name_item.setToolTip("\n".join(tip_parts))
            name_item.setFlags(QT_ITEM_IS_ENABLED)
            self.table.setItem(row, 1, name_item)

            src_tip = src_label
            if lyr.is_postgis and lyr.pg_database:
                src_tip = f"PostGIS : {lyr.pg_database}.{lyr.pg_table}"
            src_item = QTableWidgetItem(src_label)
            src_item.setToolTip(src_tip)
            src_item.setFlags(QT_ITEM_IS_ENABLED)
            self.table.setItem(row, 2, src_item)

            crs_item = QTableWidgetItem(lyr.crs_authid or tr("Manquant"))
            crs_item.setFlags(QT_ITEM_IS_ENABLED)
            self.table.setItem(row, 3, crs_item)

            pub_item = QTableWidgetItem(lyr.published_name)
            pub_item.setToolTip(f"{lyr.published_name} — {tr('Double-cliquez pour renommer')}")
            pub_item.setFlags(QT_ITEM_IS_ENABLED | QT_ITEM_IS_EDITABLE)
            self.table.setItem(row, 4, pub_item)

        self.table.blockSignals(False)
        self._apply_filter()

    def _on_cell_clicked(self, row: int, column: int) -> None:
        if column in (0, 1) and 0 <= row < len(self._row_checkboxes):
            self._row_checkboxes[row].toggle()

    def _on_row_checkbox_toggled(self, row: int, checked: bool) -> None:
        if 0 <= row < len(self._layers):
            self._layers[row].selected = bool(checked)
            self._update_card_title()
            self.layers_changed.emit()
            self.user_selection_changed.emit()

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        row = item.row()
        if row < 0 or row >= len(self._layers):
            return
        lyr = self._layers[row]
        if item.column() == 4:
            lyr.published_name = item.text().strip()
            self.layers_changed.emit()
            self.user_selection_changed.emit()

    def _set_all_checked(self, checked: bool) -> None:
        for row, lyr in enumerate(self._layers):
            lyr.selected = checked
            if row < len(self._row_checkboxes):
                chk = self._row_checkboxes[row]
                chk.blockSignals(True)
                chk.setChecked(checked)
                chk.blockSignals(False)
        self._update_card_title()
        self.layers_changed.emit()
        self.user_selection_changed.emit()

    def get_layers(self) -> list[LayerSpec]:
        return list(self._layers)

    def get_selected_layers(self) -> list[LayerSpec]:
        return [lyr for lyr in self._layers if lyr.selected]

    def run_diagnostics(self, check_remote: bool = True) -> list[DiagnosticIssue]:
        try:
            gs_cfg = self.connection_tab.get_geoserver_config()
            mode = self.connection_tab.get_data_mode()
            pg_cfg = (
                self.connection_tab.ensure_postgis_credentials_resolved(interactive=check_remote)
                if mode == "postgis"
                else None
            )

            diag = ProjectDiagnostics()
            self._issues = diag.run(
                gs_config=gs_cfg,
                layers=self._layers,
                mode=mode,
                pg_config=pg_cfg,
                check_remote=check_remote,
            )
            self._render_diagnostics()
            return self._issues
        except Exception as exc:
            self.diag_summary.set_state("error", tr("Erreur diagnostic : {exc}", exc=exc))
            return []

    def _render_diagnostics(self) -> None:
        while self.diag_list_layout.count():
            item = self.diag_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        err_count = sum(1 for i in self._issues if i.severity == "error")
        warn_count = sum(1 for i in self._issues if i.severity == "warning")

        if err_count > 0:
            self.diag_summary.set_state(
                "error",
                tr("{err} erreur(s) • {warn} avertissement(s)", err=err_count, warn=warn_count),
            )
        elif warn_count > 0:
            self.diag_summary.set_state(
                "warning",
                tr("Prêt avec {warn} avertissement(s)", warn=warn_count),
            )
        else:
            self.diag_summary.set_state("ok", tr("Projet sain — prêt pour publication"))

        for issue in self._issues:
            row_frame = QFrame()
            row_frame.setStyleSheet(
                "QFrame { background: #FFFFFF; border: 1px solid #E4E4E7; border-radius: 5px; }"
            )
            row_l = QHBoxLayout(row_frame)
            row_l.setContentsMargins(8, 6, 8, 6)
            row_l.setSpacing(8)

            icon_name = {
                "ok": "status-ok.svg",
                "warning": "status-warning.svg",
                "error": "status-error.svg",
            }.get(issue.severity, "status-neutral.svg")
            badge = QLabel()
            pix = load_svg_icon(icon_name).pixmap(14, 14)
            if not pix.isNull():
                badge.setPixmap(pix)
            badge.setStyleSheet("border: none; background: transparent;")
            row_l.addWidget(badge, 0, QT_ALIGN_VCENTER)

            msg_html = safe_html(issue.message)
            if issue.fix_hint and issue.severity != "ok":
                msg_html += (
                    "<br/><span style='color:#64748B; font-size:11px;'>"
                    f"{safe_html(issue.fix_hint)}</span>"
                )
            msg_lbl = QLabel(msg_html)
            msg_lbl.setTextFormat(QT_RICH_TEXT)
            msg_lbl.setStyleSheet(
                "color: #1E293B; font-size: 11px; border: none; background: transparent;"
            )
            msg_lbl.setWordWrap(True)
            row_l.addWidget(msg_lbl, 1)

            if issue.fixable:
                fix_btn = QPushButton(tr("Corriger"))
                fix_btn.setObjectName("CompactBtn")
                fix_btn.setFocusPolicy(QT_NO_FOCUS)
                fix_btn.setCursor(QT_POINTING_HAND)
                fix_btn.clicked.connect(lambda _chk=False, iss=issue: self._apply_fix(iss))
                row_l.addWidget(fix_btn, 0)

            self.diag_list_layout.addWidget(row_frame)

    def apply_profile_layers(self, profile_layers: list[dict]) -> None:
        """Restore layer selection and published names from a .geosync.json team profile."""
        by_name = {
            str(entry.get("name") or ""): entry
            for entry in (profile_layers or [])
            if isinstance(entry, dict) and entry.get("name")
        }
        if not by_name:
            return
        changed = False
        for lyr in self._layers:
            entry = by_name.get(lyr.name)
            if entry is None:
                continue
            if "selected" in entry:
                lyr.selected = bool(entry["selected"])
                changed = True
            if entry.get("published_name"):
                lyr.published_name = str(entry["published_name"]).strip()
                changed = True
        if changed:
            self._populate_table()
            self._update_card_title()
            self.layers_changed.emit()

    def _apply_fix(self, issue: DiagnosticIssue) -> None:
        try:
            ok, _msg = qgis_adapter.apply_diagnostic_fix(issue, self._layers)
            if ok:
                self._populate_table()
                self.run_diagnostics(check_remote=False)
                self.layers_changed.emit()
        except Exception as exc:
            self.diag_summary.set_state("error", tr("Erreur correction : {exc}", exc=exc))
