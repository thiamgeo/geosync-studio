"""Desktop GIS Pro stylesheet, Qt5/Qt6 enum helpers, and clean UI widgets."""

from __future__ import annotations

import html
import logging
from pathlib import Path
import sys

_logger = logging.getLogger(__name__)

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QFont, QIcon

try:
    from qgis.PyQt.QtGui import QAction
except ImportError:  # PyQt5
    from qgis.PyQt.QtWidgets import QAction

from ..i18n import tr
from qgis.PyQt.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)


def _qt_enum(cls, group_name: str, member_name: str):
    """Resolve an enum member compatibly across PyQt5 (flat) and PyQt6 (scoped)."""
    group = getattr(cls, group_name, None)
    if group is not None and hasattr(group, member_name):
        return getattr(group, member_name)
    return getattr(cls, member_name)


def safe_html(text: str) -> str:
    """Escape HTML special characters without turning apostrophes into &#x27;."""
    return html.escape(str(text or ""), quote=False)


_RESOURCES_DIR = Path(__file__).resolve().parents[1] / "resources"


def load_svg_icon(filename: str) -> QIcon:
    """Load an SVG icon from resources/ safely."""
    path = _RESOURCES_DIR / filename
    return QIcon(str(path)) if path.is_file() else QIcon()


# Qt5 / Qt6 compatibility constants
QT_CHECKED = _qt_enum(Qt, "CheckState", "Checked")
QT_UNCHECKED = _qt_enum(Qt, "CheckState", "Unchecked")
QT_ITEM_IS_USER_CHECKABLE = _qt_enum(Qt, "ItemFlag", "ItemIsUserCheckable")
QT_ITEM_IS_EDITABLE = _qt_enum(Qt, "ItemFlag", "ItemIsEditable")
QT_ITEM_IS_ENABLED = _qt_enum(Qt, "ItemFlag", "ItemIsEnabled")
QT_RIGHT_DOCK = _qt_enum(Qt, "DockWidgetArea", "RightDockWidgetArea")
QT_USER_ROLE = _qt_enum(Qt, "ItemDataRole", "UserRole")
QT_POINTING_HAND = _qt_enum(Qt, "CursorShape", "PointingHandCursor")
QT_RICH_TEXT = _qt_enum(Qt, "TextFormat", "RichText")
QT_PLAIN_TEXT = _qt_enum(Qt, "TextFormat", "PlainText")
QT_SCROLLBAR_ALWAYS_OFF = _qt_enum(Qt, "ScrollBarPolicy", "ScrollBarAlwaysOff")
QT_ELIDE_RIGHT = _qt_enum(Qt, "TextElideMode", "ElideRight")
QT_NO_FOCUS = _qt_enum(Qt, "FocusPolicy", "NoFocus")
QT_ALIGN_LEFT = _qt_enum(Qt, "AlignmentFlag", "AlignLeft")
QT_ALIGN_TOP = _qt_enum(Qt, "AlignmentFlag", "AlignTop")
QT_ALIGN_VCENTER = _qt_enum(Qt, "AlignmentFlag", "AlignVCenter")
QT_ALIGN_CENTER = _qt_enum(Qt, "AlignmentFlag", "AlignCenter")
QT_TEXT_SELECTABLE = _qt_enum(Qt, "TextInteractionFlag", "TextSelectableByMouse")

QT_NO_FRAME = _qt_enum(QFrame, "Shape", "NoFrame")
QT_PASSWORD_ECHO = _qt_enum(QLineEdit, "EchoMode", "Password")
QT_NORMAL_ECHO = _qt_enum(QLineEdit, "EchoMode", "Normal")
QT_TRAILING_POS = _qt_enum(QLineEdit, "ActionPosition", "TrailingPosition")
QT_LEADING_POS = _qt_enum(QLineEdit, "ActionPosition", "LeadingPosition")
QT_NO_INSERT = _qt_enum(QComboBox, "InsertPolicy", "NoInsert")
QT_SELECT_ROWS = _qt_enum(QAbstractItemView, "SelectionBehavior", "SelectRows")
QT_POLICY_EXPANDING = _qt_enum(QSizePolicy, "Policy", "Expanding")
QT_POLICY_MINIMUM = _qt_enum(QSizePolicy, "Policy", "Minimum")
QT_POLICY_PREFERRED = _qt_enum(QSizePolicy, "Policy", "Preferred")
QT_HEADER_STRETCH = _qt_enum(QHeaderView, "ResizeMode", "Stretch")
QT_HEADER_RESIZE_TO_CONTENTS = _qt_enum(QHeaderView, "ResizeMode", "ResizeToContents")
QT_HEADER_FIXED = _qt_enum(QHeaderView, "ResizeMode", "Fixed")


UI_FONT_FAMILY = '"Segoe UI", "Helvetica Neue", "Noto Sans", sans-serif'


def apply_crisp_ui_font(widget: QWidget) -> None:
    """Apply ClearType-hinted native UI font to a widget hierarchy (Qt5/Qt6 safe)."""
    font = QFont("Segoe UI" if sys.platform == "win32" else "")
    font.setPixelSize(13)
    try:
        font.setStyleStrategy(_qt_enum(QFont, "StyleStrategy", "PreferAntialias"))
    except Exception as exc:
        _logger.debug("Font StyleStrategy fallback: %s", exc)
    try:
        font.setHintingPreference(_qt_enum(QFont, "HintingPreference", "PreferFullHinting"))
    except Exception as exc:
        _logger.debug("Font HintingPreference fallback: %s", exc)
    widget.setFont(font)


def build_dock_stylesheet() -> str:
    """Build QSS with resolved local SVG path for QComboBox dropdown chevrons."""
    chevron_path = (_RESOURCES_DIR / "chevron-down.svg").as_posix()
    return f"""
QWidget#GeoSyncRoot {{
    background-color: #F4F5F7;
    color: #18202C;
    font-family: {UI_FONT_FAMILY};
    font-size: 13px;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QWidget#ScrollContent {{
    background-color: #F4F5F7;
}}
QFrame#BrandAccentBar {{
    background-color: #1D4ED8;
    min-height: 2px;
    max-height: 2px;
}}
QFrame#DockHeader {{
    background-color: #FFFFFF;
    border-bottom: 1px solid #D1D5DB;
}}
QLabel#VersionPill {{
    background-color: #EFF6FF;
    color: #1E40AF;
    border: 1px solid #BFDBFE;
    border-radius: 3px;
    padding: 1px 6px;
    font-family: {UI_FONT_FAMILY};
    font-size: 11px;
    font-weight: 700;
}}
QFrame#StepperBar {{
    background-color: #FFFFFF;
    border: none;
    border-bottom: 1px solid #D1D5DB;
    border-radius: 0px;
}}
QPushButton, QPushButton:focus, QPushButton:pressed {{
    outline: none;
}}
QPushButton#StepBtn {{
    background-color: transparent;
    color: #4B5563;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0px;
    padding: 7px 6px;
    font-family: {UI_FONT_FAMILY};
    font-size: 12.5px;
    font-weight: 600;
}}
QPushButton#StepBtn:hover {{
    color: #111827;
    background-color: #F8FAFC;
}}
QPushButton#StepBtn[done="true"] {{
    color: #166534;
}}
QPushButton#StepBtn[active="true"] {{
    background-color: #FFFFFF;
    color: #1E40AF;
    border: none;
    border-bottom: 2.5px solid #1D4ED8;
    font-weight: 700;
}}
QFrame#ModeSegment {{
    background-color: #EAECEF;
    border: 1px solid #D1D5DB;
    border-radius: 4px;
}}
QPushButton#SegmentBtn {{
    background-color: transparent;
    color: #4B5563;
    border: 1px solid transparent;
    border-radius: 3px;
    padding: 6px 8px;
    font-family: {UI_FONT_FAMILY};
    font-size: 12.5px;
    font-weight: 600;
}}
QPushButton#SegmentBtn:hover {{
    color: #111827;
}}
QPushButton#SegmentBtn[active="true"] {{
    background-color: #FFFFFF;
    color: #1E40AF;
    border: 1px solid #CBD5E1;
    font-weight: 700;
}}
QFrame#Card {{
    background-color: #FFFFFF;
    border: 1px solid #D1D5DB;
    border-radius: 5px;
}}
QFrame#GuideBox {{
    background-color: #F8F9FB;
    border: 1px solid #D8DEE6;
    border-left: 2px solid #64748B;
    border-radius: 4px;
}}
QFrame#SubtleGuideBox {{
    background-color: #F8F9FB;
    border: 1px solid #E2E8F0;
    border-radius: 4px;
}}
QLabel#EmptyState {{
    color: #4B5563;
    background-color: #F8F9FB;
    border: 1px dashed #CBD5E1;
    border-radius: 4px;
    padding: 14px 12px;
    font-family: {UI_FONT_FAMILY};
    font-size: 12.5px;
}}
QFrame#DockFooter {{
    background-color: #FFFFFF;
    border-top: 1px solid #D1D5DB;
}}
QLabel#CardTitle {{
    color: #18202C;
    font-family: {UI_FONT_FAMILY};
    font-size: 14.5px;
    font-weight: 700;
}}
QLabel#FieldLabel {{
    color: #334155;
    font-family: {UI_FONT_FAMILY};
    font-size: 12.5px;
    font-weight: 600;
}}
QLabel#MutedText {{
    color: #4B5563;
    font-family: {UI_FONT_FAMILY};
    font-size: 12px;
}}
QLineEdit, QComboBox {{
    background-color: #FFFFFF;
    color: #18202C;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    padding: 5px 9px;
    min-height: 26px;
    font-family: {UI_FONT_FAMILY};
    font-size: 13px;
}}
QComboBox {{
    padding-right: 28px;
}}
QLineEdit:focus, QComboBox:focus {{
    border: 1.5px solid #1D4ED8;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 26px;
    border-left: 1px solid #E2E8F0;
    border-top-right-radius: 4px;
    border-bottom-right-radius: 4px;
    background-color: #F8F9FB;
}}
QComboBox::drop-down:hover {{
    background-color: #EFF6FF;
}}
QComboBox::down-arrow {{
    image: url("{chevron_path}");
    width: 12px;
    height: 12px;
}}
QComboBox QAbstractItemView {{
    background-color: #FFFFFF;
    color: #18202C;
    border: 1px solid #CBD5E1;
    selection-background-color: #EFF6FF;
    selection-color: #1E40AF;
    outline: 0;
    padding: 4px;
    font-family: {UI_FONT_FAMILY};
    font-size: 13px;
}}
QPushButton#PrimaryBtn {{
    background-color: #1E40AF;
    color: #FFFFFF;
    font-family: {UI_FONT_FAMILY};
    font-weight: 600;
    font-size: 13px;
    border: 1px solid #1E3A8A;
    border-radius: 4px;
    padding: 7px 14px;
    min-height: 28px;
}}
QPushButton#PrimaryBtn:hover {{
    background-color: #1D4ED8;
}}
QPushButton#PrimaryBtn:pressed {{
    background-color: #1E3A8A;
}}
QPushButton#PrimaryBtn:disabled {{
    background-color: #94A3B8;
    border-color: #94A3B8;
}}
QPushButton#SecondaryBtn {{
    background-color: #FFFFFF;
    color: #18202C;
    font-family: {UI_FONT_FAMILY};
    font-weight: 600;
    font-size: 13px;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    padding: 6px 12px;
    min-height: 28px;
}}
QPushButton#SecondaryBtn:hover {{
    background-color: #F8F9FB;
    border-color: #94A3B8;
}}
QPushButton#DangerBtn {{
    background-color: #FEF2F2;
    color: #B91C1C;
    font-family: {UI_FONT_FAMILY};
    font-weight: 600;
    font-size: 13px;
    border: 1px solid #FCA5A5;
    border-radius: 4px;
    padding: 7px 14px;
    min-height: 28px;
}}
QPushButton#DangerBtn:hover {{
    background-color: #FEE2E2;
    border-color: #F87171;
}}
QPushButton#DangerBtn:pressed {{
    background-color: #FECACA;
}}
QPushButton#GhostBtn {{
    background-color: transparent;
    color: #1D4ED8;
    font-family: {UI_FONT_FAMILY};
    font-weight: 600;
    border: none;
    padding: 4px 7px;
    font-size: 12.5px;
}}
QPushButton#GhostBtn:hover {{
    background-color: #EFF6FF;
    border-radius: 4px;
}}
QPushButton#CompactBtn {{
    background-color: #FFFFFF;
    color: #334155;
    font-family: {UI_FONT_FAMILY};
    font-weight: 600;
    border: 1px solid #CBD5E1;
    border-radius: 4px;
    padding: 4px 10px;
    min-height: 24px;
    font-size: 12px;
}}
QPushButton#CompactBtn:hover {{
    background-color: #F1F5F9;
    border-color: #94A3B8;
}}
QCheckBox {{
    color: #18202C;
    font-family: {UI_FONT_FAMILY};
    font-size: 13px;
    spacing: 6px;
}}
QTableWidget {{
    background-color: #FFFFFF;
    alternate-background-color: #F8F9FB;
    border: 1px solid #D1D5DB;
    border-radius: 4px;
    gridline-color: #E5E7EB;
    selection-background-color: #EFF6FF;
    selection-color: #18202C;
    font-family: {UI_FONT_FAMILY};
    font-size: 12.5px;
}}
QTableWidget::item {{
    padding: 4px 6px;
    font-family: {UI_FONT_FAMILY};
    font-size: 12.5px;
}}
QHeaderView::section {{
    background-color: #F8F9FB;
    color: #334155;
    font-family: {UI_FONT_FAMILY};
    font-size: 12px;
    font-weight: 700;
    border: none;
    border-bottom: 1px solid #D1D5DB;
    padding: 6px 6px;
}}
QProgressBar {{
    background-color: #E5E7EB;
    color: #FFFFFF;
    border: 1px solid #D1D5DB;
    border-radius: 4px;
    text-align: center;
    font-family: {UI_FONT_FAMILY};
    font-size: 11.5px;
    font-weight: 700;
    min-height: 16px;
}}
QProgressBar::chunk {{
    background-color: #1D4ED8;
    border-radius: 3px;
}}
QTextEdit {{
    background-color: #F8F9FB;
    color: #18202C;
    border: 1px solid #D1D5DB;
    border-radius: 4px;
    font-family: "Cascadia Mono", Consolas, "Courier New", monospace;
    font-size: 12px;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 2px 0;
}}
QScrollBar::handle:vertical {{
    background: #CBD5E1;
    border-radius: 3px;
    min-height: 24px;
}}
QScrollBar::handle:vertical:hover {{
    background: #94A3B8;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""


DOCK_STYLESHEET = build_dock_stylesheet()


class FieldLabel(QLabel):
    """Crisp small semibold field caption."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("FieldLabel")
        self.setTextFormat(QT_PLAIN_TEXT)


class CardFrame(QFrame):
    """Flat crisp white card container with flexible header and body layouts."""

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(12, 10, 12, 12)
        self._root.setSpacing(8)

        self.header_layout = QHBoxLayout()
        self.header_layout.setContentsMargins(0, 0, 0, 0)
        self.header_layout.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(1)

        self.title_lbl = QLabel(title)
        self.title_lbl.setObjectName("CardTitle")
        self.title_lbl.setTextFormat(QT_PLAIN_TEXT)
        title_col.addWidget(self.title_lbl)

        self.subtitle_lbl = QLabel(subtitle)
        self.subtitle_lbl.setObjectName("MutedText")
        self.subtitle_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.subtitle_lbl.setWordWrap(True)
        self.subtitle_lbl.setVisible(bool(subtitle))
        title_col.addWidget(self.subtitle_lbl)

        self.header_layout.addLayout(title_col, 1)
        self._root.addLayout(self.header_layout)

        self.body_layout = QVBoxLayout()
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(8)
        self._root.addLayout(self.body_layout)


class StatusBadge(QFrame):
    """Crisp semantic status indicator (compact header pill or wrapped alert banner)."""

    _PALETTES = {
        "neutral": ("#64748B", "#334155", "#F8FAFC", "#CBD5E1", "status-neutral.svg"),
        "ok": ("#059669", "#065F46", "#ECFDF5", "#A7F3D0", "status-ok.svg"),
        "warning": ("#D97706", "#92400E", "#FFFBEB", "#FDE68A", "status-warning.svg"),
        "error": ("#DC2626", "#991B1B", "#FEF2F2", "#FECACA", "status-error.svg"),
    }

    def __init__(
        self,
        text: str = "",
        state: str = "neutral",
        compact: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._compact = bool(compact)
        if not text:
            text = tr("Non testé")
        self.setMinimumWidth(0)
        if self._compact:
            self.setMaximumWidth(195)
            self.setSizePolicy(QT_POLICY_MINIMUM, QT_POLICY_MINIMUM)
        else:
            self.setSizePolicy(QT_POLICY_EXPANDING, QT_POLICY_MINIMUM)

        layout = QHBoxLayout(self)
        if self._compact:
            layout.setContentsMargins(7, 3, 9, 3)
            layout.setSpacing(6)
        else:
            layout.setContentsMargins(10, 7, 10, 7)
            layout.setSpacing(8)

        self._dot = QLabel()
        self._dot.setTextFormat(QT_PLAIN_TEXT)
        self._dot.setFixedSize(14 if self._compact else 16, 14 if self._compact else 16)
        layout.addWidget(self._dot, 0, QT_ALIGN_VCENTER if self._compact else QT_ALIGN_TOP)

        self._lbl = QLabel(text)
        self._lbl.setMinimumWidth(0)
        self._lbl.setTextFormat(QT_PLAIN_TEXT)
        self._lbl.setWordWrap(not self._compact)
        if not self._compact:
            self._lbl.setSizePolicy(QT_POLICY_EXPANDING, QT_POLICY_PREFERRED)
            self._lbl.setTextInteractionFlags(QT_TEXT_SELECTABLE)
        layout.addWidget(self._lbl, 1)

        self.set_state(state, text)

    def text(self) -> str:
        return self._lbl.text()

    def set_state(self, state: str, text: str) -> None:
        accent, fg, bg, border, icon_file = self._PALETTES.get(state, self._PALETTES["neutral"])
        full_text = str(text or "")
        display_text = full_text
        if self._compact and len(full_text) > 26:
            display_text = full_text[:23].rstrip() + "..."
        self._lbl.setText(display_text)
        self.setToolTip(full_text)

        icon_size = 13 if self._compact else 15
        pix = load_svg_icon(icon_file).pixmap(icon_size, icon_size)
        if not pix.isNull():
            self._dot.setPixmap(pix)
        else:
            self._dot.setText("●")

        if self._compact:
            self.setStyleSheet(
                f"QFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: 4px; }}"
            )
            self._dot.setStyleSheet("border: none; background: transparent;")
            self._lbl.setStyleSheet(
                f"color: {fg}; font-family: {UI_FONT_FAMILY}; font-size: 12px; font-weight: 700; border: none; background: transparent;"
            )
        else:
            self.setStyleSheet(
                f"QFrame {{ background-color: {bg}; border: 1px solid {border}; border-radius: 4px; }}"
            )
            self._dot.setStyleSheet("border: none; background: transparent; padding-top: 1px;")
            self._lbl.setStyleSheet(
                f"color: {fg}; font-family: {UI_FONT_FAMILY}; font-size: 12.5px; font-weight: 500; border: none; background: transparent;"
            )


class CollapsibleGuideBox(QFrame):
    """Neutral left-bordered collapsible guide box embedded in each step."""

    def __init__(
        self,
        title: str,
        body_html: str,
        collapsed: bool = False,
        subtle: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("SubtleGuideBox" if subtle else "GuideBox")
        self._collapsed = collapsed

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(4)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        self.title_lbl = QLabel(title)
        self.title_lbl.setTextFormat(QT_PLAIN_TEXT)
        self.title_lbl.setStyleSheet(
            f"color: #334155; font-family: {UI_FONT_FAMILY}; font-weight: 600; font-size: 12px;"
            if subtle
            else f"color: #18202C; font-family: {UI_FONT_FAMILY}; font-weight: 700; font-size: 13px;"
        )
        self.title_lbl.setWordWrap(True)
        header.addWidget(self.title_lbl, 1)

        self.toggle_btn = QPushButton()
        self.toggle_btn.setObjectName("GhostBtn")
        self.toggle_btn.setFocusPolicy(QT_NO_FOCUS)
        self.toggle_btn.setCursor(QT_POINTING_HAND)
        self.toggle_btn.clicked.connect(lambda _chk=False: self.toggle())
        header.addWidget(self.toggle_btn, 0)
        layout.addLayout(header)

        self.body_lbl = QLabel(body_html)
        self.body_lbl.setTextFormat(QT_RICH_TEXT)
        self.body_lbl.setStyleSheet(
            f"color: #475569; font-family: {UI_FONT_FAMILY}; font-size: 12.5px; line-height: 1.4;"
        )
        self.body_lbl.setWordWrap(True)
        self.body_lbl.setOpenExternalLinks(True)
        layout.addWidget(self.body_lbl)

        self._sync_ui()

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self._sync_ui()

    def toggle(self) -> None:
        self._collapsed = not self._collapsed
        self._sync_ui()

    def _sync_ui(self) -> None:
        self.body_lbl.setVisible(not self._collapsed)
        self.toggle_btn.setText(tr("Aide ▾") if self._collapsed else tr("Masquer ▴"))


def attach_password_toggle(line_edit: QLineEdit) -> QAction:
    """Attach an embedded trailing eye action to toggle password visibility inside a QLineEdit."""
    action = QAction(load_svg_icon("eye.svg"), tr("Afficher / masquer"), line_edit)
    action.setToolTip(tr("Afficher / masquer"))

    def _toggle() -> None:
        is_hidden = line_edit.echoMode() == QT_PASSWORD_ECHO
        line_edit.setEchoMode(QT_NORMAL_ECHO if is_hidden else QT_PASSWORD_ECHO)
        action.setIcon(load_svg_icon("eye-off.svg" if is_hidden else "eye.svg"))

    action.triggered.connect(lambda _chk=False: _toggle())
    line_edit.addAction(action, QT_TRAILING_POS)
    return action


def flash_button_feedback(btn: QPushButton, temp_text: str, duration_ms: int = 1600) -> None:
    """Temporarily show a check icon and confirmation label on a button, then restore it cleanly."""
    prev_timer = getattr(btn, "_geosync_flash_timer", None)
    if prev_timer is not None:
        try:
            prev_timer.stop()
            prev_timer.deleteLater()
        except RuntimeError:
            pass

    if not hasattr(btn, "_geosync_orig_text"):
        btn._geosync_orig_text = btn.text()
        btn._geosync_orig_icon = QIcon(btn.icon())

    btn.setText(temp_text)
    btn.setIcon(load_svg_icon("check.svg"))

    timer = QTimer(btn)
    timer.setSingleShot(True)

    def _restore() -> None:
        try:
            if hasattr(btn, "_geosync_orig_text"):
                btn.setText(btn._geosync_orig_text)
            if hasattr(btn, "_geosync_orig_icon"):
                btn.setIcon(btn._geosync_orig_icon)
            btn._geosync_flash_timer = None
        except RuntimeError:
            pass

    timer.timeout.connect(_restore)
    btn._geosync_flash_timer = timer
    timer.start(duration_ms)
