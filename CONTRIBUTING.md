# Contribuer à GeoSync Studio

Merci de votre intérêt pour **GeoSync Studio** ! Toutes les contributions (remontées de bugs, suggestions, traductions, corrections ou améliorations) sont les bienvenues.

## Signaler un bug ou proposer une idée

Ouvrez une *Issue* sur [GitHub Issues](https://github.com/thiamsciencess/geosync-studio/issues) en précisant si possible :
- votre version de **QGIS** et système d'exploitation (Windows / Linux / macOS) ;
- le mode utilisé (**GeoPackage auto**, **PostGIS direct**, **Aperçu local Wi-Fi**, **Cloudflare Pages**) ;
- les étapes exactes pour reproduire le comportement et tout message du journal GeoSync Studio.

## Développer et tester localement

1. Clonez le dépôt :
   ```bash
   git clone https://github.com/thiamsciencess/geosync-studio.git
   cd geosync-studio
   ```
2. Sous Windows, liez le plugin à votre profil QGIS actif :
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\deploy_dev.ps1
   ```
3. Lancez la suite de tests avant toute Pull Request :
   ```powershell
   & "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" -W error::SyntaxWarning -m compileall -q geosync_core qgis_plugin
   & "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" -m unittest discover -s tests -v
   & "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" scripts\package_plugin.py
   ```
4. Assurez-vous qu'aucun mot de passe, clé API ou jeton Cloudflare/GeoServer n'est inclus dans vos commits et que toute nouvelle chaîne `tr("...")` possède sa traduction anglaise dans `qgis_plugin/geosync_studio/i18n/__init__.py`.
