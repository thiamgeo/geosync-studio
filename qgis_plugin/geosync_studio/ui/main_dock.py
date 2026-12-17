"""Main GeoSync Studio DockWidget with segmented 4-step stepper and team profiles."""

from __future__ import annotations

import logging
import os
import re
import time
import xml.etree.ElementTree as ET  # nosec B405
from pathlib import Path

import requests
from qgis.PyQt.QtCore import QObject, QSettings, QThread, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QDesktopServices, QPixmap
from qgis.PyQt.QtWidgets import (
    QDialog,
    QDockWidget,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from geosync_core.profile_io import export_profile, import_profile

from ..i18n import tr
from .connection_tab import ConnectionTab
from .layers_tab import LayersTab
from .publish_tab import PublishTab
from .styles import (
    DOCK_STYLESHEET,
    QT_NO_FOCUS,
    QT_PLAIN_TEXT,
    QT_POINTING_HAND,
    UI_FONT_FAMILY,
    apply_crisp_ui_font,
    load_svg_icon,
)
from .webgis_tab import WebGISTab


_logger = logging.getLogger(__name__)


def _parse_version_tuple(ver: str) -> tuple[int, ...]:
    """Parse semantic version text (e.g. '1.0.3') into a comparable int tuple."""
    nums = [int(p) for p in re.findall(r"\d+", str(ver or ""))]
    return tuple(nums) if nums else (0,)


def _is_newer_version(remote: str, local: str) -> bool:
    """Return True strictly when remote version tuple > local version tuple."""
    r_tup = _parse_version_tuple(remote)
    l_tup = _parse_version_tuple(local)
    max_len = max(len(r_tup), len(l_tup))
    r_pad = r_tup + (0,) * (max_len - len(r_tup))
    l_pad = l_tup + (0,) * (max_len - len(l_tup))
    return r_pad > l_pad


class _UpdateCheckWorker(QThread):
    """Silent background check against GeoSync Studio plugins.xml for newer versions."""

    latest_version_found = pyqtSignal(str)
    UPDATE_XML_URL = "https://thiamgeo.github.io/geosync-studio/plugins.xml"

    def run(self) -> None:
        try:
            resp = requests.get(self.UPDATE_XML_URL, timeout=4)
            if not resp.ok:
                return
            xml_text = resp.text or ""
            upper_head = xml_text[:2048].upper()
            if "<!DOCTYPE" in upper_head or "<!ENTITY" in upper_head:
                return
            root = ET.fromstring(xml_text)  # nosec B314
            for elem in root.iter("pyqgis_plugin"):
                ver = str(elem.attrib.get("version") or elem.findtext("version") or "").strip()
                if ver:
                    self.latest_version_found.emit(ver)
                    return
        except Exception as exc:
            _logger.debug("Silent update check skipped: %s", exc)


class _StepperTabsAdapter(QObject):
    """Tab-compatible adapter wrapping QStackedWidget + segmented step buttons."""

    currentChanged = pyqtSignal(int)

    def __init__(
        self,
        stack: QStackedWidget,
        step_buttons: list[QPushButton],
        titles: list[str],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._stack = stack
        self._buttons = step_buttons
        self._titles = titles
        self._stack.currentChanged.connect(self._on_stack_changed)

    def count(self) -> int:
        return self._stack.count()

    def currentIndex(self) -> int:  # noqa: N802 (Qt API parity)
        return self._stack.currentIndex()

    def setCurrentIndex(self, index: int) -> None:  # noqa: N802 (Qt API parity)
        if 0 <= index < self._stack.count():
            self._stack.setCurrentIndex(index)

    def tabText(self, index: int) -> str:  # noqa: N802 (Qt API parity)
        if 0 <= index < len(self._titles):
            return self._titles[index]
        return ""

    def _on_stack_changed(self, index: int) -> None:
        for i, btn in enumerate(self._buttons):
            btn.setProperty("active", i == index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.currentChanged.emit(index)


def _read_plugin_version() -> str:
    """Read current plugin version string from metadata.txt (fallback 1.0.4)."""
    meta_path = Path(__file__).resolve().parent.parent / "metadata.txt"
    try:
        for line in meta_path.read_text(encoding="utf-8").splitlines():
            if line.strip().lower().startswith("version="):
                ver = line.split("=", 1)[1].strip()
                if ver:
                    return ver
    except OSError:
        pass
    return "1.0.4"


class GeoSyncDockWidget(QDockWidget):
    """Main right-docked assistant panel for GeoSync Studio."""

    _STEP_KEYS = ["1. Connexion", "2. Couches", "3. Publier", "4. WebGIS"]
    DOCS_URL = "https://thiamgeo.github.io/geosync-studio/"
    QGIS_REPO_URL = "https://plugins.qgis.org/plugins/geosync_studio/"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("GeoSync Studio", parent)
        self.setObjectName("GeoSyncStudioDock")
        self._guides_collapsed = False
        self._update_worker: _UpdateCheckWorker | None = None
        self._update_dismissed = False

        root = QWidget()
        root.setObjectName("GeoSyncRoot")
        apply_crisp_ui_font(root)
        root.setStyleSheet(DOCK_STYLESHEET)
        self.setWidget(root)

        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 1. Clean compact header + brand accent bar + segmented stepper
        brand_bar = QFrame()
        brand_bar.setObjectName("BrandAccentBar")
        main_layout.addWidget(brand_bar, 0)

        header_wrap = QFrame()
        header_wrap.setObjectName("DockHeader")
        hw_layout = QVBoxLayout(header_wrap)
        hw_layout.setContentsMargins(10, 8, 10, 8)
        hw_layout.setSpacing(8)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        logo_pix = load_svg_icon("icon.svg").pixmap(20, 20)
        if not logo_pix.isNull():
            icon_lbl = QLabel()
            icon_lbl.setPixmap(logo_pix)
            top_row.addWidget(icon_lbl, 0)

        title_lbl = QLabel("GeoSync Studio")
        title_lbl.setTextFormat(QT_PLAIN_TEXT)
        title_lbl.setStyleSheet(
            f"font-family: {UI_FONT_FAMILY}; font-size: 15.5px; font-weight: 700; color: #18202C;"
        )
        top_row.addWidget(title_lbl, 0)

        ver = _read_plugin_version()
        ver_pill = QLabel(f"v{ver}")
        ver_pill.setObjectName("VersionPill")
        ver_pill.setTextFormat(QT_PLAIN_TEXT)
        top_row.addWidget(ver_pill, 0)
        top_row.addStretch(1)

        self.profile_btn = QPushButton(f"{tr('Profil')} ▾")
        self.profile_btn.setObjectName("GhostBtn")
        self.profile_btn.setFocusPolicy(QT_NO_FOCUS)
        self.profile_btn.setCursor(QT_POINTING_HAND)
        self.profile_btn.setToolTip(
            tr("Exporter ou importer un profil d'équipe (.geosync.json, sans mot de passe)")
        )
        self.profile_btn.clicked.connect(self._open_profile_menu)
        top_row.addWidget(self.profile_btn, 0)

        self.toggle_guides_btn = QPushButton(tr("Masquer aide"))
        self.toggle_guides_btn.setObjectName("GhostBtn")
        self.toggle_guides_btn.setFocusPolicy(QT_NO_FOCUS)
        self.toggle_guides_btn.setCursor(QT_POINTING_HAND)
        self.toggle_guides_btn.clicked.connect(self._toggle_all_guides)
        top_row.addWidget(self.toggle_guides_btn, 0)

        self.about_btn = QPushButton("?")
        self.about_btn.setObjectName("GhostBtn")
        self.about_btn.setFixedWidth(26)
        self.about_btn.setFocusPolicy(QT_NO_FOCUS)
        self.about_btn.setCursor(QT_POINTING_HAND)
        self.about_btn.setToolTip(tr("À propos de GeoSync Studio & Documentation GitHub"))
        self.about_btn.clicked.connect(self.show_about_dialog)
        top_row.addWidget(self.about_btn, 0)
        hw_layout.addLayout(top_row)

        stepper_bar = QFrame()
        stepper_bar.setObjectName("StepperBar")
        sb_layout = QHBoxLayout(stepper_bar)
        sb_layout.setContentsMargins(3, 3, 3, 3)
        sb_layout.setSpacing(3)

        step_titles = [tr(k) for k in self._STEP_KEYS]
        self._step_buttons: list[QPushButton] = []
        for idx, label in enumerate(step_titles):
            btn = QPushButton(label)
            btn.setObjectName("StepBtn")
            btn.setFocusPolicy(QT_NO_FOCUS)
            btn.setCursor(QT_POINTING_HAND)
            btn.setProperty("active", idx == 0)
            btn.clicked.connect(lambda _chk=False, i=idx: self.tabs.setCurrentIndex(i))
            sb_layout.addWidget(btn, 1)
            self._step_buttons.append(btn)

        hw_layout.addWidget(stepper_bar)
        main_layout.addWidget(header_wrap, 0)

        # Compact non-intrusive update banner (hidden unless newer release detected)
        self.update_banner = QFrame()
        self.update_banner.setObjectName("UpdateBanner")
        self.update_banner.setStyleSheet(
            "#UpdateBanner { background-color: #EFF6FF; border-bottom: 1px solid #BFDBFE; }"
        )
        ub_lay = QHBoxLayout(self.update_banner)
        ub_lay.setContentsMargins(10, 5, 10, 5)
        ub_lay.setSpacing(6)

        self.update_banner_lbl = QLabel("")
        self.update_banner_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.update_banner_lbl.setStyleSheet(
            f"font-family: {UI_FONT_FAMILY}; font-size: 12.5px; font-weight: 600; color: #1E40AF;"
        )
        ub_lay.addWidget(self.update_banner_lbl, 1)

        self.update_now_btn = QPushButton(tr("Mettre à jour"))
        self.update_now_btn.setObjectName("PrimaryBtn")
        self.update_now_btn.setFocusPolicy(QT_NO_FOCUS)
        self.update_now_btn.setCursor(QT_POINTING_HAND)
        self.update_now_btn.clicked.connect(lambda _chk=False: self._open_plugin_manager_for_update())
        ub_lay.addWidget(self.update_now_btn, 0)

        self.update_dismiss_btn = QPushButton("×")
        self.update_dismiss_btn.setObjectName("GhostBtn")
        self.update_dismiss_btn.setFixedWidth(24)
        self.update_dismiss_btn.setFocusPolicy(QT_NO_FOCUS)
        self.update_dismiss_btn.setCursor(QT_POINTING_HAND)
        self.update_dismiss_btn.setToolTip(tr("Ignorer pour cette session"))
        self.update_dismiss_btn.clicked.connect(lambda _chk=False: self._dismiss_update_banner())
        ub_lay.addWidget(self.update_dismiss_btn, 0)

        self.update_banner.setVisible(False)
        main_layout.addWidget(self.update_banner, 0)

        # 2. Step content stack
        self.stack = QStackedWidget()
        self.connection_tab = ConnectionTab()
        self.layers_tab = LayersTab(self.connection_tab)
        self.publish_tab = PublishTab(self.connection_tab, self.layers_tab)
        self.webgis_tab = WebGISTab(self.connection_tab, self.layers_tab, self.publish_tab)

        self.stack.addWidget(self.connection_tab)
        self.stack.addWidget(self.layers_tab)
        self.stack.addWidget(self.publish_tab)
        self.stack.addWidget(self.webgis_tab)
        main_layout.addWidget(self.stack, 1)

        self.tabs = _StepperTabsAdapter(
            self.stack,
            self._step_buttons,
            step_titles,
            parent=self,
        )

        # 3. Sticky bottom navigation bar
        footer = QFrame()
        footer.setObjectName("DockFooter")
        f_layout = QHBoxLayout(footer)
        f_layout.setContentsMargins(10, 8, 10, 8)
        f_layout.setSpacing(8)

        self.prev_btn = QPushButton(tr("← Précédent"))
        self.prev_btn.setObjectName("SecondaryBtn")
        self.prev_btn.setFocusPolicy(QT_NO_FOCUS)
        self.prev_btn.setCursor(QT_POINTING_HAND)
        self.prev_btn.clicked.connect(self._on_prev_clicked)
        f_layout.addWidget(self.prev_btn, 0)

        f_layout.addStretch(1)

        self.footer_hint_lbl = QLabel(tr("Prêt à partager ci-dessus"))
        self.footer_hint_lbl.setObjectName("MutedText")
        self.footer_hint_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.footer_hint_lbl.setVisible(False)
        f_layout.addWidget(self.footer_hint_lbl, 0)

        self.primary_footer_btn = QPushButton(tr("Suivant : Couches →"))
        self.primary_footer_btn.setObjectName("PrimaryBtn")
        self.primary_footer_btn.setFocusPolicy(QT_NO_FOCUS)
        self.primary_footer_btn.setCursor(QT_POINTING_HAND)
        self.primary_footer_btn.clicked.connect(lambda _chk=False: self._on_primary_footer_clicked())
        f_layout.addWidget(self.primary_footer_btn, 0)

        main_layout.addWidget(footer, 0)

        # Signal wiring
        self.connection_tab.next_requested.connect(lambda: self.tabs.setCurrentIndex(1))
        self.connection_tab.connection_validated.connect(lambda ok: self._mark_step_done(0, bool(ok)))
        self.connection_tab.mode_changed.connect(lambda _mode: self.publish_tab.update_summary())
        self.layers_tab.next_requested.connect(lambda: self.tabs.setCurrentIndex(2))
        self.layers_tab.layers_changed.connect(self.publish_tab.update_summary)
        self.layers_tab.layers_changed.connect(
            lambda: self._mark_step_done(1, len(self.layers_tab.get_selected_layers()) > 0)
        )
        self.layers_tab.user_selection_changed.connect(
            lambda: self.webgis_tab._on_qgis_project_changed([], True)
        )
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.publish_tab.published.connect(self.webgis_tab.update_from_report)
        self.publish_tab.published.connect(
            lambda rep: self._mark_step_done(2, bool(rep and not rep.has_errors))
        )
        self.publish_tab.synced.connect(self.webgis_tab.notify_live_sync)

        self._mark_step_done(1, len(self.layers_tab.get_selected_layers()) > 0)
        self._sync_footer(0)
        self._schedule_update_check()

    def _schedule_update_check(self) -> None:
        if os.environ.get("GEOSYNC_SKIP_UPDATE_CHECK") == "1":
            return
        local_ver = _read_plugin_version()
        cached_ver = str(QSettings().value("GeoSyncStudio/latest_known_version", "") or "").strip()
        if cached_ver and _is_newer_version(cached_ver, local_ver):
            self._show_update_banner(cached_ver)
        QTimer.singleShot(2500, self._maybe_start_update_check)

    def _maybe_start_update_check(self) -> None:
        try:
            _ = self.update_banner.isVisible()
        except RuntimeError:
            return
        if os.environ.get("GEOSYNC_SKIP_UPDATE_CHECK") == "1":
            return
        settings = QSettings()
        last_ts = float(settings.value("GeoSyncStudio/last_update_check_ts", 0) or 0)
        if time.time() - last_ts < 43200:
            return
        if self._update_worker is not None and self._update_worker.isRunning():
            return
        settings.setValue("GeoSyncStudio/last_update_check_ts", int(time.time()))
        worker = _UpdateCheckWorker(parent=self)
        self._update_worker = worker
        worker.latest_version_found.connect(self._on_remote_version_found)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_remote_version_found(self, remote_ver: str) -> None:
        QSettings().setValue("GeoSyncStudio/latest_known_version", remote_ver)
        if _is_newer_version(remote_ver, _read_plugin_version()):
            self._show_update_banner(remote_ver)

    def _show_update_banner(self, remote_ver: str) -> None:
        if self._update_dismissed:
            return
        self.update_banner_lbl.setText(tr("Mise à jour v{ver} disponible", ver=remote_ver))
        self.update_banner.setVisible(True)

    def _dismiss_update_banner(self) -> None:
        self._update_dismissed = True
        self.update_banner.setVisible(False)

    def _open_plugin_manager_for_update(self) -> None:
        try:
            import pyplugin_installer

            installer = pyplugin_installer.instance()
            if installer is not None and hasattr(installer, "showPluginManagerWhenReady"):
                installer.showPluginManagerWhenReady()
                return
        except Exception as exc:
            _logger.debug("Fallback to QGIS repository URL for update: %s", exc)
        QDesktopServices.openUrl(QUrl(self.QGIS_REPO_URL))

    def shutdown_workers(self) -> None:
        """Stop background update check worker safely on plugin unload."""
        worker = self._update_worker
        if worker is not None:
            try:
                if worker.isRunning():
                    worker.requestInterruption()
                    worker.wait(2000)
            except RuntimeError:
                pass
            self._update_worker = None

    def _open_profile_menu(self) -> None:
        menu = QMenu(self)
        act_exp = menu.addAction(tr("Exporter profil (.geosync.json)"))
        act_imp = menu.addAction(tr("Importer profil (.geosync.json)"))
        act_exp.triggered.connect(lambda: self.export_team_profile())
        act_imp.triggered.connect(lambda: self.import_team_profile())
        pos = self.profile_btn.mapToGlobal(self.profile_btn.rect().bottomLeft())
        exec_fn = getattr(menu, "exec", None) or getattr(menu, "exec_")
        exec_fn(pos)

    def collect_team_profile(self) -> dict:
        """Build a secret-free .geosync.json team/lab profile dictionary."""
        gs = self.connection_tab.get_geoserver_config()
        pg = self.connection_tab.get_postgis_config()
        gn = self.publish_tab.get_geonode_config()
        selected_layers = [
            {
                "name": lyr.name,
                "published_name": lyr.published_name,
                "selected": lyr.selected,
            }
            for lyr in self.layers_tab.get_layers()
        ]
        return {
            "plugin_version": _read_plugin_version(),
            "geoserver": {
                "url": gs.normalized_url(),
                "username": gs.username,
                "workspace": gs.workspace,
                "non_destructive": gs.non_destructive,
            },
            "data_mode": self.connection_tab.get_data_mode(),
            "postgis": {
                "connection_name": str(self.connection_tab.pg_conn_combo.currentData() or ""),
                "host": pg.host if pg else "",
                "port": pg.port if pg else 5432,
                "database": pg.database if pg else "",
                "schema": pg.schema if pg else "public",
                "username": pg.username if pg else "",
                "import_local": self.connection_tab.import_local_to_postgis_enabled(),
            },
            "publish": {
                "create_layer_group": self.publish_tab.create_group_chk.isChecked(),
                "layer_group_name": self.publish_tab.group_name_edit.text().strip(),
            },
            "webgis": {
                "title": self.webgis_tab.title_edit.text().strip(),
                "basemap": str(self.webgis_tab.basemap_combo.currentData() or "osm"),
                "project_name": self.webgis_tab.cf_project_edit.text().strip(),
                "search": self.webgis_tab.chk_search.isChecked(),
                "measure": self.webgis_tab.chk_measure.isChecked(),
                "geolocation": self.webgis_tab.chk_geo.isChecked(),
            },
            "geonode": {
                "url": gn.normalized_url(),
                "username": gn.username,
                "use_token": bool(gn.api_token),
                "abstract": self.publish_tab.gn_abstract_edit.text().strip(),
            },
            "layers": selected_layers,
        }

    def apply_team_profile(self, profile: dict) -> None:
        """Apply non-secret team/lab profile settings onto UI tabs."""
        gs = profile.get("geoserver") or {}
        if isinstance(gs, dict):
            if gs.get("url"):
                self.connection_tab.gs_url_edit.setText(str(gs["url"]))
            if gs.get("username"):
                self.connection_tab.gs_user_edit.setText(str(gs["username"]))
            if gs.get("workspace"):
                self.connection_tab.ws_combo.setCurrentText(str(gs["workspace"]))

        mode = str(profile.get("data_mode") or "geopackage")
        self.connection_tab._set_mode("postgis" if mode == "postgis" else "geopackage")

        pg = profile.get("postgis") or {}
        if isinstance(pg, dict) and pg:
            if pg.get("connection_name"):
                idx = self.connection_tab.pg_conn_combo.findData(str(pg["connection_name"]))
                if idx >= 0:
                    self.connection_tab.pg_conn_combo.setCurrentIndex(idx)
            if pg.get("host"):
                self.connection_tab.pg_host_edit.setText(str(pg["host"]))
            if pg.get("port"):
                self.connection_tab.pg_port_edit.setText(str(pg["port"]))
            if pg.get("database"):
                self.connection_tab.pg_db_edit.setText(str(pg["database"]))
            if pg.get("schema"):
                self.connection_tab.pg_schema_edit.setText(str(pg["schema"]))
            if pg.get("username"):
                self.connection_tab.pg_user_edit.setText(str(pg["username"]))
            self.connection_tab.pg_import_local_chk.setChecked(bool(pg.get("import_local")))

        pub = profile.get("publish") or {}
        if isinstance(pub, dict):
            self.publish_tab.create_group_chk.setChecked(bool(pub.get("create_layer_group")))
            if "layer_group_name" in pub:
                self.publish_tab.group_name_edit.setText(str(pub.get("layer_group_name") or ""))

        wg = profile.get("webgis") or {}
        if isinstance(wg, dict):
            if wg.get("title"):
                self.webgis_tab.title_edit.setText(str(wg["title"]))
            if wg.get("basemap"):
                idx = self.webgis_tab.basemap_combo.findData(str(wg["basemap"]))
                if idx >= 0:
                    self.webgis_tab.basemap_combo.setCurrentIndex(idx)
            if wg.get("project_name"):
                self.webgis_tab.cf_project_edit.setText(str(wg["project_name"]))
            if "search" in wg:
                self.webgis_tab.chk_search.setChecked(bool(wg["search"]))
            if "measure" in wg:
                self.webgis_tab.chk_measure.setChecked(bool(wg["measure"]))
            if "geolocation" in wg:
                self.webgis_tab.chk_geo.setChecked(bool(wg["geolocation"]))

        if isinstance(profile.get("geonode"), dict):
            self.publish_tab.apply_geonode_profile(profile["geonode"])

        if isinstance(profile.get("layers"), list):
            self.layers_tab.apply_profile_layers(profile["layers"])

        self.connection_tab.save_settings()
        self.publish_tab.update_summary()

    def export_team_profile(self, path: str | None = None) -> str:
        """Export current non-secret configuration to a .geosync.json file."""
        target = path
        if not target:
            target, _ = QFileDialog.getSaveFileName(
                self,
                tr("Exporter profil (.geosync.json)"),
                "projet.geosync.json",
                "GeoSync Profile (*.geosync.json *.json)",
            )
        if not target:
            return ""
        out_path = export_profile(target, self.collect_team_profile())
        if not path:
            QMessageBox.information(
                self,
                "GeoSync Studio",
                tr("Profil exporté sans mot de passe :\n{path}", path=out_path),
            )
        return str(out_path)

    def import_team_profile(self, path: str | None = None) -> bool:
        """Import a .geosync.json profile and apply it to the assistant."""
        target = path
        if not target:
            target, _ = QFileDialog.getOpenFileName(
                self,
                tr("Importer profil (.geosync.json)"),
                "",
                "GeoSync Profile (*.geosync.json *.json)",
            )
        if not target:
            return False
        data = import_profile(target)
        self.apply_team_profile(data)
        if not path:
            QMessageBox.information(
                self,
                "GeoSync Studio",
                tr("Profil d'équipe chargé avec succès (pensez à saisir vos mots de passe si besoin)."),
            )
        return True

    def _mark_step_done(self, index: int, done: bool) -> None:
        if 0 <= index < len(self._step_buttons):
            btn = self._step_buttons[index]
            btn.setProperty("done", bool(done))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _sync_footer(self, index: int) -> None:
        self.prev_btn.setVisible(index > 0)
        is_last = index == 3
        self.primary_footer_btn.setVisible(not is_last)
        self.footer_hint_lbl.setVisible(is_last)
        labels = {
            0: "Suivant : Couches →",
            1: "Suivant : Publication →",
            2: "Suivant : WebGIS →",
            3: "Publier / Lancer WebGIS",
        }
        self.primary_footer_btn.setText(tr(labels.get(index, "Suivant →")))

    def _on_prev_clicked(self) -> None:
        idx = self.tabs.currentIndex()
        if idx > 0:
            self.tabs.setCurrentIndex(idx - 1)

    def _on_primary_footer_clicked(self) -> None:
        idx = self.tabs.currentIndex()
        if idx == 0:
            self.connection_tab.save_settings()
            self.tabs.setCurrentIndex(1)
        elif idx == 1:
            self.tabs.setCurrentIndex(2)
        elif idx == 2:
            self.tabs.setCurrentIndex(3)
        elif idx == 3:
            self.webgis_tab.primary_action()

    def _on_tab_changed(self, index: int) -> None:
        self._sync_footer(index)
        if index == 1:
            self.layers_tab.refresh_layers()
        elif index == 2:
            self.publish_tab.update_summary()

    def _toggle_all_guides(self) -> None:
        self._guides_collapsed = not self._guides_collapsed
        for guide in (
            self.connection_tab.guide_box,
            self.layers_tab.guide_box,
            self.publish_tab.guide_box,
            self.webgis_tab.guide_box,
        ):
            guide.set_collapsed(self._guides_collapsed)
        key = "Afficher aide" if self._guides_collapsed else "Masquer aide"
        self.toggle_guides_btn.setText(tr(key))

    def show_about_dialog(self) -> None:
        """Open a crisp About / Documentation modal linking to the GitHub documentation."""
        dlg = QDialog(self)
        dlg.setWindowTitle(tr("À propos de GeoSync Studio"))
        dlg.setMinimumWidth(380)
        apply_crisp_ui_font(dlg)
        dlg.setStyleSheet(DOCK_STYLESHEET)

        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        pix = load_svg_icon("icon.svg").pixmap(32, 32)
        if not pix.isNull():
            logo = QLabel()
            logo.setPixmap(pix)
            head.addWidget(logo, 0)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        t_lbl = QLabel(f"GeoSync Studio v{_read_plugin_version()}")
        t_lbl.setStyleSheet(f"font-family: {UI_FONT_FAMILY}; font-size: 15px; font-weight: 700; color: #0F172A;")
        c_lbl = QLabel("© GeoSync Studio — Cheikh THIAM (GNU GPL v3)")
        c_lbl.setStyleSheet(f"font-family: {UI_FONT_FAMILY}; font-size: 11.5px; color: #475569;")
        title_box.addWidget(t_lbl)
        title_box.addWidget(c_lbl)
        head.addLayout(title_box, 1)
        lay.addLayout(head)

        desc = QLabel(
            tr(
                "Publication fluide de projets QGIS vers GeoServer et GeoNode "
                "(PostGIS direct, GeoPackage, SLD 1.1 haute fidélité, Sync Auto) "
                "et partage 24h/24 de cartes WebGIS interactives MapLibre GL JS "
                "(Cloudflare Pages, Aperçu Wi-Fi & QR Code)."
            )
        )
        desc.setWordWrap(True)
        desc.setTextFormat(QT_PLAIN_TEXT)
        desc.setStyleSheet(f"font-family: {UI_FONT_FAMILY}; font-size: 12px; color: #1E293B; line-height: 1.4;")
        lay.addWidget(desc)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        docs_btn = QPushButton(tr("Ouvrir la documentation ↗"))
        docs_btn.setObjectName("PrimaryBtn")
        docs_btn.setFocusPolicy(QT_NO_FOCUS)
        docs_btn.setCursor(QT_POINTING_HAND)
        docs_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(self.DOCS_URL)))
        close_btn = QPushButton(tr("Fermer"))
        close_btn.setObjectName("SecondaryBtn")
        close_btn.setFocusPolicy(QT_NO_FOCUS)
        close_btn.setCursor(QT_POINTING_HAND)
        close_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(docs_btn, 1)
        btn_row.addWidget(close_btn, 0)
        lay.addLayout(btn_row)

        exec_fn = getattr(dlg, "exec", None) or getattr(dlg, "exec_")
        exec_fn()
