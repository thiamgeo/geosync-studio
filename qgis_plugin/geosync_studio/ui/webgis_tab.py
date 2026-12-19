"""Step 4 — Interactive MapLibre GL JS WebGIS, Cloudflare Pages 24/7 Deploy, LAN Preview & QR Code Tab."""

from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

_logger = logging.getLogger(__name__)

from qgis.core import QgsProject, QgsVectorLayer
from qgis.PyQt.QtCore import QByteArray, QSettings, QTimer, QUrl, pyqtSignal
from qgis.PyQt.QtGui import QColor, QDesktopServices, QIcon, QIntValidator, QPainter, QPixmap
from qgis.PyQt.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

try:
    from qgis.PyQt.QtSvg import QSvgRenderer
except Exception:  # pragma: no cover - optional fallback if QtSvg is absent
    QSvgRenderer = None

from geosync_core.cloudflare_deployer import CloudflarePagesDeployer, sanitize_project_name
from geosync_core.geoserver_client import GeoServerClient
from geosync_core.models import (
    CloudflareConfig,
    ProjectPublishReport,
    WebGISLayerConfig,
    WebGISProjectConfig,
)
from geosync_core.postgis_inspector import sanitize_identifier
from geosync_core.qr_generator import qr_to_svg_bytes
from geosync_core.sync_manager import SyncManager
from geosync_core.webgis_builder import CF_SAFE_ASSET_BYTES, WebGISBuilder
from geosync_core.webgis_server import CloudflaredTunnel, WebGISServer

from .. import qgis_adapter
from ..i18n import tr
from ..live_sync import AutoSyncController
from .styles import (
    QT_ALIGN_CENTER,
    QT_ALIGN_VCENTER,
    QT_NO_FOCUS,
    QT_NO_FRAME,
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
    flash_button_feedback,
    load_svg_icon,
    safe_html,
)


def _render_qr_pixmap(url: str, size: int = 136) -> QPixmap:
    """Render a crisp QR code QPixmap from pure-Python SVG bytes."""
    svg_bytes = qr_to_svg_bytes(url, module_size=5, quiet_zone=3)
    if QSvgRenderer is not None:
        renderer = QSvgRenderer(QByteArray(svg_bytes))
        if renderer.isValid():
            pix = QPixmap(size, size)
            pix.fill(QColor("#FFFFFF"))
            painter = QPainter(pix)
            renderer.render(painter)
            painter.end()
            return pix
    pix = QPixmap()
    pix.loadFromData(svg_bytes, "SVG")
    if not pix.isNull():
        return pix.scaled(size, size)
    return pix


def _make_color_swatch_icon(hex_color: str, size: int = 12) -> QIcon:
    """Create a crisp square color swatch icon for accent color combos."""
    pix = QPixmap(size, size)
    pix.fill(QColor(hex_color))
    painter = QPainter(pix)
    painter.setPen(QColor(15, 23, 42, 65))
    painter.drawRect(0, 0, size - 1, size - 1)
    painter.end()
    return QIcon(pix)


class WebGISTab(QWidget):
    """Step 4 tab for MapLibre/Leaflet WebGIS building, Cloudflare 24/7 hosting, LAN preview & QR sharing."""

    _cf_async_progress = pyqtSignal(int, str)
    _cf_async_done = pyqtSignal(bool, object, str)

    _BASEMAPS = [
        ("OSM Standard", "osm"),
        ("Plan Rues (Esri)", "streets"),
        ("Clair (Esri)", "positron"),
        ("Sombre (Esri)", "dark"),
        ("Topographique (Esri)", "topo"),
        ("Satellite (Esri)", "satellite"),
        ("Aucun fond", "none"),
    ]
    _ENGINES = [
        ("MapLibre GL JS (WebGL)", "maplibre"),
        ("Leaflet (Léger)", "leaflet"),
    ]
    _UI_THEMES = [
        ("Clair moderne", "modern"),
        ("Flottant (plein écran)", "floating"),
        ("Sombre Studio", "dark"),
        ("Institutionnel", "editorial"),
    ]
    _ACCENTS = [
        ("Bleu Océan", "#2563EB"),
        ("Émeraude", "#059669"),
        ("Indigo", "#4F46E5"),
        ("Ardoise", "#334155"),
        ("Ambre", "#D97706"),
        ("Corail", "#E11D48"),
    ]
    _FONT_SCALES = [
        ("Standard (lisible)", "normal"),
        ("Confort (grande)", "large"),
    ]
    _POPUP_MODES = [
        ("Popup enrichi", "popup"),
        ("Panneau latéral", "panel"),
    ]
    _SIDEBAR_POSITIONS = [
        ("Ouvert à gauche", "left"),
        ("Ouvert à droite", "right"),
        ("Replié au démarrage", "collapsed"),
    ]

    def __init__(
        self,
        connection_tab,
        layers_tab,
        publish_tab,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.connection_tab = connection_tab
        self.layers_tab = layers_tab
        self.publish_tab = publish_tab
        self._mode = "standalone"  # "standalone" | "geoserver"
        self._builder = WebGISBuilder()
        self._server: WebGISServer | None = None
        self._tunnel = CloudflaredTunnel()
        self._cf_share_url = ""
        self._local_export_uri = ""
        self._local_export_dir = ""
        self._lan_local_url = ""
        self._lan_wifi_url = ""
        self._tunnel_url = ""
        self._last_share_url = ""
        self._wms_visible = False
        self._server_mode = ""  # "geoserver" | "standalone"
        self._local_sync_version = 1
        self._is_rebuilding_local = False
        self._is_deploying_cf = False
        self._cf_pending_redeploy = False
        self._pending_cf_data_dirty_ids: set[str] = set()
        self._session_exported_layer_ids: set[str] = set()
        self._geojson_meta_cache: dict[str, tuple[list[float] | None, list[str]]] = {}
        self._last_synced_fingerprint = ""

        self._webgis_watcher = AutoSyncController(self, debounce_ms=350, watch_all_layers=True)
        self._webgis_watcher.sync_triggered.connect(self._on_qgis_project_changed)
        self._cf_auto_timer = QTimer(self)
        self._cf_auto_timer.setSingleShot(True)
        self._cf_auto_timer.setInterval(1500)
        self._cf_auto_timer.timeout.connect(self._on_cf_auto_deploy_timeout)
        self._cf_async_progress.connect(self._on_cf_async_progress)
        self._cf_async_done.connect(self._on_cf_async_done)

        self._build_ui()
        self._load_initial_settings()
        self._apply_mode_ui()
        self._webgis_watcher.set_enabled(True)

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
            tr("Étape 4 — Carte WebGIS & Partage"),
            tr(
                "• <b>Publier en ligne (24h/24)</b> : exporte vos couches en GeoJSON + styles vers "
                "<b>Cloudflare Pages</b> (gratuit, sans GeoServer, accessible PC éteint).<br/>"
                "• <b>Aperçu local (Wi-Fi)</b> : carte GeoServer instantanée avec mise à jour "
                "automatique en direct et QR Code pour vos appareils sur le même Wi-Fi."
            ),
            collapsed=False,
        )
        layout.addWidget(self.guide_box)

        # Segmented Mode Switcher (no '&' to avoid Qt mnemonic underline)
        seg_bar = QFrame()
        seg_bar.setObjectName("ModeSegment")
        seg_l = QHBoxLayout(seg_bar)
        seg_l.setContentsMargins(3, 3, 3, 3)
        seg_l.setSpacing(4)

        self.btn_mode_standalone = QPushButton(tr("Publier en ligne (24h/24)"))
        self.btn_mode_standalone.setObjectName("SegmentBtn")
        self.btn_mode_standalone.setFocusPolicy(QT_NO_FOCUS)
        self.btn_mode_standalone.setIcon(load_svg_icon("cloud.svg"))
        self.btn_mode_standalone.setCursor(QT_POINTING_HAND)
        self.btn_mode_standalone.clicked.connect(lambda _chk=False: self._set_mode("standalone"))
        seg_l.addWidget(self.btn_mode_standalone, 1)

        self.btn_mode_geoserver = QPushButton(tr("Aperçu local (Wi-Fi)"))
        self.btn_mode_geoserver.setObjectName("SegmentBtn")
        self.btn_mode_geoserver.setFocusPolicy(QT_NO_FOCUS)
        self.btn_mode_geoserver.setIcon(load_svg_icon("wifi.svg"))
        self.btn_mode_geoserver.setCursor(QT_POINTING_HAND)
        self.btn_mode_geoserver.clicked.connect(lambda _chk=False: self._set_mode("geoserver"))
        seg_l.addWidget(self.btn_mode_geoserver, 1)
        layout.addWidget(seg_bar)

        # --- Card 1: Compact 2-column Map Parameters + No-Code UI/UX ---
        map_card = CardFrame(
            tr("Paramètres de la carte"),
            tr("Moteur MapLibre ou Leaflet • thème, popups, table et outils sans code"),
        )
        map_grid = QGridLayout()
        map_grid.setHorizontalSpacing(8)
        map_grid.setVerticalSpacing(5)
        map_grid.setColumnStretch(0, 3)
        map_grid.setColumnStretch(1, 2)

        map_grid.addWidget(FieldLabel(tr("Titre de la carte")), 0, 0)
        map_grid.addWidget(FieldLabel(tr("Fond de carte")), 0, 1)

        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText(tr("ex. Atlas Sanitaire"))
        self.title_edit.editingFinished.connect(lambda: self._on_qgis_project_changed([], False))
        map_grid.addWidget(self.title_edit, 1, 0)

        self.basemap_combo = QComboBox()
        for label, key in self._BASEMAPS:
            self.basemap_combo.addItem(tr(label), key)
        self.basemap_combo.currentIndexChanged.connect(
            lambda _idx=0: self._on_webgis_ui_option_changed()
        )
        map_grid.addWidget(self.basemap_combo, 1, 1)

        map_grid.addWidget(FieldLabel(tr("Moteur cartographique")), 2, 0)
        map_grid.addWidget(FieldLabel(tr("Thème visuel")), 2, 1)

        self.engine_combo = QComboBox()
        for label, key in self._ENGINES:
            self.engine_combo.addItem(tr(label), key)
        self.engine_combo.setToolTip(
            tr("MapLibre GL JS (WebGL rapide, 3D, export PNG) ou Leaflet (léger, compatibilité maximale)")
        )
        self.engine_combo.currentIndexChanged.connect(
            lambda _idx=0: self._on_webgis_ui_option_changed()
        )
        map_grid.addWidget(self.engine_combo, 3, 0)

        self.theme_combo = QComboBox()
        for label, key in self._UI_THEMES:
            self.theme_combo.addItem(tr(label), key)
        self.theme_combo.currentIndexChanged.connect(
            lambda _idx=0: self._on_webgis_ui_option_changed()
        )
        map_grid.addWidget(self.theme_combo, 3, 1)
        map_card.body_layout.addLayout(map_grid)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(10)
        self.chk_search = QCheckBox(tr("Recherche"))
        self.chk_search.setChecked(True)
        self.chk_search.toggled.connect(lambda _chk=False: self._on_webgis_ui_option_changed())
        self.chk_measure = QCheckBox(tr("Mesures"))
        self.chk_measure.setChecked(True)
        self.chk_measure.toggled.connect(lambda _chk=False: self._on_webgis_ui_option_changed())
        self.chk_geo = QCheckBox(tr("Géolocalisation"))
        self.chk_geo.setChecked(True)
        self.chk_geo.toggled.connect(lambda _chk=False: self._on_webgis_ui_option_changed())
        opts_row.addWidget(self.chk_search)
        opts_row.addWidget(self.chk_measure)
        opts_row.addWidget(self.chk_geo)
        opts_row.addStretch(1)
        map_card.body_layout.addLayout(opts_row)

        opts_row2 = QHBoxLayout()
        opts_row2.setSpacing(10)
        self.chk_attr_table = QCheckBox(tr("Table attributaire"))
        self.chk_attr_table.setChecked(True)
        self.chk_attr_table.toggled.connect(lambda _chk=False: self._on_webgis_ui_option_changed())
        self.chk_export_png = QCheckBox(tr("Export PNG"))
        self.chk_export_png.setChecked(True)
        self.chk_export_png.toggled.connect(lambda _chk=False: self._on_webgis_ui_option_changed())
        self.chk_3d_tilt = QCheckBox(tr("Vue 3D"))
        self.chk_3d_tilt.setChecked(True)
        self.chk_3d_tilt.toggled.connect(lambda _chk=False: self._on_webgis_ui_option_changed())
        self.chk_theme_toggle = QCheckBox(tr("Clair / Sombre"))
        self.chk_theme_toggle.setChecked(True)
        self.chk_theme_toggle.toggled.connect(lambda _chk=False: self._on_webgis_ui_option_changed())
        opts_row2.addWidget(self.chk_attr_table)
        opts_row2.addWidget(self.chk_export_png)
        opts_row2.addWidget(self.chk_3d_tilt)
        opts_row2.addWidget(self.chk_theme_toggle)
        opts_row2.addStretch(1)
        map_card.body_layout.addLayout(opts_row2)

        self._ux_visible = False
        self.ux_toggle_btn = QPushButton(tr("Personnalisation UI / UX ▸"))
        self.ux_toggle_btn.setObjectName("GhostBtn")
        self.ux_toggle_btn.setFocusPolicy(QT_NO_FOCUS)
        self.ux_toggle_btn.setCursor(QT_POINTING_HAND)
        self.ux_toggle_btn.clicked.connect(lambda _chk=False: self._toggle_ux_panel())
        map_card.body_layout.addWidget(self.ux_toggle_btn)

        self.ux_panel = QWidget()
        self.ux_panel.setVisible(False)
        ux_l = QVBoxLayout(self.ux_panel)
        ux_l.setContentsMargins(0, 4, 0, 0)
        ux_l.setSpacing(6)

        ux_grid = QGridLayout()
        ux_grid.setHorizontalSpacing(8)
        ux_grid.setVerticalSpacing(4)
        ux_grid.setColumnStretch(0, 1)
        ux_grid.setColumnStretch(1, 1)

        ux_grid.addWidget(FieldLabel(tr("Couleur d'accent")), 0, 0)
        ux_grid.addWidget(FieldLabel(tr("Taille des textes")), 0, 1)

        self.accent_combo = QComboBox()
        for label, hex_val in self._ACCENTS:
            self.accent_combo.addItem(_make_color_swatch_icon(hex_val), tr(label), hex_val)
        self.accent_combo.currentIndexChanged.connect(
            lambda _idx=0: self._on_webgis_ui_option_changed()
        )
        ux_grid.addWidget(self.accent_combo, 1, 0)

        self.font_scale_combo = QComboBox()
        for label, key in self._FONT_SCALES:
            self.font_scale_combo.addItem(tr(label), key)
        self.font_scale_combo.currentIndexChanged.connect(
            lambda _idx=0: self._on_webgis_ui_option_changed()
        )
        ux_grid.addWidget(self.font_scale_combo, 1, 1)

        ux_grid.addWidget(FieldLabel(tr("Affichage attributs")), 2, 0)
        ux_grid.addWidget(FieldLabel(tr("Panneau couches")), 2, 1)

        self.popup_mode_combo = QComboBox()
        for label, key in self._POPUP_MODES:
            self.popup_mode_combo.addItem(tr(label), key)
        self.popup_mode_combo.currentIndexChanged.connect(
            lambda _idx=0: self._on_webgis_ui_option_changed()
        )
        ux_grid.addWidget(self.popup_mode_combo, 3, 0)

        self.sidebar_pos_combo = QComboBox()
        for label, key in self._SIDEBAR_POSITIONS:
            self.sidebar_pos_combo.addItem(tr(label), key)
        self.sidebar_pos_combo.currentIndexChanged.connect(
            lambda _idx=0: self._on_webgis_ui_option_changed()
        )
        ux_grid.addWidget(self.sidebar_pos_combo, 3, 1)
        ux_l.addLayout(ux_grid)

        ux_l.addWidget(FieldLabel(tr("Description")))
        self.description_edit = QLineEdit()
        self.description_edit.setPlaceholderText(tr("Courte note sur la carte ou les sources (optionnel)"))
        self.description_edit.editingFinished.connect(lambda: self._on_webgis_ui_option_changed())
        ux_l.addWidget(self.description_edit)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(8)
        auth_col = QVBoxLayout()
        auth_col.setSpacing(3)
        auth_col.addWidget(FieldLabel(tr("Auteur / organisme")))
        self.author_edit = QLineEdit()
        self.author_edit.setPlaceholderText(tr("ex. Direction SIG"))
        self.author_edit.editingFinished.connect(lambda: self._on_webgis_ui_option_changed())
        auth_col.addWidget(self.author_edit)
        meta_row.addLayout(auth_col, 1)

        self.chk_fullscreen = QCheckBox(tr("Bouton plein écran"))
        self.chk_fullscreen.setChecked(True)
        self.chk_fullscreen.toggled.connect(lambda _chk=False: self._on_webgis_ui_option_changed())
        meta_row.addWidget(self.chk_fullscreen, 0, QT_ALIGN_VCENTER)
        ux_l.addLayout(meta_row)

        map_card.body_layout.addWidget(self.ux_panel)
        layout.addWidget(map_card)

        # --- Card 2: Cloudflare Pages 24/7 Hosting ---
        self.cf_card = CardFrame(
            tr("Cloudflare Pages (24h/24)"),
            tr("Hébergement HTTPS gratuit • fonctionne même sans GeoServer"),
        )
        self.cf_status_badge = StatusBadge(tr("Prêt"), "neutral", compact=True)
        self.cf_card.header_layout.addWidget(self.cf_status_badge, 0)

        self.cf_detail_badge = StatusBadge("", "neutral", compact=False)
        self.cf_detail_badge.setVisible(False)
        self.cf_card.body_layout.addWidget(self.cf_detail_badge)

        self.cf_guide = CollapsibleGuideBox(
            tr("Comment obtenir un Token gratuit ? (1 min)"),
            tr(
                '1. Ouvrez <a href="https://dash.cloudflare.com/profile/api-tokens">Cloudflare API Tokens</a> → <b>+ Create token</b>.<br/>'
                '2. Saisissez un nom, puis cliquez sur <b>Start from scratch (Custom)</b> → <b>Start with an Account policy</b>.<br/>'
                '3. Dans la barre de recherche <i>Permissions</i>, cochez <b>uniquement ces 2 cases</b> :<br/>'
                '&nbsp;&nbsp;☑ <i>Developer Platform</i> → <b>Cloudflare Pages : Edit</b> <i>(obligatoire)</i><br/>'
                '&nbsp;&nbsp;☑ <i>Account &amp; Billing</i> → <b>Account Settings : Read</b> <i>(auto-détection Account ID)</i><br/>'
                '4. Cliquez sur <b>Continue to summary</b> → <b>Create Token</b>, collez-le ici puis cliquez sur <b>Auto-détecter</b>. '
                '<a href="https://thiamgeo.github.io/geosync-studio/#cloudflare-token">Guide illustré ↗</a>'
            ),
            collapsed=True,
            subtle=True,
        )
        self.cf_card.body_layout.addWidget(self.cf_guide)

        tok_head = QHBoxLayout()
        tok_head.setContentsMargins(0, 0, 0, 0)
        tok_head.setSpacing(6)
        tok_head.addWidget(FieldLabel(tr("Token API Cloudflare")), 1)
        tok_link = QLabel(
            f'<a href="https://dash.cloudflare.com/profile/api-tokens" '
            f'style="color:#1D4ED8; text-decoration:none; font-size:11px; font-weight:600;">'
            f'{safe_html(tr("Créer un Token ↗"))}</a>'
        )
        tok_link.setTextFormat(QT_RICH_TEXT)
        tok_link.setOpenExternalLinks(True)
        tok_head.addWidget(tok_link, 0)
        self.cf_card.body_layout.addLayout(tok_head)

        self.cf_token_edit = QLineEdit()
        self.cf_token_edit.setEchoMode(QT_PASSWORD_ECHO)
        self.cf_token_edit.setPlaceholderText(tr("Collez votre jeton API Cloudflare (Pages: Edit)"))
        attach_password_toggle(self.cf_token_edit)
        self.cf_card.body_layout.addWidget(self.cf_token_edit)

        self.cf_card.body_layout.addWidget(FieldLabel(tr("Account ID (auto-détecté si vide)")))
        acc_row = QHBoxLayout()
        acc_row.setSpacing(6)
        self.cf_account_edit = QLineEdit()
        self.cf_account_edit.setPlaceholderText(tr("Auto-détecté via le Token"))
        acc_row.addWidget(self.cf_account_edit, 1)
        self.cf_detect_btn = QPushButton(tr("Auto-détecter"))
        self.cf_detect_btn.setObjectName("CompactBtn")
        self.cf_detect_btn.setFocusPolicy(QT_NO_FOCUS)
        self.cf_detect_btn.setCursor(QT_POINTING_HAND)
        self.cf_detect_btn.setToolTip(tr("Détecter automatiquement votre Account ID Cloudflare"))
        self.cf_detect_btn.clicked.connect(lambda _chk=False: self.detect_cloudflare_account())
        acc_row.addWidget(self.cf_detect_btn, 0)
        self.cf_card.body_layout.addLayout(acc_row)

        self.cf_card.body_layout.addWidget(FieldLabel(tr("Nom du projet (URL permanente)")))
        self.cf_project_edit = QLineEdit()
        self.cf_project_edit.setPlaceholderText(tr("ex. carte-sante-dakar"))
        self.cf_project_edit.textChanged.connect(self._update_slug_preview)
        self.cf_card.body_layout.addWidget(self.cf_project_edit)

        self.cf_slug_preview = QLabel(
            tr("Lien permanent : https://{slug}.pages.dev", slug="geosync-carte")
        )
        self.cf_slug_preview.setObjectName("MutedText")
        self.cf_slug_preview.setTextFormat(QT_PLAIN_TEXT)
        self.cf_slug_preview.setWordWrap(True)
        self.cf_card.body_layout.addWidget(self.cf_slug_preview)

        self.cf_progress = QProgressBar()
        self.cf_progress.setRange(0, 100)
        self.cf_progress.setValue(0)
        self.cf_progress.setTextVisible(True)
        self.cf_progress.setFormat("%p%")
        self.cf_progress.setFixedHeight(18)
        self.cf_progress.setVisible(False)
        self.cf_card.body_layout.addWidget(self.cf_progress)

        self.cf_auto_sync_chk = QCheckBox(
            tr("Sync auto du lien en ligne (modifs QGIS)")
        )
        self.cf_auto_sync_chk.setToolTip(
            tr(
                "Redéploie automatiquement la carte Cloudflare Pages après chaque modification dans QGIS "
                "(compression GZIP + découpage automatique des couches > 22 Mo)"
            )
        )
        self.cf_auto_sync_chk.toggled.connect(
            lambda chk: QSettings().setValue("GeoSyncStudio/cf_auto_sync", bool(chk))
        )
        self.cf_card.body_layout.addWidget(self.cf_auto_sync_chk)

        cf_btns = QHBoxLayout()
        cf_btns.setSpacing(6)
        self.cf_test_btn = QPushButton(tr("Tester"))
        self.cf_test_btn.setObjectName("SecondaryBtn")
        self.cf_test_btn.setFocusPolicy(QT_NO_FOCUS)
        self.cf_test_btn.setCursor(QT_POINTING_HAND)
        self.cf_test_btn.clicked.connect(lambda _chk=False: self.test_cloudflare_connection())
        cf_btns.addWidget(self.cf_test_btn, 0)

        self.cf_deploy_btn = QPushButton(tr("Publier / Actualiser 24h/24"))
        self.cf_deploy_btn.setObjectName("PrimaryBtn")
        self.cf_deploy_btn.setFocusPolicy(QT_NO_FOCUS)
        self.cf_deploy_btn.setIcon(load_svg_icon("upload-white.svg"))
        self.cf_deploy_btn.setCursor(QT_POINTING_HAND)
        self.cf_deploy_btn.clicked.connect(lambda _chk=False: self.deploy_cloudflare_now())
        cf_btns.addWidget(self.cf_deploy_btn, 1)
        self.cf_card.body_layout.addLayout(cf_btns)

        exp_row = QHBoxLayout()
        self.export_local_btn = QPushButton(tr("Exporter en archive ZIP (hors-ligne)"))
        self.export_local_btn.setObjectName("SecondaryBtn")
        self.export_local_btn.setFocusPolicy(QT_NO_FOCUS)
        self.export_local_btn.setIcon(load_svg_icon("archive.svg"))
        self.export_local_btn.setToolTip(
            tr("Crée une archive .zip autonome ouvrable directement sans serveur (index.html)")
        )
        self.export_local_btn.setCursor(QT_POINTING_HAND)
        self.export_local_btn.clicked.connect(lambda _chk=False: self.export_local_bundle())
        exp_row.addWidget(self.export_local_btn, 1)
        self.cf_card.body_layout.addLayout(exp_row)
        layout.addWidget(self.cf_card)

        # --- Card 3: Local / Wi-Fi Live Server ---
        self.lan_card = CardFrame(
            tr("Aperçu local & Wi-Fi"),
            tr("Diffuse votre carte sur ce PC et votre réseau Wi-Fi (symbologie exacte)"),
        )
        self.lan_status_badge = StatusBadge(tr("Arrêté"), "neutral", compact=True)
        self.lan_card.header_layout.addWidget(self.lan_status_badge, 0)

        lan_src_row = QHBoxLayout()
        lan_src_row.setSpacing(8)
        lan_src_row.addWidget(FieldLabel(tr("Moteur :")), 0, QT_ALIGN_VCENTER)
        self.lan_source_combo = QComboBox()
        self.lan_source_combo.addItem(tr("QGIS natif (symbologie exacte)"), "standalone")
        self.lan_source_combo.addItem(tr("GeoServer WMS (Live Sync)"), "geoserver")
        self.lan_source_combo.setToolTip(
            tr(
                "QGIS natif reproduit fidèlement toutes vos symbologies (hachures, motifs, icônes) "
                "sur le Wi-Fi local sans GeoServer."
            )
        )
        self.lan_source_combo.currentIndexChanged.connect(self._on_lan_source_changed)
        lan_src_row.addWidget(self.lan_source_combo, 1)
        self.lan_card.body_layout.addLayout(lan_src_row)

        port_row = QHBoxLayout()
        port_row.setSpacing(8)
        port_lbl = FieldLabel(tr("Port HTTP :"))
        port_row.addWidget(port_lbl, 0, QT_ALIGN_VCENTER)

        self.port_edit = QLineEdit("8765")
        self.port_edit.setValidator(QIntValidator(80, 65535, self))
        self.port_edit.setFixedWidth(76)
        port_row.addWidget(self.port_edit, 0, QT_ALIGN_VCENTER)

        port_row.addStretch(1)

        self.live_sync_lbl = QLabel(tr("Synchro auto prête"))
        self.live_sync_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.live_sync_lbl.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 600;")
        port_row.addWidget(self.live_sync_lbl, 0, QT_ALIGN_VCENTER)
        self.lan_card.body_layout.addLayout(port_row)

        self.lan_progress = QProgressBar()
        self.lan_progress.setRange(0, 100)
        self.lan_progress.setValue(0)
        self.lan_progress.setTextVisible(True)
        self.lan_progress.setFormat("%p%")
        self.lan_progress.setFixedHeight(18)
        self.lan_progress.setVisible(False)
        self.lan_card.body_layout.addWidget(self.lan_progress)

        lan_btns = QHBoxLayout()
        lan_btns.setSpacing(6)
        self.lan_toggle_btn = QPushButton(tr("Démarrer l'aperçu"))
        self.lan_toggle_btn.setObjectName("PrimaryBtn")
        self.lan_toggle_btn.setFocusPolicy(QT_NO_FOCUS)
        self.lan_toggle_btn.setIcon(load_svg_icon("play-white.svg"))
        self.lan_toggle_btn.setCursor(QT_POINTING_HAND)
        self.lan_toggle_btn.clicked.connect(lambda _chk=False: self.toggle_local_server())
        lan_btns.addWidget(self.lan_toggle_btn, 1)

        self.tunnel_btn = QPushButton(tr("Tunnel HTTPS"))
        self.tunnel_btn.setObjectName("SecondaryBtn")
        self.tunnel_btn.setFocusPolicy(QT_NO_FOCUS)
        self.tunnel_btn.setCursor(QT_POINTING_HAND)
        self.tunnel_btn.setToolTip(
            tr("Optionnel : génère un lien Internet temporaire via cloudflared (si installé)")
        )
        self.tunnel_btn.clicked.connect(lambda _chk=False: self.start_quick_tunnel())
        lan_btns.addWidget(self.tunnel_btn, 0)
        self.lan_card.body_layout.addLayout(lan_btns)

        self.lan_detail_badge = StatusBadge("", "neutral", compact=False)
        self.lan_detail_badge.setVisible(False)
        self.lan_card.body_layout.addWidget(self.lan_detail_badge)
        layout.addWidget(self.lan_card)

        # --- Card 4: Conditional Shared URL & QR Code ---
        self.share_card = CardFrame(
            tr("Lien partagé & QR Code"),
            tr("Scannez sur smartphone ou partagez le lien direct"),
        )
        self.share_empty_lbl = QLabel(
            tr(
                "Le lien partagé et le QR Code apparaîtront ici dès la publication en ligne "
                "ou le démarrage de l'aperçu Wi-Fi."
            )
        )
        self.share_empty_lbl.setObjectName("EmptyState")
        self.share_empty_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.share_empty_lbl.setWordWrap(True)
        self.share_card.body_layout.addWidget(self.share_empty_lbl)

        self.share_active_widget = QWidget()
        sa_l = QVBoxLayout(self.share_active_widget)
        sa_l.setContentsMargins(0, 0, 0, 0)
        sa_l.setSpacing(8)

        url_row = QHBoxLayout()
        url_row.setSpacing(6)
        self.local_url_lbl = FieldLabel(tr("Ce PC :"))
        self.local_url_lbl.setVisible(False)
        url_row.addWidget(self.local_url_lbl, 0)
        self.share_url_edit = QLineEdit()
        self.share_url_edit.setReadOnly(True)
        url_row.addWidget(self.share_url_edit, 1)

        self.copy_url_btn = QPushButton(tr("Copier"))
        self.copy_url_btn.setObjectName("SecondaryBtn")
        self.copy_url_btn.setFocusPolicy(QT_NO_FOCUS)
        self.copy_url_btn.setIcon(load_svg_icon("copy.svg"))
        self.copy_url_btn.setCursor(QT_POINTING_HAND)
        self.copy_url_btn.clicked.connect(lambda _chk=False: self._copy_share_url())
        url_row.addWidget(self.copy_url_btn, 0)

        self.open_url_btn = QPushButton(tr("Ouvrir"))
        self.open_url_btn.setObjectName("CompactBtn")
        self.open_url_btn.setFocusPolicy(QT_NO_FOCUS)
        self.open_url_btn.setIcon(load_svg_icon("external-link.svg"))
        self.open_url_btn.setCursor(QT_POINTING_HAND)
        self.open_url_btn.clicked.connect(lambda _chk=False: self._open_share_url())
        url_row.addWidget(self.open_url_btn, 0)
        sa_l.addLayout(url_row)

        self.wifi_url_widget = QWidget()
        wifi_l = QHBoxLayout(self.wifi_url_widget)
        wifi_l.setContentsMargins(0, 0, 0, 0)
        wifi_l.setSpacing(6)
        wifi_lbl = FieldLabel(tr("Wi-Fi (Mac / PC / Tél.) :"))
        wifi_l.addWidget(wifi_lbl, 0)
        self.wifi_url_edit = QLineEdit()
        self.wifi_url_edit.setReadOnly(True)
        wifi_l.addWidget(self.wifi_url_edit, 1)
        self.copy_wifi_btn = QPushButton(tr("Copier"))
        self.copy_wifi_btn.setObjectName("SecondaryBtn")
        self.copy_wifi_btn.setFocusPolicy(QT_NO_FOCUS)
        self.copy_wifi_btn.setIcon(load_svg_icon("copy.svg"))
        self.copy_wifi_btn.setCursor(QT_POINTING_HAND)
        self.copy_wifi_btn.clicked.connect(lambda _chk=False: self._copy_wifi_url())
        wifi_l.addWidget(self.copy_wifi_btn, 0)
        self.wifi_url_widget.setVisible(False)
        sa_l.addWidget(self.wifi_url_widget)

        qr_row = QHBoxLayout()
        qr_row.setSpacing(10)
        self.qr_label = QLabel()
        self.qr_label.setAlignment(QT_ALIGN_CENTER)
        self.qr_label.setFixedSize(124, 124)
        self.qr_label.setStyleSheet(
            "QLabel { background: #FFFFFF; border: 1px solid #CBD5E1; border-radius: 6px; }"
        )
        qr_row.addWidget(self.qr_label, 0)

        self.share_hint_lbl = QLabel(
            tr("Scannez ce QR Code avec un téléphone ou partagez le lien ci-dessus.")
        )
        self.share_hint_lbl.setObjectName("MutedText")
        self.share_hint_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.share_hint_lbl.setWordWrap(True)
        qr_row.addWidget(self.share_hint_lbl, 1, QT_ALIGN_VCENTER)
        sa_l.addLayout(qr_row)

        self.share_active_widget.setVisible(False)
        self.share_card.body_layout.addWidget(self.share_active_widget)
        layout.addWidget(self.share_card)

        # --- Card 5: Collapsible GeoServer WMS Links ---
        wms_card = CardFrame(
            tr("Flux WMS GeoServer"),
            tr("Liens directs OpenLayers et GetCapabilities"),
        )
        self.wms_toggle_btn = QPushButton(tr("Afficher ▸"))
        self.wms_toggle_btn.setObjectName("GhostBtn")
        self.wms_toggle_btn.setFocusPolicy(QT_NO_FOCUS)
        self.wms_toggle_btn.setCursor(QT_POINTING_HAND)
        self.wms_toggle_btn.clicked.connect(lambda: self._toggle_wms_links())
        wms_card.header_layout.addWidget(self.wms_toggle_btn, 0)

        self.wms_links_lbl = QLabel(
            tr("Publiez vos couches à l'étape 3 si vous souhaitez aussi utiliser les flux WMS GeoServer.")
        )
        self.wms_links_lbl.setTextFormat(QT_RICH_TEXT)
        self.wms_links_lbl.setWordWrap(True)
        self.wms_links_lbl.setOpenExternalLinks(True)
        self.wms_links_lbl.setVisible(False)
        wms_card.body_layout.addWidget(self.wms_links_lbl)
        layout.addWidget(wms_card)

        layout.addStretch(1)

    def _toggle_wms_links(self, force_visible: bool | None = None) -> None:
        self._wms_visible = (not self._wms_visible) if force_visible is None else force_visible
        self.wms_links_lbl.setVisible(self._wms_visible)
        self.wms_toggle_btn.setText(tr("Masquer ▾") if self._wms_visible else tr("Afficher ▸"))

    def _load_initial_settings(self) -> None:
        cfg = qgis_adapter.load_cloudflare_settings()
        self.cf_token_edit.setText(cfg.api_token)
        self.cf_account_edit.setText(cfg.account_id)
        proj_title = qgis_adapter.get_project_title() or tr("Projet QGIS")
        self.title_edit.blockSignals(True)
        self.title_edit.setText(proj_title)
        self.title_edit.blockSignals(False)
        slug = cfg.project_name or sanitize_project_name(proj_title)
        self.cf_project_edit.setText(slug)
        self._cf_share_url = qgis_adapter.load_cloudflare_last_url()
        raw_auto = QSettings().value("GeoSyncStudio/cf_auto_sync", True)
        auto_enabled = str(raw_auto).strip().lower() not in ("false", "0", "no")
        self.cf_auto_sync_chk.blockSignals(True)
        self.cf_auto_sync_chk.setChecked(auto_enabled)
        self.cf_auto_sync_chk.blockSignals(False)
        lan_mode = str(QSettings().value("GeoSyncStudio/lan_source_mode", "standalone") or "standalone").strip()
        lan_idx = self.lan_source_combo.findData(lan_mode)
        if lan_idx >= 0:
            self.lan_source_combo.blockSignals(True)
            self.lan_source_combo.setCurrentIndex(lan_idx)
            self.lan_source_combo.blockSignals(False)
        self._load_webgis_ui_settings()
        self._update_slug_preview()
        self._refresh_share_card()
        self._last_synced_fingerprint = self._compute_webgis_fingerprint()

    def _toggle_ux_panel(self) -> None:
        self._ux_visible = not self._ux_visible
        self.ux_panel.setVisible(self._ux_visible)
        self.ux_toggle_btn.setText(
            tr("Personnalisation UI / UX ▾") if self._ux_visible else tr("Personnalisation UI / UX ▸")
        )

    @staticmethod
    def _set_combo_by_data(combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def _load_webgis_ui_settings(self) -> None:
        s = QSettings()
        self._set_combo_by_data(self.engine_combo, str(s.value("GeoSyncStudio/webgis_engine", "maplibre") or "maplibre"))
        self._set_combo_by_data(self.theme_combo, str(s.value("GeoSyncStudio/webgis_ui_theme", "modern") or "modern"))
        self._set_combo_by_data(self.accent_combo, str(s.value("GeoSyncStudio/webgis_accent", "#2563EB") or "#2563EB"))
        self._set_combo_by_data(self.font_scale_combo, str(s.value("GeoSyncStudio/webgis_font_scale", "normal") or "normal"))
        self._set_combo_by_data(self.popup_mode_combo, str(s.value("GeoSyncStudio/webgis_popup_mode", "popup") or "popup"))
        self._set_combo_by_data(self.sidebar_pos_combo, str(s.value("GeoSyncStudio/webgis_sidebar_pos", "left") or "left"))

        self.description_edit.blockSignals(True)
        self.description_edit.setText(str(s.value("GeoSyncStudio/webgis_description", "") or ""))
        self.description_edit.blockSignals(False)
        self.author_edit.blockSignals(True)
        self.author_edit.setText(str(s.value("GeoSyncStudio/webgis_author", "") or ""))
        self.author_edit.blockSignals(False)

        for key, chk in (
            ("GeoSyncStudio/webgis_enable_attr_table", self.chk_attr_table),
            ("GeoSyncStudio/webgis_enable_export_png", self.chk_export_png),
            ("GeoSyncStudio/webgis_enable_3d_tilt", self.chk_3d_tilt),
            ("GeoSyncStudio/webgis_enable_theme_toggle", self.chk_theme_toggle),
            ("GeoSyncStudio/webgis_enable_fullscreen", self.chk_fullscreen),
        ):
            raw = s.value(key, True)
            val = str(raw).strip().lower() not in ("false", "0", "no")
            chk.blockSignals(True)
            chk.setChecked(val)
            chk.blockSignals(False)

        is_maplibre = str(self.engine_combo.currentData() or "maplibre") == "maplibre"
        self.chk_3d_tilt.setEnabled(is_maplibre)

    def _on_webgis_ui_option_changed(self) -> None:
        s = QSettings()
        engine = str(self.engine_combo.currentData() or "maplibre")
        self.chk_3d_tilt.setEnabled(engine == "maplibre")
        s.setValue("GeoSyncStudio/webgis_engine", engine)
        s.setValue("GeoSyncStudio/webgis_ui_theme", str(self.theme_combo.currentData() or "modern"))
        s.setValue("GeoSyncStudio/webgis_accent", str(self.accent_combo.currentData() or "#2563EB"))
        s.setValue("GeoSyncStudio/webgis_font_scale", str(self.font_scale_combo.currentData() or "normal"))
        s.setValue("GeoSyncStudio/webgis_popup_mode", str(self.popup_mode_combo.currentData() or "popup"))
        s.setValue("GeoSyncStudio/webgis_sidebar_pos", str(self.sidebar_pos_combo.currentData() or "left"))
        s.setValue("GeoSyncStudio/webgis_description", self.description_edit.text().strip())
        s.setValue("GeoSyncStudio/webgis_author", self.author_edit.text().strip())
        s.setValue("GeoSyncStudio/webgis_enable_attr_table", bool(self.chk_attr_table.isChecked()))
        s.setValue("GeoSyncStudio/webgis_enable_export_png", bool(self.chk_export_png.isChecked()))
        s.setValue("GeoSyncStudio/webgis_enable_3d_tilt", bool(self.chk_3d_tilt.isChecked()))
        s.setValue("GeoSyncStudio/webgis_enable_theme_toggle", bool(self.chk_theme_toggle.isChecked()))
        s.setValue("GeoSyncStudio/webgis_enable_fullscreen", bool(self.chk_fullscreen.isChecked()))
        self._on_qgis_project_changed([], False)

    def _ui_config_kwargs(self) -> dict:
        return {
            "engine": str(self.engine_combo.currentData() or "maplibre"),
            "ui_theme": str(self.theme_combo.currentData() or "modern"),
            "accent_color": str(self.accent_combo.currentData() or "#2563EB"),
            "font_scale": str(self.font_scale_combo.currentData() or "normal"),
            "popup_mode": str(self.popup_mode_combo.currentData() or "popup"),
            "sidebar_position": str(self.sidebar_pos_combo.currentData() or "left"),
            "description": self.description_edit.text().strip(),
            "author": self.author_edit.text().strip(),
            "enable_attribute_table": self.chk_attr_table.isChecked(),
            "enable_export_png": self.chk_export_png.isChecked(),
            "enable_3d_tilt": self.chk_3d_tilt.isChecked(),
            "enable_theme_toggle": self.chk_theme_toggle.isChecked(),
            "enable_fullscreen": self.chk_fullscreen.isChecked(),
        }

    def _on_lan_source_changed(self) -> None:
        mode_val = str(self.lan_source_combo.currentData() or "standalone")
        QSettings().setValue("GeoSyncStudio/lan_source_mode", mode_val)

    def refresh_project_title(self) -> None:
        """Refresh the WebGIS title/slug when a different QGIS project is loaded."""
        proj_title = qgis_adapter.get_project_title() or tr("Projet QGIS")
        self.title_edit.blockSignals(True)
        self.title_edit.setText(proj_title)
        self.title_edit.blockSignals(False)
        self.cf_project_edit.setText(sanitize_project_name(proj_title))
        self._update_slug_preview()
        self._session_exported_layer_ids.clear()
        self._geojson_meta_cache.clear()
        self._last_synced_fingerprint = self._compute_webgis_fingerprint()

    def _update_slug_preview(self) -> None:
        slug = sanitize_project_name(self.cf_project_edit.text() or self.title_edit.text())
        self.cf_slug_preview.setText(tr("Lien permanent : https://{slug}.pages.dev", slug=slug))

    def _set_mode(self, mode: str) -> None:
        self._mode = mode
        self._apply_mode_ui()

    def _apply_mode_ui(self) -> None:
        is_standalone = self._mode == "standalone"
        self.btn_mode_standalone.setProperty("active", is_standalone)
        self.btn_mode_geoserver.setProperty("active", not is_standalone)
        for btn in (self.btn_mode_standalone, self.btn_mode_geoserver):
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self.cf_card.setVisible(is_standalone)
        self.lan_card.setVisible(not is_standalone)
        self._refresh_share_card()

    def _save_cf_settings(self) -> CloudflareConfig:
        cfg = CloudflareConfig(
            api_token=self.cf_token_edit.text().strip(),
            account_id=self.cf_account_edit.text().strip(),
            project_name=sanitize_project_name(
                self.cf_project_edit.text().strip() or self.title_edit.text().strip()
            ),
        )
        qgis_adapter.save_cloudflare_settings(cfg)
        return cfg

    def _refresh_share_card(self) -> None:
        """Render the Share & QR Code card for the currently active tab mode without losing other mode links."""
        self.local_url_lbl.setVisible(False)
        self.wifi_url_widget.setVisible(False)
        primary_url = ""
        display_text = ""
        qr_url = ""
        hint_text = ""

        if self._mode == "standalone":
            if self._cf_share_url:
                primary_url = self._cf_share_url
                display_text = self._cf_share_url
                qr_url = self._cf_share_url
                hint_text = tr(
                    "Lien permanent 24h/24 (Cloudflare Pages) — scannez le QR Code ou partagez ce lien."
                )
            elif self._local_export_uri:
                primary_url = self._local_export_uri
                display_text = self._local_export_dir or self._local_export_uri
                zip_name = Path(self._local_export_dir).name if self._local_export_dir else "webgis.zip"
                hint_text = tr(
                    "Archive ZIP créée : {name} — décompressez-la puis double-cliquez sur index.html.",
                    name=zip_name,
                )
        else:
            if self._tunnel_url:
                primary_url = self._tunnel_url
                display_text = self._tunnel_url
                qr_url = self._tunnel_url
                hint_text = tr("Tunnel HTTPS temporaire actif — accessible depuis n'importe quel appareil.")
            elif self._lan_local_url:
                self.local_url_lbl.setVisible(True)
                primary_url = self._lan_local_url
                display_text = self._lan_local_url
                qr_url = self._lan_wifi_url or self._lan_local_url
                if self._lan_wifi_url and self._lan_wifi_url != self._lan_local_url:
                    self.wifi_url_edit.setText(self._lan_wifi_url)
                    self.wifi_url_widget.setVisible(True)
                    hint_text = tr(
                        "Sur ce PC : utilisez 127.0.0.1. Sur un autre appareil (MacBook, PC, téléphone sur le même Wi-Fi) : "
                        "utilisez le lien 192.168... ou scannez le QR Code. Si bloqué, passez le Wi-Fi Windows en « Réseau privé »."
                    )
                else:
                    hint_text = tr(
                        "Aperçu local prêt — cliquez sur Ouvrir pour afficher la carte dans le navigateur."
                    )

        self._last_share_url = primary_url
        has_url = bool(primary_url)
        self.share_url_edit.setText(display_text)
        self.share_empty_lbl.setVisible(not has_url)
        self.share_active_widget.setVisible(has_url)
        if has_url:
            if qr_url:
                pix = _render_qr_pixmap(qr_url, size=120)
                if not pix.isNull():
                    self.qr_label.setPixmap(pix)
                    self.qr_label.setVisible(True)
                else:
                    self.qr_label.setVisible(False)
            else:
                self.qr_label.setVisible(False)
            self.share_hint_lbl.setText(hint_text)

    def _set_shared_url(self, url: str) -> None:
        """Store Cloudflare share URL and refresh the share card."""
        self._cf_share_url = (url or "").strip()
        qgis_adapter.save_cloudflare_last_url(self._cf_share_url)
        self._refresh_share_card()

    def _copy_share_url(self) -> None:
        if not self._last_share_url:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._last_share_url)
        flash_button_feedback(self.copy_url_btn, tr("Copié"))
        self.share_hint_lbl.setText(tr("Lien copié : {url}", url=self._last_share_url))

    def _copy_wifi_url(self) -> None:
        url = self.wifi_url_edit.text().strip()
        if not url:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(url)
        flash_button_feedback(self.copy_wifi_btn, tr("Copié"))
        self.share_hint_lbl.setText(tr("Lien copié : {url}", url=url))

    def _open_share_url(self) -> None:
        if self._last_share_url:
            QDesktopServices.openUrl(QUrl(self._last_share_url))

    def _compute_webgis_fingerprint(self) -> str:
        """Compute a fast deterministic hash of current WebGIS title, basemap, layers, opacity & SLD/styles."""
        layer_sigs = []
        for lyr in self.layers_tab.get_selected_layers():
            pub = sanitize_identifier(lyr.published_name or lyr.name, "layer")
            opacity = qgis_adapter.get_layer_opacity(lyr.layer_id)
            style_d = qgis_adapter.extract_layer_maplibre_style(lyr.layer_id)
            sld_digest = ""
            if lyr.source_type != "raster":
                sld_xml, sld_ver = qgis_adapter.export_layer_sld(lyr.layer_id)
                if sld_xml:
                    sld_digest = hashlib.sha256(f"{sld_ver}:{sld_xml}".encode("utf-8")).hexdigest()[:16]
            layer_sigs.append(
                {
                    "id": lyr.layer_id,
                    "pub": pub,
                    "vis": bool(lyr.visible),
                    "op": round(float(opacity), 3),
                    "style": style_d,
                    "sld": sld_digest,
                }
            )
        payload = {
            "title": self.title_edit.text().strip(),
            "basemap": str(self.basemap_combo.currentData() or "osm"),
            "search": self.chk_search.isChecked(),
            "measure": self.chk_measure.isChecked(),
            "geo": self.chk_geo.isChecked(),
            "ui": self._ui_config_kwargs(),
            "layers": layer_sigs,
        }
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _collect_target_layers(self):
        self.layers_tab.refresh_layers()
        return self.layers_tab.get_selected_layers()

    def _set_cf_status(self, state: str, short_badge: str, detail: str = "") -> None:
        self.cf_status_badge.set_state(state, short_badge)
        if detail:
            self.cf_detail_badge.set_state(state, detail)
            self.cf_detail_badge.setVisible(True)
        else:
            self.cf_detail_badge.setVisible(False)

    def _set_lan_status(self, state: str, short_badge: str, detail: str = "") -> None:
        self.lan_status_badge.set_state(state, short_badge)
        if detail:
            self.lan_detail_badge.set_state(state, detail)
            self.lan_detail_badge.setVisible(True)
        else:
            self.lan_detail_badge.setVisible(False)

    @staticmethod
    def _merge_bounds(bounds_list: list[list[float]]) -> list[float] | None:
        if not bounds_list:
            return None
        return [
            min(b[0] for b in bounds_list),
            min(b[1] for b in bounds_list),
            max(b[2] for b in bounds_list),
            max(b[3] for b in bounds_list),
        ]

    @staticmethod
    def _layer_data_signature(lyr, pub: str) -> dict:
        """Build a fingerprint of a vector layer's source data to skip unchanged re-exports."""
        sig: dict = {
            "pub": pub,
            "source_type": str(lyr.source_type or ""),
            "crs": str(lyr.crs_authid or ""),
            "feature_count": int(lyr.feature_count or 0),
        }
        qlayer = QgsProject.instance().mapLayer(lyr.layer_id)
        is_modified = False
        if isinstance(qlayer, QgsVectorLayer) and qlayer.isValid():
            sig["fields"] = [f.name() for f in qlayer.fields()]
            sig["subset"] = str(qlayer.subsetString() or "")
            sig["joins"] = len(qlayer.vectorJoins()) if hasattr(qlayer, "vectorJoins") else 0
            is_modified = bool(qlayer.isModified())
            sig["is_modified"] = is_modified

        raw_path = str(getattr(lyr, "local_path", "") or "").split("|", 1)[0].strip()
        if raw_path and not is_modified:
            try:
                p = Path(raw_path)
                if p.is_file():
                    st = p.stat()
                    mtime_ns = getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9))
                    sidecar_stats: list[list] = []
                    mtimes = [mtime_ns]
                    sidecar_paths = [Path(f"{p}-wal"), Path(f"{p}-journal")]
                    if p.suffix.lower() == ".shp":
                        sidecar_paths.append(p.with_suffix(".dbf"))
                    for sc in sidecar_paths:
                        try:
                            if sc.is_file():
                                sc_st = sc.stat()
                                sc_mt = getattr(sc_st, "st_mtime_ns", int(sc_st.st_mtime * 1e9))
                                sidecar_stats.append([sc.name, sc_st.st_size, sc_mt])
                                mtimes.append(sc_mt)
                        except OSError:
                            pass
                    sig["file_path"] = str(p)
                    sig["file_size"] = st.st_size
                    sig["file_mtime_ns"] = mtime_ns
                    sig["sidecars"] = sidecar_stats
                    sig["max_src_mtime_ns"] = max(mtimes)
                    sig["is_file"] = True
                    return sig
            except OSError:
                pass
        sig["is_file"] = False
        sig["pg_database"] = str(getattr(lyr, "pg_database", "") or "")
        sig["pg_table"] = str(getattr(lyr, "pg_table", "") or "")
        return sig

    def build_standalone_bundle(
        self,
        target_dir: str | Path,
        embed_offline_js: bool = True,
        enable_live_reload: bool = False,
        dirty_data_layer_ids: set[str] | None = None,
        max_asset_bytes: int | None = None,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> Path:
        """Export active QGIS vector and raster layers and generate standalone WebGIS."""
        layers = self._collect_target_layers()
        target_layers = [lyr for lyr in layers if lyr.source_type != "wms"]
        if not target_layers:
            raise ValueError(
                tr(
                    "Aucune couche cochée à exporter. "
                    "Cochez au moins une couche dans l'étape 2 (ou ouvrez un projet QGIS)."
                )
            )

        out_path = Path(target_dir)
        data_dir = out_path / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        if not isinstance(dirty_data_layer_ids, (set, list, tuple, frozenset)):
            dirty_data_layer_ids = None
        incremental = dirty_data_layer_ids is not None

        layer_cache_path = out_path.parent / f".{out_path.name}_layer_cache.json"
        layer_cache: dict[str, dict] = {}
        if layer_cache_path.is_file():
            try:
                raw_lc = json.loads(layer_cache_path.read_text(encoding="utf-8"))
                if isinstance(raw_lc, dict):
                    layer_cache = raw_lc
            except Exception:
                layer_cache = {}
        new_layer_cache: dict[str, dict] = {}

        geojson_sources: dict[str, str | Path] = {}
        image_sources: dict[str, str | Path] = {}
        web_layers: list[WebGISLayerConfig] = []
        bounds_list: list[list[float]] = []

        total_vec = max(1, len(target_layers))
        for vec_idx, lyr in enumerate(target_layers):
            pub = sanitize_identifier(lyr.published_name or lyr.name, "layer")
            if on_progress is not None:
                pct = int(10 + ((vec_idx + 1) / total_vec) * 60)
                on_progress(pct, tr("Export couche {name}...", name=lyr.name))
            if lyr.source_type == "raster":
                png_path = data_dir / f"{pub}.png"
                _, bnd, r_style = qgis_adapter.export_raster_to_webgis_png(
                    lyr.layer_id, str(png_path)
                )
                image_sources[pub] = png_path
                if bnd:
                    bounds_list.append(bnd)
                web_layers.append(
                    WebGISLayerConfig(
                        id=lyr.layer_id,
                        name=lyr.name,
                        published_name=pub,
                        mode="image",
                        geometry_type="raster",
                        visible=lyr.visible,
                        opacity=lyr.opacity,
                        group_path=list(lyr.group_path),
                        bounds=bnd,
                        data_url=f"data/{pub}.png",
                        style=r_style,
                        fields=[],
                        feature_count=0,
                    )
                )
                continue
            gj_path = data_dir / f"{pub}.geojson"
            cache_key = str(gj_path.resolve())
            existing_gz = sorted(data_dir.glob(f"{pub}.geojson.gz")) + sorted(
                data_dir.glob(f"{pub}_part*.geojson.gz")
            )
            cur_sig = self._layer_data_signature(lyr, pub)
            prev_entry = layer_cache.get(lyr.layer_id) if isinstance(layer_cache.get(lyr.layer_id), dict) else None
            sig_matches = bool(prev_entry and prev_entry.get("sig") == cur_sig)
            is_pending_dirty = lyr.layer_id in self._pending_cf_data_dirty_ids

            cand_files = (
                existing_gz
                if (existing_gz and max_asset_bytes is not None)
                else ([gj_path] if gj_path.is_file() else [])
            )
            artifact_mtime_ns = 0
            if cand_files:
                try:
                    artifact_mtime_ns = min(
                        getattr(fp.stat(), "st_mtime_ns", int(fp.stat().st_mtime * 1e9))
                        for fp in cand_files
                    )
                except OSError:
                    artifact_mtime_ns = 0
            src_mtime_ns = int(cur_sig.get("max_src_mtime_ns") or 0)
            artifact_fresh = bool(cand_files) and (
                not bool(cur_sig.get("is_file")) or artifact_mtime_ns >= src_mtime_ns
            )

            if incremental:
                if cur_sig.get("is_file"):
                    can_reuse_existing = (
                        (lyr.layer_id not in dirty_data_layer_ids)
                        and (not is_pending_dirty)
                        and sig_matches
                        and artifact_fresh
                    )
                else:
                    can_reuse_existing = (
                        (lyr.layer_id not in dirty_data_layer_ids)
                        and (not is_pending_dirty)
                        and sig_matches
                        and (not cur_sig.get("is_modified"))
                        and bool(cand_files)
                    )
            else:
                # Always re-export non-file (PostGIS / memory) or dirty/stale layers on manual runs.
                can_reuse_existing = (
                    (not is_pending_dirty)
                    and bool(cur_sig.get("is_file"))
                    and sig_matches
                    and artifact_fresh
                )

            reused_urls: list[str] = []
            reexported = False
            if can_reuse_existing and existing_gz and max_asset_bytes is not None:
                if cache_key in self._geojson_meta_cache:
                    bnd, fields = self._geojson_meta_cache[cache_key]
                else:
                    bnd = qgis_adapter.get_layer_wgs84_bounds(lyr.layer_id)
                    fields = qgis_adapter.get_layer_field_names(lyr.layer_id)
                    self._geojson_meta_cache[cache_key] = (bnd, fields)
                reused_urls = [f"data/{p.name}" for p in existing_gz]
            elif can_reuse_existing and gj_path.is_file():
                if cache_key in self._geojson_meta_cache:
                    bnd, fields = self._geojson_meta_cache[cache_key]
                else:
                    bnd = qgis_adapter.get_layer_wgs84_bounds(lyr.layer_id)
                    fields = qgis_adapter.get_layer_field_names(lyr.layer_id)
                    self._geojson_meta_cache[cache_key] = (bnd, fields)
                geojson_sources[pub] = gj_path
            else:
                _, bnd, fields = qgis_adapter.export_layer_to_geojson(lyr.layer_id, str(gj_path))
                self._geojson_meta_cache[cache_key] = (bnd, fields)
                geojson_sources[pub] = gj_path
                reexported = True

            self._session_exported_layer_ids.add(lyr.layer_id)
            if reexported or (sig_matches and artifact_fresh):
                new_layer_cache[lyr.layer_id] = {"sig": cur_sig}
            elif prev_entry is not None:
                new_layer_cache[lyr.layer_id] = prev_entry

            if bnd:
                bounds_list.append(bnd)

            style_dict = qgis_adapter.extract_layer_maplibre_style(lyr.layer_id)
            g_raw = (lyr.geometry_type or "").lower()
            geom_kind = "point" if "point" in g_raw else ("line" if "line" in g_raw else "polygon")
            web_layers.append(
                WebGISLayerConfig(
                    id=lyr.layer_id,
                    name=lyr.name,
                    published_name=pub,
                    mode="geojson",
                    geometry_type=geom_kind,
                    visible=lyr.visible,
                    opacity=lyr.opacity,
                    group_path=list(lyr.group_path),
                    bounds=bnd,
                    data_url=reused_urls[0] if reused_urls else f"data/{pub}.geojson",
                    data_urls=reused_urls,
                    style=style_dict,
                    fields=fields,
                    feature_count=lyr.feature_count,
                )
            )

        themes = qgis_adapter.extract_project_map_themes()
        proj_crs = QgsProject.instance().crs().authid() or "EPSG:4326"
        cfg = WebGISProjectConfig(
            title=self.title_edit.text().strip() or qgis_adapter.get_project_title(),
            subtitle=tr("{count} couche(s) • GeoSync Studio", count=len(web_layers)),
            mode="standalone",
            default_basemap=str(self.basemap_combo.currentData() or "osm"),
            bounds=self._merge_bounds(bounds_list),
            layers=web_layers,
            themes=themes,
            enable_live_reload=bool(enable_live_reload),
            enable_search=self.chk_search.isChecked(),
            enable_measure=self.chk_measure.isChecked(),
            enable_geolocation=self.chk_geo.isChecked(),
            project_crs=proj_crs,
            **self._ui_config_kwargs(),
        )
        if on_progress is not None:
            on_progress(74, tr("Génération de la carte WebGIS..."))
        built_path = self._builder.build(
            cfg,
            out_path,
            geojson_sources=geojson_sources,
            image_sources=image_sources,
            embed_offline_js=embed_offline_js,
            max_asset_bytes=max_asset_bytes,
        )
        try:
            layer_cache_path.write_text(json.dumps(new_layer_cache), encoding="utf-8")
        except Exception as exc:
            _logger.debug("Unable to persist WebGIS layer cache: %s", exc)
        return built_path

    def build_geoserver_bundle(self, target_dir: str | Path) -> Path:
        """Build a live GeoServer-backed WebGIS bundle using the local CORS proxy."""
        gs_cfg = self.connection_tab.get_geoserver_config()
        ws = (gs_cfg.workspace or "").strip()
        if not gs_cfg.normalized_url() or not ws:
            raise ValueError(
                tr("Configurez d'abord votre serveur GeoServer et votre workspace à l'étape 1.")
            )

        layers = self._collect_target_layers()
        if not layers:
            raise ValueError(tr("Cochez au moins une couche à afficher dans la carte."))

        web_layers: list[WebGISLayerConfig] = []
        bounds_list: list[list[float]] = []

        for lyr in layers:
            pub = sanitize_identifier(lyr.published_name or lyr.name, "layer")
            bnd = qgis_adapter.get_layer_wgs84_bounds(lyr.layer_id)
            if bnd:
                bounds_list.append(bnd)

            g_raw = (lyr.geometry_type or "").lower()
            if lyr.source_type == "raster":
                geom_kind = "raster"
            elif "point" in g_raw:
                geom_kind = "point"
            elif "line" in g_raw:
                geom_kind = "line"
            else:
                geom_kind = "polygon"

            proxy_wms = f"geoserver/{ws}/wms"
            legend_url = (
                f"{proxy_wms}?REQUEST=GetLegendGraphic&VERSION=1.0.0"
                f"&FORMAT=image/png&TRANSPARENT=true&LAYER={ws}:{pub}"
            )
            web_layers.append(
                WebGISLayerConfig(
                    id=lyr.layer_id,
                    name=lyr.name,
                    published_name=pub,
                    mode="wms",
                    geometry_type=geom_kind,
                    visible=lyr.visible,
                    opacity=lyr.opacity,
                    group_path=list(lyr.group_path),
                    bounds=bnd,
                    wms_url=proxy_wms,
                    wms_layer=f"{ws}:{pub}",
                    legend_url=legend_url,
                )
            )

        themes = qgis_adapter.extract_project_map_themes()
        proj_crs = QgsProject.instance().crs().authid() or "EPSG:4326"
        cfg = WebGISProjectConfig(
            title=self.title_edit.text().strip() or qgis_adapter.get_project_title(),
            subtitle=f"GeoServer ({ws}) • Live Sync",
            mode="geoserver",
            default_basemap=str(self.basemap_combo.currentData() or "osm"),
            bounds=self._merge_bounds(bounds_list),
            layers=web_layers,
            themes=themes,
            enable_live_reload=True,
            enable_search=self.chk_search.isChecked(),
            enable_measure=self.chk_measure.isChecked(),
            enable_geolocation=self.chk_geo.isChecked(),
            geoserver_base_url=gs_cfg.normalized_url(),
            workspace=ws,
            project_crs=proj_crs,
            **self._ui_config_kwargs(),
        )
        return self._builder.build(cfg, target_dir)

    def detect_cloudflare_account(self) -> None:
        cfg = self._save_cf_settings()
        if not cfg.api_token:
            self._set_cf_status("warning", tr("Attention"), tr("Collez d'abord votre Token API"))
            return
        self._set_cf_status("neutral", tr("Détection..."))
        QApplication.processEvents()
        deployer = CloudflarePagesDeployer(api_token=cfg.api_token)
        ok, msg, acc_id = deployer.test_credentials()
        if acc_id:
            self.cf_account_edit.setText(acc_id)
            cfg.account_id = acc_id
            qgis_adapter.save_cloudflare_settings(cfg)
        self._set_cf_status(
            "ok" if ok else "error",
            tr("Connecté") if ok else tr("Erreur"),
            msg,
        )

    def test_cloudflare_connection(self) -> None:
        cfg = self._save_cf_settings()
        if not cfg.api_token:
            self._set_cf_status("warning", tr("Attention"), tr("Collez d'abord votre Token API"))
            return
        self._set_cf_status("neutral", tr("Test..."))
        QApplication.processEvents()
        deployer = CloudflarePagesDeployer(api_token=cfg.api_token, account_id=cfg.account_id)
        ok, msg, acc_id = deployer.test_credentials()
        if acc_id and not self.cf_account_edit.text().strip():
            self.cf_account_edit.setText(acc_id)
            cfg.account_id = acc_id
            qgis_adapter.save_cloudflare_settings(cfg)
        self._set_cf_status(
            "ok" if ok else "error",
            tr("Connecté") if ok else tr("Erreur"),
            msg,
        )

    def deploy_cloudflare_now(
        self,
        dirty_data_layer_ids: set[str] | None = None,
        async_upload: bool = True,
    ) -> None:
        if not isinstance(dirty_data_layer_ids, (set, list, tuple, frozenset)):
            dirty_data_layer_ids = None
        cfg = self._save_cf_settings()
        if not cfg.api_token:
            self._set_cf_status("warning", tr("Attention"), tr("Token API Cloudflare requis"))
            return
        if self._is_deploying_cf:
            self._cf_pending_redeploy = True
            return

        self._cf_auto_timer.stop()
        self._cf_pending_redeploy = False
        self._is_deploying_cf = True
        self.cf_deploy_btn.setEnabled(False)
        self.cf_progress.setVisible(True)
        self.cf_progress.setValue(8)
        self._set_cf_status("neutral", tr("Export..."), tr("Préparation des couches & styles..."))
        QApplication.processEvents()

        try:
            dist_dir = Path(qgis_adapter.get_webgis_build_dir()) / "standalone"
            self.build_standalone_bundle(
                dist_dir,
                embed_offline_js=False,
                dirty_data_layer_ids=dirty_data_layer_ids,
                max_asset_bytes=CF_SAFE_ASSET_BYTES,
            )
            self._pending_cf_data_dirty_ids.clear()
        except Exception as exc:
            self._is_deploying_cf = False
            self.cf_deploy_btn.setEnabled(True)
            self._set_cf_status("error", tr("Erreur"), tr("Erreur : {exc}", exc=exc))
            return

        def _worker() -> None:
            try:
                deployer = CloudflarePagesDeployer(
                    api_token=cfg.api_token,
                    account_id=cfg.account_id,
                )
                res = deployer.deploy_directory(
                    project_name=cfg.project_name,
                    dist_dir=dist_dir,
                    on_progress=lambda pct, msg: self._cf_async_progress.emit(int(pct), str(msg)),
                    hash_cache_path=dist_dir.parent / ".geosync_cf_hashes.json",
                )
                acc = deployer.account_id or ""
                self._cf_async_done.emit(True, (res, acc), "")
            except Exception as exc:
                self._cf_async_done.emit(False, None, str(exc))

        if async_upload:
            threading.Thread(target=_worker, name="GeoSyncCloudflareDeploy", daemon=True).start()
        else:
            _worker()

    def _on_cf_async_progress(self, pct: int, msg: str) -> None:
        self.cf_progress.setValue(pct)
        self._set_cf_status("neutral", tr("Envoi..."), msg)

    def _on_cf_async_done(self, ok: bool, payload: object, err_msg: str) -> None:
        self._is_deploying_cf = False
        self.cf_deploy_btn.setEnabled(True)
        if ok and payload:
            res, acc_id = payload
            if acc_id and not self.cf_account_edit.text().strip():
                self.cf_account_edit.setText(acc_id)
                cfg = self._save_cf_settings()
                cfg.account_id = acc_id
                qgis_adapter.save_cloudflare_settings(cfg)
            self.cf_progress.setValue(100)
            self._last_synced_fingerprint = self._compute_webgis_fingerprint()
            self._set_shared_url(res.production_url)
            hhmm = time.strftime("%H:%M:%S")
            self._set_cf_status(
                "ok",
                tr("En ligne"),
                tr(
                    "En ligne ({hhmm}) • {tot} fichiers ({up} modifiés • {s}s)",
                    hhmm=hhmm,
                    tot=res.files_total,
                    up=res.files_uploaded,
                    s=res.elapsed_s,
                ),
            )
        else:
            self._set_cf_status("error", tr("Erreur"), tr("Erreur : {exc}", exc=err_msg))

        if self._cf_pending_redeploy and self.cf_auto_sync_chk.isChecked():
            self._cf_pending_redeploy = False
            self._cf_auto_timer.start()

    def export_local_bundle(self) -> None:
        default_slug = sanitize_project_name(self.title_edit.text().strip() or "webgis")
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            tr("Enregistrer le site WebGIS en archive ZIP"),
            f"{default_slug}_webgis.zip",
            tr("Archive ZIP (*.zip)"),
        )
        if not chosen:
            return
        zip_path = Path(chosen)
        if zip_path.suffix.lower() != ".zip":
            zip_path = zip_path.with_suffix(".zip")

        self.export_local_btn.setEnabled(False)
        self.cf_progress.setVisible(True)
        self.cf_progress.setValue(4)
        self._set_cf_status("neutral", tr("Export ZIP..."), tr("Préparation des couches & styles..."))
        QApplication.processEvents()

        def _on_zip_progress(pct: int, msg: str) -> None:
            self.cf_progress.setValue(max(0, min(100, int(pct))))
            self._set_cf_status("neutral", tr("Export ZIP..."), msg)
            QApplication.processEvents()

        try:
            with tempfile.TemporaryDirectory() as tmp_dir:
                built_dir = Path(
                    self.build_standalone_bundle(
                        tmp_dir,
                        embed_offline_js=True,
                        on_progress=_on_zip_progress,
                    )
                )
                zip_path.parent.mkdir(parents=True, exist_ok=True)
                files = sorted(p for p in built_dir.rglob("*") if p.is_file())
                total_files = max(1, len(files))
                with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for idx, file_path in enumerate(files):
                        zf.write(file_path, file_path.relative_to(built_dir).as_posix())
                        pct = int(76 + ((idx + 1) / total_files) * 22)
                        _on_zip_progress(
                            pct,
                            tr("Compression ZIP ({done}/{tot})...", done=idx + 1, tot=total_files),
                        )
            self.cf_progress.setValue(100)
            self._set_cf_status("ok", tr("ZIP prêt"), tr("Archive créée : {name}", name=zip_path.name))
            self._local_export_uri = zip_path.parent.as_uri()
            self._local_export_dir = str(zip_path)
            self._refresh_share_card()
        except Exception as exc:
            self.cf_progress.setValue(0)
            self._set_cf_status("error", tr("Erreur"), tr("Erreur export : {exc}", exc=exc))
        finally:
            self.export_local_btn.setEnabled(True)

    def toggle_local_server(self) -> None:
        if self._server is not None and self._server.is_running:
            self._stop_local_server()
            return

        self.lan_toggle_btn.setEnabled(False)
        self.lan_progress.setVisible(True)
        self.lan_progress.setValue(5)
        self._set_lan_status("neutral", tr("Préparation..."), tr("Préparation des couches & styles..."))
        QApplication.processEvents()

        def _on_lan_progress(pct: int, msg: str) -> None:
            self.lan_progress.setValue(max(0, min(100, int(pct))))
            self._set_lan_status("neutral", tr("Préparation..."), msg)
            QApplication.processEvents()

        try:
            gs_cfg = self.connection_tab.get_geoserver_config()
            ws = (gs_cfg.workspace or "").strip()
            base_dist = Path(qgis_adapter.get_webgis_build_dir())
            wanted_mode = str(self.lan_source_combo.currentData() or "standalone")
            fallback_note = ""

            use_geoserver = False
            if wanted_mode == "geoserver" and gs_cfg.normalized_url() and ws:
                _on_lan_progress(12, tr("Vérification de GeoServer..."))
                try:
                    with GeoServerClient(gs_cfg) as client:
                        client.test_connection()
                        published = set(client.list_layers(ws))
                    selected = self.layers_tab.get_selected_layers() or self.layers_tab.get_layers()
                    sel_pubs = {sanitize_identifier(lyr.published_name or lyr.name) for lyr in selected}
                    if published & sel_pubs:
                        use_geoserver = True
                except Exception as exc:
                    _logger.debug("GeoServer unavailable for local HTTP preview, falling back to native QGIS: %s", exc)
                if not use_geoserver:
                    fallback_note = tr("GeoServer indisponible ou couches non publiées — mode QGIS natif activé")

            if use_geoserver:
                _on_lan_progress(35, tr("Synchronisation des styles SLD..."))
                try:
                    self._sync_geoserver_styles_fast([])
                except Exception as exc:
                    _logger.debug("Initial SLD sync before local GeoServer preview note: %s", exc)
                _on_lan_progress(65, tr("Génération de la carte GeoServer..."))
                dist_dir = base_dist / "geoserver_live"
                self.build_geoserver_bundle(dist_dir)
                self._server_mode = "geoserver"
            else:
                dist_dir = base_dist / "local_preview"
                self.build_standalone_bundle(
                    dist_dir,
                    embed_offline_js=False,
                    enable_live_reload=True,
                    on_progress=_on_lan_progress,
                )
                self._server_mode = "standalone"
                gs_cfg = None
            port = int(self.port_edit.text().strip() or "8765")
            _on_lan_progress(88, tr("Démarrage du serveur local HTTP..."))

            self._server = WebGISServer(
                dist_dir=dist_dir,
                port=port,
                geoserver_config=gs_cfg,
            )
            lan_url = self._server.start()
            self._local_sync_version = 1
            self._last_synced_fingerprint = self._compute_webgis_fingerprint()
            self._webgis_watcher.set_enabled(True)
            self._lan_local_url = self._server.local_url
            self._lan_wifi_url = lan_url
            self._tunnel_url = ""
            self._refresh_share_card()
            self.lan_toggle_btn.setText(tr("Arrêter l'aperçu"))
            self.lan_toggle_btn.setObjectName("DangerBtn")
            self.lan_toggle_btn.setIcon(load_svg_icon("stop-red.svg"))
            self.lan_toggle_btn.style().unpolish(self.lan_toggle_btn)
            self.lan_toggle_btn.style().polish(self.lan_toggle_btn)
            self.lan_progress.setValue(100)
            self._set_lan_status("ok", tr("En direct • :{port}", port=self._server.port), fallback_note)
            self.live_sync_lbl.setText(tr("Synchro en direct active"))
            self.live_sync_lbl.setStyleSheet("color: #059669; font-size: 11px; font-weight: 600;")
        except Exception as exc:
            self.lan_progress.setValue(0)
            self._set_lan_status("error", tr("Erreur"), tr("Erreur : {exc}", exc=exc))
        finally:
            self.lan_toggle_btn.setEnabled(True)

    def _stop_local_server(self) -> None:
        self._tunnel.stop()
        if self._server is not None:
            self._server.stop()
            self._server = None
        self._server_mode = ""
        self._lan_local_url = ""
        self._lan_wifi_url = ""
        self._tunnel_url = ""
        self._refresh_share_card()
        self.lan_progress.setValue(0)
        self.lan_progress.setVisible(False)
        self.lan_toggle_btn.setText(tr("Démarrer l'aperçu"))
        self.lan_toggle_btn.setObjectName("PrimaryBtn")
        self.lan_toggle_btn.setIcon(load_svg_icon("play-white.svg"))
        self.lan_toggle_btn.style().unpolish(self.lan_toggle_btn)
        self.lan_toggle_btn.style().polish(self.lan_toggle_btn)
        self._set_lan_status("neutral", tr("Arrêté"))
        self.live_sync_lbl.setText(tr("Synchro auto prête"))
        self.live_sync_lbl.setStyleSheet("color: #64748B; font-size: 11px; font-weight: 600;")

    def rebuild_running_local_server(
        self,
        updated_layers: list[str] | None = None,
        reload_required: bool = True,
        dirty_data_layer_ids: set[str] | None = None,
    ) -> int:
        """Rebuild the served local WebGIS bundle from current QGIS state and notify open browsers."""
        if self._server is None or not self._server.is_running or self._is_rebuilding_local:
            return 0
        self._is_rebuilding_local = True
        try:
            dist_dir = self._server.dist_dir
            if self._server_mode == "geoserver":
                self.build_geoserver_bundle(dist_dir)
                self._server.update_geoserver_config(self.connection_tab.get_geoserver_config())
            else:
                self.build_standalone_bundle(
                    dist_dir,
                    embed_offline_js=False,
                    enable_live_reload=True,
                    dirty_data_layer_ids=dirty_data_layer_ids,
                )
            self._local_sync_version += 1
            self._last_synced_fingerprint = self._compute_webgis_fingerprint()
            notified = self._server.broadcast_sync(
                self._local_sync_version,
                list(updated_layers or []),
                reload_required=reload_required,
            )
            self.live_sync_lbl.setText(
                tr("Synchronisé • v{ver} ({count})", ver=self._local_sync_version, count=notified)
            )
            self.live_sync_lbl.setStyleSheet("color: #059669; font-size: 11px; font-weight: 600;")
            return notified
        except Exception as exc:
            self._set_lan_status("warning", tr("Attention"), tr("Actualisation locale : {exc}", exc=exc))
            return 0
        finally:
            self._is_rebuilding_local = False

    def _sync_geoserver_styles_fast(self, dirty_ids: list[str]) -> int:
        """Push updated QGIS SLD styles directly to GeoServer for active layers without full republish."""
        gs_cfg = self.connection_tab.get_geoserver_config()
        ws = (gs_cfg.workspace or "").strip()
        if not gs_cfg.normalized_url() or not ws or self.publish_tab._is_syncing:
            return 0

        candidate_layers = self.layers_tab.get_selected_layers() or self.layers_tab.get_layers()
        selected = [lyr for lyr in candidate_layers if lyr.source_type != "raster"]
        dirty_set = set(dirty_ids or [])
        targets = [lyr for lyr in selected if not dirty_set or lyr.layer_id in dirty_set]
        if not targets:
            return 0

        svg_paths = qgis_adapter.get_qgis_svg_paths()
        updated = 0
        with GeoServerClient(gs_cfg) as client:
            manager = SyncManager(
                gs_client=client,
                style_engine=self.publish_tab.style_engine,
            )
            for lyr in targets:
                pub = sanitize_identifier(lyr.published_name or lyr.name)
                try:
                    sld_xml, sld_ver = qgis_adapter.export_layer_sld(lyr.layer_id)
                    if not sld_xml:
                        continue
                    prep = self.publish_tab.style_engine.prepare_sld(
                        raw_sld_xml=sld_xml,
                        published_name=pub,
                        sld_version=sld_ver,
                        layer_opacity=qgis_adapter.get_layer_opacity(lyr.layer_id),
                        svg_search_paths=svg_paths,
                    )
                    manager._upload_prepared_style(ws, pub, prep)
                    client.truncate_gwc_layer(ws, pub)
                    self.publish_tab._last_style_hashes[pub] = prep.style_hash
                    updated += 1
                except Exception as exc:
                    _logger.debug("Skipping fast SLD sync for layer %s: %s", lyr.name, exc)
                    continue
        return updated

    def _on_qgis_project_changed(self, dirty_ids: list, structure_changed: bool) -> None:
        """Synchronize running local WebGIS and Cloudflare status when QGIS project changes."""
        data_dirty_ids = set(getattr(self._webgis_watcher, "last_data_dirty_ids", set()) or set())
        if structure_changed:
            try:
                self.layers_tab.refresh_layers()
            except Exception as exc:
                _logger.debug("Unable to refresh layers on structure change: %s", exc)
        else:
            new_fp = self._compute_webgis_fingerprint()
            if (
                not data_dirty_ids
                and self._last_synced_fingerprint
                and new_fp == self._last_synced_fingerprint
            ):
                return

        if self._server is not None and self._server.is_running and not self._is_rebuilding_local:
            need_reload = True
            if self._server_mode == "geoserver":
                updated_count = 0
                try:
                    updated_count = int(
                        self._sync_geoserver_styles_fast([str(i) for i in (dirty_ids or [])]) or 0
                    )
                except Exception:
                    updated_count = 0
                # In-place style updates refresh WMS image sources cleanly without losing pan/zoom
                if not structure_changed and dirty_ids and updated_count > 0:
                    need_reload = False
            self.rebuild_running_local_server(
                updated_layers=[str(i) for i in (dirty_ids or [])],
                reload_required=need_reload,
                dirty_data_layer_ids=data_dirty_ids,
            )

        if self._cf_share_url:
            if data_dirty_ids:
                self._pending_cf_data_dirty_ids.update(data_dirty_ids)
            if self._is_deploying_cf:
                if self.cf_auto_sync_chk.isChecked():
                    self._cf_pending_redeploy = True
                return
            if self.cf_auto_sync_chk.isChecked() and self.cf_token_edit.text().strip():
                self._cf_auto_timer.start()
                self._set_cf_status(
                    "neutral",
                    tr("Sync..."),
                    tr("Changements QGIS détectés — mise à jour Cloudflare imminente..."),
                )
            else:
                self._set_cf_status(
                    "warning",
                    tr("Modifié"),
                    tr(
                        "Changements QGIS détectés — cliquez sur « Publier / Actualiser 24h/24 » "
                        "pour actualiser le lien en ligne."
                    ),
                )

    def _on_cf_auto_deploy_timeout(self) -> None:
        if (
            self.cf_auto_sync_chk.isChecked()
            and self.cf_token_edit.text().strip()
            and not self._is_deploying_cf
        ):
            self.deploy_cloudflare_now(dirty_data_layer_ids=set(self._pending_cf_data_dirty_ids))

    def start_quick_tunnel(self) -> None:
        if not CloudflaredTunnel.is_available():
            self._set_lan_status(
                "warning",
                tr("Attention"),
                tr("cloudflared non installé — utilisez le mode en ligne 24h/24"),
            )
            return
        if self._server is None or not self._server.is_running:
            self.toggle_local_server()
            if self._server is None or not self._server.is_running:
                return
        self._set_lan_status("neutral", tr("Démarrage tunnel HTTPS..."))
        QApplication.processEvents()
        try:
            pub_url = self._tunnel.start(self._server.local_url, timeout_s=15.0)
            if pub_url:
                self._tunnel_url = pub_url
                self._refresh_share_card()
                self._set_lan_status("ok", tr("Tunnel HTTPS actif"))
            else:
                self._set_lan_status("warning", tr("Attention"), tr("URL tunnel non reçue à temps"))
        except Exception as exc:
            self._set_lan_status("error", tr("Erreur"), tr("Tunnel : {exc}", exc=exc))

    def notify_live_sync(self, sync_version: int, updated_layers: list) -> None:
        """Rebuild local config & push live-sync SSE notifications to any running preview browsers."""
        if self._server is not None and self._server.is_running:
            if not self._is_rebuilding_local:
                self._local_sync_version = max(self._local_sync_version, int(sync_version) - 1)
                self.rebuild_running_local_server(
                    updated_layers=list(updated_layers),
                    reload_required=False,
                )
            else:
                self._server.update_geoserver_config(self.connection_tab.get_geoserver_config())
                notified = self._server.broadcast_sync(sync_version, list(updated_layers))
                self.live_sync_lbl.setText(
                    tr("Synchronisé • v{ver} ({count})", ver=sync_version, count=notified)
                )
                self.live_sync_lbl.setStyleSheet("color: #059669; font-size: 11px; font-weight: 600;")

    def primary_action(self) -> None:
        """Invoked by the Dock sticky footer button on Step 4."""
        if self._mode == "standalone":
            self.deploy_cloudflare_now()
        else:
            self.toggle_local_server()

    def update_from_report(self, report: ProjectPublishReport) -> None:
        if self._server is not None and self._server.is_running and self._server_mode == "geoserver":
            self.rebuild_running_local_server(reload_required=True)
        safe_ws = safe_html(report.workspace)
        safe_caps = safe_html(report.wms_capabilities_url)
        lines = [
            tr("<b>Workspace :</b> {ws}", ws=safe_ws),
            tr("<b>WMS GetCapabilities :</b> <a href='{url}'>Ouvrir XML Capabilities</a>", url=safe_caps),
        ]
        if report.layer_group_name and report.layer_group_preview_url:
            safe_grp = safe_html(report.layer_group_name)
            safe_grp_url = safe_html(report.layer_group_preview_url)
            lines.append(
                tr(
                    "<b>Layer Group ({grp}) :</b> <a href='{url}'>Ouvrir la carte complète</a>",
                    grp=safe_grp,
                    url=safe_grp_url,
                )
            )
        for res in report.results:
            if res.wms_preview_url:
                safe_name = safe_html(res.published_name)
                safe_url = safe_html(res.wms_preview_url)
                lines.append(
                    tr(
                        "• <b>{name}</b> — <a href='{url}'>Aperçu OpenLayers</a>",
                        name=safe_name,
                        url=safe_url,
                    )
                )
        self.wms_links_lbl.setText("<br/>".join(lines))
        self._toggle_wms_links(True)

    def shutdown(self) -> None:
        """Stop QGIS watcher, background HTTP server and tunnel cleanly on plugin unload."""
        self._webgis_watcher.stop()
        self._cf_auto_timer.stop()
        self._stop_local_server()
