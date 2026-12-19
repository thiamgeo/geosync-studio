<div align="center">

<img src="qgis_plugin/geosync_studio/resources/icon.svg" alt="Logo GeoSync Studio" width="72" height="72" />

# GeoSync Studio v1.0.4

**Publication de projets QGIS et ArcGIS Pro (vecteur &amp; raster) vers GeoServer, GeoNode et WebGIS (MapLibre GL JS / Leaflet Canvas) avec mise en page Atlas PNG 300 DPI.**

[![Version](https://img.shields.io/badge/version-1.0.4-2563EB?style=flat-square)](https://github.com/thiamgeo/geosync-studio/releases)
[![QGIS Plugin Repository](https://img.shields.io/badge/QGIS%20Plugins-GeoSync%20Studio-589632?style=flat-square&logo=qgis&logoColor=white)](https://plugins.qgis.org/plugins/geosync_studio/)
[![QGIS](https://img.shields.io/badge/QGIS-3.28%20%E2%86%92%204.x-589632?style=flat-square)](https://qgis.org/)
[![ArcGIS Pro](https://img.shields.io/badge/ArcGIS%20Pro-3.x%20Add--In%20%26%20.pyt-0079C1?style=flat-square)](https://github.com/thiamgeo/geosync-studio/releases/latest)
[![Qt](https://img.shields.io/badge/Qt5%20%2F%20Qt6-Compatible-41CD52?style=flat-square)](https://github.com/thiamgeo/geosync-studio)
[![CI](https://github.com/thiamgeo/geosync-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/thiamgeo/geosync-studio/actions/workflows/ci.yml)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-blue.svg?style=flat-square)](LICENSE)

[Documentation complète](https://thiamgeo.github.io/geosync-studio/) · [Mise en page Atlas 300 DPI](#mise-en-page-cartographique-atlas-png-300-dpi) · [Installation QGIS](#installation-dans-qgis) · [Installation ArcGIS Pro](#installation-dans-arcgis-pro-3x) · [Développement & Tests](#développement-et-tests)

</div>

---

**GeoSync Studio** réunit un moteur Python autonome (`geosync_core`) et deux extensions natives pour **QGIS** et **ArcGIS Pro**. Elle automatise le passage du bureau SIG vers **GeoServer**, **GeoNode (API v2)**, le **WebGIS autonome** (**Cloudflare Pages 24h/24** sans limite de stockage, **ZIP hors-ligne**, **aperçu Wi-Fi en direct**) et l'**export de planches cartographiques Atlas PNG 300 DPI**.

- **Site de documentation officiel :** https://thiamgeo.github.io/geosync-studio/
- **Catalogue officiel des extensions QGIS :** https://plugins.qgis.org/plugins/geosync_studio/

---

## Mise en page cartographique Atlas PNG (300 DPI)

Depuis n'importe quelle carte WebGIS générée par **QGIS** ou **ArcGIS Pro** (MapLibre GL JS ou Leaflet Canvas), exportez en un clic une planche **A4 paysage 300 DPI (`2480 × 1754` px)** prête à l'emploi : cadre double filet, titre `68 px`, **4×4 coordonnées `44 px`**, rose des vents, légende isolée à droite (couches vecteurs et rasters avec étiquettes exactes), barre d'échelle `38 px`, projection et auteur.

<p align="center">
  <img src="docs/screenshots/atlas_mise_en_page_senegal.jpg" alt="Planche Atlas PNG 300 DPI — Cartographie web du Sénégal" width="100%" />
  <br />
  <em>Mise en page Atlas PNG 300 DPI (« Cartographie web du senegal ») : réseau routier 9 classes, limites régionales, légende isolée à droite, 4×4 coordonnées agrandies, rose des vents, barre d'échelle, projection et auteur.</em>
</p>

<p align="center">
  <img src="docs/screenshots/atlas_mise_en_page_300dpi.png" alt="Exemple mixte Vecteur et Raster généré depuis ArcGIS Pro : Zones à risque d'incendie — Thiès" width="100%" />
  <br />
  <em>Exemple mixte Vecteur + Raster généré depuis ArcGIS Pro (« Zones à risque d'incendie — Thiès », <code>EPSG:32628</code>) : 10 citernes graduées, limite départementale <code>Lim_Dept_Thies1</code>, rasters <code>zi_Citernes</code> (8 classes uniques) et <code>Zone_a_risk</code>, et coordonnées 4×4 agrandies.</em>
</p>

<p align="center">
  <img src="docs/screenshots/qgis_workspace.png" alt="QGIS avec le panneau GeoSync Studio sur un projet du Sénégal" width="100%" />
  <br />
  <em>Interface réelle de QGIS avec GeoSync Studio ancré à droite sur un projet multi-sources (PostGIS et fichiers locaux).</em>
</p>

<p align="center">
  <img src="docs/screenshots/webgis_maplibre_viewer.png" alt="Visionneuse WebGIS MapLibre GL JS générée par GeoSync Studio" width="100%" />
  <br />
  <em>Carte WebGIS MapLibre GL JS générée : légende interactive, panneaux redimensionnables, opacité, recherche attributaire, table CSV et export Atlas PNG.</em>
</p>

---

## Points forts

| Capacité | Description |
| :--- | :--- |
| **QGIS + ArcGIS Pro** | Un seul moteur `geosync_core` pour QGIS (`3.28 → 4.x`, Qt5/Qt6, FR/EN) et ArcGIS Pro (`3.x`, Add-In natif `.esriAddinX` + boîte à outils `.pyt`). |
| **Vecteur & Raster haute fidélité** | Préserve les styles QGIS et CIM v3 ArcGIS Pro (polygones creux, tirets, hachures, rasters uniques/classés/étirés avec transparence NoData et étiquettes TOC exactes). |
| **Mise en page Atlas PNG 300 DPI** | Planche `2480 × 1754` px prête à imprimer avec `4×4` coordonnées `44 px`, légende isolée, rose des vents, échelle métrique, projection et auteur. |
| **MapLibre GL JS & Leaflet Canvas** | Choix du moteur WebGIS, 4 thèmes UI/UX, 6 couleurs d'accent, 7 fonds de carte sans clé API, panneaux redimensionnables et responsive mobile/tablette. |
| **Cloudflare Pages 24h/24 & ZIP hors-ligne** | Sans limite de stockage (compression GZIP et découpage auto < 22 Mo), hébergement HTTPS gratuit et archive `.zip` autonome (`file://`). |
| **Synchronisation automatique en direct** | Rechargement temps réel SSE (`/events`) sans redémarrage du serveur sur QGIS (`Sync Auto`) et ArcGIS Pro (événements SDK natifs). |
| **GeoServer & GeoNode (API v2)** | Publication non destructive, PostGIS direct ou GeoPackage/GeoTIFF, SLD 1.1 + SVG paramétriques et purge GeoWebCache. |

---

## Installation dans QGIS

**GeoSync Studio** est disponible directement dans le [catalogue officiel des extensions QGIS](https://plugins.qgis.org/plugins/geosync_studio/) :

1. Dans QGIS, ouvrez **Extensions -> Installer/Gérer les extensions...**.
2. Dans l'onglet **Toutes**, recherchez **`GeoSync Studio`** (ou `geosync`).
3. Sélectionnez **GeoSync Studio** puis cliquez sur **Installer l'extension**.

<table>
  <tr>
    <td width="100%" valign="top">
      <p align="center"><img src="docs/screenshots/install_step1_menu.png" alt="Ouvrir Installer/Gérer les extensions dans QGIS" width="100%" /></p>
      <p><strong>1.</strong> Ouvrir <em>Extensions -> Installer/Gérer les extensions</em>.</p>
    </td>
  </tr>
  <tr>
    <td width="100%" valign="top">
      <p align="center"><img src="docs/screenshots/install_step2_search_install.png" alt="Rechercher GeoSync Studio dans Toutes et installer" width="100%" /></p>
      <p><strong>2.</strong> Ouvrir l'onglet <em>Toutes</em>, rechercher <code>geosync</code>, sélectionner <em>GeoSync Studio</em> et cliquer sur <em>Installer l'extension</em>.</p>
    </td>
  </tr>
</table>

---

## Installation dans ArcGIS Pro (3.x)

### Option 1 (recommandée) : Add-In natif `.esriAddinX`

1. Téléchargez `GeoSyncStudio_ArcGISPro.esriAddinX` depuis les [Releases GitHub](https://github.com/thiamgeo/geosync-studio/releases/latest) (repère **1**).
2. Fermez **ArcGIS Pro**, double-cliquez sur le fichier `.esriAddinX` et cliquez sur **Install Add-In**.
3. Rouvrez ArcGIS Pro : cliquez sur l'onglet **GeoSync Studio** dans le ruban puis **Ouvrir GeoSync Studio**.
4. Cochez vos couches **vecteurs et rasters** (y compris dans les groupes de couches) à l'étape 2, puis exportez en WebGIS, ZIP hors-ligne, Cloudflare Pages ou démarrez l'aperçu local avec **Synchronisation automatique en direct**.

<table>
  <tr>
    <td width="100%" valign="top">
      <p align="center"><img src="docs/screenshots/arcgis_install_step1_release.png" alt="GitHub Releases : télécharger GeoSyncStudio_ArcGISPro.esriAddinX ou geosync_studio_arcgis_pro.zip" width="100%" /></p>
      <p><strong>1.</strong> Depuis <em>Assets</em> sur GitHub Releases, télécharger <code>GeoSyncStudio_ArcGISPro.esriAddinX</code> (<strong>1</strong>) ou <code>geosync_studio_arcgis_pro.zip</code> (<strong>2</strong>, boîte à outils <code>.pyt</code>).</p>
    </td>
  </tr>
  <tr>
    <td width="100%" valign="top">
      <p align="center"><img src="docs/screenshots/arcgis_install_step2_installer.png" alt="Esri ArcGIS Add-In Installation Utility : cliquer sur Install Add-In" width="520" /></p>
      <p><strong>2.</strong> Double-cliquer sur <code>GeoSyncStudio_ArcGISPro.esriAddinX</code> puis cliquer sur <em>Install Add-In</em> (<strong>1</strong>).</p>
    </td>
  </tr>
  <tr>
    <td width="100%" valign="top">
      <p align="center"><img src="docs/screenshots/arcgis_install_step3_ribbon.png" alt="ArcGIS Pro : onglet GeoSync Studio et panneau ancrable ouvert" width="100%" /></p>
      <p><strong>3.</strong> Relancer ArcGIS Pro : ouvrir l'onglet <em>GeoSync Studio</em> dans le ruban (<strong>1</strong>) pour afficher le panneau en 4 étapes à droite (<strong>2</strong>).</p>
    </td>
  </tr>
</table>

### Option 2 : Boîte à outils Python `.pyt`

1. Décompressez `geosync_studio_arcgis_pro.zip` dans un dossier permanent.
2. Dans ArcGIS Pro (**Catalogue -> Boîtes à outils -> Ajouter une boîte à outils**), sélectionnez `GeoSyncStudio.pyt`.

---

## Workflow en 4 étapes

<table>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">1. Connexion unifiée</h4>
      <p align="center"><img src="docs/screenshots/step1_connexion.png" alt="Étape 1 : Connexion GeoServer et PostGIS" width="340" /></p>
      <p>Configuration GeoServer (identifiants protégés, création de workspace) et choix entre GeoPackage automatique ou PostGIS direct.</p>
    </td>
    <td width="50%" valign="top">
      <h4 align="center">2. Couches et Santé du projet</h4>
      <p align="center"><img src="docs/screenshots/step2_couches.png" alt="Étape 2 : Couches et diagnostic" width="340" /></p>
      <p>Sélection filtrable des couches vecteurs et rasters, renommage du nom publié et audit préalable (SCR, doublons, géométries, connexions).</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h4 align="center">3. Publication, Live Sync et GeoNode</h4>
      <p align="center"><img src="docs/screenshots/step3_publication.png" alt="Étape 3 : Publication et Live Sync" width="340" /></p>
      <p>Publication non destructive avec styles SLD 1.1 + SVG, création de Layer Group, actualisation différentielle (<code>Ctrl+Alt+S</code>), Sync Auto et connecteur GeoNode API v2.</p>
    </td>
    <td width="50%" valign="top">
      <h4 align="center">4. Carte WebGIS et Partage</h4>
      <p align="center"><img src="docs/screenshots/step4_webgis.png" alt="Étape 4 : WebGIS et Cloudflare Pages" width="340" /></p>
      <p>Déploiement 24h/24 sur Cloudflare Pages, export hors-ligne <code>.zip</code>, aperçu local Wi-Fi temps réel (SSE + QR Code) et export Atlas PNG 300 DPI.</p>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/geoserver_preview.png" alt="Rendu WMS réel dans GeoServer OpenLayers" width="88%" />
  <br />
  <em>Exemple de rendu WMS dans GeoServer OpenLayers d'un Layer Group publié par GeoSync Studio.</em>
</p>

---

## Développement et tests

```powershell
# Lier le plugin en développement dans le profil QGIS actif (Windows)
powershell -ExecutionPolicy Bypass -File scripts\deploy_dev.ps1

# Suite complète (moteur Python + intégration PyQGIS)
& "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" -m unittest discover -s tests -v

# Tests ArcGIS Pro (Python 3.13)
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" -m unittest tests/test_arcgis_adapter.py tests/test_webgis_builder.py tests/test_webgis_server.py -v

# Empaquetage QGIS + ArcGIS Pro (.esriAddinX et .zip)
& "C:\Program Files\QGIS 3.44.10\bin\python-qgis-ltr.bat" scripts\package_plugin.py
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" scripts\package_arcgis_addin.py --install
& "C:\Program Files\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe" scripts\package_arcgis.py
```

---

## Auteur et Licence

- **Documentation complète :** https://thiamgeo.github.io/geosync-studio/
- **Catalogue officiel QGIS :** https://plugins.qgis.org/plugins/geosync_studio/
- **Historique des versions :** [CHANGELOG.md](CHANGELOG.md)
- **Contribuer :** [CONTRIBUTING.md](CONTRIBUTING.md)
- **Auteur :** Cheikh THIAM ([thiam.cheikhh01@gmail.com](mailto:thiam.cheikhh01@gmail.com))
- **Licence :** GNU GPL v3 — voir [LICENSE](LICENSE).
