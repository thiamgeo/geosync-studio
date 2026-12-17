"""Integration tests for GeoSync Studio QGIS plugin & self-contained user ZIP."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
QGIS_PLUGINS_DIR = Path(
    os.path.join(
        os.environ.get("APPDATA", ""),
        "QGIS",
        "QGIS3",
        "profiles",
        "default",
        "python",
        "plugins",
    )
)


class _FakeIface:
    """Minimal QGIS QgisInterface stub backed by a real QMainWindow."""

    def __init__(self, main_window) -> None:
        self._main_window = main_window
        self._toolbars = []
        self._web_actions = []

    def mainWindow(self):
        return self._main_window

    def addDockWidget(self, area, dock):
        self._main_window.addDockWidget(area, dock)

    def removeDockWidget(self, dock):
        self._main_window.removeDockWidget(dock)

    def addToolBar(self, title: str):
        tb = self._main_window.addToolBar(title)
        self._toolbars.append(tb)
        return tb

    def addPluginToWebMenu(self, menu_name: str, action):
        self._web_actions.append((menu_name, action))

    def removePluginWebMenu(self, menu_name: str, action):
        self._web_actions = [
            item for item in self._web_actions if item != (menu_name, action)
        ]


class TestPluginIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from qgis.core import QgsApplication

        cls._owns_app = QgsApplication.instance() is None
        if cls._owns_app:
            cls._app = QgsApplication([], True)
            cls._app.initQgis()
        else:
            cls._app = QgsApplication.instance()

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, "_owns_app", False):
            cls._app.exitQgis()

    def test_load_from_qgis_plugins_folder_and_exercise_ui_and_exports(self) -> None:
        """Simulate QGIS loading geosync_studio from the actual user plugins folder."""
        if not (QGIS_PLUGINS_DIR / "geosync_studio" / "__init__.py").is_file():
            self.skipTest("Dev junction not present in QGIS plugins folder")

        # Temporarily strip REPO_ROOT from sys.path so we truly test __init__.py bootstrap
        orig_path = list(sys.path)
        repo_str = str(REPO_ROOT)
        sys.path = [p for p in sys.path if os.path.abspath(p) != os.path.abspath(repo_str)]
        if str(QGIS_PLUGINS_DIR) not in sys.path:
            sys.path.insert(0, str(QGIS_PLUGINS_DIR))
        import importlib
        importlib.invalidate_caches()

        # Remove previously imported modules if any
        for mod_name in list(sys.modules):
            if mod_name == "geosync_studio" or mod_name.startswith("geosync_studio."):
                del sys.modules[mod_name]
            if mod_name == "geosync_core" or mod_name.startswith("geosync_core."):
                del sys.modules[mod_name]

        try:
            from qgis.core import (
                QgsFeature,
                QgsGeometry,
                QgsLineSymbol,
                QgsPointXY,
                QgsProject,
                QgsVectorLayer,
            )
            from qgis.PyQt.QtGui import QColor
            from qgis.PyQt.QtWidgets import QMainWindow

            import geosync_studio

            main_win = QMainWindow()
            iface = _FakeIface(main_win)
            plugin = geosync_studio.classFactory(iface)
            plugin.initGui()
            main_win.show()

            self.assertIsNotNone(plugin.dock)
            dock = plugin.dock
            self.assertEqual(dock.tabs.count(), 4)

            # Guides toggle must work cleanly
            self.assertFalse(dock.connection_tab.guide_box.body_lbl.isHidden())
            dock._toggle_all_guides()
            self.assertTrue(dock.connection_tab.guide_box.body_lbl.isHidden())
            dock._toggle_all_guides()
            self.assertFalse(dock.connection_tab.guide_box.body_lbl.isHidden())

            # Add a memory vector layer with accents and spaces
            vl = QgsVectorLayer(
                "Point?crs=EPSG:4326&field=nom:string",
                "Zone Test Échantillon",
                "memory",
            )
            feat = QgsFeature(vl.fields())
            feat.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(-17.44, 14.69)))
            feat.setAttribute("nom", "Dakar")
            vl.dataProvider().addFeatures([feat])
            QgsProject.instance().addMapLayer(vl)

            try:
                dock.layers_tab.refresh_layers()
                layers = dock.layers_tab.get_layers()
                self.assertTrue(any(lyr.name == "Zone Test Échantillon" for lyr in layers))

                # 1-click toggle on layer name column (column 1) must flip selection cleanly
                row_idx = next(i for i, lyr in enumerate(layers) if lyr.name == "Zone Test Échantillon")
                initial_sel = layers[row_idx].selected
                dock.layers_tab._on_cell_clicked(row_idx, 1)
                self.assertEqual(dock.layers_tab.get_layers()[row_idx].selected, not initial_sel)
                dock.layers_tab._set_all_checked(True)
                self.assertTrue(dock.layers_tab.get_layers()[row_idx].selected)

                # Quick layer filter hides non-matching rows without dropping selection
                dock.layers_tab.filter_edit.setText("__nomatch_layer__")
                self.assertTrue(dock.layers_tab.table.isRowHidden(row_idx))
                self.assertTrue(dock.layers_tab.get_layers()[row_idx].selected)
                dock.layers_tab.filter_edit.setText("")
                self.assertFalse(dock.layers_tab.table.isRowHidden(row_idx))

                # Password/token visibility toggle switches echo mode cleanly
                from geosync_studio.ui.styles import QT_NORMAL_ECHO, QT_PASSWORD_ECHO

                self.assertEqual(dock.connection_tab.gs_pass_edit.echoMode(), QT_PASSWORD_ECHO)
                dock.connection_tab.gs_pass_edit.actions()[-1].trigger()
                self.assertEqual(dock.connection_tab.gs_pass_edit.echoMode(), QT_NORMAL_ECHO)
                dock.connection_tab.gs_pass_edit.actions()[-1].trigger()
                self.assertEqual(dock.connection_tab.gs_pass_edit.echoMode(), QT_PASSWORD_ECHO)

                self.assertEqual(dock.webgis_tab.cf_token_edit.echoMode(), QT_PASSWORD_ECHO)
                dock.webgis_tab.cf_token_edit.actions()[-1].trigger()
                self.assertEqual(dock.webgis_tab.cf_token_edit.echoMode(), QT_NORMAL_ECHO)
                dock.webgis_tab.cf_token_edit.actions()[-1].trigger()
                self.assertEqual(dock.webgis_tab.cf_token_edit.echoMode(), QT_PASSWORD_ECHO)

                # _sync_geoserver_styles_fast invokes StyleEngine.prepare_sld & SyncManager._upload_prepared_style cleanly
                import inspect
                from unittest.mock import MagicMock, patch

                from geosync_core.geoserver_client import GeoServerClient

                dock.connection_tab.gs_url_edit.setText("http://localhost:8083/geoserver")
                dock.connection_tab.ws_combo.setCurrentText("ws_integration")
                fake_gs = MagicMock()
                fake_gs.__enter__ = MagicMock(return_value=fake_gs)
                fake_gs.__exit__ = MagicMock(return_value=False)
                fake_gs.style_exists.return_value = False
                captured_args = []

                def _checked_gs_client(*args, **kwargs):
                    inspect.signature(GeoServerClient.__init__).bind(None, *args, **kwargs)
                    captured_args.append((args, kwargs))
                    return fake_gs

                with patch("geosync_studio.ui.webgis_tab.GeoServerClient", side_effect=_checked_gs_client):
                    synced_cnt = dock.webgis_tab._sync_geoserver_styles_fast([vl.id()])
                self.assertEqual(synced_cnt, 1)
                self.assertEqual(len(captured_args), 1)
                self.assertTrue(fake_gs.publish_style.called or fake_gs.publish_style_zip.called)
                self.assertTrue(fake_gs.assign_layer_style.called)
                self.assertIn("zone_test_echantillon", dock.publish_tab._last_style_hashes)

                # _on_qgis_project_changed in geoserver HTTP mode must broadcast reload_required=False
                # when styles updated (>0) and reload_required=True when no style was pushed (0)
                import shutil

                fake_srv = MagicMock()
                fake_srv.is_running = True
                fake_srv.dist_dir = Path(tempfile.gettempdir()) / "geosync_test_fake_srv"
                fake_srv.dist_dir.mkdir(parents=True, exist_ok=True)
                fake_srv.broadcast_sync.return_value = 1
                dock.webgis_tab._server = fake_srv
                dock.webgis_tab._server_mode = "geoserver"
                dock.webgis_tab._last_synced_fingerprint = ""
                try:
                    with (
                        patch.object(dock.webgis_tab, "_sync_geoserver_styles_fast", return_value=1),
                        patch.object(dock.webgis_tab, "build_geoserver_bundle"),
                    ):
                        dock.webgis_tab._on_qgis_project_changed([vl.id()], False)
                    self.assertTrue(fake_srv.broadcast_sync.called)
                    self.assertFalse(fake_srv.broadcast_sync.call_args.kwargs["reload_required"])

                    fake_srv.broadcast_sync.reset_mock()
                    dock.webgis_tab._last_synced_fingerprint = ""
                    with (
                        patch.object(dock.webgis_tab, "_sync_geoserver_styles_fast", return_value=0),
                        patch.object(dock.webgis_tab, "build_geoserver_bundle"),
                    ):
                        dock.webgis_tab._on_qgis_project_changed([vl.id()], False)
                    self.assertTrue(fake_srv.broadcast_sync.called)
                    self.assertTrue(fake_srv.broadcast_sync.call_args.kwargs["reload_required"])
                finally:
                    dock.webgis_tab._server = None
                    dock.webgis_tab._server_mode = ""
                    shutil.rmtree(fake_srv.dist_dir, ignore_errors=True)

                # On Step 4 footer avoids duplicating primary CTA button
                dock.tabs.setCurrentIndex(3)
                self.assertTrue(dock.primary_footer_btn.isHidden())
                self.assertFalse(dock.footer_hint_lbl.isHidden())
                dock.tabs.setCurrentIndex(0)
                self.assertFalse(dock.primary_footer_btn.isHidden())

                # Long error banner on Step 4 must wrap inside detail badge without expanding header badge
                dock.webgis_tab._set_cf_status(
                    "error",
                    "Erreur",
                    "Erreur : Le fichier 'classification_2020.geojson' (262.7 Mo) dépasse la limite gratuite Cloudflare Pages (25 Mo par fichier).",
                )
                self.assertEqual(dock.webgis_tab.cf_status_badge.text(), "Erreur")
                self.assertFalse(dock.webgis_tab.cf_detail_badge.isHidden())

                # Connection & Publish tabs must also keep header pills compact and wrap long errors cleanly
                long_err = (
                    "Impossible de joindre GeoServer (http://localhost:8080/geoserver) : "
                    "connexion refusée. Vérifiez que le serveur est démarré et que le port est correct. "
                    + ("détail technique supplémentaire " * 5)
                )
                dock.connection_tab._set_gs_status("error", "Erreur", long_err)
                self.assertEqual(dock.connection_tab.gs_status.text(), "Erreur")
                self.assertFalse(dock.connection_tab.gs_detail_badge.isHidden())
                self.assertLessEqual(dock.connection_tab.gs_detail_badge.minimumSizeHint().width(), 380)

                dock.connection_tab._set_gs_status("ok", "Connecté", "Connecté • GeoServer 2.25 (6 ws)")
                self.assertEqual(dock.connection_tab.gs_status.text(), "Connecté")
                self.assertFalse(dock.connection_tab.gs_detail_badge.isHidden())

                dock.publish_tab._set_publish_status("error", "Erreur", long_err)
                self.assertEqual(dock.publish_tab.status_badge.text(), "Erreur")
                self.assertFalse(dock.publish_tab.publish_detail_badge.isHidden())
                self.assertLessEqual(dock.publish_tab.publish_detail_badge.minimumSizeHint().width(), 380)

                # Separate share URLs: starting/stopping local preview must NEVER erase Cloudflare URL
                from geosync_studio import qgis_adapter

                from qgis.PyQt.QtCore import QSettings

                prev_cf_url = qgis_adapter.load_cloudflare_last_url()
                prev_auto_cf = QSettings().value("GeoSyncStudio/cf_auto_sync", True)
                try:
                    dock.webgis_tab._set_shared_url("https://carte-test.pages.dev")
                    self.assertEqual(dock.webgis_tab.share_url_edit.text(), "https://carte-test.pages.dev")
                    dock.webgis_tab._set_mode("geoserver")
                    dock.webgis_tab.toggle_local_server()
                    try:
                        self.assertTrue(dock.webgis_tab.share_url_edit.text().startswith("http://127.0.0.1:"))
                        self.assertEqual(dock.webgis_tab._cf_share_url, "https://carte-test.pages.dev")
                        # Modify QGIS title & rebuild running server incrementally -> config updates cleanly
                        dock.webgis_tab.title_edit.setText("Titre Modifie Live")
                        dock.webgis_tab.rebuild_running_local_server(
                            [vl.id()],
                            reload_required=True,
                            dirty_data_layer_ids=set(),
                        )
                        cfg_txt = Path(dock.webgis_tab._server.dist_dir / "config.json").read_text(encoding="utf-8")
                        self.assertIn("Titre Modifie Live", cfg_txt)
                    finally:
                        dock.webgis_tab._stop_local_server()

                    # Verify incremental standalone build reuses disk GeoJSON even after clearing memory cache
                    with tempfile.TemporaryDirectory() as inc_dir:
                        p1 = dock.webgis_tab.build_standalone_bundle(inc_dir, embed_offline_js=False)
                        dock.webgis_tab._geojson_meta_cache.clear()
                        p2 = dock.webgis_tab.build_standalone_bundle(
                            inc_dir,
                            embed_offline_js=False,
                            dirty_data_layer_ids=set(),
                        )
                        p3 = dock.webgis_tab.build_standalone_bundle(
                            inc_dir,
                            embed_offline_js=False,
                            dirty_data_layer_ids=False,  # guard against PyQt clicked(bool) arg
                        )
                        self.assertTrue((Path(p2) / "config.json").is_file())
                        self.assertEqual(Path(p1), Path(p2))
                        self.assertEqual(Path(p1), Path(p3))

                    # Verify QgsLineSymbol true color extraction & fingerprint sensitivity to in-place color edits
                    line_vl = QgsVectorLayer("LineString?crs=EPSG:4326&field=nom:string", "RouteTest", "memory")
                    line_vl.renderer().setSymbol(QgsLineSymbol.createSimple({"color": "#e11d48", "width": "1.2"}))
                    QgsProject.instance().addMapLayer(line_vl)
                    try:
                        line_style = qgis_adapter.extract_layer_maplibre_style(line_vl.id())
                        self.assertEqual(line_style["symbol"]["stroke_color"].lower(), "#e11d48")
                    finally:
                        QgsProject.instance().removeMapLayer(line_vl.id())

                    fp_before = dock.webgis_tab._compute_webgis_fingerprint()
                    vl.renderer().symbol().setColor(QColor("#16a34a"))
                    vl.triggerRepaint()
                    fp_after = dock.webgis_tab._compute_webgis_fingerprint()
                    self.assertNotEqual(fp_before, fp_after)

                    dock.webgis_tab.cf_token_edit.setText("")
                    dock.webgis_tab.cf_deploy_btn.click()
                    self.assertEqual(dock.webgis_tab.cf_status_badge.text(), "Attention")

                    dock.webgis_tab._set_mode("standalone")
                    self.assertEqual(dock.webgis_tab.share_url_edit.text(), "https://carte-test.pages.dev")
                    # When cf_auto_sync_chk is unchecked, QGIS edit marks Cloudflare link as outdated ("Modifié")
                    dock.webgis_tab.cf_auto_sync_chk.setChecked(False)
                    dock.webgis_tab._on_qgis_project_changed([vl.id()], False)
                    self.assertEqual(dock.webgis_tab.cf_status_badge.text(), "Modifié")
                finally:
                    qgis_adapter.save_cloudflare_last_url(prev_cf_url)
                    QSettings().setValue("GeoSyncStudio/cf_auto_sync", prev_auto_cf)

                dock.connection_tab.ws_combo.setCurrentText("ws_integration")
                issues = dock.layers_tab.run_diagnostics(check_remote=False)
                self.assertTrue(isinstance(issues, list))

                # Export SLD & GeoPackage using real PyQGIS
                sld_xml, sld_ver = qgis_adapter.export_layer_sld(vl.id())
                self.assertIn("StyledLayerDescriptor", sld_xml)
                self.assertIn(sld_ver, ("1.0.0", "1.1.0"))

                with tempfile.TemporaryDirectory() as tmp_dir:
                    gpkg = qgis_adapter.export_layer_to_geopackage(
                        vl.id(), tmp_dir, "zone_test_echantillon"
                    )
                    self.assertTrue(os.path.isfile(gpkg))
                    self.assertGreater(os.path.getsize(gpkg), 0)

                    # Exercise missing authcfg protection (prevents red Authentication Manager banner)
                    self.assertEqual(qgis_adapter.resolve_authcfg("49p74l1_missing", interactive=False), ("", ""))

                    # Exercise automatic QGIS locale i18n resolution & full EN rendering
                    from geosync_studio.i18n import resolve_language_from_locale, set_language_override
                    from geosync_studio.ui.main_dock import GeoSyncDockWidget

                    self.assertEqual(resolve_language_from_locale("fr_FR"), "fr")
                    self.assertEqual(resolve_language_from_locale("fr_SN"), "fr")
                    self.assertEqual(resolve_language_from_locale("en_US"), "en")
                    self.assertEqual(resolve_language_from_locale("es_ES"), "en")

                    set_language_override("en")
                    try:
                        dock_en = GeoSyncDockWidget()
                        self.assertEqual(dock_en.tabs.tabText(0), "1. Connect")
                        self.assertEqual(dock_en.connection_tab.test_gs_btn.text(), "Test Connection")
                        self.assertEqual(dock_en.layers_tab.run_diag_btn.text(), "Check")
                        self.assertEqual(dock_en.publish_tab.publish_btn.text(), "Publish to GeoServer")
                        self.assertEqual(
                            dock_en.webgis_tab.btn_mode_standalone.text(),
                            "Publish Online (24/7)",
                        )
                        dock_en.webgis_tab.shutdown()
                        dock_en.publish_tab.stop_auto_sync()
                        dock_en.deleteLater()
                    finally:
                        set_language_override(None)

                    # Exercise .geosync.json team profile round-trip without secrets
                    dock.connection_tab.gs_pass_edit.setText("secret_should_not_export")
                    prof_file = Path(tmp_dir) / "lab.geosync.json"
                    out_prof = dock.export_team_profile(str(prof_file))
                    self.assertTrue(os.path.isfile(out_prof))
                    self.assertNotIn("secret_should_not_export", prof_file.read_text(encoding="utf-8"))
                    self.assertTrue(dock.import_team_profile(str(prof_file)))
            finally:
                QgsProject.instance().removeMapLayer(vl.id())
                plugin.unload()
                main_win.deleteLater()
        finally:
            sys.path = orig_path

    def test_self_contained_user_zip_imports_without_repo(self) -> None:
        """Verify end-user ZIP installs and imports geosync_core with zero repo dependency."""
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        try:
            from package_plugin import build_plugin_zip, validate_plugin_zip
        finally:
            sys.path.pop(0)

        zip_path = build_plugin_zip()
        self.assertTrue(zip_path.is_file())
        self.assertEqual(validate_plugin_zip(zip_path), [])

        with tempfile.TemporaryDirectory() as tmp_dir:
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(tmp_dir)

            # Launch isolated Python subprocess from tmp_dir (keep QGIS PYTHONPATH, strip REPO_ROOT)
            script = (
                "import os, sys; "
                f"repo = os.path.abspath({str(REPO_ROOT)!r}); "
                "sys.path = [p for p in sys.path if os.path.abspath(p or '.') != repo]; "
                f"sys.path.insert(0, {tmp_dir!r}); "
                "import geosync_studio, geosync_core; "
                "from geosync_studio import plugin; "
                "print(geosync_core.__file__)"
            )
            env = dict(os.environ)
            env["QT_QPA_PLATFORM"] = "offscreen"
            proc = subprocess.run(
                [sys.executable, "-c", script],
                cwd=tmp_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=f"STDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}")
            self.assertIn(os.path.abspath(tmp_dir), os.path.abspath(proc.stdout.strip()))

    def test_all_tr_keys_have_english_translation(self) -> None:
        """Audit every tr('...') call across the plugin to ensure zero missing EN keys."""
        import ast

        sys.path.insert(0, str(REPO_ROOT / "qgis_plugin"))
        try:
            from geosync_studio.i18n import _TRANSLATIONS_EN
        finally:
            sys.path.pop(0)

        plugin_pkg = REPO_ROOT / "qgis_plugin" / "geosync_studio"
        missing: list[str] = []
        for py_file in sorted(plugin_pkg.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr":
                    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                        key = node.args[0].value
                        if key not in _TRANSLATIONS_EN:
                            missing.append(f"{py_file.name}:{node.lineno}: {key!r}")
        self.assertEqual(missing, [], msg="Missing EN translations:\n" + "\n".join(missing))

    def test_extract_layer_maplibre_style_faithful_symbology(self) -> None:
        """Verify hollow polygons, no-brush fills, hatches, dashes, no-outline, and markers."""
        sys.path.insert(0, str(REPO_ROOT / "qgis_plugin"))
        try:
            from qgis.core import (
                QgsCategorizedSymbolRenderer,
                QgsFillSymbol,
                QgsMarkerSymbol,
                QgsProject,
                QgsRendererCategory,
                QgsSimpleFillSymbolLayer,
                QgsSimpleLineSymbolLayer,
                QgsSingleSymbolRenderer,
                QgsVectorLayer,
            )
            from geosync_studio.qgis_adapter import extract_layer_maplibre_style
        finally:
            sys.path.pop(0)

        created_ids: list[str] = []
        try:
            # 1. Hollow polygon using Outline: Simple Line (exact AIRES_PROTEGEES_SN pattern)
            vl_outline = QgsVectorLayer("Polygon?crs=EPSG:4326&field=id:integer", "hollow_outline", "memory")
            line_sl = QgsSimpleLineSymbolLayer.create(
                {"line_color": "228,26,28,255", "line_width": "0.96", "line_width_unit": "MM", "line_style": "solid"}
            )
            sym_outline = QgsFillSymbol()
            sym_outline.changeSymbolLayer(0, line_sl)
            vl_outline.setRenderer(QgsSingleSymbolRenderer(sym_outline))
            QgsProject.instance().addMapLayer(vl_outline)
            created_ids.append(vl_outline.id())

            st_outline = extract_layer_maplibre_style(vl_outline.id())["symbol"]
            self.assertFalse(st_outline["has_fill"])
            self.assertEqual(st_outline["fill_opacity"], 0.0)
            self.assertTrue(st_outline["has_stroke"])
            self.assertEqual(st_outline["stroke_color"].lower(), "#e41a1c")
            self.assertGreaterEqual(st_outline["stroke_width"], 3.0)
            self.assertTrue(st_outline["legend_icon"].startswith("data:image/png;base64,"))

            # 2. SimpleFill with style="no" (NoBrush) + dashed outline
            vl_nobrush = QgsVectorLayer("Polygon?crs=EPSG:4326&field=id:integer", "no_brush_dashed", "memory")
            nobrush_sl = QgsSimpleFillSymbolLayer.create(
                {
                    "color": "255,0,0,255",
                    "style": "no",
                    "outline_color": "15,23,42,255",
                    "outline_style": "dash",
                    "outline_width": "0.6",
                }
            )
            sym_nobrush = QgsFillSymbol()
            sym_nobrush.changeSymbolLayer(0, nobrush_sl)
            vl_nobrush.setRenderer(QgsSingleSymbolRenderer(sym_nobrush))
            QgsProject.instance().addMapLayer(vl_nobrush)
            created_ids.append(vl_nobrush.id())

            st_nb = extract_layer_maplibre_style(vl_nobrush.id())["symbol"]
            self.assertFalse(st_nb["has_fill"])
            self.assertEqual(st_nb["fill_opacity"], 0.0)
            self.assertTrue(st_nb["has_stroke"])
            self.assertEqual(st_nb["line_dash"], [5.0, 2.5])

            # 3. SimpleFill with diagonal hatch ("b_diagonal") & no outline
            vl_hatch = QgsVectorLayer("Polygon?crs=EPSG:4326&field=id:integer", "hatched", "memory")
            hatch_sl = QgsSimpleFillSymbolLayer.create(
                {
                    "color": "22,163,74,255",
                    "style": "b_diagonal",
                    "outline_style": "no",
                    "outline_width": "0.26",
                }
            )
            sym_hatch = QgsFillSymbol()
            sym_hatch.changeSymbolLayer(0, hatch_sl)
            vl_hatch.setRenderer(QgsSingleSymbolRenderer(sym_hatch))
            QgsProject.instance().addMapLayer(vl_hatch)
            created_ids.append(vl_hatch.id())

            st_hatch = extract_layer_maplibre_style(vl_hatch.id())["symbol"]
            self.assertFalse(st_hatch["has_fill"])
            self.assertEqual(st_hatch["fill_opacity"], 0.0)
            self.assertEqual(st_hatch["fill_pattern"], "b_diagonal")
            self.assertFalse(st_hatch["has_stroke"])
            self.assertEqual(st_hatch["stroke_opacity"], 0.0)
            self.assertEqual(st_hatch["stroke_width"], 0.0)

            # 4. Categorized polygon mixing solid + hollow categories
            vl_cat = QgsVectorLayer("Polygon?crs=EPSG:4326&field=cls:string", "cat_mix", "memory")
            sym_solid = QgsFillSymbol.createSimple({"color": "#2563EB", "style": "solid"})
            sym_hol = QgsFillSymbol()
            sym_hol.changeSymbolLayer(
                0,
                QgsSimpleLineSymbolLayer.create({"line_color": "#DC2626", "line_width": "0.8"}),
            )
            cat_renderer = QgsCategorizedSymbolRenderer(
                "cls",
                [
                    QgsRendererCategory("solid", sym_solid, "Solid"),
                    QgsRendererCategory("hollow", sym_hol, "Hollow"),
                ],
            )
            vl_cat.setRenderer(cat_renderer)
            QgsProject.instance().addMapLayer(vl_cat)
            created_ids.append(vl_cat.id())

            st_cat = extract_layer_maplibre_style(vl_cat.id())
            self.assertEqual(st_cat["renderer"], "categorized")
            self.assertGreater(st_cat["categories"][0]["symbol"]["fill_opacity"], 0.9)
            self.assertEqual(st_cat["categories"][1]["symbol"]["fill_opacity"], 0.0)

            # 5. Square hollow point marker
            vl_pt = QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer", "hollow_sq_pt", "memory")
            sym_pt = QgsMarkerSymbol.createSimple(
                {
                    "name": "square",
                    "color": "255,255,255,0",
                    "outline_color": "#1D4ED8",
                    "outline_width": "0.6",
                    "size": "4",
                }
            )
            vl_pt.setRenderer(QgsSingleSymbolRenderer(sym_pt))
            QgsProject.instance().addMapLayer(vl_pt)
            created_ids.append(vl_pt.id())

            st_pt = extract_layer_maplibre_style(vl_pt.id())["symbol"]
            self.assertEqual(st_pt["marker_shape"], "square")
            self.assertFalse(st_pt["has_fill"])
            self.assertEqual(st_pt["fill_opacity"], 0.0)
            self.assertTrue(st_pt["has_stroke"])
            self.assertTrue(st_pt["marker_icon"].startswith("data:image/png;base64,"))
            self.assertEqual(st_pt["marker_icon_pixel_ratio"], 2)

            # 6. Double Cross-Hatch (45 deg + 135 deg LinePatternFill + SimpleLine) renders seamless tile
            from qgis.core import QgsLinePatternFillSymbolLayer, QgsLineSymbol, QgsStyle

            vl_cross = QgsVectorLayer("Polygon?crs=EPSG:4326&field=id:integer", "cross_hatch", "memory")
            lp1 = QgsLinePatternFillSymbolLayer.create({"angle": "45", "distance": "2", "line_width": "0.3"})
            lp2 = QgsLinePatternFillSymbolLayer.create({"angle": "135", "distance": "2", "line_width": "0.3"})
            outline_sl = QgsSimpleLineSymbolLayer.create({"line_color": "0,0,0,255", "line_width": "0.46"})
            sym_cross = QgsFillSymbol()
            sym_cross.changeSymbolLayer(0, lp1)
            sym_cross.appendSymbolLayer(lp2)
            sym_cross.appendSymbolLayer(outline_sl)
            vl_cross.setRenderer(QgsSingleSymbolRenderer(sym_cross))
            QgsProject.instance().addMapLayer(vl_cross)
            created_ids.append(vl_cross.id())

            st_cross = extract_layer_maplibre_style(vl_cross.id())["symbol"]
            self.assertTrue(st_cross["fill_pattern_tile"].startswith("data:image/png;base64,"))
            self.assertGreaterEqual(st_cross["fill_pattern_tile_w"], 16)
            self.assertFalse(st_cross["has_fill"])
            self.assertEqual(st_cross["fill_opacity"], 0.0)
            self.assertTrue(st_cross["has_stroke"])

            # 7. QGIS built-in presets ('pattern dot  green', 'topo swamp', 'topo hospital')
            q_style = QgsStyle.defaultStyle()
            for pname in ("pattern dot  green", "topo swamp"):
                psym = q_style.symbol(pname)
                if psym is not None:
                    vl_pre = QgsVectorLayer("Polygon?crs=EPSG:4326&field=id:integer", pname, "memory")
                    vl_pre.setRenderer(QgsSingleSymbolRenderer(psym))
                    QgsProject.instance().addMapLayer(vl_pre)
                    created_ids.append(vl_pre.id())
                    st_pre = extract_layer_maplibre_style(vl_pre.id())["symbol"]
                    self.assertTrue(st_pre["fill_pattern_tile"].startswith("data:image/png;base64,"), msg=pname)
                    self.assertFalse(st_pre["has_fill"], msg=pname)

            hosp_sym = q_style.symbol("topo hospital")
            if hosp_sym is not None:
                vl_h = QgsVectorLayer("Point?crs=EPSG:4326&field=id:integer", "topo_hosp", "memory")
                vl_h.setRenderer(QgsSingleSymbolRenderer(hosp_sym))
                QgsProject.instance().addMapLayer(vl_h)
                created_ids.append(vl_h.id())
                st_h = extract_layer_maplibre_style(vl_h.id())["symbol"]
                self.assertTrue(st_h["marker_icon"].startswith("data:image/png;base64,"))
                self.assertEqual(st_h["marker_icon_pixel_ratio"], 2)

            # 8. Multi-layer line symbol preserves both stacked stroke layers
            vl_casing = QgsVectorLayer("LineString?crs=EPSG:4326&field=id:integer", "road_casing", "memory")
            sym_road = QgsLineSymbol()
            sym_road.changeSymbolLayer(0, QgsSimpleLineSymbolLayer.create({"line_color": "0,0,0,255", "line_width": "1.6"}))
            sym_road.appendSymbolLayer(QgsSimpleLineSymbolLayer.create({"line_color": "250,204,21,255", "line_width": "0.8"}))
            vl_casing.setRenderer(QgsSingleSymbolRenderer(sym_road))
            QgsProject.instance().addMapLayer(vl_casing)
            created_ids.append(vl_casing.id())

            st_road = extract_layer_maplibre_style(vl_casing.id())["symbol"]
            self.assertEqual(len(st_road["stroke_layers"]), 2)
            self.assertEqual(st_road["stroke_layers"][0]["color"].lower(), "#000000")
            self.assertEqual(st_road["stroke_layers"][1]["color"].lower(), "#facc15")

            # 9. Unchecked categories stay hidden via transparent default_symbol
            cat_disabled = QgsCategorizedSymbolRenderer(
                "cls",
                [
                    QgsRendererCategory("A", QgsFillSymbol.createSimple({"color": "#2563EB"}), "A", True),
                    QgsRendererCategory("B", QgsFillSymbol.createSimple({"color": "#EF4444"}), "B", False),
                ],
            )
            vl_cat.setRenderer(cat_disabled)
            st_cd = extract_layer_maplibre_style(vl_cat.id())
            self.assertEqual(len(st_cd["categories"]), 1)
            self.assertEqual(st_cd["default_symbol"]["fill_opacity"], 0.0)
            self.assertFalse(st_cd["default_symbol"]["has_fill"])

            # 10. QgsRuleBasedRenderer + InvertedPolygonRenderer wrapper unwrapping
            from qgis.core import QgsInvertedPolygonRenderer, QgsRuleBasedRenderer

            root_rule = QgsRuleBasedRenderer.Rule(None)
            r1 = QgsRuleBasedRenderer.Rule(
                QgsFillSymbol.createSimple({"color": "#16a34a"}),
                filterExp='"cls" = \'forest\'',
                label="Forest",
            )
            r2 = QgsRuleBasedRenderer.Rule(
                QgsFillSymbol.createSimple({"color": "#f59e0b"}),
                filterExp='"pop" >= 500 AND "cls" IN (\'town\', \'city\')',
                label="Urban",
            )
            root_rule.appendChild(r1)
            root_rule.appendChild(r2)
            vl_cat.setRenderer(QgsInvertedPolygonRenderer(QgsRuleBasedRenderer(root_rule)))
            st_rb = extract_layer_maplibre_style(vl_cat.id())
            self.assertEqual(st_rb["renderer"], "rule_based")
            self.assertEqual(len(st_rb["rules"]), 2)
            self.assertEqual(st_rb["rules"][0]["filter"][0], "==")
            self.assertEqual(st_rb["rules"][1]["filter"][0], "all")
        finally:
            for lid in created_ids:
                QgsProject.instance().removeMapLayer(lid)

    def test_wifi_local_server_fallback_and_profile_layers_restore(self) -> None:
        """Verify local HTTP Wi-Fi defaults to exact QGIS native mode and profile restores layer checkboxes."""
        if not (QGIS_PLUGINS_DIR / "geosync_studio" / "__init__.py").is_file():
            self.skipTest("Dev junction not present in QGIS plugins folder")

        from qgis.core import QgsVectorLayer, QgsProject
        from qgis.PyQt.QtWidgets import QMainWindow
        import geosync_studio

        vl = QgsVectorLayer("Polygon?crs=EPSG:4326&field=id:integer", "AuditLayer", "memory")
        QgsProject.instance().addMapLayer(vl)
        main_win = QMainWindow()
        iface = _FakeIface(main_win)
        plugin = geosync_studio.classFactory(iface)
        plugin.initGui()
        try:
            dock = plugin.dock
            self.assertEqual(dock.webgis_tab.lan_source_combo.currentData(), "standalone")

            # Applying team profile restores per-layer selection & published name
            prof = dock.collect_team_profile()
            for entry in prof["layers"]:
                if entry["name"] == "AuditLayer":
                    entry["selected"] = False
                    entry["published_name"] = "audit_custom"
            dock.apply_team_profile(prof)
            restored = next(l for l in dock.layers_tab.get_layers() if l.name == "AuditLayer")
            self.assertFalse(restored.selected)
            self.assertEqual(restored.published_name, "audit_custom")

            # Re-enable layer & launch local Wi-Fi server cleanly in standalone exact-symbology mode
            restored.selected = True
            dock.webgis_tab.toggle_local_server()
            self.assertIsNotNone(dock.webgis_tab._server)
            self.assertTrue(dock.webgis_tab._server.is_running)
            self.assertEqual(dock.webgis_tab._server_mode, "standalone")
            self.assertFalse(dock.webgis_tab.lan_progress.isHidden())
            self.assertEqual(dock.webgis_tab.lan_progress.value(), 100)
            dock.webgis_tab._stop_local_server()
            self.assertEqual(dock.webgis_tab.lan_progress.value(), 0)
            self.assertTrue(dock.webgis_tab.lan_progress.isHidden())
        finally:
            QgsProject.instance().removeMapLayer(vl.id())
            plugin.unload()
            main_win.deleteLater()

    def test_connection_mode_toggle_postgis_back_to_geopackage(self) -> None:
        """Verify switching PostGIS -> GeoPackage automatique properly updates mode and summary."""
        if not (QGIS_PLUGINS_DIR / "geosync_studio" / "__init__.py").is_file():
            self.skipTest("Dev junction not present in QGIS plugins folder")

        from qgis.PyQt.QtWidgets import QMainWindow
        import geosync_studio

        main_win = QMainWindow()
        iface = _FakeIface(main_win)
        plugin = geosync_studio.classFactory(iface)
        plugin.initGui()
        from geosync_studio import qgis_adapter

        prev_mode, prev_pg_conn, prev_imp = qgis_adapter.load_data_mode_settings()
        try:
            dock = plugin.dock
            ct = dock.connection_tab
            pt = dock.publish_tab
            ct.pg_db_edit.setText("test_extension")

            for _cycle in range(2):
                ct.seg_pg_btn.click()
                self.assertEqual(ct.get_data_mode(), "postgis")
                self.assertTrue(ct.radio_pg.isChecked())
                self.assertFalse(ct.radio_gpkg.isChecked())
                self.assertIsNotNone(ct.get_postgis_config())
                self.assertTrue(pt.sum_mode_lbl.text().startswith("PostGIS (test_extension)"))

                ct.seg_gpkg_btn.click()
                self.assertEqual(ct.get_data_mode(), "geopackage")
                self.assertFalse(ct.radio_pg.isChecked())
                self.assertTrue(ct.radio_gpkg.isChecked())
                self.assertIsNone(ct.get_postgis_config())
                self.assertIn("GeoPackage", pt.sum_mode_lbl.text())
        finally:
            qgis_adapter.save_data_mode_settings(prev_mode, prev_pg_conn, prev_imp)
            plugin.unload()
            main_win.deleteLater()

    def test_webgis_cache_reexports_modified_gpkg_even_after_incremental_sync(self) -> None:
        """Modifying GPKG attributes must re-export fresh GeoJSON even when dirty_data_layer_ids is empty."""
        if not (QGIS_PLUGINS_DIR / "geosync_studio" / "__init__.py").is_file():
            self.skipTest("Dev junction not present in QGIS plugins folder")

        import gc
        import json
        import os
        import time
        from qgis.core import QgsProject, QgsVectorFileWriter, QgsVectorLayer
        from qgis.PyQt.QtWidgets import QMainWindow
        import geosync_studio

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            gpkg_path = Path(tmp_dir) / "infra.gpkg"
            mem = QgsVectorLayer("Point?crs=EPSG:4326&field=Nom_Infras:string", "InfraTest", "memory")
            from qgis.core import QgsFeature, QgsGeometry, QgsPointXY

            ft = QgsFeature(mem.fields())
            ft.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(-17.3, 14.78)))
            ft.setAttribute("Nom_Infras", "11")
            mem.dataProvider().addFeatures([ft])

            opts = QgsVectorFileWriter.SaveVectorOptions()
            opts.driverName = "GPKG"
            opts.layerName = "infra_pts"
            QgsVectorFileWriter.writeAsVectorFormatV3(mem, str(gpkg_path), QgsProject.instance().transformContext(), opts)

            gpkg_layer = QgsVectorLayer(f"{gpkg_path}|layername=infra_pts", "InfraTest", "ogr")
            self.assertTrue(gpkg_layer.isValid())
            QgsProject.instance().addMapLayer(gpkg_layer)

            main_win = QMainWindow()
            iface = _FakeIface(main_win)
            plugin = geosync_studio.classFactory(iface)
            plugin.initGui()
            try:
                dock = plugin.dock
                dist_dir = Path(tmp_dir) / "bundle_out"
                dock.webgis_tab.build_standalone_bundle(dist_dir, embed_offline_js=False)
                gj_file = dist_dir / "data" / "infratest.geojson"
                self.assertTrue(gj_file.is_file())
                fc1 = json.loads(gj_file.read_text(encoding="utf-8"))
                self.assertEqual(fc1["features"][0]["properties"]["Nom_Infras"], "11")

                # Edit GeoPackage attribute to "Mosque" and commit + ensure newer mtime
                self.assertTrue(gpkg_layer.startEditing())
                f0 = next(gpkg_layer.getFeatures())
                idx = gpkg_layer.fields().indexOf("Nom_Infras")
                self.assertTrue(gpkg_layer.changeAttributeValue(f0.id(), idx, "Mosque"))
                self.assertTrue(gpkg_layer.commitChanges())
                now_ns = time.time_ns() + 2_000_000_000
                os.utime(gpkg_path, ns=(now_ns, now_ns))

                # Incremental style-only call (dirty_data_layer_ids=set()) MUST detect stale file & re-export!
                dock.webgis_tab.build_standalone_bundle(
                    dist_dir,
                    embed_offline_js=False,
                    dirty_data_layer_ids=set(),
                )
                fc2 = json.loads(gj_file.read_text(encoding="utf-8"))
                self.assertEqual(fc2["features"][0]["properties"]["Nom_Infras"], "Mosque")
            finally:
                QgsProject.instance().removeMapLayer(gpkg_layer.id())
                del gpkg_layer
                gc.collect()
                plugin.unload()
                main_win.deleteLater()

    def test_postgis_test_connection_registers_and_selects_new_db(self) -> None:
        """Testing a newly created PostGIS database must register and select it in the QGIS dropdown."""
        if not (QGIS_PLUGINS_DIR / "geosync_studio" / "__init__.py").is_file():
            self.skipTest("Plugin not present in QGIS plugins folder")

        from unittest.mock import patch
        from qgis.core import QgsProviderRegistry
        from qgis.PyQt.QtCore import QSettings
        from qgis.PyQt.QtWidgets import QMainWindow
        import geosync_studio

        main_win = QMainWindow()
        iface = _FakeIface(main_win)
        plugin = geosync_studio.classFactory(iface)
        plugin.initGui()
        from geosync_studio import qgis_adapter

        prev_mode, prev_pg_conn, prev_imp = qgis_adapter.load_data_mode_settings()
        new_db_name = "geosync_test_new_db_xyz"
        md = QgsProviderRegistry.instance().providerMetadata("postgres")
        try:
            dock = plugin.dock
            ct = dock.connection_tab
            pt = dock.publish_tab

            ct.seg_pg_btn.click()
            ct.pg_host_edit.setText("localhost")
            ct.pg_port_edit.setText("5432")
            ct.pg_db_edit.setText(new_db_name)
            ct.pg_schema_edit.setText("public")
            ct.pg_user_edit.setText("postgres")
            ct.pg_pass_edit.setText("secret_test_pw")

            with patch("geosync_studio.ui.connection_tab.PostGISInspector.test_connection") as mock_test, \
                 patch("geosync_studio.ui.connection_tab.PostGISInspector.list_spatial_tables") as mock_tables:
                mock_test.return_value = {"postgis_version": "3.6 USE_GEOS=1"}
                mock_tables.return_value = []
                ok = ct.test_postgis_connection()

            self.assertTrue(ok)
            conns = qgis_adapter.list_qgis_postgres_connections(resolve_passwords=False)
            self.assertTrue(any(c.database == new_db_name for c in conns))
            self.assertEqual(ct.pg_conn_combo.currentData(), new_db_name)
            self.assertIn(new_db_name, ct.pg_conn_combo.currentText())
            status_txt = ct.pg_status.text()
            self.assertTrue("Connecté" in status_txt or "Connected" in status_txt, status_txt)
            self.assertIn(new_db_name, status_txt)

            cfg = ct.get_postgis_config()
            self.assertIsNotNone(cfg)
            self.assertEqual(cfg.database, new_db_name)
            self.assertEqual(cfg.name, new_db_name)
            self.assertTrue(pt.sum_mode_lbl.text().startswith(f"PostGIS ({new_db_name})"))

            # Re-testing the now-registered DB and external change signals must never crash
            with patch("geosync_studio.ui.connection_tab.PostGISInspector.test_connection") as mock_test2, \
                 patch("geosync_studio.ui.connection_tab.PostGISInspector.list_spatial_tables") as mock_tables2:
                mock_test2.return_value = {"postgis_version": "3.6 USE_GEOS=1"}
                mock_tables2.return_value = []
                ct.pg_db_edit.setText(new_db_name)
                self.assertTrue(ct.test_postgis_connection())
            ct._on_external_pg_connections_changed()
            from qgis.PyQt.QtWidgets import QApplication
            QApplication.processEvents()
            self.assertEqual(
                sum(1 for c in qgis_adapter.list_qgis_postgres_connections() if c.database == new_db_name),
                1,
            )

            # Refreshing while an unsaved DB name is typed must NOT erase the manual DB field
            ct.pg_db_edit.setText("unsaved_temp_db")
            ct.refresh_postgis_connections(preserve_manual=True)
            self.assertEqual(ct.pg_db_edit.text().strip(), "unsaved_temp_db")
        finally:
            try:
                s_clean = QSettings()
                s_clean.remove(f"PostgreSQL/connections/{new_db_name}")
                s_clean.sync()
            except Exception:
                pass
            qgis_adapter._MEM_PASSWORD_CACHE.pop(f"pg:localhost:5432:{new_db_name}:postgres", None)
            qgis_adapter.save_data_mode_settings(prev_mode, prev_pg_conn, prev_imp)
            plugin.unload()
            main_win.deleteLater()

    def test_routes_case_mismatch_and_geometry_generator_sld_and_maplibre(self) -> None:
        """Categorized uppercase field + GeometryGenerator subSymbol must work in MapLibre and SLD."""
        if not (QGIS_PLUGINS_DIR / "geosync_studio" / "__init__.py").is_file():
            self.skipTest("Plugin not present in QGIS plugins folder")

        from qgis.core import (
            QgsCategorizedSymbolRenderer,
            QgsGeometryGeneratorSymbolLayer,
            QgsLineSymbol,
            QgsProject,
            QgsRendererCategory,
            QgsSimpleLineSymbolLayer,
            QgsVectorLayer,
        )
        from qgis.PyQt.QtGui import QColor
        import geosync_studio  # noqa: F401
        from geosync_studio import qgis_adapter
        from geosync_core.style_engine import StyleEngine

        vl = QgsVectorLayer("MultiLineString?crs=EPSG:4326&field=fonction:string", "RoutesTest", "memory")
        self.assertTrue(vl.isValid())

        # Category 1: dual-stroke line
        sym_4v = QgsLineSymbol()
        sl_outer = QgsSimpleLineSymbolLayer(QColor("#000000"), 1.8)
        sl_inner = QgsSimpleLineSymbolLayer(QColor("#ff6011"), 1.2)
        sym_4v.changeSymbolLayer(0, sl_outer)
        sym_4v.appendSymbolLayer(sl_inner)

        # Category 2: GeometryGenerator wrapping inner QgsLineSymbol (#0c64ff)
        sym_digues = QgsLineSymbol()
        gen_layer = QgsGeometryGeneratorSymbolLayer.create({"SymbolType": "Line", "geometryModifier": "$geometry"})
        inner_line = QgsLineSymbol()
        inner_line.changeSymbolLayer(0, QgsSimpleLineSymbolLayer(QColor("#0c64ff"), 0.5))
        gen_layer.setSubSymbol(inner_line)
        sym_digues.changeSymbolLayer(0, gen_layer)

        renderer = QgsCategorizedSymbolRenderer(
            "FONCTION",
            [
                QgsRendererCategory("Route principale à 4 voies", sym_4v, "Route principale à 4 voies"),
                QgsRendererCategory("Digues", sym_digues, "Digues"),
            ],
        )
        vl.setRenderer(renderer)
        QgsProject.instance().addMapLayer(vl)
        try:
            ml_style = qgis_adapter.extract_layer_maplibre_style(vl.id())
            self.assertEqual(ml_style["renderer"], "categorized")
            self.assertEqual(ml_style["field"], "fonction")
            by_val = {c["value"]: c["symbol"] for c in ml_style["categories"]}
            self.assertEqual(len(by_val["Route principale à 4 voies"]["stroke_layers"]), 2)
            self.assertTrue(by_val["Digues"]["has_stroke"])
            self.assertEqual(by_val["Digues"]["stroke_color"].lower(), "#0c64ff")
            self.assertGreater(by_val["Digues"]["stroke_width"], 0.0)

            sld_xml, _ver = qgis_adapter.export_layer_sld(vl.id())
            self.assertTrue(sld_xml.strip())
            self.assertIn("#ff6011", sld_xml.lower())
            self.assertIn("#0c64ff", sld_xml.lower())
            self.assertIn("fonction", sld_xml)

            prep = StyleEngine().prepare_sld(sld_xml, "routes", layer_attributes=["fonction"])
            self.assertIn("fonction", prep.sld_xml)
        finally:
            QgsProject.instance().removeMapLayer(vl.id())

    def test_geonode_worker_progress_and_update_notifier_banner(self) -> None:
        """GeoNode upload worker must report % progress off-thread and update banner must show newer releases."""
        if not (QGIS_PLUGINS_DIR / "geosync_studio" / "__init__.py").is_file():
            self.skipTest("Plugin not present in QGIS plugins folder")

        import os
        from unittest.mock import patch
        from qgis.PyQt.QtWidgets import QMainWindow
        import geosync_studio
        from geosync_core.models import GeoNodeConfig, GeoNodeUploadResult
        from geosync_studio.ui.main_dock import _is_newer_version
        from geosync_studio.ui.publish_tab import _GeoNodeUploadWorker

        self.assertTrue(_is_newer_version("1.0.4", "1.0.3"))
        self.assertFalse(_is_newer_version("1.0.3", "1.0.3"))
        self.assertFalse(_is_newer_version("1.0.2", "1.0.3"))

        prev_skip = os.environ.get("GEOSYNC_SKIP_UPDATE_CHECK")
        os.environ["GEOSYNC_SKIP_UPDATE_CHECK"] = "1"
        main_win = QMainWindow()
        iface = _FakeIface(main_win)
        plugin = geosync_studio.classFactory(iface)
        plugin.initGui()
        try:
            dock = plugin.dock
            self.assertFalse(dock.update_banner.isVisibleTo(dock))
            dock._show_update_banner("1.0.4")
            self.assertTrue(dock.update_banner.isVisibleTo(dock))
            self.assertIn("1.0.4", dock.update_banner_lbl.text())
            dock._dismiss_update_banner()
            self.assertFalse(dock.update_banner.isVisibleTo(dock))

            pt = dock.publish_tab
            self.assertEqual(pt.gn_progress.format(), "%p%")

            events: list[tuple[int, str]] = []
            done_payload: list[tuple[list, str]] = []

            def fake_upload(self_client, file_path, title="", sld_xml="", abstract="", poll_timeout_s=0.0, on_progress=None, **_kw):
                for ph in ("upload", "processing", "style", "done"):
                    if on_progress:
                        on_progress(ph)
                return GeoNodeUploadResult(
                    layer_name=title,
                    status="processed",
                    execution_id="exec_1",
                    dataset_url="https://geonode.example.org/datasets/9",
                    message="OK",
                )

            with tempfile.TemporaryDirectory() as td:
                gpkg = Path(td) / "routes.gpkg"
                gpkg.write_bytes(b"gpkg")
                cfg = GeoNodeConfig(url="https://geonode.example.org", api_token="tok")
                worker = _GeoNodeUploadWorker(
                    cfg,
                    [{"file_path": str(gpkg), "title": "Routes", "sld_xml": "<sld/>", "abstract": ""}],
                )
                worker.progress_changed.connect(lambda pct, msg: events.append((pct, msg)))
                worker.finished_all.connect(lambda res, err: done_payload.append((res, err)))
                with patch("geosync_core.geonode_client.GeoNodeClient.upload_dataset", new=fake_upload):
                    worker.start()
                    self.assertTrue(worker.wait(5000))
                from qgis.PyQt.QtWidgets import QApplication
                QApplication.processEvents()

            self.assertTrue(events)
            self.assertEqual([pct for pct, _ in events][-1], 99)
            self.assertEqual(len(done_payload), 1)
            self.assertEqual(len(done_payload[0][0]), 1)
            self.assertEqual(done_payload[0][1], "")
        finally:
            if prev_skip is None:
                os.environ.pop("GEOSYNC_SKIP_UPDATE_CHECK", None)
            else:
                os.environ["GEOSYNC_SKIP_UPDATE_CHECK"] = prev_skip
            plugin.unload()
            main_win.deleteLater()


if __name__ == "__main__":
    unittest.main()
