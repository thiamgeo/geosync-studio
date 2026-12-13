"""Main QGIS plugin controller for GeoSync Studio."""

from __future__ import annotations

import logging
from pathlib import Path

from qgis.core import Qgis, QgsMessageLog, QgsProject
from qgis.PyQt.QtGui import QIcon, QKeySequence
from qgis.PyQt.QtWidgets import QAction, QToolBar

_logger = logging.getLogger(__name__)

from .i18n import tr
from .ui.main_dock import GeoSyncDockWidget
from .ui.styles import QT_RIGHT_DOCK, load_svg_icon


class GeoSyncStudioPlugin:
    """Integrates GeoSync Studio into QGIS menus, toolbar, and right dock."""

    MENU_NAME = "&GeoSync Studio"

    def __init__(self, iface) -> None:
        self.iface = iface
        self.plugin_dir = Path(__file__).resolve().parent
        self.dock: GeoSyncDockWidget | None = None
        self.toolbar: QToolBar | None = None
        self.open_action: QAction | None = None
        self.sync_action: QAction | None = None
        self.auto_sync_action: QAction | None = None
        self.about_action: QAction | None = None
        self._project_signals_connected = False

    def initGui(self) -> None:  # noqa: N802 (QGIS plugin API name)
        icon_path = self.plugin_dir / "resources" / "icon.svg"
        icon = QIcon(str(icon_path)) if icon_path.is_file() else QIcon()
        sync_icon = load_svg_icon("refresh.svg") or icon

        self.dock = GeoSyncDockWidget(self.iface.mainWindow())
        self.iface.addDockWidget(QT_RIGHT_DOCK, self.dock)

        self.toolbar = self.iface.addToolBar("GeoSync Studio")
        self.toolbar.setObjectName("GeoSyncStudioToolBar")

        self.open_action = QAction(icon, "GeoSync Studio", self.iface.mainWindow())
        self.open_action.setStatusTip(tr("Ouvrir l'assistant de publication GeoSync Studio"))
        self.open_action.triggered.connect(self.toggle_dock)

        self.sync_action = QAction(
            sync_icon,
            tr("Actualiser vers GeoServer"),
            self.iface.mainWindow(),
        )
        self.sync_action.setShortcut(QKeySequence("Ctrl+Alt+S"))
        self.sync_action.setStatusTip(
            tr("Mettre à jour rapidement les styles modifiés vers GeoServer")
        )
        self.sync_action.triggered.connect(self.quick_refresh)

        self.auto_sync_action = QAction(
            tr("Sync Auto (temps réel)"),
            self.iface.mainWindow(),
        )
        self.auto_sync_action.setCheckable(True)
        self.auto_sync_action.setStatusTip(
            tr("Synchroniser automatiquement styles, étiquettes et ordre vers GeoServer")
        )
        self.auto_sync_action.toggled.connect(self._on_toolbar_auto_sync_toggled)
        self.dock.publish_tab.auto_sync_toggled.connect(self._on_panel_auto_sync_toggled)

        self.toolbar.addAction(self.open_action)
        self.toolbar.addAction(self.sync_action)
        self.toolbar.addAction(self.auto_sync_action)

        self.iface.addPluginToWebMenu(self.MENU_NAME, self.open_action)
        self.iface.addPluginToWebMenu(self.MENU_NAME, self.sync_action)
        self.iface.addPluginToWebMenu(self.MENU_NAME, self.auto_sync_action)

        self.about_action = QAction(
            icon,
            tr("À propos / Documentation"),
            self.iface.mainWindow(),
        )
        self.about_action.setStatusTip(tr("À propos de GeoSync Studio & Documentation GitHub"))
        self.about_action.triggered.connect(self._open_about)
        self.iface.addPluginToWebMenu(self.MENU_NAME, self.about_action)

        proj = QgsProject.instance()
        proj.layersAdded.connect(self._on_project_layers_changed)
        proj.layersRemoved.connect(self._on_project_layers_changed)
        if hasattr(proj, "readProject"):
            proj.readProject.connect(self._on_project_loaded)
        self._project_signals_connected = True

    def unload(self) -> None:
        if self._project_signals_connected:
            proj = QgsProject.instance()
            sigs = [proj.layersAdded, proj.layersRemoved]
            if hasattr(proj, "readProject"):
                sigs.append(proj.readProject)
            for sig in sigs:
                try:
                    sig.disconnect(self._on_project_loaded if sig == getattr(proj, "readProject", None) else self._on_project_layers_changed)
                except Exception as exc:
                    _logger.debug("Unable to disconnect project signal on unload: %s", exc)
            self._project_signals_connected = False

        if self.dock is not None:
            try:
                self.dock.shutdown_workers()
                self.dock.publish_tab.stop_auto_sync()
                self.dock.publish_tab.cleanup_workers()
                self.dock.webgis_tab.shutdown()
            except RuntimeError:
                pass

        for act in (self.open_action, self.sync_action, self.auto_sync_action, self.about_action):
            if act is not None:
                try:
                    self.iface.removePluginWebMenu(self.MENU_NAME, act)
                    act.deleteLater()
                except RuntimeError:
                    pass
        self.open_action = None
        self.sync_action = None
        self.auto_sync_action = None
        self.about_action = None

        if self.toolbar is not None:
            try:
                self.iface.mainWindow().removeToolBar(self.toolbar)
                self.toolbar.deleteLater()
            except RuntimeError:
                pass
            self.toolbar = None

        if self.dock is not None:
            try:
                self.iface.removeDockWidget(self.dock)
                self.dock.deleteLater()
            except RuntimeError:
                pass
            self.dock = None

    def _on_toolbar_auto_sync_toggled(self, checked: bool) -> None:
        if self.dock is not None:
            self.dock.publish_tab.set_auto_sync_enabled(checked)

    def _open_about(self) -> None:
        if self.dock is not None:
            self.dock.show_about_dialog()

    def _on_panel_auto_sync_toggled(self, checked: bool) -> None:
        if self.auto_sync_action is not None and self.auto_sync_action.isChecked() != checked:
            self.auto_sync_action.blockSignals(True)
            self.auto_sync_action.setChecked(checked)
            self.auto_sync_action.blockSignals(False)

    def toggle_dock(self) -> None:
        if self.dock is None:
            return
        try:
            if self.dock.isVisible():
                self.dock.hide()
            else:
                self.dock.show()
                self.dock.raise_()
        except RuntimeError:
            pass

    def quick_refresh(self) -> None:
        if self.dock is None:
            return
        try:
            self.dock.show()
            self.dock.raise_()
            gs_cfg = self.dock.connection_tab.get_geoserver_config()
            if not gs_cfg.normalized_url() or not gs_cfg.workspace:
                self.dock.tabs.setCurrentIndex(0)
                return
            self.dock.layers_tab.refresh_layers()
            self.dock.tabs.setCurrentIndex(2)
            self.dock.publish_tab.quick_sync_now()
        except Exception as exc:
            QgsMessageLog.logMessage(
                f"GeoSync Studio quick_refresh error: {exc}",
                "GeoSync Studio",
                Qgis.MessageLevel.Warning,
            )

    def _on_project_layers_changed(self, *_args) -> None:
        if self.dock is None:
            return
        try:
            self.dock.connection_tab.refresh_postgis_connections()
            self.dock.layers_tab.refresh_layers()
        except RuntimeError:
            pass
        except Exception as exc:
            QgsMessageLog.logMessage(
                f"GeoSync Studio project layer sync warning: {exc}",
                "GeoSync Studio",
                Qgis.MessageLevel.Warning,
            )

    def _on_project_loaded(self, *_args) -> None:
        if self.dock is None:
            return
        try:
            self.dock.connection_tab.refresh_postgis_connections()
            self.dock.layers_tab.refresh_layers()
            self.dock.webgis_tab.refresh_project_title()
        except RuntimeError:
            pass
        except Exception as exc:
            QgsMessageLog.logMessage(
                f"GeoSync Studio project open sync warning: {exc}",
                "GeoSync Studio",
                Qgis.MessageLevel.Warning,
            )
