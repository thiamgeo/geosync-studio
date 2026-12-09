"""Debounced PyQGIS signal listener for real-time Auto-Sync to GeoServer."""

from __future__ import annotations

import logging
from typing import Any

from qgis.core import QgsProject
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal

_logger = logging.getLogger(__name__)

try:
    from qgis.PyQt import sip as _sip
except Exception:
    try:
        import sip as _sip
    except Exception:
        _sip = None


def _is_qobj_alive(obj: Any) -> bool:
    """Return True if a PyQt/SIP QObject wrapper still backs a live C++ instance."""
    if obj is None:
        return False
    if _sip is not None:
        try:
            return not _sip.isdeleted(obj)
        except Exception:
            return False
    return True


class AutoSyncController(QObject):
    """Watches tracked QGIS layers and layer order with a debounce timer."""

    sync_triggered = pyqtSignal(list, bool)  # (dirty_layer_ids, order_changed)

    _STYLE_SIGNALS = (
        "rendererChanged",
        "styleChanged",
        "opacityChanged",
        "nameChanged",
        "legendChanged",
        "repaintRequested",
    )
    _DATA_SIGNALS = (
        "committedFeaturesAdded",
        "committedFeaturesRemoved",
        "committedAttributeValuesChanges",
        "committedGeometriesChanges",
        "attributeValueChanged",
        "committedAttributesAdded",
        "committedAttributesDeleted",
        "editingStopped",
        "dataChanged",
        "subsetStringChanged",
    )
    _LAYER_SIGNALS = _STYLE_SIGNALS + _DATA_SIGNALS

    def __init__(
        self,
        parent: QObject | None = None,
        debounce_ms: int = 1800,
        watch_all_layers: bool = False,
    ) -> None:
        super().__init__(parent)
        self._enabled = False
        self._watch_all_layers = bool(watch_all_layers)
        self._tracked_ids: set[str] = set()
        self._dirty_ids: set[str] = set()
        self._data_dirty_ids: set[str] = set()
        self.last_data_dirty_ids: set[str] = set()
        self._order_dirty = False
        self._layer_connections: list[tuple[str, Any, str, Any]] = []
        self._project_connections: list[tuple[Any, str, Any]] = []

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(max(300, int(debounce_ms)))
        self._timer.timeout.connect(self._flush)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(
        self,
        enabled: bool,
        tracked_layer_ids: list[str] | None = None,
    ) -> None:
        self._enabled = bool(enabled)
        if tracked_layer_ids is not None:
            self._tracked_ids = set(tracked_layer_ids)
        self._disconnect_all()
        self._timer.stop()
        self._dirty_ids.clear()
        self._data_dirty_ids.clear()
        self.last_data_dirty_ids.clear()
        self._order_dirty = False
        if self._enabled:
            self._connect_all()

    def update_tracked_layers(self, tracked_layer_ids: list[str]) -> None:
        self._tracked_ids = set(tracked_layer_ids)
        if self._enabled:
            self._connect_layer_signals()

    def stop(self) -> None:
        self._enabled = False
        self._timer.stop()
        self._disconnect_all()
        self._dirty_ids.clear()
        self._data_dirty_ids.clear()
        self.last_data_dirty_ids.clear()
        self._order_dirty = False

    def _connect_layer_signals(self) -> None:
        self._disconnect_layer_signals()
        proj = QgsProject.instance()
        if not _is_qobj_alive(proj):
            return
        target_ids = list(proj.mapLayers().keys()) if self._watch_all_layers else list(self._tracked_ids)
        for layer_id in target_ids:
            layer = proj.mapLayer(layer_id)
            if not _is_qobj_alive(layer):
                continue
            for sig_name in self._LAYER_SIGNALS:
                if not hasattr(layer, sig_name):
                    continue
                is_data_sig = sig_name in self._DATA_SIGNALS

                def _slot(*_args, lid=layer_id, is_data=is_data_sig):
                    self._mark_layer_dirty(lid, data_changed=is_data)

                try:
                    getattr(layer, sig_name).connect(_slot)
                    self._layer_connections.append((layer_id, layer, sig_name, _slot))
                except Exception as exc:
                    _logger.debug("Skipping signal %s on layer %s: %s", sig_name, layer_id, exc)
                    continue

    def _connect_all(self) -> None:
        self._disconnect_all()
        self._connect_layer_signals()
        proj = QgsProject.instance()
        if not _is_qobj_alive(proj):
            return

        try:
            root = proj.layerTreeRoot()
            if _is_qobj_alive(root):
                for tree_sig_name in ("layerOrderChanged", "visibilityChanged"):
                    if hasattr(root, tree_sig_name):
                        def _tree_slot(*_args):
                            self._mark_order_dirty()

                        getattr(root, tree_sig_name).connect(_tree_slot)
                        self._project_connections.append((root, tree_sig_name, _tree_slot))
        except Exception as exc:
            _logger.debug("Unable to attach layerTreeRoot signals: %s", exc)

        try:
            if hasattr(proj, "mapThemeCollection"):
                mtc = proj.mapThemeCollection()
                if _is_qobj_alive(mtc) and hasattr(mtc, "mapThemesChanged"):
                    def _theme_slot(*_args):
                        self._mark_order_dirty()

                    mtc.mapThemesChanged.connect(_theme_slot)
                    self._project_connections.append((mtc, "mapThemesChanged", _theme_slot))
        except Exception as exc:
            _logger.debug("Unable to attach mapThemesChanged signal: %s", exc)

        if self._watch_all_layers:
            if hasattr(proj, "layersWillBeRemoved"):
                try:
                    def _rm_slot(layer_ids):
                        self._on_layers_will_be_removed(layer_ids)

                    proj.layersWillBeRemoved.connect(_rm_slot)
                    self._project_connections.append((proj, "layersWillBeRemoved", _rm_slot))
                except Exception as exc:
                    _logger.debug("Unable to attach layersWillBeRemoved signal: %s", exc)
            for proj_sig_name in ("layersAdded", "layersRemoved", "readProject"):
                if hasattr(proj, proj_sig_name):
                    try:
                        def _proj_slot(*_args):
                            self._on_project_layers_changed()

                        getattr(proj, proj_sig_name).connect(_proj_slot)
                        self._project_connections.append((proj, proj_sig_name, _proj_slot))
                    except Exception as exc:
                        _logger.debug("Unable to attach project signal %s: %s", proj_sig_name, exc)

    def _on_layers_will_be_removed(self, layer_ids: list[str] | Any) -> None:
        if isinstance(layer_ids, (list, tuple, set)):
            self._disconnect_layer_signals({str(lid) for lid in layer_ids})

    def _on_project_layers_changed(self) -> None:
        if not self._enabled:
            return
        self._connect_layer_signals()
        self._mark_order_dirty()

    def _disconnect_layer_signals(self, only_ids: set[str] | None = None) -> None:
        kept: list[tuple[str, Any, str, Any]] = []
        for lid, obj, sig_name, slot in self._layer_connections:
            if only_ids is not None and lid not in only_ids:
                kept.append((lid, obj, sig_name, slot))
                continue
            if _is_qobj_alive(obj):
                try:
                    getattr(obj, sig_name).disconnect(slot)
                except (TypeError, RuntimeError):
                    pass
        self._layer_connections = kept

    def _disconnect_project_signals(self) -> None:
        for owner, sig_name, slot in self._project_connections:
            if _is_qobj_alive(owner):
                try:
                    getattr(owner, sig_name).disconnect(slot)
                except (TypeError, RuntimeError):
                    pass
        self._project_connections.clear()

    def _disconnect_all(self) -> None:
        self._disconnect_layer_signals()
        self._disconnect_project_signals()

    def _mark_layer_dirty(self, layer_id: str, data_changed: bool = False) -> None:
        if not self._enabled:
            return
        self._dirty_ids.add(layer_id)
        if data_changed:
            self._data_dirty_ids.add(layer_id)
        self._timer.start()

    def _mark_order_dirty(self) -> None:
        if not self._enabled:
            return
        self._order_dirty = True
        self._timer.start()

    def _flush(self) -> None:
        if not self._enabled:
            return
        dirty = sorted(self._dirty_ids)
        order_changed = self._order_dirty
        self.last_data_dirty_ids = set(self._data_dirty_ids)
        self._dirty_ids.clear()
        self._data_dirty_ids.clear()
        self._order_dirty = False
        if dirty or order_changed:
            self.sync_triggered.emit(dirty, order_changed)
