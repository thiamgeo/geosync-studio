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


if __name__ == "__main__":
    unittest.main()
